"""reflection_check 节 9 测试（v1.94.0，122：纠正闭环的 Stop 升级位）。

PD 式生命周期在 Stop 钩子的消费端：pending 高水位（10 分钟墙钟窗作废——
0158a98b 标本 11:12 纠正 vs 11:32 轮末恰好逃逸）+ 带游标的一行处置命令
+ user_constraint 红线落盘提醒。
"""
import json
import os
import sys
import tempfile
from datetime import datetime

import pytest

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..",
                                       "hooks", "scripts"))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import reflection_check  # noqa: E402


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    """冷却/计数状态文件全部重定向到测试沙箱，会话身份固定。"""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("ZCODE_SESSION_ID", "test-reflection")
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    return tmp_path


def _proj_with_journal(tmp_path, events):
    proj = tmp_path / "proj"
    (proj / ".regress" / "journal").mkdir(parents=True)
    with open(proj / ".regress" / "journal" / "events.jsonl", "w",
              encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return str(proj)


def _now_iso():
    return datetime.now().isoformat()


def test_pending_correction_reminder_carries_command(sandbox, tmp_path):
    """pending 纠正在场：提醒含数量+excerpt+带游标的一行 ack 命令（可抄性）。"""
    proj = _proj_with_journal(tmp_path, [
        {"ts": _now_iso(), "kind": "user_correction",
         "excerpt": "每一个文档你都单独审查，不对经！", "session": "s1"},
    ])
    reminders = reflection_check.check_context(proj) or []
    joined = "\n".join(reminders)
    assert "未处置用户纠正 1 条" in joined
    assert "ack-corrections" in joined and "upto" in joined  # 处置命令+游标
    assert "不对经" in joined  # excerpt 摆渡（不经 AI 过滤）


def test_pending_survives_long_turn(sandbox, tmp_path):
    """高水位窗：早于 10 分钟的纠正仍 pending——长轮次逃逸修复的回归锚。"""
    proj = _proj_with_journal(tmp_path, [
        {"ts": "2026-09-24T03:12:54", "kind": "user_correction",
         "excerpt": "旧纠正但从未处置", "session": "s1"},
    ])
    joined = "\n".join(reflection_check.check_context(proj) or [])
    assert "未处置用户纠正" in joined  # 20 分钟前？仍要处置


def test_disposition_silences_pending(sandbox, tmp_path):
    proj = _proj_with_journal(tmp_path, [
        {"ts": "2026-09-24T10:00:00", "kind": "user_correction", "excerpt": "x"},
        {"ts": "2026-09-24T11:00:00", "kind": "correction_disposition",
         "how": "advisor", "upto": "2026-09-24T11:00:00"},
    ])
    joined = "\n".join(reflection_check.check_context(proj) or [])
    assert "未处置用户纠正" not in joined


def test_constraint_fossil_reminds_durable(sandbox, tmp_path):
    """user_constraint 化石在场 → 红线落盘提醒（decisions.md）。"""
    proj = _proj_with_journal(tmp_path, [
        {"ts": _now_iso(), "kind": "user_constraint",
         "excerpt": "发布到公网之前一定要人类审查", "session": "s1"},
    ])
    joined = "\n".join(reflection_check.check_context(proj) or [])
    assert "硬约束" in joined and "decisions.md" in joined


def test_no_journal_no_correction_reminder(sandbox, tmp_path):
    proj = tmp_path / "empty"
    (proj / ".regress").mkdir(parents=True)
    joined = "\n".join(reflection_check.check_context(str(proj)) or [])
    assert "未处置用户纠正" not in joined and "硬约束" not in joined


# ─── 批230（评审 P0-2）：Stop 层接通——上溯解析、续行分级与配额 ──

def _workspace(tmp_path, events=()):
    """工作区根（含 .regress 与 journal）+ 嵌套子仓（无 .regress）——
    本仓狗粮布局的缩影：.regress 在工作区根，代码仓在其下的子目录。"""
    proj = tmp_path / "proj-ws"
    (proj / ".regress" / "journal").mkdir(parents=True)
    with open(proj / ".regress" / "journal" / "events.jsonl", "w",
              encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    nested = proj / "regress-guard"
    nested.mkdir()
    return proj, nested


def _run_main(monkeypatch, capsys, payload=None):
    """以钩子进程的方式跑 main：stdin=载荷 JSON，返回 (退出码, stdout, stderr)。"""
    import io
    body = json.dumps({"stopHookActive": False} if payload is None else payload)
    monkeypatch.setattr(sys, "stdin", io.StringIO(body))
    code = None
    try:
        reflection_check.main()
    except SystemExit as e:
        code = e.code
    out = capsys.readouterr()
    return code, out.out, out.err


def _correction(excerpt="方向反了，先看日志", ts=None):
    return {"ts": ts or _now_iso(), "kind": "user_correction",
            "excerpt": excerpt, "session": "s1"}


def _state_file(root):
    return (root / ".regress" / "tmp" / "regress-guard-stopcont-test-reflection.json")


def test_resolve_project_dir_walks_up_to_regress_root(sandbox, tmp_path, monkeypatch):
    """批230（评审 H8）：会话工作目录是没有 .regress 的嵌套子仓（本仓狗粮
    布局、每日哨兵的工作目录）→ 解析到上级含 .regress 的目录。旧实现直接
    拿 env 目录拼 .regress、不上溯，判「未接入」返回空——Stop 层在本仓自己
    的会话里从未生成过。"""
    root, nested = _workspace(tmp_path)
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    assert reflection_check.resolve_project_dir() == str(root)
    orphan = tmp_path / "nowhere" / "deep"
    orphan.mkdir(parents=True)
    assert reflection_check.resolve_project_dir(str(orphan)) is None


def test_main_nested_layout_forces_continuation(sandbox, tmp_path, monkeypatch, capsys):
    """H8 + H1 合证：嵌套布局下有未处置纠正 → 退出码 2、续行文本在 stderr、
    stdout 静默（旧形态 exit 0 + additionalContext 在 ZCode 下被运行时丢弃）。"""
    root, nested = _workspace(tmp_path, [_correction()])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    code, out, err = _run_main(monkeypatch, capsys)
    assert code == 2
    assert out == ""
    assert "轮末续行" in err and "未处置用户纠正 1 条" in err
    assert "ack-corrections" in err and "方向反了" in err   # 处置命令与原文照带
    assert len(err) <= reflection_check._STOP_CONT_TEXT_CAP


def test_main_no_continuation_when_stop_hook_active(sandbox, tmp_path, monkeypatch, capsys):
    """宿主已标明本轮是续行态（ZCode stopHookActive）→ 不再续，退回旧形态。
    ZCode 每轮最多 3 次续行；这里更保守：一轮至多续一次。"""
    root, nested = _workspace(tmp_path, [_correction()])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    code, out, err = _run_main(monkeypatch, capsys, {"stopHookActive": True})
    assert code == 0 and err == ""
    assert "未处置用户纠正" in json.loads(out)["additionalContext"]


def test_main_dsh_payload_shape(sandbox, tmp_path, monkeypatch, capsys):
    """dsh 适配层按 CC 形态给 stop_hook_active——语义须相同（dsh 侧退出码 2
    走 steer；dsh 没有宿主侧续行上限，配额全靠脚本）。"""
    root, nested = _workspace(tmp_path, [_correction()])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    assert _run_main(monkeypatch, capsys, {"stop_hook_active": False})[0] == 2
    assert _run_main(monkeypatch, capsys, {"stop_hook_active": True})[0] == 0


def test_main_continuation_capped_per_cursor(sandbox, tmp_path, monkeypatch, capsys):
    """配额（副作用幂等键）：同一事由（=纠正高水位游标）10 分钟冷却、每会话
    最多 2 次；新事由（新纠正）另有自己的配额。dsh 无宿主上限，这是防死循环
    的唯一闸。

    叠加关系（实测翻出）：纠正提醒本就有「同类 20 分钟冷却」的防唠叨标记
    （regress-guard-lastdecision-<会话>-correction），叠在本配额之上——纠正类
    实际每会话 20 分钟内至多续行一次。要单独验本配额，须把那个标记一并拨回。"""
    root, nested = _workspace(tmp_path, [_correction(ts="2026-11-23T10:00:00")])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    assert _run_main(monkeypatch, capsys)[0] == 2        # 第 1 次
    assert _run_main(monkeypatch, capsys)[0] == 0        # 冷却窗内：不再续
    st = _state_file(root)
    assert st.exists(), "续行没有落配额状态——冷却面失效"
    marker = tmp_path / "regress-guard-lastdecision-test-reflection-correction"

    def _rewind():
        """两处冷却都拨回去：配额时间戳 + 提醒侧 20 分钟标记。"""
        state = json.loads(st.read_text(encoding="utf-8"))
        for k in state["keys"]:
            state["keys"][k]["ts"] = 0
        st.write_text(json.dumps(state), encoding="utf-8")
        if marker.exists():
            marker.write_text("0", encoding="utf-8")

    _rewind()
    assert _run_main(monkeypatch, capsys)[0] == 2        # 第 2 次
    _rewind()
    assert _run_main(monkeypatch, capsys)[0] == 0        # 每会话 2 次用尽
    # 新纠正=新游标=新事由：照常续行
    with open(root / ".regress" / "journal" / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(_correction("第二条纠正", ts="2026-11-23T11:00:00"),
                           ensure_ascii=False) + "\n")
    _rewind()
    assert _run_main(monkeypatch, capsys)[0] == 2


def test_main_hourly_budget(sandbox, tmp_path, monkeypatch, capsys):
    """每会话每小时续行总量封顶（不同事由轮番出现的兜底）。"""
    import time as _t
    root, nested = _workspace(tmp_path, [_correction()])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    st = _state_file(root)
    st.parent.mkdir(parents=True, exist_ok=True)
    st.write_text(json.dumps({
        "keys": {}, "hist": [_t.time() - i * 60 for i in range(6)]}), encoding="utf-8")
    assert _run_main(monkeypatch, capsys)[0] == 0


def test_main_low_value_only_exits_zero(sandbox, tmp_path, monkeypatch, capsys):
    """分级：只有低价值检查命中（这里是用户硬约束提醒）→ 退出码 0，输出
    形态不变。误入续行类=每轮被强制续行。"""
    root, nested = _workspace(tmp_path, [
        {"ts": _now_iso(), "kind": "user_constraint",
         "excerpt": "发布前必须人类审查", "session": "s1"}])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    code, out, err = _run_main(monkeypatch, capsys)
    assert code == 0 and err == ""
    assert "硬约束" in json.loads(out)["additionalContext"]
    assert not _state_file(root).exists()


def test_main_acute_failure_forces_continuation(sandbox, tmp_path, monkeypatch, capsys):
    """急性失败风暴（10 分钟内 ≥3 次全新签名、零成功）→ 续行。旧形态下这条
    「禁止原样重试、换方法」的指令模型从未收到。"""
    root, nested = _workspace(tmp_path)
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    import fail_watch
    with open(fail_watch.state_path(), "w", encoding="utf-8") as f:
        for sig in ("pytest tests/x", "npm run build", "node --check y"):
            f.write(json.dumps({"ts": _now_iso(), "tool": "Bash", "sig": sig},
                               ensure_ascii=False) + "\n")
    code, out, err = _run_main(monkeypatch, capsys)
    assert code == 2 and out == ""
    assert "轮内失败检测" in err and "禁止原样重试" in err


def test_stop_continue_switch_off(sandbox, tmp_path, monkeypatch, capsys):
    """两路开关：env RG_STOP_CONTINUE=off；项目 config stop_continue.enabled=false。"""
    root, nested = _workspace(tmp_path, [_correction()])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    monkeypatch.setenv("RG_STOP_CONTINUE", "off")
    assert _run_main(monkeypatch, capsys)[0] == 0
    monkeypatch.delenv("RG_STOP_CONTINUE")
    (root / ".regress" / "config.json").write_text(
        json.dumps({"stop_continue": {"enabled": False}}), encoding="utf-8")
    assert _run_main(monkeypatch, capsys)[0] == 0
    assert not _state_file(root).exists()


def test_main_unhooked_project_exits_zero_silent(sandbox, tmp_path, monkeypatch, capsys):
    """向上找不到 .regress → 未接入：静默退出（沿旧语义，不续行不输出）。"""
    orphan = tmp_path / "nowhere" / "deep"
    orphan.mkdir(parents=True)
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(orphan))
    code, out, err = _run_main(monkeypatch, capsys)
    assert code == 0 and out == "" and err == ""


def test_continuation_journals_fossil(sandbox, tmp_path, monkeypatch, capsys):
    """续行入地层（stop_continue 化石，kinds 字段）——以后量「续行到底发生
    了多少次」靠它，不靠回忆。"""
    root, nested = _workspace(tmp_path, [_correction()])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    monkeypatch.setenv("REGRESS_JOURNAL", "on")
    assert _run_main(monkeypatch, capsys)[0] == 2
    kinds = [json.loads(ln)["kind"]
             for ln in (root / ".regress" / "journal" / "events.jsonl").read_text(
                 encoding="utf-8").splitlines() if ln.strip()]
    assert "stop_continue" in kinds


def test_check_context_kinds_aligned(sandbox, tmp_path):
    """_Tagged 向后兼容：仍是 str 列表，kinds 与之一一对齐。"""
    proj = _proj_with_journal(tmp_path, [_correction()])
    rem = reflection_check.check_context(proj)
    assert rem and all(isinstance(r, str) for r in rem)
    assert len(rem.kinds) == len(rem) and "correction" in rem.kinds
    assert reflection_check.CONTINUE_KINDS == ("correction", "acute_failure")


# ─── 批232（评审 P0-4）：子代理派发核对提醒 ─────────────────

def test_agent_dispatch_reminder_is_reminder_level(sandbox, tmp_path, monkeypatch, capsys):
    """近 15 分钟本会话派发过子代理 → 轮末给出核对提醒；提醒级（不续行）——
    没有待处置事项，只有「看一眼」。他会话的与过期的派发不计。"""
    now = _now_iso()
    root, nested = _workspace(tmp_path, [
        {"ts": now, "kind": "agent_dispatch", "session": "test-reflection",
         "subagent_type": "Explore"},
        {"ts": now, "kind": "agent_dispatch", "session": "sess-other",      # 他会话
         "subagent_type": "general-purpose"},
        {"ts": now, "kind": "agent_dispatch", "session": "test-reflection",
         "denied": True},                                                    # 被拒的不算派发
        {"ts": "2026-11-01T00:00:00", "kind": "agent_dispatch",
         "session": "test-reflection"},                                      # 过期
    ])
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(nested))
    code, out, err = _run_main(monkeypatch, capsys)
    assert code == 0 and err == ""
    ctx = json.loads(out)["additionalContext"]
    assert "本轮派发了 1 个子代理" in ctx and "不过任何钩子" in ctx
    rem = reflection_check.check_context(str(root))
    assert "agent_dispatch" in rem.kinds and "agent_dispatch" not in reflection_check.CONTINUE_KINDS


# ─── 批236（评审 P1-4）：bypass 窗口台账进轮末提醒 ──────────

def _bypass_history(proj, rows):
    with open(proj / ".regress" / "history.jsonl", "w", encoding="utf-8") as f:
        for e in rows:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def test_unpaid_bypass_window_reminded(sandbox, tmp_path):
    """已到期未还账的窗口在轮末被点名，并给出两条还账出路。"""
    proj, _ = _workspace(tmp_path)
    _bypass_history(proj, [
        {"event": "bypass_opened", "timestamp": "2026-11-20T10:00:00", "session_id": "s1",
         "window": "w-old", "minutes": 10, "until": "2026-11-20T10:10:00", "reason": "热修"},
        {"event": "bypass_used", "timestamp": "2026-11-20T10:01:00", "session_id": "s1",
         "window": "w-old"},
    ])
    joined = "\n".join(reflection_check.check_context(str(proj)) or [])
    assert "bypass 窗口已到期未还账" in joined and "w-old" in joined
    assert "bypass.py repay" in joined


def test_open_bypass_window_reminded(sandbox, tmp_path):
    from datetime import timedelta
    until = (datetime.now() + timedelta(minutes=8)).isoformat()
    proj, _ = _workspace(tmp_path)
    _bypass_history(proj, [
        {"event": "bypass_opened", "timestamp": datetime.now().isoformat(), "session_id": "s1",
         "window": "w-live", "minutes": 10, "until": until, "reason": "验收"},
    ])
    joined = "\n".join(reflection_check.check_context(str(proj)) or [])
    assert "bypass 窗口生效中" in joined and "w-live" in joined
    assert "未还账" not in joined


def test_no_bypass_reminder_from_log_alone(sandbox, tmp_path):
    """bypass.log 有行但没有未还账的窗口：不再提醒（旧行为=有行就提、永不消账）。"""
    proj, _ = _workspace(tmp_path)
    (proj / ".regress" / "bypass.log").write_text(
        "2026-10-01T00:00:00 | bypass commit by t\n", encoding="utf-8")
    joined = "\n".join(reflection_check.check_context(str(proj)) or [])
    assert "bypass" not in joined
