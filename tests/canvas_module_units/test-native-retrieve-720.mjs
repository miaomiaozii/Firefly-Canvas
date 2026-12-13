// #720: 网关超时后的取回仍占「模型生成」那一格进度；取回成功的图带角标，便于和服务商用量对账。
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations, editor} from './smart-human-handlers-harness-392.mjs';

const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const tasks = readFileSync(path.join(JS_DIR, 'canvas-generation-tasks.js'), 'utf8');
const css = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');

function fixture(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-core.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    evaluate(ctx, `${source.match(/const GENERATION_PROGRESS_PHASES = \[[\s\S]*?\n\];/)[0]}
        ${declarations('smart-canvas.js')}
        ${tasks.match(/function shouldShowImageFailureConfirmation\(failure\)\{[\s\S]*?\n\}/)[0]}`);
    return ctx;
}

test('retrieving shares the model-generating slot and only swaps the label', () => {
    const ctx = fixture();
    const generating = ctx.generationPhaseInfo('provider_generating');
    const retrieving = ctx.generationPhaseInfo('retrieving');
    assert.equal(retrieving.index, generating.index);
    assert.ok(retrieving.index > 0);
    assert.notEqual(retrieving.label, generating.label);
    assert.match(retrieving.label, /任务号|task ID/);
    assert.equal(ctx.generationPhaseInfo('unknown-phase').index, -1);
});

test('#711: node and history show received bytes, but only a declared length gives a percentage', () => {
    const {ctx} = editor([]);
    for(const bytes_total of [0, 8 * 1024 * 1024]){
        const progress = {phase:'receiving', label:'接收结果', native_response:true, bytes_done:2 * 1024 * 1024, bytes_total};
        const node = ctx.generationPlaceholderHtml({}, 1, false, progress);
        const card = ctx.smartHistoryLogCardHtml({id:'native', status:'pending', progress}, 0);
        for(const html of [node, card]){
            const copy = html.split('class="generation-stage-copy">')[1].split('</div>')[0];
            assert.match(copy, /接收结果/);
            assert.match(copy, /2\.0 MB/);
            if(bytes_total) assert.match(copy, /25%/);
            else assert.doesNotMatch(copy, /%| \/ /);
        }
    }
});

function receivingEditor(){
    const {ctx} = editor([]);
    loadModules(ctx, ['i18n-core.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    return ctx;
}

test('#771: native estimates add a capped hint below the bytes, not a seventh stage or a percentage', () => {
    const ctx = receivingEditor();
    const mb = 1024 * 1024;
    for(const [done, estimate, total, text, width] of [
        [2, 0, 0, '2.0 MB', null],
        [2, 35, 8, '2.0 MB · 25%', null],
        [5.2, 35, 0, '已收 5.2 MB / 约 35 MB', 100 * 5.2 / 35],
        [34, 35, 0, '已收 34 MB / 约 35 MB', 95],
        [35, 35, 0, '已收 35 MB / 约 35 MB', 95],
        [36, 35, 0, '已收 36 MB', 95]
    ]){
        const progress = {phase:'receiving', label:'接收结果', native_response:true, bytes_done:Math.round(done * mb),
            bytes_total:total * mb, estimated_bytes:estimate ? estimate * mb : undefined};
        const node = ctx.generationPlaceholderHtml({}, 1, false, progress);
        const card = ctx.smartHistoryLogCardHtml({id:'native', status:'pending', progress}, 0);
        for(const html of [node, card]){
            assert.equal(html.match(/data-stage="/g).length, 6);
            const copy = html.split('class="generation-stage-copy">')[1].split('</div>')[0];
            assert.equal(copy.replace(/<[^>]*>/g, ''), '接收结果' + text);
            const fill = copy.match(/class="receive-estimate-fill"[^>]*style="width:([\d.]+)%/);
            if(width === null) assert.doesNotMatch(copy, /receive-estimate/);
            else assert.ok(fill && Math.abs(Number(fill[1]) - width) < 0.001, copy);
        }
    }
});

test('#771: a saved sibling keeps the batch estimate visible without multiplying it again', () => {
    const ctx = receivingEditor();
    const phases = ['completed', 'receiving'];
    const log = {id:'batch', status:'running', outputs:[{url:'/offline/first.png'}]};
    const bytes = {bytes_done:5 * 1024 * 1024, bytes_total:0, estimated_bytes:20 * 1024 * 1024};
    for(const task of [{phase:'receiving', native_response:true}, {phase:'saving', phase_index:5}]){
        const progress = {...task, ...bytes, candidate_phases:phases};
        const node = ctx.generationPlaceholderHtml({}, 2, false, progress, [], phases);
        const footer = node.split('class="batch-statusbar-stage">')[1];
        assert.match(footer, /data-phase="receiving"/);
        const card = ctx.smartHistoryLogCardHtml({...log, progress}, 0);
        assert.match(card, /log-output-gallery/);
        for(const html of [footer, card]){
            assert.match(html.replace(/<[^>]*>/g, ''), /已收 5\.0 MB \/ 约 20 MB/);
            assert.match(html, /class="receive-estimate-fill"[^>]*style="width:25%/);
        }
        for(const status of ['failed', 'cancelled']){
            const terminal = ctx.smartHistoryLogCardHtml({...log, progress, status, outputs:[]}, 0);
            assert.doesNotMatch(terminal, /receive-estimate|已收/);
        }
    }
    for(const task of [
        {phase:'saving', candidate_phases:['completed', 'saving']},
        {phase:'receiving', candidate_phases:['receiving']},
        {phase:'retrieving', candidate_phases:phases},
        {phase:'saving', candidate_phases:phases, bytes_total:10 * 1024 * 1024},
        {phase:'saving', candidate_phases:phases, failed:true}
    ]){
        const card = ctx.smartHistoryLogCardHtml({...log, progress:{...bytes, ...task}}, 0);
        assert.doesNotMatch(card, /receive-estimate|已收/);
    }
});

test('#733: the batch footer shows the unfinished upload even after another candidate was saved', () => {
    const ctx = fixture();
    loadModules(ctx, ['canvas-layout-utils.js']);
    const phases = ['completed', 'uploading'];
    const progress = Object.freeze({phase:'saving', label:'写入画布', phase_index:5, candidate_phases:phases});
    const html = ctx.generationPlaceholderHtml({}, 2, false, progress, [], phases);
    assert.match(html, /class="cell-stage-label">上传<\/span>/);
    const footer = html.split('class="batch-statusbar-stage"')[1];
    assert.equal(footer.match(/<strong>(.*?)<\/strong>/)[1], '上传');
    assert.match(footer, /data-phase="uploading" data-phase-index="2" role="status" aria-label="上传/);
    assert.match(footer, /class="generation-stage-segment active"[^>]+data-stage="uploading"/);
});

test('#733: the footer ranks active candidates by stage and falls back when no stage is available', () => {
    const ctx = fixture();
    loadModules(ctx, ['canvas-layout-utils.js']);
    const render = (phases, total = 3) => {
        const progress = {phase:'saving', label:'写入画布', phase_index:5, candidate_phases:phases};
        const html = ctx.generationPlaceholderHtml({}, total, false, progress, [], phases);
        const footer = html.split('class="batch-statusbar-stage"')[1];
        return [footer.match(/data-phase="([^"]+)"/)[1], footer.match(/<strong>(.*?)<\/strong>/)[1],
            footer.match(/class="generation-stage-segment active"[^>]+data-stage="([^"]+)"/)[1]];
    };
    for(const phases of [['retrieving', 'saving', 'uploading'], ['uploading', 'completed', 'receiving']]){
        assert.deepEqual(render(phases), ['uploading', '上传', 'uploading']);
    }
    assert.deepEqual(render(['completed', 'uploading', 'queued']), ['queued', '排队', 'queued']);
    assert.deepEqual(render(['receiving', 'retrieving', 'completed']),
        ['retrieving', '按任务号取回中（不重发、不再扣费）', 'provider_generating']);
    assert.deepEqual(render(['completed', 'downloading', 'saving']), ['downloading', '下载中', 'receiving']);
    for(const phases of [undefined, [], ['completed', 'completed'], ['timeout', 'cancelled', 'unknown'], ['completed', 'completed', 'queued']]){
        assert.deepEqual(render(phases, 2), ['saving', '写入画布', 'saving']);
    }
});

test('only images recovered by client task id carry the notice', () => {
    const ctx = fixture();
    assert.match(ctx.imageRecoveredNoticeHtml({recovered_via:'soon_task'}), /class="image-recovered-notice" role="status"/);
    assert.match(ctx.imageRecoveredNoticeHtml({recovered_via:'soon_task'}), /超时后已取回|Recovered after timeout/);
    assert.equal(ctx.imageRecoveredNoticeHtml({}), '');
    assert.equal(ctx.imageRecoveredNoticeHtml({recovered_via:'other'}), '');
    assert.match(css, /\.image-recovered-notice\s*\{/);
    // 三处出图位置都要挂角标：两种缩略图和单图。
    assert.equal(source.match(/\$\{imageRecoveredNoticeHtml\(/g)?.length, 3);
});

test('an expired result reads as charged, never as "no result" or "try again later"', () => {
    const ctx = fixture();
    const message = '结果已过期，取不回了。这次已扣费（任务 ff-0123456789abcdef0123456789abcdef），可以在服务商用量里核对。';
    const failure = {code:'RESULT_EXPIRED', message, hint:''};
    assert.equal(ctx.confirmedImageFailureReason(message, failure), message);
    assert.equal(ctx.shouldShowImageFailureConfirmation(failure), false);
    assert.equal(ctx.shouldShowImageFailureConfirmation({code:'TRANSIENT', message:'x'}), true);
});

test('a failure without a refund reads as a possible charge, never as "no result"', () => {
    const ctx = fixture();
    const message = '上游生成失败（任务 ff-0123456789abcdef0123456789abcdef）。服务商用量没有显示已退回，这次可能仍会扣费，请先到服务商用量里核对。';
    const failure = {code:'CHARGE_UNCERTAIN', message, hint:''};
    assert.equal(ctx.confirmedImageFailureReason(message, failure), message);
    assert.equal(ctx.shouldShowImageFailureConfirmation(failure), false);
});

// S2（用户裁定）：可能已扣费的失败从生成记录抽屉重试，同样先用「会再扣一次」确认，按钮同一说法（#752）；
// 其余失败保持 #607 的原按钮。取消零请求。
for(const [code, message, button] of [
    ['CHARGE_UNCERTAIN', 'smart.retryPossiblyCharged', 'smart.retryPossiblyChargedConfirm'],
    ['RESULT_EXPIRED', 'smart.retryPossiblyCharged', 'smart.retryPossiblyChargedConfirm'],
    ['UNKNOWN', 'smart.retryConfirmedImageCharge', 'smart.retryUnknownConfirm'],
]) test(`history drawer retry of a ${code} failure asks ${message} before one POST`, async () => {
    const {ctx} = editor([{id:'result', images:[]}]);
    const log = {id:'log-s2', type:'online-image', task_id:'project_img_s2', result_node_id:'result',
        status:'failed', outputs:[], failure:{code, message:'m', hint:''}};
    evaluate(ctx, `canvas = {...canvas, history:[${JSON.stringify(log)}]}`);
    ctx.activeProjectTaskCancellations = new Set();
    ctx.apiErrorMessage = (data, fallback) => data.detail || fallback;
    const asked = [];
    const requests = [];
    let consent = false;
    ctx.window.ffDialog = {ask: async options => {
        asked.push(options.message);
        assert.equal(options.confirmText, button);
        return consent;
    }};
    ctx.fetch = async (url, options) => {
        requests.push([url, options?.method]);
        return {ok:false, status:409, json:async () => ({detail:'stop here'})};
    };
    await ctx.controlProjectImageTask(log.id, log.task_id, 'retry');
    assert.deepEqual(asked, [message]);
    assert.deepEqual(requests, []);
    consent = true;
    await ctx.controlProjectImageTask(log.id, log.task_id, 'retry');
    assert.deepEqual(asked, [message, message]);
    assert.equal(requests.length, 1);
    assert.match(requests[0][0], /project_img_s2\/retry$/);
    assert.equal(requests[0][1], 'POST');
});

test('the second-charge warning is translated in both languages', () => {
    const i18n = readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8');
    const line = i18n.split(/\r?\n/).find(text => text.includes('"smart.retryPossiblyCharged"'));
    assert.ok(line, 'smart.retryPossiblyCharged is missing');
    assert.match(line, /zh: "这张可能已经扣费，重新生成会再扣一次，确定吗？"/);
    assert.match(line, /en: "[^"]*charge[^"]*"/i);
    // #752：按钮和正文同一说法，不能再说「可能」。
    const button = i18n.split(/\r?\n/).find(text => text.includes('"smart.retryPossiblyChargedConfirm"'));
    assert.ok(button, 'smart.retryPossiblyChargedConfirm is missing');
    assert.match(button, /zh: "[^"]*再扣一次[^"]*"/);
    assert.doesNotMatch(button, /zh: "[^"]*可能[^"]*"/);
    assert.match(button, /en: "[^"]*charges? a second time[^"]*"/i);
});
