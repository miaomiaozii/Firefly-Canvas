// 画布 Agent TUI 会话节点（从 smart-canvas.js 抽离，#154）。
// invariant: classic script，按 HTML 顺序先于 smart-canvas.js 加载；本文件顶层只有声明，
// 初始化器只取空容器或字面量，不读其他模块的状态。函数声明整体提升，实际调用都发生在
// 主脚本初始化之后。跨模块可变状态一律走 canvasState（window.canvasState），不要引用裸 nodes/selectedId。

function isSmartAgentNode(node){
    return Boolean(node && node.type === NODE_TYPE_AGENT);
}

// #316：Agent 卡内图标统一 SVG sprite 图标（与画布其它节点同一视觉语言，emoji 跨系统渲染不一致）
function agentIco(name){ return ico(name); }

function isSmartAgentTaskNode(node){
    return Boolean(node && node.type === NODE_TYPE_TASK);
}

// Agent TUI state management
const agentTuiState = new Map(); // nodeId -> { socket, messages, status, model, autonomy }
let agentConfirmDialogOwner = null;

// All host views are transient. Persisted settings/bindings belong to the canvas receiver.
function createAgentHostView() {
    return {
        messages: [], toolActivities: new Map(), status: 'idle', model: '', autonomy: 'standard',
        thinkingVisible: false, pendingImages: [], attachWorking: '', draft: '', composing: false,
        pendingRerender: false, scrollState: null, inputFocus: null, nodeRefsDraft: null,
        thinking: [], timeline: null, timelineMessages: null, timelineTools: null, timelineSeq: 0,
        timelineSourceMessages: null, timelineSourceTools: null, toolGroupExpanded: {}, thoughtExpanded: {},
        _timelineContent: null, _turnTextMessage: null, _turnSeq: 0, _turnFailed: false, _aborted: false, _nativeTurnAborted: false,
        lastSeq: 0, _replayBuffer: [], _replayInFlight: false, _applyingReplay: false,
        historyLoaded: false, historyCursor: null, historyHasMore: false, historyLoadingOlder: false,
        historyBlocked: false, historyRetry: '', olderPageSerial: 0, _batchHistory: false,
        _historyPrefetch: null, _replayAgain: false, _historyGapSince: null,
        confirm: null, pendingConfirms: new Map(), resolvedConfirms: new Set(), shownConfirms: new Set(),
        confirmModalOwner: null, stopPending: false, queuedInputs: new Set(),
        effortState: null, eventsError: '', stopStatusError: '', lastError: '', sessionModel: undefined,
        runtimeIssue: null, runtimeNotice: null, lastHistoryError: null,
        hostRunning: null, hostBusy: undefined, runtimeRevision: 0, restartPending: false,
        planPreviews: new Map(), batchDrafts: new Map(), batchRecovery: new Map(), retryResolutions: new Set(), batchEditor: null,
    };
}
function agentNodeHost(node) { return node.agentCli || 'pi'; } // legacy nodes belong only to Pi
function agentHostSetting(node, host) {
    if (node.agentHostSettings && node.agentHostSettings[host]) return node.agentHostSettings[host];
    return { model: host === agentNodeHost(node) ? (node.model || '') : '', effort: null };
}
function getAgentTuiState(nodeId) {
    if (!agentTuiState.has(nodeId)) {
        const node = canvasState.nodes.find(n => n.id === nodeId);
        const host = node ? agentNodeHost(node) : 'pi';
        agentTuiState.set(nodeId, {
            ...createAgentHostView(), socket: null, activeHost: host, viewHost: host, hostViews: new Map(),
            viewEpoch: 0, retryCount: 0, reconnectTimer: null, reconnectStopped: false, closing: false,
        });
    }
    agentNodeRefsInit(agentTuiState.get(nodeId));
    return agentTuiState.get(nodeId);
}
function agentIsReadonly(state) { return state.viewHost !== state.activeHost; }
function agentCanvasWriteLocked() { return typeof canvas !== 'undefined' && Boolean(canvas?.versionRestoreRequiresReload); }
function agentCompletionBridge() {
    const completion = window.canvasAgentCompletion;
    completion?.configure({
        getView: id => agentTuiState.get(id),
        getViews: () => Array.from(agentTuiState.entries()),
        hasNode: id => canvasState.nodes.some(node => node.id === id && isSmartAgentNode(node)),
        nodeLabels: () => new Map(canvasState.nodes.map(node => [node.id, node.label || node.title || ''])),
        refreshView: renderAgentNode,
        append: agentAppendMessage,
        locked: state => agentCanvasWriteLocked() || agentParametersLocked(state) || !canvasState.nodes.some(node =>
            agentTuiState.get(node.id) === state && agentNodeHost(node) === state.viewHost),
        ask: async message => Boolean(await window.ffDialog?.ask({title: window.StudioI18n?.t('smart.agentCompletionConfirmTitle'), message,
            confirmText: window.StudioI18n?.t('smart.agentCompletionConfirmButton'), cancelText: window.StudioI18n?.t('common.cancel')})),
        reload: project => window.waitForCanvasRefresh?.(project),
        revealRow: (state, body, row) => {
            const rect = body.getBoundingClientRect();
            body.scrollTop += (row.getBoundingClientRect().top - rect.top) * agentScrollGeometryScale(body, rect);
            captureAgentScroll(state, body, true);
            if (state.scrollBinding) state.scrollBinding.programTop = body.scrollTop;
            updateAgentBackLatest(state);
        },
        marks: (project, marks) => window.canvasAgentActivity?.setDiffMarks(project, marks),
    });
    return completion;
}
function agentChatBridge() {
    const chat = window.canvasAgentChat;
    chat?.configure({
        getOwner: id => canvasState.nodes.some(node => node.id === id && isSmartAgentNode(node)) ? agentTuiState.get(id) : null,
        hasNode: id => canvasState.nodes.some(node => node.id === id && isSmartAgentNode(node)),
        getComposer: agentNodeRefsInput,
    });
    return chat;
}
function agentCaptureComposer(state, nodeId) {
    const input = agentNodeRefsInput(nodeId);
    if (input && !input.disabled && !state.viewNeedsMount) {
        state.draft = input.value;
        state.inputFocus = { focused: document.activeElement === input, start: input.selectionStart,
            end: input.selectionEnd, direction: input.selectionDirection, scrollTop: input.scrollTop };
    }
    if (state.scrollBinding) captureAgentScroll(state, state.scrollBinding.body);
}
function agentChangeHostView(nodeId, state, host) {
    agentCaptureComposer(state, nodeId);
    state.batchEditor?.dialog.close();
    agentStopBatchRecovery(state);
    agentStopConfirmDecisions(state);
    agentDismissConfirmModal(state);
    if (state.nodeRefsDraft) state.nodeRefsDraft.lastDepartureEpoch = state.viewEpoch;
    for (const view of state.planPreviews.values()) if (view.busy) {
        if (view.requestEpoch !== state.viewEpoch) view.invalidOwner = true;
        view.departed = true;
    }
    disposeAgentScroll(state);
    state.hostViews.set(state.viewHost, Object.fromEntries(Object.keys(createAgentHostView()).map(key => [key, state[key]])));
    state.hostViews.get(state.viewHost)._replayInFlight = false;
    state.hostViews.get(state.viewHost).historyLoadingOlder = false;
    state.hostViews.get(state.viewHost).restartPending = false;
    const view = state.hostViews.get(host) || createAgentHostView();
    Object.assign(state, view);
    agentNodeRefsInit(state);
    state.viewHost = host;
    state.viewNeedsMount = true;
    state.viewEpoch++;
    state.nodeRefsDraft.lastArrivalEpoch = state.viewEpoch;
    for (const view of state.planPreviews.values()) if (view.busy && view.departed && !view.invalidOwner) {
        view.requestEpoch = state.viewEpoch;
        view.departed = false;
    }
    agentChatBridge()?.invalidate();
    agentCompletionBridge()?.invalidate();
    state._replayInFlight = false;
    state._replayBuffer = [];
    closeAgentModelPicker(state);
    agentSyncConfirmTitle();
    if (state.reconnectTimer) clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
    state.retryCount = 0;
    state.reconnectStopped = false;
    // Invalidate callbacks BEFORE close; late old-host frames must never reach the new view.
    const socket = state.socket;
    state.socket = null;
    if (socket) socket.close();
    queueMicrotask(() => {
        if (agentTuiState.get(nodeId) !== state || state.viewHost !== host || state.closing) return;
        for (const snapshot of state.nodeRefsDraft.pending.values()) {
            if (!snapshot.deferredSettlement) continue;
            const { receipt, error, uncertain } = snapshot.deferredSettlement;
            delete snapshot.deferredSettlement;
            agentNodeRefsSettle(nodeId, state, snapshot, receipt, error, uncertain);
        }
        for (const view of state.planPreviews.values()) view.resume?.();
        agentSyncBatchRecovery(nodeId, state);
    });
}
function agentSyncHostView(node, state) {
    const host = agentNodeHost(node);
    if (host === state.activeHost) return;
    const wasReadonly = agentIsReadonly(state);
    state.activeHost = host;
    if (!wasReadonly || state.viewHost === host) agentChangeHostView(node.id, state, host);
    else { // An external authoritative switch must also invalidate the old active socket.
        state.viewEpoch++;
        const socket = state.socket;
        state.socket = null;
        if (socket) socket.close();
    }
}
function agentParametersLocked(state) {
    const active = agentIsReadonly(state) ? state.hostViews.get(state.activeHost) : state;
    return Boolean(state.settingsPending || state.hostConfirmPending || state.composing || state.attachWorking || (active && (
        ['busy', 'starting', 'connecting', 'retrying', 'waiting_confirm', 'stopping', 'reconnecting'].includes(active.status)
        || active.confirm || active.stopPending || active._replayInFlight || active.queuedInputs.size || active.nodeRefsDraft?.pending.size)));
}
async function agentViewHost(nodeId, projectId, host) {
    const state = getAgentTuiState(nodeId);
    if (state.composing || state.settingsPending || state.attachWorking || host === state.viewHost) return;
    agentChangeHostView(nodeId, state, host);
    renderAgentNode(nodeId);
    state.projectId = projectId;
    return replayAgentEvents(nodeId, state);
}

// #409: references belong to this input draft, never to a saved canvas node.
const agentNodeRefsRuntime = { activeId: '', sequence: 0 };
function agentNodeRefsInit(state) {
    if (!state.nodeRefsDraft) state.nodeRefsDraft = {
        selected: [], manual: [], dismissed: new Set(), labels: new Map(), selectionKey: null,
        revision: 0, menu: null, pending: new Map(), error: '',
    };
    return state.nodeRefsDraft;
}
function agentNodeRefsIds(state) {
    const refs = agentNodeRefsInit(state);
    return [...new Set([...refs.selected.filter(id => !refs.dismissed.has(id)), ...refs.manual])];
}
function agentNodeRefsLabel(nodeId, refs) {
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if (node) {
        const selectedImage = canvasState.selectedImage;
        const imageName = node.type === 'smart-image' && (selectedImage?.nodeId === nodeId
            ? node.images?.[selectedImage.index]?.name : node.images?.length === 1 && node.images[0]?.name);
        const label = { node_id: nodeId, type: node.type || '', title: String(imageName || node.title || node.task_id || node.id) };
        refs.labels.set(nodeId, label);
        return label;
    }
    return refs.labels.get(nodeId) || { node_id: nodeId, type: '', title: nodeId };
}
function syncAgentInputNodeRefs(nodeId) {
    const agents = canvasState.nodes.filter(isSmartAgentNode);
    const target = agents.find(n => n.id === nodeId)
        || agents.find(n => n.id === agentNodeRefsRuntime.activeId)
        || agents.find(n => n.dock === 'left' || n.dock === 'right')
        || (agents.length === 1 ? agents[0] : null);
    if (!target) return;
    if (nodeId) agentNodeRefsRuntime.activeId = target.id;
    const state = getAgentTuiState(target.id), refs = agentNodeRefsInit(state);
    if (agentIsReadonly(state)) return;
    const selected = [...new Set(canvasState.selectedIds && canvasState.selectedIds.length
        ? canvasState.selectedIds : (canvasState.selectedId ? [canvasState.selectedId] : []))]
        .filter(id => id !== target.id && canvasState.nodes.some(n => n.id === id));
    const key = JSON.stringify(selected.slice().sort());
    if (key === refs.selectionKey) return;
    refs.selectionKey = key;
    refs.selected = selected;
    refs.dismissed.clear();
    refs.revision++;
    selected.forEach(id => agentNodeRefsLabel(id, refs));
    agentNodeRefsRefresh(target.id);
}
function agentNodeRefsRefresh(nodeId) {
    // The hoisted composer adapter updates only references, not the focused/IME textarea.
    agentNodeRefsRefreshPanel(nodeId);
}
function agentNodeRefsPrepare(nodeId, kind, message, images = [], options = {}) {
    const state = getAgentTuiState(nodeId), refs = agentNodeRefsInit(state);
    const control = options.preserveComposer === true;
    const snapshot = {
        id: `input-${Date.now()}-${++agentNodeRefsRuntime.sequence}`, kind, message, host: state.viewHost,
        draft: state.nodeRefsControlDraft !== undefined ? state.nodeRefsControlDraft : message,
        control, controlCurrent: options.current, controlRefs: control ? refs : null, controlEpoch: state.viewEpoch,
        images: images.slice(), selected: refs.selected.slice(), manual: refs.manual.slice(),
        dismissed: new Set(refs.dismissed), previousStatus: state.status, turn: state._turnSeq || 0,
        labels: control ? [] : agentNodeRefsIds(state).map(id => ({ ...agentNodeRefsLabel(id, refs) })),
    };
    delete state.nodeRefsControlDraft;
    // Card actions are independent user inputs, not submissions of the unfinished composer (#411).
    if (!control) {
        refs.selected = [];
        refs.manual = [];
        refs.menu = null;
        refs.error = '';
        snapshot.clearedRevision = ++refs.revision;
    }
    snapshot.row = {
        role: kind === 'prompt' ? 'user' : 'system',
        text: kind === 'prompt' ? message : `${kind === 'steer' ? '↪ steer' : '⏳ follow_up queued'}: ${message}`,
        attachments: images.map(img => (img && img.name) || '').filter(Boolean),
        node_refs: snapshot.labels, request_id: snapshot.id, input_type: kind, delivery: 'pending',
    };
    agentAppendMessage(state, snapshot.row);
    if (kind === 'prompt') state.status = 'busy';
    else state.queuedInputs.add(snapshot.id);
    refs.pending.set(snapshot.id, snapshot);
    // A Firefly receipt only acknowledges dispatch. Keep the latest Pi draft
    // until the matching native response, without retaining older inline bytes (#548).
    if (!control && snapshot.host === 'pi') refs.latestPiInput = snapshot;
    options.onPrepared?.(snapshot);
    snapshot.timer = setTimeout(() => agentNodeRefsSettle(nodeId, state, snapshot, null, tr('smart.agentRefUnconfirmed'), true), 30000);
    return snapshot;
}
function agentNodeRefsSettle(nodeId, state, snapshot, receipt, error = '', uncertain = false) {
    if (agentTuiState.get(nodeId) !== state) return;
    if (snapshot.host !== state.viewHost) {
        snapshot.deferredSettlement = { receipt, error, uncertain };
        clearTimeout(snapshot.timer);
        return;
    }
    const refs = agentNodeRefsInit(state);
    // A read-only host visit changes the render epoch, not the admitted input's owner (#411).
    const restoredView = snapshot.control && refs === snapshot.controlRefs
        && refs.lastDepartureEpoch >= snapshot.controlEpoch && refs.lastArrivalEpoch === state.viewEpoch;
    if (snapshot.controlCurrent && !snapshot.controlCurrent(restoredView)) {
        clearTimeout(snapshot.timer);
        snapshot.controlRefs.pending.delete(snapshot.id);
        state.queuedInputs.delete(snapshot.id);
        return;
    }
    if (!refs.pending.has(snapshot.id)) return;
    // A timeout is not a rejection: retain correlation for late REST/WS receipts.
    if (!uncertain) refs.pending.delete(snapshot.id);
    if (!receipt && !uncertain) {
        state.queuedInputs.delete(snapshot.id);
        if (refs.latestPiInput === snapshot) delete refs.latestPiInput;
    }
    clearTimeout(snapshot.timer);
    if (receipt) {
        if (refs.error === snapshot.row.delivery_error) refs.error = '';
        delete snapshot.row.delivery_error;
        snapshot.row.node_refs = Array.isArray(receipt.node_refs) ? receipt.node_refs : [];
        snapshot.row.delivery = 'accepted';
        if (snapshot.kind === 'prompt') delete refs.rejectedPrompt;
        if (snapshot.notice) snapshot.notice.text = tr('smart.agentRefConfirmed');
    } else {
        snapshot.row.delivery = 'unconfirmed';
        snapshot.row.delivery_error = error;
        refs.error = error;
        // A late failure must not replace text/references/images typed for a newer input.
        if (!snapshot.control && !uncertain && !state.draft && !(state.pendingImages || []).length && refs.revision === snapshot.clearedRevision) {
            state.draft = snapshot.draft;
            const input = agentNodeRefsInput(nodeId);
            if (input) input.value = snapshot.draft;
            refs.selected = snapshot.selected;
            refs.manual = snapshot.manual;
            refs.dismissed = snapshot.dismissed;
            refs.revision++;
            if (!(state.pendingImages || []).length) state.pendingImages = snapshot.images;
        }
        if (!uncertain && snapshot.kind === 'prompt') refs.rejectedPrompt = snapshot;
        const notice = tr('smart.agentRefFailed').replace('{error}', error);
        if (snapshot.notice) snapshot.notice.text = notice;
        else snapshot.notice = agentAppendMessage(state, { role: 'system', text: notice });
    }
    // A prompt can reject before its optimistic follow-ups settle. Keep its
    // rollback until the whole batch ends; never undo a real newer turn.
    if (!refs.pending.size && refs.rejectedPrompt) {
        const rejected = refs.rejectedPrompt;
        if (state.status === 'busy' && (state._turnSeq || 0) === rejected.turn) state.status = rejected.previousStatus;
        delete refs.rejectedPrompt;
    }
    renderAgentNode(nodeId);
}
function agentNodeRefsError(body, fallback) {
    const detail = body && (body.detail || body.message);
    return typeof detail === 'string' ? detail : (detail && detail.message) || fallback;
}
function agentNodeRefsTransport(nodeId, projectId, snapshot) {
    if (agentCanvasWriteLocked()) return;
    const state = getAgentTuiState(nodeId);
    const body = { message: snapshot.message, request_id: snapshot.id };
    if (snapshot.labels.length) body.refs = snapshot.labels.map(ref => ({ node_id: ref.node_id }));
    if (snapshot.kind === 'prompt') body.images = snapshot.images.map(img => typeof img === 'string' ? img : (img && img.dataUrl) || '').filter(Boolean);
    const attachments = snapshot.images.map(img => img && img.attachmentId).filter(Boolean);
    if (attachments.length) body.attachments = attachments;
    if (state.socket && state.socket.readyState === WebSocket.OPEN) {
        try { state.socket.send(JSON.stringify({ type: snapshot.kind, ...body })); }
        catch (error) { agentNodeRefsSettle(nodeId, state, snapshot, null, String(error.message || error)); }
        renderAgentNode(nodeId);
        return;
    }
    renderAgentNode(nodeId);
    return fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/${snapshot.kind}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }).then(async response => {
        let receipt;
        try { receipt = await response.json(); }
        catch (_error) { throw new Error(`HTTP ${response.status}: ${tr('smart.agentRefInvalidReceipt')}`); }
        if (!response.ok) throw new Error(agentNodeRefsError(receipt, `HTTP ${response.status}`));
        if (!receipt || receipt.request_id !== snapshot.id || receipt.input_type !== snapshot.kind || !Array.isArray(receipt.node_refs)) throw new Error(tr('smart.agentRefInvalidReceipt'));
        agentNodeRefsSettle(nodeId, state, snapshot, receipt);
    }).catch(error => agentNodeRefsSettle(nodeId, state, snapshot, null, String(error.message || error)));
}
function agentNodeRefsApplyEvent(nodeId, event, recordedAt) {
    const state = getAgentTuiState(nodeId), refs = agentNodeRefsInit(state);
    if (event.type === 'response' && event.command === 'prompt' && event.success === true
        && event.prompt_request_id && refs.latestPiInput?.id === event.prompt_request_id) {
        delete refs.latestPiInput;
    }
    if (event.type === 'error' && event.code === 'PI_PROMPT_REJECTED') {
        const id = event.request_id;
        if (id) {
            const pending = refs.pending.get(id) || (refs.latestPiInput?.id === id ? refs.latestPiInput : null);
            if (pending) {
                refs.pending.set(id, pending);
                agentNodeRefsSettle(nodeId, state, pending, null, event.message);
            }
            const row = state.messages.find(message => message.request_id === id);
            if (row) {
                row.delivery = 'unconfirmed';
                row.delivery_error = event.message;
                row.piRejected = true;
            }
        }
        // The runtime error is still rendered and replayed by the normal error path.
        return false;
    }
    if (event.type === 'input_accepted' || event.type === 'input_rejected') {
        const pending = refs.pending.get(event.request_id);
        if (pending && event.input_type === pending.kind) {
            if (event.type === 'input_accepted' && Array.isArray(event.node_refs)) agentNodeRefsSettle(nodeId, state, pending, event);
            else agentNodeRefsSettle(nodeId, state, pending, null, String(event.message || tr('smart.agentRefInvalidReceipt')));
        }
        return true;
    }
    if (event.type === 'session') state.queueStopped = ['stopped', 'crashed', 'aborted'].includes(event.status);
    else if (event.type === 'agent_start') state.queueStopped = false;
    if (event.type === 'input_delivery_terminal') {
        state.queuedInputs.delete(event.request_id);
        if (refs.latestPiInput?.id === event.request_id) delete refs.latestPiInput;
        const row = state.messages.find(msg => msg.request_id === event.request_id);
        if (row) {
            row.delivery = event.delivery;
            row.text = `${event.delivery === 'uncertain' ? '状态不确定' : '未发送'}: ${row.text.replace(/^⏳ follow_up queued: /, '')}`;
            if (row.attachments_missing_on_restart) row.text += `（${row.attachments_missing_on_restart} 个附件不可恢复，请重新添加）`;
        }
        renderAgentNode(nodeId);
        return true;
    }
    if (event.type === 'queued_input' || (event.type === 'user_prompt' && (event.request_id ||
        (Array.isArray(event.node_refs) && event.node_refs.length) ||
        (Array.isArray(event.attachments) && event.attachments.length)))) {
        // Reconnect may replay the already-optimistic row; reconcile by per-input identity.
        if (event.type === 'queued_input' && event.replay_delivery === 'delivered') return true;
        if (event.type === 'queued_input' && !event.replay_delivery) state.queuedInputs.add(event.request_id || `queued:${event.seq}`);
        else if (event.request_id) state.queuedInputs.delete(event.request_id);
        const existing = event.request_id && state.messages.find(msg => msg.request_id === event.request_id);
        const pending = refs.pending.get(event.request_id);
        const canonical = Array.isArray(event.node_refs) ? event.node_refs : [];
        const attachments = Array.isArray(event.attachments) ? event.attachments.map(item => item.name).filter(Boolean) : [];
        if (pending) agentNodeRefsSettle(nodeId, state, pending, { node_refs: canonical });
        const timestamp = event.type === 'user_prompt' ? recordedAt : undefined;
        if (existing) {
            existing.node_refs = canonical;
            existing.attachments_missing_on_restart = event.attachments_missing_on_restart || 0;
            if (event.attachments) existing.attachments = attachments;
            if (!existing.piRejected) existing.delivery = 'accepted';
            if (event.type === 'user_prompt') {
                existing.role = 'user';
                existing.text = String(event.text || '');
            } else existing.input_type = event.input_type;
            if (timestamp !== undefined) existing.timestamp = timestamp;
        } else agentAppendMessage(state, { role: event.type === 'user_prompt' ? 'user' : 'system',
            text: event.type === 'user_prompt' ? String(event.text || '') : `${event.input_type === 'steer' ? '↪ steer' : '⏳ follow_up queued'}: ${String(event.text || '')}`,
            node_refs: canonical, attachments, request_id: event.request_id, queue_id: event.type === 'queued_input' ? (event.request_id || `queued:${event.seq}`) : undefined, input_type: event.input_type, delivery: 'accepted',
            attachments_missing_on_restart: event.attachments_missing_on_restart || 0,
            ...(timestamp !== undefined ? { timestamp } : {}) });
        if (event.type === 'queued_input' && event.replay_delivery) {
            const row = existing || state.messages[state.messages.length - 1];
            row.delivery = event.replay_delivery;
            row.text = `${event.replay_delivery === 'unsent' ? '未发送' : '状态不确定'}: ${String(event.text || '')}`;
            if (row.attachments_missing_on_restart) row.text += `（${row.attachments_missing_on_restart} 个附件不可恢复，请重新添加）`;
        }
        renderAgentNode(nodeId);
        return true;
    }
    return false;
}
function agentNodeRefsForget(nodeId) {
    const state = agentTuiState.get(nodeId);
    if (state && state.nodeRefsDraft) {
        for (const pending of state.nodeRefsDraft.pending.values()) clearTimeout(pending.timer);
        state.nodeRefsDraft.pending.clear();
        delete state.nodeRefsDraft.latestPiInput;
    }
    if (agentNodeRefsRuntime.activeId === nodeId) agentNodeRefsRuntime.activeId = '';
}

function agentNodeRefsInput(nodeId) {
    return [...document.querySelectorAll('[data-agent-tui-input]')].find(el => el.getAttribute('data-agent-tui-input') === nodeId) || null;
}
function agentNodeRefsType(type) {
    return ({
        'smart-image': ['node-image', 'smart.agentRefImage'],
        'smart-prompt': ['text-cursor-input', 'smart.agentRefPrompt'],
        'smart-group': ['group', 'smart.agentRefGroup'],
        'smart-agent': ['bot', 'smart.agentRefAgent'],
        'smart-conversation': ['messages-square', 'smart.agentRefConversation'],
        'agent-task': ['list-checks', 'smart.agentRefTask'],
    })[type] || ['file', 'smart.agentRefNode'];
}
function agentNodeRefsVisual(ref) {
    const [icon, key] = agentNodeRefsType(ref.type);
    // Reuse only a thumbnail already shown on this canvas; never request original media for context.
    const card = [...document.querySelectorAll('[data-id]')].find(el => el.getAttribute('data-id') === ref.node_id);
    const image = card && card.querySelector('img');
    const src = image && (image.currentSrc || image.getAttribute('src'));
    const thumb = ref.type === 'smart-image' && src && /^(https?:|\/|data:image\/)/i.test(src)
        ? `<img class="agent-node-ref-thumb" src="${escapeAttr(src)}" alt="">` : agentIco(icon);
    return `<span class="agent-node-ref-visual" title="${escapeAttr(tr(key))}">${thumb}</span>`;
}
function agentNodeRefsMessageHtml(message) {
    const chips = (Array.isArray(message.node_refs) ? message.node_refs : []).map(ref =>
        `<button type="button" class="agent-node-ref-jump" data-agent-ref-jump="${escapeAttr(ref.node_id)}" title="${escapeAttr(tr('smart.agentRefLocate'))}">${agentNodeRefsVisual(ref)}<span>${escapeHtml(String(ref.title || ref.node_id))}</span></button>`).join('');
    const status = message.delivery === 'pending' ? tr('smart.agentRefPending')
        : message.delivery === 'unconfirmed' ? String(message.delivery_error || tr('smart.agentRefUnconfirmed')) : '';
    return (chips ? `<div class="agent-node-ref-message">${chips}</div>` : '')
        + (status ? `<div class="agent-node-ref-delivery" role="status">${escapeHtml(status)}</div>` : '');
}
function agentNodeRefsContent(nodeId) {
    const state = getAgentTuiState(nodeId), refs = agentNodeRefsInit(state);
    const ids = agentNodeRefsIds(state);
    const chips = ids.map(id => {
        const label = agentNodeRefsLabel(id, refs);
        const missing = !canvasState.nodes.some(node => node.id === id);
        const locate = `<button type="button" class="agent-node-ref-chip${missing ? ' agent-node-ref-missing' : ''}" data-agent-ref-draft-jump="${escapeAttr(id)}" title="${escapeAttr(missing ? tr('smart.agentRefDeleted') : label.title)}"${missing ? ' disabled' : ''}><span class="agent-node-ref-title">${escapeHtml(label.title)}</span><span class="agent-node-ref-arrow" aria-hidden="true">↗</span></button>`;
        const remove = `<button type="button" class="agent-node-ref-remove" data-agent-ref-remove="${escapeAttr(id)}" aria-label="${escapeAttr(tr('smart.agentRefRemove').replace('{title}', label.title))}">${agentIco('x')}</button>`;
        return ids.length === 1 ? locate + remove : `<span class="agent-node-ref-pair">${locate}${remove}</span>`;
    }).join('');
    const menu = refs.menu;
    const options = menu ? menu.items.map((ref, index) => `<button type="button" role="option" tabindex="-1" id="agent-ref-option-${escapeAttr(nodeId)}-${index}" aria-selected="${index === menu.index}" data-agent-ref-choice="${escapeAttr(ref.node_id)}">${agentNodeRefsVisual(ref)}<span>${escapeHtml(ref.title)}</span><span class="agent-node-ref-kind">${escapeHtml(tr(agentNodeRefsType(ref.type)[1]))}</span></button>`).join('') : '';
    return (chips ? `<div class="agent-node-ref-chips" aria-label="${escapeAttr(tr('smart.agentRefDraft'))}"><span class="agent-tui-ref-label">本轮引用</span>${chips}</div>` : '')
        + (menu ? `<div class="agent-node-refs-menu" id="agent-ref-menu-${escapeAttr(nodeId)}" role="listbox" aria-label="${escapeAttr(tr('smart.agentRefSearch'))}">${options || `<div class="agent-node-ref-empty" role="status">${escapeHtml(tr('smart.agentRefNoMatches'))}</div>`}</div>` : '')
        + (refs.error ? `<div class="agent-node-ref-error" role="alert">${escapeHtml(refs.error)}</div>` : '');
}
function agentNodeRefsComposerHtml(nodeId) {
    return `<div class="agent-node-refs" data-agent-refs="${escapeAttr(nodeId)}">${agentNodeRefsContent(nodeId)}</div>`;
}
function agentNodeRefsRefreshPanel(nodeId) {
    const root = [...document.querySelectorAll('[data-agent-refs]')].find(el => el.getAttribute('data-agent-refs') === nodeId);
    if (root) { root.innerHTML = agentNodeRefsContent(nodeId); agentNodeRefsBindPanel(root, nodeId); }
    const input = agentNodeRefsInput(nodeId);
    if (!input) return;
    const menu = agentNodeRefsInit(getAgentTuiState(nodeId)).menu;
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', menu ? 'true' : 'false');
    input.setAttribute('aria-controls', `agent-ref-menu-${nodeId}`);
    if (menu && menu.items.length) input.setAttribute('aria-activedescendant', `agent-ref-option-${nodeId}-${menu.index}`);
    else input.removeAttribute('aria-activedescendant');
}
function agentNodeRefsMention(input, nodeId) {
    const state = getAgentTuiState(nodeId), refs = agentNodeRefsInit(state);
    if (state.composing) return;
    const caret = input.selectionStart;
    const match = input.selectionStart === input.selectionEnd && input.value.slice(0, caret).match(/(?:^|\s)@([^\s@]*)$/u);
    if (!match) refs.menu = null;
    else {
        const query = match[1].toLocaleLowerCase();
        const items = canvasState.nodes.filter(node => node.id !== nodeId
            && `${node.title || ''} ${node.task_id || ''} ${node.id}`.toLocaleLowerCase().includes(query))
            .slice(0, 8).map(node => agentNodeRefsLabel(node.id, refs));
        refs.menu = { items, index: 0, start: caret - match[1].length - 1, end: caret };
    }
    agentNodeRefsRefreshPanel(nodeId);
}
function agentNodeRefsChoose(nodeId, id) {
    const state = getAgentTuiState(nodeId), refs = agentNodeRefsInit(state);
    const input = agentNodeRefsInput(nodeId), menu = refs.menu;
    if (!input || !menu || state.composing || !canvasState.nodes.some(node => node.id === id)) return;
    refs.manual = [...new Set([...refs.manual, id])];
    refs.dismissed.delete(id);
    refs.revision++;
    refs.menu = null;
    input.setRangeText('', menu.start, menu.end, 'end');
    state.draft = input.value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    agentNodeRefsRefreshPanel(nodeId);
    input.focus({preventScroll:true});
}
function agentNodeRefsBindPanel(root, nodeId) {
    root.querySelectorAll('button').forEach(button => button.addEventListener('mousedown', event => { event.preventDefault(); event.stopPropagation(); }));
    root.querySelectorAll('[data-agent-ref-remove]').forEach(button => button.addEventListener('click', event => {
        event.stopPropagation();
        const refs = agentNodeRefsInit(getAgentTuiState(nodeId)), id = button.getAttribute('data-agent-ref-remove');
        refs.manual = refs.manual.filter(value => value !== id);
        refs.dismissed.add(id);
        refs.revision++;
        agentNodeRefsRefreshPanel(nodeId);
    }));
    root.querySelectorAll('[data-agent-ref-choice]').forEach(button => button.addEventListener('click', event => {
        event.stopPropagation();
        agentNodeRefsChoose(nodeId, button.getAttribute('data-agent-ref-choice'));
    }));
    root.querySelectorAll('[data-agent-ref-draft-jump]').forEach(button => button.addEventListener('click', event => {
        event.stopPropagation();
        agentNodeRefsJump(nodeId, button.getAttribute('data-agent-ref-draft-jump'));
    }));
}
function agentNodeRefsJump(nodeId, id) {
    if (!canvasState.nodes.some(target => target.id === id)) {
        agentNodeRefsInit(getAgentTuiState(nodeId)).error = tr('smart.agentRefDeleted');
        agentNodeRefsRefreshPanel(nodeId);
        return;
    }
    canvasState.agentNodeRefsLocate(id);
    const target = [...document.querySelectorAll('[data-id]')].find(card => card.getAttribute('data-id') === id);
    if (target) {
        target.classList.remove('agent-node-ref-flash');
        void target.offsetWidth;
        target.classList.add('agent-node-ref-flash');
        target.addEventListener('animationend', () => target.classList.remove('agent-node-ref-flash'), { once: true });
    }
}
function agentNodeRefsBind(el, node) {
    const nodeId = node.id, state = getAgentTuiState(nodeId), refs = agentNodeRefsInit(state);
    if (agentIsReadonly(state)) return;
    const input = el.querySelector('[data-agent-tui-input]');
    const panel = el.querySelector('[data-agent-refs]');
    if (panel) agentNodeRefsBindPanel(panel, nodeId);
    if (input) {
        input.addEventListener('focus', () => { syncAgentInputNodeRefs(nodeId); agentNodeRefsRefreshPanel(nodeId); });
        input.addEventListener('input', () => {
            if (state.draft !== input.value) refs.revision++;
            agentNodeRefsMention(input, nodeId);
        });
        input.addEventListener('click', () => agentNodeRefsMention(input, nodeId));
        input.addEventListener('compositionstart', () => { refs.menu = null; agentNodeRefsRefreshPanel(nodeId); });
        input.addEventListener('compositionend', () => queueMicrotask(() => {
            const current = agentNodeRefsInput(nodeId);
            if (current) agentNodeRefsMention(current, nodeId);
        }));
        input.addEventListener('keyup', event => {
            if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) agentNodeRefsMention(input, nodeId);
        });
        input.addEventListener('blur', () => queueMicrotask(() => {
            const active = document.activeElement;
            if (!active || active.getAttribute('data-agent-tui-input') !== nodeId) { refs.menu = null; agentNodeRefsRefreshPanel(nodeId); }
        }));
        input.addEventListener('keydown', event => {
            if (event.isComposing || event.keyCode === 229 || state.composing || !refs.menu) return;
            const menu = refs.menu;
            if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); refs.menu = null; agentNodeRefsRefreshPanel(nodeId); }
            else if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && menu.items.length) {
                event.preventDefault(); event.stopImmediatePropagation();
                menu.index = (menu.index + (event.key === 'ArrowDown' ? 1 : -1) + menu.items.length) % menu.items.length;
                agentNodeRefsRefreshPanel(nodeId);
            } else if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault(); event.stopImmediatePropagation();
                if (menu.items.length) agentNodeRefsChoose(nodeId, menu.items[menu.index].node_id);
            }
        }, true);
    }
    el.querySelectorAll('[data-agent-steer],[data-agent-followup]').forEach(button => button.addEventListener('click', () => {
        if (input) state.nodeRefsControlDraft = input.value;
    }, true));
    el.querySelectorAll('[data-agent-ref-jump]').forEach(button => {
        button.addEventListener('mousedown', event => event.stopPropagation());
        button.addEventListener('click', event => {
            event.stopPropagation();
            agentNodeRefsJump(nodeId, button.getAttribute('data-agent-ref-jump'));
        });
    });
    agentNodeRefsRefreshPanel(nodeId);
}

// Display metadata is memory-only; the source records retain their existing shape.
function resetAgentTimeline(state) {
    disposeAgentScroll(state);
    state.timeline = [];
    state.timelineMessages = new WeakMap();
    state.timelineTools = new Map();
    state.timelineSeq = 0;
    state.toolGroupExpanded = {};
    state.thoughtExpanded = {};
    state.thinking = [];
    state.scrollState = null;
    state._timelineContent = null;
    state._turnTextMessage = null;
    state._turnSeq = 0;
    state.timelineSourceMessages = state.messages;
    state.timelineSourceTools = state.toolActivities;
    state._timelineGeneration = (state._timelineGeneration || 0) + 1;
    agentCompletionBridge()?.invalidate();
}

function agentTimelineMessage(state, message, kind = 'message') {
    if (!state.timeline) {
        state.timeline = [];
        state.timelineMessages = new WeakMap();
        state.timelineTools = new Map();
        state.timelineSeq = 0;
    }
    let entry = state.timelineMessages.get(message);
    if (!entry) {
        entry = { key: `entry:${++state.timelineSeq}`, kind, message };
        state.timelineMessages.set(message, entry);
        state.timeline.push(entry);
    }
    return entry;
}

function archiveAgentThinking(state) {
    const thinking = state.thinking || [];
    if (!thinking.length) return;
    const text = thinking.map(t => t.text || '').join('');
    const entry = agentTimelineMessage(state, thinking[0], 'thinking');
    const message = { role: 'thinking', text };
    entry.kind = 'message';
    entry.message = message;
    state.timelineMessages.set(message, entry);
    if (text) state.messages.push(message);
    else state.timeline = state.timeline.filter(item => item !== entry);
    state.thinking = [];
}

function agentAppendMessage(state, message) {
    archiveAgentThinking(state);
    state.messages.push(message);
    agentTimelineMessage(state, message);
    return message;
}

function agentTimelineTool(state, toolCallId, activity) {
    // Also supports legacy/history fixtures whose records predate the display metadata.
    if (!state.timeline) agentTimelineSync(state);
    if (state.timelineTools.has(toolCallId)) return;
    const last = state.timeline[state.timeline.length - 1];
    if (last && last.kind === 'tools' && last.turn === activity.turn && !last.sealed) {
        last.items.push({ toolCallId, activity });
    } else {
        state.timeline.push({ kind: 'tools', key: `tools:${toolCallId || ++state.timelineSeq}`,
            turn: activity.turn, items: [{ toolCallId, activity }] });
    }
    state.timelineTools.set(toolCallId, activity);
}

function agentTimelineSync(state) {
    // History restore can replace the source containers without going through an event.
    if (state.timelineSourceMessages && (state.timelineSourceMessages !== state.messages || state.timelineSourceTools !== state.toolActivities)) {
        resetAgentTimeline(state);
    }
    state.timelineSourceMessages = state.messages;
    state.timelineSourceTools = state.toolActivities;
    if (!state.timeline) {
        state.timeline = [];
        state.timelineMessages = new WeakMap();
        state.timelineTools = new Map();
        state.timelineSeq = 0;
    }
    state.timeline = state.timeline.filter(entry => entry.kind === 'tools'
        ? entry.items.some(item => state.toolActivities.has(item.toolCallId))
        : entry.kind === 'thinking' ? (state.thinking || []).includes(entry.message) : state.messages.includes(entry.message));
    for (const entry of state.timeline) {
        if (entry.kind === 'tools') entry.items = entry.items.filter(item => state.toolActivities.has(item.toolCallId));
    }
    for (const id of state.timelineTools.keys()) if (!state.toolActivities.has(id)) state.timelineTools.delete(id);
    for (const msg of state.messages) agentTimelineMessage(state, msg);
    for (const thought of state.thinking || []) agentTimelineMessage(state, thought, 'thinking');
    for (const [id, activity] of state.toolActivities) {
        if (state.timelineTools.has(id)) {
            for (const entry of state.timeline) {
                if (entry.kind === 'tools') {
                    const item = entry.items.find(item => item.toolCallId === id);
                    if (item) item.activity = activity;
                }
            }
        } else agentTimelineTool(state, id, activity);
    }
    return state.timeline;
}

function agentDurationKnown(value) {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

function agentProgressHtml(node) {
    const run = node && node.agentRun;
    const states = ['空闲', '澄清', '计划预览', '执行中', '批量确认', '失败自处理', '等待用户', '已停止', '完成'];
    if (!run || typeof run !== 'object' || Array.isArray(run) || !states.includes(run.state) || run.state === '空闲') return '';
    const known = Number.isInteger(run.step) && Number.isInteger(run.total)
        && run.total > 0 && run.step >= 0 && run.step <= run.total;
    const label = run.state + (known ? ` · ${run.step}/${run.total}` : '');
    const stoppable = !['已停止', '完成'].includes(run.state);
    return `<div class="agent-tui-progress" data-agent-progress="${escapeAttr(node.id)}" role="status">
        <span class="agent-tui-progress-label">${escapeHtml(label)}</span>
        ${known ? `<span class="agent-tui-progress-track"><span class="agent-tui-progress-fill" style="width:${run.step / run.total * 100}%"></span></span>` : ''}
        ${stoppable ? `<button type="button" class="agent-tui-progress-stop" data-agent-abort="${escapeAttr(node.id)}">停止</button>` : ''}
    </div>`;
}

function agentToolNodeIds(args) {
    if (!args || typeof args !== 'object') return [];
    const ids = [args.node_id, ...(Array.isArray(args.node_ids) ? args.node_ids : [])];
    return [...new Set(ids.filter(id => typeof id === 'string' && id && canvasState.nodes.some(node => node.id === id)))];
}

// Labels exist only for the real registered executors in app/agent_extensions/canvas-tools.ts.
// Unknown tools retain their original name; targets are only labels we can verify now.
function agentToolSummary(activity) {
    const name = String(activity.name || '');
    // The Codex adapter prefixes Firefly's registered tool names with its server name.
    const canonical = name.replace(/^firefly\./, '');
    const key = `smart.agentToolLabel.${canonical}`;
    const label = tr(key);
    if (label === key) return name;
    const args = activity.args?.arguments ?? activity.args;
    const targets = agentToolNodeIds(args).map(id => {
        const node = canvasState.nodes.find(item => item.id === id);
        return node.title || id;
    });
    if (canonical === 'canvas.create_node' && args && typeof args.title === 'string' && args.title.trim()) targets.push(args.title);
    return label + (targets.length ? ` · ${[...new Set(targets)].join('、')}` : '');
}

function agentToolResultSummary(result) {
    if (!result || typeof result !== 'object') return '';
    if (Array.isArray(result)) return trf('smart.agentToolResultItems', {count: result.length});
    const text = [result.error?.message, result.error?.detail, result.message, result.detail, result.error]
        .find(value => typeof value === 'string' && value.trim());
    const parts = text ? [text.trim().slice(0, 160)] : [];
    for (const [field, kind] of [['nodes', 'Nodes'], ['connections', 'Connections'], ['media', 'Media']]) {
        if (Array.isArray(result[field])) {
            parts.push(trf('smart.agentToolResultLength', {count: result[field].length, entity: tr(`smart.agentPresentDiff${kind}`)}));
        }
    }
    const records = [result.items, result.results, result.operations].find(Array.isArray);
    if (records) parts.push(trf('smart.agentToolResultRecords', {count: records.length}));
    if (typeof result.status === 'string' && result.status.trim()) parts.push(result.status.trim().slice(0, 48));
    return parts.join(' · ') || trf('smart.agentToolResultFields', {count: Object.keys(result).length});
}

const agentTitleCompletion = { owned: false, listener: null };
function agentClearCompletionTitle() {
    if (typeof document === 'undefined') return;
    if (agentTitleCompletion.owned && typeof document.title === 'string' && document.title.startsWith('(✓) ')) {
        document.title = document.title.slice(4);
    }
    agentTitleCompletion.owned = false;
    if (agentTitleCompletion.listener && document.removeEventListener) {
        document.removeEventListener('visibilitychange', agentTitleCompletion.listener);
    }
    agentTitleCompletion.listener = null;
}
function agentMarkBackgroundCompletion() {
    if (typeof document === 'undefined' || !document.hidden || typeof document.title !== 'string') return;
    if (!document.title.startsWith('(✓) ')) {
        document.title = '(✓) ' + document.title;
        agentTitleCompletion.owned = true;
    }
    if (!agentTitleCompletion.listener && document.addEventListener) {
        agentTitleCompletion.listener = () => { if (!document.hidden) agentClearCompletionTitle(); };
        document.addEventListener('visibilitychange', agentTitleCompletion.listener);
    }
}

// #280：连续连接失败上限——达到后停止自动重连，节点保持失败态直到用户点「重试连接」。
const AGENT_RECONNECT_MAX_ATTEMPTS = 8;

// #280：重连指数退避（纯函数，tests/canvas_module_units/test-canvas-agent-tui.mjs 单测）。
// failCount 为已发生的连接失败次数（>=1），返回值是下一次连接前的等待毫秒数：
// 1s 起步、每次翻倍、上限 30s → 1, 2, 4, 8, 16, 30, 30, 30（第 8 次失败触顶直接停止，不再排程）。
function agentReconnectDelayMs(failCount, baseMs = 1000, capMs = 30000) {
    if (!Number.isFinite(failCount) || failCount < 1) return baseMs;
    const exponent = Math.min(failCount - 1, 30);
    return Math.min(capMs, baseMs * Math.pow(2, exponent));
}

// #280：安排一次退避重连（定时器到期直接尝试连接；失败后的下一次排程由 onclose 负责）。
function scheduleAgentReconnect(state, nodeId, projectId) {
    if (agentCanvasWriteLocked()) return;
    state.reconnectTimer = setTimeout(() => {
        state.reconnectTimer = null;
        openAgentWebSocket(nodeId, projectId);
    }, agentReconnectDelayMs(state.retryCount));
}

// #280: rendering must not bypass the backoff or restart a live host.
function recordAgentConnectFailure(state, nodeId, projectId) {
    state.retryCount += 1;
    if (state.retryCount >= AGENT_RECONNECT_MAX_ATTEMPTS) {
        state.reconnectStopped = true;
        state.status = 'reconnect_stopped';
    } else {
        state.status = state.lastError ? 'failed' : 'reconnecting';
        scheduleAgentReconnect(state, nodeId, projectId);
    }
    renderAgentNode(nodeId);
}

function connectAgentWebSocket(nodeId, projectId, options = {}) {
    const state = getAgentTuiState(nodeId);
    // The session event can trigger history replay as soon as the socket opens (#318).
    state.projectId = projectId;
    if (agentCanvasWriteLocked() || agentIsReadonly(state)) return null; // Viewing cannot start a host.
    if (agentSocketInFlight(state)) {
        return state.socket;
    }

    // #280：失败后按 agentReconnectDelayMs 退避，达到 AGENT_RECONNECT_MAX_ATTEMPTS 后停止自动重连；手动 force 清退避并立即连接。
    const force = Boolean(options && options.force);
    if (force) {
        if (state.reconnectTimer) {
            clearTimeout(state.reconnectTimer);
            state.reconnectTimer = null;
        }
        state.retryCount = 0;
        state.reconnectStopped = false;
    } else if (state.reconnectStopped || state.reconnectTimer) {
        // 已触顶停止，或已有退避在途：不重复建连/排程（渲染重绑定也会走到这里）。
        return null;
    } else if (state.retryCount > 0) {
        // 有失败记录且无在途定时器（防御路径，正常情况 onclose 已排好）。
        state.status = state.lastError ? 'failed' : 'reconnecting';
        scheduleAgentReconnect(state, nodeId, projectId);
        renderAgentNode(nodeId);
        return null;
    }

    return openAgentWebSocket(nodeId, projectId);
}

// #280：CONNECTING 和 OPEN 都算连接在途；重复建连会引发重连风暴。
function agentSocketInFlight(state) {
    return Boolean(state.socket && Number(state.socket.readyState) <= 1);
}

function agentRuntimeDetail(value) {
    return typeof value === 'string' ? value.trim().replace(/^Error:\s*/i, '').slice(0, 1200) : '';
}

function agentRuntimeEventDetail(event) {
    return agentRuntimeDetail(event.detail) || agentRuntimeDetail(event.errorMessage)
        || agentRuntimeDetail(event.message) || agentRuntimeDetail(event.error);
}

function agentRecordRuntimeIssue(state, kind, detail, extra = {}) {
    if (state._applyingReplay) return;
    state.runtimeRevision++;
    state.lastError = detail;
    state.runtimeIssue = { kind, detail, ...extra };
}

function agentClearRuntimeIssue(state) {
    if (state._applyingReplay) return;
    state.runtimeRevision++;
    state.lastError = '';
    state.runtimeIssue = null;
}

function agentObserveRuntimeStatus(state, data) {
    state.runtimeRevision++;
    const status = data.status;
    const exited = status === 'crashed' || status === 'stopped';
    if (typeof data.is_running === 'boolean' || exited || ['running', 'busy', 'waiting_confirm'].includes(status)) {
        state.hostRunning = data.is_running ?? !exited;
    }
    if (typeof data.is_busy === 'boolean') state.hostBusy = data.is_busy;
    if (typeof data.stop_error === 'string') state.stopStatusError = agentRuntimeDetail(data.stop_error);
    if (data.effort_state) state.effortState = data.effort_state;
    if (status === 'crashed') {
        state.status = 'crashed';
        const detail = agentRuntimeDetail(data.last_error);
        if (detail || !state.runtimeIssue) agentRecordRuntimeIssue(state, 'Crash', detail);
    } else if (status === 'stopped' || status === 'aborted') {
        state.status = 'stopped';
        agentClearRuntimeIssue(state);
    } else if (!state.stopPending) {
        state.status = data.is_busy === true ? 'busy' : (status === 'running' ? 'idle' : status || 'idle');
    }
}

async function agentFetchRuntimeStatus(projectId, nodeId, host) {
    const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/status`);
    const data = await response.json();
    if (!response.ok) throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
    if (typeof data.status !== 'string' || data.host !== host) throw new Error(tr('smart.agentRuntimeInvalidStatus'));
    return data;
}

function agentRuntimeRequestOwner(nodeId, state) {
    const epoch = state.viewEpoch;
    return () => agentTuiState.get(nodeId) === state && state.viewEpoch === epoch
        && !state.closing && !agentIsReadonly(state);
}

async function reconnectAgentRuntime(nodeId, projectId, state) {
    if (agentCanvasWriteLocked()) return;
    if (agentSocketInFlight(state) || agentIsReadonly(state)) return;
    const owns = agentRuntimeRequestOwner(nodeId, state);
    const revision = state.runtimeRevision;
    connectAgentWebSocket(nodeId, projectId, { force: true });
    renderAgentNode(nodeId);
    try {
        const data = await agentFetchRuntimeStatus(projectId, nodeId, state.activeHost);
        if (owns() && state.runtimeRevision === revision) {
            agentObserveRuntimeStatus(state, data);
            if (data.is_running === true && state.runtimeIssue?.kind === 'Status') agentClearRuntimeIssue(state);
        }
    } catch (error) {
        if (owns() && state.runtimeRevision === revision) agentRecordRuntimeIssue(state, 'Status', agentRuntimeDetail(error.message));
    }
    if (owns()) renderAgentNode(nodeId);
}

async function restartAgentRuntime(nodeId, projectId, state) {
    if (agentCanvasWriteLocked()) return;
    if (agentIsReadonly(state) || state.hostRunning !== false || state.restartPending || state.stopPending || state.confirm) return;
    const owns = agentRuntimeRequestOwner(nodeId, state);
    const host = state.activeHost;
    state.restartPending = true;
    renderAgentNode(nodeId);
    let revision = state.runtimeRevision;
    try {
        const current = await agentFetchRuntimeStatus(projectId, nodeId, host);
        if (agentCanvasWriteLocked() || !owns() || state.runtimeRevision !== revision || state.stopPending || state.confirm) return;
        agentObserveRuntimeStatus(state, current);
        if (state.hostRunning !== false || current.is_busy === true) return;
        revision = state.runtimeRevision;
        const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes`, {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Agent-Project': projectId },
            body: JSON.stringify({ node_id: nodeId, agentCli: host }),
        });
        const data = await response.json();
        if (!response.ok || data.success !== true || data.node_id !== nodeId || data.agentCli !== host) {
            throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
        }
        if (!owns()) return;
        revision = state.runtimeRevision;
        const verified = await agentFetchRuntimeStatus(projectId, nodeId, host);
        if (!owns() || state.runtimeRevision !== revision) return;
        if (verified.is_running === true || (verified.is_running === undefined && ['running', 'busy'].includes(verified.status))) agentClearRuntimeIssue(state);
        agentObserveRuntimeStatus(state, verified);
        if (!agentSocketInFlight(state)) connectAgentWebSocket(nodeId, projectId, { force: true });
    } catch (error) {
        if (owns() && state.runtimeRevision === revision) agentRecordRuntimeIssue(state, 'Start', agentRuntimeDetail(error.message));
    } finally {
        if (owns()) { state.restartPending = false; renderAgentNode(nodeId); }
    }
}

function openAgentWebSocket(nodeId, projectId) {
    if (agentCanvasWriteLocked()) return null;
    const state = getAgentTuiState(nodeId);

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const host = window.location.host;
    const wsUrl = `${protocol}//${host}/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/stream`;

    try {
        state.socket = new WebSocket(wsUrl);
    } catch (e) {
        console.error('Failed to connect agent WebSocket:', e);
        // #280：构造函数失败也算一次连续失败（拿不到 close 事件，否则不会进入退避）。
        recordAgentConnectFailure(state, nodeId, projectId);
        return null;
    }
    const socket = state.socket;

    // #280：本实例已被新连接（如手动「重试连接」）顶替时，忽略它迟到的事件——
    // 否则旧实例的 close/error 会误触发一次退避排程、或把新连接的状态改回 error。
    const epoch = state.viewEpoch, socketHost = state.activeHost;
    const isStale = () => state.socket !== socket || state.viewEpoch !== epoch || state.activeHost !== socketHost;

    socket.onmessage = (event) => {
        if (isStale()) return;
        let data;
        try { data = JSON.parse(event.data); }
        catch (e) { console.error('Failed to parse agent event:', e); return; }
        // Scoped decision receipts are socket-local and do not carry a host.
        if (data?.type === 'confirm_result' && !data.host && agentIsLayoutConfirmId(data.confirm_id)) data.host = socketHost;
        handleAgentEvent(nodeId, data);
    };

    socket.onclose = () => {
        if (isStale()) return;
        state.socket = null;
        state._turnFailed = true;
        finalizeAgentStreamingTurn(state);
        if (state.closing) {
            // #280：节点删除/主动清理——只标记已断开，不安排重连。
            state.status = 'disconnected';
            return;
        }
        // #280：后端主动断开（含「握手成功但 spawn 失败被服务端切断」）算一次连续失败：
        // 指数退避排下一次，触顶则停止等手动重试。
        recordAgentConnectFailure(state, nodeId, projectId);
    };

    socket.onerror = () => {
        if (isStale()) return;
        state.status = 'error';
        state._turnFailed = true;
        finalizeAgentStreamingTurn(state);
        // 真实契约里 onerror 之后总会跟 onclose，退避排程由 onclose 统一负责，这里不重复。
    };

    state.status = 'connecting';
    return state.socket;
}

// 本轮结束（turn_end）或本轮永远结束不了（进程崩溃 / WS 断开 / 出错）时必须把末条
// 流式消息定型：streaming 标记只在追加增量时写入且之前没人清，下一轮的
// text_delta / thinking_delta 就会续写到上一轮末尾（#222 的用户可见症状）。
function finalizeAgentStreamingTurn(state){
    const reply = state._turnTextMessage;
    if (reply) delete reply.streaming;
    const lastMessage = state.messages[state.messages.length - 1];
    if (lastMessage && lastMessage.streaming) delete lastMessage.streaming;
    archiveAgentThinking(state);
}

// Pi message.timestamp is in milliseconds. The Firefly replay envelope (not the WS event)
// has a server-recorded Unix time in seconds. Neither source exists on optimistic user rows.
function agentMessageTimestamp(ms) {
    return Number.isFinite(ms) && ms > 0 && ms <= 8.64e15 ? ms : undefined;
}

// Start the read-only first page as soon as the render has node and project IDs.
// A failed speculative request is discarded; the mounted view retries normally.
async function agentReadHistoryResponse(url) {
    const r = await fetch(url);
    const data = await r.json();
    if (!r.ok) throw new Error(agentNodeRefsError(data, `HTTP ${r.status}`));
    if (!Array.isArray(data.events)) throw new Error('Invalid Agent events response');
    return data;
}
function agentPrefetchInitialHistory(nodeId, projectId, state) {
    if (!projectId || state.historyLoaded || state.historyBlocked || state._replayInFlight || state._historyPrefetch) return;
    const host = state.viewHost;
    const url = `/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/events/page?host=${encodeURIComponent(host)}&turns=5`;
    const prefetch = { projectId, host, epoch: state.viewEpoch, generation: state._timelineGeneration || 0 };
    prefetch.promise = agentReadHistoryResponse(url).then(data => {
        if (typeof data.has_more !== 'boolean' || (data.has_more && typeof data.cursor !== 'string')) throw new Error('Invalid Agent history cursor');
        return data;
    }).catch(() => null);
    state._historyPrefetch = prefetch;
}

// #318 票 C：事件回放。WS session 确认事件后拉 GET events?since=lastSeq 重建：
// 页面刷新=全量（lastSeq 0）；断线重连=补缺口。竞态：回放在途时 live 事件先进
// 缓冲，批处理完再按 seq 刷（去重统一由 seq 承担）。
function replayAgentEvents(nodeId, state) {
    const projectId = state.projectId;
    if (!projectId) return;
    if (state._replayInFlight) {
        if (!state._applyingReplay) state._replayAgain = true;
        return state._replayPromise;
    }
    state._replayInFlight = true;
    state._replayBuffer = state._replayBuffer || [];
    const since = state.lastSeq || 0;
    const initial = !state.historyLoaded && !since;
    const beforeInitial = initial ? new Set(state.messages) : null;
    let generation = state._timelineGeneration || 0;
    const epoch = state.viewEpoch, host = state.viewHost;
    const current = () => agentTuiState.get(nodeId) === state && state.viewEpoch === epoch
        && generation === (state._timelineGeneration || 0) && !state.closing;
    const base = `/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/events`;
    const url = initial ? `${base}/page?host=${encodeURIComponent(host)}&turns=5`
        : `${base}?since=${since}&host=${encodeURIComponent(host)}`;
    let succeeded = false;
    const prefetch = state._historyPrefetch;
    state._historyPrefetch = null;
    const usablePrefetch = initial && prefetch && prefetch.projectId === projectId && prefetch.host === host
        && prefetch.epoch === epoch && prefetch.generation === generation;
    const request = usablePrefetch ? prefetch.promise.then(data => data || agentReadHistoryResponse(url)) : agentReadHistoryResponse(url);
    const replay = request.then(data => {
        if (initial && (typeof data.has_more !== 'boolean' || (data.has_more && typeof data.cursor !== 'string'))) {
            throw new Error('Invalid Agent history cursor');
        }
        return data;
    }).then(d => {
        if (!current()) return;
        state.eventsError = '';
        let optimistic = [];
        if (initial) {
            // A prompt may be submitted after the server took the snapshot. Its
            // user_prompt is persisted but not broadcast, so keep local rows.
            optimistic = state.messages.filter(message => !beforeInitial.has(message)
                || (message.request_id && message.delivery && message.delivery !== 'accepted'));
            state.messages = [];
            state.lastHistoryError = null;
            state.toolActivities.clear();
            resetAgentTimeline(state);
            generation = state._timelineGeneration;
            state.historyCursor = d.cursor || null;
            state.historyHasMore = d.has_more;
            state.historyPruned = false;
            state._nativeTextRows = state._nativeThoughtRows = null;
            state._nativeReplyReplayed = false;
            state._nativeTurnAborted = false;
            state.historyLoaded = true;
        }
        const liveRuntime = {status: state.status, stopPending: state.stopPending, stopStatusError: state.stopStatusError,
            hostRunning: state.hostRunning, hostBusy: state.hostBusy, _aborted: state._aborted, _turnFailed: state._turnFailed};
        state._applyingReplay = true;
        state._batchHistory = true;
        try {
            for (const rec of d.events) {
                const ev = rec && rec.event;
                if (!ev || (ev.host || rec.host || 'pi') !== host) continue;
                const s = Number(rec.seq || ev.seq || 0);
                if (s && s > (state.lastSeq || 0)) {
                    state.lastSeq = s;
                    const recordedAt = Number.isFinite(rec.ts) ? agentMessageTimestamp(rec.ts * 1000) : undefined;
                    applyAgentEventBody(nodeId, ev, recordedAt);
                }
            }
            state.lastSeq = Math.max(state.lastSeq || 0, Number(d.last_seq) || 0);
            for (const message of optimistic) {
                const index = message.request_id ? state.messages.findIndex(row => row.request_id === message.request_id) : -1;
                if (index < 0) {
                    agentAppendMessage(state, message);
                } else {
                    const canonical = state.messages[index];
                    Object.assign(message, canonical);
                    state.messages[index] = message;
                    const entry = state.timelineMessages.get(canonical);
                    if (entry) { entry.message = message; state.timelineMessages.set(message, entry); }
                }
            }
        } finally {
            // The live subscription owns transport and host status, not the last historical turn.
            Object.assign(state, liveRuntime);
            state._applyingReplay = false;
            state._batchHistory = false;
        }
        succeeded = true;
        state.historyBlocked = false;
        state.historyRetry = '';
    }).catch(e => {
        if (!current()) return;
        state.eventsError = `读取宿主历史失败：${e.message || e}`;
        state.historyBlocked = true;
        state.historyRetry = 'replay';
        console.warn('[agent-tui] 事件回放请求失败', e);
    }).finally(() => {
        if (!current()) return;
        state._replayInFlight = false;
        const replayAgain = state._replayAgain;
        state._replayAgain = false;
        // Catch up from the snapshot high-water before consuming later live events.
        // Otherwise a buffered higher seq can hide an unbroadcast user prompt.
        if (succeeded && replayAgain) {
            renderAgentNode(nodeId);
            return replayAgentEvents(nodeId, state);
        }
        if (succeeded) {
            const buf = state._replayBuffer || [];
            state._replayBuffer = [];
            buf.sort((a, b) => (Number(a.seq) || 0) - (Number(b.seq) || 0));
            let gap = false;
            state._batchHistory = true;
            try {
                for (let i = 0; i < buf.length; i++) {
                    const ev = buf[i], s = Number(ev.seq) || 0;
                    if (s && s <= (state.lastSeq || 0)) continue;
                    // A persisted user_prompt is not broadcast. A higher buffered
                    // live seq cannot advance the cursor across that missing row.
                    if (s && s > (state.lastSeq || 0) + 1) {
                        state._replayBuffer = buf.slice(i);
                        gap = true;
                        break;
                    }
                    if (s) state.lastSeq = s;
                    applyAgentEventBody(nodeId, ev);
                }
            } finally { state._batchHistory = false; }
            if (gap) {
                const since = state.lastSeq || 0;
                if (state._historyGapSince === since) {
                    state.eventsError = '历史事件存在缺口，请重试历史加载。';
                    state.historyBlocked = true;
                    state.historyRetry = 'replay';
                } else {
                    state._historyGapSince = since;
                    renderAgentNode(nodeId);
                    return replayAgentEvents(nodeId, state);
                }
            } else {
                state._historyGapSince = null;
            }
        }
        if (succeeded) {
            agentSyncBatchRecovery(nodeId, state);
            agentOfferPendingConfirmModal(nodeId, state);
            refreshReplayedAgentQuestion(nodeId, state);
        }
        renderAgentNode(nodeId);
    });
    state._replayPromise = replay;
    return replay;
}

// Older pages are complete turns. Reduce into an isolated view, then prepend
// its timeline without changing the active run or the existing anchor keys.
function loadOlderAgentEvents(nodeId, state) {
    if (!state.projectId || !state.historyHasMore || !state.historyCursor || state.historyLoadingOlder) return;
    state.historyLoadingOlder = true;
    const cursor = state.historyCursor, host = state.viewHost, epoch = state.viewEpoch;
    const generation = state._timelineGeneration || 0;
    const current = () => agentTuiState.get(nodeId) === state && state.viewEpoch === epoch
        && generation === (state._timelineGeneration || 0) && !state.closing && state.historyCursor === cursor;
    const base = `/api/projects/${encodeURIComponent(state.projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/events/page`;
    fetch(`${base}?host=${encodeURIComponent(host)}&turns=5&cursor=${encodeURIComponent(cursor)}`)
        .then(async r => {
            const d = await r.json();
            if (!r.ok) {
                const error = new Error(agentNodeRefsError(d, `HTTP ${r.status}`));
                error.status = r.status;
                throw error;
            }
            if (!Array.isArray(d.events) || typeof d.has_more !== 'boolean' || (d.has_more && typeof d.cursor !== 'string')) throw new Error('Invalid Agent history page');
            return d;
        }).then(d => {
            if (!current()) return;
            const older = { ...createAgentHostView(), activeHost: host, viewHost: host, viewEpoch: epoch,
                _applyingReplay: true, _batchHistory: true, _replayInFlight: true };
            agentTuiState.set(nodeId, older);
            try {
                for (const rec of d.events) {
                    const ev = rec && rec.event;
                    if (!ev || (ev.host || rec.host || 'pi') !== host) continue;
                    const recordedAt = Number.isFinite(rec.ts) ? agentMessageTimestamp(rec.ts * 1000) : undefined;
                    applyAgentEventBody(nodeId, ev, recordedAt);
                }
                agentTimelineSync(older);
            } finally { agentTuiState.set(nodeId, state); }
            // A receipt can be on a newer page than its original question. Keep its
            // newest data and stable anchor, but restore the original chronological slot.
            const moved = new Set();
            for (const entry of older.timeline || []) {
                const id = entry.message?.presentation?.id;
                const existing = id && state.messages.find(message => message.presentation?.id === id);
                if (!existing) continue;
                const currentEntry = state.timelineMessages.get(existing);
                const index = older.messages.indexOf(entry.message);
                older.messages[index] = existing;
                entry.message = existing;
                if (currentEntry) { entry.key = currentEntry.key; moved.add(entry); }
                state.messages.splice(state.messages.indexOf(existing), 1);
                state.timeline = state.timeline.filter(item => item !== currentEntry);
            }
            const prefix = `older:${++state.olderPageSerial}:`;
            for (const [id, activity] of older.toolActivities) {
                state.toolActivities.set(prefix + id, activity);
                state.timelineTools.set(prefix + id, activity);
            }
            for (const entry of older.timeline || []) {
                if (!moved.has(entry)) entry.key = prefix + entry.key;
                if (entry.kind === 'tools') entry.items.forEach(item => { item.toolCallId = prefix + item.toolCallId; });
                else if (entry.message) state.timelineMessages.set(entry.message, entry);
            }
            const duplicateCards = new Set(older.messages.filter(message => message.completion?.turnId
                && state.messages.some(existing => existing.completion?.turnId === message.completion.turnId)));
            state.messages.unshift(...older.messages.filter(message => !duplicateCards.has(message)));
            state.timeline.unshift(...(older.timeline || []).filter(entry => !duplicateCards.has(entry.message)));
            state.historyCursor = d.cursor || null;
            state.historyHasMore = d.has_more;
            state.historyPruned ||= older.historyPruned;
            state.eventsError = '';
            state.historyRetry = '';
        }).catch(e => {
            if (!current()) return;
            state.eventsError = e.status === 409 ? '历史已变化，重试将重新加载最近消息。' : `读取更早历史失败：${e.message || e}`;
            state.historyRetry = e.status === 409 ? 'reload' : 'older';
        }).finally(() => {
            if (agentTuiState.get(nodeId) !== state || state.viewEpoch !== epoch
                || generation !== (state._timelineGeneration || 0) || state.closing) return;
            state.historyLoadingOlder = false;
            renderAgentNode(nodeId);
        });
}

function agentSettlePiPromptRuntime(state, detail) {
    // A failed prompt RPC never started a turn. A generic runtime error still offers Stop.
    state.hostRunning = true;
    state.hostBusy = false;
    state.status = 'idle';
    state._aborted = false;
    state._turnFailed = true;
    agentRecordRuntimeIssue(state, 'Error', detail, { promptRejected: true });
}

function handleAgentEvent(nodeId, event) {
    const state = getAgentTuiState(nodeId);
    if (agentIsReadonly(state) || (event.host || 'pi') !== state.viewHost) return;

    // #318 票 C：seq 去重（live/回放共用一条链）；回放在途先缓冲防丢缺口。
    const seq = Number(event.seq);
    if (Number.isFinite(seq)) {
        const lastSeq = state.lastSeq || 0;
        const replaying = state._replayInFlight || state.historyBlocked;
        const gap = state.historyLoaded && state.projectId && seq > lastSeq + 1;
        // user_prompt persists without a live frame. A fresh live rejection may
        // arrive across that gap, but historical replay must not change runtime.
        if ((replaying || gap) && event.type === 'error' && event.code === 'PI_PROMPT_REJECTED'
            && seq > Math.max(lastSeq, state._piPromptRuntimeSeq || 0) && !state.stopPending) {
            state._piPromptRuntimeSeq = seq;
            agentSettlePiPromptRuntime(state, agentRuntimeEventDetail(event));
            agentNodeRefsApplyEvent(nodeId, event);
            renderAgentNode(nodeId);
        }
        if (replaying) {
            state._replayBuffer = state._replayBuffer || [];
            state._replayBuffer.push(event);
            return;
        }
        if (seq <= lastSeq) return;
        if (gap) {
            state._replayBuffer.push(event);
            replayAgentEvents(nodeId, state);
            return;
        }
        state.lastSeq = seq;
    }
    applyAgentEventBody(nodeId, event);
}

// A continuing text delta changes only the streaming row. Keeping the rest of the
// DOM mounted avoids reparsing long history and preserves native scrolling/focus.
function updateAgentStreamingText(state, message) {
    const binding = state.scrollBinding;
    const entry = state.timelineMessages && state.timelineMessages.get(message);
    if (!binding || binding.body.isConnected === false || !entry) return false;
    const row = binding.body.querySelector(`[data-agent-entry-key="${entry.key}"]`);
    const text = row && row.querySelector('.agent-tui-msg-streaming .agent-tui-msg-text');
    if (!text) return false;
    text.innerHTML = renderAgentAssistantHtml(message.text);
    if (state.scrollState && !state.scrollState.atBottom) state.scrollState.unread = true;
    updateAgentBackLatest(state);
    scheduleAgentScrollLayout(state);
    return true;
}

function scheduleAgentThinkingUpdate(nodeId, state, thought, finishedText) {
    const binding = state.scrollBinding;
    if (!binding || binding.body.isConnected === false || binding.timelineGeneration !== state._timelineGeneration
        || typeof requestAnimationFrame !== 'function') return false;
    // Reducer state is synchronous; only this mount's DOM projection waits for a frame (#548).
    binding.thinkingUpdate = { thought, finishedText: finishedText || binding.thinkingUpdate?.finishedText };
    if (binding.thinkingFrame != null) return true;
    binding.thinkingFrame = requestAnimationFrame(() => {
        const update = binding.thinkingUpdate;
        binding.thinkingFrame = null;
        binding.thinkingUpdate = null;
        if (state.scrollBinding !== binding || binding.body.isConnected === false
            || binding.timelineGeneration !== state._timelineGeneration || !state.thinking?.includes(update.thought)) return;
        const entry = state.timelineMessages?.get(update.thought);
        if (!entry || entry.kind !== 'thinking') return;
        const body = binding.body;
        if (update.finishedText) finishAgentStreamingText(state, body, update.finishedText);
        const selector = `[data-agent-entry-key="${entry.key}"]`;
        const text = body.querySelector(selector)?.querySelector('.agent-tui-thought-live .agent-tui-thinking-text');
        if (text) text.textContent = update.thought.text;
        else {
            const messages = body.querySelector('[data-agent-tui-messages]');
            if (!messages) { renderAgentNode(nodeId); return; }
            const html = `<div class="agent-tui-entry" data-agent-entry-key="${escapeAttr(entry.key)}">${agentThoughtHtml(state, entry)}</div>`;
            const recovery = messages.querySelector('.agent-batch-recovery');
            if (recovery) recovery.insertAdjacentHTML('beforebegin', html);
            else messages.insertAdjacentHTML('beforeend', html);
            messages.querySelector('.agent-tui-empty')?.remove();
            body.classList.remove('agent-tui-body-empty');
            bindAgentThought(body.querySelector(selector)?.querySelector('[data-agent-thought]'), nodeId, state);
        }
        if (state.scrollState && !state.scrollState.atBottom) state.scrollState.unread = true;
        updateAgentBackLatest(state);
        scheduleAgentScrollLayout(state);
    });
    return true;
}

function restoreAgentAssistantSnapshot(state, message, recordedAt) {
    const content = message.content;
    const parts = Array.isArray(content) ? content : [];
    const read = kind => parts.filter(part => part?.type === kind && typeof part[kind] === 'string')
        .map(part => part[kind]).join('');
    const restore = (value, rows, insert) => {
        if (!value) return;
        if (!rows?.length) { insert(value); return; }
        const retained = rows.map(row => row.text).join('');
        // Trimming can leave a suffix of an active message. Keep the anchors of any retained rows.
        if (rows.length === 1) rows[0].text = value;
        else if (retained && retained !== value && value.endsWith(retained)) {
            rows[0].text = value.slice(0, -retained.length) + rows[0].text;
        }
    };
    restore(read('thinking'), state._nativeThoughtRows, text => {
        const thought = {text};
        (state.thinking ||= []).push(thought);
        agentTimelineMessage(state, thought, 'thinking');
    });
    restore(typeof content === 'string' ? content : read('text'), state._nativeTextRows, text => {
        const timestamp = agentMessageTimestamp(message.timestamp) ?? recordedAt;
        state._turnTextMessage = agentAppendMessage(state, { role: 'assistant', text,
            ...(timestamp !== undefined ? { timestamp } : {}) });
    });
}

function applyAgentEventBody(nodeId, event, recordedAt) {
    const state = getAgentTuiState(nodeId);
    // Older-page reducers have no projectId; read-only hosts cannot publish active canvas state.
    if (state.projectId && !agentIsReadonly(state) && (event.host || 'pi') === state.activeHost
        && (event.type === 'confirm' || event.type === 'confirm_resolved')) {
        window.canvasAgentActivity?.consumeConfirmation({project_id: state.projectId, node_id: nodeId,
            host: state.activeHost, event});
    }
    const eventType = event.type;
    if (eventType === 'user_prompt' || eventType === 'agent_start' || eventType === 'agent_end'
        || eventType === 'turn_start' || eventType === 'turn_end'
        || (eventType === 'message_start' && event.message?.role === 'assistant')) {
        state._nativeTextRows = state._nativeThoughtRows = null;
        state._nativeReplyReplayed = Boolean(state._applyingReplay && eventType !== 'turn_end' && eventType !== 'agent_end');
    }
    if (agentNodeRefsApplyEvent(nodeId, event, recordedAt)) return;
    let streamingText = null, streamingThought = null, finishedText = null;

    switch (eventType) {
        case 'history_pruned':
            state.historyPruned = true;
            break;
        case 'message_end':
            if (event.message?.role !== 'assistant') break;
            // An open reply can cross from compacted replay to a live terminal snapshot.
            if (state._applyingReplay || state._nativeReplyReplayed) {
                restoreAgentAssistantSnapshot(state, event.message, recordedAt);
                finalizeAgentStreamingTurn(state);
            }
            state._nativeTextRows = state._nativeThoughtRows = null;
            state._nativeReplyReplayed = false;
            break;
        case 'plan':
        case 'question':
        case 'diff': {
            const p = event.presentation;
            if (!p || p.schema !== 1 || p.kind !== eventType || typeof p.id !== 'string' || !p.id || !p.data) break;
            const row = state.messages.find(message => message.presentation?.id === p.id);
            const deliveryError = event.delivery_error ? agentNodeRefsError({ detail: event.delivery_error }, tr('smart.agentPresentDeliveryUnconfirmed')) : '';
            if (row) {
                row.presentationVersion = (row.presentationVersion || 0) + 1;
                row.presentation = p;
                if (deliveryError) row.presentationDeliveryError = deliveryError;
                if (p.state === 'answered' || p.state === 'expired') {
                    row.presentationError = '';
                    row.presentationSending = false;
                }
            } else {
                finalizeAgentStreamingTurn(state);
                agentAppendMessage(state, { role: 'presentation', presentation: p, presentationReadonly: Boolean(state._applyingReplay),
                    presentationReplayCandidate: Boolean(state._applyingReplay && state.projectId),
                    presentationThread: agentPresentationThread(nodeId, state), presentationProject: agentProjectId(),
                    presentationCanvas: agentViewCanvasId(), presentationDeliveryError: deliveryError });
            }
            break;
        }
        case 'user_prompt':
            // user_prompt 仅回放，live 不广播，避免乐观用户消息产生回声。
            agentAppendMessage(state, { role: 'user', text: String(event.text || ''),
                ...(recordedAt !== undefined ? { timestamp: recordedAt } : {}) });
            break;
        case 'session':
            if (!['stopped', 'crashed'].includes(event.status)) agentClearRuntimeIssue(state);
            agentObserveRuntimeStatus(state, event);
            if (['idle', 'running', 'stopped', 'crashed', 'aborted'].includes(event.status)) {
                state.stopPending = false;
                state.stopStatusError = '';
                state.queuedInputs.clear();
            }
            state.retryCount = 0;
            state.reconnectStopped = false;
            if (state.reconnectTimer) {
                clearTimeout(state.reconnectTimer);
                state.reconnectTimer = null;
            }
            replayAgentEvents(nodeId, state);
            break;
        case 'agent_start':
            finalizeAgentStreamingTurn(state);
            agentTimelineSync(state);
            if (state.timeline.length) state.timeline[state.timeline.length - 1].sealed = true;
            state._turnTextMessage = null;
            state._turnFailed = false;
            state._aborted = false;
            state._nativeTurnAborted = false;
            state.lastHistoryError = null;
            if (!state._applyingReplay) {
                state.stopStatusError = '';
                state.hostRunning = true;
                state.hostBusy = undefined;
                agentClearRuntimeIssue(state);
            }
            state.status = 'busy';
            state._turnSeq = (state._turnSeq || 0) + 1;
            break;
        case 'agent_end':
            if (event.willRetry !== true) {
                state.stopStatusError = '';
                state.stopPending = false;
                // Steering belongs to the completed turn; follow-ups may await later turns.
                for (const id of state.queuedInputs) {
                    if (state.messages.some(message => (message.queue_id || message.request_id) === id && message.input_type === 'steer')) state.queuedInputs.delete(id);
                }
            }
            finalizeAgentStreamingTurn(state);
            if (event.willRetry !== true && !state._applyingReplay && !state._turnFailed && !state._aborted && !['crashed', 'failed', 'error'].includes(state.status)) agentMarkBackgroundCompletion();
            if (!state._applyingReplay) state.hostBusy = false;
            if (state._aborted && event.willRetry !== true) {
                state.status = 'stopped';
                agentClearRuntimeIssue(state);
            } else if (!['crashed', 'failed', 'error'].includes(state.status) || event.willRetry === true) {
                state.status = event.willRetry === true ? 'retrying' : 'idle';
            }
            agentCompletionBridge()?.complete(nodeId, state, event, state._nativeTurnAborted === true);
            if (event.willRetry !== true) state._nativeTurnAborted = false;
            break;
        case 'turn_start':
            finalizeAgentStreamingTurn(state);
            agentTimelineSync(state);
            if (state.timeline.length) state.timeline[state.timeline.length - 1].sealed = true;
            state._turnTextMessage = null;
            state.status = 'busy';
            break;
        case 'turn_end': {
            if (!state.stopPending && !['busy', 'retrying'].includes(state.status)) state.status = 'idle';
            const msg = event.message || {};
            if (msg.stopReason === 'aborted') {
                state._aborted = true;
                // A local Stop click is not proof that the native turn was interrupted.
                state._nativeTurnAborted = true;
            }
            const content = msg.content || [];
            const text = content
                .filter(c => c && c.type === 'text')
                .map(c => c.text || '')
                .join('');
            // 轮次结束必须定型，避免下一轮增量续写上一轮回复（#222）。
            const lastMessage = state._turnTextMessage || state.messages[state.messages.length - 1];
            const streamedThisTurn = Boolean(state._turnTextMessage || (lastMessage && lastMessage.role === 'assistant' && lastMessage.streaming));
            const nativeTime = agentMessageTimestamp(msg.timestamp);
            const timestamp = nativeTime ?? recordedAt;
            finalizeAgentStreamingTurn(state);
            if (streamedThisTurn) {
                if (text && !lastMessage.text) lastMessage.text = text;
                const knownTime = nativeTime ?? lastMessage.timestamp ?? recordedAt;
                if (knownTime !== undefined) lastMessage.timestamp = knownTime;
            } else if (text) {
                agentAppendMessage(state, { role: 'assistant', text,
                    ...(timestamp !== undefined ? { timestamp } : {}) });
            }
            // #288: Native failures may carry errorMessage without assistant content.
            if (!state._aborted && (msg.stopReason === 'error' || msg.errorMessage)) {
                state._turnFailed = true;
                const detail = agentRuntimeDetail(msg.errorMessage);
                agentRecordRuntimeIssue(state, 'Model', detail);
                agentAppendMessage(state, { role: 'system', text: [tr('smart.agentRuntimeModel'), detail].filter(Boolean).join(' · '), diagnostic: true });
            } else if (state._aborted && !state.stopPending && !state._applyingReplay) {
                state.status = 'stopped';
                agentClearRuntimeIssue(state);
            }
            break;
        }
        case 'message_update': {
            const ame = event.assistantMessageEvent || {};
            if (state._applyingReplay) state._nativeReplyReplayed = true;
            if (ame.type === 'text_delta') {
                const delta = ame.delta || '';
                archiveAgentThinking(state);
                const last = state.messages[state.messages.length - 1];
                const nativeTime = agentMessageTimestamp(event.message?.timestamp);
                const timestamp = nativeTime ?? recordedAt;
                if (last && last.role === 'assistant' && last.streaming) {
                    last.text += delta;
                    const knownTime = nativeTime ?? last.timestamp ?? recordedAt;
                    if (knownTime === last.timestamp) streamingText = last;
                    if (knownTime !== undefined) last.timestamp = knownTime;
                } else {
                    agentAppendMessage(state, { role: 'assistant', text: delta, streaming: true,
                        ...(timestamp !== undefined ? { timestamp } : {}) });
                }
                state._turnTextMessage = state.messages[state.messages.length - 1];
                const rows = (state._nativeTextRows ||= []);
                if (rows[rows.length - 1] !== state._turnTextMessage) rows.push(state._turnTextMessage);
            } else if (ame.type === 'thinking_delta') {
                // Thought boundaries must not move behind later text deltas.
                const textMessage = state.messages[state.messages.length - 1];
                if (textMessage?.streaming) {
                    if (textMessage.role === 'assistant') finishedText = textMessage;
                    delete textMessage.streaming;
                }
                if (!state.thinking) state.thinking = [];
                const delta = ame.delta || '';
                const last = state.thinking[state.thinking.length - 1];
                if (last && last.streaming) {
                    last.text += delta;
                    streamingThought = last;
                } else {
                    streamingThought = { text: delta, streaming: true };
                    state.thinking.push(streamingThought);
                    agentTimelineMessage(state, streamingThought, 'thinking');
                }
                const rows = (state._nativeThoughtRows ||= []);
                if (rows[rows.length - 1] !== streamingThought) rows.push(streamingThought);
            }
            break;
        }
        case 'tool_execution_start': {
            const toolName = event.toolName || '';
            const toolCallId = event.toolCallId || '';
            if (state.toolActivities.has(toolCallId)) break;
            finalizeAgentStreamingTurn(state);
            agentTimelineSync(state);
            state.toolActivities.set(toolCallId, {
                name: toolName,
                status: 'running',
                args: event.args,
                result: null,
                isError: false,
                turn: state._turnSeq || 0,
                duration_ms: null,
            });
            agentTimelineTool(state, toolCallId, state.toolActivities.get(toolCallId));
            state.status = 'busy';
            break;
        }
        case 'tool_execution_update': {
            const toolCallId = event.toolCallId || '';
            const activity = state.toolActivities.get(toolCallId);
            if (activity) {
                activity.update = event.update;
            }
            break;
        }
        case 'tool_execution_end': {
            const toolCallId = event.toolCallId || '';
            const activity = state.toolActivities.get(toolCallId);
            if (activity) {
                activity.status = event.isError ? 'error' : 'done';
                activity.result = event.result;
                activity.isError = event.isError;
                activity.duration_ms = agentDurationKnown(event.duration_ms) ? event.duration_ms : null;
            }
            break;
        }
        case 'auto_retry_start':
            state.status = 'retrying';
            break;
        case 'auto_retry_end': {
            if (event.success) {
                state.status = 'busy';
                agentClearRuntimeIssue(state);
            } else if (!state._aborted && !state.stopPending) {
                state.status = 'error';
                state._turnFailed = true;
                const detail = agentRuntimeEventDetail(event) || state.runtimeIssue?.detail || '';
                agentRecordRuntimeIssue(state, 'RetryFailed', detail);
                agentAppendMessage(state, { role: 'system', text: [tr('smart.agentRuntimeRetryFailed'), detail].filter(Boolean).join(' · ') });
            }
            break;
        }
        case 'process_exited': {
            const stopped = state.stopPending || state._aborted || event.exit_code === 0
                || event.result?.status === 'aborted' || event.result?.error_kind === 'stopped';
            if (!state._applyingReplay) {
                state.hostRunning = false;
                state.hostBusy = false;
                state.stopPending = false;
                state.stopStatusError = '';
                state.queuedInputs.clear();
                state.status = stopped ? 'stopped' : 'crashed';
            }
            state._turnFailed = !stopped;
            if (stopped) agentClearRuntimeIssue(state);
            else {
                const detail = agentRuntimeEventDetail(event) || state.runtimeIssue?.detail || '';
                agentRecordRuntimeIssue(state, 'Crash', detail, { exitCode: Number.isInteger(event.exit_code) ? event.exit_code : null });
                if (state._applyingReplay) agentAppendMessage(state, { role: 'system', text: [tr('smart.agentRuntimeCrash'), detail].filter(Boolean).join(' · ') });
            }
            finalizeAgentStreamingTurn(state);
            break;
        }
        case 'confirm': {
            if (typeof event.confirm_id !== 'string' || !event.confirm_id || state.resolvedConfirms.has(event.confirm_id)) break;
            const previous = state.pendingConfirms.get(event.confirm_id);
            if (!previous) {
                state.pendingConfirms.set(event.confirm_id, event);
                state.confirm = event;
                if (!state._applyingReplay && agentBatchSnapshot(event)) {
                    window.ffDialog?.announce?.(tr('smart.agentApprovalTitle'));
                }
            }
            state.status = 'waiting_confirm';
            if (event.tool === 'generate.retry') agentObserveBatchRetry(nodeId, state, event);
            if (!previous) {
                if (agentIsLayoutConfirmId(event.confirm_id)) agentOfferPendingLayoutConfirmModal(nodeId, state);
                else agentOpenConfirmModal(nodeId, state, event);
            }
            break;
        }
        case 'confirm_result': {
            if (!agentIsLayoutConfirmId(event.confirm_id)) break;
            const confirmation = state.pendingConfirms.get(event.confirm_id);
            // A command receipt is not proof of a canvas write or a terminal reason (#531).
            if (confirmation?.sending && (event.ok === true || event.code === 'CONFIRM_STALE')) {
                if (event.ok === true) confirmation.decisionIssue = 'smart.agentApprovalSubmitted';
                replayAgentEvents(nodeId, state);
            }
            break;
        }
        case 'confirm_resolved': {
            const scopedLayout = agentIsLayoutConfirmId(event.confirm_id);
            const confirmation = state.pendingConfirms.get(event.confirm_id);
            const expired = agentConfirmTimedOut(event, confirmation);
            // Terminal-only history pages can rebuild these outcomes, not their pending gates.
            if ((scopedLayout || expired) && state.resolvedConfirms.has(event.confirm_id)
                && (!state._applyingReplay || state.messages.some(row => (row.layoutConfirmId || row.expiredConfirmId) === event.confirm_id))) break;
            const batch = agentBatchSnapshot(confirmation);
            if (event.approved === true && (event.tool || confirmation?.tool) === 'generate.request_batch') {
                agentTrackBatchRecovery(nodeId, state, event, batch);
            }
            if ((event.tool || confirmation?.tool) === 'generate.retry') agentObserveBatchRetry(nodeId, state, event, confirmation);
            if (batch && event.reason !== 'replaced') state.batchDrafts.delete(batch.id);
            const wasPending = agentResolveConfirmation(state, event.confirm_id);
            // The terminal layout record carries its own label when the pending record is on an older page.
            if ((wasPending || scopedLayout || expired) && event.reason !== 'replaced') {
                agentAppendConfirmOutcome(state, confirmation || event, event, batch, expired);
            }
            agentOfferPendingConfirmModal(nodeId, state);
            break;
        }
        case 'batch_item_skipped':
        case 'batch_resumed':
        case 'batch_stopped':
            agentTrackBatchRecovery(nodeId, state, event, null, true);
            break;
        case 'response':
            break;
        case 'error': {
            if (event.code === 'PI_ABORT_TIMEOUT') {
                if (!state._applyingReplay) {
                    state.stopPending = false;
                    state.queuedInputs.clear();
                    state.stopStatusError = agentRuntimeEventDetail(event) || tr('smart.agentRuntimeStopUnverified');
                    if (event.runtime_stopped === true) {
                        state.hostRunning = false;
                        state.hostBusy = false;
                        state.status = 'idle';
                        agentClearRuntimeIssue(state);
                    } else {
                        state.status = 'crashed';
                        state.runtimeRevision++;
                    }
                }
                state._turnFailed = true;
                finalizeAgentStreamingTurn(state);
                agentCompletionBridge()?.complete(nodeId, state, event);
                if (event.runtime_stopped === true) state._nativeTurnAborted = false;
                break;
            }
            // Spawn failures arrive without assistant content and must remain visible and retryable (#280).
            const detail = agentRuntimeEventDetail(event);
            const level = event.level;
            const rawDetail = typeof event.raw_detail === 'string' ? event.raw_detail.trim().slice(0, 1200) : '';
            if (level === 'warning' || level === 'notice') {
                if (!state._applyingReplay) state.runtimeNotice = { level, detail, rawDetail };
                break;
            }
            const rejectedPrompt = event.code === 'PI_PROMPT_REJECTED';
            if (state.stopPending || (state._aborted && !rejectedPrompt)) break;
            const kind = !rejectedPrompt && state.hostRunning === false ? 'Start' : 'Error';
            if (rejectedPrompt) {
                if (!state._applyingReplay) agentSettlePiPromptRuntime(state, detail);
            } else {
                if (!state._applyingReplay) state.status = state.hostRunning === true ? 'error' : 'failed';
                agentRecordRuntimeIssue(state, kind, detail, rawDetail ? { rawDetail } : {});
            }
            state._turnFailed = true;
            finalizeAgentStreamingTurn(state);
            // #280: reconnect can resend the same failure. Deduplicate history independently of the live banner, including during replay.
            if (state.lastHistoryError?.kind !== kind || state.lastHistoryError?.detail !== detail) {
                state.lastHistoryError = { kind, detail };
                agentAppendMessage(state, {
                    role: 'system', text: [tr(`smart.agentRuntime${kind}`), detail].filter(Boolean).join(' · '),
                    ...(rawDetail ? { rawDetail } : {}),
                });
            }
            break;
        }
        default:
            break;
    }

    if (!state._applyingReplay && (streamingThought && scheduleAgentThinkingUpdate(nodeId, state, streamingThought, finishedText)
        || streamingText && updateAgentStreamingText(state, streamingText))) return;
    renderAgentNode(nodeId);
}

function sendAgentPrompt(nodeId, projectId, message, images = [], options = {}) {
    if (agentCanvasWriteLocked() || agentIsReadonly(getAgentTuiState(nodeId))) return;
    return sendAgentCommand(nodeId, projectId, 'prompt', {
        nodeRefsSubmission: agentNodeRefsPrepare(nodeId, 'prompt', message, images, options),
    });
}

// 原文件流式上传后，图片/视频/音频仍使用现有预处理。
function readAsDataURL(file){
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(reader.error || new Error('FileReader failed'));
        reader.readAsDataURL(file);
    });
}

async function convertAgentMediaAttachment(file) {
    const mime = (file.type || '').toLowerCase();
    const isAudio = mime.startsWith('audio/');
    const isVideo = mime.startsWith('video/');
    if (!isAudio && !isVideo) throw new Error('only video/audio supported');
    const fd = new FormData();
    fd.append('file', file);
    const url = isAudio ? '/api/chat-media/audio-card' : '/api/chat-media/video-contact-sheet';
    const resp = await fetch(url, { method: 'POST', body: fd });
    if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try { detail = (await resp.json()).detail || detail; } catch (e) { /* #348: 非 JSON 错误体，detail 回落 HTTP 状态码，随后 throw 由调用方提示 */ }
        throw new Error(detail);
    }
    return resp.json();
}

async function handleAgentAttachments(nodeId, projectId, files) {
    const state = getAgentTuiState(nodeId);
    if (agentIsReadonly(state)) return;
    if (!Array.isArray(state.pendingImages)) state.pendingImages = [];
    for (const file of files) {
        if (agentCanvasWriteLocked()) return;
        const name = file.name || 'attachment';
        try {
            const mime = (file.type || '').toLowerCase();
            state.attachWorking = name;
            renderAgentNode(nodeId);
            const url = `/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/attachments`;
            const response = await fetch(url, { method: 'POST', headers: {
                'Content-Type': file.type || 'application/octet-stream', 'X-Attachment-Name': encodeURIComponent(name),
            }, body: file });
            if (!response.ok) {
                const body = await response.json();
                if (response.status === 413 && body.detail && body.detail.max_bytes !== undefined) {
                    agentAppendMessage(state, { role: 'system', text: tr('smart.agentAttachTooBig')
                        .replace('{name}', name).replace('{size}', String(file.size)).replace('{max}', String(body.detail.max_bytes)) });
                    continue;
                }
                throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
            }
            const uploaded = await response.json();
            if (agentCanvasWriteLocked()) return;
            if (mime.startsWith('image/')) {
                const dataUrl = await readAsDataURL(file);
                if (agentCanvasWriteLocked()) return;
                state.pendingImages.push({ dataUrl, name, caption: '', attachmentId: uploaded.id });
            } else if (mime.startsWith('video/')) {
                const body = await convertAgentMediaAttachment(file);
                const ts = body.frames_at_s || [];
                const range = ts.length ? `${ts[0]}s–${ts[ts.length - 1]}s` : '';
                state.pendingImages.push({ dataUrl: body.data_url, name, attachmentId: uploaded.id,
                    caption: tr('smart.agentAttachVideoReady')
                        .replace('{name}', name).replace('{frames}', String(ts.length)).replace('{range}', range) });
            } else if (mime.startsWith('audio/')) {
                const body = await convertAgentMediaAttachment(file);
                state.pendingImages.push({ dataUrl: body.data_url, name, attachmentId: uploaded.id,
                    caption: tr('smart.agentAttachAudioReady').replace('{name}', name) });
            } else {
                state.pendingImages.push({ name, attachmentId: uploaded.id });
            }
        } catch (e) {
            console.error('Failed to prepare attachment:', name, e);
            agentAppendMessage(state, { role: 'system',
                text: tr('smart.agentAttachFailed').replace('{name}', name).replace('{err}', String(e.message || e)) });
        } finally {
            if (state.attachWorking === name) state.attachWorking = ''; // #317：无论成败清除进度
        }
    }
    renderAgentNode(nodeId);
}

function sendAgentCommand(nodeId, projectId, command, options = {}) {
    if (agentCanvasWriteLocked() || agentIsReadonly(getAgentTuiState(nodeId))) return;
    if (options.nodeRefsSubmission) return agentNodeRefsTransport(nodeId, projectId, options.nodeRefsSubmission);
    const state = getAgentTuiState(nodeId);
    const { body, wsPayload, optimistic, onSuccess, onFailure } = options;
    const url = `/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/${command}`;
    // WebSocket not connected, use HTTP API
    if (!state.socket || state.socket.readyState !== WebSocket.OPEN) {
        const fetchOpts = { method: 'POST', headers: { 'Content-Type': 'application/json' } };
        if (body !== undefined) fetchOpts.body = JSON.stringify(body);
        // #221：这里不能直接 return（不跑本地状态的话，WS 断开时 abort 后按钮永远
        // 停在「运行中」），但也不能 fire-and-forget 地当成功——issue 备注原文
        // 「别修成『失败也显示已停止』」。拆三段：optimistic 同步复位本地状态（它代的是
        // 用户意图，与走哪条通道无关），请求真送达才写成功文案，没送达写警告。
        if (optimistic) optimistic(state);
        renderAgentNode(nodeId);
        fetch(url, fetchOpts).then(async response => {
            if (!response.ok) {
                // #348: HTTP 错误以前被当成功（.then 不检查 res.ok）→ 按钮假成功。拆出原因交给 onFailure。
                let detail = `HTTP ${response.status}`;
                try { detail = String((await response.json()).detail || detail); } catch (_e) { /* #348: 非 JSON 错误体，detail 保留 HTTP 状态码 */ }
                const error = new Error(`agent ${command}: ${detail}`);
                console.error(`Failed to send agent ${command}:`, error);
                if (onFailure) onFailure(state, error);
                renderAgentNode(nodeId);
                return;
            }
            if (onSuccess) onSuccess(state);
            renderAgentNode(nodeId);
        }).catch(e => {
            console.error(`Failed to send agent ${command}:`, e);
            if (onFailure) onFailure(state, e);
            renderAgentNode(nodeId);
        });
        return;
    }
    try {
        state.socket.send(JSON.stringify(wsPayload));
    } catch (error) {
        console.error(`Failed to send agent ${command}:`, error);
        if (onFailure) onFailure(state, error);
        renderAgentNode(nodeId);
        return;
    }
    if (optimistic) optimistic(state);
    if (onSuccess) onSuccess(state);
    renderAgentNode(nodeId);
}

function sendAgentSteer(nodeId, projectId, message, attachments = []) {
    if (agentCanvasWriteLocked() || agentIsReadonly(getAgentTuiState(nodeId))) return;
    return sendAgentCommand(nodeId, projectId, 'steer', {
        nodeRefsSubmission: agentNodeRefsPrepare(nodeId, 'steer', message, attachments),
    });
}

function sendAgentFollowUp(nodeId, projectId, message, attachments = [], options = {}) {
    if (agentCanvasWriteLocked() || agentIsReadonly(getAgentTuiState(nodeId))) return;
    return sendAgentCommand(nodeId, projectId, 'follow_up', {
        nodeRefsSubmission: agentNodeRefsPrepare(nodeId, 'follow_up', message, attachments, options),
    });
}

async function pollAgentStopStatus(nodeId, projectId, state, epoch) {
    if (agentTuiState.get(nodeId) !== state || state.viewEpoch !== epoch || !state.stopPending || state.closing) return;
    try {
        const data = await agentFetchRuntimeStatus(projectId, nodeId, state.activeHost);
        if (agentTuiState.get(nodeId) !== state || state.viewEpoch !== epoch || state.closing || !state.stopPending) return;
        const idle = ['idle', 'running'].includes(data.status) && (data.is_busy === false
            || (data.is_busy === undefined && !state.queuedInputs.size && !state.confirm && state.status !== 'retrying'));
        const exited = ['stopped', 'crashed', 'aborted'].includes(data.status)
            && data.is_running !== true && data.is_busy !== true;
        const stopFailed = Boolean(agentRuntimeDetail(data.stop_error));
        state.stopPending = !idle && !exited && !stopFailed;
        state.stopStatusError = '';
        agentObserveRuntimeStatus(state, data);
        if (!stopFailed && (idle || exited)) {
            state.queuedInputs.clear();
            state.status = 'stopped';
            agentClearRuntimeIssue(state);
        } else if (state.stopPending) state.stopStatusTimer = setTimeout(() => pollAgentStopStatus(nodeId, projectId, state, epoch), 750);
    } catch (error) {
        if (agentTuiState.get(nodeId) !== state || state.viewEpoch !== epoch || state.closing || !state.stopPending) return;
        state.stopStatusError = `${tr('smart.agentRuntimeStopUnverified')} · ${agentRuntimeDetail(error.message)}`;
    }
    renderAgentNode(nodeId);
}
function sendAgentAbort(nodeId, projectId) {
    sendAgentCommand(nodeId, projectId, 'abort', {
        wsPayload: { type: 'abort' },
        // Receipt confirms delivery only. Parameter changes wait for terminal host feedback.
        optimistic: (state) => { state.stopPending = true; state.status = 'stopping'; state._aborted = true; },
        onSuccess: (state) => {
            agentAppendMessage(state, { role: 'system', text: '⏹ 停止请求已发送，等待宿主结束' });
            pollAgentStopStatus(nodeId, projectId, state, state.viewEpoch);
        },
        onFailure: (state) => agentAppendMessage(state, { role: 'system', text: '⚠️ 停止请求未送达，agent 可能仍在生成' }),
    });
}

// #392：四个人工设置共享节点级顺序，跨设置的旧完成也不能重建新 UI/清新会话。
// token 只属于当前 TUI 生命周期；cleanup 后同 id 的新条目不继承在途响应。
function agentSettingsHistoryFingerprint(state) {
    // #413: read-only completion refreshes must not keep an old branch alive; new rows/turn identities and host activity still forbid a reset.
    const messages = state.messages.map(message => message.completion
        ? {...message, completion: {turnId: message.completion.turnId}} : message);
    return JSON.stringify([messages, [...state.toolActivities], state.thinking || [],
        state._turnSeq || 0, state.lastSeq || 0, state._replayBuffer || []]);
}

function beginAgentSettingsRequest(nodeId, resetHistory = false) {
    const state = getAgentTuiState(nodeId);
    if (state.settingsPending) state.settingsPending = false;
    state.settingsRequestSeq = (state.settingsRequestSeq || 0) + 1;
    return {
        state, seq: state.settingsRequestSeq, viewEpoch: state.viewEpoch,
        hadNode: canvasState.nodes.some(n => n.id === nodeId),
        beforeNode: JSON.parse(JSON.stringify(canvasState.nodes.find(n => n.id === nodeId) || null)),
        history: resetHistory ? agentSettingsHistoryFingerprint(state) : null,
    };
}

function resetAgentSettingsHistory(request) {
    const state = request.state;
    // 回包前有新消息、工具、D2 思考/轮次或缓冲事件时保留新活动。
    if (request.viewEpoch !== state.viewEpoch || request.history !== agentSettingsHistoryFingerprint(state)) return;
    state.messages = [];
    state.lastHistoryError = null;
    state.toolActivities.clear();
    agentStopBatchRecovery(state);
    state.batchRecovery.clear();
    state.retryResolutions.clear();
    // #408: a confirmed branch boundary also invalidates display and replay state.
    resetAgentTimeline(state);
    state.lastSeq = 0;
    delete state._piPromptRuntimeSeq;
    state._replayBuffer = [];
    state._replayInFlight = false;
    state.historyLoaded = false;
    state.historyCursor = null;
    state.historyHasMore = false;
    state.historyPruned = false;
    state._nativeTextRows = state._nativeThoughtRows = null;
    state.historyLoadingOlder = false;
    state.historyBlocked = false;
    state.historyRetry = '';
    state.eventsError = '';
}

function isCurrentAgentSettingsRequest(nodeId, request) {
    return agentTuiState.get(nodeId) === request.state && !request.state.closing
        && request.state.settingsRequestSeq === request.seq
        && (!request.hadNode || canvasState.nodes.some(n => n.id === nodeId));
}

function receiveAgentSettingsResponse(nodeId, request, data, fields = []) {
    if (!isCurrentAgentSettingsRequest(nodeId, request) || !data.canvas
        || typeof canvasCore.receiveAgentSettingsCanvas !== 'function') return false;
    return canvasCore.receiveAgentSettingsCanvas(data.canvas, request.beforeNode ? {
        before: request.beforeNode, fields, addedBranchId: data.branch?.id,
    } : null) === true && isCurrentAgentSettingsRequest(nodeId, request);
}

async function setAgentModel(nodeId, projectId, model) {
    if (agentCanvasWriteLocked()) return;
    const request = beginAgentSettingsRequest(nodeId);
    // #392：设置值只由权威画布接收器采用；不能让并行 autosave 保存未确认的值。
    renderAgentNode(nodeId);
    try {
        const response = await fetch(`/api/projects/${encodeURI(projectId)}/agent-nodes/${encodeURI(nodeId)}/model`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model: model, user_edit: true }),
        });
        if (!response.ok) {
            let detail = `HTTP ${response.status}`;
            try { detail = String((await response.json()).detail || detail); } catch (_e) { /* #348: 非 JSON 错误体，detail 保留 HTTP 状态码 */ }
            throw new Error(detail);
        }
        const data = await response.json();
        if (!isCurrentAgentSettingsRequest(nodeId, request)) return;
        if (data.persisted === false) {
            // #285：纯会话成功是运行态事实，不是假造的节点/归属；画布存在时仍走统一接收。
            if (data.canvas) receiveAgentSettingsResponse(nodeId, request, data);
            if (!isCurrentAgentSettingsRequest(nodeId, request) || typeof data.model !== 'string') return;
            request.state.model = data.model;
            request.state.sessionModel = data.model;
        } else {
            if (!receiveAgentSettingsResponse(nodeId, request, data, ['model'])) return;
            delete request.state.sessionModel;
        }
        renderAgentNode(nodeId);
    } catch (e) {
        if (!isCurrentAgentSettingsRequest(nodeId, request)) return;
        console.error('Failed to set agent model:', e);
        window.ffToast?.error?.(`Agent 模型切换失败：${e?.message || e}`);
    }
}

async function setAgentAutonomy(nodeId, projectId, autonomy) {
    if (agentCanvasWriteLocked()) return;
    const request = beginAgentSettingsRequest(nodeId);
    renderAgentNode(nodeId);
    try {
        const response = await fetch(`/api/projects/${encodeURI(projectId)}/agent-nodes/${encodeURI(nodeId)}/autonomy`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ autonomy: autonomy, user_edit: true }),
        });
        if (!response.ok) {
            let detail = `HTTP ${response.status}`;
            try { detail = String((await response.json()).detail || detail); } catch (_e) { /* #348: 非 JSON 错误体，detail 保留 HTTP 状态码 */ }
            throw new Error(detail);
        }
        const data = await response.json();
        if (!receiveAgentSettingsResponse(nodeId, request, data, ['autonomy'])) return;
        renderAgentNode(nodeId);
    } catch (e) {
        if (!isCurrentAgentSettingsRequest(nodeId, request)) return;
        console.error('Failed to set agent autonomy:', e);
        window.ffToast?.error?.(`Agent 自主级别切换失败：${e?.message || e}`);
    }
}

async function forkAgentSession(nodeId, projectId, entryId, name) {
    if (agentCanvasWriteLocked()) return;
    const request = beginAgentSettingsRequest(nodeId, true);
    try {
        const response = await fetch(`/api/projects/${encodeURI(projectId)}/agent-nodes/${encodeURI(nodeId)}/fork`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ entry_id: entryId, name: name, user_edit: true }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
        if (!receiveAgentSettingsResponse(nodeId, request, data, ['branches', 'current_branch'])) {
            if (isCurrentAgentSettingsRequest(nodeId, request)) throw new Error('未收到可应用的分叉结果');
            return;
        }
        resetAgentSettingsHistory(request);
        renderAgentNode(nodeId);
    } catch (e) {
        if (!isCurrentAgentSettingsRequest(nodeId, request)) return;
        console.error('Failed to fork agent session:', e);
        // #348: 用户触发的 fork 失败——选择器已关，不提示用户会以为成功。
        window.ffToast.error(`分叉失败：${String(e)}`);
    }
}

async function switchAgentBranch(nodeId, projectId, branchId) {
    if (agentCanvasWriteLocked()) return;
    const request = beginAgentSettingsRequest(nodeId, true);
    try {
        const response = await fetch(`/api/projects/${encodeURI(projectId)}/agent-nodes/${encodeURI(nodeId)}/switch-branch`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ branch_id: branchId, user_edit: true }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
        if (!receiveAgentSettingsResponse(nodeId, request, data, ['current_branch'])) {
            if (isCurrentAgentSettingsRequest(nodeId, request)) throw new Error('未收到可应用的分支设置');
            return;
        }
        if (request.beforeNode && branchId === request.beforeNode.current_branch) return;
        resetAgentSettingsHistory(request);
        renderAgentNode(nodeId);
    } catch (e) {
        if (!isCurrentAgentSettingsRequest(nodeId, request)) return;
        console.error('Failed to switch agent branch:', e);
        // #348: 用户触发的分支切换失败——不提示用户会以为已切换。
        window.ffToast.error(`切换分支失败：${String(e)}`);
    }
}

// The HTTP canvas receiver does not rebuild an existing docked element. Both
// ordinary settings and settings undo must adopt runtime evidence and refresh it.
function applyAgentHostSettingsAuthority(nodeId, data) {
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if (!node) throw new Error('权威设置对应的 Agent 节点已不存在');
    const state = getAgentTuiState(nodeId);
    agentSyncHostView(node, state);
    delete state.sessionModel;
    const activeView = agentIsReadonly(state) ? state.hostViews.get(state.activeHost) : state;
    if (data.effort_state) activeView.effortState = data.effort_state;
    renderAgentNode(nodeId);
}

// #421/#424: one atomic settings request, one authoritative canvas adoption.
async function setAgentHostSettings(nodeId, projectId, setting) {
    if (agentCanvasWriteLocked()) return;
    const state = getAgentTuiState(nodeId);
    if (agentParametersLocked(state)) return false;
    const request = beginAgentSettingsRequest(nodeId);
    state.settingsPending = true;
    state.settingsError = '';
    renderAgentNode(nodeId);
    try {
        const result = await fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/settings`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ host: setting.host, model: setting.model, effort: setting.effort, user_edit: true }),
        }).then(async response => {
            const data = await response.json();
            if (!response.ok) throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
            if (!data || typeof data !== 'object') throw new Error('宿主设置响应无效');
            return { data };
        }).catch(error => {
            if (isCurrentAgentSettingsRequest(nodeId, request)) {
                state.settingsError = `Agent 参数设置失败：${error.message || error}`;
                window.ffToast.error(state.settingsError);
            }
            return { error };
        });
        if (result.error || !isCurrentAgentSettingsRequest(nodeId, request)) return false;
        const data = result.data;
        if (!receiveAgentSettingsResponse(nodeId, request, data, ['agentCli', 'agentHostSettings', 'model'])) {
            if (!isCurrentAgentSettingsRequest(nodeId, request)) return false;
            state.settingsError = '权威画布未接受设置，请刷新后重试';
            window.ffToast.error(state.settingsError);
            return false;
        }
        applyAgentHostSettingsAuthority(nodeId, data);
        return true;
    } finally {
        if (isCurrentAgentSettingsRequest(nodeId, request)) {
            state.settingsPending = false;
            renderAgentNode(nodeId);
        }
    }
}
async function agentSelectHost(nodeId, projectId, host) {
    const state = getAgentTuiState(nodeId);
    if (host === state.activeHost || agentParametersLocked(state)) return;
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if (!node) return;
    const sourceHost = state.activeHost;
    const sourceSeq = state.settingsRequestSeq;
    const binding = node.agentHostSessions && node.agentHostSessions[host];
    const known = Boolean(binding && (binding.extSessionId || binding.branches?.length));
    state.hostConfirmPending = true;
    renderAgentNode(nodeId);
    const ok = await window.ffDialog.ask({
        title: known ? `切回 ${host === 'pi' ? 'Pi' : 'Codex'} 会话？` : `为 ${host === 'pi' ? 'Pi' : 'Codex'} 新开独立会话？`,
        message: known ? '恢复此宿主保存的原生会话与节点参数，可继续对话。另一宿主的会话保留。'
            : '每个宿主各保留一条独立会话；历史、原生 ID 和上下文不会跨宿主复用。旧宿主会话保留，可只读查看或切回继续。',
        confirmText: known ? '恢复会话' : '确认新开', cancelText: '取消',
    });
    if (agentTuiState.get(nodeId) !== state || state.closing) return;
    state.hostConfirmPending = false;
    renderAgentNode(nodeId);
    if (!ok || agentParametersLocked(state)) return;
    const live = canvasState.nodes.find(n => n.id === nodeId);
    if (!live || agentNodeHost(live) !== sourceHost || state.settingsRequestSeq !== sourceSeq) return;
    return setAgentHostSettings(nodeId, projectId, { host, ...agentHostSetting(live, host) });
}
function closeAgentModelPicker(state) {
    const picker = state.modelPicker;
    if (!picker) return;
    state.modelPicker = null;
    document.removeEventListener('pointerdown', picker.outside, true);
    document.removeEventListener('keydown', picker.keydown, true);
    window.removeEventListener('resize', picker.reposition);
    picker.menu.remove();
}
function agentCapabilitiesValid(data, host) {
    return data && data.host === host && ['available', 'unavailable'].includes(data.status)
        && Array.isArray(data.models) && data.models.every(m => m && typeof m.id === 'string' && typeof m.name === 'string')
        && data.defaults && (data.defaults.model === null || typeof data.defaults.model === 'string')
        && (data.defaults.effort === null || typeof data.defaults.effort === 'string')
        && data.selection && typeof data.selection.model === 'string' && Array.isArray(data.selection.efforts)
        && data.selection.efforts.every(e => typeof e === 'string')
        && (typeof data.selection.source === 'string' || (data.selection.source && typeof data.selection.source === 'object'
            && Object.values(data.selection.source).every(value => typeof value === 'string')));
}
async function loadAgentPickerCapabilities(nodeId, projectId, picker) {
    const state = getAgentTuiState(nodeId), seq = ++picker.seq;
    picker.loading = true;
    picker.error = '';
    renderAgentModelPicker(nodeId, projectId, picker);
    try {
        const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/capabilities?host=${encodeURIComponent(picker.host)}&model=${encodeURIComponent(picker.model)}`, { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
        if (!agentCapabilitiesValid(data, picker.host) || (data.status === 'available' && picker.model && data.selection.model !== picker.model)) throw new Error('宿主能力响应无效');
        if (state.modelPicker !== picker || seq !== picker.seq || state.closing) return;
        picker.capabilities = data;
        if (data.status !== 'available') picker.error = data.error?.message || '宿主能力不可用，不能确认模型或思考档位';
    } catch (error) {
        if (state.modelPicker !== picker || seq !== picker.seq || state.closing) return;
        picker.capabilities = null;
        picker.error = `读取宿主能力失败：${error.message || error}`;
    } finally {
        if (state.modelPicker === picker && seq === picker.seq && !state.closing) {
            picker.loading = false;
            renderAgentModelPicker(nodeId, projectId, picker);
        }
    }
}
function positionAgentModelPicker(picker) {
    const rect = picker.anchor?.getBoundingClientRect();
    const inset = 8, gap = 4;
    const width = Math.max(0, Math.min(220, window.innerWidth - inset * 2));
    const height = window.innerHeight;
    const above = Math.max(0, Math.min(height, rect?.top ?? height) - gap - inset);
    const below = Math.max(0, height - Math.max(0, rect?.bottom ?? 0) - gap - inset);
    const openAbove = above >= Math.min(320, height * .7) || above >= below;
    const style = picker.menu.style;
    style.left = `${Math.max(inset, Math.min(rect?.left ?? inset, window.innerWidth - width - inset))}px`;
    style.top = openAbove ? 'auto' : `${Math.max(inset, Math.min(height - inset, (rect?.bottom ?? 0) + gap))}px`;
    style.bottom = openAbove ? `${Math.max(inset, Math.min(height - inset, height - (rect?.top ?? height) + gap))}px` : 'auto';
    style.maxHeight = `min(320px, 70vh, ${openAbove ? above : below}px)`;
}
function agentModelCatalogStatus(cap, id) {
    return cap?.models.find(row => row.id === (id || cap.defaults.model));
}
function agentModelStatusText(option) {
    if (option.availability === 'available') return tr('smart.agentModelCatalogAvailable');
    if (option.availability === 'unlisted') return tr('smart.agentModelCatalogUnlisted');
    return tr('smart.agentModelCatalogUnverified');
}
function renderAgentModelPicker(nodeId, projectId, picker) {
    const cap = picker.capabilities;
    const inherited = agentModelCatalogStatus(cap, '');
    const models = [{ id: '', name: '跟随宿主', availability: inherited?.availability }, ...(cap?.models || [])];
    if (picker.model && !models.some(m => m.id === picker.model)) models.push({ id: picker.model, name: picker.model });
    const options = picker.kind === 'model' ? models : [{ id: '', name: '跟随宿主' },
        ...(cap?.selection.efforts || []).filter(e => e && e.toLowerCase() !== 'ultra').map(e => ({ id: e, name: e }))];
    const selected = picker.kind === 'model' ? picker.model : (picker.effort || '');
    const content = picker.loading ? `<div role="status">${escapeHtml(tr('smart.agentModelCatalogLoading'))}</div>`
        : picker.error ? `<div role="alert">${escapeHtml(picker.error)} <button type="button" data-agent-picker-retry>重试</button></div>`
        : options.map((option, i) => {
            const provider = typeof option.provider_name === 'string' ? ` · ${escapeHtml(option.provider_name)}` : '';
            const description = option.availability ? `<small>${escapeHtml(agentModelStatusText(option))}</small>` : '';
            const mark = option.id === selected ? '<span aria-hidden="true">✓</span>' : '';
            return `<button type="button" role="menuitemradio" aria-checked="${option.id === selected}" data-agent-picker-option="${i}"><span class="agent-tui-picker-label"><span>${escapeHtml(option.name)}${provider}</span>${mark}</span>${description}</button>`;
        }).join('');
    const version = cap?.outdated_cli_version;
    const note = !picker.loading && picker.host === 'codex' && picker.kind === 'model'
        && typeof version === 'string' && /^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$/.test(version)
        ? `<div role="note" class="agent-tui-model-picker-note">${escapeHtml(tr('smart.agentCodexCliOutdated').replace('{version}', version))}</div>` : '';
    picker.menu.setAttribute('aria-busy', String(Boolean(picker.loading)));
    picker.menu.innerHTML = content + note;
    positionAgentModelPicker(picker);
    picker.menu.querySelector('[data-agent-picker-retry]')?.addEventListener('click', () => loadAgentPickerCapabilities(nodeId, projectId, picker));
    picker.menu.querySelectorAll('[data-agent-picker-option]').forEach(button => button.addEventListener('click', () => {
        applyAgentModelPicker(nodeId, projectId, picker, options[Number(button.getAttribute('data-agent-picker-option'))].id);
    }));
    if (document.activeElement === picker.menu) picker.menu.querySelector('[aria-checked="true"]:not(:disabled)')?.focus({preventScroll:true});
}
function agentFloorEffort(current, supported) {
    const order = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh'];
    const index = order.indexOf(current.toLowerCase());
    if (index < 0) return supported[0];
    let floor, lowest;
    for (const value of supported) {
        const rank = order.indexOf(value.toLowerCase());
        if (rank < 0) continue;
        if (!lowest || rank < lowest.rank) lowest = { value, rank };
        if (rank <= index && (!floor || rank > floor.rank)) floor = { value, rank };
    }
    return floor?.value ?? lowest?.value ?? supported[0];
}
async function applyAgentModelPicker(nodeId, projectId, picker, value) {
    const state = getAgentTuiState(nodeId);
    if (state.modelPicker !== picker || picker.loading || picker.error || agentIsReadonly(state) || agentParametersLocked(state)) return;
    const selectionSeq = ++state.modelPickerSeq;
    closeAgentModelPicker(state);
    let model = picker.kind === 'model' ? value : picker.model;
    let effort = picker.kind === 'effort' ? (value || null) : picker.effort;
    if (model === picker.model && effort === picker.effort) return;
    if (picker.kind === 'model' && effort !== null) {
        const seq = state.settingsRequestSeq, epoch = state.viewEpoch;
        try {
            const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/capabilities?host=${encodeURIComponent(picker.host)}&model=${encodeURIComponent(model)}`, { cache: 'no-store' });
            const cap = await response.json();
            if (!response.ok || !agentCapabilitiesValid(cap, picker.host) || cap.status !== 'available' || (model && cap.selection.model !== model)) throw new Error('宿主能力不可用');
            const live = canvasState.nodes.find(n => n.id === nodeId);
            if (agentTuiState.get(nodeId) !== state || state.closing || state.viewEpoch !== epoch || state.settingsRequestSeq !== seq
                || state.modelPickerSeq !== selectionSeq || !live || agentNodeHost(live) !== picker.host
                || JSON.stringify(agentHostSetting(live, picker.host)) !== JSON.stringify({ model: picker.model, effort: picker.effort })) return;
            const efforts = cap.selection.efforts.filter(e => e && e.toLowerCase() !== 'ultra');
            if (!efforts.includes(effort)) {
                if (!efforts.length) throw new Error('新模型没有可用的思考档位');
                effort = agentFloorEffort(effort, efforts);
            }
        } catch (error) {
            if (agentTuiState.get(nodeId) === state && !state.closing && state.viewEpoch === epoch && state.settingsRequestSeq === seq
                && state.modelPickerSeq === selectionSeq) {
                state.modelPicker = picker;
                picker.error = `读取宿主能力失败：${error.message || error}`;
                document.body.appendChild(picker.menu);
                document.addEventListener('pointerdown', picker.outside, true);
                document.addEventListener('keydown', picker.keydown, true);
                window.addEventListener('resize', picker.reposition);
                renderAgentModelPicker(nodeId, projectId, picker);
                picker.menu.focus({preventScroll:true});
            }
            return;
        }
    }
    const changedEffort = effort !== picker.effort;
    if (await setAgentHostSettings(nodeId, projectId, { host: picker.host, model, effort }) && changedEffort && picker.kind === 'model') {
        state.effortNotice = `已改为 ${effort}`;
        renderAgentNode(nodeId);
        clearTimeout(state.effortNoticeTimer);
        state.effortNoticeTimer = setTimeout(() => { state.effortNotice = ''; renderAgentNode(nodeId); }, 3000);
    }
}
function openAgentModelPicker(nodeId, projectId, kind = 'model', anchor = null) {
    const state = getAgentTuiState(nodeId);
    if (agentIsReadonly(state) || agentParametersLocked(state)) return;
    if (state.modelPicker) closeAgentModelPicker(state);
    state.modelPickerSeq = (state.modelPickerSeq || 0) + 1;
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if (!node) return;
    const setting = agentHostSetting(node, state.viewHost), menu = document.createElement('div');
    menu.className = 'agent-tui-model-picker';
    menu.setAttribute('role', 'menu');
    menu.tabIndex = -1;
    anchor = anchor || Array.from(document.querySelectorAll('[data-agent-model-picker]')).find(el => el.getAttribute('data-agent-model-picker') === nodeId);
    const picker = { projectId, host: state.viewHost, model: setting.model, effort: setting.effort, kind, menu, anchor, seq: 0, capabilities: null };
    picker.reposition = () => positionAgentModelPicker(picker);
    picker.outside = event => { if (!menu.contains(event.target) && !anchor?.contains(event.target)) closeAgentModelPicker(state); };
    picker.keydown = event => {
        if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeAgentModelPicker(state); anchor?.focus({preventScroll:true}); return; }
        if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229
            && menu.contains(document.activeElement) && document.activeElement !== menu) {
            event.preventDefault(); event.stopPropagation(); document.activeElement.click(); return;
        }
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
        const items = Array.from(menu.querySelectorAll('button')).filter(button => !button.hasAttribute('disabled'));
        if (!items.length) return;
        event.preventDefault(); event.stopPropagation();
        const index = items.indexOf(document.activeElement);
        const next = index < 0 ? (event.key === 'ArrowDown' ? 0 : items.length - 1)
            : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next].focus({preventScroll:true});
    };
    state.modelPicker = picker;
    document.body.appendChild(menu);
    document.addEventListener('pointerdown', picker.outside, true);
    document.addEventListener('keydown', picker.keydown, true);
    window.addEventListener('resize', picker.reposition);
    menu.focus({preventScroll:true});
    return loadAgentPickerCapabilities(nodeId, projectId, picker);
}

// #317：fork 选择器从两次 prompt() 换为画布自有 <dialog>（与 project-list.js showModal 同一体系）
function agentForkPickerDialog(messages, context) {
    return new Promise(resolve => {
        const dlg = document.createElement('dialog');
        dlg.className = 'agent-fork-dialog';
        const items = messages.map((m, i) => {
            const text = m.text.replace(/\s+/g, ' ');
            const radio = context ? 'required' : (i === messages.length - 1 ? 'checked' : '');
            const title = context ? ` title="${escapeAttr(text)}"` : '';
            return `<label><input type="radio" name="forkidx" value="${i}" ${radio}><span class="agent-fork-idx">${i + 1}.</span><span${title}>${escapeHtml(text.slice(0, 120))}</span></label>`;
        }).join('');
        const defaultName = context ? '' : escapeAttr(messages[messages.length - 1].text.replace(/\s+/g, ' ').slice(0, 30));
        const excerpt = text => escapeHtml(text.replace(/\s+/g, ' ').trim().slice(0, 120));
        const contextHtml = context ? `<p>萤火回复：${excerpt(context.reply.text)}<br>画布中的下一条用户消息：${excerpt(context.nextUser.text)}</p>
            <p>Pi 只能在选中的用户消息之前分叉，不能直接选择助手回复。要保留这条回复，请在 Pi 列表中确认并选择它之后的用户消息；无法确认时请取消。</p>` : '';
        dlg.innerHTML = `<h3>${context ? '在 Pi 中选择分叉点' : '从哪轮分叉？'}</h3>
            ${contextHtml}
            <form method="dialog">
                <div class="agent-fork-list">${items}</div>
                <input class="agent-fork-name" name="branchname" placeholder="分支名称（留空自动）" value="${defaultName}">
                <div class="agent-fork-actions">
                    <button value="cancel" formnovalidate>取消</button>
                    <button value="ok" class="primary">分叉</button>
                </div>
            </form>`;
        dlg.addEventListener('close', () => {
            const checked = dlg.querySelector('input[name="forkidx"]:checked');
            const pick = dlg.returnValue === 'ok' && checked ? {
                index: Number(checked.value), name: dlg.querySelector('input[name="branchname"]').value.trim(),
            } : null;
            dlg.remove();
            resolve(pick);
        });
        document.body.appendChild(dlg);
        try { dlg.showModal(); }
        catch (error) { dlg.remove(); throw error; }
    });
}

async function showForkPicker(nodeId, projectId, context) {
    const state = getAgentTuiState(nodeId);
    const initiallyDisabled = agentSessionForkDisabled(state);
    if (initiallyDisabled) { window.ffToast.error(`无法分叉：${initiallyDisabled}`); return; }
    const request = beginAgentSettingsRequest(nodeId);
    const stillEligible = () => {
        const state = request.state;
        let reason = state.viewEpoch !== request.viewEpoch ? '会话已切换' : agentSessionForkDisabled(state);
        if (!reason && context) reason = agentMessageForkDisabled(state, context.reply, agentMessageForkAnchors(state.messages).get(context.reply) === context.nextUser);
        if (reason) window.ffToast.error(`无法分叉：${reason}`);
        return !reason;
    };
    try {
        const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/fork-messages`);
        const data = await response.json();
        if (!isCurrentAgentSettingsRequest(nodeId, request) || !stillEligible()) return;
        if (!response.ok) throw new Error(agentNodeRefsError(data, `HTTP ${response.status}`));
        const messages = data.messages;
        if (!Array.isArray(messages) || messages.some(m => !m || typeof m.entryId !== 'string' || !m.entryId || typeof m.text !== 'string')) {
            throw new Error('Pi 分叉点响应无效');
        }
        if (!messages.length) {
            window.ffToast.error('Pi 没有可选的用户消息分叉点');
            return;
        }
        const picked = await agentForkPickerDialog(messages, context);
        if (!picked || !isCurrentAgentSettingsRequest(nodeId, request) || !stillEligible()) return;
        const message = messages[picked.index];
        if (!message) throw new Error('所选分叉点无效');
        await forkAgentSession(nodeId, projectId, message.entryId, picked.name);
    } catch (e) {
        if (!isCurrentAgentSettingsRequest(nodeId, request)) return;
        console.error('Failed to show fork picker:', e);
        window.ffToast.error(`打开分叉选择器失败：${String(e)}`);
    }
}

// #325 票 G：外部 CLI 接管。命令文本由服务端 snippet 端点生成（端口/基址取运行时值，
// #279 同源要求），前端只拉取+展示+复制，不自行拼接 URL。
async function fetchAgentCliSnippet(nodeId, projectId) {
    try {
        const response = await fetch(`/api/projects/${encodeURI(projectId)}/agent-nodes/external-cli-snippet?node=${encodeURIComponent(nodeId)}`);
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return await response.json();
    } catch (e) {
        console.error('Failed to get CLI snippet:', e);
        return null;
    }
}

function agentCliSnippetDialogHtml(data) {
    const rows = [
        ['codex', 'Codex CLI', data.codex_cmd],
        ['claude', 'Claude Code', data.claude_cmd],
    ].map(([key, label, cmd]) => `
        <div class="agent-cli-row">
            <div class="agent-cli-label">${escapeHtml(label)}</div>
            <textarea class="agent-cli-cmd agent-cli-${key}-cmd" readonly rows="2" spellcheck="false">${escapeHtml(String(cmd || ''))}</textarea>
            <button type="button" class="agent-tui-btn" data-agent-cli-copy="${key}">复制</button>
        </div>`).join('');
    return `<h3>由外部 CLI 接管本节点</h3>
        <div class="agent-cli-note">外部 CLI 经 MCP 连到本节点（与画布内 Agent 共享同一节点会话归属）。粘贴到终端执行：</div>
        ${rows}
        <form method="dialog" class="agent-fork-actions"><button value="close" class="primary">关闭</button></form>`;
}

async function showAgentCliTakeover(nodeId, projectId) {
    const data = await fetchAgentCliSnippet(nodeId, projectId);
    if (!data) return;
    const dlg = document.createElement('dialog');
    dlg.className = 'agent-cli-dialog';
    dlg.innerHTML = agentCliSnippetDialogHtml(data);
    dlg.addEventListener('click', event => {
        const btn = event.target && event.target.closest ? event.target.closest('[data-agent-cli-copy]') : null;
        if (!btn) return;
        const key = btn.getAttribute('data-agent-cli-copy');
        const cmd = key === 'codex' ? data.codex_cmd : data.claude_cmd;
        const done = () => { btn.textContent = '已复制'; setTimeout(() => { btn.textContent = '复制'; }, 1500); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cmd).then(done, () => { fallbackCopy(dlg, key); done(); });
        } else {
            fallbackCopy(dlg, key);
            done();
        }
    });
    function fallbackCopy(dlg, key) {
        const ta = dlg.querySelector(`.agent-cli-${key}-cmd`);
        if (!ta) return;
        ta.removeAttribute('readonly');
        ta.select();
        try { document.execCommand('copy'); } catch (e) {
            // #348: 剪贴板双通道都失败（clipboard API 与 execCommand）；对话框仍开着，命令文本可手动全选复制。
            console.warn('[agent-tui] 复制 CLI 命令失败', e);
        }
        ta.setAttribute('readonly', '');
    }
    dlg.addEventListener('close', () => dlg.remove());
    document.body.appendChild(dlg);
    dlg.showModal();
}

function agentHasPreparedBatch(confirmation) {
    return confirmation?.tool === 'generate.request_batch' && Boolean(confirmation.params?.preflight);
}

function agentBatchSnapshot(confirmation) {
    const params = confirmation?.params;
    const preview = params?.preflight;
    if (!agentHasPreparedBatch(confirmation) || typeof confirmation.confirm_id !== 'string' || !confirmation.confirm_id.startsWith('batch-confirm-')
        || typeof params?.batch_id !== 'string' || !['select', 'pay_item', 'pay_batch'].includes(params.approval_stage)
        || !Number.isInteger(preview?.preview_revision) || !/^[a-f0-9]{64}$/.test(preview?.snapshot_sha256)
        || !Array.isArray(preview?.items) || !preview.items.length
        || !preview.items.every(row => typeof row?.item_id === 'string' && (row.count === null || agentImageSpecValue(row, 'count') !== null))
        || new Set(preview.items.map(row => row.item_id)).size !== preview.items.length
        || (params.approval_stage === 'pay_item' && preview.items.length !== 1)) return null;
    return { id: params.batch_id, stage: params.approval_stage, preview, params };
}

function agentBatchDraft(state, batch) {
    const prior = state.batchDrafts.get(batch.id);
    const hash = batch.preview.snapshot_sha256;
    if (prior?.hash === hash) return prior;
    const ids = new Set(batch.preview.items.map(row => row.item_id));
    const retain = values => new Set([...(values || [])].filter(id => ids.has(id)));
    const draft = { hash, excluded: retain(prior?.excluded), expanded: retain(prior?.expanded) };
    state.batchDrafts.set(batch.id, draft);
    return draft;
}

function agentBatchSelected(batch, draft) {
    return batch.preview.items.filter(row => batch.stage === 'pay_item' || !draft.excluded.has(row.item_id));
}

function agentBatchNodePath(nodeId) { return `agent-nodes/${encodeURIComponent(nodeId)}`; }

function agentBatchViewOwner(nodeId, projectId, state) {
    const epoch = state.viewEpoch, host = state.viewHost;
    return () => agentTuiState.get(nodeId) === state && !state.closing && state.viewEpoch === epoch
        && state.viewHost === host && state.projectId === projectId && !agentIsReadonly(state);
}

async function agentBatchRequest(projectId, path, body, signal) {
    if (body !== undefined && agentCanvasWriteLocked()) throw new Error(tr('smart.versionRestoreSaveStopped'));
    const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/${path}`, {
        credentials: 'same-origin', mode: 'same-origin', referrerPolicy: 'same-origin', signal, redirect: 'error',
        ...(body === undefined ? { method: 'GET', cache: 'no-store', headers: { 'X-Agent-Project': projectId } }
            : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Agent-Project': projectId }, body: JSON.stringify(body) }),
    });
    let data = null;
    try { data = await response.json(); } catch (_) { /* #348: 非 JSON 响应用 HTTP 状态或无效回执提示。 */ }
    if (!response.ok) throw Object.assign(new Error(agentNodeRefsError(data, `HTTP ${response.status}`)), {
        code: data?.detail?.code, status: response.status,
    });
    return data;
}

const agentImageSpecLabels = {
    provider: 'smart.platform', model: 'smart.model', size: 'smart.size', aspect_ratio: 'smart.ratio',
    resolution: 'smart.resolution', quality: 'smart.quality', output_format: 'smart.outputFormat', count: 'smart.count',
};
const agentImageSpecFields = Object.keys(agentImageSpecLabels);
function agentImageSpecEdits(row) {
    const resolutions = ['auto', '1k', '2k', '4k'];
    if (row.supports_8k === true) resolutions.push('8k');
    return [
        ['resolution', 'resolution', resolutions],
        ['quality', 'quality', ['auto', 'low', 'medium', 'high']],
        ['outputFormat', 'output_format', ['png', 'jpeg', 'webp']],
    ];
}

function agentImageSpecValue(row, field) {
    const value = row[field];
    if (field === 'count') return Number.isInteger(value) && value > 0 ? value : null;
    return typeof value === 'string' && value.trim() ? value : null;
}

function agentImageSpecLine(row, fields = agentImageSpecFields) {
    // This is a public wire summary, not a dump of the saved settings or provider configuration.
    return fields.map(field => trf('smart.agentApprovalImageSpecField', {
        label: tr(agentImageSpecLabels[field]),
        value: agentImageSpecValue(row, field) ?? tr('smart.agentApprovalImageSpecDefault'),
    })).join(' · ');
}

// #712 Q3: only a transparent request names its background, so opaque cards stay as they were; the price is the
// canvas control's text built from the model spec the backend copied into the row.
function agentImageBackgroundLine(row) {
    if (row?.background !== 'transparent') return '';
    const choice = trf('smart.agentApprovalImageSpecField', {
        label: tr('smart.background'), value: tr('smart.backgroundTransparent'),
    });
    return [choice, imageBackgroundPriceText(row.background_estimated_usd)].filter(Boolean).join(' · ');
}

function agentOrdinaryImageSpecLines(confirmation) {
    if (!['generate.trigger', 'generate.retry', 'canvas.batch_edit'].includes(confirmation.tool)) return [];
    const preflight = confirmation.params?.preflight;
    const rows = Array.isArray(preflight) ? preflight : [preflight];
    return rows.filter(row => row && agentImageSpecFields.some(field => Object.hasOwn(row, field))).map(row => {
        const label = typeof row.node_id === 'string' ? agentBatchRowLabel(row) : '';
        const spec = [agentImageSpecLine(row), agentImageBackgroundLine(row)].filter(Boolean).join(' · ');
        return [label, spec].filter(Boolean).join(' — ');
    });
}

function agentBatchRowLabel(row) {
    const node = canvasState.nodes.find(node => node.id === row.node_id);
    return node?.title || node?.name || row.node_id;
}

function agentBatchImageMeta(row) {
    // Preserve the compact legacy metadata for known fields; explicit null is not a legacy missing key.
    const primary = ['aspect_ratio', 'size', 'count', 'model'].map(field => {
        const value = agentImageSpecValue(row, field);
        if (value !== null) return field === 'count' ? `${value} 张` : value;
        if (row[field] === null) return agentImageSpecLine(row, [field]);
        return field === 'size' ? '默认尺寸' : '';
    }).filter(Boolean).join(' · ');
    const extra = ['provider', 'resolution', 'quality', 'output_format'].filter(field => Object.hasOwn(row, field));
    const background = agentImageBackgroundLine(row);
    return `<div class="agent-batch-meta">${escapeHtml(primary)}</div>${extra.length
        ? `<div class="agent-batch-summary">${escapeHtml(agentImageSpecLine(row, extra))}</div>` : ''}${background
        ? `<div class="agent-batch-summary">${escapeHtml(background)}</div>` : ''}`;
}

function agentBatchRefHtml(ref) {
    const caption = `参考图 ${ref.n} · ${ref.role}`;
    // Prepared refs can include archived legacy URLs, but not external URLs or arbitrary API routes.
    let thumb = '';
    if (typeof ref.thumb === 'string' && /^\/(?!\/)[^\\\s]+$/.test(ref.thumb)) {
        const url = new URL(ref.thumb, location.origin);
        if (/^\/(?:assets\/|output\/|api\/storage-files\/|api\/project-library\/[^/]+\/media\/)\S/.test(url.pathname)) {
            thumb = `<img src="${escapeAttr(url.pathname + url.search)}" alt="" loading="lazy">`;
        }
    }
    return `<span class="agent-batch-ref" title="${escapeAttr(caption)}" aria-label="${escapeAttr(caption)}">${thumb}<b>${escapeHtml(String(ref.n))}</b><span>${escapeHtml(ref.role)}</span></span>`;
}

function agentBatchCard(nodeId, state, confirmation, batch) {
    const draft = agentBatchDraft(state, batch);
    const paidItem = batch.stage === 'pay_item';
    const selected = agentBatchSelected(batch, draft);
    const total = selected.some(row => row.count === null) ? null : selected.reduce((sum, row) => sum + row.count, 0);
    const models = [...new Set(selected.map(row => agentImageSpecValue(row, 'model')).filter(Boolean))];
    const fallbacks = Array.isArray(batch.params.fallback_models) ? batch.params.fallback_models : [];
    const locked = agentIsReadonly(state) || confirmation.sending || draft.mutating || draft.stale;
    const disabled = locked ? ' disabled' : '';
    const id = escapeAttr(nodeId);
    const rows = batch.preview.items.map(row => {
        const item = escapeAttr(row.item_id), label = escapeHtml(agentBatchRowLabel(row));
        const refs = Array.isArray(row.refs) ? row.refs.map(agentBatchRefHtml).join('') : '';
        return `<li class="agent-batch-row"><div class="agent-batch-row-head">${paidItem ? `<strong>${label}</strong>` : `<label><input type="checkbox" data-agent-batch-select="${item}"${draft.excluded.has(row.item_id) ? '' : ' checked'}${disabled}> ${label}</label><button type="button" class="agent-tui-confirm-btn" data-agent-batch-remove="${item}" aria-label="移出 ${escapeAttr(agentBatchRowLabel(row))}"${disabled}>移出</button>`}</div>
            ${refs ? `<div class="agent-batch-refs">${refs}</div>` : ''}
            ${agentBatchImageMeta(row)}
            <details data-agent-batch-prompt="${item}"${draft.expanded.has(row.item_id) ? ' open' : ''}><summary>最终提示词</summary><pre>${escapeHtml(row.final_prompt || '')}</pre></details></li>`;
    }).join('');
    const waiting = batch.stage === 'select';
    const title = paidItem ? '逐项生成确认' : '批量生成确认';
    const action = total === null ? tr(waiting ? 'smart.agentApprovalImageSpecSelect' : 'smart.agentApprovalImageSpecGenerate')
        : trf(waiting ? 'smart.agentApprovalImageSpecSelectCount' : 'smart.agentApprovalImageSpecGenerateCount', { count: total });
    const selection = total === null ? tr('smart.agentApprovalImageSpecUnknownTotal') : `已选 ${total} 张`;
    const warnings = new Set(Array.isArray(batch.preview.warnings) ? batch.preview.warnings.map(row => row.code) : []);
    return `<section class="agent-tui-confirm agent-batch-card" data-agent-confirm="${id}">
        <h4>${title}</h4><div>${escapeHtml(agentConfirmPendingCopy(confirmation))}</div><ul class="agent-batch-list">${rows}</ul>
        <div class="agent-batch-summary"><strong>${escapeHtml(selection)}</strong>${models.length ? ` · ${escapeHtml(models.join('、'))}` : ''}
        <div>备选模型：${fallbacks.length ? escapeHtml(fallbacks.join('、')) : '无'}</div>
        <div>${escapeHtml(action)}</div>
        <div>${escapeHtml(tr(waiting ? 'smart.agentApprovalBatchSelectImpact' : 'smart.agentApprovalBatchPaidImpact'))}</div></div>
        ${warnings.has('BUDGET_EXCEEDED') ? '<p class="agent-batch-notice">全选超出会话张数上限，请检查所选张数。</p>' : ''}
        ${warnings.has('COPY_IN_PROMPT') ? '<p class="agent-batch-notice">提示词可能包含上图文字，请在生成前核对。</p>' : ''}
        ${warnings.has('REFS_MANY') ? '<p class="agent-batch-notice">有项目使用较多参考图，请在生成前核对。</p>' : ''}
        ${draft.error ? `<p class="agent-batch-notice" role="alert">${escapeHtml(draft.error)}</p>` : ''}
        ${draft.stale ? '<p class="agent-batch-notice" role="status">此次确认已失效，请等待新卡或重新预检。</p>' : ''}
        <div class="agent-tui-confirm-buttons">
            <button type="button" class="agent-tui-confirm-btn agent-tui-confirm-approve" data-agent-confirm-approve="${id}"${locked || !selected.length ? ' disabled' : ''}>${escapeHtml(tr('smart.agentApprovalApprove'))}</button>
            ${paidItem ? '' : `<button type="button" class="agent-tui-confirm-btn" data-agent-batch-edit${disabled}>改一下</button>`}
            <button type="button" class="agent-tui-confirm-btn agent-tui-confirm-reject" data-agent-confirm-reject="${id}"${disabled}>${escapeHtml(tr('smart.agentApprovalReject'))}</button>
        </div></section>`;
}

async function agentMutateBatch(nodeId, projectId, state, confirmation, action, itemId, patch) {
    const batch = agentBatchSnapshot(confirmation);
    const owned = agentBatchViewOwner(nodeId, projectId, state);
    if (!owned() || state.pendingConfirms.get(confirmation.confirm_id) !== confirmation || !batch || batch.stage === 'pay_item' || confirmation.sending
        || !batch.preview.items.some(row => row.item_id === itemId)) return false;
    const draft = agentBatchDraft(state, batch);
    if (draft.mutating || draft.stale) return false;
    draft.mutating = true;
    draft.error = '';
    renderAgentNode(nodeId);
    const { preview_revision, snapshot_sha256 } = batch.preview;
    try {
        const receipt = await agentBatchRequest(projectId, `${agentBatchNodePath(nodeId)}/batches/${encodeURIComponent(batch.id)}/preview/${action}`, {
            preview_revision, snapshot_sha256, item_id: itemId, ...(patch ? { patch } : {}),
        });
        if (receipt?.batch_id !== batch.id) throw new Error('预检响应无效');
        if (!owned() || !state.pendingConfirms.has(confirmation.confirm_id)) return true;
        if (receipt.status === 'stopped' && !receipt.actionable && receipt.confirm_id === null && receipt.preflight?.items?.length === 0) {
            state.batchDrafts.delete(batch.id);
            agentResolveConfirmation(state, confirmation.confirm_id);
            agentAppendConfirmOutcome(state, confirmation, { approved: false, reason: 'empty_batch' }, batch);
        } else {
            const next = { ...confirmation, confirm_id: receipt.confirm_id, params: { ...batch.params, preflight: receipt.preflight } };
            if (receipt.status !== 'awaiting_confirmation' || receipt.actionable !== true || !agentBatchSnapshot(next)
                || (receipt.confirm_id === confirmation.confirm_id
                    ? receipt.preflight.snapshot_sha256 !== snapshot_sha256 || receipt.preflight.preview_revision !== preview_revision
                    : receipt.preflight.preview_revision !== preview_revision + 1)) throw new Error('预检响应无效');
            // Only replace the gate that this mutation still owns; its WS resolution may have arrived first.
            if (receipt.confirm_id !== confirmation.confirm_id) {
                agentResolveConfirmation(state, confirmation.confirm_id);
                if (!state.resolvedConfirms.has(next.confirm_id)) {
                    state.pendingConfirms.set(next.confirm_id, state.pendingConfirms.get(next.confirm_id) || next);
                    state.confirm = state.pendingConfirms.get(next.confirm_id);
                    state.status = 'waiting_confirm';
                }
            }
        }
        return true;
    } catch (error) {
        if (owned() && state.pendingConfirms.has(confirmation.confirm_id)) {
            draft.error = `预检更新未获接受回执：${error.message}`;
            draft.stale = ['CONFIRM_STALE', 'PREFLIGHT_STALE'].includes(error.code);
        }
        return false;
    } finally {
        draft.mutating = false;
        if (owned()) renderAgentNode(nodeId);
    }
}

function openAgentBatchEditor(nodeId, projectId, state, confirmation, batch) {
    if (state.batchEditor) return;
    const draft = agentBatchDraft(state, batch);
    const dialog = document.createElement('dialog');
    dialog.className = 'agent-batch-editor';
    dialog.setAttribute('aria-label', '批量生成预检');
    const input = (row, label, name, attrs, required = false) => {
        const value = agentImageSpecValue(row, name === 'provider_id' ? 'provider' : name);
        return `<label>${label}<input name="${name}" value="${escapeAttr(String(value ?? ''))}" ${attrs}${required && value !== null ? ' required' : ''}></label>`;
    };
    const select = ([name, field, options]) => `<label>${escapeHtml(tr(agentImageSpecLabels[field]))}<select name="${name}">
        <option value="">${escapeHtml(tr('smart.agentApprovalImageSpecKeep'))}</option>
        ${options.map(value => `<option value="${value}">${value === '8k' ? '8K' : value}</option>`).join('')}</select>
        ${options.includes('8k') ? `<small class="agent-batch-resolution-estimate">${escapeHtml(tr('smart.agentApprovalImageSpec8kEstimate'))}</small>` : ''}</label>`;
    dialog.innerHTML = `<header><h3>批量生成预检</h3><button type="button" class="agent-tui-confirm-btn" data-agent-batch-editor-close>关闭</button></header>
        <p>修改只更新此批次，不改画布。保存后须重新确认。</p><p role="alert" data-agent-batch-editor-error></p>
        ${batch.preview.items.map(row => `<details><summary>${escapeHtml(agentBatchRowLabel(row))}</summary><form data-agent-batch-edit-row="${escapeAttr(row.item_id)}">
            <label>任务正文（参考图前缀由预检生成）<textarea name="prompt" rows="4" required maxlength="100000">${escapeHtml(row.user_prompt || '')}</textarea></label>
            <p class="agent-batch-meta">${escapeHtml(agentImageSpecLine(row))}</p>
            <div class="agent-batch-editor-fields">
                ${input(row, '比例', 'aspect_ratio', 'maxlength="200"')}
                ${input(row, '张数', 'count', 'type="number" min="1" max="8"', true)}
                ${input(row, '模型', 'model', 'maxlength="200"', true)}
                ${input(row, '服务商', 'provider_id', 'maxlength="200"', true)}
                ${agentImageSpecEdits(row).map(select).join('')}</div>
            <button class="agent-tui-confirm-btn" type="submit">保存并重新预检</button></form></details>`).join('')}`;
    state.batchEditor = { dialog, confirmation };
    dialog.addEventListener('close', () => {
        if (state.batchEditor?.dialog === dialog) state.batchEditor = null;
        dialog.remove();
    });
    dialog.querySelector('[data-agent-batch-editor-close]').addEventListener('click', () => dialog.close());
    dialog.querySelectorAll('form').forEach(form => form.addEventListener('submit', async event => {
        event.preventDefault();
        if (draft.mutating || draft.stale || !dialog.open) return;
        const row = batch.preview.items.find(row => row.item_id === form.getAttribute('data-agent-batch-edit-row'));
        const values = new FormData(form), patch = {}, runSettings = {};
        if (values.get('prompt') !== (row.user_prompt || '')) patch.prompt = values.get('prompt');
        for (const field of ['aspect_ratio', 'count', 'model', 'provider_id']) {
            const current = agentImageSpecValue(row, field === 'provider_id' ? 'provider' : field);
            const text = values.get(field)?.trim() ?? '';
            if (field === 'count' && !text) continue;
            const value = field === 'count' ? Number(text) : text;
            if (value !== (field === 'count' ? current : current?.trim() ?? '')) runSettings[field] = value;
        }
        // Empty selects leave the batch override untouched; a displayed provider default is not an edit.
        for (const [name, field, options] of agentImageSpecEdits(row)) {
            const value = values.get(name);
            if (options.includes(value) && value !== agentImageSpecValue(row, field)?.toLowerCase()) runSettings[name] = value;
        }
        if ('model' in runSettings || 'provider_id' in runSettings) runSettings.routingMode = 'manual';
        if (Object.keys(runSettings).length) patch.runSettings = runSettings;
        if (!Object.keys(patch).length) { dialog.close(); return; }
        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        if (await agentMutateBatch(nodeId, projectId, state, confirmation, 'edit', row.item_id, patch)) dialog.close();
        else if (dialog.open) dialog.querySelector('[data-agent-batch-editor-error]').textContent = draft.error;
        button.disabled = draft.stale;
    }));
    document.body.appendChild(dialog);
    dialog.showModal();
}

function bindAgentBatchControls(el, nodeId, projectId, state, confirmation) {
    const batch = agentBatchSnapshot(confirmation);
    if (!batch) return;
    const draft = agentBatchDraft(state, batch);
    const owned = agentBatchViewOwner(nodeId, projectId, state);
    const current = () => owned() && state.pendingConfirms.get(confirmation.confirm_id) === confirmation;
    el.querySelectorAll('[data-agent-batch-select]').forEach(box => box.addEventListener('change', () => {
        if (!current() || confirmation.sending || draft.mutating || draft.stale) return;
        const item = box.getAttribute('data-agent-batch-select');
        if (box.checked) draft.excluded.delete(item);
        else draft.excluded.add(item);
        renderAgentNode(nodeId);
    }));
    el.querySelectorAll('[data-agent-batch-prompt]').forEach(details => details.addEventListener('toggle', () => {
        if (!current() || !details.isConnected) return;
        const item = details.getAttribute('data-agent-batch-prompt');
        if (details.open) draft.expanded.add(item);
        else draft.expanded.delete(item);
    }));
    el.querySelector('[data-agent-batch-edit]')?.addEventListener('click', () => {
        if (current() && !confirmation.sending && !draft.mutating && !draft.stale) openAgentBatchEditor(nodeId, projectId, state, confirmation, batch);
    });
    el.querySelectorAll('[data-agent-batch-remove]').forEach(button => button.addEventListener('click', () => {
        if (current()) agentMutateBatch(nodeId, projectId, state, confirmation, 'remove', button.getAttribute('data-agent-batch-remove'));
    }));
}

const AGENT_BATCH_STATUS = {
    awaiting_confirmation: '等待确认', running: '执行中', paused: '已暂停', done: '执行结束',
    stopped: '已停止', rejected: '未获批准',
};
const AGENT_BATCH_ROW_STATUS = {
    queued: '尚未启动', running: '执行中', paused: '已暂停', succeeded: '已生成', failed: '生成失败',
    timeout: '超时', download_failed: '结果未取回', skipped: '未执行', stopped: '已停止',
    rejected: '未获批准', cancelled: '已取消',
};

function agentBatchRecoveryPath(nodeId, batchId, action) {
    return `${agentBatchNodePath(nodeId)}/batches/${encodeURIComponent(batchId)}/${action}`;
}

function agentTrackBatchRecovery(nodeId, state, event, batch, refresh = false) {
    if (!state.projectId || agentIsReadonly(state) || (event.project_id && event.project_id !== state.projectId)
        || (event.agent_node_id && event.agent_node_id !== nodeId)) return;
    const id = batch?.id || event.batch_id;
    const hash = batch?.preview.snapshot_sha256 || event.snapshot_sha256;
    if (typeof id !== 'string' || !id || !/^[a-f0-9]{64}$/.test(hash)) return;
    let track = state.batchRecovery.get(id);
    const isNew = !track;
    if (!track) {
        track = { id, hash, prepared: new Map(), status: null, issue: '', actionIssue: '', io: null, timer: null,
            retryGates: new Map() };
        state.batchRecovery.set(id, track);
    }
    if (track.hash !== hash) return;
    for (const row of batch?.preview.items || []) track.prepared.set(row.item_id, row);
    if ((isNew || refresh) && !state._batchHistory && !state._replayInFlight) agentRefreshBatchRecovery(nodeId, state, track, refresh);
    return track;
}

function agentObserveBatchRetry(nodeId, state, event, confirmation) {
    if (!state.projectId || agentIsReadonly(state) || (event.project_id && event.project_id !== state.projectId)
        || (event.agent_node_id && event.agent_node_id !== nodeId)) return;
    const confirmId = event.confirm_id;
    if (typeof confirmId !== 'string' || !confirmId) return;
    const resolved = event.type === 'confirm_resolved';
    if (resolved) state.retryResolutions.add(confirmId);
    const id = event.batch_id || confirmation?.batch_id;
    const existing = id ? state.batchRecovery.get(id) : [...state.batchRecovery.values()].find(view => view.retryGates.has(confirmId));
    const track = existing || (id && agentTrackBatchRecovery(nodeId, state, { ...confirmation, ...event }));
    if (!track || (event.snapshot_sha256 && event.snapshot_sha256 !== track.hash)) return;
    const itemId = event.item_id || confirmation?.item_id || track.retryGates.get(confirmId)?.itemId;
    if (resolved) track.retryGates.delete(confirmId);
    else if (!state.retryResolutions.has(confirmId)) {
        track.retryGates.set(confirmId, { itemId, until: Date.now() + 120000 });
    }
    if (existing && !state._batchHistory && !state._replayInFlight) agentRefreshBatchRecovery(nodeId, state, track, true);
}

function agentStopBatchRecovery(state) {
    for (const track of state.batchRecovery.values()) {
        clearTimeout(track.timer);
        track.timer = null;
        const io = track.io;
        track.io = null;
        io?.controller.abort();
        track.status = null;
    }
}

function agentSyncBatchRecovery(nodeId, state) {
    if (agentIsReadonly(state)) return;
    for (const track of state.batchRecovery.values()) agentRefreshBatchRecovery(nodeId, state, track, true);
}

function agentBatchRecoveryStatus(data, track) {
    if (data?.batch_id !== track.id || data.snapshot_sha256 !== track.hash) {
        throw Object.assign(new Error('Batch snapshot mismatch'), { code: 'CONFIRM_STALE' });
    }
    if (!Object.hasOwn(AGENT_BATCH_STATUS, data.status) || !Array.isArray(data.items)
        || !data.items.every(row => typeof row?.item_id === 'string' && row.item_id && typeof row.status === 'string')
        || new Set(data.items.map(row => row.item_id)).size !== data.items.length) throw new Error('Invalid batch status');
    const failure = value => value ? { code: value.code, message: value.message, hint: value.hint } : null;
    return {
        status: data.status, reason: data.reason, can_resume: data.can_resume === true,
        items: data.items.map(row => ({
            item_id: row.item_id, node_id: row.node_id, model: row.model, attempts: row.attempts, status: row.status,
            failure: failure(row.failure), last_failure: failure(row.last_failure),
            can_skip: row.can_skip === true, can_retry: row.can_retry === true,
            user_skipped: row.user_skipped === true, retry_pending: row.retry_pending === true,
            retry_status: row.retry_result?.status,
        })),
    };
}

function agentBatchRecoveryIssue(error, action) {
    if ([401, 403].includes(error.status)) {
        return action ? '未获授权执行该操作。' : '当前项目或 Agent 会话无权访问此批次。';
    }
    if ([404, 409, 410].includes(error.status) || ['CONFIRM_STALE', 'PREFLIGHT_STALE'].includes(error.code)) {
        return action ? '操作已过期或条件已变化；请以重新核验的批次状态为准。' : '此批次已过期或不属于当前 Agent 会话。';
    }
    return action ? '未收到有效操作回执；请核验当前状态，不要重复提交。' : '未能核验批次状态。';
}

function agentBatchRetryPending(track, row) {
    return row?.retry_pending === true || [...track.retryGates.values()].some(gate => !gate.itemId || gate.itemId === row?.item_id);
}

function agentBatchRecoveryCan(track, action, itemId) {
    if (!track.status || track.issue) return false;
    if (action === 'resume') return track.status.can_resume;
    const row = track.status.items.find(item => item.item_id === itemId);
    return Boolean(row && !agentBatchRetryPending(track, row) &&
        (action === 'skip' ? row.can_skip : action === 'retry' && row.can_retry));
}

function agentRefreshBatchRecovery(nodeId, state, track, revalidate = false) {
    if (track.io?.action) { track.io.refresh = true; return; }
    if (track.io && !revalidate) return;
    return agentBatchRecoveryIO(nodeId, state, track);
}

async function agentBatchRecoveryIO(nodeId, state, track, action, itemId, snapshot) {
    const projectId = state.projectId;
    const owned = agentBatchViewOwner(nodeId, projectId, state);
    if (!projectId || !owned() || state.batchRecovery.get(track.id) !== track) return;
    if (action && (track.io?.action || snapshot !== track.status || !agentBatchRecoveryCan(track, action, itemId))) return;
    // An earlier GET cannot restore old action flags after an action or new audit event.
    track.io?.controller.abort();
    clearTimeout(track.timer);
    track.timer = null;
    const io = { controller: new AbortController(), action, refresh: false };
    track.io = io;
    const current = () => owned() && state.batchRecovery.get(track.id) === track && track.io === io;
    const timeout = setTimeout(() => io.controller.abort(), 12000);
    if (action) {
        track.actionIssue = '';
        renderAgentNode(nodeId);
    }
    const before = track.status;
    const issue = track.issue;
    let gateChanged = false;
    let refresh = false;
    try {
        const body = action ? { snapshot_sha256: track.hash, ...(action === 'resume' ? {} : { item_id: itemId }) } : undefined;
        const data = await agentBatchRequest(projectId, agentBatchRecoveryPath(nodeId, track.id, action || 'status'), body, io.controller.signal);
        if (!current()) return;
        if (action === 'retry') {
            if (data?.status !== 'awaiting_confirmation' || typeof data.confirm_id !== 'string' || !data.confirm_id) {
                throw new Error('Invalid retry receipt');
            }
            // Only the actual confirmation event can open the paid gate; its resolution may beat this receipt.
            if (!state.retryResolutions.has(data.confirm_id)) {
                track.retryGates.set(data.confirm_id, { itemId, until: Date.now() + 120000 });
                if (!state.pendingConfirms.has(data.confirm_id)) replayAgentEvents(nodeId, state);
            }
            refresh = true;
        } else {
            const checked = agentBatchRecoveryStatus(data, track);
            if (JSON.stringify(checked) !== JSON.stringify(track.status)) track.status = checked;
            for (const [id, gate] of track.retryGates) if (gate.until <= Date.now()) {
                track.retryGates.delete(id);
                gateChanged = true;
            }
        }
        track.issue = '';
    } catch (error) {
        if (!current()) return;
        track.status = null;
        if (action) {
            track.actionIssue = agentBatchRecoveryIssue(error, true);
            // Auth failures are not fixed by retrying the operation or silently re-enabling it.
            refresh = ![401, 403].includes(error.status);
        } else {
            track.issue = agentBatchRecoveryIssue(error, false);
        }
    } finally {
        clearTimeout(timeout);
        if (current()) {
            track.io = null;
            if (action || track.status !== before || track.issue !== issue || gateChanged) renderAgentNode(nodeId);
            const status = track.status;
            if (owned() && (refresh || io.refresh)) agentRefreshBatchRecovery(nodeId, state, track);
            else if (owned() && status && (['awaiting_confirmation', 'running'].includes(status.status) || track.retryGates.size
                || status.items.some(row => row.status === 'running' || row.retry_pending))) {
                track.timer = setTimeout(() => agentRefreshBatchRecovery(nodeId, state, track), 1200);
            }
        }
    }
}

function agentBatchRecoveryHtml(track, readonly) {
    const status = track.status;
    const io = track.io;
    const actionButton = (action, text, row) => readonly || !agentBatchRecoveryCan(track, action, row?.item_id) ? '' :
        `<button type="button" class="agent-tui-confirm-btn" data-agent-recovery-action="${action}"${row ? ` data-agent-recovery-item="${escapeAttr(row.item_id)}"` : ''}${io?.action ? ' disabled' : ''}>${text}</button>`;
    const notice = (id, text, recovered = false) => `<p class="agent-tui-msg agent-tui-msg-system agent-batch-diagnosis-${recovered ? 'recovered' : 'warning'}" data-agent-batch-notice="${escapeAttr(id)}"><span class="agent-tui-msg-text">${escapeHtml(text)}</span></p>`;
    const pausedForQuota = status?.status === 'paused' && status.reason === 'QUOTA_EXHAUSTED';
    const rows = (status?.items || []).map((row, i) => {
        const prepared = track.prepared.get(row.item_id);
        const label = agentBatchRowLabel({ node_id: row.node_id || prepared?.node_id }) || `项目 ${i + 1}`;
        const failed = ['paused', 'failed', 'timeout', 'download_failed'].includes(row.status);
        let diagnosis = '';
        if (row.status === 'succeeded' && row.attempts > 1 && row.last_failure?.message) {
            const action = prepared?.model && row.model && row.model !== prepared.model ? `切换至 ${row.model} 后已生成` : '自动重试后已生成';
            diagnosis = notice(row.item_id, `${label}：${row.last_failure.message}；${action}。`, true);
        } else if (failed) {
            const quota = row.failure?.code === 'QUOTA_EXHAUSTED';
            const detail = quota ? '遇到服务商额度限制。' : row.failure?.message || '生成未完成';
            diagnosis = notice(row.item_id, `${label}：${detail}${!quota && row.failure?.hint ? ` · ${row.failure.hint}` : ''}`);
        }
        const actions = actionButton('skip', '跳过', row) + actionButton('retry', '申请付费重试', row);
        const retryStatus = row.retry_status === 'succeeded' ? '独立付费重试已生成，原任务记录保留。'
            : row.retry_status === 'blocked' ? '独立付费重试未能启动。'
            : row.retry_status === 'unverified' ? '独立付费重试结果尚未核实，请查看任务记录。'
            : row.retry_status ? '独立付费重试未完成，请查看任务记录。' : '';
        const stateLabel = Object.hasOwn(AGENT_BATCH_ROW_STATUS, row.status) ? AGENT_BATCH_ROW_STATUS[row.status] : '状态未知';
        return `<li class="agent-batch-row" data-agent-batch-status-item="${escapeAttr(row.item_id)}">
            <div class="agent-batch-row-head"><strong>${escapeHtml(label)}</strong><span class="agent-batch-meta">${stateLabel}${row.user_skipped ? ' · 已手动跳过' : ''}</span></div>
            ${diagnosis}${agentBatchRetryPending(track, row) ? '<p class="agent-batch-meta" role="status">此项重试处理中，以付费确认和任务状态为准。</p>' : ''}
            ${retryStatus ? `<p class="agent-batch-meta" role="status">${retryStatus}</p>` : ''}
            ${actions ? `<div class="agent-tui-confirm-buttons">${actions}</div>` : ''}</li>`;
    }).join('');
    const resume = actionButton('resume', '恢复批次');
    const read = !readonly && (!status || !['done', 'stopped', 'rejected'].includes(status.status)) ?
        `<button type="button" class="agent-tui-confirm-btn" data-agent-recovery-action="status"${io ? ' disabled' : ''}>刷新状态</button>` : '';
    return `<section class="agent-tui-confirm agent-batch-card agent-batch-recovery" aria-label="批量生成状态" data-agent-batch-status="${escapeAttr(track.id)}">
        <h4>批量生成状态${status ? ` · ${AGENT_BATCH_STATUS[status.status]}` : ''}</h4>
        ${pausedForQuota ? notice('quota', '服务商额度用尽，整个批次已暂停。') : ''}
        ${!status && !track.issue && !track.actionIssue ? '<p class="agent-batch-meta" role="status">等待核验批次状态…</p>' : ''}
        ${track.actionIssue ? `<p class="agent-batch-notice" role="alert">${escapeHtml(track.actionIssue)}</p>` : ''}
        ${track.issue && track.issue !== track.actionIssue ? `<p class="agent-batch-notice" role="status">${escapeHtml(track.issue)}</p>` : ''}
        ${rows ? `<ul class="agent-batch-list">${rows}</ul>` : ''}
        ${resume ? '<p class="agent-batch-meta">仅继续原批次尚未启动的项目，不重发失败项；逐项付费确认仍按原设置进行。</p>' : ''}
        ${resume || read ? `<div class="agent-tui-confirm-buttons">${resume}${read}</div>` : ''}
    </section>`;
}

function bindAgentBatchRecovery(el, nodeId, state) {
    for (const card of el.querySelectorAll('[data-agent-batch-status]')) {
        const track = state.batchRecovery.get(card.getAttribute('data-agent-batch-status'));
        if (!track) continue;
        const snapshot = track.status;
        for (const button of card.querySelectorAll('[data-agent-recovery-action]')) {
            button.addEventListener('mousedown', event => event.stopPropagation());
            button.addEventListener('click', event => {
                event.stopPropagation();
                if (!button.isConnected || button.disabled) return;
                const action = button.getAttribute('data-agent-recovery-action');
                if (action === 'status') agentRefreshBatchRecovery(nodeId, state, track);
                else agentBatchRecoveryIO(nodeId, state, track, action, button.getAttribute('data-agent-recovery-item'), snapshot);
            });
        }
    }
}

const agentApprovalTimes = new WeakMap();

function agentIsLayoutConfirmId(id) {
    return typeof id === 'string' && id.startsWith('layout-confirm-');
}

const AGENT_VIDEO_CONFIRM_TOOLS = new Set(['video.generate', 'video.quota.reset']);
const AGENT_TIMED_CONFIRM_TOOLS = new Set(['media.export', 'generate.retry', ...AGENT_VIDEO_CONFIRM_TOOLS]);
const agentApprovalClocks = new Map();
let agentApprovalClockTimer = null;

function agentConfirmDeadline(confirmation) {
    const value = confirmation.expires_at_ms;
    return !agentIsLayoutConfirmId(confirmation.confirm_id) && AGENT_TIMED_CONFIRM_TOOLS.has(confirmation.tool)
        && Number.isSafeInteger(value) && value > 0 ? value : null;
}

function agentConfirmTimedOut(event, confirmation) {
    return event.approved === false && event.expiry_reason === 'timeout'
        && typeof event.confirm_id === 'string' && Boolean(event.confirm_id)
        && !agentIsLayoutConfirmId(event.confirm_id) && AGENT_TIMED_CONFIRM_TOOLS.has(confirmation?.tool || event.tool);
}

function agentCountdownCopy(deadline, now = Date.now()) {
    const seconds = Math.ceil((deadline - now) / 1000);
    // A local clock can reach zero before the server resolves the gate. It cannot resolve it.
    if (seconds <= 0) return tr('smart.agentApprovalAwaitingOutcome');
    return trf('smart.agentApprovalTimeRemaining', { time: `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}` });
}

function agentConfirmPendingCopy(confirmation) {
    if (agentIsLayoutConfirmId(confirmation.confirm_id)) return tr('smart.agentApprovalLayoutPending');
    const deadline = agentConfirmDeadline(confirmation);
    return deadline ? agentCountdownCopy(deadline) : tr('smart.agentApprovalNoDeadline');
}

function agentTrackConfirmCountdown(element, confirmation, current) {
    const deadline = agentConfirmDeadline(confirmation);
    if (!element || !deadline) return;
    const update = now => {
        if (!element.isConnected || !current()) return false;
        const next = agentCountdownCopy(deadline, now);
        if (element.textContent !== next) element.textContent = next;
        return now < deadline;
    };
    if (!update(Date.now())) return;
    agentApprovalClocks.set(element, update);
    if (agentApprovalClockTimer !== null) return;
    const tick = () => {
        const now = Date.now();
        for (const [el, run] of agentApprovalClocks) if (!run(now)) agentApprovalClocks.delete(el);
        agentApprovalClockTimer = agentApprovalClocks.size ? setTimeout(tick, 1000) : null;
    };
    agentApprovalClockTimer = setTimeout(tick, 1000);
}

function agentBindConfirmCountdowns(root, state) {
    root.querySelectorAll('[data-agent-approval-countdown]').forEach(element => {
        const id = element.getAttribute('data-agent-approval-countdown');
        const pending = state.pendingConfirms.get(id);
        if (pending) agentTrackConfirmCountdown(element, pending, () => state.pendingConfirms.get(id) === pending);
    });
}

const AGENT_EXPORT_SKIP_REASONS = new Map([
    ['unindexed', 'Unindexed'], ['not_in_project', 'NotInProject'],
    ['file_unavailable', 'Unavailable'], ['trashed', 'Trashed'],
]);

function agentExportApprovalPreview(confirmation) {
    if (confirmation.tool !== 'media.export') return null;
    const preview = confirmation.params?.export_preview;
    if (!preview || typeof preview.source !== 'string' || !preview.source.trim()
        || !Number.isSafeInteger(preview.entry_count) || preview.entry_count < 0
        || !Number.isSafeInteger(preview.total_bytes) || preview.total_bytes < 0
        || !Array.isArray(preview.examples) || !preview.examples.every(name => typeof name === 'string' && name.trim())
        || !Array.isArray(preview.skipped) || !preview.skipped.every(item => typeof item?.reason === 'string'
            && item.reason.trim() && ((typeof item.asset_id === 'string' && item.asset_id.trim())
                || (item.asset_id === null && item.reason === 'unindexed')))) return null;
    return {
        source: trf('smart.agentApprovalExportSource', { source: preview.source }),
        totals: trf('smart.agentApprovalExportTotals', { count: preview.entry_count, bytes: preview.total_bytes.toLocaleString() }),
        names: preview.examples.slice(0, 3),
        skippedCount: trf('smart.agentApprovalExportSkipped', { count: preview.skipped.length }),
        skips: preview.skipped.map(item => {
            const known = AGENT_EXPORT_SKIP_REASONS.get(item.reason);
            return trf('smart.agentApprovalExportReason', {
                asset: item.asset_id ?? tr('smart.agentApprovalExportUnknownAsset'),
                reason: known ? tr('smart.agentApprovalExportSkip' + known) : item.reason,
            });
        }),
    };
}

function agentVideoApprovalMessage(confirmation) {
    if (confirmation.tool === 'video.quota.reset') {
        const quota = confirmation.params?.video_quota;
        if (Number.isSafeInteger(quota?.limit) && quota.limit > 0 && Number.isSafeInteger(quota.used) && quota.used >= quota.limit) {
            return [trf('smart.agentApprovalVideoQuotaExhausted', { used: quota.used, limit: quota.limit }),
                tr('smart.agentApprovalVideoQuotaResetImpact')].join('\n');
        }
    }
    if (confirmation.tool !== 'video.generate') return null;
    const video = confirmation.params?.video;
    // Render only public, effective fields. Incomplete previews use the server's descriptive message.
    const hasText = value => typeof value === 'string' && Boolean(value.trim());
    const duration = video?.duration;
    if (!video || ![video.provider_name, video.model, video.prompt, video.resolution, video.aspect_ratio].every(hasText)
        || (typeof duration !== 'number' && !hasText(duration)) || !Number.isFinite(Number(duration)) || Number(duration) <= 0
        || typeof video.generate_audio !== 'boolean' || video.count !== 1 || video.possible_charge !== true
        || !Array.isArray(video.references) || video.references.length > 1
        || !video.references.every(ref => ref?.role === 'first_frame' && hasText(ref.name))) return null;
    const field = (label, value) => trf('smart.agentApprovalVideoField', { label: tr(label) }).replace('{value}', () => String(value));
    const ref = video.references[0];
    return [
        field('smart.videoPlatform', video.provider_name), field('smart.videoModel', video.model),
        field('smart.videoDurationTip', video.duration), field('smart.videoResolution', video.resolution),
        field('smart.videoAspect', video.aspect_ratio),
        field('smart.agentApprovalVideoAudio', tr(video.generate_audio ? 'smart.agentApprovalVideoOn' : 'smart.agentApprovalVideoOff')),
        ref ? field('smart.agentApprovalVideoFirstFrame', ref.name) : tr('smart.agentApprovalVideoNoReferences'),
        ...(video.prior_possible_charge === true ? [tr('smart.agentApprovalVideoPriorCharge')] : []),
        trf('smart.agentApprovalVideoCharge', { count: video.count }), field('smart.promptLabel', video.prompt),
    ].join('\n');
}

function agentDismissConfirmModal(state) {
    const owner = state.confirmModalOwner;
    if (!owner) return;
    state.confirmModalOwner = null;
    if (agentConfirmDialogOwner !== owner) return;
    agentConfirmDialogOwner = null;
    // Another feature may already have taken over the shared dialog (#389).
    if (owner.backdrop?.isConnected !== false) window.ffDialog?.close?.();
}

function agentOpenConfirmModal(nodeId, state, confirmation) {
    // Structured approvals must never fall through to a generic whole-batch modal (#412).
    if (agentCanvasWriteLocked() || agentHasPreparedBatch(confirmation) || agentIsReadonly(state) || state._applyingReplay || !window.ffDialog?.askDecision
        || state.pendingConfirms.get(confirmation.confirm_id) !== confirmation || confirmation.sending
        || state.shownConfirms.has(confirmation.confirm_id)) return;
    const projectId = state.projectId;
    const owned = agentBatchViewOwner(nodeId, projectId, state);
    state.shownConfirms.add(confirmation.confirm_id);
    const owner = { id: confirmation.confirm_id, backdrop: null };
    agentConfirmDialogOwner = state.confirmModalOwner = owner;
    const inputWasFocused = document.activeElement?.getAttribute?.('data-agent-tui-input') === nodeId;
    const preview = agentExportApprovalPreview(confirmation);
    const previewLines = preview ? [preview.source, preview.totals,
        ...(preview.names.length ? [tr('smart.agentApprovalExportExamples'), ...preview.names] : []),
        preview.skippedCount, ...preview.skips] : [];
    const imageSpecs = agentOrdinaryImageSpecLines(confirmation);
    const message = agentVideoApprovalMessage(confirmation) ?? confirmation.message;
    const timed = agentConfirmDeadline(confirmation) !== null;
    const presence = agentConfirmPendingCopy(confirmation);
    const exportImpact = confirmation.tool === 'media.export' ? tr('smart.agentApprovalExportImpact') : '';
    const decision = window.ffDialog.askDecision({
        // Live approval rendering can replace the focused composer while the dialog is open.
        restoreFocus: inputWasFocused ? () => owned() ? agentNodeRefsInput(nodeId) : null : undefined,
        title: tr('smart.agentApprovalTitle'),
        message: [agentConfirmLabel(confirmation), message, ...previewLines, ...imageSpecs, exportImpact, timed ? '' : presence].filter(Boolean).join('\n'),
        statusText: timed ? presence : undefined,
        scrollMessage: AGENT_VIDEO_CONFIRM_TOOLS.has(confirmation.tool) || imageSpecs.length > 0
            || ['plan.apply', 'generate.request_batch', 'generate.retry', 'media.export'].includes(confirmation.tool),
        confirmText: tr('smart.agentApprovalApprove'), cancelText: tr('smart.agentApprovalReject'), danger: true,
    });
    const backdrop = document.body?.children[document.body.children.length - 1];
    if (backdrop?.className === 'ff-dialog-backdrop') {
        owner.backdrop = backdrop;
        if (timed) agentTrackConfirmCountdown(backdrop.querySelector('[data-ff-dialog-status]'), confirmation,
            () => state.confirmModalOwner === owner && state.pendingConfirms.get(owner.id) === confirmation);
    }
    decision.then(value => {
        if (state.confirmModalOwner !== owner) return;
        state.confirmModalOwner = null;
        if (agentConfirmDialogOwner !== owner) return;
        agentConfirmDialogOwner = null;
        if (!owned()) return;
        if (value !== null && state.pendingConfirms.get(owner.id) === confirmation) {
            sendAgentConfirm(nodeId, projectId, value, confirmation);
        }
        agentOfferPendingLayoutConfirmModal(nodeId, state);
    });
}

function agentOfferPendingLayoutConfirmModal(nodeId, state) {
    // Don't replace another approval or flash a gate that ends in the same catch-up batch (#531).
    if (agentConfirmDialogOwner || state._batchHistory || state._replayInFlight || state.historyBlocked || state.closing || agentIsReadonly(state)) return;
    const next = Array.from(state.pendingConfirms.values()).find(c => agentIsLayoutConfirmId(c.confirm_id)
        && !c.sending && !state.shownConfirms.has(c.confirm_id));
    if (next) agentOpenConfirmModal(nodeId, state, next);
}

function agentOfferPendingConfirmModal(nodeId, state) {
    if (!agentConfirmDialogOwner && state.confirm?.tool === 'generate.retry') agentOpenConfirmModal(nodeId, state, state.confirm);
    agentOfferPendingLayoutConfirmModal(nodeId, state);
}

function agentStopConfirmDecisions(state) {
    for (const confirmation of state.pendingConfirms.values()) confirmation.decisionRequest?.cancel();
}

function sendAgentVerifiedDecision(nodeId, projectId, state, confirmation, approved) {
    if (agentCanvasWriteLocked() || confirmation.sending) return;
    const confirmId = confirmation.confirm_id;
    const video = confirmId.startsWith('video-confirm-');
    if (video !== AGENT_VIDEO_CONFIRM_TOOLS.has(confirmation.tool)) return;
    const owned = agentBatchViewOwner(nodeId, projectId, state);
    const controller = new AbortController();
    const pending = () => owned() && state.pendingConfirms.get(confirmId) === confirmation;
    let httpInFlight = false;
    let resolved = false;
    const release = () => {
        delete confirmation.sending;
        delete confirmation.decisionRequest;
    };
    const cancel = () => {
        clearTimeout(timer);
        controller.abort();
        release();
    };
    const settle = () => {
        // A verified resolution can retire the card before the HTTP receipt arrives.
        resolved = true;
        if (!httpInFlight) clearTimeout(timer);
        release();
    };
    const unverified = error => {
        cancel();
        if (!pending()) return;
        confirmation.decisionIssue = [401, 403].includes(error?.status) ? 'smart.agentApprovalNoAccess'
            : 'smart.agentApprovalUnverified';
        replayAgentEvents(nodeId, state);
        renderAgentNode(nodeId);
    };
    const timer = setTimeout(unverified, 12000);
    confirmation.sending = true;
    confirmation.decisionIssue = '';
    confirmation.decisionRequest = { cancel, settle };
    renderAgentNode(nodeId);
    const decision = { confirm_id: confirmId, approved };
    // Batch retries and video decisions require scoped HTTP even with a connected socket.
    const scopedHttp = video || confirmId.startsWith('confirm-batch-retry-');
    if (!scopedHttp && state.socket && state.socket.readyState === WebSocket.OPEN) {
        try { state.socket.send(JSON.stringify({ type: 'confirm', ...decision })); }
        catch (_) { /* #348: a failed socket write is unverified, not a rejection. */ unverified(); }
        return;
    }
    const path = `${agentBatchNodePath(nodeId)}/confirm`;
    const requestDecision = async () => {
        if (!video) return agentBatchRequest(projectId, path, decision, controller.signal);
        // Fetch only after an explicit decision; approval events and replay never carry credentials.
        const token = await agentBatchRequest(projectId, `${path}/${encodeURIComponent(confirmId)}/token`, undefined, controller.signal);
        if (!pending() || controller.signal.aborted) return;
        if (typeof token?.decision_token !== 'string' || !token.decision_token.trim()) throw new Error('缺少确认凭据');
        return agentBatchRequest(projectId, path, { ...decision, decision_token: token.decision_token }, controller.signal);
    };
    httpInFlight = true;
    return requestDecision().then(data => {
        if (!pending() || controller.signal.aborted) return;
        if (data?.ok !== true || data.confirm_id !== confirmId || data.approved !== approved) unverified();
        else {
            confirmation.decisionIssue = 'smart.agentApprovalSubmitted';
            replayAgentEvents(nodeId, state);
            renderAgentNode(nodeId);
        }
    }).catch(error => {
        if (pending() && !controller.signal.aborted) unverified(error);
    }).finally(() => {
        httpInFlight = false;
        if (resolved) clearTimeout(timer);
    });
}

// Resolving one gate must not discard another pending card (#487, #531).
function agentResolveConfirmation(state, confirmId) {
    if (typeof confirmId !== 'string' || !confirmId) return false;
    state.resolvedConfirms.add(confirmId);
    const confirmation = state.pendingConfirms.get(confirmId);
    if (!confirmation) return false;
    if (state.confirmModalOwner?.id === confirmId) agentDismissConfirmModal(state);
    if (state.batchEditor?.confirmation.confirm_id === confirmId) state.batchEditor.dialog.close();
    confirmation.decisionRequest?.settle();
    state.pendingConfirms.delete(confirmId);
    if (state.confirm === confirmation) state.confirm = Array.from(state.pendingConfirms.values()).at(-1) || null;
    if (!state.confirm && state.status === 'waiting_confirm') state.status = 'busy';
    return true;
}

const AGENT_APPROVAL_END = Object.freeze({
    rejected: 'smart.agentApprovalRejected', stopped: 'smart.agentApprovalStopped',
    session_ended: 'smart.agentApprovalSessionEnded', empty_batch: 'smart.agentApprovalEmpty',
});

const AGENT_LAYOUT_APPROVAL_END = Object.freeze({
    turn_ended: 'smart.agentApprovalTurnEnded', canvas_changed: 'smart.agentApprovalCanvasChanged',
});

function agentAppendConfirmOutcome(state, confirmation, event, batch, expired = false) {
    const approvedKey = batch?.stage === 'select' ? 'smart.agentApprovalSelected' : 'smart.agentApprovalApproved';
    const reason = typeof event.reason === 'string' ? event.reason : '';
    const scopedLayout = agentIsLayoutConfirmId(confirmation.confirm_id);
    const reasons = scopedLayout && Object.hasOwn(AGENT_LAYOUT_APPROVAL_END, reason)
        ? AGENT_LAYOUT_APPROVAL_END : AGENT_APPROVAL_END;
    const known = Object.hasOwn(reasons, reason);
    const key = event.approved === true ? approvedKey : expired ? 'smart.agentApprovalExpired' : known ? reasons[reason]
        : !reason && event.approved === false ? 'smart.agentApprovalRejected' : 'smart.agentApprovalEnded';
    const label = agentConfirmLabel(confirmation, { expiredLayout: key === AGENT_LAYOUT_APPROVAL_END.turn_ended });
    agentAppendMessage(state, { role: 'system', text: [tr(key), label].filter(Boolean).join(' · '),
        confirmReason: event.approved !== true && !known && !expired ? reason : '',
        ...(scopedLayout ? { layoutConfirmId: event.confirm_id } : {}),
        ...(expired ? { expiredConfirmId: event.confirm_id } : {}) });
}

function sendAgentConfirm(nodeId, projectId, approved, expected) {
    if (agentCanvasWriteLocked()) return;
    const state = getAgentTuiState(nodeId);
    const confirmation = expected || state.confirm;
    if (agentIsReadonly(state) || !confirmation || state.pendingConfirms.get(confirmation.confirm_id) !== confirmation) return;
    const confirmId = confirmation.confirm_id;
    // Browser WebSockets cannot carry the project header required by batch decisions (#487).
    if (confirmation.tool !== 'generate.retry' && !AGENT_VIDEO_CONFIRM_TOOLS.has(confirmation.tool) && confirmId.startsWith('batch-confirm-')) {
        if (confirmation.sending) return;
        const batch = agentBatchSnapshot(confirmation);
        const decision = { confirm_id: confirmId, approved };
        if (batch) {
            const draft = agentBatchDraft(state, batch);
            if (draft.mutating || draft.stale) return;
            decision.snapshot_sha256 = batch.preview.snapshot_sha256;
            if (approved) {
                decision.approved_item_ids = agentBatchSelected(batch, draft).map(row => row.item_id);
                if (!decision.approved_item_ids.length) return;
            }
        } else if (agentHasPreparedBatch(confirmation)) return;
        confirmation.sending = true;
        const owned = agentBatchViewOwner(nodeId, projectId, state);
        const current = () => owned() && state.pendingConfirms.get(confirmId) === confirmation;
        renderAgentNode(nodeId);
        return agentBatchRequest(projectId, `${agentBatchNodePath(nodeId)}/confirm`, decision).then(data => {
            if (data?.ok !== true || data.confirm_id !== confirmId || data.approved !== approved) throw new Error('确认响应无效');
            if (!owned()) return;
            if (approved && batch) agentTrackBatchRecovery(nodeId, state, confirmation, batch);
            // A resolution or the following cautious gate can arrive before this receipt.
            if (!current()) return;
            if (batch) state.batchDrafts.delete(batch.id);
            agentResolveConfirmation(state, confirmId);
            agentAppendConfirmOutcome(state, confirmation, { approved }, batch);
            agentOfferPendingConfirmModal(nodeId, state);
            renderAgentNode(nodeId);
        }).catch(e => {
            if (!current()) return;
            if (batch && ['CONFIRM_STALE', 'PREFLIGHT_STALE'].includes(e.code)) agentBatchDraft(state, batch).stale = true;
            agentAppendMessage(state, { role: 'system', text: `⚠️ 确认未获接受回执：${e.message || e}` });
        }).finally(() => {
            delete confirmation.sending;
            if (current()) renderAgentNode(nodeId);
        });
    }
    return sendAgentVerifiedDecision(nodeId, projectId, state, confirmation, approved);
}

// Get status light + last line preview HTML for agent node card
// #220：卡片状态行和节点正文原来各写一遇 switch，两处会各自漏 case——
// retrying / crashed 就是卡片侧漏的，结果重试中和已崩溃都显示成「空闲」。
// 状态文案只留一份表；confirm 覆盖只在卡片侧（正文另有 confirm 区），
// 跟原来一致，不进这张表。
const AGENT_STATUS_PRESENTATION = {
    busy: { statusClass: 'agent-tui-status-busy', statusText: '运行中' },
    starting: { statusClass: 'agent-tui-status-connecting', statusText: '启动中' },
    stopping: { statusClass: 'agent-tui-status-busy', statusText: '等待停止' },
    connecting: { statusClass: 'agent-tui-status-connecting', statusText: '连接中' },
    retrying: { statusClass: 'agent-tui-status-busy', statusText: '重试中' },
    error: { statusClass: 'agent-tui-status-error', statusText: '错误' },
    crashed: { statusClass: 'agent-tui-status-error', statusText: '已崩溃' },
    disconnected: { statusClass: 'agent-tui-status-disconnected', statusText: '已断开' },
    stopped: { statusClass: 'agent-tui-status-idle', statusText: '已停止' },
    // #280：连接失败三态（启动失败可见 + 退避中 + 触顶停止）
    failed: { statusClass: 'agent-tui-status-error', statusText: '启动失败' },
    reconnecting: { statusClass: 'agent-tui-status-disconnected', statusText: '重连中' },
    reconnect_stopped: { statusClass: 'agent-tui-status-error', statusText: '重连停止' },
};
const AGENT_STATUS_IDLE = { statusClass: 'agent-tui-status-idle', statusText: '就绪' };

function agentStatusPresentation(state) {
    return AGENT_STATUS_PRESENTATION[state && state.status] || AGENT_STATUS_IDLE;
}

// #284：Agent 回复里的 MEDIA: 行。旧写法「MEDIA:/media/generated_image_*.png」会 404：
// StaticFiles 实际挂载 /output 与 /assets（main.py:1180-1182），生成目录
// OUTPUT_OUTPUT_DIR=ASSETS_DIR/output（main.py:1090）→ 可服务前缀 /assets/output/。
// #564：全局 output 路径不能证明项目归属，只渲染成可点击链接，不自动加载。
function normalizeAgentMediaUrl(raw){
    const file = String(raw || '').trim();
    if (/^\/media\//i.test(file)) return '/assets/output/' + file.slice(7);
    if (/^\//.test(file) || /^https?:/i.test(file)) return file;
    const served = /[\\/](?:assets[\\/])?output[\\/]([^\\/]+)$/.exec(file);
    if (served && (/^[A-Za-z]:[\\/]/.test(file) || !/^[A-Za-z][\w+.-]*:/.test(file))) {
        return '/assets/output/' + served[1];
    }
    if (/^[A-Za-z][\w+.-]*:/.test(file) || file.includes('/')) return file;
    return /^[\w.-]+\.[\w-]+$/.test(file) ? '/assets/output/' + file : '';
}

const AGENT_MARKDOWN_FENCE = /^(`{3,})[ \t]*([A-Za-z0-9+#._-]*)[ \t]*$/;
function splitAgentMediaLines(text){
    // MEDIA: is a separate event only outside a matching Markdown fence.
    const segments = [];
    let lines = [];
    let fenceLength = 0;
    const flush = () => {
        if (lines.some(line => line.trim())) segments.push({ text: lines.join('\n'), media: [] });
        lines = [];
    };
    for (const line of String(text || '').split(/\r?\n/)) {
        const match = !fenceLength && /^\s*MEDIA:\s*(\S.*)$/.exec(line);
        if (match) {
            flush();
            segments.push({ text: '', media: match[1].split(/\s+/).map(t => t.replace(/^MEDIA:/i, '')).filter(Boolean) });
        } else {
            lines.push(line);
            const fence = AGENT_MARKDOWN_FENCE.exec(line);
            if (fence && !fenceLength) fenceLength = fence[1].length;
            else if (fence && !fence[2] && fence[1].length >= fenceLength) fenceLength = 0;
        }
    }
    flush();
    return segments;
}

function agentMediaThumbsHtml(urls){
    if (!urls.length) return '';
    const projectId = agentProjectId();
    const prefix = `/api/project-library/${encodeURIComponent(projectId)}/media/`;
    return urls.map((raw) => {
        const label = escapeHtml(raw);
        const src = normalizeAgentMediaUrl(raw);
        if (!src) return label;
        let url;
        try { url = new URL(src, location.origin); }
        catch (_error) { return label; }
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return label;
        const link = html => `<a href="${escapeAttr(url.href)}" target="_blank" rel="noopener noreferrer">${html}</a>`;
        // #564: only the current project's file and preview routes can initiate a request on render.
        const mediaPath = url.pathname.startsWith(prefix) ? url.pathname.slice(prefix.length) : '';
        if (!projectId || url.origin !== location.origin || mediaPath === 'unused'
            || !/^[A-Za-z0-9._-]{1,200}(?:\/preview)?$/.test(mediaPath)) return link(label);
        const srcAttr = escapeAttr(url.pathname + url.search);
        return `<span class="agent-tui-media-thumb">${link(`<img src="${srcAttr}" loading="lazy" alt="agent media" onerror="this.closest('.agent-tui-media-thumb').style.display='none'">`)}</span>`;
    }).join(' ');
}

function renderAgentAssistantHtml(text){
    return splitAgentMediaLines(text)
        .map((seg) => renderMarkdown(seg.text) + agentMediaThumbsHtml(seg.media))
        .join('');
}

const AGENT_APPROVAL_ACTIONS = new Map([
    ['canvas.delete_node', 'Delete'], ['canvas.update_node', 'Update'], ['canvas.batch_edit', 'BatchEdit'],
    ['canvas.disconnect', 'Disconnect'], ['canvas.delete_edge', 'Disconnect'], ['canvas.edit_crop', 'Crop'],
    ['canvas.edit_rotate', 'Rotate'], ['canvas.edit_flip', 'Flip'], ['canvas.edit_outpaint', 'Outpaint'], ['canvas.edit_erase', 'Erase'],
    ['generate.trigger', 'Generate'], ['generate.request_batch', 'GenerateBatch'], ['generate.retry', 'Retry'],
    ['media.delete', 'DeleteMedia'], ['media.upload', 'UploadMedia'], ['media.export', 'ExportMedia'],
    ['video.generate', 'VideoGenerate'], ['video.quota.reset', 'VideoQuotaReset'],
    ['plan.apply', 'Plan'], ['ops.undo', 'Undo'],
]);
function agentExpiredLayoutAction(name) {
    const approvalKey = `smart.agentApprovalLayoutAction.${name}`;
    const approvalLabel = tr(approvalKey);
    if (approvalLabel !== approvalKey) return approvalLabel;
    const toolKey = `smart.agentToolLabel.${name}`;
    const toolLabel = tr(toolKey);
    return toolLabel === toolKey ? tr('smart.agentApprovalLayoutOperation') : toolLabel;
}
function agentConfirmLabel(confirmation, { expiredLayout = false } = {}) {
    const name = String(confirmation.tool || '');
    const known = AGENT_APPROVAL_ACTIONS.get(name);
    const action = expiredLayout ? agentExpiredLayoutAction(name)
        : known ? tr('smart.agentApprovalAction' + known) : name || tr('smart.agentApprovalTitle');
    const ids = Array.isArray(confirmation.target_node_ids) ? confirmation.target_node_ids : [];
    const targets = [...new Set(ids.filter(id => typeof id === 'string' && id))].map(id =>
        canvasState.nodes.find(node => node.id === id)?.title || id);
    return [action, ...targets].join(' · ');
}

const agentConfirmTitle = { prefix: '' };
function agentSyncConfirmTitle() {
    if (typeof document === 'undefined' || typeof document.title !== 'string') return;
    const pending = Array.from(agentTuiState.values()).reduce((count, state) =>
        count + (agentIsReadonly(state) ? (state.hostViews.get(state.activeHost)?.pendingConfirms.size || 0) : state.pendingConfirms.size), 0);
    const prefix = pending ? `[${trf('smart.agentApprovalCount', { count: pending })}] ` : '';
    const mark = document.title.startsWith('(✓) ') ? '(✓) ' : '';
    const current = document.title.slice(mark.length);
    const base = agentConfirmTitle.prefix && current.startsWith(agentConfirmTitle.prefix)
        ? current.slice(agentConfirmTitle.prefix.length) : current;
    agentConfirmTitle.prefix = prefix;
    if (document.title !== mark + prefix + base) document.title = mark + prefix + base;
}

function agentApprovalBadge(nodeId) {
    const state = agentTuiState.get(nodeId);
    const active = state && (agentIsReadonly(state) ? state.hostViews.get(state.activeHost) : state);
    const count = active?.pendingConfirms.size || 0;
    if (!count) return '';
    return `<span class="agent-approval-badge" aria-label="${escapeAttr(trf('smart.agentApprovalCount', { count }))}">${count}</span>`;
}

function agentPendingConfirmationHtml(nodeId, state, c, readonly) {
    const batch = agentBatchSnapshot(c);
    const timer = agentConfirmDeadline(c) ? ` data-agent-approval-countdown="${escapeAttr(c.confirm_id)}" role="timer"` : '';
    const label = `<div class="agent-approval-label"><strong>${escapeHtml(agentConfirmLabel(c))}</strong>
        <span${timer}>${escapeHtml(agentConfirmPendingCopy(c))}</span>
        ${c.tool === 'media.export' ? `<span>${escapeHtml(tr('smart.agentApprovalExportImpact'))}</span>` : ''}</div>`;
    const body = batch ? agentBatchCard(nodeId, state, c, batch)
        : agentHasPreparedBatch(c) ? '<div class="agent-tui-confirm" role="status">缺少有效的批量预检快照，请重新预检。</div>'
            : agentOrdinaryConfirmationHtml(nodeId, c, readonly);
    return `<div class="agent-approval-gate" data-agent-approval-id="${escapeAttr(c.confirm_id)}">${label}${body}</div>`;
}

function agentOrdinaryConfirmationHtml(nodeId, confirmation, readonly) {
    const locked = readonly || confirmation.sending ? ' disabled' : '';
    const message = agentVideoApprovalMessage(confirmation) ?? (confirmation.message || tr('smart.agentApprovalPrompt'));
    const multiline = confirmation.tool === 'plan.apply' || confirmation.tool === 'media.export' || AGENT_VIDEO_CONFIRM_TOOLS.has(confirmation.tool);
    const imageSpecs = agentOrdinaryImageSpecLines(confirmation).map(line => `<div>${escapeHtml(line)}</div>`).join('');
    const preview = agentExportApprovalPreview(confirmation);
    const list = items => `<ul>${items.map(item => `<li>${escapeHtml(item)}</li>`).join('')}</ul>`;
    const previewHtml = preview ? `<div class="agent-export-preview">
        <p>${escapeHtml(preview.source)}</p><p>${escapeHtml(preview.totals)}</p>
        ${preview.names.length ? `<p>${escapeHtml(tr('smart.agentApprovalExportExamples'))}</p>${list(preview.names)}` : ''}
        ${preview.skips.length ? `<details${preview.skips.length <= 3 ? ' open' : ''}><summary>${escapeHtml(preview.skippedCount)}</summary>${list(preview.skips)}</details>`
            : `<p>${escapeHtml(preview.skippedCount)}</p>`}
    </div>` : '';
    return `<div class="agent-tui-confirm" data-agent-confirm="${escapeAttr(nodeId)}">
        <div class="agent-tui-confirm-message${multiline ? ' agent-tui-confirm-plan' : ''}">${agentIco('triangle-alert')} ${escapeHtml(message)}</div>
        ${imageSpecs ? `<div class="agent-batch-summary">${imageSpecs}</div>` : ''}
        ${previewHtml}${confirmation.decisionIssue ? `<p class="agent-batch-notice" role="status">${escapeHtml(tr(confirmation.decisionIssue))}</p>` : ''}
        <div class="agent-tui-confirm-buttons">
            <button type="button" class="agent-tui-confirm-btn agent-tui-confirm-approve" data-agent-confirm-approve="${escapeAttr(confirmation.confirm_id)}"${locked}>${escapeHtml(tr('smart.agentApprovalApprove'))}</button>
            <button type="button" class="agent-tui-confirm-btn agent-tui-confirm-reject" data-agent-confirm-reject="${escapeAttr(confirmation.confirm_id)}"${locked}>${escapeHtml(tr('smart.agentApprovalReject'))}</button>
        </div>
    </div>`;
}

function agentCardStatusHtml(nodeId) {
    const state = agentTuiState.get(nodeId);
    if (!state) {
        return `<span class="agent-card-status ${AGENT_STATUS_IDLE.statusClass}" role="status">${AGENT_STATUS_IDLE.statusText}</span>`;
    }
    
    // Determine status class and text
    let { statusClass, statusText } = agentStatusPresentation(state);
    
    // Waiting for confirmation overrides other statuses
    if (state.confirm) {
        statusClass = 'agent-tui-status-busy';
        statusText = escapeHtml(trf('smart.agentApprovalCount', { count: state.pendingConfirms.size }));
    }
    
    // Get last message/activity for preview
    let lastLine = '';
    if (state.messages && state.messages.length > 0) {
        const lastMsg = state.messages[state.messages.length - 1];
        lastLine = lastMsg.text ? lastMsg.text.slice(0, 40) : '';
        if (lastMsg.text && lastMsg.text.length > 40) lastLine += '…';
    } else if (state.toolActivities && state.toolActivities.size > 0) {
        const lastActivity = [...state.toolActivities.values()].pop();
        if (lastActivity) {
            lastLine = `${lastActivity.name}(${lastActivity.status})`;
        }
    }
    
    const previewHtml = lastLine ? `<span class="agent-card-preview">${escapeHtml(lastLine)}</span>` : '';
    return `<span class="agent-card-status ${statusClass}" role="status">${statusText}</span>${previewHtml}`;
}

function agentNativeDiagnosticHtml(rawDetail) {
    return rawDetail ? `<details class="agent-tui-native-diagnostic"><summary>${escapeHtml(tr('smart.agentRuntimeNativeDetail'))}</summary><span>${escapeHtml(rawDetail)}</span></details>` : '';
}

function agentReconnectBannerHtml(state) {
    const disconnected = !agentSocketInFlight(state) && (state.retryCount > 0 || state.status === 'disconnected');
    const issue = state.runtimeIssue;
    const canRestart = !agentIsReadonly(state) && state.hostRunning === false && state.hostBusy !== true && !state.stopPending && !state.confirm;
    const reconnect = disconnected && !agentIsReadonly(state);
    const action = (name, key, disabled = false) => `<button type="button" class="agent-tui-btn agent-tui-btn-retry" data-agent-runtime-action="${name}"${disabled ? ' disabled' : ''}>${escapeHtml(tr(`smart.agentRuntime${key}`))}</button>`;
    const banner = (kind, title, detail, hint, buttons, rawDetail = '') => `<div class="agent-tui-error-banner agent-tui-runtime-${kind}" role="${kind === 'error' ? 'alert' : 'status'}"><div class="agent-tui-error-banner-text">${escapeHtml(title)}${detail ? `<br>${escapeHtml(detail)}` : ''}${hint ? `<br>${escapeHtml(hint)}` : ''}${agentNativeDiagnosticHtml(rawDetail)}</div>${buttons}</div>`;
    const retry = reconnect ? action('reconnect', 'Reconnect') : '';
    const restart = canRestart ? action('restart', state.restartPending ? 'Restarting' : 'Restart', state.restartPending) : '';
    const tries = String(state.retryCount);
    const transport = disconnected ? banner('connection', tr(state.reconnectStopped ? 'smart.agentRuntimeReconnectStopped' : 'smart.agentRuntimeBackoff')
        .replace('{count}', tries).replace('{seconds}', String(Math.max(1, Math.round(agentReconnectDelayMs(state.retryCount) / 1000)))), '', '', retry) : '';
    const host = state.activeHost === 'codex' ? 'Codex' : 'Pi';
    const hint = issue && (issue.kind === 'Model' ? tr('smart.agentRuntimeModelHelp') : (issue.kind === 'Start' || issue.kind === 'Crash')
        ? tr('smart.agentRuntimeHostHelp').replace('{host}', host) : '');
    const failure = issue && !issue.dismissed ? banner('error', tr(`smart.agentRuntime${issue.kind}`), issue.detail,
        [issue.exitCode != null && tr('smart.agentRuntimeExitCode').replace('{code}', String(issue.exitCode)), hint,
            // #548: a rejected prompt never started a turn, so there is nothing to stop.
            state.hostRunning === true && !state.stopPending && !issue.promptRejected && tr('smart.agentRuntimeStopFirst')].filter(Boolean).join(' · '),
        restart + action('dismiss-issue', 'Dismiss'), issue.rawDetail) : (restart ? banner('connection', tr('smart.agentRuntimeStopped'), '', '', restart) : '');
    const note = state.runtimeNotice;
    const notice = note ? banner(note.level, tr(note.level === 'warning' ? 'smart.agentRuntimeWarning' : 'smart.agentRuntimeNotice'),
        note.detail, '', action('dismiss-notice', 'Dismiss'), note.rawDetail) : '';
    return transport + failure + notice;
}

function agentMessageForkAnchors(messages) {
    // Local neighbors provide context only. Pi's fork-messages exposes no timestamps or
    // assistant IDs; only an explicit selection from its native list can supply an ID.
    const anchors = new Map();
    let priorUser = false;
    const replies = [];
    for (const msg of messages) {
        if (msg.role === 'user') {
            const accepted = (msg.delivery === undefined || msg.delivery === 'accepted') && msg.text.trim();
            if (accepted && priorUser) for (const reply of replies) anchors.set(reply, msg);
            replies.length = 0;
            priorUser = accepted;
        } else if (msg.role === 'assistant' && priorUser) replies.push(msg);
    }
    return anchors;
}

function agentSessionForkDisabled(state) {
    if (agentIsReadonly(state)) return '只读会话不能分叉';
    if (state.viewHost !== 'pi') return '仅 Pi 宿主支持分叉';
    if (agentParametersLocked(state)) return '请等待当前操作结束后再分叉';
    return '';
}

function agentMessageForkDisabled(state, msg, hasAnchor) {
    const reason = agentSessionForkDisabled(state);
    if (reason) return reason;
    if (msg.streaming) return '请等待这条回复完成后再分叉';
    if (!msg.text.trim() || msg.diagnostic) return '这条消息没有可分叉的回复';
    if (!hasAnchor) return '缺少可确认的前后用户消息，无法从这条回复分叉';
    return '';
}

function agentMessageCopyDisabled(msg) {
    if (msg.streaming) return '请等待这条回复完成后再复制';
    if (!msg.text.trim()) return '没有可以复制的文本';
    if (!navigator.clipboard?.writeText) return '当前页面无法访问系统剪贴板，请选中文本手动复制';
    return '';
}

function agentMessageActions(state, message, hasAnchor) {
    return [
        ['复制', 'data-agent-msg-copy', agentMessageCopyDisabled(message), '复制回复原文'],
        ['从此分叉', 'data-agent-msg-fork', agentMessageForkDisabled(state, message, hasAnchor), '打开 Pi 选择器，手动选择这条回复之后的用户消息'],
    ];
}

function agentMessageActionsHtml(state, entry, hasAnchor) {
    const buttons = agentMessageActions(state, entry.message, hasAnchor).map(([label, attr, reason, hint]) =>
        `<button type="button" ${attr}="${escapeAttr(entry.key)}" title="${escapeAttr(reason || hint)}"${reason ? ' disabled' : ''}>${label}</button>`);
    return `<div class="agent-tui-msg-actions">${buttons.join('')}</div>`;
}

function finishAgentStreamingText(state, body, message) {
    const entry = state.timelineMessages?.get(message);
    if (!entry) return;
    const reply = body.querySelector(`[data-agent-entry-key="${entry.key}"] .agent-tui-msg-streaming`);
    if (!reply) return;
    reply.classList.remove('agent-tui-msg-streaming');
    for (const [, attr, reason, hint] of agentMessageActions(state, message, agentMessageForkAnchors(state.messages).has(message))) {
        const button = reply.querySelector(`[${attr}]`);
        if (button) { button.disabled = Boolean(reason); button.title = reason || hint; }
    }
}

function agentMessageBylineHtml(msg, date) {
    const author = msg.role === 'user' ? '你' : '<span class="agent-tui-msg-mark" aria-hidden="true">✳</span> 萤火';
    const time = date ? `<time datetime="${date.toISOString()}">${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}</time>` : '';
    return `<div class="agent-tui-msg-byline"><span>${author}</span>${time}</div>`;
}

function agentPresentationThread(nodeId, state) {
    const node = canvasState.nodes.find(item => item.id === nodeId);
    const session = node?.agentHostSessions?.[state.viewHost];
    // Runtime generation advances per Codex turn; only the thread/branch identifies the importer (#482).
    return JSON.stringify([state.viewHost, session?.extSessionId ?? node?.extSessionId ?? '', session?.current_branch ?? node?.current_branch ?? '']);
}

function agentPresentationOwner(nodeId, projectId, state, epoch, message, allowReadonly = false) {
    const project = agentProjectId(), host = state.viewHost;
    return (restoredView = false) => agentTuiState.get(nodeId) === state && (restoredView || state.viewEpoch === epoch) && !state.closing
        && (allowReadonly || (!agentIsReadonly(state) && message.presentationThread === agentPresentationThread(nodeId, state))) && state.viewHost === host
        && agentViewCanvasId() === projectId && agentProjectId() === project
        && message.presentationProject === project && message.presentationCanvas === projectId
        && canvasState.nodes.some(node => node.id === nodeId && isSmartAgentNode(node)
            && (allowReadonly || agentNodeHost(node) === host)) && state.messages.includes(message);
}

function agentPlanView(state, message) {
    const id = message.presentation.data.plan_id;
    if (!state.planPreviews.has(id)) state.planPreviews.set(id, { receipt: null, busy: '', attempted: false, error: '', notice: '', drafts: new Map(), serial: 0 });
    return state.planPreviews.get(id);
}

function agentPlanValidResult(result, committed = true) {
    return result && Array.isArray(result.groups) && Array.isArray(result.tasks) && Array.isArray(result.already_applied)
        && result.groups.every(group => typeof group?.group_id === 'string' && typeof group.section === 'string')
        && result.tasks.every(task => typeof task?.task_id === 'string' && typeof task.prompt_node === 'string' && typeof task.gen_node === 'string')
        && result.already_applied.every(id => typeof id === 'string')
        && (!committed || (typeof result.op_id === 'string' && result.op_id.length > 0
            && Array.isArray(result.touched_node_ids) && result.touched_node_ids.every(id => typeof id === 'string')));
}

function agentPlanValidApplication(application, generation) {
    if (!application || application.generation !== generation
        || !['ready', 'awaiting_confirmation', 'applied', 'unknown'].includes(application.state)) return false;
    const receipt = application.receipt;
    if (receipt !== null && (!receipt || !Number.isSafeInteger(receipt.generation) || receipt.generation < 1 || receipt.generation > generation
        || !['human', 'agent'].includes(receipt.applied_by) || !agentPlanValidResult(receipt.result))) return false;
    return (application.state !== 'applied' || receipt?.generation === generation)
        && (application.state !== 'awaiting_confirmation' || (typeof application.confirm_id === 'string' && application.confirm_id.length > 0));
}

function agentPlanCanRequestApply(view, nodeId) {
    const receipt = view.receipt;
    // Only a current manual GET supplies capability; presentations and native bindings do not (#484).
    return Boolean(view.authoritative && receipt?.apply_via === 'human_apply' && receipt.agent_node_id === nodeId
        && agentPlanValidApplication(receipt.application, receipt.generation));
}

function agentPlanApplicationHtml(view) {
    const application = view.application;
    if (!application) return '';
    const text = key => escapeHtml(tr(`smart.agentPlan${key}`));
    const error = application.error || view.applyError;
    const status = view.expired ? 'Expired' : application.state === 'requesting' ? 'Requesting'
        : application.state === 'awaiting_confirmation' ? 'AwaitingConfirmation'
        : application.state === 'unknown' ? 'Unknown'
        : application.state === 'applied' ? (error ? 'AppliedWithError' : 'Applied')
        : error?.code === 'PLAN_NOT_CONFIRMED' ? 'Declined' : 'Ready';
    let html = `<div class="agent-plan-notice" role="status">${text(status)}</div>`;
    if (!view.expired && application.state === 'awaiting_confirmation') html += `<div class="agent-plan-meta">${text('ConfirmationId')} <code>${escapeHtml(application.confirm_id)}</code></div>`;
    if (error) html += `<div class="agent-plan-error" role="alert">${escapeHtml([error.code, error.message, error.hint,
        error.details ? JSON.stringify(error.details) : ''].filter(Boolean).join(' · '))}</div>`;
    const receipt = application.receipt;
    const resultHtml = result => {
        let content = result.op_id ? `<div>${text('OperationId')} <code>${escapeHtml(result.op_id)}</code></div>` : '';
        content += `<ul>${result.groups.map(group => `<li>${escapeHtml(group.section)} · <code>${escapeHtml(group.group_id)}</code></li>`).join('')}
            ${result.tasks.map(task => `<li><code>${escapeHtml(task.task_id)}</code> · ${text('PromptNode')} <code>${escapeHtml(task.prompt_node)}</code> · ${text('EmptySlot')} <code>${escapeHtml(task.gen_node)}</code></li>`).join('')}</ul>`;
        if (result.already_applied.length) content += `<div>${text('ExistingTasks')} ${result.already_applied.map(id => `<code>${escapeHtml(id)}</code>`).join(' · ')}</div>`;
        return content;
    };
    if (receipt) html += `<details><summary>${text('Receipt')} ${receipt.generation} · ${escapeHtml(receipt.applied_by)}</summary>${resultHtml(receipt.result)}</details>`;
    if (view.noChanges) html += `<div role="status">${text('NoChanges')}</div>${resultHtml(view.noChanges)}`;
    return html;
}

function agentPlanIssueText(value, exclusion = false) {
    const raw = typeof value === 'string' ? value : JSON.stringify(value);
    let issue = value;
    if (typeof value === 'string') {
        try { issue = JSON.parse(value); } catch { return raw; }
    }
    if (!issue || typeof issue !== 'object' || Array.isArray(issue)) return raw;
    const labels = exclusion
        ? { video: 'ExcludedVideo', mask: 'ExcludedMask', no_remake: 'ExcludedNoRemake' }
        : { CONTINUATION_OR_NON_TASK_ROW: 'IssueContinuation', ANCHOR_OUT_OF_RANGE: 'IssueAnchor', NO_WORKBOOK_IMAGE: 'IssueNoImage', PROMPT_NEEDS_REVIEW: 'IssuePrompt' };
    const code = exclusion ? issue.skip_reason : issue.code;
    if (!Object.hasOwn(labels, code)) return raw;
    const where = typeof issue.source_row === 'string' || typeof issue.source_row === 'number' ? [String(issue.source_row)] : [];
    if (Number.isInteger(issue.column) && issue.column > 0) where.push(`${tr('smart.agentPlanColumn')} ${issue.column}`);
    return [...where, tr(`smart.agentPlan${labels[code]}`)].join(' · ');
}

function agentPlanHtml(message, readonly, state, nodeId) {
    const ref = message.presentation.data, view = agentPlanView(state, message), receipt = view.receipt;
    const live = !readonly && !message.presentationReadonly && message.presentation.state === 'presented'
        && message.presentationThread === agentPresentationThread(nodeId, state)
        && message.presentationProject === agentProjectId() && message.presentationCanvas === agentViewCanvasId() && !view.stale && !view.expired;
    const canApply = agentPlanCanRequestApply(view, nodeId), editable = live && canApply;
    const owner = escapeAttr(message.presentation.id), disabled = view.busy ? ' disabled' : '';
    const text = key => escapeHtml(tr(`smart.agentPlan${key}`));
    let html = `<div class="agent-plan-meta">${text('Reference')} ${escapeHtml(String(ref.generation))} · <code>${escapeHtml(ref.plan_id)}</code></div>`;
    if (receipt) {
        const { tasks, warnings, source } = receipt.preview;
        html += `<div class="agent-plan-summary"><span>${text('Current')} ${receipt.generation}</span><span>${tasks.filter(task => task.selected).length} / ${tasks.length} ${text('Selected')}</span></div>`;
        if (source?.name) html += `<div class="agent-plan-meta">${escapeHtml(source.name)}${source.sheet ? ` · ${escapeHtml(source.sheet)}` : ''}</div>`;
        const groups = new Map();
        tasks.forEach(task => { if (!groups.has(task.section)) groups.set(task.section, []); groups.get(task.section).push(task); });
        for (const [section, items] of groups) {
            html += `<section class="agent-plan-section"><h4>${escapeHtml(section)} <span>${items.length}</span></h4>`;
            for (const task of items) {
                const id = escapeAttr(task.task_id), attrs = `data-agent-plan-owner="${owner}"`;
                const draft = view.drafts.get(task.task_id) || {};
                html += `<div class="agent-plan-task"><label class="agent-plan-check">${editable
                    ? `<input type="checkbox" data-agent-plan-select="${id}" ${attrs}${task.selected ? ' checked' : ''}${disabled}>`
                    : `<span aria-label="${text(task.selected ? 'Selected' : 'NotSelected')}">${task.selected ? '☑' : '☐'}</span>`}<span>${escapeHtml(task.name)}</span></label>`;
                const rows = Array.isArray(task.source_rows) ? task.source_rows : [task.source_row];
                html += `<div class="agent-plan-meta">${text('SourceRow')} ${escapeHtml(rows.filter(row => row != null).join(', '))}</div>`;
                if (editable) {
                    const field = (name, label, value) => `<label>${text(label)}<input type="text" maxlength="200" value="${escapeAttr(value)}" data-agent-plan-draft="${id}" data-agent-plan-field="${name}" ${attrs}${disabled}></label>`;
                    html += `<details class="agent-plan-editor" data-agent-plan-editor="${id}" ${attrs}${draft.open ? ' open' : ''}><summary>${text('Edit')}</summary><div class="agent-plan-fields">`
                        + field('rename', 'Name', draft.rename ?? task.name) + field('set_section', 'Section', draft.set_section ?? task.section)
                        + `<label>${text('MergeInto')}<select data-agent-plan-draft="${id}" data-agent-plan-field="merge_into" ${attrs}${disabled}><option value="">${text('NoMerge')}</option>${tasks.filter(other => other.task_id !== task.task_id).map(other => `<option value="${escapeAttr(other.task_id)}"${draft.merge_into === other.task_id ? ' selected' : ''}>${escapeHtml(`${other.section} · ${other.name}`)}</option>`).join('')}</select></label>`
                        + `<div class="agent-plan-meta">${text('PreviewOnly')}</div><button type="button" data-agent-plan-save="${id}" ${attrs}${disabled}>${text('Save')}</button></div></details>`;
                }
                html += '</div>';
            }
            html += '</section>';
        }
        if (!tasks.length) html += `<div>${text('Empty')}</div>`;
        if (warnings.length) html += `<div class="agent-plan-warnings"><strong>${text('Warnings')}</strong><ul>${warnings.map(warning => `<li>${escapeHtml(agentPlanIssueText(warning))}</li>`).join('')}</ul></div>`;
        if (receipt.preview.excluded?.length) html += `<details><summary>${text('Excluded')} ${receipt.preview.excluded.length}</summary><ul>${receipt.preview.excluded.map(item => `<li>${escapeHtml(agentPlanIssueText(item, true))}</li>`).join('')}</ul></details>`;
    } else html += `<div role="status">${text(view.busy ? 'Loading' : 'NotLoaded')}</div>`;
    if (view.error) html += `<div class="agent-plan-error" role="alert">${text('Unconfirmed')} ${escapeHtml(view.error)}</div>`;
    // Application status owns expiry when present; a failed first read has no application payload.
    if (view.notice && (!view.expired || !view.application)) html += `<div class="agent-plan-notice" role="status">${escapeHtml(view.notice)}</div>`;
    if (view.busy && receipt) html += `<div role="status">${text(view.busy === 'save' ? 'Saving' : 'Loading')}</div>`;
    if (!live) html += `<div class="agent-plan-meta">${escapeHtml(tr('smart.agentPresentReadonly'))} · ${text('ReadCurrentOnly')}</div>`;
    html += agentPlanApplicationHtml(view);
    html += `<div class="agent-presentation-actions"><button type="button" data-agent-plan-refresh="${owner}"${disabled}>${text('Refresh')}</button>`;
    if (editable) html += `<button type="button" class="agent-presentation-primary" data-agent-plan-apply="${owner}"${view.busy || agentPlanDirty(view) || view.application?.state !== 'ready' || !receipt.preview.tasks.some(task => task.selected) ? ' disabled' : ''}>${text('ApplyRequest')}</button>`;
    return html + `</div><div class="agent-plan-meta">${text(canApply ? 'ApplyBoundary' : 'ApplyUnavailable')}</div>`;
}

function agentDiffOperationSummary(data) {
    const kinds = {node: 'Nodes', connection: 'Connections', media: 'Media'};
    const key = row => row && Object.hasOwn(kinds, row.entity) && typeof row.id === 'string' && row.id
        && Array.isArray(row.path) && row.path.every(segment => typeof segment === 'string')
        ? JSON.stringify([row.entity, row.id, row.path]) : '';
    let changes = data.changes;
    if (!Array.isArray(changes) && Array.isArray(data.before) && Array.isArray(data.after) && data.before.length === data.after.length) {
        const byKey = new Map(data.after.map(row => [key(row), row]));
        if (byKey.size !== data.after.length) return '';
        changes = data.before.map(row => ({...row, after: byKey.get(key(row))?.after}));
    }
    if (!Array.isArray(changes) || !changes.length) return '';
    const entities = new Map();
    for (const row of changes) {
        if (!key(row) || typeof row.before?.present !== 'boolean' || typeof row.after?.present !== 'boolean') return '';
        const entityKey = JSON.stringify([row.entity, row.id]);
        const action = row.path.length || row.before.present === row.after.present ? 'Updated'
            : row.after.present ? 'Added' : 'Removed';
        const existing = entities.get(entityKey);
        if (!existing || (existing.action === 'Updated' && !row.path.length)) entities.set(entityKey, {kind: kinds[row.entity], action});
    }
    const counts = new Map();
    for (const {kind, action} of entities.values()) {
        const group = `${action}:${kind}`;
        counts.set(group, (counts.get(group) || 0) + 1);
    }
    return Array.from(counts, ([group, count]) => {
        const [action, kind] = group.split(':');
        return trf('smart.agentPresentDiffPair', {action: tr(`smart.agentPresentDiff${action}`), count, entity: tr(`smart.agentPresentDiff${kind}`)});
    }).join(' · ');
}

function agentDiffPresentationHtml(message) {
    const p = message.presentation, data = p.data;
    const hasCount = value => Number.isSafeInteger(value) && value >= 0;
    let summary = '';
    if (data.source === 'preview') {
        const edits = Array.isArray(data.items) ? data.items.length : data.counts?.edits;
        summary = hasCount(edits) ? trf('smart.agentPresentDiffPreviewCounts', {edits}) : tr('smart.agentPresentDiffPreview');
    } else if (data.detail === 'summary') {
        const counts = data.counts;
        if (counts && ['changes', 'nodes', 'connections', 'media'].every(field => hasCount(counts[field]))) {
            summary = trf('smart.agentPresentDiffCounts', counts);
        }
    } else summary = agentDiffOperationSummary(data);
    summary ||= tr('smart.agentPresentDiffFallback');
    if (data.undone === true) summary += ` · ${tr('smart.agentPresentDiffUndone')}`;
    const note = data.detail === 'summary' ? `<div>${escapeHtml(tr('smart.agentPresentDiffSummary'))}</div>` : '';
    const title = [p.title, summary].filter(Boolean).join(' · ');
    // Even server-resolved diffs can contain user-authored values; never turn them into HTML or actions.
    // The disclosure shows only what the server sent and cannot execute or undo it.
    return `<div class="agent-tui-msg agent-tui-presentation agent-tui-diff" data-agent-presentation="${escapeAttr(p.id)}"><details data-agent-diff-details="${escapeAttr(p.id)}"${message.diffExpanded ? ' open' : ''}><summary title="${escapeAttr(title)}">${escapeHtml(summary)}</summary><pre>${escapeHtml(JSON.stringify(data, null, 2))}</pre>${note}</details></div>`;
}

function agentPresentationHtml(message, readonly, state, nodeId) {
    const p = message.presentation;
    const empty = `<div>${escapeHtml(tr('smart.agentPresentEmpty'))}</div>`;
    let content = '';
    if (p.kind === 'plan') {
        const steps = Array.isArray(p.data.steps) ? p.data.steps : [];
        content = p.data.source === 'plan_preview' && typeof p.data.plan_id === 'string' && Number.isInteger(p.data.generation) && p.data.generation > 0
            ? agentPlanHtml(message, readonly, state, nodeId)
            : `<div>${escapeHtml(tr('smart.agentPresentProposal'))}</div>`
                + (steps.length ? `<ol>${steps.map(step => `<li>${escapeHtml(step?.text || '')}</li>`).join('')}</ol>` : empty);
    } else if (p.kind === 'diff') {
        return agentDiffPresentationHtml(message);
    } else if (p.kind === 'question') {
        const questions = Array.isArray(p.data.questions) ? p.data.questions.filter(question => question && typeof question === 'object') : [];
        const editable = p.state === 'pending' && !readonly && !message.presentationReadonly
            && message.presentationThread === agentPresentationThread(nodeId, state)
            && message.presentationProject === agentProjectId() && message.presentationCanvas === agentViewCanvasId();
        content = questions.length ? questions.map(question => {
            const options = Array.isArray(question.options) ? question.options.filter(option => option && typeof option === 'object') : [];
            const chosen = message.presentationChoices?.[question.id] ?? question.recommended;
            // Do not let the browser silently substitute its first option after a chosen ID disappears.
            const missingChoice = options.some(option => option.id === chosen) ? '' : `<option value="" selected disabled>${escapeHtml(tr('smart.agentPresentChooseValid'))}</option>`;
            const choices = editable ? `<label class="agent-question-choice"><span>${escapeHtml(question.text || '')}</span><select data-agent-question-choice="${escapeAttr(question.id)}" data-agent-question-owner="${escapeAttr(p.id)}"${message.presentationSending ? ' disabled' : ''}>${missingChoice}${options.map(option => `<option value="${escapeAttr(option.id)}"${chosen === option.id ? ' selected' : ''}>${escapeHtml(option.text || '')}${option.id === question.recommended ? ` · ${escapeHtml(tr('smart.agentPresentRecommended'))}` : ''}</option>`).join('')}</select></label>` : `<div>${escapeHtml(question.text || '')}</div>`;
            return `<div class="agent-question">${choices}<ul>${options.map(option => `<li>${escapeHtml(option.text || '')}${option.id === question.recommended ? ` <small>${escapeHtml(tr('smart.agentPresentRecommended'))}</small>` : ''}${p.answers?.[question.id] === option.id ? ` <small>${escapeHtml(tr('smart.agentPresentSelected'))}</small>` : ''}</li>`).join('')}</ul></div>`;
        }).join('') : empty;
        const status = p.state === 'answered' ? tr('smart.agentPresentAnswered') : p.state === 'expired' ? tr('smart.agentPresentExpired') : tr('smart.agentPresentPending');
        content += `<div role="status">${escapeHtml(status)}</div>`;
        if (p.state === 'answered') content += `<div class="agent-plan-meta">${escapeHtml(tr('smart.agentPresentAnswerBoundary'))}</div>`;
        if (message.presentationSending) content += `<div role="status">${escapeHtml(tr('smart.agentPresentSending'))}</div>`;
        if (message.presentationError) content += `<div role="alert">${escapeHtml(tr('smart.agentPresentAnswerUnconfirmed'))} ${escapeHtml(message.presentationError)}</div>`;
        if (message.presentationDeliveryError) content += `<div role="alert">${escapeHtml(tr('smart.agentPresentDeliveryUnconfirmed'))} ${escapeHtml(message.presentationDeliveryError)}</div>`;
        else if (message.presentationRequestError && p.state === 'answered') content += `<div role="alert">${escapeHtml(tr('smart.agentPresentRequestRejected'))} ${escapeHtml(message.presentationRequestError)}</div>`;
        if (readonly || message.presentationReadonly || (p.state === 'pending' && !editable)) content += `<div>${escapeHtml(tr('smart.agentPresentReadonly'))}</div>`;
        const answerable = questions.length && questions.every(q => typeof q.id === 'string' && Array.isArray(q.options) && q.options.some(option => option && typeof option.id === 'string' && option.id === q.recommended));
        if (editable && answerable) content += `<div class="agent-presentation-actions"><button type="button" class="agent-presentation-primary" data-agent-question-submit="${escapeAttr(p.id)}"${message.presentationSending ? ' disabled' : ''}>${escapeHtml(tr('smart.agentPresentSubmitChoices'))}</button></div><button type="button" class="agent-tui-btn" data-agent-question-answer="${escapeAttr(p.id)}"${message.presentationSending ? ' disabled' : ''}>${escapeHtml(tr('smart.agentPresentStartRecommended'))}</button>`;
    }
    return `<div class="agent-tui-msg agent-tui-presentation" data-agent-presentation="${escapeAttr(p.id)}"><strong>${escapeHtml(p.title || '')}</strong>${content}</div>`;
}

function agentThoughtHtml(state, entry) {
    const live = entry.kind === 'thinking';
    const open = state.thoughtExpanded?.[entry.key] ?? state.thinkingVisible;
    return `<details class="agent-tui-thought${live ? ' agent-tui-thought-live' : ''}" data-agent-thought="${escapeAttr(entry.key)}"${open ? ' open' : ''}><summary>${agentIco('brain')} ${live ? '思考中' : '思考了'}</summary><div class="agent-tui-thinking-text">${escapeHtml(entry.message.text)}</div></details>`;
}

function agentNodeBodyHtml(node) {
    const nodeId = node.id;
    const state = getAgentTuiState(nodeId);
    agentSyncHostView(node, state);
    agentPrefetchInitialHistory(nodeId, canvasId || '', state);
    const readonly = agentIsReadonly(state);
    const parameterDisabled = readonly || agentParametersLocked(state);
    const timeline = agentTimelineSync(state);
    if (state.scrollBinding && state.scrollBinding.body.isConnected !== false) captureAgentScroll(state, state.scrollBinding.body);
    const rowHtml = new Map();
    const dateHeaders = new Map();
    const today = new Date().toDateString();
    const title = typeof node.title === 'string' ? node.title.trim() : '';
    const topic = title.split(' · ').at(-1);
    const dateSuffix = topic && !/^agent$/i.test(topic) ? ` · ${escapeHtml(topic)}` : '';
    const forkAnchors = agentMessageForkAnchors(state.messages);
    let previousDay;
    for (const entry of timeline) {
        if (entry.kind === 'tools') continue;
        const msg = entry.message;
        const timestamp = agentMessageTimestamp(msg.timestamp);
        const date = (msg.role === 'user' || msg.role === 'assistant') && timestamp !== undefined ? new Date(timestamp) : null;
        if (date && date.toDateString() !== previousDay) {
            previousDay = date.toDateString();
            const day = previousDay === today ? '今天' : `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
            dateHeaders.set(entry.key, `<div class="agent-tui-conversation-date">${day}${dateSuffix}</div>`);
        }
        let messagesHtml = '';
        if (msg.role === 'user') {
            const attachNames = (msg.attachments || []).filter(Boolean);
            const attachHtml = attachNames.length
                ? `<div class="agent-tui-msg-attach">${agentIco('paperclip')} ${attachNames.map(escapeHtml).join(' · ')}</div>` : '';
            messagesHtml += `<div class="agent-tui-msg agent-tui-msg-user">${agentMessageBylineHtml(msg, date)}<span class="agent-tui-msg-text">${escapeHtml(msg.text)}</span>${attachHtml}</div>`;
        } else if (msg.role === 'assistant') {
            const streamingClass = msg.streaming ? ' agent-tui-msg-streaming' : '';
            messagesHtml += `<div class="agent-tui-msg agent-tui-msg-assistant${streamingClass}">${agentMessageBylineHtml(msg, date)}<div class="agent-tui-msg-text">${renderAgentAssistantHtml(msg.text)}</div>${agentMessageActionsHtml(state, entry, forkAnchors.has(msg))}</div>`;
        } else if (msg.role === 'thinking' || entry.kind === 'thinking') {
            messagesHtml += agentThoughtHtml(state, entry);
        } else if (msg.role === 'presentation') {
            messagesHtml += agentPresentationHtml(msg, readonly, state, nodeId);
        } else if (msg.role === 'system') {
            const reason = msg.confirmReason ? `<details><summary>${escapeHtml(tr('smart.agentApprovalDetails'))}</summary>${escapeHtml(msg.confirmReason)}</details>` : '';
            messagesHtml += `<div class="agent-tui-msg agent-tui-msg-system"><span class="agent-tui-msg-text">${escapeHtml(msg.text)}</span>${reason}${agentNativeDiagnosticHtml(msg.rawDetail)}</div>`;
        } else if (msg.role === 'completion') {
            messagesHtml += agentCompletionBridge()?.html(msg.completion, state) || '';
        }
        messagesHtml += agentNodeRefsMessageHtml(msg);
        rowHtml.set(entry.key, messagesHtml);
    }

    // 仅连续执行合组；空待办隐藏，未知工具仍保留原始详情。
    const isTodoTool = (name) => /^(todo|write_todos|todowrite|todo_list)$/i.test(String(name || ''));
    const checklistHtml = (args) => {
        const items = args && (args.todos || args.updates);
        if (!Array.isArray(items) || !items.length) return '';
        return `<div class="agent-tui-checklist">` + items.map(it => {
            const st = it && it.status === 'completed' ? '☑'
                : (it && it.status === 'in_progress' ? '▶' : '☐');
            const done = it && it.status === 'completed' ? ' done' : '';
            const body = String((it && (it.content || it.subject || it.text)) || '');
            return `<div class="agent-tui-checklist-item${done}"><span class="agent-tui-checklist-mark">${st}</span> ${escapeHtml(body)}</div>`;
        }).join('') + `</div>`;
    };
    const toolGroups = timeline.filter(entry => entry.kind === 'tools');
    for (const group of toolGroups) {
        const runningN = group.items.filter(i => i.activity.status === 'running').length;
        const finishedN = group.items.filter(i => ['done', 'error'].includes(i.activity.status)).length;
        const running = runningN > 0;
        const errN = group.items.filter(i => i.activity.status === 'error').length;
        const totalKnown = !running && group.items.every(i => agentDurationKnown(i.activity.duration_ms));
        const totalMs = totalKnown ? group.items.reduce((sum, i) => sum + i.activity.duration_ms, 0) : null;
        const groupOpen = Boolean(state.toolGroupExpanded && state.toolGroupExpanded[group.key]);
        const groupSummary = (finishedN || !running ? `执行了 ${finishedN} 个步骤` : '')
            + (running ? `${finishedN ? ' · ' : ''}${runningN} 个步骤执行中…` : '')
            + (totalKnown && Number.isFinite(totalMs) ? ` · 总 ${(totalMs / 1000).toFixed(1)}s` : '')
            + (errN ? ` · ${errN} 失败` : '');
        let cardsHtml = '';
        for (const { toolCallId, activity } of group.items) {
            let icon = agentIco('settings');
            if (activity.status === 'done') icon = agentIco('check');
            else if (activity.status === 'error') icon = agentIco('x');
            else if (activity.status === 'running') icon = agentIco('loader-2');
            const argsFull = activity.args ? JSON.stringify(activity.args, null, 2) : '';
            const resultSummary = agentToolResultSummary(activity.result);
            const resultFull = resultSummary ? JSON.stringify(activity.result, null, 2) : String(activity.result ?? '');
            const expandedClass = activity.expanded ? ' agent-tui-tool-expanded' : '';
            const durationHtml = agentDurationKnown(activity.duration_ms)
                ? `<span class="agent-tui-tool-duration">${(activity.duration_ms / 1000).toFixed(1)}s</span>` : '';
            const longOutput = resultFull.length > 600 || (resultFull.split('\n').length > 12);
            const expandBtn = (longOutput && activity.status !== 'running')
                ? `<button type="button" class="agent-tui-expand-output" data-expand-output="${escapeAttr(toolCallId)}">${activity.resultExpanded ? '收起' : '展开全文'}</button>` : '';
            const resultClass = (longOutput && !activity.resultExpanded) ? ' agent-tui-tool-result-clamped' : '';
            const todoHtml = isTodoTool(activity.name) ? checklistHtml(activity.args) : '';
            const jumpHtml = agentToolNodeIds(activity.args).map(id => `<button type="button" class="agent-tui-step-jump" data-agent-step-jump="${escapeAttr(id)}">定位</button>`).join('');
            const statusLabel = activity.status === 'running' ? '执行中' : activity.status === 'error' ? '失败' : '完成';
            cardsHtml += `<div class="agent-tui-tool${expandedClass}${activity.status === 'error' ? ' agent-tui-tool-error' : ''}" data-tool-call-id="${escapeAttr(toolCallId)}">
                <div class="agent-tui-tool-header">
                    <span class="agent-tui-tool-toggle">${agentIco(activity.expanded ? 'chevron-down' : 'chevron-right')}</span>
                    <span class="agent-tui-tool-icon">${icon}</span>
                    <span class="agent-tui-tool-name" title="${escapeAttr(activity.name)}">${escapeHtml(agentToolSummary(activity))}</span>
                    <span class="agent-tui-tool-status">${escapeHtml(statusLabel)}</span>${durationHtml}${jumpHtml}
                </div>
                <div class="agent-tui-tool-details">
                    ${todoHtml || (argsFull ? `<div class="agent-tui-tool-args"><pre>${escapeHtml(argsFull)}</pre></div>` : '')}
                    ${resultSummary ? `<div class="agent-tui-tool-result-summary">${escapeHtml(resultSummary)}</div>` : ''}
                    ${resultFull ? `<div class="agent-tui-tool-result${resultClass}"><pre>${escapeHtml(resultFull)}</pre></div>${expandBtn}` : ''}
                </div>
            </div>`;
        }
        rowHtml.set(group.key, `<details class="agent-tui-tool-group${running ? ' agent-tui-tool-group-running' : ''}"${groupOpen ? ' open' : ''} data-tool-group="${escapeAttr(group.key)}">`
            + `<summary><span class="agent-tui-tool-group-toggle">${agentIco(groupOpen ? 'chevron-down' : 'chevron-right')}</span><span class="agent-tui-tool-group-summary">${escapeHtml(groupSummary)}</span></summary>`
            + `<div class="agent-tui-tool-group-items">${cardsHtml}</div></details>`);
    }

    // Separators are presentation only: no timeline key, reading anchor, tick, or unread content.
    const timelineHtml = timeline.map(entry => `${dateHeaders.get(entry.key) ?? ''}<div class="agent-tui-entry" data-agent-entry-key="${escapeAttr(entry.key)}">${rowHtml.get(entry.key)}</div>`).join('');
    // Expansion, selection and the global brain toggle are UI changes, not new unread content.
    const recoveryHtml = Array.from(state.batchRecovery.values(), track => agentBatchRecoveryHtml(track, readonly)).join('');
    const timelineContent = JSON.stringify([timeline.map(entry => entry.kind === 'tools'
        ? [entry.key, entry.items.map(({ toolCallId, activity: a }) => [toolCallId, a.name, a.status, a.args, a.result, a.update, a.duration_ms])]
        : [entry.key, entry.message.text, entry.message.attachments, entry.message.presentation, entry.message.presentationDeliveryError,
            entry.message.completion ? agentCompletionBridge()?.fingerprint(entry.message.completion) : null]), state.confirm || null, recoveryHtml]);
    if (state._timelineContent != null && state._timelineContent !== timelineContent && state.scrollState && !state.scrollState.atBottom) state.scrollState.unread = true;
    state._timelineContent = timelineContent;

    const confirmHtml = state.pendingConfirms.size ? `<section class="agent-approval-queue" aria-label="${escapeAttr(tr('smart.agentApprovalTitle'))}">${Array.from(state.pendingConfirms.values(), c => agentPendingConfirmationHtml(nodeId, state, c, readonly)).join('')}</section>` : '';

    const setting = agentHostSetting(node, state.viewHost);
    const currentModel = state.sessionModel !== undefined ? state.sessionModel : setting.model;
    const disabled = parameterDisabled ? ' disabled' : '';
    const currentAutonomy = node.autonomy || 'standard';
    const modelLabel = currentModel || '跟随宿主';
    const shortModel = modelLabel.length > 24 ? `${modelLabel.slice(0, 11)}…${modelLabel.slice(-11)}` : modelLabel;
    const effortLabel = setting.effort === null ? '跟随宿主' : setting.effort;
    const hostLabel = state.viewHost === 'pi' ? 'Pi' : 'Codex';
    const chevron = agentIco('chevron-down');
    const toolbarHtml = `<div class="agent-tui-setting-toolbar" aria-label="节点参数">
        <details class="agent-tui-host-picker">
            <summary class="agent-tui-setting-trigger" data-agent-host-picker aria-label="宿主 ${hostLabel}" aria-disabled="${parameterDisabled}"><span class="agent-tui-setting-caption">宿主</span><b>${hostLabel}</b>${chevron}</summary>
            <div class="agent-tui-host-options" role="group" aria-label="选择宿主">
                <button type="button" data-agent-host-choice="pi" aria-pressed="${state.viewHost === 'pi'}"${disabled}>Pi</button><button type="button" data-agent-host-choice="codex" aria-pressed="${state.viewHost === 'codex'}"${disabled}>Codex</button>
            </div>
        </details>
        <span class="agent-tui-setting-dot" aria-hidden="true">·</span><button type="button" class="agent-tui-setting-trigger" data-agent-model-picker="${escapeAttr(nodeId)}" aria-haspopup="menu" title="${escapeAttr(modelLabel)}" aria-label="模型 ${escapeAttr(modelLabel)}"${disabled}><span class="agent-tui-setting-caption">模型</span><b>${escapeHtml(shortModel)}</b>${chevron}</button>
        <span class="agent-tui-setting-dot" aria-hidden="true">·</span><button type="button" class="agent-tui-setting-trigger" data-agent-effort-picker="${escapeAttr(nodeId)}" aria-haspopup="menu"${disabled}><span class="agent-tui-setting-caption">思考</span><b>${escapeHtml(effortLabel)}</b>${chevron}</button>
    </div>`;
    const autonomyHtml = `<div class="agent-tui-autonomy" role="group" aria-label="自治确认档位">${[['cautious', '每张'], ['standard', '每批'], ['autonomous', '无需']].map(([value, label]) =>
        `<button type="button" data-agent-autonomy-choice="${value}" aria-pressed="${value === currentAutonomy}"${disabled}>${label}</button>`).join('')}</div>`;
    const canSteer = !readonly && !state.stopPending && ['busy', 'retrying'].includes(state.status);
    const canStop = canSteer || (!readonly && !state.stopPending && (state.status === 'waiting_confirm'
        || state.hostBusy === true || (state.hostRunning === true && state.runtimeIssue && state.status === 'error')));
    const forkDisabledReason = agentSessionForkDisabled(state);
    const readonlyBanner = readonly ? `<div class="agent-tui-readonly-banner" role="status">只读查看 ${escapeHtml(state.viewHost)} · 当前活跃宿主 ${escapeHtml(state.activeHost)}
        <button type="button" data-agent-view-current>返回当前会话</button><button type="button" data-agent-resume-host${agentParametersLocked(state) ? ' disabled' : ''}>切回此宿主继续</button></div>` : '';

    const pendingImages = state.pendingImages || [];
    let pendingHtml = '';
    if (state.attachWorking) {
        pendingHtml += `<div class="agent-tui-attach-working">${agentIco('loader-2')} ${escapeHtml(tr('smart.agentAttachWorking').replace('{name}', state.attachWorking))}</div>`;
    }
    if (pendingImages.length) {
        const chips = pendingImages.map((img, idx) => `
            <div class="agent-tui-attach">
                ${img.dataUrl ? `<img class="agent-tui-attach-thumb" src="${escapeAttr(img.dataUrl)}" alt="${escapeAttr(img.name)}">` : agentIco('file')}
                <div class="agent-tui-attach-meta">
                    <div class="agent-tui-attach-name">${escapeHtml(img.name)}</div>
                    ${img.caption ? `<div class="agent-tui-attach-caption">${escapeHtml(img.caption)}</div>` : ''}
                </div>
                <button type="button" class="agent-tui-attach-remove" data-agent-attach-remove="${idx}" title="${tr('smart.agentAttachRemove')}" aria-label="${tr('smart.agentAttachRemove')}">×</button>
            </div>`).join('');
        pendingHtml += `<div class="agent-tui-attach-row">${chips}</div>`;
    }

    const hasTuiContent = Boolean(timeline.length || state.confirm || recoveryHtml || state.historyPruned);

    return `<div class="agent-tui-card">
        ${readonlyBanner}
        ${state.settingsError || state.stopStatusError ? `<div class="agent-tui-error-banner" role="alert">${escapeHtml(state.settingsError || state.stopStatusError)}</div>` : ''}
        ${state.eventsError ? `<div class="agent-tui-error-banner" role="alert">${escapeHtml(state.eventsError)} <button type="button" data-agent-events-retry>重试历史加载</button></div>` : ''}
        ${agentReconnectBannerHtml(state)}
        ${state.stopPending && !readonly ? `<div class="agent-tui-parameter-hint" role="status">等待宿主确认停止，参数仍锁定。<button type="button" data-agent-stop-status>重新核验停止状态</button></div>` : ''}
        ${agentProgressHtml(node)}
        ${agentNodeRefsComposerHtml(nodeId)}
        <div class="agent-tui-body-wrap">
        <nav class="agent-message-navigation" aria-label="用户消息导航"></nav>
        <div class="agent-tui-body${hasTuiContent ? '' : ' agent-tui-body-empty'}" data-agent-tui-body="${escapeAttr(nodeId)}">
            <div class="agent-tui-messages" data-agent-tui-messages="${escapeAttr(nodeId)}" aria-live="polite" aria-atomic="false">
                ${state.historyHasMore ? `<button type="button" data-agent-events-older${state.historyLoadingOlder ? ' disabled' : ''}>${state.historyLoadingOlder ? '加载中…' : '加载更早的消息'}</button>` : ''}
                ${state.historyPruned && !state.historyHasMore ? `<div class="agent-tui-parameter-hint" data-agent-history-pruned>${escapeHtml(tr('smart.agentHistoryPruned'))}</div>` : ''}
                ${timelineHtml}${recoveryHtml}
                ${hasTuiContent ? '' : `<div class="agent-tui-empty">${escapeHtml(tr(['starting', 'connecting', 'reconnecting'].includes(state.status)
                    ? 'smart.agentRuntimeConnecting' : state.status === 'idle' ? 'smart.agentRuntimeEmpty' : 'smart.agentRuntimeNoMessages'))}</div>`}
            </div>
        </div>
        <button type="button" class="agent-tui-back-latest" data-agent-back-latest="${escapeAttr(nodeId)}"${state.scrollState && state.scrollState.unread && !state.scrollState.atBottom ? '' : ' hidden'}>${agentIco('chevron-down')} 回到最新</button>
        </div>
        ${confirmHtml}
        <div class="agent-tui-composer">
        ${pendingHtml}
        <div class="agent-tui-input-row">
            <div class="agent-tui-input-line">
                <textarea class="agent-tui-input" data-agent-tui-input="${escapeAttr(nodeId)}" placeholder="继续描述你的想法…" title="Enter 发送 / Shift+Enter 换行；运行中 Enter 排队为后续指令" aria-label="Agent 指令输入框" rows="3" style="min-height:96px"${readonly ? ' disabled' : ''}>${escapeHtml(state.draft || '')}</textarea>
            </div>
            ${toolbarHtml}
            <div class="agent-tui-action-row">
                <div class="agent-tui-action-buttons">
                    <button type="button" class="agent-tui-btn agent-tui-btn-attach" data-agent-attach="${escapeAttr(nodeId)}" title="${tr('smart.agentAttachFile')}" aria-label="${tr('smart.agentAttachFile')}"${readonly ? ' disabled' : ''}>${agentIco('paperclip')}</button>
                    <button type="button" class="agent-tui-btn" data-agent-fork title="${forkDisabledReason || '从会话分叉'}" aria-label="从会话分叉"${forkDisabledReason ? ' disabled' : ''}>${agentIco('git-branch')}</button>
                    <button type="button" class="agent-tui-btn" data-agent-cli title="由外部 CLI 接管" aria-label="由外部 CLI 接管">${agentIco('terminal')}</button>
                    <span class="agent-tui-action-divider" aria-hidden="true"></span>${autonomyHtml}
                </div>
                <button type="button" class="agent-tui-btn agent-tui-btn-send" data-agent-send="${escapeAttr(nodeId)}" title="发送指令" aria-label="发送指令"${readonly || state.stopPending || state.settingsPending ? ' disabled' : ''}>${agentIco('arrow-up')}</button>
            </div>
            ${canStop ? `<div class="agent-tui-action-row agent-tui-runtime-actions">
                ${canSteer ? `<button type="button" class="agent-tui-btn agent-tui-btn-steer" data-agent-steer="${escapeAttr(nodeId)}" title="重定向当前回合" aria-label="重定向当前回合">${agentIco('corner-up-right')}</button>
                <button type="button" class="agent-tui-btn agent-tui-btn-followup" data-agent-followup="${escapeAttr(nodeId)}" title="排队后续指令" aria-label="排队后续指令">${agentIco('loader-2')}</button>` : ''}
                <button type="button" class="agent-tui-btn agent-tui-btn-abort" data-agent-abort="${escapeAttr(nodeId)}" title="中止当前回合" aria-label="中止当前回合">${agentIco('square')}</button>
            </div>` : ''}
            <input type="file" class="agent-tui-file-input" data-agent-tui-file="${escapeAttr(nodeId)}" multiple style="display:none">
        </div>
        <div class="agent-tui-composer-hint"><span>Enter 发送 · Shift+Enter 换行</span><span class="agent-tui-effort-hint" role="status">${escapeHtml(state.effortNotice || '')}</span></div>
        </div>
    </div>`;
}

function agentTaskStatusText(status){
    switch(status){
    case 'queued': return tr('smart.stQueued');
    case 'running': return tr('smart.stRunning');
    case 'succeeded': return tr('smart.stSucceeded');
    case 'failed': return tr('smart.failed');
    case 'uncertain': return tr('smart.stUncertain');
    case 'cancelled': return tr('smart.stCancelled');
    case 'planned': return tr('smart.agentStatusPlanning');
    default: return tr('smart.stUnknown');
    }
}

function agentTaskNodeBodyHtml(node){
    const taskId = String(node?.task_id || node?.id || '');
    const rawStatus = String(node?.status || 'planned');
    const status = ['queued', 'running', 'succeeded', 'failed', 'uncertain', 'cancelled', 'planned'].includes(rawStatus) ? rawStatus : 'unknown';
    const statusIcon = status === 'cancelled' ? 'x' : status === 'planned' ? 'list-ordered' : status === 'unknown' ? 'info' : '';
    const kind = node?.kind === 'video' ? tr('smart.agentKindVideo') : node?.kind === 'prompt' ? tr('smart.agentKindPrompt') : tr('smart.agentKindImage');
    const params = node?.params && typeof node.params === 'object' ? node.params : {};
    const paramsText = JSON.stringify(params, null, 0);
    const error = String(node?.error || '').trim();
    const resultNodeId = String(node?.result_node_id || '');
    const retrieval = window.canvasResultRetrieval;
    const retrievalGroup = (canvas?.history || []).map(log => retrieval?.historyGroup(log))
        .find(group => group && group.task_id === taskId && group.node_id === resultNodeId);
    const retrievalHtml = retrievalGroup ? `${retrieval.summaryHtml(retrievalGroup)}<div class="retrieval-project-slots">${retrievalGroup.items.map(item => retrieval.slotHtml(retrievalGroup,item)).join('')}</div>` : '';
    const resultLink = resultNodeId && retrievalGroup?.node_exists !== false
        ? `<a class="agent-task-result-link" data-agent-result-link="${escapeAttr(resultNodeId)}" href="#${escapeAttr(resultNodeId)}">${escapeHtml(tr('smart.viewResultNode'))}</a>`
        : '<span class="agent-task-result-link muted">' + escapeHtml(tr('smart.waitingResultNode')) + '</span>';
    return `<div class="agent-task-card agent-task-card-readonly" data-agent-task-card="${escapeAttr(taskId)}">
        <div class="agent-task-heading">
            <div><div class="agent-task-title">${escapeHtml(trf('smart.agentTaskTitle', {kind: kind}))}</div><div class="agent-task-id">${escapeHtml(taskId)}</div></div>
            <span class="agent-task-status" data-agent-task-status="${escapeAttr(taskId)}" data-status="${status}" role="status">${statusIcon ? `${ico(statusIcon)} ` : ''}${escapeHtml(retrievalGroup && !statusIcon ? retrieval.generatedText(retrievalGroup) : agentTaskStatusText(status))}</span>
        </div>
        <div class="agent-task-meta"><span>${escapeHtml(trf('smart.agentTaskModelCount', {m: node?.model_type || 'online', c: Math.max(1, Number(node?.count || 1))}))}</span></div>
        <div class="agent-task-prompt">${escapeHtml(node?.prompt || '')}</div>
        <div class="agent-task-params" title="${escapeHtml(tr('smart.taskParams'))}">${escapeHtml(trf('smart.agentTaskParams', {p: paramsText}))}</div>
        ${error ? `<div class="agent-task-error" data-agent-task-error role="alert">${escapeHtml(error)}</div>` : ''}
        ${retrievalHtml}
        <div class="agent-task-result">${resultLink}</div>
    </div>`;
}

function agentProjectId(){ return canvas?.project_id || canvas?.project || sourceProjectId || ''; }
function agentViewCanvasId(){ return canvasId || ''; }

// #403：steer 和排队输入携带项目内附件引用，不传 inline 媒体。
// #313：输入框随内容自动增高，上限 140px（与 CSS max-height 一致）后出内部滚动
const AGENT_TUI_INPUT_MAX_H = 140;
function agentTuiAutoGrow(inputEl){
    if (!inputEl) return;
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.max(96, Math.min(inputEl.scrollHeight, AGENT_TUI_INPUT_MAX_H)) + 'px';
}
function agentTuiResetGrow(inputEl){
    if (!inputEl) return;
    inputEl.style.height = '';
}

function agentTuiSendInput(inputEl, nodeId, projectId, kind) {
    if (!inputEl || agentCanvasWriteLocked()) return;
    const inputState = getAgentTuiState(nodeId);
    const pending = (inputState.pendingImages || []).slice();
    const message = inputEl.value.trim() || (pending.length ? tr('smart.agentAttachOnlyMessage') : '');
    if (!message) return;
    if (inputState.composing || agentIsReadonly(inputState) || inputState.stopPending || inputState.settingsPending || inputState.attachWorking) return;
    inputState.nodeRefsControlDraft = inputEl.value;
    // Clear before the sender rebuilds the DOM, not on the now-detached old textarea afterward.
    inputEl.value = '';
    inputState.draft = '';
    agentTuiResetGrow(inputEl);
    inputState.pendingImages = [];
    const shouldQueue = ['busy', 'retrying'].includes(inputState.status)
        || (inputState.status === 'idle' && !inputState.queueStopped && inputState.queuedInputs.size);
    if (kind === 'steer') {
        sendAgentSteer(nodeId, projectId, message, pending);
    } else if (kind === 'follow_up' || shouldQueue) {
        sendAgentFollowUp(nodeId, projectId, message, pending);
    } else {
        sendAgentPrompt(nodeId, projectId, message, pending);
    }
}

// clientHeight is integer-rounded, whereas DOMRect preserves fractional pixels.
// Mixing the two turns a large scrollTop into accumulated anchor drift. Use the
// computed untransformed border-box height so canvas zoom is still accounted for.
function agentScrollGeometryScale(body, rect) {
    if (!(rect.height > 0)) return 1;
    if (typeof getComputedStyle === 'function') {
        const style = getComputedStyle(body);
        let height = parseFloat(style.height);
        if (height > 0 && style.boxSizing !== 'border-box') {
            for (const part of ['paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth']) {
                height += parseFloat(style[part]) || 0;
            }
        }
        if (height > 0) return height / rect.height;
    }
    return body.clientHeight / rect.height;
}

// Capture against the OLD layout, never against newly appended/taller content.
function captureAgentScroll(state, body, user = false) {
    if (!body || !(body.clientHeight > 0)) return state.scrollState;
    const previous = state.scrollState;
    const binding = state.scrollBinding;
    const top = Math.max(0, Number(body.scrollTop) || 0);
    const distance = Math.max(0, body.scrollHeight - body.clientHeight - top);
    const atBottom = !user && binding && previous ? previous.atBottom : distance <= 48;
    const rect = body.getBoundingClientRect();
    const scale = agentScrollGeometryScale(body, rect);
    let anchor = null;
    for (const row of body.querySelectorAll('[data-agent-entry-key]')) {
        const r = row.getBoundingClientRect();
        if (r.bottom > rect.top && r.top < rect.bottom) {
            anchor = { key: row.getAttribute('data-agent-entry-key'), offset: (r.top - rect.top) * scale };
            break;
        }
    }
    state.scrollState = { scrollTop: top, atBottom, anchor, unread: atBottom ? false : Boolean(previous && previous.unread) };
    return state.scrollState;
}

function updateAgentBackLatest(state) {
    const binding = state.scrollBinding;
    if (binding && binding.latest) binding.latest.hidden = !state.scrollState || state.scrollState.atBottom || !state.scrollState.unread;
}

function restoreAgentScroll(state, body) {
    // D1's collapsed strip hides the entire body. Zero geometry is not a new reading position.
    if (!(body.clientHeight > 0)) return;
    const ss = state.scrollState;
    const messages = body.querySelector('[data-agent-tui-messages]');
    let row = null;
    let top = ss && !ss.atBottom ? ss.scrollTop : Math.max(0, body.scrollHeight - body.clientHeight);
    if (ss && !ss.atBottom && ss.anchor) {
        row = Array.from(body.querySelectorAll('[data-agent-entry-key]')).find(row => row.getAttribute('data-agent-entry-key') === ss.anchor.key);
        if (row) {
            const rect = body.getBoundingClientRect();
            const scale = agentScrollGeometryScale(body, rect);
            top = body.scrollTop + (row.getBoundingClientRect().top - rect.top) * scale - ss.anchor.offset;
        }
    }
    const maxTop = Math.max(0, body.scrollHeight - body.clientHeight);
    body.scrollTop = Math.max(0, Math.min(top, maxTop));
    if (messages) {
        if (row && top > 0 && top < maxTop) {
            // Chromium quantizes scrollTop even though row layout is fractional.
            // Compensate only its subpixel remainder, without changing layout or
            // moving content beyond a real scroll boundary.
            const rect = body.getBoundingClientRect();
            const scale = agentScrollGeometryScale(body, rect);
            const delta = ss.anchor.offset - (row.getBoundingClientRect().top - rect.top) * scale;
            const existing = parseFloat((messages.style.translate || '').split(' ')[1]) || 0;
            if (Math.abs(delta) < 1) messages.style.translate = `0px ${existing + delta}px`;
        } else messages.style.translate = '';
    }
    const binding = state.scrollBinding;
    if (binding) binding.programTop = body.scrollTop;
    if (state.messageNavigation) state.messageNavigation.update();
    if (!ss) state.scrollState = { scrollTop: body.scrollTop, atBottom: true, anchor: null, unread: false };
    else ss.scrollTop = body.scrollTop;
    updateAgentBackLatest(state);
}

function disposeAgentScroll(state) {
    if (state.messageNavigation) { state.messageNavigation.destroy(); state.messageNavigation = null; }
    const binding = state.scrollBinding;
    if (!binding) return;
    if (binding.observer) binding.observer.disconnect();
    if (binding.detachObserver) binding.detachObserver.disconnect();
    if (typeof cancelAnimationFrame === 'function') {
        if (binding.raf != null) cancelAnimationFrame(binding.raf);
        if (binding.thinkingFrame != null) cancelAnimationFrame(binding.thinkingFrame);
    }
    if (binding.intentTimer != null) clearTimeout(binding.intentTimer);
    for (const [target, type, listener, options] of binding.listeners) {
        if (target.removeEventListener) target.removeEventListener(type, listener, options);
    }
    state.scrollBinding = null;
}

function scheduleAgentScrollLayout(state) {
    const binding = state.scrollBinding;
    if (!binding || binding.raf != null) return;
    if (binding.body.isConnected === false) { disposeAgentScroll(state); return; }
    if (typeof requestAnimationFrame !== 'function') return;
    binding.raf = requestAnimationFrame(() => {
        binding.raf = null;
        if (state.scrollBinding !== binding) return;
        if (binding.body.isConnected === false) { disposeAgentScroll(state); return; }
        restoreAgentScroll(state, binding.body);
        // No render and no recurring frame: observer notifications caused by scrolling do not loop.
    });
}

function bindAgentScroll(el, state) {
    const body = el.querySelector('[data-agent-tui-body]');
    if (!body) { disposeAgentScroll(state); return; }
    if (state.scrollBinding && state.scrollBinding.body === body) return;
    disposeAgentScroll(state);
    const binding = { body, latest: el.querySelector('[data-agent-back-latest]'), listeners: [], raf: null, userIntent: false, intentTimer: null };
    state.scrollBinding = binding;
    const on = (target, type, listener, options) => {
        if (!target || !target.addEventListener) return;
        target.addEventListener(type, listener, options);
        binding.listeners.push([target, type, listener, options]);
    };
    const armIntent = () => {
        binding.userIntent = true;
        if (binding.intentTimer != null) clearTimeout(binding.intentTimer);
        binding.intentTimer = setTimeout(() => { binding.userIntent = false; binding.intentTimer = null; }, 200);
    };
    const intent = () => {
        // Flush a pending layout before accepting user intent, without interpreting that as a user scroll.
        if (binding.raf != null) {
            cancelAnimationFrame(binding.raf);
            binding.raf = null;
            restoreAgentScroll(state, body);
        }
        captureAgentScroll(state, body);
        armIntent();
    };
    ['wheel', 'touchstart', 'touchmove', 'pointerdown', 'mousedown', 'keydown'].forEach(type => on(body, type, intent, { passive: true }));
    on(body, 'scroll', () => {
        state.messageNavigation.update();
        // Native anchoring, focus(), and our restoration also fire scroll; only explicit user intent
        // may change follow mode. In particular a resize must not turn a follower into a reader.
        if (!binding.userIntent || body.scrollTop === binding.programTop) return;
        captureAgentScroll(state, body, true);
        binding.programTop = null;
        armIntent();
        updateAgentBackLatest(state);
        if (body.scrollTop <= 96 && state.historyHasMore && !state.historyRetry) loadOlderAgentEvents(body.getAttribute('data-agent-tui-body'), state);
    }, { passive: true });
    // A resize/load can arrive between a wheel event and its native scroll event.
    // Do not erase that in-progress user intent.
    const layout = () => { scheduleAgentScrollLayout(state); };
    on(body, 'load', layout, true);
    on(body, 'toggle', layout, true);
    // #314/#317：左键仍阻止冒泡（防误拖节点/选区）；中键放行——从消息区起手即可平移画布（shell pan 支持 button 0/1）
    on(body, 'mousedown', event => { if (event.button === 0) event.stopPropagation(); });
    on(window, 'resize', layout);
    on(binding.latest, 'mousedown', event => event.stopPropagation());
    on(binding.latest, 'click', event => {
        event.stopPropagation();
        state.scrollState = { scrollTop: body.scrollTop, atBottom: true, anchor: null, unread: false };
        binding.userIntent = false;
        restoreAgentScroll(state, body);
    });
    if (typeof ResizeObserver === 'function') {
        binding.observer = new ResizeObserver(layout);
        binding.observer.observe(body);
        const messages = el.querySelector('[data-agent-tui-messages]');
        if (messages) binding.observer.observe(messages);
    }
    // Full canvas renders can remove the old world node without invoking TUI cleanup.
    if (typeof MutationObserver === 'function' && document.documentElement) {
        binding.detachObserver = new MutationObserver(() => {
            if (body.isConnected === false) disposeAgentScroll(state);
        });
        binding.detachObserver.observe(document.documentElement, { childList: true, subtree: true });
    }
    const rows = [...body.querySelectorAll('[data-agent-entry-key]')];
    const rowByKey = new Map(rows.map(row => [row.getAttribute('data-agent-entry-key'), row]));
    const users = agentTimelineSync(state).filter(entry => entry.kind === 'message' && entry.message.role === 'user');
    binding.timelineGeneration = state._timelineGeneration;
    const entries = users.map(entry => ({ id: entry.key, label: '你', text: entry.message.text,
        element: rowByKey.get(entry.key) })).filter(entry => entry.element);
    state.messageNavigation = createAgentMessageNavigation({
        body, mount: el.querySelector('.agent-message-navigation'), entries,
        readingRect: currentId => {
            const rect = body.getBoundingClientRect();
            const current = rowByKey.get(currentId)?.getBoundingClientRect();
            if (current && current.bottom > rect.top && current.top < rect.bottom) return current;
            const reading = Array.from(body.querySelectorAll('[data-agent-entry-key]')).find(row => {
                const r = row.getBoundingClientRect(); return r.bottom > rect.top && r.top < rect.bottom;
            });
            return reading ? reading.getBoundingClientRect() : rect;
        },
        onJump: entry => {
            const rect = body.getBoundingClientRect(), target = entry.element.getBoundingClientRect();
            const scale = agentScrollGeometryScale(body, rect);
            body.scrollTop += (target.top - rect.top) * scale;
            captureAgentScroll(state, body, true);
            binding.programTop = body.scrollTop;
            updateAgentBackLatest(state);
        },
    });
    if (!state.scrollState) state.scrollState = { scrollTop: 0, atBottom: true, anchor: null, unread: false };
    restoreAgentScroll(state, body);
    if (!state.scrollState.atBottom && !state.scrollState.anchor) captureAgentScroll(state, body);
    scheduleAgentScrollLayout(state);
}

function bindAgentMessageActions(el, nodeId, projectId) {
    const state = getAgentTuiState(nodeId);
    const epoch = state.viewEpoch;
    el.querySelectorAll('[data-agent-copy-code]').forEach(button => {
        button.addEventListener('mousedown', event => { if (event.button === 0) event.stopPropagation(); });
        button.addEventListener('click', async event => {
            event.stopPropagation();
            const code = button.closest('.agent-md-fence')?.querySelector('code');
            if (!code || button.isConnected === false || agentTuiState.get(nodeId) !== state || state.closing || state.viewEpoch !== epoch) return;
            try {
                await navigator.clipboard.writeText(code.textContent);
            } catch {
                window.ffToast.error(tr('smart.agentMarkdownCopyFailed'));
                return;
            }
            window.ffToast.success(tr('smart.agentMarkdownCopied'));
        });
    });
    const buttons = el.querySelectorAll('[data-agent-msg-copy], [data-agent-msg-fork]');
    if (!buttons.length) return;
    const replies = new Map(state.timeline.filter(entry => entry.kind === 'message' && entry.message.role === 'assistant').map(entry => [entry.key, entry.message]));
    buttons.forEach(button => {
        const copy = button.hasAttribute('data-agent-msg-copy');
        const reply = replies.get(button.getAttribute(copy ? 'data-agent-msg-copy' : 'data-agent-msg-fork'));
        button.addEventListener('mousedown', event => { if (event.button === 0) event.stopPropagation(); });
        button.addEventListener('click', async event => {
            event.stopPropagation();
            if (agentTuiState.get(nodeId) !== state || state.closing || state.viewEpoch !== epoch || !state.messages.includes(reply)) {
                window.ffToast.error('这条回复已不在当前会话视图中');
                return;
            }
            if (copy) {
                const reason = agentMessageCopyDisabled(reply);
                if (reason) { window.ffToast.error(reason); return; }
                try {
                    await navigator.clipboard.writeText(reply.text);
                } catch (error) {
                    window.ffToast.error(`复制失败：${String(error)}。请选中文本手动复制。`);
                    return;
                }
                window.ffToast.success('已复制回复');
            } else {
                const nextUser = agentMessageForkAnchors(state.messages).get(reply);
                const reason = agentMessageForkDisabled(state, reply, Boolean(nextUser));
                if (reason) { window.ffToast.error(`无法分叉：${reason}`); return; }
                await showForkPicker(nodeId, projectId, { reply, nextUser });
            }
        });
    });
}

function agentRenderPresentation(nodeId) {
    const state = getAgentTuiState(nodeId);
    state.presentationRenderAllowed = true;
    try { renderAgentNode(nodeId); } finally { state.presentationRenderAllowed = false; }
}

async function agentReadPlanResponse(response, planId, allowPending = false) {
    const body = await response.json();
    if (!response.ok) throw Object.assign(new Error(agentNodeRefsError(body, `HTTP ${response.status}`)), {
        planStale: response.status === 409 && body?.detail?.code === 'PLAN_STALE',
        planAlreadyApplied: response.status === 409 && body?.detail?.code === 'PLAN_ALREADY_APPLIED', detail: body?.detail,
    });
    if (allowPending && body?.code === 'CONFIRM_PENDING' && body.status === 'awaiting_confirmation'
        && typeof body.confirm_id === 'string' && body.confirm_id.length > 0) return body;
    const preview = body?.preview;
    if (body?.plan_id !== planId || !Number.isSafeInteger(body.generation) || body.generation < 1
        || !preview || !Array.isArray(preview.tasks) || !Array.isArray(preview.warnings)
        || !preview.sections || typeof preview.sections !== 'object' || Array.isArray(preview.sections)
        || preview.tasks.some(task => !task || typeof task.task_id !== 'string' || !task.task_id
            || typeof task.name !== 'string' || typeof task.section !== 'string' || typeof task.selected !== 'boolean')
        || new Set(preview.tasks.map(task => task.task_id)).size !== preview.tasks.length) throw new Error(tr('smart.agentPlanInvalidReceipt'));
    return body;
}

function agentPlanDirty(view) {
    return view.receipt?.preview.tasks.some(task => {
        const draft = view.drafts.get(task.task_id);
        return draft && ((draft.rename !== undefined && draft.rename !== task.name)
            || (draft.set_section !== undefined && draft.set_section !== task.section) || draft.merge_into);
    });
}

async function agentPlanAction(nodeId, projectId, state, epoch, message, action, ops = []) {
    if (action !== 'read' && agentCanvasWriteLocked()) return;
    const map = state.planPreviews, view = agentPlanView(state, message), presentation = message.presentation;
    const planId = presentation.data.plan_id, host = state.viewHost, thread = agentPresentationThread(nodeId, state);
    const owns = agentPresentationOwner(nodeId, projectId, state, epoch, message, action === 'read');
    const current = (restoredView = false) => owns(restoredView) && state.planPreviews === map && map.get(planId) === view
        && message.presentation === presentation && presentation.data.plan_id === planId
        && agentPresentationThread(nodeId, state) === thread && (action === 'read'
            || (!message.presentationReadonly && presentation.state === 'presented'
                && !state.stopPending && !state.settingsPending && message.presentationThread === agentPresentationThread(nodeId, state)));
    if (!current() || view.busy || (action !== 'read' && (view.stale || view.expired))
        || (action === 'apply' && (!agentPlanCanRequestApply(view, nodeId) || agentPlanDirty(view)
            || view.application?.state !== 'ready' || !view.receipt.preview.tasks.some(task => task.selected)))
        || (action === 'save' && (!agentPlanCanRequestApply(view, nodeId) || !ops.length))) return;
    const serial = ++view.serial, generation = view.receipt?.generation;
    view.requestEpoch = epoch; view.invalidOwner = false; view.departed = false;
    const valid = () => !view.invalidOwner && current(true) && view.requestEpoch === state.viewEpoch && serial === view.serial;
    // A read-only host visit suspends settlement, not ownership or a second application (#411).
    const resume = () => state.viewHost === host ? Promise.resolve(valid()) : new Promise(resolve => {
        view.resume = () => { delete view.resume; resolve(valid()); };
    });
    const base = `/api/projects/${encodeURIComponent(projectId)}/plan/previews/${encodeURIComponent(planId)}`;
    const query = `?agent_node_id=${encodeURIComponent(nodeId)}`;
    const headers = { 'X-Agent-Project': projectId };
    const read = () => fetch(`${base}${query}`, { credentials: 'same-origin', cache: 'no-store', headers }).then(response => agentReadPlanResponse(response, planId));
    const adopt = (receipt, fromRead = false) => {
        if (view.receipt && receipt.generation < view.receipt.generation) throw new Error(tr('smart.agentPlanInvalidReceipt'));
        const trusted = receipt.apply_via === 'human_apply' && receipt.agent_node_id === nodeId
            && agentPlanValidApplication(receipt.application, receipt.generation);
        if (!trusted && ['unknown', 'awaiting_confirmation', 'requesting'].includes(view.application?.state)) {
            view.authoritative = false;
            throw new Error(tr('smart.agentPlanInvalidReceipt'));
        }
        if (receipt.generation !== view.receipt?.generation) { view.applyError = null; view.noChanges = null; }
        view.receipt = receipt;
        view.application = trusted ? receipt.application : null;
        if (fromRead) view.authoritative = true;
        if (!trusted) view.authoritative = false;
        if (trusted && receipt.application.error?.code === 'PLAN_STALE') view.expired = true;
        view.stale = false;
    };
    let postStarted = false;
    view.busy = action; view.busyCurrent = valid; view.attempted = true; view.error = ''; view.notice = '';
    agentRenderPresentation(nodeId);
    try {
        const receipt = action === 'save'
            ? await agentReadPlanResponse(await fetch(`${base}/edits${query}`, { method: 'POST', credentials: 'same-origin', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ generation, ops }) }), planId)
            : await read();
        if (!await resume()) return;
        if ((generation && receipt.generation < generation) || (action === 'save' && receipt.generation !== generation + 1)) throw new Error(tr('smart.agentPlanInvalidReceipt'));
        adopt(receipt, action !== 'save');
        if (action === 'read') view.drafts.clear();
        if (action === 'save') {
            for (const op of ops) {
                const draft = view.drafts.get(op.task_id);
                if (draft) for (const field of ['rename', 'set_section', 'merge_into']) if (field in op) delete draft[field];
            }
            for (const id of view.drafts.keys()) if (!receipt.preview.tasks.some(task => task.task_id === id)) view.drafts.delete(id);
            view.notice = tr('smart.agentPlanSaved');
        }
        if (action !== 'apply' || agentCanvasWriteLocked()) return;
        if (receipt.generation !== generation) { view.drafts.clear(); view.notice = tr('smart.agentPlanChanged'); return; }
        if (!agentPlanCanRequestApply(view, nodeId)) throw new Error(tr('smart.agentPlanApplyUnavailable'));
        if (view.expired || view.application.state !== 'ready') return;
        if (!receipt.preview.tasks.some(task => task.selected)) throw new Error(tr('smart.agentPlanNoneSelected'));
        view.application = { ...receipt.application, state: 'requesting' }; view.applyError = null; view.noChanges = null;
        postStarted = true;
        agentRenderPresentation(nodeId);
        const applied = await agentReadPlanResponse(await fetch(`${base}/apply${query}`, {
            method: 'POST', credentials: 'same-origin', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ generation }),
        }), planId, true);
        if (!await resume()) return;
        if (applied.code === 'CONFIRM_PENDING') {
            view.application = { ...receipt.application, state: 'awaiting_confirmation', confirm_id: applied.confirm_id };
        } else {
            if (applied.generation !== generation || applied.apply_via !== 'human_apply' || applied.agent_node_id !== nodeId
                || !agentPlanValidApplication(applied.application, generation)) throw new Error(tr('smart.agentPlanInvalidReceipt'));
            adopt(applied);
            if (applied.no_changes && agentPlanValidResult(applied.result, false)) view.noChanges = applied.result;
        }
    } catch (error) {
        if (!await resume()) return;
        if (error.planStale) {
            if (action !== 'save') {
                view.expired = true; view.notice = tr('smart.agentPlanExpired');
                return;
            }
            view.error = String(error.message || error); view.stale = true; view.notice = tr('smart.agentPlanConflict');
            // Editing CAS only refreshes review authority; it never resubmits old operations.
            try {
                const fresh = await read();
                if (await resume()) { adopt(fresh, true); view.drafts.clear(); }
            } catch (readError) {
                if (await resume()) {
                    if (readError.planStale) { view.expired = true; view.notice = tr('smart.agentPlanExpired'); }
                    view.error += ` · ${String(readError.message || readError)}`;
                }
            }
        } else if (postStarted) {
            const details = error.planAlreadyApplied ? error.detail?.details : null;
            const proof = details?.receipt;
            const committed = details?.plan_id === planId && details.generation === generation && details.state === 'applied'
                && details.op_id === proof?.result?.op_id && details.applied_by === proof?.applied_by
                && agentPlanValidApplication({ state: 'applied', generation, receipt: proof }, generation);
            // A matching 409 retains commit evidence, never authority over a possibly newer preview (#484).
            view.application = { ...view.application, state: 'unknown', ...(committed ? { receipt: proof } : {}) };
            view.authoritative = false;
            view.applyError = error.planAlreadyApplied ? null : error.detail || { message: String(error.message || error) };
            // HTTP failure is not proof of rollback. Only GET reconciles the reserved generation (#484).
            try {
                const canonical = await read();
                if (await resume()) adopt(canonical, true);
            } catch (readError) {
                if (await resume()) {
                    if (readError.planStale) view.expired = true;
                    view.error = String(readError.message || readError);
                }
            }
        } else view.error = String(error.message || error);
    } finally {
        if (serial === view.serial) {
            view.busy = ''; view.busyCurrent = null;
            if (postStarted && !valid() && view.application?.state === 'requesting') {
                view.application = { ...view.application, state: 'unknown' }; view.authoritative = false;
            }
            if (valid()) agentRenderPresentation(nodeId);
        }
    }
}

function bindAgentPlanControls(el, nodeId, projectId, state, epoch) {
    const messageFor = id => state.messages.find(row => row.presentation?.kind === 'plan' && row.presentation.id === id && row.presentation.data.source === 'plan_preview');
    const attach = (attr, action) => el.querySelectorAll(`[${attr}]`).forEach(control => {
        const message = messageFor(control.getAttribute('data-agent-plan-owner') || control.getAttribute(attr));
        if (!message) return;
        const owns = agentPresentationOwner(nodeId, projectId, state, epoch, message, action === 'read');
        control.addEventListener('mousedown', event => event.stopPropagation());
        const run = () => {
            if (control.isConnected === false || !owns()) return;
            const view = agentPlanView(state, message);
            if (action === 'select') {
                const task = view.receipt?.preview.tasks.find(task => task.task_id === control.getAttribute(attr));
                if (!task) return;
                const selected = control.checked;
                control.checked = task.selected;
                agentPlanAction(nodeId, projectId, state, epoch, message, 'save', [{ task_id: task.task_id, select: selected }]);
            } else if (action === 'save') {
                const id = control.getAttribute(attr), task = view.receipt?.preview.tasks.find(task => task.task_id === id), draft = view.drafts.get(id);
                if (!task || !draft) return;
                const ops = ['rename', 'set_section', 'merge_into'].filter(field => draft[field] !== undefined && (field === 'merge_into'
                    ? Boolean(draft[field]) : draft[field] !== task[field === 'rename' ? 'name' : 'section'])).map(field => ({ task_id: id, [field]: draft[field] }));
                agentPlanAction(nodeId, projectId, state, epoch, message, 'save', ops);
            } else agentPlanAction(nodeId, projectId, state, epoch, message, action);
        };
        control.addEventListener(action === 'select' ? 'change' : 'click', event => { event.stopPropagation(); run(); });
        if (action === 'read') {
            const view = agentPlanView(state, message);
            if (view.busy && !view.busyCurrent?.()) {
                view.serial++; view.resume?.(); view.busy = ''; view.attempted = false; view.authoritative = false;
                if (view.application?.state === 'requesting') view.application = { ...view.application, state: 'unknown' };
            }
            if (!view.attempted) run();
        }
    });
    attach('data-agent-plan-refresh', 'read');
    attach('data-agent-plan-select', 'select');
    attach('data-agent-plan-save', 'save');
    attach('data-agent-plan-apply', 'apply');
    el.querySelectorAll('[data-agent-plan-draft]').forEach(input => {
        const message = messageFor(input.getAttribute('data-agent-plan-owner'));
        if (!message) return;
        const owns = agentPresentationOwner(nodeId, projectId, state, epoch, message);
        const update = () => {
            if (input.isConnected === false || !owns() || message.presentationReadonly) return;
            const view = agentPlanView(state, message), id = input.getAttribute('data-agent-plan-draft'), field = input.getAttribute('data-agent-plan-field');
            if (view.busy || view.stale || view.expired || !agentPlanCanRequestApply(view, nodeId)
                || !['rename', 'set_section', 'merge_into'].includes(field)) return;
            view.drafts.set(id, { ...view.drafts.get(id), [field]: input.value, open: true });
            el.querySelectorAll('[data-agent-plan-apply]').forEach(button => { button.disabled = true; });
        };
        input.addEventListener('mousedown', event => event.stopPropagation());
        input.addEventListener('keydown', event => event.stopPropagation());
        input.addEventListener('input', update); input.addEventListener('change', update);
    });
    el.querySelectorAll('[data-agent-plan-editor]').forEach(editor => {
        editor.addEventListener('mousedown', event => event.stopPropagation());
        editor.addEventListener('toggle', () => {
            if (editor.isConnected === false) return;
            const message = messageFor(editor.getAttribute('data-agent-plan-owner'));
            if (!message || !agentPresentationOwner(nodeId, projectId, state, epoch, message)()) return;
            const view = agentPlanView(state, message), id = editor.getAttribute('data-agent-plan-editor');
            if (Boolean(view.drafts.get(id)?.open) !== editor.open) view.drafts.set(id, { ...view.drafts.get(id), open: editor.open });
        });
        editor.addEventListener('focusout', () => queueMicrotask(() => {
            // Focus transfer precedes click; remounting another card control here would eat its action.
            if (state.planDraftRerender && el.isConnected !== false && !el.contains?.(document.activeElement)
                && !document.activeElement?.closest?.('[data-agent-plan-editor]')) {
                state.planDraftRerender = false; renderAgentNode(nodeId);
            }
        }));
    });
}

function validAgentQuestionReceipt(p, id) {
    return p?.schema === 1 && p.id === id && p.kind === 'question'
        && ['pending', 'answered', 'expired'].includes(p.state)
        && Array.isArray(p.data?.questions) && p.data.questions.length > 0
        && p.data.questions.every(q => q && typeof q.id === 'string' && q.id
            && typeof q.text === 'string' && Array.isArray(q.options) && q.options.length >= 2
            && q.options.every(option => option && typeof option.id === 'string' && option.id && typeof option.text === 'string')
            && new Set(q.options.map(option => option.id)).size === q.options.length
            && q.options.some(option => option.id === q.recommended))
        && new Set(p.data.questions.map(q => q.id)).size === p.data.questions.length;
}

async function refreshReplayedAgentQuestion(nodeId, state) {
    const { projectId, viewEpoch } = state;
    const pending = state.messages.filter(row => row.presentationReplayCandidate && row.presentationReadonly
        && row.presentation?.kind === 'question' && row.presentation.state === 'pending' && !row.presentationChecked);
    const check = async message => {
        const owns = agentPresentationOwner(nodeId, projectId, state, viewEpoch, message);
        if (!owns() || message.presentation.state !== 'pending' || message.presentationChecked) return;
        // Only the original live waiter can make a persisted question actionable.
        message.presentationChecked = true;
        const version = message.presentationVersion || 0, id = message.presentation.id;
        const url = `/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/questions/${encodeURIComponent(id)}`;
        try {
            const response = await fetch(url);
            if (!response.ok) return;
            const data = await response.json();
            if (!owns() || (message.presentationVersion || 0) !== version || message.presentation.state !== 'pending'
                || !validAgentQuestionReceipt(data.presentation, id)) return;
            message.presentation = data.presentation;
            if (data.answerable === true && data.presentation.state === 'pending') message.presentationReadonly = false;
            renderAgentNode(nodeId);
        } catch (error) {
            // #348: 后台查证失败时，不把旧问题误判为可答。
            console.warn('[agent-tui] 恢复待答问题状态失败', error);
        }
    };
    // A replay page can retain more than one live waiter; bound simultaneous status reads.
    for (let i = 0; i < pending.length; i += 4) await Promise.all(pending.slice(i, i + 4).map(check));
}

async function answerAgentPresentation(nodeId, projectId, state, epoch, message, useChoices = false) {
    const owns = agentPresentationOwner(nodeId, projectId, state, epoch, message);
    const current = () => !agentCanvasWriteLocked() && owns() && !state.stopPending && !state.settingsPending;
    if (!current() || message.presentationReadonly
        || message.presentationSending || message.presentation.state !== 'pending') return;
    const id = message.presentation.id, version = message.presentationVersion || 0;
    const chosen = Object.fromEntries((message.presentation.data.questions || []).map(q => [q.id, message.presentationChoices?.[q.id] ?? q.recommended]));
    const url = `/api/projects/${encodeURIComponent(projectId)}/agent-nodes/${encodeURIComponent(nodeId)}/questions/${encodeURIComponent(id)}`;
    let answerable = true;
    const read = async (response, isAnswer = false) => {
        const data = await response.json();
        if (!isAnswer && data.answerable === false) answerable = false;
        if (!response.ok) throw Object.assign(new Error(agentNodeRefsError(data, `HTTP ${response.status}`)), { answerRejected: isAnswer });
        const p = data.presentation;
        if (!validAgentQuestionReceipt(p, id)) throw new Error(tr('smart.agentPresentInvalidReceipt'));
        if (data.delivery_error && current() && (message.presentationVersion || 0) === version) message.presentationDeliveryError = agentNodeRefsError({ detail: data.delivery_error }, tr('smart.agentPresentDeliveryUnconfirmed'));
        return p;
    };
    message.presentationSending = true;
    message.presentationError = '';
    message.presentationRequestError = '';
    renderAgentNode(nodeId);
    try {
        // A replayed/persisted pending record is not proof that its original runtime still accepts input.
        const fresh = await read(await fetch(url));
        if (!current()) return;
        if ((message.presentationVersion || 0) !== version || message.presentation.state !== 'pending') return;
        message.presentation = fresh;
        if (fresh.state !== 'pending') return;
        if (!answerable) throw new Error(tr('smart.agentPresentReadonly'));
        const questions = fresh.data?.questions;
        if (!Array.isArray(questions) || !questions.length || questions.some(q => !q || typeof q.id !== 'string'
            || !Array.isArray(q.options) || !q.options.some(option => option && typeof option.id === 'string' && option.id === q.recommended))) throw new Error(tr('smart.agentPresentInvalidReceipt'));
        if (useChoices && (Object.keys(chosen).length !== questions.length || questions.some(q => !q.options.some(option => option?.id === chosen[q.id])))) throw new Error(tr('smart.agentPresentChoicesChanged'));
        const answers = useChoices ? chosen : Object.fromEntries(questions.map(q => [q.id, q.recommended]));
        const receipt = await read(await fetch(`${url}/answers`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ answers }) }), true);
        if (!current()) return;
        if (receipt.state !== 'answered' || !receipt.answers || Object.keys(receipt.answers).length !== questions.length
            || questions.some(q => receipt.answers[q.id] !== answers[q.id])) throw new Error(tr('smart.agentPresentInvalidReceipt'));
        if ((message.presentationVersion || 0) === version) message.presentation = receipt;
    } catch (error) {
        // A lost response is ambiguous; an explicit server rejection must remain visible even after answer storage.
        if (current() && error.answerRejected) message.presentationRequestError = String(error.message || error);
        if (current() && message.presentation.state !== 'answered') message.presentationError = String(error.message || error);
    } finally {
        message.presentationSending = false;
        if (current()) renderAgentNode(nodeId);
    }
}

function bindAgentThought(thought, nodeId, state) {
    if (!thought) return;
    let previousOpen = Boolean(thought.open);
    const overrides = state.thoughtExpanded, epoch = state.viewEpoch;
    thought.addEventListener('toggle', () => {
        // Initial `open` and detached old rows can emit an asynchronous toggle.
        if (!thought.isConnected || agentTuiState.get(nodeId) !== state || epoch !== state.viewEpoch
            || overrides !== state.thoughtExpanded || previousOpen === thought.open) return;
        previousOpen = thought.open;
        overrides[thought.getAttribute('data-agent-thought')] = thought.open;
        scheduleAgentScrollLayout(state);
    });
}

function disposeAgentAttachmentDrop(state) {
    const binding = state.attachmentDrop;
    if (!binding) return;
    binding.mount.removeEventListener('dragover', binding.dragover);
    binding.mount.removeEventListener('drop', binding.drop);
    binding.observer?.disconnect();
    state.attachmentDrop = null;
}

function bindAgentAttachmentDrop(el, nodeId, projectId, state) {
    // The outer mount outlives the rebuilt body. Do not capture any of its replaceable descendants.
    const mount = el.closest?.('[data-id]') || el;
    if (state.attachmentDrop?.mount === mount && state.attachmentDrop.projectId === projectId) return;
    disposeAgentAttachmentDrop(state);
    const binding = { mount, projectId, dragover(event) {
        if (Array.from(event.dataTransfer?.types || []).includes('Files')) {
            event.preventDefault();
            event.stopPropagation();
        }
    }, drop(event) {
        const files = Array.from(event.dataTransfer?.files || []);
        if (!files.length) return;
        event.preventDefault();
        event.stopPropagation();
        if (agentTuiState.get(nodeId) === state && agentViewCanvasId() === projectId
            && !agentIsReadonly(state) && !state.attachWorking) handleAgentAttachments(nodeId, projectId, files);
    } };
    state.attachmentDrop = binding;
    mount.addEventListener('dragover', binding.dragover);
    mount.addEventListener('drop', binding.drop);
    if (typeof MutationObserver === 'function' && document.documentElement) {
        binding.observer = new MutationObserver(() => {
            if (state.attachmentDrop === binding && mount.isConnected === false) disposeAgentAttachmentDrop(state);
        });
        binding.observer.observe(document.documentElement, { childList: true, subtree: true });
    }
}

function bindAgentNodeControls(el, node){
    agentSyncHostView(node, getAgentTuiState(node.id));
    agentNodeRefsBind(el, node);
    const nodeId = node.id;
    const projectId = agentViewCanvasId();

    // Normal binding must honor reconnect backoff instead of starting a new connection on each render (#280).
    connectAgentWebSocket(nodeId, projectId);
    const initialState = getAgentTuiState(nodeId);
    if (!initialState.historyLoaded && !initialState.historyBlocked && !initialState._replayInFlight) replayAgentEvents(nodeId, initialState);

    const historyRetry = el.querySelector('[data-agent-events-retry]');
    if (historyRetry) historyRetry.addEventListener('click', event => {
        event.stopPropagation();
        const state = getAgentTuiState(nodeId);
        if (state.historyRetry === 'older') loadOlderAgentEvents(nodeId, state);
        else {
            if (state.historyRetry === 'reload') { state.historyLoaded = false; state.lastSeq = 0; }
            replayAgentEvents(nodeId, state);
        }
    });
    const olderHistory = el.querySelector('[data-agent-events-older]');
    if (olderHistory) olderHistory.addEventListener('click', event => {
        event.stopPropagation();
        loadOlderAgentEvents(nodeId, getAgentTuiState(nodeId));
    });

    const stopStatus = el.querySelector('[data-agent-stop-status]');
    if (stopStatus) stopStatus.addEventListener('click', event => {
        event.stopPropagation();
        const state = getAgentTuiState(nodeId);
        if (state.stopStatusTimer) clearTimeout(state.stopStatusTimer);
        pollAgentStopStatus(nodeId, projectId, state, state.viewEpoch);
    });

    el.querySelectorAll('[data-agent-runtime-action]').forEach(button => {
        button.addEventListener('mousedown', event => event.stopPropagation());
        button.addEventListener('click', event => {
            event.stopPropagation();
            const state = getAgentTuiState(nodeId);
            const action = button.getAttribute('data-agent-runtime-action');
            if (action === 'reconnect') reconnectAgentRuntime(nodeId, projectId, state);
            else if (action === 'restart') restartAgentRuntime(nodeId, projectId, state);
            else if (action === 'dismiss-issue' && state.runtimeIssue) {
                state.runtimeIssue.dismissed = true;
                renderAgentNode(nodeId);
            } else if (action === 'dismiss-notice') {
                state.runtimeNotice = null;
                renderAgentNode(nodeId);
            }
        });
    });

    bindAgentMessageActions(el, nodeId, projectId);
    const presentationState = getAgentTuiState(nodeId), presentationEpoch = presentationState.viewEpoch;
    bindAgentPlanControls(el, nodeId, projectId, presentationState, presentationEpoch);
    for (const attr of ['data-agent-question-answer', 'data-agent-question-submit']) el.querySelectorAll(`[${attr}]`).forEach(button => {
        const message = presentationState.messages.find(row => row.presentation?.id === button.getAttribute(attr));
        button.addEventListener('mousedown', event => event.stopPropagation());
        button.addEventListener('click', event => {
            event.stopPropagation();
            if (message && button.isConnected !== false) answerAgentPresentation(nodeId, projectId, presentationState, presentationEpoch, message, attr === 'data-agent-question-submit');
        });
    });
    el.querySelectorAll('[data-agent-question-choice]').forEach(input => {
        const message = presentationState.messages.find(row => row.presentation?.id === input.getAttribute('data-agent-question-owner'));
        if (!message) return;
        const owns = agentPresentationOwner(nodeId, projectId, presentationState, presentationEpoch, message);
        input.addEventListener('mousedown', event => event.stopPropagation());
        input.addEventListener('keydown', event => event.stopPropagation());
        input.addEventListener('change', event => {
            event.stopPropagation();
            if (!owns() || input.isConnected === false || message.presentationReadonly || message.presentationSending || message.presentation.state !== 'pending') return;
            const id = input.getAttribute('data-agent-question-choice'), question = message.presentation.data.questions.find(q => q.id === id);
            if (question?.options.some(option => option.id === input.value)) message.presentationChoices = { ...message.presentationChoices, [id]: input.value };
        });
    });

    const toolRows = el.querySelectorAll('[data-tool-call-id]');
    toolRows.forEach(row => {
        row.addEventListener('click', event => {
            event.stopPropagation();
            const toolCallId = row.getAttribute('data-tool-call-id');
            const state = getAgentTuiState(nodeId);
            const activity = state.toolActivities.get(toolCallId);
            if (activity) {
                activity.expanded = !activity.expanded;
                renderAgentNode(nodeId);
            }
        });
    });

    el.querySelectorAll('[data-tool-group]').forEach(groupEl => {
        groupEl.addEventListener('mousedown', event => event.stopPropagation());
        groupEl.addEventListener('toggle', () => {
            const gState = getAgentTuiState(nodeId);
            gState.toolGroupExpanded = gState.toolGroupExpanded || {};
            gState.toolGroupExpanded[groupEl.getAttribute('data-tool-group')] = groupEl.open;
            scheduleAgentScrollLayout(gState);
        });
    });

    const thoughtState = getAgentTuiState(nodeId), thoughtEpoch = thoughtState.viewEpoch;
    el.querySelectorAll('[data-agent-diff-details]').forEach(details => {
        const id = details.getAttribute('data-agent-diff-details');
        const owner = thoughtState.messages.find(message => message.presentation?.id === id);
        details.addEventListener('toggle', () => {
            if (!owner || !details.isConnected || agentTuiState.get(nodeId) !== thoughtState || thoughtEpoch !== thoughtState.viewEpoch) return;
            owner.diffExpanded = details.open;
            scheduleAgentScrollLayout(thoughtState);
        });
    });
    el.querySelectorAll('[data-agent-thought]').forEach(thought => bindAgentThought(thought, nodeId, thoughtState));
    el.querySelectorAll('[data-agent-step-jump]').forEach(button => {
        button.addEventListener('mousedown', event => event.stopPropagation());
        button.addEventListener('click', event => {
            event.stopPropagation();
            const id = button.getAttribute('data-agent-step-jump');
            if (canvasState.nodes.some(node => node.id === id) && typeof focusRevealNode === 'function') focusRevealNode(id);
        });
    });

    el.querySelectorAll('[data-expand-output]').forEach(btn => {
        btn.addEventListener('mousedown', event => event.stopPropagation());
        btn.addEventListener('click', event => {
            event.stopPropagation();
            const gState = getAgentTuiState(nodeId);
            const activity = gState.toolActivities.get(btn.getAttribute('data-expand-output'));
            if (activity) {
                activity.resultExpanded = !activity.resultExpanded;
                renderAgentNode(nodeId);
            }
        });
    });

    const inputEl = el.querySelector('[data-agent-tui-input]');
    const state0 = getAgentTuiState(nodeId);
    if (inputEl) {
        inputEl.addEventListener('mousedown', event => event.stopPropagation());
        inputEl.addEventListener('input', () => {
            state0.draft = inputEl.value;
            agentTuiAutoGrow(inputEl);
        });
        inputEl.addEventListener('compositionstart', () => { state0.composing = true; });
        inputEl.addEventListener('compositionend', () => {
            state0.composing = false;
            state0.draft = inputEl.value;
            if (state0.pendingRerender) {
                state0.pendingRerender = false;
                renderAgentNode(nodeId);
                // renderAgentNode restores focus and the current selection, not forcibly the end.
            }
            // Dock changes must wait for compositionend to preserve the IME session (#407).
            if (state0.pendingDock !== undefined) {
                const request = state0.pendingDock;
                state0.pendingDock = undefined;
                prepareAgentDockContinuation(request);
                agentDockSet(request.nodeId, request.dockSide);
            }
        });
        inputEl.addEventListener('keydown', event => {
            event.stopPropagation();
            if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { // #252：IME 候选确认回车不触发发送
                event.preventDefault();
                agentTuiSendInput(inputEl, nodeId, projectId);
            }
        });
    }

    const sendBtn = el.querySelector('[data-agent-send]');
    if (sendBtn) {
        sendBtn.addEventListener('mousedown', event => event.stopPropagation());
        sendBtn.addEventListener('click', event => {
            event.stopPropagation();
            agentTuiSendInput(inputEl, nodeId, projectId);
        });
    }

    const steerBtn = el.querySelector('[data-agent-steer]');
    if (steerBtn) {
        steerBtn.addEventListener('mousedown', event => event.stopPropagation());
        steerBtn.addEventListener('click', event => {
            event.stopPropagation();
            agentTuiSendInput(el.querySelector('[data-agent-tui-input]'), nodeId, projectId, 'steer');
        });
    }

    const followupBtn = el.querySelector('[data-agent-followup]');
    if (followupBtn) {
        followupBtn.addEventListener('mousedown', event => event.stopPropagation());
        followupBtn.addEventListener('click', event => {
            event.stopPropagation();
            agentTuiSendInput(el.querySelector('[data-agent-tui-input]'), nodeId, projectId, 'follow_up');
        });
    }

    el.querySelectorAll('[data-agent-abort]').forEach(abortBtn => {
        abortBtn.addEventListener('mousedown', event => event.stopPropagation());
        abortBtn.addEventListener('click', event => {
            event.stopPropagation();
            sendAgentAbort(nodeId, projectId);
        });
    });

    bindAgentBatchRecovery(el, nodeId, initialState);
    el.querySelectorAll('[data-agent-approval-id]').forEach(card => {
        const confirmation = initialState.pendingConfirms.get(card.getAttribute('data-agent-approval-id'));
        if (!confirmation) return;
        bindAgentBatchControls(card, nodeId, projectId, initialState, confirmation);
        card.querySelectorAll('[data-agent-confirm-approve],[data-agent-confirm-reject]').forEach(button => {
            const approved = button.hasAttribute('data-agent-confirm-approve');
            let mayApprove;
            if (approved && typeof window.ffDialog?.guardApproval === 'function') {
                // Live updates remount cards; they must not restart the original approval cooldown (#556).
                if (!agentApprovalTimes.has(confirmation)) agentApprovalTimes.set(confirmation, performance.now());
                mayApprove = window.ffDialog.guardApproval(button, agentApprovalTimes.get(confirmation));
            }
            button.addEventListener('mousedown', event => event.stopPropagation());
            button.addEventListener('click', event => {
                event.stopPropagation();
                if (button.isConnected && !button.disabled && (!mayApprove || mayApprove())) {
                    sendAgentConfirm(nodeId, projectId, approved, confirmation);
                }
            });
        });
    });

    el.querySelectorAll('[data-agent-model-picker],[data-agent-effort-picker]').forEach(button => {
        button.addEventListener('mousedown', event => event.stopPropagation());
        button.addEventListener('click', event => { event.stopPropagation(); openAgentModelPicker(nodeId, projectId, button.hasAttribute('data-agent-effort-picker') ? 'effort' : 'model', button); });
    });
    const hostPicker = /** @type {HTMLDetailsElement|null} */ (el.querySelector('.agent-tui-host-picker'));
    if (hostPicker) {
        const summary = hostPicker.querySelector('[data-agent-host-picker]');
        hostPicker.addEventListener('mousedown', event => event.stopPropagation());
        summary.addEventListener('click', event => {
            event.stopPropagation();
            if (summary.getAttribute('aria-disabled') === 'true') event.preventDefault();
        });
        hostPicker.addEventListener('keydown', event => {
            if (event.key !== 'Escape' || !hostPicker.open) return;
            event.preventDefault();
            event.stopPropagation();
            hostPicker.open = false;
            summary.focus({preventScroll: true});
        });
        hostPicker.querySelectorAll('[data-agent-host-choice]').forEach(option => option.addEventListener('click', event => {
            event.stopPropagation();
            hostPicker.open = false;
            summary.focus({preventScroll: true});
            agentSelectHost(nodeId, projectId, option.getAttribute('data-agent-host-choice'));
        }));
    }
    const viewCurrent = el.querySelector('[data-agent-view-current]');
    if (viewCurrent) viewCurrent.addEventListener('click', event => { event.stopPropagation(); agentViewHost(nodeId, projectId, getAgentTuiState(nodeId).activeHost); });
    const resumeHost = el.querySelector('[data-agent-resume-host]');
    if (resumeHost) resumeHost.addEventListener('click', event => { event.stopPropagation(); agentSelectHost(nodeId, projectId, getAgentTuiState(nodeId).viewHost); });

    // Legacy /model seam remains supported; product controls use the atomic picker.
    const modelSelect = el.querySelector('[data-agent-model]');
    if (modelSelect) {
        modelSelect.addEventListener('mousedown', event => event.stopPropagation());
        modelSelect.addEventListener('change', event => {
            event.stopPropagation();
            const model = modelSelect.value;
            setAgentModel(nodeId, projectId, model);
        });
    }

    el.querySelectorAll('[data-agent-autonomy-choice]').forEach(option => {
        option.addEventListener('mousedown', event => event.stopPropagation());
        option.addEventListener('click', event => {
            event.stopPropagation();
            const s = getAgentTuiState(nodeId);
            if (agentIsReadonly(s) || agentParametersLocked(s) || option.getAttribute('aria-pressed') === 'true') return;
            setAgentAutonomy(nodeId, projectId, option.getAttribute('data-agent-autonomy-choice'));
        });
    });

    bindAgentMoreControls(el, node);

    const forkBtn = el.querySelector('[data-agent-fork]');
    if (forkBtn) {
        forkBtn.addEventListener('mousedown', event => event.stopPropagation());
        forkBtn.addEventListener('click', event => {
            event.stopPropagation();
            const state = getAgentTuiState(nodeId);
            if (!agentIsReadonly(state) && !agentParametersLocked(state) && state.activeHost === 'pi') showForkPicker(nodeId, projectId);
        });
    }

    const cliBtn = el.querySelector('[data-agent-cli]');
    if (cliBtn) {
        cliBtn.addEventListener('mousedown', event => event.stopPropagation());
        cliBtn.addEventListener('click', event => {
            event.stopPropagation();
            showAgentCliTakeover(nodeId, projectId);
        });
    }

    const attachBtn = el.querySelector('[data-agent-attach]');
    const fileInput = el.querySelector('[data-agent-tui-file]');
    if (attachBtn && fileInput) {
        attachBtn.addEventListener('mousedown', event => event.stopPropagation());
        attachBtn.addEventListener('click', event => {
            event.stopPropagation();
            fileInput.click();
        });
        fileInput.addEventListener('change', event => {
            const files = Array.from(fileInput.files || []);
            fileInput.value = '';
            if (files.length) handleAgentAttachments(nodeId, projectId, files);
        });
    }
    bindAgentAttachmentDrop(el, nodeId, projectId, initialState);
    el.querySelectorAll('[data-agent-attach-remove]').forEach(btn => {
        btn.addEventListener('mousedown', event => event.stopPropagation());
        btn.addEventListener('click', event => {
            event.stopPropagation();
            const idx = Number(btn.getAttribute('data-agent-attach-remove'));
            const s = getAgentTuiState(nodeId);
            if (s && s.pendingImages && s.pendingImages[idx]) {
                s.pendingImages.splice(idx, 1);
                renderAgentNode(nodeId);
            }
        });
    });

    bindAgentScroll(el, initialState);
    agentBindConfirmCountdowns(el, initialState);
    agentCompletionBridge()?.bind(el, nodeId, initialState);
}

function renderAgentNode(nodeId) {
    const st314 = agentTuiState.get(nodeId);
    if (st314 && st314._batchHistory) return;
    agentSyncConfirmTitle();
    // Native IME and in-progress plan edits must not be remounted by unrelated live events.
    if (st314 && st314.composing) { st314.pendingRerender = true; return; }

    const el = document.querySelector(`[data-id="${nodeId}"]`);
    if (!el) return;
    const active = document.activeElement;
    const planEditor = active?.closest?.('[data-agent-plan-editor]');
    const planFocus = planEditor && el.contains?.(active) ? {
        owner: active.getAttribute('data-agent-plan-owner'), task: active.getAttribute('data-agent-plan-draft'),
        field: active.getAttribute('data-agent-plan-field'), start: active.selectionStart, end: active.selectionEnd,
    } : null;
    if (planFocus && st314 && !st314.presentationRenderAllowed && !st314.viewNeedsMount
        && canvasState.nodes.some(node => node.id === nodeId && agentNodeHost(node) === st314.viewHost)) {
        st314.planDraftRerender = true;
        return;
    }
    if (st314) st314.planDraftRerender = false;

    const prevBody = el.querySelector('[data-agent-tui-body]');
    const queueTop = el.querySelector('.agent-approval-queue')?.scrollTop;
    const prevInput = el.querySelector('[data-agent-tui-input]');
    const mountingHost = st314 && st314.viewNeedsMount;
    const hadFocus = !mountingHost && prevInput && document.activeElement === prevInput;
    const selStart = prevInput ? prevInput.selectionStart : 0;
    const selEnd = prevInput ? prevInput.selectionEnd : 0;
    if (st314) agentCaptureComposer(st314, nodeId);
    if (prevBody && st314 && !mountingHost) captureAgentScroll(st314, prevBody);
    if (prevInput && st314 && !mountingHost) st314.draft = prevInput.value;

    const node = canvasState.nodes.find(n => n.id === nodeId);
    if (!node) return;

    const previousHost = st314 && st314.viewHost;
    if (st314) agentSyncHostView(node, st314);
    const changedHost = st314 && (mountingHost || previousHost !== st314.viewHost);
    const restoreFocus = changedHost ? st314.inputFocus : null;

    const imgs = node.images || [];
    const scale = nodeScale(node);
    const layout = imageLayout(imgs, scale, node);
    if (!layout) return;

    const body = nodeBodyHtml(node, layout);
    const bodyContainer = el.querySelector('.node-body');
    if (bodyContainer) {
        if (st314) disposeAgentScroll(st314);
        bodyContainer.innerHTML = body;
        bindAgentNodeControls(bodyContainer, node);
        const queue = bodyContainer.querySelector('.agent-approval-queue');
        if (queue && !changedHost && queueTop) queue.scrollTop = queueTop;
        if (st314) st314.viewNeedsMount = false;
        const focus = restoreFocus || (!changedHost && st314 ? st314.inputFocus : null);
        const newInput = bodyContainer.querySelector('[data-agent-tui-input]');
        if (newInput && !newInput.disabled && (focus || (!changedHost && prevInput))) {
            // A focused history reader must not steal the composer's selection when live events rebuild it.
            if (focus?.focused || (!changedHost && hadFocus)) newInput.focus({ preventScroll: true });
            newInput.setSelectionRange(focus ? focus.start : selStart, focus ? focus.end : selEnd, focus?.direction);
            if (focus) newInput.scrollTop = focus.scrollTop;
        }
        if (planFocus && !changedHost) {
            const input = [...bodyContainer.querySelectorAll('[data-agent-plan-draft]')].find(input => input.getAttribute('data-agent-plan-owner') === planFocus.owner
                && input.getAttribute('data-agent-plan-draft') === planFocus.task && input.getAttribute('data-agent-plan-field') === planFocus.field);
            if (input && !input.disabled) {
                input.focus({ preventScroll: true });
                if (typeof planFocus.start === 'number') input.setSelectionRange?.(planFocus.start, planFocus.end);
            }
        }
    }

    const more = el.querySelector('[data-agent-more-content]');
    if (more) {
        more.innerHTML = agentMoreActionsHtml(node);
        bindAgentMoreControls(more, node);
        bindAgentHeadControls(more, node);
    }
    const headMeta = el.querySelector('.node-head-meta');
    if (headMeta) {
        headMeta.innerHTML = agentCardStatusHtml(nodeId);
    }
    const strip = el.querySelector('[data-agent-dock-expand]');
    const badge = strip?.querySelector('.agent-dock-pending');
    if (badge) {
        badge.innerHTML = agentApprovalBadge(nodeId);
        const label = badge.firstElementChild?.getAttribute('aria-label');
        strip.setAttribute('aria-label', label ? `展开停靠面板 · ${label}` : '展开停靠面板');
    }
}

function bindAgentTaskNodeControls(el, node){
    el.querySelectorAll('[data-agent-result-link]').forEach(link => {
        link.addEventListener('mousedown', event => event.stopPropagation());
        link.addEventListener('click', event => {
            event.preventDefault();
            event.stopPropagation();
            const resultId = String(link.dataset.agentResultLink || '');
            const result = canvasState.nodes.find(item => String(item.id || '') === resultId);
            if(!result) return;
            canvasState.selectedId = result.id;
            canvasState.selectedIds = [];
            canvasState.selectedImage = {nodeId:'', index:-1};
            centerViewportOnWorldPoint({x:Number(result.x || 0) + 120, y:Number(result.y || 0) + 100});
            render();
        });
    });
}

// ============ #407 D1：Agent 节点停靠（左/右贴边，不随画布缩放/平移） ============
// 数据模型：只有 node.dock ∈ {'left','right'}（无=浮动）和 node.w 随画布持久化。
// 收起/手动展开只在内存 Set 中，刷新后按当前视口重判；不写节点，不触发保存。
// 三种形态同一实体：会话/消息/草稿全在 agentTuiState（按 nodeId），停靠只换 DOM 挂载位置，
// 不动 agentTuiState、不改 node.x/y、不动视口。全量 render() 跳过停靠节点，
// 消息/流式更新走 renderAgentNode 就地路径（它按 [data-id] 全文档查找，元素在停靠槽里同样工作）——
// 所以输入/IME 永不被全量重建打断（#314 同一原因）；只有显式切换形态才搬 DOM，搬前抓焦点/选区、搬完恢复。
const AGENT_DOCK_GAP = 12;              // 收起窄条与屏幕边缘的间距（CSS .agent-dock-node left/right）
const AGENT_DOCK_COLLAPSED_W = 44;      // 窄条态宽度
const AGENT_DOCK_NARROW_VW = 900;       // 视口宽低于此值 → 自动收起（只收不展，展开由用户手动）
const AGENT_DOCK_CLEAR_VW = 480;        // 保留给画布的中央空间
const AGENT_DOCK_MIN_W = 330;
const AGENT_DOCK_DEFAULT_W = 480;
const AGENT_DOCK_LAYOUT_KEY = 'ff.agentDock.layout.v1';
let agentDockLayout = readAgentDockLayout();
let agentDockResizePreview = null;

function readAgentDockLayout(){
    try {
        const value = JSON.parse(localStorage.getItem(AGENT_DOCK_LAYOUT_KEY));
        if(Number.isSafeInteger(value?.width) && value.width >= AGENT_DOCK_MIN_W && typeof value.collapsed === 'boolean') return value;
    } catch (_error) { /* #348: unavailable or malformed browser storage keeps the legacy layout. */ }
    return null;
}

function rememberAgentDockLayout(width, collapsed){
    if(agentDockLayout?.width === width && agentDockLayout.collapsed === collapsed) return;
    agentDockLayout = {width, collapsed};
    try {
        localStorage.setItem(AGENT_DOCK_LAYOUT_KEY, JSON.stringify(agentDockLayout));
    } catch (_error) { /* #348: an unavailable store must not undo the current page's layout. */ }
}

function agentDockState(node){
    return node && (node.dock === 'left' || node.dock === 'right') ? node.dock : null;
}

const agentDockCollapsed = new Set();
const agentDockUserExpanded = new Set();

function agentDockIsCollapsed(nodeId){
    return agentDockLayout?.collapsed === true || agentDockCollapsed.has(nodeId);
}

function agentDockForget(nodeId){
    agentDockCollapsed.delete(nodeId);
    agentDockUserExpanded.delete(nodeId);
}

// 旧数据兼容：按 canvasState.nodes 顺序保留首个 Agent 的有效 dock。
// 必须在 render 过滤 world 节点之前运行，不能等到尾部同步时才释放其它节点。
function normalizeAgentDockNodes(nodes){
    let kept = false;
    (nodes || []).forEach(node => {
        delete node.dockCollapsed;
        if(!agentDockState(node)) return;
        if(!isSmartAgentNode(node) || kept){
            node.dock = null;
            agentDockForget(node.id);
        } else {
            kept = true;
        }
    });
}

function agentDockNodeWidth(node){
    const w = Number(node && node.w);
    const base = Number.isFinite(w) && w > 24 ? w : AGENT_DOCK_DEFAULT_W;
    return Math.max(AGENT_DOCK_MIN_W, Math.round(base));
}

function agentDockMaxWidth(){
    return Math.max(AGENT_DOCK_MIN_W, window.innerWidth - AGENT_DOCK_CLEAR_VW);
}

function clampAgentDockWidth(width){
    return Math.min(agentDockMaxWidth(), Math.max(AGENT_DOCK_MIN_W, Math.round(width)));
}

function agentDockDisplayWidth(node, element){
    const preview = agentDockResizePreview;
    const wanted = preview && preview.element === element && preview.side === node.dock ? preview.width : agentDockLayout?.width;
    // Preserve the existing node-based fallback until the first local layout change.
    return wanted === undefined ? agentDockNodeWidth(node) : clampAgentDockWidth(wanted);
}

function agentDockElement(nodeId){
    return document.querySelector(`#agentDock .agent-dock-node[data-id="${CSS.escape(String(nodeId))}"]`);
}

function agentDockBodyEl(nodeId){
    const el = agentDockElement(nodeId) || document.querySelector(`#world .image-node[data-id="${CSS.escape(String(nodeId))}"]`);
    return el;
}

// 切换形态前抓输入焦点/选区（#314 同款手法；草稿已在 agentTuiState.draft，重建模板会自动注入）
function agentDockCaptureFocus(nodeId){
    const el = agentDockBodyEl(nodeId);
    const input = el && el.querySelector('[data-agent-tui-input]');
    if(!input || document.activeElement !== input) return null;
    return { selStart: input.selectionStart, selEnd: input.selectionEnd };
}

function agentDockRestoreFocus(nodeId, info){
    if(!info) return;
    const el = agentDockBodyEl(nodeId);
    const input = el && el.querySelector('[data-agent-tui-input]');
    if(!input) return;
    try {
        input.focus({preventScroll:true});
        input.setSelectionRange(info.selStart, info.selEnd);
    } catch (e) { /* #348: 防御性——焦点/选区恢复失败不影响停靠切换功能（元素已到位） */ }
}

// 停靠节点 DOM（与画布节点同一 markup 族，去掉画布专属件：hint/端口/拖柄/浮动删除钮/工具栏）。
// 头部与 render() 一致：title + head-meta（状态段）+ node-actions（含 agentHeadActionButtonsHtml）。
function agentDockNodeHtml(node){
    const nodeId = String(node.id);
    const scale = nodeScale(node);
    const layout = imageLayout(node.images || [], scale, node) || { width: 480, height: 360 };
    const title = node.title || 'Agent';
    const bodyId = `agent-dock-body-${escapeAttr(nodeId)}`;
    return `<div class="image-node agent-smart-node agent-dock-node dock-${node.dock}${agentDockIsCollapsed(nodeId) ? ' dock-collapsed' : ''}${isNodeSelected(nodeId) ? ' selected' : ''}" data-id="${escapeHtml(nodeId)}">
        <div class="node-head"><div class="node-title"><span class="agent-title-kind">Agent</span>${escapeHtml(title)}</div><div class="node-head-meta">${agentCardStatusHtml(nodeId)}</div><div class="node-actions">${agentHeadActionButtonsHtml(node)}</div></div>
        <div class="node-body" id="${bodyId}">${nodeBodyHtml(node, layout)}</div>
        <div class="agent-dock-resize" data-agent-dock-resize role="separator" tabindex="0" aria-orientation="vertical" aria-controls="${bodyId}" aria-label="${escapeAttr(tr('smart.agentDockResize'))}" title="${escapeAttr(tr('smart.agentDockResizeHint'))}"></div>
        <button type="button" class="dock-collapse-strip" data-agent-dock-expand="${escapeAttr(nodeId)}" title="展开停靠面板" aria-label="展开停靠面板"><svg class="ico" aria-hidden="true"><use href="#i-generate"/></svg><span class="dock-strip-title">${escapeHtml(title)}</span><span class="agent-dock-pending">${agentApprovalBadge(nodeId)}</span></button>
    </div>`;
}

// Width gestures have no canvas history or save hooks; only presentation and local storage change.
function bindAgentDockWidth(el, nodeId){
    const handle = el.querySelector('[data-agent-dock-resize]');
    if(!handle) return;
    let gesture = null;
    const activeNode = () => !el.classList.contains('drag-out') && agentDockElement(nodeId) === el && !agentDockIsCollapsed(nodeId)
        ? canvasState.nodes.find(node => node.id === nodeId && agentDockState(node)) : null;
    const commit = width => {
        rememberAgentDockLayout(clampAgentDockWidth(width), false);
        syncAgentDock();
    };
    const widthAt = event => gesture.startWidth + (event.clientX - gesture.startX) * (gesture.side === 'left' ? 1 : -1);
    handle.addEventListener('pointerdown', event => {
        const node = activeNode();
        if(!node || gesture || event.button !== 0 || !event.isPrimary) return;
        event.preventDefault();
        event.stopPropagation();
        handle.setPointerCapture(event.pointerId);
        gesture = {id:event.pointerId, side:node.dock, startX:event.clientX, startWidth:agentDockDisplayWidth(node, el)};
    });
    handle.addEventListener('pointermove', event => {
        if(gesture?.id !== event.pointerId || activeNode()?.dock !== gesture.side || event.clientX === gesture.startX && !agentDockResizePreview) return;
        agentDockResizePreview = {element:el, side:gesture.side, width:widthAt(event)};
        syncAgentDock();
    });
    const finish = event => {
        if(gesture?.id !== event.pointerId) return;
        const width = widthAt(event);
        const changed = event.type === 'pointerup' && activeNode()?.dock === gesture.side && event.clientX !== gesture.startX;
        gesture = null;
        if(agentDockResizePreview?.element === el) agentDockResizePreview = null;
        if(changed) commit(width);
        else syncAgentDock();
    };
    ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(type => handle.addEventListener(type, finish));
    handle.addEventListener('click', event => event.stopPropagation());
    handle.addEventListener('dblclick', event => {
        event.stopPropagation();
        if(activeNode()) commit(AGENT_DOCK_DEFAULT_W);
    });
    handle.addEventListener('keydown', event => {
        const node = activeNode();
        if(!node || gesture || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        const direction = node.dock === 'left' ? 1 : -1;
        const width = agentDockDisplayWidth(node, el);
        let next;
        switch(event.key){
            case 'Home': next = AGENT_DOCK_MIN_W; break;
            case 'End': next = agentDockMaxWidth(); break;
            case 'ArrowLeft': next = width - 16 * direction; break;
            case 'ArrowRight': next = width + 16 * direction; break;
            default: return;
        }
        event.preventDefault();
        event.stopPropagation();
        commit(next);
    });
}

// bindNodeEvents only covers nodes inside #world; the dock slot binds its own.
function bindAgentDockNodeControls(el, node){
    if(!el || !node) return;
    bindAgentNodeControls(el, node);
    bindAgentHeadControls(el, node);
    el.onclick = e => {
        e.stopPropagation();
        const nodeNow = canvasState.nodes.find(n => n.id === node.id);
        if(nodeNow) hideRunTimerForNode(nodeNow);
        // A dock is a control surface, not a canvas selection target.
        syncAgentInputNodeRefs(node.id);
    };
    el.querySelectorAll('[data-agent-dock-expand]').forEach(btn => {
        btn.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); agentDockCollapseToggle(node.id); });
    });
    bindAgentDockWidth(el, node.id);
    bindAgentDockDragOut(el, node.id);
}

// 停靠态拖节点头拖出画布 → 落回浮动（落点=世界坐标；拖回停靠区则不动）
function bindAgentDockDragOut(el, nodeId){
    const head = el.querySelector('.node-head');
    if(!head) return;
    head.addEventListener('mousedown', e => {
        if(e.button !== 0) return;
        if(e.target.closest('.agent-tui-more,button,select,input,textarea,a')) return;
        e.preventDefault();
        const startX = e.clientX, startY = e.clientY;
        const rect = el.getBoundingClientRect();
        const grabDX = startX - rect.left, grabDY = startY - rect.top;
        let dragging = false;
        const onMove = ev => {
            if(!dragging && Math.hypot(ev.clientX - startX, ev.clientY - startY) > 6){
                dragging = true;
                el.classList.add('drag-out');
            }
            if(dragging){
                el.style.left = (ev.clientX - grabDX) + 'px';
                el.style.top = (ev.clientY - grabDY) + 'px';
            }
        };
        const cleanup = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
            window.removeEventListener('pointercancel', onCancel);
            window.removeEventListener('blur', onCancel);
            el.classList.remove('drag-out');
            el.style.left = ''; el.style.top = '';
        };
        const onCancel = () => { cleanup(); dragging = false; };
        const onUp = ev => {
            cleanup();
            if(!dragging || Math.hypot(ev.clientX - startX, ev.clientY - startY) <= 6) return;
            const node = canvasState.nodes.find(n => n.id === nodeId);
            const worldEl = document.getElementById('world');
            const inWorld = worldEl && worldEl.getBoundingClientRect()
                && ev.clientX >= worldEl.getBoundingClientRect().left && ev.clientX <= worldEl.getBoundingClientRect().right
                && ev.clientY >= worldEl.getBoundingClientRect().top && ev.clientY <= worldEl.getBoundingClientRect().bottom;
            if(isSmartAgentNode(node) && inWorld){
                const p = screenToWorld(ev);
                const x = Math.round(p.x - 20), y = Math.round(p.y - 20);
                if(!agentDockState(node) && node.x === x && node.y === y) return;
                const action = beginAgentCanvasHumanEdit([node], ['dock', 'x', 'y'], 'user');
                if(action) canvasCore.pushUndo();
                agentDockHumanIntentVersion++;
                node.x = x;
                node.y = y;
                node.dock = null;
                agentDockForget(nodeId);
                finishAgentCanvasHumanEdit(action);
                scheduleSave && scheduleSave();
                render(); // 全量重建：world 里重新出节点，syncAgentDock 卸载停靠元素
            } else {
                render(); // 拖回停靠区：原样恢复
            }
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
        window.addEventListener('pointercancel', onCancel);
        window.addEventListener('blur', onCancel);
    });
}

// IME carries explicit intent, never a field snapshot or an action timestamp.
// A newer manual request (including a no-op) cancels older queued intentions.
const agentDockHumanIntents = new WeakMap();
let agentDockHumanIntentVersion = 0;
let agentDockContinuation = null;
function prepareAgentDockContinuation(request){
    agentDockContinuation = {request, intent:agentDockHumanIntents.get(request)};
    agentDockHumanIntents.delete(request);
}

// 设置停靠侧（null=按钮取回原坐标）。最多一个 Agent 停靠；替换不改任何 x/y。
// #314：目标或被取回者正在 IME 组合时，整次切换延后到阻塞者 compositionend。
function agentDockSet(nodeId, dockSide, {actor=null}={}){
    if (agentCanvasWriteLocked()) return;
    // Consume before validation/no-op exits so no actor can reach a later call.
    const continuation = agentDockContinuation;
    agentDockContinuation = null;
    const intent = actor === 'user'
        ? {version:++agentDockHumanIntentVersion, projectId:agentProjectId()}
        : continuation?.request.nodeId === nodeId && continuation.request.dockSide === dockSide ? continuation.intent : null;
    if(intent && (intent.version !== agentDockHumanIntentVersion || intent.projectId !== agentProjectId())) return;
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if(!isSmartAgentNode(node)) return;
    const side = (dockSide === 'left' || dockSide === 'right') ? dockSide : null;
    const displaced = side ? canvasState.nodes.filter(n => n !== node && isSmartAgentNode(n) && agentDockState(n)) : [];
    const affected = [node, ...displaced];
    const changed = affected.filter(n => agentDockState(n) !== (n === node ? side : null));
    if(!changed.length) return; // no absent→null normalization or same-side history
    const blocker = affected.find(n => agentTuiState.get(n.id)?.composing);
    if(blocker){
        const request = {nodeId, dockSide:side};
        agentTuiState.get(blocker.id).pendingDock = request;
        if(intent) agentDockHumanIntents.set(request, intent);
        return;
    }
    const action = beginAgentCanvasHumanEdit(changed, ['dock'], intent ? 'user' : null);
    if(action) canvasCore.pushUndo();
    const focus = affected.map(n => ({nodeId:n.id, info:agentDockCaptureFocus(n.id)})).find(item => item.info);
    displaced.forEach(n => {
        n.dock = null;
        agentDockForget(n.id);
    });
    if(changed.includes(node)) node.dock = side;
    if(!side) agentDockForget(nodeId);
    finishAgentCanvasHumanEdit(action);
    if(typeof scheduleSave === 'function') scheduleSave();
    render(); // world 重建 + 尾部 syncAgentDock；收起态仅在同步入口按视口判断
    if(focus) agentDockRestoreFocus(focus.nodeId, focus.info);
}

function agentDockCollapseToggle(nodeId){
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if(!node || !agentDockState(node)) return;
    const collapsed = !agentDockIsCollapsed(nodeId);
    if(collapsed){
        agentDockCollapsed.add(nodeId);
        agentDockUserExpanded.delete(nodeId);
    } else {
        agentDockCollapsed.delete(nodeId);
        agentDockUserExpanded.add(nodeId); // 手动展开只在本页覆盖窄视口判定。
    }
    rememberAgentDockLayout(agentDockLayout?.width ?? agentDockNodeWidth(node), collapsed);
    syncAgentDock();
}

function focusAgentPanelInput(node){
    if(agentDockState(node) && agentDockIsCollapsed(node.id)) agentDockCollapseToggle(node.id);
    agentNodeRefsInput(node.id)?.focus({preventScroll:true});
}

function agentDockShouldAutoCollapse(node){
    const vw = window.innerWidth;
    if(vw < AGENT_DOCK_NARROW_VW) return true;
    // User-chosen widths clamp to available space instead of triggering a collapse.
    return !agentDockLayout && agentDockNodeWidth(node) + AGENT_DOCK_CLEAR_VW > vw;
}

// 停靠槽同步（每次全量 render() 尾部调用）：挂载/卸载停靠元素、宽度/收起态/选中态、
// 以及 #shell 上的 --agent-dock-left/--agent-dock-right（历史抽屉/小地图/工具栏据此让出空间）。
function syncAgentDock(){
    normalizeAgentDockNodes(canvasState.nodes);
    const dock = document.getElementById('agentDock');
    if(!dock) return;
    const dockedNodes = (canvasState.nodes || []).filter(n => agentDockState(n));
    dock.querySelectorAll('.agent-dock-node').forEach(el => {
        if(!dockedNodes.some(n => n.id === el.dataset.id)) removeAgentDockElement(el);
    });
    dockedNodes.forEach(node => {
        if(agentDockElement(node.id)) return;
        const wrap = document.createElement('div');
        wrap.innerHTML = agentDockNodeHtml(node);
        const nodeEl = wrap.firstElementChild;
        if(!nodeEl) return;
        dock.appendChild(nodeEl);
        bindAgentDockNodeControls(nodeEl, node);
    });
    // 自动收起只锁存于本页；扩宽视口不能替用户展开面板。
    let leftReserve = 0, rightReserve = 0;
    dockedNodes.forEach(node => {
        if(!agentDockUserExpanded.has(node.id) && agentDockShouldAutoCollapse(node)) agentDockCollapsed.add(node.id);
        const collapsed = agentDockIsCollapsed(node.id);
        const el = agentDockElement(node.id);
        const width = agentDockDisplayWidth(node, el);
        if(el){
            el.classList.toggle('dock-collapsed', collapsed);
            el.classList.toggle('dock-left', node.dock === 'left');
            el.classList.toggle('dock-right', node.dock === 'right');
            el.classList.toggle('selected', isNodeSelected(node.id));
            el.style.width = (collapsed ? AGENT_DOCK_COLLAPSED_W : width) + 'px';
            const handle = el.querySelector('[data-agent-dock-resize]');
            handle?.setAttribute('aria-valuemin', String(AGENT_DOCK_MIN_W));
            handle?.setAttribute('aria-valuemax', String(agentDockMaxWidth()));
            handle?.setAttribute('aria-valuenow', String(width));
            el.querySelectorAll('[data-agent-dock-collapse]').forEach(btn => {
                btn.textContent = collapsed ? '展开' : '收起';
                btn.title = collapsed ? '展开停靠面板' : '收起为窄条';
                btn.setAttribute('aria-label', btn.textContent);
            });
        }
        // 展开态贴边（CSS left/right:0），只有收起窄条离边 AGENT_DOCK_GAP；展开时再加 GAP 会让小地图与面板间距变成双份。
        const reserve = collapsed ? AGENT_DOCK_GAP + AGENT_DOCK_COLLAPSED_W : width;
        if(node.dock === 'left') leftReserve = reserve;
        else rightReserve = reserve;
    });
    const shellEl = document.getElementById('shell');
    if(shellEl){
        shellEl.style.setProperty('--agent-dock-left', leftReserve + 'px');
        shellEl.style.setProperty('--agent-dock-right', rightReserve + 'px');
    }
    dock.hidden = dockedNodes.length === 0;
}

// 视口缩放时重判停靠几何（自动收起/展开变量）；syncAgentDock 是幂等的，防抖后直调
let agentDockResizeTimer = null;
// #409: the host publishes selection; the owning TUI consumes it synchronously.
window.addEventListener('studio-canvas-selection-sync', event => {
    canvasState.agentNodeRefsLocate = event.detail.locate;
    syncAgentInputNodeRefs('');
});

window.addEventListener('resize', () => {
    if(agentDockResizeTimer) return;
    agentDockResizeTimer = setTimeout(() => {
        agentDockResizeTimer = null;
        if(typeof canvasState !== 'undefined' && canvasState && canvasState.nodes && typeof syncAgentDock === 'function') syncAgentDock();
    }, 200);
});

function removeAgentDockElement(el){
    if(agentDockResizePreview?.element === el) agentDockResizePreview = null;
    const state = agentTuiState.get(el.dataset.id);
    if(state && state.scrollBinding?.body === el.querySelector('[data-agent-tui-body]')) disposeAgentScroll(state);
    if (state?.attachmentDrop?.mount === el) disposeAgentAttachmentDrop(state);
    el.remove();
}

// syncAgentDock after render() would also remove it; unmounting here keeps the deleted node out of the deletion frame.
function agentDockUnmount(nodeId){
    if(!document.getElementById('agentDock')) return;
    const el = agentDockElement(nodeId);
    if(el) removeAgentDockElement(el);
}

function cleanupAgentTuiState(nodeId) {
    window.canvasAgentChat?.forget(nodeId);
    agentNodeRefsForget(nodeId);
    agentDockForget(nodeId);
    const state = agentTuiState.get(nodeId);
    if (state) {
        disposeAgentScroll(state);
        disposeAgentAttachmentDrop(state);
        closeAgentModelPicker(state);
        if (state.stopStatusTimer) clearTimeout(state.stopStatusTimer);
        if (state.effortNoticeTimer) clearTimeout(state.effortNoticeTimer);
        for (const view of state.hostViews.values()) {
            if (view.nodeRefsDraft) for (const pending of view.nodeRefsDraft.pending.values()) clearTimeout(pending.timer);
        }
        // Invalidate before closing: onclose must not schedule a reconnect for a deleted node.
        state.closing = true;
        state.batchEditor?.dialog.close();
        agentStopBatchRecovery(state);
        agentStopConfirmDecisions(state);
        agentDismissConfirmModal(state);
        if (state.reconnectTimer) {
            clearTimeout(state.reconnectTimer);
            state.reconnectTimer = null;
        }
        if (state.socket) {
            try { state.socket.close(); } catch (e) { /* #348: 防御性——close 可能因已关闭再抛，清理流程继续 */ }
        }
        agentTuiState.delete(nodeId);
        agentCompletionBridge()?.invalidate();
        if (!agentTuiState.size) agentClearCompletionTitle();
        agentSyncConfirmTitle();
    }
    agentDockUnmount(nodeId);
}

// ── #323 票 E：会话框（agent.chatFrameId）+ 参考框（group.refFrame / agent.refFrameId）───────────────────
// 服务端只把它们当节点字段用（create_node_core 按 chatFrameId 落位；refFrame 由服务端从
// canvas store 读）——前端负责字段写入 + UI。Refs #323。

// Agent 的会话框（smart-group）。自愈降级：chatFrameId 指向不存在/非分组节点 → 按无处理。
function agentChatFrameGroup(agent){
    const id = String(agent?.chatFrameId || '');
    if(!id) return null;
    const node = canvasState.nodes.find(n => n.id === id);
    return (node && isSmartGroupNode(node)) ? node : null;
}

// Agent 当前绑定的参考框（smart-group）。自愈方式同上。
function agentRefFrameGroup(agent){
    const id = String(agent?.refFrameId || '');
    if(!id) return null;
    const node = canvasState.nodes.find(n => n.id === id);
    return (node && isSmartGroupNode(node)) ? node : null;
}

// 参考框内素材数：items→nodes，images 非空的成员节点计 1（#323 票 E 口径）。
function agentRefFrameAssetCount(group){
    if(!isSmartGroupNode(group)) return 0;
    const ids = Array.isArray(group.items) ? group.items : [];
    let count = 0;
    ids.forEach(id => {
        const member = canvasState.nodes.find(n => n.id === id);
        if(member && (member.images || []).length > 0) count += 1;
    });
    return count;
}

// E1：agent 卡「创建会话框/打开会话框」文字钮（监理钉B2：绑定后一键可达=文案直接说明动作，
// 非纯图标）——无框时在 agent 右侧（宽 + 40 偏移）创建 smart-group，
// group.title = (agent.title||'会话') + ' · 会话框'（监理钉B1：框面可见归属标记），且框节点带
// chatFrame/chatFrameFor 机器可读标记（Refs #323）；已有框时点击 = 视口居中到该 frame 真中心。
// Explicit manual entry only. Standalone presentation callers without the editor's
// storage adapter retain their existing behavior; never guess a durable projection.
function beginAgentCanvasHumanEdit(nodes, fields, actor){
    if(actor !== 'user' || typeof canvasCore.canvasForStorage !== 'function') return null;
    return canvasCore.beginSmartHumanEdit(nodes, {
        fields,
        project:node => canvasCore.canvasForStorage().nodes.find(stored => stored.id === node.id) || {},
    });
}

function finishAgentCanvasHumanEdit(action){
    if(!action) return;
    canvasCore.finishSmartHumanEdit(action, canvasState.nodes);
    canvasCore.finalizePendingCanvasUndo();
}

function agentChatFrameAction(agentId, {actor=null}={}){
    const agent = canvasState.nodes.find(n => n.id === agentId);
    if(!agent || !isSmartAgentNode(agent)) return null;
    const existing = agentChatFrameGroup(agent);
    if(existing){
        centerViewportOnWorldPoint({x:Number(existing.x || 0) + (Number(existing.w) || 640) / 2, y:Number(existing.y || 0) + (Number(existing.h) || 480) / 2});
        return {action:'center', groupId:existing.id};
    }
    const action = beginAgentCanvasHumanEdit([agent], ['chatFrameId'], actor);
    // The constructor owns the single creation undo. Initialize the new user
    // frame and finish the existing Agent's edit before its first publication.
    const group = createSmartGroupNode(Number(agent.x || 0) + (Number(agent.w || 240)) + 40, Number(agent.y || 0), {
        initialize(frame){
            frame.title = (agent.title || '会话') + ' · 会话框';
            frame.chatFrame = true;
            frame.chatFrameFor = agent.id;
            agent.chatFrameId = frame.id;
            finishAgentCanvasHumanEdit(action);
        },
    });
    return {action:'created', groupId:group.id};
}

// #323 binding status lives next to the real frame action in the r3 overflow menu.
function agentChatFrameStatusHtml(node){
    const frame = agentChatFrameGroup(node);
    if(frame){
        const title = String(frame.title || '会话框');
        const short = title.length > 14 ? title.slice(0, 14) + '…' : title;
        return `<span class="agent-chat-frame-status is-bound" title="会话框：${escapeHtml(title)}">会话框 ✓ ${escapeHtml(short)}</span>`;
    }
    return '<span class="agent-chat-frame-status is-unbound" title="未绑定会话框（点「创建会话框」建框，生成节点自动排入）">会话框 —</span>';
}

// E2：agent 卡「参考」按钮文案——解绑态「参考」，绑定态「参考 ×N」（N = 绑定框素材数）。
function agentRefFrameButtonLabel(agent){
    const frame = agentRefFrameGroup(agent);
    if(!frame) return '参考';
    return `参考 ×${agentRefFrameAssetCount(frame)}`;
}

// E2：agent 卡「参考」按钮点击循环：未绑定 → 第一个 refFrame=true group → 下一个 → … → 未绑定。
// 当前绑定不在参考框集合（如该组刚被取消参考框）时按未绑定处理（从第一个开始）。
// 无 refFrame group 时只更新按钮 title 提示（禁止 alert），不改绑定。写/清 agent.refFrameId + 保存。
function agentRefFrameCycle(agentId, buttonEl, {actor=null}={}){
    const agent = canvasState.nodes.find(n => n.id === agentId);
    if(!agent || !isSmartAgentNode(agent)) return null;
    const frames = canvasState.nodes.filter(n => isSmartGroupNode(n) && n.refFrame === true);
    if(!frames.length){
        if(buttonEl) buttonEl.title = '暂无参考框：右键画布上的分组选「设为参考框」';
        return {action:'none', refFrameId:String(agent.refFrameId || ''), frames:0};
    }
    const index = frames.findIndex(frame => frame.id === String(agent.refFrameId || ''));
    let nextId = '';
    if(index === -1) nextId = frames[0].id;
    else if(index === frames.length - 1) nextId = '';
    else nextId = frames[index + 1].id;
    const action = beginAgentCanvasHumanEdit([agent], ['refFrameId'], actor);
    if(action) canvasCore.pushUndo();
    if(nextId) agent.refFrameId = nextId; else delete agent.refFrameId;
    finishAgentCanvasHumanEdit(action);
    render();
    scheduleSave();
    return {action:'cycled', refFrameId:nextId, frames:frames.length};
}

function agentHeadActionButtonsHtml(node){
    return `<button type="button" class="agent-tui-btn agent-chat-head-button" data-agent-chat-open="search" aria-label="搜索本画布对话" title="搜索本画布对话">${agentIco('search')}</button><button type="button" class="agent-tui-btn agent-chat-head-button" data-agent-chat-open="history" aria-label="本画布历史会话" title="本画布历史会话">${agentIco('history')}</button><details class="agent-tui-more"><summary aria-label="更多会话操作">${agentIco('ellipsis')}</summary><div data-agent-more-content>${agentMoreActionsHtml(node)}</div></details>`;
}

function agentMoreActionsHtml(node) {
    const id = escapeAttr(node.id);
    const hasChatFrame = Boolean(agentChatFrameGroup(node));
    // 监理钉B2：文字钮直接说明动作——未绑定「创建会话框」、已绑定「打开会话框」（点击跳转）。
    const chatLabel = hasChatFrame ? '打开会话框' : '创建会话框';
    const frame = agentRefFrameGroup(node);
    const refTitle = frame
        ? `参考框：${frame.title || '智能分组'}（${agentRefFrameAssetCount(frame)} 个素材），点击切换下一个`
        : '绑定参考框（循环所有参考框）';
    const chatBtn = `<button type="button" class="agent-tui-btn agent-chat-frame-btn${hasChatFrame ? ' agent-tui-btn-active' : ''}" data-agent-chat-frame="${id}">${escapeHtml(chatLabel)}${hasChatFrame ? ` ${agentChatFrameStatusHtml(node)}` : ''}</button>`;
    const refBtn = `<button type="button" class="agent-tui-btn agent-ref-frame-btn${frame ? ' agent-tui-btn-active' : ''}" data-agent-ref-frame="${id}" title="${escapeHtml(refTitle)}" aria-label="${escapeHtml(refTitle)}">${escapeHtml(agentRefFrameButtonLabel(node))}</button>`;
    const state = getAgentTuiState(node.id), locked = agentIsReadonly(state) || agentParametersLocked(state);
    const branches = node.branches || [];
    const other = state.activeHost === 'pi' ? 'codex' : 'pi';
    const binding = node.agentHostSessions && node.agentHostSessions[other];
    const forkReason = agentSessionForkDisabled(state);
    return chatBtn + refBtn + agentDockButtonsHtml(node)
        + `<button type="button" class="agent-tui-btn" data-agent-thinking="${id}" aria-pressed="${Boolean(state.thinkingVisible)}">${agentIco('brain')} ${state.thinkingVisible ? '隐藏思考过程' : '显示思考过程'}</button>
        <button type="button" class="agent-tui-btn" data-agent-more-fork title="${escapeAttr(forkReason || '从历史轮次分叉')}"${forkReason ? ' disabled' : ''}>${agentIco('git-branch')} 从历史轮次分叉</button>
        ${branches.length && state.activeHost === 'pi' ? `<select class="agent-tui-branch-select" data-agent-more-branch aria-label="切换分支"${locked ? ' disabled' : ''}>${branches.map(branch => `<option value="${escapeAttr(branch.id)}" ${branch.id === node.current_branch ? 'selected' : ''}>${escapeHtml(branch.name)}</option>`).join('')}</select>` : ''}
        <button type="button" class="agent-tui-btn" data-agent-more-cli>${agentIco('terminal')} 由外部 CLI 接管</button>
        <button type="button" class="agent-tui-btn" data-agent-more-view="${other}"${binding ? '' : ' disabled'}>只读查看 ${other === 'pi' ? 'Pi' : 'Codex'} 会话</button>
        <button type="button" class="agent-tui-btn" data-agent-more-delete>${agentIco('trash-2')} ${escapeHtml(tr('smart.deleteNode'))}</button>`;
}
function bindAgentMoreControls(el, node) {
    const state = getAgentTuiState(node.id), projectId = canvasId || '';
    el.querySelectorAll('.agent-tui-more').forEach(menu => {
        menu.addEventListener('mousedown', event => event.stopPropagation());
        menu.addEventListener('click', event => event.stopPropagation());
        menu.addEventListener('keydown', event => {
            if (event.key !== 'Escape' || !menu.open) return;
            event.preventDefault();
            event.stopPropagation();
            closeAgentMoreMenu(menu);
        });
    });
    el.querySelectorAll('[data-agent-more-fork],[data-agent-more-cli],[data-agent-more-view],[data-agent-more-branch],[data-agent-thinking]').forEach(control => {
        control.addEventListener('mousedown', event => event.stopPropagation());
        control.addEventListener(control.hasAttribute('data-agent-more-branch') ? 'change' : 'click', event => {
            event.stopPropagation();
            if (control.disabled) return;
            closeAgentMoreMenu(control.closest('.agent-tui-more'));
            if (control.hasAttribute('data-agent-thinking')) {
                state.thinkingVisible = !state.thinkingVisible;
                state.thoughtExpanded = {};
                renderAgentNode(node.id);
            } else if (control.hasAttribute('data-agent-more-view')) {
                agentViewHost(node.id, projectId, control.getAttribute('data-agent-more-view'));
            } else if (control.hasAttribute('data-agent-more-cli')) showAgentCliTakeover(node.id, projectId);
            else if (!agentIsReadonly(state) && !agentParametersLocked(state) && state.activeHost === 'pi') {
                if (control.hasAttribute('data-agent-more-fork')) showForkPicker(node.id, projectId);
                else {
                    const branchId = control.value;
                    const live = canvasState.nodes.find(item => item.id === node.id);
                    if (!live) return;
                    // The select must not show a rejected/unfinished switch as the current branch.
                    control.value = live.current_branch ?? '';
                    if (branchId && branchId !== live.current_branch) switchAgentBranch(node.id, projectId, branchId);
                }
            }
        });
    });
}

// #407 D1：停靠按钮 HTML（浮动态两个、停靠态两个），与「创建会话框/参考框」同族文字钮。
function agentDockButtonsHtml(node){
    const id = escapeAttr(node.id);
    const dock = agentDockState(node);
    if(!dock){
        return `<button type="button" class="agent-tui-btn agent-dock-btn" data-agent-dock-set="${id}" data-agent-dock-side="left" title="停靠到画布左侧（不随画布缩放/平移）" aria-label="停靠左侧">停左</button>`
             + `<button type="button" class="agent-tui-btn agent-dock-btn" data-agent-dock-set="${id}" data-agent-dock-side="right" title="停靠到画布右侧（不随画布缩放/平移）" aria-label="停靠右侧">停右</button>`;
    }
    const collapseLabel = agentDockIsCollapsed(node.id) ? '展开' : '收起';
    return `<button type="button" class="agent-tui-btn agent-dock-btn" data-agent-dock-collapse="${id}" title="${collapseLabel === '展开' ? '展开停靠面板' : '收起为窄条'}" aria-label="${escapeHtml(collapseLabel)}">${escapeHtml(collapseLabel)}</button>`
         + `<button type="button" class="agent-tui-btn agent-dock-btn" data-agent-dock-undock="${id}" title="取回画布（拖节点头也可）" aria-label="取回落回浮动">取回</button>`;
}

function closeAgentMoreMenu(menu) {
    if (!menu?.open) return;
    const summary = menu.querySelector('summary');
    summary.focus({preventScroll: true});
    menu.open = false;
}

function bindAgentHeadControls(el, node){
    if(!el || !node) return;
    agentChatBridge()?.bind(el, node.id);
    el.querySelectorAll('[data-agent-chat-frame],[data-agent-ref-frame],[data-agent-dock-set],[data-agent-dock-collapse],[data-agent-dock-undock],[data-agent-more-delete]').forEach(btn => {
        btn.addEventListener('click', event => {
            event.preventDefault();
            event.stopPropagation();
            if (btn.hasAttribute('data-agent-ref-frame')) {
                if (agentRefFrameCycle(node.id, btn, {actor:'user'})?.action === 'cycled') closeAgentMoreMenu(btn.closest('.agent-tui-more'));
                return;
            }
            closeAgentMoreMenu(btn.closest('.agent-tui-more'));
            if (btn.hasAttribute('data-agent-chat-frame')) agentChatFrameAction(node.id, {actor:'user'});
            else if (btn.hasAttribute('data-agent-dock-set')) agentDockSet(node.id, btn.dataset.agentDockSide, {actor:'user'});
            else if (btn.hasAttribute('data-agent-dock-collapse')) agentDockCollapseToggle(node.id);
            else if (btn.hasAttribute('data-agent-dock-undock')) agentDockSet(node.id, null, {actor:'user'});
            else if (btn.hasAttribute('data-agent-more-delete')) deleteNodeFromButton(node.id);
        });
    });
}

// 这些名字本来属于本模块，#200 从 smart-canvas.js 搬回（核心不引用它们，纯搬家）。
function agentMarkdownInline(line) {
    // Render each source token once: user text never becomes markup or a replacement sentinel.
    const tokens = /\\([\\`*|])|`([^`\n]+)`|\[([^\[\]\n]+)\]\(([^\[)\n]+)\)|\*\*([^*\n]+)\*\*|\*(?![\s*])([^*\n]*?\S)\*(?!\*)/g;
    let html = '', from = 0;
    for (const t of line.matchAll(tokens)) {
        html += escapeHtml(line.slice(from, t.index));
        from = t.index + t[0].length;
        const [, literal, code, label, url, bold, italic] = t;
        if (literal) html += escapeHtml(literal);
        else if (code) html += `<code class="agent-md-inline-code">${escapeHtml(code)}</code>`;
        else if (label) {
            const safe = !/[\s\\\x00-\x1f\x7f]/.test(url) && /^(https?:|mailto:|\/(?!\/)|#|\.\.?\/)/i.test(url) ? url : '#';
            html += `<a href="${escapeAttr(safe)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
        } else if (bold) html += `<strong>${escapeHtml(bold)}</strong>`;
        else html += `<em>${escapeHtml(italic)}</em>`;
    }
    return html + escapeHtml(line.slice(from));
}

function agentMarkdownCells(line) {
    if (!line.includes('|')) return [];
    const cells = [''];
    for (const [token] of line.trim().matchAll(/\\\||`[^`]*`|[^`|\\]+|./g)) {
        if (token === '|') cells.push('');
        else cells[cells.length - 1] += token;
    }
    if (cells.length === 1) return [];
    if (!cells[0]) cells.shift();
    if (!cells.at(-1)) cells.pop();
    return cells.map(cell => cell.trim());
}

function renderMarkdown(text){
    if (text == null) return '';
    const lines = String(text).split(/\r?\n/);
    const listMarker = /^( {0,3}(\d{1,9}[.)]|[-+*])[ \t]+)(\S.*)$/;
    const orderedMarker = /^\d/;
    const heading = /^ {0,3}(#{1,6})[ \t]+(.+?)\s*$/;
    const quote = /^ {0,3}>[ \t]?/;
    const fence = AGENT_MARKDOWN_FENCE;
    const blocks = [], paragraph = [];
    const flush = () => {
        if (paragraph.length) blocks.push(`<p>${paragraph.splice(0).map(agentMarkdownInline).join('<br>')}</p>`);
    };
    for (let i = 0; i < lines.length;) {
        const line = lines[i];
        if (!line.trim()) { flush(); i++; continue; }
        const opening = fence.exec(line), title = heading.exec(line);
        let item = listMarker.exec(line);
        const columns = i + 1 < lines.length ? agentMarkdownCells(line) : [];
        const rule = columns.length ? agentMarkdownCells(lines[i + 1]) : [];
        if (opening) {
            flush();
            const code = [];
            // #252: incomplete streaming fences are still code, with no paragraph line breaks.
            for (i++; i < lines.length; i++) {
                const close = fence.exec(lines[i]);
                if (close && !close[2] && close[1].length >= opening[1].length) { i++; break; }
                code.push(lines[i]);
            }
            const body = code.join('\n').replace(/\n+$/, '');
            if (body.trim()) {
                const lang = opening[2] ? ` data-lang="${escapeAttr(opening[2])}"` : '';
                blocks.push(`<div class="agent-md-fence"><button type="button" data-agent-copy-code>${escapeHtml(tr('smart.agentMarkdownCopyCode'))}</button><pre class="agent-md-code-block"${lang}><code>${escapeHtml(body)}</code></pre></div>`);
            }
        } else if (title) {
            flush();
            const tag = `h${title[1].length}`;
            blocks.push(`<${tag}>${agentMarkdownInline(title[2])}</${tag}>`);
            i++;
        } else if (quote.test(line)) {
            flush();
            const content = [];
            for (; i < lines.length && quote.test(lines[i]); i++) content.push(agentMarkdownInline(lines[i].replace(quote, '')));
            blocks.push(`<blockquote>${content.join('<br>')}</blockquote>`);
        } else if (columns.length && columns.length === rule.length && rule.every(cell => /^:?-{3,}:?$/.test(cell))) {
            flush();
            const heads = columns.map(cell => `<th scope="col">${agentMarkdownInline(cell)}</th>`).join(''), rows = [];
            for (i += 2; i < lines.length; i++) {
                const cells = agentMarkdownCells(lines[i]);
                if (cells.length !== columns.length || fence.test(lines[i]) || heading.test(lines[i]) || quote.test(lines[i])) break;
                rows.push(`<tr>${cells.map(cell => `<td>${agentMarkdownInline(cell)}</td>`).join('')}</tr>`);
            }
            blocks.push(`<div class="agent-md-table"><table><thead><tr>${heads}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`);
        } else if (item) {
            // An explicitly hard-broken bold lead plus indented text renders as a heading and description.
            flush();
            const ordered = orderedMarker.test(item[2]), tag = ordered ? 'ol' : 'ul';
            const first = ordered ? Number.parseInt(item[2], 10) : 1, items = [];
            do {
                const indent = ' '.repeat(item[1].length), lead = agentMarkdownInline(item[3].trimEnd()), rest = [];
                for (i++; i < lines.length && lines[i].startsWith(indent) && lines[i].trim() && !listMarker.test(lines[i]); i++) {
                    rest.push(agentMarkdownInline(lines[i].slice(indent).trim()));
                }
                const hardBreak = / {2,}$/.test(item[3]), continuation = rest.join(' ');
                const body = !continuation ? lead : ordered && hardBreak && /^<strong>.+<\/strong>$/.test(lead)
                    ? `${lead}<span>${continuation}</span>` : `${lead}${hardBreak ? '<br>' : ' '}${continuation}`;
                items.push(`<li>${body}</li>`);
                item = listMarker.exec(lines[i] || '');
            } while (item && orderedMarker.test(item[2]) === ordered);
            blocks.push(`<${tag} class="agent-md-list"${first !== 1 ? ` start="${first}"` : ''}>${items.join('')}</${tag}>`);
        } else {
            paragraph.push(line);
            i++;
        }
    }
    flush();
    return blocks.join('');
}
function getChatModels(){
    // #285：优先用 pi 会话模型池（/agent-nodes/chat-models 异步加载）。
    // 旧回退：Firefly 生成模型池——其中含图片端点，选中即会话无响应（#285 根因）。
    if (agentChatModelPool.models) return agentChatModelPool.models.slice();
    // Return a list of chat model IDs across all providers
    const models = [];
    for (const provider of chatApiProviders()) {
        const providerModels = providerChatModels(provider.id);
        for (const model of providerModels) {
            models.push({ id: model, name: model });
        }
    }
    return models;
}

// #285：会话模型池（只读自 pi 的 models.json），加载完成前用旧回退池。
const agentChatModelPool = { models: null };
function applyAgentChatModelPool(payload){
    const list = payload && Array.isArray(payload.models) ? payload.models : null;
    agentChatModelPool.models = list
        ? list.map(m => ({ id: m.id, name: m.name && m.name !== m.model ? `${m.provider}/${m.name}` : m.id }))
        : null;
    return agentChatModelPool.models;
}
function fetchAgentChatModels(projectId){
    // cache:no-store —— 否则浏览器启发式缓存会回放旧池（实测：改 models.json+重启后
    // 下拉仍是旧模型 ID，选不到新选项）。
    return fetch(`/api/projects/${encodeURIComponent(projectId)}/agent-nodes/chat-models`, {cache: 'no-store'})
        .then(r => (r && r.ok ? r.json() : Promise.reject(new Error('chat-models HTTP ' + (r && r.status)))))
        .then(payload => applyAgentChatModelPool(payload));
}
