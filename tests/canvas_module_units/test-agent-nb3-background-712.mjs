// #712 Q3: the Agent paid confirmation prices a transparent background exactly as the canvas control does.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const RUNWARE = 'runware/google-gemini-nano-banana-3';
const specs = JSON.parse(readFileSync(new URL('../../app/data/model_specs.json', import.meta.url), 'utf8'));
const spec = specs.image_models[RUNWARE];
// The backend copies this object into transparent preflight rows (agent_image_preflight_spec).
const SPEC_USD = spec.parameters.background.estimated_usd.transparent;
const actor = 'actor/712';
const project = 'project/712';
const wire = {provider:'soon', model:RUNWARE, size:'1024x1024', aspect_ratio:'1:1', resolution:'1K', quality:null,
    output_format:'png', count:1};
const transparent = {...wire, background:'transparent', background_estimated_usd:SPEC_USD};

function canvasPriceNote(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-core.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
    evaluate(ctx, `${declarations('smart-canvas.js')}
        ${source.slice(source.indexOf('const SIZE_MAP'), source.indexOf('function copyTextWithCopyEvent'))}
        ${source.match(/^const IMAGE_RATIO_PRESET_KEYS_BY_RATIO = .*$/m)[0]}
    `);
    const capability = {spec_model:RUNWARE, aspect_ratio_mode:'enumerated', aspect_ratios:spec.parameters.aspect_ratio.options,
        resolutions:['1k', '2k', '4k'], size_table:spec.size_table, custom_size:false};
    Object.assign(ctx, {
        modelSpecs:specs, canvasDefaultSmartSettings:{}, SMART_ONLINE_ENGINES:new Set(['api', 'volcengine']),
        providers:[{id:'soon', image_models:[RUNWARE], image_model_capabilities:{[RUNWARE]:capability}}],
        savedSettings:{engine:'api', apiKind:'image', provider_id:'soon', routingMode:'manual', model:RUNWARE,
            ratio:'square', resolution:'1k', imageBackground:'transparent'},
    });
    evaluate(ctx, 'settings = savedSettings; apiProviders = providers;');
    const [, note] = ctx.renderBackgroundControl().match(/<div class="background-price-note">([^<]+)<\/div>/) || [];
    assert.ok(note, 'canvas renders a background price');
    return note;
}

function findClass(parent, name){
    if(parent.className === name) return parent;
    for(const child of parent.children){
        const found = findClass(child, name);
        if(found) return found;
    }
    return null;
}

function tui(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-agent-navigation.js',
        'canvas-agent-tui.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'ui-dialog.js'), 'utf8'));
    const node = {id:actor, type:'smart-agent', agentCli:'pi'};
    ctx.canvasState.nodes.push(node, {id:'result', title:'透明图'});
    evaluate(ctx, `canvasId=${JSON.stringify(project)}; canvas={project_id:canvasId}`);
    const state = ctx.getAgentTuiState(actor);
    Object.assign(state, {historyLoaded:true, reconnectStopped:true, projectId:project});
    ctx.fetch = () => new Promise(() => {});
    return {
        ctx,
        event:value => ctx.handleAgentEvent(actor, {host:'pi', ...value}),
        html:() => ctx.agentNodeBodyHtml(node),
        modal:() => findClass(ctx.document.body, 'ff-dialog-message')?.textContent || '',
    };
}

test('trigger and retry cards name the transparent background with the canvas price text', () => {
    const note = canvasPriceNote();
    for(const tool of ['generate.trigger', 'generate.retry']){
        const h = tui();
        h.event({type:'confirm', confirm_id:tool, tool, target_node_ids:['result'], message:'消耗外部额度',
            params:{preflight:{node_id:'result', ...transparent}}});
        for(const text of [h.html(), h.modal()]){
            assert.ok(text.includes(`背景：透明 · ${note}`), `${tool}: ${text}`);
            assert.match(text, /格式：png/);
        }
    }
    // Opaque rows carry no background keys and keep their pre-#712 card.
    const h = tui();
    h.event({type:'confirm', confirm_id:'opaque', tool:'generate.trigger', target_node_ids:['result'], message:'消耗外部额度',
        params:{preflight:{node_id:'result', ...wire}}});
    for(const text of [h.html(), h.modal()]) assert.doesNotMatch(text, /背景：|透明背景预计单价/);
});

test('paid batch rows carry the same price line', () => {
    const note = canvasPriceNote();
    const h = tui();
    const item = {item_id:'item-a', node_id:'result', user_prompt:'u', final_prompt:'f', ...transparent};
    h.event({type:'confirm', confirm_id:'batch-confirm-712', tool:'generate.request_batch', params:{batch_id:'batch/712',
        approval_stage:'pay_batch', preflight:{preview_revision:1, snapshot_sha256:'a'.repeat(64), items:[item]}}});
    assert.ok(h.html().includes(`<div class="agent-batch-summary">背景：透明 · ${note}</div>`), h.html());
});
