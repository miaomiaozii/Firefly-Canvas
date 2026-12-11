// #738: the metadata-only canvas PATCH ACK cannot attest Store-generated output identities.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {mkdtempSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import test from 'node:test';
import {evaluate, fromContext, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const repo = fileURLToPath(new URL('../../', import.meta.url));
const bridge = String.raw`
import io
import json
from pathlib import Path
import sys

from PIL import Image
from firefly_projects import ProjectStore, RevisionConflict

root = Path(sys.argv[1]) / 'projects'
store = ProjectStore(root, snapshot_delay=0)

def dispatch(action, pid, body):
    def read():
        return store.open_project(pid)['canvas']

    if action == 'seed':
        pid = store.create_project('ACK identity fixture')['id']
        assets = []
        for index, color in enumerate(('red', 'blue')):
            png = io.BytesIO()
            Image.new('RGB', (8, 8), color).save(png, format='PNG')
            media = store.import_media(pid, png.getvalue(), f'fixture-{index}.png', 'image/png', {'type': 'upload'})
            assets.append(media['asset_id'])
        store.apply_mutations(pid, [{'op': 'upsert_node', 'node': {
            'id': 'result', 'type': 'smart-image', 'images': [], 'pending': 1,
        }}], base_revision=read()['revision'])
        store.flush(pid)
        return {'canvas': read(), 'assets': assets}
    if action == 'patch':
        try:
            receipt = store.apply_mutations(pid, body['mutations'], base_revision=body['base_revision'],
                                            force_empty=bool(body['force_empty']))
        except RevisionConflict as exc:
            return {'status': 409, 'body': {'detail': {'message': str(exc), 'canvas': exc.canvas}}}
        store.flush(pid)
        # Observe the write before open_project/save_status can independently normalize it.
        written = json.loads((root / pid / 'canvas.json').read_text(encoding='utf-8'))
        status = store.save_status(pid)
        receipt.update({key: status[key] for key in ('saved', 'saved_revision', 'save_state')})
        return {'status': 200, 'body': receipt, 'written': written}
    if action == 'remote-title':
        store.apply_mutations(pid, [{'op': 'set_canvas_meta', 'title': body['title']}], base_revision=read()['revision'])
        store.flush(pid)
        return read()
    if action == 'get':
        if body.get('reopen'):
            # Final-state checks must exercise the persisted canvas and history.
            reader = ProjectStore(root, snapshot_delay=0)
            return {'canvas': reader.open_project(pid)['canvas']}
        return {'canvas': read()}
    raise ValueError(action)

for line in sys.stdin.buffer:
    request = json.loads(line)
    result = dispatch(request['action'], request['project_id'], request['body'])
    print(json.dumps(result), flush=True)
`;

async function projectStore(t){
    const temp = mkdtempSync(join(tmpdir(), 'firefly-ack-738-'));
    const child = spawn('python', ['-B', '-c', bridge, temp], {cwd:repo});
    const lines = createInterface({input:child.stdout, crlfDelay:Infinity});
    let pending;
    let failure;
    let stderr = '';
    function fail(error){
        failure ??= error;
        pending?.reject(failure);
    }
    child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
    child.on('error', fail);
    child.stdin.on('error', fail);
    lines.on('error', fail);
    lines.on('line', line => pending?.resolve(line));
    const closed = new Promise(resolve => child.once('close', (code, signal) => {
        fail(new Error(`ProjectStore bridge exited (${code ?? signal}): ${stderr}`));
        resolve();
    }));
    t.after(async () => {
        child.kill();
        await closed;
        rmSync(temp, {force:true, recursive:true});
    });

    async function call(action, payload={}, projectId=''){
        if(failure) throw failure;
        assert.equal(pending, undefined, 'ProjectStore bridge expects one outstanding operation');
        let timer;
        try {
            const line = await new Promise((resolve, reject) => {
                pending = {resolve, reject};
                timer = setTimeout(() => {
                    fail(new Error(`ProjectStore bridge timed out during ${action}: ${stderr}`));
                    child.kill();
                }, 15000);
                child.stdin.write(`${JSON.stringify({action, project_id:projectId, body:payload})}\n`);
            });
            return JSON.parse(line);
        } finally {
            clearTimeout(timer);
            pending = undefined;
        }
    }
    const {canvas, assets} = await call('seed');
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

test('#738: canonical output IDs from PATCH must survive a later canvas-only delete and real CAS retry', async t => {
    const store = await projectStore(t);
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
    t.diagnostic(`PATCH status/base: ${patches.map(request => `${request.status}/${request.payload.base_revision}`).join(', ')}; `
        + `ACK revision/disk: ${first.body.revision}/${first.body.saved_revision}; full GETs before delete: ${getsBeforeDelete}; `
        + `node images after retry: ${resultImages(final).length}`);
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
});
