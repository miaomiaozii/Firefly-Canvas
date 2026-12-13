// #392 2a: real receive/save/undo functions; only browser I/O is replaced.
import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import {createCanvasContext, loadModules, evaluate, fromContext, JS_DIR} from './harness.mjs';

const copy = value => JSON.parse(JSON.stringify(value));
function declarations(file){
    const source = readFileSync(path.join(JS_DIR, file), 'utf8');
    const lines=source.split(/\r?\n/), functions=[];
    for(let index=0;index<lines.length;index++){
        if(!/^(?:async )?function \w+\(/.test(lines[index])) continue;
        const start=index;
        if(!/}\s*$/.test(lines[index])){
            while(++index<lines.length && !/^}/.test(lines[index])){}
            if(index===lines.length) throw new Error(`Unterminated declaration: ${lines[start]}`);
        }
        functions.push(lines.slice(start,index+1).join('\n'));
    }
    return functions.join('\n');
}
const seed = () => ({id:'e2e-tabbit-a2',project_id:'e2e-tabbit-a2',format:'firefly-canvas-v1',revision:4,updated_at:400,title:'Pending test',icon:'sparkles',nodes:[{id:'prompt',type:'smart-prompt',text:'before',createdBy:'agent',agentNodeId:'agent',userTouchedAt:null,promptEditedByUser:false}],connections:[],history:[]});
function editor(initial=seed()){
    const {ctx,harness} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js','canvas-node-types.js','canvas-core.js','project-canvas-mutations.js','canvas-connections.js','canvas-media-history.js','canvas-undo.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n', 'smart-canvas.js'), 'utf8'));
    const source = readFileSync(path.join(JS_DIR,'smart-canvas.js'),'utf8');
    for(const declaration of source.match(/^const (?:SMART_ONLINE_ENGINES|PROJECT_MEDIA_FIELDS|PROJECT_MEDIA_CONTENT_ERRORS) = new Set\([\s\S]*?\);/gm)){
        vm.runInContext(declaration,ctx);
    }
    vm.runInContext(declarations('canvas-generation-cascade.js')+'\n'+declarations('canvas-generation-tasks.js')+'\n'+declarations('canvas-agent-tui.js')+'\n'+declarations('smart-canvas.js'), ctx);
    const timers = harness.timers;
    Object.assign(ctx, {
        canvasState:{nodes:[],selectedId:'prompt',selectedIds:[],selectedImage:{},annotations:[],projectMediaLibrary:{items:[]}},
        promptNodeFlowView:{mode:'idle', compositionActive:null, deferredRender:false},
        canvasId:initial.id,sourceProjectId:initial.project_id,canvasUsesConnections:true,canvasLoadReady:true,
        persistedCoreSnapshot:null,persistedDurableSnapshot:null,smartClientId:'lifecycle-test',
        contentDirty:false,debouncedSaveTimer:null,canvasSyncTimer:null,canvasSyncInFlight:false,canvasProjectGone:false,dragState:null,selectionState:null,
        pendingRemoteUpdatedAt:0,pendingAgentMergeFingerprint:'',pendingAgentMergeUndo:false,
        conversationCanvasLastAcceptedRevision:0,smartGenerationNodeRevisions:new Map(),smartNodeRunTokens:new Map(),smartRunTokens:new Map(),
        projectMediaImportCache:new Map(),activeProjectMediaImports:0,projectMediaImportWaiters:[],
        savedImageSubmissionScope:null, smartProjectImageFailureScopes:new Map(),
        SMART_LOG_PREVIEW_NODE_ID:'__preview__',DEBOUNCED_SAVE_MS:3000,viewport:{x:0,y:0,scale:1},canvasDefaultSmartSettings:{},initialSmartSettings:{},
        smartSaveButton:null,smartHistoryModal:null,smartSettingsModal:null,assetLibraryOpen:false,
        // Rendering and unrelated background polling are browser I/O, not the
        // receive/save/undo/pending algorithms exercised by this fixture.
        render(){},applyViewport(){},setSmartTitleText(){},scheduleConnectionLayerRefresh(){},
        scheduleSmartHistoryWindowRender(){},resumeSmartPendingTasks(){},resumeSmartPersistencePendingTasks(){},
        resumeSmartPendingActionResumes(){},rebuildMarkedAssetIdsFromNodes(){},updateSmartMarkedBadge(){},
        savePromptDraftForCurrent(){},clearSmartExternalDropHighlight(){},toast(message){harness.toasts.push(String(message));},
    });
    evaluate(ctx,`canvas=${JSON.stringify(initial)}; canvasState.nodes=canvas.nodes;`);
    ctx.persistedCoreSnapshot=ctx.FireflyProjectCanvasMutations.snapshotFromCanvas(initial);
    ctx.persistedDurableSnapshot=ctx.FireflyProjectCanvasMutations.durableSnapshotFromCanvas(initial);
    return {
        ctx,harness,timers,
        live:()=>evaluate(ctx,'canvas'),
        node:()=>evaluate(ctx,'canvasState.nodes.find(n=>n.id==="prompt")'),
        state:()=>fromContext(evaluate(ctx,'canvas')),
        call:(name,...args)=>ctx[name](...args),
        edit(text,extra={}){Object.assign(evaluate(ctx,'canvasState.nodes.find(n=>n.id==="prompt")'),{text,...extra});ctx.scheduleSave();},
    };
}

function diskSaveEditor(){
    const e = editor();
    const indicator = e.harness.element('projectSaveState');
    const message = e.harness.element('projectSaveMessage');
    const hint = e.harness.element('projectSaveDiskHint');
    const button = e.harness.element('projectSaveDiskRetry', 'button');
    return {...e, indicator, message, hint, button};
}
function diskReceipt(revision, savedRevision, saveState, projectId=seed().project_id){
    return {project_id:projectId, revision, updated_at:revision*100, saved_revision:savedRevision,
        saved:savedRevision >= revision, save_state:saveState};
}
function diskReply(payload, status=200){
    return {ok:status === 200, status, json:async () => status === 503 ? {detail:payload} : payload};
}
function nextDiskPoll(e){
    const timer = e.timers.find(t => !t.cancelled && !t.fired && t.ms >= 1000 && t.id !== e.ctx.debouncedSaveTimer);
    assert.ok(timer, 'unconfirmed writes are polled');
    timer.fired = true;
    timer.fn();
    return new Promise(resolve => setImmediate(resolve));
}

test('#650: accepted failure leaves no local replay; retry flushes only and waits for an explicit disk watermark', async () => {
    const e = diskSaveEditor();
    const requests = [];
    let resumes = 0;
    e.ctx.resumeSmartPersistencePendingTasks = () => { resumes += 1; };
    let retry = 0;
    e.ctx.fetch = async (url, init) => {
        if(url === '/api/canvases/e2e-tabbit-a2'){
            const canvas = {...seed(), revision:5, updated_at:500};
            canvas.nodes[0].text = 'accepted, not on disk';
            return diskReply({canvas});
        }
        requests.push([url.split('/').at(-1), init?.method]);
        if(init?.method === 'PATCH') return diskReply(diskReceipt(5, 4, 'failed'));
        if(init?.method === 'POST'){
            retry += 1;
            if(retry === 1) return diskReply(diskReceipt(5, 4, 'failed'), 503);
            if(retry === 2) return diskReply({revision:5, saved:true});
            return diskReply(diskReceipt(5, 5, 'saved'));
        }
        throw new Error(`Unexpected request: ${url}`);
    };
    e.edit('accepted, not on disk');
    assert.equal(await e.call('saveCanvas'), false);
    assert.deepEqual(requests, [['canvas', 'PATCH']]);
    assert.equal(e.call('smartCanvasPendingState').journal.hasPending(), false);
    assert.equal(e.ctx.contentDirty, false);
    assert.equal(e.state().revision, 4, 'metadata ACK cannot advance the canvas anchor');
    assert.equal(e.call('smartCanvasPendingState').disk.requiredRevision, 5);
    assert.equal(e.node().text, 'accepted, not on disk');
    assert.equal(e.message.textContent, '未保存到磁盘');
    assert.match(e.hint.textContent, /空间.*占用.*权限/);
    assert.equal(e.button.hidden, false);
    assert.equal(await e.call('refreshSmartCanvasAuthority', e.call('smartCanvasPendingState')), true);
    assert.equal(resumes, 0, 'a full read does not prove disk durability');
    assert.equal(await e.call('retryProjectCanvasDiskSave'), false);
    assert.equal(await e.call('retryProjectCanvasDiskSave'), false);
    assert.equal(e.message.textContent, '未保存到磁盘');
    assert.equal(resumes, 0);
    assert.equal(await e.call('retryProjectCanvasDiskSave'), true);
    assert.equal(e.indicator.dataset.state, 'saved');
    assert.equal(e.button.hidden, true);
    assert.equal(resumes, 1);
    assert.deepEqual(requests, [['canvas', 'PATCH'], ['flush', 'POST'], ['flush', 'POST'], ['flush', 'POST']]);
});

test('#650: saving, failed and saved use GET polling; an old reply cannot cover a newer accepted edit', async () => {
    const e = diskSaveEditor();
    const requests = [];
    let get = 0;
    let patch = 0;
    let oldStatus;
    let releaseFirstPatch;
    e.ctx.fetch = async (url, init) => {
        if(url === '/api/canvases/e2e-tabbit-a2'){
            const canvas = {...seed(), revision:5, updated_at:500};
            canvas.nodes[0].text = 'first edit';
            return diskReply({canvas});
        }
        requests.push([url.split('/').at(-1), init?.method]);
        if(init?.method === 'PATCH'){
            patch += 1;
            if(patch === 1) return new Promise(resolve => { releaseFirstPatch = () => resolve(diskReply(diskReceipt(5, 4, 'saving'))); });
            assert.deepEqual(JSON.parse(init.body).mutations.filter(m => m.node).map(m => m.node.text), ['newer edit']);
            assert.equal(JSON.parse(init.body).base_revision, 5);
            return diskReply(diskReceipt(6, 4, 'failed'));
        }
        assert.equal(url.split('/').at(-1), 'save-status');
        assert.equal(init?.method, 'GET');
        get += 1;
        if(get === 1) return new Promise(resolve => { oldStatus = resolve; });
        if(get === 2) return diskReply(diskReceipt(6, 5, 'saving'));
        if(get === 3) return diskReply(diskReceipt(9, 9, 'saved', 'wrong-project'));
        return diskReply(diskReceipt(6, 6, 'saved'));
    };
    e.edit('first edit');
    const first = e.call('saveCanvas');
    await new Promise(resolve => setImmediate(resolve));
    e.edit('newer edit');
    releaseFirstPatch();
    assert.equal(await first, false);
    assert.equal(e.indicator.dataset.state, 'saving');
    assert.equal(e.node().text, 'newer edit');
    const pending = e.call('smartCanvasPendingState').journal.entries();
    assert.equal(pending.length, 1);
    await nextDiskPoll(e);
    assert.equal(await e.call('refreshSmartCanvasAuthority', e.call('smartCanvasPendingState')), true);
    assert.equal(await e.call('saveCanvas'), false);
    assert.equal(e.message.textContent, '未保存到磁盘');
    oldStatus(diskReply(diskReceipt(5, 5, 'saved')));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(e.message.textContent, '未保存到磁盘');
    assert.equal(e.call('smartCanvasPendingState').journal.hasPending(), false);
    await nextDiskPoll(e);
    assert.equal(e.message.textContent, '未保存到磁盘');
    await nextDiskPoll(e);
    assert.equal(e.message.textContent, '未保存到磁盘');
    await nextDiskPoll(e);
    assert.equal(e.indicator.dataset.state, 'saved');
    assert.deepEqual(e.timers.filter(timer => timer.fired).map(timer => timer.ms), [1000, 2000, 4000, 8000]);
    assert.deepEqual(requests.map(([route]) => route), ['canvas', 'save-status', 'canvas', 'save-status', 'save-status', 'save-status']);
});

test('#650: a retry reply from the previous project does not clear this project’s warning', async () => {
    const e = diskSaveEditor();
    let oldRetry;
    let retryStarted = false;
    e.ctx.fetch = async (url, init) => {
        const id = url.split('/').at(-2);
        if(init?.method === 'PATCH') return diskReply(diskReceipt(5, 4, 'failed', id));
        assert.equal(init?.method, 'POST');
        assert.equal(retryStarted, true, 'PATCH must not implicitly flush');
        return new Promise(resolve => { oldRetry = resolve; });
    };
    e.edit('old project edit');
    assert.equal(await e.call('saveCanvas'), false);
    retryStarted = true;
    const retry = e.call('retryProjectCanvasDiskSave');
    const next = {...seed(), id:'next', project_id:'next'};
    e.ctx.canvasId = 'next';
    evaluate(e.ctx, `canvas=${JSON.stringify(next)}; canvasState.nodes=canvas.nodes;`);
    e.ctx.persistedCoreSnapshot=e.ctx.FireflyProjectCanvasMutations.snapshotFromCanvas(next);
    e.ctx.persistedDurableSnapshot=e.ctx.FireflyProjectCanvasMutations.durableSnapshotFromCanvas(next);
    e.edit('new project edit');
    assert.equal(await e.call('saveCanvas'), false);
    oldRetry(diskReply(diskReceipt(5, 5, 'saved')));
    assert.equal(await retry, false);
    assert.equal(e.message.textContent, '未保存到磁盘');
    assert.equal(e.node().text, 'new project edit');
});

test('#650: a disk retry does not submit newer local intent or release generation early', async () => {
    const e = diskSaveEditor();
    const methods = [];
    const resumed = [];
    e.ctx.resumeSmartPersistencePendingTasks = () => resumed.push('generation');
    e.ctx.fetch = async (url, init) => {
        if(url === '/api/canvases/e2e-tabbit-a2'){
            const revision = methods.filter(method => method === 'PATCH').length + 4;
            const canvas = {...seed(), revision, updated_at:revision * 100};
            canvas.nodes[0].text = revision === 5 ? 'first edit' : 'still local';
            return diskReply({canvas});
        }
        methods.push(init.method);
        if(init.method === 'POST') return diskReply(diskReceipt(5, 5, 'saved'));
        return methods.length === 1 ? diskReply(diskReceipt(5, 4, 'failed')) : diskReply(diskReceipt(6, 6, 'saved'));
    };
    e.edit('first edit');
    assert.equal(await e.call('flushProjectCanvasBeforeGeneration'), false);
    assert.equal(await e.call('flushProjectCanvasBeforeGeneration'), false);
    assert.deepEqual(methods, ['PATCH'], 'the generation gate must not implicitly replay or retry a disk write');
    assert.deepEqual(resumed, []);
    e.edit('still local');
    assert.equal(await e.call('retryProjectCanvasDiskSave'), true);
    assert.deepEqual(methods, ['PATCH', 'POST']);
    assert.equal(e.indicator.dataset.state, 'dirty');
    assert.equal(e.call('smartCanvasPendingState').journal.hasPending(), true);
    assert.deepEqual(resumed, []);
    assert.equal(await e.call('flushProjectCanvasBeforeGeneration'), true);
    assert.deepEqual(methods, ['PATCH', 'POST', 'PATCH']);
    assert.deepEqual(resumed, ['generation']);
});

test('#650: retry is a native button and warning copy is announced', () => {
    const html = readFileSync(path.join(JS_DIR, '..', 'smart-canvas.html'), 'utf8');
    assert.match(html, /<button\b[^>]*\bid="projectSaveDiskRetry"[^>]*\btype="button"[^>]*>重试保存<\/button>/);
    assert.match(html, /<[^>]*\bid="projectSaveMessage"[^>]*\brole="status"/);
});

test('#561: a restore boundary blocks stale edit replay after CAS without losing the local journal', async () => {
    const e = editor();
    e.ctx.smartSettingsForNode = () => ({});
    e.call('settleSmartCanvasPendingView');
    e.edit('unacknowledged local draft');
    const restored = {...seed(), revision:7, version_restore_revision:7, updated_at:700};
    restored.nodes[0].text = 'older version on disk';
    let patches = 0;
    e.ctx.fetch = async (_url, init) => {
        assert.equal(init.method, 'PATCH');
        assert.equal(JSON.parse(init.body).base_revision, 4);
        patches += 1;
        return {ok:false, status:409, json:async () => ({detail:{canvas:restored}})};
    };
    assert.equal(await e.call('saveCanvas'), false);
    assert.equal(patches, 1);
    assert.equal(e.state().revision, 4);
    assert.equal(e.node().text, 'unacknowledged local draft');
    assert.equal(e.call('smartCanvasPendingState').journal.hasPending(), true);
    assert.equal(e.call('applyMergedServerCanvas', restored), false);
    assert.equal(await e.call('saveCanvas'), false);
    assert.equal(patches, 1);
});

test('#561: a page loaded after rollback still merges later normal revisions', () => {
    const current = {...seed(), revision:7, version_restore_revision:7, updated_at:700};
    const e = editor(current);
    e.ctx.smartSettingsForNode = () => ({});
    e.call('settleSmartCanvasPendingView');
    const later = {...copy(current), revision:8, updated_at:800, title:'post-restore regular edit'};
    assert.equal(e.call('applyMergedServerCanvas', later), true);
    assert.equal(e.state().revision, 8);
    assert.equal(e.state().title, later.title);
});

test('#574: a receipt retires only its matching submission even when the local journal replays', () => {
    const marker = key => ({idempotencyKey:key, requestPayload:{prompt:key}});
    const initial = seed();
    initial.nodes.push({id:'existing', type:'smart-image', images:[], pending:0});
    const e = editor(initial);
    e.call('settleSmartCanvasPendingView');
    const existing = e.live().nodes.find(node => node.id === 'existing');
    existing.generationSubmissions = ['pending', 'terminal', 'unproven'].map(marker);
    existing.promptDraftText = 'local edit';
    e.call('observeSmartCanvasPending');
    const authoritative = copy(initial);
    authoritative.revision++;
    authoritative.nodes.find(node => node.id === 'existing').pendingTasks = [{taskId:'project_img_p', idempotencyKey:'pending', count:2}];
    authoritative.nodes.push({id:'remote-only', type:'smart-image', running:true, pending:1, generationSubmissions:[marker('terminal')]});
    authoritative.history = ['existing', 'remote-only'].map(result_node_id => ({id:`record:${result_node_id}`, type:'online-image', status:'succeeded',
        result_node_id, task_id:`task:${result_node_id}`, idempotency_key:'terminal'}));
    e.ctx.smartSettingsForNode = () => ({});
    assert.equal(e.call('applyMergedServerCanvas', authoritative), true);
    const subject = e.state().nodes.find(node => node.id === 'existing');
    assert.deepEqual(subject.generationSubmissions.map(submission => submission.idempotencyKey), ['unproven']);
    assert.equal(subject.promptDraftText, 'local edit');
    assert.equal(subject.pending, 2);
    const remoteOnly = e.state().nodes.find(node => node.id === 'remote-only');
    assert.equal(remoteOnly.generationSubmissions, undefined);
    assert.equal(remoteOnly.pending, 0);
    assert.equal(remoteOnly.running, false);
});

test('#574/#576: a terminal receipt and a retired local intent suppress only their own node and key', () => {
    const e = editor();
    const node = (id, keys, pendingTasks=[]) => ({id, generationSubmissions:keys.map(idempotencyKey => ({idempotencyKey})), pendingTasks});
    const receipts = e.call('terminalSmartGenerationTaskIds', [{type:'online-image', status:'succeeded', result_node_id:'one', task_id:'task-one', idempotency_key:'receipt'}]);
    e.ctx.savedImageSubmissionState = (id, key) => id === 'one' && key === 'abandoned' ? 'retired' : '';
    const merged = (id, pending=[]) => fromContext(e.call('mergeSmartSubmissionLists', node(id, ['receipt','abandoned','pending','keep']), node(id, ['keep'], pending), receipts)).map(item => item.idempotencyKey);
    assert.deepEqual(merged('one', [{taskId:'pending-task', idempotencyKey:'pending'}]), ['keep']);
    assert.deepEqual(merged('two'), ['receipt','abandoned','pending','keep']);
});

test('#576: a peer save cannot restore an acknowledged removal of a submission marker', async () => {
    const marker = idempotencyKey => ({idempotencyKey, requestPayload:{prompt:idempotencyKey}});
    const initial = seed();
    initial.nodes.push({id:'image', type:'smart-image', images:[], generationSubmissions:[marker('rejected'), marker('keep')]},
        {id:'peer', type:'smart-image', images:[], generationSubmissions:[marker('rejected')]});
    const e = editor(initial);
    e.ctx.smartSettingsForNode = () => ({});
    e.live().nodes.find(node => node.id === 'image').x = 500;
    e.call('observeSmartCanvasPending');
    const remote = copy(initial);
    remote.revision++;
    remote.nodes.find(node => node.id === 'image').generationSubmissions = [marker('keep'), marker('new-remote')];
    assert.equal(e.call('applyMergedServerCanvas', remote), true);
    const image = e.state().nodes.find(node => node.id === 'image');
    assert.equal(image.x, 500);
    assert.deepEqual(image.generationSubmissions.map(item => item.idempotencyKey).sort(), ['keep', 'new-remote']);
    assert.equal(e.state().nodes.find(node => node.id === 'peer').generationSubmissions[0].idempotencyKey, 'rejected');
    const writes = [];
    e.ctx.fetch = async (_url, options) => {
        writes.push(JSON.parse(options.body));
        return {ok:true, status:200, json:async()=>({saved:true, revision:6, saved_revision:6, updated_at:600})};
    };
    assert.equal(await e.call('saveCanvas'), true);
    const saved = writes.flatMap(batch => batch.mutations).find(op => op.node?.id === 'image');
    assert.deepEqual(saved.node.generationSubmissions.map(item => item.idempotencyKey).sort(), ['keep', 'new-remote']);
});

test('#588: retiring K1 during a local K2 append never restores K1 and clears busy state when K2 settles', () => {
    const marker = idempotencyKey => ({idempotencyKey, requestPayload:{prompt:idempotencyKey}});
    const initial = seed();
    initial.nodes.push({id:'image', type:'smart-image', images:[], pending:1, generationSubmissions:[marker('K1')]});
    const e = editor(initial);
    e.ctx.smartSettingsForNode = () => ({});
    e.call('settleSmartCanvasPendingView');
    e.live().nodes[1].generationSubmissions.push(marker('K2'));
    e.live().nodes[1].pending = 2;
    e.call('observeSmartCanvasPending');
    const authoritative = copy(initial);
    delete authoritative.nodes[1].generationSubmissions;
    authoritative.history = [{id:'first', type:'online-image', status:'failed', result_node_id:'image', task_id:'task-1', idempotency_key:'K1'}];
    authoritative.revision++;
    assert.equal(e.call('applyMergedServerCanvas', authoritative), true);
    assert.deepEqual(e.state().nodes[1].generationSubmissions, [marker('K2')]);
    assert.equal(e.state().nodes[1].pending, 1);
    assert.equal(e.call('savedImageSubmissionState', 'image', 'K1'), 'retired');
    assert.deepEqual(e.harness.toasts, []);

    authoritative.history.push({id:'second', type:'online-image', status:'failed', result_node_id:'image', task_id:'task-2', idempotency_key:'K2'});
    authoritative.revision++;
    assert.equal(e.call('applyMergedServerCanvas', authoritative), true);
    const settled = e.state().nodes[1];
    assert.equal(settled.generationSubmissions, undefined);
    assert.equal(settled.pending, 0);
    assert.equal(settled.running, false);
    assert.equal(settled.queued, false);
    assert.deepEqual(e.state().history.map(row => row.task_id).sort(), ['task-1','task-2']);
    assert.deepEqual(e.harness.toasts, []);
});

test('#413 completion GET is not branch activity, while new messages and completion turns still protect history', async t=>{
    for(const [handler,args,fields] of [
        ['forkAgentSession',['entry','Fork'],{branches:[{id:'old'},{id:'new'}],current_branch:'new'}],
        ['switchAgentBranch',['new'],{current_branch:'new'}],
    ]) for(const activity of ['ready','error','live-message','new-completion']) await t.test(`${handler}/${activity}`,async()=>{
        const initial=seed();Object.assign(initial.nodes[0],{type:'smart-agent',agentCli:'pi',branches:[{id:'old'}],current_branch:'old'});
        const e=editor(initial);e.ctx.agentTuiState=new Map();e.ctx.renderAgentNode=()=>{};
        const state=e.ctx.getAgentTuiState('prompt');state.projectId=initial.id;
        state.messages.push({role:'assistant',text:'old transcript'});state.historyLoaded=true;
        state.historyCursor=7;state.historyHasMore=true;state.lastSeq=7;state._timelineGeneration=0;state.draft='unsent 中文';
        loadModules(e.ctx,['canvas-agent-completion.js']);const api=e.ctx.canvasAgentCompletion;
        api.configure({getProjectId:()=>e.ctx.canvasId,getView:()=>state,getViews:()=>[['prompt',state]],
            hasNode:()=>true,append:e.ctx.agentAppendMessage,refreshView:()=>{},marks:()=>{}});
        const reads=[],writes=[];
        e.ctx.fetch=(url,opts)=>new Promise(resolve=>(opts?writes:reads).push({url,resolve}));
        api.complete('prompt',state,{type:'agent_end',host:'pi',turn_id:'old-turn'});
        const card=state.messages.find(row=>row.completion).completion;assert.equal(card.phase,'loading');
        const pending=e.call(handler,'prompt',initial.project_id,...args);
        assert.equal(reads.length,1);assert.equal(writes.length,1);
        reads[0].resolve({ok:activity!=='error',json:async()=>activity==='error'?{detail:'unreadable'}:{operations:[]}});
        await new Promise(resolve=>setImmediate(resolve));assert.equal(card.phase,activity==='error'?'error':'ready');
        if(activity==='live-message') e.call('handleAgentEvent','prompt',{type:'user_prompt',text:'new live text',seq:8,host:'pi'});
        if(activity==='new-completion') {
            api.complete('prompt',state,{type:'agent_end',host:'pi',turn_id:'new-turn'});
            assert.equal(reads.length,2);reads[1].resolve({ok:true,json:async()=>({operations:[]})});
            await new Promise(resolve=>setImmediate(resolve));
        }
        const next=copy(initial);next.revision=5;next.updated_at=500;Object.assign(next.nodes[0],fields);
        writes[0].resolve({ok:true,json:async()=>({success:true,canvas:next,...(handler==='forkAgentSession'?{branch:{id:'new'}}:{})})});
        await pending;assert.equal(e.node().current_branch,'new','real authority receiver adopts the confirmed branch');
        const genuine=activity==='live-message'||activity==='new-completion';
        assert.equal(state.messages.length,genuine?3:0);
        assert.equal(state.historyLoaded,genuine);assert.equal(state.historyCursor,genuine?7:null);
        assert.equal(state.historyHasMore,genuine);assert.equal(state._timelineGeneration,genuine?0:1);
        assert.equal(state.draft,'unsent 中文');
        if(activity==='live-message') assert.equal(state.messages[2].text,'new live text');
        if(activity==='new-completion') assert.equal(state.messages[2].completion.turnId,'new-turn');
    });
});

test('#413 accepted ops undo uses real authority receiver and preserves unrelated pending human edits', async()=>{
    const initial=seed();
    initial.nodes.push({id:'agent',type:'smart-agent',agentCli:'pi'}, {id:'agent-result',type:'smart-prompt',text:'Agent addition'});
    const e=editor(initial);
    e.edit('unrelated human edit',{userTouchedAt:1234,promptEditedByUser:true});
    loadModules(e.ctx,['canvas-agent-completion.js']);
    const state={...e.ctx.createAgentHostView(),projectId:initial.id,activeHost:'pi',viewHost:'pi',viewEpoch:0};
    const api=e.ctx.canvasAgentCompletion;
    Object.assign(e.ctx,{dragState:null,selectionState:null});
    api.configure({getProjectId:()=>e.ctx.canvasId,getView:()=>state,getViews:()=>[['agent',state]],
        hasNode:()=>true,refreshView:()=>{},append:e.ctx.agentAppendMessage,locked:()=>false,
        ask:async()=>true,reload:project=>e.ctx.mergeReloadCanvasNow(project),marks:()=>{}});
    const op={op_id:'create',turn_id:'logical',agent_node_id:'agent',tool:'canvas.create_node',
        before:[{entity:'node',id:'agent-result',path:[],before:{present:false}}],
        after:[{entity:'node',id:'agent-result',path:[],after:{present:true,value:initial.nodes[2]}}],
        touched_node_ids:['agent-result'],irreversible_effects:[],undone:false};
    const remote=copy(initial);remote.revision=5;remote.updated_at=500;remote.nodes=remote.nodes.filter(n=>n.id!=='agent-result');
    const calls=[];
    e.ctx.fetch=async(url,options)=>{
        calls.push({url,options});
        if(options?.method === 'POST'){op.undone=true;return {ok:true,json:async()=>({status:'reverted',reverted:['create'],already_reverted:[],conflicts:[],irreversible_effects:[],error:null})};}
        return {ok:true,json:async()=>url.includes('/ops?')?{operations:[copy(op)]}:{canvas:remote}};
    };
    api.complete('agent',state,{type:'agent_end',host:'pi',turn_id:'logical'});
    for(let i=0;i<8;i++) await Promise.resolve();
    await api.undo('agent',state,state.messages[0].completion,null);
    assert.deepEqual(calls.map(c=>c.options?.method === 'POST'?'POST':c.url.includes('/ops?')?'ops':'canvas'),['ops','POST','canvas','ops']);
    assert.equal(e.live().nodes.some(n=>n.id==='agent-result'),false);
    assert.equal(e.node().text,'unrelated human edit');
    assert.equal(e.node().userTouchedAt,1234);assert.equal(e.node().promptEditedByUser,true);
    assert.match(state.messages[0].completion.notice,/已接收权威画布/);
});

test('#413 UNDO_CONFLICT leaves same-target human edits, pending save and composer draft intact', async()=>{
    const initial=seed();
    initial.nodes.push({id:'agent',type:'smart-agent',agentCli:'pi'});
    const e=editor(initial);
    e.edit('human 中文 edit',{userTouchedAt:2345,promptEditedByUser:true});
    loadModules(e.ctx,['canvas-agent-completion.js']);
    const state={...e.ctx.createAgentHostView(),projectId:initial.id,activeHost:'pi',viewHost:'pi',viewEpoch:0,
        draft:'unsent 中文 draft',inputFocus:{focused:true,start:2,end:5,direction:'forward'}};
    const api=e.ctx.canvasAgentCompletion;
    api.configure({getProjectId:()=>e.ctx.canvasId,getView:()=>state,getViews:()=>[['agent',state]],
        hasNode:()=>true,refreshView:()=>{},append:e.ctx.agentAppendMessage,locked:()=>false,
        ask:async()=>true,reload:project=>e.ctx.mergeReloadCanvasNow(project),marks:()=>{}});
    const op={op_id:'edit',turn_id:'logical',agent_node_id:'agent',tool:'canvas.update_node',
        before:[{entity:'node',id:'prompt',path:['text'],before:{present:true,value:'old'}}],
        after:[{entity:'node',id:'prompt',path:['text'],after:{present:true,value:'before'}}],
        irreversible_effects:[],undone:false};
    const calls=[];
    e.ctx.fetch=async(url,options)=>{
        calls.push({url,options});
        return options?{ok:false,status:409,json:async()=>({detail:{code:'UNDO_CONFLICT',message:'Human edit',
            details:{status:'conflict',conflicts:[{node_id:'prompt',reason:'changed'}],reverted:[],already_reverted:[]}}})}
            :{ok:true,json:async()=>({operations:[op]})};
    };
    api.complete('agent',state,{type:'agent_end',host:'pi',turn_id:'logical'});
    for(let i=0;i<8;i++) await Promise.resolve();
    await api.undo('agent',state,state.messages[0].completion,'edit');
    assert.deepEqual(calls.map(c=>c.options?'POST':'ops'),['ops','POST'],'conflict must never invoke the authority receiver');
    assert.equal(state.messages[0].completion.operations[0].undone,false);
    assert.match(state.messages[0].completion.notice,/撤销未执行/);
    assert.equal(state.draft,'unsent 中文 draft');
    assert.deepEqual(state.inputFocus,{focused:true,start:2,end:5,direction:'forward'});
    assert.equal(e.node().text,'human 中文 edit');
    assert.equal(e.node().userTouchedAt,2345);assert.equal(e.node().promptEditedByUser,true);
    const saved=[];
    e.ctx.fetch=async(url,options)=>{saved.push(JSON.parse(options.body));return {ok:true,status:200,json:async()=>({saved:true,revision:5, saved_revision:5,updated_at:500})};};
    assert.equal(await e.call('saveCanvas'),true);
    const update=saved.flatMap(batch=>batch.mutations||[]).find(item=>item.node?.id==='prompt');
    assert.equal(update?.node.text,'human 中文 edit','conflict cannot acknowledge or discard the pending human body');
    assert.equal(update.node.userTouchedAt,2345);assert.equal(update.node.promptEditedByUser,true);
});

test('R1: repeated old broadcasts keep unsaved body and metadata, and body is still sent', async()=>{
    const e=editor();
    e.edit('human body',{userTouchedAt:1234,promptEditedByUser:true});
    e.call('applyMergedServerCanvas',seed());
    e.call('applyMergedServerCanvas',seed());
    assert.equal(e.node().text,'human body');
    assert.equal(e.node().userTouchedAt,1234);
    assert.equal(e.node().promptEditedByUser,true);
    const sent=[];
    e.ctx.fetch=async (url,options)=>{
        sent.push(JSON.parse(options.body));
        return {ok:true,status:200,json:async()=>({saved:true,revision:5, saved_revision:5,updated_at:500})};
    };
    assert.equal(e.ctx.canvasId,'e2e-tabbit-a2');
    assert.equal(e.live().format,'firefly-canvas-v1');
    assert.equal(e.ctx.canvasSyncInFlight,false);
    assert.equal(await e.call('saveCanvas'),true,JSON.stringify(e.harness.toasts));
    const update=sent.flatMap(batch=>batch.mutations||[]).find(item=>item.node?.id==='prompt');
    assert.equal(update?.node.text,'human body');
});

test('R2: Agent merge advances only server shadow, never swallows local body from the next save',async()=>{
    const e=editor();
    e.edit('not yet saved',{userTouchedAt:2345,promptEditedByUser:true});
    const remote=seed(); remote.revision=5; remote.updated_at=500;
    remote.nodes.push({id:'agent-result',type:'smart-prompt',text:'remote addition'});
    e.ctx.pendingAgentMergeFingerprint=JSON.stringify({nodes:e.live().nodes,connections:e.live().connections});
    e.call('applyMergedServerCanvas',remote,{agentUndo:true});
    const sent=[];
    e.ctx.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:true,status:200,json:async()=>({saved:true,revision:6, saved_revision:6,updated_at:600})};};
    assert.equal(await e.call('saveCanvas'),true,JSON.stringify(e.harness.toasts));
    const update=sent.flatMap(batch=>batch.mutations||[]).find(item=>item.node?.id==='prompt');
    assert.equal(update?.node.text,'not yet saved');
    assert.equal(e.live().nodes.some(node=>node.id==='agent-result'),true);
});

test('R3: stale dedicated adoption never replaces a newer canvas or its pending body',async()=>{
    const latest=seed();latest.revision=6;latest.updated_at=600;latest.nodes[0].text='new server';
    const e=editor(latest);
    e.edit('pending later',{userTouchedAt:3456,promptEditedByUser:true});
    await e.call('adoptServerCanvas',seed());
    assert.equal(e.live().revision,6);
    assert.equal(e.node().text,'pending later');
    assert.equal(e.call('applyConversationCanvasResponse',seed()),false);
    assert.equal(e.node().userTouchedAt,3456);
});

test('confirmed human settings undo and redo only their own fields and metadata',async()=>{
    for(const [endpoint,handler,args,fields] of [
        ['autonomy','setAgentAutonomy',['standard'],{autonomy:'standard'}],
        ['fork','forkAgentSession',['entry-1','named'],{branches:[{id:'original'},{id:'branch-2'}],current_branch:'branch-2'}],
        ['switch-branch','switchAgentBranch',['branch-2'],{current_branch:'branch-2'}],
    ]){
        const initial=seed();Object.assign(initial.nodes[0],{type:'smart-agent',model:'old-model',autonomy:'cautious',branches:[{id:'original'}],current_branch:'original'});
        const e=editor(initial);e.ctx.agentTuiState=new Map();e.ctx.renderAgentNode=()=>{};
        const remote=copy(initial);remote.revision=5;remote.updated_at=500;
        Object.assign(remote.nodes[0],fields,{userTouchedAt:5000});
        remote.nodes.push({id:'remote-sibling',type:'smart-prompt',text:'keep remote'});
        e.ctx.fetch=async()=>({ok:true,status:200,json:async()=>({success:true,persisted:true,canvas:remote,...fields,...(endpoint==='fork'?{branch:{id:'branch-2'}}:{})})});
        await e.call(handler,'prompt',initial.project_id,...args);
        assert.equal(evaluate(e.ctx,'undoStack.length'),1,endpoint+' must have a confirmed action');
        await e.call('performUndo');
        for(const key of Object.keys(fields)) assert.deepEqual(fromContext(e.node()[key]),initial.nodes[0][key],endpoint+' undo '+key);
        assert.equal(e.node().userTouchedAt,null);
        assert.equal(e.node().createdBy,'agent');assert.equal(e.node().agentNodeId,'agent');assert.equal(e.node().promptEditedByUser,false);
        assert.equal(e.live().nodes.some(n=>n.id==='remote-sibling'),true,'unrelated remote addition is not undone');
        await e.call('performRedo');
        for(const [key,value] of Object.entries(fields)) assert.deepEqual(fromContext(e.node()[key]),value,endpoint+' redo '+key);
        assert.equal(e.node().userTouchedAt,5000);
    }
    for(const ok of [true,false]){
        const initial=seed();Object.assign(initial.nodes[0],{type:'smart-agent',model:'same'});
        const e=editor(initial);e.ctx.agentTuiState=new Map();e.ctx.renderAgentNode=()=>{};
        e.ctx.fetch=async()=>({ok,status:ok?200:409,json:async()=>({success:ok,persisted:true,canvas:initial,model:'same'})});
        await e.call('setAgentModel','prompt',initial.project_id,'same');
        assert.equal(evaluate(e.ctx,'undoStack.length'),0,'failed and same-value settings have no undo step');
        assert.equal(e.node().userTouchedAt,null);
    }
});

test('host model undo and redo use conditional settings authority without reverting advanced bindings', async()=>{
    const initial=seed();
    Object.assign(initial.nodes[0],{type:'smart-agent',agentCli:'pi',model:'old-model',
        agentHostSettings:{pi:{model:'old-model',effort:'low'}},
        agentHostSessions:{pi:{extSessionId:'native-original',branches:[],current_branch:''}},
        extSessionId:'native-original',branches:[],current_branch:''});
    const e=editor(initial);e.ctx.agentTuiState=new Map();e.ctx.renderAgentNode=()=>{};
    e.ctx.applyAgentHostSettingsAuthority=()=>{};
    const requests=[];
    e.ctx.fetch=async(url,options)=>{
        const body=JSON.parse(options.body);requests.push({url,body});
        const next=copy(e.state());next.revision++;next.updated_at+=100;
        const node=next.nodes[0];
        node.model=body.model;node.agentHostSettings.pi.model=body.model;node.userTouchedAt=next.updated_at;
        if(url.endsWith('/settings')){
            assert.deepEqual(body.expected,{host:'pi',model:e.node().model,effort:'low'});
            assert.equal(body.user_edit,true);
        } else assert.ok(url.endsWith('/model'));
        return {ok:true,status:200,json:async()=>({success:true,persisted:true,canvas:next,model:body.model})};
    };
    await e.call('setAgentModel','prompt',initial.project_id,'new-model');
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    assert.ok(evaluate(e.ctx,'undoStack[0].agentHostSettingsEdit'));
    const progress=copy(e.state());progress.revision++;progress.updated_at+=100;
    progress.nodes[0].extSessionId='native-advanced';progress.nodes[0].agentHostSessions.pi.extSessionId='native-advanced';
    progress.nodes.push({id:'remote-sibling',type:'smart-prompt',text:'keep remote'});
    e.call('applyMergedServerCanvas',progress);
    await e.call('performUndo');
    assert.equal(e.node().model,'old-model');
    assert.equal(e.node().extSessionId,'native-advanced');
    assert.equal(e.node().agentHostSessions.pi.extSessionId,'native-advanced');
    assert.ok(e.node().userTouchedAt>initial.updated_at,'undo is a fresh human transaction, not timestamp restoration');
    assert.equal(evaluate(e.ctx,'undoStack.length'),0,JSON.stringify(e.harness.toasts));
    assert.equal(evaluate(e.ctx,'redoStack.length'),1);
    await e.call('performRedo');
    assert.equal(e.node().model,'new-model');
    assert.equal(e.node().agentHostSessions.pi.extSessionId,'native-advanced');
    assert.ok(e.live().nodes.some(node=>node.id==='remote-sibling'));
    assert.deepEqual(requests.map(request=>request.body.model),['new-model','old-model','new-model']);
});

for(const hostSwitch of [false,true]) test(`settings undo refreshes docked ${hostSwitch?'host identity':'effective effort'} from authority`,async()=>{
    const initial=seed();
    const before={...copy(initial.nodes[0]),type:'smart-agent',dock:'right',agentCli:'pi',model:'pi-old',
        agentHostSettings:{pi:{model:'pi-old',effort:'low'},codex:{model:'cx-new',effort:'high'}},
        agentHostSessions:{pi:{extSessionId:'pi-kept'},codex:{extSessionId:'cx-kept'}}};
    const after=copy(before);after.agentCli=hostSwitch?'codex':'pi';after.model=hostSwitch?'cx-new':'pi-new';
    after.agentHostSettings[after.agentCli]={model:after.model,effort:'high'};
    initial.nodes=[after];
    const e=editor(initial);loadModules(e.ctx,['canvas-agent-tui.js']);
    const state=e.ctx.getAgentTuiState('prompt');
    state.effortState={requested:'high',submitted:'high',effective:'high',source:'pi:get_state'};
    const rendered=[];e.ctx.renderAgentNode=id=>rendered.push({id,host:state.viewHost,effective:state.effortState.effective});
    e.ctx.pushAgentHostSettingsUndo(before,after);
    const remote=copy(initial);remote.revision++;remote.updated_at+=100;remote.nodes=[before];
    const evidence={requested:'low',submitted:'low',effective:'low',source:'pi:get_state'};
    e.ctx.fetch=async()=>({ok:true,status:200,json:async()=>({success:true,persisted:true,canvas:remote,effort_state:evidence})});
    await e.ctx.performUndo();
    assert.equal(e.node().agentCli,'pi');
    assert.equal(state.activeHost,'pi');assert.equal(state.viewHost,'pi');
    assert.deepEqual(fromContext(state.effortState),evidence);
    assert.deepEqual(rendered,[{id:'prompt',host:'pi',effective:'low'}]);
    assert.equal(evaluate(e.ctx,'undoStack.length'),0);assert.equal(evaluate(e.ctx,'redoStack.length'),1);
    assert.match(e.ctx.agentNodeBodyHtml(e.node()), /data-agent-effort-picker="prompt"[^>]*><span[^>]*>思考<\/span><b>low<\/b>/);
});

test('already accepted branch transitions clear old history even when HTTP authority is now stale',async()=>{
    const initial=seed();Object.assign(initial.nodes[0],{type:'agent',current_branch:'original',branches:[{id:'original'},{id:'branch-2'}]});
    const e=editor(initial);e.ctx.agentTuiState=new Map();e.ctx.renderAgentNode=()=>{};
    const state=e.call('getAgentTuiState','prompt');state.messages.push({role:'assistant',text:'old branch'});state.toolActivities.set('old-tool',{status:'done'});
    let release;
    const remote=copy(initial);remote.revision=5;remote.updated_at=500;Object.assign(remote.nodes[0],{current_branch:'branch-2',userTouchedAt:5000});
    e.ctx.fetch=async()=>{await new Promise(resolve=>{release=resolve;});return {ok:true,status:200,json:async()=>({success:true,current_branch:'branch-2',canvas:remote})};};
    const switching=e.call('switchAgentBranch','prompt',initial.project_id,'branch-2');
    e.call('applyMergedServerCanvas',remote);
    const later=copy(remote);later.revision=6;later.updated_at=600;later.nodes.push({id:'unrelated',text:'new authority'});
    e.call('applyMergedServerCanvas',later);
    release();await switching;
    assert.equal(e.live().revision,6,'receipt must not adopt the stale canvas');
    assert.equal(e.node().current_branch,'branch-2');
    assert.equal(state.messages.length,0,'the accepted branch cannot keep the old branch transcript');
    assert.equal(state.toolActivities.size,0);
    assert.equal(evaluate(e.ctx,'undoStack.length'),1,'late receipt still completes only its own confirmed action');
    await e.call('performUndo');assert.equal(e.node().current_branch,'original');
    assert.equal(e.live().nodes.some(n=>n.id==='unrelated'),true);
});

test('fork receipt and undo preserve a concurrent branch append and its protection',async()=>{
    const initial=seed();Object.assign(initial.nodes[0],{type:'agent',current_branch:'original',branches:[{id:'original'}]});
    const e=editor(initial);e.ctx.agentTuiState=new Map();e.ctx.renderAgentNode=()=>{};
    const state=e.call('getAgentTuiState','prompt');state.messages.push({role:'assistant',text:'old branch'});
    const remote=copy(initial);remote.revision=5;remote.updated_at=500;Object.assign(remote.nodes[0],{branches:[{id:'original'},{id:'own-fork'}],current_branch:'own-fork',userTouchedAt:5000});
    let release;e.ctx.fetch=async()=>{await new Promise(resolve=>{release=resolve;});return {ok:true,status:200,json:async()=>({success:true,branch:{id:'own-fork'},canvas:remote})};};
    const forking=e.call('forkAgentSession','prompt',initial.project_id,'entry-1','own');
    e.call('applyMergedServerCanvas',remote);
    const later=copy(remote);later.revision=6;later.updated_at=600;later.nodes[0].branches.push({id:'concurrent'});later.nodes[0].userTouchedAt=6000;
    e.call('applyMergedServerCanvas',later);release();await forking;
    assert.equal(state.messages.length,0,'later branch append does not block the confirmed transition');
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    await e.call('performUndo');
    assert.deepEqual(fromContext(e.node().branches).map(b=>b.id),['original','concurrent']);
    assert.equal(e.node().current_branch,'original');assert.equal(e.node().userTouchedAt,6000);
    await e.call('performRedo');
    assert.deepEqual(new Set(fromContext(e.node().branches).map(b=>b.id)),new Set(['original','own-fork','concurrent']));
    assert.equal(e.node().current_branch,'own-fork');assert.equal(e.node().userTouchedAt,6000);
});

test('human action projection uses the real durable storage boundary',()=>{
    const e=editor();Object.assign(e.node(),{type:'local-edit',_leBusy:false,dockCollapsed:false});
    const project=node=>JSON.parse(e.ctx.FireflyProjectCanvasMutations.durableSnapshotFromCanvas(e.call('canvasForStorage')).nodes[node.id]);
    const action=e.call('beginSmartHumanEdit',[e.node()],{project,prompt:true,at:1234});
    e.node()._leBusy=true;e.node().dockCollapsed=true;e.node().running=true;
    assert.equal(e.call('finishSmartHumanEdit',action,[e.node()]),false,'UI-only changes cannot take over a node');
    assert.equal(e.node().userTouchedAt,null);
    const changed=e.call('beginSmartHumanEdit',[e.node()],{project,prompt:true,at:1235});
    e.node().text='';
    assert.equal(e.call('finishSmartHumanEdit',changed,[e.node()]),true);
    assert.equal(e.node().userTouchedAt,1235);assert.equal(e.node().promptEditedByUser,true);
});

test('human Agent settings adopt authority through the real receiver without swallowing pending edits',async()=>{
    const initial=seed();
    initial.nodes.push({id:'agent-settings',type:'smart-agent',model:'old-model',createdBy:'agent',agentNodeId:'creator',userTouchedAt:null,promptEditedByUser:false});
    const e=editor(initial);
    e.ctx.agentTuiState=new Map();
    e.ctx.renderAgentNode=()=>{}; // DOM boundary only; actual request/receiver/pending logic is loaded.
    e.edit('unsaved prompt',{userTouchedAt:3456,promptEditedByUser:true});
    const remote=copy(initial);remote.revision=5;remote.updated_at=500;
    Object.assign(remote.nodes[1],{model:'new-model',userTouchedAt:5000});
    const sent=[];
    e.ctx.fetch=async(url,options)=>{
        sent.push({url,body:JSON.parse(options.body)});
        return {ok:true,status:200,json:async()=>url.endsWith('/model')
            ? {success:true,persisted:true,model:'new-model',canvas:remote}
            : {saved:true,revision:6, saved_revision:6,updated_at:600}};
    };
    await e.call('setAgentModel','agent-settings',initial.project_id,'new-model');
    assert.equal(e.live().nodes.find(n=>n.id==='agent-settings').model,'new-model');
    assert.equal(e.live().nodes.find(n=>n.id==='agent-settings').userTouchedAt,5000);
    assert.equal(e.node().text,'unsaved prompt');
    assert.equal(evaluate(e.ctx,'smartCanvasServerShadow').nodes.find(n=>n.id==='prompt').text,'before');
    assert.equal(e.call('receiveAgentSettingsCanvas',initial),false,'old authority cannot roll back the accepted revision');
    const wrongProject=copy(remote);wrongProject.project_id='another-project';wrongProject.revision=8;
    assert.equal(e.call('receiveAgentSettingsCanvas',wrongProject),false,'late response cannot enter another project');
    assert.equal(e.live().revision,5);
    assert.equal(await e.call('saveCanvas'),true);
    const mutation=sent[1].body.mutations.find(m=>m.node?.id==='prompt');
    assert.equal(mutation.node.text,'unsaved prompt');
    assert.equal(mutation.node.promptEditedByUser,true);
    assert.equal(sent[0].body.user_edit,true);
});

test('R4: old ack keeps compensating undo, later ack clears only accepted intent',async()=>{
    const e=editor();
    e.call('pushUndo');
    e.edit('sent body',{userTouchedAt:4567,promptEditedByUser:true});
    let release;const sent=[];
    e.ctx.fetch=async(url,options)=>{
        sent.push(JSON.parse(options.body));
        if(sent.length===1) await new Promise(resolve=>{release=resolve;});
        return {ok:true,status:200,json:async()=>({saved:true,revision:4+sent.length, saved_revision:4+sent.length,updated_at:400+100*sent.length})};
    };
    const saving=e.call('saveCanvas');
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(typeof release,'function');
    await e.call('performUndo');
    assert.equal(e.node().text,'before');
    assert.equal(e.node().userTouchedAt,null);
    assert.equal(e.node().promptEditedByUser,false);
    release();assert.equal(await saving,true);
    const accepted=seed();accepted.revision=5;accepted.updated_at=500;
    Object.assign(accepted.nodes[0],{text:'sent body',userTouchedAt:4567,promptEditedByUser:true});
    e.call('applyMergedServerCanvas',accepted);
    assert.equal(e.node().text,'before');
    assert.equal(e.node().promptEditedByUser,false);
    assert.equal(await e.call('saveCanvas'),true,JSON.stringify(e.harness.toasts));
    const compensation=sent[1].mutations.find(item=>item.node?.id==='prompt').node;
    assert.equal(compensation.text,'before');assert.equal(compensation.userTouchedAt,null);assert.equal(compensation.promptEditedByUser,false);
    const newest=seed();newest.revision=7;newest.updated_at=700;
    Object.assign(newest.nodes[0],{text:'new authority',userTouchedAt:7000,promptEditedByUser:true});
    e.call('applyMergedServerCanvas',newest);
    assert.equal(e.node().text,'new authority');
});

test('R4b: stale ack clears accepted intent against the newest shadow, not the stale live overlay',async()=>{
    const e=editor();e.edit('accepted A',{userTouchedAt:4567,promptEditedByUser:true});
    let release;const sent=[];
    e.ctx.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));await new Promise(resolve=>{release=resolve;});return {ok:true,status:200,json:async()=>({saved:true,revision:5, saved_revision:5,updated_at:500})};};
    const saving=e.call('saveCanvas');await new Promise(resolve=>setImmediate(resolve));
    const newer=seed();newer.revision=6;newer.updated_at=600;newer.nodes[0].text='new authority B';
    e.call('applyMergedServerCanvas',newer);assert.equal(e.node().text,'accepted A');
    release();assert.equal(await saving,true);
    assert.equal(e.node().text,'new authority B');
    assert.equal(e.live().revision,6);
    assert.equal(await e.call('saveCanvas'),true);
    assert.equal(sent.length,1);
});

test('R5: ambiguous duplicate assets keep pending and cannot be acknowledged by a no-write save',async()=>{
    const base=seed();base.nodes[0].type='smart-image';base.nodes[0].images=[{asset_id:'shared',name:'A'},{asset_id:'shared',name:'B'}];
    const e=editor(base);
    e.node().images[1].name='local B';e.call('scheduleSave');
    const remote=copy(base);remote.revision=5;remote.updated_at=500;remote.nodes[0].images.push({asset_id:'remote',name:'remote C'});
    e.call('applyMergedServerCanvas',remote);
    assert.ok(e.harness.toasts.some(message=>message.includes('冲突')));
    let requests=0;e.ctx.fetch=async()=>{requests++;throw new Error('ambiguous intent must not be sent');};
    assert.equal(await e.call('saveCanvas'),false);
    assert.equal(requests,0);
    assert.equal(e.call('smartCanvasPendingState').journal.hasPending(),true);
});

test('R1b: local title replays after server metadata and remains a real save mutation',async()=>{
    const e=editor();e.live().title='local title';e.call('scheduleSave');
    e.call('applyMergedServerCanvas',seed());assert.equal(e.live().title,'local title');
    const sent=[];e.ctx.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:true,status:200,json:async()=>({saved:true,revision:5, saved_revision:5,updated_at:500})};};
    assert.equal(await e.call('saveCanvas'),true);
    assert.equal(sent.flatMap(batch=>batch.mutations).find(item=>item.op==='set_canvas_meta')?.title,'local title');
});

test('R4c: a rejected PATCH is not an accepted disk failure and retains its pending intent', async () => {
    const e = diskSaveEditor();
    const requests = [];
    e.edit('rejected edit');
    e.ctx.fetch = async (url, init) => {
        requests.push([url.split('/').at(-1), init?.method]);
        return diskReply(diskReceipt(5, 4, 'failed'), 503);
    };
    assert.equal(await e.call('saveCanvas'), false);
    assert.deepEqual(requests, [['canvas', 'PATCH']]);
    assert.equal(e.call('smartCanvasPendingState').journal.hasPending(), true);
    assert.equal(e.ctx.contentDirty, true);
    assert.equal(e.state().revision, 4);
    assert.equal(e.button.hidden, true);
});

test('R4d: media import changes reference identity without losing a later rename',async()=>{
    const base=seed();base.nodes[0].type='smart-image';base.nodes[0].images=[];
    const e=editor(base);e.node().images=[{url:'/test-image.png',name:'before import'}];e.call('scheduleSave');
    let release;const sent=[];
    e.ctx.fetch=async(url,options)=>{
        if(url.endsWith('/media/import')){await new Promise(resolve=>{release=resolve;});return {ok:true,status:200,json:async()=>({media:{asset_id:'imported',kind:'image',name:'before import'}})};}
        if(url === '/api/canvases/e2e-tabbit-a2'){
            const canvas = {...copy(base), revision:4 + sent.length, updated_at:400 + 100 * sent.length};
            canvas.nodes = [sent.at(-1).mutations.find(change => change.op === 'upsert_node').node];
            return diskReply({canvas});
        }
        sent.push(JSON.parse(options.body));return {ok:true,status:200,json:async()=>({saved:true,revision:4+sent.length, saved_revision:4+sent.length,updated_at:400+100*sent.length})};
    };
    const saving=e.call('saveCanvas');await new Promise(resolve=>setImmediate(resolve));assert.equal(typeof release,'function');
    e.node().images[0].name='late rename';e.call('scheduleSave');
    release();assert.equal(await saving,true,JSON.stringify(e.harness.toasts));
    assert.equal(e.node().images[0]?.name,'late rename');assert.equal(e.node().images[0]?.asset_id,'imported');
    assert.equal(await e.call('saveCanvas'),true);
    assert.equal(sent[1].mutations.find(item=>item.node?.id==='prompt').node.images[0].name,'late rename');
});

test('#550: a partial acknowledgement preserves the failed image and later edits across a 409 rebase', async()=>{
    const initial = seed();
    initial.nodes.push({id:'other', type:'smart-image', images:[{asset_id:'durable', name:'existing'}]});
    const e = editor(initial);
    const pending = {id:'pending', type:'smart-image', images:[{output_id:'pending-output', url:'/assets/input/broken.png', name:'before'}]};
    e.live().nodes.push(pending);
    e.live().connections.push({id:'safe-edge', sourceNodeId:'prompt', targetNodeId:'other'}, {id:'pending-edge', from:'other', to:'pending'});
    e.edit('safe local edit');
    const remote = copy(initial);
    remote.revision = 5;
    remote.updated_at = 500;
    remote.nodes.push({id:'new-remote', type:'smart-prompt', text:'keep remote'});
    const sent = [];
    let release;
    e.ctx.fetch = async (url, options) => {
        if(url === '/api/canvases/e2e-tabbit-a2'){
            const canvas = {...copy(remote), revision:6, updated_at:600};
            const changes = sent[1].mutations;
            canvas.nodes[0] = changes.find(change => change.op === 'upsert_node').node;
            canvas.connections.push(changes.find(change => change.op === 'upsert_edge').edge);
            return diskReply({canvas});
        }
        if(url.endsWith('/media/import')) return {ok:false, status:500, json:async()=>({detail:'Temporary archive error'})};
        assert.equal(options.method, 'PATCH');
        sent.push(JSON.parse(options.body));
        if(sent.length === 1){
            await new Promise(resolve => {release = resolve;});
            return {ok:false, status:409, json:async()=>({detail:{canvas:remote}})};
        }
        return {ok:true, status:200, json:async()=>({saved:true, revision:6, saved_revision:6, updated_at:600})};
    };
    const saving = e.call('saveCanvas');
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(typeof release, 'function', 'the safe PATCH proceeds despite failed archive');
    e.live().nodes.find(node => node.id === 'pending').images[0].name = 'renamed while saving';
    e.call('scheduleSave');
    release();
    assert.equal(await saving, false, 'partial save cannot be reported as a full save');
    assert.equal(sent.length, 2);
    for(const batch of sent){
        assert.equal(batch.mutations.find(change => change.node?.id === 'prompt')?.node.text, 'safe local edit');
        assert.ok(batch.mutations.some(change => change.edge?.id === 'safe-edge'));
        assert.doesNotMatch(JSON.stringify(batch), /broken\.png|pending-edge|pending-output/);
    }
    assert.equal(e.ctx.persistedCoreSnapshot.edges['safe-edge'], undefined, 'metadata ACK is not a full read');
    assert.equal(await e.call('refreshSmartCanvasAuthority', e.call('smartCanvasPendingState')), true);
    assert.equal(e.ctx.persistedCoreSnapshot.nodes.pending, undefined);
    assert.equal(e.ctx.persistedCoreSnapshot.edges['pending-edge'], undefined);
    assert.ok(e.ctx.persistedCoreSnapshot.edges['safe-edge']);
    assert.deepEqual(e.state().nodes.find(node => node.id === 'pending').images, [{...pending.images[0], name:'renamed while saving'}]);
    assert.ok(e.live().connections.some(edge => edge.id === 'pending-edge'));
    assert.ok(e.live().nodes.some(node => node.id === 'new-remote'));
});

test('#550: Excel preflight permits only rows held by the confirmed save projection', async t=>{
    for(const failSafeEdit of [false, true]) await t.test(failSafeEdit ? 'unrelated failed save' : 'preserves deferred rows', async()=>{
        const initial = seed();
        initial.nodes.push({id:'image', type:'smart-image', x:10, w:160, title:'before', images:[]});
        initial.nodes.push({id:'group', type:'smart-group', items:['image']});
        const e = editor(initial);
        const image = e.live().nodes.find(node => node.id === 'image');
        Object.assign(image, {x:40, w:250, title:'dropped title', promptDraftText:'held prompt', images:[{url:'/assets/input/a.png', name:'a.png'}]});
        e.live().nodes.push({id:'new-image', type:'smart-image', images:[{url:'/assets/input/b.png', name:'b.png'}]});
        e.live().nodes.find(node => node.id === 'group').items.push('new-image');
        e.live().connections.push({id:'deferred-wire', from:'image', to:'new-image'});
        e.edit('safe prompt');
        const writes = [];
        e.ctx.fetch = async (url, options) => {
            if(url.endsWith('/media/import')) return {ok:false, status:500, json:async()=>({detail:'Temporary archive error'})};
            if(url.endsWith('/flush')) return {ok:true, json:async()=>({saved:true, revision:5})};
            assert.equal(options.method, 'PATCH');
            writes.push(JSON.parse(options.body).mutations);
            if(failSafeEdit) return {ok:false, status:500, json:async()=>({detail:'Unrelated PATCH failed'})};
            return {ok:true, status:200, json:async()=>({saved:true, revision:5, saved_revision:5, updated_at:500})};
        };
        const allowed = await e.call('prepareExcelImport', initial.id);
        assert.equal(writes[0].find(change => change.node?.id === 'prompt')?.node.text, 'safe prompt');
        if(!failSafeEdit){
            const remote = copy(initial);
            remote.revision = 6;
            remote.updated_at = 600;
            remote.nodes[0].text = 'safe prompt';
            remote.nodes.push({id:'sheet-import', type:'smart-image', images:[{asset_id:'excel-asset'}]});
            assert.equal(e.call('applyMergedServerCanvas', remote), true);
            assert.ok(e.live().nodes.some(node => node.id === 'sheet-import'));
        }
        assert.doesNotMatch(JSON.stringify(writes), /dropped title|new-image|deferred-wire|held prompt/);
        const live = e.state();
        const held = live.nodes.find(node => node.id === 'image');
        assert.deepEqual([held.x, held.w, held.title, held.promptDraftText, held.images[0].url], [40,250,'dropped title','held prompt','/assets/input/a.png']);
        assert.deepEqual(live.nodes.find(node => node.id === 'group').items, ['image','new-image']);
        assert.ok(live.connections.some(edge => edge.id === 'deferred-wire'));
        assert.equal(allowed, !failSafeEdit);
    });
});

test('#550: Excel rejects an independently deferred edge and an edit after the confirmed save', async t=>{
    for(const late of [false,true]) await t.test(late ? 'unacknowledged edit' : 'edge between existing nodes', async()=>{
        const initial = seed();
        initial.nodes.push({id:'image', type:'smart-image', images:[]});
        initial.connections.push({id:'old-wire', from:'image', to:'prompt'});
        const e = editor(initial);
        const media = {url:'/assets/input/blocked.png', name:'blocked.png'};
        if(late) e.live().nodes.find(node => node.id === 'image').images.push(media);
        else e.live().connections[0].refs = [media];
        const calls = [];
        e.ctx.fetch = async (url, options) => {
            calls.push([url, options.method]);
            assert.ok(url.endsWith('/media/import'));
            return {ok:false, status:500, json:async()=>({detail:'Temporary archive error'})};
        };
        if(late){
            const settle = e.ctx.saveProjectCanvasUntilSettled;
            e.ctx.saveProjectCanvasUntilSettled = async options => {
                const saved = await settle(options);
                assert.equal(saved, true);
                e.edit('unacknowledged prompt');
                return saved;
            };
        }
        assert.equal(await e.call('prepareExcelImport', initial.id), false);
        assert.equal(calls.length, 1);
        assert.deepEqual(late ? e.state().nodes[1].images : e.state().connections[0].refs, [media]);
    });
});

test('#550: save and Run timeouts do not discard a 40-second import response', async()=>{
    const e = editor();
    const timeouts = [];
    let clock = 100;
    e.ctx.Date = class extends Date { static now(){ return clock; } };
    e.ctx.AbortSignal = {timeout(ms){
        const controller = new AbortController();
        timeouts.push({at:clock + ms, controller});
        return controller.signal;
    }};
    const source = {kind:'image', url:'/assets/input/fresh.png', name:'fresh.png'};
    const attempt = {count:0, due:0};
    let finish;
    let posts = 0;
    e.ctx.fetch = async (_url, {method, signal}) => {
        assert.equal(method, 'POST');
        posts++;
        return new Promise((resolve, reject) => {
            finish = resolve;
            signal.addEventListener('abort', () => reject(signal.reason), {once:true});
        });
    };
    const saving = assert.rejects(e.call('importProjectMediaReference', source, attempt, 1600), {projectMediaWaitExpired:true});
    const running = assert.rejects(e.call('importProjectMediaReference', source, attempt, 30100), {projectMediaWaitExpired:true});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(posts, 1);
    const advance = elapsed => {
        clock = 100 + elapsed;
        for(const timer of timeouts) if(timer.at <= clock) timer.controller.abort();
        e.timers.find(timer => timer.ms === elapsed)?.fn();
    };
    advance(1500);
    await saving;
    advance(30000);
    await running;
    advance(40000);
    finish({ok:true, json:async()=>({media:{asset_id:'fresh-id', kind:'image'}})});
    await new Promise(resolve => setImmediate(resolve));
    const archived = e.call('importProjectMediaReference', source, attempt, 42000);
    assert.equal(posts, 1, 'a caller after the late receipt must reuse the original response');
    assert.equal((await archived).asset_id, 'fresh-id');
});

for(const statusPolling of [false,true]) test(`#550: ${statusPolling ? 'unchanged task status' : 'an unanswered POST'} cannot reenter autosave`, async()=>{
    const e = editor();
    const initial = seed();
    const pending = {id:'new-image', type:'smart-image', images:[{url:'/assets/input/pending.png', name:'pending.png'}]};
    e.live().nodes.push(pending);
    let finish, complete = false, clock = 1000, imports = 0, reads = 0, renders = 0, saves = 0;
    const sent = [];
    const indicator = e.harness.element('projectSaveState');
    const message = e.harness.element('projectSaveMessage');
    e.ctx.Date = class extends Date { static now(){ return clock; } };
    const nativeTimer = e.ctx.setTimeout;
    e.ctx.setTimeout = (fn, ms, ...args) => {
        const id = nativeTimer(fn, ms, ...args);
        e.timers.find(timer => timer.id === id).at = clock + ms;
        return id;
    };
    const tick = () => new Promise(resolve => setImmediate(resolve));
    const advance = async elapsed => {
        const end = clock + elapsed;
        for(;;){
            const next = e.timers.filter(timer => !timer.fired && !timer.cancelled && timer.at <= end)
                .sort((a,b) => a.at - b.at)[0];
            if(!next) break;
            clock = next.at;
            next.fired = true;
            next.fn(...next.args);
            await tick();
        }
        clock = end;
    };
    e.ctx.render = () => { renders++; };
    const save = e.ctx.saveCanvas;
    e.ctx.saveCanvas = (...args) => { saves++; return save(...args); };
    e.ctx.fetch = async (url, options) => {
        if(url.endsWith('/media/import')){
            imports++;
            if(statusPolling) return {ok:true, status:202, json:async()=>({task:{id:'original'}})};
            return new Promise(resolve => { finish = resolve; });
        }
        if(url.endsWith('/media/import/original')){
            reads++;
            return {ok:true, status:200, json:async()=>({task:complete
                ? {status:'completed', media:{asset_id:'imported', kind:'image'}} : {status:'running'}})};
        }
        const receipt = () => ({saved:true, revision:initial.revision + sent.length, saved_revision:initial.revision + sent.length, updated_at:400 + sent.length * 100});
        if(url === '/api/canvases/e2e-tabbit-a2'){
            const {revision, updated_at} = receipt();
            const canvas = {...copy(initial), revision, updated_at};
            for(const rows of sent) for(const {op, node} of rows) if(op === 'upsert_node'){
                const index = canvas.nodes.findIndex(existing => existing.id === node.id);
                if(index < 0) canvas.nodes.push(copy(node));
                else canvas.nodes[index] = copy(node);
            }
            return diskReply({canvas});
        }
        if(url.endsWith('/flush')) return {ok:true, status:200, json:async()=>receipt()};
        assert.equal(options.method, 'PATCH');
        sent.push(JSON.parse(options.body).mutations);
        return {ok:true, status:200, json:async()=>receipt()};
    };
    const first = e.call('saveCanvas');
    await tick();
    await advance(1500);
    assert.equal(await first, false);
    const idleAt = {saves,renders};
    const warning = message.textContent;
    assert.equal(indicator.dataset.state, 'partial');
    assert.match(warning, /1/);
    await advance(30000);
    assert.deepEqual({saves,renders}, idleAt, 'unchanged in-flight work cannot cause another save or render');
    assert.equal(indicator.dataset.state, 'partial');
    assert.equal(message.textContent, warning);
    if(statusPolling) assert.ok(reads > 5, 'the original task still gets polled');
    assert.equal(imports, 1);
    assert.equal(sent.length, 0);
    e.edit('edit while pending');
    await advance(5000);
    assert.equal(sent.length, 1);
    assert.equal(sent[0].find(change => change.node?.id === 'prompt')?.node.text, 'edit while pending');
    if(statusPolling) complete = true;
    else finish({ok:true, json:async()=>({media:{asset_id:'imported', kind:'image'}})});
    await tick();
    await advance(6500);
    assert.equal(imports, 1);
    assert.equal(sent.length, 2);
    assert.equal(sent[1].find(change => change.node?.id === 'new-image')?.node.images[0].asset_id, 'imported');
    assert.equal(e.state().nodes.find(node => node.id === 'new-image').images[0].asset_id, 'imported');
    assert.equal(e.node().text, 'edit while pending');
    assert.equal(indicator.dataset.state, 'saved');
});

test('#550: a blocked retry cannot postpone another media retry with a later due date', ()=>{
    const e = editor();
    let clock = 1000;
    e.ctx.Date = class extends Date { static now(){ return clock; } };
    const state = e.call('smartCanvasPendingState');
    state.mediaAttempts = new Map(['first','second'].map((name,index) => {
        const item = {kind:'image', url:`/assets/input/${name}.png`, name};
        return [JSON.stringify([item.kind,item.url]), {item, count:1, due:1100 + index * 200, reason:'Try again'}];
    }));
    const posts = [];
    e.ctx.fetch = (_url, {method,body}) => {
        assert.equal(method, 'POST');
        posts.push(JSON.parse(body).name);
        return new Promise(()=>{});
    };
    const wake = ms => {
        clock += ms;
        const timer = e.timers.find(timer => !timer.fired && !timer.cancelled && timer.ms === ms);
        assert.ok(timer, 'the dispatcher must re-arm while a different request is in flight');
        timer.fired = true;
        timer.fn();
    };
    e.call('scheduleProjectMediaRetry', state);
    wake(100);
    assert.deepEqual(posts, ['first']);
    wake(200);
    assert.deepEqual(posts, ['first','second']);
});

test('#550: three hung imports do not block a fourth, and at most four use the network', async()=>{
    const e = editor();
    const pending = new Map();
    const started = [];
    const response = name => ({ok:true, json:async()=>({media:{asset_id:`id-${name}`, kind:'image'}})});
    e.ctx.fetch = async (_url, {method, body}) => {
        assert.equal(method, 'POST');
        const {name} = JSON.parse(body);
        started.push(name);
        if(name === 'good') return response(name);
        return new Promise(resolve => pending.set(name, () => resolve(response(name))));
    };
    const load = name => e.call('importProjectMediaReference', {kind:'image', url:`/assets/input/${name}.png`, name});
    const blocked = ['a','b','c'].map(load);
    const good = load('good');
    const extra = load('extra');
    assert.deepEqual(started, ['a','b','c','good']);
    assert.equal((await good).asset_id, 'id-good');
    assert.deepEqual(started, ['a','b','c','good','extra']);
    for(const finish of pending.values()) finish();
    await Promise.all([...blocked,extra]);
});

test('#550: failed reads of an existing media receipt back off; healthy pending reads stay at four seconds', async()=>{
    const initial = seed();
    const source = '/assets/input/fresh.png';
    const draft = {...initial, nodes:[...initial.nodes, {id:'pending', type:'smart-image', images:[{url:source, kind:'image'}]}]};
    const e = editor(initial);
    const key = JSON.stringify(['image', source]);
    const attempt = {count:0, due:0, taskId:'original-receipt'};
    const state = {mediaAttempts:new Map([[key, attempt]])};
    let clock = 5000;
    e.ctx.Date = class extends Date { static now(){ return clock; } };
    const timer = e.ctx.setTimeout;
    e.ctx.setTimeout = (fn, delay, ...args) => delay === 100 ? queueMicrotask(() => fn(...args)) : timer(fn, delay, ...args);
    let reads = 0;
    e.ctx.fetch = async (url, options) => {
        assert.equal(url, '/api/project-library/e2e-tabbit-a2/media/import/original-receipt');
        assert.equal(options.method, undefined);
        if(++reads <= 8) return {ok:false, status:503, json:async()=>({detail:'status route offline'})};
        return {ok:true, status:200, json:async()=>({task:{status:'pending'}})};
    };
    for(const delay of [1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000, 4000]){
        const projected = await e.call('projectMediaSaveProjection', draft, state, initial);
        assert.equal(attempt.due - clock, delay);
        assert.equal(attempt.taskId, 'original-receipt', 'a failed status read cannot reserve a second import');
        assert.equal(projected.safe.nodes.some(node => node.id === 'pending'), false);
        clock += delay;
    }
    assert.equal(reads, 9);
    assert.equal(attempt.count, 0);
});

test('#550: a legacy bad URL is neither erased nor rewritten while an unrelated node saves', async()=>{
    const initial = seed();
    const legacy = {id:'legacy-image', type:'smart-image', images:[{url:'/assets/input/broken.png', name:'legacy'}]};
    initial.nodes.push(legacy);
    const e = editor(initial);
    e.edit('safe edit');
    const sent = [];
    let imports = 0;
    e.ctx.fetch = async (url, options) => {
        if(url.endsWith('/media/import')){
            imports++;
            return {ok:false, status:400, json:async()=>({detail:'Unusable source'})};
        }
        sent.push(JSON.parse(options.body));
        return {ok:true, status:200, json:async()=>({saved:true, revision:5, saved_revision:5, updated_at:500})};
    };
    assert.equal(await e.call('saveCanvas'), false);
    assert.equal(await e.call('saveCanvas'), false);
    assert.equal(imports, 1, 'known permanent failure is not repeatedly requested');
    assert.equal(sent.length, 1);
    assert.doesNotMatch(JSON.stringify(sent), /legacy-image|broken\.png/);
    assert.deepEqual(JSON.parse(e.ctx.persistedCoreSnapshot.nodes['legacy-image']), legacy);
    assert.deepEqual(e.state().nodes.find(node => node.id === 'legacy-image').images, legacy.images);
});

test('#375: redo of an Agent addition retains terminal result received while its undo is pending',async()=>{
    const e=editor();const remote=seed();remote.revision=5;remote.updated_at=500;
    remote.nodes.push({id:'task',type:'agent-task',status:'queued',result:null});
    e.ctx.pendingAgentMergeFingerprint=JSON.stringify({nodes:e.live().nodes,connections:e.live().connections});
    e.call('applyMergedServerCanvas',remote,{agentUndo:true});
    await e.call('performUndo');assert.equal(e.live().nodes.some(node=>node.id==='task'),false);
    const terminal=copy(remote);terminal.revision=6;terminal.updated_at=600;
    Object.assign(terminal.nodes[1],{status:'succeeded',result:{text:'completed output'},completed_at:600});
    e.call('applyMergedServerCanvas',terminal);assert.equal(e.live().nodes.some(node=>node.id==='task'),false);
    await e.call('performRedo');
    assert.equal(e.live().nodes.find(node=>node.id==='task')?.status,'succeeded');
    assert.equal(e.live().nodes.find(node=>node.id==='task')?.result?.text,'completed output');
    const sent=[];e.ctx.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:true,status:200,json:async()=>({saved:true,revision:7, saved_revision:7,updated_at:700})};};
    assert.equal(await e.call('saveCanvas'),true);
    for(const item of sent.flatMap(batch=>batch.mutations||[]).filter(item=>item.node?.id==='task')) assert.equal(item.node.result.text,'completed output');
});

test('R5b: receive preserves two existing media IDs even when they share an asset',async()=>{
    const base=seed();base.nodes[0].type='smart-image';base.nodes[0].images=[{id:'A',asset_id:'shared'},{id:'B',asset_id:'shared'}];
    const e=editor(base);const remote=copy(base);remote.revision=5;remote.updated_at=500;
    e.call('applyMergedServerCanvas',remote);
    assert.deepEqual(Array.from(e.node().images,item=>item.id),['A','B']);
    const sent=[];e.ctx.fetch=async(url,options)=>{sent.push(JSON.parse(options.body));return {ok:true,status:200,json:async()=>({saved:true,revision:6, saved_revision:6,updated_at:600})};};
    assert.equal(await e.call('saveCanvas'),true,JSON.stringify(e.harness.toasts));
    for(const item of sent.flatMap(batch=>batch.mutations||[]).filter(item=>item.node?.id==='prompt')) assert.deepEqual(item.node.images.map(image=>image.id),['A','B']);
    assert.deepEqual(Array.from(e.node().images,item=>item.id),['A','B']);
});

test('history stays newest-first through receive, adopt, PATCH success/conflict/exhaustion and classic PUT',async()=>{
    const old={id:'old-log',createdAt:100},recent={id:'new-log',createdAt:300},local={id:'local-log',createdAt:200};
    for(const boundary of ['broadcast','adopt','PATCH','PATCH-conflict','PATCH-exhaustion','PUT']){
        const initial=seed();if(boundary==='PUT'){delete initial.project_id;delete initial.format;}
        const e=editor(initial);e.live().history=[copy(local)];e.call('scheduleSave');
        const remote=copy(initial);remote.revision=5;remote.updated_at=500;remote.history=[copy(old),copy(recent)];
        if(boundary==='broadcast') e.call('applyMergedServerCanvas',remote);
        else if(boundary==='adopt') await e.call('adoptServerCanvas',remote);
        else {
            let requests=0;
            if(boundary==='PATCH'){
                e.live().history=[copy(old),copy(local),copy(recent)];e.call('scheduleSave');
            }
            e.ctx.fetch=async()=>{
                requests++;
                if(boundary==='PUT') return {ok:true,status:200,json:async()=>({canvas:remote})};
                if(boundary==='PATCH-exhaustion'||(boundary==='PATCH-conflict'&&requests===1)) return {ok:false,status:409,json:async()=>({detail:{canvas:remote}})};
                return {ok:true,status:200,json:async()=>({saved:true,revision:6, saved_revision:6,updated_at:600})};
            };
            assert.equal(await e.call('saveCanvas'),boundary!=='PATCH-exhaustion',boundary+': '+JSON.stringify(e.harness.toasts));
        }
        assert.deepEqual(Array.from(e.live().history,item=>item.id),['new-log','local-log','old-log'],boundary);
    }
});

test('classic PUT ack leaves a later compensating undo with explicit null and false pending',async()=>{
    const initial=seed();delete initial.project_id;delete initial.format;
    const e=editor(initial);e.call('pushUndo');e.edit('A',{userTouchedAt:1234,promptEditedByUser:true});
    let release,started;const ready=new Promise(resolve=>started=resolve),wait=new Promise(resolve=>release=resolve),sent=[];
    e.ctx.fetch=async(url,options)=>{
        const body=JSON.parse(options.body);sent.push(body);started();await wait;
        return {ok:true,status:200,json:async()=>({canvas:{...copy(initial),...body,updated_at:500}})};
    };
    const saving=e.call('saveCanvas');await ready;await e.call('performUndo');release();
    assert.equal(await saving,true);
    assert.equal(e.node().text,'before');assert.equal(e.node().userTouchedAt,null);assert.equal(e.node().promptEditedByUser,false);
    assert.equal(await e.call('saveCanvas'),true);
    assert.equal(sent[1].nodes.find(node=>node.id==='prompt').text,'before');
    assert.equal(sent[1].nodes.find(node=>node.id==='prompt').userTouchedAt,null);
    assert.equal(sent[1].nodes.find(node=>node.id==='prompt').promptEditedByUser,false);
});

test('#773 R3b: removal needs consent and preserves late body and ownership edits',async()=>{
    const e=diskSaveEditor();e.node().images=[{asset_id:'gone'},{asset_id:'live'}];e.edit('A',{userTouchedAt:1234,promptEditedByUser:true});
    const remote=seed();remote.revision=5;remote.updated_at=500;
    e.ctx.fetch=async(url,options)=>{
        if(options?.method==='PATCH') return {ok:false,status:400,json:async()=>({detail:'项目媒体不存在：gone'})};
        if(url.endsWith('/media')) return {ok:true,status:200,json:async()=>({items:[{asset_id:'live'}]})};
        assert.equal(url, `/api/project-library/${remote.project_id}`);
        e.edit('B',{userTouchedAt:2345,promptEditedByUser:true});
        return {ok:true,status:200,json:async()=>({canvas:remote})};
    };
    assert.equal(await e.call('saveCanvas'),false);
    assert.equal(e.node().text,'B');assert.equal(e.node().userTouchedAt,2345);assert.equal(e.node().promptEditedByUser,true);
    assert.deepEqual(Array.from(e.node().images,item=>item.asset_id),['gone','live']);
    const sent=[];e.ctx.fetch=async(url,options)=>{
        if(url.endsWith('/media')) return diskReply({items:[{asset_id:'live'}]});
        sent.push(JSON.parse(options.body));
        return diskReply(diskReceipt(6,6,'saved'));
    };
    assert.equal(await e.call('removeMissingProjectMedia'),true);
    assert.deepEqual(Array.from(e.node().images,item=>item.asset_id),['live']);
    const node=sent[0].mutations.find(item=>item.node?.id==='prompt').node;
    assert.equal(node.text,'B');assert.equal(node.userTouchedAt,2345);assert.deepEqual(node.images.map(item=>item.asset_id),['live']);
});

test('#773: a second rejection after explicit removal stops at the next asset',async()=>{
    const e=diskSaveEditor();
    let patches=0;
    e.ctx.fetch=async(url,init)=>{
        if(init?.method==='PATCH') return diskReply({detail:'项目媒体不存在: '+(++patches===1?'gone':'other')},400);
        return diskReply(url.endsWith('/media')?{items:[]}:{canvas:seed()});
    };
    e.edit('keep',{images:[{asset_id:'gone'},{asset_id:'other'}]});
    assert.equal(await e.call('saveCanvas'),false);
    assert.equal(await e.call('removeMissingProjectMedia'),false);
    assert.equal(await e.call('saveProjectCanvasUntilSettled'),false);
    assert.equal(patches,2);
    assert.deepEqual(e.state().nodes[0].images.map(item=>item.asset_id),['other']);
    assert.equal(e.ctx.debouncedSaveTimer,null);
    assert.equal(e.indicator.dataset.state,'missing-media');
});

test('#773: pending requests, originals, masks and paid outputs are diagnostic only',()=>{
    const api=editor().ctx.FireflyProjectCanvasMutations;
    for(const [node,path] of [
        [{images:[{asset_id:'x',original_asset_id:'original'}]},'images[0].asset_id'],
        [{images:[{asset_id:'x',output_id:'paid'}]},'images[0].asset_id'],
        [{images:[{asset_id:'x'}],pendingTasks:[{taskId:'paid'}]},'images[0].asset_id'],
        [{images:[{asset_id:'other',edit:{op:'color',algo_version:1,source_asset_id:'x'}}]},'images[0].edit.source_asset_id'],
        [{generationSubmissions:[{imageReferenceAssetIds:['x']}]},'generationSubmissions[0].imageReferenceAssetIds[0]'],
        [{maskAssetId:'x'},'maskAssetId'],
        [{running:true,audio_reference_asset_ids:['x']},'audio_reference_asset_ids[0]'],
    ]){
        const sites=api.missingMediaReferences([{op:'upsert_node',node:{id:'node',...node}}],'x');
        assert.equal(sites.length,1);
        assert.equal(sites[0].path,path);
        assert.equal(sites[0].field,null,path);
    }
});

for(const scenario of ['references','paid','recovered','unconfirmed']){
    test('#773: bounded missing media saves, persistent field and explicit recovery: '+scenario, async()=>{
        const e=diskSaveEditor();
        const retry=e.harness.element('projectSaveMediaRetry','button');
        const remove=e.harness.element('projectSaveMediaRemove','button');
        const hint=e.harness.element('projectSaveMediaHint');
        const paid=scenario==='paid';
        const sent=[];
        let restored=false, healthy=false;
        e.ctx.fetch=async(url,init)=>{
            if(init?.method==='PATCH'){
                sent.push(JSON.parse(init.body).mutations);
                return healthy ? diskReply(diskReceipt(5,5,'saved')) : diskReply({detail:'项目媒体不存在: gone'},400);
            }
            if(url.endsWith('/media')) return diskReply({items:restored?[{asset_id:'gone'}]:[]},scenario==='unconfirmed'?503:200);
            return diskReply({canvas:seed()});
        };
        e.live().history=[{id:'row',result_node_id:'prompt',...(paid ? {task_id:'paid',outputs:[{asset_id:'gone'}]} : {reference_asset_ids:['live','gone']})}];
        e.edit('local',paid ? {images:[{asset_id:'gone',output_id:'output-1'}]} : {reference_asset_ids:['gone','live']});
        const before=e.state();
        assert.equal(await e.call('saveProjectCanvasUntilSettled'),false);
        for(let n=0;n<4;n++){
            e.call('scheduleSave');
            await e.call('saveCanvas',{automatic:true});
            e.call('setProjectSaveState','dirty','dirty');
        }
        assert.equal(sent.length,1);
        assert.equal(e.ctx.debouncedSaveTimer,null);
        assert.equal(e.ctx.contentDirty,true);
        assert.equal(e.call('smartCanvasPendingState').journal.hasPending(),true);
        assert.deepEqual(e.state(),before);
        assert.match(e.message.textContent,/保存失败|Save failed/);
        assert.equal(hint.hidden,false);
        for(const part of ['gone','prompt','row',paid?'outputs[0].asset_id':'reference_asset_ids[1]']) assert.ok(hint.textContent.includes(part),hint.textContent);
        assert.equal(retry.hidden,false);
        assert.equal(remove.hidden,paid || scenario==='unconfirmed');
        if(scenario==='references'){
            healthy=true;
            assert.equal(await e.call('removeMissingProjectMedia'),true);
            assert.deepEqual(sent[1].find(m=>m.node).node.reference_asset_ids,['live']);
            assert.deepEqual(sent[1].find(m=>m.history).history[0].reference_asset_ids,['live']);
        }else{
            restored=true;
            assert.equal(await e.call('removeMissingProjectMedia'),false);
            assert.deepEqual(e.state(),before);
            assert.equal(await e.call('manualSaveCanvas'),false);
            assert.equal(sent.length,2);
            healthy=true;
            e.edit('real edit');
            assert.equal(await e.call('saveCanvas',{automatic:true}),true);
            assert.equal(sent.at(-1).find(m=>m.node).node.text,'real edit');
        }
        assert.equal(hint.hidden,true);
        assert.equal(retry.hidden,true);
        assert.equal(remove.hidden,true);
    });
}

test('R1c: acknowledged in-flight media content cannot mask a newer authoritative edit',async()=>{
    const initial=seed();Object.assign(initial.nodes[0],{type:'smart-image',images:[],generationSubmissions:[{idempotencyKey:'queued'}]});
    const e=editor(initial);e.edit('A',{userTouchedAt:1234,promptEditedByUser:true});
    let release,started;const ready=new Promise(resolve=>started=resolve),wait=new Promise(resolve=>release=resolve);
    e.ctx.fetch=async()=>{started();await wait;return {ok:true,status:200,json:async()=>({saved:true,revision:5, saved_revision:5,updated_at:500})};};
    const saving=e.call('saveCanvas');await ready;
    const remote=copy(initial);remote.revision=6;remote.updated_at=600;Object.assign(remote.nodes[0],{text:'B',userTouchedAt:2345,title:'remote title'});
    e.call('applyMergedServerCanvas',remote);release();assert.equal(await saving,true);
    assert.equal(e.node().text,'B');assert.equal(e.node().userTouchedAt,2345);assert.equal(e.node().title,'remote title');
});

test('R5c: ack retires local media rename so a newer remote rename or deletion remains authoritative',async()=>{
    for(const remoteImages of [[{output_id:'out',asset_id:'asset',name:'B'}],[]]){
        const initial=seed();Object.assign(initial.nodes[0],{type:'smart-image',images:[{output_id:'out',asset_id:'asset',name:'before'}]});
        const e=editor(initial);e.node().images[0].name='A';e.edit('A');
        let release,started;const ready=new Promise(resolve=>started=resolve),wait=new Promise(resolve=>release=resolve);
        e.ctx.fetch=async()=>{started();await wait;return {ok:true,status:200,json:async()=>({saved:true,revision:5, saved_revision:5,updated_at:500})};};
        const saving=e.call('saveCanvas');await ready;
        const remote=copy(initial);remote.revision=6;remote.updated_at=600;remote.nodes[0].images=copy(remoteImages);
        e.call('applyMergedServerCanvas',remote);release();assert.equal(await saving,true);
        assert.deepEqual(Array.from(e.node().images,item=>item.name),remoteImages.map(item=>item.name));
    }
});

test('#773 R3c: consent with a confirmed empty library removes the last dangling reference without discarding body',async()=>{
    const e=editor();e.node().images=[{asset_id:'gone'}];e.edit('keep body');
    e.ctx.fetch=async(url,options)=>{
        if(options?.method==='PATCH') return {ok:false,status:400,json:async()=>({detail:'project media not found: gone'})};
        if(url.endsWith('/media')) return {ok:true,status:200,json:async()=>({items:[]})};
        const remote=seed();
        assert.equal(url, `/api/project-library/${remote.project_id}`);
        return {ok:true,status:200,json:async()=>({canvas:remote})};
    };
    assert.equal(await e.call('saveCanvas'),false);
    assert.equal(e.node().images.length,1);
    e.ctx.fetch=async url=>diskReply(url.endsWith('/media') ? {items:[]} : diskReceipt(5,5,'saved'));
    assert.equal(await e.call('removeMissingProjectMedia'),true);
    assert.equal(e.node().text,'keep body');
    assert.equal(e.node().images.length,0);
});

test('R1d: first classic creation is journaled from the real loaded server anchor',async()=>{
    const initial=seed();delete initial.format;delete initial.project_id;
    const e=editor(initial);Object.assign(e.ctx,{
        persistedCoreSnapshot:null,persistedDurableSnapshot:null,canvasLoadReady:false,composer:null,
        loadRecentSmartSettings(){},applyRecentSmartSettingsForCurrentMode(){},updateProviderModels(){},
        frameSmartCanvasContentIfNeeded(){},resumeConversationTasks(){},startCanvasMetaPoll(){},
        restorePersistedAnnotations(){},openCanvasRecoveryWizard(){throw new Error('unexpected recovery wizard');},
    });
    e.ctx.fetch=async()=>({ok:true,status:200,json:async()=>({canvas:copy(initial)})});
    assert.equal(await e.call('loadCanvas'),true,JSON.stringify(e.harness.toasts));
    e.live().nodes.push({id:'first-new',type:'smart-prompt',text:'new after load'});e.call('scheduleSave');
    const remote=copy(initial);remote.updated_at=500;e.call('applyMergedServerCanvas',remote);
    assert.equal(e.live().nodes.find(node=>node.id==='first-new')?.text,'new after load');
});

test('#465: loading and serializing legacy image nodes leaves their saved settings unchanged', async()=>{
    const initial=seed();
    initial.nodes.push(
        {id:'unbound-image',type:'smart-image',runSettings:{model:'old',routingMode:'auto'}},
        {id:'bound-image',type:'smart-image',runSettings:{engine:'api',apiKind:'image',provider_id:'other',model:'old'}},
    );
    const e=editor(initial);
    Object.assign(e.ctx,{
        composer:null, loadRecentSmartSettings(){}, applyRecentSmartSettingsForCurrentMode(){}, updateProviderModels(){},
        frameSmartCanvasContentIfNeeded(){}, resumeConversationTasks(){}, startCanvasMetaPoll(){},
        restorePersistedAnnotations(){}, openCanvasRecoveryWizard(){throw new Error('unexpected recovery wizard');},
        loadProjectViewport(){return {x:0,y:0,scale:1};}, projectSaveState:null,
    });
    e.ctx.fetch=async()=>({ok:true,status:200,json:async()=>({canvas:copy(initial)})});
    assert.equal(await e.call('loadCanvas'),true,JSON.stringify(e.harness.toasts));
    const imageSettings = canvas => canvas.nodes.filter(node => node.type==='smart-image').map(node => node.runSettings);
    assert.deepEqual(imageSettings(e.state()), imageSettings(initial));
    assert.deepEqual(imageSettings(fromContext(e.call('canvasForStorage'))), imageSettings(initial));
});

test('R1e: pending media creation is hydrated after receive while storage and server shadow remain references',async()=>{
    const e=editor();e.live().nodes.push({id:'copied',type:'smart-image',images:[{
        output_id:'out',asset_id:'asset-copy',kind:'image',url:'/api/project-library/e2e-tabbit-a2/media/asset-copy',name:'copied',
    }]});e.call('scheduleSave');
    const remote=seed();remote.revision=5;remote.updated_at=500;e.call('applyMergedServerCanvas',remote);
    const added=e.live().nodes.find(node=>node.id==='copied');
    assert.equal(added.images[0].url,'/api/project-library/e2e-tabbit-a2/media/asset-copy');
    assert.equal(added.images[0].preview_url,'/api/project-library/e2e-tabbit-a2/media/asset-copy/preview');
    assert.equal(e.ctx.persistedCoreSnapshot.nodes.copied,undefined);
    let sent;e.ctx.fetch=async(_url,options)=>{sent=JSON.parse(options.body);return {ok:true,status:200,json:async()=>({saved:true,revision:6, saved_revision:6,updated_at:600})};};
    assert.equal(await e.call('saveCanvas'),true);
    const stored=sent.mutations.find(change=>change.node?.id==='copied').node.images[0];
    assert.equal(stored.asset_id,'asset-copy');assert.equal(stored.url,undefined);assert.equal(stored.preview_url,undefined);
});

test('R3d: malformed refreshed media list is not proof for pruning live references',async()=>{
    const e=editor();e.ctx.canvasState.projectMediaLibrary={items:[{asset_id:'stale-cache'}]};
    e.node().images=[{asset_id:'gone'},{asset_id:'just-uploaded'}];e.edit('keep both until confirmed');
    e.ctx.fetch=async(url,options)=>{
        if(options?.method==='PATCH') return {ok:false,status:400,json:async()=>({detail:'project media not found: gone'})};
        if(url.endsWith('/media')) return {ok:true,status:200,json:async()=>({})};
        return {ok:true,status:200,json:async()=>seed()};
    };
    assert.equal(await e.call('saveCanvas'),false);
    assert.deepEqual(Array.from(e.node().images,item=>item.asset_id),['gone','just-uploaded']);
    assert.equal(e.node().text,'keep both until confirmed');
});
