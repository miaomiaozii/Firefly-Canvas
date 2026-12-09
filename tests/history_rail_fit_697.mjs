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

// #697：历史面板的卡片必须填满列表——同一行等高，下边留白与左、上留白一致；内容多的卡不裁按钮行。
// 页面用真实的样式表和真实的卡片 HTML 拼成，浏览器是 Tabbit；数字全部是相对量，不依赖字体的绝对字高。
const cli = process.platform === 'win32'
    ? path.join(process.env.LOCALAPPDATA || '', 'Tabbit', 'LocalAgent', 'bin', 'tabbit-cli.exe')
    : path.join(process.env.HOME || '', '.local', 'bin', 'tabbit-cli');
const source = process.env.FIREFLY_HISTORY_LAYOUT_SOURCE || fileURLToPath(new URL('..', import.meta.url));
const read = file => readFileSync(path.join(source, 'static', file), 'utf8');
const css = ['studio-foundation.css', 'smart-canvas.css', 'canvas-result-retrieval.css'].map(file => read(`css/${file}`)).join('\n');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');

const CANCEL_CHARGED = '任务已取消；仅停止本地取回，服务商可能已扣费。';
const output = n => ({output_id:`output-${n}`, asset_id:`asset-${n}`, kind:'image', name:`fixture-${n}.png`, url:'/fixture.png'});
const record = (id, patch) => ({
    id, task_id:'project_img_291b1aa755214a6ab166544d61372759', type:'online-image', status:'succeeded',
    created_at:Date.UTC(2026, 11, 9, 9, 35, 53), prompt:'以@1中的花园工具架为唯一产品结构，生成一张白底产品参考图',
    params:{resolution:'4k'}, platform:'soon', model:'gemini-nano-banana-3', outputs:[output(1), output(2)], ...patch,
});
// 前三张是成功卡的三种常见形态：nb3 是用户最常用的组合（服务商 soon、原始模型名、4K、输出 2，芯片折两行），
// mapped 的芯片只占一行，long 的模型名更长。其余是内容多的卡。
const records = [
    record('nb3', {}),
    record('mapped', {platform:'comfly', model:'gemini-3.1-flash-image-preview', outputs:[output(1)]}),
    record('long', {platform:'comfly', model:'gemini-3.1-flash-image-preview-4k', outputs:[output(1)]}),
    record('failed', {status:'failed', outputs:[], model:'gemini-3.1-flash-image-preview-4k',
        error:'服务商返回 502：上游图像服务暂时不可用，请稍后重试。如果多次出现，请检查服务商状态。'}),
    record('partial', {status:'partial_failed', outputs:[output(1)], model:'gemini-3.1-flash-image-preview-4k',
        candidate_outcomes:[{status:'succeeded', candidate_index:0}, {status:'failed', candidate_index:1, possible_charge:false, reason:'上游超时'},
            {status:'not_sent', candidate_index:2, possible_charge:false}]}),
    record('cancelled-warn', {status:'cancelled', outputs:[], model:'gemini-3.1-flash-image-preview-4k', error:CANCEL_CHARGED}),
    record('cancelled-plain', {status:'cancelled', outputs:[], model:'gemini-3.1-flash-image-preview-4k', error:''}),
];

function cards(lang){
    const {ctx} = createCanvasContext();
    const dictionary = {};
    ctx.window.StudioI18n = ctx.StudioI18n = {
        lang:() => lang, t:key => dictionary[key]?.[lang] || key,
        register:entries => Object.assign(dictionary, entries),
    };
    for(const name of ['common.js', 'canvas.js', 'smart-canvas.js']) vm.runInContext(read(`js/i18n/${name}`), ctx, {filename:name});
    Object.assign(ctx, {
        apiProviders:[],
        copyMediaSizeFields:(_source, target) => target,
        imageForDisplay:item => item, imageResolutionLabel:() => '', parseSizeValue:() => null,
        modelDisplayName:(_provider, model) => model === 'gemini-3.1-flash-image-preview' ? 'Nano Banana 2' : String(model),
        smartPreviewImgHtml:(_item, _size, attrs) => `<img src="/fixture.png" ${attrs}>`, formatRunDuration:() => '55 s',
    });
    for(const name of ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-media-history.js']){
        vm.runInContext(read(`js/${name}`), ctx, {filename:name});
    }
    evaluate(ctx, `canvas = ${JSON.stringify({id:'project', format:'firefly-canvas-v1', history:records})}`);
    return records.map((item, i) => ctx.smartHistoryLogCardHtml(item, i)).join('');
}

function measure(){
    const n = value => +value.toFixed(2);
    const list = document.getElementById('smartHistoryList');
    const panel = list.closest('.log-panel');
    const modal = document.getElementById('smartHistoryModal');
    const listBox = list.getBoundingClientRect();
    const style = getComputedStyle(list);
    const padding = {top:parseFloat(style.paddingTop), bottom:parseFloat(style.paddingBottom), left:parseFloat(style.paddingLeft)};
    const items = [...list.querySelectorAll('.log-item')];
    const first = items[0].getBoundingClientRect();
    const rows = items.map(card => {
        const box = card.getBoundingClientRect();
        const main = card.querySelector('.log-main');
        const buttons = card.querySelector('.log-buttons');
        const thumb = card.querySelector('.log-thumb-square').getBoundingClientRect();
        const clipped = [];
        if(card.scrollHeight - card.clientHeight > 1) clipped.push(`card ${n(card.scrollHeight - card.clientHeight)}`);
        if(main.scrollHeight - main.clientHeight > 1) clipped.push(`main ${n(main.scrollHeight - main.clientHeight)}`);
        const reason = card.querySelector('.log-partial-reason');
        if(reason && reason.getBoundingClientRect().bottom > buttons.getBoundingClientRect().top + 0.5) clipped.push('reason over buttons');
        for(const el of main.children){
            if(el.getBoundingClientRect().bottom > buttons.getBoundingClientRect().top + 0.5 && !el.matches('.log-buttons')) clipped.push(`${el.className} over buttons`);
        }
        const bar = buttons.getBoundingClientRect();
        const inside = [...buttons.querySelectorAll('button')].every(button => {
            const q = button.getBoundingClientRect();
            return q.top >= box.top - 0.5 && q.bottom <= box.bottom + 0.5;
        });
        const part = selector => { const el = card.querySelector(selector); return el ? n(el.getBoundingClientRect().height) : 0; };
        return {id:card.dataset.canvasHistoryId, parts:{meta:part('.log-meta'), sub:part('.log-subline'), prompt:part('.log-prompt-preview'), main:part('.log-main'), error:part('.log-error')},
            h:n(box.height), top:n(box.top), bottom:n(box.bottom), thumbH:n(thumb.height),
            buttonsBottomGap:n(box.bottom - bar.bottom), buttonsInside:inside, clipped};
    });
    return {viewport:[innerWidth, innerHeight], modalH:n(modal.getBoundingClientRect().height), panelBottom:n(panel.getBoundingClientRect().bottom),
        listBottom:n(listBox.bottom), listClient:[list.clientWidth, list.clientHeight], listScroll:[list.scrollWidth, list.scrollHeight], padding,
        gapBottom:n(listBox.bottom - Math.max(...rows.map(r => r.bottom))), gapTop:n(first.top - listBox.top), gapLeft:n(first.left - listBox.left),
        rows};
}

async function call(args, script){
    const proc = spawn(cli, args, {stdio:['pipe', 'pipe', 'pipe'], windowsHide:true, timeout:120000});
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
    for(let port = 3260; port < 3270; port++){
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

// 宽屏、窄屏（≤759px，内边距 12px）、矮视口（面板高度被 100dvh - 32px 压低，缩略图必须让位）。
const viewports = [[1440, 900], [700, 800], [1280, 360]];
const head = '<div class="log-head"><div class="log-heading"><div class="log-title">生成历史</div><div class="log-hint">查看原图与提示词</div></div>'
    + '<div class="log-head-actions"><button class="preview-icon-btn" type="button">折叠</button><button class="preview-icon-btn" type="button">关闭</button></div></div>';

for(const theme of ['dark', 'light']){
    test(`#697 Tabbit history rail: cards fill the list in ${theme}`, async () => {
        const token = randomUUID();
        const task = `FF #697 rail ${theme} ${token}`;
        const fixture = `/${token}/page`;
        const classes = theme === 'dark' ? 'theme-dark studio-theme-dark' : '';
        const page = `<!doctype html><html lang="zh-CN" data-studio-scale="off" class="${classes}"><meta charset="utf-8"><style>${css}</style><body><div id="shell"><div id="smartHistoryModal" class="log-modal history-drawer open"><div class="log-panel">${head}<div id="smartHistoryList" class="log-list">${cards('zh')}</div></div></div></div></body></html>`;
        const server = createServer((req, res) => {
            if(req.method === 'GET' && req.url === '/fixture.png'){res.writeHead(200, {'Content-Type':'image/png'}).end(PNG); return;}
            if(req.method !== 'GET' || req.url !== fixture){res.writeHead(404).end(); return;}
            res.writeHead(200, {'Content-Type':'text/html; charset=utf-8',
                'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; img-src 'self'"}).end(page);
        });
        const base = await listen(server);
        try {
            let result;
            try {
                result = await call(['nodejs', '--task', task, '--request-id', token, '--group', '--timeout-ms', '90000'], `
                    const url = ${JSON.stringify(base + fixture)};
                    const response = await page.goto(url, {waitUntil:'load'});
                    if(!response.ok() || page.url() !== url) throw Error('Fixture navigation did not complete');
                    const results = [];
                    for(const [width, height] of ${JSON.stringify(viewports)}) {
                        await page.setViewportSize({width, height});
                        await page.waitForFunction(({width, height}) => innerWidth === width && innerHeight === height, {width, height}, {timeout:5000});
                        await page.waitForTimeout(200);
                        results.push(await page.evaluate(${measure.toString()}));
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
            assert.equal(scenes.length, viewports.length);
            const failures = [];
            for(const [i, scene] of scenes.entries()){
                const mode = `${viewports[i].join('x')}`;
                const heights = scene.rows.map(r => r.h);
                if(Math.max(...heights) - Math.min(...heights) > 0.5) failures.push(`${mode}: cards in one row differ in height ${JSON.stringify(scene.rows.map(r => [r.id, r.h]))}`);
                const content = scene.listClient[1] - scene.padding.top - scene.padding.bottom;
                if(Math.abs(Math.max(...heights) - content) > 1) failures.push(`${mode}: cards ${Math.max(...heights)} do not fill the list content ${content}`);
                if(Math.abs(scene.gapBottom - scene.gapLeft) > 1 || Math.abs(scene.gapTop - scene.gapLeft) > 1) {
                    failures.push(`${mode}: gaps differ, bottom ${scene.gapBottom} top ${scene.gapTop} left ${scene.gapLeft}`);
                }
                if(scene.listScroll[1] - scene.listClient[1] > 1) failures.push(`${mode}: list scrolls vertically by ${scene.listScroll[1] - scene.listClient[1]}`);
                for(const row of scene.rows){
                    if(row.clipped.length) failures.push(`${mode}: ${row.id} clips ${row.clipped.join(', ')}`);
                    if(!row.buttonsInside) failures.push(`${mode}: ${row.id} buttons leave the card`);
                }
                const gaps = scene.rows.map(r => r.buttonsBottomGap);
                if(Math.max(...gaps) - Math.min(...gaps) > 0.5) failures.push(`${mode}: button rows are not aligned at the card bottom ${JSON.stringify(scene.rows.map(r => [r.id, r.buttonsBottomGap]))}`);
            }
            // 宽屏下：最常见的卡（nb3，芯片折两行）和芯片一行的卡缩略图不让位、仍是 168px；
            // 芯片折更多行的卡由缩略图让出差额（≥100px，远高于 48px 下限），按钮行上面已断言不裁。
            const wide = scenes[0];
            for(const id of ['nb3', 'mapped']){
                const row = wide.rows.find(r => r.id === id);
                if(row.thumbH < 167.5) failures.push(`wide: ${id} thumbnail gave way (${row.thumbH}px)`);
            }
            const tall = wide.rows.find(r => r.id === 'long');
            if(tall.thumbH < 100 || tall.thumbH >= 167.5) failures.push(`wide: long thumbnail should give way by the overflow only (${tall.thumbH}px)`);
            assert.deepEqual(failures, []);
        } finally {
            await new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
        }
    });
}
