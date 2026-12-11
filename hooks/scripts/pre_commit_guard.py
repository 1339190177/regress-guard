#!/usr/bin/env python3
"""pre_commit_guard.py — regress-guard PreToolUse hook（跨平台纯 Python 版）。

取代 pre_commit_guard.sh。用 type:"process" 的 hook 直接调用，无需 shell。

校验顺序（短路）：
  1. stdin 解析：是否 git commit？否则 exit 0
  2. 有 .regress/？否则 exit 0
  3. bypass 有效？记日志 + exit 0
  4. 活跃清单按会话归属选择（v1.34）：mine=无戳或戳==本会话（hook env）；
     env 缺失时全部视为 mine（fail-safe 老行为）。他人清单只在本提交
     staged 撞其清单文件时拦（跨会话冲突=集成态检查），否则放行+警示——
     治 2026-09-07 标本1（被他人 in-progress 清单挡住干等）
  5. staged 文件都在清单内？否则 exit 2
  6. 自己跑测试：pass→exit0+标done / fail→exit2 / skip→降级检查status
     （5.5 V门禁：open 禁提交；5.6 证据律：locked 门禁复验 verify 命令，
       human_check: 前缀验化石存在性不复跑感官）

退出码：0=放行，2=阻断
"""
import sys
import os
import re
import json
import fnmatch
import getpass
import hashlib
import shutil as _shutil
import subprocess
import traceback
from datetime import datetime

# ─── 定位 lib 目录（兼容被 process hook 调用时的各种 CWD）─────────
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SCRIPT_DIR, "lib")
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)
from host_env import ensure_utf8_stdio  # noqa: E402

from manifest_parser import (get_all_changed_files, get_manifest_status,  # noqa: E402
                             update_frontmatter, get_fragile_points,
                             parse_frontmatter, ears_extract)
try:
    # 批246：解析问题留痕——清单的 YAML 语法错误与兜底没读到的行
    from manifest_parser import (yaml_error as _mp_yaml_error,  # noqa: E402
                                 fallback_problems as _mp_fallback_problems)
except ImportError:  # 旧 lib：按「没问题」处理
    def _mp_yaml_error(_path):
        return ""

    def _mp_fallback_problems(_path):
        return []
from git_diff_analyzer import get_staged_files, filter_files, find_untracked_changes  # noqa: E402
from test_runner import run_tests  # noqa: E402
from history import record as _history_record  # noqa: E402
try:
    # 批165：与 Edit 面边界守卫同一匹配语义——复用 boundary_guard 的单一
    # 来源实现（兄弟模块，脚本目录在 sys.path[0]）；失败降级=精确集语义
    _SELF_DIR = os.path.dirname(os.path.abspath(__file__))
    if _SELF_DIR not in sys.path:
        sys.path.insert(0, _SELF_DIR)
    from boundary_guard import (path_matches as _bg_path_matches,  # noqa: E402
                                parse_boundary as _bg_parse_boundary)
except ImportError:
    # 降级位=精确集语义（fail-safe）；None 赋值给 Callable 形参是刻意的
    # Optional 哨兵——调用侧均有 None 短路，mypy 告警定向豁免
    _bg_path_matches = None  # type: ignore[assignment]
    _bg_parse_boundary = None  # type: ignore[assignment]


def _manifest_include_pats(manifest_path):
    """清单 boundary.include 通配（批165：提交门禁纳入，语义与 Edit 面统一）。

    导入缺席/解析异常 → []（降级为既有精确集核对，fail-safe 不因增强面
    破坏提交主路径）。"""
    if _bg_parse_boundary is None:
        return []
    try:
        return _bg_parse_boundary(manifest_path)[0] or []
    except Exception:
        return []
from journal import pending_corrections as _pending_corrections  # noqa: E402


def _running_version():
    """门禁自身版本（v1.59）：044 病例——活体门禁是旧已装副本时无从查证。

    源仓布局读 plugin.json（本文件在 hooks/scripts/ 下，上三级即插件根）；
    已装布局无 plugin.json → 读 install.sh 落的 .source 戳（source_version=）。
    """
    try:
        pj = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), ".zcode-plugin", "plugin.json")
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


_RUN_ID = {"v": ""}  # 本次把关的 run 锚（v2.0.0 批162）：main 选定活跃清单后回填，
#                    来源=清单 frontmatter run: 字段（自迭代 run/哨兵派单时盖）


def record(rd, event, manifest_id="", **details):
    """一点包装（v1.59）：所有事件盖 guard_version——谁在把关，事后可查。
    v2.0.0 批162：run 锚经单一咽喉注入（record 调用点遍布全文件，改签名
    会散弹——_RUN_ID 由 main 在选定清单处回填一次，调用方零改动）。"""
    details.setdefault("guard_version", _running_version())
    if not details.get("run_id") and _RUN_ID["v"]:
        details.setdefault("run_id", _RUN_ID["v"])
    # v2.8.36 批239：衰减律的汇合点——36 处拦截全先经这里再 emit_block。休眠的
    # 规则在 on 模式下改记 commit_warned（没拦就不算拦截），并发一张放行牌给
    # 紧随其后的 emit_block；shadow 模式只加标记。判定自身任何异常都按不动作处理。
    if event == "commit_blocked" and details.get("reason"):
        # 批241：把拦截原因留给紧随其后的推送——裁决请求按登记类别分层
        try:
            _NOTIFY_STATE["reason"] = str(details["reason"])
        except Exception:
            pass
        try:
            from gate_dormancy import note_block
            if note_block(rd, str(details["reason"]), details, manifest_id):
                event = "commit_warned"
        except Exception:
            pass
    _history_record(rd, event, manifest_id, **details)


def emit_pass():
    sys.exit(0)

# blocked 推送的上下文（P1#5）：main 定位项目/清单后回填——record 只留本机痕，
# 手机才是人所在的屏。评审病例：history 6 个 blocked 事件期间 wecom 台账 0 条
_NOTIFY_STATE = {"project_dir": None, "manifest_id": ""}

# 拦截现场召回（v1.54）：拦截给"新问题的新信息"，召回附"老问题的老答案"。
# 只接高频3点——stderr 越长越被忽略（顾问），扩展留给字段数据说话
_RECALL_REASONS = ("test_failed", "fragile_verify_failed", "scan_missing")


def _recall_hint(reason_key, msg):
    """召回段（v1.54 稠密反馈：骨架库从写多读少接到失败现场）。

    只进 stderr（Agent 必读），不进手机推送（首行是给人的摘要）；
    RG_RECALL=off 一键关；任何异常静默降级——召回是增强不是依赖。
    开火记 rule_recall 事件（量测位：先计数，有没有用等字段说话）。
    """
    if reason_key not in _RECALL_REASONS or os.environ.get("RG_RECALL") == "off":
        return ""
    pd = _NOTIFY_STATE.get("project_dir")
    if not pd:
        return ""
    try:
        from rules_ledger import match
        res = match(pd, f"{reason_key} {msg[:300]}", top=3)
        if not res:
            return ""
        try:
            record(os.path.join(pd, ".regress"), "rule_recall",
                   _NOTIFY_STATE.get("manifest_id") or "?",
                   reason=reason_key, n=len(res),
                   sigs=[r["sig"][:60] for r in res])
        except Exception:
            pass
        lines = ["\n📚 相关历史规律（骨架库召回——提示不是行动，采纳前对照本次现场）："]
        lines += [f"  {i}. {'🔬 ' if r.get('lifecycle') == 'shadow' else ''}"
                  f"「{r['sig'][:70]}」 命中×{r['hits']}（最近 {r['last_hit']}）"
                  for i, r in enumerate(res, 1)]
        return "\n".join(lines)
    except Exception:
        return ""


# 验收行"已勾"标记（v1.55 验收入环）：
#   EARS 列表行 → 行尾标记（✅/已验/（过）/通过），行内散文不误判；
#   表格行 → 状态列（末列）行尾标记或含 pass/done/ok/locked/✔（短单元格低散文风险）
_ACC_END_MARKS = ("✅", "已验", "（过）", "通过")
_ACC_CELL_KEYWORDS = ("pass", "done", "ok", "locked", "✔")


def _deepcheck_state(manifest_path):
    """深查节状态（121，研判路径 B）：返回 (present, missing, empty)。

    present=「## 深查」节在场；missing=三问缺失清单（反问一·验证位错位/反问二·
    判据外推/反问三·心虚探测——匹配关键词：验证位|判据外推|心虚）；empty=答案
    占位的问（结构在场档：问行后至下一问行之间的答案文本去空白非空、非黑名单
    [待补/N/A/无/略]、非纯标点、非照抄问句——顾问裁：不设字数下限防误伤极简真答）。
    解析永不抛错（读不到=不在此处拦）。
    """
    try:
        text = open(manifest_path, encoding="utf-8").read()
    except Exception:
        return True, [], []
    m = re.search(r"^## 深查.*?(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return False, [], []
    body = m.group(0)
    KEYS = [("反问一", "验证位"), ("反问二", "判据外推"), ("反问三", "心虚")]
    missing, empty = [], []
    lines = body.splitlines()
    # 预计算三问行索引（先扫一遍，再取区间——生成器嵌套易错，121 用例期教训）
    q_idx = []
    for i, (label, kw) in enumerate(KEYS):
        idx = next((j for j, ln in enumerate(lines)
                    if (f"反问{'一二三'[i]}" in ln or kw in ln)), None)
        q_idx.append(idx)
    for i, (label, kw) in enumerate(KEYS):
        if q_idx[i] is None:
            missing.append(f"{label}·{kw}")
            continue
        nxt_candidates = [q_idx[k] for k in range(len(KEYS))
                          if q_idx[k] is not None and q_idx[k] > q_idx[i]]
        nxt = min(nxt_candidates) if nxt_candidates else len(lines)
        ans = " ".join(lines[q_idx[i]:nxt])
        # 去问句骨架（问行本身的关键词/标点）后判占位
        for junk in ("反问", "一", "二", "三", "·", "：", "—", "答", kw,
                     "错位", "探测", "外推"):
            ans = ans.replace(junk, "")
        ans = re.sub(r"[\s\W_]+", "", ans, flags=re.UNICODE)
        if not ans or ans in {"待补", "NA", "无", "略", "TODO"} or len(ans) <= 2:
            empty.append(f"{label}·{kw}")
    return True, missing, empty


def _lease_expired(parsed):
    """清单租约过期判定（v1.109 批161）：无 lease 块=不过期（存量清单旧语义
    逐位不变）；格式坏=过期（bypass_until 先例）。域逻辑单一来源 lib/lease.py。"""
    try:
        from lease import expired_from_dict
        return expired_from_dict(parsed.get("lease"))
    except Exception:
        return False


def _acceptance_state(manifest_path):
    """解析验收标准节（v1.55）：返回 (present, total, open_rows)。

    present=False = 无「## 验收标准」节；total = 认出的判据行数（0=节在但没写判据）；
    open_rows = 未勾判据行的短描述。判据行两种形态：EARS 列表行（单行
    "- When…则…（验：…）" 或两行判据+缩进（验：…）续行——先合并成逻辑行再判）
    与表格行。无（验： 的 EARS 行 = 不完整判据（v1.40 三件齐才算一条）= 未勾；
    {{占位}} 行 = 没写 = 未勾；✅ 标记放逻辑行最尾（验命令之后）。
    解析永不抛错（读不到=不在此处拦）。
    提取另有 lib/manifest_parser.ears_extract（批152 判据批准位推送侧共用，
    同族合并规则）——勾选判定是门禁私有事，不共用。
    """
    try:
        text = open(manifest_path, encoding="utf-8").read()
    except Exception:
        return True, 1, []
    m = re.search(r"^## 验收标准.*?(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return False, 0, []
    # 逻辑行合并：列表项的缩进续行拼回同一条判据
    logical, rows = [], []
    for line in m.group(0).splitlines():
        s = line.strip()
        if s.startswith("|"):
            if logical:
                rows.append(" ".join(logical))
                logical = []
            rows.append(s)
        elif s.startswith("- "):
            if logical:
                rows.append(" ".join(logical))
            logical = [s]
        elif logical and s and not s.startswith(">") and not s.startswith("#"):
            logical.append(s)
        elif logical:
            rows.append(" ".join(logical))
            logical = []
    if logical:
        rows.append(" ".join(logical))
    total, open_rows = 0, []
    for s in rows:
        is_row = "When" in s or "（验" in s or "则" in s
        if s.startswith("|"):  # 表格行（状态列看末列）
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2 or cells[0] in ("#", "—") or set(cells[0]) <= {"-", "#", ":", " "}:
                continue  # 表头/分隔行
            total += 1
            if "{{" in s:
                open_rows.append(cells[0][:40] + "（占位未填）")
                continue
            status = cells[-1]
            if not (status.endswith(_ACC_END_MARKS)
                    or any(k in status.lower() for k in _ACC_CELL_KEYWORDS)):
                open_rows.append(cells[0][:40])
        elif is_row:
            total += 1
            if "{{" in s:
                open_rows.append(s.strip("- ").split("（")[0][:40] + "（占位未填）")
            elif not ("（验：" in s and any(m in s for m in _ACC_END_MARKS)):
                # v1.73 宽松化：通过标记任意位置计勾（标记本身即人的验证声明，
                # 位置无语义——056 两次被 endswith 咬的狗粮）；缺（验：命令）
                # 仍=未勾（三件齐才算一条，防假勾）
                open_rows.append(s.strip("- ")[:40])
    return True, total, open_rows


# ─── 批253 A1/A4：静态门禁编排（正式提交与 --precheck 共用） ─────────────
# 通途 2026-12-01 实测：236 次 commit 里 98 次完整跑全套（15.5h），约 37% 跑完
# 才被拦——静态可判的不符（缺验收勾、缺 self_review 键、信息缺行尾计数）排在
# 测试之后是首因。本函数只收集不退出，调用方一次列全；静态有失败不启动测试。

def _partial_stage_drift(project_dir):
    """A4 新增：既在暂存区又在工作树未暂存改动里的文件（重叠非空 = 测试跑的
    是工作树、提交的是暂存区，两者不是同一批内容）。
    review54-2.8.50 #4：工作树面并上未跟踪清单——「暂存删除＋原地重建同名
    未跟踪文件」git diff --name-only 不报，交集曾漏（提交出去的是删除，
    测试跑的是重建后的新内容）。查不了（非 git 仓等）返回 []——不拦。"""
    try:
        st = subprocess.run(
            ["git", "-C", project_dir, "diff", "--name-only", "--cached"],
            capture_output=True, text=True, timeout=10).stdout or ""
        wt = subprocess.run(
            ["git", "-C", project_dir, "diff", "--name-only"],
            capture_output=True, text=True, timeout=10).stdout or ""
        ot = subprocess.run(
            ["git", "-C", project_dir, "ls-files", "--others",
             "--exclude-standard"],
            capture_output=True, text=True, timeout=10).stdout or ""
        return sorted(set(st.splitlines())
                      & (set(wt.splitlines()) | set(ot.splitlines())))
    except Exception:
        return []


def _static_gate(manifest, manifest_id, tier, mp_scan, project_dir, message,
                 diff_text="", staged_all=None, skip_count_claim=False):
    """静态门禁编排（A1/A4）：返回 (violations, acceptance_state)。

    violations 每项 {"reason", "record"（事件附加字段）, "message"}，按检查序：
    rollback 缺失（v1.41）→ 逃逸面 rollback 默认值失效 → self_review 触发表
    （v1.41）→ partial_stage_drift（A4）→ acceptance_missing/open（v1.55，
    批253 前移）→ deepcheck_missing（121，验收通过时才查，原依赖结构不变）→
    message_no_count_claim（105，批253 静态化前移——「信息有无行尾计数」是
    纯文本判定，不需要测试结果）。
    skip_count_claim：--precheck 传真——预检正是去拿实测数以补行尾计数的，
    标题此时没有计数是常态，不据此拦。
    acceptance_state = (present, total, open_rows)：pass 分支的通过留痕
    （acceptance_passed）仍按「验收通过」这个清单事实记录。
    """
    staged_all = staged_all if staged_all is not None else []
    violations = []

    def _add(reason, message, **fields):
        violations.append({"reason": reason, "record": fields,
                           "message": message})

    def _v_ok(val):
        val = str(val or "").strip()
        return bool(val) and "{{" not in val and val.upper() != "TODO"

    # 清单类检查以有清单为前提（--precheck 在无活跃清单的项目里与正式提交
    # 的「无清单放行」同口径——只跑 drift 与测试，不报 rollback 缺失）。
    rollback = ""
    if manifest is not None:
        # ── rollback（v1.41：能力断言+引信——写不出即不该提交）──
        rollback = str((mp_scan or {}).get("rollback") or "").strip()
        if not _v_ok(rollback):
            # commit_blocked 事件锚（gate_registry 对账）：reason="finish_missing"
            _add("finish_missing",
                 f"清单缺 rollback（v1.41：能力断言+引信——写不出即不该提交）："
                 f"<id {manifest_id}>\n\n"
                 "· 一行即可：rollback: git revert 即回滚\n"
                 "· 触及迁移/删数据/外部状态时默认失效，须写具体回滚路径"
                 "（数据怎么回/迁移怎么退）",
                 part="rollback")

    _ESCAPE_PATH = re.compile(r"migrations?/|schema|db/seed|alembic|flyway", re.I)
    _ESCAPE_SQL = re.compile(r"DROP\s+TABLE|TRUNCATE|ALTER\s+TABLE|DELETE\s+FROM", re.I)
    if ((any(_ESCAPE_PATH.search(s) for s in staged_all)
         or _ESCAPE_SQL.search(diff_text))
            and "git revert" in rollback.lower() and len(rollback) < 40):
        # commit_blocked 事件锚（gate_registry 对账）：reason="finish_missing"
        _add("finish_missing",
             f"rollback 默认值在逃逸面上失效（v1.41）：<id {manifest_id}>\n\n"
             "本次提交触及迁移/schema/破坏性 SQL——「git revert 即回滚」不够"
             "（revert 得回代码回不了数据），须写具体回滚路径：\n"
             "· 迁移怎么退（down 脚本？手工 SQL？备份恢复？）\n"
             "· 数据怎么回（备份点/可重放源？）",
             part="rollback_default_on_escape")

    # ── self_review 触发表（v1.41：不适用=键不出现即合法）──
    sr = (mp_scan or {}).get("self_review") or {}
    keys_needed = []
    if manifest is not None and (mp_scan or {}).get("actual_changes"):
        keys_needed.append("计划外")
    if (manifest is not None
            and re.search(r"console\.(?:log|debug)|debugger\b|pdb\.set_trace|breakpoint\(",
                          diff_text)
            and any(not s.replace(os.sep, "/").startswith("tests/")
                    for s in staged_all)):
        keys_needed.append("调试残留")
    missing_sr = [k for k in keys_needed if not _v_ok(sr.get(k))] \
        if manifest is not None else []
    if missing_sr:
        # commit_blocked 事件锚（gate_registry 对账）：reason="finish_missing"
        _add("finish_missing",
             f"self_review 缺键（触发表已激活，v1.41）：<id {manifest_id}>\n\n"
             f"需补：{', '.join(missing_sr)}\n"
             "· 计划外键：清单回写过计划外文件（F3）——逐个有意识看过吗？"
             "值=具体条目或「无」（查过没有）\n"
             "· 调试残留键：diff 命中调试模式（print/console.log/debugger/pdb）——"
             "值=条目或「无」\n"
             "（不适用=键不出现即合法；本清单触发了，键必须在——防空转）",
             part="self_review", keys=missing_sr)

    # ── partial_stage_drift（A4，静态、测试之前）──
    drift = _partial_stage_drift(project_dir)
    if drift:
        files_str = "\n  ".join(drift[:8])
        # commit_blocked 事件锚（gate_registry 对账）：reason="partial_stage_drift"
        _add("partial_stage_drift",
             "提交被拦：这些文件已暂存但工作树又有未暂存改动——测试跑的是"
             "工作树、提交的是暂存区；先 stash 或 add 掉再提交。\n\n"
             f"  {files_str}",
             paths=drift[:8])

    # ── 验收入环 + 深查在场性（v1.55/121；批253 从测试后前移）──
    quick = str((mp_scan or {}).get("mode") or "") == "quick"
    acc_state = (True, 1, [])
    if manifest is not None and tier in ("M", "L") and not quick:
        present, total, open_rows = _acceptance_state(manifest)
        acc_state = (present, total, open_rows)
        if not present or total == 0:
            # commit_blocked 事件锚（gate_registry 对账）：reason="acceptance_missing"
            _add("acceptance_missing",
                 f"M/L 清单缺验收标准判据（v1.55 验收入环）：<id {manifest_id}>\n\n"
                 "验收标准节缺失或没有可认出的判据行——门禁复验脆弱点、"
                 "跑全量测试，唯独没人查「需求做没做对」。\n\n"
                 "补法：清单加「## 验收标准」节，每行 EARS-lite：\n"
                 "  - When 条件，则 可观察结果（验：当场可跑命令）\n"
                 "验证过一行就在行尾加 ✅；S 档/quick 模式豁免本规则",
                 tier=tier)
        elif open_rows:
            rows = "\n  ".join(f"· {r}" for r in open_rows[:5])
            # commit_blocked 事件锚（gate_registry 对账）：reason="acceptance_open"
            _add("acceptance_open",
                 f"M/L 清单有 {len(open_rows)} 行验收未勾（v1.55 验收入环）："
                 f"<id {manifest_id}>\n\n{rows}\n\n"
                 "验收行没验证过就盖章 done = 纸面反馈。补法：逐行跑（验：命令），"
                 "通过后行内加 ✅/已验/通过（v1.73 起任意位置计勾，如"
                 "（验：命令）5/5 passed ✅）；\n"
                 "判据行本身缺（验：命令）= 不完整判据（三件齐才算一条），补全再勾",
                 n=len(open_rows), tier=tier)
        else:
            # 6.5b 深查在场性（121）：验收通过才查（原依赖结构不变）
            _dp, _dm, _de = _deepcheck_state(manifest)
            if (not _dp) or _dm or _de:
                bad = _dm + [f"{q}（答案占位）" for q in _de] \
                    or ["深查节缺失"]
                # commit_blocked 事件锚（gate_registry 对账）：reason="deepcheck_missing"
                _add("deepcheck_missing",
                     f"M/L 清单缺深查节或答案占位（v1.93.0 深查在场性）："
                     f"<id {manifest_id}>\n\n  · {'；'.join(bad)}\n\n"
                     "深查三反问每问一行实答（非 待补/N/A/无/略）：\n"
                     "  反问一·验证位错位 / 反问二·判据外推 / 反问三·心虚探测"
                     "——照抄三问原文作答即可过在场性。S 档/quick 豁免。",
                     bad=bad, tier=tier)

    # ── message_no_count_claim（105；批253 静态化：判定只看信息文本）──
    # v1.89.0（105）升硬位原语义保留：无任何 N/N=沉默通过车道才拦；
    # 中间位 N/N（作用域计数，090）只留痕不拦（pass 分支的 note 照旧）。
    msg = str(message or "").strip()
    marker = re.search(r"[；;]\s*(\d+)\s*/\s*(\d+)\s*$", msg)
    has_any_count = re.search(r"\d+\s*/\s*\d+", msg)
    if (manifest is not None and tier in ("M", "L") and not quick
            and not marker and not has_any_count
            and not msg.startswith(("Revert", "revert", "回滚"))
            and not skip_count_claim):
        # commit_blocked 事件锚（gate_registry 对账）：reason="message_no_count_claim"
        _add("message_no_count_claim",
             "提交被拦：M/L 信息缺行尾套件计数「；N/N」。\n\n"
             "行尾计数是套件计数宣称，有它才对账（077 反谎报闸）。"
             "实测数先跑预检拿（打印可直接粘贴的提交命令）：\n"
             "  python3 <插件>/hooks/scripts/pre_commit_guard.py --precheck "
             "--title \"<标题>\"\n"
             "作用域计数写中间位不受此查；S 档豁免；Revert/回滚前缀豁免。")

    return violations, acc_state


def _merge_violations(violations):
    """A1：对模型的合并话术——去重、每项限 200 字、总数限 20 项；最终仍 exit 2。"""
    seen, parts = set(), []
    for sv in violations[:20]:
        key = sv["reason"] + "|" + json.dumps(sv["record"], sort_keys=True,
                                              ensure_ascii=False, default=str)
        if key in seen:
            continue
        seen.add(key)
        msg = " ".join(str(sv["message"]).split())  # 单行化后按字截
        if len(msg) > 200:
            msg = msg[:199] + "…"
        parts.append(f"⛔ {sv['reason']}：{msg}")
    head = (f"commit 被阻断：{len(violations[:20])} 处静态不符（一次列全；"
            "测试未启动，修完再提交）。")
    return head + "\n\n" + "\n\n".join(parts)


def emit_block(msg, reason_key=""):
    # v2.8.36 批239：休眠放行——这一条规则不拦，返回而不退出，门禁继续往后走
    try:
        from gate_dormancy import consume_pass
        if consume_pass():
            return
    except Exception:
        pass
    if _NOTIFY_STATE["project_dir"] and not os.environ.get("RG_NO_NOTIFY"):
        try:
            from notify import notify as _notify
            # 批241：裁决请求按登记类别分层（安全类必问、形式与卫生类抽样）
            _gk = ""
            try:
                from gate_registry import gate_meta
                _gk = gate_meta(_NOTIFY_STATE.get("reason")).get("klass") or ""
            except Exception:
                _gk = ""
            _notify(_NOTIFY_STATE["project_dir"], "blocked",
                    f"⛔ 提交被拦 {_NOTIFY_STATE['manifest_id']}".replace("  ", " "),
                    msg.split("\n")[0][:100],
                    source_id=_NOTIFY_STATE["manifest_id"],  # v1.38：合并键/自动回流的 ref
                    gate_class=_gk)
        except Exception:
            pass  # 推送是增强不是依赖
    print(f"REGRESS-GUARD: {msg}{_recall_hint(reason_key, msg)}", file=sys.stderr)
    sys.exit(2)

def emit_warn(msg):
    print(f"REGRESS-GUARD (warning): {msg}", file=sys.stderr)
    sys.exit(0)


def is_git_commit(tool_input_str):
    """从 hook 的 stdin JSON 判断是否提交类命令。

    覆盖：git commit, git ci, npm version（会触发 commit）,
          pnpm/pnpm publish, yarn version, cz (commitizen),
          husky pre-commit 执行链。

    v1.90.1（107）载荷剥离：匹配跑在剥 heredoc 体+引号段后的文本——heredoc
    写文档（载荷含提交字样）不再触发门禁全量跑+premature done 盖章（097
    标本族根治）；提交动词本身从不在引号内（-m 参数引号不影响动词匹配）。
    """
    if not tool_input_str:
        return False
    try:
        data = json.loads(tool_input_str)
    except Exception:
        # 批135：解析异常上抛进 P0-1a 全局兜底（exit 2）——旧宽 except 吞成
        # return False = 触发判定失效即 emit_pass（fail-open：载荷契约破坏
        # 的提交命令会被当非提交放行）。畸形 JSON 属宿主契约破坏，必须响亮。
        raise
    ti = data.get("tool_input", data) if isinstance(data, dict) else {}
    cmd = ti.get("command", "") if isinstance(ti, dict) else ""
    try:
        from boundary_guard import _strip_heredoc_bodies
        cmd = _strip_heredoc_bodies(cmd)
    except ImportError:
        pass
    cmd = re.sub(r"'[^']*'", "''", cmd)
    cmd = re.sub(r'"[^"]*"', '""', cmd)
    # git commit / git ci（批135 波C：词序覆盖 `git -C <路径> commit` /
    # `git --work-tree=x commit` 变体——旧 `\bgit\s+commit\b` 只认紧邻形态，
    # `git -C` 隔开动词即漏判=触发型 fail-open，本批两次提交实证绕过门禁）
    if re.search(r'\bgit\s+(?:-{1,2}[A-Za-z][\w-]*(?:=\S+\s+|\s+\S+\s+|\s+))*'
                 r'(?:commit|ci)\b', cmd):
        return True
    # npm version / npm publish（npm version 会自动 commit）
    if re.search(r'\bnpm\s+(version|publish)\b', cmd):
        return True
    # pnpm publish / yarn version
    if re.search(r'\b(pnpm|yarn)\s+(publish|version)\b', cmd):
        return True
    # commitizen (cz)
    if re.search(r'\bcz\b|\bgit-cz\b', cmd):
        return True
    # husky run hook
    if re.search(r'\bhusky\s+run\b', cmd):
        return True
    return False


def _message_from_cmd(tool_input_str):
    """从命令串提取 -m 信息（v1.87.1，092）。

    引号感知（双/单引号体与裸词）；-qm 类组合旗标同样命中。提取不到返回
    空串（三查对空信息不生效——无 -m 的提交形态走编辑器，门禁层无文本）。"""
    try:
        data = json.loads(tool_input_str)
        ti = data.get("tool_input", data) if isinstance(data, dict) else {}
        cmd = ti.get("command", "") if isinstance(ti, dict) else ""
    except Exception:
        return ""
    # 批135 波C：-m 提取锚定提交动词之后——复合命令里 grep -m 等无关 -m 会
    # 劫持首个匹配（本批活体标本：sed+grep -m 4+commit 链提取到 grep 的"4"，
    # 门禁误判信息缺清单号）。找不到动词锚则退全串（保守=旧行为）。
    anchor = re.search(
        r'\bgit\s+(?:-{1,2}[A-Za-z][\w-]*(?:=\S+\s+|\s+\S+\s+|\s+))*'
        r'(?:commit|ci)\b', cmd)
    scope = cmd[anchor.end():] if anchor else cmd
    m = re.search(r'(?:^|\s)-\w*m\w*\s+("([^"]*)"|\'([^\']*)\'|(\S+))', scope)
    if not m:
        return ""
    return m.group(2) or m.group(3) or m.group(4) or ""


def is_compound_stage_commit(tool_input_str):
    """同一命令串里既暂存又提交（v1.87，091：077/088 标本机器位收口）。

    两个真实代价：①门禁在命令提交瞬间评估暂存区——此刻暂存未执行，归因
    交集退化为回退（088 活体）；②门禁因他规则拦下时暂存被整条吞掉，重试
    若不重新暂存即丢（077 漏提交实证）。检测前剔除 heredoc 体（复用
    boundary_guard 同源防御）与引号段——载荷文本不算命令（v1.77/1.82
    标本族教训）。--amend 豁免：它复用既有暂存，不变更暂存状态。"""
    try:
        data = json.loads(tool_input_str)
        ti = data.get("tool_input", data) if isinstance(data, dict) else {}
        cmd = ti.get("command", "") if isinstance(ti, dict) else ""
    except Exception:
        return False
    if not cmd:
        return False
    t = cmd
    try:
        from boundary_guard import _strip_heredoc_bodies
        t = _strip_heredoc_bodies(t)
    except Exception:
        pass
    t = re.sub(r"'[^']*'", "''", t)
    t = re.sub(r'"[^"]*"', '""', t)
    # 批135 波C：旗标带值形态（-C <路径>/--work-tree=x）两分支同修——
    # 旧 `-\S+\s+` 只吃旗标不吃值，`git -C /p add` 的 add 落不进匹配
    if re.search(r'\bgit\s+(?:-\S+\s+(?:\S+\s+)?)*add\b', t):
        return True
    m = re.search(r'\bgit\s+(?:-\S+\s+(?:\S+\s+)?)*(?:commit|ci)\s+(-[a-zA-Z-]+)?', t)
    if m and m.group(1):
        flag = m.group(1)
        if (not flag.startswith("--") and "a" in flag) or flag == "--all":
            return True
    return False


def find_regress_dir(prefer_dir=""):
    """从多个来源查找 .regress/ 目录。

    查找顺序（批253.2 起 cwd 所在 git 顶层自带 .regress/ 时最优先；
    批253.4 起 prefer_dir——钩子路径传 _git_top(_commit_dir())——排最前）：
    0. prefer_dir：调用方已知的提交所在仓顶层（钩子进程 cwd 是会话锚点，
       不是提交所在目录——harness 起钩子时 cwd=主仓根，载荷 tool_input.cwd
       才指向 linked 作业树）。仅当它**自带 .regress/** 时生效，否则忽略。
    1. cwd 的 git 顶层，**当且仅当它自带 .regress/**（CLI/进程 cwd 真在
       作业树的场景；祖先链不提前——无关 cwd 的祖先链可能撞上别的治理仓）。
    2. CLAUDE_PROJECT_DIR / ZCODE_PROJECT_DIR（会话锚点：默认兜底位）
    3. git rev-parse（cwd）→ 祖先链（monorepo：.regress/ 在父目录）
    4. 当前工作目录
    """
    # 收集候选目录
    candidates = []
    # 批253.4：钩子路径的提交所在仓（载荷 cwd / cd 段改写推出的顶层）——
    # 仅当自带 .regress/ 时最优先（review54 复验：钩子进程 cwd=会话锚点=
    # 主仓根，载荷指向作业树，旧序取主仓根=测试/缓存/探针全对错仓）。
    if prefer_dir and os.path.isdir(os.path.join(prefer_dir, ".regress")):
        candidates.append(os.path.normcase(os.path.abspath(prefer_dir)))
    # 批253.2：cwd 所在 git 顶层**自带 .regress/**（CLI 从作业树跑）时次优先
    # ——只提顶层、不提祖先链：无关 cwd 的祖先链可能撞上别的治理仓抢走 env
    # （实测：pytest 从源仓根起子进程、env 指 tmp 项目，仓根上溯撞外层 .regress）。
    try:
        import subprocess
        r = subprocess.run(
            ["git", "-C", os.getcwd(), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5)
        cwd_top = r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        cwd_top = ""
    if cwd_top and os.path.isdir(os.path.join(cwd_top, ".regress")):
        candidates.append(cwd_top)
    env_dir = (
        os.environ.get("ZCODE_PROJECT_DIR")
        or os.environ.get("CLAUDE_PROJECT_DIR")
    )
    if env_dir:
        candidates.append(env_dir)
    candidates.append(os.getcwd())

    # 从 git 获取仓库根
    try:
        import subprocess
        git_root = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5
        ).stdout.strip()
        if git_root:
            candidates.append(git_root)
            # 向上查找（monorepo 场景：.regress/ 在父目录）。批191 根终止
            # 通用化：dirname(p)==p 即根——旧判 parent != "/" 在 Windows 上
            # dirname("C:\\")=="C:\\" 恒真，上溯永不终止（死循环到超时/OOM）
            parent = os.path.dirname(git_root)
            while parent and parent != os.path.dirname(parent):
                candidates.append(parent)
                parent = os.path.dirname(parent)
    except Exception:
        pass

    # 找第一个有 .regress/ 的
    for d in candidates:
        regress_dir = os.path.join(d, ".regress")
        if os.path.isdir(regress_dir):
            return d, regress_dir

    return None, None


def _session_id():
    """本钩子进程的会话身份（v1.34 作用域键）。钩子进程带会话 env
    （活体证据：/tmp/regress-guard-fails-sess_*.jsonl），Bash 工具进程不带——
    缺失返回 ""：门禁退回共享语义（fail-safe 老行为），不误锁。"""
    return (
        os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("ZCODE_SESSION_ID")
        or ""
    )


def _mark_expected(regress_dir, kind):
    """放行前写标记，供 git 观测钩子区分提交来源（gated/bypass vs 外部直提）。

    观测钩子消费新鲜标记（<5min）后删除；过期标记视为残留，忽略。
    """
    try:
        with open(os.path.join(regress_dir, ".expect-commit"), "w", encoding="utf-8") as f:
            f.write(f"kind={kind}\n")
    except OSError:
        pass


def _expire_bypass(config_file, expired_until):
    """bypass 到期清理（批236，评审 P1-4 改写）：锁内重读，只摘到期窗口的键。

    此前读在本轮开头、写在锁里——两头之间别的会话刚开的新窗会被这份开头读的
    旧配置覆盖（窗口凭空消失；加锁只罩住了写，没罩住读改写）。现在锁内重读：
    盘上已不是这个到期值就不动。bypass.py open 写的三个旁键一并摘掉。"""
    def _pop_expired(cfg):
        if str(cfg.get("bypass_until") or "") != str(expired_until):
            return False  # 配置已被别人改过（多半是刚开了新窗）：不动
        for key in ("bypass_until", "bypass_window", "bypass_reason", "bypass_session"):
            cfg.pop(key, None)
        return True

    def _rewrite():
        try:
            with open(config_file, encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(cfg, dict) or not _pop_expired(cfg):
            return
        tmp = config_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp, config_file)  # 原子：写一半崩溃不留半截 JSON

    try:
        from filelock import file_lock
    except ImportError:
        # v1.95.1（124）：filelock 缺席（干净环境）降级为无锁原子写——
        # os.replace 本身原子；失去的只是并发互斥
        try:
            _rewrite()
        except OSError:
            pass
        return
    try:
        with file_lock(config_file):
            _rewrite()
    except OSError:
        pass  # 清除失败不阻断（下次会再试清除）


def _git_head_sha():
    """获取当前 HEAD sha（证据链的产出锚点：本次 commit 基于哪个提交）。"""
    try:
        import subprocess
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5
        ).stdout.strip()[:12]
    except Exception:
        return ""


# ─── 批148：blast-radius 影响面门禁（tongtu 标本）──────────────

BR_WORKSPACE_FILES = ("pnpm-workspace.yaml", "pnpm-workspace.yml",
                      "lerna.json", "turbo.json", "nx.json")


def _br_path_matches(path, pattern):
    """单 glob 匹配（boundary_guard.path_matches 同语义镜像：fnmatch +
    目录前缀 + dir/** 深度通配；清单 boundary.include 同语法）。"""
    p = path.replace(os.sep, "/").lstrip("/")
    pat = pattern.strip().strip("/")
    if not pat:
        return False
    if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(p, pat + "/*"):
        return True
    if pat.endswith("/**") and (p == pat[:-3] or p.startswith(pat[:-3] + "/")):
        return True
    return False


def _br_parse_workspace(path):
    """容错读工作区文件的包模式列表（失败/空=返回 []——降级无触发，安全侧）。

    pnpm-workspace.yaml 手撕 packages: 段（不依赖 PyYAML）；lerna.json 读
    packages 键；turbo/nx 通常无列表键（产出空=无触发——自动推导边界）。
    """
    try:
        text = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return []
    pats, in_pkgs = [], False
    if path.endswith((".yaml", ".yml")):
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("packages:"):
                in_pkgs = True
                continue
            if in_pkgs:
                if s.startswith("- "):
                    pats.append(s[2:].strip().strip("'\""))
                else:
                    break  # 段结束（下一个键）
    else:
        try:
            d = json.loads(text)
        except ValueError:
            return []
        v = d.get("packages") if isinstance(d, dict) else None
        if isinstance(v, list):
            pats = [str(x).strip() for x in v]
    return [p.strip("/") for p in pats if p and p.strip("/") not in (".", "..")]


def _br_workspace_patterns(project_dir, staged):
    """检出 monorepo 工作区文件 → 仓相对包模式。

    搜索面两级：project_dir + staged 首段目录（dap 标本：workspace 文件在
    子目录 monorepo 根下，staged 路径以该目录为首段）。检出即用首个非空
    解析结果（模式前缀拼回仓相对）。无文件/解析空=返回 []。
    """
    roots = {project_dir}
    for f in staged:
        head = f.replace(os.sep, "/").split("/")[0]
        if head and head not in (".", ".."):
            roots.add(os.path.join(project_dir, head))
    for root in sorted(roots):
        for name in BR_WORKSPACE_FILES:
            p = os.path.join(root, name)
            if not os.path.isfile(p):
                continue
            pats = _br_parse_workspace(p)
            if not pats:
                continue
            prefix = os.path.relpath(root, project_dir).replace(os.sep, "/")
            if prefix == ".":
                return pats
            return [f"{prefix}/{q}" for q in pats]
    return []


def _br_units(pats, staged):
    """模式×staged → 被触碰的具体单元目录集合（apps/* + apps/web/x → apps/web）。

    通配模式取首通配段展开；无通配模式剥 /** 尾作整目录单元；模式无 staged
    命中不产出（单元=真被触碰的，不是声明的全部）。
    """
    units = set()
    files = {f.replace(os.sep, "/").lstrip("/") for f in staged}
    for pat in pats:
        pat = pat.strip().strip("/")
        if not pat:
            continue
        if pat.endswith("/**"):
            base = pat[:-3]  # 深度通配=整目录即单元（pkgs/core/** → pkgs/core）
            for f in files:
                if f == base or f.startswith(base + "/"):
                    units.add(base)
        elif "*" in pat:
            head = pat.split("*")[0].rstrip("/")
            for f in files:
                if head and f.startswith(head + "/"):
                    seg = f[len(head) + 1:].split("/")[0]
                    if seg:
                        units.add(head + "/" + seg)
        else:
            base = pat
            for f in files:
                if f == base or f.startswith(base + "/"):
                    units.add(base)
    return sorted(units)


def _blast_radius_evaluate(config, project_dir, staged):
    """返回 None（惰性）/ {mode:hint} / {mode:enforce}（批148 阶梯默认）。

    显式 blast_radius{high_impact,units}（任一非空）→ enforce，触发条件=
    高影响命中 或 跨≥2单元；无配置但工作区自动推导跨≥2单元 → hint（仅
    警示，通用产品零配置不强迫）；其余 None。units 显式配置优先于自动推导。
    """
    if not isinstance(config, dict):
        return None
    br = config.get("blast_radius")
    if br is None:
        units = _br_units(_br_workspace_patterns(project_dir, staged), staged)
        if len(units) >= 2:
            return {"mode": "hint", "units": units}
        return None
    if not isinstance(br, dict):
        return None
    hi = [str(p).strip() for p in (br.get("high_impact") or [])
          if str(p).strip()]
    up = [str(p).strip() for p in (br.get("units") or []) if str(p).strip()]
    if not hi and not up:
        return None
    pats = up or _br_workspace_patterns(project_dir, staged)
    units = set(_br_units(pats, staged))
    hits = {}
    files = {f.replace(os.sep, "/").lstrip("/") for f in staged}
    for pat in hi:
        base = pat.split("*")[0].rstrip("/")
        base = base[:-3] if base.endswith("/**") else base
        for f in files:
            if _br_path_matches(f, pat):
                hits[f] = base or pat
    if not hits and len(units) < 2:
        return None  # 高影响未触碰且单单元=未触发
    units |= set(hits.values())
    return {"mode": "enforce", "units": sorted(units),
            "high_impact": hi}


_GENERIC_BASENAMES = ("README", ".gitignore", "LICENSE", "CHANGELOG")


def _attribution_score(declared, staged_set):
    """归因计分（批217，sess_92ae8458 双清单咬错标本）。

    旧裸交集两口咬错：①通用文件倾斜——README/版本件/.regress/** 在多清单
    边界重复出现，交集虚高抢归因（落层提交被无关 M 档清单咬走触发其验收/
    深查门，run65-67 连续三日标本）②平手取先——严格大于使相等交集落谁
    取决于磁盘枚举序。修：计分排除治理层路径+泛型四族基名；返回
    (score, 边界规模) 供平手取更小边界（更专属=更可能真属主）。"""
    scored = {f for f in (set(declared) & set(staged_set))
              if not f.startswith(".regress/")
              and f.rsplit("/", 1)[-1].split(".")[0] not in _GENERIC_BASENAMES}
    return len(scored), len(set(declared))


def _last_probe_fingerprint(regress_dir, scope):
    """上一条同范围的纠正探针留痕的指纹（history 尾部 300 行内）。没有返回空串——
    首次、或换了一个会话，都算没有。"""
    try:
        with open(os.path.join(regress_dir, "history.jsonl"),
                  encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-300:]
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "correction_unreviewed" and e.get("scope") == scope:
            return str(e.get("fp") or "")
    return ""


def main():
    ensure_utf8_stdio()  # 批191：cp936 流垫片（emoji/中文输出根治）
    # ─── 1. 是否 git commit？──────────────────────────
    raw_input = sys.stdin.read() if not sys.stdin.isatty() else ""
    # 批166（dsh 桥）：宿主不设会话 env 时从 payload 吸收 session_id
    # （归因用；垫片失败不阻断门禁主路径）；工具名规范化同理；
    # 批168：tool_input 字符串物化——GLM/zai 通道 arguments 为 JSON 字符串，
    # 不物化则命令提取落空=提交穿门（桌面 demo 铁证）
    try:
        from host_env import absorb_session, canonicalize_tool_names, \
            materialize_tool_input
        _pl = json.loads(raw_input) if raw_input else {}
        absorb_session(_pl)
        canonicalize_tool_names(_pl)
        materialize_tool_input(_pl)
        raw_input = json.dumps(_pl) if _pl else raw_input
    except Exception:
        _pl = {}
    # 批225（issue#8）：载荷真号锚点——钩子 stdin 两宿主皆带 session_id，
    # 供身份集合 my_sids(payload_sid=…) 判等（不再依赖 relay 猜真身）
    payload_sid = str(_pl.get("session_id") or "") if isinstance(_pl, dict) else ""
    if not is_git_commit(raw_input):
        emit_pass()

    # ─── 批253.4：提交所在仓顶层（载荷 cwd / cd 段改写推出）──────────
    # 定义提前到 project_dir 解析之前——钩子进程的 cwd 是会话锚点（harness
    # 起，常=主仓根），不是提交所在目录；review54 复验：锚点在主仓的会话从
    # 作业树提交，钩子 project_dir 取了主仓根 → 脆弱点探针/测试/缓存全对错
    # 仓。_commit_dir 原本就在批246 节定义（暂存清单用它），这里只是提前。
    def _commit_dir():
        """提交命令的工作目录：载荷 tool_input.cwd → 顶层 cwd → 进程 cwd；再按
        命令里提交之前的 cd 段逐段改写。"""
        ti = _pl.get("tool_input") if isinstance(_pl, dict) else None
        cur = ""
        if isinstance(ti, dict):
            cur = str(ti.get("cwd") or "")
        if not cur and isinstance(_pl, dict):
            cur = str(_pl.get("cwd") or "")
        if not cur or not os.path.isdir(cur):
            cur = os.getcwd()
        cmd = str(ti.get("command") or "") if isinstance(ti, dict) else ""
        for seg in re.split(r"&&|\|\||;|\n|\|", cmd):
            if re.search(r"\b(?:git|hub)\s+(?:commit|ci)\b", seg):
                break                      # 提交之后的 cd 与提交位置无关
            m = re.match(r"\s*cd\s+(.+?)\s*$", seg)
            if m:
                arg = os.path.expanduser(m.group(1).strip().strip("\"'"))
                if arg and arg != "-":
                    cur = arg if os.path.isabs(arg) else os.path.join(cur, arg)
        return cur if os.path.isdir(cur) else os.getcwd()

    def _git_top(d):
        """d 所在 git 仓的顶层（规范大小写）；不是 git 仓或查不了返回空串。"""
        try:
            r = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True, timeout=5)
            top = (r.stdout or "").strip() if r.returncode == 0 else ""
            return os.path.normcase(os.path.abspath(top)) if top else ""
        except Exception:
            return ""

    # ─── 2. 定位项目 + .regress/ ──────────────────────
    project_dir, regress_dir = find_regress_dir(prefer_dir=_git_top(_commit_dir()))
    if not regress_dir:
        emit_pass()  # 未接入的项目（找不到 .regress/）
    _NOTIFY_STATE["project_dir"] = project_dir  # blocked 推送上下文（P1#5）

    # ─── 2.5 复合暂存+提交形态（v1.87，091）──────────
    if is_compound_stage_commit(raw_input):
        record(regress_dir, "commit_blocked", "",
               reason="compound_stage_commit")
        emit_block(
            "提交被拦：**同一命令串里既暂存又提交**（复合形态）。\n\n"
            "两个真实代价（077/088 标本）：\n"
            "· 门禁在命令提交瞬间评估暂存区——此刻暂存未执行，归因交集退化为回退；\n"
            "· 门禁因其他规则拦下时，暂存被整条命令吞掉，重试若不重新暂存会丢\n"
            "  （077：3 个测试用例漏提交一周后才被发现）。\n\n"
            "正确姿势（分立三步，各自独立调用）：\n"
            "  1. 暂存（git 加路径的命令）\n"
            "  2. git status --short 核对暂存内容\n"
            "  3. 提交命令\n\n"
            "确要复合（如一次性脚本）：/regress-bypass <分钟>（限时赦免，赦后记债）。"
        )

    # 读配置 — fail-safe：config 损坏时用最严格默认（阻断）
    config = {}
    config_file = os.path.join(regress_dir, "config.json")
    if os.path.exists(config_file):
        try:
            with open(config_file, encoding="utf-8") as f:
                config = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            # 配置文件损坏 → 不能猜配置，fail-safe 阻断
            record(regress_dir, "error", error=f"config.json parse failed: {e}")
            emit_block(
                f".regress/config.json 解析失败：{e}\n\n"
                "配置文件损坏，无法确定 strict/bypass 状态。\n"
                "fail-safe 原则：阻断 commit。请修复 config.json 后重试。"
            )
    strict = config.get("strict", True)
    bypass_until = config.get("bypass_until", "")

    # ─── 2.8 文档交付判据四件套（v1.92.6，117：调研裁决——文档质量机器位）───
    # 环境级检查（不绑活跃清单）：f77a 标本=无清单的文档会话正是盲区
    # 本体——绑清单则盲区照旧。置于 bypass 前=bypass 全赦免语义覆盖它。
    # f77a/bd216bd3 观察：文档型交付质量全靠人眼（代码有测试门禁、文档零
    # 判据）；行业（Kiro 结构属性/spec-kit 宪法/Vale 文风）均已机器化，钩子
    # 层无人做。判据=在场性（结构属性）非内容对错——机器可判边界的行业
    # 共识画法。真实增量=防退化下限（f77a 样本四件全有系 AI 自觉，调研 §4）。
    # 触发（顾问放宽：触发层宽判据层窄）：.md ∧ 新增行≥30 ∧（定稿类文件名
    # ∨ 路径含 docs/）。放行=四件在场≥2 且必需件（验证节/一手来源）至少
    # 中 1（防同义凑数形式过关）。三逃生：REGRESS_DOCGATE=off /
    # config docgate.enabled=false / 文件头 docgate: exempt。
    _dg_cfg = config.get("docgate") or {}
    if (_dg_cfg.get("enabled", True)
            and os.environ.get("REGRESS_DOCGATE", "") != "off"):
        _FOUR = [  # (件名, 锚点正则, 必需件)
            ("验证节", r"验收要点|验收标准|（验：|\(验：", True),
            ("差异收敛", r"差异|附录|修订|原稿|变更说明", False),
            ("一手来源", r"来源|引用|参考|接口|证据|Evidence", False),
            ("边界声明", r"边界|不做|范围外|非功能|否决", False),
        ]
        # 必需件=验证节+一手来源；放行条件=总数≥2 且必需件至少 1 在场
        _FINAL_NAME = re.compile(r"定稿|需求文档|-v\d+(\.\d+)*\.md$")
        try:
            _ns = subprocess.run(
                ["git", "-c", "core.quotepath=false", "diff", "--staged", "--numstat"],
                cwd=project_dir, capture_output=True, text=True, timeout=10
            ).stdout or ""
            _added = {}
            for _ln in _ns.splitlines():
                _parts = _ln.split("\t")
                if len(_parts) == 3 and _parts[0].isdigit():
                    _added[_parts[2]] = int(_parts[0])
        except Exception:
            _added = {}
        for _f, _n in _added.items():
            _u = _f.replace(os.sep, "/")
            if not _u.endswith(".md") or _n < 30:
                continue
            if not (_FINAL_NAME.search(os.path.basename(_u))
                    or "/docs/" in _u or _u.startswith("docs/")):
                continue
            try:
                _body = subprocess.run(
                    ["git", "-c", "core.quotepath=false", "show", f":{_u}"],
                    cwd=project_dir, capture_output=True, text=True,
                    timeout=10).stdout or ""
            except Exception:
                continue
            if "docgate: exempt" in _body[:400]:
                continue
            _missing = [nm for nm, pat, _req in _FOUR
                        if not re.search(pat, _body)]
            _present = 4 - len(_missing)
            _req_hit = any(re.search(pat, _body)
                           for nm, pat, req in _FOUR if req)
            if _present >= 2 and _req_hit:
                continue
            record(regress_dir, "commit_blocked", "",  # 环境级：无清单归属
                   reason="docgate_missing", file=_u,
                   missing=_missing, present=_present)
            emit_block(
                f"定稿类文档缺交付判据（v1.92.6 文档治理层·环境级）\n\n"
                f"  {_u}：四件在场 {_present}/4，缺：{'、'.join(_missing) or '无（必需件未中）'}\n\n"
                "四件套（在场即可，不判内容对错）：\n"
                "  ① 验证节——验收要点/验收标准/（验：命令）【必需】\n"
                "  ② 差异收敛——附录/修订说明（原稿→定稿改了什么、为什么）\n"
                "  ③ 一手来源——接口文档/参考/证据链【必需】\n"
                "  ④ 边界声明——不做什么/范围外\n"
                "· 放行条件：四件在场≥2 且必需件（①③）至少一件在场\n"
                "· 非定稿类/确要跳过：文件头加 docgate: exempt；"
                "config docgate.enabled=false；或 REGRESS_DOCGATE=off"
            , "docgate_missing")

    # ─── 2.9 纠正未处置留痕（v1.94.0，122：record-only，环境级）───────
    # PD 闭环的提交侧探针：pending 纠正>0 → 留 correction_unreviewed 事件 +
    # 一行附注（emit_warn 不拦）。phase-1 全不阻断是裁决过的取舍（ESLint
    # warn 疲劳教训反过来用：无升格路径的提醒=装饰，但升格要等两轮野外
    # 数据——disposition 率/pending FP 率进 focus 观察位，人裁后才议拦截）。
    # 环境级（不绑清单）：0158a98b 标本正是无清单会话。双逃生照 docgate 惯例。
    _cl_cfg = config.get("correction_loop") or {}
    if (_cl_cfg.get("enabled", True)
            and os.environ.get("RG_CORRECTION_LOOP", "") != "off"):
        try:
            _pending = _pending_corrections(project_dir)
        except Exception:
            _pending = []
        # v2.8.36 批239：只看本会话的纠正（会话号取不到时退回全项目），且未处置
        # 集合自上次留痕后没变就不再留痕。此前是全项目、每次提交一条：真实项目
        # T 根 1030 条事件、占提交的 61%，子包层每次放行伴随 2.5 条——同一条老
        # 纠正被重复记了几百遍，地层被稀释，附注每次提交都在响。全项目的未处置
        # 仍有 Stop 侧提醒与哨兵在看，提交侧只管「这个会话自己欠的」。
        try:
            from session_relay import my_sids as _probe_sids
            _ids = _probe_sids(regress_dir, payload_sid=payload_sid or None)
            _ids.discard("")
        except Exception:
            _ids = set()
        if _ids:
            _pending = [c for c in _pending
                        if str(c.get("session") or "") in _ids]
            _scope = "session:" + hashlib.sha1(
                ",".join(sorted(_ids)).encode("utf-8")).hexdigest()[:8]
        else:
            _scope = "project"
        _fp = hashlib.sha1(",".join(sorted(
            str(c.get("ts") or "") for c in _pending)).encode("utf-8")).hexdigest()[:12]
        if _pending and _fp != _last_probe_fingerprint(regress_dir, _scope):
            record(regress_dir, "correction_unreviewed", "",
                   n=len(_pending), fp=_fp, scope=_scope,
                   newest=str(_pending[-1].get("ts") or ""))
            # 纯附注不走 emit_warn（它会 exit(0) 短路后续检查——record-only
            # 语义要求 held-out/验收/深查照常跑）
            print(
                "REGRESS-GUARD (note): （v1.94.0 纠正闭环）"
                f"{len(_pending)} 条用户纠正未处置（已留痕不拦）——"
                "Stop 侧提醒里有带游标的一行确认命令；"
                "处置=顾问对质或自判标注后 ack-corrections。"
                "关闭：RG_CORRECTION_LOOP=off 或 config correction_loop.enabled=false",
                file=sys.stderr)

    # ─── 3. 检查 bypass ───────────────────────────────
    if bypass_until:
        try:
            expired = datetime.now() >= datetime.fromisoformat(bypass_until)
        except (ValueError, TypeError):
            expired = True  # 格式坏 = 过期

        if not expired:
            # bypass 有效 → 记审计日志 + 放行
            log_path = os.path.join(regress_dir, "bypass.log")
            user = getpass.getuser() if hasattr(getpass, "getuser") else os.environ.get("USER", "unknown")
            try:
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"{datetime.now().isoformat()} | bypass commit by {user}\n")
            except OSError:
                pass  # 日志写失败不影响放行（bypass 日志是审计辅助，非关键路径）
            # 批236（评审 P1-4）：带上窗口号——bypass.py open 开的窗有身份，台账
            # 重放时靠它把每次放行归到窗口下；手改 config 的窗没有，事件照旧
            window = str(config.get("bypass_window") or "")
            record(regress_dir, "bypass_used", "", expires=bypass_until, user=user,
                   **({"window": window} if window else {}))
            _mark_expected(regress_dir, "bypass")
            emit_warn(f"bypass 模式生效（到期: {bypass_until}），已记审计日志。"
                      "还账=让这些改动过一次门禁（到期后的下一次提交会照常过）；"
                      "未还账的窗口见 bypass.py status。")
        else:
            # 过期 → 清除 bypass_until 与窗口旁键（批236 改写为 _expire_bypass：
            # 锁内重读，别的会话刚开的新窗不会被这份开头读的旧配置覆盖）
            config.pop("bypass_until", None)
            _expire_bypass(config_file, bypass_until)

    # ─── 4. 查找活跃清单 ──────────────────────────────
    # fail-safe：如果 manifest 文件存在但解析失败 → 阻断（而非放行）
    manifests_dir = os.path.join(regress_dir, "manifests")
    manifest_files_on_disk = sorted(
        __import__("glob").glob(os.path.join(manifests_dir, "*.md")), reverse=True
    ) if os.path.isdir(manifests_dir) else []

    manifest = None
    manifest_id = ""
    my_sid = _session_id()
    # 批225（issue#8）：身份集合=payload 锚定（{payload}∪{env}，relay 退出
    # 判等——DSH 多会话 relay 踩踏标本）；无载荷回退 env∪新鲜 relay 并集
    # （冲突不弃 env）；语义真源 docs/会话身份语义.md
    try:
        from session_relay import my_sids
        my_ids = my_sids(regress_dir, payload_sid=payload_sid or None)
    except ImportError:
        my_ids = {my_sid} if my_sid else set()
    my_ids.discard("")
    mine, others = [], []  # (path, id)：会话作用域（v1.34）
    for mf_path in manifest_files_on_disk:
        parsed = parse_frontmatter(mf_path)
        if parsed is None:
            # 文件存在但无法解析 frontmatter → 格式损坏
            record(regress_dir, "error", error=f"manifest parse failed: {mf_path}")
            emit_block(
                f"回归清单解析失败：{mf_path}\n\n"
                "该文件不是合法的 YAML frontmatter 格式（缺少 --- 包裹或 YAML 语法错误）。\n"
                "fail-safe 原则：阻断 commit。请修复清单格式后重试。"
            )
        # 语义反转：只有明确活跃 status 才算（开放词表下自造词≠活跃）
        if parsed.get("status") in ("planning", "in-progress", "verifying", "blocked"):
            entry = (mf_path, parsed.get("id", ""))
            m_sid = str(parsed.get("session") or "")
            # v1.109 批161：他人清单租约过期 → 收回跨会话保护（归 mine）——
            # 死会话不再永久占边界；重盖租约（接管）即恢复保护
            # 批218 根治档：判等集合化（env∪relay、冲突 relay 真身为准，
            # session_relay.my_sids 单一来源，语义真源 docs/会话身份语义.md）
            # ——长对话续接换平台号而 shell env 停旧号时，relay 真身即自己
            # （run65-67/217 四次自拦标本收口）
            is_mine = (m_sid in my_ids or not (my_sid and m_sid)
                       or bool(my_sid and m_sid and _lease_expired(parsed)))
            # 批246：活跃清单的 YAML 语法错误。此前 PyYAML 报错后静默退到手写
            # 兜底，字段可能被截坏（批245 的复验命令）而门禁照常采信。只拦活跃
            # 清单——已收尾的旧清单里有 8 份本身就不是合法 YAML。
            _ye = _mp_yaml_error(mf_path)
            if _ye:
                if is_mine:
                    record(regress_dir, "commit_blocked", parsed.get("id", ""),
                           reason="manifest_yaml_invalid", error=_ye[:160])
                    emit_block(
                        f"清单不是合法 YAML：{os.path.basename(mf_path)}（{_ye}）。\n\n"
                        "手写兜底解析读出的字段不可信（折行的值会被截坏），这份清单"
                        "说了不算。\n"
                        "修好报出的那一行再提交——纯量的续行要比它的键缩进得更深。\n"
                        "批准与临行时的准入回执本该先点到这一处。"
                    )
                else:
                    print(f"REGRESS-GUARD (warning): 他会话的活跃清单 "
                          f"{os.path.basename(mf_path)} 不是合法 YAML（{_ye}）——"
                          "它的声明不可信，跨会话冲突检查对它按不可靠处理",
                          file=sys.stderr)
            elif is_mine:
                _fp = _mp_fallback_problems(mf_path)
                if _fp:
                    print("REGRESS-GUARD (warning): 清单的这些行既不是键值也不是续行，"
                          "手写解析没读到它们（本机没装 PyYAML，判不了语法）："
                          + "、".join(f"第 {n} 行" for n, _t in _fp[:3])
                          + f"——{os.path.basename(mf_path)}", file=sys.stderr)
            if is_mine:
                mine.append(entry)
            else:
                others.append(entry)

    def _others_files():
        """他人活跃清单声明的文件并集（集成态冲突检查的对照面）。批246：声明
        路径换到提交所在仓的路径空间再比。"""
        files = set()
        for p, _oid in others:
            files.update(f.replace(os.sep, "/")
                         for f in _in_commit_space(get_all_changed_files(p)))
        return files

    # ─── 批246：提交所在仓恒相关 ───────────────────────────
    # 门禁此前只靠「活跃清单声明的文件路径」认子仓（下面的声明锚定）。清单写
    # 带仓前缀的路径时（.regress 在上一层，AI 一向写 regress-guard/x）一个子仓
    # 都认不出——暂存清单恒空，越界检查、跨会话冲突、修 bug 提示全对着空集判
    # （探针实证：子仓相对写法会拦清单外文件，带仓前缀的写法放行）。提交在哪个
    # 仓发生是事实：从钩子载荷的工作目录取 git 顶层，不靠清单声明去推。
    _vision_cache = None

    def _sub_staged(sub):
        """子仓的暂存清单（子仓相对路径，去掉 .regress/）。"""
        """子仓的暂存清单（子仓相对路径，去掉 .regress/）。"""
        try:
            r = subprocess.run(["git", "-C", sub, "diff", "--cached", "--name-only"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode != 0:
                return []
            return [ln.strip().replace(os.sep, "/") for ln in r.stdout.splitlines()
                    if ln.strip()
                    and not ln.strip().replace(os.sep, "/").startswith(".regress/")]
        except Exception:
            return []  # 子仓扫描是增强：失败回到仅工作区仓（老行为）

    def _vision():
        """(提交所在仓的顶层, 它相对项目目录的路径前缀如 "nested/", 是否只靠本
        规则才看见)。提交就在项目目录自己的仓里、或认不出时返回 ("", "", False)。"""
        nonlocal _vision_cache
        if _vision_cache is None:
            _vision_cache = ("", "", False)
            try:
                pd = os.path.normcase(os.path.abspath(project_dir))
                cand = _git_top(_commit_dir())
                if (cand and cand != _git_top(project_dir)
                        and cand.startswith(pd.rstrip(os.sep) + os.sep)):
                    pref = os.path.relpath(cand, pd).replace(os.sep, "/") + "/"
                    anchored = any(os.path.normcase(os.path.abspath(s)) == cand
                                   for s in _anchored_subrepos())
                    _vision_cache = (cand, pref, not anchored)
            except Exception:
                pass
        return _vision_cache

    def _in_commit_space(paths):
        """清单声明的路径换到提交所在仓的路径空间：带这个仓前缀的去掉前缀
        （regress-guard/x → x），其余原样——归一只剥提交所在仓自己的前缀。
        提交不在子仓时原样返回。"""
        _top, pref, _new = _vision()
        return [p[len(pref):] if pref and p.startswith(pref) else p
                for p in (f.replace(os.sep, "/") for f in paths)]

    def _vision_enforced():
        """held-out 触发与增量映射对「此前认不出的仓」是否已放开
        （config gate_vision.enforce；默认影子）。"""
        gv = config.get("gate_vision") if isinstance(config, dict) else None
        return isinstance(gv, dict) and gv.get("enforce") is True

    _anchored_subs = None

    def _anchored_subrepos():
        """声明相关性锚定（088 二修；103 三析取加固）：只扫活跃清单
        （mine+others）声明文件锚定的一级子仓。v1.88.4 前的存在即相关被
        泛型浅名穿透（run14 标本：声明 README/.gitignore，任何含同名文件的
        子仓被当现场，陈旧暂存混入归因——README+.gitignore 双命中也不够）。
        三析取（顾问微修：C 析取加非泛型基名护栏）：
        A) 深路径命中：声明路径含目录段（≥2 段）且存在于子仓——单独即相关
        B) ≥3 个浅名共存：三个以上无目录段的声明文件同时存在于子仓
        C) 暂存实配：声明文件恰为该子仓当前暂存，且其基名非泛型四族
           （README*/.gitignore*/LICENSE*/CHANGELOG*——小集只护此稀有路径，
           防陈旧暂存+同名泛型误锚）"""
        nonlocal _anchored_subs
        if _anchored_subs is None:
            _anchored_subs = []
            decl = set()
            for p, _m in mine + others:
                decl.update(f.replace(os.sep, "/")
                            for f in get_all_changed_files(p))
            if decl:
                _generic = ("readme", ".gitignore", "license", "changelog")
                try:
                    for name in sorted(os.listdir(project_dir)):
                        sub = os.path.join(project_dir, name)
                        if (name.startswith(".") or not os.path.isdir(sub)
                                or not os.path.exists(os.path.join(sub, ".git"))):
                            continue
                        deep = any(
                            len(d.split("/")) >= 2
                            and os.path.exists(os.path.join(sub, *d.split("/")))
                            for d in decl)
                        if deep:
                            _anchored_subs.append(sub)
                            continue
                        shallow_hits = sum(
                            1 for d in decl
                            if len(d.split("/")) == 1
                            and os.path.exists(os.path.join(sub, d)))
                        if shallow_hits >= 3:
                            _anchored_subs.append(sub)
                            continue
                        try:
                            r = subprocess.run(
                                ["git", "-C", sub, "diff", "--cached",
                                 "--name-only"],
                                capture_output=True, text=True, timeout=10)
                            staged = {s.strip() for s in
                                      (r.stdout or "").splitlines() if s.strip()}
                        except Exception:
                            staged = set()
                        if any(d in staged and not d.lower().startswith(
                                _generic) for d in decl):
                            _anchored_subs.append(sub)
                except Exception:
                    pass
        return _anchored_subs

    def _relevant_subrepos():
        """与本次提交相关的子仓：声明锚定的一级子仓，加上提交所在仓（批246）。"""
        subs = list(_anchored_subrepos())
        top, _pref, _new = _vision()
        if top and all(os.path.normcase(os.path.abspath(s)) != top for s in subs):
            subs.append(top)
        return subs

    def _staged_list():
        """暂存清单（088 拓扑补：并集工作区仓+相关子仓）。

        .regress/ 是治理数据不参与 F3；嵌套仓拓扑下提交发生在子仓——只读
        工作区仓暂存恒空（088 活体标本：交集归因两连退回 fallback），故并入
        相关子仓的暂存，路径保持子仓相对=清单声明空间。
        F3/跨会话冲突检查同获此修正——它们此前对嵌套仓提交同盲。
        批246：相关子仓含提交所在仓（见 _vision）。"""
        base = [s for s in filter_files(get_staged_files(project_dir))
                if not s.replace(os.sep, "/").startswith(".regress/")]
        for sub in _relevant_subrepos():
            base += _sub_staged(sub)
        return base

    def _staged_unfiltered():
        """未过滤的暂存清单（工作区仓加相关子仓）。批243：_staged_list 会滤掉测试
        文件——判断「这批带没带测试」必须看原始清单，否则带了测试也照样提示。"""
        raw = [s.replace(os.sep, "/") for s in get_staged_files(project_dir)]
        for sub in _relevant_subrepos():
            raw += _sub_staged(sub)
        return raw

    def _staged_for_mapping():
        """增量映射用的暂存清单：路径相对项目目录（测试在那里跑）。提交所在仓的
        文件带仓前缀（nested/tests/test_x.py），工作区仓的原样。"""
        top, pref, _new = _vision()
        out = [s.replace(os.sep, "/") for s in _staged_list()]
        if top and pref:
            own = set(_sub_staged(top))
            out = [(pref + s) if s in own else s for s in out]
        return out

    if mine:
        def _message_ref_done(mine_list):
            """提交信息里的清单号，只认「已完成清单的收尾提交」（批256，v2.8.53）。

            病例（2026-12-10，环境安装仓 006/005）：done 清单不在活跃集，它的收尾
            提交在场时打分无胜者，兜底落到 blocked 邻居＝一个挂起任务冻结全仓
            提交。信息是归属声明，但任意提交写上一个 done 清单的编号就能借它
            过检——四条全中才返回 (路径, id)：
              ① 编号对应一份真实清单，status=done，且不在活跃候选里（活跃的
                 已由打分裁决过，信息不能翻案）；
              ② 暂存的实现文件（去掉 .regress/** 与通用件）全部在该清单声明内
                 ——夹带一个没声明的文件就不认；
              ③ 该清单自己的文件在本次暂存里——收尾提交带着清单走；清单收尾
                 之后的改动不算，得重开清单或立新清单；
              ④ 只在「打分无胜者」或「打分胜者是 blocked」时才轮到它：证据
                 永远优先，blocked 不该挡住合法的 done 交付。
            编号认法与 2.6 节提交信息早查一致：全 ID（REGRESS-2026-256、
            REGRESS-261209-858d97c5）或括号缩写（（256）、（858d97c5）），新旧
            编号都认。多份清单都命中时按文件名序先到先判；先碰到的那份不是
            done 或不被采信，整个不采信（保守）。"""
            try:
                msg = _message_from_cmd(raw_input) or ""
            except Exception:
                msg = ""
            refs = set(re.findall(
                r"(?<![0-9A-Za-z])REGRESS-[0-9A-Za-z]+(?:-[0-9A-Za-z]+)*", msg)) | set(
                re.findall(r"[（(]\s*((?:REGRESS-)?[0-9A-Za-z][0-9A-Za-z-]*)", msg))
            if not refs:
                return None
            mdir = os.path.join(regress_dir, "manifests")
            try:
                names = sorted(os.listdir(mdir))
            except OSError:
                names = []
            active_paths = {p for p, _ in mine_list}
            for name in names:
                if not name.endswith(".md"):
                    continue
                p = os.path.join(mdir, name)
                try:
                    with open(p, encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                # 预筛：只认 id: 行的精确命中。全文子串会把标题/正文里的普通词
                # 当编号命中——feat(regress): 的 refs 含 regress，通途 1436 份
                # 清单里 1323 份含这个词，等于预筛被击穿回到全量解析。id 行取
                # 不到（格式异常）或取到的不是裸值/引号值形态（行尾尾注、折叠
                # 块、带标签——批256 返修2，S22）都不跳过，照旧走解析，避免
                # 静默漏借
                m = re.search(r"^id:[ \t]*(.+?)[ \t]*$", text, re.M)
                if m:
                    pid0 = m.group(1).strip().strip("\"'")
                    if re.fullmatch(r"[-0-9A-Za-z_.]+", pid0) and not any(
                            r == pid0 or r == pid0.rsplit("-", 1)[-1]
                            for r in refs):
                        continue
                pd = parse_frontmatter(p) or {}
                pid = str(pd.get("id") or "")
                short = pid.rsplit("-", 1)[-1] if pid else ""
                if not pid or not any(r == pid or r == short for r in refs):
                    continue
                status = str(pd.get("status") or "")
                if status != "done" or p in active_paths:
                    # 指向的是未完成/blocked 的清单：交给证据链与各自的门禁分支。
                    # 批256 返修（S13/S15）：这个分支也记账，对账才不缺事件锚
                    try:
                        record(regress_dir, "note", pid,
                               note="message_ref_rejected",
                               why="指向一份 %s 清单" % (status or "未知状态"))
                    except Exception:
                        pass
                    print("REGRESS-GUARD (warning): 信息里的清单号（%s）指向一份"
                          " %s 清单，不能借它归因。"
                          % (short, status or "未知状态"), file=sys.stderr)
                    return None
                why = []
                try:
                    staged_all = {s.replace(os.sep, "/")
                                  for s in _staged_unfiltered()}
                except Exception:
                    staged_all = set()
                staged_ci = {os.path.normcase(s) for s in staged_all}
                scored = set()
                for f in staged_all:
                    base = f.rsplit("/", 1)[-1]
                    # 点文件按整个基名比（批256 返修，S20）：
                    # ".gitignore".split(".")[0] 是空串，旧的单一 split 口径
                    # 让它永远比不中 _GENERIC_BASENAMES、被当成实现文件
                    if (not f.startswith(".regress/")
                            and base not in _GENERIC_BASENAMES
                            and base.split(".")[0] not in _GENERIC_BASENAMES):
                        scored.add(f)
                declared = set(_in_commit_space(get_all_changed_files(p)))
                outside = sorted(scored - declared)
                if outside:
                    why.append("暂存文件不在该清单的声明里（"
                               + "、".join(outside[:5]) + "）")
                try:
                    top = _git_top(_commit_dir())
                except Exception:
                    top = ""
                rel = ""
                if top:
                    try:
                        rel = (os.path.relpath(os.path.abspath(p), top)
                               .replace(os.sep, "/"))
                    except ValueError:
                        rel = ""  # Windows 跨盘 relpath 抛 ValueError——按取不到处理
                if not rel:
                    # 批256 返修2（低c）：git 失败/超时取不到 top 与嵌套布局是
                    # 两回事，单列一条 why；relpath 异常按同一条处理
                    why.append("取不到提交所在仓的顶层目录——判不了清单文件是否"
                               "随提交暂存")
                elif rel.startswith(".."):
                    # 批256 返修（嵌套布局）：治理层在父目录、提交在子仓时清单
                    # 不在提交仓里，rel 以 .. 开头——跟「没随提交暂存」是两回事，
                    # 话说准了才知道这条路整体走不通
                    why.append("清单文件不在本次提交所在的仓里（治理层在上一层）"
                               "——这种布局下不能借号收尾；清单收尾之后的改动请"
                               "重开清单或立新清单")
                elif os.path.normcase(rel) not in staged_ci:
                    # 两边都过 normcase 再比（Windows 大小写不敏感文件系的保险）
                    why.append("该清单自己的文件没有随本次提交暂存——只有收尾提交"
                               "能借用它，清单收尾之后的改动请重开清单或立新清单")
                if why:
                    print("REGRESS-GUARD (warning): 信息里的清单号（%s）未被采信："
                          "%s" % (short, "；".join(why)), file=sys.stderr)
                    try:
                        record(regress_dir, "note", pid,
                               note="message_ref_rejected",
                               why="；".join(why)[:200])
                    except Exception:
                        pass
                    return None
                record(regress_dir, "note", pid, note="attribution_by_message_ref",
                       tightened="done+declared+manifest-staged")
                return (p, pid)
            return None

        def _attribute_mine(mine_list, staged):
            """归因（v1.86.2，088）：多活跃清单在场按 staged 交集选归因者。

            run8 双标本根治：旧 mine[0]（文件名倒序首个）与提交文件无关且不筛
            临行状态——planning 清单被路过盖 done（084）、真清单反漏盖
            （081/082/083）。planning（未临行）不参与交集归因；全无交集=异常态
            回退有 provisional 戳者保检查面（弱化不允许），再退旧序。

            批256（2026-12-11，006/005 劫持实证回写）：done 清单不在活跃集
            （上游 active 词表），其收尾提交在场时归因候选只剩邻居——兜底曾落
            blocked 清单＝一个挂起任务冻结全仓提交。顺序改为：
              证据（打分）→ 信息清单号（仅限 done 清单的收尾提交，见
              _message_ref_done）→ provisional → 第一个非 planning/blocked →
              planning → 全是 blocked 时给指引起拦。planning 仍是最后的锚
              （原行为）；blocked 永不当锚。"""
            staged_set = {s.replace(os.sep, "/") for s in staged}
            best, best_n, best_bsize = None, 0, 0
            for p, mid in mine_list:
                parsed = parse_frontmatter(p) or {}
                if str(parsed.get("status") or "") == "planning":
                    continue
                declared = set(_in_commit_space(get_all_changed_files(p)))
                # 批217：计分走 _attribution_score（排除通用件倾斜）；
                # 平手（score>0）取声明边界更小者——更专属=更可能真属主；
                # 再平手（含 score==0 纯通用件提交）按 id 字典序=全序终判，
                # 磁盘枚举序任意性彻底出局（顾问①）；docs 类清单基名剔除
                # 残余风险记档不修（顾问②，回退链兜底）
                n, bsize = _attribution_score(declared, staged_set)
                if (n > best_n
                        or (n == best_n and n > 0 and best
                            and bsize < best_bsize)
                        or (n == best_n and best and bsize == best_bsize
                            and mid < best[1])):
                    # review54-2.8.50 #5：id 终判只在边界规模相同时生效——
                    # 否则窄者先遍历时宽者靠字典序反超精准属主
                    best, best_n, best_bsize = (p, mid), n, bsize
            # 批256：证据优先。只有「无胜者」或「胜者是 blocked」时，信息里
            # 的清单号才有发言权（且只认 done 清单的收尾提交）
            best_blocked = bool(best) and str(
                (parse_frontmatter(best[0]) or {}).get("status") or ""
            ) == "blocked"
            if best is None or best_blocked:
                ref = _message_ref_done(mine_list)
                if ref:
                    return ref
            if best:
                return best
            for p, mid in mine_list:
                # 批256 返修（S18/S19）：--provisional 临行后又 --block 的清单，
                # provisional 块还在（_set_blocked 只改 status 行）——status 已是
                # blocked 的不得再因旧戳当兜底锚，与「blocked 永不当锚」同一劫持面
                parsed = parse_frontmatter(p) or {}
                if parsed.get("provisional") and str(
                        parsed.get("status") or "") != "blocked":
                    return (p, mid)
            # 修复（055/056 标本）：fallback 不落 planning——planning 清单未临行、
            # 边界不含实施文件，落上去必然 untracked 误拦（归因到 044 拼音计划实证）。
            # 批256：也不落 blocked——blocked 是别的任务在等人类，劫持它当归因锚
            # ＝一个挂起任务冻结全仓提交（006/005 实证）。
            for p, mid in mine_list:
                if str((parse_frontmatter(p) or {}).get("status") or "") not in (
                        "planning", "blocked"):
                    return (p, mid)
            # 候选只剩 planning/blocked：planning 留作最后的锚（原行为——只有
            # planning 时原版落 mine_list[0]）；全是 blocked 才给指引起拦（fail-closed）
            for p, mid in mine_list:
                if str((parse_frontmatter(p) or {}).get("status") or "") == "planning":
                    return (p, mid)
            # commit_blocked 事件锚（gate_registry 对账）：reason="attribution_no_anchor"
            record(regress_dir, "commit_blocked", "",
                   reason="attribution_no_anchor")
            emit_block(
                "提交被拦：这份提交找不到能归属的清单——仓库里未完成的清单只剩 "
                "blocked（等人类），或信息里的清单号未被采信（原因见上方 warning）。\n\n"
                "出路：\n"
                "  1. 本提交是某个已完成清单的收尾提交 → 信息里写它的清单号"
                "（如「（006）」），暂存它声明的实现文件，并把它自己的清单文件一并暂存"
                "（清单与代码不在同一个仓的嵌套布局下这条路走不通，直接走 2 或 3）；\n"
                "  2. 清单收尾之后又改了东西 → 先重开那份清单"
                "（plan_approve.py 清单路径 --reopen --reason …）或立新清单；\n"
                "  3. blocked 清单在等人类 → 解阻或收尾后，再提交它自己的文件。\n"
            )
            return mine_list[0]

        manifest, manifest_id = _attribute_mine(mine, _staged_list())
        # v2.0.0 批162：run 锚回填（清单 run: 字段 → 本轮把关全部事件；
        # 无 run 字段的零散任务不带——run_id 只在有 run 语义时出现）
        try:
            _RUN_ID["v"] = str((parse_frontmatter(manifest) or {}).get("run") or "")
        except Exception:
            _RUN_ID["v"] = ""
        if len(mine) > 1:
            record(regress_dir, "note", manifest_id,
                   note="co_active", co_active=len(mine),
                   attributed=manifest_id or "planning_fallback")
        _NOTIFY_STATE["manifest_id"] = manifest_id  # blocked 推送带清单号

        # ─── 2.6 提交信息早查（v1.87.1，092）────────────
        # 行业空白位（探子 2026-09-21：无人做信息-实况对账）+077 标本（信息宣称
        # 536/536+3 用例而树里没有，溜一周）。晚查（行尾计数对账）挂 pass 路径——
        # 需门禁实测数。
        _msg = _message_from_cmd(raw_input)
        if _msg:
            _mtier = str((parse_frontmatter(manifest) or {}).get("tier") or "")
            _short = manifest_id.rsplit("-", 1)[-1] if manifest_id else ""
            # 前缀形态（（097 或 (097）即认——含「（097，附注）」实践形态；
            # 096 活体：发布道曾硬拦自家镜像消息，门禁侧 M 档同款误拦面
            _has_ref = (manifest_id and manifest_id in _msg) or bool(
                _short and re.search(r"[（(]" + re.escape(_short), _msg))
            if not _has_ref:
                if _mtier in ("M", "L"):
                    record(regress_dir, "commit_blocked", manifest_id,
                           reason="message_no_manifest_ref")
                    emit_block(
                        f"提交被拦：信息缺归因清单号（077 反谎报配套——git log 溯源锚）。\n\n"
                        f"归因清单 <id {manifest_id}>，信息中嵌入全 ID 或缩写"
                        f"「（{_short}）」形态即可。git log --grep 清单号=批的物理\n"
                        "提交秒查（我们直提 main，提交信息是唯一溯源面——top1 有 PR 层"
                        "放 PR body，拓扑不同）。"
                    )
                else:
                    record(regress_dir, "note", manifest_id,
                           note="message_no_manifest_ref_warn")
                    print(f"REGRESS-GUARD: ⚠️ 信息缺清单号 {manifest_id}（S/quick 档告警，"
                          "建议嵌入全 ID 或（缩写））", file=sys.stderr)
            if "<" in _msg or ">" in _msg:
                record(regress_dir, "commit_blocked", manifest_id,
                       reason="message_angle_bracket")
                emit_block(
                    "提交被拦：信息含尖括号 < 或 >。\n\n"
                    "运营实证双坑：边界守卫会把 <路径> 形态当重定向目标误判；"
                    "发布链路的文案约定同样禁尖括号。改用「路径」或（路径）形态。"
                )

    # ─── 批148：blast-radius 影响面门禁（tongtu 标本）────────
    # 跨端/高影响提交零风险信号的机器位（v1.66 影响面一次性扫描的升格）。
    # 插入位=归因之后/无清单早退之前——两条路径（有清单/无清单）都过本步。
    # bypass 窗口已在第 3 步短路放行——本步可逃=人裁阀+审计语义（同规则 A/B）。
    if isinstance(config, dict) and config.get("blast_radius") is not None \
            and not isinstance(config.get("blast_radius"), dict):
        print("REGRESS-GUARD (note): blast_radius 配置节须为对象——本步惰性跳过",
              file=sys.stderr)
    else:
        _br = _blast_radius_evaluate(config, project_dir, _staged_list())
        if _br and _br["mode"] == "hint":
            record(regress_dir, "commit_warned", manifest_id,
                   note="blast_radius_hint", units=_br["units"])
            print("REGRESS-GUARD (warning): 本次提交横跨 "
                  + "、".join(_br["units"])
                  + "——跨单元变更建议过影响面评审；config.json 配 "
                  "blast_radius 可开强制拦（docs/WORKFLOW.md 影响面层）",
                  file=sys.stderr)
        elif _br and _br["mode"] == "enforce":
            _br_u = _br["units"]
            if not manifest or not manifest_id:
                record(regress_dir, "commit_blocked", "",
                       reason="blast_radius_no_manifest", units=_br_u)
                emit_block(
                    "提交被拦：影响面横跨 " + "、".join(_br_u)
                    + " 但无活跃清单。\n\n"
                    "高影响/跨单元变更须 M 档清单承载（/regress-plan）——"
                    "影响面评审从口头约定变机器位。"
                )
            _br_fm = parse_frontmatter(manifest) or {}
            _br_tier = str(_br_fm.get("tier") or "").strip().upper()
            if _br_tier not in ("M", "L"):
                record(regress_dir, "commit_blocked", manifest_id,
                       reason="blast_radius_tier_floor", tier=_br_tier,
                       units=_br_u)
                emit_block(
                    "提交被拦：影响面横跨 " + "、".join(_br_u)
                    + "，归因清单 tier=" + (_br_tier or "?")
                    + " 低于影响面地板（M）。\n\n"
                    "升档 /regress-plan 或把提交拆成单单元——跨单元变更按 "
                    "M 档全套检查面对待（广度矩阵+验收入环+深查）。"
                )
            _br_sc_raw = _br_fm.get("impact_scope") or []
            _br_scope = {str(u).strip() for u in
                         (_br_sc_raw if isinstance(_br_sc_raw, list)
                          else str(_br_sc_raw).split(",")) if str(u).strip()}
            if not _br_scope:
                record(regress_dir, "commit_blocked", manifest_id,
                       reason="blast_radius_scope_missing", units=_br_u)
                emit_block(
                    "提交被拦：清单缺 impact_scope 声明。\n\n"
                    "frontmatter 加 impact_scope: [" + ", ".join(_br_u)
                    + "]（受影响单元清单）——跨端同窗口靠显式声明对账，"
                    "不是靠记忆。"
                )
            _br_missing = [u for u in _br_u if u not in _br_scope]
            if _br_missing:
                record(regress_dir, "commit_blocked", manifest_id,
                       reason="blast_radius_scope_mismatch",
                       missing=_br_missing, units=_br_u)
                emit_block(
                    "提交被拦：impact_scope 未覆盖检出单元："
                    + "、".join(_br_missing) + "。\n\n"
                    "补声明（frontmatter impact_scope）或拆分提交——"
                    "声明面必须覆盖全部实际触碰单元。"
                )
            # 高影响路径删除提示（「只扩不缩」类契约的提示位——记不拦）
            try:
                _br_del = [ln.strip().replace(os.sep, "/") for ln in subprocess.run(
                    ["git", "-C", project_dir, "diff", "--staged",
                     "--diff-filter=D", "--name-only"],
                    capture_output=True, text=True, timeout=10
                ).stdout.splitlines() if ln.strip()]
                _br_del = [f for f in _br_del
                           if any(_br_path_matches(f, p)
                                  for p in _br["high_impact"])]
                if _br_del:
                    record(regress_dir, "commit_warned", manifest_id,
                           note="blast_radius_deletion", files=_br_del[:5])
                    print("REGRESS-GUARD (warning): 高影响路径有 staged 删除："
                          + "、".join(_br_del[:3])
                          + "——契约类路径只扩不缩，删除请三思（已留痕不拦）",
                          file=sys.stderr)
            except Exception:
                pass  # 删除检测是增强：失败不影响门禁主判定
            record(regress_dir, "note", manifest_id,
                   note="blast_radius_passed", units=_br_u)

    if not manifest:
        if others:
            # 我无清单、他会话有活跃清单：只拦真冲突（staged 撞其清单文件），
            # 否则放行+警示——他人清单不再挡我的提交（标本1 根治）
            try:
                clash = sorted({s.replace(os.sep, "/") for s in _staged_list()}
                               & _others_files())
            except Exception as e:
                record(regress_dir, "error", "", error=f"diff analysis failed: {e}")
                emit_block(
                    f"git diff 分析失败：{e}\n\n"
                    "fail-safe 原则：阻断 commit。请检查 git 状态后重试。"
                )
            ids = ", ".join(oid or os.path.basename(p) for p, oid in others[:3])
            if clash:
                files_str = "\n  ".join(clash)
                record(regress_dir, "commit_blocked", "",
                       reason="cross_session_clash", clash_files=clash,
                       foreign=ids, session=my_sid)
                emit_block(
                    f"commit 被阻断。以下 staged 文件在他会话的活跃清单内"
                    f"（跨会话文件冲突——各自分支都对，合到一起才现形）：\n"
                    f"  {files_str}\n\n对方清单：{ids}\n\n"
                    "· 与该会话串行作业，或让人类仲裁归属\n"
                    "· 该会话已死？哨兵视图确认后收尾其清单或重盖 session 戳：\n"
                    "  python3 hooks/scripts/lib/sentinel.py\n"
                    "· 确要抢收：/regress-bypass <分钟>（限时赦免，赦后记债）"
                )
            record(regress_dir, "commit_passed", "",
                   runner="none", passed=0, total=0,
                   note="foreign_active_manifest_untouched", foreign=ids)
            _mark_expected(regress_dir, "gated")
            emit_warn(
                f"其他会话有活跃清单（{ids}），但不涉本次提交文件——已放行"
                "（会话作用域 v1.34：他人清单不再挡你的提交）。")
        else:
            # 没有活跃清单 → 放行，但要记录（否则 history 永远空）
            record(regress_dir, "commit_passed", "",
                   runner="none", passed=0, total=0,
                   note="no_active_manifest")
            _mark_expected(regress_dir, "gated")
            emit_pass()

    # ─── 4.5 全貌层两规则（v1.40：理解是强制产物）────────
    # 病例：028 新增桥脚本（模块结构变更）而卡片 8 天未回写，两批跳过 finish
    # 卡片步骤，无机器拦——纪律位升机器位。对标 spec-first：理解必须落产物。
    def _scan_ok(v):
        v = str(v or "").strip()
        return bool(v) and "{{" not in v and v.upper() != "TODO"

    _mp_scan = parse_frontmatter(manifest) or {}
    _tier = str(_mp_scan.get("tier") or "").strip().upper()
    # 批155 fail-closed：tier 缺失/非法静默滑出验收网（既非 M/L 也非 S）
    # =fail-open 洞——视为 M（最严侧）+留痕。存量清单均带合法 tier，无追溯冲击。
    if _tier not in ("S", "M", "L"):
        record(regress_dir, "note", manifest_id,
               note="tier_missing_assumed_m", raw_tier=_tier[:8])
        _tier = "M"

    # 规则A（仅 M/L——S 档轻量合法不背全貌仪式）：scan 三行 + understood_intent 三件
    if _tier in ("M", "L"):
        _missing = [k for k in ("entry", "test", "card")
                    if not _scan_ok((_mp_scan.get("scan") or {}).get(k))]
        _ui = _mp_scan.get("understood_intent")
        _ui_ok = (isinstance(_ui, dict) and
                  all(_scan_ok(_ui.get(k)) for k in ("复述", "边界", "判据")))
        if _missing or not _ui_ok:
            record(regress_dir, "commit_blocked", manifest_id,
                   reason="scan_missing", missing=_missing,
                   ui_ok=bool(_ui_ok), tier=_tier)
            emit_block(
                f"M/L 档清单缺全貌产物（v1.40 规则A）：<id {manifest_id}>\n\n"
                + (f"· scan 三行缺项：{', '.join(_missing)}\n" if _missing else "")
                + ("" if _ui_ok else "· understood_intent 须三件（复述/边界/判据），"
                   "空值/占位不算\n")
                + "\n补法：清单 frontmatter 加\n  scan:\n    entry: <入口在哪>\n"
                  "    test: <测试怎么跑>\n    card: <动的是哪张模块卡>\n"
                  "  understood_intent:\n    复述/边界/判据 各一行非空\n"
                  "（对标 spec-first：理解是强制产物——看不全就对不准）",
                reason_key="scan_missing"
            )

    # 规则B（全档含 S/quick——结构变更本就不是轻量内部，028 标本即 S 可绕的洞）：
    # staged 有结构性增删改名（ADR；tests/docs/md 是模块元数据豁免）→ 卡片须随同 staged
    try:
        import subprocess as _sp
        _r = _sp.run(["git", "-C", project_dir, "diff", "--staged",
                      "--diff-filter=ADR", "--name-only", "-z"],
                     capture_output=True, text=True, timeout=10)
        _ad = [f for f in (_r.stdout.split("\0") if _r.returncode == 0 else [])
               if f and not f.replace(os.sep, "/").startswith(".regress/")
               and not f.replace(os.sep, "/").startswith("tests/")
               and not f.replace(os.sep, "/").startswith("docs/")
               and not f.endswith(".md")]
    except Exception:
        _ad = []
    if _ad:
        _card_path = os.path.join(regress_dir, "product-arch.md")
        _card_staged = any(
            s.replace(os.sep, "/") == ".regress/product-arch.md"
            for s in filter_files(get_staged_files(project_dir)))
        # 显式豁免位（FP1 rescue）：纯脚手架确不需进卡，清单声明并写明理由
        _sync_exempt = (_mp_scan.get("scan") or {}).get("card_sync") is False
        if os.path.exists(_card_path) and not _card_staged and not _sync_exempt:
            record(regress_dir, "commit_blocked", manifest_id,
                   reason="card_stale", structural=_ad[:6], tier=_tier or "S?")
            emit_block(
                f"模块结构变更而卡片未同步（v1.40 规则B）：<id {manifest_id}>\n\n"
                f"结构性增删/改名：\n  {chr(10).join(_ad[:6])}\n\n"
                "模块卡片是活档案（.regress/product-arch.md）——结构变了卡片要跟着动"
                "（finish 步骤 4），本次提交未包含卡片变更。\n"
                "· 补法：更新对应模块卡（能力增行/缺口增删）后一并 staged\n"
                "· 纯脚手架确不需进卡：清单 scan 加 card_sync: false 并写明理由"
            )
        elif not os.path.exists(_card_path):
            # 无卡片的盲区（顾问补强）：不拦（未接入产品层），但警示留痕
            record(regress_dir, "commit_warned", manifest_id,
                   note="structural_change_without_cards", structural=_ad[:6])
            print(f"REGRESS-GUARD (warning): 结构性变更（{len(_ad)} 文件）但项目无模块卡片——"
                  "建议 /regress-init 建产品层（全貌是强制产物的起点）", file=sys.stderr)

    # ─── 4.6 静态门禁编排（批253 A1）的前置数据 ─────
    # 触发表数据一次取齐：staged 全量 + diff 文本（rollback 逃逸面/self_review/
    # 4.7 供应链扫描共用）
    try:
        import subprocess as _sp2
        _dr = _sp2.run(["git", "-C", project_dir, "diff", "--staged", "-U0"],
                       capture_output=True, text=True, timeout=10)
        _diff_text = _dr.stdout if _dr.returncode == 0 else ""
        _staged_all = filter_files(get_staged_files(project_dir))
    except Exception:
        _diff_text, _staged_all = "", []

    # ─── 4.7 供应链（v1.42：门禁只验测试不够，还要验安全）───
    # secrets：gitleaks-lite 扫 staged 新增行（历史密钥是全仓审计工具的职责）
    # deps：锁文件 staged 才触发 npm audit --json（顾问修正：解析漏洞计数，
    #       exit code 不可信）——infra 失败 fail-open（warn+留痕），
    #       findings fail-closed（high/critical 才拦）
    _sc_cfg = config.get("supply_chain") or {}
    if _sc_cfg.get("secrets", True):
        try:
            from secret_scan import scan_added_lines
            _hits = scan_added_lines(_diff_text,
                                     allowlist=_sc_cfg.get("allowlist") or ())
        except Exception:
            _hits = []
        if _hits:
            record(regress_dir, "commit_blocked", manifest_id,
                   reason="secret_leak",
                   hits=[list(h[:3]) for h in _hits[:5]])
            _hit_str = "\n".join(f"  · {n} {f}:{ln} {s}" for n, f, ln, s in _hits[:5])
            emit_block(
                f"staged 新增行疑似密钥泄漏（v1.42 供应链层）：<id {manifest_id}>\n\n"
                f"{_hit_str}\n\n"
                "· 真密钥：撤销轮换（进了 git 历史就算删了也已泄漏），用 env/凭据库\n"
                "· 文档示例/教学串：config supply_chain.allowlist 加值\n"
                "· 确要提交：/regress-bypass <分钟>（限时赦免+审计留痕）"
            )

    if _sc_cfg.get("deps", True):
        _lock_bases = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                       "poetry.lock", "go.sum", "Cargo.lock")
        # 原始 staged（不经 filter_files——它会滤 .md/test/锁类"噪音"，锁恰是本规则的靶）
        _locks = [s for s in get_staged_files(project_dir)
                  if os.path.basename(s) in _lock_bases
                  or s.replace(os.sep, "/").startswith("requirements")]
        if any(os.path.basename(ln) == "package-lock.json" for ln in _locks):
            import subprocess as _sp3
            _tmo = float(os.environ.get("RG_AUDIT_TIMEOUT_S", "60"))
            try:
                _ar = _sp3.run(
                    [os.environ.get("RG_NPM_CMD", "npm"), "audit", "--json",
                     "--package-lock-only"],
                    cwd=project_dir, capture_output=True, text=True, timeout=_tmo)
                _vulns = ((json.loads(_ar.stdout or "{}").get("metadata") or {})
                          .get("vulnerabilities") or {})
                _hi = int(_vulns.get("high", 0)) + int(_vulns.get("critical", 0))
                if _hi > 0:
                    record(regress_dir, "commit_blocked", manifest_id,
                           reason="deps_vulnerable", high=_hi,
                           total=_vulns.get("total", 0))
                    emit_block(
                        f"依赖存在 { _hi } 个 high/critical 已知漏洞"
                        f"（v1.42 供应链层）：<id {manifest_id}>\n\n"
                        f"npm audit 汇总：{json.dumps(_vulns, ensure_ascii=False)}\n"
                        "· npm audit 逐条看影响路径，升级或豁免有据后重试\n"
                        "· 误报/暂不修：config supply_chain.deps=false（降级要写明理由）"
                    )
            except Exception as _e:  # 工具缺/超时/JSON 坏/网络败（SystemExit 不受捕）
                record(regress_dir, "commit_warned", manifest_id,
                       note="deps_audit_infra_fail", error=str(_e)[:80])
                print(f"REGRESS-GUARD (warning): npm audit 未完成（{_e.__class__.__name__}）"
                      "——infra fail-open 放行，findings 才 fail-closed", file=sys.stderr)
        elif _locks:
            print(f"REGRESS-GUARD (warning): 锁文件变更（{os.path.basename(_locks[0])}）"
                  "但该生态审计器 v1 未接入（仅 npm）——建议人工审计", file=sys.stderr)

    # ─── 4.8 静态门禁编排（批253 A1：v1.41 收官两规则 + v1.55 验收入环 +
    # 105 行尾计数前移到测试之前；正式提交与 --precheck 共用同一编排函数，
    # 检查项按构造一致）─────
    # 插入位=供应链之后：secrets/deps 违规（safety 类）仍先于形式缺失报出
    # （原顺序语义不变）。多处不符一次列全：每项各记一条 commit_blocked
    # （字段不变，事件只增不改），对模型只出一份合并话术，最终仍 exit 2——
    # 静态有失败不启动测试（通途 98 次完整跑全套 15.5h、约 37% 跑完才被拦
    # 的根治）。
    _static_v, _acceptance_state_v = _static_gate(
        manifest, manifest_id, _tier, _mp_scan, project_dir,
        _message_from_cmd(raw_input),
        diff_text=_diff_text, staged_all=_staged_all)
    if _static_v:
        # 批253 A1 + review54-2.8.50 #1：逐条 record 后立即消费放行牌——
        # 休眠规则（note_block 置位 _PASS）只豁免它自己那一条，不得让
        # emit_block 顶头的 consume_pass 把整批未休眠违规一起放行。
        blocking = []
        for _sv in _static_v:
            record(regress_dir, "commit_blocked", manifest_id,
                   reason=_sv["reason"], **_sv["record"])
            try:
                from gate_dormancy import consume_pass as _static_consume
                _suppressed = bool(_static_consume())
            except Exception:
                _suppressed = False
            if not _suppressed:
                blocking.append(_sv)
        if blocking:
            emit_block(_merge_violations(blocking),
                       reason_key=blocking[0]["reason"])

    # ─── 5. staged 文件在清单内？──────────────────────
    try:
        # 批246：声明路径换到提交所在仓的路径空间（regress-guard/x 按 x 计）
        manifest_files = _in_commit_space(get_all_changed_files(manifest))
        staged = _staged_list()
        # 批165：boundary.include 通纳入——此前与 Edit 面分叉（boundary_guard
        # 认通配、此处只认精确 file: 集），机械清理批被迫逐条枚举 35 文件
        # 入册（163 活体）。staged 命中通配视同在册（track 回写出口不变）。
        _inc = _manifest_include_pats(manifest)
        if _inc:
            _vt, _vpref, _vnew = _vision()
            manifest_files = manifest_files + [
                s for s in staged
                if _bg_path_matches(s.replace(os.sep, "/"), _inc, [])
                or (_vpref and _bg_path_matches(_vpref + s.replace(os.sep, "/"), _inc, []))]
        untracked = find_untracked_changes(staged, manifest_files)
    except Exception as e:
        record(regress_dir, "error", manifest_id, error=f"diff analysis failed: {e}")
        emit_block(
            f"git diff 分析失败：{e}\n\n"
            "fail-safe 原则：阻断 commit。请检查 git 状态后重试。"
        )

    # 5.4 跨会话冲突（v1.34）：先于 untracked 检查——否则"不在清单中"的提示
    # 会误导去 /regress-track 把他人文件认领进我的清单（方向反了）
    if my_sid and others:
        clash = sorted({s.replace(os.sep, "/") for s in staged} & _others_files())
        if clash:
            files_str = "\n  ".join(clash)
            ids = ", ".join(oid or os.path.basename(p) for p, oid in others[:3])
            record(regress_dir, "commit_blocked", manifest_id,
                   reason="cross_session_clash", clash_files=clash,
                   foreign=ids, session=my_sid)
            emit_block(
                f"commit 被阻断。以下 staged 文件同时在他会话的活跃清单内"
                f"（跨会话文件冲突——各自分支都对，合到一起才现形）：\n"
                f"  {files_str}\n\n对方清单：{ids}\n\n"
                "· 与该会话串行作业，或让人类仲裁归属\n"
                "· 该会话已死？哨兵视图确认后收尾其清单或重盖 session 戳：\n"
                "  python3 hooks/scripts/lib/sentinel.py\n"
                "· 确要抢收：/regress-bypass <分钟>（限时赦免，赦后记债）"
            )

    if untracked:
        files_str = "\n  ".join(untracked)
        msg = (f"commit 被阻断。以下 staged 文件不在回归清单中：\n"
               f"  {files_str}\n\n"
               f"请先运行 /regress-track 回写，或 git reset 撤销。\n清单：{manifest}")
        record(regress_dir, "commit_blocked", manifest_id,
               reason="untracked_files", untracked_files=untracked)
        if strict:
            emit_block(msg)
        else:
            emit_warn(msg)

    # v2.8.40 批243：修 bug 的批次不带回归测试——只提示不拦（第 3 批预审转来的顾问建议）。
    # 修 bug 却不带回归测试危害最大，而成本只是一条测试。不拦的理由：测试与实现写在
    # 同一个提交里时红证配不上对，硬拦会让豁免泛滥——先提示，豁免率过三成再议。
    # 「修 bug」靠需求文本里的词认：漏认只是少一句提示。
    try:
        _bugfix = bool(re.search(r"修复|修\s*bug|bug\s*修复|缺陷|根治|修正",
                                 str((parse_frontmatter(manifest) or {}).get("requirement") or "")))
        _has_test = any(re.search(r"(^|/)(tests?|spec|__tests__)/|(^|/)test_[^/]*\.py$|_test\.py$"
                                  r"|\.test\.|\.spec\.", s) for s in _staged_unfiltered())
        if _bugfix and not _has_test:
            record(regress_dir, "note", manifest_id, note="bugfix_without_test")
            print("REGRESS-GUARD (note): 这批的需求写着修 bug，但暂存里没有测试文件——"
                  "修 bug 却不带回归测试，下次同一个 bug 还会回来。建议补一条能在旧代码上"
                  "变红的测试（/regress-verify 的传感器标定一节有红证工具）。不拦，留痕。",
                  file=sys.stderr)
    except Exception:
        pass    # 提示是增强

    # ─── 5.5 脆弱点挂牌检查（公理一：未挂牌的脆弱点才是真正的未知风险）──
    fps = get_fragile_points(manifest)
    open_fps = [fp for fp in fps if str(fp.get("status", "open")).lower() == "open"]
    flagged_fps = [fp for fp in fps if str(fp.get("status", "")).lower() == "flagged"]
    if open_fps:
        lines = "\n  ".join(
            f"{fp.get('id', '?')} [{fp.get('kind', '?')}] {fp.get('description', '')}"
            for fp in open_fps
        )
        msg = (
            f"commit 被阻断。清单有 {len(open_fps)} 个脆弱点未挂牌（status: open）：\n"
            f"  {lines}\n\n"
            "公理一：成功不是跑通，而是所有已知脆弱点被锁死或显式挂牌。\n"
            "每个脆弱点二选一后回写清单：\n"
            "  - locked：verify 命令实测通过（跑 /regress-verify 或手动执行后回写）\n"
            "  - flagged：显式带病挂牌（description 里写明知悉的原因）"
        )
        record(regress_dir, "commit_blocked", manifest_id,
               reason="fragile_point_open",
               fragile_ids=[fp.get("id", "?") for fp in open_fps])
        if strict:
            emit_block(msg)
        else:
            emit_warn(msg)
    elif flagged_fps:
        # 带病挂牌 = 显式知情，放行但留痕（不刷屏，stderr 一行）
        print(
            f"REGRESS-GUARD: ⚠️ {len(flagged_fps)} 个脆弱点带病挂牌（flagged）随本提交入库："
            + ", ".join(fp.get("id", "?") for fp in flagged_fps),
            file=sys.stderr,
        )

    # ─── 5.6 证据律复验（公理一：locked = verify 现在能过，不是曾经能过）──
    #      locked 是唯一宣称"已锁死"的状态——门禁处机器复跑 verify 命令，
    #      AI 自封的 locked 不算数。无 verify 命令的 locked = 证据链缺环（警告）。
    #      感官分支（v1.19 AVS 公理三）：verify 以 human_check: 开头的 locked 条目，
    #      机器验证"人确认过"这个事实的化石存在——不复跑感官（人只是传感器，
    #      传感器读数入档即证据）。
    import subprocess as _sp
    locked_no_verify = [
        fp for fp in fps
        if str(fp.get("status", "")).lower() == "locked" and not str(fp.get("verify") or "").strip().strip('"')
    ]
    for fp in locked_no_verify:
        print(
            f"REGRESS-GUARD: ⚠️ {fp.get('id', '?')} 自称 locked 但无 verify 命令——"
            f"证据链缺环，建议补命令（/regress-verify 拿证据）或改 flagged 显式挂牌",
            file=sys.stderr,
        )
    verify_failed = []

    # 感官分支：human_check 化石存在性检查
    human_fps = [f for f in fps
                 if str(f.get("status", "")).lower() == "locked"
                 and str(f.get("verify") or "").strip().startswith("human_check")]
    if human_fps:
        jevents = []
        try:
            with open(os.path.join(regress_dir, "journal", "events.jsonl"),
                      encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            jevents.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
        except (IOError, OSError):
            pass
        for fp in human_fps:
            vid = fp.get("id", "?")
            # 批241：读数必须写明「通过」。此前只看化石在不在——人回「不通过」
            # 同样能过门禁；缺结果字段的行也不默认通过（顾问预审：隔离而不是猜）。
            has = any(e.get("kind") == "human_check"
                      and e.get("manifest_id") == manifest_id
                      and e.get("vid") == vid
                      and str(e.get("result") or "").lower() == "pass"
                      for e in jevents)
            record(regress_dir, "fragile_verify", manifest_id, vid=vid, ok=has)
            if not has:
                verify_failed.append(
                    (vid, "human_check", "无 human_check 化石（人工确认未落产物）："
                     f'journal.py . add human_check '
                     f'\'{{"manifest_id":"{manifest_id}","vid":"{vid}","result":"pass"}}\''))

    for fp in [f for f in fps
               if str(f.get("status", "")).lower() == "locked"
               and str(f.get("verify") or "").strip().strip('"')
               and not str(f.get("verify") or "").strip().startswith("human_check")][:5]:  # 上限5条防门禁拖延
        vcmd = str(fp["verify"]).strip()
        # 批191：verify 是用户写的 shell 单行——win32 优先 Git for Windows
        # 自带的 bash（git 本是本插件硬前置）；无 bash 降级 cmd /c（POSIX
        # 元字符 $()/2>/dev/null 会失效，失败原因随 tail 证据可见）
        if sys.platform == "win32":
            _bash = _shutil.which("bash")
            _shell = [_bash, "-c"] if _bash else ["cmd", "/c"]
        else:
            _shell = ["bash", "-c"]
        try:
            r = _sp.run(_shell + [vcmd], capture_output=True, text=True,
                        timeout=15, cwd=project_dir)
            ok = r.returncode == 0
            tail = (r.stderr or r.stdout or "")[-150:].strip()
        except Exception as e:
            ok, tail = False, str(e)[:150]
        record(regress_dir, "fragile_verify", manifest_id,
               vid=fp.get("id", "?"), ok=ok)
        if not ok:
            verify_failed.append((fp.get("id", "?"), vcmd[:60], tail))
    if verify_failed:
        lines = "\n  ".join(
            f"{vid}: `{cmd}` → {tail or 'exit≠0（无输出）'}"
            for vid, cmd, tail in verify_failed
        )
        msg = (
            f"commit 被阻断。{len(verify_failed)} 个 locked 脆弱点门禁复验失败"
            f"（证据律：locked 意为 verify 此刻能过）：\n  {lines}\n\n"
            "修复后重试，或降级为 flagged 显式带病挂牌（写明知悉原因）。"
        )
        record(regress_dir, "commit_blocked", manifest_id,
               reason="fragile_verify_failed",
               failed_ids=[vid for vid, _, _ in verify_failed])
        if strict:
            emit_block(msg, reason_key="fragile_verify_failed")
        else:
            emit_warn(msg)

    # ─── 6. hook 自己跑测试 ───────────────────────────
    print("REGRESS-GUARD: 正在运行测试...", file=sys.stderr)
    # v1.85 测试结果缓存（074）：同树重试三跑全量是最大浪费；顾问裁=优化位非安全
    # 边界。命中只替代 6 节全量，6.5 验收入环照跑——验收读的是清单不是树。
    # ─── 批254（v2.8.51）纯文档跳全套 ────────────────────────────
    # 人类 2026-12-04 批准：暂存文件全部命中 test_runner.doc_only_paths 的提交
    # 不跑测试运行器（静态检查照旧）。不确定就全跑——分类器任何异常、删除/
    # 重命名/符号链接/子模块/合并进行态/暂存为空都不算纯文档（顾问预审同向）。
    # doc_only_mode=observe：只留痕照跑（上线观察期的回退位）。
    _doc = None
    try:
        from doc_only import classify as _doc_classify
        _doc = _doc_classify(project_dir, config)
    except Exception:
        _doc = None  # 分类是增强位：任何异常＝照跑全套
    if _doc and _doc.get("skip"):
        _cache_hit = {"result": {"status": "pass", "runner": "none",
                                 "passed": 0, "total": 0, "skipped": 0},
                      "key": "doc-only", "age_min": 0}
    elif _doc and _doc.get("would_skip"):
        record(regress_dir, "note", manifest_id, note="doc_only_observe",
               files=_doc.get("count"), mode=_doc.get("mode"))
        print("REGRESS-GUARD (note): 本提交为纯文档（observe 模式）——仍照跑全套；"
              "test_runner.doc_only_mode=skip 可跳过", file=sys.stderr)
    if not (_doc and _doc.get("skip")):
        _cache_hit = None
    _calib = False  # 批157：命中/未命中两路共读（commit_passed 的 note 字段）
    if not (_doc and _doc.get("skip")):  # 批254：纯文档跳过不再查缓存
        try:
            from test_cache import lookup as _tc_lookup
            _cache_hit = _tc_lookup(project_dir, regress_dir)
        except Exception:
            _cache_hit = None  # 缓存是增强不是依赖，任何异常=旁路
    if _cache_hit:
        result = dict(_cache_hit.get("result") or {})
        if _doc and _doc.get("skip"):
            # 批254：纯文档提交——没跑就没有实测数；事件 cached 记 "doc_only"，
            # 行尾计数对账豁免、盖章 test_result 如实写「未跑全套」
            result["cached"] = "doc_only"
            result["doc_only"] = True
            record(regress_dir, "note", manifest_id, note="doc_only_skip",
                   files=_doc.get("count"), mode="skip")
            print("REGRESS-GUARD: 📄 纯文档提交（{} 个暂存文件全部命中 "
                  "test_runner.doc_only_paths）——跳过全套，只做静态检查；"
                  "test_runner.doc_only_mode=observe 可改为只记录照跑".format(
                      _doc.get("count")), file=sys.stderr)
        else:
            result["cached"] = True
            print(f"REGRESS-GUARD: ♻️ 测试缓存命中（同一棵树 "
                  f"{str(_cache_hit.get('key'))[:8]}, {str(_cache_hit.get('age_min'))} 分钟前"
                  f"的通过结果）——跳过全量重跑；RG_TEST_CACHE=off 可关", file=sys.stderr)
    else:
        # ─── 批156 增量档（opt-in）：config test_runner.incremental ——
        # all-or-nothing 同名映射（任一无映射/共享夹具=全量现行为）；
        # 子集结果带 incremental 标记：不进缓存回放面（scope 隔离）+
        # 行尾计数对账豁免（子集数不假装全量数）+ 事件带 subset。
        _extra_args = None
        _incr_on = bool(((config.get("test_runner") or {})
                         .get("incremental")) is True) \
            if isinstance(config, dict) else False
        if _incr_on:
            try:
                from test_runner import map_incremental as _mi
                _vt, _vpref, _vnew = _vision()
                if _vnew and not _vision_enforced():
                    # 批246 影子：增量映射在这个布局下从未生效过（暂存清单恒空）。
                    # 第一次生效可能有预不见的误拦——先只记本来会跑什么，行为不变，
                    # config gate_vision.enforce 打开才真做（顾问预审）。
                    _would, _why = _mi(project_dir, _staged_for_mapping(), config)
                    record(regress_dir, "note", manifest_id, note="vision_shadow",
                           incremental=_would or [], why=_why)
                    _subset = None
                elif _vnew:
                    _subset, _why = _mi(project_dir, _staged_for_mapping(), config)
                else:
                    _subset, _why = _mi(project_dir, _staged_list(), config)
            except Exception:
                _subset, _why = None, "mapper-error"
            if _subset:
                # ─── 批157 周期校准位：full_every_n_commits=N（int≥2 生效）
                # 第 N 次增量机会放弃子集跑全量（Microsoft TIA 周期全量铁律）
                # ——同名映射改共享模块时非同名测试不跑的盲区，靠周期全量
                # 统计兜底。机会数=history 读时聚合（base_head 去重，顾问
                # 抓漏：amend/同树重试重复事件会让校准被无限推迟）。
                _fen = 0
                try:
                    _fen_v = ((config.get("test_runner") or {})
                              .get("full_every_n_commits") or 0)
                    _fen = int(_fen_v)
                except (TypeError, ValueError):
                    _fen = 0
                if _fen < 2:
                    _fen = 0  # 未配置/1=无效（1 等价关增量，直接别配）
                if _fen:
                    try:
                        from history import incremental_opportunities as _io
                        _opp = _io(regress_dir)
                    except Exception:
                        _opp = 0
                    if (_opp + 1) % _fen == 0:
                        _calib = True
                        print(f"REGRESS-GUARD: 校准位：第 {_opp + 1} 次增量机会"
                              f" → 本次跑全量（full_every_n_commits={_fen}）"
                              "——周期全量兜同名映射盲区，计数对账不豁免",
                              file=sys.stderr)
                if not _calib:
                    _extra_args = _subset
                    print(f"REGRESS-GUARD: 增量模式：映射 {_why} → 子集 "
                          f"{len(_subset)} 个测试文件——增量=快反馈位非验证"
                          "完备位，全量兜底=CI/哨兵轮", file=sys.stderr)
        try:
            result = run_tests(project_dir, extra_args=_extra_args)
        except Exception as e:
            record(regress_dir, "error", manifest_id, error=f"test_runner crashed: {e}")
            emit_block(
                f"测试运行器异常崩溃：{e}\n\n"
                "fail-safe 原则：阻断 commit。请检查测试运行器配置。\n"
                f"Traceback:\n{traceback.format_exc()[-500:]}"
            )
        if _extra_args and result.get("status") == "pass":
            result["incremental"] = True
            result["subset"] = len(_extra_args)
        # 批157 并行可见性（缓存未跑分支内，cached 不在此处出现）：
        # 生效一行；请求但 xdist 缺装 → 回退提示（优化位不拦提交）
        _par = result.get("parallel")
        if _par == "unavailable":
            print("REGRESS-GUARD: ⚠️ 并行档已请求但 pytest-xdist 未安装"
                  " → 串行回退（pip install pytest-xdist 可启用）", file=sys.stderr)
        elif _par:
            print(f"REGRESS-GUARD: 并行模式：pytest-xdist 生效（{_par}）",
                  file=sys.stderr)
    status = result.get("status", "fail")
    runner = result.get("runner", "unknown")

    if status == "pass":
        # ─── 批253 A2：测试通过即落缓存（任何后置检查之前）─────────
        # 病例（通途 2026-12-01）：行尾计数不符拦下时刚跑完的全套结果不落
        # 缓存，重试重跑全套（98 次完整跑 15.5h 的次因）。仍只认未命中缓存
        # 时的真跑通过；落账失败静默（增强位）。
        if not result.get("cached"):
            try:
                from test_cache import record as _tc_record
                _tc_record(project_dir, regress_dir, result,
                           scope="incremental" if result.get("incremental")
                           else None)
            except Exception:
                pass
        # ─── 6.4 held-out 验收门（v1.90.0，106：稳定性条件 1 补法）─────
        # 期望住工作区 .regress（树键排除面），束哈希钉基线——tests/ 可被
        # 本批合法改写（教坏面），held-out 期望只能显式 --refreeze（journal
        # 留痕）才许变=Goodhart 锁。只对触及 hooks/scripts 的批付束成本。
        try:
            _staged_now = [s.replace(os.sep, "/") for s in _staged_list()]
        except Exception:
            _staged_now = []
        _vt, _vpref, _vnew = _vision()
        if (_vnew and not _vision_enforced()
                and any(s.startswith(("hooks/", "scripts/")) for s in _staged_now)
                and os.environ.get("RG_HELDOUT", "").lower()
                not in ("off", "0", "false")):
            # 批246 影子：held-out 束的触发条件看的也是暂存清单，在这个布局下
            # 从未成立过。第一次生效前先只留痕，行为不变。
            record(regress_dir, "note", manifest_id, note="vision_shadow", heldout=True)
            print("REGRESS-GUARD (note): 提交触及 hooks——门禁此前在这个布局下看不见它，"
                  "held-out 束这次没跑（影子记录）。确认无误后在 .regress/config.json 的 "
                  "gate_vision 节写 enforce=true 放开。", file=sys.stderr)
            _staged_now = []
        if (any(s.startswith(("hooks/", "scripts/")) for s in _staged_now)
                and os.environ.get("RG_HELDOUT", "").lower()
                not in ("off", "0", "false")):
            try:
                # v1.92.8（119）：查找序列——仓根 scripts（源码态）→本目录
                # 平铺（部署态，install.sh 铺 heldout_gate.py 契约）。此前
                # 单路径在部署布局（平铺无 scripts/）解析到不存在路径，
                # exit 2 落 else 无痕放行——held-out 门部署态自 106 起空转。
                _root = os.path.dirname(os.path.dirname(
                    os.path.dirname(os.path.abspath(__file__))))
                _hg_cands = [
                    os.path.join(_root, "scripts", "heldout_gate.py"),
                    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "heldout_gate.py"),
                ]
                _hg_path = next((p for p in _hg_cands if os.path.exists(p)),
                                _hg_cands[0])
                _hr = subprocess.run(
                    [sys.executable, _hg_path,
                     "--project", str(project_dir)],
                    capture_output=True, text=True, timeout=180, cwd=_root)
                if _hr.returncode == 3:
                    record(regress_dir, "commit_blocked", manifest_id,
                           reason="heldout_regression")
                    emit_block(
                        "提交被拦：**held-out 基线退化**（冻结期望不再成立）。\n\n"
                        + (_hr.stderr or "").strip()[-600:]
                        + "\n\nheld-out 是门禁契约底线（稳定性条件 1，"
                        "docs/stability-conditions.md）：修复行为；确属期望"
                        "应演进，在批内说明后 python3 scripts/heldout_gate.py"
                        " --refreeze（journal 留痕）。"
                    )
                elif _hr.returncode == 4:
                    record(regress_dir, "commit_blocked", manifest_id,
                           reason="heldout_refreeze_needed")
                    emit_block(
                        "提交被拦：**held-out 场景束已变**（摘要不匹配）。\n\n"
                        "期望改动必须显式：python3 scripts/heldout_gate.py"
                        " --refreeze（journal 留痕）——不许静默改场景"
                        "（Goodhart 锁）。RG_HELDOUT=off 可临时跳过。"
                    )
                else:
                    _tail = (_hr.stderr or "").strip()
                    if _tail:
                        print(f"REGRESS-GUARD: {_tail[-200:]}", file=sys.stderr)
                    if _hr.returncode not in (0,):
                        # 119：非 0/3/4（脚本缺失/超时等 infra 错）不再无痕——
                        # held-out 失察的教训：fail-open 可以，失察不行。
                        record(regress_dir, "commit_warned", manifest_id,
                               note="heldout_unexpected", rc=_hr.returncode)
            except Exception as _he:
                record(regress_dir, "note", manifest_id,
                       note="heldout_error", error=str(_he)[:120])
                print(f"REGRESS-GUARD (warning): held-out 束故障 fail-open：{_he}",
                      file=sys.stderr)

        # ─── 6.5 验收入环（v1.55；批253 A1：判定已前移到静态编排函数——
        # 这里只留通过留痕与 S 档 hint，不再拦）─────────
        # 通过留痕（v1.60）：拦截/通过频次比 = FP2（✅ 自证谎报）要不要上
        # 验命令复跑执行器的决策数据——先有开火数据再谈执行器。
        if _tier in ("M", "L") and str((_mp_scan or {}).get("mode") or "") != "quick":
            _acc_present, _acc_total, _acc_open = _acceptance_state_v
            if _acc_present and _acc_total and not _acc_open:
                record(regress_dir, "acceptance_passed", manifest_id,
                       rows=_acc_total, tier=_tier)
        elif _tier == "S" and str((_mp_scan or {}).get("mode") or "") != "quick":
            # 批153：S 档验收一行 hint——豁免≠零可见性（plan「验收一行」约定
            # 的机器位）。零判据行只 warn 留痕不拦（与批148 阶梯默认同形态；
            # quick 已有 locked 脆弱点+verify 轨道不叠加）。
            try:
                _present, _rows = ears_extract(manifest)
                if not _rows:
                    record(regress_dir, "commit_warned", manifest_id,
                           note="s_tier_no_acceptance_hint")
                    print("REGRESS-GUARD (warning): S 档清单无验收判据行"
                          "（plan 约定「验收一行」）——补 "
                          "「- When…则…（验：命令）」单行即消"
                          "（hint 不拦，观察位统计）", file=sys.stderr)
            except Exception:
                pass  # hint 是增强：失败静默，不影响门禁主判定
        passed = f"{result['passed']}/{result['total']}"
        # v1.95.0（123）：skipped 可见性——分母已含 skipped（test_runner 对齐
        # jest 语义），这里补留痕+注记；M/L 盖章拦截在 done 戳前。
        _skip_n = int(result.get("skipped") or 0)
        if _skip_n:
            record(regress_dir, "note", manifest_id,
                   note="test_skipped_present", skipped=_skip_n, runner=runner)
            print(f"REGRESS-GUARD (note): 跳过不是通过——实测 {passed} 另有 "
                  f"{_skip_n} skipped（已留痕；M/L 盖章或借号将被拦，"
                  "config test_runner.allow_skips=true 可显式承认）",
                  file=sys.stderr)
        # 行尾计数对账（v1.87.1，092 晚查）：「；N/N」结尾=套件计数宣称（家规
        # 形态）——077 的「536/536」正是此形态，当场会被拦。非行尾 N/N（如
        # 「清单健康 59/59」作用域计数）只告警留痕（090 不误伤）。
        # 批156：incremental 子集计数与全量宣称天然不符——硬对账豁免+留痕
        # （诚实面=事件可查，不假装子集数是全量数）。
        _msg_late = _message_from_cmd(raw_input)
        _marker = re.search(r"[；;]\s*(\d+)\s*/\s*(\d+)\s*$", _msg_late.strip())
        if _marker and result.get("doc_only"):
            # 批254：纯文档提交没跑测试，行尾计数无从对账——豁免+留痕（不假装）
            record(regress_dir, "note", manifest_id,
                   note="count_note_doc_only",
                   claimed=_marker.group(0))
        elif _marker and result.get("incremental"):
            record(regress_dir, "note", manifest_id,
                   note="count_note_incremental",
                   claimed=_marker.group(0),
                   subset=f"{result.get('passed')}/{result.get('total')}")
        elif _marker:
            _cp, _ct = int(_marker.group(1)), int(_marker.group(2))
            if not (_cp == result.get("passed") and _ct == result.get("total")):
                record(regress_dir, "commit_blocked", manifest_id,
                       reason="message_count_mismatch",
                       claimed=f"{_cp}/{_ct}",
                       actual=f"{result.get('passed')}/{result.get('total')}")
                emit_block(
                    f"提交被拦：信息行尾「；{_cp}/{_ct}」与门禁实测 "
                    f"{result.get('passed')}/{result.get('total')} 不符。\n\n"
                    "行尾「；N/N」是套件计数宣称（077 反谎报闸：信息宣称 536/536"
                    "而树里没有的那次，溜了一周）。改法：改成实测数，或去掉行尾"
                    "计数（作用域计数写中间位置不受此查）。"
                )
        else:
            _claims = re.findall(r"\d+\s*/\s*\d+", _msg_late)
            if _claims:
                record(regress_dir, "note", manifest_id,
                       note="message_count_claim", claims=_claims[:3])
            # message_no_count_claim（105）已由批253 A1 前移到静态编排——
            # 「信息有无行尾计数」不需要测试结果，测试后不再重复判。
        _attrib_status = str((parse_frontmatter(manifest) or {}).get("status") or "")
        if _attrib_status == "planning":
            # 未临行的计划不接 done 盖章（088：084 被路过盖章标本的兜底闸）
            record(regress_dir, "note", manifest_id,
                   note="planning_not_stamped")
            print("REGRESS-GUARD: 归因清单为 planning（未临行）——不盖 done，仅放行留痕",
                  file=sys.stderr)
        else:
            # v1.95.0（123）：跳过不是通过——M/L done 盖章时套件存在 skipped 即拦
            # （外部评审实证洞："1 passed, 1 skipped"曾被盖成全过）。逃生三路：
            # config test_runner.allow_skips=true（xfail 型项目显式承认）/
            # S 档 / quick 模式——与验收入环同构的豁免面。
            # 批256 返修2（S21）：检查在 done/非 done 分叉之前——借号路径上的
            # done 是会话手写的，收尾提交正是让它在历史上变成 done 的那次提交，
            # 先手写 done 再借号不得绕过本闸。
            if (_skip_n and _tier in ("M", "L")
                    and str((_mp_scan or {}).get("mode") or "") != "quick"
                    and (config.get("test_runner") or {}).get("allow_skips") is not True):
                record(regress_dir, "commit_blocked", manifest_id,
                       reason="done_with_skips", skipped=_skip_n, tier=_tier)
                emit_block(
                    f"提交被拦：M/L 盖章 done 但套件存在 {_skip_n} 个 skipped"
                    f"（跳过不是通过，v1.95.0）：<id {manifest_id}>\n\n"
                    "实测 " + passed + f" + {_skip_n} skipped——skipped 的用例"
                    "既没证明也没证伪，盖全过章=纸面反馈（外部评审实证洞："
                    "1 passed+1 skipped 曾被报成 1/1 全过）。\n\n"
                    "放行路径（三选一）：\n"
                    "  ① 让跳过变成明确判据：修掉 skip（过时用例删除/条件修复）\n"
                    "  ② config test_runner.allow_skips=true——xfail 型项目显式"
                    "承认（开着即负债，review 时会看到）\n"
                    "  ③ S 档/quick 模式清单（豁免面与验收入环一致）"
                , "done_with_skips")
            if _attrib_status == "done":
                # 批256 返修（S2 主会话实证）：借号放行不重复盖章——收尾提交刚把
                # 这份 done 清单提交出去，update_frontmatter 若再写它，文件当场变脏
                # （1183→1192 字节；重排 YAML 还会剥引号、丢字段）。清单文件保持
                # 提交时的样子，只记一条 note 留痕
                record(regress_dir, "note", manifest_id,
                       note="done_not_restamped")
            else:
                try:
                    update_frontmatter(manifest, {
                        "status": "done",
                        "test_verified_by": "hook",
                        "test_result": ("纯文档提交未跑全套（doc_only，静态检查通过）"
                                        if result.get("doc_only") else
                                        f"{passed} passed"
                                        + (f"，{_skip_n} skipped" if _skip_n else "")),
                    })
                except Exception as e:
                    # 写清单失败不阻断（测试已通过，清单写入是辅助记录）
                    print(f"REGRESS-GUARD: ⚠️ 清单更新失败（不影响放行）: {e}",
                          file=sys.stderr)
        record(regress_dir, "commit_passed", manifest_id,
               runner=runner, passed=result.get("passed"), total=result.get("total"),
               base_head=_git_head_sha(), coverage_pct=result.get("coverage_pct"),
               cached=("doc_only" if result.get("doc_only")
                       else bool(result.get("cached"))),
               cache_key=(str(_cache_hit.get("key")) if _cache_hit else None),
               incremental=bool(result.get("incremental")),
               subset=result.get("subset"),
               parallel=result.get("parallel"),
               commit_repo=(_vpref or None),
               note=("full_calibration" if _calib else None))
        # 缓存落账已前移到 pass 分支开头（批253 A2：后置检查拦下时刚跑完的
        # 结果也要落缓存——074 落账位在 commit_passed 之后是重跑次因）。
        # v1.71 待决自动回流（run4 R3）：同清单过门禁=该清单的 blocked 告警自然
        # 闭环——唯一自动策略（顾问禁令：不跨策略不批量不推断，只 resolve 同 ref
        # 未决）；resolved 单列不进误报率分母（校准口径 human-only 不变）。
        try:
            from pending import resolve_by_ref
            _n = resolve_by_ref(manifest_id, outcome="resolved")
            if _n:
                print(f"REGRESS-GUARD: 待决自动回流 {_n} 笔"
                      f"（同清单 {manifest_id} 过门禁 → 闭环）", file=sys.stderr)
        except Exception:
            pass  # 回流是增强不是依赖
        cov_note = f"，覆盖率 {result['coverage_pct']}%" if result.get("coverage_pct") is not None else ""
        # 批256 返修2：借号归因时清单本来就是 done、未重复盖章——「已标记」
        # 不再准确，最小订正（仓内测试对原话术无钉）
        _done_note = ("清单为 done（借号归因，保持收尾时原样）"
                      if _attrib_status == "done" else "清单已标记 done")
        if result.get("doc_only"):
            print("REGRESS-GUARD: ✅ 纯文档提交——未跑全套（静态检查通过），"
                  + _done_note, file=sys.stderr)
        else:
            print(f"REGRESS-GUARD: ✅ 测试通过 ({passed}){cov_note}，" + _done_note,
                  file=sys.stderr)
        _mark_expected(regress_dir, "gated")
        emit_pass()

    elif status == "skip":
        # 无测试运行器 → 活跃清单存在但缺 runner：这仍需人工确认，阻断
        mstatus = get_manifest_status(manifest)
        # quick 豁免（v1.37，P1#19）：mode: quick = 机器判据达标的小改动
        # （≤3文件/纯内部/无环境变更），runner 缺失 warn 放行留痕——
        # 塌方曲线的修复方向是"豁免留痕可审计"，不是"伪装 full 被绕过"
        # 顾问防线：豁免本身过机器校验——清单实际文件数 >3 则豁免不成立
        _mp = parse_frontmatter(manifest) or {}
        _quick_files = len(get_all_changed_files(manifest))
        if str(_mp.get("mode") or "") == "quick" and _quick_files <= 3:
            record(regress_dir, "commit_passed", manifest_id,
                   runner=runner, passed=0, total=0,
                   note="quick_no_runner_exempt", files=_quick_files)
            _mark_expected(regress_dir, "gated")
            emit_warn("quick 模式清单无测试运行器（mode: quick 豁免，已留痕 history）。")
        # 注：能走到这里说明清单是明确活跃的（planning/in-progress/verifying），
        # 否则 main() 早就以 no_active_manifest 放行了
        # （P1#11 去重：旧行为连记两条同毫秒 record——stats 的比率全体翻倍）
        record(regress_dir, "commit_blocked", manifest_id,
               reason="no_test_runner", runner=runner, manifest_status=mstatus)
        # 批231（评审 P0-3）：话术不再把「手动置 done」列为出路——真实项目 T 的
        # 根层探测不到运行器，旧话术亲手把「置 done」教给模型，项目据此把「先置
        # done 再提交」写成了正式流程（根层 697 份 done 仅 7 份门禁盖章）。
        # 出路改指显式声明 / 探测 / quick 模式；留痕语义（reason=no_test_runner）不变。
        msg = (
            f"未检测到测试运行器（{runner}），无法自动验证测试。\n"
            f"清单状态为 {mstatus}。\n\n"
            "接通测试的三条路（按推荐序）：\n"
            "  1. 显式声明测试命令：.regress/config.json 加\n"
            "       \"test_runner\": {\"cmd\": \"<测试命令>\", "
            "\"cwd\": \"<相对项目根的子目录，可省>\"}\n"
            "     门禁会跑它；命令输出含 node:test 汇总行时取计数\n"
            "  2. 让自动探测认得出：子项目根放 package.json 的 test 脚本，"
            "测试文件用 *.test.* 命名；或装 jest / vitest / pytest\n"
            "  3. 文档型或确实无测试的小改动：/regress-quick 走 quick 模式清单"
            "（≤3 文件，豁免留痕）\n\n"
            "不要把清单改成 done 来绕过这一步——done 由门禁盖章，不由 AI 自称。"
        )
        if strict:
            emit_block(msg)
        else:
            emit_warn(msg)

    else:
        # 批253 A3：运行器没有产出结果 ≠ 用例失败——独立原因码与话术。
        # 病例（通途 2026-12-01）：0 通过 0 失败走失败分支，话术「请修复失败
        # 用例」误导模型去改测试——真相常是隔离库/构建/磁盘问题。
        # review54-2.8.50 #7：与 test_failed 结构互斥（休眠放行牌让
        # emit_block 返回时，同一结果不得再落一条 test_failed）。
        if (int(result.get("total") or 0) == 0
                and int(result.get("passed") or 0) == 0
                and int(result.get("failed") or 0) == 0):
            _tail_lines = "\n".join(
                str(result.get("raw_tail") or "").splitlines()[-20:])
            record(regress_dir, "commit_blocked", manifest_id,
                   reason="runner_no_result", runner=runner,
                   exit_code=result.get("exit_code"),
                   timed_out=bool(result.get("timed_out")))
            emit_block(
                f"commit 被阻断。运行器没有产出结果（退出码 "
                f"{result.get('exit_code')}／"
                f"{'超时' if result.get('timed_out') else '未超时'}）——"
                f"不是用例失败；先查隔离库、构建、磁盘，不要改测试。\n\n"
                f"runner 输出末 20 行：\n{_tail_lines}",
                reason_key="runner_no_result"
            )
        else:
            # 测试失败 → 阻断
            failures = result.get("failures", [])[:5]
            lines = []
            for f in failures:
                lines.append(f"  ❌ {f.get('test', '?')}")
                if f.get("message"):
                    lines.append(f"     {f['message'][:120]}")
            lines.append(f"\n  共 {result.get('failed', 0)} 个失败 / {result.get('passed', 0)} 个通过")
            fail_str = "\n".join(lines) if lines else "  (详情见测试输出)"
            # 记录每个失败用例
            for f in failures:
                record(regress_dir, "test_failed", manifest_id,
                       runner=runner, test_name=f.get("test", "?"))
            record(regress_dir, "commit_blocked", manifest_id,
                   reason="test_failed", runner=runner,
                   failed=result.get("failed", 0), passed=result.get("passed", 0))
            emit_block(
                f"commit 被阻断。测试未通过（runner: {runner}）：\n\n{fail_str}\n\n"
                "请修复失败用例后重新 commit。测试通过后 hook 会自动放行。",
                reason_key="test_failed"
            )

    emit_pass()


def _precheck_main(argv):
    """批253 A4：预检入口——只落缓存，不写任何授权标记。

    调用：python3 pre_commit_guard.py --precheck --title "<提交标题>"
    [--manifest <清单号或 id>]
    项目目录取当前工作目录（find_regress_dir 现有判定）。必须是命令行参数：
    经 launcher.js 运行时 RG_*、REGRESS_* 环境变量会被剥离。

    归因（批253.1）：--manifest 显式指定 > 标题嵌入的清单号唯一命中 >
    暂存交集计分（_attribute_mine 同款计分）> 文件名倒序兜底（排除盖了
    别人会话戳且租约未过期的清单，会话号取 env ZCODE/CLAUDE_SESSION_ID，
    取不到视为共享）。选中即打印「预检归因清单：<id>（<方式>）」。

    流程：静态编排（与正式提交同一函数）→ 有不符即列全并 exit 3（不跑测试）
    → 缓存查找 → 未命中跑一次全套 → 通过即落缓存（同 A2）→ stdout 打印
    「实测 passed/total」和可直接粘贴的提交命令骨架（标题行尾自动带
    「；passed/total」）→ exit 0。测试失败按 A3 口径输出，exit 1。

    不盖 done、不记 commit_passed、不触发通知／休眠／召回；只记一条
    history note（precheck_run，带 passed/total/cached）。正式提交仍走
    原钩子并全量重验（静态检查、缓存键、status == pass）。
    """
    ensure_utf8_stdio()
    title = ""
    manifest_flag = ""
    i = 0
    while i < len(argv):
        if argv[i] == "--title" and i + 1 < len(argv):
            title = argv[i + 1]
            i += 2
            continue
        if argv[i] == "--manifest" and i + 1 < len(argv):
            manifest_flag = argv[i + 1]
            i += 2
            continue
        i += 1
    project_dir, regress_dir = find_regress_dir()
    if not regress_dir:
        print("REGRESS-GUARD: 当前目录未接入治理（找不到 .regress/）——"
              "预检无事可做", file=sys.stderr)
        sys.exit(0)

    # ── 批253.1（主会话 sess_8a6ba080 反馈）：预检归因四级优先 ─────
    # 病例：通途作业树上别会话已并入工单的 in-progress 清单（文件名倒序
    # 靠前）被预检误当归因对象报「缺验收」——与本次提交毫无关系。
    # ① --manifest 显式指定 > ②标题嵌入的清单号唯一命中活跃清单 >
    # ③暂存交集计分（_attribution_score，同 _attribute_mine 口径）>
    # ④文件名倒序兜底（排除盖了别人会话戳且租约未过期的清单；
    #   会话号取不到视为共享）。
    manifests_dir = os.path.join(regress_dir, "manifests")
    cands = sorted(__import__("glob").glob(os.path.join(manifests_dir, "*.md")),
                   reverse=True) if os.path.isdir(manifests_dir) else []

    def _load(mf_path):
        try:
            return parse_frontmatter(mf_path) or {}
        except Exception:
            return {}

    def _ref_matches(ref, mid):
        """标题/旗标里的清单号与清单 id：全等、尾段（（253）缩写形态）或
        id 以「-ref」结尾（REGRESS- 前缀形态）。"""
        if not mid:
            return False
        return ref == mid or ref == mid.rsplit("-", 1)[-1] \
            or mid.endswith("-" + ref)

    active_all = []
    for mf_path in cands:
        parsed = _load(mf_path)
        if parsed.get("status") not in (
                "planning", "in-progress", "verifying", "blocked"):
            continue
        active_all.append((mf_path, str(parsed.get("id") or ""), parsed))

    my_sid = _session_id()
    mine = [(p, m, parsed) for p, m, parsed in active_all
            if not (my_sid and str(parsed.get("session") or "")
                    and str(parsed.get("session")) != my_sid
                    and not _lease_expired(parsed))]

    manifest, manifest_id, how = None, "", ""
    # ① --manifest 显式指定（清单号或 id；全部清单文件里找，含终态——
    #    显式指定优先于一切推断，指定不存在时响亮报错）
    if manifest_flag:
        for mf_path in cands:
            parsed = _load(mf_path)
            mid = str(parsed.get("id") or "")
            stem = os.path.splitext(os.path.basename(mf_path))[0]
            if manifest_flag in (mid, stem) or _ref_matches(manifest_flag, mid):
                manifest, manifest_id, how = mf_path, mid, "--manifest 指定"
                break
        if manifest is None:
            print(f"REGRESS-GUARD: --manifest {manifest_flag} 没有匹配到任何"
                  "清单（按 frontmatter id 或文件名精确/尾段匹配）",
                  file=sys.stderr)
            sys.exit(2)
    # ② 标题里嵌入的清单号唯一命中活跃清单（命中多张=不唯一，跳过）
    if manifest is None:
        refs = set(re.findall(r"REGRESS-[0-9A-Za-z-]+", title or ""))
        hits = [(p, m) for p, m, _parsed in active_all
                if any(_ref_matches(r, m) for r in refs)]
        if len(hits) == 1:
            manifest, manifest_id, how = hits[0][0], hits[0][1], "标题清单号"
    # ③ 暂存交集计分（非 planning 的 mine；正式提交 _attribute_mine 同款
    # 计分与平手规则；暂存集=工作区仓 git diff --cached --name-only）
    if manifest is None:
        try:
            r = subprocess.run(
                ["git", "-C", project_dir, "diff", "--cached", "--name-only"],
                capture_output=True, text=True, timeout=10)
            staged_set = {ln.strip().replace(os.sep, "/")
                          for ln in (r.stdout or "").splitlines() if ln.strip()}
        except Exception:
            staged_set = set()
        if staged_set:
            best, best_n, best_b, best_mid = None, 0, 0, ""
            for p, m, parsed in mine:
                if str(parsed.get("status") or "") == "planning":
                    continue
                declared = {f.replace(os.sep, "/")
                            for f in get_all_changed_files(p)}
                n, b = _attribution_score(declared, staged_set)
                if (n > best_n
                        or (n == best_n and n > 0 and best and b < best_b)
                        or (n == best_n and best and b == best_b
                            and m < best_mid)):
                    # review54-2.8.50 #5：与 _attribute_mine 同款收紧——
                    # id 终判只在边界规模相同时生效
                    best, best_n, best_b, best_mid = p, n, b, m
            if best:
                manifest, manifest_id, how = best, best_mid, "暂存交集"
    # ④ 文件名倒序兜底（非 planning 优先；mine 候选已排除他人独占清单）
    if manifest is None:
        planning_fb = None
        for p, m, parsed in mine:
            if str(parsed.get("status") or "") != "planning":
                manifest, manifest_id, how = p, m, "文件名倒序兜底"
                break
            planning_fb = planning_fb or (p, m)
        if manifest is None and planning_fb:
            manifest, manifest_id, how = planning_fb[0], planning_fb[1], \
                "planning 兜底"

    try:
        with open(os.path.join(regress_dir, "config.json"),
                  encoding="utf-8") as f:
            config = json.load(f)
        if not isinstance(config, dict):
            config = {}
    except Exception:
        config = {}
    mp_scan = parse_frontmatter(manifest) if manifest else {}
    tier = str((mp_scan or {}).get("tier") or "").strip().upper()
    if tier not in ("S", "M", "L"):
        tier = "M"  # 批155 fail-closed 同构：缺失/非法视为 M（最严侧）
    try:
        _dr = subprocess.run(
            ["git", "-C", project_dir, "diff", "--staged", "-U0"],
            capture_output=True, text=True, timeout=10)
        diff_text = _dr.stdout if _dr.returncode == 0 else ""
        staged_all = filter_files(get_staged_files(project_dir))
    except Exception:
        diff_text, staged_all = "", []

    def _note(passed, total, cached):
        try:
            record(regress_dir, "note", manifest_id, note="precheck_run",
                   passed=passed, total=total,
                   cached=(cached if isinstance(cached, str) else bool(cached)))
        except Exception:
            pass  # 预检留痕是增强不是依赖

    if manifest:
        # 批253.1：归因核对行——预检选了哪张清单、按哪级优先选的，当场可查
        print(f"REGRESS-GUARD: 预检归因清单："
              f"{manifest_id or os.path.basename(manifest)}（{how}）",
              file=sys.stderr)

    violations, _acc = _static_gate(
        manifest, manifest_id, tier, mp_scan, project_dir, title,
        diff_text=diff_text, staged_all=staged_all,
        skip_count_claim=True)  # 预检正是去拿实测数补行尾计数的
    if violations:
        _note(None, None, False)
        print(_merge_violations(violations), file=sys.stderr)
        sys.exit(3)

    # ─── 批254（v2.8.51）纯文档预检：暂存全部命中 test_runner.doc_only_paths →
    # 不跑全套（正式提交同样只做静态检查）；行尾计数沿用最近一次全量实测数。
    _doc = None
    try:
        with open(os.path.join(regress_dir, "config.json"), encoding="utf-8") as _cf:
            _pc_config = json.load(_cf)
    except Exception:
        _pc_config = {}
    try:
        from doc_only import classify as _doc_classify, last_full_counts as _doc_last
        _doc = _doc_classify(project_dir, _pc_config)
    except Exception:
        _doc = None
    if _doc and _doc.get("skip"):
        _note(None, None, "doc_only")
        _last = _doc_last(regress_dir)
        print(f"REGRESS-GUARD: 📄 纯文档暂存（{_doc.get('count')} 个文件全部命中 "
              "test_runner.doc_only_paths）——预检不跑全套；正式提交同样只做静态检查")
        if _last:
            print(f"行尾计数沿用最近一次全量实测：{_last[0]}/{_last[1]}（{_last[2]}）")
        _esc0 = str(title or "").replace("\\", "\\\\").replace('"', '\\"')
        print(f'提交命令骨架：git commit -m "{_esc0}；N/N"'
              "（N/N＝最近一次全量实测数；纯文档提交不对账）")
        sys.exit(0)
    elif _doc and _doc.get("would_skip"):
        print("REGRESS-GUARD (note): 本批暂存为纯文档（observe 模式）——预检仍照跑全套；"
              "test_runner.doc_only_mode=skip 可跳过", file=sys.stderr)
    try:
        from test_cache import lookup as _tc_lookup, record as _tc_record
        hit = _tc_lookup(project_dir, regress_dir)
    except Exception:
        hit = None
    if hit:
        result = dict(hit.get("result") or {})
        result["cached"] = True
        print(f"REGRESS-GUARD: ♻️ 预检命中测试缓存（同一批文件 "
              f"{str(hit.get('key'))[:8]}，{hit.get('age_min')} 分钟前通过）",
              file=sys.stderr)
    else:
        try:
            result = run_tests(project_dir)
        except Exception as e:
            _note(0, 0, False)
            print(f"REGRESS-GUARD: 预检失败：测试运行器异常崩溃：{e}",
                  file=sys.stderr)
            sys.exit(1)
    passed, total = result.get("passed"), result.get("total")

    if result.get("status") == "pass":
        if not result.get("cached"):
            try:
                _tc_record(project_dir, regress_dir, result, scope=None)
            except Exception:
                pass
        _note(passed, total, result.get("cached"))
        esc = str(title or "").replace("\\", "\\\\").replace('"', '\\"')
        print(f"实测 passed/total：{passed}/{total}")
        print(f'提交命令骨架：git commit -m "{esc}；{passed}/{total}"')
        sys.exit(0)

    # 失败/无结果按 A3 口径输出
    _note(passed, total, False)
    if (int(result.get("total") or 0) == 0
            and int(result.get("passed") or 0) == 0
            and int(result.get("failed") or 0) == 0):
        tail_lines = "\n".join(
            str(result.get("raw_tail") or "").splitlines()[-20:])
        print(f"REGRESS-GUARD: 运行器没有产出结果（退出码 "
              f"{result.get('exit_code')}／"
              f"{'超时' if result.get('timed_out') else '未超时'}）——"
              "不是用例失败；先查隔离库、构建、磁盘，不要改测试。\n"
              f"runner 输出末 20 行：\n{tail_lines}", file=sys.stderr)
    else:
        failures = result.get("failures", [])[:5]
        lines = []
        for f in failures:
            lines.append(f"  ❌ {f.get('test', '?')}")
            if f.get("message"):
                lines.append(f"     {f['message'][:120]}")
        fail_str = "\n".join(lines) if lines else "  (详情见测试输出)"
        print(f"REGRESS-GUARD: 预检：测试未通过（实测 {passed}/{total}）：\n"
              f"{fail_str}\n修复失败用例后再预检。", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    try:
        if "--precheck" in sys.argv[1:]:
            _precheck_main(sys.argv[1:])
        else:
            main()
    except SystemExit:
        raise
    except Exception:
        # 门禁 fail-closed（评审批次一 P0-1a，2026-09-08 评审活体）：
        # 未预期异常 = 状态未知 = 阻断。旧行为 exit 1 会被钩子框架当
        # "非阻断错误"处理 → fail-safe 门禁翻成 fail-open 静默放行
        # （触发例：非 UTF-8 清单的 UnicodeDecodeError 穿透无保护循环）
        print(f"REGRESS-GUARD: 门禁未预期异常，fail-safe 阻断（修好后重试）:\n"
              f"{traceback.format_exc()[-600:]}", file=sys.stderr)
        sys.exit(2)
