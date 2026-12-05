#!/usr/bin/env python3
"""门禁与提示登记表（v2.8.35，批238）——信号账本的地基。

每条提交拦截原因在这里登记四件事：类别、拦什么、逃生口、标本。契约测试
（tests/test_gate_registry.py）双向对账：代码里出现的 reason 字面量必须在
表里，表里的每一条必须还活在代码里——登记表与代码谁也不许先走。

背景（2026-11-24 实测）：提交门禁登记了 27 种拦截原因，全机 16 个有拦截
记录的治理层里只有 21 种开过火，6 种任何一层都没开过火，历史里出现过的
原因至今全在代码里。没有读数就没有衰减——登记表让「有哪些信号在响」先可见。

类别决定退役期（衰减律按它决定谁能休眠，本模块只立类别不做动作）：
  safety   实质与安全（测试红、脆弱点复验失败、密钥、held-out 退化……）：
           退役期 0，永不休眠
  form     形式与契约（清单缺件、提交信息格式……）：默认 180 天
  hygiene  卫生（未跟踪文件归属……）：默认 180 天

「标本」一栏按各条拦截话术里的版本号与批号转写，没有逐条回溯到原始病例
提交——够用来找逃生口，不够当考古引用。
"""
import json
import os
import re

CLASSES = ("safety", "form", "hygiene")
DEFAULT_RETIRE_DAYS = {"safety": 0, "form": 180, "hygiene": 180}
# 衰减律（v2.8.36 批239）能动的范围：只有形式与卫生类规则可以休眠。
DEMOTABLE_CLASSES = ("form", "hygiene")
# 永不静音的入口提示：它们是安全网，常响也得响。配置 signals.always_show 只能加不能减。
PINNED_HINTS = ("scout_escalate", "correction", "heavy_task")


def signals_cfg(regress_dir):
    """config.json 的 signals 节（dict）。读不到或坏了返回空 dict——衰减律按
    默认值走，而默认的门禁休眠是影子模式，所以配置坏了等于不动作。"""
    try:
        with open(os.path.join(regress_dir, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f).get("signals")
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def decay_enabled(regress_dir):
    """衰减律总开关：config signals.decay=off 或环境变量 RG_SIGNAL_DECAY=off 关。
    关掉后门禁休眠与提示静音都不判定，行为与衰减律出现之前相同。"""
    if os.environ.get("RG_SIGNAL_DECAY", "").lower() in ("off", "0", "false"):
        return False
    return str(signals_cfg(regress_dir).get("decay", "on")).lower() not in ("off", "0", "false")

# 提示号 → (识别子串, 一句话说明)。识别子串取提醒正文里不变的片段——
# 提醒文案的其余部分会随版本改写，这一个是契约面。
HINTS = {
    "scout_escalate": ("卡死检测", "无信息催促达到阈值，要求外发 scout 换路线"),
    "correction": ("用户在纠正方向", "检测到纠正词，提醒先向顾问求证方向再动手"),
    "dup_submit": ("这条需求和上一条完全相同", "短间隔内重复提交同一条输入"),
    "short_requirement": ("需求描述较短", "含变更动词但描述过短"),
    "ambig": ("需求含模糊词", "输入含模糊词，提醒 AI 会先解析歧义"),
    "plan_intent": ("计划性需求", "计划类词形，提醒先立清单等批准"),
    "change_request": ("检测到变更需求", "变更动词，提醒会先走计划逻辑"),
    "heavy_task": ("重任务检测", "发布/开源/公网类任务且当前无活跃清单"),
}
UNREGISTERED = "unregistered"

_REASON_RE = re.compile(r'reason="([a-z_]+)"')
_COMMIT_BLOCK_WINDOW = 6   # record( 调用跨行：reason 写在 commit_blocked 的下一两行


def _g(klass, what, escape, specimen):
    return {"klass": klass, "what": what, "escape": escape,
            "specimen": specimen, "retire_days": DEFAULT_RETIRE_DAYS[klass]}


GATES = {
    # ── safety：实质与安全，永不休眠 ──────────────────────────────
    "test_failed": _g("safety", "门禁实跑测试未通过",
                      "修到绿再提交；确属环境或权限问题走受阻（plan_approve --block）",
                      "门禁自诞生起的本体规则"),
    "fragile_verify_failed": _g("safety", "清单里已挂牌的脆弱点，verify 命令此刻复跑失败",
                                "先按 rescue 自救再重试；确不处理转 flagged 并写明原因",
                                "脆弱点门禁（PHILOSOPHY §3 证据律）"),
    "fragile_point_open": _g("safety", "清单里还有脆弱点没锁死就出门",
                             "跑 verify 转 locked，或显式 flagged 写明知悉原因",
                             "公理一：未挂牌的脆弱点不许出门"),
    "heldout_regression": _g("safety", "held-out 冻结期望退化（过变不过）",
                             "修复行为；确属期望应演进则 scripts/heldout_gate.py --refreeze 留痕",
                             "v1.90.0 批106，稳定性条件 1"),
    "heldout_refreeze_needed": _g("safety", "held-out 场景束摘要变了（有人改了场景）",
                                  "显式 --refreeze（journal 留痕）；RG_HELDOUT=off 临时跳过",
                                  "v1.90.0 批106，Goodhart 锁"),
    "secret_leak": _g("safety", "staged 新增行疑似密钥",
                      "真密钥先撤销轮换；文档示例串加 config supply_chain.allowlist",
                      "v1.42 供应链层"),
    "deps_vulnerable": _g("safety", "依赖存在 high/critical 已知漏洞",
                          "升级，或豁免有据后写进 config",
                          "v1.42 供应链层"),
    "cross_session_clash": _g("safety", "staged 文件落在别的会话的活跃清单边界内",
                              "与该会话串行作业，或请人仲裁归属；对方已死则收尾其清单或重盖 session 戳",
                              "v1.34 会话作用域"),
    "no_test_runner": _g("safety", "找不到测试运行器，门禁无从验起",
                         ".regress/config.json 的 test_runner.cmd 显式声明测试命令",
                         "v2.8.28 批231：话术不再指向手动置 done"),
    "runner_no_result": _g("safety", "运行器跑完但没产出任何用例结果（0 通过 0 失败）",
                           "先查隔离库、构建、磁盘——不是用例失败，不要改测试；"
                           "确是 runner 配置问题修 test_runner.cmd",
                           "批253 A3：通途 2026-12-01，0/0/0 旧话术「修复失败用例」误导改测试"),
    "partial_stage_drift": _g("form", "同一文件既有暂存内容又有未暂存改动（测试跑工作树、提交的是暂存区）",
                              "先 stash 或 add 掉再提交——让被测内容与提交内容一致",
                              "批253 A4：测试对象与提交对象不一致的验证缺口"),
    # ── form：形式与契约 ─────────────────────────────────────────
    "compound_stage_commit": _g("form", "同一条命令串里既暂存又提交",
                                "暂存、git status、提交分三次独立调用",
                                "077/088 标本：重试丢暂存"),
    "message_no_manifest_ref": _g("form", "提交信息里没有归因清单号",
                                  "信息里嵌入清单 ID 全称或括号缩写",
                                  "077 反谎报配套"),
    "message_angle_bracket": _g("form", "提交信息含尖括号",
                                "改用「路径」或（路径）形态",
                                "运营实证：尖括号路径被当重定向目标"),
    "message_count_mismatch": _g("form", "信息行尾套件计数与门禁实测不符",
                                 "改成实测数，或去掉行尾计数",
                                 "077 反谎报闸"),
    "message_no_count_claim": _g("form", "M/L 清单的提交信息缺行尾套件计数",
                                 "行尾加「；N/N」",
                                 "077 反谎报闸"),
    "finish_missing": _g("form", "清单缺 rollback，或缺触发的自审键（计划外/调试残留）",
                         "补 rollback 一行；通读 diff 后填 self_review 对应键",
                         "v1.41 能力断言与自审"),
    "scan_missing": _g("form", "M/L 清单缺全貌三行（entry/test/card）",
                       "frontmatter scan 三行补齐",
                       "v1.40 规则A"),
    "acceptance_missing": _g("form", "M/L 清单缺验收标准节，或没有可认出的判据行",
                             "加「## 验收标准」节，每行 When/则/验 三件齐",
                             "v1.55 验收入环"),
    "acceptance_open": _g("form", "验收行没勾",
                          "逐行跑（验：命令），通过后行内加 ✅",
                          "v1.55 验收入环"),
    "deepcheck_missing": _g("form", "M/L 清单缺深查节，或答案是占位",
                            "三反问各写一行实答",
                            "v1.93.0 深查在场性"),
    "card_stale": _g("form", "模块结构变了而模块卡没动",
                     "更新 .regress/product-arch.md 对应卡并随同提交；纯脚手架在 scan 写 card_sync: false",
                     "v1.40 规则B：028 卡片 8 天未回写"),
    "docgate_missing": _g("form", "定稿类文档缺交付判据四件套",
                          "补验证节与差异收敛节等必需件",
                          "v1.92.6 文档治理层"),
    "blast_radius_no_manifest": _g("form", "影响面横跨单元但没有活跃清单",
                                   "开 M 档清单，或把提交拆成单单元",
                                   "v1.101.0 批148 影响面层"),
    "blast_radius_tier_floor": _g("form", "影响面跨单元，但归因清单档位低于 M",
                                  "升档，或拆分提交",
                                  "v1.101.0 批148 影响面层"),
    "blast_radius_scope_missing": _g("form", "清单缺 impact_scope 声明",
                                     "frontmatter 加 impact_scope",
                                     "v1.101.0 批148 影响面层"),
    "blast_radius_scope_mismatch": _g("form", "impact_scope 没覆盖门禁检出的单元",
                                      "补声明，或拆分提交",
                                      "v1.101.0 批148 影响面层"),
    "done_with_skips": _g("form", "M/L 盖章 done 但套件里有 skipped",
                          "修掉 skip，或 config test_runner.allow_skips 显式承认",
                          "v1.95.0 跳过语义"),
    "manifest_yaml_invalid": _g(
        "form", "活跃清单的 frontmatter 不是合法 YAML（装了 PyYAML 的机器才判得出）",
        "按报出的行列修清单那一行——纯量的续行要比它的键缩进得更深",
        "批246：批245 的清单续行与键齐平，静默退兜底把复验命令截坏"),
    "plan_not_approved": _g("form", "开闸后的中大型代码单没有批准或临行记录就提交",
                            "人类已确认：plan_approve.py <清单> --note；"
                            "预授权+预审无异议：同命令加 --provisional --advisor；"
                            "派单没给批准命令就留卡点等领航",
                            "批255：12-05 摸排 70 张可查清单 58 张未走计划流程，文字约定挡不住"),
    "size_no_justification": _g("form", "单次暂存非文档行数超 size_gate.block_lines 且清单无 split_justification",
                                "先拆单；确实不可再拆在清单 frontmatter 顶层写 split_justification 后再提交",
                                "批255：超 900 行的单高级意见率 44%（12-05 摸排）"),
    # ── hygiene：卫生 ─────────────────────────────────────────────
    "untracked_files": _g("hygiene", "有未跟踪文件没在清单里归属",
                          "/regress-track 回写进清单留痕，或确认不该入库后处理掉",
                          "F3 逐文件单列纪律"),
}


def gate_meta(reason):
    """某条拦截原因的登记项。未登记的返回 unknown 类——读数端照常显示，
    契约测试负责把它判红。"""
    meta = GATES.get(str(reason or ""))
    if meta:
        return dict(meta)
    return {"klass": "unknown", "what": "（未登记）", "escape": "",
            "specimen": "", "retire_days": 0}


def hint_id_for(reminder_text):
    """提醒正文 → 提示号。对不上返回 None，调用方记 UNREGISTERED。"""
    text = str(reminder_text or "")
    for hid, (marker, _desc) in HINTS.items():
        if marker in text:
            return hid
    return None


def block_reasons_in_source(scripts_dir=None):
    """扫提交门禁源码里「挂在 commit_blocked 事件上」的 reason 字面量。

    record( 调用跨行时 reason 写在事件名的下一两行，所以按行窗口判归属：
    reason 行的上下各 _COMMIT_BLOCK_WINDOW 行里出现 commit_blocked 才算。
    不读文件内容以外的任何东西——纯静态，给契约测试用。
    """
    if scripts_dir is None:
        scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    found = set()
    try:
        names = sorted(os.listdir(scripts_dir))
    except OSError:
        return found
    for name in names:
        if not name.endswith(".py"):
            continue
        try:
            with open(os.path.join(scripts_dir, name), encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines):
            for m in _REASON_RE.finditer(line):
                lo = max(0, i - _COMMIT_BLOCK_WINDOW)
                window = "\n".join(lines[lo:i + _COMMIT_BLOCK_WINDOW + 1])
                if "commit_blocked" in window:
                    found.add(m.group(1))
    return found
