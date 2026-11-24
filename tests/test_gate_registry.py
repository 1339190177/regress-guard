"""门禁与提示登记表的契约测试（v2.8.35 批238）。

登记表（lib/gate_registry.py）是「有哪些信号在响」的单一来源。这组测试
保证它与代码双向不漂移：代码里的拦截原因必须在表里，表里的每条必须还活
在代码里；入口钩子返回的每条提醒都必须对得上一个登记过的提示号。
"""
import os
import sys
import tempfile

import pytest

LIB = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)
SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts"))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from gate_registry import (CLASSES, GATES, HINTS, block_reasons_in_source,  # noqa: E402
                            gate_meta, hint_id_for)
import prompt_intercept  # noqa: E402


def test_every_block_reason_is_registered():
    live = block_reasons_in_source(SCRIPTS)
    unregistered = sorted(live - set(GATES))
    assert not unregistered, f"代码里有未登记的拦截原因: {unregistered}"


def test_every_registered_gate_is_live():
    live = block_reasons_in_source(SCRIPTS)
    dead = sorted(set(GATES) - live)
    assert not dead, f"登记表里有代码已不存在的规则: {dead}"


def test_registry_fields_complete():
    for rid, meta in GATES.items():
        assert meta["klass"] in CLASSES, rid
        for field in ("what", "escape", "specimen"):
            assert str(meta[field]).strip(), f"{rid} 缺 {field}"
        if meta["klass"] == "safety":
            assert meta["retire_days"] == 0, "safety 永不休眠"
        else:
            assert meta["retire_days"] > 0, rid


def test_unregistered_reason_reads_as_unknown():
    meta = gate_meta("brand_new_rule")
    assert meta["klass"] == "unknown" and meta["retire_days"] == 0
    assert gate_meta("test_failed")["klass"] == "safety"
    assert gate_meta("untracked_files")["klass"] == "hygiene"


def test_contract_scan_catches_multiline_reason(tmp_path):
    """record( 调用跨行：reason 写在 commit_blocked 的下一行，也必须扫得到——
    漏扫这种形态，未登记的规则就静默通过契约。"""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "pre_commit_guard.py").write_text(
        "def x(rd, mid):\n"
        "    record(rd, \"commit_blocked\", mid,\n"
        "           reason=\"fake_new_rule\")\n", encoding="utf-8")
    (scripts / "other.py").write_text(
        "def y():\n" + "\n" * 12 +
        "    configure(reason=\"far_from_any_block\")\n", encoding="utf-8")
    found = block_reasons_in_source(str(scripts))
    assert "fake_new_rule" in found
    assert "far_from_any_block" not in found


def test_unregistered_reminder_maps_to_none():
    assert hint_id_for("💡 全新提醒，登记表里没有") is None
    assert hint_id_for("") is None
    assert hint_id_for("💡 需求含模糊词（都）——AI 会先解析歧义") == "ambig"


@pytest.fixture
def governed(monkeypatch, tmp_path):
    """把钩子的 /tmp 状态文件重定向到沙箱，并给一个已接入治理的项目目录。"""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    (tmp_path / ".regress").mkdir()
    return tmp_path


def _battery(governed):
    """一组覆盖各条入口提示的输入。重复提交那条要连发两次才触发。"""
    pi = prompt_intercept
    prompts = [
        "不对，你这个方案方向错了，重新想",
        "修 login",
        "把所有按钮都改成蓝色，可能好看点",
        "帮我做一个计划来实现登录功能",
        "帮我把登录页的按钮改成蓝色，加个圆角",
        "把这个项目开源",
    ]
    reminders = []
    for text in prompts:
        reminders += pi.analyze_prompt(text)
    # 重复提交：紧接着上一条输入原样再说一遍
    for _ in range(2):
        reminders += pi.analyze_prompt("帮我把登录页的按钮改成蓝色，加个圆角")
    reminders.append(pi.scout_escalation_reminder(2))
    return reminders


def test_every_prompt_hint_is_registered(governed):
    reminders = _battery(governed)
    unknown = [r for r in reminders if hint_id_for(r) is None]
    assert not unknown, f"入口钩子返回了未登记的提醒: {unknown}"
    hit = {hint_id_for(r) for r in reminders}
    missing = sorted(set(HINTS) - hit)
    assert not missing, f"这组输入没触到登记过的提示（识别串或触发条件变了）: {missing}"


def test_hint_markers_are_distinct(governed):
    """一条提醒只许对一个提示号——识别串互相包含会让计数张冠李戴。"""
    reminders = _battery(governed)
    for r in reminders:
        owners = [hid for hid, (marker, _d) in HINTS.items() if marker in r]
        assert len(owners) == 1, f"提醒被多个提示号认领: {owners}｜{r[:40]}"
