"""门禁休眠与唤醒的测试（v2.8.36 批239，衰减律的门禁一侧）。

背景标本（2026-11-24 实测）：提交门禁 27 条拦截原因里 6 种全机零火、0 条退役——
规则只进不出。休眠给零火的规则一个不删规则的退场方式：不再拦第一次，违规一出现
就醒。这里钉住四件事：safety 永不休眠、唤醒必落盘、总开关一关行为回到从前、
影子模式只标记不动作。

端到端用例用子进程跑真实的门禁脚本，拿「同一命令串里既暂存又提交」当触发器——
它是门禁流程里最早的一条形式类规则，不需要清单与测试运行器就能触发。
"""
import json
import os
import time
from datetime import datetime, timedelta

import pytest

import gate_dormancy as gd
from gate_registry import DEMOTABLE_CLASSES, GATES

import test_pre_commit_guard as tpg

run_guard = tpg.run_guard


@pytest.fixture
def project(tmp_path):
    """与 test_pre_commit_guard 同款夹具：git 仓库 + .regress + 活跃清单。"""
    import subprocess as sp
    p = tmp_path / "proj"
    p.mkdir()
    sp.run(["git", "init", "-q"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(p), check=True)
    (p / "src").mkdir()
    (p / "src" / "app.js").write_text("x = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(p), check=True)
    sp.run(["git", "commit", "-q", "-m", "init"], cwd=str(p), check=True)
    rg = p / ".regress"
    (rg / "manifests").mkdir(parents=True)
    (rg / "config.json").write_text('{"strict": true}', encoding="utf-8")
    (rg / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: in-progress\ntier: S\nrollback: git revert 即回滚\n"
        "planned_changes: []\nactual_changes: []\n---\n", encoding="utf-8")
    return p

COMPOUND = "git add src/app.js && git commit -m 批x（R1）；1/1"
RULE = "compound_stage_commit"
# 这些规则一旦被误标成形式类，休眠面就会放过测试红、密钥、held-out 退化——逐条钉死。
SAFETY_CRITICAL = (
    "test_failed", "fragile_verify_failed", "fragile_point_open", "heldout_regression",
    "heldout_refreeze_needed", "secret_leak", "deps_vulnerable", "cross_session_clash",
    "no_test_runner",
    # 批256返修2：休眠放行后 emit_block 返回会落回 mine_list[0]（blocked 锚）——
    # 这条必须永远 safety，不得改出 safety 类
    "attribution_no_anchor",
)


def _bare_project(project, days_ago):
    """夹具项目去掉活跃清单（门禁走到后面按无清单放行），并铺一段「门禁评估过
    提交、目标规则零火」的历史。"""
    os.remove(project / ".regress" / "manifests" / "R1.md")
    base = datetime.now() - timedelta(days=days_ago)
    lines = [{"timestamp": (base + timedelta(days=days_ago * i / 5)).isoformat(timespec="seconds"),
              "event": "commit_passed", "manifest_id": f"R{i}"} for i in range(5)]
    (project / ".regress" / "history.jsonl").write_text(
        "\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return project


def _signals(project, **cfg):
    path = project / ".regress" / "config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    if cfg:
        config["signals"] = cfg
    else:
        config.pop("signals", None)
    path.write_text(json.dumps(config), encoding="utf-8")


def _events(project, event):
    return [e for e in tpg.read_history(project) if e.get("event") == event]


def _state(project):
    return gd.load_state(str(project / ".regress"))


def test_critical_rules_are_safety():
    for rid in SAFETY_CRITICAL:
        assert GATES[rid]["klass"] == "safety", rid
        assert GATES[rid]["retire_days"] == 0, rid
        assert GATES[rid]["klass"] not in DEMOTABLE_CLASSES, rid


def test_shadow_is_default_and_marks_but_blocks(project):
    """不写配置 = 影子模式：照拦，事件上带休眠标记，不唤醒、不写状态。"""
    _bare_project(project, 400)
    _signals(project)
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "提交被拦" in err
    blocked = [e for e in _events(project, "commit_blocked")
               if e.get("reason") == RULE]
    assert len(blocked) == 1
    assert blocked[0].get("dormant") is True
    assert blocked[0].get("dormant_shadow") is True
    assert not _events(project, "gate_woken")
    assert not (project / ".regress" / gd.STATE_NAME).exists()


def test_dormant_rule_passes_once_then_wakes(project):
    """on 模式：第一次违规放行（警示、commit_warned、gate_woken、唤醒落盘），
    第二次照拦。"""
    _bare_project(project, 400)
    _signals(project, gate_dormancy="on")
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 0, err
    assert "本次本该被拦" in err and RULE in err and "下一次同类违规照拦" in err
    assert not [e for e in _events(project, "commit_blocked") if e.get("reason") == RULE]
    warned = [e for e in _events(project, "commit_warned")
              if e.get("note") == f"gate_dormant:{RULE}"]
    assert len(warned) == 1
    woken = _events(project, "gate_woken")
    assert len(woken) == 1 and woken[0]["reason"] == RULE
    assert RULE in _state(project)["woken"]

    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "提交被拦" in err
    assert len([e for e in _events(project, "commit_blocked")
                if e.get("reason") == RULE]) == 1
    assert len(_events(project, "gate_woken")) == 1, "醒着的规则再违规不再记唤醒"


def test_woken_rule_sleeps_again_after_awake_days(project):
    """唤醒不是永久的：过了 awake_days 再零火，可以再睡。"""
    _bare_project(project, 400)
    state_path = project / ".regress" / gd.STATE_NAME
    stale = (datetime.now() - timedelta(days=100)).isoformat(timespec="seconds")
    state_path.write_text(json.dumps({"woken": {RULE: stale}}), encoding="utf-8")
    _signals(project, gate_dormancy="on")
    gd.forget(str(project / ".regress"))
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 0 and "本次本该被拦" in err


def test_safety_and_pinned_never_sleep(project):
    """safety 类在登记表里就不可休眠；配置还能把个别形式类规则钉住。"""
    now = datetime.now()
    row = {"retire_candidate": True}
    for rid in SAFETY_CRITICAL:
        assert gd._is_dormant(rid, row, {"woken": {}}, set(), 90, now) is False, rid
    assert gd._is_dormant("scan_missing", row, {"woken": {}}, set(), 90, now) is True

    _bare_project(project, 400)
    _signals(project, gate_dormancy="on", never_sleep=[RULE])
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "提交被拦" in err
    assert not _events(project, "gate_woken")


def test_short_window_never_sleeps(project):
    """观测窗不够 = 零火只是「还没来得及响」；完全没有历史更不算。"""
    _bare_project(project, 10)
    _signals(project, gate_dormancy="on")
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "本次本该被拦" not in err
    blocked = [e for e in _events(project, "commit_blocked") if e.get("reason") == RULE]
    assert blocked and "dormant" not in blocked[0] and "dormant_shadow" not in blocked[0]


def test_fired_rule_never_sleeps(project):
    """这条规则自己开过火（哪怕只有一次），就不算零火。"""
    _bare_project(project, 400)
    old = {"timestamp": (datetime.now() - timedelta(days=300)).isoformat(timespec="seconds"),
           "event": "commit_blocked", "manifest_id": "", "reason": RULE}
    with open(project / ".regress" / "history.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(old) + "\n")
    _signals(project, gate_dormancy="on")
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "本次本该被拦" not in err


def test_kill_switch_restores_block(project):
    """总开关：config signals.decay=off 或环境变量 RG_SIGNAL_DECAY=off——
    不判定，拦截事件上不带任何休眠字段。"""
    _bare_project(project, 400)
    _signals(project, gate_dormancy="on", decay="off")
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "提交被拦" in err and "本次本该被拦" not in err
    blocked = [e for e in _events(project, "commit_blocked") if e.get("reason") == RULE]
    assert blocked and "dormant" not in blocked[0] and "dormant_shadow" not in blocked[0]
    assert not _events(project, "gate_woken")

    _signals(project, gate_dormancy="on")
    gd.forget(str(project / ".regress"))
    code, err, _ = run_guard(COMPOUND, project, extra_env={"RG_SIGNAL_DECAY": "off"})
    assert code == 2 and "本次本该被拦" not in err


def test_bad_config_falls_back_to_shadow(project):
    """模式写了个不认识的词：按影子模式处理——只标记，不放行。"""
    _bare_project(project, 400)
    _signals(project, gate_dormancy="yes-please")
    code, err, _ = run_guard(COMPOUND, project)
    assert code == 2 and "本次本该被拦" not in err
    assert gd.gate_mode(str(project / ".regress")) == "shadow"


def test_dormancy_reads_history_once_per_run(project, monkeypatch):
    """门禁一次运行里多条规则先后判定，历史只读一遍；判定本身不拖热路径。"""
    import history
    calls = []
    real = history.gate_signals

    def counting(regress_dir):
        calls.append(regress_dir)
        return real(regress_dir)

    monkeypatch.setattr(history, "gate_signals", counting)
    _bare_project(project, 400)
    rd = str(project / ".regress")
    gd.forget()
    started = time.perf_counter()
    for _ in range(6):
        assert RULE in gd.dormant_set(rd)
    elapsed = time.perf_counter() - started
    assert len(calls) == 1
    assert elapsed < 0.5, f"六次判定用了 {elapsed:.3f}s"


def test_corrupt_state_and_bad_wake_stamp_are_safe(tmp_path):
    """状态文件写坏了按「没醒过」处理——下次违规会重写；唤醒时间戳写坏了同理。"""
    assert gd.load_state(str(tmp_path)) == {"woken": {}}
    (tmp_path / gd.STATE_NAME).write_text("{坏的", encoding="utf-8")
    assert gd.load_state(str(tmp_path)) == {"woken": {}}
    now = datetime.now()
    assert gd._is_dormant("scan_missing", {"retire_candidate": True},
                          {"woken": {"scan_missing": "不是时间"}}, set(), 90, now) is True


def test_consume_pass_is_one_shot():
    """放行牌只管紧随其后的那一次拦截；新的拦截记录会作废上一张没被消费的牌。"""
    gd._PASS["reason"] = "scan_missing"
    assert gd.consume_pass() is True
    assert gd.consume_pass() is False
