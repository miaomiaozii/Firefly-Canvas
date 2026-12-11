// #738: the metadata-only canvas PATCH ACK cannot attest Store-generated output identities.
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {mkdtempSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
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
action, pid = sys.argv[2:4]
body = json.load(sys.stdin)
store = ProjectStore(root, snapshot_delay=0)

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
    result = {'canvas': read(), 'assets': assets}
elif action == 'patch':
    try:
        receipt = store.apply_mutations(pid, body['mutations'], base_revision=body['base_revision'],
                                        force_empty=bool(body['force_empty']))
    except RevisionConflict as exc:
        result = {'status': 409, 'body': {'detail': {'message': str(exc), 'canvas': exc.canvas}}}
    else:
        store.flush(pid)
        # Observe the write before open_project/save_status can independently normalize it.
        written = json.loads((root / pid / 'canvas.json').read_text(encoding='utf-8'))
        status = store.save_status(pid)
        receipt.update({key: status[key] for key in ('saved', 'saved_revision', 'save_state')})
        result = {'status': 200, 'body': receipt, 'written': written}
elif action == 'remote-title':
    store.apply_mutations(pid, [{'op': 'set_canvas_meta', 'title': body['title']}], base_revision=read()['revision'])
    store.flush(pid)
    result = read()
elif action == 'get':
    result = {'canvas': read()}
else:
    raise ValueError(action)
print(json.dumps(result))
`;

function projectStore(t){
    const temp = mkdtempSync(join(tmpdir(), 'firefly-ack-738-'));
    t.after(() => rmSync(temp, {force:true, recursive:true}));
    function call(action, payload={}, projectId=''){
        const result = spawnSync('python', ['-B', '-c', bridge, temp, action, projectId], {
            cwd:repo, input:JSON.stringify(payload), encoding:'utf8', timeout:15000,
        });
        assert.ifError(result.error);
        assert.equal(result.status, 0, result.stderr);
        return JSON.parse(result.stdout);
    }
    const {canvas, assets} = call('seed');
    const projectId = canvas.project_id;
    const requests = [];
    const unexpected = [];
    return {canvas, assets, requests, unexpected,
        remoteTitle:title => call('remote-title', {title}, projectId),
        read:() => call('get', {}, projectId).canvas,
        fetch:async (url, init={}) => {
            const method = init.method || 'GET';
            const payload = init.body && JSON.parse(init.body);
            let response;
            if(method === 'PATCH' && url === `/api/project-library/${projectId}/canvas`){
                response = call('patch', payload, projectId);
            } else if(method === 'GET' && url === `/api/canvases/${projectId}`){
                response = {status:200, body:call('get', {}, projectId)};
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
    }
    assert.fail('ACK-side timers did not settle');
}

test('#738: canonical output IDs from PATCH must survive a later canvas-only delete and real CAS retry', async t => {
    const store = projectStore(t);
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
    const remote = store.remoteTitle('Independent title edit');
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
    const beforeWrite = store.requests.slice(0, store.requests.indexOf(last));
    if(writes.length){
        assert.deepEqual(writes.map(request => request.status), [409]);
        assert.ok(writes[0].payload.base_revision < remote.revision);
        assert.equal(writes[0].body.detail.canvas.revision, remote.revision);
    } else {
        assert.ok(beforeWrite.some(request => request.method === 'GET' && request.body.canvas.revision === remote.revision),
            'bypassing the 409 requires observing the peer edit in a full GET');
    }
    assert.deepEqual(store.unexpected, []);
    assert.deepEqual(harness.toasts, [], 'distinct output occurrences are not a user conflict');
    const final = store.read();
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
