#!/usr/bin/env python3
"""boundary_guard — 开发边界守卫（PreToolUse Edit|Write|ApplyPatch 拦截）。

思想（2026-08-22 用户对话启示）：检测≠拦截——Stop 钩子的方向漂移提醒是
"事后追认"，token 已烧、熵已生；边界必须在动作发生前物理拦截。
实证：无边界的 agent 一天 6B 消耗半个月完不成任务、复检几十轮；
加边界后 <1B/天、多任务/天、自动复检即达标。约束不是拖慢，是提速。

拦截顺序（短路）：
  0. 赦免：config.bypass_until 未过期 → 全放行（与 commit 门禁同源的唯一逃生口）
  1. 项目级禁改区：config.boundary.forbidden 通配，任何任务状态都拦（冻结区/遗留区）
  2. 任务边界：活跃清单（planning/in-progress/verifying/blocked）取并集
     planning=待批准拦编辑；approved.at 非空=人类产物直通视同已批准；
     blocked=受阻拦编辑（合法停止不是绕过理由）
  3. 无边界信息 → 放行（fail-open，不误锁）。配了禁改区的项目没有活跃清单时
     不算「无边界信息」——已跟踪文件与新文件仍拦（批251 把话说对：提交门禁对
     无清单的提交照常放行，这里是唯一挡着无单可改的那道），消息写明出路。
豁免：.regress/**、AGENTS.md、regress-guard 自身文件；被 git 忽略的本地产物
（批251：只在没有清单认领该路径时；.git/依赖/第三方目录与 env 文件不算，
config boundary.local_artifacts=false 可关）。
入地层（批251）：每次拦截 boundary_blocked、每次豁免放行 boundary_exempt——
守卫此前只打印，传感器看得见走窗看不见拦截。
越界的合法出口：/regress-track 回写 actual_changes（扩界留痕）；
禁改区的合法出口：/regress-bypass <分钟>（赦后记债）或改 config。
关闭：.regress/config.json 设 "boundary_enforced": false。

多层 .regress 根（v1.93 起并集；批233 补测试落地）：find_project_dir 停在最近的
.regress 根，会话锚在子层（子包 / worktree）时父层清单与禁改区整体失明。祖先链上
其余 .regress 根一并收集——活跃清单、禁改区、常设白名单取并集，bypass 任一层生效
即赦。路径按「各根相对路径同形」匹配：父层清单的 src/** 也能命中子层的 src/，
与精确集的后缀匹配是同一取舍（宁宽勿锁死）；非祖先的同级 .regress 不并入。

v1.20：字段读取与可编辑性判定收敛到 lib/manifest_fields.py（单一来源）。

退出码：0=放行，2=阻断
"""
import sys
import os
import json
import re
import fnmatch
import shlex
import subprocess
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SCRIPT_DIR, "lib")
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

from manifest_fields import (  # noqa: E402
    ACTIVE_STATUS_RE, block_value, editable, parse_core,
)
from manifest_parser import read_frontmatter  # noqa: E402  长寿扫描：只读 frontmatter
from host_env import ensure_utf8_stdio, path_within  # noqa: E402  批191：盘符大小写归一的包含判定

# 自定位绝对路径（源/安装两种布局同构）——拦截消息不留给读者猜的相对引用
APPROVE_SCRIPT = os.path.join(LIB_DIR, "plan_approve.py")


def _load_config(project_dir):
    cfg = os.path.join(project_dir, ".regress", "config.json")
    try:
        with open(cfg, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (IOError, OSError, json.JSONDecodeError):
        return {}


def find_project_dir():
    d = (
        os.environ.get("ZCODE_PROJECT_DIR")
        or os.environ.get("CLAUDE_PROJECT_DIR")
        or os.getcwd()
    )
    d = os.path.abspath(d)
    for _ in range(10):
        if os.path.isdir(os.path.join(d, ".regress")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return None


def collect_project_dirs(anchor_dir):
    """v1.93：祖先链全 .regress 根收集（批233 补测试落地）。

    病根：find_project_dir 停在最近的 .regress 根——双层布局（主仓根 +
    子包各一份 .regress）下 cwd 锚在子包 / worktree 时主仓清单失明（worktree
    作业全靠 bypass 窗口续命，单会话 6 窗实证）。返回锚定根起向上全部含
    .regress 的目录（最近者优先），边界判定取并集。

    出处置信度：并集语义由并行会话于 2026-11-22 写入并在真机运行两天半，
    原作者不在场；批233 只补测试与三处拉齐，判定未动。提交门禁的越界检查
    仍只认最近一层——守卫按并集拦、门禁按单层放，是已知残余。"""
    if not anchor_dir:
        return []
    d = os.path.abspath(anchor_dir)
    roots = []
    for _ in range(10):
        if os.path.isdir(os.path.join(d, ".regress")):
            roots.append(d)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return roots


def config_disables_boundary(project_dir):
    return _load_config(project_dir).get("boundary_enforced") is False


def bypass_active(project_dir):
    """限时赦免（v1.20 赦免权普适化）：与 pre_commit_guard 同源读 bypass_until。"""
    until = str(_load_config(project_dir).get("bypass_until") or "").strip()
    if not until:
        return False
    try:
        return datetime.now() < datetime.fromisoformat(until)
    except (ValueError, TypeError):
        return False  # 格式坏 = 过期


def forbidden_globs(project_dir):
    """项目级禁改区（v1.20）：boundary.forbidden 通配列表。

    形状错误 fail-loud：stderr 警告但不砖（返回 [] 放行——禁改区是增强不是依赖）。
    """
    v = (_load_config(project_dir).get("boundary") or {}).get("forbidden")
    if v is None:
        return []
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return v
    print("REGRESS-GUARD: ⚠️ config boundary.forbidden 形状错误（应为字符串数组），"
          "禁改区未生效", file=sys.stderr)
    return []


def boundary_include(project_dir):
    """config 级常设白名单（v1.34，020 装机债根因）：boundary.forbidden 一直
    被读而 include 从不被读——不对称陷阱。装机类机级绝对路径
    （如 /etc/systemd/system/**）的合法出口，不再逼 bypass（赦免记债）。
    path_matches 对绝对路径本就对称匹配，缺的只是读它的人。"""
    v = (_load_config(project_dir).get("boundary") or {}).get("include")
    if v is None:
        return []
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return v
    print("REGRESS-GUARD: ⚠️ config boundary.include 形状错误（应为字符串数组），"
          "常设白名单未生效", file=sys.stderr)
    return []


def _manifest_session(manifest_path):
    """清单的 session 戳（v1.34）——只认 frontmatter；无戳/读不到返回 ""
    （共享语义：老清单不受会话作用域影响）。"""
    try:
        with open(manifest_path, encoding="utf-8") as f:
            content = f.read()
    except (IOError, OSError):
        return ""
    fm_text = content.split("---", 2)[1] if content.startswith("---") else ""
    m = re.search(r"^session:\s*[\"']?([^\s\"'\n]+)", fm_text, re.M)
    return m.group(1) if m else ""


def _manifest_lease_expired(manifest_path):
    """清单租约是否过期（v1.109 批161）：域逻辑在 lib/lease.py（判定单一
    来源）；无 lease 块=不过期。读不到清单=不过期（守卫对存疑者从宽，
    过期收回是放宽不是收紧——错向可见可修）。"""
    try:
        with open(manifest_path, encoding="utf-8") as f:
            content = f.read()
        from lease import expired
        return expired(content)
    except Exception:
        return False


def parse_boundary(manifest_path):
    """从清单 frontmatter 提取边界：显式 include 通配 或 精确文件集。

    返回 (patterns, exact_files, manifest_id, status, approved_at)；
    patterns 与 exact 皆空 = 无边界信息。
    """
    try:
        with open(manifest_path, encoding="utf-8") as f:
            content = f.read()
    except (IOError, OSError):
        return [], [], "", "", ""
    core = parse_core(content)
    if not core:
        return [], [], "", "", ""
    fm_text = content.split("---", 2)[1] if content.startswith("---") else ""

    patterns = []
    # 显式 boundary: include: 列表（支持 "- glob" 行与行内 [a, b]）
    bm = re.search(r"^boundary:\s*\n((?:[ \t]+.*\n?)+)", fm_text, re.M)
    if bm:
        block = bm.group(1)
        im = re.search(r"^[ \t]+include:\s*(.*)$", block, re.M)
        if im:
            inline = im.group(1).strip()
            if inline.startswith("[") and inline.endswith("]"):
                patterns = [p.strip().strip('"\'') for p in inline[1:-1].split(",") if p.strip()]
            else:
                for ln in block.splitlines():
                    s = ln.strip()
                    if s.startswith("- "):
                        patterns.append(s[2:].strip().strip('"\''))

    exact = set()
    # 精确集（planned+actual）永远算边界的一部分——track 回写 actual_changes
    # 即扩界（逃逸出口）；显式 include 通配只是在精确集之上加宽。
    for fm_file in re.finditer(r"file:\s*[\"']?([^\"'\n#]+)", fm_text):
        exact.add(fm_file.group(1).strip().strip("/"))
    return patterns, sorted(exact), core["id"], core["status"], core["approved_at"]


def active_manifests(project_dir):
    import glob
    out = []
    mdir = os.path.join(project_dir, ".regress", "manifests")
    if os.path.isdir(mdir):
        for f in sorted(glob.glob(os.path.join(mdir, "*.md")), reverse=True):
            # v1.23.2 长寿扫描：只搜 frontmatter——done 堆积后仍是 O(frontmatter)，
            # 且正文引用状态词不再让 done 清单诈尸（旧实现两头的坑）
            try:
                if ACTIVE_STATUS_RE.search(read_frontmatter(f)):
                    out.append(f)
            except (IOError, OSError):
                pass
    return out


_HEREDOC_RE = re.compile(
    r"(<<-?\s*['\"]?)(\w+)(['\"]?[^\n]*\n).*?\n[ \t]*\2(?:\n|$)", re.S)


def _strip_heredoc_bodies(cmd):
    """剔除 heredoc 体（v1.77，066）：体是文件内容不是命令——体内 rm/重定向
    样文本曾成假目标；保留 << 定界行（其重定向目标仍可判）。
    批253 A5 配套（通途回放 #50）：定界行允许同行尾随文本——`<<'SQL' 2>&1 | cut`
    形态旧正则要求定界符后紧跟换行，体没剥掉，载荷里的 `-> section` 被当真
    重定向（新旧实现同判，属剥离层缺陷非判定层）。定界行内其余文本语义上
    本就是命令尾（重定向/管道），保留原样。"""
    return _HEREDOC_RE.sub(r"\1\2\3", cmd)


def _dequote(seg):
    """引号内容置空保结构（v1.77，066）：命令词匹配跑在这份上——载荷/文档
    内容里的英文命令词（活体：install smoke）不再被当命令，其后文本不再
    成参数。重定向另有引号目标补充模式兜真写。"""
    seg = re.sub(r"'[^']*'", "''", seg)
    return re.sub(r'"[^"]*"', '""', seg)


# 命令词位置之前允许出现的包装词：它们自己不是写操作，其后的第一个词才是命令
_CMD_WRAPPERS = {"sudo", "doas", "env", "time", "nohup", "exec", "command", "builtin",
                 "xargs", "eval", "then", "do", "else", "!", "{", "exec"}
_CMD_SEPARATORS = {";", "|", "||", "&", "&&", "(", "{", "`"}


def _verb_is_command_word(dq, start):
    """dq[start:] 的动词是不是命令词（批244，评审 P1-7）。

    命令词位置：段首；分隔符之后；命令替换与反引号之内；sudo、env、time、xargs、
    find -exec、eval、bash -c 这类包装词（连同它们的选项与环境赋值）之后。
    docker rm、npm rm、git rm 里的 rm 前面是别的命令词——那是子命令，不是在写
    项目里的同名文件（真实项目 T 为此立过「先清理后收尾」的顺序规则）。
    判法：把动词之前的文本按分隔符切开取最后一段，从右往左剥掉包装词、选项、
    环境赋值；剥空了就是命令词位置，剩下别的词就不是。"""
    before = dq[:start].rstrip()
    if not before:
        return True
    for sep in (";", "|", "&", "(", "{", "`"):
        before = before.replace(sep, " ; ")
    toks = before.split()
    while toks:
        last = toks[-1]
        if last in _CMD_SEPARATORS:
            return True
        if last in _CMD_WRAPPERS or re.fullmatch(r"-\S+|\w+=\S*|\w+!", last):
            toks.pop()
            continue
        return False        # 前面是别的命令词（docker / npm / git / echo …）
    return True


# 批253 A5：重定向词元 = 未加引号的独立词元 >、>>、N>、N>>、&>、&>>、>&、
# <>（读写）、>|（noclobber 覆盖）——后两者旧正则同样判写目标，词元正则
# 必须等宽覆盖（review54-2.8.50 #3：漏掉即冻结区写入放行回归）。
# 目标词是 fd 复制/关闭（2>&1 的 "1"、>&2、>&-）时不产生写目标。
# 第 1 组捕获 fd 前缀（N>/N>> 的 "N"）——v1.92.2（113）取舍：fd 前缀重定向
# 到**绝对路径**（stderr 日志）不提取，与旧分支 2 保持一致。
_REDIRECT_TOKEN_RE = re.compile(
    r"^(?:(\d*)(?:>{1,2}|>\||<>)|&>{1,2}|>&)$")
_REDIRECT_FD_TARGET_RE = re.compile(r"^(?:&)?\d+$|^-$")
# fd 前缀哨兵：bash 里 `2>f`（数字紧贴 >，io_number）与 `3012 > f`（参数
# 3012 + fd1 重定向，真写）语义不同——shlex 丢空白信息，tokenize 前给紧贴
# 形态插哨兵，词元流里据此恢复 fd 前缀。回放 #89 标本：
# `--port 3012 >/tmp/x.log` 曾被向前看误当 fd 前缀豁免 = 漏拦真写。
# lookbehind 排 &——`2>&1>/f` 的 "&1" 是流复制目标，`1>` 不得标哨
# （review54-2.8.50 #3①）。
_FD_SENTINEL = "\ue000"
_FD_MARK_RE = re.compile(r"(?<![\w.&])(\d+)(>>?)")


def _redir_targets_shlex(seg):
    """shlex 词元化提取重定向目标（批253 A5，通途 2026-12-01 误拦根治：
    一天拦 91 次 Bash、至少 9 条误拦——`->`、含 \\" 转义引号的串、`-e {}`、
    `printf %s` 被旧正则当重定向）。

    引号内的任何字符不参与判定：`"x > y"`、`"->"` 产出含引号字符的整词元，
    不会切成独立重定向词元；只有未加引号的重定向词元及其后的目标词才算。
    posix=True 下引号未闭合等解析失败抛 ValueError——调用方回退旧正则
    路径（不开口子）。未加引号的 `echo a -> b` 在 bash 本就是重定向，判写
    目标是正确的。"""
    lex = shlex.shlex(_FD_MARK_RE.sub(
        lambda m: m.group(1) + _FD_SENTINEL + m.group(2), seg),
        posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""  # 命令里未引号的 # 不当注释（redir 目标词不被吞）
    targets = []
    want_target = False
    fd_prefixed = False   # 当前重定向词元带 fd 前缀（2> 等）
    prev_fdmark = False   # 上一词元是「数字+哨兵」（紧贴形态被 shlex 切成
                          # 两个词元，前缀只能向前看恢复）
    for tok in lex:
        if want_target:
            want_target = False
            if _REDIRECT_FD_TARGET_RE.match(tok):
                continue  # 2>&1 / >&2 / >&-：流复制与关闭，无文件目标
            if fd_prefixed and os.path.isabs(tok):
                # v1.92.2（113）取舍：绝对路径 stderr 日志不提取（F3 摩擦权衡）
                continue
            targets.append(tok)
            continue
        m = _REDIRECT_TOKEN_RE.match(tok)
        if m:
            fd_prefixed = bool(m.group(1)) or prev_fdmark
            want_target = True
        else:
            fd_prefixed = False
        prev_fdmark = tok.endswith(_FD_SENTINEL) and tok[:-1].isdigit()
    return targets


def _redir_targets_regex(seg, dq):
    """旧正则路径（v1.77~v1.92.2 的五模式，原样保留）——shlex 解析失败
    （引号未闭合等）时的回退位，行为与批253 前完全一致。"""
    targets = set()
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
    return targets


def _split_segments(body):
    """引号感知的段切分（批253 A5 配套）：只在引号外的 &&、||、; 处切。

    旧 re.split(r"&&|\\|\\||;") 不认引号——python -c 载荷里的分号把单引号串
    从中间切断，段内引号状态残缺，shlex 解析失败回退旧正则，`-> 唤醒` 这类
    引号内样本原样误判（回放硬要求四条全栽在这里）。切分语义近似 bash：
    单引号内无转义、双引号内 \\" 转义、引号外反斜杠转义下一字符。"""
    segs, buf, i, n = [], [], 0, len(body)
    quote = None  # 当前未闭合的引号字符；None=引号外
    while i < n:
        ch = body[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(body[i:i + 2])
                i += 2
                continue
            if ch == quote:
                quote = None
            buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(body[i:i + 2])
            i += 2
            continue
        if body.startswith("&&", i) or body.startswith("||", i):
            segs.append("".join(buf))
            buf = []
            i += 2
            continue
        if ch == ";":
            segs.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    segs.append("".join(buf))
    return segs


def _seg_write_targets(seg):
    """单段命令的高置信写目标（原始字符串）。

    v1.77 误判根治：命令词/sed/of= 在去引号文本上匹配（引号内是数据不是
    命令）。批253 A5：重定向改 shlex 词元化——引号内任何字符不参与判定，
    解析失败回退旧正则路径；tee/cp/mv/rm 等目标识别保持现状（去引号文本
    +命令词位置）。"""
    targets = set()
    dq = _dequote(seg)
    try:
        targets.update(_redir_targets_shlex(seg))
    except ValueError:
        targets.update(_redir_targets_regex(seg, dq))
    for m in re.finditer(
            r'(?:^|[;|&\s`(])(rm|rmdir|mv|cp|tee|truncate|touch|install|shred)\s+([^;|&\n]+)',
            dq):
        name, rest = m.group(1), m.group(2)
        if not _verb_is_command_word(dq, m.start(1)):
            # 批244（评审 P1-7）：动词只在命令词位置才算写操作——docker rm 容器名、
            # npm rm 包名、git rm --cached 路径是别人的子命令，不是在写项目里的
            # 同名文件（真实项目 T 为此立过收尾顺序规则）。
            continue
        if name == "install" and re.search(
                r'(?:\bpip3?|\s-m\s+pip)$', dq[:m.start(1)].rstrip()):
            # 批165（163 活体）：pip/pip3/python -m pip 的 install 包名不是
            # 写目标（落 site-packages 在仓外），且动词捕获组在 2>&1 的 &
            # 处截断会产出「2>」幻影——包管理器形态整组跳过；coreutils
            # install 保留捕获（反向用例钉死，防收口过宽）
            continue
        toks = [t for t in rest.split() if not t.startswith("-")]
        if not toks:
            continue
        if name in ("mv", "cp", "install"):
            if len(toks) >= 2:
                targets.add(toks[-1])
        else:
            targets.update(toks)
    # v1.90.1（107）：-i 从可选改必须——sed 只有无 -i（原地写）才是写向量；
    # 只读 sed -n 的地址/文件名曾被当写目标（×3 标本：'742,748p' 解析成文件名）。
    for m in re.finditer(r'(?:^|[;|&\s])sed\s+(?:-[^\s]*i[^\s]*\s+)+(?:-[^\s]*\s+)*([^;|&\n]+)', dq):
        toks = [t for t in m.group(1).split() if not t.startswith("-")]
        if toks:
            targets.add(toks[-1])
    for m in re.finditer(r'\bof=([^\s;|&]+)', dq):
        targets.add(m.group(1))
    # 批193+194（公网 issue#2 P0-2 + 遗留1/2）：PowerShell 写动词全表
    # 两阶段提取：先匹配命名路径参数（-Path/-LiteralPath/-FilePath/-Destination/-Target），
    # 无则取位置参数（跳过已知非路径参数值 -ItemType/-Value/-InputObject 等）。
    # v2.8.2 一阶段正则的 -ItemType Directory 被当位置目标的标本根治。
    _PS_WRITE = (
        r'(?:^|[;|&\s])(Set-Content|Out-File|New-Item|Add-Content|'
        r'Copy-Item|Move-Item|Remove-Item|Rename-Item|Tee-Object|Clear-Content)'
    )
    # 阶段一：命名参数（-Path xxx / -FilePath xxx / -Destination xxx / -Target xxx）
    for m in re.finditer(
            _PS_WRITE +
            r'[^;|&\n]*?\s(?:-Path|-LiteralPath|-FilePath|-Destination|-Target)\s+([^\s;|&-]+)',
            dq, re.I):
        t = m.group(2).strip('\'"')
        if t and not t.startswith("-"):
            targets.add(t)
    # 阶段二：位置参数兜底（跳过已知非路径命名参数的值）
    _PS_NONPATH_FLAGS = r'(?:-[^\s]+\s+[^\s-]+\s+)*'  # 贪心吃 flag+value 对
    for m in re.finditer(
            _PS_WRITE + r'\s+' + _PS_NONPATH_FLAGS + r'([^\s;|&-]+)',
            dq, re.I):
        t = m.group(2).strip('\'"')
        if t and not t.startswith("-"):
            # Copy-Item/Move-Item 的第二个位置参数是目标（第一个是源）
            if m.group(1).lower() in ("copy-item", "move-item"):
                # 找第二个非 flag token
                rest = dq[m.end(2):].strip()
                toks = [x for x in rest.split() if not x.startswith("-")]
                if toks:
                    targets.add(toks[0].strip('\'"'))  # t 是源，第一个后续 token 是目标
                else:
                    targets.add(t)  # 只有源无目标=原地操作（罕见，保守收）
            else:
                targets.add(t)
    return targets


def extract_write_targets(cmd, project_dir):
    """Bash 高置信度写目标，返回绝对路径（v1.29 旁路收口；v1.30 cd 链跟踪）。

    只认高置信形态，不确定一律漏过——fail-open 防误拦测试命令（2> 不收：
    stderr 类误拦代价高于漏拦；/dev/null 豁免）。cd 链跟踪（病例 2026-09-03
    首例活体误拦）：`cd sub && cat > f` 的相对目标曾被解析到项目根——cd 后续
    段的相对目标按链上目录解析；cd 目标含变量（$）则后续相对目标放弃（fail-open）。
    批253 A5：段切分引号感知（_split_segments）——引号串里的 &&/||/; 不再切段，
    段内引号保持完整，shlex 词元化才能按「引号内不参与」判。
    """
    out, seen = [], set()
    cwd = None
    cwd_known = True
    for seg in _split_segments(_strip_heredoc_bodies(cmd)):
        seg = seg.strip()
        m = re.match(r"^cd\s+([^\s;&|]+)", seg)
        if m:
            d = m.group(1).strip('\'"')
            if d.startswith("$") or d == "-":
                cwd_known = False
            else:
                cwd = d if os.path.isabs(d) else os.path.join(cwd or project_dir, d)
            continue
        for t in _seg_write_targets(seg):
            t = t.strip('\'"')
            if (not t or t.startswith("$") or t in ("/dev/null", "/dev/stdout", "/dev/stderr")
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


def path_matches(path_rel, patterns, exact_files):
    p = path_rel.strip("/")
    for e in exact_files:
        e = e.strip().strip('"').strip("/")
        if not e:
            continue
        if p == e or p.endswith("/" + e) or e.endswith("/" + p):
            return True
    for pat in patterns:
        pat = pat.strip().strip("/")
        if not pat:
            continue
        if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(p, pat + "/*"):
            return True
        # src/** 也直接匹配 src 自身路径前缀下的所有深度
        if pat.endswith("/**") and (p == pat[:-3] or p.startswith(pat[:-3] + "/")):
            return True
    return False


def is_exempt(fp_rel, fp_abs):
    if ".regress/" in fp_rel or fp_rel.startswith(".regress"):
        return True
    if fp_rel.endswith("AGENTS.md") or "regress-guard" in fp_abs:
        return True
    # 批190（公网 issue#1②）：ZCode 自动记忆目录——跨会话治理资产，与被
    # 保护的插件配置面（~/.zcode/hooks|skills|plugins 等）不同族。项目
    # forbidden 常含 ~/.zcode/** 罩配置面，误伤会话记忆写入。
    _mem = os.path.expanduser("~/.zcode/cli/memories")
    if path_within(fp_abs, _mem):  # 批191：盘符大小写归一比较
        return True
    return False


# ─── 批251：任务边界只管产品代码 ──────────────────────────────────────
# 标本（2026-12-01 只读取证）：真仓 T 的 PR 合并后、清扫作业树前，agent 把走查截图
# 挪进主仓被 git 忽略的取证目录——同一动作反复开 3–15 分钟 bypass 窗，5–7 次。
# 被 git 忽略的路径本来就不进库，不是任何清单该声明的东西，也不是越界。只挂在
# 「没有任何清单认领这个路径」的分支上：被清单声明的文件保护不变。
# 下列路径不算本地产物——它们是代码、依赖与配置（真仓 T 里 config/live-media.local.env
# 就是真实的直播参数，虽然也被忽略）。
NOT_LOCAL_PARTS = frozenset({".git", "node_modules", "vendor", "vendors", "third_party",
                             "third-party", "external"})
GIT_SAY_TIMEOUT = 3


def local_artifacts_enabled(project_dir):
    """config.boundary.local_artifacts 显式为 false 才关闭（默认开）。"""
    b = _load_config(project_dir).get("boundary")
    return not (isinstance(b, dict) and b.get("local_artifacts") is False)


def _git_says(root, rel, *args):
    """git 对一个路径的判定（exit 0 = 是）。git 不在、超时、异常一律 None。"""
    try:
        r = subprocess.run(["git", "-C", root, *args, "--", rel],
                           capture_output=True, timeout=GIT_SAY_TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return r.returncode == 0


def classify_target(fp_abs, roots):
    """写目标的类别 → (类别, 相对所在根的路径, 所在根)。只读，只在拦或豁的那一刻调用。

    已跟踪=git 的索引里有；否则被忽略=git 的忽略规则认；存在=未跟踪；不存在=新文件；
    所有根之外=项目外。判不出给「未知」——调用方按不豁免处理，行为同没有这一段。
    """
    try:
        real = os.path.realpath(fp_abs)
        for root in roots:
            rroot = os.path.realpath(root)
            if not path_within(real, rroot):
                continue
            rel = os.path.relpath(real, rroot).replace(os.sep, "/")
            tracked = _git_says(root, rel, "ls-files", "--error-unmatch")
            if tracked:
                return "已跟踪", rel, root
            ignored = _git_says(root, rel, "check-ignore", "-q")
            if ignored:
                return "被忽略", rel, root
            if tracked is None or ignored is None:
                return "未知", rel, root  # git 不在或超时：类别不下结论
            return ("未跟踪" if os.path.lexists(real) else "新文件"), rel, root
        return "项目外", os.path.normpath(fp_abs).replace(os.sep, "/"), ""
    except Exception:
        return "未知", "", ""


def _is_local_artifact(kind, rel):
    """被忽略才算本地产物，且路径里没有代码/依赖目录、文件名不是 env。"""
    if kind != "被忽略" or not rel:
        return False
    parts = rel.split("/")
    name = parts[-1].lower()
    return (not any(p in NOT_LOCAL_PARTS for p in parts)
            and not name.startswith(".env") and not name.endswith(".env"))


def _journal(project_dir, kind, **fields):
    """批251：拦截与豁免入地层。best-effort——地层是增强，写不成绝不改变判决。"""
    try:
        from journal import journal_append
        journal_append(kind, start_dir=project_dir, **fields)
    except Exception:
        pass


def _trace_block(project_dir, roots, fp_rel, fp_abs, cls, tool, active):
    """拦截入地层一行：类别 + 目标类别（问 git，所以只在拦的那一刻）。"""
    kind, rel, _root = classify_target(fp_abs, roots)
    _journal(project_dir, "boundary_blocked", cls=cls, target=rel or fp_rel,
             tkind=kind, tool=tool, active=active)


def _escape_valve_open():
    """崩溃路径逃生阀前置检查（批135，顾问前置条件）：

    赦免判定只读 env+config，不碰载荷解析——任何 fail-closed 分支先过这里，
    确保「守卫坏了」不会变成「连 bypass 都救不回来的死锁」。
    """
    try:
        project_dir = find_project_dir()
        if project_dir and (config_disables_boundary(project_dir)
                            or any(bypass_active(root) for root in
                                   collect_project_dirs(project_dir))):
            return True  # 批233：赦免与 main 同走多层并集——父层 bypass 也救得回
    except Exception:
        pass
    return False


def _fail_closed(reason):
    """fail-closed（批135）：载荷契约破坏/内部异常一律拦。

    旧行为：非 dict 载荷 AttributeError / 未捕获异常 → traceback → exit 1 →
    宿主按「非阻断错误」放行 = 编辑静默穿界。AGENT-HOOKS deny-means-deny 同律：
    状态未知时 deny。畸形 JSON 同样拦（stdin 来自宿主，畸形=宿主契约破坏，
    必须响亮失败——静默 fail-open 是看不见的治理退化）。
    """
    if _escape_valve_open():
        sys.exit(0)
    try:
        _journal(find_project_dir() or "", "boundary_blocked", cls="fail_closed",
                 reason=str(reason)[:200])
    except Exception:
        pass
    try:
        print(
            f"REGRESS-GUARD: ⛔ 边界守卫 fail-closed\n"
            f"  {reason}\n\n"
            f"  守卫无法判定状态时按「拦」处理——这是设计不是故障\n"
            f"  （静默放行=看不见的越界）。\n"
            f"  · 修复/排查后重试\n"
            f"  · 确要临时越过 → /regress-bypass <分钟>（限时赦免，赦后记债）\n"
            f"  · 项目级关闭 → .regress/config.json 设 boundary_enforced: false",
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
        _fail_closed("载荷不是合法 JSON（宿主契约破坏）")
    if not isinstance(data, dict):
        _fail_closed("载荷不是 JSON 对象（非 dict 形态）")

    # 批166（dsh 桥）：工具名规范化（内部分支按 CC 大小写匹配——dsh 小写
    # 名不规范化则全线漏判=假阴性放行）
    # 批225（issue#8）：补 absorb_session 第五接线点——docs/dsh-support.md
    # 五钩子契约对齐（rbe/pre_commit/risk/fail 之外 boundary 缺席=CC 桥
    # 无 env 路径跨会话检查 fail-open）
    try:
        from host_env import (absorb_session, canonicalize_tool_names,
                              materialize_tool_input)
        absorb_session(data)
        canonicalize_tool_names(data)
        materialize_tool_input(data)
    except ImportError:
        pass

    tool = data.get("tool_name", "")
    if tool not in ("Edit", "Write", "ApplyPatch", "Bash"):
        sys.exit(0)
    ti = data.get("tool_input", {})
    if not isinstance(ti, dict):
        _fail_closed("tool_input 不是 JSON 对象")
    project_dir = find_project_dir()
    if project_dir is None:
        sys.exit(0)
    if tool == "Bash":
        # v1.29 旁路收口：Bash 写目标走与 Edit 相同的边界判定（v1.30：cd 链跟踪防误拦）
        fps = extract_write_targets(str(ti.get("command") or ""), project_dir)
        if not fps:
            sys.exit(0)
    else:
        fp = str(ti.get("file_path") or ti.get("path") or "")
        if not fp:
            sys.exit(0)
        fps = [fp]
    via = "（Bash 写目标）" if tool == "Bash" else ""

    if config_disables_boundary(project_dir):
        sys.exit(0)

    # ─── 0. 赦免权（统一逃生口）：bypass 有效期内放行一切编辑 ───
    # v1.93：双层/worktree 根并集——bypass 任一层生效即赦；forbidden/include/清单并集
    roots = collect_project_dirs(project_dir) or [project_dir]
    if any(bypass_active(root) for root in roots):
        sys.exit(0)

    forb = sorted({g for root in roots for g in forbidden_globs(root)})
    stand_include = sorted({g for root in roots for g in boundary_include(root)})  # v1.34 常设白名单
    my_sid = (os.environ.get("CLAUDE_SESSION_ID")
              or os.environ.get("ZCODE_SESSION_ID") or "")
    manifests, seen_mf = [], set()
    for root in roots:  # v1.93：各根活跃清单并集（同文件去重）
        for mf in active_manifests(root):
            if mf not in seen_mf:
                seen_mf.add(mf)
                manifests.append(mf)
    boundaries = []
    for mf in manifests:
        patterns, exact, mid, status, approved_at = parse_boundary(mf)
        if (patterns or exact) and status not in ("done", "completed", "cancelled"):
            boundaries.append((mf, patterns, exact, mid, status, approved_at))
    if not boundaries and not forb:
        sys.exit(0)  # 无边界信息，fail-open（含无活跃清单——设计语义）

    for fp in fps:
        fp_abs = os.path.abspath(
            fp if os.path.isabs(fp) else os.path.join(project_dir, fp))
        # v1.93：相对路径候选=各 .regress 根各一份（worktree 目标对 worktree 根
        # 去 work/ 前缀后与清单 pattern 同形；主仓候选保留全前缀语义不变）。
        rels = []
        for root in roots:
            try:
                rel = os.path.relpath(fp_abs, root).replace(os.sep, "/")
            except ValueError:
                rel = fp_abs.replace(os.sep, "/")
            if rel.startswith("../"):
                rel = os.path.normpath(fp_abs).replace(os.sep, "/")
            if rel not in rels:
                rels.append(rel)
        fp_rel = rels[0]
        if any(is_exempt(rel, fp_abs) for rel in rels):
            continue

        # ─── 1. 项目级禁改区：与任务无关，任何状态都拦 ───
        if forb and any(path_matches(rel, forb, []) for rel in rels):
            _trace_block(project_dir, roots, fp_rel, fp_abs, cls="forbidden", tool=tool,
                         active=len(boundaries))
            print(
                f"REGRESS-GUARD: ⛔ 项目禁改区\n"
                f"  {fp_rel}{via}\n"
                f"  命中 .regress/config.json 的 boundary.forbidden（冻结区/遗留区）。\n\n"
                f"  禁改区与任务边界无关——它保护的是「不该再被碰」的代码。\n"
                f"  · 确有必要 → /regress-bypass <分钟>（限时赦免，赦后记债）\n"
                f"  · 冻结已解除 → 从 config 的 forbidden 列表移除（留痕于 git）",
                file=sys.stderr,
            )
            sys.exit(2)

        # ─── 1.5 常设白名单（v1.34）：config boundary.include——装机类机级
        #      路径的合法出口。forbidden 先于 include（deny 优先于 allow）。
        if stand_include and any(path_matches(rel, stand_include, []) for rel in rels):
            continue

        matched = [(mf, mid, status, appr, _manifest_session(mf))
                   for mf, patterns, exact, mid, status, appr in boundaries
                   if any(path_matches(rel, patterns, exact) for rel in rels)]
        # ─── 1.6 跨会话编辑守卫（v1.34，标本5 活体编辑竞态）：文件在他会话
        #      活跃清单边界内——冲突只在集成态现形，编辑时就对焦比提交后
        #      回滚便宜。无戳清单不受影响（共享语义）。
        if my_sid:
            # v1.109 批161：租约过期的他会话清单不再拦编辑（收回跨会话保护）——
            # 死会话占边界的出口从「人工重盖戳」前移为「到期自动可动」；
            # 无 lease 块=旧语义不变（back-compat）
            # 批225（issue#8）：身份判等=payload 锚定集合（{payload}∪{env}，
            # relay 退出守卫判等——DSH 多会话踩踏标本）；无载荷语境回退
            # env∪新鲜 relay 并集（冲突不弃 env）；语义真源 docs/会话身份语义.md
            try:
                from session_relay import my_sids
                my_ids = my_sids(project_dir,
                                 payload_sid=(data.get("session_id") or None))
            except ImportError:
                my_ids = {my_sid}
            foreign = [m for m in matched
                       if m[4] and m[4] not in my_ids
                       and not _manifest_lease_expired(m[0])]
            own = [m for m in matched if not m[4] or m[4] in my_ids]
            if foreign:
                f_ids = ", ".join(f"{mid or os.path.basename(mf)}（{sid[:8]}…）"
                                  for mf, mid, _, _, sid in foreign[:3])
                both = "（你的清单也声明了此文件——双方都计划了它，真冲突）" if own else ""
                _trace_block(project_dir, roots, fp_rel, fp_abs, cls="cross_session", tool=tool,
                             active=len(boundaries))
                print(
                    f"REGRESS-GUARD: 🔀 跨会话作业中\n"
                    f"  {fp_rel}{via}\n"
                    f"  在他会话的活跃清单边界内：{f_ids}{both}\n\n"
                    f"  多会话的冲突只在集成点现形——现在对焦比事后回滚便宜。\n"
                    f"  · 哨兵视图看全局归属：python3 hooks/scripts/lib/sentinel.py\n"
                    f"  · 与该会话串行作业，或让人类仲裁文件归属\n"
                    f"  · 该会话已死？租约过期即自动可收回（v1.109）；未过期可"
                    f"重盖 session+lease 戳接管后再动此文件\n"
                    f"  · 确要并行抢改 → /regress-bypass <分钟>（限时赦免，赦后记债）",
                    file=sys.stderr,
                )
                sys.exit(2)
        if any(editable(status, appr) for _, _, status, appr, _ in matched):
            continue  # 已批准（status 翻转 或 approved.at 产物直通）
        if matched:
            blocked_hits = [(mf, mid) for mf, mid, status, _, _ in matched
                            if status == "blocked"]
            if blocked_hits:
                # 命中受阻清单：受阻是合法的停止状态，编辑被拦直到解阻
                mf0, mid0 = blocked_hits[0]
                with open(mf0, encoding="utf-8") as f:
                    content = f.read()
                reason = block_value(content, "blocked", "reason") if "---" in content else ""
                need = block_value(content, "blocked", "need") if "---" in content else ""
                ids = ", ".join(mid or os.path.basename(mf) for mf, mid in blocked_hits[:3])
                extra = ""
                planning_ids = [mid or os.path.basename(mf)
                                for mf, mid, status, _, _ in matched if status == "planning"]
                if planning_ids:
                    extra = f"\n  （另有待批准清单：{', '.join(planning_ids[:3])}）"
                _trace_block(project_dir, roots, fp_rel, fp_abs, cls="task_blocked", tool=tool,
                             active=len(boundaries))
                print(
                    f"REGRESS-GUARD: 🛑 任务受阻\n"
                    f"  {fp_rel}{via}\n"
                    f"  在受阻清单（{ids}）的边界内——受阻是合法停止，不是绕过的理由。\n\n"
                    f"  阻塞：{reason or '（读清单 blocked 块）'}\n"
                    f"  需要人类：{need or '（读清单 blocked.need）'}\n\n"
                    f"  · 把 need 转达给人类——这是受阻的出口，不是继续硬磨\n"
                    f"  · 阻塞解除 → python3 {APPROVE_SCRIPT} <清单> --unblock 后恢复编辑\n"
                    f"  · 认为不该受阻 → 在回复中说明理由，经人类同意后解阻"
                    f"{extra}",
                    file=sys.stderr,
                )
                sys.exit(2)
            # 只命中待批准（planning）清单：计划审批的机器强制——批准前拦编辑
            ids = ", ".join(mid or os.path.basename(mf)
                            for mf, mid, _, _, _ in matched[:3])
            _trace_block(project_dir, roots, fp_rel, fp_abs, cls="planning", tool=tool,
                         active=len(boundaries))
            print(
                f"REGRESS-GUARD: ⏸ 计划待批准\n"
                f"  {fp_rel}{via}\n"
                f"  在清单（{ids}）的边界内，但该计划尚未获得人类批准（status: planning）。\n\n"
                f"  批准前只读探索，不动手——这是方向错误的最后低价纠偏点。\n"
                f"  · 人类回复「批准/开始/ok」→ python3 {APPROVE_SCRIPT} <清单> 完成转写\n"
                f"    （status→in-progress + approved 落产物 + 漂移检查 + 入地层）\n"
                f"  · 人类也可直接编辑清单填 approved.at（产物直通），守卫视同已批准\n"
                f"  · 计划需修改 → /regress-plan 继续对话完善（保持 planning）\n"
                f"  · 你认为不该等批准 → 在回复中说明理由，请人类显式批准",
                file=sys.stderr,
            )
            sys.exit(2)

        # ─── 2. 兜底：没有任何清单认领这个路径 ───────────────────────────
        tkind, trel, _troot = classify_target(fp_abs, roots)
        target = trel or fp_rel
        if (tkind == "被忽略" and local_artifacts_enabled(project_dir)
                and _is_local_artifact(tkind, trel)):
            # 批251：被 git 忽略的本地产物不进任务边界——它们本来就不进库
            _journal(project_dir, "boundary_exempt", rule="ignored", target=target,
                     tool=tool, active=len(boundaries))
            continue
        if not boundaries:
            # 批251：配了禁改区的项目在单与单之间。判决不变——提交门禁对无清单的提交
            # 照常放行，这里是唯一挡着无单可改的那道；但把话说对：旧文案列着一个空的
            # 清单名单，三条路没有一条对得上（真仓 T 的人类明令删杂物被拦后开窗）
            _journal(project_dir, "boundary_blocked", cls="no_manifest", target=target,
                     tkind=tkind, tool=tool, active=0)
            print(
                f"REGRESS-GUARD: 🚧 当前无活跃清单\n"
                f"  {fp_rel}{via}\n"
                f"  这个项目配了禁改区——单与单之间，已跟踪文件与新文件要先立单。\n\n"
                f"  被忽略的本地产物不受此限（v2.8.48）；没配禁改区的项目此刻是放行的。\n"
                f"  1. 新任务 → /regress-plan（小改动 /regress-quick）\n"
                f"  2. 上一单的返修 → python3 {APPROVE_SCRIPT} <清单> --reopen --reason \"…\"\n"
                f"  3. 未跟踪杂物常要清 → .regress/config.json 的 boundary.include 加目录\n\n"
                f"  需要临时绕过：/regress-bypass <分钟>",
                file=sys.stderr,
            )
            sys.exit(2)
        ids = ", ".join(b[3] or os.path.basename(b[0]) for b in boundaries[:3])
        _journal(project_dir, "boundary_blocked", cls="out_of_boundary", target=target,
                 tkind=tkind, tool=tool, active=len(boundaries))
        print(
            f"REGRESS-GUARD: 🚧 开发边界拦截\n"
            f"  {fp_rel}{via}\n"
            f"  不在任何活跃清单（{ids}）的边界内。\n\n"
            f"  边界 = 计划的物理化：越界动作在发生前被拦截，而不是烧完 token 后被提醒。\n"
            f"  三条路（选一）：\n"
            f"  1. 这确实是本任务需要的 → /regress-track 把它回写 actual_changes"
            f"（边界随之扩展，扩界留痕）\n"
            f"  2. 这属于另一个任务 → 先收尾当前清单（status: done 解除边界），再开新清单\n"
            f"  3. 误锁 → .regress/config.json 设 \"boundary_enforced\": false 项目级关闭\n\n"
            f"  需要临时绕过：/regress-bypass <分钟>",
            file=sys.stderr,
        )
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        # 全局兜底（批135，照 pre_commit_guard P0-1a 形态）：未捕获异常→拦
        _fail_closed(f"内部异常 {type(e).__name__}: {e}")
