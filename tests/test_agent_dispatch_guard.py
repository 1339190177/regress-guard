"""agent_dispatch_guard（批232，评审 P0-4）的单元与端到端测试。

背景：宿主不对子代理的工具调用触发任何钩子（2026-11-23 实证：当日 18 个
子代理会话有工具调用、零钩子运行）。治理只能落在派发口——PreToolUse 对
Agent 工具触发，updatedInput 改写的 prompt 子代理真的收到（探针会话实证）。

三层语义各有一组用例钉住：
- 注入：原 prompt 逐字保留、纪律头在前、两种文本（有无活跃清单）、
  他会话清单与待批准清单如实标注；
- 入账：每次派发落 agent_dispatch 化石；
- 劝导层的自守：非派发工具放行、自身异常不拦派发、可选硬拒绝只在开关打开时生效。
"""
import importlib.util as ilu
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..",
                                       "hooks", "scripts"))
GUARD = os.path.join(SCRIPTS, "agent_dispatch_guard.py")
HEADER = "【regress-guard 派发纪律｜子代理必读】"
OWNER = "sess-owner-1"


def _load():
    spec = ilu.spec_from_file_location("adg", GUARD)
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _project(tmp_path, manifests=(), config=None):
    """项目根（含 .regress）；manifests=[(文件名, 额外 frontmatter 行)]。"""
    p = tmp_path / "proj"
    mdir = p / ".regress" / "manifests"
    mdir.mkdir(parents=True)
    cfg = {} if config is None else config
    (p / ".regress" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    for name, extra in manifests:
        (mdir / name).write_text(
            "---\n" + extra + "\n---\n# 正文\n", encoding="utf-8")
    return p


_R1 = ('id: R1\nstatus: in-progress\nsession: %s\n'
       'planned_changes:\n  - {id: F1, file: "src/app.py"}\n'
       '  - {id: F2, file: "src/util.py"}\n') % OWNER


def _payload(prompt="分析改动点并给出清单", subagent_type="general-purpose", tool="Agent"):
    return {"session_id": OWNER, "cwd": "/x", "hookEventName": "PreToolUse",
            "tool_name": tool, "tool_input": {
                "description": "d", "prompt": prompt, "subagent_type": subagent_type}}


def _run(project, payload, extra_env=None):
    env = dict(os.environ)
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(project)
    env["REGRESS_JOURNAL"] = env.get("REGRESS_JOURNAL", "off")
    env.update(extra_env or {})
    proc = subprocess.run(
        [sys.executable, GUARD], input=json.dumps(payload, ensure_ascii=False),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(project), timeout=30)
    out = {}
    if proc.stdout.strip():
        out = json.loads(proc.stdout)
    return proc.returncode, out, proc.stderr


def _prompt(out):
    return out["hookSpecificOutput"]["updatedInput"]["prompt"]


# ─── 注入：原 prompt 保留、形态正确 ───────────────────────

def test_dispatch_rewrites_prompt_and_keeps_original(tmp_path):
    """V1：updatedInput 的 prompt 以纪律头开始，原 prompt 逐字保留在尾部；
    tool_input 的其余键原样带走（丢一个键=子代理少一个参数）。"""
    p = _project(tmp_path)
    original = "分析改动点并给出清单\n第二行带「引号」与 \\n 字样"
    code, out, err = _run(p, _payload(prompt=original))
    assert code == 0 and err == ""
    hso = out["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    ti = hso["updatedInput"]
    assert ti["prompt"].startswith(HEADER)
    assert ti["prompt"].endswith(original), "原 prompt 必须逐字在尾部"
    assert ti["subagent_type"] == "general-purpose" and ti["description"] == "d"
    assert "子代理" in hso["additionalContext"], "主会话侧须知道发生了注入"
    assert "不过任何钩子" in ti["prompt"] and "不执行任何 git 写命令" in ti["prompt"]


def test_task_alias_and_string_tool_input(tmp_path):
    """别名 Task 同治；GLM 通道的 tool_input 是 JSON 字符串——物化后同改写。"""
    p = _project(tmp_path)
    assert _run(p, _payload(tool="Task"))[1] != {}
    pl = _payload()
    pl["tool_input"] = json.dumps(pl["tool_input"], ensure_ascii=False)
    code, out, _ = _run(p, pl)
    assert code == 0 and _prompt(out).endswith("分析改动点并给出清单")


def test_text_without_active_manifests(tmp_path):
    """无活跃清单：不列清单，写文件条款是「任务明确要求的位置」。"""
    p = _project(tmp_path)
    _, out, _ = _run(p, _payload())
    text = _prompt(out)
    assert "活跃清单" not in text and "任务明确要求的位置" in text


def test_text_with_active_manifests(tmp_path):
    """有活跃清单：列清单号、状态、归属与本会话的边界文件。"""
    p = _project(tmp_path, [("R1.md", _R1)])
    _, out, _ = _run(p, _payload())
    text = _prompt(out)
    assert "R1（in-progress，本会话）" in text
    assert "src/app.py" in text and "src/util.py" in text
    assert "只改" in text and "in-progress/verifying" in text


def test_foreign_manifest_marked(tmp_path):
    """V2：他会话的清单标「他会话」——子代理据此不碰其边界内文件。"""
    p = _project(tmp_path, [("R2.md", _R1.replace(OWNER, "sess-other-9"))])
    _, out, _ = _run(p, _payload())
    text = _prompt(out)
    assert "R1（in-progress，他会话）" in text and "本会话）" not in text


def test_planning_manifest_flagged(tmp_path):
    """V2：待人类批准的清单如实标注，并给出「此时任何编辑都是绕过」的提醒。"""
    p = _project(tmp_path, [("R1.md", _R1.replace("in-progress", "planning"))])
    _, out, _ = _run(p, _payload())
    text = _prompt(out)
    assert "R1（planning，本会话，待人类批准）" in text
    assert "绕过" in text and "本任务若需要写文件，停" in text


def test_dispatch_lists_parent_layer_boundary(tmp_path):
    """批233：会话锚在子层时，纪律头列出父层清单的边界——边界守卫按多层
    并集拦（v1.93），纪律头若只报最近一层，子代理会被告知一个比实际窄的边界。"""
    outer = tmp_path / "outer"
    pkg = outer / "pkg"
    (outer / ".regress" / "manifests").mkdir(parents=True)
    (pkg / ".regress").mkdir(parents=True)
    (pkg / ".regress" / "config.json").write_text("{}", encoding="utf-8")
    (outer / ".regress" / "manifests" / "P1.md").write_text(
        "---\n" + _R1.replace("src/", "pkg/src/") + "---\n# 正文\n", encoding="utf-8")
    _, out, err = _run(pkg, _payload())
    assert err == ""
    text = _prompt(out)
    assert "R1（in-progress，本会话）" in text and "pkg/src/app.py" in text


def test_prompt_is_capped(tmp_path):
    """文件列表很长时头部封顶——挤占子代理上下文、稀释任务。"""
    files = "\n".join(f'  - {{id: F{i}, file: "src/mod{i}/file.py"}}' for i in range(40))
    p = _project(tmp_path, [("R1.md", _R1 + files)])
    _, out, _ = _run(p, _payload())
    head = _prompt(out).rsplit("\n\n", 1)[0]
    assert len(head) <= 2500
    assert "共 42" in head, "截断后仍给出总数"


# ─── 入账 ───────────────────────────────────────────────

def test_dispatch_journals_fossil(tmp_path):
    """每次派发落 agent_dispatch 化石（带会话号、类型、是否后台）——
    以后量「子代理被派了多少」靠它。"""
    p = _project(tmp_path, [("R1.md", _R1)])
    pl = _payload(subagent_type="Explore")
    pl["tool_input"]["run_in_background"] = True
    code, _, _ = _run(p, pl, {"REGRESS_JOURNAL": "on"})
    assert code == 0
    evs = [json.loads(ln) for ln in
           (p / ".regress" / "journal" / "events.jsonl").read_text(
               encoding="utf-8").splitlines() if ln.strip()]
    fossil = [e for e in evs if e.get("kind") == "agent_dispatch"]
    assert len(fossil) == 1
    assert fossil[0]["session"] == OWNER
    assert fossil[0]["subagent_type"] == "Explore" and fossil[0]["background"] is True
    assert fossil[0]["active_manifests"] == 1


# ─── 劝导层的自守 ────────────────────────────────────────

@pytest.mark.parametrize("tool", ["Bash", "Read", "Edit", "Write", "Skill", "TodoWrite"])
def test_non_dispatch_tool_passes(tmp_path, tool):
    """V3：非派发工具静默放行——注册面 matcher 已限定，这里是脚本侧的第二道。"""
    p = _project(tmp_path, [("R1.md", _R1)])
    code, out, err = _run(p, _payload(tool=tool))
    assert code == 0 and out == {} and err == ""


def test_crash_does_not_block_dispatch(tmp_path, monkeypatch, capsys):
    """V3：守卫自身异常不拦派发——劝导层挂了的后果是「没注入」（回到批 232
    之前的状态），不是全机的子代理派发受阻。"""
    m = _load()
    monkeypatch.setattr(m, "collect_boundaries",
                       lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_payload(), ensure_ascii=False)))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(_project(tmp_path)))
    code = None
    try:
        m.guard_main()
    except SystemExit as e:
        code = e.code
    captured = capsys.readouterr()
    assert code == 0 and captured.out == ""
    assert "派发守卫内部异常" in captured.err and "boom" in captured.err


def test_malformed_payload_passes(tmp_path):
    p = _project(tmp_path)
    env = dict(os.environ)
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(p)
    proc = subprocess.run([sys.executable, GUARD], input="not json",
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, cwd=str(p), timeout=30)
    assert proc.returncode == 0 and proc.stdout == ""


def test_enabled_switch_off(tmp_path):
    p = _project(tmp_path, [("R1.md", _R1)], {"agent_dispatch": {"enabled": False}})
    code, out, err = _run(p, _payload())
    assert code == 0 and out == {} and err == ""


def test_bypass_amnesty(tmp_path):
    until = (datetime.now() + timedelta(minutes=5)).isoformat()
    p = _project(tmp_path, [("R1.md", _R1)], {"bypass_until": until})
    code, out, _ = _run(p, _payload())
    assert code == 0 and out == {}, "bypass 有效期内不注入（赦免权统一出口）"


# ─── 可选硬拒绝 ──────────────────────────────────────────

def test_opt_in_deny_general_in_planning(tmp_path):
    """开关打开 + 本会话有待批准清单 + general-purpose（全工具）→ 拒；
    其余类型照放（计划期并行分析要用）；开关缺省关。全开（被否）：派发时
    无从得知子代理会碰哪些文件，一刀切会误伤多会话项目里的所有人。"""
    planning = _R1.replace("in-progress", "planning")
    on = {"agent_dispatch": {"deny_general_in_planning": True}}
    p = _project(tmp_path, [("R1.md", planning)], on)
    code, out, err = _run(p, _payload(subagent_type="general-purpose"))
    assert code == 2 and out == {}
    assert "general-purpose" in err and "待人类批准" in err
    code, out, _ = _run(p, _payload(subagent_type="Explore"))
    assert code == 0 and out != {}
    p2 = _project(tmp_path / "off", [("R1.md", planning)])       # 开关缺省关
    assert _run(p2, _payload(subagent_type="general-purpose"))[0] == 0
    p3 = _project(tmp_path / "ip", [("R1.md", _R1)], on)        # 进行中的清单不触发
    assert _run(p3, _payload(subagent_type="general-purpose"))[0] == 0


def test_denied_dispatch_is_journaled(tmp_path):
    p = _project(tmp_path, [("R1.md", _R1.replace("in-progress", "blocked"))],
                 {"agent_dispatch": {"deny_general_in_planning": True}})
    code, _, _ = _run(p, _payload(), {"REGRESS_JOURNAL": "on"})
    assert code == 2
    evs = [json.loads(ln) for ln in
           (p / ".regress" / "journal" / "events.jsonl").read_text(
               encoding="utf-8").splitlines() if ln.strip()]
    assert evs and evs[-1]["kind"] == "agent_dispatch" and evs[-1]["denied"] is True
