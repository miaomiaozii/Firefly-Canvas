import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tools.quality_gate import trusted_node_executable

ROOT = Path(__file__).resolve().parents[1]
SMART = (ROOT / "static" / "js" / "smart-canvas.js").read_text(encoding="utf-8")

# 注意：条件内正则只追到第一个 ")"，imeComposing(event) 的尾括号会落在 cond 外，
# 所以守卫形式匹配用前缀（"imeComposing("）而不是带尾括号的全串。
GUARD_FORMS = ("imeComposing(", "!event.isComposing && event.keyCode !== 229")
ENTER_LINE = re.compile(r"^.*event\.key === 'Enter'.*$", re.M)
# #409 (17f57fecfa68): the input's reference menu returns before handling
# any key, so Enter in this callback does not need a second IME check.
REFERENCE_MENU_GUARD = re.compile(
    r"^        input\.addEventListener\('keydown', event => \{\n"
    r"            if \(event\.isComposing \|\| event\.keyCode === 229 \|\| state\.composing \|\| !refs\.menu\) return;\n"
    r"(?P<body>(?:^ {12}[^\n]*\n|^\n)*)^        \}, true\);",
    re.M,
)


class ImeMarkdownContractTests(unittest.TestCase):
    def test_ime_helper_defined(self):
        self.assertRegex(
            SMART,
            r"function imeComposing\(event\)\{ return Boolean\(event && \(event\.isComposing \|\| event\.keyCode === 229\)\); \}",
        )

    def test_no_unguarded_text_enter_handlers(self):
        # 逐行检查（多行嵌套括号用正则截条件体会漏判，行级包含最稳）：
        # 含 event.key === 'Enter' 的行必须带守卫；按钮/列表「Enter 或空格 activate」
        # 语义（同行含 "' '"）不属于文本输入，放行。
        unguarded = []
        for index, line in enumerate(SMART.splitlines(), start=1):
            if "event.key === 'Enter'" not in line:
                continue
            if "' '" in line:
                continue
            if any(form in line for form in GUARD_FORMS):
                continue
            unguarded.append(index)
        self.assertEqual(unguarded, [])

    def test_other_files_enter_guarded(self):
        for name in ("canvas-agent-tui.js", "canvas-image-editor.js", "canvas-media-history.js"):
            text = (ROOT / "static" / "js" / name).read_text(encoding="utf-8")
            early_guard = REFERENCE_MENU_GUARD.search(text) if name == "canvas-agent-tui.js" else None
            enter_lines = [match for match in ENTER_LINE.finditer(text) if "addEventListener" not in match[0]]
            self.assertTrue(enter_lines, f"no Enter handlers found in {name}")
            for match in enter_lines:
                inline_guarded = any(form in match[0] for form in GUARD_FORMS)
                early_guarded = early_guard and early_guard.start("body") <= match.start() < early_guard.end("body")
                self.assertTrue(
                    inline_guarded or early_guarded,
                    f"{name}: unguarded Enter line: {match[0].strip()[:80]}",
                )

    def test_markdown_fences_preserve_code_newlines_even_before_closing(self):
        # #252: an incomplete streaming fence must stay code, not become a paragraph.
        script = r"""
const assert = require('node:assert/strict');
(async () => {
    const {createCanvasContext, loadModules, globalFunction} = await import('./tests/canvas_module_units/harness.mjs');
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['canvas-node-types.js', 'canvas-state.js', 'canvas-core.js',
                      'canvas-agent-navigation.js', 'canvas-agent-tui.js']);
    const render = globalFunction(ctx, 'renderMarkdown');
    const fence = '`'.repeat(3);
    const start = `first prose\nsecond prose\n${fence}js\n<tag>\n**literal**`;
    for (const [input, suffix] of [[start, ''], [`${start}\n${fence}\nafter`, '<p>after</p>']]) {
        const html = render(input);
        assert.ok(html.startsWith('<p>first prose<br>second prose</p>'), html);
        assert.ok(html.endsWith(`<pre class="agent-md-code-block" data-lang="js"><code>&lt;tag&gt;\n**literal**</code></pre></div>${suffix}`), html);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        node = trusted_node_executable()
        if not Path(node).is_file():
            node = shutil.which("node") or node
        completed = subprocess.run(
            [node, "-e", script], cwd=ROOT, capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)


if __name__ == "__main__":
    unittest.main()
