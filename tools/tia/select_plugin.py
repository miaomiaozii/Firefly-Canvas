"""#694 只收集选中的测试：`-p tia_select --tia-select=FILE tests`。

FILE 每行一个 node id 或测试文件路径；以 `-` 开头的行是要排除的精确 node id（只在 L2 跑的用例，
所在文件整个被选中时用它剔掉）。由 tools/tia/instrument.py 拷进 guard 目录（名为 tia_select.py）。

不把选中的文件逐个写在命令行上：pytest 对每个命令行参数都会把 tests 包重新收集一遍
（列 450 个文件、逐个过 pytest_collect_file），实测每个参数约 0.15 秒，80 个文件就是 12 秒。
只给一个 `tests` 参数、在 pytest_ignore_collect 里跳过没选中的文件，包只收集一次，
没选中的模块也不会被导入。

与仓库里别的插件同名的钩子用 specname 换个函数名实现：#471 重名守卫不许新增跨模块同名的顶层函数，
pytest_configure 等钩子名在 conftest 和插桩插件里都有。
"""
from __future__ import annotations

from pathlib import Path

import pytest

_files: set[str] = set()
_dirs: set[str] = set()
_ids: set[str] = set()
_excluded: set[str] = set()
_root: Path | None = None


@pytest.hookimpl(specname="pytest_addoption")
def pytest_tia_select_addoption(parser):
    parser.addoption("--tia-select", default=None, help="只收集这个文件里列出的 node id / 测试文件")


@pytest.hookimpl(specname="pytest_configure")
def pytest_tia_select_configure(config):
    global _root
    source = config.getoption("--tia-select")
    if not source:
        return
    _root = Path(config.rootpath)
    for line in Path(source).read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if not entry:
            continue
        if entry.startswith("-"):
            _excluded.add(entry[1:])
            continue
        _ids.add(entry)
        file = entry.split("::", 1)[0].lower()
        _files.add(file)
        parts = file.split("/")
        for index in range(1, len(parts)):
            _dirs.add("/".join(parts[:index]))


def _relative(path: Path) -> str | None:
    try:
        return path.relative_to(_root).as_posix().lower()
    except ValueError:
        return None


def pytest_ignore_collect(collection_path, config):
    if _root is None:
        return None
    relative = _relative(Path(collection_path))
    if relative is None or relative in ("", "."):
        return None
    if collection_path.is_dir():
        return None if relative in _dirs else True
    if relative.endswith(".py") and Path(relative).name != "conftest.py":
        return None if relative in _files else True
    return None


def _wanted(nodeid: str) -> bool:
    if nodeid in _excluded:
        return False
    if nodeid in _ids:
        return True
    # 选中的是文件或类：其下所有用例都要。参数化用例的 id 带方括号，按前缀匹配。
    parts = nodeid.split("::")
    for index in range(1, len(parts)):
        if "::".join(parts[:index]) in _ids:
            return True
    return nodeid.split("[", 1)[0] in _ids


@pytest.hookimpl(specname="pytest_collection_modifyitems")
def pytest_tia_select_modifyitems(config, items):
    if _root is None:
        return
    keep, drop = [], []
    for item in items:
        (keep if _wanted(item.nodeid) else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
