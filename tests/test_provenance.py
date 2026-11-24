"""provenance（装机来源追踪，批233，评审 P1-8）的单元测试。

背景：实时钩子每次从磁盘重新执行，装机拷的是工作树文件——工作树含未提交
改动时，未经门禁测试的代码即刻上线。本模块给装机与自愈提供同一份答案：
这份装机面来自哪个提交、脏不脏。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "hooks", "scripts", "lib")))
import provenance as pv  # noqa: E402


def _git(root, *args):
    r = subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30)
    assert r.returncode == 0, r.stderr


def _repo(tmp_path):
    root = tmp_path / "plug"
    for d in ("hooks/scripts/lib", "scripts", "docs", ".zcode-plugin"):
        (root / d).mkdir(parents=True)
    for rel in ("hooks/scripts/guard.py", "scripts/heldout_gate.py",
                "docs/小白指南.md", "README.md", ".zcode-plugin/plugin.json"):
        (root / rel).write_text("x\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def test_clean_tree(tmp_path):
    p = pv.source_provenance(_repo(tmp_path))
    assert p["dirty"] == [] and p["commit"] not in ("", pv.UNKNOWN)


def test_modified_and_untracked_in_surface_listed(tmp_path):
    root = _repo(tmp_path)
    (root / "hooks/scripts/guard.py").write_text("y\n", encoding="utf-8")
    (root / "hooks/scripts/lib/new.py").write_text("z\n", encoding="utf-8")
    assert pv.source_provenance(root)["dirty"] == [
        "hooks/scripts/guard.py", "hooks/scripts/lib/new.py"]


def test_staged_counts_as_dirty(tmp_path):
    """门禁在提交之前跑测试——暂存区里有改动同样是「未提交」。"""
    root = _repo(tmp_path)
    (root / "hooks/scripts/guard.py").write_text("y\n", encoding="utf-8")
    _git(root, "add", "-A")
    assert pv.source_provenance(root)["dirty"] == ["hooks/scripts/guard.py"]


def test_dirty_outside_surface_not_listed(tmp_path):
    """README 不进运行副本——它脏不脏与装机无关。"""
    root = _repo(tmp_path)
    (root / "README.md").write_text("edited\n", encoding="utf-8")
    (root / "docs/reviews").mkdir()
    (root / "docs/reviews/x.md").write_text("new\n", encoding="utf-8")
    assert pv.source_provenance(root)["dirty"] == []


def test_non_ascii_path_not_octal_escaped(tmp_path):
    """git 缺省把非 ASCII 路径写成八进制转义——装机面含中文文档名，须关 quotepath。"""
    root = _repo(tmp_path)
    (root / "docs/小白指南.md").write_text("edited\n", encoding="utf-8")
    assert pv.source_provenance(root)["dirty"] == ["docs/小白指南.md"]


def test_non_git_tree_is_unknown_and_clean(tmp_path):
    d = tmp_path / "plain"
    d.mkdir()
    assert pv.source_provenance(d) == {"commit": pv.UNKNOWN, "dirty": []}


def test_git_failure_degrades(tmp_path, monkeypatch):
    """git 不可用 / 超时：按来源未知、不脏处理——来源追踪不许把装机搞停。"""
    def boom(*a, **k):
        raise OSError("no git")
    monkeypatch.setattr(pv.subprocess, "run", boom)
    assert pv.source_provenance(tmp_path) == {"commit": pv.UNKNOWN, "dirty": []}
