"""Suite-wide pytest hooks."""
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
