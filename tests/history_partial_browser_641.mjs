import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import vm from 'node:vm';
import test from 'node:test';
import {createCanvasContext, evaluate} from './canvas_module_units/harness.mjs';

const {chromium} = createRequire(import.meta.url)(process.env.FIREFLY_PLAYWRIGHT || 'playwright');
const source = process.env.FIREFLY_HISTORY_LAYOUT_SOURCE || fileURLToPath(new URL('..', import.meta.url));
const read = file => readFileSync(path.join(source, 'static', file), 'utf8');
const css = ['studio-foundation.css', 'smart-canvas.css', 'canvas-result-retrieval.css'].map(file => read(`css/${file}`)).join('\n');

const statuses = ['succeeded', 'not_sent', 'failed', 'not_sent', 'failed'];
const records = [2, 3, 5].map(n => ({
    id:`history-${n}`, task_id:`project_img_${n}`, type:'online-image', result_node_id:`node-${n}`,
    status:'partial_failed', created_at:100, prompt:'生成提示词', reference_note:'参考图已准备',
    platform:'very-long-provider-id-045678', model:'very-long-registry-entry-for-the-provider-model',
    outputs:[{output_id:`output-${n}`, asset_id:'shared-asset', kind:'image', name:'fixture.png', width:1024, height:1024, url:'/fixture.png'}],
    candidate_outcomes:statuses.slice(0, n).map((status, candidate_index) => ({status, candidate_index, possible_charge:false})),
}));
const retry = {
    ...records[0], id:'retry-history', task_id:'project_img_retry', result_node_id:'node-2',
    status:'succeeded', idempotency_key:'retry:project_img_2',
};

function cards(repaired, lang){
    const {ctx} = createCanvasContext();
    const dictionary = {};
    ctx.window.StudioI18n = ctx.StudioI18n = {
        lang:() => lang, t:key => dictionary[key]?.[lang] || key,
        register:entries => Object.assign(dictionary, entries),
    };
    vm.runInContext(read('js/i18n/smart-canvas.js'), ctx);
    Object.assign(ctx, {
        copyMediaSizeFields:(_source, target) => target,
        imageForDisplay:item => item, imageResolutionLabel:() => '1024 × 1024', parseSizeValue:() => null,
        modelDisplayName:model => model,
        smartPreviewImgHtml:(_item, _size, attrs) => `<img ${attrs}>`, formatRunDuration:() => '0 s',
    });
    for(const name of ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-media-history.js']){
        vm.runInContext(read(`js/${name}`), ctx, {filename:name});
    }
    const history = repaired ? [retry, ...records] : records;
    evaluate(ctx, `canvas = ${JSON.stringify({id:'project', format:'firefly-canvas-v1', history})}`);
    return records.map((record, i) => ctx.smartHistoryLogCardHtml(record, i)).join('');
}

function measure(){
    const box = el => {
        const r = el.getBoundingClientRect();
        return {left:r.left, top:r.top, right:r.right, bottom:r.bottom};
    };
    const extendsOutside = (outer, inner) => {
        const epsilon = 1 / devicePixelRatio;
        return inner.top < outer.top - epsilon || inner.left < outer.left - epsilon
            || inner.bottom > outer.bottom + epsilon || inner.right > outer.right + epsilon;
    };
    return [...document.querySelectorAll('.log-item.partial')].map(card => {
        const reason = card.querySelector('.log-partial-reason');
        const badge = card.querySelector('.log-meta > .log-chip');
        const footer = box(card.querySelector('.log-buttons'));
        const clipping = [];
        for(const el of [badge, reason, ...reason.querySelectorAll('span')]){
            const bounds = box(el);
            if(el.scrollWidth > el.clientWidth || el.scrollHeight > el.clientHeight) clipping.push(`overflow: ${el.textContent.trim()} (${el.scrollWidth}×${el.scrollHeight} > ${el.clientWidth}×${el.clientHeight})`);
            if(bounds.bottom > footer.top) clipping.push(`footer: ${el.textContent.trim()}`);
            for(let p = el.parentElement; p && p !== card.parentElement; p = p.parentElement){
                if(getComputedStyle(p).overflow !== 'visible' && extendsOutside(box(p), bounds)) clipping.push(`ancestor ${p.className}: ${el.textContent.trim()}`);
            }
        }
        return {badge:badge.textContent, clipping};
    });
}

for(const theme of ['dark', 'light']){
    test(`#641 history partial cards: no clipped text in ${theme}`, async () => {
        const cases = [];
        const pages = new Map();
        for(const lang of ['zh', 'en']) for(const repaired of [false, true]){
            const fixture = `http://history-641.test/${lang}/${repaired ? 'repaired' : 'partial'}`;
            const classes = theme === 'dark' ? 'theme-dark studio-theme-dark' : '';
            pages.set(fixture, `<!doctype html><html lang="${lang}" class="${classes}"><meta charset="utf-8"><style>${css}</style><body><div id="shell"><section class="log-modal open"><div class="log-panel"><div class="log-list">${cards(repaired, lang)}</div></div></section></div></body></html>`);
            cases.push({lang, repaired, fixture});
        }
        const browser = await chromium.launch({channel:'chromium', headless:true,
            args:['--disable-background-networking', '--proxy-server=http://blocked.invalid:9',
                '--host-resolver-rules=MAP * ~NOTFOUND']});
        const scenes = [];
        try {
            const context = await browser.newContext({serviceWorkers:'block'});
            // Pages come only from the fixture table; the CSP keeps the packaged CSS from fetching anything else.
            await context.route('**/*', route => {
                const body = pages.get(route.request().url());
                return body === undefined ? route.abort() : route.fulfill({status:200, body,
                    contentType:'text/html; charset=utf-8',
                    headers:{'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'"}});
            });
            const page = await context.newPage();
            for(const {fixture} of cases){
                const response = await page.goto(fixture, {waitUntil:'load'});
                assert.ok(response.ok() && page.url() === fixture, 'Fixture navigation did not complete');
                const viewports = [];
                for(const [width, height] of [[1440, 900], [960, 600]]){
                    await page.setViewportSize({width, height});
                    viewports.push(await page.evaluate(measure));
                }
                scenes.push(viewports);
            }
        } finally {
            await browser.close();
        }
        assert.equal(scenes.length, cases.length);
        const failures = [];
        for(const [i, viewports] of scenes.entries()){
            const {lang, repaired} = cases[i];
            assert.equal(viewports.length, 2);
            for(const [size, results] of viewports.entries()){
                assert.equal(results.length, records.length);
                assert.deepEqual(results.map(r => r.badge.trim().split(' ').at(-1)), [repaired ? '2/2' : '1/2', '1/3', '1/5']);
                const mode = `${lang} / ${repaired ? 'repaired' : 'partial'} / ${size ? 'compact' : 'wide'}`;
                failures.push(...results.flatMap(r => r.clipping.map(entry => `${mode}: ${entry}`)));
            }
        }
        assert.deepEqual(failures, []);
    });
}
