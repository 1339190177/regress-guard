"""scripts/zero_dep_check.py（批248）：零依赖全量检查自身的两条护栏。

插件对外声明运行时零依赖，没装 PyYAML 的用户只有手写兜底解析器——这条路
此前从没在本地全量跑过。脚本负责把它变成一条可重复的命令；这里钉住它不会
给出假读数。
"""
import os
import subprocess
import sys

SCRIPT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..",
                                      "scripts", "zero_dep_check.py"))


def _run(*args):
    env = dict(os.environ, PYTHONUTF8="1")
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env,
                          timeout=300)


def _module():
    import importlib.util as ilu
    spec = ilu.spec_from_file_location("zero_dep_check_under_test", SCRIPT)
    m = ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_blocks_pyyaml_for_every_process():
    """挡得住：挑一条「没有 PyYAML 就跳过」的用例——挡住了它会跳过而不是通过。"""
    r = _run("tests/test_manifest_parser.py::test_yaml_error_names_file_line",
             "-q", "-rs", "--tb=short")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "PyYAML 已挡住" in r.stderr and "skipped" in r.stdout, (r.stdout, r.stderr)


def test_refuses_when_pyyaml_cannot_be_blocked(tmp_path, capsys):
    """没挡住时退出 2、一个测试都不跑。sitecustomize 加载不上时（解释器带了 -S
    之类），跑的还是装着 PyYAML 的那条路，读数是假的，不能当成通过。
    这台机器的解释器不认环境变量里的 -S，所以用空垫片模拟同一种情形。"""
    m = _module()
    rc = m.main(["tests/test_template_norms.py::test_template_has_path_norm", "-q"],
                shim_text="")
    err = capsys.readouterr().err
    assert rc == 2 and "没能挡住" in err, (rc, err)
