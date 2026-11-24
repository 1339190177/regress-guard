#!/usr/bin/env python3
"""提示计数账本（v2.8.35，批238）——给入口钩子的每条提示装上读数。

回答一个问题：这条提示多久响一次。没有这个数，「常响的噪声提示」和
「偶响的有用提示」在代码里长得一模一样（2026-11-24 实测：本会话 4 条
需求 4 次触发「需求含模糊词」，却拿不出一个基率数字）。

设计取舍：
- **按天桶，不用累计数**：累计数永远不忘，一个月前的噪声、今天修好的提示
  会被永久判噪。按天桶保留近 KEEP_DAYS 天，比率可按窗口复算。
- **独立文件，不进地层**：地层是考古资产。计数只需要几个数字，放
  .regress/signal-ledger.json，随仓库走也无害（不含任何输入文本）。
- **按输入长短分层**：定时任务模板动辄两千字，人工输入通常几十字。
  不分层的话高频定时会话会把基率摊薄，让噪声提示看起来不常响。
  LONG_PROMPT_CHARS 是分界，不判来源、不读宿主库。
- **热路径纪律**（顾问预审）：钩子先输出提示，再调本模块；取锁超过
  LOCK_WAIT_S 就丢弃这一次计数——计数是增强，不许拖住全机每条输入的必经点。
- **不存文本**：只存计数与提示号。输入内容一个字都不落盘。
"""
import json
import math
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

LEDGER_NAME = "signal-ledger.json"
SCHEMA_VERSION = 1
KEEP_DAYS = 90
LONG_PROMPT_CHARS = 600
LOCK_WAIT_S = 0.5
STRATA = ("short", "long")
# 提示静音的判据（v2.8.36 批239，config signals 可覆盖）：
#   min_samples——短输入不满这个数不判：4 条命中 4 条说明不了什么
#   high——Wilson 置信下界到这个数才静音：统计上确信它至少常响到这个程度
#   low——上限落到这个数以下才恢复。上下限分开是滞回：一个阈值会让提示在
#          边界上反复开关
DECAY_DEFAULTS = {"high": 0.5, "low": 0.4, "min_samples": 100, "days": 30}
DECAY_MODES = ("off", "shadow", "on")

try:
    import fcntl
    _HAS_FCNTL = True
except ImportError:  # Windows 等无 flock 平台：降级为无锁（与 lib/filelock 同语义）
    _HAS_FCNTL = False


class LedgerBusy(Exception):
    """取锁超时。调用方丢弃这一次计数，不重试、不报错。"""


def ledger_path(regress_dir):
    return os.path.join(regress_dir, LEDGER_NAME)


def new_ledger():
    return {"schema_version": SCHEMA_VERSION, "days": {}, "muted": {}, "shadow_marked": {}}


def _today(now=None):
    return (now or datetime.now()).strftime("%Y-%m-%d")


def _is_day(key):
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(key)))


def stratum_of(prompt_text):
    """输入长短分层：长输入多为定时任务模板与粘贴材料。"""
    return "long" if len(str(prompt_text or "")) >= LONG_PROMPT_CHARS else "short"


def _prune(ledger, today):
    """保留近 KEEP_DAYS 天。写不进日期格式的键一并丢弃。"""
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    ledger["days"] = {k: v for k, v in ledger.get("days", {}).items()
                      if _is_day(k) and k >= cutoff and isinstance(v, dict)}


def load(regress_dir):
    """读账本。缺失或损坏返回空账本——读端永远拿到可用的结构。"""
    try:
        with open(ledger_path(regress_dir), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return new_ledger()
    if not isinstance(data, dict) or not isinstance(data.get("days"), dict):
        return new_ledger()
    return data


@contextmanager
def _bounded_lock(path, wait_s=LOCK_WAIT_S):
    """有界等待的排他锁。拿不到就抛 LedgerBusy，绝不无限等。"""
    lock_path = path + ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        if not _HAS_FCNTL:
            yield
            return
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LedgerBusy("signal ledger lock busy")
                time.sleep(0.01)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def record_prompt(regress_dir, hint_ids, prompt_text, shown_ids=None):
    """记一次输入：输入数加一；每条命中的提示「命中」加一，展示了的「展示」再加一。

    Args:
        hint_ids: 本次命中的提示号列表（对不上登记的用 gate_registry.UNREGISTERED）
        prompt_text: 输入原文，只用来定长短层，不落盘
        shown_ids: 真的返回给了会话的提示号集合；None = 全部展示了。被静音的提示
            命中照记、展示不记——不记命中它就永远等不到回落

    Returns:
        True=已记账；False=取锁超时，本次丢弃。
    """
    path = ledger_path(regress_dir)
    today = _today()
    stratum = stratum_of(prompt_text)
    shown = set(str(h) for h in shown_ids) if shown_ids is not None else None
    try:
        with _bounded_lock(path, wait_s=LOCK_WAIT_S):
            ledger = load(regress_dir)
            day = ledger.setdefault("days", {}).setdefault(today, {})
            prompts = day.setdefault("prompts", {})
            for s in STRATA:      # 两层都落键：读的人一眼看到「长输入 0 条」
                prompts.setdefault(s, 0)
            prompts[stratum] = int(prompts[stratum]) + 1
            hints = day.setdefault("hints", {})
            for hid in hint_ids:
                cell = hints.setdefault(str(hid), {"would": [0, 0], "shown": [0, 0]})
                idx = STRATA.index(stratum)
                cell["would"][idx] = int(cell["would"][idx]) + 1
                if shown is None or str(hid) in shown:
                    cell["shown"][idx] = int(cell["shown"][idx]) + 1
            _prune(ledger, today)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False)
            os.replace(tmp, path)
    except LedgerBusy:
        return False
    return True


def rates(regress_dir, days=30, now=None):
    """近 N 天的输入数与逐提示命中率。分母为 0 时比率记 None——不把
    「没有样本」伪造成 0% 或 100%。"""
    ledger = load(regress_dir)
    today_dt = now or datetime.now()
    cutoff = (today_dt - timedelta(days=days)).strftime("%Y-%m-%d")
    prompts = {s: 0 for s in STRATA}
    would = {s: 0 for s in STRATA}
    shown = {s: 0 for s in STRATA}
    per_hint = {}
    covered = set()
    for key, day in sorted(ledger.get("days", {}).items()):
        if not (_is_day(key) and key >= cutoff) or not isinstance(day, dict):
            continue
        covered.add(key)
        p = day.get("prompts") or {}
        for s in STRATA:
            prompts[s] += int(p.get(s, 0) or 0)
        for hid, cell in (day.get("hints") or {}).items():
            if not isinstance(cell, dict):
                continue
            row = per_hint.setdefault(hid, {s: {"would": 0, "shown": 0} for s in STRATA})
            for i, s in enumerate(STRATA):
                w = (cell.get("would") or [0, 0])[i]
                h = (cell.get("shown") or [0, 0])[i]
                row[s]["would"] += int(w or 0)
                row[s]["shown"] += int(h or 0)
                would[s] += int(w or 0)
                shown[s] += int(h or 0)
    for row in per_hint.values():
        for s in STRATA:
            row[s]["would_rate"] = (row[s]["would"] / prompts[s]) if prompts[s] else None
            row[s]["shown_rate"] = (row[s]["shown"] / prompts[s]) if prompts[s] else None
    return {"days": days, "days_covered": len(covered), "prompts": prompts,
            "hit_totals": {"would": would, "shown": shown}, "hints": per_hint}


# ─── v2.8.36（批239）衰减律的入口侧：提示静音与恢复 ──────────────────

def wilson(k, n, z=1.96):
    """比例的 Wilson 置信区间（95%）。小样本比点估计诚实：4 条命中 4 条，下界
    只有 0.51，不等于「十拿九稳」。n 为 0 返回 (None, None)。"""
    if not n or n <= 0:
        return (None, None)
    k = max(0, min(k, n))
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def hint_decay_mode(regress_dir):
    """提示静音模式：off / shadow / on（默认 on）。"""
    from gate_registry import decay_enabled, signals_cfg
    if not decay_enabled(regress_dir):
        return "off"
    m = str(signals_cfg(regress_dir).get("hint_decay", "on")).lower()
    return m if m in DECAY_MODES else "on"


def _decay_settings(cfg):
    out = dict(DECAY_DEFAULTS)
    try:
        out["high"] = float(cfg.get("high", out["high"]))
        out["low"] = float(cfg.get("low", out["low"]))
        out["min_samples"] = int(cfg.get("min_samples", out["min_samples"]))
        out["days"] = int(cfg.get("days", out["days"]))
    except (TypeError, ValueError):
        return dict(DECAY_DEFAULTS)     # 配置写坏了按默认值走
    if not (0 < out["low"] < out["high"] < 1) or out["min_samples"] < 1 or out["days"] < 1:
        return dict(DECAY_DEFAULTS)
    return out


def _unmute(regress_dir, hint_ids):
    """把若干提示从静音名单里摘掉（加锁重读再写）。"""
    path = ledger_path(regress_dir)
    try:
        with _bounded_lock(path, wait_s=LOCK_WAIT_S):
            ledger = load(regress_dir)
            muted = dict(ledger.get("muted") or {})
            for hid in hint_ids:
                muted.pop(hid, None)
            ledger["muted"] = muted
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False)
            os.replace(tmp, path)
    except (LedgerBusy, OSError):
        pass


def _merge_decay_state(regress_dir, muted, shadow_marked):
    path = ledger_path(regress_dir)
    try:
        with _bounded_lock(path, wait_s=LOCK_WAIT_S):
            ledger = load(regress_dir)
            ledger["muted"] = muted
            ledger["shadow_marked"] = shadow_marked
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False)
            os.replace(tmp, path)
    except (LedgerBusy, OSError):
        pass    # 没写进去：下一次输入会重判，静音只是晚到一步


def decay_step(regress_dir, hint_ids, now=None):
    """入口提示的静音判定。返回 (muted, transitions)。

    只判本次命中、已登记、没被钉住的提示。判据在「短输入」层上算——长输入多是
    定时任务模板与粘贴材料，不代表人在下指令。

    - muted：本次不该返回给会话的提示号集合
    - transitions：状态变化（signal_demoted / signal_revived），带 mode——
      shadow 模式只记变化不静音，每个提示每天最多记一次
    样本不足、或落在上下限之间的滞回带里，维持现状、不产生变化。
    """
    from gate_registry import HINTS, PINNED_HINTS, signals_cfg
    cfg = signals_cfg(regress_dir)
    mode = hint_decay_mode(regress_dir)
    always = cfg.get("always_show") or []
    pinned = set(PINNED_HINTS) | (set(always) if isinstance(always, list) else set())
    candidates = [str(h) for h in hint_ids if str(h) in HINTS and str(h) not in pinned]
    if mode == "off":
        return set(), []
    # 后来被钉住（或已不在登记表）的提示不该留在静音名单里——名单只影响展示，
    # 不影响计数，清掉它不需要任何判定条件
    stale = [h for h in (load(regress_dir).get("muted") or {})
             if h not in HINTS or h in pinned]
    if stale:
        _unmute(regress_dir, stale)
    if not candidates:
        return set(), []
    s = _decay_settings(cfg)
    now_dt = now or datetime.now()
    today = _today(now_dt)
    r = rates(regress_dir, days=s["days"], now=now_dt)
    n = r["prompts"]["short"]
    ledger = load(regress_dir)
    muted_state = dict(ledger.get("muted") or {})
    shadow_seen = {h: d for h, d in (ledger.get("shadow_marked") or {}).items() if d == today}
    out, transitions, dirty = set(), [], False
    if n >= s["min_samples"]:
        for hid in candidates:
            row = (r["hints"].get(hid) or {}).get("short")
            if not row:
                continue
            lo, hi = wilson(row["would"], n)
            fact = {"hint": hid, "mode": mode, "n": n, "would": row["would"],
                    "lower_bound": round(lo, 3), "upper_bound": round(hi, 3)}
            if hid in muted_state:
                if hi < s["low"]:
                    muted_state.pop(hid, None)
                    dirty = True
                    transitions.append(dict(fact, kind="signal_revived"))
                else:
                    out.add(hid)
            elif lo >= s["high"]:
                if mode == "on":
                    muted_state[hid] = today
                    dirty = True
                    out.add(hid)
                    transitions.append(dict(fact, kind="signal_demoted"))
                elif hid not in shadow_seen:
                    shadow_seen[hid] = today
                    dirty = True
                    transitions.append(dict(fact, kind="signal_demoted"))
    if dirty:
        _merge_decay_state(regress_dir, muted_state, shadow_seen)
    if mode == "shadow":
        return set(), transitions     # 影子模式只留痕，不静音
    return out, transitions
