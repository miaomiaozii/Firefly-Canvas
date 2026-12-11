"""Suite-wide pytest hooks."""
import importlib.abc
import importlib.machinery
import sys

import pytest

# 集中登记而不是在各文件写 pytestmark：这些文件多数是 unittest，quality_gate 还会用
# `python -m unittest` 直接跑其中一部分，保持它们不依赖 pytest。
# 入选标准：启动真实浏览器/子进程/门自测，且基线单例实测 ≳1s（见 D:/ff-qa/test-slim/REPORT.md）。
# 键是相对 tests/ 的模块路径；None 表示整个文件，否则按类或 Class::test_method 登记。
SLOW = {
    "test_quality_gate.py": {
        "GateCliIntegrationTests",
        "GateEvidenceIntegrationTests",
        "GateNodeGuardIntegrationTests",
        "GateNodeLaunchIntegrationTests",
        "GateProcessIntegrationTests",
        "GateProxyIntegrationTests",
        "GatePythonGuardIntegrationTests",
        "GateRetryIntegrationTests",
        "GateShardIntegrationTests",
        "GateToolIntegrationTests",
        "ProcessLifecycleHooksTests::test_terminate_active_step_processes_kills_whole_tree",
    },
    "test_quality_gate_issue435.py": {"ProjectContractDiagnosticsTests"},
    "test_comfyui_connection_472.py": None,
    "test_agent_host_kill.py": None,
    "test_generation_log_reuse_ui.py": {"GenerationHistoryDrawerUiTests"},
    "test_canvas_module_units.py": {"CanvasModuleUnitsTests"},
    "test_tool_surface_consistency.py": {"DualPathEquivalenceTests"},
    "test_agent_cli_boundary.py": {"TestAgentCliSpawnBoundary"},
    "test_refresh_cache_exit.py": None,
    "test_dependency_preflight.py": {"CheckDependenciesBehaviorTests", "InstallBatVerifyTests", "LauncherGuardsTests"},
    "test_chat_media_attachments.py": {"VideoContactSheetFfmpegTests"},
    "test_process_tree.py": {"OrphanedTreeTests", "SpawnOnceTests", "ProcessJobTests"},
    "test_conversation_browser_harness.py": {"ConversationBrowserHarnessTests"},
    "eval/trajectory/test_pipeline.py": None,
}


def pytest_collection_modifyitems(config, items):
    for item in items:
        parts = item.nodeid.split("::")
        path = parts[0].replace("\\", "/")
        if not path.startswith("tests/"):
            continue
        key = path[len("tests/"):]
        if key not in SLOW:
            continue
        classes = SLOW[key]
        if classes is None or (
            len(parts) > 2 and (parts[1] in classes or "::".join(parts[1:3]) in classes)
        ):
            item.add_marker(pytest.mark.slow)


_MISSING = object()


_DOWNLOAD_ROUTE = "app.services.download_route"


class _PatchOnFirstImport(importlib.abc.MetaPathFinder):
    def __init__(self, name, patch):
        self.name, self.patch = name, patch

    def find_spec(self, fullname, path, target=None):
        spec = importlib.machinery.PathFinder.find_spec(fullname, path) if fullname == self.name else None
        if spec is None or spec.loader is None:
            return spec
        execute = spec.loader.exec_module

        def execute_then_patch(module):
            execute(module)
            self.patch(module)

        spec.loader.exec_module = execute_then_patch
        return spec


@pytest.fixture(autouse=True)
def result_downloads_ignore_machine_proxy(monkeypatch):
    # #682：直连下载停滞或连不上时会改走系统代理。开发机注册表/环境里常有代理，测试多用 MockTransport
    # 打桩 httpx.AsyncClient，带 proxy= 的客户端会绕开桩、真的连到本机代理。需要代理的测试自己再打桩。
    # 懒打桩：不为每个测试预先导入整个 app.services；测试体内才首次导入时，在模块执行完的那一刻打上。
    def no_proxy(module):
        monkeypatch.setattr(module, "proxy_for", lambda url: None)

    if (module := sys.modules.get(_DOWNLOAD_ROUTE)) is not None:
        no_proxy(module)
        yield
        return
    finder = _PatchOnFirstImport(_DOWNLOAD_ROUTE, no_proxy)
    sys.meta_path.insert(0, finder)
    try:
        yield
    finally:
        sys.meta_path.remove(finder)


@pytest.fixture(autouse=True)
def main_globals_are_restored():
    # #667：服务层在运行时从 main 模块读这些名字（app/services/_base.py 的 _DYN_NAMES）。测试把其中
    # 一个改掉不还原，同一进程里后面的测试就读到它——比如输出目录指向已经删掉的临时目录，后面的视频
    # 落盘失败。串行按字母序时常被中间别的文件盖住，只在分片、单跑几个文件时才红，而且红在别的文件里。
    # 所以在留下它的那条测试上报错，并复原，不连累后面的测试。
    main = sys.modules.get("main")
    names = getattr(sys.modules.get("app.services._base"), "_DYN_NAMES", ()) if main is not None else ()
    before = {name: getattr(main, name, _MISSING) for name in names}
    yield
    changed = []
    for name, value in before.items():
        now = getattr(main, name, _MISSING)
        if now is value or (type(now) is type(value) and isinstance(value, str) and now == value):
            continue
        changed.append(name)
        if value is _MISSING:
            delattr(main, name)
        else:
            setattr(main, name, value)
    if changed:
        pytest.fail(
            "this test changed main." + ", main.".join(changed) + " and did not restore it. "
            "Use monkeypatch, a patch context manager, or addCleanup(patcher.stop).",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def cli_status_cache_isolated_between_tests():
    # TestClient can reuse main.app on a new event loop; neither the snapshot nor its task belongs to that loop.
    def clear():
        app = getattr(sys.modules.get('main'), 'app', None)
        if app is not None and hasattr(app.state, 'cli_status_checks'):
            del app.state.cli_status_checks

    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def generation_shutdown_flag_is_restored():
    # #663：main.shutdown_event() 第一行把这个标志置真，走到最后一行才复位。标志留在真时，同一进程里
    # 后面的视频任务和走执行器的图片任务一进来就返回，红的是别的文件里看不出原因的超时，而且只在
    # 文件顺序变了（分片、单跑几个文件）时才红。所以在留下它的那条测试上报错，并复位，不连累后面的测试。
    yield
    router = sys.modules.get("app.routers.api_project_library")
    if router is not None and router._VIDEO_SHUTDOWN_ACTIVE:
        router._end_video_generation_shutdown()
        pytest.fail(
            "this test left the generation shutdown flag set: main.shutdown_event() did not run to its end. "
            "Restore it with app.routers.api_project_library._end_video_generation_shutdown().",
            pytrace=False,
        )
