"""计划闸（v2.8.52 批255）端到端：plan_not_approved / size_no_justification
两条守卫拦截 ＋ plan_approve 批准前验收卡校验。

判据：issue 9 行为判据 B1–B5 ＋ 豁免面各一（S 档、mode: quick、纯文档提交、
无 created_at、config 无 plan_gate.since——缺键不开闸是 fail-open 设计）。
守卫侧照 test_pre_commit_guard.py 的 run_guard/_mk_project 夹具（「不拦」断言
只看两 reason 的 stderr/history 缺席——提交可能因其它既有 reason 退 2，别误判）；
plan_approve 侧照 test_plan_approve.py 的 run_approve/journal_events。
"""
import json
import subprocess

import pytest

from test_pre_commit_guard import _mk_project, read_history, run_guard
from test_plan_approve import _seed_review_fossil, journal_events, run_approve

SINCE = "2026-12-05"
NEW_DATE = "2026-12-06"
OLD_DATE = "2026-12-01"

SIX_SLOTS_OK = """## 边界六槽

| 槽 | 这单可能怎么坏 | 打算怎么处理 |
|---|---|---|
| 空态与首末条 | 清单缺 created_at | 缺失视为旧单，不拦 |
| 跨态残留 | 拦后补批准再提交仍拦 | 门禁每次提交重读清单，不缓存 |
| 并发与重复提交 | 批量批准与提交并发 | 整文件覆盖写，本单不加锁 |
| 旧数据与旧调用方 | 开闸前在途单、别的仓 | created_at 与 config 键双限定 |
| 权限闸 | 工人自填 approved.at 自授权 | 保留人类直填直通，交付自检提示 |
| 失败与中断 | 校验拒绝时清单已改一半 | 全部校验先于写盘，拒绝原样不动 |
"""


def _six_table(*, drop_slot=None, handler3="全部校验先于写盘，拒绝原样不动"):
    """六槽表文本；drop_slot=删掉某一行；handler3=失败与中断行的第三列。"""
    rows = [
        ("空态与首末条", "清单缺 created_at", "缺失视为旧单，不拦"),
        ("跨态残留", "拦后补批准再提交仍拦", "门禁每次提交重读清单，不缓存"),
        ("并发与重复提交", "批量批准与提交并发", "整文件覆盖写，本单不加锁"),
        ("旧数据与旧调用方", "开闸前在途单、别的仓", "created_at 与 config 键双限定"),
        ("权限闸", "工人自填 approved.at 自授权", "保留人类直填直通，交付自检提示"),
        ("失败与中断", "校验拒绝时清单已改一半", handler3),
    ]
    lines = ["## 边界六槽", "", "| 槽 | 这单可能怎么坏 | 打算怎么处理 |",
             "|---|---|---|"]
    for slot, bad, fix in rows:
        if slot == drop_slot:
            continue
        lines.append(f"| {slot} | {bad} | {fix} |")
    return "\n".join(lines)


def _approve_manifest(*, when_rows=8, six_table=SIX_SLOTS_OK,
                      planned_file="src/a.ts", tier="M", mode=None,
                      created_at=NEW_DATE, split_just=None):
    lines = ["---", "id: R1", "status: planning", f"tier: {tier}"]
    if mode:
        lines.append(f"mode: {mode}")
    if created_at:
        lines.append(f'created_at: "{created_at}"')
    if split_just:
        lines.append(f'split_justification: "{split_just}"')
    lines += ["rollback: git revert 即回滚",
              "planned_changes:", "  - id: F1",
              f'    file: "{planned_file}"', "    type: method-logic",
              "actual_changes: []", "---", "", "# 回归清单：计划闸 B5", ""]
    if six_table:
        lines += six_table.splitlines()
    lines += ["", "## 验收标准", ""]
    for i in range(when_rows):
        lines += [f"- When 条件{i} 成立，则 结果{i} 可观察", f"  （验：echo {i}）"]
    return "\n".join(lines) + "\n"


def _mk_approve_proj(tmp_path, *, with_cfg=True, **kw):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    (proj / ".regress" / "manifests" / "R1.md").write_text(
        _approve_manifest(**kw), encoding="utf-8")
    if with_cfg:
        (proj / ".regress" / "config.json").write_text(
            json.dumps({"plan_gate": {"since": SINCE}}, ensure_ascii=False),
            encoding="utf-8")
    return proj


def _guard_manifest(*, status="in-progress", tier="M", mode=None,
                    created_at=NEW_DATE, approved_at="", provisional_at="",
                    split_justification=None, planned_file="src/app.js",
                    manifest_id="R1", extra_body=""):
    lines = ["---", f"id: {manifest_id}", f"status: {status}", f"tier: {tier}"]
    if mode:
        lines.append(f"mode: {mode}")
    if created_at:
        lines.append(f'created_at: "{created_at}"')
    if split_justification:
        lines.append(f'split_justification: "{split_justification}"')
    lines += [
        "rollback: git revert 即回滚",
        "scan:",
        "  entry: src/app.js",
        "  test: python3 -m pytest tests/ -q",
        "  card: 无卡（测试项目）",
        "understood_intent:",
        '  复述: "给守卫加计划闸两条拦截"',
        '  边界: "守卫静态门禁与批准器"',
        '  判据: "B1–B5 与豁免面用例全过"',
        "approved:",
        f'  at: "{approved_at}"',
        '  note: ""',
        "provisional:",
        f'  at: "{provisional_at}"',
        '  advisor: ""',
        "planned_changes:",
        "  - id: F1",
        f'    file: "{planned_file}"',
        "    type: method-logic",
        "actual_changes: []",
        "---",
        "",
        "## 验收标准",
        "",
        "- When 提交含代码，则 计划闸按 B1–B5 行为"
        "（验：python3 -m pytest tests/test_plan_gate.py -q）",
        "",
    ]
    if extra_body:
        lines += extra_body.splitlines()
    return "\n".join(lines) + "\n"


@pytest.fixture
def project(tmp_path):
    """标准测试项目（夹具实体复用 test_pre_commit_guard._mk_project）。"""
    return _mk_project(tmp_path / "proj")


def _set_config(project, *, plan_gate=True, size_gate=True):
    cfg = {"strict": True}
    if plan_gate:
        cfg["plan_gate"] = {"since": SINCE}
    if size_gate:
        cfg["size_gate"] = {"block_lines": 900, "warn_lines": 400}
    (project / ".regress" / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False), encoding="utf-8")


def _write_mf(project, *, name="R1.md", **kw):
    (project / ".regress" / "manifests" / name).write_text(
        _guard_manifest(**kw), encoding="utf-8")


def _stage_all(project):
    subprocess.run(["git", "add", "-A"], cwd=str(project), check=True)


def _reason_events(project, reason):
    return [e for e in read_history(project)
            if e.get("event") == "commit_blocked" and e.get("reason") == reason]


def _plan_approved_events(proj):
    return [e for e in journal_events(proj)
            if e.get("kind") == "plan_approved"]


# ─── B1：未批准不提交 ─────────────────────────────────────

def test_b1_unapproved_tier_m_blocked(project):
    _set_config(project)
    _write_mf(project)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 计划闸B1（R1）；1/1", project)
    assert code == 2
    assert "plan_not_approved" in err
    assert "plan_approve.py" in err, "提示应含人工批准命令"
    assert "--provisional" in err, "提示应含临行命令"
    assert _reason_events(project, "plan_not_approved")


def test_b1_real_id_both_commands_visible(project):
    """review54 中1：真实单号形态（24 字符 id＋46 字符清单路径）下，
    两条批准命令都必须在 200 字截断边界内完整可见。"""
    _set_config(project)
    (project / ".regress" / "manifests" / "R1.md").unlink()
    _write_mf(project, name="REGRESS-261107-2c42c1fe.md",
              manifest_id="REGRESS-261107-2c42c1fe")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard(
        "git commit -m 计划闸B1真实单号（REGRESS-261107-2c42c1fe）；1/1", project)
    assert code == 2
    assert "plan_not_approved" in err
    assert 'plan_approve.py .regress/manifests/REGRESS-261107-2c42c1fe.md --note "…"`' \
        in err, "第一条批准命令必须完整"
    assert '`--provisional --advisor "…"`' in err, "第二条批准命令必须完整"
    evts = _reason_events(project, "plan_not_approved")
    assert evts and "留卡点" in (evts[-1].get("hint") or ""), \
        "留卡点指引应随 record.hint 入地层"


def test_b1_body_approved_sample_not_false_exempt(project):
    """review54 低3：正文里的代码样例块（缩进 approved: at:）不得被当成
    已批准直通——块读取只认 frontmatter（parse_core 单一来源）。"""
    _set_config(project)
    _write_mf(project, extra_body="\n## 说明\n\n样例（勿照抄）：\n\n"
                "    approved:\n      at: \"2026-12-01 00:00\"\n")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 正文样例B1（R1）；1/1", project)
    assert "plan_not_approved" in err
    assert _reason_events(project, "plan_not_approved")


# ─── B2：批准/临行后不拦 ──────────────────────────────────

@pytest.mark.parametrize("fill", ["approved", "provisional"])
def test_b2_approved_or_provisional_not_blocked(project, fill):
    _set_config(project)
    kw = ({"approved_at": "2026-12-06 09:00"} if fill == "approved"
          else {"provisional_at": "2026-12-06 09:00"})
    _write_mf(project, **kw)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 计划闸B2（R1）；1/1", project)
    assert "plan_not_approved" not in err
    assert not _reason_events(project, "plan_not_approved")


# ─── B3：开闸前的在途单不拦 ────────────────────────────────

def test_b3_old_manifest_not_blocked(project):
    _set_config(project)
    _write_mf(project, created_at=OLD_DATE)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 计划闸B3（R1）；1/1", project)
    assert "plan_not_approved" not in err
    assert not _reason_events(project, "plan_not_approved")


def test_b3_same_day_as_since_still_gated(project):
    """created_at == since（同日）＝「不早于」受闸（可否决默认⑥的边界钉）。"""
    _set_config(project)
    _write_mf(project, created_at=SINCE)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 计划闸B3同日（R1）；1/1", project)
    assert "plan_not_approved" in err
    assert _reason_events(project, "plan_not_approved")


# ─── B4：超大无理由不提交 ─────────────────────────────────

def test_b4_oversize_blocked_then_justified(project):
    _set_config(project)
    big = "\n".join(f"export const n{i} = {i};" for i in range(901)) + "\n"
    (project / "src" / "big.js").write_text(big, encoding="utf-8")
    _write_mf(project, approved_at="2026-12-06 09:00",
              planned_file="src/big.js")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 超大单B4（R1）；901/901", project)
    assert code == 2
    assert "size_no_justification" in err
    assert _reason_events(project, "size_no_justification")
    # 补 split_justification 后放行（该 reason 消失；既有 reason 可仍在）。
    # history 是 append-only：断言第二次跑不再新增事件，不是全历史为空。
    _n_blocked = len(_reason_events(project, "size_no_justification"))
    _write_mf(project, approved_at="2026-12-06 09:00",
              planned_file="src/big.js",
              split_justification="探针清单与生成器同体，不可再拆")
    code2, err2, _ = run_guard("git commit -m 超大单B4（R1）；901/901", project)
    assert "size_no_justification" not in err2
    assert len(_reason_events(project, "size_no_justification")) == _n_blocked


def test_b4_warn_lines_note_without_block(project):
    """warn_lines（400）只出提示不拦（可否决默认②：一行 stderr 提示）。"""
    _set_config(project)
    mid = "\n".join(f"export const n{i} = {i};" for i in range(500)) + "\n"
    (project / "src" / "mid.js").write_text(mid, encoding="utf-8")
    _write_mf(project, approved_at="2026-12-06 09:00",
              planned_file="src/mid.js")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 中型单B4（R1）；500/500", project)
    assert "size_no_justification" not in err
    assert not _reason_events(project, "size_no_justification")
    assert "warn_lines" in err


# ─── B5：批准前验收卡校验 ─────────────────────────────────

def test_b5_missing_six_slots_rejected_bytes_untouched(tmp_path):
    proj = _mk_approve_proj(tmp_path, six_table=None)
    mf = proj / ".regress" / "manifests" / "R1.md"
    before = mf.read_bytes()
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 2
    assert "边界六槽" in r.stderr
    assert mf.read_bytes() == before, "拒绝时清单字节必须原样不动"
    assert _plan_approved_events(proj) == [], "拒绝时不得落 plan_approved"


def test_b5_bad_slot_cell_named_individually(tmp_path):
    """第三列 TODO / 只写「不适用」：逐条点名，不写盘。"""
    for bad in ("TODO", "不适用"):
        proj = _mk_approve_proj(tmp_path / bad, six_table=_six_table(handler3=bad))
        mf = proj / ".regress" / "manifests" / "R1.md"
        before = mf.read_bytes()
        r = run_approve(proj, "--note", "批准", journal="on")
        assert r.returncode == 2, bad
        assert "失败与中断" in r.stderr, bad
        assert mf.read_bytes() == before
        assert _plan_approved_events(proj) == []


def test_b5_missing_slot_row_named(tmp_path):
    proj = _mk_approve_proj(tmp_path, six_table=_six_table(drop_slot="权限闸"))
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 2
    assert "权限闸" in r.stderr


def test_b5_when_rows_over_limit_rejected(tmp_path):
    proj = _mk_approve_proj(tmp_path, when_rows=9)
    mf = proj / ".regress" / "manifests" / "R1.md"
    before = mf.read_bytes()
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 2
    assert "9" in r.stderr and "8" in r.stderr
    assert "split_justification" in r.stderr
    assert mf.read_bytes() == before
    assert _plan_approved_events(proj) == []


def test_b5_when_rows_over_limit_with_justification_passes(tmp_path):
    proj = _mk_approve_proj(tmp_path, when_rows=9,
                            split_just="判据九条是合同原文，不可再拆")
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 0, r.stderr


def test_b5_pass_flips_status_journals_and_prints_table(tmp_path):
    proj = _mk_approve_proj(tmp_path)
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 0, r.stderr
    content = (proj / ".regress" / "manifests" / "R1.md").read_text(
        encoding="utf-8")
    import re
    assert re.search(r"^status: in-progress$", content, re.M)
    evts = _plan_approved_events(proj)
    assert len(evts) == 1 and evts[0].get("manifest_id") == "R1"
    assert "边界六槽" in r.stdout, "通过时六槽表应随准入回执打印"


def test_b5_doc_only_plan_skips_card(tmp_path):
    """planned_changes 全是文档（doc_only_paths 命中）→ 不设卡。"""
    proj = _mk_approve_proj(tmp_path, six_table=None,
                            planned_file="AGENTS.md")
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("kw", [
    {"tier": "S"},
    {"mode": "quick"},
    {"created_at": OLD_DATE},
    {"created_at": "{{DATE}}"},
])
def test_b5_trigger_skips(tmp_path, kw):
    """触发条件不齐（S 档/quick/开闸前/占位符）→ 跳过卡校验。"""
    proj = _mk_approve_proj(tmp_path, six_table=None, **kw)
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 0, r.stderr
    assert "边界六槽" not in r.stderr


def test_b5_no_since_key_skips_card(tmp_path):
    """config 无 plan_gate.since＝不开闸（fail-open）。"""
    proj = _mk_approve_proj(tmp_path, six_table=None, with_cfg=False)
    r = run_approve(proj, "--note", "批准", journal="on")
    assert r.returncode == 0, r.stderr


def test_b5_provisional_path_skips_card(tmp_path):
    """--provisional 不做卡校验（缺六槽节的清单照常临行）。"""
    proj = _mk_approve_proj(tmp_path, six_table=None)
    _seed_review_fossil(proj)
    r = run_approve(proj, "--provisional", "--advisor", "无方向性异议；边界合理",
                    journal="on")
    assert r.returncode == 0, r.stderr
    assert "边界六槽" not in r.stderr


# ─── 豁免面（守卫侧，各一；判据 9 的 -k exempt 命中组）──────

REASONS = ("plan_not_approved", "size_no_justification")


def _assert_exempt(project, err):
    for r in REASONS:
        assert r not in err
        assert not _reason_events(project, r)


def test_exempt_tier_s(project):
    _set_config(project)
    _write_mf(project, tier="S")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m S档豁免（R1）；1/1", project)
    _assert_exempt(project, err)


def test_exempt_quick_mode(project):
    _set_config(project)
    _write_mf(project, mode="quick")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m quick豁免（R1）；1/1", project)
    _assert_exempt(project, err)


def test_exempt_doc_only_stage(project):
    """暂存只有 .regress/manifests 下的清单改动＝纯文档 → 不拦。"""
    _set_config(project)
    _write_mf(project, approved_at="2026-12-06 09:00")
    _stage_all(project)  # 只有 R1.md 变更被暂存（夹具其余文件已提交）
    (project / ".regress" / "manifests" / "R1.md").write_text(
        _guard_manifest(approved_at="2026-12-06 09:00") + "\n<!-- 验收行回填 -->\n",
        encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 纯文档豁免（R1）；1/1", project)
    _assert_exempt(project, err)


def test_exempt_no_created_at(project):
    _set_config(project)
    _write_mf(project, created_at=None)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 无created_at豁免（R1）；1/1", project)
    _assert_exempt(project, err)


def test_exempt_no_config_keys(project):
    """config 无 plan_gate/size_gate 键＝整体不开闸（别的项目零行为变化）。"""
    _set_config(project, plan_gate=False, size_gate=False)
    _write_mf(project)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 无键不开闸（R1）；1/1", project)
    _assert_exempt(project, err)


def test_exempt_size_gate_only_config(project):
    """仅 size_gate 单键：plan_not_approved 不得触发（plan_gate.since 缺＝
    plan 侧整体不开闸，两键各自独立判定）。"""
    _set_config(project, plan_gate=False)
    _write_mf(project)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 仅size键（R1）；1/1", project)
    assert "plan_not_approved" not in err
    assert not _reason_events(project, "plan_not_approved")


def test_exempt_created_at_placeholder(project):
    """模板占位符 {{DATE}} 未填＝视为旧单不拦。"""
    _set_config(project)
    _write_mf(project, created_at="{{DATE}}")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    _stage_all(project)
    code, err, _ = run_guard("git commit -m 占位符豁免（R1）；1/1", project)
    _assert_exempt(project, err)
