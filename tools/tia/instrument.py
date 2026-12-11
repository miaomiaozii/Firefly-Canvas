"""#694 把依赖记录探针装进 quality_gate 生成的 guard 目录。

原型阶段不改 tools/quality_gate.py：在 isolated_environment() 写出 guard 之后，
把探针拷过去，并在 sitecustomize.py / node-guard.cjs 末尾挂一行加载。
探针放在 guard 目录里，是因为门已经保证所有受信 Python/Node 子进程都会带上它
（PYTHONPATH 首项、NODE_OPTIONS --require），探针自己不需要再穿透子进程环境。
"""
from __future__ import annotations

import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
PYTHON_HOOK = "\nimport tia_probe  # noqa: E402,F401  #694\n"
NODE_HOOK = "\nrequire(require('node:path').join(__dirname, 'tia-node-probe.cjs'));\n"


def install_selector(guard_root: Path) -> None:
    """只拷选择插件（`-p tia_select`）：不插桩的选中运行也要用，且被测树里未必有 tools/tia。"""
    shutil.copyfile(HERE / "select_plugin.py", guard_root / "tia_select.py")


def install_probe(guard_root: Path) -> None:
    install_selector(guard_root)
    shutil.copyfile(HERE / "probe.py", guard_root / "tia_probe.py")
    shutil.copyfile(HERE / "pytest_plugin.py", guard_root / "tia_pytest.py")
    shutil.copyfile(HERE / "node_probe.cjs", guard_root / "tia-node-probe.cjs")
    for name, hook in (("sitecustomize.py", PYTHON_HOOK), ("node-guard.cjs", NODE_HOOK)):
        path = guard_root / name
        text = path.read_text(encoding="utf-8")
        if hook not in text:
            path.write_text(text + hook, encoding="utf-8", newline="\n")
