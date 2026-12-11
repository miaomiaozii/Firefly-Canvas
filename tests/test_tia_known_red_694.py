"""#694 已知红清单和「只在 L2 跑」的用例。

已知红：主干上已知会红、有开着的票在修的用例。照常跑；红了单列、不挡 L0/L1 和并图；
转绿、清单超过 5 条、票关了条目还在都判不通过。
只在 L2 跑：risk_rules.json 的 l2_only 列出的慢用例不进 L0/L1，最多晚 5 张票在 L2 发现；
L2 红时从依赖图 meta.increments 列出推迟过它的合入。
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TIA = ROOT / "tools" / "tia"
LISTED = "tests/test_known.py::KnownTests::test_red"
OTHER = "tests/test_known.py::KnownTests::test_other"


def _tia694_load_known_red_modules():
    with mock.patch.object(sys, "path", [str(TIA), str(ROOT / "tools"), *sys.path]):
        loaded = []
        for name in ("run_selected", "l2_full", "select_plugin"):
            spec = importlib.util.spec_from_file_location(f"tia694_kr_{name}", TIA / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            loaded.append(module)
    return loaded


RS, L2, SELECT = _tia694_load_known_red_modules()
KR = RS.known_red


def _known_entry(nodeid: str = LISTED, ticket=725, **extra) -> dict:
    return {"nodeid": nodeid, "ticket": ticket, "source": "L2 @240ea2f0", "approved": "reviewer 2026-12-11", **extra}


def _write_known_list(tree: Path, entries: list) -> None:
    path = tree / KR.LIST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")


def _open_ticket(ticket: int) -> str:
    return "OPEN"


class KnownRedListCheckTests(unittest.TestCase):
    def test_valid_entry_is_usable(self):
        valid, problems = KR.check_known_red([_known_entry()], {LISTED}, _open_ticket)
        self.assertEqual(problems, [])
        self.assertEqual([entry["nodeid"] for entry in valid], [LISTED])

    def test_more_than_five_entries_voids_the_whole_list(self):
        entries = [_known_entry(f"tests/test_known.py::test_{index}") for index in range(KR.MAX_KNOWN_RED + 1)]
        valid, problems = KR.check_known_red(entries, None, _open_ticket)
        self.assertEqual(valid, [])
        self.assertTrue(any("超过上限" in problem for problem in problems), problems)

    def test_entry_must_name_one_exact_test(self):
        for nodeid in ("tests/test_known.py", "tests/test_known.py::Known*", "tests/test_known.py::"):
            with self.subTest(nodeid=nodeid):
                valid, problems = KR.check_known_red([_known_entry(nodeid)], None, None)
                self.assertEqual(valid, [])
                self.assertTrue(problems)

    def test_entry_needs_ticket_source_and_approval(self):
        for field in ("ticket", "source", "approved"):
            with self.subTest(field=field):
                entry = _known_entry()
                del entry[field]
                valid, problems = KR.check_known_red([entry], None, None)
                self.assertEqual(valid, [])
                self.assertTrue(any(field in problem for problem in problems), problems)

    def test_closed_ticket_with_entry_still_listed_is_a_problem(self):
        valid, problems = KR.check_known_red([_known_entry()], None, lambda ticket: "CLOSED")
        self.assertEqual(valid, [])
        self.assertTrue(any("CLOSED" in problem for problem in problems), problems)

    def test_unknown_ticket_state_is_a_problem(self):
        valid, problems = KR.check_known_red([_known_entry()], None, lambda ticket: None)
        self.assertEqual(valid, [])
        self.assertTrue(problems)

    def test_entry_missing_from_the_graph_is_a_problem(self):
        valid, problems = KR.check_known_red([_known_entry()], {OTHER}, None)
        self.assertEqual(valid, [])
        self.assertTrue(problems)

    def test_shipped_list_is_valid_offline(self):
        entries, problems = KR.read_known_red(ROOT / KR.LIST_RELATIVE)
        valid, more = KR.check_known_red(entries, None, None)
        self.assertEqual(problems + more, [])
        self.assertLessEqual(len(entries), KR.MAX_KNOWN_RED)


class KnownRedRunTests(unittest.TestCase):
    """run_selected.apply_known_red：L0/L1 的通过与否。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-known-red-")
        self.addCleanup(temp.cleanup)
        self.tree = Path(temp.name)

    def outcome(self, failed, entries, broken=(), ticket_state=None, graph_ids=None) -> dict:
        _write_known_list(self.tree, entries)
        tests = {"rc": 1 if failed or broken else 0, "failed": list(failed), "broken": list(broken)}
        return RS.apply_known_red(tests, [LISTED, OTHER], self.tree, graph_ids, ticket_state)

    def test_listed_red_is_reported_but_does_not_fail(self):
        result = self.outcome([LISTED], [_known_entry()])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["failed"], [LISTED])

    def test_other_red_still_fails(self):
        result = self.outcome([LISTED, OTHER], [_known_entry()])
        self.assertFalse(result["ok"])

    def test_listed_test_going_green_fails_and_asks_for_removal(self):
        result = self.outcome([], [_known_entry()])
        self.assertFalse(result["ok"])
        self.assertEqual(result["went_green"], [LISTED])

    def test_invalid_list_does_not_excuse_the_red(self):
        result = self.outcome([LISTED], [_known_entry()], ticket_state=lambda ticket: "CLOSED")
        self.assertFalse(result["ok"])
        self.assertTrue(result["problems"])

    def test_crashed_worker_is_not_read_as_green(self):
        result = self.outcome([], [_known_entry()], broken=["w0"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["went_green"], [])

    def test_no_list_changes_nothing(self):
        self.assertTrue(self.outcome([], [])["ok"])
        self.assertFalse(self.outcome([OTHER], [])["ok"])

    def test_merge_record_lists_known_reds_separately(self):
        graph = types.SimpleNamespace(commit="1" * 40)
        result = {"full": [], "base": "1" * 40, "L1": {"tests": [LISTED]}, "l2_only_deferred": ["x::y"]}
        with mock.patch.object(RS.st, "tia_git", return_value="t" * 40 + "\n"), \
                mock.patch.object(RS.fpp.gate, "trusted_node_executable", return_value=""):
            RS.write_merge_record(self.tree, graph, result, "2" * 40, True, [LISTED])
        record = json.loads((self.tree / "tia-run.json").read_text(encoding="utf-8"))
        self.assertTrue(record["ok"])
        self.assertEqual(record["known_red"], [LISTED])
        self.assertEqual(record["l2_only_deferred"], ["x::y"])


class KnownRedL2Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-known-red-l2-")
        self.addCleanup(temp.cleanup)
        self.tree = Path(temp.name)

    @staticmethod
    def report(new=(), rc=None, broken=()) -> dict:
        return {"rc": (1 if new else 0) if rc is None else rc, "new": list(new), "loadonly": [],
                "broken": list(broken), "policy_violation": False}

    def test_listed_red_is_attributed_to_its_ticket(self):
        _write_known_list(self.tree, [_known_entry()])
        reports = {"nonagent": self.report([LISTED]), "agent": self.report()}
        listed = L2.known_red_report(self.tree, reports, _open_ticket)
        decision = L2.l2_decision(reports, listed["attributed"])
        self.assertTrue(decision["install"], decision)
        self.assertEqual(decision["attributed"], {LISTED: "#725（已知红清单）"})
        self.assertEqual(listed["red"], [LISTED])

    def test_listed_test_green_in_both_suites_is_reported(self):
        _write_known_list(self.tree, [_known_entry()])
        listed = L2.known_red_report(self.tree, {"nonagent": self.report(), "agent": self.report()}, _open_ticket)
        self.assertEqual(listed["went_green"], [LISTED])

    def test_incomplete_suite_does_not_claim_green(self):
        _write_known_list(self.tree, [_known_entry()])
        listed = L2.known_red_report(self.tree, {"nonagent": self.report(), "agent": None}, _open_ticket)
        self.assertEqual(listed["went_green"], [])

    def test_closed_ticket_entry_does_not_attribute(self):
        _write_known_list(self.tree, [_known_entry()])
        reports = {"nonagent": self.report([LISTED]), "agent": self.report()}
        listed = L2.known_red_report(self.tree, reports, lambda ticket: "CLOSED")
        decision = L2.l2_decision(reports, listed["attributed"])
        self.assertFalse(decision["install"])
        self.assertEqual(decision["unattributed"], [LISTED])
        self.assertTrue(listed["problems"])


SLOW = "tests/test_slow.py::test_lock[video-60s]"
FAST_TWIN = "tests/test_slow.py::test_lock[video-12s]"
RULES = {"l2_only": [{"nodeid": SLOW, "why": "x", "source": "y"}]}


class L2OnlyPlanTests(unittest.TestCase):
    def test_selected_l2_only_test_is_deferred(self):
        for selected in ([SLOW, FAST_TWIN], ["tests/test_slow.py"], ["tests/test_slow.py::test_lock"]):
            with self.subTest(selected=selected):
                self.assertEqual(RS.planner.l2_only_skipped(RULES, ["app/x.py"], selected), [SLOW])

    def test_unselected_l2_only_test_is_not_listed(self):
        self.assertEqual(RS.planner.l2_only_skipped(RULES, ["app/x.py"], [FAST_TWIN]), [])
        self.assertEqual(RS.planner.l2_only_skipped(RULES, ["app/x.py"], ["tests/test_other.py"]), [])

    def test_editing_its_own_test_file_runs_it_in_l1(self):
        self.assertEqual(RS.planner.l2_only_skipped(RULES, ["tests/test_slow.py"], [SLOW]), [])

    def test_shipped_l2_only_list_names_exact_existing_tests(self):
        rules = RS.planner.load_rules()
        entries = rules["l2_only"]
        self.assertEqual(len(entries), 8)
        for entry in entries:
            nodeid = entry["nodeid"]
            with self.subTest(nodeid=nodeid):
                file, _, rest = nodeid.partition("::")
                self.assertTrue((ROOT / file).is_file())
                name = rest.split("::")[-1].split("[", 1)[0]
                self.assertIn(f"def {name}(", (ROOT / file).read_text(encoding="utf-8"))
                self.assertTrue(entry.get("why") and entry.get("source"))


class L2OnlyRuntimeExcludeTests(unittest.TestCase):
    """整文件被选中时，select_plugin 按 `-` 行剔掉只在 L2 跑的用例。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tia694-exclude-")
        self.addCleanup(temp.cleanup)
        listed = Path(temp.name) / "select.txt"
        listed.write_text(f"tests/test_slow.py\n-{SLOW}\n", encoding="utf-8")
        for name in ("_files", "_dirs", "_ids", "_excluded"):
            self.addCleanup(setattr, SELECT, name, getattr(SELECT, name))
            setattr(SELECT, name, set())
        self.addCleanup(setattr, SELECT, "_root", SELECT._root)
        config = types.SimpleNamespace(getoption=lambda option: str(listed), rootpath=ROOT)
        SELECT.pytest_tia_select_configure(config)

    def test_excluded_case_is_dropped_and_its_siblings_kept(self):
        self.assertFalse(SELECT._wanted(SLOW))
        self.assertTrue(SELECT._wanted(FAST_TWIN))
        self.assertNotIn("-" + SLOW, SELECT._ids)


class L2OnlySuspectTests(unittest.TestCase):
    def test_red_l2_only_test_lists_the_merges_that_deferred_it(self):
        with tempfile.TemporaryDirectory(prefix="tia694-suspects-") as temp:
            graph = Path(temp) / "graph.json.gz"
            increments = [{"commit": "a" * 40, "l2_only": [SLOW]}, {"commit": "b" * 40},
                          {"commit": "c" * 40, "l2_only": [SLOW]}]
            with gzip.open(graph, "wb") as handle:
                handle.write(json.dumps({"meta": {"increments": increments}}).encode("utf-8"))
            suspects = L2.l2_only_suspects([SLOW, OTHER], RULES, graph)
        self.assertEqual(suspects, {SLOW: ["a" * 40, "c" * 40]})

    def test_no_graph_means_no_suspects_recorded(self):
        self.assertEqual(L2.l2_only_suspects([SLOW], RULES, Path("missing.json.gz")), {SLOW: []})


if __name__ == "__main__":
    unittest.main()
