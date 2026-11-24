#!/usr/bin/env python3
"""agent_dispatch_guard — PreToolUse(Agent|Task)：派发口纪律注入与入账。

宿主不对子代理的工具调用触发任何钩子（批232，评审 P0-4。2026-11-23 实证：
ZCode 运行时的钩子入口依赖执行上下文的 hookRunner，子代理运行时没有——
当日 18 个子代理会话有工具调用、零钩子运行；官方文档把 SubagentStart /
SubagentStop 列为 P1 功能缺口）。边界守卫、执行阀、提交门禁、先读后改对
子代理一律不生效。

宿主里唯一能伸进子代理的位置是派发口：PreToolUse 对 Agent 工具触发，
hookSpecificOutput.updatedInput 改写的 prompt 子代理真的收到（探针会话
实证）。本钩子在这里做三件事：

  1. 注入：子代理 prompt 头部加派发纪律 + 当前活跃清单的边界与归属；
  2. 入账：每次派发落 journal 的 agent_dispatch 化石；
  3. 可选硬拒绝：config agent_dispatch.deny_general_in_planning=true 时，
     本会话有待批准或受阻清单则拒绝 general-purpose（全工具）派发。

定位是**劝导层**：纪律没有机器兜底。所以自身异常、载荷畸形、非派发工具
一律静默放行（没注入=回到本钩子出现之前的状态），不把它做成全机子代理
派发的单点；唯一的 exit 2 来自可选硬拒绝。

事件: PreToolUse(matcher Agent|Task)
退出码: 0=放行（含未注入）；2=可选硬拒绝命中
"""
import json
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SCRIPT_DIR, "lib")
for _p in (SCRIPT_DIR, LIB_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from host_env import (ensure_utf8_stdio, absorb_session,  # noqa: E402
                      canonicalize_tool_names, materialize_tool_input)

DISPATCH_TOOLS = ("agent", "task")     # Task 是 Agent 的宿主别名；按小写比
HEADER = "【regress-guard 派发纪律｜子代理必读】"
MAX_FILES = 12        # 每份清单列出的边界文件上限（余下给总数）
MAX_LIST_CHARS = 900  # 清单条目区总长上限——挤占子代理上下文、稀释任务
STATUS_LABEL = {"planning": "待人类批准", "blocked": "受阻"}


def _config(project_dir):
    try:
        with open(os.path.join(project_dir, ".regress", "config.json"),
                  encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def _session_id(data):
    return (str(data.get("session_id") or "")
            or os.environ.get("CLAUDE_SESSION_ID")
            or os.environ.get("ZCODE_SESSION_ID") or "")


def collect_boundaries(project_dir, my_ids):
    """活跃清单的边界与归属。返回 (条目文本列表, 是否存在本会话的待批准或
    受阻清单, 活跃清单数)。

    归属判定与边界守卫同口径：无 session 戳=共享（记本会话）；戳在本会话
    身份集合内=本会话；其余=他会话。只读复用 boundary_guard 的函数
    （collect_project_dirs / active_manifests / parse_boundary /
    _manifest_session），清单范围与边界守卫同口径：祖先链上各 .regress 根
    取并集（批233）——守卫按并集拦，这里只报最近一层的话，子代理会被告知
    一个比实际窄的边界。"""
    import boundary_guard as bg
    mfs, seen = [], set()
    for root in bg.collect_project_dirs(project_dir) or [project_dir]:
        for mf in bg.active_manifests(root):
            if mf not in seen:
                seen.add(mf)
                mfs.append(mf)
    rows, gated, used = [], False, 0
    for mf in mfs:
        try:
            patterns, exact, mid, status, _appr = bg.parse_boundary(mf)
            sid = bg._manifest_session(mf)
        except Exception:
            continue  # 单份清单读不出不拖累其余（劝导层）
        owner = "本会话" if (not sid or sid in my_ids) else "他会话"
        gate = STATUS_LABEL.get(status, "")
        if gate and owner == "本会话":
            gated = True
        label = f"{mid or os.path.basename(mf)}（{status or '?'}，{owner}"
        label += f"，{gate}）" if gate else "）"
        files = sorted(set(exact) | set(patterns))
        shown = ", ".join(files[:MAX_FILES])
        if len(files) > MAX_FILES:
            shown += f" …（共 {len(files)} 个）"
        row = f"       · {label}：{shown}" if files else f"       · {label}"
        if used + len(row) > MAX_LIST_CHARS:
            rows.append(f"       · …（其余 {len(mfs) - len(rows)} 份清单略）")
            break
        rows.append(row)
        used += len(row)
    return rows, gated, len(mfs)


def build_discipline(rows, gated):
    """派发纪律头。条款 4 按有无活跃清单切换；待批准或受阻时追加停手提醒。"""
    if rows:
        clause = ("4. 文件边界——只改归属为「本会话」且状态为进行中\n"
                  "   （in-progress/verifying）的清单边界内的文件；标为「他会话」\n"
                  "   的清单边界内的文件不碰；边界外的文件要改，先在最终报告里提出，\n"
                  "   不要动手。活跃清单（文件边界）：\n" + "\n".join(rows))
        if gated:
            clause += ("\n   注意：本会话有清单处于「待人类批准」或「受阻」——此时\n"
                       "   任何编辑都是绕过审批或受阻闸。本任务若需要写文件，停，\n"
                       "   在报告里说明。")
    else:
        clause = "4. 写文件只限任务明确要求的位置；任务没让你写，就不要写。"
    return (
        f"{HEADER}\n"
        "子代理的工具调用不过任何钩子：宿主不对它触发边界守卫、执行阀、\n"
        "提交门禁、先读后改。下列各条没有机器兜底，全靠你遵守——违反\n"
        "不会当场被拦，但会在主会话集成时现形并被回滚：\n"
        "  1. 不执行任何 git 写命令（add / commit / push / amend / stash /\n"
        "     reset / 切分支）——集成与提交回主会话做。\n"
        "  2. 不再派发子代理，不创建会话或定时任务。\n"
        "  3. 不执行不可逆命令（mkfs / dd / 强推 / DROP / TRUNCATE /\n"
        "     项目外 rm -rf 等）。\n"
        f"  {clause}\n"
        "  5. 越界、拿不准、被卡住：停下来，在最终报告里写明，不要绕。\n")


def build_updated_input(ti, header):
    """改写后的 tool_input：prompt=纪律头+空行+原 prompt（逐字保留）；其余键原样。"""
    new = dict(ti)
    original = str(ti.get("prompt") or "")
    new["prompt"] = f"{header}\n{original}" if original else header
    return new


def main():
    ensure_utf8_stdio()
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if not raw.strip():
        sys.exit(0)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        sys.exit(0)  # 劝导层：载荷畸形=不注入（提交门禁等安全守卫另行 fail-closed）
    if not isinstance(data, dict):
        sys.exit(0)
    try:
        absorb_session(data)
        canonicalize_tool_names(data)
        materialize_tool_input(data)
    except Exception:
        pass
    if str(data.get("tool_name") or "").lower() not in DISPATCH_TOOLS:
        sys.exit(0)
    ti = data.get("tool_input")
    if not isinstance(ti, dict):
        sys.exit(0)

    import boundary_guard as bg
    project_dir = bg.find_project_dir()
    if not project_dir or bg.bypass_active(project_dir):
        sys.exit(0)  # 未接入 / bypass 有效期内不注入（赦免权统一出口）
    ad = _config(project_dir).get("agent_dispatch")
    ad = ad if isinstance(ad, dict) else {}
    if ad.get("enabled") is False:
        sys.exit(0)

    try:
        from session_relay import my_sids
        my_ids = my_sids(project_dir, payload_sid=str(data.get("session_id") or "") or None)
    except Exception:
        my_ids = {_session_id(data)} - {""}
    rows, gated, n_mf = collect_boundaries(project_dir, my_ids)

    session = _session_id(data)
    sub_type = str(ti.get("subagent_type") or "")
    fossil = dict(session=session, subagent_type=sub_type,
                  background=bool(ti.get("run_in_background")),
                  prompt_chars=len(str(ti.get("prompt") or "")),
                  active_manifests=n_mf)

    # 可选硬拒绝：本会话有待批准或受阻清单时，不派全工具的 general-purpose
    # （子代理的编辑不过边界守卫——此时派发等于绕过审批或受阻闸）。
    if gated and sub_type == "general-purpose" \
            and ad.get("deny_general_in_planning") is True:
        try:
            from journal import journal_append
            journal_append("agent_dispatch", start_dir=project_dir, denied=True, **fossil)
        except Exception:
            pass
        print(
            "REGRESS-GUARD 派发口：⛔ 本会话有清单处于「待人类批准」或「受阻」，"
            "不派发 general-purpose 子代理。\n\n"
            "子代理的工具调用不过任何钩子（边界守卫对它不生效）——此时派一个"
            "全工具的子代理，等于绕过计划审批或受阻闸。\n\n"
            "出路：\n"
            "  · 只读分析换 Explore 等子代理类型（纪律照常注入）\n"
            "  · 先让计划获批准或解除受阻，再派实施类子代理\n"
            "  · 该规则由 .regress/config.json 的 "
            "agent_dispatch.deny_general_in_planning 打开，可关\n"
            "  · 确要并行：/regress-bypass <分钟>",
            file=sys.stderr)
        sys.exit(2)

    header = build_discipline(rows, gated)
    try:
        from journal import journal_append
        journal_append("agent_dispatch", start_dir=project_dir, **fossil)
    except Exception:
        pass  # 化石是增强
    print(json.dumps(
        {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": build_updated_input(ti, header),
            "additionalContext": (
                "regress-guard：已给子代理注入派发纪律与当前边界"
                "（子代理内部不过钩子——集成与提交须回主会话）。")},
        }, ensure_ascii=False))
    sys.exit(0)


def guard_main():
    """入口包装：守卫自身异常不拦派发（劝导层的自守）。"""
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print(f"regress-guard: 派发守卫内部异常（未注入纪律，派发照常）："
              f"{type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(0)


if __name__ == "__main__":
    guard_main()
