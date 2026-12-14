import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {loadCanvasExecutors} from './agent-canvas-executors.mjs';
import {evaluate, fromContext, JS_DIR} from './harness.mjs';
import {editor, event, identity} from './smart-human-handlers-harness-392.mjs';

const FAL = 'MiniMax-H3-Image';
const MEDIA = 'MiniMax-h3-image:media';
const HIGHSPEED = 'MiniMax-H3-Image-Highspeed';
const FAL_LABEL = `${FAL}（fal 渠道）`;
const MEDIA_LABEL = 'MiniMax-h3-image（media 渠道）';
const providers = [
    {id:'team-relay', name:'Team relay', image_models:[FAL, MEDIA, HIGHSPEED],
        model_names:{[FAL]:FAL_LABEL, [MEDIA]:MEDIA_LABEL, [HIGHSPEED]:'高速'}},
    {id:'soon', name:'Custom endpoint', image_models:[FAL]},
    {id:'native', name:'Native MiniMax', image_models:[FAL], model_names:{[FAL]:'Native H3'}},
];
const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');

function canvasPicker(provider, model){
    const e = editor([{id:'image', type:'smart-image', ...identity,
        runSettings:{engine:'api', apiKind:'image', provider_id:provider, model}}]);
    for(const name of ['IMAGE_RATIO_PRESETS', 'IMAGE_RATIO_PRESET_KEYS_BY_RATIO']){
        evaluate(e.ctx, source.match(new RegExp(`^const ${name} = [\\s\\S]*?;`, 'm'))[0]);
    }
    Object.assign(e.ctx, {engineSelect:e.harness.makeElement(), apiKindToggle:e.harness.makeElement(),
        RECENT_SMART_SETTINGS_KEY:'recent-test'});
    evaluate(e.ctx, `apiProviders=${JSON.stringify(providers)};
        canvasState.lastComposerNodeId='image'; canvasState.selectedId='image'; settings=smartSettingsForNode(canvasState.nodes[0]);`);
    return e;
}

test('#776 menu interaction and unchanged manual selection do not schedule a save', () => {
    const e = canvasPicker('team-relay', FAL);
    const {ctx,harness} = e;
    const [pill,ctrl,option] = Array.from({length:3}, () => harness.makeElement());
    let saves = 0;
    ctx.scheduleSave = () => saves++;
    pill.parentElement = ctrl;
    ctx.document.querySelectorAll = () => [ctrl];
    Object.assign(option.dataset, {smartParam:'model', smartValue:FAL});
    ctx.dynamicParams = e.form({'.smart-control':[ctrl], '.smart-control > .smart-pill':[pill], '[data-smart-param]':[option]});
    ctx.bindDynamicParams();
    for(const open of [true, false]){
        pill.onclick(event(pill));
        assert.equal(ctrl.classList.contains('pinned'), open);
        ctrl.onmouseleave();
        assert.equal(saves, 0);
    }
    option.onclick(event(option));
    assert.equal(e.node().runSettings.routingMode, 'manual');
    const afterRouting = saves;
    option.onclick(event(option));
    assert.equal(saves, afterRouting);
    option.dataset.smartValue = MEDIA;
    option.onclick(event(option));
    assert.equal(saves, afterRouting + 1);
});

test('#776 a progress redraw keeps the open picker DOM only for identical options', () => {
    const {ctx} = canvasPicker('team-relay', FAL);
    let replacements = 0;
    Object.defineProperty(ctx.dynamicParams, 'innerHTML', {set(){ replacements++; }});
    ctx.renderDynamicParams();
    ctx.dynamicParams.querySelector = selector => selector.includes('.smart-control.pinned') ? ctx.dynamicParams : null;
    ctx.dynamicParams.classList.add('pinned');
    ctx.renderDynamicParams();
    assert.equal(replacements, 1);
    evaluate(ctx, "apiProviders[0].image_models.pop()");
    ctx.renderDynamicParams();
    assert.equal(replacements, 2);
});

function renderedModels(markup){
    return [...markup.matchAll(/<button\b([^>]*\bdata-smart-param="model"[^>]*)>([^<]*)<\/button>/g)].map(([, raw, label]) => {
        const attrs = Object.fromEntries([...raw.matchAll(/([\w-]+)="([^"]*)"/g)].map(([, name, value]) => [name, value]));
        return {id:attrs['data-smart-value'], label, active:attrs.class.split(' ').includes('active'), attrs};
    });
}

function assertPill(markup, id, label){
    assert.ok(markup.includes(`title="${id}" aria-label="${label}"`));
    assert.ok(markup.includes(`<span class="sub">${label}</span>`));
}

test('#683 canvas displays both Soon channels and clicks persist the exact provider/model pair', () => {
    const e = canvasPicker('team-relay', FAL);
    const {ctx, harness} = e;
    const before = fromContext(e.node().runSettings);
    ctx.renderDynamicParams();
    const initialMarkup = ctx.dynamicParams.innerHTML;
    const rows = renderedModels(initialMarkup);
    assert.deepEqual(rows.map(({id, label, active}) => [id, label, active]), [
        [FAL, FAL_LABEL, true], [MEDIA, MEDIA_LABEL, false], [HIGHSPEED, '高速', false],
    ]);
    assertPill(initialMarkup, FAL, FAL_LABEL);
    assert.deepEqual(fromContext(e.node().runSettings), before);

    for(const [id, label] of [[MEDIA, MEDIA_LABEL], [FAL, FAL_LABEL]]){
        const option = harness.makeElement();
        const {attrs} = rows.find(row => row.id === id);
        const {dynamicParams} = ctx;
        Object.assign(option.dataset, {smartParam:attrs['data-smart-param'], smartValue:attrs['data-smart-value']});
        ctx.dynamicParams = e.form({'[data-smart-param]':[option]});
        ctx.bindDynamicParams();
        option.onclick(event(option));
        assert.equal(e.node().runSettings.provider_id, 'team-relay');
        assert.equal(e.node().runSettings.model, id);
        assert.equal(e.node().runSettings.routingMode, 'manual');
        ctx.dynamicParams = dynamicParams;
        ctx.renderDynamicParams();
        assertPill(dynamicParams.innerHTML, id, label);
        assert.equal(renderedModels(dynamicParams.innerHTML).find(model => model.active)?.id, id);
    }
});

test('#683 canvas searches displayed channel labels as well as raw IDs, without changing selection', () => {
    const e = canvasPicker('team-relay', FAL);
    const {ctx, harness} = e;
    ctx.renderDynamicParams();
    const options = renderedModels(ctx.dynamicParams.innerHTML).map(({attrs}) => ({
        dataset:{modelOption:attrs['data-model-option'], modelSearchKey:attrs['data-model-search-key']},
    }));
    const empty = {hidden:true};
    const list = {querySelector:() => empty, querySelectorAll:() => options};
    const search = harness.makeElement();
    search.closest = () => ({querySelector:() => list});
    ctx.dynamicParams = e.form({'[data-model-search]':[search]});
    ctx.bindDynamicParams();
    const before = fromContext(e.node().runSettings);
    for(const [query, visible] of [['  FAL 渠道  ', [FAL]], ['media 渠道', [MEDIA]], [':MEDIA', [MEDIA]],
        ['minimax-h3-image', [FAL, MEDIA, HIGHSPEED]], ['no match', []]]){
        search.value = query;
        search.oninput();
        assert.deepEqual(options.filter(option => !option.hidden).map(option => option.dataset.modelOption), visible);
        assert.equal(empty.hidden, visible.length > 0);
    }
    assert.deepEqual(fromContext(e.node().runSettings), before);
});

test('#683 canvas reads only the active provider’s own labels, not its ID or other providers’ labels', () => {
    for(const [provider, label] of [['soon', FAL], ['native', 'Native H3']]){
        const {ctx} = canvasPicker(provider, FAL);
        ctx.renderDynamicParams();
        const markup = ctx.dynamicParams.innerHTML;
        assert.deepEqual(renderedModels(markup).map(({id, label}) => [id, label]), [[FAL, label]]);
        assertPill(markup, FAL, label);
        assert.doesNotMatch(markup, /fal 渠道|media 渠道/);
    }
});

test('#687 image picker prefers provider aliases over spec names and keeps the full ID in both titles', () => {
    const spec = JSON.parse(readFileSync(new URL('../../app/data/model_specs.json', import.meta.url), 'utf8'));
    const domestic = spec.image_models[FAL].display_name;
    for(const [provider, expected] of [['soon', domestic], ['team-relay', FAL_LABEL]]){
        const e = canvasPicker(provider, FAL);
        e.ctx.modelSpecs = spec;
        const before = fromContext(e.node().runSettings);
        e.ctx.renderDynamicParams();
        const markup = e.ctx.dynamicParams.innerHTML;
        const row = renderedModels(markup).find(row => row.active);
        assert.deepEqual([row.id, row.label, row.attrs.title], [FAL, expected, FAL]);
        assert.ok(row.attrs['data-model-search-key'].includes(expected.toLowerCase()));
        assertPill(markup, FAL, expected);
        assert.deepEqual(fromContext(e.node().runSettings), before);
    }
});

test('#683 Agent models.list presents channel names separately from selection IDs and preserves capabilities', async () => {
    const caps = {max_reference_images:16, resolutions:['1k', '2k'], output_formats:['png', 'jpg']};
    const rows = [
        {provider_id:'team-relay', model:FAL, display_name:FAL_LABEL, ...caps},
        {provider_id:'team-relay', model:MEDIA, display_name:MEDIA_LABEL, ...caps},
        {provider_id:'team-relay', model:HIGHSPEED},
        {provider_id:'soon', model:FAL},
        {provider_id:'native', model:FAL},
    ];
    const e = loadCanvasExecutors({base:'https://model-catalog.invalid', project:'fixture', agent:'agent',
        payload:{models:rows}});
    const result = await e.execute('models.list', {});
    assert.equal(e.calls.length, 1);
    assert.equal(e.calls[0].url.pathname, '/api/projects/fixture/agent/models');
    assert.equal(e.calls[0].options.method, 'GET');
    assert.deepEqual(JSON.parse(result.content[0].text).models, rows);
});
