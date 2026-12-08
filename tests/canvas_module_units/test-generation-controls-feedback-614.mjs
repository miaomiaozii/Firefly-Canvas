import assert from 'node:assert/strict';
import test from 'node:test';
import {editor} from './smart-human-handlers-harness-392.mjs';
import {evaluate, fromContext} from './harness.mjs';

function feedbackFixture(){
    const f = editor([{id:'result',images:[],pending:1,pendingTasks:[{taskId:'project_img_old'},{taskId:'project_img_other'}]}]);
    f.ctx.smartHistoryModal = null;
    f.ctx.activeProjectTaskCancellations = new Set();
    return f;
}

test('#614 shows the saved original deadline, including across re-render; at zero still awaits authority', () => {
    const {ctx,node} = feedbackFixture();
    evaluate(ctx, `Date.now=()=>20000; upsertSmartGenerationSubmission(canvasState.nodes[0], {
        idempotencyKey:'original', createdAt:10000, requestPayload:{prompt:'one'}
    }); savedImageSubmissions().states.set(savedImageSubmissionKey('result','original'),'waiting');`);
    const review = ctx.savedImageSubmissionReview(node());
    assert.equal(review.waitingUntil, 70000);
    assert.match(ctx.unverifiedImageSubmissionsHtml(node(),review,false), /data-original-submission-deadline="70000"/);
    assert.match(ctx.unverifiedImageSubmissionsHtml(node(),review,false), /smart.savedSubmissionWaitWithinMinute/);
    assert.equal(ctx.savedSubmissionCountdownText(70000,20000), 'smart.savedSubmissionSecondsLeft');
    assert.equal(ctx.savedSubmissionCountdownText(70000,70000), '');
    assert.equal(ctx.savedImageSubmissionReview(node()).waiting,true);
    assert.equal(ctx.savedSubmissionCountdownText(0,20000), '');
});

test('#614 confirmed node Cancel posts only the rendered task, and only once across a replacement button', async () => {
    const {ctx,harness} = feedbackFixture();
    const decisions = [];
    const requests = [];
    const settled = [];
    ctx.window.ffDialog = {ask: () => new Promise(resolve => decisions.push(resolve))};
    ctx.fetch = async (url, options) => {
        requests.push([url,options.method]);
        return {ok:true,json:async()=>({task_id:'project_img_other', status:'cancelled', result:{history_recorded:true}})};
    };
    ctx.absorbProjectGenerationResult = (_, id) => settled.push(id);
    const button = harness.makeElement();
    button.dataset.nodeCancelTask = 'project_img_other';
    const replacement = harness.makeElement();
    replacement.dataset.nodeCancelTask = 'project_img_other';
    const requested = ctx.cancelNodeGenerationTask('result',button);
    const duplicate = ctx.cancelNodeGenerationTask('result',replacement);
    assert.deepEqual(requests, []);
    decisions.forEach(resolve => resolve(true));
    await Promise.all([requested,duplicate]);
    assert.equal(decisions.length,1);
    assert.equal(requests.length,1);
    assert.match(requests[0][0], /project_img_other\/cancel$/);
    assert.equal(requests[0][1],'POST');
    assert.deepEqual(settled,['project_img_other']);
    assert.equal(harness.toasts.at(-1),'smart.taskCancelled');
});

test('#614 Cancel reports the authoritative already-finished outcome, never cancelled', async () => {
    const {ctx,harness} = feedbackFixture();
    const absorb = [];
    ctx.absorbProjectGenerationResult = result => absorb.push(result);
    ctx.apiErrorMessage = (data, fallback) => data.detail || fallback;
    for(const result of [
        {ok:false,status:409,json:async()=>({detail:'任务已结束，无法取消'})},
        {ok:true,status:200,json:async()=>({task_id:'project_vid_done',status:'succeeded',result:{history_recorded:true}})},
    ]){
        ctx.fetch = async()=>result;
        await ctx.controlProjectImageTask('', 'project_vid_done', 'cancel');
        assert.equal(harness.toasts.at(-1),'smart.cancelTaskAlreadyFinished');
    }
    assert.deepEqual(absorb,[{history_recorded:true}]);
});

function cancelledIds(ctx, rows){
    return fromContext([...ctx.latestGenerationByNode(rows)]
        .filter(([, receipt]) => receipt.status === 'cancelled').map(([id]) => id));
}

test('#614 only latest same-node generation history can announce cancellation', () => {
    const {ctx} = feedbackFixture();
    const ids = cancelledIds(ctx, [
        {type:'online-image',result_node_id:'same',status:'succeeded',completed_at:2000},
        {type:'online-image',result_node_id:'same',status:'cancelled',completed_at:1000},
        {type:'online-image',result_node_id:'result',status:'cancelled'},
        {type:'online-video',result_node_id:'different',status:'failed'},
        {type:'other',result_node_id:'not-generation',status:'cancelled'},
    ]);
    assert.deepEqual(ids,['result']);
});

for(const ordering of ['oldest first', 'newest first', 'mixed']){
    test(`#614 cancellation uses the latest receipt with history ${ordering}`, () => {
        const {ctx} = feedbackFixture();
        const oldCancel = {type:'online-image',result_node_id:'rerun',status:'cancelled',created_at:1000};
        const newSuccess = {type:'online-image',result_node_id:'rerun',status:'succeeded',completed_at:2000,created_at:500};
        const oldSuccess = {type:'online-video',nodeId:'stopped',status:'succeeded',createdAt:900};
        const newCancel = {type:'online-video',nodeId:'stopped',status:'cancelled',createdAt:2100};
        const rows = ordering === 'oldest first' ? [oldSuccess,oldCancel,newSuccess,newCancel]
            : ordering === 'newest first' ? [newCancel,newSuccess,oldCancel,oldSuccess]
            : [oldCancel,newCancel,oldSuccess,newSuccess];
        assert.deepEqual(cancelledIds(ctx, rows), ['stopped']);
    });
}

test('#614 last stored receipt wins when completion timestamps tie', () => {
    const {ctx} = feedbackFixture();
    const cancelled = {type:'online-image',result_node_id:'rerun',status:'cancelled',completed_at:2000,created_at:1500};
    const succeeded = {type:'online-image',result_node_id:'rerun',status:'succeeded',created_at:2000};
    assert.deepEqual(cancelledIds(ctx, [cancelled,succeeded]), []);
    assert.deepEqual(cancelledIds(ctx, [succeeded,cancelled]), ['rerun']);
});
