"""prompt_intercept / reflection_check 行为测试。

覆盖三件事：
  1. 纠错检测——"自信地错"没有失败信号，用户纠正词是唯一探测器
  2. 摆渡包自组装——轮内失败 ≥3 时注入失败清单原文 + git diff --stat
  3. 卡死计数与纠错的互不干扰——纠正是实质输入，会重置催促计数
"""
import json
import os
import sys
import tempfile
from datetime import datetime

import pytest

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import prompt_intercept  # noqa: E402
import reflection_check  # noqa: E402
import fail_watch  # noqa: E402


@pytest.fixture
def isolated_tmp(monkeypatch, tmp_path):
    """把所有 /tmp 状态文件重定向到测试沙箱（hook 路径函数每次动态取 gettempdir）。"""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    return tmp_path


# ── 1. 纠错检测 ──

def _correction_reminders(text):
    return [r for r in prompt_intercept.analyze_prompt(text) if "纠正" in r]


def test_correction_direction_wrong(isolated_tmp):
    rs = _correction_reminders("不对，你这个方案方向错了，重新想")
    assert len(rs) == 1
    assert "自信地错" in rs[0]
    assert "consult" in rs[0]


def test_correction_understanding_wrong(isolated_tmp):
    assert _correction_reminders("你理解错了，我说的是另一个文件") != []


def test_correction_english(isolated_tmp):
    assert _correction_reminders("wrong direction, try again") != []


def test_error_report_is_not_correction(isolated_tmp):
    """“报错了/出错了”是描述工具报错，不是纠正 AI 方向。"""
    assert _correction_reminders("程序运行报错了，看一下日志排查") == []
    assert _correction_reminders("刚才那条命令出错了") == []


def test_normal_request_no_correction(isolated_tmp):
    assert _correction_reminders("帮我把登录页的按钮改成蓝色，加个圆角") == []


# ── 2. 摆渡包自组装 ──

def _write_fails(n, sig="pnpm test"):
    path = fail_watch.state_path()
    with open(path, "w", encoding="utf-8") as f:
        for _ in range(n):
            f.write(json.dumps({
                "ts": datetime.now().isoformat(),
                "tool": "Bash",
                "sig": sig,
            }, ensure_ascii=False) + "\n")


def test_ferry_package_assembled(isolated_tmp, tmp_path):
    """>=3 次失败 → 注入含失败清单原文 + 摆渡指令，而非口头嘱咐。"""
    project = tmp_path / "proj"
    (project / ".regress").mkdir(parents=True)
    _write_fails(4, "pnpm install")
    reminders = reflection_check.check_context(str(project))
    assert reminders, "应产生摆渡注入"
    ferry = "\n".join(reminders)
    assert "失败清单" in ferry
    assert "pnpm install ×4" in ferry, "失败签名原文必须在场（禁止 AI 二次过滤）"
    assert "禁止原样重试" in ferry
    assert "摆渡" in ferry


def test_ferry_below_threshold_no_trigger(isolated_tmp, tmp_path):
    """2 次失败不触发（容忍偶发失败）。"""
    project = tmp_path / "proj"
    (project / ".regress").mkdir(parents=True)
    _write_fails(2)
    reminders = reflection_check.check_context(str(project))
    assert not reminders, "低于阈值不应有失败注入"


def test_ferry_no_regress_not_connected(isolated_tmp, tmp_path):
    """未接入 .regress 的项目：即使失败也不注入。"""
    _write_fails(5)
    assert reflection_check.check_context(str(tmp_path / "bare")) is None


def test_ferry_in_non_git_dir(isolated_tmp, tmp_path):
    """非 git 目录：diff 为空但不崩，失败清单仍摆渡。"""
    project = tmp_path / "proj"
    (project / ".regress").mkdir(parents=True)
    _write_fails(3)
    reminders = reflection_check.check_context(str(project))
    ferry = "\n".join(reminders)
    assert "失败清单" in ferry
    assert "git diff" not in ferry, "无 diff 时不应输出空的 diff 段"


# ── 3. 卡死计数 × 纠错互不干扰 ──

def test_correction_resets_prod_counter(isolated_tmp):
    """纠正是实质输入：重置催促计数，不会把纠正误判成卡死信号。"""
    assert prompt_intercept.analyze_prompt("继续") == []  # 第 1 次催促：n=1 不触发
    assert prompt_intercept.analyze_prompt("不对，方向错了") != []  # 纠正（含纠错注入）
    assert prompt_intercept.analyze_prompt("继续") == [], "计数被纠正重置，重新累计"


def test_prod_second_time_triggers_scout(isolated_tmp):
    """连续第 2 次无信息催促 → scout 注入（回归保护：本次改动不破坏旧逻辑）。"""
    assert prompt_intercept.analyze_prompt("继续") == []
    rs = prompt_intercept.analyze_prompt("继续")
    assert any("卡死检测" in r for r in rs)


def test_approval_delegation_not_counted_as_prod(isolated_tmp, monkeypatch):
    """v1.29：授权语不算无信息催促（病例：连续"继续，自决策"误报卡死检测）。
    批234：豁免从短语清单改为覆盖面更广的一条正则——同型误报 2026-11-24 再发
    （「继续，你有自主性」）。函数现在读间隔状态，夹具须隔离 /tmp。"""
    for key in ("CLAUDE_SESSION_ID", "ZCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    pi = prompt_intercept
    for text in ("继续，自决策", "继续，直接做", "继续，你有自主性", "继续，你定",
                 "接着搞，看着办", "继续，不用问了", "ok，放手做"):
        assert pi.is_content_free_prod(text) is False, text
    assert pi.is_content_free_prod("继续") is True            # 真空催促仍计
    assert pi.is_content_free_prod("go") is True
    assert pi.is_content_free_prod("继续修复登录页的空指针崩溃") is False  # 有信息


# ── 3b. 批234：催促是相对进展而言的——间隔与会话 ──

def _backdate_last_prompt(minutes):
    """把「上一条输入的时间戳」回拨——真实运行里它由每一条输入写入。"""
    import time
    n, _ts = prompt_intercept._prod_state()
    with open(prompt_intercept._prod_count_path(), "w", encoding="utf-8") as f:
        f.write(f"{n}|{time.time() - minutes * 60:.3f}")


def test_release_after_long_turn_not_counted(isolated_tmp):
    """批234：「继续」也是用户对已完成一轮的放行语（2026-11-23 / 11-24 两次误报）。
    上一条输入距今已久——上一轮跑了很久，或用户离开了很久——不计为催促。"""
    prompt_intercept.analyze_prompt("帮我把登录页的按钮改成蓝色，加个圆角")  # 实质输入
    _backdate_last_prompt(minutes=40)
    assert prompt_intercept.analyze_prompt("继续") == []
    _backdate_last_prompt(minutes=40)
    assert prompt_intercept.analyze_prompt("继续") == [], "长间隔的连续放行不累计"
    # 紧接着的两次仍触发——真卡死的保护不丢
    assert prompt_intercept.analyze_prompt("继续") == []
    assert any("卡死检测" in r for r in prompt_intercept.analyze_prompt("继续"))


def test_state_isolated_per_session(isolated_tmp, monkeypatch):
    """批234：状态文件有会话号时按会话隔离。同项目共用时，A 会话说过的「继续」
    会被当成 B 会话的「上一条」——重复提交提醒串台、卡死计数把 B 会话的第一次
    「继续」算成第二次。"""
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-a")
    assert prompt_intercept.analyze_prompt("继续") == []           # A 会话 n=1
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-b")
    assert prompt_intercept.analyze_prompt("继续") == [], "B 会话的第一次：不接续计数、不算重复提交"
    assert any("卡死检测" in r for r in prompt_intercept.analyze_prompt("继续"))  # B 自己的第二次
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-a")
    assert any("卡死检测" in r for r in prompt_intercept.analyze_prompt("继续")), "A 的计数未被 B 清掉"


def test_no_session_env_falls_back_to_project_state(isolated_tmp, monkeypatch):
    """钩子进程没带会话号的环境：退回按项目共用状态（与改动前一致）。"""
    for key in ("CLAUDE_SESSION_ID", "ZCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    a = prompt_intercept._state_path()
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-x")
    b = prompt_intercept._state_path()
    assert a != b and "sess-x" not in b, "文件名只放会话号哈希，不放原值"


def test_duplicate_submit_reminder_only_when_rapid(isolated_tmp):
    """批234：「这条需求和上一条完全相同，AI 已经在处理了」只在紧接着上一条时提醒
    ——长轮次之后再说同一句放行语时，这句话会让模型真的不动。"""
    ask = "帮我把登录页的按钮改成蓝色"
    assert not any("完全相同" in r for r in prompt_intercept.analyze_prompt(ask))
    assert any("完全相同" in r for r in prompt_intercept.analyze_prompt(ask)), "紧接着的重复要提醒"
    _backdate_last_prompt(minutes=30)
    assert not any("完全相同" in r for r in prompt_intercept.analyze_prompt(ask)), "隔了很久的同一句是有意的"


def test_legacy_counter_file_readable(isolated_tmp, monkeypatch):
    """旧格式（裸整数）的计数文件读得懂，按旧语义继续累计；回退版本时计数不丢。"""
    for key in ("CLAUDE_SESSION_ID", "ZCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    with open(prompt_intercept._prod_count_path(), "w", encoding="utf-8") as f:
        f.write("1")
    assert prompt_intercept.is_content_free_prod("继续") is True
    assert prompt_intercept.bump_prod_count(True) == 2


# ─── v1.80（069）：UserPromptSubmit 治理上下文前置注入 ────────────────

import importlib.util as _ilu


def _pi():
    spec = _ilu.spec_from_file_location(
        "pi-gov", os.path.join(os.path.dirname(__file__), "..",
                               "hooks", "scripts", "prompt_intercept.py"))
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _run_prompt(pi, monkeypatch, proj, text):
    import io
    import json as _json
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    import pytest as _pytest
    with _pytest.raises(SystemExit) as e:
        pi.main.__globals__["sys"].stdin = io.StringIO(_json.dumps({"prompt": text}))
        pi.main()
    return e.value.code


def test_governance_active_manifest_line(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    (proj / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: REGRESS-9\nstatus: in-progress\ntier: M\n---\n"
        "planned_changes:\n- id: F1\n- id: F2\n", encoding="utf-8")
    pi = _pi()
    import io
    import json as _json
    import pytest
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setattr("sys.stdin", io.StringIO(_json.dumps({"prompt": "改一下登录逻辑"})))
    with pytest.raises(SystemExit):
        pi.main()
    out = capsys.readouterr().out
    assert "REGRESS-9" in out and "边界 2 文件" in out and "治理上下文" in out


def test_governance_no_manifest_silent(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    pi = _pi()
    import io
    import json as _json
    import pytest
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setattr("sys.stdin", io.StringIO(_json.dumps({"prompt": "你好"})))
    with pytest.raises(SystemExit):
        pi.main()
    assert capsys.readouterr().out == ""


def test_governance_rule_recall_line(tmp_path):
    pi = _pi()
    (tmp_path / ".regress").mkdir(parents=True)
    (tmp_path / ".regress" / "rules-ledger.json").write_text(json.dumps(
        {"r1": {"id": "R1", "sig": "zsh pipefail 假绿 pytest 管道",
                "hits": 4, "last_hit": "2099-01-01"}}, ensure_ascii=False),
        encoding="utf-8")
    lines = pi._rule_recall_line(str(tmp_path), "zsh 下 pytest 管道假绿 pipefail 教训")
    assert lines and "相似规律" in lines[0]
    assert pi._rule_recall_line(str(tmp_path), "完全无关的天气话题") == []


def test_governance_recall_fires_measurement(tmp_path):
    """v1.88.2（101）量测位：召回命中（hits≥3）落 note rule_recall_fired——
    哨兵巡检二 watch 的首次开火从此有通道（此前 v1.80 结构性盲）。"""
    pi = _pi()
    (tmp_path / ".regress").mkdir(parents=True)
    (tmp_path / ".regress" / "rules-ledger.json").write_text(json.dumps(
        {"r1": {"id": "R1", "sig": "zsh pipefail 假绿 pytest 管道",
                "hits": 4, "last_hit": "2099-01-01"}}, ensure_ascii=False),
        encoding="utf-8")
    lines = pi._rule_recall_line(str(tmp_path), "zsh 下 pytest 管道假绿 pipefail 教训")
    assert lines
    hist = (tmp_path / ".regress" / "history.jsonl").read_text(encoding="utf-8")
    assert "rule_recall_fired" in hist and "zsh pipefail" in hist


def test_governance_recall_measurement_never_breaks(tmp_path, monkeypatch):
    """101 FP2：量测位在每轮热钩子内——record 炸了召回行必须照常返回。"""
    pi = _pi()
    (tmp_path / ".regress").mkdir(parents=True)
    (tmp_path / ".regress" / "rules-ledger.json").write_text(json.dumps(
        {"r1": {"id": "R1", "sig": "zsh pipefail 假绿 pytest 管道",
                "hits": 4, "last_hit": "2099-01-01"}}, ensure_ascii=False),
        encoding="utf-8")
    import history as _h

    def _boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(_h, "record", _boom)
    lines = pi._rule_recall_line(str(tmp_path), "zsh 下 pytest 管道假绿 pipefail 教训")
    assert lines and "相似规律" in lines[0]


def test_governance_off_escape(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    (proj / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: REGRESS-9\nstatus: in-progress\n---\n", encoding="utf-8")
    pi = _pi()
    import io
    import json as _json
    import pytest
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setenv("RG_PROMPT_CONTEXT", "off")
    monkeypatch.setattr("sys.stdin", io.StringIO(_json.dumps({"prompt": "改进一下性能"})))
    with pytest.raises(SystemExit):
        pi.main()
    out = capsys.readouterr().out
    assert "治理上下文" not in out  # off 逃生：治理段不出（需求入口检查仍可出）


# ─── v1.94.0（122）：重任务无清单提醒 + 约束检测泛化防线 ───

def _heavy_reminders(rs):
    return [r for r in rs if "重任务" in r]


def _quiet_project(tmp_path):
    """有 .regress 但无活跃清单的项目。"""
    proj = tmp_path / "quiet"
    (proj / ".regress" / "manifests").mkdir(parents=True)
    return proj


def test_heavy_task_no_manifest_reminds_once(isolated_tmp, tmp_path, monkeypatch):
    """开源类重任务（无变更动词！）+无活跃清单 → 一行 M 档建议，同会话只提一次。

    0158a98b 标本原文即此形态——CHANGE_VERBS 门若不并联 HEAVY_TASK_RE，
    "我想把这个项目开源"会整个漏掉（批内修复的对应用例）。"""
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(_quiet_project(tmp_path)))
    rs = _heavy_reminders(prompt_intercept.analyze_prompt(
        "我想把这个项目开源到github上面，注意数据安全"))
    assert len(rs) == 1 and "M 档" in rs[0]
    rs2 = _heavy_reminders(prompt_intercept.analyze_prompt("好，准备推送到公网"))
    assert rs2 == []  # 同会话冷却，不刷屏


def test_heavy_task_with_active_manifest_quiet(isolated_tmp, tmp_path, monkeypatch):
    proj = _quiet_project(tmp_path)
    (proj / ".regress" / "manifests" / "R1.md").write_text(
        "---\nid: R1\nstatus: in-progress\n---\n", encoding="utf-8")
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(proj))
    assert _heavy_reminders(prompt_intercept.analyze_prompt(
        "我想把这个项目开源到github上面")) == []


def test_normal_change_request_not_heavy(isolated_tmp, tmp_path, monkeypatch):
    monkeypatch.setenv("ZCODE_PROJECT_DIR", str(_quiet_project(tmp_path)))
    assert _heavy_reminders(prompt_intercept.analyze_prompt(
        "帮我把登录页的按钮改成蓝色，加个圆角")) == []


def test_constraint_re_patterns():
    assert prompt_intercept.CONSTRAINT_RE.search("发布之前一定要人类审查")
    assert prompt_intercept.CONSTRAINT_RE.search("不许跳过测试")
    assert not prompt_intercept.CONSTRAINT_RE.search("这个功能很好用")


def test_constraint_requires_direction_word():
    """约束语式 + 方向词共现才埋——"必须努力"式自述不埋。"""
    t = "必须努力工作才能成功"
    assert not (prompt_intercept.CONSTRAINT_RE.search(t)
                and prompt_intercept.CONSTRAINT_DIRECTION_RE.search(t))
    t2 = "发布到公网之前一定要人类审查，作者是yelisheng"
    assert (prompt_intercept.CONSTRAINT_RE.search(t2)
            and prompt_intercept.CONSTRAINT_DIRECTION_RE.search(t2))


def test_plan_intent_nudge_managed_only(tmp_path, monkeypatch, capsys):
    """批170（计划模式平替）：计划性需求词形+接入项目 → 注入「先立清单等
    批准」纪律提醒；未接入项目不刷屏。"""
    proj = tmp_path / "proj"
    (proj / ".regress").mkdir(parents=True)
    pi = _pi()
    monkeypatch.setenv("RG_PROMPT_CONTEXT", "off")  # 隔离治理上下文行，只看提醒档
    _run_prompt(pi, monkeypatch, proj, "帮我设计一个新的缓存方案，考虑淘汰策略")
    out = capsys.readouterr().out
    assert "计划性需求" in out and "批准是边界钥匙" in out
    bare = tmp_path / "bare"
    bare.mkdir()
    _run_prompt(pi, monkeypatch, bare, "帮我设计一个新的缓存方案")
    assert "计划性需求" not in capsys.readouterr().out


# ── v2.8.36（批239）：三类提示只看用户自己的话 ─────────────────────────

NOISE_MARKS = ("需求含模糊词", "计划性需求", "检测到变更需求")


def _noise_hints(text):
    return [r for r in prompt_intercept.analyze_prompt(text)
            if any(mark in r for mark in NOISE_MARKS)]


def test_analysis_and_question_prompts_get_no_noise_hints(isolated_tmp, monkeypatch, tmp_path):
    """标本（2026-11-24 同一会话）：4 条需求 4 次触发「需求含模糊词」，其中 3 次
    把写总结、做反思、问可行性判成了计划性需求——分析类请求与可行性提问里，
    「所有」「改进」「升级」不是在下指令。"""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    (tmp_path / ".regress").mkdir()
    assert _noise_hints("汇总以上所有讨论内容，形成总结文章。") == []
    assert _noise_hints("基于以上多次讨论后的内容，与我们插件的真实情况进行反思，"
                        "该如何做哪些方面的改进，才能更好。") == []
    assert _noise_hints("再看看以上资料，结合一下，能否给我们插件带来进一步的全面升级？") == []
    assert _noise_hints("对比一下这两份文档的差异，评估哪个更合理") == []
    assert _noise_hints("解释一下这段代码为什么这样写，说明可能的原因") == []


def test_long_material_uses_own_instruction(isolated_tmp, monkeypatch, tmp_path):
    """长输入多是「一句话 + 材料」或「材料 + 一句话」：只看头尾，中段的词不算。"""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    (tmp_path / ".regress").mkdir()
    safe = "下面是别人发来的材料，我先原样贴在这里，不动它。"
    noisy = "里面的说法是所有页面都应该统一，可能下次再改。"
    instruction_first = "请把登录超时改成 30 秒。" + safe * 4 + noisy * 60 + safe * 6
    rs = _noise_hints(instruction_first)
    assert len(rs) == 1 and "检测到变更需求" in rs[0], rs
    # 分析请求 + 材料：三类都不发
    assert _noise_hints("帮我看一下这个方案是否可行，逐条评估。\n" + noisy * 60) == []


def test_real_change_request_still_hinted(isolated_tmp, monkeypatch, tmp_path):
    """收窄不许伤到真实的改动指令。"""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    (tmp_path / ".regress").mkdir()
    rs = _noise_hints("把所有按钮都改成蓝色，可能好看点")
    assert any("需求含模糊词" in r for r in rs)
    assert any("检测到变更需求" in r for r in rs)
    assert any("计划性需求" in r for r in _noise_hints("帮我做一个计划来实现登录功能"))
    # 分析词与硬改动动词同时出现：改动优先
    assert any("检测到变更需求" in r for r in _noise_hints("把这个函数改成异步，然后看看效果"))
    assert any("需求含模糊词" in r for r in _noise_hints("根治，在本会话，完成剩余所有空缺任务"))
