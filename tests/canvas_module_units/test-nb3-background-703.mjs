// #703: transparent background is a Runware NB3 option only; JPEG conflicts block the run, never rewrite the format.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const RUNWARE = 'runware/google-gemini-nano-banana-3';
const NATIVE = 'gemini-nano-banana-3';
// Settled upstream cost of one 1:1 transparent PNG per tier (R2 runs).
const MEASURED_USD = {'1K':0.038559, '2K':0.059319, '4K':0.117384};
const MEASURED_MASK_1K_USD = 0.047013;
const CREDIT_NOTE = '。按 soon 结算时的汇率折成积分，以账单为准（12-11 实测 1 美元 = 4.5 积分）';
const specs = JSON.parse(readFileSync(new URL('../../app/data/model_specs.json', import.meta.url), 'utf8'));
const spec = specs.image_models[RUNWARE];
// Mirrors the backend capability pinned by tests/test_soon_runware_nb3_680.py.
const capability = {
    spec_model:RUNWARE, aspect_ratio_mode:'enumerated', aspect_ratios:spec.parameters.aspect_ratio.options,
    resolutions:['1k','2k','4k'], size_table:spec.size_table, min_pixels:955520, max_pixels:16777216, max_ratio:8,
    max_reference_images:14, custom_size:false,
};
const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const css = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');

function fixture(extra={}){
    const settings = {engine:'api', apiKind:'image', provider_id:'soon', routingMode:'manual',
        model:RUNWARE, ratio:'square', resolution:'1k', ...extra};
    const {ctx} = createCanvasContext();
    const calls = [];
    const resultNode = {id:'result', runSettings:settings, images:[]};
    loadModules(ctx, ['i18n-core.js','canvas-core.js','canvas-media-history.js','canvas-image-editor.js','canvas-generation-tasks.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    evaluate(ctx, `${declarations('smart-canvas.js')}
        ${source.slice(source.indexOf('const SIZE_MAP'), source.indexOf('function copyTextWithCopyEvent'))}
        ${source.match(/^const IMAGE_RATIO_PRESET_KEYS_BY_RATIO = .*$/m)[0]}
    `);
    Object.assign(ctx, {
        savedSettings:settings, modelSpecs:specs,
        canvasState:{nodes:[resultNode], selectedImage:{nodeId:'',index:-1}},
        canvasDefaultSmartSettings:{}, SMART_ONLINE_ENGINES:new Set(['api','volcengine']),
        providers:[
            {id:'soon', image_models:[RUNWARE], image_model_capabilities:{[RUNWARE]:capability}},
            {id:'gemini', image_models:[NATIVE]},
        ],
        activeComposerNode:() => resultNode,
        canvasProjectDeleted:() => false,
        beginSmartPendingHistoryLog:() => 'pending',
        scheduleSave:() => {},
        flushProjectCanvasBeforeGeneration:async () => true,
        acceptProjectGenerationRegistration:async () => {},
        importProjectMediaReference:async ref => ({asset_id:ref.url}),
        assertSavedGenerationMedia:async () => {},
        fetch:async (url, options) => {
            calls.push(JSON.parse(options.body));
            return {ok:true, json:async () => ({task_id:'sent'})};
        },
    });
    evaluate(ctx, `settings = savedSettings; apiProviders = providers; canvas = {format:'firefly-canvas-v1', project_id:'proj', revision:4};`);
    let seq = 0;
    const run = async (overrides={}) => {
        const submission = {...resultNode, id:`result-${++seq}`};
        ctx.canvasState.nodes = [resultNode, submission];
        try {
            await ctx.runApiGeneration('prompt', [], {...settings, ...overrides}, submission);
        } finally {
            ctx.canvasState.nodes = [resultNode];
        }
        assert.equal(calls.length, 1);
        return calls.splice(0)[0];
    };
    const render = overrides => {
        evaluate(ctx, `settings = {...savedSettings, ...${JSON.stringify(overrides)}};`);
        try {
            return {background:ctx.renderBackgroundControl(), format:ctx.renderOutputFormatControl()};
        } finally {
            evaluate(ctx, 'settings = savedSettings;');
        }
    };
    return {ctx, settings, run, render};
}

const options = markup => [...markup.matchAll(/data-smart-param="imageBackground" data-smart-value="([^"]+)"/g)].map(match => match[1]);

test('only the Runware NB3 entry offers the background control, with a price not below the measured charge', () => {
    const {ctx, render} = fixture();
    const {background} = render({});
    assert.deepEqual(options(background), ['default', 'transparent']);
    assert.match(background, /class="active" data-smart-param="imageBackground" data-smart-value="default"/);
    assert.match(background, /估算，非账单/);
    const [, note] = background.match(/<div class="background-price-note">([^<]+)<\/div>/) || [];
    assert.match(note, /^透明背景预计单价（估算，非账单）：/);
    for(const [tier, cost] of Object.entries(MEASURED_USD)){
        const [, usd] = note.match(new RegExp(`${tier} 约 US\\$(\\d+\\.\\d{4})/张`)) || [];
        assert.ok(Number(usd) >= cost, `${tier} ${usd}`);
    }
    // Credits follow soon's changing exchange rate, so only the US$ figure is fixed and the bill is final.
    assert.ok(note.endsWith(CREDIT_NOTE), note);
    assert.doesNotMatch(note, /积分\/张|未实测/);
    // The #704 mask-repaint hint uses the same structure; only its 1K tier is measured.
    const mask = ctx.localEditMaskPriceText({generation_resolution:'1k'});
    const [, maskUsd] = mask.match(/^预计单价（估算，非账单）：1K 约 US\$(\d+\.\d{4})\/张。/) || [];
    assert.ok(Number(maskUsd) >= MEASURED_MASK_1K_USD, mask);
    const unmeasured = ctx.localEditMaskPriceText({generation_resolution:'2k'});
    assert.ok(unmeasured.startsWith(`预计单价（估算，非账单）：1K 约 US$${maskUsd}/张 · 2K/4K 未实测。`), unmeasured);
    for(const text of [mask, unmeasured]){
        assert.ok(text.endsWith(CREDIT_NOTE), text);
        assert.doesNotMatch(text, /积分\/张/);
    }
    for(const other of [{provider_id:'gemini', model:NATIVE}, {provider_id:'soon', model:'MiniMax-H3-Image'}]){
        assert.equal(render(other).background, '', JSON.stringify(other));
    }
});

test('JPEG with transparent is marked on both controls and blocks the run with the same message', () => {
    const {ctx, settings, render} = fixture();
    const message = '透明背景需要 PNG 或 WebP，JPEG 不支持透明。请改选输出格式。';
    const conflict = render({imageBackground:'transparent', outputFormat:'jpeg'});
    assert.match(conflict.background, /background-control is-conflict/);
    assert.match(conflict.background, new RegExp(`role="alert">${message}<`));
    assert.match(conflict.background, /aria-invalid="true"/);
    assert.match(conflict.format, /output-format-control is-conflict/);
    assert.equal(ctx.imageGenerationSelectionError({...settings, imageBackground:'transparent', outputFormat:'jpeg'}), message);
    for(const ok of [{imageBackground:'transparent', outputFormat:'png'}, {imageBackground:'transparent', outputFormat:'webp'},
        {imageBackground:'default', outputFormat:'jpeg'}, {outputFormat:'jpeg'}]){
        const markup = render(ok);
        assert.doesNotMatch(markup.background + markup.format, /is-conflict|aria-invalid/, JSON.stringify(ok));
        assert.equal(ctx.imageGenerationSelectionError({...settings, ...ok}), '', JSON.stringify(ok));
    }
    // The user's format choice is never rewritten to resolve the conflict (ADR 0006).
    assert.equal(ctx.apiImageOutputFormat({...settings, imageBackground:'transparent', outputFormat:'jpeg'}), 'jpeg');
});

test('the payload gains background only for a transparent Runware NB3 run', async () => {
    const {ctx, settings, run} = fixture();
    const opaque = await run();
    assert.equal('background' in opaque, false);
    assert.deepEqual(Object.keys(await run({imageBackground:'default'})), Object.keys(opaque));
    const transparent = await run({imageBackground:'transparent', outputFormat:'webp'});
    assert.deepEqual([transparent.background, transparent.output_format], ['transparent', 'webp']);
    // A stale choice left on the node after switching to the native entry is not sent.
    assert.equal(ctx.apiImageBackground({...settings, provider_id:'gemini', model:NATIVE, imageBackground:'transparent'}), '');
});

test('alpha results carry the checkerboard marker and a missing alpha shows the upstream notice', () => {
    const {ctx} = fixture();
    assert.match(ctx.smartPreviewImgHtml({url:'/a.png', has_alpha:true}, 256, 'class="node-img"'), /data-alpha="1" class="node-img"/);
    assert.doesNotMatch(ctx.smartPreviewImgHtml({url:'/a.png'}, 256), /data-alpha/);
    assert.match(ctx.imageTransparencyNoticeHtml({transparent_missing:true}), /上游没有返回透明背景/);
    assert.equal(ctx.imageTransparencyNoticeHtml({has_alpha:true}), '');
    assert.match(css, /:root img\[data-alpha\] \{ background:repeating-conic-gradient\(var\(--raised\) 0 25%, var\(--soft\) 0 50%\)/);
});
