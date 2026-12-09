// #645：取回卡的两处越界修法（review 1104 收窄后的范围）。
// ① 批量槽位展开「失败说明」改用覆盖层，不再把内容顶出槽位去压汇总条；
// ② 批量汇总条只有 280px，完整文案会折成两行：状态段单独成一行，完整文案留给 title 与读屏保留的 lead。
// 计时药丸整块已按 review 1104 删除：#639 之后纯取回节点没有 clock，取回卡里不会再出现药丸。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {editor} from './smart-human-handlers-harness-392.mjs';
import {loadModules, evaluate} from './harness.mjs';

const read = file => readFileSync(new URL(`../../${file}`, import.meta.url), 'utf8');
const fixture = JSON.parse(readFileSync(new URL('./fixtures/retrieval-canonical-case10-493.json', import.meta.url), 'utf8'));
const css = read('static/css/canvas-result-retrieval.css');

function rule(selector) {
    const blocks = [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)];
    const block = blocks.find(match => match[1].trim().split(/\s*,\s*/).includes(selector));
    assert.ok(block, selector);
    return Object.fromEntries(block[2].split(';').filter(value => value.trim()).map(value => { const i = value.indexOf(':'); return [value.slice(0, i).trim(), value.slice(i + 1).trim()]; }));
}

async function setup(count = 4) {
    const data = structuredClone(fixture), node = data.nodes[0], group = data.history[0].download;
    node.images = []; node._batchTotal = count;
    group.items = group.items.slice(0, count);
    group.items.forEach(item => Object.assign(item, {status: 'failed', can_retrieve: true, remaining_seconds: 28619}));
    node.pendingTasks[0].download = group;
    const {ctx} = editor([node]);
    loadModules(ctx, ['canvas-node-ops.js', 'canvas-agent-tui.js', 'canvas-result-retrieval.js']);
    evaluate(ctx, read('static/js/smart-canvas.js').split(/\r?\n/).filter(line => /^const MEDIA_(NODE_DEFAULT_SCALE|GROUP_THUMB_BASE|GROUP_MAX_VISIBLE_ROWS) =/.test(line)).join('\n'));
    evaluate(ctx, `canvas.history=${JSON.stringify(data.history)}`);
    ctx.setTimeout = () => 1; ctx.clearTimeout = () => {};
    const api = ctx.canvasResultRetrieval;
    api.configure({getProjectId: () => data.id, getHistory: () => data.history, adoptCanonical: async () => true, repaint: () => {}, fetch: async () => ({ok: true, json: async () => ({groups: [structuredClone(group)]})})});
    await api.refresh();
    const layout = () => ctx.imageLayout(node.images, 1, node);
    return {ctx, api, node, group, layout};
}

const BATCH = '.retrieval-node:not(.retrieval-single):not(.retrieval-frame) > .thumb-grid > .retrieval-slot';

test('645 批量槽位展开「失败说明」用覆盖层：内容不再顶出槽位', () => {
    assert.equal(rule(BATCH).position, 'relative');
    const span = rule(`${BATCH} details[open] span`);
    assert.deepEqual([span.position, span.inset, span['z-index'], span.padding, span.background, span.overflow, span['text-align']], ['absolute', '24px 0 0', '1', '0 8px 8px', 'var(--panel)', 'auto', 'left']);
    // 标题条与正文区合起来的圆角 = 槽位圆角减去边框，方角会盖掉槽位虚线框的四个圆角。
    const slot = rule('.retrieval-slot');
    assert.equal(slot['border-radius'], '10px');
    assert.match(slot.border, /^1px /);
    assert.equal(span['border-radius'], '0 0 9px 9px');
    assert.equal(rule(`${BATCH} details[open] summary`)['border-radius'], '9px 9px 0 0');
});

test('645 展开后标题固定在覆盖层顶部 24px，正文的滚动区从它下面开始（批量与单图同一写法）', () => {
    for (const slot of [BATCH, '.retrieval-single .retrieval-slot']) {
        const details = rule(`${slot} details[open]`);
        const summary = rule(`${slot} details[open] summary`);
        const span = rule(`${slot} details[open] span`);
        // 标题占顶部 24px，滚动区从 24px 起：两者不共享像素，滚到哪里都不叠字，滚动条也不被标题盖住。
        assert.deepEqual([summary.position, summary.inset, summary.height, summary['line-height'], summary.background, summary['z-index'], summary.cursor], ['absolute', '0 0 auto', '24px', '24px', 'var(--panel)', '2', 'pointer'], slot);
        assert.deepEqual([span.position, span.inset, span.padding, span.overflow], ['absolute', '24px 0 0', '0 8px 8px', 'auto'], slot);
        // 标题和正文都脱离排版流后，details 要自己占住收起时那一行，否则按内容定高的批量格子一展开就缩。
        assert.equal(details['min-height'], '1lh', slot);
    }
    // 单图槽位靠 overflow 裁角：标题条不带圆角，键盘焦点框在两个上角会被裁断。
    assert.equal(rule('.retrieval-single .retrieval-slot')['border-radius'], '12px');
    assert.equal(rule('.retrieval-single .retrieval-slot details[open] summary')['border-radius'], '11px 11px 0 0');
});

test('645 批量汇总条的状态段单独成行，完整文案留给 title 与读屏保留的 lead', () => {
    const strong = rule('.retrieval-summary > strong.retrieval-summary-compact');
    assert.deepEqual([strong['white-space'], strong.overflow, strong['text-overflow']], ['nowrap', 'hidden', 'ellipsis']);
    const lead = rule('.retrieval-summary > strong.retrieval-summary-compact > .retrieval-summary-lead');
    assert.deepEqual([lead.position, lead.width, lead.height, lead.overflow, lead['clip-path'], lead['white-space']], ['absolute', '1px', '1px', 'hidden', 'inset(50%)', 'nowrap']);
    // review 1104：计时药丸整块删除，取回卡样式里不再有药丸规则。
    assert.doesNotMatch(css, /run-time-pill/);
    assert.doesNotMatch(css, /!important/);
});

test('645 批量取回卡输出紧凑汇总条；面板与单图布局保持完整文案', async () => {
    const {ctx, api, node, group, layout} = await setup();
    const body = ctx.nodeBodyHtml(node, layout());
    const summary = body.match(/<div class="retrieval-summary batch-statusbar" role="status">[\s\S]*?<\/div>/)[0];
    assert.match(summary, /<strong class="retrieval-summary-compact" title="原图已生成 · 4 张待取回"><span class="retrieval-summary-lead">原图已生成 · <\/span>4 张待取回<\/strong>/);
    assert.match(summary, /<span class="retrieval-no-charge">不扣费<\/span>/);
    assert.equal((body.match(/class="retrieval-summary batch-statusbar"/g) || []).length, 1);
    // 取回卡里不再有计时药丸（#639 之后纯取回节点没有 clock）。
    assert.doesNotMatch(body, /data-run-timer/);
    assert.equal(ctx.runTimePillHtml(node), '');
    // 面板里的汇总条不是 280px 的批量条，保持完整文案。
    const panel = api.summaryHtml(group);
    assert.match(panel.replace(/<span class="retrieval-seg">([^<]*)<\/span>/g, '$1'), /<strong>原图已生成 · 4 张待取回<\/strong>/);
    assert.doesNotMatch(panel, /retrieval-summary-compact|retrieval-summary-lead/);
});

test('645 单图取回布局不套用紧凑汇总条', async () => {
    const {api, node} = await setup();
    const single = api.nodeHtml(node, {single: true, thumb: 192, cols: 1, batchGap: 12}, () => '');
    assert.doesNotMatch(single, /retrieval-summary-compact|retrieval-summary-lead/);
});

test('645 鼠标按在「失败说明」上不开始拖节点，点击也不冒泡去选中节点', async () => {
    const {api} = await setup();
    const slot = {};
    api.bind({querySelectorAll: selector => selector.includes('.retrieval-slot') ? [slot] : []});
    const fire = (handler, onSummary) => {
        let stopped = 0;
        handler?.({target: {closest: selector => onSummary && selector === 'summary' ? {} : null}, stopPropagation() { stopped += 1; }});
        return stopped;
    };
    assert.deepEqual([fire(slot.onmousedown, true), fire(slot.onclick, true)], [1, 1]);
    // 槽位其余位置照旧可以拖动、选中节点。
    assert.deepEqual([fire(slot.onmousedown, false), fire(slot.onclick, false)], [0, 0]);
});
