"""安装后自检（v1.76，065）：三查合同——好树绿、缺件/错版本/坏语法红。"""
import importlib.util as ilu
import json
import os

CHECK = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "scripts", "post_install_check.py"))


def _load():
    spec = ilu.spec_from_file_location("pic", CHECK)
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _good_tree(tmp_path):
    """最小源仓+已装目录对：hooks.json 引用一个脚本，戳=源版本。"""
    src = tmp_path / "src"
    ins = tmp_path / "ins"
    (src / "hooks").mkdir(parents=True)
    (src / ".zcode-plugin").mkdir()
    (ins).mkdir()
    (src / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"hooks": [{"type": "command",
                    "command": "python3 \"${ZCODE_PLUGIN_ROOT}/hooks/scripts/guard.py\""}]}]}}),
        encoding="utf-8")
    (src / ".zcode-plugin" / "plugin.json").write_text(
        json.dumps({"version": "9.9.9"}), encoding="utf-8")
    (ins / "guard.py").write_text("x = 1\n", encoding="utf-8")
    (ins / ".source").write_text(
        "source_path=/x\nsource_version=9.9.9\n", encoding="utf-8")
    return str(src), str(ins)


def test_good_tree_passes(tmp_path, capsys):
    m = _load()
    src, ins = _good_tree(tmp_path)
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 0
    out = capsys.readouterr().out
    assert "五查全绿" in out and "guard.py" not in out


def test_missing_script_fails(tmp_path, capsys):
    m = _load()
    src, ins = _good_tree(tmp_path)
    os.remove(os.path.join(ins, "guard.py"))
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 1
    assert "注册面" in capsys.readouterr().out


def test_version_mismatch_fails(tmp_path, capsys):
    m = _load()
    src, ins = _good_tree(tmp_path)
    (tmp_path / "ins" / ".source").write_text(
        "source_path=/x\nsource_version=0.0.1\n", encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 1
    assert "版本面" in capsys.readouterr().out


def test_syntax_error_fails(tmp_path, capsys):
    m = _load()
    src, ins = _good_tree(tmp_path)
    (tmp_path / "ins" / "guard.py").write_text("def broken(:\n", encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 1
    assert "语法面" in capsys.readouterr().out


def test_plugin_form_version_pass(tmp_path, capsys):
    """插件形态（无戳+已装 plugin.json）版本一致 → 绿。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    os.remove(os.path.join(ins, ".source"))
    (tmp_path / "ins" / ".zcode-plugin").mkdir()
    (tmp_path / "ins" / ".zcode-plugin" / "plugin.json").write_text(
        json.dumps({"version": "9.9.9"}), encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 0
    assert "plugin.json" in capsys.readouterr().out


def test_plugin_form_version_mismatch(tmp_path, capsys):
    """插件形态版本不一致 → 版本面红。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    os.remove(os.path.join(ins, ".source"))
    (tmp_path / "ins" / ".zcode-plugin").mkdir()
    (tmp_path / "ins" / ".zcode-plugin" / "plugin.json").write_text(
        json.dumps({"version": "0.0.1"}), encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 1
    assert "版本面" in capsys.readouterr().out


def test_relocated_script_in_lib_passes(tmp_path, capsys):
    """v1.94.0：部署布局合法搬位（如 self_heal.py 进 lib/）不再假红——
    注册面按 basename 全树搜（120 搬位后根目录假设误报过一次）。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    os.makedirs(os.path.join(ins, "lib"))
    os.rename(os.path.join(ins, "guard.py"), os.path.join(ins, "lib", "guard.py"))
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 0
    assert "五查全绿" in capsys.readouterr().out


def test_stop_duplicate_fails(tmp_path, capsys):
    """批135 ④：config Stop 事件多条 regress 条目（独立 stop_notify 残留）→ 红。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"hooks": {"events": {"Stop": [
        {"hooks": [{"type": "command",
                    "command": "python3 /x/.zcode/regress-guard-hooks/stop_notify.py"}]},
        {"hooks": [{"type": "command",
                    "command": "python3 /x/.zcode/regress-guard-hooks/reflection_check.py"},
                   {"type": "command",
                    "command": "python3 /x/.zcode/regress-guard-hooks/stop_notify.py"}]},
    ]}}}), encoding="utf-8")
    assert m.main(src, ins, str(cfg)) == 1
    assert "注册重复面" in capsys.readouterr().out


def _guards_config(tmp_path, valve_on_error=True):
    """含四个守卫条目的 config（提交门禁是裸 launcher 的 process 型）。"""
    cfg = tmp_path / "config.json"
    valve = {"type": "command", "timeout": 30,
             "command": "node \"/x/regress-guard-hooks/launcher.js\" execution_valve.py"}
    if valve_on_error:
        valve["onError"] = "deny"
    cfg.write_text(json.dumps({"hooks": {"events": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [
            {"type": "process", "command": "node",
             "args": ["/x/regress-guard-hooks/launcher.js"],
             "timeoutMs": 960000, "onError": "deny"},
            {"type": "command", "timeout": 30, "onError": "deny",
             "command": "node \"/x/regress-guard-hooks/launcher.js\" boundary_guard.py"},
            valve,
            # 先读后改类不在此查（质量闸）：同走 launcher 但不带 onError
            {"type": "command", "timeout": 5,
             "command": "node \"/x/regress-guard-hooks/launcher.js\" read_before_edit_guard.py pre"},
        ]},
    ]}}}), encoding="utf-8")
    return cfg


def test_fail_closed_missing_fails(tmp_path, capsys):
    """批228（评审 P0-1）⑤：守卫条目缺 onError:deny → 红，点名是哪一条。
    注册面回退（手改 config / 旧版安装器重跑）装完即知，不必等钩子被杀。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    cfg = _guards_config(tmp_path, valve_on_error=False)
    assert m.main(src, ins, str(cfg)) == 1
    out = capsys.readouterr().out
    assert "失败策略面" in out and "execution_valve" in out


def test_fail_closed_present_passes(tmp_path, capsys):
    """⑤：四个守卫条目齐全 → 绿；先读后改条目不带 onError 不误报。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    cfg = _guards_config(tmp_path)
    assert m.main(src, ins, str(cfg)) == 0
    assert "失败策略面" in capsys.readouterr().out


def test_fail_closed_skipped_without_guards(tmp_path, capsys):
    """⑤：config 里没有守卫条目（非本插件安装形态）→ 软提示不计红。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"hooks": {"events": {"Stop": [
        {"hooks": [{"type": "command", "command": "echo hi"}]}]}}}), encoding="utf-8")
    assert m.main(src, ins, str(cfg)) == 0
    assert "失败策略面" in capsys.readouterr().out


def test_cli_forwards_config_argument(tmp_path):
    """批228：命令行第三参 config.json 必须被转发。入口曾只转发前两个参数，
    ④⑤ 两查一直读真机默认路径——沙箱装机自检名义上「不碰真机」，实际碰了
    （第四查恰好恒绿所以从未暴露）。以子进程真跑入口钉住。"""
    import subprocess
    import sys
    src, ins = _good_tree(tmp_path)
    cfg = _guards_config(tmp_path, valve_on_error=False)  # 沙箱 config：守卫缺 onError
    r = subprocess.run([sys.executable, CHECK, src, ins, str(cfg)],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert r.returncode == 1, r.stdout[-400:]
    assert "失败策略面" in r.stdout and "execution_valve" in r.stdout


def _stamp_with(extra):
    return "source_path=/x\nsource_version=9.9.9\n" + extra


def test_provenance_dirty_warns_but_not_red(tmp_path, capsys):
    """批233（评审 P1-8）：.source 记着脏来源 → ⚠️ 来源面点名提交号与文件，不计红
    （自检跑在装机之后，木已成舟，红只会误导）。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    (tmp_path / "ins" / ".source").write_text(_stamp_with(
        "source_commit=abc1234\nsource_dirty=2\n"
        "source_dirty_files=hooks/a.py, lib/b.py\n"), encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 0
    out = capsys.readouterr().out
    assert "⚠️ 来源面" in out and "abc1234" in out and "hooks/a.py" in out
    assert "五查全绿" in out


def test_provenance_clean_info_and_old_stamp_silent(tmp_path, capsys):
    """干净来源给 ℹ️ 提示；旧戳（没有来源行）不提。"""
    m = _load()
    src, ins = _good_tree(tmp_path)
    (tmp_path / "ins" / ".source").write_text(
        _stamp_with("source_commit=abc1234\nsource_dirty=0\n"), encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 0
    out = capsys.readouterr().out
    assert "ℹ️ 来源面" in out and "abc1234" in out and "⚠️ 来源面" not in out
    (tmp_path / "ins" / ".source").write_text(_stamp_with(""), encoding="utf-8")
    assert m.main(src, ins, str(tmp_path / "no-config.json")) == 0
    assert "来源面" not in capsys.readouterr().out
