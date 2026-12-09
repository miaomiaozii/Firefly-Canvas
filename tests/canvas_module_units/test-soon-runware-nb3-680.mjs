// #680: the canvas node must offer Nano Banana 3's presets and submit only sizes from its fixed table.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const shared = JSON.parse(readFileSync(new URL('../fixtures/enum-image-ratio-686.json', import.meta.url), 'utf8'));
const {model} = shared;
const specs = JSON.parse(readFileSync(new URL('../../app/data/model_specs.json', import.meta.url), 'utf8'));
const spec = specs.image_models[model];
const ratios = spec.parameters.aspect_ratio.options;
// Mirrors the backend capability pinned by tests/test_soon_runware_nb3_680.py.
const capability = {
    spec_model:model, aspect_ratio_mode:'enumerated', aspect_ratios:ratios, resolutions:['1k','2k','4k'],
    size_table:spec.size_table, min_pixels:955520, max_pixels:16777216, max_ratio:8,
    max_reference_images:14, custom_size:false,
};
const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');

function fixture(extra={}){
    const settings = {engine:'api', apiKind:'image', provider_id:'soon', routingMode:'manual',
        model, ratio:'square', resolution:'1k', ...extra};
    const {ctx} = createCanvasContext();
    const calls = [];
    const resultNode = {id:'result', runSettings:settings, images:[]};
    let submissionSeq = 0;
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
        providers:[{id:'soon', image_models:[model], image_model_capabilities:{[model]:capability}}],
        activeComposerNode:() => resultNode,
        canvasProjectDeleted:() => false,
        beginSmartPendingHistoryLog:() => `pending-${submissionSeq}`,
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
    const run = async (count=0, overrides={}) => {
        // A shared VM must still give each submission its own mutable result and receipt.
        const submission = {...resultNode, id:`result-${++submissionSeq}`};
        ctx.canvasState.nodes = [resultNode, submission];
        try {
            return await ctx.runApiGeneration('prompt',
                Array.from({length:count}, (_,i) => ({url:`https://example.invalid/${i}.png`, kind:'image'})),
                {...settings, ...overrides}, submission);
        } finally {
            ctx.canvasState.nodes = [resultNode];
        }
    };
    const setSource = (width, height) => { resultNode.images = [{url:'/fixture.png', width, height}]; };
    return {ctx, settings, calls, run, resultNode, setSource};
}

test('picker offers the 14 schema ratios and 1K/2K/4K, without custom pixels or 8K', () => {
    const {ctx, settings} = fixture({outputFormat:'webp'});
    ctx.normalizeApiSizeSettings();
    assert.equal(ctx.apiImageAllowedAspectRatios(settings).length, 14);
    assert.equal(ctx.apiImageOutputFormat(settings), 'webp');
    const picker = ctx.renderSizePickerControl();
    for(const tier of capability.resolutions) assert.match(picker, new RegExp(`data-smart-value="${tier}"`));
    assert.doesNotMatch(picker, /data-smart-value="8k"/);
    assert.match(picker, /data-size-scope="custom"[^>]*disabled/);
});

test('every ratio and tier submits the exact table size', async () => {
    const {ctx, calls, run} = fixture();
    const presetKeys = new Map(ctx.boundedImagePresetOptions(capability).map(([key, ratio]) => [ratio, key]));
    for(const resolution of capability.resolutions){
        for(const ratio of ratios){
            const label = `${resolution} ${ratio}`;
            assert.ok(presetKeys.has(ratio), `Missing preset for ${label}`);
            await run(0, {ratio:presetKeys.get(ratio), resolution});
            assert.equal(calls.length, 1, `Expected one submission for ${label}`);
            const [payload] = calls.splice(0);
            assert.deepEqual([payload.size, payload.aspect_ratio, payload.resolution],
                [spec.size_table[resolution][ratio], ratio, resolution], label);
        }
    }
});

test('source and custom shapes follow the same ordered enumeration as Agent', () => {
    const {ctx} = fixture();
    for(const {ratio, expected, aspect_ratios=ratios} of shared.cases){
        for(const key of ['source','custom']){
            const settings = {ratio:key, customRatio:ratio};
            assert.equal(ctx.boundedImageAspectRatio(settings, {...capability, aspect_ratios}), expected, `${key} ${ratio} (${aspect_ratios})`);
            assert.equal(settings.ratio, key);
            assert.equal(settings.customRatio, ratio);
        }
    }
    assert.equal(ctx.boundedImageAspectRatio({ratio:'source',customRatio:''}, capability), '1:1');
});

test('source option and run use the same table ratio at 2K and 4K without rewriting the saved choice', async () => {
    const {ctx, calls, run, settings, setSource} = fixture({ratio:'source', customRatio:'3029:2488', resolution:'2k'});
    setSource(3029, 2488);
    const picker = ctx.renderSizePickerControl('', true);
    assert.match(picker, /data-smart-value="source"><span>5:4<\/span><small>适配 · 最接近<\/small>/);
    assert.match(picker, /data-smart-value="landscape45"><span>5:4<\/span><small>近方横图<\/small>/);
    assert.match(ctx.sizePickerLabel(), /5:4 · 2K/);
    await run(1);
    assert.deepEqual([calls.at(-1).aspect_ratio, calls.at(-1).size], ['5:4', spec.size_table['2k']['5:4']]);
    settings.resolution = '4k';
    await run(1);
    assert.deepEqual([calls.at(-1).aspect_ratio, calls.at(-1).size], ['5:4', spec.size_table['4k']['5:4']]);
    assert.deepEqual([settings.ratio, settings.customRatio], ['source', '3029:2488']);
    assert.equal(calls.length, 2);
});

test('an exact source keeps its original option, a changed source shows its new submitted ratio', async () => {
    const {ctx, settings, calls, run, resultNode, setSource} = fixture({ratio:'source', customRatio:'4:3', resolution:'2k'});
    setSource(400, 300);
    assert.match(ctx.renderSizePickerControl('', true), /data-smart-value="source"><span>4:3<\/span><small>适配输入<\/small>/);
    await run(1);
    assert.deepEqual([calls.at(-1).aspect_ratio, calls.at(-1).size], ['4:3', spec.size_table['2k']['4:3']]);
    setSource(100, 1000);
    const snapshot = ctx.smartSettingsForNode(resultNode);
    assert.deepEqual([settings.ratio, settings.customRatio], ['source', '4:3']);
    assert.match(ctx.renderSizePickerControl('', true), /data-smart-value="source"><span>1:8<\/span><small>适配 · 最接近<\/small>/);
    assert.match(ctx.sizePickerLabel(), /1:8 · 2K/);
    await run(1, snapshot);
    assert.deepEqual([calls.at(-1).aspect_ratio, calls.at(-1).size], ['1:8', spec.size_table['2k']['1:8']]);
    resultNode.images = [];
    await run(0, ctx.smartSettingsForNode(resultNode));
    assert.deepEqual([calls.at(-1).aspect_ratio, calls.at(-1).size], ['1:1', spec.size_table['2k']['1:1']]);
    assert.equal(settings.ratio, 'source');
});

test('a fifteenth reference never submits', async () => {
    const crowded = fixture();
    await assert.rejects(crowded.run(15), /14/);
    assert.equal(crowded.calls.length, 0);
});
