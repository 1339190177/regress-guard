#!/usr/bin/env python3
"""记录和查询 regress-guard 的运行历史（越用越聪明的数据层）。

历史格式：.regress/history.jsonl（每行一个 JSON 事件）

事件类型：
  - commit_blocked: commit 被阻断（原因：untracked_files / test_failed / no_test_runner）
  - commit_passed: commit 放行
  - bypass_used: bypass 模式使用
  - f3_discovered: track 发现计划外文件
  - test_failed: 测试失败（记录失败用例）

每条事件含：
  timestamp, event, manifest_id, session_id, details{}, files[]
"""
import os
import json
import re
from datetime import datetime

# v2.0.0（批162）产物 schema 契约：写侧立桩，读侧宽容（旧行=无版本照读——
# cache_stats 对无 cached 字段旧行诚实计 miss 即此惯例）。格式变更时 bump
# 并补考古夹具（tests/fixtures/archaeology/）。
SCHEMA_VERSION = 1


def _current_session_id():
    """从环境变量推断当前 ZCode 会话 ID（证据链的过程锚点）。"""
    return (
        os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("ZCODE_SESSION_ID")
        or ""
    )


def record(regress_dir, event, manifest_id="", **details):
    """记录一条历史事件。

    证据链设计（借鉴 Harness Inspector 的 Intent→Process→Output）：
      manifest_id  = 意图锚点（哪个需求）
      session_id   = 过程锚点（哪次会话）
      commit_sha   = 产出锚点（哪个提交，commit 事件才有）
      run_id       = run 锚点（哪个自迭代 run/哨兵轮次——清单 run: 字段，
                     v2.0.0 批162 因果链；缺省无 run 的零散事件不带）

    Args:
        regress_dir: .regress/ 目录路径
        event: 事件类型（commit_blocked/commit_passed/bypass_used/f3_discovered/test_failed）
        manifest_id: 关联的清单 ID
        **details: 额外字段（如 files, reason, test_name, runner 等）
    """
    history_path = os.path.join(regress_dir, "history.jsonl")
    entry = {
        "timestamp": datetime.now().isoformat(),
        "event": event,
        "manifest_id": manifest_id,
        "schema_version": SCHEMA_VERSION,  # v2.0.0 批162：对账锚（旧行缺省=宽容读）
        # 证据链锚点：自动从环境推断（不依赖调用方传）
        "session_id": _current_session_id(),
    }
    entry.update(details)

    try:
        with open(history_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass  # 历史记录不阻断主流程

    # 遗忘机制（Ch9）：超过阈值时自动归档旧事件
    _maybe_archive(regress_dir, history_path)


def _maybe_archive(regress_dir, history_path, max_events=500):
    """history 超过 max_events 时，把旧事件移到 archive 文件。

    P2#18：先按大小短路（≈80B/行估）——旧实现每次 record() 都全量
    readlines 判归档，门禁热路径 O(n²)；不足阈值一行都不读。
    """
    try:
        if os.path.getsize(history_path) < max_events * 80:
            return  # 快路径：体积远未到阈值，不可能超条数
        with open(history_path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        if len(lines) <= max_events:
            return
        # 保留最近 max_events 条，旧的归档
        keep = lines[-max_events:]
        archive = lines[:-max_events]
        archive_path = os.path.join(regress_dir, "history-archive.jsonl")
        with open(archive_path, "a", encoding="utf-8") as f:
            f.writelines(archive)
        with open(history_path, "w", encoding="utf-8") as f:
            f.writelines(keep)
    except Exception:
        pass  # 归档失败不阻断


def load_history(regress_dir):
    """加载所有历史事件，返回 list[dict]。"""
    history_path = os.path.join(regress_dir, "history.jsonl")
    events = []
    if not os.path.exists(history_path):
        return events
    try:
        with open(history_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except Exception:
        pass
    return events


def summarize(regress_dir):
    """分析历史，输出项目级洞察（供 /regress-learn 使用）。

    Returns:
        {
            "total_commits": int,
            "blocked_count": int,
            "bypass_count": int,
            "top_f3_files": [(file, count)],   # 最常被遗漏的文件
            "top_f3_patterns": [(pattern, count)],  # 最常被遗漏的目录/模式
            "frequent_failures": [(test_name, count)],  # 最常失败的测试
            "test_runner": str,  # 项目主要用的测试运行器
            "bypass_rate": float,  # bypass 使用率
            "block_rate": float,  # 阻断率
        }
    """
    events = load_history(regress_dir)

    total_commits = sum(1 for e in events if e.get("event") in ("commit_passed", "commit_blocked"))
    blocked = [e for e in events if e.get("event") == "commit_blocked"]
    bypassed = [e for e in events if e.get("event") == "bypass_used"]

    # F3 统计（含噪声过滤，借鉴 Harness Inspector：频次≠经验）
    # 同一 session 内的重复 F3 = 重试噪声（AI 反复尝试同一提交）
    # 跨 session 的重复 F3 = 稳定经验（真正值得沉淀的规律）
    f3_all = {}       # 原始计数
    f3_sessions = {}  # 每个 F3 文件出现在几个不同 session
    for e in events:
        if e.get("event") in ("f3_discovered", "commit_blocked") and e.get("untracked_files"):
            sid = e.get("session_id", "")
            for f in e["untracked_files"]:
                f3_all[f] = f3_all.get(f, 0) + 1
                f3_sessions.setdefault(f, set()).add(sid)

    # 只保留跨 session 出现 ≥2 次的（单 session 的高频是噪声）
    f3_files = {}
    f3_noise = {}
    for f, count in f3_all.items():
        session_count = len(f3_sessions.get(f, {""}))
        if session_count >= 2:
            f3_files[f] = session_count  # 用跨session次数作为稳定度
        else:
            f3_noise[f] = count  # 记为噪声（不进经验）

    # 按目录模式聚合
    f3_patterns = {}
    for fpath, count in f3_files.items():
        parts = fpath.split("/")
        if len(parts) > 1:
            pattern = parts[0] + "/**"
            f3_patterns[pattern] = f3_patterns.get(pattern, 0) + count

    # 测试失败统计
    test_failures = {}
    runners = {}
    for e in events:
        if e.get("event") == "test_failed" and e.get("test_name"):
            name = e["test_name"]
            test_failures[name] = test_failures.get(name, 0) + 1
        if e.get("runner"):
            runners[e["runner"]] = runners.get(e["runner"], 0) + 1

    top_f3 = sorted(f3_files.items(), key=lambda x: -x[1])[:10]
    top_patterns = sorted(f3_patterns.items(), key=lambda x: -x[1])[:5]
    top_failures = sorted(test_failures.items(), key=lambda x: -x[1])[:10]

    bypass_rate = (len(bypassed) / total_commits) if total_commits else 0
    block_rate = (len(blocked) / total_commits) if total_commits else 0
    main_runner = max(runners, key=runners.get) if runners else "unknown"

    # 债务追踪：bypass 后是否有对应的 verify（还债）
    # 简单逻辑：每次 bypass_used = 欠 1 笔债；之后每次 commit_passed（测试通过）= 还 1 笔
    debt = 0
    for e in events:
        if e.get("event") == "bypass_used":
            debt += 1
        elif e.get("event") == "commit_passed" and debt > 0:
            debt -= 1  # 测试通过的提交 = 还了一笔债

    # Ch24 生产指标：质量 / 安全 / 效率 / 成本
    passed_commits = sum(1 for e in events if e.get("event") == "commit_passed")
    quality_score = round(passed_commits / total_commits, 2) if total_commits else 0  # 质量：通过率
    f3_discoveries = sum(1 for e in events if e.get("event") == "commit_blocked"
                         and e.get("reason") == "untracked_files")
    f3_rate = round(f3_discoveries / total_commits, 2) if total_commits else 0  # F3 发现率

    # 效率：一次通过率
    test_interactions = sum(1 for e in events if e.get("event") in ("commit_passed", "test_failed"))
    efficiency = round(total_commits / max(test_interactions, 1), 2)

    # 覆盖率信号：历次放行提交的平均行覆盖率（有 jest coverage 时才有值）
    covs = [e.get("coverage_pct") for e in events
            if e.get("event") == "commit_passed" and e.get("coverage_pct") is not None]
    avg_coverage = round(sum(covs) / len(covs)) if covs else None

    # （v1.75：外部提交观测消费段已删——写端模板早删，真机 252 事件零发射，
    #  恒零计数是死码；观测器复活条件=install 接线 post-commit 观测+攻击面评估）

    # Ch21 阻断原因分布
    block_reasons = {}
    for e in blocked:
        r = e.get("reason", "unknown")
        block_reasons[r] = block_reasons.get(r, 0) + 1

    return {
        "total_commits": total_commits,
        "blocked_count": len(blocked),
        "bypass_count": len(bypassed),
        "top_f3_files": top_f3,
        "top_f3_patterns": top_patterns,
        "top_f3_noise": sorted(f3_noise.items(), key=lambda x: -x[1])[:5],  # 已过滤的噪声
        "avg_coverage_pct": avg_coverage,  # 平均行覆盖率（None=无覆盖率数据）
        "frequent_failures": top_failures,
        "test_runner": main_runner,
        "bypass_rate": round(bypass_rate, 2),
        "block_rate": round(block_rate, 2),
        "tech_debt": debt,
        # Ch24 四维指标
        "quality_score": quality_score,    # 质量：commit 通过率（越高越好）
        "f3_rate": f3_rate,                # 安全：计划外改动发现率
        "efficiency": efficiency,          # 效率：一次通过率
        "bypass_rate_pct": round(bypass_rate * 100),  # 安全：绕过百分比
        # Ch21 阻断原因分布
        "block_reasons": block_reasons,
    }


def nudge_effectiveness(regress_dir):
    """块消息有效性（v1.47，B2 影子采集——只测不拦，阈值先影子）。

    GEPA 评分环落地：拦截消息本身就是提示词（steer agent 下一动作），
    同清单同原因反复被拦 = 消息没把 agent 教会的直接信号。
    判据（顾问定，影子期只标注不拦截）：
      ≥2 次 → repeat（告警级）
      ≥3 次 且（跨 ≥2 会话 或 时间跨 ≥7 天）→ ineffective_candidate
    分母恒带（该键总拦截数）——小样本噪声的第一道防线。
    """
    from collections import defaultdict
    events = load_history(regress_dir)
    groups = defaultdict(list)
    for e in events:
        if e.get("event") == "commit_blocked":
            groups[(str(e.get("manifest_id") or ""),
                    str(e.get("reason") or "unknown"))].append(e)
    rows = []
    for (mid, reason), es in sorted(groups.items(),
                                    key=lambda kv: -len(kv[1])):
        sessions = {str(e.get("session_id") or "") for e in es}
        ts = sorted(str(e.get("timestamp") or "") for e in es)
        try:
            from datetime import datetime as _dt
            span_days = (_dt.fromisoformat(ts[-1]) - _dt.fromisoformat(ts[0])
                         ).days if len(ts) > 1 else 0
        except ValueError:
            span_days = 0
        flag = ""
        if len(es) >= 3 and (len(sessions) >= 2 or span_days >= 7):
            flag = "ineffective_candidate"
        elif len(es) >= 2:
            flag = "repeat"
        rows.append({"manifest_id": mid, "reason": reason,
                     "blocks": len(es),            # 分母恒带
                     "sessions": len(sessions), "span_days": span_days,
                     "flag": flag})
    return rows


def recall_effectiveness(regress_dir):
    """召回有效性代理（v1.58，B3——弱证据，只排序不回流）。

    对每条 rule_recall 沿事件序找同 manifest 的下一个 commit_passed：
      其间无同 manifest 的 commit_blocked → resolved_clean（顾问"干净才计"）
      有 → resolved_shadow（解决时另有干预，召回贡献未知——单列不加总）
      无放行 → pending
    诚实边界：事件序代理非因果（GEPA 6.3 同防线）；真值仍靠人读与
    advisor_adoption 同族的前向采集。
    """
    events = load_history(regress_dir)
    rows = []
    for i, e in enumerate(events):
        if e.get("event") != "rule_recall":
            continue
        mid = str(e.get("manifest_id") or "")
        outcome = "pending"
        for e2 in events[i + 1:]:
            if str(e2.get("manifest_id") or "") != mid:
                continue  # 跨清单事件不干扰
            ev = e2.get("event")
            if ev == "commit_blocked":
                outcome = "resolved_shadow"
                break
            if ev == "commit_passed":
                outcome = "resolved_clean"
                break
        rows.append({"manifest_id": mid, "reason": str(e.get("reason") or ""),
                     "n": e.get("n"), "outcome": outcome})
    return rows


def block_heatmap(regress_dir):
    """拦截热力图（v1.62，B7）：commit_blocked 按 reason 聚合频次。

    用途：召回接线扩点判据的数据接口（v1.54 只挂高频3点——"扩点看数据"，
    高频 reason 即下一个该接召回的拦截点）。reason 缺失归 unknown 桶。
    v1.83（072）新键标注：每 reason 附首现时间，14 天内首现标 new=True——
    "老病复发"与"新病露头"一眼分开（顾问降级版：先量测可见性，淹没活体
    出现再谈冻结）。"""
    from collections import defaultdict
    import datetime as _dt
    groups = defaultdict(list)
    for e in load_history(regress_dir):
        if e.get("event") == "commit_blocked":
            groups[str(e.get("reason") or "unknown")].append(e)
    now = _dt.datetime.now()
    rows = []
    for reason, es in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        first = min((str(e.get("timestamp") or "") for e in es), default="")
        is_new = False
        if first:
            try:
                is_new = (now - _dt.datetime.fromisoformat(first)).days <= 14
            except ValueError:
                pass
        rows.append({"reason": reason, "blocks": len(es),
                     "manifests": len({str(e.get("manifest_id") or "") for e in es}),
                     "last": max((str(e.get("timestamp") or "") for e in es), default=""),
                     "first": first, "new": is_new})
    return rows


def build_trace(regress_dir, run=None):
    """构建交付链视图（借鉴 Harness Inspector 的 Intent→Process→Output）。

    把 history.jsonl 按 意图(manifest) → 过程(session) → 产出(commit) 组织。
    输出人类可读的文本交付链，供 /regress-trace 展示。
    run（v2.0.0 批162）：只列带该 run_id 的事件——跨执行体因果链的查询面
    （自迭代 run/哨兵轮次一屏看全；无 run 锚的零散事件不在此视图）。
    """
    events = load_history(regress_dir)
    if run:
        events = [e for e in events if e.get("run_id") == run]

    # 按 manifest 分组（意图锚点）
    by_manifest = {}
    for e in events:
        mid = e.get("manifest_id") or "(无清单)"
        by_manifest.setdefault(mid, []).append(e)

    lines = []
    for mid, evts in sorted(by_manifest.items()):
        evts.sort(key=lambda x: x.get("timestamp", ""))

        # 意图
        first = evts[0]
        lines.append(f"📌 {mid}  ({first.get('timestamp', '?')[:19]})")

        # 按 session 分组（过程锚点）
        by_session = {}
        for e in evts:
            sid = e.get("session_id") or "?"
            by_session.setdefault(sid, []).append(e)

        for sid, sevts in by_session.items():
            sid_label = sid[:12] if sid and sid != "?" else "未知会话"
            lines.append(f"   └─ 会话 {sid_label}")

            for e in sevts:
                ev = e.get("event", "?")
                ts = e.get("timestamp", "")[11:19]
                icon = {"commit_passed": "✅", "commit_blocked": "🚫",
                        "bypass_used": "⚡", "test_failed": "❌",
                        "f3_discovered": "🔍", "error": "⚠️"}.get(ev, "·")
                detail = ""
                if ev == "commit_blocked":
                    reason = e.get("reason", "?")
                    files = e.get("untracked_files", [])
                    detail = f" {reason}" + (f" → {files[0]}" if files else "")
                elif ev == "commit_passed":
                    runner = e.get("runner", "?")
                    head = e.get("base_head", "")
                    detail = f" ({runner})" + (f" @{head}" if head else "")
                elif ev == "bypass_used":
                    detail = f" 到期 {e.get('expires', '?')[:19]}"
                lines.append(f"       {icon} {ts} {ev}{detail}")

        # 产出锚点
        passed = [e for e in evts if e.get("event") == "commit_passed"]
        if passed:
            lines.append(f"   📦 产出: {len(passed)} 次放行提交")
        lines.append("")

    return "\n".join(lines) if lines else "（暂无历史事件）"


def telemetry(regress_dir):
    """遥测双文件统一视图（v1.74，063）：一屏看两套并行账本。

    history.jsonl = guard record() 所写（字段 event/timestamp——门禁拦截/通过/
    自检类）；journal/events.jsonl = journal.py 所写（字段 kind/ts——生命周期/
    顾问/哨兵类）。grep 前先认对文件（2026-09-20 哨兵误切文件烧四刀的教训）。
    """
    import glob
    out = {}
    hp = os.path.join(regress_dir, "history.jsonl")
    try:
        evs = [json.loads(ln) for ln in
               open(hp, encoding="utf-8", errors="replace").read().splitlines() if ln.strip()]
        out["history"] = {"file": "history.jsonl", "fields": "event/timestamp",
                          "events": len(evs),
                          "last": evs[-1].get("event") if evs else None,
                          "last_ts": evs[-1].get("timestamp") if evs else None}
    except FileNotFoundError:
        out["history"] = {"file": "history.jsonl", "missing": True}
    jp = os.path.join(regress_dir, "journal", "events.jsonl")
    try:
        evs = [json.loads(ln) for ln in
               open(jp, encoding="utf-8", errors="replace").read().splitlines() if ln.strip()]
        out["journal"] = {"file": "journal/events.jsonl", "fields": "kind/ts",
                          "events": len(evs),
                          "last": evs[-1].get("kind") if evs else None,
                          "last_ts": evs[-1].get("ts") if evs else None}
    except FileNotFoundError:
        out["journal"] = {"file": "journal/events.jsonl", "missing": True}
    arch = sorted(os.path.basename(a) for a in
                  glob.glob(os.path.join(regress_dir, "history-archive*.jsonl")))
    if arch:
        out["history"]["archives"] = arch
    return out


def feature_fire_health(regress_dir, registry_path=None):
    """特性零火探测（v1.87.5，098：086 Pattern B 探针打捞）。

    特性注册表（工作区 .regress/feature-registry.json，本仓播种）× history
    折叠 → 每特性 {slug, shipped_at, days_since, fires, status}：
    firing（窗口内有 marker 命中）/ zero-fire（超窗零命中）/ unmeasurable
    （marker 无法映射到 history——如 v1.80 治理行不写事件，不可测性本身
    即发现：要么补量测位要么承认永远盲）。marker 语法：{"event": 名} 或
    {"event": 名, "field": k, "value": v}。"""
    import time as _time
    if registry_path is None:
        registry_path = os.path.join(regress_dir, "feature-registry.json")
    # 批238：「缺失」与「损坏」分开报——此前一句 "missing or corrupt" 把
    # 「路径传错」（传了项目根而不是 .regress 目录）也说成注册表坏了。
    try:
        with open(registry_path, encoding="utf-8") as f:
            registry = json.load(f)
    except (IOError, OSError):
        return {"error": "missing", "registry_path": registry_path, "features": []}
    except json.JSONDecodeError:
        return {"error": "corrupt", "registry_path": registry_path, "features": []}
    # v1.88.2（101）双文件折叠：journal 条目按 kind 归一为 event 并入事件流
    # （v1.74 遥测双文件概念在探针面的兑现）——marker 谓词不变，只扩事件源。
    events = load_history(regress_dir)
    jp = os.path.join(regress_dir, "journal", "events.jsonl")
    try:
        with open(jp, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    j = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(j, dict) and j.get("kind"):
                    events.append({"event": j.get("kind"),
                                   "timestamp": j.get("ts") or j.get("timestamp"),
                                   **{k: v for k, v in j.items()
                                      if k not in ("kind", "ts")}})
    except (IOError, OSError):
        pass
    now = _time.time()
    rows = []
    for feat in registry if isinstance(registry, list) else []:
        slug = str(feat.get("slug") or "?")
        marker = feat.get("fire_marker") or {}
        ev_name = marker.get("event")
        window = float(feat.get("window_days") or 30)
        # 129：注册行 ISO 字符串（批127 手笔曾令本命令整崩两日）——双格式兼容；
        # 其他不可解析格式按 0 处理（days_since 大，老特征按 zero-fire 展示）
        shipped_raw = feat.get("shipped_at") or 0
        try:
            shipped = float(shipped_raw)
        except (TypeError, ValueError):
            try:
                from datetime import datetime as _dt
                shipped = _dt.fromisoformat(str(shipped_raw)).timestamp()
            except (ValueError, TypeError):
                shipped = 0.0
        days_since = (now - shipped) / 86400 if shipped else None
        if not ev_name:
            fires, status = 0, "unmeasurable"
        else:
            hits = [e for e in events if e.get("event") == ev_name and (
                not marker.get("field")
                or e.get(marker["field"]) == marker.get("value"))]

            def _dated(e):
                # 定不了时间的事件不进窗口计数（双文件折叠后 journal 侧
                # schema 漂移不该炸探针——v1.88.2/101 FP1）
                try:
                    return _time.mktime(_time.strptime(
                        str(e.get("timestamp") or "")[:19],
                        "%Y-%m-%dT%H:%M:%S")) >= shipped
                except ValueError:
                    return False
            recent = [e for e in hits if not shipped or _dated(e)]
            fires = len(recent)
            status = "firing" if fires > 0 else (
                "zero-fire" if (days_since or 0) > window else "warmup")
        rows.append({"slug": slug, "shipped_at": feat.get("shipped_at"),
                     "days_since": round(days_since, 1) if days_since else None,
                     "fires": fires, "status": status})
    return {"features": rows}


# ─── v2.8.35（批238）信号账本：逐门禁、逐提示、每单摩擦 ───────────────
# 读数层：只聚合不动作。衰减律（退役/降级）另批。

_GATE_EVENTS = ("commit_passed", "commit_blocked", "commit_warned")


def _sorted_events(regress_dir):
    events = [e for e in _load_history_with_archive(regress_dir) if isinstance(e, dict)]
    return sorted(events, key=lambda e: str(e.get("timestamp") or ""))


def gate_signals(regress_dir):
    """逐门禁信号账本：每条登记过的拦截原因在本项目开了几次火。

    数据直接取自既有 history 事件（live+归档全窗口），不另记账——history
    已经逐条记了每次拦截的原因，再记一遍是第二份真相。

    - base_rate：开火数 ÷ 门禁评估次数。分母只数门禁自己发的事件
      （commit_passed / commit_blocked / commit_warned）——提交观测、纠正提醒
      一类的旁路事件不是「门禁评估了一次提交」，混进来会把基率摊薄。
    - retire_candidate：零火、观测窗已过该类别的退役期、且门禁至少评估过一次。
      退役期 0（safety）永不为候选。只是候选——动作归衰减律。
    - 观测窗：最早一条门禁事件到最近一条的天数。
    """
    from collections import Counter
    from gate_registry import GATES, gate_meta
    events = [e for e in _sorted_events(regress_dir) if e.get("event") in _GATE_EVENTS]
    commits = len(events)
    span_days = 0.0
    if events:
        t0 = _parse_ts(events[0].get("timestamp"))
        t1 = _parse_ts(events[-1].get("timestamp"))
        if t0 is not None and t1 is not None:
            span_days = max(0.0, (t1 - t0).total_seconds() / 86400)
    fires, first, last = Counter(), {}, {}
    for e in events:
        if e.get("event") != "commit_blocked":
            continue
        reason = str(e.get("reason") or "")
        if not reason:
            continue
        fires[reason] += 1
        first.setdefault(reason, str(e.get("timestamp")))
        last[reason] = str(e.get("timestamp"))
    rows = []
    for rid in sorted(set(GATES) | set(fires)):
        meta = gate_meta(rid)
        n = int(fires.get(rid, 0))
        retire_days = int(meta["retire_days"])
        rows.append({
            "id": rid, "registered": rid in GATES, "klass": meta["klass"],
            "what": meta["what"], "escape": meta["escape"], "retire_days": retire_days,
            "fires": n, "base_rate": (n / commits) if commits else None,
            "first": first.get(rid), "last": last.get(rid),
            "status": "firing" if n else "zero-fire",
            "retire_candidate": bool(n == 0 and commits > 0 and retire_days > 0
                                     and span_days >= retire_days),
        })
    by_class = Counter()
    for reason, n in fires.items():
        by_class[gate_meta(reason)["klass"]] += n
    return {"commits": commits, "span_days": round(span_days, 1),
            "gates": rows, "blocks_by_class": dict(by_class)}


def hint_signals(regress_dir, days=30):
    """逐提示信号账本：数据取自 signal-ledger.json 的按天桶。"""
    from signal_ledger import rates
    return rates(regress_dir, days=days)


def friction(regress_dir, days=None):
    """每单摩擦：一张清单从开工到首次放行被拦了几次、拦在哪一类。

    「门禁有没有用」和「门禁有多吵」是两个问题。实质类拦截多说明门禁在
    拦真东西；形式类占大头说明该做前馈（机器补写），而不是继续靠拦。
    - dist：首次放行前的拦截次数分布（5 = 五次及以上，封顶）。
    - first_pass_rate：零拦截直接放行的清单占比。
    - by_class / class_share：窗口内全部拦截（含无清单归属的）按登记类别计数。
    """
    from collections import Counter, defaultdict
    from datetime import timedelta
    from gate_registry import gate_meta
    events = _sorted_events(regress_dir)
    if days:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        events = [e for e in events if str(e.get("timestamp") or "") >= cutoff]
    by_manifest = defaultdict(list)
    for e in events:
        mid = str(e.get("manifest_id") or "")
        if mid:
            by_manifest[mid].append(e)
    dist = Counter()
    blocks_before = 0
    for lst in by_manifest.values():
        blocks = 0
        passed = False
        for e in lst:
            ev = e.get("event")
            if ev == "commit_passed":
                passed = True
                break
            if ev == "commit_blocked":
                blocks += 1
        if passed:
            dist[min(blocks, 5)] += 1
            blocks_before += blocks
    total = sum(dist.values())
    by_class = Counter()
    for e in events:
        if e.get("event") == "commit_blocked" and e.get("reason"):
            by_class[gate_meta(e.get("reason"))["klass"]] += 1
    blocks_total = sum(by_class.values())
    return {
        "window_days": days,
        "manifests_passed": total,
        "dist": {str(k): dist.get(k, 0) for k in range(6)},
        "first_pass_rate": (dist.get(0, 0) / total) if total else None,
        "blocks_before_first_pass": blocks_before,
        "by_class": dict(by_class),
        "class_share": ({k: v / blocks_total for k, v in by_class.items()} if blocks_total else {}),
    }


def _pct(value):
    return f"{value:.0%}" if isinstance(value, float) else "缺（零样本）"


def loop_health(regress_dir, window=20, min_samples=5):
    """回路闭合（v2.8.37 批240）——门禁在这个项目最近是不是真的在验东西。

    盖章率回答「历史上有没有空转」，这里回答「现在有没有在验」：只看最近
    window 次放行（commit_passed），数其中有多少真跑过测试（runner 不是 none，
    或命中了测试缓存——命中说明同一棵树刚才被真跑过）。
      closed   真跑占比不低于 80%
      partial  介于两者之间
      open     真跑占比不高于 20%
      idle     放行不足 min_samples 次——样本不足，不下结论；不等于开路
    没跑的按 note 分桶（no_active_manifest / quick_no_runner_exempt ……），下一步
    该做什么就看这一栏。两条线是定的，不是测出来的：它们只影响读数与会话启动时的
    一行提示，不拦任何东西。
    标本：真实项目 T 根 594 次零测试放行，一个多月没人发现。
    """
    from collections import Counter
    passes = [e for e in _sorted_events(regress_dir) if e.get("event") == "commit_passed"]
    recent = passes[-window:]
    n = len(recent)
    if n < min_samples:
        return {"state": "idle", "window": n, "ran": 0, "rate": None,
                "span_days": None, "unverified_by": {}}

    def _ran(e):
        return (str(e.get("runner") or "none") not in ("", "none")) or bool(e.get("cached"))

    ran = sum(1 for e in recent if _ran(e))
    unverified = Counter(str(e.get("note") or "未注明") for e in recent if not _ran(e))
    rate = ran / n
    state = "closed" if rate >= 0.8 else ("open" if rate <= 0.2 else "partial")
    t0, t1 = _parse_ts(recent[0].get("timestamp")), _parse_ts(recent[-1].get("timestamp"))
    span = round((t1 - t0).total_seconds() / 86400, 1) if t0 and t1 else None
    return {"state": state, "window": n, "ran": ran, "rate": rate,
            "span_days": span, "unverified_by": dict(unverified)}


def format_loop_health(regress_dir):
    lh = loop_health(regress_dir)
    why = "、".join(f"{k} {v}" for k, v in sorted(lh["unverified_by"].items(),
                                                   key=lambda kv: -kv[1])[:3])
    span = f"，跨 {lh['span_days']:g} 天" if lh["span_days"] is not None else ""
    if lh["state"] == "idle":
        return (f"回路闭合：样本不足（最近只有 {lh['window']} 次放行，不下结论——不等于开路）")
    head = {"closed": "回路闭合：闭合", "partial": "回路闭合：部分开路",
            "open": "回路闭合：⚠️ 开路"}[lh["state"]]
    line = (f"{head}｜最近 {lh['window']} 次放行{span}，真跑测试 {lh['ran']} 次"
            f"（{lh['rate']:.0%}）")
    if why:
        line += f"｜没跑的原因：{why}"
    if lh["state"] == "open":
        line += "——接 test_runner.cmd 显式声明测试命令，或提交前先立清单"
    return line


# ─── v2.8.39（批242）字段衰变报告与准入回执的消费闭环 ────────────────
COLD_RATE = 0.10        # 填写率低于这个数的字段标冷（只是标注，不触发任何动作）
_PLACEHOLDER_ONLY = {"无", "不适用", "无结构性影响", "否", "没有", "不做"}


def _is_filled(value):
    """键在而且值不是空的——空串、空列表、空字典、引号空串都不算填。"""
    if value is None:
        return False
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) > 0
    return str(value).strip() not in ("", "''", '""', "{}", "[]")


def field_usage(regress_dir):
    """字段衰变报告：清单的每个 frontmatter 字段与正文小节，填了多少。

    标本（2026-11-24 自仓实测）：assumptions 97.5% 为空、ambiguities_resolved 98%
    为空、ADR 与影响面 0 份——冷字段的通病是靠善意填写、没人读。报告只出读数：
    从模板里删字段是不可逆的方向性决定，等报告在多个项目上跑过再裁。
    - frontmatter：present=带这个键的清单数，filled=键在且值非空
    - 小节：present=有这个二级标题的清单数，filled=去掉模板占位后还有正文的
    解析不了的清单跳过（清单是 AI 写的自由产物，坏一份不拖累其余）。"""
    import glob
    try:
        from manifest_parser import parse_frontmatter
    except ImportError:
        return None
    keys, sections = {}, {}
    n = 0
    for path in sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md"))):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        m = re.match(r"^---\n(.*?)\n---", text, re.S)
        if not m:
            continue
        n += 1
        try:
            fm = parse_frontmatter(path) or {}
        except Exception:
            fm = {}
        if isinstance(fm, dict):
            for k, v in fm.items():
                row = keys.setdefault(k, {"present": 0, "filled": 0})
                row["present"] += 1
                if _is_filled(v):
                    row["filled"] += 1
        parts = re.split(r"^## (.+?)\s*$", text[m.end():], flags=re.M)
        for i in range(1, len(parts) - 1, 2):
            title = re.sub(r"[（(].*$", "", parts[i]).strip()
            if not title:
                continue
            row = sections.setdefault(title, {"present": 0, "filled": 0})
            row["present"] += 1
            content = re.sub(r"\{\{.*?\}\}", "", parts[i + 1], flags=re.S)   # 模板占位
            content = re.sub(r"[>\s|*\-#`：:，,。.、（）/]", "", content)
            # 多于 6 个实义字符才算写了正文——一句话的真答案（「回滚：git revert
            # 即回滚」）要算，只有标题或一个「无」字的不算
            if len(content) > 6 and content not in _PLACEHOLDER_ONLY:
                row["filled"] += 1
    return {"manifests": n, "frontmatter": keys, "sections": sections}


def format_field_usage(regress_dir):
    fu = field_usage(regress_dir)
    if not fu or not fu["manifests"]:
        return "字段衰变报告：缺（没有可读的清单）"
    lines = [f"字段衰变报告：{fu['manifests']} 份清单（填写率低于 {COLD_RATE:.0%} 标冷）"]

    def _rows(table):
        n = fu["manifests"]
        for k, row in sorted(table.items(),
                             key=lambda kv: (kv[1]["filled"] / n, -kv[1]["present"], kv[0])):
            cover = row["filled"] / n           # 覆盖率=填了的 ÷ 全部清单
            if cover < COLD_RATE:
                mark = "❄️ "
            elif row["filled"] < row["present"] * (1 - COLD_RATE):
                mark = "   "
            else:
                mark = "   "
            yield (f"  {mark}{k}：填了 {row['filled']}/{n}（覆盖 {cover:.0%}；"
                   f"出现的 {row['present']} 份里 {row['filled']} 份有内容）")

    lines.append("frontmatter 字段（按覆盖率排序——键都很少出现的字段，"
                 "「出现的那几份都填了」不等于不冷）：")
    lines += list(_rows(fu["frontmatter"]))
    # 正文小节只列模板里定义过的：清单是 AI 写的自由产物，逐条列自由小节是噪声
    template = _template_sections()
    named = {t: fu["sections"][t] for t in template if t in fu["sections"]}
    free = {t: row for t, row in fu["sections"].items() if t not in named}
    lines.append("正文小节（模板里定义过的）：")
    lines += list(_rows(named)) or ["  （无）"]
    if free:
        lines.append(f"  另有 {len(free)} 种模板之外的自由小节，合计 "
                     f"{sum(r['present'] for r in free.values())} 份次——未逐条列")
    echo = entry_echo(regress_dir)
    if echo["reports"]:
        lines.append("准入回执的消费闭环：")
        lines.append("  " + format_entry_echo(echo))
    return "\n".join(lines)


def _template_sections():
    """清单模板里定义过的二级标题（去掉括号说明），按模板顺序。读不到返回空。"""
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "..", "..", "..", "templates", "regress-manifest.md"),   # 源码布局
                 os.path.join(here, "..", "templates", "regress-manifest.md")):              # 部署布局
        try:
            with open(os.path.normpath(cand), encoding="utf-8") as f:
                text = f.read()
            break
        except OSError:
            continue
    else:
        return []
    out = []
    for title in re.findall(r"^## (.+?)\s*$", text, flags=re.M):
        t = re.sub(r"[（(].*$", "", title).strip()
        if t and t not in out:
            out.append(t)
    return out


def entry_echo(regress_dir):
    """准入回执的消费闭环读数（批242）：回执点名的缺件，后来有没有被补上。

    只报不拦的东西最大的风险是没人读。读数回答一个问题：回执点名之后，同一份
    清单还有没有被门禁以同类原因拦下——有，说明回执当时没被消费。
    回执 fossil 由 plan_approve 落（kind=entry_report，带 missing 清单）。"""
    from collections import Counter
    reports = []
    jp = os.path.join(regress_dir, "journal", "events.jsonl")
    try:
        with open(jp, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("kind") == "entry_report":
                    reports.append(e)
    except OSError:
        pass
    # 回执里的一类缺件对应门禁的哪些拦截原因
    reason_of = {"acceptance": ("acceptance_missing", "acceptance_open"),
                 "scan_missing": ("scan_missing",), "boundary_empty": ()}
    blocked = []
    for e in _sorted_events(regress_dir):
        if e.get("event") == "commit_blocked" and e.get("reason") and e.get("manifest_id"):
            blocked.append((str(e.get("manifest_id")), str(e.get("timestamp") or ""),
                            str(e["reason"])))
    named, still, unrecorded, decisions, hits = Counter(), 0, 0, 0, 0
    for r in reports:
        unrecorded += 1 if r.get("unrecorded") else 0
        decisions += int(r.get("decisions") or 0)
        hits += int(r.get("rule_hits") or 0)
        for kind in r.get("missing") or []:
            named[kind] += 1
            if any(mid == r.get("manifest_id") and str(r.get("ts") or "") <= ts
                   and reason in reason_of.get(kind, ())
                   for mid, ts, reason in blocked):
                still += 1
    return {"reports": len(reports), "named": dict(named), "still_blocked": still,
            "unrecorded": unrecorded, "decisions": decisions, "rule_hits": hits}


def format_entry_echo(echo):
    named = "、".join(f"{k} {v}" for k, v in sorted(echo["named"].items())) or "无"
    tail = ("——点名之后仍被门禁以同类原因拦下，回执当时没被消费" if echo["still_blocked"]
            else "——点名之后没有被同类原因拦过")
    return (f"{echo['reports']} 次｜自决项未记录 {echo['unrecorded']} 次｜点名缺件 {named}"
            f"｜点名后仍被拦 {echo['still_blocked']} 次{tail}｜规律命中合计 {echo['rule_hits']} 次")


# ─── v2.8.40（批243）提交信息机器生成 ─────────────────────────────────
PENDING_COUNTS = "（套件计数待门禁实测后补在行尾）"


def _active_for_session(regress_dir):
    """进行中的清单；多份时优先盖着本会话戳的。没有返回 None。"""
    from manifest_parser import parse_frontmatter
    import glob
    sid = _current_session_id()
    best, best_owned = None, None
    for path in sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md")),
                       reverse=True):
        try:
            data = parse_frontmatter(path) or {}
        except Exception:
            continue
        if not isinstance(data, dict) or data.get("status") not in ("in-progress", "verifying"):
            continue
        if best is None:
            best = path
        if sid and sid in str(data.get("session") or "") and best_owned is None:
            best_owned = path
    return best_owned or best


def commitmsg(regress_dir, repo_dir=None, now=None):
    """按进行中的清单与测试缓存拼一条提交信息（批243）。

    自仓 285 次拦截里，提交信息三条规则（缺清单号、计数不符、缺计数）与复合暂存
    共 131 次——清单号与测试计数都是机器手里现成的数据，却让人每次手抄，抄错再被拦。
    这里把它们拼成一条可直接用的。不自动提交：用不用是人或 AI 的事。

    计数取自测试缓存里本树的通过结果（lookup 自带时效，过期即视为没有）；没有就不编
    数字，注明待补——缓存里的数是某一刻的实测，门禁以当轮为准，所以带上它的时刻。
    需求首句过同一套脱敏并压成单行（它会被写进 git 历史）。
    返回 {"message", "manifest", "counts"} 或 {"error"}。"""
    from manifest_parser import get_all_changed_files, parse_frontmatter
    from redact import redact
    path = _active_for_session(regress_dir)
    if not path:
        return {"error": "没有进行中的清单——先立清单（/regress-plan）或走 /regress-quick"}
    try:
        data = parse_frontmatter(path) or {}
    except Exception:
        data = {}
    mid = str(data.get("id") or os.path.basename(path))
    requirement = redact(" ".join(str(data.get("requirement") or "").split()))
    first = re.split(r"[。；;]", requirement, 1)[0].strip()[:60] or "（需求为空）"
    try:
        n_changes = len(get_all_changed_files(path))
    except Exception:
        n_changes = len(data.get("planned_changes") or [])
    counts, cache_at = None, ""
    try:
        from test_cache import lookup
        hit = lookup(repo_dir or os.getcwd(), regress_dir)
        if hit:
            result = hit.get("result") or {}
            if result.get("total"):
                counts = f"{result.get('passed')}/{result.get('total')}"
                cache_at = datetime.fromtimestamp(float(hit.get("ts") or 0)).strftime("%m-%d %H:%M")
    except Exception:
        counts = None    # 缓存是优化位：读不到就少一段计数
    body = f"{mid}：{first}\n\n改动点 {n_changes} 处；验收标准与证据见清单。"
    if counts:
        body += f"（测试计数取自 {cache_at} 的缓存，门禁以当轮实测为准）\n；{counts}"
    else:
        body += PENDING_COUNTS
    return {"message": body, "manifest": mid, "counts": counts}


def format_commitmsg(data):
    if "error" in data:
        return data["error"]
    return data["message"]


# ─── v2.8.42（批245）母计划汇总：清单的父链接 ───────────────────────
# 清单是工单级合同（自仓中位数四到五个文件），档位是轻重不是粒度——清单之间
# 是平的。母计划在它上面一层：没有父链接，母计划下有几张单、各走到哪只能靠
# 人脑维护。parent 可选：七成清单是独立小批，强制填只会逼人写一个假的父引用。

def planboard(regress_dir):
    """按 parent 汇总清单。返回 {"manifests", "unparented", "plans": {parent: {...}}}。

    parent 是母计划的引用（路径或标识），原样作为键。没有 parent 或值为空的按
    独立清单计数，不塞进任何母计划。读不出 frontmatter 的清单跳过。
    汇总只是读数：parent 指向的文件不在版本控制里时会漂移，本读数不管它。"""
    import glob
    try:
        from manifest_parser import parse_frontmatter
    except ImportError:
        return None
    plans, n, unparented = {}, 0, 0
    for path in sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md"))):
        try:
            data = parse_frontmatter(path) or {}
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        n += 1
        parent = str(data.get("parent") or "").strip()
        if not parent or parent.lower() in ("none", "null", "~", '""', "''"):
            unparented += 1
            continue
        row = plans.setdefault(parent, {"total": 0, "by_status": {}, "children": []})
        row["total"] += 1
        status = str(data.get("status") or "?")
        row["by_status"][status] = row["by_status"].get(status, 0) + 1
        row["children"].append(str(data.get("id") or os.path.basename(path)))
    return {"manifests": n, "unparented": unparented, "plans": plans}


def format_planboard(regress_dir):
    board = planboard(regress_dir)
    if not board or not board["manifests"]:
        return "母计划汇总：缺（没有可读的清单）"
    lines = [f"母计划汇总：{board['manifests']} 份清单｜带父链接 {board['manifests'] - board['unparented']} 份"
             f"｜独立清单 {board['unparented']} 份（没有 parent，不归属任何母计划）"]
    for parent, row in sorted(board["plans"].items(), key=lambda kv: -kv[1]["total"]):
        by = "、".join(f"{k} {v}" for k, v in sorted(row["by_status"].items(),
                                                       key=lambda kv: -kv[1]))
        lines.append(f"  {parent[:70]}：{row['total']} 份（{by}）")
    if len(board["plans"]) > 12:
        lines.append(f"  …共 {len(board['plans'])} 份母计划，只列前 12 份")
    return "\n".join(lines[:14])


def format_signals(regress_dir, days=30):
    from gate_registry import HINTS
    g = gate_signals(regress_dir)
    h = hint_signals(regress_dir, days=days)
    lines = [f"信号账本：门禁评估 {g['commits']} 次（观测窗 {g['span_days']:g} 天）"]
    comp = "、".join(f"{k} {v}" for k, v in sorted(g["blocks_by_class"].items()))
    lines.append("  拦截构成：" + (comp or "无拦截"))
    fired = sorted((r for r in g["gates"] if r["fires"]), key=lambda r: -r["fires"])
    lines.append("  开过火的门禁：" + ("" if fired else "无"))
    for r in fired:
        rate = f"{r['base_rate']:.1%}" if r["base_rate"] is not None else "—"
        lines.append(f"    {r['fires']:>4} 次（{rate}）[{r['klass']}] {r['id']}——{r['what']}")
    zero = [r["id"] for r in g["gates"] if not r["fires"]]
    lines.append(f"  零火：{len(zero)} 条" + (f"（{'、'.join(zero)}）" if zero else ""))
    cand = [r["id"] for r in g["gates"] if r["retire_candidate"]]
    lines.append("  退役候选（零火且观测窗已过退役期，动作归衰减律）："
                 + ("、".join(cand) if cand else "无"))
    unreg = [r["id"] for r in g["gates"] if not r["registered"]]
    if unreg:
        lines.append("  ⚠️ 未登记的拦截原因：" + "、".join(unreg))
    # 批239：休眠与静音是读数产生的动作，读数里也要看得见它们此刻的状态
    try:
        from gate_dormancy import dormant_set, gate_mode
        gm = gate_mode(regress_dir)
        if gm != "off":
            how = "只标记不动作" if gm == "shadow" else "放行一次后唤醒"
            sleeping = sorted(dormant_set(regress_dir))
            lines.append(f"  门禁休眠（模式 {gm}：{how}）："
                         + ("、".join(sleeping) if sleeping else "无"))
        else:
            lines.append("  门禁休眠：衰减律已关")
    except Exception:
        pass
    p = h["prompts"]
    lines.append(f"  入口提示（近 {h['days']} 天，{h['days_covered']} 天有数）："
                 f"短输入 {p.get('short', 0)} 条、长输入 {p.get('long', 0)} 条")
    if not h["hints"]:
        lines.append("    暂无命中记录")
    from signal_ledger import load as _load_ledger
    muted = (_load_ledger(regress_dir).get("muted") or {})
    if muted:
        lines.append("  已静音的入口提示："
                     + "、".join(f"{k}（自 {v}）" for k, v in sorted(muted.items())))
    for hid, row in sorted(h["hints"].items(), key=lambda kv: -(kv[1]["short"]["would"])):
        desc = HINTS.get(hid, ("", "未登记"))[1]
        parts = []
        for s in ("short", "long"):
            w = row[s]["would"]
            rate = row[s]["would_rate"]
            shown = row[s]["shown"]
            parts.append(f"{s} 命中 {w}（{_pct(rate) if rate is not None else '—'}，展示 {shown}）")
        mark = " 🔇 已静音" if hid in muted else ""
        lines.append(f"    [{hid}]{mark} {desc}：" + "；".join(parts))
    return "\n".join(lines)


def format_friction(regress_dir, days=None):
    f = friction(regress_dir, days=days)
    scope = f"近 {days} 天" if days else "全窗口"
    lines = [f"每单摩擦（{scope}）：有过放行的清单 {f['manifests_passed']} 份",
             "  首次放行前拦截次数分布：" + " / ".join(
                 f"{k}{'+' if k == '5' else ''} 次 {v}" for k, v in f["dist"].items() if v),
             f"  零拦截首过率：{_pct(f['first_pass_rate'])}",
             f"  首次放行前累计被拦 {f['blocks_before_first_pass']} 次"]
    if f["class_share"]:
        lines.append("  全部拦截按类别：" + "、".join(
            f"{k} {f['by_class'].get(k, 0)}（{v:.0%}）" for k, v in sorted(f["class_share"].items())))
    else:
        lines.append("  全部拦截按类别：无拦截")
    lines.append("  形式与卫生类占比高 → 该做前馈（机器补写），不是继续靠拦")
    return "\n".join(lines)


def format_gate_registry(regress_dir=None):
    """登记表现打。给了 regress_dir 就并上本项目的开火数。"""
    from gate_registry import GATES
    fire_by_id = {}
    if regress_dir and os.path.isdir(regress_dir):
        fire_by_id = {r["id"]: r["fires"] for r in gate_signals(regress_dir)["gates"]}
    order = {"safety": 0, "form": 1, "hygiene": 2}
    lines = ["门禁登记表（拦什么 / 逃生口 / 退役期；标本按拦截话术转写，未逐条回溯）"]
    for rid in sorted(GATES, key=lambda k: (order[GATES[k]["klass"]], k)):
        meta = GATES[rid]
        fires = fire_by_id.get(rid)
        tail = f"｜本项目开火 {fires} 次" if fires is not None else ""
        retire = "永不休眠" if not meta["retire_days"] else f"{meta['retire_days']} 天"
        lines.append(f"  [{meta['klass']}] {rid}（退役期 {retire}{tail}）")
        lines.append(f"      拦什么：{meta['what']}")
        lines.append(f"      逃生口：{meta['escape']}")
    return "\n".join(lines)


def incremental_opportunities(regress_dir):
    """批157 校准位计数：commit_passed 里 incremental=true ∪
    note=full_calibration 的去重机会数。

    去重键=base_head（父提交 sha，顾问抓漏修复：amend/同树重试会写重复
    事件，不去重则校准被无限推迟——非保守向是漏洞）。被拦提交不写
    commit_passed → 机会数不前进 → 重试仍是校准（语义自洽）。归档轮转
    计数变小 → 校准偏早触发=保守向可接受。base_head 空（首提交/无 HEAD）
    并作一桶。字段名漂移会让计数归零 → 校准每次都触发 → 恒全量=
    安全失效形态（fail-safe），单测钉字段名防漂移。"""
    events = load_history(regress_dir)
    keys = set()
    for e in events:
        if e.get("event") != "commit_passed":
            continue
        if e.get("incremental") is True or e.get("note") == "full_calibration":
            keys.add(str(e.get("base_head") or ""))
    return len(keys)


def cache_stats(regress_dir):
    """缓存命中遥测（v1.85.3，077）：commit_passed 的 cached 字段聚合。

    v1.85 测试缓存上线但无观测面——命中几次/省了多少秒从这里查。
    est_saved_seconds = hits × 118：118s 是本仓全量套件均时常数（估算常数，
    不自欺——字段名带 est 即此意；真实节省要等未命中事件带实测时长才可替换）。
    cached 字段缺位的旧事件计 miss（当时确实全量跑了，诚实计数）。
    """
    events = load_history(regress_dir)
    passed = [e for e in events if e.get("event") == "commit_passed"]
    hits = sum(1 for e in passed if e.get("cached"))
    misses = len(passed) - hits
    out = {
        "total": len(passed),
        "hits": hits,
        "misses": misses,
        "rate": round(hits / len(passed), 3) if passed else 0.0,
        "est_saved_seconds": hits * 118,
    }
    # v1.91.0（108）配对实验溯源：实验档在场则报实测（est 常数退役为连续性
    # 字段）。措辞边界随档：本仓本树当时、N 对、中位差。
    # v1.92.4（115）查找序列化：门禁 commit_passed 写外层工作区 .regress 而
    # 实验档在嵌套仓——单路径查找使实测口径到不了探针消费位（写入位与消费位
    # 错位）。第二候选按约定名探测（误读需同名目录+同构档，date/trials/range
    # 加 path 人读可辨）；本地档可读即优先，不因 med<=0 越过本地读嵌套。
    project_root = os.path.dirname(os.path.abspath(regress_dir))
    candidates = [
        ("project", os.path.join(regress_dir, "experiments", "cache-paired.json")),
        ("nested-repo", os.path.join(project_root, "regress-guard", ".regress",
                                     "experiments", "cache-paired.json")),
    ]
    for source, ep in candidates:
        try:
            with open(ep, encoding="utf-8") as f:
                exp = json.load(f)
            med = float(exp.get("median_delta_s") or 0)
            if med > 0:
                out["saved_seconds_measured"] = round(hits * med, 1)
                out["measured_from"] = {
                    "date": exp.get("date"), "trials": exp.get("trials"),
                    "median_delta_s": med, "range_s": exp.get("range_s"),
                    "source": source, "path": ep,
                }
            break
        except (IOError, OSError, json.JSONDecodeError, ValueError):
            continue
    return out


def _load_history_with_archive(regress_dir):
    """live + 归档全窗口。load_history 只读 live——live 满 500 条即归档，
    高频项目的 live 窗口不到一天，全窗口口径的统计必须连归档一起读。"""
    events = list(load_history(regress_dir))
    archive = os.path.join(regress_dir, "history-archive.jsonl")
    try:
        with open(archive, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except (OSError, ValueError):
        pass
    return events


def stamp_rate(regress_dir):
    """门禁盖章率（批231，评审 P0-5）：让自称 done 一眼可见。只聚合不判断。

    标本：真实项目 T 的工作区根 done 697 份仅 7 份门禁盖章；放行 594 次
    runner 全为 none。两个口径各答一个问题：
    - 清单面（manifest_rate）：done 清单里，多少是门禁跑过测试后盖的章
      （test_verified_by: hook）？其余按自称来源分桶（worker / manual / 无戳）。
    - 事件面（event_rate）：放行事件里，多少真跑过测试（runner 非 none）？
      未跑的按 note 分桶（no_active_manifest / foreign_active_manifest_untouched /
      quick_no_runner_exempt …）。
    分母为空时比率记 None——不把「没有样本」伪造成 0% 或 100%。
    """
    from collections import Counter
    try:
        import glob
        from manifest_fields import frontmatter, field, STATUS_RE
    except ImportError:
        return None
    done = hook = 0
    self_by = Counter()
    for p in sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md"))):
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                fm = frontmatter(f.read())
        except OSError:
            continue
        if fm is None:
            continue
        sm = STATUS_RE.search(fm)
        if not sm or sm.group(1) not in ("done", "completed"):
            continue
        done += 1
        v = field(fm, "test_verified_by")
        if v == "hook":
            hook += 1
        else:
            # 自称来源归桶。该字段对 AI 是自由文本（早期清单写整段实测记录，
            # 逐条成桶=不可读）：按前缀归成 manual / worker / 其他自述 / 无戳。
            vl = v.strip().lower()
            if not vl:
                bucket = "无戳"
            elif vl.startswith("manual"):
                bucket = "manual"
            elif vl.startswith("worker"):
                bucket = "worker"
            else:
                bucket = "其他自述"
            self_by[bucket] += 1
    passed = ran = 0
    unverified_by = Counter()
    for e in _load_history_with_archive(regress_dir):
        if e.get("event") != "commit_passed":
            continue
        passed += 1
        if str(e.get("runner") or "none") in ("", "none"):
            unverified_by[str(e.get("note") or "未注明")] += 1
        else:
            ran += 1
    self_n = sum(self_by.values())
    return {
        "done": done, "hook": hook, "self": self_n,
        "self_by": dict(self_by),
        "manifest_rate": round(hook / done, 2) if done else None,
        "passed": passed, "passed_ran": ran,
        "passed_unverified": sum(unverified_by.values()),
        "unverified_by": dict(unverified_by),
        "event_rate": round(ran / passed, 2) if passed else None,
    }


def _parse_ts(value):
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def bypass_windows(regress_dir, now=None, recent=5):
    """bypass 窗口台账（批236，评审 P1-4）——history 重放（live+归档），不另存状态。

    窗口由 bypass.py open 落的 bypass_opened 定义；门禁在窗口内的每次放行落
    bypass_used（带窗口号）。状态读时推导：
      open    未到期
      unused  到期，窗口内一次都没用
      unpaid  用过、到期，其后没有过门禁的提交，也没人显式确认
      repaid  其后同会话有过一次门禁放行（via=gate——代理指标：那次放行的
              测试跑在含这些改动的树上，不等于改动被验证过），或 bypass.py
              repay 显式确认（via=manual）
    开窗时会话号未知的窗口，还账退回项目级推导（本项目其后任何会话的放行）
    并标 attribution=project。手改 config 开的窗没有 bypass_opened——其
    bypass_used 没有窗口号，单列为 legacy_used，不进台账。

    recent：返回的 recent 列表保留最近几个窗口（None=全部，repay 校验用）。"""
    now = now or datetime.now()
    windows, order, legacy_used = {}, [], 0
    manual = {}   # 显式确认：窗口号 → (最早一条的时间, via)；第二遍套用，不依赖事件先后

    def _mark_repaid(wid, via, at, attribution):
        w = windows.get(wid)
        if w and (not w["repaid_via"] or str(at) < str(w["repaid_at"])):
            w["repaid_via"], w["repaid_at"], w["attribution"] = via, at, attribution

    events = sorted(_load_history_with_archive(regress_dir),
                    key=lambda e: str(e.get("timestamp") or ""))
    for e in events:
        ev = e.get("event")
        ts = str(e.get("timestamp") or "")
        if ev == "bypass_opened":
            wid = str(e.get("window") or "")
            if not wid or wid in windows:
                continue
            windows[wid] = {
                "window": wid, "opened_at": e.get("timestamp"),
                "until": e.get("until"), "minutes": e.get("minutes"),
                "reason": str(e.get("reason") or ""),
                "session": str(e.get("session_id") or ""),
                "manifest_id": str(e.get("manifest_id") or ""),
                "prior_blocks_30m": e.get("prior_blocks_30m"),
                "uses": 0, "last_used": "", "repaid_via": "", "repaid_at": "",
                "attribution": "session" if e.get("session_id") else "project",
            }
            order.append(wid)
        elif ev == "bypass_used":
            wid = str(e.get("window") or "")
            if wid in windows:
                windows[wid]["uses"] += 1
                if ts > windows[wid]["last_used"]:
                    windows[wid]["last_used"] = ts
            else:
                legacy_used += 1
        elif ev == "bypass_closed":
            # 提前关窗：有效截止提前到关窗时刻（仅当早于原定到期）
            w = windows.get(str(e.get("window") or ""))
            if w and ts and ts < str(w["until"] or ""):
                w["until"] = e.get("timestamp")
        elif ev == "bypass_repaid":
            wid = str(e.get("window") or "")
            if not manual.get(wid) or ts < manual[wid][0]:
                manual[wid] = (ts, str(e.get("via") or "manual"))
        elif ev == "commit_passed":
            for wid in order:
                w = windows[wid]
                if w["repaid_via"] or not w["uses"]:
                    continue
                if w["attribution"] == "project" or e.get("session_id") == w["session"]:
                    _mark_repaid(wid, "gate", ts, w["attribution"])

    # 第二遍：显式确认不依赖它与开窗事件的先后（时钟回拨 / 补记时它可能更早）
    for wid, (ts, via) in manual.items():
        _mark_repaid(wid, via, ts, "manual")

    counts = {"open": 0, "unused": 0, "unpaid": 0, "repaid": 0}
    repaid_by = {"gate": 0, "manual": 0}
    unpaid, rows = [], []
    for wid in order:
        w = windows[wid]
        until = _parse_ts(w["until"])
        if w["repaid_via"]:
            w["state"] = "repaid"
            repaid_by[w["repaid_via"]] += 1
        elif until and now < until:
            w["state"] = "open"
        elif not w["uses"]:
            w["state"] = "unused"
        else:
            w["state"] = "unpaid"
            unpaid.append(wid)
        counts[w["state"]] += 1
        rows.append(w)
    known_cold = [w for w in rows if w["prior_blocks_30m"] is not None]
    return {
        "windows": len(order),
        **counts,
        "repaid_by": repaid_by,
        "unpaid": unpaid,
        "legacy_used": legacy_used,
        "cold_open_rate": (round(sum(1 for w in known_cold if w["prior_blocks_30m"] == 0)
                                 / len(known_cold), 2) if known_cold else None),
        "reason_rate": (round(sum(1 for w in rows if w["reason"]) / len(rows), 2)
                        if rows else None),
        "recent": rows[-recent:] if recent else rows,
    }


def format_bypass_summary(s):
    """bypass_windows 的汇总 → 人读的几行（history CLI 与 bypass.py status 共用）。"""
    if not s["windows"]:
        line = "bypass 窗口：0 个"
        if s["legacy_used"]:
            line += (f"｜另有 {s['legacy_used']} 次 bypass 提交没有窗口记录"
                     f"（手改 config 开的窗——走 /regress-bypass 脚本开窗才有记录）")
        else:
            line += "｜bypass 提交 0 次"
        return line
    cold = (f"{s['cold_open_rate']:.0%}" if s["cold_open_rate"] is not None
            else "缺（无记录）")
    why = (f"{s['reason_rate']:.0%}" if s["reason_rate"] is not None
           else "缺（无记录）")
    lines = [f"bypass 窗口：{s['windows']} 个（生效 {s['open']}｜开了没用 "
             f"{s['unused']}｜已到期未还账 {len(s['unpaid'])}｜已还账 {s['repaid']}"
             f"［门禁代理 {s['repaid_by']['gate']} / 显式确认 "
             f"{s['repaid_by']['manual']}］）｜冷开 {cold}｜写了原因 {why}"]
    if s["legacy_used"]:
        lines.append(f"  另有 {s['legacy_used']} 次 bypass 提交没有窗口记录"
                     f"（手改 config 开的窗）")
    for w in s["recent"]:
        mark = {"unpaid": "⚠️ ", "open": "🔓 ", "unused": "· ", "repaid": "✅ "}[w["state"]]
        via = f"（{w['repaid_via']}）" if w["repaid_via"] else ""
        lines.append(f"  {mark}{w['window']} {str(w['opened_at'])[:16]} "
                     f"{w['minutes']} 分钟｜用 {w['uses']} 次{via}｜"
                     f"原因：{w['reason'][:40] or '（未填）'}")
    return "\n".join(lines)


def outofband_summary(regress_dir):
    """批145：带外提交 vs 门禁提交聚合（材料包 B 可见性）。

    批147 修正：commit_observed 由 post-commit observer 对**所有来源**提交
    记录，须按 source 分桶——git-hook 或缺 source（老钩子）=带外（IDE/终端
    直提）；zcode-gated=门禁在场的过门禁提交（防双计，不进任何口径）；
    zcode-bypass=bypass 逃生（钩子侧溯源，带 subject）。bypass_used=门禁自己
    记的 bypass 审计（无钩子项目的权威计数）。同一笔 bypass 提交两个来源都
    会记——取 max 去重。escaped=带外+bypass（一切逃过评审的提交）。只聚合
    不判断。
    """
    out_of_band, bypass_trace = [], []
    passed = blocked = bypass_events = 0
    for e in load_history(regress_dir):
        ev = e.get("event")
        if ev == "commit_observed":
            src = str(e.get("source") or "")
            if src == "zcode-gated":
                continue
            if src == "zcode-bypass":
                bypass_trace.append(e)
            else:
                out_of_band.append(e)
        elif ev == "commit_passed":
            passed += 1
        elif ev == "commit_blocked":
            blocked += 1
        elif ev == "bypass_used":
            bypass_events += 1
    recent = [f"{str(e.get('timestamp', ''))[:16]} {str(e.get('subject', ''))[:60]}"
              for e in out_of_band[-5:]]
    recent_bypass = [f"{str(e.get('timestamp', ''))[:16]} {str(e.get('subject', ''))[:60]}"
                     for e in bypass_trace[-5:]]
    n_ob = len(out_of_band)
    n_by = max(bypass_events, len(bypass_trace))
    gated = passed + blocked
    total = n_ob + gated + n_by
    escaped = n_ob + n_by
    return {"outofband": n_ob, "passed": passed, "blocked": blocked,
            "bypass": n_by, "gated": gated, "escaped": escaped,
            "total_commits": total,
            "rate": (n_ob / total) if total else 0.0,
            "escape_rate": (escaped / total) if total else 0.0,
            "recent": recent, "recent_bypass": recent_bypass}


def slo_summary(regress_dir):
    """批149：SLO 记分牌（L9 骨架·步一）——五指标一屏。

    评测驱动运维的在线监控轨：逃逸率（outofband 同源）/误报率+裁决积压
    （pending.stats——机器级全项目混合）/拦截复发间隔（同 reason 相邻事件
    中位天数，间隔拉长=规则生效代理）/规则召回（recall_effectiveness 聚合）。
    都是代理非金标准；缺数据显示 None 不炸。
    """
    out = {}
    try:
        ob = outofband_summary(regress_dir)
        out["escape"] = ({"rate": ob["escape_rate"], "escaped": ob["escaped"],
                          "total": ob["total_commits"]}
                         if ob["total_commits"] else None)
    except Exception:
        out["escape"] = None
    try:
        from pending import stats as _pstats
        ps = _pstats()
        out["pending"] = ps if (ps.get("total") or 0) > 0 else None
    except Exception:
        out["pending"] = None
    from collections import defaultdict
    by_reason = defaultdict(list)
    for e in load_history(regress_dir):
        if e.get("event") == "commit_blocked":
            r, t = e.get("reason"), str(e.get("timestamp") or "")
            if r and len(t) >= 19:
                by_reason[r].append(t[:19])
    rec = {}
    for r, lst in by_reason.items():
        lst.sort()
        if len(lst) < 2:
            continue
        gaps = []
        for a, b in zip(lst, lst[1:]):
            try:
                d = (datetime.fromisoformat(b) -
                     datetime.fromisoformat(a)).total_seconds() / 86400.0
                gaps.append(d)
            except ValueError:
                continue
        if gaps:
            gaps.sort()
            n = len(gaps)
            med = (gaps[n // 2] if n % 2
                   else (gaps[n // 2 - 1] + gaps[n // 2]) / 2.0)
            rec[r] = {"blocks": len(lst), "median_gap_days": round(med, 1),
                      "last": lst[-1]}
    out["recurrence"] = rec or None
    try:
        rows = recall_effectiveness(regress_dir)
        if rows:
            c = {}
            for row in rows:
                c[row["outcome"]] = c.get(row["outcome"], 0) + 1
            c["rows"] = len(rows)
            out["recall"] = c
        else:
            out["recall"] = None
    except Exception:
        out["recall"] = None
    return out


# ─── v2.8.46（批249）AI 续作友好度·实测 ───────────────────────────────
# 静态清单测的是「有没有」（AGENTS.md 在不在、CI 配没配），摩擦来自「怎么长」：
# 中央注册表人人加行、序号手工让号、刻录只增不减。标本（2026-11-30 只读取证）
# ——真仓 T 入口文档三层、活范本、守卫测试、CI 俱全，行业清单逐项过关，5 天
# 仍开 37 个 bypass 窗，理由约六成是共享产物上的并行协调；归档期 464 次拦截
# 实质类为 0，头号是 no_test_runner 156 次（验证回路首月开路）。这些全是门禁
# 已经记下的事，只是没人归类。只聚合不判断：不出总分、不拦任何东西。
BYPASS_BUCKETS = (
    ("让号", ("让号", "被占", "占用", "撞号")),
    # 批251：两类生命周期摩擦此前被关键词埋进「共享冲突」（「残留清单…账本…收口遗漏」），
    # 排在前面才捞得出来——真仓 T 逐条重分后生命周期类约 17/44，桶只报了 11。
    ("残留清单", ("残留清单", "收口遗漏")),
    ("done 后返修", ("done 后", "已 done", "翻回")),
    ("共享冲突", ("共享", "注册表", "同文件", "他会话", "并行会话", "同时声明",
               "声明重叠", "加行", "账本", "冲突")),
    # 「并入」移出：它是合并态的常用词（「并入取并集」是协调不是收口），曾把协调窗分进来
    ("收口后", ("收口", "残留", "自清", "作业树", "已合并", "留档", "留证", "留存", "迁存")),
    ("人类临时令", ("人类令", "人类会话", "人类批准", "人类授权", "领航")),
    ("取证", ("取证", "走查", "探针", "调研", "截图", "证据")),
)
# 边界守卫入地层的拦截类别（boundary_guard.py 各拦截分支的 cls 值；对账用例钉两边一致）
BLOCK_CLASSES = ("forbidden", "cross_session", "task_blocked", "planning",
                 "out_of_boundary", "no_manifest", "fail_closed")
BLOCK_CLASS_LABELS = {"forbidden": "禁改区", "cross_session": "跨会话",
                      "task_blocked": "受阻清单", "planning": "待批准",
                      "out_of_boundary": "越界", "no_manifest": "无单",
                      "fail_closed": "守卫故障"}
HOT_FILE_MIN = 3            # 窗口内被这么多张清单声明的文件算协调热点（只标注）
CONTROL_MIN_EVALS = 20      # 末次开火之后门禁至少评估这么多次，才敢说「静默」
CONTROL_MIN_DAYS = 3        # 且末次开火至少隔了这么多天——高频项目半天就能攒满评估数
THIN_EVALS = 10             # 窗口内门禁评估不足这么多次：样本不足，不下结论
BIG_FILE_LINES = 1000       # 可读预算阈值（行）
BIG_LEDGER_BYTES = 200_000  # 决策账本超过这个体量：失忆读者读不完
BIG_AGENTS_BYTES = 30_000   # 入口文件超过这个体量：每轮注入的都是税
# 可读预算只看手写源码：二进制与生成物（.wasm、锁文件、打包产物）不是读给 agent 改的
SRC_EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte",
            ".java", ".kt", ".go", ".rs", ".rb", ".php", ".cs", ".c", ".h", ".cc",
            ".cpp", ".hpp", ".swift", ".sh", ".sql", ".css", ".scss", ".less",
            ".html", ".htm"}
# 路径里带这些目录的是搬进来的第三方代码，不是读给 agent 改的
VENDOR_DIRS = {"vendor", "vendors", "third_party", "third-party", "external", "node_modules"}
_SKIP_DIRS = {"node_modules", ".git", ".local", ".regress", "dist", ".next",
              "output", "work", "__pycache__", ".venv"}
AIFRIENDLY_UNMEASURED = ("未测量 ≠ 良好：测试回路耗时、入口文档内容质量、代码健康、"
                        "跨项目可比性——本读数都不测")


def _bypass_bucket(reason):
    """bypass 窗口理由 → 桶名。关键词启发式，按表序首个命中；对不上记「其他」。"""
    for name, keys in BYPASS_BUCKETS:
        if any(k in reason for k in keys):
            return name
    return "其他"


def _journal_kinds(regress_dir, kinds, cutoff):
    """地层里窗口内的指定种类事件（ts 不早于 cutoff）；坏行跳过，没有地层返回空。"""
    out = []
    try:
        with open(os.path.join(regress_dir, "journal", "events.jsonl"),
                  encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(e, dict) and e.get("kind") in kinds
                        and str(e.get("ts") or "") >= cutoff):
                    out.append(e)
    except OSError:
        return []
    return out


def _boundary_trace(regress_dir, cutoff):
    """批251：边界守卫的拦截与豁免。v2.8.48 起才入地层——之前的拦截只打印，没有行。"""
    from collections import Counter
    blocks = _journal_kinds(regress_dir, {"boundary_blocked"}, cutoff)
    exempts = _journal_kinds(regress_dir, {"boundary_exempt"}, cutoff)
    top = Counter(str(e.get("target") or "") for e in blocks if e.get("target"))
    return {
        "n": len(blocks), "n_exempt": len(exempts),
        "by_cls": dict(Counter(str(e.get("cls") or "?") for e in blocks)),
        "by_kind": dict(Counter(str(e.get("tkind") or "?") for e in blocks)),
        "exempts": dict(Counter(str(e.get("rule") or "?") for e in exempts)),
        "top": top.most_common(3),
    }


def _count_lines(path):
    try:
        if os.path.getsize(path) > 5_000_000:
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except OSError:
        return None


def _readme_version(path):
    """模板机器生成行里的版本号；读不到或已被人工定制（删了生成行）返回 None。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            m = re.search(r"generated-by:\s*regress-guard\s+(v[\d.]+)", f.read())
    except OSError:
        return None
    return m.group(1) if m else None


def _dangling_pointers(regress_dir, root):
    """.regress/README.md 里用反引号点到、却不存在的文件（先按相对 .regress/ 找，
    再按相对项目根找）。标本：真仓 T 的入口文档写着「先读 product-context.md」，
    该文件从没建过。"""
    try:
        with open(os.path.join(regress_dir, "README.md"), encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for name in re.findall(r"`([^`\s]+\.md)`", text):
        if name in out or os.path.exists(os.path.join(regress_dir, name)) \
                or os.path.exists(os.path.join(root, name)):
            continue
        out.append(name)
    return out


def _agents_sizes(root, limit=400):
    """项目里各层 AGENTS.md 的体量（相对路径, 字节），大的在前。有界遍历：
    跳过依赖与产物目录，最多看 limit 个目录。"""
    out, seen = [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        seen += 1
        if seen > limit:
            dirnames[:] = []
        if "AGENTS.md" not in filenames:
            continue
        full = os.path.join(dirpath, "AGENTS.md")
        try:
            out.append((os.path.relpath(full, root), os.path.getsize(full)))
        except OSError:
            continue
    return sorted(out, key=lambda kv: -kv[1])


def _declared_files(data):
    """清单 planned_changes 里的文件路径（列表项是映射或裸字符串都认）。"""
    items = data.get("planned_changes") or []
    if isinstance(items, dict):
        items = list(items.values())
    out = []
    for item in items:
        rel = item.get("file") if isinstance(item, dict) else item
        rel = str(rel or "").strip().strip("\"'")
        if rel.startswith("./"):      # 只去这一对——.regress/… 的前导点要留着
            rel = rel[2:]
        if rel:
            out.append(rel)
    return out


def _locate(root, repo, rel):
    """清单里的路径按两种惯例解析：相对项目根，或相对 frontmatter 的 repo 子仓。"""
    rel = rel.replace("\\", "/")
    for cand in (os.path.join(root, rel), os.path.join(root, repo, rel) if repo else None):
        if cand and os.path.isfile(cand):
            return cand
    return None


def _merge_key(rel, located, root):
    """清单里相对子仓写的路径在项目根下找不到时，按路径后缀并到已解析的同名文件上。
    只有一个候选才并——两个包里的同名文件不替人猜。标本：自仓新版清单写
    .zcode-plugin/plugin.json、老清单带 regress-guard/ 前缀，同一文件数成了两个。"""
    rel = rel.replace("\\", "/")
    hits = [real for real in located if real.replace(os.sep, "/").endswith("/" + rel)]
    return os.path.relpath(hits[0], root) if len(hits) == 1 else rel


def _is_source(real):
    """手写源码才算可读预算：扩展名在表内，不在第三方目录里，不是压缩或生成物。"""
    parts = real.replace("\\", "/").split("/")
    name = parts[-1].lower()
    return (bool(parts) and not any(p in VENDOR_DIRS for p in parts[:-1])
            and os.path.splitext(name)[1] in SRC_EXTS
            and ".min." not in name and not name.endswith(".d.ts"))


def aifriendly(regress_dir, days=30, now=None):
    """AI 续作友好度·实测（批249）——五类读数，全部由门禁与地层已经记下的事派生。

    只把门禁已经记下的摩擦归类，不新增采集、不出总分、不拦任何东西：
      S1 验证回路   no_test_runner 的开火与静默、走窗提交占比、实质类拦截占比
      S2 协调热点   窗口内被多张清单声明的文件、跨会话冲突次数
      S3 治理错配   bypass 窗口理由按关键词分桶（同文去重）、compound_stage_commit 复发
      S4 知识层预算 decisions.md / AGENTS.md / 清单的体量，.regress/README 的模板版本差
      S5 可读预算   窗口内被声明的文件里最大的几个（行数）
      control       阳性对照——静默的拦截原因及其后的门禁评估次数
    分母为空时比率记 None——不把「没有样本」伪造成 0%。bypass 理由分桶是关键词
    启发式（oracle 类脆弱点）：只排序，不下结论。
    """
    from collections import Counter
    from datetime import timedelta
    import glob
    now = now or datetime.now()
    cutoff = (now - timedelta(days=days)).isoformat()
    events = _sorted_events(regress_dir)
    win = [e for e in events if str(e.get("timestamp") or "") >= cutoff]
    root = os.path.dirname(os.path.abspath(regress_dir.rstrip("/\\")))
    gate_all = [e for e in events if e.get("event") in _GATE_EVENTS]
    gate_win = [e for e in win if e.get("event") in _GATE_EVENTS]
    blocked = [e for e in gate_win if e.get("event") == "commit_blocked"]
    reasons = Counter(str(e.get("reason") or "") for e in blocked if e.get("reason"))

    # 阳性对照：每种拦截原因最后一次开火之后，门禁又评估了多少次、隔了多少天。
    # 只看末次开火之后——修复就发生在窗口内时（真仓 T 的 no_test_runner：
    # 10-23 至 11-23 开火 156 次，其后 311 次评估零开火），窗口口径会把它
    # 误报成「仍在开火」。
    control = []
    all_fires = Counter(str(e.get("reason") or "") for e in gate_all
                        if e.get("event") == "commit_blocked" and e.get("reason"))
    for reason, n in all_fires.items():
        stamps = [str(e.get("timestamp") or "") for e in gate_all
                  if e.get("event") == "commit_blocked" and e.get("reason") == reason]
        since = sum(1 for e in gate_all if str(e.get("timestamp") or "") > stamps[-1])
        last = _parse_ts(stamps[-1])
        idle_days = (now - last).total_seconds() / 86400 if last else 0.0
        control.append({"reason": reason, "fires": n, "first": stamps[0][:10],
                        "last": stamps[-1][:16], "since": since,
                        "in_window": reasons.get(reason, 0),
                        "silent": since >= CONTROL_MIN_EVALS and idle_days >= CONTROL_MIN_DAYS})
    control.sort(key=lambda r: -r["fires"])

    # S1：走窗提交占比优先用提交观测（含带外），没有观测钩子时退回门禁自己的账
    observed = [e for e in win if e.get("event") == "commit_observed"]
    via_bypass = sum(1 for e in observed if e.get("source") == "zcode-bypass")
    used = sum(1 for e in win if e.get("event") == "bypass_used")
    passed = len(gate_win) - len(blocked)
    if observed:
        bypass = (via_bypass, len(observed))
    elif used or passed:
        bypass = (used, passed + used)
    else:
        bypass = None
    substance = reasons.get("test_failed", 0) + reasons.get("fragile_verify_failed", 0)

    # S2 / S5：窗口内动过的清单声明的文件
    try:
        from manifest_parser import parse_frontmatter
    except ImportError:
        parse_frontmatter = None
    manifests = sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md")))
    m_cutoff = (now - timedelta(days=days)).timestamp()
    entries = []
    for path in manifests:
        if parse_frontmatter is None or os.path.getmtime(path) < m_cutoff:
            continue
        try:
            data = parse_frontmatter(path) or {}
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        repo = str(data.get("repo") or "")
        for rel in _declared_files(data):
            entries.append((rel, _locate(root, repo, rel)))
    located = {real for _rel, real in entries if real}
    hot = Counter()
    for rel, real in entries:
        hot[os.path.relpath(real, root) if real else _merge_key(rel, located, root)] += 1
    sizes = []
    for real in sorted(located):
        if not _is_source(real):
            continue
        n = _count_lines(real)
        if n is not None and n >= BIG_FILE_LINES:
            sizes.append((os.path.relpath(real, root), n))
    sizes.sort(key=lambda kv: -kv[1])
    # 榜单为了可读只留前八个；完整的热点集合另给一份——判「相关」时要看全集
    hot_rows = [(f, n) for f, n in hot.most_common() if n >= HOT_FILE_MIN]

    # S3：bypass 窗口理由分桶；同文理由只算一条（重复文本多半是同一件事的例行开窗）
    windows = [w for w in bypass_windows(regress_dir, now=now, recent=None)["recent"]
               if str(w.get("opened_at") or "") >= cutoff]
    seen, buckets, dup, blank = set(), Counter(), 0, 0
    for w in windows:
        text = str(w.get("reason") or "").strip()
        if not text:
            blank += 1
        elif text in seen:
            dup += 1
        else:
            seen.add(text)
            buckets[_bypass_bucket(text)] += 1

    # S4：知识层体量
    decisions = os.path.join(regress_dir, "decisions.md")
    dec_bytes = os.path.getsize(decisions) if os.path.isfile(decisions) else None
    dec_entries = (_count_heading2(decisions) if dec_bytes is not None else 0)
    here = os.path.dirname(os.path.abspath(__file__))
    template = None
    for cand in (os.path.join(here, "..", "..", "..", "templates", "regress-dir-readme.md"),
                 os.path.join(here, "..", "templates", "regress-dir-readme.md")):
        template = _readme_version(os.path.normpath(cand))
        if template:
            break
    readme_path = os.path.join(regress_dir, "README.md")
    readme = _readme_version(readme_path)
    knowledge = {
        "decisions_bytes": dec_bytes, "decisions_entries": dec_entries,
        "agents": _agents_sizes(root)[:4], "manifests": len(manifests),
        "readme": readme, "template": template,
        "readme_exists": os.path.isfile(readme_path),
        "dangling": _dangling_pointers(regress_dir, root),
        "cards": (os.path.isfile(os.path.join(regress_dir, "product-arch.md")),
                  os.path.isfile(os.path.join(regress_dir, "product-context.md"))),
    }
    return {
        "window_days": days, "evaluations": len(gate_win),
        "s1": {"loop": loop_health(regress_dir)["state"], "bypass": bypass,
               "substance": (substance, len(blocked)),
               "no_test_runner": next((r for r in control
                                       if r["reason"] == "no_test_runner"), None)},
        "s2": {"clash": reasons.get("cross_session_clash", 0),
               "hot": hot_rows[:8], "hot_all": hot_rows,
               "coord": buckets["让号"] + buckets["共享冲突"]},
        "s3": {"windows": len(windows), "dup": dup, "blank": blank,
               "buckets": dict(buckets), "compound": reasons.get("compound_stage_commit", 0),
               "trace": _boundary_trace(regress_dir, cutoff)},
        "s4": knowledge,
        "s5": sizes[:10],
        "control": control,
        "unmeasured": AIFRIENDLY_UNMEASURED,
    }


def _count_heading2(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if line.startswith("## "))
    except OSError:
        return 0


def _kb(n):
    return f"{n / 1024:.0f}KB" if n is not None else "缺"


def format_aifriendly(data):
    """aifriendly 的读数 → 人读的几行。每类一行读数、一行路由；末行恒印未测项。"""
    s1, s2, s3, s4 = data["s1"], data["s2"], data["s3"], data["s4"]
    thin = data["evaluations"] < THIN_EVALS
    lines = [f"AI 续作友好度·实测（近 {data['window_days']} 天）：门禁评估 {data['evaluations']} 次"]
    if thin:
        lines.append(f"  S1 验证回路：样本不足（{data['evaluations']} 次评估），不下结论——不等于良好")
    else:
        head = "  S1 验证回路：回路" + {"closed": "闭合", "partial": "部分开路",
                                      "open": "⚠️ 开路"}.get(s1["loop"], "样本不足")
        ntr = s1["no_test_runner"]
        if ntr:
            if ntr["silent"]:
                mark = "✅ 已静默"
            elif ntr["since"] < CONTROL_MIN_EVALS:
                mark = f"⚠️ 末次开火后只隔了 {ntr['since']} 次评估（不足 {CONTROL_MIN_EVALS}）"
            else:
                mark = f"⏳ 末次开火距今不足 {CONTROL_MIN_DAYS} 天，观察中"
            head += (f"｜no_test_runner 累计 {ntr['fires']} 次（{ntr['first']} 至 {ntr['last']}，"
                     f"其后 {ntr['since']} 次评估）{mark}")
        if s1["bypass"]:
            a, b = s1["bypass"]
            head += f"｜走窗提交 {a}/{b}（{a / b:.0%}）"
        sub, blk = s1["substance"]
        head += f"｜实质类拦截 {sub}/{blk}"
        lines.append(head)
        lines.append("     ↳ 路由：开路 → test_runner.cmd 与 /regress-init 第 6 步标定；"
                     "实质类为零而走窗高 → 回路没在咬人")
    head = f"  S2 协调热点：跨会话冲突 {s2['clash']} 次"
    if s2["hot"]:
        head += f"｜窗口内 ≥{HOT_FILE_MIN} 张清单声明的文件 {len(s2['hot'])} 个"
    lines.append(head)
    for rel, n in s2["hot"][:6]:
        lines.append(f"     · {n} 张清单 {rel}")
    lines.append("     ↳ 路由：热点文件进 /regress-plan 4.6 跨层之问；"
                 "中央注册表 → 分区式登记（每特性一文件）")
    parts = "、".join(f"{k} {v}" for k, v in s3["buckets"].items()) or "无"
    lines.append(f"  S3 治理错配：bypass 窗口 {s3['windows']} 个（同文重复 {s3['dup']} 条已合并，"
                 f"未填原因 {s3['blank']} 个）—— {parts}"
                 f"｜compound_stage_commit {s3['compound']} 次")
    # 批251：边界守卫的拦截与豁免——走窗是结果，拦截才是原因；此前传感器对守卫是盲的
    trace = s3["trace"]
    if trace["n"] or trace["n_exempt"]:
        cls_part = "／".join(
            f"{BLOCK_CLASS_LABELS.get(k, k)} {v}"
            for k, v in sorted(trace["by_cls"].items(), key=lambda kv: -kv[1]))
        line = f"     边界拦截 {trace['n']} 次（{cls_part or '无'}）"
        if trace["exempts"]:
            line += f"｜豁免放行 {trace['n_exempt']} 次（被忽略 {sum(trace['exempts'].values())}）"
        lines.append(line)
        for target, n in trace["top"]:
            lines.append(f"       · 被拦 {n} 次 {target}")
    else:
        lines.append("     边界拦截：窗口内无记录（v2.8.48 起拦截才入地层，此前只打印）")
    lines.append("     ↳ 路由：形式类占比高 → 前馈（机器补写）；无单被拦多 → 立单或 --reopen；"
                 "收口后被拦、临时令无单 → 清单 cleanup 段 / 事后立单")
    head = f"  S4 知识层预算：decisions.md {_kb(s4['decisions_bytes'])}/{s4['decisions_entries']} 条"
    if s4["decisions_bytes"] and s4["decisions_bytes"] > BIG_LEDGER_BYTES:
        head += " ⚠️ 读不完"
    if s4["agents"]:
        rel, n = s4["agents"][0]
        head += f"｜AGENTS.md 最大 {_kb(n)}（{rel}）" + (" ⚠️" if n > BIG_AGENTS_BYTES else "")
    head += f"｜清单 {s4['manifests']} 张"
    if s4["readme"] and s4["template"]:
        gap = f"（插件模板 {s4['template']}）" if s4["readme"] != s4["template"] else ""
        head += f"｜.regress/README 模板 {s4['readme']}{gap}"
    elif s4["readme_exists"]:
        head += "｜.regress/README 已定制"
    if s4["dangling"]:
        head += "｜⚠️ 入口文档指向不存在的文件：" + "、".join(s4["dangling"][:4])
    head += "｜模块卡" + ("有" if s4["cards"][0] else "缺") + "·上下文卡" + ("有" if s4["cards"][1] else "缺")
    lines.append(head)
    lines.append("     ↳ 路由：读不完的刻录 → 派生索引（/regress-learn 规律块、模块卡）；"
                 "入口文档的悬空指针 → 补文件或改指路")
    big = data["s5"]
    if big:
        lines.append(f"  S5 可读预算：窗口内被声明的文件里 ≥{BIG_FILE_LINES} 行的 {len(big)} 个，"
                     f"最大 {big[0][1]} 行 {big[0][0]}")
    else:
        lines.append(f"  S5 可读预算：窗口内被声明的文件里没有 ≥{BIG_FILE_LINES} 行的")
    lines.append("     ↳ 路由：大文件 → 下一张计划卡的设计取舍里答拆不拆")
    # 阳性对照是这份读数的核心计分：静默的只列名字，仍复发的逐个给末次时间
    # 与其后的评估数——那是要路由去物化的
    silent = [r for r in data["control"] if r["silent"]]
    firing = [r for r in data["control"] if not r["silent"]]
    if not data["control"]:
        lines.append("  阳性对照：无拦截记录")
    else:
        names = "、".join(r["reason"] for r in silent[:8]) + ("…" if len(silent) > 8 else "")
        lines.append(f"  阳性对照：已静默 {len(silent)} 种（{names or '无'}）"
                     f"｜仍复发 {len(firing)} 种")
        for r in firing[:6]:
            lines.append(f"     · {r['reason']} 累计 {r['fires']} 次，末次 {r['last']}，"
                         f"其后 {r['since']} 次评估")
    lines.append("  " + data["unmeasured"])
    return "\n".join(lines)


# ─── v2.8.47（批250）设计时前馈与物化阶梯 ─────────────────────────────
# 批249 只让摩擦可见；这里把读数送回两个时刻——agent 做设计的那一刻（按清单前馈）
# 与沉淀的那一刻（升格候选）。全是「读数→建议」：不写项目代码、不加门禁、不加
# 每轮注入文案。标本（2026-11-30 只读取证）：真仓 T 的 migrate.test.mjs 被 102 张
# 清单声明、迁移手工编号反复让号；27 条假设失效只埋不挖（消费方只有 resume 看最近
# 5 条）；compound_stage_commit 开火 95 次仍复发。
FEED_MIN_FIRES = 3            # 「仍复发」里累计满这么多次才进设计前馈
FEED_MIN_BUCKET = 3           # bypass 理由桶满这么多次才进前馈与升格候选
FEED_ASSUMPTIONS = 20         # 前馈只看地层里最近这么多条假设失效
ESCALATE_MIN_FIRES = 5        # 升格候选：仍复发且累计满这么多次的拦截原因
ESCALATE_LOW_FIRES = {"cross_session_clash": 3}   # 并发类开火三次就值得改形
ESCALATE_HOT_MANIFESTS = 10   # 升格候选：被这么多张清单声明的协调热点
DESIGN_FEED_UNMEASURED = "候选不是判决——采纳前对照本次现场"
# 升格候选的路由表：写得成机器的写机器（前馈、lint、守卫测试），写不成的改形；
# 两样都给不出的归人看。
ROUTES = (
    (("compound_stage_commit",), "前馈：提交三步由机器拼现成命令，信息单段多行"),
    (("message_no_manifest_ref", "message_no_count_claim", "message_count_mismatch",
      "message_angle_bracket"), "前馈：提交信息由 commitmsg 机器拼"),
    (("finish_missing", "acceptance_missing", "acceptance_open", "scan_missing",
      "deepcheck_missing"), "前馈：清单落盘时机器补骨架行"),
    (("cross_session_clash", "共享冲突"),
     "改形：中央注册表改分区式登记（每特性一文件，glob 发现）"),
    (("让号",), "改形：序号类产物用时间戳加随机命名，不用递增整数"),
    (("残留清单",), "收口：PR 并入即收口清单（流程位，项目方定）"),
    (("done 后返修",), "机器位：plan_approve --reopen（v2.8.48 起）"),
    (("收口后",), "改形：收口动作在 done 之前有单可依；留存取证写被忽略目录已不进边界"
     "（v2.8.48）"),
    (("人类临时令",), "被忽略的本地产物已不进边界（v2.8.48）；改已跟踪文件先立单"),
    (("no_manifest",), "立单：/regress-plan；上一单的返修用 --reopen"),
)
HOT_ROUTE = "设计取舍：加行式还是分区式"


def route_for(key):
    for keys, route in ROUTES:
        if key in keys:
            return route
    return "人看"


def escalations(regress_dir, days=30, now=None):
    """升格候选（批250，物化阶梯）——第三次复发的摩擦不写成第四段文字，写成机器或改形。

    候选三源，全部取自 aifriendly 的读数：仍复发且累计够多的拦截原因、够多次的
    bypass 理由桶、够热的协调热点。每条带一句建议路由（查不到的写「人看」）。
    只是候选：升格是改项目的机器，比写规律重，成骨要人批（PHILOSOPHY §14），
    本函数不写任何东西。"""
    data = aifriendly(regress_dir, days=days, now=now)
    rows = []
    for r in data["control"]:
        floor = ESCALATE_LOW_FIRES.get(r["reason"], ESCALATE_MIN_FIRES)
        if not r["silent"] and r["fires"] >= floor:
            rows.append({"kind": "拦截原因", "key": r["reason"], "n": r["fires"],
                         "last": r["last"], "route": route_for(r["reason"])})
    for bucket, n in sorted(data["s3"]["buckets"].items(), key=lambda kv: -kv[1]):
        if n >= FEED_MIN_BUCKET:
            rows.append({"kind": "bypass 理由", "key": bucket, "n": n,
                         "last": "", "route": route_for(bucket)})
    # 批251：边界守卫的拦截类别——同一类拦够三次，就是该给它机器位的信号
    for cls, n in sorted(data["s3"]["trace"]["by_cls"].items(), key=lambda kv: -kv[1]):
        if n >= FEED_MIN_BUCKET:
            rows.append({"kind": "边界拦截", "key": cls, "n": n, "last": "",
                         "route": route_for(cls)})
    for rel, n in data["s2"]["hot"]:
        if n >= ESCALATE_HOT_MANIFESTS:
            rows.append({"kind": "协调热点", "key": rel, "n": n, "last": "", "route": HOT_ROUTE})
    return {"window_days": days, "rows": rows, "thin": data["evaluations"] < THIN_EVALS}


def format_escalations(data):
    scope = f"近 {data['window_days']} 天"
    if not data["rows"]:
        return f"升格候选（{scope}）：无"
    lines = [f"升格候选（{scope}）：{len(data['rows'])} 条——第三次复发的摩擦不写成第四段文字，"
             "写成机器或改形；升格须人批，本读数不写项目代码"]
    if data["thin"]:
        lines.append(f"  （窗口内门禁评估不足 {THIN_EVALS} 次，拦截原因一侧样本不足，不下结论）")
    for r in data["rows"]:
        tail = f"，末次 {r['last']}" if r["last"] else ""
        lines.append(f"  · {r['kind']} {r['key']} ×{r['n']}{tail} → {r['route']}")
    return "\n".join(lines)


def _read_text(path, limit=2_000_000):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _assumption_fossils(regress_dir, limit):
    """地层里最近的假设失效化石（was→reality→evidence），新的在后。"""
    out = []
    try:
        with open(os.path.join(regress_dir, "journal", "events.jsonl"),
                  encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("kind") == "assumption_broken":
                    out.append(e)
    except OSError:
        return []
    return out[-limit:]


def _files_of_manifests(regress_dir, ids):
    """按清单 id 取清单声明的文件。只在 ids 非空时扫目录，且只解析命中的那几份。"""
    import glob
    if not ids:
        return {}
    try:
        from manifest_parser import parse_frontmatter
    except ImportError:
        return {}
    out = {}
    for path in sorted(glob.glob(os.path.join(regress_dir, "manifests", "*.md"))):
        m = re.search(r"^id:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", _read_text(path, 4000), flags=re.M)
        if not m or m.group(1).strip() not in ids:
            continue
        try:
            data = parse_frontmatter(path) or {}
        except Exception:
            continue
        if isinstance(data, dict):
            out[m.group(1).strip()] = set(_declared_files(data))
    return out


def _materialized(root, regress_dir, fossil, sinks=()):
    """这条失效的原文有没有进项目的知识沉井：拿 vid、topic 与 reality 的开头当针搜。
    沉井 = 各级 AGENTS.md、模块卡、ADR，外加调用方给的热点 .md（项目实际在用的账本
    ——真仓 T 的知识记在踩坑账本与驾驶舱里，不在 AGENTS.md）。凑不出一根够长的针返回
    None——不替它下结论。按原文搜，改写过的不算命中：关键词启发式，只排序。"""
    needles = [str(fossil.get(k) or "").strip() for k in ("vid", "topic")]
    needles.append(str(fossil.get("reality") or "").strip()[:16])
    needles = [n for n in needles if len(n) >= 6]
    if not needles:
        return None
    import glob
    paths = [os.path.join(root, rel) for rel, _n in _agents_sizes(root)]
    paths.append(os.path.join(regress_dir, "product-arch.md"))
    paths += sorted(glob.glob(os.path.join(regress_dir, "adr", "*.md"))) + list(sinks)
    return any(any(n in text for n in needles) for text in map(_read_text, paths))


def design_feed(regress_dir, manifest_path, days=30, now=None):
    """设计时前馈（批250）——把项目已知的摩擦按本单改动面筛一遍，给 /regress-plan 4.5 用。

    五段只列与本单相关的：改动面命中的协调热点与大文件、仍复发的拦截原因、相关的
    假设失效及原文有没有进知识沉井、bypass 理由桶。全部派生自 aifriendly 的读数与
    地层化石，不新增采集。「相关」三档，热点文件不参与（人人都碰的文件不携带相关性）：
    出自本单清单 > 文本点到本单的文件 > 出自声明过同一文件的清单。清单找不到返回 None。"""
    data = aifriendly(regress_dir, days=days, now=now)
    root = os.path.dirname(os.path.abspath(regress_dir.rstrip("/\\")))
    if not os.path.isfile(manifest_path):
        return None
    try:
        from manifest_parser import parse_frontmatter
        fm = parse_frontmatter(manifest_path) or {}
    except Exception:
        fm = {}
    if not isinstance(fm, dict):
        fm = {}
    files = _declared_files(fm)
    hot = dict(data["s2"]["hot_all"])
    big = dict(data["s5"])

    def _hit(rel, table):
        if rel in table:
            return rel
        hits = [k for k in table if k.endswith("/" + rel)]
        return hits[0] if len(hits) == 1 else None

    hot_hits = [(k, hot[k]) for k in (_hit(rel, hot) for rel in files) if k]
    big_hits = [(k, big[k]) for k in (_hit(rel, big) for rel in files) if k]
    # 热点文件人人都碰，不携带相关性：判「相关」只看本单的其余文件
    # （标本：首版按「同文件」判，每张清单都声明 plugin.json 与 README，两仓各报 11 条，多数不相关）
    specific = [rel for rel in files if _hit(rel, hot) is None]
    names = {os.path.basename(rel.replace("\\", "/")) for rel in specific}
    names = {n for n in names if len(n) >= 6}
    sinks = [os.path.join(root, k) for k, _n in data["s2"]["hot"] if k.lower().endswith(".md")]
    mine = str(fm.get("id") or "")
    fossils = _assumption_fossils(regress_dir, FEED_ASSUMPTIONS)
    by_id = _files_of_manifests(regress_dir, {str(f.get("manifest_id") or "") for f in fossils})
    related = []
    for f in fossils:
        was, reality = str(f.get("was") or "").strip(), str(f.get("reality") or "").strip()
        if not was and not reality:
            continue
        src_id = str(f.get("manifest_id") or "")
        if mine and src_id == mine:
            rank, basis = 0, "本单清单"
        else:
            text = " ".join(str(f.get(k) or "") for k in ("topic", "vid", "was", "reality", "evidence"))
            named = sorted(n for n in names if n in text)
            src = by_id.get(src_id, set())
            shared = sorted(n for n in names if n not in named
                            and any(os.path.basename(s.replace("\\", "/")) == n for s in src))
            if named:
                rank, basis = 1, "文本点名 " + "、".join(named)
            elif shared:
                rank, basis = 2, "同文件 " + "、".join(shared)
            else:
                continue
        related.append({"rank": rank, "basis": basis, "manifest_id": src_id,
                        "ts": str(f.get("ts") or "")[:10], "was": was, "reality": reality,
                        "materialized": _materialized(root, regress_dir, f, sinks)})
    related.sort(key=lambda a: (a["rank"], -int(a["ts"].replace("-", "") or 0)))
    return {"manifest": os.path.basename(manifest_path), "window_days": days,
            "files": len(files), "hot": hot_hits, "big": big_hits,
            "recurring": [{"reason": r["reason"], "fires": r["fires"], "last": r["last"]}
                          for r in data["control"]
                          if not r["silent"] and r["fires"] >= FEED_MIN_FIRES][:5],
            "assumptions": related,
            "buckets": {k: v for k, v in sorted(data["s3"]["buckets"].items(),
                                                key=lambda kv: -kv[1]) if v >= FEED_MIN_BUCKET},
            "thin": data["evaluations"] < THIN_EVALS, "note": DESIGN_FEED_UNMEASURED}


def format_design_feed(data):
    m = data["manifest"]
    lines = [f"设计前馈（{m}，近 {data['window_days']} 天）：改动面 {data['files']} 个文件"]
    if not data["files"]:
        lines.append("  清单里没有可读的改动点——前馈无从筛起")
    if data["hot"]:
        lines.append(f"  协调热点：命中 {len(data['hot'])} 个——"
                     + "、".join(f"{k} ×{n}" for k, n in data["hot"])
                     + "（/regress-plan 4.8 协调取舍必答：加行式还是分区式）")
    else:
        lines.append("  协调热点：无")
    if data["big"]:
        lines.append("  大文件：" + "、".join(f"{k} {n} 行" for k, n in data["big"]) + "（设计取舍里答拆不拆）")
    if data["recurring"]:
        lines.append(f"  仍复发的摩擦（≥{FEED_MIN_FIRES} 次）："
                     + "、".join(f"{r['reason']} ×{r['fires']}" for r in data["recurring"]))
    if data["buckets"]:
        lines.append(f"  bypass 理由桶（≥{FEED_MIN_BUCKET} 次）："
                     + "、".join(f"{k} {v}" for k, v in data["buckets"].items()))
    if data["assumptions"]:
        lines.append(f"  相关的假设失效：{len(data['assumptions'])} 条——逐条对照本单设计")
        for a in data["assumptions"][:6]:
            mark = {True: "原文已见于知识文件",
                    False: "原文未见于知识文件（按原文搜，改写过的不算）",
                    None: "无法判定（没有可搜的原文）"}[a["materialized"]]
            lines.append(f"     · {a['manifest_id'] or '无清单'}（{a['ts']}，{a['basis']}）："
                         f"{a['was'][:40]} → {a['reality'][:60]}｜{mark}")
    if data["thin"]:
        lines.append(f"  （窗口内门禁评估不足 {THIN_EVALS} 次，摩擦一侧样本不足，不下结论）")
    lines.append("  " + data["note"])
    return "\n".join(lines)


def _resolve_regress_dir(path):
    """命令行入口同时接受项目根与 .regress 目录（批238）。

    标本：特性零火探测被喂了项目根，报的却是「注册表缺失/损坏」——读侧动词
    只认 .regress 目录这件事只写在调用惯例里。项目根下有 .regress 就替调用方
    补上；没有就原样返回，由各动词按「缺」处理。"""
    if os.path.basename(path.rstrip("/\\")) != ".regress" \
            and os.path.isdir(os.path.join(path, ".regress")):
        return os.path.join(path, ".regress")
    return path


if __name__ == "__main__":
    import sys
    regress_dir = _resolve_regress_dir(sys.argv[1] if len(sys.argv) > 1 else ".regress")
    cmd = sys.argv[2] if len(sys.argv) > 2 else "summary"
    if cmd == "signals":
        # 批238：信号账本——逐门禁开火/基率/零火/退役候选 + 逐提示命中率
        print(format_signals(regress_dir))
    elif cmd == "friction":
        # 批238：每单摩擦——首次放行前拦截次数分布、零拦截首过率、三类占比
        print(format_friction(regress_dir, days=int(sys.argv[3]) if len(sys.argv) > 3 else None))
    elif cmd == "gates":
        # 批238：门禁登记表现打（给了有 history 的目录就并上本项目开火数）
        print(format_gate_registry(regress_dir))
    elif cmd == "loophealth":
        # 批240：回路闭合——门禁在这个项目最近是不是真的在验东西
        print(format_loop_health(regress_dir))
    elif cmd == "fields":
        # 批242：字段衰变报告——清单的每个字段与小节填了多少，冷的标冷
        print(format_field_usage(regress_dir))
    elif cmd == "commitmsg":
        # 批243：按进行中的清单与测试缓存拼一条可用的提交信息
        import sys as _sys
        print(format_commitmsg(commitmsg(regress_dir, _sys.argv[3] if len(_sys.argv) > 3 else None)))
    elif cmd == "planboard":
        # 批245：母计划汇总——带父链接的清单按母计划归类，独立清单如实计数
        print(format_planboard(regress_dir))
    elif cmd == "aifriendly":
        # 批249：AI 续作友好度·实测——五类读数加阳性对照，只聚合不判断
        if len(sys.argv) > 3 and sys.argv[3] == "--from-manifest":
            # 批250：按清单筛的设计时前馈（/regress-plan 4.5）；路径相对当前目录
            path = sys.argv[4] if len(sys.argv) > 4 else ""
            feed = design_feed(regress_dir, path) if path and os.path.isfile(path) else None
            print(format_design_feed(feed) if feed
                  else f"设计前馈：找不到清单 {path or '（未给路径）'}")
        else:
            print(format_aifriendly(aifriendly(
                regress_dir, days=int(sys.argv[3]) if len(sys.argv) > 3 else 30)))
    elif cmd == "escalate":
        # 批250：升格候选——物化阶梯；只列候选，不写项目代码
        print(format_escalations(escalations(
            regress_dir, days=int(sys.argv[3]) if len(sys.argv) > 3 else 30)))
    if cmd == "summary":
        s = summarize(regress_dir)
        print(json.dumps(s, ensure_ascii=False, indent=2))
    elif cmd == "telemetry":
        print(json.dumps(telemetry(regress_dir), ensure_ascii=False, indent=2))
    elif cmd == "raw":
        for e in load_history(regress_dir):
            print(json.dumps(e, ensure_ascii=False))
    elif cmd == "trace":
        # v2.0.0 批162：history.py <dir> trace [run-id] —— run 因果链过滤
        run_id = sys.argv[3] if len(sys.argv) > 3 else None
        print(build_trace(regress_dir, run=run_id))
    elif cmd == "nudge":
        rows = nudge_effectiveness(regress_dir)
        if not rows:
            print("（无拦截记录——块消息有效性暂无可测）")
        else:
            print(f"块消息有效性（影子采集）：{len(rows)} 键｜"
                  f"repeat {sum(1 for r in rows if r['flag'] == 'repeat')}"
                  f"｜无效候选 {sum(1 for r in rows if r['flag'] == 'ineffective_candidate')}")
            for r in rows[:10]:
                mark = {"repeat": "⚠️ ", "ineffective_candidate": "🚨"}.get(r["flag"], "  ")
                print(f"  {mark}{r['manifest_id'] or '-'} [{r['reason']}] ×{r['blocks']}"
                      f"（{r['sessions']} 会话/{r['span_days']} 天）")
    elif cmd == "recall":
        rows = recall_effectiveness(regress_dir)
        if not rows:
            print("（无 rule_recall 记录——召回有效性暂无可测）")
        else:
            from collections import Counter
            c = Counter(r["outcome"] for r in rows)
            print(f"召回有效性（事件序代理·弱证据只排序）：{len(rows)} 次｜"
                  f"干净解决 {c.get('resolved_clean', 0)}｜"
                  f"带干预解决 {c.get('resolved_shadow', 0)}｜未决 {c.get('pending', 0)}")
            for r in rows[:10]:
                mark = {"resolved_clean": "✅", "resolved_shadow": "◐",
                        "pending": "⏳"}.get(r["outcome"], " ")
                print(f"  {mark}{r['manifest_id'] or '-'} [{r['reason']}] n={r.get('n', '?')}")
    elif cmd == "heatmap":
        rows = block_heatmap(regress_dir)
        if not rows:
            print("（无拦截记录——热力图空）")
        else:
            print(f"拦截热力图（reason×频次，召回扩点看这里）：{len(rows)} 种原因")
            for r in rows[:10]:
                new_mark = " 🆕" if r.get("new") else ""
                first = str(r.get("first") or "")[:10]
                print(f"  🔥 {r['reason']} ×{r['blocks']}"
                      f"（{r['manifests']} 清单，最近 {r['last'][:16]}"
                      f"，首现 {first or '?'}{new_mark}）")
    elif cmd == "cache":
        s = cache_stats(regress_dir)
        print(f"缓存命中：{s['total']} 次过门禁｜命中 {s['hits']}"
              f"（{s['rate']:.1%}）｜未命中 {s['misses']}"
              f"｜估算节省 {s['est_saved_seconds']}s（hits×118s 估算常数）")
        # v1.92.4（115）：探针消费位读到实测就展示实测——函数层批108 已能
        # 读档，但人读行只打 est，哨兵日巡永远看到估算口径（展示层断链）。
        mf = s.get("measured_from")
        if mf:
            print(f"  实测口径：节省 {s['saved_seconds_measured']}s"
                  f"（hits×实测中位 {mf['median_delta_s']}s，{mf['trials']} 对配对"
                  f"｜{mf['date']}｜来源 {mf['source']}）")
    elif cmd == "features":
        r = feature_fire_health(regress_dir)
        if r.get("error"):
            # 批238：缺失（路径下没有这个文件）与损坏（不是合法 JSON）分开报
            word = "缺失" if r["error"] == "missing" else "损坏"
            print(f"特性探测：注册表{word}——{r.get('registry_path')}"
                  "（注册表住工作区 .regress/feature-registry.json）")
        else:
            for f in r["features"]:
                d = f"{f['days_since']}天" if f["days_since"] is not None else "?"
                print(f"  {f['status']:>13}  {f['slug']}（出厂 {d}，火 {f['fires']} 次）")
    elif cmd == "stamp":
        # 批231（评审 P0-5）：门禁盖章率——/regress-stats 首行。清单面答
        # 「done 有多少是门禁盖的」，事件面答「放行有多少真跑过测试」。
        s = stamp_rate(regress_dir)
        if s is None:
            print("门禁盖章率：缺（清单字段读取库不可用）")
        else:
            mr = f"{s['manifest_rate']:.0%}" if s["manifest_rate"] is not None else "缺（零 done）"
            self_parts = " / ".join(f"{k} {v}" for k, v in sorted(s["self_by"].items()))
            print(f"门禁盖章率：done {s['done']} 份｜门禁盖章 {s['hook']}（{mr}）"
                  f"｜自称 {s['self']}" + (f"（{self_parts}）" if self_parts else ""))
            unv = " / ".join(f"{k} {v}" for k, v in sorted(s["unverified_by"].items()))
            if s["passed"]:
                er = f"{s['event_rate']:.0%}"
                print(f"放行事件：{s['passed']} 次（live+归档全窗口）｜真跑测试 "
                      f"{s['passed_ran']}（{er}）｜未跑测试 {s['passed_unverified']}"
                      + (f"（{unv}）" if unv else ""))
            else:
                print("放行事件：0 次")
    elif cmd == "bypass":
        # 批236（评审 P1-4）：bypass 窗口台账——原因、开窗前是否被拦过、还账状态。
        # 代理还账（其后同会话有一次过门禁的提交）与显式确认分开报，不合并。
        print(format_bypass_summary(bypass_windows(regress_dir)))
    elif cmd == "outofband":
        # 批145（材料包 B 可见性）：带外提交聚合——init 装的 post-commit
        # observer 记 commit_observed（按 source 分桶），门禁记 passed/blocked/
        # bypass_used。批147：bypass 逃生并入逃生率（tongtu 标本——6 连发
        # bypass 下旧口径显示"带外 0"假健康）。只聚合显示不判断（带外是
        # 常态非异常，人按需查/哨兵轮选用）。
        rows = outofband_summary(regress_dir)
        if rows["total_commits"] == 0:
            print("（无提交记录——带外聚合空）")
        else:
            print(f"带外提交：{rows['outofband']} 次（IDE/终端直提未过门禁）"
                  f"｜bypass 逃生 {rows['bypass']} 次（人裁阀+审计）"
                  f"｜过门禁 {rows['gated']}（通过 {rows['passed']}"
                  f"/拦下 {rows['blocked']}）"
                  f"｜逃生率 {rows['escape_rate']:.0%}"
                  f"（带外+bypass {rows['escaped']}/{rows['total_commits']}"
                  f"，全量窗口）")
            if rows["recent"]:
                print("  最近带外（溯源 subject）：")
                for s in rows["recent"]:
                    print(f"    · {s}")
            if rows["recent_bypass"]:
                print("  最近 bypass（溯源 subject）：")
                for s in rows["recent_bypass"]:
                    print(f"    · {s}")
    elif cmd == "slo":
        # 批149（L9 骨架·步一）：SLO 记分牌——进化的目标函数。代理指标
        # 非金标准（复发间隔/召回占比与交付质量的因果链未验证）；
        # 误报率与积压是机器级（全项目混合），其余按本项目。
        s = slo_summary(regress_dir)
        esc = s.get("escape")
        print(f"逃逸率：{esc['rate']:.0%}（带外+bypass {esc['escaped']}"
              f"/{esc['total']}，全量窗口）" if esc else "逃逸率：缺（无提交事件）")
        pd_ = s.get("pending")
        if pd_:
            res = pd_.get("resolved") or {}
            decided = sum(res.values())
            rate = pd_.get("fp_rate")
            print(f"误报率：{rate:.0%}（机器级：useful {res.get('useful', 0)}"
                  f"/fp {res.get('fp', 0)}/ignored {res.get('ignored', 0)}）"
                  if decided else "误报率：缺（零裁决）")
            print(f"裁决积压（机器级）：{pd_.get('pending')} 笔待决"
                  f"（最老 {pd_.get('oldest_pending') or '?'}）")
        else:
            print("误报率：缺（零裁决）｜裁决积压：0")
        rec = s.get("recurrence")
        if rec:
            print(f"拦截复发（{len(rec)} 种原因 ≥2 次，间隔拉长=规则生效代理）：")
            for r, v in sorted(rec.items(),
                               key=lambda kv: -kv[1]["blocks"])[:5]:
                print(f"  {r} ×{v['blocks']}｜中位间隔 {v['median_gap_days']:g} 天"
                      f"｜最近 {v['last'][:16]}")
        else:
            print("拦截复发：缺（无 ≥2 次同因拦截）")
        rc = s.get("recall")
        if rc:
            n = rc.get("rows", 0)
            cl = rc.get("resolved_clean", 0)
            print(f"规则召回：{n} 次｜干净解决 {cl}"
                  f"｜带干预 {rc.get('resolved_shadow', 0)}"
                  f"｜未决 {rc.get('pending', 0)}"
                  f"｜干净占比 {cl / n:.0%}")
        else:
            print("规则召回：缺（零召回记录）")
