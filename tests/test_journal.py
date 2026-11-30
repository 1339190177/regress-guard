"""journal（公理三：考古地层）的单元测试——lib 层 + 探测器接入。"""
import sys
import os
import json
import subprocess

LIB = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts")
LIB = os.path.abspath(LIB)
sys.path.insert(0, LIB)
sys.path.insert(0, os.path.join(LIB, "lib"))

from journal import journal_append, load_journal, journal_digest  # noqa: E402

FAIL_WATCH = os.path.join(LIB, "fail_watch.py")
RISK_WATCH = os.path.join(LIB, "risk_watch.py")
PROMPT_HOOK = os.path.join(LIB, "prompt_intercept.py")


def test_batch251_kinds_are_registered(tmp_path, monkeypatch, capsys):
    """批251 的三个新 kind（边界拦截、豁免放行、重开）登记在册：写入时不打
    「未登记」提示——守卫每次拦截都埋一行，提示会把钩子的 stderr 刷满。"""
    import journal as journal_mod
    monkeypatch.setenv("REGRESS_JOURNAL", "on")
    (tmp_path / ".regress").mkdir()
    for kind in ("boundary_blocked", "boundary_exempt", "task_reopened"):
        assert journal_append(kind, start_dir=str(tmp_path), cls="x")
    assert "未登记" not in capsys.readouterr().err
    registered = journal_mod.kind_kinds(str(tmp_path))["registered"]
    assert {k: 1 for k in ("boundary_blocked", "boundary_exempt", "task_reopened")} == {
        k: registered[k] for k in ("boundary_blocked", "boundary_exempt", "task_reopened")}


def _feed(script, payload, project_dir, tmp_dir, extra_env=None):
    """喂 stdin 给 hook 脚本；项目指向 tmp project，/tmp 指向 tmp_dir。"""
    env = {**os.environ, "ZCODE_PROJECT_DIR": str(project_dir),
           "TMPDIR": str(tmp_dir), "REGRESS_JOURNAL": "on"}
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, script], input=json.dumps(payload),
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=10,
    )


# ── lib 层 ───────────────────────────────────────────────
# 注意：conftest autouse 夹具默认 REGRESS_JOURNAL=off（保护其他测试），
# 进程内用例须显式覆写为 on，才能走到真实分支


def test_append_and_load(tmp_path, monkeypatch):
    monkeypatch.setenv("REGRESS_JOURNAL", "on")
    (tmp_path / ".regress").mkdir()
    assert journal_append("tool_fail", start_dir=str(tmp_path), tool="Bash", sig="npm test")
    events = load_journal(str(tmp_path))
    assert len(events) == 1
    assert events[0]["kind"] == "tool_fail"
    assert events[0]["sig"] == "npm test"
    assert "ts" in events[0] and "session" in events[0]


def test_no_regress_dir_skips(tmp_path, monkeypatch):
    monkeypatch.setenv("REGRESS_JOURNAL", "on")
    assert not journal_append("tool_fail", start_dir=str(tmp_path))
    assert load_journal(str(tmp_path)) == []


def test_kill_switch(tmp_path, monkeypatch):
    (tmp_path / ".regress").mkdir()
    monkeypatch.setenv("REGRESS_JOURNAL", "off")
    assert not journal_append("tool_fail", start_dir=str(tmp_path))


def test_field_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("REGRESS_JOURNAL", "on")
    (tmp_path / ".regress").mkdir()
    journal_append("risk_action", start_dir=str(tmp_path), detail="x" * 5000)
    events = load_journal(str(tmp_path))
    assert len(events[0]["detail"]) == 400


def test_digest_cross_session_filter(tmp_path, monkeypatch):
    """单会话高频=噪声不进经验；跨会话 ≥2 次才是稳定经验。"""
    monkeypatch.setenv("REGRESS_JOURNAL", "on")
    (tmp_path / ".regress").mkdir()
    for sess in ("s1", "s1", "s1", "s2"):
        journal_append("tool_fail", start_dir=str(tmp_path), sig="npm install", session=sess)
    journal_append("tool_fail", start_dir=str(tmp_path), sig="unique-once", session="s9")
    digest = journal_digest(str(tmp_path))
    sigs = [d["sig"] for d in digest]
    assert "npm install" in sigs
    assert "unique-once" not in sigs
    entry = next(d for d in digest if d["sig"] == "npm install")
    assert entry["sessions"] == 2 and entry["total"] == 4


# ── 探测器接入（子进程端到端）────────────────────────────

def test_fail_watch_journals(tmp_path):
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(FAIL_WATCH, {"tool_name": "Bash", "tool_input": {"command": "npm test --json"}},
          proj, tmpdir)
    events = load_journal(str(proj))
    assert any(e["kind"] == "tool_fail" and e["sig"] == "npm test" for e in events)


def test_risk_watch_journals_risk_not_usage(tmp_path):
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(RISK_WATCH, {"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}},
          proj, tmpdir)
    _feed(RISK_WATCH, {"tool_name": "Bash", "tool_input": {"command": "ls -la"}},
          proj, tmpdir)
    events = load_journal(str(proj))
    kinds = [e["kind"] for e in events]
    assert kinds.count("risk_action") == 1  # git reset --hard
    assert "usage" not in kinds  # 普查不入地层


def test_risk_watch_journals_cron_change(tmp_path):
    """批237（评审 P1-6）：定时任务的创建 / 修改 / 删除落 cron_change——标题、
    cron 表达式、定时任务号、prompt 长度与指纹。不落 prompt 全文：宿主里这些
    prompt 带生产机地址，地层随仓库走。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    prompt = "每 30 分钟巡检生产机 47.108.225.25，禁止一切写操作"
    _feed(RISK_WATCH, {"tool_name": "CronCreate", "tool_input": {
        "title": "每30分钟巡检", "cron": "*/30 * * * *", "prompt": prompt,
        "recurring": True}}, proj, tmpdir)
    _feed(RISK_WATCH, {"tool_name": "CronUpdate", "tool_input": {
        "id": "automation-abc", "title": "改名"}}, proj, tmpdir)
    _feed(RISK_WATCH, {"tool_name": "CronList", "tool_input": {}}, proj, tmpdir)
    rows = [e for e in load_journal(str(proj)) if e["kind"] == "cron_change"]
    assert [r["tool"] for r in rows] == ["CronCreate", "CronUpdate"]
    assert rows[0]["title"] == "每30分钟巡检" and rows[0]["cron"] == "*/30 * * * *"
    assert rows[0]["prompt_chars"] == len(prompt) and len(rows[0]["prompt_sha"]) == 12
    assert rows[1]["automation"] == "automation-abc" and rows[1]["prompt_sha"] == ""
    dumped = json.dumps(rows, ensure_ascii=False)
    assert "巡检生产机" not in dumped and "47.108.225.25" not in dumped, "prompt 全文不得入地层"


def test_prompt_constraint_deduped_per_session(tmp_path):
    """批237：同会话同文本的约束只记一次（定时任务每轮提交同一份 prompt，
    此前每轮一条）；换了会话、或文本不同，照常落。只去重、不改写已落的条目。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    same = "发布到公网之前 一定要人类审查"
    other = "发布到公网之前 一定要双人审查"
    for sid, text, expected in (("sess-a", same, 1), ("sess-a", same, 1),
                                ("sess-a", other, 2), ("sess-b", same, 3)):
        _feed(PROMPT_HOOK, {"prompt": text}, proj, tmpdir, {"CLAUDE_SESSION_ID": sid})
        rows = [e for e in load_journal(str(proj)) if e["kind"] == "user_constraint"]
        assert len(rows) == expected, (sid, text, rows)


def test_prompt_constraint_no_session_no_dedupe(tmp_path):
    """会话号取不到时不做去重——宁可多记，不吞真人的红线。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    for _ in range(2):
        _feed(PROMPT_HOOK, {"prompt": "发布到公网之前 一定要人类审查"}, proj, tmpdir,
              {"CLAUDE_SESSION_ID": "", "ZCODE_SESSION_ID": ""})
    rows = [e for e in load_journal(str(proj)) if e["kind"] == "user_constraint"]
    assert len(rows) == 2


def test_prompt_excerpts_mask_addresses(tmp_path):
    """约束与纠正的摘录里 IPv4 换成占位：这些 prompt 常带生产机地址，而地层
    随仓库走。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(PROMPT_HOOK, {"prompt": "生产机 47.108.225.25 一定要人类审查后才能重启"},
          proj, tmpdir, {"CLAUDE_SESSION_ID": "s1"})
    _feed(PROMPT_HOOK, {"prompt": "你连的 10.0.0.8 不对，是另一台"}, proj, tmpdir,
          {"CLAUDE_SESSION_ID": "s1"})
    text = json.dumps(load_journal(str(proj)), ensure_ascii=False)
    assert "47.108.225.25" not in text and "10.0.0.8" not in text
    assert "生产机 <addr> 一定要人类审查" in text and "你连的 <addr> 不对" in text


def test_prompt_correction_journals(tmp_path):
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(PROMPT_HOOK, {"prompt": "你这样理解不对，方向反了"}, proj, tmpdir)
    events = load_journal(str(proj))
    assert any(e["kind"] == "user_correction" for e in events)


def test_descriptive_error_not_journaled(tmp_path):
    """“报错了”是描述不是纠正——不得入地层。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(PROMPT_HOOK, {"prompt": "我这边终端报错了，你看看日志输出报错了什么"}, proj, tmpdir)
    events = load_journal(str(proj))
    assert not any(e["kind"] == "user_correction" for e in events)


# ── v1.14：CLI add——命令层埋化石的统一出口 ──

def test_cli_add_buries_assumption_fossil(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    r = subprocess.run(
        [sys.executable, os.path.join(LIB, "lib", "journal.py"),
         str(proj), "add", "assumption_broken",
         '{"manifest_id":"R1","vid":"V5","was":"按1601推测","reality":"Ack=1","evidence":"mock --self-test"}'],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        env={**os.environ, "REGRESS_JOURNAL": "on"})
    assert r.returncode == 0, r.stderr
    assert '"ok": true' in r.stdout
    evts = [e for e in load_journal(str(proj)) if e.get("kind") == "assumption_broken"]
    assert len(evts) == 1
    assert evts[0]["vid"] == "V5" and evts[0]["reality"] == "Ack=1"


def test_cli_add_rejects_bad_json(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    r = subprocess.run(
        [sys.executable, os.path.join(LIB, "lib", "journal.py"),
         str(proj), "add", "assumption_broken", "not-json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        env={**os.environ, "REGRESS_JOURNAL": "on"})
    assert r.returncode == 2
    assert "json" in r.stderr


# ─── v1.49 顾问采纳率（B4：给裁判装评分器） ────────────────

def _adoption_proj(tmp_path, events):
    import json as _json
    proj = tmp_path / "proj"
    (proj / ".regress" / "journal").mkdir(parents=True, exist_ok=True)
    with open(proj / ".regress" / "journal" / "events.jsonl", "w",
              encoding="utf-8") as f:
        for ev in events:
            f.write(_json.dumps(ev, ensure_ascii=False) + "\n")
    return str(proj)


def test_advisor_adoption_rate(tmp_path):
    import sys as _sys
    _sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                     "hooks", "scripts", "lib"))
    from journal import advisor_adoption
    proj = _adoption_proj(tmp_path, [
        {"kind": "advisor_adoption", "adoption": "adopted"},
        {"kind": "advisor_adoption", "adoption": "adopted"},
        {"kind": "advisor_adoption", "adoption": "rejected"},
        {"kind": "task_done"},  # 无关事件不入分母
    ])
    r = advisor_adoption(proj)
    assert r["total"] == 3 and r["adopted"] == 2 and abs(r["rate"] - 0.67) < 0.01


def test_advisor_adoption_empty(tmp_path):
    import sys as _sys
    _sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                     "hooks", "scripts", "lib"))
    from journal import advisor_adoption
    proj = _adoption_proj(tmp_path, [])
    r = advisor_adoption(proj)
    assert r["total"] == 0 and r["rate"] is None


def test_valve_verb_summarises_token_ledger(tmp_path):
    """批235（评审 P1-1）：执行阀令牌账本——合计、必要与习惯性携带、按类别。
    此前令牌使用零入账：全机 41 次使用只能从 risk_watch 的化石里反推。"""
    proj = _adoption_proj(tmp_path, [
        {"kind": "valve_token_used", "session": "sess-a", "labels": ["强推覆盖远端"],
         "habitual": False, "ts": "2026-11-24T10:00:00"},
        {"kind": "valve_token_used", "session": "sess-b", "labels": [],
         "habitual": True, "ts": "2026-11-24T10:05:00"},
        {"kind": "valve_token_used", "session": "sess-b", "labels": [],
         "habitual": True, "ts": "2026-11-24T10:10:00"},
        {"kind": "valve_token_used", "session": "sess-b", "labels": ["删库 DROP/TRUNCATE"],
         "habitual": False, "ts": "2026-11-24T10:20:00"},
        {"kind": "risk_action", "session": "sess-c"},  # 不相干的化石不入账
    ])
    r = subprocess.run(
        [sys.executable, os.path.join(LIB, "lib", "journal.py"), proj, "valve"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["total"] == 4 and got["needed"] == 2 and got["habitual"] == 2
    assert got["by_label"] == {"强推覆盖远端": 1, "删库 DROP/TRUNCATE": 1}
    assert got["top_sessions"] == {"sess-b": 3, "sess-a": 1}
    assert got["first"] == "2026-11-24T10:00:00" and got["last"] == "2026-11-24T10:20:00"


def test_journal_stats_fields(tmp_path):
    """B6 测量仪器：字段齐全，空账本不炸。"""
    import sys as _sys
    _sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                     "hooks", "scripts", "lib"))
    from journal import journal_stats
    proj = _adoption_proj(tmp_path, [{"kind": "tool_fail", "sig": "x"}])
    r = journal_stats(proj)
    assert r["events"] == 1 and r["by_kind"].get("tool_fail") == 1
    assert "digest_ms" in r and "file_bytes" in r
    empty = _adoption_proj(tmp_path / "e2", [])
    r2 = journal_stats(empty)
    assert r2["events"] == 0 and r2["file_bytes"] == 0


# ─── v1.94.0（122）：pending 高水位 + ack CLI + digest 纠正聚类 ───

def _corr_proj(tmp_path, events):
    proj = tmp_path / "corr"
    (proj / ".regress" / "journal").mkdir(parents=True)
    with open(proj / ".regress" / "journal" / "events.jsonl", "w",
              encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return str(proj)


def test_pending_no_disposition_all_pending(tmp_path):
    from journal import pending_corrections
    proj = _corr_proj(tmp_path, [
        {"ts": "2026-09-24T10:00:00", "kind": "user_correction",
         "excerpt": "每一个文档你都单独审查，不对经", "session": "s1"},
        {"ts": "2026-09-24T15:04:00", "kind": "tool_fail", "sig": "x"},
    ])
    assert len(pending_corrections(proj)) == 1  # 无 ack → 全部 pending


def test_pending_high_water_clears(tmp_path):
    from journal import pending_corrections
    proj = _corr_proj(tmp_path, [
        {"ts": "2026-09-24T10:00:00", "kind": "user_correction", "excerpt": "a"},
        {"ts": "2026-09-24T11:00:00", "kind": "correction_disposition",
         "how": "advisor", "upto": "2026-09-24T11:00:00"},
    ])
    assert pending_corrections(proj) == []


def test_pending_cursor_safety(tmp_path):
    """游标安全（顾问安全变体）：ack 只清 upto 之前已展示的，之后新到的仍 pending。"""
    from journal import pending_corrections
    proj = _corr_proj(tmp_path, [
        {"ts": "2026-09-24T10:00:00", "kind": "user_correction", "excerpt": "a"},
        {"ts": "2026-09-24T10:30:00", "kind": "correction_disposition",
         "how": "advisor", "upto": "2026-09-24T10:05:00"},  # 游标只盖到 10:05
        {"ts": "2026-09-24T10:20:00", "kind": "user_correction", "excerpt": "b"},
    ])
    pend = pending_corrections(proj)
    assert len(pend) == 1 and pend[0]["excerpt"] == "b"


def test_ack_corrections_cli(tmp_path):
    proj = tmp_path / "ack"
    (proj / ".regress").mkdir(parents=True)
    r = subprocess.run(
        [sys.executable, os.path.join(LIB, "lib", "journal.py"),
         str(proj), "ack-corrections",
         '{"how":"advisor","upto":"2026-09-24T12:00:00","note":"已对质"}'],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        env={**os.environ, "REGRESS_JOURNAL": "on"})
    assert r.returncode == 0, r.stderr
    assert '"ok": true' in r.stdout and '"cleared_after"' in r.stdout
    evts = [e for e in load_journal(str(proj))
            if e.get("kind") == "correction_disposition"]
    assert len(evts) == 1 and evts[0]["upto"] == "2026-09-24T12:00:00"


def test_ack_corrections_rejects_bad_json(tmp_path):
    proj = tmp_path / "ack2"
    (proj / ".regress").mkdir(parents=True)
    r = subprocess.run(
        [sys.executable, os.path.join(LIB, "lib", "journal.py"),
         str(proj), "ack-corrections", "not-json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        env={**os.environ, "REGRESS_JOURNAL": "on"})
    assert r.returncode == 2


def test_digest_clusters_corrections_cross_session(tmp_path):
    """纠正聚类：同主题纠正跨会话 ≥2 次 = 规律候选（与 tool_fail 同场，kind 区分）。"""
    proj = _corr_proj(tmp_path, [
        {"ts": "2026-09-24T10:00:00", "kind": "user_correction",
         "excerpt": "方案方向错了，重新设计接口部分再来", "session": "s1"},
        {"ts": "2026-09-25T10:00:00", "kind": "user_correction",
         "excerpt": "方案方向错了，重新设计接口部分再来一遍", "session": "s2"},
        {"ts": "2026-09-26T10:00:00", "kind": "tool_fail", "sig": "npm test",
         "session": "s1"},
        {"ts": "2026-09-27T10:00:00", "kind": "tool_fail", "sig": "npm test",
         "session": "s3"},
    ])
    rows = journal_digest(proj)
    by_sig = {r["sig"]: r for r in rows}
    corr_sig = "correction:方案方向错了，重新设计接口部分再"
    assert corr_sig in by_sig
    assert by_sig[corr_sig]["kind"] == "user_correction"
    assert by_sig[corr_sig]["sessions"] == 2
    assert by_sig["npm test"]["kind"] == "tool_fail"


def test_prompt_constraint_journals(tmp_path):
    """硬约束埋点（122）：约束语式+方向词 → user_constraint 化石。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(PROMPT_HOOK, {"prompt": "发布到公网之前 一定要人类审查，作者是yelisheng"},
          proj, tmpdir)
    events = load_journal(str(proj))
    assert any(e["kind"] == "user_constraint" for e in events)


def test_prompt_constraint_no_direction_not_journaled(tmp_path):
    """无方向词的自述（"必须努力"）不埋——泛化防线。"""
    proj, tmpdir = tmp_path / "proj", tmp_path / "tmp"
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    _feed(PROMPT_HOOK, {"prompt": "必须努力工作才能成功"}, proj, tmpdir)
    events = load_journal(str(proj))
    assert not any(e["kind"] == "user_constraint" for e in events)


# ─── 环境优先级：ZCODE 压过 CLAUDE（run61 批183）──────────

def test_env_precedence_zcode_over_claude(tmp_path):
    """标本：会话环境带 CLAUDE_PROJECT_DIR 指真项目 + 测试覆写 ZCODE_PROJECT_DIR
    指 tmp——探针事件必须落 tmp。旧序 CLAUDE 优先时事件被吸进真项目账本
    （生产账本 12 条串位 + 六测试抖红三天的根因）。诱饵必须是合法治理项目
    （含 .regress），证明 ZCODE 赢在优先级而非路径有效性。"""
    decoy, proj, tmpdir = tmp_path / "decoy", tmp_path / "proj", tmp_path / "tmp"
    (decoy / ".regress" / "journal").mkdir(parents=True)
    (proj / ".regress").mkdir(parents=True)
    tmpdir.mkdir()
    env = {**os.environ, "ZCODE_PROJECT_DIR": str(proj),
           "CLAUDE_PROJECT_DIR": str(decoy),
           "TMPDIR": str(tmpdir), "REGRESS_JOURNAL": "on"}
    subprocess.run([sys.executable, FAIL_WATCH],
                   input=json.dumps({"tool_name": "Bash",
                                     "tool_input": {"command": "npm test --json"}}),
                   capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=10)
    assert any(e["kind"] == "tool_fail" for e in load_journal(str(proj)))
    assert not (decoy / ".regress" / "journal" / "events.jsonl").exists()


# ─── 批236：读侧实参允许直接给 .regress 目录 ────────────────

def test_read_verbs_accept_regress_dir(tmp_path):
    """读侧动词的实参以 .regress 结尾也读得到同一份地层——此前静默读成空
    （拼成 .regress/.regress/journal/…），而写侧因上溯找根照常落对位置：
    「写得进、读不出」且没有任何报错（批235 装机回放时踩到）。"""
    proj = _adoption_proj(tmp_path, [
        {"kind": "advisor_adoption", "adoption": "adopted"},
        {"kind": "valve_token_used", "labels": ["x"], "habitual": False},
    ])
    cli = os.path.join(LIB, "lib", "journal.py")

    def _run(target, verb):
        r = subprocess.run([sys.executable, cli, target, verb],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    for verb, key in (("adoption", "total"), ("valve", "total"), ("stats", "events")):
        by_root = _run(proj, verb)
        by_regress = _run(os.path.join(proj, ".regress"), verb)
        assert by_root == by_regress and by_root[key] > 0, verb


# ─── v2.8.40（批243）：kind 的形态契约 ────────────────────────────────
# 标本：真实项目的地层里出现过把「--help」和整句话当 kind 的行，读侧按 kind
# 聚合时它们各成一桶。硬拦的只有明显不是标识符的形态；未登记的照常写入并带标记。

import journal as _journal  # noqa: E402

JOURNAL_CLI = os.path.join(LIB, "lib", "journal.py")


def _jcli(proj, *args):
    env = {**os.environ, "REGRESS_JOURNAL": "on", "PYTHONUTF8": "1"}
    p = subprocess.run([sys.executable, JOURNAL_CLI, str(proj), *args],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env, timeout=15)
    return p.returncode, p.stdout, p.stderr


def _events_file(proj):
    return os.path.join(str(proj), ".regress", "journal", "events.jsonl")


def test_kind_shape_is_enforced(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    for bad in ("--help", "Task Done", "修好了", "x", "a" * 60, "9lives", "plan-approved",
                "带 空格的", "task.done"):
        rc, out, err = _jcli(proj, "add", bad, "{}")
        assert rc == 2, (bad, out, err)
        assert "拒绝写入" in err and "task_done" in err, (bad, err)   # 回显合规示例，防空转
    assert not os.path.exists(_events_file(proj)), "不合规的一个字节都不落盘"
    rc, out, err = _jcli(proj, "add", "task_done", '{"manifest_id":"R1"}')
    assert rc == 0 and '"ok": true' in out, (out, err)
    assert _journal.journal_append("also bad", manifest_id="R1") is False


def test_every_core_kind_passes_its_own_shape_gate(tmp_path):
    """登记在册的种类必须全部过得了形态门——否则校验一上线，地层就少记一类事件。"""
    assert len(_journal.CORE_KINDS) > 20
    for kind in _journal.CORE_KINDS:
        assert _journal.kind_problem(kind) == "", kind


def test_unregistered_kind_is_flagged_not_refused(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    rc, out, err = _jcli(proj, "add", "brand_new_thing", '{"manifest_id":"R1"}')
    assert rc == 0 and '"ok": true' in out, (out, err)
    assert "不在已登记" in err                       # 诞生处留痕，但不拦
    rc, out, err = _jcli(proj, "add", "task_done", '{"manifest_id":"R1"}')
    assert rc == 0 and "不在已登记" not in err
    events = load_journal(str(proj))
    assert [e["kind"] for e in events] == ["brand_new_thing", "task_done"]
    assert events[0].get("kind_unregistered") is True
    assert "kind_unregistered" not in events[1]


def test_kinds_verb_lists_registered_and_not(tmp_path, capsys):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    for kind in ("task_done", "task_done", "wild_one"):
        _jcli(proj, "add", kind, "{}")
    kinds = _journal.kind_kinds(str(proj))
    assert kinds == {"registered": {"task_done": 2}, "unregistered": {"wild_one": 1}}
    p = subprocess.run([sys.executable, JOURNAL_CLI, str(proj), "kinds"],
                       capture_output=True, text=True, encoding="utf-8",
                       env=dict(os.environ, PYTHONUTF8="1", REGRESS_JOURNAL="on"), timeout=15)
    assert "task_done ×2" in p.stdout and "野 wild_one ×1" in p.stdout
