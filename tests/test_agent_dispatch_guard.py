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


# ─── v2.8.42（批245）：派发口注入验收小头 ──────────────────────────────
# 子代理内部不过任何钩子——它手里唯一能自证的东西就是验收行。但注入的是边界
# 不是任务（顾问预审：派发口的任务说明最容易变成新的噪声源）。

_R9 = ('id: R9\nstatus: in-progress\nsession: %s\n'
       'planned_changes:\n  - {id: F1, file: "src/pay.py"}\n') % OWNER
_ROWS = [
    "- When 调用支付，则 返回 200（验：pytest tests/test_pay.py -q）",
    "- When 金额为负，则 拒绝（验：pytest tests/test_pay.py -q -k negative）",
    "- When 重复提交，则 幂等（验：pytest tests/test_pay.py -q -k idem）",
    "- When 第四条，则 结果四（验：echo 4）",
    "- When 第五条，则 结果五（验：echo 5）",
]


def _with_body(path, frontmatter, rows):
    body = "\n## 验收标准（EARS）\n\n" + "\n".join(rows) + "\n" if rows else ""
    path.write_text("---\n" + frontmatter + "---\n\n# 正文\n" + body, encoding="utf-8")


def _injected(result, original):
    """_run 返回 (退出码, 输出, stderr)；取出纪律头（总长减去尾部原样的任务说明）。"""
    text = _prompt(result[1])
    assert text.endswith(original), "原任务说明逐字保留在尾部"
    return text[:len(text) - len(original)]


def test_dispatch_injects_acceptance_rows(tmp_path):
    """任务说明提到了清单里的文件：注入该清单的验收行（至多三条），并写明
    验收行是边界不是任务目标。"""
    p = _project(tmp_path)
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    original = "改一下 src/pay.py 的重试逻辑，只动这一处"
    head = _injected(_run(p, _payload(original)), original)
    assert "验收边界（R9）" in head and "验收行是边界不是任务目标" in head
    assert "与任务说明冲突时以清单为准" in head
    for row in _ROWS[:3]:
        assert row in head, row
    assert _ROWS[3] not in head and "另有 2 条" in head
    assert sum(1 for ln in head.splitlines() if ln.lstrip().startswith("- When")) == 3
    assert "验：pytest" in head, "验收行自带验证命令"


def test_dispatch_injects_nothing_without_rows_or_for_foreign_manifests(tmp_path):
    """没有验收行不注入空壳；他会话的清单不注入；任务说明没提文件且有多份清单时只列清单号。"""
    original = "看看 src/pay.py 怎么改"
    p = _project(tmp_path)
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9, [])
    head = _injected(_run(p, _payload(original)), original)
    assert "验收边界" not in head and "R9" in head, "边界清单里照常列出它"

    foreign = _project(tmp_path / "foreign")
    _with_body(foreign / ".regress" / "manifests" / "R9.md",
               _R9.replace(OWNER, "sess-someone-else"), _ROWS)
    head = _injected(_run(foreign, _payload(original)), original)
    assert "验收边界" not in head and "返回 200" not in head, "他会话的判据不给子代理"

    two = _project(tmp_path / "two")
    _with_body(two / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    _with_body(two / ".regress" / "manifests" / "R10.md",
               _R9.replace("R9", "R10").replace("src/pay.py", "src/cart.py"), _ROWS[:1])
    head = _injected(_run(two, _payload("总结一下现状")), "总结一下现状")
    assert "验收边界" not in head and "本会话进行中的清单：" in head
    assert "R9" in head and "R10" in head
    head = _injected(_run(two, _payload("总结一下 src/cart.py")), "总结一下 src/cart.py")
    assert "验收边界（R10）" in head and "验收边界（R9）" not in head


def test_dispatch_injection_is_bounded(tmp_path):
    """验收行很多很长：每份清单至多三条、整段封顶，任务说明不被挤出去。"""
    p = _project(tmp_path)
    rows = [f"- When 第{i}种情形并且这一行写得非常长非常长非常长非常长非常长非常长非常长，"
            f"则 结果{i}（验：echo {i}）" for i in range(40)]
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9, rows + rows[:3])   # 含重复行
    original = "改 src/pay.py"
    head = _injected(_run(p, _payload(original)), original)
    assert sum(1 for ln in head.splitlines() if ln.lstrip().startswith("- When")) == 3
    assert "另有" in head and len(head) < 2600, len(head)
    # 解析不了的清单不拖累派发：守卫照样输出纪律头
    (p / ".regress" / "manifests" / "broken.md").write_text("---\nstatus: [没闭合\n---\n", encoding="utf-8")
    assert _prompt(_run(p, _payload(original))[1]).endswith(original)


def test_dispatch_long_row_keeps_its_verify_command(tmp_path):
    """验收行很长：截中段——判据留头、验证命令留尾，并让人看得出截过。
    半截的验证命令比不给更坏：子代理照着跑会得到一个与判据无关的结果。"""
    p = _project(tmp_path)
    tail = "（验：pytest tests/test_pay.py -q -k slow_case）"
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9,
               ["- When " + "很长的判据" * 40 + "，则 结果" + tail])
    head = _injected(_run(p, _payload("改 src/pay.py")), "改 src/pay.py")
    (line,) = [ln for ln in head.splitlines() if ln.lstrip().startswith("- When")]
    assert "…" in line and len(line) <= len("     - ") + 240
    assert line.endswith(tail) and "slow_case" in line
    assert line.lstrip().startswith("- When 很长的判据")


def test_dispatch_offers_unverified_rows_first(tmp_path):
    """勾过的验收行是主会话验过的：欠着的排前面，「另有」只数没勾的。"""
    p = _project(tmp_path)
    mf = p / ".regress" / "manifests" / "R9.md"
    original = "改 src/pay.py"

    def offered(rows):
        _with_body(mf, _R9, rows)
        head = _injected(_run(p, _payload(original)), original)
        return ([ln for ln in head.splitlines() if ln.lstrip().startswith("- When")], head)

    lines, head = offered([r + " ✅" for r in _ROWS[:2]] + _ROWS[2:])
    assert len(lines) == 3 and all(owed in ln for owed, ln in zip(_ROWS[2:], lines))
    assert not any("✅" in ln for ln in lines) and "另有" not in head, "欠的正好三条"
    lines, head = offered([_ROWS[0] + " ✅"] + _ROWS[1:])
    assert all(owed in ln for owed, ln in zip(_ROWS[1:4], lines)) and "另有 1 条未验" in head


def test_dispatch_matches_line_refs_and_directory_boundaries(tmp_path):
    """任务说明带行号（src/pay.py:120）、边界是目录通配：都算提到了清单的文件。"""
    p = _project(tmp_path)
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    original = "看看 src/pay.py:120 附近的重试。"
    head = _injected(_run(p, _payload(original)), original)
    assert "验收边界（R9）" in head

    globbed = _project(tmp_path / "glob")
    fm = ('id: R9\nstatus: in-progress\nsession: %s\nboundary:\n  include:\n'
          '  - src/pay/*.py\n') % OWNER
    _with_body(globbed / ".regress" / "manifests" / "R9.md", fm, _ROWS)
    original = "改 src/pay/retry.py 的退避"
    head = _injected(_run(globbed, _payload(original)), original)
    assert "验收边界（R9）" in head
    # 同名前缀不算：src/pay.py 不在 src/pay/ 目录里
    head = _injected(_run(globbed, _payload("看看 src/pay.py")), "看看 src/pay.py")
    assert "验收边界" not in head


def test_dispatch_finds_manifests_on_ancestor_roots(tmp_path):
    """双层布局（子仓一层、主仓一层各一份 .regress）：验收小头的清单范围与
    边界清单同口径——祖先链上各 .regress 根取并集。只看最近一层会漏掉主仓
    那份写了验收行的清单，而边界清单里列得出它：子代理被告知的边界与拿到的
    判据就对不上了。"""
    top = tmp_path / "main"
    sub = _project(tmp_path / "main" / "pkg", [("R1.md", _R1)])     # 最近一层，没有验收行
    (top / ".regress" / "manifests").mkdir(parents=True)
    _with_body(top / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    original = "改一下 src/pay.py 的重试逻辑"
    head = _injected(_run(sub, _payload(original)), original)
    assert "验收边界（R9）" in head and "返回 200" in head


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


# ─── 批252→批253 A7：review-54 派发自动附审查范围与预算（inject_review_probes
# 缺省真；批253 把前置审法替换为「演练归实现方 + 40 步预算」版）──

_BRIEF = ("【审查范围与预算｜review-54】演练归实现方：不自行搭建隔离副本演练、不跑六类对抗；"
          "只核对实现方留在清单 rehearsal.evidence 的证据是否自洽（可复跑其中不超过 60 秒的"
          "机器探针），再读 diff 与直接关联测试、被改导出的调用方。读文件先 rg 定位再按行段读，"
          "不整读超过 400 行的文件；看日志先 tail／rg，不回显整份。40 步内收尾：到限按已确认"
          "内容出结论，未看的写进「未能确认」。")


def test_review_probe_brief_verbatim():
    """注入段逐字锁：模块常量与这里拼出的原文逐字节一致（勿改写、勿翻译）。"""
    m = _load()
    assert m.REVIEW_PROBE_BRIEF == _BRIEF
    assert "\n" not in m.REVIEW_PROBE_BRIEF, "探针审法是单行整段"


def test_review_probe_brief_key_phrases():
    """批253 A7 验收：范围与预算的关键词在场，旧审法的演练指引退场。"""
    m = _load()
    assert "不自行搭建隔离副本演练" in m.REVIEW_PROBE_BRIEF
    assert "40 步内收尾" in m.REVIEW_PROBE_BRIEF
    assert "隔离副本演练→" not in m.REVIEW_PROBE_BRIEF


def test_review54_injection_appends_probe_brief(tmp_path):
    """review-54：注入含探针审法整段、单行、在原注入（纪律头+验收小头）之后、
    原任务说明之前。"""
    p = _project(tmp_path)
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    original = "改一下 src/pay.py 的重试逻辑，只动这一处"
    head = _injected(_run(p, _payload(original, subagent_type="review-54")),
                     original)
    assert _BRIEF in head and head.rstrip("\n").endswith(_BRIEF)
    (line,) = [ln for ln in head.splitlines() if "审查范围与预算" in ln]
    assert line == _BRIEF, "探针审法是单独一行"
    assert "不自行搭建隔离副本演练" in head and "40 步内收尾" in head
    assert "隔离副本演练→" not in head
    assert head.index("验收边界（R9）") < head.index(_BRIEF), "在原注入之后"
    text = _prompt(_run(p, _payload(original, subagent_type="review-54"))[1])
    assert text.endswith(original), "原任务说明仍逐字在尾部"


def test_other_types_and_switch_off_byte_identical(tmp_path):
    """其它派发类型的注入文本与改前逐字节一致；review-54 关掉开关后与其它
    类型逐字节一致（=改前同形）；开关显式 true 照常追加。"""
    original = "改 src/pay.py"
    p = _project(tmp_path)
    _with_body(p / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    head_gp = _injected(_run(p, _payload(original)), original)
    head_explore = _injected(_run(p, _payload(original, subagent_type="Explore")),
                             original)
    assert head_gp == head_explore, "非 review-54 类型之间一致且都不带审法"
    assert _BRIEF not in head_gp

    head_r54 = _injected(_run(p, _payload(original, subagent_type="review-54")),
                         original)
    # head 都带 build_updated_input 的分隔换行（header+\n+原 prompt）；
    # 各剥掉最后一个换行即还原注入头本体：gp 本体 + 审法整段
    assert head_r54[:-1] == head_gp[:-1] + _BRIEF + "\n"

    p_off = _project(tmp_path / "off",
                     config={"agent_dispatch": {"inject_review_probes": False}})
    _with_body(p_off / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    head_off = _injected(_run(p_off, _payload(original, subagent_type="review-54")),
                         original)
    assert head_off == head_gp, "开关为假：review-54 注入与其它类型逐字节一致"

    p_on = _project(tmp_path / "on",
                    config={"agent_dispatch": {"inject_review_probes": True}})
    _with_body(p_on / ".regress" / "manifests" / "R9.md", _R9, _ROWS)
    head_on = _injected(_run(p_on, _payload(original, subagent_type="review-54")),
                        original)
    assert head_on == head_r54, "开关显式 true 与缺省同形"
