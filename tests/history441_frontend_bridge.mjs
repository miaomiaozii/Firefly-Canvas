import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {Console} from 'node:console';
import {createInterface} from 'node:readline';
import {createCanvasContext, loadModules, evaluate, fromContext, HTML_SCRIPT_ORDER, ROOT} from './canvas_module_units/harness.mjs';

// #441：网络适配器只转交真实 ASGI 请求与响应，不替换任务轮询、历史账本或项目持久化。
const input = createInterface({input:process.stdin});
const pending = new Map();
let sequence = 0, initialize;
const initialized = new Promise(resolve=>{ initialize = resolve; });
input.on('line', line=>{
    const message = JSON.parse(line);
    if(message.initial) initialize(message.initial);
    else { const resolve = pending.get(message.id); pending.delete(message.id); resolve(message); }
});
const initial = await initialized;
const {ctx, harness} = createCanvasContext({locationSearch:`?id=${encodeURIComponent(initial.project)}`});
const html = readFileSync(`${ROOT}/static/smart-canvas.html`, 'utf8');
for(const [, tag, id] of html.matchAll(/<(\w+)[^>]*?\bid="([\w-]+)"/g)) harness.element(id, tag);
Object.assign(harness.element('shell'), {clientWidth:1200, clientHeight:800});
Object.assign(ctx, {
    top:ctx, parent:ctx, CSS:{escape:String, supports:()=>false}, getComputedStyle:el=>el.style,
    console:new Console(process.stderr),
});
loadModules(ctx, HTML_SCRIPT_ORDER);
ctx.__initial = initial.canvas;
evaluate(ctx, `
    canvas = hydrateProjectMediaReferences(__initial);
    canvasState.nodes = canvas.nodes;
    canvasLoadReady = true;
    advanceSmartCanvasShadow(__initial);
    settleSmartCanvasPendingView();
`);
// DOM 绘制不在此用例范围；真正落盘与重开由 Python 侧产品 API 验证。
ctx.render = ()=>{};
ctx.scheduleSave = ()=>{};
const node = ()=>evaluate(ctx, 'canvasState.nodes.find(item => item.id === "result")');
const anchor = ()=>evaluate(ctx, 'smartCanvasPendingState().server.revision');
assert.equal(anchor(), initial.canvas.revision);
ctx.fetch = async (url, options={})=>{
    const id = ++sequence;
    const promise = new Promise(resolve=>pending.set(id, resolve));
    process.stdout.write(JSON.stringify({id, url, options}) + '\n');
    const response = await promise;
    return {ok:response.status >= 200 && response.status < 300, status:response.status,
        json:async()=>JSON.parse(response.body), text:async()=>response.body};
};
const tick = ()=>new Promise(resolve=>setTimeout(resolve, 2));
function fireTimers(delay){
    const timers = harness.timers.filter(timer=>timer.ms === delay && !timer.fired && !timer.cancelled);
    for(const timer of timers){ timer.fired = true; timer.fn(...timer.args); }
}
async function settlePolls(predicate){
    // Hold the authority GET until polling proves the receipt, rather than letting a full read settle it first.
    for(let index=0; index<400 && !predicate(); index++){ fireTimers(2000); await tick(); }
    assert.ok(predicate(), '真实任务轮询应在测试预算内结束');
}
ctx.ensureSmartPendingHistoryLogs(node());
const before = fromContext(evaluate(ctx, 'canvas.history'));
const foreignPending = before.find(record=>(record.task_id || record.request?.task_id) === initial.pendingId);
assert.ok(foreignPending);
let settled = false;
const polling = ctx.resumeSmartPendingNode(node(), {
    run:{nodeId:'result', run_id:'history441-shared-run'}, taskIds:[initial.failedId, initial.successId],
}).finally(()=>{ settled = true; });
await settlePolls(()=>settled);
await polling;
let history = fromContext(evaluate(ctx, 'canvas.history'));
assert.equal(history.length, 3);
assert.deepEqual(history.filter(record=>record.status === 'pending'), [foreignPending]);
const failed = history.find(record=>record.task_id === initial.failedId);
assert.equal(failed.status, 'failed');
assert.equal(failed.error, 'history441 服务商拒绝');
assert.equal(history.find(record=>record.task_id === initial.successId).run_id, 'history441-shared-run');
assert.equal(node().failedGenerationTasks[0].taskId, initial.failedId);
const originalOutput = fromContext(node().images[0]);
assert.ok(originalOutput.output_id);
const taskUrl = `/api/project-library/${encodeURIComponent(initial.project)}/image-generation-tasks`;
let approveRetry, retryPosts = 0, retryId, terminalPoll;
const forwardRequest = ctx.fetch;
ctx.fetch = async (url, options = {})=>{
    const retry = options.method === 'POST' && url === `${taskUrl}/${initial.failedId}/retry`;
    if(retry) retryPosts++;
    const res = await forwardRequest(url, options);
    if(retry && res.ok) retryId = (await res.json()).task_id;
    if(retryId && (options.method || 'GET') === 'GET' && url === `${taskUrl}/${retryId}` && res.ok){
        const task = await res.json();
        if(task.status === 'succeeded') terminalPoll = task;
    }
    return res;
};
ctx.ffDialog = {ask:({danger})=>{
    assert.equal(danger, true);
    return new Promise(resolve=>{ approveRetry = resolve; });
}};
let retrySettled = false;
const retrying = ctx.retryFailedGeneration('result').finally(()=>{ retrySettled = true; });
await settlePolls(()=>typeof approveRetry === 'function');
assert.equal(retryPosts, 0);
approveRetry(true);
await settlePolls(()=>retrySettled);
assert.equal(retryPosts, 1);
await retrying;
assert.equal(terminalPoll?.result?.history_record?.task_id, retryId, 'retry POST must be followed by a real terminal GET');
assert.ok(retryId);
assert.equal(anchor(), initial.canvas.revision);
assert.equal(evaluate(ctx, 'canvas.history').filter(record=>record.status === 'succeeded').length, 2);
history = fromContext(evaluate(ctx, 'canvas.history'));
assert.equal(history.length, 4);
assert.deepEqual(history.find(record=>record.task_id === initial.failedId), failed);
assert.deepEqual(history.filter(record=>record.status === 'pending'), [foreignPending]);
const retried = history.find(record=>record.task_id === retryId);
assert.equal(retried.status, 'succeeded');
assert.notEqual(retryId, initial.failedId);
assert.equal(retried.run_id, 'history441-shared-run');
assert.equal(history.filter(record=>record.task_id === initial.failedId).length, 1);
const assertOutputsAndPending = ()=>{
    assert.deepEqual(fromContext(node().pendingTasks.map(task=>task.taskId)), [initial.pendingId]);
    const retryOutputId = retried.outputs[0].output_id;
    assert.ok(retryOutputId);
    assert.notEqual(retryOutputId, originalOutput.output_id);
    assert.deepEqual(fromContext(node().images.map(item=>item.output_id)).sort(), [originalOutput.output_id, retryOutputId].sort());
};
assertOutputsAndPending();
fireTimers(200);
await settlePolls(()=>anchor() >= terminalPoll.result.project_revision);
assertOutputsAndPending();
assert.deepEqual(fromContext(evaluate(ctx, 'canvas.history')).map(row=>[row.task_id, row.status]).sort(),
    history.map(row=>[row.task_id, row.status]).sort());
process.stdout.write(JSON.stringify({done:true, retryId, history}) + '\n');
input.close();
