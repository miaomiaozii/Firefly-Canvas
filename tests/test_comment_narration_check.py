"""tools/comment_narration_check.py：只看新增的注释行，过程叙述提醒、决策注释放过。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.comment_narration_check import narration_in_diff  # noqa: E402

# 样例里的井号用转义写：否则提交本文件时，提醒脚本会把字符串里的样例当成新增注释。
HASH = "\x23"


def _diff(path, *added):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,0 +1,{len(added)} @@\n" + "".join(
        f"+{line}\n" for line in added)


class CommentNarrationCheckTests(unittest.TestCase):
    def test_flags_history_in_added_comments(self):
        cases = [
            ("tests/native_browser.py", f"    {HASH} 各 worker 原来都从 49152 往上找，会撞端口。"),
            ("static/js/a.js", "  // 第 2 轮修改：改成按 id 查找"),
            ("app/x.py", f"x = 1  {HASH} 此前的实现会漏掉空列表"),
            ("tools/hooks/pre-commit.sh", f"{HASH} 现在改成先跑 L0"),
        ]
        for path, line in cases:
            with self.subTest(path=path):
                self.assertEqual([p for p, _ in narration_in_diff(_diff(path, line))], [path])

    def test_passes_decisions_code_and_removed_lines(self):
        diff = _diff("app/x.py",
                     f"    {HASH} Windows 不能删除仍在读取的临时文件，所以要等校验线程结束（#743）。",
                     f"    round_count = 3  {HASH} 上限来自服务商的并发限制",
                     'label = "原来是这样"')
        diff += "diff --git a/app/y.py b/app/y.py\n--- a/app/y.py\n+++ b/app/y.py\n@@ -1 +0,0 @@\n-" + HASH + " 原来是用 str() 比较\n"
        diff += _diff("docs/notes.md", "原来是这样写的")
        self.assertEqual(list(narration_in_diff(diff)), [])


if __name__ == "__main__":
    unittest.main()
