// #738: a task's partial receipt is not authority to replace an unrelated node.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {isDeepStrictEqual} from 'node:util';
import {createCanvasContext, evaluate, fromContext, HTML_SCRIPT_ORDER, loadModules, ROOT} from './harness.mjs';
import {Element} from './history-dom-493.mjs';

const project = 'anchor-738';
const readUrl = `/api/canvases/${project}`;
const projectUrl = `/api/project-library/${project}`;
const submitUrl = `${projectUrl}/image-generation-tasks`;
const oldRevision = 40;
const receiptRevision = 42;
const failedTask = 'project_img_failed_738';
const paidTask = 'project_img_paid_738';
const paidOutput = {asset_id:'asset-paid-738', output_id:'output-paid-738', kind:'image', name:'paid.png'};
const olderOutput = {asset_id:'asset-older-738', output_id:'output-older-738', kind:'image', name:'older.png'};
const submissionKey = 'browser:anchor-738:original-r';
const originalPosition = [180, 220];
const movedPosition = [256, 267];
const now = 1700000000000;
const tick = () => new Promise(resolve => setImmediate(resolve));
const response = (status, data) => ({ok:status < 300, status, json:async () => structuredClone(data)});
const nodeIn = (canvas, id) => canvas.nodes.find(node => node.id === id);
const outputIds = node => node?.images && Array.from(node.images, output => output.output_id);
const pendingIds = node => Array.from(node?.pendingTasks || [], task => task.taskId);
const position = node => [node?.x, node?.y];

test('#776 a redraw must not reparent an open parameter menu', async () => {
    const f = fixture('history');
    await f.load();
    const {ctx, harness} = f;
    evaluate(ctx, 'canvasState.nodes = []');
    const world = harness.element('world');
    const composer = evaluate(ctx, 'composer');
    const params = evaluate(ctx, 'dynamicParams');
    world.appendChild(composer);
    let moves = 0;
    world.appendChild = el => { if(el === composer) moves++; };
    for(const state of ['pinned', 'interacting', 'closed']){
        params.querySelector = selector => selector.includes('.smart-control.' + state) ? params : null;
        f.redraw();
        assert.equal(moves, state === 'closed' ? 1 : 0, state);
    }
});

test('#776 reconstructing a pending card on authoritative read must not feed another autosave', async () => {
    const f = fixture('history', [paidTask]);
    await f.load();
    let saves = 0;
    f.ctx.scheduleSave = () => saves++;
    for(let i = 1; i <= 2; i++){
        f.ctx.applySmartTaskProgress(paidTask, {phase:'receiving', bytes_done:i * 65536});
        const newer = f.authority().server;
        newer.revision++;
        assert.equal(f.ctx.applyMergedServerCanvas(newer), true);
        assert.equal(evaluate(f.ctx, `canvas.history.filter(h => h.task_id === '${paidTask}' && h.status === 'pending').length`), 1);
        assert.equal(saves, 0);
    }
});

function fixture(mode, pending = [], extraNodes = [], proofCase = '') {
    const historyRetry = mode === 'history';
    const registeredTask = historyRetry ? 'project_img_retry_738' : 'project_img_original_738';
    const key = historyRetry ? `retry:${failedTask}` : submissionKey;
    const failedLog = {
        id:'failed-r', type:'online-image', kind:'image', task_id:failedTask, result_node_id:'R',
        status:'failed', submission_unknown:false, can_recover:false, outputs:[], prompt:'Retry R',
        created_at:now - 5000,
    };
    const request = {
        prompt:'Generate R', result_node_id:'R', media_type:'image', size:'1024x1024', n:1,
        reference_asset_ids:[], run_id:'r-run', idempotency_key:key, base_revision:oldRevision,
    };
    const marker = {idempotencyKey:key, requestPayload:request, pendingHistoryId:'pending-r',
        count:1, prompt:request.prompt, createdAt:now - 1000};
    let server = {
        id:project, project_id:project, format:'firefly-canvas-v1', title:'Authoritative anchor',
        icon:'sparkles', revision:oldRevision, updated_at:now, connections:[],
        nodes:[
            {id:'N', type:'smart-image', title:'Peer output', x:originalPosition[0], y:originalPosition[1], images:[olderOutput]},
            {id:'R', type:'smart-image', title:'Registration target', x:700, y:400, images:[],
                ...(pending.length && {pendingTasks:pending.map(taskId=>({taskId, kind:'image', count:1,
                    idempotencyKey:`key:${taskId}`, createdAt:now - 1000}))}),
                ...(!historyRetry && {generationSubmissions:[marker]})},
            ...extraNodes,
        ],
        history:historyRetry ? [failedLog] : [],
    };
    if (mode === 'epochs' || proofCase) server.revision_proof = {v:1, epoch:'A', segments:[], saved_revision:oldRevision};
    if (mode === 'parallel') {
        delete nodeIn(server, 'R').generationSubmissions;
        server.history.push({id:'partial', type:'online-image', task_id:pending[0],
            result_node_id:'R', status:'running', outputs:[paidOutput], created_at:now});
    }
    const initial = structuredClone(server);
    const patches = [], posts = [], unexpected = [], confirmations = [];
    const heldReads = [], deliveredRevisions = [];
    let registrations = 0, readsReleased = false, savedRevision = oldRevision;
    let writesReachDisk = true, clock = now;
    let diskSnapshot = initial, deferRead = false, releasePatchResponse;

    const {ctx, harness} = createCanvasContext({locationSearch:`?id=${project}`});
    const html = readFileSync(path.join(ROOT, 'static/smart-canvas.html'), 'utf8');
    for (const [, tag, id] of html.matchAll(/<(\w+)[^>]*?\bid="([\w-]+)"/g)) harness.element(id, tag);
    Object.assign(harness.element('shell'), {clientWidth:1200, clientHeight:800});
    const list = new Element();
    harness.elementsById.set('smartHistoryList', list);
    Object.assign(ctx, {
        top:ctx, parent:ctx, CSS:{escape:String, supports:() => false}, AbortSignal:{timeout:() => undefined},
        getComputedStyle:el => el.style, ffDialog:{ask:async details => { confirmations.push(details); return true; }},
    });
    ctx.document.elementFromPoint = () => null;
    ctx.testClock = () => clock;
    evaluate(ctx, 'Date.now = testClock; Math.random = () => 0.12345;');
    loadModules(ctx, HTML_SCRIPT_ORDER);
    if (mode === 'epochs') evaluate(ctx, readFileSync(path.join(ROOT,'static/js/i18n/smart-canvas.js'), 'utf8'));
    // The VM has no canvas layout or media elements. History markup and its event bindings stay real.
    const redraw = ctx.render;
    ctx.render = () => {};
    const live = id => evaluate(ctx, `canvasState.nodes.find(node => node.id === ${JSON.stringify(id)})`);
    const authority = () => fromContext(evaluate(ctx, `({
        server:smartCanvasPendingState().server, baseline:persistedCoreSnapshot
    })`));
    const nextRevision = () => {
        server.revision++; server.updated_at++;
        const proof = server.revision_proof;
        if (!proof) return;
        const last = proof.segments.at(-1);
        if (last?.epoch === proof.epoch) last.last = server.revision;
        else proof.segments.push({epoch:proof.epoch, first:server.revision, last:server.revision});
        if (writesReachDisk) proof.saved_revision = server.revision;
    };
    function register() {
        registrations++;
        const target = nodeIn(server, 'R');
        delete target.generationSubmissions;
        target.pendingTasks = [{taskId:registeredTask, kind:'image', count:1, idempotencyKey:key, createdAt:now}];
        nextRevision();
    }
    const receipt = () => response(202, {
        task_id:registeredTask, status:'queued', idempotency_key:key,
        project_revision:server.revision, registered_node:nodeIn(server, 'R'), route:{},
        ...(historyRetry && {retry_of_task_id:failedTask}),
    });
    function archiveFromPeer() {
        nodeIn(server, 'N').images.push(paidOutput);
        server.history.push({
            id:'paid-n', type:'online-image', kind:'image', status:'succeeded', result_node_id:'N', task_id:paidTask,
            created_at:now + 1, outputs:[paidOutput],
        });
        nextRevision();
        ctx.handleCanvasUpdatedMessage({type:'canvas_updated', canvas_id:project, updated_at:server.updated_at});
        fireTimer(200);
        assert.equal(heldReads.length, 1, 'the production notification started a GET which has not yet returned');
        return structuredClone(server);
    }
    function settleR(taskId = registeredTask, {deliver = true} = {}) {
        const r = nodeIn(server, 'R');
        const output = {asset_id:`asset-${taskId}`, output_id:`terminal-${taskId}`, kind:'image', name:'r.png'};
        r.images.push(output);
        if (r.pendingTasks) r.pendingTasks = r.pendingTasks.filter(task=>task.taskId !== taskId);
        const record = {id:`terminal-${taskId}`, type:'online-image', kind:'image', status:'succeeded',
            task_id:taskId, result_node_id:'R', created_at:now + 2, outputs:[output]};
        server.history.push(record);
        nextRevision();
        const result = {history_recorded:true, history_record:record, result_node_id:r.id,
            project_revision:server.revision, registered_revision:server.revision - 1, final_node:structuredClone(r)};
        const deliverReceipt = () => ctx.absorbProjectGenerationResult(result, taskId);
        if (deliver) deliverReceipt();
        return {output, deliverReceipt};
    }
    function fireTimer(delay) {
        const timer = harness.timers.findLast(item => item.ms === delay && !item.cancelled && !item.fired);
        assert.ok(timer, `missing production timer: ${delay} ms`);
        timer.fired = true;
        clock += delay;
        timer.fn(...timer.args);
    }
    function fullRead() {
        deliveredRevisions.push(server.revision);
        return response(200, {canvas:structuredClone(server)});
    }
    function releaseReads() {
        readsReleased = true;
        for (const release of heldReads.splice(0)) release();
    }
    ctx.fetch = async (url, options = {}) => {
        const method = options.method || 'GET';
        if (method === 'GET' && (url === readUrl || url === projectUrl)) {
            if (deferRead) {
                deferRead = false;
                const beforeRestart = fullRead();
                return new Promise(resolve => heldReads.push(() => resolve(beforeRestart)));
            }
            if (!deliveredRevisions.length || readsReleased) return fullRead();
            return new Promise(resolve => heldReads.push(() => resolve(fullRead())));
        }
        if (method === 'POST' && url === `${submitUrl}/${failedTask}/retry` && historyRetry) {
            posts.push({url, body:options.body});
            assert.equal(server.revision, oldRevision + 1);
            register();
            return receipt();
        }
        if (method === 'POST' && url === submitUrl && !historyRetry) {
            posts.push({url, body:JSON.parse(options.body)});
            if (mode === 'parallel') return new Promise(() => {});
            if (posts.length === 1) {
                register();
                throw new Error('registration committed but its response was lost');
            }
            assert.equal(posts.length, 2);
            assert.equal(server.revision, receiptRevision);
            assert.deepEqual(posts[1].body, posts[0].body, 'same-key replay must not submit a different intent');
            return receipt();
        }
        if (method === 'PATCH' && url === `${projectUrl}/canvas`) {
            const body = JSON.parse(options.body);
            const anchor = authority();
            const snapshotN = anchor.baseline?.nodes.N;
            const entry = {body, anchor:anchor.server.revision, anchorOutputs:outputIds(nodeIn(anchor.server, 'N')),
                baselineOutputs:outputIds(snapshotN && JSON.parse(snapshotN)),
                baselineMatchesAnchor:isDeepStrictEqual(anchor.baseline, fromContext(ctx.projectCanvasSnapshot(anchor.server))),
                fullRead:deliveredRevisions.includes(receiptRevision),
                status:body.base_revision === server.revision && (!body.base_epoch || body.base_epoch === server.revision_proof?.epoch) ? 200 : 409};
            patches.push(entry);
            if (entry.status === 409) return response(409, {detail:{canvas:structuredClone(server)}});
            // CAS accepts whole-node replacement. Only the production client performs a three-way replay.
            for (const mutation of body.mutations) {
                if (mutation.op === 'upsert_node') {
                    const index = server.nodes.findIndex(node => node.id === mutation.node.id);
                    assert.notEqual(index, -1);
                    server.nodes[index] = mutation.node;
                } else if (mutation.op === 'set_canvas_meta') {
                    for (const field of ['title', 'icon', 'history']) {
                        if (Object.hasOwn(mutation, field)) server[field] = mutation[field];
                    }
                } else {
                    assert.fail(`unexpected ${mutation.op}`);
                }
            }
            nextRevision();
            if (writesReachDisk) {
                diskSnapshot = structuredClone(server);
                savedRevision = server.revision;
            }
            const proof = proofCase && proofCase !== 'missing' && {
                project_id:project, canvas_id:project, applied:body.mutations.length,
                exact_batch:{v:1, first:body.base_revision + 1, last:server.revision},
                revision_proof:structuredClone(server.revision_proof),
            };
            if (proofCase === 'gap') proof.exact_batch.first--;
            if (proofCase === 'writer') proof.revision_proof.epoch = 'B';
            if (proofCase === 'reset') proof.revision_proof.reset = 'restored';
            if (proofCase === 'partial') proof.applied--;
            const ack = response(200, {...proof, revision:server.revision, updated_at:server.updated_at, epoch:server.revision_proof?.epoch,
                saved:writesReachDisk, saved_revision:savedRevision, save_state:writesReachDisk ? 'saved' : 'saving'});
            if (mode === 'parallel') ctx.applySmartTaskProgress(pending[0], {
                phase:'receiving', bytes_done:patches.length * 65536, native_response:true,
            });
            if (releasePatchResponse) await releasePatchResponse;
            return ack;
        }
        if (method === 'GET' && url === `${projectUrl}/save-status`) {
            return response(200, {project_id:project, revision:server.revision, saved_revision:savedRevision, epoch:server.revision_proof?.epoch});
        }
        if (method === 'GET' && url === `${projectUrl}/image-result-downloads`) return response(200, {groups:[]});
        if (method === 'GET' && (url === `${projectUrl}/undo-stack` || url === `${projectUrl}/annotations`)) {
            return response(404, {});
        }
        if (method === 'GET' && url.startsWith(`${submitUrl}/by-idempotency?`)) return response(404, {});
        if (method === 'GET' && [failedTask, paidTask, registeredTask, ...pending].some(id => url === `${submitUrl}/${id}?recover=0` || url === `${submitUrl}/${id}?recover=1` || url === `${submitUrl}/${id}`)) {
            // Settlement is deliberately held out of the admission/save race.
            return new Promise(() => {});
        }
        unexpected.push(`${method} ${url}`);
        throw new Error(`unexpected offline request: ${method} ${url}`);
    };

    async function load() {
        assert.equal(await ctx.loadCanvas(), true, harness.element('toast').textContent);
        assert.equal(authority().server.revision, oldRevision);
        assert.deepEqual(position(live('N')), originalPosition);
        assert.deepEqual(outputIds(live('N')), [olderOutput.output_id]);
    }
    function clickHistoryRetry() {
        const failure = evaluate(ctx, "canvas.history.find(log => log.id === 'failed-r')");
        list.innerHTML = ctx.smartHistoryLogCardHtml(failure, 0);
        ctx.bindSmartHistoryWindow();
        const button = list.querySelector(`[data-history-retry-task="${failedTask}"]`);
        assert.equal(typeof button?.onclick, 'function', 'a rendered History retry button is wired');
        Object.defineProperties(button, {isConnected:{value:true}, disabled:{value:false, writable:true}});
        button.onclick({preventDefault(){}, stopPropagation(){}});
    }
    async function assertSaved() {
        await tick();
        const taskInstalled = () => Array.from(ctx.smartPendingTasks(live('R')), task => task.taskId).includes(registeredTask);
        if (!taskInstalled()) releaseReads(); // A client may await full authority before proceeding.
        await tick();
        assert.equal(taskInstalled(), true, `receipt did not install R: ${harness.element('toast').textContent}`);
        assert.equal(registrations, 1);
        assert.equal(server.revision, receiptRevision);
        assert.equal(patches.length, 0);
        ctx.startSmartNodeDrag(live('N'), 180, 220);
        const pointer = {clientX:256, clientY:267, preventDefault(){}, stopPropagation(){}};
        ctx.onmousemove(pointer);
        ctx.onmouseup(pointer);
        assert.deepEqual(position(live('N')), movedPosition);
        const saving = ctx.saveCanvas();
        await tick();
        if (!patches.length) releaseReads(); // Also allow a save which waits for the complete GET.
        await tick();
        assert.ok(patches.length, `save did not send a PATCH: ${harness.element('toast').textContent}`);
        const saved = await saving;
        assert.deepEqual(unexpected, []);
        const found = patch => patch.body.mutations.find(entry => entry.op === 'upsert_node' && entry.node.id === 'N')?.node;
        const hasPaid = [olderOutput.output_id, paidOutput.output_id];
        const oldOnly = [olderOutput.output_id];
        const summary = patches.map(patch => ({base:patch.body.base_revision, status:patch.status,
            anchor:patch.anchor, anchorOutputs:patch.anchorOutputs, baselineOutputs:patch.baselineOutputs,
            baselineMatchesAnchor:patch.baselineMatchesAnchor, fullRead:patch.fullRead,
            position:position(found(patch)), outputs:outputIds(found(patch))}));
        const first = summary[0];
        const replay = {base:receiptRevision, status:200, position:movedPosition, outputs:hasPaid};
        if (first.base === oldRevision) {
            assert.deepEqual(first, {base:oldRevision, status:409, anchor:oldRevision,
                anchorOutputs:oldOnly, baselineOutputs:oldOnly, baselineMatchesAnchor:true, fullRead:false,
                position:movedPosition, outputs:oldOnly});
            assert.equal(summary.length, 2, `409 save did not retry: ${harness.element('toast').textContent}`);
            const {base, status, position:xy, outputs} = summary[1];
            assert.deepEqual({base, status, position:xy, outputs}, replay, '409 must replay onto the authoritative N');
        } else {
            assert.deepEqual(summary, [{...replay, anchor:receiptRevision, anchorOutputs:hasPaid, baselineOutputs:hasPaid,
                baselineMatchesAnchor:true, fullRead:true}],
                'first PATCH must use the old anchor and rebase a 409, or first adopt the complete authoritative snapshot');
        }
        assert.equal(saved, true, harness.element('toast').textContent);
        for (const n of [nodeIn(server, 'N'), live('N')]) {
            assert.deepEqual(position(n), movedPosition);
            assert.deepEqual(outputIds(n), hasPaid);
        }
        assert.deepEqual(server.history.find(log => log.task_id === paidTask)?.outputs, [paidOutput]);
        releaseReads();
        await tick();
        assert.deepEqual(position(live('N')), movedPosition);
        assert.deepEqual(outputIds(live('N')), hasPaid);
        assert.deepEqual(unexpected, []);
    }
    function drag(id, x, y) {
        const node = live(id);
        ctx.startSmartNodeDrag(node, node.x, node.y);
        const pointer = {clientX:x, clientY:y, preventDefault(){}, stopPropagation(){}};
        ctx.onmousemove(pointer);
        ctx.onmouseup(pointer);
    }
    function rename(id, title) {
        live(id).title = title;
        ctx.markContentDirty();
    }
    const taskStatuses = ids => fromContext(evaluate(ctx, 'canvas.history'))
        .filter(row=>ids.includes(row.task_id ?? row.request?.task_id)).map(row=>[row.task_id ?? row.request.task_id, row.status]).sort();
    return {ctx, redraw, load, archiveFromPeer, clickHistoryRetry, fireTimer, assertSaved, live, posts, confirmations,
        authority, settleR, releaseReads, drag, rename, patches, deliveredRevisions, list, harness, taskStatuses, unexpected,
        skipDiskWrites:() => { writesReachDisk = false; },
        deferNextRead:() => { deferRead = true; },
        holdPatchResponse:() => {
            let release;
            releasePatchResponse = new Promise(resolve => { release = resolve; });
            return () => { releasePatchResponse = null; release(); };
        },
        restartFrom:(snapshot=diskSnapshot) => { server = structuredClone(snapshot); writesReachDisk = true; },
        reboot({retained, nextEpoch='B', overwritten=false, missing=false}={}) {
            server = structuredClone(retained || diskSnapshot);
            server.revision_proof.epoch = nextEpoch;
            writesReachDisk = true;
            server.title = 'Server-side write after restart';
            if (overwritten) nodeIn(server, 'N').title = 'Newer server title';
            nextRevision();
            if (missing) server.revision_proof.segments = [];
            savedRevision = server.revision;
            diskSnapshot = structuredClone(server);
        },
        persisted:() => structuredClone(diskSnapshot), initial};
}

for (const [target, saved] of [['R', true], ['N', true], ['R', false]]) {
    test(`#772 parallel submission on ${target} during partial progress, marker on disk: ${saved}`, async () => {
        const f = fixture('parallel', [paidTask], [], 'missing');
        await f.load();
        f.releaseReads();
        if (!saved) f.skipDiskWrites();
        evaluate(f.ctx, "apiProviders = [{id:'fake', image_models:['m1']}]");
        const settings = {engine:'api', apiKind:'image', provider_id:'fake', model:'m1', count:1};
        let error;
        void f.ctx.runApiGeneration('parallel', [], settings, f.live(target)).catch(e => { error = e; });
        await tick();
        assert.deepEqual(f.unexpected, []);
        assert.deepEqual(pendingIds(f.live('R')), [paidTask]);
        assert.ok(f.patches.length > 0);
        if (!saved) {
            assert.equal(f.posts.length, 0);
            assert.equal(error?.smartSavePendingResume, true);
            return;
        }
        assert.equal(f.posts.length, 1, String(error || 'no POST'));
        const {body} = f.posts[0];
        assert.equal(body.result_node_id, target);
        assert.equal(nodeIn(f.persisted(), target).generationSubmissions[0].idempotencyKey, body.idempotency_key);
        f.ctx.applySmartTaskProgress(paidTask, {phase:'receiving', bytes_done:999999});
        assert.equal(f.ctx.hasDurableCanvasChanges(), false);
        evaluate(f.ctx, "canvas.history.find(h => h.id === 'partial').outputs.push({output_id:'next'})");
        assert.equal(f.ctx.hasDurableCanvasChanges(), true, 'new partial outputs remain durable');
    });
}

for (const scenario of ['Z1 title', 'Z2 position', 'saved then overwritten', 'only second ACK lost', 'two reboots']) {
    test(`#754 reused revision: ${scenario}`, async () => {
        const f = fixture('epochs');
        await f.load();
        f.releaseReads();
        f.skipDiskWrites();
        const moved = scenario === 'Z2 position';
        if (moved) f.drag('N', ...movedPosition);
        else f.rename('N', 'Edited by user');
        await f.ctx.saveCanvas();
        f.fireTimer(200);
        await tick();
        const first = f.authority().server;
        assert.equal(first.revision, 41);
        const second = scenario === 'only second ACK lost';
        if (second) {
            f.rename('R', 'Second title');
            await f.ctx.saveCanvas();
            f.fireTimer(200);
            await tick();
            assert.equal(f.authority().server.revision, 42);
        }
        const overwritten = second || scenario === 'saved then overwritten';
        f.reboot({retained:overwritten ? first : null, overwritten});
        if (scenario === 'two reboots') f.reboot({nextEpoch:'C'});
        f.drag('R', 744, 458);
        await f.ctx.saveCanvas();
        await tick();
        assert.equal(await f.ctx.flushProjectCanvasBeforeGeneration(), true);
        await f.ctx.refreshSmartCanvas();
        for (const result of [f.persisted(), f.authority().server]) {
            assert.equal(result.title, 'Server-side write after restart');
            assert.equal(nodeIn(result,'N').title, overwritten ? 'Newer server title' : moved ? 'Peer output' : 'Edited by user');
            assert.deepEqual(position(nodeIn(result,'N')), moved ? movedPosition : originalPosition);
            if (second) assert.equal(nodeIn(result,'R').title, 'Second title');
            assert.deepEqual(position(nodeIn(result,'R')), [744,458]);
        }
        assert.equal(f.live('N').title, nodeIn(f.persisted(), 'N').title);
        assert.deepEqual(f.patches.slice(-2).map(p => [p.body.base_epoch, p.status]),
            [['A',409],[scenario === 'two reboots' ? 'C' : 'B',200]], 'a stale anchor cannot write across a reboot');
        assert.deepEqual(f.unexpected, []);
    });
}

for (const keep of [true, false]) {
    test(`#754 missing segment pauses idle autosave until an explicit decision: keep=${keep}`, async () => {
        const f = fixture('epochs');
        await f.load();
        f.releaseReads();
        let decide;
        const prompts = [];
        f.ctx.ffDialog.askDecision = details => {
            prompts.push(details);
            return new Promise(resolve => { decide = resolve; });
        };
        f.skipDiskWrites();
        f.rename('N', 'My title');
        await f.ctx.saveCanvas();
        f.fireTimer(200);
        await tick();
        f.reboot({missing:true, overwritten:true});
        f.fireTimer(1000);
        await tick();
        for (const timer of f.harness.timers.slice()) {
            if (timer.ms === 200 && !timer.cancelled && !timer.fired) f.fireTimer(200);
        }
        await tick();
        assert.equal(prompts.length, 1, 'a same-number save status is not durability proof');
        assert.equal(prompts[0].message, '无法确认这次改动是否已经保存。');
        assert.equal(prompts[0].confirmText, '保留我的改动');
        assert.equal(prompts[0].cancelText, '使用服务器上的版本');
        assert.equal(f.live('N').title, 'My title');
        f.drag('R', 744, 458);
        await f.ctx.saveCanvas({automatic:true});
        assert.equal(f.patches.length, 1, 'do not write while waiting for a decision');
        decide(keep);
        await tick();
        await f.ctx.saveCanvas({automatic:true});
        await tick();
        assert.equal(nodeIn(f.persisted(), 'N').title, keep ? 'My title' : 'Newer server title');
        assert.equal(f.live('N').title, nodeIn(f.persisted(), 'N').title);
        assert.equal(f.patches.length, keep ? 2 : 1);
        assert.equal(f.persisted().title, 'Server-side write after restart');
        assert.deepEqual(position(nodeIn(f.persisted(), 'R')), keep ? [744,458] : [700,400]);
        assert.equal(prompts.length, 1);
    });
}

for (const scenario of ['successor', 'undo-in-flight', 'other-tab', 'history-retry', 'gap', 'writer', 'reset', 'partial', 'missing']) {
    test(`#749 core PATCH proof: ${scenario}`, async () => {
        const f = fixture(scenario === 'history-retry' ? 'history' : 'epochs', [], [], scenario);
        await f.load();
        if (scenario === 'history-retry') {
            f.archiveFromPeer();
            f.clickHistoryRetry();
            await f.assertSaved();
            assert.equal(f.posts.length, 1);
            assert.ok(f.deliveredRevisions.some(revision => revision >= receiptRevision));
            return;
        }
        if (scenario === 'other-tab') f.archiveFromPeer();
        const fast = scenario === 'successor' || scenario === 'undo-in-flight';
        const release = f.holdPatchResponse();
        f.drag('N', ...movedPosition);
        const saving = f.ctx.saveCanvas();
        await tick();
        const latePosition = scenario === 'undo-in-flight' ? originalPosition : [310, 332];
        if (fast) f.drag('N', ...latePosition);
        release();
        assert.equal(await saving, true, f.harness.element('toast').textContent);
        if (fast) {
            const {server, baseline} = f.authority();
            assert.equal(server.revision, oldRevision + 1);
            assert.deepEqual(position(JSON.parse(baseline.nodes.N)), movedPosition);
            assert.deepEqual(position(f.live('N')), latePosition);
            assert.equal(await f.ctx.saveCanvas(), true);
            assert.deepEqual(f.patches.map(p => [p.body.base_revision, p.baselineMatchesAnchor]), [[40, true], [41, true]]);
            assert.equal(f.authority().server.revision, oldRevision + 2);
            assert.deepEqual(position(nodeIn(f.persisted(), 'N')), latePosition);
            f.releaseReads();
            const timers = f.harness.timers.filter(t => t.ms === 200 && !t.cancelled && !t.fired);
            for(const timer of timers) timer.fn(...timer.args);
            await tick();
            assert.deepEqual(f.deliveredRevisions, [oldRevision]);
        } else {
            const head = f.persisted();
            assert.ok(f.authority().server.revision < head.revision);
            f.releaseReads();
            f.fireTimer(200);
            await tick();
            assert.equal(f.deliveredRevisions.at(-1), head.revision);
            assert.equal(f.authority().server.revision, head.revision);
            assert.deepEqual(position(f.live('N')), movedPosition);
            if (scenario === 'other-tab') {
                assert.deepEqual(f.patches.map(p => p.status), [409, 200]);
                assert.deepEqual(outputIds(f.live('N')), [olderOutput.output_id, paidOutput.output_id]);
            }
        }
        assert.deepEqual(f.unexpected, []);
    });
}

test('#738 History retry receipt cannot authorize a stale N position PATCH', async () => {
    const f = fixture('history');
    await f.load();
    f.archiveFromPeer();
    f.clickHistoryRetry();
    await tick();
    assert.deepEqual(f.posts, [{url:`${submitUrl}/${failedTask}/retry`, body:undefined}]);
    assert.equal(f.confirmations.length, 1);
    await f.assertSaved();
    assert.equal(f.posts.length, 1, 'saving N must not submit another generation');
});

test('#738 same-key replay receipt cannot authorize a stale N position PATCH', async () => {
    const f = fixture('replay');
    await f.load();
    const r = f.live('R');
    void f.ctx.resumeSmartGenerationSubmission(r, f.ctx.smartGenerationSubmissions(r)[0]);
    await tick();
    assert.equal(f.posts.length, 1);
    f.archiveFromPeer();
    f.fireTimer(250);
    await tick();
    assert.equal(f.posts.length, 2);
    assert.deepEqual(f.posts.map(post => post.body.idempotency_key), [submissionKey, submissionKey]);
    assert.deepEqual(f.posts.map(post => post.body.base_revision), [oldRevision, oldRevision]);
    await f.assertSaved();
    assert.equal(f.posts.length, 2, 'saving N must not submit another generation');
    assert.equal(f.confirmations.length, 0);
});

test('#738 a contiguous terminal receipt updates the view before the complete GET advances CAS', async () => {
    const task = 'project_img_contiguous_738';
    const f = fixture('history', [task]);
    await f.load();
    assert.deepEqual(f.taskStatuses([task]), [[task, 'pending']]);
    f.harness.element('smartHistoryModal').classList.add('open');
    f.ctx.renderSmartHistoryWindow(true);
    const cancel = `[data-history-cancel-task="${task}"]`;
    assert.ok(f.list.querySelector(cancel));
    const initialAuthority = f.authority();
    const {output} = f.settleR(task);
    f.harness.flushRafs();
    assert.equal(f.list.querySelector(cancel), null);
    assert.ok(f.list.querySelector(`[data-output-id="${output.output_id}"]`));
    const expected = [output.output_id];
    assert.deepEqual(outputIds(f.live('R')), expected);
    assert.deepEqual(pendingIds(f.live('R')), []);
    assert.deepEqual(f.taskStatuses([task]), [[task, 'succeeded']]);
    assert.deepEqual(f.authority(), initialAuthority, 'even the N+1 receipt is only a projection');

    f.fireTimer(200);
    await tick();
    assert.deepEqual(f.authority(), initialAuthority, 'starting the GET must not advance CAS');
    f.releaseReads();
    await tick();
    const anchor = f.authority();
    assert.deepEqual(f.deliveredRevisions, [oldRevision, oldRevision + 1]);
    assert.equal(anchor.server.revision, oldRevision + 1);
    assert.deepEqual(outputIds(nodeIn(anchor.server, 'R')), expected);
    assert.deepEqual(outputIds(JSON.parse(anchor.baseline.nodes.R)), expected);
    assert.deepEqual(f.taskStatuses([task]), [[task, 'succeeded']]);
});

test('#738 independent terminal receipts survive an earlier complete GET while their sibling stays pending', async () => {
    const tasks = ['project_img_parallel_a_738', 'project_img_parallel_b_738', 'project_img_parallel_c_738'];
    const [a, b, c] = tasks;
    const f = fixture('history', tasks);
    await f.load();
    assert.deepEqual(f.taskStatuses(tasks), tasks.map(id=>[id, 'pending']));
    f.deferNextRead();
    const earlier = f.archiveFromPeer();
    const first = f.settleR(a, {deliver:false});
    const second = f.settleR(b);
    first.deliverReceipt();
    const outputs = [first.output.output_id, second.output.output_id];
    const expectProjection = () => {
        assert.deepEqual(outputIds(f.live('R')), outputs);
        assert.deepEqual(pendingIds(f.live('R')), [c]);
        assert.deepEqual(f.taskStatuses(tasks), [[a, 'succeeded'], [b, 'succeeded'], [c, 'pending']]);
    };
    assert.equal(f.authority().server.revision, oldRevision);
    expectProjection();

    f.releaseReads();
    await tick();
    const anchor = f.authority();
    assert.equal(anchor.server.revision, earlier.revision);
    assert.deepEqual(pendingIds(nodeIn(anchor.server, 'R')), tasks);
    assert.deepEqual(outputIds(JSON.parse(anchor.baseline.nodes.R)), []);
    expectProjection();

    f.fireTimer(200);
    await tick();
    assert.equal(f.authority().server.revision, earlier.revision + 2);
    expectProjection();
    const sibling = f.settleR(c);
    assert.deepEqual(pendingIds(f.live('R')), []);
    assert.deepEqual(f.taskStatuses(tasks), tasks.map(id=>[id, 'succeeded']));
    assert.deepEqual(outputIds(f.live('R')), [...outputs, sibling.output.output_id]);
    f.fireTimer(200);
    await tick();
    assert.deepEqual(f.deliveredRevisions, [oldRevision, earlier.revision, earlier.revision + 2, earlier.revision + 3]);
    assert.deepEqual(f.taskStatuses(tasks), tasks.map(id=>[id, 'succeeded']));
});

test('#738 after a restart below an unpersisted ACK, autosave resends both local edits', async () => {
    const f = fixture('autosave');
    await f.load();
    f.releaseReads();
    f.skipDiskWrites();
    f.rename('N', 'Title accepted but not saved');
    assert.equal(await f.ctx.saveCanvas(), false, 'the first PATCH accepted the edit but did not save it to disk');
    assert.equal(f.patches[0].status, 200);
    assert.equal(f.persisted().revision, oldRevision);

    f.restartFrom();
    f.fireTimer(200);
    await tick();
    f.drag('R', 744, 458);
    f.fireTimer(3000);
    await tick();
    assert.equal(f.patches.length, 2, 'restarted server must receive the pending edits instead of getting stuck refreshing');
    const replay = f.patches[1].body;
    assert.equal(replay.base_revision, oldRevision);
    assert.deepEqual(replay.mutations.filter(m => m.op === 'upsert_node').map(m => m.node.id), ['N', 'R']);
    assert.equal(await f.ctx.flushProjectCanvasBeforeGeneration(), true);
    assert.equal(nodeIn(f.persisted(), 'N').title, 'Title accepted but not saved');
    assert.deepEqual(position(nodeIn(f.persisted(), 'R')), [744, 458]);
});

test('#753 idle disk polling recovers an acknowledged edit after restart and protects unload until saved', async () => {
    const f = fixture('autosave');
    await f.load();
    f.releaseReads();
    f.skipDiskWrites();
    f.rename('N', 'Edited by user');
    assert.equal(await f.ctx.saveCanvas(), false);
    f.fireTimer(200);
    await tick();
    assert.equal(f.authority().server.revision, oldRevision + 1);
    assert.equal(f.persisted().revision, oldRevision);

    function unloadBlocked() {
        const event = {defaultPrevented:false, preventDefault() { this.defaultPrevented = true; }};
        for (const fn of f.harness.windowListeners.get('beforeunload') || []) fn(event);
        return event.defaultPrevented;
    }
    const before = unloadBlocked();
    f.restartFrom();
    // No new edit, broadcast or explicit refresh may drive the replay.
    for (let round = 0; round < 12; round++) {
        const pending = f.harness.timers.filter(t => !t.cancelled && !t.fired);
        for (const ms of new Set(pending.map(t => t.ms))) {
            if (pending.some(t => t.ms === ms && !t.cancelled && !t.fired)) f.fireTimer(ms);
        }
        await tick();
    }
    assert.deepEqual({before, after:unloadBlocked(), disk:nodeIn(f.persisted(), 'N').title, view:f.live('N').title},
        {before:true, after:false, disk:'Edited by user', view:'Edited by user'});
    assert.deepEqual(f.patches.map(p => [p.body.base_revision, p.status]), [[oldRevision, 200], [oldRevision, 200]]);
});

test('#738 two unpersisted ACKs survive a rollback after both authority reads', async () => {
    const f = fixture('autosave');
    await f.load();
    f.releaseReads();
    f.skipDiskWrites();
    f.rename('R', 'First edit accepted but not saved');
    assert.equal(await f.ctx.saveCanvas(), false);
    f.fireTimer(200);
    await tick();
    assert.equal(f.authority().server.revision, oldRevision + 1);

    f.drag('N', ...movedPosition);
    assert.equal(await f.ctx.saveCanvas(), false);
    f.fireTimer(200);
    await tick();
    assert.equal(f.authority().server.revision, oldRevision + 2);
    assert.equal(f.persisted().revision, oldRevision);
    assert.deepEqual(f.patches.map(p => p.status), [200, 200]);

    f.harness.element('smartHistoryModal').classList.add('open');
    f.harness.flushRafs();
    f.ctx.renderSmartHistoryWindow(true);
    const beforeRollback = f.list.querySelector('.log-empty');
    assert.ok(beforeRollback);
    f.restartFrom();
    f.drag('R', 744, 458);
    await f.ctx.saveCanvas();
    const canGenerate = await f.ctx.flushProjectCanvasBeforeGeneration();
    const saved = f.persisted();
    assert.deepEqual({position:position(nodeIn(saved, 'N')), title:nodeIn(saved, 'R').title,
        laterPosition:position(nodeIn(saved, 'R'))}, {
        position:movedPosition, title:'First edit accepted but not saved', laterPosition:[744, 458],
    });
    assert.deepEqual(f.patches.map(p => [p.body.base_revision, p.status]), [
        [oldRevision, 200], [oldRevision + 1, 200], [oldRevision + 2, 409], [oldRevision, 200],
    ]);
    assert.equal(canGenerate, true);
    assert.deepEqual(position(f.live('N')), position(nodeIn(saved, 'N')));
    assert.equal(f.live('R').title, nodeIn(saved, 'R').title);
    f.harness.flushRafs();
    assert.notEqual(f.list.querySelector('.log-empty'), beforeRollback, 'rollback refreshes the open History rail');
});

test('#738 rollback drops abandoned task projections and rejects an old in-flight full snapshot', async () => {
    const f = fixture('autosave');
    await f.load();
    f.releaseReads();
    f.skipDiskWrites();
    f.drag('N', ...movedPosition);
    assert.equal(await f.ctx.saveCanvas(), false);
    const {output} = f.settleR();
    assert.deepEqual(outputIds(f.live('R')), [output.output_id]);
    f.deferNextRead();
    const beforeRestart = f.ctx.refreshSmartCanvas();
    f.restartFrom();
    assert.equal(await f.ctx.refreshSmartCanvas(), true);
    assert.equal(f.authority().server.revision, oldRevision);
    assert.deepEqual(outputIds(f.live('R')), []);
    assert.deepEqual(position(f.live('N')), movedPosition);
    f.releaseReads();
    assert.equal(await beforeRestart, false);
    assert.equal(f.authority().server.revision, oldRevision);
});

test('#738 an own autosave does not replace the open History rail on the complete GET', async () => {
    const f = fixture('autosave');
    await f.load();
    f.releaseReads();
    f.harness.element('smartHistoryModal').classList.add('open');
    f.ctx.renderSmartHistoryWindow(true);
    const mounted = f.list.querySelector('.log-empty');
    assert.ok(mounted, 'the empty rail is really mounted');
    f.drag('N', ...movedPosition);
    f.fireTimer(3000);
    await tick();
    assert.equal(f.patches[0].status, 200);
    f.fireTimer(200);
    await tick();
    assert.equal(f.authority().server.revision, oldRevision + 1);
    f.harness.flushRafs();
    assert.equal(f.list.querySelector('.log-empty') === mounted, true, 'own save must not replace the open rail node');
});

test('#738 an authoritative redraw keeps the focused text only for the surviving control', async () => {
    const f = fixture('autosave');
    await f.load();
    const {ctx, harness} = f;
    const world = harness.element('world');
    const doc = ctx.document;
    let selection;
    ctx.getSelection = () => selection;
    const shell = (id = 'conversation-node') => ({dataset:{id, nodeCreatedAt:'1'}});
    const makeControl = ({owner = shell(), messageId = 'm1', text = 'an answer', editor = false} = {}) => {
        const child = {nodeType:3, nodeValue:text};
        const control = {
            dataset:editor ? {} : {stableMessageId:messageId}, childNodes:[child], textContent:text, value:text,
            ...(editor && {selectionStart:1, selectionEnd:6, selectionDirection:'backward'}), isConnected:true,
            matches:selector => editor ? selector === '.prompt-node-text' : selector === '.conversation-node-message-text'
                || selector === `.conversation-node-message-text[data-stable-message-id="${messageId}"]`,
            closest:selector => selector === '.image-node' ? owner : null,
            contains:target => target === control || target === child,
            focus:opts => { assert.equal(opts.preventScroll, true); doc.activeElement = control; },
            setSelectionRange:(start, end, direction) => { control.restored = [start, end, direction]; },
        };
        child.parentNode = control;
        return control;
    };
    const redraw = ({before = makeControl(), after = makeControl(), otherFocus = false} = {}) => {
        const anchor = before.childNodes[0];
        selection = {anchorNode:anchor, anchorOffset:6, focusNode:anchor, focusOffset:1,
            setBaseAndExtent:(...next) => { selection.restored = next; }};
        world.contains = el => el === before;
        world.querySelector = () => ({dataset:{nodeCreatedAt:'1'}, querySelector:selector => after?.matches(selector) ? after : null});
        const other = harness.element('smartTitleInput');
        doc.activeElement = otherFocus ? other : before;
        ctx.render = () => { before.isConnected = false; if (!otherFocus) doc.activeElement = doc.body; };
        const newer = f.authority().server;
        newer.revision++;
        assert.equal(ctx.applyMergedServerCanvas(newer), true);
        return {active:doc.activeElement, other};
    };
    const sameMessage = makeControl();
    assert.equal(redraw({after:sameMessage}).active, sameMessage, 'keyboard focus follows identical message identity');
    assert.deepEqual(selection.restored, [sameMessage.childNodes[0], 6, sameMessage.childNodes[0], 1]);
    assert.equal(redraw({after:makeControl({text:'replacement'})}).active, doc.body);
    assert.equal(redraw({after:makeControl({messageId:'m2'})}).active, doc.body);
    assert.equal(redraw({after:null}).active, doc.body);
    const {active, other} = redraw({otherFocus:true});
    assert.equal(active, other);
    const editor = makeControl({editor:true});
    assert.equal(redraw({before:makeControl({editor:true}), after:editor}).active, editor);
    assert.deepEqual(editor.restored, [1, 6, 'backward']);
    assert.equal(redraw({before:makeControl({editor:true}), after:makeControl({editor:true, text:'remote edit'})}).active, doc.body);
});

async function mountComposingPrompt(type='smart-prompt'){
    const local = type === 'local-edit';
    const key = local ? 'prompt' : 'text';
    const prompt = {id:'P', type, [key]:'开头', x:100, y:100, created_at:now};
    const f = fixture('autosave', [], [prompt]);
    await f.load();
    f.releaseReads();
    const {ctx, harness} = f;
    const doc = ctx.document, world = harness.element('world');
    ctx.scheduleConnectionLayerRefresh = () => {};
    let editor, renders = 0;
    function show(node){
        const shell = harness.makeElement('div');
        shell.dataset = {id:'P', nodeCreatedAt:String(now)};
        const field = harness.makeElement('textarea');
        if(local) field.matches = selector => selector === '[data-local-edit-role="prompt"]';
        else field.classList.add('prompt-node-text');
        Object.assign(field, {value:node[key], isConnected:true, selectionStart:2, selectionEnd:2,
            selectionDirection:'none', closest:selector => selector === '.image-node' ? shell : null,
            focus:() => { doc.activeElement = field; }, setSelectionRange:(start, end, direction) => {
                Object.assign(field, {selectionStart:start, selectionEnd:end, selectionDirection:direction});
            }});
        shell.querySelector = selector => field.matches(selector) ? field : null;
        shell.appendChild(field);
        world.appendChild(shell);
        editor = field;
        if(local) ctx.bindLocalEditNodeControls(shell, node);
        else ctx.bindPromptNodeControls(shell, node);
    }
    world.querySelector = () => editor?.closest('.image-node') || null;
    function detach(){
        if(!editor) return;
        editor.isConnected = false;
        world.removeChild(editor.closest('.image-node'));
        if(doc.activeElement === editor) doc.activeElement = doc.body;
        editor = null;
    }
    ctx.render = () => {
        renders++;
        detach();
        if(f.live('P')) show(f.live('P'));
    };
    function publish(change){
        const full = f.authority().server;
        full.revision++;
        change?.(full);
        assert.equal(ctx.applyMergedServerCanvas(full), true);
    }
    show(f.live('P'));
    editor.focus();
    renders = 0;
    const field = editor;
    function compose(type, value=field.value){
        field.value = value;
        const event = {type, target:field, isComposing:type !== 'compositionend'};
        if(type === 'input' && !local) field.oninput(event);
        else field.dispatchEvent(event);
    }
    function input(value){
        field.value = value;
        field.oninput({target:field, isComposing:false});
    }
    return {f, ctx, doc, field, publish, compose, input, detach, flush:() => harness.flushRafs(),
        renderCount:() => renders, editor:() => editor};
}

test('#763 a Local Edit prompt survives authority redraw during IME', async () => {
    const p = await mountComposingPrompt('local-edit');
    p.compose('compositionstart');
    p.compose('input', '开头ni');
    p.publish();
    const during = p.f.live('P').prompt;
    p.compose('compositionend', '开头你');
    p.flush();
    assert.equal(p.f.live('P').prompt, '开头你');
    assert.equal(during, '开头');
    assert.equal(p.editor().value, '开头你');
    assert.equal(p.doc.activeElement, p.editor());
});

test('#760 authority reads coalesce while composing and render once after the committed text', async () => {
    const p = await mountComposingPrompt();
    p.input('开头ab');
    assert.equal(await p.ctx.saveCanvas(), true);
    p.compose('compositionstart');
    p.compose('input', '开头abni');
    p.f.fireTimer(200);
    await tick();
    assert.equal(p.f.authority().server.revision, oldRevision + 1);
    assert.equal(nodeIn(p.f.authority().server, 'P').text, '开头ab');
    p.publish();
    assert.equal(p.renderCount(), 0, 'authority must not replace a native composing editor');
    assert.equal(p.doc.activeElement, p.field);
    assert.equal(p.f.live('P').text, '开头ab', 'preedit is not a user write');
    p.field.setSelectionRange(4, 6, 'backward');
    p.compose('compositionend', '开头ab你好');
    p.input('开头ab你好');
    p.flush();
    assert.equal(p.renderCount(), 1, 'the latest authority needs exactly one redraw');
    assert.notEqual(p.editor(), p.field);
    assert.equal(p.doc.activeElement, p.editor());
    assert.equal(p.editor().value, '开头ab你好');
    assert.deepEqual([p.editor().selectionStart, p.editor().selectionEnd, p.editor().selectionDirection], [4, 6, 'backward']);
    assert.equal(p.f.live('P').text, '开头ab你好');
});

test('#760 an older own ACK does not abandon the next composition', async () => {
    const p = await mountComposingPrompt();
    p.input('开头ab');
    const release = p.f.holdPatchResponse();
    const saving = p.ctx.saveCanvas();
    await tick();
    assert.equal(nodeIn(p.f.persisted(), 'P').text, '开头ab', 'the first PATCH committed while its reply is in flight');
    p.compose('compositionstart');
    p.compose('input', '开头abni');
    p.compose('compositionend', '开头ab你好');
    p.input('开头ab你好');
    p.compose('compositionstart');
    p.compose('input', '开头ab你好ma');

    release();
    await saving;
    p.f.fireTimer(200);
    await tick();
    assert.equal(p.f.authority().server.revision, oldRevision + 1);
    assert.equal(nodeIn(p.f.authority().server, 'P').text, '开头ab');
    assert.equal(p.f.live('P').text, '开头ab你好', 'newer local write still wins after the merge');
    assert.equal(p.renderCount(), 0);
    p.compose('compositionend', '开头ab你好吗');
    p.input('开头ab你好吗');
    p.flush();
    assert.equal(p.f.live('P').text, '开头ab你好吗', 'committed IME text must not be dropped');
    assert.equal(p.doc.activeElement, p.editor());
    assert.equal(await p.ctx.saveCanvas(), true);
    assert.equal(nodeIn(p.f.persisted(), 'P').text, '开头ab你好吗');
});

test('#760 normal reads render immediately and abandoned editors cannot hold later renders', async () => {
    const plain = await mountComposingPrompt();
    plain.publish();
    assert.equal(plain.renderCount(), 1);

    const blurred = await mountComposingPrompt();
    blurred.compose('compositionstart');
    blurred.publish();
    assert.equal(blurred.renderCount(), 0, 'defer only while the editor is active');
    blurred.doc.activeElement = blurred.doc.body;
    blurred.field.dispatchEvent({type:'blur', target:blurred.field});
    blurred.flush();
    assert.equal(blurred.renderCount(), 1);
    assert.equal(blurred.doc.activeElement, blurred.doc.body);
    blurred.publish();
    assert.equal(blurred.renderCount(), 2);

    const removed = await mountComposingPrompt();
    removed.compose('compositionstart');
    removed.publish();
    removed.detach();
    removed.publish();
    removed.flush();
    assert.equal(removed.renderCount(), 1);
});

test('#760 a server text change or deletion wins over a stale composition', async () => {
    for(const deleted of [false, true]){
        const p = await mountComposingPrompt();
        p.compose('compositionstart');
        p.compose('input', '开头ni');
        p.publish(full => {
            if(deleted) full.nodes = full.nodes.filter(node => node.id !== 'P');
            else nodeIn(full, 'P').text = '另一个标签页改过';
        });
        assert.equal(p.editor(), p.field, 'keep the native editor alive until compositionend');
        p.compose('compositionend', '开头你好');
        p.field.oninput({target:p.field, isComposing:false});
        p.flush();
        assert.equal(p.renderCount(), 1);
        assert.equal(p.f.live('P')?.text, deleted ? undefined : '另一个标签页改过');
        assert.equal(p.editor()?.value, deleted ? undefined : '另一个标签页改过');
        assert.equal(p.doc.activeElement === (deleted ? p.doc.body : p.editor()), true,
            'a surviving editor must keep keyboard input away from canvas shortcuts');
        if(!deleted){
            const end = p.editor().value.length;
            assert.deepEqual([p.editor().selectionStart, p.editor().selectionEnd], [end, end]);
        }
    }
});

test('#738 a stale GET started before the ACK cannot trigger recovery', async () => {
    const f = fixture('autosave');
    await f.load();
    f.skipDiskWrites();
    const earlier = f.ctx.refreshSmartCanvas();
    f.drag('N', ...movedPosition);
    assert.equal(await f.ctx.saveCanvas(), false);
    const accepted = structuredClone(f.initial);
    accepted.revision++;
    nodeIn(accepted, 'N').x = movedPosition[0];
    nodeIn(accepted, 'N').y = movedPosition[1];
    f.restartFrom();
    f.releaseReads();
    assert.equal(await earlier, false, 'the old response did not observe the ACK');
    f.restartFrom(accepted);
    f.fireTimer(200);
    await tick();
    assert.equal(f.authority().server.revision, oldRevision + 1);
    assert.deepEqual(position(f.live('N')), movedPosition);
    assert.equal(f.patches.length, 1, 'the old GET did not cause the accepted edit to be replayed');
});

test('#738 lower reads after a disk-proven ACK are rejected with a diagnostic and backoff', async () => {
    const f = fixture('autosave');
    const warnings = [];
    f.ctx.console = {...f.ctx.console, warn:(...values) => warnings.push(values.join(' '))};
    await f.load();
    f.releaseReads();
    f.drag('N', ...movedPosition);
    assert.equal(await f.ctx.saveCanvas(), true);
    const persisted = f.persisted();
    assert.equal(persisted.revision, oldRevision + 1);
    f.restartFrom(f.initial);
    f.fireTimer(200);
    await tick();
    const reads = f.deliveredRevisions.length;
    f.drag('R', 744, 458);
    for(let i = 0; i < 4; i++){
        f.fireTimer(3000);
        await tick();
    }
    assert.equal(f.deliveredRevisions.length, reads, 'do not redownload a rejected full snapshot on every autosave');
    assert.equal(warnings.length, 1, 'emit one warning about the disk-proven ACK');
    assert.deepEqual(position(f.live('N')), movedPosition);
    assert.equal(f.patches.length, 1);
    f.restartFrom(persisted);
    f.fireTimer(3000);
    await tick();
    assert.equal(await f.ctx.flushProjectCanvasBeforeGeneration(), true);
    assert.equal(f.patches[1].body.base_revision, oldRevision + 1);
});
