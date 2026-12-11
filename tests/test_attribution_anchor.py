"""批256（v2.8.53）提交归因收紧的场景矩阵：_message_ref_done 与兜底顺序。

24 例（S1-S20、N1-N3；编号缺位无 S11——沿隔离矩阵 gate-lab/run.sh 的场景号；
S16-S20 为审查返修轮补：普通词标题、blocked 胜者回落、blocked＋provisional
块不当锚、通用件不算夹带。S21-S22 为返修2轮补：done 借号同样过 skip 闸、
id 行带尾注照常借号）。
行为口径：信息里的清单号只认「done 清单的收尾提交」（四条采信条件全中）；
兜底顺序 证据 → 信息清单号 → provisional（blocked 不算）→ 第一个非
planning/blocked → planning → 全是 blocked 时 attribution_no_anchor 指引性
拦截；blocked 永不当锚；借号放行不重写清单文件。
改前基线上的红绿对照记录在清单 REGRESS-2026-256 的实施记录里。
"""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "scripts", "lib"))

from test_pre_commit_guard import (  # noqa: E402
    _mk_project, _passing_runner, _skipping_runner, _stage,
    _write_manifest_named, run_guard, read_history)

_mk_project, _passing_runner, _skipping_runner, _stage, \
    _write_manifest_named, run_guard, read_history  # noqa: F401 夹具导入面


def _man(pid, status, ticked, declared, prov=False):
    """场景夹具清单（照隔离矩阵 gate-lab/run.sh 的 man()，lab 换成说得通的话）。

    planning 的 approved.at 留空；验收行只在「已勾」场景带 ✅ 已验。
    prov=True 加顶层 provisional 块（照 plan_approve._set_provisional 的写法，
    S18/S19 用：--provisional 临行后又 --block，块还在而 status 已 blocked）。
    """
    at = "" if status == "planning" else "2026-12-10T00:00:00"
    tick = " ✅ 已验" if ticked else ""
    rows = "".join(
        '  - id: F%d\n    file: "%s"\n    type: method-logic\n    reason: "场景夹具"\n'
        % (i + 1, f) for i, f in enumerate(declared))
    prov_block = ("provisional:\n"
                  "  at: '2026-12-10T00:00:00'\n"
                  "  advisor: lab\n") if prov else ""
    return ("---\n"
            "id: %s\n"
            'requirement: "归因场景夹具"\n'
            "status: %s\n"
            "tier: M\n"
            'rollback: "git revert"\n'
            "understood_intent:\n"
            '  复述: "归因场景夹具"\n'
            '  边界: "只造归因需要的字段"\n'
            '  判据: "门禁对真实载荷的退出码"\n'
            "scan:\n"
            '  entry: "hooks/scripts/pre_commit_guard.py 的 _attribute_mine"\n'
            '  test: "python3 -m pytest tests/test_attribution_anchor.py -q"\n'
            '  card: "无"\n'
            "approved:\n"
            '  at: "%s"\n'
            '  note: "场景夹具"\n'
            "%s"
            "planned_changes:\n"
            "%s"
            "actual_changes: []\n"
            "self_review:\n"
            '  计划外: "无"\n'
            '  调试残留: "无"\n'
            "boundary:\n"
            "  include:\n"
            '    - "src/**"\n'
            "---\n"
            "\n"
            "## 验收标准\n"
            "\n"
            "- When 做事，则成（验：true）%s\n"
            "\n"
            "## 深查节\n"
            "\n"
            "- 反问一·验证位错位：验证位是门禁脚本对真实载荷的退出码与 history，"
            "不是读代码推断\n"
            "- 反问二·判据外推：只看归因这一个分支的结果，不外推成门禁全量行为正确\n"
            "- 反问三·心虚探测：最没底的是夹具是否满足门禁其余检查，"
            "所以先取改前基线再下结论\n"
            "\n"
            "## 脆弱点\n"
            "\n"
            "### FP1: 夹具与真实仓库有差距（kind: oracle）\n"
            'verify: python3 -c "print(1)"\n') % (pid, status, at, prov_block,
                                                  rows, tick)


def _scene(tmp_path, name, mans, staged, runner=_passing_runner):
    """一个用例一个独立项目。mans: (文件名, 全 ID, 状态, 已勾, [声明文件])；
    staged: (相对路径, 内容或 None)——None 表示文件已存在只暂存。夹具清单不写
    session 字段。runner 可换（S21 用 _skipping_runner 钉 done 借号的 skip 闸）。"""
    p = _mk_project(tmp_path / name)
    (p / ".regress" / "manifests" / "R1.md").unlink()
    runner(p)
    for fname, pid, status, ticked, declared in mans:
        _write_manifest_named(p, fname, _man(pid, status, ticked, declared))
    for rel, content in staged:
        _stage(p, rel, content)
    return p


def _last_blocked(p):
    ev = [e for e in read_history(p) if e.get("event") == "commit_blocked"]
    return ev[-1] if ev else {}


def _notes(p, name):
    return [e for e in read_history(p)
            if e.get("event") == "note" and e.get("note") == name]


# ─── S 系（旧式纯数字编号）──────────────────────────────────

def test_s1_wip_owner_beats_done_ref(tmp_path):
    """真实属主是在途未勾验收的 901，信息里写 902：证据优先，不借号。"""
    p = _scene(tmp_path, "s1", [
        ("901-x.md", "REGRESS-901", "in-progress", False, ["src/a.py"]),
        ("902-x.md", "REGRESS-902", "done", True, ["src/b.py"]),
    ], [("src/a.py", "a\n")])
    code, err, _ = run_guard('git commit -m "feat: s1 (902)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-901"
    assert not _notes(p, "attribution_by_message_ref")


def test_s2_done_closing_commit_borrowed_by_ref(tmp_path):
    """合法收尾：903 已完成、声明 src/c.py，清单文件随提交；邻居 900 blocked。"""
    p = _scene(tmp_path, "s2", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)])
    mf = p / ".regress" / "manifests" / "903-x.md"
    before = mf.read_bytes()
    code, err, _ = run_guard('git commit -m "feat: s2 (903)；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1 and refs[-1]["manifest_id"] == "REGRESS-903", refs
    assert refs[-1].get("tightened") == "done+declared+manifest-staged"
    # 借号放行不重写清单（done_not_restamped）：收尾提交刚把它提交出去，
    # update_frontmatter 若再写它，文件当场变脏（重排 YAML 还会剥引号）
    assert mf.read_bytes() == before
    # 放行留痕：done_not_restamped 事件在 history 里可查
    assert _notes(p, "done_not_restamped")


def test_s3_all_blocked_blocks_with_guidance(tmp_path):
    """全部候选都是 blocked，信息里没有清单号：attribution_no_anchor＋出路。"""
    p = _scene(tmp_path, "s3", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
    ], [("src/a.py", "a\n")])
    code, err, _ = run_guard('git commit -m "feat: s3；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"
    assert "出路" in err


def test_s4_planning_sole_candidate_still_anchored(tmp_path):
    """只有一份 planning 清单（对照原版行为）：planning 仍是最后的锚。"""
    p = _scene(tmp_path, "s4", [
        ("904-x.md", "REGRESS-904", "planning", False, ["src/a.py"]),
    ], [("src/a.py", "a\n")])
    code, err, _ = run_guard('git commit -m "feat: s4；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-904"


def test_s4b_planning_ref_rejected_conservatively(tmp_path):
    """planning 清单的信息号不能借（只认 done）——归因仍落 planning 锚。"""
    p = _scene(tmp_path, "s4b", [
        ("904-x.md", "REGRESS-904", "planning", False, ["src/a.py"]),
    ], [("src/a.py", "a\n")])
    code, err, _ = run_guard('git commit -m "feat: s4b (904)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-904"
    assert not _notes(p, "attribution_by_message_ref")


def test_s5_missing_manifest_file_rejected(tmp_path):
    """事后搭车：清单已收尾，这次不带清单文件——借号不采信并登记原因。"""
    p = _scene(tmp_path, "s5", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n")])
    code, err, _ = run_guard('git commit -m "feat: s5 (903)；1/1"', p)
    assert code == 2, err
    assert _notes(p, "message_ref_rejected")
    why = _notes(p, "message_ref_rejected")[-1].get("why") or ""
    # 「清单」＋「暂存」对「暂存文件不在声明里」同样成立，分不开——钉具体那句
    assert "没有随本次提交暂存" in why, why
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"


def test_s6_smuggling_done_files_not_credited(tmp_path):
    """夹带：暂存里有 901 声明的 src/a.py，信息写 902——证据优先。"""
    p = _scene(tmp_path, "s6", [
        ("901-x.md", "REGRESS-901", "in-progress", False, ["src/a.py"]),
        ("902-x.md", "REGRESS-902", "done", True, ["src/b.py"]),
    ], [("src/a.py", "a\n"), ("src/b.py", "b\n")])
    code, err, _ = run_guard('git commit -m "feat: s6 (902)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-901"
    assert not _notes(p, "attribution_by_message_ref")


def test_s7_blocked_winner_yields_to_done_ref(tmp_path):
    """打分胜者是 blocked：900 也声明了 src/c.py，但这次是 903 的收尾提交。"""
    p = _scene(tmp_path, "s7", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["src/c.py", "vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)])
    mf = p / ".regress" / "manifests" / "903-x.md"
    before = mf.read_bytes()
    code, err, _ = run_guard('git commit -m "feat: s7 (903)；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1 and refs[-1]["manifest_id"] == "REGRESS-903", refs
    assert mf.read_bytes() == before  # 借号放行不重写清单


def test_s8_inprogress_checked_passes_normally(tmp_path):
    """正常在途交付：905 验收已勾，清单文件随提交（回归对照：应照旧放行）。"""
    p = _scene(tmp_path, "s8", [
        ("905-x.md", "REGRESS-905", "in-progress", True, ["src/a.py"]),
    ], [("src/a.py", "a\n"), (".regress/manifests/905-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s8 (905)；1/1"', p)
    assert code == 0, err
    passed = [e for e in read_history(p) if e.get("event") == "commit_passed"]
    assert passed[-1]["manifest_id"] == "REGRESS-905"
    assert not _notes(p, "attribution_by_message_ref")


def test_s9_undeclared_stowaway_rejected(tmp_path):
    """夹带未声明文件：903 声明 src/c.py，另带一个谁都没声明的 src/other.py。"""
    p = _scene(tmp_path, "s9", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), ("src/other.py", "o\n"),
        (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s9 (903)；1/1"', p)
    assert code == 2, err
    assert _notes(p, "message_ref_rejected")
    why = _notes(p, "message_ref_rejected")[-1].get("why") or ""
    assert "声明" in why, why
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"


def test_s10_blocked_neighbor_no_longer_hijacks(tmp_path):
    """planning 与 blocked 并存：blocked 邻居不再劫持归因（006/005 病根）。"""
    p = _scene(tmp_path, "s10", [
        ("904-x.md", "REGRESS-904", "planning", False, ["src/a.py"]),
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
    ], [("src/a.py", "a\n")])
    code, err, _ = run_guard('git commit -m "feat: s10；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-904"


def test_s10b_blocked_neighbor_no_hijack_with_ref(tmp_path):
    """同 S10，信息写 planning 那份的编号：借号不认（只认 done），锚仍 904。"""
    p = _scene(tmp_path, "s10b", [
        ("904-x.md", "REGRESS-904", "planning", False, ["src/a.py"]),
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
    ], [("src/a.py", "a\n")])
    code, err, _ = run_guard('git commit -m "feat: s10b (904)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-904"


def test_s12_blocked_manifest_own_file_still_blocks(tmp_path):
    """提交 blocked 清单自己声明的文件，信息写它自己的编号：照旧拦。"""
    p = _scene(tmp_path, "s12", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
    ], [("vm/x.txt", "x\n")])
    code, err, _ = run_guard('git commit -m "feat: s12 (900)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-900"
    assert not _notes(p, "attribution_by_message_ref")


def test_s13_wrong_ref_blocked_neighbor_rejected(tmp_path):
    """合法收尾但信息写错了编号（写成 blocked 邻居的）：不采信、给出路。"""
    p = _scene(tmp_path, "s13", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s13 (900)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"
    # 指向未完成清单的分支也记账（message_ref_rejected）
    assert _notes(p, "message_ref_rejected")


def test_s14_evidence_wins_over_done_ref(tmp_path):
    """同一文件另有在途未勾清单声明：证据归在途那份，done 号不翻案。"""
    p = _scene(tmp_path, "s14", [
        ("901-x.md", "REGRESS-901", "in-progress", False, ["src/c.py"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s14 (903)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-901"
    assert not _notes(p, "attribution_by_message_ref")


def test_s15_dual_refs_conservative_reject(tmp_path):
    """双号并存（blocked 邻居＋done 收尾）：按文件名序先到先判，保守不采信。"""
    p = _scene(tmp_path, "s15", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s15 (900) 解阻后 (903)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"
    assert _notes(p, "message_ref_rejected")


def test_s16_plain_word_in_title_keeps_ref(tmp_path):
    """标题带普通括号词（feat(regress)）且邻居是在途 901：预筛只认 id 行
    精确命中，普通词不破坏借号——ref 记录照落 903。"""
    p = _scene(tmp_path, "s16", [
        ("901-x.md", "REGRESS-901", "in-progress", False, ["src/other.py"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat(regress): s16 (903)；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1 and refs[-1]["manifest_id"] == "REGRESS-903", refs


def test_s17_blocked_winner_kept_when_ref_rejected(tmp_path):
    """打分胜者是 blocked 且借号不采信（vm/x.txt 不在 903 声明里）：回落
    blocked 胜者，不被 done 号翻案。"""
    p = _scene(tmp_path, "s17", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["src/c.py", "vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), ("vm/x.txt", "x\n"),
        (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s17 (903)；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-900"
    assert not _notes(p, "attribution_by_message_ref")
    assert _notes(p, "message_ref_rejected")


def _prov_scene(tmp_path, name, extra_mans=()):
    """S18/S19 共用：一份 blocked＋provisional 块的清单（900p）打底。
    --provisional 临行后又 --block 时，provisional 块还在（_set_blocked 只改
    status 行），status 已是 blocked——它不能因旧戳当兜底锚。"""
    p = _mk_project(tmp_path / name)
    (p / ".regress" / "manifests" / "R1.md").unlink()
    _passing_runner(p)
    _write_manifest_named(p, "900-p.md",
                          _man("REGRESS-900", "blocked", False, ["vm/x.txt"],
                               prov=True))
    for fname, pid, status, ticked, declared in extra_mans:
        _write_manifest_named(p, fname, _man(pid, status, ticked, declared))
    _stage(p, "src/a.py", "a\n")
    return p


def test_s18_blocked_with_prov_block_not_anchor(tmp_path):
    """blocked＋provisional 块的清单单独在场：不因 provisional 戳当兜底锚
    → attribution_no_anchor 指引性拦截。"""
    p = _prov_scene(tmp_path, "s18")
    code, err, _ = run_guard('git commit -m "feat: s18；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"


def test_s19_blocked_with_prov_planning_still_anchor(tmp_path):
    """同款 blocked＋provisional 清单与 planning 904 并存：锚落 planning
    （provisional 块救不回 blocked 的兜底资格）。"""
    p = _prov_scene(tmp_path, "s19", extra_mans=[
        ("904-x.md", "REGRESS-904", "planning", False, ["src/a.py"])])
    code, err, _ = run_guard('git commit -m "feat: s19；1/1"', p)
    assert code == 2, err
    assert _last_blocked(p)["manifest_id"] == "REGRESS-904"


def test_s20_generic_dotfiles_not_smuggled(tmp_path):
    """合法收尾（同 S2）另带未声明的 .gitignore 与 README.md：通用件不算
    夹带（点文件按整个基名比，.gitignore.split(".")[0] 是空串的旧口径不再
    把它当实现文件）。"""
    p = _scene(tmp_path, "s20", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".gitignore", "ignored\n"),
        ("README.md", "# t\n"), (".regress/manifests/903-x.md", None)])
    code, err, _ = run_guard('git commit -m "feat: s20 (903)；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1 and refs[-1]["manifest_id"] == "REGRESS-903", refs


def test_s21_done_borrow_still_gated_by_skips(tmp_path):
    """S2 场景换跳过运行器（1 过 1 跳）：借号路径上的 done 是会话手写的，
    收尾提交正是让它历史上变 done 的那次——skip 闸（v1.95.0）对 done 归因
    同样生效（返修2必修：此前 done 分叉在 skip 检查之前，绕过了它）。"""
    p = _scene(tmp_path, "s21", [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ], [("src/c.py", "c\n"), (".regress/manifests/903-x.md", None)],
        runner=_skipping_runner)
    code, err, _ = run_guard('git commit -m "feat: s21 (903)；1/2"', p)
    assert code == 2, err
    assert _last_blocked(p)["reason"] == "done_with_skips"


def test_s22_id_line_with_comment_still_borrowed(tmp_path):
    """id 行带行尾尾注（id: REGRESS-903  # 批号）：PyYAML 解析出 REGRESS-903，
    预筛对非裸值/非引号值形态不跳过、照旧解析——不得静默漏借（返修2低b）。"""
    mans = [
        ("900-x.md", "REGRESS-900", "blocked", False, ["vm/x.txt"]),
        ("903-x.md", "REGRESS-903", "done", True, ["src/c.py"]),
    ]
    p = _mk_project(tmp_path / "s22")
    (p / ".regress" / "manifests" / "R1.md").unlink()
    _passing_runner(p)
    for fname, pid, status, ticked, declared in mans:
        body = _man(pid, status, ticked, declared)
        if pid == "REGRESS-903":
            body = body.replace("id: REGRESS-903\n",
                                "id: REGRESS-903  # 批号\n")
        _write_manifest_named(p, fname, body)
    for rel, content in [("src/c.py", "c\n"),
                         (".regress/manifests/903-x.md", None)]:
        _stage(p, rel, content)
    code, err, _ = run_guard('git commit -m "feat: s22 (903)；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1 and refs[-1]["manifest_id"] == "REGRESS-903", refs


# ─── N 系（新式编号 REGRESS-YYMMDD-hex4）────────────────────

def _n_scene(tmp_path, name, staged):
    return _scene(tmp_path, name, [
        ("REGRESS-261210-0c5d4c0e.md", "REGRESS-261210-0c5d4c0e",
         "blocked", False, ["vm/x.txt"]),
        ("REGRESS-261209-858d97c5.md", "REGRESS-261209-858d97c5",
         "done", True, ["src/c.py"]),
    ], staged)


def test_n1_newstyle_full_id_borrowed(tmp_path):
    """新式编号全 ID 借号：done 收尾提交照常采信（热修正则在此恒空转）。"""
    p = _n_scene(tmp_path, "n1", [
        ("src/c.py", "c\n"),
        (".regress/manifests/REGRESS-261209-858d97c5.md", None)])
    mf = p / ".regress" / "manifests" / "REGRESS-261209-858d97c5.md"
    before = mf.read_bytes()
    code, err, _ = run_guard('git commit -m "feat: n1（REGRESS-261209-858d97c5）；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1
    assert refs[-1]["manifest_id"] == "REGRESS-261209-858d97c5", refs
    assert mf.read_bytes() == before  # 借号放行不重写清单


def test_n2_newstyle_short_ref_borrowed(tmp_path):
    """新式编号括号缩写（858d97c5）：同样采信。"""
    p = _n_scene(tmp_path, "n2", [
        ("src/c.py", "c\n"),
        (".regress/manifests/REGRESS-261209-858d97c5.md", None)])
    mf = p / ".regress" / "manifests" / "REGRESS-261209-858d97c5.md"
    before = mf.read_bytes()
    code, err, _ = run_guard('git commit -m "feat: n2（858d97c5）；1/1"', p)
    assert code == 0, err
    refs = _notes(p, "attribution_by_message_ref")
    assert len(refs) == 1
    assert refs[-1]["manifest_id"] == "REGRESS-261209-858d97c5", refs
    assert mf.read_bytes() == before  # 借号放行不重写清单


def test_n3_newstyle_missing_manifest_rejected(tmp_path):
    """新式编号但不带清单文件：不采信并给 attribution_no_anchor。"""
    p = _n_scene(tmp_path, "n3", [("src/c.py", "c\n")])
    code, err, _ = run_guard('git commit -m "feat: n3（REGRESS-261209-858d97c5）；1/1"', p)
    assert code == 2, err
    assert _notes(p, "message_ref_rejected")
    why = _notes(p, "message_ref_rejected")[-1].get("why") or ""
    assert "没有随本次提交暂存" in why, why
    assert _last_blocked(p)["reason"] == "attribution_no_anchor"
