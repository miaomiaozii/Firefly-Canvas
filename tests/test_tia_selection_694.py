"""#694：按改动选测在缺图、坏图、过期图、环境不符、命中回退规则时的退路。

L0（提交时）和 L1（合入前）遇到这些情况都返回退出码 3：pre-commit 收到 3 退回 fast 门禁，
合入流程收到 3 跑两套全量。依赖图只放空壳，改动范围为空或用替身给出，不会真跑测试。
"""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
import json
import platform
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TIA = ROOT / "tools" / "tia"
DUPLICATE_GUARD_FILE = "tests/test_duplicate_top_level_functions.py"


def _tia694_load_run_selected():
    # tools/tia 的脚本按同目录平铺导入：只在加载期间把目录放进 sys.path，别改同进程其他测试的导入路径。
    with mock.patch.object(sys, "path", [str(TIA), str(ROOT / "tools"), *sys.path]):
        spec = importlib.util.spec_from_file_location("tia694_run_selected", TIA / "run_selected.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


RS = _tia694_load_run_selected()


class DegradedGraphExitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tia694-")
        self.dir = Path(self.temp.name)
        self.head = RS.st.tia_git("rev-parse", "HEAD").strip()

    def tearDown(self):
        self.temp.cleanup()

    def write_graph(self, commit: str | None = None, **meta: str) -> Path:
        data = {"commit": commit or self.head, "meta": {"complete": "1", "python": platform.python_version(), **meta},
                "paths": [], "functions": [], "tests": {}, "contexts": {}, "not_passed": {}}
        path = self.dir / "graph.json.gz"
        path.write_bytes(gzip.compress(json.dumps(data).encode("utf-8")))
        return path

    def run_layer(self, layer: str, graph: Path) -> tuple[int, dict]:
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = RS._run_selected_main(["--layer", layer, "--graph", str(graph), "--base", "HEAD", "--head", "HEAD",
                            "--tree", str(ROOT), "--out", str(self.dir / f"out-{layer}")])
        lines = printed.getvalue().strip().splitlines()
        self.assertTrue(lines, "run_selected 必须打印一行 JSON 摘要")
        return code, json.loads(lines[-1])

    def assert_both_layers_exit_full(self, graph: Path, reason: str) -> None:
        for layer in ("L0", "L1"):
            with self.subTest(layer=layer):
                code, summary = self.run_layer(layer, graph)
                self.assertEqual(code, RS.EXIT_FULL, summary)
                self.assertEqual(summary.get("exit"), RS.EXIT_FULL, summary)
                self.assertTrue(any(reason in item for item in summary.get("full", [])), summary)

    def test_fresh_graph_without_changes_passes_both_layers(self):
        graph = self.write_graph()
        for layer in ("L0", "L1"):
            with self.subTest(layer=layer):
                code, summary = self.run_layer(layer, graph)
                self.assertEqual(code, 0, summary)
                self.assertEqual(summary["full"], [])

    def test_missing_graph_exits_full(self):
        self.assert_both_layers_exit_full(self.dir / "absent.json.gz", "依赖图")

    def test_unreadable_graph_exits_full(self):
        broken = self.dir / "graph.json.gz"
        for payload in (b"not gzip at all", gzip.compress(b"{\"commit\": "), gzip.compress(b"{}")):
            with self.subTest(payload=payload[:12]):
                broken.write_bytes(payload)
                self.assert_both_layers_exit_full(broken, "依赖图")

    def test_graph_outside_history_exits_full(self):
        self.assert_both_layers_exit_full(self.write_graph(commit="0" * 40), "不在")

    def test_graph_too_far_behind_exits_full(self):
        behind = RS.st.GRAPH_MAX_COMMITS + 1
        old = RS.st.tia_git("rev-parse", f"HEAD~{behind}", check=False).strip()
        if not old or len(old) != 40:
            self.skipTest(f"历史不足 {behind} 个提交")
        self.assert_both_layers_exit_full(self.write_graph(commit=old), "落后")

    def test_python_mismatch_exits_full(self):
        self.assert_both_layers_exit_full(self.write_graph(python="0.0.0"), "Python")

    def test_incomplete_graph_exits_full(self):
        self.assert_both_layers_exit_full(self.write_graph(complete="0"), "完整")

    def test_fallback_rule_exits_full_in_both_layers(self):
        rows = [("M", "tests/conftest.py", "tests/conftest.py")]
        with mock.patch.object(RS.st, "changed_files", return_value=rows), \
                mock.patch.object(RS.planner, "comment_only", return_value=False):
            self.assert_both_layers_exit_full(self.write_graph(), "conftest.py")


class DuplicateGuardRuleTests(unittest.TestCase):
    """#697：新增或改动的 .py 在构图时没人读过，#471 重名守卫只能靠规则选中。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-")
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "graph.json.gz"
        path.write_bytes(gzip.compress(json.dumps({
            "commit": "0" * 40, "meta": {}, "paths": [], "functions": [], "tests": {}, "contexts": {},
        }).encode("utf-8")))
        self.graph = RS.st.Graph(path)

    def selected_files(self, rows) -> set[str]:
        with mock.patch.object(RS.st, "changed_files", return_value=rows):
            return set(RS.st.select(self.graph, "HEAD", "HEAD").files)

    def test_new_python_helper_selects_the_duplicate_guard(self):
        files = self.selected_files([("A", None, "tests/tia694_new_browser_helper.py")])
        self.assertIn(DUPLICATE_GUARD_FILE, files)

    def test_modified_python_selects_the_duplicate_guard(self):
        files = self.selected_files([("M", "tests/history_drawer_browser.py", "tests/history_drawer_browser.py")])
        self.assertIn(DUPLICATE_GUARD_FILE, files)

    def test_markdown_only_change_does_not_select_the_guard(self):
        self.assertNotIn(DUPLICATE_GUARD_FILE, self.selected_files([("M", "docs/notes.md", "docs/notes.md")]))


class IsolatedChildRuleTests(unittest.TestCase):
    """裁定 7：test_image_adapter_wire_571 用 python -I 起子进程，探针加载不进去，图只记到父进程那一侧。"""

    WIRE = "tests/test_image_adapter_wire_571.py"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-")
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "graph.json.gz"
        path.write_bytes(gzip.compress(json.dumps({
            "commit": "0" * 40, "meta": {}, "paths": [], "functions": [], "tests": {}, "contexts": {},
        }).encode("utf-8")))
        self.graph = RS.st.Graph(path)

    def selected_files(self, rows) -> set[str]:
        with mock.patch.object(RS.st, "changed_files", return_value=rows):
            return set(RS.st.select(self.graph, "HEAD", "HEAD").files)

    def test_isolated_launch_is_recognised(self):
        launches = RS.st.launches_isolated_python
        self.assertTrue(launches("run([sys.executable, '-B', '-I', str(script), str(source)])"))
        self.assertTrue(launches('Popen([sys.executable, "-IB", "-c", code])'))
        self.assertTrue(launches("run([sys.executable, '-E', script])"))
        self.assertFalse(launches("run([sys.executable, '-B', str(script)])"))
        self.assertFalse(launches("run([sys.executable, '-X', 'importtime', script])"))

    def test_product_change_selects_isolated_child_tests(self):
        files = self.selected_files([("M", "app/services/generation.py", "app/services/generation.py")])
        self.assertIn(self.WIRE, files)
        self.assertIn("tests/test_result_download_immutable_live_624.py", files)

    def test_markdown_only_change_does_not_select_them(self):
        self.assertNotIn(self.WIRE, self.selected_files([("M", "docs/notes.md", "docs/notes.md")]))


class ScreenshotSuiteTests(unittest.TestCase):
    """低风险（纯样式/文案）只跑截图冒烟：每个产品页都要有一条 pytest 旅程，不能退成人工截图清单。"""

    def test_every_product_page_maps_to_a_manifest_journey(self):
        from tests.browser_manifest_journeys import MANIFEST_CASES

        pages = RS.planner.load_rules()["suites"]["screenshot"]["pages"]
        shipped = RS.st.tia_git("ls-files", "static/*.html").split()
        self.assertEqual(sorted(pages), sorted(shipped))
        for page, journey in pages.items():
            with self.subTest(page=page):
                self.assertTrue(journey, f"{page} 没有截图旅程")
                self.assertTrue(journey.startswith("tests/test_browser_runner_journeys.py::test_browser_runner_journey["))
                self.assertIn(journey.rsplit("[", 1)[1].rstrip("]"), MANIFEST_CASES)

    def test_global_settings_style_change_runs_its_journey(self):
        rules = RS.planner.load_rules()
        suite = RS.planner.resolve_suite("screenshot", rules, "HEAD", ["static/css/global-settings.css"])
        self.assertEqual(suite["manual"], [])
        self.assertEqual(suite["tests"], [rules["suites"]["screenshot"]["pages"]["static/global-settings.html"]])


class ChatDockSuiteTests(unittest.TestCase):
    """chat-dock 扩展的测试是 node --test 脚本，pytest 全量不跑，依赖图里没有它们：只能靠路径规则选中。"""

    CHANGES = ("extensions/chat-dock/dock-direct.js", "extensions/chat-dock/tests/protocol.test.cjs",
               "static/js/chat-dock-client.js")

    def suite_files(self, key: str) -> list[str]:
        suite = RS.planner.load_rules()["suites"]["chat-dock"]
        return [part for command in suite[key] for part in command if part.endswith(".cjs")]

    def test_chat_dock_paths_use_the_chat_dock_rule(self):
        rules = RS.planner.load_rules()
        for path in self.CHANGES:
            with self.subTest(path=path):
                self.assertEqual(RS.planner.classify(path, rules)[0], "chat-dock")

    def test_vm_tests_go_to_l0_and_playwright_tests_to_l1(self):
        shipped = RS.st.tia_git("ls-files", "extensions/chat-dock/tests/*.test.cjs").split()
        l0, l1 = self.suite_files("l0_commands"), self.suite_files("commands")
        self.assertEqual(sorted(l0 + l1), sorted(shipped))
        self.assertEqual(len(l0), 4)
        self.assertEqual(len(l1), 4)
        for path in l0:
            self.assertNotIn("playwright", (ROOT / path).read_text(encoding="utf-8"), path)
        for path in l1:
            self.assertIn("playwright", (ROOT / path).read_text(encoding="utf-8"), path)

    def test_plan_runs_vm_tests_in_l0_and_all_of_them_in_l1(self):
        selected = {"full": [], "alarms": [], "notes": [], "nodeids": [], "new_test_files": [], "node_mjs": [],
                    "selected": 0}
        graph = mock.Mock(tests={}, commit="0" * 40)
        for path in self.CHANGES:
            with self.subTest(path=path), \
                    mock.patch.object(RS.st, "select_for_diff", return_value=selected), \
                    mock.patch.object(RS.st, "changed_files", return_value=[("M", path, path)]), \
                    mock.patch.object(RS.planner, "comment_only", return_value=False):
                result = RS.planner.plan(graph, "HEAD", "HEAD", durations={})
                self.assertIn("chat-dock", result["forced_suites"])
                l0 = [part for command in result["L0"]["commands"] for part in command]
                l1 = [part for command in result["L1"]["commands"] for part in command]
                self.assertEqual(sorted(p for p in l0 if p.endswith(".cjs")), sorted(self.suite_files("l0_commands")))
                self.assertEqual(sorted(p for p in l1 if p.endswith(".cjs")),
                                 sorted(self.suite_files("l0_commands") + self.suite_files("commands")))

    def test_l0_runs_its_commands(self):
        result = {"L0": {"checks": [], "tests": [], "commands": [["node", "--version"]]}}
        out = Path(tempfile.mkdtemp(prefix="tia694-cd-"))
        ran = RS.execute_layer("L0", result, mock.Mock(tests={}), ROOT, out, 1, out / "pycache")
        self.assertEqual([item["rc"] for item in ran["commands"]], [0])
        self.assertTrue(ran["ok"])


class UnknownCostTierTests(unittest.TestCase):
    """没有耗时数据的文件不能当快档：旅程文件曾按 2.5 s 排，实际约 370 s。"""

    NEW = "tests/test_brand_new_694.py"
    KNOWN = "tests/test_known_694.py::KnownTests::test_quick"

    def test_missing_file_is_unknown(self):
        tiers = RS.cost_tiers
        self.assertEqual(tiers.tier(self.NEW, {}), tiers.UNKNOWN)
        self.assertEqual(tiers.tier("tests/test_known_694.py", {"tests/test_known_694.py": 1.0}), "fast")
        self.assertEqual(tiers.tier("tests/test_browser_runner_journeys.py", {}), "slow")

    def test_file_cost_takes_the_larger_of_table_and_graph(self):
        # 3107aee8 的分片权重表在满载下测，只记 >=0.5 s 的阶段：有的文件比图大（531 7.3 s 对 3.9 s），
        # 多数比图小（文件级中位数 0.75 倍）。取大，L0 宁可少收一个文件，不低估。
        tests = {"tests/test_a_694.py::T::test_1": {"seconds": 3.9}, "tests/test_b_694.py::T::test_1": {"seconds": 8.0}}
        table = {"tests/test_a_694.py": 7.3, "tests/test_b_694.py": 2.0, "tests/test_c_694.py": 1.0}
        merged = RS.cost_tiers.from_graph(tests, table)
        self.assertEqual(merged, {"tests/test_a_694.py": 7.3, "tests/test_b_694.py": 8.0, "tests/test_c_694.py": 1.0})
        self.assertEqual(RS.cost_tiers.tier("tests/test_a_694.py", merged), "medium")

    def test_unknown_file_skips_l0_and_is_estimated_as_slow_in_l1(self):
        graph = mock.Mock(tests={self.KNOWN: {"seconds": 0.5}}, commit="0" * 40)
        selected = {"alarms": [], "full": [], "notes": [], "nodeids": [self.KNOWN], "new_test_files": [self.NEW],
                    "node_mjs": [], "selected": 2, "reasons": {self.KNOWN: ["改到的函数"]}}
        rows = [("A", None, self.NEW)]
        with mock.patch.object(RS.planner.st, "select_for_diff", return_value=selected), \
                mock.patch.object(RS.planner.st, "changed_files", return_value=rows):
            result = RS.planner.plan(graph, "HEAD", "HEAD", durations={"tests/test_known_694.py": 0.5})
        self.assertEqual(result["L0"]["tests"], [self.KNOWN])
        self.assertIn(self.NEW, result["L1"]["tests"])
        self.assertEqual(result["L1"]["tiers"][RS.cost_tiers.UNKNOWN], 1)
        self.assertGreaterEqual(result["L1"]["estimated_seconds"], RS.cost_tiers.SLOW_SECONDS)

    def test_unknown_file_is_packed_as_slow(self):
        quick = [f"tests/test_q{index}_694.py::T::test_x" for index in range(4)]
        groups = RS.groups_for([self.NEW, *quick], {nodeid: 1.0 for nodeid in quick}, 2)
        self.assertIn([self.NEW], groups)


if __name__ == "__main__":
    unittest.main()
