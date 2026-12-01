#!/usr/bin/env python3
"""boundary_replay.py — 边界守卫写目标判定回放（批253 A5）。

背景（通途 2026-12-01 实测）：旧正则把命令文本里的 `->`、含 \\" 的转义引号串、
`-e {}`、`printf %s` 误判成重定向目标，一天拦 91 次 Bash、至少 9 条误拦。
A5 改 shlex 词元化后，对被拦命令回放旧实现与新实现的 extract_write_targets，
列出「判定变化」的条目。判定哪条是误拦由主会话裁定——本脚本只报差异不裁。

用法：python3 scripts/boundary_replay.py <samples.json>
      （JSON 数组，元素=被拦 Bash 命令原文，可含多行命令）
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "hooks", "scripts"))
import boundary_guard as bg  # noqa: E402  新实现 = 当前仓内 boundary_guard


# ── 旧实现副本（批253 改前，逐字保留） ──────────────────────────────
# heredoc 剥离也用改前正则（定界行要求紧跟换行）——#50（`<<'SQL' 2>&1 | cut`
# 形态）在旧实现里体不剥、`-> section` 被判目标；新旧完整行为链对比才有意义。
_OLD_HEREDOC_RE = re.compile(
    r"(<<-?\s*['\"]?)(\w+)(['\"]?\n).*?\n[ \t]*\2(?:\n|$)", re.S)


def _old_strip_heredoc_bodies(cmd):
    return _OLD_HEREDOC_RE.sub(r"\1\2\3", cmd)


def _old_dequote(seg):
    seg = re.sub(r"'[^']*'", "''", seg)
    return re.sub(r'"[^"]*"', '""', seg)


def _old_verb_is_command_word(dq, start):
    before = dq[:start].rstrip()
    if not before:
        return True
    for sep in (";", "|", "&", "(", "{", "`"):
        before = before.replace(sep, " ; ")
    toks = before.split()
    while toks:
        last = toks[-1]
        if last in (";", "|", "||", "&", "&&", "(", "{", "`"):
            return True
        if last in ("sudo", "doas", "env", "time", "nohup", "exec", "command",
                    "builtin", "xargs", "eval", "then", "do", "else", "!",
                    "{", "exec") or re.fullmatch(r"-\S+|\w+=\S*|\w+!", last):
            toks.pop()
            continue
        return False
    return True


def _old_seg_write_targets(seg):
    targets = set()
    dq = _old_dequote(seg)
    for m in re.finditer(r'(?<![0-9])>{1,2}(?![<=])\s*([^\s;|&]+)', dq):
        targets.add(m.group(1))
    for m in re.finditer(r'(?<![<>=])\d>{1,2}(?![&<>])\s*([^\s;|&]+)', dq):
        t = m.group(1)
        if not os.path.isabs(t):
            targets.add(t)
    for m in re.finditer(r'&>{1,2}\s*([^\s;|&]+)', dq):
        targets.add(m.group(1))
    for m in re.finditer(r">(?<!\d)>{0,1}\s*'([^']+)'", seg):
        targets.add(m.group(1))
    for m in re.finditer(r">{1,2}\s*\"([^\"]+)\"", seg):
        targets.add(m.group(1))
    for m in re.finditer(
            r'(?:^|[;|&\s`(])(rm|rmdir|mv|cp|tee|truncate|touch|install|shred)\s+([^;|&\n]+)',
            dq):
        name, rest = m.group(1), m.group(2)
        if not _old_verb_is_command_word(dq, m.start(1)):
            continue
        if name == "install" and re.search(
                r'(?:\bpip3?|\s-m\s+pip)$', dq[:m.start(1)].rstrip()):
            continue
        toks = [t for t in rest.split() if not t.startswith("-")]
        if not toks:
            continue
        if name in ("mv", "cp", "install"):
            if len(toks) >= 2:
                targets.add(toks[-1])
        else:
            targets.update(toks)
    for m in re.finditer(r'(?:^|[;|&\s])sed\s+(?:-[^\s]*i[^\s]*\s+)+(?:-[^\s]*\s+)*([^;|&\n]+)', dq):
        toks = [t for t in m.group(1).split() if not t.startswith("-")]
        if toks:
            targets.add(toks[-1])
    for m in re.finditer(r'\bof=([^\s;|&]+)', dq):
        targets.add(m.group(1))
    _PS_WRITE = (
        r'(?:^|[;|&\s])(Set-Content|Out-File|New-Item|Add-Content|'
        r'Copy-Item|Move-Item|Remove-Item|Rename-Item|Tee-Object|Clear-Content)'
    )
    for m in re.finditer(
            _PS_WRITE +
            r'[^;|&\n]*?\s(?:-Path|-LiteralPath|-FilePath|-Destination|-Target)\s+([^\s;|&-]+)',
            dq, re.I):
        t = m.group(2).strip('\'"')
        if t and not t.startswith("-"):
            targets.add(t)
    _PS_NONPATH_FLAGS = r'(?:-[^\s]+\s+[^\s-]+\s+)*'
    for m in re.finditer(
            _PS_WRITE + r'\s+' + _PS_NONPATH_FLAGS + r'([^\s;|&-]+)',
            dq, re.I):
        t = m.group(2).strip('\'"')
        if t and not t.startswith("-"):
            if m.group(1).lower() in ("copy-item", "move-item"):
                rest = dq[m.end(2):].strip()
                toks = [x for x in rest.split() if not x.startswith("-")]
                if toks:
                    targets.add(toks[0].strip('\'"'))
                else:
                    targets.add(t)
            else:
                targets.add(t)
    return targets


# ── extract_write_targets 主体 ──────────────────────────────────────
# 旧版段切分=re.split（不认引号，批253 前原样）；新版=当前 extract_write_targets
# （引号感知切分 + shlex 词元化）。两版各自完整走一遍 extract 主循环。
def _extract_old(cmd, project_dir):
    out, seen = [], set()
    cwd = None
    cwd_known = True
    for seg in re.split(r"&&|\|\||;", _old_strip_heredoc_bodies(cmd)):
        seg = seg.strip()
        m = re.match(r"^cd\s+([^\s;&|]+)", seg)
        if m:
            d = m.group(1).strip('\'"')
            if d.startswith("$") or d == "-":
                cwd_known = False
            else:
                cwd = d if os.path.isabs(d) else os.path.join(cwd or project_dir, d)
            continue
        for t in _old_seg_write_targets(seg):
            t = t.strip('\'"')
            if (not t or t.startswith("$")
                    or t in ("/dev/null", "/dev/stdout", "/dev/stderr")
                    or t.isdigit()):
                continue
            if os.path.isabs(t):
                p = t
            elif cwd_known and cwd:
                p = os.path.normpath(os.path.join(cwd, t))
            elif cwd_known:
                p = os.path.join(project_dir, t)
            else:
                continue
            if p not in seen:
                seen.add(p)
                out.append(p)
    return out


def replay(samples, project_dir="/tmp"):
    """逐条对比新旧实现。返回 (变化条目列表, 总数)。"""
    changes = []
    for i, cmd in enumerate(samples, 1):
        old = sorted(_extract_old(cmd, project_dir))
        new = sorted(bg.extract_write_targets(str(cmd), project_dir))
        if old != new:
            changes.append({
                "index": i,
                "command": " ".join(str(cmd).split())[:120],
                "old": old,
                "new": new,
            })
    return changes, len(samples)


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as f:
        samples = json.load(f)
    changes, total = replay(samples)
    print(f"回放 {total} 条，判定变化 {len(changes)} 条：")
    for c in changes:
        print(f"\n#{c['index']}  {c['command']}")
        print(f"  旧: {c['old']}")
        print(f"  新: {c['new']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
