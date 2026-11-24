#!/usr/bin/env python3
"""解析和更新 .regress/ 回归清单的 YAML frontmatter。

优先使用 PyYAML（鲁棒），fallback 到手写解析器（零依赖）。
"""
import sys
import os
import re
import json
import glob

# ─── 尝试加载 PyYAML ──────────────────────────────────
try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False


def parse_frontmatter(filepath):
    """解析 Markdown 文件的 YAML frontmatter，返回 dict。

    fail-safe 语义（评审批次一 P0-1b）：
    - 读文件 errors="replace"——非 UTF-8 清单不再让 UnicodeDecodeError 穿透
      到门禁主流程翻成 exit 1（放行）；替换字符解析出的假 status 不在活跃
      词表里，走"无活跃清单"路径，由门禁顶层兜底与调用方校验把关
    - 手写 fallback 的结果若连 id 和 status 都没有，视同解析失败返回 None
      ——坏 YAML 清单必须交阻断（pre_commit_guard 的 None 分支），
      不能静默混成"无活跃清单"放行（2026-09-08 评审 P0 活体路径）
    - 批246：PyYAML 报错而兜底还读得到字段时，结果照给（已收尾的旧清单里
      有 8 份本身就不是合法 YAML，别的读者要用），错误经 yaml_error 留下
      ——门禁对活跃清单据此拦，准入回执据此点名。此前这一步是静默的。
    """
    apath = os.path.abspath(filepath)
    state = _PARSE_STATE[apath] = {"yaml_error": "", "problems": []}
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except (IOError, OSError):
        return None

    fm_match = re.match(r"^---\s*\n(.*?)\n---", content, re.DOTALL)
    if not fm_match:
        # 容错：有开头 --- 但没结尾 ---（用户忘加闭合标记）
        # 尝试取 --- 后到文件尾的全部内容当 YAML
        loose_match = re.match(r"^---\s*\n(.+)", content, re.DOTALL)
        if not loose_match:
            return None
        yaml_text = loose_match.group(1)
    else:
        yaml_text = fm_match.group(1)

    if HAS_YAML:
        try:
            data = yaml.safe_load(yaml_text)
            if isinstance(data, dict):
                return data
            if data is not None:  # YAML 顶层是列表/标量 = 坏清单
                state["yaml_error"] = ("frontmatter 顶层不是键值表（PyYAML 读成 "
                                       f"{type(data).__name__}）")
                return None
        except yaml.YAMLError as e:
            state["yaml_error"] = _yaml_error_text(e)  # 记下原话，退到手写

    problems = []
    fallback = _parse_fallback(yaml_text, problems=problems)
    state["problems"] = [(n + 1, t.strip()) for n, t in problems]  # 文件行号
    if not fallback.get("id") and not fallback.get("status"):
        return None  # 手写解析也拿不到任何字段 → 解析失败，交阻断
    return fallback


# ─── 解析问题留痕（批246）────────────────────────────────────────
# PyYAML 报错后这里原本静默退到手写兜底——清单写坏了没人知道，兜底还可能把
# 折行的值读错（批245 的复验命令被截成引号不配对，提交被门禁拦下才发现）。
_PARSE_STATE: dict = {}   # 绝对路径 → {"yaml_error": 带文件行列的一句话, "problems": [(行号, 原文)]}


def _state(filepath):
    """这个文件的解析状态；还没解析过就解析一次。文件读不到时状态为空。"""
    apath = os.path.abspath(filepath)
    if apath not in _PARSE_STATE:
        parse_frontmatter(filepath)
    return _PARSE_STATE.get(apath) or {"yaml_error": "", "problems": []}


def yaml_error(filepath):
    """frontmatter 的 YAML 语法错误（PyYAML 原话，文件行列）。没错、或本机没装
    PyYAML 而无从判定时返回空串。"""
    return _state(filepath)["yaml_error"]


def fallback_problems(filepath):
    """手写兜底归类不了的行 [(文件行号, 原文)]——兜底没读到这些行。"""
    return list(_state(filepath)["problems"])


def _yaml_error_text(e):
    """PyYAML 异常 → 一句带文件行列的话。frontmatter 在文件里从第 2 行起
    （第 1 行是开头的 ---），所以行号加一。报的是出问题的那一行（起点），
    不是解析器读到哪儿才发现不对（往往是下一行）。"""
    def at(m):
        return f"第 {m.line + 2} 行第 {m.column + 1} 列" if m is not None else ""

    ctx_mark, mark = (getattr(e, "context_mark", None),
                      getattr(e, "problem_mark", None))
    start, end = at(ctx_mark), at(mark)
    same = (ctx_mark is None or mark is None
            or (ctx_mark.line, ctx_mark.column) == (mark.line, mark.column))
    if same:
        where = end or start or "位置未知"
    else:
        where = f"{start} 起（读到 {end}）"
    ctx = str(getattr(e, "context", "") or "")
    prob = str(getattr(e, "problem", "") or e)
    return f"{where}：{ctx + '——' if ctx else ''}{prob}"


def read_frontmatter(filepath, line_cap=200):
    """只读文件的 frontmatter（到闭合 --- 为止），返回文本。

    长寿扫描（v1.23.2）：done 清单逐年堆积后，守卫/反思钩子每次触发仍只付
    O(frontmatter) 而非 O(整文件)；同时天然只搜 frontmatter，正文中引用
    状态词（如报错自救表里写着 status: in-progress）不会让 done 清单诈尸回
    active——旧实现 ACTIVE_STATUS_RE.search(全文) 两头都吃亏。
    无闭合 --- 的容错文件读到 line_cap 行为止（与 parse_frontmatter 的容错语义对齐）。
    """
    out = []
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                out.append(line)
                if i > 0 and line.strip() == "---":
                    break
                if i >= line_cap:
                    break
    except (IOError, OSError):
        return ""
    return "".join(out)


def update_frontmatter(filepath, updates):
    """更新清单的 frontmatter 字段（保留正文不变，加文件锁防并发竞争）。

    Args:
        filepath: 清单文件路径
        updates: dict，要更新/新增的字段
    """
    from filelock import file_lock

    try:
        with file_lock(filepath):
            return _do_update_frontmatter(filepath, updates)
    except Exception:
        # 锁失败时仍尝试写入（降级，不阻断主流程）
        return _do_update_frontmatter(filepath, updates)


def _do_update_frontmatter(filepath, updates):
    """update_frontmatter 的实际实现（无锁）。"""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
    except (IOError, OSError):
        return False

    fm_match = re.match(r"^(---\s*\n)(.*?)(\n---)", content, re.DOTALL)
    if not fm_match:
        return False

    yaml_text = fm_match.group(2)
    body = content[fm_match.end():]

    # 解析现有数据
    if HAS_YAML:
        try:
            data = yaml.safe_load(yaml_text) or {}
        except yaml.YAMLError:
            data = _parse_fallback(yaml_text) or {}
    else:
        data = _parse_fallback(yaml_text) or {}

    # 合并更新
    data.update(updates)

    # 序列化回 YAML
    if HAS_YAML:
        new_yaml = yaml.dump(data, default_flow_style=False, allow_unicode=True, sort_keys=False)
    else:
        new_yaml = _dump_fallback(data)

    new_content = f"---\n{new_yaml}---{body}"
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(new_content)
    return True


def find_active_manifest(regress_dir):
    """找到最新的活跃清单。

    语义反转：只有明确的"活跃" status 才算活跃（本框架自己写的词），
    其余任何词（done/completed/analysis-done/AI自造词）都视为非活跃。
    原因：status 是开放词表，AI 会自造词（如 analysis-done），
    封闭终态表会把自造词误判为活跃 → 误卡提交。
    """
    manifests_dir = os.path.join(regress_dir, "manifests")
    files = sorted(glob.glob(os.path.join(manifests_dir, "*.md")), reverse=True)
    active_statuses = ("planning", "in-progress", "verifying", "blocked")
    for f in files:
        data = parse_frontmatter(f)
        if data and data.get("status") in active_statuses:
            return f
    return None


def get_all_changed_files(manifest_path):
    """提取所有改动文件（planned + actual）。"""
    data = parse_frontmatter(manifest_path)
    if not data:
        return []
    files = []
    for key in ("planned_changes", "actual_changes"):
        for change in data.get(key, []) or []:
            if isinstance(change, dict) and change.get("file"):
                files.append(change["file"])
    return files


def get_manifest_status(manifest_path):
    data = parse_frontmatter(manifest_path)
    return data.get("status") if data else None


def get_fragile_points(manifest_path):
    """提取脆弱点条目（公理一：脆弱性前置挂牌）。

    每条: {id, kind, description, verify, status}
    status 语义（封闭词表）：
      open    = 已识别但既没锁死也没挂牌 → 禁止提交（pre_commit_guard 拦）
      locked  = verify 命令通过，已锁死
      flagged = 显式带病挂牌（写明知悉原因）
    未列出的脆弱点 = 真正的未知风险（/regress-plan 负责穷举）。
    """
    data = parse_frontmatter(manifest_path)
    if not data:
        return []
    return [fp for fp in (data.get("fragile_points") or []) if isinstance(fp, dict)]


def ears_extract(manifest_path):
    """提取验收标准节的判据行（批152 判据批准位：只提取不判勾）。

    返回 (present, rows)：present=「## 验收标准」节在场；rows=合并后的
    判据逻辑行列表（两行式「判据+缩进（验：…）」拼回一行——与门禁
    _acceptance_state 同族规则，供批准推送凸显给人；勾选判定是门禁
    私有事，此处原样给出）。解析永不抛错（读不到=absent）。
    """
    try:
        text = open(manifest_path, encoding="utf-8").read()
    except Exception:
        return False, []
    m = re.search(r"^## 验收标准.*?(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return False, []
    logical, rows = [], []
    for line in m.group(0).splitlines():
        s = line.strip()
        if s.startswith("|"):
            if logical:
                rows.append(" ".join(logical))
                logical = []
            rows.append(s)
        elif s.startswith("- "):
            if logical:
                rows.append(" ".join(logical))
            logical = [s]
        elif logical and s and not s.startswith(">") and not s.startswith("#"):
            logical.append(s)
        elif logical:
            rows.append(" ".join(logical))
            logical = []
    if logical:
        rows.append(" ".join(logical))
    out = []
    for s in rows:
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2 or cells[0] in ("#", "—") or set(cells[0]) <= {"-", "#", ":", " "}:
                continue
            out.append(s)
        elif "When" in s or "（验" in s or "则" in s:
            out.append(s.strip("- "))
    return True, out


# ─── 手写 fallback 解析器 ─────────────────────────────

def _parse_fallback(yaml_text, problems=None):
    """零依赖的 YAML frontmatter 解析（处理我们定义的有限结构）。

    126（清洁环境矩阵三捕获）：与 PyYAML 行为对齐的三处补齐——
    ① 行内注释剥离（值首 # / 空白#  / 引号外）
    ② 键行尾注释（"fragile_points:  # 注释"曾让注释成值）
    ③ 空值键的嵌套映射（"scan:" + 缩进 "card: x" 曾被压平到顶层——
      PyYAML 给 dict，fallback 给 []）。首个子行定型："- " → 列表，
      缩进 k:v → 映射；深层嵌套不支持（我们语法一层）。
    批246：先并回纯量的折行再逐行看（_fold_plain_scalars）；归类不了的行
    （既不是键值、列表项，也不是续行）经 problems 报出——此前整行悄悄消失。
    """
    result = {}
    current_list_key = None
    current_list_item = None
    current_map_key = None
    current_inner = None  # (map_key, inner_key)：映射内嵌列表态（boundary.include 等）

    def flush_item():
        nonlocal current_list_item
        if current_list_item is None:
            return
        if current_inner:
            outer, inner = current_inner
            if not isinstance(result.get(outer), dict):
                result[outer] = {}
            result[outer].setdefault(inner, []).append(current_list_item)
        elif current_list_key is not None:
            tgt = result.get(current_list_key)
            if isinstance(tgt, list):
                tgt.append(current_list_item)
        current_list_item = None

    for lineno, line in _fold_plain_scalars(yaml_text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if stripped.startswith("- "):
            item_body = stripped[2:]
            current_map_key = None  # 列表语境接管
            if item_body.startswith("{") and item_body.endswith("}"):
                # 批246：流式映射「{id: F1, file: "x"}」——此前按第一个冒号切，
                # 读成键名带半截的垃圾，声明文件全丢
                flush_item()
                current_list_item = _parse_flow_map(item_body)
            else:
                # 键后须是「冒号加空白」：「- F3 test_x.py:1992 补 encoding」是纯量
                # 不是键值（批246：此前见到冒号就切）
                # 整个是带引号的纯量时不切（批248：回写会给含「冒号加空白」的纯量加引号）
                quoted = (item_body[:1] in "\"'"
                          and _closing_quote(item_body) == len(item_body) - 1)
                kv = None if quoted else _split_key(item_body)
                if kv:
                    flush_item()
                    key = kv[0].strip("\"'")
                    val = _unquote(kv[1].strip())
                    current_list_item = {}
                    if val:
                        current_list_item[key] = (
                            _parse_list(val) if key == "tests_required" else _parse_scalar(val)
                        )
                else:
                    if current_inner or current_list_key is not None:
                        flush_item()
                        if current_inner:
                            outer, inner = current_inner
                            result[outer].setdefault(inner, []).append(
                                _parse_scalar(item_body))
                        else:
                            tgt = result.get(current_list_key)
                            if isinstance(tgt, list):
                                tgt.append(_parse_scalar(item_body))
            continue

        if current_list_item is not None and line.startswith(" ") and ":" in stripped:
            key, _, val = stripped.partition(":")
            key = key.strip()
            val = val.strip()
            if key == "tests_required":
                current_list_item[key] = _parse_list(val)
            elif val:
                current_list_item[key] = _parse_scalar(val)
            continue

        # ③ 嵌套映射：空值键后跟缩进 k:v（且不在列表项内）→ 子键归映射；
        #    子键也空值 = 映射内嵌列表头（boundary.include: - 项）
        if (current_map_key is not None and current_list_item is None
                and line.startswith(" ") and ":" in stripped
                and not stripped.startswith("-")):
            k, _, v = stripped.partition(":")
            k = k.strip()
            v = _strip_comment(v.strip())
            if not isinstance(result.get(current_map_key), dict):
                result[current_map_key] = {}
            if v:
                result[current_map_key][k] = _parse_scalar(v)
                current_inner = None
            else:
                result[current_map_key][k] = []
                current_inner = (current_map_key, k)
            continue

        if ":" in stripped and not stripped.startswith("-"):
            flush_item()
            key, _, val = stripped.partition(":")
            key = key.strip()
            # 126：键行尾注释先剥（"fragile_points:  # 注释"曾让注释成值、
            # 列表模式失建立——清洁环境矩阵第二捕获）
            val = _strip_comment(val.strip())
            current_map_key = None
            current_inner = None
            if val == "":
                result[key] = []
                current_list_key = key
                current_map_key = key  # 列表或映射，首个子行定型
                current_list_item = None
            elif val == "[]":
                result[key] = []
                current_list_key = None
            else:
                result[key] = _parse_scalar(val)
                current_list_key = None
        elif problems is not None:
            problems.append((lineno, line))    # 兜底不认得这一行：报出去，不吞

    flush_item()
    return result


# 块标量的指示符：兜底不支持，不当作纯量的开头（内容行会作为归类不了的行报出）
_BLOCK_SCALARS = ("|", "|-", "|+", ">", ">-", ">+")


def _split_key(st):
    """按键后第一个「冒号加空白或行尾」切成 (键, 值)；切不开返回 None。"""
    m = re.search(r":(?:\s|$)", st)
    if not m or not st[:m.start()].strip():
        return None
    return st[:m.start()].strip(), st[m.end():].strip()


def _plain_scalar_key_indent(line, indent):
    """这一行以非空纯量结尾时，返回续行必须比它更深的那个缩进列；否则 None。
    列表项「- 键: 值」的键在短横之后那一列——与它同缩进的是兄弟字段，不是
    续行；列表项本身就是纯量时（「- 一段话」折行），续行只需比短横深。"""
    body = line[indent:]
    m = re.match(r"-\s+", body)
    if m:
        col = indent + m.end()
        rest = line[col:].strip()
        kv = _split_key(rest)
        if kv is None:
            return indent if rest else None
        return col if _is_plain_value(kv[1]) else None
    kv = _split_key(line.strip())
    if not kv:
        return None
    return indent if _is_plain_value(kv[1]) else None


def _is_plain_value(val):
    """值的实体非空且不是块标量指示符（行尾注释不算值——否则「scan:  # 注释」
    后面的子键会被当成续行并进去）。"""
    val = _strip_comment(val)
    return bool(val) and val.rstrip("0123456789") not in _BLOCK_SCALARS


def _fold_plain_scalars(yaml_text):
    """逐行产出 (行号, 逻辑行)：纯量的折行并回它所属的那一行，换行并成一个
    空格（YAML 的折行规则）；块标量（| 与 >）的内容行并成一个带引号的值。

    续行=比它所属的键缩进得更深的下一行，且上一行以非空纯量结尾（键值行，
    或本身就是纯量的列表项）。批246：兜底逐行看键值，续行既不是键值也不是
    列表项，此前整行被丢——折行的复验命令只剩前半截。空行与注释行结束纯量。"""
    out, key_indent, block = [], None, None
    for lineno, line in enumerate(yaml_text.split("\n"), 1):
        indent = len(line) - len(line.lstrip(" "))
        if block is not None:
            if not line.strip() or indent > block["indent"]:
                block["lines"].append(line)
                continue
            _close_block(out, block)       # 块到此为止；这一行按常规处理
            block = None
        st = line.strip()
        if not st or st.startswith("#"):
            out.append((lineno, line))
            key_indent = None
            continue
        if key_indent is not None and indent > key_indent:
            prev_no, prev = out[-1]
            out[-1] = (prev_no, prev.rstrip() + " " + st)
            continue
        out.append((lineno, line))
        kv = _split_key(st)
        indicator = (_strip_comment(kv[1]).rstrip("0123456789")
                     if kv else "")
        if indicator in _BLOCK_SCALARS:
            block = {"indent": indent, "lines": [], "fold": indicator}
            key_indent = None
            continue
        key_indent = _plain_scalar_key_indent(line, indent)
    if block is not None:
        _close_block(out, block)
    return out


def _close_block(out, block):
    """块标量收尾：内容行并成一个值，替换掉占位的那一行「键: |」。
    | 保留换行、> 行间并成空格；不带 - 的结尾带一个换行。块内的空行按
    折叠并成空格——与 PyYAML 的「空行是换行」不一致，是已知的子集。"""
    lines = list(block["lines"])
    while lines and not lines[-1].strip():
        lines.pop()
    body_indent = min((len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip()),
                      default=0)
    texts = [(ln[body_indent:] if ln.strip() else "") for ln in lines]
    if ">" in block["fold"]:
        text = " ".join(t for t in texts if t)
    else:
        text = "\n".join(texts)
    if not block["fold"].endswith("-") and text:
        text += "\n"
    if '"' not in text:
        quoted = '"' + text + '"'
    else:
        quoted = "'" + text.replace("'", "''") + "'"
    lineno, line = out[-1]
    out[-1] = (lineno, line[:len(line) - len(line.lstrip(" "))]
               + _split_key(line.strip())[0] + ": " + quoted)


def _dump_fallback(data):
    """把手写解析的 dict 序列化回 YAML：块风格，形态对齐 PyYAML 的缺省写法
    （列表项的短横与键同缩进，映射内缩进两格）。

    批248：旧写法有两处硬伤——所有字符串都加双引号且不转义（值里带一个双引号
    就写出非法 YAML：211 份真实清单里 66 份回写后 PyYAML 读不回去），嵌套的
    映射被写成 Python 的 repr。门禁在零依赖机器上给清单盖章走的就是这里。"""
    lines = []
    for key, val in data.items():
        _dump_entry(lines, key, val, 0)
    return "\n".join(lines) + "\n" if lines else ""


def _dump_entry(lines, key, val, indent, dash=False, in_item=False):
    """写一个「键: 值」。indent 是这个键所在的列；dash=True 表示这一行是列表项的
    第一个键（「- 键: 值」，短横在键的左边两格，后面的兄弟键与它同列）。值是非空的
    集合时另起一行往下写。空集合显式写——块风格表示不了它们。"""
    prefix = " " * (indent - 2 if dash else indent) + ("- " if dash else "")
    ktext = _fmt_scalar(key)
    if in_item and isinstance(val, (dict, list)):
        # 列表项里的键下再挂集合：写行内形态。读的一侧不认「列表项里的键下再
        # 挂块列表」这种缩进变体，行内形态它认——回写必须自己读得回来
        inner = (", ".join(f"{_fmt_scalar(k)}: {_fmt_scalar(v)}" for k, v in val.items())
                 if isinstance(val, dict) else ", ".join(_fmt_scalar(x) for x in val))
        brace = "{}" if isinstance(val, dict) else "[]"
        lines.append(f"{prefix}{ktext}: {brace[0]}{inner}{brace[1]}")
    elif isinstance(val, dict) and val:
        lines.append(f"{prefix}{ktext}:")
        for kk, vv in val.items():
            _dump_entry(lines, kk, vv, indent + 2)
    elif isinstance(val, list) and val:
        lines.append(f"{prefix}{ktext}:")
        _dump_items(lines, val, indent)
    elif isinstance(val, dict):
        lines.append(f"{prefix}{ktext}: {{}}")
    elif isinstance(val, list):
        lines.append(f"{prefix}{ktext}: []")
    else:
        lines.append(f"{prefix}{ktext}: {_fmt_scalar(val)}")


def _dump_items(lines, items, indent):
    """列表项：纯量「- 值」；映射「- 首键: 值」加缩进两格的其余键。"""
    pad = " " * indent
    for item in items:
        if isinstance(item, dict) and item:
            for n, (kk, vv) in enumerate(item.items()):
                _dump_entry(lines, kk, vv, indent + 2, dash=(n == 0), in_item=True)
        elif isinstance(item, list) and item:
            lines.append(f"{pad}-")
            _dump_items(lines, item, indent + 2)
        else:
            lines.append(f"{pad}- {_fmt_scalar(item)}")


# 不能作为裸标量首字符的指示符。短横、问号、冒号后面紧跟非空白时 YAML 允许裸写，
# 这里一律加引号——多一对引号只影响 diff，读成另一种结构才是错
_INDICATOR_FIRST = "-?:,[]{}#&*!|>'\"%@`"
_YAML_WORDS = ("true", "false", "null", "~", "yes", "no", "on", "off")
_SEXAGESIMAL = re.compile(r"^[-+]?[0-9][0-9_]*(:[0-5]?[0-9])+$")
_DATE_LIKE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}([Tt ]\d{1,2}:\d{2}:\d{2}(\.\d*)?"
                        r"([ ]*(Z|[-+]\d{1,2}(:\d{2})?))?)?$")


def _looks_numeric(s):
    """PyYAML 会把它读成数字的写法：十进制与 0x、0b、0o、带下划线、科学记数、
    inf 与 nan、YAML 1.1 的六十进制（「1:2:3」）。"""
    if _SEXAGESIMAL.match(s):
        return True
    try:
        int(s, 0)
        return True
    except ValueError:
        pass
    try:
        float(s)
        return True
    except ValueError:
        return False


def _is_plain_safe(s):
    """这个字符串不带引号写出去、读回来还是它自己吗。拿不准一律 False
    （顾问预审）：判定以 PyYAML 为裁判，见 test_plain_safety_oracle_over_edges。"""
    if not s or s != s.strip():
        return False
    if s[0] in _INDICATOR_FIRST or s[-1] in ":,[]{}":
        return False
    if ": " in s or " #" in s:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        return False
    return not (s.lower() in _YAML_WORDS or _looks_numeric(s) or _DATE_LIKE.match(s))


def _fmt_scalar(val):
    """一个标量的 YAML 写法：能安全裸写的裸写；否则单引号（里面的 ' 写成 ''）；
    含控制字符时双引号转义（读的一侧 _unescape_double 对称）。"""
    if val is None:
        return "null"
    if val is True:
        return "true"
    if val is False:
        return "false"
    if not isinstance(val, str):
        return str(val)
    if _is_plain_safe(val):
        return val
    if all(ch.isprintable() for ch in val):
        return "'" + val.replace("'", "''") + "'"
    out = []
    for ch in val:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch in "\n\t\r":
            out.append({"\n": "\\n", "\t": "\\t", "\r": "\\r"}[ch])
        elif ord(ch) < 32 or ord(ch) == 127:
            out.append("\\x%02x" % ord(ch))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _strip_comment(val):
    """PyYAML 行为对齐（126）：行内注释剥离——'# 前有空白'即注释起点，
    引号内 # 保留。清洁环境矩阵实证：宿主（装了 yaml）剥注释而 fallback
    不剥，同一清单两机不同解析（status 连注释整串成值）——零依赖运行
    路径上的真 bug，外部评审"干净环境红"的本地复现首捕获。"""
    if val.startswith("#"):
        return ""  # "key: # 注释"→YAML 空值（值首 # 即注释）
    if val[:1] in ("'", '"'):
        end = _closing_quote(val)
        if end == -1:
            return val
        rest = val[end + 1:]
        return val[:end + 1] + ("" if rest.lstrip().startswith("#") else rest)
    m = re.search(r"\s#", val)
    return val[:m.start()].rstrip() if m else val


def _parse_scalar(val):
    val = _strip_comment(val)
    if val[:1] in "[{":
        # 流式集合（批248：此前只有 tests_required 一个键认方括号——影响面检查
        # 把声明的单元读成一个字符串而误拦，嵌套键上的空列表读成 "[]"）
        return _parse_flow(val)
    if val.lower() == "true":
        return True
    if val.lower() == "false":
        return False
    if val.lower() in ("null", ""):
        return None
    try:
        return int(val)
    except ValueError:
        pass
    return _unquote(val)


def _unquote(val):
    """同一种引号包住整个值才去引号；只是开头或结尾带引号字符的原样保留。
    单引号串里的 '' 是一个引号（YAML 的转义）。
    批246：此前值首尾的引号字符一律剥掉——「-k "cap or bounded"」少了后引号，
    「it's」变成「it」。"""
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        inner = val[1:-1]
        return inner.replace("''", "'") if val[0] == "'" else _unescape_double(inner)
    return val


_DOUBLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "0": "\0",
                   "a": "\a", "b": "\b", "f": "\f", "v": "\v", "e": "\x1b", "/": "/",
                   "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029", " ": " "}


def _unescape_double(inner):
    """双引号串里的反斜杠转义（与 _fmt_scalar 的写法对称）。"""
    def one(m):
        e = m.group(1)
        if e in _DOUBLE_ESCAPES:
            return _DOUBLE_ESCAPES[e]
        if e[0] in "xuU":
            return chr(int(e[1:], 16))
        return e
    return re.sub(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)", one, inner)


def _closing_quote(val):
    """带引号的值的收尾引号位置；没闭合返回 -1。双引号里的反斜杠转义不算收尾，
    单引号里的 '' 是转义的一个引号（批248）。"""
    q, i = val[0], 1
    while i < len(val):
        if q == '"' and val[i] == "\\":
            i += 2
            continue
        if val[i] == q:
            if q == "'" and val[i + 1:i + 2] == "'":
                i += 2
                continue
            return i
        i += 1
    return -1


def _split_flow(body):
    """流式写法里按逗号切分——引号里的逗号不算。"""
    parts, buf, quote = [], "", ""
    for ch in body:
        if quote:
            buf += ch
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf += ch
        elif ch == ",":
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf)
    return [p.strip() for p in parts]


def _parse_flow_map(body):
    """「{键: 值, 键: 值}」→ dict。211 份清单里有 11 份的改动点这样写。"""
    out = {}
    for part in _split_flow(body.strip()[1:-1]):
        key, sep, val = part.partition(":")
        if sep and key.strip():
            out[key.strip().strip("\"'")] = _parse_scalar(val.strip())
    return out


def _parse_flow(val):
    """流式集合「[a, b]」→ 列表、「{k: v}」→ 映射。"""
    if val[0] != "[":
        return _parse_flow_map(val)
    body = val[1:-1] if val.endswith("]") else val[1:]
    return [_parse_scalar(p) for p in _split_flow(body) if p]


def _parse_list(val):
    val = _strip_comment(val).strip("[]").strip()
    return [_parse_scalar(v.strip()) for v in val.split(",")] if val else []


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(json.dumps({"error": "usage: manifest_parser.py <file> [cmd]"}))
        sys.exit(1)
    path = sys.argv[1]
    cmd = sys.argv[2] if len(sys.argv) > 2 else "full"
    if cmd == "all-changed-files":
        print(json.dumps(get_all_changed_files(path)))
    elif cmd == "status":
        print(json.dumps({"status": get_manifest_status(path)}))
    elif cmd == "yaml-status":
        print("PyYAML: " + ("available" if HAS_YAML else "NOT available, using fallback"))
    else:
        print(json.dumps(parse_frontmatter(path), ensure_ascii=False, indent=2, default=str))
