import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { createCanvasContext, evaluate, globalFunction, loadModules } from './harness.mjs';
import { editor } from './smart-human-handlers-harness-392.mjs';

const require = createRequire(import.meta.url);
const mutations = require('../../static/js/project-canvas-mutations.js');
const plain = value => JSON.parse(JSON.stringify(value));
const tombstoneFields = ['deletedOutputTombstones', 'deletedInputTombstones'];

function collectionFixture(field, before, localItems, remoteItems) {
    const node = { id:'node-588', type:'smart-image', title:'Synthetic subject', [field]:before };
    const base = { revision:1, nodes:[node], connections:[] };
    const local = { ...base, nodes:[{ ...node, [field]:localItems }] };
    const remote = { ...base, revision:2, nodes:[{ ...node, [field]:remoteItems }] };
    return { base, local, remote, rebase: () => mutations.rebaseProjectCanvasResponse(remote, mutations.snapshotFromCanvas(base), local) };
}

function expectThreeWay(field, before, local, remote, expected) {
    const fixture = collectionFixture(field, before, local, remote);
    const original = plain({ base:fixture.base, local:fixture.local, remote:fixture.remote });
    const result = fixture.rebase();
    assert.deepEqual(result.canvas.nodes[0][field], expected);
    assert.equal(result.mutations.length, 1);
    assert.deepEqual(result.mutations[0].node[field], expected);
    assert.deepEqual(JSON.parse(result.baseline.nodes['node-588'])[field], remote, 'the server anchor stays remote');
    assert.deepEqual({ base:fixture.base, local:fixture.local, remote:fixture.remote }, original);
}

test('#720: a Store pending task receipt survives rebasing a progress-only image update', () => {
    const task = { taskId:'project_img_r4', kind:'image', count:1 };
    const node = { id:'recover', type:'image', pendingTasks:[task], images:[] };
    const baseline = mutations.snapshotFromCanvas({ nodes:[node], connections:[] });
    const progress = { phase:'retrieving', phase_index:3, phase_count:6 };
    const local = { ...node, pendingTasks:[{ ...task, progress }] };
    const receipt = { history_id:'h', slots:{ '0':{ task_id:'ff-x', soon_native:true } } };
    const remote = { ...node, pendingTasks:[{ ...task, provider_task:receipt }] };
    const result = mutations.rebaseProjectCanvasMutations({ nodes:[remote], connections:[] }, baseline,
        [{ op:'upsert_node', node:local }]);
    assert.deepEqual(result.canvas.nodes[0].pendingTasks, [{ ...task, provider_task:receipt }]);
    assert.deepEqual(result.mutations, []);
});

test('#588: distinct failed generation tasks survive rebase; one task combines non-conflicting fields', () => {
    const prior = { taskId:'prior', error:'old', at:1 };
    const left = { taskId:'left', error:'A', at:2 };
    const right = { taskId:'right', error:'B', at:3 };
    expectThreeWay('failedGenerationTasks', [prior], [{ ...prior, retryable:true }, left],
        [{ ...prior, error:'updated' }, right], [{ ...prior, error:'updated', retryable:true }, right, left]);
});

for(const field of tombstoneFields){
    test(`#588: ${field} keeps repeated-asset records with distinct deletion IDs`, () => {
        const prior = { deletion_id:'prior', deleted_output_id:'shared-output', deleted_asset_id:'shared' };
        const left = { deletion_id:'left', deleted_output_id:'shared-output', deleted_asset_id:'shared' };
        const right = { deletion_id:'right', deleted_output_id:'shared-output', deleted_asset_id:'shared' };
        expectThreeWay(field, [prior], [{ ...prior, label:'local' }, left], [prior, right],
            [{ ...prior, label:'local' }, right, left]);
    });

    test(`#588: ${field} falls back to deleted output identity, not asset`, () => {
        const left = { deleted_output_id:'left', deleted_asset_id:'shared', label:'A' };
        const right = { deleted_output_id:'right', deleted_asset_id:'shared', label:'B' };
        expectThreeWay(field, [], [left], [right], [right, left]);
    });

    test(`#588: ${field} does not conflate equally spelled IDs from different identity types`, () => {
        const left = { deletion_id:'same', deleted_asset_id:'shared' };
        const right = { deleted_output_id:'same', deleted_asset_id:'shared' };
        expectThreeWay(field,[],[left],[right],[right,left]);
    });

    test(`#588: ${field} can restore an unambiguous legacy tombstone without losing another`, () => {
        const prior = { deleted_asset_id:'a' };
        const left = { deleted_asset_id:'b' };
        const right = { deleted_asset_id:'c' };
        expectThreeWay(field, [prior], [left], [prior, right], [right, left]);
    });

    test(`#588: ${field} restores the last deleted item when storage omits the field`, () => {
        const prior = { deleted_asset_id:'a' };
        const added = { deleted_asset_id:'b' };
        const {base,local,remote} = collectionFixture(field,[prior],[],[prior,added]);
        delete local.nodes[0][field];
        const rebased = mutations.rebaseProjectCanvasResponse(remote,mutations.snapshotFromCanvas(base),local);
        assert.deepEqual(rebased.canvas.nodes[0][field],[added]);

        const other = collectionFixture(field,[prior],[prior,added],[]);
        delete other.remote.nodes[0][field];
        const inverse = other.rebase();
        assert.deepEqual(inverse.canvas.nodes[0][field],[added]);
    });

    test(`#588: ${field} refuses legacy asset ambiguity in any one of the three versions`, () => {
        const legacy = { deleted_asset_id:'repeated' };
        const second = { ...legacy, label:'duplicate' };
        const modern = { ...legacy, deletion_id:'new-occurrence' };
        const other = { deleted_asset_id:'other' };
        const variants = [
            [[legacy,second], [legacy], [legacy,second,other]],
            [[legacy], [legacy,second], [legacy,other]],
            [[legacy], [legacy,other], [legacy,modern]],
            [[], [{ id:'generic identity' }], [other]],
            [[], [{ deletion_id:'same' }, { deletion_id:'same' }], [other]],
        ];
        for(const [before, local, remote] of variants){
            assert.throws(collectionFixture(field,before,local,remote).rebase, {name:'CanvasCollectionConflict'});
        }
    });
}

test('#588: task rows with missing/duplicate task identity and unknown arrays still conflict', () => {
    for(const [field, local, remote] of [
        ['failedGenerationTasks', [{ id:'not a task ID' }], [{ taskId:'right' }]],
        ['failedGenerationTasks', [{ taskId:'same' }, { taskId:'same', at:1 }], [{ taskId:'right' }]],
        ['failedGenerationTasks', null, [{ taskId:'right' }]],
        ['unknownCollection', [{ taskId:'left' }], [{ taskId:'right' }]],
    ]){
        assert.throws(collectionFixture(field,[],local,remote).rebase, {name:'CanvasCollectionConflict'});
    }
});

test('#588: concurrent submissions use the exact idempotency key', () => {
    const left = {idempotencyKey:' key ', requestPayload:{prompt:'A'}};
    const right = {idempotencyKey:'key', requestPayload:{prompt:'B'}};
    expectThreeWay('generationSubmissions', [], [left], [right], [right,left]);
});

test('#588: omitted submission field retires the old marker in the 409 retry', async () => {
    const old = {idempotencyKey:'K1'};
    const pending = {idempotencyKey:'K2'};
    const {base,local,remote} = collectionFixture('generationSubmissions',[old],[old,pending],[]);
    delete remote.nodes[0].generationSubmissions;
    const baseline = mutations.snapshotFromCanvas(base);
    const requests = [];
    const saved = await mutations.flushProjectCanvasMutations({canvas:local, baseline,
        mutations:mutations.mutationsFromCanvas(local,baseline).mutations,
        send(revision, patch){
            requests.push([revision, patch[0].node.generationSubmissions]);
            return revision === 1 ? {status:409, canvas:remote} : {status:200, revision:3};
        },
    });
    assert.deepEqual(requests, [[1,[old,pending]], [2,[pending]]]);
    assert.equal(saved.saved, true);
    assert.deepEqual(saved.canvas.nodes[0].generationSubmissions, [pending]);
});

test('#588: missing, blank, numeric and duplicate submission keys stay ambiguous', () => {
    const left = {idempotencyKey:'left'};
    const right = {idempotencyKey:'right'};
    for(const invalid of [[{id:'fallback'}],[{idempotencyKey:' \t'}],[{idempotencyKey:7}],[left,{...left,note:'duplicate'}]]){
        for(const [before, local, remote] of [[[],invalid,[right]], [[],[right],invalid],
            [invalid,[left],[right]]]){
            assert.throws(collectionFixture('generationSubmissions',before,local,remote).rebase, {
                name:'CanvasCollectionConflict', nodeId:'node-588', field:'generationSubmissions',
            });
        }
    }
});

test('#588: the actual save surface names unresolved duplicate submission keys', () => {
    const marker = {idempotencyKey:'duplicate'};
    const field = 'generationSubmissions';
    const {base,local,remote} = collectionFixture(field,[],[marker,{...marker,note:'duplicate'}],[{idempotencyKey:'remote'}]);
    const {ctx,harness} = editor(base.nodes);
    ctx.window.StudioI18n = {t:key => ({
        'smart.nodeCollectionConflict':'{node}: {field} needs review',
        'smart.conflictGenerationSubmissions':'generation submission records',
    })[key] || key};
    ctx.smartCanvasPendingState().journal.record(base,local);
    ctx.latest = remote;
    evaluate(ctx,'canvas = {...canvas, ...latest}; canvasState.nodes = canvas.nodes');
    const replayed = ctx.replaySmartCanvasPending();
    assert.deepEqual(plain(replayed.conflicts[0].path), ['nodes',{id:'node-588'},field]);
    assert.equal(ctx.smartCanvasPendingState().journal.hasPending(), true);
    assert.deepEqual(harness.toasts, ['Synthetic subject: generation submission records needs review']);
});

test('#717: replay preserves the saved mask binding without leaving the canvas dirty', () => {
    const {ctx} = editor([
        {id:'mask-card', type:'smart-image', images:[{asset_id:'mask-asset', kind:'image'}]},
        {id:'local', type:'local-edit'},
    ]);
    const binding = {id:'mask-edge', from:'mask-card', to:'local', kind:'input', role:'mask', asset_id:'mask-asset'};
    ctx.binding = binding;
    evaluate(ctx, 'canvas.connections = [binding]; refreshPersistedDurableSnapshot(canvas)');
    assert.equal(ctx.hasDurableCanvasChanges(), false);
    const {conflicts} = ctx.replaySmartCanvasPending();
    assert.equal(conflicts.length, 0);
    assert.equal(ctx.hasDurableCanvasChanges(), false, 'a saved binding is not a dirty media item');
    assert.deepEqual(plain(ctx.canvasForStorage().connections), [binding]);
    assert.match(evaluate(ctx, 'canvas.nodes[0].images[0].url'), /\/media\/mask-asset$/);
});

test('#588: a real mutation-client 409 retry retains both failed task entries', async () => {
    const left = { taskId:'left', error:'A' };
    const right = { taskId:'right', error:'B' };
    const { base, local, remote } = collectionFixture('failedGenerationTasks',[],[left],[right]);
    const baseline = mutations.snapshotFromCanvas(base);
    const requests = [];
    const saved = await mutations.flushProjectCanvasMutations({ canvas:local, baseline,
        mutations:mutations.mutationsFromCanvas(local,baseline).mutations,
        send(revision, patch){
            requests.push([revision, patch[0].node.failedGenerationTasks]);
            return revision === 1 ? { status:409, canvas:remote } : { status:200, revision:3 };
        },
    });
    assert.deepEqual(requests, [[1,[left]], [2,[right,left]]]);
    assert.equal(saved.saved,true);
    assert.equal(saved.canvas.revision,3);
    assert.deepEqual(saved.canvas.nodes[0].failedGenerationTasks,[right,left]);
});

test('#588: journal retains the exact node and field path for unresolved legacy tombstones', () => {
    const {ctx} = createCanvasContext();
    loadModules(ctx,['canvas-node-types.js','canvas-core.js']);
    const field = 'deletedInputTombstones';
    const prior = { deleted_asset_id:'repeated' };
    const {base,local,remote} = collectionFixture(field,[prior],[prior,{...prior,label:'duplicate'}],
        [prior,{deleted_asset_id:'other'}]);
    const journal = globalFunction(ctx,'createSmartCanvasPendingJournal')({mergeValue:mutations.mergeCanvasValue});
    journal.record(base,local,{actionId:'local-tombstone'});
    const result = plain(journal.replay(remote));
    assert.deepEqual(result.canvas.nodes,remote.nodes,'do not consume other edits on an unresolved identity');
    assert.equal(result.conflicts.length,1);
    assert.equal(result.conflicts[0].name,'CanvasCollectionConflict');
    assert.deepEqual(result.conflicts[0].path,['nodes',{id:'node-588'},field]);
    assert.equal(journal.hasPending(),true);
    assert.throws(() => mutations.rebaseProjectCanvasResponse(remote, mutations.snapshotFromCanvas(base), local), {
        name:'CanvasCollectionConflict', nodeId:'node-588', field,
    });
});

test('#588: the actual save surface names unresolved node fields and stays quiet for a merged result', () => {
    const field = 'deletedInputTombstones';
    const prior = { deleted_asset_id:'repeated' };
    for(const ambiguous of [false, true]){
        const localItem = ambiguous ? {...prior,label:'duplicate'} : {deleted_asset_id:'local'};
        const {base,local,remote} = collectionFixture(field,[prior],[prior,localItem],
            [prior,{deleted_asset_id:'remote'}]);
        const {ctx,harness} = editor(base.nodes);
        ctx.window.StudioI18n = {t:key => ({
            'smart.nodeCollectionConflict':'{node}: {field} needs review',
            'smart.conflictDeletedInputs':'input deletion records',
        })[key] || key};
        ctx.smartCanvasPendingState().journal.record(base,local);
        ctx.latest = remote;
        evaluate(ctx,'canvas = {...canvas, ...latest}; canvasState.nodes = canvas.nodes');
        const replayed = ctx.replaySmartCanvasPending();
        assert.equal(replayed.conflicts.length, Number(ambiguous));
        assert.deepEqual(harness.toasts, ambiguous ? ['Synthetic subject: input deletion records needs review'] : []);
        if(ambiguous) assert.throws(() => ctx.freezeSmartCanvasSave(remote), error =>
            ctx.smartCanvasSaveConflictMessage(error) === harness.toasts[0]);
        else assert.deepEqual(plain(replayed.canvas.nodes[0][field]), [prior,{deleted_asset_id:'remote'},localItem]);
    }
});
