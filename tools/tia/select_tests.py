#!/usr/bin/env python3
"""#694 按改动选测试（原型）。

    python -B tools/tia/select_tests.py --graph GRAPH.json.gz --base SHA --head SHA [--json]

base 应是生成依赖图时的提交：diff 取 base 到 head 的完整差异，不只看最后一个提交。
输出：pytest node id 列表、可直接 `node --test` 的 mjs 列表、每条测试被选中的原因；
命中回退规则时输出 full=true 和原因，不给子集。
"""
from __future__ import annotations

import argparse
import ast
import difflib
import fnmatch
import gzip
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]

# 改到这些就跑全量：它们改变的是「所有测试怎么跑」，依赖图看不到（#694 issue 第 3 条）。
FULL_RUN_PATTERNS = (
    "pytest.ini", "tests/conftest.py", "tests/stubs/*", "tools/quality_gate.py", "tools/fullpytest*",
    "tools/tia/*", "tools/process_tree.py", "requirements*.txt", "package.json", "package-lock.json",
    ".python-version", ".nvmrc", "tools/python_version_guard.py", "sitecustomize.py", "conftest.py",
)
# 原生子进程（powershell/cmd/bash）读的文件，Python/Node 探针都看不到。
NATIVE_SUFFIXES = {".ps1", ".psm1", ".cmd", ".bat", ".vbs", ".sh", ".cs"}
# 只为算「源码身份」才把整棵后端读一遍的模块（#488）；它们的读取不代表测试语义依赖这些文件。
FINGERPRINT_READERS = {"app/backend_source.py"}
# 配置 JSON：顶层键下面是「按 id 索引的条目集合」的，按条目 diff。
JSON_COLLECTIONS = {
    "app/data/model_specs.json": ("chat_models", "image_models", "video_models"),
}
TEST_FILE = re.compile(r"^tests/(?:.*/)?test_[^/]*\.py$")
NODE_TEST = re.compile(r"^tests/canvas_module_units/(test-[^/]*\.mjs)$")
NODE_RUNNER = "tests/test_canvas_module_units.py::CanvasModuleUnitsTests::test_units_"
CACHE_DECORATORS = ("cache", "lru_cache", "cached_property")


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args], cwd=ROOT,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def show(commit: str, path: str) -> str | None:
    result = subprocess.run(["git", "-c", "core.autocrlf=false", "show", f"{commit}:{path}"], cwd=ROOT,
                            capture_output=True)
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- 依赖图

class Graph:
    def __init__(self, path: Path) -> None:
        data = json.loads(gzip.open(path).read())
        self.commit = data["commit"]
        self.paths = data["paths"]
        self.functions = [tuple(value) for value in data["functions"]]
        self.tests = data["tests"]
        self.ctx_tests: dict[str, set[str]] = defaultdict(set)
        for nodeid, info in self.tests.items():
            for ctx in info["ctx"]:
                self.ctx_tests[ctx].add(nodeid)
        self.function_ctx: dict[int, set[str]] = defaultdict(set)
        self.path_ctx: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.readers: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for ctx, deps in data["contexts"].items():
            for fid in deps.get("f", ()):
                self.function_ctx[fid].add(ctx)
            for kind in ("r", "d", "s", "a", "m"):
                for pid in deps.get(kind, ()):
                    self.path_ctx[self.paths[pid].lower()][kind].add(ctx)
            for pid, reader, qualname in deps.get("R", ()):
                self.readers[self.paths[pid].lower()].add((self.paths[reader], qualname))
        self.by_file: dict[str, dict[str, int]] = defaultdict(dict)
        for fid, (file, qualname) in enumerate(self.functions):
            self.by_file[file.lower()][qualname] = fid
        self.test_files: dict[str, list[str]] = defaultdict(list)
        for nodeid in self.tests:
            self.test_files[nodeid.split("::", 1)[0].lower()].append(nodeid)

    def tests_of(self, contexts) -> set[str]:
        found: set[str] = set()
        for ctx in contexts:
            found |= self.ctx_tests.get(ctx, set())
        return found

    def executors(self, file: str, qualnames=None) -> set[str]:
        """执行过 file 里这些函数（None 表示任一函数）的测试。"""
        table = self.by_file.get(file.lower(), {})
        names = table if qualnames is None else [name for name in qualnames if name in table]
        contexts: set[str] = set()
        for name in names:
            contexts |= self.function_ctx.get(table[name], set())
        return self.tests_of(contexts)

    def touching(self, path: str, kinds="rsam") -> set[str]:
        table = self.path_ctx.get(path.lower(), {})
        contexts: set[str] = set()
        for kind in kinds:
            contexts |= table.get(kind, set())
        return self.tests_of(contexts)

    def readers_of(self, path: str) -> set[tuple[str, str]]:
        """{(读取方文件, 函数 qualname)}。"""
        return self.readers.get(path.lower(), set())


# ---------------------------------------------------------------- Python AST

def _strip_docstring(body: list) -> list:
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        return body[1:] or [ast.Pass()]
    return body


class _Stub(ast.NodeTransformer):
    """嵌套的 def/class 只保留表头（名字、参数默认值、装饰器），函数体各自单独比较。"""

    def __init__(self, top: ast.AST) -> None:
        self.top = top

    def _def(self, node):
        if node is self.top:
            node.body = _strip_docstring(node.body)
            self.generic_visit(node)
            return node
        node.body = [ast.Pass()]
        node.decorator_list = [self.visit(item) for item in node.decorator_list]
        return node

    visit_FunctionDef = visit_AsyncFunctionDef = _def

    def visit_ClassDef(self, node):
        if node is self.top:
            node.body = _strip_docstring(node.body)
            self.generic_visit(node)
            return node
        node.body = [ast.Pass()]
        return node


def _dump(node: ast.AST) -> str:
    import copy

    clone = copy.deepcopy(node)
    clone = _Stub(clone).visit(clone)
    return ast.dump(clone, include_attributes=False)


class Definition:
    __slots__ = ("kind", "body", "header", "names", "cached")

    def __init__(self, kind, body, header, names, cached):
        self.kind, self.body, self.header, self.names, self.cached = kind, body, header, names, cached


def _decorator_names(node) -> set[str]:
    names = set()
    for item in node.decorator_list:
        for child in ast.walk(item):
            if isinstance(child, ast.Name):
                names.add(child.id)
            elif isinstance(child, ast.Attribute):
                names.add(child.attr)
    return names


def definitions(source: str) -> tuple[dict[str, Definition], list[tuple[str, ast.stmt | None]]]:
    """qualname（与 co_qualname 规则一致）→ Definition；以及模块顶层「残余」语句。"""
    tree = ast.parse(source)
    found: dict[str, Definition] = {}

    def visit(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = prefix + node.name
                header = "|".join(ast.dump(item, include_attributes=False) for item in node.decorator_list) \
                    + "|" + ast.dump(node.args, include_attributes=False) \
                    + "|" + (ast.dump(node.returns, include_attributes=False) if node.returns else "")
                body_node = ast.FunctionDef(name=node.name, args=ast.arguments(
                    posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
                    body=node.body, decorator_list=[], returns=None, type_params=[])
                found[qualname] = Definition("def", _dump(body_node), header, _referenced(node),
                                             bool(_decorator_names(node) & set(CACHE_DECORATORS)))
                visit(node.body, qualname + ".<locals>.")
            elif isinstance(node, ast.ClassDef):
                qualname = prefix + node.name
                residue = ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords,
                                       body=[_placeholder(item) for item in _strip_docstring(node.body)],
                                       decorator_list=node.decorator_list, type_params=[])
                found[qualname] = Definition("class", ast.dump(residue, include_attributes=False), "",
                                             _referenced(residue), False)
                visit(node.body, qualname + ".")
            else:
                # if/try/with/match 里的 def 不改变 qualname。
                for field in ("body", "orelse", "finalbody"):
                    inner = getattr(node, field, None)
                    if isinstance(inner, list):
                        visit(inner, prefix)
                for branch in [*getattr(node, "handlers", []), *getattr(node, "cases", [])]:
                    visit(branch.body, prefix)

    visit(tree.body, "")
    residue = [(_residue_key(node), node) for node in _strip_docstring(tree.body)]
    return found, residue


def _placeholder(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return ast.Pass()
    return node


def _residue_key(node) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return "def " + node.name
    return ast.dump(_Stub(None).visit(__import__("copy").deepcopy(node)), include_attributes=False)


def _strings(node) -> set[str]:
    return {child.value for child in ast.walk(node) if isinstance(child, ast.Constant) and isinstance(child.value, str)}


def _referenced(node) -> set[str]:
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
        elif isinstance(child, ast.alias):
            names.add(child.asname or child.name.split(".")[0])
            names.add(child.name.rsplit(".", 1)[-1])
        elif isinstance(child, ast.Constant) and isinstance(child.value, str) and child.value.isidentifier():
            names.add(child.value)
    return names


def _bound_names(node) -> set[str] | None:
    """纯绑定语句（赋值、import）绑定的名字；有其他副作用的语句返回 None。"""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {alias.asname or alias.name.split(".")[0] for alias in node.names}
    targets = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    else:
        return None
    names = set()
    for target in targets:
        for child in ast.walk(target):
            if isinstance(child, ast.Name):
                names.add(child.id)
            elif not isinstance(child, (ast.Tuple, ast.List, ast.Starred, ast.Store, ast.Load)):
                return None
    return names


# ---------------------------------------------------------------- 选择

class Selection:
    def __init__(self, graph: Graph) -> None:
        self.graph = graph
        self.tests: dict[str, set[str]] = defaultdict(set)
        self.files: dict[str, set[str]] = defaultdict(set)
        self.full: list[str] = []
        self.notes: list[str] = []

    def add(self, tests, reason: str) -> None:
        for nodeid in tests:
            self.tests[nodeid].add(reason)

    def add_file(self, path: str, reason: str) -> None:
        known = self.graph.test_files.get(path.lower())
        if known:
            self.add(known, reason)
        else:
            self.files[path].add(reason)


def referencers(graph: Graph, module: str, names: set[str], head: str, reason: str, selection: Selection) -> None:
    """module 里绑定的这些名字被哪些函数引用 → 执行过它们的测试。

    别的文件只有导入了 module 才拿得到这些名字，所以候选文件 = module 自己 ∪
    （含这些名字 ∩ 含 module 最后一段名）。不加后一个条件，`import json` 一类改动会选中整个仓库。
    """
    names = {name for name in names if name and len(name) > 2}
    if not names:
        return
    stem = PurePosixPath(module).stem
    if stem == "__init__":
        stem = PurePosixPath(module).parent.name
    args = ["grep", "-l", "-w", "-F"]
    for name in sorted(names):
        args += ["-e", name]
    candidates = {line.split(":", 1)[-1] for line in git(*args, head, "--", "*.py", check=False).splitlines()}
    importers = {line.split(":", 1)[-1] for line in git("grep", "-l", "-w", "-F", "-e", stem, head, "--", "*.py",
                                                         check=False).splitlines()}
    for path in sorted((candidates & importers) | ({module} & candidates)):
        source = show(head, path)
        if source is None:
            continue
        try:
            defs, residue = definitions(source)
        except SyntaxError:
            selection.add(graph.executors(path), f"{reason}（{path} 解析失败，按整模块算）")
            continue
        hits = [qualname for qualname, item in defs.items() if item.names & names]
        if hits:
            selection.add(graph.executors(path, hits), f"{reason}：{path} 里的 {', '.join(sorted(hits)[:3])}")
        if any(node is not None and _referenced(node) & names for key, node in residue if not key.startswith("def ")):
            # 别的模块在导入时就用了这个名字（派生常量等）：按那个模块整体改动算。
            selection.add(graph.executors(path), f"{reason}：{path} 模块级引用")


def python_change(graph: Graph, old_path: str | None, new_path: str | None, base: str, head: str,
                  selection: Selection) -> None:
    # 依赖图里记的是改动前的路径；改名时按旧路径查执行者、拿新内容比较。
    path = old_path or new_path
    old_source = show(base, old_path) if old_path else None
    new_source = show(head, new_path) if new_path else None
    try:
        old_defs, old_residue = definitions(old_source) if old_source is not None else ({}, [])
        new_defs, new_residue = definitions(new_source) if new_source is not None else ({}, [])
    except SyntaxError:
        selection.add(graph.executors(path), f"{path} 语法错误，按整模块算")
        return
    changed_names: set[str] = set()
    for qualname in sorted(set(old_defs) | set(new_defs)):
        old, new = old_defs.get(qualname), new_defs.get(qualname)
        short = qualname.rsplit(".", 1)[-1]
        if old is None:
            # 新增：只有引用它名字的代码（或改过的调用方，它们自己会被选中）才会走到它。
            changed_names.add(short)
            if short.startswith("__") and "." in qualname:
                owner = qualname.rsplit(".", 1)[0]
                selection.add(graph.executors(path, _members(old_defs, owner)), f"{path}: 新增 {qualname}")
            continue
        if new is None:
            selection.add(graph.executors(path, [qualname]), f"{path}: 删除 {qualname}")
            changed_names.add(short)
            continue
        if old.body != new.body:
            if old.kind == "class":
                selection.add(graph.executors(path, _members(old_defs, qualname)), f"{path}: 类体 {qualname}")
                changed_names.add(short)
            else:
                selection.add(graph.executors(path, [qualname]), f"{path}: {qualname}")
                if old.cached:
                    changed_names.add(short)
        if old.header != new.header:
            selection.add(graph.executors(path, [qualname]), f"{path}: {qualname} 表头")
            changed_names.add(short)
    old_keys = [key for key, _ in old_residue]
    new_keys = [key for key, _ in new_residue]
    matcher = difflib.SequenceMatcher(a=old_keys, b=new_keys, autojunk=False)
    opaque = False
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for key, node in old_residue[a1:a2] + new_residue[b1:b2]:
            if key.startswith("def "):
                continue
            names = _bound_names(node)
            if names is None:
                opaque = True
            else:
                changed_names |= names
    if opaque:
        selection.add(graph.executors(path), f"{path}: 模块级语句，按整模块算")
    if changed_names:
        label = ", ".join(sorted(changed_names)[:4])
        if new_path:
            referencers(graph, new_path, changed_names, head, f"{path}: 名字 {label}", selection)
        if old_path:
            referencers(graph, old_path, changed_names, base, f"{path}: 名字（改动前）{label}", selection)


def _members(defs: dict[str, Definition], owner: str) -> list[str]:
    return [owner] + [name for name in defs if name.startswith(owner + ".")]


def json_change(graph: Graph, path: str, base: str, head: str, selection: Selection) -> bool:
    collections = JSON_COLLECTIONS.get(path)
    if collections is None:
        return False
    try:
        old = json.loads(show(base, path) or "{}")
        new = json.loads(show(head, path) or "{}")
    except ValueError:
        return False
    changed_ids: set[str] = set()
    other = False
    for key in set(old) | set(new):
        if old.get(key) == new.get(key):
            continue
        if key in collections and isinstance(old.get(key, {}), dict) and isinstance(new.get(key, {}), dict):
            entries_old, entries_new = old.get(key, {}), new.get(key, {})
            changed_ids |= {entry for entry in set(entries_old) | set(entries_new)
                            if entries_old.get(entry) != entries_new.get(entry)}
        elif not key.startswith("_"):
            other = True
    if other:
        return False
    # 遍历全部条目的目录/契约测试：直接读这个文件的测试，以及读取方在 tests/ 下的共用助手。
    # 产品侧读取方（app/services/model_specs.py）不按「执行过就选」算，否则等于所有生成类测试。
    label = ", ".join(sorted(changed_ids)[:3])
    selection.add(graph.touching(path, "r"), f"{path}: 直接读取（条目 {label}）")
    reader_tests(graph, path, head, selection, only_tests=True)
    if not changed_ids:
        return True
    args = ["grep", "-l", "-F"]
    for entry in sorted(changed_ids):
        args += ["-e", entry]
    for line in git(*args, head, "--", "*.py", "*.mjs", check=False).splitlines():
        found = line.split(":", 1)[1] if ":" in line else line
        if TEST_FILE.match(found) or NODE_TEST.match(found):
            test_file_change(graph, found, selection, f"{path}: 测试引用条目 id")
        elif found.endswith(".py"):
            # 产品代码里写死了这个 id（默认模型、特例分支）：含该字面量的函数的执行者。
            source = show(head, found)
            try:
                _, residue = definitions(source or "")
                tree = ast.parse(source or "")
            except SyntaxError:
                selection.add(graph.executors(found), f"{path}: {found} 引用条目 id")
                continue
            hits = [qualname for qualname, node in _def_nodes(tree) if _strings(node) & changed_ids]
            selection.add(graph.executors(found, hits), f"{path}: {found} 引用条目 id")
            if any(node is not None and not key.startswith("def ") and _strings(node) & changed_ids
                   for key, node in residue):
                selection.add(graph.executors(found), f"{path}: {found} 模块级引用条目 id")
    return True


def _def_nodes(tree: ast.Module):
    stack = [(tree.body, "")]
    while stack:
        body, prefix = stack.pop()
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield prefix + node.name, node
                stack.append((node.body, prefix + node.name + ".<locals>."))
            elif isinstance(node, ast.ClassDef):
                stack.append((node.body, prefix + node.name + "."))
            else:
                for field in ("body", "orelse", "finalbody"):
                    inner = getattr(node, field, None)
                    if isinstance(inner, list):
                        stack.append((inner, prefix))


def test_file_change(graph: Graph, path: str, selection: Selection, reason: str) -> None:
    node = NODE_TEST.match(path)
    if node:
        stem = node.group(1)[len("test-"):-len(".mjs")].replace("-", "_")
        selection.add([NODE_RUNNER + stem], reason)
        return
    selection.add_file(path, reason)


# 依赖图落后候选头超过这么多个提交就不再信它（方案待裁定的阈值）。
GRAPH_MAX_COMMITS = 50


def stale(graph: Graph, head: str) -> str | None:
    probe = subprocess.run(["git", "merge-base", "--is-ancestor", graph.commit, head], cwd=ROOT, capture_output=True)
    if probe.returncode != 0:
        return f"依赖图提交 {graph.commit[:10]} 不在 {head} 的历史上"
    behind = int(git("rev-list", "--count", f"{graph.commit}..{head}").strip() or 0)
    if behind > GRAPH_MAX_COMMITS:
        return f"依赖图落后 {behind} 个提交（阈值 {GRAPH_MAX_COMMITS}）"
    return None


def select(graph: Graph, base: str, head: str) -> Selection:
    selection = Selection(graph)
    for line in git("diff", "--name-status", "-M", base, head).splitlines():
        parts = line.split("\t")
        status = parts[0][0]
        old_path = None if status in "AC" else parts[1]
        new_path = None if status == "D" else parts[-1]
        paths = [path for path in (old_path, new_path) if path]
        for path in paths:
            for pattern in FULL_RUN_PATTERNS:
                if fnmatch.fnmatch(path, pattern):
                    selection.full.append(f"{path} 命中回退规则 {pattern}")
            if PurePosixPath(path).suffix.lower() in NATIVE_SUFFIXES:
                selection.full.append(f"{path} 是原生脚本，探针看不到它读了什么")
        if selection.full:
            continue
        if status != "M":
            # 增删改名：枚举过父目录、或 stat 过这个路径（含「不该存在」的检查）的测试。
            for path in paths:
                selection.add(graph.touching(str(PurePosixPath(path).parent), "d"), f"{path}: {status}，父目录被枚举")
                selection.add(graph.touching(path, "s"), f"{path}: {status}，路径被 stat")
        if new_path and (TEST_FILE.match(new_path) or NODE_TEST.match(new_path)):
            test_file_change(graph, new_path, selection, f"{new_path}: 测试文件改动")
            continue
        if old_path is None:
            continue  # 新增的非测试文件：只有枚举目录的测试和改过的引用方会碰到它。
        suffix = PurePosixPath(old_path).suffix.lower()
        selection.add(graph.touching(old_path, "rsam"), f"{old_path}: 被读取")
        if suffix == ".json" and status == "M" and json_change(graph, old_path, base, head, selection):
            continue
        reader_tests(graph, old_path, head, selection)
        if suffix == ".py":
            python_change(graph, old_path, new_path, base, head, selection)
    return selection


def reader_tests(graph: Graph, path: str, head: str, selection: Selection, only_tests: bool = False) -> None:
    """读取方可能把内容缓存在进程里，后面的测试不再读：按缓存方式补选。

    普通函数（含函数体里自己查模块级字典）：缓存命中时函数体仍会执行，选执行过它的测试即可。
    装饰器缓存（lru_cache 等）命中时函数体不执行；模块级读取存进全局变量：
    这两种都退到「执行过该模块任一函数」加「引用了该函数名」。
    """
    by_reader: dict[str, set[str]] = defaultdict(set)
    for reader, qualname in graph.readers_of(path):
        if reader not in FINGERPRINT_READERS and (not only_tests or reader.startswith("tests/")):
            by_reader[reader].add(qualname)
    for reader, qualnames in sorted(by_reader.items()):
        try:
            defs, _ = definitions(show(head, reader) or "")
        except SyntaxError:
            defs = {}
        plain = sorted(name for name in qualnames if name in defs and not defs[name].cached)
        cached = sorted(qualnames - set(plain))
        if plain:
            selection.add(graph.executors(reader, plain), f"{path}: 读取方 {reader}::{', '.join(plain[:3])}")
        if cached:
            selection.add(graph.executors(reader), f"{path}: 缓存读取方 {reader}::{', '.join(cached[:3])}")
            names = {name.rsplit(".", 1)[-1] for name in cached if name != "<module>"}
            if names:
                referencers(graph, reader, names, head, f"{path}: 缓存读取方 {reader}", selection)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--base")
    parser.add_argument("--head", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--why", action="append", default=[], help="打印匹配这段文字的测试的选中原因")
    args = parser.parse_args(argv)
    graph = Graph(args.graph)
    base = args.base or graph.commit
    selection = select(graph, base, args.head)
    reason = stale(graph, args.head)
    if reason:
        selection.full.append(reason)
    nodeids = sorted(selection.tests)
    node_files = sorted({"tests/canvas_module_units/test-" + nodeid[len(NODE_RUNNER):].replace("_", "-") + ".mjs"
                         for nodeid in nodeids if nodeid.startswith(NODE_RUNNER)})
    result = {
        "base": base, "head": args.head, "full": selection.full,
        "graph_tests": len(graph.tests), "selected": len(nodeids),
        "selected_seconds": round(sum(graph.tests.get(nodeid, {}).get("seconds") or 0 for nodeid in nodeids), 2),
        "nodeids": nodeids, "new_test_files": sorted(selection.files), "node_mjs": node_files,
    }
    if args.json:
        result["reasons"] = {nodeid: sorted(reasons) for nodeid, reasons in selection.tests.items()}
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(json.dumps({key: value for key, value in result.items() if key != "nodeids"}, ensure_ascii=False))
        for nodeid in nodeids:
            print(nodeid)
        for pattern in args.why:
            for nodeid in nodeids:
                if pattern in nodeid:
                    print("WHY", nodeid, sorted(selection.tests[nodeid])[:6])
    return 0


if __name__ == "__main__":
    sys.exit(main())
