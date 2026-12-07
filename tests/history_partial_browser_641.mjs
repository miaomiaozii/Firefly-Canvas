import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {once} from 'node:events';
import {readFileSync} from 'node:fs';
import {createServer} from 'node:http';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import vm from 'node:vm';
import test from 'node:test';
import {createCanvasContext, evaluate} from './canvas_module_units/harness.mjs';

const cli = process.platform === 'win32'
    ? path.join(process.env.LOCALAPPDATA || '', 'Tabbit', 'LocalAgent', 'bin', 'tabbit-cli.exe')
    : path.join(process.env.HOME || '', '.local', 'bin', 'tabbit-cli');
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

async function call(args, script){
    const proc = spawn(cli, args, {stdio:['pipe', 'pipe', 'pipe'], windowsHide:true, timeout:75000});
    let stdout = '', stderr = '';
    proc.stdout.setEncoding('utf8').on('data', chunk => {stdout += chunk;});
    proc.stderr.setEncoding('utf8').on('data', chunk => {stderr += chunk;});
    proc.stdin.on('error', () => {});
    proc.stdin.end(script);
    const [code] = await once(proc, 'close');
    assert.equal(code, 0, stderr.slice(-1000) || `Tabbit exited with ${code}`);
    return JSON.parse(stdout);
}

async function listen(server){
    for(let port = 3250; port < 3260; port++){
        try {
            server.listen({host:'127.0.0.1', port, exclusive:true});
            await once(server, 'listening');
            return `http://127.0.0.1:${port}`;
        } catch(error){
            if(error.code !== 'EADDRINUSE') throw error;
        }
    }
    throw Error('No private Tabbit fixture port available');
}

for(const theme of ['dark', 'light']){
    test(`#641 Tabbit history: no clipped text in ${theme}`, async () => {
        const token = randomUUID();
        const task = `FF #641 geometry ${theme} ${token}`;
        const cases = [];
        const pages = new Map();
        for(const lang of ['zh', 'en']) for(const repaired of [false, true]){
            const fixture = `/${token}/${lang}/${repaired ? 'repaired' : 'partial'}`;
            const classes = theme === 'dark' ? 'theme-dark studio-theme-dark' : '';
            pages.set(fixture, `<!doctype html><html lang="${lang}" class="${classes}"><meta charset="utf-8"><style>${css}</style><body><div id="shell"><section class="log-modal open"><div class="log-panel"><div class="log-list">${cards(repaired, lang)}</div></div></section></div></body></html>`);
            cases.push({lang, repaired, fixture});
        }
        const server = createServer((req, res) => {
            if(req.method !== 'GET' || !pages.has(req.url)) {res.writeHead(404).end(); return;}
            res.writeHead(200, {'Content-Type':'text/html; charset=utf-8',
                'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'"}).end(pages.get(req.url));
        });
        const base = await listen(server);
        try {
            let result;
            try {
                result = await call(['nodejs', '--task', task, '--request-id', token, '--group', '--timeout-ms', '60000'], `
                    const results = [];
                    for(const scene of ${JSON.stringify(cases)}) {
                        const url = ${JSON.stringify(base)} + scene.fixture;
                        const response = await page.goto(url, {waitUntil:'load'});
                        if(!response.ok() || page.url() !== url) throw Error('Fixture navigation did not complete');
                        const viewports = [];
                        for(const [width, height] of [[1440, 900], [960, 600]]) {
                            await page.setViewportSize({width, height});
                            await page.waitForFunction(({width, height}) => innerWidth === width && innerHeight === height, {width, height}, {timeout:5000});
                            viewports.push(await page.evaluate(${measure.toString()}));
                        }
                        results.push(viewports);
                    }
                    return results;
                `);
            } finally {
                const cleanup = await call(['finish', '--task', task, '--discard']);
                assert.equal(cleanup.finished, true, 'Tabbit did not confirm task cleanup');
                assert.ok(!cleanup.forcedCleanup, 'Tabbit cleanup was forced');
            }
            assert.equal(result.status, 'succeeded', JSON.stringify(result.error || result.status));
            const scenes = result.result.value;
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
        } finally {
            await new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
        }
    });
}
