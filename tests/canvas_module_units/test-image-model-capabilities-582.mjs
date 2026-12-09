import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const h3 = 'mInImAx-H3-iMaGe';
const seedream = 'Seedream-v5.5';
const legacy = 'comfyui-h3-image';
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

function fixture(settings, {seedCapability=seedCap, h3Capability=h3Cap, classic=false}={}){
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
        providers:[{
            id:'fixture', image_models:[h3,seedream,legacy],
            image_model_capabilities:{[h3]:h3Capability, [seedream]:seedCapability},
        }],
        sourceImageRatioLabel:() => '',
        canvasProjectDeleted:() => false,
        beginSmartPendingHistoryLog:() => { calls.push('history'); return 'pending'; },
        scheduleSave:() => {},
        flushProjectCanvasBeforeGeneration:async () => true,
        acceptProjectGenerationRegistration:async () => {},
        importProjectMediaReference:async ref => { calls.push('import'); return {asset_id:ref.url}; },
        assertSavedGenerationMedia:async () => { calls.push('assertSavedGenerationMedia'); },
        fetch:async (url, options) => {
            calls.push(url);
            assert.equal(url, classic ? '/api/canvas-image-tasks' : '/api/project-library/proj/image-generation-tasks');
            assert.equal(options.method, 'POST');
            return {ok:true, json:async () => { calls.push(JSON.parse(options.body)); return {task_id:'sent'}; }};
        },
    });
    evaluate(ctx, `settings = savedSettings; apiProviders = providers; canvas = {format:${JSON.stringify(classic ? 'classic' : 'firefly-canvas-v1')}, project_id:'proj', revision:4};`);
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

test('Soon Seedream 5.5 keeps saved 4K visible and cannot dispatch until the user chooses a supported tier', async () => {
    const capability = {...seedCap, size_alignment:16};
    const saved = settingsFor(seedream, {resolution:'4k'});
    const {ctx, calls, run} = fixture(saved, {seedCapability:capability});
    const picker = ctx.renderSizePickerControl();
    assert.equal(saved.resolution, '4k');
    assert.match(picker, /最高 2K/);
    assert.doesNotMatch(picker, /data-smart-value="4k"/);
    await assert.rejects(run(references(1)), /请重新选择/);
    assert.equal(calls.some(call => call === 'import' || typeof call === 'object'), false);
    saved.resolution = '2k';
    await run();
    assert.equal(calls.at(-1).size, '2048x2048');
});

test('Soon Seedream raises small preset combinations to an aligned legal size', async () => {
    const capability = {...seedCap, size_alignment:16, aspect_ratios:['1:1','21:9','1:4','1:8']};
    for(const [ratio, tier] of [['21:9','1k'], ['1:4','1k'], ['1:8','1k'], ['1:8','2k']]){
        const {calls, run} = fixture(settingsFor(seedream, {ratio, resolution:tier}), {seedCapability:capability});
        await run();
        const payload = calls.at(-1);
        const [w,h] = payload.size.split('x').map(Number);
        assert.equal(payload.aspect_ratio, ratio);
        assert.equal(payload.resolution, tier);
        assert.equal(w % 16, 0, payload.size);
        assert.equal(h % 16, 0, payload.size);
        assert.ok(w*h >= capability.min_pixels && w*h <= capability.max_pixels, payload.size);
    }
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
    await assert.rejects(invalid.run(references(1)), {message:'生图尺寸无效'});
    assert.deepEqual(invalid.calls, ['history']);
});

test('bounded source and outpaint ratios remain exact, and an enumeration still rejects free outpaint ratios', async () => {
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
    restricted.resultNode.outpaintSize = {width:1920, height:1081, aspectRatio:'1920:1081'};
    await assert.rejects(restricted.run(references(1)), {message:'生图尺寸无效'});
    assert.deepEqual(restricted.calls, ['history']);
});

const outOfRangeH3Ratios = [
    {
        kind:'source',
        settings:settingsFor(h3, {ratio:'source', customRatio:'1:4'}),
        outpaintSize:null,
        capability:h3Cap,
        message:`${h3} 只支持 1:3 到 3:1 的比例，当前原图比例 1:4 超出范围，请换一个比例。`,
    },
    {
        kind:'outpaint',
        settings:settingsFor(h3),
        outpaintSize:{width:2400, height:600},
        capability:{...h3Cap, max_ratio:2},
        message:`${h3} 只支持 1:2 到 2:1 的比例，当前扩图比例 4:1 超出范围，请调整扩图区域。`,
    },
];

for(const {kind, settings, outpaintSize, capability, message} of outOfRangeH3Ratios){
    test(`H3 ${kind} ratio rejection identifies the selected model and actual bound before submit`, async () => {
        const {resultNode, calls, run} = fixture(settings, {h3Capability:capability});
        resultNode.outpaintSize = outpaintSize;
        await assert.rejects(run(references(1)), {message});
        assert.deepEqual(calls.filter(call => call !== 'history'), []);
    });

    test(`H3 ${kind} ratio rejection precedes composer and workflow reference requests`, async () => {
        const {ctx, resultNode, calls} = fixture(settings, {h3Capability:capability});
        resultNode.outpaintSize = outpaintSize;
        const toasts = [];
        Object.assign(ctx, {
            promptInput:{},
            smartLoopContext:null,
            selectedNode:() => resultNode,
            liveNode:node => node,
            smartSettingsForNode:() => settings,
            imageReferenceInput:() => '{}',
            toast:message => toasts.push(message),
        });
        await ctx.submitGeneration(resultNode, settings, false);
        assert.deepEqual(calls, [], 'composer must not resolve references over the wire');
        assert.deepEqual(toasts, [message]);
        await assert.rejects(ctx.resolveWorkflowImageRequest(resultNode, {runSettings:settings, draftHtml:() => ''}), {message});
        assert.deepEqual(calls, [], 'workflow must not resolve references over the wire');
    });
}

test('classic H3 source ratio rejection names the actual fallback model', async () => {
    const settings = settingsFor('', {ratio:'source', customRatio:'4:1'});
    const {calls, run} = fixture(settings, {classic:true});
    await assert.rejects(run(references(1)), {
        message:`${h3} 只支持 1:3 到 3:1 的比例，当前原图比例 4:1 超出范围，请换一个比例。`,
    });
    assert.deepEqual(calls.filter(call => call !== 'history'), []);
    assert.equal(settings.model, '');
});

test('classic H3 outpaint ratio rejection precedes composer and task submission', async () => {
    const settings = settingsFor('');
    const {ctx, resultNode, calls, run} = fixture(settings, {classic:true});
    resultNode.outpaintSize = {width:2400, height:600};
    const message = `${h3} 只支持 1:3 到 3:1 的比例，当前扩图比例 4:1 超出范围，请调整扩图区域。`;
    await assert.rejects(run(references(1)), {message});
    assert.deepEqual(calls.filter(call => call !== 'history'), []);

    calls.length = 0;
    const toasts = [];
    Object.assign(ctx, {
        liveNode:node => node,
        toast:message => toasts.push(message),
        buildPromptRequest:() => { throw new Error('composer started preparing references'); },
    });
    await ctx.submitGeneration(resultNode, settings, false);
    assert.deepEqual(toasts, [message]);
    assert.deepEqual(calls, []);
});

test('malformed H3 source ratio retains the generic error; a non-family model still submits', async () => {
    const invalid = fixture(settingsFor(h3, {ratio:'source', customRatio:'0:4'}));
    await assert.rejects(invalid.run(references(1)), {message:'生图尺寸无效'});
    assert.deepEqual(invalid.calls.filter(call => call !== 'history'), []);

    const old = fixture(settingsFor(legacy, {ratio:'source', customRatio:'1:4'}));
    await old.run();
    assert.equal(old.calls.at(-1).model, legacy);
    assert.equal(old.calls.at(-1).aspect_ratio, '1:4');
});

test('fixed model reference limits reject before importing or posting; project auto retains all refs', async () => {
    for(const [model, limit] of [[h3,16],[seedream,10]]){
        const refs = references(limit+1);
        const manual = settingsFor(model);
        const {ctx, run, calls} = fixture(manual);
        const message = {message:`${model} 最多支持 ${limit} 张参考图，当前有 ${limit+1} 张。`};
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
