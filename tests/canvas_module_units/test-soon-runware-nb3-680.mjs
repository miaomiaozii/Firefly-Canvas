// #680: the canvas node must offer Nano Banana 3's presets and submit only sizes from its fixed table.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';
import {Element} from './history-dom-493.mjs';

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

function fixture(extra={}, modelCapability=capability){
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
        providers:[{id:'soon', image_models:[...new Set([model, settings.model])], image_model_capabilities:{[model]:capability, [settings.model]:modelCapability}}],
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
    for(const [ratio, label] of [['1:4','极竖'], ['4:1','极横'], ['1:8','超长竖'], ['8:1','超长横']]){
        assert.ok(picker.includes(`<span>${ratio}</span><small>${label}</small>`), ratio);
    }
    assert.doesNotMatch(picker, /data-smart-value="8k"|20–40 MB/);
    assert.match(picker, /data-size-scope="custom"[^>]*disabled/);
});

const nativeModel = 'gemini-nano-banana-3';
const nativeRatios = specs.image_models[nativeModel].parameters.aspect_ratio.options;
const nativeCapability = {aspect_ratios:nativeRatios, resolutions:['1k','2k','4k','8k']};

test('#705: existing format picker reads the native spec and explains PNG and WebP only on the native route', () => {
    const {ctx, settings} = fixture({model:nativeModel}, nativeCapability);
    const spec = ctx.modelSpecs.image_models[nativeModel];
    const {output_format, ...paramsWithoutFormat} = spec.parameters;
    ctx.modelSpecs = {image_models:{...specs.image_models, [nativeModel]:{...spec, parameters:paramsWithoutFormat}}};
    assert.equal(ctx.renderOutputFormatControl(), '', 'no spec parameter means no picker');
    assert.equal(ctx.apiImageOutputFormat(settings), '', 'no spec parameter means no derived format');
    assert.equal(settings.outputFormat, undefined, 'rendering does not persist a fallback');

    ctx.modelSpecs.image_models[nativeModel].parameters.output_format = output_format;
    const root = new Element();
    const buttons = () => {
        root.innerHTML = ctx.renderOutputFormatControl();
        const control = root.querySelector('.output-format-control');
        assert.ok(control);
        return control.querySelectorAll('[data-smart-param="outputFormat"]');
    };
    assert.equal(ctx.apiImageOutputFormat(settings), 'jpeg');
    const options = buttons();
    assert.deepEqual(options.map(button => button.dataset.smartValue).sort(), ['jpeg','png','webp']);
    for(const button of options){
        const jpeg = button.dataset.smartValue === 'jpeg';
        assert.equal(button.getAttribute('aria-pressed'), String(jpeg));
        const note = button.querySelector('.native-format-option-note');
        assert.equal(note?.textContent, jpeg ? undefined : '目前上游实际返回 JPEG，上游支持后自动生效');
    }
    settings.outputFormat = 'webp';
    assert.equal(buttons().find(button => button.dataset.smartValue === 'webp').getAttribute('aria-pressed'), 'true');

    const openai = fixture({model:nativeModel, outputFormat:'png'}, {...nativeCapability, resolutions:['1k','2k','4k']});
    openai.ctx.modelSpecs = ctx.modelSpecs;
    openai.ctx.providers[0].model_protocols = {[nativeModel]:'openai'};
    assert.equal(openai.ctx.renderOutputFormatControl(), '');
    assert.equal(openai.ctx.apiImageOutputFormat(openai.settings), '');

    const runware = fixture();
    assert.equal(runware.ctx.apiImageOutputFormat(runware.settings), 'png');
    assert.match(runware.ctx.renderOutputFormatControl(), /output-format-control/);
    assert.doesNotMatch(runware.ctx.renderOutputFormatControl(), /native-format-option-note/);
});

test('#701: only the advertised native NB3 picker offers 8K with a nearby non-modal hint', () => {
    const {ctx, settings} = fixture({model:nativeModel, resolution:'8k'}, nativeCapability);
    const picker = ctx.renderSizePickerControl();
    for(const tier of nativeCapability.resolutions) assert.match(picker, new RegExp(`data-smart-value="${tier}"`));
    assert.match(picker, /class="size-picker-option active"[^>]*data-smart-value="8k"><span>8K<\/span><small[^>]*>约 2–3 分钟，按当前返回的 JPEG 估算，单张约 20–40 MB<\/small>/);
    for(const requested of ['png','webp']){
        settings.outputFormat = requested;
        assert.equal(ctx.renderSizePickerControl(), picker, '8K estimate is for JPEG returned today, not the request');
    }
    assert.doesNotMatch(picker, /<dialog|role="(?:alertdialog|dialog)"/);
    assert.match(ctx.sizePickerLabel(), /1:1 · 8K/);

    const without8k = fixture({model:nativeModel}, {...nativeCapability, resolutions:['1k','2k','4k']});
    assert.doesNotMatch(without8k.ctx.renderSizePickerControl(), /data-smart-value="8k"|20–40 MB/);
    const alias = fixture({model:'gemini-nano-banana-3-4k', resolution:'8k'}, nativeCapability);
    alias.ctx.normalizeApiSizeSettings();
    assert.equal(alias.settings.resolution, '1k');
    assert.doesNotMatch(alias.ctx.renderSizePickerControl(), /data-smart-value="8k"|20–40 MB/);

    Object.assign(ctx, {
        persistActiveSmartSettings:() => {}, rememberRecentSmartSettings:() => {},
        renderDynamicParams:() => {}, syncRunButtonState:() => {}, normalizeSmartVideoModeSettings:() => {},
    });
    ctx.setDynamicSetting('model', model);
    assert.equal(settings.resolution, '1k', 'switching to Runware must not retain a hidden 8K selection');
    assert.doesNotMatch(ctx.renderSizePickerControl(), /data-smart-value="8k"|20–40 MB/);
});

test('#701: native NB3 8K submits the selected ratio, lowercase tier and doubled nominal 4K dimensions', async () => {
    const {ctx, calls, run} = fixture({model:nativeModel, resolution:'8k'}, nativeCapability);
    const presets = ctx.apiImageRatioPresets();
    assert.deepEqual(Array.from(presets, ([, ratio]) => ratio).sort(), [...nativeRatios].sort());
    for(const [key, ratio] of presets){
        await run(0, {ratio:key});
        const [payload] = calls.splice(0);
        const expected = ctx.apiImageSize(key, '4k').split('x').map(side => Number(side) * 2).join('x');
        assert.deepEqual([payload.model,payload.aspect_ratio,payload.resolution,payload.size], [nativeModel,ratio,'8k',expected]);
        if(ratio === '1:1') assert.deepEqual([payload.width,payload.height], ['8192','8192']);
    }
    await run(0, {ratio:'source', customRatio:'16:9'});
    assert.deepEqual([calls[0].size, calls[0].aspect_ratio, calls[0].resolution], ['7680x4320','16:9','8k']);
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

test('#687 fit input exposes the full source ratio with and without a resolution column', () => {
    for(const resolutions of [[], ['1k','2k']]){
        const {ctx, setSource} = fixture({model:'free-ratio'}, {resolutions});
        setSource(3029, 2488);
        const root = new Element();
        root.innerHTML = ctx.renderSizePickerControl('', true);
        const option = root.querySelector('[data-smart-value="source"]');
        assert.equal(option.querySelector('span').textContent, '3029:2488');
        assert.equal(option.getAttribute('title'), '3029:2488');
    }
});

test('a fifteenth reference never submits', async () => {
    const crowded = fixture();
    await assert.rejects(crowded.run(15), /14/);
    assert.equal(crowded.calls.length, 0);
});
