"""#694 合入后增量并图：L1 插桩跑出的边并进共享依赖图，图的提交号前移到合入提交。

没被选中的测试没有执行到改动的代码，它们的旧边仍然有效，所以只换重跑过的测试的边。
前提不成立（图已前移、L1 没按当前图选、测的树和合入的树不同、环境不符）一律拒绝，
图原样不动：下一次选择从旧提交算 diff，只会多选。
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
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TIA = ROOT / "tools" / "tia"
OLD = "1" * 40
NEW = "2" * 40


def _tia694_load_merge_modules():
    with mock.patch.object(sys, "path", [str(TIA), str(ROOT / "tools"), *sys.path]):
        loaded = []
        for name in ("merge_graph", "run_selected"):
            spec = importlib.util.spec_from_file_location(f"tia694_{name}", TIA / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            loaded.append(module)
    return loaded


MG, RS = _tia694_load_merge_modules()


def _old_graph() -> dict:
    return {
        "version": 2, "commit": OLD,
        "meta": {"complete": "1", "python": "3.12.10", "node": "v24.14.1"},
        "paths": ["app/a.py", "tests/test_a.py", "tests/test_gone.py", "static/a.css"],
        "functions": [["app/a.py", "old_helper"], ["app/a.py", "shared"]],
        "contexts": {
            "item:tests/test_a.py::test_one": {"f": [0]},
            "item:tests/test_a.py::test_two": {"f": [1]},
            "item:tests/test_gone.py::test_gone": {"r": [3]},
            "scope:tests/test_a.py": {"f": [1]},
            "proc@0:py-1": {"r": [1]},
        },
        "tests": {
            "tests/test_a.py::test_one": {"ctx": ["item:tests/test_a.py::test_one", "scope:tests/test_a.py",
                                                   "proc@0:py-1"], "seconds": 0.5},
            "tests/test_a.py::test_two": {"ctx": ["item:tests/test_a.py::test_two", "scope:tests/test_a.py",
                                                   "proc@0:py-1"], "seconds": 0.25},
            "tests/test_gone.py::test_gone": {"ctx": ["item:tests/test_gone.py::test_gone", "proc@0:py-1"],
                                              "seconds": 1.0},
        },
        "collect_seconds": {"tests/test_a.py": 0.1},
        "not_passed": {"tests/test_a.py::test_one": "failed"},
    }


def _partial_graph() -> dict:
    """L1 只重跑了 test_one：它现在调用 new_helper，不再调用 old_helper。"""
    return {
        "version": 2, "commit": NEW,
        "paths": ["tests/test_a.py", "app/a.py", "app/b.py"],
        "functions": [["app/a.py", "new_helper"], ["app/b.py", "added"]],
        "contexts": {
            "item:tests/test_a.py::test_one": {"f": [0]},
            "scope:tests/test_a.py": {"f": [1]},
            "proc@inc.0:py-9": {"r": [0]},
        },
        "tests": {
            "tests/test_a.py::test_one": {"ctx": ["item:tests/test_a.py::test_one", "scope:tests/test_a.py",
                                                   "proc@inc.0:py-9"], "seconds": 0.75},
        },
        "collect_seconds": {"tests/test_a.py": 0.2},
        "not_passed": {},
    }


def _names(graph: dict, nodeid: str, kind: str = "f") -> set:
    found = set()
    for ctx in graph["tests"][nodeid]["ctx"]:
        for value in graph["contexts"].get(ctx, {}).get(kind, ()):
            found.add(tuple(graph["functions"][value]) if kind == "f" else graph["paths"][value])
    return found


class MergeIncrementTests(unittest.TestCase):
    def merged(self, dropped=frozenset()) -> dict:
        return MG.merge_increment(_old_graph(), _partial_graph(), NEW, set(dropped))

    def test_commit_moves_and_full_build_is_remembered(self):
        graph = self.merged()
        self.assertEqual(graph["commit"], NEW)
        self.assertEqual(graph["meta"]["full_commit"], OLD)
        self.assertEqual(graph["meta"]["complete"], "1")
        self.assertEqual(graph["meta"]["increments"], [{"commit": NEW, "from": OLD, "tests": 1}])

    def test_l2_only_tests_deferred_by_the_merge_are_remembered_for_l2(self):
        deferred = ["tests/test_slow.py::test_sixty[60s]"]
        graph = MG.merge_increment(_old_graph(), _partial_graph(), NEW, set(), deferred)
        self.assertEqual(graph["meta"]["increments"][-1]["l2_only"], deferred)

    def test_rerun_test_gets_its_new_edges_only(self):
        graph = self.merged()
        edges = _names(graph, "tests/test_a.py::test_one")
        self.assertIn(("app/a.py", "new_helper"), edges)
        self.assertNotIn(("app/a.py", "old_helper"), edges)
        self.assertEqual(graph["tests"]["tests/test_a.py::test_one"]["seconds"], 0.75)

    def test_tests_not_rerun_keep_their_old_edges(self):
        graph = self.merged()
        self.assertIn(("app/a.py", "shared"), _names(graph, "tests/test_a.py::test_two"))
        self.assertIn("static/a.css", _names(graph, "tests/test_gone.py::test_gone", "r"))

    def test_shared_context_is_unioned_not_replaced(self):
        # 模块级上下文被没重跑的 test_two 共用：只能并，不能用重跑的结果覆盖。
        edges = _names(self.merged(), "tests/test_a.py::test_two")
        self.assertIn(("app/a.py", "shared"), edges)
        self.assertIn(("app/b.py", "added"), edges)

    def test_dropped_tests_and_their_private_contexts_disappear(self):
        graph = self.merged({"tests/test_gone.py::test_gone"})
        self.assertNotIn("tests/test_gone.py::test_gone", graph["tests"])
        self.assertNotIn("item:tests/test_gone.py::test_gone", graph["contexts"])

    def test_not_passed_follows_the_rerun(self):
        partial = _partial_graph()
        partial["tests"]["tests/test_a.py::test_new"] = {"ctx": ["proc@inc.0:py-9"], "seconds": 0.0}
        partial["not_passed"] = {"tests/test_a.py::test_new": "skipped"}
        graph = MG.merge_increment(_old_graph(), partial, NEW, set())
        self.assertEqual(graph["not_passed"], {"tests/test_a.py::test_new": "skipped"})

    def test_merged_graph_loads_in_the_selector(self):
        path = Path(tempfile.mkdtemp(prefix="tia694-merge-")) / "graph.json.gz"
        path.write_bytes(gzip.compress(json.dumps(self.merged()).encode("utf-8")))
        loaded = RS.st.Graph(path)
        self.assertEqual(loaded.commit, NEW)
        self.assertEqual(loaded.executors("app/b.py", {"added"}),
                         {"tests/test_a.py::test_one", "tests/test_a.py::test_two"})


class CommandOnlyRunTests(unittest.TestCase):
    def test_l1_with_only_commands_merges_no_test_edges(self):
        # 只改 chat-dock 时 L1 只跑 node --test，没有 pytest，输出目录里没有 tia/。
        with tempfile.TemporaryDirectory(prefix="tia694-merge-") as temp:
            partial = MG.partial_from_run(Path(temp), NEW)
        self.assertEqual(partial["tests"], {})
        merged = MG.merge_increment(_old_graph(), partial, NEW, set())
        self.assertEqual(merged["commit"], NEW)
        self.assertEqual(set(merged["tests"]), set(_old_graph()["tests"]))


class DroppedTestsTests(unittest.TestCase):
    def test_deleted_test_file_drops_its_tests(self):
        rows = [("D", "tests/test_gone.py", None)]
        record = {"selected": []}
        self.assertEqual(MG.dropped_tests(_old_graph(), _partial_graph(), record, rows),
                         {"tests/test_gone.py::test_gone"})

    def test_selected_but_not_collected_any_more_is_dropped(self):
        record = {"selected": ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]}
        self.assertEqual(MG.dropped_tests(_old_graph(), _partial_graph(), record, []),
                         {"tests/test_a.py::test_two"})

    def test_whole_file_entry_covers_every_old_test_of_that_file(self):
        record = {"selected": ["tests/test_a.py"]}
        self.assertEqual(MG.dropped_tests(_old_graph(), _partial_graph(), record, []),
                         {"tests/test_a.py::test_two"})


def _record(**changes) -> dict:
    record = {"layer": "L1", "instrumented": True, "ok": True, "full": [], "graph_commit": OLD, "base": OLD,
              "head": NEW, "head_tree": "t" * 40, "selected": ["tests/test_a.py::test_one"],
              "meta": {"python": "3.12.10", "node": "v24.14.1"}}
    record.update(changes)
    return record


class IncrementPreconditionTests(unittest.TestCase):
    def problems(self, **changes) -> list[str]:
        return MG.increment_problems(_old_graph(), _record(**changes), "t" * 40)

    def test_matching_run_is_accepted(self):
        self.assertEqual(self.problems(), [])

    def test_graph_moved_since_the_l1_run(self):
        self.assertTrue(any("前移" in item for item in self.problems(graph_commit="3" * 40)))

    def test_l1_diffed_from_another_base(self):
        self.assertTrue(any("base" in item for item in self.problems(base="3" * 40)))

    def test_merged_tree_differs_from_the_tested_tree(self):
        self.assertTrue(any("树" in item for item in self.problems(head_tree="u" * 40)))

    def test_failed_or_uninstrumented_or_l0_runs_are_refused(self):
        self.assertTrue(self.problems(ok=False))
        self.assertTrue(self.problems(instrumented=False))
        self.assertTrue(self.problems(layer="L0"))
        self.assertTrue(self.problems(full=["tests/conftest.py"]))

    def test_environment_mismatch_is_refused(self):
        self.assertTrue(any("Python" in item for item in self.problems(meta={"python": "3.13.0",
                                                                             "node": "v24.14.1"})))


class FullBuildAgeTests(unittest.TestCase):
    def ago(self, count: int) -> str:
        value = RS.st.tia_git("rev-parse", f"HEAD~{count}", check=False).strip()
        if len(value) != 40:
            self.skipTest(f"历史不足 {count} 个提交")
        return value

    def test_increments_do_not_extend_the_full_build_age_limit(self):
        limit = RS.st.GRAPH_MAX_COMMITS
        graph = types.SimpleNamespace(commit=self.ago(1), meta={"full_commit": self.ago(limit + 1)})
        reason = RS.st.graph_staleness(graph, RS.st.tia_git("rev-parse", "HEAD").strip())
        self.assertIsNotNone(reason)
        self.assertIn("整图", reason)

    def test_recent_full_build_with_increments_is_fresh(self):
        graph = types.SimpleNamespace(commit=self.ago(1), meta={"full_commit": self.ago(10)})
        self.assertIsNone(RS.st.graph_staleness(graph, RS.st.tia_git("rev-parse", "HEAD").strip()))


class InstrumentedL1RecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tia694-rec-")
        self.dir = Path(self.temp.name)
        self.head = RS.st.tia_git("rev-parse", "HEAD").strip()
        data = {"commit": self.head, "meta": {"complete": "1", "python": platform.python_version()},
                "paths": [], "functions": [], "tests": {}, "contexts": {}, "not_passed": {}}
        self.graph = self.dir / "graph.json.gz"
        self.graph.write_bytes(gzip.compress(json.dumps(data).encode("utf-8")))

    def tearDown(self):
        self.temp.cleanup()

    def run_layer(self, layer: str) -> tuple[int, mock.Mock]:
        result = {"base": self.head, "level": "medium", "full": [], "alarms": [], "docs_only": False,
                  "forced_suites": [], "L0": {"checks": [], "tests": [], "commands": []},
                  "L1": {"full": False, "tests": ["tests/test_a.py::test_one"], "commands": []}}
        executed = mock.Mock(return_value={"ok": True, "wall_seconds": 0.0, "known_red": {"failed": []}})
        with mock.patch.object(RS.planner, "plan", return_value=result), \
                mock.patch.object(RS, "execute_layer", executed), \
                contextlib.redirect_stdout(io.StringIO()):
            code = RS._run_selected_main(["--layer", layer, "--graph", str(self.graph), "--head", self.head,
                                          "--tree", str(ROOT), "--out", str(self.dir / layer)])
        return code, executed

    def test_l1_runs_instrumented_and_leaves_a_merge_record(self):
        code, executed = self.run_layer("L1")
        self.assertEqual(code, 0)
        self.assertTrue(executed.call_args.kwargs.get("instrument"))
        record = json.loads((self.dir / "L1" / "tia-run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["graph_commit"], self.head)
        self.assertEqual(record["base"], self.head)
        self.assertEqual(record["head_tree"], RS.st.tia_git("rev-parse", f"{self.head}^{{tree}}").strip())
        self.assertEqual(record["selected"], ["tests/test_a.py::test_one"])
        self.assertTrue(record["ok"])
        self.assertEqual(record["meta"]["python"], platform.python_version())

    def test_l0_stays_uninstrumented(self):
        code, executed = self.run_layer("L0")
        self.assertEqual(code, 0)
        self.assertFalse(executed.call_args.kwargs.get("instrument"))
        self.assertFalse((self.dir / "L0" / "tia-run.json").exists())


if __name__ == "__main__":
    unittest.main()
