"""test_runner 的单元测试。

覆盖：detect_runner（项目探测）和各 _parse_* 函数。
不测 run_tests（依赖真实测试运行器，在 E2E 测）。
"""
import sys
import os
import json

LIB = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib")
sys.path.insert(0, LIB)

from test_runner import (detect_runner, _parse_jest, _parse_pytest,
                         run_tests, _parse_junitxml)


# ─── detect_runner 测试 ───────────────────────────────

def test_detect_jest(tmp_path):
    """有 package.json + jest 依赖 → 检测到 jest。"""
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "test",
        "devDependencies": {"jest": "^29.0.0"}
    }), encoding="utf-8")
    runner, cmd = detect_runner(str(tmp_path))
    assert runner == "jest"
    assert "jest" in cmd


def test_detect_vitest(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "devDependencies": {"vitest": "^1.0.0"}
    }), encoding="utf-8")
    runner, _ = detect_runner(str(tmp_path))
    assert runner == "vitest"


def test_detect_pytest(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]", encoding="utf-8")
    runner, cmd = detect_runner(str(tmp_path))
    assert runner == "pytest"
    assert "pytest" in cmd


def test_detect_pytest_conftest(tmp_path):
    (tmp_path / "conftest.py").write_text("", encoding="utf-8")
    runner, _ = detect_runner(str(tmp_path))
    assert runner == "pytest"


def test_detect_maven(tmp_path):
    (tmp_path / "pom.xml").write_text("<project></project>", encoding="utf-8")
    runner, _ = detect_runner(str(tmp_path))
    assert runner == "maven"


def test_detect_go(tmp_path):
    (tmp_path / "go.mod").write_text("module test", encoding="utf-8")
    runner, _ = detect_runner(str(tmp_path))
    assert runner == "go"


def test_detect_none(tmp_path):
    """无任何标记文件 → 返回 (None, None)。"""
    runner, cmd = detect_runner(str(tmp_path))
    assert runner is None
    assert cmd is None


def test_detect_broken_package_json(tmp_path):
    """package.json 损坏 → 跳过 Node.js 探测，不崩溃。"""
    (tmp_path / "package.json").write_text("not json", encoding="utf-8")
    runner, _ = detect_runner(str(tmp_path))
    # 损坏的 package.json 不应导致崩溃
    assert runner is None


# ─── _parse_jest 测试 ─────────────────────────────────

def test_parse_jest_pass():
    """jest 全通过的结果正确解析。"""
    jest_output = json.dumps({
        "testResults": [{
            "assertionResults": [
                {"status": "passed", "fullName": "test A"},
                {"status": "passed", "fullName": "test B"},
            ],
            "startTime": 1000,
            "endTime": 2000,
        }]
    })
    result = _parse_jest(jest_output, 0)
    assert result["status"] == "pass"
    assert result["total"] == 2
    assert result["passed"] == 2
    assert result["failed"] == 0


def test_parse_jest_fail():
    """jest 有失败的结果正确解析。"""
    jest_output = json.dumps({
        "testResults": [{
            "assertionResults": [
                {"status": "passed", "fullName": "test A"},
                {"status": "failed", "fullName": "test B",
                 "failureMessages": ["Expected 3, got 2"]},
            ]
        }]
    })
    result = _parse_jest(jest_output, 1)
    assert result["status"] == "fail"
    assert result["total"] == 2
    assert result["passed"] == 1
    assert result["failed"] == 1
    assert len(result["failures"]) == 1
    assert result["failures"][0]["test"] == "test B"


def test_parse_jest_empty():
    """jest 空输出靠 exit code 判断。"""
    result = _parse_jest("no json here", 0)
    assert result["status"] == "pass"  # exit 0


def test_parse_jest_empty_fail():
    result = _parse_jest("no json here", 1)
    assert result["status"] == "fail"


# ─── _parse_pytest 测试 ───────────────────────────────

def test_parse_pytest_pass():
    output = "===== 3 passed in 0.12s ====="
    result = _parse_pytest(output, 0)
    assert result["status"] == "pass"
    assert result["passed"] == 3


def test_parse_pytest_fail():
    output = "FAILED test_one\n===== 2 passed, 1 failed in 0.5s ====="
    result = _parse_pytest(output, 1)
    assert result["status"] == "fail"
    assert result["passed"] == 2
    assert result["failed"] == 1


def test_parse_pytest_errors():
    output = "===== 1 passed, 2 errors in 1.0s ====="
    result = _parse_pytest(output, 1)
    assert result["status"] == "fail"


def test_parse_jest_with_coverage(tmp_path):
    """jest 结果带覆盖率汇总时正确读取。"""
    import json as _json
    cov_dir = tmp_path / ".regress" / ".coverage"
    cov_dir.mkdir(parents=True)
    (cov_dir / "coverage-summary.json").write_text(_json.dumps(
        {"total": {"lines": {"pct": 87.5}}}
    ), encoding="utf-8")
    result = _parse_jest("", 0, project_dir=str(tmp_path))
    assert result.get("coverage_pct") == 88


def test_parse_jest_coverage_missing(tmp_path):
    """无覆盖率文件时 coverage_pct 为 None，不崩溃。"""
    result = _parse_jest("", 0, project_dir=str(tmp_path))
    assert result.get("coverage_pct") is None


# ─── P0-4：嵌套仓探测（评审批次一） ─────────────────────

def test_detect_nested_subrepo(tmp_path):
    """.regress 在根、pytest.ini+tests/ 在子仓 → 探测到 pytest 且 cwd 指子仓。

    治"17 份清单 0 份 hook 标 done"：嵌套布局下旧探测永远 none。"""
    from test_runner import _detect
    root = tmp_path / "workspace"
    sub = root / "regress-guard"
    (root / ".regress").mkdir(parents=True)
    sub.mkdir(parents=True)
    (sub / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (sub / "tests").mkdir()
    (sub / "tests" / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
    runner, cmd, cwd = _detect(str(root))
    assert runner == "pytest"
    assert cwd == str(sub)


def test_detect_skips_dependency_dirs(tmp_path):
    """marker 与测试文件不同在的子目录（纯依赖/样例）不误判（顾问补强）。"""
    from test_runner import _detect
    root = tmp_path / "workspace"
    (root / ".regress").mkdir(parents=True)
    vend = root / "vendor-sample"
    vend.mkdir()
    (vend / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")  # 只有 marker，无测试文件
    (vend / "raw.py").write_text("x = 1\n", encoding="utf-8")
    runner, cmd, cwd = _detect(str(root))
    assert runner is None


def test_hermetic_env_strips_host_identity(monkeypatch):
    """门禁跑测试剥宿主身份变量（三连标本源头收口），其余继承。"""
    from test_runner import hermetic_env
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-x")
    monkeypatch.setenv("ZCODE_PROJECT_DIR", "/host/proj")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    env = hermetic_env()
    assert "CLAUDE_SESSION_ID" not in env and "ZCODE_PROJECT_DIR" not in env
    assert "PATH" in env


# ─── v1.69（058-F4）：超时配置钮 test_runner.timeout ────────────

def test_timeout_config_knob(tmp_path):
    """缺省 120 / 配置生效 / 坏配置回退——套件越过硬编码窗口时门禁不误杀。"""
    import importlib.util as ilu
    spec = ilu.spec_from_file_location(
        "tr-knob", os.path.join(LIB, "test_runner.py"))
    tr = ilu.module_from_spec(spec)
    spec.loader.exec_module(tr)
    d = tmp_path / "proj"
    (d / ".regress").mkdir(parents=True)
    assert tr._timeout_for(str(d)) == 120  # 无配置
    (d / ".regress" / "config.json").write_text(
        json.dumps({"test_runner": {"timeout": 300}}), encoding="utf-8")
    assert tr._timeout_for(str(d)) == 300  # 配置生效
    (d / ".regress" / "config.json").write_text("{bad", encoding="utf-8")
    assert tr._timeout_for(str(d)) == 120  # 坏配置回退


# ─── v1.95.0（123）：跳过不算通过——skipped 进分母+透传 ───

def test_parse_pytest_skip_in_denominator():
    """外部评审实证洞的回归锚：『1 passed, 1 skipped』≠ 1/1 全过。"""
    out = ".....s.\n===== 1 passed, 1 skipped in 0.05s ====="
    r = _parse_pytest(out, 0)
    assert r["status"] == "pass"
    assert r["total"] == 2 and r["passed"] == 1 and r["skipped"] == 1


def test_parse_pytest_skip_word_order_variant():
    """词序变体兜底：skipped 出现在 deselected 混排里也能抓到。"""
    out = "===== 2 passed, 1 deselected, 3 skipped in 0.1s ====="
    r = _parse_pytest(out, 0)
    assert r["skipped"] == 3 and r["total"] == 5 and r["passed"] == 2


def test_parse_pytest_xfailed_not_in_denominator():
    """xfailed 语义=已知问题（代码里承认过），故意不进分母（WORKFLOW 记边界）。"""
    out = "===== 2 passed, 1 xfailed in 0.1s ====="
    r = _parse_pytest(out, 0)
    assert r["skipped"] == 0 and r["total"] == 2


def test_parse_pytest_no_skip_unchanged():
    out = "===== 3 passed in 0.1s ====="
    r = _parse_pytest(out, 0)
    assert r["total"] == 3 and r["passed"] == 3 and r["skipped"] == 0


def test_parse_pytest_skip_in_fail_branch():
    out = "FF.s\n===== 1 failed, 1 passed, 1 skipped in 0.1s ====="
    r = _parse_pytest(out, 1)
    assert r["status"] == "fail" and r["skipped"] == 1
    assert r["total"] == 3 and r["failed"] == 1


def test_parse_jest_skip_todo_counted():
    """jest/vitest：skipped/todo/pending/disabled 计入 skipped 字段（分母本含）。"""
    jest_output = json.dumps({
        "testResults": [{
            "assertionResults": [
                {"status": "passed", "fullName": "a"},
                {"status": "skipped", "fullName": "b"},
                {"status": "todo", "fullName": "c"},
                {"status": "pending", "fullName": "d"},
                {"status": "failed", "fullName": "e",
                 "failureMessages": ["boom"]},
            ]}]})
    r = _parse_jest(jest_output, 1)
    assert r["total"] == 5 and r["passed"] == 1 and r["failed"] == 1
    assert r["skipped"] == 3


def test_detect_vitest_output_file(tmp_path):
    """v1.95.1（124）：vitest 落盘同 jest——主路走文件，stdout 贪心提取仅 fallback。"""
    (tmp_path / "package.json").write_text(json.dumps(
        {"devDependencies": {"vitest": "^1.0.0"}}), encoding="utf-8")
    runner, cmd = detect_runner(str(tmp_path))
    assert runner == "vitest"
    # v1.96.0（125）：绝对路径（锚定 project 的 .regress，防嵌套布局错位）
    assert ("--outputFile=" + os.path.join(str(tmp_path), ".regress",
                                            ".vitest-result.json")) in cmd


# ─── v1.96.0（125）：junitxml 机读面 ───

def test_junit_real_pytest_all_forms(tmp_path):
    """真 pytest 子进程端到端：1 过+1 跳+1 xfail+1 败——xfail 不进分母（聚合
    skipped 混淆 skip+xfail 的实证坑，逐 case type 拆）。"""
    (tmp_path / ".regress").mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_jx.py").write_text(
        "import pytest\n"
        "def test_ok():\n    assert True\n"
        "@pytest.mark.skip(reason='125')\n"
        "def test_skipped():\n    assert False\n"
        "@pytest.mark.xfail(reason='known')\n"
        "def test_xfailed():\n    assert False\n"
        "def test_failed():\n    assert 1 == 2\n",
        encoding="utf-8")
    runner, cmd = detect_runner(str(tmp_path))
    assert runner == "pytest" and any(c.startswith("--junitxml=") for c in cmd)
    r = run_tests(str(tmp_path))
    assert r["parse"] == "junitxml"
    assert r["status"] == "fail"
    assert r["passed"] == 1 and r["failed"] == 1
    assert r["skipped"] == 1 and r["total"] == 3  # xfail 蒸发（既定语义）


def test_junit_stale_result_file_not_misread(tmp_path):
    """残档错读防线：运行前主动清残档——上次留下的 xml 不会被当本次结果。"""
    (tmp_path / ".regress").mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_jx2.py").write_text(
        "def test_only():\n    assert True\n", encoding="utf-8")
    # 预埋一份"上次"的残档（形态=多例有败）
    (tmp_path / ".regress" / ".pytest-result.xml").write_text(
        '<testsuites><testsuite tests="9" errors="0" failures="5" skipped="0">'
        "</testsuite></testsuites>", encoding="utf-8")
    r = run_tests(str(tmp_path))
    assert r["parse"] == "junitxml" and r["status"] == "pass"
    assert r["passed"] == 1 and r["total"] == 1  # 残档 9/5 没有被误读


def test_regex_fallback_when_no_regress(tmp_path):
    """无 .regress（独立 CLI 场景）不加 junitxml flag → 正则 fallback 行为不变。"""
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_fb.py").write_text(
        "import pytest\n"
        "def test_ok():\n    assert True\n"
        "@pytest.mark.skip(reason='x')\n"
        "def test_sk():\n    assert False\n", encoding="utf-8")
    runner, cmd = detect_runner(str(tmp_path))
    assert runner == "pytest" and not any(c.startswith("--junitxml=") for c in cmd)
    r = run_tests(str(tmp_path))
    assert r["parse"] == "regex"
    assert r["passed"] == 1 and r["skipped"] == 1 and r["total"] == 2


def test_parse_junitxml_unit():
    """解析器单元：xfail/xpass type 拆分+testsuites 包装层+坏档 None。"""
    good = tmp_path_maker = None  # noqa: F841
    p_xml = ("<?xml version='1.0'?><testsuites><testsuite name='t'>"
             "<testcase name='a'/>"
             "<testcase name='b'><skipped type='pytest.skip'/></testcase>"
             "<testcase name='c'><skipped type='pytest.xfail'/></testcase>"
             "<testcase name='d'><skipped type='pytest.xpass'/></testcase>"
             "<testcase name='e'><failure message='x'/></testcase>"
             "<testcase name='f'><error message='y'/></testcase>"
             "</testsuite></testsuites>")
    import pathlib
    import tempfile
    d = pathlib.Path(tempfile.mkdtemp())
    f = d / "r.xml"
    f.write_text(p_xml, encoding="utf-8")
    c = _parse_junitxml(str(f))
    assert c == {"passed": 1, "failed": 1, "errors": 1, "skipped": 1}
    assert _parse_junitxml(str(d / "nope.xml")) is None
    bad = d / "bad.xml"
    bad.write_text("not-xml <<<", encoding="utf-8")
    assert _parse_junitxml(str(bad)) is None


def test_parse_junitxml_unit_multi_child():
    """130（批评家 run3 历史发现）：前置附属元素/多子元素形态——全子元素
    扫描不误分类（旧 kids[0] 逻辑会把带前置 system-out 的失败例记 passed）。"""
    import pathlib
    import tempfile
    d = pathlib.Path(tempfile.mkdtemp())
    xml = ("<?xml version='1.0'?><testsuites><testsuite>"
           "<testcase name='pre'><system-out>noise</system-out>"
           "<failure message='x'/></testcase>"
           "<testcase name='rerun'><failure message='a'/>"
           "<failure message='b'/></testcase>"
           "<testcase name='ok'/></testcase>"
           "</testsuite></testsuites>").replace(
               "<testcase name='ok'/></testcase>", "<testcase name='ok'/>")
    f = d / "m.xml"
    f.write_text(xml, encoding="utf-8")
    c = _parse_junitxml(str(f))
    assert c["failed"] == 3   # pre 记败（旧逻辑误 passed）+rerun 按次计 2
    assert c["passed"] == 1


def test_junit_collection_error_end_to_end(tmp_path):
    """130：errors 桶集成锚（批评家 run3：无锚的桶=纸面能力）——坏 conftest
    真子进程：collection error 计入 failed、状态 fail。"""
    (tmp_path / ".regress").mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "conftest.py").write_text("def broken(:\n", encoding="utf-8")
    r = run_tests(str(tmp_path))
    assert r["status"] == "fail"
    assert (r["failed"] or 0) >= 1  # collection error 入 errors→failed 侧
    assert r["parse"] == "junitxml" or r["parse"] == "regex"


# ─── 批156：增量映射器（all-or-nothing） ────────────────

def _mk_proj_inc(tmp_path, test_files=("tests/test_app.py",)):
    for f in test_files:
        p = tmp_path / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    return tmp_path


def test_map_incremental_same_name(tmp_path):
    from test_runner import map_incremental
    proj = _mk_proj_inc(tmp_path)
    sub, why = map_incremental(proj, ["src/app.py"], {})
    assert sub == ["tests/test_app.py"] and why == "mapped-1"


def test_map_incremental_alias_table(tmp_path):
    from test_runner import map_incremental
    proj = _mk_proj_inc(tmp_path, ("tests/test_rbe.py",))
    cfg = {"test_runner": {"test_map": {
        "hooks/scripts/read_before_edit_guard.py": "tests/test_rbe.py"}}}
    sub, _ = map_incremental(proj, ["hooks/scripts/read_before_edit_guard.py"], cfg)
    assert sub == ["tests/test_rbe.py"]


def test_map_incremental_unmapped_falls_full(tmp_path):
    from test_runner import map_incremental
    proj = _mk_proj_inc(tmp_path)
    sub, why = map_incremental(proj, ["src/app.py", "src/orphan.py"], {})
    assert sub is None and why.startswith("unmapped:src/orphan.py")


def test_map_incremental_shared_fixture_forces_full(tmp_path):
    from test_runner import map_incremental
    proj = _mk_proj_inc(tmp_path)
    sub, why = map_incremental(proj, ["src/app.py", "conftest.py"], {})
    assert sub is None and why.startswith("shared-fixture:conftest")


def test_map_incremental_test_file_itself(tmp_path):
    from test_runner import map_incremental
    proj = _mk_proj_inc(tmp_path)
    sub, _ = map_incremental(proj, ["tests/test_app.py"], {})
    assert sub == ["tests/test_app.py"]


# ─── 批157 并行测试档 ─────────────────────────────────

def _xdist_ok():
    import importlib.util
    return importlib.util.find_spec("xdist") is not None


def _mk_cfg(tmp_path, **tr):
    (tmp_path / ".regress").mkdir(exist_ok=True)
    (tmp_path / ".regress" / "config.json").write_text(
        json.dumps({"test_runner": tr}), encoding="utf-8")
    return tmp_path


def test_parallel_for_config_variants(tmp_path):
    """true=auto；正整数=workers:N；假值/字符串=现行为（[], None）。"""
    from test_runner import _parallel_for
    p = _mk_cfg(tmp_path, parallel=True)
    flags, state = _parallel_for(str(p))
    if _xdist_ok():
        assert flags == ["-n", "auto", "--dist", "loadfile"]
        assert state == "auto"
    else:
        assert flags == [] and state == "unavailable"
    p2 = _mk_cfg(tmp_path, parallel=4)
    flags2, state2 = _parallel_for(str(p2))
    if _xdist_ok():
        assert flags2 == ["-n", "4", "--dist", "loadfile"]
        assert state2 == "workers:4"
    p3 = _mk_cfg(tmp_path, parallel=False)
    assert _parallel_for(str(p3)) == ([], None)
    p4 = _mk_cfg(tmp_path, parallel="yes")
    assert _parallel_for(str(p4)) == ([], None)


def test_parallel_for_unavailable_fallback(tmp_path, monkeypatch):
    """请求并行但 xdist 缺装 → ([], "unavailable")（优化位不拦，回退串行）。"""
    import importlib.util
    p = _mk_cfg(tmp_path, parallel=True)
    real = importlib.util.find_spec

    def _fake(name, *a, **k):
        return None if name == "xdist" else real(name, *a, **k)
    monkeypatch.setattr(importlib.util, "find_spec", _fake)
    from test_runner import _parallel_for
    assert _parallel_for(str(p)) == ([], "unavailable")


def test_parallel_no_config_default_unchanged(tmp_path):
    """未配置 parallel → run_tests 结果无 parallel 键（逐位现行为）。"""
    _mk_cfg(tmp_path)
    for f in ("tests/test_a.py",):
        p = tmp_path / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    r = run_tests(str(tmp_path))
    assert r["status"] == "pass"
    assert "parallel" not in r


def test_parallel_e2e_junitxml_counts(tmp_path):
    """xdist+ junitxml 真跑：3 文件×2 例 → total==6 计数精确（顾问护栏①：
    controller 合并 worker 结果的版本差异，用真跑计数钉死）。"""
    if not _xdist_ok():
        import pytest
        pytest.skip("pytest-xdist 未安装")
    _mk_cfg(tmp_path, parallel=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    for i in range(3):
        p = tmp_path / f"tests/test_p{i}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def test_a():\n    assert True\n\n\n"
                     "def test_b():\n    assert True\n", encoding="utf-8")
    r = run_tests(str(tmp_path))
    assert r["status"] == "pass", r.get("raw_snippet", "")
    assert r["parallel"] == "auto"
    assert r["total"] == 6 and r["passed"] == 6


# ─── 批215（公网 issue#4 次生）：分档超时 + 粗粒度失败诚实化 ───

def test_timeout_tiered_defaults(tmp_path):
    """maven/gradle 缺省 900s（Spring Boot 全量常态 5-15 分钟），其余 120s 不变。
    批231：custom（显式命令）900s；npm-test 300s（真实项目实测 48s、21 段）。"""
    import test_runner as tr
    assert tr._timeout_for(str(tmp_path), "maven") == 900
    assert tr._timeout_for(str(tmp_path), "gradle") == 900
    assert tr._timeout_for(str(tmp_path), "pytest") == 120
    assert tr._timeout_for(str(tmp_path), None) == 120
    assert tr._timeout_for(str(tmp_path), "custom") == 900
    assert tr._timeout_for(str(tmp_path), "npm-test") == 300


def test_timeout_config_override_wins(tmp_path):
    """config 覆写钮优先级不变（分档只影响缺省）。"""
    import test_runner as tr
    (tmp_path / ".regress").mkdir()
    (tmp_path / ".regress" / "config.json").write_text(
        json.dumps({"test_runner": {"timeout": 300}}), encoding="utf-8")
    assert tr._timeout_for(str(tmp_path), "maven") == 300
    assert tr._timeout_for(str(tmp_path), "pytest") == 300


def test_coarse_result_honest_failure_message():
    """粗粒度 runner exit≠0：明示「未解析到用例级结果」——mise/工具链报错
    不再伪装成「0 失败/0 通过」（issue#4 标本：用户误判测试跑了全挂）。"""
    import test_runner as tr
    r = tr._coarse_result("maven", 1, "mise ERROR java is not a valid shim")
    assert r["status"] == "fail"
    msg = r["failures"][0]["message"]
    assert "未解析到用例级结果" in msg and "工具链" in msg
    assert "mise ERROR" in msg, "原始输出仍须在场（诊断面）"
    ok = tr._coarse_result("maven", 0, "BUILD SUCCESS")
    assert ok["status"] == "pass" and ok["failures"] == []


# ─── 批231（评审 P0-3）：显式命令、嵌套探测、node:test 解析 ───────
#
# 标本：真实项目的工作区根 594 次放行 runner 全为 none、门禁盖章的 done 仅
# 7/697；子包层 195 次 npm-test 真跑但计数全 0/0。根因三处：探测只认 tests/
# 目录与 Python 测试文件名（嵌套的 *.test.mjs 认不出）；npm-test 只看退出码；
# 无运行器话术把「手动置 done」列为出路。

def _tap_summary(tests, passed, failed):
    return (f"# tests {tests}\n# suites 0\n# pass {passed}\n# fail {failed}\n"
            "# cancelled 0\n# skipped 0\n# todo 0\n# duration_ms 9\n")


def _cfg(tmp_path, **test_runner):
    (tmp_path / ".regress").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".regress" / "config.json").write_text(
        json.dumps({"test_runner": test_runner}), encoding="utf-8")
    return str(tmp_path)


def test_cmd_config_overrides_detection(tmp_path):
    """显式 test_runner.cmd 优先于一切自动探测（项目里同时有 pytest.ini）。
    自动探测永远有认不出的形态，显式声明是确定性出口。"""
    import test_runner as tr
    p = _cfg(tmp_path, cmd="pnpm test")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    runner, cmd, cwd = tr._detect(p)
    assert runner == "custom" and cwd == p
    assert cmd[-1] == "pnpm test" and "-c" in cmd       # 经 shell 执行（跨平台前缀）
    assert tr.detect_runner(p) == ("custom", cmd)      # 二元组入口同语义


def test_cmd_cwd_relative_to_project_root(tmp_path):
    """cwd 相对项目根（.regress 所在目录）——嵌套布局：根无 package.json，
    测试入口在子包。"""
    import test_runner as tr
    p = _cfg(tmp_path, cmd="pnpm test", cwd="device-access-platform")
    (tmp_path / "device-access-platform").mkdir()
    runner, cmd, cwd = tr._detect(p)
    assert runner == "custom"
    assert cwd == os.path.join(p, "device-access-platform")


def test_cmd_config_absent_keeps_autodetect(tmp_path):
    """没填 cmd（空白串 / 非字符串）→ 自动探测原样；custom 缺省预算同 JVM 档。"""
    import test_runner as tr
    p = _cfg(tmp_path, cmd="   ")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    assert tr._detect(p)[0] == "pytest"
    p2 = _cfg(tmp_path / "b", cmd=["not", "a", "string"])
    assert tr._detect(p2)[0] is None
    assert tr._timeout_for(p, "custom") == 900


def test_parse_node_test_tap_summary():
    """TAP 汇总行（node --test 在非终端下的缺省 reporter）：计数与失败名。"""
    import test_runner as tr
    out = ("TAP version 13\nok 1 - subtraction\n"
           "not ok 2 - addition\n  ---\n  error: '2 === 3'\n  ...\n"
           "ok 3 - skipped-by-directive # SKIP\n"
           "not ok 4 - pending-case # TODO\n" + _tap_summary(4, 2, 1))
    r = tr._parse_node_test(out, 1)
    assert r["runner"] == "node-test" and r["status"] == "fail"
    assert (r["total"], r["passed"], r["failed"]) == (4, 2, 1)
    names = [f["test"] for f in r["failures"]]
    assert "addition" in names
    assert not any("SKIP" in n or "TODO" in n for n in names), "带指令的行不是失败"


def test_parse_node_test_spec_reporter():
    """spec reporter（终端下的缺省）：ℹ 前缀；todo 计入 skipped——跑了但不算验证。"""
    import test_runner as tr
    out = ("✔ addition (0.5ms)\n  ✖ subtraction (1.2ms)\n"
           "ℹ tests 5\nℹ suites 0\nℹ pass 4\nℹ fail 1\nℹ cancelled 0\n"
           "ℹ skipped 1\nℹ todo 1\nℹ duration_ms 20\n")
    r = tr._parse_node_test(out, 1)
    assert r["status"] == "fail" and (r["total"], r["passed"], r["failed"]) == (5, 4, 1)
    assert r["skipped"] == 2
    assert r["failures"][0]["test"] == "subtraction"


def test_parse_node_test_sums_multiple_blocks():
    """pnpm test 串联多段 node --test：各段汇总求和。只取最后一段=计数偏小，
    行尾 N/N 对账跟着错（V1）。"""
    import test_runner as tr
    out = _tap_summary(3, 2, 1) + "\n> lint ok\n\n" + _tap_summary(10, 10, 0)
    r = tr._parse_node_test(out, 1)
    assert (r["total"], r["passed"], r["failed"]) == (13, 12, 1)
    assert r["status"] == "fail"


def test_parse_node_test_prefixed_blocks():
    """带前缀的汇总段：pnpm --filter / -r 递归跑各包时每行前有「包名 脚本名: 」
    ——真实项目 T 的 npm test 实测形态（首版正则要求行首是 #，这一类段整段漏算：
    真机验收抓出，桩数据里不会出现）。"""
    import test_runner as tr
    pre = "apps/tenant-web test: "
    out = (_tap_summary(17, 17, 0) + "\n"
           + "".join(f"{pre}# {k} {v}\n" for k, v in
                     (("tests", 87), ("suites", 6), ("pass", 67), ("fail", 0),
                      ("cancelled", 0), ("skipped", 20), ("todo", 0)))
           + pre + "# duration_ms 10594.99\n")
    r = tr._parse_node_test(out, 0)
    assert (r["total"], r["passed"], r["failed"], r["skipped"]) == (104, 84, 0, 20)
    assert r["status"] == "pass"
    fail_out = pre + "not ok 3 - login flow\n" + pre + _tap_summary(4, 3, 1)
    assert tr._parse_node_test(fail_out, 1)["failures"][0]["test"] == "login flow"


def test_parse_node_test_exit_code_wins_on_all_pass_counts():
    """汇总行说全过、退出码却非零（测试之后的步骤挂了，如 lint）→ 判失败。"""
    import test_runner as tr
    assert tr._parse_node_test(_tap_summary(4, 4, 0), 1)["status"] == "fail"
    assert tr._parse_node_test(_tap_summary(4, 4, 0), 0)["status"] == "pass"


def test_parse_node_test_none_when_no_summary():
    """没有汇总行 → None（调用方退粗粒度并标注 exit-only，不伪造计数）。"""
    import test_runner as tr
    assert tr._parse_node_test("BUILD SUCCESS\n", 0) is None
    assert tr._parse_node_test("", 1) is None


def test_looks_like_tests_accepts_nested_js_test_files(tmp_path):
    """colocated 测试散在子目录（deploy/scripts/*.test.mjs）——顶层列表看不到；
    下钻只对 npm-test 开放。返回强度：tests/ 目录 2、顶层测试文件 1、
    仅下钻可见 0、不算 -1。"""
    import test_runner as tr
    sub = tmp_path / "pkg"
    (sub / "deploy" / "scripts").mkdir(parents=True)
    (sub / "deploy" / "scripts" / "architecture.test.mjs").write_text("", encoding="utf-8")
    assert tr._looks_like_tests(str(sub), "npm-test") == 0
    assert tr._looks_like_tests(str(sub), "jest") == -1, "非 npm-test 不下钻（旧保守规则）"
    (sub / "deploy" / "scripts" / "architecture.test.mjs").unlink()
    (sub / "src" / "x.spec.ts").parent.mkdir(parents=True)
    (sub / "src" / "x.spec.ts").write_text("", encoding="utf-8")
    assert tr._looks_like_tests(str(sub), "npm-test") == 0, "*.spec.* 同认"
    (sub / "top.test.tsx").write_text("", encoding="utf-8")
    assert tr._looks_like_tests(str(sub), "jest") == 1, "顶层 *.test.* 对任何 runner 都算"
    (sub / "tests").mkdir()
    assert tr._looks_like_tests(str(sub), "pytest") == 2


def test_looks_like_tests_ignores_dependency_dirs(tmp_path):
    """V3：测试文件只在 node_modules / 产物目录里 → 不算测试现场（依赖自带
    测试不是本项目的），也不为其付出遍历代价。"""
    import test_runner as tr
    sub = tmp_path / "pkg"
    (sub / "node_modules" / "dep").mkdir(parents=True)
    (sub / "node_modules" / "dep" / "x.test.js").write_text("", encoding="utf-8")
    (sub / ".next" / "cache").mkdir(parents=True)
    (sub / ".next" / "cache" / "y.test.js").write_text("", encoding="utf-8")
    assert tr._looks_like_tests(str(sub), "npm-test") == -1


def test_looks_like_tests_bounded_walk(tmp_path):
    """V3：下钻有界——深过上限的测试文件认不出（宁可漏认也不无界遍历：
    _detect 每次提交都被调用，缓存键也调）。"""
    import test_runner as tr
    d = tmp_path / "pkg"
    deep = d
    for i in range(12):
        deep = deep / f"L{i}"
    deep.mkdir(parents=True)
    (deep / "x.test.ts").write_text("", encoding="utf-8")
    assert tr._looks_like_tests(str(d), "npm-test") == -1


def test_detect_stronger_site_wins_over_directory_order(tmp_path):
    """回归锚（真机验收抓出）：候选子项目按测试现场强度择优，并列才按目录序。

    标本=本工作区的形状：目录序在前的子项目带 jest 依赖、测试文件嵌在 src/
    （旧规则认不出），其后才是 pytest 子仓。首版对所有 runner 开放下钻，
    前者被判成测试现场并抢走归属——门禁会去跑它的几个 jest 用例而不是全套
    pytest。现：jest 子项目维持旧保守规则（不下钻=不算），归属不变；
    即便换成能被下钻认出的 npm-test 子项目（强度 0），也胜不过 tests/ 目录（2）。"""
    import test_runner as tr
    root = tmp_path / "ws"
    (root / ".regress").mkdir(parents=True)
    a = root / "a-demo"
    (a / "src").mkdir(parents=True)
    (a / "package.json").write_text(json.dumps(
        {"devDependencies": {"jest": "^29.0.0"}}), encoding="utf-8")
    (a / "src" / "math.test.js").write_text("", encoding="utf-8")
    b = root / "b-guard"
    (b / "tests").mkdir(parents=True)
    (b / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (b / "tests" / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
    runner, cmd, cwd = tr._detect(str(root))
    assert (runner, cwd) == ("pytest", str(b))
    # 换成下钻才认得出的 npm-test 子项目（强度 0）：仍胜不过 tests/ 目录（2）
    (a / "package.json").write_text(json.dumps(
        {"scripts": {"test": "node --test"}}), encoding="utf-8")
    assert tr._detect(str(root))[0] == "pytest"
    # 顶层测试文件（强度 1）同样胜过仅下钻可见（0）——与目录序无关
    c = root / "c-top"
    c.mkdir()
    (c / "package.json").write_text(json.dumps(
        {"scripts": {"test": "node --test"}}), encoding="utf-8")
    (c / "y.test.js").write_text("", encoding="utf-8")
    assert tr._detect(str(root))[2] == str(b)
    # 没有更强的现场时，下钻可见的 npm-test 子项目才接管
    (b / "tests" / "test_x.py").unlink()
    import os
    os.rmdir(b / "tests")
    assert tr._detect(str(root))[0] == "npm-test"


def test_detect_nested_package_with_colocated_tests(tmp_path):
    """T 标本：工作区根无 package.json；子包有 test 脚本、测试文件是嵌套的
    *.test.mjs——此前从根探测永远 none（根层 594 次放行 runner 全 none 的根因）。"""
    import test_runner as tr
    root = tmp_path / "ws"
    (root / ".regress").mkdir(parents=True)
    sub = root / "device-access-platform"
    (sub / "deploy" / "scripts").mkdir(parents=True)
    (sub / "package.json").write_text(json.dumps(
        {"name": "dap", "scripts": {"test": "node --test deploy/scripts/"}}),
        encoding="utf-8")
    (sub / "deploy" / "scripts" / "a.test.mjs").write_text("", encoding="utf-8")
    runner, cmd, cwd = tr._detect(str(root))
    assert runner == "npm-test" and cwd == str(sub)


def test_run_tests_npm_test_parses_node_summary(tmp_path, monkeypatch):
    """真跑链路：npm-test 的输出含汇总行 → 取计数与失败名（此前只看退出码，
    计数恒 0/0）。桩 npm 以退出码 1 回一段 TAP。"""
    import test_runner as tr
    from conftest import make_exec_stub
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8")
    make_exec_stub(
        tmp_path, "npm",
        "printf '%s\\n' 'TAP version 13' 'ok 1 - subtraction' "
        "'not ok 2 - addition' '# tests 3' '# suites 0' '# pass 2' '# fail 1' "
        "'# cancelled 0' '# skipped 0' '# todo 0'\nexit 1\n",
        "@echo off\r\n echo TAP version 13\r\n echo ok 1 - subtraction\r\n"
        " echo not ok 2 - addition\r\n echo # tests 3\r\n echo # suites 0\r\n"
        " echo # pass 2\r\n echo # fail 1\r\n echo # cancelled 0\r\n"
        " echo # skipped 0\r\n echo # todo 0\r\n exit /b 1\r\n")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    r = tr.run_tests(str(tmp_path))
    assert r["runner"] == "npm-test" and r["status"] == "fail"
    assert (r["passed"], r["total"], r["failed"]) == (2, 3, 1)
    assert r["parse"] == "node-test"
    assert "addition" in [f["test"] for f in r["failures"]]


def test_run_tests_custom_cmd_exit_only_is_flagged(tmp_path):
    """显式命令没有汇总行 → 仍按退出码判，但如实标注 exit-only（不伪造计数；
    事件里看得见「没解析出用例级结果」）。"""
    import test_runner as tr
    p = _cfg(tmp_path, cmd="exit 0")
    r = tr.run_tests(p)
    assert r["runner"] == "custom" and r["status"] == "pass"
    assert r["parse"] == "exit-only" and r["passed"] == 0 and r["total"] == 0
