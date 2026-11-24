#!/usr/bin/env python3
"""零依赖全量：把 PyYAML 挡成「没装」，跑一遍测试（v2.8.45，批248）。

插件对外声明运行时零依赖——没装 PyYAML 的用户只有手写兜底解析器。这条路
此前从没在本地全量跑过（CI 各腿都装着 PyYAML），它的毛病因此长期藏着：折行
写的复验命令被截坏 94 条（批246 修）；兜底的回写有 66 份清单写出非法 YAML
（批248 修）。两条都是挡掉 PyYAML 跑一次全量才看见的。

做法：临时目录里放一个 sitecustomize，启动时在导入查找表最前面挂一个查找器，
让 import yaml 报「模块不存在」。经 PYTHONPATH 传给每个 Python 进程——测试
起的钩子是另起的进程，只改 pytest 进程的导入表管不到它们。先探一下
import yaml 是不是真失败了：没挡住就退出 2，否则跑的还是装着 PyYAML 的那条路，
读数是假的。

用法：python3 scripts/zero_dep_check.py [传给 pytest 的参数…]
      默认跑 tests/；有 xdist 就按门禁的方式并行（按文件分组）。
退出码同 pytest（2 = 没能挡住 PyYAML）。
"""
import os
import shutil
import subprocess
import sys
import tempfile

SHIM = '''import sys


class _NoYaml:
    def find_spec(self, name, path=None, target=None):
        if name == "yaml" or name.startswith("yaml."):
            raise ModuleNotFoundError("No module named %r (zero-dependency run)"
                                      % name, name=name)
        return None


sys.meta_path.insert(0, _NoYaml())
'''


def main(argv=None, shim_text=SHIM):
    """shim_text 是写进临时 sitecustomize 的内容——只给测试用（传空串模拟
    「sitecustomize 加载不上」，验没挡住时会不会拒绝）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    args = list(sys.argv[1:] if argv is None else argv) or [os.path.join("tests")]
    tmp = tempfile.mkdtemp(prefix="rg-zero-dep-")
    try:
        with open(os.path.join(tmp, "sitecustomize.py"), "w", encoding="utf-8") as f:
            f.write(shim_text)
        env = dict(os.environ)
        env["PYTHONPATH"] = tmp + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONUTF8"] = "1"
        probe = subprocess.run([sys.executable, "-c", "import yaml"], env=env,
                               capture_output=True, text=True)
        if probe.returncode == 0 or "zero-dependency run" not in (probe.stderr or ""):
            print("zero_dep_check: 没能挡住 PyYAML（sitecustomize 没被加载——"
                  "python 是不是带了 -S 或 -E？）——这次跑的不是零依赖路径",
                  file=sys.stderr)
            return 2
        try:
            import xdist  # noqa: F401
            args = ["-n", "auto", "--dist", "loadfile"] + args
        except ImportError:
            pass
        print("zero_dep_check: PyYAML 已挡住，测试进程与钩子子进程都走手写兜底",
              file=sys.stderr)
        return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
                              cwd=root, env=env).returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
