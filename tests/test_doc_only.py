"""批254（v2.8.51）纯文档跳全套：分类器单测 + 门禁主流程/预检端到端。

口径：暂存文件**全部**命中 test_runner.doc_only_paths 才跳过测试运行器；
任一代码文件、删除/重命名/符号链接/子模块、合并进行态、暂存为空、git 报错
——一律照跑全套（不确定就全跑）。observe 模式只留痕照跑。
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "scripts", "lib"))

import doc_only as D  # noqa: E402
from test_pre_commit_guard import (  # noqa: E402
    _ACC_OK, _M_FULL, _counting_runner, _runner_count, _run_precheck,
    _write_manifest, project, read_history, run_guard)

project  # pytest 夹具导入面：夹具按本模块命名空间解析，裸引用示使用（ruff F401/F811 静音）

_M_WITH_DOC = _M_FULL.replace(
    '  - id: F1\n    file: "src/app.js"\n    type: method-logic\n',
    '  - id: F1\n    file: "src/app.js"\n    type: method-logic\n'
    '  - id: F2\n    file: "docs/fitness/cockpit.md"\n    type: doc\n')


def _git(p, *args):
    return subprocess.run(["git", "-C", str(p), *args], capture_output=True,
                          text=True, encoding="utf-8", check=True)


def _repo(tmp_path):
    p = tmp_path / "r"
    p.mkdir()
    _git(p, "init", "-q")
    _git(p, "config", "user.email", "t@t.com")
    _git(p, "config", "user.name", "t")
    (p / "src").mkdir()
    (p / "src" / "app.js").write_text("x = 1\n", encoding="utf-8")
    (p / "docs" / "治理").mkdir(parents=True)
    (p / "docs" / "治理" / "a.md").write_text("a\n", encoding="utf-8")
    (p / "AGENTS.md").write_text("# a\n", encoding="utf-8")
    (p / ".regress" / "manifests").mkdir(parents=True)
    (p / ".regress" / "manifests" / "R1.md").write_text("---\nid: R1\n---\n", encoding="utf-8")
    _git(p, "add", "-A")
    _git(p, "commit", "-q", "-m", "init")
    return p


def _touch(p, rel, text="more\n"):
    with open(p / rel, "a", encoding="utf-8") as f:
        f.write(text)


# ─── 分类器 ───────────────────────────────────────────────

def test_all_doc_skips(tmp_path):
    p = _repo(tmp_path)
    _touch(p, "docs/治理/a.md")
    _touch(p, "AGENTS.md")
    _touch(p, ".regress/manifests/R1.md")
    _git(p, "add", "-A")
    r = D.classify(p, {})
    assert r["skip"] is True and r["would_skip"] is True and r["count"] == 3


def test_mixed_code_runs_full(tmp_path):
    p = _repo(tmp_path)
    _touch(p, "docs/治理/a.md")
    _touch(p, "src/app.js")
    _git(p, "add", "-A")
    r = D.classify(p, {})
    assert r["skip"] is False and r["reason"] == "mixed"
    assert "src/app.js" in r["non_doc"]


def test_deletion_is_not_doc_only(tmp_path):
    p = _repo(tmp_path)
    _git(p, "rm", "-q", "docs/治理/a.md")
    r = D.classify(p, {})
    assert r["skip"] is False and r["reason"] == "mixed"


def test_rename_is_add_plus_delete(tmp_path):
    """--no-renames 下重命名＝A+D：两端都在白名单也不算纯文档。"""
    p = _repo(tmp_path)
    _git(p, "mv", "docs/治理/a.md", "docs/治理/b.md")
    r = D.classify(p, {})
    assert r["skip"] is False and r["reason"] == "mixed"


def test_symlink_is_not_doc_only(tmp_path):
    p = _repo(tmp_path)
    os.symlink("../../AGENTS.md", p / "docs" / "治理" / "link.md")
    _git(p, "add", "-A")
    r = D.classify(p, {})
    assert r["skip"] is False
    assert any("120000" in x for x in r["non_doc"])


def test_custom_paths_override_default(tmp_path):
    p = _repo(tmp_path)
    cfg = {"test_runner": {"doc_only_paths": ["docs/**"]}}
    _touch(p, "docs/治理/a.md")
    _git(p, "add", "-A")
    assert D.classify(p, cfg)["skip"] is True
    _touch(p, "AGENTS.md")
    _git(p, "add", "-A")
    assert D.classify(p, cfg)["skip"] is False, "AGENTS.md 不在自定义范围"


def test_empty_paths_disables(tmp_path):
    p = _repo(tmp_path)
    _touch(p, "docs/治理/a.md")
    _git(p, "add", "-A")
    r = D.classify(p, {"test_runner": {"doc_only_paths": []}})
    assert r["active"] is False and r["reason"] == "no_paths"


def test_observe_mode_only_records(tmp_path):
    p = _repo(tmp_path)
    _touch(p, "docs/治理/a.md")
    _git(p, "add", "-A")
    r = D.classify(p, {"test_runner": {"doc_only_mode": "observe"}})
    assert r["would_skip"] is True and r["skip"] is False and r["mode"] == "observe"


def test_mode_off(tmp_path):
    p = _repo(tmp_path)
    _touch(p, "docs/治理/a.md")
    _git(p, "add", "-A")
    r = D.classify(p, {"test_runner": {"doc_only_mode": "off"}})
    assert r["active"] is False and r["skip"] is False


def test_empty_stage_and_git_error(tmp_path):
    p = _repo(tmp_path)
    assert D.classify(p, {})["reason"] == "empty_stage"
    assert D.classify(tmp_path / "nope", {})["reason"] == "git_error"


def test_merge_in_progress_runs_full(tmp_path):
    p = _repo(tmp_path)
    _touch(p, "docs/治理/a.md")
    _git(p, "add", "-A")
    mh = subprocess.run(["git", "-C", str(p), "rev-parse", "--git-path", "MERGE_HEAD"],
                        capture_output=True, text=True, encoding="utf-8").stdout.strip()
    open(mh if os.path.isabs(mh) else os.path.join(str(p), mh), "w").close()
    r = D.classify(p, {})
    assert r["skip"] is False and r["reason"] == "in_progress:MERGE_HEAD"


def test_match_path_semantics():
    pats = ["docs/治理/**", "AGENTS.md", "*.txt", "docs/计划/*.md"]
    assert D.match_path("docs/治理/x.md", pats)
    assert D.match_path("docs/治理/a/b/c.md", pats)
    assert not D.match_path("docs/治理x/a.md", pats)
    assert D.match_path("docs/治理", pats)  # 目录本身也命中
    assert D.match_path("AGENTS.md", pats)
    assert not D.match_path("sub/AGENTS.md", pats), "裸文件名只匹配仓根"
    assert D.match_path("a/b/notes.txt", pats) and not D.match_path("a/b/notes.log", pats)
    assert D.match_path("docs/计划/p.md", pats) and not D.match_path("docs/计划/x/p.md", pats)


def test_last_full_counts_skips_cached_and_doc_only(tmp_path):
    h = tmp_path / "history.jsonl"
    h.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in [
        {"event": "commit_passed", "passed": "10", "total": "10", "cached": "False",
         "timestamp": "2026-12-04T10:00:00"},
        {"event": "commit_passed", "passed": 0, "total": 0, "cached": "doc_only",
         "timestamp": "2026-12-04T11:00:00"},
        {"event": "commit_passed", "passed": "10", "total": "10", "cached": True,
         "timestamp": "2026-12-04T12:00:00"},
    ]) + "\n", encoding="utf-8")
    assert D.last_full_counts(tmp_path) == (10, 10, "2026-12-04T10:00")
    assert D.last_full_counts(tmp_path / "nope") is None


# ─── 门禁主流程（正式提交）─────────────────────────────────

def test_commit_doc_only_skips_runner(project):
    """全部命中 → runner 一次都不被调、放行、事件 cached="doc_only"、行尾计数不对账。"""
    _counting_runner(project)
    _write_manifest(project, _M_WITH_DOC + _ACC_OK)
    (project / "docs" / "fitness").mkdir(parents=True)
    (project / "docs" / "fitness" / "cockpit.md").write_text("驾驶舱\n", encoding="utf-8")
    _git(project, "add", "docs/fitness/cockpit.md")
    code, err, _ = run_guard("git commit -m 治理（R1）；1/1", project)
    assert code == 0, err
    assert "纯文档提交" in err and "跳过全套" in err
    assert _runner_count(project) == 0, "runner 不该被调用"
    ev = read_history(project)
    passed = [e for e in ev if e.get("event") == "commit_passed"][-1]
    assert passed.get("cached") == "doc_only"
    notes = [e.get("note") for e in ev if e.get("event") == "note"]
    assert "doc_only_skip" in notes and "count_note_doc_only" in notes
    assert not [e for e in ev if e.get("event") == "commit_blocked"], "行尾计数不对账"
    stamped = (project / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "status: done" in stamped and "未跑全套" in stamped


def test_commit_mixed_still_runs_full(project):
    """混入一个代码文件 → 照跑全套（runner 计 1），事件 cached 不是 doc_only。"""
    _counting_runner(project)
    _write_manifest(project, _M_WITH_DOC + _ACC_OK)
    (project / "docs" / "fitness").mkdir(parents=True)
    (project / "docs" / "fitness" / "cockpit.md").write_text("驾驶舱\n", encoding="utf-8")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _git(project, "add", "docs/fitness/cockpit.md", "src/app.js")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert _runner_count(project) == 1
    passed = [e for e in read_history(project) if e.get("event") == "commit_passed"][-1]
    assert passed.get("cached") != "doc_only" and "doc_only" not in err.split("test_runner")[0]


def test_observe_mode_runs_full_and_leaves_note(project):
    _counting_runner(project)
    _write_manifest(project, _M_WITH_DOC + _ACC_OK)
    (project / ".regress" / "config.json").write_text(json.dumps({
        "strict": True, "test_runner": {"doc_only_mode": "observe"}}), encoding="utf-8")
    (project / "docs" / "fitness").mkdir(parents=True)
    (project / "docs" / "fitness" / "cockpit.md").write_text("驾驶舱\n", encoding="utf-8")
    _git(project, "add", "docs/fitness/cockpit.md")
    code, err, _ = run_guard("git commit -m 治理（R1）；1/1", project)
    assert code == 0, err
    assert _runner_count(project) == 1, "observe 只留痕，照跑"
    assert "observe" in err
    assert "doc_only_observe" in [e.get("note") for e in read_history(project)]


# ─── 预检 ─────────────────────────────────────────────────

def test_precheck_doc_only_returns_without_running(project):
    _counting_runner(project)
    _write_manifest(project, _M_WITH_DOC + _ACC_OK)
    (project / "docs" / "fitness").mkdir(parents=True)
    (project / "docs" / "fitness" / "cockpit.md").write_text("驾驶舱\n", encoding="utf-8")
    _git(project, "add", "docs/fitness/cockpit.md")
    code, err, out = _run_precheck(project, "治理（R1）")
    assert code == 0, err
    assert "预检不跑全套" in out and "提交命令骨架" in out
    assert _runner_count(project) == 0


def test_precheck_mixed_still_runs(project):
    _counting_runner(project)
    _write_manifest(project, _M_WITH_DOC + _ACC_OK)
    (project / "docs" / "fitness").mkdir(parents=True)
    (project / "docs" / "fitness" / "cockpit.md").write_text("驾驶舱\n", encoding="utf-8")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _git(project, "add", "docs/fitness/cockpit.md", "src/app.js")
    code, err, out = _run_precheck(project, "改动（R1）")
    assert code == 0, err
    assert "实测 passed/total：1/1" in out and _runner_count(project) == 1
