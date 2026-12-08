import re
import unittest
from pathlib import Path

from tests.test_studio_color_guard import colors

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "static" / "css" / "project-list.css"
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}", re.S)
DECLARATION = re.compile(r"(?:^|;)\s*([a-zA-Z-]+)\s*:\s*([^;]+)", re.S)
RING_PROPERTIES = ("box-shadow", "outline")


def rules(css: str):
    # 注释里可能带花括号，先剥掉再切规则。
    return RULE.findall(re.sub(r"/\*.*?\*/", " ", css, flags=re.S))


def ring_values(body: str):
    return [
        value.strip()
        for name, value in DECLARATION.findall(body)
        if name in RING_PROPERTIES
    ]


class ProjectListLogo644Tests(unittest.TestCase):
    """#644：深色主题下首页 logo 必须有一圈描边，且描边只能用设计 token。

    只钉「规则存在」和「不引入颜色字面量」，不钉具体色值与宽度——
    那些由 design token 决定，写死会挡住以后换 token。
    """

    def setUp(self):
        parsed = rules(CSS.read_text(encoding="utf-8"))
        self.dark = [
            (selector, body)
            for selector, body in parsed
            if "studio-theme-dark" in selector and "project-brand-logo" in selector
        ]
        self.light = [
            (selector, body)
            for selector, body in parsed
            if "project-brand-logo" in selector and "studio-theme-dark" not in selector
        ]

    def test_dark_theme_logo_has_a_ring_rule(self):
        self.assertTrue(self.dark, "缺少 html.studio-theme-dark .project-brand-logo 规则")
        rings = [value for _, body in self.dark for value in ring_values(body)]
        self.assertTrue(rings, "深色主题下的 logo 没有描边声明")

    def test_dark_theme_logo_ring_is_drawn(self):
        rings = [value for _, body in self.dark for value in ring_values(body)]
        self.assertTrue(rings)
        for value in rings:
            with self.subTest(value=value):
                self.assertRegex(value, r"var\(--")
                self.assertNotIn(value.lower(), ("none", "0", "0px"))

    def test_dark_theme_logo_ring_uses_only_tokens(self):
        rings = [value for _, body in self.dark for value in ring_values(body)]
        self.assertTrue(rings)
        for value in rings:
            with self.subTest(value=value):
                self.assertEqual(
                    dict(colors(value)),
                    {},
                    "描边里出现了颜色字面量，只能用 var() / color-mix()",
                )

    def test_light_theme_logo_has_no_ring_rule(self):
        self.assertTrue(self.light, "缺少 .project-brand-logo 基础规则")
        for selector, body in self.light:
            with self.subTest(selector=" ".join(selector.split())):
                self.assertEqual(ring_values(body), [], "浅色主题的 logo 不应带描边")


if __name__ == "__main__":
    unittest.main()
