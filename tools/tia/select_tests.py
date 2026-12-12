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
import atexit
import difflib
import fnmatch
import functools
import gzip
import json
import re
import subprocess
import sys
import threading
import warnings
from collections import defaultdict
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]

# 改到这些就跑全量：它们改变的是「所有测试怎么跑」，依赖图看不到（#694 issue 第 3 条）。
FULL_RUN_PATTERNS = (
    "pytest.ini", "*conftest.py", "tests/stubs/*", "tools/quality_gate.py", "tools/fullpytest_par.py",
    "tools/tia/*", "tools/process_tree.py", "requirements*", "package.json", "package-lock.json",
    "jsconfig.json", "packages/*", ".python-version", ".nvmrc", "tools/python_version_guard.py",
    "sitecustomize.py",
)
# 改动文件数超过这个值按全量算：大面积改名、格式化一类提交，逐个映射既慢又容易漏。
MAX_CHANGED_FILES = 200
# 依赖图里没人读过、也不该被测试读的扩展名；不在这里、又没人读过的扩展名按「未知类型」回退全量（裁定 8）。
INERT_PATTERNS = ("docs/*", "*.md", "lessons/*", "reference/*", ".github/*", "LICENSE", "NOTICE*")
# 靠后端源码指纹（app/backend_source.py，#488）工作的测试。探针不记指纹读取（裁定 6），
# 所以指纹实现改了、或后端 .py 增删改名时，靠这张显式名单选中它们。
FINGERPRINT_TESTS = ("tests/test_backend_version_488.py", "tests/test_refresh_cache_exit.py")
FINGERPRINT_SOURCES = ("app/backend_source.py", "app/backend_version.py")
FINGERPRINT_SCOPE = re.compile(r"^(?:[^/]+\.py|(?:app|plan_ir)/.+\.py)$")
# 分片权重表只决定全量怎么分片、L1 怎么分成本档，不改变任何测试的行为，所以不回退全量（#694 第 15 轮追加裁定 3）；
# 分片变化暴露的顺序依赖由 L2 兜底。它的读取方 fullpytest_par 和 cost_tiers 都在 pytest 外跑，
# 图里只记到整仓扫描的守卫，按名单补选用真读取方读它的测试。
SHARD_WEIGHTS = "tools/fullpytest_durations.json"
SHARD_WEIGHT_TESTS = ("tests/test_fullpytest_durations_694.py",)
# python -I / -E 起的子进程不读 PYTHONPATH，guard 的 sitecustomize 和探针都加载不进去：子进程导入和读了什么，
# 图里一概没有（裁定 7：变异批量全量里 test_image_adapter_wire_571 红了，图没选中）。
# 这类测试文件在任何非惰性改动时整文件都选；文件清单在 head 上现扫，新写的也跟得上。
# 正则同时给 git grep -E 和 re 用，只能写两边都认的子集。
ISOLATED_PYTHON = r"""sys\.executable, *(['"][^'"]*['"], *)*['"]-[A-Za-z]*[IE][A-Za-z]*['"]"""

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


def launches_isolated_python(text: str) -> bool:
    return re.search(ISOLATED_PYTHON, text) is not None


def isolated_child_tests(head: str) -> list[str]:
    found = tia_git("grep", "-l", "-E", ISOLATED_PYTHON, head, "--", "tests", check=False)
    paths = (line.split(":", 1)[-1] for line in found.splitlines() if line)
    return sorted(path for path in paths if TEST_FILE.match(path))


def tia_git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args], cwd=ROOT,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


@functools.lru_cache(maxsize=8192)
def git_cached(*args: str) -> str:
    """只给按提交 SHA 查的只读命令用（grep、show）：结果不会变。"""
    return tia_git(*args, check=False)


class _Blobs:
    """常驻的 `git cat-file --batch`。一次选择要读几百个文件，逐个 `git show` 在 Windows 上每次约 60 ms（改 app/core.py 常量时 752 次 = 50 s）。"""

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        # run_selected 在后台线程里规划，超预算时主线程接着做逐文件检查：请求和应答不能交错。
        self.lock = threading.Lock()

    def read(self, spec: str) -> bytes | None:
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.process = subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE,
                                                stdout=subprocess.PIPE)
                atexit.register(self.process.stdin.close)
            self.process.stdin.write(spec.encode("utf-8") + b"\n")
            self.process.stdin.flush()
            header = self.process.stdout.readline().split()
            if len(header) != 3 or not header[2].isdigit():
                return None
            data = self.process.stdout.read(int(header[2]))
            self.process.stdout.read(1)
            return data if header[1] == b"blob" else None


_BLOBS = _Blobs()


@functools.lru_cache(maxsize=8192)
def show(commit: str, path: str) -> str | None:
    data = _BLOBS.read(f"{commit}:{path}")
    return None if data is None else data.decode("utf-8", errors="replace")


WORD = re.compile(rb"[A-Za-z0-9_]+")


class _WordIndex:
    """head 上所有 .py 的词 → 文件。

    referencers 每追一层都要问「哪些文件含这些名字、含模块名」。逐次 `git grep` 每次约 0.09 s，
    4a9dcabe（#690）一次规划要 532 次 = 48 s；整树建一次索引约 0.5 s。
    词的切法与 `git grep -w` 相同：[A-Za-z0-9_] 的连续段（git 的字符分类只认 ASCII）。
    """

    def __init__(self, head: str) -> None:
        listing = subprocess.run(["git", "ls-tree", "-r", "-z", head], cwd=ROOT, capture_output=True,
                                 check=True).stdout
        rows = []
        for entry in listing.split(b"\0"):
            meta, _, path = entry.partition(b"\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == b"blob" and path.endswith(b".py"):
                rows.append((parts[2], path.decode("utf-8", errors="replace")))
        process = subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE)

        def feed():
            # 先写完全部请求再读会死锁：cat-file 的输出填满管道后不再读输入。
            process.stdin.write(b"".join(sha + b"\n" for sha, _ in rows))
            process.stdin.close()

        threading.Thread(target=feed, daemon=True).start()
        self.blobs: dict[str, bytes] = {}
        self.index: dict[bytes, set[str]] = defaultdict(set)
        for _, path in rows:
            header = process.stdout.readline().split()
            data = b""
            if len(header) == 3 and header[2].isdigit():
                data = process.stdout.read(int(header[2]))
                process.stdout.read(1)
            self.blobs[path] = data
            for word in set(WORD.findall(data)):
                self.index[word].add(path)
        process.wait()

    def files_with(self, words) -> set[str]:
        found: set[str] = set()
        for word in words:
            raw = word.encode("utf-8")
            if WORD.fullmatch(raw):
                found |= self.index.get(raw, set())
            else:
                # 非 ASCII 名字按子串找：只会多选。
                found |= {path for path, data in self.blobs.items() if raw in data}
        return found


@functools.lru_cache(maxsize=4)
def python_words(head: str) -> _WordIndex:
    return _WordIndex(head)


# ---------------------------------------------------------------- 依赖图

GRAPH_READ_ERRORS = (OSError, EOFError, ValueError, KeyError, TypeError, IndexError)
# 每次装图在 graphs/<提交>.json.gz 另存一份，留最近这么多份（约 10 MB）：分支落后 main 几次合入，
# 还能找到它基于的那份图，不必退成全量（#768）。
GRAPH_HISTORY = 8


class Graph:
    def __init__(self, path: Path) -> None:
        # with 不能省：读失败时异常的 traceback 会拉住文件句柄，Windows 上装图的 os.replace 就替换不了它。
        with gzip.open(path) as handle:
            data = json.loads(handle.read())
        self.path = path
        self.commit = data["commit"]
        self.meta = data.get("meta", {})
        self.not_passed = data.get("not_passed", {})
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
        self.read_suffixes = {PurePosixPath(path).suffix.lower() for path, kinds in self.path_ctx.items()
                              if kinds.get("r") or kinds.get("m") or kinds.get("a")}
        self.read_suffixes |= {PurePosixPath(file).suffix.lower() for file in self.by_file}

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
    """def 的 node 是原始定义节点，class 的 node 是去掉成员定义后的类体。

    body/header 只在比较改动前后时才用，按需算：referencers 一次规划要过几百个文件，
    提前 dump 每个定义在 4a9dcabe（#690）上占 26 s。
    """
    __slots__ = ("kind", "node", "cached", "_body", "_header", "lines", "span")

    def __init__(self, kind: str, node: ast.AST, cached: bool = False, lines: list[str] | None = None,
                 span: tuple[int, int] | None = None) -> None:
        self.kind, self.node, self.cached = kind, node, cached
        self._body: str | None = None
        self._header: str | None = None
        self.lines, self.span = lines, span

    def same_text(self, other: Definition) -> bool:
        """源码行完全相同就不必 dump：同样的文本解析出同样的树。

        改动文件里绝大多数定义没动，逐个 deepcopy+dump 在 4a9dcabe（#690）上占 4 s。文本不同仍按 dump 比，
        只改注释或空白的定义照旧算未改。
        """
        if self.lines is None or other.lines is None or self.span is None or other.span is None:
            return False
        (a, b), (c, d) = self.span, other.span
        return self.lines[a:b] == other.lines[c:d]

    @property
    def body(self) -> str:
        if self._body is None:
            node = self.node
            if self.kind == "class":
                self._body = ast.dump(node, include_attributes=False)
            else:
                self._body = _dump(ast.FunctionDef(name=node.name, args=ast.arguments(
                    posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
                    body=node.body, decorator_list=[], returns=None, type_params=[]))
        return self._body

    @property
    def header(self) -> str:
        if self._header is None:
            node = self.node
            self._header = "" if self.kind == "class" else (
                "|".join(ast.dump(item, include_attributes=False) for item in node.decorator_list)
                + "|" + ast.dump(node.args, include_attributes=False)
                + "|" + (ast.dump(node.returns, include_attributes=False) if node.returns else ""))
        return self._header


def _decorator_names(node) -> set[str]:
    names = set()
    for item in node.decorator_list:
        for child in ast.walk(item):
            if isinstance(child, ast.Name):
                names.add(child.id)
            elif isinstance(child, ast.Attribute):
                names.add(child.attr)
    return names


@functools.lru_cache(maxsize=4096)
def parse_python(source: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(source)


# 模块级绑定的名字最多追这么多层（再往下按整模块算）。不设限时 045cad75→93ea0a45 选一次超过 10 分钟。
MAX_NAME_DEPTH = 2


@functools.lru_cache(maxsize=4096)
def definitions(source: str) -> tuple[dict[str, Definition], list[tuple[str, ast.stmt | None]]]:
    """qualname（与 co_qualname 规则一致）→ Definition；以及模块顶层「残余」语句。

    残余语句里 def/class 的键是 "def 名字"，其余语句的键是 ""；比较用的键由 residue_keys 按需算。
    """
    tree = parse_python(source)
    found: dict[str, Definition] = {}
    lines = source.splitlines()

    def span(node) -> tuple[int, int]:
        return min([node.lineno, *(item.lineno for item in node.decorator_list)]) - 1, node.end_lineno

    def visit(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = prefix + node.name
                found[qualname] = Definition("def", node, bool(_decorator_names(node) & set(CACHE_DECORATORS)),
                                             lines, span(node))
                visit(node.body, qualname + ".<locals>.")
            elif isinstance(node, ast.ClassDef):
                qualname = prefix + node.name
                residue = ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords,
                                       body=[_placeholder(item) for item in _strip_docstring(node.body)],
                                       decorator_list=node.decorator_list, type_params=[])
                found[qualname] = Definition("class", residue, lines=lines, span=span(node))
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
    residue = [("def " + node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                else "", node) for node in _strip_docstring(tree.body)]
    return found, residue


def residue_keys(residue) -> list[str]:
    return [key or _residue_key(node) for key, node in residue]


def _placeholder(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return ast.Pass()
    return node


def _residue_key(node) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return "def " + node.name
    return ast.dump(_Stub(None).visit(__import__("copy").deepcopy(node)), include_attributes=False)


def _string_constants(node) -> set[str]:
    return {child.value for child in ast.walk(node) if isinstance(child, ast.Constant) and isinstance(child.value, str)}


class _Refs:
    __slots__ = ("ids", "attrs", "tails", "imports", "extra", "referenced")


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _refs(node) -> _Refs:
    """子树里出现的名字，挂在节点上只算一次。

    referencers 对同一批文件会被调几百次（每次名字不同），每次重走 AST 在 4a9dcabe（#690）上占 33 s。
    节点来自 parse_python 的缓存，挂的结果跟着同一棵树走。嵌套的 def/class 用它自己挂着的结果：
    整模块和外层函数各自重走一遍里层的子树，在 #690 上又占 7 s。
    """
    refs = getattr(node, "_tia_refs", None)
    if refs is not None:
        return refs
    ids: set[str] = set()
    attrs: set[str] = set()
    tails: set[str] = set()
    referenced: set[str] = set()
    imports: dict[str, list[tuple[str, str]]] = defaultdict(list)
    pending = [node]
    while pending:
        child = pending.pop()
        if child is not node and isinstance(child, _SCOPES):
            inner = _refs(child)
            ids |= inner.ids
            attrs |= inner.attrs
            tails |= inner.tails
            referenced |= inner.extra
            for module, pairs in inner.imports.items():
                imports[module] += pairs
            continue
        pending.extend(ast.iter_child_nodes(child))
        if isinstance(child, ast.Name):
            ids.add(child.id)
        elif isinstance(child, ast.Attribute):
            attrs.add(child.attr)
        elif isinstance(child, ast.alias):
            referenced.add(child.asname or child.name.split(".")[0])
            referenced.add(child.name.rsplit(".", 1)[-1])
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            tails.add(child.value.rsplit(".", 1)[-1])
            if child.value.isidentifier():
                referenced.add(child.value)
        elif isinstance(child, ast.ImportFrom):
            imports[(child.module or "").rsplit(".", 1)[-1]] += [
                (alias.name, alias.asname or alias.name) for alias in child.names]
    refs = _Refs()
    refs.ids, refs.attrs, refs.tails, refs.imports, refs.extra = ids, attrs, tails, dict(imports), referenced
    refs.referenced = ids | attrs | referenced
    node._tia_refs = refs
    return refs


def _referenced(node) -> set[str]:
    return _refs(node).referenced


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
        self.alarms: list[str] = []
        # 直接执行到改动函数（或本身被改）的测试文件。L1 让它们各自进新进程跑：#699 的 wire_583
        # 排在先建好共享 TLS context 的文件后面，红被盖住；单独跑 10 条红 9 条。只经调用链选中的不算，
        # 全算的话 4a9dcabe 一类大改动要多开 300 多个进程。
        self.direct_files: set[str] = set()

    def add(self, tests, reason: str, direct: bool = False) -> None:
        for nodeid in tests:
            self.tests[nodeid].add(reason)
            if direct and not nodeid.startswith(NODE_RUNNER):
                self.direct_files.add(nodeid.split("::", 1)[0])

    def add_file(self, path: str, reason: str, direct: bool = False) -> None:
        known = self.graph.test_files.get(path.lower())
        if known:
            self.add(known, reason, direct)
        else:
            self.files[path].add(reason)
            if direct:
                self.direct_files.add(path)

    def add_files(self, paths, reason: str) -> None:
        for path in paths:
            self.add_file(path, reason)


def referencers(graph: Graph, module: str, names: set[str], head: str, reason: str, selection: Selection,
                seen: set[tuple[str, str]] | None = None, depth: int = 0) -> None:
    """module 里绑定的这些名字被哪些函数引用 → 执行过它们的测试。

    别的文件只有导入了 module 才拿得到这些名字，所以候选文件 = module 自己 ∪
    （含这些名字 ∩ 含 module 最后一段名）。不加后一个条件，`import json` 一类改动会选中整个仓库。
    模块级纯绑定语句（`TABLE = {NB3: ...}`、`from m import X`）用到这些名字时，继续追它绑定的名字；
    只有带副作用的模块级语句才按整模块算。整模块算在 firefly_generation.py 上是 2453 条。
    """
    seen = set() if seen is None else seen
    names = {name for name in names if name and len(name) > 2 and (module, name) not in seen}
    if not names:
        return
    seen.update((module, name) for name in names)
    stem = PurePosixPath(module).stem
    if stem == "__init__":
        stem = PurePosixPath(module).parent.name
    words = python_words(head)
    candidates = words.files_with(names)
    importers = words.files_with([stem])
    for path in sorted((candidates & importers) | ({module} & candidates)):
        source = show(head, path)
        if source is None:
            continue
        try:
            defs, residue = definitions(source)
        except SyntaxError:
            selection.add(graph.executors(path), f"{reason}（{path} 解析失败，按整模块算）")
            continue
        if path == module:
            uses = lambda node: bool(_referenced(node) & names)  # noqa: E731
        else:
            bare = _imported_from(parse_python(source), stem, names)
            uses = lambda node: _uses(node, bare, names, stem)  # noqa: E731
        hits: list[str] = []
        for qualname, item in defs.items():
            if item.node is not None and uses(item.node):
                # 类体在导入时执行，执行记录落不到具体测试上：按成员算。
                hits += _members(defs, qualname) if item.kind == "class" else [qualname]
        if hits:
            selection.add(graph.executors(path, hits), f"{reason}：{path} 里的 {', '.join(sorted(set(hits))[:3])}")
        bound, opaque = _residue_hits(residue, uses, names, stem)
        if opaque:
            selection.add(graph.executors(path), f"{reason}：{path} 模块级语句引用，按整模块算")
        bound -= names if path == module else set()
        if bound and depth >= MAX_NAME_DEPTH:
            selection.add(graph.executors(path), f"{reason}：{path} 模块级绑定追到第 {depth} 层，按整模块算")
        elif bound:
            referencers(graph, path, bound, head, f"{reason} → {path} 模块级 {', '.join(sorted(bound)[:3])}",
                        selection, seen, depth + 1)


def _residue_hits(residue, uses, changed: set[str] = frozenset(), stem: str = "") -> tuple[set[str], bool]:
    """用到这些名字的模块级语句：纯绑定的返回它绑定的名字，其他的标 opaque。

    `from m import ...` 只算被改的那几个名字（`import *` 算全部被改的名字）。
    按整条语句算时，main.py:46 的 `from app.core import *` 和 main.py:1569 那条 500 多个名字的 import
    会把 app/core.py 一个常量的改动扩成全仓 9153 条。
    """
    bound: set[str] = set()
    opaque = False
    for key, node in residue:
        if node is None or key.startswith("def ") or not uses(node):
            continue
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    bound |= set(changed)
                elif alias.name in changed:
                    bound.add(alias.asname or alias.name)
            continue
        names = _bound_names(node)
        if names is None:
            opaque = True
        else:
            bound |= names
    return bound, opaque


def _imported_from(tree: ast.Module, stem: str, names: set[str]) -> set[str]:
    """别的文件里，裸名字只有经 `from <stem> import X [as Y]`（或 import *）才指向那个模块的 X。

    不这样区分，被改模块新增 `from PIL import Image` 会把所有自己导入了 PIL Image、
    又碰巧 import 了这个模块的文件整片选中（33c92ca8 回放：9153 条全选）。
    """
    bare: set[str] = set()
    for name, bound in _refs(tree).imports.get(stem, ()):
        if name == "*":
            bare |= names
        elif name in names:
            bare.add(bound)
    return bare


def _uses(node, bare: set[str], names: set[str], stem: str) -> bool:
    """属性访问（module.X）和字符串（patch 目标、getattr）按名字算；裸名字只认从该模块导入的。

    从该模块 import 这些名字本身也算：模块级的 re-export 要按整模块引用处理。
    """
    refs = _refs(node)
    if any(name == "*" or name in names for name, _ in refs.imports.get(stem, ())):
        return True
    return not (refs.ids.isdisjoint(bare) and refs.attrs.isdisjoint(names) and refs.tails.isdisjoint(names))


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
        # 嵌套函数的名字只在外层函数里可见；它的增删和表头改动已经让外层函数体不同、被选中。
        # 按名字追会拖进同文件里所有 `.checkpoint()` 一类同名属性调用（37d7fc92 回放多选 1500 条）。
        changed_names_sink = set() if ".<locals>." in qualname else changed_names
        if old is None:
            # 新增：只有引用它名字的代码（或改过的调用方，它们自己会被选中）才会走到它。
            changed_names_sink.add(short)
            if short.startswith("__") and "." in qualname:
                owner = qualname.rsplit(".", 1)[0]
                selection.add(graph.executors(path, _members(old_defs, owner)), f"{path}: 新增 {qualname}", True)
            continue
        if new is None:
            selection.add(graph.executors(path, [qualname]), f"{path}: 删除 {qualname}", True)
            changed_names_sink.add(short)
            continue
        if old.same_text(new):
            continue
        if old.body != new.body:
            if old.kind == "class":
                selection.add(graph.executors(path, _members(old_defs, qualname)), f"{path}: 类体 {qualname}", True)
                changed_names_sink.add(short)
            else:
                selection.add(graph.executors(path, [qualname]), f"{path}: {qualname}", True)
                if old.cached:
                    changed_names_sink.add(short)
        if old.header != new.header:
            selection.add(graph.executors(path, [qualname]), f"{path}: {qualname} 表头", True)
            changed_names_sink.add(short)
    old_keys = residue_keys(old_residue)
    new_keys = residue_keys(new_residue)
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
    for line in tia_git(*args, head, "--", "*.py", "*.mjs", check=False).splitlines():
        found = line.split(":", 1)[1] if ":" in line else line
        if TEST_FILE.match(found) or NODE_TEST.match(found):
            test_file_change(graph, found, selection, f"{path}: 测试引用条目 id")
        elif found.endswith(".py"):
            # 产品代码里写死了这个 id（默认模型、特例分支）：含该字面量的函数的执行者。
            source = show(head, found)
            try:
                _, residue = definitions(source or "")
                tree = parse_python(source or "")
            except SyntaxError:
                selection.add(graph.executors(found), f"{path}: {found} 引用条目 id")
                continue
            hits = [qualname for qualname, node in _def_nodes(tree) if _string_constants(node) & changed_ids]
            selection.add(graph.executors(found, hits), f"{path}: {found} 引用条目 id")
            bound, opaque = _residue_hits(residue, lambda node: bool(_string_constants(node) & changed_ids))
            if opaque:
                selection.add(graph.executors(found), f"{path}: {found} 模块级语句引用条目 id")
            if bound:
                referencers(graph, found, bound, head, f"{path}: {found} 模块级常量引用条目 id", selection)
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


def test_file_change(graph: Graph, path: str, selection: Selection, reason: str, direct: bool = False) -> None:
    node = NODE_TEST.match(path)
    if node:
        stem = node.group(1)[len("test-"):-len(".mjs")].replace("-", "_")
        selection.add([NODE_RUNNER + stem], reason)
        return
    selection.add_file(path, reason, direct)


# 依赖图上次整图重建落后候选头超过这么多个提交就算过期（#694 裁定 2）。
# 增量并图只前移 diff 的起点，不重置这个年龄：没重跑的测试的边一直是整图那次的，要靠 L2 定期校准。
GRAPH_MAX_COMMITS = 50


def history_commit(head: str) -> str:
    # 提交前 head 是 write-tree 得到的树，没有历史；祖先和新鲜度按它将要挂上的 HEAD 算。
    if git_cached("cat-file", "-t", head).strip() == "tree":
        return tia_git("rev-parse", "HEAD").strip()
    return head


def is_ancestor(commit: str, head: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, head], cwd=ROOT,
                          capture_output=True).returncode == 0


def history_stamps(store: Path) -> list[tuple[int, Path]]:
    """graphs/ 下的图和它们的安装时刻，新的在前。"""
    stamped = []
    for path in (store / "graphs").glob("*.json.gz"):
        try:
            stamped.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue  # 并发装图刚清掉
    return sorted(stamped, reverse=True)


def history_graphs(store: Path) -> list[Path]:
    return [path for _, path in history_stamps(store)]


def load_graph(store: Path, head: str) -> Graph:
    """先用当前图；它读不出或不是 head 的祖先，就换 graphs/ 里最新的、是祖先的那份（#768）。

    换到的图只替换图本身：diff 起点、50 提交阈值、整图年龄和环境检查都照旧对它算。
    一份都换不到就交回当前图（读不出则抛原异常），由 graph_staleness 和调用方照旧判全量。
    """
    target = history_commit(head)
    try:
        graph, failure = Graph(store / "graph.json.gz"), None
    except GRAPH_READ_ERRORS as error:
        graph, failure = None, error
    if graph is not None and is_ancestor(graph.commit, target):
        return graph
    for path in history_graphs(store):
        commit = path.name.removesuffix(".json.gz")
        if not is_ancestor(commit, target):
            continue
        try:
            candidate = Graph(path)
        except GRAPH_READ_ERRORS:
            continue
        if candidate.commit == commit:
            return candidate
    if graph is None:
        raise failure
    return graph


def graph_staleness(graph: Graph, head: str) -> str | None:
    head = history_commit(head)
    if not is_ancestor(graph.commit, head):
        return f"依赖图提交 {graph.commit[:10]} 不在 {head} 的历史上"
    behind = int(tia_git("rev-list", "--count", f"{graph.commit}..{head}").strip() or 0)
    if behind > GRAPH_MAX_COMMITS:
        return f"依赖图落后 {behind} 个提交（阈值 {GRAPH_MAX_COMMITS}）"
    full = graph.meta.get("full_commit")
    if full and full != graph.commit:
        age = int(tia_git("rev-list", "--count", f"{full}..{head}", check=False).strip() or GRAPH_MAX_COMMITS + 1)
        if age > GRAPH_MAX_COMMITS:
            return f"依赖图上次整图重建在 {age} 个提交之前（阈值 {GRAPH_MAX_COMMITS}），等 L2 重建"
    return None


def changed_files(base: str, head: str) -> list[tuple[str, str | None, str | None]]:
    """[(状态字母, 旧路径, 新路径)]。"""
    rows = []
    for line in tia_git("diff", "--name-status", "-M", base, head).splitlines():
        parts = line.split("\t")
        status = parts[0][0]
        rows.append((status, None if status in "AC" else parts[1], None if status == "D" else parts[-1]))
    return rows


def environment_mismatch(graph: Graph) -> list[str]:
    import platform

    reasons = []
    if graph.meta.get("complete") != "1":
        reasons.append("依赖图没有标记为完整全量构建（meta.complete）")
    if graph.meta.get("python") and graph.meta["python"] != platform.python_version():
        reasons.append(f"Python {platform.python_version()} 与构图时 {graph.meta['python']} 不同")
    node = graph.meta.get("node")
    if node:
        found = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
        if found != node:
            reasons.append(f"Node {found or '缺失'} 与构图时 {node} 不同")
    return reasons


def select(graph: Graph, base: str, head: str) -> Selection:
    selection = Selection(graph)
    rows = changed_files(base, head)
    if len(rows) > MAX_CHANGED_FILES:
        selection.full.append(f"改动 {len(rows)} 个文件（阈值 {MAX_CHANGED_FILES}）")
        return selection
    # 依赖记录不全的测试：构图时没通过（失败、跳过、xfail）的只记到了早退之前的那部分。
    selection.add(graph.not_passed, "构图时未通过，依赖记录不全")
    if any(not any(fnmatch.fnmatch(path, pattern) for pattern in INERT_PATTERNS)
           for row in rows for path in row[1:] if path):
        selection.add_files(isolated_child_tests(head), "用 python -I/-E 起子进程，探针看不到子进程的依赖")
    for status, old_path, new_path in rows:
        if status != "M" and any(FINGERPRINT_SCOPE.match(path or "") for path in (old_path, new_path)):
            selection.add_files(FINGERPRINT_TESTS, f"{old_path or new_path}: {status}，后端源码指纹范围变化")
        if (old_path or new_path) in FINGERPRINT_SOURCES:
            selection.add_files(FINGERPRINT_TESTS, f"{old_path or new_path}: 指纹实现")
        if SHARD_WEIGHTS in (old_path, new_path):
            selection.add_files(SHARD_WEIGHT_TESTS, f"{SHARD_WEIGHTS}: 分片权重表的读取方")
    for path in sorted({path for row in rows for path in row[1:] if path}):
        for pattern in FULL_RUN_PATTERNS:
            if fnmatch.fnmatch(path, pattern):
                selection.full.append(f"{path} 命中回退规则 {pattern}")
        if PurePosixPath(path).suffix.lower() in NATIVE_SUFFIXES:
            selection.full.append(f"{path} 是原生脚本，探针看不到它读了什么")
    if selection.full:
        return selection
    for status, old_path, new_path in rows:
        paths = [path for path in (old_path, new_path) if path]
        if selection.full:
            continue
        if status != "M":
            # 增删改名：枚举过父目录、或 stat 过这个路径（含「不该存在」的检查）的测试。
            for path in paths:
                selection.add(graph.touching(str(PurePosixPath(path).parent), "d"), f"{path}: {status}，父目录被枚举")
                selection.add(graph.touching(path, "s"), f"{path}: {status}，路径被 stat")
        if new_path and (TEST_FILE.match(new_path) or NODE_TEST.match(new_path)):
            test_file_change(graph, new_path, selection, f"{new_path}: 测试文件改动", direct=True)
            continue
        suffix = PurePosixPath(old_path or new_path).suffix.lower()
        # 内容改动不影响「存不存在」：stat 只对增删改名算。firefly_projects.py 被 5182 个上下文 stat 过（linecache.checkcache）。
        touched = graph.touching(old_path, "ram" if status == "M" else "rsam") if old_path else set()
        if not touched and suffix not in graph.read_suffixes and not suffix == ".py":
            if any(fnmatch.fnmatch(path, pattern) for path in paths for pattern in INERT_PATTERNS):
                selection.notes.append(f"{old_path or new_path}: 惰性文件，不选")
            else:
                selection.full.append(f"{old_path or new_path}: 未知类型 {suffix or '(无扩展名)'}，依赖图里没人读过")
                selection.alarms.append(f"未知文件类型 {suffix or '(无扩展名)'}: {old_path or new_path}")
            continue
        if old_path is None:
            continue  # 新增的非测试文件：只有枚举目录的测试和改过的引用方会碰到它。
        selection.add(touched, f"{old_path}: 被读取")
        if not touched and suffix != ".py":
            selection.notes.append(f"{old_path}: 没有测试读过它（无覆盖）")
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
    # 产品代码读 .py 只有两种：后端指纹（单独处理）和 traceback/warnings 经 linecache 取源码行。
    # 后者是噪声：69c24247 的图里 main.py::protect_api_origin 「读」了 api_service_restart.py，会带出 3917 条。
    source_file = path.endswith(".py")
    by_reader: dict[str, set[str]] = defaultdict(set)
    for reader, qualname in graph.readers_of(path):
        if source_file and not reader.startswith(("tests/", "tools/")):
            continue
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


def _select_tests_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--base")
    parser.add_argument("--head", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--why", action="append", default=[], help="打印匹配这段文字的测试的选中原因")
    parser.add_argument("--replay", action="store_true",
                        help="回放历史提交：允许图提交不是 head 的祖先，不查环境版本")
    args = parser.parse_args(argv)
    result = select_for_diff(Graph(args.graph), args.base, args.head, replay=args.replay)
    nodeids = result["nodeids"]
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(json.dumps({key: value for key, value in result.items() if key not in ("nodeids", "reasons")},
                         ensure_ascii=False))
        for nodeid in nodeids:
            print(nodeid)
        for pattern in args.why:
            for nodeid in nodeids:
                if pattern in nodeid:
                    print("WHY", nodeid, result["reasons"][nodeid][:6])
    return 0


def select_for_diff(graph: Graph, base: str | None, head: str, replay: bool = False) -> dict:
    base = base or graph.commit
    selection = select(graph, base, head)
    if not replay:
        reason = graph_staleness(graph, head)
        if reason:
            selection.full.append(reason)
        selection.full += environment_mismatch(graph)
    nodeids = sorted(selection.tests)
    node_files = sorted({"tests/canvas_module_units/test-" + nodeid[len(NODE_RUNNER):].replace("_", "-") + ".mjs"
                         for nodeid in nodeids if nodeid.startswith(NODE_RUNNER)})
    return {
        "base": base, "head": head, "full": selection.full, "alarms": selection.alarms, "notes": selection.notes,
        "changed": [list(row) for row in changed_files(base, head)],
        "graph_tests": len(graph.tests), "selected": len(nodeids),
        "selected_seconds": round(sum(graph.tests.get(nodeid, {}).get("seconds") or 0 for nodeid in nodeids), 2),
        "nodeids": nodeids, "new_test_files": sorted(selection.files), "node_mjs": node_files,
        "direct_files": sorted(selection.direct_files),
        "reasons": {nodeid: sorted(reasons) for nodeid, reasons in selection.tests.items()},
    }


if __name__ == "__main__":
    sys.exit(_select_tests_main())
