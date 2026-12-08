import re
import unittest
from pathlib import Path
from PIL import Image
from tests.canvas_frontend_sources import canvas_source


ROOT = Path(__file__).resolve().parents[1]


class ProjectEntryUiTests(unittest.TestCase):
    def test_three_product_pages_share_brand_titles_and_icon_links(self):
        links = (
            '<link rel="icon" href="/static/img/firefly-logo.ico" type="image/x-icon" sizes="16x16 32x32 48x48 256x256">',
            '<link rel="icon" href="/static/img/firefly-logo.svg" type="image/svg+xml" sizes="any">',
            '<link rel="apple-touch-icon" href="/static/img/apple-touch-icon.png" sizes="180x180">',
        )
        for name in ("smart-canvas.html", "project-list.html", "global-settings.html"):
            with self.subTest(page=name):
                page = (ROOT / "static" / name).read_text(encoding="utf-8")
                title = re.search(r"<title(?:\s[^>]*)?>([^<]+)</title>", page).group(1)
                self.assertTrue(title.startswith("萤火画布"), title)
                for link in links:
                    self.assertIn(link, page)
                self.assertIn('data-i18n="common.productName">萤火画布</', page)
                self.assertNotIn("FIREFLY CANVAS", page)
        for name in ("firefly-logo.svg", "firefly-logo.ico", "apple-touch-icon.png"):
            self.assertTrue((ROOT / "static" / "img" / name).is_file(), name)

    def test_brand_raster_assets_have_the_user_requested_sizes(self):
        with Image.open(ROOT / "static" / "img" / "firefly-logo.ico") as icon:
            self.assertEqual(icon.ico.sizes(), {(16, 16), (32, 32), (48, 48), (256, 256)})
        with Image.open(ROOT / "static" / "img" / "apple-touch-icon.png") as icon:
            self.assertEqual(icon.format, "PNG")
            self.assertEqual(icon.size, (180, 180))

    def test_canvas_brand_does_not_replace_the_editable_project_name(self):
        page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        script = (ROOT / "static" / "js" / "smart-canvas.js").read_text(encoding="utf-8")
        self.assertIn('<span class="smart-brand" data-i18n="common.productName">萤火画布</span>', page)
        self.assertIn('id="smartTitleText"', page)
        self.assertIn('id="smartTitleEdit"', page)
        title_tag = re.search(r"<title[^>]*>", page).group(0)
        project_name = re.search(r'<span id="smartTitleText"[^>]*>', page).group(0)
        self.assertNotIn("data-i18n", title_tag)
        self.assertNotIn("data-i18n", project_name)
        self.assertNotIn("next.setAttribute(\'data-i18n\', \'smart.title\')", script)
        self.assertIn("canvas.title = value;", script)
        self.assertIn("document.title = `${tr('common.productName')} · ${value}`;", script)
        self.assertIn("document.title = `${tr('common.productName')} · ${setSmartTitleText(canvas.title)}`;", script)

    def test_fixed_product_page_titles_and_explanatory_copy(self):
        projects = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        settings = (ROOT / "static" / "global-settings.html").read_text(encoding="utf-8")
        canvas = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        self.assertIn('>萤火画布 · 项目库</title>', projects)
        self.assertIn('>萤火画布 · 设置</title>', settings)
        self.assertIn("项目库现在是空的。新建项目后会直接打开它唯一的画布。", projects)
        self.assertIn("设置悬浮在画布上，不会离开或重建画布。", canvas)

    def test_project_entry_uses_project_library_and_core_canvas(self):
        script = (ROOT / "static" / "js" / "project-list.js").read_text(encoding="utf-8")
        page = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        self.assertIn("/api/project-library", script)
        self.assertIn("/static/smart-canvas.html", script)
        self.assertIn("project_mode=1", script)
        self.assertIn("/api/project-library/import", script)
        self.assertNotIn("'default'", script)
        self.assertIn('id="emptyState"', page)

    def test_project_grid_starts_with_create_and_exposes_search_and_toolbar(self):
        page = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        css = (ROOT / "static" / "css" / "project-list.css").read_text(encoding="utf-8")
        self.assertRegex(page, r'id="projectGrid"[^>]*>\s*<button id="gridCreate"')
        self.assertIn('id="projectSearch" type="search"', page)
        self.assertNotIn('id="projectTools"', page)
        dock = page.split('id="projectDock"', 1)[1].split('</nav>', 1)[0]
        controls = ('toggleProjectSearch', 'projectSearch', 'clearProjectSearch', 'importProject',
                    'showTrash', 'projectSettings', 'showCreate')
        ordered_positions = [dock.index(f'id="{control}"') for control in controls]
        self.assertEqual(ordered_positions, sorted(ordered_positions))
        self.assertIn('id="projectSearchBox" class="project-search" hidden', dock)
        self.assertIn('min-block-size: var(--height-utility)', css)

    def test_project_card_separates_open_and_disclosed_actions(self):
        script = (ROOT / "static" / "js" / "project-list.js").read_text(encoding="utf-8")
        self.assertRegex(script, r'<button class="project-open"[^>]*></button>\s*<button class="tool-button tool-icon project-more"')
        self.assertIn('class="project-menu" role="group" hidden', script)
        self.assertIn("more.setAttribute('aria-controls', menu.id)", script)
        metadata = script[script.index('function cardBase'):script.index('function closeProjectMenu')]
        self.assertIn('title.textContent = project.name', metadata)
        self.assertIn('time.dateTime = updated.toISOString()', metadata)
        self.assertNotRegex(metadata, r'justCreated|deleted_at')

    def test_project_canvas_websocket_registers_the_open_project_session(self):
        script = canvas_source()
        self.assertIn("project_id=${encodeURIComponent(canvasId)}", script)
        self.assertIn("client_id=${clientId}${projectQuery}", script)
        self.assertIn("socket?.close()", script)

    def test_empty_canvas_has_a_visible_first_step(self):
        page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        script = canvas_source()
        self.assertIn('id="canvasEmptyState"', page)
        self.assertIn('id="canvasEmptyCreate"', page)
        self.assertIn('id="canvasEmptyImport"', page)
        self.assertIn("syncCanvasEmptyState", script)
        self.assertIn("canvasEmptyCreate?.addEventListener", script)

    def test_project_entry_exposes_fly_export_and_whole_project_trash(self):
        script = (ROOT / "static" / "js" / "project-list.js").read_text(encoding="utf-8")
        page = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        self.assertIn("/export`;", script)
        self.assertIn("requestProjectMutation(`/api/project-library/${id}`, 'DELETE'", script)
        self.assertIn("/api/project-library/trash", script)
        self.assertIn("/restore`, 'POST'", script)
        self.assertIn("label: tr('common.undo')", script)
        self.assertIn("window.ffDialog?.ask", script)
        self.assertIn('id="trashCount"', page)
        self.assertIn('id="showTrash"', page)
        self.assertIn('aria-controls="trashPanel" aria-expanded="false"', page)
        self.assertIn('id="trashPanel"', page)
        self.assertIn("showTrash.setAttribute('aria-expanded', 'true')", script)
        self.assertIn("showTrash.setAttribute('aria-expanded', 'false')", script)
        self.assertIn("closeTrash.focus({preventScroll:true})", script)
        self.assertIn("showTrash.focus()", script)

    def test_closed_project_cleanup_entry_previews_read_only_then_binds_confirmed_execution(self):
        script = (ROOT / "static" / "js" / "project-list.js").read_text(encoding="utf-8")
        page = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        self.assertIn('class="project-action project-cleanup-preview"', script)
        self.assertIn("if(project.cleanup_preview_available)", script)
        self.assertIn("cleanupButton.addEventListener('click', () => showCleanupPreview(project))", script)
        self.assertIn("id=\"cleanupPreviewDialog\"", page)
        self.assertIn("id=\"cleanupCandidateCount\"", page)
        self.assertIn("id=\"cleanupCandidateList\"", page)
        self.assertIn("id=\"cleanupPermanentScope\"", page)
        self.assertIn("candidate.thumbnail_url", script)
        self.assertIn("candidate.kind === 'video'", script)
        self.assertIn("thumbnail.preload = 'metadata'", script)
        self.assertIn("candidate.source_category", script)
        cleanup_flow = script[script.index("async function showCleanupPreview"):script.index("function addProjectCover(")]
        preview_flow = cleanup_flow[:cleanup_flow.index("cleanupConfirmButton.addEventListener")]
        self.assertIn("const session = {projectId: project.id, confirmation: null};", preview_flow)
        self.assertIn("cleanupSession = session;", preview_flow)
        self.assertRegex(
            preview_flow,
            r"`/api/project-library/\$\{encodeURIComponent\(session\.projectId\)\}/cleanup-preview`,\s*\{method:'GET'\}",
        )
        self.assertNotIn("method:'POST'", preview_flow)
        self.assertNotIn("/cleanup-execute", preview_flow)
        self.assertNotIn("method:'DELETE'", cleanup_flow)
        self.assertNotIn("confirm(", cleanup_flow)

    def test_cleanup_confirm_posts_only_preview_bound_state_and_never_builds_paths(self):
        script = (ROOT / "static" / "js" / "project-list.js").read_text(encoding="utf-8")
        page = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        self.assertRegex(page, r'<button id="confirmCleanup"[^>]*\bdisabled hidden>')
        self.assertIn('id="cleanupConfirmArea"', page)
        self.assertIn('id="cleanupConfirmNote"', page)
        self.assertIn('id="cleanupConfirmError"', page)
        confirm_start = script.index("cleanupConfirmButton.addEventListener('click'")
        preview_flow = script[script.index("async function showCleanupPreview"):confirm_start]
        confirm_flow = script[confirm_start:script.index("function addProjectCover(")]
        # #549: 只有当前预览会话能授权清理；请求体只包含预览返回的版本、所有权证明和候选身份。
        self.assertRegex(
            preview_flow,
            r"session\.confirmation = \{\s*"
            r"revision: Number\(preview\.revision \|\| 0\),\s*"
            r"ownership_proof: String\(preview\.ownership_proof \|\| ''\),\s*"
            r"candidate_asset_ids: candidates\.map\(item => String\(item\.asset_id \|\| ''\)\),\s*\};",
        )
        # 未取得有效预览时确认按钮不可用。
        self.assertIn("session.confirmation = null;", preview_flow)
        self.assertIn("cleanupConfirmButton.hidden = true", preview_flow)
        self.assertIn("cleanupConfirmButton.disabled = false", preview_flow)
        self.assertIn("const session = cleanupSession;", confirm_flow)
        self.assertIn("if(!session?.confirmation || !isCurrentCleanup(session)){", confirm_flow)
        self.assertLess(confirm_flow.index("!isCurrentCleanup(session)"), confirm_flow.index("await fetch("))
        self.assertIn("cleanupSession === session && cleanupDialog.dataset.projectId === session.projectId", script)
        self.assertRegex(
            confirm_flow,
            r"`/api/project-library/\$\{encodeURIComponent\(session\.projectId\)\}/cleanup-execute`,\s*"
            r"\{\s*method:'POST',\s*headers:\{'Content-Type':'application/json'\},\s*"
            r"body: JSON\.stringify\(session\.confirmation\),\s*\}",
        )
        self.assertNotIn("../", script)
        # 服务器要求重新预览时给出明确提示而不是重试删除。
        self.assertIn("cleanupRepreview", confirm_flow)
        self.assertIn("const expired = detail.includes('重新预览');", confirm_flow)
        self.assertIn("cleanupConfirmButton.disabled = expired;", confirm_flow)

    def test_project_entry_exposes_project_duplication(self):
        script = (ROOT / "static" / "js" / "project-list.js").read_text(encoding="utf-8")
        self.assertIn('class="project-action project-duplicate"', script)
        self.assertIn("/${encodeURIComponent(project.id)}/duplicate`, 'POST', 'projectList.duplicateFailed'", script)
        duplicate = script[script.index("const duplicateButton"):script.index("const deleteButton")]
        self.assertIn("await load()", duplicate)
        self.assertIn("status.textContent = reportFailure(error, 'projectList.duplicateFailed')", duplicate)
        feedback = script[script.index("function reportFailure"):script.index("function responseError")]
        self.assertIn("const message = dataError(error, fallback)", feedback)
        self.assertIn("window.ffToast?.error(message)", feedback)
        self.assertIn("return message", feedback)
        self.assertRegex(duplicate, r"finally\s*\{\s*duplicateButton.disabled = false")

    def test_core_canvas_sends_node_and_edge_diffs_to_incremental_endpoint(self):
        script = canvas_source()
        mutation_script = (ROOT / "static" / "js" / "project-canvas-mutations.js").read_text(encoding="utf-8")
        translations = (ROOT / "static" / "js" / "i18n" / "smart-canvas.js").read_text(encoding="utf-8")
        self.assertIn("buildCoreMutations", script)
        self.assertIn("op:'upsert_node'", mutation_script)
        self.assertIn("op:'remove_node'", mutation_script)
        self.assertIn("op:'upsert_edge'", mutation_script)
        self.assertIn("op:'remove_edge'", mutation_script)
        self.assertIn("method:'PATCH'", script)
        self.assertIn("/api/project-library/${encodeURIComponent", script)
        self.assertIn("materializeProjectMediaReferences", script)
        self.assertIn("hydrateProjectMediaReferences", script)
        self.assertIn("tr('smart.projectDirty')", script)
        self.assertIn('"smart.projectDirty": { zh: "有未保存修改", en: "Unsaved changes" }', translations)
        self.assertIn("if(await saveCanvas() === false) return", script)
        self.assertIn("return data.media", script)
        self.assertIn("const clean = {...item, asset_id:media.asset_id", script)
        self.assertIn("tr('smart.projectImporting')", script)
        self.assertIn('"smart.projectImporting": { zh: "正在归档项目媒体…", en: "Importing project media…" }', translations)
        media_import = script[script.index("async function importProjectMediaReference("):script.index("const PROJECT_MEDIA_FIELDS")]
        self.assertIn("const endpoint = `/api/project-library/${encodeURIComponent(projectId)}/media/import`;", media_import)
        self.assertIn("request(`${endpoint}/${encodeURIComponent(taskId)}`, {}, true)", media_import)
        self.assertIn("Math.min(1500", media_import)
        # #550: Three slow imports must leave a fourth slot without exhausting HTTP/1.1 connections.
        import_slots = script[script.index("async function withProjectMediaImportSlot("):script.index("const PROJECT_MEDIA_CONTENT_ERRORS")]
        self.assertIn("activeProjectMediaImports >= 4", import_slots)

    def test_canvas_history_entry_and_view_only_navigation_do_not_persist(self):
        page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        script = canvas_source()
        toggle = re.search(r'<button id="smartHistoryToggle".*?</button>', page, re.S)
        self.assertIsNotNone(toggle)
        self.assertIn('data-i18n="canvas.generationHistory"', toggle.group(0))
        self.assertNotIn('data-i18n="canvas.history"', toggle.group(0))
        mouseup_pan = script[script.index("if(panState) {"):script.index("if(smartMinimapDrag)", script.index("if(panState) {"))]
        self.assertNotIn("scheduleSave()", mouseup_pan)
        wheel = script[script.index("shell.addEventListener('wheel'"):script.index("shell.ondragover", script.index("shell.addEventListener('wheel'"))]
        self.assertNotIn("scheduleSave()", wheel)

    def test_autosave_is_content_coalesced_and_drag_only_updates_layout(self):
        page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        script = canvas_source()
        self.assertNotIn('id="smartAutosaveCountdown"', page)
        self.assertIn('id="smartSaveButton"', page)
        self.assertIn('aria-keyshortcuts="Control+S"', page)
        self.assertIn('/static/js/global-preferences.js?v=', page)
        self.assertNotIn("autoSaveDueAt", script)
        self.assertNotIn("autosave_interval_minutes", script)
        self.assertNotIn("setInterval(updateAutosaveCountdown", script)
        self.assertIn("markContentDirty", script)
        self.assertIn("hasDurableCanvasChanges", script)
        self.assertIn("function manualSaveCanvas", script)
        self.assertIn("key === 's'", script)
        self.assertIn("scheduleDebouncedSave", script)
        drag = script[script.index("if(dragState){"):script.index("shell.addEventListener('wheel'")]
        self.assertIn("contentChanged", drag)
        self.assertNotRegex(drag, r"\n\s*scheduleSave\(\);\n\s*scheduleConnectionLayerRefresh\(\)")
        arrange = script[script.index("function arrangeSelectedSmartNodes"):script.index("function applyViewport")]
        # #392: arranging changes durable userTouchedAt together with geometry;
        # it must no longer be classified as a viewport/layout-only save.
        self.assertIn("finishSmartNodeHumanEdit(action);", arrange)
        self.assertIn("scheduleSave();", arrange)
        mouseup_resize = script[script.index("if(resizeState){"):script.index("if(thumbDragState)")]
        self.assertNotIn("scheduleSave()", mouseup_resize)

    def test_global_settings_are_isolated_from_canvas_navigation(self):
        page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        canvas_script = canvas_source()
        settings_script = (ROOT / "static" / "js" / "global-settings.js").read_text(encoding="utf-8")
        self.assertNotIn('target="_blank"', page)
        self.assertIn('id="smartSettingsModal"', page)
        self.assertIn('id="smartSettingsFrame"', page)
        self.assertIn("function openSmartSettings", canvas_script)
        self.assertIn("function closeSmartSettings", canvas_script)
        self.assertIn("embedded", settings_script)
        self.assertIn("BroadcastChannel('studio-api')", settings_script)
        self.assertIn("preferences-changed", settings_script)
        self.assertIn("providers-changed", settings_script)
        self.assertIn("refreshAutosavePreferences", canvas_script)
        self.assertNotIn("window.location.assign(smartSettingsLink.href)", canvas_script)

    def test_fetched_models_need_explicit_selection_before_entering_provider_lists(self):
        settings_script = (ROOT / "static" / "js" / "global-settings.js").read_text(encoding="utf-8")
        self.assertIn("renderModelPicker", settings_script)
        self.assertIn("availableModels", settings_script)
        self.assertIn("preferredModelForKind", settings_script)
        self.assertNotIn("textarea.value = joinModels(value)", settings_script)

    def test_asset_drawer_separates_project_media_from_explicit_global_library(self):
        script = canvas_source()
        translations = (ROOT / "static" / "js" / "i18n" / "smart-canvas.js").read_text(encoding="utf-8")
        self.assertIn("PROJECT_ASSET_LIBRARY_ID = '__project_media__'", script)
        self.assertIn("projectMediaSourceLibrary()", script)
        self.assertIn("/media`).then", script)
        self.assertIn("hydrated.preview_url = projectMediaPreviewUrl", script)
        self.assertIn("/api\\/project-library\\/[^/]+\\/media\\/[^/]+$", script)
        self.assertIn("copyProjectMediaToGlobal", script)
        self.assertIn("/copy-to-global`, {method:'POST'}", script)
        self.assertIn("items: isRoot ? (localAssetLibrary.items || []) : (node.items || [])", script)
        self.assertIn("data-save-project-global", script)
        self.assertIn('"smart.projectMedia": { zh: "项目素材", en: "Project media" }', translations)
        self.assertIn('"smart.globalResources": { zh: "全局资源库", en: "Global library" }', translations)


if __name__ == "__main__":
    unittest.main()
