"""AI 续作友好度·实测（批249，history.py aifriendly）的单元测试。

夹具直接往临时 .regress 里写带显式时间戳的事件与清单——读数全靠既有记录派生，
夹具就是「门禁已经记下的事」。时间一律相对固定的 NOW，断言不依赖真实时钟。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

LIB = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib")
sys.path.insert(0, LIB)

from history import (BLOCK_CLASSES, BYPASS_BUCKETS, ROUTES, aifriendly, design_feed,  # noqa: E402
                     escalations, format_aifriendly, format_design_feed, format_escalations)

NOW = datetime(2026, 11, 30, 20, 0, 0)


@pytest.fixture
def project(tmp_path):
    """项目根：.regress 在根下。返回 (root, regress_dir)，都是 str。"""
    rdir = tmp_path / ".regress"
    (rdir / "manifests").mkdir(parents=True)
    return str(tmp_path), str(rdir)


def _ts(days_ago, hour=12):
    return (NOW - timedelta(days=days_ago)).replace(hour=hour).isoformat()


def _ev(event, days_ago, _hour=12, **fields):
    row = {"timestamp": _ts(days_ago, _hour), "event": event, "manifest_id": "R1",
           "schema_version": 1, "session_id": "s1"}
    row.update(fields)
    return json.dumps(row, ensure_ascii=False)


def _write_history(rdir, live=(), archive=()):
    for name, rows in (("history.jsonl", live), ("history-archive.jsonl", archive)):
        if rows:
            (Path(rdir) / name).write_text("\n".join(rows) + "\n", encoding="utf-8")


def _gate_traffic(count, first_day=10):
    """窗口内的门禁流量：四分之一是实质类拦截（测试红），其余放行且真跑过测试。"""
    rows = []
    for i in range(count):
        if i % 4:
            rows.append(_ev("commit_passed", first_day - i % (first_day - 1), runner="jest"))
        else:
            rows.append(_ev("commit_blocked", first_day - i % (first_day - 1), reason="test_failed"))
    return rows


def _manifest(rdir, mid, files, repo="", age_days=0):
    body = ["---", f"id: {mid}", "status: done"]
    if repo:
        body.append(f"repo: {repo}")
    body.append("planned_changes:")
    for n, rel in enumerate(files, 1):
        body += [f"  - id: F{n}", f'    file: "{rel}"', "    type: behavior"]
    body += ["---", f"# {mid}", ""]
    path = Path(rdir) / "manifests" / f"{mid}.md"
    path.write_text("\n".join(body), encoding="utf-8")
    at = (NOW - timedelta(days=age_days)).timestamp()
    os.utime(path, (at, at))
    return path


def _window(wid, days_ago, reason=None):
    return _ev("bypass_opened", days_ago, window=wid, reason=reason or "",
               until=_ts(days_ago - 1), minutes=30)


def _text(root, rdir, days=30):
    return format_aifriendly(aifriendly(rdir, days=days, now=NOW))


# ── 阳性对照：传感器自己的 oracle ─────────────────────────────────────────

def test_control_detects_silenced_reason(project):
    """一种拦截原因曾经常开火、修掉之后再没开过——读数必须把它认成「已静默」，
    并给出末次开火之后门禁评估了多少次（这是敢说静默的样本量）。"""
    _, rdir = project
    archive = [_ev("commit_blocked", 40 + i, reason="no_test_runner") for i in range(30)]
    archive += [_ev("commit_passed", 40 + i, runner="none") for i in range(30)]
    _write_history(rdir, live=_gate_traffic(40), archive=archive)
    d = aifriendly(rdir, now=NOW)
    ntr = d["s1"]["no_test_runner"]
    assert ntr["fires"] == 30
    assert ntr["in_window"] == 0
    assert ntr["since"] == 40
    assert ntr["silent"] is True
    text = format_aifriendly(d)
    assert "✅ 已静默" in text and "no_test_runner" in text
    assert "已静默 1 种（no_test_runner）" in text
    # 仍在复发的逐个给末次时间与其后的评估数——那是要路由去物化的
    assert "仍复发 1 种" in text
    assert "test_failed 累计" in text and "次评估" in text


def test_control_not_fooled_when_reason_still_fires(project):
    """末次开火之后门禁只评估了十几次：不够说静默——两条线（评估数、天数）都是定的。"""
    _, rdir = project
    archive = [_ev("commit_blocked", 40 + i, reason="no_test_runner") for i in range(30)]
    live = _gate_traffic(40) + [_ev("commit_blocked", 5, reason="no_test_runner")]
    _write_history(rdir, live=live, archive=archive)
    d = aifriendly(rdir, now=NOW)
    assert d["s1"]["no_test_runner"]["in_window"] == 1
    assert d["s1"]["no_test_runner"]["since"] == 12
    assert d["s1"]["no_test_runner"]["silent"] is False
    assert "⚠️ 末次开火后只隔了 12 次评估（不足 20）" in format_aifriendly(d)


def test_control_sees_a_fix_that_happened_inside_the_window(project):
    """修复落在窗口内（真仓 T 标本：10-23 至 11-23 开火 156 次，其后 311 次评估
    零开火）——窗口口径会把它误报成仍在开火。静默只看末次开火之后。"""
    _, rdir = project
    archive = [_ev("commit_blocked", 40 + i, reason="no_test_runner") for i in range(30)]
    live = [_ev("commit_blocked", 20 - i // 2, reason="no_test_runner") for i in range(20)]
    live += _gate_traffic(60, first_day=10)
    _write_history(rdir, live=live, archive=archive)
    d = aifriendly(rdir, now=NOW)
    ntr = d["s1"]["no_test_runner"]
    assert ntr["in_window"] == 20
    assert ntr["since"] == 60
    assert ntr["silent"] is True
    assert "已静默" in format_aifriendly(d)


def test_control_waits_a_few_days_even_when_evaluations_accumulate(project):
    """高频项目半天就能攒满评估数：末次开火距今不足三天时只说观察中，不说静默。"""
    _, rdir = project
    live = [_ev("commit_blocked", 1, reason="no_test_runner", _hour=8)]
    live += [_ev("commit_passed", 1, runner="jest", _hour=16) for _ in range(25)]
    _write_history(rdir, live=live)
    ntr = aifriendly(rdir, now=NOW)["s1"]["no_test_runner"]
    assert ntr["since"] == 25 and ntr["silent"] is False


def test_control_needs_enough_evaluations_after_last_fire(project):
    """末次开火之后门禁只评估了两次——不够说静默：两条线都是定的，不测出来。"""
    _, rdir = project
    _write_history(rdir, live=[_ev("commit_blocked", 20, reason="no_test_runner"),
                               _ev("commit_passed", 10, runner="jest"),
                               _ev("commit_passed", 9, runner="jest")])
    d = aifriendly(rdir, now=NOW)
    assert d["s1"]["no_test_runner"]["since"] == 2
    assert d["s1"]["no_test_runner"]["silent"] is False


def test_thin_sample_does_not_conclude(project):
    """窗口内门禁评估不足：验证回路与阳性对照都只说「样本不足，不下结论」。"""
    _, rdir = project
    _write_history(rdir, live=_gate_traffic(3))
    text = _text(*project)
    assert "样本不足（3 次评估），不下结论" in text
    assert "✅ 已静默" not in text
    assert "回路闭合" not in text


# ── S3 去噪与分桶 ────────────────────────────────────────────────────────

def test_bypass_reasons_deduped_and_bucketed(project):
    """同文理由只算一条（重复文本多半是同一件事的例行开窗），按关键词分桶，
    对不上的记「其他」，没填原因的单列。"""
    _, rdir = project
    live = [_window("w1", 5, "迁移 118 让号到 119"),
            _window("w2", 5, "迁移 118 让号到 119"),
            _window("w3", 4, "迁移 118 让号到 119"),
            _window("w4", 4, "向共享注册表 migrate.test.mjs 加一行"),
            _window("w5", 3, "整理一下"),
            _window("w6", 3)]
    _write_history(rdir, live=live)
    d = aifriendly(rdir, now=NOW)
    assert d["s3"]["windows"] == 6
    assert d["s3"]["dup"] == 2
    assert d["s3"]["blank"] == 1
    assert d["s3"]["buckets"] == {"让号": 1, "共享冲突": 1, "其他": 1}
    assert d["s2"]["coord"] == 2


def test_bucket_keywords_cover_the_observed_families(project):
    """桶的关键词取自真实标本的理由，每类一条独立样本：让号、残留清单、done 后返修、
    共享注册表、收口后被拦、人类临时令、取证。批251 把两类生命周期摩擦从「共享冲突」
    和「收口后」里捞出来（真仓 T 逐条重分后生命周期类约 17/44，旧桶只报了 11）。"""
    _, rdir = project
    live = [_window("w1", 5, "迁移 118 让号到 121 并解与 dev 的冲突"),
            _window("w2", 5, "需在踩坑账本追加三条：残留清单的 PR#454 已并入 dev，属收口遗漏误报"),
            _window("w3", 5, "PR#483 清单已 done 后并入 origin/dev 解两处冲突"),
            _window("w4", 5, "向共享 append-only 账本 decisions.md 追加一条决策"),
            _window("w5", 5, "PR#308 已合并，自清作业树之前把走查取证挪到留档目录"),
            _window("w6", 5, "人类令开窗口验收：本分支隔离验收栈"),
            _window("w7", 5, "走查脚本两处 role 漂移，需要探针看真实 DOM"),
            _window("w8", 5, "登记行与在途单的插入位不同，并入取并集")]
    _write_history(rdir, live=live)
    buckets = aifriendly(rdir, now=NOW)["s3"]["buckets"]
    assert buckets == {"让号": 1, "残留清单": 1, "done 后返修": 1, "共享冲突": 1,
                       "收口后": 1, "人类临时令": 1, "取证": 1, "其他": 1}


# ── S2 协调热点 ─────────────────────────────────────────────────────────

def test_hot_files_from_window_manifests_only(project):
    """窗口内被多张清单声明的文件才算热点；窗口外的老清单不进来凑数。"""
    root, rdir = project
    _manifest(rdir, "R1", ["src/shared/registry.ts", "src/a.ts"])
    _manifest(rdir, "R2", ["src/shared/registry.ts", "src/b.ts"])
    _manifest(rdir, "R3", ["src/shared/registry.ts", "src/c.ts"])
    _manifest(rdir, "R4", ["src/other.ts"])
    _manifest(rdir, "R9", ["src/shared/registry.ts", "src/old.ts"], age_days=60)
    d = aifriendly(rdir, now=NOW)
    assert d["s2"]["hot"] == [("src/shared/registry.ts", 3)]
    assert "3 张清单 src/shared/registry.ts" in format_aifriendly(d)


def test_clash_count_comes_from_blocks(project):
    _, rdir = project
    live = _gate_traffic(20) + [_ev("commit_blocked", 3, reason="cross_session_clash"),
                                _ev("commit_blocked", 2, reason="cross_session_clash")]
    _write_history(rdir, live=live)
    assert aifriendly(rdir, now=NOW)["s2"]["clash"] == 2


def test_same_file_under_two_path_conventions_is_one_hot_entry(project):
    """同一个文件的两种写法（相对子仓 / 相对项目根 / 带前导点斜杠）只算一个热点。
    标本：自仓 plugin.json 两种写法各被 35 张清单声明，数成了两个文件。"""
    root, rdir = project
    src = Path(root) / "sub" / "src"
    src.mkdir(parents=True)
    (src / "a.ts").write_text("x\n", encoding="utf-8")
    _manifest(rdir, "R1", ["src/a.ts"], repo="sub")
    _manifest(rdir, "R2", ["sub/src/a.ts"])
    _manifest(rdir, "R3", ["./sub/src/a.ts"])
    assert aifriendly(rdir, now=NOW)["s2"]["hot"] == [("sub/src/a.ts", 3)]


def test_leading_dot_of_regress_dir_path_is_kept(project):
    """清单里写的 .regress/decisions.md 不能被削成 regress/decisions.md（真仓 T 标本）。"""
    root, rdir = project
    (Path(rdir) / "decisions.md").write_text("# 决策\n", encoding="utf-8")
    for mid in ("R1", "R2", "R3"):
        _manifest(rdir, mid, [".regress/decisions.md"])
    assert aifriendly(rdir, now=NOW)["s2"]["hot"] == [(".regress/decisions.md", 3)]


def test_repo_relative_path_merges_by_unique_suffix(project):
    """清单相对子仓写、又没有 repo 字段时，从项目根找不到——按路径后缀并到已解析的
    同名文件上（自仓标本：.zcode-plugin/plugin.json 与带前缀写法各 35 张清单）。"""
    root, rdir = project
    conf = Path(root) / "sub" / ".zcode-plugin"
    conf.mkdir(parents=True)
    (conf / "plugin.json").write_text("{}", encoding="utf-8")
    _manifest(rdir, "R1", ["sub/.zcode-plugin/plugin.json"])
    _manifest(rdir, "R2", ["sub/.zcode-plugin/plugin.json"])
    _manifest(rdir, "R3", [".zcode-plugin/plugin.json"])
    assert aifriendly(rdir, now=NOW)["s2"]["hot"] == [("sub/.zcode-plugin/plugin.json", 3)]


def test_ambiguous_suffix_is_not_merged(project):
    """两个包里的同名文件：后缀有两个候选就不替人猜，各数各的。"""
    root, rdir = project
    for pkg in ("a", "b"):
        d = Path(root) / pkg / "src"
        d.mkdir(parents=True)
        (d / "index.ts").write_text("x\n", encoding="utf-8")
    for n in (1, 2, 3):
        _manifest(rdir, f"Ra{n}", ["a/src/index.ts"])
        _manifest(rdir, f"Rb{n}", ["b/src/index.ts"])
        _manifest(rdir, f"Rx{n}", ["src/index.ts"])
    hot = aifriendly(rdir, now=NOW)["s2"]["hot"]
    assert sorted(hot) == [("a/src/index.ts", 3), ("b/src/index.ts", 3), ("src/index.ts", 3)]


# ── S4 知识层预算 / S5 可读预算 ─────────────────────────────────────────

def test_knowledge_layer_flags(project):
    """决策账本超体量标「读不完」；入口文件超体量标旗；.regress/README 用反引号
    点到的文件不存在时点名；模块卡与上下文卡如实报缺。"""
    root, rdir = project
    (Path(rdir) / "decisions.md").write_text(
        "## 一\n" + "x" * 70_000 + "\n## 二\n" + "y" * 70_000 + "\n## 三\n" + "z" * 70_000 + "\n",
        encoding="utf-8")
    (Path(root) / "AGENTS.md").write_text("a" * (31 * 1024), encoding="utf-8")
    (Path(root) / "sub").mkdir()
    (Path(root) / "sub" / "AGENTS.md").write_text("small", encoding="utf-8")
    (Path(rdir) / "README.md").write_text(
        "# .regress/\n先读 `product-context.md`（如果存在）\n另见 `decisions.md`、`product-arch.md`\n"
        "<!-- generated-by: regress-guard v1.26.1 · 机器生成 -->\n", encoding="utf-8")
    _manifest(rdir, "R1", ["src/a.ts"])
    s4 = aifriendly(rdir, now=NOW)["s4"]
    assert s4["decisions_entries"] == 3
    assert s4["readme"] == "v1.26.1" and s4["template"]
    assert s4["dangling"] == ["product-context.md", "product-arch.md"]
    assert s4["cards"] == (False, False)
    assert s4["agents"][0] == ("AGENTS.md", 31 * 1024)
    text = _text(root, rdir)
    assert "⚠️ 读不完" in text and "AGENTS.md 最大 31KB（AGENTS.md） ⚠️" in text
    assert "⚠️ 入口文档指向不存在的文件：product-context.md、product-arch.md" in text
    assert "模块卡缺·上下文卡缺" in text and "清单 1 张" in text
    assert "已定制" not in text


def test_readme_pointers_that_exist_are_not_dangling(project):
    """入口文档照模板原样、点到的文件都在：没有悬空指针，也不说它已定制。"""
    root, rdir = project
    here = os.path.join(LIB, "..", "..", "..", "templates", "regress-dir-readme.md")
    (Path(rdir) / "README.md").write_text(Path(here).read_text(encoding="utf-8"), encoding="utf-8")
    (Path(rdir) / "product-context.md").write_text("# 上下文\n", encoding="utf-8")
    (Path(rdir) / "decisions.md").write_text("# 决策\n", encoding="utf-8")
    s4 = aifriendly(rdir, now=NOW)["s4"]
    assert s4["dangling"] == []
    assert s4["readme"] == s4["template"]
    assert "入口文档指向不存在" not in _text(root, rdir)


def test_pointer_resolved_at_project_root_is_not_dangling(project):
    """入口文档点到的文件在项目根而不在 .regress/ 下（自仓标本：HANDOFF-current.md）：
    不算悬空。"""
    root, rdir = project
    (Path(root) / "HANDOFF-current.md").write_text("# 交接\n", encoding="utf-8")
    (Path(rdir) / "README.md").write_text("# .regress/\n交接见 `HANDOFF-current.md`\n", encoding="utf-8")
    assert aifriendly(rdir, now=NOW)["s4"]["dangling"] == []


def test_big_declared_files_listed_with_repo_relative_resolution(project):
    """只看窗口内清单声明的手写源码：二进制与生成物不算；清单路径相对
    frontmatter 的 repo 子仓时也解析得到。"""
    root, rdir = project
    src = Path(root) / "src"
    src.mkdir()
    (src / "big.ts").write_text("line\n" * 1200, encoding="utf-8")
    (src / "small.ts").write_text("line\n" * 50, encoding="utf-8")
    (src / "undeclared.ts").write_text("line\n" * 5000, encoding="utf-8")
    sub = Path(root) / "sub" / "lib"
    sub.mkdir(parents=True)
    (sub / "huge.py").write_text("line\n" * 1500, encoding="utf-8")
    vendor = Path(root) / "public" / "vendor" / "player"
    vendor.mkdir(parents=True)
    (vendor / "player.wasm").write_text("line\n" * 85_799, encoding="utf-8")
    (vendor / "player_wasm.js").write_text("line\n" * 9_068, encoding="utf-8")
    (vendor / "lock.yaml").write_text("line\n" * 9000, encoding="utf-8")
    gen = Path(root) / "src" / "gen"
    gen.mkdir(parents=True)
    (gen / "api.d.ts").write_text("line\n" * 8000, encoding="utf-8")
    (gen / "bundle.min.js").write_text("line\n" * 8000, encoding="utf-8")
    _manifest(rdir, "R1", ["src/big.ts", "src/small.ts"])
    _manifest(rdir, "R2", ["lib/huge.py"], repo="sub")
    _manifest(rdir, "R3", ["public/vendor/player/player.wasm", "public/vendor/player/player_wasm.js",
                           "public/vendor/player/lock.yaml", "src/gen/api.d.ts",
                           "src/gen/bundle.min.js"])
    d = aifriendly(rdir, now=NOW)
    assert d["s5"] == [("sub/lib/huge.py", 1500), ("src/big.ts", 1200)]
    assert "最大 1500 行 sub/lib/huge.py" in format_aifriendly(d)


# ── 盲区行、空样本、只读性、命令行 ────────────────────────────────────────

def test_unmeasured_line_and_sections_always_present(project):
    """空的治理层：五类标题与未测项都在，样本不足如实说，不崩。"""
    root, rdir = project
    d = aifriendly(rdir, now=NOW)
    assert d["evaluations"] == 0
    assert d["s1"]["bypass"] is None
    text = format_aifriendly(d)
    for needle in ("S1 验证回路", "S2 协调热点", "S3 治理错配", "S4 知识层预算", "S5 可读预算",
                   "未测量 ≠ 良好", "阳性对照：无拦截记录", "没有 ≥1000 行的"):
        assert needle in text


def test_no_composite_score_in_output(project):
    """不出总分、不出徽章：读数里只有分项。"""
    _, rdir = project
    _write_history(rdir, live=_gate_traffic(30))
    text = _text(*project)
    for banned in ("总分", "评分", "得分", "友好度：", "/100"):
        assert banned not in text


def test_report_is_read_only(project, tmp_path):
    """只读：跑前后项目里每个文件的大小与修改时间都不变。"""
    root, rdir = project
    src = Path(root) / "src"
    src.mkdir()
    (src / "big.ts").write_text("line\n" * 1500, encoding="utf-8")
    (Path(rdir) / "decisions.md").write_text("## 一\n内容\n", encoding="utf-8")
    _manifest(rdir, "R1", ["src/big.ts"])
    _write_history(rdir, live=_gate_traffic(30) + [_window("w1", 5, "迁移 118 让号到 119")])

    def snapshot():
        out = {}
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                full = os.path.join(dirpath, name)
                st = os.stat(full)
                out[os.path.relpath(full, root)] = (st.st_size, st.st_mtime_ns)
        return out

    before = snapshot()
    _text(root, rdir)
    assert snapshot() == before


def test_cli_entry(project):
    """命令行入口：项目根与 .regress 目录都接受，天数可选。"""
    root, rdir = project
    _write_history(rdir, live=_gate_traffic(12))
    for target in (root, rdir):
        r = subprocess.run(
            [sys.executable, os.path.join(LIB, "history.py"), target, "aifriendly", "30"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        assert r.returncode == 0, r.stderr
        assert "AI 续作友好度·实测（近 30 天）：门禁评估 12 次" in r.stdout


# ─── 批250：升格候选（物化阶梯）与设计时前馈 ─────────────────────────────

def _fossil(mid, was, reality, vid="", topic="", evidence="", ts="2026-11-20T10:00:00"):
    return {"ts": ts, "kind": "assumption_broken", "manifest_id": mid, "vid": vid,
            "topic": topic, "was": was, "reality": reality, "evidence": evidence}


def _journal(rdir, rows):
    (Path(rdir) / "journal").mkdir(exist_ok=True)
    (Path(rdir) / "journal" / "events.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def _rows(data):
    return [(r["kind"], r["key"], r["n"], r["route"]) for r in data["rows"]]


def test_escalations_route_each_candidate(project):
    """三源候选各带一句建议路由：够多的仍复发拦截原因、够多次的 bypass 理由桶、够热的
    协调热点；查不到路由的写「人看」；已静默的不算候选。"""
    _, rdir = project
    live = [_ev("commit_blocked", 2, reason="compound_stage_commit") for _ in range(6)]
    live += [_ev("commit_blocked", 2, reason="cross_session_clash") for _ in range(3)]
    live += [_ev("commit_blocked", 2, reason="some_unknown_reason") for _ in range(5)]
    live += [_window("w1", 3, "迁移 118 让号到 119"),
             _window("w2", 3, "迁移 119 让号到 121"),
             _window("w3", 3, "回调 112 被 110 占用")]
    archive = [_ev("commit_blocked", 40 + i, reason="no_test_runner") for i in range(30)]
    archive += [_ev("commit_passed", 10 - i % 9, runner="jest") for i in range(30)]
    _write_history(rdir, live=live, archive=archive)
    for n in range(10):
        _manifest(rdir, f"R{n}", ["src/shared/registry.ts"])
    data = escalations(rdir, now=NOW)
    assert _rows(data) == [
        ("拦截原因", "compound_stage_commit", 6, "前馈：提交三步由机器拼现成命令，信息单段多行"),
        ("拦截原因", "some_unknown_reason", 5, "人看"),
        ("拦截原因", "cross_session_clash", 3, "改形：中央注册表改分区式登记（每特性一文件，glob 发现）"),
        ("bypass 理由", "让号", 3, "改形：序号类产物用时间戳加随机命名，不用递增整数"),
        ("协调热点", "src/shared/registry.ts", 10, "设计取舍：加行式还是分区式"),
    ]
    text = format_escalations(data)
    assert "升格须人批，本读数不写项目代码" in text
    assert "· 拦截原因 compound_stage_commit ×6，末次 2026-11-28T12:00 → 前馈" in text
    assert "· bypass 理由 让号 ×3 → 改形" in text


def test_escalations_respect_thresholds_and_say_so_when_empty(project):
    """累计不够多的不列：compound_stage_commit 四次（门槛五）、同文理由去重后一个桶
    （门槛三）、被九张清单声明的文件（门槛十）；什么都没有就说无。"""
    _, rdir = project
    live = [_ev("commit_blocked", 2, reason="compound_stage_commit") for _ in range(4)]
    live += [_window("w1", 3, "迁移 118 让号到 119"), _window("w2", 3, "迁移 118 让号到 119")]
    _write_history(rdir, live=live)
    for n in range(9):
        _manifest(rdir, f"R{n}", ["src/shared/registry.ts"])
    assert escalations(rdir, now=NOW)["rows"] == []
    assert format_escalations(escalations(rdir, now=NOW)) == "升格候选（近 30 天）：无"


def test_escalations_low_threshold_is_only_for_concurrency(project):
    """并发类开火三次就值得改形；别的形式类要到五次。"""
    _, rdir = project
    live = ([_ev("commit_blocked", 2, reason="finish_missing") for _ in range(3)]
            + [_ev("commit_blocked", 2, reason="cross_session_clash") for _ in range(3)])
    _write_history(rdir, live=live)
    assert [r["key"] for r in escalations(rdir, now=NOW)["rows"]] == ["cross_session_clash"]


def test_route_table_keys_all_exist():
    """路由表的键不许写错：拦截原因必须在门禁登记表里，理由桶必须在分桶表里，
    边界拦截类别必须在守卫的类别表里；对不上的键归「人看」。"""
    from gate_registry import GATES
    from history import BLOCK_CLASSES, route_for
    bucket_names = {name for name, _keys in BYPASS_BUCKETS} | {"其他"}
    for keys, _route in ROUTES:
        for key in keys:
            assert key in GATES or key in bucket_names or key in BLOCK_CLASSES, key
    assert route_for("不存在的键") == "人看"


# ─── 批251：边界守卫的拦截与豁免入地层 ───────────────────────────────────

def _block(cls, target, tkind="已跟踪", days_ago=2):
    return {"ts": _ts(days_ago), "kind": "boundary_blocked", "cls": cls,
            "target": target, "tkind": tkind, "tool": "Edit", "active": 2}


def test_boundary_trace_counts_blocks_and_exempts_in_window(project):
    """S3 多一段：窗口内的边界拦截按类别计数、列被拦最多的目标，豁免放行按规则计数；
    窗口外的不算；别的种类不混进来。"""
    _, rdir = project
    _journal(rdir, [_block("out_of_boundary", "src/a.ts"), _block("out_of_boundary", "src/a.ts"),
                    _block("no_manifest", "src/b.ts", "新文件"),
                    _block("forbidden", "legacy/x.ts", days_ago=40),
                    {"ts": _ts(1), "kind": "boundary_exempt", "rule": "ignored",
                     "target": ".local/ui-evidence/a.png", "tool": "Bash", "active": 2},
                    {"ts": _ts(3), "kind": "note", "note": "无关"}])
    d = aifriendly(rdir, now=NOW)
    assert d["s3"]["trace"] == {
        "n": 3, "n_exempt": 1,
        "by_cls": {"out_of_boundary": 2, "no_manifest": 1},
        "by_kind": {"已跟踪": 2, "新文件": 1},
        "exempts": {"ignored": 1},
        "top": [("src/a.ts", 2), ("src/b.ts", 1)],
    }
    text = format_aifriendly(d)
    assert "边界拦截 3 次（越界 2／无单 1）｜豁免放行 1 次（被忽略 1）" in text
    assert "· 被拦 2 次 src/a.ts" in text


def test_boundary_trace_says_so_when_history_predates_it(project):
    """本批之前守卫只打印不入地层——没有记录时照实说，不印一个像结论的 0。"""
    _, rdir = project
    _journal(rdir, [{"ts": _ts(2), "kind": "note", "note": "x"}])
    text = format_aifriendly(aifriendly(rdir, now=NOW))
    assert "边界拦截：窗口内无记录（v2.8.48 起拦截才入地层，此前只打印）" in text


def test_escalations_list_recurring_block_classes(project):
    """同一类边界拦截够三次就进升格候选并带路由；不够的不列。"""
    _, rdir = project
    _journal(rdir, [_block("no_manifest", f"src/{i}.ts") for i in range(3)]
             + [_block("forbidden", "legacy/x.ts")])
    assert _rows(escalations(rdir, now=NOW)) == [
        ("边界拦截", "no_manifest", 3, "立单：/regress-plan；上一单的返修用 --reopen")]


def test_block_classes_match_guard_source():
    """传感器认的拦截类别必须等于守卫源码里实际写下的 cls 值——两边漂了当场红。"""
    import re
    src = (Path(LIB).parent / "boundary_guard.py").read_text(encoding="utf-8")
    assert set(re.findall(r'cls="([a-z_]+)"', src)) == set(BLOCK_CLASSES)


def test_design_feed_lists_hot_and_big_files_of_this_manifest(project):
    """前馈只看本单改动面：命中的协调热点与大文件列出来，没命中的不列。"""
    root, rdir = project
    src = Path(root) / "src"
    (src / "shared").mkdir(parents=True)
    (src / "shared" / "registry.ts").write_text("line\n" * 1200, encoding="utf-8")
    (src / "small.ts").write_text("x\n", encoding="utf-8")
    for n in range(3):
        _manifest(rdir, f"R{n}", ["src/shared/registry.ts"])
    target = _manifest(rdir, "RT", ["src/shared/registry.ts", "src/small.ts"])
    d = design_feed(rdir, str(target), now=NOW)
    assert d["files"] == 2
    assert d["hot"] == [("src/shared/registry.ts", 4)]
    assert d["big"] == [("src/shared/registry.ts", 1200)]
    text = format_design_feed(d)
    assert "协调热点：命中 1 个——src/shared/registry.ts ×4" in text
    assert "协调取舍必答：加行式还是分区式" in text
    assert "大文件：src/shared/registry.ts 1200 行" in text
    assert text.rstrip().endswith("候选不是判决——采纳前对照本次现场")


def test_design_feed_resolves_paths_the_same_way_the_sensor_does(project):
    """清单相对子仓写路径时，按唯一后缀命中热点与大文件。"""
    root, rdir = project
    sub = Path(root) / "sub" / "lib"
    sub.mkdir(parents=True)
    (sub / "huge.py").write_text("line\n" * 1500, encoding="utf-8")
    for n in range(3):
        _manifest(rdir, f"R{n}", ["lib/huge.py"], repo="sub")
    target = _manifest(rdir, "RT", ["lib/huge.py"], repo="sub")
    d = design_feed(rdir, str(target), now=NOW)
    assert d["hot"] == [("sub/lib/huge.py", 4)]
    assert d["big"] == [("sub/lib/huge.py", 1500)]


def test_design_feed_filters_recurring_and_buckets(project):
    """仍复发的摩擦满三次才列；理由桶满三次才列。"""
    _, rdir = project
    live = ([_ev("commit_blocked", 2, reason="compound_stage_commit") for _ in range(3)]
            + [_ev("commit_blocked", 2, reason="finish_missing") for _ in range(2)]
            + [_window("w1", 3, "迁移 118 让号到 119"), _window("w2", 3, "迁移 119 让号到 121"),
               _window("w3", 3, "迁移 121 让号到 126"), _window("w4", 3, "整理一下"),
               _window("w5", 3, "再整理一下")])
    _write_history(rdir, live=live)
    target = _manifest(rdir, "RT", ["src/a.ts"])
    d = design_feed(rdir, str(target), now=NOW)
    assert [(r["reason"], r["fires"]) for r in d["recurring"]] == [("compound_stage_commit", 3)]
    assert d["buckets"] == {"让号": 3}


def test_design_feed_assumptions_ranked_and_hot_files_do_not_count(project):
    """"相关"三档：出自本单清单 > 文本点到本单的文件 > 出自声明过同一文件的清单。
    热点文件人人都碰，不拿来判相关；was 与 reality 都空的化石跳过。"""
    root, rdir = project
    _manifest(rdir, "RT", ["src/history.py", "src/plugin.json"])
    _manifest(rdir, "R9", ["src/history.py"])
    for n in range(3):
        _manifest(rdir, f"Rh{n}", ["src/plugin.json"])
    _journal(rdir, [
        _fossil("RT", "先 initialize 后 migrate", "空库上必须先 migrate", ts="2026-11-29T10:00:00"),
        _fossil("RX", "旧想法", "新事实：history.py 的读法变了"),
        _fossil("R9", "实验档只在仓内", "档自批108 起在工作区"),
        _fossil("Rh1", "提到 plugin.json 的旧想法", "关于 plugin.json 的新事实"),
        _fossil("RT", "", ""),
    ])
    d = design_feed(rdir, str(Path(rdir) / "manifests" / "RT.md"), now=NOW)
    assert [(a["rank"], a["basis"], a["manifest_id"]) for a in d["assumptions"]] == [
        (0, "本单清单", "RT"), (1, "文本点名 history.py", "RX"), (2, "同文件 history.py", "R9")]
    assert "RT（2026-11-29，本单清单）" in format_design_feed(d)


def test_design_feed_materialized_searches_entry_docs_and_hot_ledgers(project):
    """原文进了入口文档或热点账本算已见于；按原文搜，改写过的不算；凑不出可搜的原文
    不下结论。"""
    root, rdir = project
    (Path(root) / "AGENTS.md").write_text(
        "# 约定\n空库上 initialize 依赖迁移建表，无法先于 migrate\n", encoding="utf-8")
    (Path(root) / "docs").mkdir()
    (Path(root) / "docs" / "ledger.md").write_text(
        "# 账本\n取证走合成 DOM 与真实浏览器两种\n", encoding="utf-8")
    for n in range(3):
        _manifest(rdir, f"Rl{n}", ["docs/ledger.md"])
    _manifest(rdir, "RT", ["src/a.ts"])
    _journal(rdir, [
        _fossil("RT", "先 initialize 后 migrate", "空库上 initialize 依赖迁移建表，无法先于 migrate"),
        _fossil("RT", "合成 DOM 即可", "取证走合成 DOM 与真实浏览器两种"),
        _fossil("RT", "旧", "这句话在任何知识文件里都没有出现过"),
        _fossil("RT", "旧", "短"),
    ])
    d = design_feed(rdir, str(Path(rdir) / "manifests" / "RT.md"), now=NOW)
    assert [a["materialized"] for a in d["assumptions"]] == [True, True, False, None]
    text = format_design_feed(d)
    assert "原文已见于知识文件" in text
    assert "原文未见于知识文件（按原文搜，改写过的不算）" in text
    assert "无法判定（没有可搜的原文）" in text


def test_design_feed_missing_manifest_and_read_only(project):
    """清单找不到返回 None；跑前馈不改项目里任何文件。"""
    root, rdir = project
    (Path(root) / "src").mkdir()
    (Path(root) / "src" / "a.ts").write_text("x\n" * 1500, encoding="utf-8")
    _manifest(rdir, "RT", ["src/a.ts"])
    _journal(rdir, [_fossil("RT", "旧", "新事实关于 src/a.ts 的读法")])
    _write_history(rdir, live=[_ev("commit_blocked", 2, reason="compound_stage_commit"),
                               _window("w1", 3, "迁移 118 让号到 119")])
    assert design_feed(rdir, str(Path(rdir) / "manifests" / "nope.md"), now=NOW) is None

    def snapshot():
        out = {}
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                full = os.path.join(dirpath, name)
                st = os.stat(full)
                out[os.path.relpath(full, root)] = (st.st_size, st.st_mtime_ns)
        return out

    before = snapshot()
    d = design_feed(rdir, str(Path(rdir) / "manifests" / "RT.md"), now=NOW)
    assert d["big"] == [("src/a.ts", 1500)] and len(d["assumptions"]) == 1
    format_design_feed(d)
    escalations(rdir, now=NOW)
    assert snapshot() == before


def test_hot_all_is_not_truncated_while_the_board_is(project):
    """榜单为了可读只留前八个；完整的热点集合不截断——判「相关」要看全集。"""
    _, rdir = project
    for n in range(12):
        for prefix in ("Ra", "Rb", "Rc"):
            _manifest(rdir, f"{prefix}{n}", [f"src/f{n}.ts"])
    d = aifriendly(rdir, now=NOW)
    assert len(d["s2"]["hot"]) == 8
    assert len(d["s2"]["hot_all"]) == 12


def test_cli_escalate_and_design_feed(project):
    """两个命令行入口：escalate 出升格候选；aifriendly --from-manifest 出设计前馈，
    清单找不到如实说。"""
    root, rdir = project
    _write_history(rdir, live=[_ev("commit_blocked", 2, reason="compound_stage_commit")
                               for _ in range(6)])
    target = _manifest(rdir, "RT", ["src/a.ts"])

    def run(*args):
        return subprocess.run([sys.executable, os.path.join(LIB, "history.py"), *args],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60)

    r = run(root, "escalate", "30")
    assert r.returncode == 0, r.stderr
    assert "升格候选（近 30 天）：1 条" in r.stdout
    r = run(root, "aifriendly", "--from-manifest", str(target))
    assert r.returncode == 0, r.stderr
    assert "设计前馈（RT.md，近 30 天）：改动面 1 个文件" in r.stdout
    r = run(root, "aifriendly", "--from-manifest", str(Path(rdir) / "manifests" / "nope.md"))
    assert r.returncode == 0, r.stderr
    assert "找不到清单" in r.stdout
