import {readFileSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';
import {evaluate, fromContext, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const moduleSource = readFileSync(new URL('../../static/js/excel-import.js', import.meta.url), 'utf8');
const receipt = {node_ids:['imported'], edge_ids:['new-edge'], replayed:true, bounds:{x:1}};
const response = data => ({ok:true, json:async () => data});
const deferred = () => {
    let resolve, reject;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return {promise, resolve, reject};
};

function page(documentOverrides = {}) {
    const events = [], requests = [];
    const port = {
        getProjectId:() => ctx.canvasId,
        prepare:async project => { events.push(['prepare', project]); return true; },
        adopt:async (project, key) => { events.push(['adopt', project, key]); return 'adopted'; },
    };
    const ctx = vm.createContext({
        canvasId:'p', excelImportCanvas:port, URLSearchParams, FormData, crypto:{randomUUID},
        console:{warn(){}, error(){}},
        document:{readyState:'complete', body:{addEventListener(){}}, getElementById:() => null, ...documentOverrides},
        fetch:async (url, options) => {
            if(url === '/api/excel/import-plan') return response({tasks:[{task_id:'excel_1'}]});
            const payload = JSON.parse(options.body);
            requests.push(payload);
            return ctx.expandResponse();
        },
    });
    ctx.window = ctx;
    ctx.expandResponse = async () => response(receipt);
    const importer = vm.runInContext(moduleSource + '\nExcelImport', ctx);
    for(const method of ['showLoading', 'removeExistingUI', 'showPlanPreview', 'showError', 'showSuccess']){
        importer[method] = () => events.push([method]);
    }
    return {ctx, port, events, requests, importer,
        upload:() => importer.processExcelFile(new Blob(['fixture'])), confirm:() => importer.expandPlan()};
}

test('one confirmation survives a lost response; double click never submits twice and a new upload gets a new UUID', async () => {
    const p = page();
    await p.upload();
    const lost = deferred();
    p.ctx.expandResponse = () => lost.promise;
    const attempt = p.confirm();
    const doubleClick = p.confirm();
    await Promise.resolve();
    lost.reject(new Error('connection dropped after POST'));
    await Promise.all([attempt, doubleClick]);
    assert.equal(p.requests.length, 1, 'double click or disconnect never triggers a second POST');
    assert.match(p.requests[0].import_key, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    assert.equal(p.events.some(([what]) => what === 'showSuccess'), false);
    p.ctx.expandResponse = async () => response(receipt);
    await p.confirm();
    assert.deepEqual(p.requests[1], p.requests[0]);
    assert.deepEqual(p.events.find(([what]) => what === 'adopt'), ['adopt','p',p.requests[0].import_key]);
    await p.confirm();
    assert.equal(p.requests.length, 2, 'completed flow cannot submit again');
    await p.upload();
    await p.confirm();
    assert.equal(p.requests.length, 3);
    assert.notEqual(p.requests[2].import_key, p.requests[0].import_key);
});

test('previews belong to their original project; a pending save or reply cannot mutate the next project', async () => {
    const p = page();
    await p.upload();
    p.ctx.canvasId = 'q';
    await p.confirm();
    assert.deepEqual(p.requests, []);
    await p.upload();
    const preparation = deferred();
    p.port.prepare = () => preparation.promise;
    const saving = p.confirm();
    p.ctx.canvasId = 'r';
    preparation.resolve(true);
    await saving;
    assert.deepEqual(p.requests, []);
    await p.upload();
    p.port.prepare = async () => true;
    const reply = deferred();
    const sent = deferred();
    p.ctx.expandResponse = () => { sent.resolve(); return reply.promise; };
    const pending = p.confirm();
    await sent.promise;
    assert.equal(p.requests.length, 1);
    p.ctx.canvasId = 's';
    reply.resolve(response(receipt));
    await pending;
    assert.equal(p.events.some(([what]) => what === 'adopt' || what === 'showSuccess'), false);
});

test('save failure blocks layout; retry after a confirmed receipt adopts UI without re-POSTing and success waits for it', async () => {
    const p = page();
    await p.upload();
    p.port.prepare = async () => false;
    await p.confirm();
    assert.deepEqual(p.requests, []);
    p.port.prepare = async () => true;
    p.port.adopt = async () => false;
    await p.confirm();
    assert.equal(p.requests.length, 1);
    assert.equal(p.events.some(([what]) => what === 'showSuccess'), false);
    const merge = deferred();
    p.port.adopt = () => merge.promise;
    const retry = p.confirm();
    assert.equal(p.events.some(([what]) => what === 'showSuccess'), false);
    merge.resolve('adopted');
    await retry;
    assert.equal(p.requests.length, 1);
    assert.equal(p.events.filter(([what]) => what === 'showSuccess').length, 1);
});

test('#627 picker is scoped to its opening project and only accepts a workbook', async () => {
    const listeners = new Map();
    let clicks = 0;
    let inputMounted = false;
    const input = {style:{}, files:[], addEventListener:(kind, listener) => listeners.set(kind, listener), click:() => { clicks++; }};
    const p = page({
        body:{addEventListener(){}, appendChild(){ inputMounted = true; }},
        getElementById:id => id === 'excel-file-input' && inputMounted ? input : null,
        createElement:() => input,
    });
    p.ctx.canvasId = '';
    p.importer.triggerFileInput();
    assert.equal(clicks, 0, 'read-only views cannot open the file picker');
    p.ctx.canvasId = 'p';
    p.importer.triggerFileInput();
    assert.equal(clicks, 1);
    assert.equal(input.accept, '.xlsx,.xlsm');
    const select = async name => {
        input.files = [new File(['fixture'], name)];
        await listeners.get('change')({target:input});
    };
    p.ctx.canvasId = 'q';
    await select('plan.xlsx');
    assert.equal(p.events.length, 0, 'a stale picker must not parse a file for the next project');
    p.importer.triggerFileInput();
    await select('not-a-workbook.png');
    assert.equal(p.events.length, 0);
    p.importer.triggerFileInput();
    await select('plan.XLSM');
    assert.ok(p.events.some(([what]) => what === 'showPlanPreview'));
    assert.equal(input.value, '');
    assert.deepEqual(p.requests, [], 'picking only previews');
});

test('#627 a rollback during preparation leaves the Excel flow without write authority', async () => {
    const e = editor([{id:'old',type:'smart-prompt',text:'before'}]);
    const {ctx} = e;
    const preparation = deferred();
    let saves = 0;
    ctx.saveProjectCanvasUntilSettled = () => { saves++; return preparation.promise; };
    const pending = ctx.prepareExcelImport(ctx.canvasId);
    assert.equal(saves, 1);
    evaluate(ctx, 'canvas.versionRestoreRequiresReload = true');
    preparation.resolve(true);
    assert.equal(await pending, false);
    assert.equal(await ctx.prepareExcelImport(ctx.canvasId), false);
    assert.equal(saves, 1, 'a rollback must block before the save starts');
});

test('receipt adoption uses the real canonical merge, and undo/redo is confined to receipt identities', async () => {
    const e = editor([{id:'old',type:'smart-prompt',text:'before',x:1,y:2}]);
    const {ctx} = e;
    loadModules(ctx, ['canvas-agent-tui.js']);
    const id = ctx.canvasId;
    Object.assign(ctx, {
        smartGenerationNodeRevisions:new Map(), conversationCanvasLastAcceptedRevision:0, smartHistoryModal:null,
        dragState:null, selectionState:null, excelImportUndoKeys:new Set(), fitBoundsViewport(){},
        resumeSmartPendingTasks(){}, resumeSmartPersistencePendingTasks(){}, resumeSmartPendingActionResumes(){},
    });
    const remote = fromContext(evaluate(ctx, 'canvas'));
    remote.revision = 2;
    remote.nodes.push({id:'unrelated',type:'smart-prompt',text:'other tab',x:1,y:2});
    remote.nodes.push({id:'imported',type:'smart-prompt',text:'sheet',x:1,y:2});
    remote.connections.push({id:'old-edge',from:'old',to:'unrelated'}, {id:'new-edge',from:'unrelated',to:'imported'});
    ctx.fetch = async () => response({canvas:remote});
    assert.equal(await ctx.mergeReloadCanvasNow(id), true, 'broadcast may merge before the receipt arrives');
    e.node().text = 'unsaved local edit';
    e.node().x = 123;
    ctx.scheduleSave();
    assert.equal(await ctx.adoptExcelImport(id, 'key', receipt), 'adopted');
    const deltas = fromContext(evaluate(ctx, 'undoStack.map(entry => entry.actionDelta)'));
    assert.deepEqual(deltas.map(delta => delta.changes.map(change => change.path)), [
        [['nodes',{id:'imported'}], ['connections',{id:'new-edge'}]],
    ]);
    await ctx.performUndo();
    assert.equal(e.node('imported'), undefined);
    assert.equal(e.node().text, 'unsaved local edit');
    assert.equal(e.node().x, 123);
    assert.equal(e.node('unrelated').text, 'other tab');
    assert.deepEqual(fromContext(evaluate(ctx, 'canvas.connections.map(edge => edge.id)')), ['old-edge']);
    assert.equal(ctx.smartCanvasPendingState().server.nodes.some(node => node.id === 'imported'), true, 'undo is pending against the server baseline');
    assert.equal(await ctx.adoptExcelImport(id, 'key', receipt), 'already-adopted');
    assert.equal(e.node('imported'), undefined, 'replay does not reinstate an undone import');
    assert.equal(evaluate(ctx, 'undoStack.length'), 0);
    await ctx.performRedo();
    assert.equal(e.node('imported').text, 'sheet');
    assert.deepEqual(fromContext(evaluate(ctx, 'canvas.connections.map(edge => edge.id)')), ['old-edge', 'new-edge']);
});
