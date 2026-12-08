import json
import subprocess
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


class _CanvasMarkupParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


class GenerationHistoryDrawerUiTests(unittest.TestCase):
    def test_history_drawer_exposes_a_real_region_and_public_controls(self):
        parser = _CanvasMarkupParser()
        parser.feed((ROOT / "static/smart-canvas.html").read_text(encoding="utf-8"))
        by_id = {attrs.get("id"): (tag, attrs) for tag, attrs in parser.elements if attrs.get("id")}
        self.assertEqual(by_id["smartHistoryModal"][0], "div")
        self.assertIn("history-drawer", by_id["smartHistoryModal"][1].get("class", ""))
        self.assertEqual(by_id["smartHistoryModal"][1].get("role"), "region")
        self.assertIn("smartHistoryList", by_id)
        self.assertIn("smartHistoryCollapse", by_id)

    @pytest.mark.xfail(strict=True, raises=AssertionError, reason="#653: 耗时与删除按钮底边相差 2.5px，等待 #603 后复核")
    def test_history_drawer_behavior_is_exercised_by_the_real_browser_runner(self):
        runner = ROOT / "tests/history_drawer_browser.py"
        self.assertTrue(runner.is_file())
        completed = subprocess.run(
            [sys.executable, str(runner)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            # 子 runner 已把 stdout/stderr 固定为 UTF-8；这里也显式用 UTF-8 解码，
            # 避免中文 locale（GBK/cp936）父进程按 locale 解码子进程 UTF-8 输出而崩溃
            # （json.loads(stdout=None) 的根因）。
            encoding="utf-8",
            timeout=90,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        self.assertTrue(json.loads(completed.stdout)["pass"])


if __name__ == "__main__":
    unittest.main()
