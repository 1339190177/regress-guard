"""传感器标定的测试（v2.8.37 批240）：红证配对工具与回路闭合读数。

背景标本：真实项目 T 根 594 次零测试放行、门禁盖章的 done 仅 1%，一个多月没人发现；
2026-11-24 对自仓的红证配对实验在 142 条新增测试里找到一条空测试，那次是一次性脚本。

红证用例在临时 git 仓库上逐提交构造四种形态，直接调接口并把两组隔离都关掉
（隔离本身要命名空间，测试环境未必允许——那条路径由「无隔离即拒」用例守着）。
"""
import json
import os
import subprocess
import sys

import pytest

import history
import redproof

HIST_CLI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "hooks", "scripts", "lib", "history.py")


def _git(repo, *args):
    p = subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    return p.stdout.strip()


def _commit(repo, message):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t.com")
    _git(r, "config", "user.name", "t")
    (r / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _commit(r, "c0 calc")
    (r / "tests").mkdir()
    (r / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (r / "tests" / "test_calc.py").write_text(
        "import calc\n\n\ndef test_add():\n    assert calc.add(1, 2) == 3\n", encoding="utf-8")
    _commit(r, "c1 tests")
    return r


def _pair(repo, rev, tmp_path):
    return redproof.run_pair(str(repo), rev, str(tmp_path / "work"),
                             redproof.file_command(str(repo)),
                             isolate_b=False, isolate_a=False, timeout=120)


def test_redproof_classifies_new_test_as_red(repo, tmp_path):
    """实现与测试写在同一个提交里：新测试在改动前的代码上红、在提交本身上绿。"""
    (repo / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
        encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "import calc\n\n\ndef test_add():\n    assert calc.add(1, 2) == 3\n"
        "\n\ndef test_sub():\n    assert calc.sub(3, 1) == 2\n", encoding="utf-8")
    rev = _commit(repo, "c2 sub")
    res = _pair(repo, rev, tmp_path)
    assert res["classes"]["red"] == ["test_sub"], res
    assert res["classes"]["green_at_base"] == [] and res["classes"]["module_red"] == []


def test_redproof_flags_green_at_base_and_suspects(repo, tmp_path):
    """改动前后都绿的测试单列；其中没有断言的、用 hasattr 守卫调被测对象的，标为空测试嫌疑。"""
    src = (repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    src += ("\n\ndef test_add_is_commutative():\n"
            "    assert calc.add(1, 2) == calc.add(2, 1)\n"
            "\n\ndef test_nothing_to_see():\n"
            "    calc.add(1, 1)\n"
            "\n\ndef test_guarded():\n"
            "    fn = calc.add if hasattr(calc, 'add') else None\n"
            "    assert fn is not None\n")
    (repo / "tests" / "test_calc.py").write_text(src, encoding="utf-8")
    rev = _commit(repo, "c3 invariants")
    res = _pair(repo, rev, tmp_path)
    assert sorted(res["classes"]["green_at_base"]) == [
        "test_add_is_commutative", "test_guarded", "test_nothing_to_see"], res
    assert res["classes"]["red"] == []
    assert res["suspects"] == {"test_nothing_to_see": "green_no_assert",
                               "test_guarded": "green_guarded"}, res


def test_redproof_control_group_excludes_env_failures(repo, tmp_path):
    """两组都红 = 环境因素，剔除，不算红证。"""
    src = (repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    src += "\n\ndef test_always_fails():\n    assert False\n"
    (repo / "tests" / "test_calc.py").write_text(src, encoding="utf-8")
    rev = _commit(repo, "c4 always fails")
    res = _pair(repo, rev, tmp_path)
    assert res["classes"]["both_fail"] == ["test_always_fails"], res
    assert res["classes"]["red"] == []
    s = redproof.summarize([res])
    assert s["red"] is None if "red" not in s else s["red"] == 0
    assert s["red_proof_rate"] is None and s["both_fail"] == 1


def test_redproof_module_level_red(repo, tmp_path):
    """新测试文件导入的模块在改动前不存在：模块级红，不算逐条验证过的红。"""
    (repo / "helper.py").write_text("def double(x):\n    return 2 * x\n", encoding="utf-8")
    (repo / "tests" / "test_helper.py").write_text(
        "import helper\n\n\ndef test_double():\n    assert helper.double(2) == 4\n",
        encoding="utf-8")
    rev = _commit(repo, "c5 helper")
    res = _pair(repo, rev, tmp_path)
    assert res["classes"]["module_red"] == ["test_double"], res
    assert res["classes"]["red"] == []
    s = redproof.summarize([res])
    assert s["unpairable_rate"] == 1.0 and s["red_proof_rate"] is None


def test_redproof_ignores_production_modules_named_test(repo, tmp_path):
    """标本（2026-11-24）：本仓的 hooks/scripts/lib/test_runner.py 是生产模块，名字以
    test_ 开头。把它当测试文件铺进「改动前的代码」，批231 的 19 条红证里 16 条被
    误判成「改动前也绿」。目录外的同名嫌疑要看内容里真有测试定义。"""
    (repo / "app").mkdir()
    (repo / "app" / "test_engine.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    _commit(repo, "c2 engine v1")
    (repo / "app" / "test_engine.py").write_text(
        "def run():\n    return 2\n", encoding="utf-8")
    (repo / "tests" / "test_engine.py").write_text(
        "from app import test_engine\n\n\ndef test_run():\n    assert test_engine.run() == 2\n",
        encoding="utf-8")
    rev = _commit(repo, "c3 engine v2")
    assert redproof.changed_test_files(str(repo), rev) == ["tests/test_engine.py"]
    res = _pair(repo, rev, tmp_path)
    assert res["classes"]["red"] == ["test_run"], res


def test_redproof_refuses_without_isolation(repo, monkeypatch, capsys):
    """旧代码上的测试会做旧代码做过的事（批229 标本：测试向手机发真实推送）——
    没有网络隔离就拒绝，且不建任何工作树。"""
    monkeypatch.setattr(redproof, "isolation_available", lambda: False)
    rc = redproof.main([str(repo)])
    out = capsys.readouterr().out
    assert rc == 2 and "拒绝运行" in out and "A 组必须隔离" in out
    assert len(_git(repo, "worktree", "list").splitlines()) == 1


def test_redproof_unmeasurable_is_honest(tmp_path):
    """认不出测试命令就如实报不可测——不伪造成红或绿。"""
    bare = tmp_path / "bare"
    bare.mkdir()
    _git(bare, "init", "-q")
    _git(bare, "config", "user.email", "t@t.com")
    _git(bare, "config", "user.name", "t")
    (bare / "README.md").write_text("x\n", encoding="utf-8")
    _commit(bare, "c0")
    data = redproof.run(str(bare))
    assert "不可测" in data["error"]
    assert "红证率" not in redproof.format_report(data)


def test_redproof_cleans_up_worktrees(repo, tmp_path):
    """跑完之后仓库里不留工作树登记，临时目录不留东西。"""
    (repo / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
        encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "import calc\n\n\ndef test_add():\n    assert calc.add(1, 2) == 3\n"
        "\n\ndef test_sub():\n    assert calc.sub(3, 1) == 2\n", encoding="utf-8")
    _commit(repo, "c2 sub")
    work = tmp_path / "work"
    work.mkdir()
    res = _pair(repo, _git(repo, "rev-parse", "HEAD"), tmp_path)
    assert res["classes"]["red"] == ["test_sub"]
    assert len(_git(repo, "worktree", "list").splitlines()) == 1
    leftovers = [n for n in os.listdir(work) if n.startswith(("a-", "b-"))]
    assert leftovers == [], leftovers        # 工作树目录清掉了；结果文件与假 HOME 是调用方的临时目录
    data = redproof.run(str(repo), limit=5, isolate_b=False, isolate_a=False, timeout=120)
    assert data["summary"]["red"] == 1
    assert len(_git(repo, "worktree", "list").splitlines()) == 1


# ── 回路闭合 ───────────────────────────────────────────────────────

def _passes(rd, n, runner, note=""):
    """追加 n 次放行事件；时间戳按文件里已有行数递增——读数按时间排序，乱序会算错「最近」。"""
    path = os.path.join(rd, "history.jsonl")
    try:
        with open(path, encoding="utf-8") as f:
            base = sum(1 for _ in f)
    except OSError:
        base = 0
    with open(path, "a", encoding="utf-8") as f:
        for i in range(n):
            day = base + i + 1
            f.write(json.dumps({"timestamp": f"2026-{1 + day // 28:02d}-{1 + day % 28:02d}T10:00:00",
                                "event": "commit_passed", "manifest_id": f"R{day}",
                                "runner": runner, "note": note}) + "\n")


def test_loop_health_detects_open_loop(tmp_path):
    """标本：真实项目 T 根 594 次零测试放行——最近一段放行里几乎没跑过测试。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    _passes(rd, 10, "none", "no_active_manifest")
    lh = history.loop_health(str(rd))
    assert lh["state"] == "open" and lh["ran"] == 0
    assert lh["unverified_by"] == {"no_active_manifest": 10}
    text = history.format_loop_health(str(rd))
    assert "开路" in text and "no_active_manifest 10" in text and "test_runner.cmd" in text
    # 缓存命中算跑过：同一棵树刚才被真跑过
    _passes(rd, 0, "none")
    with open(os.path.join(rd, "history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": "2026-11-20T10:00:00", "event": "commit_passed",
                            "runner": "none", "cached": True}) + "\n")
    assert history.loop_health(str(rd))["ran"] == 1


def test_loop_health_closed_and_idle(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _passes(rd, 3, "pytest")
    idle = history.loop_health(str(rd))
    assert idle["state"] == "idle" and idle["rate"] is None
    idle_text = history.format_loop_health(str(rd))
    assert "样本不足" in idle_text and "⚠️ 开路" not in idle_text
    _passes(rd, 7, "pytest")
    assert history.loop_health(str(rd))["state"] == "closed"
    _passes(rd, 5, "none", "quick_no_runner_exempt")
    lh = history.loop_health(str(rd))
    assert lh["state"] == "partial" and lh["ran"] == 10 and lh["window"] == 15
    assert history.loop_health(str(rd), window=5)["state"] == "open"
    p = subprocess.run([sys.executable, HIST_CLI, str(tmp_path), "loophealth"],
                       capture_output=True, text=True, encoding="utf-8",
                       env=dict(os.environ, PYTHONUTF8="1"), timeout=60)
    assert "部分开路" in p.stdout, p.stdout + p.stderr


def test_startup_digest_names_open_loop(tmp_path, monkeypatch):
    """回路开路的项目开会话：项目经验摘要首行点名，内容不变不重复注入。"""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "sh-cal", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "hooks", "scripts", "self_heal.py"))
    self_heal = _ilu.module_from_spec(spec)
    spec.loader.exec_module(self_heal)
    rd = tmp_path / ".regress"
    rd.mkdir()
    _passes(rd, 10, "none", "no_active_manifest")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    for key in ("ZCODE_PROJECT_DIR",):
        monkeypatch.delenv(key, raising=False)
    first = self_heal._project_digest()
    assert first and first.startswith("【regress-guard 项目经验】\n⚠️ 门禁回路开路"), first
    assert self_heal._project_digest() is None
    # 回路闭合后不再提
    _passes(rd, 40, "pytest")
    again = self_heal._project_digest()
    assert again is None or "回路开路" not in again
