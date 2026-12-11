"""#694 第 15 轮追加裁定 3：分片权重表改了不回退全量，改由这里用两个真读取方各读一遍仓库里的表。

tools/fullpytest_par.py 按它给全量分片，tools/tia/cost_tiers.py 按它给 L1 分成本档。
表坏了（不是对象、负数、NaN、非数字），全量启动时就拒绝运行。
"""

from __future__ import annotations

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

from tools import fullpytest_par

ROOT = Path(__file__).resolve().parents[1]
TEST_PATH = re.compile(r"tests/(?:[^/]+/)*test_[^/]+\.py")


def _durations694_load_cost_tiers():
    spec = importlib.util.spec_from_file_location("durations694_cost_tiers", ROOT / "tools" / "tia" / "cost_tiers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COST_TIERS = _durations694_load_cost_tiers()


class ShardWeightTableTests(unittest.TestCase):
    def test_full_run_accepts_and_packs_the_repository_table(self):
        weights = fullpytest_par.read_shard_weights(fullpytest_par.DURATIONS)
        self.assertTrue(weights)
        for path in weights:
            self.assertTrue(TEST_PATH.fullmatch(path), path)
        files = sorted(weights)
        bins, load = fullpytest_par.pack(files, fullpytest_par.DEFAULT_SHARDS, weights)
        self.assertEqual(len(bins), fullpytest_par.DEFAULT_SHARDS)
        self.assertEqual(sorted(path for group in bins for path in group), files)
        self.assertTrue(all(load))

    def test_cost_tiers_read_the_same_table(self):
        self.assertEqual(COST_TIERS.DURATIONS.resolve(), fullpytest_par.DURATIONS.resolve())
        table = COST_TIERS.load()
        weights = fullpytest_par.read_shard_weights(fullpytest_par.DURATIONS)
        self.assertEqual(table, {path: float(weight) for path, weight in weights.items()})
        self.assertNotIn(COST_TIERS.UNKNOWN, set(COST_TIERS.tiers(table, table).values()))

    def test_bad_weights_are_refused(self):
        with tempfile.TemporaryDirectory(prefix="durations694-") as temp:
            path = Path(temp) / "durations.json"
            for text in ("[]", '{"tests/test_a.py": -1}', '{"tests/test_a.py": NaN}', '{"tests/test_a.py": "1"}',
                         '{"tests/test_a.py": true}', "{"):
                with self.subTest(text=text):
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        fullpytest_par.read_shard_weights(path)


if __name__ == "__main__":
    unittest.main()
