import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {createCanvasContext, evaluate, loadModules} from './harness.mjs';
import {Element} from './history-dom-493.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

test('#727 a partially completed image history row proves existing submission results', () => {
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['canvas-core.js']);
    const log = {
        type: 'online-image', status: 'partial_failed', task_id: 'project_img_727',
        result_node_id: 'result-727', idempotency_key: 'request-727',
        outputs: [{output_id: 'paid-727'}],
    };
    assert.equal(ctx.smartGenerationReceiptKey(log), 'key:["result-727","request-727"]');
    assert.equal(ctx.smartGenerationReceiptKey({...log, status: 'running'}), '');
    assert.equal(ctx.smartGenerationReceiptKey({...log, task_id: ''}), '');
});

function renderStatus(status, outputCount, overrides = {}) {
    const card = new Element();
    const {ctx} = editor([], harness => harness.elementsById.set('smartHistoryList', card));
    loadModules(ctx, ['i18n-core.js']);
    for (const bundle of ['canvas', 'smart-canvas']) {
        const source = new URL(`../../static/js/i18n/${bundle}.js`, import.meta.url);
        evaluate(ctx, readFileSync(source, 'utf8'));
    }
    const record = {
        id: 'history-727', task_id: 'project_img_727', result_node_id: 'result-727',
        type: 'online-image', status, created_at: 1_790_000_000_000,
        candidate_outcomes: status === 'partial_failed' ? [
            ...Array.from({length: outputCount}, () => ({status:'succeeded'})), {status:'unknown'},
        ] : undefined,
        outputs: Array.from({length: outputCount}, (_, index) => ({
            output_id: `output-${index}`, output_order: index, kind: 'image',
            url: `/fixture/output-${index}.png`,
        })),
        ...overrides,
    };
    evaluate(ctx, `canvas.history = [${JSON.stringify(record)}]`);
    card.innerHTML = ctx.smartHistoryLogCardHtml(record, 0);
    const badge = card.querySelector('.log-meta')?.querySelector('.log-chip');
    assert.ok(badge, 'the history card must display a status badge');
    return {badge, card, ctx};
}

for (const count of [1, 2]) {
    test(`#741: ${count} archived image(s) with a failed final write keep the reason and the saved images`, () => {
        const {badge, card, ctx} = renderStatus('partial_failed', count, {
            request_payload: {n: count},
            error: '图片写回失败：项目暂时无法写入',
            // A single result can be archived without a candidate_index, leaving its slot unknown.
            candidate_outcomes: count === 1
                ? [{candidate_index: 0, status: 'unknown', possible_charge: true, output_ids: []}]
                : [0, 1].map(i => ({candidate_index: i, status: 'succeeded', output_ids: [`output-${i}`]})),
        });
        assert.equal(badge.textContent, '已完成');
        const message = '图片已保存，生成记录写回失败：项目暂时无法写入';
        const warning = card.querySelector('.log-error');
        assert.equal(warning?.querySelector('span').textContent, message);
        let reader;
        ctx.openLongContentReader = options => { reader = options; };
        ctx.bindLongContentHistoryTriggers();
        warning.onclick({preventDefault(){}, stopPropagation(){}});
        assert.equal(reader.text, message);
        assert.equal(card.querySelectorAll('.log-media-card').length, count);
        assert.equal(card.querySelector('.log-partial-reason'), null);
        assert.equal(card.querySelector('[data-history-retry-task]'), null);
    });
}

for (const {status, outputs, label} of [
    {status: 'timeout', outputs: 0, label: '生成超时'},
    {status: 'timeout', outputs: 1, label: '生成超时'},
    {status: 'failed', outputs: 1, label: '失败'},
    {status: 'partial_failed', outputs: 1, label: '部分完成 1/2'},
    {status: 'partial_failed', outputs: 3, label: '部分完成 3/4'},
    {status: 'running', outputs: 1, label: '生成中'},
    {status: 'success', outputs: 1, label: '成功'},
    {status: 'succeeded', outputs: 2, label: '成功'},
    {status: undefined, outputs: 1, label: '未知状态'},
]) {
    test(`#727: ${status} with ${outputs} output(s) displays ${label}`, () => {
        const {badge} = renderStatus(status, outputs);
        assert.equal(badge.textContent, label);
        assert.equal(badge.matches('.status-ok'), status === 'succeeded' || status === 'success');
    });
}
