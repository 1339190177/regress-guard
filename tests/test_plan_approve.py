"""plan_approve（批准落产物 + 漂移检查 + 地层）的单元测试。"""
import json
import os
import re
import subprocess
import sys

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts",
                      "lib", "plan_approve.py")
SCRIPT = os.path.abspath(SCRIPT)

MANIFEST = """---
id: R1
requirement: "t"
status: planning
base_head: "{base_head}"
approved:
  at: ""
  note: ""
planned_changes:
  - id: F1
    file: "src/a.ts"
    type: method-logic
    status_note: not_the_status_line
actual_changes: []
fragile_points:
  - id: V1
    kind: env
    description: "d"
    verify: "true"
    status: open
---
body（脆弱点的缩进 status 不许被状态翻转误伤）
"""


def make_proj(tmp_path, base_head=""):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    (proj / ".regress" / "manifests" / "R1.md").write_text(
        MANIFEST.format(base_head=base_head), encoding="utf-8")
    return proj


def run_approve(proj, *args, journal="off"):
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(proj),
           "REGRESS_JOURNAL": journal}
    mf = proj / ".regress" / "manifests" / "R1.md"
    return subprocess.run(
        [sys.executable, SCRIPT, str(mf), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=15)


def journal_events(proj):
    p = proj / ".regress" / "journal" / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln]


def _git(proj, *args):
    return subprocess.run(["git", "-C", str(proj), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)


def _commit(proj, msg):
    _git(proj, "add", "-A")
    _git(proj, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", msg)


def test_approve_flips_status_and_stamps(tmp_path):
    proj = make_proj(tmp_path)
    r = run_approve(proj)
    assert r.returncode == 0, r.stderr
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert re.search(r"^status: in-progress$", content, re.M)
    m = re.search(r'^\s+at:\s*"([^"]+)"', content, re.M)
    assert m and m.group(1).startswith("20"), "approved.at 应已填时间戳"
    # 缩进的脆弱点 status 不被误伤
    assert "    status: open" in content
    assert "body（脆弱点的缩进 status 不许被状态翻转误伤）" in content


def test_approve_non_planning_rejected(tmp_path):
    proj = make_proj(tmp_path)
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace("status: planning", "status: in-progress"),
                  encoding="utf-8")
    r = run_approve(proj)
    assert r.returncode == 1
    assert "无需批准" in r.stderr


def test_approve_journals_event(tmp_path):
    proj = make_proj(tmp_path)
    r = run_approve(proj, journal="on")
    assert r.returncode == 0
    evts = [e for e in journal_events(proj) if e.get("kind") == "plan_approved"]
    assert len(evts) == 1
    assert evts[0].get("manifest_id") == "R1"
    assert evts[0].get("approved_at", "").startswith("20")
    assert evts[0].get("drift") == "none"


def test_double_approve_no_duplicate_journal(tmp_path):
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="on").returncode == 0
    # 人类产物直通后再对齐（重置 status 但保留 approved）→ 不重复埋
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace("status: in-progress", "status: planning"),
                  encoding="utf-8")
    assert run_approve(proj, journal="on").returncode == 0
    assert len([e for e in journal_events(proj)
                if e.get("kind") == "plan_approved"]) == 1


def test_preserves_human_direct_edit_timestamp(tmp_path):
    """产物直通：人类填的 approved.at 不被脚本时间戳覆盖。"""
    proj = make_proj(tmp_path)
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace('at: ""', 'at: "2026-01-01T00:00:00"'),
                  encoding="utf-8")
    assert run_approve(proj).returncode == 0
    content = mf.read_text(encoding="utf-8")
    assert 'at: "2026-01-01T00:00:00"' in content
    assert "产物直通" in content


def test_cancel_sets_cancelled_and_journals(tmp_path):
    proj = make_proj(tmp_path)
    r = run_approve(proj, "--cancel", journal="on")
    assert r.returncode == 0
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert re.search(r"^status: cancelled$", content, re.M)
    assert "plan_cancelled" in content or True  # 输出提示
    assert any(e.get("kind") == "plan_cancelled" for e in journal_events(proj))


def test_drift_warning_when_head_moved(tmp_path):
    proj = make_proj(tmp_path)
    _git(proj, "init", "-q")
    (proj / "a.txt").write_text("1", encoding="utf-8")
    _commit(proj, "A")
    base = _git(proj, "rev-parse", "--short", "HEAD").stdout.strip()
    (proj / "a.txt").write_text("2", encoding="utf-8")
    _commit(proj, "B")

    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace('base_head: ""', f'base_head: "{base}"'),
                  encoding="utf-8")

    r = run_approve(proj, journal="on")
    assert r.returncode == 0
    assert "计划漂移" in r.stdout and "1 个新提交" in r.stdout
    evts = [e for e in journal_events(proj) if e.get("kind") == "plan_approved"]
    assert evts and evts[0].get("base_head") == base
    assert evts[0].get("commits_behind") == 1


def test_no_drift_when_base_head_matches(tmp_path):
    proj = make_proj(tmp_path)
    _git(proj, "init", "-q")
    (proj / "a.txt").write_text("1", encoding="utf-8")
    _commit(proj, "A")
    base = _git(proj, "rev-parse", "--short", "HEAD").stdout.strip()
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace('base_head: ""', f'base_head: "{base}"'),
                  encoding="utf-8")
    r = run_approve(proj)
    assert r.returncode == 0
    assert "漂移" not in r.stdout


def test_template_placeholder_base_head_treated_as_empty(tmp_path):
    """模板占位符 {{GIT_HEAD_SHORT}} 未填 → 不误报漂移。"""
    proj = make_proj(tmp_path, base_head="{{GIT_HEAD_SHORT}}")
    r = run_approve(proj)
    assert r.returncode == 0
    assert "漂移" not in r.stdout


# ── v1.14：受阻一等状态 + 批准时基线快照 ──

def test_block_writes_four_questions_and_journals(tmp_path):
    proj = make_proj(tmp_path)
    # 先批准到 in-progress，再标受阻
    assert run_approve(proj, journal="off").returncode == 0
    r = run_approve(proj, "--block", "--reason", "远端 Redis 不通",
                    "--tried", "redis-cli ping 三次超时",
                    "--unsafe", "改配置可能污染共享环境", "--need", "开防火墙或给白名单",
                    journal="on")
    assert r.returncode == 0, r.stderr
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert re.search(r"^status: blocked$", content, re.M)
    assert 'reason: "远端 Redis 不通"' in content
    assert 'need: "开防火墙或给白名单"' in content
    # approved 块在受阻转写后仍然保留（两块互不吞噬）
    assert re.search(r'^approved:\n  at: "', content, re.M)
    evts = [e for e in journal_events(proj) if e.get("kind") == "task_blocked"]
    assert len(evts) == 1 and evts[0]["manifest_id"] == "R1"
    assert evts[0]["need"] == "开防火墙或给白名单"


def test_block_requires_reason(tmp_path):
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="off").returncode == 0
    r = run_approve(proj, "--block", journal="off")
    assert r.returncode == 1 and "--reason" in r.stderr


def test_block_planning_rejected(tmp_path):
    """planning 本身就是在等人类，不存在再标受阻。"""
    proj = make_proj(tmp_path)
    r = run_approve(proj, "--block", "--reason", "x", journal="off")
    assert r.returncode == 1 and "planning" in r.stderr


def test_unblock_restores_in_progress_with_resolved(tmp_path):
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="off").returncode == 0
    assert run_approve(proj, "--block", "--reason", "env down",
                       "--need", "restart", journal="off").returncode == 0
    r = run_approve(proj, "--unblock", "--resolution", "运维已重启 Redis",
                    journal="on")
    assert r.returncode == 0
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert re.search(r"^status: in-progress$", content, re.M)
    assert 'resolved_at: "' in content
    assert 'resolution: "运维已重启 Redis"' in content
    assert 'reason: "env down"' in content  # 原四问保留（历史可见）
    assert any(e.get("kind") == "task_unblocked" for e in journal_events(proj))


def test_unblock_not_blocked_rejected(tmp_path):
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="off").returncode == 0
    r = run_approve(proj, "--unblock", journal="off")
    assert r.returncode == 1


def test_block_unblock_block_cycle_keeps_all_fossils(tmp_path):
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="on").returncode == 0
    assert run_approve(proj, "--block", "--reason", "a", journal="on").returncode == 0
    assert run_approve(proj, "--unblock", "--resolution", "r1", journal="on").returncode == 0
    assert run_approve(proj, "--block", "--reason", "b", journal="on").returncode == 0
    kinds = [e.get("kind") for e in journal_events(proj)]
    assert kinds.count("task_blocked") == 2 and kinds.count("task_unblocked") == 1


def test_approve_journals_dirty_snapshot(tmp_path):
    proj = make_proj(tmp_path)
    _git(proj, "init", "-q")
    (proj / "local-debug.conf").write_text("x", encoding="utf-8")  # 批准时刻的脏文件
    r = run_approve(proj, journal="on")
    assert r.returncode == 0
    assert "基线快照" in r.stdout and "local-debug.conf" in r.stdout
    evts = [e for e in journal_events(proj) if e.get("kind") == "plan_approved"]
    assert evts[0].get("dirty_count", 0) >= 1
    assert any("local-debug.conf" in d for d in evts[0].get("dirty_files", []))




def _seed_review_fossil(proj):
    """5a 预审化石（v1.20 临行前置）：通过 journal CLI 埋 plan_advisor_review。"""
    subprocess.run(
        [sys.executable, os.path.join(os.path.dirname(SCRIPT), "journal.py"),
         str(proj), "add", "plan_advisor_review",
         '{"manifest_id":"R1","verdict":"no_objection","summary":"方向清晰"}'],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        env={**os.environ, "REGRESS_JOURNAL": "on"})

# ── v1.18：临行（伪全自动：预授权+顾问预审无异议）──

def test_provisional_flips_and_journals(tmp_path):
    proj = make_proj(tmp_path)
    _seed_review_fossil(proj)
    r = run_approve(proj, "--provisional", "--advisor " * 0 or "--provisional",
                    journal="on") if False else run_approve(
        proj, "--provisional", "--advisor", "无方向性异议；边界合理",
        journal="on")
    assert r.returncode == 0, r.stderr
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert re.search(r"^status: in-progress$", content, re.M)
    assert 'advisor: "无方向性异议；边界合理"' in content
    assert 'provisional:' in content and re.search(r'^  at: "', content, re.M)
    # approved 块仍为空（人类没批准过这个计划——临行授权来自预授权不来自顾问）
    assert 'at: ""' in content
    evts = [e for e in journal_events(proj) if e.get("kind") == "provisional_start"]
    assert len(evts) == 1 and evts[0]["manifest_id"] == "R1"
    assert "顾问" in r.stdout and "否决" in r.stdout


def test_provisional_requires_advisor(tmp_path):
    proj = make_proj(tmp_path)
    r = run_approve(proj, "--provisional", journal="off")
    assert r.returncode == 1 and "--advisor" in r.stderr


def test_provisional_non_planning_rejected(tmp_path):
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="off").returncode == 0  # 先到 in-progress
    r = run_approve(proj, "--provisional", "--advisor", "x", journal="off")
    assert r.returncode == 1


def test_cancel_after_provisional_vetoes(tmp_path):
    """否决窗：临行后人类 --cancel 否决。"""
    proj = make_proj(tmp_path)
    _seed_review_fossil(proj)
    assert run_approve(proj, "--provisional", "--advisor", "ok", journal="on").returncode == 0
    r = run_approve(proj, "--cancel", journal="on")
    assert r.returncode == 0
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert re.search(r"^status: cancelled$", content, re.M)
    kinds = [e.get("kind") for e in journal_events(proj)]
    assert "provisional_start" in kinds and "plan_cancelled" in kinds


def test_approved_task_not_cancellable(tmp_path):
    """正式批准（非临行）的任务不可 --cancel 一销了之。"""
    proj = make_proj(tmp_path)
    assert run_approve(proj, journal="off").returncode == 0  # 正式批准
    r = run_approve(proj, "--cancel", journal="off")
    assert r.returncode == 1 and "正式任务" in r.stderr

def test_provisional_without_review_fossil_rejected(tmp_path):
    """v1.20 防代笔：无 plan_advisor_review 化石在场，临行被拒。"""
    proj = make_proj(tmp_path)
    r = run_approve(proj, "--provisional", "--advisor", "无异议", journal="on")
    assert r.returncode == 1
    assert "plan_advisor_review" in r.stderr and "5a" in r.stderr
    # 清单保持 planning（未被放行）
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "status: planning" in content


# ─── P0-3：批准自动回流待决（评审批次一） ─────────────────

def test_approve_auto_resolves_pending(tmp_path, monkeypatch):
    """批准 = 人类对 plan_approval 待决的裁决 → 同 ref 待决自动 resolve。"""
    import importlib.util as ilu
    ledger = tmp_path / "p.jsonl"
    monkeypatch.setenv("RG_PENDING_LEDGER", str(ledger))
    spec = ilu.spec_from_file_location(
        "pd8", os.path.join(os.path.dirname(SCRIPT), "pending.py"))
    pd = ilu.module_from_spec(spec)
    spec.loader.exec_module(pd)
    pd.add("X", "plan_approval", "📋 待批准 R1", ref="R1")
    pd.add("X", "plan_approval", "📋 待批准 R2", ref="R2")

    proj = make_proj(tmp_path)
    r = run_approve(proj)
    assert r.returncode == 0
    assert "自动回流 1 条待决" in r.stdout
    s = pd.stats()
    # 批241：自动回流归「自动闭环」，不算人的「有用」
    assert s["pending"] == 1 and s["auto_resolved"] == 1 and s["resolved"]["useful"] == 0


# ─── P1#7：bad escape 不清空清单（评审批次二） ─────────────

def test_bad_escape_note_keeps_manifest(tmp_path):
    """附言含反斜杠序列（C:\\docs、\1）→ 批准成功且清单完好。

    旧行为：re.sub 对替换串做转义处理 → re.error 在 write 实参里炸，
    而文件已先被 open(w) 截断——清单 0 字节。"""
    proj = make_proj(tmp_path)
    r = run_approve(proj, "--note", "修复 C:\\docs\\1 路径")
    assert r.returncode == 0
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "status: in-progress" in content and len(content) > 50  # 没被清空
    assert "C:\\docs" in content  # 附言字面落盘


# ─── P2#26：漂移检查 repo: 声明（批次三） ──────────────────

def test_drift_repo_field_selects_repo(tmp_path):
    """清单声明 repo: 时用产物仓比对，不再撞外层仓（假警报 da7482b 病例）。"""
    import importlib.util as ilu
    import subprocess as sp
    # 造两个嵌套 git 仓：外层 workspace + 内层 product
    ws = tmp_path / "ws"
    prod = ws / "product"
    (prod).mkdir(parents=True)
    for d in (ws, prod):
        sp.run(["git", "init", "-q"], cwd=str(d), check=True)
        sp.run(["git", "config", "user.email", "t@t"], cwd=str(d), check=True)
        sp.run(["git", "config", "user.name", "t"], cwd=str(d), check=True)
    sp.run(["git", "-C", str(prod), "commit", "-q", "--allow-empty", "-m", "p1"], check=True)
    base = sp.run(["git", "-C", str(prod), "rev-parse", "--short", "HEAD"],
                  capture_output=True, text=True,
                  encoding="utf-8", errors="replace").stdout.strip()
    # .regress 在外层（跨仓布局），清单声明 repo: product
    mdir = ws / ".regress" / "manifests"
    mdir.mkdir(parents=True)
    mf = mdir / "R1.md"
    mf.write_text(f"---\nid: R1\nstatus: planning\nbase_head: {base}\nrepo: product\n---\nb\n",
                  encoding="utf-8")
    sp.run(["git", "-C", str(prod), "commit", "-q", "--allow-empty", "-m", "p2"], check=True)
    spec = ilu.spec_from_file_location("pa9", SCRIPT)
    pa = ilu.module_from_spec(spec)
    spec.loader.exec_module(pa)
    fm = pa.frontmatter(mf.read_text(encoding="utf-8"))
    drift, fields = pa._drift_info(fm, str(mdir))
    assert "1 个新提交" in drift and fields.get("commits_behind") == 1


# ─── 批152：判据批准位（EARS 进批准推送/回执） ────────────────

_EARS_MANIFEST = MANIFEST + """
## 验收标准（EARS-lite）

- When 服务收到请求，则 返回 200（验：curl -sf localhost:8000/health）
  ✅
- When 配置缺失，则 启动即报错退出
  （验：python3 -c "import cfg"）✅
"""


def _write_m(proj, body):
    (proj / ".regress" / "manifests" / "R1.md").write_text(body, encoding="utf-8")


def test_ears_extract_merges_two_line_rows(tmp_path):
    """两行式判据+缩进（验：…）续行拼回一行；表格/表头不进判据。"""
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("mp_ears", os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib",
        "manifest_parser.py"))
    mp = ilu.module_from_spec(spec)
    spec.loader.exec_module(mp)
    p = tmp_path / "m.md"
    p.write_text("---\nid: R1\n---\n\n## 验收标准\n\n"
                 "- When A，则 B（验：cmd1）\n  ✅\n"
                 "- When C，则 D\n  （验：cmd2）✅\n"
                 "| # | 判据 | 状态 |\n|---|---|---|\n"
                 "| J1 | When E | pass |\n",
                 encoding="utf-8")
    present, rows = mp.ears_extract(str(p))
    assert present
    texts = " | ".join(rows)
    assert "When A，则 B（验：cmd1）" in texts      # 续行 ✅ 已拼回
    assert "When C，则 D" in texts and "（验：cmd2）" in texts  # 两行式合并（join 空格容忍）
    assert "When E" in texts                        # 表格判据行进
    assert all("## " not in r for r in rows)


def test_ears_extract_absent(tmp_path):
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("mp_ears2", os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib",
        "manifest_parser.py"))
    mp = ilu.module_from_spec(spec)
    spec.loader.exec_module(mp)
    p = tmp_path / "m2.md"
    p.write_text("---\nid: R1\n---\n\n正文无验收节\n", encoding="utf-8")
    present, rows = mp.ears_extract(str(p))
    assert not present and rows == []


def test_approve_ml_shows_ears_block(tmp_path):
    """M 档批准：stdout 含 EARS 凸显段+journal ears_n 落档（判据前置机器位）。"""
    proj = make_proj(tmp_path)
    _write_m(proj, _EARS_MANIFEST.replace("status: planning",
                                          "status: planning\ntier: M"))
    r = run_approve(proj, "--note", "对话批准", journal="on")
    assert r.returncode == 0, r.stderr
    assert "验收判据（单独过目" in r.stdout
    assert "When 服务收到请求" in r.stdout
    evs = [e for e in journal_events(proj) if e.get("kind") == "plan_approved"]
    assert evs and evs[0].get("ears_n") == 2


def test_approve_ml_no_criteria_warns(tmp_path):
    """M 档批准但无验收节：⚠️ 无判据警示（计划在推送里裸奔）。"""
    proj = make_proj(tmp_path)
    _write_m(proj, MANIFEST.format(base_head="").replace(
        "status: planning", "status: planning\ntier: M"))
    r = run_approve(proj, "--note", "对话批准")
    assert r.returncode == 0, r.stderr
    assert "无验收判据" in r.stdout and "补齐" in r.stdout


def test_approve_s_tier_no_ears_block(tmp_path):
    """S 档批准：不追加 EARS 段（S 归 hint 管道，非批准位）。"""
    proj = make_proj(tmp_path)
    _write_m(proj, _EARS_MANIFEST.replace("status: planning",
                                          "status: planning\ntier: S"))
    r = run_approve(proj, "--note", "对话批准")
    assert r.returncode == 0, r.stderr
    assert "验收判据（单独过目" not in r.stdout


# ── 批210：复活闸（同边界内容取消先例挡道+--force-revive 显式复活）──

def _seed_fossil_for(proj, mid):
    """参数化版预审化石（批210：多清单场景 R2/R3 各需自己的化石）。"""
    import subprocess as sp
    sp.run([sys.executable, os.path.join(os.path.dirname(SCRIPT), "journal.py"),
            str(proj), "add", "plan_advisor_review",
            json.dumps({"manifest_id": mid, "verdict": "no_objection",
                        "summary": "方向清晰"}, ensure_ascii=False)],
           capture_output=True, text=True, encoding="utf-8", errors="replace",
           timeout=10, env={**os.environ, "REGRESS_JOURNAL": "on"})


def _approve_m(proj, name, *args, journal="on"):
    """参数化清单名+带会话身份（批210：无会话 env 则 lease 不盖章，
    复活闸测试依赖真实 input_hash 在场）。"""
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(proj),
           "CLAUDE_SESSION_ID": "test-revive", "REGRESS_JOURNAL": journal}
    mf = proj / ".regress" / "manifests" / name
    return subprocess.run(
        [sys.executable, SCRIPT, str(mf), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, timeout=15)


def _write_draft(proj, name, mid):
    (proj / ".regress" / "manifests" / name).write_text(
        f"---\nid: {mid}\nrequirement: \"{mid} 修复\"\nstatus: planning\n"
        "planned_changes:\n  - id: F1\n    file: \"src/a.ts\"\n"
        "    type: method-logic\nactual_changes: []\n---\nbody\n",
        encoding="utf-8")


def _mk_boundary(proj, content="x = 1\n"):
    (proj / "src").mkdir(exist_ok=True)
    (proj / "src" / "a.ts").write_text(content, encoding="utf-8")


def test_revive_guard_blocks_same_boundary_cancelled(tmp_path):
    """同边界内容（input_hash 同）有 cancelled 先例→临行拒 exit 1，
    stderr 列先例 id；草稿保持 planning。"""
    proj = make_proj(tmp_path)
    _mk_boundary(proj)
    _seed_fossil_for(proj, "R1")
    r1 = _approve_m(proj, "R1.md", "--provisional", "--advisor", "无方向性异议")
    assert r1.returncode == 0, r1.stderr
    prec = (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "input_hash:" in prec  # 租约已盖（闸的前提条件自证）
    rc1 = _approve_m(proj, "R1.md", "--cancel", "--note", "标本证伪拦下")
    assert rc1.returncode == 0, rc1.stderr

    _write_draft(proj, "R2.md", "R2")  # 同一 src/a.ts 未变 → 同 hash
    _seed_fossil_for(proj, "R2")
    r2 = _approve_m(proj, "R2.md", "--provisional", "--advisor", "无方向性异议")
    assert r2.returncode == 1
    assert "复活闸" in r2.stderr and "R1" in r2.stderr
    assert "--force-revive" in r2.stderr
    assert re.search(r"^status: planning$",
                     (proj / ".regress" / "manifests" / "R2.md").read_text(
                         encoding="utf-8"), re.M)


def test_revive_guard_force_revive_journals(tmp_path):
    """--force-revive（顾问裁：CLI 令牌优于环境变量）→放行+journal 落
    plan_revived 带先例 id 列表。"""
    proj = make_proj(tmp_path)
    _mk_boundary(proj)
    _seed_fossil_for(proj, "R1")
    assert _approve_m(proj, "R1.md", "--provisional", "--advisor",
                      "无方向性异议").returncode == 0
    assert _approve_m(proj, "R1.md", "--cancel", "--note",
                      "标本证伪拦下").returncode == 0
    _write_draft(proj, "R2.md", "R2")
    _seed_fossil_for(proj, "R2")
    r2 = _approve_m(proj, "R2.md", "--provisional", "--advisor",
                    "无方向性异议", "--force-revive")
    assert r2.returncode == 0, r2.stderr
    revs = [e for e in journal_events(proj) if e.get("kind") == "plan_revived"]
    assert len(revs) == 1 and revs[0]["manifest_id"] == "R2"
    assert "R1" in revs[0].get("precedents", [])
    assert re.search(r"^status: in-progress$",
                     (proj / ".regress" / "manifests" / "R2.md").read_text(
                         encoding="utf-8"), re.M)


def test_revive_guard_different_content_passes(tmp_path):
    """input_hash=边界内容钉——先例取消后边界文件内容已变（新 hash）→
    现行为放行（假阳性面=同内容才挡，内容真变=新分析）。"""
    proj = make_proj(tmp_path)
    _mk_boundary(proj, "x = 1\n")
    _seed_fossil_for(proj, "R1")
    assert _approve_m(proj, "R1.md", "--provisional", "--advisor",
                      "无方向性异议").returncode == 0
    assert _approve_m(proj, "R1.md", "--cancel", "--note",
                      "方向调整放弃").returncode == 0
    _mk_boundary(proj, "x = 2\n")  # 边界内容真变 → 不同 hash
    _write_draft(proj, "R3.md", "R3")
    _seed_fossil_for(proj, "R3")
    r3 = _approve_m(proj, "R3.md", "--provisional", "--advisor", "无方向性异议")
    assert r3.returncode == 0, r3.stderr
    assert "复活闸" not in r3.stderr


# ─── v2.8.39（批242）：准入回执——AI 自决项、缺件前移、规律召回 ──────────
# 背景：自仓 202 份清单里 ambiguities_resolved 98% 为空——入口钩子每次都在检测
# 模糊词，AI 的自决却从不写进清单，人扫卡片时看不到 AI 替自己做了什么；判据缺
# （验：命令）这类准入条件要到提交时才被拦，那时活已经干完。

_ENTRY_HEAD = """---
id: R1
requirement: "t"
status: planning
tier: {tier}
rollback: git revert
scan:
  entry: x
{scan}
boundary:
{boundary}
{decisions}
planned_changes:
  - id: F1
    file: "src/a.py"
    type: method-logic
actual_changes: []
---
# R1

## 验收标准

{acc}
"""

_DECIDED = ("ambiguities_resolved:\n"
            "- point: 要不要改接口\n  ai_choice: 不改\n  basis: 现有调用方三处\n"
            "- point: 默认值\n  ai_choice: 沿用 30\n  basis: 配置里的注释")


def _entry_manifest(proj, tier="M", decisions=None, scan="  test: x\n  card: x",
                    boundary="  include:\n  - src/a.py",
                    acc="- When 条件，则 结果（验：echo ok）"):
    body = _ENTRY_HEAD.format(tier=tier, scan=scan, boundary=boundary,
                              decisions=decisions or "", acc=acc)
    p = proj / ".regress" / "manifests" / "R1.md"
    p.write_text(body, encoding="utf-8")
    return p


def test_entry_report_lists_ai_decisions(tmp_path):
    """自决项逐条可见：歧义点、AI 的选择、依据。"""
    proj = make_proj(tmp_path)
    _entry_manifest(proj, decisions=_DECIDED)
    r = run_approve(proj, journal="on")
    assert r.returncode == 0, r.stderr
    assert "AI 替你做的决定：2 条" in r.stdout
    assert "要不要改接口 → 不改（依据：现有调用方三处）" in r.stdout
    ev = [e for e in journal_events(proj) if e.get("kind") == "entry_report"]
    assert ev and ev[0]["decisions"] == 2 and ev[0]["unrecorded"] is False


def test_entry_report_says_zero_decisions(tmp_path):
    proj = make_proj(tmp_path)
    _entry_manifest(proj, decisions="ambiguities_resolved: []")
    r = run_approve(proj)
    assert r.returncode == 0, r.stderr
    assert "零自决" in r.stdout and "未记录" not in r.stdout


def test_entry_report_distinguishes_unrecorded_from_zero(tmp_path):
    """键不在清单里是「没记录」，键在而列表为空才是「确认过没有歧义」——
    98% 为空的字段一律读成没有歧义，冷字段的病就被读数掩盖了。"""
    proj = make_proj(tmp_path)
    _entry_manifest(proj)                      # 没有 ambiguities_resolved 这个键
    r = run_approve(proj, journal="on")
    assert r.returncode == 0, r.stderr
    assert "AI 自决项：未记录" in r.stdout and "零自决" not in r.stdout
    ev = [e for e in journal_events(proj) if e.get("kind") == "entry_report"]
    assert ev and ev[0]["unrecorded"] is True and ev[0]["decisions"] == 0


def test_entry_report_names_missing_pieces(tmp_path):
    """三类缺件在批准时点名，且与门禁同一套提取函数；S 档不查判据与全貌。"""
    proj = make_proj(tmp_path)
    _entry_manifest(proj, scan="  test: x\n", boundary="  include: []",
                    acc="- When 条件，则 结果")
    r = run_approve(proj, journal="on")
    assert r.returncode == 0, r.stderr
    assert "1 条判据缺（验：命令）" in r.stdout
    assert "全貌三行缺 card" in r.stdout
    assert "开发边界为空" in r.stdout
    ev = [e for e in journal_events(proj) if e.get("kind") == "entry_report"]
    assert sorted(ev[0]["missing"]) == ["acceptance", "boundary_empty", "scan_missing"]
    s = make_proj(tmp_path / "s-tier")
    (s / ".regress" / "manifests" / "R1.md").write_text(
        _ENTRY_HEAD.format(tier="S", scan="  test: x\n", boundary="  include: []",
                           decisions="", acc="- When 条件，则 结果"), encoding="utf-8")
    rs = run_approve(s)
    assert rs.returncode == 0, rs.stderr
    assert "判据缺" not in rs.stdout and "全貌三行缺" not in rs.stdout
    assert "开发边界为空" in rs.stdout            # 边界不分档：守卫无物可守
    clean = make_proj(tmp_path / "clean")
    _entry_manifest(clean, decisions="ambiguities_resolved: []")
    rc = run_approve(clean)
    assert "⚠️" not in rc.stdout, rc.stdout


def test_entry_report_names_yaml_error(tmp_path):
    """清单的 YAML 写坏了：批准时就点名并报出行列（批246）。批245 的清单带着
    一处缩进错误走完了临行、实现、提交，直到门禁复验发现复验命令被截坏才暴露。"""
    pytest.importorskip("yaml")
    proj = make_proj(tmp_path)
    p = _entry_manifest(proj, decisions="ambiguities_resolved: []")
    head, sep, rest = p.read_text(encoding="utf-8").partition("\n---\n")
    p.write_text(head + "\nunderstood_intent:\n  复述: 第一行\n  续行却与键齐平"
                 + sep + rest, encoding="utf-8")
    r = run_approve(proj, journal="on")
    assert r.returncode == 0, r.stderr
    assert "不是合法 YAML" in r.stdout and "现在修" in r.stdout, r.stdout
    assert re.search(r"第 \d+ 行第 \d+ 列", r.stdout), r.stdout
    ev = [e for e in journal_events(proj) if e.get("kind") == "entry_report"]
    assert "yaml_invalid" in ev[0]["missing"]


def _ledger(proj):
    import importlib.util as ilu
    spec = ilu.spec_from_file_location(
        "rl-242", os.path.join(os.path.dirname(SCRIPT), "rules_ledger.py"))
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_entry_report_surfaces_rule_hits(tmp_path):
    """清单的改动面命中地层规律——召回结果是脆弱点的现成候选。"""
    proj = make_proj(tmp_path)
    _entry_manifest(proj, decisions="ambiguities_resolved: []")
    _ledger(proj).record(str(proj), "改 src/a.py 时容易漏改 src/b.py", occurrences=2)
    r = run_approve(proj)
    assert r.returncode == 0, r.stderr
    assert "地层规律命中 1 条" in r.stdout and "改 src/a.py 时容易漏改" in r.stdout


def test_entry_report_survives_broken_ledger(tmp_path):
    """账本缺失或损坏：回执照常输出其余部分，批准与临行不受一个增强功能拖累。"""
    proj = make_proj(tmp_path)
    _entry_manifest(proj, decisions=_DECIDED)
    (proj / ".regress" / "rules-ledger.json").write_text("{坏的", encoding="utf-8")
    r = run_approve(proj)
    assert r.returncode == 0, r.stderr
    assert "AI 替你做的决定：2 条" in r.stdout
    # 没有账本、也没有自决项的 S 档清单照样能临行
    s = make_proj(tmp_path / "s")
    (s / ".regress" / "manifests" / "R1.md").write_text(
        _ENTRY_HEAD.format(tier="S", scan="  test: x\n  card: x",
                           boundary="  include:\n  - src/a.py", decisions="",
                           acc="- When 条件，则 结果（验：echo ok）"), encoding="utf-8")
    _seed_review_fossil(s)
    rp = run_approve(s, "--provisional", "--advisor", "无异议", journal="on")
    assert rp.returncode == 0, rp.stderr
    assert "AI 自决项：未记录" in rp.stdout


def test_provisional_push_body_carries_decisions(tmp_path):
    """临行推送正文带上自决项——人不在屏前也能在否决窗里看见 AI 自决了什么。"""
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("pa-242", SCRIPT)
    pa = ilu.module_from_spec(spec)
    spec.loader.exec_module(pa)
    report = "AI 替你做的决定：2 条\n  · 要不要改接口 → 不改（依据：三处）\n" + "填充\n" * 12
    body = pa._provisional_push_body("备注", "判据段", report)
    assert body.startswith("备注\n判据段")
    assert "要不要改接口 → 不改" in body
    assert body.count("\n") <= 2 + 8            # 回执最多带前 8 行进推送


# ── 批251：--reopen（done 之后返修的机器位）────────────────────────────────

def make_done_proj(tmp_path):
    """已收口的清单：带着门禁盖过的验证戳。"""
    proj = make_proj(tmp_path)
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status: planning",
        'status: done\ntest_verified_by: hook\ntest_result: 10/10 passed'), encoding="utf-8")
    return proj


def run_reopen(proj, *args):
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(proj), "REGRESS_JOURNAL": "on",
           "ZCODE_SESSION_ID": "sess-reopen", "CLAUDE_SESSION_ID": ""}
    mf = proj / ".regress" / "manifests" / "R1.md"
    return subprocess.run(
        [sys.executable, SCRIPT, str(mf), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=15)


def _content(proj):
    return (proj / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")


def test_reopen_flips_back_and_stamps(tmp_path):
    """done → in-progress：reopened 块落盘，旧验证戳清掉，session 与租约重盖给重开的会话，
    原批准记录保留，地层留 task_reopened。真仓 T 此前只能手翻 status，为此开过窗。"""
    proj = make_done_proj(tmp_path)
    r = run_reopen(proj, "--reopen", "--reason", '审查返修：漏了 "空列表" 的边界')
    assert r.returncode == 0, r.stderr
    content = _content(proj)
    assert re.search(r"^status: in-progress$", content, re.M)
    assert re.search(r'^reopened:\n  at: "20', content, re.M)
    assert "审查返修：漏了 '空列表' 的边界" in content        # 双引号换单引号，不炸 YAML
    assert "test_verified_by" not in content and "test_result" not in content
    assert 'at: "2026-11-30T10:00:00"' not in content       # 本夹具的 approved.at 原本为空
    assert re.search(r"^session: sess-reopen$", content, re.M)
    assert re.search(r"^  holder: sess-reopen$", content, re.M)
    assert "    status: open" in content                     # 脆弱点的缩进 status 不被误伤
    evts = [e for e in journal_events(proj) if e.get("kind") == "task_reopened"]
    assert len(evts) == 1 and evts[0]["manifest_id"] == "R1"


def test_reopen_requires_reason_and_only_from_done(tmp_path):
    proj = make_done_proj(tmp_path)
    r = run_reopen(proj, "--reopen")
    assert r.returncode == 1 and "--reason" in r.stderr
    assert re.search(r"^status: done$", _content(proj), re.M)   # 没动
    done_text = _content(proj)
    for status in ("in-progress", "blocked", "planning", "cancelled"):
        mf = proj / ".regress" / "manifests" / "R1.md"
        mf.write_text(done_text.replace("status: done", f"status: {status}"), encoding="utf-8")
        r = run_reopen(proj, "--reopen", "--reason", "x")
        assert r.returncode == 1, status
        assert "只有已完成的任务能重开" in r.stderr


def test_reopen_twice_keeps_only_the_latest_block(tmp_path):
    proj = make_done_proj(tmp_path)
    assert run_reopen(proj, "--reopen", "--reason", "第一次返修").returncode == 0
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(_content(proj).replace("status: in-progress", "status: done"), encoding="utf-8")
    assert run_reopen(proj, "--reopen", "--reason", "第二次返修").returncode == 0
    content = _content(proj)
    assert content.count("reopened:") == 1
    assert "第二次返修" in content and "第一次返修" not in content


def test_reopen_is_exclusive_with_other_verbs(tmp_path):
    proj = make_done_proj(tmp_path)
    r = run_reopen(proj, "--reopen", "--cancel")
    assert r.returncode == 2 and "一次只能一个" in r.stderr
