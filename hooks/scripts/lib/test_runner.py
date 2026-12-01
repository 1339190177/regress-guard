#!/usr/bin/env python3
"""检测项目类型并运行测试，返回结构化结果。

被 pre_commit_guard.sh 调用。不信任任何 AI 写的状态，hook 自己跑测试验证。

支持的测试运行器（自动探测）：
  - Node.js: jest（package.json 含 jest 依赖）
  - Python: pytest（存在 pytest.ini / conftest.py / setup.cfg [tool:pytest]）
  - Java: mvn test（存在 pom.xml）/ gradle test（存在 build.gradle）
  - Go: go test（存在 go.mod）

如果找不到测试运行器 → 返回 skip（不阻断，因为可能纯前端/文档项目）。
"""
import sys
import os
import json
import subprocess
import re
import shutil


def _detect_in(project_dir):
    """单目录探测（原 detect_runner 主体，P0-4 抽出复用）。"""
    # Node.js / Jest
    # Node.js / Jest
    pkg = os.path.join(project_dir, "package.json")
    if os.path.exists(pkg):
        try:
            with open(pkg, encoding="utf-8") as f:
                data = json.load(f)
            deps = {}
            deps.update(data.get("dependencies", {}))
            deps.update(data.get("devDependencies", {}))
            if "jest" in deps:
                return ("jest", ["npx", "jest", "--json",
                                 "--outputFile=" + _result_file(project_dir, ".jest-result.json"),
                                 "--coverage", "--coverageReporters=json-summary",
                                 "--coverageDirectory=.regress/.coverage",
                                 "--silent", "--passWithNoTests"])
            if "vitest" in deps:
                # v1.95.1（124）：落盘同 jest——stdout 贪心提取保留为 fallback
                # （旧版 vitest 的 outputFile 兼容性残余），主路走文件。
                # v1.96.0（125）：绝对路径（相对路径随 cwd=子目录漂移——嵌套
                # 布局潜在错位同修）。
                return ("vitest", ["npx", "vitest", "run", "--reporter=json",
                                   "--outputFile=" + _result_file(project_dir, ".vitest-result.json")])
        except (json.JSONDecodeError, OSError):
            pass  # package.json 损坏 → 跳过 Node.js 探测
        # 有 package.json 但没 jest/vitest → 看 test script
        try:
            with open(pkg, encoding="utf-8") as f:
                data = json.load(f)
            test_script = data.get("scripts", {}).get("test", "")
            if test_script and "no test" not in test_script.lower():
                return ("npm-test", ["npm", "test", "--", "--passWithNoTests"])
        except (json.JSONDecodeError, OSError):
            pass

    # Python / pytest
    for marker in ("pytest.ini", "conftest.py", "setup.cfg", "pyproject.toml"):
        if os.path.exists(os.path.join(project_dir, marker)):
            cmd = [sys.executable, "-m", "pytest", "-q", "--tb=line"]
            # v1.96.0（125）：机读面优先——junitxml 取代人读摘要正则（正则类
            # bug 的根治：顺序依赖/词序变体/词混淆一类全灭）。绝对路径防嵌套
            # 布局错位；.regress 不在（独立 CLI 场景）则走正则 fallback。
            if os.path.isdir(os.path.join(project_dir, ".regress")):
                cmd.append("--junitxml=" + _result_file(project_dir, ".pytest-result.xml"))
            return ("pytest", cmd)

    # Java / Maven
    if os.path.exists(os.path.join(project_dir, "pom.xml")):
        # 批193（公网 issue#2 P0-1）：Windows 上 mvn 是 mvn.CMD——列表形态的
        # subprocess 不走 PATHEXT，shutil.which 解析全路径；找不到则如实报
        mvn = shutil.which("mvn") or "mvn"
        return ("maven", [mvn, "test", "-q"])

    # Java / Gradle
    if os.path.exists(os.path.join(project_dir, "build.gradle")) or \
       os.path.exists(os.path.join(project_dir, "build.gradle.kts")):
        # 批191：Windows wrapper 是 gradlew.bat（cmd 经 PATHEXT 找 .bat，
        # 但列表直传 subprocess 不走 PATHEXT——须点名）
        gradlew = ("gradlew.bat" if sys.platform == "win32"
                   and os.path.exists(os.path.join(project_dir, "gradlew.bat"))
                   else "./gradlew")
        return ("gradle", [gradlew, "test", "--quiet"])

    # Go
    if os.path.exists(os.path.join(project_dir, "go.mod")):
        go = shutil.which("go") or "go"
        return ("go", [go, "test", "./..."])

    return (None, None)


def detect_runner(project_dir):
    """探测项目的测试运行器。返回 (runner_name, test_cmd) 或 (None, None)。

    向后兼容 2 元组（既有调用方/测试）；嵌套仓探测与 cwd 判定走 _detect。"""
    runner, cmd, _cwd = _detect(project_dir)
    return runner, cmd


# 宿主身份变量（评审批次一三连标本的源头收口）：门禁在钩子 env 里跑测试，
# CLAUDE/ZCODE 的会话号与项目目录泄漏进测试子进程——测试本就不该感知宿主身份
# （实测三族泄漏：会话名文件错配 / 项目目录抢跑 / 钩子链 env 污染）。
# 剥这四个，其余照常继承。
_HOST_IDENTITY_VARS = ("CLAUDE_SESSION_ID", "ZCODE_SESSION_ID",
                       "CLAUDE_PROJECT_DIR", "ZCODE_PROJECT_DIR")


def hermetic_env():
    env = dict(os.environ)
    for k in _HOST_IDENTITY_VARS:
        env.pop(k, None)
    return env


_SKIP_DIRS = {".git", ".regress", "node_modules", "venv", ".venv",
              "__pycache__", "docs", "dist", "build"}


def _result_file(project_dir, name):
    """结果文件绝对路径（125）：落在 project 的 .regress——相对路径随
    cwd=子目录漂移（嵌套布局潜在错位），绝对路径锚死写入位=消费位。"""
    return os.path.join(project_dir, ".regress", name)


def _parse_junitxml(path):
    """解析 pytest junitxml（125 机读面）。返回 None（缺档/坏档）或计数 dict。

    实证（/tmp/jx-probe）：testsuite 聚合 skipped 把 skip 与 xfail 混算
    （1 skip + 1 xfail → skipped=2）——必须逐 case 按 <skipped type> 拆：
    pytest.skip 计入分母（跳过不是通过），pytest.xfail/xpass 不计（代码里
    已承认的已知问题，WORKFLOW 跳过语义节的既定边界）。未知 type 保守计入
    skipped（分母宁大勿小）。root 是 testsuites 包装层，须 iter('testsuite')。
    """
    try:
        import xml.etree.ElementTree as ET
        root = ET.parse(path).getroot()
    except (OSError, SyntaxError, ValueError):
        return None  # 缺档/坏档（ParseError 是 SyntaxError 子类）→ 正则 fallback
    passed = failed = errors = skipped = 0
    for ts in root.iter("testsuite"):
        for tc in ts.iter("testcase"):
            # 130（批评家 run3 历史发现）：全子元素扫描——只看首子元素在
            # 前置附属元素/多子元素形态下误分类。只认 failure/error/skipped
            # 三标签；rerun 场景（同 case 多 failure）按次计不按例计（保守）。
            fails = [k for k in tc if k.tag == "failure"]
            errs = [k for k in tc if k.tag == "error"]
            skips = [k for k in tc if k.tag == "skipped"]
            if fails:
                failed += len(fails)
            elif errs:
                errors += len(errs)
            elif skips:
                for k in skips:
                    if k.get("type") not in ("pytest.xfail", "pytest.xpass"):
                        skipped += 1  # xfail/xpass 不计入任何侧（既定语义）
            else:
                passed += 1
    return {"passed": passed, "failed": failed, "errors": errors,
            "skipped": skipped}


# 批231（评审 P0-3）：JS 系 colocated 测试文件命名——真实项目 T 的测试全是
# *.test.mjs / *.test.ts 散在子包深处（deploy/scripts/、packages/config/）
_JS_TEST_RE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$", re.I)
_WALK_SKIP = _SKIP_DIRS | {".next", ".nuxt", ".turbo", ".cache", ".output", "out",
                           "coverage", ".pnpm-store", ".yarn", "bower_components"}
_LOOKS_MAX_DEPTH = 6        # 下钻深度上限（相对传入目录）
_LOOKS_MAX_ENTRIES = 6000   # 遍历条目上限——_detect 每次提交都被调用，缓存键也调


def _looks_like_tests(d, runner=None):
    """子目录像不像测试现场（P0-4 顾问补强：marker 必须与测试文件同时在场，
    防误扫依赖/样例目录选错 cwd）。返回强度：-1=不算；0/1/2 见下。

    批231 分三档：
    - 2：有 tests/ 目录（旧规则的强信号）
    - 1：顶层有测试文件——Python 测试文件名，或 *.test.* / *.spec.*
          （新增：JS 系 colocated 命名）
    - 0：仅当 runner 是 npm-test（package.json 的 test 脚本）——顶层没有时做
          有界下钻。colocated JS 测试散在子目录是这类项目的常态（T 的根层
          594 次放行 runner 全 none 的根因）。跳过依赖与产物目录（node_modules
          里依赖自带的测试不是本项目的），深度与条目数双上限。
    下钻**只对 npm-test 开放**：首版对所有 runner 开放，真机验收抓出回归——
    本工作区里一个带 jest 依赖、测试文件嵌在 src/ 的小项目按目录序排在
    pytest 子仓之前，被抢先选中（门禁会去跑它的几个 jest 用例而不是全套
    pytest）。jest / vitest / pytest 等维持旧保守规则，行为不变。"""
    if os.path.isdir(os.path.join(d, "tests")):
        return 2

    def _is_test(name):
        return (name.startswith("test_") or name.endswith("_test.py")
                or name == "conftest.py" or bool(_JS_TEST_RE.search(name)))

    try:
        names = os.listdir(d)
    except (IOError, OSError):
        return -1
    if any(_is_test(f) for f in names):
        return 1
    if runner != "npm-test":
        return -1
    base = d.rstrip(os.sep).count(os.sep)
    seen = len(names)
    for cur, dirs, files in os.walk(d):
        dirs[:] = sorted(x for x in dirs if x not in _WALK_SKIP
                         and not x.startswith("."))
        if cur.count(os.sep) - base >= _LOOKS_MAX_DEPTH:
            dirs[:] = []
        if any(_is_test(f) for f in files):
            return 0
        seen += len(dirs) + len(files)
        if seen > _LOOKS_MAX_ENTRIES:
            return -1
    return -1


def _runner_cfg(project_dir):
    """项目 config 的 test_runner 节（dict；无 config / 坏 config / 节非对象 → {}）。"""
    try:
        with open(os.path.join(project_dir, ".regress", "config.json"),
                  encoding="utf-8") as f:
            cfg = json.load(f).get("test_runner")
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def _shell_prefix():
    """显式命令经 shell 执行的前缀：POSIX 用 bash（无 bash 退 sh）；Windows
    优先 Git for Windows 的 bash（与脆弱点 verify 命令同款策略，批191），
    无 bash 退 cmd /c。"""
    if sys.platform == "win32":
        b = shutil.which("bash")
        return [b, "-c"] if b else ["cmd", "/c"]
    return [shutil.which("bash") or "sh", "-c"]


def _detect(project_dir):
    """探测（runner, cmd, cwd）：显式声明 → project_dir → 扫一层子目录。

    批231 起最优先看 config test_runner.cmd（可选 cwd，相对 project_dir）：
    自动探测永远有认不出的形态，显式声明是确定性出口；runner 记作 custom。
    子目录扫描（嵌套仓布局：.regress 在工作区根、代码+pytest.ini 在子仓——
    评审批次一 P0-4，治"17 份清单 0 份 hook 标 done"的根因）：候选子项目按
    测试现场强度择优（_looks_like_tests），并列才按目录序——旧规则认得出的
    现场（强度 ≥1）恒胜过靠下钻才发现的（0），所以旧规则本有归属的工作区
    行为不变。自动探测仍是兜底不是全覆盖，多子包的全覆盖靠显式 cmd。"""
    cfg = _runner_cfg(project_dir)
    declared = cfg.get("cmd")
    if isinstance(declared, str) and declared.strip():
        cwd = project_dir
        sub = cfg.get("cwd")
        if isinstance(sub, str) and sub.strip():
            cwd = os.path.normpath(os.path.join(project_dir, sub.strip()))
        return "custom", _shell_prefix() + [declared], cwd
    runner, cmd = _detect_in(project_dir)
    if runner:
        return runner, cmd, project_dir
    try:
        subs = sorted(os.listdir(project_dir))
    except (IOError, OSError):
        subs = []
    best = None  # (strength, runner, cmd, sub)
    for name in subs:
        sub = os.path.join(project_dir, name)
        if not os.path.isdir(sub) or name in _SKIP_DIRS or name.startswith("."):
            continue
        runner, cmd = _detect_in(sub)
        if not runner:
            continue
        strength = _looks_like_tests(sub, runner)
        if strength < 0:
            continue
        if best is None or strength > best[0]:
            best = (strength, runner, cmd, sub)
    if best is not None:
        return best[1], best[2], best[3]
    return None, None, project_dir


# 分档缺省（批215，公网 issue#4 次生1）：maven/gradle 全量测试常态 5-15 分钟
# （Spring Boot 自述），120s 连热身都不够=必然超时记 fail；其余 runner 维持
# 120s。config 覆写钮优先级不变。批231：custom（显式声明的命令）同 JVM 档——
# 它常是「装依赖+构建+测试」的串联，属项目自定的重型入口；npm-test（package.json
# 的 test 脚本）300s——真实项目 T 实测 48s（21 段、1246 例），机器有负载时
# 120s 余量太紧。
_TIMEOUT_DEFAULTS = {"maven": 900, "gradle": 900, "custom": 900, "npm-test": 300}


def _timeout_for(project_dir, runner=None):
    """超时配置钮（v1.69，058-F4）：项目 .regress/config.json 的
    test_runner.timeout 可调（秒）；缺省按 runner 分档（批215：maven/gradle
    900，其余 120）。套件规模增长越过硬编码窗口时门禁会误杀（本批活体：
    458 例 155s vs 120s 窗口 0 通过超时）。"""
    default = _TIMEOUT_DEFAULTS.get(runner or "", 120)
    try:
        with open(os.path.join(project_dir, ".regress", "config.json"),
                  encoding="utf-8") as f:
            v = (json.load(f).get("test_runner") or {}).get("timeout")
        return int(v) if v else default
    except Exception:
        return default


def _coarse_result(runner, exit_code, output):
    """粗粒度 runner（mvn/gradle/go）结果构造（批215 抽出）。

    批215（issue#4 次生2）诚实化：此分支永远解析不出用例级结果，exit≠0 时
    明示「未解析到用例级结果」——mise/工具链报错不再伪装成「0 失败/0 通过」
    （用户误判测试跑了全挂的标本）。"""
    if exit_code == 0:
        failures = []
    else:
        failures = [{
            "test": "(unknown)",
            "message": (f"runner 退出码 {exit_code}，未解析到用例级结果"
                        "——若输出无测试痕迹请查工具链/环境（JDK/版本管理器/"
                        "PATH），非测试失败：" + output[-300:]),
        }]
    return {
        "runner": runner,
        "status": "pass" if exit_code == 0 else "fail",
        "total": 0, "passed": 0, "failed": 0,
        "duration_ms": 0,
        "failures": failures,
        "raw_snippet": output[-200:] if exit_code != 0 else ""
    }


def _parallel_for(project_dir):
    """并行测试档（批157，opt-in 默认关）：config test_runner.parallel ——
    true = -n auto；正整数 = 指定 worker 数（容器 cgroup 下 cpu_count 虚高时
    的显式覆写位，顾问护栏）。pytest-xdist 未装 → 串行回退（并行是优化位
    非安全位，缺依赖不拦提交，门禁侧提示安装）。

    顾问护栏：--dist loadfile——测试文件不拆 worker（序敏感面最小化 +
    worker 内缓存局部性）。返回 (flags, state)：state ∈ "auto"/
    "workers:N"/"unavailable"/None；flags 仅 pytest 分支适用。"""
    try:
        with open(os.path.join(project_dir, ".regress", "config.json"),
                  encoding="utf-8") as f:
            v = (json.load(f).get("test_runner") or {}).get("parallel")
    except Exception:
        return [], None
    n = None
    if v is True:
        n = "auto"
    elif isinstance(v, int) and v >= 1:
        n = str(v)
    if n is None:
        return [], None  # 未配置/非法值=现行为
    import importlib.util
    if importlib.util.find_spec("xdist") is None:
        return [], "unavailable"
    return (["-n", n, "--dist", "loadfile"],
            "auto" if n == "auto" else f"workers:{n}")


def run_tests(project_dir, timeout=None, extra_args=None):
    """运行测试，返回结果 dict。

    extra_args（批156 增量档）：pytest 分支追加位置参数（测试文件子集）——
    None=全量（现行为）。增量模式的映射决策在门禁侧（_map_incremental），
    此处只透传。
    parallel（批157）：config test_runner.parallel 时 pytest 追加
    -n/--dist（_parallel_for），结果带 parallel 状态字段。

    Returns:
        {
            "runner": "jest" | "pytest" | ... | "none",
            "status": "pass" | "fail" | "skip",
            "total": int, "passed": int, "failed": int,
            "duration_ms": int,
            "failures": [{"test": str, "message": str}],
            "raw_snippet": str  # 失败时的输出片段
        }
    """
    runner, cmd, rcwd = _detect(project_dir)
    if timeout is None:
        timeout = _timeout_for(project_dir, runner)

    if runner is None:
        return {
            "runner": "none",
            "status": "skip",
            "total": 0, "passed": 0, "failed": 0,
            "duration_ms": 0,
            "failures": [],
            "raw_snippet": "No test runner detected (no jest/pytest/maven/go.mod found)"
        }
    if extra_args and runner == "pytest":
        cmd = cmd + list(extra_args)
    # 批157 并行档：pytest 分支专用（jest/vitest 并行观察需求再议，与增量档同律）
    _par_flags, _par_state = _parallel_for(project_dir)
    if runner == "pytest" and _par_flags:
        cmd = cmd + _par_flags

    try:
        # 125：运行前清残档——上次运行留下的结果文件被当本次结果是静默错读
        # （心虚探测位：最阴的失效形态），主动删先。
        for _res in (".pytest-result.xml", ".jest-result.json",
                     ".vitest-result.json"):
            try:
                os.remove(_result_file(project_dir, _res))
            except OSError:
                pass
        proc = subprocess.run(
            cmd,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",  # 批215：GBK locale 下 mvn 输出不再炸解码
            cwd=rcwd, timeout=timeout,
            env=hermetic_env(),
        )
        output = proc.stdout + proc.stderr
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        # 批253 A3：timed_out 显式标记——0/0/0 的失败分支要区分「超时」与
        # 「真用例失败」，话术和原因码都不同（runner_no_result）。
        return {
            "runner": runner, "status": "fail",
            "total": 0, "passed": 0, "failed": 0,
            "duration_ms": timeout * 1000,
            "failures": [{"test": "(timeout)", "message": f"Tests timed out after {timeout}s"}],
            "raw_snippet": "",
            "timed_out": True, "exit_code": None, "raw_tail": "",
        }
    except FileNotFoundError:
        return {
            "runner": runner, "status": "skip",
            "total": 0, "passed": 0, "failed": 0,
            "duration_ms": 0,
            "failures": [],
            "raw_snippet": f"{cmd[0]} not found in PATH"
        }

    # 解析结果
    if runner == "jest":
        result = _parse_jest(output, exit_code, project_dir)
    elif runner == "pytest":
        result = _parse_pytest(output, exit_code, project_dir)
    elif runner in ("npm-test", "custom"):
        # 批231（评审 P0-3）：先认 node:test 的汇总行取计数——此前 npm-test 只看
        # 退出码，T 的子包层 195 次真跑计数全是 0/0（行尾 N/N 对账随之失效）。
        # 取不到汇总行退粗粒度并如实标注 exit-only：0/0 放行仍是放行，但事件里
        # 带着「没解析出用例级结果」，看得见。
        result = _parse_node_test(output, exit_code)
        if result is not None:
            result["runner"] = runner
            result["parse"] = "node-test"
        else:
            result = _coarse_result(runner, exit_code, output)
            result["parse"] = "exit-only"
    else:
        # mvn/gradle/go：靠 exit code 判断，不精细解析（批215 抽出可测）
        result = _coarse_result(runner, exit_code, output)
    if _par_state:
        # 批157：并行状态透传（"auto"/"workers:N"/"unavailable"）——
        # unavailable 也带（诚实面：请求了但没跑成并行，事件可查）
        result["parallel"] = _par_state
    # 批253 A3：exit_code/raw_tail 透传——门禁 runner_no_result 原因码要
    # 报「退出码 X／是否超时」并附 runner 输出末 20 行；真用例失败不受影响。
    result["exit_code"] = exit_code
    result["timed_out"] = False
    result["raw_tail"] = (output or "")[-2000:]
    return result


def _read_jest_coverage(project_dir):
    """读取 jest coverage json-summary 的全量行覆盖率（无配置时返回 None）。"""
    summary = os.path.join(project_dir, ".regress", ".coverage", "coverage-summary.json")
    try:
        with open(summary, encoding="utf-8") as f:
            data = json.load(f)
        total = data.get("total", {}).get("lines", {}).get("pct")
        return round(total) if isinstance(total, (int, float)) else None
    except (IOError, json.JSONDecodeError, KeyError):
        return None


# node:test（node --test）汇总行。两种 reporter：非终端下缺省 TAP（"# tests N"），
# 终端下缺省 spec（"ℹ tests N"）。pnpm test 串联多段 node --test 时输出里有
# 多段汇总——逐段求和（只取最后一段=计数偏小，行尾 N/N 对账跟着错）。
# 汇总行可带前缀：pnpm --filter / -r 递归跑各包时每行前有「包名 脚本名: 」
# （"apps/tenant-web test: # pass 67"）——真实项目 T 的 npm test 实测形态，
# 桩数据里不会出现；前缀=不含 # 的任意文本。
_NODE_TAP_SUMMARY = re.compile(
    r"^[^#\n]*#\s+(tests|pass|fail|cancelled|skipped|todo)\s+(\d+)\s*$", re.M)
_NODE_SPEC_SUMMARY = re.compile(
    r"^ℹ\s+(tests|pass|fail|cancelled|skipped|todo)\s+(\d+)", re.M)
_NODE_TAP_FAIL = re.compile(
    r"^[^#\n]*?not ok \d+ - (.+?)(?:\s*#\s*(SKIP|TODO))?\s*$", re.M)
_NODE_SPEC_FAIL = re.compile(r"^\s*✖\s+(.+?)(?:\s+\(\d+(?:\.\d+)?ms\))?\s*$", re.M)


def _parse_node_test(output, exit_code):
    """node:test 汇总行解析（批231）。返回结果 dict；输出里没有汇总行 → None。

    口径：total=tests；failed=fail+cancelled；skipped=skipped+todo——node 的
    todo 是「跑了但不算验证」，与 pytest xfail 语义不同，保守计入跳过，让
    「跳过不是通过」的门禁看得见它。退出码非零一律判失败（测试之后的步骤
    挂了，如 lint）。带 # SKIP / # TODO 指令的 not ok 行不是失败。"""
    if not output:
        return None
    tot = {}
    for pat in (_NODE_TAP_SUMMARY, _NODE_SPEC_SUMMARY):
        for m in pat.finditer(output):
            k, v = m.group(1), int(m.group(2))
            tot[k] = tot.get(k, 0) + v
    if "tests" not in tot:
        return None
    todo = tot.get("todo", 0)
    failed = tot.get("fail", 0) + tot.get("cancelled", 0)
    passed = tot.get("pass", 0)
    names = [m.group(1).strip() for m in _NODE_TAP_FAIL.finditer(output)
             if not m.group(2)]
    names += [m.group(1).strip() for m in _NODE_SPEC_FAIL.finditer(output)]
    ok = exit_code == 0 and failed == 0
    if names:
        failures = [{"test": n[:200], "message": ""} for n in names[:20]]
    elif not ok:
        failures = [{
            "test": "(unknown)",
            "message": "node:test 汇总行报失败但未取到失败用例名：" + output[-300:]}]
    else:
        failures = []
    return {
        "runner": "node-test",
        "status": "pass" if ok else "fail",
        "total": tot["tests"], "passed": passed, "failed": failed,
        "skipped": tot.get("skipped", 0) + todo, "todo": todo,
        "duration_ms": 0,
        "failures": failures,
        "raw_snippet": "" if ok else output[-300:],
    }


def _parse_jest(output, exit_code, project_dir=None):
    """解析 jest/vitest --json 输出。优先读 --outputFile 文件。"""
    data = None
    # 优先读 outputFile（避免 stdout 混入诊断信息）
    # jest/vitest 以 cwd=project_dir 运行，文件写在 project_dir/.regress/ 下
    base = project_dir or os.getcwd()
    for _res_name in (".jest-result.json", ".vitest-result.json"):  # 124：vitest 同路
        jest_file = os.path.join(base, ".regress", _res_name)
        if os.path.exists(jest_file):
            try:
                with open(jest_file, encoding="utf-8") as f:
                    data = json.load(f)
            except (json.JSONDecodeError, IOError):
                data = None
            finally:
                try:
                    os.remove(jest_file)
                except OSError:
                    pass
            if data:
                break

    # fallback：从 stdout 提取
    if not data:
        matches = list(re.finditer(r'\{.*\}', output, re.DOTALL))
        for m in reversed(matches):
            try:
                data = json.loads(m.group())
                break
            except json.JSONDecodeError:
                continue

    if data and "testResults" in data:
        suites = data.get("testResults", [])
        total = sum(len(s.get("assertionResults", [])) for s in suites)
        passed = sum(
            1 for s in suites for a in s.get("assertionResults", [])
            if a.get("status") == "passed"
        )
        failed = sum(
            1 for s in suites for a in s.get("assertionResults", [])
            if a.get("status") == "failed"
        )
        # v1.95.0（123）：skipped 可见性——jest 分母本就含这些断言（total=全部），
        # 但 skipped 数从未透传（外部评审实证的盲区另一半）。todo/pending/
        # disabled 在 jest/vitest 语义里都是"没真正跑"。
        skipped = sum(
            1 for s in suites for a in s.get("assertionResults", [])
            if a.get("status") in ("skipped", "pending", "todo", "disabled")
        )
        failures = [
            {
                "test": a.get("fullName", ""),
                "message": (a.get("failureMessages", [""]) or [""])[0][:200]
            }
            for s in suites for a in s.get("assertionResults", [])
            if a.get("status") == "failed"
        ]
        return {
            "runner": "jest",
            "status": "pass" if failed == 0 and exit_code == 0 else "fail",
            "total": total, "passed": passed, "failed": failed,
            "skipped": skipped,
            "duration_ms": 0,
            "failures": failures[:20],
            "raw_snippet": "",
            "coverage_pct": _read_jest_coverage(base),
        }

    # 完全无法解析 → 靠 exit code（覆盖率独立于测试数解析，仍尝试读取）
    return {
        "runner": "jest",
        "status": "pass" if exit_code == 0 else "fail",
        "total": 0, "passed": 0, "failed": 0,
        "duration_ms": 0,
        "coverage_pct": _read_jest_coverage(base),
        "failures": [] if exit_code == 0 else [{"test": "(parse error)", "message": output[-200:]}],
        "raw_snippet": output[-200:]
    }


def _parse_pytest(output, exit_code, project_dir=None):
    """解析 pytest 结果：junitxml 机读面优先（125），人读摘要正则 fallback。

    v1.95.0（123）：skipped 进分母（与 jest 的 total=全部断言语义对齐）——
    此前 total=passed，"1 passed, 1 skipped"被报成 1/1 全过（外部评审实证：
    行尾 N/N 对账同瞎，宣称=实测=1/1 的一致假象）。xfailed/deselected 语义
    不同（已知问题/显式筛除）故意不进分母，见 WORKFLOW 跳过语义节。
    v1.96.0（125）：机读面根治正则类 bug（顺序依赖/词序变体/词混淆全灭）；
    聚合 skipped 混淆 skip+xfail 的坑见 _parse_junitxml 实证注。
    """
    counts = _parse_junitxml(_result_file(project_dir or os.getcwd(),
                                          ".pytest-result.xml")) \
        if project_dir else None
    if counts:
        try:  # 读后即清（同 jest 惯例）：残档留在 .regress 有被误提交的面
            os.remove(_result_file(project_dir, ".pytest-result.xml"))
        except OSError:
            pass
    if counts:
        passed = counts["passed"]
        failed = counts["failed"]
        errors = counts["errors"]
        skipped = counts["skipped"]
    else:
        # fallback：人读摘要正则（旧环境无 junitxml/写失败）
        # v1.95.0（123）：各 token 独立搜索——原链式正则的 failed 组只往 passed
        # 之后找，而 pytest 惯例"1 failed, 1 passed"（failed 在前），fail 分支的
        # failed 计数一直漏抓（skipped 进分母后此错显形，顺手根治）。
        # xpassed/xfailed 不被误抓（"1 xpassed"的数字不紧邻 passed）。
        def _cnt(tok):
            m = re.search(rf'(\d+) {tok}', output)
            return int(m.group(1)) if m else 0
        passed = _cnt("passed")
        failed = _cnt("failed")
        errors = _cnt("error")
        skipped = _cnt("skipped")
        # 130（批评家 run3）：collection error 场景 pytest 死在写 junitxml 前、
        # -q 摘要又无计数（conftest 坏=活体）——fail 态零计数时至少记 1：
        # 计数未知 ≠ 计数为零（零会让"fail 但 0/0"的矛盾形态外泄）
        if exit_code != 0 and not (failed or errors):
            errors = 1

    if exit_code == 0 and failed == 0 and errors == 0:
        return {
            "runner": "pytest", "status": "pass",
            "total": passed + skipped, "passed": passed, "failed": 0,
            "skipped": skipped, "parse": "junitxml" if counts else "regex",
            "duration_ms": 0, "failures": [], "raw_snippet": ""
        }

    # 失败时提取失败用例
    failures = []
    for line in output.split("\n"):
        if "FAILED" in line:
            failures.append({"test": line.strip()[:200], "message": ""})

    return {
        "runner": "pytest", "status": "fail",
        "total": passed + failed + errors + skipped,
        "passed": passed, "failed": failed + errors,
        "skipped": skipped, "parse": "junitxml" if counts else "regex",
        "duration_ms": 0,
        "failures": failures[:20] if failures else [{"test": "(unknown)", "message": output[-200:]}],
        "raw_snippet": output[-300:]
    }


_SHARED_FIXTURES = ("conftest.py", "pytest.ini", "pyproject.toml",
                    "setup.cfg", "package.json", "tests/conftest.py")


def map_incremental(project_dir, staged, config=None):
    """批156 增量映射（all-or-nothing，顾问裁维持保守策略）。

    staged 每个文件映射测试：tests/test_<stem>.py 同名约定，config
    test_runner.test_map 别名表覆盖（{"源文件": "测试文件" 或 ["多个"]}）；
    测试文件自身 staged 直接入子集。返回 (subset 或 None, reason)——
    None=全量信号：任一无映射/命中共享夹具。不混合子集与全量：混合的
    漏测组合面不可推理（漏测是正确性问题，触发率是收益问题，不为
    收益放松门禁）。project_dir=测试目录根（与 run_tests 同参）。
    """
    staged = [s.replace(os.sep, "/").lstrip("/") for s in (staged or [])]
    if not staged:
        return None, "empty-staged"
    for f in staged:
        base = f.rsplit("/", 1)[-1]
        if base in _SHARED_FIXTURES:
            return None, f"shared-fixture:{base}"
    tm = ((config or {}).get("test_runner") or {}).get("test_map") or {}
    subset = []
    for f in staged:
        base = f.rsplit("/", 1)[-1]
        if base.startswith("test_") and base.endswith(".py"):
            subset.append(f)          # 测试文件自身 staged 直接入集
            continue
        mapped = tm.get(f)
        if mapped is None:
            stem = base[:-3] if base.endswith(".py") else base
            mapped = f"tests/test_{stem}.py"
        if isinstance(mapped, str):
            mapped = [mapped]
        hit = [m for m in mapped
               if os.path.isfile(os.path.join(project_dir, m))]
        if not hit:
            return None, f"unmapped:{f}"
        subset.extend(hit)
    # 去重保序
    seen, out = set(), []
    for m in subset:
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out, f"mapped-{len(staged)}"


if __name__ == "__main__":
    # CLI 用法：python3 test_runner.py [project_dir]
    project_dir = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    result = run_tests(project_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["status"] in ("pass", "skip") else 1)
