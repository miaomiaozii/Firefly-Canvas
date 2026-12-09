import json
import re
import subprocess
import unittest
from pathlib import Path
from tests.canvas_frontend_sources import canvas_source


ROOT = Path(__file__).resolve().parents[1]


class ProjectImageGenerationUiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = canvas_source()
        cls.styles = (ROOT / "static" / "css" / "smart-canvas.css").read_text(encoding="utf-8")

    def test_core_canvas_uses_project_generation_endpoint_and_result_node(self):
        self.assertIn("/image-generation-tasks`,", self.source)
        self.assertIn("result_node_id:resultNode.id", self.source)
        self.assertIn("reference_asset_ids", self.source)
        self.assertIn("project_revision", self.source)
        self.assertIn("history_recorded", self.source)
        self.assertIn("await saveCanvas()", self.source)
        self.assertIn("projectRevision:task.project_revision", self.source)
        self.assertIn("registeredNode:task.registered_node", self.source)
        self.assertNotIn("registeredCanvas:task.registered_canvas", self.source)

    def test_auto_routing_is_invisible_and_default(self):
        self.assertIn("routingMode:'auto'", self.source)
        self.assertIn("function renderImageRoutingControl(){", self.source)
        self.assertIn("return '';", self.source)
        self.assertIn("if(key === 'model' && settings.routingMode !== 'manual') settings.routingMode = 'manual';", self.source)
        self.assertIn("routing_mode:runSettings.routingMode === 'manual' ? 'manual' : 'auto'", self.source)
        self.assertIn("renderProviderControl", self.source)
        self.assertIn("renderModelControl", self.source)

    def test_model_picker_is_available_and_searchable_for_large_provider_lists(self):
        self.assertIn("${renderModelControl(models)}", self.source)
        self.assertIn("data-model-search", self.source)
        self.assertIn("data-model-options", self.source)
        self.assertIn("modelSearchInput", self.source)
        self.assertIn("if(key === 'model' && settings.routingMode !== 'manual') settings.routingMode = 'manual';", self.source)
        self.assertIn("smart.modelSelectionNote", (ROOT / "static" / "js" / "i18n" / "smart-canvas.js").read_text(encoding="utf-8"))

    def test_run_button_requires_a_prompt_for_normal_image_generation(self):
        match = re.search(r"^function syncRunButtonState\(node=selectedNode\(\)\)\{(.*?)^\}", self.source, re.M | re.S)
        self.assertIsNotNone(match)
        body = match.group(1)
        self.assertIn("const runSettings = runnable ? smartSettingsForNode(node) : null;", body)
        self.assertIn("const missingPrompt = runnable && !buildPromptRequestForNode(node, null).prompt.trim() && smartRunNeedsPrompt(runSettings);", body)
        self.assertRegex(body, r"runBtn\.disabled = [^;]+\bmissingPrompt\b")
        self.assertIn("runBtn.title = selectionError || tr('smart.toastNeedPrompt');", body)
        self.assertIn("syncRunButtonState(selectedNode());", self.source)

    def test_prompt_validation_does_not_replace_live_editor_during_ime_input(self):
        self.assertIn("function collectPromptParts(root=promptInput)", self.source)
        self.assertIn("function promptDraftHtmlForNode(node)", self.source)
        self.assertIn("const promptRoot = document.createElement('div');", self.source)
        self.assertIn("buildPromptRequest(node, defaultImages, false, ctx, promptRoot)", self.source)
        self.assertNotIn("const oldHtml = promptInput.innerHTML;", self.source)
        self.assertIn("closeAllSmartPopovers();", self.source)

    def test_composer_stays_world_anchored_directly_below_the_node(self):
        match = re.search(r"function positionComposerForNode\(node\)\{(?P<body>.*?)\n\}", self.source, re.S)
        self.assertIsNotNone(match)
        body = match.group("body")
        self.assertIn("const modelRect = nodeRect(node);", body)
        self.assertIn("composer.style.removeProperty('width');", body)
        self.assertIn("composer.style.removeProperty('max-width');", body)
        self.assertIn("const composerWidth = Math.max(1, Number(composer.offsetWidth || modelRect.width || 1));", body)
        self.assertIn("let left = modelRect.x + (modelRect.width - composerWidth) / 2;", body)
        self.assertIn("composer.style.left = `${left}px`;", body)
        self.assertIn("composer.style.top = `${modelRect.y + modelRect.height + 14}px`;", body)
        self.assertIn("if(composer.classList.contains('image-params-composer'))", body)
        self.assertIn("composerWidth <= viewRight - viewLeft && modelRect.x + modelRect.width > viewLeft && modelRect.x < viewRight", body)
        self.assertNotIn("candidates", body)
        self.assertIn("@media (min-width:760px) and (max-width:900px)", self.styles)
        self.assertIn('.composer.image-params-composer { width:580px; min-width:580px; max-width:580px; }', self.styles)
        self.assertIn("frameSmartCanvasContentIfNeeded();", self.source)
        self.assertIn("if(subject && composer && getComputedStyle(composer).display !== 'none')", self.source)
        self.assertIn("requestAnimationFrame(() => positionComposerForNode(activeComposerNode()))", self.source)
        self.assertIn("const repositionComposer = () => {", self.source)
        self.assertIn("requestAnimationFrame(repositionComposer);", self.source)

    def test_async_generation_re_resolves_nodes_after_server_canvas_broadcast(self):
        self.assertIn("function liveNode(node)", self.source)
        self.assertIn("const completedImageNode = liveNode(pendingNode);", self.source)
        self.assertIn("const completedVideoNode = liveNode(pendingNode);", self.source)

    def test_angle_reference_is_sent_as_prompt_preset_with_exact_parameters(self):
        self.assertIn("anglePreset:'none'", self.source)
        self.assertIn("renderAnglePresetControl", self.source)
        for field in (
            "width:parsed?.width || null", "height:parsed?.height || null",
            "aspect_ratio:bounded?.aspectRatio ?? aspectRatioForRun(runSettings)",
            "resolution:bounded?.resolution ?? (usesExplicitResolution ? (runSettings.resolution || '') : '')",
            "media_type:'image'", "angle_preset:runSettings.anglePreset || 'none'",
        ):
            self.assertIn(field, self.source)

    def test_outpaint_keeps_the_selected_or_exact_result_ratio(self):
        self.assertIn("aspectRatio:outpaintAspectRatio", self.source)
        self.assertIn("ratio:'custom'", self.source)
        self.assertIn("customRatio:size.aspectRatio", self.source)
        # #219: reducedAspectRatio 接口化后放宽为 99453da 同型契约（允许 canvasCore. 前缀）。
        self.assertRegex(self.source, r"return (?:canvasCore\.)?reducedAspectRatio\(parsed\.width, parsed\.height\)")

    def test_project_task_cards_expose_scoped_cancel_retry_and_stable_idempotency(self):
        self.assertIn("idempotency_key:", self.source)
        self.assertIn("function projectImageTaskUrl(taskId)", self.source)
        self.assertIn("data-history-cancel-task", self.source)
        self.assertIn("data-history-retry-task", self.source)
        self.assertIn("data-history-download-original", self.source)
        self.assertIn("async function controlProjectImageTask", self.source)
        self.assertIn("task.status === 'cancelled'", self.source)
        self.assertIn("retry_of_task_id", self.source)
        self.assertIn("const remainingTasks = smartPendingTasks(node).filter(item => item.taskId !== task.taskId);", self.source)
        self.assertIn("remainingTasks.reduce((total, item) => total + Math.max(1, Number(item.count || 1)), 0)", self.source)
        self.assertNotIn("node.pending = Math.max(0, Number(node.pending || 0) - 1);", self.source)
        self.assertNotIn("fetch(`/api/canvas-image-tasks/${encodeURIComponent(taskId)}`)", self.source)

    def test_server_recorded_failures_do_not_create_legacy_duplicate_history(self):
        self.assertIn("if(!e?.smartGenerationLogged){", self.source)
        self.assertIn("['succeeded', 'partial_failed'].includes(result.history_record?.status)", self.source)
        self.assertIn("if(failures.length){", self.source)
        self.assertNotIn("if(failures.length && !(node.images || []).length){", self.source)

    def test_project_completion_applies_server_node_and_only_advances_contiguous_revision(self):
        self.assertIn("result.project_node_applied = true", self.source)
        self.assertIn("revision === registeredRevision + 1", self.source)
        self.assertIn("Number(canvas.revision || 0) === registeredRevision", self.source)
        self.assertIn("const smartGenerationNodeRevisions = new Map();", self.source)
        self.assertIn("smartGenerationNodeRevisions.get(resultNodeId)", self.source)
        self.assertIn("smartGenerationNodeRevisions.set(nodeId, Math.max(serverRevision", self.source)
        self.assertIn("const nodeSnapshotCurrent = revision <= 0 || revision >= appliedNodeRevision;", self.source)
        self.assertIn("if(resultNode && result.final_node && nodeSnapshotCurrent)", self.source)
        self.assertIn("&& nodeSnapshotCurrent", self.source)
        self.assertIn("result?.project_node_applied", self.source)
        self.assertIn("if(smartHistoryModal?.classList.contains('open')) scheduleSmartHistoryWindowRender(true);", self.source)

    def test_project_submission_distinguishes_saved_intent_from_same_page_save_retry(self):
        self.assertIn("function upsertSmartGenerationSubmission(node, submission)", self.source)
        self.assertIn("requestPayload:{...payload}", self.source)
        self.assertIn("if(!await flushProjectCanvasBeforeGeneration())", self.source)
        self.assertIn("unknown.smartSubmissionUnknown = true", self.source)
        self.assertIn("smartPendingPersistenceKeys.has(s.idempotencyKey)", self.source)
        self.assertIn("idempotency_key:idempotencyKey", self.source)
        self.assertIn("image-generation-tasks/by-idempotency?", self.source)
        self.assertIn("lookupSavedImageSubmission(node.id, submission.idempotencyKey)", self.source)

    def test_project_merge_preserves_distinct_output_occurrences_that_share_one_asset(self):
        match = re.search(
            r"function mergeSmartImageLists\(localImgs, remoteImgs\)\{.*?\n\}",
            self.source,
            re.S,
        )
        self.assertIsNotNone(match)
        images = [
            {"asset_id": "asset-a", "output_id": "occ-1", "output_order": 0, "url": "/media/asset-a"},
            {"asset_id": "asset-b", "output_id": "occ-2", "output_order": 1, "url": "/media/asset-b"},
            {"asset_id": "asset-a", "output_id": "occ-3", "output_order": 2, "url": "/media/asset-a"},
            {"asset_id": "asset-d", "output_id": "occ-4", "output_order": 3, "url": "/media/asset-d"},
            {"asset_id": "asset-e", "output_id": "occ-5", "output_order": 4, "url": "/media/asset-e"},
            {"asset_id": "asset-f", "output_id": "occ-6", "output_order": 5, "url": "/media/asset-f"},
            {"asset_id": "asset-g", "output_id": "occ-7", "output_order": 6, "url": "/media/asset-g"},
            {"asset_id": "asset-h", "output_id": "occ-8", "output_order": 7, "url": "/media/asset-h"},
        ]
        local = images[:2] + images[3:]
        script = (
            match.group(0)
            + f"\nconst result=mergeSmartImageLists({json.dumps(local)}, {json.dumps(images)});"
            + "\nconsole.log(JSON.stringify(result.map(item=>[item.output_id,item.output_order])));"
        )
        completed = subprocess.run(
            ["node", "-e", script],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(
            json.loads(completed.stdout),
            [[f"occ-{index}", index - 1] for index in range(1, 9)],
        )

    def test_restore_selection_prefers_stable_output_identity_over_a_stale_index(self):
        match = re.search(
            r"function captureSmartOriginalDeletionUiState\(historyId, outputId, outputIndex=-1\)\{.*?\n\}",
            self.source,
            re.S,
        )
        self.assertIsNotNone(match)
        outputs = [
            {"output_id": f"occ-{index}", "outputIndex": index - 1}
            for index in range(1, 9)
        ]
        script = (
            "const outputs=" + json.dumps(outputs) + ";"
            + "const smartHistorySelectedImage={historyId:'log-1',outputId:'occ-5',outputIndex:3};"
            + "const smartHistoryDetailSession={historyId:'log-1',outputId:'occ-5',outputIndex:3,outputs};"
            + "const selectedImage={nodeId:'node-1',outputId:'occ-5',index:3};"
            + "const nodes=[{id:'node-1',images:outputs}];"
            + "const smartHistoryImageOutputs=()=>outputs;"
            + "const smartHistoryEntryById=()=>({id:'log-1',outputs});"
            + "const document={querySelector:()=>({})};"
            + "const canvasState={smartHistorySelectedImage,selectedImage,nodes,selectedIds:[]};"
            + match.group(0)
            + "\nconsole.log(JSON.stringify(captureSmartOriginalDeletionUiState('log-1','')));"
        )
        completed = subprocess.run(
            ["node", "-e", script],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        state = json.loads(completed.stdout)
        self.assertEqual(state["historySelectedOutputId"], "occ-5")
        self.assertEqual(state["detailSelectedOutputId"], "occ-5")
        self.assertEqual(state["detailPosition"], 4)
        self.assertEqual(state["canvasSelectedOutputId"], "occ-5")

    def test_project_merge_deduplicates_hydrated_and_persisted_legacy_media_by_asset(self):
        match = re.search(
            r"function mergeSmartImageLists\(localImgs, remoteImgs\)\{.*?\n\}",
            self.source,
            re.S,
        )
        self.assertIsNotNone(match)
        local = [{
            "asset_id": "asset-a",
            "url": "/api/project-library/project-a/media/asset-a",
            "kind": "image",
        }]
        remote = [{"asset_id": "asset-a", "kind": "image"}]
        script = (
            match.group(0)
            + f"\nconst result=mergeSmartImageLists({json.dumps(local)}, {json.dumps(remote)});"
            + "\nconsole.log(JSON.stringify(result));"
        )
        completed = subprocess.run(
            ["node", "-e", script],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(
            json.loads(completed.stdout),
            [{
                "asset_id": "asset-a",
                "url": "/api/project-library/project-a/media/asset-a",
                "kind": "image",
            }],
        )

    def test_project_merge_preserves_non_generation_node_shape(self):
        self.assertIn("function smartNodeUsesGenerationMerge(node){", self.source)
        self.assertIn(
            "if(!smartNodeUsesGenerationMerge(local) && !smartNodeUsesGenerationMerge(remote))",
            self.source,
        )
        # #165：这条分支仍逐字段返回远端副本，唯一允许的本地覆盖是节点位置。
        self.assertIn("return applyLocalNodePosition({...remote}, local, remote);", self.source)
        helper = self.source[
            self.source.index("function applyLocalNodePosition("):
            self.source.index("function mergeSmartNode(")
        ]
        self.assertEqual(
            sorted(set(re.findall(r"merged\.(\w+) = ", helper))),
            ["positionUpdatedAt", "x", "y"],
            "位置守卫只能写 x/y/positionUpdatedAt，不得把本地媒体或 busy 形状写回",
        )

    def test_project_merge_preserves_independent_pending_task_identities(self):
        self.assertIn("function mergeSmartPendingTaskLists(local, remote, terminalTaskIds=new Set())", self.source)
        self.assertIn("terminalTaskIds.has(taskId)", self.source)
        self.assertIn("const pendingTasks = mergeSmartPendingTaskLists(local, remote, terminalTaskIds);", self.source)
        self.assertIn("const receiptKey = smartGenerationReceiptKey(log);", self.source)
        self.assertIn("if(receiptKey) terminal.add(receiptKey);", self.source)
        self.assertIn("pendingKeys.has(key) || terminalTaskIds.has(`key:${JSON.stringify([nodeId, key])}`)", self.source)
        self.assertIn("const submissions = mergeSmartSubmissionLists(local, remote, terminalTaskIds);", self.source)
        self.assertIn("merged.pendingTasks = pendingTasks", self.source)
        self.assertIn("node.pendingTasks = mergeSmartPendingTaskLists(smartPendingTasks(node), registeredTasks);", self.source)
        self.assertIn("currentNode.pendingTasks = smartPendingTasks(currentNode).filter", self.source)
        self.assertIn("function mergeSmartHistoryRecordLists(localLogs, remoteLogs)", self.source)
        self.assertIn("isProjectCanvasData(serverCanvas) ? [] : (canvas.history || []), serverCanvas.history || []", self.source)
        self.assertIn("createdRemoteTaskCards = ensureSmartPendingHistoryLogs", self.source)
        self.assertIn("smartHistoryTaskId(log) === taskId", self.source)
        self.assertIn("canvas.history = mergeSmartHistoryRecordLists(canvas.history, []);", self.source)
        self.assertIn("const taskLog = (canvas?.history || []).find(log => smartHistoryTaskId(log) === normalizedTaskId);", self.source)

    def test_loop_archives_old_output_before_task_registration(self):
        pattern = re.compile(
            r"if\((?:canvasCore\.)?isApiLikeEngine\(runSettings\.engine\).*?const existing = cleanHistoryImages"
            r".*?outputSlot\.images = \[\];.*?await runApiGeneration",
            re.DOTALL,
        )
        self.assertRegex(self.source, pattern)
        # #392: automatic compensation now merges a scoped inverse delta,
        # rather than replacing an entire archived node after a failed save.
        restore = self.source[
            self.source.index("const restoreArchive ="):
            self.source.index("if(!restoreArchive()) throw submitError;")
        ]
        self.assertIn("canvasCore.applySmartCanvasDelta(", restore)
        self.assertIn("direction:'backward'", restore)
        self.assertIn("mergeValue:window.FireflyProjectCanvasMutations.mergeCanvasValue", restore)
        self.assertIn("archivedHistoryConnections", restore)
        self.assertNotIn("Object.assign(outputSlot", restore)
        self.assertIn("if(restored === false)", self.source)
        self.assertIn("await saveCanvas()", self.source)

    def test_default_reference_images_never_include_own_history_output(self):
        self.assertNotIn("const self = selfReferenceImagesForNode(node, consume, ctx).filter(img => img?.url);", self.source)
        self.assertNotIn("if(self.length) return uniqueReferenceImages([...self, ...upstream, ...manual]);", self.source)
        candidates = self.source.split("function referenceCandidatesFor(", 1)[1].split("\n}", 1)[0]
        self.assertIn("smartImageUsesWorkflowInput(node, ctx) ? workflowInputImagesFor(node, consume, ctx) : inputImagesFor(node, consume, ctx)", candidates)
        self.assertIn("...manualReferenceImagesFor(node)", candidates)
        self.assertNotIn("selfReferenceImagesForNode", candidates)
        defaults = self.source.split("function defaultReferenceImagesFor(", 1)[1].split("\n}", 1)[0]
        self.assertIn("uniqueReferenceImages(referenceCandidatesFor(node, consume, ctx)", defaults)

    def test_history_uses_provider_friendly_model_name_and_preserves_raw_id(self):
        self.assertIn("function historyLogModelMeta(log){", self.source)
        self.assertIn("modelDisplayName(provider, raw)", self.source)
        self.assertIn("class=\"log-chip model-chip\"", self.source)
        self.assertIn("title=\"${escapeAttr(modelMeta.raw)}\"", self.source)

    def test_generation_has_persistent_pending_feedback_and_result_entry_effect(self):
        self.assertIn("const isPending = state?.pending ??", self.source)
        self.assertIn("function generationPlaceholderHtml(layout, count=1, queued=false, progress={}, completedImgs=[], candidatePhases=[], taskInfo=null, nodeId='', activeBatch=null){", self.source)
        self.assertIn("if(body === 'generating'){", self.source)
        self.assertIn("generationPlaceholderHtml(layout, count, false, progress, imgs,", self.source)
        self.assertIn("generation-placeholder", self.source)
        self.assertIn(".generation-placeholder-copy", self.styles)
        # #637 A：恢复 121ce2c3 的无限循环动效，#597 的静态断言改为断言动效存在；
        # #637 B：生成中 / 取回中统一回品牌金色，占位 spinner 顶边与状态环都用 --accent。
        self.assertIn(".generation-placeholder-spinner", self.styles)
        self.assertIn("generation-placeholder-spinner", self.source)
        self.assertIn("border-top-color:var(--accent)", self.styles)
        self.assertIn("@keyframes generation-placeholder-spin", self.styles)
        self.assertIn("infinite", self.styles)
        self.assertIn("function animateSmartGenerationResult(node){", self.source)
        self.assertIn("generation-result-enter", self.source)
        # #637 D：节点里只保留一圈边框（review 949），生成中的呼吸环从 .node-body::after
        # 挪到节点根 ::before，内部不再套第二圈。
        self.assertIn("animation: smart-generation-pending 1.2s ease-in-out infinite;", self.styles)
        self.assertIn(".image-node.node-pending:not(:has(.image-wrap > img", self.styles)
        self.assertNotIn(".image-node.node-pending .node-body::after", self.styles)
        self.assertIn("--ring-color: var(--line);", self.styles)
        self.assertIn(".image-node.node-pending {", self.styles)
        self.assertIn("--ring-color: var(--accent);", self.styles)
        self.assertIn("--ring-outer: 0 0 0 0 var(--transparent);", self.styles)
        self.assertIn("box-shadow: var(--ring-outer), var(--select-outer);", self.styles)
        self.assertIn("@keyframes generation-result-enter", self.styles)

    def test_history_is_sorted_newest_first_at_every_server_boundary(self):
        # #392: shared receive now owns sorting. Verify real receive/adopt/save
        # behavior rather than the number of duplicated normalization statements.
        result = subprocess.run(
            ["node", "--test", "--test-reporter=tap", "--test-name-pattern", "history stays",
             "tests/canvas_module_units/test-agent-ownership-lifecycle-392.mjs"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("# pass 1", result.stdout)
        self.assertIn("# fail 0", result.stdout)

    def test_history_pending_card_is_immediate_animated_and_never_persisted(self):
        self.assertIn("function beginSmartPendingHistoryLog(node, defaults={}){", self.source)
        self.assertIn("const id = `pending-local-${uid('generation')}`;", self.source)
        self.assertIn("function ensureSmartPendingHistoryLogs(node, tasks=smartPendingTasks(node), defaults={}){", self.source)
        self.assertIn("function absorbProjectGenerationResult(result, taskId=''){", self.source)
        self.assertIn(".filter(log => log?.status !== 'pending')", self.source)
        self.assertIn("delete node._pendingHistoryId;", self.source)
        self.assertIn("log-history-placeholder", self.source)
        self.assertIn(".log-item.pending", self.styles)
        # #637 A：历史占位卡的 pulse/shimmer 恢复；元素仍在。
        self.assertIn(".log-history-placeholder-spinner", self.styles)
        self.assertIn(".log-history-placeholder .generation-stage-progress", self.styles)
        self.assertIn("@keyframes log-history-placeholder-pulse", self.styles)
        self.assertIn("@keyframes log-history-placeholder-shimmer", self.styles)

    def test_node_and_history_pending_cards_share_honest_six_stage_progress(self):
        self.assertIn("function generationStageProgressHtml(progress={}, terminalRecord=null){", self.source)
        self.assertIn("function applySmartTaskProgress(taskId, progress){", self.source)
        self.assertIn("generation-stage-progress", self.source)
        self.assertIn("generation-stage-segment", self.source)
        self.assertIn("data-phase=", self.source)
        self.assertIn("applySmartTaskProgress(taskId, task.progress)", self.source)
        self.assertIn(".generation-stage-progress", self.styles)
        self.assertIn(".generation-stage-segment.done", self.styles)
        self.assertIn(".generation-stage-segment.active", self.styles)

    def test_canvas_node_timer_and_delete_stay_at_top_right(self):
        self.assertIn(".floating-node-actions { position:absolute; right:7px; top:7px;", self.styles)
        self.assertIn(".run-time-pill { position:absolute; right:41px; top:8px;", self.styles)
        self.assertNotIn(".floating-node-actions { position:absolute; left:7px; bottom:7px;", self.styles)
        self.assertNotIn(".run-time-pill { position:absolute; left:41px; bottom:8px;", self.styles)

    def test_composer_and_history_cards_do_not_force_critical_labels_into_tiny_widths(self):
        self.assertNotIn(".smart-image-composer .size-picker-control { width:88px; }", self.styles)
        self.assertNotIn(".smart-image-composer .angle-control { width:86px; }", self.styles)
        self.assertIn("width:min(720px, calc(100vw - 36px));", self.styles)
        self.assertNotIn("max-width:min(980px, calc(100vw - 36px));", self.styles)
        self.assertIn(".image-param-two-lines > .image-param-group { display:flex;", self.styles)
        self.assertRegex(
            self.styles,
            r"\.composer\.image-params-composer \.image-param-group > \.smart-control\s*\{[^{}]*\bflex\s*:\s*0\s+0\s+auto\s*;",
        )
        self.assertRegex(
            self.styles,
            r"\.composer\.image-params-composer \.image-param-group > :is\(\.count-control,\s*\.size-picker-control\)\s*\{[^{}]*\bmin-width\s*:\s*max-content\s*;",
        )
        self.assertIn("flex:0 0 208px;", self.styles)
        self.assertIn("width:208px;", self.styles)

    def test_resolution_picker_does_not_show_misleading_pixel_dimensions(self):
        self.assertIn("<span>${value.toUpperCase()}</span>", self.source)
        self.assertNotIn(
            "<small>${escapeHtml(apiImageSize(currentRatio, value, currentCustomRatio, '') || '')}</small>",
            self.source,
        )

    def test_image_models_with_declared_resolution_tiers_show_and_send_resolution(self):
        self.assertIn("function apiImageUsesExplicitResolution(sourceSettings=settings){", self.source)
        self.assertIn("provider?.image_model_capabilities?.[String(sourceSettings?.model || '').trim()]", self.source)
        self.assertIn("capabilities.arbitrary_resolution === true || (Array.isArray(capabilities.resolutions) && capabilities.resolutions.length > 0)", self.source)
        self.assertNotIn("identity.includes('comfly')", self.source)
        self.assertNotIn("identity.includes('ai.comfly.org')", self.source)
        self.assertIn("settingsSnapshot.resolution = '';", self.source)
        self.assertIn("const usesExplicitResolution = apiImageUsesExplicitResolution(runSettings);", self.source)
        # #187：扩图不再门掉 resolution（旧写法带 !outpaintSize，会把用户选的 4K 发成空串）。
        # 但扩图仍不发显式 size/width/height —— 几何由 aspect_ratio + 分辨率档位表达，
        # 且 app/services/generation.py 在 aspect_ratio 存在时不写 body['size']。
        self.assertNotIn("const usesExplicitResolution = !outpaintSize && apiImageUsesExplicitResolution(runSettings);", self.source)
        self.assertIn("const sendsExplicitSize = usesExplicitResolution && !outpaintSize;", self.source)
        self.assertIn("const bounded = prepareImageRequest?.(outpaintSize);", self.source)
        self.assertIn("resolution:bounded?.resolution ?? (usesExplicitResolution ? (runSettings.resolution || '') : '')", self.source)
        self.assertIn(".size-picker-popover.resolution-free", self.styles)

    def test_llm_prompt_output_remains_directly_editable(self):
        self.assertNotIn("const readonly = node.llmEnabled ? 'readonly' : '';", self.source)
        self.assertNotIn('class="prompt-node-text prompt-node-control" ${readonly}', self.source)
        self.assertIn('class="prompt-node-text prompt-node-control"', self.source)

    def test_prompt_llm_posts_project_scope_for_project_media(self):
        self.assertIn("project_id:projectId,", self.source)


if __name__ == "__main__":
    unittest.main()
