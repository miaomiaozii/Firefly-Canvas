"""#694 L2 安全网一键脚本：什么时候替换共享依赖图。

两套插桩全量都要给出结论；复跑后仍红的用例必须全部归因到票，才替换图。
否则保留旧图，选择器继续用旧图（或因过期退回全量），不会拿一张带着未知红的图去选测试。
"""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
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


def _tia694_load_run_full():
    with mock.patch.object(sys, "path", [str(TIA), str(ROOT / "tools"), *sys.path]):
        spec = importlib.util.spec_from_file_location("tia694_run_full", TIA / "run_full.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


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

    def test_loadonly_that_fails_alone_is_a_red(self):
        # 12-11 L2 @240ea2f0：#699 的 wire_583 只在进程里第一次用共享 TLS context 时红，全量复跑把 7 条判成 loadonly。
        wire = "tests/test_comfly_seedream_wire_583.py::ComflySeedreamWireTests::test_wire[doubao-x]"
        reports = {"nonagent": _l2_report(1, loadonly=[wire]), "agent": _l2_report()}
        decision = L2.l2_decision(reports, {}, alone={wire: {"rc": 1, "red": True}})
        self.assertFalse(decision["install"], decision)
        self.assertEqual(decision["reds"], [wire])
        self.assertEqual(decision["unattributed"], [wire])
        self.assertEqual(decision["red_alone"], [wire])
        self.assertEqual(decision["loadonly"], [])
        attributed = L2.l2_decision(reports, {wire: "#725 #699 共享 TLS"}, alone={wire: {"rc": 1, "red": True}})
        self.assertTrue(attributed["install"], attributed)

    def test_loadonly_that_passes_alone_stays_loadonly(self):
        flaky = "tests/test_soon_gemini_edits_591.py::test_x[4k-browser]"
        reports = {"nonagent": _l2_report(1, loadonly=[flaky]), "agent": _l2_report()}
        decision = L2.l2_decision(reports, {}, alone={flaky: {"rc": 0, "red": False}})
        self.assertTrue(decision["install"], decision)
        self.assertEqual(decision["loadonly"], [flaky])
        self.assertEqual(decision["red_alone"], [])


class AloneRerunTests(unittest.TestCase):
    """loadonly 候选逐条在新进程里单独重跑；结果存盘，--reuse 重判时不再跑。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tia694-alone-")
        self.output = Path(self.temp.name)
        self.calls = []

    def tearDown(self):
        self.temp.cleanup()

    def runner(self, tree, out, nodeid):
        self.calls.append(nodeid)
        return {"rc": 1 if "wire" in nodeid else 0, "failed": [nodeid] if "wire" in nodeid else [], "seconds": 1.0}

    def test_each_candidate_runs_in_its_own_process_once(self):
        ids = ["tests/test_wire.py::t[a]", "tests/test_wire.py::t[b]", "tests/test_flaky.py::t"]
        alone = L2.rerun_alone(ROOT, self.output, ids, runner=self.runner)
        self.assertEqual(self.calls, ids)
        self.assertEqual({nodeid: result["red"] for nodeid, result in alone.items()},
                         {ids[0]: True, ids[1]: True, ids[2]: False})
        again = L2.rerun_alone(ROOT, self.output, ids, runner=self.runner)
        self.assertEqual(self.calls, ids, "已有结果的不再重跑")
        self.assertEqual(again, alone)

    def test_broken_alone_run_counts_as_red(self):
        alone = L2.rerun_alone(ROOT, self.output, ["tests/test_x.py::t"],
                               runner=lambda tree, out, nodeid: {"rc": 2, "failed": [], "seconds": 0.1})
        self.assertTrue(alone["tests/test_x.py::t"]["red"])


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
        new = gzip.compress(json.dumps({"commit": "a" * 40}).encode("utf-8"))
        fresh.write_bytes(new)
        L2.install_graph(fresh, store)
        self.assertEqual((store / "graph.json.gz").read_bytes(), new)
        self.assertEqual((store / "graph.prev.json.gz").read_bytes(), b"old")
        self.assertEqual(sorted(path.name for path in store.iterdir()), ["graph.json.gz", "graph.prev.json.gz", "graphs"])
        self.assertEqual([path.name for path in (store / "graphs").iterdir()], ["a" * 40 + ".json.gz"])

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
            new = gzip.compress(json.dumps({"commit": "a" * 40}).encode("utf-8"))
            built.write_bytes(new)
            decision = L2.conclude({"install": True, "reasons": []}, built, store, install=True)
            self.assertEqual((store / "graph.json.gz").read_bytes(), new)
            self.assertEqual(decision["installed"], str(store / "graph.json.gz"))

    def test_rejected_decision_never_installs(self):
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            store, built = Path(temp) / "store", Path(temp) / "graph.json.gz"
            built.write_bytes(b"new")
            decision = L2.conclude({"install": False, "reasons": ["x"]}, built, store, install=True)
            self.assertFalse((store / "graph.json.gz").exists())
            self.assertNotIn("installed", decision)


class LowDiskTests(unittest.TestCase):
    """#746：磁盘余量不足时 fullpytest_par 拒绝启动，退出码 75，不写 .done。没有运行就没有红绿，不能装图。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tia694-l2-")
        self.dir = Path(self.temp.name)
        self.store = self.dir / "store"
        self.store.mkdir()
        (self.store / "graph.json.gz").write_bytes(b"old")
        self.tree = self.dir / "tree"
        self.tree.mkdir()
        self.out = self.dir / "out"

    def tearDown(self):
        self.temp.cleanup()

    def run_l2(self, codes: dict[str, int], *extra: str):
        def stub_runner(tree, output, label, suite, durations):
            return codes[suite]

        with mock.patch.object(L2, "tree_problems", return_value=[]), \
                mock.patch.object(L2, "store_dir", return_value=self.store), \
                mock.patch.object(L2, "_l2_git", return_value="b" * 40 + "\n"), \
                mock.patch.object(L2, "run_instrumented_suite", side_effect=stub_runner) as suites, \
                mock.patch.object(L2, "build_graph", side_effect=AssertionError("没运行不能建图")) as build, \
                contextlib.redirect_stdout(io.StringIO()):
            code = L2._l2_full_main([str(self.tree), "--output-dir", str(self.out), *extra])
        return code, [call.args[3] for call in suites.call_args_list], build

    def assert_not_run(self, code: int, suite: str) -> None:
        self.assertEqual(code, L2.run_selected.EXIT_LOW_DISK)
        self.assertNotIn(code, (0, 1, 2, L2.run_selected.EXIT_FULL))
        progress = (self.out / "progress").read_text(encoding="utf-8").splitlines()
        self.assertTrue(any("磁盘余量不足，未运行" in line for line in progress), progress)
        self.assertTrue(progress[-1].endswith(" end"), progress)
        decision = json.loads((self.out / "decision.json").read_text(encoding="utf-8"))
        self.assertFalse(decision["install"])
        self.assertIn(suite, decision["not_run"])
        # 不留红绿清单：空的 reds 会被读成绿。
        for key in ("reds", "unattributed", "loadonly", "installed", "built"):
            self.assertNotIn(key, decision)
        self.assertEqual((self.store / "graph.json.gz").read_bytes(), b"old")
        self.assertEqual(sorted(path.name for path in self.store.iterdir()), ["graph.json.gz"])

    def test_refused_first_suite_is_not_run_and_skips_the_second(self):
        code, ran, build = self.run_l2({"nonagent": 75, "agent": 0})
        self.assert_not_run(code, "nonagent")
        self.assertEqual(ran, ["nonagent"])
        build.assert_not_called()

    def test_refused_second_suite_is_still_not_run(self):
        code, ran, build = self.run_l2({"nonagent": 0, "agent": 75})
        self.assert_not_run(code, "agent")
        self.assertEqual(ran, ["nonagent", "agent"])
        build.assert_not_called()

    def test_run_full_hands_back_the_runner_code(self):
        full = _tia694_load_run_full()
        fpp = full.fpp
        with mock.patch.object(fpp, "_fullpytest_main", return_value=75) as runner, \
                mock.patch.object(fpp.gate, "isolated_environment", fpp.gate.isolated_environment), \
                mock.patch.object(fpp, "worker_result", fpp.worker_result), \
                mock.patch.object(fpp, "PYTEST", list(fpp.PYTEST)), \
                mock.patch.object(full, "environment_meta", return_value={}):
            code = full._run_full_main([str(self.tree), "l2-agent-x", "--output-dir", str(self.out)])
        self.assertEqual(code, L2.run_selected.EXIT_LOW_DISK)
        runner.assert_called_once()

    def test_reuse_after_refusal_stays_not_run(self):
        # 1 是「有红、保留旧图」：--reuse 读到上次的 not_run 不能退成 1。
        self.run_l2({"nonagent": 75, "agent": 0})
        code, ran, build = self.run_l2({}, "--reuse")
        self.assert_not_run(code, "nonagent")
        self.assertEqual(ran, [])
        build.assert_not_called()

    def test_reuse_without_a_refusal_record_still_has_no_verdict(self):
        code, ran, _ = self.run_l2({}, "--reuse")
        self.assertEqual(code, 1)
        self.assertEqual(ran, [])
        decision = json.loads((self.out / "decision.json").read_text(encoding="utf-8"))
        self.assertNotIn("not_run", decision)

    def test_code_matches_fullpytest_par(self):
        fpp = L2.run_selected.fpp
        self.assertEqual(fpp.EXIT_LOW_DISK, L2.run_selected.EXIT_LOW_DISK)
        self.assertEqual(fpp.EXIT_LOW_DISK, 75)
        # runner 的 0/1/2、分片超时 124、tia 的 3 都有别的含义。
        self.assertNotIn(fpp.EXIT_LOW_DISK, (0, 1, 2, 124, L2.run_selected.EXIT_FULL))


@unittest.skipUnless(sys.platform == "win32", "控制台标志只在 Windows 上有")
class BackgroundLaunchTests(unittest.TestCase):
    def test_background_child_gets_a_hidden_console_of_its_own(self):
        # DETACHED_PROCESS 的子进程没有控制台，它再起的 git 各自新建控制台，偶发以 0xC000013A 退出。
        with tempfile.TemporaryDirectory(prefix="tia694-bg-") as temp, \
                mock.patch.object(L2.subprocess, "Popen") as popen, \
                contextlib.redirect_stdout(io.StringIO()):
            popen.return_value.pid = 4242
            self.assertEqual(L2.detach(["TREE", "--output-dir", temp, "--background"], Path(temp)), 0)
        command = popen.call_args.args[0]
        flags = popen.call_args.kwargs["creationflags"]
        self.assertNotIn("--background", command)
        self.assertTrue(flags & subprocess.CREATE_NO_WINDOW)
        self.assertFalse(flags & subprocess.DETACHED_PROCESS)
        self.assertTrue(flags & subprocess.CREATE_NEW_PROCESS_GROUP)


class AttributionFileTests(unittest.TestCase):
    def test_attribution_file_maps_red_to_ticket(self):
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            path = Path(temp) / "attributed.json"
            path.write_text(json.dumps({RED: "#695"}), encoding="utf-8")
            self.assertEqual(L2.load_attributed(path), {RED: "#695"})
            path.write_text(json.dumps({RED: ""}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "票"):
                L2.load_attributed(path)


class L2CommandTests(unittest.TestCase):
    """validate_model_specs 只在 L1 跑，main 上红了 4 条，L2 全量 reds=0 照样换图（c447c823 的 L1 才发现）。"""

    def test_only_opted_in_suite_commands_run_and_a_red_one_is_a_reason(self):
        rules = {"suites": {
            "static": {"l2": True, "commands": [["python", "-c", "raise SystemExit(3)"]] * 2},
            "browser": {"commands": [["python", "-c", "raise SystemExit(4)"]]},
        }}
        with tempfile.TemporaryDirectory(prefix="tia694-l2-") as temp:
            ran, reasons = L2.l2_commands(Path(temp), Path(temp) / "out", rules)
        self.assertEqual([item["rc"] for item in ran], [3])
        self.assertEqual(len(reasons), 1)
        self.assertIn("rc=3", reasons[0])

    def test_l2_opt_in_keeps_browser_and_portable_suites_out(self):
        suites = L2.run_selected.planner.load_rules()["suites"]
        self.assertEqual({name for name, suite in suites.items() if suite.get("l2")}, {"billing"})


if __name__ == "__main__":
    unittest.main()
