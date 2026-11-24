#!/usr/bin/env python3
"""UserPromptSubmit hook：用户提交输入时自动检测需求特征。

不阻断（exit 0），通过 additionalContext 注入提醒：
  - 需求太短（<20字）→ 提醒先解析
  - 含模糊词 → 提醒歧义检测
  - 像"改/加/修"类变更 → 提醒先 /regress-plan
  - 重复提交（和上一条一样）→ 提醒可能重复
  - 每条提醒记一次命中与展示（v2.8.35 批238：信号账本——只记数，不记文本）

这是"需求进来时的第一道关口"。
"""
import sys
import os
import json
import re
import tempfile
import time

# 考古地层（公理三）：用户纠正是最稀缺的化石（"自信地错"的唯一信号）
_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)
from host_env import ensure_utf8_stdio  # noqa: E402
try:
    from journal import journal_append
except ImportError:  # lib 缺失时地层降级关闭
    def journal_append(*a, **k):
        return False


# 模糊词模式（触发歧义检测提醒）
AMBIGUOUS_PATTERNS = [
    r'(大概|差不多|那种|类似的|好像|应该|可能)',
    r'(全部|所有|都)',
    r'(优化|改进|完善|调整)',
    r'(那个|这个|之前|上次)',
    r'(弄一下|搞一下|处理一下|看看)',
]

# 变更类动词（触发 plan 提醒）
CHANGE_VERBS = r'(改|加|修|删|重构|新增|去掉|替换|迁移)'

# 计划性需求词形（批170：计划模式纪律平替——批准是边界钥匙）
PLAN_INTENT_RE = re.compile(
    r'计划|方案|设计|架构|规划|怎么[做办]|如何(实现|设计|做)|实施步[骤]|技术选型')

# 最小需求长度
MIN_REQUIREMENT_LEN = 15

# v2.8.36 批239：模糊词、计划性、变更三类提示只看「用户自己的那句话」，且分析类
# 请求与可行性提问不发。标本（2026-11-24 同一会话）：4 条需求 4 次触发「需求含
# 模糊词」，其中 3 次把写总结、做反思、问可行性判成了计划性需求——提醒正文里的
# 高频词（都/应该/可能/这个/之前）与粘贴材料里的词都被当成了用户在下指令。
# 长输入多是「一句话 + 粘贴的材料」或「材料 + 一句话」，头尾都留着，中段不算。
MATERIAL_CHARS = 600
_OWN_HEAD_CHARS, _OWN_TAIL_CHARS = 80, 120
_ANALYSIS_RE = re.compile(
    r"提炼|总结|汇总|对比|比较|评估|评审|审查|分析|反思|解释|说明|翻译|润色|改写|"
    r"归纳|概括|评价|梳理|回顾|研读|解读|看看|看一下")
# 硬改动动词：与分析词同时出现时改动优先——「总结改动点，然后新增一节文档」是指令
_HARD_CHANGE_RE = re.compile(
    r"修改|改成|改掉|改为|改动|重写|新增|增加|添加|加上|删掉|删除|删去|重构|去掉|"
    r"替换|迁移|实现|修复|创建|生成|接入|移植|合并|拆分|重命名")
_FEASIBILITY_RE = re.compile(r"能否|能不能|可否|可不可以|是否可以|可不可能|有没有可能")


def _own_words(clean):
    """用户自己的话：短输入整句；长输入取头尾两段。"""
    if len(clean) < MATERIAL_CHARS:
        return clean
    return clean[:_OWN_HEAD_CHARS] + " " + clean[-_OWN_TAIL_CHARS:]


def _is_readonly_request(clean):
    """读与分析类输入：可行性提问（以问号收尾），或含分析动词且没有硬改动动词。
    这类输入不产生返工风险，模糊词与计划纪律的提醒只是噪声。"""
    own = _own_words(clean).strip()
    if own.endswith(("?", "？")) and _FEASIBILITY_RE.search(own):
        return True
    return bool(_ANALYSIS_RE.search(own)) and not _HARD_CHANGE_RE.search(own)


def _session_tag():
    """会话标签（批234）：钩子进程带会话 env 时有值；没有则空串（退回按项目共用）。"""
    import hashlib
    sid = (os.environ.get("CLAUDE_SESSION_ID")
           or os.environ.get("ZCODE_SESSION_ID") or "")
    return hashlib.md5(sid.encode()).hexdigest()[:8] if sid else ""


def _state_path():
    """状态文件路径——按项目隔离（避免跨项目污染重复检测）；有会话号时再按会话
    隔离（批234：同项目多会话共用一份状态，A 会话的输入会被当成 B 会话的
    「上一条」——重复提交提醒与卡死计数都串台）。"""
    import hashlib
    project_dir = (
        os.environ.get("ZCODE_PROJECT_DIR")
        or os.environ.get("CLAUDE_PROJECT_DIR")
        or os.getcwd()
    )
    key = hashlib.md5(project_dir.encode()).hexdigest()[:8]
    return os.path.join(tempfile.gettempdir(),
                        f"regress-guard-last-prompt-{key}{_tag_suffix()}.txt")


def _tag_suffix():
    tag = _session_tag()
    return f"-{tag}" if tag else ""


def load_last_prompt():
    """读取本项目上一条用户输入（检测重复提交）。"""
    try:
        with open(_state_path(), encoding="utf-8") as f:
            return f.read().strip()
    except (IOError, OSError):
        return ""


def save_prompt(text):
    """保存当前输入（供下次比对）。同时写全局接力文件（v1.32.3）：
    stop_notify 经它读最后输入——按项目哈希隔离在钩子进程间目录解析漂移时会
    读空导致推送永远静默（2026-09-05 三报沉默根因），全局单文件最后写入者生效。
    v1.32.4：空文本也如实写入（推送决策已与文本解耦，空值让占位标题生效）。"""
    try:
        # 批191：encoding="utf-8"——用户 prompt 原文（中文/emoji），cp936
        # 默认编码下 UnicodeEncodeError 不属 OSError 系会穿透 except
        with open(_state_path(), "w", encoding="utf-8") as f:
            f.write(text[:500])
        with open(os.path.join(tempfile.gettempdir(),
                               "regress-guard-last-prompt.global.txt"), "w",
                  encoding="utf-8") as f:
            f.write(text[:500])
    except (IOError, OSError):
        pass


# ── 卡死自动触发（"自己爬出来"的最后一环）──
# 用户连续无信息催促 = 当前路线无进展的信号。第 2 次即注入 scout 升级指令。

PROD_THRESHOLD = 2
# 批234：催促是相对进展而言的。「继续」也是用户对已完成一轮的放行语（2026-09-03、
# 2026-11-23、2026-11-24 三次误报同一类）。上一条输入距今超过这个间隔，说明上一轮
# 跑了很久（或用户离开了很久）——这条「继续」按放行处理、不计数；只有紧接着上一条
# 输入的才算催促。代价：慢节奏的真卡死要多催一次才升级。
PROD_RAPID_GAP_S = 600
# 批234：重复提交提醒的间隔上限——同上，紧接着上一条输入才算「重复发送」。
DUP_RAPID_GAP_S = 120

# 授权 / 委派语：带实际指令，不是空催促（v1.29 起豁免；批234 由短语清单改为覆盖面
# 更广的一条正则——清单式豁免每遇到一种新说法就漏一次）
AUTONOMY_RE = re.compile(
    r"自决策|自决|自主|你决定|你来定|你定|自己定|看着办|自行|自动做|直接做|放手"
    r"|全权|不用问|别问|交给你|拿主意|随便")


def _prod_count_path():
    return _state_path().replace("last-prompt", "prod-count")

def _prod_state():
    """(计数, 上一条输入的时间戳)。读不到或旧格式（裸整数）返回 0 时间戳——
    时间戳未知时不做间隔判断，按催促处理（旧语义）。"""
    try:
        parts = open(_prod_count_path(), encoding="utf-8").read().strip().split("|")
        n = int(parts[0] or 0)
        ts = float(parts[1]) if len(parts) > 1 and parts[1] else 0.0
        return n, ts
    except (IOError, OSError, ValueError):
        return 0, 0.0

def _norm_prompt(text):
    return re.sub(r"[\s，。！？,.!?]", "", text).lower()


def _is_continue_word(text):
    """继续类短语（措辞判据）：归一化后 ≤12 字符、以继续类词开头、不含授权语。"""
    t = _norm_prompt(text)
    return (bool(t) and len(t) <= 12 and not AUTONOMY_RE.search(t)
            and t.startswith(("继续", "接着", "go", "ok", "加油", "搞起", "弄完")))


def is_content_free_prod(text):
    """无信息催促：继续类短语，且紧接着上一条输入（间隔 < PROD_RAPID_GAP_S，或
    上一条输入的时间未知）。"""
    if not _is_continue_word(text):
        return False
    _n, last_ts = _prod_state()
    if last_ts and time.time() - last_ts >= PROD_RAPID_GAP_S:
        return False  # 距上一条输入已久：放行语，不是催促
    return True

def bump_prod_count(is_prod):
    """催促计数：prod 则 +1 并返回新值；实质输入则清零并返回 0。

    批234：文件同时记这条输入的时间戳（「计数|时间戳」）——间隔判据的数据源。"""
    path = _prod_count_path()
    n, _ts = _prod_state()
    n = n + 1 if is_prod else 0
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{n}|{time.time():.3f}")
    except (IOError, OSError):
        pass
    return n

def _scout_fire_path():
    return _state_path().replace("last-prompt", "scout-fires")

def _bump_scout_fires(reset=False):
    path = _scout_fire_path()
    try:
        n = int(open(path, encoding="utf-8").read().strip() or 0)
    except (IOError, ValueError):
        n = 0
    n = 0 if reset else n + 1
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(n))
    except (IOError, OSError):
        pass
    return n

def scout_escalation_reminder(n):
    base = (
        f"🚨 卡死检测：用户已第 {n} 次无信息催促——当前路线大概率无进展。"
        f"立即行动：调用 mcp__advisor__consult，参数 mode=\"scout\"、"
        f"question=<当前核心问题一句话>、context=<已试方案与结果摘要>，"
        f"由带实时搜索的顾问调查后给出新方案，按其意见调整路线后再继续。"
        f"（顾问工具不可用则自行判断并标注「未获第二意见」；"
        f"禁止不改方法地重复原路线）"
    )
    fires = _bump_scout_fires()
    if fires >= 2:
        base += (
            f"\n⚠️ 升级：scout 意见已第 {fires} 轮仍未破局——上下文可能已耗尽。"
            f"先运行 /handoff 生成会话交接（含顾问意见与当前状态），"
            f"建议用户新开会话读交接文件后继续，而不是在本会话继续堆上下文。"
        )
    return base


# ── 纠错检测（"自信地错"的唯一信号）──
# 流畅地走错方向不产生工具失败、不触发卡死计数，只有用户的纠正能暴露。
# 负向后顾排除"报错了/出错了/崩错了"等描述性用法（那是工具报错，不是纠正）。
CORRECTION_RE = re.compile(
    r"(?<![报出崩闪])错了|不对|不是这样|理解错|方向错|搞反了|弄反了|又错|wrong"
)

# ── 硬约束检测（v1.94.0，122：约束语式只埋点不提醒）──
# "发布到公网之前一定要人类审查、作者署名要对"这类红线只活在对话里，
# 机械上不可见（0158a98b 标本：授权与红线全靠 AI 自觉写 decisions.md）。
# 方向词共现做粗防泛化：单独"必须努力"式自述不埋，约束指向动作/产物才埋。
CONSTRAINT_RE = re.compile(r"一定|必须|不许|不能|只能|禁止|绝不|红线")
CONSTRAINT_DIRECTION_RE = re.compile(
    r"你|发布|推送|提交|开源|公网|作者|删除|执行|审查|写|改"
)

# ── 重任务检测（v1.94.0，122：f77a+0158a98b 两标本=钩子在场清单缺席）──
# 发布/开源类任务风险集中（不可逆+外发），M/L 档的验收+深查纪律全部
# 空转——一行提醒把"要不要开清单"摆到台面，不拦。
HEAVY_TASK_RE = re.compile(r"发布|开源|推送|公网|删.{0,6}历史|重建仓|推到.{0,6}上")


# ── 批237（评审 P1-6）：入口化石的去噪与打码 ──
# 定时任务每轮提交同一份 prompt，约束语式每次都命中：全机 1765 条 user_constraint
# 里 678 条是三条模板的重复（本工作区 97 条里 84 条）。同会话同文本只记一次。
# 摘录里再加一道打码：这些 prompt 常带生产机地址，而地层随仓库走。
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_CONSTRAINT_DEDUPE_SCAN = 400   # 只查地层尾部（长寿地层 O(cap)）


def _mask_addresses(text):
    """约束与纠正摘录里的 IPv4 字样换成占位——地址对提醒文本没有诊断价值。
    只打码摘录；失败签名、命令头一类化石不动（那里的地址有诊断价值）。"""
    return _IPV4_RE.sub("<addr>", text)


def _constraint_already_journaled(excerpt):
    """同会话同文本的 user_constraint 已在地层尾部。只去重、不合并、不改写
    （地层 append-only，去重发生在写入之前）。会话号取不到时不做去重——
    宁可多记，不吞真人的红线。"""
    sid = (os.environ.get("CLAUDE_SESSION_ID")
           or os.environ.get("ZCODE_SESSION_ID") or "")
    if not sid:
        return False
    try:
        import journal
        project_dir = journal._find_project_dir()  # 与 journal_append 同源上溯
        if not project_dir:
            return False
        return any(e.get("kind") == "user_constraint" and e.get("session") == sid
                   and e.get("excerpt") == excerpt
                   for e in journal.load_journal(project_dir)[-_CONSTRAINT_DEDUPE_SCAN:])
    except Exception:
        return False


def correction_reminder(text):
    """检测到用户纠正 → 注入"先向顾问求证方向，再动手"。"""
    m = CORRECTION_RE.search(text)
    if not m:
        return None
    return (
        f"🔁 用户在纠正方向（检测到「{m.group(0)}」）——之前的方案可能\"自信地错\"："
        f"这类错误没有失败信号，只有用户能察觉。先别急着按字面小修，"
        f"调用 mcp__advisor__consult，把【用户纠正原文＋你刚才的方案与理由＋"
        f"关键代码位置】原样发给顾问，判断是方向性错误（推倒重来）还是细节偏差"
        f"（局部修正），判断清楚再动手。"
        f"（顾问工具不可用则自行判断并标注「未获第二意见」）"
    )


def _project_has_regress():
    """本项目（或祖先目录）是否接入治理（有 .regress）——3.5 档门控。"""
    d = (os.environ.get("ZCODE_PROJECT_DIR")
         or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    for _ in range(10):
        if os.path.isdir(os.path.join(d, ".regress")):
            return True
        parent = os.path.dirname(d)
        if parent == d:
            return False
        d = parent
    return False


def analyze_prompt(text):
    """分析用户输入，返回需要注入的提醒列表。"""
    if not text:
        return []

    # 去掉命令前缀
    clean = re.sub(r'^/\S+\s*', '', text).strip()
    reminders = []
    prev_ts = _prod_state()[1]  # 上一条输入的时间（第 0 步会把它覆盖成本条的）

    # 0. 卡死自动触发（最高优先级，先于一切提醒）
    if is_content_free_prod(clean):
        n = bump_prod_count(True)
        if n >= PROD_THRESHOLD:
            reminders.append(scout_escalation_reminder(n))
            bump_prod_count(False)  # 触发后重置，再积 2 次才重触（防每条催促都刷）
            save_prompt(clean)
            return reminders  # 卡死信号独占注入，避免与其他提醒混杂
    else:
        bump_prod_count(False)  # 实质输入 → 清零
        _bump_scout_fires(reset=True)  # 实质进展也重置 scout 未破局计数

    # 0.5 纠错检测（"自信地错"不产生失败信号，用户纠正词是唯一探测器）
    cr = correction_reminder(clean)
    if cr:
        reminders.append(cr)
        journal_append("user_correction", excerpt=_mask_addresses(clean[:200]))  # 纠正化石入地层

    # 0.6 硬约束埋点（v1.94.0，122）：约束语式+方向词共现 → user_constraint
    # 化石（红线机械可见）。不注入提醒——约束已在用户原话里，AI 天然可见；
    # 埋点为的是 Stop 侧"红线落盘"提醒和 /regress-learn 考古有据可挖。
    if (CONSTRAINT_RE.search(clean) and CONSTRAINT_DIRECTION_RE.search(clean)):
        excerpt = _mask_addresses(clean[:200])
        if not _constraint_already_journaled(excerpt):
            journal_append("user_constraint", excerpt=excerpt)

    # 1. 重复提交检测——批234：只在紧接着上一条输入时提醒。「模型慢导致的重复
    #    发送」是秒级到分钟级的事；隔了很久再说同一句话是有意的（长轮次之后的
    #    连续「继续」是放行），此时说「AI 已经在处理了」会让它真的不动。继续类
    #    短语不在此列——它归卡死计数管。
    last = load_last_prompt()
    if (last and clean == last and prev_ts
            and time.time() - prev_ts < DUP_RAPID_GAP_S
            and not _is_continue_word(clean)):
        reminders.append(
            "⚠️ 这条需求和上一条完全相同——如果是在等待 AI 响应，"
            "可能是模型慢导致的重复发送。AI 已经在处理了。"
        )

    # 2. 需求太短
    if len(clean) < MIN_REQUIREMENT_LEN and re.search(CHANGE_VERBS, clean):
        reminders.append(
            f"💡 需求描述较短（{len(clean)}字）。"
            f"建议先 /regress-plan 让 AI 解析需求、补全上下文后再动手。"
        )

    # 3. 模糊词检测（批239：只看用户自己的话；分析与提问类输入不发）
    found_ambiguous = []
    _own = _own_words(clean)
    _readonly = _is_readonly_request(clean)
    for pattern in AMBIGUOUS_PATTERNS:
        m = re.search(pattern, _own)
        if m:
            found_ambiguous.append(m.group(0))
    if found_ambiguous and not _readonly:
        reminders.append(
            f"💡 需求含模糊词（{', '.join(set(found_ambiguous))}）——"
            f"AI 会先解析歧义、做假设、只问关键分歧。"
            f"如果你有明确预期，建议直接说出来能减少返工。"
        )

    # 3.5 计划性需求 → 计划模式纪律平替提醒（批170）：dsh 等无原生计划模式
    #     的宿主，治理本质（计划先于实施+人类批准是边界钥匙）由此提醒面复刻
    #     ——ZCode 侧同样受益（原生计划模式的纪律前移到入口）。只对接入
    #     项目（有 .regress）提醒，闲聊词形不刷屏。
    if (PLAN_INTENT_RE.search(_own) and "/regress-" not in text
            and not _readonly and _project_has_regress()):
        reminders.append(
            "🧭 计划性需求——先立清单等批准（计划模式纪律）：AI 应先出计划清单"
            "（/regress-plan 语义：需求复述+边界+验收判据），你批准（回复「批准」"
            "或清单填 approved.at）后边界守卫才解锁实施——未批准不动码，批准是"
            "边界钥匙。"
        )

    # 4. 变更类需求 → 提醒 plan（4.5 重任务共用 .regress 探测，故门条件并联
    #    HEAVY_TASK_RE——"把这个项目开源"不含变更动词，纯 CHANGE_VERBS 门会漏）
    if ((re.search(CHANGE_VERBS, clean) and len(clean) >= MIN_REQUIREMENT_LEN)
            or HEAVY_TASK_RE.search(clean)):
        # 检查是否有 .regress/
        project_dir = (
            os.environ.get("ZCODE_PROJECT_DIR")
            or os.environ.get("CLAUDE_PROJECT_DIR")
            or os.getcwd()
        )
        # 向上查找
        has_regress = False
        search_dir = project_dir
        for _ in range(10):
            if os.path.isdir(os.path.join(search_dir, ".regress")):
                has_regress = True
                break
            parent = os.path.dirname(search_dir)
            if parent == search_dir:
                break
            search_dir = parent

        if (has_regress and "/regress-" not in text
                and re.search(CHANGE_VERBS, _own)
                and len(clean) >= MIN_REQUIREMENT_LEN and not _readonly):
            reminders.append(
                "📋 检测到变更需求——AI 会先解析需求+分析改动点（/regress-plan 逻辑），"
                "不需要你手动触发。"
            )

        # 4.5 重任务无清单提醒（v1.94.0，122）：发布/开源类任务+无活跃清单 →
        # 一行建议开 M 档（验收+深查纪律恰是这类任务的止血位）。同会话只提
        # 一次（tmp 冷却），不刷屏。
        if has_regress and "/regress-" not in text and HEAVY_TASK_RE.search(clean):
            if not _active_manifests(project_dir, limit=1) and not _heavy_reminded():
                reminders.append(
                    "🚀 重任务检测（发布/开源/公网类）且当前无活跃清单——此类任务"
                    "不可逆+外发，建议开 M 档清单（验收 EARS 行+深查节会拦"
                    "「只读头部就下判定」和「自信错判」；0158a98b 标本实证）。"
                    "不需要则忽略本行。"
                )
                _mark_heavy_reminded()

    save_prompt(clean)
    return reminders


def _heavy_task_state_path():
    """重任务提醒冷却文件——按会话隔离，存在即已提醒过。"""
    session = (
        os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("ZCODE_SESSION_ID")
        or "default"
    )
    return os.path.join(
        tempfile.gettempdir(), f"regress-guard-heavy-reminded-{session}.flag")


def _heavy_reminded():
    try:
        open(_heavy_task_state_path(), encoding="utf-8").read()
        return True
    except (IOError, OSError):
        return False


def _mark_heavy_reminded():
    try:
        with open(_heavy_task_state_path(), "w", encoding="utf-8") as f:
            f.write("1")
    except (IOError, OSError):
        pass




def _active_manifests(project_dir, limit=3):
    """活跃清单行（v1.80，069）：id+status+tier+边界文件数——治理上下文前置。"""
    import glob
    lines = []
    try:
        for path in sorted(glob.glob(
                os.path.join(project_dir, ".regress", "manifests", "*.md"))):
            try:
                with open(path, encoding="utf-8") as f:
                    head = f.read(4000)
            except OSError:
                continue
            m = re.search(r"^status:\s*(\S+)", head, re.M)
            if not m or m.group(1) not in ("planning", "in-progress"):
                continue
            mid = re.search(r"^id:\s*(\S+)", head, re.M)
            tier = re.search(r"^tier:\s*(\S+)", head, re.M)
            n_files = len(re.findall(r"^\s*-\s*id:\s*F\d+", head, re.M))
            lines.append(f"📋 {mid.group(1) if mid else path}（{m.group(1)}"
                         f"{',' + tier.group(1) if tier else ''}，"
                         f"边界 {n_files} 文件）")
            if len(lines) >= limit:
                break
    except Exception:
        pass
    return lines


def _rule_recall_line(project_dir, prompt_text):
    """规律召回 TOP-1（v1.80）：match 现成地板 min_shared=3 兜噪声，
    再要求 top hits>=3 才出（顾问缓解：假阳性高就退边界单行）。
    v1.88.2（101）量测位：命中即落 note rule_recall_fired——哨兵巡检二
    watch 的"rule_recall 首次开火"从此有通道（此前结构性盲：不写任何事件）。"""
    try:
        from rules_ledger import match
        hits = match(project_dir, prompt_text[:200], top=1)
        if hits:
            top = hits[0]
            if (top.get("hits") or 0) >= 3:
                sig = str(top.get("sig") or "")[:60]
                try:
                    from history import record
                    record(os.path.join(project_dir, ".regress"), "note",
                           note="rule_recall_fired", sig=sig,
                           hits=top.get("hits"))
                except Exception:
                    pass  # 量测位永不破坏钩子（101 FP2）
                return [f"📚 相似规律：{'🔬 ' if top.get('lifecycle') == 'shadow' else ''}"
                        f"{sig}（hits {top['hits']}——开工前看一眼历史教训）"]
    except Exception:
        pass
    return []


def _find_regress_dir(start):
    """从会话项目目录向上找最近一层 .regress（接入治理的判据）。找不到返回 None。"""
    d = start
    for _ in range(10):
        cand = os.path.join(d, ".regress")
        if os.path.isdir(cand):
            return cand
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return None


_VERDICT_REPLY_RE = re.compile(
    r"^\s*(?:待决\s*)?#?\s*(\d{1,6})?\s*[:：]?\s*(有用|误报|忽略)"
    r"(?:\s*(?:待决\s*)?#?\s*(\d{1,6}))?\s*[了吧啊。.!！~]*\s*$")
_SENSORY_REPLY_RES = (
    re.compile(r"^\s*([Vv]\w+)\s*(不通过|没通过|不过|通过)\s*[。.!！]*\s*$"),
    re.compile(r"^\s*(不通过|没通过|不过|通过)\s*[:：]?\s*([Vv]\w+)\s*[。.!！]*\s*$"),
)
_REPLY_TTL_S = 30 * 60      # 不带号回一个词：只在最近一条这么新时才结
_SENSORY_PASS = ("通过",)


def _project_aliases(project_dir):
    """待决台账里记的项目名可能取自本目录，也可能取自带着 .regress 的祖先目录
    （嵌套布局下门禁的推送用后者）。把祖先链上每一层的目录名与配置名都算上。"""
    names = set()
    d = project_dir
    for _ in range(10):
        names.add(os.path.basename(os.path.abspath(d)))
        try:
            from notify import load_conf
            cfg_name = load_conf(d).get("name")
            if cfg_name:
                names.add(str(cfg_name))
        except Exception:
            pass
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    names.discard("")
    return names


def _verdict_reply(m, pid_text, project_dir):
    """裁决词回流。带号：那条记录无论有没有被请求都结（事后申诉通道）；
    不带号：只结本项目最近一条被请求的，且必须还在时限内——隔了很久再回一个词，
    人心里想的可能是另一条。"""
    from pending import _load, newest_requested_open, resolve
    zh = {"有用": "useful", "误报": "fp", "忽略": "ignored"}
    outcome = zh[m.group(2)]
    adds, resolves = _load()
    pid = int(pid_text) if pid_text else None
    if pid:
        pid = int(pid)
        rec = adds.get(pid)
        if not rec:
            return f"待决#{pid} 不存在——没有改动任何记录。"
        if pid in resolves:
            done = resolves[pid].get("outcome")
            return (f"待决#{pid} 已经结过了（结局：{done}）——没有改动。"
                    "要改判请带号重新回复，以最后一次为准。" if done in zh.values() else
                    f"待决#{pid} 已经过期或自动闭环（结局：{done}）——没有改动。")
        resolve(pid, outcome, via="reply")
        return (f"✅ 裁决已回流：待决#{pid} → {m.group(2)}"
                f"（[{rec.get('event', '?')}] {str(rec.get('title', ''))[:48]}）。"
                "台账已记，误报率下次统计时更新。")
    rec = newest_requested_open(_project_aliases(project_dir), within_s=_REPLY_TTL_S)
    if rec:
        resolve(rec["id"], outcome, via="reply")
        return (f"✅ 裁决已回流：待决#{rec['id']} → {m.group(2)}"
                f"（[{rec.get('event', '?')}] {str(rec.get('title', ''))[:48]}）——"
                "没带号，结的是本项目最近一条被请求的裁决。")
    adds, _r = _load()
    recent = [e for k, e in sorted(adds.items())
              if k not in resolves and e.get("project") in _project_aliases(project_dir)
              and e.get("requested") is True][-3:]
    tail = "；".join(f"#{e['id']} {str(e.get('title', ''))[:24]}" for e in reversed(recent)) \
        or "没有待裁决的记录"
    return (f"没有带待决号，而本项目最近一条被请求的裁决已超过 30 分钟（或没有待决）——"
            f"没有改动。要结哪一条请带上号，例如「{m.group(2)} #12」。"
            f"本项目还在等的：{tail}")


def _sensory_reply(vid, word, project_dir):
    """感官读数入档：找进行中的清单里编号相同的脆弱点，落带结果的 human_check 化石。"""
    result = "pass" if word in _SENSORY_PASS else "fail"
    regress_dir = _find_regress_dir(project_dir)
    if not regress_dir:
        return "本项目没有接入治理（没有 .regress），感官读数没有地方入档。"
    import glob
    hit = None
    for path in sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md"))):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                head = f.read(12000)
        except OSError:
            continue
        fm = head.split("\n---", 1)[0]
        mid = re.search(r"^id:\s*(\S+)", fm, re.M)
        status = re.search(r"^status:\s*(\S+)", fm, re.M)
        if not mid or not status or status.group(1) not in ("in-progress", "verifying", "blocked"):
            continue
        if re.search(rf"^- id:\s*{re.escape(vid)}\s*$", fm, re.M):
            hit = (mid.group(1), path)
    if not hit:
        return (f"没有找到进行中的清单里有脆弱点 {vid}——感官读数没有入档。"
                "确认编号后重发，例如「V3 通过」。")
    journal_append("human_check", manifest_id=hit[0], vid=vid, result=result)
    if result == "pass":
        return (f"✅ 感官终验已入档：{hit[0]} 的 {vid} 通过（human_check 化石已落地层）。"
                f"下一步：把这条脆弱点标成 locked（verify 写 human_check:{vid}），"
                "门禁核验的是这条读数，不复跑感官。")
    return (f"❌ 感官终验已入档：{hit[0]} 的 {vid} 不通过——这是一条待修缺陷。"
            "不要把这条脆弱点标 locked；修完再请人看一次。")


def _human_channel_reply(text):
    """返回给会话的回执文本；不是回复词返回 None。只认整句。"""
    clean = re.sub(r'^/\S+\s*', '', str(text or "")).strip()
    m = _VERDICT_REPLY_RE.match(clean)
    if m:
        # 号在前（「#12 误报」）或号在后（「误报 #12」）都认
        return _verdict_reply(m, m.group(1) or m.group(3), os.environ.get("ZCODE_PROJECT_DIR")
                              or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    for rx in _SENSORY_REPLY_RES:
        m = rx.match(clean)
        if m:
            vid, word = (m.group(1), m.group(2)) if rx.pattern.startswith(r"^\s*([Vv]") \
                else (m.group(2), m.group(1))
            return _sensory_reply(vid.upper(), word, os.environ.get("ZCODE_PROJECT_DIR")
                                  or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    return None


def _record_hint_signals(prompt_text, reminders, shown_ids=None):
    """提示计数账本（v2.8.35 批238）。一次输入记一行：输入数加一，每条命中的
    提示命中加一，真的返回给会话了的展示再加一。只记提示号与计数，输入文本
    一个字都不落盘（长短层只用来分层）。

    没有提示也要记——否则「这条提示多久响一次」没有分母。
    对不上登记表的提醒记 UNREGISTERED，契约测试负责判红。
    shown_ids 为 None 表示全部展示了。"""
    pd = (os.environ.get("ZCODE_PROJECT_DIR")
          or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    regress_dir = _find_regress_dir(pd)
    if not regress_dir:
        return False
    from gate_registry import UNREGISTERED, hint_id_for
    from signal_ledger import record_prompt
    ids = [hint_id_for(r) or UNREGISTERED for r in reminders]
    return record_prompt(regress_dir, ids, prompt_text, shown_ids=shown_ids)


def _apply_hint_decay(project_dir, reminders):
    """提示静音（v2.8.36 批239，衰减律的入口侧）。常响的提示不再返回给会话，
    但照常计数。返回 (返回给会话的提醒, 它们的提示号集合, 状态变化)。
    没接入治理、判定失败，一律照常展示。"""
    regress_dir = _find_regress_dir(project_dir)
    if not regress_dir or not reminders:
        return reminders, None, []
    from gate_registry import hint_id_for
    from signal_ledger import decay_step
    ids = [hint_id_for(r) for r in reminders]
    muted, transitions = decay_step(regress_dir, ids)
    for t in transitions:
        try:
            journal_append(t["kind"], hint=t["hint"], mode=t["mode"], n=t["n"],
                           would=t["would"], lower_bound=t["lower_bound"],
                           upper_bound=t["upper_bound"])
        except Exception:
            pass
    shown = [r for r, h in zip(reminders, ids) if h not in muted]
    shown_ids = {h for r, h in zip(reminders, ids) if h not in muted}
    return shown, shown_ids, transitions


def main():
    ensure_utf8_stdio()  # 批191：cp936 流垫片（emoji/中文输出根治）
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if not raw:
        sys.exit(0)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        sys.exit(0)

    # 会话中继（v1.34 会话作用域）：本钩子进程带会话 env（Bash 工具进程不带——
    # agent 侧无法自证身份），每轮把「当前在本项目说话的会话」落中继文件，
    # 供 plan_approve 盖 session 戳。早于 "/" 命令早退：命令轮也是本会话的轮。
    try:
        from session_relay import write_relay
        write_relay(os.environ.get("ZCODE_PROJECT_DIR")
                    or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    except Exception:
        pass

    # UserPromptSubmit 的 match value 是 prompt 文本
    prompt_text = ""
    if isinstance(data, dict):
        prompt_text = data.get("prompt", data.get("text", data.get("message", "")))
        if not prompt_text:
            # 可能直接是字符串
            prompt_text = str(data)

    if not isinstance(prompt_text, str):
        prompt_text = str(prompt_text)

    # 跳过命令自身（/regress-xxx）
    if prompt_text.strip().startswith("/"):
        sys.exit(0)

    # 跳过系统消息
    if "<task-" in prompt_text or "<system" in prompt_text:
        sys.exit(0)

    # v2.8.38 批241：人的输入通道——回复词回流（裁决词、感官读数）。推送一直在教
    # 「处理后回有用或误报」，此前没有任何东西接住这句话。只认整句，句中的词不算。
    try:
        receipt = _human_channel_reply(prompt_text)
    except Exception:
        receipt = None    # 通道是增强：回流失败不影响后面的入口检查
    if receipt:
        print(json.dumps({"additionalContext": receipt}, ensure_ascii=False))
        sys.exit(0)

    reminders = analyze_prompt(prompt_text)
    pd = (os.environ.get("ZCODE_PROJECT_DIR")
          or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    gov_lines = []
    if os.environ.get("RG_PROMPT_CONTEXT", "").lower() not in ("off", "0", "false"):
        # v1.80（069）治理上下文前置：活跃清单边界+规律召回——防线从拦截点前移到开工前
        gov_lines = _active_manifests(pd) + _rule_recall_line(pd, prompt_text)
    # v2.8.36 批239：常响的提示静音。判定失败照常展示。
    shown, shown_ids = reminders, None
    if reminders:
        try:
            shown, shown_ids, _transitions = _apply_hint_decay(pd, reminders)
        except Exception:
            shown, shown_ids = reminders, None
    parts = []
    if gov_lines:
        parts.append("【regress-guard 治理上下文】\n" + "\n".join(f"  {ln}" for ln in gov_lines))
    if shown:
        parts.append("【regress-guard 需求入口检查】\n" + "\n".join(f"  {r}" for r in shown))
    if parts:
        print(json.dumps({"additionalContext": "\n".join(parts)}, ensure_ascii=False))
    # v2.8.35 批238：先输出后记账。记账是增强——取锁超时、没有 .regress、账本
    # 损坏都不许影响上面已经输出的提示（顾问预审：入口是每条输入的必经点）。
    try:
        _record_hint_signals(prompt_text, reminders, shown_ids=shown_ids)
    except Exception:
        pass

    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        # 增强面兜底（批135）：入口分析崩了不许扰用户发言——干净跳过
        print(f"prompt_intercept: 入口检查异常（跳过本轮）{type(e).__name__}: {e}",
              file=sys.stderr)
        sys.exit(0)
