"""信号账本的测试（v2.8.35 批238）：提示计数账本 + history 的读数动词。

背景标本（2026-11-24 实测）：本机自仓 285 次拦截里形式与卫生类占 77%，而此前
没有任何一个读数能说出这句话；入口提示 4 条需求 4 次全触发，却拿不出基率。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

LIB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib"))
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import history  # noqa: E402
import signal_ledger as sl  # noqa: E402
from gate_registry import UNREGISTERED  # noqa: E402

HIST_CLI = os.path.join(LIB, "history.py")
PI = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts",
                                  "prompt_intercept.py"))


def _today(delta=0):
    return (datetime.now() + timedelta(days=delta)).strftime("%Y-%m-%d")


def _run_hook(proj, text, tmp, session="sess-ledger-test"):
    """经子进程跑真实的入口钩子——与宿主经 launcher 调用只差一层 node 包装。"""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE_", "ZCODE_", "RG_", "REGRESS_"))}
    env["CLAUDE_PROJECT_DIR"] = str(proj)
    env["CLAUDE_SESSION_ID"] = session
    env["TMPDIR"] = str(tmp)
    env["PYTHONUTF8"] = "1"      # 子进程按 UTF-8 输出，父进程按 UTF-8 解码
    return subprocess.run([sys.executable, PI], input=json.dumps({"prompt": text}),
                          capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=60)


# ── 入口钩子记账 ───────────────────────────────────────────────────

def test_prompt_hook_records_hint_counters(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    (tmp_path / "tmp").mkdir()
    p = _run_hook(proj, "把所有按钮都改成蓝色，可能好看点", tmp_path / "tmp")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert "需求含模糊词" in out["additionalContext"]
    ledger = sl.load(str(proj / ".regress"))
    day = ledger["days"][_today()]
    assert day["prompts"] == {"short": 1, "long": 0}
    assert day["hints"]["ambig"]["would"] == [1, 0]
    assert day["hints"]["ambig"]["shown"] == [1, 0]     # 展示=真的返回给了会话


def test_ledger_stores_counts_not_text(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    sl.record_prompt(str(rd), ["ambig"], "把生产机 10.1.2.3 的密码改成 abc")
    raw = (rd / sl.LEDGER_NAME).read_text(encoding="utf-8")
    assert "ambig" in raw
    for needle in ("生产机", "10.1.2.3", "密码", "abc"):
        assert needle not in raw


def test_long_prompt_goes_to_long_stratum(tmp_path):
    """定时任务模板动辄两千字——不分层会把人工输入的基率摊薄。"""
    assert sl.stratum_of("x" * 599) == "short"
    assert sl.stratum_of("x" * 600) == "long"
    rd = tmp_path / ".regress"
    rd.mkdir()
    sl.record_prompt(str(rd), ["ambig"], "长" * 700)
    assert sl.load(str(rd))["days"][_today()]["prompts"] == {"short": 0, "long": 1}


def test_prompt_without_hints_still_counts(tmp_path):
    """没有提示也要记——否则「这条提示多久响一次」没有分母。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    assert sl.record_prompt(str(rd), [], "帮我把登录页的按钮改成蓝色") is True
    assert sl.load(str(rd))["days"][_today()]["prompts"]["short"] == 1


def test_hook_without_regress_writes_nothing(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (tmp_path / "tmp").mkdir()
    p = _run_hook(proj, "把所有按钮都改成蓝色，可能好看点", tmp_path / "tmp")
    assert p.returncode == 0
    assert "需求含模糊词" in p.stdout
    assert not list(tmp_path.rglob(sl.LEDGER_NAME))


def test_ledger_never_breaks_the_hook(tmp_path):
    """账本损坏：钩子照常输出提醒，并把账本恢复成可读。"""
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    (proj / ".regress" / sl.LEDGER_NAME).write_text("{这不是合法的 JSON", encoding="utf-8")
    (tmp_path / "tmp").mkdir()
    p = _run_hook(proj, "把所有按钮都改成蓝色，可能好看点", tmp_path / "tmp")
    assert p.returncode == 0, p.stderr
    assert "需求含模糊词" in p.stdout
    assert sl.load(str(proj / ".regress"))["days"][_today()]["prompts"]["short"] == 1


def test_load_treats_missing_and_corrupt_as_empty(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    assert sl.load(str(rd)) == sl.new_ledger()
    (rd / sl.LEDGER_NAME).write_text("[1, 2", encoding="utf-8")
    assert sl.load(str(rd)) == sl.new_ledger()
    (rd / sl.LEDGER_NAME).write_text('{"schema_version": 1, "days": "不是字典"}', encoding="utf-8")
    assert sl.load(str(rd)) == sl.new_ledger()


def test_lock_timeout_drops_silently(tmp_path, monkeypatch):
    """取锁超时就丢弃这一次计数——计数是增强，不许拖住入口。"""
    monkeypatch.setattr(sl, "LOCK_WAIT_S", 0.05)
    rd = tmp_path / ".regress"
    rd.mkdir()
    with sl._bounded_lock(sl.ledger_path(str(rd))):
        started = datetime.now()
        assert sl.record_prompt(str(rd), ["ambig"], "x") is False
    assert (datetime.now() - started).total_seconds() < 2


def test_concurrent_writers_serialize(tmp_path):
    """多个钩子进程同时记账：一次都不丢。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import signal_ledger as s; "
            "print(s.record_prompt(sys.argv[2], ['ambig'], 'x'))")
    utf8_env = dict(os.environ, PYTHONUTF8="1")
    procs = [subprocess.Popen([sys.executable, "-c", code, LIB, str(rd)],
                              stdout=subprocess.PIPE, text=True, encoding="utf-8",
                              env=utf8_env) for _ in range(8)]
    outs = [p.communicate(timeout=60)[0].strip() for p in procs]
    assert outs == ["True"] * 8, outs
    assert sl.load(str(rd))["days"][_today()]["prompts"]["short"] == 8


def test_rates_window_and_prune(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    ledger = sl.new_ledger()
    ledger["days"] = {
        _today(0): {"prompts": {"short": 10, "long": 2},
                    "hints": {"ambig": {"would": [9, 2], "shown": [9, 2]}}},
        _today(-10): {"prompts": {"short": 10, "long": 0},
                      "hints": {"ambig": {"would": [1, 0], "shown": [1, 0]}}},
        _today(-100): {"prompts": {"short": 100, "long": 0},
                       "hints": {"ambig": {"would": [100, 0], "shown": [100, 0]}}},
        "不是日期": {"prompts": {"short": 999, "long": 0}, "hints": {}},
    }
    (rd / sl.LEDGER_NAME).write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    r = sl.rates(str(rd), days=30)
    assert r["days_covered"] == 2
    assert r["prompts"] == {"short": 20, "long": 2}
    assert r["hints"]["ambig"]["short"]["would_rate"] == pytest.approx(0.5)
    assert r["hints"]["ambig"]["long"]["would_rate"] == pytest.approx(1.0)
    # 再记一次：90 天外的桶与坏键被清掉
    sl.record_prompt(str(rd), [], "x")
    kept = set(sl.load(str(rd))["days"])
    assert _today(-100) not in kept and "不是日期" not in kept
    assert _today(-10) in kept


def test_rates_zero_denominator_is_none(tmp_path):
    """没有样本不伪造成 0% 或 100%。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    r = sl.rates(str(rd))
    assert r["hints"] == {}
    ledger = sl.new_ledger()
    ledger["days"] = {_today(0): {"prompts": {"short": 0, "long": 0},
                                  "hints": {"ambig": {"would": [0, 0], "shown": [0, 0]}}}}
    (rd / sl.LEDGER_NAME).write_text(json.dumps(ledger), encoding="utf-8")
    assert sl.rates(str(rd))["hints"]["ambig"]["short"]["would_rate"] is None


# ── history 读数动词 ───────────────────────────────────────────────

def _hist(rd, rows):
    """往 history.jsonl 追加事件行： (event, manifest_id, ts=可选, 其余字段)。"""
    with open(os.path.join(rd, "history.jsonl"), "a", encoding="utf-8") as f:
        for event, mid, *rest in rows:
            kw = dict(rest[0]) if rest else {}
            ts = kw.pop("ts", "2026-11-01T10:00:00")
            f.write(json.dumps({"timestamp": ts, "event": event,
                                "manifest_id": mid, **kw}, ensure_ascii=False) + "\n")


def test_signals_reports_gates_and_hints(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _hist(str(rd), [
        ("commit_blocked", "R1", {"reason": "test_failed"}),
        ("commit_blocked", "R1", {"reason": "test_failed"}),
        ("commit_blocked", "R2", {"reason": "compound_stage_commit"}),
        ("commit_blocked", "", {"reason": "ghost_rule"}),
        ("commit_passed", "R2"), ("commit_passed", "R3"), ("commit_passed", "R4"),
    ])
    sl.record_prompt(str(rd), ["ambig", UNREGISTERED], "短输入")
    g = history.gate_signals(str(rd))
    assert g["commits"] == 7
    rows = {r["id"]: r for r in g["gates"]}
    assert rows["test_failed"]["fires"] == 2
    assert rows["test_failed"]["base_rate"] == pytest.approx(2 / 7)
    assert rows["test_failed"]["status"] == "firing"
    assert rows["test_failed"]["first"] == "2026-11-01T10:00:00"
    assert rows["scan_missing"]["fires"] == 0
    assert rows["scan_missing"]["status"] == "zero-fire"
    assert rows["ghost_rule"]["registered"] is False
    assert rows["ghost_rule"]["klass"] == "unknown"
    assert g["blocks_by_class"] == {"safety": 2, "form": 1, "unknown": 1}
    h = history.hint_signals(str(rd))
    assert h["prompts"]["short"] == 1
    assert h["hints"]["ambig"]["short"]["would"] == 1
    text = history.format_signals(str(rd))
    assert "未登记的拦截原因：ghost_rule" in text
    assert "[ambig]" in text


def test_base_rate_denominator_ignores_non_gate_events(tmp_path):
    """提交观测、纠正提醒、脆弱点复验是旁路事件，不是「门禁评估了一次提交」。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    _hist(str(rd), [("commit_observed", "", {"note": "outofband"})] * 5
          + [("correction_unreviewed", "R1")] * 3
          + [("note", "R1", {"note": "x"})] * 2
          + [("fragile_verify", "R1", {"ok": True})] * 4
          + [("commit_passed", "R1"), ("commit_passed", "R2"),
             ("commit_blocked", "R3", {"reason": "test_failed"})])
    g = history.gate_signals(str(rd))
    assert g["commits"] == 3
    assert {r["id"]: r["base_rate"] for r in g["gates"]}["test_failed"] == pytest.approx(1 / 3)


def test_retire_candidate_needs_span_and_class(tmp_path):
    """零火的形式类规则：观测窗过了退役期才是候选；safety 永远不是。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    _hist(str(rd), [("commit_passed", "R1", {"ts": "2026-01-01T00:00:00"}),
                    ("commit_passed", "R2", {"ts": "2026-08-01T00:00:00"})])
    g = history.gate_signals(str(rd))
    assert g["span_days"] >= 180
    rows = {r["id"]: r for r in g["gates"]}
    assert rows["scan_missing"]["retire_candidate"] is True
    assert rows["deps_vulnerable"]["retire_candidate"] is False
    # 观测窗很短：零火只是「还没来得及响」，不是候选
    rd2 = tmp_path / "fresh"
    rd2.mkdir()
    _hist(str(rd2), [("commit_passed", "R1",
                      {"ts": datetime.now().isoformat(timespec="seconds")})])
    fresh = {r["id"]: r for r in history.gate_signals(str(rd2))["gates"]}
    assert fresh["scan_missing"]["retire_candidate"] is False
    assert fresh["scan_missing"]["status"] == "zero-fire"


def test_friction_splits_by_class(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _hist(str(rd), [
        ("commit_passed", "M1"),
        ("commit_blocked", "M2", {"reason": "compound_stage_commit"}),
        ("commit_blocked", "M2", {"reason": "untracked_files"}),
        ("commit_passed", "M2"),
        ("commit_blocked", "M3", {"reason": "test_failed"}),      # 没走到放行，不进分布
        ("commit_blocked", "", {"reason": "docgate_missing"}),    # 无清单归属，只进类别计数
    ])
    f = history.friction(str(rd))
    assert f["manifests_passed"] == 2
    assert f["dist"] == {"0": 1, "1": 0, "2": 1, "3": 0, "4": 0, "5": 0}
    assert f["first_pass_rate"] == pytest.approx(0.5)
    assert f["blocks_before_first_pass"] == 2
    assert f["by_class"] == {"form": 2, "hygiene": 1, "safety": 1}
    assert f["class_share"]["form"] == pytest.approx(0.5)
    assert f["class_share"]["safety"] == pytest.approx(0.25)
    text = history.format_friction(str(rd))
    assert "零拦截首过率：50%" in text
    assert "safety 1（25%）" in text


def test_friction_empty_is_honest(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    f = history.friction(str(rd))
    assert f["manifests_passed"] == 0
    assert f["first_pass_rate"] is None
    assert f["class_share"] == {}
    assert "缺（零样本）" in history.format_friction(str(rd))


def test_cli_accepts_project_root(tmp_path):
    """读侧动词只认 .regress 目录的事只写在调用惯例里——传项目根此前报
    「注册表缺失/损坏」。现在两种传法结果一致，缺失与损坏分开报。"""
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    _hist(str(proj / ".regress"), [("commit_blocked", "R1", {"reason": "test_failed"}),
                                   ("commit_passed", "R1")])

    def cli(*args):
        return subprocess.run([sys.executable, HIST_CLI, *args], capture_output=True,
                              text=True, encoding="utf-8",
                              env=dict(os.environ, PYTHONUTF8="1"), timeout=60).stdout

    assert cli(str(proj), "signals") == cli(str(proj / ".regress"), "signals")
    assert cli(str(proj), "friction") == cli(str(proj / ".regress"), "friction")
    missing = cli(str(proj), "features")
    assert "注册表缺失" in missing and "损坏" not in missing
    (proj / ".regress" / "feature-registry.json").write_text("{坏的", encoding="utf-8")
    corrupt = cli(str(proj), "features")
    assert "注册表损坏" in corrupt
    registry = cli(str(proj), "gates")
    assert "[safety] test_failed" in registry and "本项目开火 1 次" in registry


# ── 衰减律的入口侧：提示静音与恢复（v2.8.36 批239）────────────────────

def _seed(rd, short_prompts, would, muted=None):
    """铺一天账本：短输入 n 条，ambig 命中 k 次。"""
    ledger = sl.new_ledger()
    ledger["days"] = {_today(0): {"prompts": {"short": short_prompts, "long": 0},
                                  "hints": {"ambig": {"would": [would, 0], "shown": [would, 0]}}}}
    if muted:
        ledger["muted"] = muted
    (rd / sl.LEDGER_NAME).write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")


def _signals(rd, **cfg):
    (rd / "config.json").write_text(json.dumps({"signals": cfg}), encoding="utf-8")


def test_wilson_is_honest_about_small_samples():
    """4 条命中 4 条，下界只有 0.51——不是「十拿九稳」。"""
    lo, hi = sl.wilson(4, 4)
    assert 0.5 < lo < 0.56 and hi == 1.0
    lo, hi = sl.wilson(110, 120)
    assert lo > 0.8 and lo < hi <= 1.0
    assert sl.wilson(0, 0) == (None, None)


def test_noisy_hint_is_muted(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 120, 110)
    muted, transitions = sl.decay_step(str(rd), ["ambig"])
    assert muted == {"ambig"}
    assert [t["kind"] for t in transitions] == ["signal_demoted"]
    assert transitions[0]["mode"] == "on" and transitions[0]["n"] == 120
    assert sl.load(str(rd))["muted"] == {"ambig": _today()}


def test_small_sample_is_not_judged(tmp_path):
    """样本不足维持现状——常响到 100% 也不判，账本攒够数再说。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 4, 4)
    assert sl.decay_step(str(rd), ["ambig"]) == (set(), [])
    assert sl.load(str(rd))["muted"] == {}


def test_muted_hint_revives_below_low(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 150, 30, muted={"ambig": _today(-3)})
    muted, transitions = sl.decay_step(str(rd), ["ambig"])
    assert muted == set()
    assert [t["kind"] for t in transitions] == ["signal_revived"]
    assert "ambig" not in sl.load(str(rd))["muted"]


def test_hysteresis_band_keeps_state(tmp_path):
    """命中率落在上下限之间（52/120：下界约 0.43、上界约 0.60）：没静音的不新判，
    已静音的不恢复——一个阈值会让提示在边界上反复开关。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 120, 52)
    assert sl.decay_step(str(rd), ["ambig"]) == (set(), [])
    _seed(rd, 120, 52, muted={"ambig": _today(-1)})
    muted, transitions = sl.decay_step(str(rd), ["ambig"])
    assert muted == {"ambig"} and transitions == []


def test_pinned_hint_never_muted(tmp_path):
    """安全网式的提示常响也得响；配置只能加钉，不能减钉。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    ledger = sl.new_ledger()
    ledger["days"] = {_today(0): {"prompts": {"short": 120, "long": 0},
                                  "hints": {"heavy_task": {"would": [120, 0], "shown": [120, 0]}}}}
    (rd / sl.LEDGER_NAME).write_text(json.dumps(ledger), encoding="utf-8")
    assert sl.decay_step(str(rd), ["heavy_task"]) == (set(), [])


def test_always_show_pin_unmutes_stale_entry(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 120, 110, muted={"ambig": _today(-1)})
    _signals(rd, always_show=["ambig"])
    assert sl.decay_step(str(rd), ["ambig"]) == (set(), [])
    assert "ambig" not in sl.load(str(rd))["muted"], "后来被钉住的提示不该留在静音名单里"


def test_shadow_mode_marks_but_never_mutes(tmp_path):
    """影子模式只记变化不静音；同一个提示每天最多记一次。"""
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 120, 110)
    _signals(rd, hint_decay="shadow")
    muted, transitions = sl.decay_step(str(rd), ["ambig"])
    assert muted == set()
    assert [t["kind"] for t in transitions] == ["signal_demoted"]
    assert transitions[0]["mode"] == "shadow"
    assert sl.decay_step(str(rd), ["ambig"]) == (set(), [])
    assert sl.load(str(rd))["muted"] == {}


def test_hint_decay_kill_switch(tmp_path):
    rd = tmp_path / ".regress"
    rd.mkdir()
    _seed(rd, 120, 110, muted={"ambig": _today(-1)})
    _signals(rd, hint_decay="on", decay="off")
    assert sl.decay_step(str(rd), ["ambig"]) == (set(), [])


def test_hook_applies_muting_end_to_end(tmp_path):
    """已装的入口钩子在噪声提示静音后：那一行不返回给会话，其余提示照常；
    被静音的提示命中照记、展示不记。"""
    proj = tmp_path / "proj"
    rd = proj / ".regress"
    rd.mkdir(parents=True)
    (tmp_path / "tmp").mkdir()
    _seed(rd, 120, 110)
    p = _run_hook(proj, "把所有按钮都改成蓝色，可能好看点", tmp_path / "tmp")
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert "需求含模糊词" not in out and "检测到变更需求" in out
    day = sl.load(str(rd))["days"][_today()]
    assert day["hints"]["ambig"] == {"would": [111, 0], "shown": [110, 0]}
    assert day["hints"]["change_request"]["shown"] == [1, 0]
