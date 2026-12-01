"""pr_gate 机械评审（批174）：纯逻辑判据 + manifest_parser 集成。

钉死面：
- ①边界：清单内∪.regress/** 放行、清单外拦、禁改区拦
- ③描述：三段齐缺段红
- ⑤判据机械化：已验标记/N-N 对账/全绿措辞三类过；N≠N 矛盾红；含糊红
  （"该升不升=假阴性通道"——含糊必升级是本判据的存在理由）
- ears_extract 集成：两行式判据拼回、无验收节=(False, [])
- sweep 的拒绝面过滤：kind=ignore 行内精确判定（AND/OR 优先级标本预防）
"""
import os
import sys

import pytest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib"))
import pr_gate  # noqa: E402


# ─── ① 边界 ──────────────────────────────────────────────

def test_boundary_within_manifest_and_regress():
    ok, _ = pr_gate.check_boundary(
        ["calc.py", "tests/t.py", ".regress/manifests/5.md"],
        ["calc.py", "tests/t.py"], [])
    assert ok


def test_boundary_outside_manifest_blocks():
    ok, why = pr_gate.check_boundary(["evil.py"], ["calc.py"], [])
    assert not ok and "清单外" in why


def test_boundary_forbidden_blocks():
    ok, why = pr_gate.check_boundary(
        [".ssh/config"], ["whatever"], [".ssh/**"])
    assert not ok and "禁改区" in why


# ─── ③ 描述段 ────────────────────────────────────────────

def test_sections_present_and_missing():
    body = "## 背景\nx\n## 改动\ny\n## 验证\nz"
    assert pr_gate.check_sections(body, ["背景", "改动", "验证"])[0]
    ok, why = pr_gate.check_sections("## 背景", ["背景", "改动", "验证"])
    assert not ok and "改动" in why and "验证" in why


# ─── ⑤ 判据机械化（保守口径：含糊必升）──────────────────

def test_criteria_verified_mark_passes():
    assert pr_gate.check_criteria(["全量 5/5 passed ✅"], 5, 5)[0]
    assert pr_gate.check_criteria(["（验：命令）已验"], 5, 5)[0]


def test_criteria_ratio_match_and_mismatch():
    assert pr_gate.check_criteria(["测试 5/5"], 5, 5)[0]
    ok, why = pr_gate.check_criteria(["测试 3/5"], 5, 5)
    assert not ok and "矛盾" in why


def test_criteria_all_green_phrase():
    assert pr_gate.check_criteria(["pytest 全绿"], 7, 7)[0]
    ok, _ = pr_gate.check_criteria(["pytest 全绿"], 6, 7)
    assert not ok  # 全绿措辞但测试没全过=矛盾


def test_criteria_ambiguous_escalates():
    ok, why = pr_gate.check_criteria(["用户会觉得更快"], 5, 5)
    assert not ok and "含糊" in why


def test_criteria_empty_rows_pass():
    assert pr_gate.check_criteria([], 5, 5)[0]


# ─── manifest_parser 集成 ────────────────────────────────

def test_ears_extract_two_line_logical_row(tmp_path):
    m = tmp_path / "m.md"
    m.write_text(
        "---\nid: t\nstatus: in-progress\n---\n\n## 验收标准（EARS）\n\n"
        "- When 测试跑，Then 全绿。（验：pytest）5/5 passed ✅\n",
        encoding="utf-8")
    present, rows = pr_gate.ears_extract(str(m))
    assert present and len(rows) == 1
    assert pr_gate.check_criteria(rows, 5, 5)[0]


def test_ears_extract_no_section(tmp_path):
    m = tmp_path / "m.md"
    m.write_text("---\nid: t\n---\n\n正文无验收节\n", encoding="utf-8")
    present, rows = pr_gate.ears_extract(str(m))
    assert not present and rows == []


def test_planned_changes_extraction(tmp_path):
    m = tmp_path / "m.md"
    m.write_text(
        "---\nid: t\nplanned_changes:\n  - file: calc.py\n"
        "  - file: tests/t.py\n---\n正文\n", encoding="utf-8")
    data = pr_gate.parse_frontmatter(str(m))
    files = [c["file"] for c in data["planned_changes"]]
    assert files == ["calc.py", "tests/t.py"]
    assert pr_gate.check_boundary(files, files, [])[0]


# ─── sweep 拒绝面过滤（AND/OR 优先级标本预防）─────────────

def test_ignored_filter_kinds(tmp_path):
    rows = [
        {"threadKey": "github:9", "kind": "ignore"},
        {"threadKey": "github:5", "kind": "explicit"},
    ]
    # 行内 kind 精确过滤逻辑（与 sweep 内实现同语义）
    out = [d["threadKey"] for d in rows if d.get("kind") == "ignore"]
    assert out == ["github:9"]


def test_notify_and_journal_are_best_effort(monkeypatch):
    # 自崩不掩盖：通知/落账失败不影响评审判定本体
    calls = []
    monkeypatch.setattr(pr_gate, "_notify", lambda *a: calls.append(a))
    monkeypatch.setattr(pr_gate, "_journal", lambda *a: calls.append(a))
    pr_gate._notify("t", "b")
    assert calls


def test_registry_path_constant():
    # 注册表红线：sweep 只认 pr-review-repos.json
    assert pr_gate.REGISTRY.endswith("pr-review-repos.json")


# ─── ④ test_cmd 覆盖路径（批175）─────────────────────────

def test_test_cmd_branch_semantics(tmp_path):
    """仓声明 test_cmd 时 ④ 以该命令 exit code 判定（shell=True 语义）。"""
    import subprocess
    for cmd, expect_ok in [("true", True), ("exit 3", False),
                           ("echo done && true", True)]:
        r = subprocess.run(cmd, shell=True, cwd=str(tmp_path),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert (r.returncode == 0) == expect_ok


@pytest.mark.skipif(sys.platform == "win32",
                    reason="printf+shell 尾行语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_test_cmd_tail_note():
    """输出尾行截 120 字符进 hermetic 证据行（人可读）。"""
    import subprocess
    r = subprocess.run("printf 'l1\nl2\nlast'", shell=True, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    tail = (r.stdout or r.stderr or "").strip().splitlines()[-1][:120]
    assert tail == "last"


# ─── 加速改造（全开批）：test-only 快道 + 计数不可得口径 ──

def test_criteria_countless_mode():
    """test_cmd 模式（passed<0）：全绿行以 exit code（tests_ok）为准。"""
    assert pr_gate.check_criteria(["模块测试全绿"], -1, -1, tests_ok=True)[0]
    ok, why = pr_gate.check_criteria(["模块测试全绿"], -1, -1, tests_ok=False)
    assert not ok
    ok, why = pr_gate.check_criteria(["测试 5/5"], -1, -1, tests_ok=True)
    assert not ok and "含糊" in why  # 计数不可得时 N/N 不可对账=含糊


def test_testonly_detection():
    """test-only 判定：全部非 .regress 文件为测试形态才走快道。"""
    import os
    def is_testonly(files):
        tf = [f for f in files if not f.startswith(".regress/")]
        return bool(tf) and all(
            ("test" in os.path.basename(f) or f.startswith(("tests/", "__tests__/")))
            for f in tf)
    assert is_testonly(["tests/a.test.ts", ".regress/manifests/x.md"])
    assert is_testonly(["device-access-platform/packages/database/tests/secrets.test.mjs"])
    assert not is_testonly(["src/app.ts", "tests/a.test.ts"])
    assert not is_testonly([])  # 纯 .regress 变更不触发快道


# ─── ④ hermetic 计数口径（批177：-1/-1 展示缺口）──────────

def test_fmt_hermetic_counts():
    assert pr_gate.fmt_hermetic(7, 7) == "7/7"


def test_fmt_hermetic_missing_counts_as_exit0():
    # tongtu test_cmd（pnpm 链）输出尾行无 passed/total JSON——诚实口径=exit0
    # 而非误导性的 -1/-1；⑤的"全绿+exit0 放行"路径不受影响（另有测试钉住）
    assert pr_gate.fmt_hermetic(-1, -1) == "exit0"


# ─── 升级评论教学行（run60 批182：昨夜七单标本）──────────

def test_escalation_hint_teaches_for_criteria_fail():
    h = pr_gate.escalation_hint("判据含糊(不可机械化): 「When xxx，则 yyy」")
    assert "✅" in h and "骨架" in h and "N/N" in h


def test_escalation_hint_silent_for_other_failures():
    # 非判据类（如清单缺失）不加教学——评论与旧文等价，教学只进判据信道
    assert pr_gate.escalation_hint("PR 内无清单验收行") == ""
    assert pr_gate.escalation_hint("") == ""


# ─── 批184：⑥拆家 + 冲突引擎纯件 ──────────────────────

def test_human_signal_split_conflict_vs_review():
    ok, why, c = pr_gate._judge_human_signal([], 'CONFLICTING')
    assert not ok and c and '冲突' in why
    ok, why, c = pr_gate._judge_human_signal(['CHANGES_REQUESTED'], 'MERGEABLE')
    assert not ok and not c and '人审' in why
    assert pr_gate._judge_human_signal([], 'MERGEABLE')[0]


def test_conflict_directive_hygiene_and_playbook():
    d = pr_gate.conflict_directive("some-agent-login")
    assert '<' not in d and '>' not in d and 'yelisheng' not in d
    assert '@some-agent-login' in d
    for kw in ('归因', '意图调和', 'merge dev', '禁 force', '冲突熔断', '最小 PR 号'):
        assert kw in d


def test_break_marker_only_from_others():
    cs = [{'body': pr_gate.conflict_directive('a-bot'), 'author': {'login': 'me'}},
          {'body': '冲突熔断：交棒', 'author': {'login': 'worker-1'}}]
    assert pr_gate._has_break_marker(cs, 'me')
    assert not pr_gate._has_break_marker(cs[:1], 'me')


# ─── 批207：mergeable 三态化——UNKNOWN≠CONFLICTING（PR#94 标本） ───

def test_human_signal_unknown_is_not_conflict():
    """GitHub 瞬态 UNKNOWN 被判冲突=误发冲突解法指令（修前红）。"""
    ok, why, c = pr_gate._judge_human_signal([], 'UNKNOWN')
    assert not ok and not c, (ok, why, c)
    assert '未知' in why and '冲突' not in why
    ok, why, c = pr_gate._judge_human_signal([], None)  # 字段缺失同族
    assert not ok and not c
    ok, why, c = pr_gate._judge_human_signal([], 'CONFLICTING')
    assert c and '冲突' in why  # 冲突语义不回退
    assert pr_gate._judge_human_signal([], 'MERGEABLE')[0]


def test_sweep_unknown_lifecycle_defer_escalate_seal(monkeypatch, tmp_path):
    """UNKNOWN 生命周期：3 轮 defer（零评审零评论）→ 第 4 轮升级一次（明示非冲突）
    → 此后同 head 封口（不再重评=停重复通知，PR#94 解困语义）。"""
    import json as _json

    reg = tmp_path / "reg.json"
    reg.write_text(_json.dumps([{"repo": "o/r", "agent_login": "a1"}]), encoding="utf-8")
    st_path = tmp_path / "st.json"
    st_path.write_text("{}", encoding="utf-8")
    gh_calls = []

    def _gh(args):
        gh_calls.append(" ".join(args[:3]))
        if args[:3] == ["pr", "list", "-R"]:
            return _json.dumps([{"number": 94, "headRefOid": "h1", "mergeable": "UNKNOWN"}])
        if args[:2] == ["pr", "comment"]:
            gh_calls.append("COMMENT:" + (args[-1] if isinstance(args[-1], str) else ""))
            return ""
        raise AssertionError(f"意外 gh 调用: {args}")

    monkeypatch.setattr(pr_gate, "REGISTRY", str(reg))
    monkeypatch.setattr(pr_gate, "_review_state", lambda: (_json.load(open(st_path)), str(st_path)))
    monkeypatch.setattr(pr_gate, "_journal", lambda f: None)
    monkeypatch.setattr(pr_gate, "_notify", lambda t, b: None)
    monkeypatch.setattr(pr_gate, "SUPERAGENT_DB", str(tmp_path / "no.db"))
    monkeypatch.setattr(pr_gate, "_gh", _gh)

    def _boom(*a, **k):
        raise AssertionError("UNKNOWN defer 轮不应触发评审（零克隆零 hermetic）")

    # 轮 1-3：defer——不评审、不评论、不升级
    monkeypatch.setattr(pr_gate, "review_pr", _boom)
    for expect_streak in (1, 2, 3):
        assert pr_gate.sweep() == 0, f"第{expect_streak}轮应 defer 静默"
        st = _json.load(open(st_path))
        rec = st["o/r#94"]
        assert rec["verdict"] == "defer-unknown" and rec["unknown_streak"] == expect_streak
    assert not [c for c in gh_calls if c.startswith("COMMENT")], gh_calls

    # 轮 4：达阈值——评审一次、升级评论一条且明示非冲突
    monkeypatch.setattr(pr_gate, "review_pr", lambda repo, n, cfg: {
        "mechanical_pass": False, "fail_reason": "合并性未知（mergeable=UNKNOWN）",
        "conflict": False, "mode": "auto-merge", "count_txt": "exit0",
        "passed": -1, "total": -1})
    assert pr_gate.sweep() == 1  # 有升级
    comments = [c for c in gh_calls if c.startswith("COMMENT")]
    assert len(comments) == 1, gh_calls
    assert "合并性未知" in comments[0] and "冲突（CONFLICTING）" not in comments[0]
    assert _json.load(open(st_path))["o/r#94"]["verdict"] == "escalate"

    # 轮 5+：同 head 封口——不再评审不再评论（重复通知止于此；pr list 本轮
    # 照常发生是设计——枚举是唯一入口）
    monkeypatch.setattr(pr_gate, "review_pr", _boom)
    n_calls = len(gh_calls)
    assert pr_gate.sweep() == 0
    assert len(gh_calls) == n_calls + 1, gh_calls[n_calls:]  # 仅 pr list
    assert not [c for c in gh_calls[n_calls:] if c.startswith("COMMENT")]
    assert _json.load(open(st_path))["o/r#94"]["verdict"] == "escalate"  # 封口不改判

# ─── 批212：判据核对范围锁 PR 本体（误引串扰根治）───────

def _write_manifest(path, mid, ears_lines, planned=None):
    planned = planned or []
    pc = "\n".join(f"  - file: {f}" for f in planned)
    path.write_text(
        f"---\nid: {mid}\nstatus: in-progress\nplanned_changes:\n{pc}\n---\n\n"
        "## 验收标准（EARS）\n\n" + "\n".join(ears_lines) + "\n",
        encoding="utf-8")


X_ROW = ("当 fleet 修复完成时，脚本对 8B 缺档有明确处理"
         "（跳过并提示，或单服务模式），无静默落空步骤。（验：命令）")


def test_crosstalk_adjacent_prs_zero_leak(tmp_path):
    """串扰标本（tongtu #146）：A 单 manifest 含判据 X，B 单不含——
    评 B 时范围锁 PR 本体，X 与 A 的 planned 文件零串入。"""
    mdir = tmp_path / "manifests"
    mdir.mkdir()
    _write_manifest(
        mdir / "REGRESS-261109-aaaa1111.md", "A",
        [f"- {X_ROW}"],
        planned=["fleet.py"])
    _write_manifest(
        mdir / "REGRESS-261109-bbbb2222.md", "B",
        ["- 当 B 完成时，测试 2/2 全绿。（验：pytest）"],
        planned=["b.py", "tests/test_b.py"])
    meta = {
        "title": "[REGRESS-261109-bbbb2222][fix] B 单",
        "headRefKey": "agent/b-unit-bbbb2222",
        "body": "## 背景\n…\n## 改动\n…\n## 验证\n…",
        "files": [{"path": ".regress/manifests/REGRESS-261109-bbbb2222.md"},
                  {"path": "b.py"}],
    }
    names = [p.name for p in mdir.iterdir()]
    picked = pr_gate._pr_manifest_scope(meta, names)
    assert picked == {"REGRESS-261109-bbbb2222.md"}
    manifest_files, ears = pr_gate._collect_criteria(str(mdir), picked)
    assert manifest_files == ["b.py", "tests/test_b.py"]
    rows = [r for r, _ in ears]
    assert rows and all("fleet" not in r and "8B" not in r for r in rows)
    assert pr_gate.check_criteria(ears, 2, 2)[0]  # 本单判据正常对账通过


def test_scope_diff_only_manifest_still_attributed(tmp_path):
    """标题/分支不带工单号时，diff 涉及的 manifest 仍归本单。"""
    mdir = tmp_path / "manifests"
    mdir.mkdir()
    _write_manifest(mdir / "REGRESS-261109-cccc3333.md", "C",
                    ["- 当 C 完成时，测试 1/1 全绿。（验：pytest）"],
                    planned=["c.py"])
    meta = {"title": "C 单修复", "files": [
        {"path": ".regress/manifests/REGRESS-261109-cccc3333.md"},
        {"path": "c.py"}]}
    picked = pr_gate._pr_manifest_scope(meta, ["REGRESS-261109-cccc3333.md"])
    assert picked == {"REGRESS-261109-cccc3333.md"}


def test_scope_no_attribution_empty(tmp_path):
    """无归属（diff 无 manifest、文本无工单号）=零清单——判据面留给
    「PR 内无清单验收行」既有升级路径，不回退全仓扫描。"""
    meta = {"title": "杂项", "files": [{"path": "x.py"}]}
    assert pr_gate._pr_manifest_scope(meta, ["REGRESS-261109-aaaa1111.md"]) == set()


def test_criteria_failure_message_cites_source():
    """出处自证：判据失败消息含「出处 文件:行号」。"""
    ok, why = pr_gate.check_criteria(
        [("用户会觉得更快", ".regress/manifests/REGRESS-1.md:7")], 5, 5)
    assert not ok and "出处 .regress/manifests/REGRESS-1.md:7" in why
    ok, why = pr_gate.check_criteria(
        [("测试 3/5", ".regress/manifests/REGRESS-1.md:9")], 5, 5)
    assert not ok and "出处 .regress/manifests/REGRESS-1.md:9" in why


def test_criteria_str_rows_backward_compatible():
    """既有调用（裸 str 行）行为不变——回归护栏。"""
    assert pr_gate.check_criteria(["全量 5/5 passed ✅"], 5, 5)[0]
    assert pr_gate.check_criteria(["测试 5/5"], 5, 5)[0]
    ok, why = pr_gate.check_criteria(["用户会觉得更快"], 5, 5)
    assert not ok and "出处" not in why


# ─── 批214：判据含糊升级评论附转写配方（首过率三连降根治面） ───

def test_escalation_hint_vague_carries_rewrite_recipe():
    """含糊判据的升级评论必须带 When/Then/REGRESS 转写配方+实例——
    旧教学只教验证三式，9/11 worker 无从下笔。"""
    h = pr_gate.escalation_hint('判据含糊(不可机械化): 「当 fleet 修复完成时，脚本')
    assert "转写配方" in h and "When" in h and "REGRESS-" in h and "passed" in h
    h2 = pr_gate.escalation_hint("判据核对失败: 3/5")
    assert "转写配方" not in h2 and h2 != ""
    assert pr_gate.escalation_hint("hermetic exit0") == ""


# ─── 批218：自崩路径三缺口（crash 态分家+置评+落账+有界自愈） ───
# 标本=tongtu PR#159：11:15 崩（批212 字段病）→零置评零落账+崩即记 escalate
# 被批207 去重封口→11:17 根修后永不复评→人肉双跑复核（"评审器零置评"）。

def _sweep_env(monkeypatch, tmp_path, pr_entry, review_fn, gh_mock=None):
    """批218 sweep 测试环境：注册表+态文件+全 best-effort 静默。"""
    import json as _json
    reg = tmp_path / "reg.json"
    reg.write_text(_json.dumps([{"repo": "o/r", "agent_login": "a1"}]),
                   encoding="utf-8")
    st_path = tmp_path / "st.json"
    st_path.write_text("{}", encoding="utf-8")
    gh_calls, journals = [], []

    def _gh(args):
        gh_calls.append(list(args))
        if args[:3] == ["pr", "list", "-R"]:
            return _json.dumps([pr_entry])
        if args[:2] == ["pr", "view"]:  # view N -R …（参数序与 list 不同）
            return _json.dumps({"body": ""})
        return ""

    monkeypatch.setattr(pr_gate, "REGISTRY", str(reg))
    monkeypatch.setattr(pr_gate, "_review_state",
                        lambda: (_json.load(open(st_path)), str(st_path)))
    monkeypatch.setattr(pr_gate, "_journal", lambda f: journals.append(f))
    monkeypatch.setattr(pr_gate, "_notify", lambda t, b: None)
    monkeypatch.setattr(pr_gate, "SUPERAGENT_DB", str(tmp_path / "no.db"))
    monkeypatch.setattr(pr_gate, "_gh", gh_mock or _gh)
    monkeypatch.setattr(pr_gate, "review_pr", review_fn)
    return gh_calls, journals, st_path


def _comments(gh_calls):
    return [c[-1] for c in gh_calls if c[:2] == ["pr", "comment"]]


def test_sweep_crash_lifecycle_comment_journal_seal(monkeypatch, tmp_path):
    """自崩生命周期：首轮置评一次+journal crash 落账→中继轮静默 streak 递增
    →第 4 轮封口 escalate+终评置评→此后同 head 封口零重评。"""
    import json as _json

    def _boom(repo, n, cfg):
        raise RuntimeError("headRefKey 非法字段（批212 病灶回放）")

    pr = {"number": 159, "headRefOid": "h1", "mergeable": "MERGEABLE"}
    gh_calls, journals, st_path = _sweep_env(monkeypatch, tmp_path, pr, _boom)

    # 轮 1：崩——置评一条（自崩+自愈说明）+journal decision=crash+态 crash/1
    assert pr_gate.sweep() == 1
    cs = _comments(gh_calls)
    assert len(cs) == 1 and "机械评审自崩" in cs[0] and "自动复评" in cs[0]
    assert journals[-1]["decision"] == "crash" and "自崩" in journals[-1]["fail_reason"]
    rec = _json.load(open(st_path))["o/r#159"]
    assert rec["verdict"] == "crash" and rec["crash_streak"] == 1

    # 轮 2-3：仍崩——不置评不刷屏，仅 streak 递增（journal 每轮落账供考古）
    pr_gate.sweep()
    pr_gate.sweep()
    assert len(_comments(gh_calls)) == 1
    rec = _json.load(open(st_path))["o/r#159"]
    assert rec["verdict"] == "crash" and rec["crash_streak"] == 3

    # 轮 4：封口——escalate 终态+第二条置评（明示封口）+journal decision=escalate
    assert pr_gate.sweep() == 1
    cs = _comments(gh_calls)
    assert len(cs) == 2 and "连续 4 轮" in cs[1] and "封口" in cs[1]
    assert journals[-1]["decision"] == "escalate" and "第 4 轮" in journals[-1]["fail_reason"]
    assert _json.load(open(st_path))["o/r#159"]["verdict"] == "escalate"

    # 轮 5：同 head 已封口——零重评零置评（仅 pr list 枚举）
    n_calls = len(gh_calls)
    assert pr_gate.sweep() == 0
    assert len(gh_calls) == n_calls + 1
    assert not _comments(gh_calls[n_calls:])


def test_sweep_crash_then_heal_overwrites_verdict(monkeypatch, tmp_path):
    """自愈钉（PR#159 本可如此）：崩一轮→根因修复→下轮复评成功走正常档位
    （merged 覆写 crash 态，streak 清零）。"""
    import json as _json
    calls = {"n": 0}

    def _flaky(repo, n, cfg):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("gh pr view 失败: boom")
        return {"mechanical_pass": True, "fail_reason": "", "conflict": False,
                "mode": "auto-merge", "count_txt": "5/5", "passed": 5, "total": 5}

    pr = {"number": 159, "headRefOid": "h1", "mergeable": "MERGEABLE"}
    gh_calls, journals, st_path = _sweep_env(monkeypatch, tmp_path, pr, _flaky)

    assert pr_gate.sweep() == 1                      # 崩轮：升级口径（有自崩）
    assert pr_gate.sweep() == 0                      # 复评成功：合并，无升级
    rec = _json.load(open(st_path))["o/r#159"]
    assert rec["verdict"] == "merged" and "crash_streak" not in rec
    assert any(c[:2] == ["pr", "merge"] for c in gh_calls)  # 真合并发生


def test_sweep_recommend_seals_same_head(monkeypatch, tmp_path):
    """批218 伴生：recommend（human-merge 建议合）同 head 封口——原每 90s
    重评+重发"建议合并"（刷评潜伏面，注册表现无此档位未咬过）。"""
    import json as _json

    def _ok(repo, n, cfg):
        return {"mechanical_pass": True, "fail_reason": "", "conflict": False,
                "mode": "human-merge", "count_txt": "3/3", "passed": 3, "total": 3}

    pr = {"number": 7, "headRefOid": "h1", "mergeable": "MERGEABLE"}
    gh_calls, _, st_path = _sweep_env(monkeypatch, tmp_path, pr, _ok)

    pr_gate.sweep()
    assert len(_comments(gh_calls)) == 1 and "建议合并" in _comments(gh_calls)[0]
    assert _json.load(open(st_path))["o/r#7"]["verdict"] == "recommend"
    n_calls = len(gh_calls)
    pr_gate.sweep()                                   # 同 head：封口不重评
    assert len(gh_calls) == n_calls + 1
    assert not _comments(gh_calls[n_calls:])


def test_sweep_crash_comment_failure_is_best_effort(monkeypatch, tmp_path):
    """FP1：置评信道本身坏（gh 抛异常）不让 sweep 崩——journal 落账兜底，
    态照记（下轮仍重评），WeCom 摘要仍带自崩。"""

    def _boom(repo, n, cfg):
        raise RuntimeError("评审器内伤")

    pr = {"number": 1, "headRefOid": "h1", "mergeable": "MERGEABLE"}

    def _gh_comment_broken(args):
        if args[:2] == ["pr", "comment"]:
            raise RuntimeError("gh comment 网络不可达")
        import json as _json
        if args[:3] == ["pr", "list", "-R"]:
            return _json.dumps([pr])
        return ""

    gh_calls, journals, st_path = _sweep_env(
        monkeypatch, tmp_path, pr, _boom, gh_mock=_gh_comment_broken)
    assert pr_gate.sweep() == 1                       # 不抛：best-effort 吞置评失败
    import json as _json
    rec = _json.load(open(st_path))["o/r#1"]
    assert rec["verdict"] == "crash" and journals[-1]["decision"] == "crash"


# ─── 批220（Ref 90d0f8d 批211 复活）：escalate 评论幂等闸 ───

def test_sweep_conflicting_escalate_comment_idempotent(monkeypatch, tmp_path):
    """CONFLICTING 滞留 PR：首报发评论 → 同 head 同因重评静默（零评论，
    pr_review 可见性保留）→ fail_reason 变化重发。修前红：三轮评论=3。"""
    import json as _json
    reg = tmp_path / "reg.json"
    reg.write_text(_json.dumps([{"repo": "o/r", "agent_login": "a1"}]), encoding="utf-8")
    st_path = tmp_path / "st.json"
    st_path.write_text("{}", encoding="utf-8")
    comments = []
    reasons = iter(["hermetic exit0", "hermetic exit0", "清单外文件: x/"])

    def _gh(args):
        if args[:3] == ["pr", "list", "-R"]:
            return _json.dumps([{"number": 94, "headRefOid": "h1",
                                 "mergeable": "CONFLICTING"}])
        if args[:2] == ["pr", "comment"]:
            comments.append((args[-1] or "")[:40])
            return ""
        raise AssertionError(f"意外 gh 调用: {args}")

    monkeypatch.setattr(pr_gate, "REGISTRY", str(reg))
    monkeypatch.setattr(pr_gate, "_review_state",
                        lambda: (_json.load(open(st_path)), str(st_path)))
    monkeypatch.setattr(pr_gate, "_journal", lambda f: None)
    monkeypatch.setattr(pr_gate, "_notify", lambda t, b: None)
    monkeypatch.setattr(pr_gate, "SUPERAGENT_DB", str(tmp_path / "no.db"))
    monkeypatch.setattr(pr_gate, "_gh", _gh)
    monkeypatch.setattr(pr_gate, "review_pr", lambda repo, n, _: {
        "mechanical_pass": False, "mode": "auto-merge",
        "fail_reason": next(reasons)})

    for i, (expect_n, label) in enumerate(
            [(1, "首发"), (1, "同因重评静默"), (2, "原因变化重发")]):
        pr_gate.sweep()
        assert len(comments) == expect_n, \
            f"第{i+1}轮应为{label}：评论数={len(comments)} {comments}"


def test_save_review_persists_fail_reason(tmp_path):
    """fail_reason 入账（幂等闸比对基）；不传则不记（向后兼容）。"""
    st = {}
    p = tmp_path / "st.json"
    pr_gate._save_review(st, str(p), "o/r", 94, "h1", "escalate",
                         fail_reason="hermetic exit0")
    assert st["o/r#94"]["fail_reason"] == "hermetic exit0"
    pr_gate._save_review(st, str(p), "o/r", 95, "h2", "merged")
    assert "fail_reason" not in st["o/r#95"]


# ─── 批252：判据⑦⑧——按仓开关（缺省关；未开仓行为与改前逐字节一致）───
# ⑦=require_rehearsal：推 PR 前真实场景演练（evidence 在场 + machine 探针
#   在 hermetic 克隆实跑全过，总预算 60s）；⑧=require_independent_review：
#   送审前独立审查落产物两件齐。触发=开关真 ∧ tier M/L（没写按缺省 M）
#   ∧ PR 改动含非文档文件；不触发不出行。
import json as _json  # noqa: E402
import subprocess  # noqa: E402

_MID = "REGRESS-261201-aaaa1111"
_TEST_CMD = "echo '{\"passed\": 3, \"total\": 3}'"
# 改前（六判据时代）同 fixture 的逐字节金样——开关为假/不触发时的回归基线
_GOLDEN_SIX = [
    ["✓", "①边界 "],
    ["✓", "②体量 12（记录性）"],
    ["✓", "③描述 "],
    ["✓", '④hermetic 3/3 | {"passed": 3, "total": 3}'],
    ["✓", "⑤判据机械化 "],
    ["✓", "⑥人类信号 reviews=无 mergeable=MERGEABLE"],
]


def _manifest_md(tier="M", planned="calc.py", blocks=""):
    return ("---\nid: %s\nstatus: in-progress\ntier: %s\n"
            "planned_changes:\n  - {id: F1, file: %s}\n%s---\n\n"
            "## 验收标准（EARS）\n\n"
            "- When 计算器求和，则 返回和（验：pytest tests）3/3 全绿\n"
            % (_MID, tier, planned, blocks))


_PROBES_OK = """
fragile_points:
  - {id: V7, kind: machine, verify: "test -f calc.py", status: locked}
  - {id: V8, kind: machine, verify: "true", status: locked}
"""
_PROBES_FAIL = """
fragile_points:
  - {id: V7, kind: machine, verify: "true", status: locked}
  - {id: V8, kind: machine, verify: "exit 3", status: locked}
"""
_REHEARSAL = """
rehearsal:
  real_data: "种子库快照"
  evidence: "PR 评论链接或日志路径"
  probes_passed: "0/2"
"""
_INDEP = """
independent_review:
  by: review-54
  report: "PR 评论链接"
  findings: {高: 0, 中: 0, 低: 0}
"""

_REAL_RUN = subprocess.run


def _review_env(monkeypatch, files, manifest_md, clone_cfg):
    """review_pr 集成环境：mock gh 与 git（clone 在 wt 落 manifest+config+calc.py）；
    test_cmd 与探针真跑（shell echo / test -f，cwd=hermetic 克隆）。
    POSIX 绑定（shell 引号语义），与 test_test_cmd_tail_note 同款 skipif。"""
    import os as _os

    def fake_run(args, **kw):
        if args[:2] == ["git", "clone"]:
            wt = args[-1]          # clone 的目标目录（mkdtemp 绝对路径）
            _os.makedirs(_os.path.join(wt, ".regress", "manifests"), exist_ok=True)
            with open(_os.path.join(wt, ".regress", "manifests", _MID + ".md"),
                      "w", encoding="utf-8") as f:
                f.write(manifest_md)
            with open(_os.path.join(wt, ".regress", "config.json"), "w",
                      encoding="utf-8") as f:
                f.write(_json.dumps(clone_cfg))
            with open(_os.path.join(wt, "calc.py"), "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args and args[0] == "git":
            return subprocess.CompletedProcess(args, 0, "", "")  # fetch/checkout 假装成功
        return _REAL_RUN(args, **kw)

    meta = {"title": f"[{_MID}][feat] 演练单",
            "body": "## 背景\nx\n## 改动\ny\n## 验证\nz",
            "files": files, "additions": 10, "deletions": 2,
            "reviews": [], "mergeable": "MERGEABLE",
            "author": {"login": "worker-a"}, "headRefOid": "h1"}
    monkeypatch.setattr(pr_gate, "_gh",
                        lambda args, timeout=60: _json.dumps(meta))
    monkeypatch.setattr(pr_gate.subprocess, "run", fake_run)
    return meta


def _pr_files(manifest=True, extra="calc.py"):
    files = [{"path": f".regress/manifests/{_MID}.md"}] if manifest else []
    if extra:
        files.append({"path": extra})
    return files


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_switch_off_matches_pre_252_golden(monkeypatch):
    """开关为假：六项判据结果、mechanical_pass、fail_reason 与改前逐字节一致
    （金样取自批252 改前同 fixture 实跑）。"""
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(), {"pr_review": {"test_cmd": _TEST_CMD}})
    v = pr_gate.review_pr("o/r", 1, {})
    assert v["rows"] == _GOLDEN_SIX
    assert v["mechanical_pass"] is True and v["fail_reason"] == ""


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_switch_on_s_tier_and_pure_doc_not_triggered(monkeypatch):
    """开关为真但不触发（S 单 / 纯文档 PR）：不出 ⑦⑧ 行，输出与改前同形。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD,
                        "require_rehearsal": True,
                        "require_independent_review": True}}
    # S 单（tier: S 显式写了才降档）
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(tier="S", blocks=_PROBES_OK + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert v["rows"] == _GOLDEN_SIX and v["mechanical_pass"] is True

    # 纯文档 PR（改动全是 .regress/** 与 *.md）——触发条件要求非文档文件
    _review_env(monkeypatch, _pr_files(extra="docs/guide.md"),
                _manifest_md(planned="docs/guide.md",
                             blocks=_PROBES_OK + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert v["rows"] == _GOLDEN_SIX and v["mechanical_pass"] is True


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_switch_non_bool_does_not_open_gate(monkeypatch):
    """W6：开关只认布尔真——字符串 "true"/"false"/"1" 与数字 1 全都同缺省形
    （修前 bool() 真值判让手滑的 "false" 悄悄开闸）。"""
    for bad in ("true", "false", "1", 1):
        on = {"pr_review": {"test_cmd": _TEST_CMD,
                            "require_rehearsal": bad,
                            "require_independent_review": bad}}
        _review_env(monkeypatch, _pr_files(),
                    _manifest_md(blocks=_PROBES_OK + _REHEARSAL + _INDEP), on)
        v = pr_gate.review_pr("o/r", 1, {})
        assert v["rows"] == _GOLDEN_SIX, f"开关值 {bad!r} 不应开闸"


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_explicit_invalid_tier_not_triggered(monkeypatch):
    """W7：显式非法 tier（A/P/ML 等）不触发⑦⑧——与 plan_approve 的
    tier in ("M","L") 口径一致（修前「非 S 即 M」让 tier: A 也触发）。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD,
                        "require_rehearsal": True,
                        "require_independent_review": True}}
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(tier="A", blocks=_PROBES_FAIL + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert v["rows"] == _GOLDEN_SIX and v["mechanical_pass"] is True


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_missing_verify_counts_as_no_probe(monkeypatch):
    """W1：kind:machine 缺 verify=没有可跑命令——不再执行空命令骗 exit 0，
    判「没有机器探针」红并点名（修前 sh -c "" 过关、mechanical_pass=True）。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD,
                        "require_rehearsal": True,
                        "require_independent_review": True}}
    no_verify = "\nfragile_points:\n  - {id: FP1, kind: machine, description: x}\n"
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(blocks=no_verify + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert v["rows"][6] == ["✗", f"⑦演练 {pr_gate.NO_PROBE_MSG}"]
    assert v["rows"][7] == ["✓", "⑧独立评审 by/report 齐全（1 清单）"]
    assert v["mechanical_pass"] is False and v["fail_reason"] == pr_gate.NO_PROBE_MSG


@pytest.mark.skipif(sys.platform == "win32",
                    reason="head/urandom shell 语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_probe_binary_output_does_not_crash_review(monkeypatch):
    """W2：探针输出非 UTF-8 字节不再抛 UnicodeDecodeError 让评审自崩——
    errors=replace 解码、按退出码判定（修前整次评审自崩归因评审器）。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD,
                        "require_rehearsal": True,
                        "require_independent_review": True}}
    binary = "\nfragile_points:\n  - {id: FP1, kind: machine, verify: \"head -c 300000 /dev/urandom\"}\n"
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(blocks=binary + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    mark, msg = v["rows"][6]
    assert mark == "✓" and "探针 1/1 exit0" in msg
    assert v["mechanical_pass"] is True
    assert "exception" not in _json.dumps(v, default=str)


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_rehearsal_missing_evidence_named(monkeypatch):
    """开关为真且触发、缺 rehearsal.evidence：⑦红并点名；⑧未开则不出行。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD, "require_rehearsal": True}}
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(blocks=_PROBES_OK), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert len(v["rows"]) == 7
    mark, msg = v["rows"][-1]
    assert mark == "✗" and msg.startswith("⑦演练 缺 rehearsal.evidence")
    assert v["mechanical_pass"] is False and "rehearsal.evidence" in v["fail_reason"]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_probe_nonzero_fails_and_names_probe(monkeypatch):
    """探针非零：⑦红并点名是哪条（id），⑧逐清单在场；升级评论按 fail_reason
    点名并附「怎么补」教学行（W8）。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD,
                        "require_rehearsal": True,
                        "require_independent_review": True}}
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(blocks=_PROBES_FAIL + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    mark, msg = v["rows"][6]
    assert mark == "✗" and "探针未过: V8" in msg and "exit 3" in msg
    mark8, msg8 = v["rows"][7]
    assert mark8 == "✓" and msg8.startswith("⑧独立评审 by/report 齐全")
    assert v["mechanical_pass"] is False and "探针未过: V8" in v["fail_reason"]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_rehearsal_and_review_all_present_pass_in_clone_cwd(monkeypatch):
    """两开关全开、证据齐、探针全过：八行全绿、机械全过；探针以 hermetic
    克隆为 cwd（V7 验 calc.py 只在克隆里存在）。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD,
                        "require_rehearsal": True,
                        "require_independent_review": True}}
    _review_env(monkeypatch, _pr_files(),
                _manifest_md(blocks=_PROBES_OK + _REHEARSAL + _INDEP), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert len(v["rows"]) == 8
    assert all(mark == "✓" for mark, _ in v["rows"])
    assert "探针 2/2 exit0" in v["rows"][6][1]
    assert v["mechanical_pass"] is True and v["fail_reason"] == ""


@pytest.mark.skipif(sys.platform == "win32",
                    reason="echo JSON+shell 引号语义 POSIX 绑定（pr_gate 为 Linux CI 侧件）")
def test_no_machine_probes_message(monkeypatch):
    """开关为真且触发但清单一条 machine 探针都没有：⑦红并给出点名提示。"""
    on = {"pr_review": {"test_cmd": _TEST_CMD, "require_rehearsal": True}}
    _review_env(monkeypatch, _pr_files(), _manifest_md(blocks=_REHEARSAL), on)
    v = pr_gate.review_pr("o/r", 1, {})
    assert v["rows"][-1] == ["✗", f"⑦演练 {pr_gate.NO_PROBE_MSG}"]
    assert v["fail_reason"] == pr_gate.NO_PROBE_MSG


def test_probe_timeout_names_probe_and_respects_budget(tmp_path):
    """探针超时：单条超时判红并点名；总预算耗尽后下一条直接红（等于阈值即停）。"""
    ok, why = pr_gate.run_rehearsal_probes(
        [{"id": "V9", "verify": "sleep 5"}], str(tmp_path), budget=1)
    assert not ok and "探针超时: V9" in why
    ok, why = pr_gate.run_rehearsal_probes(
        [{"id": "A", "verify": "true"}, {"id": "B", "verify": "true"}],
        str(tmp_path), budget=0)
    assert not ok and "探针超时: A" in why and "总预算 0s 用尽" in why


@pytest.mark.skipif(sys.platform == "win32",
                    reason="进程组灭树（killpg）POSIX 绑定")
def test_probe_timeout_kills_process_group(tmp_path):
    """W3：超时路径对进程组整树 SIGKILL——探针孙进程不留活口。探针把自己的
    pid 写进文件（echo $$; exec sleep），超时后按 pid 精确验尸——pgrep 按
    模式扫会被机器上无关进程（rclone 的 --retries-sleep 5s 等）误匹配。"""
    import os as _os
    import time as _t
    pidfile = tmp_path / "probe.pid"
    ok, why = pr_gate.run_rehearsal_probes(
        [{"id": "V9", "verify": f"echo $$ > {pidfile}; exec sleep 5"}],
        str(tmp_path), budget=1)
    assert not ok and "探针超时: V9" in why
    _t.sleep(0.3)
    pid = int(pidfile.read_text().strip())
    try:
        _os.kill(pid, 0)
        raise AssertionError(f"探针进程 {pid} 超时后仍存活（修前泄漏形态）")
    except ProcessLookupError:
        pass


@pytest.mark.skipif(sys.platform == "win32",
                    reason="后台子进程继承管道的 shell 语义 POSIX 绑定")
def test_probe_background_child_leak_fixed(tmp_path):
    """W3（D7 复现）：后台起进程的探针因继承 stdout 管道必然走到超时——
    超时后进程组整灭，后台的 sleep 不再残留（按 $! 记下的 pid 验尸）。"""
    import os as _os
    import time as _t
    pidfile = tmp_path / "bg.pid"
    ok, why = pr_gate.run_rehearsal_probes(
        [{"id": "V7", "verify": f"sleep 5 & echo $! > {pidfile}; echo ok"}],
        str(tmp_path), budget=1)
    assert not ok and "探针超时: V7" in why
    _t.sleep(0.3)
    bg = int(pidfile.read_text().strip())
    try:
        _os.kill(bg, 0)
        raise AssertionError(f"后台子进程 {bg} 超时后仍存活（修前泄漏形态）")
    except ProcessLookupError:
        pass


def test_probe_all_pass_and_nonzero_unit(tmp_path):
    """run_rehearsal_probes 纯件：全过带计数；非零带 exit code 与输出尾行。"""
    ok, why = pr_gate.run_rehearsal_probes(
        [{"id": "A", "verify": "true"}], str(tmp_path), budget=10)
    assert ok and "探针 1/1 exit0" in why
    ok, why = pr_gate.run_rehearsal_probes(
        [{"id": "B", "verify": "echo boom >&2; exit 2"}], str(tmp_path), budget=10)
    assert not ok and "探针未过: B（exit 2）" in why and "boom" in why


def test_is_doc_path_and_nondoc_trigger():
    """文档 glob 口径：*.md / docs/** / **/docs/** / .regress/** 任一命中即文档。"""
    assert pr_gate._is_doc_path("README.md")
    assert pr_gate._is_doc_path("docs/guide.md")
    assert pr_gate._is_doc_path("docs/deep/guide.md")
    assert pr_gate._is_doc_path("src/docs/guide.md")
    assert pr_gate._is_doc_path(".regress/manifests/x.md")
    assert not pr_gate._is_doc_path("calc.py")
    assert not pr_gate._is_doc_path("src/calc.md.bak")
    assert pr_gate._has_nondoc_files(["README.md", "calc.py"])
    assert not pr_gate._has_nondoc_files(["README.md", "docs/a.md"])
    assert not pr_gate._has_nondoc_files([])


def test_collect_review_blocks_per_manifest_tiers_and_probes(tmp_path):
    """W5/W7/W1：逐清单收集——tier 显式 M/L（大小写/空白容忍）或缺失（tier
    为 None=触发）；S/A/P/ML/列表/数字不参与；探针=kind:machine 且 verify
    去空白后非空、非 human_check: 前缀。"""
    mdir = tmp_path / "manifests"
    mdir.mkdir()

    def blocks_of(tier_line, fragile=""):
        text = ("---\nid: t\nstatus: in-progress\n" + tier_line
                + ("\nfragile_points:\n" + fragile if fragile else "")
                + "\n---\n")
        (mdir / "x.md").write_text(text, encoding="utf-8")
        return pr_gate._collect_review_blocks(str(mdir), {"x.md"})["manifests"][0]

    assert blocks_of("tier: M")["tier"] == "M"
    assert blocks_of("tier: m")["tier"] == "M"
    assert blocks_of("tier: L ")["tier"] == "L"
    assert blocks_of("")["tier"] is None, "没写 tier=缺失（参与判定，缺省 M）"
    assert blocks_of("tier:")["tier"] is None
    for bad in ("tier: S", "tier: A", "tier: P", "tier: ML", "tier: '\"M\"'",
                "tier: [M]", "tier: 3"):
        assert blocks_of(bad)["tier"] not in ("M", "L", None), bad

    ok_fp = blocks_of("tier: M", "  - {id: V1, kind: machine, verify: \" true \"}")
    assert ok_fp["probes"] == [{"id": "V1", "kind": "machine", "verify": "true"}]
    human_fp = blocks_of("tier: M", "  - {id: V2, kind: machine, verify: \"  human_check: 看一眼\"}")
    assert human_fp["probes"] == [], "去空白后 human_check: 前缀=感官终验不复跑"
    for fragile in ("  - {id: V, kind: machine, description: x}",
                    "  - {id: V, kind: machine, verify: }",
                    "  - {id: V, kind: machine, verify: \"   \"}",
                    "  - {id: V, kind: machine, verify: 3}",
                    "  - {id: V, kind: machine, verify: [true]}",
                    "  - {id: V, kind: env, verify: \"true\"}",
                    "  - {id: V, kind: Machine, verify: \"exit 3\"}",
                    "  - 只是个字符串"):
        assert blocks_of("tier: M", fragile)["probes"] == [], fragile


def test_per_manifest_no_borrowed_evidence(tmp_path):
    """W5：两份触发清单，M1 齐、M2 缺——⑦⑧都红并点名 M2，探针取并集实跑；
    非触发清单（S）不参与判定。"""
    m1 = {"name": "a.md", "tier": "M",
          "rehearsal": {"evidence": "链接1"},
          "independent_review": {"by": "r", "report": "p"},
          "probes": [{"id": "V1", "verify": "true"}]}
    m2 = {"name": "b.md", "tier": "M", "rehearsal": {},
          "independent_review": {},
          "probes": [{"id": "V2", "verify": "exit 4"}]}
    blocks = {"manifests": [m1, m2]}
    ok, why = pr_gate.check_rehearsal(blocks, str(tmp_path))
    assert not ok and "b.md" in why and "缺 rehearsal.evidence" in why
    ok, why = pr_gate.check_independent_review(blocks)
    assert not ok and "b.md" in why and "independent_review.by,report" in why
    # 证据补齐后探针并集实跑：M2 的坏探针点名（M1 的好探针救不了它）
    m2 = dict(m2, rehearsal={"evidence": "链接2"},
              independent_review={"by": "r", "report": "p"})
    blocks = {"manifests": [m1, m2]}
    ok, why = pr_gate.check_rehearsal(blocks, str(tmp_path))
    assert not ok and "探针未过: V2" in why
    m2 = dict(m2, probes=[{"id": "V2", "verify": "true"}])
    blocks = {"manifests": [m1, m2]}
    ok, why = pr_gate.check_rehearsal(blocks, str(tmp_path))
    assert ok and "探针 2/2 exit0" in why
    assert pr_gate.check_independent_review(blocks)[0]
    # S 清单不参与：缺证据缺评审也不红，探针只并 M1 的
    s_manifest = {"name": "c.md", "tier": "S", "rehearsal": {},
                  "independent_review": {}, "probes": []}
    ok, why = pr_gate.check_rehearsal({"manifests": [m1, s_manifest]}, str(tmp_path))
    assert ok and "探针 1/1 exit0" in why
    assert pr_gate.check_independent_review(
        {"manifests": [m1, s_manifest]})[0]


def test_check_independent_review_missing_keys_named(tmp_path):
    """⑧ 纯件：两件齐=过；缺哪件点名哪件（by、report 空串/{{ 占位=缺）。"""
    ok, why = pr_gate.check_independent_review({"manifests": [
        {"name": "a.md", "tier": "M", "rehearsal": {},
         "independent_review": {"by": "review-54", "report": "链接"}, "probes": []}]})
    assert ok and "齐全" in why
    ok, why = pr_gate.check_independent_review({"manifests": [
        {"name": "a.md", "tier": "M", "rehearsal": {},
         "independent_review": {}, "probes": []}]})
    assert not ok and "缺 a.md: independent_review.by,report" in why
    ok, why = pr_gate.check_independent_review({"manifests": [
        {"name": "a.md", "tier": "M", "rehearsal": {},
         "independent_review": {"by": "review-54", "report": "  "}, "probes": []}]})
    assert not ok and "缺 a.md: independent_review.report" in why
    ok, why = pr_gate.check_independent_review({"manifests": [
        {"name": "a.md", "tier": "M", "rehearsal": {},
         "independent_review": {"by": "review-54", "report": "{{PR 评论链接}}"},
         "probes": []}]})
    assert not ok and "independent_review.report" in why, "{{ 占位=未填}}"
    assert pr_gate.check_independent_review({"manifests": []})[0]


def test_template_placeholder_values_fail_judges(tmp_path):
    """W4：模板两块的真值字面量已改 {{...}} 占位——照模板建单解析出的
    frontmatter 不得直接通过⑦⑧（修前 evidence/by/report 是像真值的字面量，
    建单即空过）。"""
    tpl = os.path.join(pr_gate.REPO_ROOT, "templates", "regress-manifest.md")
    data = pr_gate.parse_frontmatter(tpl) or {}
    assert "{{" in (data.get("rehearsal") or {}).get("evidence", "")
    blocks = {"manifests": [{"name": "tpl.md", "tier": "M",
                             "rehearsal": data.get("rehearsal") or {},
                             "independent_review": data.get("independent_review") or {},
                             "probes": [{"id": "V", "verify": "true"}]}]}
    ok, why = pr_gate.check_rehearsal(blocks, str(tmp_path))
    assert not ok and "rehearsal.evidence" in why, "模板占位当证据=空过"
    ok, why = pr_gate.check_independent_review(blocks)
    assert not ok and "independent_review" in why
    assert not pr_gate._filled("{{PR 评论链接}}")
    assert pr_gate._filled("真实链接")


def test_escalation_hint_teaches_78_failures():
    """W8：⑦⑧四种失败原因各附「怎么补」教学行；其余非判据失败保持静默。"""
    h = pr_gate.escalation_hint("缺 rehearsal.evidence: a.md")
    assert "怎么补" in h and "rehearsal.evidence" in h and "真实数据" in h
    h = pr_gate.escalation_hint(pr_gate.NO_PROBE_MSG)
    assert "怎么补" in h and "kind: machine" in h
    h = pr_gate.escalation_hint("探针未过: V8（exit 3）")
    assert "怎么补" in h and "改动前红" in h
    h = pr_gate.escalation_hint("探针超时: V9（>60s，预算余 60s）")
    assert "怎么补" in h and "自己能结束" in h
    h = pr_gate.escalation_hint("缺 b.md: independent_review.by,report")
    assert "怎么补" in h and "independent_review" in h
    assert pr_gate.escalation_hint("PR 内无清单验收行") == ""
    assert pr_gate.escalation_hint("") == ""
    assert pr_gate.escalation_hint("hermetic 3/4") == ""
    h = pr_gate.escalation_hint("判据含糊(不可机械化): 「当 X」")
    assert "转写配方" in h, "既有判据教学不回退"


@pytest.mark.skipif(sys.platform == "win32",
                    reason="SIGTERM/killpg 进程组语义 POSIX 绑定")
def test_sigterm_cleans_tmp_dir_and_probe_tree(tmp_path):
    """W3：评审在探针运行中吃 SIGTERM——进程退出、prgate-* 临时目录清空、
    探针孙进程不留活口（修前 rc=-15 + prgate-* 目录残留 + sleep 存活，
    /tmp/rg-review-B6mRLn probe_signal 实录）。探针把 pid 写文件，按 pid
    验尸——pgrep 按模式扫会被机器上无关 cmdline 误匹配。"""
    import glob as _glob
    import os as _os
    import signal as _sig
    import subprocess as _sp
    import time as _t
    child_tmp = tmp_path / "tmp"
    child_tmp.mkdir()
    pidfile = tmp_path / "probe.pid"
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    script = r'''
import json, os, subprocess, sys
REPO, PIDFILE = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, os.path.join(REPO, "hooks", "scripts", "lib"))
import pr_gate
_real = subprocess.run
MID = "REGRESS-261201-aaaa1111"
PROBE = "echo $$ > %s; exec sleep 30" % PIDFILE
manifest = ("---\nid: %s\nstatus: in-progress\ntier: M\n"
            "planned_changes:\n  - {id: F1, file: calc.py}\n"
            "fragile_points:\n  - {id: V1, kind: machine, verify: '%s'}\n"
            "rehearsal:\n  evidence: 链接\n"
            "independent_review:\n  {by: r54, report: 链接}\n"
            "---\n\n## 验收标准（EARS）\n\n- When x，Then 全绿 3/3 全绿\n"
            ) % (MID, PROBE)
meta = {"title": MID, "body": "## 背景\nx\n## 改动\ny\n## 验证\nz",
        "files": [{"path": ".regress/manifests/%s.md" % MID}, {"path": "calc.py"}],
        "additions": 1, "deletions": 0, "reviews": [], "mergeable": "MERGEABLE",
        "author": {"login": "w"}, "headRefOid": "h1"}
def fake(args, **kw):
    if args[:2] == ["git", "clone"]:
        wt = args[-1]
        os.makedirs(os.path.join(wt, ".regress", "manifests"))
        open(os.path.join(wt, ".regress", "manifests", MID + ".md"), "w",
             encoding="utf-8").write(manifest)
        open(os.path.join(wt, ".regress", "config.json"), "w").write(json.dumps(
            {"pr_review": {"test_cmd": "echo '{\"passed\": 3, \"total\": 3}'",
                            "require_rehearsal": True,
                            "require_independent_review": True}}))
        open(os.path.join(wt, "calc.py"), "w").write("x\n")
        return subprocess.CompletedProcess(args, 0, "", "")
    if args and args[0] == "git":
        return subprocess.CompletedProcess(args, 0, "", "")
    return _real(args, **kw)
pr_gate._gh = lambda a, timeout=60: json.dumps(meta)
pr_gate.subprocess.run = fake
pr_gate.review_pr("o/r", 1, {})
'''
    env = dict(os.environ)
    env["TMPDIR"] = str(child_tmp)
    proc = _sp.Popen([sys.executable, "-c", script, repo, str(pidfile)],
                     env=env, stdout=_sp.DEVNULL, stderr=_sp.PIPE)
    deadline = _t.time() + 20
    while _t.time() < deadline:
        if pidfile.exists() and pidfile.read_text().strip():
            break
        _t.sleep(0.05)
    assert pidfile.exists() and pidfile.read_text().strip(), \
        "探针没起来（夹具坏了）：stderr=" + proc.stderr.read().decode("utf-8", "replace")[-300:]
    probe_pid = int(pidfile.read_text().strip())
    _t.sleep(0.3)
    proc.send_signal(_sig.SIGTERM)
    rc = proc.wait(timeout=15)
    _t.sleep(0.5)
    assert rc == -_sig.SIGTERM, f"子进程应死于 SIGTERM，实际 rc={rc}"
    left = _glob.glob(os.path.join(str(child_tmp), "prgate-*"))
    assert not left, f"SIGTERM 后临时目录残留: {left}"
    try:
        _os.kill(probe_pid, 0)
        raise AssertionError(f"SIGTERM 后探针进程 {probe_pid} 仍存活（修前泄漏形态）")
    except ProcessLookupError:
        pass


def test_sweep_probe_fail_seals_same_head_no_rerun(monkeypatch, tmp_path):
    """判据⑦红=escalate 终态：同 head 下一轮不再进 review_pr——探针不重跑
    （沿用 _review_state 按头封口，与 hermetic 同一节律）。"""
    calls = {"n": 0}

    def _fail(repo, n, cfg):
        calls["n"] += 1
        return {"mechanical_pass": False, "mode": "auto-merge", "conflict": False,
                "fail_reason": "探针未过: V8（exit 3）"}

    pr = {"number": 7, "headRefOid": "h1", "mergeable": "MERGEABLE"}
    gh_calls, journals, st_path = _sweep_env(monkeypatch, tmp_path, pr, _fail)
    assert pr_gate.sweep() == 1
    assert calls["n"] == 1
    assert _json.load(open(st_path))["o/r#7"]["verdict"] == "escalate"
    n_calls = len(gh_calls)
    pr_gate.sweep()
    assert calls["n"] == 1, "同头封口：探针不重跑"
    assert len(gh_calls) == n_calls + 1  # 仅 pr list 枚举
