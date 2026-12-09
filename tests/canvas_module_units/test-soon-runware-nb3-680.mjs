// #680: the canvas node must offer Nano Banana 3's presets and submit only sizes from its fixed table.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const model = 'runware/google-gemini-nano-banana-3';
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
    const resultNode = {id:'result'};
    loadModules(ctx, ['i18n-core.js','canvas-core.js','canvas-media-history.js','canvas-image-editor.js','canvas-generation-tasks.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    evaluate(ctx, `${declarations('smart-canvas.js')}
        ${source.slice(source.indexOf('const SIZE_MAP'), source.indexOf('function copyTextWithCopyEvent'))}
        ${source.match(/^const IMAGE_RATIO_PRESET_KEYS_BY_RATIO = .*$/m)[0]}
    `);
    Object.assign(ctx, {
        savedSettings:settings, modelSpecs:specs,
        canvasState:{nodes:[resultNode]},
        providers:[{id:'soon', image_models:[model], image_model_capabilities:{[model]:capability}}],
        sourceImageRatioLabel:() => '',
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
    const run = (count=0) => ctx.runApiGeneration('prompt',
        Array.from({length:count}, (_,i) => ({url:`https://example.invalid/${i}.png`, kind:'image'})), settings, resultNode);
    return {ctx, settings, calls, run};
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
    for(const resolution of capability.resolutions){
        for(const ratio of ratios){
            const {ctx, calls, run} = fixture();
            const key = ctx.boundedImagePresetOptions(capability).find(([, value]) => value === ratio)[0];
            ctx.savedSettings.ratio = key;
            ctx.savedSettings.resolution = resolution;
            await run();
            const payload = calls.at(-1);
            assert.deepEqual([payload.size, payload.aspect_ratio, payload.resolution],
                [spec.size_table[resolution][ratio], ratio, resolution]);
        }
    }
});

test('a source ratio outside the table and a fifteenth reference never submit', async () => {
    const free = fixture({ratio:'source', customRatio:'179:224'});
    await assert.rejects(free.run(1), {message:'生图尺寸无效'});
    assert.equal(free.calls.length, 0);

    const exact = fixture({ratio:'source', customRatio:'4:3', resolution:'2k'});
    await exact.run(1);
    assert.equal(exact.calls.at(-1).size, spec.size_table['2k']['4:3']);

    const crowded = fixture();
    await assert.rejects(crowded.run(15), /14/);
    assert.equal(crowded.calls.length, 0);
});
