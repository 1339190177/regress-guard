#!/usr/bin/env python3
"""门禁休眠与唤醒（v2.8.36，批239）——衰减律在门禁一侧的动作面。

读数（批238）说：27 条拦截原因里 6 种全机零火、0 条退役。休眠给零火的规则一个
不删规则的退场方式：它不再拦第一次，违规一出现就醒。

四条同时成立才休眠：
  1. 登记类别是 form 或 hygiene（safety 退役期为 0，永不休眠）
  2. 不在配置 signals.never_sleep 里
  3. 本项目全窗口零火，且门禁评估的观测窗不短于该类别的退役期
     （history.gate_signals 的 retire_candidate）
  4. 最近一次唤醒已过去 awake_days（默认 90）天

模式（config signals.gate_dormancy）：
  shadow（默认）照拦，只在拦截事件上带 dormant_shadow 标记。先看有多少次拦截
      本该放行，再决定开不开——顾问预审裁的默认值：180 天零火只说明「没触发
      过」，不是「可以放行」的证据；无人值守的 worker 会得到一次免费通过。
  on    休眠规则对一次提交放行：记 commit_warned 与 gate_woken、打一行警示、发一条
      推送。放行的只是这一条规则——门禁从这一点继续往下走，其余规则、测试、
      脆弱点复验照常。
  off   不判定。
总开关 signals.decay=off 把门禁休眠与提示静音一起关掉。

放行不是退出。门禁里 36 处拦截全走 record 再 emit_block；休眠判定放在 record 这
一个点上，emit_block 看到放行牌就返回而不是退出。唯一一处记录与拦截不相邻的
站点是测试运行器缺失（safety，永不休眠），所以放行牌不会被别的规则误领——
新的拦截记录一律先作废上一张没被消费的牌。

类别标错等于休眠面错：改类别要过登记表契约测试，tests/test_gate_dormancy.py
把关键的安全规则逐条钉在 safety 上。
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta

STATE_NAME = "gate-signals.json"
DEFAULT_AWAKE_DAYS = 90
MODES = ("off", "shadow", "on")
_PASS = {"reason": None}        # 放行牌：record 发，紧随其后的 emit_block 收
_MEMO: dict = {}                # 一次门禁运行只读一次历史（进程内 30 秒）


def state_path(regress_dir):
    return os.path.join(regress_dir, STATE_NAME)


def load_state(regress_dir):
    """唤醒记录 {reason: 首次唤醒的 ISO 时间}。读不到或损坏返回空。"""
    try:
        with open(state_path(regress_dir), encoding="utf-8") as f:
            data = json.load(f)
        woken = data.get("woken") if isinstance(data, dict) else None
        return {"woken": dict(woken)} if isinstance(woken, dict) else {"woken": {}}
    except (OSError, ValueError):
        return {"woken": {}}


def save_state(regress_dir, state):
    path = state_path(regress_dir)
    try:
        os.makedirs(regress_dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def gate_mode(regress_dir):
    """门禁休眠模式：off / shadow / on。配置写坏了按 shadow（只标记不动作）。"""
    from gate_registry import decay_enabled, signals_cfg
    if not decay_enabled(regress_dir):
        return "off"
    m = str(signals_cfg(regress_dir).get("gate_dormancy", "shadow")).lower()
    return m if m in MODES else "shadow"


def _is_dormant(reason, row, state, never_sleep, awake_days, now):
    from gate_registry import DEMOTABLE_CLASSES, gate_meta
    meta = gate_meta(reason)
    if meta["klass"] not in DEMOTABLE_CLASSES or not meta["retire_days"]:
        return False
    if reason in never_sleep or not row.get("retire_candidate"):
        return False
    woken = state["woken"].get(reason)
    if woken:
        try:
            if now - datetime.fromisoformat(str(woken)) < timedelta(days=awake_days):
                return False
        except ValueError:
            pass    # 时间戳写坏了：按没醒过处理，下次违规会重写
    return True


def dormant_set(regress_dir):
    """本项目此刻休眠的规则集合。进程内记忆 30 秒——门禁一次运行里多条规则先后
    判定，历史只读一遍。"""
    mode = gate_mode(regress_dir)
    if mode == "off":
        return frozenset()
    key = os.path.abspath(regress_dir)
    hit = _MEMO.get(key)
    if hit and time.monotonic() - hit["at"] < 30:
        return hit["dormant"]
    from gate_registry import signals_cfg
    from history import gate_signals
    cfg = signals_cfg(regress_dir)
    pins = cfg.get("never_sleep") or []
    never_sleep = set(pins) if isinstance(pins, list) else set()
    try:
        awake_days = float(cfg.get("awake_days", DEFAULT_AWAKE_DAYS))
    except (TypeError, ValueError):
        awake_days = DEFAULT_AWAKE_DAYS
    state = load_state(regress_dir)
    now = datetime.now()
    dormant = frozenset(r["id"] for r in gate_signals(regress_dir)["gates"]
                        if _is_dormant(r["id"], r, state, never_sleep, awake_days, now))
    _MEMO[key] = {"at": time.monotonic(), "dormant": dormant}
    return dormant


def wake(regress_dir, reason, manifest_id=""):
    """唤醒：状态落盘、记 gate_woken、发一条推送。返回是否落盘成功。"""
    from history import record
    state = load_state(regress_dir)
    state["woken"][reason] = datetime.now().isoformat(timespec="seconds")
    ok = save_state(regress_dir, state)
    try:
        record(regress_dir, "gate_woken", manifest_id, reason=reason)
    except Exception:
        pass
    try:
        from notify import notify
        notify(os.path.dirname(os.path.abspath(regress_dir.rstrip("/\\"))), "chat",
               f"⚠️ 门禁规则唤醒：{reason}",
               "这条规则在本项目零火到期后休眠，刚放行了一次本该被拦的提交；"
               "现在已醒，下一次同类违规照拦。")
    except Exception:
        pass    # 推送是增强不是依赖
    return ok


def note_block(regress_dir, reason, details, manifest_id=""):
    """提交门禁每记录一条拦截时经过这里。返回 True = 这一次拦截被休眠放行。

    调用方（pre_commit_guard.record）据此把事件从 commit_blocked 改记为
    commit_warned——没拦就不算拦截，读数端才不会把它数成开火。"""
    from gate_registry import gate_meta
    _PASS["reason"] = None
    mode = gate_mode(regress_dir)
    if mode == "off" or reason not in dormant_set(regress_dir):
        return False
    details["dormant"] = True
    if mode == "shadow":
        details["dormant_shadow"] = True
        return False
    details["note"] = f"gate_dormant:{reason}"
    ok = wake(regress_dir, reason, manifest_id)
    print(
        "REGRESS-GUARD (warning): 本次本该被拦——"
        f"{reason}：{gate_meta(reason)['what']}。\n"
        f"  这条规则在本项目零火到期后休眠，本次放行；现在已唤醒"
        + ("" if ok else "（唤醒状态没写进盘，下次可能再放行一次）")
        + "，下一次同类违规照拦。其余检查照常继续。",
        file=sys.stderr)
    _PASS["reason"] = reason
    return True


def consume_pass():
    """emit_block 调用：拿到放行牌返回 True（调用方返回而不是退出），并把牌收走。"""
    reason = _PASS["reason"]
    _PASS["reason"] = None
    return reason is not None


def forget(regress_dir=None):
    """清进程内记忆（测试用）。"""
    if regress_dir is None:
        _MEMO.clear()
    else:
        _MEMO.pop(os.path.abspath(regress_dir), None)
