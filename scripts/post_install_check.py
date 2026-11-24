#!/usr/bin/env python3
"""安装后自检（v1.76 起；批135 增④；批228 增⑤）：五查一屏——公网用户装完即知好坏。

①语法面：已装目录全部 *.py py_compile 零错（半拷贝/截断文件当场现形）
②注册面：hooks.json 引用的每个脚本文件在已装目录存在（注册了却缺文件=首次
  使用才炸的最阴形态）
③版本面：.source 戳 source_version 与源仓 plugin.json 一致（装旧不知旧）
④注册重复面：config.json Stop 事件只许一组 regress 条目（独立 stop_notify
  残留=每次 Stop 双发；批135 install.sh 幂等过滤修复的装完即验）
⑤失败策略面：config.json 的守卫条目（提交门禁/边界守卫/执行阀）须带
  onError:"deny"——缺了它，钩子超时或被杀时宿主默认放行（注册面回退装完即知）
任一红 → exit 1 + 修复指引——装坏要大声失败（顾问"勿砍"项）。

用法：post_install_check.py [源仓根] [已装目录] [config.json]
缺省：源仓=脚本上两级；已装=~/.zcode/regress-guard-hooks；config=~/.zcode/cli/config.json
"""
import json
import os
import sys


def _referenced_scripts(src_root):
    """hooks.json 里 command 串引用到的脚本文件名集合（递归遍历嵌套结构）。"""
    names = set()

    def scan(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "command" and isinstance(v, str):
                    for tok in v.replace('"', " ").split():
                        if tok.endswith((".py", ".js")) and "/" in tok:
                            names.add(os.path.basename(tok))
                else:
                    scan(v)
        elif isinstance(node, list):
            for item in node:
                scan(item)

    try:
        with open(os.path.join(src_root, "hooks", "hooks.json"),
                  encoding="utf-8") as f:
            scan(json.load(f))
    except (OSError, json.JSONDecodeError):
        pass
    return names


def _read_provenance(installed):
    """.source 戳的来源行 → (提交号, 脏文件数, 脏文件串)；无来源行返回 None。"""
    fields = {}
    try:
        with open(os.path.join(installed, ".source"), encoding="utf-8") as f:
            for line in f:
                if line.startswith(("source_commit=", "source_dirty=",
                                    "source_dirty_files=")):
                    k, v = line.rstrip("\n").split("=", 1)
                    fields[k] = v.strip()
    except OSError:
        return None
    if "source_dirty" not in fields:
        return None
    try:
        return (fields.get("source_commit", "unknown"),
                int(fields["source_dirty"] or 0), fields.get("source_dirty_files", ""))
    except ValueError:
        return None


def main(src_root=None, installed=None, config_json=None):
    src_root = src_root or os.path.abspath(
        os.path.join(os.path.dirname(__file__), ".."))
    installed = installed or os.path.join(
        os.path.expanduser("~/.zcode"), "regress-guard-hooks")
    config_json = config_json or os.path.join(
        os.path.expanduser("~/.zcode"), "cli", "config.json")
    fails = []

    # ① 语法面
    py_files = []
    for base, _dirs, files in os.walk(installed):
        if "__pycache__" in base:
            continue
        py_files += [os.path.join(base, f) for f in files if f.endswith(".py")]
    syntax_bad = []
    for p in py_files:
        try:
            with open(p, encoding="utf-8") as f:
                compile(f.read(), p, "exec")  # 纯语法检，不写 pyc
        except Exception as e:
            syntax_bad.append(f"{os.path.relpath(p, installed)}: {e}")
    if syntax_bad:
        fails.append("语法面")
        print(f"❌ 语法面：{len(syntax_bad)} 个文件编译失败")
        for b in syntax_bad[:5]:
            print(f"   · {b}")
    else:
        print(f"✅ 语法面：{len(py_files)} 个 .py 全部编译通过")

    # ② 注册面（v1.94.0：basename 全树搜——部署布局合法搬位；120 把
    #    self_heal 挪进 lib/ 后根目录假设假红过一次，装完即红的误导面）
    _installed_names = set()
    for base, _dirs, files in os.walk(installed):
        if "__pycache__" in base:
            continue
        _installed_names.update(files)
    missing = [n for n in sorted(_referenced_scripts(src_root))
               if n not in _installed_names]
    if missing:
        fails.append("注册面")
        print(f"❌ 注册面：hooks.json 引用但已装目录缺失 {len(missing)} 个：")
        for n in missing[:5]:
            print(f"   · {n}")
    else:
        refs = _referenced_scripts(src_root)
        print(f"✅ 注册面：hooks.json 引用的 {len(refs)} 个脚本全部在位")

    # ③ 版本面
    try:
        src_ver = json.load(open(
            os.path.join(src_root, ".zcode-plugin", "plugin.json"),
            encoding="utf-8"))["version"]
    except Exception as e:
        src_ver = None
        fails.append("版本面")
        print(f"❌ 版本面：源仓 plugin.json 读不了：{e}")
    stamp_ver = None
    try:
        for line in open(os.path.join(installed, ".source"), encoding="utf-8"):
            if line.startswith("source_version="):
                stamp_ver = line.split("=", 1)[1].strip()
    except OSError:
        pass
    form = ".source 戳"
    if stamp_ver is None:
        # 插件形态（v1.84，市场源安装无戳）：比已装 plugin.json（顾问缓：
        # 探测不到软提示不计红）
        try:
            stamp_ver = json.load(open(
                os.path.join(installed, ".zcode-plugin", "plugin.json"),
                encoding="utf-8"))["version"]
            form = "plugin.json"
        except Exception:
            if src_ver:
                print("⚠️ 版本面：无 .source 戳也无已装 plugin.json"
                      "（非本插件安装形态？）——软提示不计红")
    if src_ver and stamp_ver == src_ver:
        tag = f"（{form}）" if stamp_ver else ""
        print(f"✅ 版本面：已装 v{stamp_ver} == 源仓 v{src_ver}{tag}")
    elif src_ver and stamp_ver:
        fails.append("版本面")
        print(f"❌ 版本面：已装 v{stamp_ver}（{form}） != 源仓 v{src_ver}")

    # ③b 来源提示（批233，评审 P1-8）：.source 戳的提交号与脏标记——装进去的
    #     到底是哪个提交。只提示不计红：自检跑在装机之后，木已成舟，红只会误导；
    #     旧戳没有这几行则不提。
    prov = _read_provenance(installed)
    if prov is not None:
        commit, dirty_n, dirty_files = prov
        if dirty_n:
            shown = f"（{dirty_files}）" if dirty_files else ""
            print(f"⚠️ 来源面：已装副本来自含 {dirty_n} 个未提交改动的源码树"
                  f"（提交 {commit}）{shown}——实时钩子跑的就是这份未过门禁的代码")
        else:
            print(f"ℹ️ 来源面：已装副本来自提交 {commit}，装机面干净")

    # ④ 注册重复面（批135）：config Stop 事件只许一组 regress 条目
    #    （install.sh 旧幂等过滤只认 reflection_check——独立 stop_notify 残留
    #    =每次 Stop 双发，冷却去重兜底但属注册漂移，装完即知）
    try:
        _ev = json.load(open(config_json, encoding="utf-8")
                        ).get("hooks", {}).get("events", {})
        _stop = _ev.get("Stop", []) or []
        _ours = [e for e in _stop
                 if "regress-guard" in json.dumps(e)
                 or "reflection_check" in json.dumps(e)]
        stop_dup = len(_ours) > 1
    except Exception:
        stop_dup = False  # config 不可读=非本插件装机形态，不在此查红
    if stop_dup:
        fails.append("注册重复面")
        print("❌ 注册重复面：config.json Stop 事件存在多条 regress 条目"
              "（独立 stop_notify 残留）——重跑 install.sh 幂等清理")
    else:
        print("✅ 注册重复面：Stop 事件无重复 regress 条目")

    # ⑤ 失败策略面（批228，评审 P0-1）：守卫条目须 onError:"deny"。ZCode 运行时
    #    只在 onError=="deny" 且事件为 PreToolUse 时把钩子超时/被杀判为拦，缺省
    #    放行；脚本内的 exit 2 兜不到「进程被宿主杀掉」这一段。守卫=经 launcher
    #    的提交门禁（裸 launcher）、边界守卫、执行阀；先读后改是质量闸，不在此查。
    try:
        _pt = json.load(open(config_json, encoding="utf-8")
                        ).get("hooks", {}).get("events", {}).get("PreToolUse", []) or []
        _guards = []
        for _e in _pt:
            for _h in _e.get("hooks", []):
                _toks = (str(_h.get("command", "")) + " " + " ".join(
                    map(str, _h.get("args", [])))).replace('"', " ").split()
                if not _toks:
                    continue
                if (_toks[-1].endswith("launcher.js")
                        or any(t.endswith(("boundary_guard.py", "execution_valve.py"))
                               for t in _toks)):
                    _guards.append((_toks[-1], _h))
        _lax = [name for name, _h in _guards if _h.get("onError") != "deny"]
        if not _guards:
            print("⚠️ 失败策略面：config.json 无守卫条目（非本插件安装形态）——软提示不计红")
        elif _lax:
            fails.append("失败策略面")
            print(f"❌ 失败策略面：{len(_lax)} 个守卫条目缺 onError:\"deny\""
                  "（钩子超时/被杀时宿主默认放行）：")
            for name in _lax[:5]:
                print(f"   · {name}")
        else:
            print(f"✅ 失败策略面：{len(_guards)} 个守卫条目均 onError:\"deny\"")
    except Exception:
        print("⚠️ 失败策略面：config.json 不可读（非本插件安装形态）——软提示不计红")

    if fails:
        print(f"\n自检未过（{'/'.join(fails)}）——请重跑 bash "
              f"{os.path.join(src_root, 'install.sh')}；仍红则 "
              f"bash {os.path.join(src_root, 'uninstall.sh')} 后重装", file=sys.stderr)
        return 1
    print("自检五查全绿（语法/注册/版本/注册重复/失败策略）")
    return 0


if __name__ == "__main__":
    # 批228：第三参（config.json）此前从未被传入——docstring 写了、main() 收了，
    # 入口却只转发前两个，④⑤ 两查一直在读真机默认路径（沙箱装机自检名义上
    # 「不碰真机」，实际碰了；第四查恰好恒绿所以没暴露）。
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None,
                  sys.argv[2] if len(sys.argv) > 2 else None,
                  sys.argv[3] if len(sys.argv) > 3 else None))
