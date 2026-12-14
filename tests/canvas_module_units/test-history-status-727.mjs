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

const historyCss = readFileSync(new URL('../../static/css/smart-canvas.css', import.meta.url), 'utf8');
function lastRule(selector, css = historyCss) {
    const rules = [...css.matchAll(/^([^{}\n]+)\s*\{([^{}]+)\}/gm)];
    return rules.filter(([, name]) => name.trim() === selector).at(-1)?.[2] || '';
}

test('#780: long model shares one row with the status, channel, tier and note', () => {
    const model = 'gemini-nano-banana-3-long-model-name';
    const {card} = renderStatus('partial_failed', 1, {
        model, platform:'soon', params:{resolution:'8K'}, reference_note:'Prepared',
    });
    const row = card.querySelector('.log-meta');
    assert.deepEqual(row.querySelectorAll('.log-chip').map(el => el.textContent),
        ['部分完成 1/2', 'soon', model, '8K']);
    assert.equal(row.querySelector('.model-chip').getAttribute('title'), model);
    assert.ok(row.querySelector('.log-state-dot'));
    // #782: overflow clips any focus outline beyond the last button on this row.
    assert.match(lastRule('.log-meta .log-state-dot:focus-visible'), /outline-offset:\s*-2px/);
    assert.match(lastRule('.log-meta'), /flex-wrap:\s*nowrap/);
    const modelRule = lastRule('.log-chip.model-chip');
    assert.match(modelRule, /white-space:\s*nowrap/);
    assert.match(modelRule, /overflow:\s*hidden/);
    assert.match(modelRule, /text-overflow:\s*ellipsis/);
    assert.match(lastRule('.log-chip.resolution-chip'), /flex:\s*0 0 auto/);
});

test('#780: a shortened alias exposes both the friendly name and the recorded model ID', () => {
    const {ctx, card} = renderStatus('succeeded', 1, {model:'fixture-model', platform:'soon'});
    const alias = 'Long provider name "A" & <B>';
    evaluate(ctx, `apiProviders = [{id:'soon', model_names:{'fixture-model':${JSON.stringify(alias)}}}]`);
    card.innerHTML = evaluate(ctx, 'smartHistoryLogCardHtml(canvas.history[0], 0)');
    const chip = card.querySelector('.model-chip');
    assert.equal(chip.getAttribute('title'), 'fixture-model');
    const label = chip.querySelector('span');
    assert.equal(label.textContent, alias);
    assert.equal(label.getAttribute('title'), alias + '\nfixture-model');
});

test('#780: single and multi-image slides own the same download and star controls', () => {
    const images = Array.from({length:2}, (_, i) => ({
        kind:'image', asset_id:`asset-${i}`, output_id:`output-${i}`, url:`/fixture/${i}.png`,
    }));
    for (const [status, count] of [['succeeded', 1], ['failed', 1], ['succeeded', 2]]) {
        const {card} = renderStatus(status, count, {outputs: images.slice(0, count)});
        const gallery = card.querySelector('.log-output-gallery');
        assert.equal(gallery.children.length, count);
        assert.equal(card.querySelectorAll('.log-output-preview').length, count === 1 ? 0 : count);
        gallery.children.forEach((cell, i) => {
            assert.ok(cell.matches('.log-media-card.is-image'));
            const star = cell.querySelector('.log-media-mark');
            assert.equal(star.parentNode, cell);
            assert.equal(star.dataset.historyMark, images[i].asset_id);
            assert.equal(cell.querySelector('.log-media-download-original').dataset.historyDownloadOriginal, String(i));
        });
    }
    assert.equal(historyCss.match(/\.log-media-card[^{\n]*:only-child[^{\n]*\.log-media-mark/g), null);
    assert.doesNotMatch(lastRule('.log-media-mark'), /position:\s*absolute/);
});

test('#780: single and multi-image stars clear the download and preview strip at both height thresholds', () => {
    const selector = '.log-media-card.is-image > .log-media-mark';
    const [normal, short, compact] = historyCss.split('@container history-gallery');
    const container = '.log-thumb-square:has(.log-media-card.is-image, > .log-output-preview-list)';
    assert.match(lastRule(container), /container:\s*history-gallery \/ size/);
    const px = rule => Object.fromEntries([...rule.matchAll(/\b(top|right|width|height):\s*(\d+)px/g)]
        .map(([, key, value]) => [key, Number(value)]));
    const buttons = historyCss.match(/\.log-media-download-original,\s*\.log-media-delete-original\s*\{([^}]+)}/);
    const download = {...px(buttons[1]), ...px(lastRule('.log-media-download-original'))};
    assert.deepEqual(download, {width:28, height:28, top:7, right:7});
    const size = px(lastRule('.log-media-mark'));
    assert.deepEqual(size, {width:26, height:26});
    assert.match(lastRule(selector, normal), /position:\s*absolute/);
    const stacked = px(lastRule(selector, normal));
    assert.deepEqual(stacked, {right:download.right, top:download.top + download.height + 6});
    assert.ok(stacked.top + size.height <= 101 - 5 - 25);
    assert.match(short, /\(height < 101px\)/);
    const adjacent = px(lastRule(selector, short));
    assert.deepEqual(adjacent, {right:download.right + download.width + 6, top:8});
    assert.ok(adjacent.top + size.height <= 69 - 5 - 25);
    assert.match(compact, /\(height < 69px\)/);
    const strip = lastRule('.log-output-preview-list', compact);
    assert.match(strip, /left:\s*42px/);
    assert.equal(px(strip).right, 74);
    assert.ok(adjacent.right + size.width <= px(strip).right);
    assert.ok(Math.max(adjacent.top + size.height, download.top + download.height) <= 46);
});

test('#780: marking and unmarking a slide updates its title and accessible name together', () => {
    const outputs = [0, 1].map(i => ({
        kind:'image', asset_id:'asset-' + i, output_id:'output-' + i, url:'/fixture/' + i + '.png',
    }));
    const {card, ctx} = renderStatus('succeeded', 2, {outputs});
    ctx.document.querySelectorAll = selector => card.querySelectorAll(selector);
    const stars = card.querySelectorAll('.log-media-mark');
    assert.equal(stars.length, 2);
    for (const star of stars) star.setAttribute('aria-label', star.getAttribute('title'));
    for (const marked of [true, false]) {
        ctx.setMarkedImage('asset-1', marked);
        const expected = ['标记这张图', marked ? '取消标记' : '标记这张图'];
        assert.deepEqual(stars.map(star => star.title), expected);
        assert.deepEqual(stars.map(star => star.getAttribute('aria-label')), expected);
    }
});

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
