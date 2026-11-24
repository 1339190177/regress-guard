#!/usr/bin/env python3
"""bypass — 限时赦免窗的开窗、查账、还账、关窗（批236，评审 P1-4）。

bypass 是正当的逃生口。此前它只是一行手改的 config（bypass_until）：没有开窗
记录、没有原因、没有还账状态——用了之后查不到「为什么开、开了多久、后来还
了没有」。本脚本给每个窗口一个身份，其余事实全部落在 history 事件里：

  bypass.py <项目根|.regress> open <分钟> [--reason 文本]
  bypass.py <项目根|.regress> status [--json]
  bypass.py <项目根|.regress> repay <窗口号> --note 文本
  bypass.py <项目根|.regress> close

bypass_until 键不变（边界守卫、派发口、门禁都读它）；旁写 bypass_window /
bypass_reason / bypass_session，门禁到期清理时一并摘掉。手改 config 的旧
路径仍然可用，只是没有窗口记录。

还账 = 让包含这些改动的提交过一次门禁（窗口到期后的下一次提交照常过门禁，
history 重放时认作 via=gate 的代理还账——那次放行的测试跑在含这些改动的
树上，不等于改动被验证过），或 repay 显式确认。状态推导在
history.bypass_windows。
"""
import argparse
import glob
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history  # noqa: E402
from history import record  # noqa: E402
from session_relay import relay_fresh_sid, sid_from_env  # noqa: E402

SIDE_KEYS = ("bypass_window", "bypass_reason", "bypass_session")
MIN_MINUTES, MAX_MINUTES = 1, 120
COLD_OPEN_WINDOW_MIN = 30      # 「冷开」的回看窗：开窗前这段时间本会话被拦过没有
ACTIVE_STATUSES = ("planning", "in-progress", "verifying", "blocked")


class BypassError(Exception):
    """用法或状态错误——消息直接给人看。"""


def resolve_project(arg):
    """实参允许是项目根，或 .regress 目录本身。"""
    d = os.path.abspath(arg)
    if os.path.basename(d) == ".regress":
        d = os.path.dirname(d)
    if not os.path.isdir(os.path.join(d, ".regress")):
        raise BypassError(f"{d} 不是接入治理的项目（没有 .regress）——先 /regress-init")
    return d


def _config_path(project):
    return os.path.join(project, ".regress", "config.json")


def _read_config(project):
    try:
        with open(_config_path(project), encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        raise BypassError(f".regress/config.json 读不了（{e}）——先修好再开窗")


def active_window(cfg, now=None):
    """生效中的窗口 {until, window, reason}；没有或已到期返回 None。"""
    now = now or datetime.now()
    until = str(cfg.get("bypass_until") or "").strip()
    if not until:
        return None
    try:
        live = now < datetime.fromisoformat(until)
    except ValueError:
        live = False  # 格式坏 = 过期（与门禁、边界守卫同一判定）
    if not live:
        return None
    return {"until": until, "window": str(cfg.get("bypass_window") or ""),
            "reason": str(cfg.get("bypass_reason") or "")}


def _update_config(project, mutate):
    """锁内读改写 + 原子替换——与门禁的到期清理同一套做法：并发会话互斥
    （两个会话同时开窗，后到的看得到先到的），写一半崩溃不留半截 JSON。
    filelock 缺席时降级为无锁原子写（失去的只是并发互斥）。"""
    path = _config_path(project)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    def _write_locked():
        cfg = _read_config(project)
        out = mutate(cfg)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        return out

    try:
        from filelock import file_lock
    except ImportError:
        return _write_locked()
    with file_lock(path):
        return _write_locked()


def _session(project):
    """开窗的会话：env 优先，其次新鲜窗内的会话中继（UserPromptSubmit 每轮写）。"""
    return sid_from_env() or relay_fresh_sid(project) or ""


def _active_manifest(project, sid):
    """该会话当时的活跃清单号（恰有一份就记它；没有或读不出记空）。"""
    if not sid:
        return ""
    for path in sorted(glob.glob(os.path.join(
            project, ".regress", "manifests", "*.md")), reverse=True):
        try:
            with open(path, encoding="utf-8") as f:
                head = f.read(4000)
        except OSError:
            continue
        fm = head.split("---", 2)[1] if head.startswith("---") else ""
        if not re.search(r"^session:\s*[\"']?" + re.escape(sid) + r"(?![\w-])", fm, re.M):
            continue
        status = re.search(r"^status:\s*(\S+)", fm, re.M)
        if status and status.group(1) in ACTIVE_STATUSES:
            mid = re.search(r"^id:\s*(\S+)", fm, re.M)
            return (mid.group(1) if mid else os.path.basename(path)[:-3])
    return ""


def _prior_blocks(regress_dir, sid, now):
    """开窗前 COLD_OPEN_WINDOW_MIN 分钟内本会话被门禁拦了几次；会话未知返回 None。"""
    if not sid:
        return None
    lo = (now - timedelta(minutes=COLD_OPEN_WINDOW_MIN)).isoformat()
    hi = now.isoformat()
    return sum(1 for e in history._load_history_with_archive(regress_dir)
               if e.get("event") == "commit_blocked" and e.get("session_id") == sid
               and lo <= str(e.get("timestamp") or "") <= hi)


def open_window(project, minutes, reason="", now=None):
    """开窗。返回 {window, until, minutes, reason, session, manifest_id, prior_blocks_30m}。"""
    now = now or datetime.now()
    if (not isinstance(minutes, int) or isinstance(minutes, bool)
            or not MIN_MINUTES <= minutes <= MAX_MINUTES):
        raise BypassError(f"时长须是 {MIN_MINUTES}–{MAX_MINUTES} 的整数分钟"
                          f"（收到 {minutes!r}）")
    until = (now + timedelta(minutes=minutes)).isoformat()
    sid = _session(project)
    regress_dir = os.path.join(project, ".regress")
    reason = (reason or "").strip()[:200]
    manifest_id = _active_manifest(project, sid)

    def mutate(cfg):
        live = active_window(cfg, now)
        if live:
            raise BypassError(
                f"已有窗口在生效（{live['window'] or '手改的窗'}，到期 {live['until']}"
                f"{'，原因：' + live['reason'] if live['reason'] else ''}）"
                f"——要延长先 close 再 open，要查账用 status")
        wid = "b" + now.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2)
        cfg["bypass_until"] = until
        cfg["bypass_window"] = wid
        cfg["bypass_reason"] = reason
        cfg["bypass_session"] = sid
        return wid

    wid = _update_config(project, mutate)
    prior = _prior_blocks(regress_dir, sid, now)
    record(regress_dir, "bypass_opened", manifest_id, window=wid, minutes=minutes,
           until=until, reason=reason, session_id=sid, prior_blocks_30m=prior)
    return {"window": wid, "until": until, "minutes": minutes, "reason": reason,
            "session": sid, "manifest_id": manifest_id, "prior_blocks_30m": prior}


def close_window(project, now=None):
    """提前关窗。返回被关的窗口号（没有生效中的窗口返回 ""）。"""
    now = now or datetime.now()

    def mutate(cfg):
        live = active_window(cfg, now)
        cfg.pop("bypass_until", None)
        for key in SIDE_KEYS:
            cfg.pop(key, None)
        return (live or {}).get("window") or ""

    wid = _update_config(project, mutate)
    if wid:
        record(os.path.join(project, ".regress"), "bypass_closed", "",
               window=wid, session_id=_session(project))
    return wid


def repay(project, window, note=""):
    """显式确认某窗口已还账。没有这个窗口报错；已确认过则原样返回不重复落事件。"""
    ledger = history.bypass_windows(os.path.join(project, ".regress"), recent=None)
    row = next((w for w in ledger["recent"] if w["window"] == window), None)
    if row is None:
        raise BypassError(f"没有窗口 {window}——用 status 查窗口号")
    if row["repaid_via"]:
        return row
    record(os.path.join(project, ".regress"), "bypass_repaid", row["manifest_id"],
           window=window, via="manual", note=(note or "").strip()[:200],
           session_id=_session(project))
    row["repaid_via"], row["repaid_at"] = "manual", datetime.now().isoformat()
    row["state"] = "repaid"
    return row


def main(argv=None):
    ap = argparse.ArgumentParser(description="bypass 窗口：开窗 / 查账 / 还账 / 关窗")
    ap.add_argument("project", help="项目根或 .regress 目录")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_open = sub.add_parser("open", help="开一个限时赦免窗")
    p_open.add_argument("minutes", type=int, help=f"时长（{MIN_MINUTES}–{MAX_MINUTES} 分钟）")
    p_open.add_argument("--reason", default="", help="为什么开（建议写；不写如实记为空）")
    p_status = sub.add_parser("status", help="查窗口台账")
    p_status.add_argument("--json", action="store_true", help="机器可读输出")
    p_repay = sub.add_parser("repay", help="显式确认某窗口已还账")
    p_repay.add_argument("window", help="窗口号（status 可查）")
    p_repay.add_argument("--note", default="", help="怎么还的（如：PR 门禁跑过 / 人工复核）")
    sub.add_parser("close", help="提前关窗")
    args = ap.parse_args(argv)

    try:
        project = resolve_project(args.project)
        regress_dir = os.path.join(project, ".regress")
        if args.cmd == "open":
            w = open_window(project, args.minutes, args.reason)
            tag = f"{w['session'][:8]}…" if w["session"] else "未知"
            print(f"✅ bypass 窗口已开：{w['window']}")
            print(f"   到期：{w['until']}（{w['minutes']} 分钟）")
            print(f"   原因：{w['reason'] or '（未填）'}")
            print(f"   会话：{tag}｜清单：{w['manifest_id'] or '无'}")
            cold = "未知" if w["prior_blocks_30m"] is None else w["prior_blocks_30m"]
            print(f"   开窗前 {COLD_OPEN_WINDOW_MIN} 分钟本会话被拦：{cold} 次")
            print("   窗口内的提交不过门禁（边界守卫同时赦免）。")
            print("   还账：让包含这些改动的提交过一次门禁（到期后的下一次提交会照常过），")
            print("         或 bypass.py <项目> repay " + w["window"] + " --note \"…\"")
            print(f"   查账：python3 {os.path.abspath(__file__)} {args.project} status")
        elif args.cmd == "status":
            ledger = history.bypass_windows(regress_dir)
            live = active_window(_read_config(project))
            if args.json:
                print(json.dumps({"active": live, "ledger": ledger},
                                 ensure_ascii=False, indent=2))
            else:
                if live:
                    print(f"🔓 生效中：{live['window'] or '（手改的窗）'} 到期 {live['until']}"
                          f"{'｜原因：' + live['reason'] if live['reason'] else ''}")
                print(history.format_bypass_summary(ledger))
        elif args.cmd == "repay":
            row = repay(project, args.window, args.note)
            print(f"✅ 窗口 {row['window']} 已记为还账（{row['repaid_via']}）")
        elif args.cmd == "close":
            wid = close_window(project)
            print(f"✅ 已关窗：{wid}" if wid else "没有生效中的窗口")
    except BypassError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
