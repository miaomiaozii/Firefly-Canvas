"""#694 pytest 插件：把探针的记录按 pytest 的作用域切开。

上下文键：
  item:<nodeid>     这条测试的 setup/call/teardown（含函数级 fixture）
  scope:<nodeid>    类/模块/包级 fixture 的 setup（unittest 的 setUpClass/setUpModule
                    在 pytest 里也是类/模块级 fixture），以及测试模块的导入（收集阶段）
  scope:            会话级 fixture；也兜住测试之间后台线程执行的代码
  proc              pytest 启动、conftest 导入
构图时一条测试的依赖 = item 本身 ∪ 它所有祖先 scope ∪ 会话 scope ∪ proc ∪ 它起的子进程。

由 tools/tia/instrument.py 拷进 guard 目录（名为 tia_pytest.py），用 `-p tia_pytest` 加载。
"""
import time

import pytest

import tia_probe as probe

# 测试可能在模块级 patch time.perf_counter；插件只用导入时拿到的原函数。
_clock = time.perf_counter
_seconds = {}
# 基线里没通过的测试（失败、跳过、xfail）依赖记录不全，选择器要把它们放进「总是选中」。
_not_passed = {}
# 每个测试模块的导入+收集耗时：选择器估算「只收集选中文件」省多少、排分片时都要用。
_collect = {}
_collector_types = {}
_phases = {}


def pytest_configure(config):
    probe.set_buffered(True)
    _phases["configure"] = _clock()


def pytest_sessionstart(session):
    _phases["sessionstart"] = _clock()


def pytest_collection_finish(session):
    _phases["collected"] = _clock()
    _phases["items"] = len(session.items)


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    if not isinstance(collector, pytest.Module):
        started = _clock()
        try:
            return (yield)
        finally:
            kind = type(collector).__name__
            _collector_types[kind] = _collector_types.get(kind, 0.0) + _clock() - started
    probe.push("scope:" + collector.nodeid)
    started = _clock()
    try:
        return (yield)
    finally:
        _collect[collector.nodeid] = _clock() - started
        probe.pop()
        probe.flush("scope:" + collector.nodeid)


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):
    if fixturedef.scope == "function":
        return (yield)
    node = request.node
    key = "scope:" + (node.nodeid if node is not None else "")
    probe.push(key)
    try:
        return (yield)
    finally:
        probe.pop()
        probe.flush(key)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    key = "item:" + item.nodeid
    probe.flush(probe.current())
    probe.push(key)
    started = _clock()
    try:
        return (yield)
    finally:
        _seconds[item.nodeid] = _clock() - started
        probe.pop()
        probe.flush(key)
        probe.flush(probe.current())


def pytest_runtest_logreport(report):
    if hasattr(report, "wasxfail"):
        _not_passed[report.nodeid] = "xfail"
    elif report.skipped:
        _not_passed.setdefault(report.nodeid, "skipped")
    elif report.failed:
        _not_passed[report.nodeid] = "failed"


def pytest_sessionfinish(session, exitstatus):
    probe.flush()
    probe._emit({"t": "outcomes", "not_passed": _not_passed})
    probe._emit({"t": "durations", "seconds": {nodeid: round(value, 4) for nodeid, value in _seconds.items()}})
    probe._emit({"t": "collect", "seconds": {nodeid: round(value, 4) for nodeid, value in _collect.items()},
                 "collector_types": {kind: round(value, 4) for kind, value in _collector_types.items()},
                 "items": _phases.get("items"),
                 "configure_to_collected": round(_phases.get("collected", 0) - _phases.get("configure", 0), 4),
                 "sessionstart_to_collected": round(_phases.get("collected", 0) - _phases.get("sessionstart", 0), 4)})
    probe.flush_lines()
