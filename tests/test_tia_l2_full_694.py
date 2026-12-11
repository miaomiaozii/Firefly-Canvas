"""#694 L2 安全网一键脚本：什么时候替换共享依赖图。

两套插桩全量都要给出结论；复跑后仍红的用例必须全部归因到票，才替换图。
否则保留旧图，选择器继续用旧图（或因过期退回全量），不会拿一张带着未知红的图去选测试。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TIA = ROOT / "tools" / "tia"


def _tia694_load_l2_full():
    with mock.patch.object(sys, "path", [str(TIA), str(ROOT / "tools"), *sys.path]):
        spec = importlib.util.spec_from_file_location("tia694_l2_full", TIA / "l2_full.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


L2 = _tia694_load_l2_full()
RED = "tests/test_x.py::T::test_red"


def _l2_report(rc: int = 0, new: tuple[str, ...] = (), **extra) -> dict:
    return {"rc": rc, "new": list(new), "loadonly": [], "broken": [], "policy_violation": False, **extra}


class InstallDecisionTests(unittest.TestCase):
    def test_both_suites_green_installs(self):
        decision = L2.l2_decision({"nonagent": _l2_report(), "agent": _l2_report()}, {})
        self.assertTrue(decision["install"], decision)

    def test_attributed_red_still_installs(self):
        decision = L2.l2_decision({"nonagent": _l2_report(1, (RED,)), "agent": _l2_report()}, {RED: "#695 重名守卫"})
        self.assertTrue(decision["install"], decision)
        self.assertEqual(decision["reds"], [RED])

    def test_unattributed_red_keeps_the_old_graph(self):
        decision = L2.l2_decision({"nonagent": _l2_report(1, (RED,)), "agent": _l2_report()}, {})
        self.assertFalse(decision["install"])
        self.assertEqual(decision["unattributed"], [RED])

    def test_incomplete_suite_keeps_the_old_graph(self):
        for report in (None, _l2_report(2), _l2_report(broken=["s3"]), _l2_report(policy_violation=True)):
            with self.subTest(report=report):
                decision = L2.l2_decision({"nonagent": _l2_report(), "agent": report}, {})
                self.assertFalse(decision["install"])
                self.assertTrue(decision["reasons"])

    def test_failure_without_red_list_keeps_the_old_graph(self):
        # rc=1 但 .new 和 .loadonly 都为空：全量自己判了不通过（如网络守卫违规），不能当作全绿。
        decision = L2.l2_decision({"nonagent": _l2_report(1), "agent": _l2_report()}, {})
        self.assertFalse(decision["install"])

    def test_rerun_pass_is_loadonly_not_a_miss(self):
        # 12-11 的 L2：两套都 rc=1、new=0、各一条 loadonly（591 4k-browser、396 deadline，只在满载时红）。
        flaky = "tests/test_soon_gemini_edits_591.py::test_x[4k-browser]"
        decision = L2.l2_decision({"nonagent": _l2_report(1, loadonly=[flaky]), "agent": _l2_report()}, {})
        self.assertTrue(decision["install"], decision)
        self.assertEqual(decision["reds"], [])
        self.assertEqual(decision["loadonly"], [flaky])


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tia694-l2-")
        self.dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_install_keeps_the_previous_graph(self):
        store = self.dir / "store"
        store.mkdir()
        (store / "graph.json.gz").write_bytes(b"old")
        fresh = self.dir / "graph.json.gz"
        fresh.write_bytes(b"new")
        L2.install_graph(fresh, store)
        self.assertEqual((store / "graph.json.gz").read_bytes(), b"new")
        self.assertEqual((store / "graph.prev.json.gz").read_bytes(), b"old")
        self.assertEqual(sorted(path.name for path in store.iterdir()), ["graph.json.gz", "graph.prev.json.gz"])

    def test_tree_must_be_clean_and_lf(self):
        tree = self.dir / "tree"
        tree.mkdir()

        def git(*args):
            subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=tree, check=True, capture_output=True)

        git("init", "-q")
        (tree / "a.py").write_bytes(b"x = 1\n")
        git("add", "a.py")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "a")
        self.assertEqual(L2.tree_problems(tree), [])
        (tree / "a.py").write_bytes(b"x = 1\r\n")
        problems = L2.tree_problems(tree)
        self.assertTrue(any("CRLF" in problem for problem in problems), problems)
        self.assertTrue(any("不干净" in problem for problem in problems), problems)

    def test_crlf_that_the_repository_asks_for_is_not_a_problem(self):
        # 240ea2f0 上：.bat 由 .gitattributes 要求 eol=crlf；有的文件入库时就是 CRLF。测试跑的就是这些字节。
        tree = self.dir / "tree"
        tree.mkdir()

        def git(*args):
            subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=tree, check=True, capture_output=True)

        git("init", "-q")
        (tree / ".gitattributes").write_bytes(b"*.bat text eol=crlf\n")
        (tree / "run.bat").write_bytes(b"@echo off\r\n")
        (tree / "committed_crlf.py").write_bytes(b"x = 1\r\n")
        git("add", ".gitattributes", "run.bat")
        git("-c", "core.safecrlf=false", "add", "committed_crlf.py")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "a")
        self.assertEqual(L2.tree_problems(tree), [])


class NoInstallTests(unittest.TestCase):
    """L1 回退两套全量时在合入前的树上跑：图要等合入后由 merge_graph.py 并进来，不能先装。"""

    def test_no_install_builds_but_leaves_the_shared_graph(self):
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            store, built = Path(temp) / "store", Path(temp) / "graph.json.gz"
            store.mkdir()
            (store / "graph.json.gz").write_bytes(b"old")
            built.write_bytes(b"new")
            decision = L2.conclude({"install": True, "reasons": []}, built, store, install=False)
            self.assertEqual((store / "graph.json.gz").read_bytes(), b"old")
            self.assertNotIn("installed", decision)
            self.assertEqual(decision["built"], str(built))

    def test_install_replaces_the_shared_graph(self):
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            store, built = Path(temp) / "store", Path(temp) / "graph.json.gz"
            built.write_bytes(b"new")
            decision = L2.conclude({"install": True, "reasons": []}, built, store, install=True)
            self.assertEqual((store / "graph.json.gz").read_bytes(), b"new")
            self.assertEqual(decision["installed"], str(store / "graph.json.gz"))

    def test_rejected_decision_never_installs(self):
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            store, built = Path(temp) / "store", Path(temp) / "graph.json.gz"
            built.write_bytes(b"new")
            decision = L2.conclude({"install": False, "reasons": ["x"]}, built, store, install=True)
            self.assertFalse((store / "graph.json.gz").exists())
            self.assertNotIn("installed", decision)


class AttributionFileTests(unittest.TestCase):
    def test_attribution_file_maps_red_to_ticket(self):
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            path = Path(temp) / "attributed.json"
            path.write_text(json.dumps({RED: "#695"}), encoding="utf-8")
            self.assertEqual(L2.load_attributed(path), {RED: "#695"})
            path.write_text(json.dumps({RED: ""}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "票"):
                L2.load_attributed(path)


if __name__ == "__main__":
    unittest.main()
