#!/usr/bin/env python3
"""journal — 考古地层（公理三：时间熵 → 地质资产）。

/tmp 状态是易挥发的认知介质（重启即失）；地层把失败/风险/纠正事件
append-only 地埋进项目 .regress/journal/events.jsonl，随 git 入库。

与 history.py 的分工：
  history.jsonl = 门禁决策史（commit 放行/阻断，由 pre_commit_guard 写）
  journal/events.jsonl = 执行现场化石（工具失败/风险动作/用户纠正，由探测器写）

未来维护者不靠回忆，像考古学家一样挖地层：
  /regress-learn 聚类跨会话重复失败 → 回写为规则。
"""
import os
import json
import re
import sys
from datetime import datetime

# 单字段截断上限（防一条超大报错撑爆地层）
_FIELD_CAP = 400
# v2.0.0（批162）产物 schema 契约：写侧立桩，读侧宽容（旧行=无版本照读）。
# 格式变更时 bump 此号并补考古夹具（tests/fixtures/archaeology/）。
SCHEMA_VERSION = 1

# v2.8.40（批243）kind 的形态契约。此前 kind 没有任何约束——真实项目的地层里
# 出现过把「--help」和整句话当 kind 的行，读侧按 kind 聚合时它们各成一桶。
# 硬拦的只有明显不是标识符的形态；核心种类登记在册只为读数（哪些从没人用过、
# 哪些是野生的）。不做全量白名单：每个新批都要改注册表，那种注册表必然漂移。
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
CORE_KINDS = frozenset((
    "tool_fail", "risk_action", "user_constraint", "user_correction", "correction_disposition",
    "plan_created", "plan_refined", "plan_advisor_review", "plan_approved", "plan_cancelled",
    "plan_revived", "provisional_start", "task_done", "task_blocked", "task_unblocked",
    "assumption_broken", "human_check", "design_rejected", "advisor_adoption", "entry_report",
    "signal_demoted", "signal_revived", "red_proof", "cron_change", "valve_token_used",
    "agent_dispatch", "note", "decision", "bugfix", "case_closed", "specimen",
    "ops_note", "dsh_health", "frontier_scan", "critic_findings", "critic_rebuttal",
    "experiment_result", "stop_continue", "risk", "audit", "valve_grant",
    "boundary_blocked", "boundary_exempt", "task_reopened",
))


def kind_problem(kind):
    """kind 不合规时返回一句原因；合规返回空串。"""
    kind = str(kind)
    if not kind:
        return "是空的"
    if not _KIND_RE.match(kind):
        return ("不是合法标识符——须小写字母开头，只含小写字母、数字、下划线，2 到 48 字符")
    return ""


def kind_kinds(project_dir):
    """地层里每种 kind 的条数。返回 {"registered": {kind: n}, "unregistered": {kind: n}}。"""
    registered, unregistered = {}, {}
    for e in load_journal(project_dir):
        k = e.get("kind")
        if not isinstance(k, str):
            continue
        table = registered if k in CORE_KINDS else unregistered
        table[k] = table.get(k, 0) + 1
    return {"registered": registered, "unregistered": unregistered}


def _find_project_dir(start_dir=None):
    """从 start_dir（默认 env 或 cwd）向上找含 .regress/ 的目录。"""
    d = start_dir or (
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


def journal_path(project_dir):
    # 批236：实参允许直接给 .regress 目录——此前读侧动词传 .regress 会静默读成空
    # （拼成 .regress/.regress/journal/…），写侧却因上溯找根而照常落对位置，
    # 「写得进、读不出」没有任何报错（批235 装机回放时踩到）。
    norm = os.path.normpath(project_dir) if project_dir else ""
    if norm and os.path.basename(norm) == ".regress":
        project_dir = os.path.dirname(norm)
    return os.path.join(project_dir, ".regress", "journal", "events.jsonl")


def journal_append(kind, start_dir=None, **fields):
    """埋一条化石。无 .regress/（未接入）或被关闭时静默跳过——地层是增强，不是依赖。

    kind: tool_fail / risk_action / user_correction / decision 等
    """
    if os.environ.get("REGRESS_JOURNAL", "").lower() in ("off", "0", "false"):
        return False
    problem = kind_problem(kind)
    if problem:
        print(f"journal: 拒绝写入——kind「{str(kind)[:60]}」{problem}"
              "（合规示例：task_done、plan_approved、user_correction）", file=sys.stderr)
        return False
    project_dir = _find_project_dir(start_dir)
    if not project_dir:
        return False
    unregistered = str(kind) not in CORE_KINDS
    event = {
        "ts": datetime.now().isoformat(),
        "kind": kind,
        "schema_version": SCHEMA_VERSION,  # v2.0.0 批162：对账锚（旧行缺省=宽容读）
        "session": (
            os.environ.get("CLAUDE_SESSION_ID")
            or os.environ.get("ZCODE_SESSION_ID")
            or "default"
        ),
    }
    if unregistered:
        # 照常写入并带标记；命令行里顺口提一句，让新词在诞生处留痕
        event["kind_unregistered"] = True
        print(f"journal: 提示——kind「{kind}」不在已登记的核心种类里（照常写入并带标记；"
              "按批复核时决定收编还是改名）", file=sys.stderr)
    for k, v in fields.items():
        if isinstance(v, str):
            v = v[:_FIELD_CAP]
        event[k] = v
    try:
        os.makedirs(os.path.dirname(journal_path(project_dir)), exist_ok=True)
        with open(journal_path(project_dir), "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except (IOError, OSError):
        return False
    return True


def load_journal(project_dir):
    """读取全部地层事件（供 /regress-learn 考古挖掘）。"""
    path = journal_path(project_dir)
    events = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except (IOError, OSError):
        pass
    return events


def journal_digest(project_dir, top=8):
    """简单聚合（顾问降级建议：不做聚类算法，按签名计数 + 跨会话过滤）。

    返回跨会话出现 ≥2 次的重复签名——单会话高频是重试噪声，
    跨会话重复才是稳定经验（与 history.py 的噪声过滤哲学一致）。
    v1.94.0 起纳入 user_correction（纠正聚类，kind 字段区分来源）：
    同主题纠正跨会话 ≥2 次 = 用户反复踩同一类误解，规律候选。
    """
    from collections import Counter

    def _sig_of(e):
        if e.get("kind") == "user_correction":
            return "correction:" + str(e.get("excerpt") or "?")[:16]
        return e.get("sig") or "?"

    events = [e for e in load_journal(project_dir)
              if e.get("kind") in ("tool_fail", "user_correction")]
    sig_sessions = {}
    sig_kind = {}
    for e in events:
        sig = _sig_of(e)
        sig_sessions.setdefault(sig, set()).add(e.get("session", "?"))
        sig_kind[sig] = e.get("kind")
    stable = {s: len(sess) for s, sess in sig_sessions.items() if len(sess) >= 2}
    total = Counter(_sig_of(e) for e in events)
    return [
        {"sig": sig, "kind": sig_kind.get(sig), "sessions": n,
         "total": total.get(sig, 0)}
        for sig, n in sorted(stable.items(), key=lambda x: -x[1])[:top]
    ]


def pending_corrections(project_dir, scan_cap=200):
    """处置高水位（v1.94.0，122）：晚于最近一条 correction_disposition 的
    user_correction 即 pending。

    高水位语义（顾问裁决的 A 变体）：ack 只需一行命令（PD 教训——ack 贵了
    就没人确认），但游标安全——disposition 的 upto 字段由 Stop 提醒内嵌
    （最新 pending 的 ts），只清"已展示"的；展示之后新到的纠正仍 pending。
    ISO 时间串字典序即时间序；缺 ts 的坏事件按"最早"处理（不误报 pending）。
    scan_cap 只扫尾部，长寿地层 O(cap)。
    """
    events = load_journal(project_dir)[-scan_cap:]
    high = ""
    for e in events:
        if e.get("kind") == "correction_disposition":
            mark = str(e.get("upto") or e.get("ts") or "")
            if mark > high:
                high = mark
    return [
        e for e in events
        if e.get("kind") == "user_correction" and str(e.get("ts") or "") > high
    ]


def journal_stats(project_dir):
    """规模测量仪器（v1.50，B6——先测 n 再谈 O(n) 优化，顾问纪律）。

    决策规则：digest_ms > 500 或 events > 50000 才立项滚动索引；
    读数不过线不优化——YAGNI 用数据说。"""
    import time
    from collections import Counter
    t0 = time.perf_counter()
    events = load_journal(project_dir)
    journal_digest(project_dir)
    ms = round((time.perf_counter() - t0) * 1000, 1)
    path = journal_path(project_dir)
    size = os.path.getsize(path) if os.path.exists(path) else 0
    return {"events": len(events), "by_kind": dict(Counter(
                str(e.get("kind")) for e in events)),
            "file_bytes": size, "digest_ms": ms,
            "optimize_threshold": "digest_ms>500 或 events>50000 才立项"}


def advisor_adoption(project_dir):
    """顾问采纳率（v1.49，B4——给裁判装评分器，GEPA 精神：judge 也要被评分）。

    数据源=advisor_adoption 事件（finish 代谢位落，与回复中的标注义务同源
    ——回复里写「已咨询第二意见：采纳/部分采纳/不采纳」，台账里也要有同条）。
    前向采集：历史批次未落此事件不计入分母。"""
    from collections import Counter
    evs = [e for e in load_journal(project_dir)
           if e.get("kind") == "advisor_adoption"]
    by = Counter(str(e.get("adoption") or "?") for e in evs)
    n = sum(by.values())
    adopted = by.get("adopted", 0) + by.get("partial", 0)
    return {"total": n, "adopted": adopted,
            "rate": round(adopted / n, 2) if n else None,
            "by": dict(by)}


def valve_token_summary(project_dir):
    """执行阀令牌账本（批235，评审 P1-1）。valve_token_used 化石按类别计数，
    单列「习惯性携带」——带了令牌但命令并不需要（未命中任何灾难级类别）。"""
    from collections import Counter
    evs = [e for e in load_journal(project_dir)
           if e.get("kind") == "valve_token_used"]
    labels = Counter(str(label) for e in evs for label in (e.get("labels") or []))
    sessions = Counter(str(e.get("session") or "")[:8] for e in evs)
    habitual = sum(1 for e in evs if e.get("habitual"))
    return {"total": len(evs), "needed": len(evs) - habitual, "habitual": habitual,
            "by_label": dict(labels.most_common()),
            "top_sessions": dict(sessions.most_common(3)),
            "first": evs[0].get("ts") if evs else None,
            "last": evs[-1].get("ts") if evs else None}


if __name__ == "__main__":
    import sys
    _d = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    _cmd = sys.argv[2] if len(sys.argv) > 2 else "digest"
    if _cmd == "raw":
        for _e in load_journal(_d):
            print(json.dumps(_e, ensure_ascii=False))
    elif _cmd == "add":
        # journal.py <dir> add <kind> '<json字段>' —— 命令层埋化石的统一出口
        # 例：journal.py . add assumption_broken '{"manifest_id":"R1","vid":"V5","was":"..."}'
        if len(sys.argv) < 4:
            print("用法: journal.py <dir> add <kind> '<json>'", file=sys.stderr)
            sys.exit(2)
        try:
            _fields = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}
        except json.JSONDecodeError as _e:
            print(f"json 字段解析失败: {_e}", file=sys.stderr)
            sys.exit(2)
        _problem = kind_problem(sys.argv[3])
        if _problem:
            print(f"journal: 拒绝写入——kind「{sys.argv[3][:60]}」{_problem}"
                  "（合规示例：journal.py . add task_done '{\"manifest_id\":\"R1\"}'）",
                  file=sys.stderr)
            sys.exit(2)
        print(json.dumps({"ok": journal_append(sys.argv[3], start_dir=_d, **_fields)},
                         ensure_ascii=False))
    elif _cmd == "kinds":
        # 批243：地层里每种 kind 的条数——已登记的与野生的分开列
        _kinds = kind_kinds(_d)
        for _table, _mark in (("registered", "  "), ("unregistered", "野")):
            for _k, _n in sorted(_kinds[_table].items(), key=lambda kv: -kv[1]):
                print(f"  {_mark} {_k} ×{_n}")
        if not _kinds["registered"] and not _kinds["unregistered"]:
            print("  （地层为空）")
    elif _cmd == "ack-corrections":
        # journal.py <dir> ack-corrections '{"how":"advisor|self|not_correction","upto":"...","note":"..."}'
        # 批量确认（v1.94.0，122）：一行打完。how 语义：advisor=已对质顾问 /
        # self=自行判断处置（含标注未获第二意见）/ not_correction=判定非纠正（FP 出口）。
        # upto 缺省=now；抄 Stop 提醒里内嵌的游标值则只清已展示的同批（顾问安全变体）。
        try:
            _fields = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        except json.JSONDecodeError as _e:
            print(f"json 解析失败: {_e}", file=sys.stderr)
            sys.exit(2)
        if not isinstance(_fields, dict):
            print("用法: journal.py <dir> ack-corrections '<json对象>'", file=sys.stderr)
            sys.exit(2)
        _fields.setdefault("how", "self")
        _fields.setdefault("upto", datetime.now().isoformat())
        print(json.dumps({
            "ok": journal_append("correction_disposition", start_dir=_d, **_fields),
            "cleared_after": _fields["upto"],
            "still_pending": len(pending_corrections(_d)),
        }, ensure_ascii=False))
    elif _cmd == "stats":
        print(json.dumps(journal_stats(_d), ensure_ascii=False, indent=2))
    elif _cmd == "adoption":
        print(json.dumps(advisor_adoption(_d), ensure_ascii=False, indent=2))
    elif _cmd == "valve":
        # 批235：执行阀令牌账本——合计 / 必要与习惯性携带 / 按类别 / 前三会话
        print(json.dumps(valve_token_summary(_d), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(journal_digest(_d), ensure_ascii=False, indent=2))
