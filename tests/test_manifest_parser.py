"""manifest_parser 的单元测试。

覆盖：正常解析、多列表项、update_frontmatter、edge case、损坏文件。
"""
import sys
import os
import pytest

# 把 lib 目录加入 path
LIB = os.path.join(os.path.dirname(__file__), "..", "hooks", "scripts", "lib")
sys.path.insert(0, LIB)

from manifest_parser import (
    parse_frontmatter, update_frontmatter, find_active_manifest,
    get_all_changed_files, get_manifest_status,
)


# ─── 测试夹具 ──────────────────────────────────────────

VALID_MANIFEST = """\
---
id: REGRESS-001
requirement: "登录增加验证码"
status: in-progress
planned_changes:
  - id: F1
    file: "src/auth/login.js"
    type: method-logic
    reason: "增加验证码校验"
    tests_required: [unit, smoke]
    characterization_needed: true
  - id: F2
    file: "src/auth/captcha.js"
    type: new-file
    reason: "验证码模块"
    tests_required: [unit]
    characterization_needed: false
actual_changes:
  - id: F3
    file: "src/utils/validator.js"
    type: new-file
    reason: "连带修改"
    discovered_by: track
    tests_required: [unit]
test_results: {}
created_at: "2026-08-11"
---
# 正文内容
"""

MANIFEST_NO_FRONTMATTER = """\
这只是一个普通 Markdown 文件，没有 frontmatter。
"""

MANIFEST_BROKEN_YAML = """\
---
id: REGRESS-002
status: in-progress
planned_changes: this is not a list
  - broken
---
"""

MANIFEST_MISSING_CLOSER = """\
---
id: REGRESS-003
status: in-progress
"""


@pytest.fixture
def manifest_file(tmp_path):
    """创建一个合法的 manifest 文件。"""
    f = tmp_path / "test.md"
    f.write_text(VALID_MANIFEST, encoding="utf-8")
    return str(f)


@pytest.fixture
def regress_dir(tmp_path):
    """创建含多个 manifest 的 .regress 目录。"""
    rdir = tmp_path / ".regress"
    mdir = rdir / "manifests"
    mdir.mkdir(parents=True)
    (mdir / "R001.md").write_text(VALID_MANIFEST, encoding="utf-8")

    done_manifest = VALID_MANIFEST.replace("status: in-progress", "status: done")
    (mdir / "R000.md").write_text(done_manifest, encoding="utf-8")
    return str(rdir)


# ─── 正常解析测试 ──────────────────────────────────────

def test_parse_basic_fields(manifest_file):
    """基本字段正确解析。"""
    data = parse_frontmatter(manifest_file)
    assert data is not None
    assert data["id"] == "REGRESS-001"
    assert data["status"] == "in-progress"
    assert data["requirement"] == "登录增加验证码"


def test_parse_planned_changes(manifest_file):
    """planned_changes 列表正确解析，不丢项。"""
    data = parse_frontmatter(manifest_file)
    planned = data["planned_changes"]
    assert len(planned) == 2, f"应有 2 个 planned_changes，实际 {len(planned)}"
    assert planned[0]["id"] == "F1"
    assert planned[0]["file"] == "src/auth/login.js"
    assert planned[1]["id"] == "F2"
    assert planned[1]["file"] == "src/auth/captcha.js"


def test_parse_actual_changes(manifest_file):
    """actual_changes 列表正确解析。"""
    data = parse_frontmatter(manifest_file)
    actual = data["actual_changes"]
    assert len(actual) == 1
    assert actual[0]["id"] == "F3"
    assert actual[0]["file"] == "src/utils/validator.js"


def test_parse_tests_required(manifest_file):
    """tests_required 数组正确解析。"""
    data = parse_frontmatter(manifest_file)
    planned = data["planned_changes"]
    assert planned[0]["tests_required"] == ["unit", "smoke"]
    assert planned[1]["tests_required"] == ["unit"]


def test_parse_characterization_needed(manifest_file):
    """布尔字段正确解析。"""
    data = parse_frontmatter(manifest_file)
    assert data["planned_changes"][0]["characterization_needed"] is True
    assert data["planned_changes"][1]["characterization_needed"] is False


# ─── get_all_changed_files ────────────────────────────

def test_get_all_changed_files(manifest_file):
    """planned + actual 的文件都提取出来。"""
    files = get_all_changed_files(manifest_file)
    assert "src/auth/login.js" in files
    assert "src/auth/captcha.js" in files
    assert "src/utils/validator.js" in files
    assert len(files) == 3


# ─── get_manifest_status ──────────────────────────────

def test_get_status(manifest_file):
    assert get_manifest_status(manifest_file) == "in-progress"


# ─── find_active_manifest ─────────────────────────────

def test_find_active_manifest(regress_dir):
    """找到 status != done 的最新清单。"""
    m = find_active_manifest(regress_dir)
    assert m is not None
    assert "R001" in m  # R001 是 in-progress，R000 是 done


def test_find_active_manifest_all_done(regress_dir):
    """全部 done 时返回 None。"""
    # 把 R001 也改成 done
    import glob
    for f in glob.glob(os.path.join(regress_dir, "manifests", "*.md")):
        content = open(f, encoding="utf-8").read()
        content = content.replace("status: in-progress", "status: done")
        open(f, "w", encoding="utf-8").write(content)
    assert find_active_manifest(regress_dir) is None


# ─── update_frontmatter ───────────────────────────────

def test_update_adds_field(manifest_file):
    """update 能新增字段。"""
    update_frontmatter(manifest_file, {"test_verified_by": "hook"})
    data = parse_frontmatter(manifest_file)
    assert data["test_verified_by"] == "hook"


def test_update_preserves_existing(manifest_file):
    """update 不破坏已有字段。"""
    original = parse_frontmatter(manifest_file)
    update_frontmatter(manifest_file, {"status": "done"})
    updated = parse_frontmatter(manifest_file)
    assert updated["status"] == "done"
    assert updated["id"] == original["id"]
    assert len(updated["planned_changes"]) == len(original["planned_changes"])


# ─── Edge cases ───────────────────────────────────────

def test_no_frontmatter(tmp_path):
    """无 frontmatter 的文件返回 None。"""
    f = tmp_path / "no_fm.md"
    f.write_text(MANIFEST_NO_FRONTMATTER, encoding="utf-8")
    assert parse_frontmatter(str(f)) is None


def test_missing_closer(tmp_path):
    """缺少结尾 --- 的文件容错解析（不返回 None，尽量解析）。"""
    f = tmp_path / "no_closer.md"
    f.write_text(MANIFEST_MISSING_CLOSER, encoding="utf-8")
    data = parse_frontmatter(str(f))
    # 容错模式：有开头 --- 即使没结尾 --- 也尝试解析
    assert data is not None, "缺结尾 --- 应容错解析，不应返回 None"
    assert data.get("id") == "REGRESS-003"
    assert data.get("status") == "in-progress"


def test_nonexistent_file():
    """文件不存在返回 None。"""
    assert parse_frontmatter("/nonexistent/file.md") is None


def test_empty_actual_changes(tmp_path):
    """actual_changes: [] 正确解析为空列表。"""
    f = tmp_path / "empty_actual.md"
    f.write_text(
        "---\nid: T\nstatus: in-progress\nplanned_changes: []\nactual_changes: []\n---\n",
        encoding="utf-8"
    )
    data = parse_frontmatter(str(f))
    assert data["actual_changes"] == []
    assert data["planned_changes"] == []


def test_find_active_invented_status(tmp_path):
    """语义反转：AI 自造词（analysis-done 等）不算活跃。"""
    rdir = tmp_path / ".regress" / "manifests"
    rdir.mkdir(parents=True)
    (rdir / "a.md").write_text(
        "---\nid: A\nstatus: analysis-done\nplanned_changes: []\n---\n", encoding="utf-8")
    (rdir / "b.md").write_text(
        "---\nid: B\nstatus: in-progress\nplanned_changes: []\n---\n", encoding="utf-8")
    m = find_active_manifest(str(tmp_path / ".regress"))
    assert m is not None and "b.md" in m  # 只认明确的活跃词


# ── v1.15：模板骨架回归（rescue 字段与新段不得破坏 frontmatter 解析）──

def test_template_frontmatter_parses_with_new_fields():
    """官方模板（含 {{占位符}}）能被 fallback 解析器完整吃下，新字段透传。"""
    import manifest_parser as mp
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "regress-manifest.md")
    data = mp.parse_frontmatter(os.path.abspath(tmpl))
    assert data, "模板 frontmatter 必须可解析（占位符当字符串值）"
    assert data.get("status") == "planning"
    assert data.get("base_head") == "{{GIT_HEAD_SHORT}}"
    assert isinstance(data.get("approved"), dict) or "approved" in data
    assert isinstance(data.get("blocked"), dict) or "blocked" in data
    assert "provisional" in data  # v1.18 临行块骨架在位
    fps = data.get("fragile_points") or []
    assert fps and isinstance(fps[0], dict)
    assert "rescue" in fps[0], "脆弱点模板条目应含 rescue 键（可选但骨架在）"
    assert "verify" in fps[0] and "status" in fps[0]


def test_template_body_has_amnesia_sections():
    """失忆读者层三段（环境准备/实施顺序/报错自救）骨架在模板里。"""
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "regress-manifest.md")
    body = open(os.path.abspath(tmpl), encoding="utf-8").read()
    for section in ("环境准备（必读", "实施顺序（一步一响", "报错自救"):
        assert section in body
    assert "写给失忆的读者" in body


def test_template_kind_vocab_includes_oracle_sensory():
    """v1.19：拓扑词表新增 oracle（测试替身保真度）与 sensory（感官终验）。"""
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "regress-manifest.md")
    body = open(os.path.abspath(tmpl), encoding="utf-8").read()
    assert "oracle" in body and "sensory" in body
    assert "human_check" in body


def test_template_body_has_hypothesis_ledger():
    """v1.23：假设账本骨架在模板里（假设/检验命令/结果/裁决），排障纪律可寻址。"""
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "regress-manifest.md")
    body = open(os.path.abspath(tmpl), encoding="utf-8").read()
    assert "假设账本" in body
    for col in ("检验命令", "结果", "裁决"):
        assert col in body, f"账本缺「{col}」列"
    assert "第一嫌疑人" in body and "证伪" in body


def test_read_frontmatter_stops_at_closing_fence(tmp_path):
    """v1.23.2：只读到闭合 ---——正文再长、再引用状态词都与扫描无关。"""
    import manifest_parser as mp
    p = tmp_path / "m.md"
    p.write_text("---\nid: X\nstatus: done\n---\n"
                 + "filler\n" * 500 + "> 引用 status: in-progress\n", encoding="utf-8")
    head = mp.read_frontmatter(str(p))
    assert "status: done" in head
    assert "引用 status: in-progress" not in head
    assert head.count("\n") < 10  # 只读了 frontmatter 那几行


def test_read_frontmatter_unfenced_fallback_capped(tmp_path):
    """容错对齐：无闭合 --- 的文件读到 line_cap 为止（不吞整文件）。"""
    import manifest_parser as mp
    p = tmp_path / "m2.md"
    p.write_text("---\nid: Y\n" + "x: 1\n" * 400, encoding="utf-8")
    head = mp.read_frontmatter(str(p))
    assert "id: Y" in head
    assert head.count("\n") <= 202  # line_cap=200 兜底


def test_template_body_has_acceptance_and_tradeoff():
    """v1.25 证据律 + v1.40 EARS-lite：验收标准节（判据/证据/状态）与设计取舍
    行骨架在模板里；判据列头带 When…则…验 三件格式约言。"""
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "regress-manifest.md")
    body = open(os.path.abspath(tmpl), encoding="utf-8").read()
    assert "验收标准（做到什么算完" in body
    for col in ("判据（EARS-lite", "When <条件>，则 <可观察结果>", "证据（verify", "状态"):
        assert col in body, f"验收标准缺「{col}」列/格式约言"
    assert "设计取舍" in body and "否决因" in body


def test_template_product_context_sections():
    """v1.26：产品上下文卡四段骨架在模板里——行业暗知识的住所。"""
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "product-context.md")
    body = open(os.path.abspath(tmpl), encoding="utf-8").read()
    for sec in ("用户是谁", "产品价值观（不可牺牲的）", "行业惯例", "设计否决记录"):
        assert sec in body, f"产品上下文卡缺「{sec}」段"
    assert "scout" in body and "永不删人类写的段" in body


# ─── v1.96.1（126）：fallback 与 PyYAML 行为对齐（清洁环境矩阵三捕获的回归锚）───

def test_fallback_comment_parity():
    """行内注释三形态：值首 # / 空白# / 引号外——宿主装 yaml 时 fallback
    不被走到，本单元直接调 _parse_fallback 锚住（否则只有无 yaml 的机器
    替我们测它）。"""
    import manifest_parser as mp
    fm = ("id: R1\n"
          "status: planning  # 行尾注释\n"
          "tier: S\n"
          "note:  # 值首注释=空值\n"
          "quote: \"a # b\"  # 引号内的#保留\n"
          "url: http://x/y#z\n")
    d = mp._parse_fallback(fm)
    assert d["status"] == "planning"
    assert not d.get("note")  # 空值（占位 [] 与 None 同为 falsy，下游等价）
    assert d["quote"] == "a # b"
    assert d["url"] == "http://x/y#z"  # 无空白前导的 # 不是注释


def test_fallback_nested_map_and_inner_list():
    """嵌套映射+映射内嵌列表：scan: card / boundary: include: - 项——
    曾被压平到顶层（PyYAML 给 dict，fallback 给 []）。"""
    import manifest_parser as mp
    fm = ("id: R1\n"
          "scan:\n"
          "  card: 知识层\n"
          "boundary:\n"
          "  include:\n"
          "    - \"src/**\"\n"
          "    - \"tests/**\"\n"
          "planned_changes:\n"
          "- id: F1\n"
          "  file: a.py\n"
          "fragile_points:\n"
          "- id: FP1\n"
          "  kind: machine\n")
    d = mp._parse_fallback(fm)
    assert d["scan"] == {"card": "知识层"}
    assert d["boundary"] == {"include": ["src/**", "tests/**"]}
    assert d["planned_changes"][0]["file"] == "a.py"
    assert d["fragile_points"][0]["kind"] == "machine"


def test_fallback_parity_with_pyyaml_on_template():
    """官方模板：装了 yaml 的机器上双解析器对齐（没装 yaml 的机器上
    fallback 独自扛——上面两个单元锚住关键形态）。"""
    import manifest_parser as mp
    try:
        import yaml  # noqa: F401
    except ImportError:
        pytest.skip("宿主无 pyyaml——清洁环境矩阵路径覆盖")
    import re as _re
    tmpl = os.path.join(os.path.dirname(__file__), "..", "templates",
                        "regress-manifest.md")
    txt = open(tmpl, encoding="utf-8").read()
    m = _re.match(r"^---\s*\n(.*?)\n---", txt, _re.DOTALL)
    fb = mp._parse_fallback(m.group(1))
    yy = yaml.safe_load(m.group(1))
    for k in ("scan", "boundary"):
        assert fb.get(k) == yy.get(k), f"{k} 双解析器不对齐"
    assert fb.get("planned_changes") == yy.get("planned_changes")


# ─── v2.8.43（批246）：兜底解析器的折行与去引号保真 ──────────────────
# 兜底是零依赖环境里唯一的解析器。它逐行看键值：纯量的续行既不是键值也不是
# 列表项，此前整行被丢；值首尾的引号字符一律剥掉，哪怕并不包住整个值。
# 实测 210 份清单：69 份折行写复验命令，兜底读错 94 条（标本：批244、批245）。

_WRAPPED = """id: R1
status: in-progress
tier: M
requirement: 批N：一句话说不完的需求
  第二行接着说
  第三行
understood_intent:
  复述: 第一行
    续行一
  边界: 做=甲；不做=乙
    续行带全角冒号：也照样是续行
planned_changes:
  - id: F1
    file: src/pay.py
    reason: 很长的理由
      续行
fragile_points:
- id: V1
  kind: oracle
  description: 一段
    两段
  verify: cd regress-guard && python3 -m pytest tests/test_x.py -q -k
    "worktree and (clean or passes)" -p no:cacheprovider
  status: locked
- id: V2
  kind: oracle
  verify: cd regress-guard && python3 -m pytest tests/test_y.py -q -k "cap or bounded"
    -p no:cacheprovider
  status: locked
assumptions:
  - "一条很长的假设
    折成两行"
self_review:
  计划外: 无
"""


def test_parity_wrapped_manifest_fields():
    """折行的清单：兜底与 PyYAML 读出同一份字段。两种折行标本都在——
    引号开在续行上（批244）、首行以引号收尾（批245）。"""
    import manifest_parser as mp
    yaml = pytest.importorskip("yaml")
    fb = mp._parse_fallback(_WRAPPED)
    assert fb == yaml.safe_load(_WRAPPED)
    v1, v2 = (f["verify"] for f in fb["fragile_points"])
    assert v1.endswith('-p no:cacheprovider') and v2.count('"') == 2


def test_fold_keeps_sibling_keys_apart():
    """并回续行不能把兄弟键并进上一个值：列表项的键在短横之后那一列，
    与它同缩进的是兄弟字段，不是续行。"""
    import manifest_parser as mp
    d = mp._parse_fallback(_WRAPPED)
    assert list(d["planned_changes"][0]) == ["id", "file", "reason"]
    assert d["planned_changes"][0]["reason"] == "很长的理由 续行"
    fp = d["fragile_points"][0]
    assert list(fp) == ["id", "kind", "description", "verify", "status"]
    assert fp["description"] == "一段 两段" and fp["status"] == "locked"
    assert d["understood_intent"]["边界"] == "做=甲；不做=乙 续行带全角冒号：也照样是续行"


def test_unquote_only_when_wrapping():
    """去引号只在同种引号包住整个值时做。此前值首尾的引号字符一律剥掉——
    「-k "cap or bounded"」少了后引号，「it's」变成「it」。"""
    import manifest_parser as mp
    fm = ('a: 用 "x" 这种写法\n'
          "b: it's\n"
          'c: -k "a b"\n'
          'd: "整句包住"\n'
          "e: '单引号包住'\n"
          'f: "包住" # 行尾注释\n'
          'list:\n  - "src/**"\n')
    d = mp._parse_fallback(fm)
    assert d["a"] == '用 "x" 这种写法' and d["b"] == "it's"
    assert d["c"] == '-k "a b"' and d["d"] == "整句包住" and d["e"] == "单引号包住"
    assert d["f"] == "包住" and d["list"] == ["src/**"]
    try:
        import yaml
        assert d == yaml.safe_load(fm)
    except ImportError:
        pass


_BAD_INDENT = ("understood_intent:\n"
               "  复述: 第一行\n"
               "    续行缩进更深\n"
               "  判据: 第一行\n"
               "  续行却与键齐平\n"      # 既不是键值也不是续行：不是合法 YAML
               "scan:\n"
               "  entry: x\n")


def test_problems_recorded_for_unclassified_lines(tmp_path):
    """归类不了的行不再悄悄消失（标本：批245 清单「判据」的续行与键齐平）。
    兜底把没读到的行连同文件行号报出来。"""
    import manifest_parser as mp
    problems = []
    d = mp._parse_fallback(_BAD_INDENT, problems=problems)
    assert d["understood_intent"] == {"复述": "第一行 续行缩进更深", "判据": "第一行"}
    assert d["scan"] == {"entry": "x"}
    assert [n for n, _t in problems] == [5] and "续行却与键齐平" in problems[0][1]
    p = tmp_path / "m.md"
    p.write_text("---\n" + _BAD_INDENT + "---\n", encoding="utf-8")
    mp.parse_frontmatter(str(p))
    got = mp.fallback_problems(str(p))
    assert [n for n, _t in got] == [6], "文件行号：第 1 行是开头的 ---"


def test_yaml_error_names_file_line(tmp_path):
    """装了 PyYAML 时语法错误带文件行列留下；读还是读得到（别的读者要用
    已收尾的旧清单），没错的清单两样都是空。"""
    import manifest_parser as mp
    pytest.importorskip("yaml")
    p = tmp_path / "m.md"
    p.write_text("---\nid: R1\nstatus: in-progress\nrequirement: 第一行\n续行却顶格\n---\n",
                 encoding="utf-8")
    assert (mp.parse_frontmatter(str(p)) or {}).get("id") == "R1"
    err = mp.yaml_error(str(p))
    assert "第 5 行" in err and "列" in err, err      # 行号是文件行号：第 1 行是开头的 ---
    ok = tmp_path / "ok.md"
    ok.write_text("---\nid: R2\nstatus: done\n---\n", encoding="utf-8")
    mp.parse_frontmatter(str(ok))
    assert mp.yaml_error(str(ok)) == "" and mp.fallback_problems(str(ok)) == []


def test_yaml_error_asks_the_parser_if_not_yet_parsed(tmp_path):
    """没先解析就问：自己去解析一次，不拿空串冒充「没错」。"""
    import manifest_parser as mp
    pytest.importorskip("yaml")
    p = tmp_path / "m.md"
    p.write_text("---\nid: R1\nstatus: in-progress\nrequirement: 第一行\n续行却顶格\n---\n",
                 encoding="utf-8")
    assert "第 5 行" in mp.yaml_error(str(p))


# 语料里还有三种写法兜底读错（211 份实测）：流式映射 11 份、单引号转义 2 条复验命令、块标量 1 份。

_FLOW = ('planned_changes:\n'
         '  - {id: F1, file: "src/a.py", note: "逗号, 在引号里"}\n'
         '  - {id: F2, file: src/b.py}\n'
         'actual_changes: []\n')


def test_flow_mapping_items_parse_like_pyyaml(tmp_path):
    """「- {id: F1, file: "x"}」此前被读成一个键名带半截的垃圾——声明文件全丢。
    零依赖机器上这直接是误拦：门禁看得见暂存了，声明集却是空的。"""
    import manifest_parser as mp
    d = mp._parse_fallback(_FLOW)
    assert d["planned_changes"] == [
        {"id": "F1", "file": "src/a.py", "note": "逗号, 在引号里"},
        {"id": "F2", "file": "src/b.py"}]
    p = tmp_path / "m.md"
    p.write_text("---\nid: R1\nstatus: in-progress\n" + _FLOW + "---\n", encoding="utf-8")
    assert sorted(mp.get_all_changed_files(str(p))) == ["src/a.py", "src/b.py"]
    try:
        import yaml
        assert d["planned_changes"] == yaml.safe_load(_FLOW)["planned_changes"]
    except ImportError:
        pass


def test_single_quoted_doubled_quote_is_one_quote():
    """单引号串里的 '' 是一个引号（YAML 的转义）——复验命令里的引号不能翻倍。"""
    import manifest_parser as mp
    fm = "verify: '! grep -qE ''成都|通途'' docs/x.md'\n"
    assert mp._parse_fallback(fm)["verify"] == "! grep -qE '成都|通途' docs/x.md"
    try:
        import yaml
        assert mp._parse_fallback(fm)["verify"] == yaml.safe_load(fm)["verify"]
    except ImportError:
        pass


_BLOCK = ('understood_intent: |\n'
          '  第一行: 带冒号也是内容\n'
          '  第二行\n'
          'rollback: >-\n'
          '  折叠成\n'
          '  一段\n'
          'scan:\n'
          '  entry: x\n')


def test_block_scalar_reads_like_pyyaml():
    """块标量（| 与 >）：内容行是值，不是归类不了的行。"""
    import manifest_parser as mp
    problems = []
    d = mp._parse_fallback(_BLOCK, problems=problems)
    assert problems == []
    assert d["understood_intent"] == "第一行: 带冒号也是内容\n第二行\n"
    assert d["rollback"] == "折叠成 一段" and d["scan"] == {"entry": "x"}
    try:
        import yaml
        assert d == yaml.safe_load(_BLOCK)
    except ImportError:
        pass


def test_plain_list_item_with_colon_stays_a_string():
    """「- F3 test_x.py:1992 补 encoding」是纯量不是键值（冒号后没有空白）——
    此前按第一个冒号切开，读成一个键值对。211 份清单里 6 份的计划外改动这样写。"""
    import manifest_parser as mp
    fm = ("actual_changes:\n"
          "  - F3 test_pre_commit_guard.py:1992 encoding+errors\n"
          "  - 批162：commands/regress:trace.md（run 过滤一行）\n")
    d = mp._parse_fallback(fm)
    assert d["actual_changes"] == ["F3 test_pre_commit_guard.py:1992 encoding+errors",
                                   "批162：commands/regress:trace.md（run 过滤一行）"]
    try:
        import yaml
        assert d == yaml.safe_load(fm)
    except ImportError:
        pass


# ─── v2.8.45（批248）：零依赖路径补遗——回写与流式集合 ──────────────
# 兜底还负责「写」：门禁给清单盖章、临行转写都经它回写。旧写法给所有字符串加
# 双引号且不转义——值里带一个双引号就写出非法 YAML（211 份真实清单里 66 份
# 回写后 PyYAML 读不回去），嵌套映射写成 Python 的 repr。验收标准（顾问预审）：
# 两种解析器读回的都与原数据等值，不要求与 PyYAML 字节一致。

_FLOW_ANY_KEY = """id: R1
status: in-progress
impact_scope: [apps/web, packages/contracts]
meta: {owner: 平台组, level: 2}
empty_list: []
empty_map: {}
tests_required: [unit, smoke]
nested:
  include: []
  tags: [a, "b, c"]
"""


def test_flow_collections_at_any_key_match_pyyaml():
    """任意键上的流式列表与流式映射按集合读。此前只有 tests_required 一个键认方括号
    ——影响面检查把声明的单元读成一个字符串而误拦；嵌套键上的空列表读成字符串。"""
    import manifest_parser as mp
    d = mp._parse_fallback(_FLOW_ANY_KEY)
    assert d["impact_scope"] == ["apps/web", "packages/contracts"]
    assert d["meta"] == {"owner": "平台组", "level": 2}
    assert d["empty_list"] == [] and d["empty_map"] == {}
    assert d["nested"] == {"include": [], "tags": ["a", "b, c"]}
    try:
        import yaml
        assert d == yaml.safe_load(_FLOW_ANY_KEY)
    except ImportError:
        pass


def test_quoted_flow_looking_string_stays_a_string():
    """带引号的值内容长得像流式集合，仍是字符串（211 份清单里有 3 处这样写）——
    读侧认流式集合不能改变现存清单的语义。"""
    import manifest_parser as mp
    fm = ('test_results: "{pytest: 351/351 (2026-09-08)}"\n'
          "note: '[不是列表]'\n"
          'cmd: "[ -f x ] && echo ok"\n')
    d = mp._parse_fallback(fm)
    assert d["test_results"] == "{pytest: 351/351 (2026-09-08)}"
    assert d["note"] == "[不是列表]" and d["cmd"] == "[ -f x ] && echo ok"
    try:
        import yaml
        assert d == yaml.safe_load(fm)
    except ImportError:
        pass


_ROUNDTRIP = {"id": "R1", "status": "in-progress", "tier": "M", "count": 3, "flag": False,
              "nothing": None, "requirement": '把 "x" 改成 y',
              "scan": {"entry": "门禁 main", "test": "pytest -q"},
              "approved": {"at": "", "note": ""},
              "planned_changes": [{"id": "F1", "file": "src/a.py", "tests_required": ["unit"]},
                                  {"id": "F2", "file": "src/b.py"}],
              "assumptions": ["一条假设", "带, 逗号", "含: 冒号加空白"],
              "impact_scope": [], "meta": {}, "rollback": "git revert 即回滚"}


def test_dump_roundtrips_through_both_parsers():
    """兜底回写之后：兜底读回等值；装了 PyYAML 时 PyYAML 读回也等值。
    旧写法把顶层嵌套映射写成 Python 的 repr，这一项两头都过不去。"""
    import manifest_parser as mp
    text = mp._dump_fallback(_ROUNDTRIP)
    assert mp._parse_fallback(text) == _ROUNDTRIP, text
    assert "status: in-progress\n" in text, "能裸写的裸写，不再一律加引号"
    try:
        import yaml
        assert yaml.safe_load(text) == _ROUNDTRIP, text
    except ImportError:
        pass


_TRICKY = ["it's", '他说："好"', "C:\\path\\new", "第一行\n第二行", "a\tb", "''",
           '既有"双"又有\'单\'', " 结尾空格 ", "#开头", "- 短横开头", "a #b", "1:2:3", "1_0",
           "yes", "on", "~", "2026-11-24", "2026-11-24T21:35:10", "0x1F", "1e5", ".5", "",
           "true", "12", "-.inf", "=?UTF-8?B?x?=", "@引用", "`反引号", "%指令"]


def test_dump_escapes_quotes_validly():
    """值里带单引号、双引号、反斜杠、换行与控制字符：写出来是合法 YAML，读回原样。
    旧写法不转义——带一个双引号就写出非法 YAML。"""
    import manifest_parser as mp
    for s in _TRICKY:
        text = mp._dump_fallback({"k": s})
        assert mp._parse_fallback(text) == {"k": s}, (s, text)
    try:
        import yaml
        for s in _TRICKY:
            assert yaml.safe_load(mp._dump_fallback({"k": s})) == {"k": s}, s
    except ImportError:
        pass


def test_plain_safety_oracle_over_edges():
    """裸写判定以 PyYAML 为裁判：判定能裸写的，PyYAML 读回是它自己且确实裸写了；
    边界表含 YAML 1.1 的几个坑（六十进制、下划线数字、yes 与 on、日期）。"""
    import manifest_parser as mp
    yaml = pytest.importorskip("yaml")
    plain = ["R1", "in-progress", "src/a.py", "把 \"x\" 改成 y", "351/351 (2026-09-08)",
             "回归契约", "e5", "带, 逗号"]
    for s in plain + _TRICKY:
        text = mp._dump_fallback({"k": s})
        assert yaml.safe_load(text) == {"k": s}, (s, text)
    for s in plain:
        assert mp._is_plain_safe(s) and mp._dump_fallback({"k": s}) == f"k: {s}\n", s
    for s in _TRICKY:
        assert not mp._is_plain_safe(s) or yaml.safe_load(f"k: {s}\n") == {"k": s}, s


def test_empty_collections_and_strings_dump_explicitly():
    """块风格表示不了空列表、空映射、空串——显式写成 []、{}、''（顾问点出的遗漏）。"""
    import manifest_parser as mp
    data = {"a": [], "b": {}, "c": "", "items": [{}], "nested": {"x": []}}
    text = mp._dump_fallback(data)
    assert text == "a: []\nb: {}\nc: ''\nitems:\n- {}\nnested:\n  x: []\n"
    assert mp._parse_fallback(text) == data
