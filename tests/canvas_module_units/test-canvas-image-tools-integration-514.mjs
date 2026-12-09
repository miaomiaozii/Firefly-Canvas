import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {createCanvasContext, evaluate, fromContext, loadModules} from './harness.mjs';
import {Element} from './history-dom-493.mjs';

const project = 'project-514';
const media = (id, projectId = project) => `/api/project-library/${projectId}/media/${id}`;
const endpoint = op => `/api/project-library/${project}/image-tools/${op}`;
const image = (id, name = `${id}.png`, fields = {}) => ({asset_id:id, name, kind:'image', url:media(id), ...fields});
const file = (source, output) => ({...image(output), source_asset_id:source, mime_type:'image/png', size:1024});
const node = (id, images) => ({id, type:'smart-image', created_at:123, images});
const mask = (id, source, name) => image(id, name, {role:'mask', ...(source ? {source_media_id:source} : {})});
const json = (payload, status = 200) => ({ok:status < 400, status, json:async () => payload});

function boot(nodes, {selected = nodes.map(n => n.id), thumb = nodes[0]?.id, index = 0} = {}) {
    const {ctx, harness} = createCanvasContext();
    loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'project-canvas-mutations.js', 'canvas-media-history.js', 'canvas-undo.js', 'canvas-image-editor.js']);
    const requests = [], toasts = [], decoded = [], dimensions = new Map(), saves = [], panels = [];
    harness.element('toast');
    const toolbar = {id:'image-tools-anchor'};
    ctx.document.querySelector = sel => sel === `[data-image-toolbar="${thumb}"]` ? toolbar : null;
    Object.assign(ctx, {
        StudioI18n:{t:key => key === 'imageTools.errorDetail' ? `imageTools.errorDetail: {reason}` : key},
        canvasId:project, sourceProjectId:project, canvas:{id:project, project_id:project, format:'firefly-canvas-v1', connections:[], markedAssetIds:['a']},
        FormData, CSS:{escape:s => s},
        canvasForStorage: ({source}) => ({...source, nodes:source.nodes.map(n => ({...n, images:n.images.map(ctx.mediaItemForStorage)}))}),
        isProjectCanvasData: () => ctx.canvas.format === 'firefly-canvas-v1',
        smartProjectId: () => ctx.canvas.project_id,
        mediaKindForItem: item => item.kind,
        render: () => {}, scheduleSave: () => saves.push('save'),
        smartNodeToolbarImageIndex: n => ctx.canvasState.selectedImage.nodeId === n.id ? ctx.canvasState.selectedImage.index : 0,
        selectedNodeIds: () => ctx.canvasState.selectedIds,
        Image: class {
            set src(url) {
                decoded.push(url);
                const size = dimensions.get(url);
                [this.naturalWidth, this.naturalHeight] = size || [0, 0];
                this.loaded = size ? Promise.resolve() : Promise.reject(new Error('cannot decode'));
                this.loaded.then(() => this.onload?.(), () => this.onerror?.());
            }
            decode() { return this.loaded; }
        },
        ffToast:{
            success: (message, options) => toasts.push({type:'success', message, options}),
            error: message => toasts.push({type:'error', message}),
            info: message => toasts.push({type:'info', message}),
        },
        CanvasImageColor:{open(options) {
            const panel = {options, close:() => options.onClose?.('cancel'), reposition:() => panel.positions++, positions:0};
            panels.push(panel);
            return panel;
        }},
    });
    evaluate(ctx, 'canvas = window.canvas');
    Object.assign(ctx.canvasState, {nodes, selectedIds:selected, selectedId:thumb, selectedImage:{nodeId:thumb, index}});
    let transport = async (url, init) => {
        assert.equal(url, endpoint('flip'));
        const {asset_ids} = JSON.parse(init.body);
        return json({files:asset_ids.toReversed().map(id => file(id, `${id}-flipped`))});
    };
    ctx.fetch = (url, init) => {
        requests.push({url, init});
        return transport(url, init);
    };
    return {
        ctx, harness, requests, toasts, decoded, dimensions, saves, panels,
        transport(fn) { transport = fn; },
        get undo() { return evaluate(ctx, 'undoStack'); },
    };
}

function deferred() {
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    return {promise, resolve};
}

test('selected thumbnails and bound masks flip once, matched by source, with one guarded undo', async () => {
    const first = node('n1', [image('a'), image('b'), mask('ma', 'a'), mask('mb', 'b')]);
    const second = node('n2', [image('c'), mask('mc', 'c')]);
    const h = boot([first, second], {index:1});
    assert.equal(await h.ctx.flipImageToolSelection('n1', 'vertical'), true);
    assert.equal(h.requests.length, 1);
    assert.equal(h.requests[0].url, endpoint('flip'));
    assert.equal(h.requests[0].init.method, 'POST');
    assert.deepEqual(JSON.parse(h.requests[0].init.body), {asset_ids:['b','mb','c','mc'], direction:'vertical'});
    assert.deepEqual(first.images.map(i => i.asset_id), ['a','b-flipped','ma','mb-flipped']);
    assert.deepEqual(second.images.map(i => i.asset_id), ['c-flipped','mc-flipped']);
    assert.equal(first.images[3].source_media_id, 'b-flipped');
    assert.equal(second.images[1].source_media_id, 'c-flipped');
    assert.equal(h.undo.length, 1);
    assert.deepEqual(fromContext(h.undo[0].nodes.map(n => n.images.map(i => i.asset_id))), [['a','b','ma','mb'], ['c','mc']]);
    assert.deepEqual(h.saves, ['save']);

    const action = h.toasts.find(t => t.type === 'success')?.options?.action;
    assert.equal(typeof action?.run, 'function');
    h.ctx.pushUndo();
    first.title = 'a later human edit';
    h.ctx.finalizePendingCanvasUndo();
    action.run();
    assert.equal(h.undo.length, 2);
    assert.equal(first.title, 'a later human edit');
});

test('success toast undoes the complete batch when its exact entry is still on top', async () => {
    const h = boot([node('n1', [image('a'), mask('m', 'a')]), node('n2', [image('b')])]);
    assert.equal(await h.ctx.flipImageToolSelection('n1', 'horizontal'), true);
    const action = h.toasts.find(t => t.type === 'success').options.action;
    h.transport(async (url, init) => {
        assert.equal(url, `/api/project-library/${project}/media`);
        assert.equal(init, undefined);
        return json({items:['a','m','b'].map(asset_id => ({asset_id}))});
    });
    await action.run();
    const restored = h.ctx.canvasState.nodes;
    assert.deepEqual(fromContext(restored.map(n => n.images.map(i => i.asset_id))), [['a','m'], ['b']]);
    assert.equal(restored[0].images[1].source_media_id, 'a');
    assert.equal(h.undo.length, 0);
    assert.equal(evaluate(h.ctx, 'redoStack.length'), 1);
});

test('late flip rejects thumbnail change, deselection, in-place edit, mask replacement/addition, recreation and project or view switch', async t => {
    const staleChanges = {
        thumbnail: (h) => { h.ctx.canvasState.selectedImage.index = 1; },
        deselection: h => { h.ctx.canvasState.selectedIds = ['n1']; },
        occurrence: (_, first) => { first.images[0].name = 'new.png'; },
        mask: (_, first) => { first.images[2] = {...first.images[2]}; },
        'new mask': (_, first) => { first.images.push(mask('new-mask', 'a')); },
        recreation: (h, first) => { h.ctx.canvasState.nodes[0] = {...first, created_at:456}; },
        project: h => { h.ctx.canvas.project_id = 'other-project'; },
        view: h => { h.ctx.canvas.format = 'classic'; },
    };
    for(const [name, change] of Object.entries(staleChanges)) await t.test(name, async () => {
        const first = node('n1', [image('a'), image('b'), mask('m', 'a')]);
        const second = node('n2', [image('c')]);
        const h = boot([first, second]);
        const waiting = deferred();
        h.transport(() => waiting.promise);
        const pending = h.ctx.flipImageToolSelection('n1', 'horizontal');
        await Promise.resolve();
        change(h, first);
        waiting.resolve(json({files:[file('a','af'), file('m','mf'), file('c','cf')]}));
        assert.equal(await pending, false);
        assert.equal(first.images[0].asset_id, 'a');
        assert.equal(second.images[0].asset_id, 'c');
        assert.equal(h.undo.length, 0);
        assert.deepEqual(h.saves, []);
        assert.equal(h.toasts.at(-1)?.message, 'smart.imageEditTargetChanged');
    });
});

test('invalid flip batch is atomic and retry uses the new direction', async () => {
    const first = node('n1', [image('a')]);
    const second = node('n2', [image('b')]);
    const h = boot([first, second]);
    h.transport(() => json({files:[file('a','af'), file('a','other')]}));
    assert.equal(await h.ctx.flipImageToolSelection('n1', 'horizontal'), false);
    assert.deepEqual([first.images[0].asset_id, second.images[0].asset_id], ['a','b']);
    assert.equal(h.undo.length, 0);
    h.transport(() => json({files:[file('b','bv'), file('a','av')]}));
    assert.equal(await h.ctx.flipImageToolSelection('n1', 'vertical'), true);
    assert.deepEqual(h.requests.map(({init}) => JSON.parse(init.body).direction), ['horizontal', 'vertical']);
    assert.deepEqual([first.images[0].asset_id, second.images[0].asset_id], ['av','bv']);
    assert.equal(h.undo.length, 1);
});

test('a legacy mask requires exactly one old derived name and matching decoded pixels', async () => {
    const first = node('n1', [image('a', 'shared.png'), image('b', 'shared.jpg'), mask('m', '', 'shared_mask.png')]);
    const h = boot([first]);
    for(const id of ['a','b','m']) h.dimensions.set(media(id), [30, 40]);
    assert.equal(await h.ctx.flipImageToolSelection('n1', 'horizontal'), false);
    assert.equal(h.requests.length, 0);
    assert.equal(h.undo.length, 0);
    assert.equal(h.toasts.at(-1)?.message, 'imageTools.maskAmbiguous');
    h.dimensions.set(media('b'), [30, 20]);
    assert.equal(await h.ctx.flipImageToolSelection('n1', 'horizontal'), true);
    assert.deepEqual(JSON.parse(h.requests[0].init.body).asset_ids, ['a','m']);
    assert.equal(first.images[2].source_media_id, 'a-flipped');
    assert.ok(h.decoded.includes(media('a')) && h.decoded.includes(media('b')) && h.decoded.includes(media('m')));
});

test('internal mask attachment owns its bytes and binds to the live source after a title rebase', async () => {
    const original = node('n1', [image('a', 'source.png')]);
    const h = boot([original]);
    const draw = h.harness.element('editDrawCanvas');
    const rgba = [255, 255, 255, 255];
    const pixels = {getImageData:() => ({data:rgba}), createImageData:() => ({data:[]}), putImageData() {}};
    Object.assign(draw, {width:1, height:1, getContext:() => pixels});
    const create = h.ctx.document.createElement;
    h.ctx.document.createElement = tag => tag === 'canvas' ? {
        getContext:() => pixels, toBlob:done => done(new Blob(['mask'], {type:'image/png'}))
    } : create(tag);
    evaluate(h.ctx, `cropState = {nodeId:'n1', imageIndex:0}`);
    h.ctx.currentEditImage = () => ({node:h.ctx.canvasState.nodes[0], index:0});
    h.ctx.importProjectMediaReference = item => item;
    const started = deferred(), uploaded = deferred();
    h.transport((url, init) => {
        assert.equal(url, '/api/ai/upload');
        assert.equal(init.body.get('files').name, 'source_mask.png');
        started.resolve();
        return uploaded.promise;
    });
    const pending = h.ctx.applyImageMask();
    await started.promise;
    const rebased = {...structuredClone(original), title:'A subsequent title edit'};
    h.ctx.canvasState.nodes[0] = rebased;
    evaluate(h.ctx, 'cropState = null');
    uploaded.resolve(json({files:[image('attached-mask','source_mask.png')]}));
    await pending;
    assert.equal(original.images.length, 1);
    assert.equal(rebased.title, 'A subsequent title edit');
    assert.equal(rebased.images.length, 2);
    const attached = h.ctx.mediaItemForStorage(rebased.images[1]);
    assert.equal(attached.asset_id, 'attached-mask');
    assert.equal(attached.source_media_id, 'a');
    assert.equal(attached.role, 'mask');
    assert.equal(h.undo.length, 1);
});

function colorChange(target, encoded, params = {exposure:1}) {
    return {target, file:encoded, metadata:{source_asset_id:target.source_asset_id, op:'color', params, algo_version:1}};
}

test('color persists provenance, reopens and encodes from full original pixels, then restores a retained original', async () => {
    const first = node('n1', [image('a', 'original.png', {marked:true}), mask('m', 'a')]);
    const h = boot([first]);
    const png = new Blob(['pixels'], {type:'image/png'});
    h.dimensions.set(media('a'), [4000, 3000]);
    let result = 'colored1';
    h.transport((url, init) => {
        if(url.endsWith('/media')) return json({items:[{...image('a','original.png'), original_url:media('a')}]});
        assert.equal(url, endpoint('color-encode'));
        assert.equal(init.method, 'POST');
        assert.equal(init.body.get('source_asset_id'), 'a');
        assert.deepEqual([...init.body.keys()], ['source_asset_id','pixels']);
        assert.equal(init.body.get('pixels').type, 'image/png');
        return json({file:file('a', result)});
    });
    h.ctx.openImageToolColor('n1');
    const {options:firstPanel} = h.panels[0];
    assert.equal(firstPanel.anchor().id, 'image-tools-anchor');
    let [target] = firstPanel.targets;
    const pixels = await firstPanel.loadImage(target.url, target);
    assert.equal(pixels.naturalWidth, 4000);
    const output = await firstPanel.encode(target, png);
    await firstPanel.commit([colorChange(target, output)]);
    assert.equal(first.images[0].asset_id, 'colored1');
    assert.equal(first.images[0].marked, undefined);
    assert.equal(first.images[1].source_media_id, 'colored1');
    assert.deepEqual(fromContext(h.ctx.mediaItemForStorage(first.images[0]).edit), colorChange(target, output).metadata);
    assert.equal(h.undo.length, 1);
    h.panels[0].close();

    h.ctx.openImageToolColor('n1');
    const {options:nextPanel} = h.panels[1];
    [target] = nextPanel.targets;
    assert.equal(target.url, media('a'));
    assert.equal(target.current.exposure, 1);
    h.ctx.repositionImageToolColor();
    assert.equal(h.panels[1].positions, 1);
    result = 'colored2';
    await nextPanel.loadImage(target.url, target);
    await nextPanel.commit([colorChange(target, await nextPanel.encode(target, png), {exposure:2})]);
    assert.equal(first.images[0].asset_id, 'colored2');
    assert.equal(first.images[0].edit.source_asset_id, 'a');
    assert.deepEqual(h.decoded, [media('a'), media('a')]);
    assert.equal(await h.ctx.restoreImageToolOriginal('n1'), true);
    assert.equal(first.images[0].asset_id, 'a');
    assert.equal(first.images[0].name, 'original.png');
    assert.equal(first.images[0].edit, undefined);
    assert.equal(first.images[1].source_media_id, 'a');
    assert.deepEqual(h.ctx.canvas.markedAssetIds, ['a']);
    assert.equal(h.undo.length, 3);
});

const detailSource = readFileSync(new URL('../../static/js/smart-canvas.js', import.meta.url), 'utf8');
const detailStart = detailSource.indexOf('function openSmartImageDetail(');
const openCanvasDetailSource = detailSource.slice(detailStart, detailSource.indexOf('\n}', detailStart) + 2);
const imageAppearance = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');

function detailElement(element){
    const events = new Map();
    Object.defineProperties(element, {
        dataset:{value:element.dataset},
        disabled:{value:element.disabled, writable:true},
        innerHTML:{get(){return imageAppearance.get.call(this);}, set(html){
            imageAppearance.set.call(this, html);
            const bind = parent => parent.children.forEach(child => { detailElement(child); bind(child); });
            bind(this);
        }},
    });
    element.classList.add = name => { element.attrs.class = `${element.attrs.class || ''} ${name}`; };
    element.classList.remove = name => { element.attrs.class = (element.attrs.class || '').split(' ').filter(c => c !== name).join(' '); };
    element.addEventListener = (type, run) => events.set(type, run);
    element.replaceChildren = () => {element.children = [];};
    element.click = () => !element.disabled && !element.hidden && (element.onclick || events.get('click'))?.({preventDefault(){},stopPropagation(){}});
    return element;
}

function detailBoot(nodes, history){
    const h = boot(nodes);
    const {ctx} = h;
    const calls = {download:[],copy:[],editor:[],deleted:[]};
    ctx.canvas.history = history;
    ctx.StudioI18n.lang = () => 'en';
    ctx.document.body = detailElement(new Element('body'));
    ctx.document.createElement = tag => detailElement(new Element(tag));
    ctx.document.getElementById = id => id === 'smartHistoryLightbox' ? ctx.document.body.children[0] || null : h.harness.elementsById.get(id) || null;
    ctx.document.querySelector = selector => selector === '#smartHistoryLightbox.open' && ctx.document.body.children[0]?.matches('.open') ? ctx.document.body.children[0] : null;
    ctx.document.querySelectorAll = selector => ctx.document.body.querySelectorAll(selector);
    Object.assign(ctx, {
        imageForDisplay:item => item, displayMediaUrl:item => item.url, modelDisplayName:model => model,
        copyMediaSizeFields:(_source, target) => target,
        smartPreviewImgHtml:item => `<img src="${item.url}">`, smartImageNameFromUrl:url => url.split('/').at(-1),
        bindSmartPreviewImageFallbacks(){}, esc:value => String(value), escapeAttr:value => String(value), escapeHtml:value => String(value),
        smartMediaPreviewUrl:item => item.preview_url,
        refreshIcons(){},
        downloadPreviewFile:(item, ...options) => calls.download.push({item, options}),
        copySmartHistoryImageUpscaled:async(item, edge) => calls.copy.push({item,edge}),
        openImageEditor:(id, index) => calls.editor.push([id, ctx.canvasState.nodes.find(n => n.id === id).images[index].asset_id]),
        setImageEditMode(){},
        deleteSmartProjectOriginal:(...args) => calls.deleted.push(args),
    });
    evaluate(ctx, openCanvasDetailSource);
    return {...h,calls, box:() => ctx.document.getElementById('smartHistoryLightbox'),
        find:selector => ctx.document.getElementById('smartHistoryLightbox').querySelector(selector),
        shown:() => ctx.document.getElementById('smartHistoryLightbox').querySelector('.smart-log-detail-image').src};
}

const generated = image('a', 'generated-1.png', {output_id:'output-a'});
const sibling = image('b', 'generated-2.png', {output_id:'output-b'});
const log = {id:'log-700', type:'online-image', prompt:'Recorded generation prompt', createdAt:100000,
    model:'Recorded-model', outputs:[generated,sibling]};

for(const op of ['color','mirror']) test(`#700: ${op} detail preserves source metadata and acts on the displayed image`, async () => {
    const n = node('n1', [{...generated},{...sibling}]);
    const h = detailBoot([n], [log]);
    if(op === 'mirror') assert.equal(await h.ctx.flipImageToolSelection('n1','horizontal'),true);
    else {
        h.dimensions.set(media('a'),[2400,1600]);
        h.transport(() => json({file:file('a','a-colored')}));
        h.ctx.openImageToolColor('n1');
        const {options} = h.panels[0];
        const [target] = options.targets;
        await options.loadImage(target.url,target);
        const encoded = await options.encode(target,new Blob(['adjusted pixels'],{type:'image/png'}));
        await options.commit([colorChange(target,encoded)]);
    }
    const current = n.images[0];
    assert.equal(current.output_id,generated.output_id);
    assert.notEqual(current.asset_id,generated.asset_id);
    h.ctx.canvasState.nodes.push(node('another-copy',[{...current}]));
    h.ctx.openSmartImageDetail(n.id,0);
    assert.equal(h.shown(),current.url);
    assert.equal(h.find('.smart-log-detail-prompt').textContent,log.prompt);
    assert.equal(h.find('.smart-log-detail-model').textContent,log.model);
    assert.equal(h.find('.smart-log-detail-filename').querySelector('dd').textContent,current.name);
    assert.notEqual(h.find('.smart-log-detail-time').textContent,'canvas.historyUnrecorded');
    assert.ok(h.find('.smart-log-detail-delete-original').hidden);
    h.find('.smart-log-detail-delete-original').click();
    assert.deepEqual(h.calls.deleted,[]);
    h.find('.smart-log-detail-download').click();
    assert.equal(h.calls.download[0].item.url,current.url);
    assert.equal(h.calls.download[0].item.name,current.name);
    assert.equal(h.calls.download[0].options[0].name,current.name);
    await h.find('[data-upscale-tier="2k"]').click();
    await h.find('[data-upscale-tier="4k"]').click();
    assert.deepEqual(h.calls.copy.map(({item,edge}) => [item.url,edge]),[[current.url,2048],[current.url,4096]]);
    h.find('[data-smart-log-detail-mode="preview"]').click();
    h.find('[data-smart-log-detail-mode="crop"]').click();
    assert.deepEqual(h.calls.editor,[[n.id,current.asset_id],[n.id,current.asset_id]]);
    n.images[0] = generated;
    h.find('[data-smart-log-detail-mode="preview"]').click();
    assert.equal(h.calls.editor.length,2);
    n.images[0] = current;

    h.find('[data-smart-log-detail-output-nav="next"]').click();
    assert.equal(h.shown(),sibling.url);
    assert.ok(h.find('.smart-log-detail-filename').hidden);
    assert.equal(h.find('.smart-log-detail-delete-original').hidden,false);
    h.find('[data-smart-log-detail-output-nav="previous"]').click();
    assert.equal(h.shown(),current.url);
    assert.equal(h.find('.smart-log-detail-delete-original').hidden,true);

    h.ctx.closeSmartHistoryLightbox();
    h.ctx.openSmartHistoryDetail({url:generated.url,historyId:log.id,outputIndex:0});
    assert.equal(h.shown(),generated.url);
    assert.equal(h.find('.smart-log-detail-delete-original').hidden,false);
});

test('#700: a cropped detail hides upstream geometry while its original sibling still reports drift', () => {
    const original = {...generated,natural_w:1024,natural_h:1024};
    const other = {...sibling,natural_w:1536,natural_h:1024};
    const cropped = image('a-crop','cropped.png',{output_id:original.output_id,natural_w:512,natural_h:1024});
    const record = {...log,gemini_image_config:{aspectRatio:'1:1',imageSize:'1K'},outputs:[original,other]};
    const n = node('n1',[cropped,other]);
    const h = detailBoot([n],[record]);

    h.ctx.openSmartImageDetail(n.id,0);
    assert.equal(h.shown(),cropped.url);
    const geometry = h.find('.smart-log-detail-geometry');
    const requested = h.find('.smart-log-detail-requested-size');
    const actual = h.find('.smart-log-detail-actual-size');
    const warning = h.find('.smart-log-detail-size-warning');
    assert.equal(geometry.hidden,true,'a derivative is not evidence of provider geometry');
    assert.equal(warning.hidden,true);
    assert.equal(warning.textContent,'');

    h.find('[data-smart-log-detail-output-nav="next"]').click();
    assert.equal(h.shown(),other.url);
    assert.equal(geometry.hidden,false);
    assert.ok(requested.textContent);
    assert.ok(actual.textContent);
    assert.equal(warning.hidden,false,'the original still reports a real ratio mismatch');

    h.find('[data-smart-log-detail-output-nav="previous"]').click();
    assert.equal(h.shown(),cropped.url);
    assert.equal(geometry.hidden,true);
    assert.equal(warning.hidden,true);
    assert.equal(warning.textContent,'');
    assert.equal(requested.textContent,'');
    assert.equal(actual.textContent,'');
});

test('#700: undo, redo and a fresh canvas load use their own stored image without mutating history', async () => {
    const n = node('n1',[{...generated}]);
    const h = detailBoot([n],[log]);
    assert.equal(await h.ctx.flipImageToolSelection(n.id,'vertical'),true);
    const edited = n.images[0];
    h.transport(url => {
        assert.ok(url.endsWith('/media'));
        return json({items:[{asset_id:generated.asset_id},{asset_id:edited.asset_id}]});
    });
    await h.ctx.performUndo();
    h.ctx.openSmartImageDetail(n.id,0);
    assert.equal(h.shown(),generated.url);
    assert.equal(h.find('.smart-log-detail-delete-original').hidden,false);
    h.ctx.closeSmartHistoryLightbox();
    await h.ctx.performRedo();
    h.ctx.openSmartImageDetail(n.id,0);
    assert.equal(h.shown(),edited.url);
    assert.equal(h.find('.smart-log-detail-delete-original').hidden,true);

    const saved = JSON.parse(JSON.stringify(h.ctx.mediaReferencesForStorage({nodes:h.ctx.canvasState.nodes,history:h.ctx.canvas.history})));
    assert.equal(saved.nodes[0].images[0].output_id,generated.output_id);
    assert.equal(saved.nodes[0].images[0].url,undefined);
    const hydrated = h.ctx.hydrateProjectMediaReferences(saved);
    const loaded = detailBoot(hydrated.nodes,hydrated.history);
    loaded.ctx.openSmartImageDetail(n.id,0);
    assert.equal(loaded.shown(),edited.url);
    assert.equal(loaded.find('.smart-log-detail-prompt').textContent,log.prompt);
    assert.equal(hydrated.history[0].outputs[0].url,generated.url);
});

test('color cannot partially publish a selected batch if a mask changes after encode', async () => {
    const first = node('n1', [image('a'), mask('m', 'a')]);
    const second = node('n2', [image('b'), mask('n', 'b')]);
    const h = boot([first, second]);
    const png = new Blob(['pixels'], {type:'image/png'});
    h.transport((url, init) => {
        assert.equal(url, endpoint('color-encode'));
        assert.equal(init.mode, 'same-origin');
        assert.equal(init.redirect, 'error');
        const id = init.body.get('source_asset_id');
        return json({file:file(id, `${id}-color`)});
    });
    async function encoded(panel){
        const changes = [];
        for(const target of panel.targets) changes.push(colorChange(target, await panel.encode(target, png)));
        return changes;
    }
    const original = h.ctx.openImageToolColor('n1').options;
    const batch = await encoded(original);
    second.images[1] = mask('changed-mask', 'b');
    await assert.rejects(() => original.commit(batch), /smart.imageEditTargetChanged/);
    assert.deepEqual([first.images[0].asset_id, second.images[0].asset_id], ['a','b']);
    assert.equal(h.undo.length, 0);
    const retry = h.ctx.openImageToolColor('n1').options;
    await retry.commit(await encoded(retry));
    assert.deepEqual([first.images[0].asset_id, second.images[0].asset_id], ['a-color','b-color']);
    assert.deepEqual([first.images[1].source_media_id, second.images[1].source_media_id], ['a-color','b-color']);
    assert.equal(h.undo.length, 1);
    assert.deepEqual(h.saves, ['save']);
});

test('color backend reasons reach the panel, and stale restore never writes', async () => {
    const first = node('n1', [image('current', 'colored.png', {edit:{source_asset_id:'a', op:'color', params:{}, algo_version:1}})]);
    const h = boot([first]);
    h.transport(() => json({detail:{code:'unsupported_media_kind', message:'specific image error'}}, 415));
    h.ctx.openImageToolColor('n1');
    const {options} = h.panels[0];
    await assert.rejects(() => options.encode(options.targets[0], new Blob(['x'], {type:'image/png'})));
    assert.match(options.translate('imageColor.applyError'), /specific image error/);
    assert.equal(h.undo.length, 0);
    assert.equal(await h.ctx.restoreImageToolOriginal('n1'), false);
    h.transport(() => json({items:[]}));
    assert.equal(await h.ctx.restoreImageToolOriginal('n1'), false);
    const waiting = deferred();
    h.transport(() => waiting.promise);
    const restoring = h.ctx.restoreImageToolOriginal('n1');
    first.images[0] = image('later');
    waiting.resolve(json({items:[{...image('a'), original_url:media('a')}] }));
    assert.equal(await restoring, false);
    assert.equal(first.images[0].asset_id, 'later');
    assert.equal(h.undo.length, 0);
    assert.deepEqual(h.saves, []);
});
