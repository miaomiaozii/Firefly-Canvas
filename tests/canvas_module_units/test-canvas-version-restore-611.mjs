import assert from 'node:assert/strict';
import test from 'node:test';
import {globalFunction, evaluate, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

test('rollback label uses only the current exact project receipt, not a canvas revision', () => {
    const {ctx,harness} = editor([{id:'prompt', type:'smart-prompt', text:'draft'}]);
    ctx.stopCanvasRestoreGestures = () => {};
    ctx.closeSmartSettings = () => {};
    ctx.clearSmartExternalDropHighlight = () => {};
    const getElementById = ctx.document.getElementById.bind(ctx.document);
    ctx.document.getElementById = id => ctx.document.body.children.find(el => el.id === id) || getElementById(id);
    evaluate(ctx, 'canvas.revision = 10');
    const receive = globalFunction(ctx,'handleCanvasUpdatedMessage');
    const notice = () => ctx.document.body.children.find(el => el.id === 'canvasVersionRestoreNotice').children[0].textContent;
    const packet = {type:'canvas_updated', source:'version_restore', canvas_id:'unit-392', version_restore_revision:12};
    receive({...packet, canvas_id:'other', restored_version_id:6}, {localRestoreReceipt:true});
    assert.equal(evaluate(ctx,'Boolean(canvas.versionRestoreRequiresReload)'),false);
    receive({...packet, restored_version_id:99});
    assert.equal(notice(),'smart.versionRestoreNotice');
    receive({...packet, version_restore_revision:11, restored_version_id:6}, {localRestoreReceipt:true});
    assert.equal(notice(),'smart.versionRestoreNotice');
    receive({...packet, restored_version_id:7}, {localRestoreReceipt:true});
    assert.match(notice(),/smart.versionRestoreNamedNotice/);
    assert.equal(evaluate(ctx,'canvas.versionRestoreReceipt.versionId'),7);
    receive({...packet, version_restore_revision:13});
    receive({...packet, restored_version_id:7}, {localRestoreReceipt:true});
    assert.equal(notice(),'smart.versionRestoreNotice');
    assert.equal(evaluate(ctx,'Object.keys(canvas).some(k => k.startsWith("versionRestore"))'),false);
});

test('a stale restored document cannot persist even a previously captured undo stack', async () => {
    const {ctx,harness} = editor([{id:'prompt', type:'smart-prompt', text:'draft'}]);
    evaluate(ctx, 'undoStack.push({marker:true}); canvas.versionRestoreRequiresReload = true');
    let writes = 0;
    ctx.fetch = async () => { writes++; return {ok:true}; };
    await globalFunction(ctx,'persistUndoStackNow')('unit-392');
    assert.equal(writes,0);
});

test('restore lock blocks mutation input while leaving canvas navigation and native reload available', () => {
    const {ctx} = editor([{id:'prompt', type:'smart-prompt', text:'draft'}]);
    ctx.shell = {};
    const lock = globalFunction(ctx,'blockRestoredCanvasInput');
    const seen = (type, {target={}, key='', ctrlKey=false}={}) => {
        const calls = [];
        lock({type, target, key, ctrlKey, stopImmediatePropagation:()=>calls.push('stop'), preventDefault:()=>calls.push('prevent')});
        return calls;
    };
    assert.deepEqual(seen('mousedown'),[]);
    evaluate(ctx,'canvas.versionRestoreRequiresReload = true');
    for(const type of ['mousedown','click','beforeinput','drop','paste','change','submit']) assert.deepEqual(seen(type),['stop','prevent'],type);
    assert.deepEqual(seen('keydown',{key:'Delete'}),['stop','prevent']);
    assert.deepEqual(seen('keydown',{key:'z', ctrlKey:true}),['stop','prevent']);
    assert.deepEqual(seen('keydown',{key:'r', ctrlKey:true}),['stop']);
    assert.deepEqual(seen('keydown',{key:'F5'}),['stop']);
    assert.deepEqual(seen('mousedown',{target:ctx.shell}),[]);
    assert.deepEqual(seen('click',{target:{closest:selector=>selector==='#canvasVersionRestoreNotice'}}),[]);
});

test('the locked document can export its local draft through the permitted banner', () => {
    const {ctx,harness} = editor([{id:'prompt', type:'smart-prompt', text:'draft'}]);
    const banner = harness.makeElement('div');
    banner.id = 'canvasVersionRestoreNotice';
    const nativeGet = ctx.document.getElementById.bind(ctx.document);
    ctx.document.getElementById = id => id === banner.id ? banner : nativeGet(id);
    ctx.Blob = Blob;
    ctx.canvasForStorage = () => ({title:'draft', nodes:[]});
    let exported;
    ctx.canvasSaveBlobAsFile = (...args) => { exported = args; };
    evaluate(ctx,'canvas.versionRestoreRequiresReload = true');
    globalFunction(ctx,'exportCanvasProjectSnapshot')();
    assert.equal(exported[0].type,'application/json');
    assert.equal(exported[1],'draft.json');
    assert.equal(exported[3],banner);
});

test('a restored canvas cannot dispatch Agent commands or consume an unsent draft', async () => {
    const {ctx,harness} = editor([{id:'agent', type:'smart-agent'}]);
    loadModules(ctx,['canvas-agent-tui.js']);
    ctx.WebSocket = {OPEN:1};
    const state = globalFunction(ctx,'getAgentTuiState')('agent');
    const input = harness.makeElement('textarea');
    input.value = 'keep me';
    state.draft = 'keep me';
    const calls = [];
    ctx.fetch = async (...args) => { calls.push(args); throw new Error('locked canvas used REST'); };
    evaluate(ctx,'canvas.versionRestoreRequiresReload = true');
    globalFunction(ctx,'agentTuiSendInput')(input,'agent','unit-392','prompt');
    globalFunction(ctx,'sendAgentCommand')('agent','unit-392','abort',{});
    await globalFunction(ctx,'handleAgentAttachments')('agent','unit-392',[{name:'draft.txt'}]);
    state.socket = {readyState:ctx.WebSocket.OPEN, send:(...args)=>calls.push(args)};
    globalFunction(ctx,'sendAgentPrompt')('agent','unit-392','do not send');
    globalFunction(ctx,'sendAgentVerifiedDecision')('agent','unit-392',state,{confirm_id:'approve'},true);
    assert.deepEqual(calls,[]);
    assert.equal(input.value,'keep me');
    assert.equal(state.draft,'keep me');
});
