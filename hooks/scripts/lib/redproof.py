#!/usr/bin/env python3
"""红证配对（v2.8.37，批240）——传感器标定：新增的测试在改动之前的代码上会不会红。

门禁越硬，系统精度越取决于传感器（灵敏度理论）。测试全绿只说明「现在绿」，不说明
这些测试能变红。一条在改动前后都绿的新测试，要么是不变式（本来就该新旧都绿），
要么是空测试——后者是验证主权里最常见的一种：判据在，但抓不到它要抓的东西。

做法（2026-11-24 首次实验的固化：那次 109 秒跑完 15 个提交、找到一条空测试）：
  A 组 = 改动前的代码 + 该提交新增或修改的测试文件
  B 组 = 提交本身的代码 + 同样的测试文件（只在本组有红时跑，作对照）
  新增测试函数逐条配对分类：
    red           A 红 B 绿——这条测试真的能红（逐条验证过）
    module_red    A 组整个文件导入失败（新功能不存在）——单条断言的敏感性没验证到
    green_at_base A B 都绿——不变式或空测试，单列；再用空测试探针筛嫌疑
    both_fail     A B 都红——环境因素，剔除
    not_collected 没跑到的——A 组超时、被跳过或没产出结果
  读数两个，别混着看：
    红证率 = red ÷ (red + green_at_base)——只在逐条配对成功的范围里算
    结构性不可配对占比 = (module_red + not_collected) ÷ 全部新增测试——测试与实现
      写在同一个提交里时必然偏高，它会把红证率的分母做小，读的时候要看它

空测试探针（顾问预审补的盲区）：恒绿的空测试在配对里落进 green_at_base，会被当成
噪声滤掉。所以对 green_at_base 再看两眼——函数体里没有任何断言（green_no_assert），
或者用 hasattr 守卫着调被测对象（green_guarded：被测函数不存在时悄悄走旁路）。只是
嫌疑，不是判决：不变式测试也可能长这样，要人看一眼。

隔离：旧代码上的测试会做旧代码做过的事（批229 标本：适配器端到端用例每跑一次向
手机发真实推送）。A 组必须在无网络的用户命名空间里跑（unshare -rn）并给一个假 HOME，
机器不支持就直接拒绝；B 组跑的是提交本身的代码，隔离可用就隔离，--no-isolation
只放开 B 组。

逐文件测试命令：pytest 项目自动识别；其他项目在 .regress/config.json 的
test_runner.redproof_cmd 里写带 {files} 与 {out} 占位的命令（{files} 展开成多个
参数，{out} 是 junit xml 的输出路径），否则如实报不可测。

不做门禁：这是标定与抽查工具。自仓实测红证率健康，默认门禁只会增加仪式——项目
接入时跑一次，之后定期抽查。修复写在 tests/ 目录里的提交（比如把修复写进夹具）
会让 A 组也绿，工具分不清，只能靠人看单子。
"""
import argparse
import ast
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

DEFAULT_LIMIT = 10
RUN_TIMEOUT_S = 240
CLASSES = ("red", "module_red", "green_at_base", "both_fail", "not_collected")
SUSPECTS = ("green_no_assert", "green_guarded")
_SUSPECT_WHY = {"green_no_assert": "函数体里没有任何断言",
                "green_guarded": "用 hasattr 守卫着调被测对象"}
_NEW_TEST_RE = re.compile(r"^\+\s*(?:async\s+)?def\s+(test_\w+)", re.M)
_WORST = {"pass": 0, "skip": 1, "fail": 2}


def _git(repo, *args, check=True):
    p = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", check=check, timeout=120)
    return p.stdout


_TEST_DIRS = ("tests", "test", "__tests__", "spec", "specs", "e2e")


def _in_test_dir(path):
    return any(p in _TEST_DIRS for p in path.split("/")[:-1])


def _defines_tests(repo, rev, path):
    """文件内容里有没有测试定义（Python 看 def test_）。只在目录外的同名嫌疑上用。"""
    try:
        blob = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=repo, capture_output=True,
                              timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "def test_" in blob.decode("utf-8", errors="replace")


def _looks_like_test_file(path, repo=None, rev=None):
    """测试文件的判据。

    测试目录下的文件都算（夹具、conftest 与测试同生命周期）。目录外的只认
    test_*.py / *_test.py / *.test.* / *.spec.* 这些命名惯例——而且 Python 的还要
    看内容里真有 def test_：标本（2026-11-24）——本仓的 hooks/scripts/lib/test_runner.py
    是生产模块，名字以 test_ 开头，被当成测试文件铺进「改动前的代码」之后，批231
    的 19 条红证里有 16 条被误判成「改动前也绿」。"""
    base = path.split("/")[-1]
    if _in_test_dir(path):
        return True
    named = ((base.startswith("test_") or base.endswith("_test.py")) and base.endswith(".py")) \
        or ".test." in base or ".spec." in base
    if not named:
        return False
    if base.endswith(".py"):
        return _defines_tests(repo, rev, path) if repo and rev else False
    return True


def changed_test_files(repo, rev):
    # 根提交没有父提交，配不了对：当作「没有可配对的测试文件」
    p = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AM", rev + "^", rev],
                       cwd=repo, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    if p.returncode != 0:
        return []
    return [f for f in p.stdout.splitlines()
            if f and _looks_like_test_file(f, repo, rev)]


def new_test_names(repo, rev):
    diff = _git(repo, "diff", "-U0", rev + "^", rev)
    return sorted(set(_NEW_TEST_RE.findall(diff)))


def list_revs(repo, since=None, limit=DEFAULT_LIMIT):
    """近期动过 Python 测试、且新增了测试函数的提交：[(完整 sha, 标题)]，新到旧。"""
    args = ["log", "--no-merges", "--format=%H%x00%s"]
    if since:
        args.append(f"--since={since}")
    out = []
    for line in _git(repo, *args).splitlines():
        sha, _, subject = line.partition("\x00")
        if not sha or not changed_test_files(repo, sha) or not new_test_names(repo, sha):
            continue
        out.append((sha, subject))
        if len(out) >= limit:
            break
    return out


def isolation_available():
    """本机能不能起无网络的用户命名空间。"""
    if not shutil.which("unshare"):
        return False
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _is_pytest_repo(repo):
    if any(os.path.exists(os.path.join(repo, n)) for n in ("pytest.ini", "conftest.py")):
        return True
    tracked = _git(repo, "ls-files")
    return any(f.endswith(".py") and _in_test_dir(f) and os.path.basename(f).startswith("test_")
               for f in tracked.splitlines())


def file_command(repo, cfg=None):
    """逐文件测试命令模板（含 {files} / {out} 占位）；认不出返回 None。"""
    raw = (cfg or {}).get("redproof_cmd")
    if raw:
        return shlex.split(str(raw))
    if _is_pytest_repo(repo):
        return ["{python}", "-m", "pytest", "{files}", "-q", "-p", "no:cacheprovider",
                "-o", "addopts=", "--tb=line", "--junitxml={out}"]
    return None


def _env_prefix(home):
    """洁净环境：假 HOME、UTF-8、不留字节码；用户级 site-packages 经 PYTHONPATH 带上
    （pytest 多半装在那里）。不带任何凭据与项目变量。"""
    import site
    path = os.path.dirname(sys.executable) + ":/usr/bin:/bin"
    prefix = ["env", "-i", f"HOME={home}", f"PATH={path}", "LANG=C.UTF-8",
              "LC_ALL=C.UTF-8", "PYTHONUTF8=1", "PYTHONDONTWRITEBYTECODE=1"]
    usersite = site.getusersitepackages()
    if usersite and os.path.isdir(usersite):
        prefix.append(f"PYTHONPATH={usersite}")
    return prefix


def _expand(cmd_template, files, out):
    argv = []
    for arg in cmd_template:
        arg = arg.replace("{out}", out).replace("{python}", sys.executable)
        if "{files}" in arg:
            before, _, after = arg.partition("{files}")
            argv += [before + f + after for f in files]
        else:
            argv.append(arg)
    return argv


def _parse_junit(path):
    """junit xml → {测试函数基名: pass|skip|fail}（参数化的按基名取最差）。"""
    res = {}
    if not path or not os.path.isfile(path):
        return res
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return res
    for tc in root.iter("testcase"):
        name = (tc.get("name") or "").split("[")[0]
        if not name:
            continue
        if tc.find("failure") is not None or tc.find("error") is not None:
            st = "fail"
        elif tc.find("skipped") is not None:
            st = "skip"
        else:
            st = "pass"
        if res.get(name) is None or _WORST[st] > _WORST[res[name]]:
            res[name] = st
    return res


def _run(cmd_template, wd, files, out, home, isolate, timeout=RUN_TIMEOUT_S):
    argv = (["unshare", "-rn"] if isolate else []) + _env_prefix(home) \
        + _expand(cmd_template, files, out)
    try:
        p = subprocess.run(argv, cwd=wd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        rc, tail = p.returncode, (p.stdout[-400:] + p.stderr[-400:])
    except subprocess.TimeoutExpired:
        rc, tail = "timeout", ""
    return {"rc": rc, "outcomes": _parse_junit(out), "tail": tail}


def _overlay(repo, rev, files, worktree):
    for f in files:
        blob = subprocess.run(["git", "show", f"{rev}:{f}"], cwd=repo, capture_output=True,
                              check=True, timeout=60).stdout
        dst = os.path.join(worktree, f)
        os.makedirs(os.path.dirname(dst) or worktree, exist_ok=True)
        with open(dst, "wb") as fh:
            fh.write(blob)


def classify(names, a, a_rc, b, b_ran):
    """逐条配对。b 为 None 表示对照组没跑（A 组没有红，不需要）。"""
    out = {k: [] for k in CLASSES}
    for n in names:
        sa = a.get(n)
        sb = b.get(n) if b is not None else ("pass" if sa == "pass" else None)
        if sa is None:
            out["module_red" if a_rc == 2 else "not_collected"].append(n)
        elif sa == "fail" and sb == "pass":
            out["red"].append(n)
        elif sa == "pass":
            out["green_at_base"].append(n)
        elif sa == "fail" and sb == "fail":
            out["both_fail"].append(n)
        else:
            out["not_collected"].append(n)
    return out


def _test_bodies(source):
    """{测试函数名: 函数体 ast 节点列表}——解析失败返回空。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    return {n.name: n.body for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}


def _asserts_in(body):
    for node in body:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assert):
                return True
            if isinstance(sub, ast.Call):
                fn = sub.func
                name = getattr(fn, "attr", None) or getattr(fn, "id", "") or ""
                if name in ("raises", "warns", "fail") or name.startswith("assert_"):
                    return True
    return False


def _guarded(body):
    """函数体里用 hasattr(...) 做判断——被测对象不存在时可能悄悄走旁路。"""
    for node in body:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and getattr(sub.func, "id", "") == "hasattr":
                return True
    return False


def suspect_flags(repo, rev, green_names):
    """空测试探针：对「改动前后都绿」的新增测试看两眼。

    green_no_assert——函数体里没有任何断言（也没走 pytest.raises 一类）
    green_guarded  ——函数体里有 hasattr 守卫：被测对象不存在时可能悄悄走旁路
    只是嫌疑，不是判决：不变式测试也可能长这样，要人看一眼。"""
    flags = {}
    if not green_names:
        return flags
    wanted = set(green_names)
    for f in changed_test_files(repo, rev):
        if not f.endswith(".py"):
            continue
        source = subprocess.run(["git", "show", f"{rev}:{f}"], cwd=repo, capture_output=True,
                                timeout=60).stdout.decode("utf-8", errors="replace")
        for name, body in _test_bodies(source).items():
            if name not in wanted or name in flags:
                continue
            if not _asserts_in(body):
                flags[name] = "green_no_assert"
            elif _guarded(body):
                flags[name] = "green_guarded"
    return flags


def run_pair(repo, rev, tmp, cmd_template, isolate_b=True, isolate_a=True,
             timeout=RUN_TIMEOUT_S):
    """一个提交的配对。返回结果 dict；临时工作树在返回前清掉。"""
    parent = _git(repo, "rev-parse", rev + "^").strip()
    files = changed_test_files(repo, rev)
    names = new_test_names(repo, rev)
    home = os.path.join(tmp, "home")
    os.makedirs(home, exist_ok=True)
    rec = {"rev": rev[:7], "subject": _git(repo, "log", "-1", "--format=%s", rev).strip()[:60],
           "files": len(files), "new_tests": len(names)}
    wt = os.path.join(tmp, "a-" + rev[:7])
    try:
        _git(repo, "worktree", "add", "--detach", wt, parent)
        try:
            _overlay(repo, rev, files, wt)
            a = _run(cmd_template, wt, files, os.path.join(tmp, f"{rev[:7]}-a.xml"),
                     home, isolate_a, timeout)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", wt], cwd=repo,
                           capture_output=True, timeout=120)
    except subprocess.CalledProcessError as e:
        rec["error"] = f"工作树建不起来：{e.stderr[-200:] if e.stderr else e}"
        return rec
    b = None
    if "fail" in a["outcomes"].values():
        wtb = os.path.join(tmp, "b-" + rev[:7])
        try:
            _git(repo, "worktree", "add", "--detach", wtb, rev)
            try:
                b = _run(cmd_template, wtb, files, os.path.join(tmp, f"{rev[:7]}-b.xml"),
                         home, isolate_b, timeout)
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", wtb], cwd=repo,
                               capture_output=True, timeout=120)
        except subprocess.CalledProcessError:
            b = None
    classes = classify(names, a["outcomes"], a["rc"], b["outcomes"] if b else None, b is not None)
    rec.update(classes=classes, suspects=suspect_flags(repo, rev, classes["green_at_base"]),
               a_rc=a["rc"], b_rc=(b["rc"] if b else None))
    if classes["not_collected"] or classes["both_fail"]:
        rec["tail"] = a["tail"][-300:]
    return rec


def summarize(results):
    tot = {k: 0 for k in CLASSES}
    suspects = {}
    revs = 0
    for r in results:
        if "classes" not in r:
            continue
        revs += 1
        for k in CLASSES:
            tot[k] += len(r["classes"][k])
        suspects.update(r.get("suspects") or {})
    paired = tot["red"] + tot["green_at_base"]
    new_tests = sum(tot.values())
    unpairable = tot["module_red"] + tot["not_collected"]
    return {"revs": revs, **tot, "new_tests": new_tests, "suspects": suspects,
            "red_proof_rate": (tot["red"] / paired) if paired else None,
            "unpairable_rate": (unpairable / new_tests) if new_tests else None}


def run(repo, limit=DEFAULT_LIMIT, since=None, cfg=None, isolate_b=True,
        isolate_a=True, timeout=RUN_TIMEOUT_S):
    """对一个仓库跑一轮。返回 {"results": [...], "summary": {...}} 或 {"error": …}。"""
    cmd = file_command(repo, cfg)
    if cmd is None:
        return {"error": "不可测：不是 pytest 项目，且 .regress/config.json 的 "
                         "test_runner.redproof_cmd 没有配逐文件测试命令"}
    results = []
    with tempfile.TemporaryDirectory(prefix="rg-redproof-") as tmp:
        for rev, _subject in list_revs(repo, since=since, limit=limit):
            results.append(run_pair(repo, rev, tmp, cmd, isolate_b=isolate_b,
                                    isolate_a=isolate_a, timeout=timeout))
    try:
        subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"results": results, "summary": summarize(results)}


def format_report(data):
    if "error" in data:
        return data["error"]
    s = data["summary"]
    lines = [f"红证配对：{s['revs']} 个提交、{s['new_tests']} 条新增测试",
             "  结构性不可配对占比："
             + (f"{s['unpairable_rate']:.0%}" if s["unpairable_rate"] is not None else "缺（零样本）")
             + f"（模块级红 {s['module_red']} + 没跑到 {s['not_collected']}——"
               "测试与实现写在同一个提交里时必然偏高，它会把红证率的分母做小）",
             "  红证率："
             + (f"{s['red_proof_rate']:.0%}" if s["red_proof_rate"] is not None else "缺（零样本）")
             + f"（改动前红、改动后绿 {s['red']} 条 ÷ 可逐条配对的 "
               f"{s['red'] + s['green_at_base']} 条）",
             f"  改动前也绿 {s['green_at_base']} 条（不变式或空测试，单列）"
             f"｜两组都红 {s['both_fail']} 条（环境因素，已剔除）"]
    if s["suspects"]:
        by_flag = {k: [n for n, f in s["suspects"].items() if f == k] for k in SUSPECTS}
        lines.append("  ⚠️ 空测试嫌疑（改动前也绿，且"
                     + "；".join(f"{_SUSPECT_WHY[k]} {len(v)} 条" for k, v in by_flag.items() if v)
                     + "）——只是嫌疑，要人看一眼：")
        for name, flag in sorted(s["suspects"].items()):
            lines.append(f"      {name}——{_SUSPECT_WHY[flag]}")
    for r in data["results"]:
        if "classes" not in r:
            lines.append(f"  {r['rev']} {r.get('error', '没有结果')}")
            continue
        c = r["classes"]
        lines.append(f"  {r['rev']} 新增 {r['new_tests']} 条：红 {len(c['red'])} / "
                     f"模块级红 {len(c['module_red'])} / 改动前也绿 {len(c['green_at_base'])} / "
                     f"两组都红 {len(c['both_fail'])} / 没跑到 {len(c['not_collected'])}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="红证配对：新增的测试在改动之前的代码上会不会红")
    ap.add_argument("repo", nargs="?", default=".", help="仓库目录（默认当前目录）")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="最多看几个提交")
    ap.add_argument("--since", default=None, help="只看这个日期之后的提交（如 2026-11-01）")
    ap.add_argument("--config", default=None, help="项目 .regress/config.json 的路径")
    ap.add_argument("--no-isolation", action="store_true",
                    help="对照组（提交本身的代码）不在网络隔离里跑；旧代码一组始终隔离")
    ap.add_argument("--journal", action="store_true", help="把汇总落一条 red_proof 到地层")
    args = ap.parse_args(argv)
    repo = os.path.abspath(args.repo)
    if not os.path.isdir(os.path.join(repo, ".git")):
        print(f"红证配对：{repo} 不是 git 仓库")
        return 2
    if not isolation_available():
        print("红证配对：拒绝运行——本机起不了无网络的用户命名空间（unshare -rn），"
              "而旧代码上的测试会做旧代码做过的事（批229 标本：测试向手机发真实推送）。"
              "A 组必须隔离，没有放开的开关。")
        return 2
    cfg = {}
    cfg_path = args.config or os.path.join(repo, ".regress", "config.json")
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = (json.load(f).get("test_runner") or {})
        except (OSError, ValueError):
            cfg = {}
    data = run(repo, limit=args.limit, since=args.since, cfg=cfg,
               isolate_b=not args.no_isolation)
    print(format_report(data))
    if args.journal and "summary" in data:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            from journal import journal_append
            journal_append("red_proof", start_dir=repo, **data["summary"])
        except Exception:
            pass    # 地层是增强
    return 0


if __name__ == "__main__":
    sys.exit(main())
