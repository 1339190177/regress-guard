"""bypass 窗口（批236，评审 P1-4）：开窗、查账、还账与状态重放。

背景：此前 bypass 只是手改的一行 config——没有开窗记录、原因、还账状态；
读侧只有一个净计数。现在每个窗口有身份，事实落在 history，状态读时重放。
"""
import importlib.util as ilu
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

LIB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib"))
sys.path.insert(0, LIB)

import history  # noqa: E402
from history import bypass_windows, format_bypass_summary  # noqa: E402

T0 = datetime(2026, 11, 20, 10, 0, 0)   # 固定在过去：用到真实时钟的用例不会跑到它前面


def _bypass():
    spec = ilu.spec_from_file_location("bypass_under_test", os.path.join(LIB, "bypass.py"))
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _project(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    return proj


def _ev(event, ts, sid="sess-a", **kw):
    e = {"timestamp": ts.isoformat(), "event": event, "manifest_id": "",
         "schema_version": 1, "session_id": sid}
    e.update(kw)
    return e


def _write_history(proj, live=(), archive=()):
    if archive:
        with open(proj / ".regress" / "history-archive.jsonl", "w", encoding="utf-8") as f:
            for e in archive:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    with open(proj / ".regress" / "history.jsonl", "w", encoding="utf-8") as f:
        for e in live:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def _window_events(wid="w1", opened=T0, minutes=10, reason="热修", sid="sess-a", uses=(1,)):
    until = opened + timedelta(minutes=minutes)
    rows = [_ev("bypass_opened", opened, sid, window=wid, minutes=minutes,
                until=until.isoformat(), reason=reason, prior_blocks_30m=0)]
    rows += [_ev("bypass_used", opened + timedelta(minutes=i + 1), sid, window=wid)
             for i in range(len(uses) if uses else 0)]
    return rows


# ─── 开窗 ───────────────────────────────────────────────

def test_open_writes_config_and_event(tmp_path, monkeypatch):
    """开窗：config 写 bypass_until（键不变）与三个旁键；history 落 bypass_opened，
    带原因、会话、当时的活跃清单、开窗前 30 分钟本会话被拦次数（冷开在源头算）。"""
    m = _bypass()
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-opener")
    proj = _project(tmp_path)
    (proj / ".regress" / "manifests" / "R9.md").write_text(
        "---\nid: R9\nsession: sess-opener\nstatus: in-progress\n---\n", encoding="utf-8")
    now = datetime.now()
    _write_history(proj, [
        _ev("commit_blocked", now - timedelta(minutes=5), "sess-opener"),
        _ev("commit_blocked", now - timedelta(minutes=20), "sess-opener"),
        _ev("commit_blocked", now - timedelta(hours=2), "sess-opener"),   # 窗外
        _ev("commit_blocked", now - timedelta(minutes=3), "sess-other"),  # 别的会话
    ])
    w = m.open_window(str(proj), 10, "  生产热修  ", now=now)
    cfg = json.loads((proj / ".regress" / "config.json").read_text(encoding="utf-8"))
    assert cfg["bypass_until"] == w["until"]
    assert cfg["bypass_window"] == w["window"] and cfg["bypass_reason"] == "生产热修"
    assert cfg["bypass_session"] == "sess-opener"
    (opened,) = [e for e in history.load_history(str(proj / ".regress"))
                 if e["event"] == "bypass_opened"]
    assert opened["window"] == w["window"] and opened["minutes"] == 10
    assert opened["reason"] == "生产热修" and opened["session_id"] == "sess-opener"
    assert opened["manifest_id"] == "R9" and opened["prior_blocks_30m"] == 2


def test_open_refuses_when_window_active(tmp_path):
    """已有窗口在生效：拒绝，config 与 history 都不变（延长=先 close 再 open）。"""
    m = _bypass()
    proj = _project(tmp_path)
    first = m.open_window(str(proj), 10, "热修", now=T0)
    with pytest.raises(m.BypassError, match="已有窗口在生效"):
        m.open_window(str(proj), 5, "再来", now=T0 + timedelta(minutes=1))
    cfg = json.loads((proj / ".regress" / "config.json").read_text(encoding="utf-8"))
    assert cfg["bypass_until"] == first["until"] and cfg["bypass_window"] == first["window"]
    assert sum(1 for e in history.load_history(str(proj / ".regress"))
               if e["event"] == "bypass_opened") == 1
    # 到期之后可以再开
    second = m.open_window(str(proj), 5, "下一窗", now=T0 + timedelta(minutes=11))
    assert second["window"] != first["window"]


@pytest.mark.parametrize("minutes", [0, 121, -1, "10", True, None])
def test_open_rejects_bad_minutes(tmp_path, minutes):
    """时长越界或不是整数：拒绝且不写任何东西（True 是 bool，不算 1 分钟）。"""
    m = _bypass()
    proj = _project(tmp_path)
    with pytest.raises(m.BypassError, match="时长"):
        m.open_window(str(proj), minutes, now=T0)
    assert not (proj / ".regress" / "config.json").exists()
    assert not (proj / ".regress" / "history.jsonl").exists()


def test_open_without_session_records_unknown(tmp_path, monkeypatch):
    """拿不到会话号：原因照记，开窗前拦截数记 None（不猜）。"""
    m = _bypass()
    for key in ("CLAUDE_SESSION_ID", "ZCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(m, "_session", lambda project: "")
    proj = _project(tmp_path)
    w = m.open_window(str(proj), 10, "", now=T0)
    assert w["session"] == "" and w["prior_blocks_30m"] is None and w["reason"] == ""
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))
    assert ledger["windows"] == 1 and ledger["unused"] == 1
    assert ledger["recent"][0]["attribution"] == "project"


def test_close_removes_window(tmp_path):
    m = _bypass()
    proj = _project(tmp_path)
    w = m.open_window(str(proj), 10, "热修", now=T0)
    assert m.close_window(str(proj), now=T0 + timedelta(minutes=1)) == w["window"]
    cfg = json.loads((proj / ".regress" / "config.json").read_text(encoding="utf-8"))
    assert not {"bypass_until", "bypass_window", "bypass_reason", "bypass_session"} & set(cfg)
    assert any(e["event"] == "bypass_closed" and e["window"] == w["window"]
               for e in history.load_history(str(proj / ".regress")))
    assert m.close_window(str(proj)) == ""  # 没有生效中的窗口


def test_resolve_project_accepts_regress_dir(tmp_path):
    m = _bypass()
    proj = _project(tmp_path)
    assert m.resolve_project(str(proj / ".regress")) == str(proj)
    assert m.resolve_project(str(proj)) == str(proj)
    with pytest.raises(m.BypassError, match="不是接入治理的项目"):
        m.resolve_project(str(tmp_path / "elsewhere"))


# ─── 状态重放 ───────────────────────────────────────────

def test_state_open_then_unused(tmp_path):
    proj = _project(tmp_path)
    _write_history(proj, _window_events(uses=()))
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(minutes=5))
    assert ledger["open"] == 1 and ledger["recent"][0]["state"] == "open"
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(minutes=11))
    assert ledger["unused"] == 1 and ledger["recent"][0]["state"] == "unused"


def test_state_unpaid(tmp_path):
    proj = _project(tmp_path)
    _write_history(proj, _window_events())
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))
    (row,) = ledger["recent"]
    assert row["state"] == "unpaid" and ledger["unpaid"] == ["w1"] and row["uses"] == 1


def test_state_repaid_by_gate_and_manual(tmp_path):
    """同会话其后有一次门禁放行=代理还账（via=gate）；显式确认 via=manual。
    两者在汇总里分开计，不合并成一个数——代理只是代理。"""
    proj = _project(tmp_path)
    _write_history(proj, _window_events("w1") + _window_events("w2", opened=T0 + timedelta(hours=1))
                   + [_ev("commit_passed", T0 + timedelta(minutes=30), "sess-a"),
                      _ev("bypass_repaid", T0 + timedelta(hours=2), window="w2", via="manual")])
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(days=1))
    rows = {r["window"]: r for r in ledger["recent"]}
    assert rows["w1"]["state"] == "repaid" and rows["w1"]["repaid_via"] == "gate"
    assert rows["w2"]["state"] == "repaid" and rows["w2"]["repaid_via"] == "manual"
    assert ledger["repaid_by"] == {"gate": 1, "manual": 1} and ledger["repaid"] == 2
    assert "门禁代理 1 / 显式确认 1" in format_bypass_summary(ledger)


def test_other_sessions_pass_does_not_repay(tmp_path):
    """多会话并行的项目里别的会话过了门禁，不算这个窗口还了账。"""
    proj = _project(tmp_path)
    _write_history(proj, _window_events() + [
        _ev("commit_passed", T0 + timedelta(minutes=30), "sess-b"),
        _ev("commit_passed", T0 - timedelta(minutes=5), "sess-a"),  # 开窗前的不算
    ])
    assert bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))["unpaid"] == ["w1"]


def test_unknown_session_falls_back_to_project(tmp_path):
    """开窗时会话号未知：还账退回项目级推导（本项目其后任何会话的放行）并标注。"""
    proj = _project(tmp_path)
    _write_history(proj, _window_events(sid="") + [
        _ev("commit_passed", T0 + timedelta(minutes=30), "sess-b")])
    (row,) = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))["recent"]
    assert row["state"] == "repaid" and row["repaid_via"] == "gate"
    assert row["attribution"] == "project"


def test_replay_merges_archive_in_order(tmp_path):
    """事件分散在 live 与归档：按时间重放，结果与全在一个文件里一致。"""
    rows = (_window_events("w1")
            + [_ev("commit_passed", T0 + timedelta(minutes=30), "sess-a")]
            + _window_events("w2", opened=T0 + timedelta(hours=1)))
    whole = _project(tmp_path / "whole")
    _write_history(whole, rows)
    split = _project(tmp_path / "split")
    _write_history(split, live=rows[3:], archive=rows[:3])   # live 在前、归档在后
    a = bypass_windows(str(whole / ".regress"), now=T0 + timedelta(days=1))
    b = bypass_windows(str(split / ".regress"), now=T0 + timedelta(days=1))
    assert [(w["window"], w["state"], w["uses"]) for w in a["recent"]] == \
           [(w["window"], w["state"], w["uses"]) for w in b["recent"]] == \
           [("w1", "repaid", 1), ("w2", "unpaid", 1)]


def test_hand_edited_window_counted_as_legacy(tmp_path):
    """手改 config 开的窗没有 bypass_opened——其 bypass_used 单列，不进台账、不报错。"""
    proj = _project(tmp_path)
    _write_history(proj, [_ev("bypass_used", T0, "sess-a"),
                          _ev("bypass_used", T0 + timedelta(minutes=1), "sess-a", window="ghost")])
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))
    assert ledger["windows"] == 0 and ledger["legacy_used"] == 2
    assert "没有窗口记录" in format_bypass_summary(ledger)


def test_repay_earlier_than_open_is_still_honoured(tmp_path):
    """显式确认的时间戳早于开窗事件（时钟回拨 / 补记）：仍算数，且不重复确认。
    严格按时间单遍重放时它会被静默忽略——同一窗口能被确认两次。"""
    proj = _project(tmp_path)
    _write_history(proj, _window_events() + [
        _ev("bypass_repaid", T0 - timedelta(minutes=5), window="w1", via="manual")])
    (row,) = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))["recent"]
    assert row["state"] == "repaid" and row["repaid_via"] == "manual"


def test_closed_window_ends_at_close_time(tmp_path):
    """提前关窗：有效截止提前到关窗时刻；关了没用的窗口是 unused。"""
    proj = _project(tmp_path)
    _write_history(proj, _window_events(minutes=60, uses=())
                   + [_ev("bypass_closed", T0 + timedelta(minutes=2), window="w1")])
    ledger = bypass_windows(str(proj / ".regress"), now=T0 + timedelta(minutes=10))
    assert ledger["unused"] == 1 and ledger["open"] == 0


def test_status_reports_cold_open_and_reason_rates(tmp_path, capsys, monkeypatch):
    """status：四种状态的计数、冷开比例、有原因比例；生效中的窗口单列。

    冷开率只统计「开窗时知道会话号」的窗口：这里新开的窗口要拿不到会话号才不计入
    （w1 冷、w2 热 → 50%）。会话号来自环境变量或中继——显式清掉环境里的，不靠运气
    （批248：别的用例把会话号漏在 worker 里时，这里从 50% 变成 67% 而失败）。"""
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("ZCODE_SESSION_ID", raising=False)
    m = _bypass()
    proj = _project(tmp_path)
    now = datetime.now()
    rows = ([_ev("bypass_opened", now - timedelta(hours=3), "sess-a", window="w1", minutes=10,
                 until=(now - timedelta(hours=3, minutes=-10)).isoformat(), reason="热修",
                 prior_blocks_30m=0)]
            + [_ev("bypass_used", now - timedelta(hours=3, minutes=-1), "sess-a", window="w1")]
            + _window_events("w2", opened=now - timedelta(hours=2), reason="", sid="sess-b")
            + [_ev("bypass_used", now - timedelta(hours=1), "sess-c")])
    rows[2]["prior_blocks_30m"] = 4  # w2：开窗前被拦过（rows[2] 是 w2 的开窗事件）
    _write_history(proj, rows)
    m.open_window(str(proj), 10, "验收", now=now)
    assert m.main([str(proj), "status"]) == 0
    out = capsys.readouterr().out
    assert "生效 1" in out and "已到期未还账 2" in out and "冷开 50%" in out
    assert "写了原因 67%" in out and "没有窗口记录" in out and "生效中" in out
    assert m.main([str(proj), "status", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["active"]["window"] and got["ledger"]["windows"] == 3


def test_repay_manual(tmp_path, monkeypatch):
    m = _bypass()
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-a")
    proj = _project(tmp_path)
    _write_history(proj, _window_events())
    row = m.repay(str(proj), "w1", " PR 门禁跑过 ")
    assert row["repaid_via"] == "manual"
    (event,) = [e for e in history.load_history(str(proj / ".regress"))
                if e["event"] == "bypass_repaid"]
    assert event["window"] == "w1" and event["via"] == "manual" and event["note"] == "PR 门禁跑过"
    m.repay(str(proj), "w1")  # 已确认过：不重复落事件
    assert sum(1 for e in history.load_history(str(proj / ".regress"))
               if e["event"] == "bypass_repaid") == 1
    assert bypass_windows(str(proj / ".regress"), now=T0 + timedelta(hours=1))["unpaid"] == []
    with pytest.raises(m.BypassError, match="没有窗口"):
        m.repay(str(proj), "nope")
    assert m.main([str(proj), "repay", "nope"]) == 1


def test_cli_open_refuses_second(tmp_path, capsys):
    m = _bypass()
    proj = _project(tmp_path)
    assert m.main([str(proj), "open", "10", "--reason", "热修"]) == 0
    out = capsys.readouterr().out
    assert "bypass 窗口已开" in out and "还账" in out
    assert m.main([str(proj), "open", "5"]) == 1
    assert "已有窗口在生效" in capsys.readouterr().err
    assert m.main([str(proj), "open", "999"]) == 1
    assert m.main([str(proj), "close"]) == 0
    assert "已关窗" in capsys.readouterr().out
