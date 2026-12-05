import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const h3 = 'mInImAx-H3-iMaGe';
const seedream = 'Seedream-v5.5';
const h3Cap = {
    spec_model:'MiniMax-H3-Image', aspect_ratio_mode:'bounded',
    aspect_ratios:['1:1','9:16','1:3','3:1'], resolutions:['1k','2k','4k'],
    min_pixels:655360, max_pixels:20000000, max_ratio:3, max_reference_images:16, custom_size:false,
};
const seedCap = {
    spec_model:'seedream-v5.5', aspect_ratio_mode:'bounded',
    aspect_ratios:['1:1','16:9','1:16','16:1'], resolutions:['1k','1.5k','2k'],
    min_pixels:921600, max_pixels:8294400, max_ratio:16, max_reference_images:10, custom_size:true,
};
const settingsFor = (model, extra={}) => ({
    engine:'api', apiKind:'image', provider_id:'fixture', routingMode:'manual',
    model, ratio:'square', resolution:'1k', ...extra,
});
const references = count => Array.from({length:count}, (_,i) => ({url:`https://example.invalid/${i}.png`, kind:'image'}));
const specs = JSON.parse(readFileSync(new URL('../../app/data/model_specs.json', import.meta.url), 'utf8'));
const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');

function fixture(settings, {seedCapability=seedCap}={}){
    const {ctx} = createCanvasContext();
    const calls = [];
    const resultNode = {id:'result'};
    loadModules(ctx, ['canvas-core.js','canvas-media-history.js','canvas-generation-tasks.js']);
    evaluate(ctx, `${declarations('smart-canvas.js')}
        ${source.slice(source.indexOf('const SIZE_MAP'), source.indexOf('function copyTextWithCopyEvent'))}
        ${source.match(/^const IMAGE_RATIO_PRESET_KEYS_BY_RATIO = .*$/m)[0]}
    `);
    Object.assign(ctx, {
        savedSettings:settings, modelSpecs:specs,
        canvasState:{nodes:[resultNode]},
        providers:[{
            id:'fixture', image_models:[h3,seedream],
            image_model_capabilities:{[h3]:h3Cap, [seedream]:seedCapability},
        }],
        tr:key => key,
        trf:(key, values) => `${key} ${values.model ?? ''} ${values.limit ?? ''} ${values.count ?? ''}`,
        sourceImageRatioLabel:() => '',
        canvasProjectDeleted:() => false,
        validOutpaintSize:node => node?.outpaintSize || null,
        beginSmartPendingHistoryLog:() => { calls.push('history'); return 'pending'; },
        scheduleSave:() => {},
        flushProjectCanvasBeforeGeneration:async () => true,
        acceptProjectGenerationRegistration:async () => {},
        importProjectMediaReference:async ref => { calls.push('import'); return {asset_id:ref.url}; },
        assertSavedGenerationMedia:async () => { calls.push('assertSavedGenerationMedia'); },
        fetch:async (url, options) => {
            calls.push(url);
            assert.equal(url, '/api/project-library/proj/image-generation-tasks');
            assert.equal(options.method, 'POST');
            return {ok:true, json:async () => { calls.push(JSON.parse(options.body)); return {task_id:'sent'}; }};
        },
    });
    evaluate(ctx, `settings = savedSettings; apiProviders = providers; canvas = {format:'firefly-canvas-v1', project_id:'proj', revision:4};`);
    return {ctx, calls, resultNode, run:(refs=[]) => ctx.runApiGeneration('prompt', refs, settings, resultNode)};
}

test('mixed-case H3 request uses its canonical spec and its provider preset choices', () => {
    const settings = settingsFor(h3, {ratio:'portrait14', outputFormat:'webp'});
    const {ctx} = fixture(settings);
    assert.deepEqual(Array.from(ctx.apiImageAllowedAspectRatios(settings)), h3Cap.aspect_ratios);
    assert.equal(ctx.apiImageModelSpec(settings).display_name, specs.image_models[h3Cap.spec_model].display_name);
    assert.equal(ctx.apiImageOutputFormat(settings), 'webp');
    assert.match(ctx.renderOutputFormatControl(), /data-smart-value="webp"/);
    ctx.normalizeApiSizeSettings();
    assert.equal(settings.ratio, '1:3');
    const picker = ctx.renderSizePickerControl();
    assert.match(picker, /data-smart-value="1:3"/);
    assert.doesNotMatch(picker, /data-smart-value="portrait14"/);
    assert.match(picker, /data-size-scope="custom"[^>]*disabled/);
    assert.equal(ctx.apiImageModelSpec({...settings, provider_id:''}), null);
});

test('Seedream replaces stale 4K with 2K for display and submit without mutating saved settings', async () => {
    const saved = settingsFor(seedream, {resolution:'4k'});
    const {ctx, calls, run} = fixture(saved);
    const view = {...saved};
    ctx.viewSettings = view;
    evaluate(ctx, 'settings = viewSettings');
    ctx.normalizeApiSizeSettings();
    assert.equal(view.resolution, '2k');
    const picker = ctx.renderSizePickerControl();
    assert.match(picker, /data-smart-value="1\.5k"/);
    assert.doesNotMatch(picker, /data-smart-value="4k"/);
    assert.equal(saved.resolution, '4k');
    await run();
    const payload = calls.at(-1);
    assert.deepEqual([payload.size, payload.width, payload.height, payload.resolution, payload.aspect_ratio],
        ['2048x2048', '2048', '2048', '2k', '1:1']);
    assert.equal(saved.resolution, '4k');

    const tier = settingsFor(seedream, {resolution:'1.5k'});
    const atTier = fixture(tier);
    assert.equal(atTier.ctx.sizeForRun(tier), '1536x1536');
    await atTier.run();
    assert.equal(atTier.calls.at(-1).resolution, '1.5k');
    assert.equal(atTier.calls.at(-1).size, '1536x1536');

    const restricted = fixture(tier, {seedCapability:{...seedCap, sizes:['2048x2048']}});
    await restricted.run();
    assert.deepEqual([restricted.calls.at(-1).size, restricted.calls.at(-1).resolution], ['2048x2048','1.5k']);
});

test('bounded presets keep their ratio signal and generate geometry within model limits', async () => {
    for(const [model, cap] of [[h3,h3Cap], [seedream,seedCap]]){
        for(const ratio of cap.aspect_ratios){
            for(const resolution of cap.resolutions){
                const {run, calls} = fixture(settingsFor(model, {ratio, resolution}));
                await run();
                const payload = calls.at(-1);
                assert.equal(payload.aspect_ratio, ratio);
                assert.equal(payload.resolution, resolution);
                const [w,h] = payload.size.split('x').map(Number);
                assert.ok(w*h >= cap.min_pixels && w*h <= cap.max_pixels, `${model} ${ratio} ${resolution}: ${payload.size}`);
                assert.ok(Math.max(w,h) <= cap.max_ratio * Math.min(w,h));
            }
        }
    }
});

test('Seedream explicit 3840×2160 sends no tier or unrelated ratio; invalid custom geometry never imports', async () => {
    const custom = fixture(settingsFor(seedream, {ratio:'square', resolution:'custom', customSize:'3840x2160'}));
    await custom.run();
    const payload = custom.calls.at(-1);
    assert.deepEqual([payload.size,payload.width,payload.height,payload.resolution,payload.aspect_ratio],
        ['3840x2160','3840','2160','','']);

    const invalid = fixture(settingsFor(seedream, {resolution:'custom', customSize:'4096x2160'}));
    await assert.rejects(invalid.run(references(1)), /smart.imageSizeInvalid/);
    assert.deepEqual(invalid.calls, ['history']);
});

test('legal source and outpaint ratios remain exact; a narrower enumeration rejects free ratios', async () => {
    const free = settingsFor(seedream, {ratio:'source', customRatio:'1920:1081'});
    const sourceSize = fixture(free);
    await sourceSize.run();
    assert.equal(sourceSize.calls.at(-1).aspect_ratio, '1920:1081');
    const outpaint = fixture(free);
    outpaint.resultNode.outpaintSize = {width:1920, height:1081, aspectRatio:'1920:1081'};
    await outpaint.run();
    const outpaintPayload = outpaint.calls.at(-1);
    assert.deepEqual([outpaintPayload.size,outpaintPayload.aspect_ratio,outpaintPayload.resolution], ['', '1920:1081', '1k']);

    const restricted = fixture(free, {seedCapability:{...seedCap, aspect_ratio_mode:'enumerated'}});
    await assert.rejects(restricted.run(references(1)), /smart.imageSizeInvalid/);
    assert.deepEqual(restricted.calls, ['history']);
});

test('fixed model reference limits reject before importing or posting; project auto retains all refs', async () => {
    for(const [model, limit] of [[h3,16],[seedream,10]]){
        const refs = references(limit+1);
        const manual = settingsFor(model);
        const {ctx, run, calls} = fixture(manual);
        const message = new RegExp(`imageReferenceLimitExceeded.* ${limit} ${limit+1}$`);
        await assert.rejects(ctx.prepareGenerationRequest(() => ({refs}), manual, () => true), message);
        await assert.rejects(run(refs), message);
        assert.deepEqual(calls, []);
        evaluate(ctx, `canvas.format = 'classic'`);
        await assert.rejects(ctx.runApiGeneration('prompt', refs, {...manual, model: model === h3 ? '' : model}), message);
        assert.deepEqual(calls, []);
    }
    const auto = fixture(settingsFor(seedream, {routingMode:'auto'}));
    await auto.run(references(11));
    assert.equal(auto.calls.at(-1).routing_mode, 'auto');
    assert.equal(auto.calls.at(-1).reference_asset_ids.length, 11);
});
