"""docs/adr 的编号是 ADR 的身份：代码和文档按「ADR NNNN」引用，编号重复就指不清是哪条决定（12-11 出现过两个 0031）。"""
import re
import unittest
from collections import defaultdict
from pathlib import Path

ADR_DIR = Path(__file__).resolve().parents[1] / "docs" / "adr"


class AdrNumberingTests(unittest.TestCase):
    def test_adr_numbers_are_unique(self):
        seen = defaultdict(list)
        for path in sorted(ADR_DIR.glob("*.md")):
            match = re.match(r"(\d{4})-", path.name)
            if match:
                seen[match.group(1)].append(path.name)
        self.assertEqual({n: names for n, names in seen.items() if len(names) > 1}, {})


if __name__ == "__main__":
    unittest.main()
