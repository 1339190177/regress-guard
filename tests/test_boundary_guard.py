"""boundary_guard（开发边界守卫）的单元测试。"""
import sys
import json
import os
import shutil
import subprocess

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "hooks", "scripts", "lib")))

GUARD = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts",
                     "boundary_guard.py")
GUARD = os.path.abspath(GUARD)

MANIFEST_TMPL = """---
id: {mid}
requirement: "t"
status: {status}
planned_changes:
  - id: F1
    file: "src/auth/login.ts"
    type: method-logic
{boundary}actual_changes: []
---
body
"""

BOUNDARY_BLOCK = """boundary:
  include:
    - "src/auth/**"
    - "tests/auth/**"
"""


def make_project(tmp_path, with_boundary=True, status="in-progress",
                 extra_actual=""):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    for d in ("src/auth", "src/other", "tests/auth"):
        (proj / d).mkdir(parents=True)
    (proj / ".regress" / "manifests" / "R1.md").write_text(
        MANIFEST_TMPL.format(mid="R1", status=status,
                             boundary=BOUNDARY_BLOCK if with_boundary else "")
        + extra_actual, encoding="utf-8")
    return proj


def run_guard(proj, file_path, tool="Edit", extra_env=None, payload=None):
    # 批183 换序后 ZCODE_ 压过 CLAUDE_——交互环境 session 带 ZCODE_PROJECT_DIR
    # 指真仓，测试必须剥离两根变量再设自己的（与 test_pre_commit_guard 同律）
    env = {**os.environ}
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(proj)
    env.update(extra_env or {})
    data = {"tool_name": tool, "tool_input": {"file_path": str(file_path)}}
    data.update(payload or {})  # 批225：payload session_id 注入位（issue#8）
    return subprocess.run(
        [sys.executable, GUARD],
        input=json.dumps(data),
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=10,
    )


def test_inside_boundary_planned_file(tmp_path):
    proj = make_project(tmp_path)
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 0


def test_inside_boundary_new_file_in_scope_dir(tmp_path):
    proj = make_project(tmp_path)
    assert run_guard(proj, proj / "src/auth/new-helper.ts").returncode == 0


def test_inside_boundary_tests_glob(tmp_path):
    proj = make_project(tmp_path)
    assert run_guard(proj, proj / "tests/auth/x.test.ts").returncode == 0


def test_outside_boundary_blocked(tmp_path):
    proj = make_project(tmp_path)
    r = run_guard(proj, proj / "src/other/db.ts")
    assert r.returncode == 2
    assert "开发边界" in r.stderr and "/regress-track" in r.stderr


def test_exempt_regress_and_agents(tmp_path):
    proj = make_project(tmp_path)
    assert run_guard(proj, proj / ".regress/config.json").returncode == 0
    assert run_guard(proj, proj / "AGENTS.md").returncode == 0


def test_outside_project_blocked(tmp_path):
    proj = make_project(tmp_path)
    outside = tmp_path / "elsewhere" / "x.ts"
    outside.parent.mkdir(exist_ok=True)
    assert run_guard(proj, outside).returncode == 2


def test_exact_set_mode_without_explicit_boundary(tmp_path):
    """无显式 boundary → planned+actual 精确集模式：界内放行、界外拦。"""
    proj = make_project(tmp_path, with_boundary=False)
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 0
    # planned 之外的目录（即便同清单没写通配）拦截
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 2


def test_track_write_extends_boundary(tmp_path):
    """逃逸出口：actual_changes 回写后，同文件从拦变放（扩界留痕语义）。"""
    proj = make_project(tmp_path)
    target = proj / "src/shared.ts"
    assert run_guard(proj, target).returncode == 2
    # 模拟 /regress-track 回写
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "actual_changes: []",
        'actual_changes:\n  - id: F3\n    file: "src/shared.ts"\n    type: new-file'), encoding="utf-8")
    assert run_guard(proj, target).returncode == 0


def test_no_active_manifest_passes(tmp_path):
    proj = make_project(tmp_path, status="done")
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 0


def test_no_regress_dir_passes(tmp_path):
    assert run_guard(tmp_path, tmp_path / "x.ts").returncode == 0


def test_config_disable(tmp_path):
    proj = make_project(tmp_path)
    (proj / ".regress" / "config.json").write_text('{"boundary_enforced": false}', encoding="utf-8")
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 0


def test_non_edit_tools_pass(tmp_path):
    proj = make_project(tmp_path)
    r = subprocess.run(
        [sys.executable, GUARD],
        input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(proj / "x.ts")}}),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(proj)}, timeout=10)
    assert r.returncode == 0


def test_union_of_active_manifests(tmp_path):
    """多个活跃清单取并集：任一任务边界内即放行（子任务不互锁）。"""
    proj = make_project(tmp_path)  # R1: src/auth/**, tests/auth/**
    (proj / ".regress" / "manifests" / "R2.md").write_text(
        MANIFEST_TMPL.format(mid="R2", status="in-progress", boundary="").replace(
            'file: "src/auth/login.ts"', 'file: "src/other/db.ts"'), encoding="utf-8")
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 0  # R2 界内
    assert run_guard(proj, proj / "src/db2.ts").returncode == 2        # 两界之外


# ── 计划审批的机器强制（v1.12：planning 状态拦编辑，批准后放行）──

def test_planning_blocks_even_inside_boundary(tmp_path):
    """待批准清单：边界内文件也拦——批准前只读探索。"""
    proj = make_project(tmp_path, status="planning")
    r = run_guard(proj, proj / "src/auth/login.ts")
    assert r.returncode == 2
    assert "计划待批准" in r.stderr


def test_planning_read_tools_not_affected(tmp_path):
    """Read 工具不经此守卫（计划阶段只读探索不受影响）。"""
    proj = make_project(tmp_path, status="planning")
    r = subprocess.run(
        [sys.executable, GUARD],
        input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(proj / "src/auth/login.ts")}}),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(proj)}, timeout=10)
    assert r.returncode == 0


def test_approval_flips_to_allow(tmp_path):
    """批准 = status 回写 in-progress → 同文件从拦变放。"""
    proj = make_project(tmp_path, status="planning")
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 2
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text().replace("status: planning", "status: in-progress"), encoding="utf-8")
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 0


def test_approved_sibling_allows_while_other_planning(tmp_path):
    """并行任务：文件命中已批准清单边界 → 放行，即便另有 planning 清单存在。"""
    proj = make_project(tmp_path, status="planning")     # R1 planning
    (proj / ".regress" / "manifests" / "R2.md").write_text(
        MANIFEST_TMPL.format(mid="R2", status="in-progress", boundary="").replace(
            'file: "src/auth/login.ts"', 'file: "src/other/db.ts"'), encoding="utf-8")
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 0  # R2 已批准
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 2  # 仅 R1(planning) 命中


# ── 产物直通 + cancelled（v1.13：approved.at = 人类直接编辑清单批准）──

def test_planning_with_approved_at_allows(tmp_path):
    """产物直通：人类直接填 approved.at → 边界守卫视同已批准（不经过对话）。"""
    proj = make_project(tmp_path, status="planning")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status: planning",
        'status: planning\napproved:\n  at: "2026-08-26T10:00:00"\n  note: ""'), encoding="utf-8")
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 0


def test_planning_with_empty_approved_still_blocks(tmp_path):
    """approved.at 为空串 = 未批准，照样拦（空值不误放行）。"""
    proj = make_project(tmp_path, status="planning")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status: planning",
        'status: planning\napproved:\n  at: ""\n  note: ""'), encoding="utf-8")
    r = run_guard(proj, proj / "src/auth/login.ts")
    assert r.returncode == 2
    assert "计划待批准" in r.stderr


def test_cancelled_manifest_not_active(tmp_path):
    """cancelled 清单不再是活跃边界（取消即解界，不残留拦截）。"""
    proj = make_project(tmp_path, status="cancelled")
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 0


# ── 受阻机器强制（v1.14：blocked 边界内拦编辑，解阻放行）──

def test_blocked_blocks_inside_boundary_with_reason(tmp_path):
    proj = make_project(tmp_path, status="blocked")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status: blocked",
        'status: blocked\nblocked:\n  reason: "远端 Redis 不通"\n  need: "开白名单"'), encoding="utf-8")
    r = run_guard(proj, proj / "src/auth/login.ts")
    assert r.returncode == 2
    assert "任务受阻" in r.stderr and "远端 Redis 不通" in r.stderr
    assert "--unblock" in r.stderr


def test_unblocked_allows_again(tmp_path):
    proj = make_project(tmp_path, status="blocked")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text().replace("status: blocked", "status: in-progress"), encoding="utf-8")
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 0


def test_blocked_sibling_still_blocks_but_inprogress_allows(tmp_path):
    """受阻清单拦自己边界；文件命中另一个 in-progress 清单 → 放行（不互锁）。"""
    proj = make_project(tmp_path, status="blocked")  # R1 blocked: src/auth/**
    (proj / ".regress" / "manifests" / "R2.md").write_text(
        MANIFEST_TMPL.format(mid="R2", status="in-progress", boundary="").replace(
            'file: "src/auth/login.ts"', 'file: "src/other/db.ts"'), encoding="utf-8")
    assert run_guard(proj, proj / "src/other/db.ts").returncode == 0   # R2 界内放行
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 2  # 仅 R1(blocked) 命中


def test_approved_then_blocked_still_blocks(tmp_path):
    """live 冒烟抓到的回归：先批准后受阻——approved.at 不得短路 blocked 拦截。"""
    proj = make_project(tmp_path, status="planning")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status: planning",
        'status: blocked\napproved:\n  at: "2026-08-26T10:00:00"\n  note: "d"'
        '\nblocked:\n  reason: "Redis 不通"\n  need: "开白名单"'), encoding="utf-8")
    r = run_guard(proj, proj / "src/auth/login.ts")
    assert r.returncode == 2
    assert "任务受阻" in r.stderr and "Redis 不通" in r.stderr


# ── v1.20：项目级禁改区 + 赦免权普适化 ──

def _set_config(proj, cfg):
    (proj / ".regress" / "config.json").write_text(
        __import__("json").dumps(cfg), encoding="utf-8")


def test_forbidden_zone_blocks_regardless_of_task(tmp_path):
    """禁改区与任务边界无关：无活跃清单也拦。"""
    proj = make_project(tmp_path, status="done")  # 无活跃清单
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]}})
    (proj / "legacy").mkdir()
    r = run_guard(proj, proj / "legacy" / "old.ts")
    assert r.returncode == 2
    assert "禁改区" in r.stderr and "/regress-bypass" in r.stderr


def test_forbidden_escape_via_bypass(tmp_path):
    """赦免权普适化：bypass_until 未过期 → 禁改区放行（赦后记债）。"""
    from datetime import datetime, timedelta
    proj = make_project(tmp_path, status="done")
    (proj / "legacy").mkdir()
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]},
                       "bypass_until": (datetime.now() + timedelta(minutes=10)).isoformat()})
    assert run_guard(proj, proj / "legacy" / "old.ts").returncode == 0


def test_expired_bypass_does_not_escape(tmp_path):
    from datetime import datetime, timedelta
    proj = make_project(tmp_path, status="done")
    (proj / "legacy").mkdir()
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]},
                       "bypass_until": (datetime.now() - timedelta(minutes=1)).isoformat()})
    assert run_guard(proj, proj / "legacy" / "old.ts").returncode == 2


def test_bypass_also_pardons_task_boundary(tmp_path):
    """bypass 对任务边界同样生效（与 commit 门禁同源的唯一逃生口）。"""
    from datetime import datetime, timedelta
    proj = make_project(tmp_path, status="planning")
    _set_config(proj, {"bypass_until": (datetime.now() + timedelta(minutes=10)).isoformat()})
    assert run_guard(proj, proj / "src/auth/login.ts").returncode == 0


def test_forbidden_wrong_shape_warns_not_bricks(tmp_path):
    """形状错误 fail-loud 警告但不砖（返回放行）。"""
    proj = make_project(tmp_path, status="done")
    (proj / "legacy").mkdir()
    _set_config(proj, {"boundary": {"forbidden": "legacy/**"}})  # 字符串=错形
    r = run_guard(proj, proj / "legacy" / "old.ts")
    assert r.returncode == 0
    assert "形状错误" in r.stderr


def test_done_manifest_body_status_quote_passes(tmp_path):
    """v1.23.2 长寿回归：done 清单正文引用状态词（如报错自救备注里写 status: in-progress）
    不得诈尸回 active——旧实现 ACTIVE_STATUS_RE.search(全文) 会中招，导致神秘禁编。"""
    proj = make_project(tmp_path, status="done")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text() + "\n> 复盘备注：当时卡在 status: in-progress 的误判上\n", encoding="utf-8")
    r = run_guard(proj, proj / "src" / "auth" / "login.ts")
    assert r.returncode == 0, f"done 清单被正文引用诈尸: {r.stdout}"


def test_long_body_manifest_still_detected(tmp_path):
    """对照：正文极长的真活跃清单仍被识别（head 读只截正文，不吞 frontmatter）。"""
    proj = make_project(tmp_path, status="in-progress")
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text() + ("填充行\n" * 800), encoding="utf-8")
    r = run_guard(proj, proj / "src" / "other" / "x.ts")
    assert r.returncode == 2


# ── v1.29：Bash 写目标旁路收口（病例：rm 删边界内文件零拦截）──

def run_bash_guard(proj, command):
    # 批183 换序同律：剥 session 泄漏的 ZCODE_PROJECT_DIR（见 run_guard 注释）
    env = {**os.environ}
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(proj)
    return subprocess.run(
        [sys.executable, GUARD],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=10)


def test_bash_rm_inside_planning_boundary_blocked(tmp_path):
    """planning 边界内 rm → 拦（活体实验中此形态曾零拦截——v1.29 收口）。"""
    proj = make_project(tmp_path, status="planning")
    r = run_bash_guard(proj, "rm -f src/auth/login.ts")
    assert r.returncode == 2 and "计划待批准" in r.stderr


def test_bash_redirection_write_blocked(tmp_path):
    proj = make_project(tmp_path, status="planning")
    assert run_bash_guard(proj, "echo hello > src/auth/login.ts").returncode == 2
    assert run_bash_guard(proj, "cat x >> src/auth/login.ts").returncode == 2


def test_bash_mv_sed_dd_blocked(tmp_path):
    proj = make_project(tmp_path, status="planning")
    assert run_bash_guard(proj, "mv a src/auth/login.ts").returncode == 2
    assert run_bash_guard(proj, "sed -i 's/a/b/' src/auth/login.ts").returncode == 2
    assert run_bash_guard(proj, "%s if=x of=src/auth/login.ts" % ("d" * 2)).returncode == 2


def test_bash_readonly_sed_not_write_target(tmp_path):
    """v1.90.1（107，×3 标本）：只读 sed（无 -i）不是写向量——地址/文件名
    不再被解析成写目标（活体：sed -n '742,748p' 拦只读探查）。"""
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(
        proj, "sed -n '742,748p' src/auth/login.ts").returncode == 0
    assert run_bash_guard(
        proj, "sed -n '3,9p;12,20p' src/auth/login.ts").returncode == 0


def test_stderr_redirect_relative_target_is_write(tmp_path):
    """v1.92.2（113，野外 F4）：2>相对路径真文件=写目标，参与边界判定。"""
    proj = make_project(tmp_path, status="planning")
    assert run_bash_guard(
        proj, "python3 tool.py 2> src/auth/login.ts").returncode == 2
    assert run_bash_guard(
        proj, "npm run build 2>> build_out.log").returncode == 2


def test_stderr_redirect_absolute_and_fd_dup_not_targets(tmp_path):
    """绝对路径 stderr 日志不提取（F3 摩擦权衡）；2>&1 无文件目标。"""
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(
        proj, "python3 tool.py 2> /tmp/err.log").returncode == 0
    assert run_bash_guard(
        proj, "python3 tool.py 2>&1 | grep x").returncode == 0


def test_bash_harmless_and_devnull_pass(tmp_path):
    """无写目标的命令与 /dev/null 重定向放行（fail-open 防误拦）。"""
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(proj, "python3 -m pytest tests/ -q").returncode == 0
    assert run_bash_guard(proj, "ls src/auth && echo done").returncode == 0
    assert run_bash_guard(proj, "pytest 2>/dev/null").returncode == 0


def test_bash_in_progress_boundary_write_allowed(tmp_path):
    """in-progress 已批准：边界内 Bash 写放行（正常开发流不打断）。"""
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(proj, "rm src/auth/login.ts").returncode == 0


def test_bash_outside_boundary_blocked_when_active(tmp_path):
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(proj, "rm src/other/x.ts").returncode == 2


# ── v1.30：cd 链跟踪（病例：cd 子目录后相对写目标曾被解析到项目根，首例活体误拦）──

def test_bash_cd_chain_relative_target_resolved(tmp_path):
    """cd 子目录后的相对写目标按链上目录解析——不再误拦。"""
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(proj, "cd src && rm auth/login.ts").returncode == 0
    assert run_bash_guard(proj, "cd src && rm other/x.ts").returncode == 2


def test_bash_cd_variable_fail_open(tmp_path):
    proj = make_project(tmp_path, status="planning")
    assert run_bash_guard(proj, "cd $D && rm x.ts").returncode == 0


def test_bash_absolute_target_unaffected(tmp_path):
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(proj, "rm src/auth/login.ts").returncode == 0


# ─── v1.34：config 常设白名单（020 装机债对称修复）+ 跨会话编辑守卫 ────

def test_config_standing_include_whitelists_machine_paths(tmp_path):
    """config boundary.include：装机类机级绝对路径的合法出口——不再逼 bypass。

    病例（2026-09-05 020 装机）：boundary.forbidden 一直被读而 include 从不被读，
    /etc/systemd 装机只能走 5 分钟 bypass 赦免记债。"""
    proj = make_project(tmp_path)
    # 批196：机器路径平台中立（POSIX 的 /etc 在 Windows 解析到盘根外；
    # 守卫对项目外绝对路径按 / 归一匹配，include 模式用 / 形态）
    mroot = str((tmp_path / "machine" / "etc").resolve()).replace(os.sep, "/")
    (proj / ".regress" / "config.json").write_text(
        json.dumps({"boundary": {"include": [mroot + "/system/**"]}}), encoding="utf-8")
    r = run_guard(proj, str((tmp_path / "machine" / "etc" / "system").resolve()
                            / "regress-watchdog.service"))
    assert r.returncode == 0


def test_outside_project_without_include_still_blocks(tmp_path):
    """白名单是出口不是默认：无 config include 时项目外路径照拦（老语义）。"""
    proj = make_project(tmp_path)
    r = run_guard(proj, "/etc/systemd/system/x.service")
    assert r.returncode == 2 and "开发边界" in r.stderr


def test_forbidden_wins_over_include(tmp_path):
    """deny 优先于 allow：同一路径既在 forbidden 又在 include → 拦。"""
    proj = make_project(tmp_path)
    mroot = str((tmp_path / "machine" / "etc").resolve()).replace(os.sep, "/")
    (proj / ".regress" / "config.json").write_text(
        json.dumps({"boundary": {"include": [mroot + "/**"],
                                 "forbidden": [mroot + "/shadow"]}}), encoding="utf-8")
    assert run_guard(proj, str((tmp_path / "machine" / "etc").resolve()
                               / "system" / "x.service")).returncode == 0
    assert run_guard(proj, str((tmp_path / "machine" / "etc" / "shadow").resolve())).returncode == 2


def _stamp_manifest(proj, mid, session):
    mf = proj / ".regress" / "manifests" / f"{mid}.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status:", f"session: {session}\nstatus:", 1), encoding="utf-8")


def test_cross_session_edit_blocked(tmp_path):
    """标本5 活体编辑竞态：文件在他会话活跃清单边界内 → 拦+对焦提示。"""
    proj = make_project(tmp_path)  # R1 in-progress 覆盖 src/auth/**
    _stamp_manifest(proj, "R1", "sess-foreign-0001")
    r = run_guard(proj, proj / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "sess-mine-00002"})
    assert r.returncode == 2 and "跨会话" in r.stderr and "sentinel" in r.stderr


def test_own_session_edit_unaffected(tmp_path):
    """戳==本会话：老行为不变（in-progress 边界内放行）。"""
    proj = make_project(tmp_path)
    _stamp_manifest(proj, "R1", "sess-mine-00002")
    r = run_guard(proj, proj / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "sess-mine-00002"})
    assert r.returncode == 0


# ── 批218 根治档：双 id 工件——双源判等（relay 真身优先，env 陈旧即弃）──

def _write_relay(proj, sid):
    import session_relay as sr
    assert sr.write_relay(str(proj), sid) is True


def test_dual_id_relay_real_passes_edit(tmp_path):
    """双源不一致 fixture：env 旧号 + relay 真身号、清单盖真身号 → 放行。

    REGRESS-261110-b9473428 根治判据：长对话续接换平台号而 shell env 停
    旧号时，守卫按 relay 真身认自己——不再误拦我方写。
    """
    proj = make_project(tmp_path)
    _stamp_manifest(proj, "R1", "sess-real-00003")   # 盖章侧 relay 优先盖真身
    _write_relay(proj, "sess-real-00003")
    r = run_guard(proj, proj / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "old-shell-id"})
    assert r.returncode == 0


def test_dual_id_relay_real_passes_bash_write(tmp_path):
    """同 fixture 的 Bash 写通道：真身会话直通（对抗循环收口）。"""
    proj = make_project(tmp_path)
    _stamp_manifest(proj, "R1", "sess-real-00003")
    _write_relay(proj, "sess-real-00003")
    env = {**os.environ}
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(proj)
    env["CLAUDE_SESSION_ID"] = "old-shell-id"
    r = subprocess.run(
        [sys.executable, GUARD],
        input=json.dumps({"tool_name": "Bash",
                          "tool_input": {"command": "echo x > src/auth/login.ts"}}),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, timeout=10)
    assert r.returncode == 0


def test_dual_id_conflict_union_not_block(tmp_path):
    """批225（issue#8）：冲突不弃 env——清单盖旧 env 号（续接前所戳）而
    relay 已换新真身 → 并集判自己放行（旧号属自有谱系；弃 env=DSH 多会话
    误拦 + ZCode 续接旧清单自拦双病灶。批218 根治档「env 即弃」语义退役，
    其原测试断言的「拦」恰是 issue#8 主诉）。"""
    proj = make_project(tmp_path)
    _stamp_manifest(proj, "R1", "old-shell-id")
    _write_relay(proj, "sess-real-00003")
    r = run_guard(proj, proj / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "old-shell-id"})
    assert r.returncode == 0, r.stderr


def test_payload_anchored_identity_dsh_multi_session(tmp_path):
    """批225（issue#8）端到端：DSH 多会话形态——载荷 sid=真身 A、relay 被
    他会话 B 踩踏（新鲜）。自己（A 戳）清单放行；他会话（B 戳）清单仍拦
    ——payload 锚定排除 relay=误拦与误放双向收口（旧并集语义此处会放行 B）。"""
    proj = make_project(tmp_path)
    _write_relay(proj, "sess-B")  # 他会话踩踏中继（新鲜窗内）
    _stamp_manifest(proj, "R1", "sess-A")
    r1 = run_guard(proj, proj / "src/auth/login.ts",
                   payload={"session_id": "sess-A"})
    assert r1.returncode == 0, r1.stderr
    # 他会话清单 R2（B 戳，同边界）——不得因 relay=B 被并入自己（误放）
    (proj / ".regress" / "manifests" / "R2.md").write_text(
        MANIFEST_TMPL.format(mid="R2", status="in-progress",
                             boundary=BOUNDARY_BLOCK), encoding="utf-8")
    _stamp_manifest(proj, "R2", "sess-B")
    r2 = run_guard(proj, proj / "src/auth/login.ts",
                   payload={"session_id": "sess-A"})
    assert r2.returncode == 2 and "跨会话" in r2.stderr, r2.stderr


def test_dual_id_no_relay_fallback_env(tmp_path):
    """relay 无 id（新会话冷启）→ 回退 env 源（既有单源行为零变化）。"""
    proj = make_project(tmp_path)
    _stamp_manifest(proj, "R1", "sess-mine-00002")
    r = run_guard(proj, proj / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "sess-mine-00002"})
    assert r.returncode == 0


def test_unstamped_manifest_stays_shared(tmp_path):
    """无戳清单=共享语义（老清单不受会话作用域影响）。"""
    proj = make_project(tmp_path)
    r = run_guard(proj, proj / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "sess-mine-00002"})
    assert r.returncode == 0


# ─── v1.77（066）：写目标提取误判根治——引号内容/heredoc 体 ────────

def _bg():
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("bg-unit", GUARD)
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_dequoted_payload_command_word_not_target():
    """活体回放：载荷引号内英文命令词（install…）不再把后续文本当写目标。"""
    m = _bg()
    payload = '\'{"summary":"B9 install smoke 按顾问提醒保留 无新决策点"}\''
    cmd = "python3 tool.py . add r " + payload
    assert m.extract_write_targets(cmd, "/tmp/p") == []


def test_heredoc_body_not_targets_but_redir_is():
    """heredoc 体内的 rm/重定向样文本不收；cat 的重定向本体仍收。"""
    m = _bg()
    cmd = ("cat > /tmp-decoy/out.sh <<'EOF'\n"
           "cd /x && rm -rf important\n"
           "echo hi > inner.txt\n"
           "EOF\n"
           "echo done")
    ts = m.extract_write_targets(cmd, "/tmp/p")
    assert any(t.endswith("out.sh") for t in ts)
    assert not any("important" in t or "inner.txt" in t for t in ts)


def test_redirect_dequoted_comparison_not_target():
    """第四标本回放（071）：载荷引号内比较符 >=3 不再成写目标。"""
    m = _bg()
    payload = '\'{"summary":"hits 大于等于 3 即 >=3"}\''
    assert m.extract_write_targets(
        "python3 tool.py . add r " + payload, "/tmp/p") == []


def test_redirect_herestring_and_real_writes():
    """herestring 不中；裸目标与引号目标双形态真写仍收（不漏真写）。"""
    m = _bg()
    assert m.extract_write_targets("grep foo <<< 'word'", "/tmp/p") == []
    ts = m.extract_write_targets("echo x > /tmp/out.txt", "/tmp/p")
    assert any(t.endswith("/tmp/out.txt") for t in ts)
    ts = m.extract_write_targets("echo x > 'my file.txt'", "/tmp/p")
    assert any(t.endswith("my file.txt") for t in ts)


def test_quoted_redirection_target_still_caught():
    """真写不漏：引号目标形态仍被收。"""
    m = _bg()
    ts = m.extract_write_targets("echo x > 'my file.txt'", "/tmp/p")
    assert any(t.endswith("my file.txt") for t in ts)
    ts = m.extract_write_targets('echo x > "另一档.txt"', "/tmp/p")
    assert any(t.endswith("另一档.txt") for t in ts)


def test_write_targets_pip_install_forms_zero():
    """批165（163 活体标本）：pip install 包名非写目标；2>&1 管道形态不再
    产「2>」幻影（动词捕获组在 & 处截断的根修）。"""
    m = _bg()
    for cmd in (
        "pip install --user --quiet ruff mypy",
        "pip3 install --user pytest-cov",
        "pip install --user --break-system-packages --quiet -i "
        "https://pypi.tuna.tsinghua.edu.cn/simple pytest-cov",
        "python3 -m pip install --user ruff",
        "pip install x 2>&1 | tail -2; echo done; ruff --version && mypy --version",
    ):
        assert m.extract_write_targets(cmd, "/proj") == [], cmd


def test_write_targets_coreutils_install_kept():
    """反向钉（批165 FP1 防过宽）：coreutils install 的目标文件仍被捕。"""
    m = _bg()
    ts = m.extract_write_targets("install -m 755 src/server dst/bin", "/proj")
    # 批196/197：extract 返回 os.path.join 原生形态（Windows 内段保留 /）
    assert ts == [os.path.join("/proj", "dst/bin")]


def test_memories_dir_exempt_from_project_forbidden():
    """批190（公网 issue#1②）：~/.zcode/cli/memories/** 是跨会话治理资产，
    项目 forbidden 含 ~/.zcode/** 罩配置面时不误伤记忆写入。"""
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
    import boundary_guard as bg
    mem = os.path.expanduser("~/.zcode/cli/memories")
    assert bg.is_exempt("x", os.path.join(mem, "projects", "t", "memory", "MEMORY.md"))
    # 注意：regress-guard 路径本就被 is_exempt 放行（"regress-guard" in fp_abs
    # 既有行为），本测试只钉"memories 目录被豁免"——正例即可，负例用别的路径
    assert not bg.is_exempt("x", os.path.expanduser("~/.zcode/other-config.json"))


# ─── 批193（公网 issue#2 P0-2）：PowerShell 写动词 ───

def test_powershell_write_verbs_detected(tmp_path):
    """Set-Content/Out-File/New-Item 应解析出写目标（dsh pwsh 写入面）。"""
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
    import boundary_guard as bg
    t1 = bg.extract_write_targets("Set-Content -Path out.txt -Value hello", str(tmp_path))
    assert any("out.txt" in p for p in t1), t1
    t2 = bg.extract_write_targets("Out-File -FilePath log.txt -InputObject data", str(tmp_path))
    assert any("log.txt" in p for p in t2), t2
    t3 = bg.extract_write_targets("New-Item -Path newdir -ItemType Directory", str(tmp_path))
    assert any("newdir" in p for p in t3), t3


def test_powershell_set_content_bare_position(tmp_path):
    """裸位置参数形态（无 -Path 前缀）也应识别。"""
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
    import boundary_guard as bg
    t = bg.extract_write_targets("Set-Content out.txt hello", str(tmp_path))
    assert any("out.txt" in p for p in t), t


# ─── 批194（issue#2 遗留1/2）：参数顺序+覆盖面 ───

def test_powershell_new_item_param_order(tmp_path):
    """-ItemType Directory -Path newdir → 目标是 newdir 不是 Directory（v2.8.2 误报标本）。"""
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
    import boundary_guard as bg
    t = bg.extract_write_targets("New-Item -ItemType Directory -Path newdir", str(tmp_path))
    assert any("newdir" in p for p in t), t
    assert not any("Directory" in p for p in t), f"Directory 不应被捕: {t}"


def test_powershell_copy_move_second_positional(tmp_path):
    """Copy-Item/Move-Item 目标是第二个位置参数（第一个是源）。"""
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
    import boundary_guard as bg
    t = bg.extract_write_targets("Copy-Item a.txt out/b.txt", str(tmp_path))
    assert any("b.txt" in p for p in t), t
    t2 = bg.extract_write_targets("Move-Item a.txt b.txt", str(tmp_path))
    assert any("b.txt" in p for p in t2), t2


def test_powershell_full_verb_coverage(tmp_path):
    """六个遗留缺口：Remove-Item/Rename-Item/Tee-Object/Clear-Content 等。"""
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
    import boundary_guard as bg
    for cmd, expect in [
        ("Remove-Item data/x.txt", "x.txt"),
        ("Rename-Item a.txt b.txt", "a.txt"),
        ("Tee-Object -FilePath t.log", "t.log"),
        ("Clear-Content -Path c.txt", "c.txt"),
    ]:
        t = bg.extract_write_targets(cmd, str(tmp_path))
        assert any(expect in p for p in t), f"'{cmd}' → {t}（应为 {expect}）"


# ─── 批233（评审 P1-8）：多层 .regress 根并集——v1.93 在途补丁补测试落地 ──
#
# 病根：find_project_dir 停在最近的 .regress 根。会话锚在子层（子包 / worktree）
# 时父层清单与禁改区整体失明（通途双层布局：主仓根 + 子包各一份 .regress）。

def make_two_layer(tmp_path):
    """父层 outer/ 有 .regress（初始无清单），子层 outer/pkg/ 另有 .regress。"""
    outer = tmp_path / "outer"
    pkg = outer / "pkg"
    (outer / ".regress" / "manifests").mkdir(parents=True)
    (pkg / ".regress" / "manifests").mkdir(parents=True)
    for d in ("pkg/src/auth", "pkg/src/other", "pkg/src/third", "src/auth", "src/other"):
        (outer / d).mkdir(parents=True)
    return outer, pkg


def _write_layer_manifest(root, mid, files, status="in-progress", session=""):
    lines = "\n".join(f'  - {{id: F{i + 1}, file: "{f}"}}' for i, f in enumerate(files))
    sess = f"session: {session}\n" if session else ""
    (root / ".regress" / "manifests" / f"{mid}.md").write_text(
        f"---\nid: {mid}\nrequirement: \"t\"\n{sess}status: {status}\n"
        f"planned_changes:\n{lines}\n---\nbody\n", encoding="utf-8")


def test_multilayer_child_anchor_sees_parent_manifest(tmp_path):
    """锚在子层：父层清单边界内的文件放行、边界外的拦（补丁前父层清单整体失明）。"""
    outer, pkg = make_two_layer(tmp_path)
    _write_layer_manifest(outer, "P1", ["pkg/src/auth/login.ts"])
    assert run_guard(pkg, pkg / "src/auth/login.ts").returncode == 0
    r = run_guard(pkg, pkg / "src/other/x.ts")
    assert r.returncode == 2 and "开发边界" in r.stderr and "P1" in r.stderr


def test_multilayer_bash_write_target_sees_parent_manifest(tmp_path):
    """Bash 写目标走同一套并集判定（子层锚点下的相对目标）。"""
    outer, pkg = make_two_layer(tmp_path)
    _write_layer_manifest(outer, "P1", ["pkg/src/auth/login.ts"])
    env = {**os.environ}
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(pkg)
    for cmd, expect in (("echo x > src/auth/login.ts", 0),
                        ("echo x > src/other/x.ts", 2)):
        r = subprocess.run(
            [sys.executable, GUARD],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=10)
        assert r.returncode == expect, f"{cmd} → {r.returncode}: {r.stderr[-200:]}"


def test_multilayer_both_layers_union(tmp_path):
    """父层与子层各一份活跃清单：边界取并集，都不在边界内的文件被拦。"""
    outer, pkg = make_two_layer(tmp_path)
    _write_layer_manifest(outer, "P1", ["pkg/src/auth/login.ts"])
    _write_layer_manifest(pkg, "C1", ["src/other/x.ts"])
    assert run_guard(pkg, pkg / "src/auth/login.ts").returncode == 0
    assert run_guard(pkg, pkg / "src/other/x.ts").returncode == 0
    assert run_guard(pkg, pkg / "src/third/y.ts").returncode == 2


def test_multilayer_parent_foreign_manifest_blocks(tmp_path):
    """父层的他会话清单（租约未过期）同样触发跨会话编辑守卫。"""
    outer, pkg = make_two_layer(tmp_path)
    _write_layer_manifest(outer, "P1", ["pkg/src/auth/login.ts"],
                          session="sess-foreign-0001")
    r = run_guard(pkg, pkg / "src/auth/login.ts",
                  extra_env={"CLAUDE_SESSION_ID": "sess-mine-00002"})
    assert r.returncode == 2 and "跨会话" in r.stderr, r.stderr


def test_multilayer_bypass_at_either_layer(tmp_path):
    """bypass 任一层生效即赦：父层赦免救得回子层的待批准清单，反之亦然。"""
    from datetime import datetime, timedelta
    until = (datetime.now() + timedelta(minutes=10)).isoformat()
    outer, pkg = make_two_layer(tmp_path)
    _write_layer_manifest(pkg, "C1", ["src/auth/login.ts"], status="planning")
    _set_config(outer, {"bypass_until": until})
    assert run_guard(pkg, pkg / "src/auth/login.ts").returncode == 0, "父层 bypass 未赦免"
    _set_config(outer, {})
    assert run_guard(pkg, pkg / "src/auth/login.ts").returncode == 2, "撤掉 bypass 须恢复拦截"
    _write_layer_manifest(outer, "P1", ["pkg/src/auth/login.ts"], status="planning")
    _set_config(pkg, {"bypass_until": until})
    assert run_guard(pkg, pkg / "src/auth/login.ts").returncode == 0, "子层 bypass 未赦免"


def test_multilayer_bypass_rescues_fail_closed(tmp_path):
    """崩溃兜底路径与主路径同律：载荷畸形时父层的 bypass 也救得回来
    （否则「守卫坏了」会变成连 bypass 都救不回的死锁）。"""
    from datetime import datetime, timedelta
    outer, pkg = make_two_layer(tmp_path)
    _set_config(outer, {"bypass_until": (datetime.now() + timedelta(minutes=10)).isoformat()})
    env = {**os.environ}
    env.pop("ZCODE_PROJECT_DIR", None)
    env["CLAUDE_PROJECT_DIR"] = str(pkg)
    r = subprocess.run([sys.executable, GUARD], input="not json",
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=10)
    assert r.returncode == 0, r.stderr[-300:]


def test_multilayer_forbidden_union(tmp_path):
    """父层声明的禁改区管到子层内的文件（禁改区与任务边界无关）。"""
    outer, pkg = make_two_layer(tmp_path)
    _set_config(outer, {"boundary": {"forbidden": ["pkg/legacy/**"]}})
    assert run_guard(pkg, pkg / "legacy/old.ts").returncode == 2


def test_multilayer_standing_include_union(tmp_path):
    """父层 config 的常设白名单对子层内文件同样生效。"""
    outer, pkg = make_two_layer(tmp_path)
    _write_layer_manifest(outer, "P1", ["pkg/src/auth/login.ts"])
    _set_config(outer, {"boundary": {"include": ["pkg/src/other/**"]}})
    assert run_guard(pkg, pkg / "src/other/x.ts").returncode == 0
    assert run_guard(pkg, pkg / "src/third/y.ts").returncode == 2


def test_multilayer_sibling_root_not_unioned(tmp_path):
    """并集只沿祖先链：同级目录的 .regress（不是祖先）不并入——否则任何
    一份邻近的清单都能把边界撑宽。"""
    outer, _pkg = make_two_layer(tmp_path)
    sibling = tmp_path / "sibling"
    (sibling / ".regress" / "manifests").mkdir(parents=True)
    _write_layer_manifest(outer, "P1", ["src/auth/login.ts"])
    _write_layer_manifest(sibling, "S1", ["src/other/x.ts"])
    assert run_guard(outer, outer / "src/auth/login.ts").returncode == 0
    assert run_guard(outer, outer / "src/other/x.ts").returncode == 2


# ─── v2.8.41（批244）：写目标动词只在命令词位置才算 ─────────────────────
# 标本（2026-11-24 实测，评审 P1-7）：「docker rm 容器名」「npm rm 包名」
# 「git rm --cached 路径」都被当成在写项目内的同名文件，进而触发越界拦截——
# 真实项目 T 为此立过「先清理后收尾」的顺序规则。

def _targets(cmd):
    sys.path.insert(0, os.path.join(GUARD, "..", "scripts"))
    import importlib.util as ilu
    spec = ilu.spec_from_file_location(f"bg-cw-{abs(hash(cmd))}", GUARD)
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return sorted(m.extract_write_targets(cmd, "/home/someone/proj"))


def test_subcommand_rm_is_not_a_write_target():
    """docker、npm、git 的子命令里的 rm/mv/cp 不是在写项目里的文件。"""
    for cmd in ("docker rm mycontainer", "sudo docker rm c1 c2", "npm rm pkg",
                "pnpm rm pkg", "yarn remove pkg", "git rm -r --cached x",
                "git rm --cached path/to/file.py", "git mv a b", "docker cp a b",
                "kubectl delete pod x", "grep rm file", "echo rm something",
                "git checkout -- rm"):
        assert _targets(cmd) == [], (cmd, _targets(cmd))


def test_rm_at_command_word_position_still_extracted():
    """rm 本身，以及 sudo、env、time、xargs、管道、分隔符之后的 rm 与 mv，照常提取。"""
    assert _targets("rm -rf build") == ["/home/someone/proj/build"]
    assert _targets("rm file.txt") == ["/home/someone/proj/file.txt"]
    assert _targets("sudo rm -rf /etc/x") == ["/etc/x"]
    assert _targets("doas rm -f /etc/y") == ["/etc/y"]
    assert _targets("env FOO=1 rm -f a") == ["/home/someone/proj/a"]
    assert _targets("cd d && rm -rf out") == ["/home/someone/proj/d/out"]
    assert _targets("echo hi; rm a b") == ["/home/someone/proj/a", "/home/someone/proj/b"]
    assert _targets("mv a b") == ["/home/someone/proj/b"]
    assert _targets("sudo mv a b") == ["/home/someone/proj/b"]
    assert _targets("cat x | sudo tee out.txt") == ["/home/someone/proj/out.txt"]
    assert _targets("time rm -rf z") == ["/home/someone/proj/z"]
    assert _targets("nohup rm -rf w") == ["/home/someone/proj/w"]
    # 包装词自己不在命令词位置时不算：echo sudo 后面的 rm 不是 rm
    assert _targets("echo sudo rm x") == []


def test_rm_inside_subshell_eval_exec_is_extracted():
    """命令替换与反引号里的 rm 照常提取；eval、bash -c、find -exec 形态不产生幻影目标。"""
    got = _targets("$(rm -rf cache)")
    assert got and all("cache" in t for t in got), got
    got = _targets("echo `rm -rf tmp`")
    assert got and all("tmp" in t for t in got), got
    # eval / bash -c 的载荷在去引号时置空（引号内是数据）：不提取，也不产生幻影目标
    assert _targets("eval 'rm -rf x'") == []
    assert _targets("bash -c 'rm -rf y'") == []
    # find -exec 的目标是 {}：不确定就不编
    assert _targets("find . -name x -exec rm -rf {} +") == []


# ── 批251：任务边界只管产品代码 + 无单时刻把话说对 + 拦截入地层 ──────────

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")


def _git(proj, *args):
    subprocess.run(["git", "-C", str(proj), *args], check=True,
                   capture_output=True, text=True, encoding="utf-8")


def make_git_project(tmp_path, status="in-progress", ignore=".local/\nnode_modules/\n"):
    """批251：豁免判定要问 git，所以夹具必须是真 git 仓；src 两个文件已提交；配了禁改区。"""
    proj = make_project(tmp_path, status=status)
    (proj / "src" / "auth" / "login.ts").write_text("a\n", encoding="utf-8")
    (proj / "src" / "other" / "db.ts").write_text("b\n", encoding="utf-8")
    _git(proj, "init", "-q")
    (proj / ".gitignore").write_text(ignore, encoding="utf-8")
    _git(proj, "add", ".gitignore", "src")
    _git(proj, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]}})
    return proj


def _put(proj, rel, text="x\n"):
    p = proj / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


JOURNAL_ON = {"REGRESS_JOURNAL": "on"}


def _rg(proj, path, **kw):
    """批251 用例默认开地层：conftest 为了保护别的测试把地层全局关了。"""
    kw["extra_env"] = {**JOURNAL_ON, **kw.get("extra_env", {})}
    return run_guard(proj, path, **kw)


def run_bash(proj, cmd, **kw):
    return _rg(proj, "", tool="Bash", payload={"tool_input": {"command": cmd}}, **kw)


def _journal(proj):
    p = proj / ".regress" / "journal" / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


@needs_git
def test_ignored_local_artifact_is_not_boundary(tmp_path):
    """被 git 忽略的本地产物（PR 合并后留存的走查截图）不进任务边界：放行，留一行豁免。
    真仓 T 为同一动作反复开过 5–7 个 bypass 窗。"""
    proj = make_git_project(tmp_path)
    _put(proj, ".local/ui-evidence/a.png")
    r = _rg(proj, proj / ".local" / "ui-evidence" / "a.png")
    assert r.returncode == 0, r.stderr
    assert [(e["kind"], e["rule"], e["target"], e["tool"]) for e in _journal(proj)] == [
        ("boundary_exempt", "ignored", ".local/ui-evidence/a.png", "Edit")]
    r = run_bash(proj, "cp src/auth/login.ts .local/ui-evidence/b.png")
    assert r.returncode == 0, r.stderr
    assert _journal(proj)[-1]["target"] == ".local/ui-evidence/b.png"


@needs_git
@pytest.mark.parametrize("rel,ignore", [
    ("node_modules/pkg/index.js", "node_modules/\n"),
    (".env.local", ".env*\n"),
    ("config/live-media.local.env", "config/*.local.env\n"),
    ("vendor/lib.js", "vendor/\n"),
    (".git/config", ""),
])
def test_code_dependency_and_env_paths_are_not_local_artifacts(tmp_path, rel, ignore):
    """被忽略但不是本地产物：依赖、第三方、env（真仓 T 的 config/live-media.local.env 是
    真实直播参数）、.git——照拦。"""
    proj = make_git_project(tmp_path, ignore=ignore)
    if rel != ".git/config":
        _put(proj, rel)
    r = _rg(proj, proj / rel)
    assert r.returncode == 2, r.stderr
    assert "开发边界拦截" in r.stderr


@needs_git
def test_tracked_file_matching_ignore_rule_is_still_blocked(tmp_path):
    """已跟踪文件即使命中忽略规则也不算本地产物（git 的定义：被跟踪的文件不受忽略规则管）。"""
    proj = make_git_project(tmp_path)
    # 规则加在提交之后：先写规则的话 git add 会跳过它，文件就真没被跟踪
    (proj / ".gitignore").write_text(".local/\nsrc/other/\n", encoding="utf-8")
    r = _rg(proj, proj / "src" / "other" / "db.ts")
    assert r.returncode == 2
    assert [(e["cls"], e["tkind"]) for e in _journal(proj)] == [("out_of_boundary", "已跟踪")]


@needs_git
def test_ignored_path_claimed_by_other_session_manifest_is_still_protected(tmp_path):
    """豁免只挂在「没有清单认领」的分支：被他会话清单声明的被忽略路径照旧按跨会话拦。"""
    proj = make_git_project(tmp_path)
    _put(proj, ".local/owned.ts")
    (proj / ".regress" / "manifests" / "R2.md").write_text(
        MANIFEST_TMPL.format(mid="R2", status="in-progress", boundary="").replace(
            "status: in-progress", "status: in-progress\nsession: sess-other").replace(
            'file: "src/auth/login.ts"', 'file: ".local/owned.ts"'), encoding="utf-8")
    r = _rg(proj, proj / ".local" / "owned.ts", payload={"session_id": "sess-me"})
    assert r.returncode == 2
    assert "跨会话" in r.stderr
    assert [(e["kind"], e["cls"]) for e in _journal(proj)] == [("boundary_blocked", "cross_session")]


@needs_git
def test_forbidden_zone_wins_over_local_artifact(tmp_path):
    """禁改区先于豁免（deny 先于 allow）。"""
    proj = make_git_project(tmp_path)
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**", ".local/**"]}})
    _put(proj, ".local/ui-evidence/a.png")
    r = _rg(proj, proj / ".local" / "ui-evidence" / "a.png")
    assert r.returncode == 2
    assert "禁改区" in r.stderr
    assert _journal(proj)[0]["cls"] == "forbidden"


@needs_git
def test_symlink_from_ignored_dir_to_tracked_file_is_not_exempt(tmp_path):
    """经被忽略目录里的符号链接写已跟踪文件：按真实路径判，照拦。"""
    proj = make_git_project(tmp_path)
    (proj / ".local").mkdir()
    try:
        os.symlink(proj / "src" / "other" / "db.ts", proj / ".local" / "link.ts")
    except (OSError, NotImplementedError):
        pytest.skip("此平台建不了符号链接")
    r = _rg(proj, proj / ".local" / "link.ts")
    assert r.returncode == 2
    assert [(e["tkind"], e["target"]) for e in _journal(proj)] == [("已跟踪", "src/other/db.ts")]


@needs_git
def test_local_artifacts_can_be_switched_off_by_config(tmp_path):
    proj = make_git_project(tmp_path)
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"], "local_artifacts": False}})
    _put(proj, ".local/ui-evidence/a.png")
    assert _rg(proj, proj / ".local" / "ui-evidence" / "a.png").returncode == 2


@needs_git
def test_local_artifact_check_without_git_falls_back_to_old_behavior(tmp_path):
    """git 不在：判不出被忽略，按不豁免处理——判决同批251 之前，类别如实记「未知」。"""
    proj = make_git_project(tmp_path)
    _put(proj, ".local/ui-evidence/a.png")
    r = _rg(proj, proj / ".local" / "ui-evidence" / "a.png", extra_env={"PATH": ""})
    assert r.returncode == 2
    assert [(e["cls"], e["tkind"]) for e in _journal(proj)] == [("out_of_boundary", "未知")]


@needs_git
def test_target_kinds_are_recorded(tmp_path):
    """地层行里的目标类别给传感器分拣：已跟踪 / 被忽略 / 未跟踪 / 新文件 / 项目外。"""
    proj = make_git_project(tmp_path)
    _put(proj, "junkdir/big.bin")
    cases = [("Edit", proj / "src" / "other" / "db.ts", "已跟踪"),
             ("Edit", proj / "node_modules" / "pkg" / "index.js", "被忽略"),
             ("Bash", "rm -rf junkdir", "未跟踪"),
             ("Edit", proj / "src" / "new.ts", "新文件"),
             ("Edit", tmp_path / "elsewhere" / "x.ts", "项目外")]
    got = []
    for tool, target, _kind in cases:
        r = run_bash(proj, target) if tool == "Bash" else _rg(proj, target)
        assert r.returncode == 2, (target, r.stderr)
        got.append(_journal(proj)[-1]["tkind"])
    assert got == [kind for _t, _p, kind in cases]


def test_no_manifest_with_forbidden_zone_blocks_with_honest_message(tmp_path):
    """配了禁改区 + 没有活跃清单：判决不变（继续拦——提交门禁对无清单的提交照常放行，
    这里是唯一挡着无单可改的那道），消息说实话并给出路。旧文案列着一个空的清单名单
    （真仓 T 的人类明令删杂物被拦后开窗）。"""
    proj = make_project(tmp_path, status="done")
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]}})
    r = _rg(proj, proj / "src" / "other" / "db.ts")
    assert r.returncode == 2
    assert "当前无活跃清单" in r.stderr and "--reopen" in r.stderr
    assert "boundary.include" in r.stderr and "/regress-plan" in r.stderr
    assert "不在任何活跃清单（）" not in r.stderr
    assert [(e["cls"], e["tkind"]) for e in _journal(proj)] == [("no_manifest", "新文件")]


def test_no_manifest_with_forbidden_zone_still_blocks_unclassifiable_paths(tmp_path):
    """非 git 仓判不出「被忽略」：无单时刻照拦（判决同批251 之前），不猜。"""
    proj = make_project(tmp_path, status="done")
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]}})
    _put(proj, ".local/ui-evidence/a.png")
    assert _rg(proj, proj / ".local" / "ui-evidence" / "a.png").returncode == 2


def test_blocks_are_journaled_and_passes_are_not(tmp_path):
    """拦截入地层（类别 + 目标）；放行不留行。"""
    proj = make_project(tmp_path)
    r = _rg(proj, proj / "src" / "other" / "db.ts")
    assert r.returncode == 2
    assert [(e["kind"], e["cls"], e["target"], e["active"]) for e in _journal(proj)] == [
        ("boundary_blocked", "out_of_boundary", "src/other/db.ts", 1)]
    assert _rg(proj, proj / "src" / "auth" / "login.ts").returncode == 0
    assert len(_journal(proj)) == 1


def test_each_block_branch_is_journaled_with_its_class(tmp_path):
    """禁改区 / 待批准 / 受阻 / 越界 四个分支各记各的类别。"""
    proj = make_project(tmp_path, status="planning")
    (proj / "legacy").mkdir()
    _set_config(proj, {"boundary": {"forbidden": ["legacy/**"]}})
    assert _rg(proj, proj / "legacy" / "old.ts").returncode == 2
    assert _rg(proj, proj / "src" / "auth" / "login.ts").returncode == 2
    assert _rg(proj, proj / "src" / "other" / "db.ts").returncode == 2
    assert [e["cls"] for e in _journal(proj)] == ["forbidden", "planning", "out_of_boundary"]
    mf = proj / ".regress" / "manifests" / "R1.md"
    mf.write_text(mf.read_text(encoding="utf-8").replace(
        "status: planning", 'status: blocked\nblocked:\n  reason: "r"\n  need: "n"'),
        encoding="utf-8")
    assert _rg(proj, proj / "src" / "auth" / "login.ts").returncode == 2
    assert _journal(proj)[-1]["cls"] == "task_blocked"


def test_journal_off_keeps_verdicts_and_writes_nothing(tmp_path):
    proj = make_project(tmp_path)
    assert _rg(proj, proj / "src" / "other" / "db.ts",
                     extra_env={"REGRESS_JOURNAL": "off"}).returncode == 2
    assert _journal(proj) == []


def test_journal_failure_never_changes_the_verdict(tmp_path):
    """地层写不成（journal 路径被普通文件占住）：拦截照拦、放行照放，不抛异常。"""
    proj = make_project(tmp_path)
    (proj / ".regress" / "journal").write_text("占位", encoding="utf-8")
    r = _rg(proj, proj / "src" / "other" / "db.ts")
    assert r.returncode == 2 and "开发边界拦截" in r.stderr
    assert _rg(proj, proj / "src" / "auth" / "login.ts").returncode == 0


def test_fail_closed_block_is_journaled(tmp_path):
    proj = make_project(tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "ZCODE_PROJECT_DIR"}
    env["CLAUDE_PROJECT_DIR"] = str(proj)
    env["REGRESS_JOURNAL"] = "on"
    r = subprocess.run([sys.executable, GUARD], input="not json", capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env, timeout=10)
    assert r.returncode == 2
    assert [(e["kind"], e["cls"]) for e in _journal(proj)] == [("boundary_blocked", "fail_closed")]


# ─── 批253 A5：重定向判定按 shlex 词元（引号内任何字符不参与） ──────────────
# 通途 2026-12-01 实测：旧正则把命令文本里的 `->`、含 \" 的转义引号串、`-e {}`、
# `printf %s` 误判成重定向目标，一天拦 91 次 Bash、至少 9 条误拦。

_BG = None


def _bg():
    global _BG
    if _BG is None:
        sys.path.insert(0, os.path.abspath(os.path.join(
            os.path.dirname(__file__), "..", "hooks", "scripts")))
        import boundary_guard as m
        _BG = m
    return _BG


_A5_NOT_TARGETS = [
    # 不判写目标（引号内 -> / > / 转义引号串不参与）
    'python3 -c \'print("%s" % (a,))\'',
    'echo "->" in x',
    "perl -ne 'if($s=~/REGRESS-(?:\\d{6}|x)/){my $id=$&}'",
    "awk '$2+0 >= 1796 {print}'",
    'echo "a -> b"',
    'grep -e "x > y" f',
    'python3 j.py \'{"a": "x > y"}\'',
    'printf %s "hello"',
    "node -e '{\"k\": \"a > b\"}'",
    'git log --format="%s -> %h"',
    "cmd 2>&1",
]


_A5_IS_TARGETS = [
    # 仍判写目标（未加引号的重定向词元 + 目标词；引号目标剥壳）
    ("cat > f", ["f"]),
    ("cmd >> f", ["f"]),
    ("2> err", ["err"]),
    ("2>err.log", ["err.log"]),
    ("&> all", ["all"]),
    ('cat > "my file"', ["my file"]),
    ("cat >'q f'", ["q f"]),
    ("ls | tee f", ["f"]),
    ("python3 tool.py 2> err.log", ["err.log"]),
]


@pytest.mark.parametrize("cmd", _A5_NOT_TARGETS)
def test_a5_quoted_text_is_not_write_target(cmd):
    """引号内的 ->/> 与转义引号串不产出写目标（词元化判定）。"""
    assert _bg()._seg_write_targets(cmd) == set(), cmd


@pytest.mark.parametrize("cmd,want", _A5_IS_TARGETS)
def test_a5_real_redirection_still_target(cmd, want):
    """真重定向（含引号目标、fd 前缀相对路径）仍判写目标。"""
    got = _bg()._seg_write_targets(cmd)
    assert all(w in got for w in want), f"{cmd} -> {got}"


def test_a5_unquoted_arrow_is_bash_redirection(tmp_path):
    """未加引号的 `echo a -> b` 在 bash 本就是重定向——判写目标是正确的
    （planning 边界内拦）；引号内的 `echo "a -> b"` 放行。"""
    proj = make_project(tmp_path, status="planning")
    assert run_bash_guard(proj, 'echo "a -> b"').returncode == 0
    assert run_bash_guard(proj, "echo a -> b").returncode == 2


def test_a5_stderr_abs_log_not_extracted(tmp_path):
    """v1.92.2 取舍保留：fd 前缀重定向到绝对路径（stderr 日志）不提取。"""
    proj = make_project(tmp_path, status="in-progress")
    assert run_bash_guard(
        proj, "python3 tool.py 2> /tmp/err.log").returncode == 0


def test_a5_unclosed_quote_falls_back_to_regex(tmp_path):
    """引号未闭合 → shlex 抛 ValueError → 回退旧正则路径，不开口子
    （旧路径对裸 > 仍判真重定向）。"""
    m = _bg()
    got = m._seg_write_targets("echo 'unclosed > f")
    assert "f" in got


def test_a5_split_segments_keeps_quotes_whole():
    """引号感知切段：引号串里的 ; && || 不切段（re.split 会切断单引号串，
    shlex 引号状态残缺后回退旧正则=误拦原样保留——回放 #33/#34/#50/#95 根因）。"""
    m = _bg()
    body = "echo 'a; b' && node -e 'x(\"->\") in y; z' ; tail f"
    segs = m._split_segments(body)
    assert len(segs) == 3, segs
    assert "a; b" in segs[0]
    assert 'x("->") in y; z' in segs[1]


def test_a5_boundary_replay_reports_changes(tmp_path):
    """回放脚本机制：新旧实现对已知误拦样本判定不同、对真写样本判定一致。
    误拦样本须是「引号串内含分隔符」形态——旧 re.split 把单/双引号串从中间
    切断后引号失衡，载荷里的 `->` 才裸露成假目标（通途回放 #33 的形态）。"""
    sys.path.insert(0, os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "scripts")))
    import boundary_replay as br
    samples = [
        'node -e "const a = 1; foo(a -> b)"',  # 引号串内有 ; + ->：旧误判，新放行
        "echo hi > out.txt",                    # 真写：两版一致（不在变化清单）
    ]
    changes, total = br.replay(samples, str(tmp_path))
    assert total == 2
    assert {c["index"] for c in changes} == {1}
    assert changes[0]["new"] == []
    d = str(tmp_path)
    assert any(p.endswith("out.txt")
               for p in br._extract_old("echo hi > out.txt", d))
    assert any(p.endswith("out.txt") for p in
               br.bg.extract_write_targets("echo hi > out.txt", d))


def test_a5_numeric_arg_before_redirect_is_fd1_write(tmp_path):
    """回放 #89 回归钉：`--port 3012 >/tmp/x.log` 的 3012 是参数（数字与 >
    之间有空白），`>` 是 fd1 重定向——真写必须提取，不得误当 fd 前缀豁免。
    紧贴形态（`2>err.log`）才是 io_number，走 v1.92.2 绝对路径豁免。"""
    m = _bg()
    assert "/tmp/x.log" in m._seg_write_targets(
        "pnpm exec next start --port 3012 >/tmp/x.log")
    assert "/tmp/a.log" in m._seg_write_targets(
        "java -Xmx2g -jar a.jar > /tmp/a.log 2>&1")
    assert m._seg_write_targets("python3 tool.py 2> /tmp/err.log") == set()


def test_a5_combined_fd_dup_then_abs_log(tmp_path):
    """review54 #3①：`cmd 2>&1>/tmp/out.log` 连写——`&1` 是流复制目标，
    `1>` 不得标 fd 哨兵（lookbehind 排 &）；只提取真目标 /tmp/out.log。"""
    m = _bg()
    assert m._seg_write_targets("cmd 2>&1>/tmp/out.log") == {"/tmp/out.log"}


def test_a5_readwrite_and_noclobber_are_targets(tmp_path):
    """review54 #3②：`<>`（读写）与 `>|`（noclobber 强制覆盖）是真写——
    旧正则判、词元正则必须等宽覆盖，否则冻结区写入放行回归。"""
    proj = make_project(tmp_path, status="planning")
    assert run_bash_guard(proj, "cmd <> src/auth/login.ts").returncode == 2
    assert run_bash_guard(proj, "cmd >| src/auth/login.ts").returncode == 2
    assert _bg()._seg_write_targets("cmd <> src/auth/login.ts") == {
        "src/auth/login.ts"}
    assert _bg()._seg_write_targets("cmd >| src/auth/login.ts") == {
        "src/auth/login.ts"}
