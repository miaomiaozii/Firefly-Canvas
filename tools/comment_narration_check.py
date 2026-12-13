"""提交前提醒：新增注释里像「原来是…」「第 N 轮」这样记录改动过程的句子（AGENTS.md「Code comments」）。

只提醒、不拦提交：规则在 300 个提交上回测，宽口径的命中里只有三到四成是真问题，窄口径（本文件）
剩下的命中多数是真问题，但仍有「第 N 轮裁定」这类引用评审结论的写法，要人判断。
用法：comment_narration_check.py [tree]，比较 HEAD 和 tree（默认工作树），输出到 stderr，退出码恒为 0。
"""
import re
import subprocess
import sys

NARRATION = re.compile(
    r"第\s*[0-9一二三四五六七八九十]+\s*(轮|版|次修)|此前(的)?(版本|实现|写法|做法|逻辑)|上一(版|轮修)"
    r"|旧版(本)?(是|会|用)|原来(是|都|用|会|的做法)|以前(是|都|用|会)|\bround\s*\d+\b|现在改(成|为|用)",
    re.I,
)
_JS_COMMENT = re.compile(r"(//|/\*|^\s*\*)\s?(.*)$")
COMMENT_BY_SUFFIX = {
    ".py": re.compile(r"(^|\s)#(?!!)\s?(.*)$"),
    ".js": _JS_COMMENT,
    ".mjs": _JS_COMMENT,
    ".cjs": _JS_COMMENT,
    ".css": re.compile(r"(/\*|^\s*\*)\s?(.*)$"),
    ".sh": re.compile(r"(^|\s)#(?!!)\s?(.*)$"),
}


def narration_in_diff(diff_text):
    """Yield (path, comment) for added comment lines of a -U0 diff that narrate the change history."""
    path = None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
            continue
        if not path or not line.startswith("+"):
            continue
        pattern = COMMENT_BY_SUFFIX.get(path[path.rfind("."):] if "." in path else "")
        match = pattern.search(line[1:]) if pattern else None
        if match and NARRATION.search(match.group(2)):
            yield path, match.group(2).strip()


def report_narration(argv):
    target = argv[1:2] or []
    diff = subprocess.run(["git", "diff", "-U0", "--no-color", "--no-ext-diff", "HEAD", *target],
                          capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    hits = list(narration_in_diff(diff))
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # Git Bash 终端按 UTF-8 显示
    if hits:
        print("pre-commit 提醒（不拦提交）：下面的新增注释像在记录改动过程。注释只写决策和约束，过程写进提交说明：",
              file=sys.stderr)
        for path, comment in hits:
            print(f"  {path}: {comment[:120]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(report_narration(sys.argv))
