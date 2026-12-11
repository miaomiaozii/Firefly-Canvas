from __future__ import annotations

import re
import unittest
from pathlib import Path


from tests.canvas_frontend_sources import canvas_source

ROOT = Path(__file__).resolve().parents[1]
CANVAS_HTML = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
SCRIPT = canvas_source()
I18N = (ROOT / "static" / "js" / "i18n" / "smart-canvas.js").read_text(encoding="utf-8")
CANVAS_CSS = (ROOT / "static" / "css" / "smart-canvas.css").read_text(encoding="utf-8")
SETTINGS_HTML = (ROOT / "static" / "global-settings.html").read_text(encoding="utf-8")
SETTINGS_CSS = (ROOT / "static" / "css" / "global-settings.css").read_text(encoding="utf-8")


class CreativeHistoryExperienceTests(unittest.TestCase):
    def test_history_drawer_is_fixed_and_image_first(self):
        self.assertNotIn("data-history-resize-handle", CANVAS_HTML)
        self.assertNotIn("beginSmartHistoryDrawerResize", SCRIPT)
        self.assertNotIn("--history-drawer-height", CANVAS_CSS)
        self.assertIn("/* Creative history: fixed, image-first rail. */", CANVAS_CSS)
        self.assertRegex(CANVAS_CSS, r"--history-rail-expanded:\s*min\(372px, calc\(100dvh - 32px\)\);")
        # #656：浮动面板的让位（#638）读的是这个变量，面板高度不能再被后面的规则单独覆盖。
        heights = re.findall(r"^[ \t]*\.log-modal\s*\{[^}]*?\bheight:\s*([^;}]+)", CANVAS_CSS, re.M)
        self.assertEqual(heights[-1].strip(), "var(--history-rail-expanded)")
        self.assertRegex(CANVAS_CSS, r"\.log-thumb-square\s*\{[^}]*height:168px")

    def test_history_drawer_fades_without_transforming_its_hit_targets(self):
        css = re.sub(r"/\*.*?\*/", "", CANVAS_CSS, flags=re.S)
        rules = [
            (selector.strip(), body)
            for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
            for selector in selectors.split(",")
            if re.search(r"\.log-panel(?:[.:#][\w-]+)*\s*$", selector)
        ]
        self.assertTrue(rules, "the history panel must have CSS rules")
        movement = re.compile(
            r"(?:^|;)\s*(?:-webkit-)?(?:transform\s*:|"
            r"transition(?:-property)?\s*:[^;]*(?<![\w-])(?:-webkit-)?transform(?![\w-]))",
            re.I,
        )
        self.assertEqual(
            [(selector, match.group().strip("; ")) for selector, body in rules for match in movement.finditer(body)],
            [],
            "#736: moving the interactive history panel can send a Trash click to the list",
        )

    def test_history_card_has_one_image_overlay_action(self):
        self.assertIn('class="log-media-download-original"', SCRIPT)
        self.assertNotIn('class="log-media-delete-original"', SCRIPT)
        final_thumbnail_rules = CANVAS_CSS[CANVAS_CSS.rfind(".log-thumb-square .log-media-card,"):]
        self.assertIn("aspect-ratio:auto", final_thumbnail_rules)
        self.assertIn("object-fit:cover", final_thumbnail_rules)
        self.assertIn('class="log-output-gallery"', SCRIPT)
        self.assertIn("const outputCardRows = outputs.map(item =>", SCRIPT)
        self.assertIn("return logs.flatMap(log => {", SCRIPT)
        self.assertIn("return retrieval.slots(group, outputs).map((row, index) => ({...log, _retrievalRow:row, _retrievalFirst:index === 0}));", SCRIPT)
        self.assertIn("const retrievalRow = log._retrievalRow;", SCRIPT)
        self.assertIn("retrievalRow.output && item.outputIndex === retrievalRow.output.outputIndex", SCRIPT)
        self.assertIn("const outputCards = outputCardRows.join('');", SCRIPT)
        self.assertIn("retrieval.slotHtml(retrievalGroup,item)", SCRIPT)
        # Both identities are required to address one output within a multi-output log.
        self.assertIn("const selectedIndex = (() => {", SCRIPT)
        self.assertIn("canvasState.smartHistorySelectedImage?.historyId === historyId && canvasState.smartHistorySelectedImage?.outputId", SCRIPT)
        self.assertRegex(
            CANVAS_CSS,
            r"\.log-output-gallery \.log-media-card\s*\{[^}]*flex:0 0 100%[^}]*aspect-ratio:auto",
        )
        self.assertNotIn("--log-media-width", SCRIPT)

    def test_history_restore_refreshes_the_real_undo_redo_controls(self):
        self.assertNotIn("updateUndoRedoButtons", SCRIPT)
        restore = re.search(r"async function restoreSmartProjectOriginal\([^)]*\)\{(?P<body>.*?)\n\}", SCRIPT, re.S)
        self.assertIsNotNone(restore)
        # #427 (215f68d691ca): the current canvas refreshes both controls via
        # the token cleanup helper, including when no matching token is left.
        self.assertRegex(
            restore.group("body"),
            r"await restoreSmartProjectOriginalUndo\(\{projectOriginalDelete:token\}\);\s*"
            r"if\(projectId !== smartProjectId\(\) \|\| canvas\?\.id !== activeCanvasId\) return;\s*"
            r"removeProjectOriginalUndoTokens\(normalizedAssetId, token\.deletionId, projectId\);",
        )
        cleanup = re.search(r"^function removeProjectOriginalUndoTokens\([^)]*\)\{(?P<body>.*?)^\}", SCRIPT, re.M | re.S)
        self.assertIsNotNone(cleanup)
        self.assertIn("\n    syncUndoRedoButtons();\n", cleanup.group("body"))
        sync = re.search(r"^function syncUndoRedoButtons\(\)\{(?P<body>.*?)^\}", SCRIPT, re.M | re.S)
        self.assertIsNotNone(sync)
        # #612 labels both buttons with their top snapshot; an empty stack still disables its button.
        self.assertIn("[[smartUndoButton, undoStack, 'undo'], [smartRedoButton, redoStack, 'redo']]", sync.group("body"))
        self.assertIn("const snapshot = stack[stack.length - 1];", sync.group("body"))
        self.assertIn("button.disabled = !snapshot;", sync.group("body"))

    def test_history_heading_and_prompt_are_two_pixels_larger(self):
        self.assertRegex(CANVAS_CSS, r"\.log-title\s*\{[^}]*font-size:16px[^}]*color:var\(--designer-accent-strong\)")
        self.assertRegex(CANVAS_CSS, r"\.log-prompt-preview\s*\{[^}]*font-size:13px")

    def test_history_prompt_summary_is_one_line(self):
        # 用户 2026-12-08 裁定（#656）：提示词摘要一行加省略号，不再是 4 行加渐隐。
        rules = re.findall(r"^[ \t]*\.log-prompt-text\s*\{([^}]*)\}", CANVAS_CSS, re.M)
        self.assertIn("white-space:nowrap", rules[-1])
        self.assertIn("text-overflow:ellipsis", rules[-1])
        self.assertNotIn("max-height", rules[-1])
        self.assertNotIn(".log-prompt-text::after", CANVAS_CSS)

    def test_history_cards_fill_the_rail_and_the_thumbnail_gives_way(self):
        # #659 / #697：卡片拉满列表内容区（不自带固定高度），内容多时让位的是缩略图、文字区和按钮行不动：
        # 缩略图收缩权重至少是文字区的 100 倍（文字区的收缩量不到 1px），且不放大、有下限。
        list_rule = [rule for rule in re.findall(r"^\.log-list\s*\{([^}]*)\}", CANVAS_CSS, re.M) if "padding:" in rule][-1]
        self.assertIn("align-items:stretch", list_rule)
        self.assertIn("padding:8px;", list_rule)
        card = re.findall(r"^\.log-item,\n\.log-item\.failed\s*\{([^}]*)\}", CANVAS_CSS, re.M)[-1]
        self.assertIn("height:auto", card)
        self.assertIn("min-height:0", card)
        thumb = re.findall(r"^\.theme-dark \.log-item\.failed \.log-thumb-square\s*\{([^}]*)\}", CANVAS_CSS, re.M)[-1]
        main = [rule for rule in re.findall(r"^\.log-main\s*\{([^}]*)\}", CANVAS_CSS, re.M) if "flex:" in rule][-1]

        def flex(rule):
            return [int(n) for n in re.search(r"flex:\s*(\d+)\s+(\d+)\s", rule).groups()]

        self.assertEqual(flex(thumb)[0], 0)
        self.assertGreaterEqual(flex(thumb)[1], 100 * flex(main)[1])
        self.assertIn("min-height:48px", thumb)

    def test_prompt_surfaces_are_opaque_and_decorative_english_is_gone(self):
        self.assertRegex(CANVAS_CSS, r"\.composer-card\s*\{[^}]*background:var\(--panel\)[^}]*backdrop-filter:none")
        self.assertRegex(CANVAS_CSS, r"\.prompt-input\s*\{[^}]*background:var\(--soft\)")
        self.assertRegex(CANVAS_CSS, r"\.composer\.prompt-flow \.prompt-input\s*\{[^}]*background:var\(--soft\)")
        self.assertRegex(CANVAS_CSS, r"\.prompt-node-text\s*\{[^}]*background:var\(--card\)")
        self.assertRegex(
            CANVAS_CSS,
            r"\.image-node\.prompt-smart-node\.prompt-node-flow \.prompt-node-text\s*\{[^}]*background:var\(--soft\)",
        )
        self.assertNotIn('content:"SPACE TO CREATE"', CANVAS_CSS)
        self.assertNotIn('content:"WORKSPACE / "', CANVAS_CSS)
        self.assertNotIn('class="smart-log-detail-kicker"', SCRIPT)
        self.assertIn('"smart.promptFlowEscape": { zh: "退出后不会触发生成"', I18N)
        self.assertIn('"smart.longContentHint": { zh: "只读视图 · 按退出键关闭"', I18N)
        self.assertRegex(CANVAS_CSS, r"\.smart-log-detail-head h2\s*\{[^}]*color:var\(--designer-accent-strong\)")

    def test_canvas_assets_use_the_current_ui_cache_version(self):
        # Both CSS and JS must carry a cache-busting ?v= parameter so browsers
        # fetch fresh assets after updates. The exact value is intentionally
        # version-independent: tools/restart-firefly.ps1 (Bump-AssetVersions)
        # rewrites it on every restart, so pinning a literal value here would
        # break on every dev restart. We only assert the parameter exists and
        # that css/js share the same version (Bump-AssetVersions sets both).
        css_match = re.search(r'smart-canvas\.css\?v=([A-Za-z0-9._-]+)', CANVAS_HTML)
        js_match = re.search(r'smart-canvas\.js\?v=([A-Za-z0-9._-]+)', CANVAS_HTML)
        self.assertIsNotNone(css_match, 'smart-canvas.css must have a ?v= cache-buster')
        self.assertIsNotNone(js_match, 'smart-canvas.js must have a ?v= cache-buster')
        self.assertEqual(
            css_match.group(1), js_match.group(1),
            'css and js cache-buster versions must match (Bump-AssetVersions sets both)',
        )

    def test_multi_output_history_has_discoverable_previews_and_detail_switching(self):
        self.assertIn('class="log-output-preview-list"', SCRIPT)
        self.assertIn('data-history-output-preview="${item.outputIndex}"', SCRIPT)
        self.assertIn("smartHistoryModal?.querySelectorAll('.log-output-preview.is-selected')", SCRIPT)
        self.assertIn('class="smart-log-detail-output-strip"', SCRIPT)
        self.assertIn('class="smart-log-detail-output"', SCRIPT)
        self.assertIn("function selectSmartHistoryDetailOutput(outputIndex, {focus=false}={})", SCRIPT)
        self.assertIn("switchSmartHistoryDetailOutput(1)", SCRIPT)
        self.assertIn("switchSmartHistoryDetailOutput(-1)", SCRIPT)
        self.assertRegex(CANVAS_CSS, r"\.log-output-preview-list\s*\{[^}]*display:grid")
        self.assertRegex(CANVAS_CSS, r"\.smart-log-detail-output-strip\s*\{[^}]*display:grid")

    def test_eight_output_switchers_are_left_aligned_unobscured_and_scrollbar_free(self):
        self.assertIn("--log-output-columns:${previewColumns}", SCRIPT)
        self.assertIn("--log-output-rows:${previewRows}", SCRIPT)
        self.assertIn("--log-output-track-height:${previewTrackHeight}px", SCRIPT)
        self.assertIn("const previewColumns = previewCount", SCRIPT)
        self.assertIn("const previewRows = 1", SCRIPT)
        self.assertIn("const previewTrackHeight = 25", SCRIPT)
        self.assertNotIn("--log-output-track-width", SCRIPT)
        self.assertNotRegex(
            CANVAS_CSS,
            r"\.log-thumb-square:has\(\.log-output-preview-list\)\s*\{[^}]*padding-bottom:[^;}]+",
        )
        preview_rules = re.search(r"\.log-output-preview-list\s*\{(?P<body>.*?)\}", CANVAS_CSS, re.S)
        self.assertIsNotNone(preview_rules)
        preview_body = preview_rules.group("body")
        for declaration in (
            "position:absolute",
            "left:5px",
            "right:5px",
            "bottom:5px",
            "z-index:4",
            "grid-template-columns:repeat(var(--log-output-columns, 4), 30px)",
            "grid-auto-flow:column",
            "grid-auto-rows:25px",
            "gap:3px",
            "padding:0",
            "overflow-x:auto",
            "overflow-y:hidden",
            "touch-action:pan-x",
            "border:0",
            "border-radius:0",
            "background:transparent",
            "box-shadow:none",
        ):
            self.assertIn(declaration, preview_body)
        self.assertNotIn("overflow:visible", preview_body)
        self.assertNotIn("left:50%", preview_body)
        self.assertNotIn("translateX(-50%)", preview_body)
        detail_rules = re.search(r"\.smart-log-detail-output-strip\s*\{(?P<body>.*?)\}", CANVAS_CSS, re.S)
        self.assertIsNotNone(detail_rules)
        detail_body = detail_rules.group("body")
        for declaration in (
            "gap:7px",
            "padding:0",
            "overflow:visible",
            "border:0",
            "border-radius:0",
            "background:transparent",
            "box-shadow:none",
        ):
            self.assertIn(declaration, detail_body)

    def test_multi_output_delete_targets_only_the_selected_original_and_reconciles_ui(self):
        self.assertIn("const destructiveRecordDelete = !(log.deletedOutputTombstones || []).length || outputs.length > 0", SCRIPT)
        self.assertIn("destructiveRecordDelete ? `<button", SCRIPT)
        self.assertIn("function reconcileSmartOriginalDeletionUi(", SCRIPT)
        self.assertIn("reconcileSmartOriginalDeletionUi(historyId, outputId, deletionUiState);", SCRIPT)
        self.assertIn("data-history-delete-original", SCRIPT)
        self.assertIn('class="smart-log-detail-delete-original"', SCRIPT)
        self.assertIn("deleteOriginal.dataset.assetId = String(item.asset_id || '')", SCRIPT)
        self.assertIn("data-history-delete=\"media\"", SCRIPT)

    def test_output_occurrence_identity_drives_delete_restore_and_ui_reconciliation(self):
        self.assertIn("outputId:String(item.output_id || '')", SCRIPT)
        self.assertIn('data-output-id="${escapeAttr(item.output_id || \'\')}"', SCRIPT)
        self.assertIn("history_id:historyId", SCRIPT)
        self.assertIn("output_id:outputId", SCRIPT)
        self.assertIn("deletion_id:snapshot.projectOriginalDelete.deletionId", SCRIPT)
        delete = re.search(r"^async function deleteSmartProjectOriginal\([^)]*\)\{(?P<body>.*?)^\}", SCRIPT, re.M | re.S)
        self.assertIsNotNone(delete)
        body = delete.group("body")
        self.assertIn("const deletionId = String(data.deleted?.deletion_id || '')", body)
        # #392 (611bf55acf02): the optional local edit delta augments the same
        # occurrence token; it must not replace any of the five identity fields.
        self.assertRegex(
            body,
            r"const undoSnapshot = \{projectOriginalDelete:\{assetId, outputId, deletionId, historyId, projectId,\s*"
            r"\.\.\.\(options\.localActionDelta \? \{localActionDelta:options\.localActionDelta\} : \{\}\)\}\};",
        )
        self.assertIn("pushUndo(undoSnapshot);", body)
        self.assertIn("historySelectedOutputId:String(historyOutput?.output_id || '')", SCRIPT)
        self.assertIn("detailSelectedOutputId:String(detailOutput?.output_id || '')", SCRIPT)
        self.assertIn("canvasSelectedOutputId:String(selectedCanvasItem?.output_id || '')", SCRIPT)
        self.assertNotIn("logOutputs.findIndex(output => String(output.asset_id || '')", SCRIPT)

    def test_original_delete_and_restore_wait_for_the_authoritative_revision(self):
        self.assertIn("async function settleProjectCanvasBeforeOriginalMutation()", SCRIPT)
        self.assertGreaterEqual(
            SCRIPT.count("await settleProjectCanvasBeforeOriginalMutation()"),
            2,
        )
        settle = re.search(
            r"async function settleProjectCanvasBeforeOriginalMutation\(\)\{(?P<body>.*?)\n\}",
            SCRIPT,
            re.S,
        )
        self.assertIsNotNone(settle)
        self.assertIn("while(canvasSyncInFlight)", settle.group("body"))
        self.assertIn("saveProjectCanvasUntilSettled", settle.group("body"))

    def test_generation_detail_contains_metadata_and_sharing_actions(self):
        self.assertRegex(SCRIPT, r"function openSmartHistoryDetail\(\{[^}]*\burl\b[^}]*\bhistoryId\b[^}]*\boutputIndex\b")
        for selector in (
            "smart-log-detail-frame",
            "smart-log-detail-zoom-tools",
            "smart-log-detail-output-strip",
            "smart-log-detail-model",
            "smart-log-detail-time",
            "smart-log-detail-filename",
            "smart-log-detail-prompt",
            "smart-log-detail-download",
            "smart-log-detail-copy-2k",
        ):
            self.assertIn(selector, SCRIPT)
        self.assertIn("function copySmartHistoryImage2k(item)", SCRIPT)
        self.assertIn("new ClipboardItem({'image/png':blob})", SCRIPT)
        self.assertIn("navigator.clipboard.write", SCRIPT)
        self.assertIn("function zoomPanAroundPoint(", SCRIPT)
        self.assertIn("function setupSmartHistoryDetailInteractions(box)", SCRIPT)
        self.assertIn("2048", SCRIPT)
        self.assertRegex(CANVAS_CSS, r"\.smart-log-detail\s*\{[^}]*width:min\(1600px, calc\(100vw - 40px\)\)[^}]*height:min\(920px, calc\(100dvh - 40px\)\)")

    def test_generation_detail_escape_does_not_close_history(self):
        self.assertIn("document.querySelector('#smartHistoryLightbox.open')", SCRIPT)
        self.assertIn("Generation history is persistent workspace chrome", SCRIPT)
        self.assertNotIn(
            "closeSmartHistoryLightbox(); closeAllSmartPopovers(); closeCreateMenu(); closeSmartCanvasLog();",
            SCRIPT,
        )

    def test_focus_mode_centers_context_above_the_original_editor(self):
        self.assertIn('id="promptFlowContext"', CANVAS_HTML)
        self.assertIn("function recentPromptFlowImages(limit=2)", SCRIPT)
        self.assertIn("function renderPromptFlowContext(node)", SCRIPT)
        self.assertIn("function promptFlowReferenceImagesFor(node)", SCRIPT)
        self.assertIn("renderPromptFlowContext(node);", SCRIPT)
        self.assertRegex(CANVAS_CSS, r"\.composer\.prompt-flow\s*\{[^}]*max-width:1320px")
        self.assertRegex(CANVAS_CSS, r"\.prompt-flow-context-image img\s*\{[^}]*object-fit:contain")
        self.assertRegex(
            CANVAS_CSS,
            r"\.prompt-flow-context-image\s*\{[^}]*max-width:none[^}]*min-width:0[^}]*aspect-ratio:var\(--prompt-flow-media-ratio, 1\.5\)",
        )
        self.assertNotRegex(CANVAS_CSS, r"\.prompt-flow-context-image img\s*\{[^}]*object-fit:cover")
        self.assertIn("bindPromptFlowImageAspectRatios(promptFlowContext);", SCRIPT)
        self.assertIn("function fitPromptFlowRecentImages(root)", SCRIPT)
        self.assertRegex(
            CANVAS_CSS,
            r"\.prompt-flow-context-group\.is-recent \.prompt-flow-context-list\s*\{[^}]*overflow:hidden",
        )
        context_position = CANVAS_HTML.index('id="promptFlowContext"')
        prompt_position = CANVAS_HTML.index('id="promptInput"')
        self.assertLess(context_position, prompt_position)

    def test_selected_image_toolbar_avoids_the_outside_image_name(self):
        self.assertIn("const nameBadge = nodeEl.querySelector('.image-name-badge-outside')", SCRIPT)
        self.assertIn("const blockers = [nodeRect, nameRect, ...uiBlockers].filter(Boolean)", SCRIPT)
        self.assertIn("nodeRect.right + margin + menuRect.width / 2", SCRIPT)
        self.assertIn("nodeRect.left - margin - menuRect.width / 2", SCRIPT)

    def test_composer_wheel_ownership_is_narrow(self):
        self.assertIn("function canvasWheelIsReserved(target)", SCRIPT)
        self.assertIn("'.composer .smart-popover'", SCRIPT)
        self.assertIn("if(canvasWheelIsReserved(e.target)) return;", SCRIPT)
        wheel_handler = re.search(r"shell\.addEventListener\('wheel', e => \{(?P<body>.*?)\}, \{passive:false\}\);", SCRIPT, re.S)
        self.assertIsNotNone(wheel_handler)
        self.assertNotIn("closest('.composer,", wheel_handler.group("body"))

    def test_embedded_settings_use_the_available_desktop_width(self):
        self.assertRegex(CANVAS_CSS, r"\.smart-settings-panel\s*\{[^}]*width:min\(1560px, calc\(100vw - 32px\)\)")
        self.assertRegex(SETTINGS_CSS, r"\.settings-shell\s*\{[^}]*grid-template-columns: var\(--settings-sidebar-width\) minmax\(0, 1fr\)")
        self.assertRegex(SETTINGS_CSS, r"\.settings-main\s*\{[^}]*max-width: var\(--settings-content-width\)")
        self.assertIn('data-studio-scale="off"', SETTINGS_HTML)
        self.assertRegex(SETTINGS_CSS, r"@media \(max-width: 760px\)\s*\{\s*\.settings-shell\s*\{ grid-template-columns: minmax\(0, 1fr\)")


if __name__ == "__main__":
    unittest.main()
