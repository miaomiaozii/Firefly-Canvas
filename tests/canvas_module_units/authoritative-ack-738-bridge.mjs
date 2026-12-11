// #738: the metadata-only canvas PATCH ACK cannot attest Store-generated output identities.
import assert from 'node:assert/strict';
import {createInterface} from 'node:readline';
import {evaluate, fromContext, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

function projectStore({canvas, assets}, call){
    const projectId = canvas.project_id;
    const requests = [];
    const unexpected = [];
    return {canvas, assets, requests, unexpected,
        remoteTitle:title => call('remote-title', {title}, projectId),
        readPersisted:async () => (await call('get', {reopen:true}, projectId)).canvas,
        fetch:async (url, init={}) => {
            const method = init.method || 'GET';
            const payload = init.body && JSON.parse(init.body);
            let response;
            if(method === 'PATCH' && url === `/api/project-library/${projectId}/canvas`){
                response = await call('patch', payload, projectId);
            } else if(method === 'GET' && url === `/api/canvases/${projectId}`){
                response = {status:200, body:await call('get', {}, projectId)};
            } else {
                unexpected.push(`${method} ${url}`);
                throw new Error(`Unexpected request: ${method} ${url}`);
            }
            requests.push({method, payload, ...response});
            return {status:response.status, ok:response.status === 200, json:async () => response.body};
        },
    };
}

function resultImages(canvas){
    return canvas.nodes.find(node => node.id === 'result').images;
}
const assetsOf = images => images.map(image => image.asset_id);
const idsOf = images => images.map(image => image.output_id);

function openEditor(store){
    const e = editor(store.canvas.nodes);
    const {ctx} = e;
    const deletionPrompts = [];
    loadModules(ctx, ['i18n-core.js']);
    Object.assign(ctx, {
        canvasId:store.canvas.id, sourceProjectId:store.canvas.project_id, smartClientId:'ack-738',
        dragState:null, selectionState:null, canvasSyncTimer:null, smartEdgeReveal:null,
        smartNodeRunTokens:new Map(), smartGenerationNodeRevisions:new Map(), generationCompleteSoundAt:0,
        fetch:store.fetch, setSmartTitleText(){}, savePromptDraftForCurrent(){},
        resumeSmartPendingTasks(){}, resumeSmartPersistencePendingTasks(){}, resumeSmartPendingActionResumes(){},
        confirmCanvasImageDeleteScope:async () => { deletionPrompts.push('canvas'); return 'canvas'; },
    });
    evaluate(ctx, `canvas=${JSON.stringify(store.canvas)}; canvasState.nodes=canvas.nodes;`);
    ctx.advanceSmartCanvasShadow(evaluate(ctx, 'canvas'));
    return {...e, deletionPrompts};
}

async function runAckTimers({ctx, harness}){
    // Let the save's own refresh run, without triggering a second user save or a broadcast.
    for(let i = 0; i < 8; i++){
        await new Promise(resolve => setImmediate(resolve));
        const due = harness.timers.filter(timer => !timer.cancelled && !timer.fired && timer.id !== ctx.debouncedSaveTimer);
        if(!due.length) return;
        for(const timer of due){
            timer.fired = true;
            timer.fn(...timer.args);
        }
        // The timer starts the authority read without awaiting the asynchronous Store response.
        await ctx.smartCanvasPendingState().authorityRead;
    }
    assert.fail('ACK-side timers did not settle');
}

async function verifyAuthoritativeAck(initial, call){
    const store = projectStore(initial, call);
    const e = openEditor(store);
    const {ctx, harness} = e;
    const urls = store.assets.map(ctx.projectMediaUrl);
    // Same result/history handlers as synchronous generation; input is already stored media.
    ctx.finalizePendingNode(e.node('result'), urls, {});
    ctx.addSmartGenerationHistory({run:{nodeId:'result', kind:'image'}, outputs:urls});
    assert.equal(await ctx.saveCanvas(), true, JSON.stringify(harness.toasts));
    const first = store.requests.find(request => request.method === 'PATCH');
    assert.equal(first.status, 200);
    assert.equal(first.payload.base_revision, store.canvas.revision);
    assert.equal(first.body.saved_revision, first.body.revision);
    assert.ok(!('nodes' in first.body) && !('canvas' in first.body), 'metadata-only ACK');
    const submitted = first.payload.mutations.find(mutation => mutation.op === 'upsert_node' && mutation.node.id === 'result');
    assert.deepEqual(assetsOf(submitted.node.images), store.assets);
    assert.deepEqual(idsOf(submitted.node.images), [undefined, undefined]);
    assert.equal(first.written.revision, first.body.revision);
    assert.deepEqual(assetsOf(resultImages(first.written)), store.assets);
    const ids = idsOf(resultImages(first.written));
    assert.ok(ids.every(Boolean) && new Set(ids).size === 2, 'same PATCH assigns distinct canonical occurrence IDs');
    const state = ctx.smartCanvasPendingState();
    assert.equal(state.journal.hasPending(), false, 'accepted client checkpoint is settled');
    assert.equal(state.disk.savedRevision, first.body.revision);

    await runAckTimers(e);
    const canonicalRead = store.requests.find(request => request.method === 'GET');
    const firstAnchor = fromContext(state.server);
    const firstBaseline = fromContext(evaluate(ctx, 'JSON.parse(persistedCoreSnapshot.nodes.result)'));
    const getsBeforeDelete = store.requests.filter(request => request.method === 'GET').length;
    const remote = await store.remoteTitle('Independent title edit');
    assert.equal(remote.revision, first.body.revision + 1);
    assert.deepEqual(idsOf(resultImages(remote)), ids);
    assert.deepEqual(idsOf(remote.history[0].outputs), ids);

    await ctx.deleteImage('result', 0);
    assert.deepEqual(e.deletionPrompts, ['canvas']);
    assert.deepEqual(assetsOf(fromContext(e.node('result').images)), [store.assets[1]], 'canvas-only delete is immediate');
    assert.equal(await ctx.saveCanvas(), true, JSON.stringify(harness.toasts));
    const patches = store.requests.filter(request => request.method === 'PATCH');
    const last = patches.at(-1);
    assert.notEqual(last, first, 'the second save needs a write');
    assert.equal(last.status, 200);
    assert.equal(last.payload.base_revision, remote.revision);
    const writes = patches.slice(1, -1);
    assert.deepEqual(writes.map(request => request.status), [409]);
    assert.ok(writes[0].payload.base_revision < remote.revision);
    assert.equal(writes[0].body.detail.canvas.revision, remote.revision);
    assert.deepEqual(store.unexpected, []);
    assert.deepEqual(harness.toasts, [], 'distinct output occurrences are not a user conflict');
    const final = await store.readPersisted();
    assert.equal(final.title, remote.title);
    assert.equal(final.history.length, 1, 'save does not duplicate the generation record');
    assert.deepEqual(idsOf(final.history[0].outputs), ids, 'canvas-only delete leaves the original history intact');
    assert.deepEqual(assetsOf(resultImages(final)), [store.assets[1]],
        `real CAS retry must not resurrect the deleted occurrence (full GETs before delete: ${getsBeforeDelete})`);
    assert.deepEqual(idsOf(resultImages(final)), [ids[1]], 'surviving image keeps its canonical identity');
    assert.deepEqual(assetsOf(fromContext(e.node('result').images)), [store.assets[1]], 'view agrees with Store');
    assert.ok(canonicalRead, 'metadata ACK is followed by an existing full GET before the next operation');
    assert.equal(canonicalRead.body.canvas.revision, first.body.revision);
    assert.deepEqual(idsOf(resultImages(canonicalRead.body.canvas)), ids);
    assert.equal(firstAnchor.revision, canonicalRead.body.canvas.revision);
    assert.deepEqual(idsOf(resultImages(firstAnchor)), ids, 'full GET, not the metadata ACK, advances the anchor');
    assert.deepEqual(idsOf(firstBaseline.images), ids, 'baseline and authoritative shadow agree');
    return `PATCH status/base: ${patches.map(request => `${request.status}/${request.payload.base_revision}`).join(', ')}; `
        + `ACK revision/disk: ${first.body.revision}/${first.body.saved_revision}; full GETs before delete: ${getsBeforeDelete}; `
        + `node images after retry: ${resultImages(final).length}`;
}

// Run via CanvasModuleUnitsTests::test_units_authoritative_ack_738, which owns the Store.
const input = createInterface({input:process.stdin, crlfDelay:Infinity});
const replies = input[Symbol.asyncIterator]();
const send = message => process.stdout.write(`${JSON.stringify(message)}\n`);
async function receive(action){
    const reply = await replies.next();
    assert.ok(!reply.done, `ProjectStore bridge closed during ${action}`);
    return JSON.parse(reply.value);
}

let pending = false;
async function call(action, payload={}, projectId=''){
    assert.ok(!pending, 'ProjectStore bridge expects one outstanding operation');
    pending = true;
    try {
        send({action, project_id:projectId, body:payload});
        return await receive(action);
    } finally {
        pending = false;
    }
}

try {
    const diagnostic = await verifyAuthoritativeAck(await receive('seed'), call);
    send({done:true, diagnostic});
} finally {
    input.close();
}
