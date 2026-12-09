import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {evaluate} from './harness.mjs';
import {editor, event} from './smart-human-handlers-harness-392.mjs';
import {Element} from './history-dom-493.mjs';

function detailHarness(history, locale='zh'){
    const {ctx} = editor([]);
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
    return {ctx, open};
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
