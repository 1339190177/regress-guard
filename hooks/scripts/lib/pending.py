#!/usr/bin/env python3
"""pending — 决策推送待决台账（v1.34 推送闭环）。

告警三段位的第二三段：可达（不沉默）已打赢，本层补「可度量+可校准」——
决策型推送（plan_approval/blocked/sensory/finish_open）送出即落一条待决
记录，人类的 outcome（useful/fp/ignored）回流后形成误报率——推送策略的
校准指标（防 alert fatigue：噪音推送腐蚀信任；「推送了但没用」与「该推没推」
是对称的病，都要可见）。

账本：~/.zcode/regress-pending.jsonl（机器级 append-only：add/resolve 各一行，
重放重建状态；RG_PENDING_LEDGER 可注入测试）。**台账记决策不记送达**——
决策点真实存在（计划在等批准、任务在受阻），推送失败也留账。

v1.38 blocked 合并（降噪）：同「项目+ref+拦截原因指纹」的未决记录在窗口内
被 notify 层折叠——折叠不重发不重记账，只追加 merge_into 旁路行（折叠量
本身是校准数据：治了多少 alert fatigue 要看得见）。

用法：
  pending.py add --project X --event blocked --title "🛑 受阻 REGRESS-x"
  pending.py list [--pending]
  pending.py resolve 3 useful      # useful=有用 fp=误报 ignored=忽略
  pending.py stats
"""
import argparse
import datetime
import json
import os
import re
import sys

OUTCOMES = ("useful", "fp", "ignored")
EXPIRED = "expired"          # 第四种结局：被请求后超期没人裁——不进有用也不进误报
DEFAULT_EXPIRE_DAYS = 30
# held-out 验收门的场景项目名（scripts/heldout_gate.py 的 h1…h9）与场景里
# 触发的拦截标题。它们被真实推送、真实入账——那是测试垃圾，不是人的待决。
_FIXTURE_PROJECT_RE = re.compile(r"^h[1-9]$")


def is_fixture_junk(rec):
    """这条待决记录是不是 held-out 场景泄漏进来的（批241）。

    判据要窄：本机就有一个真实项目目录叫 h3，它的拦截推送标题带 REGRESS- 清单号。
    场景记录的标题只有两种形态——清单号是 R1，或者没有清单号（复合暂存场景）。
    标本（2026-11-24 实测）：发送台账累计 746 条「【h8】⛔ 提交被拦 R1」是真推送；
    待决台账里 561 条同款，带着场景里的清单号 R1，之后被真实清单的自动回流顺手
    结掉（via=auto(ref)），另有 34 条没有清单号的一直挂在未决里。泄漏已在场景
    运行器里堵住（强制隔离）；这里只负责把存量认出来。"""
    if not _FIXTURE_PROJECT_RE.match(str(rec.get("project") or "")):
        return False
    title = str(rec.get("title") or "")
    return title.rstrip().endswith("提交被拦") or title.endswith("提交被拦 R1")


def requested_state(rec):
    """一条记录有没有向人请求过裁决：True / False / None（旧口径的存量，没有这个字段）。"""
    v = rec.get("requested")
    return v if isinstance(v, bool) else None


def _path():
    return os.environ.get("RG_PENDING_LEDGER") or os.path.join(
        os.path.expanduser("~/.zcode"), "regress-pending.jsonl")


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _append(rec):
    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    with open(_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _load():
    """重放账本：返回 (待决 dict, 已决 dict)。坏行跳过（台账是增强不是依赖）。"""
    adds, resolves = {}, {}
    try:
        with open(_path(), encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "resolve_id" in e:
                    resolves[int(e["resolve_id"])] = e
                elif "id" in e:
                    adds[int(e["id"])] = e
    except (IOError, OSError):
        pass
    return adds, resolves


def add(project, event, title, ref="", fp="", requested=True):
    """落一条待决记录，返回分配的 id（notify 层预分配进推送正文〔待决#N〕）。

    ref（P0-3 回流接线，评审批次一）：结构化来源标识（清单 id）——
    plan_approve 批准/取消时按它精确 resolve，不靠标题猜。
    fp（v1.38）：拦截原因指纹——blocked 合并键第三维（顾问修正：同清单
    不同原因的拦截是不同决策点，不能互相折叠）。
    requested（v2.8.38 批241）：这条记录有没有向人请求裁决。形式与卫生类的
    拦截只有被抽样抽中才请求；没请求的照常入账（决策点真实存在），只是不问。
    不问不等于不能裁——人带号回「误报」照样回流（事后申诉通道）。
    P2#21：max+1 分配加 flock——两会话同推不再拿到同 id（重放去重吞记录）。
    schema_version（v2.0.0 批162）：对账锚——resolve 行不带（v1.38 形态
    稳定至今，续写不重标；add 行格式变更时 bump+考古夹具）。"""
    from filelock import file_lock
    with file_lock(_path()):
        adds = _load()[0]
        nid = (max(adds) if adds else 0) + 1
        _append({"id": nid, "ts": _now(), "project": str(project)[:60],
                 "event": str(event)[:20], "title": str(title)[:80],
                 "ref": str(ref)[:60], "fp": str(fp)[:16],
                 "requested": bool(requested),
                 "schema_version": 1})
    return nid


def resolve(pid, outcome, via=""):
    """回流人类裁决。outcome ∈ useful/fp/ignored；重复 resolve 以最后为准。
    via 记来源（reply = 对话回复词；空 = 手工命令行）。"""
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome 必须是 {'/'.join(OUTCOMES)}")
    rec = {"resolve_id": int(pid), "ts": _now(), "outcome": outcome}
    if via:
        rec["via"] = via
    _append(rec)
    return True


def resolve_by_ref(ref, outcome="useful"):
    """按结构化 ref 精确回流（P0-3）：resolve 该 ref 的全部未决记录，
    返回条数。兜底：无 ref 字段的旧记录按标题词边界唯一命中才处理
    （顾问补强：标题匹配只作唯一命中兜底，防误匹配）。"""
    import re as _re
    if not ref:
        return 0
    adds, resolves = _load()
    open_ids = [k for k in sorted(adds) if k not in resolves]
    hit_ref = [k for k in open_ids if adds[k].get("ref") == ref]
    legacy = [k for k in open_ids if not adds[k].get("ref")]
    pat = _re.compile(r"(?<![A-Za-z0-9-])" + _re.escape(ref) + r"(?![A-Za-z0-9-])")
    title_hits = [k for k in legacy if pat.search(adds[k].get("title", ""))]
    if len(title_hits) == 1:  # 唯一命中才兜底，多义不动
        hit_ref.append(title_hits[0])
    for k in hit_ref:
        _append({"resolve_id": int(k), "ts": _now(), "outcome": outcome,
                 "via": "auto(ref)"})
    return len(hit_ref)


def newest_open(project, ref="", fp=""):
    """最近一条同键（项目+ref+指纹）未决记录，无则 None——blocked 合并的
    窗口锚点。ref 空时仍按指纹折叠（顾问兜底：无清单的拦截，同项目同因
    也是同一决策点）。旧记录无 fp 字段按 "" 参与 match。"""
    adds, resolves = _load()
    best = None
    for k, e in adds.items():
        if k in resolves:
            continue
        if (e.get("project") != project or e.get("ref", "") != ref
                or e.get("fp", "") != fp):
            continue
        if best is None or e.get("ts", "") > best.get("ts", ""):
            best = e
    return best


def merge_note(nid):
    """折叠旁路行：不带 id/resolve_id，重放自然忽略，stats 单独计数。"""
    _append({"merge_into": int(nid), "ts": _now()})


def count_merged():
    try:
        with open(_path(), encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if '"merge_into"' in line)
    except (IOError, OSError):
        return 0


def pending_records():
    adds, resolves = _load()
    return {k: v for k, v in adds.items() if k not in resolves}


def newest_requested_open(project, within_s=None, now=None):
    """本项目（project 是记录里的项目名或其别名集合）最近一条被请求、未决的记录；
    within_s 给了就只认这么新的。无则 None。

    批241：对话回复词不带号时用它——人刚收到推送时回一个词，结的就是这一条；
    隔了很久再回一个词，心里想的可能是另一条，所以有时限。"""
    names = set(project) if isinstance(project, (set, list, tuple)) else {project}
    adds, resolves = _load()
    best = None
    for k, e in adds.items():
        if k in resolves or requested_state(e) is not True or e.get("project") not in names:
            continue
        if best is None or (e.get("ts", ""), k) > (best.get("ts", ""), best["id"]):
            best = e
    if best and within_s is not None:
        try:
            age = ((now or datetime.datetime.now())
                   - datetime.datetime.fromisoformat(best["ts"])).total_seconds()
        except (KeyError, ValueError):
            return None
        if age > within_s:
            return None
    return best


def _age_days(e, now):
    try:
        return (now - datetime.datetime.fromisoformat(e["ts"])).total_seconds() / 86400
    except (KeyError, ValueError):
        return None


def expire(days=DEFAULT_EXPIRE_DAYS, include_legacy=False, now=None):
    """被请求后超过 days 天没人裁的未决记录，记为过期（第四种结局）。

    只处理新口径下「请求过」的记录。旧口径的存量没有请求标记——不带
    include_legacy 不动它们（标本：全机 797 条存量，一次全过期等于替人做了决定）。
    过期不进有用也不进误报：没人裁不等于有用，也不等于误报。返回过期的 id 列表。"""
    now = now or datetime.datetime.now()
    adds, resolves = _load()
    hit = []
    for k, e in sorted(adds.items()):
        if k in resolves:
            continue
        state = requested_state(e)
        if state is not True and not (include_legacy and state is None):
            continue
        age = _age_days(e, now)
        if age is not None and age > days:
            rec = {"resolve_id": int(k), "ts": _now(), "outcome": EXPIRED, "via": "expire"}
            if state is None:
                rec["via"] = "expire-legacy"
            _append(rec)
            hit.append(k)
    return hit


def audit(k=5, now=None):
    """盲区审计（批241）：从未请求的未决记录里随机挑 k 条给人看。

    抽样只能降低打扰，不能降低盲区——形式与卫生类恰是误报高发区。种子取
    年 周，同一周挑出的是同一批（可复现、可对照）；带号回「有用/误报」照样回流。
    返回按 id 升序的记录列表。"""
    import random
    now = now or datetime.datetime.now()
    y, w, _d = now.isocalendar()
    adds, resolves = _load()
    pool = sorted(k for k, e in adds.items()
                  if k not in resolves and requested_state(e) is False)
    if not pool:
        return []
    random.Random(f"{y}-W{w:02d}").shuffle(pool)
    return [adds[k] for k in sorted(pool[:k])]


def purge_fixtures():
    """把 held-out 场景泄漏进来的未决记录结成「忽略」（via=purge-heldout-fixtures）。

    显式命令，不自动跑：台账是只增的，批量改写历史记录应当是人点头的动作，
    哪怕改的是测试垃圾。返回被结掉的 id 列表。"""
    adds, resolves = _load()
    hit = []
    for k, e in sorted(adds.items()):
        if k not in resolves and is_fixture_junk(e):
            _append({"resolve_id": int(k), "ts": _now(), "outcome": "ignored",
                     "via": "purge-heldout-fixtures"})
            hit.append(k)
    return hit


def stats():
    adds, resolves = _load()
    open_req, open_legacy, unrequested, open_junk = [], [], [], []
    appealed = 0

    def _human(e):
        # 人下的裁决：排除清单过门禁、批准一类带 auto 标记的自动回流——
        # 机器替人记的「有用」不是人的读数，不进误报率的分子分母
        return e.get("outcome") in OUTCOMES and not str(e.get("via") or "").startswith("auto")

    for k, e in sorted(adds.items()):
        if is_fixture_junk(e):
            if k not in resolves:
                open_junk.append(e)
            continue
        state = requested_state(e)
        if state is False:
            unrequested.append(e)
            if k in resolves and _human(resolves[k]):
                appealed += 1
        elif k in resolves:
            continue
        elif state is True:
            open_req.append(e)
        else:
            open_legacy.append(e)
    res = list(resolves.values())
    human = [e for e in res if _human(e)]
    by = {o: sum(1 for e in human if e.get("outcome") == o) for o in OUTCOMES}
    oldest = ""
    if open_req:
        ages = [(datetime.datetime.now() - datetime.datetime.fromisoformat(
                    e["ts"])).total_seconds() / 86400 for e in open_req]
        oldest = f"{max(ages):.1f}天"
    decided = len(human)
    auto = len(res) - len(human) - sum(1 for e in res if e.get("outcome") == EXPIRED)
    try:
        from signal_ledger import wilson
        lo, hi = wilson(by["fp"], decided) if decided else (None, None)
    except Exception:
        lo = hi = None
    unrequested_open = len(unrequested) - appealed
    return {"total": len(adds), "pending": len(open_req),
            "legacy_pending": len(open_legacy), "oldest_pending": oldest,
            "fixture_junk": len(open_junk),
            "resolved": by, "auto_resolved": auto,
            "fp_rate": (by["fp"] / decided) if decided else None,
            "fp_interval": (lo, hi), "fp_decided": decided,
            "expired": sum(1 for e in res if e.get("outcome") == EXPIRED),
            "unrequested": len(unrequested), "unrequested_open": unrequested_open,
            "appealed": appealed,
            "blind_spot": unrequested_open >= 20 and appealed == 0,
            "merged": count_merged(), "open": open_req}


def aging(now=None):
    """批157 积压老化分布（只读）——stale 降级人裁的决策材料，不代裁。

    五档年龄桶（0-3/3-7/7-14/14-30/>30 天）+ by_event/by_project +
    超 30 天候选清单（id/天数/类型/项目/标题）。行业 stale-action 模式
    的前置观察位：先看分布，降不降级、怎么降由人裁。now 可注入测试。"""
    now = now or datetime.datetime.now()
    adds, resolves = _load()
    open_p = [e for k, e in sorted(adds.items())
              if k not in resolves and not is_fixture_junk(e)]
    buckets = {"0-3d": 0, "3-7d": 0, "7-14d": 0, "14-30d": 0, ">30d": 0}
    by_event, by_project, stale, oldest = {}, {}, [], 0.0
    for e in open_p:
        try:
            age = (now - datetime.datetime.fromisoformat(e["ts"])
                   ).total_seconds() / 86400
        except (KeyError, ValueError):
            continue
        oldest = max(oldest, age)
        k = ("0-3d" if age <= 3 else "3-7d" if age <= 7 else
             "7-14d" if age <= 14 else "14-30d" if age <= 30 else ">30d")
        buckets[k] += 1
        by_event[e.get("event", "?")] = by_event.get(e.get("event", "?"), 0) + 1
        by_project[e.get("project", "?")] = by_project.get(e.get("project", "?"), 0) + 1
        if age > 30:
            stale.append({"id": e.get("id"), "days": round(age, 1),
                          "event": e.get("event", ""),
                          "project": e.get("project", ""),
                          "title": e.get("title", "")})
    return {"pending": len(open_p), "oldest_days": round(oldest, 1),
            "buckets": buckets, "by_event": by_event, "by_project": by_project,
            "stale": sorted(stale, key=lambda s: -s["days"])}


def _fmt_row(e, mark):
    return f"  #{e['id']} {mark} {e['ts'][:16]} [{e['event']}] {e['title'][:50]}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="决策推送待决台账")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="落待决（通常由 notify 层自动调用）")
    a.add_argument("--project", required=True)
    a.add_argument("--event", required=True)
    a.add_argument("--title", required=True)
    pl = sub.add_parser("list", help="列出记录（未决在前，已决只列最近 5 条）")
    pl.add_argument("--pending", action="store_true", help="只看未决")
    r = sub.add_parser("resolve", help="回流人类裁决")
    r.add_argument("pid", type=int)
    r.add_argument("outcome", choices=OUTCOMES)
    sub.add_parser("stats", help="聚合：未决/裁决分布/误报率与区间/未请求/过期/盲区")
    x = sub.add_parser("expire", help="被请求后超期没人裁的记为过期（不动旧口径存量）")
    x.add_argument("--days", type=int, default=DEFAULT_EXPIRE_DAYS)
    x.add_argument("--include-legacy", action="store_true",
                   help="连旧口径的存量一起过期——这是替人做决定，显式才做")
    a = sub.add_parser("audit", help="从未请求的记录里按周为种子随机挑几条给人看")
    a.add_argument("--k", type=int, default=5)
    sub.add_parser("purge", help="把 held-out 场景泄漏进来的未决记录结成「忽略」（显式才做）")
    args = ap.parse_args(argv)

    if args.cmd == "add":
        print(f"〔待决#{add(args.project, args.event, args.title)}〕")
    elif args.cmd == "list":
        # v1.38：旧版判定查 adds 记录里的 resolve_id（永远不存在）→ 全显 ⏳，
        # 已决结局不可见（病例：18 行全 ⏳、stats 未决 14 对不上）
        adds, resolves = _load()
        _zh = {"useful": "有用", "fp": "误报", "ignored": "忽略",
               "resolved": "闭环(自动)", EXPIRED: "过期"}
        open_ids = sorted(k for k in adds if k not in resolves and not is_fixture_junk(adds[k]))
        for k in open_ids:
            print(_fmt_row(adds[k], "⏳"))
        if args.pending:
            if not open_ids:
                print("  （空）")
        else:
            recent = sorted(resolves.values(),
                            key=lambda e: (e.get("ts", ""),
                                           int(e.get("resolve_id", 0))),
                            reverse=True)  # 同秒按 resolve_id 决胜：后裁决优先
            for e in recent[:5]:
                r = adds.get(int(e["resolve_id"]))
                if not r:
                    continue
                print(_fmt_row(r, f"✔{_zh.get(e.get('outcome'), '?')}"))
            if len(recent) > 5:
                print(f"  …另有 {len(recent) - 5} 笔已裁决（--pending 只看未决）")
            if not adds:
                print("  （空）")
    elif args.cmd == "resolve":
        resolve(args.pid, args.outcome)
        print(f"✔ #{args.pid} → {args.outcome}")
    elif args.cmd == "expire":
        hit = expire(days=args.days, include_legacy=args.include_legacy)
        print(f"过期 {len(hit)} 条（被请求超过 {args.days} 天没人裁）"
              + (f"：{'、'.join('#' + str(k) for k in hit[:10])}" if hit else ""))
    elif args.cmd == "audit":
        rows = audit(k=max(args.k, 1))
        if not rows:
            print("盲区审计：没有未请求的记录可看")
        else:
            print("盲区审计（本周同一批；看完带号回「有用/误报/忽略」）：")
            for e in rows:
                print(_fmt_row(e, "·"))
    elif args.cmd == "purge":
        hit = purge_fixtures()
        print(f"已把 {len(hit)} 条 held-out 场景泄漏的未决记录结成「忽略」"
              + (f"（#{hit[0]}–#{hit[-1]}）" if hit else ""))
    else:
        s = stats()
        fp = "—" if s["fp_rate"] is None else f"{s['fp_rate']:.0%}"
        iv = ""
        if s["fp_interval"][0] is not None:
            iv = f"（95% 区间 {s['fp_interval'][0]:.1%}–{s['fp_interval'][1]:.1%}，n={s['fp_decided']}）"
        print(f"待决台账：共 {s['total']} 条｜未决 {s['pending']}"
              f"（最老 {s['oldest_pending'] or '—'}）｜"
              f"裁决 有用{s['resolved']['useful']}/误报{s['resolved']['fp']}/"
              f"忽略{s['resolved']['ignored']}｜误报率 {fp}{iv}")
        print(f"未请求 {s['unrequested']} 条（事后申诉 {s['appealed']}）｜"
              f"过期 {s['expired']} 条｜旧口径存量未决 {s['legacy_pending']} 条")
        if s.get("fixture_junk"):
            print(f"另有 {s['fixture_junk']} 条是 held-out 场景泄漏的测试垃圾（不是人欠的账）——"
                  "pending.py purge 可显式结成忽略")
        if s["blind_spot"]:
            print("⚠️ 盲区：未请求的很多、申诉为零——被静默的拦截里有没有误报没人知道，"
                  "跑 pending.py audit 抽几条看")
        merged = f"｜blocked 折叠 {s['merged']} 次" if s["merged"] else ""
        if merged:
            print(merged.strip("｜"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
