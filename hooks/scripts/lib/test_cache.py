#!/usr/bin/env python3
"""门禁测试结果缓存（v1.85，074）。

病例：重试场景同一棵树三跑全量（run4-R1 实证 118s×3）——重试多因门禁规则
（staging 丢失/验收格式），树本身没动，全量是纯重复。

立场（顾问已裁）：优化位，非安全边界。伪造缓存跳测者本有更廉价的
/regress-bypass；命中必须大声可审计（stderr ♻️ + commit_passed 事件带
cached/cache_key），TTL 收窄 4h 兜环境漂移窗。

键设计：测试目录所在 git 仓的**内容规范形**——tracked ∪ 未跟踪全路径排序，逐文
件哈希工作树内容。与暂存态/git diff 输出格式/HEAD 彻底解耦（074 两个狗粮标本
的教训：porcelain 状态列与 diff 补丁格式都随暂存态变，同内容会误判不同树）。
.regress/ 整体排除——治理运行时产物（含本缓存文件自身与 history.jsonl）不得
入键，否则写缓存即改键、永不命中（死循环）。只缓存通过结果（失败前必改树，
fail 条目无消费者）。任何异常 = 旁路，行为与无缓存完全一致（缓存是增强不是
依赖）。

批253 A4 演进：074 的「与暂存态解耦」在预检场景下反成漏洞——测试跑的是工作
树、提交的是暂存区，预检落缓存后暂存区再动，正式提交的对象已不是验证过的那
批文件。cache_key 在 tree_key 之外并入三项：暂存区指纹（ls-files -s）、
test_runner 配置段规范化 JSON、守卫版本号；TTL 默认 240→120 分钟。旧键条目
自然失配（键域变了），无迁移需要。
"""
import hashlib
import json
import os
import subprocess
import time

_CACHE_FILE = "test-cache.jsonl"
_DEFAULT_TTL_MIN = 120   # 批253 A4：4h→2h（预检→正式提交的窗是分钟级；漂移面收窄）
_MAX_ENTRIES = 50


def _cfg(project_dir):
    try:
        with open(os.path.join(project_dir, ".regress", "config.json"),
                  encoding="utf-8") as f:
            return json.load(f).get("test_cache") or {}
    except Exception:
        return {}


def _guard_version():
    """守卫版本号（批253 A4 键成分之三）：门禁升级后旧通过结果不再回放。

    读 plugin.json（源码布局：lib/ 上**四级**即插件根——lib→scripts→hooks→
    根；review54-2.8.50 #2：少一层拼出 hooks/.zcode-plugin/plugin.json，
    隔离 HOME 下返回 unknown、真实 HOME 下误读已装副本的 .source）；已装
    布局读 install.sh 落的 .source 戳（source_version=）。与
    pre_commit_guard._running_version 同构（不互相 import：lib 层被
    pre_commit 引用，反向会循环）。"""
    try:
        pj = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))),
            ".zcode-plugin", "plugin.json")
        with open(pj, encoding="utf-8") as f:
            return str(json.load(f).get("version") or "unknown")
    except Exception:
        pass
    try:
        meta = os.path.join(os.path.expanduser("~/.zcode"),
                            "regress-guard-hooks", ".source")
        with open(meta, encoding="utf-8") as f:
            for line in f:
                if line.startswith("source_version="):
                    return line.split("=", 1)[1].strip() or "unknown"
    except Exception:
        pass
    return "unknown"


def _staged_fingerprint(project_dir):
    """暂存区指纹（批253 A4 键成分之一）：git ls-files -s 的哈希。

    测试跑的是工作树、提交的是暂存区——预检落缓存后暂存区再动（add/stash），
    正式提交的对象已不是预检时验证过的那批文件。取不到（非 git 仓等）记
    "none"（同键参与混哈，不旁路）。
    批253.3（sess_8a6ba080 反馈）：排除 .regress/ 治理运行时产物——预检后
    把门禁计数回填进清单并暂存是标准动作，指纹若把它计入，正式提交必未命中、
    预检省下的一跑又赔回去；与 tree_key 的 .regress/ 排除语义对齐。"""
    out = _run_git(project_dir, "ls-files", "-s")
    if out is None:
        body = "none"
    else:
        keep = []
        for ln in out.splitlines():
            path = ln.split("\t", 1)[-1]
            if path == ".regress" or path.startswith(".regress/"):
                continue
            keep.append(ln)
        body = "\n".join(keep)
    return hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()[:16]


def _runner_cfg_fingerprint(project_dir):
    """test_runner 配置段的规范化 JSON 哈希（批253 A4 键成分之二）：
    runner 命令/cwd/incremental 等变了，通过结果不可复用。"""
    try:
        with open(os.path.join(project_dir, ".regress", "config.json"),
                  encoding="utf-8") as f:
            seg = (json.load(f).get("test_runner") or {})
    except Exception:
        seg = {}
    canon = json.dumps(seg, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def cache_key(project_dir):
    """批253 A4：缓存键 = 工作树内容键 ∪ 暂存区指纹 ∪ runner 配置 ∪ 守卫版本。

    tree_key（工作树内容规范形）保持单一来源；三项新成分混哈进最终键。
    任何成分取不到都不旁路（占位串参与混哈），树键失败仍旁路（None）。"""
    tk = tree_key(_detect_test_dir(project_dir))
    if not tk:
        return None
    h = hashlib.sha256()
    h.update(f"tree:{tk}".encode())
    h.update(f"|staged:{_staged_fingerprint(project_dir)}".encode())
    h.update(f"|runner:{_runner_cfg_fingerprint(project_dir)}".encode())
    h.update(f"|v:{_guard_version()}".encode())
    return h.hexdigest()[:16]


def enabled(project_dir):
    """默认开；RG_TEST_CACHE=off 或 config test_cache.enabled=false 关。"""
    if os.environ.get("RG_TEST_CACHE", "").lower() in ("off", "0", "false"):
        return False
    return bool(_cfg(project_dir).get("enabled", True))


def _run_git(repo, *args):
    r = subprocess.run(["git", "-C", repo] + list(args),
                       capture_output=True, text=True, timeout=10)
    return r.stdout if r.returncode == 0 else None


def tree_key(test_dir):
    """测试目录所在 git 仓的内容规范形哈希；非 git 仓/任何失败 → None（旁路）。

    键只认"哪些文件、什么内容"：tracked（ls-files）∪ 未跟踪（porcelain ??）
    全路径排序后逐文件哈希工作树内容，缺失记 absent。与暂存态、git diff 输出
    格式、HEAD 完全解耦——074 两个狗粮标本的根治：①porcelain 状态列区分暂存/
    未暂存，②未跟踪以路径+哈希入键而暂存后以 unified diff 入键（格式不对称），
    两种形态下"同内容不同暂存态"都会误判为不同树、门禁白跑全量。.regress/
    整体排除（治理运行时产物：缓存自身/history/清单 done 戳——它们变了不算树变）。
    """
    try:
        repo = _run_git(test_dir, "rev-parse", "--show-toplevel")
        if not repo or not repo.strip():
            return None
        repo = repo.strip()
        paths = set()
        tracked = _run_git(repo, "ls-files") or ""
        for p in tracked.splitlines():
            p = p.strip().strip('"')
            if p:
                paths.add(p)
        status = _run_git(repo, "status", "--porcelain", "-uall") or ""
        for line in status.splitlines():
            if not line.startswith("??"):
                continue  # tracked 变更的文件已在 ls-files 集合里（键看内容不看状态）
            p = line[3:].strip().strip('"')
            if p:
                paths.add(p)
        h = hashlib.sha256()
        for p in sorted(paths):
            if p == ".regress" or p.startswith(".regress/"):
                continue
            fp = os.path.join(repo, p)
            if os.path.isfile(fp):
                with open(fp, "rb") as f:
                    h.update(f"{p}:{hashlib.sha256(f.read()).hexdigest()}\n".encode())
            else:
                h.update(f"{p}:absent\n".encode())  # tracked 已删（工作树缺失）
        return h.hexdigest()[:16]
    except Exception:
        return None


def _detect_test_dir(project_dir):
    """测试实际运行目录（run_tests 的探测结果，键必须跟着测试走）。"""
    try:
        from test_runner import _detect
        _runner, _cmd, rcwd = _detect(project_dir)
        return rcwd
    except Exception:
        return project_dir


def lookup(project_dir, regress_dir):
    """命中返回 {key, ts, age_min, result}；未命中/关闭/异常 → None。

    批156：scope=incremental 的条目不回放——增量子集计数永不冒充全量
    （record 侧落账留观察数据，lookup 侧过滤污染）。
    """
    if not enabled(project_dir):
        return None
    key = cache_key(project_dir)
    if not key:
        return None
    ttl = _cfg(project_dir).get("ttl_minutes") or _DEFAULT_TTL_MIN
    path = os.path.join(regress_dir, _CACHE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
    except (IOError, OSError):
        return None
    for line in reversed(lines):  # 最新优先
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("key") != key or e.get("status") != "pass":
            continue
        if e.get("scope") == "incremental":
            continue
        age_min = (time.time() - float(e.get("ts") or 0)) / 60
        if age_min > ttl:
            continue
        return {"key": key, "ts": e.get("ts"), "age_min": round(age_min),
                "result": e.get("result") or {}}
    return None


def record(project_dir, regress_dir, result, scope=None):
    """pass 才落账；append jsonl + 裁剪到上限（丢最老）。

    scope（批156）：incremental 结果带 scope 标记落账（观察数据）但不被
    lookup 回放；None/全量=现行为。
    """
    if result.get("status") != "pass":
        return False
    key = cache_key(project_dir)
    if not key:
        return False
    entry = {
        "key": key, "ts": time.time(), "status": "pass",
        "runner": result.get("runner"), "passed": result.get("passed"),
        "total": result.get("total"),
        "result": {k: v for k, v in result.items()
                   if k not in ("failures", "raw_snippet")},
    }
    if scope:
        entry["scope"] = scope
    path = os.path.join(regress_dir, _CACHE_FILE)
    try:
        os.makedirs(regress_dir, exist_ok=True)

        def _write():
            lines = []
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    lines = [ln for ln in f.read().splitlines() if ln.strip()]
            lines.append(json.dumps(entry, ensure_ascii=False))
            cap = _cfg(project_dir).get("max_entries") or _MAX_ENTRIES
            lines = lines[-int(cap):]
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            os.replace(tmp, path)

        # v1.108（批160 §17）：读改写临界区加锁——两门禁并发落账同树时
        # 互相覆盖丢一条（正确性洞，非优化位）；锁文件 .test-cache.jsonl.lock
        # 在 .regress/ 内（已排除出树键，不破坏命中）。filelock 缺席平台
        # 降级无锁原子写（v1.95.1 语义：锁是增强不是依赖）。
        try:
            from filelock import file_lock
        except ImportError:
            file_lock = None
        if file_lock is not None:
            with file_lock(path):
                _write()
        else:
            _write()
        return True
    except Exception:
        return False
