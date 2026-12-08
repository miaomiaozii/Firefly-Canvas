from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
SCRIPT = (ROOT / "static" / "js" / "smart-canvas.js").read_text(encoding="utf-8")
STYLES = (ROOT / "static" / "css" / "smart-canvas.css").read_text(encoding="utf-8")
MEDIA_HISTORY = (ROOT / "static" / "js" / "canvas-media-history.js").read_text(encoding="utf-8")
FRONTEND = "\n".join(
    path.read_text(encoding="utf-8")
    for path in [
        *sorted((ROOT / "static").glob("*.html")),
        *sorted((ROOT / "static" / "js").rglob("*.js")),
        *sorted((ROOT / "static" / "css").glob("*.css")),
    ]
)


def kebab(key: str) -> str:
    """DOM 契约名：`dataset.fooBar` 读取对应的属性是 `data-foo-bar`。"""
    return "data-" + re.sub(r"([a-z0-9])([A-Z])", lambda match: f"{match.group(1)}-{match.group(2).lower()}", key)



class UiIntegrityContractTests(unittest.TestCase):
    def test_shortcut_panel_does_not_translate_the_canvas_world(self):
        shortcut_rule = re.search(
            r"@media \(min-width:901px\)\s*\{\s*\.shell\.shortcut-panel-open \.world\s*\{(?P<body>.*?)\}\s*\}",
            STYLES,
            re.S,
        )
        self.assertIsNotNone(shortcut_rule)
        self.assertNotIn("translate:", shortcut_rule.group("body"))
        self.assertIn("pointer-events:none", shortcut_rule.group("body").replace(" ", ""))

    def test_static_icon_only_close_controls_have_accessible_names_and_tooltips(self):
        for control_id in (
            "composerExpandBtn",
            "composerFlowBtn",
            "promptPresetClose",
            "promptTemplateClose",
            "assetCloseBtn",
        ):
            tag = re.search(rf'<button\b[^>]*\bid="{control_id}"[^>]*>', HTML)
            self.assertIsNotNone(tag, control_id)
            self.assertRegex(tag.group(0), r'\btitle="[^"]+"')
            self.assertRegex(tag.group(0), r'\baria-label="[^"]+"')

        for onclick in ("closeSmartCanvasLog()", "closeSmartCanvasShortcuts()"):
            tag = re.search(rf'<button\b[^>]*\bonclick="{re.escape(onclick)}"[^>]*>', HTML)
            self.assertIsNotNone(tag, onclick)
            self.assertRegex(tag.group(0), r'\btitle="[^"]+"')
            self.assertRegex(tag.group(0), r'\baria-label="[^"]+"')

    def test_create_menu_clamps_with_its_rendered_size(self):
        function = re.search(
            r"function openCreateMenu\(event, options=\{\}\)\{(?P<body>.*?)\n\}",
            SCRIPT,
            re.S,
        )
        self.assertIsNotNone(function)
        body = function.group("body")
        self.assertIn("createMenu.getBoundingClientRect()", body)
        self.assertNotIn("const h = 218", body)
        self.assertLess(body.index("createMenu.classList.add('open')"), body.index("createMenu.getBoundingClientRect()"))

    def test_smallest_supported_desktop_keeps_selection_actions_reachable(self):
        toolbar = (ROOT / "static" / "js" / "canvas-image-toolbar.js").read_text(encoding="utf-8")
        toolbar_styles = (ROOT / "static" / "css" / "canvas-image-toolbar.css").read_text(encoding="utf-8")

        # #514: both toolbars need accessible names when their narrow layout hides
        # visible labels. Image actions outside the compact bar remain in More.
        self.assertIn("@media (max-width: 1100px){\n    .smart-node-floating-menu", STYLES)
        self.assertRegex(
            SCRIPT,
            r'<button\b[^>]*\bdata-smart-group-action="[^"]+"'
            r'[^>]*\baria-label="\$\{escapeAttr\(action\.label\)\}"',
        )
        self.assertRegex(
            toolbar_styles,
            r"@media \(max-width:1100px\)\s*\{\s*"
            r"\.ff-image-toolbar__bar \.ff-image-toolbar__label\s*\{\s*display:none;\s*\}\s*"
            r"\.ff-image-toolbar__bar \.ff-image-toolbar__button\s*\{\s*width:36px;\s*padding:0;",
        )
        self.assertRegex(
            toolbar,
            r'<button\b[^>]*\bdata-image-toolbar-control="\$\{control\}"'
            r'[^>]*\baria-label="\$\{escape\(label\)\}"',
        )
        for marker in (
            "const actionButton = (action, stop, withStatus = false) => button({",
            "label:[action.label,",
            "${actionButton(action, barStop)}",
            "const items = all.filter(action => inGroup(action, group));",
            "${actionButton(action, moreStop, true)}",
            "const more = panel('more', t('more'), `${moreSections}",
            "${trigger('more', t('more'),",
            "${more}${flip}</div>",
        ):
            self.assertIn(marker, toolbar)

    def test_selection_menu_is_hidden_from_keyboard_and_clamped_to_the_viewport(self):
        # 字符串快照断言：钉的是浮动工具排的可见性/定位契约（选择器与函数名）而非实现细节，
        # 重构改名时需同步更新本测试（#93）。
        self.assertRegex(
            STYLES,
            r"\.smart-node-floating-menu\s*\{[^}]*visibility:hidden",
        )
        self.assertRegex(
            STYLES,
            r"\.image-node\.selected:not\(\.multi\) \.smart-node-floating-menu\s*\{[^}]*visibility:visible",
        )
        self.assertIn("function positionSmartNodeFloatingMenus()", SCRIPT)
        self.assertIn("function scheduleSmartNodeFloatingMenuPosition()", SCRIPT)
        self.assertIn("scheduleSmartNodeFloatingMenuPosition();", SCRIPT)

    def test_key_overlay_close_controls_use_compact_geometry(self):
        self.assertIn(
            ".smart-settings-head .preview-icon-btn,\n.shortcut-head .preview-icon-btn { border-radius:var(--radius-utility); }",
            STYLES,
        )

    def test_runtime_icon_only_controls_mirror_tooltip_and_accessible_name(self):
        self.assertIn("function syncIconButtonAccessibility(root=document)", SCRIPT)
        self.assertIn("if(button.textContent.trim()) return;", SCRIPT)
        self.assertIn("button.setAttribute('aria-label', title);", SCRIPT)
        self.assertIn("button.title = accessibleName;", SCRIPT)
        self.assertIn("composerExpandBtn.setAttribute('aria-label', composerExpandBtn.title);", SCRIPT)
        self.assertIn("composerFlowBtn.setAttribute('aria-label', composerFlowBtn.title);", SCRIPT)
        self.assertRegex(
            SCRIPT,
            r"function refreshIcons\(root=document\)\{[^}]*syncIconButtonAccessibility\(root\)",
        )


    def test_generation_runner_dataset_reads_match_frontend_attributes(self):
        # 生成旅程读取的 dataset 名必须和实际前端属性一起演进（#177、#182）。
        frontend = HTML + "\n" + "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((ROOT / "static" / "js").rglob("*.js"))
        )
        runners = [
            ROOT / "tests" / "generation_lifecycle_browser.py",
        ]
        # #177：同一类脱钩已经反复四次（#170 路径字面量、#168 dataset、
        # f51d185 裸 nodes 引用、#182 生成旅程 dataset）。逐个点名补太慢，
        # 这里把扫描面扩到 tests 下所有浏览器 runner，新增 runner 自动进入契约。
        runners += sorted(
            path for path in (ROOT / "tests").glob("*browser*.py")
            if path not in runners and path.name != "test_ui_integrity_contract.py"
        )
        missing: list[str] = []
        reads = 0
        for runner in runners:
            for key in sorted(set(re.findall(r"\bdataset\.([A-Za-z0-9_]+)", runner.read_text(encoding="utf-8")))):
                reads += 1
                attribute = kebab(key)
                if attribute in frontend or f".dataset.{key}" in frontend:
                    continue
                missing.append(f"{runner.name}: dataset.{key} -> {attribute}")
        self.assertTrue(reads)
        self.assertEqual([], missing)

    def test_detail_lightbox_dataset_reads_match_emitted_attributes(self):
        # #168：同一个改名脱钩也打在产品代码里。0b1e249（#137 log→history）把详情灯箱
        # 三个按钮组的 dataset 读取改成 `dataset.smartHistoryDetail*`，但模板发出的属性
        # 仍是 `data-smart-log-detail-*`（`git show 0b1e249` 可见只改了读取一侧）。
        # 结果 `action` 恒为 undefined：灯箱里的缩放（含 reset）、上下一个输出、
        # 模式按钮全部失效，ui-integrity-evidence 的“点 reset 后缩放复位”永远超时。
        reads = set(re.findall(r"\bdataset\.(smart(?:History|Log)Detail[A-Za-z0-9]*)", MEDIA_HISTORY))
        self.assertTrue(reads)
        missing = []
        for key in sorted(reads):
            attribute = kebab(key)
            if attribute in FRONTEND:
                continue
            missing.append(f"dataset.{key} -> {attribute}")
        self.assertEqual([], missing)


if __name__ == "__main__":
    unittest.main()
