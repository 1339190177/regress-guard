#!/usr/bin/env python3
"""plan_approve — 清单状态转写器（v1.13 批准落产物 / v1.14 受阻一等状态）。

「以产物为中心」的缺口补齐：
  1. 批准事件只活在对话里 → 转写为清单 frontmatter 的 approved.{at,note}
     + 考古地层 plan_approved 化石（何时、附言、漂移、**批准时工作区脏文件快照**）。
  2. 人↔产物直通：人类可直接编辑清单填 approved.at 批准（不经过对话），
     边界守卫视同已批准；本脚本随后对齐 status（不覆盖人类的时间戳）。
  3. 受阻是一等状态（v1.14）：卡住别硬磨别绕过——四问落产物
     （阻塞在哪/已试什么/为什么不能安全继续/需要人类什么），
     边界守卫拦编辑直到解阻。受阻是合法的停止，不是失败。

用法：
  plan_approve.py <manifest.md> [--note "批准附言"]            # 批准：planning→in-progress
  plan_approve.py <manifest.md> --cancel [--note ...]          # 取消：planning→cancelled
  plan_approve.py <manifest.md> --block --reason R [--tried T] [--unsafe U] [--need N]
                                                                # 受阻：in-progress/verifying→blocked
  plan_approve.py <manifest.md> --unblock [--resolution ...]   # 解阻：blocked→in-progress
  plan_approve.py <manifest.md> --reopen --reason "审查返修…"   # 重开：done→in-progress（批251）

漂移检查（版本确定性）：清单创建时戳 base_head；批准时 HEAD 已变则警示
"计划基于 <sha>，其间已有 N 个新提交"——只警示不阻断，由人类定夺。
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import journal
from journal import journal_append, load_journal
from manifest_fields import frontmatter, field, block_value  # v1.20 单一来源
from manifest_parser import ears_extract, parse_frontmatter  # 批152 判据 / 批255 卡校验

# 行首（无缩进）的 status 行——脆弱点的缩进 status 不受影响
_STATUS_LINE = re.compile(r"^status:\s*\S+.*$", re.M)
# approved / blocked / provisional 块 + 其连续缩进行（删除后重建，避免局部修补出错）
_APPROVED_BLOCK = re.compile(r"^approved:\s*\n(?:[ \t]+.*\n?)*", re.M)
_BLOCKED_BLOCK = re.compile(r"^blocked:\s*\n(?:[ \t]+.*\n?)*", re.M)
_PROVISIONAL_BLOCK = re.compile(r"^provisional:\s*\n(?:[ \t]+.*\n?)*", re.M)
_REOPENED_BLOCK = re.compile(r"^reopened:\s*\n(?:[ \t]+.*\n?)*", re.M)
# 上一次收尾时门禁盖的验证戳（只认 frontmatter 顶层行）
_VERIFIED_STAMPS = re.compile(r"^(?:test_verified_by|test_result):[^\n]*\n", re.M)
_BLOCK_KEYS = ("reason", "tried", "unsafe_why", "need", "at")
_SESSION_LINE = re.compile(r"^session:\s*\S+.*$", re.M)


def _stamp_session(content, manifest_dir):
    """批准/临行/受阻时盖 session 戳（v1.34 会话作用域）。

    身份来源：会话中继（UserPromptSubmit 钩子每轮写的 last-writer-wins 文件）
    优先，本进程 env 兜底——Bash 工具进程通常无会话 env，靠中继；两会话同项目
    并发时可能错归属一拍（错向=自己的清单被当他人的，可见可修，顾问预审认可）。
    """
    try:
        from session_relay import read_relay, sid_from_env
        project_dir = journal._find_project_dir(manifest_dir) or manifest_dir
        sid = (read_relay(project_dir) or {}).get("sid") or sid_from_env()
    except Exception:
        sid = ""
    if not sid:
        return content
    if _SESSION_LINE.search(content):
        return _SESSION_LINE.sub(f"session: {sid}", content, count=1)
    return _STATUS_LINE.sub(lambda m: m.group(0) + f"\nsession: {sid}",
                            content, count=1)


def _revive_guard(path, mdir):
    """批210 复活闸：同边界内容（lease.input_hash）有取消先例的临行挡道。

    两日两标本（REGRESS-2026-208/209 同 hash 复活证伪批）——取消原因在
    journal plan_cancelled 与清单正文双在场而消费侧不读=消费侧纪律不可
    依赖，闸立在转写器（生产者侧）。同 hash=同边界内容钉，**不必然同
    计划**（input_hash 语义=边界文件内容聚合）——文案如实，证据（先例
    requirement 摘录）直接进 stderr。返回 [(id, 摘录), …]；算不出
    hash（无边界/异常）返回 []（闸是增强：基础设施故障不拦临行）。
    """
    try:
        from lease import input_hash as _ih
        ih = _ih(path)
    except Exception:
        return []
    if not ih:
        return []
    hits = []
    for f in sorted(glob.glob(os.path.join(mdir, "*.md"))):
        if os.path.abspath(f) == os.path.abspath(path):
            continue
        try:
            fm2 = frontmatter(_read(f))
            if fm2 is None or field(fm2, "status") != "cancelled":
                continue
            if block_value(fm2, "lease", "input_hash") == ih:
                hits.append((field(fm2, "id") or os.path.basename(f),
                             (field(fm2, "requirement") or "")[:60]))
        except Exception:
            continue
    return hits


def _stamp_lease(content, path):
    """盖任务租约戳（v1.109 批161）：holder 身份与 session 戳同源（中继优先
    env 兜底），域逻辑（TTL/钉算/过期/漂移）单一来源在 lib/lease.py。
    无身份不盖（错归属比无戳糟，与 _stamp_session 同策略）。"""
    try:
        from session_relay import read_relay, sid_from_env
        project_dir = journal._find_project_dir(os.path.dirname(path)) \
            or os.path.dirname(path)
        holder = (read_relay(project_dir) or {}).get("sid") or sid_from_env() or ""
    except Exception:
        holder = ""
    try:
        from lease import stamp as _lease_stamp
        return _lease_stamp(content, path, holder)
    except Exception:
        return content  # 租约是增强不是依赖


def _run_kw(fm):
    """run 锚（v2.0.0 批162 因果链）：清单 frontmatter run: 字段——自迭代
    run/哨兵派单时盖一行，转写事件即带 run_id；无 run 不带（零散任务语义）。"""
    r = field(fm, "run")
    return {"run_id": r} if r else {}


def _resolve_pending(mid):
    """P0-3 回流接线（评审批次一）：批准/取消/解阻 = 人类对该清单相关
    待决推送的事实裁决（useful）——自动 resolve 同 ref 的未决记录，
    闭环不再依赖人手工清账（旧记录无 ref 时按标题词边界唯一命中兜底）。
    best-effort：台账故障不影响转写主流程。"""
    if not mid:
        return 0
    try:
        from pending import resolve_by_ref
        return resolve_by_ref(mid)
    except Exception:
        return 0


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _git(manifest_dir, *args):
    try:
        out = subprocess.run(["git", "-C", str(manifest_dir), *args],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            return out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _drift_info(fm_text, manifest_dir):
    """计划基线 vs 当前 HEAD。返回 (可读描述, 附加入地层的字段)。

    P2#26 仓错配（评审活体：假警报 da7482b）：.regress 向上找 git 会撞到
    外层仓（工作区本身是 git 仓），拿别仓 HEAD 比对。清单 frontmatter 可选
    `repo:`（相对 .regress 父目录的路径）显式声明产物仓——显式优于聪明。"""
    base = field(fm_text, "base_head")
    if not base or "{{" in base:  # 模板占位符未填 = 无基线
        return "", {}
    repo = field(fm_text, "repo")
    if repo:  # repo: 相对 .regress 父目录（项目根）的产物仓路径
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(manifest_dir)))
        git_dir = os.path.join(project_root, repo)
    else:
        git_dir = manifest_dir
    cur = _git(git_dir, "rev-parse", "--short", "HEAD")
    if not cur or cur == base:
        return "", {}
    fields = {"base_head": base, "current_head": cur}
    n = _git(git_dir, "rev-list", "--count", f"{base}..HEAD")
    if n.isdigit():
        fields["commits_behind"] = int(n)
    cnt = fields.get("commits_behind", "?")
    return f"计划基于 {base}，当前 HEAD {cur}（其间 {cnt} 个新提交）", fields


def _apply(content, new_status, at, note):
    """重写 frontmatter：status 行 + approved 块。at=None 表示只改状态（取消）。

    P1#7：repl 走 lambda——re.sub 对普通替换串做转义处理，note 里的
    `C:\\docs` / `\\1` 会触发 re.error: bad escape（评审实测可清空清单）。"""
    content = _APPROVED_BLOCK.sub("", content)
    repl = f"status: {new_status}"
    if at is not None:
        repl += f'\napproved:\n  at: "{at}"\n  note: "{note}"'
    return _STATUS_LINE.sub(lambda _: repl, content, count=1)


def _set_blocked(content, fields):
    """status→blocked + blocked 四问块重建（approved 块不动）。

    四问文本来自 --reason/--tried/--unsafe/--need（用户输入）→ lambda 替换
    防转义炸（同 P1#7）。"""
    content = _BLOCKED_BLOCK.sub("", content)
    block = "blocked:"
    for k in _BLOCK_KEYS:
        block += f'\n  {k}: "{fields.get(k, "")}"'
    return _STATUS_LINE.sub(lambda _: f"status: blocked\n{block}", content, count=1)


def _append_resolved(content, resolved_at, resolution):
    """解阻：status→in-progress，blocked 块保留并追加 resolved_*（历史可见）。"""
    content = _STATUS_LINE.sub("status: in-progress", content, count=1)
    m = re.search(r"^blocked:\s*\n(?:[ \t]+.*\n?)*", content, re.M)
    if not m:
        return content
    block = m.group(0).rstrip("\n")
    block += f'\n  resolved_at: "{resolved_at}"\n  resolution: "{resolution}"'
    return content[:m.start()] + block + "\n" + content[m.end():]


def _set_reopened(content, at, reason):
    """重开（批251）：status→in-progress + reopened 块重建；清掉上一次收尾的验证戳。

    新改动还没有被验过，清单不能带着门禁盖过的旧戳回到进行中（history 按戳分桶）。
    多次返修只留最近一次的 reopened 块。reason 走 lambda 替换（同 P1#7）。"""
    parts = content.split("---", 2)
    if len(parts) == 3 and not parts[0].strip():
        parts[1] = _VERIFIED_STAMPS.sub("", parts[1])
        content = "---".join(parts)
    content = _REOPENED_BLOCK.sub("", content)
    block = f'reopened:\n  at: "{at}"\n  reason: "{reason}"'
    return _STATUS_LINE.sub(lambda _: f"status: in-progress\n{block}", content, count=1)


def _set_provisional(content, at, advisor):
    """临行（伪全自动）：status→in-progress + provisional 块。顾问有否决权无批准权——
    临行的执行授权来自人类事前预授权，顾问预审只是安全网。advisor 文本 lambda 替换（P1#7）。"""
    content = _PROVISIONAL_BLOCK.sub("", content)
    block = f'provisional:\n  at: "{at}"\n  advisor: "{advisor}"'
    return _STATUS_LINE.sub(lambda _: f"status: in-progress\n{block}", content, count=1)


def _dirty_files(manifest_dir, cap=20):
    """批准时刻的工作区原点：git status --short（思想二·基线冻结的补全）。

    以仓库根为基准（manifest 目录是子目录，相对路径会失真）。
    """
    root = _git(manifest_dir, "rev-parse", "--show-toplevel")
    if not root:
        return []
    out = _git(root, "status", "--short")
    if not out:
        return []
    return [ln.strip() for ln in out.splitlines() if ln.strip()][:cap]


def _already_journaled(kind, mid, manifest_dir):
    project_dir = journal._find_project_dir(manifest_dir)
    if not project_dir:
        return False
    for e in load_journal(project_dir):
        if e.get("kind") == kind and e.get("manifest_id") == mid:
            return True
    return False


ADVISOR_VERDICTS = ("no_objection", "objection", "unavailable")


def _advisor_verdict(mid, manifest_dir):
    """该清单最新一条预审化石的 verdict，归一成小写；没有化石返回空串。

    原样返回不在枚举里的值（自由文本）——调用方据此拒绝，并把原值说给调用者听。"""
    project_dir = journal._find_project_dir(manifest_dir)
    if not project_dir:
        return ""
    verdict = ""
    for e in load_journal(project_dir):
        if e.get("kind") == "plan_advisor_review" and e.get("manifest_id") == mid:
            verdict = str(e.get("verdict") or "").strip().lower()
    return verdict


# ── 批255（v2.8.52）：批准前验收卡校验（issue 9 B5）──────────────
# 触发条件全 AND，缺一跳过：tier M/L、非 quick、planned_changes 含非文档文件、
# created_at 不早于 plan_gate.since、config 有该键（没有键＝不开闸 fail-open）。
# 全部校验先于写盘——拒绝时清单与 journal 原样不动（批225 读先于写不变式同向）。
# --provisional 路径不做卡校验（临行授权来自人类预授权，卡是给正式批准的）。

_SIX_SLOTS = ("空态与首末条", "跨态残留", "并发与重复提交",
              "旧数据与旧调用方", "权限闸", "失败与中断")
_WHEN_LIMIT = 8  # 验收判据行上限（ears_extract 同族逻辑行合并口径，可否决默认④）


def _project_cfg(mdir):
    """项目 config.json（卡校验的 plan_gate.since 读点）；读不到＝空＝不开闸。"""
    try:
        with open(os.path.join(os.path.dirname(mdir), "config.json"),
                  encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _slot_cell_ok(cell):
    """六槽第三列合规：非空、无 {{ 占位、无 TODO；只写「不适用」须带理由。"""
    c = str(cell or "").strip()
    if not c or "{{" in c or c.upper() == "TODO":
        return False
    return c != "不适用"  # 「不适用，因为…」才算带理由


def _six_slot_table(text):
    """正文里的「边界六槽」节（##/### 均可）。返回 (节文本 or None, {槽名: 第三列})。"""
    m = re.search(r"^#{1,3} [^\n]*边界六槽.*?(?=^#{1,3} |\Z)", text, re.M | re.S)
    if not m:
        return None, {}
    sec = m.group(0)
    cells = {}
    for line in sec.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        row = [c.strip() for c in s.strip("|").split("|")]
        if len(row) < 3 or not row[0] or set(row[0]) <= {"-", ":", " "}:
            continue  # 分隔行/畸形行不进表
        cells[row[0]] = row[2]
    return sec, cells


def _when_rows(path):
    """验收标准节的 - When 逻辑行数（ears_extract 同族口径；节缺席=0）。"""
    try:
        present, rows = ears_extract(path)
    except Exception:
        return 0
    if not present:
        return 0
    return sum(1 for r in rows if str(r).strip().startswith("When"))


def _approval_card(path, fm, content, mdir):
    """批准前验收卡。返回 (problems, table_text)：problems 空=放行。

    table_text=六槽表原文（通过时随准入回执打印，方便贴批量确认卡）。
    触发条件不齐 → ([], "")。调用方约束：problems 非空时必须打印并 return 2，
    不得先做任何写盘。"""
    cfg = _project_cfg(mdir)
    pg = cfg.get("plan_gate")
    since = str((pg or {}).get("since") or "").strip() if isinstance(pg, dict) else ""
    if not since:
        return [], ""
    if (field(fm, "tier").strip().upper() or "M") not in ("M", "L"):
        return [], ""
    if field(fm, "mode").strip() == "quick":
        return [], ""
    created = field(fm, "created_at").strip()
    created_d = created[:10]
    # 缺失/占位符（{{DATE}}）/非日期＝旧单；同日视为「不早于」受闸（可否决默认⑥）
    if not re.match(r"^\d{4}-\d{2}-\d{2}", created_d) or created_d < since[:10]:
        return [], ""
    # planned_changes 含非文档文件才设卡（纯文档计划不设卡；口径与守卫豁免面一致）
    files = []
    try:
        data = parse_frontmatter(path) or {}
        for e in (data.get("planned_changes") or []):
            if isinstance(e, dict) and str(e.get("file") or "").strip():
                files.append(str(e["file"]).replace(os.sep, "/"))
    except Exception:
        files = []
    if files:
        try:
            from doc_only import load_settings as _ls, match_path as _mt
            _ls_mode, pats = _ls(cfg)
        except Exception:
            pats = ()
        if pats and all(_mt(f, pats) for f in files):
            return [], ""
    # ── 校验体（到此触发条件齐了）──
    problems = []
    sec, cells = _six_slot_table(content)
    if sec is None:
        problems.append("正文缺「边界六槽」节（## 或 ### 标题＋六行表格：空态与首末条/"
                        "跨态残留/并发与重复提交/旧数据与旧调用方/权限闸/失败与中断；"
                        "第三列写处理方式，不适用必须带理由）")
    else:
        for slot in _SIX_SLOTS:
            if slot not in cells:
                problems.append(f"「边界六槽」缺行：{slot}")
            elif not _slot_cell_ok(cells[slot]):
                problems.append(f"「边界六槽」{slot} 第三列不合规"
                                "（空/占位 {{…}}/TODO/只写「不适用」不带理由都不算）")
    n_when = _when_rows(path)
    just = field(fm, "split_justification").strip()
    just_ok = bool(just) and "{{" not in just and just.upper() != "TODO"
    if n_when > _WHEN_LIMIT and not just_ok:
        problems.append(f"验收标准 - When 判据 {n_when} 行，超过上限 {_WHEN_LIMIT}"
                        "——先拆单；确实不可再拆在 frontmatter 顶层加 "
                        'split_justification: "为何不可再拆"')
    table_text = ""
    if not problems and sec:
        table_text = "🧾 边界六槽（批准时随准入回执）：\n" + "\n".join(
            ln for ln in sec.splitlines() if ln.strip().startswith("|"))
    return problems, table_text


def _ears_display(manifest_path, tier):
    """批152 判据批准位：M/L 的 EARS 判据段（判据前置——随计划整体批准
    从未被单独过目的四对策残差兑现）。返回 (段文本, 判据行数)；S 档返回
    ("", None) 不参与。零判据时给 ⚠️ 裸奔警示（前置压力自然传导）。
    """
    tier = (tier or "").strip().upper()
    if tier not in ("M", "L"):
        return "", None
    present, rows = ears_extract(manifest_path)
    if not present or not rows:
        return ("📋 验收判据（单独过目——否决即回滚）：\n"
                "  ⚠️ 该计划无验收判据——批准前建议要求补齐"
                "（spec-first：判据先于实现）"), 0
    lines = [f"  · {r[:80]}" for r in rows[:5]]
    if len(rows) > 5:
        lines.append(f"  · … 共 {len(rows)} 条（前 5 条）")
    return ("📋 验收判据（单独过目——否决即回滚）：\n"
            + "\n".join(lines)), len(rows)


def _entry_report(path, mdir, fm, mid):
    """准入回执（v2.8.39 批242）：批准与临行都走这里，只报不拦。

    冷字段的通病是靠善意填写、没人读。ambiguities_resolved 的结构本来是对的
    （歧义点、AI 的选择、依据），只是没有任何东西去读它——人扫卡片时看不到 AI
    替自己做了哪些决定。这里给它一个读者。同一套门禁判据也在这里先报一遍：
    判据缺验命令、全貌三行缺行、开发边界为空，提交时才拦就晚了，活已经干完。

    「未记录」与「零自决」分开写（顾问预审）：键不在清单里是没记录，键在而
    列表为空才是确认过没有歧义——98% 为空的字段一律读成「没有歧义」，冷字段
    的病就被读数掩盖了。

    返回 (回执文本, 化石字段)。fm 是 frontmatter 的文本块（manifest_fields 口径）。"""
    from manifest_parser import ears_extract, parse_frontmatter
    lines, missing = [], []
    try:
        data = parse_frontmatter(path) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    # 一、AI 替人做的决定
    has_key = "ambiguities_resolved" in data
    amb = data.get("ambiguities_resolved")
    if not data:
        # 结构化解析整份失败：退到块解析器只看这一个键
        has_key = bool(block_value(fm, "ambiguities_resolved", "point"))
        amb = None
    amb_list = amb if isinstance(amb, list) else []
    unrecorded = not has_key
    if unrecorded:
        lines.append("AI 自决项：未记录（清单里没有 ambiguities_resolved——入口若检测到"
                     "模糊词，AI 替人做的选择没有被写下来）")
    elif amb_list:
        lines.append(f"AI 替你做的决定：{len(amb_list)} 条"
                     + ("（列前 5 条）" if len(amb_list) > 5 else ""))
        for a in amb_list[:5]:
            if isinstance(a, dict):
                lines.append(f"  · {a.get('point', '?')} → {a.get('ai_choice', '?')}"
                             f"（依据：{a.get('basis') or '未写'}）")
            else:
                lines.append(f"  · {str(a)[:80]}")
    else:
        lines.append("AI 自决项：零自决（清单写明没有歧义）")
    # 二、本项目的填写率——趋势比单次读数容易被感知
    try:
        from history import field_usage
        fu = field_usage(os.path.dirname(mdir))
        if fu and fu.get("manifests"):
            def _cov(key):
                row = fu["frontmatter"].get(key)
                return f"{row['filled'] / fu['manifests']:.0%}" if row else "0%"
            lines.append(f"本项目填写率：自决项 {_cov('ambiguities_resolved')} / "
                         f"假设 {_cov('assumptions')} / 脆弱点 {_cov('fragile_points')}"
                         f"（清单 {fu['manifests']} 份）")
    except Exception:
        pass
    # 三、缺件——与门禁同一套提取函数，只报不拦
    # 批246：YAML 语法错误先于一切缺件——清单写坏了，上面读到的字段都不可信。
    # 批245 的清单带着一处缩进错误走完了临行、实现、提交，直到门禁复验发现
    # 复验命令被截坏才暴露。装了 PyYAML 的机器提交时会拦，这里先点到。
    try:
        from manifest_parser import fallback_problems as _fb_problems
        from manifest_parser import yaml_error as _yaml_error
    except ImportError:      # 旧 lib：无从判定
        _yaml_error = _fb_problems = None
    _ye = _yaml_error(path) if _yaml_error is not None else ""
    if _ye:
        lines.append(f"⚠️ 清单不是合法 YAML——提交时会被拦，现在修：{_ye}")
        missing.append("yaml_invalid")
    elif _fb_problems is not None:
        _fp = _fb_problems(path)
        if _fp:
            lines.append("⚠️ 清单的这些行既不是键值也不是续行，手写解析没读到它们"
                         "（本机没装 PyYAML，判不了语法）："
                         + "、".join(f"第 {n} 行" for n, _t in _fp[:3]))
            missing.append("yaml_invalid")
    tier = (field(fm, "tier") or "").upper()
    if tier in ("M", "L"):
        present, rows = ears_extract(path)
        if not present:
            lines.append("⚠️ 没有「## 验收标准」节——提交时会被拦，现在补")
            missing.append("acceptance")
        else:
            no_verify = [r for r in rows if "（验：" not in r]
            if no_verify:
                lines.append(f"⚠️ {len(no_verify)} 条判据缺（验：命令）——提交时会被拦，现在补：")
                missing.append("acceptance")
                for r in no_verify[:3]:
                    lines.append("  · " + r[:70])
        scan = data.get("scan") if isinstance(data.get("scan"), dict) else {}
        lack = [k for k in ("entry", "test", "card") if not str(scan.get(k) or "").strip()]
        if lack:
            lines.append(f"⚠️ 全貌三行缺 {'、'.join(lack)}——提交时会被拦，现在补")
            missing.append("scan_missing")
    boundary = data.get("boundary") if isinstance(data.get("boundary"), dict) else {}
    if not (boundary.get("include") or []):
        lines.append("⚠️ 开发边界为空——边界守卫无物可守，任何文件都能改")
        missing.append("boundary_empty")
    # 四、地层规律按清单召回——召回结果是脆弱点的现成候选
    hits_n = 0
    try:
        from rules_ledger import match, query_from_manifest
        project_dir = journal._find_project_dir(mdir)
        hits = match(project_dir, query_from_manifest(path), top=3) if project_dir else []
        hits_n = len(hits)
        if hits:
            lines.append(f"地层规律命中 {hits_n} 条——建议逐条挂牌为脆弱点"
                         "（verify 用规律自带的检查）:")
            for h in hits:
                lines.append(f"  · {str(h.get('sig', ''))[:72]}（hits {h.get('hits', 0)}）")
    except Exception:
        hits_n = 0    # 账本缺失或损坏：回执照常输出其余部分
    return "\n".join(lines), {"manifest_id": mid, "decisions": len(amb_list),
                              "unrecorded": unrecorded, "missing": missing,
                              "rule_hits": hits_n}


def _emit_entry_report(path, mdir, fm, mid):
    """打印准入回执、落 entry_report 化石；返回回执文本。失败返回空串——回执是增强。"""
    try:
        report, fossil = _entry_report(path, mdir, fm, mid)
    except Exception:
        return ""
    if report:
        print(report)
    try:
        journal_append("entry_report", start_dir=mdir, **fossil, **_run_kw(fm))
    except Exception:
        pass
    return report


def _provisional_push_body(note, ears_block, report):
    """临行推送正文：备注、判据段、准入回执（最多前 8 行——自决项要与判据一起
    进否决窗，但推送不是终端）。"""
    body = "\n".join(x for x in ((note or "预授权任务临行"), ears_block,
                                 "\n".join(report.splitlines()[:8]) if report else "")
                     if x)
    return body.strip()


def main():
    ap = argparse.ArgumentParser(description="清单状态转写器（批准/取消/受阻/解阻）")
    ap.add_argument("manifest", help="清单路径 (.regress/manifests/*.md)")
    ap.add_argument("--note", default="", help="批准附言/取消原因")
    ap.add_argument("--cancel", action="store_true", help="取消计划（planning→cancelled）")
    ap.add_argument("--block", action="store_true",
                    help="标受阻（in-progress/verifying→blocked，四问落产物）")
    ap.add_argument("--reason", default="", help="受阻：阻塞在哪（具体命令/代码位置/环境）")
    ap.add_argument("--tried", default="", help="受阻：已尝试的方法")
    ap.add_argument("--unsafe", default="", help="受阻：为什么不能安全继续")
    ap.add_argument("--need", default="", help="受阻：需要人类提供什么（信息/权限/决策）")
    ap.add_argument("--unblock", action="store_true", help="解阻（blocked→in-progress）")
    ap.add_argument("--resolution", default="", help="解阻：阻塞如何被解除的")
    ap.add_argument("--reopen", action="store_true",
                    help="重开（done→in-progress：审查或合并后的返修；--reason 必填）")
    ap.add_argument("--provisional", action="store_true",
                    help="临行（预授权+顾问预审无异议：planning→in-progress，进入否决窗）")
    ap.add_argument("--force-revive", action="store_true",
                    help="批210 复活闸令牌：同边界内容有取消先例时仍临行"
                         "（journal 留痕 plan_revived；禁习惯性携带）")
    ap.add_argument("--advisor", default="",
                    help="顾问预审一句话结论（--provisional 必填；必须来自真实 consult，audit 可查）")
    args = ap.parse_args()

    if sum(bool(x) for x in (args.cancel, args.block, args.unblock, args.provisional,
                             args.reopen)) > 1:
        print("plan_approve: --cancel/--block/--unblock/--provisional/--reopen 一次只能一个",
              file=sys.stderr)
        return 2

    path = os.path.abspath(args.manifest)
    mdir = os.path.dirname(path)
    try:
        content = _read(path)
    except (IOError, OSError):
        print(f"plan_approve: 读不了清单 {path}", file=sys.stderr)
        return 2
    fm = frontmatter(content)
    if fm is None:
        print(f"plan_approve: {path} 无 frontmatter", file=sys.stderr)
        return 2

    mid = field(fm, "id") or os.path.basename(path)
    status = field(fm, "status")
    note = (args.note or "").replace('"', "'")
    now = datetime.now().isoformat(timespec="seconds")

    if args.block:
        if status not in ("in-progress", "verifying"):
            print(f"plan_approve: 只有进行中的任务能标受阻（当前 status={status}；"
                  f"planning 本身就是在等人类）", file=sys.stderr)
            return 1
        if not args.reason:
            print("plan_approve: --block 需要 --reason（阻塞在哪都说不清就不是受阻）",
                  file=sys.stderr)
            return 1
        fields = {
            "reason": args.reason.replace('"', "'"),
            "tried": args.tried.replace('"', "'"),
            "unsafe_why": args.unsafe.replace('"', "'"),
            "need": args.need.replace('"', "'"),
            "at": now,
        }
        new_content = _stamp_lease(  # v1.109 批161：受阻转写同盖租约（重盖=续租）
            _stamp_session(_set_blocked(content, fields), mdir), path)  # P1#7：先算后写
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        journal_append("task_blocked", start_dir=mdir, manifest_id=mid, **_run_kw(fm),
                       reason=fields["reason"], need=fields["need"],
                       tried=fields["tried"], unsafe_why=fields["unsafe_why"])
        # 人类介入通知（v1.30）：受阻即推送——need 在等一个不在屏幕前的人
        try:
            from notify import notify as _notify
            _notify(os.path.dirname(os.path.dirname(mdir)), "blocked",
                    f"🛑 受阻 {mid}", (fields["need"] or fields["reason"] or "")[:80])
        except Exception:
            pass
        print(f"🛑 已受阻：{mid} → blocked（边界守卫将拦编辑，直到解阻）")
        print(f"   阻塞：{fields['reason']}")
        if fields["need"]:
            print(f"   需要人类：{fields['need']}")
        print("   → 把 need 转达给人类；解阻后 plan_approve.py <清单> --unblock")
        return 0

    if args.provisional:
        if status != "planning":
            print(f"plan_approve: 只有待批准计划能临行（当前 status={status}）", file=sys.stderr)
            return 1
        if not args.advisor:
            print("plan_approve: --provisional 需要 --advisor（预审结论；顾问有一票否决权，"
                  "有方向性异议时严禁临行）", file=sys.stderr)
            return 1
        if not _already_journaled("plan_advisor_review", mid, mdir):
            print("plan_approve: 临行需要真实的顾问预审化石在场（plan_advisor_review）——"
                  "先跑 /regress-plan 步骤 5a：consult 后 journal.py . add "
                  "plan_advisor_review '{\"manifest_id\":\"..\",\"verdict\":\"..\",\"summary\":\"..\"}'"
                  "（防代笔：预审必须留下可审计的痕迹）", file=sys.stderr)
            return 1
        # v2.8.38 批241：临行只认枚举内的「无方向性异议」。此前只看化石在不在——
        # 136 条预审化石的 verdict 是自由文本，数不出否决了几次；一条写着异议的
        # 化石同样能放行临行。自由文本的旧化石不放行：重新预审一次的代价比临行一个
        # 有方向性异议的计划小得多。
        _v = _advisor_verdict(mid, mdir)
        if _v != "no_objection":
            _why = {
                "objection": "顾问有方向性异议——预授权任务也必须停下等人（顾问有一票否决权）",
                "unavailable": "顾问不可用——否决网不在场，临行不能替人放行；重试 consult 或等人类批准",
            }.get(_v, "verdict 不在枚举里（自由文本）——重新预审，verdict 只能是 "
                 "no_objection / objection / unavailable")
            print(f"plan_approve: 临行被拒——预审化石的 verdict 是「{_v or '（缺失）'}」。{_why}。",
                  file=sys.stderr)
            return 1
        # 批210 复活闸：同边界内容有取消先例→挡道（--force-revive 显式复活留痕）
        precedents = _revive_guard(path, mdir)
        if precedents and not args.force_revive:
            print("plan_approve: 复活闸——同边界内容有取消先例（input_hash 同，"
                  "不必然同计划）：", file=sys.stderr)
            for pid, req in precedents:
                print(f"  · {pid}: {req}", file=sys.stderr)
            print("  先读取消原因（journal plan_cancelled 与先例清单的假设失效"
                  "记录）再决定；确要复活用 --force-revive（复活将留痕 "
                  "plan_revived）", file=sys.stderr)
            return 1
        if precedents and args.force_revive:
            journal_append("plan_revived", start_dir=mdir, manifest_id=mid,
                           **_run_kw(fm),
                           precedents=[pid for pid, _ in precedents])
            print(f"⚠️ 复活闸放行（--force-revive）：{len(precedents)} 个同边界"
                  "取消先例已留痕 plan_revived", file=sys.stderr)
        new_content = _stamp_lease(  # v1.109 批161：临行转写同盖租约
            _stamp_session(_set_provisional(  # P1#7：先算后写
                content, now, args.advisor.replace('"', "'")), mdir), path)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        journal_append("provisional_start", start_dir=mdir, manifest_id=mid, **_run_kw(fm),
                       advisor=args.advisor[:400])
        # 批152：临行推送带 EARS 判据段（M/L）——异步否决窗复用，人未否决=默认前进
        ears_block, ears_n = _ears_display(path, field(fm, "tier"))
        if ears_block:
            print(ears_block)
        # v2.8.39 批242：准入回执——AI 替人做的决定、当场点名的缺件、规律命中；
        # 自决项随否决窗推送一起走，人扫卡片时看得见
        report = _emit_entry_report(path, mdir, fm, mid)
        try:
            from notify import notify as _notify
            _notify(os.path.dirname(os.path.dirname(mdir)), "chat",
                    f"🚀 临行 {mid}（否决窗内）",
                    _provisional_push_body(args.note, ears_block, report))
        except Exception:
            pass
        print(f"🚀 已临行：{mid} → in-progress（否决窗内，直到 done）")
        print(f"   预审：{args.advisor}")
        print("   · 执行授权来自人类的预授权，不来自顾问（顾问无批准权）")
        print("   · 人类否决 → plan_approve.py <清单> --cancel；给修改意见则完善计划重新预审")
        return 0

    if args.unblock:
        if status != "blocked":
            print(f"plan_approve: 无需解阻（当前 status={status}）", file=sys.stderr)
            return 1
        with open(path, "w", encoding="utf-8") as f:
            f.write(_append_resolved(content, now,
                                     (args.resolution or args.note).replace('"', "'")))
        journal_append("task_unblocked", start_dir=mdir, manifest_id=mid, **_run_kw(fm),
                       resolution=(args.resolution or args.note)[:400])
        print(f"✅ 已解阻：{mid} → in-progress（blocked 块保留 resolved 记录）")
        n = _resolve_pending(mid)
        if n:
            print(f"🔄 已自动回流 {n} 条待决（blocked 推送的裁决=阻塞已解除）")
        return 0

    if args.reopen:
        # 批251：done 之后返修的机器位。此前只能手翻 status——真仓 T 为此开过窗
        # （「把已 done 的清单翻回 in-progress 以走正常提交门禁」）。重盖 session 与
        # 租约：边界归重开的会话，原会话（若还活着）从此视同他会话。
        if status not in ("done", "completed"):
            print(f"plan_approve: 只有已完成的任务能重开（当前 status={status}；"
                  f"进行中无需重开，已取消的清单另立新单）", file=sys.stderr)
            return 1
        if not args.reason:
            print("plan_approve: --reopen 需要 --reason（为什么返修——写不清就还不是返修）",
                  file=sys.stderr)
            return 1
        new_content = _stamp_lease(  # 重开同盖租约：边界重新有主
            _stamp_session(_set_reopened(  # P1#7：先算后写
                content, now, args.reason.replace('"', "'")), mdir), path)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        journal_append("task_reopened", start_dir=mdir, manifest_id=mid, **_run_kw(fm),
                       reason=args.reason[:400])
        print(f"↩️ 已重开：{mid} → in-progress（边界随之恢复，归本会话）")
        print(f"   返修原因：{args.reason}")
        print("   → 返修完成后 /regress-finish 收尾；提交照常过门禁，门禁重新盖章")
        return 0

    if args.cancel:
        # 只有待批准或临行中（否决窗内）的计划可取消——正式批准/受阻的任务不许一销了之
        cancellable = status == "planning" or (
            status in ("in-progress", "verifying") and block_value(fm, "provisional", "at"))
        if not cancellable:
            print(f"plan_approve: 无需取消（当前 status={status}；"
                  f"只有待批准或临行中的计划可取消，正式任务走受阻/完成）", file=sys.stderr)
            return 1
        new_content = _apply(content, "cancelled", None, None)  # P1#7：先算后写
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        if _already_journaled("plan_cancelled", mid, mdir):
            print(f"🗑️ 已取消：{mid} → cancelled（地层已有此事件，不重复埋）")
        else:
            journal_append("plan_cancelled", start_dir=mdir, manifest_id=mid, note=note, **_run_kw(fm))
            print(f"🗑️ 已取消：{mid} → cancelled（归档不实施，已入考古地层）")
        n = _resolve_pending(mid)
        if n:
            print(f"🔄 已自动回流 {n} 条待决（否决也是裁决）")
        return 0

    if status != "planning":
        print(f"plan_approve: 无需批准（当前 status={status}）", file=sys.stderr)
        return 1

    # 批255：批准前验收卡校验——在任何写盘之前完成（拒绝时清单与 journal
    # 原样不动）；--provisional 路径不经过这里。
    _card_problems, _card_table = _approval_card(path, fm, content, mdir)
    if _card_problems:
        print("plan_approve: 验收卡未过，拒绝批准（清单与 journal 原样未动）：",
              file=sys.stderr)
        for _cp in _card_problems:
            print(f"  · {_cp}", file=sys.stderr)
        return 2

    drift, dfields = _drift_info(fm, mdir)
    human_at = block_value(fm, "approved", "at")  # 人类产物直通的时间戳——保留，不覆盖
    at = human_at or datetime.now().isoformat(timespec="seconds")
    if not note:
        note = "产物直通（人类直接编辑 approved.at）" if human_at else "对话批准转写"
    # 批225（issue#8）：journal 读取前置于清单写盘——读先于写不变式。
    # 病例：旧序在写盘后读 journal，journal 遇非法字节崩 → 清单已转
    # in-progress 而 plan_approved 事件未落 → 重跑因 status≠planning
    # 报「无需批准」=批准记录永久缺失（崩锁）。
    already = _already_journaled("plan_approved", mid, mdir)
    dirty = _dirty_files(mdir)  # 批准时刻的工作区原点（思想二·基线冻结）

    new_content = _stamp_lease(  # v1.109 批161：批准转写同盖租约（holder=本会话）
        _stamp_session(_apply(content, "in-progress", at, note), mdir), path)  # P1#7：先算后写
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_content)

    already_post = _already_journaled("plan_approved", mid, mdir)
    already = already or already_post  # 双检：读前置防半途崩，写后复检防窗口竞态
    ears_block, ears_n = _ears_display(path, field(fm, "tier"))
    if not already:
        journal_append("plan_approved", start_dir=mdir, manifest_id=mid, **_run_kw(fm),
                       approved_at=at, note=note, drift=drift or "none",
                       dirty_count=len(dirty), dirty_files=dirty,
                       ears_n=ears_n if ears_n is not None else "",
                       **dfields)
    # 批152：批准回执带 EARS 判据段（M/L）——判据前置的轻量机器位
    if ears_block:
        print(ears_block)
    # 批255：六槽表随准入回执一起打印（批准时过目，方便贴批量确认卡）
    if _card_table:
        print(_card_table)
    # 批242：准入回执——同一套门禁判据，从提交时前移到批准时（只报不拦）
    report = _emit_entry_report(path, mdir, fm, mid)
    try:
        from notify import notify as _notify2
        _notify2(os.path.dirname(os.path.dirname(mdir)), "chat",
                 f"📋 已批准 {mid}",
                 ((note or "") + "\n" + ears_block
                  + ("\n" + report if report else "")).strip()[:900])
    except Exception:
        pass
    print(f"✅ 已批准：{mid} → in-progress（approved.at={at}）")
    n = _resolve_pending(mid)
    if n:
        print(f"🔄 已自动回流 {n} 条待决（plan_approval 推送的裁决=已批准）")
    if dirty:
        print(f"📸 基线快照：{len(dirty)} 个未提交脏文件已入地层（此为工作区原点，"
              f"后续新脏文件对照此原点识别）")
        for d in dirty[:3]:
            print(f"   {d}")
        if len(dirty) > 3:
            print(f"   … 共 {len(dirty)} 个")
    if drift:
        print(f"⚠️ 计划漂移：{drift}")
        print("   计划基于的文件可能已变——把差异报告给人类确认后再继续实施")
    print("📜 已入考古地层（plan_approved）" if not already
          else "📜 地层已有此事件，不重复埋")
    return 0


if __name__ == "__main__":
    sys.exit(main())
