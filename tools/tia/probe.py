"""#694 依赖记录探针：在被测进程里记下「每个上下文碰过哪些函数和文件」。

由 tools/tia/instrument.py 拷进 quality_gate 的 guard 目录（名为 tia_probe.py），
并在 guard 的 sitecustomize.py 末尾 import。这样 pytest worker 和所有经
_GuardedPopen 启动、强制带 guard PYTHONPATH 的 Python 子进程都会加载它。

记录内容（路径都是相对工作树的 POSIX 路径，大小写保持调用方原样）：
  f  执行过的函数（文件, 规范化 qualname）——sys.monitoring PY_START
  r  读过的文件（open 审计事件，排除 importlib 自己的读）
  d  枚举过的目录（os.listdir / os.scandir 审计事件；glob、iterdir、walk 都走这两个）
  s  stat/exists 过的路径（包括不存在的，用来覆盖「某文件不该存在」类断言）
  a  子进程命令行里出现的仓库内路径（原生子进程读文件我们看不到，只能记参数）
  c  调用过的项目内 lru_cache 函数（cache:<file>::<qualname>，建图时并入该缓存上下文的依赖）
solo 进程里 r/d/a 不靠审计钩子，由入口包装函数记（见 SOLO_ENV）。
输出：<run_root>/tia/py-<pid>-<time_ns>.jsonl（pid 会被复用，文件名带启动时刻）。
"""
import functools
import os
import sys
import threading
import time

_monitoring = sys.monitoring
# 0 调试器、1 coverage、2 profiler、5 optimizer 是约定占用的；3 留给本探针。
_TOOL = 3
_DISABLE = _monitoring.DISABLE

_tree = os.environ.get("FIREFLY_QUALITY_GATE_FULLPYTEST_TREE") or os.getcwd()
_ROOT = os.path.normcase(os.path.abspath(_tree)).rstrip("\\/") + os.sep
_ROOT_LEN = len(_ROOT)
_OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tia")
_IMPORT_FRAME = "<frozen importlib"

_real_open = os.open
_real_write = os.write
_real_close = os.close
_real_getframe = sys._getframe
_real_abspath = os.path.abspath
_real_normcase = os.path.normcase
_real_fspath = os.fspath
# 测试会 patch time.time/monotonic 并给有限的 side_effect；探针多取一次就会改变测试结果。
_now = time.time

# 子进程可能随时被测试杀掉，所以默认逐条落盘；pytest 插件会切成按测试成批写。
_buffered = False
_lines = []
_started = _now()
# Windows 会很快复用 pid；文件名带启动时刻，同 pid 的两个进程不会写进同一个文件。
_out_path = os.path.join(_OUT, f"py-{os.getpid()}-{time.time_ns()}.jsonl")

_MISS = object()
_code_rel = {}
_path_rel = {}
_code_key = {}

_ctx = "proc"
_stack = []
_data = {}


def _new_bucket():
    return {"f": set(), "r": set(), "d": set(), "s": set(), "a": set(), "R": set(), "c": set()}


_cur = _data.setdefault(_ctx, _new_bucket())


def _jsonable(value):
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _emit(record):
    line = _jsonable(record) + "\n"
    if _buffered:
        _lines.append(line)
        return
    _write_lines([line])


_descriptor = None


def _write_lines(lines):
    # 描述符常开、直接 os.write：进程被 TerminateProcess 杀掉时，已写的内容已在内核里，不会丢。
    global _descriptor
    if not lines:
        return
    if _descriptor is None:
        try:
            _descriptor = _real_open(_out_path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                                     0o600)
        except OSError:
            return
    try:
        _real_write(_descriptor, "".join(lines).encode("utf-8"))
    except OSError:
        pass


def _rel(path, cwd=None):
    """仓库内路径 → 相对 POSIX 路径；仓库外、.git、__pycache__ → None。"""
    if type(path) is str and cwd is None:
        cached = _path_rel.get(path, _MISS)
        if cached is not _MISS:
            return cached
    else:
        cached = _MISS
    try:
        text = _real_fspath(path)
        if isinstance(text, bytes):
            text = os.fsdecode(text)
        if cwd is not None and not os.path.isabs(text):
            text = os.path.join(_real_fspath(cwd), text)
        absolute = _real_abspath(text)
    except Exception:
        return None
    if _real_normcase(absolute).startswith(_ROOT):
        relative = absolute[_ROOT_LEN:].replace("\\", "/")
        if relative.startswith(".git/") or relative == ".git" or "__pycache__" in relative:
            relative = None
    else:
        relative = None
    # 相对路径依赖当前目录，不能缓存。
    if cached is _MISS and type(path) is str and cwd is None and os.path.isabs(path) and len(_path_rel) < 100000:
        _path_rel[path] = relative
    return relative


def _code_file(filename):
    relative = _code_rel.get(filename, _MISS)
    if relative is _MISS:
        relative = _rel(filename) if not filename.startswith("<") else None
        if relative is not None and not relative.endswith(".py"):
            relative = None
        _code_rel[filename] = relative
    return relative


def _qualname(code):
    # lambda、生成器表达式等跟着外层 def 走：外层没执行，它们也不会被创建。
    parts = []
    for part in code.co_qualname.split("."):
        if part.startswith("<") and part != "<locals>":
            break
        parts.append(part)
    while parts and parts[-1] == "<locals>":
        parts.pop()
    if code.co_name == "<module>" or not parts:
        return "<module>"
    return ".".join(parts)


def _on_start(code, offset):
    if _code_file(code.co_filename) is not None:
        functions = _cur["f"]
        if code not in functions:
            functions.add(code)
            if not _buffered:
                _emit({"t": "ctx", "ctx": _ctx, "f": sorted(_function_keys((code,)))})
    return _DISABLE


def _function_keys(codes):
    keys = set()
    for code in codes:
        key = _code_key.get(code)
        if key is None:
            key = _code_key[code] = (_code_file(code.co_filename), _qualname(code))
        keys.add(key)
    return keys


def _bucket_record(ctx, bucket):
    record = {"t": "ctx", "ctx": ctx}
    functions = _function_keys(bucket["f"])
    if functions:
        record["f"] = sorted(functions)
    for kind in ("r", "d", "s", "a", "R", "c"):
        if bucket[kind]:
            record[kind] = sorted(bucket[kind])
    return record if len(record) > 2 else None


def flush(ctx=None):
    """把上下文的依赖写盘并清空（ctx=None 表示全部）。"""
    names = [ctx] if ctx is not None else list(_data)
    for name in names:
        bucket = _data.get(name)
        if bucket is None:
            continue
        # 非成批模式下每条依赖已在发生时写过。
        record = _bucket_record(name, bucket) if _buffered else None
        if record is not None:
            _emit(record)
        for values in bucket.values():
            values.clear()
    if _buffered:
        lines = _lines[:]
        del _lines[:]
        _write_lines(lines)


def _activate(ctx):
    global _ctx, _cur
    _ctx = ctx
    _cur = _data.get(ctx)
    if _cur is None:
        _cur = _data[ctx] = _new_bucket()
    # 每次切换都重新打开已 DISABLE 的代码对象：同一函数在新上下文里要再记一次。
    _monitoring.restart_events()


def push(ctx):
    _stack.append(_ctx)
    _activate(ctx)


def pop():
    _activate(_stack.pop() if _stack else "proc")


def current():
    return _ctx


def set_buffered(value):
    global _buffered
    _buffered = value


def _add_unbuffered(kind, value):
    bucket = _cur
    values = bucket[kind]
    if value in values:
        return
    values.add(value)
    if not _buffered:
        # 子进程：逐条写，防止被测试 kill 时丢依赖。
        _emit({"t": "ctx", "ctx": _ctx, kind: [value]})


# 测试跑在这些文件的栈帧里，但它们不是「发起读取的项目代码」；不跳过的话 pytest 自己的收集扫描
# 会全记进 proc，每条测试都依赖整棵 tests/。它们自己的改动由选择器的回退规则兜底。
_HARNESS = frozenset({"tools/fullpytest_par.py", "tools/quality_gate.py", "tools/process_tree.py"})
# #488 源码指纹为算身份读遍整个后端：记下来会让依赖它的测试对任何 .py 改动都被选中。
# 靠指纹的测试改由选择器的显式名单（tools/tia/risk_rules.json 的 fingerprint_tests）兜底。
_FINGERPRINT_READERS = frozenset({"app/backend_source.py"})
_INLINE = ("<string>", "<stdin>")


def _project_frame(depth):
    """从第 depth 层往上找发起这次文件操作的项目代码。

    返回 None：不记（importlib 自己的读、pytest/site 的扫描）。
    返回 ""：由 python -c 之类的内联代码发起，记但没有读取方。
    其余："发起方文件\t函数"。产品代码常把读到的数据缓存在进程里（lru_cache、模块级字典），
    只有第一条触发读取的测试能记到 r；记下读取方（R），选择器就能把后来走缓存的测试一起选上。
    精确到函数：按模块算时，测试文件自己读源码的一个助手会拉上同文件全部用例。
    """
    try:
        frame = _real_getframe(depth)
    except ValueError:
        return None
    if frame.f_code.co_filename.startswith(_IMPORT_FRAME):
        return None
    inline = False
    for _ in range(60):
        if frame is None:
            break
        filename = frame.f_code.co_filename
        relative = _code_file(filename)
        if relative in _FINGERPRINT_READERS:
            return None
        if relative is not None and relative not in _HARNESS:
            return relative + "\t" + _qualname(frame.f_code)
        if filename in _INLINE:
            inline = True
        frame = frame.f_back
    return "" if inline else None


def _audit_open(args):
    path, mode = args[0], args[1]
    if isinstance(path, int):
        return
    if mode is not None and any(flag in mode for flag in "wax+"):
        return
    if mode is None and len(args) > 2 and isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR):
        return
    relative = _rel(path)
    if relative is None:
        return
    # 0 _project_frame、1 _audit_open、2 _audit、3 调用 open 的代码。
    reader = _project_frame(3)
    if reader is None:
        # 测试服务返回静态文件时，starlette 在 anyio 工作线程里读，栈上没有项目帧；只按栈过滤，
        # 浏览器旅程对 static/js、static/css 一条读取都记不到（#694 阶段 2 实测 canvas-snap.js 0 条旅程）。
        # 非 Python 的项目文件照记；.py/.pyc 仍不记，免得 import 和 pytest 扫描把整棵 tests/ 记进来。
        if relative.endswith((".py", ".pyc")) or _real_getframe(3).f_code.co_filename.startswith(_IMPORT_FRAME):
            return
        _add_unbuffered("r", relative)
        return
    _add_unbuffered("r", relative)
    if reader and not reader.startswith(relative + "\t"):
        _add_unbuffered("R", relative + "\t" + reader)


def _audit_dir(args):
    path = args[0] if args else None
    if path is None:
        path = "."
    if isinstance(path, int):
        return
    relative = _rel(path)
    if relative is None or _project_frame(3) is None:
        return
    _add_unbuffered("d", relative or ".")


def _split_command(text):
    # Windows 上 guard 可能已把参数拼成 list2cmdline 字符串；只要切出引号段和空白段，不必完整解析转义。
    import re

    return [quoted or bare for quoted, bare in re.findall(r'"([^"]*)"|(\S+)', text)]


def _audit_popen(args):
    command = args[1]
    cwd = args[2]
    if isinstance(command, bytes):
        command = os.fsdecode(command)
    if isinstance(command, str):
        command = _split_command(command)
    elif not hasattr(command, "__iter__"):
        command = [command]
    for argument in command:
        try:
            text = os.fsdecode(_real_fspath(argument))
        except TypeError:
            continue
        if not text or text.startswith("-") or len(text) > 400:
            continue
        if "/" not in text and "\\" not in text and "." not in text:
            continue
        relative = _rel(text, cwd if cwd is not None else os.getcwd())
        if relative:
            _add_unbuffered("a", relative)


def _audit_sqlite(args):
    database = args[0] if args else None
    if database is None or isinstance(database, int):
        return
    relative = _rel(database)
    if relative and _project_frame(3) is not None:
        _add_unbuffered("r", relative)


_handlers = {
    "sqlite3.connect": _audit_sqlite,
    "open": _audit_open,
    "os.listdir": _audit_dir,
    "os.scandir": _audit_dir,
    "subprocess.Popen": _audit_popen,
}


def _audit(event, args, _lookup=_handlers.get):
    # 解释器收尾时模块全局变量会被置成 None，所以查表函数绑在默认参数上。
    try:
        handler = _lookup(event)
        if handler is not None:
            handler(args)
    except:  # noqa: E722  收尾阶段连 Exception 这个名字都可能查不到。
        pass


_live = [True]


def _wrap_stat(function):
    def wrapper(*args, _live=_live, **kwargs):
        path = args[0] if args else kwargs.get("path")
        if _live[0] and path is not None and not isinstance(path, int):
            try:
                relative = _rel(path)
                # 0 _project_frame、1 wrapper、2 调用方。
                if relative and _project_frame(2) is not None:
                    _add_unbuffered("s", relative)
            except Exception:
                pass
        return function(*args, **kwargs)

    wrapper.__name__ = getattr(function, "__name__", "stat")
    wrapper.__qualname__ = wrapper.__name__
    wrapper.__doc__ = getattr(function, "__doc__", None)
    wrapper.__wrapped_tia__ = function
    return wrapper


def _replace_os_function(name, wrapped):
    original = getattr(os, name)
    # shutil/pathlib 会用「函数 in os.supports_*」判断能力，包装后要保持同样的成员关系。
    for capability in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks", "supports_effective_ids"):
        members = getattr(os, capability, None)
        if members is not None and original in members:
            members.add(wrapped)
    setattr(os, name, wrapped)


def _install_stat_wrappers():
    for name in ("stat", "lstat"):
        _replace_os_function(name, _wrap_stat(getattr(os, name)))
    for name in ("exists", "lexists", "isfile", "isdir", "islink"):
        original = getattr(os.path, name, None)
        if original is not None:
            setattr(os.path, name, _wrap_stat(original))


# #764：审计钩子装上就卸不掉，每个审计事件都要调它，包括 deepcopy 记忆表里每次 id() 抛的 builtins.id
# （500 节点用例约 590 万次）。空钩子就让这条用例的 apply 慢 1.5 倍，探针的钩子慢 2 倍多，
# 墙钟预算必红。所以 solo 进程（只跑断言绝对墙钟预算的用例）不装钩子，改在 Python 层包住
# 这五类事件的入口，调同一套处理函数。包装函数直接调处理函数，栈深和钩子一样（3 是调用方）。
# 绕过这些入口的读取（直接 _io.FileIO(path)、探针启动前就绑走的 open）记不到，
# 所以只在 solo 进程这样做；进程角色由 tools/fullpytest_par.py 的 SOLO_ENV 告诉探针。
SOLO_ENV = "FIREFLY_QUALITY_GATE_FULLPYTEST_SOLO"


def _open_arguments(args, kwargs):
    return (args[0] if args else kwargs.get("file"), args[1] if len(args) > 1 else kwargs.get("mode", "r"), 0)


def _os_open_arguments(args, kwargs):
    return (args[0] if args else kwargs.get("path"), None, args[1] if len(args) > 1 else kwargs.get("flags", 0))


def _path_arguments(args, kwargs):
    return (args[0] if args else kwargs.get("path"),)


def _database_arguments(args, kwargs):
    return (args[0] if args else kwargs.get("database"),)


def _wrap_call(function, event, arguments):
    def wrapper(*args, _live=_live, _lookup=_handlers.get, **kwargs):
        if _live[0]:
            handler = _lookup(event)
            if handler is not None:
                try:
                    handler(arguments(args, kwargs))
                except Exception:
                    pass
        return function(*args, **kwargs)

    wrapper.__name__ = getattr(function, "__name__", event)
    wrapper.__qualname__ = getattr(function, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(function, "__doc__", None)
    wrapper.__wrapped_tia__ = function
    return wrapper


def _wrap_audit(function):
    # subprocess.Popen 的事件是 subprocess.py 里调 sys.audit 抛的，包住 sys.audit 就能收到。
    def audit(event, *args, _live=_live, _lookup=_handlers.get):
        if _live[0]:
            handler = _lookup(event)
            if handler is not None:
                try:
                    handler(args)
                except Exception:
                    pass
        return function(event, *args)

    audit.__name__ = audit.__qualname__ = "audit"
    audit.__doc__ = function.__doc__
    audit.__wrapped_tia__ = function
    return audit


def _install_call_wrappers():
    import builtins
    import io
    # sqlite3.connect 的事件由 C 抛；先导入才包得住，sqlite3 在被测进程里迟早也会被导入。
    import sqlite3
    import sqlite3.dbapi2

    opened = _wrap_call(builtins.open, "open", _open_arguments)
    builtins.open = io.open = opened
    _replace_os_function("open", _wrap_call(os.open, "open", _os_open_arguments))
    _replace_os_function("listdir", _wrap_call(os.listdir, "os.listdir", _path_arguments))
    _replace_os_function("scandir", _wrap_call(os.scandir, "os.scandir", _path_arguments))
    sqlite3.connect = sqlite3.dbapi2.connect = _wrap_call(sqlite3.connect, "sqlite3.connect", _database_arguments)
    sys.audit = _wrap_audit(sys.audit)


_real_lru_cache = functools.lru_cache
_main_thread = threading.main_thread()


def _cached(user_function, maxsize, typed):
    code = getattr(user_function, "__code__", None)
    filename = getattr(code, "co_filename", None)
    relative = _code_file(filename) if isinstance(filename, str) else None
    if relative is None:
        return _real_lru_cache(maxsize, typed)(user_function)
    key = "cache:" + relative + "::" + _qualname(code)
    live, link, enter, leave, current_thread = _live, _add_unbuffered, push, pop, threading.current_thread

    def compute(*args, **kwargs):
        # 只在主线程切上下文：上下文栈是全局的，别的线程压栈会和测试的 push/pop 交错，把后一条测试的依赖记到前一条名下。
        if not live[0] or current_thread() is not _main_thread:
            return user_function(*args, **kwargs)
        enter(key)
        try:
            return user_function(*args, **kwargs)
        finally:
            leave()

    cached = _real_lru_cache(maxsize, typed)(compute)

    @functools.wraps(user_function)
    def wrapper(*args, **kwargs):
        if live[0]:
            link("c", key)
        return cached(*args, **kwargs)

    wrapper.cache_info = cached.cache_info
    wrapper.cache_clear = cached.cache_clear
    wrapper.cache_parameters = cached.cache_parameters
    return wrapper


def _lru_cache(maxsize=128, typed=False):
    """项目代码里的 lru_cache/cache：命中缓存时函数体不执行，只有第一个算出结果的上下文记下了依赖
    （变异 m34：test_canvas_coupling_report 的 19 条测试只有 2 条被记成依赖画布 JS，fast 门禁红的 2 条没选中）。
    改成每次调用都在当前上下文记一个 cache: 链接，未命中时的计算记进独立的 cache: 上下文；
    建图时链接到它的测试都继承它的依赖。签名和参数校验照抄 functools.lru_cache。"""
    if isinstance(maxsize, int):
        maxsize = max(maxsize, 0)
    elif callable(maxsize) and isinstance(typed, bool):
        return _cached(maxsize, 128, typed)
    elif maxsize is not None:
        raise TypeError("Expected first argument to be an integer, a callable, or None")

    def decorating_function(user_function):
        return _cached(user_function, maxsize, typed)

    return decorating_function


def _wrap_record_child():
    site = sys.modules.get("sitecustomize")
    original = getattr(site, "_record_child", None)
    if original is None:
        return

    def _record_child(pid, target):
        # 子进程的依赖按「谁在什么上下文里起的它」归属，不按它继承到的 PYTEST_CURRENT_TEST：
        # setUpClass 里起的服务属于整个类，不属于恰好排第一的那条测试。
        _emit({"t": "spawn", "pid": pid, "ctx": _ctx, "time": _now()})
        if _buffered:
            flush_lines()
        return original(pid, target)

    site._record_child = _record_child


def flush_lines():
    lines = _lines[:]
    del _lines[:]
    _write_lines(lines)


def _stop_probe():
    # 先停掉回调：之后的模块清理会把本模块全局变量置 None，回调再触发就会报错。
    _monitoring.set_events(_TOOL, 0)
    _monitoring.register_callback(_TOOL, _monitoring.events.PY_START, None)
    _handlers.clear()
    _live[0] = False
    flush()
    flush_lines()


def _start_probe():
    os.makedirs(_OUT, exist_ok=True)
    _emit({
        "t": "proc",
        "pid": os.getpid(),
        "ppid": os.getppid(),
        "time": _started,
        "argv": [str(value)[:300] for value in sys.argv[:4]],
        "pytest_current_test": os.environ.get("PYTEST_CURRENT_TEST"),
    })
    _monitoring.use_tool_id(_TOOL, "firefly-tia")
    _monitoring.register_callback(_TOOL, _monitoring.events.PY_START, _on_start)
    _monitoring.set_events(_TOOL, _monitoring.events.PY_START)
    if os.environ.get(SOLO_ENV) == "1":
        _install_call_wrappers()
    else:
        sys.addaudithook(_audit)
    _install_stat_wrappers()
    functools.lru_cache = _lru_cache
    _wrap_record_child()
    import atexit

    atexit.register(_stop_probe)


_start_probe()
