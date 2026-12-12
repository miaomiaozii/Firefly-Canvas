// 画布生成任务：提交、待恢复任务续跑与失败重试（从 smart-canvas.js 抽离，#154）。
// invariant: classic script，按 HTML 顺序先于 smart-canvas.js 加载；本文件顶层只有声明，
// 初始化器只取空容器或字面量，不读其他模块的状态。函数声明整体提升，实际调用都发生在
// 主脚本初始化之后。跨模块可变状态一律走 canvasState（window.canvasState），不要引用裸 nodes/selectedId。

let transientSmartCloudLinks = [];

const activeSmartTaskPolls = new Map();
const notifiedSmartImageTasks = new Set();
const SMART_IMAGE_COMPLETION_TOAST_MS = 1800;
let smartImageCompletionToast = null;
// #543：页面会话内按项目保留读状态和失败卡关闭记录，不参与画布保存、复制或 revision 合并。
const smartProjectImageFailureScopes = new Map();
const SMART_IMAGE_HISTORY_STATUS_LIMIT = 4;
const SMART_IMAGE_HISTORY_STATUS_ATTEMPTS = 3;
const SMART_IMAGE_HISTORY_BACKOFF_MS = 1000;
let activeSmartImageHistoryStatusReads = 0;
let activeSmartImageHistoryScope = null;

const smartGenerationNodeRevisions = new Map();

const activeSmartSubmissionRecoveries = new Set();
const registeredSmartSubmissions = new Set();
function rememberRegisteredSmartSubmission(key){
    // A rebase started before registration can still deliver a snapshot carrying the old marker.
    registeredSmartSubmissions.add(key);
    if(registeredSmartSubmissions.size > 512) registeredSmartSubmissions.delete(registeredSmartSubmissions.values().next().value);
}
// #189: idempotency keys of generation requests whose pre-generation flush failed.
// They stay pending until the canvas save settles, when markAutosaveSaved() replays
// them (the server dedupes by key). In-memory only: only this page owns the right to
// submit; after a reload the persisted marker is looked up, never resubmitted (#576).
const smartPendingPersistenceKeys = new Set();
let savedImageSubmissionScope = null;
// #576: allow 60s for pre-submit saves and same-key transport replay. The sender
// stops at the same cutoff a peer uses before offering a new paid submission.
const SMART_IMAGE_SUBMIT_WINDOW_MS = 60000;
const SMART_IMAGE_SUBMIT_RECHECK_MS = 2000;
// Pending action runtime claims; durable records live on the anchored node.
// video/local-edit/photoshop retain clear-on-send. Conversation keeps its record
// and claim until formal registration is confirmed under the original request key;
// the server atomically consumes its outbox. Reload rebuilds the same intent.
const smartPendingActionResumes = new Map();
let smartPendingActionResumeSeq = 0;
const smartPendingActionResumeLog = [];
// #198: bounded retry budget for replayed gate requests. clear-on-send removes the
// persisted mark from disk BEFORE the replay fetch fires (double-billing prevention —
// video / local-edit / photoshop have no server-side dedup), so a FAILED replay must
// write the mark back or the user's action is lost forever. The count persists inside
// the same mark (node.pendingActionResumes[i].replayAttempts) so a reload cannot reset
// it into an unbounded retry loop. The budget is deliberately small: every attempt of a
// non-deduplicated gate can be a paid request even when its response is lost.
const SMART_PENDING_ACTION_MAX_REPLAY_ATTEMPTS = 3; // total attempts (1 initial + 2 retries)
const SMART_PENDING_ACTION_RETRY_BACKOFF_MS = [60000, 180000]; // retry 1 after 1 min, retry 2 after 3 min

const smartGenerationRegistrationQueues = new Map();

async function runPromptLLMNode(nodeId){
    if(canvas?.versionRestoreRequiresReload) return;
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if(!node || node.type !== NODE_TYPE_PROMPT) return;
    const projectId = canvas?.project_id || canvas?.project || canvasCore.canvasId || '';
    const message = promptNodeLLMInputText(node).trim();
    if(!message){ toast(tr('smart.promptLlmNeedText')); return; }
    const systemPrompt = (node.llmSystemPrompt || '').trim();
    node.llmEnabled = true;
    node.running = true;
    canvasCore.render();
    try {
        const provider = canvasCore.resolveChatProviderId(node.llmProvider || '');
        const model = canvasCore.resolveChatModel(node.llmModel || '', provider);
        const mediaRefs = promptNodeInputMediaForLLM(node);
        const images = imageRefsOnly(mediaRefs).map(img => img.url).filter(Boolean);
        const videos = videoRefsOnly(mediaRefs).map(video => video.url).filter(Boolean);
        const result = await fetch('/api/canvas-llm', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({
                project_id:projectId,
                message,
                messages:[],
                images,
                videos,
                model,
                provider,
                ms_model: provider === 'modelscope' ? model : '',
                system_prompt:node.llmSystemEnabled ? (systemPrompt || 'You are a helpful prompt assistant.') : ''
            })
        }).then(async r => {
            if(!r.ok) throw new Error(await r.text());
            return r.json();
        });
        if(canvas?.versionRestoreRequiresReload) return;
        node.text = (result.text || '').trim();
        node.llmProvider = provider;
        node.llmModel = model;
        canvasCore.scheduleSave();
    } catch(e) {
        toast((e.message || tr('smart.promptLlmFailed')).slice(0, 160));
    } finally {
        node.running = false;
        canvasCore.render();
    }
}

async function queueSmartGenerationRegistration(nodeId, operation){
    const key = String(nodeId || '');
    const previous = smartGenerationRegistrationQueues.get(key) || Promise.resolve();
    const current = previous.catch(error => { /* #348: 串行队列的故障隔离——前一个操作失败不阻塞下一个；每个操作自己负责 toast/错误处理 */ }).then(operation);
    smartGenerationRegistrationQueues.set(key, current);
    try {
        return await current;
    } finally {
        if(smartGenerationRegistrationQueues.get(key) === current){
            smartGenerationRegistrationQueues.delete(key);
        }
    }
}

function upsertSmartGenerationSubmission(node, submission){
    if(!node || !submission?.idempotencyKey) return null;
    const key = String(submission.idempotencyKey);
    const current = smartGenerationSubmissions(node).filter(item => String(item.idempotencyKey) !== key);
    const saved = {...submission, idempotencyKey:key, outcome:'unknown'};
    node.generationSubmissions = [...current, saved];
    node.pending = Math.max(Number(node.pending || 0), node.generationSubmissions.length);
    return saved;
}

function clearSmartGenerationSubmission(node, idempotencyKey){
    if(!node || !idempotencyKey) return;
    const remaining = smartGenerationSubmissions(node).filter(item => String(item.idempotencyKey) !== String(idempotencyKey));
    if(remaining.length) node.generationSubmissions = remaining;
    else delete node.generationSubmissions;
}

function smartImageSubmitDeadline(submission){
    const created = Number(submission?.createdAt);
    return Number.isFinite(created) && created > 0 ? created + SMART_IMAGE_SUBMIT_WINDOW_MS : 0;
}

async function postProjectImageTaskWithReplay(projectId, payload, maxAttempts=2, deadline=0){
    let lastError = null;
    for(let attempt = 0; attempt < maxAttempts; attempt += 1){
        if(canvas?.versionRestoreRequiresReload) break;
        const remaining = deadline ? Math.ceil(deadline - nowMs()) : 0;
        if(deadline && remaining <= 0) break;
        try {
            const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/image-generation-tasks`, {
                method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload),
                signal:deadline ? globalThis.AbortSignal?.timeout?.(Math.min(SMART_IMAGE_SUBMIT_WINDOW_MS, remaining)) : undefined
            });
            const data = await response.json().catch(() => ({}));
            if(response.ok && (maxAttempts > 1 || data.task_id)) return data;
            const error = new Error(apiErrorMessage(data, tr('smart.errRunFailed')));
            if(response.status >= 400 && response.status < 500){
                error.smartSubmissionRejected = true;
                throw error;
            }
            lastError = error;
        } catch(error) {
            if(error?.smartSubmissionRejected) throw error;
            if(error?.message && !lastError) lastError = error;
            if(attempt >= maxAttempts - 1 || error?.name === 'AbortError') break;
        }
        if(maxAttempts > 1) await sleep(250);
    }
    const unknown = new Error(tr('smart.submissionUnconfirmed'), {cause:lastError});
    unknown.smartSubmissionUnknown = true;
    unknown.idempotencyKey = payload.idempotency_key;
    throw unknown;
}

function requireImageProviderSelection(runSettings){
    const selection = canvasCore.imageProviderSelection(runSettings);
    if(selection.error) throw new Error(selection.error);
    return selection;
}

async function runApiGeneration(prompt, refs, runSettings=settings, resultNode=null, runOptions={}){
    const selection = requireImageProviderSelection(runSettings);
    const projectCanvas = canvas?.format === 'firefly-canvas-v1';
    // 经典画布入口没有自动路由；未固定模型时用当前服务商的第一个已勾选模型。
    const model = selection.selectedModel || (projectCanvas ? '' : selection.models[0]);
    const imageRefs = imageRefsOnly(refs).slice(0, SMART_REFERENCE_IMAGE_MAX);
    const selectedSettings = {...runSettings, provider_id:selection.providerId, model};
    const prepareImageRequest = canvasCore.prepareBoundedImageRun?.(selectedSettings, imageRefs.length, projectCanvas);
    const count = Math.max(1, Math.min(8, Number(runSettings.count || 1)));
    const pendingHistoryId = runOptions.pendingHistoryId || beginSmartPendingHistoryLog(resultNode, {
            prompt,
            kind:'image',
            run_id:runOptions.run_id || '',
            providerId:runSettings.providerId || runSettings.provider_id || '',
            model:runSettings.model || '',
            runSettings
        });
    if(projectCanvas && !runOptions.registrationQueued){
        if(!resultNode?.id) throw new Error(tr('smart.projectImageMissingResult'));
        return queueSmartGenerationRegistration(resultNode.id, () => runApiGeneration(prompt, refs, runSettings, resultNode, {
            ...runOptions,
            pendingHistoryId,
            registrationQueued:true
        }));
    }
    // 两条发送路径都按对齐后的副本计算尺寸，不能改写节点保存的设置。
    runSettings = selectedSettings;
    if(!prepareImageRequest) canvasCore.alignRatioToModel(runSettings);
    if(projectCanvas){
        const resolveResultNode = runOptions.resolveResultNode;
        if(resolveResultNode) resultNode = resolveResultNode();
        if(!resultNode?.id) throw new Error(tr('smart.projectImageMissingResult'));
        const outpaintSize = validOutpaintSize(resultNode);
        const usesExplicitResolution = apiImageUsesExplicitResolution(runSettings);
        // #187：扩图几何由 outpaintSize 的比例表达，不发像素尺寸，但仍保留用户的分辨率档位。
        const sendsExplicitSize = usesExplicitResolution && !outpaintSize;
        const bounded = prepareImageRequest?.(outpaintSize);
        const size = bounded?.size ?? (sendsExplicitSize && runSettings.resolution !== 'auto' ? sizeForRun(runSettings) : '');
        const parsed = size ? canvasCore.parseSizeValue(size) : null;
        if(size && !parsed) throw new Error(tr('smart.imageSizeInvalid'));
        const ownedRefs = await Promise.all(imageRefs.map(ref => canvasCore.importProjectMediaReference(ref)));
        if(resolveResultNode) resultNode = resolveResultNode();
        const reference_asset_ids = ownedRefs.filter(Boolean).map(item => item.asset_id).filter(Boolean);
        if(reference_asset_ids.length !== imageRefs.length) throw new Error(tr('smart.refsNotInProject'));
        // #396：角色位置必须对应实际上传顺序，Agent 和浏览器共用服务端提示词格式。
        const roles = imageRefs.map(ref => ref.agentRefRole || null);
        const projectId = canvas.project_id || canvas.project || canvasCore.canvasId;
        const payload = {
            prompt,
            ...(roles.some(Boolean) ? {reference_roles:roles} : {}),
            routing_mode:runSettings.routingMode === 'manual' ? 'manual' : 'auto',
            // 自动路由仍校验保存的模型；只有手动路由固定使用它。
            provider_id:selection.providerId,
            model:runSettings.model,
            size,
            width:parsed?.width || null,
            height:parsed?.height || null,
            aspect_ratio:bounded?.aspectRatio ?? aspectRatioForRun(runSettings),
            resolution:bounded?.resolution ?? (usesExplicitResolution ? (runSettings.resolution || '') : ''),
            quality:runSettings.quality || 'auto',
            output_format:runSettings.outputFormat || '',
            ...(bounded?.background ? {background:bounded.background} : {}),
            n:count,
            reference_asset_ids,
            media_type:'image',
            result_node_id:resultNode.id,
            ...(runOptions.loopIntent ? {loop_intent:runOptions.loopIntent} : {}),
            angle_preset:runSettings.anglePreset || 'none',
            run_id:String(runOptions.run_id || (canvas.history || []).find(log => log.id === pendingHistoryId)?.run_id || pendingHistoryId),
            base_revision:Number(canvas.revision || 0),
            idempotency_key:runOptions.idempotencyKey || `browser:${projectId}:${pendingHistoryId || uid('generation')}`
        };
        // A save/rebase can expose the marker to recovery while the foreground still owns the submission.
        const scope = savedImageSubmissions();
        const recoveryKey = JSON.stringify([projectId, resultNode.id, payload.idempotency_key]);
        activeSmartSubmissionRecoveries.add(recoveryKey);
        try {
            const submission = upsertSmartGenerationSubmission(resultNode, {
                idempotencyKey:payload.idempotency_key,
                requestPayload:{...payload},
                pendingHistoryId,
                count,
                prompt,
                createdAt:nowMs()
            });
            canvasCore.scheduleSave();
            const saved = await flushProjectCanvasBeforeGeneration();
            if(resolveResultNode){
                try { resultNode = resolveResultNode(); }
                catch(error) {
                    // This intent never reached POST; do not leave a reloadable submission behind.
                    const live = canvasState.nodes.find(item => item.id === resultNode.id);
                    if(savedImageSubmissions() === scope) retireSavedImageSubmission(live || resultNode, payload.idempotency_key);
                    throw error;
                }
            }
            if(!saved){
                // #189：保存未确认时保留提交标记，落盘后用同一幂等键重放，避免取消或重复注册。
                // 等待键独立于节点，因为 409 rebase 会替换节点并丢掉尚未落盘的内存标记。
                smartPendingPersistenceKeys.add(payload.idempotency_key);
                canvasCore.scheduleSave();
                const pendingError = new Error(tr('smart.canvasSavePendingResume'));
                pendingError.smartSavePendingResume = true;
                throw pendingError;
            }
            // 提交标记保存于前一 revision；首次注册要用最新版本，重复请求仍按幂等键返回原任务。
            payload.base_revision = Number(canvas.revision || payload.base_revision || 0);
            if(submission) submission.requestPayload = {...payload};
            let task;
            try { task = await postProjectImageTaskWithReplay(projectId, payload, 2, smartImageSubmitDeadline(submission)); }
            catch(error){
                if(error?.smartSubmissionRejected && savedImageSubmissions() === scope){
                    const live = canvasState.nodes.find(item => item.id === payload.result_node_id);
                    retireSavedImageSubmission(live || resultNode, payload.idempotency_key);
                }
                throw error;
            }
            if(task.task_id) rememberRegisteredSmartSubmission(recoveryKey);
            if(resolveResultNode) resolveResultNode();
            const taskResult = {taskIds:[task.task_id].filter(Boolean), count, providerId:task.route?.provider_id || '', model:task.route?.model || '', route:task.route, projectRevision:task.project_revision, registeredNode:task.registered_node, pendingHistoryId, idempotencyKey:task.idempotency_key || payload.idempotency_key};
            await canvasCore.acceptProjectGenerationRegistration(taskResult);
            const refreshedNode = resolveResultNode ? resolveResultNode() : (canvasState.nodes.find(item => item.id === resultNode.id) || resultNode);
            refreshedNode.runStartedAt = nowMs();
            delete refreshedNode.runFinishedAt;
            delete refreshedNode.runElapsedMs;
            refreshedNode.runTimerHidden = false;
            clearSmartGenerationSubmission(refreshedNode, payload.idempotency_key);
            canvasCore.scheduleSave();
            return taskResult;
        } finally {
            activeSmartSubmissionRecoveries.delete(recoveryKey);
        }
    }
    const bounded = prepareImageRequest?.(validOutpaintSize(resultNode));
    const payload = {prompt, provider_id:runSettings.provider_id, model:runSettings.model, size:bounded?.size ?? sizeForRun(runSettings), quality:runSettings.quality || 'auto', n:1, reference_images:imageRefs};
    const tasks = await Promise.all(Array.from({length:count}, () => fetch('/api/canvas-image-tasks', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)}).then(async r => {
        if(!r.ok) throw new Error(await r.text());
        return r.json();
    })));
    return {taskIds:tasks.map(task => task.task_id).filter(Boolean), count, providerId:payload.provider_id, model:payload.model};
}

// #254 逐图生成（数据层，切片 1）：一句 prompt × N 参考图 → N 个标准图片子任务。
// expandEachRuns 是纯展开器：不碰 DOM、不读全局画布状态（rect 由 ctx 注入），
// 每个子任务共享 prompt/runSettings，参考图各归各，落点锚定参考节点右侧
// （沿用 createLocalEditNodeFromImage 的 +140px 惯例，垂直居中）。
const EACH_RUN_RESULT_GAP = 140;
function expandEachRuns({refNodes, prompt, ctx = {}} = {}){
    const nodeRect = ctx.nodeRect || (node => ({x:Number(node.x) || 0, y:Number(node.y) || 0, width:Number(node.w) || 0, height:Number(node.h) || 0}));
    const items = [];
    for(const refNode of Array.isArray(refNodes) ? refNodes : []){
        if(!refNode || !refNode.id) continue;
        const rect = nodeRect(refNode) || {};
        items.push({
            refNodeId:refNode.id,
            prompt:String(prompt || ''),
            resultAnchor:{
                x:(Number(rect.x) || 0) + (Number(rect.width) || 0) + EACH_RUN_RESULT_GAP,
                y:Math.max(40, (Number(rect.y) || 0) + Math.max(0, ((Number(rect.height) || 0) - 300) / 2)),
            },
        });
    }
    return items;
}
// 编排器（全局脚本作用域：canvas-undo.js/canvas-node-ops.js 先于本文件加载）：
// 整批一次 pushUndo（撤销粒度=整批，与批量生成惯例一致），
// 每个参考图 → 右侧新建结果节点 + runApiGeneration 单次提交（refs 只含该参考图）。
async function runEachImageGeneration(refNodes, prompt, runSettings = {}){
    const items = expandEachRuns({refNodes, prompt, ctx:{nodeRect:node => canvasCore.nodeRect(node)}});
    if(!items.length) return {runs:[]};
    requireImageProviderSelection(runSettings);
    const runs = [];
    for(const item of items){
        const refNode = (canvasState.nodes || []).find(node => node.id === item.refNodeId);
        if(!refNode) continue;
        const imageRefs = imageRefsOnly((refNode.images || []).map(image => ({...image, node:refNode})));
        if(!imageRefs.length) continue;
        let refs = imageRefs.slice(0, 1);
        if(canvas?.format === 'firefly-canvas-v1'){
            const current = () => canvasState.nodes.find(node => node.id === item.refNodeId);
            const prepared = await canvasCore.prepareGenerationRequest(() => ({refs:imageRefsOnly(current()?.images || []).slice(0, 1)}),
                runSettings, () => Boolean(current()));
            refs = prepared.refs;
        }
        if(!runs.length) pushUndo();
        const resultNode = createImageNodeAt(item.resultAnchor, [], {skipUndo:true});
        const taskResult = await runApiGeneration(item.prompt, refs, runSettings, resultNode);
        runs.push({refNodeId:item.refNodeId, resultNodeId:resultNode.id, taskIds:taskResult.taskIds || []});
    }
    return {runs};
}

function notifySmartImageCompletion(taskKey, result, {genericMedia=false}={}){
    if(canvas?.versionRestoreRequiresReload || notifiedSmartImageTasks.has(taskKey)) return;
    // Read one task-scoped list. The other lists are aliases; final_node can contain earlier runs.
    const items = result.image_items?.length ? result.image_items
        : result.history_record?.outputs?.length ? result.history_record.outputs
        : (genericMedia ? result.urls : result.images);
    if(!Array.isArray(items)) return;
    const slots = new Set();
    for(const item of items){
        const locator = typeof item === 'string' ? item : item?.url;
        const url = typeof locator === 'string' ? locator.trim() : '';
        const assetId = String(item?.asset_id || '').trim();
        if(!assetId && !/^(?:https?:\/\/[^/\s]+|\/[^/\s]|data:image\/[^,]+,.+)/i.test(url)) continue;
        const mime = String(item?.mime_type || '').toLowerCase();
        const path = url.split(/[?#]/, 1)[0];
        if((item?.kind && item.kind !== 'image') || /^(video|audio|text)\//.test(mime)
            || /^data:(?!image\/)/i.test(url)
            || /\.(mp4|webm|mov|m4v|avi|mkv|mp3|wav|m4a|aac|ogg|flac|txt|json|csv|srt|vtt|md|pdf)$/i.test(path)) continue;
        // RunningHub App labels generic output URLs as images; only report confirmed image media.
        if(genericMedia && !mime.startsWith('image/') && !/^data:image\//i.test(url)
            && !/\.(png|jpe?g|webp|gif|bmp|tiff?|avif|heic|heif|svg|ico|jxl)$/i.test(path)
            && !(item?.natural_w > 0 && item?.natural_h > 0)) continue;
        // A committed occurrence can share its asset and URL with another successful slot.
        slots.add(item?.output_id ? `id:${item.output_id}`
            : item?.output_order != null ? `slot:${item.output_order}`
            : assetId ? `asset:${assetId}` : `url:${url}`);
    }
    if(!slots.size) return;
    notifiedSmartImageTasks.add(taskKey);
    toast(trf('smart.generationCompletedImages', {n:slots.size}), SMART_IMAGE_COMPLETION_TOAST_MS);
    smartImageCompletionToast = {timer:toast._timer, until:Date.now() + SMART_IMAGE_COMPLETION_TOAST_MS};
}

function toastSmartCascadeSuccess(text){
    const remaining = smartImageCompletionToast?.until - Date.now();
    if(!(remaining > 0) || smartImageCompletionToast.timer !== toast._timer){
        toast(text);
        return;
    }
    // The shared toast is a single surface: don't replace a just-completed image before it paints.
    const timer = toast._timer;
    const completionCanvasId = canvasCore.canvasId;
    setTimeout(() => {
        if(toast._timer === timer && canvasCore.canvasId === completionCanvasId && !canvas?.versionRestoreRequiresReload) toast(text);
    }, remaining);
}

async function runRunningHubGeneration(prompt, refs, runSettings=settings){
    const startCanvasId = canvasCore.canvasId;
    const ref = selectedRunningHubRef(runSettings);
    if(!ref) throw new Error(tr('smart.rhNeedConfig'));
    const fields = rhActiveFields(runSettings);
    if(!fields.length) throw new Error(tr('smart.rhNeedFields'));
    const randomValues = {};
    const mode = ref.kind === 'app' ? 'app' : 'model';
    if(mode !== 'app') throw new Error(tr('smart.rhNeedConfig'));
    const media = rhMediaForRun(prompt, refs);
    const nodeInfoList = await rhBuildNodeInfoList(media, runSettings, randomValues);
    const endpoint = '/api/runninghub/submit';
    const body = {webappId:ref.id, nodeInfoList, instanceType:runSettings.rhInstanceType || '', useWallet:runSettings.rhPayment === 'wallet'};
    const submit = await fetch(endpoint, {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify(body)
    }).then(async r => {
        const data = await r.json();
        if(!r.ok || data.success === false) throw new Error(data.detail || data.error || tr('smart.rhFailed'));
        return data.data || data;
    });
    const taskId = submit.taskId;
    if(!taskId) throw new Error(tr('smart.rhNoTaskId'));
    const useWallet = runSettings.rhPayment === 'wallet';
    for(let i = 0; i < 720; i++){
        await sleep(2500);
        const data = await fetch(`/api/runninghub/query?taskId=${encodeURIComponent(taskId)}&useWallet=${useWallet ? '1' : '0'}`).then(async r => {
            const json = await r.json();
            if(!r.ok || json.success === false) throw new Error(json.detail || json.error || tr('smart.rhFailed'));
            return json.data || json;
        });
        if(data.status === 'SUCCESS'){
            const urls = resultMediaUrls(data.image_items?.length ? data.image_items : (data.urls || []));
            if(!urls.length) throw new Error(tr('smart.rhOutputsEmpty'));
            if(canvasCore.canvasId === startCanvasId) notifySmartImageCompletion(`runninghub:${taskId}`, data, {genericMedia:true});
            return urls;
        }
        if(data.status === 'FAILED') throw new Error(data.failReason || tr('smart.rhFailed'));
    }
    throw new Error(tr('smart.rhTimeout'));
}

function projectVideoSizeForRun(runSettings=settings){
    const ratio = runSettings.videoAspect || '16:9';
    const base = {
        '16:9':[1280,720], '9:16':[720,1280], '1:1':[720,720],
        '4:3':[960,720], '3:4':[720,960], '21:9':[1280,544], '9:21':[544,1280]
    }[ratio] || [1280,720];
    const resolution = String(runSettings.videoResolution || '720p').toLowerCase();
    const scale = resolution === '480p' ? 2 / 3 : resolution === '1080p' ? 1.5 : 1;
    const width = Math.max(64, Math.round(base[0] * scale / 8) * 8);
    const height = Math.max(64, Math.round(base[1] * scale / 8) * 8);
    return {width, height, size:`${width}x${height}`};
}

function projectVideoNotSubmitted(message=''){
    const error = new Error(message);
    error.smartVideoNotSubmitted = true;
    return error;
}

async function postProjectVideoTask(projectId, payload, {acknowledged=false, confirmCharge, isCurrent}={}){
    const url = `/api/project-library/${encodeURIComponent(projectId)}/video-generation-tasks`;
    let mayAsk = !acknowledged;
    let deliveryRetry = false;
    while(true){
        if(canvas?.versionRestoreRequiresReload || (isCurrent && !isCurrent())) throw projectVideoNotSubmitted();
        const body = JSON.stringify(acknowledged ? {...payload, acknowledge_possible_charge:true} : payload);
        let response;
        let data;
        try {
            response = await fetch(url, {
                method:'POST', headers:{'Content-Type':'application/json'}, body,
                signal:AbortSignal.timeout(30000)
            });
            data = await response.json();
            if(response.ok && data?.task_id) return data;
        } catch(error){
            if(!deliveryRetry) console.warn('[generation-tasks] 视频登记响应中断，按原键核对', error);
        }
        if(response && !response.ok && response.status < 500){
            const detail = data?.detail;
            if(response.status === 409 && detail?.code === 'video_generation_node_active'){
                throw projectVideoNotSubmitted(tr('smart.projectVideoAlreadyRunning'));
            }
            if(response.status === 409 && detail?.code === 'video_submission_unknown' && mayAsk && confirmCharge){
                mayAsk = false;
                if(!await confirmCharge(detail)) throw projectVideoNotSubmitted();
                acknowledged = true;
                deliveryRetry = false;
                continue;
            }
            throw projectVideoNotSubmitted(apiErrorMessage(data, tr('smart.errRunFailed')));
        }
        if(deliveryRetry) throw projectVideoNotSubmitted(tr('smart.projectVideoSubmissionUnverified'));
        deliveryRetry = true;
        // Recheck the same key, but never reuse consent to authorize a second POST.
        acknowledged = false;
        await sleep(250);
    }
}

async function runApiVideoGeneration(prompt, refs, runSettings=settings, resultNode=null, runOptions={}){
    if(!runSettings.videoModel) throw new Error(tr('smart.errNoVideoModel'));
    if(canvas?.format === 'firefly-canvas-v1'){
        if(!resultNode?.id) throw new Error(tr('smart.projectVideoMissingResult'));
        const projectId = canvas.project_id || canvas.project || canvasCore.canvasId;
        const runId = runOptions.run_id || uid('run');
        const idempotencyKey = runOptions.idempotency_key || `video:${runId}`;
        const isCurrent = () => (canvas?.project_id || canvas?.project || canvasCore.canvasId) === projectId
            && canvasState.nodes.some(node => node.id === resultNode.id);
        if(!await flushProjectCanvasBeforeGeneration()){
            if(!isCurrent()) throw projectVideoNotSubmitted();
            const replay = {prompt, refs, runSettings, projectId, run_id:runId, idempotency_key:idempotencyKey};
            // #544: a delayed save preserves intent identity, never charge consent.
            queueSmartPendingActionResume('video', resultNode.id, live => canvasCore.resumeSavedProjectVideo(live, replay, {replaying:true}), replay);
            const pendingError = new Error(tr('smart.canvasVideoPendingAfterSave'));
            pendingError.smartSavePendingResume = true;
            toast(pendingError.message);
            throw pendingError;
        }
        const projectRefs = (refs || []).filter(ref => ['image','video','audio'].includes(canvasCore.mediaKindForItem(ref)));
        if(!isCurrent()) throw projectVideoNotSubmitted();
        const ownedRefs = await Promise.all(projectRefs.map(ref => canvasCore.importProjectMediaReference(ref)));
        if(ownedRefs.some(item => !item?.asset_id)) throw new Error(tr('smart.videoRefsNotInProject'));
        const size = projectVideoSizeForRun(runSettings);
        const payload = {
            prompt,
            routing_mode:(runSettings.engine === 'volcengine' || runSettings.videoRoutingMode === 'manual') ? 'manual' : 'auto',
            provider_id:(runSettings.engine === 'volcengine' || runSettings.videoRoutingMode === 'manual') ? (runSettings.videoProvider || '') : '',
            model:(runSettings.engine === 'volcengine' || runSettings.videoRoutingMode === 'manual') ? (runSettings.videoModel || '') : '',
            size:size.size,
            width:size.width,
            height:size.height,
            aspect_ratio:runSettings.videoAspect || '16:9',
            resolution:runSettings.videoResolution || '',
            duration:Math.max(1, Math.min(600, Number(runSettings.videoDuration) || 5)),
            quality:runSettings.videoQuality || runSettings.quality || 'auto',
            n:1,
            seed:Number.isFinite(Number(runSettings.videoSeed)) ? Number(runSettings.videoSeed) : null,
            enhance_prompt:Boolean(runSettings.videoEnhancePrompt),
            enable_upsample:Boolean(runSettings.videoEnableUpsample),
            watermark:Boolean(runSettings.videoWatermark),
            camera_fixed:Boolean(runSettings.videoCameraFixed),
            return_last_frame:Boolean(runSettings.videoReturnLastFrame),
            generate_audio:Boolean(runSettings.videoGenerateAudio),
            image_reference_asset_ids:ownedRefs.filter(item => canvasCore.mediaKindForItem(item) === 'image').map(item => item.asset_id),
            video_reference_asset_ids:ownedRefs.filter(item => canvasCore.mediaKindForItem(item) === 'video').map(item => item.asset_id),
            audio_reference_asset_ids:ownedRefs.filter(item => canvasCore.mediaKindForItem(item) === 'audio').map(item => item.asset_id),
            media_type:'video',
            result_node_id:resultNode.id,
            run_id:runId,
            idempotency_key:idempotencyKey,
            base_revision:Number(canvas.revision || 0)
        };
        const task = await postProjectVideoTask(projectId, payload, {
            ...runOptions, isCurrent:() => isCurrent() && (!runOptions.canSubmit || runOptions.canSubmit())
        });
        if(!isCurrent()) throw projectVideoNotSubmitted();
        return {taskIds:[task.task_id].filter(Boolean), status:task.status, count:1, providerId:task.route?.provider_id || '', model:task.route?.model || '', route:task.route, projectRevision:task.project_revision, registeredNode:task.registered_node, kind:'video'};
    }
    try {
        const uploadedRefs = applyUploadedUrlsToSmartRefs(refs, runSettings);
        const trustedMode = Boolean(runSettings.videoTrustedAsset);
        const trustedSource = trustedMode ? (['library','cloud','manual'].includes(runSettings.videoTrustedSource) ? runSettings.videoTrustedSource : 'library') : 'none';
        // 仅「素材库链接」来源才走 asset:// 认证地址 + 后端可信素材路由；上传云端/手动网址走普通直链。
        const useAssetUris = trustedSource === 'library';
        const targetPlatform = videoProviderPlatform(runSettings.videoProvider || '');
        let mismatchedAsset = false;
        const effUrl = ref => {
            const uris = (ref && ref.asset_uris && typeof ref.asset_uris === 'object') ? ref.asset_uris : null;
            if(useAssetUris && uris && Object.keys(uris).length){
                // asset:// 与平台绑定：取当前视频平台对应的认证地址；该素材没注册到这个平台就回退本地 url
                if(targetPlatform && uris[targetPlatform]) return uris[targetPlatform];
                mismatchedAsset = true;
            }
            return ref?.url;
        };
        const refImages = imageRefsOnly(uploadedRefs).map((ref, i) => {
            const item = {url:effUrl(ref), name:ref.name || `图${i + 1}`};
            if(runSettings.videoUseFrameRoles){
                if(i === 0) item.role = 'first_frame';
                else if(i === 1) item.role = 'last_frame';
            }
            return item;
        });
        const manualVideo = manualSmartVideoLink(runSettings)?.url || '';
        const refVideos = manualVideo ? manualSmartMediaLinks(runSettings).map(item => item.url).filter(Boolean) : videoRefsOnly(uploadedRefs).map(ref => effUrl(ref)).filter(Boolean);
        const refAudios = audioRefsOnly(uploadedRefs).map(ref => effUrl(ref)).filter(Boolean).slice(0, 3);
        const videoSize = projectVideoSizeForRun(runSettings);
        if(mismatchedAsset) toast(tr('smart.assetPlatformMismatch'));
        const payload = {
            prompt,
            provider_id: runSettings.videoProvider || '',
            model: runSettings.videoModel || 'veo3-fast',
            size:videoSize.size,
            width:videoSize.width,
            height:videoSize.height,
            duration: Math.max(1, Math.min(60, Number(runSettings.videoDuration) || 5)),
            aspect_ratio: runSettings.videoAspect || '16:9',
            resolution: runSettings.videoResolution || '',
            quality:runSettings.videoQuality || runSettings.quality || 'auto',
            media_type:'video',
            images: refImages,
            videos: refVideos,
            audios: refAudios,
            enhance_prompt: Boolean(runSettings.videoEnhancePrompt),
            enable_upsample: Boolean(runSettings.videoEnableUpsample),
            watermark: Boolean(runSettings.videoWatermark),
            camerafixed: Boolean(runSettings.videoCameraFixed),
            return_last_frame: Boolean(runSettings.videoReturnLastFrame),
            generate_audio: Boolean(runSettings.videoGenerateAudio),
            multimodal: Boolean(runSettings.videoMultimodal),
            trusted_asset: useAssetUris
        };
        const result = await fetch('/api/canvas-video', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify(payload)
        }).then(async r => { if(!r.ok) throw new Error(await smartResponseErrorMessage(r, tr('smart.errRunFailed'))); return r.json(); });
        return resultMediaUrls(result);
    } finally {
        transientSmartCloudLinks = [];
    }
}

function smartPendingTasks(node){
    if(!node || !Array.isArray(node.pendingTasks)) return [];
    // 局部编辑收据由项目刷新对账，不属于生成状态轮询。
    return node.pendingTasks.filter(task => task?.taskId && task.kind !== 'local-edit');
}

function projectImageTaskUrl(taskId){
    const projectId = canvas?.project_id || canvas?.project || canvasCore.canvasId;
    const tid = String(taskId || '');
    if(canvas?.format === 'firefly-canvas-v1' && tid.startsWith('project_img_')){
        return `/api/project-library/${encodeURIComponent(projectId)}/image-generation-tasks/${encodeURIComponent(taskId)}`;
    }
    if(canvas?.format === 'firefly-canvas-v1' && tid.startsWith('project_vid_')){
        return `/api/project-library/${encodeURIComponent(projectId)}/video-generation-tasks/${encodeURIComponent(taskId)}`;
    }
    return `/api/canvas-image-tasks/${encodeURIComponent(taskId)}`;
}

class ImageTaskRecoverSignal extends Error {
    constructor(info){
        const data = info || {};
        super(data.message || tr('smart.taskNotLostLater'));
        this.imageTaskRecover = true;
        this.taskId = data.taskId || data.task_id || '';
        this.recoverTaskId = data.recoverTaskId || data.upstream_task_id || data.task_id || '';
        this.providerId = data.providerId || data.provider_id || '';
        this.kind = data.kind || 'image';
    }
}

function extractUpstreamTaskId(text){
    const match = String(text || '').match(/(?:task_id|taskId|task id)\s*[=:：]\s*([A-Za-z0-9_.:-]+)/i);
    return match ? match[1] : '';
}

function providerIdForSmartTask(node, task){
    // #349：末尾那个 || 'comfly' 拿掉了。查的是已有任务，猜一个服务商只会得到「任务不存在」，
    // 情原不查、说清楚原因，也不能拿别家的接口去查别家的任务。
    return task?.providerId || node?.runSettings?.provider_id || settings.provider_id || '';
}

async function fetchImageTaskQuery(providerId, taskId){
    if(!String(providerId || '').trim()){
        throw new Error('不知道这条任务属于哪家服务商，没法查询。请在该节点重新选定服务商后再查询。');
    }
    return fetch('/api/image-task-query', {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({provider_id:providerId, task_id:taskId})
    }).then(async r => {
        if(!r.ok) throw new Error(await r.text());
        return r.json();
    });
}

function applyResultReferenceNote(targetNode, result){
    // #493 §4.4：节点镜像最新一次任务的压缩标注；新结果没带就是没压缩，清掉旧文案。
    if(!targetNode) return;
    const note = String((result && result.reference_note) || (result && result.history_record && result.history_record.reference_note) || '');
    if(note) targetNode.reference_note = note;
    else delete targetNode.reference_note;
}

function projectImageFailureScope(projectId=canvas?.project_id || canvas?.project || canvas?.id || ''){
    let scope = smartProjectImageFailureScopes.get(projectId);
    if(!scope){
        scope = {byNode:new Map(), checked:new Set(), reads:new Map(), dismissed:new Set(), candidates:new Map(), queued:[],
            receipts:new Map(), retirements:new Map(), partialActions:new Map(), retries:new Map(), renderQueued:false};
        smartProjectImageFailureScopes.set(projectId, scope);
    }
    return scope;
}

function smartImageReceiptTaskKey(nodeId, taskId){
    return JSON.stringify([nodeId, taskId]);
}

function smartImageHistoryReceipt(record){
    const taskId = smartHistoryTaskId(record);
    const nodeId = record?.result_node_id;
    const historyId = record?.id;
    const isImageReceipt = taskId.startsWith('project_img_') || Boolean(taskId && record?.download_generation);
    if(!nodeId || !historyId || !isImageReceipt || record?.status === 'pending') return null;
    return {key:smartImageReceiptTaskKey(nodeId, taskId), nodeId, taskId, historyId,
        generation:String(record.download_generation || ''), record};
}

function smartImageReceiptFence(scope, nodeId, taskId){
    const key = smartImageReceiptTaskKey(nodeId, taskId);
    const retirement = scope.retirements.get(key);
    const allowed = !retirement?.absent;
    return () => allowed && !canvas?.versionRestoreRequiresReload && projectImageFailureScope() === scope
        && scope.retirements.get(key) === retirement;
}

function reconcileSmartImageHistory({view, projectId, previousCanvas, nextCanvas, acceptedDeletedHistoryIds = [], journal}){
    const scope = projectImageFailureScope(projectId);
    const previous = Array.isArray(previousCanvas?.history) ? previousCanvas.history : null;
    const next = Array.isArray(nextCanvas?.history) ? nextCanvas.history : null;
    const readableNext = next && !nextCanvas.history_unavailable;
    const accepted = new Set(acceptedDeletedHistoryIds);
    // A skipped revision could have hit the retention cap before the next read. Absence alone is not proof in that case.
    const provesRemoval = previous && readableNext && !previousCanvas.history_unavailable
        && previous.length < 5000 && next.length < 5000 && Number(previousCanvas.revision) > 0
        && Number(nextCanvas.revision) === Number(previousCanvas.revision) + 1;
    const index = history => new Map((history || []).map(smartImageHistoryReceipt).filter(Boolean).map(receipt => [receipt.key, receipt]));
    const before = previousCanvas?.history_unavailable ? new Map() : index(previous);
    const after = readableNext ? index(next) : new Map();
    for(const [key, receipt] of before) scope.receipts.set(key, receipt);
    const explicit = [...scope.receipts.values(), ...index(view?.history).values()].filter(receipt => accepted.has(receipt.historyId));
    const candidates = new Map([...explicit.map(receipt => [receipt.key, receipt]), ...before]);
    const retiredHistoryIds = new Set();
    const projectedFailures = canvasData => new Set((canvasData?.nodes || []).flatMap(node =>
        (node.failedGenerationTasks || []).map(task => smartImageReceiptTaskKey(node.id, task.taskId))));
    const previousFailures = projectedFailures(previousCanvas);
    const nextFailures = projectedFailures(nextCanvas);
    const removedFailures = new Set();
    for(const [key, receipt] of candidates){
        const replacement = after.get(key);
        const replaced = replacement && (replacement.historyId !== receipt.historyId || (replacement.generation !== receipt.generation
            && (replacement.record.download_restored === true || (replacement.generation && receipt.generation))));
        if(!replaced && (replacement || (!accepted.has(receipt.historyId) && !(provesRemoval && before.has(key))))) continue;
        if(!replaced && readableNext && next.some(row => row?.id === receipt.historyId)) continue;
        const already = scope.retirements.get(key);
        if(already?.absent && !replacement && already.receipt.historyId === receipt.historyId && already.receipt.generation === receipt.generation) continue;
        retiredHistoryIds.add(receipt.historyId);
        const failureRemoved = !replacement && readableNext && receipt.record.type === 'online-image'
            && receipt.record.status === 'failed' && previousFailures.has(key) && !nextFailures.has(key);
        if(failureRemoved) removedFailures.add(key);
        scope.retirements.set(key, {receipt, absent:!replacement, failureRemoved});
        const read = scope.reads.get(key);
        if(read?.timer !== null && read?.timer !== undefined) clearTimeout(read.timer);
        scope.reads.delete(key);
        scope.checked.delete(key);
        scope.dismissed.delete(key);
        scope.candidates.delete(key);
        scope.partialActions.delete(key);
        if(scope.retries.get(receipt.nodeId)?.taskId === receipt.taskId) scope.retries.delete(receipt.nodeId);
        scope.byNode.get(receipt.nodeId)?.delete(receipt.taskId);
    }
    scope.queued = scope.queued.filter(task => scope.candidates.has(smartImageReceiptTaskKey(task.nodeId, task.taskId)));
    for(const [key, receipt] of after){
        scope.receipts.set(key, receipt);
        const retired = scope.retirements.get(key);
        if(retired?.absent) retired.absent = false;
    }
    const possiblyRecoverable = task => task.submissionUnknown || task.canRecover || task.recoverTaskId || task.retryable;
    const keepFailure = (nodeId, task) => !removedFailures.has(smartImageReceiptTaskKey(nodeId, task.taskId)) || possiblyRecoverable(task);
    if(retiredHistoryIds.size) journal?.rewriteDeltas(delta => ({...delta, changes:delta.changes.map(change => {
        const [collection, selector, field] = change.path;
        if(collection !== 'nodes' && collection !== 'history') return change;
        const next = {...change};
        for(const side of ['before', 'after']){
            const value = change[side];
            if(collection === 'history' && change.path.length === 1 && Array.isArray(value)){
                next[side] = value.filter(record => !retiredHistoryIds.has(record.id));
            }else if(field === 'failedGenerationTasks' && Array.isArray(value)){
                next[side] = value.filter(task => keepFailure(selector.id, task));
            }else if(collection === 'nodes' && change.path.length === 2 && Array.isArray(value?.failedGenerationTasks)){
                next[side] = {...value, failedGenerationTasks:value.failedGenerationTasks.filter(task => keepFailure(selector.id, task))};
            }
        }
        return next;
    }).filter(change => change.beforePresent !== change.afterPresent || !smartCanvasDataEqual(change.before, change.after))}));
    if(retiredHistoryIds.size) window.canvasResultRetrieval?.retireHistory?.(projectId, retiredHistoryIds);
    // A local overlay cannot recreate a projection that the canonical transaction removed.
    const prune = currentView => {
        if(!currentView) return;
        if(Array.isArray(currentView.history)){
            currentView.history = currentView.history.flatMap(record => {
                const key = smartImageReceiptTaskKey(record?.result_node_id, smartHistoryTaskId(record));
                const retired = scope.retirements.get(key);
                if(!retired) return [record];
                if(retired.absent) return [];
                const replacement = after.get(key);
                return replacement && (record.id !== replacement.historyId || String(record.download_generation || '') !== replacement.generation)
                    ? [hydrateProjectMediaReferences(replacement.record)] : [record];
            });
        }
        for(const node of currentView.nodes || []){
            if(!Array.isArray(node.failedGenerationTasks)) continue;
            node.failedGenerationTasks = node.failedGenerationTasks.filter(task => {
                const key = smartImageReceiptTaskKey(node.id, task.taskId);
                const retired = scope.retirements.get(key);
                return !retired?.absent || !retired.failureRemoved || nextFailures.has(key) || possiblyRecoverable(task);
            });
        }
    };
    prune(view);
    return prune;
}

function projectImageFailureState(scope, nodeId){
    let tasks = scope.byNode.get(nodeId);
    if(!tasks) scope.byNode.set(nodeId, tasks = new Map());
    return tasks;
}

function latestSmartImageFailure(node, candidates){
    const needsRegeneration = node?.resultDeleted === true || node?.needsRegeneration === true;
    const projected = needsRegeneration ? new Set((Array.isArray(node.failedGenerationTasks) ? node.failedGenerationTasks : []).map(task => task.taskId)) : null;
    let latest = null;
    for(const task of candidates){
        // #639: ordinary history alone cannot prove a new failure after the result was deleted.
        if(projected && task.fromHistory && !projected.has(task.taskId)
            && !task.submissionUnknown && !task.canRecover && !task.statusUnavailable) continue;
        if(!latest || (task.at || 0) >= (latest.at || 0)) latest = task;
    }
    // 节点投影只存 taskId/error/at，「服务商已确认失败」的证据在同一任务的页面内存或历史条目里。
    // 只取时间最新的一条会让提交页显示「无需取回」、刷新后同一笔失败少这一句（#639 要求 A/B/刷新一致）。
    // 证据只认同一个 taskId；可能已扣费的条目不套用。
    if(latest && !latest.confirmedFailure && !latest.submissionUnknown
        && candidates.some(task => task.taskId === latest.taskId && task.confirmedFailure)) latest = {...latest, confirmedFailure:true};
    return latest;
}

function smartFailedGenerationTasks(node, {all = false} = {}){
    const scope = projectImageFailureScope();
    const local = Array.isArray(node?.failedGenerationTasks) ? node.failedGenerationTasks : [];
    const candidates = [...local, ...(scope.byNode.get(node?.id)?.values() || [])].filter(task =>
        !String(task.taskId || '').startsWith('project_vid_') && !scope.dismissed.has(smartImageReceiptTaskKey(node?.id, task.taskId)));
    if(all) return candidates;
    const latest = latestSmartImageFailure(node, candidates);
    return latest ? [latest] : [];
}

function smartProjectImageRecoveries(node){
    return [...(projectImageFailureScope().byNode.get(node?.id)?.values() || [])]
        .filter(task => task.canRecover === true || task.statusUnavailable).sort((a, b) => b.at - a.at);
}

function clearSmartFailedGenerationTasks(node){
    const scope = projectImageFailureScope();
    // 关闭失败卡不等于放弃原单；连尚在队列里的历史任务也只隐藏卡，保留逐条取回。
    for(const task of node.failedGenerationTasks || []) scope.dismissed.add(smartImageReceiptTaskKey(node.id, task.taskId));
    for(const taskId of scope.byNode.get(node.id)?.keys() || []) scope.dismissed.add(smartImageReceiptTaskKey(node.id, taskId));
    for(const [key, task] of scope.candidates){
        if(task.nodeId === node.id) scope.dismissed.add(key);
    }
    node.failedGenerationTasks = [];
}

function smartPartialBatch(node){
    const images = node?.images || [];
    if(!images.length) return null;
    const history = canvas?.history || [];
    const record = history.find(log => log?.result_node_id === node.id && log.type === 'online-image'
        && (log.status === 'partial_failed' || (log.status === 'failed' && log.submission_unknown === true && log.partial_generation === true))
        && Array.isArray(log.outputs) && log.outputs.some(item => item?.output_id && images.some(image => image?.output_id === item.output_id)));
    if(!record) return null;
    const taskId = smartHistoryTaskId(record);
    const retryKey = `retry:${taskId}`;
    const count = Number(record.request_payload?.n ?? record.candidate_outcomes?.length);
    if(!taskId.startsWith('project_img_') || !Number.isInteger(count) || count < 2 || count > 8) return null;
    const scope = projectImageFailureScope();
    const child = history.find(log => log?.result_node_id === node.id && log.idempotency_key === retryKey);
    const pending = smartPendingTasks(node);
    const isRetry = task => task.idempotencyKey === retryKey || (child && task.taskId === smartHistoryTaskId(child));
    const retryActive = pending.some(isRetry) || child?.status === 'pending';
    if(node.queued || pending.some(task => !isRetry(task)) || (node.pending && !retryActive)) return null;

    const unknown = record.submission_unknown === true;
    const rows = Array.isArray(record.candidate_outcomes) ? record.candidate_outcomes : [];
    const byIndex = new Map(rows.map(row => [row?.candidate_index, row]));
    const indexes = new Map(images.flatMap((item, index) => item?.output_id ? [[item.output_id, index]] : []));
    const slots = Array.from({length:count}, (_, index) => ({index, imageIndex:-1, row:byIndex.get(index)}));
    const used = new Set();
    function place(index, id){
        const slot = slots[index];
        const imageIndex = indexes.get(id);
        if(slot?.imageIndex === -1 && imageIndex !== undefined && !used.has(imageIndex)){
            slot.imageIndex = imageIndex;
            used.add(imageIndex);
        }
    }
    for(const slot of slots){
        if(Array.isArray(slot.row?.output_ids)) for(const id of slot.row.output_ids) place(slot.index, id);
    }
    for(const item of [...record.outputs, ...(Array.isArray(child?.outputs) ? child.outputs : [])]){
        if(Number.isInteger(item?.candidate_index)) place(item.candidate_index, item.output_id);
    }
    // An uncertain legacy record may lack reliable positions. Keep the recorded order for its saved images.
    if(unknown) for(const item of record.outputs){
        if(!Number.isInteger(item?.candidate_index)) place(slots.find(slot => slot.imageIndex === -1)?.index, item?.output_id);
    }
    const eligible = slot => slot.imageIndex < 0 && ['not_sent', 'failed'].includes(slot.row?.status)
        && slot.row.possible_charge === false && slot.row.retry_eligible === true
        && Array.isArray(slot.row.output_ids) && !slot.row.output_ids.length;
    for(const slot of slots) slot.retryEligible = eligible(slot);
    const missing = slots.filter(slot => slot.retryEligible).length;
    const retryCount = !unknown && !child && missing > 0 && missing === record.retry_missing_count ? missing : 0;
    const key = smartImageReceiptTaskKey(node.id, taskId);
    const busy = retryActive || scope.partialActions.has(key);
    const abandoned = unknown && scope.dismissed.has(key);
    const recovery = scope.byNode.get(node.id)?.get(taskId);
    // The first surviving original output owns the vacant cells' geometry even
    // after a retry fills them with results of a different aspect ratio.
    const originalIds = new Set(record.outputs.map(item => item?.output_id).filter(Boolean));
    const firstSaved = images.find(image => originalIds.has(image?.output_id));
    const slotImages = slots.map(slot => {
        const image = images[slot.imageIndex];
        return originalIds.has(image?.output_id) ? image : firstSaved;
    });
    return {taskId, retryKey, slots, slotImages, used, retryCount, busy, unknown, abandoned, recovery};
}

async function actOnSmartPartialBatch(nodeId, taskId, action){
    const scope = projectImageFailureScope();
    const isCurrent = smartImageReceiptFence(scope, nodeId, taskId);
    const live = () => canvasState.nodes.find(node => node.id === nodeId);
    const current = () => {
        if(!isCurrent()) return null;
        const batch = smartPartialBatch(live());
        return batch?.taskId === taskId ? batch : null;
    };
    const batch = current();
    if(!batch || batch.busy) return;
    if(action === 'recover'){
        if(batch.unknown && !batch.abandoned) await querySmartImageTaskNow(nodeId, taskId);
        return;
    }
    const abandon = action === 'abandon';
    if(abandon ? !batch.unknown || batch.abandoned : (action !== 'retry' || !batch.retryCount)) return;
    const key = smartImageReceiptTaskKey(nodeId, taskId);
    const actions = scope.partialActions;
    const actionOwner = {};
    actions.set(key, actionOwner);
    try {
        const approved = await window.ffDialog?.ask({
            title:tr(abandon ? 'smart.abandonUnknownTitle' : 'smart.partialRetryTitle'),
            message:abandon ? tr('smart.partialAbandonCharge') : canvasCore.trf('smart.partialRetryCharge', {n:batch.retryCount}),
            confirmText:abandon ? tr('smart.savedSubmissionAbandon') : canvasCore.trf('smart.partialRetryCount', {n:batch.retryCount}),
            cancelText:tr('common.cancel'),
            danger:true,
        });
        const next = current();
        if(approved !== true || !next) return;
        if(abandon){
            // Abandon the local follow-up, not the original provider charge, history or saved images.
            if(next.unknown) scope.dismissed.add(key);
            return;
        }
        if(next.retryCount !== batch.retryCount) return;
        const url = projectImageTaskUrl(taskId);
        const response = await fetch(`${url}/retry`, {method:'POST'});
        const task = await response.json();
        if(!response.ok || !task.task_id || task.idempotency_key !== batch.retryKey){
            throw new Error(tr('smart.recoverSubmitFailed'));
        }
        if(!current()) return;
        if(['succeeded', 'partial_failed', 'failed', 'timeout', 'cancelled'].includes(task.status)){
            // Idempotent replay may return a terminal receipt with no pending marker to adopt.
            await pollSmartCanvasTask(task.task_id, {nodeId, isCurrent});
        }else{
            await resumeSmartGenerationSubmission(live(), {idempotencyKey:batch.retryKey, count:batch.retryCount}, {task, reconnect:true, isCurrent});
        }
    } catch (error) {
        if(current()) toast((error?.message || tr('smart.recoverSubmitFailed')).slice(0, 160));
    } finally {
        if(actions.get(key) === actionOwner){
            actions.delete(key);
            if(isCurrent()) canvasCore.render();
        }
    }
}

// #682：服务商已完成、只是原图没取回的槽位不带 submission_unknown，但仍可凭回执重新取回。
function retrievableImageRecord(record){
    return ['failed', 'timeout', 'partial_failed'].includes(record?.status) && Object.values(record.image_poll?.slots || {})
        .some(slot => slot?.completed === true && slot.task_id && !slot.settled && !slot.failure);
}

function shouldShowImageFailureConfirmation(failure){
    // Neither a local admission failure (#684) nor an empty successful reply (#698) proves provider rejection;
    // an expired or unrefunded #720 result was or may have been charged, so "no result to retrieve" would mislead.
    return !['IMAGE_SUBMIT_NOT_SENT', 'REFERENCE_TOO_LARGE', 'IMAGE_EMPTY_RESPONSE', 'RESULT_EXPIRED', 'CHARGE_UNCERTAIN']
        .includes(failure?.code);
}

function isConfirmedImageFailure(task){
    // Retaining the original ID does not imply a recoverable result after a bound terminal rejection.
    return task.status === 'failed' && !task.termination_reason
        && task.submission_unknown !== true && task.can_recover !== true && !retrievableImageRecord(task)
        && ((!task.upstream_task_id && !task.bound_image_poll)
            || (task.submission_unknown === false && task.bound_image_poll === true));
}

function resumeSmartProjectImageFailures(){
    const scope = canvas?.format === 'firefly-canvas-v1' ? projectImageFailureScope() : null;
    if(scope !== activeSmartImageHistoryScope){
        for(const read of activeSmartImageHistoryScope?.reads.values() || []){
            clearTimeout(read.timer);
            read.timer = null;
        }
        activeSmartImageHistoryScope = scope;
    }
    if(!scope) return;
    const owners = new Map(canvasState.nodes.map(node => [node.id, node]));
    const candidates = new Map();
    let removed = false;
    for(const record of canvas.history || []){
        const owner = owners.get(record?.result_node_id);
        const taskId = smartHistoryTaskId(record);
        if(!owner || !taskId.startsWith('project_img_')) continue;
        const failed = ['failed', 'timeout', 'partial_failed'].includes(record.status);
        const task = {nodeId:owner.id, taskId, error:record.error,
            at:Number(record.completed_at || record.createdAt || record.created_at || 0)};
        const key = smartImageReceiptTaskKey(owner.id, taskId);
        if(scope.retirements.get(key)?.absent) continue;
        const current = scope.byNode.get(owner.id)?.get(taskId);
        const pending = smartPendingTasks(owner).some(item => item.taskId === taskId);
        // Typed server history is sufficient only when it proves a terminal failure without an original to retrieve.
        if(!pending && record.type === 'online-image' && isConfirmedImageFailure(record)
            && Array.isArray(record.outputs) && !record.outputs.length){
            const reason = confirmedImageFailureReason(record.error, record.failure);
            const confirmedFailure = shouldShowImageFailureConfirmation(record.failure);
            if(!current || Boolean(current.confirmedFailure) !== confirmedFailure || (current.fromHistory && current.error !== reason)){
                projectImageFailureState(scope, owner.id).set(taskId, {
                    ...task, error:reason, confirmedFailure, fromHistory:true
                });
                scheduleSmartImageHistoryRender(scope);
            }
            continue;
        }
        const recoverable = record.submission_unknown === true || retrievableImageRecord(record);
        if(!failed || !recoverable || current?.confirmedFailure){
            if((!failed || current?.fromHistory || current?.confirmedFailure) && scope.byNode.get(owner.id)?.delete(taskId)) removed = true;
            if(current?.confirmedFailure && recoverable) scope.checked.delete(key);
        }
        if(!failed || !recoverable || pending) continue;
        candidates.set(key, task);
    }
    scope.candidates = candidates;
    scope.queued = [...candidates].filter(([key]) => !scope.checked.has(key)).map(([, task]) => task).sort((a, b) => a.at - b.at);
    if(removed) scheduleSmartImageHistoryRender(scope);
    drainSmartImageHistoryStatusReads();
}

function smartImageHistoryScopeIsCurrent(scope){
    return scope && activeSmartImageHistoryScope === scope && canvas?.format === 'firefly-canvas-v1'
        && projectImageFailureScope() === scope;
}

function scheduleSmartImageHistoryRender(scope){
    if(scope.renderQueued) return;
    scope.renderQueued = true;
    void Promise.resolve().then(() => {
        scope.renderQueued = false;
        if(smartImageHistoryScopeIsCurrent(scope)) canvasCore.render();
    });
}

function drainSmartImageHistoryStatusReads(){
    const scope = activeSmartImageHistoryScope;
    if(!smartImageHistoryScopeIsCurrent(scope)) return;
    while(scope.queued.length && activeSmartImageHistoryStatusReads < SMART_IMAGE_HISTORY_STATUS_LIMIT){
        const task = scope.queued.pop();
        const key = smartImageReceiptTaskKey(task.nodeId, task.taskId);
        if(scope.checked.has(key) || !scope.candidates.has(key)) continue;
        let read = scope.reads.get(key);
        if(!read) scope.reads.set(key, read = {attempts:0, inFlight:false, retryAt:0, timer:null});
        if(read.inFlight || read.timer !== null) continue;
        if(read.attempts >= SMART_IMAGE_HISTORY_STATUS_ATTEMPTS){
            // 状态未知时只允许用户取回原单，不能把读取失败当作可重新计费的依据。
            showSmartImageHistoryFailure(scope, task, {statusUnavailable:true, submissionUnknown:true, error:tr('smart.queryFailed')});
            continue;
        }
        const delay = read.retryAt - performance.now();
        if(delay > 0){
            read.timer = setTimeout(() => {
                read.timer = null;
                if(!smartImageHistoryScopeIsCurrent(scope) || scope.reads.get(key) !== read) return;
                const current = scope.candidates.get(key);
                if(!current) return;
                scope.queued.push(current);
                drainSmartImageHistoryStatusReads();
            }, delay);
            continue;
        }
        read.attempts++;
        read.inFlight = true;
        activeSmartImageHistoryStatusReads++;
        void readSmartImageHistoryStatus(scope, key, projectImageTaskUrl(task.taskId), read).finally(() => {
            read.inFlight = false;
            activeSmartImageHistoryStatusReads--;
            const current = scope.candidates.get(key);
            if(smartImageHistoryScopeIsCurrent(scope) && current && scope.reads.get(key) === read && !scope.checked.has(key)) scope.queued.push(current);
            drainSmartImageHistoryStatusReads();
        });
    }
}

async function readSmartImageHistoryStatus(scope, key, taskUrl, read){
    let body;
    try {
        // 收据归服务端：历史扫描只读本地状态，不能隐式查询上游。
        const response = await fetch(`${taskUrl}?recover=0`);
        if(response.status === 404) body = null;
        else if(response.ok){
            const data = await response.json();
            if(typeof data?.status === 'string' && data.status.trim()) body = data;
        }
    } catch {
        // #348：网络错误和不可解析的响应都不证明原单已结算；用退避和耗尽提示处理。
    }
    const current = scope.candidates.get(key);
    if(!smartImageHistoryScopeIsCurrent(scope) || !current || scope.reads.get(key) !== read || scope.checked.has(key)) return;
    if(body === undefined){
        read.retryAt = performance.now() + SMART_IMAGE_HISTORY_BACKOFF_MS * 2 ** (read.attempts - 1);
        return;
    }
    scope.checked.add(key);
    scope.reads.delete(key);
    if((body?.submission_unknown !== true && body?.can_recover !== true)
        || !['failed', 'timeout', 'partial_failed'].includes(body.status)) return;
    showSmartImageHistoryFailure(scope, current, {canRecover:body.can_recover === true,
        submissionUnknown:body.submission_unknown === true, error:body.error || current.error});
}

function showSmartImageHistoryFailure(scope, task, details){
    const tasks = projectImageFailureState(scope, task.nodeId);
    if(tasks.has(task.taskId)) return;
    tasks.set(task.taskId, {...task, ...details, fromHistory:true});
    scheduleSmartImageHistoryRender(scope);
}

async function querySmartImageTaskNow(nodeId, localTaskId){
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if(!node) return;
    const scope = projectImageFailureScope();
    const paidTasks = scope.byNode.get(nodeId);
    const paid = paidTasks?.get(localTaskId);
    if(paid && paid.canRecover !== true && !paid.statusUnavailable) return;
    const task = paid || smartPendingTasks(node).find(item => item.taskId === localTaskId)
        || canvasCore.smartRecoverableImageTask(node);
    if(!task || task.taskId !== localTaskId || task.querying) return;
    const isCurrent = smartImageReceiptFence(scope, nodeId, localTaskId);
    if(!isCurrent()) return;
    const taskUrl = projectImageTaskUrl(task.taskId);
    const projectTask = taskUrl.startsWith('/api/project-library/');
    if(paid && !projectTask) return;
    const recoverTaskId = paid ? '' : (task.recoverTaskId || extractUpstreamTaskId(task.error || ''));
    if(!paid && !recoverTaskId){
        toast(tr('smart.queryMissingTaskId'));
        return;
    }
    task.querying = true;
    canvasCore.render();
    let saveOutputs = false;
    try {
        let data;
        let completionResult;
        if(projectTask){
            // #234：项目任务用项目 GET 主动取回（?recover=1），成品以服务端画布/历史为准。
            const response = await fetch(`${taskUrl}?recover=1`);
            if(!response.ok) throw new Error(await response.text());
            const body = await response.json();
            if(!isCurrent()) return;
            const result = body.result || {};
            if(paid){
                if(typeof body.can_recover === 'boolean'){
                    paid.canRecover = body.can_recover;
                    delete paid.statusUnavailable;
                }
                const hasOutputs = result.image_items?.length || result.images?.length || result.final_node?.images?.length;
                const confirmedFailure = body.status === 'failed' && body.submission_unknown !== true && body.can_recover !== true;
                // A clicked retrieval is local feedback, even if a canvas update has already dropped the history card.
                const currentNode = canvasState.nodes.find(item => item.id === nodeId);
                if(confirmedFailure && !hasOutputs && currentNode && !currentNode.images?.length){
                    paid.fromHistory = false;
                    projectImageFailureState(scope, nodeId).set(task.taskId, paid);
                }
                // Partial recovery must adopt authoritative outputs even when another candidate failed.
                if(body.status === 'succeeded' || hasOutputs){
                    const applied = absorbProjectGenerationResult(result, task.taskId);
                    const target = canvasState.nodes.find(item => item.id === nodeId);
                    if(target && !applied?.project_node_applied && hasOutputs){
                        const outputs = result.image_items?.length ? result.image_items : (result.images?.length ? result.images : result.final_node.images);
                        finalizeSmartPendingTask(target, task.taskId, resultMediaUrls(outputs));
                        applyResultReferenceNote(target, result);
                        saveOutputs = true;
                    }
                    if(body.status === 'succeeded' || (body.status === 'partial_failed' && !body.can_recover)){
                        if(body.status === 'succeeded') notifySmartImageCompletion(taskUrl, result);
                        paidTasks.delete(task.taskId);
                        if(target?.failedGenerationTasks) target.failedGenerationTasks = target.failedGenerationTasks.filter(item => item.taskId !== task.taskId);
                        return;
                    }
                }
                paid.error = (confirmedFailure && body.error) || body.recover?.error ||
                    (body.recover?.status === 'running' ? tr('smart.taskStillGenerating') : body.error || tr('smart.errRunFailed'));
                paid.submissionUnknown = body.submission_unknown === true;
                toast(paid.submissionUnknown && body.recover?.status !== 'running'
                    ? tr('smart.submissionUnconfirmed') : paid.error.slice(0, 160));
                return;
            }
            completionResult = result;
            data = {
                status: (body.recover && body.recover.status === 'running') ? 'running' : body.status,
                images: result.images || [],
                image_items: result.image_items || [],
                reference_note: result.reference_note || (result.history_record && result.history_record.reference_note) || '',
                error: (body.recover && body.recover.error) || body.error || '',
                message: (body.recover && body.recover.status === 'running') ? (body.recover.error || tr('smart.taskStillGenerating')) : ''
            };
        } else {
            data = await fetchImageTaskQuery(providerIdForSmartTask(node, task), recoverTaskId);
        }
        if(!isCurrent()) return;
        if(['succeeded', 'partial_failed'].includes(data.status)){
            task.failed = false;
            const partial = data.status === 'partial_failed';
            const applied = partial && absorbProjectGenerationResult(completionResult, task.taskId)?.project_node_applied;
            if(!applied) finalizeSmartPendingTask(node, task.taskId, resultMediaUrls(data.image_items?.length ? data.image_items : (data.images?.length ? data.images : data)), task.kind || 'image');
            if(data.reference_note) node.reference_note = String(data.reference_note);
            node.recoveredGenerationTasks = (node.recoveredGenerationTasks || []).filter(item => item.taskId !== task.taskId);
            if(!node.recoveredGenerationTasks.length) delete node.recoveredGenerationTasks;
            saveOutputs = true;
            if(!partial && (!task.kind || task.kind === 'image') && projectImageFailureScope() === scope){
                notifySmartImageCompletion(taskUrl, completionResult || data);
            }
            return;
        }
        if(data.status === 'failed'){
            task.error = data.error || tr('smart.errRunFailed');
            toast(task.error.slice(0, 160));
        } else {
            task.error = data.message || tr('smart.taskStillGenerating');
            toast(task.error);
        }
    } catch(e){
        if(!isCurrent()) return;
        task.error = e.message || tr('smart.queryFailed');
        toast(task.error.slice(0, 160));
    } finally {
        if(isCurrent()){
            task.querying = false;
            const latest = smartPendingTasks(node).find(item => item.taskId === localTaskId);
            if(latest) latest.querying = false;
            canvasCore.render();
            if(saveOutputs) canvasCore.scheduleSave();
            else if(!paid) canvasCore.scheduleStateSave();
        }
    }
}

function smartTaskSettledByServer(taskId){
    const id = String(taskId || '');
    const stillPending = (canvasState.nodes || []).some(node => smartPendingTasks(node).some(task => task.taskId === id));
    if(stillPending) return false;
    // Only the orphan reaper: ordinary terminals must still reach the poll so callers get the result or failure.
    return (canvas?.history || []).some(log => String(log?.task_id || '') === id
        && log?.termination_reason === 'orphan_pending');
}

async function pollSmartCanvasTask(taskId, {nodeId, isCurrent} = {}){
    if(!taskId) throw new Error(tr('smart.errRunFailed'));
    const previous = activeSmartTaskPolls.get(taskId);
    if(previous?.owns()) return previous.promise;
    const statusUrl = projectImageTaskUrl(taskId);
    const ownerId = nodeId || canvasState.nodes.find(node => smartPendingTasks(node).some(task => task.taskId === taskId))?.id;
    const receiptCurrent = ownerId && String(taskId).startsWith('project_img_')
        ? smartImageReceiptFence(projectImageFailureScope(), ownerId, taskId) : null;
    const owns = () => (!isCurrent || isCurrent()) && (!receiptCurrent || receiptCurrent());
    const verify = () => {
        if(!owns()) {
            const error = new Error(tr('smart.errRunFailed'));
            error.taskSettledByServer = true;
            throw error;
        }
        if(projectImageTaskUrl(taskId) !== statusUrl) throw new Error(tr('smart.generationInputChanged'));
    };
    const promise = (async () => {
        for(let i = 0; i < 900; i++){
            await new Promise(resolve => setTimeout(resolve, 2000));
            verify();
            // A canvas_updated merge may have dropped the card after the server reaped it as an orphan;
            // polling on would only replay that terminal as a failure toast.
            if(smartTaskSettledByServer(taskId)){
                const settled = new Error(tr('smart.errRunFailed'));
                settled.taskSettledByServer = true;
                throw settled;
            }
            const task = await fetch(statusUrl).then(async r => {
                if(!r.ok) throw new Error(await r.text());
                return r.json();
            }).catch(error => { verify(); throw error; });
            verify();
            applySmartTaskProgress(taskId, task.progress);
            if(task.status === 'succeeded' || task.status === 'partial_failed'){
                const result = task.result || {};
                absorbProjectGenerationResult(result, taskId);
                if(task.status === 'succeeded' && !String(taskId).startsWith('project_vid_') && (!task.kind || task.kind === 'image')){
                    notifySmartImageCompletion(statusUrl, result);
                }
                return result;
            }
            if(task.status === 'cancelled'){
                const cancelledResult = absorbProjectGenerationResult(task.result || {}, taskId);
                const error = new Error(task.error || tr('smart.taskCancelled'));
                error.generationCancelled = true;
                // #237：用户主动停止（stop≠error）——后端 /cancel 端点打的标记，
                // 与 service_shutdown 的服务端终止区分；前端据此走中性终态而非失败/重试 UI。
                error.cancelledByUser = task.cancelled_by_user === true;
                error.cancelledResult = cancelledResult;
                // 服务端终态：前端必须按服务商失败处理，不能当网络错误重试
                error.providerFailure = true;
                if(cancelledResult?.history_recorded) error.smartGenerationLogged = true;
                if(cancelledResult?.project_node_applied) error.projectNodeApplied = true;
                throw error;
            }
            if(task.status === 'failed'){
                const failureResult = absorbProjectGenerationResult(task.result || {}, taskId);
                const history = failureResult?.history_record;
                const hasOutputs = history?.outputs?.length || failureResult?.image_items?.length || failureResult?.images?.length;
                const confirmedEmpty = String(taskId).startsWith('project_img_') && !hasOutputs
                    && !history?.termination_reason && isConfirmedImageFailure(task)
                    && (task.can_recover === false || history?.type === 'online-image');
                const safeReason = confirmedEmpty ? confirmedImageFailureReason(history?.error || task.error, history?.failure) : '';
                const pendingHistoryRecorded = !failureResult?.history_recorded && failSmartPendingHistoryLog(taskId, safeReason || task.error || tr('smart.errRunFailed'));
                const projectVideo = String(taskId).startsWith('project_vid_');
                const paidRecovery = !projectVideo && (task.bound_image_poll || task.submission_unknown || task.can_recover === true);
                const recoverTaskId = projectVideo || paidRecovery || confirmedEmpty ? '' : (task.upstream_task_id || extractUpstreamTaskId(task.error || ''));
                const error = recoverTaskId
                    ? new ImageTaskRecoverSignal({taskId, recoverTaskId, providerId:task.provider_id, kind:task.kind || 'image', message:task.error || tr('smart.errRunFailed')})
                    : new Error(task.error || tr('smart.errRunFailed'));
                if(paidRecovery) error.canRecover = task.can_recover === true;
                error.submissionUnknown = !projectVideo && task.submission_unknown === true;
                if(safeReason && !recoverTaskId && shouldShowImageFailureConfirmation(history?.failure)) error.confirmedImageFailure = safeReason;
                // 服务端终态失败须保留失败卡和入口，不按网络问题重试。
                error.providerFailure = true;
                if(failureResult?.history_recorded || pendingHistoryRecorded) error.smartGenerationLogged = true;
                if(failureResult?.project_node_applied) error.projectNodeApplied = true;
                throw error;
            }
            if(task.status === 'timeout'){
                // #41：任务级硬超时直接走失败结算并清理本任务的 pending/计时状态，不再等 30 分钟轮询超时。
                const timeoutResult = absorbProjectGenerationResult(task.result || {}, taskId);
                const pendingHistoryRecorded = !timeoutResult?.history_recorded && failSmartPendingHistoryLog(taskId, task.error || tr('smart.errRunTimeout'));
                const error = new Error(task.error || tr('smart.errRunTimeout'));
                error.generationTimedOut = true;
                error.submissionUnknown = String(taskId).startsWith('project_img_') && task.submission_unknown === true;
                if(task.bound_image_poll || task.submission_unknown || task.can_recover === true) error.canRecover = task.can_recover === true;
                error.providerFailure = true;
                if(timeoutResult?.history_recorded || pendingHistoryRecorded) error.smartGenerationLogged = true;
                if(timeoutResult?.project_node_applied) error.projectNodeApplied = true;
                throw error;
            }
        }
        throw new Error(tr('smart.errRunTimeout'));
    })();
    const poll = {promise, owns};
    activeSmartTaskPolls.set(taskId, poll);
    try {
        return await promise;
    } finally {
        if(activeSmartTaskPolls.get(taskId) === poll) activeSmartTaskPolls.delete(taskId);
    }
}

function absorbProjectGenerationResult(result, taskId=''){
    if(!result?.history_recorded || !canvas) return result;
    const revision = Number(result.project_revision || 0);
    // A terminal result represents one node and row, not the complete history or peer writes.
    const settleProjection = canvasCore.requireSmartCanvasAuthority?.(revision, result.history_record);
    if(result.history_record?.id){
        canvas.history = Array.isArray(canvas.history) ? canvas.history : [];
        let pendingProgress = null;
        if(taskId){
            const pendingId = smartPendingHistoryId(taskId);
            const ownsPending = log => log?.status === 'pending' && (smartHistoryTaskId(log)
                ? smartHistoryTaskId(log) === String(taskId) : String(log?.id || '') === pendingId);
            const taskLog = canvas.history.find(ownsPending);
            if(taskLog?.progress) pendingProgress = {...taskLog.progress};
            canvas.history = canvas.history.filter(log => !ownsPending(log));
        }
        const hydratedRecord = hydrateProjectMediaReferences(result.history_record);
        if(['failed', 'cancelled'].includes(result.history_record.status) && pendingProgress) hydratedRecord.progress = {...pendingProgress, failed:result.history_record.status === 'failed'};
        const index = canvas.history.findIndex(item => item?.id === result.history_record.id);
        if(index >= 0) canvas.history[index] = hydratedRecord;
        else canvas.history.unshift(hydratedRecord);
        canvas.history = mergeSmartHistoryRecordLists(canvas.history, []);
        if(smartHistoryModal?.classList.contains('open')) scheduleSmartHistoryWindowRender(true);
    }
    const resultNode = canvasState.nodes.find(item => item.id === result.result_node_id);
    const resultNodeId = String(resultNode?.id || '');
    const appliedNodeRevision = resultNodeId ? Number(smartGenerationNodeRevisions.get(resultNodeId) || 0) : 0;
    const nodeSnapshotCurrent = revision <= 0 || revision >= appliedNodeRevision;
    if(resultNode && result.final_node && nodeSnapshotCurrent){
        const finalNode = hydrateProjectMediaReferences(result.final_node);
        for(const key of ['images', 'pendingTasks', 'pending', 'running', 'queued', 'title', 'outputKind', '_generationBatchApplied']){
            if(Object.prototype.hasOwnProperty.call(finalNode, key)) resultNode[key] = finalNode[key];
            else delete resultNode[key];
        }
        applyResultReferenceNote(resultNode, result);
        if(!smartPendingTasks(resultNode).length){
            const originalKey = result.history_record?.idempotency_key;
            // A terminal lookup can return the old canvas counters for the marker just retired.
            if(originalKey && result.history_record?.task_id === taskId
                && savedImageSubmissionState(resultNode.id, originalKey) === 'retired'
                && !smartGenerationSubmissions(resultNode).length){
                resultNode.pending = 0;
                resultNode.running = false;
                resultNode.queued = false;
            }
            delete resultNode._pendingHistoryId;
            resultNode.runFinishedAt = nowMs();
            if(!resultNode.runStartedAt) resultNode.runStartedAt = resultNode.runFinishedAt;
            resultNode.runElapsedMs = Math.max(0, resultNode.runFinishedAt - Number(resultNode.runStartedAt || resultNode.runFinishedAt));
            resultNode.runTimerHidden = false;
        }
        if(revision > 0 && resultNodeId) smartGenerationNodeRevisions.set(resultNodeId, revision);
        result.project_node_applied = true;
        if(Array.isArray(resultNode.images) && resultNode.images.length && ['succeeded', 'partial_failed'].includes(result.history_record?.status)){
            requestSmartEdgeReveal(resultNode);
        }
    } else if(resultNode && !nodeSnapshotCurrent && taskId){
        // #41：过期快照不能覆盖节点，但终态任务仍须清理自己的占位。
        const pendingTask = smartPendingTasks(resultNode).find(item => item.taskId === taskId);
        finalizeSmartPendingTask(resultNode, taskId, [], 'image', Number(pendingTask?.count || 1));
        result.project_node_applied = true;
    }
    if(resultNode && ['succeeded', 'partial_failed'].includes(result.history_record?.status)) resultNode._serverGenerationHistoryRecorded = true;
    settleProjection?.();
    return result;
}

function finalizeSmartPendingTask(node, taskId, images, kind='image', completedCount=1){
    if(!node || !taskId) return;
    node.pendingTasks = smartPendingTasks(node).filter(task => task.taskId !== taskId);
    node.pending = Math.max(0, Number(node.pending || 0) - Math.max(1, Number(completedCount) || 1));
    const ext = kind === 'video' ? 'mp4' : kind === 'audio' ? 'mp3' : kind === 'text' ? 'txt' : 'png';
    const mediaItems = resultMediaUrls(images);
    const existing = cleanHistoryImages(node.images || []);
    const seen = new Set(existing.map(img => `${img.kind || ''}|${img.url || ''}`));
    const additions = cleanHistoryImages((mediaItems || []).map((item, i) => {
        const url = typeof item === 'string' ? item : item?.url || '';
        const itemKind = (typeof item === 'object' && item.kind) || kind;
        return canvasCore.stripImageGenerationMeta(canvasCore.copyMediaSizeFields(item, {url, name:(typeof item === 'object' && item.name) || `output-${i + 1}.${ext}`, kind:itemKind, generatedResult:true, ...(typeof item === 'object' && item.mime_type ? {mime_type:item.mime_type} : {})}));
    }).filter(item => item.url)).filter(item => {
        const key = `${item.kind || ''}|${item.url || ''}`;
        if(seen.has(key)) return false;
        seen.add(key);
        return true;
    });
    node.images = [...existing, ...additions];
    if(additions.length){
        node.outputKind = kind;
        requestSmartEdgeReveal(node);
    }
    if(!node.pending && smartPendingTasks(node).length === 0){
        delete node.pendingTasks;
        node.runFinishedAt = nowMs();
        if(!node.runStartedAt) node.runStartedAt = node.runFinishedAt;
        node.runElapsedMs = Math.max(0, node.runFinishedAt - Number(node.runStartedAt || node.runFinishedAt));
        node.runTimerHidden = false;
        node.running = false;
        node.title = node.images.length > 1 ? (kind === 'video' ? 'Videos' : kind === 'audio' ? 'Audios' : kind === 'text' ? 'Texts' : 'Group') : (kind === 'video' ? 'Video' : kind === 'audio' ? 'Audio' : kind === 'text' ? 'Text' : 'Image');
        if(node.images.length > 1 && (!Number.isFinite(Number(node.scale)) || Number(node.scale) === canvasCore.MEDIA_NODE_DEFAULT_SCALE || Number(node.scale) === MEDIA_GROUP_PREVIOUS_DEFAULT_SCALE)) node.scale = MEDIA_GROUP_DEFAULT_SCALE;
        else node.scale = canvasCore.mediaNodeDefaultScale(node);
        const group = canvasCore.smartGroupContainingNode(node.id);
        if(group && !isSmartLayoutFrame(group)){
            canvasCore.arrangeSmartGroupMembers(group, {skipUndo:true});
            canvasCore.scheduleSave();
        }
    }
}

async function resumeSmartPendingNode(node, logContext={}){
    if(canvas?.versionRestoreRequiresReload) return;
    const scopedTaskIds = new Set(Array.isArray(logContext.taskIds) ? logContext.taskIds.filter(Boolean) : []);
    const tasks = smartPendingTasks(node).filter(task => !scopedTaskIds.size || scopedTaskIds.has(task.taskId));
    if(logContext.resolveNode){
        // A terminal broadcast can remove the pending card before the owner starts polling.
        for(const taskId of scopedTaskIds){
            if(!tasks.some(task => task.taskId === taskId)) tasks.push({taskId, kind:'image'});
        }
    }
    if(!node || !tasks.length) return;
    const nodeId = node.id;
    // A WebSocket terminal can replace the node before the poll writes its failure projection.
    const resolveOwner = logContext.resolveNode || (() => canvas?.format === 'firefly-canvas-v1'
        ? canvasState.nodes.find(item => item.id === nodeId) : node);
    const logTaskResult = (task, outputs=[], error='') => {
        const pending = (canvas?.history || []).find(log => log?.status === 'pending' && smartHistoryTaskId(log) === task.taskId);
        // #441：刷新会丢失前台闭包，只能从本任务的占位恢复请求，不能借用节点当前的另一轮参数。
        const run = logContext.run || (pending && {...pending, settings:pending.runSettings, refs:pending.promptRefs});
        if(!run) return;
        const runMs = Math.max(0, nowMs() - Number(logContext.runLogStart || pending?.createdAt || nowMs()));
        addSmartGenerationHistory({
            run:{...run, nodeId:node.id, task_id:task.taskId,
                run_id:task.run_id || run.run_id || '', pendingHistoryId:task.pendingHistoryId || ''},
            outputs,
            runMs,
            error
        });
    };
    if(!logContext.resolveNode){
        node.pending = Math.max(tasks.length, Number(node.pending || 0) || tasks.length);
        node.running = false;
        canvasCore.render();
    }
    const failures = [];
    const outcomes = await Promise.all(tasks.map(async task => {
        if(task.failed && task.recoverTaskId) return;
        const receiptCurrent = String(task.taskId).startsWith('project_img_')
            ? smartImageReceiptFence(projectImageFailureScope(), node.id, task.taskId) : null;
        const isCurrent = () => !canvas?.versionRestoreRequiresReload && (!logContext.isCurrent || logContext.isCurrent())
            && (!receiptCurrent || receiptCurrent());
        if(!isCurrent()) return {};
        try {
            const result = await pollSmartCanvasTask(task.taskId, {nodeId:node.id, isCurrent});
            if(!isCurrent()) return {};
            const owner = resolveOwner();
            if(!owner) return {};
            node = owner;
            const resultItems = task.kind === 'video'
                ? (result?.video_items?.length ? result.video_items : (result?.videos?.length ? result.videos : result))
                : (result?.image_items?.length ? result.image_items : (result?.images?.length ? result.images : result));
            const resultImages = result?.project_node_applied
                ? []
                : resultMediaUrls(resultItems);
            if(!result?.history_recorded) logTaskResult(task, resultMediaUrls(resultItems));
            if(!result?.project_node_applied){
                finalizeSmartPendingTask(node, task.taskId, resultImages, task.kind || 'image', task.count || 1);
            }
            canvasCore.render();
            canvasCore.scheduleSave();
            return {succeeded:true, partial:result?.history_record?.status === 'partial_failed', completed:[{taskId:task.taskId, result}]};
        } catch(e) {
            if(!isCurrent()) return {};
            // The server terminal is already merged into this node; no toast, retry or second history record.
            if(e?.taskSettledByServer) return {};
            const owner = resolveOwner();
            if(!owner) return {};
            node = owner;
            if(e && e.imageTaskRecover && e.recoverTaskId){
                // #41：终态失败仍保留上游任务号供手动取回，不重新提交。
                task.failed = true;
                task.querying = false;
                task.recoverTaskId = e.recoverTaskId;
                task.providerId = e.providerId || task.providerId || providerIdForSmartTask(node, task);
                task.error = e.message || tr('smart.errRunFailed');
                if(!e?.smartGenerationLogged){
                    logTaskResult(task, [], task.error);
                    if(logContext.run) e.smartGenerationLogged = true;
                }
                node.recoveredGenerationTasks = Array.isArray(node.recoveredGenerationTasks) ? node.recoveredGenerationTasks : [];
                if(!node.recoveredGenerationTasks.some(item => item.taskId === task.taskId && item.recoverTaskId === task.recoverTaskId)){
                    node.recoveredGenerationTasks.push({taskId:task.taskId, recoverTaskId:task.recoverTaskId, providerId:task.providerId, kind:task.kind || 'image', error:task.error, failed:true, at:nowMs()});
                }
                if(smartPendingTasks(node).some(item => item.taskId === task.taskId)){
                    finalizeSmartPendingTask(node, task.taskId, [], task.kind || 'image', task.count || 1);
                }
                node.running = false;
                toast(tr('smart.taskNotLostLater'));
                canvasCore.render();
                canvasCore.scheduleSave();
                return {failure:e, recoverable:true};
            }
            if(e?.generationCancelled && e?.cancelledByUser){
                // #237：主动取消是中性终态，不走失败重试或错误提示。
                const taskStillPending = smartPendingTasks(node).some(item => item.taskId === task.taskId);
                if(taskStillPending){
                    const remainingTasks = smartPendingTasks(node).filter(item => item.taskId !== task.taskId);
                    node.pendingTasks = remainingTasks;
                    node.pending = remainingTasks.length
                        ? Math.max(remainingTasks.length, remainingTasks.reduce((total, item) => total + Math.max(1, Number(item.count || 1)), 0))
                        : 0;
                }
                if(!node.pending && smartPendingTasks(node).length === 0){
                    delete node.pendingTasks;
                    node.running = false;
                    if(!(node.images || []).length && !layoutFrameContainingNode(node.id)){
                        delete node.w;
                        delete node.h;
                    }
                }
                // 节点仍挂着该任务（如快照因 revision 冲突未应用）时补一次中性提示；
                // 常规 stop 流程里 POST /cancel 处理已 toast，不重复。
                if(taskStillPending) toast(tr('smart.taskCancelled'));
                canvasCore.render();
                canvasCore.scheduleSave();
                return {cancelled:true, completed:[{taskId:task.taskId, result:e.cancelledResult}]};
            }
            // 区分服务商失败和网络问题：服务端终态失败靠 providerFailure 直接进入失败清单，
            // 不依赖错误文案匹配，也不做网络重试。
            const isProviderFailure = e && (e.providerFailure || (e.message && (e.message.includes('failed') || e.message.includes('cancelled') || e.message.includes('timeout') || e.message.includes('sensitive') || e.message.includes('FAILURE'))));

            if(isProviderFailure){
                const at = nowMs();
                const message = e.confirmedImageFailure || e.message || tr('smart.errRunFailed');
                if(typeof e.canRecover === 'boolean' || e.confirmedImageFailure){
                    const scope = projectImageFailureScope();
                    scope.checked.add(smartImageReceiptTaskKey(node.id, task.taskId));
                    projectImageFailureState(scope, node.id).set(task.taskId, {taskId:task.taskId, at,
                        canRecover:e.canRecover, submissionUnknown:e.submissionUnknown === true,
                        confirmedFailure:Boolean(e.confirmedImageFailure), error:message});
                }
                // 服务端应用过快照也必须保留失败任务，否则会丢失重试入口。
                node.failedGenerationTasks = Array.isArray(node.failedGenerationTasks) ? node.failedGenerationTasks : [];
                if(!node.failedGenerationTasks.some(item => item.taskId === task.taskId)){
                    node.failedGenerationTasks.push({taskId:task.taskId, error:String(message).slice(0, 240),
                        at, ...(e.submissionUnknown ? {submissionUnknown:true} : {})});
                }
                if(!e?.projectNodeApplied){
                    const remainingTasks = smartPendingTasks(node).filter(item => item.taskId !== task.taskId);
                    node.pendingTasks = remainingTasks;
                    node.pending = remainingTasks.length
                        ? Math.max(remainingTasks.length, remainingTasks.reduce((total, item) => total + Math.max(1, Number(item.count || 1)), 0))
                        : 0;
                }
                if(!node.pending && smartPendingTasks(node).length === 0){
                    delete node.pendingTasks;
                    node.running = false;
                    if(!(node.images || []).length && !layoutFrameContainingNode(node.id)){
                        delete node.w;
                        delete node.h;
                    }
                }
                if(!e?.smartGenerationLogged){
                    logTaskResult(task, [], message);
                    if(logContext.run && e && typeof e === 'object') e.smartGenerationLogged = true;
                }
                toast(e.submissionUnknown ? tr('smart.submissionUnconfirmed') : String(message).slice(0, 160));
                canvasCore.render();
                canvasCore.scheduleSave();
                return {failure:e};
            }
            
            task._retryCount = (task._retryCount || 0) + 1;
            if(task._retryCount <= 3){
                const delay = task._retryCount * 5000;
                toast(canvasCore.trf('smart.writeFailedRetry', {n: task._retryCount, s: delay/1000}));
                await sleep(delay);
                if(!isCurrent() || activeSmartTaskPolls.get(task.taskId)?.owns()){
                    return;
                }
                // 只重轮询当前任务，兄弟任务已有轮询器，不能重复结算。
                return resumeSmartPendingNode(node, {...logContext, taskIds:[task.taskId]});
            }
            
            if(!e?.projectNodeApplied){
                const remainingTasks = smartPendingTasks(node).filter(item => item.taskId !== task.taskId);
                node.pendingTasks = remainingTasks;
                node.pending = remainingTasks.length
                    ? Math.max(remainingTasks.length, remainingTasks.reduce((total, item) => total + Math.max(1, Number(item.count || 1)), 0))
                    : 0;
                node.failedGenerationTasks = Array.isArray(node.failedGenerationTasks) ? node.failedGenerationTasks : [];
                if(!node.failedGenerationTasks.some(item => item.taskId === task.taskId)){
                    node.failedGenerationTasks.push({taskId:task.taskId, error:canvasCore.trf('smart.networkRetryExhausted', {n: task._retryCount}), at:nowMs(), retryable:true});
                }
            }
            if(!node.pending && smartPendingTasks(node).length === 0){
                delete node.pendingTasks;
                node.running = false;
                if(!(node.images || []).length && !layoutFrameContainingNode(node.id)){
                    delete node.w;
                    delete node.h;
                }
            }
            failures.push(e);
            if(!e?.smartGenerationLogged){
                logTaskResult(task, [], e.message || tr('smart.errRunFailed'));
                if(logContext.run && e && typeof e === 'object') e.smartGenerationLogged = true;
            }
            toast(tr('smart.writeFailedMaxRetries'));
            canvasCore.render();
            canvasCore.scheduleSave();
        }
    }));
    if(failures.length){
        throw failures[0];
    }
    // 前台需要原错误的记账归属，后台恢复则不能因普通终态失败中断。
    return {
        failure:outcomes.find(outcome => outcome?.failure)?.failure,
        cancelled:outcomes.some(outcome => outcome?.cancelled),
        recoverable:outcomes.some(outcome => outcome?.recoverable),
        succeeded:outcomes.some(outcome => outcome?.succeeded),
        ...(outcomes.some(outcome => outcome?.partial) ? {partial:true} : {}),
        ...(logContext.resolveNode || logContext.includeReceipts ? {completed:outcomes.flatMap(outcome => outcome?.completed || [])} : {})
    };
}

async function retryFailedGeneration(nodeId, expectedTaskId){
    if(canvas?.versionRestoreRequiresReload) return;
    const node = canvasState.nodes.find(item => String(item.id || '') === String(nodeId));
    if(!node || node._retryInFlight) return;
    // 防连点：旧提交标记的重发会生成新幂等键，不能并发执行。
    node._retryInFlight = true;
    try{
        await retryFailedGenerationInner(node, expectedTaskId);
    } finally {
        node._retryInFlight = false;
    }
}

async function retryFailedGenerationInner(node, expectedTaskId){
    const latestFailure = item => smartFailedGenerationTasks(item)[0];
    const failedTask = latestFailure(node);
    // 远端更新替换了失败卡时，旧按钮不能触发另一条任务的计费。
    if((expectedTaskId && failedTask?.taskId !== expectedTaskId) || failedTask?.statusUnavailable) return;
    const readProjectId = () => canvas.project_id || canvas.project || canvasCore.canvasId;
    const projectId = readProjectId();
    const isCurrent = smartImageReceiptFence(projectImageFailureScope(), node.id, failedTask?.taskId);
    if(!isCurrent()) return;
    let durableRetry;
    let unknownRetry;
    let unverifiedPaidTask = false;
    if(failedTask){
        const url = projectImageTaskUrl(failedTask.taskId);
        const isPaidProjectTask = url.startsWith('/api/project-library/') &&
            String(failedTask.taskId || '').startsWith('project_img_');
        try{
            // #348：先只读归档，付费原单的主动取回和重新计费分别由用户确认。
            const response = await fetch(isPaidProjectTask ? `${url}?recover=0` : url);
            if(!isCurrent()) return;
            if(!response.ok){
                unverifiedPaidTask = isPaidProjectTask;
            }else{
                const task = await response.json();
                if(!isCurrent() || readProjectId() !== projectId) return;
                const outputs = Array.isArray(task?.result?.history_record?.outputs) ? task.result.history_record.outputs : [];
                if(task.status === 'partial_failed' || (task.submission_unknown === true && outputs.length)){
                    absorbProjectGenerationResult(task.result, failedTask.taskId);
                    canvasCore.render();
                    return;
                }
                if((task.status === 'succeeded' || task.status === 'failed') && outputs.length){
                    clearSmartFailedGenerationTasks(node);
                    if(task.status === 'succeeded') projectImageFailureScope().byNode.get(node.id)?.delete(failedTask.taskId);
                    // The legacy URL-only fallback loses the companion attachment and history identity.
                    const svg = outputs[0]?.svg_attachment && task.result.history_recorded
                        && task.result.result_node_id === node.id && task.result.final_node;
                    if(svg){
                        absorbProjectGenerationResult(task.result, failedTask.taskId);
                    }else{
                        const base = `/api/project-library/${encodeURIComponent(projectId)}/media/`;
                        const images = outputs.map(item => ({url: base + encodeURIComponent(item.asset_id || ''), kind: item.kind || 'image'}));
                        finalizeSmartPendingTask(node, failedTask.taskId, images, 'image', images.length);
                    }
                    canvasCore.render();
                    if(!svg) canvasCore.scheduleSave();
                    toast(canvasCore.trf('smart.recoveredResults', {n:outputs.length}));
                    return;
                }
                const payload = task.request_payload;
                const ownedPayload = payload?.result_node_id === node.id && payload.prompt;
                if(isPaidProjectTask && task.submission_unknown){
                    unverifiedPaidTask = true;
                    if(ownedPayload) unknownRetry = {url, payload, canRecover:task.can_recover === true};
                }else if(isPaidProjectTask){
                    if(task.status === 'failed' && task.can_recover !== true && (!task.upstream_task_id || task.bound_image_poll) && !task.recover){
                        if(ownedPayload) durableRetry = {url, payload,
                            possiblyCharged:imageFailurePossiblyCharged(task.result?.history_record?.failure)};
                    }else{
                        unverifiedPaidTask = true;
                    }
                }
            }
        }catch(error){
            if(!isCurrent()) return;
            unverifiedPaidTask = isPaidProjectTask;
            console.warn('[generation-tasks] 失败任务取回请求出错', error);
        }
    }
    if(!isCurrent() || readProjectId() !== projectId) return;
    const retry = unknownRetry || (!unverifiedPaidTask && durableRetry);
    if(retry){
        const confirmed = await window.ffDialog?.ask({
            activation: 'background',
            title: tr('smart.retryUnknownTitle'),
            message: tr(unknownRetry
                ? (unknownRetry.canRecover ? 'smart.retryUnknownChargeRecover' : 'smart.retryUnknownCharge')
                : retry.possiblyCharged ? 'smart.retryPossiblyCharged' : 'smart.retryConfirmedImageCharge'),
            // #752：S2 的按钮要和正文同一个说法（会再扣一次）；#607 通用确认保持原按钮。
            confirmText: tr(!unknownRetry && retry.possiblyCharged ? 'smart.retryPossiblyChargedConfirm' : 'smart.retryUnknownConfirm'),
            cancelText: tr('common.cancel'),
            danger: true,
        });
        const currentNode = canvasState.nodes.find(item => item.id === node.id);
        if(confirmed !== true || !isCurrent() || readProjectId() !== projectId || !currentNode
            || latestFailure(currentNode)?.taskId !== failedTask.taskId) return;
        const {url, payload} = retry;
        try {
            // #438: 服务端按原任务去重；即使重试请求已落盘但响应丢失，再点也是同一次重试。
            const acknowledgement = unknownRetry ? '?acknowledge_possible_charge=true' : '';
            const response = await fetch(`${url}/retry${acknowledgement}`, {method:'POST'});
            if(!isCurrent()) return;
            const task = await response.json();
            if(!isCurrent()) return;
            if(!response.ok || !task.task_id || !task.idempotency_key){
                throw new Error(typeof task.detail === 'string' ? task.detail : tr('smart.recoverSubmitFailed'));
            }
            const registeredNode = canvasState.nodes.find(item => item.id === currentNode.id);
            if(readProjectId() !== projectId || !registeredNode) return;
            await resumeSmartGenerationSubmission(registeredNode, {
                requestPayload:payload,
                idempotencyKey:task.idempotency_key
            }, {task, isCurrent});
        } catch(error) {
            if(isCurrent()) toast((error?.message || tr('smart.recoverSubmitFailed')).slice(0, 160));
        }
        return;
    }
    const submission = !unverifiedPaidTask && smartGenerationSubmissions(node).find(item => item && item.requestPayload);
    if(submission){
        // A task failure does not authorize charging for a different, unverified marker.
        await lookupSavedImageSubmission(node.id, submission.idempotencyKey);
        return;
    }
    canvasCore.render();
    toast(tr('smart.noRetryableRequest'));
}

function savedImageSubmissions(){
    const projectId = canvas?.project_id || canvas?.project || canvasCore.canvasId;
    if(savedImageSubmissionScope?.projectId !== projectId || !savedImageSubmissionScope){
        savedImageSubmissionScope = {projectId, states:new Map(), confirming:new Set(), abandoned:new Set()};
    }
    return savedImageSubmissionScope;
}

function savedImageSubmissionKey(nodeId, key){
    return JSON.stringify([nodeId, key]);
}

function savedImageSubmissionState(nodeId, key){
    return savedImageSubmissions().states.get(savedImageSubmissionKey(nodeId, key));
}

function savedImageSubmissionReview(node){
    const scope = savedImageSubmissions();
    const markers = smartGenerationSubmissions(node);
    const state = item => scope.states.get(savedImageSubmissionKey(node.id, item.idempotencyKey));
    const waiting = markers.filter(item => state(item) === 'waiting');
    return {unverified:markers.filter(item => state(item) === 'unverified'),
        waiting:waiting.length > 0, waitingUntil:Math.max(0, ...waiting.map(smartImageSubmitDeadline)),
        abandoned:scope.abandoned.has(node.id)};
}

function currentSavedImageSubmission(scope, nodeId, key){
    if(savedImageSubmissions() !== scope) return null;
    const node = canvasState.nodes.find(item => item.id === nodeId);
    const marker = smartGenerationSubmissions(node).find(item => item.idempotencyKey === key);
    return node && marker ? {node, marker} : null;
}

function rememberRemovedImageSubmissions(previous, remoteNodes){
    const remote = new Map(remoteNodes.map(node => [String(node?.id || ''), node]));
    const scope = savedImageSubmissions();
    // A marker removed from an acknowledged snapshot is not a new local intent.
    // Remember its removal before union and journal replay can bring it back.
    for(const node of previous?.nodes || []){
        const id = String(node?.id || '');
        if(!id || !remote.has(id)) continue;
        const remaining = new Set(smartGenerationSubmissions(remote.get(id)).map(item => item.idempotencyKey));
        for(const {idempotencyKey:key} of smartGenerationSubmissions(node)){
            if(!remaining.has(key)) scope.states.set(savedImageSubmissionKey(id, key), 'retired');
        }
    }
}

function retireSavedImageSubmission(node, key){
    // A concurrent canvas rebase must not restore a marker this page already resolved.
    savedImageSubmissions().states.set(savedImageSubmissionKey(node.id, key), 'retired');
    smartPendingPersistenceKeys.delete(key);
    clearSmartGenerationSubmission(node, key);
    node.pending = Math.max(smartGenerationSubmissions(node).length,
        smartPendingTasks(node).reduce((sum, task) => sum + Math.max(1, Number(task.count || 1)), 0));
    if(!node.pending) node.running = false;
    canvasCore.scheduleSave();
}

async function lookupSavedImageSubmission(nodeId, key){
    const scope = savedImageSubmissions();
    const markerKey = savedImageSubmissionKey(nodeId, key);
    const inFlightKey = JSON.stringify([scope.projectId, nodeId, key]);
    if(!scope.projectId || scope.states.has(markerKey) || activeSmartSubmissionRecoveries.has(inFlightKey)
        || smartPendingPersistenceKeys.has(key)) return;
    scope.states.set(markerKey, 'looking');
    const query = new URLSearchParams({idempotency_key:key, result_node_id:nodeId});
    const checkedAt = nowMs();
    let original;
    try {
        const response = await fetch(`/api/project-library/${encodeURIComponent(scope.projectId)}/image-generation-tasks/by-idempotency?${query}`, {
            cache:'no-store', signal:globalThis.AbortSignal?.timeout?.(8000)
        });
        if(response.ok) original = await response.json();
    } catch {
        // #348: lookup failure never triggers an automatic paid submit.
        console.warn('Saved image submission lookup unavailable');
    }
    if(scope.states.get(markerKey) !== 'looking') return;
    const current = currentSavedImageSubmission(scope, nodeId, key);
    if(!current){
        scope.states.delete(markerKey);
        return;
    }
    if(typeof original?.task_id !== 'string' || !original.task_id || original.idempotency_key !== key){
        const deadline = smartImageSubmitDeadline(current.marker);
        if(checkedAt < deadline){
            scope.states.set(markerKey, 'waiting');
            setTimeout(() => {
                if(scope.states.get(markerKey) !== 'waiting') return;
                scope.states.delete(markerKey);
                if(currentSavedImageSubmission(scope, nodeId, key)) void lookupSavedImageSubmission(nodeId, key);
            }, Math.max(1, Math.min(SMART_IMAGE_SUBMIT_RECHECK_MS, deadline - nowMs())));
        }else{
            scope.states.set(markerKey, 'unverified');
        }
        canvasCore.render();
        return;
    }
    await resumeSmartGenerationSubmission(current.node, current.marker, {task:original, reconnect:true});
}

async function resolveSavedImageSubmission(nodeId, key, action){
    if(canvas?.versionRestoreRequiresReload) return;
    const scope = savedImageSubmissions();
    const paint = () => canvasCore.render();
    if(action === 'dismiss'){
        if(scope.abandoned.delete(nodeId)) paint();
        return;
    }
    const abandon = action === 'abandon';
    if(!abandon && action !== 'retry') return;
    const markerKey = savedImageSubmissionKey(nodeId, key);
    const original = currentSavedImageSubmission(scope, nodeId, key);
    if(!original || scope.states.get(markerKey) !== 'unverified' || scope.confirming.has(markerKey)
        || nowMs() < smartImageSubmitDeadline(original.marker) || (!abandon && !original.marker.requestPayload?.prompt)) return;
    const intent = JSON.stringify(original.marker);
    const receiptKey = `key:${markerKey}`;
    scope.confirming.add(markerKey);
    try {
        const approved = await window.ffDialog?.ask({
            title:tr(abandon ? 'smart.abandonUnknownTitle' : 'smart.retryUnknownTitle'),
            message:tr(abandon ? 'smart.abandonUnknownCharge' : 'smart.retryUnknownCharge'),
            confirmText:tr(abandon ? 'smart.savedSubmissionAbandon' : 'smart.retryUnknownConfirm'),
            cancelText:tr('common.cancel'),
            danger:true,
        });
        if(approved !== true) return;
    } catch {
        return;
    } finally {
        scope.confirming.delete(markerKey);
    }
    // The dialog approves one snapshot, not a newer intent or a receipt that appeared meanwhile.
    const current = currentSavedImageSubmission(scope, nodeId, key);
    if(!current || scope.states.get(markerKey) !== 'unverified' || JSON.stringify(current.marker) !== intent
        || registeredSmartSubmissions.has(JSON.stringify([scope.projectId, nodeId, key]))
        || smartPendingTasks(current.node).some(task => task.idempotencyKey === key)
        || (canvas.history || []).some(log => smartGenerationReceiptKey(log) === receiptKey)) return;
    if(abandon){
        retireSavedImageSubmission(current.node, key);
        scope.abandoned.add(nodeId);
        paint();
        const saved = await flushProjectCanvasBeforeGeneration().catch(() => false);
        if(!saved && savedImageSubmissions() === scope) toast(tr('smart.projectSaveFailed'));
        return;
    }
    retireSavedImageSubmission(current.node, key);
    await submitApprovedImageGeneration(current.node, current.marker);
}

// #721：明确确认只授权一次 POST。未收到回执时，沿用已保存标记的只读核对流程。
async function submitApprovedImageGeneration(node, intent, canSubmit){
    const scope = savedImageSubmissions();
    const nodeId = node.id;
    const freshKey = `browser:${scope.projectId}:${globalThis.crypto?.randomUUID?.() || uid('generation')}`;
    const newMarkerKey = savedImageSubmissionKey(nodeId, freshKey);
    const marker = upsertSmartGenerationSubmission(node, {...intent, createdAt:nowMs(),
        idempotencyKey:freshKey, requestPayload:{...intent.requestPayload, idempotency_key:freshKey}});
    const approvedPayload = canSubmit && smartCanvasDataClone(marker.requestPayload);
    scope.states.set(newMarkerKey, 'sending');
    canvasCore.render();
    try {
        if(!await flushProjectCanvasBeforeGeneration()) return;
        const latest = currentSavedImageSubmission(scope, nodeId, freshKey);
        if(!latest) return;
        // #681：保存可能合入远端改动，扣费前须再次核对本页确认的图片和线路。
        if(canSubmit && (!canSubmit(latest.node) || !smartCanvasDataEqual(approvedPayload, latest.marker.requestPayload))){
            retireSavedImageSubmission(latest.node, freshKey);
            canvasCore.render();
            return;
        }
        const outcome = await resumeSmartGenerationSubmission(latest.node, latest.marker, undefined, 1);
        if(canSubmit && outcome) return {...outcome, idempotencyKey:freshKey};
    } catch {
        if(savedImageSubmissions() === scope) toast(tr('smart.projectSaveFailed'));
    } finally {
        if(scope.states.get(newMarkerKey) === 'sending') scope.states.delete(newMarkerKey);
        if(currentSavedImageSubmission(scope, nodeId, freshKey)) await lookupSavedImageSubmission(nodeId, freshKey);
    }
}

async function resumeSmartGenerationSubmission(node, submission, registeredRetry, maxAttempts=2){
    if(canvas?.versionRestoreRequiresReload) return;
    const nodeId = String(node?.id || '');
    const idempotencyKey = String(submission?.idempotencyKey || '');
    if(!nodeId || !idempotencyKey) return;
    const scope = savedImageSubmissions();
    const isCurrent = () => !canvas?.versionRestoreRequiresReload && savedImageSubmissions() === scope
        && (!registeredRetry?.isCurrent || registeredRetry.isCurrent());
    if(!isCurrent()) return;
    const projectId = scope.projectId;
    const recoveryKey = JSON.stringify([projectId, nodeId, idempotencyKey]);
    if(activeSmartSubmissionRecoveries.has(recoveryKey)) return;
    if(!registeredRetry){
        const receiptKey = `key:${JSON.stringify([nodeId, idempotencyKey])}`;
        if(registeredSmartSubmissions.has(recoveryKey)
            || smartPendingTasks(node).some(task => (!task.kind || task.kind === 'image') && String(task.idempotencyKey || '') === idempotencyKey)
            || (canvas.history || []).some(log => smartGenerationReceiptKey(log) === receiptKey)) return;
    }
    activeSmartSubmissionRecoveries.add(recoveryKey);
    try {
        const payload = {...(submission.requestPayload || {}), idempotency_key:idempotencyKey, result_node_id:nodeId, base_revision:Number(canvas.revision || 0)};
        const task = registeredRetry?.task || await postProjectImageTaskWithReplay(projectId, payload, maxAttempts, smartImageSubmitDeadline(submission));
        if(!isCurrent()) return;
        if(task.task_id) rememberRegisteredSmartSubmission(recoveryKey);
        const pendingHistoryId = String(submission.pendingHistoryId || smartPendingHistoryId(task.task_id));
        const taskResult = {
            taskIds:[task.task_id].filter(Boolean),
            count:Number(submission.count || payload.n || 1),
            providerId:task.route?.provider_id || '',
            model:task.route?.model || '',
            route:task.route,
            projectRevision:task.project_revision,
            registeredNode:task.registered_node,
            pendingHistoryId,
            idempotencyKey:task.idempotency_key || idempotencyKey
        };
        await canvasCore.acceptProjectGenerationRegistration(taskResult);
        if(!isCurrent()) return;
        const currentNode = canvasState.nodes.find(item => String(item.id || '') === nodeId);
        if(!currentNode) return;
        const taskIds = taskResult.taskIds;
        const newTasks = taskIds.map(taskId => ({
            taskId,
            kind:'image',
            count:taskResult.count,
            providerId:taskResult.providerId,
            model:taskResult.model,
            prompt:submission.prompt || payload.prompt || '',
            run_id:payload.run_id || '',
            createdAt:Number(submission.createdAt || nowMs()),
            pendingHistoryId,
            idempotencyKey
        }));
        currentNode.pendingTasks = [...smartPendingTasks(currentNode).filter(item => !taskIds.includes(item.taskId)), ...newTasks];
        // Keep the saved intent until the original task is represented locally.
        if(registeredRetry?.reconnect || maxAttempts === 1){
            retireSavedImageSubmission(currentNode, idempotencyKey);
        }else{
            if(registeredRetry) clearSmartFailedGenerationTasks(currentNode);
            else clearSmartGenerationSubmission(currentNode, idempotencyKey);
        }
        // 恢复提交同样固化比例（size 取原始请求快照，服务端 task_record 也带 size）。
        const resumeSize = String((submission?.requestPayload?.size || payload?.size || submission?.size || ''));
        currentNode._generationAspect = parseSizeAspect(resumeSize);
        ensureSmartPendingHistoryLogs(currentNode, newTasks, {prompt:submission.prompt || payload.prompt || '', kind:'image'});
        currentNode.pending = Math.max(currentNode.pendingTasks.length, currentNode.pendingTasks.reduce((total, item) => total + Math.max(1, Number(item.count || 1)), 0));
        // 续跑不能覆盖已有批次的布局基数。
        if(!Number(currentNode._batchTotal)) currentNode._batchTotal = currentNode.pending;
        currentNode.running = false;
        canvasCore.render();
        canvasCore.scheduleSave();
        return await resumeSmartPendingNode(currentNode, {taskIds, isCurrent, includeReceipts:maxAttempts === 1});
    } catch(error) {
        if(!isCurrent()) return;
        if(!registeredRetry && !error?.smartSubmissionUnknown){
            const currentNode = canvasState.nodes.find(item => String(item.id || '') === nodeId);
            if(error?.smartSubmissionRejected) retireSavedImageSubmission(currentNode || node, idempotencyKey);
        }
        if(registeredRetry?.reconnect) scope.states.delete(savedImageSubmissionKey(nodeId, idempotencyKey));
        toast(error?.smartSubmissionUnknown ? tr('smart.submissionUnconfirmed') : (error?.message || tr('smart.recoverSubmitFailed')).slice(0, 160));
    } finally {
        activeSmartSubmissionRecoveries.delete(recoveryKey);
    }
}

function resumeSmartPendingTasks(){
    if(canvas?.versionRestoreRequiresReload) return;
    resumeSmartProjectImageFailures();
    for(const node of canvasState.nodes){
        for(const submission of smartGenerationSubmissions(node)){
            if(savedImageSubmissionState(node.id, submission.idempotencyKey) === 'retired'){
                retireSavedImageSubmission(node, submission.idempotencyKey);
            }else{
                void lookupSavedImageSubmission(node.id, submission.idempotencyKey);
            }
        }
    }
    canvasState.nodes.filter(node => smartPendingTasks(node).length).forEach(node => {
        // #348: 页面加载后的后台恢复；resumeSmartPendingNode 内部已按任务自行处理失败。
        void resumeSmartPendingNode(node).catch(error => { /* #348: 同上——后台恢复的 fire-and-forget 跟踪 */ });
    });
}
// #189: after a settled canvas save, replay only the generation requests whose
// pre-generation flush failed (keys recorded in smartPendingPersistenceKeys). Markers on
// the normal submit path are not in the set and self-register; replaying them here would
// double-POST the same idempotency key on the happy path.
function resumeSmartPersistencePendingTasks(canvasNodes){
    if(canvas?.versionRestoreRequiresReload || !smartPendingPersistenceKeys.size) return;
    (canvasNodes || []).forEach(node => {
        smartGenerationSubmissions(node).filter(s => smartPendingPersistenceKeys.has(s.idempotencyKey)).forEach(submission => {
            const deadline = smartImageSubmitDeadline(submission);
            if(deadline && nowMs() >= deadline){
                smartPendingPersistenceKeys.delete(submission.idempotencyKey);
                void lookupSavedImageSubmission(node.id, submission.idempotencyKey);
            }else{
                void resumeSmartGenerationSubmission(node, submission);
            }
        });
    });
    // Drop keys whose marker is gone (replayed and cleared, or node removed).
    const liveKeys = new Set();
    (canvasNodes || []).forEach(node => smartGenerationSubmissions(node).forEach(s => liveKeys.add(s.idempotencyKey)));
    for(const key of [...smartPendingPersistenceKeys]) if(!liveKeys.has(key)) smartPendingPersistenceKeys.delete(key);
}
// Persist the node mark so the action can resume after saving or reloading.
function queueSmartPendingActionResume(kind, nodeId, replay, payload){
    if(!nodeId) return null;
    smartPendingActionResumeSeq += 1;
    const actionId = `action-${kind}-${smartPendingActionResumeSeq}`;
    const entry = {actionId, kind:String(kind || ''), nodeId:String(nodeId), replay, payload:payload === undefined ? null : payload, createdAt:Date.now(), releasing:false};
    smartPendingActionResumes.set(actionId, entry);
    mirrorPendingActionToStorage(entry);
    smartPendingActionResumeLog.push({t:Date.now(), event:'queued', kind:entry.kind, nodeId:entry.nodeId});
    if(typeof canvasCore.scheduleSave === 'function') canvasCore.scheduleSave();
    return actionId;
}
// #197: mirror the in-memory queue entry onto the anchored node so the next successful
// save persists it. The incremental save path carries whole nodes via upsert_node
// mutations, while top-level canvas fields are NOT in the mutation snapshot (meta
// whitelist is {title, icon, history} only — project-canvas-mutations.js), so the mark
// must live on the node. Best-effort: if the mirror fails, the in-memory entry stays
// authoritative and the next dispatch pass re-mirrors (the node is still dirty then).
function mirrorPendingActionToStorage(entry){
    try {
        const node = (typeof canvasState !== 'undefined' && canvasState?.nodes || []).find(n => n && n.id === entry.nodeId);
        if(!node) return;
        if(!Array.isArray(node.pendingActionResumes)) node.pendingActionResumes = [];
        if(!node.pendingActionResumes.some(rec => rec?.actionId === entry.actionId)){
            node.pendingActionResumes.push({actionId:entry.actionId, kind:entry.kind, payload:entry.payload, enqueuedAt:entry.createdAt});
        }
    } catch(error){
        // #348: mirror 是尽力而为（见上方 #197 注释）；内存项仍是权威来源，下一轮 dispatch 会再 mirror。
        console.warn('[generation-tasks] pending-action mirror 写入节点失败', error);
    }
}
// #197: drop the persisted mark from the anchored node (used when the entry can no
// longer be replayed — node gone). The next save lands the removal.
function clearPendingActionFromStorage(entry){
    try {
        const node = (typeof canvasState !== 'undefined' && canvasState?.nodes || []).find(n => n && n.id === entry.nodeId);
        if(!node || !Array.isArray(node.pendingActionResumes)) return;
        node.pendingActionResumes = node.pendingActionResumes.filter(rec => rec?.actionId !== entry.actionId);
    } catch(error){ /* #348: 尽力而为——清不掉时下次保存会覆盖；内存队列已移除 */ }
}
// #198: older replay closures without an explicit outcome used a new output ID
// as proof of completion. #545 closures instead return whether submission was handled;
// an absent output cannot justify another possibly paid POST.
function smartPendingActionReplaySucceeded(kind, beforeOutput, node){
    if(kind === 'local-edit'){
        const after = String(node?.output_asset_id || '');
        return Boolean(after) && after !== beforeOutput;
    }
    return true;
}
// #198: retry timer for a backoff-queued entry. Session-local: after a reload the
// timer is gone, but the persisted nextRetryAt on the mark re-arms it at seed time
// (the dispatcher schedules it whenever it sees a future nextRetryAt).
function schedulePendingActionRetryTimer(entry){
    if(!entry || entry._retryTimer) return;
    const delay = Math.max(0, Number(entry.nextRetryAt || 0) - Date.now());
    entry._retryTimer = setTimeout(() => {
        entry._retryTimer = null;
        // Expected save/network failures are handled per entry. Unexpected
        // dispatcher bugs must propagate instead of disappearing into a log.
        if(smartPendingActionResumes.has(entry.queueKey || entry.actionId)) void resumeSmartPendingActionResumes(canvasState.nodes);
    }, delay);
}
// #198: a replayed gate request failed AFTER its mark had already been cleared from
// disk (clear-on-send). Write the mark back onto the anchored node WITH the persisted,
// bounded retry count, re-queue with a backoff, and only drop permanently once the
// budget is exhausted.
function handlePendingActionReplayFailure(entry, freshNode){
    const now = Date.now();
    entry.replayAttempts = Number(entry.replayAttempts || 0) + 1;
    entry.lastReplayAttemptAt = now;
    entry.releasing = false;
    if(entry._retryTimer){ clearTimeout(entry._retryTimer); entry._retryTimer = null; }
    if(entry.kind === 'conversation'){
        // The server may already have consumed this outbox. Never mirror it back,
        // dispatch pagehide, or discard the only durable intent on retry exhaustion.
        entry.blocked = entry.conversationConflict === true;
        entry.nextRetryAt = now + SMART_PENDING_ACTION_RETRY_BACKOFF_MS[Math.min(entry.replayAttempts - 1, SMART_PENDING_ACTION_RETRY_BACKOFF_MS.length - 1)];
        smartPendingActionResumes.set(entry.queueKey || entry.actionId, entry);
        if(!entry.blocked) schedulePendingActionRetryTimer(entry);
        return;
    }
    if(entry.replayAttempts >= SMART_PENDING_ACTION_MAX_REPLAY_ATTEMPTS){
        // Budget exhausted: drop permanently. The mark was already cleared from disk
        // by the persister right before this attempt fired (clear-on-send landed, or
        // the replay would not have run), so there is nothing left to persist.
        smartPendingActionResumes.delete(entry.actionId);
        clearPendingActionFromStorage(entry);
        smartPendingActionResumeLog.push({t:now, event:'dropped-retry-exhausted', kind:entry.kind, nodeId:entry.nodeId, attempts:entry.replayAttempts});
        return;
    }
    entry.nextRetryAt = now + SMART_PENDING_ACTION_RETRY_BACKOFF_MS[Math.min(entry.replayAttempts - 1, SMART_PENDING_ACTION_RETRY_BACKOFF_MS.length - 1)];
    // Write the mark back. The record carries the counter (replayAttempts) and the
    // backoff deadline (nextRetryAt) so a reload resumes with the same budget.
    const nodes = (typeof canvasState !== 'undefined' && canvasState?.nodes) || [];
    const node = freshNode || nodes.find(n => n && n.id === entry.nodeId);
    if(node){
        if(!Array.isArray(node.pendingActionResumes)) node.pendingActionResumes = [];
        node.pendingActionResumes = node.pendingActionResumes.filter(rec => rec?.actionId !== entry.actionId);
        node.pendingActionResumes.push({actionId:entry.actionId, kind:entry.kind, payload:entry.payload, enqueuedAt:entry.createdAt, replayAttempts:entry.replayAttempts, nextRetryAt:entry.nextRetryAt});
    }
    // Re-queue (the dispatcher removed the entry from the Map before the attempt fired).
    smartPendingActionResumes.set(entry.actionId, entry);
    smartPendingActionResumeLog.push({t:now, event:'replay-scheduled-retry', kind:entry.kind, nodeId:entry.nodeId, attempt:entry.replayAttempts, retryInMs:entry.nextRetryAt - now});
    schedulePendingActionRetryTimer(entry);
    // Persist the written-back mark NOW (not on the 3s debounce): the mark is a
    // durable node field, so the app's pagehide crash-recovery flush
    // (flushPendingCanvasSaveOnExit — the only registered pagehide listener) sees a
    // durable-snapshot diff and saves immediately. Dispatched through the built-in
    // Event API on purpose: the layer ratchet (tests/test_canvas_core_layer.py)
    // forbids any new bare reference from this module to a smart-canvas top-level
    // name, and #201 track 1 will later interface-ify this module properly.
    try { window.dispatchEvent(new Event('pagehide')); } catch(error){ /* #348: 尽力而为——pagehide 监听器自身出错不影响退避重排已完成 */ }
}
function hasSmartPendingActionResume(kind, nodeId, projectId){
    for(const entry of smartPendingActionResumes.values()){
        if(entry.kind === kind && entry.nodeId === nodeId
            && (!projectId || !entry.payload?.projectId || entry.payload.projectId === projectId)) return true;
    }
    return false;
}
// Replay live-node gates after save-settle. Non-conversation entries are removed
// before fetch; conversation keeps one in-flight claim until confirmed. Node gone => drop.
async function resumeSmartPendingActionResumes(canvasNodes){
    const nodes = Array.isArray(canvasNodes) ? canvasNodes : [];
    // #197: seed the in-memory queue from marks persisted on nodes. After a reload the
    // Map is empty and the persisted mark on the node IS the "not-yet-sent" ledger
    // (clear-on-send removes it from disk the moment the fetch fires — no mark means
    // already sent, and the gate's own recovery path picks it up). In-session entries
    // already carry their live replay closure: they match their persisted record by
    // actionId and are not seeded twice.
    for(const node of nodes){
        const records = Array.isArray(node?.pendingActionResumes) ? node.pendingActionResumes : [];
        for(const rec of records){
            if(!rec || !rec.kind || !node?.id) continue;
            const alreadyQueued = [...smartPendingActionResumes.values()].some(e => e.kind === rec.kind && e.nodeId === node.id && (rec.kind === 'conversation' && rec.payload?.requestId ? e.payload?.requestId === rec.payload.requestId : (rec.actionId ? e.actionId === rec.actionId : true)));
            if(alreadyQueued) continue;
            const actionId = rec.actionId || `action-${rec.kind}-seeded-${smartPendingActionResumeSeq}`;
            const attempts = Number(rec.replayAttempts || 0);
            if(rec.kind !== 'conversation' && attempts >= SMART_PENDING_ACTION_MAX_REPLAY_ATTEMPTS){
                // #198: the retry budget was exhausted in an earlier session — the
                // persisted mark is dead weight now; drop it (the next save persists
                // the removal) instead of firing one more doomed attempt.
                node.pendingActionResumes = node.pendingActionResumes.filter(r => r?.actionId !== actionId);
                smartPendingActionResumeLog.push({t:Date.now(), event:'dropped-retry-exhausted', kind:String(rec.kind), nodeId:String(node.id), attempts});
                continue;
            }
            const queueKey = rec.kind === 'conversation'
                ? `action-conversation-${JSON.stringify([rec.payload?.projectId || '', String(node.id), rec.payload?.requestId || actionId])}` : actionId;
            smartPendingActionResumes.set(queueKey, {actionId, queueKey, kind:String(rec.kind), nodeId:String(node.id), replay:null, payload:rec.payload || null, createdAt:Number(rec.enqueuedAt), releasing:false, seededFromStorage:true, replayAttempts:attempts, nextRetryAt:Number(rec.nextRetryAt || 0)});
            smartPendingActionResumeLog.push({t:Date.now(), event:'seeded', kind:String(rec.kind), nodeId:String(node.id), attempts});
        }
    }
    if(!smartPendingActionResumes.size) return;
    // The registered persister clears non-conversation marks before sending.
    // For conversation it instead verifies/migrates the durable original outbox.
    const persister = smartPendingActionPersister();
    for(const entry of [...smartPendingActionResumes.values()]){
        if(entry.releasing || entry.blocked) continue; // one claim across save-settle, first send and reload
        const live = nodes.find(n => n && n.id === entry.nodeId);
        if(!live){
            smartPendingActionResumes.delete(entry.queueKey || entry.actionId);
            clearPendingActionFromStorage(entry);
            smartPendingActionResumeLog.push({t:Date.now(), event:'dropped-node-gone', kind:entry.kind, nodeId:entry.nodeId});
            continue;
        }
        // #198: bounded-retry backoff — a failed replay is re-queued with a future
        // nextRetryAt; save-settle passes before then must NOT re-fire it (the
        // write-back autosave settles one shortly after the failure). The retry timer
        // re-runs this pass when the window elapses.
        if(Number(entry.nextRetryAt || 0) > Date.now()){
            schedulePendingActionRetryTimer(entry);
            continue;
        }
        entry.releasing = true;
        if(persister){
            let cleared = false;
            if(entry.kind === 'conversation'){
                try { cleared = (await persister(entry)) === true; } catch(error) {
                    entry.conversationConflict = error.conversationConflict === true;
                    toast(error.message || tr('smart.conversationSendFailed'));
                    handlePendingActionReplayFailure(entry, live);
                    continue;
                }
            } else {
                cleared = (await persister(entry)) === true;
            }
            if(!cleared){
                entry.releasing = false;
                smartPendingActionResumeLog.push({t:Date.now(), event:'clear-persist-pending', kind:entry.kind, nodeId:entry.nodeId});
                continue; // mark still on disk; retry on the next save settle
            }
        }
        // Non-deduplicated gates remain single-shot. Conversation holds the claim.
        if(entry.kind !== 'conversation') smartPendingActionResumes.delete(entry.actionId);
        let replay = entry.replay;
        if(typeof replay !== 'function'){
            // #197: seeded from a persisted mark after a reload — the live closure is
            // gone; rebuild it from the serializable payload registered by the gate.
            const rebuild = smartPendingActionRebuilderFor(entry.kind);
            if(typeof rebuild !== 'function'){
                smartPendingActionResumeLog.push({t:Date.now(), event:'replay-missing-rebuilder', kind:entry.kind, nodeId:entry.nodeId});
                continue;
            }
            try { replay = rebuild(entry, live); } catch(error){
                smartPendingActionResumeLog.push({t:Date.now(), event:'replay-rebuild-failed', kind:entry.kind, nodeId:entry.nodeId, error:error?.message || String(error)});
                continue;
            }
        }
        if(typeof replay !== 'function'){
            smartPendingActionResumeLog.push({t:Date.now(), event:'replay-missing', kind:entry.kind, nodeId:entry.nodeId});
            continue;
        }
        // Fire-and-forget (void) like resumeSmartGenerationSubmission: replays can run
        // for minutes (video task polling) and must not block the markAutosaveSaved hook.
        void (async () => {
            let replayError = null;
            let outcome;
            const beforeOutput = entry.kind === 'local-edit' ? String(live?.output_asset_id || '') : '';
            try {
                outcome = await replay(live);
            } catch(error){ replayError = error; }
            const fresh = (typeof canvasState !== 'undefined' && canvasState?.nodes || []).find(n => n && n.id === entry.nodeId) || live;
            // A handled local-edit failure can already have a paid receipt; never send it again.
            const settled = (entry.kind === 'video' || entry.kind === 'local-edit') && typeof outcome === 'boolean';
            const succeeded = !replayError && (settled || smartPendingActionReplaySucceeded(entry.kind, beforeOutput, fresh));
            if(succeeded){
                if(entry.kind === 'conversation') smartPendingActionResumes.delete(entry.queueKey || entry.actionId);
                const event = settled && !outcome ? (entry.kind === 'local-edit' ? 'handled-local-edit' : 'not-admitted') : 'replayed';
                smartPendingActionResumeLog.push({t:Date.now(), event, kind:entry.kind, nodeId:entry.nodeId});
            } else {
                // Non-conversation needs #198 write-back. Conversation's failure
                // handler retains only runtime state: its mark may be consumed.
                const detail = replayError ? (replayError?.message || String(replayError)) : 'no-observable-effect';
                smartPendingActionResumeLog.push({t:Date.now(), event:'replay-failed', kind:entry.kind, nodeId:entry.nodeId, error:detail});
                if(typeof toast === 'function') toast((replayError ? String(replayError?.message || '').slice(0, 160) : '') || tr('smart.errRunFailed'));
                entry.conversationConflict = replayError?.conversationConflict === true;
                handlePendingActionReplayFailure(entry, fresh);
            }
        })();
    }
}
if(typeof window !== 'undefined'){
    // Test observability handles: publish this module's own state only (no cross-module reads).
    window.__fcPendingActionResumes = smartPendingActionResumes;
    window.__fcPendingActionResumeLog = smartPendingActionResumeLog;
}

const SMART_REFERENCE_IMAGE_MAX = 20;
function promptNodeLLMInputText(node, ctx=canvasCore.smartLoopContext){
    const upstream = promptNodeUpstreamPromptText(node, ctx).trim();
    const instruction = String(node?.llmInstruction || '').trim() || promptNodePromptItems(node).join('\n\n').trim();
    return [upstream, instruction].filter(Boolean).join('\n\n');
}
function videoProviderPlatform(providerId){
    const p = (apiProviders || []).find(x => x.id === providerId);
    const proto = String(p?.protocol || '').toLowerCase();
    const base = String(p?.base_url || '').toLowerCase();
    if(proto === 'apimart' || base.includes('apimart.ai')) return 'apimart';
    if(proto === 'volcengine' || providerId === 'volcengine') return 'volcengine';
    return '';
}
function rhMediaForRun(prompt, refs){
    const cleanRefs = (refs || []).filter(ref => ref?.url);
    return {
        refs:cleanRefs,
        image:imageRefsOnly(cleanRefs),
        video:videoRefsOnly(cleanRefs),
        audio:audioRefsOnly(cleanRefs),
        prompt:String(prompt || '').trim()
    };
}
function applyUploadedUrlsToSmartRefs(refs, sourceSettings=settings){
    return (refs || []).map(ref => {
        if(!ref?.url) return ref;
        const sourceUrl = mediaRefSourceUrl(ref);
        const url = tempShUploadedUrlFor(sourceUrl, sourceSettings);
        return url && url !== ref.url ? {...ref, url, originalLocalUrl:ref.originalLocalUrl || ref.url} : ref;
    });
}
function manualSmartMediaLinks(sourceSettings=settings){
    return ((sourceSettings || settings).videoTempShLinks || []).filter(item => item?.manual === true && item?.url);
}
function applySmartTaskProgress(taskId, progress){
    const normalizedTaskId = String(taskId || '').trim();
    if(!normalizedTaskId || !progress || typeof progress !== 'object') return false;
    let changed = false;
    canvasState.nodes.forEach(node => {
        const tasks = Array.isArray(node?.pendingTasks) ? node.pendingTasks : [];
        tasks.forEach(task => {
            if(String(task?.taskId || task?.task_id || '') !== normalizedTaskId) return;
            const next = JSON.stringify(progress);
            if(JSON.stringify(task.progress || {}) === next) return;
            task.progress = {...progress};
            changed = true;
        });
    });
    const taskLog = (canvas?.history || []).find(log => smartHistoryTaskId(log) === normalizedTaskId);
    if(taskLog){
        const nextProgress = {...progress, failed:taskLog.status === 'failed' || Boolean(progress.failed)};
        if(JSON.stringify(taskLog.progress || {}) !== JSON.stringify(nextProgress)){
            taskLog.progress = nextProgress;
            changed = true;
        }
    }
    if(changed){
        canvasCore.render();
        if(smartHistoryModal?.classList.contains('open')) scheduleSmartHistoryWindowRender(true);
    }
    return changed;
}
function aspectRatioForRun(sourceSettings=settings){
    const ratio = sourceSettings.ratio || 'square';
    const presets = {
        square:'1:1', portrait:'2:3', landscape:'3:2', portrait43:'3:4',
        landscape43:'4:3', story:'9:16', wide:'16:9', ultrawide:'21:9', ultratall:'9:21',
        portrait45:'4:5', landscape45:'5:4', portrait14:'1:4', landscape14:'4:1', portrait18:'1:8', landscape18:'8:1'
    };
    if(ratio === 'custom' || ratio === 'source'){
        const explicit = String(sourceSettings.customRatio || '').trim();
        if(explicit) return explicit;
        const parsed = parseSizePair(sizeForRun(sourceSettings));
        if(parsed) return canvasCore.reducedAspectRatio(parsed.width, parsed.height);
        return '';
    }
    return presets[ratio] || '1:1';
}
function sleep(ms){ return new Promise(resolve => setTimeout(resolve, ms)); }
