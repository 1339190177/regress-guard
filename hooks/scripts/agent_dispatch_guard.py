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
  4. review-54 派发自动附探针审法（批252）：subagent_type=review-54 时在
     注入末尾追加提交前审查段；config agent_dispatch.inject_review_probes
     缺省真，false 不追加——其余派发类型的注入文本逐字节不变。

定位是**劝导层**：纪律没有机器兜底。所以自身异常、载荷畸形、非派发工具
一律静默放行（没注入=回到本钩子出现之前的状态），不把它做成全机子代理
派发的单点；唯一的 exit 2 来自可选硬拒绝。

事件: PreToolUse(matcher Agent|Task)
退出码: 0=放行（含未注入）；2=可选硬拒绝命中
"""
import json
import os
import re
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
# 批252：review-54（提交前独立审查）派发时自动附的探针审法（逐字，勿改写）。
# 顺序即纪律：先演练、再探针、再对抗六类，最后才读差异；回报带探针清单。
REVIEW_PROBE_BRIEF = (
    "提交前审查。对象是暂存差异。先别急着读差异：①在隔离的临时目录里（HOME、"
    "TMPDIR 重定向），用真实数据的副本把完整流程跑一遍；②清单里每条不变量写一条"
    "探针并实跑，再看它在改动前的代码上会不会红；③对抗场景六类逐项试：错误顺序、"
    "坏输入（空值、类型错、截断）、文件或状态丢失、并发、重复执行、中断后恢复；"
    "④然后才读差异，核调用方与测试缺口。回报：结论一行（可提交／修后可提交／打回）；"
    "发现按高、中、低列出 文件:行号、触发条件、复现命令；最后列出你跑过的探针清单。"
    "不改任何文件，不碰真实目录。")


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


ACC_MAX_PLANS = 2      # 验收小头最多覆盖几份清单
ACC_MAX_ROWS = 3        # 每份清单注入的验收行上限
ACC_ROW_CHARS = 240     # 单行上限——验收行自带验证命令，截断要让人看得出
ACC_MAX_CHARS = 1200    # 验收小头整段上限


def _path_tokens(text):
    """任务说明里像文件路径的词（含斜杠或带扩展名）——用来判断哪份清单与本任务
    相关。行号后缀（file.py:120）剥掉，否则永远对不上边界文件。"""
    out = []
    for t in str(text or "").split():
        t = re.sub(r":\d+(?:-\d+)?$", "", t.strip("`'\"(),;:，。")).rstrip(".")
        if len(t) > 2 and ("/" in t or re.search(r"\.\w{1,5}$", t)):
            out.append(t.replace(os.sep, "/"))
    return out


def _related(tokens, files):
    """任务说明提到的词是否落在清单的边界文件上：相等、任一侧是另一侧的
    路径前缀即算；通配与目录按它通配符之前的目录前缀比。"""
    for f in files:
        f = str(f).replace(os.sep, "/").strip()
        if not f:
            continue
        stem = f.split("*", 1)[0].rstrip("/")     # 通配按它的目录前缀比
        for tok in tokens:
            if tok == f or tok == stem or f.endswith("/" + tok) or tok.endswith("/" + f) \
                    or (stem and tok.startswith(stem + "/")):
                return True
    return False


def _clip_row(row):
    """验收行过长时截中段：判据留头、验证命令留尾——半截的验证命令比不给更坏。"""
    if len(row) <= ACC_ROW_CHARS:
        return row
    cut = row.rfind("（验：")
    tail = row[cut:] if 0 <= cut < len(row) else ""
    if not tail or len(tail) > ACC_ROW_CHARS // 2:
        return row[:ACC_ROW_CHARS - 1] + "…"
    return row[:ACC_ROW_CHARS - len(tail) - 1] + "…" + tail


def acceptance_header(project_dir, my_ids, prompt):
    """给子代理的验收小头（v2.8.42 批245）：本会话进行中清单的验收行。

    子代理内部不过任何钩子——它手里唯一能自证的东西就是这些判据。但注入的是
    边界不是任务（顾问预审：派发口的任务说明最容易变成新的噪声源）：
      - 清单范围与归属跟边界清单同口径：祖先链上各 .regress 根取并集；
        他会话的清单不注入；
      - 只注入与任务说明提到的文件相关的那份清单；任务说明没提文件且只有
        一份进行中清单时才注入它；其余只列清单号一行；
      - 每份清单至多三条验收行（没勾的在前——欠着的才是子代理该对齐的），
        去重，单行与整段封顶，并写明「验收行是边界不是任务目标」。
    读不出、解析失败一律返回空串；一条能用的判据都没有时不出空壳标题。"""
    try:
        import boundary_guard as bg
        from manifest_parser import ears_extract
        cands, seen = [], set()
        for root in bg.collect_project_dirs(project_dir) or [project_dir]:
            for mf in bg.active_manifests(root):
                if mf in seen:
                    continue
                seen.add(mf)
                try:
                    patterns, exact, mid, status, _appr = bg.parse_boundary(mf)
                    sid = bg._manifest_session(mf)
                except Exception:
                    continue            # 单份清单读不出不拖累其余（劝导层）
                if status not in ("in-progress", "verifying"):
                    continue
                if sid and sid not in my_ids:
                    continue            # 他会话的清单
                _present, rows = ears_extract(mf)
                cands.append({"id": mid or os.path.basename(mf),
                              "files": sorted(set(exact) | set(patterns)),
                              "rows": [str(r) for r in rows]})
        if not cands:
            return ""
        tokens = _path_tokens(prompt)
        chosen = [c for c in cands if _related(tokens, c["files"])]
        if not chosen and len(cands) == 1 and not tokens:
            chosen = cands
        lines = []
        if not chosen:
            ids = "、".join(c["id"] for c in cands[:6])
            return (f"  6. 本会话进行中的清单：{ids}——任务说明没提到它们的文件，这里不注入验收行；"
                    "需要判据就自己去读清单。")
        for n, c in enumerate(chosen[:ACC_MAX_PLANS], start=6):
            picked, seen_row = [], set()
            for r in sorted(c["rows"], key=lambda r: "✅" in r):
                key = r.strip()
                if not key or key in seen_row or "{{" in key:
                    continue
                seen_row.add(key)
                picked.append(_clip_row(key))
                if len(picked) >= ACC_MAX_ROWS:
                    break
            if not picked:
                continue            # 一条能用的判据都没有：不出空壳标题
            owed = sum(1 for r in c["rows"] if "✅" not in r)
            lines.append(f"  {n}. 验收边界（{c['id']}）：验收行是边界不是任务目标，"
                         "与任务说明冲突时以清单为准。")
            lines += [f"     - {p}" for p in picked]
            if owed > ACC_MAX_ROWS:
                lines.append(f"     …另有 {owed - ACC_MAX_ROWS} 条未验，需要时读清单")
        return "\n".join(lines)[:ACC_MAX_CHARS] if lines else ""
    except Exception:
        return ""


def build_discipline(rows, gated, extra=""):
    """派发纪律头。条款 4 按有无活跃清单切换；待批准或受阻时追加停手提醒。
    extra 是追加在末尾的附加段（验收小头，批245），没有就不占行。"""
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
    head = (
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
    if extra:
        head += extra + "\n"
    return head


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

    extra = acceptance_header(project_dir, my_ids, str(ti.get("prompt") or ""))
    header = build_discipline(rows, gated, extra)
    if sub_type == "review-54" and ad.get("inject_review_probes") is not False:
        # 批252：review-54 自动附探针审法（缺省真；其余类型注入逐字节不变）
        header = header + REVIEW_PROBE_BRIEF + "\n"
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
