"""#768：共享依赖图留最近 8 份，分支落后 main 几次合入时 L0/L1 改用它基于的那份图，不退成全量。

12-13 #759 只改了 1 个测试文件，分支基于 c447c823、图已前移到 68ef8901，L1 返回 3，两套全量占了排他锁 16 分钟。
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


def _tia768_load_l2_full():
    with mock.patch.object(sys, "path", [str(TIA), str(ROOT / "tools"), *sys.path]):
        spec = importlib.util.spec_from_file_location("tia768_l2_full", TIA / "l2_full.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


L2 = _tia768_load_l2_full()
RS = L2.run_selected
ST = RS.st
NOWHERE = "0" * 40

# (情形, 分支 head, 依次装进共享目录的图的提交, 装完后弄坏的图, 期望选中的图的提交；None 退全量，"raise" 读不出)
# 「current」指 graph.json.gz，其余指 graphs/ 下那份。线性历史上 HEAD~k 是 HEAD~(k+1) 之后、比它新的图之前的分支。
CASES = [
    ("落后 1 次合入", "HEAD~1", ["HEAD~2", "HEAD"], (), "HEAD~2"),
    ("落后 7 次合入：基于的图还在 8 份里", "HEAD~7", ["HEAD~8", *[f"HEAD~{n}" for n in range(6, -1, -1)]], (),
     "HEAD~8"),
    ("落后 8 次合入：基于的图已清掉", "HEAD~8", ["HEAD~9", *[f"HEAD~{n}" for n in range(7, -1, -1)]], (), None),
    ("图损坏：当前图和最新的祖先图坏了，用次新的祖先图", "HEAD~1", ["HEAD~3", "HEAD~2", "HEAD"],
     ("current", "HEAD~2"), "HEAD~3"),
    ("图全坏：交回当前图读不出的异常", "HEAD", ["HEAD"], ("current", "HEAD"), "raise"),
    ("提交前 tree 形式的 head：按 HEAD 找祖先", "HEAD^{tree}", ["HEAD~1", NOWHERE], (), "HEAD~1"),
]


def _rev(spec: str) -> str:
    return spec if spec == NOWHERE else ST.tia_git("rev-parse", spec, check=False).strip()


def _graph_bytes(commit: str) -> bytes:
    data = {"commit": commit, "meta": {"complete": "1", "python": platform.python_version()},
            "paths": [], "functions": [], "tests": {}, "contexts": {}, "not_passed": {}}
    return gzip.compress(json.dumps(data).encode("utf-8"))


class GraphHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tia768-")
        self.dir = Path(self.temp.name)
        self.store = self.dir / "store"
        if len(_rev("HEAD~10")) != 40:
            self.skipTest("历史不足 10 个提交")

    def tearDown(self):
        self.temp.cleanup()

    def install(self, commit: str) -> None:
        source = self.dir / "built.json.gz"
        source.write_bytes(_graph_bytes(commit))
        L2.install_graph(source, self.store)

    def test_ancestor_graph_table(self):
        for name, head_spec, installs, broken, expected in CASES:
            with self.subTest(name), tempfile.TemporaryDirectory(prefix="tia768-store-") as store:
                self.store = Path(store)
                for spec in installs:
                    self.install(_rev(spec))
                for spec in broken:
                    path = self.store / ("graph.json.gz" if spec == "current" else f"graphs/{_rev(spec)}.json.gz")
                    path.write_bytes(b"not gzip at all")
                head = _rev(head_spec)
                if expected == "raise":
                    with self.assertRaises(ST.GRAPH_READ_ERRORS):
                        ST.load_graph(self.store, head)
                    continue
                graph = ST.load_graph(self.store, head)
                staleness = ST.graph_staleness(graph, head)
                if expected is None:
                    self.assertEqual(graph.commit, _rev(installs[-1]))
                    self.assertIn("不在", staleness or "")
                else:
                    self.assertEqual(graph.commit, _rev(expected))
                    self.assertIsNone(staleness)

    def test_history_keeps_the_latest_eight_in_install_order(self):
        commits = [_rev(f"HEAD~{n}") for n in range(10, -1, -1)]
        for commit in [*commits, commits[3]]:
            self.install(commit)
        kept = [path.name.removesuffix(".json.gz") for path in ST.history_graphs(self.store)]
        self.assertEqual(kept, [commits[3], *commits[-1:-8:-1]])
        self.assertEqual(len(kept), ST.GRAPH_HISTORY)
        self.assertEqual(json.loads(gzip.decompress((self.store / "graph.json.gz").read_bytes()))["commit"],
                         commits[3])

    def run_layer(self, layer: str, head: str) -> tuple[int, dict]:
        printed = io.StringIO()
        with mock.patch.object(RS, "common_dir", return_value=self.store), contextlib.redirect_stdout(printed):
            code = RS._run_selected_main(["--layer", layer, "--head", head, "--tree", str(ROOT),
                                          "--out", str(self.dir / f"out-{layer}")])
        return code, json.loads(printed.getvalue().strip().splitlines()[-1])

    def test_run_selected_uses_the_ancestor_graph_instead_of_exiting_full(self):
        # 当前图在 HEAD、分支停在 HEAD~1：当前图不是祖先，改前两层都返回 3。
        self.install(_rev("HEAD~1"))
        self.install(_rev("HEAD"))
        for layer in ("L0", "L1"):
            with self.subTest(layer=layer):
                code, summary = self.run_layer(layer, "HEAD~1")
                self.assertEqual(code, 0, summary)
                self.assertEqual(summary["full"], [])
                self.assertEqual(summary["graph_commit"], _rev("HEAD~1"))


if __name__ == "__main__":
    unittest.main()
