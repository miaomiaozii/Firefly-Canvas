// 画布撤销/重做模块（从 smart-canvas.js 抽离，#159 P2b）。
// 撤销/重做栈管理、快照、按钮同步、媒体悬空引用过滤。
// 引用主脚本全局（canvas/nodes/canvasState.selectedId/canvasState.selectedIds/canvasState.selectedImage/toast/tr/render
// scheduleSave/canvasState.activeComposerSubject/canvasState.lastComposerNodeId/canvasState.projectMediaLibrary 等），
// 本文件含顶层状态声明与函数定义，先于 smart-canvas.js 加载，
// 所有调用都发生在主脚本全局初始化之后，安全。
// 注意：媒体归档延迟（scheduleMediaArchive/cancelPendingMediaArchives）属 P2d 领域，
// 仍留在主脚本；restoreSmartProjectOriginalUndo 深度依赖主脚本其他函数，也留在主脚本。

const UNDO_LIMIT = 40;
const undoStack = [];
const redoStack = [];
let undoSuppressed = false;
let pendingUndoSnapshot = null;
let undoHistoryEpoch = 0;
const pendingUndoRemoteBaselines = new WeakMap(); // runtime-only receipt deduplication
let redoPushing = false;
let pendingAgentHostSettingsUndo = null; // one settings history transaction, never a canvas save
const smartUndoButton = document.getElementById('smartUndoButton');
const smartRedoButton = document.getElementById('smartRedoButton');
const agentUndoNotices = new Map();
const agentUndoNoticeBar = document.getElementById('agentUndoNotice');
let locateAgentUndoNoticeNode = null;

function agentUndoNoticeKey(){
    const projectId = undoStackProjectId();
    return projectId && canvas?.id ? `firefly.agentUndoNotice:${JSON.stringify([projectId, canvas.id])}` : '';
}
function readAgentUndoNotice(key){
    if(!key) return null;
    if(agentUndoNotices.has(key)) return agentUndoNotices.get(key);
    let notice = null;
    try { notice = JSON.parse(localStorage.getItem(key) || 'null'); } catch(error) { console.warn('Unable to read Agent undo notice', error); /* #348: use in-memory notice when storage is unavailable */ }
    if(!notice || typeof notice.nodeId !== 'string' || !notice.nodeId || !['backward','forward'].includes(notice.direction)) notice = null;
    agentUndoNotices.set(key, notice);
    return notice;
}
function syncAgentUndoNotice(){
    if(!agentUndoNoticeBar) return;
    const notice = readAgentUndoNotice(agentUndoNoticeKey());
    agentUndoNoticeBar.hidden = !notice;
    if(!notice) return;
    const node = canvasState.nodes.find(item => item.id === notice.nodeId && item.type === 'smart-agent');
    const host = ['pi','codex'].includes(notice.host) ? notice.host : '';
    const active = node && agentNodeHost(node);
    document.getElementById('agentUndoNoticeText').textContent = '上次尝试：原默认无法确认，当时设置未变，撤销/重做记录保留。手动设置将算作新编辑。';
    const button = document.getElementById('agentUndoNoticeSettings');
    button.disabled = !node || !host || active !== host;
    button.title = !node ? '该 Agent 节点已不存在' : !host ? '旧提示未记录目标宿主' : active !== host ? '目标宿主未激活，设置只读' : '';
}
function showAgentUndoNotice(nodeId, direction, host){
    const key = agentUndoNoticeKey();
    if(!key) return;
    const notice = {nodeId, direction, host};
    agentUndoNotices.set(key, notice);
    try { localStorage.setItem(key, JSON.stringify(notice)); } catch(error) { console.warn('Unable to persist Agent undo notice', error); /* #348: keep the notice visible in memory */ }
    syncAgentUndoNotice();
}
function dismissAgentUndoNotice(){
    const key = agentUndoNoticeKey();
    if(!key) return;
    agentUndoNotices.set(key, null);
    try { localStorage.removeItem(key); } catch(error) { console.warn('Unable to dismiss stored Agent undo notice', error); /* #348: keep it dismissed in memory */ }
    syncAgentUndoNotice();
}
async function openAgentUndoNoticeSettings(){
    const key = agentUndoNoticeKey(), projectId = undoStackProjectId();
    const notice = readAgentUndoNotice(key);
    const target = () => key && agentUndoNoticeKey() === key && readAgentUndoNotice(key) === notice
        && canvasState.nodes.find(item => item.id === notice?.nodeId && item.type === 'smart-agent' && agentNodeHost(item) === notice.host);
    let node = target();
    if(!node || !['pi','codex'].includes(notice.host)){ syncAgentUndoNotice(); return; }
    const state = getAgentTuiState(node.id);
    agentSyncHostView(node, state);
    if(agentIsReadonly(state)){
        if(state.composing || state.settingsPending || state.attachWorking){ toast('节点忙碌，请稍后查看设置'); return; }
        await agentViewHost(node.id, projectId, state.activeHost);
    }
    node = target();
    if(!node || agentIsReadonly(state)) return;
    if(agentDockState(node)){
        if(agentDockIsCollapsed(node.id)) agentDockCollapseToggle(node.id);
    } else if(!locateAgentUndoNoticeNode?.(node.id)) return;
    while(state._replayInFlight && state._replayPromise) await state._replayPromise;
    if(!target() || agentIsReadonly(state)) return;
    if(agentParametersLocked(state)){ toast('节点忙碌，请稍后查看设置'); return; }
    const anchor = Array.from(document.querySelectorAll('[data-agent-model-picker]'))
        .find(el => el.getAttribute('data-agent-model-picker') === node.id);
    if(anchor) await openAgentModelPicker(node.id, projectId, 'model', anchor);
}
window.addEventListener('studio-canvas-selection-sync', event => {
    if(event.detail?.locate) locateAgentUndoNoticeNode = event.detail.locate;
    syncAgentUndoNotice();
});
document.getElementById('agentUndoNoticeClose')?.addEventListener('click', dismissAgentUndoNotice);
document.getElementById('agentUndoNoticeSettings')?.addEventListener('click', () => { void openAgentUndoNoticeSettings(); });

function undoActionLabel(snapshot){
    if(snapshot?.agentHostSettingsEdit) return tr('smart.undoActionAgentSettings');
    if(snapshot?.projectOriginalDelete) return tr('smart.undoActionOriginal');
    // The delta keeps its original direction on both stacks, even after reload (#612).
    const changes = snapshot?.actionDelta?.changes;
    if(!Array.isArray(changes) || !changes.length) return '';
    const count = (collection, added) => changes.filter(change => change.path?.length === 2
        && change.path[0] === collection && change.beforePresent === !added && change.afterPresent === added).length;
    const removed = count('nodes', false), added = count('nodes', true);
    if(removed && !added) return tr('smart.undoActionDeleteNodes').replace('{count}', String(removed));
    if(added && !removed) return tr('smart.undoActionAddNodes').replace('{count}', String(added));
    const removedEdges = count('connections', false), addedEdges = count('connections', true);
    if(!added && !removed){
        if(removedEdges && !addedEdges) return tr('smart.undoActionDisconnect');
        if(addedEdges && !removedEdges) return tr('smart.undoActionConnect');
    }
    if(changes.every(change => change.path?.[0] === 'annotations')) return tr('smart.undoActionAnnotation');
    if(changes.every(change => change.path?.[0] === 'nodes' && change.path.length > 2)){
        const fields = new Set(changes.map(change => change.path[2]));
        fields.delete('userTouchedAt');
        if(fields.size && [...fields].every(field => ['x','y','w','h'].includes(field))) return tr('smart.undoActionLayout');
        if(fields.has('title') && [...fields].every(field => ['title','titleTouched'].includes(field))) return tr('smart.undoActionRename');
    }
    return tr('smart.undoActionCanvasEdit');
}

function syncUndoRedoButtons(){
    for(const [button, stack, direction] of [[smartUndoButton, undoStack, 'undo'], [smartRedoButton, redoStack, 'redo']]){
        if(!button) continue;
        const snapshot = stack[stack.length - 1];
        button.disabled = !snapshot;
        const action = snapshot && (undoActionLabel(snapshot) || tr('smart.undoActionCanvasEdit'));
        button.title = action ? tr(`smart.${direction}ActionTitle`).replace('{action}', action) : tr(`smart.${direction}Shortcut`);
    }
}

function canvasUndoDeltaTools(){
    const core = window.canvasCore;
    return typeof core?.smartCanvasActionDelta === 'function' && typeof core?.applySmartCanvasDelta === 'function'
        ? {build:core.smartCanvasActionDelta, apply:core.applySmartCanvasDelta} : null;
}

function undoHasDuplicateAssets(images){
    if(!Array.isArray(images)) return false;
    const seen = new Set();
    return images.some(image => {
        const id = image?.asset_id;
        if(!id) return false;
        if(seen.has(id)) return true;
        seen.add(id);
        return false;
    });
}

function mergeCanvasUndoValue(base, next, live, field){
    const merge = window.FireflyProjectCanvasMutations.mergeCanvasValue;
    if(field === 'images' && Array.isArray(base) && Array.isArray(next) && Array.isArray(live)
        && (undoHasDuplicateAssets(base) || undoHasDuplicateAssets(next))){
        const display = new Map();
        const comparable = images => images.map(image => {
            if(!image?.asset_id) return image;
            const plain = {...image};
            if(plain.url === projectMediaUrl(plain.asset_id)) delete plain.url;
            if(plain.preview_url === projectMediaPreviewUrl(plain.asset_id)) delete plain.preview_url;
            return plain;
        });
        // Compare the entire ordered list. Only generated project display URLs
        // may differ; repeated assets have no reliable per-item merge identity.
        if(window.canvasCore.smartCanvasDataEqual(comparable(base), comparable(live))){
            for(const image of live){
                if(image?.asset_id && image.url === projectMediaUrl(image.asset_id)) display.set(image.asset_id, image);
            }
            return next.map(image => {
                const current = display.get(image?.asset_id);
                if(!current || image.url) return image;
                return {...image, url:current.url, ...(image.preview_url === undefined && current.preview_url === projectMediaPreviewUrl(image.asset_id)
                    ? {preview_url:current.preview_url} : {})};
            });
        }
    }
    return merge(base, next, live, field);
}

// #392: 封口只针对本版本尚未封口的动作。调用方须在保存/远端接收前调用，
// 否则之后到达的远端实体会被误当成本次动作；旧持久快照绝不猜测或迁移。
// capture 尚未 commit 时，远端应用后还须传 {afterRemote:true}：将已记录的本地
// 前缀反向应用到新 live 基线上，再开放同一 capture 的异步后续（不把远端算进去）。
function finalizePendingCanvasUndo({afterRemote=false, materializedMedia=null}={}){
    if(materializedMedia){
        const rewrite = window.canvasCore?.reconcileCanvasDeltaMediaReferences;
        if(typeof rewrite !== 'function') return;
        for(const snapshot of [...undoStack, ...redoStack, pendingUndoSnapshot]){
            if(snapshot?.actionDeltaVersion === 1 && snapshot.actionDelta){
                snapshot.actionDelta = rewrite(snapshot.actionDelta, materializedMedia.frozen, materializedMedia.imported);
            }
        }
        return;
    }
    const tools = canvasUndoDeltaTools();
    if(!tools || !canvas) return;
    const after = canvasUndoContents(snapshotForUndo());
    if(afterRemote && pendingUndoSnapshot?.actionDeltaVersion === 1
        && (!pendingUndoRemoteBaselines.has(pendingUndoSnapshot)
            || tools.build(pendingUndoRemoteBaselines.get(pendingUndoSnapshot), after).changes.length)){
        try {
            const rebased = tools.apply(after, pendingUndoSnapshot.actionDelta || {version:1, changes:[]}, {
                direction:'backward', mergeValue:window.FireflyProjectCanvasMutations?.mergeCanvasValue ? mergeCanvasUndoValue : undefined
            });
            if(rebased.conflicts?.length){ toast(rebased.conflicts[0]?.message || tr('smart.toastSaveFail')); return; }
            Object.assign(pendingUndoSnapshot, canvasUndoContents(rebased.canvas));
            delete pendingUndoSnapshot.actionDelta;
            pendingUndoRemoteBaselines.set(pendingUndoSnapshot, after);
        } catch(err){ toast(err?.message || tr('smart.toastSaveFail')); return; }
    }
    let changed = false, durableChange = false;
    const seal = snap => {
        if(snap?.actionDeltaVersion !== 1 || (snap.actionDelta && snap !== pendingUndoSnapshot) || snap.projectOriginalDelete) return;
        const delta = tools.build(canvasUndoContents(snap), after);
        if(snap.actionDelta){
            // Saving seals a prefix, not the open capture. Re-measure its local
            // fields, but do not absorb identities first received after sealing.
            // Explicit afterRemote rebasing opens a fresh prefix for new entities.
            const createdPaths = new Set(snap.actionDelta.changes.filter(change =>
                change.path.length === 2 && !change.beforePresent).map(change => JSON.stringify(change.path)));
            delta.changes = delta.changes.filter(change => change.path.length !== 2 || change.beforePresent
                || !['nodes', 'connections'].includes(change.path[0]) || createdPaths.has(JSON.stringify(change.path)));
        }
        // thumb-detach 的 commit 发生在真正修改之前；尚无变化的 capture 必须
        // 留给后续 scheduleSave/接收前封口，不能永久锁死成空动作。
        if(snap === pendingUndoSnapshot && !delta.changes.length && !snap.actionDelta) return;
        if(JSON.stringify(snap.actionDelta) === JSON.stringify(delta)) return;
        snap.actionDelta = delta;
        if(delta.changes.length){
            durableChange = true;
            if(undoStack.includes(snap) && !redoPushing) redoStack.length = 0;
        }
        changed = true;
    };
    undoStack.forEach(seal);
    if(!afterRemote) seal(pendingUndoSnapshot);
    for(let index = undoStack.length - 1; index >= 0; index--){
        const snap = undoStack[index];
        if(snap.actionDeltaVersion === 1 && snap.actionDelta && !snap.actionDelta.changes.length && !snap.projectOriginalDelete){
            undoStack.splice(index, 1);
            changed = true;
        }
    }
    if(undoStack.length > UNDO_LIMIT){
        undoStack.splice(0, undoStack.length - UNDO_LIMIT);
        changed = durableChange = true;
    }
    if(changed) syncUndoRedoButtons();
    if(durableChange) scheduleUndoStackPersist();
    else if(changed) undoHistoryEpoch += 1;
}

function capturePendingUndo(){
    undoHistoryEpoch += 1;
    finalizePendingCanvasUndo();
    pendingUndoSnapshot = snapshotForUndo();
}

function commitPendingUndo(){
    if(pendingUndoSnapshot){
        finalizePendingCanvasUndo();
        if(!pendingUndoSnapshot.actionDelta || pendingUndoSnapshot.actionDelta.changes.length) undoStack.push(pendingUndoSnapshot);
        if(undoStack.length > UNDO_LIMIT && (pendingUndoSnapshot.actionDelta || pendingUndoSnapshot.actionDeltaVersion !== 1)) undoStack.shift();
        if(pendingUndoSnapshot.actionDelta?.changes.length && !redoPushing) redoStack.length = 0;
        pendingUndoSnapshot = null;
        syncUndoRedoButtons();
        scheduleUndoStackPersist();
    }
}

function discardPendingUndo(){
    if(pendingUndoSnapshot) undoHistoryEpoch += 1;
    pendingUndoSnapshot = null;
}

function snapshotForUndo(){
    const nodes = canvasCore.smartNodesWithoutDragPreview?.(canvasState.nodes) ?? canvasState.nodes;
    return {
        ...(canvasUndoDeltaTools() ? {actionDeltaVersion:1} : {}),
        nodes: JSON.parse(JSON.stringify(nodes)),
        connections: JSON.parse(JSON.stringify(canvas?.connections || [])),
        selectedId: canvasState.selectedId,
        selectedIds: canvasState.selectedIds.slice(),
        selectedImage: {...canvasState.selectedImage},
        // #272：批注=可持久画布对象 → 进 undo 快照（可撤销）；持久化走 anno_* 租户，不进 canvas.json。
        annotations: (canvasState.annotations || []).map(a => ({...a}))
    };
}

function pushUndo(extra=null){
    if(undoSuppressed) return;
    if(!canvas || canvas.versionRestoreRequiresReload) return;
    finalizePendingCanvasUndo();
    // Settings history records only manual intent, never a node/native binding
    // snapshot. All other callers retain the original snapshot/delta path.
    const snapshot = extra?.agentHostSettingsEdit ? {} : snapshotForUndo();
    if(extra && typeof extra === 'object') Object.assign(snapshot, extra);
    undoStack.push(snapshot);
    // An unsealed new-format candidate is not a history step yet. Let it use a
    // temporary slot until finalization can discard a no-op before FIFO eviction.
    if(undoStack.length > UNDO_LIMIT && (snapshot.actionDelta || snapshot.actionDeltaVersion !== 1 || snapshot.projectOriginalDelete)) undoStack.shift();
    // 新动作等确有差量再使 redo 失效；取消/同值的空动作不能毁掉旧分支。
    if(!redoPushing && redoStack.length && (snapshot.projectOriginalDelete
        || snapshot.actionDeltaVersion !== 1 || snapshot.actionDelta?.changes.length)) redoStack.length = 0;
    syncUndoRedoButtons();
    scheduleUndoStackPersist({provisional: snapshot.actionDeltaVersion === 1 && !snapshot.actionDelta && !snapshot.projectOriginalDelete});
}

// 新差量与旧快照共用恢复副作用，保留 #62/#146 的顺序及选区/批注语义。
function applyCanvasUndoSnapshot(snap, restoredNodes){
    canvasState.nodes = restoredNodes.nodes;
    if(canvas){
        canvas.nodes = canvasState.nodes;
        canvasCore.rebuildMarkedAssetIdsFromNodeFlags();
    }
    if(canvas) canvas.connections = snap.connections;
    canvasState.selectedId = snap.selectedId;
    canvasState.selectedIds = snap.selectedIds;
    canvasState.selectedImage = snap.selectedImage;
    canvasState.annotations = (snap.annotations || []).slice();
    canvasState.activeComposerSubject = null;
    canvasState.lastComposerNodeId = '';
    render();
    canvasCore.renderSmartMarkedPanel();
    canvasCore.syncMarkedImageButtons();
    scheduleSave();
}

// #392 D2/D3: history preserves the exact live execution intents, including
// their queue order. It cannot resurrect old work or silently cancel live work.
function canvasUndoConversationIntentsAllowed(proposedNodes){
    const core = window.canvasCore;
    const live = new Map(canvasState.nodes.map(node => [node.id, core.smartConversationPendingIntents(node)]));
    const proposed = new Map(proposedNodes.map(node => [node.id, core.smartConversationPendingIntents(node)]));
    for(const id of new Set([...live.keys(), ...proposed.keys()])){
        const before = live.has(id) ? live.get(id) : [];
        const after = proposed.has(id) ? proposed.get(id) : [];
        if(!core.smartCanvasDataEqual(before, after)){
            toast(tr('smart.canvasConflict'));
            return false;
        }
    }
    return true;
}

function canvasUndoRestoreContext(){
    return {projectId:undoStackProjectId(), canvasId:canvas.id, epoch:undoHistoryEpoch, pending:pendingUndoSnapshot};
}
function canvasUndoRestoreIsCurrent(context, snap, direction){
    const stack = direction === 'backward' ? undoStack : redoStack;
    return canvas && !canvas.versionRestoreRequiresReload && canvas.id === context.canvasId && undoStackProjectId() === context.projectId
        && undoHistoryEpoch === context.epoch && pendingUndoSnapshot === context.pending && stack[stack.length - 1] === snap;
}

const duplicateUndoConflictDialogs = new WeakSet();
async function handleCanvasUndoConflict(context, snap, direction, conflicts){
    const cards = [];
    for(const conflict of conflicts){
        const path = conflict.path || [];
        const node = canvasState.nodes.find(item => item.id === path[1]?.id);
        const edit = snap.actionDelta.changes.find(change => JSON.stringify(change.path) === JSON.stringify(path));
        if(conflict.name !== 'CanvasCollectionConflict' || path.length !== 3 || path[0] !== 'nodes' || path[2] !== 'images'
            || !node || !(undoHasDuplicateAssets(edit?.before) || undoHasDuplicateAssets(edit?.after))){
            toast(conflicts[0]?.message || tr('smart.toastSaveFail'));
            return;
        }
        cards.push(node.title ? `${node.title} (${node.id})` : node.id);
    }
    const message = trf('smart.undoDuplicateConflict', {cards:[...new Set(cards)].join(', ')});
    if(!window.ffDialog?.ask){ toast(message); return; }
    if(duplicateUndoConflictDialogs.has(snap)) return;
    duplicateUndoConflictDialogs.add(snap);
    try {
        const skip = await window.ffDialog.ask({title:tr('smart.undoDuplicateConflictTitle'), message, danger:true,
            confirmText:tr('smart.undoDuplicateConflictSkip'), cancelText:tr('smart.undoDuplicateConflictKeep')});
        // Explicitly discarding a history entry never applies any part of its delta.
        if(!skip || !canvasUndoRestoreIsCurrent(context, snap, direction)) return;
        (direction === 'backward' ? undoStack : redoStack).pop();
        syncUndoRedoButtons();
        scheduleUndoStackPersist();
    } finally { duplicateUndoConflictDialogs.delete(snap); }
}

// 差量恢复成功后才移动栈。歧义/异常留在原栈，允许用户处理后重试，除非用户明确跳过（#573）；
// redo 复用同一 actionDelta，而不是把恢复过程再算成一个新动作。
async function restoreCanvasUndoDelta(snap, direction){
    const context = canvasUndoRestoreContext();
    const tools = canvasUndoDeltaTools();
    const apply = () => {
        try {
            const shadow = window.canvasCore?.smartCanvasServerShadow;
            const remoteCanvas = shadow && String(shadow.id || shadow.project_id || '') === String(canvas?.id || canvas?.project_id || '') ? shadow : null;
            const result = tools.apply(canvasUndoContents(snapshotForUndo()), snap.actionDelta, {
                direction, remoteCanvas,
                mergeValue:window.FireflyProjectCanvasMutations?.mergeCanvasValue ? mergeCanvasUndoValue : undefined
            });
            if(result.conflicts.length) return result;
            if(canvasUndoConversationIntentsAllowed(result.canvas.nodes)) return result;
        } catch(err){ toast(err?.message || tr('smart.toastSaveFail')); }
        return null;
    };
    let result = apply();
    if(!result) return;
    if(result.conflicts.length) return handleCanvasUndoConflict(context, snap, direction, result.conflicts);
    const current = () => canvasUndoRestoreIsCurrent(context, snap, direction);
    const check = prepareCanvasUndoMedia(result.canvas.nodes, context.projectId, current);
    const media = check && await check;
    if(!current() || (check && !media)) return;
    if(check){
        // A restore receipt or a second window can move the server base during I/O.
        result = apply();
        if(!result) return;
        if(result.conflicts.length) return handleCanvasUndoConflict(context, snap, direction, result.conflicts);
    }
    const restoredNodes = repairUndoMediaImages(result.canvas.nodes, media?.missing);
    const reverse = {...snapshotForUndo(), actionDeltaVersion:1, actionDelta:snap.actionDelta};
    if(snap.keepReplacedMedia) reverse.keepReplacedMedia = true;
    if(direction === 'backward'){
        undoStack.pop();
        redoStack.push(reverse);
        if(redoStack.length > UNDO_LIMIT) redoStack.shift();
    } else {
        redoStack.pop();
        redoPushing = true;
        try { pushUndo(reverse); } finally { redoPushing = false; }
    }
    const currentImages = canvasState.nodes.flatMap(n => n.images || []);
    const restoredAssets = new Set(restoredNodes.nodes.flatMap(n => (n.images || []).map(img => img?.asset_id)).filter(Boolean));
    const lostImages = currentImages.filter(img => img?.asset_id && !restoredAssets.has(img.asset_id));
    undoSuppressed = true;
    try {
        applyCanvasUndoSnapshot({...snap, ...result.canvas}, restoredNodes);
        if(direction === 'forward' && !snap.keepReplacedMedia && lostImages.length) scheduleMediaArchive(lostImages);
    } finally { undoSuppressed = false; }
    announceCanvasUndoMedia(restoredNodes, direction);
    syncUndoRedoButtons();
    scheduleUndoStackPersist();
}

function agentHostSettingsUndoChoice(node){
    const mapped = Object.prototype.hasOwnProperty.call(node, 'agentHostSettings');
    let host = node.agentCli;
    if(!mapped){
        if(host == null) host = 'pi';
        else if(typeof host === 'string') host = host.trim() || 'pi';
    } else if(host === undefined) host = 'pi';
    const settings = node.agentHostSettings;
    if(mapped && (!settings || typeof settings !== 'object' || Array.isArray(settings))){
        throw new Error('无效的 Agent 人工设置');
    }
    const setting = mapped ? (Object.prototype.hasOwnProperty.call(settings, host) ? settings[host] : {model:'', effort:null})
        : {model:node.model ?? '', effort:null};
    if(!setting || !['pi','codex'].includes(host) || typeof setting.model !== 'string'
        || (setting.effort !== null && typeof setting.effort !== 'string')){
        throw new Error('无效的 Agent 人工设置');
    }
    return {host, model:setting.model, effort:setting.effort};
}

// Classic global, called only after the authoritative receiver confirms an edit.
function pushAgentHostSettingsUndo(beforeNode, afterNode){
    if(undoSuppressed || !canvas) return false;
    if(!beforeNode?.id || beforeNode.id !== afterNode?.id) throw new Error('Agent 设置历史缺少相同的节点身份');
    const before = agentHostSettingsUndoChoice(beforeNode);
    const after = agentHostSettingsUndoChoice(afterNode);
    if(JSON.stringify(before) === JSON.stringify(after)) return false;
    pushUndo({agentHostSettingsEdit:{nodeId:beforeNode.id, before, after}});
    return true;
}

async function restoreAgentHostSettingsUndo(snap, direction){
    const label = direction === 'backward' ? '撤销' : '重做';
    if(pendingAgentHostSettingsUndo){ toast(`Agent 设置${label}失败：已有设置历史请求正在处理`); return; }
    const token = {};
    pendingAgentHostSettingsUndo = token;
    try {
        if(!canvas || !undoStackProjectId()) throw new Error('当前画布没有项目上下文');
        const context = canvasUndoRestoreContext();
        const assertCurrent = () => {
            if(!canvasUndoRestoreIsCurrent(context, snap, direction)){
                throw new Error('历史上下文已变化，未移动撤销/重做记录');
            }
        };
        const edit = snap.agentHostSettingsEdit;
        const target = direction === 'backward' ? edit.before : edit.after;
        const expected = direction === 'backward' ? edit.after : edit.before;
        // Persisted history is input too: never let an absent/malformed pair
        // silently omit expected and fall back to an unconditional settings POST.
        if(typeof edit.nodeId !== 'string' || !edit.nodeId || ![target, expected].every(value => value
            && Object.keys(value).sort().join(',') === 'effort,host,model'
            && ['pi','codex'].includes(value.host) && typeof value.model === 'string'
            && (value.effort === null || typeof value.effort === 'string'))){
            throw new Error('Agent 设置历史格式无效');
        }
        const currentNode = () => {
            const node = canvasState.nodes.find(node => node.id === edit.nodeId);
            if(!node) throw new Error('Agent 节点已不存在');
            return node;
        };
        assertCurrent();
        currentNode();
        const response = await fetch(`/api/projects/${encodeURIComponent(context.projectId)}/agent-nodes/${encodeURIComponent(edit.nodeId)}/settings`, {
            method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify({...target, expected, user_edit:true}),
        });
        assertCurrent();
        const data = await response.json();
        assertCurrent();
        if(!response.ok){
            const detail = data?.detail;
            if(detail?.code === 'agent_default_unverified'){
                showAgentUndoNotice(edit.nodeId, direction, target.host);
                return;
            }
            throw new Error(`${detail?.code || `HTTP ${response.status}`}：${detail?.message || (typeof detail === 'string' ? detail : '设置事务被拒绝')}`);
        }
        if(data?.success !== true || data.persisted === false || !data.canvas) throw new Error('服务端未确认设置已保存');
        // Render is allowed inside the receiver, history mutation is not. Check
        // both sides of that synchronous boundary and never replay bindings or
        // the previous userTouchedAt. Ordinary scheduleSave is not used here.
        const before = JSON.parse(JSON.stringify(currentNode()));
        assertCurrent();
        const accepted = canvasCore.receiveAgentSettingsCanvas(data.canvas, {
            before, fields:['agentCli','agentHostSettings','model'], recordUndo:false,
        });
        assertCurrent();
        if(accepted !== true) throw new Error('权威设置回包未被当前画布接受');
        applyAgentHostSettingsAuthority(edit.nodeId, data);
        assertCurrent();
        const source = direction === 'backward' ? undoStack : redoStack;
        const destination = direction === 'backward' ? redoStack : undoStack;
        source.pop();
        destination.push(snap);
        if(destination.length > UNDO_LIMIT) destination.shift();
        syncUndoRedoButtons();
        scheduleUndoStackPersist();
        toast(tr(direction === 'backward' ? 'smart.toastUndone' : 'smart.toastRedone'));
    } catch(err){
        toast(`Agent 设置${label}失败：${err?.message || err}`);
    } finally {
        if(pendingAgentHostSettingsUndo === token) pendingAgentHostSettingsUndo = null;
    }
}

async function performUndo(){
    if(canvas?.versionRestoreRequiresReload) return;
    finalizePendingCanvasUndo();
    // #146: 撤销时取消所有待归档，避免撤销恢复的节点引用已归档资产 → 404。
    cancelPendingMediaArchives();
    while(undoStack.length){
        const next = undoStack[undoStack.length - 1];
        if(next.agentHostSettingsEdit){ await restoreAgentHostSettingsUndo(next, 'backward'); return; }
        if(!next.projectOriginalDelete && next.actionDeltaVersion === 1 && next.actionDelta && canvasUndoDeltaTools()){
            if(!next.actionDelta.changes.length){ undoStack.pop(); scheduleUndoStackPersist(); continue; }
            await restoreCanvasUndoDelta(next, 'backward');
            return;
        }
        const snap = next;
        if(snap.projectOriginalDelete){
            const context = canvasUndoRestoreContext();
            try {
                await restoreSmartProjectOriginalUndo(snap);
                if(!canvasUndoRestoreIsCurrent(context, snap, 'backward')) return;
                undoStack.pop();
                syncUndoRedoButtons();
                toast(tr('smart.toastUndone'));
                scheduleUndoStackPersist();
                return;
            } catch(err){
                if(err.permanentUndoFailure && canvasUndoRestoreIsCurrent(context, snap, 'backward')){
                    undoStack.pop();
                    scheduleUndoStackPersist();
                    continue;
                }
                toast(err?.message || tr('smart.toastSaveFail'));
                return;
            }
        }
        if(!canvasUndoConversationIntentsAllowed(snap.nodes)) return;
        const context = canvasUndoRestoreContext();
        const current = () => canvasUndoRestoreIsCurrent(context, snap, 'backward');
        const check = prepareCanvasUndoMedia(snap.nodes, context.projectId, current);
        const media = check && await check;
        if(!current() || check && !media || !canvasUndoConversationIntentsAllowed(snap.nodes)) return;
        const restoredNodes = repairUndoMediaImages(snap.nodes, media?.missing);
        const reverse = snapshotForUndo();
        delete reverse.actionDeltaVersion; // 旧条目的反向条目也保持旧快照语义，不隐式迁移。
        undoStack.pop();
        redoStack.push(reverse);
        if(redoStack.length > UNDO_LIMIT) redoStack.shift();
        undoSuppressed = true;
        try { applyCanvasUndoSnapshot(snap, restoredNodes); }
        finally { undoSuppressed = false; }
        announceCanvasUndoMedia(restoredNodes, 'backward');
        syncUndoRedoButtons();
        scheduleUndoStackPersist();
        return;
    }
    toast(tr('smart.toastNoUndo'));
    syncUndoRedoButtons();
}

async function performRedo(){
    if(canvas?.versionRestoreRequiresReload) return;
    finalizePendingCanvasUndo();
    // #146: 重做时同样取消待归档（重做删除会让节点再次消失，归档应重新调度）。
    cancelPendingMediaArchives();
    while(redoStack.length){
        const next = redoStack[redoStack.length - 1];
        if(next.agentHostSettingsEdit){ await restoreAgentHostSettingsUndo(next, 'forward'); return; }
        if(!next.projectOriginalDelete && next.actionDeltaVersion === 1 && next.actionDelta && canvasUndoDeltaTools()){
            await restoreCanvasUndoDelta(next, 'forward');
            return;
        }
        const snap = next;
        if(snap.projectOriginalDelete){ redoStack.pop(); continue; }
        if(!canvasUndoConversationIntentsAllowed(snap.nodes)) return;
        const context = canvasUndoRestoreContext();
        const current = () => canvasUndoRestoreIsCurrent(context, snap, 'forward');
        const check = prepareCanvasUndoMedia(snap.nodes, context.projectId, current);
        const media = check && await check;
        if(!current() || check && !media || !canvasUndoConversationIntentsAllowed(snap.nodes)) return;
        const restoredNodes = repairUndoMediaImages(snap.nodes, media?.missing);
        const reverse = snapshotForUndo();
        delete reverse.actionDeltaVersion;
        redoStack.pop();
        undoStack.push(reverse);
        if(undoStack.length > UNDO_LIMIT) undoStack.shift();
        // #146: 计算重做后丢失的图片（当前有、恢复后无），重新调度归档。
        const currentImages = [];
        canvasState.nodes.forEach(n => currentImages.push(...(n.images || [])));
        const restoredImageIds = new Set();
        restoredNodes.nodes.forEach(n => (n.images || []).forEach(img => {
            const id = img?.asset_id || '';
            if(id) restoredImageIds.add(id);
        }));
        const lostImages = currentImages.filter(img => {
            const id = img?.asset_id || '';
            return id && !restoredImageIds.has(id);
        });
        undoSuppressed = true;
        try {
            applyCanvasUndoSnapshot(snap, restoredNodes);
            // #146: 重做删除后，对丢失的图片重新调度归档。
            if(lostImages.length) scheduleMediaArchive(lostImages);
        } finally { undoSuppressed = false; }
        announceCanvasUndoMedia(restoredNodes, 'forward');
        syncUndoRedoButtons();
        scheduleUndoStackPersist();
        return;
    }
    toast(tr('smart.toastNoRedo'));
    syncUndoRedoButtons();
}

function canvasUndoImageAssetIds(nodes){
    return new Set((nodes || []).flatMap(node => (node?.images || []).map(image => String(image?.asset_id || ''))).filter(Boolean));
}

function announceCanvasUndoMedia(restored, direction){
    toast(tr(restored.dropped ? 'smart.undoMediaUnavailable' : direction === 'backward' ? 'smart.toastUndone' : 'smart.toastRedone'));
}

function repairUndoMediaImages(snapshotNodes, missing=new Set(), {inPlace=false}={}){
    let dropped = 0;
    const nodes = (snapshotNodes || []).map(node => {
        if(!Array.isArray(node?.images)) return node;
        const names = [];
        const images = node.images.flatMap(image => {
            const assetId = String(image?.asset_id || '');
            if(assetId && missing.has(assetId)){
                names.push(String(image.name || assetId));
                return [];
            }
            // Undo deltas are stored without computed URLs. Render from the
            // project-owned file immediately, independently of the next PATCH.
            return [assetId && !image.url ? hydrateProjectMediaReferences(image) : image];
        });
        dropped += names.length;
        if(names.length){
            // #775: never rewrite an undo snapshot. A confirmed #773 edit instead
            // keeps the live node identity and uses the full canvas for frame ownership.
            const target = inPlace ? node : {...node};
            if(Number(target._batchTotal) > 0) canvasCore.reflowImageRemoval(target, images.length, inPlace ? canvasState.nodes : snapshotNodes);
            target.images = images;
            target.unavailableUndoMedia = [...new Set([...(node.unavailableUndoMedia || []), ...names])];
            return target;
        }
        return images.every((image, index) => image === node.images[index]) ? node : {...node, images};
    });
    return {nodes, dropped};
}

// #62 B-5(L2): 快照里的媒体若已被硬删（悬空 asset_id），服务端 upsert 校验会 400「项目媒体不存在」，
// 画布会进入持续保存失败死锁。所以恢复前必须确认媒体状态；确认不了就不撤销，不能把快照原样放回。
function prepareCanvasUndoMedia(nodes, projectId, current){
    if(!projectId) return null;
    const live = canvasUndoImageAssetIds(canvasState.nodes);
    const core = window.canvasCore;
    const shadow = core.smartCanvasServerShadow;
    const catalog = canvasState.projectMediaLibrary;
    // An unsaved deletion still has a durable reference protecting its file.
    // Keep that undo synchronous only when no save or archive can remove it.
    if(core.canvasSyncInFlight === false && shadow?.project_id === projectId && shadow.id === canvas.id
        && catalog?.loaded && catalog.projectId === projectId){
        const known = new Set(catalog.items.map(item => item.asset_id));
        for(const id of canvasUndoImageAssetIds(shadow.nodes)){
            if(known.has(id) && !pendingProjectMediaArchive(projectId, id)) live.add(id);
        }
    }
    const additions = [...canvasUndoImageAssetIds(nodes)].filter(id => !live.has(id));
    if(!additions.length) return null;
    return resolveCanvasUndoMedia(additions, projectId, current).catch(() => {
        if(current()) toast(tr('smart.undoMediaCheckFailed'));
        return null;
    });
}

async function resolveCanvasUndoMedia(assetIds, projectId, current){
    // Wait for an already dispatched archive before asking the catalog. A
    // catalog read before that receipt could attest a file about to disappear.
    const archiving = assetIds.map(id => pendingProjectMediaArchive(projectId, id)).filter(Boolean);
    if(archiving.length) await Promise.all(archiving);
    if(!current()) return null;
    const catalog = () => new Set(canvasState.projectMediaLibrary.items.map(item => String(item.asset_id || '')));
    const refresh = async () => {
        if(!await refreshProjectMediaLibraryItems() || !current()) throw new Error('project media catalog unavailable');
        return catalog();
    };
    const active = await refresh();
    const missing = new Set(assetIds.filter(id => !active.has(id)));
    if(!missing.size) return {missing};
    const base = `/api/project-library/${encodeURIComponent(projectId)}`;
    const recoverableIds = async () => {
        const trash = await fetch(`${base}/trash/media`);
        const {items} = trash.ok ? await trash.json() : {};
        if(!Array.isArray(items)) throw new Error('project media trash unavailable');
        // Canvas undo must not reverse a different deletion operation.
        return new Set(items.filter(item => item.reason === 'node-delete' && !item.deletion_id && !item.agent_deletion_id)
            .map(item => String(item.asset_id)).filter(id => missing.has(id)));
    };
    const opened = await fetch(base);
    let authority = opened.ok ? (await opened.json()).canvas : null;
    const ownsRevision = server => server?.project_id === projectId && Number.isInteger(server.revision);
    const stoppedByRestore = () => canvasCore.requireCanvasVersionReload?.(authority.version_restore_revision);
    if(!current()) return null;
    if(!ownsRevision(authority)) throw new Error('project revision unavailable');
    if(stoppedByRestore()) return null;
    const recoverable = await recoverableIds();
    for(const assetId of recoverable){
        for(let retry = 0; retry < 2; retry++){
            if(!current()) return null;
            const response = await fetch(`${base}/trash/media/restore`, {
                method:'POST', headers:{'Content-Type':'application/json'},
                body:JSON.stringify({asset_id:assetId, base_revision:authority.revision}),
            });
            const data = await response.json();
            if(!current()) return null;
            if(response.ok && data.restored === assetId && ownsRevision(data.canvas)){
                authority = data.canvas;
                break;
            }
            if(response.status === 409 && ownsRevision(data.detail?.canvas)){
                authority = data.detail.canvas;
                if(stoppedByRestore()) return null;
                if(retry === 0 && (await recoverableIds()).has(assetId)) continue;
            }
            if([404,409].includes(response.status)) break;
            throw new Error('project media restore unconfirmed');
        }
    }
    // A racing tab may have restored the same item first; a fresh catalog,
    // not a 409 or an optimistic receipt, decides what can enter the graph.
    const confirmed = await refresh();
    if(!current()) return null;
    applyMergedServerCanvas(authority);
    return {missing:new Set([...missing].filter(id => !confirmed.has(id)))};
}

function filterDanglingProjectMediaImages(snapshotNodes, assetId){
    const library = canvasState.projectMediaLibrary;
    if(!assetId || !library?.loaded || library.projectId !== undoStackProjectId()
        || library.items.some(item => item.asset_id === assetId)) return {nodes:snapshotNodes, dropped:0};
    return repairUndoMediaImages(snapshotNodes, new Set([assetId]), {inPlace:true});
}

// 页面加载后新生产的媒体不在内存库里；只按缓存判定会把存活媒体当成悬空剥离（复制→撤回丢光图片事故），
// 所以判定前总是重新拉取。
// An empty response is authoritative only after the current project's GET succeeds.
async function refreshProjectMediaLibraryItems(){
    // A catalog can authorize removal only in the same project, including legacy documents.
    const currentProjectId = canvasCore.smartProjectId;
    const projectId = currentProjectId();
    if(!projectId) return false;
    const activeCanvasId = canvas.id;
    const stillCurrent = () => canvas && canvas.id === activeCanvasId && currentProjectId() === projectId;
    try {
        const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media`);
        if(!stillCurrent() || !res.ok) return false;
        const data = await res.json();
        if(!stillCurrent() || !Array.isArray(data?.items)) return false;
        canvasState.projectMediaLibrary = {projectId, loaded:true, items:data.items};
        return true;
    } catch { return false; }
}

// #62 B-5(L1): 媒体硬删成功后，移除仍引用它的 undo/redo 快照（返回移除数量）。
// 快照里的悬空引用会让下一次保存 400「项目媒体不存在」，画布进入持续保存失败死锁。
function stripDeletedMediaFromUndoStacks(assetId){
    if(!assetId) return 0;
    let removed = 0;
    const referencesAsset = value => value && typeof value === 'object'
        && (String(value.asset_id || '') === assetId || Object.values(value).some(referencesAsset));
    const stripFrom = stack => {
        for(let index = stack.length - 1; index >= 0; index--){
            const snap = stack[index];
            if(!snap || !Array.isArray(snap.nodes)) continue;
            const hit = snap.nodes.some(node => Array.isArray(node?.images) && node.images.some(image => String(image?.asset_id || '') === assetId))
                || (snap.actionDelta?.changes || []).some(change => referencesAsset(change.before) || referencesAsset(change.after)
                    || (change.path?.[change.path.length - 1] === 'asset_id'
                        && [change.before, change.after].some(value => String(value || '') === assetId)));
            if(hit){ stack.splice(index, 1); removed += 1; }
        }
    };
    stripFrom(undoStack);
    stripFrom(redoStack);
    if(removed){ syncUndoRedoButtons(); scheduleUndoStackPersist(); }
    return removed;
}

// #73: 清理与删除身份匹配的 projectOriginalDelete undo 令牌（彻底删除后恢复目标已不存在）。
function removeProjectOriginalUndoTokens(assetId, deletionId, projectId){
    if(!assetId) return;
    const match = token => token && token.assetId === assetId
        && (!deletionId || token.deletionId === deletionId)
        && (token.projectId || projectId) === projectId;
    let removed = 0;
    for(let index = undoStack.length - 1; index >= 0; index--){
        if(match(undoStack[index]?.projectOriginalDelete)){ undoStack.splice(index, 1); removed++; }
    }
    for(let index = redoStack.length - 1; index >= 0; index--){
        if(match(redoStack[index]?.projectOriginalDelete)){ redoStack.splice(index, 1); removed++; }
    }
    syncUndoRedoButtons();
    if(removed) scheduleUndoStackPersist();
}

// #251, ADR 0021: project canvas history lives in the ops.db undo_snapshots
// tenant, not the #257 version tree. Classic canvases have no project scope.
// The backend trims to the same 40 entries as UNDO_LIMIT. Restored snapshots
// still use performUndo/performRedo and their dangling-media guards (#62, #146).
const UNDO_PERSIST_DELAY_MS = 1500;
let undoPersistTimer = null;
let undoPendingWrite = null;
let undoStackAuthority = null;
let undoStackRestore = null;

function undoStackProjectId(owner=canvas){
    return owner?.project_id || owner?.project || '';
}

function undoStackView(){
    const owner = canvas;
    const projectId = undoStackProjectId(owner);
    return projectId ? {projectId, documentId:owner.id} : null;
}

function isCurrentUndoStackView(view){
    const current = undoStackView();
    return current && view && current.projectId === view.projectId && current.documentId === view.documentId;
}

function scheduleUndoStackPersist({provisional=false}={}){
    if(canvas?.versionRestoreRequiresReload) return;
    undoHistoryEpoch += 1;
    const view = undoStackView();
    if(!view) return;
    if(!provisional) undoPendingWrite = view;
    if(undoPersistTimer) clearTimeout(undoPersistTimer);
    undoPersistTimer = setTimeout(() => {
        undoPersistTimer = null;
        if(isCurrentUndoStackView(view)) void persistUndoStackNow(view.projectId, {onlyIfDirty:true});
    }, UNDO_PERSIST_DELAY_MS);
}

async function persistUndoStackNow(projectId, {onlyIfDirty=false}={}){
    try {
        const view = undoStackView();
        if(!view || view.projectId !== projectId || canvas?.versionRestoreRequiresReload) return;
        // Some callers leave sealing to this timer. A sealed no-op cannot
        // make a clean stack writable or invalidate the same-view restore.
        finalizePendingCanvasUndo();
        if(onlyIfDirty && !isCurrentUndoStackView(undoPendingWrite)) return;
        // #605: even a nonempty local tail must not replace unread history.
        // After a read failure, a later dirty write can retry the read first.
        if(isCurrentUndoStackView(undoStackRestore?.view)){
            if(!undoStackRestore.pending && isCurrentUndoStackView(undoPendingWrite)) void readPersistedUndoStack(view);
            return;
        }
        undoPendingWrite = null;
        // An empty startup stack is not permission to delete saved history.
        if(!undoStack.length && !redoStack.length && !isCurrentUndoStackView(undoStackAuthority)) return;
        const payload = {
            undo: JSON.parse(JSON.stringify(undoStack)),
            redo: JSON.parse(JSON.stringify(redoStack)),
        };
        const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/undo-stack`, {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload),
        });
        if(!res.ok) console.warn('[canvas-undo] undo-stack 持久化失败', res.status);
        // A confirmed nonempty write establishes authority for a later clear.
        else if((payload.undo.length || payload.redo.length) && isCurrentUndoStackView(view)) undoStackAuthority = view;
    } catch(err) {
        // #348: 后台持久化（防抖触发）；失败时本次会话内撤销仍可用，下次变更会再试。
        console.warn('[canvas-undo] undo-stack 持久化失败', err && err.message);
    }
}

async function restorePersistedUndoStack(){
    const view = undoStackView();
    if(!view || undoStack.length || redoStack.length || pendingUndoSnapshot) return;
    if(undoStackRestore?.pending && isCurrentUndoStackView(undoStackRestore.view)) return;
    await readPersistedUndoStack(view);
}

async function readPersistedUndoStack(view){
    undoStackAuthority = null;
    const restore = {view, pending:true};
    undoStackRestore = restore;
    const stillCurrent = () => undoStackRestore === restore && isCurrentUndoStackView(view);
    try {
        const res = await fetch(`/api/project-library/${encodeURIComponent(view.projectId)}/undo-stack`);
        if(!stillCurrent()) return;
        // A first-use 404 has no saved entries to reconcile.
        if(!res.ok && res.status !== 404) return;
        const data = res.ok ? await res.json() : {undo:[], redo:[]};
        if(!stillCurrent() || !Array.isArray(data?.undo) || !Array.isArray(data?.redo)) return;

        finalizePendingCanvasUndo();
        const localHistory = undoStack.length || redoStack.length;
        const savedUndo = data.undo.filter(snap => snap && typeof snap === 'object');
        const available = Math.max(0, UNDO_LIMIT - undoStack.length - redoStack.length);
        // New edits supersede the saved redo branch, not the saved undo prefix.
        // Redo created by explicitly undoing a new local step belongs to this view.
        undoStack.unshift(...savedUndo.slice(Math.max(0, savedUndo.length - available)));
        if(!localHistory) redoStack.push(...data.redo.filter(snap => snap && typeof snap === 'object'));
        undoStackAuthority = view;
        undoStackRestore = null;
        syncUndoRedoButtons();
        if(localHistory) void persistUndoStackNow(view.projectId, {onlyIfDirty:true});
    } catch(err) {
        // #348: local Undo remains usable; never replace unread server history.
        console.warn('[canvas-undo] 恢复持久化 undo 栈失败', err && err.message);
    } finally {
        if(undoStackRestore === restore){
            if(isCurrentUndoStackView(view)) restore.pending = false;
            else undoStackRestore = null;
        }
    }
}
