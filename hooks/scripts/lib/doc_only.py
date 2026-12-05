#!/usr/bin/env python3
"""纯文档提交识别（批254，v2.8.51）：暂存文件全部命中白名单 → 门禁跳过全套测试。

口径（人类 2026-12-04 批准「门禁对纯文档提交跳过全套、只做静态检查」）：
- 「全部命中」才成立：任一文件不在范围、任一删除/重命名/类型变更/符号链接/
  子模块/冲突态、仓库处于 merge/rebase/cherry-pick/revert 进行态、暂存为空、
  git 报错——一律照跑全套（不确定就全跑，顾问预审同向）。
- 范围默认窄（仓库级文档面），.regress/config.json 的 test_runner.doc_only_paths
  可覆盖（置空列表＝关闭）；test_runner.doc_only_mode：skip（默认）｜observe
  （只留痕照跑）｜其它值＝关闭。
- 本模块只做判定，不跑任何测试、不写任何文件；调用方留痕。
"""
import json
import os
import re
import subprocess

DEFAULT_DOC_ONLY_PATHS = (
    "docs/治理/**",
    "docs/fitness/**",
    "docs/计划/**",
    ".regress/manifests/**",
    "device-access-platform/docs/fitness/**",
    "device-access-platform/.regress/manifests/**",
    "AGENTS.md",
)
REGULAR_MODES = ("100644", "100755")
ADD_OR_MODIFY = ("A", "M")
IN_PROGRESS_MARKERS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                       "rebase-merge", "rebase-apply")


def _git(project_dir, *args):
    return subprocess.run(["git", "-C", str(project_dir), *args],
                          capture_output=True, text=True, timeout=20)


def _norm(p):
    return str(p).replace(os.sep, "/").rstrip("/")


def _regex(pat):
    """白名单通配转正则：`*` 只匹配单层（不跨 /），`**` 跨层，其余按字面。"""
    out, i = [], 0
    while i < len(pat):
        if pat[i] == "*":
            if pat[i:i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        else:
            out.append(re.escape(pat[i]))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def match_path(path, patterns):
    """白名单匹配：`a/**`＝目录前缀（含目录本身）；带 `/` 或 `*` 的整路径通配；
    裸文件名只匹配仓根。"""
    for raw in patterns:
        pat = _norm(raw)
        if not pat:
            continue
        if pat.endswith("/**"):
            base = pat[:-3]
            if path == base or path.startswith(base + "/"):
                return True
        elif "/" in pat:
            if _regex(pat).match(path):
                return True
        elif "*" in pat:  # 不带 / 的通配只看文件名
            if _regex(pat).match(path.rsplit("/", 1)[-1]):
                return True
        elif path == pat:
            return True
    return False


def staged_entries(project_dir):
    """暂存清单 [(path, status 首字母, 新 mode)]；git 失败返回 None。

    --no-renames：重命名拆成 A+D（D 不算纯文档）；-z 路径不做引号转义。
    """
    try:
        out = _git(project_dir, "diff", "--cached", "--raw", "--no-abbrev",
                   "--no-renames", "-z")
    except Exception:
        return None
    if out.returncode != 0:
        return None
    items = out.stdout.split("\0")
    recs, i = [], 0
    while i + 1 < len(items) and items[i]:
        parts = items[i][1:].split()
        path = items[i + 1]
        if len(parts) >= 5 and path:
            recs.append((_norm(path), parts[4][:1], parts[1]))
        i += 2
    return recs


def in_progress_marker(project_dir):
    """仓库处于 merge/rebase/cherry-pick/revert 进行态时返回标记名，否则 None。"""
    for marker in IN_PROGRESS_MARKERS:
        try:
            out = _git(project_dir, "rev-parse", "--git-path", marker)
        except Exception:
            return marker  # 判不出来＝不确定＝照跑
        if out.returncode != 0:
            continue
        p = out.stdout.strip()
        if not p:
            continue
        if not os.path.isabs(p):
            p = os.path.join(str(project_dir), p)
        if os.path.exists(p):
            return marker
    return None


def load_settings(config):
    """返回 (mode, patterns)。config＝.regress/config.json 解析出的 dict。"""
    cfg = config.get("test_runner") if isinstance(config, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    mode = str(cfg.get("doc_only_mode") or "skip").strip().lower()
    raw = cfg.get("doc_only_paths")
    if raw is None:
        patterns = list(DEFAULT_DOC_ONLY_PATHS)
    elif isinstance(raw, (list, tuple)):
        patterns = [str(x) for x in raw if str(x).strip()]
    else:
        patterns = []  # 类型不对＝关闭（不确定就全跑）
    if mode not in ("skip", "observe"):
        return mode, []
    return mode, patterns


def classify(project_dir, config):
    """判定本次暂存是否纯文档。

    返回 dict：active/would_skip/skip/reason/count/mode/non_doc。
    skip=True 才允许调用方跳测试；would_skip=True 但 skip=False 是 observe。
    """
    mode, patterns = load_settings(config)
    if mode not in ("skip", "observe"):
        return {"active": False, "would_skip": False, "skip": False,
                "reason": "mode_off", "mode": mode}
    if not patterns:
        return {"active": False, "would_skip": False, "skip": False,
                "reason": "no_paths", "mode": mode}
    recs = staged_entries(project_dir)
    if recs is None:
        return {"active": False, "would_skip": False, "skip": False,
                "reason": "git_error", "mode": mode}
    if not recs:
        return {"active": False, "would_skip": False, "skip": False,
                "reason": "empty_stage", "mode": mode}
    marker = in_progress_marker(project_dir)
    if marker:
        return {"active": False, "would_skip": False, "skip": False,
                "reason": "in_progress:" + marker, "mode": mode, "count": len(recs)}
    bad = []
    for path, status, new_mode in recs:
        if status not in ADD_OR_MODIFY or new_mode not in REGULAR_MODES:
            bad.append(f"{path}:{status or '?'}:{new_mode}")
        elif not match_path(path, patterns):
            bad.append(path)
    if bad:
        return {"active": True, "would_skip": False, "skip": False, "reason": "mixed",
                "mode": mode, "count": len(recs), "non_doc": bad[:5]}
    return {"active": True, "would_skip": True, "skip": mode == "skip",
            "reason": "all_doc", "mode": mode, "count": len(recs), "non_doc": []}


def last_full_counts(regress_dir, max_events=2000):
    """history 里最近一次真跑全套的 (passed, total, 时间前 16 位)；没有返回 None。"""
    path = os.path.join(str(regress_dir), "history.jsonl")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-max_events:]
    except Exception:
        return None
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("event") != "commit_passed":
            continue
        try:
            total = int(e.get("total") or 0)
        except (TypeError, ValueError):
            continue
        if total > 0 and e.get("cached") not in (True, "True", "doc_only"):
            try:
                passed = int(e.get("passed") or 0)
            except (TypeError, ValueError):
                passed = 0
            return passed, total, str(e.get("timestamp") or "")[:16]
    return None
