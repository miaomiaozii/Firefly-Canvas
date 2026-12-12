"""#694：按改动选测在缺图、坏图、过期图、环境不符、命中回退规则时的退路。

L0（提交时）和 L1（合入前）遇到这些情况都返回退出码 3：pre-commit 收到 3 退回 fast 门禁，
合入流程收到 3 跑两套全量。依赖图只放空壳，改动范围为空或用替身给出，不会真跑测试。
"""

from __future__ import annotations

import ast
import contextlib
import gzip
import importlib.util
import io
import json
import platform
import sys
import tempfile
import time
import unittest
from pathlib import Path, PurePosixPath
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


def _tia694_plan(rows, full=(), rules=None, tests=None, nodeids=()):
    """plan() 的替身输入：依赖图选择结果和改动清单都给定，不读真图。"""
    selected = {"full": list(full), "alarms": [], "notes": [], "nodeids": list(nodeids), "new_test_files": [],
                "node_mjs": [], "selected": len(nodeids), "reasons": {nodeid: ["改到的函数"] for nodeid in nodeids}}
    graph = mock.Mock(tests=tests or {}, commit="0" * 40, readers_of=mock.Mock(return_value=[]))
    with mock.patch.object(RS.st, "select_for_diff", return_value=selected), \
            mock.patch.object(RS.st, "changed_files", return_value=rows), \
            mock.patch.object(RS.planner, "comment_only", return_value=False):
        return RS.planner.plan(graph, "HEAD", "HEAD", durations={}, rules=rules)


def _tia694_green_pytest(calls: list, red: bool = False):
    def run_pytest(tree, out, nodeids, *args, **kwargs):
        calls.append(list(nodeids))
        failed = [f"{nodeids[0]}::Tia694::test_red"] if red else []
        return {"workers": 1, "rc": 1 if red else 0, "failed": failed, "counts": {}, "seconds": 0.1}
    return run_pytest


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
        calls = []
        with mock.patch.object(RS.st, "changed_files", return_value=rows), \
                mock.patch.object(RS.planner, "comment_only", return_value=False), \
                mock.patch.object(RS, "run_pytest", side_effect=_tia694_green_pytest(calls)):
            self.assert_both_layers_exit_full(self.write_graph(), "conftest.py")
        # 只有 L0 在退回 fast 档前跑整仓扫描守卫；L1 退回的两套全量本来就包含它们。
        self.assertEqual(len(calls), 1, calls)
        self.assertIn(DUPLICATE_GUARD_FILE, calls[0])


class PlanBudgetTests(unittest.TestCase):
    """#694 裁定 2：L0 的规划超出硬预算时只做逐文件检查，然后交给 fast 档，绝不升到全量。"""

    setUp = DegradedGraphExitTests.setUp
    tearDown = DegradedGraphExitTests.tearDown
    write_graph = DegradedGraphExitTests.write_graph
    run_layer = DegradedGraphExitTests.run_layer

    def slow_plan(self, delay: float):
        real = RS.planner.plan

        def plan(*args, **kwargs):
            time.sleep(delay)
            return real(*args, **kwargs)
        return plan

    def run_over_budget(self, check_ok: bool) -> tuple[int, dict, list]:
        rows = [("M", "tools/tia/plan.py", "tools/tia/plan.py")]
        checked = []
        self.scanned = []

        def run_checks(checks, tree, env):
            checked.append([check["id"] for check in checks])
            return [{**check, "ok": check_ok, "problems": [] if check_ok else ["坏"]} for check in checks]
        with mock.patch.object(RS, "PLAN_BUDGET_SECONDS", 0.2), \
                mock.patch.object(RS.planner, "plan", side_effect=self.slow_plan(3.0)), \
                mock.patch.object(RS.st, "changed_files", return_value=rows), \
                mock.patch.object(RS, "run_checks", side_effect=run_checks), \
                mock.patch.object(RS, "run_pytest", side_effect=_tia694_green_pytest(self.scanned)), \
                mock.patch.object(RS, "execute_layer", side_effect=AssertionError("超预算时不能跑依赖图选的测试")):
            started = time.monotonic()
            code, summary = self.run_layer("L0", self.write_graph())
            self.assertLess(time.monotonic() - started, 2.5, "L0 不能等规划跑完")
        return code, summary, checked

    def test_plan_over_budget_runs_per_file_checks_then_hands_over_to_fast(self):
        code, summary, checked = self.run_over_budget(check_ok=True)
        self.assertEqual(code, RS.EXIT_FULL, summary)
        self.assertEqual(summary.get("exit"), RS.EXIT_FULL, summary)
        self.assertTrue(any("预算" in reason for reason in summary["full"]), summary)
        self.assertEqual(checked, [["py-compile", "utf8-lf"]])
        self.assertTrue(all(check["ok"] for check in summary["checks"]), summary)
        self.assertEqual(len(self.scanned), 1, self.scanned)
        self.assertIn(DUPLICATE_GUARD_FILE, self.scanned[0])

    def test_plan_over_budget_with_a_broken_file_fails_without_fast(self):
        code, summary, _ = self.run_over_budget(check_ok=False)
        self.assertEqual(code, 1, summary)
        self.assertEqual(self.scanned, [])

    def test_l1_has_no_plan_budget(self):
        graph = self.write_graph()
        with mock.patch.object(RS, "PLAN_BUDGET_SECONDS", 0.2), \
                mock.patch.object(RS.planner, "plan", side_effect=self.slow_plan(0.5)):
            code, summary = self.run_layer("L1", graph)
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["full"], [])


class DuplicateGuardRuleTests(unittest.TestCase):
    """#697：新增或改动的 .py 在构图时没人读过，#471 重名守卫只能靠 repo_scan 规则选中，而且进 L0。"""

    def l0_tests(self, rows) -> list[str]:
        return _tia694_plan(rows)["L0"]["tests"]

    def test_new_python_helper_selects_the_duplicate_guard(self):
        self.assertIn(DUPLICATE_GUARD_FILE, self.l0_tests([("A", None, "tests/tia694_new_browser_helper.py")]))

    def test_modified_python_selects_the_duplicate_guard(self):
        path = "tests/history_drawer_browser.py"
        self.assertIn(DUPLICATE_GUARD_FILE, self.l0_tests([("M", path, path)]))

    def test_deleted_python_selects_the_duplicate_guard(self):
        # 删掉的文件还在基线里，守卫报基线过期。
        self.assertIn(DUPLICATE_GUARD_FILE, self.l0_tests([("D", "tests/history_drawer_browser.py", None)]))

    def test_markdown_only_change_does_not_select_the_guard(self):
        result = _tia694_plan([("M", "docs/notes.md", "docs/notes.md")])
        self.assertNotIn(DUPLICATE_GUARD_FILE, result["L0"]["tests"])


class RepoScanRuleTests(unittest.TestCase):
    """#694 裁定 2230 §4：输入是文件树本身（rglob、git ls-files、整仓 AST）的守卫，依赖图选不到，按路径规则选中。

    #730 eb525322 在 tests/fault_injection 新增了重名的顶层函数。提交时 tools/fullpytest_durations.json 命中回退规则，
    L0 直接退回 fast 档；fast 档不含 #471 守卫，全量里才红。
    """

    EB525322 = [("A", None, "tests/fault_injection/__init__.py"), ("A", None, "tests/fault_injection/fake_soon.py"),
                ("A", None, "tests/fault_injection/test_soon_fault_matrix_730.py"),
                ("M", "tools/fullpytest_durations.json", "tools/fullpytest_durations.json")]
    HIDDEN_GUARD = "tests/test_canvas_hidden_attribute_semantics.py"

    def test_every_entry_names_a_real_test(self):
        entries = RS.planner.load_rules()["repo_scan"]
        self.assertTrue(entries)
        for entry in entries:
            with self.subTest(nodeid=entry["nodeid"]):
                file, *names = entry["nodeid"].split("::")
                scope = ast.parse((ROOT / file).read_text(encoding="utf-8")).body
                for name in names:
                    found = [node for node in scope if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                             and node.name == name]
                    self.assertTrue(found, f"{file} 里没有 {name}")
                    scope = found[0].body
                self.assertTrue(entry["paths"])
                self.assertGreater(entry["seconds"], 0)
                self.assertTrue(entry["why"] and entry["source"])

    def test_eb525322_puts_the_duplicate_guard_into_l0_even_when_falling_back(self):
        result = _tia694_plan(self.EB525322, full=["依赖图距上次整图重建超过 50 个提交"])
        self.assertTrue(result["full"])
        self.assertIn(DUPLICATE_GUARD_FILE, result["L0"]["repo_scan"])

    def test_css_rule_selects_the_hidden_attribute_guard(self):
        # #676：d06ea117 在 smart-canvas.css 加的规则让这个 glob static/css/*.css 的守卫变红。
        path = "static/css/smart-canvas.css"
        result = _tia694_plan([("M", path, path)])
        self.assertIn(self.HIDDEN_GUARD, result["L0"]["tests"])
        self.assertNotIn(DUPLICATE_GUARD_FILE, result["L0"]["tests"])

    def test_scan_over_the_l0_limit_runs_in_l1_only(self):
        slow = "tests/test_slow_scan_694.py"
        rules = {**RS.planner.load_rules(), "repo_scan": [{
            "nodeid": slow, "paths": ["*.py"], "seconds": RS.planner.REPO_SCAN_L0_SECONDS + 1, "why": "慢", "source": "测"}]}
        result = _tia694_plan([("M", "app/tia694_x.py", "app/tia694_x.py")], rules=rules)
        self.assertNotIn(slow, result["L0"]["tests"])
        self.assertNotIn(slow, result["L0"]["repo_scan"])
        self.assertIn(slow, result["L1"]["tests"])


class RepoScanFallbackTests(unittest.TestCase):
    """L0 退回 fast 档之前先跑命中的整仓扫描守卫：fast 档不含它们，红了就不必再跑 fast。"""

    setUp = DegradedGraphExitTests.setUp
    tearDown = DegradedGraphExitTests.tearDown
    write_graph = DegradedGraphExitTests.write_graph
    run_layer = DegradedGraphExitTests.run_layer

    def run_l0(self, graph: Path, red: bool) -> tuple[int, dict, list]:
        calls = []
        with mock.patch.object(RS.st, "changed_files", return_value=RepoScanRuleTests.EB525322), \
                mock.patch.object(RS.planner, "comment_only", return_value=False), \
                mock.patch.object(RS, "run_pytest", side_effect=_tia694_green_pytest(calls, red)):
            code, summary = self.run_layer("L0", graph)
        return code, summary, calls

    def test_green_scans_hand_over_to_fast(self):
        code, summary, calls = self.run_l0(self.write_graph(), red=False)
        self.assertEqual(code, RS.EXIT_FULL, summary)
        self.assertEqual(summary["exit"], RS.EXIT_FULL)
        self.assertIn(DUPLICATE_GUARD_FILE, calls[0])
        # fast 档自己会跑的守卫不在这里重复跑。
        self.assertFalse([nodeid for nodeid in calls[0] if nodeid.startswith("tests/test_canvas_frontend_sources.py")])
        self.assertEqual(summary["repo_scan"]["failed"], [])

    def test_red_scan_fails_the_commit_without_fast(self):
        code, summary, _ = self.run_l0(self.write_graph(), red=True)
        self.assertEqual(code, 1, summary)
        self.assertNotIn("exit", summary)
        self.assertTrue(summary["repo_scan"]["failed"])

    def test_unreadable_graph_still_runs_the_scans(self):
        code, summary, calls = self.run_l0(self.dir / "absent.json.gz", red=False)
        self.assertEqual(code, RS.EXIT_FULL, summary)
        self.assertTrue(any("依赖图" in reason for reason in summary["full"]), summary)
        self.assertIn(DUPLICATE_GUARD_FILE, calls[0])


class ShardedFullTests(unittest.TestCase):
    """#694 裁定 2230 §2：L1 选中的串行估计超过全量串行一半时，直接分片跑两套插桩全量，顺带出整图。"""

    SELECTED = "tests/test_known_694.py::T::test_a"

    setUp = DegradedGraphExitTests.setUp
    tearDown = DegradedGraphExitTests.tearDown
    write_graph = DegradedGraphExitTests.write_graph

    def plan_with(self, selected_seconds: float, rest_seconds: float) -> dict:
        tests = {self.SELECTED: {"seconds": selected_seconds}, "tests/test_rest_694.py::T::test_b": {"seconds": rest_seconds}}
        rules = {**RS.planner.load_rules(), "repo_scan": []}
        return _tia694_plan([("M", "app/tia694_x.py", "app/tia694_x.py")], rules=rules, tests=tests,
                            nodeids=[self.SELECTED])

    def test_selection_over_half_of_full_runs_sharded_full(self):
        result = self.plan_with(60.0, 40.0)
        self.assertTrue(result["L1"]["full"])
        self.assertIn("50%", result["L1"]["sharded_full"])
        self.assertEqual(result["L1"]["tests"], [])
        # 只影响 L1：提交时照常按图选。
        self.assertEqual(result["full"], [])

    def test_selection_up_to_half_runs_the_selection(self):
        result = self.plan_with(50.0, 50.0)
        self.assertFalse(result["L1"]["full"])
        self.assertIsNone(result["L1"]["sharded_full"])
        self.assertEqual(result["L1"]["tests"], [self.SELECTED])

    def test_l1_uses_the_full_shard_count_and_l0_three_workers(self):
        self.assertEqual(RS.L1_WORKERS, RS.fpp.DEFAULT_SHARDS)
        self.assertEqual(RS.L1_WORKERS, 8)
        seen = {}
        graph = self.write_graph()

        def execute_layer(layer, result, graph, tree, out, workers, *args, **kwargs):
            seen[layer] = workers
            return {"ok": True, "known_red": {"failed": []}}
        for layer in ("L0", "L1"):
            with mock.patch.object(RS, "execute_layer", side_effect=execute_layer), \
                    mock.patch.object(RS, "write_merge_record"), contextlib.redirect_stdout(io.StringIO()):
                RS._run_selected_main(["--layer", layer, "--graph", str(graph), "--base", "HEAD", "--head", "HEAD",
                                       "--tree", str(ROOT), "--out", str(self.dir / layer)])
        self.assertEqual(seen, {"L0": 3, "L1": 8})

    def sharded_result(self) -> dict:
        return {"base": "HEAD", "head": "HEAD", "level": "high", "full": [], "alarms": [], "docs_only": False,
                "forced_suites": [], "l2_only_deferred": [], "L0": {"checks": [], "tests": [], "repo_scan": []},
                "L1": {"full": True, "sharded_full": "L1 串行估计超过全量的 50%", "tests": []}}

    def test_l1_exit_follows_the_sharded_full_run(self):
        graph = self.write_graph()
        for rc, expected in ((0, 0), (1, 1), (2, RS.EXIT_FULL)):
            with self.subTest(rc=rc), \
                    mock.patch.object(RS.planner, "plan", return_value=self.sharded_result()), \
                    mock.patch.object(RS, "run_sharded_full",
                                      return_value={"rc": rc, "output": "x", "log": "x.log"}) as sharded, \
                    mock.patch.object(RS, "execute_layer", side_effect=AssertionError("不该按选中清单跑")):
                printed = io.StringIO()
                with contextlib.redirect_stdout(printed):
                    code = RS._run_selected_main(["--layer", "L1", "--graph", str(graph), "--base", "HEAD",
                                                  "--head", "HEAD", "--tree", str(ROOT),
                                                  "--out", str(self.dir / f"out-{rc}")])
                self.assertEqual(code, expected, printed.getvalue())
                sharded.assert_called_once()

    def test_low_disk_sharded_full_is_not_run_not_a_fallback(self):
        # #746：两套全量会被同一块盘拒掉，按 3 交回没用；75 原样交回，不算红也不算通过。
        graph = self.write_graph()
        with mock.patch.object(RS.planner, "plan", return_value=self.sharded_result()), \
                mock.patch.object(RS, "run_sharded_full",
                                  return_value={"rc": 75, "output": "x", "log": "x.log"}), \
                mock.patch.object(RS, "execute_layer", side_effect=AssertionError("不该按选中清单跑")):
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                code = RS._run_selected_main(["--layer", "L1", "--graph", str(graph), "--base", "HEAD",
                                              "--head", "HEAD", "--tree", str(ROOT), "--out", str(self.dir / "out")])
        self.assertEqual(code, RS.EXIT_LOW_DISK)
        summary = json.loads(printed.getvalue().strip().splitlines()[-1])
        self.assertEqual(summary["exit"], RS.EXIT_LOW_DISK)
        self.assertIn("磁盘余量不足", summary["not_run"])
        self.assertEqual(summary["full"], [])

    def test_sharded_full_runs_l2_full_without_installing(self):
        out = self.dir
        with mock.patch.object(RS.subprocess, "run", return_value=mock.Mock(returncode=1)) as run:
            done = RS.run_sharded_full(ROOT, out)
        command = run.call_args.args[0]
        self.assertTrue(command[2].endswith("l2_full.py"), command)
        self.assertEqual(command[3:], [str(ROOT), "--output-dir", str(out / "full"), "--no-install"])
        self.assertEqual(done["rc"], 1)
        self.assertIn("merge_graph.py", done["merge"])


class BillingPathTests(unittest.TestCase):
    """#694 裁定 2230 §3：下载路由和媒体服务处理付费结果的落地，归 billing。"""

    def test_download_route_and_media_are_billing(self):
        rules = RS.planner.load_rules()
        for path in ("app/services/download_route.py", "app/services/media.py"):
            with self.subTest(path=path):
                self.assertEqual(RS.planner.classify(path, rules), ("billing", "high"))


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


class ShardWeightRuleTests(unittest.TestCase):
    """#694 第 15 轮追加裁定 3：改分片权重表不回退全量，只选用真读取方读它的测试；改分片脚本本身仍回退。"""

    TABLE = "tools/fullpytest_durations.json"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-")
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "graph.json.gz"
        path.write_bytes(gzip.compress(json.dumps({
            "commit": "0" * 40, "meta": {}, "paths": [], "functions": [], "tests": {}, "contexts": {},
        }).encode("utf-8")))
        self.graph = RS.st.Graph(path)
        # 真图里 .json 一直有人读；空图里没有，会被当成未知类型回退。
        self.graph.read_suffixes = {".json"}

    def select(self, rows):
        with mock.patch.object(RS.st, "changed_files", return_value=rows):
            return RS.st.select(self.graph, "HEAD", "HEAD")

    def test_table_change_selects_its_readers_without_falling_back(self):
        selection = self.select([("M", self.TABLE, self.TABLE)])
        self.assertEqual(selection.full, [])
        self.assertTrue(RS.st.SHARD_WEIGHT_TESTS)
        for path in RS.st.SHARD_WEIGHT_TESTS:
            self.assertIn(path, selection.files)

    def test_listed_tests_read_the_table_through_both_tools(self):
        for path in RS.st.SHARD_WEIGHT_TESTS:
            with self.subTest(path=path):
                text = (ROOT / path).read_text(encoding="utf-8")
                self.assertIn("fullpytest_par.read_shard_weights(fullpytest_par.DURATIONS)", text)
                self.assertIn("cost_tiers.py", text)

    def test_eb525322_no_longer_falls_back(self):
        selection = self.select(RepoScanRuleTests.EB525322)
        self.assertEqual(selection.full, [])
        self.assertIn("tests/fault_injection/test_soon_fault_matrix_730.py", selection.files)
        self.assertIn(RS.st.SHARD_WEIGHT_TESTS[0], selection.files)

    def test_shard_runner_change_still_falls_back(self):
        path = "tools/fullpytest_par.py"
        self.assertIn(f"{path} 命中回退规则 {path}", self.select([("M", path, path)]).full)


class DirectFileIsolationTests(unittest.TestCase):
    """#699：L1 选中了 wire_583，但它在 worker 里排在先建好共享 TLS context 的文件后面，红被盖住；
    单独跑 10 条红 9 条。直接执行到改动函数的测试文件（和改动的测试文件），L1 里各用一个新进程跑。"""

    MODULE = "app/tia694_direct_fake.py"
    WORK = "tests/test_tia694_work.py"
    OTHER = "tests/test_tia694_other.py"
    OLD = "def work():\n    return 1\n\n\ndef other():\n    return 2\n"
    NEW = "def work():\n    return 3\n\n\ndef other():\n    return 2\n\n\nprint('tia694')\n"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-")
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        work, other = f"{self.WORK}::test_work", f"{self.OTHER}::test_other"
        path = self.dir / "graph.json.gz"
        path.write_bytes(gzip.compress(json.dumps({
            "commit": "0" * 40, "meta": {}, "paths": [],
            "functions": [[self.MODULE, "work"], [self.MODULE, "other"]],
            # 图里其余的全量用一条 6000 s 代表：否则选中部分超过全量一半，L1 改走分片全量。
            "tests": {work: {"ctx": [f"item:{work}"], "seconds": 1.0},
                      other: {"ctx": [f"item:{other}"], "seconds": 1.0},
                      "tests/test_tia694_rest.py::test_rest": {"ctx": [], "seconds": 6000.0}},
            "contexts": {f"item:{work}": {"f": [0]}, f"item:{other}": {"f": [1]}},
        }).encode("utf-8")))
        self.graph = RS.st.Graph(path)

    def patched(self, rows, sources):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(RS.st, "changed_files", return_value=rows))
        stack.enter_context(mock.patch.object(RS.st, "show", side_effect=lambda commit, path: sources.get((commit, path))))

    def module_change(self):
        self.patched([("M", self.MODULE, self.MODULE)],
                     {("BASE", self.MODULE): self.OLD, ("HEAD", self.MODULE): self.NEW})

    def test_changed_function_marks_only_its_executors_direct(self):
        self.module_change()
        result = RS.st.select_for_diff(self.graph, "BASE", "HEAD", replay=True)
        # 模块级 print 让两个文件都被选中，但只有 work 的执行者直接执行到改动的函数。
        self.assertIn(f"{self.OTHER}::test_other", result["nodeids"])
        self.assertEqual(result["direct_files"], [self.WORK])

    def test_changed_test_file_is_direct(self):
        new = "tests/test_tia694_brand_new.py"
        self.patched([("A", None, new)], {("HEAD", new): "def test_brand_new():\n    assert True\n"})
        result = RS.st.select_for_diff(self.graph, "BASE", "HEAD", replay=True)
        self.assertIn(new, result["direct_files"])

    def test_plan_lists_direct_files_for_l1_isolation(self):
        self.module_change()
        result = RS.planner.plan(self.graph, "BASE", "HEAD", replay=True, durations={})
        self.assertEqual(result["L1"]["isolate"], [self.WORK])

    def test_isolated_files_get_their_own_process(self):
        seconds = {"tests/test_a.py::t1": 3.0, "tests/test_a.py::t2": 1.0, "tests/test_b.py::t": 2.0,
                   "tests/test_c.py::t": 2.0, "tests/test_d.py::t": 1.0}
        nodeids = sorted(seconds)
        isolate = {"tests/test_b.py", "tests/test_c.py"}
        slots = RS.slots_for(nodeids, seconds, 2, isolate)
        self.assertLessEqual(len(slots), 2)
        groups = [group for slot in slots for group in slot]
        self.assertEqual(sorted(nodeid for group in groups for nodeid in group), nodeids)
        for path in isolate:
            owners = [group for group in groups if any(nodeid.startswith(path) for nodeid in group)]
            self.assertEqual(len(owners), 1, path)
            self.assertTrue(all(nodeid.startswith(path) for nodeid in owners[0]), owners)

    def test_without_isolation_slots_match_the_old_packing(self):
        seconds = {"tests/test_a.py::t": 3.0, "tests/test_b.py::t": 2.0, "tests/test_c.py::t": 1.0}
        nodeids = sorted(seconds)
        self.assertEqual(RS.slots_for(nodeids, seconds, 2, set()),
                         [[group] for group in RS.groups_for(nodeids, seconds, 2)])

    def test_run_pytest_starts_one_worker_per_isolated_file(self):
        nodeids = ["tests/test_a.py::t", "tests/test_b.py::t1", "tests/test_b.py::t2", "tests/test_c.py::t"]
        launched = []

        def run_workers(tree, output, scratch, proxy_url, groups, limit, **_):
            launched.append(dict(groups))
            return {name: {"rc": 0, "seconds": 0.1} for name in groups}

        def worker_result(name, output, scratch, execution):
            return {"rc": 0, "failed": [], "counts": {"passed": 1}}

        proxy = mock.MagicMock()
        proxy.__enter__.return_value.url = "http://127.0.0.1:9"
        out = self.dir / "run"
        with mock.patch.object(RS.fpp, "run_workers", side_effect=run_workers), \
                mock.patch.object(RS.fpp, "worker_result", side_effect=worker_result), \
                mock.patch.object(RS.fpp.gate, "BrowserDenyProxy", return_value=proxy):
            # 一个槽：共享的 a、c 一个进程，跑完再给 b 起一个。
            result = RS.run_pytest(ROOT, out, nodeids, {}, 1, self.dir / "pycache", 60.0,
                                   isolate={"tests/test_b.py"})
        self.assertEqual(result["rc"], 0)
        self.assertEqual([len(groups) for groups in launched], [1, 1], launched)
        listed = {path.name: path.read_text(encoding="utf-8").split() for path in out.glob("select-*.txt")}
        self.assertEqual(sorted(nodeid for ids in listed.values() for nodeid in ids), nodeids)
        self.assertIn(["tests/test_b.py::t1", "tests/test_b.py::t2"], list(listed.values()))

    def test_selected_workers_keep_basetemp_outside_users_and_git_trees(self):
        plan = {layer: {"checks": [], "tests": ["tests/test_a.py::t"]} for layer in ("L0", "L1")}
        job = mock.MagicMock()
        spawn = job.return_value.__enter__.return_value.spawn
        spawn.return_value.poll.return_value = 0
        worker = {"rc": 0, "failed": [], "counts": {"passed": 1}}
        for layer in plan:
            for suffix in ("UsErS/temp", "repo/results", "results"):
                out = self.dir / suffix / layer
                with self.subTest(layer=layer, out=out), mock.patch.object(RS.fpp, "ProcessJob", job), \
                        mock.patch.object(RS.fpp.gate, "BrowserDenyProxy"), \
                        mock.patch.object(RS.fpp, "worker_result", return_value=worker):
                    RS.execute_layer(layer, plan, self.graph, self.dir / "repo", out, 1, self.dir / "cache",
                                     instrument=layer == "L1")
                    command = spawn.call_args.args[0]
                    [base] = [Path(arg.split("=", 1)[1]) for arg in command if arg.startswith("--basetemp=")]
                    self.assertNotIn("users", [part.lower() for part in base.parts])
                    self.assertFalse(base.is_relative_to((self.dir / "repo").resolve()))
                    if suffix == "results" and "users" not in [part.lower() for part in out.parts]:
                        self.assertTrue(base.is_relative_to(out.resolve()))
                    self.assertFalse(base.parent.exists())

    def test_only_l1_isolates(self):
        result = {"L0": {"checks": [], "tests": ["tests/test_a.py::t"], "commands": []},
                  "L1": {"tests": ["tests/test_a.py::t"], "commands": [], "isolate": ["tests/test_a.py"]}}
        for layer, expected in (("L0", set()), ("L1", {"tests/test_a.py"})):
            with self.subTest(layer=layer), \
                    mock.patch.object(RS, "run_pytest", return_value={"rc": 0, "failed": []}) as run_pytest, \
                    mock.patch.object(RS, "run_checks", return_value=[]), \
                    mock.patch.object(RS, "run_commands", return_value=[]):
                RS.execute_layer(layer, result, self.graph, ROOT, self.dir / layer, 2, self.dir / "pycache")
                self.assertEqual(set(run_pytest.call_args.kwargs.get("isolate", ())), expected)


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
        ran = RS.execute_layer("L0", result, mock.Mock(tests={}, not_passed={}), ROOT, out, 1, out / "pycache")
        self.assertEqual([item["rc"] for item in ran["commands"]], [0])
        self.assertTrue(ran["ok"])


class CanvasLayoutBrowserSuiteTests(unittest.TestCase):
    """#716：#638/#641 的 Playwright 几何脚本只能按路径选进 L1。每条规则只挂读到它路径的脚本的套件，
    只改 641 读的文件时不陪跑 638（A37 P3-4：38 次提交只碰 641 读的文件）。"""

    SUITES = {"floating-panels-638": "tests/canvas_floating_panels_browser_638.cjs",
              "history-partial-641": "tests/history_partial_browser_641.mjs"}

    def plan_for(self, path):
        selected = {"full": [], "alarms": [], "notes": [], "nodeids": [], "new_test_files": [], "node_mjs": [],
                    "selected": 0}
        with mock.patch.object(RS.st, "select_for_diff", return_value=selected), \
                mock.patch.object(RS.st, "changed_files", return_value=[("M", path, path)]), \
                mock.patch.object(RS.planner, "comment_only", return_value=False):
            return RS.planner.plan(mock.Mock(tests={}, commit="0" * 40), "HEAD", "HEAD", durations={})

    @staticmethod
    def spelling(path):
        """The scripts name CSS by stem and JS relative to static/js/."""
        if path.startswith("static/css/"):
            return PurePosixPath(path).stem
        if path.startswith("static/js/"):
            return path[len("static/js/"):]
        return PurePosixPath(path).name

    def scripts_run(self, result, layer):
        parts = [part for command in result[layer]["commands"] for part in command]
        return {suite for suite, script in self.SUITES.items() if script in parts}

    def test_each_rule_path_is_read_by_exactly_the_scripts_it_triggers(self):
        rules = RS.planner.load_rules()
        sources = {suite: (ROOT / script).read_text(encoding="utf-8") for suite, script in self.SUITES.items()}
        browser_rules = [rule for rule in rules["rules"] if set(rule["suites"]) & set(self.SUITES)]
        self.assertEqual(len(browser_rules), 6)
        for rule in browser_rules:
            for path in rule["paths"]:
                with self.subTest(rule=rule["id"], path=path):
                    self.assertTrue((ROOT / path).is_file())
                    self.assertEqual(RS.planner.classify(path, rules)[0], rule["id"])
                    readers = {suite for suite, source in sources.items()
                               if self.SUITES[suite] == path or self.spelling(path) in source}
                    self.assertEqual(readers, set(rule["suites"]) & set(self.SUITES))

    def test_style_changes_stay_low_and_add_only_their_readers_to_l1(self):
        cases = {"static/css/canvas-result-retrieval.css": set(self.SUITES),
                 "static/css/canvas-search.css": {"floating-panels-638"},
                 "static/js/i18n/smart-canvas.js": {"history-partial-641"}}
        for path, suites in cases.items():
            with self.subTest(path=path):
                result = self.plan_for(path)
                self.assertEqual(result["level"], "low")
                self.assertIn("screenshot", result["forced_suites"])
                self.assertEqual(self.scripts_run(result, "L1"), suites)
                self.assertEqual(self.scripts_run(result, "L0"), set())

    def test_editing_a_script_runs_only_it(self):
        for suite, script in self.SUITES.items():
            with self.subTest(script=script):
                result = self.plan_for(script)
                self.assertEqual(result["files"][script]["rule"], suite)
                self.assertEqual(self.scripts_run(result, "L1"), {suite})


class SettingsBrowserSuiteTests(unittest.TestCase):
    """#737：三个设置页浏览器 runner 合成 settings-browser 套件，只在设置相关改动时进 L1，不进 L0、L2。"""

    RUNNERS = ("tests/settings_browser.py", "tests/global_settings_browser.py", "tests/agent_node_settings_browser.py")
    plan_for = CanvasLayoutBrowserSuiteTests.plan_for

    def runners_in(self, result, layer):
        parts = [part for command in result[layer]["commands"] for part in command]
        return [part for part in parts if part in self.RUNNERS]

    def test_suite_runs_the_three_runners_offline(self):
        suite = RS.planner.load_rules()["suites"]["settings-browser"]
        self.assertEqual([command[1] for command in suite["commands"]], list(self.RUNNERS))
        self.assertNotIn("l0_commands", suite)
        for runner in self.RUNNERS:
            with self.subTest(runner=runner):
                self.assertIn("go_offline(browser)", (ROOT / runner).read_text(encoding="utf-8"))
        self.assertIn("install_fake_pi(", (ROOT / "tests/agent_node_settings_browser.py").read_text(encoding="utf-8"))

    def test_settings_changes_keep_their_level_and_add_the_suite_to_l1_only(self):
        cases = {"static/js/global-settings.js": ("high", {"persistence", "settings-browser"}),
                 "app/routers/api_global_settings.py": ("high", {"persistence", "settings-browser"}),
                 "static/css/global-settings.css": ("low", {"screenshot", "settings-browser"}),
                 "static/js/canvas-agent-tui.js": ("medium", {"settings-browser"}),
                 "tests/agent_node_settings_browser_client.js": ("medium", {"settings-browser"})}
        for path, (level, suites) in cases.items():
            with self.subTest(path=path):
                result = self.plan_for(path)
                self.assertEqual(result["level"], level)
                self.assertEqual(suites - set(result["forced_suites"]), set())
                self.assertEqual(self.runners_in(result, "L1"), list(self.RUNNERS))
                self.assertEqual(self.runners_in(result, "L0"), [])

    def test_unrelated_canvas_changes_do_not_run_it(self):
        for path in ("static/js/smart-canvas.js", "static/css/smart-canvas.css", "app/routers/api_projects.py"):
            with self.subTest(path=path):
                self.assertEqual(self.runners_in(self.plan_for(path), "L1"), [])


class FaultMatrixSuiteTests(unittest.TestCase):
    """#730 故障矩阵是生图改动的 L1 门禁：改到生图、归档或下载代码时整个文件都要跑。依赖图里没有它时也要靠套件选中。"""

    MATRIX = "tests/fault_injection/test_soon_fault_matrix_730.py"
    LISTING = "\n".join([MATRIX, "tests/fault_injection/helpers_730.py", "tests/test_storage_paths.py"]) + "\n"

    def ls_tree(self, *args, **kwargs):
        if args and args[0] == "ls-tree":
            return self.LISTING
        return self.real_git(*args, **kwargs)

    def setUp(self):
        self.real_git = RS.st.tia_git

    def test_billing_and_persistence_suites_run_the_whole_matrix(self):
        rules = RS.planner.load_rules()
        for name in ("billing", "persistence"):
            with self.subTest(suite=name), mock.patch.object(RS.st, "tia_git", side_effect=self.ls_tree):
                tests = RS.planner.resolve_suite(name, rules, "HEAD", [])["tests"]
                self.assertIn(self.MATRIX, tests)
                self.assertNotIn("tests/fault_injection/helpers_730.py", tests)

    def test_generation_and_download_changes_put_the_matrix_in_l1(self):
        selected = {"full": [], "alarms": [], "notes": [], "nodeids": [], "new_test_files": [], "node_mjs": [],
                    "selected": 0, "reasons": {}}
        graph = mock.Mock(tests={}, commit="0" * 40, readers_of=mock.Mock(return_value=[]))
        for path in ("app/services/generation.py", "app/services/result_downloads.py", "app/services/storage.py"):
            with self.subTest(path=path), \
                    mock.patch.object(RS.st, "tia_git", side_effect=self.ls_tree), \
                    mock.patch.object(RS.st, "select_for_diff", return_value=selected), \
                    mock.patch.object(RS.st, "changed_files", return_value=[("M", path, path)]), \
                    mock.patch.object(RS.planner, "comment_only", return_value=False):
                result = RS.planner.plan(graph, "HEAD", "HEAD", durations={})
                self.assertIn(self.MATRIX, result["L1"]["tests"])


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
        # 图里其余的全量用一条 6000 s 代表：否则选中部分超过全量一半，L1 改走分片全量。
        graph = mock.Mock(tests={self.KNOWN: {"seconds": 0.5}, "tests/test_rest_694.py::T::test_b": {"seconds": 6000.0}},
                          commit="0" * 40)
        selected = {"alarms": [], "full": [], "notes": [], "nodeids": [self.KNOWN], "new_test_files": [self.NEW],
                    "node_mjs": [], "selected": 2, "reasons": {self.KNOWN: ["改到的函数"]}}
        rows = [("A", None, self.NEW)]
        rules = {**RS.planner.load_rules(), "repo_scan": []}
        with mock.patch.object(RS.planner.st, "select_for_diff", return_value=selected), \
                mock.patch.object(RS.planner.st, "changed_files", return_value=rows):
            result = RS.planner.plan(graph, "HEAD", "HEAD", durations={"tests/test_known_694.py": 0.5}, rules=rules)
        self.assertEqual(result["L0"]["tests"], [self.KNOWN])
        self.assertIn(self.NEW, result["L1"]["tests"])
        self.assertEqual(result["L1"]["tiers"][RS.cost_tiers.UNKNOWN], 1)
        self.assertGreaterEqual(result["L1"]["estimated_seconds"], RS.cost_tiers.SLOW_SECONDS)

    def test_unknown_file_is_packed_as_slow(self):
        quick = [f"tests/test_q{index}_694.py::T::test_x" for index in range(4)]
        groups = RS.groups_for([self.NEW, *quick], {nodeid: 1.0 for nodeid in quick}, 2)
        self.assertIn([self.NEW], groups)

    def test_whole_file_entry_is_packed_by_its_cases_in_the_graph(self):
        # b08b8668 的 L0：三个整仓守卫以整文件写进选择文件，按慢档装箱，两槽实测 3.1 s 对 16.1 s。
        # 文件名和秒数照搬那次：同为慢档时装箱按名字排，换名字就复现不了。
        scope, hygiene = "tests/test_browser_runner_scope_guard.py", "tests/test_repo_hygiene.py"
        dup = "tests/test_duplicate_top_level_functions.py"
        seconds = {f"{scope}::T::test_a": 3.0, f"{scope}::T::test_b": 0.05, f"{hygiene}::test_a": 0.8,
                   f"{dup}::test_inventory": 7.0, f"{dup}::test_baseline": 1.17,
                   "tests/test_browser_process.py::T::test_launch": 6.97,
                   "tests/test_generation_dependency_582.py::test_specs": 0.1,
                   "tests/test_terminology_guard.py::T::test_terms": 3.17}
        whole = [scope, hygiene, dup]
        cases = ["tests/test_browser_process.py::T::test_launch", "tests/test_generation_dependency_582.py::test_specs",
                 "tests/test_terminology_guard.py::T::test_terms"]

        def cost(entry):
            if "::" in entry:
                return seconds[entry]
            return sum(value for nodeid, value in seconds.items() if nodeid.split("::", 1)[0] == entry)

        groups = RS.groups_for(whole + cases, seconds, 2)
        self.assertEqual(sorted(entry for group in groups for entry in group), sorted(whole + cases))
        self.assertLessEqual(max(sum(cost(entry) for entry in group) for group in groups), 12.0)

    def test_repo_scan_guards_are_packed_by_rule_seconds_not_graph_seconds(self):
        # #745：图里的守卫秒数是没有缓存时测的；照它装箱，两条守卫各占一箱，其余测试挤在一箱。
        rules = {entry["nodeid"]: entry["seconds"] for entry in RS.planner.load_rules()["repo_scan"]}
        browser = "tests/test_browser_process.py::BrowserProcessTests::test_repository_browser_launches_use_helper"
        graph = mock.Mock(not_passed={}, tests={f"{DUPLICATE_GUARD_FILE}::test_inventory": {"seconds": 7.0},
                                                f"{DUPLICATE_GUARD_FILE}::test_baseline": {"seconds": 1.17},
                                                browser: {"seconds": 6.97}})
        seen = {}

        def run_pytest(tree, out, nodeids, seconds, *args, **kwargs):
            seen.update(seconds)
            return {"workers": 1, "rc": 0, "failed": [], "counts": {}, "seconds": 0.1}
        out = Path(tempfile.mkdtemp(prefix="tia694-pack-"))
        result = {"L0": {"checks": [], "tests": [DUPLICATE_GUARD_FILE, browser], "commands": []}}
        with mock.patch.object(RS, "run_pytest", side_effect=run_pytest):
            RS.execute_layer("L0", result, graph, ROOT, out, 3, out / "pycache")
        self.assertEqual(seen[DUPLICATE_GUARD_FILE], rules[DUPLICATE_GUARD_FILE])
        self.assertEqual(seen[browser], rules[browser])
        # 整文件条目按规则秒数算，不再按图里各用例之和。
        self.assertEqual(RS._entry_seconds(DUPLICATE_GUARD_FILE, seen, {}), rules[DUPLICATE_GUARD_FILE])


class PerFileCheckTests(unittest.TestCase):
    """L0 逐文件检查只拦这次带进来的问题。

    6ba24d15 的 L0 测试全绿：node-check 对 Tabbit 任务脚本是假红；utf8-lf 是真红（这次把
    tests/tabbit_e2e_evidence.py 从 LF 改成了 CRLF），但之后再改这个文件的提交不该为它判红。
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-")
        self.addCleanup(temp.cleanup)
        self.tree = Path(temp.name)

    def write(self, path: str, data: bytes) -> str:
        target = self.tree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return path

    def check(self, rows, base_blobs: dict[str, str]) -> dict[str, list[str]]:
        def show(commit, path):
            return base_blobs.get(path)
        with mock.patch.object(RS.planner.st, "show", side_effect=show):
            checks = RS.planner.per_file_checks(rows, "base694")
        # i18n-validate 是整仓扫描，临时目录里没有它的脚本。
        checks = [item for item in checks if item["id"] in ("node-check", "utf8-lf")]
        return {item["id"]: item["problems"] for item in RS.run_checks(checks, self.tree, {})}

    def test_tabbit_task_script_is_checked_as_an_async_function_body(self):
        # tests/tabbit_quiet_exit.js 由 Tabbit 当异步函数体执行：顶层 await 和 return 都合法。
        script = self.write("tests/tabbit_quiet_694.js",
                            b"const report = [];\nfor (const p of pages()) { await p.title(); }\nreturn report;\n")
        broken = self.write("tests/tabbit_broken_694.js", b"const report = ;\nawait pages();\n")
        problems = self.check([("A", None, script), ("A", None, broken)], {})
        self.assertEqual([problem.split(":", 1)[0] for problem in problems["node-check"]], [broken])

    def test_static_script_shaped_like_a_task_body_stays_red(self):
        # static/ 下的由浏览器载入，顶层 return 是真错误。单独的顶层 await 不算：Node 24 会按 ES 模块重新解析。
        page = self.write("static/js/page_694.js", b"await fetch('/x');\nreturn 1;\n")
        problems = self.check([("A", None, page)], {})
        self.assertEqual(len(problems["node-check"]), 1, problems)

    def test_file_stored_with_crlf_is_not_red_for_keeping_it(self):
        # b08b8668 上 tests/tabbit_e2e_evidence.py 已是 CRLF（292/292 行）。
        kept = self.write("tests/evidence_694.py", b"a = 1\r\nb = 2\r\nc = 3\r\n")
        problems = self.check([("M", kept, kept)], {kept: "a = 1\r\nb = 2\r\n"})
        self.assertEqual(problems["utf8-lf"], [])

    def test_newly_introduced_crlf_is_red(self):
        # turned 就是 6ba24d15 那一下：base 是 LF，提交后整文件 CRLF。
        turned = self.write("tests/turned_694.py", b"a = 1\r\nb = 2\r\n")
        added = self.write("tests/added_694.py", b"a = 1\r\n")
        moved = self.write("tests/moved_694.py", b"a = 1\r\n")
        problems = self.check([("M", turned, turned), ("A", None, added), ("R", "tests/old_694.py", moved)],
                              {turned: "a = 1\nb = 2\n", "tests/old_694.py": "a = 1\n"})
        self.assertEqual(sorted(problem.split(":", 1)[0] for problem in problems["utf8-lf"]),
                         sorted([turned, added, moved]))


if __name__ == "__main__":
    unittest.main()
