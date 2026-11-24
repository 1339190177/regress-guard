"""install.py / uninstall.py 安装轨契约（批191，v2.8.0 Windows 兼容）。

安装器 Python 化后的机器合同：注册形态全走 node launcher（零 python3
直调——Windows 无 python3 命令）、幂等、卸载零残留。沙箱走
REGRESS_ZCODE_HOME 覆写（124 先例），不碰真机。
"""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INSTALL = os.path.join(ROOT, "install.py")
UNINSTALL = os.path.join(ROOT, "uninstall.py")


def _sandbox(tmp_path):
    zh = tmp_path / "zh"
    (zh / "cli").mkdir(parents=True)
    return zh


def _install(zh, expect_ok=True):
    env = {**os.environ, "REGRESS_ZCODE_HOME": str(zh)}
    r = subprocess.run([sys.executable, INSTALL], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120, env=env)
    if expect_ok:
        assert r.returncode == 0, r.stdout[-800:] + r.stderr[-400:]
    return r


def _events(zh):
    cfg = json.load(open(zh / "cli" / "config.json", encoding="utf-8"))
    return cfg["hooks"]["events"]


def test_install_registers_all_via_launcher(tmp_path):
    """六事件全注册 + 全部经 node launcher.js（零 python3 直调）。"""
    zh = _sandbox(tmp_path)
    _install(zh)
    ev = _events(zh)
    assert set(ev) >= {"PreToolUse", "PostToolUse", "PostToolUseFailure",
                       "SessionStart", "Stop", "UserPromptSubmit"}
    blob = json.dumps(ev)
    assert "python3" not in blob, "python3 直调回归（Windows 必挂）"
    assert blob.count("launcher.js") >= 14, "launcher 路由条数不足"


def test_install_idempotent(tmp_path):
    """二跑不重复添加（事件条数不翻倍）。"""
    zh = _sandbox(tmp_path)
    _install(zh)
    n1 = json.dumps(_events(zh))
    _install(zh)
    assert json.dumps(_events(zh)) == n1, "幂等破坏：二跑改了注册面"


def test_install_lays_out_selfheal_in_lib(tmp_path):
    """self_heal 落 lib/（历史契约）+ launcher 在根 + 无根位残留。"""
    zh = _sandbox(tmp_path)
    _install(zh)
    hook_home = zh / "regress-guard-hooks"
    assert (hook_home / "launcher.js").is_file()
    assert (hook_home / "lib" / "self_heal.py").is_file()
    assert not (hook_home / "self_heal.py").exists(), "根位残留（120 病例）"


def test_install_refreshes_stale_installed_plugin_json(tmp_path):
    """批222：装机树版本档随装刷新——预埋失真残档（标本：市场形态留档冻结在
    首装版本，install.py 拷贝段从不覆盖，取证读出 2.8.4 而真身已 2.8.21）。"""
    zh = _sandbox(tmp_path)
    hook_home = zh / "regress-guard-hooks"
    stale = hook_home / ".zcode-plugin" / "plugin.json"
    stale.parent.mkdir(parents=True)
    stale.write_text(json.dumps({"name": "regress-guard-hooks",
                                 "version": "0.0.1"}), encoding="utf-8")
    _install(zh)
    got = json.loads(stale.read_text(encoding="utf-8"))
    src = json.loads(open(os.path.join(ROOT, ".zcode-plugin", "plugin.json"),
                          encoding="utf-8").read())
    assert got["version"] == src["version"], (
        f"装机树版本档未随装刷新（残档冻结：{got['version']} != 源仓 "
        f"{src['version']}——取证误导面）")
    assert got == src, "全量覆盖语义：内容应与源仓 plugin.json 完全一致"


def test_uninstall_zero_residue(tmp_path):
    """卸载后 config 零 regress 痕迹 + hook 目录/命令清除。"""
    zh = _sandbox(tmp_path)
    _install(zh)
    r = subprocess.run([sys.executable, UNINSTALL], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60,
                       env={**os.environ, "REGRESS_ZCODE_HOME": str(zh)})
    assert r.returncode == 0, r.stderr[-400:]
    cfg = json.load(open(zh / "cli" / "config.json", encoding="utf-8"))
    blob = json.dumps(cfg)
    for token in ("launcher.js", "boundary_guard", "self_heal",
                  "pre_commit_guard", "regress-guard", "agent_dispatch_guard"):
        assert token not in blob, f"卸载残留 {token}"
    assert not (zh / "regress-guard-hooks").exists()
    assert not (zh / "regress-guard-docs").exists()


def test_install_guards_fail_closed(tmp_path):
    """批228（评审 P0-1）：装机写出的守卫条目带 onError:deny——与 hooks.json
    契约同款（安装轨与插件轨两处注册面不再漂移，评审 P2-7）；提交门禁
    timeoutMs 960000，轻量守卫超时≥30s。二跑注册面不变由幂等用例覆盖。"""
    from test_hooks_contract import GUARD_KEYS, pretooluse_guard_hooks
    zh = _sandbox(tmp_path)
    _install(zh)
    guards = pretooluse_guard_hooks(_events(zh))
    assert set(guards) == GUARD_KEYS, f"守卫条目集合异常: {sorted(guards)}"
    for key, h in guards.items():
        assert h.get("onError") == "deny", f"{key} 缺 onError:deny"
    assert guards["launcher@Bash"]["timeoutMs"] == 960000
    assert guards["boundary_guard@Bash"]["timeout"] >= 30
    assert guards["boundary_guard@Edit|Write|ApplyPatch"]["timeout"] >= 30
    assert guards["execution_valve@Bash"]["timeout"] >= 30


def test_install_registers_dispatch_guard(tmp_path):
    """批232（评审 P0-4）：派发口条目在场——matcher Agent|Task、经 launcher 路由、
    与 hooks.json 同款；劝导层不带 onError:deny（守卫自身故障不拦全机派发）。
    安装轨漏了这条=子代理拿不到派发纪律，而插件轨有（P0-2 族漂移）。"""
    import json as _json
    hooks_json = _json.load(open(os.path.join(ROOT, "hooks", "hooks.json"),
                                 encoding="utf-8"))["hooks"]["PreToolUse"]
    ref = [h for e in hooks_json if e.get("matcher") == "Agent|Task"
           for h in e["hooks"]]
    assert len(ref) == 1 and "agent_dispatch_guard.py" in ref[0]["command"]
    zh = _sandbox(tmp_path)
    _install(zh)
    entries = [e for e in _events(zh)["PreToolUse"] if e.get("matcher") == "Agent|Task"]
    assert len(entries) == 1, "派发口条目须恰好一组（幂等：二跑不翻倍）"
    (hook,) = entries[0]["hooks"]
    assert hook["command"].endswith("launcher.js\" agent_dispatch_guard.py")
    assert hook.get("onError") == ref[0].get("onError"), "两处注册面的 onError 须一致"
    assert "agent_dispatch_guard.py" not in _json.dumps(
        _events(zh)["Stop"]), "派发守卫只挂 PreToolUse"
    (zh / "regress-guard-hooks" / "agent_dispatch_guard.py").read_text(encoding="utf-8")


# ─── 批233（评审 P1-8）：装机来源追踪——脏源码树不进运行副本 ──

def _git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True, timeout=30)


def _plugin_copy(tmp_path):
    """把装机面连同 install.py 复制成独立 git 仓——用例不依赖本仓工作树当时干不干净
    （门禁跑测试时暂存区里正躺着自己的改动）。"""
    plug = tmp_path / "plug"
    for name in ("commands", "hooks", "templates"):
        shutil.copytree(os.path.join(ROOT, name), plug / name,
                        ignore=shutil.ignore_patterns("__pycache__"))
    for rel in ("install.py", "install.sh", ".zcode-plugin/plugin.json",
                "scripts/heldout_gate.py", "scripts/check_docs.py",
                "scripts/post_install_check.py", "docs/小白指南.md", "docs/WORKFLOW.md"):
        dst = plug / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dst)
    _git(plug, "init", "-q")
    _git(plug, "add", "-A")
    _git(plug, "commit", "-q", "-m", "init")
    return plug


def _install_module(monkeypatch, plug, home, sandbox):
    """把 install.py 当模块加载并把全部落点改到 tmp——真机路径（无沙箱变量）也只写 tmp。"""
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("rg_install_under_test",
                                        os.path.join(str(plug), "install.py"))
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    zh = home / ".zcode"
    (zh / "cli").mkdir(parents=True, exist_ok=True)
    for name, val in (("PLUGIN_ROOT", str(plug)), ("ZCODE_HOME", str(zh)),
                      ("COMMANDS_DIR", str(zh / "commands")),
                      ("HOOK_HOME", str(zh / "regress-guard-hooks")),
                      ("CONFIG_FILE", str(zh / "cli" / "config.json")),
                      ("AGENTS_FILE", str(zh / "AGENTS.md"))):
        monkeypatch.setattr(m, name, val)
    if sandbox:
        monkeypatch.setenv("REGRESS_ZCODE_HOME", "sandbox")
    else:
        monkeypatch.delenv("REGRESS_ZCODE_HOME", raising=False)
    return m, zh


def _stamp(zh):
    return (zh / "regress-guard-hooks" / ".source").read_text(encoding="utf-8")


def test_real_install_refuses_dirty_source(tmp_path, monkeypatch, capsys):
    """批233（评审 P1-8）：真机装机遇装机面不干净 → 退出 1。拒装必须发生在任何写
    之前——不只看退出码，断言目标目录里连 commands 都没出现。"""
    plug = _plugin_copy(tmp_path)
    (plug / "hooks/scripts/lib/journal.py").write_text("dirty = True\n", encoding="utf-8")
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    with pytest.raises(SystemExit) as e:
        m.main()
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "未安装" in out and "hooks/scripts/lib/journal.py" in out
    assert "--allow-dirty" in out, "拒装必须给出路"
    assert not (zh / "commands").exists() and not (zh / "regress-guard-hooks").exists()


def test_allow_dirty_installs_and_stamps(tmp_path, monkeypatch):
    """真机装机 + --allow-dirty → 放行，脏文件落进 .source 戳留痕。"""
    plug = _plugin_copy(tmp_path)
    (plug / "hooks/scripts/lib/journal.py").write_text("dirty = True\n", encoding="utf-8")
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    monkeypatch.setattr(sys, "argv", ["install.py", "--allow-dirty"])
    m.main()
    head = subprocess.run(["git", "-C", str(plug), "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=10).stdout.strip()
    stamp = _stamp(zh)
    assert f"source_commit={head}\n" in stamp, "戳须对得回源码树的提交"
    assert "source_dirty=1\n" in stamp
    assert "source_dirty_files=hooks/scripts/lib/journal.py\n" in stamp


def test_sandbox_install_dirty_source_proceeds(tmp_path, monkeypatch):
    """沙箱装机（设了 REGRESS_ZCODE_HOME）不拦只落戳——开发期的狗粮本就跑在
    未提交的工作树上，拦了等于拦自己开发。"""
    plug = _plugin_copy(tmp_path)
    (plug / "hooks/scripts/lib/journal.py").write_text("dirty = True\n", encoding="utf-8")
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=True)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    m.main()
    assert "source_dirty=1\n" in _stamp(zh)


def test_clean_source_installs_with_clean_stamp(tmp_path, monkeypatch):
    """对照：提交之后源码树干净 → 无参数照常安装，戳记 source_dirty=0。"""
    plug = _plugin_copy(tmp_path)
    (plug / "hooks/scripts/lib/journal.py").write_text("dirty = True\n", encoding="utf-8")
    _git(plug, "commit", "-q", "-am", "x")
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    m.main()
    stamp = _stamp(zh)
    assert "source_dirty=0\n" in stamp and "source_dirty_files" not in stamp


def test_dirty_outside_installed_surface_does_not_block(tmp_path, monkeypatch):
    """README 不进运行副本——它脏不脏与装机无关，不构成拒装理由。"""
    plug = _plugin_copy(tmp_path)
    (plug / "README.md").write_text("edited\n", encoding="utf-8")
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    m.main()
    assert "source_dirty=0\n" in _stamp(zh)


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_does_not_install(tmp_path, monkeypatch, capsys, flag):
    """此前 install.py 不读参数：install.sh --help 会原样透传并直接跑一次完整安装
    ——查个用法就把运行副本覆盖了。"""
    m, zh = _install_module(monkeypatch, ROOT, tmp_path / "home", sandbox=False)
    monkeypatch.setattr(sys, "argv", ["install.py", flag])
    m.main()
    assert "--allow-dirty" in capsys.readouterr().out
    assert not (zh / "commands").exists() and not (zh / "regress-guard-hooks").exists()


def test_unknown_argument_exits_before_copy(tmp_path, monkeypatch):
    """未知参数报错退出（此前静默忽略）——拼错的 --allow-drty 不许被当成普通安装。"""
    plug = _plugin_copy(tmp_path)
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    monkeypatch.setattr(sys, "argv", ["install.py", "--allow-drty"])
    with pytest.raises(SystemExit) as e:
        m.main()
    assert e.value.code == 2
    assert not (zh / "commands").exists()


def test_install_stamp_has_provenance_lines(tmp_path):
    """装机写出的 .source 带来源行（提交号 + 脏文件数）——已装副本能对回源码树。"""
    zh = _sandbox(tmp_path)
    _install(zh)
    stamp = (zh / "regress-guard-hooks" / ".source").read_text(encoding="utf-8")
    assert "source_commit=" in stamp and "source_dirty=" in stamp
    assert "installed_at=" in stamp, "既有时间戳行不得丢"


def test_install_risk_watch_covers_cron_tools(tmp_path):
    """批237（评审 P1-6）：risk_watch 的 PostToolUse 条目含定时任务三工具——
    创建 / 修改 / 删除的调用入账。安装轨与插件轨两处注册面同款（契约测试对
    hooks.json 另有一条）。"""
    zh = _sandbox(tmp_path)
    _install(zh)
    # 按命令末尾的脚本名认条目——不能对整条 JSON 做子串匹配：pytest 用测试函数名
    # 给临时目录命名，本用例的名字里就含 risk_watch，路径会让每条钩子都「命中」
    (entry,) = [e for e in _events(zh)["PostToolUse"]
                if any(str(h.get("command", "")).endswith(" risk_watch.py")
                       for h in e["hooks"])]
    assert set(entry["matcher"].split("|")) >= {
        "Bash", "Edit", "Write", "CronCreate", "CronUpdate", "CronDelete"}


# ─── v2.8.44（批247）：全局指令里的「可用命令」从 commands 目录现取 ──────
# 此前是 install.py 里手写的 14 个——目录里 16 个，/regress-stats 与
# /regress-characterize 没列进去。清单是会腐烂的宣称，目录才是真相。

def _listed_commands(zh):
    import re
    text = (zh / "AGENTS.md").read_text(encoding="utf-8")
    block = text.split("<!-- regress-guard start -->")[1]
    return re.findall(r"/regress-[a-z]+", block.split("可用命令：")[1])


def test_agents_block_lists_every_installed_command(tmp_path, monkeypatch):
    """契约块里的可用命令与 commands 目录逐个相等、按名排序。目录即真相：往目录里
    多放一个命令文件，清单跟着多一个。"""
    plug = _plugin_copy(tmp_path)
    (plug / "commands" / "regress-zzzprobe.md").write_text(
        "---\ndescription: 探针命令\n---\n", encoding="utf-8")
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    m.inject_agents()
    listed = _listed_commands(zh)
    expected = sorted("/" + f[:-3] for f in os.listdir(plug / "commands")
                      if f.endswith(".md"))
    assert listed == expected, (listed, expected)
    assert "/regress-stats" in listed and "/regress-zzzprobe" in listed


def test_agents_block_is_idempotent(tmp_path, monkeypatch):
    """装两次，全局指令一个字节都不变——目录读取顺序不稳，不排序每次装机都会改写它。"""
    plug = _plugin_copy(tmp_path)
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    m.inject_agents()
    first = (zh / "AGENTS.md").read_bytes()
    m.inject_agents()
    assert (zh / "AGENTS.md").read_bytes() == first


def test_agents_block_kept_when_commands_unreadable(tmp_path, monkeypatch, capsys):
    """commands 目录读不到：不把「可用命令」写成空的——那等于宣称没有命令，比旧清单
    更错。告警，原有契约块原样保留（顾问预审的护栏）。"""
    plug = _plugin_copy(tmp_path)
    m, zh = _install_module(monkeypatch, plug, tmp_path / "home", sandbox=False)
    m.inject_agents()
    before = (zh / "AGENTS.md").read_bytes()
    shutil.rmtree(plug / "commands")
    m.inject_agents()
    assert (zh / "AGENTS.md").read_bytes() == before
    assert "commands" in capsys.readouterr().out
