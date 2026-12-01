"""pre_commit_guard.py 主流程的端到端测试。

历史上 4 个 bug 都出在这个文件（||吞输出、completed终态、monorepo路径、
no_active_manifest不记录），却没有单元测试。本文件把手工验证固化为可回归。
"""
import sys
import os
import json
import subprocess
import pytest
from conftest import make_exec_stub  # 批191：跨平台 stub

GUARD = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "hooks", "scripts", "pre_commit_guard.py"))


def run_guard(tool_command, project_dir, cwd=None, extra_env=None):
    """运行 guard，返回 (exit_code, stderr, stdout)。

    会话变量默认剥离（v1.34 活体标本：门禁复验在钩子 env 下跑 pytest，
    CLAUDE/ZCODE_SESSION_ID 泄漏进"无会话"用例→共享语义断言翻车）——
    需要会话身份的用例经 extra_env 显式注入，密封由构造保证。"""
    env = dict(os.environ)
    env.pop("CLAUDE_SESSION_ID", None)
    env.pop("ZCODE_SESSION_ID", None)
    env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    env.update(extra_env or {})
    inp = json.dumps({"tool_name": "Bash", "tool_input": {"command": tool_command}})
    proc = subprocess.run(
        [sys.executable, GUARD],
        input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(cwd or project_dir), timeout=30
    )
    return proc.returncode, proc.stderr, proc.stdout


@pytest.fixture
def project(tmp_path):
    """标准测试项目：git 仓库 + .regress + 活跃清单。"""
    return _mk_project(tmp_path / "proj")


def _mk_project(p):
    """夹具 project 的实体（批246：有的用例要两个互不影响的工作区）。"""
    import subprocess as sp
    p.mkdir()
    sp.run(["git", "init", "-q"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(p), check=True)
    (p / "src").mkdir()
    (p / "src" / "app.js").write_text("x = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(p), check=True)
    sp.run(["git", "commit", "-q", "-m", "init"], cwd=str(p), check=True)

    rg = p / ".regress"
    (rg / "manifests").mkdir(parents=True)
    (rg / "config.json").write_text('{"strict": true}', encoding="utf-8")
    (rg / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: in-progress\ntier: S\nrollback: git revert 即回滚\n"
        "planned_changes: []\nactual_changes: []\n---\n", encoding="utf-8"
    )  # 批155 起 tier 缺失视为 M——夹具显式 S（fail-closed 规格传播）
    return p


def read_history(project):
    events = []
    hf = project / ".regress" / "history.jsonl"
    if hf.exists():
        for line in hf.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    return events


# ─── 场景：命令识别 ────────────────────────────────────

def test_non_commit_command_passes(project):
    """非 git commit 命令直接放行，不记录。"""
    code, err, _ = run_guard("ls -la", project)
    assert code == 0
    assert read_history(project) == []


def test_commit_via_npm_version_detected(project):
    """npm version 会自动 commit，必须被识别为提交类命令。"""
    code, err, _ = run_guard("npm version patch", project)
    # 无测试运行器 + 清单非终态 → 阻断（说明被识别到了）
    assert code == 2
    assert "测试运行器" in err or "未检测到" in err


# ─── 场景：fail-safe ──────────────────────────────────

def test_corrupt_config_blocks(project):
    """config.json 损坏 → fail-safe 阻断。"""
    (project / ".regress" / "config.json").write_text("not json", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert "config.json" in err


def test_corrupt_manifest_blocks(project):
    """清单格式损坏（无 frontmatter）→ fail-safe 阻断。"""
    (project / ".regress" / "manifests" / "R1.md").write_text("不是合法的清单", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert "清单" in err or "frontmatter" in err


# ─── 场景：F3 拦截与终态放行 ────────────────────────────

def test_untracked_file_blocks_and_records(project):
    """staged 文件不在清单 → 阻断 + 记录 untracked_files。"""
    import subprocess as sp
    (project / "src" / "rogue.js").write_text("y = 2\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(project), check=True)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert "rogue.js" in err
    events = read_history(project)
    assert any(e["event"] == "commit_blocked"
               and e.get("reason") == "untracked_files" for e in events)


def test_terminal_status_passes_without_runner(project):
    """清单 status=done 且无测试运行器 → 放行 + 记录。"""
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: done\nplanned_changes: []\n---\n", encoding="utf-8"
    )
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0
    events = read_history(project)
    assert any(e["event"] == "commit_passed" for e in events)


def test_completed_is_terminal(project):
    """completed 与 done 同为终态（历史 bug 回归测试）。"""
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: completed\nplanned_changes: []\n---\n", encoding="utf-8"
    )
    code, _, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0


# ─── 场景：monorepo 向上查找（历史 bug 回归）────────────

def test_monorepo_finds_parent_regress(project, tmp_path):
    """git 仓库在子目录、.regress 在父目录 → 仍能找到。"""
    parent = tmp_path / "monorepo"
    parent.mkdir()
    rg = parent / ".regress"
    (rg / "manifests").mkdir(parents=True)
    (rg / "config.json").write_text('{"strict": true}', encoding="utf-8")
    (rg / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: in-progress\nplanned_changes: []\n---\n", encoding="utf-8"
    )
    # 把 git 项目移进 monorepo 子目录（.regress 留在 proj——场景是
    # 「.regress 只在父目录」；server 自带 .regress 的话批253.2 新语义
    # 会正确地优先 cwd 所在仓，那是另一条用例的事）
    sub = parent / "server"
    sub.mkdir()
    import shutil
    for item in os.listdir(project):
        if item == ".regress":
            continue
        shutil.move(str(project / item), str(sub / item))

    code, err, _ = run_guard("git commit -m 改动（R1）", parent, cwd=sub)
    # 找到了清单（in-progress 无 runner）→ 阻断，证明 monorepo 查找成功
    assert code == 2
    assert read_history(parent), "history 应记录到父目录的 .regress"


def test_no_regress_dir_passes(tmp_path):
    """无 .regress/ 的项目 → 放行（不强制未接入项目）。"""
    code, _, _ = run_guard("git commit -m 改动（R1）", tmp_path)
    assert code == 0


# ─── 场景：证据链锚点 ─────────────────────────────────

def test_commit_event_has_anchors(project):
    """放行事件必须含 session_id 证据锚点。"""
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: done\nplanned_changes: []\n---\n", encoding="utf-8"
    )
    code, _, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0
    events = read_history(project)
    passed = [e for e in events if e["event"] == "commit_passed"]
    assert passed and "session_id" in passed[0]


def test_invented_status_not_active(project):
    """语义反转回归：AI 自造 status（analysis-done）不算活跃，不卡提交。"""
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: analysis-done\nplanned_changes: []\n---\n", encoding="utf-8"
    )
    code, _, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0
    events = read_history(project)
    assert any(e.get("note") == "no_active_manifest" for e in events)


def test_active_manifest_blocks_without_runner(project):
    """明确活跃清单 + 无 runner → 阻断（而非旧的终态表误放行/误卡）。"""
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)  # project 清单是 in-progress
    assert code == 2 and ("测试运行器" in err or "未检测到" in err)


# ─── 场景：会话作用域（v1.34）────────────────────────────

FOREIGN_SID = "sess-foreign-0001"
MY_SID = "sess-mine-00002"


def _stamp(project, mid, session):
    """给清单盖 session 戳（模拟 plan_approve 的转写）。"""
    mf = project / ".regress" / "manifests" / f"{mid}.md"
    text = mf.read_text(encoding="utf-8")
    mf.write_text(text.replace("status:", f"session: {session}\nstatus:", 1), encoding="utf-8")


def test_foreign_manifest_does_not_block_my_commit(project):
    """标本1 根治：他人 in-progress 清单不再挡我的提交（不涉文件即放行+警示）。"""
    _stamp(project, "R1", FOREIGN_SID)
    code, err, _ = run_guard("git commit -m 改动（R1）", project,
                             extra_env={"CLAUDE_SESSION_ID": MY_SID})
    assert code == 0
    assert "不涉本次提交文件" in err  # emit_warn：放行但留痕
    assert any(e.get("note") == "foreign_active_manifest_untouched"
               for e in read_history(project))


def test_foreign_manifest_undeclared_files_no_clash(project):
    """他有清单但没声明这些文件（planned 空）→ staged 文件不算撞，放行。"""
    _stamp(project, "R1", FOREIGN_SID)
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    import subprocess as sp
    sp.run(["git", "add", "-A"], cwd=str(project), check=True)
    code, err, _ = run_guard("git commit -m 改动（R1）", project,
                             extra_env={"CLAUDE_SESSION_ID": MY_SID})
    assert code == 0  # 空清单无声明文件 → 不构成集成态冲突


def test_foreign_clash_with_declared_file_blocks(project):
    """他清单显式声明 src/app.js，我 staged 同一文件 → 跨会话冲突拦截。"""
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: in-progress\nsession: %s\n"
        "planned_changes:\n  - id: F1\n    file: src/app.js\n    type: method-logic\n"
        "actual_changes: []\n---\n" % FOREIGN_SID, encoding="utf-8")
    (project / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    import subprocess as sp
    sp.run(["git", "add", "-A"], cwd=str(project), check=True)
    code, err, _ = run_guard("git commit -m 改动（R1）", project,
                             extra_env={"CLAUDE_SESSION_ID": MY_SID})
    assert code == 2 and "跨会话" in err and "src/app.js" in err
    assert any(e.get("reason") == "cross_session_clash"
               for e in read_history(project))


def test_own_manifest_governs_despite_foreign(project):
    """我有清单 + 他有清单：按我的清单走（撞他文件才拦）——选择器不再拿别人清单。"""
    _stamp(project, "R1", FOREIGN_SID)  # R1 是他的
    (project / ".regress" / "manifests" / "R2.md").write_text(
        "---\nid: R2\nstatus: in-progress\nsession: %s\ntier: S\n"
        "rollback: git revert 即回滚\nplanned_changes: []\n"
        "actual_changes: []\n---\n" % MY_SID, encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）", project,
                             extra_env={"CLAUDE_SESSION_ID": MY_SID})
    # 选中我的 R2（空清单无脆弱点）→ 走到无 runner 阻断，而不是被 R1 挡
    assert code == 2 and ("测试运行器" in err or "未检测到" in err)


def test_no_session_env_shares_all(project):
    """env 缺失（老钩子环境）：全部视为 mine——fail-safe 老行为不回退。"""
    _stamp(project, "R1", FOREIGN_SID)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)  # 无会话 env
    assert code == 2 and ("测试运行器" in err or "未检测到" in err)


# ─── P0-1：fail-closed 行为锁（评审批次一） ──────────────

def test_non_utf8_manifest_blocks(project):
    """非 UTF-8 清单 → 阻断（不崩溃放行）。

    旧行为：UnicodeDecodeError 穿透无保护循环 → exit 1 = 放行
    （2026-09-08 评审 P0 活体路径）。修复后 errors="replace" 读入：
    替换字符若废掉关键字段 → 解析失败分支阻断；若只是注解位脏 →
    清单照常激活走正常门禁流（本用例 status 行完好 → no runner 阻断）。
    断言锁的是 fail-closed 契约：绝不 exit 0/1。"""
    (project / ".regress" / "manifests" / "R1.md").write_bytes(
        b"---\nid: R1\nstatus: in-progress\nnote: \xff\xfe\n---\nbody")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2, f"非 UTF-8 清单必须阻断（exit 2），得 {code}"


def test_garbage_yaml_manifest_blocks(project):
    """坏 YAML（手写 fallback 也拿不到任何字段）→ 阻断。

    旧行为：fallback 返回 {} 非 None → 判"无活跃清单"静默放行，
    与 fail-safe 注释方向相反。"""
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\n: : : 乱写一气\n!@#$ 没有 id 也没有 status\n---\nbody", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2


# ─── P1#5：blocked 推送接线（评审批次二） ─────────────────

def test_blocked_pushes_via_configured_channel(project, tmp_path, monkeypatch):
    """门禁阻断 → notify blocked 事件真发出（评审病例：history 6 个 blocked
    期间 wecom 台账 0 条——record 只留本机痕，通道才是人所在的屏）。
    v1.68 起通道走机器级配置（项目级 channels 受 057 信任门约束，子进程
    测试无法 monkeypatch 模块属性——机器级本就是人写配置设计即信任）。"""
    marker = tmp_path / "blocked-marker"
    stub = make_exec_stub(  # 批191：win32 .cmd 双胞胎
        tmp_path, "stub",
        'echo "$@" >> ' + str(marker) + '\n',
        '@echo off\r\necho %* >> "' + str(marker) + '"\r\n')
    mach = tmp_path / "machine.json"
    mach.write_text(json.dumps(
        {"notify": {"channels": [str(stub) + " {title}"]}}), encoding="utf-8")
    monkeypatch.setenv("RG_MACHINE_NOTIFY", str(mach))
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)  # no-runner 阻断路径
    assert code == 2
    out = marker.read_text(encoding="utf-8")
    assert "提交被拦" in out and "R1" in out  # 带清单号的 blocked 推送落标


# ─── v1.40 全貌层两规则（REGRESS-2026-029） ──────────────

_M_FULL = """---
id: R1
status: in-progress
tier: M
rollback: git revert 即回滚
understood_intent:
  复述: "补全貌层"
  边界: "做门禁规则；不做语法解析器"
  判据: "验收第1条"
scan:
  entry: "门禁 main 4.5 节"
  test: "pytest -q"
  card: "钩子拦截链"
planned_changes:
  - id: F1
    file: "src/app.js"
    type: method-logic
actual_changes: []
---
"""


def _write_manifest(project, body):
    (project / ".regress" / "manifests" / "R1.md").write_text(body, encoding="utf-8")


def _stage(project, rel, content=None):
    p = project / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if content is not None:
        p.write_text(content, encoding="utf-8")
    import subprocess as sp
    sp.run(["git", "add", rel], cwd=str(project), check=True)


def test_ml_missing_scan_blocks(project):
    """规则A：M 档缺 scan 三行 → 拦（对标 spec-first：理解是强制产物）。"""
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)  # 夹具 R1 无 tier/scan
    # 夹具清单无 tier → 规则A 豁免——先验豁免再验真拦
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: M\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "全貌产物" in err and "scan 三行" in err
    assert any(e.get("reason") == "scan_missing" for e in read_history(project))


def test_scan_placeholder_rejected(project):
    """规则A防绕：占位值（{{}}）不算填过（顾问补强）。"""
    body = _M_FULL.replace('entry: "门禁 main 4.5 节"', 'entry: "{{入口}}"')
    _write_manifest(project, body)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "全貌产物" in err


def test_ml_with_scan_passes_rule_a(project):
    """规则A 齐备 → 不因全貌拦（后续无 runner 拦是另一件事）。"""
    _write_manifest(project, _M_FULL)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "全貌产物" not in err  # 规则A 放行


def test_s_tier_exempt_from_rule_a(project):
    """S 档轻量合法：不背全貌仪式（规则A 仅 M/L）。"""
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: S\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "全貌产物" not in err


def test_structural_change_without_card_sync_blocks(project):
    """规则B（028 标本回放）：新增模块文件 + 卡片在盘但未随同 staged → 拦。
    S 档也拦——结构变更本就不是轻量内部（顾问修正）。"""
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: S\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    (project / ".regress" / "product-arch.md").write_text("# 卡\n", encoding="utf-8")
    _stage(project, "src/bridge.py", "x = 1\n")  # 结构性新增，卡片未 staged
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "卡片未同步" in err
    assert any(e.get("reason") == "card_stale" for e in read_history(project))


def test_structural_change_with_card_staged_passes_rule_b(project):
    """卡片随同 staged → 规则B 放行（后续拦是别的检查）。"""
    _write_manifest(project, _M_FULL)
    _stage(project, ".regress/product-arch.md", "# 卡\n")
    _stage(project, "src/app.js", "x = 2\n")  # 修改已有文件不触发 AD
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "卡片未同步" not in err


def test_card_sync_false_exempts(project):
    """显式豁免位：scan.card_sync: false + 理由 → 规则B 不拦。"""
    body = _M_FULL.replace('card: "钩子拦截链"',
                           'card: "无"\n  card_sync: false')
    _write_manifest(project, body)
    (project / ".regress" / "product-arch.md").write_text("# 卡\n", encoding="utf-8")
    _stage(project, "src/scaffold.py", "t = 1\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "卡片未同步" not in err


def test_metadata_adds_do_not_trigger_rule_b(project):
    """tests/docs/md 是模块元数据不是模块——新增它们不触发规则B（顾问路径豁免）。"""
    _write_manifest(project, _M_FULL)
    (project / ".regress" / "product-arch.md").write_text("# 卡\n", encoding="utf-8")
    _stage(project, "tests/t.py", "def test_t(): pass\n")
    _stage(project, "docs/guide.md", "# g\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "卡片未同步" not in err


def test_no_card_project_structural_warns(project):
    """无卡片盲区（顾问补强）：结构性变更不拦，但警示留痕建议 init 产品层。"""
    _write_manifest(project, _M_FULL)  # 不写 product-arch.md
    _stage(project, "src/newmod.py", "n = 1\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "卡片未同步" not in err  # 不拦
    assert "无模块卡片" in err       # 但警示（stderr）
    assert any(e.get("note") == "structural_change_without_cards"
               for e in read_history(project))


# ─── v1.41 收官两规则（REGRESS-2026-030：触发表激活，防空转）─────

def test_rollback_missing_blocks_all_tiers(project):
    """rollback 全档必填（能力断言+引信）：清单无 rollback → 拦。"""
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: S\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "缺 rollback" in err
    assert any(e.get("part") == "rollback" and e.get("reason") == "finish_missing"
               for e in read_history(project))


def test_rollback_default_invalid_on_escape_surface(project):
    """触发表收窄：staged 触及迁移路径/破坏性 SQL 而仍是默认 → 拦。"""
    _write_manifest(project, _M_FULL)
    _stage(project, "db/migrations/001.sql", "DROP TABLE users;\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "逃逸面" in err


def test_rollback_specific_answer_passes_escape(project):
    """真回滚路径（提数据怎么回/迁移怎么退）→ 默认失效规则放行。"""
    body = _M_FULL.replace(
        "rollback: git revert 即回滚",
        "rollback: 备份点 2026-09-16 恢复 + 001_down.sql 回退 schema")
    _write_manifest(project, body)
    _stage(project, "db/migrations/001.sql", "DROP TABLE users;\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "逃逸面" not in err


def test_self_review_planned_outside_key_required(project):
    """触发表：actual_changes 非空 → 计划外键必在；补键（值=无）即放行。"""
    body = _M_FULL.replace(
        "actual_changes: []",
        'actual_changes:\n  - id: F3\n    file: "src/extra.py"\n    type: from-diff')
    _write_manifest(project, body)
    _stage(project, "src/app.js", "x = 2\n")  # 修改非 AD，不触规则B
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "计划外" in err and "self_review" in err
    body2 = body.replace("actual_changes:",
                         'self_review:\n  计划外: "无"\nactual_changes:')
    _write_manifest(project, body2)
    code2, err2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "self_review" not in err2


def test_self_review_debug_residue_key_required(project):
    """触发表：diff 命中调试模式且非 tests/ → 调试残留键必在；补键放行。"""
    _write_manifest(project, _M_FULL)
    _stage(project, "src/app.js", "console.log('probe x=1')\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "调试残留" in err
    body2 = _M_FULL.replace(
        "actual_changes: []",
        'self_review:\n  调试残留: "console.log 是必要输出，已逐处确认"\n'
        "actual_changes: []")
    _write_manifest(project, body2)
    code2, err2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "调试残留" not in err2


def test_debug_pattern_in_tests_not_triggered(project):
    """tests/ 内的调试模式是测试常态——不触发键（路径豁免防误拦）。"""
    _write_manifest(project, _M_FULL)
    _stage(project, "tests/t.py", "console.log('in test ok')\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "调试残留" not in err


def test_no_trigger_keys_absent_legal(project):
    """无触发 → 键不出现合法（不适用≠无——防空转的根：混装堵死）。"""
    _write_manifest(project, _M_FULL)
    _stage(project, "src/app.js", "x = 2\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "self_review" not in err and "缺 rollback" not in err


# ─── v1.42 供应链层（REGRESS-2026-031：secrets 门禁 + deps 审计）─────

def test_secret_leak_blocks(project):
    """staged 新增行含 AWS key 样串 → 拦（值运行时拼接，源码无完整字面量）。"""
    _write_manifest(project, _M_FULL)
    _stage(project, "src/env.js", "key = '" + "AKIA" + "ABCDEFGHIJKLMNOP" + "'\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "密钥泄漏" in err
    assert any(e.get("reason") == "secret_leak" for e in read_history(project))


def test_secret_clean_passes_rule(project):
    _write_manifest(project, _M_FULL)
    _stage(project, "src/app.js", "const x = 1;\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "密钥泄漏" not in err


@pytest.mark.skipif(sys.platform == "win32",
                    reason="win32: 按名 spawn 依赖 POSIX exec/PATHEXT 语义（批191 留待专项 .cmd 化）")
def test_deps_vulnerable_blocks_via_stub(project, tmp_path):
    """npm audit 桩报 high → 拦（解析 --json 漏洞计数，不信 exit code）。"""
    import stat as _stat
    _write_manifest(project, _M_FULL)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    npm = bindir / "npm"
    npm.write_text('#!/bin/sh\necho \'{"metadata":{"vulnerabilities":'
                   '{"high":2,"critical":1,"total":3}}}\'\n', encoding="utf-8")
    npm.chmod(_stat.S_IRWXU)
    _stage(project, "package-lock.json", '{"lockfileVersion": 3}\n')
    code, err, _ = run_guard("git commit -m 改动（R1）", project, extra_env={
        "PATH": f"{bindir}:{os.environ['PATH']}"})
    assert code == 2 and "已知漏洞" in err
    assert any(e.get("reason") == "deps_vulnerable" for e in read_history(project))


def test_deps_infra_fail_warns_and_passes_rule(project):
    """工具缺失（RG_NPM_CMD 指向不存在）→ infra fail-open：warn+留痕，不拦。"""
    _write_manifest(project, _M_FULL)
    _stage(project, "package-lock.json", '{"lockfileVersion": 3}\n')
    code, err, _ = run_guard("git commit -m 改动（R1）", project, extra_env={
        "RG_NPM_CMD": "/nonexistent/npm-audit-probe"})
    assert "已知漏洞" not in err
    assert "npm audit 未完成" in err
    assert any(e.get("note") == "deps_audit_infra_fail"
               for e in read_history(project))


def test_supply_chain_secrets_disabled(project):
    """降级通道：config supply_chain.secrets=false → 泄漏串放行本规则。"""
    (project / ".regress" / "config.json").write_text(
        json.dumps({"strict": True, "supply_chain": {"secrets": False}}),
        encoding="utf-8")
    _write_manifest(project, _M_FULL)
    _stage(project, "src/env.js", "key = '" + "AKIA" + "ABCDEFGHIJKLMNOP" + "'\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "密钥泄漏" not in err


# ─── v1.54 拦截现场召回（B2：骨架库接进失败现场） ────────────────

_LEDGER_SIG = {"k1": {"sig": "scan 三行缺失 M 档全貌产物没写", "captured_at": "2026-09-01",
                      "last_hit": "2026-09-10", "hits": 3, "occurrences": 5}}


def _write_ledger(project, data):
    (project / ".regress" / "rules-ledger.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_block_recall_shows_history_rules(project):
    """scan_missing 拦截现场附带召回段（≤3 条）+ rule_recall 落账。"""
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: M\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    _write_ledger(project, _LEDGER_SIG)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "全貌产物" in err
    assert "📚 相关历史规律" in err and "scan 三行缺失" in err
    assert err.count("命中×") <= 3  # TOP-3 封顶（stderr 防稀释）
    assert any(e.get("event") == "rule_recall" and e.get("reason") == "scan_missing"
               for e in read_history(project))


def test_block_recall_off_switch(project):
    """RG_RECALL=off 一键关：同场景无召回段（召回是增强不是依赖）。"""
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: M\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    _write_ledger(project, _LEDGER_SIG)
    code, err, _ = run_guard("git commit -m 改动（R1）", project, extra_env={"RG_RECALL": "off"})
    assert code == 2 and "📚" not in err


def test_block_recall_not_wired_reason(project):
    """未接线拦截点（untracked_files）不召回——选择性接线，不是万物都挂。"""
    _write_ledger(project, {"k2": {"sig": "staged 文件不在回归清单中漏 track",
                                   "captured_at": "2026-09-01",
                                   "last_hit": "2026-09-05", "hits": 2, "occurrences": 3}})
    _stage(project, "src/extra.js", "y = 1\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "不在回归清单" in err and "📚" not in err
    # v1.59：拦截事件盖 guard_version（谁在把关，事后可查——044 病例）
    assert any(e.get("event") == "commit_blocked" and str(e.get("guard_version") or "")
               not in ("", "None") for e in read_history(project))


def test_block_recall_corrupt_ledger_degrades(project):
    """账本坏 JSON：门禁照常拦（召回链路静默降级，不拖垮门禁）。"""
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: M\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    (project / ".regress" / "rules-ledger.json").write_text("{不是json", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "全貌产物" in err and "📚" not in err


# ─── v1.55 验收入环（B3：EARS 验收从纸面进环） ────────────────

def _passing_runner(project):
    """给 tmp 项目造 pytest runner + 一个必过用例（reach 6 节 pass 分支）。"""
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (project / "test_smoke.py").write_text("def test_ok():\n    assert True\n",
                                           encoding="utf-8")


_M_ACC_BODY = "\n## 验收标准（EARS-lite）\n\n- When 发起请求，则 返回 200（验：curl -sf localhost:8000/health）\n"

# 121：公共深查节（M 档 done 盖章走到 6.5b 的用例统一自带；未勾用例在
# acceptance_open 先拦，不受影响）
_DC_OK = ("\n## 深查节\n"
          "- 反问一·验证位错位：门禁与清单读同一文件无错位\n"
          "- 反问二·判据外推：消息措辞可抄性无断言接受\n"
          "- 反问三·心虚探测：解析鲁棒性未穷举接受\n")
_M_ACC_BODY += _DC_OK


def test_acceptance_missing_blocks(project):
    """M 档缺验收标准节：测试全绿也不许盖章（acceptance_missing）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL)  # 有 scan 三件，规则A 过；无验收节
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "验收标准" in err
    assert any(e.get("reason") == "acceptance_missing" for e in read_history(project))


def test_acceptance_open_blocks(project):
    """M 档验收 EARS 行未勾（行尾无 ✅）：拦（acceptance_open）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _M_ACC_BODY)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "验收未勾" in err
    assert any(e.get("reason") == "acceptance_open" for e in read_history(project))


def test_acceptance_placeholder_blocks(project):
    """占位行（{{}}）= 没写：拦。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL +
                    "\n## 验收标准\n\n- When {{例：发起对讲}}，则 {{3s 内建流}}（验：{{human_check}}）\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "验收未勾" in err


def test_acceptance_all_checked_stamps_done(project):
    """M 档验收行全带 ✅ 且测试绿：盖章 done 放行（行尾标记+（验：）双全）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _M_ACC_BODY.replace(
        "（验：curl -sf localhost:8000/health）",
        "（验：python3 -m pytest test_smoke.py -q）✅"))
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    body = (project / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "status: done" in body and "test_verified_by: hook" in body
    # v1.60：通过也落账（拦截/通过频次比 = FP2 决策数据）
    assert any(e.get("event") == "acceptance_passed" and e.get("rows") == 1
               for e in read_history(project))


def test_acceptance_exempt_s_tier(project):
    """S 档轻量合法：无验收节照样盖章（豁免位与规则A 同构）。"""
    _passing_runner(project)
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: S\n"
                             "rollback: git revert 即回滚\n"
                             "planned_changes: []\nactual_changes: []\n---\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err


def test_acceptance_two_line_bullet_joined(project):
    """两行式判据（- When… + 缩进（验：…）续行）合并成逻辑行再判：
    ✅ 在续行尾=已勾；无标记=未勾。live 清单的真实形态。"""
    _passing_runner(project)
    body = (_M_FULL + "\n## 验收标准\n\n"
            "- When 发起请求，则 返回 200\n"
            "  （验：python3 -m pytest test_smoke.py -q）\n"
            "- When 查健康，则 200\n"
            "  （验：python3 -m pytest test_smoke.py -q）✅\n")
    _write_manifest(project, body)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "验收未勾" in err and "1 行" in err  # 只第一行未勾


# ─── v1.71 待决自动回流（060：同清单过门禁即闭环） ────────────────

_M_ACC_PASS = ("\n## 验收标准（EARS-lite）\n\n"
               "- When 发起请求，则 返回 200（验：curl -sf localhost:8000/health）pass ✅\n")


def test_auto_reflow_pending_on_gate_pass(project, tmp_path, monkeypatch):
    """同清单过门禁 → 该 ref 未决 blocked 自动闭环；异 ref 不动（唯一策略）。"""
    led = tmp_path / "p.jsonl"
    monkeypatch.setenv("RG_PENDING_LEDGER", str(led))
    import importlib.util as ilu
    _L = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts", "lib"))
    spec = ilu.spec_from_file_location("pd-ar", os.path.join(_L, "pending.py"))
    pd = ilu.module_from_spec(spec)
    spec.loader.exec_module(pd)
    pd.add("P", "blocked", "⛔ 提交被拦 R1", ref="R1")
    pd.add("P", "blocked", "⛔ 提交被拦 R9", ref="R9")
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _M_ACC_PASS + _DC_OK)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0 and "自动回流 1 笔" in err
    s = pd.stats()
    assert s["auto_resolved"] == 1 and s["pending"] == 1  # R9 未被动


# ─── v1.73 验收解析宽松化（062：✅ 任意位置计勾） ────────────────

def test_acceptance_mark_anywhere_counts(project):
    """✅ 后拖文字（非行尾）计勾——056 两次被 endswith 咬的狗粮根治。"""
    _passing_runner(project)
    body = _M_FULL + (
        "\n## 验收标准（EARS-lite）\n\n"
        "- When 发起请求，则 返回 200（验：curl -sf localhost:8000/health）"
        "5/5 passed ✅\n" + _DC_OK)
    _write_manifest(project, body)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0  # 宽松化后计勾放行


def test_acceptance_mark_without_verify_still_blocks(project):
    """有 ✅ 但缺（验：命令）= 不完整判据，仍拦（防假勾）。"""
    _passing_runner(project)
    body = _M_FULL + (
        "\n## 验收标准（EARS-lite）\n\n"
        "- When 发起请求，则 返回 200 ✅ 好了\n")
    _write_manifest(project, body)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "验收未勾" in err


# ─── v1.85 测试结果缓存（074）────────────────────────

_ACC_OK = ("\n## 验收标准（EARS-lite）\n\n"
           "- When 发起请求，则 返回 200"
           "（验：python3 -m pytest test_smoke.py -q）✅\n"
           "\n## 深查节\n"  # 121：M 档 done 盖章用例公共自带（6.5b 在场性）
           "- 反问一·验证位错位：门禁与清单读同一文件无错位\n"
           "- 反问二·判据外推：消息措辞可抄性无断言接受\n"
           "- 反问三·心虚探测：解析鲁棒性未穷举接受\n")


def test_cache_hit_on_same_tree(project):
    """同树二次过门禁：跳全量（stderr ♻️）+事件 cached:true+cache_key 留痕。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    c1, e1, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert c1 == 0, e1
    assert "♻️" not in e1  # 首跑必是真跑
    _write_manifest(project, _M_FULL + _ACC_OK)  # 重置 done 戳（.regress 不入键）
    c2, e2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert c2 == 0, e2
    assert "♻️" in e2
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"]
    assert cp[-1].get("cached") is True and cp[-1].get("cache_key")
    assert cp[0].get("cached") is not True


def test_cache_miss_after_tree_change(project):
    """树变更（未跟踪测试文件内容变）→ 键变 → 未命中照常全量。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    c1, e1, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert c1 == 0 and "♻️" not in e1
    _write_manifest(project, _M_FULL + _ACC_OK)
    (project / "test_smoke.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    c2, e2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert c2 == 0 and "♻️" not in e2
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"]
    assert cp[-1].get("cached") is not True


def test_cache_env_off_bypasses(project, monkeypatch):
    """RG_TEST_CACHE=off：整体旁路，两次都真跑（行为同 v1.84）。"""
    monkeypatch.setenv("RG_TEST_CACHE", "off")
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    c1, e1, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert c1 == 0 and "♻️" not in e1
    _write_manifest(project, _M_FULL + _ACC_OK)
    c2, e2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert c2 == 0 and "♻️" not in e2


# ─── v1.86.2 归因修复（088：run8 双标本根治）─────────

def _write_manifest_named(project, name, body):
    (project / ".regress" / "manifests" / name).write_text(body, encoding="utf-8")


def test_attribution_picks_intersecting_manifest(project):
    """双活跃清单各声明不同文件：归因落交集者，另一清单不动（旧 mine[0] 必错）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)  # R1 声明 src/app.js，验收全勾
    (project / "src" / "other.js").write_text("y = 1\n", encoding="utf-8")
    _write_manifest_named(project, "R2.md", _M_FULL.replace(
        "id: R1", "id: R2").replace('file: "src/app.js"', 'file: "src/other.js"'))
    _stage(project, "src/app.js", "x = 2\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"
          and e.get("manifest_id")]
    assert cp[-1]["manifest_id"] == "R1"
    assert "status: done" in (project / ".regress" / "manifests" / "R1.md").read_text(
        encoding="utf-8")
    assert "in-progress" in (project / ".regress" / "manifests" / "R2.md").read_text(
        encoding="utf-8")
    assert any(e.get("event") == "note" and e.get("note") == "co_active"
               for e in read_history(project))


def test_planning_manifest_not_stamped(project):
    """planning（未临行）清单即使被归因也不接 done 盖章（084 标本兜底闸）。"""
    _passing_runner(project)
    body = ("---\nid: RP\nstatus: planning\ntier: S\nmode: quick\n"
            "rollback: git revert\nplanned_changes:\n  - id: F1\n    file: src/app.js\n"
            "actual_changes: []\n---\n")
    _write_manifest(project, body)
    _stage(project, "src/app.js", "x = 3\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    m = (project / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "status: planning" in m and "status: done" not in m
    assert any(e.get("event") == "note" and e.get("note") == "planning_not_stamped"
               for e in read_history(project))


def test_attribution_fallback_prefers_provisional(project):
    """无交集异常态：回退有 provisional 戳者（文件名倒序故意反排防旧序巧合）。"""
    _passing_runner(project)
    body_z = ("---\nid: ZC\nstatus: in-progress\ntier: S\nrollback: git revert\n"
              "planned_changes: []\nactual_changes: []\n---\n")
    body_a = ("---\nid: PD\nstatus: in-progress\ntier: S\n"
              "provisional:\n  at: '2026-09-21T00:00:00'\n  advisor: t\n"
              "rollback: git revert\nplanned_changes: []\n"
              "actual_changes:\n  - id: F1\n    file: src/app.js\n    note: x\n"
              "self_review:\n  计划外: 'src/app.js 计划外已看过'\n  调试残留: 无\n---\n")
    _write_manifest_named(project, "RZ.md", body_z)   # 文件名大=旧序 mine[0]
    _write_manifest_named(project, "RA.md", body_a)   # 有 provisional=新回退目标
    _stage(project, "src/app.js", "x = 9\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"
          and e.get("manifest_id")]
    assert cp[-1]["manifest_id"] == "PD"


def test_attribution_nested_repo_staging(project, tmp_path):
    """嵌套仓拓扑（088 拓扑补）：子仓暂存可见，交集归因到声明子仓路径的清单。"""
    import subprocess as sp
    _passing_runner(project)
    sub = project / "nested"
    (sub / "src").mkdir(parents=True)
    sp.run(["git", "init", "-q"], cwd=str(sub), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(sub), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(sub), check=True)
    (sub / "src" / "n.js").write_text("n = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(sub), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(sub), check=True)
    body = ("---\nid: RN\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "planned_changes:\n  - id: F1\n    file: src/n.js\n"
            "actual_changes: []\n---\n")
    _write_manifest_named(project, "RN.md", body)
    (sub / "src" / "n.js").write_text("n = 2\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(sub), check=True)  # 子仓暂存（工作区仓无暂存）
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"
          and e.get("manifest_id")]
    assert cp[-1]["manifest_id"] == "RN"


def test_attribution_generic_names_do_not_anchor(project, tmp_path):
    """103 相关性锚加固（run14 标本回放）：泛型双名（README+.gitignore）存在
    不构成相关——子仓陈旧暂存（src/math.js）不再混进 staged_list 拦工作区提交。"""
    import subprocess as sp
    _passing_runner(project)
    demo = project / "demo-project"
    (demo / "src").mkdir(parents=True)
    sp.run(["git", "init", "-q"], cwd=str(demo), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(demo), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(demo), check=True)
    (demo / "README.md").write_text("demo\n", encoding="utf-8")
    (demo / ".gitignore").write_text("x\n", encoding="utf-8")
    (demo / "src" / "math.js").write_text("m = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(demo), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(demo), check=True)
    (demo / "src" / "math.js").write_text("m = 2\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(demo), check=True)  # 陈旧暂存标本
    body = ("---\nid: RGEN\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "planned_changes:\n  - id: F1\n    file: README.md\n"
            "  - id: F2\n    file: .gitignore\n"
            "actual_changes: []\n---\n")
    _write_manifest_named(project, "RGEN.md", body)
    # 工作区零暂存：唯一可能的污染源=demo 陈旧暂存混入（修复前 math.js 会
    # 以未声明暂存身份拦下提交；修复后 demo 不相关→staged_list 空→放行）
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err


def test_attribution_staged_nongeneric_shallow_anchors(project, tmp_path):
    """103 C 析取：非泛型浅名恰为子仓当前暂存=暂存实配即相关（归因到声明清单）；
    README-only 因 C 护栏致盲是已接受稀有退化（FP1，fallback 兜底）。"""
    import subprocess as sp
    _passing_runner(project)
    sub = project / "tool"
    sub.mkdir(parents=True)
    sp.run(["git", "init", "-q"], cwd=str(sub), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(sub), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(sub), check=True)
    (sub / "setup.py").write_text("s = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(sub), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(sub), check=True)
    (sub / "setup.py").write_text("s = 2\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(sub), check=True)  # 恰为声明文件的暂存
    body = ("---\nid: RSH\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "planned_changes:\n  - id: F1\n    file: setup.py\n"
            "actual_changes: []\n---\n")
    _write_manifest_named(project, "RSH.md", body)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"
          and e.get("manifest_id")]
    assert cp[-1]["manifest_id"] == "RSH"


# ─── v1.87 复合暂存+提交形态机器拦（091：077/088 标本收口）─────────

def test_compound_stage_commit_blocks(project):
    """同一命令串既暂存又提交：拦（reason=compound_stage_commit）+教学消息。"""
    code, err, _ = run_guard("git add src/app.js && git commit -m 改动（R1）", project)
    assert code == 2 and "复合" in err and "分立" in err
    assert any(e.get("event") == "commit_blocked"
               and e.get("reason") == "compound_stage_commit"
               for e in read_history(project))


def test_pure_commit_not_caught_by_compound_rule(project):
    """纯提交命令：不触发本规则（走正常管线——此处表现为常规放行/常规拦，非复合拦）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    code, err, _ = run_guard("cd somewhere && git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert not any(e.get("reason") == "compound_stage_commit"
                   for e in read_history(project))


def test_heredoc_payload_not_false_positive(project):
    """heredoc 体内的暂存字样是文档文本：不误拦。"""
    cmd = ("cat > note.md <<'EOF'\n文档示例：先 git add 再提交的说明文字\nEOF\n"
           "&& git commit -m 改动（R1）")
    code, err, _ = run_guard(cmd, project)
    assert "复合" not in err


def test_quoted_payload_not_false_positive(project):
    """引号载荷里的暂存字样：不误拦。"""
    code, err, _ = run_guard('echo "run git add first" && git commit -m 改动（R1）', project)
    assert "复合" not in err


def test_commit_am_flag_blocks(project):
    """提交旗标含 a（-am 自动暂存）：同属复合形态，拦。"""
    code, err, _ = run_guard("git commit -am x", project)
    assert code == 2 and "复合" in err


def test_commit_amend_exempt(project):
    """--amend 复用既有暂存非变更：豁免（不触发复合规则）。"""
    code, err, _ = run_guard("git commit --amend -m x", project)
    assert "复合" not in err


def test_split_calls_end_to_end_passes(project):
    """分立两调用端到端：先暂存调用（非提交命令，门禁直接放行）再提交调用走全管线。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    code1, _, _ = run_guard("git add src/app.js", project)
    assert code1 == 0  # 非提交命令：不触发门禁
    _stage(project, "src/app.js", "x = 42\n")  # 真实暂存（独立调用语义）
    code2, err2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code2 == 0, err2


# ─── v1.87.1 提交信息三查（092：077 反谎报+溯源锚+尖括号）─────────

def test_message_no_ref_m_blocks(project):
    """M 档信息缺清单号（全 ID 与缩写均无）：拦 message_no_manifest_ref。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 2\n")
    code, err, _ = run_guard("git commit -m 改动说明", project)
    assert code == 2 and "清单号" in err
    assert any(e.get("event") == "commit_blocked"
               and e.get("reason") == "message_no_manifest_ref"
               for e in read_history(project))


def test_message_short_ref_passes(project):
    """缩写（R1）形态合法：放行（早查不拦，走全管线过）。
    v1.89.0（105）起 M 档须带行尾计数——「；1/1」=实测（单冒烟用例）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 3\n")
    code, err, _ = run_guard("git commit -m 改动（R1）说明；1/1", project)
    assert code == 0, err


def test_message_ml_no_count_blocks_105(project):
    """105 升硬位：M 档信息无任何 N/N 计数 → 拦 message_no_count_claim
    （沉默通过车道关闭——077 反谎报族的另一半）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 31\n")
    code, err, _ = run_guard("git commit -m 改动（R1）说明", project)
    assert code == 2 and "计数" in err
    assert any(e.get("event") == "commit_blocked"
               and e.get("reason") == "message_no_count_claim"
               for e in read_history(project))


def test_message_s_tier_no_count_passes_105(project):
    """S 档豁免：无计数放行（与清单号 S 豁免同构——轻量合法不破）。"""
    _passing_runner(project)
    body = ("---\nid: R1\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "planned_changes:\n  - id: F1\n    file: src/app.js\n"
            "actual_changes: []\n---\n")
    _write_manifest(project, body)
    _stage(project, "src/app.js", "x = 32\n")
    code, err, _ = run_guard("git commit -m 改动（R1）说明", project)
    assert code == 0, err


def test_message_revert_exempt_105(project):
    """Revert 前缀豁免：自动生成信息不因缺计数拦。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 33\n")
    code, err, _ = run_guard(
        'git commit -m "Revert 改动（R1）之前的提交"', project)
    assert code == 0, err


# ─── v1.90.1 载荷剥离进提交侦测（107：097 标本族根治）─────────

def test_heredoc_docwrite_not_gate_triggered(project):
    """heredoc 载荷含提交字样的文档写入：不触发门禁全量管线（097 标本
    ——heredoc 写测试代码曾触发全量跑+premature done 盖章）。"""
    code, err, _ = run_guard(
        "cat >> tests/doc.md << 'EOF'\n说明：跑 git commit -m 示例\nEOF",
        project)
    assert code == 0
    assert "正在运行测试" not in err  # 没进测试管线=真没触发


def test_heredoc_then_real_compound_still_caught(project):
    """正例：heredoc 体外真有 add+commit——门禁照触发、091 照拦。"""
    code, err, _ = run_guard(
        "cat >> d.md << 'EOF'\n文档内容 git commit 字样\nEOF\n"
        "git add d.md && git commit -m 改动（R1）", project)
    assert code == 2 and "复合" in err


# ─── v1.90.0 held-out 验收门接入（106：稳定性条件 1 补法）─────────

def test_heldout_skipped_for_docs_only(project):
    """文档批豁免：staged 不触 hooks/scripts → 束不跑（基线文件不出现
    =最硬的没跑证据）。"""
    _passing_runner(project)
    body = ("---\nid: R1\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "planned_changes:\n  - id: F1\n    file: README.md\n"
            "actual_changes: []\n---\n")
    _write_manifest(project, body)
    _stage(project, "README.md", "docs\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert not (project / ".regress" / "heldout-baseline.json").exists()


def test_heldout_runs_for_hooks_touch(project):
    """触及 hooks/ 的批：束跑且首冻（基线出现+八场景全过）——真束 ~15s。"""
    _passing_runner(project)
    body = ("---\nid: R1\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "planned_changes:\n  - id: F1\n    file: hooks/x.py\n"
            "actual_changes: []\n---\n")
    _write_manifest(project, body)
    _stage(project, "hooks/x.py", "h = 1\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    bp = project / ".regress" / "heldout-baseline.json"
    assert bp.exists()
    import json as _j
    data = _j.loads(bp.read_text(encoding="utf-8"))
    assert len(data["outcomes"]) == 18  # 批135：束 14→18（fail-closed 四场景）
    assert all(v == "pass" for v in data["outcomes"].values())


def test_message_count_mismatch_blocks_077_replay(project):
    """077 回放：行尾「；N/N」与实测不符 → 拦 message_count_mismatch。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 4\n")
    code, err, _ = run_guard("git commit -m 改动（R1）：宣称；5/5", project)
    assert code == 2 and "不符" in err
    assert any(e.get("event") == "commit_blocked"
               and e.get("reason") == "message_count_mismatch"
               for e in read_history(project))


def test_message_count_match_passes(project):
    """行尾「；1/1」与实测相符：放行。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 5\n")
    code, err, _ = run_guard("git commit -m 改动（R1）：x；1/1", project)
    assert code == 0, err


def test_message_unmarked_count_warns_only(project):
    """非行尾 N/N（作用域计数）：告警留痕不拦（090 场景不误伤）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 6\n")
    code, err, _ = run_guard('git commit -m "改动（R1）清单健康 59/59 中部"', project)
    assert code == 0, err
    assert any(e.get("event") == "note"
               and e.get("note") == "message_count_claim"
               for e in read_history(project))


def test_message_angle_bracket_blocks(project):
    """信息含尖括号：全档拦（运营实证：重定向误判+发布风险）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 7\n")
    code, err, _ = run_guard("git commit -m 改动（R1）含<x>形态", project)
    assert code == 2 and "尖括号" in err
    assert any(e.get("event") == "commit_blocked"
               and e.get("reason") == "message_angle_bracket"
               for e in read_history(project))


def test_message_checks_skip_no_manifest_lane(project):
    """无归因清单（done 终态）：三查全不触发——尖括号信息照常放行。"""
    _passing_runner(project)
    _write_manifest(project, "---\nid: R1\nstatus: done\ntier: M\nrollback: r\n"
                    "planned_changes: []\nactual_changes: []\n---\n")
    code, err, _ = run_guard("git commit -m 随便含<x>的信息", project)
    assert code == 0, err


def test_message_ref_with_note_m_passes(project):
    """（R1，附注）前缀形态 M 档放行（097：096 发布道活体的门禁侧同款）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 8\n")
    code, err, _ = run_guard('git commit -m "改动（R1，附注说明）x；1/1"', project)
    assert code == 0, err
    assert not any(e.get("reason") == "message_no_manifest_ref"
                   and e.get("event") == "commit_blocked"
                   for e in read_history(project))


# ─── 4.8 文档交付判据四件套（v1.92.6，117）──────────────

def _stage_final_doc(project, name, body, in_manifest=True):
    """造一个 staged 的定稿类/文档类 md，返回路径。"""
    import subprocess as sp
    d = project / "docs"
    d.mkdir(exist_ok=True)
    f = d / name
    f.write_text(body, encoding="utf-8")
    sp.run(["git", "add", str(f)], cwd=str(project), check=True)
    if in_manifest:
        (project / ".regress" / "manifests" / "R1.md").write_text(
            "---\nid: R1\nstatus: done\n"
            f"planned_changes: ['docs/{name}']\n---\n", encoding="utf-8"
        )
    return f


_PAD = "正文内容行。\n" * 35  # ≥30 行新增


def test_docgate_blocks_final_doc_missing_all(project):
    """定稿类 md 四件全缺 → 拦（docgate_missing）。"""
    _stage_final_doc(project, "物联网卡-需求定稿-v1.md",
                     "# 需求\n" + _PAD)
    code, err, _ = run_guard("git commit -m 文档（R1）", project)
    assert code == 2, f"四件全缺应拦, exit={code}"
    assert "docgate" in err or "交付判据" in err


def test_docgate_passes_four_present(project):
    """f77a 形定稿（四件全有）→ 过 docgate 且整门禁放行。"""
    body = ("# 需求定稿\n" + _PAD
            + "\n## 验收要点\n1. 功能可用\n"
            + "\n## 附录 A：与原始需求稿的差异说明\n改了优先级\n"
            + "\n## 附录 B：厂商接口信息索引\n见接口文档\n"
            + "\n## 边界\n不做的事：存量回填\n")
    _stage_final_doc(project, "物联网卡-需求定稿-v1.md", body)
    code, err, _ = run_guard("git commit -m 文档（R1）", project)
    assert code == 0, f"四件全有应放行, exit={code}, err={err[-300:]}"


def test_docgate_two_present_no_required_blocks(project):
    """在场 2 件但必需件（验证节/一手来源）全缺 → 拦（顾问硬约束）。"""
    body = "# 方案\n" + _PAD + "\n附录：差异说明\n\n边界：不做回填\n"
    _stage_final_doc(project, "接入方案-需求定稿-v1.md", body)
    code, err, _ = run_guard("git commit -m 文档（R1）", project)
    assert code == 2
    assert "必需件" in err or "docgate" in err


def test_docgate_small_change_not_triggered(project):
    """定稿类 md 小改（新增行不足 30）→ 不触发（防错别字修改摩擦）。"""
    d = project / "docs"
    d.mkdir(exist_ok=True)
    f = d / "物联网卡-需求定稿-v1.md"
    # 先入库一版
    import subprocess as sp
    f.write_text("初始化基线\n" + _PAD, encoding="utf-8")
    sp.run(["git", "add", str(f)], cwd=str(project), check=True)
    sp.run(["git", "-c", "user.email=t@t.com", "-c", "user.name=t",
            "commit", "-q", "-m", "基线"], cwd=str(project), check=True)
    f.write_text("初始化基线改\n" + _PAD, encoding="utf-8")  # 新增 1 行
    sp.run(["git", "add", str(f)], cwd=str(project), check=True)
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: done\n"
        "planned_changes: ['docs/物联网卡-需求定稿-v1.md']\n---\n", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 文档（R1）", project)
    assert code == 0, f"小改不触发, exit={code}, err={err[-200:]}"


def test_docgate_env_escape(project):
    """四件全缺 + REGRESS_DOCGATE=off → 不因 docgate 拦。"""
    _stage_final_doc(project, "物联网卡-需求定稿-v1.md",
                     "# 需求\n" + _PAD)
    code, err, _ = run_guard("git commit -m 文档（R1）", project,
                             extra_env={"REGRESS_DOCGATE": "off"})
    assert "docgate" not in err and "交付判据" not in err


def test_docgate_non_final_outside_docs_not_triggered(project):
    """根目录大改 md（非定稿名且不在 docs/）→ 不触发（零误伤负例）。"""
    import subprocess as sp
    f = project / "NOTES.md"
    f.write_text("# 笔记\n" + _PAD, encoding="utf-8")
    sp.run(["git", "add", str(f)], cwd=str(project), check=True)
    (project / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: done\nplanned_changes: ['NOTES.md']\n---\n", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 笔记（R1）", project)
    assert code == 0, f"非定稿类不触发, exit={code}, err={err[-200:]}"


# ─── 6.5b 深查在场性（v1.93.0，121）──────────────────

_M_ACC_DONE = "\n## 验收标准（EARS-lite）\n\n- When x，则 y（验：echo ok）✅\n"

_DC_BODY = (
    "\n## 深查节\n"
    "- 反问一·验证位错位：门禁跑部署位而清单在项目位，读同一文件无错位\n"
    "- 反问二·判据外推：拦截消息三问原文可抄性靠措辞设计无断言\n"
    "- 反问三·心虚探测：解析对全角标点与黑名单外字符鲁棒性未穷举\n")


def test_deepcheck_missing_blocks(project):
    """M 档 done 盖章：验收全勾但缺深查节 → 拦（deepcheck_missing）。"""
    _passing_runner(project)
    _stage(project, "src/app.js", "x = 2\n")
    _write_manifest(project, _M_FULL + _M_ACC_DONE)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "深查" in err, f"缺深查应拦, exit={code}"
    assert any(e.get("reason") == "deepcheck_missing"
               for e in read_history(project))


def test_deepcheck_placeholder_answer_blocks(project):
    """深查节在场但反问三答案占位（N/A）→ 拦。"""
    _passing_runner(project)
    _stage(project, "src/app.js", "x = 2\n")
    _write_manifest(project, _M_FULL + _M_ACC_DONE + (
        "\n## 深查节\n"
        "- 反问一·验证位错位：门禁读清单同目录一致\n"
        "- 反问二·判据外推：消息措辞已覆盖\n"
        "- 反问三·心虚探测：N/A\n"))
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "占位" in err


def test_deepcheck_full_passes_gate(project):
    """三问各一行实答 → 深查通过（后续流程正常）。"""
    _passing_runner(project)
    _stage(project, "src/app.js", "x = 2\n")
    _write_manifest(project, _M_FULL + _M_ACC_DONE + _DC_BODY)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "深查" not in err, f"深查不应拦: {err[-200:]}"


def test_deepcheck_s_tier_exempt(project):
    """S 档无深查节 → 不拦（分层豁免）。"""
    _passing_runner(project)
    _stage(project, "src/app.js", "x = 2\n")
    _write_manifest(project, _M_FULL.replace("tier: M", "tier: S")
                    + _M_ACC_DONE)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert "深查" not in err


# ─── v1.94.0（122）：2.9 纠正未处置留痕——record-only 环境级 ───

def _journal_correction(project, ts, kind="user_correction", **extra):
    jd = project / ".regress" / "journal"
    jd.mkdir(parents=True, exist_ok=True)
    ev = {"ts": ts, "kind": kind, "session": "s-test"}
    ev.update(extra)
    with open(jd / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def test_correction_unreviewed_records_but_passes(project):
    """pending 纠正>0：history 落 correction_unreviewed + stderr 附注，但 exit 0
    （record-only——后续 held-out/验收/深查检查不得被短路）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 2\n")
    _journal_correction(project, "2026-09-24T11:12:54", excerpt="每一个文档你都单独审查")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert any(e.get("event") == "correction_unreviewed"
               for e in read_history(project))
    assert "纠正" in err and "不拦" in err


def test_correction_loop_env_off(project):
    """逃生阀：RG_CORRECTION_LOOP=off 不留痕。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 3\n")
    _journal_correction(project, "2026-09-24T11:12:54", excerpt="x")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project,
                             extra_env={"RG_CORRECTION_LOOP": "off"})
    assert code == 0, err
    assert not any(e.get("event") == "correction_unreviewed"
                   for e in read_history(project))


def test_correction_loop_config_off(project):
    """逃生阀：config correction_loop.enabled=false 不留痕。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 4\n")
    _journal_correction(project, "2026-09-24T11:12:54", excerpt="x")
    cfg = project / ".regress" / "config.json"
    cfg.write_text('{"strict": true, "correction_loop": {"enabled": false}}',
                   encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert not any(e.get("event") == "correction_unreviewed"
                   for e in read_history(project))


def test_correction_probe_scoped_and_deduped(project):
    """批239：探针只看本会话的纠正，且未处置集合没变不重复留痕。

    标本：此前是全项目、每次提交一条——真实项目 T 根 1030 条事件、占提交的
    61%，子包层每次放行伴随 2.5 条：同一条老纠正被重复记了几百遍，附注每次
    提交都在响。"""
    me = {"CLAUDE_SESSION_ID": "sess-me"}
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    # 别的会话欠的纠正：不记到本会话头上
    _journal_correction(project, "2026-09-24T11:00:00", excerpt="x", session="sess-other")
    _stage(project, "src/app.js", "x = 6\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project, extra_env=me)
    assert code == 0, err
    assert not any(e.get("event") == "correction_unreviewed"
                   for e in read_history(project))

    def probes():
        return [e for e in read_history(project)
                if e.get("event") == "correction_unreviewed"]

    # 本会话欠了一条：第一次留痕、打印附注
    _journal_correction(project, "2026-09-24T11:12:54", excerpt="y", session="sess-me")
    _stage(project, "src/app.js", "x = 7\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project, extra_env=me)
    assert code == 0, err
    assert len(probes()) == 1 and probes()[0]["n"] == 1
    assert "纠正未处置" in err
    # 未处置集合没变：不再留痕、不再打印附注
    _stage(project, "src/app.js", "x = 8\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project, extra_env=me)
    assert code == 0, err
    assert len(probes()) == 1 and "纠正未处置" not in err
    # 又欠了一条：集合变了，再记一次（条数跟着变）
    _journal_correction(project, "2026-09-24T11:40:00", excerpt="z", session="sess-me")
    _stage(project, "src/app.js", "x = 9\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project, extra_env=me)
    assert code == 0, err
    assert [p["n"] for p in probes()] == [1, 2]
    assert probes()[1]["scope"].startswith("session:")


def test_correction_probe_dedupe_spots_same_count_new_content(project):
    """去重键是整个未处置集合的指纹，不是「条数加时间戳」——一条老纠正被处置、
    同时来了一条新纠正，条数没变但欠的东西变了，必须再记。"""
    me = {"CLAUDE_SESSION_ID": "sess-me"}
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _journal_correction(project, "2026-09-24T11:12:54", excerpt="y", session="sess-me")
    _stage(project, "src/app.js", "x = 6\n")
    run_guard("git commit -m 改动（R1）；1/1", project, extra_env=me)
    _journal_correction(project, "2026-09-24T11:13:00", kind="correction_disposition",
                        how="self", upto="2026-09-24T11:12:54", session="sess-me")
    _journal_correction(project, "2026-09-24T11:40:00", excerpt="z", session="sess-me")
    _stage(project, "src/app.js", "x = 7\n")
    run_guard("git commit -m 改动（R1）；1/1", project, extra_env=me)
    probes = [e for e in read_history(project)
              if e.get("event") == "correction_unreviewed"]
    assert [p["n"] for p in probes] == [1, 1]
    assert probes[0]["fp"] != probes[1]["fp"]


def test_correction_acked_not_recorded(project):
    """处置后（高水位盖过纠正）不再留痕——闭环的清零半边。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 5\n")
    _journal_correction(project, "2026-09-24T11:12:54", excerpt="x")
    _journal_correction(project, "2026-09-24T11:30:00",
                        kind="correction_disposition",
                        how="advisor", upto="2026-09-24T11:30:00")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert not any(e.get("event") == "correction_unreviewed"
                   for e in read_history(project))


# ─── v2.8.40（批243）：修 bug 的批次不带回归测试——只提示不拦 ──────────

def _bugfix_manifest(with_test):
    body = _M_FULL.replace("id: R1", "id: R1\nrequirement: 修复登录超时问题")
    if with_test:
        body = body.replace(
            '    type: method-logic\nactual_changes: []',
            '    type: method-logic\n  - id: F2\n    file: "tests/test_login.py"\n'
            '    type: test\nactual_changes: []')
    return body


def test_bugfix_without_test_is_nudged_not_blocked(project):
    """需求写着修 bug、暂存里没有测试文件：一行提示加一条留痕，提交照常走完。"""
    _passing_runner(project)
    _write_manifest(project, _bugfix_manifest(False) + _ACC_OK)
    _stage(project, "src/app.js", "x = 2\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert "修 bug" in err and "暂存里没有测试文件" in err and "不拦" in err
    assert any(e.get("event") == "note" and e.get("note") == "bugfix_without_test"
               for e in read_history(project))


def test_bugfix_nudge_silent_when_test_staged(project):
    """带了测试文件，或者需求根本不是修 bug：不提示。"""
    _passing_runner(project)
    _write_manifest(project, _bugfix_manifest(True) + _ACC_OK)
    (project / "tests").mkdir()
    (project / "tests" / "test_login.py").write_text("def test_ok():\n    assert True\n",
                                                     encoding="utf-8")
    _stage(project, "src/app.js", "x = 3\n")
    _stage(project, "tests/test_login.py", "def test_ok():\n    assert True\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；2/2", project)   # 夹具 1 条 + 新测试 1 条
    assert code == 0, err
    assert "修 bug" not in err
    # 需求里没有修 bug 的字样：把上一段留下的测试撤出暂存并删掉，再提交一次
    import subprocess as sp
    sp.run(["git", "reset", "-q"], cwd=str(project), check=True)
    (project / "tests" / "test_login.py").unlink()
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 4\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert "修 bug" not in err


# ─── v1.95.0（123）：跳过不算通过——分母收编+盖章拦截 ───

def _skipping_runner(project):
    """一个过+一个跳的 pytest 现场（外部评审实证洞的活体形态）。"""
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (project / "test_smoke.py").write_text(
        "import pytest\n"
        "def test_ok():\n    assert True\n"
        "@pytest.mark.skip(reason='batch123 specimen')\n"
        "def test_skip():\n    assert False\n",
        encoding="utf-8")


def test_skip_claimed_full_blocked_by_count(project):
    """『1 passed, 1 skipped』+ 行尾宣称『；1/1』→ 既有对账拦（实测 1/2）。"""
    _skipping_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 9\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "1/2" in err  # 分母含 skipped 后对账天然拦


def test_done_with_skips_blocks(project):
    """计数诚实（；1/2）但 M 档盖章 done 时有 skipped → 拦（done_with_skips）。"""
    _skipping_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 10\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/2", project)
    assert code == 2 and "盖章 done 但套件存在 1 个 skipped" in err
    assert any(e.get("reason") == "done_with_skips" for e in read_history(project))
    assert "跳过不是通过" in err


def test_allow_skips_escape_passes(project):
    """逃生阀：config test_runner.allow_skips=true → 放行且留痕 skipped。"""
    _skipping_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 11\n")
    cfg = project / ".regress" / "config.json"
    cfg.write_text('{"strict": true, "test_runner": {"allow_skips": true}}',
                   encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/2", project)
    assert code == 0, err
    assert "1 skipped" in err and "留痕" in err
    assert any(e.get("note") == "test_skipped_present" for e in read_history(project))


def test_s_tier_skip_note_only(project):
    """S 档：无行尾计数（豁免）→ skipped 只留痕不拦。"""
    _skipping_runner(project)
    _write_manifest(project, _M_FULL.replace("tier: M", "tier: S") + _ACC_OK)
    _stage(project, "src/app.js", "x = 12\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert "skipped" in err  # 可见性注记在场


# ─── 批148：blast-radius 影响面门禁（通用阶梯默认） ────────────────

_BR_CFG = ('{"strict": true, "blast_radius": {"high_impact": '
           '["packages/contracts/**"], "units": ["apps/*", "packages/*"]}}')


def _br_setup(project, files, manifest_body=None, cfg=_BR_CFG, ws=None):
    """批148 公共夹具：配置+可选工作区文件+清单覆写+staged。"""
    if cfg is not None:
        (project / ".regress" / "config.json").write_text(cfg, encoding="utf-8")
    if ws is not None:
        (project / "pnpm-workspace.yaml").write_text(
            "packages:\n" + "".join(f"  - {p}\n" for p in ws), encoding="utf-8")
    if manifest_body is not None:
        _write_manifest(project, manifest_body)
    for rel in files:
        _stage(project, rel, "z = 1\n")


def _m_br(scope, extra_files=("apps/ops-web/y.ts", "packages/contracts/c.ts")):
    """M 档清单（impact_scope 按需注入；apps/web/x.ts 恒在 planned）。"""
    acs = "\n".join(f'  - {{id: F{i + 2}, file: "{f}"}}'
                    for i, f in enumerate(extra_files))
    return (f"---\nid: R1\nstatus: in-progress\ntier: M\n"
            f"rollback: git revert 即回滚\n"
            f"self_review:\n  计划外: 无\n  调试残留: 无\n"
            f"understood_intent:\n  复述: \"blast-radius 门禁步\"\n"
            f"  边界: \"做检测步；不做项目侧配置\"\n  判据: \"验收第1条\"\n"
            f"scan:\n  entry: \"pre_commit_guard 批148 节\"\n"
            f"  test: \"pytest -q\"\n  card: \"提交门禁层\"\n"
            f"planned_changes:\n  - id: F1\n    file: \"apps/web/x.ts\"\n"
            f"    type: method-logic\n"
            f"actual_changes:\n{acs}\n"
            f"impact_scope: [{', '.join(scope)}]\n---\n")


_S_BR = ("---\nid: R1\nstatus: in-progress\ntier: S\n"
         "rollback: git revert 即回滚\n"
         "self_review:\n  计划外: 无\n  调试残留: 无\n"
         "planned_changes:\n  - {id: F1, file: \"apps/web/x.ts\"}\n"
         "actual_changes:\n  - {id: F2, file: \"apps/ops-web/y.ts\"}\n---\n")


def test_blast_tier_floor_blocks(project):
    """显式配置+跨2单元+清单无 tier → tier_floor 拦（EARS 第1条）。"""
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"])  # 夹具 R1 无 tier
    code, err, _ = run_guard("git commit -m 改动", project)
    assert code == 2 and "影响面地板" in err
    assert any(e.get("reason") == "blast_radius_tier_floor"
               for e in read_history(project))


def test_blast_no_manifest_blocks(project):
    """显式配置触发但无活跃清单 → no_manifest 拦（先于 no_active_manifest 放行）。"""
    (project / ".regress" / "manifests" / "R1.md").unlink()
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"])
    code, err, _ = run_guard("git commit -m 改动", project)
    assert code == 2 and "无活跃清单" in err
    assert any(e.get("reason") == "blast_radius_no_manifest"
               for e in read_history(project))


def test_blast_scope_missing_blocks(project):
    """M 档清单缺 impact_scope 声明 → scope_missing 拦。"""
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"],
              manifest_body=_m_br([]))
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 2 and "impact_scope" in err
    assert any(e.get("reason") == "blast_radius_scope_missing"
               for e in read_history(project))


def test_blast_scope_mismatch_blocks(project):
    """声明未覆盖第二单元 → scope_mismatch 拦（声明面须 ⊇ 触碰面）。"""
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"],
              manifest_body=_m_br(["apps/web"]))
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 2 and "未覆盖" in err
    assert any(e.get("reason") == "blast_radius_scope_mismatch"
               for e in read_history(project))


def test_blast_enforce_pass_records_note(project):
    """M 档+impact_scope 覆盖全部检出单元 → 放行+blast_radius_passed 入档。"""
    _passing_runner(project)
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"],
              manifest_body=_m_br(["apps/web", "apps/ops-web"]) + _ACC_OK)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert any(e.get("note") == "blast_radius_passed"
               for e in read_history(project))


def test_blast_hint_without_config(project):
    """无配置+工作区文件自动推导跨2单元 → 仅警示不拦（零配置不强迫）。"""
    _passing_runner(project)
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"], cfg=None,
              ws=["apps/*", "packages/*"], manifest_body=_S_BR)
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert any(e.get("note") == "blast_radius_hint"
               for e in read_history(project))
    assert "横跨" in err and "blast_radius" in err


def test_blast_deletion_warns(project):
    """高影响路径 staged 删除 → blast_radius_deletion 留痕警示（不拦）。"""
    import subprocess as sp
    _passing_runner(project)
    (project / ".regress" / "config.json").write_text(_BR_CFG, encoding="utf-8")
    (project / "packages" / "contracts").mkdir(parents=True, exist_ok=True)
    (project / "packages" / "contracts" / "old.ts").write_text(
        "old\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(project), check=True)
    sp.run(["git", "commit", "-q", "-m", "contracts-init"],
           cwd=str(project), check=True)
    sp.run(["git", "rm", "-q", "packages/contracts/old.ts"],
           cwd=str(project), check=True)
    _stage(project, "apps/web/x.ts", "z = 1\n")
    _write_manifest(project, _m_br(["apps/web", "packages/contracts"],
                                   extra_files=("packages/contracts/old.ts",))
                    + _ACC_OK)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert any(e.get("note") == "blast_radius_deletion"
               for e in read_history(project))
    assert "只扩不缩" in err


def test_blast_inert_without_config_or_ws(project):
    """未配置且无工作区文件 → 完全惰性（行为与现版逐位一致）。"""
    _passing_runner(project)
    _br_setup(project, ["apps/web/x.ts"], cfg=None, manifest_body=_S_BR)
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert not any(str(e.get("note") or e.get("reason") or "").startswith(
        "blast_") for e in read_history(project))


def test_blast_bypass_escapes(project):
    """bypass 窗口先短路——影响面检查可逃（人裁阀语义回归钉）。"""
    (project / ".regress" / "config.json").write_text(
        '{"strict": true, "bypass_until": "2099-01-01T00:00:00", '
        '"blast_radius": {"high_impact": ["packages/contracts/**"], '
        '"units": ["apps/*", "packages/*"]}}', encoding="utf-8")
    (project / ".regress" / "manifests" / "R1.md").unlink()
    _stage(project, "apps/web/x.ts", "z = 1\n")
    _stage(project, "apps/ops-web/y.ts", "z = 1\n")
    code, err, _ = run_guard("git commit -m 改动", project)
    assert code == 0, err  # bypass 放行+警示
    assert any(e.get("event") == "bypass_used" for e in read_history(project))
    assert not any(e.get("reason") == "blast_radius_no_manifest"
                   for e in read_history(project))


def test_blast_bad_config_inert(project):
    """配置节类型异常（非对象）→ 惰性跳过+stderr 注记。"""
    _passing_runner(project)
    _br_setup(project, ["apps/web/x.ts", "apps/ops-web/y.ts"],
              cfg='{"strict": true, "blast_radius": "oops"}',
              manifest_body=_S_BR)
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert "须为对象" in err
    assert not any(str(e.get("note") or "").startswith("blast_")
                   for e in read_history(project))


def test_br_pure_helpers(tmp_path):
    """FP2 锁：glob 语义/单元展开/嵌套 monorepo 前缀/阶梯判定纯函数。"""
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("pcg_br", GUARD)
    g = ilu.module_from_spec(spec)
    spec.loader.exec_module(g)
    assert g._br_path_matches("a/b/c.ts", "a/**")
    assert not g._br_path_matches("x/b/c.ts", "a/**")
    assert g._br_units(["apps/*", "pkgs/core/**"],
                       ["apps/web/x.ts", "pkgs/core/y.ts", "other/z.ts"]) == \
        ["apps/web", "pkgs/core"]
    # 嵌套 monorepo（dap 标本形态）：工作区文件在 staged 首段目录下
    ws_dir = tmp_path / "dap"
    ws_dir.mkdir()
    (ws_dir / "pnpm-workspace.yaml").write_text(
        "packages:\n  - apps/*\n", encoding="utf-8")
    assert g._br_workspace_patterns(str(tmp_path), ["dap/apps/web/x.ts"]) == \
        ["dap/apps/*"]
    # 阶梯判定：无配置+无工作区命中=None；配置类型异常=None
    assert g._blast_radius_evaluate({}, str(tmp_path), ["a.ts"]) is None
    assert g._blast_radius_evaluate({"blast_radius": "x"}, str(tmp_path), []) is None


# ─── 批151：验收打磨（门禁召回段影子前缀直接测试） ────────────────

def test_recall_hint_shadow_prefix(project):
    """影子条目在门禁召回段带 🔬 前缀（EARS 批150 第6条第二面的直接锁）。"""
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("pcg151", GUARD)
    g = ilu.module_from_spec(spec)
    spec.loader.exec_module(g)
    import json as _json
    key = g.__dict__.get("hashlib") or __import__("hashlib")
    sig = "test_failed 复合命令测试失败影子规律"
    k = key.sha1(sig.encode()).hexdigest()[:12]
    (project / ".regress" / "rules-ledger.json").write_text(_json.dumps({
        k: {"sig": sig, "captured_at": "2026-10-01", "last_hit": "2026-10-20",
            "hits": 4, "occurrences": 0, "lifecycle": "shadow"}}),
        encoding="utf-8")
    g._NOTIFY_STATE["project_dir"] = str(project)
    hint = g._recall_hint("test_failed", "复合命令测试失败现场 " + "细节" * 30)
    assert "🔬" in hint and sig[:60] in hint, "影子前缀未注入召回段"
    # curated 条目不带前缀（负采样）
    (project / ".regress" / "rules-ledger.json").write_text(_json.dumps({
        k: {"sig": sig, "captured_at": "2026-10-01", "last_hit": "2026-10-20",
            "hits": 4, "occurrences": 0, "lifecycle": "curated"}}),
        encoding="utf-8")
    hint2 = g._recall_hint("test_failed", "复合命令测试失败现场 " + "细节" * 30)
    assert sig[:60] in hint2 and "🔬" not in hint2


# ─── 批153：S 档验收一行 hint（可见性机器位，不拦） ────────────────

def test_s_tier_acc_hint_warns(project):
    """S 档盖章零判据行 → commit_warned hint 留痕，exit 0（豁免≠零可见性）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL.replace("tier: M", "tier: S"))
    _stage(project, "src/app.js", "x = 21\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert any(e.get("note") == "s_tier_no_acceptance_hint"
               for e in read_history(project))
    assert "验收判据行" in err


def test_s_tier_acc_one_line_no_warn(project):
    """S 档含单行判据（（验：命令））→ 无 hint。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL.replace("tier: M", "tier: S")
                    + "\n## 验收标准\n\n- When 提交过门禁，则 放行"
                    "（验：pytest -q）✅\n")
    _stage(project, "src/app.js", "x = 22\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert not any(e.get("note") == "s_tier_no_acceptance_hint"
                   for e in read_history(project))


def test_quick_acc_exempt_no_warn(project):
    """quick 模式零判据 → 无 hint（已有 locked 脆弱点轨道，不叠加）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL.replace("tier: M", "tier: S")
                    .replace("status: in-progress",
                             "status: in-progress\nmode: quick"))
    _stage(project, "src/app.js", "x = 23\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert not any(e.get("note") == "s_tier_no_acceptance_hint"
                   for e in read_history(project))


# ─── 批155：tier fail-closed（缺失/非法视为 M，堵滑网） ────────────────

def test_tier_missing_assumed_m_blocks_scan(project):
    """无 tier 清单提交 → 按 M 处理（规则A 拦）——fail-open 洞钉死。"""
    _passing_runner(project)
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\n"
                            "rollback: git revert 即回滚\n"
                            "planned_changes: []\nactual_changes: []\n---\n")
    _stage(project, "src/app.js", "x = 31\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "scan" in err
    evs = read_history(project)
    assert any(e.get("note") == "tier_missing_assumed_m" for e in evs)
    assert any(e.get("reason") == "scan_missing" for e in evs)


def test_tier_invalid_assumed_m(project):
    """非法 tier（X）→ 同样视为 M。"""
    _passing_runner(project)
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: X\n"
                            "rollback: git revert 即回滚\n"
                            "planned_changes: []\nactual_changes: []\n---\n")
    _stage(project, "src/app.js", "x = 32\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert any(e.get("note") == "tier_missing_assumed_m"
               for e in read_history(project))


# ─── 批156：增量档端到端（opt-in 三态+对账豁免） ────────────────

_INCR_CFG = ('{"strict": true, "test_runner": {"incremental": true}, '
             '"test_cache": {"enabled": false}}')


def _incr_setup(project, srcs=("src/app.py",), tests=("tests/test_app.py",)):
    for f in list(srcs) + list(tests):
        p = project / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def test_ok():\n    assert True\n"
                     if f.startswith("tests/") else "x = 1\n", encoding="utf-8")
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (project / ".regress" / "config.json").write_text(_INCR_CFG,
                                                      encoding="utf-8")
    decl = "\n".join(f'  - {{id: F{i + 1}, file: "{f}"}}'
                      for i, f in enumerate(list(srcs) + list(tests)))
    _write_manifest(project,
                    "---\nid: R1\nstatus: in-progress\ntier: S\n"
                    "rollback: git revert 即回滚\nself_review:\n"
                    "  计划外: 无\n  调试残留: 无\n"
                    f"planned_changes:\n{decl}\nactual_changes: []\n---\n"
                    "\n## 验收标准\n\n- When 提交，则 放行（验：pytest -q）✅\n")
    for f in srcs:
        _stage(project, f, "x = 2\n")


def test_incremental_subset_run_and_event(project):
    """opt-in+全映射 → 子集跑（耗时骤降旁证=total 只计子集文件）+事件带
    incremental/subset+对账豁免 note。"""
    _incr_setup(project)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert "增量模式" in err
    evs = read_history(project)
    cp = [e for e in evs if e.get("event") == "commit_passed"]
    assert cp and cp[0].get("incremental") is True and cp[0].get("subset") == 1
    assert any(e.get("note") == "count_note_incremental" for e in evs)
    # 子集跑只收集 1 个测试文件——total 反映子集而非全套件
    assert cp[0].get("total") == 1


def test_incremental_unmapped_falls_full(project):
    """opt-in 但 staged 含无映射文件 → 全量现行为（事件无 incremental）。"""
    _passing_runner(project)  # 根级 test_smoke.py 无同名映射（src/app.py 有）
    (project / ".regress" / "config.json").write_text(_INCR_CFG,
                                                      encoding="utf-8")
    _write_manifest(project,
                    "---\nid: R1\nstatus: in-progress\ntier: S\n"
                    "rollback: git revert 即回滚\nself_review:\n"
                    "  计划外: 无\n  调试残留: 无\n"
                    'planned_changes:\n  - {id: F1, file: "src/app.py"}\n'
                    "actual_changes: []\n---\n"
                    "\n## 验收标准\n\n- When 提交，则 放行（验：pytest -q）✅\n")
    _stage(project, "src/app.py", "x = 3\n")   # tests/test_app.py 不存在
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"]
    assert cp and not cp[0].get("incremental")


def test_incremental_off_default_unchanged(project):
    """config 未开 → 逐位现行为（全量跑，无增量 stderr/事件）。"""
    _passing_runner(project)
    _write_manifest(project, _M_FULL.replace("tier: M", "tier: S"))
    _stage(project, "src/app.js", "x = 4\n")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)
    assert code == 0, err
    assert "增量模式" not in err
    cp = [e for e in read_history(project) if e.get("event") == "commit_passed"]
    assert cp and not cp[0].get("incremental")


# ─── 批157：周期校准位端到端 ──────────────────────────

_CALIB_CFG = ('{"strict": true, "test_runner": {"incremental": true, '
              '"full_every_n_commits": 2}, "test_cache": {"enabled": false}}')


def _rewind_r1(project):
    """双提交夹具：第一次提交会把清单盖 done → 回写 in-progress 使第二次
    提交仍走完整门禁（无活跃清单时门禁跳过测试=runner=none 路径）。"""
    decl = ('  - {id: F1, file: "src/app.py"}\n'
            '  - {id: F2, file: "tests/test_app.py"}')
    _write_manifest(project,
                    "---\nid: R1\nstatus: in-progress\ntier: S\n"
                    "rollback: git revert 即回滚\nself_review:\n"
                    "  计划外: 无\n  调试残留: 无\n"
                    f"planned_changes:\n{decl}\nactual_changes: []\n---\n"
                    "\n## 验收标准\n\n- When 提交，则 放行（验：pytest -q）✅\n")


def test_full_calibration_every_n(project):
    """N=2 双提交：第 1 次增量子集；第 2 次机会放弃子集跑全量——
    note=full_calibration、无 incremental 标记、计数对账不豁免
    （无 count_note_incremental）。"""
    _incr_setup(project)
    (project / ".regress" / "config.json").write_text(_CALIB_CFG,
                                                      encoding="utf-8")
    # 第 1 次提交：增量子集（机会数 0 → 0+1 mod 2 = 1 ≠ 0）
    code, err, _ = run_guard("git commit -m 改动一（R1）；1/1", project)
    assert code == 0, err
    assert "增量模式" in err and "校准位" not in err
    # 第 2 次提交：机会数 1 → 1+1 mod 2 = 0 → 校准全量
    _rewind_r1(project)
    _stage(project, "src/app.py", "x = 3\n")
    code, err, _ = run_guard("git commit -m 改动二（R1）；1/1", project)
    assert code == 0, err
    assert "校准位" in err and "增量模式" not in err
    cps = [e for e in read_history(project) if e.get("event") == "commit_passed"]
    assert len(cps) == 2
    assert cps[0].get("incremental") is True and cps[0].get("subset") == 1
    assert cps[1].get("incremental") is not True
    assert cps[1].get("note") == "full_calibration"
    assert cps[1].get("parallel") is None  # 未配并行=字段缺位(None)透传
    evs = read_history(project)
    # 豁免 note 只该出现在第 1 笔（增量）；第 2 笔全量对账走常规路径
    assert sum(1 for e in evs
               if e.get("note") == "count_note_incremental") == 1


def test_full_calibration_invalid_n_ignored(project):
    """N=1 无效（等价关增量，须显式别配）→ 恒子集现行为。"""
    _incr_setup(project)
    (project / ".regress" / "config.json").write_text(
        _CALIB_CFG.replace('"full_every_n_commits": 2',
                           '"full_every_n_commits": 1'), encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动一（R1）；1/1", project)
    assert code == 0, err
    assert "增量模式" in err and "校准位" not in err
    _rewind_r1(project)
    _stage(project, "src/app.py", "x = 3\n")
    code, err, _ = run_guard("git commit -m 改动二（R1）；1/1", project)
    assert code == 0, err
    assert "增量模式" in err and "校准位" not in err
    cps = [e for e in read_history(project) if e.get("event") == "commit_passed"]
    assert all(c.get("incremental") is True for c in cps)


def test_boundary_include_covers_staged_file(project):
    """批165（163 活体标本）：boundary.include 通配纳入提交门禁——Edit 面
    与提交面语义统一。此前分叉曾逼机械清理批逐条枚举 35 个测试文件入册。"""
    _passing_runner(project)
    base = ("---\nid: R1\nstatus: in-progress\ntier: S\n"
            "rollback: git revert 即回滚\n"
            "planned_changes:\n  - id: F1\n    file: src/app.js\n"
            "actual_changes: []\n---\n")
    _stage(project, "src/other.js", "x\n")  # 不在任何 file: 条目
    # 反向对照先行：无 include 时同文件必拦（证明本用例真的踩在通配路径上）
    _write_manifest(project, base)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code != 0 and "不在回归清单" in err
    _write_manifest(project, base.replace(
        "actual_changes: []",
        'boundary:\n  include:\n    - "src/**"\nactual_changes: []'))
    code2, err2, _ = run_guard("git commit -m 改动二（R1）；1/1", project)
    assert code2 == 0, err2


def test_string_tool_input_commit_blocked(project):
    """批168（demo 穿门回归钉）：字符串 tool_input 的 git commit 必拦——
    GLM/zai 通道 arguments 序列化为 JSON 字符串（会话 b948e95d seq229
    铁证），不物化则门禁判"非提交"放行=越界提交穿门。"""
    _passing_runner(project)
    _write_manifest(project, "---\nid: R1\nstatus: in-progress\ntier: S\n"
                             "rollback: git revert 即回滚\n"
                             "planned_changes:\n  - id: F1\n    file: src/app.js\n"
                             "actual_changes: []\n---\n")
    _stage(project, "evil.txt", "x\n")
    import json as _json
    payload = {"tool_name": "bash",
               "tool_input": _json.dumps(
                   {"command": "git commit -m 改动（R1）；1/1",
                    "description": "Commit staged"})}
    code, err, _ = run_guard(None, project, payload=payload) \
        if False else (None, None, None)
    # run_guard 只收命令串——用子进程直喂门禁（与桥的真实形态一致）
    import subprocess
    import sys
    import os
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
    r = subprocess.run(
        [sys.executable, "-E",
         os.path.join(os.path.dirname(__file__), "..", "hooks",
                      "scripts", "pre_commit_guard.py")],
        input=_json.dumps(payload), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
        timeout=300)
    assert r.returncode == 2 and "不在回归清单" in r.stderr


def test_fallback_attribution_skips_planning(project):
    """批178（055/056 标本）：归因回退不落 planning——交集归因无命中且无
    provisional 戳时，旧序回退抓文件名倒序首个，若那是 planning 清单（未临行、
    边界不含实施文件）必然 untracked 误拦；应优先非 planning 清单，其
    boundary.include 可正当覆盖 staged 文件（044 拼音计划实证的机制收口）。"""
    _passing_runner(project)
    # R2 文件名倒序在前 → mine_list[0]=R2(planning)：旧回退必中它
    _write_manifest_named(project, "R2.md",
        "---\nid: R2\nstatus: planning\ntier: S\n"
        "rollback: git revert\nplanned_changes: []\nactual_changes: []\n---\n")
    _write_manifest(project,
        "---\nid: R1\nstatus: in-progress\ntier: S\n"
        "rollback: git revert 即回滚\n"
        "planned_changes:\n  - id: F1\n    file: src/app.js\n"
        "boundary:\n  include:\n    - 'src/**'\n"
        "actual_changes: []\n---\n")
    _stage(project, "src/other.js", "x\n")  # 与两者 planned_changes 均无交集
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err


def test_monorepo_climb_terminates(tmp_path):
    """批191 根回溯终止：monorepo 上攀（.regress 在 git 根之上）须正常返回。

    旧判 while parent != "/" 在 Windows 盘符根 dirname("C:\\")=="C:\\"
    恒真 → 无限循环；POSIX 上本测试同时钉住"攀到顶能停"的通用语义
    （subprocess timeout=15 兜住挂死=测试红）。"""
    import subprocess as sp
    outer = tmp_path / "outer"
    inner = outer / "pkg" / "inner"
    (outer / ".regress" / "manifests").mkdir(parents=True)
    inner.mkdir(parents=True)
    sp.run(["git", "init", "-q"], cwd=inner, check=True, timeout=10)
    r = sp.run([sys.executable, GUARD], input="{}", capture_output=True,
               text=True, encoding="utf-8", errors="replace", timeout=15,
               env={**os.environ, "CLAUDE_PROJECT_DIR": str(inner)},
               cwd=inner)
    # 批206：cp1252 父进程下读线程吞异常致 stderr 恒空——[-300:] 断言恒真盲区，
    # 显式 encoding 后 stderr 内容才真实在场
    assert r.returncode in (0, 2), r.stderr[-300:]


# ─── 批217（sess_92ae8458 双清单咬错）：归因计分防通用件倾斜+平手取小边界 ───

def test_attribution_score_generic_files_excluded():
    """README/.regress 层文件不计分——通用件交集虚高不再抢归因。"""
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'hooks', 'scripts')))
    from pre_commit_guard import _attribution_score
    declared = {"src/a.py", "README.md", ".regress/journal/x"}
    n, _ = _attribution_score(declared, {"src/a.py", "README.md"})
    assert n == 1, "README 应排除，只数 src/a.py"
    n2, _ = _attribution_score(declared, {"README.md", ".regress/journal/x"})
    assert n2 == 0, "纯通用件交集=零分（旧裸交集=2 会抢走归因）"


def test_attribution_score_tie_reports_boundary_size():
    """平手时边界规模可辨——(score, size) 元组供调用方取更小者。"""
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'hooks', 'scripts')))
    from pre_commit_guard import _attribution_score
    wide = [f"f{i}.py" for i in range(9)] + ["src/x.py"]
    narrow = ["src/x.py", "y.py"]
    sw = _attribution_score(wide, {"src/x.py"})
    sn = _attribution_score(narrow, {"src/x.py"})
    assert sw[0] == sn[0] == 1 and sn[1] < sw[1], "同分但窄边界更小=平手胜者依据"


def test_attribution_score_zero_tie_deterministic_note():
    """批217 顾问①：score==0 平手由调用点 id 字典序终判（全序无磁盘序）——
    本测钉语义契约：纯通用件交集计分为 0，0 与 0 平手不在计分器层决胜。"""
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'hooks', 'scripts')))
    from pre_commit_guard import _attribution_score
    a = _attribution_score(["README.md"], {"README.md"})
    b = _attribution_score([".regress/x"], {"README.md"})
    assert a[0] == b[0] == 0, "纯通用件=双双零分，胜负归调用点字典序"


# ─── 批231（评审 P0-3 / 断线二根因三）──────────────────────

def test_no_test_runner_message_points_to_cmd_config_not_self_done(project):
    """无运行器的拦截话术不得再把「手动置 done」当出路。

    标本：真实项目 T 的工作区根探测不到运行器，拦截话术亲手把「置 done」教给
    模型——项目据此把「先置 done 再提交」写成了正式流程（根层 697 份 done 仅
    7 份门禁盖章）。出路改指 test_runner.cmd 显式声明与 quick 模式。"""
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert "手动确认无需测试" not in err
    assert "需改为 done" not in err, "括注里的「改成 done 才放行」同样是置 done 指令"
    assert "test_runner" in err and "cmd" in err
    assert "/regress-quick" in err
    events = read_history(project)
    assert any(e["event"] == "commit_blocked" and e.get("reason") == "no_test_runner"
               for e in events), "话术改了，拦截原因与留痕语义不变"


# ─── 批236（评审 P1-4）：bypass 窗口号与到期清理 ───────────

def test_bypass_used_carries_window_id(project):
    """bypass.py open 开的窗有身份——门禁放行落的事件带窗口号（台账重放靠它
    把每次放行归到窗口下）；放行警示写明还账方式。"""
    (project / ".regress" / "config.json").write_text(json.dumps({
        "strict": True, "bypass_until": "2099-01-01T00:00:00",
        "bypass_window": "b20261120090000-ab12", "bypass_reason": "热修"}),
        encoding="utf-8")
    (project / ".regress" / "manifests" / "R1.md").unlink()
    _stage(project, "src/app.js", "x = 2\n")
    code, err, _ = run_guard("git commit -m 改动", project)
    assert code == 0, err
    (used,) = [e for e in read_history(project) if e.get("event") == "bypass_used"]
    assert used["window"] == "b20261120090000-ab12"
    assert "还账" in err


def test_expired_bypass_cleanup_removes_side_keys(project):
    """到期清理把 bypass_until 与三个旁键一并摘掉（旁键留着=下一扇窗的身份错位）。"""
    (project / ".regress" / "config.json").write_text(json.dumps({
        "strict": True, "bypass_until": "2020-01-01T00:00:00",
        "bypass_window": "b-old", "bypass_reason": "旧窗", "bypass_session": "s1"}),
        encoding="utf-8")
    run_guard("git commit -m 改动（R1）；1/1", project)  # 会被别的理由拦下，清理照常发生
    cfg = json.loads((project / ".regress" / "config.json").read_text(encoding="utf-8"))
    assert cfg == {"strict": True}


def test_expire_bypass_keeps_newer_window(tmp_path):
    """锁内重读：门禁本轮开头读到的是到期值，但盘上已被别的会话开了新窗——不动它。
    此前读在开头、写在锁里：新窗被这份旧配置覆盖，窗口凭空消失。"""
    sys.path.insert(0, os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "hooks", "scripts")))
    from pre_commit_guard import _expire_bypass
    cfg_file = tmp_path / "config.json"
    newer = {"strict": True, "bypass_until": "2099-01-01T00:00:00",
             "bypass_window": "b-new", "bypass_reason": "新窗", "bypass_session": "s2"}
    cfg_file.write_text(json.dumps(newer), encoding="utf-8")
    _expire_bypass(str(cfg_file), "2020-01-01T00:00:00")
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == newer
    cfg_file.write_text(json.dumps(
        {**newer, "bypass_until": "2020-01-01T00:00:00"}), encoding="utf-8")
    _expire_bypass(str(cfg_file), "2020-01-01T00:00:00")
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == {"strict": True}


# ─── v2.8.43（批246）：门禁的视力 ──────────────────────────────
# 嵌套布局（.regress 在工作区根，代码是一级子仓）下，清单声明路径带仓前缀时
# （regress-guard/x）门禁按子仓相对路径（x）去认子仓，一个都认不出——暂存清单
# 恒空，越界检查、跨会话冲突、修 bug 提示、held-out 触发、增量映射全部对着空集判。
# 探针实证：子仓相对写法会拦清单外文件，带仓前缀的写法放行。真实工作区 211 份
# 清单全是带仓前缀的写法。批246 起提交所在仓恒并入暂存清单。

def _run_payload(payload, project_dir, cwd=None):
    """按给定载荷运行 guard（需要载荷 cwd 字段的形态用这个）。"""
    env = dict(os.environ)
    env.pop("CLAUDE_SESSION_ID", None)
    env.pop("ZCODE_SESSION_ID", None)
    env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    proc = subprocess.run(
        [sys.executable, GUARD], input=json.dumps(payload), capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(cwd or project_dir), timeout=60
    )
    return proc.returncode, proc.stderr, proc.stdout


def _nested(project, declared, files=("src/n.js",), cfg=None, requirement="改一处逻辑"):
    """嵌套布局：工作区根下一级子仓 nested。declared 是清单 RN 声明的文件
    （通常写带仓前缀的路径），files 是子仓里要暂存的文件（子仓相对）。"""
    import subprocess as sp
    _passing_runner(project)
    sub = project / "nested"
    (sub / "src").mkdir(parents=True)
    sp.run(["git", "init", "-q"], cwd=str(sub), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(sub), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(sub), check=True)
    (sub / "src" / "n.js").write_text("n = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(sub), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(sub), check=True)
    for rel in files:
        p = sub / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith(".py") and os.path.basename(rel).startswith("test_"):
            p.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        else:
            p.write_text("n = 2\n" if rel.endswith(".js") else "x = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(sub), check=True)
    body = ("---\nid: RN\nstatus: in-progress\ntier: S\nrollback: git revert\n"
            "requirement: " + requirement + "\nplanned_changes:\n")
    for i, f in enumerate(declared, 1):
        body += "  - id: F%d\n    file: %s\n" % (i, f)
    _write_manifest_named(project, "RN.md", body + "actual_changes: []\n---\n")
    config = {"strict": True}
    config.update(cfg or {})
    (project / ".regress" / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return sub


_NESTED_CMD = "git commit -m 改动（RN）；1/1"


def _notes(project, note):
    return [e for e in read_history(project) if e.get("note") == note]


def _passed(project):
    return [e for e in read_history(project)
            if e.get("event") == "commit_passed" and e.get("manifest_id")]


def test_vision_stray_file_in_prefixed_manifest_is_blocked(project):
    """清单写带仓前缀的路径，子仓里暂存了清单外的文件：门禁看得见，拦下并点名。
    修前：放行（探针实证）。"""
    import subprocess as sp
    sub = _nested(project, ["nested/src/n.js"], files=("src/n.js", "src/stray.js"))
    code, err, _ = run_guard(_NESTED_CMD, project, cwd=sub)
    assert code == 2 and "不在回归清单中" in err and "src/stray.js" in err, err
    assert "src/n.js" not in err.split("不在回归清单中")[-1][:200], "声明内的不点名"
    assert any(e.get("reason") == "untracked_files" for e in read_history(project))
    sp.run(["git", "reset", "-q"], cwd=str(sub), check=True)   # 清理暂存


def test_vision_declared_files_pass_and_attribute(project):
    """声明内的文件照常放行，并归因到声明它们的那份清单（另有一份什么都没声明的
    活跃清单在场）。"""
    sub = _nested(project, ["nested/src/n.js"])
    code, err, _ = run_guard(_NESTED_CMD, project, cwd=sub)
    assert code == 0, err
    assert _passed(project)[-1]["manifest_id"] == "RN"
    assert _passed(project)[-1].get("commit_repo") == "nested/", "留痕：这次提交看见了哪个仓"


def test_vision_other_manifest_prefix_gets_no_credit(project):
    """归一只剥提交所在仓自己的前缀：声明的是别的子仓的路径，不给记功。"""
    sub = _nested(project, ["other/src/n.js"])
    code, err, _ = run_guard(_NESTED_CMD, project, cwd=sub)
    assert code == 2 and "src/n.js" in err and "不在回归清单中" in err, err


def test_vision_unrelated_repo_staging_not_mixed_in(project):
    """提交所在仓之外还有别的仓留着暂存：不混进来（声明锚定的既有行为不变）。"""
    import subprocess as sp
    sub = _nested(project, ["nested/src/n.js"])
    demo = project / "demo"
    (demo / "src").mkdir(parents=True)
    sp.run(["git", "init", "-q"], cwd=str(demo), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(demo), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(demo), check=True)
    (demo / "src" / "math.js").write_text("m = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(demo), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(demo), check=True)
    (demo / "src" / "math.js").write_text("m = 2\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(demo), check=True)     # 陈旧暂存
    code, err, _ = run_guard(_NESTED_CMD, project, cwd=sub)
    assert code == 0, err
    assert "math.js" not in err


def test_vision_forms_cd_segment_and_payload_cwd(project):
    """提交位置的三种来法：载荷顶层 cwd、tool_input.cwd、命令里的 cd 段
    （进程工作目录停在工作区根时）。三种都要看见清单外的文件。"""
    sub = _nested(project, ["nested/src/n.js"], files=("src/n.js", "src/stray.js"))
    seen = []
    for payload in ({"tool_name": "Bash", "cwd": str(sub),
                     "tool_input": {"command": _NESTED_CMD}},
                    {"tool_name": "Bash",
                     "tool_input": {"command": _NESTED_CMD, "cwd": str(sub)}},
                    {"tool_name": "Bash",
                     "tool_input": {"command": "cd nested && " + _NESTED_CMD}}):
        code, err, _ = _run_payload(payload, project)          # 进程 cwd = 工作区根
        seen.append(code == 2 and "src/stray.js" in err)
    assert seen == [True, True, True]


def test_vision_boundary_glob_with_prefix(project):
    """清单的边界通配写的是带仓前缀的 glob：暂存命中通配即视同在册，没命中的点名。"""
    _write_manifest_named(project, "RN.md", (
        "---\nid: RN\nstatus: in-progress\ntier: S\nrollback: git revert\n"
        "planned_changes:\n  - id: F1\n    file: nested/src/n.js\nactual_changes: []\n"
        "boundary:\n  include:\n  - nested/src/n*.js\n---\n"))
    sub = _nested(project, [], files=("src/n.js", "src/n2.js", "src/stray.js"))
    # 上面 _nested 重写了 RN.md，按带通配的那份再写一次
    _write_manifest_named(project, "RN.md", (
        "---\nid: RN\nstatus: in-progress\ntier: S\nrollback: git revert\n"
        "planned_changes:\n  - id: F1\n    file: nested/src/n.js\nactual_changes: []\n"
        "boundary:\n  include:\n  - nested/src/n*.js\n---\n"))
    code, err, _ = run_guard(_NESTED_CMD, project, cwd=sub)
    assert code == 2 and "src/stray.js" in err, err
    assert "src/n2.js" not in err and "src/n.js" not in err


def test_vision_shadow_then_enforce(tmp_path):
    """held-out 触发与增量映射在这个布局下从未生效过：先影子记录、行为不变；
    配置 gate_vision.enforce 打开后才真做。三段各用一个工作区——提交一旦通过，
    清单会被盖章成 done。"""
    incr = {"test_runner": {"incremental": True}}
    # 一、触及 hooks：影子期不跑 held-out 束，留一条「本来会跑」的痕
    sub = _nested(_mk_project(tmp_path / "a"),
                  ["nested/hooks/scripts/x.py", "nested/tests/test_x.py"],
                  files=("hooks/scripts/x.py", "tests/test_x.py"), cfg=incr)
    code, err, _ = run_guard(_NESTED_CMD.replace("；1/1", "；2/2"), sub.parent, cwd=sub)
    assert code == 0, err
    shadow = _notes(sub.parent, "vision_shadow")
    assert shadow and shadow[-1].get("heldout") is True
    assert not _notes(sub.parent, "heldout_unexpected") and not _notes(sub.parent, "heldout_error")
    assert _passed(sub.parent)[-1]["incremental"] is False, "影子期行为不变：照旧全量"
    # 二、只暂存测试文件：增量映射本来会跑子集，影子期只记下来
    sub = _nested(_mk_project(tmp_path / "b"), ["nested/tests/test_x.py"],
                  files=("tests/test_x.py",), cfg=incr)
    code, err, _ = run_guard(_NESTED_CMD.replace("；1/1", "；2/2"), sub.parent, cwd=sub)
    assert code == 0, err
    shadow = _notes(sub.parent, "vision_shadow")
    assert len(shadow) == 1 and shadow[0].get("incremental") == ["nested/tests/test_x.py"]
    assert _passed(sub.parent)[-1]["incremental"] is False
    # 三、放开：不再记影子，增量映射真的按项目目录相对路径跑子集
    sub = _nested(_mk_project(tmp_path / "c"), ["nested/tests/test_x.py"],
                  files=("tests/test_x.py",),
                  cfg={**incr, "gate_vision": {"enforce": True}})
    code, err, _ = run_guard(_NESTED_CMD, sub.parent, cwd=sub)
    assert code == 0, err
    assert not _notes(sub.parent, "vision_shadow"), "放开后不再记影子"
    last = _passed(sub.parent)[-1]
    assert last["incremental"] is True and last["subset"] == 1, last   # 子集只含这一个文件


_BAD_YAML = ("---\nid: RBAD\nstatus: in-progress\ntier: S\nrollback: git revert\n"
             "understood_intent:\n  复述: 第一行\n  续行却与键齐平\nplanned_changes: []\n---\n")


def test_yaml_error_active_manifest_blocks_with_line(project):
    """活跃清单的 YAML 写坏了（标本：批245 清单「判据」的续行与键齐平）：装了
    PyYAML 时门禁拦下并报出行列。修前静默退到手写兜底，没人知道。"""
    pytest.importorskip("yaml")
    _write_manifest_named(project, "RBAD.md", _BAD_YAML)
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "不是合法 YAML" in err and "RBAD" in err, err
    assert "第 8 行" in err, "报的是文件里的行号"
    assert any(e.get("reason") == "manifest_yaml_invalid" for e in read_history(project))


def test_yaml_error_done_manifest_ignored(project):
    """语法错误出在已收尾的清单里：不管（真实工作区 211 份里有 8 份这样的旧清单，
    按文件拦会把整个项目锁死）。"""
    pytest.importorskip("yaml")
    _passing_runner(project)
    _write_manifest_named(project, "ROLD.md",
                          "---\nid: ROLD\nstatus: done\nrequirement: 第一行\n续行却顶格\n---\n")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert "不是合法 YAML" not in err


def test_yaml_error_foreign_manifest_only_warns(project):
    """他会话的活跃清单写坏了：只警告，不拦我的提交（它的声明不可信，跨会话冲突
    检查对它按不可靠处理）。"""
    pytest.importorskip("yaml")
    _passing_runner(project)
    _stamp(project, "R1", MY_SID)
    _write_manifest_named(project, "RBAD.md",
                          _BAD_YAML.replace("id: RBAD", "id: RBAD\nsession: sess-other-1"))
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project,
                             extra_env={"CLAUDE_SESSION_ID": MY_SID})
    assert code == 0, err
    assert "不是合法 YAML" in err and "RBAD" in err
    assert not any(e.get("reason") == "manifest_yaml_invalid" for e in read_history(project))


def test_bugfix_nudge_sees_tests_in_nested_commit(tmp_path):
    """「修 bug 不带测试」的提示看的是暂存清单。带仓前缀的嵌套布局下它看到的是
    空集——现场三次全是误报（批244、批245）。带了测试不再提示；没带照常提示。
    两段各用一个工作区：提交一旦通过，清单会被盖章成 done，不能连着用。"""
    no_test = _nested(_mk_project(tmp_path / "a"), ["nested/src/fix.py"],
                      files=("src/fix.py",), requirement="修复支付重试的缺陷")
    code, err, _ = run_guard(_NESTED_CMD, no_test.parent, cwd=no_test)
    assert "暂存里没有测试文件" in err, "确实没带测试：照常提示"
    with_test = _nested(_mk_project(tmp_path / "b"),
                        ["nested/src/fix.py", "nested/tests/test_fix.py"],
                        files=("src/fix.py", "tests/test_fix.py"),
                        requirement="修复支付重试的缺陷")
    ws = with_test.parent
    code, err, _ = run_guard(_NESTED_CMD.replace("；1/1", "；2/2"), ws, cwd=with_test)
    assert code == 0, err
    assert "暂存里没有测试文件" not in err
    assert not _notes(ws, "bugfix_without_test")


# ─── 批253：门禁一次跑对（A1 静态一次报全 / A2 通过即落缓存 / A3 运行器无
# 结果独立原因码 / A4 --precheck 预检）─────────────────────────────

def _counting_runner(project):
    """pytest runner + 必过用例，且每跑一次给计数文件 +1（判 runner 被调几次）。"""
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (project / "test_smoke.py").write_text(
        "import os\n"
        "def test_ok():\n"
        "    p = 'runner_called.marker'\n"
        "    n = int(open(p).read()) if os.path.exists(p) else 0\n"
        "    open(p, 'w').write(str(n + 1))\n"
        "    assert True\n", encoding="utf-8")


def _runner_count(project):
    f = project / "runner_called.marker"
    return int(f.read_text(encoding="utf-8")) if f.exists() else 0


_M_SELF_REVIEW = _M_FULL.replace(
    "actual_changes: []",
    'actual_changes:\n  - id: X1\n    file: "src/rogue.js"')
_M_SELF_REVIEW += _M_ACC_BODY  # 验收行未勾（无 ✅）


def test_a1_static_violations_listed_all_at_once(project):
    """A1 验收：M 档同时缺 self_review 键、验收未勾、标题缺行尾计数 →
    一次列出三处，且 runner 未被调用（静态有失败不启动测试）。"""
    _counting_runner(project)
    _write_manifest(project, _M_SELF_REVIEW)  # M 档：actual 有值 + 验收未勾
    import subprocess as sp
    (project / "src" / "rogue.js").write_text("y = 1\n", encoding="utf-8")
    sp.run(["git", "add", "src/rogue.js"], cwd=str(project), check=True)
    code, err, _ = run_guard("git commit -m 改动（R1）", project)  # 无行尾计数
    assert code == 2
    assert "self_review 缺键" in err
    assert "验收未勾" in err
    assert "行尾套件计数" in err
    assert "3 处静态不符" in err
    assert _runner_count(project) == 0, "静态有失败不启动测试"
    reasons = [e.get("reason") for e in read_history(project)
               if e.get("event") == "commit_blocked"]
    assert reasons.count("finish_missing") == 1      # part=self_review
    assert reasons.count("acceptance_open") == 1
    assert reasons.count("message_no_count_claim") == 1


def test_a2_cache_recorded_even_when_blocked_later(project):
    """A2 验收：缓存未命中、测试通过、行尾计数不符 → 被拦但缓存已落；
    第二次提交命中缓存，runner 累计只被调用 1 次。"""
    _counting_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    c1, e1, _ = run_guard("git commit -m 改动（R1）；5/5", project)
    assert c1 == 2 and "不符" in e1, "5/5 与实测 1/1 不符：拦"
    assert _runner_count(project) == 1
    cache_file = project / ".regress" / "test-cache.jsonl"
    assert cache_file.exists(), "被拦时刚跑完的通过结果也要落缓存（A2）"
    c2, e2, _ = run_guard("git commit -m 改动（R1）；5/5", project)
    assert c2 == 2 and "♻️" in e2, "第二次命中缓存（不重跑全套）"
    assert _runner_count(project) == 1, "runner 累计只被调用 1 次"


def test_a3_runner_no_result_distinct_reason(project):
    """A3 验收：假 runner 退出码非零且无汇总行 → 记 runner_no_result，
    话术不含「修复失败用例」；真有失败仍记 test_failed。"""
    (project / ".regress" / "config.json").write_text(json.dumps({
        "strict": True,
        "test_runner": {"cmd": "python3 fake_runner.py"},
    }, ensure_ascii=False), encoding="utf-8")
    (project / "fake_runner.py").write_text(
        "import sys\nprint('boom: cannot connect to isolated db')\nsys.exit(3)\n",
        encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert "运行器没有产出结果" in err and "不要改测试" in err
    assert "退出码 3" in err
    assert "修复失败用例" not in err
    blocked = [e for e in read_history(project)
               if e.get("event") == "commit_blocked"]
    assert blocked[-1].get("reason") == "runner_no_result"
    assert blocked[-1].get("exit_code") == 3
    assert blocked[-1].get("timed_out") is False

    # 真有用例失败：仍走 test_failed
    (project / "fake_runner.py").write_text(
        "import sys\nprint('# tests 2')\nprint('# pass 1')\nprint('# fail 1')\n"
        "print('not ok 1 - t_broken')\nsys.exit(1)\n", encoding="utf-8")
    code2, err2, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code2 == 2 and "t_broken" in err2
    blocked2 = [e for e in read_history(project)
                if e.get("event") == "commit_blocked"]
    assert blocked2[-1].get("reason") == "test_failed"


def _run_precheck(project, title, cwd=None, extra_args=None):
    env = dict(os.environ)
    env.pop("CLAUDE_SESSION_ID", None)
    env.pop("ZCODE_SESSION_ID", None)
    env["CLAUDE_PROJECT_DIR"] = str(project)
    proc = subprocess.run(
        [sys.executable, GUARD, "--precheck", "--title", title]
        + list(extra_args or []),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(cwd or project), timeout=120)
    return proc.returncode, proc.stderr, proc.stdout


def test_a4_precheck_then_commit_hits_cache(project):
    """A4 验收：预检通过后什么都没改 → 正式提交命中缓存，runner 累计 1 次；
    预检只落缓存与 note，不盖 done。"""
    _counting_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    rc, perr, pout = _run_precheck(project, "改动（R1）")
    assert rc == 0, perr
    assert "实测 passed/total：1/1" in pout
    assert 'git commit -m "改动（R1）；1/1"' in pout, "可粘贴的提交命令骨架"
    assert _runner_count(project) == 1
    body = (project / ".regress" / "manifests" / "R1.md").read_text(encoding="utf-8")
    assert "status: done" not in body, "预检不盖 done"
    assert any(e.get("event") == "note" and e.get("note") == "precheck_run"
               and e.get("passed") == 1 for e in read_history(project))
    assert not any(e.get("event") == "commit_passed" for e in read_history(project))
    # 正式提交：什么都没改 → 命中缓存
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert "♻️" in err
    assert _runner_count(project) == 1, "runner 累计 1 次"


def test_a4_precheck_then_stage_change_misses_cache(project):
    """A4 验收：预检通过后改了暂存区 → 正式提交缓存未命中、runner 再被调用。"""
    _counting_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    rc, _perr, _pout = _run_precheck(project, "改动（R1）")
    assert rc == 0 and _runner_count(project) == 1
    _stage(project, "src/app.js", "x = 2\n")  # 暂存区变了（工作树同内容也算）
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 0, err
    assert "♻️" not in err, "暂存区指纹变 → 未命中"
    assert _runner_count(project) == 2


def test_a4_precheck_static_violation_exit3(tmp_path):
    """A4：预检遇静态不符 → 列全 + exit 3 + 不跑测试 + 不写授权标记。"""
    project = _mk_project(tmp_path / "p3")
    _counting_runner(project)
    _write_manifest(project, _M_SELF_REVIEW)
    import subprocess as sp
    (project / "src" / "rogue.js").write_text("y = 1\n", encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(project), check=True)
    rc, err, _out = _run_precheck(project, "改动（R1）")
    assert rc == 3, err
    assert "静态不符" in err
    assert _runner_count(project) == 0, "静态不符不跑测试"
    assert not any(e.get("event") == "commit_blocked"
                   for e in read_history(project)), "预检不记 commit_blocked"


def test_a4_partial_stage_drift_blocks(project):
    """A4 验收：同一文件既有暂存又有未暂存改动 → partial_stage_drift 拦下，
    runner 未被调用。"""
    _counting_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 2\n")     # staged
    (project / "src" / "app.js").write_text("x = 3\n", encoding="utf-8")  # 又改
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2
    assert "已暂存但工作树又有未暂存改动" in err
    assert any(e.get("reason") == "partial_stage_drift"
               for e in read_history(project))
    assert _runner_count(project) == 0, "静态拦，测试未启动"


def test_a4_precheck_without_manifest_only_drift_and_tests(tmp_path):
    """无活跃清单的项目预检：与正式提交的「无清单放行」同口径——不报
    rollback/验收/计数等清单类缺失，只查 drift 与跑测试落缓存。"""
    p = tmp_path / "p0"
    (p / ".regress").mkdir(parents=True)
    (p / ".regress" / "config.json").write_text('{"strict": true}', encoding="utf-8")
    import subprocess as sp
    sp.run(["git", "init", "-q"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(p), check=True)
    (p / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (p / "test_smoke.py").write_text("def test_ok():\n    assert True\n",
                                     encoding="utf-8")
    rc, err, out = _run_precheck(p, "随便一个标题")
    assert rc == 0, err
    assert "实测 passed/total：1/1" in out
    assert "rollback" not in err and "验收" not in err and "计数" not in err


# ─── 批253.1（主会话 sess_8a6ba080 反馈）：预检归因四级优先 ──────────────
# 病例：通途作业树上别会话已并入工单的 in-progress 清单（文件名倒序靠前）
# 被预检误当归因对象报「缺验收」。归因链：--manifest > 标题清单号 > 暂存
# 交集计分 > 文件名倒序兜底（排除他人会话戳）。

def _two_owner_project(tmp_path):
    """作业树：我的清单（文件名 R1，倒序在后）+ 别会话清单（R9，倒序在前）。
    两张都是 M 档缺验收节——归因到谁，静态不符就报谁的 id。"""
    p = tmp_path / "pt"
    (p / ".regress" / "manifests").mkdir(parents=True)
    (p / ".regress" / "config.json").write_text('{"strict": true}',
                                                encoding="utf-8")
    import subprocess as sp
    sp.run(["git", "init", "-q"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(p), check=True)
    (p / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (p / "test_smoke.py").write_text("def test_ok():\n    assert True\n",
                                     encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(p), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(p), check=True)
    mine = ("---\nid: REGRESS-261201-aaaa1111\nstatus: in-progress\n"
            "session: sess-mine\ntier: M\nrollback: git revert 即回滚\n"
            'planned_changes:\n  - id: F1\n    file: "src/app.js"\n'
            "actual_changes: []\n---\n")
    (p / ".regress" / "manifests" / "R1.md").write_text(mine, encoding="utf-8")
    other = mine.replace("REGRESS-261201-aaaa1111", "REGRESS-261201-bbbb2222") \
                .replace("session: sess-mine", "session: sess-other") \
                .replace('file: "src/app.js"', 'file: "src/other.js"')
    (p / ".regress" / "manifests" / "R9.md").write_text(other, encoding="utf-8")
    return p


def test_a4_precheck_title_ref_wins_over_filename_order(tmp_path):
    """主会话验收①②：文件名倒序更靠前的他会话清单不抢归因——标题嵌入的
    清单号唯一命中我的清单时选我的（报谁的 id 一眼可辨）。"""
    p = _two_owner_project(tmp_path)
    rc, err, _out = _run_precheck(p, "x(REGRESS-261201-aaaa1111): y")
    assert rc == 3, err
    assert "预检归因清单：REGRESS-261201-aaaa1111" in err
    assert "REGRESS-261201-bbbb2222" not in err, "他会话清单不得被归因"


def test_a4_precheck_manifest_flag_overrides_title(tmp_path):
    """主会话验收①：--manifest 显式指定优先于标题清单号。"""
    p = _two_owner_project(tmp_path)
    rc, err, _out = _run_precheck(
        p, "x(REGRESS-261201-aaaa1111): y",
        extra_args=["--manifest", "REGRESS-261201-bbbb2222"])
    assert rc == 3, err
    assert "预检归因清单：REGRESS-261201-bbbb2222" in err
    assert "（--manifest 指定）" in err


def test_a4_precheck_manifest_flag_unknown_fails_loud(tmp_path):
    """--manifest 指到不存在的清单：响亮报错 exit 2，不静默退兜底。"""
    p = _two_owner_project(tmp_path)
    rc, err, _out = _run_precheck(
        p, "x(REGRESS-261201-aaaa1111): y",
        extra_args=["--manifest", "REGRESS-261201-zzzz9999"])
    assert rc == 2 and "没有匹配到任何清单" in err


def test_a4_precheck_staged_intersection_attributes_mine(tmp_path):
    """主会话验收③：无标题号、无 --manifest 时按暂存交集归因（兜底前的
    计分级）——staged 命中我清单声明的文件即归因我的，不看文件名顺序。"""
    p = _two_owner_project(tmp_path)
    import subprocess as sp
    (p / "src").mkdir()
    (p / "src" / "app.js").write_text("x = 2\n", encoding="utf-8")
    sp.run(["git", "add", "src/app.js"], cwd=str(p), check=True)
    rc, err, _out = _run_precheck(p, "随便什么标题，没有清单号")
    assert rc == 3, err
    assert "预检归因清单：REGRESS-261201-aaaa1111" in err
    assert "REGRESS-261201-bbbb2222" not in err


def test_a4_precheck_fallback_skips_foreign_session_stamp(tmp_path):
    """主会话验收④：无任何显式信号、无暂存交集时，兜底排除盖了别人会话戳
    且租约未过期的清单——本会话 env 会话号注入后只剩我的清单可选。"""
    p = _two_owner_project(tmp_path)
    env_extra = {"ZCODE_SESSION_ID": "sess-mine"}
    env = dict(os.environ)
    env.pop("CLAUDE_SESSION_ID", None)
    env.pop("ZCODE_SESSION_ID", None)
    env["CLAUDE_PROJECT_DIR"] = str(p)
    env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, GUARD, "--precheck", "--title", "无号标题"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(p), timeout=120)
    err = proc.stderr
    assert proc.returncode == 3, err
    assert "预检归因清单：REGRESS-261201-aaaa1111" in err
    assert "REGRESS-261201-bbbb2222" not in err


def test_a4_partial_stage_drift_catches_deleted_then_recreated(project):
    """review54 #4：暂存删除＋原地重建同名未跟踪文件——git diff --name-only
    不报未跟踪，工作树面须并上 ls-files --others 再求交集。"""
    _counting_runner(project)
    _write_manifest(project, _M_FULL + _ACC_OK)
    _stage(project, "src/app.js", "x = 2\n")
    import subprocess as sp
    sp.run(["git", "rm", "-q", "-f", "src/app.js"], cwd=str(project),
           check=True)  # -f：暂存内容与 HEAD 不同时 git rm 默认拒绝
    (project / "src").mkdir(exist_ok=True)  # git rm 连空目录一起删
    (project / "src" / "app.js").write_text("x = 3\n", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）；1/1", project)
    assert code == 2 and "已暂存但工作树又有未暂存改动" in err
    assert any(e.get("reason") == "partial_stage_drift"
               for e in read_history(project))


def test_a4_precheck_tie_break_prefers_narrow_boundary(tmp_path):
    """review54 #5：计分平手（n 相等、b 不同）时窄边界者胜——id 字典序终判
    只在边界规模相同时生效。窄清单文件名倒序靠前（先遍历）且宽清单 id 字典
    序更小：修复前宽者靠第三支反超精准属主。"""
    p = tmp_path / "pt2"
    (p / ".regress" / "manifests").mkdir(parents=True)
    (p / ".regress" / "config.json").write_text('{"strict": true}',
                                                encoding="utf-8")
    import subprocess as sp
    sp.run(["git", "init", "-q"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.email", "t@t.com"], cwd=str(p), check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=str(p), check=True)
    (p / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (p / "test_smoke.py").write_text("def test_ok():\n    assert True\n",
                                     encoding="utf-8")
    sp.run(["git", "add", "-A"], cwd=str(p), check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=str(p), check=True)
    narrow = ("---\nid: REGRESS-261201-zzzz9999\nstatus: in-progress\n"
              "session: sess-mine\ntier: M\nrollback: git revert 即回滚\n"
              'planned_changes:\n  - id: F1\n    file: "src/common.js"\n'
              "actual_changes: []\n---\n")
    (p / ".regress" / "manifests" / "R9.md").write_text(narrow, encoding="utf-8")
    wide = ("---\nid: REGRESS-261201-aaaa1111\nstatus: in-progress\n"
            "session: sess-mine\ntier: M\nrollback: git revert 即回滚\n"
            'planned_changes:\n'
            '  - id: F1\n    file: "src/common.js"\n'
            '  - id: F2\n    file: "src/x1.js"\n'
            '  - id: F3\n    file: "src/x2.js"\n'
            '  - id: F4\n    file: "src/x3.js"\n'
            '  - id: F5\n    file: "src/x4.js"\n'
            "actual_changes: []\n---\n")
    (p / ".regress" / "manifests" / "R1.md").write_text(wide, encoding="utf-8")
    (p / "src").mkdir()
    (p / "src" / "common.js").write_text("c\n", encoding="utf-8")
    sp.run(["git", "add", "src/common.js"], cwd=str(p), check=True)
    rc, err, _out = _run_precheck(p, "无号标题")
    assert rc == 3, err
    assert "预检归因清单：REGRESS-261201-zzzz9999" in err, err
    assert "REGRESS-261201-aaaa1111" not in err


def test_a1_dormant_rule_does_not_swallow_blocking_ones(project):
    """review54 #1（高）：休眠规则只豁免自己那一条——同批未休眠的
    acceptance_open（never_sleep 钉住）不得被休眠 message_no_count_claim
    的放行牌整批吞掉（修复前 emit_block 顶头 consume_pass 直接 return，
    门禁走到盖章放行 exit 0）。"""
    from datetime import datetime, timedelta
    _counting_runner(project)
    _write_manifest(project, _M_FULL + _M_ACC_BODY)  # 验收未勾
    _stage(project, "src/app.js", "x = 2\n")
    cfg = json.loads((project / ".regress" / "config.json").read_text(
        encoding="utf-8"))
    cfg["signals"] = {"decay": True, "gate_dormancy": "on",
                      "never_sleep": ["acceptance_open"]}
    (project / ".regress" / "config.json").write_text(
        json.dumps(cfg), encoding="utf-8")
    base = datetime.now() - timedelta(days=400)
    lines = [{"timestamp": (base + timedelta(days=80 * i)).isoformat(
        timespec="seconds"), "event": "commit_passed", "manifest_id": f"R{i}"}
        for i in range(5)]
    (project / ".regress" / "history.jsonl").write_text(
        "\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    code, err, _ = run_guard("git commit -m 改动（R1）", project)  # 无行尾计数
    assert code == 2, err
    assert "验收未勾" in err, "未休眠项必须仍在合并话术里"
    # 休眠规则不进合并话术（⛔ 行），只走 note_block 的警示行与 commit_warned
    assert "⛔ message_no_count_claim" not in err
    assert "本次本该被拦" in err and "message_no_count_claim" in err
    pairs = [(e.get("event"), e.get("reason")) for e in read_history(project)]
    assert any(ev == "commit_blocked" and r == "acceptance_open"
               for ev, r in pairs)
    assert not any(ev == "commit_blocked" and r == "message_no_count_claim"
                   for ev, r in pairs), "休眠规则改记 commit_warned"


# ─── 批253.2（sess_8a6ba080 可靠性缺陷）：linked 作业树优先于 env 锚点 ────
# 病例：harness 注入的 env 锚点在主仓根，会话从作业树跑门禁——旧序 env 最
# 优先，project_dir 永远是主仓根：测试量的是主仓的树；叠加 A4 预检缓存，
# 作业树正式提交算出同键命中缓存=内容没测过就放行。boundary_guard 的祖先
# 链锚点是另一件事（作业树清单经主仓 work/<短名>/ 前缀副本可见），不动。

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "hooks", "scripts")))
import pre_commit_guard as pcg  # noqa: E402  模块级导入（main 不自动跑）


def _mk_worktree_pair(tmp_path):
    """仓 A（.regress + git + runner）+ linked 作业树 B（自带 .regress）。
    B 的树与 A 不同（多 test_wt.py），B 的索引与 A 独立（worktree 语义）。"""
    import subprocess as sp
    a = _mk_project(tmp_path / "mainA")
    _passing_runner(a)
    b_path = tmp_path / "wt" / "merge-verify"
    b_path.parent.mkdir(parents=True)
    sp.run(["git", "-C", str(a), "worktree", "add", "-b", "wt-b",
            str(b_path)], check=True, capture_output=True)
    rg = b_path / ".regress"
    rg.mkdir()
    (rg / "config.json").write_text('{"strict": true}', encoding="utf-8")
    (b_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (b_path / "test_wt.py").write_text("def test_wt():\n    assert True\n",
                                       encoding="utf-8")
    return a, b_path


def test_find_regress_dir_prefers_cwd_worktree_over_env(tmp_path, monkeypatch):
    """验收(1)：env 指向仓 A、cwd 在 A 的 linked 作业树 B（都有 .regress/）
    → find_regress_dir() 返回 B。"""
    a, b = _mk_worktree_pair(tmp_path)
    # 批253.3 补强：harness 两个 env 名**都**指主仓根（sess_8a6ba080 实测
    # 形态）——只 -u 一个不够，两个兜底名都得压不过 cwd 所在作业树
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(a))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(a))
    monkeypatch.chdir(b)
    d, rd = pcg.find_regress_dir()
    assert os.path.abspath(d) == os.path.abspath(b), (d, b)
    assert os.path.isdir(os.path.join(rd, "manifests")) or os.path.isdir(rd)


def test_find_regress_dir_env_fallback_when_cwd_not_git(tmp_path, monkeypatch):
    """验收(2)：env 有值但 cwd 不在 git 仓 → 返回 env 推出的根（原兜底）。"""
    a = _mk_project(tmp_path / "mainA")
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(a))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(plain)
    d, _rd = pcg.find_regress_dir()
    assert os.path.abspath(d) == os.path.abspath(a), (d, a)


def test_a4_precheck_cache_key_isolated_between_worktrees(tmp_path):
    """验收(3)：作业树与主仓树不同时，预检缓存互不命中——A 预检落缓存后
    B（env=A、cwd=B）必须真跑，B 第二次才命中 B 自己的条目。"""
    a, b = _mk_worktree_pair(tmp_path)
    rc1, err1, _ = _run_precheck(a, "改动（R1）")
    assert rc1 == 0 and "♻️" not in err1, err1
    rc2, err2, _ = _run_precheck(a, "改动（R1）", cwd=b)
    assert rc2 == 0, err2
    assert "♻️" not in err2, "作业树不得命中主仓的缓存条目"
    rc3, err3, _ = _run_precheck(a, "改动（R1）", cwd=b)
    assert rc3 == 0 and "♻️" in err3, "同仓第二次应命中自己的缓存"


# ─── 批253.4（review54 复验❌）：钩子路径 project_dir 跟随载荷 cwd ──────────
# 钩子进程的 cwd 是会话锚点（harness 起，常=主仓根），不是提交所在目录；
# 门禁从载荷 tool_input.cwd / cd 段推出的提交所在仓（自带 .regress/）必须
# 优先——否则脆弱点探针/测试/缓存全对主仓，暂存清单却来自作业树。

def _hook_call(tmp_path, a, b, payload_cwd, cmd, extra_env=None):
    """直接喂钩子：进程 cwd=a（会话锚点=主仓根）、env=a、载荷 cwd=payload_cwd。"""
    import pathlib
    import tempfile
    a, b = str(a), str(b)
    p = pathlib.Path(tempfile.mkdtemp(prefix="hookcall-", dir=str(tmp_path)))
    env = dict(os.environ)
    env.pop("CLAUDE_SESSION_ID", None)
    env.pop("ZCODE_SESSION_ID", None)
    env["CLAUDE_PROJECT_DIR"] = a
    env["ZCODE_PROJECT_DIR"] = a
    env.update(extra_env or {})
    payload = {"tool_name": "Bash",
               "tool_input": {"command": cmd, "cwd": payload_cwd}}
    return subprocess.run(
        [sys.executable, GUARD],
        input=json.dumps(payload), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, cwd=a, timeout=60)


def _wt_pair_two_manifests(tmp_path):
    """仓 A（清单 RA，S 档有 runner）+ linked 作业树 B（清单 RB，in-progress
    无 runner）——project_dir 取到 B 时，阻断话术归因 RB 且 history 落 B。"""
    import subprocess as sp
    a = _mk_project(tmp_path / "mainA")
    _passing_runner(a)
    b = tmp_path / "wt" / "merge-verify"
    b.parent.mkdir(parents=True)
    sp.run(["git", "-C", str(a), "worktree", "add", "-b", "wt-h",
            str(b)], check=True, capture_output=True)
    rg = b / ".regress"
    rg.mkdir()
    (rg / "config.json").write_text('{"strict": true}', encoding="utf-8")
    (rg / "manifests").mkdir()
    (rg / "manifests" / "RB.md").write_text(
        "---\nid: RB\nstatus: in-progress\ntier: S\nrollback: git revert 即回滚\n"
        'planned_changes:\n  - id: F1\n    file: "src/one.js"\n'
        "actual_changes: []\n---\n", encoding="utf-8")
    (b / "src").mkdir(exist_ok=True)
    (b / "src" / "one.js").write_text("x = 1\n", encoding="utf-8")
    sp.run(["git", "-C", str(b), "add", "src/one.js"], cwd=str(b), check=True)
    return a, b


def test_hook_project_dir_follows_payload_cwd(tmp_path):
    """验收①：钩子载荷 tool_input.cwd=B（作业树）、命令无 cd 段、进程 cwd=A、
    env=A → project_dir=B（阻断归因 RB、history 落 B，不落 A）。"""
    import subprocess as sp
    a, b = _wt_pair_two_manifests(tmp_path)
    r = _hook_call(tmp_path, a, b, payload_cwd=str(b),
                   cmd="git commit -m 提交（RB）；1/1")
    assert r.returncode == 2, r.stderr
    # RB 清单无 runner → 阻断话术来自 B（A 有 runner，若 project_dir 错取 A
    # 则走放行路径且 history 落 A）
    assert "未检测到测试运行器" in r.stderr, r.stderr[:400]
    ev_b = [(e.get("event"), e.get("reason")) for e in read_history(b)]
    assert any(ev == "commit_blocked" and rs == "no_test_runner"
               for ev, rs in ev_b), ev_b
    assert read_history(a) == [], "主仓不得被写 history"


def test_hook_project_dir_follows_cd_segment(tmp_path):
    """验收②：命令含 `cd <B> && git commit`、载荷 cwd=A → _commit_dir 按提交
    之前的 cd 段改写到 B → project_dir=B。"""
    a, b = _wt_pair_two_manifests(tmp_path)
    r = _hook_call(tmp_path, a, b, payload_cwd=str(a),
                   cmd=f"cd {b} && git commit -m 提交（RB）；1/1")
    assert r.returncode == 2, r.stderr
    assert "未检测到测试运行器" in r.stderr, r.stderr[:400]
    ev_b = [(e.get("event"), e.get("reason")) for e in read_history(b)]
    assert any(ev == "commit_blocked" and rs == "no_test_runner"
               for ev, rs in ev_b), ev_b
    assert read_history(a) == [], "主仓不得被写 history"


def test_hook_project_dir_falls_back_to_env_when_payload_elsewhere(tmp_path):
    """载荷 cwd 不带 .regress/（非接入目录）→ prefer_dir 被忽略，回 env 锚点
    （旧行为兜底面保持）。"""
    a, b = _wt_pair_two_manifests(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    r = _hook_call(tmp_path, a, b, payload_cwd=str(plain),
                   cmd="git commit -m 提交（RA）；1/1")
    # project_dir=A：A 的 S 档清单 + runner 齐备 → 归因 RA；staged（B 里的
    # src/one.js 在 A 仓不存在）→ 无暂存 → 无清单暂存 → 放行（no_active
    # 或 staging 缺失），无论如何 history 只落 A 不落 B
    assert read_history(b) == [], "载荷不在接入目录时不得写作业树 history"
    assert "RB" not in r.stderr
