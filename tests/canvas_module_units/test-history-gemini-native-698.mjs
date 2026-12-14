import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {evaluate, loadModules} from './harness.mjs';
import {editor, event} from './smart-human-handlers-harness-392.mjs';
import {Element} from './history-dom-493.mjs';

function detailHarness(history, locale='zh', setupHarness){
    const {ctx, harness} = editor([], setupHarness);
    const catalog = {};
    ctx.StudioI18n = {register: entries => Object.assign(catalog, entries), t: key => catalog[key]?.[locale] ?? key, lang: () => locale};
    evaluate(ctx, readFileSync(new URL('../../static/js/i18n/smart-canvas.js', import.meta.url), 'utf8'));
    ctx.document.createElement = tag => {
        const box = new Element(tag);
        const markup = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
        Object.defineProperty(box, 'innerHTML', {...markup, set(html){
            markup.set.call(this, html);
            const bind = el => {
                Object.defineProperties(el, {
                    dataset: {value: el.dataset},
                    disabled: {get: () => el.hasAttribute('disabled'), set: value => value ? el.setAttribute('disabled', '') : el.removeAttribute('disabled')},
                });
                el.children.forEach(bind);
            };
            this.children.forEach(bind);
        }});
        return box;
    };
    ctx.document.getElementById = id => ctx.document.body.children.find(el => el.id === id) || null;
    evaluate(ctx, `canvas.history=hydrateProjectMediaReferences(${JSON.stringify(history)})`);
    const open = (log, index=0) => {
        ctx.openSmartHistoryDetail({historyId:log.id, url:log.outputs[index].url, outputIndex:index});
        return ctx.document.getElementById('smartHistoryLightbox');
    };
    return {ctx, harness, open};
}

const output = (id, natural_w, natural_h, extra={}) => ({
    output_id:id, url:`/output/${id}.png`, kind:'image', natural_w, natural_h, ...extra,
});
const nativeRecord = (id, outputs, aspectRatio='16:9', imageSize='4K') => ({
    id, type:'online-image', status:'succeeded',
    request:{provider_id:'soon', model:'nano-banana-pro', aspect_ratio:'1:1', resolution:'2k', size:'2048x2048'},
    gemini_image_config:{aspectRatio, imageSize}, outputs,
});

function sizeMeta(box){
    const row = box.querySelector('.smart-log-detail-geometry');
    assert.ok(row, 'geometry belongs to the existing generation detail');
    return {
        hidden: row.hidden,
        request: row.querySelector('.smart-log-detail-requested-size').textContent,
        actual: row.querySelector('.smart-log-detail-actual-size').textContent,
        warning: row.querySelector('.smart-log-detail-size-warning'),
    };
}

test('#698: history detail follows each native output and distinguishes true drift from normal rounding', () => {
    const log = nativeRecord('native', [
        output('nominal', 5504, 3072),
        output('low-tier', 2752, 1536),
        output('wrong-ratio', 4096, 4096),
        output('both', 1024, 1024),
    ]);
    const {ctx, open} = detailHarness([log]);
    const saved = evaluate(ctx, 'JSON.stringify(canvas.history)');
    const box = open(log);
    const choices = box.querySelectorAll('.smart-log-detail-output');
    assert.equal(sizeMeta(box).hidden, false);
    assert.equal(sizeMeta(box).request, '请求：16:9 · 4K');
    assert.equal(sizeMeta(box).actual, '实际：5504 × 3072 像素');
    assert.equal(sizeMeta(box).warning.hidden, true);

    choices[1].onclick(event(choices[1]));
    assert.equal(sizeMeta(box).actual, '实际：2752 × 1536 像素');
    assert.equal(sizeMeta(box).warning.hidden, false);
    assert.match(sizeMeta(box).warning.textContent, /分辨率档位/);
    assert.doesNotMatch(sizeMeta(box).warning.textContent, /比例/);

    choices[2].onclick(event(choices[2]));
    assert.equal(sizeMeta(box).actual, '实际：4096 × 4096 像素');
    assert.equal(sizeMeta(box).warning.hidden, false);
    assert.match(sizeMeta(box).warning.textContent, /比例/);
    assert.doesNotMatch(sizeMeta(box).warning.textContent, /分辨率档位/);

    choices[3].onclick(event(choices[3]));
    assert.equal(sizeMeta(box).warning.hidden, false);
    assert.match(sizeMeta(box).warning.textContent, /比例.*分辨率档位/);
    choices[0].onclick(event(choices[0]));
    assert.equal(sizeMeta(box).warning.hidden, true);
    assert.equal(evaluate(ctx, 'JSON.stringify(canvas.history)'), saved);
});

test('#698: no fabricated hint for older/other routes, unavailable pixel sizes or a reused dialog', () => {
    const log = nativeRecord('native', [output('mismatch', 1024, 1024)]);
    const {gemini_image_config, ...legacy} = {...log, id:'legacy'};
    const other = {...legacy, id:'other', request:{...legacy.request, provider_id:'other', model:'gemini-3-pro-image'}};
    const unknown = nativeRecord('unknown', [output('no-pixels', undefined, undefined, {width:1024, height:1024})]);
    const malformed = nativeRecord('malformed', [output('bad-pixels', -1, 0)]);
    const {ctx, open} = detailHarness([log, legacy, other, unknown, malformed]);
    const box = open(log);
    assert.equal(sizeMeta(box).warning.hidden, false);
    box.querySelector('.smart-log-detail-image').naturalWidth = 1024;
    box.querySelector('.smart-log-detail-image').naturalHeight = 1024;
    for(const record of [legacy, other, unknown, malformed]){
        assert.equal(open(record), box);
        assert.equal(sizeMeta(box).hidden, true, record.id);
        assert.equal(sizeMeta(box).warning.hidden, true, record.id);
    }
    ctx.openSmartHistoryDetail({url:'/output/manual.png'});
    assert.equal(sizeMeta(box).hidden, true);
});

test('#698: recovered panoramic output stays in its requested tier despite its long edge', () => {
    const recovered = nativeRecord('recovered', [output('panoramic', 6144, 768), output('higher-tier', 12288, 1536)], '8:1', '2K');
    const {open} = detailHarness([JSON.parse(JSON.stringify(recovered))], 'en');
    const box = open(recovered);
    assert.equal(sizeMeta(box).request, 'Requested: 8:1 · 2K');
    assert.equal(sizeMeta(box).actual, 'Actual: 6144 × 768 px');
    assert.equal(sizeMeta(box).warning.hidden, true);
    const higher = box.querySelectorAll('.smart-log-detail-output')[1];
    higher.onclick(event(higher));
    assert.equal(sizeMeta(box).warning.hidden, false);
    assert.match(sizeMeta(box).warning.textContent, /resolution tier/);
});

const original = '/api/project-library/unit-392/media/b4-jpeg';
const b4 = {
    ...nativeRecord('nb3-b4', [output('b4', 8192, 8192, {url:original, asset_id:'b4-jpeg', mime_type:'image/jpeg'})], '1:1', '8K'),
    request:{provider_id:'soon', model:'gemini-nano-banana-3', aspect_ratio:'1:1', resolution:'8k', size:'8192x8192'},
};

test('#701: B4 history chip and thumbnail title show 8K and actual pixels', () => {
    const {ctx} = detailHarness([b4]);
    const card = new Element();
    card.innerHTML = ctx.smartHistoryLogCardHtml(evaluate(ctx, 'canvas.history[0]'), 0);
    assert.ok(card.querySelector('.resolution-chip'), 'history card shows the tier');
    assert.equal(card.querySelector('.resolution-chip').textContent, '8K');
    assert.equal(card.querySelector('.log-history-image').getAttribute('title'), '8192 x 8192');
    assert.equal(ctx.smartHistoryResolutionTier({request:{size:'8192x8192'}}), '8K');
    assert.equal(ctx.smartHistoryResolutionTier({}, b4.outputs), '8K');
    assert.equal(ctx.smartHistoryResolutionTier({gemini_image_config:{imageSize:'2K'}}, b4.outputs), '2K');
});

test('#701: B4 #698 details show requested 1:1 · 8K and actual 8192 × 8192 without drift', () => {
    const {open} = detailHarness([b4]);
    const info = sizeMeta(open(b4));
    assert.equal(info.hidden, false);
    assert.equal(info.request, '请求：1:1 · 8K');
    assert.equal(info.actual, '实际：8192 × 8192 像素');
    assert.equal(info.warning.hidden, true);
});

const formatLog = {
    ...b4,
    id:'nb3-formats',
    request:{...b4.request, output_format:'png'},
    outputs:[
        {...b4.outputs[0], output_id:'jpeg-returned', requested_format:'png', actual_format:'jpeg'},
        output('png-returned', 8192, 8192, {asset_id:'future-png', requested_format:'png', actual_format:'png'}),
        {...b4.outputs[0], output_id:'jpeg-legacy'},
    ],
};
const warningCopy = '上游返回的是 JPEG（你选的是 PNG）。soon 原生通道目前通常返回 JPEG，需要 PNG 请改用 Nano Banana 3（Runware 通道）。';

test('#705 #782: single, active and batch previews report verified warnings to the node, not over its images', () => {
    const {ctx} = detailHarness([formatLog]);
    loadModules(ctx, ['canvas-node-ops.js','canvas-agent-tui.js']);
    ctx.MEDIA_GROUP_MAX_VISIBLE_ROWS = 2;
    const saved = evaluate(ctx, 'canvas.history[0]');
    const node = {id:'result',type:'smart-image',images:[saved.outputs[0]]};
    const state = {body:'media',actions:{recoveries:[]}};
    for(const [input, layout, view] of [
        [node, {width:260,height:260}, state],
        [{...node,pending:2}, {}, {...state,body:'generating',progress:{}}],
        [{...node,images:saved.outputs}, {cols:3,rows:1,thumb:192,gridHeight:144,naturalBatch:true}, state],
    ]){
        const card = new Element(), slots = [];
        card.innerHTML = ctx.nodeBodyHtml(input, layout, view, slots);
        assert.ok(card.querySelector('[data-output-id="jpeg-returned"]'));
        assert.equal(card.querySelector('.image-format-warning'), null);
        assert.equal(ctx.imageFormatWarnings(slots), '第 1 张：' + warningCopy);
    }
});

test('#782: history count and media are clear; keyboard, click and hover share an ordinal warning and the reference note', () => {
    const log = {...formatLog, reference_note:'Ref <caption> & "test"'};
    const rail = new Element();
    const {ctx} = detailHarness([log], 'zh', harness => harness.elementsById.set('smartHistoryList', rail));
    const saved = evaluate(ctx, 'canvas.history[0]');
    rail.innerHTML = ctx.smartHistoryLogCardHtml(saved, 0);
    const meta = rail.querySelector('.log-meta');
    assert.equal(rail.querySelectorAll('.log-state-dot').length, 1);
    assert.equal(rail.querySelector('.image-format-warning'), null);
    for(const id of ['jpeg-returned','png-returned','jpeg-legacy']){
        assert.ok(rail.querySelector(`[data-output-id="${id}"]`));
    }
    const dot = meta.querySelector('button.log-state-dot');
    const label = '第 1 张：' + warningCopy + '\n' + log.reference_note;
    assert.equal(dot.getAttribute('aria-label'), label);
    assert.equal(dot.getAttribute('title'), label);
    assert.equal(dot.dataset.stateDotTone, 'format');
    const opened = [];
    ctx.openLongContentReader = options => opened.push(options);
    ctx.bindLongContentHistoryTriggers();
    dot.onclick(event(dot));
    for(const key of ['Enter',' ']) dot.onkeydown({...event(dot),key});
    assert.deepEqual(opened.map(entry=>entry.text), [label,label,label]);
    const uncertain = {...saved,status:'failed',submission_unknown:true};
    rail.innerHTML = ctx.smartHistoryLogCardHtml(uncertain, 0);
    const charged = rail.querySelector('button.log-state-dot');
    assert.equal(charged.dataset.stateDotTone, 'charged');
    assert.equal(charged.getAttribute('title'), ctx.tr('smart.submissionUnconfirmed') + '\n' + label);
    rail.innerHTML = ctx.smartHistoryLogCardHtml({...saved,reference_note:'',outputs:saved.outputs.slice(1)}, 0);
    assert.equal(rail.querySelector('.log-state-dot'), null);
});

test('#705: history detail updates the localized mismatch warning as the selected output changes', () => {
    const log = {...formatLog, outputs:[...formatLog.outputs,
        output('webp-request', 8192, 8192, {asset_id:'webp-fallback', requested_format:'webp', actual_format:'jpeg'}),
        output('not-an-asset', 8192, 8192, {requested_format:'png', actual_format:'jpeg'}),
        output('png-mismatch', 8192, 8192, {asset_id:'other-format', requested_format:'webp', actual_format:'png'}),
    ]};
    const {open} = detailHarness([log], 'en');
    const box = open(log);
    const warning = box.querySelector('.smart-log-detail-format-warning');
    assert.ok(warning);
    assert.match(warning.textContent, /returned JPEG.*requested PNG.*use Nano Banana 3 \(Runware\)/);
    assert.equal(warning.hidden, false);
    const buttons = box.querySelectorAll('.smart-log-detail-output');
    for(const index of [1,2,4]){
        buttons[index].onclick(event(buttons[index]));
        assert.equal(warning.hidden, true, `output ${index}`);
        assert.equal(warning.textContent, '');
    }
    buttons[3].onclick(event(buttons[3]));
    assert.equal(warning.hidden, false);
    assert.match(warning.textContent, /returned JPEG.*requested WebP.*For WebP/);
    buttons[5].onclick(event(buttons[5]));
    assert.equal(warning.hidden, false);
    assert.match(warning.textContent, /returned PNG.*requested WebP/);
    assert.doesNotMatch(warning.textContent, /Runware/);
});

function watchMedia(el, requests){
    const listeners = new Map();
    Object.defineProperties(el, {
        dataset:{value:el.dataset}, isConnected:{value:true},
        src:{get:() => el.getAttribute('src'), set(value){
            el.setAttribute('src', value);
            if(value) requests.push(value);
        }},
    });
    el.classList.contains = name => el.matches(`.${name}`);
    el.addEventListener = (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]);
    el.fire = (type, extra) => (listeners.get(type) || []).forEach(fn => fn(event(el, extra)));
    return el;
}

function useMediaSelectors(root, image){
    const select = root.querySelectorAll.bind(root);
    root.querySelectorAll = selector => {
        if(selector === 'img[data-preview-src][data-original-src]:not([data-preview-fallback-bound])'){
            return image.dataset.previewFallbackBound ? [] : [image];
        }
        if(selector === '.image-node img,.image-node video') return [image];
        return select(selector);
    };
}

function b4Canvas(item=b4.outputs[0]){
    const {ctx, harness} = detailHarness([b4]);
    loadModules(ctx, ['canvas-agent-tui.js']);
    const source = readFileSync(new URL('../../static/js/smart-canvas.js', import.meta.url), 'utf8');
    const requests = [];
    const view = new Element();
    view.innerHTML = `<article class="image-node" data-id="nb3"><div class="image-wrap" data-image-index="0">${ctx.singleMediaHtml(item, 400, 400)}</div></article>`;
    const node = watchMedia(view.querySelector('.image-node'), requests);
    const wrap = watchMedia(node.querySelector('.image-wrap'), requests);
    const image = watchMedia(wrap.querySelector('img'), requests);
    useMediaSelectors(view, image);
    Object.assign(ctx, {
        world:view, promptNodeFlowView:{mode:'manual'},
        Image:class {set src(url){ requests.push(url); this.onload?.(); }},
    });
    evaluate(ctx, `${source.slice(source.indexOf('const SMART_SELECTED_HIGH_RES_DELAY'), source.indexOf('function preloadSmartSelectedHighRes'))}
        let imageClickTimer = null, suppressImageClickUntil = 0;
        canvasState.nodes = [{id:'nb3', type:'image', images:[${JSON.stringify(item)}]}];
        canvasState.selectedId = 'nb3';
    `);
    return {ctx, harness, image, wrap, requests};
}

test('#701: an ordinary 4K node retains the existing selected-original upgrade', async () => {
    const {ctx, harness, image, requests} = b4Canvas({...b4.outputs[0], natural_w:4096, natural_h:4096});
    ctx.syncSmartSelectedImageResolution();
    for(const timer of harness.timers.filter(timer => !timer.cancelled)) await timer.fn();
    assert.ok(requests.includes(original));
    assert.equal(image.src, original);
});

test('#701: selecting the B4 node stays on its bounded preview; double-click uses existing original detail', async () => {
    const {ctx, harness, image, wrap, requests} = b4Canvas();
    assert.match(image.src, /\/preview\?w=(?:256|512|1024)$/);
    ctx.syncSmartSelectedImageResolution();
    for(const timer of harness.timers.filter(timer => !timer.cancelled)) await timer.fn();
    assert.deepEqual(requests, [], 'node selection must not preload the original');
    assert.match(image.src, /\/preview\?/);
    ctx.bindNodeEvents();
    wrap.fire('dblclick', {target:image, stopImmediatePropagation(){}});
    const box = ctx.document.getElementById('smartHistoryLightbox');
    assert.equal(box.querySelector('.smart-log-detail-image').src, original);
    assert.match(image.src, /\/preview\?/);
});

test('#701: neither failed B4 preview nor dimension probe fall back to the full original', () => {
    const {ctx, image, requests} = b4Canvas();
    ctx.bindSmartPreviewImageFallbacks(ctx.world);
    ctx.measureSmartNodeImages();
    image.fire('error');
    assert.deepEqual(requests, [], 'broken preview must not fetch or measure the 8K original');
});

test('#701: history thumbnail stays on the preview; double tap opens the existing original', () => {
    const {ctx} = detailHarness([b4]);
    const card = new Element();
    card.innerHTML = ctx.smartHistoryLogCardHtml(evaluate(ctx, 'canvas.history[0]'), 0);
    const requests = [];
    const thumb = watchMedia(card.querySelector('.log-history-image'), requests);
    useMediaSelectors(card, thumb);
    assert.equal(thumb.src, `${original}/preview?w=512`);
    ctx.bindSmartPreviewImageFallbacks(card);
    thumb.fire('error');
    assert.deepEqual(requests, [], 'broken history thumb must not fetch the original');
    ctx.handleSmartHistoryTap(thumb, b4.id, 0, 20, 20);
    assert.equal(ctx.document.getElementById('smartHistoryLightbox'), null);
    ctx.handleSmartHistoryTap(thumb, b4.id, 0, 20, 20);
    const box = ctx.document.getElementById('smartHistoryLightbox');
    assert.equal(box.querySelector('.smart-log-detail-image').src, original);
    assert.equal(thumb.src, `${original}/preview?w=512`);
});
