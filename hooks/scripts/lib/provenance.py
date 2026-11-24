#!/usr/bin/env python3
"""provenance — 装机来源追踪（批233，评审 P1-8）。

实时钩子每次从磁盘重新执行：装进运行副本的就是全机会话正在跑的。装机拷的
是工作树文件——工作树含未提交改动时，未经门禁测试的代码即刻上线（标本：
v1.93 边界守卫补丁在途两天半、已装进运行副本、零测试）。

本模块回答一个问题：这份装机面来自哪个提交、上面有没有未提交改动。装机面 =
会被拷进运行副本的路径（install.py 的 copy_files / copy_docs 与
self_heal.do_upgrade 的并集）。

判定只读 git。非 git 树、git 不可用、探测超时一律按「来源未知、不脏」返回
——来源追踪是增强，不许它把装机和自愈搞停。
"""
import os
import subprocess

INSTALLED_SURFACE = (
    "hooks",
    "scripts/heldout_gate.py",
    "scripts/check_docs.py",
    "templates",
    "commands",
    "docs/小白指南.md",
    "docs/WORKFLOW.md",
    ".zcode-plugin",
)
UNKNOWN = "unknown"


def _git(root, *args, timeout):
    try:
        r = subprocess.run(
            ["git", "-C", root, "-c", "core.quotepath=false", *args],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return r.stdout if r.returncode == 0 else None


def _unquote(path):
    path = path.strip()
    if len(path) >= 2 and path[0] == path[-1] and path[0] == '"':
        return path[1:-1]
    return path


def source_provenance(root, timeout=10.0):
    """{"commit": 短提交号或 unknown, "dirty": 装机面内的未提交路径（已排序）}。

    已暂存与未暂存都算脏——门禁在提交之前跑测试，暂存区里有改动同样是
    「未提交」。装机面之外的改动（README、评审文档）不进运行副本，不计。"""
    root = os.path.abspath(root)
    if _git(root, "rev-parse", "--show-toplevel", timeout=timeout) is None:
        return {"commit": UNKNOWN, "dirty": []}
    commit = (_git(root, "rev-parse", "--short", "HEAD", timeout=timeout)
              or "").strip() or UNKNOWN
    out = _git(root, "status", "--porcelain", "--untracked-files=all", "--",
               *INSTALLED_SURFACE, timeout=timeout)
    dirty = set()
    for ln in (out or "").splitlines():
        if len(ln) < 4:
            continue
        path = ln[3:]
        if " -> " in path:  # 改名行：a -> b，以改名后的路径为准
            path = path.split(" -> ", 1)[1]
        path = _unquote(path)
        if path:
            dirty.add(path)
    return {"commit": commit, "dirty": sorted(dirty)}
