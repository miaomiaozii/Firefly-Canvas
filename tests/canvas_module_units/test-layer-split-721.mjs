import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {evaluate, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const model = 'gemini-nano-banana-3';
const source = {asset_id:'art', url:'/api/project-library/unit-392/media/art', kind:'image', width:320, height:240};
function prepareSync(ctx){
    loadModules(ctx, ['i18n-core.js','canvas-agent-tui.js']);
    evaluate(ctx, readFileSync(new URL('../../static/js/i18n/smart-canvas.js', import.meta.url), 'utf8'));
    Object.assign(ctx,{smartNodeRunTokens:new Map(), smartEdgeReveal:null, smartHistoryModal:null,
        conversationCanvasLastAcceptedRevision:0, MEDIA_NODE_DEFAULT_SCALE:2});
}
const single = 'fixture-alpha';
const multi = 'fixture-native';
function setup(action='layer-split'){
    const runSettings = {engine:'api', apiKind:'image', routingMode:'manual', provider_id:'fixture', model,
        count:5, resolution:'4k', outputFormat:'jpeg', imageBackground:'transparent'};
    const e = editor([{id:'src', title:'海报', type:'smart-image', x:30, y:20, w:320, h:240, scale:1, images:[source], runSettings}]);
    const {ctx,harness,node} = e;
    prepareSync(ctx);
    loadModules(ctx, ['canvas-image-toolbar.js','canvas-node-ops.js','canvas-placement.js']);
    const capability = {layer_split:true};
    const provider = {id:'fixture', name:'示例线路', image_models:[model,single,multi],
        image_model_capabilities:{[model]:capability,[single]:{matting:'single'},[multi]:{matting:'multi'}}};
    ctx.providers = [provider];
    ctx.smartImageToolbarPsConnected = null;
    evaluate(ctx, "apiProviders=providers; canvasState.selectedId='src'; canvasState.lastComposerNodeId='src:node'; settings={...settings,...canvas.nodes[0].runSettings}");
    const dialog = harness.element(action === 'matting' ? 'smartMattingDialog' : 'smartLayerSplitDialog', 'dialog');
    const controls = {};
    const names = Array.from({length:6}, () => harness.makeElement('input'));
    dialog.querySelector = key => controls[key] ??= harness.makeElement();
    dialog.querySelectorAll = key => key === '[data-layer-name]' ? names : [];
    const part = name => dialog.querySelector('[data-'+name+']');
    const actions = multi => ctx.smartImageToolbarActions(node(), ctx.smartImageToolbarMedia(node()), multi);
    const toolbar = ctx.CanvasImageToolbar.create();
    toolbar.sync('src');
    const menu = multi => toolbar.render({id:'src', actions:actions(multi), translate:ctx.tr});
    const type = value => { part('objects').value = value; part('objects').oninput(); };
    return {...e, dialog, part, names, capability, provider, type, menu, open:()=>ctx.runSmartNodeToolbarAction('src', action)};
}

test('only an eligible single project image opens the paid split dialog; cancel does not create a node', () => {
    const e = setup();
    const button = /data-image-toolbar-action="layer-split"[^>]*>/;
    const disabled = multi => e.menu(multi).match(button)?.[0].includes('disabled');
    assert.match(e.menu(false), /data-image-toolbar-action="local-edit"/);
    assert.equal(disabled(false), false);
    assert.equal(disabled(true), true);
    assert.match(e.menu(false), /图层拆分…/);
    evaluate(e.ctx, 'delete settings.routingMode');
    assert.equal(disabled(false), true);
    evaluate(e.ctx, "settings.routingMode = 'manual'");
    e.capability.layer_split = 'true';
    assert.equal(disabled(false), true);
    e.open();
    assert.equal(e.dialog.open, false);
    e.capability.layer_split = true;
    e.node().images.push(source);
    assert.equal(disabled(false), true);
    e.node().images = [{kind:'image',url:'https://example.invalid/a.png'}];
    assert.equal(disabled(false), true);
    e.node().images = [source];
    e.open();
    assert.equal(e.dialog.open, true);
    assert.equal(e.part('count').value, '4');
    assert.equal(e.part('repair').checked, true);
    assert.deepEqual(e.names.filter(field => !field.hidden).map(field => field.placeholder), ['背景','图层 1','图层 2','图层 3']);
    e.part('cancel').onclick();
    assert.equal(e.dialog.open, false);
    assert.equal(e.part('submit').onclick, null);
    assert.equal(e.stored().length, 1);
});

test('the mounted toolbar follows explicit model selection; a stale dialog cannot submit', async () => {
    const e = setup();
    const {ctx, harness} = e;
    const js = readFileSync(new URL('../../static/js/smart-canvas.js', import.meta.url), 'utf8');
    for(const name of ['IMAGE_RATIO_PRESETS', 'IMAGE_RATIO_PRESET_KEYS_BY_RATIO']){
        evaluate(ctx, js.match(new RegExp(`^const ${name} = [\\s\\S]*?;`, 'm'))[0]);
    }
    Object.assign(ctx, {engineSelect:harness.makeElement(), apiKindToggle:harness.makeElement(),
        RECENT_SMART_SETTINGS_KEY:'recent-test', smartImageToolbarHost:harness.element('smartImageToolbarHost')});
    evaluate(ctx, "settings.routingMode = 'auto'");
    const readButton = () => e.menu(false).match(/data-image-toolbar-action="layer-split"[^>]*>/)[0];
    let button = readButton();
    assert.match(button, / disabled/);
    ctx.scheduleSmartNodeFloatingMenuPosition = () => { button = readButton(); };
    ctx.setDynamicSetting('model', model, {human:true});
    assert.doesNotMatch(button, / disabled/);
    e.open();
    e.capability.layer_split = false;
    await e.part('submit').onclick();
    assert.equal(e.dialog.open, false);
    assert.equal(e.stored().length, 1);
    assert.match(harness.toasts.at(-1), /重新确认/);
});

function lostReply(e){
    const calls = [];
    const server = JSON.parse(JSON.stringify(evaluate(e.ctx, 'canvas')));
    e.ctx.fetch = async (url, options={}) => {
        calls.push({url, method:options.method || 'GET', body:options.body && JSON.parse(options.body)});
        if(options.method === 'PATCH'){
            return {ok:true,status:200,json:async()=>({saved:true, revision:1, saved_revision:1})};
        }
        if(url === '/api/canvases/unit-392'){
            const saved = e.ctx.FireflyProjectCanvasMutations.projectCanvasWithMutations(server, calls[0].body.mutations);
            return {ok:true,json:async()=>({canvas:{...saved, revision:1, updated_at:77}})};
        }
        return {ok:false, status:503, json:async () => ({})};
    };
    return calls;
}

async function confirmOnce(e, calls, title){
    const click = e.part('submit').onclick;
    await Promise.all([click(), click()]);
    assert.equal(e.dialog.open, false);
    assert.deepEqual(calls.map(c=>c.method), ['PATCH', 'GET', 'POST', 'GET']);
    const [saved,, submit, lookup] = calls;
    const target = saved.body.mutations.find(m=>m.op === 'upsert_node' && m.node.id !== 'src').node;
    assert.equal(target.type, 'smart-image');
    assert.equal(target.title, title);
    assert.deepEqual(target.images, []);
    assert.equal(target.pending, 1);
    const key = target.generationSubmissions[0].idempotencyKey;
    assert.ok(key);
    assert.equal(submit.url, '/api/project-library/unit-392/image-generation-tasks');
    assert.match(lookup.url, /\/image-generation-tasks\/by-idempotency\?/);
    assert.equal(new URLSearchParams(lookup.url.split('?')[1]).get('idempotency_key'), key);
    assert.equal(e.stored()[0].runSettings.count, 5);
    const {run_id, base_revision, ...payload} = submit.body;
    assert.equal(base_revision, 1);
    assert.deepEqual(target.generationSubmissions[0].requestPayload, payload);
    return {target, payload, key};
}

test('one confirmation saves a standalone marker first; a lost reply causes lookup only', async () => {
    const e = setup();
    const calls = lostReply(e);
    e.open();
    e.part('count').value = '3';
    e.part('count').onchange();
    assert.deepEqual(e.names.map(n => n.hidden), [false,false,false,true,true,true]);
    e.names[1].value = ' 狐狸 ';
    e.part('repair').checked = false;
    const {target, key, payload} = await confirmOnce(e, calls, '图层拆分 · 海报');
    assert.deepEqual(payload, {
        prompt:'图层拆分', routing_mode:'manual', provider_id:'fixture', model, reference_asset_ids:['art'],
        result_node_id:target.id, idempotency_key:key, n:1,
        size:'2048x2048', aspect_ratio:'1:1', resolution:'2k',
        image_parameters:{layer_split:{count:3,names:['背景','狐狸','图层 2'],repair_background:false}},
    });
});

test('#721 and #681 confirm a tier and count, never an amount', () => {
    const {zh,en} = setup().ctx.StudioI18n.entries();
    const html = readFileSync(new URL('../../static/smart-canvas.html', import.meta.url), 'utf8');
    assert.equal(zh['smart.layerSplitCost'], '按一次 2K 出图计费，以服务商实际扣费为准');
    assert.ok(html.includes(zh['smart.layerSplitCost']));
    for(const [key,tier] of [['smart.layerSplitCost','2K'],['smart.mattingSingleCost','1K']]){
        assert.match(en[key], new RegExp('one ' + tier + '.*provider', 'i'));
        for(const copy of [zh[key],en[key]]) assert.doesNotMatch(copy, /积分|credits?|\$|\d+\.\d+/i);
    }
});

test('#681 matting is a paid action below split for a single original on the chosen account only', () => {
    const e = setup('matting');
    const button = more => e.menu(more).match(/data-image-toolbar-action="matting"[^>]*>/)?.[0];
    assert.match(e.menu(false), /action="layer-split".*action="matting"/s);
    assert.match(button(false), /抠出物体.*AI 收费/);
    assert.doesNotMatch(button(false), / disabled/);
    assert.match(button(true), / disabled/);
    const statusSlots = () => e.menu(false).match(/ff-image-toolbar__action-status/g).length;
    const slots = statusSlots();
    e.ctx.providers.unshift({...e.provider, id:'other'});
    e.provider.image_models = [model];
    assert.match(button(false), / disabled/);
    assert.match(e.menu(false), /请手动选择支持抠图的服务商/);
    assert.equal(statusSlots(), slots, 'the mounted menu patches status text in place');
    e.open();
    assert.equal(e.dialog.open, false);
    e.provider.image_models.push(multi);
    assert.doesNotMatch(button(false), / disabled/);
    e.open();
    assert.equal(e.dialog.open, true);
    assert.equal(e.part('submit').disabled, true);
    assert.equal(e.part('placement').value, 'original');
    e.type('狐狸');
    assert.equal(e.part('submit').disabled, true);
    assert.ok(e.part('error').textContent);
    e.type('狐狸，松树');
    assert.equal(e.part('submit').disabled, false);
    e.part('cancel').onclick();
    assert.equal(e.part('submit').onclick, null);
    assert.equal(e.stored().length, 1);
    e.node().images[0].role = 'mask';
    assert.match(button(false), / disabled/);
});

test('#681 matting validates each object without dropping empty entries or billing an unseen route', async () => {
    const e = setup('matting');
    e.open();
    for(const value of [' ', '狐狸, ', '猫,,狗', '1,2,3,4,5,6,7', '狐'.repeat(121)]){
        e.type(value);
        assert.equal(e.part('submit').disabled, true);
        await e.part('submit').onclick();
        assert.equal(e.dialog.open, true);
    }
    e.type('🦊'.repeat(120) + ',2,3,4,5,6');
    assert.equal(e.part('submit').disabled, false);
    e.type('狐狸');
    assert.match(e.part('cost').textContent, /一次 1K/);
    e.part('objects').value = '狐狸,松树';
    await e.part('submit').onclick();
    assert.equal(e.stored().length, 1);
});

test('#681 stale source, selection, account or capability never creates a placeholder', async () => {
    for(const change of [
        e => { e.node().images[0].asset_id = 'other'; },
        e => evaluate(e.ctx, "canvasState.selectedIds=['src','other']"),
        e => { e.ctx.providers.push({...e.provider,id:'other'}); evaluate(e.ctx, "settings.provider_id='other'"); },
        e => evaluate(e.ctx, "settings.routingMode='auto'"),
        e => { e.provider.enabled = false; },
        e => { e.provider.name = '其他账户'; },
        e => { e.provider.image_model_capabilities[single].matting = true; },
    ]){
        const e = setup('matting');
        e.open();
        e.type('狐狸');
        change(e);
        await e.part('submit').onclick();
        assert.equal(e.dialog.open, false);
        assert.equal(e.stored().length, 1);
        assert.match(e.harness.toasts.at(-1), /重新确认/);
    }
});

for(const [line, objects, placement] of [[single,['狐狸'],'original'], [multi,['狐狸','松树','花'],'center']]){
    test('#681 ' + line + ' previews the exact line; retry keeps the paid payload after reopening', async () => {
        const e = setup('matting');
        const calls = lostReply(e);
        const one = line === single;
        e.open();
        e.part('placement').value = placement;
        e.type(one ? ' 狐狸 ' : ' 狐狸 ，松树, 花 ');
        const route = e.part('route').textContent;
        assert.match(route, /示例线路/);
        assert.ok(route.includes(line));
        assert.match(route, one ? /Runware/ : /原生/);
        assert.match(e.part('cost').textContent, one ? /一次 1K.*以服务商实际扣费为准/ : /一次 2K.*以服务商实际扣费为准/);
        const {target,key,payload} = await confirmOnce(e, calls, '抠出物体 · 海报');
        assert.deepEqual(payload, {
            prompt:'抠出物体', routing_mode:'manual', provider_id:'fixture', model:line, reference_asset_ids:['art'],
            result_node_id:target.id, idempotency_key:key, n:1, aspect_ratio:'1:1',
            ...(one ? {size:'1024x1024',resolution:'1k',background:'transparent',output_format:'png'}
                : {size:'2048x2048',resolution:'2k'}),
            image_parameters:{matting:{objects,placement}},
        });
        const reopened = editor([target]);
        prepareSync(reopened.ctx);
        evaluate(reopened.ctx, 'Date.now=()=>100000');
        const retry = lostReply(reopened);
        await reopened.ctx.lookupSavedImageSubmission(target.id, key);
        assert.deepEqual(retry.map(c=>c.method), ['GET']);
        retry.length = 0;
        reopened.ctx.ffDialog = {ask:async()=>true};
        await reopened.ctx.resolveSavedImageSubmission(target.id, key, 'retry');
        const posts = retry.filter(c=>c.method === 'POST');
        assert.equal(posts.length, 1);
        const {base_revision,run_id,idempotency_key,...rest} = posts[0].body;
        assert.notEqual(idempotency_key,key);
        assert.deepEqual({...rest,idempotency_key:key},payload);
    });
}

test('terminal receipt loads the complete group from the authoritative canvas without replacing local edits', async () => {
    const taskId = 'project_img_721';
    const title = '图层拆分 · 海报';
    const pending = {id:'layer0', type:'smart-image', title, x:400, y:10, images:[], pending:1,
        pendingTasks:[{taskId, kind:'image', count:1}]};
    const {ctx,node,stored} = editor([{id:'src', type:'smart-image', x:0, y:0, images:[source]}, pending]);
    prepareSync(ctx);
    const layers = ['背景','狐狸','标题'].map((name, layer_index) => ({
        id:'layer'+layer_index, type:'smart-image', title:name, x:420+layer_index*12, y:80+layer_index*156,
        w:160, h:120, scale:1, images:[{asset_id:layer_index ? 'same-pixels' : 'bg', kind:'image', layer_index, name, output_id:'out'+layer_index}]
    }));
    const group = {id:'g', type:'smart-group', title, items:layers.map(n=>n.id), x:400, y:10, w:240, h:520,
        layerSplit:{requested:4,returned:3,recovered:true}};
    const record = {id:'h', task_id:taskId, result_node_id:'layer0', layer_group_id:'g', status:'succeeded',
        outputs:layers.map(n=>n.images[0])};
    const remote = {...JSON.parse(JSON.stringify(evaluate(ctx,'canvas'))), revision:3, updated_at:500,
        nodes:[stored()[0],...layers,group],history:[record]};
    const gets = [];
    ctx.fetch = async (url,options) => {
        gets.push([url,options?.method || 'GET']);
        return {ok:true,json:async()=>({canvas:remote})};
    };
    node().x = 66;
    ctx.scheduleSave();
    ctx.absorbProjectGenerationResult({history_recorded:true, history_record:record, project_revision:2,
        result_node_id:'layer0', final_node:{...layers[0],x:399}}, taskId);
    assert.equal(await ctx.refreshSmartCanvasAuthority(ctx.smartCanvasPendingState()), true);
    assert.deepEqual(gets, [['/api/canvases/unit-392','GET']]);
    assert.equal(node().x, 66);
    assert.equal(node('layer0').x, 420);
    assert.equal(node('layer0').title, '背景');
    assert.deepEqual(stored().slice(1,4).map(n=>n.images[0].layer_index), [0,1,2]);
    const refs = ctx.smartGroupImageRefs(node('g'));
    const {layers:exported} = ctx.smartGroupExportLayers(node('g'), refs.reverse());
    assert.deepEqual(Array.from(exported, layer=>layer.name), ['背景','狐狸','标题']);
    const html = ctx.nodeBodyHtml(node('g'));
    assert.match(html,/图层拆分 · 海报/);
    assert.match(html,/超时后已取回/);
    assert.match(html,/模型返回了 3 层（请求 4 层）/);
    node('g').layerSplit.kind = 'matting';
    node('g').title = '抠出物体 · 海报';
    const matting = ctx.nodeBodyHtml(node('g'));
    assert.match(matting, /抠出物体 · 海报/);
    assert.match(matting, /超时后已取回/);
    assert.match(matting, /模型返回了 3 个物体（请求 4 个物体）/);
    assert.doesNotMatch(matting, /3 层/);
});
