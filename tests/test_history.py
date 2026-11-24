"""history.py 的单元测试（含 Ch9 遗忘、Ch24 指标、Ch21 reason 分布）。"""
import sys
import os
import json
import pytest

LIB = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib")
sys.path.insert(0, LIB)

from history import (record, load_history, summarize, _maybe_archive,
                     build_trace, telemetry, block_heatmap, feature_fire_health)


@pytest.fixture
def regress_dir(tmp_path):
    rdir = tmp_path / ".regress"
    rdir.mkdir()
    return str(rdir)


def test_record_and_load(regress_dir):
    record(regress_dir, "commit_passed", "R1", runner="jest", passed=3, total=3)
    record(regress_dir, "commit_blocked", "R1", reason="test_failed")
    events = load_history(regress_dir)
    assert len(events) == 2
    assert events[0]["event"] == "commit_passed"
    assert events[1]["event"] == "commit_blocked"


def test_tech_debt(regress_dir):
    record(regress_dir, "bypass_used", "R1")
    record(regress_dir, "bypass_used", "R1")
    record(regress_dir, "commit_passed", "R1", runner="jest", passed=1, total=1)
    s = summarize(regress_dir)
    assert s["tech_debt"] == 1  # 2 bypass - 1 还债


def test_quality_score(regress_dir):
    record(regress_dir, "commit_passed", "R1", runner="jest")
    record(regress_dir, "commit_passed", "R1", runner="jest")
    record(regress_dir, "commit_blocked", "R1", reason="test_failed")
    s = summarize(regress_dir)
    assert s["quality_score"] == round(2/3, 2)  # 2/3 通过


def test_block_reasons(regress_dir):
    record(regress_dir, "commit_blocked", "R1", reason="test_failed")
    record(regress_dir, "commit_blocked", "R1", reason="test_failed")
    record(regress_dir, "commit_blocked", "R1", reason="untracked_files")
    s = summarize(regress_dir)
    assert s["block_reasons"]["test_failed"] == 2
    assert s["block_reasons"]["untracked_files"] == 1


def test_f3_rate(regress_dir):
    record(regress_dir, "commit_blocked", "R1", reason="untracked_files",
           untracked_files=["src/a.js"])
    record(regress_dir, "commit_passed", "R1", runner="jest")
    s = summarize(regress_dir)
    assert s["f3_rate"] == 0.5  # 1 次 F3 / 2 次总 commit


def test_archive(regress_dir):
    """Ch9 遗忘：超过阈值时归档旧事件。"""
    for i in range(10):
        record(regress_dir, "commit_passed", f"R{i}")
    history_path = os.path.join(regress_dir, "history.jsonl")
    # 手动触发归档（阈值设 5）
    _maybe_archive(regress_dir, history_path, max_events=5)
    # 主文件应只剩 5 条
    events = load_history(regress_dir)
    assert len(events) == 5
    # 归档文件应有 5 条
    archive_path = os.path.join(regress_dir, "history-archive.jsonl")
    assert os.path.exists(archive_path)
    with open(archive_path) as f:
        archive_lines = f.readlines()
    assert len(archive_lines) == 5


def test_empty_summary(regress_dir):
    """无数据时 summary 不崩溃。"""
    s = summarize(regress_dir)
    assert s["total_commits"] == 0
    assert s["quality_score"] == 0
    assert s["tech_debt"] == 0


def test_session_id_recorded(regress_dir):
    """证据链：session_id 自动记录。"""
    os.environ["CLAUDE_SESSION_ID"] = "sess-test-abc"
    try:
        record(regress_dir, "commit_passed", "R1", runner="jest")
        events = load_history(regress_dir)
        assert events[0]["session_id"] == "sess-test-abc"
    finally:
        os.environ.pop("CLAUDE_SESSION_ID", None)


def test_noise_filter(regress_dir):
    """噪声过滤：单 session 重复是噪声，跨 session 重复是经验。"""
    for sid in ["sess-A"]:
        os.environ["CLAUDE_SESSION_ID"] = sid
        for _ in range(5):
            record(regress_dir, "commit_blocked", "R1",
                   reason="untracked_files", untracked_files=["noise.js"])
    for sid in ["sess-B", "sess-C"]:
        os.environ["CLAUDE_SESSION_ID"] = sid
        record(regress_dir, "commit_blocked", "R1",
               reason="untracked_files", untracked_files=["real.js"])
    os.environ.pop("CLAUDE_SESSION_ID", None)

    s = summarize(regress_dir)
    # real.js 跨 2 session → 是经验
    assert any(f == "real.js" for f, _ in s["top_f3_files"]), "real.js 应在经验中"
    # noise.js 单 session → 是噪声
    assert any(f == "noise.js" for f, _ in s["top_f3_noise"]), "noise.js 应在噪声中"


def test_build_trace(regress_dir):
    """交付链：按 manifest→session 组织。"""
    os.environ["CLAUDE_SESSION_ID"] = "sess-trace-1"
    record(regress_dir, "commit_blocked", "R1", reason="untracked_files",
           untracked_files=["src/x.js"])
    record(regress_dir, "commit_passed", "R1", runner="jest", base_head="abc123def")
    os.environ.pop("CLAUDE_SESSION_ID", None)

    trace = build_trace(regress_dir)
    assert "R1" in trace
    assert "sess-trace-1"[:12] in trace or "sess-trace-1" in trace
    assert "commit_blocked" in trace
    assert "abc123def" in trace


def test_avg_coverage(regress_dir):
    """平均覆盖率：有数据时输出均值，无数据时 None。"""
    record(regress_dir, "commit_passed", "R1", runner="jest", coverage_pct=80)
    record(regress_dir, "commit_passed", "R1", runner="jest", coverage_pct=100)
    record(regress_dir, "commit_passed", "R2", runner="none")  # 无覆盖率
    s = summarize(regress_dir)
    assert s["avg_coverage_pct"] == 90




def _block(regress_dir, mid, reason, session, ts):
    """直写事件（record 的 timestamp/session 由 env 推断，测试要显式控制）。"""
    with open(os.path.join(regress_dir, "history.jsonl"), "a",
              encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": ts, "event": "commit_blocked",
                            "manifest_id": mid, "session_id": session,
                            "reason": reason}, ensure_ascii=False) + "\n")


def test_nudge_single_block_unflagged(regress_dir):
    """单次拦截无标——影子模式不制造噪音。"""
    from history import nudge_effectiveness
    _block(regress_dir, "R1", "scan_missing", "s1", "2026-09-16T10:00:00")
    rows = nudge_effectiveness(regress_dir)
    assert len(rows) == 1 and rows[0]["flag"] == "" and rows[0]["blocks"] == 1


def test_nudge_repeat_same_session(regress_dir):
    """同会话 ×2 = repeat（告警级，未到无效候选）。"""
    from history import nudge_effectiveness
    for i in range(2):
        _block(regress_dir, "R1", "card_stale", "s1",
               f"2026-09-16T1{i}:00:00")
    rows = nudge_effectiveness(regress_dir)
    assert rows[0]["flag"] == "repeat" and rows[0]["blocks"] == 2


def test_nudge_ineffective_cross_session(regress_dir):
    """≥3 且跨 ≥2 会话 = ineffective_candidate，分母恒带（顾问判据）。"""
    from history import nudge_effectiveness
    _block(regress_dir, "R1", "rollback_missing", "s1", "2026-09-16T10:00:00")
    _block(regress_dir, "R1", "rollback_missing", "s2", "2026-09-16T11:00:00")
    _block(regress_dir, "R1", "rollback_missing", "s3", "2026-09-16T12:00:00")
    rows = nudge_effectiveness(regress_dir)
    r = rows[0]
    assert r["flag"] == "ineffective_candidate"
    assert r["blocks"] == 3 and r["sessions"] == 3  # 分母+会话数都在


# ─── v1.58 召回有效性代理（B3：弱证据三态，干净才计） ────────

def _ev(regress_dir, event, mid, ts, reason=""):
    with open(os.path.join(regress_dir, "history.jsonl"), "a",
              encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": ts, "event": event,
                            "manifest_id": mid, "reason": reason},
                           ensure_ascii=False) + "\n")


def test_recall_clean_shadow_pending(regress_dir):
    """三态：直接放行=clean；间有拦截=shadow；无放行=pending。"""
    from history import recall_effectiveness
    _ev(regress_dir, "rule_recall", "M1", "2026-09-17T10:00:00", "test_failed")
    _ev(regress_dir, "commit_passed", "M1", "2026-09-17T10:05:00")
    _ev(regress_dir, "rule_recall", "M2", "2026-09-17T11:00:00", "scan_missing")
    _ev(regress_dir, "commit_blocked", "M2", "2026-09-17T11:02:00", "untracked_files")
    _ev(regress_dir, "commit_passed", "M2", "2026-09-17T11:09:00")
    _ev(regress_dir, "rule_recall", "M3", "2026-09-17T12:00:00", "test_failed")
    rows = recall_effectiveness(regress_dir)
    by_mid = {r["manifest_id"]: r["outcome"] for r in rows}
    assert by_mid == {"M1": "resolved_clean", "M2": "resolved_shadow", "M3": "pending"}


def test_recall_cross_manifest_events_ignored(regress_dir):
    """跨清单事件不干扰：M4 的拦截不把 M5 的召回判成 shadow。"""
    from history import recall_effectiveness
    _ev(regress_dir, "rule_recall", "M5", "2026-09-17T10:00:00", "test_failed")
    _ev(regress_dir, "commit_blocked", "M4", "2026-09-17T10:01:00", "x")
    _ev(regress_dir, "commit_passed", "M4", "2026-09-17T10:02:00")
    _ev(regress_dir, "commit_passed", "M5", "2026-09-17T10:03:00")
    rows = recall_effectiveness(regress_dir)
    assert rows[0]["manifest_id"] == "M5" and rows[0]["outcome"] == "resolved_clean"


def test_nudge_keys_isolated(regress_dir):
    """不同 reason 不互相污染分母——键=(manifest_id, reason)。"""
    from history import nudge_effectiveness
    _block(regress_dir, "R1", "a", "s1", "2026-09-16T10:00:00")
    _block(regress_dir, "R1", "b", "s1", "2026-09-16T10:30:00")
    rows = nudge_effectiveness(regress_dir)
    assert all(r["blocks"] == 1 for r in rows) and len(rows) == 2


# ─── v1.62 拦截热力图（B7：召回扩点的数据接口） ────────

def test_block_heatmap_ranking(regress_dir):
    """按频次降序，含清单数与最近时间；reason 缺失归 unknown。"""
    from history import block_heatmap
    _block(regress_dir, "R1", "test_failed", "s1", "2026-09-17T10:00:00")
    _block(regress_dir, "R2", "test_failed", "s1", "2026-09-17T11:00:00")
    _block(regress_dir, "R1", "untracked_files", "s1", "2026-09-17T12:00:00")
    rows = block_heatmap(regress_dir)
    assert rows[0]["reason"] == "test_failed" and rows[0]["blocks"] == 2
    assert rows[0]["manifests"] == 2 and rows[0]["last"].startswith("2026-09-17T11")
    assert rows[1]["reason"] == "untracked_files" and rows[1]["blocks"] == 1


def test_block_heatmap_empty(regress_dir):
    """无拦截：空表不炸。"""
    from history import block_heatmap
    assert block_heatmap(regress_dir) == []


# ─── v1.74 遥测双文件统一视图（063） ────────────────

def test_telemetry_both_files(tmp_path):
    rd = tmp_path / ".regress"
    (rd / "journal").mkdir(parents=True)
    (rd / "history.jsonl").write_text(
        '{"timestamp": "2026-09-20T10:00:00", "event": "commit_passed"}\n',
        encoding="utf-8")
    (rd / "journal" / "events.jsonl").write_text(
        '{"ts": "2026-09-20T10:01:00", "kind": "task_done"}\n', encoding="utf-8")
    t = telemetry(str(rd))
    assert t["history"]["events"] == 1 and t["history"]["last"] == "commit_passed"
    assert t["history"]["fields"] == "event/timestamp"
    assert t["journal"]["events"] == 1 and t["journal"]["last"] == "task_done"
    assert t["journal"]["fields"] == "kind/ts"


def test_telemetry_missing_journal(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    t = telemetry(str(rd))
    assert t["history"]["missing"] is True and t["journal"]["missing"] is True


# ─── v1.83（072）：热图新键标注 ────────────────

def test_heatmap_newkey_mark(tmp_path):
    """14 天内首现 reason 标 new；>14 天老键不标。"""
    import datetime as dt
    rd = str(tmp_path)
    now = dt.datetime.now()
    fresh = (now - dt.timedelta(days=2)).isoformat()
    old = (now - dt.timedelta(days=40)).isoformat()
    record(rd, "commit_blocked", "R1", reason="new_reason", timestamp=fresh)
    record(rd, "commit_blocked", "R2", reason="old_reason", timestamp=old)
    rows = {r["reason"]: r for r in block_heatmap(rd)}
    assert rows["new_reason"]["new"] is True
    assert rows["new_reason"]["first"].startswith(fresh[:10])
    assert rows["old_reason"]["new"] is False


# ─── v1.85.3（077）：缓存命中遥测 ────────────────

def test_cache_stats_empty(regress_dir):
    """空历史：零除安全，rate=0.0，零节省。"""
    from history import cache_stats
    s = cache_stats(regress_dir)
    assert s == {"total": 0, "hits": 0, "misses": 0,
                 "rate": 0.0, "est_saved_seconds": 0}


def test_cache_stats_all_miss(regress_dir):
    """纯 miss：cached=false + 旧事件无 cached 字段都计 miss；blocked 不进分母。"""
    from history import cache_stats
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=False)
    record(regress_dir, "commit_blocked", "R1", reason="test_failed")  # 非过门禁，不计
    record(regress_dir, "commit_passed", "R2", runner="pytest")  # 旧事件无 cached 字段
    s = cache_stats(regress_dir)
    assert s["total"] == 2 and s["hits"] == 0 and s["misses"] == 2
    assert s["rate"] == 0.0 and s["est_saved_seconds"] == 0


def test_cache_stats_mixed(regress_dir):
    """1 命中 2 未命中：hits=1 misses=2 rate≈0.333 est≥118（=1×118）。"""
    from history import cache_stats
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=True)
    record(regress_dir, "commit_passed", "R2", runner="pytest", cached=False)
    record(regress_dir, "commit_passed", "R3", runner="pytest", cached=False)
    s = cache_stats(regress_dir)
    assert s["total"] == 3 and s["hits"] == 1 and s["misses"] == 2
    assert abs(s["rate"] - 1 / 3) < 0.001
    assert s["est_saved_seconds"] >= 118


def test_cache_stats_measured_with_provenance(regress_dir):
    """v1.91.0（108）：实验档在场——报 saved_seconds_measured 带溯源
    （日期/N/中位差），est 保留连续性。"""
    import os as _os
    from history import cache_stats
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=True)
    record(regress_dir, "commit_passed", "R2", runner="pytest", cached=True)
    ed = _os.path.join(str(regress_dir), "experiments")
    _os.makedirs(ed, exist_ok=True)
    with open(_os.path.join(ed, "cache-paired.json"), "w",
              encoding="utf-8") as f:
        f.write(_json.dumps({"median_delta_s": 160.2, "date": "2026-09-21",
                             "trials": 3, "range_s": [155.0, 168.0]}))
    s = cache_stats(regress_dir)
    assert s["saved_seconds_measured"] == 320.4  # 2 命中 × 实测中位
    mf = s["measured_from"]
    assert mf["date"] == "2026-09-21" and mf["trials"] == 3
    assert mf["median_delta_s"] == 160.2
    assert mf["source"] == "project"  # v1.92.4：第一路径命中标 project
    assert mf["path"].endswith("cache-paired.json")
    assert "est_saved_seconds" in s  # 连续性字段仍在


def test_cache_stats_measured_from_nested_repo(regress_dir, tmp_path):
    """v1.92.4（115）：本位无档而嵌套仓有——回退命中报实测，source/path
    标注实际来源（写入位与消费位错位的修复：门禁遥测在外层 .regress，
    实验档在嵌套仓）。"""
    from history import cache_stats
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=True)
    record(regress_dir, "commit_passed", "R2", runner="pytest", cached=True)
    # 本位（tmp_path/.regress/experiments）刻意不建；嵌套仓位建档
    ed = tmp_path / "regress-guard" / ".regress" / "experiments"
    ed.mkdir(parents=True)
    nested = ed / "cache-paired.json"
    nested.write_text(_json.dumps(
        {"median_delta_s": 189.2, "date": "2026-09-21",
         "trials": 3, "range_s": [180.0, 200.0]}), encoding="utf-8")
    s = cache_stats(regress_dir)
    assert s["saved_seconds_measured"] == 378.4  # 2 命中 × 189.2
    mf = s["measured_from"]
    assert mf["source"] == "nested-repo"
    assert mf["path"] == str(nested)  # 实际路径人读可辨（FP1 出口）


def test_cache_stats_local_archive_priority_over_nested(regress_dir, tmp_path):
    """v1.92.4：本位与嵌套位都有档——本位优先（不因并存越过本地读嵌套）。"""
    from history import cache_stats
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=True)
    import os as _os
    ed = _os.path.join(str(regress_dir), "experiments")
    _os.makedirs(ed, exist_ok=True)
    with open(_os.path.join(ed, "cache-paired.json"), "w",
              encoding="utf-8") as f:
        f.write(_json.dumps({"median_delta_s": 160.2, "date": "2026-09-21",
                             "trials": 3}))
    ned = tmp_path / "regress-guard" / ".regress" / "experiments"
    ned.mkdir(parents=True)
    (ned / "cache-paired.json").write_text(_json.dumps(
        {"median_delta_s": 999.9, "date": "2000-01-01", "trials": 1}),
        encoding="utf-8")
    s = cache_stats(regress_dir)
    assert s["saved_seconds_measured"] == 160.2  # 本位中位生效
    assert s["measured_from"]["source"] == "project"


def test_cache_stats_est_fallback_without_archive(regress_dir):
    """实验档缺场：回 est 旧语义（向后兼容，无 measured 字段）。"""
    from history import cache_stats
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=True)
    s = cache_stats(regress_dir)
    assert "saved_seconds_measured" not in s
    assert s["est_saved_seconds"] == 118


# ─── v1.87.5 特性零火探测（098：086 Pattern B）─────────

import json as _json
import time as _time


def _seed_registry(regress_dir, feats):
    import os as _os
    with open(_os.path.join(regress_dir, "feature-registry.json"), "w",
              encoding="utf-8") as _f:
        _f.write(_json.dumps(feats))


def test_feature_fire_firing(regress_dir):
    now = _time.time()
    _seed_registry(regress_dir, [{"slug": "cache-hit", "shipped_at": now - 86400,
                                  "window_days": 30,
                                  "fire_marker": {"event": "commit_passed",
                                                  "field": "cached", "value": True}}])
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=True)
    rows = feature_fire_health(str(regress_dir))["features"]
    assert rows[0]["status"] == "firing" and rows[0]["fires"] == 1


def test_feature_fire_zero_fire(regress_dir):
    now = _time.time()
    _seed_registry(regress_dir, [{"slug": "ghost", "shipped_at": now - 40 * 86400,
                                  "window_days": 30,
                                  "fire_marker": {"event": "commit_passed",
                                                  "field": "cached", "value": True}}])
    record(regress_dir, "commit_passed", "R1", runner="pytest", cached=False)
    rows = feature_fire_health(str(regress_dir))["features"]
    assert rows[0]["status"] == "zero-fire" and rows[0]["fires"] == 0


def test_feature_fire_unmeasurable(regress_dir):
    now = _time.time()
    _seed_registry(regress_dir, [{"slug": "v180-gov-line", "shipped_at": now - 86400,
                                  "window_days": 30,
                                  "fire_marker": {}}])  # 无事件可查（101 补位后仅史例语义）
    rows = feature_fire_health(str(regress_dir))["features"]
    assert rows[0]["status"] == "unmeasurable"


def test_feature_fire_journal_fold(regress_dir):
    """v1.88.2（101）双文件折叠：marker 指向 journal 事件（kind 归一为 event）
    判 firing；不匹配的 journal 事件不计数（FP1 谓词不放宽）；畸形 ts 不炸探针。"""
    from datetime import datetime as _dt
    now = _time.time()
    _seed_registry(regress_dir, [
        {"slug": "plan-bridge-receipt", "shipped_at": now - 86400,
         "window_days": 60, "fire_marker": {"event": "plan_approved"}}])
    import os as _os
    jd = _os.path.join(str(regress_dir), "journal")
    _os.makedirs(jd, exist_ok=True)
    with open(_os.path.join(jd, "events.jsonl"), "w", encoding="utf-8") as f:
        f.write(_json.dumps({"ts": _dt.now().isoformat(), "kind": "plan_approved",
                             "manifest_id": "R1"}) + "\n")
        f.write(_json.dumps({"ts": _dt.now().isoformat(), "kind": "plan_refined"}) + "\n")
        f.write(_json.dumps({"kind": "plan_approved", "ts": "not-a-date"}) + "\n")
    rows = feature_fire_health(str(regress_dir))["features"]
    # 可定时的 plan_approved×1 计数；无法定时的那条不进窗口也不炸（FP1 加固）
    assert rows[0]["status"] == "firing" and rows[0]["fires"] == 1


def test_feature_health_iso_shipped_at(tmp_path):
    """129：registry shipped_at ISO 字符串（批127 手笔曾令命令整崩两日）——
    双格式兼容，不崩且折算正确。"""
    import json as _json
    import importlib.util as ilu
    import os as _os
    H = _os.path.join(_os.path.dirname(__file__), "..", "hooks",
                      "scripts", "lib", "history.py")
    spec = ilu.spec_from_file_location("h_iso", H)
    h = ilu.module_from_spec(spec)
    spec.loader.exec_module(h)
    rg = tmp_path / ".regress"
    rg.mkdir()
    _json.dump([{"slug": "iso-feat",
                 "shipped_at": "2026-09-28T09:23:45",
                 "fire_marker": {"event": "commit_passed"}}],
               open(rg / "feature-registry.json", "w"))
    from datetime import datetime as _dtm
    (rg / "history.jsonl").write_text(_json.dumps(
        {"timestamp": _dtm.now().isoformat(),
         "event": "commit_passed"}) + "\n", encoding="utf-8")
    r = h.feature_fire_health(str(rg))  # regress_dir=.regress 本身（CLI 同参）
    row = [f for f in r["features"] if f["slug"] == "iso-feat"]
    assert row and row[0]["fires"] >= 1  # ISO 行不崩且事件可数


# ─── 批145：带外提交聚合（材料包 B 可见性） ────────────────

def test_outofband_summary_counts_and_rate(tmp_path):
    """带外 3 + 过门禁 1（passed） → 计数与率正确，recent 溯源在场。"""
    import importlib.util as ilu
    import json as _json
    H = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib", "history.py"))
    spec = ilu.spec_from_file_location("hist", H)
    h = ilu.module_from_spec(spec)
    spec.loader.exec_module(h)
    hp = tmp_path / ".regress" / "history.jsonl"
    hp.parent.mkdir(parents=True)
    evs = [
        {"event": "commit_observed", "timestamp": "2026-10-20T10:00:00",
         "subject": "fix: 带外一"},
        {"event": "commit_observed", "timestamp": "2026-10-21T10:00:00",
         "subject": "feat: 带外二"},
        {"event": "commit_observed", "timestamp": "2026-10-22T10:00:00",
         "subject": "chore: 带外三"},
        {"event": "commit_passed", "timestamp": "2026-10-23T10:00:00"},
        {"event": "commit_blocked", "timestamp": "2026-10-23T11:00:00"},
    ]
    hp.write_text("\n".join(_json.dumps(e, ensure_ascii=False) for e in evs) + "\n",
                  encoding="utf-8")
    s = h.outofband_summary(str(tmp_path / ".regress"))
    assert s["outofband"] == 3 and s["passed"] == 1 and s["blocked"] == 1
    assert s["gated"] == 2 and s["total_commits"] == 5
    assert abs(s["rate"] - 0.6) < 1e-9
    assert any("带外三" in r for r in s["recent"])
    # 批147 兼容锚：无 source 老事件仍计带外；bypass 维度零值不漂移
    assert s["bypass"] == 0 and s["escaped"] == 3 and s["escape_rate"] == s["rate"]


def test_outofband_empty(tmp_path):
    import importlib.util as ilu
    H = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib", "history.py"))
    spec = ilu.spec_from_file_location("hist2", H)
    h = ilu.module_from_spec(spec)
    spec.loader.exec_module(h)
    s = h.outofband_summary(str(tmp_path / ".regress"))
    assert s["total_commits"] == 0 and s["rate"] == 0.0


# ─── 批147：source 分桶 + bypass 维度 ────────────────

def _load_history_module(tag):
    import importlib.util as ilu
    H = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib", "history.py"))
    spec = ilu.spec_from_file_location(tag, H)
    h = ilu.module_from_spec(spec)
    spec.loader.exec_module(h)
    return h


def _write_events(tmp_path, evs):
    import json as _json
    hp = tmp_path / ".regress" / "history.jsonl"
    hp.parent.mkdir(parents=True)
    hp.write_text("\n".join(_json.dumps(e, ensure_ascii=False) for e in evs) + "\n",
                  encoding="utf-8")
    return str(tmp_path / ".regress")


def test_outofband_source_bucketing(tmp_path):
    """zcode-gated 不进任何口径；zcode-bypass 进 bypass 溯源（tongtu 标本）。"""
    h = _load_history_module("hist147a")
    rg = _write_events(tmp_path, [
        {"event": "commit_observed", "timestamp": "2026-10-24T10:00:00",
         "subject": "feat: 终端直提", "source": "git-hook"},
        {"event": "commit_observed", "timestamp": "2026-10-24T11:00:00",
         "subject": "feat: 过门禁提交", "source": "zcode-gated"},
        {"event": "commit_observed", "timestamp": "2026-10-24T11:38:00",
         "subject": "feat: bypass 连发一", "source": "zcode-bypass"},
        {"event": "commit_observed", "timestamp": "2026-10-24T12:00:00",
         "subject": "fix: 终端直提二", "source": "git-hook"},
        {"event": "commit_passed", "timestamp": "2026-10-24T11:00:01"},
        {"event": "commit_blocked", "timestamp": "2026-10-24T11:30:00"},
    ])
    s = h.outofband_summary(rg)
    assert s["outofband"] == 2 and s["bypass"] == 1
    assert s["passed"] == 1 and s["blocked"] == 1 and s["gated"] == 2
    assert s["escaped"] == 3 and s["total_commits"] == 5
    assert abs(s["escape_rate"] - 0.6) < 1e-9
    joined = " | ".join(s["recent"])
    assert "过门禁提交" not in joined          # gated 防双计
    assert "bypass 连发一" not in joined        # bypass 不混进带外 recent
    assert any("bypass 连发一" in r for r in s["recent_bypass"])


def test_outofband_bypass_dedup_no_hook(tmp_path):
    """无钩子项目：bypass_used 是权威口径；与钩子痕迹并存取 max 去重。"""
    h = _load_history_module("hist147b")
    rg = _write_events(tmp_path, [
        {"event": "bypass_used", "timestamp": "2026-10-24T11:38:26",
         "expires": "2026-10-24T11:58:21", "user": "tester"},
        {"event": "bypass_used", "timestamp": "2026-10-24T12:16:54",
         "expires": "2026-10-24T12:36:49", "user": "tester"},
        {"event": "commit_observed", "timestamp": "2026-10-24T12:16:55",
         "subject": "feat: 走 bypass 的提交", "source": "zcode-bypass"},
        {"event": "commit_passed", "timestamp": "2026-10-24T13:00:00"},
    ])
    s = h.outofband_summary(rg)
    assert s["bypass"] == 2  # max(2 事件, 1 钩子痕迹)——同笔提交不双计
    assert s["outofband"] == 0 and s["gated"] == 1
    assert s["escaped"] == 2 and s["total_commits"] == 3
    assert any("走 bypass 的提交" in r for r in s["recent_bypass"])


def test_outofband_cli_shows_bypass(tmp_path):
    """CLI 输出含 bypass 逃生与逃生率行（批147 消费面）。"""
    import subprocess
    h = _load_history_module("hist147c")
    rg = _write_events(tmp_path, [
        {"event": "commit_observed", "timestamp": "2026-10-24T11:38:00",
         "subject": "feat: bypass 逃逸样本", "source": "zcode-bypass"},
        {"event": "commit_passed", "timestamp": "2026-10-24T12:00:00"},
        {"event": "commit_blocked", "timestamp": "2026-10-24T12:30:00"},
    ])
    out = subprocess.run(
        [sys.executable, os.path.abspath(h.__file__), rg, "outofband"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert out.returncode == 0
    assert "bypass 逃生 1 次" in out.stdout
    assert "逃生率 33%" in out.stdout
    assert "bypass 逃逸样本" in out.stdout


# ─── 批149：SLO 记分牌 ────────────────

def _slo_write_history(tmp_path, evs):
    import json as _json
    hp = tmp_path / ".regress" / "history.jsonl"
    hp.parent.mkdir(parents=True)
    hp.write_text("\n".join(_json.dumps(e, ensure_ascii=False) for e in evs) + "\n",
                  encoding="utf-8")
    return str(tmp_path / ".regress")


def test_slo_summary_five_metrics(tmp_path, monkeypatch):
    """五指标各可算：逃逸/误报/积压/复发间隔/召回（EARS 第1条）。"""
    import importlib.util as ilu
    H = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib", "history.py"))
    spec = ilu.spec_from_file_location("hist_slo1", H)
    h = ilu.module_from_spec(spec)
    spec.loader.exec_module(h)
    rg = _slo_write_history(tmp_path, [
        {"event": "commit_observed", "timestamp": "2026-10-20T10:00:00",
         "subject": "直提", "source": "git-hook"},
        {"event": "bypass_used", "timestamp": "2026-10-21T10:00:00"},
        {"event": "commit_blocked", "timestamp": "2026-10-01T10:00:00",
         "reason": "untracked_files"},
        {"event": "commit_blocked", "timestamp": "2026-10-04T10:00:00",
         "reason": "untracked_files"},
        {"event": "commit_blocked", "timestamp": "2026-10-10T10:00:00",
         "reason": "untracked_files"},
        {"event": "commit_passed", "timestamp": "2026-10-11T10:00:00",
         "manifest_id": "R9"},
        {"event": "rule_recall", "timestamp": "2026-10-11T09:00:00",
         "manifest_id": "R9", "sigs": ["x"]},
    ])
    pl = tmp_path / "pend.jsonl"
    pl.write_text(
        '{"id": 1, "ts": "2026-09-01T10:00:00", "project": "p", "event": "blocked", '
        '"title": "t", "ref": "", "fp": "a"}\n'
        '{"id": 2, "ts": "2026-09-02T10:00:00", "project": "p", "event": "blocked", '
        '"title": "t2", "ref": "", "fp": "b"}\n'
        '{"resolve_id": 1, "ts": "2026-09-03T10:00:00", "outcome": "useful"}\n'
        '{"resolve_id": 2, "ts": "2026-09-03T10:00:00", "outcome": "fp"}\n',
        encoding="utf-8")
    monkeypatch.setenv("RG_PENDING_LEDGER", str(pl))
    s = h.slo_summary(rg)
    assert s["escape"] == {"rate": 2 / 6, "escaped": 2, "total": 6}
    assert s["pending"]["resolved"]["useful"] == 1
    assert abs(s["pending"]["fp_rate"] - 0.5) < 1e-9
    assert s["pending"]["pending"] == 0
    rec = s["recurrence"]["untracked_files"]
    assert rec["blocks"] == 3 and rec["median_gap_days"] == 4.5
    assert s["recall"]["rows"] == 1


def test_slo_empty_all_missing(tmp_path, monkeypatch):
    """两源皆空 → 全部 缺/零值且退出 0（EARS 第2条）。"""
    import importlib.util as ilu
    H = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib", "history.py"))
    spec = ilu.spec_from_file_location("hist_slo2", H)
    h = ilu.module_from_spec(spec)
    spec.loader.exec_module(h)
    monkeypatch.setenv("RG_PENDING_LEDGER", str(tmp_path / "none.jsonl"))
    (tmp_path / ".regress").mkdir()
    s = h.slo_summary(str(tmp_path / ".regress"))
    assert s["escape"] is None and s["pending"] is None
    assert s["recurrence"] is None and s["recall"] is None


def test_slo_cli_recurring_gap_line(tmp_path, monkeypatch):
    """同 reason ≥2 次 → CLI 输出中位复发间隔行（EARS 第3条）。"""
    import subprocess
    rg = _slo_write_history(tmp_path, [
        {"event": "commit_blocked", "timestamp": "2026-10-01T10:00:00",
         "reason": "compound_stage_commit"},
        {"event": "commit_blocked", "timestamp": "2026-10-08T10:00:00",
         "reason": "compound_stage_commit"},
    ])
    monkeypatch.setenv("RG_PENDING_LEDGER", str(tmp_path / "none.jsonl"))
    out = subprocess.run(
        [sys.executable,
         os.path.abspath(os.path.join(
             os.path.dirname(__file__), "..", "hooks", "scripts", "lib",
             "history.py")), rg, "slo"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        env={**os.environ, "RG_PENDING_LEDGER": str(tmp_path / "none.jsonl")})
    assert out.returncode == 0
    assert "compound_stage_commit ×2｜中位间隔 7 天" in out.stdout
    assert "逃逸率：0%（带外+bypass 0/2，全量窗口）" in out.stdout
    assert "机器级" in out.stdout or "零裁决" in out.stdout  # 批151：口径注记在场


# ─── 批157 校准位计数 ──────────────────────────────────

def test_incremental_opportunities_dedup(regress_dir):
    """机会数=incremental ∪ full_calibration 的 base_head 去重计数（顾问
    抓漏：amend/同树重试重复事件不去重会无限推迟校准）；普通全量/缓存
    命中不计；base_head 空并作一桶；字段名钉死防漂移（漂移=恒全量
    fail-safe，也该被看见）。"""
    from history import incremental_opportunities
    # 同 base_head 两条 incremental（amend 形态）→ 1 次机会
    record(regress_dir, "commit_passed", "R1", incremental=True,
           base_head="aaa", subset=2)
    record(regress_dir, "commit_passed", "R1", incremental=True,
           base_head="aaa", subset=2)
    # 普通全量通过（无增量无校准）→ 不计
    record(regress_dir, "commit_passed", "R2", incremental=False,
           base_head="bbb")
    # 校准全量 → 计 1
    record(regress_dir, "commit_passed", "R3", incremental=False,
           base_head="ccc", note="full_calibration")
    # 缓存命中通过（cached，无增量无校准）→ 不计
    record(regress_dir, "commit_passed", "R4", cached=True,
           base_head="ddd")
    # base_head 空两条 → 并作一桶计 1
    record(regress_dir, "commit_passed", "R5", incremental=True)
    record(regress_dir, "commit_passed", "R5", incremental=True)
    assert incremental_opportunities(regress_dir) == 3


# ─── 批231（评审 P0-5）：门禁盖章率 ─────────────────────────

def test_stamp_rate_two_denominators(regress_dir):
    """门禁盖章率两个口径——让自称 done 一眼可见。

    清单面：done 里由门禁盖章（test_verified_by: hook）的占比，其余按自称
    来源分桶；事件面：放行里真跑过测试（runner 非 none）的占比，未跑的按
    note 分桶。live 与归档一起算——live 满 500 条即归档，只看 live 等于只看
    最近一天（标本：真实项目根层 done 697 份仅 7 份门禁盖章、放行 594 次
    runner 全 none）。只聚合不判断。"""
    import os
    from history import stamp_rate
    mdir = os.path.join(regress_dir, "manifests")
    os.mkdir(mdir)

    def mf(name, status, verified_by=None):
        body = f"---\nid: {name}\nstatus: {status}\n"
        if verified_by:
            body += f"test_verified_by: {verified_by}\n"
        body += "---\n# 正文\n"
        with open(os.path.join(mdir, f"{name}.md"), "w", encoding="utf-8") as f:
            f.write(body)

    mf("A", "done", "hook")
    mf("B", "done")                       # 自称（无戳）
    mf("C", "done", "worker")             # 自称（来源：worker）
    mf("F", "done", "manual（全套件本会话实跑）")   # 自由文本也按前缀归桶
    mf("G", "done", "pytest-full+live-smoke")       # 其余自述
    mf("D", "in-progress", "hook")        # 非终态不计
    mf("E", "cancelled")
    record(regress_dir, "commit_passed", "R1", runner="pytest", passed=5, total=5)
    record(regress_dir, "commit_passed", "", runner="none", note="no_active_manifest")
    record(regress_dir, "commit_blocked", "R1", reason="test_failed")
    # 归档里还有一条真跑的放行：合并计
    with open(os.path.join(regress_dir, "history-archive.jsonl"), "w",
              encoding="utf-8") as f:
        f.write(json.dumps({"event": "commit_passed", "runner": "npm-test",
                            "passed": 2, "total": 3}) + "\n")
    s = stamp_rate(regress_dir)
    assert (s["done"], s["hook"], s["self"]) == (5, 1, 4)
    assert s["self_by"] == {"worker": 1, "无戳": 1, "manual": 1, "其他自述": 1}
    assert round(s["manifest_rate"], 2) == 0.2
    assert (s["passed"], s["passed_ran"], s["passed_unverified"]) == (3, 2, 1)
    assert s["unverified_by"] == {"no_active_manifest": 1}
    assert round(s["event_rate"], 2) == 0.67


def test_stamp_rate_empty_project(regress_dir):
    """零 done、零放行：比率为 None（分母空不伪造 0%），计数为 0。"""
    from history import stamp_rate
    s = stamp_rate(regress_dir)
    assert s["done"] == 0 and s["passed"] == 0
    assert s["manifest_rate"] is None and s["event_rate"] is None


# ─── 批236（评审 P1-4）：bypass 窗口台账 ───────────────────

def test_bypass_cli_separates_proxy_and_manual(tmp_path):
    """代理还账（其后同会话有一次过门禁的提交）与显式确认分开报，不合并成一个数；
    冷开比例与有原因比例各是一个读数；手改 config 的 bypass 提交单列。"""
    import subprocess
    h = _load_history_module("hist236")
    rg = _write_events(tmp_path, [
        {"event": "bypass_opened", "timestamp": "2026-11-20T10:00:00", "session_id": "s1",
         "window": "w1", "minutes": 10, "until": "2026-11-20T10:10:00",
         "reason": "热修", "prior_blocks_30m": 0},
        {"event": "bypass_used", "timestamp": "2026-11-20T10:01:00", "session_id": "s1",
         "window": "w1"},
        {"event": "commit_passed", "timestamp": "2026-11-20T10:30:00", "session_id": "s1"},
        {"event": "bypass_opened", "timestamp": "2026-11-20T11:00:00", "session_id": "s1",
         "window": "w2", "minutes": 10, "until": "2026-11-20T11:10:00",
         "reason": "", "prior_blocks_30m": 3},
        {"event": "bypass_used", "timestamp": "2026-11-20T11:01:00", "session_id": "s1",
         "window": "w2"},
        {"event": "bypass_repaid", "timestamp": "2026-11-20T12:00:00",
         "window": "w2", "via": "manual"},
        {"event": "bypass_used", "timestamp": "2026-11-20T13:00:00", "session_id": "s2"},
    ])
    out = subprocess.run(
        [sys.executable, os.path.abspath(h.__file__), rg, "bypass"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert out.returncode == 0, out.stderr
    assert "2 个" in out.stdout and "门禁代理 1 / 显式确认 1" in out.stdout
    assert "冷开 50%" in out.stdout and "写了原因 50%" in out.stdout
    assert "没有窗口记录" in out.stdout and "热修" in out.stdout


# ─── v2.8.39（批242）：字段衰变报告与准入回执的消费闭环 ─────────────────
# 背景：自仓 207 份清单里 ADR 0 份有内容、自决项覆盖 2%、假设 2%——冷字段的
# 通病是靠善意填写、没人读。报告只出读数，删不删字段等读数出来再裁。

import history as h  # noqa: E402  上方按名导入了旧函数；批242 的新动词用模块名调


def _mf(rd, name, text):
    rd.mkdir(parents=True, exist_ok=True)
    (rd / name).write_text(text, encoding="utf-8")


def test_field_usage_counts_only_real_content(tmp_path):
    """键在值为空不算填；正文只有模板占位或一个「无」字不算写了。"""
    rd = tmp_path / ".regress" / "manifests"
    _mf(rd, "a.md", "---\nid: A\nassumptions: []\nfragile_points:\n- id: V1\n---\n"
                    "# A\n\n## 验收标准\n\n- When 条件，则 结果（验：echo ok）\n")
    _mf(rd, "b.md", "---\nid: B\n---\n# B\n\n## 假设账本\n\n{{H1 占位}}\n")
    _mf(rd, "c.md", "---\nid: C\nassumptions:\n- 第一个假设\n---\n# C\n\n## 假设账本\n\n"
                    "| H1 | 真实内容写在这里而且足够长 |\n")
    _mf(rd, "broken.md", "没有 frontmatter 的坏清单\n")
    fu = h.field_usage(str(tmp_path / ".regress"))
    assert fu["manifests"] == 3
    assert fu["frontmatter"]["assumptions"] == {"present": 2, "filled": 1}
    assert fu["frontmatter"]["fragile_points"]["filled"] == 1
    assert fu["sections"]["假设账本"] == {"present": 2, "filled": 1}
    assert fu["sections"]["验收标准"] == {"present": 1, "filled": 1}
    text = h.format_field_usage(str(tmp_path / ".regress"))
    assert "assumptions：填了 1/3（覆盖 33%；出现的 2 份里 1 份有内容）" in text
    assert "❄️" not in text, "三份里一份有内容不算冷"
    # 再来十份都没这个键：覆盖率掉到一成以下才标冷
    for i in range(10):
        _mf(rd, f"m{i}.md", f"---\nid: M{i}\n---\n# M{i}\n")
    text = h.format_field_usage(str(tmp_path / ".regress"))
    assert "❄️ assumptions：填了 1/13（覆盖 8%" in text
    assert "❄️ 假设账本：填了 1/13" in text
    assert h.field_usage(str(tmp_path / "nowhere"))["manifests"] == 0


def test_entry_echo_counts_unconsumed_reports(tmp_path):
    """回执点名之后，同一清单仍被门禁以同类原因拦下 = 回执当时没被消费。
    点名之前发生的拦截不算；没有回执就不出这一段。"""
    rg = str(tmp_path / ".regress")
    _mf(tmp_path / ".regress" / "journal", "events.jsonl", "\n".join(json.dumps(e) for e in (
        {"ts": "2026-01-01T00:00:00", "kind": "entry_report", "manifest_id": "R1",
         "decisions": 0, "unrecorded": True, "missing": ["acceptance"], "rule_hits": 2},
        {"ts": "2099-01-01T00:00:00", "kind": "entry_report", "manifest_id": "R2",
         "decisions": 1, "unrecorded": False, "missing": ["scan_missing"], "rule_hits": 0},
    )) + "\n")
    h.record(rg, "commit_blocked", "R1", reason="acceptance_open")     # 在回执之后
    h.record(rg, "commit_blocked", "R2", reason="scan_missing")        # 在回执之前
    h.record(rg, "commit_blocked", "R1", reason="test_failed")         # 不是同类原因
    echo = h.entry_echo(rg)
    assert echo["reports"] == 2 and echo["still_blocked"] == 1
    assert echo["named"] == {"acceptance": 1, "scan_missing": 1}
    assert echo["unrecorded"] == 1 and echo["decisions"] == 1 and echo["rule_hits"] == 2
    text = h.format_entry_echo(echo)
    assert "点名后仍被拦 1 次" in text and "回执当时没被消费" in text
    empty = tmp_path / "empty"
    (empty / ".regress" / "manifests").mkdir(parents=True)
    _mf(empty / ".regress" / "manifests", "a.md", "---\nid: A\n---\n# A\n")
    assert "准入回执" not in h.format_field_usage(str(empty / ".regress"))


# ─── v2.8.40（批243）：提交信息机器生成 ─────────────────────────────────
# 标本：自仓 285 次拦截里，提交信息三条规则（缺清单号、计数不符、缺计数）与
# 复合暂存共 131 次——清单号与测试计数都是机器手里现成的数据，却让人手抄。

_ACTIVE = """---
id: REGRESS-2026-777
requirement: "修复登录超时。顺便整理注释"
status: in-progress
tier: M
rollback: git revert
planned_changes:
  - id: F1
    file: src/a.py
    type: method-logic
  - id: F2
    file: tests/test_a.py
    type: test
actual_changes: []
---
"""


def _repo_with_manifest(tmp_path, status="in-progress"):
    import subprocess as sp
    proj = tmp_path / "repo"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    sp.run(["git", "init", "-q"], cwd=str(proj), check=True)
    sp.run(["git", "add", "-A"], cwd=str(proj), check=True)
    rg = proj / ".regress"
    (rg / "manifests").mkdir(parents=True)
    (rg / "manifests" / "R777.md").write_text(
        _ACTIVE.replace("status: in-progress", f"status: {status}"), encoding="utf-8")
    return proj, str(rg)


def test_commitmsg_composes_from_active_manifest(tmp_path):
    """清单号、需求首句、改动点数、缓存里的实测计数（带缓存时刻）。"""
    import test_cache
    proj, rg = _repo_with_manifest(tmp_path)
    assert test_cache.record(str(proj), rg, {"status": "pass", "runner": "pytest",
                                             "passed": 3, "total": 4}) is True
    data = h.commitmsg(rg, str(proj))
    msg = data["message"]
    assert data["manifest"] == "REGRESS-2026-777" and data["counts"] == "3/4"
    assert msg.startswith("REGRESS-2026-777：修复登录超时")
    assert "顺便整理注释" not in msg, "只取需求的第一句"
    assert "改动点 2 处" in msg and "缓存" in msg
    # 门禁自己的三条信息规则：有清单号、行尾是「；N/N」、不含尖括号
    assert msg.endswith("；3/4") and "<" not in msg and ">" not in msg


def test_commitmsg_without_cache_omits_counts(tmp_path):
    """缓存里没有本树的通过结果就不编数字；没有进行中的清单如实说。"""
    proj, rg = _repo_with_manifest(tmp_path)
    msg = h.commitmsg(rg, str(proj))["message"]
    assert h.PENDING_COUNTS in msg
    assert not h.re.search(r"；\d+/\d+\s*$", msg), "没有实测结果就不许带行尾计数"
    import subprocess as sp
    p = sp.run([sys.executable, os.path.abspath(h.__file__), rg, "commitmsg", str(proj)],
               capture_output=True, text=True, encoding="utf-8",
               env=dict(os.environ, PYTHONUTF8="1"), timeout=30)
    assert "REGRESS-2026-777：修复登录超时" in p.stdout and h.PENDING_COUNTS in p.stdout
    _repo_with_manifest(tmp_path / "done", status="done")
    data = h.commitmsg(str(tmp_path / "done" / "repo" / ".regress"))
    assert "没有进行中的清单" in data["error"] and h.format_commitmsg(data) == data["error"]


# ─── v2.8.42（批245）：母计划汇总 ──────────────────────────────────────
# 清单是工单级合同，档位是轻重不是粒度——清单之间是平的。parent 可选。

def _mf_parent(rd, mid, parent_line, status="done"):
    _mf(rd, mid + ".md",
        f"---\nid: {mid}\nstatus: {status}\n{parent_line}---\n# {mid}\n")


def test_planboard_groups_children_by_parent(tmp_path):
    rd = tmp_path / ".regress" / "manifests"
    _mf_parent(rd, "A1", 'parent: "plans/ui.md"\n')
    _mf_parent(rd, "A2", 'parent: "plans/ui.md"\n', status="in-progress")
    _mf_parent(rd, "B1", 'parent: plans/api.md\n', status="planning")
    board = h.planboard(str(tmp_path / ".regress"))
    assert board["manifests"] == 3 and board["unparented"] == 0
    ui = board["plans"]["plans/ui.md"]
    assert ui["total"] == 2 and ui["by_status"] == {"done": 1, "in-progress": 1}
    assert ui["children"] == ["A1", "A2"]
    assert board["plans"]["plans/api.md"]["total"] == 1
    text = h.format_planboard(str(tmp_path / ".regress"))
    assert "带父链接 3 份" in text and "plans/ui.md：2 份（done 1、in-progress 1）" in text


def test_planboard_counts_unparented_honestly(tmp_path):
    """没有 parent 的清单是独立工单：如实计数，不塞进任何母计划。"""
    rd = tmp_path / ".regress" / "manifests"
    _mf_parent(rd, "A1", 'parent: "plans/ui.md"\n')
    _mf_parent(rd, "C1", "")                      # 没有这个键
    _mf_parent(rd, "C2", 'parent: ""\n')          # 值为空
    board = h.planboard(str(tmp_path / ".regress"))
    assert board["manifests"] == 3 and board["unparented"] == 2
    assert list(board["plans"]) == ["plans/ui.md"] and board["plans"]["plans/ui.md"]["total"] == 1
    assert "独立清单 2 份" in h.format_planboard(str(tmp_path / ".regress"))
    assert h.format_planboard(str(tmp_path / "nowhere")) == "母计划汇总：缺（没有可读的清单）"


def test_planboard_survives_bad_parent(tmp_path):
    """parent 的值读不出、清单的 frontmatter 坏掉：汇总不崩，按能读到的算。"""
    rd = tmp_path / ".regress" / "manifests"
    _mf_parent(rd, "A1", 'parent: "plans/ui.md"\n')
    _mf_parent(rd, "C1", "parent: ~\n")            # 读成 None：按没有父链接
    _mf(rd, "broken.md", "---\nstatus: [没闭合\n---\n# 坏清单\n")
    board = h.planboard(str(tmp_path / ".regress"))
    assert board is not None and board["plans"]["plans/ui.md"]["total"] == 1
    # 坏清单要么被跳过、要么被宽容的解析器读成没有父链接的独立清单——两种都不许崩
    assert board["manifests"] in (2, 3) and "broken" not in board["plans"]
    assert "母计划汇总" in h.format_planboard(str(tmp_path / ".regress"))
