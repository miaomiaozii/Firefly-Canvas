import assert from 'node:assert/strict';
import test from 'node:test';
import {editor} from './smart-human-handlers-harness-392.mjs';
import {evaluate, loadModules, JS_DIR} from './harness.mjs';
import {readFileSync} from 'node:fs';
import path from 'node:path';

const latest = {id:'cancelled', type:'online-image', result_node_id:'result', task_id:'project_img_latest', status:'cancelled', completed_at:1800000002000};
const stale = {taskId:'project_img_previous', error:'previous failure', at:1800000001000};
const layout = {single:true, width:192, height:192, cols:1, rows:1, thumb:192};

function setup(fields={}, history=[]){
    const f = editor([{id:'result', images:[], ...fields}]);
    loadModules(f.ctx, ['canvas-node-ops.js', 'canvas-agent-tui.js']);
    f.ctx.projectVideoFailure = () => null;
    f.ctx.setTimeout = () => 1;
    f.ctx.clearTimeout = () => {};
    evaluate(f.ctx, `canvas.history=${JSON.stringify(history)}; Date.now=()=>1800000005000;`);
    return f;
}

test('#727: an authoritative timeout retains the ready image and retires the stale local placeholder', () => {
    const taskId = 'project_img_727';
    const record = {id:'receipt-727', type:'online-image', result_node_id:'result', task_id:taskId, status:'timeout'};
    const staleNode = {id:'result', type:'smart-image', images:[], running:true, pending:2, pendingTasks:[{taskId, count:2}]};
    const serverNode = {id:'result', type:'smart-image', images:[{url:'/offline/ready.png', output_id:'ready'}], pending:0};
    const {ctx} = setup(staleNode, [record]);
    ctx.smartNodeRunTokens = new Map();
    const terminal = ctx.terminalSmartGenerationTaskIds([record]);
    const merged = ctx.mergeSmartNode(staleNode, serverNode, terminal, {authoritativeMedia:true});
    assert.equal(merged.images[0]?.output_id,'ready');
    assert.equal(merged.pending,0);
    assert.equal(merged.pendingTasks?.length || 0,0);
    const history = ctx.mergeSmartHistoryRecordLists([record], [{...record, status:'running'}]);
    assert.equal(history[0].status,'timeout');
});

test('#639 R01 latest cancellation preserves the node but suppresses older ordinary retry actions', () => {
    const {ctx,node} = setup({failedGenerationTasks:[stale]}, [latest]);
    assert.match(ctx.nodeBodyHtml(node(),layout), /data-upload-action="files"/);
    assert.doesNotMatch(ctx.nodeBodyHtml(node(),layout), /generation-failed-panel|data-image-task-retry/);
});

test('#639 R02 and R04b distinguish ordinary node failures from older history on a deleted-result node', () => {
    const historical = {...stale, taskId:'project_img_history', at:stale.at + 1, fromHistory:true};
    const {ctx,node} = setup({resultDeleted:true, failedGenerationTasks:[stale]});
    const derive = (fields, failures) => ctx.deriveImageNodeState({node:fields, failures, now:1800000005000});
    for(const flag of ['resultDeleted','needsRegeneration']){
        const deleted = {id:'result', [flag]:true};
        const r02 = derive(deleted, [stale, historical]);
        assert.equal(r02.body, 'failure');
        assert.equal(r02.actions.failure?.taskId, stale.taskId);
        assert.equal(r02.badge, '');
        const r04b = derive(deleted, [historical]);
        assert.equal(r04b.body, 'regen');
        assert.equal(r04b.badge, 'regen');
        assert.equal(r04b.actions.failure, null);
        const paid = derive(deleted, [{...historical, submissionUnknown:true}]);
        assert.equal(paid.body, 'failure');
        assert.equal(paid.badge, 'charged');
    }
    assert.equal(derive({id:'result'}, [historical]).body, 'failure');
    assert.match(ctx.nodeBodyHtml(node(),layout), /generation-failed-panel/);
    assert.equal(ctx.readImageNodeState(node()).badge, '');
    const {ctx:old,node:deleted} = setup({resultDeleted:true}, [{id:'generation-old', type:'online-image', status:'failed',
        result_node_id:'result', task_id:historical.taskId, error:historical.error, completed_at:historical.at, outputs:[]}]);
    old.resumeSmartProjectImageFailures();
    assert.equal(old.readImageNodeState(deleted()).body, 'regen');
    assert.equal(evaluate(old, 'canvas.history[0].task_id'), historical.taskId);
    old.projectImageFailureState(old.projectImageFailureScope(), deleted().id).set(historical.taskId,
        {...historical, fromHistory:false, confirmedFailure:true, error:'live error'});
    old.resumeSmartProjectImageFailures();
    const live = old.readImageNodeState(deleted());
    assert.equal(live.body, 'failure');
    assert.equal(live.actions.failure.error, 'live error');
});

test('#639 R03 pending retry uses its own seconds-based start, never the prior run clock', () => {
    const {ctx,node} = setup({pending:1, runStartedAt:1800000000000 - 86400000, runFinishedAt:1800000000000 - 86390000, runElapsedMs:10000,
        failedGenerationTasks:[stale], pendingTasks:[{taskId:'project_img_retry', createdAt:1800000002} ]});
    const body = ctx.nodeBodyHtml(node(),layout);
    assert.match(body,/data-elapsed-since="1800000002000"/);
    assert.match(body,/data-node-cancel-task="project_img_retry"/);
    assert.match(ctx.runTimePillHtml(node()), />3s<\/span>/);
    evaluate(ctx, 'Date.now=()=>1800000008000;');
    assert.match(ctx.runTimePillHtml(node()), />6s<\/span>/);
});

test('#639 R03 completed retry keeps the latest receipt duration across clock ticks', () => {
    const done = {id:'generation-retry', type:'online-image', result_node_id:'result', task_id:'project_img_retry',
        status:'succeeded', created_at:1800000002000, completed_at:1800000005000, runMs:3000};
    const {ctx,node} = setup({images:[{url:'/saved.png'}], runStartedAt:1799600000000,
        runFinishedAt:done.completed_at, runElapsedMs:400005000}, [done]);
    assert.match(ctx.runTimePillHtml(node()), />3s<\/span>/);
    evaluate(ctx, 'Date.now=()=>1800000018000;');
    assert.match(ctx.runTimePillHtml(node()), />3s<\/span>/);
});

for(const status of ['failed', 'timeout']){
    test(`#647 ${status} shows this receipt's duration in an open page and no timer after a reload`, () => {
        const previousRun = 1800000000000 - 75 * 86400000;
        const receipt = {id:`generation-external-${status}`, type:'online-image', result_node_id:'result',
            task_id:'project_img_external', status, created_at:1800000002, completed_at:1800000005000, outputs:[]};
        const oldClock = {runStartedAt:previousRun, runFinishedAt:receipt.completed_at,
            runElapsedMs:receipt.completed_at - previousRun};
        const failure = {taskId:receipt.task_id, error:'provider failure', at:receipt.completed_at + 300};
        const activePage = setup({...oldClock, failedGenerationTasks:[failure]}, [receipt]);
        const actual = activePage.ctx.readImageNodeState(activePage.node());
        assert.equal(actual.body, 'failure');
        assert.equal(actual.clock?.elapsed, 3000);
        assert.equal(actual.clock?.running, false);
        assert.match(activePage.ctx.runTimePillHtml(activePage.node()), />3s<\/span>/);
        evaluate(activePage.ctx, 'Date.now=()=>1800000018000;');
        assert.match(activePage.ctx.runTimePillHtml(activePage.node()), />3s<\/span>/);
        // 刷新后和其它已结束的运行一样不显示计时；三种落盘状态都要守住，否则这枚计时每次刷新都会回来。
        const reloaded = {
            'the node still carries the previous run':{...oldClock, runFinishedAt:previousRun + 3000, runElapsedMs:3000,
                runTimerHidden:true, resultDeleted:true},
            'this page saved its own finish':{runStartedAt:1800000002000, runFinishedAt:failure.at, runElapsedMs:3300,
                failedGenerationTasks:[failure]},
            'no run fields were saved':{resultDeleted:true},
        };
        for(const [name, fields] of Object.entries(reloaded)){
            const page = setup(fields, [receipt]);
            evaluate(page.ctx, 'hideCompletedRunTimers()');
            assert.equal(page.ctx.runTimePillHtml(page.node()), '', name);
            assert.equal(page.node().runTimerHidden, true, name);
        }
    });
}

test('#647 an older failed receipt does not replace the clock of a later run on this page', () => {
    const receipt = {id:'generation-old-failure', type:'online-image', result_node_id:'result', task_id:'project_img_old',
        status:'failed', created_at:1800000002000, completed_at:1800000005000, outputs:[]};
    const {ctx,node} = setup({images:[{url:'/saved.png'}], runStartedAt:1800000100000, runFinishedAt:1800000105000,
        runElapsedMs:5000}, [receipt]);
    evaluate(ctx, 'Date.now=()=>1800000105000;');
    assert.equal(ctx.readImageNodeState(node()).clock?.elapsed, 5000);
    assert.match(ctx.runTimePillHtml(node()), />5s<\/span>/);
});

test('#647 a terminal without its own usable start cannot use a previous run timer', () => {
    const oldClock = {runStartedAt:1793520000000, runFinishedAt:1800000005000, runElapsedMs:6480005000};
    const failure = {taskId:'project_img_external', error:'provider failure', at:1800000005000};
    const receipt = {id:'generation-external', type:'online-image', result_node_id:'result',
        task_id:failure.taskId, status:'failed', completed_at:failure.at, runMs:3000, outputs:[]};
    const older = {...receipt, id:'generation-older', task_id:'project_img_prior', status:'succeeded',
        created_at:1793520000000, completed_at:1793520003000};
    for(const history of [[older, receipt], [older], [older, {...receipt, created_at:NaN}],
        [older, {...receipt, created_at:receipt.completed_at + 1}],
        [older, {...receipt, created_at:1800000002000, completed_at:undefined}]]){
        const page = setup({...oldClock, failedGenerationTasks:[failure]}, history);
        assert.equal(page.ctx.readImageNodeState(page.node()).body, 'failure');
        assert.equal(page.ctx.runTimePillHtml(page.node()), '');
    }
});

async function retrieval({status, saved, pending}){
    const taskId = 'project_img_latest', historyId = 'retrieval-639';
    const item = {id:'slot', index:0, output_id:'output-exact', status, can_retrieve:status !== 'unavailable'};
    const group = {project_id:'unit-392', task_id:taskId, history_id:historyId, node_id:'result', download_generation:7,
        status:status === 'unavailable' ? 'unavailable' : 'downloading', generation_active:false, items:[item]};
    const output = {url:'/saved.png', output_id:'output-exact'};
    const history = [{id:historyId, task_id:taskId, result_node_id:'result', download_generation:7, type:'online-image', outputs:saved ? [output] : []}];
    const fixture = setup({pending, runStartedAt:1800000001000, images:saved ? [output] : [],
        pendingTasks:pending ? [{taskId, download:{history_id:historyId}}] : []}, history);
    const {ctx} = fixture;
    loadModules(ctx, ['canvas-result-retrieval.js']);
    ctx.canvasResultRetrieval.configure({getProjectId:()=> 'unit-392',getHistory:()=>history,
        fetch:async()=>({ok:true,json:async()=>({groups:[group]})})});
    await ctx.canvasResultRetrieval.refresh();
    return fixture;
}

test('#639 R07 unavailable original is a settled result even while the durable download marker remains', async () => {
    const {ctx,node} = await retrieval({status:'unavailable', pending:1, saved:false});
    const body = ctx.nodeBodyHtml(node(),layout);
    assert.match(body,/已确认无法取回/);
    assert.doesNotMatch(body,/generation-placeholder|data-node-cancel-task/);
    assert.equal(ctx.runTimePillHtml(node()), '');
});

test('#639 R08 exact saved output wins before stale retrieval status can count it as missing', async () => {
    const {ctx,node} = await retrieval({status:'downloading', pending:0, saved:true});
    const body = ctx.nodeBodyHtml(node(),layout);
    assert.match(body,/data-output-id="output-exact"/);
    assert.doesNotMatch(body,/retrieval-summary|张待取回|data-retrieval-slot/);
});

test('#639 R11 abandoned marker leaves local notice, not possible-charge state', () => {
    const {ctx,node} = setup({resultDeleted:true});
    const badge = unverified => ctx.deriveImageNodeState({node:node(), review:{abandoned:true, unverified}}).badge;
    assert.equal(badge([]), 'regen');
    assert.equal(badge([{idempotencyKey:'other'}]), 'charged');
});

test('#639 a refreshed page keeps the confirmed-failure note on the projected failure it shows', () => {
    const record = {id:'generation-new', type:'online-image', status:'failed', result_node_id:'result', task_id:'project_img_new',
        error:'invalid_size', completed_at:1800000002000, outputs:[]};
    const note = /confirmedImageNoResult|无需取回|no result to retrieve/i;
    const projection = {taskId:record.task_id, error:'invalid_size', at:record.completed_at + 1000};
    for(const fields of [{}, {resultDeleted:true}]){
        const {ctx,node} = setup({...fields, failedGenerationTasks:[projection]}, [record]);
        ctx.resumeSmartProjectImageFailures();
        const failure = ctx.readImageNodeState(node()).actions.failure;
        assert.equal(failure.taskId, record.task_id);
        assert.equal(failure.at, projection.at);
        assert.equal(failure.confirmedFailure, true);
        assert.match(ctx.nodeBodyHtml(node(),layout), note);
    }
    // Proof belongs to one receipt: another task's confirmed history cannot vouch for this failure.
    const {ctx,node} = setup({failedGenerationTasks:[{...projection, taskId:'project_img_other'}]}, [record]);
    ctx.resumeSmartProjectImageFailures();
    assert.equal(ctx.readImageNodeState(node()).actions.failure.taskId, 'project_img_other');
    assert.doesNotMatch(ctx.nodeBodyHtml(node(),layout), note);
    const unknown = setup({failedGenerationTasks:[{...projection, submissionUnknown:true}]}, [record]);
    unknown.ctx.resumeSmartProjectImageFailures();
    assert.doesNotMatch(unknown.ctx.nodeBodyHtml(unknown.node(),layout), note);
});

test('#684/#698 a refreshed failure card does not claim an upstream rejection for local failures or empty replies', () => {
    for(const [code, message] of [
        ['IMAGE_SUBMIT_NOT_SENT','本地任务回执保存失败，请求未发出，不会扣费。'],
        ['REFERENCE_TOO_LARGE','参考图使请求体超过本地大小上限。请求未发出，不会扣费。'],
        ['IMAGE_EMPTY_RESPONSE','生图接口没有返回图片数据（finishReason: STOP）；响应文本：说明文字'],
    ]){
        const record = {id:'generation-unsent', type:'online-image', status:'failed', result_node_id:'result',
            task_id:'project_img_unsent', error:message, failure:{code, message},
            completed_at:1800000002000, submission_unknown:false, bound_image_poll:false, outputs:[]};
        const {ctx,node} = setup({}, [record]);
        ctx.resumeSmartProjectImageFailures();
        const body = ctx.nodeBodyHtml(node(),layout);
        assert.ok(body.includes(message), 'cold history must keep the actionable failure');
        assert.match(body, /data-image-task-retry="result"/);
        assert.doesNotMatch(body, /confirmedImageNoResult|无需取回|no result to retrieve/i);
    }
});

test('#639 a flagged node that still shows media keeps the regen mark', () => {
    const {ctx,node} = setup({resultDeleted:true, needsRegeneration:true, images:[{url:'/kept.png', output_id:'kept'}]});
    const derive = fields => ctx.deriveImageNodeState({node:{...node(), ...fields}});
    const shown = derive({});
    assert.equal(shown.body, 'media');
    assert.equal(shown.badge, 'regen');
    assert.equal(shown.actions.regenerate, false);
    assert.equal(derive({resultDeleted:false}).badge, 'regen');
    assert.equal(derive({resultDeleted:false, needsRegeneration:false}).badge, '');
    assert.equal(derive({running:true}).badge, '');
    // A card in the body already explains its own state, so only bare media needs the mark.
    const failed = ctx.deriveImageNodeState({node:{...node(), images:[]}, failures:[{taskId:'project_img_x', error:'invalid_size', at:1800000001000}]});
    assert.equal(failed.body, 'failure');
    assert.equal(failed.badge, '');
});

test('#682 a delivered-but-not-downloaded failure leads with 取回, never with the paid 重新生成', () => {
    const {ctx,node} = setup();
    const at = 1800000001000;
    const derive = task => ctx.deriveImageNodeState({node:node(), failures:[task], recoveries:[task], now:1800000005000});
    const delivered = {taskId:'project_img_done', error:'原图已生成，取回失败，可重新取回（不会重新生成、不扣费）', at,
        canRecover:true, submissionUnknown:false};
    const state = derive(delivered);
    assert.equal(state.body, 'failure');
    assert.equal(state.badge, 'retrieve');
    assert.equal(derive({...delivered, submissionUnknown:true}).badge, 'charged');
    assert.equal(derive({...delivered, canRecover:false}).badge, '');

    const styles = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');
    const rule = selector => {
        const start = styles.indexOf(selector);
        return start < 0 ? '' : styles.slice(start, styles.indexOf('}', start));
    };
    assert.match(rule('.image-node[data-state="retrieve"] .generation-failed-retry'), /background: var\(--card\)/);
    assert.match(rule('.image-node[data-state="retrieve"] .generation-failed-url[data-image-task-query]'), /background: var\(--accent\)/);
});
