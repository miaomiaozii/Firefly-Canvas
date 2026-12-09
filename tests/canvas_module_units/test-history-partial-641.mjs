import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, evaluate, loadModules} from './harness.mjs';
import {Element} from './history-dom-493.mjs';

const noSend = '<upstream response> 未连接。\n重试耗尽；请求从未发出。[redacted]';
const rejected = `服务商拒绝请求。${' 已确认未扣费。'.repeat(40)}末尾也必须保留。`;
const parent = {
    id:'parent-history', task_id:'project_img_parent', type:'online-image', result_node_id:'result-node',
    status:'partial_failed', created_at:100, prompt:'生成提示词 <example>', reference_note:'参考图已准备',
    outputs:[{output_id:'parent-output', asset_id:'shared-asset', kind:'image', name:'initial.png', url:'/media/same.png'}],
    retry_missing_count:1, partial_generation:true,
    candidate_outcomes:[
        {candidate_index:1, status:'not_sent', reason:noSend, possible_charge:false, retry_eligible:true, output_ids:[]},
        {candidate_index:0, status:'succeeded', reason:'不应显示成功槽原因', possible_charge:false, retry_eligible:false, output_ids:['parent-output']},
    ],
    error:'DO_NOT_RENDER_BATCH_ERROR', details:{raw:'DO_NOT_RENDER_RAW'}, failure:{code:'IMAGE_SUBMIT_NOT_SENT'},
};
const child = {
    id:'child-history', task_id:'project_img_child', type:'online-image', idempotency_key:'retry:project_img_parent',
    result_node_id:'result-node', status:'succeeded', created_at:200,
    outputs:[{output_id:'child-output', asset_id:'shared-asset', kind:'image', name:'repaired.png', url:'/media/same.png'}],
};
const labels = {
    'smart.historyPartial':'部分完成 {done}/{total}',
    'smart.historyPartialCompleted':'补生成完成 {done}/{total}',
    'smart.historyPartialSlot':'第 {n} 张：{status}',
    'smart.partialNotSent':'未发出 · 未扣费',
    'smart.partialFailed':'失败 · 未扣费',
    'smart.historyPartialReasonFull':'缺槽原因全文',
    'smart.historyPartialReasonMore':'另 {count} 张…',
    'smart.submissionUnconfirmed':'提交结果未确认，可能已扣费',
    'canvas.failed':'失败',
};

function setup(history = [parent]) {
    const {ctx, harness} = createCanvasContext();
    const rail = new Element();
    harness.elementsById.set('smartHistoryList', rail);
    ctx.StudioI18n = {lang:() => 'zh', t:key => labels[key] || key};
    Object.assign(ctx, {
        copyMediaSizeFields:(_source, target) => target,
        imageForDisplay:item => item,
        imageResolutionLabel:() => '',
        parseSizeValue:() => null,
        smartPreviewImgHtml:(_item, _size, attrs) => `<img ${attrs}>`,
        formatRunDuration:() => '0 s',
    });
    loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-media-history.js']);
    const replaceHistory = logs => evaluate(ctx, `canvas = ${JSON.stringify({id:'project', format:'firefly-canvas-v1', history:logs})}`);
    replaceHistory(history);
    const render = records => {
        rail.innerHTML = records.map((record, index) => ctx.smartHistoryLogCardHtml(record, index)).join('');
        return rail.querySelectorAll('.log-item');
    };
    return {ctx, rail, render, replaceHistory};
}

function keyEvent(key, extra = {}) {
    return {key, prevented:false, stopped:false, preventDefault(){ this.prevented = true; }, stopPropagation(){ this.stopped = true; }, ...extra};
}

const mediaIds = card => card.querySelectorAll('.log-media-card').map(item => item.dataset.outputId);

test('#641: partial completion is terminal when merging stale or reordered task history', () => {
    const {ctx} = setup();
    const stale = {...parent, id:'stale-history', status:'pending', outputs:[], candidate_outcomes:undefined, progress:{percent:90}};
    for(const [local, remote] of [[[parent, child], [stale]], [[stale], [child, parent]]]) {
        const logs = ctx.mergeSmartHistoryRecordLists(local, remote);
        assert.equal(logs.length, 2);
        assert.equal(logs[0].id, child.id);
        assert.equal(logs[1].status, 'partial_failed');
        assert.equal(logs[1].id, parent.id);
        assert.equal(logs[1].outputs[0].output_id, 'parent-output');
        assert.equal(logs[1].candidate_outcomes[0].reason, noSend);
    }
});

test('#641: partial card uses a non-failed badge and keeps only its own image and actions', () => {
    const {rail, render} = setup();
    const [card] = render([parent]);
    assert.equal(card.querySelector('.status-partial')?.textContent, '部分完成 1/2');
    assert.ok(card.matches('.partial'));
    assert.ok(!card.matches('.failed'));
    assert.equal(card.querySelector('.log-error'), null);
    assert.equal(card.querySelector('[data-history-retry-task]'), null);
    assert.deepEqual(mediaIds(card), ['parent-output']);
    assert.equal(card.querySelector('[data-history-delete-original]').dataset.historyDeleteOriginal, 'parent-output');
    for(const selector of ['[data-history-send-all]', '[data-history-download-original]', '[data-history-mark]', '[data-history-copy-prompt]', '[data-history-delete="media"]']) {
        assert.ok(card.querySelector(selector), selector);
    }
    assert.equal(card.querySelector('.log-prompt-text').textContent, parent.prompt);
    assert.equal(card.querySelector('.log-reference-prepared').querySelector('span').textContent, parent.reference_note);
    const reason = card.querySelector('.log-partial-reason');
    assert.equal(reason.querySelector('.log-partial-reason-lines').children[0].textContent, '第 2 张：未发出 · 未扣费');
    assert.equal(reason.getAttribute('aria-haspopup'), 'dialog');
    assert.doesNotMatch(rail.innerHTML, /DO_NOT_RENDER|upstream response|redacted/);
});

test('#641: the long-content reader shows complete sanitized per-slot reasons, never raw diagnostics', () => {
    const extra = '第四张的原因没有从全文消失';
    const record = {...parent, candidate_outcomes:[
        {candidate_index:3, status:'failed', reason:extra, possible_charge:false},
        {candidate_index:2, status:'failed', reason:rejected, possible_charge:false, retry_eligible:true},
        ...parent.candidate_outcomes,
    ]};
    const {ctx, render} = setup([record]);
    const [card] = render([record]);
    const reason = card.querySelector('.log-partial-reason');
    const opened = [];
    ctx.openLongContentReader = options => opened.push(options);
    ctx.bindLongContentHistoryTriggers();
    assert.deepEqual(reason.querySelector('.log-partial-reason-lines').children.map(row => row.textContent), [
        '第 2 张：未发出 · 未扣费', '第 3 张：失败 · 未扣费', '另 1 张…',
    ]);
    assert.equal(opened.length, 0);
    reason.onkeydown(keyEvent('Enter', {isComposing:true}));
    reason.onkeydown(keyEvent('Enter', {keyCode:229}));
    assert.equal(opened.length, 0);
    for(const [handler, event] of [['onkeydown', keyEvent(' ')], ['onclick', keyEvent()]]) {
        reason[handler](event);
        assert.ok(event.prevented && event.stopped);
    }
    assert.equal(opened.length, 2);
    for(const openedReader of opened) {
        assert.equal(openedReader.title, '缺槽原因全文');
        assert.equal(openedReader.text, `第 2 张：未发出 · 未扣费\n${noSend}\n\n第 3 张：失败 · 未扣费\n${rejected}\n\n第 4 张：失败 · 未扣费\n${extra}`);
        assert.equal(openedReader.trigger, reason);
        assert.equal(openedReader.triggerIdentity.kind, 'history-error');
        assert.equal(openedReader.triggerIdentity.historyId, parent.id);
    }
});

test('#641: only the persisted successful retry on the original result node completes the parent badge', () => {
    const {ctx, render, replaceHistory} = setup();
    const mismatches = [
        {...child, status:'pending'}, {...child, status:'failed'}, {...child, status:'original_deleted'},
        {...child, result_node_id:'other-node'}, {...child, result_node_id:''},
        {...child, task_id:parent.task_id}, {...child, task_id:''},
        {...child, idempotency_key:'retry:unrelated', retry_of_task_id:parent.task_id},
        {...child, idempotency_key:undefined, request_payload:{idempotency_key:child.idempotency_key}},
    ];
    for(const unrelated of mismatches) {
        replaceHistory([parent, unrelated]);
        const [card] = render([parent]);
        assert.equal(card.querySelector('.status-partial')?.textContent, '部分完成 1/2');
    }
    replaceHistory([child, parent]);
    const before = evaluate(ctx, 'JSON.stringify(canvas.history)');
    const [parentCard, childCard] = render([parent, child]);
    assert.equal(parentCard.querySelector('.status-ok')?.textContent, '补生成完成 2/2');
    assert.ok(parentCard.querySelector('.log-partial-reason'), 'parent keeps its original attempt reason');
    assert.deepEqual(mediaIds(parentCard), ['parent-output']);
    assert.deepEqual(mediaIds(childCard), ['child-output']);
    assert.equal(parentCard.querySelector('[data-history-delete-original]').dataset.historyDeleteOriginal, 'parent-output');
    assert.equal(childCard.querySelector('[data-history-delete-original]').dataset.historyDeleteOriginal, 'child-output');
    assert.equal(evaluate(ctx, 'JSON.stringify(canvas.history)'), before);
});

test('#641: graph-to-history lookup uses occurrence identity even for deduplicated retry assets', () => {
    const video = {url:'/media/video.mp4', kind:'video', output_id:'video'};
    const {ctx} = setup([parent, {...child, outputs:[video, ...child.outputs]}]);
    const lookup = source => ctx.smartHistoryContextForImage({images:[source]}, 0);
    const match = lookup(child.outputs[0]);
    assert.equal(match?.historyId, child.id);
    assert.equal(match?.outputIndex, 1, 'index refers to the original outputs list');
    assert.equal(lookup({...child.outputs[0], output_id:'unrelated-output'}), null);
    assert.equal(lookup({...parent.outputs[0], output_id:undefined})?.historyId, parent.id);
});

test('#641: mixed ambiguous charge stays on the existing failed-history path', () => {
    const ambiguous = {...parent, status:'failed', submission_unknown:true, candidate_outcomes:[]};
    const {render} = setup([ambiguous]);
    const [card] = render([ambiguous]);
    assert.ok(card.matches('.failed'));
    assert.equal(card.querySelector('.status-failed')?.textContent, '失败');
    assert.equal(card.querySelector('.log-error').querySelector('span').textContent, '提交结果未确认，可能已扣费');
    assert.equal(card.querySelector('.log-partial-reason'), null);
    assert.equal(card.querySelector('[data-history-retry-task]'), null);
    assert.deepEqual(mediaIds(card), ['parent-output']);
});

test('#697: the retrieval-summary cell of a partial record keeps time, output count and ID in a title; other cells and plain partial cards carry none', () => {
    const {ctx, render} = setup();
    ctx.canvasResultRetrieval = {
        historyGroup:() => ({items:[]}),
        summaryHtml:() => '<div class="retrieval-summary" role="status"><strong>x</strong></div>',
        slots:() => [],
    };
    const cell = first => ({...parent, _retrievalFirst:first, _retrievalRow:{output:{outputIndex:0, output_id:'parent-output'}, item:{id:'slot-1', output_id:'parent-output'}}});
    const mainOf = html => /<div class="log-main"([^>]*)>/.exec(html)?.[1] ?? null;
    const firstHtml = ctx.smartHistoryLogCardHtml(cell(true), 0);
    const title = /title="([^"]*)"/.exec(mainOf(firstHtml) || '')?.[1] || '';
    assert.match(title, /ID project_img_parent/);
    assert.ok(title.split(' · ').length >= 3, title);
    assert.ok(firstHtml.includes('log-partial-reason'), 'the first cell keeps its own per-slot result text');
    assert.equal((mainOf(ctx.smartHistoryLogCardHtml(cell(false), 0)) || '').includes('title='), false);
    ctx.canvasResultRetrieval = undefined;
    render([parent]);
    assert.equal((mainOf(ctx.smartHistoryLogCardHtml(parent, 0)) || '').includes('title='), false);
});
