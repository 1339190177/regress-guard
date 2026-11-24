"""人的输入通道的测试（v2.8.38 批241）。

背景标本（2026-11-24 实测）：全机 76 天推送 1718 次、人工裁决 40 条、未决 797 条；
感官终验 human_check 全机 0 次；推送正文一直在教「处理后回有用或误报」，却没有任何
东西接住这句话；门禁核验感官化石只看有没有、不看结果。

本文件钉四件事：裁决请求分层（安全类必问、形式类抽样、任何记录可事后申诉）、
回复词只认整句、过期是第四种结局、感官读数带结果且门禁认结果。
"""
import importlib.util as _ilu
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

import pending as pd

import test_fragile_gate as tfg
import test_pending as tp
import test_plan_approve as tpa

LIB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib"))
PI = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts",
                                  "prompt_intercept.py"))


def _load(path, name):
    spec = _ilu.spec_from_file_location(name, path)
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("RG_PENDING_LEDGER", str(tmp_path / "pending.jsonl"))
    return tmp_path / "pending.jsonl"


def _notify(tmp_path, ledger, sample_rate=None):
    marker = tmp_path / "sent.log"
    channels = [tp._stub_channel(tmp_path, marker) + " {title} {body}"]
    conf = {"channels": channels}
    if sample_rate is not None:
        conf["verdict_sample_rate"] = sample_rate
    proj = tp._mk_proj(tmp_path, channels)
    if sample_rate is not None:
        (proj / ".regress" / "config.json").write_text(
            json.dumps({"notify": conf}, ensure_ascii=False), encoding="utf-8")
    nt = _load(os.path.join(LIB, "notify.py"), "nt-hc")
    tp._trusted(nt, tmp_path, proj)
    return nt, proj, marker


# ── 裁决请求分层 ───────────────────────────────────────────────────

def test_safety_blocks_always_ask_for_verdict(tmp_path, ledger):
    """实质与安全类的拦截、来源不明的拦截：照旧请求裁决。"""
    nt, proj, marker = _notify(tmp_path, ledger)
    for i in range(8):
        assert nt.notify(str(proj), "blocked", "⛔ 提交被拦 R1", f"测试未通过 {i}",
                         gate_class="safety") == 1
        assert nt.notify(str(proj), "blocked", "⛔ 提交被拦 R1", f"配置损坏 {i}") == 1
    recs = pd.pending_records()
    assert len(recs) == 16 and all(r["requested"] is True for r in recs.values())
    out = marker.read_text(encoding="utf-8")
    assert out.count("有用/误报/忽略") == 16
    assert pd.stats()["pending"] == 16


def test_form_blocks_are_sampled(tmp_path, ledger):
    """形式与卫生类的拦截按比率抽样：没抽中的照常入台账、标记未请求、正文不带裁决请求。
    抽中与否由指纹决定——同一个决策点每次看都是同一个结论。"""
    nt, proj, marker = _notify(tmp_path, ledger, sample_rate=0.2)
    for i in range(150):
        assert nt.notify(str(proj), "blocked", "⛔ 提交被拦 R1",
                         f"同一命令串里既暂存又提交 {i}", gate_class="form") == 1
    recs = pd.pending_records()
    asked = [r for r in recs.values() if r["requested"] is True]
    unasked = [r for r in recs.values() if r["requested"] is False]
    assert len(asked) + len(unasked) == 150
    assert 12 <= len(asked) <= 52, f"150 条按两成抽样抽中 {len(asked)} 条"
    assert marker.read_text(encoding="utf-8").count("有用/误报/忽略") == len(asked)
    s = pd.stats()
    assert s["pending"] == len(asked) and s["unrequested"] == len(unasked)
    for key in ("a", "b"):
        assert nt._verdict_asked({"verdict_sample_rate": 0.2}, "p", "blocked", "form", key) \
            == nt._verdict_asked({"verdict_sample_rate": 0.2}, "p", "blocked", "form", key)
    # 比率是配置钮：设成一就是全问
    assert nt._verdict_asked({"verdict_sample_rate": 1.0}, "p", "blocked", "hygiene", "a") is True
    assert nt._verdict_asked({"verdict_sample_rate": 0.0}, "p", "blocked", "hygiene", "a") is False
    assert nt._verdict_asked({}, "p", "plan_approval", "", "a") is True


def test_appeal_works_for_unrequested_records(ledger):
    """没被请求的记录，人带号回「误报」照样回流，并计入误报率——事后申诉通道。"""
    pd.add("proj", "blocked", "被拦 1", requested=False)
    pd.add("proj", "blocked", "被拦 2", requested=False)
    assert pd.resolve(1, "fp", via="reply")
    s = pd.stats()
    assert s["appealed"] == 1 and s["unrequested_open"] == 1
    assert s["fp_rate"] == 1.0 and s["fp_decided"] == 1


# ── 回复词回流 ─────────────────────────────────────────────────────

def _run_hook(proj, text, ledger, journal="off"):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE_", "ZCODE_", "RG_", "REGRESS_"))}
    env.update({"CLAUDE_PROJECT_DIR": str(proj), "CLAUDE_SESSION_ID": "sess-hc",
                "TMPDIR": str(proj.parent), "PYTHONUTF8": "1",
                "RG_PENDING_LEDGER": str(ledger),
                "RG_MACHINE_NOTIFY": str(proj.parent / "no-machine-conf.json"),
                "REGRESS_JOURNAL": journal})
    return subprocess.run([sys.executable, PI], input=json.dumps({"prompt": text}),
                          capture_output=True, text=True, encoding="utf-8", env=env,
                          timeout=60)


def _resolves():
    return pd._load()[1]


def test_verdict_reply_resolves_pending(tmp_path, ledger):
    """只回「误报 #2」：第二条被回流，带 reply 标记，会话收到写明结的是哪一条的回执。"""
    proj = tmp_path / "proj"
    proj.mkdir()
    pd.add("proj", "blocked", "被拦 1", requested=True)
    pd.add("proj", "blocked", "被拦 2", requested=True)
    p = _run_hook(proj, "误报 #2", ledger)
    assert p.returncode == 0, p.stderr
    assert "裁决已回流：待决#2 → 误报" in p.stdout and "被拦 2" in p.stdout
    assert 2 in _resolves() and _resolves()[2]["via"] == "reply"
    assert 1 not in _resolves()
    # 结过的再回一次：不动，如实说
    p = _run_hook(proj, "有用 #2", ledger)
    assert "已经结过" in p.stdout and _resolves()[2]["outcome"] == "fp"


def test_verdict_word_inside_sentence_is_not_a_verdict(tmp_path, ledger):
    """句中的「有用」「误报」不是裁决——整句匹配才算。"""
    proj = tmp_path / "proj"
    proj.mkdir()
    pd.add("proj", "blocked", "被拦 1", requested=True)
    for text in ("这个提示很有用，以后都这样", "误报太多了吧，能不能少一点", "忽略那个文件"):
        p = _run_hook(proj, text, ledger)
        assert p.returncode == 0 and "裁决已回流" not in p.stdout, text
    assert _resolves() == {}
    for n in range(2, 8):
        pd.add("proj", "blocked", f"被拦 {n}", requested=True)
    # 带号的结那一条（号在前、号在后、带冒号都认）；不带号的结最近一条被请求的
    for text in ("待决#1 有用", "#2：忽略", "有用", "误报。", "忽略了吧", "误报 #3"):
        p = _run_hook(proj, text, ledger)
        assert "裁决已回流" in p.stdout, (text, p.stdout, p.stderr)
    assert sorted(_resolves()) == [1, 2, 3, 5, 6, 7]


def test_verdict_without_id_uses_short_ttl(tmp_path, ledger):
    """不带号只结最近一条被请求的，且必须还在 30 分钟内；隔久了提示带号并列出最近几条。"""
    proj = tmp_path / "proj"
    proj.mkdir()
    stale = (datetime.now() - timedelta(minutes=31)).isoformat(timespec="seconds")
    with open(ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": 1, "ts": stale, "project": "proj", "event": "blocked",
                            "title": "很早的一条", "requested": True}) + "\n")
    p = _run_hook(proj, "误报", ledger)
    assert "没有带待决号" in p.stdout and "#1" in p.stdout and _resolves() == {}
    pd.add("proj", "blocked", "刚推的一条", requested=True)
    p = _run_hook(proj, "误报", ledger)
    assert "裁决已回流：待决#2" in p.stdout and 2 in _resolves()


def test_verdict_reply_needs_existing_record(tmp_path, ledger):
    proj = tmp_path / "proj"
    proj.mkdir()
    p = _run_hook(proj, "有用 #99", ledger)
    assert "不存在" in p.stdout and _resolves() == {}


# ── 过期、区间、审计、盲区 ─────────────────────────────────────────

def _seed(pid, days, requested, project="proj"):
    ts = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rec = {"id": pid, "ts": ts, "project": project, "event": "blocked", "title": f"t{pid}"}
    if requested is not None:
        rec["requested"] = requested
    with open(pd._path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def test_expire_is_a_fourth_outcome(ledger):
    """被请求超过 30 天没人裁：记为过期——不进有用也不进误报。"""
    _seed(1, 40, True)
    _seed(2, 3, True)
    assert pd.expire() == [1]
    s = pd.stats()
    assert s["expired"] == 1 and s["pending"] == 1
    assert s["fp_decided"] == 0 and s["fp_rate"] is None
    assert pd.expire() == [], "过期不重复"


def test_expire_leaves_legacy_alone(ledger):
    """旧口径的存量没有请求标记：不带开关不动（全机 797 条存量不能一次全过期）。"""
    _seed(1, 90, None)
    assert pd.expire() == []
    s = pd.stats()
    assert s["legacy_pending"] == 1 and s["pending"] == 0 and s["expired"] == 0
    assert pd.expire(include_legacy=True) == [1]
    assert pd._load()[1][1]["via"] == "expire-legacy"


def test_fp_rate_has_interval_and_excludes_unasked(ledger):
    """40 条裁决 0 误报：95% 上界约 7%——不给区间会被读成「零」。
    未请求的、自动回流的都不进分母。"""
    for i in range(1, 41):
        pd.add("proj", "blocked", f"被拦 {i}", requested=True)
        pd.resolve(i, "useful")
    for i in range(41, 61):
        pd.add("proj", "blocked", f"未请求 {i}", requested=False)
    pd.add("proj", "plan_approval", "待批准 R1", ref="R1")
    pd.resolve_by_ref("R1", "useful")      # 清单过门禁的自动回流，不是人的读数
    s = pd.stats()
    lo, hi = s["fp_interval"]
    assert s["fp_rate"] == 0.0 and s["fp_decided"] == 40
    assert lo == 0.0 and 0.05 < hi < 0.12
    assert s["unrequested"] == 20 and s["auto_resolved"] == 1
    assert s["resolved"]["useful"] == 40


def test_audit_is_reproducible_within_a_week(ledger):
    """审计动词按周为种子：同一周挑出的是同一批，只挑未请求的。"""
    for i in range(1, 31):
        pd.add("proj", "blocked", f"未请求 {i}", requested=False)
    pd.add("proj", "blocked", "被请求 31", requested=True)
    t0 = datetime(2026, 11, 24, 10, 0, 0)
    a = [e["id"] for e in pd.audit(k=5, now=t0)]
    b = [e["id"] for e in pd.audit(k=5, now=t0 + timedelta(hours=5))]
    assert a == b and len(a) == 5 and 31 not in a
    assert a == sorted(a)


def test_blind_spot_sentinel(ledger):
    """未请求的很多、申诉为零：读数提示盲区；有过一次申诉就不再是零反馈。"""
    for i in range(25):
        pd.add("proj", "blocked", f"未请求 {i}", requested=False)
    assert pd.stats()["blind_spot"] is True
    pd.resolve(3, "fp", via="reply")
    assert pd.stats()["blind_spot"] is False


def test_fixture_junk_is_recognized_and_purge_is_explicit(ledger, capsys):
    """held-out 场景泄漏进来的记录不是人欠的账：读数单列、清单不列；批量结掉是显式命令。
    判据要窄——本机就有一个真实项目目录叫 h3，它的拦截标题带 REGRESS- 清单号。"""
    _seed(1, 5, None)
    _seed(2, 5, None, project="h3")     # 同名真实项目：不许误伤
    with open(pd._path(), "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": 1, "ts": "x", "project": "h8", "event": "blocked",
                            "title": "【h8】⛔ 提交被拦 R1"}) + "\n")
        f.write(json.dumps({"id": 2, "ts": "x", "project": "h3", "event": "blocked",
                            "title": "【h3】⛔ 提交被拦 REGRESS-2026-009"}) + "\n")
        f.write(json.dumps({"id": 3, "ts": "x", "project": "h1", "event": "blocked",
                            "title": "【h1】⛔ 提交被拦 "}) + "\n")
    s = pd.stats()
    assert s["fixture_junk"] == 2 and s["legacy_pending"] == 1
    assert pd.main(["list", "--pending"]) == 0
    out = capsys.readouterr().out
    assert "REGRESS-2026-009" in out and "提交被拦 R1" not in out
    assert pd.main(["stats"]) == 0
    assert "测试垃圾" in capsys.readouterr().out
    assert _resolves() == {}, "读数不替人改账"
    assert pd.purge_fixtures() == [1, 3]
    assert 2 not in _resolves(), "同名真实项目的记录不许被结掉"
    assert pd.stats()["fixture_junk"] == 0 and pd.stats()["legacy_pending"] == 1
    assert pd.purge_fixtures() == []


def test_heldout_scenarios_never_notify(tmp_path, monkeypatch):
    """提交门禁是在钩子的洁净环境里调用 held-out 脚本的——那里没有任何隔离变量。
    此前环境原样继承：每提交一次触及 hooks 的变更，就向真实企业微信推 7 条、
    往真实待决台账写 7 条（发送台账累计 746 条）。隔离写在场景运行器自己身上。"""
    spec = _ilu.spec_from_file_location(
        "hg-hc", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "scripts", "heldout_gate.py"))
    hg = _ilu.module_from_spec(spec)
    spec.loader.exec_module(hg)
    for key in ("RG_NO_NOTIFY", "RG_PENDING_LEDGER", "RG_SEND_LEDGER", "RG_MACHINE_NOTIFY"):
        monkeypatch.delenv(key, raising=False)      # 模拟钩子的洁净环境
    env = hg._scenario_env("/fake/h8", {"RG_TEST_ONLY": "1"})
    assert env["RG_NO_NOTIFY"] == "1" and env["RG_TEST_ONLY"] == "1"
    assert env["CLAUDE_PROJECT_DIR"] == "/fake/h8"
    assert "CLAUDE_SESSION_ID" not in env
    assert env["RG_MACHINE_NOTIFY"] != os.path.expanduser("~/.zcode/regress-notify.json")
    # 端到端：在没有隔离变量的环境里跑完整束，台账一个字节都不多
    ledger = tmp_path / "real-ish.jsonl"
    monkeypatch.setenv("RG_PENDING_LEDGER", str(ledger))   # 仅用于观测：代表「真实台账」
    monkeypatch.delenv("RG_NO_NOTIFY", raising=False)
    monkeypatch.setenv("RG_MACHINE_NOTIFY", str(tmp_path / "no-conf.json"))
    (tmp_path / ".regress").mkdir()                       # 首跑要把基线冻在这里
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["heldout_gate.py"])     # argparse 不许读到 pytest 的参数
    assert hg.main() == 0
    assert not ledger.exists() or ledger.read_text(encoding="utf-8") == ""


# ── 感官终验 ───────────────────────────────────────────────────────

_SENSORY_MANIFEST = """---
id: REGRESS-2026-900
requirement: 感官终验入口
status: in-progress
tier: S
rollback: git revert
planned_changes: []
actual_changes: []
fragile_points:
- id: V3
  kind: sensory
  description: 对讲声音清晰无断续
  verify: human_check:V3
  status: open
---
"""

def test_sensory_reply_journals_human_check(tmp_path, ledger):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    (proj / ".regress" / "manifests" / "R900.md").write_text(_SENSORY_MANIFEST, encoding="utf-8")
    p = _run_hook(proj, "V3 通过", ledger, journal="on")
    assert p.returncode == 0, p.stderr
    assert "感官终验已入档" in p.stdout and "通过" in p.stdout
    p = _run_hook(proj, "不通过 v3", ledger, journal="on")
    assert "不通过" in p.stdout and "不要把这条脆弱点标 locked" in p.stdout
    events = [json.loads(ln) for ln in
              (proj / ".regress" / "journal" / "events.jsonl").read_text(
                  encoding="utf-8").splitlines()]
    checks = [e for e in events if e.get("kind") == "human_check"]
    assert [(e["vid"], e["result"]) for e in checks] == [("V3", "pass"), ("V3", "fail")]
    assert all(e["manifest_id"] == "REGRESS-2026-900" for e in checks)
    p = _run_hook(proj, "V7 通过", ledger, journal="on")
    assert "没有找到" in p.stdout


def test_gate_rejects_failed_human_check(tmp_path):
    """人回「不通过」也是一条读数，不是一张通行证；缺结果字段的行也不默认通过。"""
    fossils = ('{"kind":"human_check","manifest_id":"REGRESS-2026-001","vid":"V1","result":"fail"}',
               '{"kind":"human_check","manifest_id":"REGRESS-2026-001","vid":"V1"}',
               '{"kind":"human_check","manifest_id":"REGRESS-2026-001","vid":"V1","result":"pass"}')
    for n, fossil in enumerate(fossils):
        case = tmp_path / f"case-{n}"
        case.mkdir()
        # 不通过的两例用严格项目（复验失败必须拦）；通过的一例沿用既有用例的非严格项目
        # （严格项目在没有测试运行器时会先被另一条规则拦下，测不到这一支）
        proj = tfg.make_project(case, tfg.FPS_SENSORY_LOCKED, strict=(n < 2))
        tfg._write_fossil(proj, [fossil])
        code, err = tfg.run_guard(proj)
        if n < 2:
            assert code == 2, (fossil, err)
            assert "复验失败" in err and "human_check" in err
        else:
            assert code == 0, err


# ── 临行只认枚举内的无异议 ─────────────────────────────────────────

def _review(proj, verdict):
    subprocess.run(
        [sys.executable, os.path.join(LIB, "journal.py"), str(proj), "add",
         "plan_advisor_review",
         json.dumps({"manifest_id": "R1", "verdict": verdict, "summary": "x"})],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        env={**os.environ, "REGRESS_JOURNAL": "on"})


def test_provisional_requires_enumerated_no_objection(tmp_path):
    for n, verdict in enumerate(("objection", "unavailable", "无异议", "NO_DIRECTIONAL_OBJECTION")):
        proj = tpa.make_proj(tmp_path / f"case-{n}")
        _review(proj, verdict)
        r = tpa.run_approve(proj, "--provisional", "--advisor", "预审", journal="on")
        assert r.returncode == 1, (verdict, r.stdout, r.stderr)
        assert "临行被拒" in r.stderr and verdict.lower() in r.stderr.lower()
        assert "status: planning" in (proj / ".regress" / "manifests" / "R1.md").read_text(
            encoding="utf-8")
    proj = tpa.make_proj(tmp_path / "case-ok")
    _review(proj, "no_objection")
    r = tpa.run_approve(proj, "--provisional", "--advisor", "预审", journal="on")
    assert r.returncode == 0, r.stderr


def test_legacy_rows_do_not_break(ledger, tmp_path, monkeypatch, capsys):
    """旧台账行没有请求标记、旧地层行 verdict 是自由文本：读数不崩，各归各桶。"""
    _seed(1, 1, None)
    _seed(2, 1, False)
    s = pd.stats()
    assert s["legacy_pending"] == 1 and s["unrequested"] == 1 and s["pending"] == 0
    assert pd.main(["list", "--pending"]) == 0
    assert pd.main(["stats"]) == 0 and "旧口径存量未决 1 条" in capsys.readouterr().out
    assert pd.main(["audit"]) == 0 and pd.main(["expire"]) == 0
    proj = tpa.make_proj(tmp_path / "legacy")
    _review(proj, "方向清晰，无需新裁")
    import plan_approve as pa
    assert pa._advisor_verdict("R1", str(proj / ".regress" / "manifests")) == "方向清晰，无需新裁"
    assert pa._advisor_verdict("R-none", str(proj / ".regress" / "manifests")) == ""
