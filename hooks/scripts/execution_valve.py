#!/usr/bin/env python3
"""execution_valve — 执行阀（公理四：建议权与执行权彻底剥离）。

LLM 的建议是概率猜测，不可逆执行是物理确定性动作——两者之间必须有
"拆弹密码"级的单向阀门。本阀只认令牌，不听理由：

  灾难级命令（mkfs / dd if= / force push / DROP/TRUNCATE / chmod -R 777 /
  项目外 rm -rf）默认 exit 2 阻断；
  命令在命令词位置显式含令牌 REGRESS_CONFIRM=YES 才放行——令牌必须由意图方
  亲手敲入，AI 不得替用户默认携带。

令牌账本（批235，评审 P1-1）：每次凭令牌放行落 journal 的 valve_token_used
化石（解锁了哪些类别 / 是否本就不需要令牌 / 命令头），并以 PreToolUse
additionalContext 当场回执。令牌是谁敲的阀管不了——先把账记起来。
journal.py <项目> valve 看合计。

关闭途径（显式、留痕）：
  - env REGRESS_VALVE=off（紧急，如 /regress-bypass 场景）
  - .regress/config.json {"execution_valve": false}（项目级长期关闭）

顾问意见（auto-consult）与此阀的关系：顾问永远只产生文本 additionalContext，
不持有任何执行权限——猜测流与执行流物理隔离。

事件: PreToolUse(Bash)，stdin JSON 同其他 hook
退出码: 0=放行，2=阻断（stderr 展示拆弹说明）
"""
import sys
import os
import re
import json
import hashlib
import tempfile
import time
import subprocess

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SCRIPT_DIR, "lib")
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

from host_env import (ensure_utf8_stdio, is_root, path_within,  # noqa: E402
                      is_abs_any, win_form)  # 批191/195：跨平台根/包含/绝对性判定

TOKEN = "REGRESS_CONFIRM=YES"

# 灾难级模式：几乎无合法未确认用途 → 无令牌即阻断
CATASTROPHIC = [
    ("格式化磁盘", re.compile(r"\bmkfs(\.\w+)?\b")),
    ("裸写磁盘 dd", re.compile(r"\bdd\s+if=")),
    ("强推覆盖远端", re.compile(r"\bgit\s+push\b.*(\s--force\b|\s-f\b)(\s|$)")),
    ("删库 DROP/TRUNCATE", re.compile(r"\b(DROP\s+(TABLE|DATABASE)|TRUNCATE\s+TABLE)\b", re.I)),
    ("全员可写 chmod 777", re.compile(r"\bchmod\s+-\w*R\w*\s+777\b")),
    # 批193+194（公网 issue#2 P0-3 + 遗留3）：PowerShell 灾难级——dsh(pwsh) 下这些
    # 全部绕过 POSIX 模式。Format-Volume 系是裸磁盘操作，无"项目内"概念，
    # 维持无条件拦；递归删三方言（Remove-Item -Recurse / rd|del /s）批195
    # 移出本表改目标判定（见 RM_RECURSIVE）——项目内清理与 rm -rf 对称。
    ("磁盘格式化", re.compile(r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition)\b", re.I)),
    # 批253（A6，通途 2026-12-01 实证）：pkill -f 按模式全匹配群杀——子代理
    # 用它打断了别的作业树正在跑的测试（按名匹配越过了 cwd 归属）；killall
    # 同理按名群杀。杀进程先按 cwd 核归属；合并短选项（pkill -lf）同样命中。
    ("跨作业杀进程 pkill -f", re.compile(
        # f 可在合并短选项串的任意位置（-f / -lf / -fi / -f9）——
        # review54-2.8.50 #6：f 锚在词尾漏掉 -fi/-fx/-fl/-f9
        r"\bpkill\b(?=[^;|&\n]*?\s(?:-[A-Za-z0-9]*f[A-Za-z0-9]*\b|--full\b))")),
    ("跨作业杀进程 killall", re.compile(r"\bkillall\b")),
]

# rm -rf 单列：合法清理太常见，只拦"物理上不可恢复"的目标——
# 绝对路径且在 /tmp 与项目目录之外（项目内相对路径 git 可恢复，归 risk_watch 记录）
RM_RF = [
    re.compile(r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\b"),
]

# ─── 批195（公网 issue#2 第三轮）：递归删三方言统一目标判定 ──────────
# v2.8.2/3 把 PowerShell 递归删直接进 CATASTROPHIC 无条件拦——与 POSIX
# rm -rf 不对称：`rm -rf ./build` 放行而 `Remove-Item -Recurse -Force
# ./build` 被拦。dsh 在 Windows 只投递 pwsh，项目内 build/dist/
# node_modules 日常清理全断；"每次清理带令牌"训练习惯性携带，反而削弱
# 令牌信号价值（用户实测五形态全误拦）。改法：三方言同走 _target_dangerous
# （相对=项目内放行 / 临时区放行 / 根与项目外绝对路径拦）。
# PowerShell：Remove-Item 及全部官方别名（rm/ri/del/erase/rd/rmdir），
# -Recurse 有无 -Force 皆递归（-Force 只影响只读文件是否中断）。
PS_RM = re.compile(
    r"\b(Remove-Item|ri|rm|erase|del|rd|rmdir)\b(?=[^;|&\n]*\s-Recurse)", re.I)
# cmd：rd/rmdir/del 带 s 开关（含组合 /sq /qs）；纯 /q 静默单文件删不递归
# 不算（第三轮附带误拦修复）。开关须独立成词（前置空白+后非词符）——
# `del src/sub` 的路径斜杠段不当开关。
CMD_RM = re.compile(
    r"\b(rd|rmdir|del)\b(?=[^;|&\n]*\s/[a-z]*s[a-z]*(?![\w]))", re.I)
# Remove-Item 取值参数：-Path/-LiteralPath 的值是目标；其余取值参数的值
# 不是路径。开关参数（-Recurse/-Force/-WhatIf/-Confirm）无值跳过。
_PS_RM_PATH_PARAMS = ("-path", "-literalpath")
_PS_RM_VALUE_PARAMS = ("-filter", "-include", "-exclude",
                       "-stream", "-credential")

_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\n")

# ─── 批244（评审 P1-2）：工作树级不可逆命令 ──────────────────────────
# 阀此前只认磁盘级与强推类的灾难；最常发生的不可逆是把没提交的活弄丢——
# 「git reset --hard」「git clean -fdx」「git stash drop」「curl 地址 | sh」
# 四条的判定全是放行（2026-11-24 实测）。
# 按仓库状态决定要不要令牌：干净的仓库里 reset --hard 无物可丢，拦它只是仪式；
# 有东西可丢才拦。与「rm -rf 项目内放行」对称。
#   无条件：丢的或执行的东西本身就在（贮藏、远程脚本），不看状态
#   有未提交改动：reset --hard、整树的 checkout / restore
#   有未跟踪文件：git clean 带 f
# 状态查不了（不是 git 仓、git 损坏、超时）= 状态未知：新增类别按要令牌处理，
# 拦截说明里写明查不了；既有类别不依赖这次探测。
WT_ALWAYS = [
    ("丢弃贮藏 git stash drop/clear", re.compile(r"\bgit\s+stash\s+(?:drop|clear)\b")),
    ("远程脚本直接执行",
     re.compile(r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b")),
]
WT_DIRTY = [
    ("丢弃未提交改动 git reset --hard", re.compile(r"\bgit\s+reset\b[^|;&\n]*\s--hard\b")),
    ("丢弃未提交改动 git checkout/restore 整树",
     re.compile(r"\bgit\s+(?:checkout\s+(?:--\s+)?\.|restore\s+\.)\s*$")),
]
WT_UNTRACKED = [
    # 演练（-n 或 --dry-run）不删东西：旗标串里带 n 的整条不算
    ("删除未跟踪文件 git clean -f",
     re.compile(r"\bgit\s+clean\b(?![^|;&\n]*\s-\w*n\w*)(?![^|;&\n]*--dry-run\b)"
                r"[^|;&\n]*(?:\s-\w*f\w*|\s--force\b)")),
]
_WT_UNKNOWN_NOTE = "（仓库状态查不了——不是 git 仓、git 损坏或超时；状态未知按可能有东西可丢处理）"
_WT_STATE_CACHE = {}


def _worktree_state(project_dir, force=False):
    """仓库有没有未提交的活：{"tracked_dirty", "untracked", "known"}。
    一次阀运行只探测一次。任何失败都 known=False，不抛——阀的钩子带 deny，
    这里抛出去等于全机 Bash 被拦。"""
    key = os.path.abspath(project_dir)
    if not force and key in _WT_STATE_CACHE:
        return _WT_STATE_CACHE[key]
    state = {"tracked_dirty": False, "untracked": False, "known": False}
    try:
        proc = subprocess.run(["git", "-C", key, "status", "--porcelain"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=5)
        if proc.returncode == 0:
            lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            state["untracked"] = any(ln.startswith("??") for ln in lines)
            state["tracked_dirty"] = any(not ln.startswith("??") for ln in lines)
            state["known"] = True
    except Exception:
        pass
    _WT_STATE_CACHE[key] = state
    return state


def _worktree_reasons(probe, project_dir):
    """工作树级不可逆类的阻断原因。probe 是去引号后的命令段。"""
    reasons = []
    for label, pat in WT_ALWAYS:
        if pat.search(probe):
            reasons.append(f"{label} ← 「{probe.strip()[:80]}」")
    hit_dirty = any(pat.search(probe) for _label, pat in WT_DIRTY)
    hit_untracked = any(pat.search(probe) for _label, pat in WT_UNTRACKED)
    if not (hit_dirty or hit_untracked):
        return reasons
    state = _worktree_state(project_dir)
    for label, pat in WT_DIRTY:
        if pat.search(probe) and (not state["known"] or state["tracked_dirty"]):
            reasons.append(f"{label}{'' if state['known'] else _WT_UNKNOWN_NOTE}"
                           f" ← 「{probe.strip()[:80]}」")
    for label, pat in WT_UNTRACKED:
        if pat.search(probe) and (not state["known"] or state["untracked"]):
            reasons.append(f"{label}{'' if state['known'] else _WT_UNKNOWN_NOTE}"
                           f" ← 「{probe.strip()[:80]}」")
    return reasons


def _project_dir():
    d = (
        os.environ.get("ZCODE_PROJECT_DIR")
        or os.environ.get("CLAUDE_PROJECT_DIR")
        or os.getcwd()
    )
    return os.path.abspath(d)


def _strip_quotes(tk):
    """剥 token 两端配对引号（引号内路径不丢）。"""
    if len(tk) >= 2 and tk[0] == tk[-1] and tk[0] in "\"'":
        return tk[1:-1]
    return tk


def _win_norm(p):
    """Windows 形态归一（批195）：斜杠折反斜杠、整体小写（NTFS 全路径
    大小写不敏感，不只盘符）、去尾分隔符。"""
    return p.replace("/", "\\").lower().rstrip("\\")


def _win_is_root(p):
    n = _win_norm(p)
    if len(n) == 2 and n[1] == ":":
        return True  # 盘符根 D:\
    return n.startswith("\\\\") and n.count("\\") <= 2  # \\srv\share


def _win_within(child, parent):
    """Windows 形态包含判定（大小写不敏感——NTFS 语义）。"""
    c, pa = _win_norm(child), _win_norm(parent)
    return c == pa or c.startswith(pa + "\\")


def _target_dangerous(t, project_dir, tmp_root):
    """单删除目标判定（批195，三方言共用）。

    相对路径 = 项目内放行（git 可恢复）；根/项目外绝对路径 = 拦；临时区
    放行；变量展开（$/%）不可知按最坏情形。Windows 形态目标走逐字符串
    分支——POSIX 宿主的 realpath/abspath 会把它折进 cwd 成幻影路径
    （`C:\\data` 被判"项目内"假放行），跨方言比较只在 project/tmp 同为
    Windows 形态时才可能放行（真 Windows 宿主即是）。"""
    t_exp = os.path.expanduser(t)
    if "$" in t_exp or "%" in t_exp:
        t_exp = os.path.expanduser("~")  # 展开结果不可知，按最坏情况处理
    if not is_abs_any(t_exp):
        return False  # 相对路径 = 项目内，git 可恢复
    if win_form(t_exp):
        if _win_is_root(t_exp):
            return True
        for zone in (tmp_root, project_dir):
            if win_form(zone) and _win_within(t_exp, zone):
                return False  # 临时区/项目内（同方言才有可比性）
        return True
    real = (os.path.realpath(t_exp) if os.path.exists(t_exp)
            else os.path.normpath(t_exp))
    # 批191：根/包含判定走 host_env 助手——is_root 通吃 POSIX/盘符/UNC
    # （字面 == "/" 在 Windows 恒假=阀根保护失效）；path_within 折盘符
    # 大小写（env 与 realpath 给的 "C:"/"c:" 不一致时项目内误判为外）
    if is_root(real):
        return True
    if path_within(real, tmp_root):
        return False  # 临时区清理可接受
    if path_within(real, project_dir):
        return False  # 项目内，git 可恢复
    return True


def _dangerous_targets(targets, project_dir):
    tmp_root = os.path.realpath(tempfile.gettempdir())
    return [t for t in targets if _target_dangerous(t, project_dir, tmp_root)]


def _ps_rm_targets(segment):
    """Remove-Item 段提取删除目标：先命名路径参数（-Path/-LiteralPath），
    位置参数兜底；其余取值参数跳名+值，开关跳名。逗号数组展开、引号剥壳。"""
    m = PS_RM.search(segment)
    if not m:
        return []
    tokens = segment[m.end():].split()
    targets, i = [], 0
    while i < len(tokens):
        tk = tokens[i]
        low = tk.lower()
        if tk == "--":
            targets.extend(tokens[i + 1:])
            break
        if low in _PS_RM_PATH_PARAMS:
            if i + 1 < len(tokens):
                targets.append(_strip_quotes(tokens[i + 1]))
            i += 2
            continue
        if low in _PS_RM_VALUE_PARAMS:
            i += 2  # 名+值都跳（值不是路径目标）
            continue
        if tk.startswith("-"):
            i += 1  # 开关
            continue
        targets.append(_strip_quotes(tk))
        i += 1
    # 逗号数组（-Path a,b 或 a,b,c）：逐段判定不失位
    out = []
    for t in targets:
        out.extend(p for p in t.split(",") if p)
    return out


def _cmd_rm_targets(segment):
    """cmd rd/rmdir/del 段提取目标：跳过 / 开关 token，其余皆目标。"""
    m = re.search(r"\b(?:rd|rmdir|del)\b", segment, re.I)
    if not m:
        return []
    return [_strip_quotes(tk) for tk in segment[m.end():].split()
            if not tk.startswith("/")]


def _rm_targets_dangerous(segment, project_dir):
    """提取 rm 的目标参数，判断是否落在不可恢复区（/tmp 与项目外绝对路径）。"""
    m = RM_RF[0].search(segment)
    if not m:
        return None
    tokens = segment[m.end():].split()
    # 标准 rm 语义：flags 之后的第一个非 flag token 起全部是目标
    targets = []
    for i, tk in enumerate(tokens):
        if tk == "--":
            targets.extend(tokens[i + 1:])
            break
        if tk.startswith("-"):
            continue
        targets.extend(tokens[i:])
        break
    if not targets:
        return None
    return _dangerous_targets(targets, project_dir) or None


def _valve_disabled():
    """显式关闭（env 或项目 config）。关闭是显式决策，不是默认。"""
    if os.environ.get("REGRESS_VALVE", "").lower() in ("off", "0", "false"):
        return True
    d = _project_dir()
    for _ in range(10):
        cfg = os.path.join(d, ".regress", "config.json")
        if os.path.exists(cfg):
            try:
                with open(cfg, encoding="utf-8") as f:
                    if json.load(f).get("execution_valve") is False:
                        return True
            except (IOError, OSError, json.JSONDecodeError):
                pass
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return False


def token_used(command):
    """命令是否在命令词位置携带令牌（批235，评审 P1-1）。

    此前是「命令串里出现令牌字样」即全放：提交信息、echo、文档里提到令牌也算
    携带，整条命令连同里面的真危险命令一起跳过检测。令牌是给命令设的环境
    变量，只在命令词位置有意义——命令开头，或分隔符 / then / env / 另一条赋值
    之后（真机 41 次使用全部在这些位置）。判在去引号文本上：引号内是数据；
    解释器载荷（bash -c "…"）里的令牌不认——载荷会执行，照拦。"""
    if not command or TOKEN not in command:
        return False
    try:
        from boundary_guard import _strip_heredoc_bodies, _dequote
        text = _dequote(_strip_heredoc_bodies(command))
    except ImportError:
        text = command
    return bool(_TOKEN_POS_RE.search(text))


# 令牌前面允许出现的东西：行首 / 命令分隔符 / 流程控制关键字 / env·sudo / 赋值串
_TOKEN_POS_RE = re.compile(
    r"(?:^|[;&|\n(]\s*|\b(?:then|do|else)\s+|\b(?:env|sudo)\s+|(?:\w+=\S*\s+)+)"
    r"REGRESS_CONFIRM=YES(?=\s|$)")


def _detect(command, project_dir):
    """灾难级检测本体（不含令牌判定）。返回阻断原因列表（空=无命中）。"""
    reasons = []
    _INTERPRETER = re.compile(
        r'\b(?:bash|sh|zsh|dash|ksh)\s+-c\b|\beval\b|\bssh\b|\bxargs\s+'
        r'(?:\w*sh|bash)')
    try:
        from boundary_guard import _strip_heredoc_bodies, _dequote
    except ImportError:
        _strip_heredoc_bodies = _dequote = None
    # heredoc 体先于段切分剥离——按 \n 切段会把体切成独立段（本批活体），
    # 事后再剥已无效；091 同款全命令级剥离。
    if _strip_heredoc_bodies:
        command = _strip_heredoc_bodies(command)
    segments = _SEGMENT_SPLIT.split(command)
    for seg in segments:
        interpreter_seg = False
        if _dequote:
            probe = _dequote(seg)
            # 解释器入口：载荷真的会执行——回原文匹配
            interpreter_seg = bool(_INTERPRETER.search(probe))
            scan_segs = [seg, probe] if interpreter_seg else [probe]
        else:
            probe = seg
            scan_segs = [seg]
        for scan in scan_segs:
            for label, pat in CATASTROPHIC:
                if pat.search(scan):
                    reasons.append(f"{label} ← 「{seg.strip()[:80]}」")
        # RM_RF 检测段：解释器段用原文（引号内 rm 同属手滑），其余用去引号文本
        if RM_RF[0].search(seg if interpreter_seg else probe):
            dangerous = _rm_targets_dangerous(seg, project_dir)
            if dangerous:
                reasons.append(
                    f"项目外不可恢复删除: rm 目标 {', '.join(dangerous[:3])}"
                    f" ← 「{seg.strip()[:80]}」"
                )
        # 批195：PowerShell/cmd 递归删目标判定（检测在去引号文本、提取在
        # 原文，同 RM_RF 纪律）。无法定位目标（管道输入形态）按拦——
        # fail-closed，位置/命名参数形态不受影响。
        for pat, extractor, label in (
            (PS_RM, _ps_rm_targets, "Remove-Item"),
            (CMD_RM, _cmd_rm_targets, "cmd rd/del"),
        ):
            if pat.search(seg if interpreter_seg else probe):
                targets = extractor(seg)
                if not targets:
                    reasons.append(
                        f"{label} 递归删但无法确定目标（管道输入？改用位置/"
                        f"命名参数显式指定目标） ← 「{seg.strip()[:80]}」"
                    )
                else:
                    dangerous = _dangerous_targets(targets, project_dir)
                    if dangerous:
                        reasons.append(
                            f"项目外不可恢复删除: {label} 目标 "
                            f"{', '.join(dangerous[:3])} ← 「{seg.strip()[:80]}」"
                        )
        # 批244：工作树级不可逆类（判定在去引号文本；非解释器段）
        reasons.extend(_worktree_reasons(probe, project_dir))
    return reasons


def evaluate(command, project_dir=None):
    """返回阻断原因列表（空=放行）。project_dir 缺省取 env/cwd。

    v1.90.1（107）载荷剥离：CATASTROPHIC 匹配跑在剥 heredoc 体+引号段后的
    文本上——引号内是数据不是命令（活体 ×2：grep 模式串/落账文本里的危险词
    被当真命令拆）。**解释器入口例外**：bash/sh -c、eval、ssh、xargs sh 段
    保留原文扫描——复制脚本/CI 单串的手滑确实把真命令藏在引号里（顾问微修）。
    RM_RF 检测在去引号文本、目标提取在原文（引号路径不丢）。威胁模型：阀防
    误操作不防对抗（对抗面归门禁/信任表白名单）——但手滑藏引号属误操作，
    故解释器入口不豁免。

    批235：令牌判定走 token_used（命令词位置），不再是子串。"""
    if not command or token_used(command):
        return []
    if project_dir is None:
        project_dir = _project_dir()
    return _detect(command, project_dir)


def _account_token(command, project_dir):
    """凭令牌放行的入账与回执（批235，评审 P1-1）。

    入账：valve_token_used 化石——解锁了哪些类别（去掉令牌重跑检测）、是否
    本就不需要令牌（habitual）、命令头。回执：PreToolUse 的 additionalContext
    当场送达主会话（提醒级的 Stop 检查在 ZCode 下到不了模型）——带了令牌却
    不需要时明说，契约第 6 条「禁止习惯性携带」这才有人执行。

    整段吞异常：阀的钩子条目带 onError:deny，这里抛出去等于全机的 Bash
    被拦。入账是增强，放行才是主流程。"""
    try:
        labels = []
        for reason in _detect(command.replace(TOKEN, ""), project_dir):
            label = reason.split(" ← ", 1)[0]
            if label not in labels:
                labels.append(label)
        habitual = not labels
        try:
            from journal import journal_append
            journal_append("valve_token_used", start_dir=project_dir,
                           labels=labels, habitual=habitual,
                           head=command.strip()[:120])
        except Exception:
            pass
        if habitual:
            context = (
                "regress-guard 执行阀：命令带了令牌 REGRESS_CONFIRM=YES，但本次并不"
                "需要——没有命中任何灾难级类别。回归契约第 6 条：禁止习惯性携带，"
                "下次不带。已入账（valve_token_used，habitual）。")
        else:
            context = ("regress-guard 执行阀：本次命令凭令牌放行（类别："
                       + "、".join(labels) + "）。令牌使用已入账（valve_token_used）。")
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "additionalContext": context}},
            ensure_ascii=False))
    except Exception:
        pass


# ─── 批244（评审 P1-1 余项）：终端一次性授权 ─────────────────────────
# 令牌是自报的——模型自己敲 REGRESS_CONFIRM=YES 就能过，「令牌必须由意图方亲手敲入」
# 这句话没有机器对应物。授权给人一条比「自己敲令牌」更省事的路，并且带出处：
#
#   人在自己的终端里：python3 execution_valve.py grant '<命令全文>'
#   → 登记（命令全文指纹、绑定当时 git 的顶层目录、30 分钟、单次）→ 落地层
#   → 阀遇到全文相同、同一仓库、未用未过期的命令时核销放行，落账并回执
#
# 只能从终端来（顾问预审的方向性否决）：原设想是在对话里说「授权执行 某命令」——
# 入口事件分不清人敲的、定时任务模板、粘贴内容，「整句独占」只是格式巧合不是机制。
# 所以登记要求标准输入或输出至少一个是终端（代理的 Bash 工具不满足）；代理经
# Bash 工具运行授权命令时阀直接拒绝，令牌也解不开。两道都是提高门槛，不是
# 密码学意义上的保证——能伪造终端或改了文件名就绕得过，那时落账里的出处会假。
GRANT_TTL_S = 30 * 60
_GRANT_FILE = "valve-grants.json"
# 代理经 Bash 工具运行授权命令的形态：文件名之后、不跨管道与分隔符的几个参数里出现
# 裸词 grant（或 revoke）。不跨管道——「cat 文件 | grep grant」只是在读它。
_GRANT_CLI_RE = re.compile(
    r"execution_valve\.py['\"]?(?:\s+(?![|;&\n`])\S+){0,4}?\s+(?:grant|revoke)(?=\s|$)")
_GRANT_COMPOUND_RE = re.compile(
    r"(?:^|\s)(?:cd|pushd|popd)\s|&&|[;|&$\n`<>]|\$\(")
_GRANT_TTL = time.monotonic


def _fingerprint(command):
    return hashlib.sha256(" ".join(str(command).split()).encode("utf-8")).hexdigest()


def _regress_dir(start_dir):
    d = os.path.abspath(start_dir)
    for _ in range(10):
        if os.path.isdir(os.path.join(d, ".regress")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _grants_path(start_dir):
    base = _regress_dir(start_dir)
    return os.path.join(base, ".regress", _GRANT_FILE) if base else None


def _repo_identity(cwd):
    """授权绑定的仓库身份：git 顶层目录；不是 git 仓就用目录本身。查不到返回空。"""
    try:
        proc = subprocess.run(["git", "-C", os.path.abspath(cwd), "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=5)
        if proc.returncode == 0 and proc.stdout.strip():
            return os.path.realpath(proc.stdout.strip())
    except Exception:
        pass
    return ""


def _load_grants(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_grants(path, grants):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(grants, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _iso_ts(value):
    try:
        return time.mktime(time.strptime(str(value), "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError, OverflowError):
        return 0.0


def grant(command, cwd, tty_ok, ttl_s=GRANT_TTL_S, start_dir=None):
    """登记一条授权。返回 (是否成功, 给人看的一句话)。"""
    if not tty_ok:
        return False, ("拒绝登记：授权只能从人的终端来——标准输入与标准输出都不是终端。"
                       "代理不能给自己登记授权。")
    command = str(command or "").strip()
    if not command or "\n" in command:
        return False, "拒绝登记：授权需要一条单行命令全文。"
    if _GRANT_COMPOUND_RE.search(command):
        return False, ("拒绝登记：授权只认一条简单命令——带 cd、管道、命令串接、命令替换的不接受"
                       "（授权绑定仓库，换了目录就不知道它在哪里跑）。")
    base = _regress_dir(start_dir or cwd)
    path = _grants_path(start_dir or cwd)
    if not base:
        return False, "拒绝登记：当前目录及其上级没有接入治理（没有 .regress）。"
    grants = _load_grants(path)
    now = time.time()
    grants = [g for g in grants if not g.get("used")
              and _iso_ts(g.get("expires_at")) > now]
    entry = {"fp": _fingerprint(command), "head": command[:120],
             "repo": _repo_identity(cwd), "created_at": _now_iso(),
             "expires_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now + ttl_s)),
             "used": False, "source": "terminal"}
    grants.append(entry)
    if not _save_grants(path, grants):
        return False, "拒绝登记：授权记录写不进盘。"
    try:
        from journal import journal_append
        journal_append("valve_grant", start_dir=base, head=entry["head"],
                       repo=entry["repo"], expires_at=entry["expires_at"], source="terminal")
    except Exception:
        pass
    return True, (f"已登记授权：{entry['head']}\n"
                  f"  有效到 {entry['expires_at']}，单次，绑定仓库 {entry['repo'] or '（非 git 仓：登记时的目录）'}\n"
                  "  阀遇到原样的这条命令时放行一次并落账；改一个字、换仓库、过期或用过即失效。")


def _redeem_grant(command, project_dir):
    """命令是否命中一条活的授权。命中则核销（单次）、落账、回执；返回是否放行。
    任何失败都返回 False——授权是增强，出问题回到令牌这条路。"""
    path = _grants_path(project_dir)
    if not path:
        return False
    try:
        fp = _fingerprint(command)
        grants = _load_grants(path)
        now = time.time()
        repo = _repo_identity(project_dir)
        hit = None
        for g in grants:
            if (g.get("fp") == fp and not g.get("used")
                    and _iso_ts(g.get("expires_at")) > now
                    and g.get("repo") == repo):
                hit = g
                break
        if not hit:
            return False
        hit["used"] = True
        hit["used_at"] = _now_iso()
        _save_grants(path, grants)
        try:
            from journal import journal_append
            labels = [r.split(" ← ", 1)[0] for r in _detect(command, project_dir)]
            journal_append("valve_token_used", start_dir=_regress_dir(project_dir) or project_dir,
                           labels=labels, habitual=not labels, head=command.strip()[:120],
                           granted_by="human_terminal")
        except Exception:
            pass
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": "regress-guard 执行阀：本次命令凭人在终端登记的一次性授权放行"
                                 "（登记于 " + str(hit.get("created_at")) + "）。授权已核销，"
                                 "使用已入账（valve_token_used，granted_by=human_terminal）。"}},
            ensure_ascii=False))
        return True
    except Exception:
        return False


def _grant_cli(argv):
    """终端侧授权命令：execution_valve.py grant '<命令全文>'。"""
    import argparse
    ap = argparse.ArgumentParser(prog="execution_valve.py", add_help=True,
                                 description="执行阀的一次性授权（只能从人的终端运行）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("grant", help="为一条命令全文登记 30 分钟单次授权")
    g.add_argument("command", help="命令全文（单行、不带 cd 或管道）")
    a = ap.parse_args(argv)
    tty_ok = sys.stdin.isatty() or sys.stdout.isatty()
    ok, msg = grant(a.command, os.getcwd(), tty_ok)
    print(msg)
    return 0 if ok else 2


def _fail_closed(reason):
    """fail-closed（批135，P0-1c 全量收口）：载荷契约破坏/内部异常一律拦。

    旧行为：非 dict 只修了一半（无说明静默 exit 2），其余未捕获异常 →
    traceback → exit 1 → 阀门放行。逃生阀前置（顾问条件）：_valve_disabled
    只读 config/env，不碰载荷解析。
    """
    try:
        if _valve_disabled():
            sys.exit(0)
    except Exception:
        pass
    try:
        print(
            f"REGRESS-GUARD: ⛔ 执行阀 fail-closed\n"
            f"  {reason}\n\n"
            f"  阀门无法判定状态时按「拦」处理——这是设计不是故障\n"
            f"  （静默放行=不可逆命令无守卫）。\n"
            f"  · 修复/排查后重试\n"
            f"  · 确要执行 → 命令前显式加令牌 {TOKEN}（禁止习惯性携带）\n"
            f"  · 关闭阀门（留痕）：.regress/config.json 设 execution_valve: false",
            file=sys.stderr,
        )
    except Exception:
        pass
    sys.exit(2)


def main():
    ensure_utf8_stdio()  # 批191：cp936 流垫片（emoji/中文输出根治）
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if not raw:
        sys.exit(0)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # 批135（顾问裁决②）：畸形 JSON 统一拦截——stdin 来自宿主，
        # 畸形=宿主契约破坏；旧行为 exit 0 放行 = 阀门可被形态绕过
        _fail_closed("载荷不是合法 JSON（宿主契约破坏）")

    # 灾难级命令阀 fail-closed（评审批次一 P0-1c + 批135 补说明）
    if not isinstance(data, dict):
        _fail_closed("载荷不是 JSON 对象（非 dict 形态）")

    if data.get("tool_name", "") != "Bash":
        sys.exit(0)
    ti = data.get("tool_input", {})
    if not isinstance(ti, dict):
        # 批135：非 dict tool_input 统一拦（原空命令静默放行=形态绕过面）
        _fail_closed("tool_input 不是 JSON 对象")
    command = ti.get("command") or ""
    if not command:
        sys.exit(0)

    if _valve_disabled():
        sys.exit(0)

    # 批244：代理经 Bash 工具运行授权命令 = 给自己登记授权——直接拒绝，令牌也解不开
    # （先于令牌判定）。授权只能从人的终端来。
    if _GRANT_CLI_RE.search(command):
        print(
            "REGRESS-GUARD 执行阀：⛔ 拒绝——代理不能给自己登记授权。\n\n"
            "授权是人为某一条具体命令点的一次头，只能由人在自己的终端里运行：\n"
            "  python3 <插件路径>/hooks/scripts/execution_valve.py grant '<命令全文>'\n"
            "（30 分钟有效、单次、绑定仓库）。经 Bash 工具运行授权命令一律被拦，带令牌也一样。",
            file=sys.stderr)
        sys.exit(2)

    if token_used(command):
        _account_token(command, _project_dir())  # 批235：入账与回执；异常不外抛
        sys.exit(0)

    if _redeem_grant(command, _project_dir()):   # 批244：终端一次性授权
        sys.exit(0)

    reasons = evaluate(command)
    if not reasons:
        sys.exit(0)

    print(
        "REGRESS-GUARD 执行阀（公理四：不听猜测，只看令牌）：\n"
        "以下操作物理不可逆，AI 的任何理由都属概率猜测，不能作为执行依据：\n"
        + "\n".join(f"  💣 {r}" for r in reasons) +
        ("\n\n（杀进程类：先按 cwd 核归属——确认目标进程属于本作业树再动手，"
         "禁 pkill -f 群杀）" if any("杀进程" in r for r in reasons) else "") +
        "\n\n拆弹方式（三选一）：\n"
        f"  1. 确认真的要做：在命令前显式加令牌 {TOKEN}，例如：\n"
        f"       {TOKEN} <原命令>\n"
        "     （令牌必须是人类或你基于人类明确授权敲入的，禁止习惯性携带）\n"
        "  2. 请人在自己的终端里为这一条命令登记一次性授权（30 分钟、单次、绑定仓库）：\n"
        "       python3 <插件路径>/hooks/scripts/execution_valve.py grant '<原命令>'\n"
        "  3. 改用可恢复路径：git 可恢复的项目内清理不用令牌；"
        "数据先备份再操作\n\n"
        "关闭阀门（留痕）：.regress/config.json 设 \"execution_valve\": false，"
        "或环境变量 REGRESS_VALVE=off",
        file=sys.stderr,
    )
    sys.exit(2)


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] in ("grant", "-h", "--help"):
            sys.exit(_grant_cli(sys.argv[1:]))
        main()
    except SystemExit:
        raise
    except Exception as e:
        # 全局兜底（批135，照 pre_commit_guard P0-1a 形态）：未捕获异常→拦
        _fail_closed(f"内部异常 {type(e).__name__}: {e}")
