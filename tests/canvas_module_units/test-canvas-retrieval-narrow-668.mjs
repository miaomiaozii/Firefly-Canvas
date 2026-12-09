// #665 第 1 处 / #668：窄取回格的排法，以及画布节点汇总条在只剩 1 张时仍给取回入口（review 1252）。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {editor} from './smart-human-handlers-harness-392.mjs';
import {loadModules} from './harness.mjs';

const read = file => readFileSync(new URL(`../../${file}`, import.meta.url), 'utf8');
const fixture = JSON.parse(readFileSync(new URL('./fixtures/retrieval-canonical-case10-493.json', import.meta.url), 'utf8'));
const strip = css => css.replace(/\/\*[\s\S]*?\*\//g, '');
const canvasCss = strip(read('static/css/smart-canvas.css'));
const retrievalCss = strip(read('static/css/canvas-result-retrieval.css'));

function rules(css) {
    return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(match => ({
        selectors: match[1].trim().split(/\s*,\s*/),
        body: Object.fromEntries(match[2].split(';').filter(v => v.trim()).map(v => { const i = v.indexOf(':'); return [v.slice(0, i).trim(), v.slice(i + 1).trim()]; })),
    }));
}
function container(width) {
    const head = `@container slot (max-width: ${width}) {`;
    const start = canvasCss.indexOf(head);
    assert.ok(start >= 0, head);
    let depth = 1, end = start + head.length;
    for (; depth; end++) depth += canvasCss[end] === '{' ? 1 : canvasCss[end] === '}' ? -1 : 0;
    return rules(canvasCss.slice(start + head.length, end - 1));
}
const find = (list, selector) => {
    const hit = list.find(rule => rule.selectors.includes(selector));
    assert.ok(hit, selector);
    return hit.body;
};

async function setup(statuses) {
    const data = structuredClone(fixture), node = data.nodes[0], group = data.history[0].download;
    node.images = []; node._batchTotal = statuses.length;
    group.items = group.items.slice(0, statuses.length);
    group.items.forEach((item, i) => Object.assign(item, {status: statuses[i], can_retrieve: !['succeeded', 'unavailable'].includes(statuses[i]), remaining_seconds: 28619, output_id: null}));
    data.history[0].outputs = [];
    node.pendingTasks[0].download = group;
    const {ctx} = editor([node]);
    loadModules(ctx, ['canvas-node-ops.js', 'canvas-agent-tui.js', 'canvas-result-retrieval.js']);
    ctx.setTimeout = () => 1; ctx.clearTimeout = () => {};
    const api = ctx.canvasResultRetrieval;
    api.configure({getProjectId: () => data.id, getHistory: () => data.history, adoptCanonical: async () => true, repaint: () => {}, fetch: async () => ({ok: true, json: async () => ({groups: [structuredClone(group)]})})});
    await api.refresh();
    return {api, node, group: api.historyGroup(data.history[0])};
}
const summaryButtons = html => [...html.matchAll(/<button[^>]*data-retrieval-all="1"([^>]*)>([^<]*)<\/button>/g)].map(m => ({disabled: /\sdisabled\b/.test(m[1]), label: m[2]}));

const batch = {single: false, thumb: 192, cols: 2};
const frame = {single: false, thumb: 136, cols: 2, batchThumbHeight: 102};
const frameSingle = {single: true, thumb: 136, cols: 1, batchThumbHeight: 102};
const single = {single: true, thumb: 296, cols: 1};
const card = (state, layout) => state.api.nodeHtml(state.node, layout, () => '', state.group);

test('668 只剩 1 张：画布批量节点和排版框节点的汇总条给「取回」', async () => {
    const one = await setup(['failed', 'succeeded', 'unavailable']);
    for (const layout of [batch, frame, frameSingle]) assert.deepEqual(summaryButtons(card(one, layout)), [{disabled: false, label: '取回'}]);
    const busy = await setup(['downloading', 'succeeded']);
    assert.deepEqual(summaryButtons(card(busy, batch)), [{disabled: true, label: '取回'}]);
});

test('668 只剩 1 张：单图节点、取回面板、生成历史、Agent 任务卡的汇总条不给按钮', async () => {
    const one = await setup(['failed', 'succeeded', 'unavailable']);
    assert.deepEqual(summaryButtons(card(one, single)), []);
    assert.deepEqual(summaryButtons(one.api.summaryHtml(one.group)), []);
    // 这三处都按默认参数调用；传了第三个参数就会多出一个和格内按钮重复的入口。
    assert.match(read('static/js/canvas-result-retrieval.js'), /<\/h3>\$\{summaryHtml\(group\)\}/);
    assert.match(read('static/js/canvas-media-history.js'), /retrieval\.summaryHtml\(retrievalGroup\) : ''/);
    assert.match(read('static/js/canvas-agent-tui.js'), /\$\{retrieval\.summaryHtml\(retrievalGroup\)\}/);
});

test('668 汇总条：2 张及以上各处都是「全部取回」，没有待取回时都不给', async () => {
    const two = await setup(['failed', 'pending', 'succeeded']);
    for (const html of [two.api.summaryHtml(two.group), card(two, batch), card(two, single)]) assert.deepEqual(summaryButtons(html), [{disabled: false, label: '全部取回（2）'}]);
    const none = await setup(['unavailable', 'succeeded']);
    for (const html of [none.api.summaryHtml(none.group), card(none, batch)]) assert.deepEqual(summaryButtons(html), []);
});

test('668 格宽 170px 以内：去下载图标，按钮和「不扣费」不换行', () => {
    const list = container('170px');
    assert.equal(find(list, '.retrieval-slot > .retrieval-action button .ico').display, 'none');
    assert.equal(find(list, '.retrieval-slot > .retrieval-action button')['padding'], '2px 4px');
    assert.ok(!list.some(rule => rule.body['flex-wrap'] === 'wrap' || rule.body['white-space'] === 'normal'), '一行排下，不再允许换行');
});

test('668 状态折三行的格宽收掉块间距；放不下一行按钮的格子只留状态和失败说明', () => {
    assert.equal(find(container('155.9px'), '.retrieval-slot > * + *')['margin-top'], '-5px');
    const compact = container('129.9px');
    assert.equal(find(compact, '.retrieval-slot > .retrieval-action').display, 'none');
    assert.equal(find(compact, '.retrieval-slot > small').display, 'none');
    assert.ok(!compact.some(rule => rule.selectors.some(s => /details|\[role|> span/.test(s))), '状态与失败说明保留');
    // 排版框的格子高只有 102px，不看宽度。
    const frame = '.retrieval-node.retrieval-frame .retrieval-slot';
    assert.equal(find(rules(canvasCss), `${frame} > .retrieval-action`).display, 'none');
    assert.equal(find(rules(canvasCss), `${frame} > small`).display, 'none');
});

test('668 展开「失败说明」：排版框也走覆盖层，批量网格不再出滚动条', () => {
    const frame = '.retrieval-frame > .thumb-grid > .retrieval-slot';
    assert.equal(find(rules(retrievalCss), frame).position, 'relative');
    assert.equal(find(rules(retrievalCss), `${frame} details[open] span`).position, 'absolute');
    assert.equal(find(rules(retrievalCss), `${frame} details[open] summary`).position, 'absolute');
    assert.ok(!rules(canvasCss).some(rule => rule.selectors.some(s => /retrieval-node.*:has\(details\[open\]\) > \.thumb-grid/.test(s))));
});

test('665 排版框节点的汇总条和批量节点一样只显示状态段，完整文案留给 title', async () => {
    const mixed = await setup(['failed', 'unavailable', 'unavailable', 'unavailable']);
    for (const layout of [batch, frame, frameSingle]) {
        assert.match(card(mixed, layout), /<strong class="retrieval-summary-compact" title="原图已生成 · 1 张待取回 · 3 张无法取回"><span class="retrieval-summary-lead">原图已生成 · <\/span>1 张待取回 · 3 张无法取回<\/strong>/);
    }
    assert.doesNotMatch(card(mixed, single), /retrieval-summary-compact/);
});

test('665 Agent 任务卡两列的窄格：收内边距、去下载图标，放不下时换行，取回入口不隐藏', () => {
    const slot = find(rules(retrievalCss), '.agent-task-card .retrieval-project-slots > .retrieval-slot');
    assert.deepEqual([slot.container, slot['padding-inline']], ['taskslot / inline-size', '4px']);
    const head = '@container taskslot (max-width: 170px) {';
    const start = retrievalCss.indexOf(head);
    assert.ok(start >= 0, head);
    const block = retrievalCss.slice(start + head.length, retrievalCss.indexOf('\n}', start));
    const list = rules(block);
    assert.equal(find(list, '.retrieval-slot > .retrieval-action')['flex-wrap'], 'wrap');
    assert.equal(find(list, '.retrieval-slot > .retrieval-action button')['padding-inline'], '4px');
    assert.equal(find(list, '.retrieval-slot > .retrieval-action button .ico').display, 'none');
    assert.ok(!list.some(rule => rule.body.display === 'none' && rule.selectors.some(s => s.endsWith('.retrieval-action'))), '取回入口保留');
});

test('665 Agent 任务卡不出单字行：汇总行按「·」分段、时长整段不拆、格内文字均衡换行', async () => {
    const mixed = await setup(['failed', 'unavailable', 'unavailable', 'unavailable']);
    const seg = value => `<span class="retrieval-seg">${value}</span>`;
    assert.ok(mixed.api.summaryHtml(mixed.group).includes(`<strong>${seg('原图已生成 ·')} ${seg('1 张待取回 ·')} ${seg('3 张无法取回')}</strong>`));
    assert.ok(mixed.api.slotHtml(mixed.group, mixed.group.items[0]).includes(`<small>剩余约 ${seg('7 小时 57 分')}</small>`));
    const list = rules(retrievalCss);
    assert.equal(find(list, '.agent-task-card .retrieval-seg')['white-space'], 'nowrap');
    assert.equal(find(list, '.agent-task-card .retrieval-slot small')['word-break'], 'keep-all');
    assert.equal(find(list, '.agent-task-card .retrieval-project-slots > .retrieval-slot')['text-wrap'], 'balance');
});
