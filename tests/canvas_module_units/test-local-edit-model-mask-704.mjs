import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {evaluate, JS_DIR, loadModules} from './harness.mjs';
import {declarations, editor as baseEditor} from './smart-human-handlers-harness-392.mjs';

// #704 R1 实测 1K 单张上游成本 0.047013 USD；提示按美元写（积分随 soon 汇率变化，#703 统一），不能低于它。
const MEASURED_1K = 0.047013;
const i18n = readFileSync(path.join(JS_DIR, 'i18n', 'smart-canvas.js'), 'utf8');
const css = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');

function editor(node){
    const e = baseEditor([
        {id:'source', type:'smart-image', images:[{asset_id:'picked'}]},
        {id:'target', type:'local-edit', source_media_id:'picked', original_asset_id:'picked', prompt:'paint a cat', ...node},
    ]);
    e.ctx.CSS = {escape:value => value};
    loadModules(e.ctx, ['canvas-node-ops.js']);
    evaluate(e.ctx, "canvas.connections=[{from:'source',to:'target',kind:'input',role:'original'}]");
    return e;
}

function fakeCanvases(e, painted){
    const made = [];
    const original = e.ctx.document.createElement;
    e.ctx.document.createElement = tag => {
        if(String(tag).toLowerCase() !== 'canvas') return original(tag);
        const ops = [];
        const el = {width:0, height:0, ops, put:null, toDataURL:type => `data:${type};base64,MASK${made.indexOf(el)}`};
        const ctx = new Proxy({ops}, {
            get(target, key){
                if(key === 'getImageData') return (x, y, w, h) => {
                    const data = new Uint8ClampedArray(w * h * 4);
                    painted.forEach(([index, alpha]) => { data[index * 4] = 255; data[index * 4 + 3] = alpha; });
                    return {data};
                };
                if(key === 'createImageData') return (w, h) => ({data:new Uint8ClampedArray(w * h * 4)});
                if(key === 'putImageData') return image => { el.put = Array.from(image.data); };
                if(key in target) return target[key];
                return (...args) => ops.push([key, ...args]);
            },
            set(target, key, value){ ops.push([key, value]); target[key] = value; return true; },
        });
        el.getContext = () => ctx;
        made.push(el);
        return el;
    };
    return made;
}

function captureRequests(e){
    const requests = [];
    e.ctx.fetch = async(url, opts) => {
        if(url.endsWith('/media')) return {ok:true, json:async() => ({items:[{asset_id:'picked'}]})};
        assert.ok(url.endsWith('/local-edit'));
        requests.push(opts.body);
        return {ok:true, json:async() => ({assets:{}})};
    };
    return requests;
}

function priceFrom(key, lang){
    const row = i18n.match(new RegExp(`"${key}": \\{ zh: "([^"]+)", en: "([^"]+)" \\}`));
    assert.ok(row, `${key} must be translated`);
    return lang === 'zh' ? row[1] : row[2];
}

test('#704 model-mask mode sits beside the other modes with a price hint that is never below the measured charge', () => {
    const e = editor({mode:'mask', selection:[], generation_resolution:'1k'});
    const html = e.ctx.localEditBodyHtml(e.node('target'));
    assert.match(html, /data-local-edit-mode="modify" class=""/);
    assert.match(html, /data-local-edit-mode="retain" class=""/);
    assert.match(html, /data-local-edit-mode="mask" class="active">smart\.localModelMask</);
    assert.match(html, /data-local-edit-mask-price[^>]*>smart\.localEditMaskPrice</);
    assert.match(html, /data-local-edit-preserve-outside[^>]* checked/);
    assert.match(html, /data-local-edit-brush/);
    assert.match(html, /data-local-edit-resolution/);
    assert.match(html, /smart\.localEditHintMask/);
    assert.doesNotMatch(html, /data-local-edit-size|data-local-edit-shape|data-local-edit-ratio/,
        'the Runware size follows the original ratio, so a free size picker would be ignored');

    e.node('target').generation_resolution = '2k';
    assert.match(e.ctx.localEditBodyHtml(e.node('target')), /data-local-edit-mask-price[^>]*>smart\.localEditMaskPriceUnmeasured</);
    e.node('target').mode = 'modify';
    assert.doesNotMatch(e.ctx.localEditBodyHtml(e.node('target')), /data-local-edit-mask-price/);

    for(const lang of ['zh', 'en']){
        const text = priceFrom('smart.localEditMaskPrice', lang);
        assert.match(text, lang === 'zh' ? /1K 约 US\$\d+\.\d{4}\/张/ : /1K about \$\d+\.\d{4} per image/);
        assert.doesNotMatch(text, /积分\/张|credits\/image/);
        const amount = Number(text.match(/(\d+\.\d+)/)[1]);
        assert.ok(amount >= MEASURED_1K, `${lang} hint ${amount} is below the measured ${MEASURED_1K}`);
        assert.match(text, lang === 'zh' ? /估算.*非账单/ : /estimate.*not a bill/i);
        assert.match(priceFrom('smart.localEditMaskPriceUnmeasured', lang), lang === 'zh' ? /非账单/ : /not a bill/i);
    }
    assert.equal(priceFrom('smart.localModelMask', 'zh'), '模型重绘（蒙版）');
});

for(const mode of ['modify', 'mask']){
    test(`#715 ${mode} shows #703’s checkerboard behind the original, not on the drawing canvas`, () => {
        const e = editor({mode});
        const html = e.ctx.localEditBodyHtml(e.node('target'));
        assert.match(html, /<img data-local-edit-preview src="[^"]+\/media\/picked"[^>]*><canvas data-local-edit-selection-canvas/);
        const checkerboard = css.match(/^(:root [^{}]+)\{\s*background:repeating-conic-gradient\(var\(--raised\) 0 25%, var\(--soft\) 0 50%\)/m)?.[1];
        const selectors = checkerboard?.trim().split(/,\s*/) || [];
        assert.ok(selectors.includes(':root img[data-alpha]'), 'keep the shared #703 rule');
        assert.ok(selectors.includes(':root img[data-local-edit-preview]'), `${mode} original lacks the #703 checkerboard`);
        assert.ok(selectors.every(selector => !selector.includes('canvas')), 'the drawing surface stays clear');
    });
}

for(const [mode, fields] of [
    ['modify', ['ratio', 'size', 'resolution', 'feather']],
    ['retain', ['shape', 'size', 'resolution', 'feather']],
    ['mask', ['brush', 'resolution', 'feather', 'preserve-outside']],
]){
    test(`#719 ${mode} keeps its parameter controls outside the scrolling preview and result`, () => {
        const e = editor({mode, images:[{asset_id:'result'}]});
        const html = e.ctx.localEditBodyHtml(e.node('target'));
        const parts = html.match(/<div class="local-edit-scroll">[\s\S]*data-local-edit-result><img[^>]*><\/div>\s*<\/div>\s*<div class="local-edit-params">([\s\S]*?)<\/div>\s*<div class="local-edit-footer">/);
        assert.ok(parts, 'a tall preview or result must not push the parameter controls into the scroll area');
        assert.deepEqual([...parts[1].matchAll(/data-local-edit-([a-z-]+)/g)].map(match => match[1]), fields);
    });
}

test('#717 connected mask alone is ready, sends selection by asset, and leaves brush data alone', () => {
    const e = editor({mode:'mask', selection:[], localEditMaskOptions:{channel:'alpha', invert:true, fit:'contain', connected_only:true}});
    evaluate(e.ctx, `canvasState.nodes.push({id:'stencil',type:'smart-image',images:[{asset_id:'mask-png',role:'mask'}]});
        canvas.connections.push({from:'stencil',to:'target',kind:'input',role:'mask',asset_id:'mask-png'})`);
    const node = e.node('target');
    assert.match(e.ctx.localEditBodyHtml(node), /data-local-edit-connect-role="mask"/);
    assert.equal(e.ctx.localEditHasSelection(node), true);
    assert.deepEqual(JSON.parse(JSON.stringify(e.ctx.localEditSelectionPayload(node))), {
        type:'mask', mask:null, preserve_outside:true,
        mask_source:{asset_id:'mask-png',channel:'alpha',invert:true,fit:'contain',connected_only:true},
    });
    node.selection = [{w:64,points:[[6,6]]}];
    assert.equal(e.ctx.localEditSelectionPayload(node).mask, null);
    assert.equal(node.selection.length, 1);
    node.mode = 'modify';
    assert.doesNotMatch(e.ctx.localEditBodyHtml(node), /data-local-edit-connect-role="mask"/);
    assert.equal(e.ctx.localEditSubmissionState(node), 'maskMode');
});

test('#717 up to one mask image is resolved without taking the first of an unselected batch', () => {
    const e = editor({mode:'mask', selection:[{w:64,points:[[6,6]]}], maskSourceSize:[8,8]});
    fakeCanvases(e, [[9, 115]]);
    evaluate(e.ctx, `canvasState.nodes.push({id:'stencil',type:'smart-image',images:[{asset_id:'a'},{asset_id:'b'}]});
        canvas.connections.push({from:'stencil',to:'target',kind:'input',role:'mask'})`);
    const node = e.node('target');
    assert.match(e.ctx.localEditBodyHtml(node), /smart\.localEditMaskPickImage/);
    assert.equal(e.ctx.localEditSubmissionState(node), 'maskUnready');
    evaluate(e.ctx, `canvas.connections.at(-1).asset_id='b'`);
    const union = e.ctx.localEditSelectionPayload(node);
    assert.equal(union.mask_source.asset_id, 'b');
    assert.match(union.mask, /^data:image\/png;base64,/);
    evaluate(e.ctx, `canvas.connections.at(-1).asset_id='a'`);
    assert.equal(e.ctx.localEditSelectionPayload(node).mask_source.asset_id, 'a');
});

function clickSecondMaskThumbnail(e){
    evaluate(e.ctx, declarations('canvas-agent-tui.js'));
    const thumb = e.harness.makeElement();
    thumb.dataset.imageIndex = '1';
    const source = e.form({'.thumb-item,.image-wrap':[thumb]});
    source.dataset.id = 'stencil';
    e.ctx.world.querySelectorAll = selector => selector === '.image-node' ? [source] : [];
    Object.assign(e.ctx, {imageClickTimer:null, suppressImageClickUntil:0, suppressNodeClickUntil:0,
        smartCascadeRuns:new Map(), syncSelectionUi(){}, scheduleComposerUpdate(){}});
    e.ctx.bindNodeEvents();
    const click = {type:'click', detail:1, target:{closest:() => null}, preventDefault(){}, stopPropagation(){}, stopImmediatePropagation(){}};
    thumb.dispatchEvent(click);
    e.harness.advanceTimers();
}

function storedMaskAsset(e, edgeId){
    const edge = e.ctx.canvasForStorage().connections.find(item => item.id === edgeId);
    assert.ok(edge, `expected existing mask edge ${edgeId}`);
    return edge.asset_id;
}

test('#717 choosing a non-first mask thumbnail saves the binding as one deliberate edit', async () => {
    const e = editor({mode:'mask', selection:[]});
    evaluate(e.ctx, `canvasState.nodes.push({id:'stencil',type:'smart-image',images:[{asset_id:'a'},{asset_id:'b'}]});
        canvas.connections.push({id:'mask-edge',from:'stencil',to:'target',kind:'input',role:'mask'})`);
    const node = e.node('target');
    const before = storedMaskAsset(e, 'mask-edge');
    assert.equal(e.ctx.localEditSubmissionState(node), 'maskUnready');
    clickSecondMaskThumbnail(e);
    evaluate(e.ctx, `canvasState.selectedImage={nodeId:'',index:-1}`);
    assert.equal(storedMaskAsset(e, 'mask-edge'), 'b');
    assert.equal(e.ctx.localEditSubmissionState(node), 'ready');
    assert.equal(node.userTouchedAt, 1234);
    assert.equal(e.ctx.contentDirty, true);
    await e.ctx.performUndo();
    assert.equal(storedMaskAsset(e, 'mask-edge'), before);
    assert.equal(e.ctx.localEditSubmissionState(e.node('target')), 'maskUnready');
});

test('#717 one source choice pins all waiting mask targets in a single undo step', async () => {
    const e = editor({mode:'mask', selection:[]});
    evaluate(e.ctx, `canvasState.nodes.push({id:'stencil',type:'smart-image',images:[{asset_id:'a'},{asset_id:'b'}]});
        const target = canvasState.nodes.find(node => node.id === 'target');
        canvasState.nodes.push({...target,id:'second'}, {...target,id:'pinned'});
        canvas.connections.push({id:'first-mask',from:'stencil',to:'target',kind:'input',role:'mask'},
            {id:'second-mask',from:'stencil',to:'second',kind:'input',role:'mask'},
            {id:'pinned-mask',from:'stencil',to:'pinned',kind:'input',role:'mask',asset_id:'a'})`);
    const edgeIds = ['first-mask', 'second-mask', 'pinned-mask'];
    const assets = () => edgeIds.map(id => storedMaskAsset(e, id));
    const undoDepth = evaluate(e.ctx, 'undoStack.length');
    assert.deepEqual(assets(), [undefined, undefined, 'a']);
    clickSecondMaskThumbnail(e);
    assert.deepEqual(assets(), ['b', 'b', 'a']);
    assert.equal(evaluate(e.ctx, 'undoStack.length'), undoDepth + 1);
    await e.ctx.performUndo();
    assert.deepEqual(assets(), [undefined, undefined, 'a']);
});

for(const [error, approximate, disabled, message] of [
    ['empty', false, true, 'smart.localEditMaskEmpty'],
    ['empty', true, false, 'smart.localEditMaskPreviewApproximate'],
    ['alpha', false, true, 'smart.localEditMaskNoAlpha'],
]){
    test(`#717 a connected mask preview of ${message} sets submit readiness even with a brush`, async () => {
        const e = editor({mode:'mask', selection:[{w:2,points:[[1,1]]}], maskSourceSize:[8,8],
            localEditMaskOptions:{channel:error === 'alpha' ? 'alpha' : 'auto'}});
        evaluate(e.ctx, `canvasState.nodes.push({id:'stencil',type:'smart-image',images:[{asset_id:'mask-png'}]});
            canvas.connections.push({from:'stencil',to:'target',kind:'input',role:'mask',asset_id:'mask-png'})`);
        const [preview, prompt, submit, notice] = Array.from({length:4}, () => e.harness.makeElement());
        Object.assign(preview, {complete:true, naturalWidth:8, naturalHeight:8, closest:() => null});
        prompt.value = 'paint a cat';
        const form = e.form({'[data-local-edit-preview]':[preview], '[data-local-edit-role="prompt"]':[prompt],
            '[data-local-edit-submit]':[submit], '[data-local-edit-mask-notice]':[notice]});
        e.ctx.fetch = async url => {
            assert.match(url, /\/media\/mask-png$/);
            return {ok:true, blob:async () => ({})};
        };
        e.ctx.previewConnectedLocalEditMask = async () => ({error, approximate});
        e.ctx.bindLocalEditNodeControls(form, e.node('target'));
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(notice.textContent, message);
        assert.equal(submit.disabled, disabled);
    });
}

test('#704 a mask counts only when strokes were drawn on a known original size', () => {
    const e = editor({mode:'mask', selection:[]});
    const target = e.node('target');
    assert.equal(e.ctx.localEditHasSelection(target), false);
    target.selection = [{w:64, points:[[10, 10], [20, 20]]}];
    assert.equal(e.ctx.localEditHasSelection(target), false, 'strokes without the original size cannot be rasterized');
    target.maskSourceSize = [1024, 1024];
    assert.equal(e.ctx.localEditHasSelection(target), true);
    target.selection = [[10, 10], [20, 20]];
    assert.equal(e.ctx.localEditHasSelection(target), false, 'retain points are not mask strokes');
});

test('#704 submit rasterizes strokes at original size through the image-editor mask export and never posts strokes', async() => {
    const e = editor({mode:'mask', maskSourceSize:[8, 4], selection:[{w:3, points:[[1, 1], [6, 2]]}, {w:2, points:[[4, 3]]}]});
    const canvases = fakeCanvases(e, [[0, 255], [9, 9], [10, 8]]);
    const requests = captureRequests(e);
    assert.equal(await e.ctx.submitLocalEditRequest(e.node('target')), true);
    const body = JSON.parse(requests[0]);
    assert.equal(body.mode, 'mask');
    assert.equal(body.original_asset_id, 'picked', 'submit the original media, not the decorated preview');
    assert.deepEqual(body.selection, {type:'mask', mask:'data:image/png;base64,MASK1', preserve_outside:true});
    assert.doesNotMatch(requests[0], /points/);

    const [draw, mask] = canvases;
    assert.deepEqual([draw.width, draw.height, mask.width, mask.height], [8, 4, 8, 4]);
    const widths = draw.ops.filter(op => op[0] === 'lineWidth').map(op => op[1]);
    assert.deepEqual(widths, [3, 2]);
    assert.deepEqual(draw.ops.filter(op => op[0] === 'moveTo').map(op => op.slice(1)), [[1, 1], [4, 3]]);
    assert.ok(draw.ops.some(op => op[0] === 'lineCap' && op[1] === 'round'));
    // 透明度合成与颜色无关：节点笔画的 alpha 与编辑器笔刷色的 alpha 相同，二值化结果就相同。
    const alpha = evaluate(e.ctx, 'MASK_BRUSH_ALPHA / 255');
    assert.ok(draw.ops.some(op => op[0] === 'globalAlpha' && op[1] === alpha),
        'the node mask strokes at the image-editor brush alpha');
    assert.equal(evaluate(e.ctx, 'MASK_BRUSH_COLOR'), `rgba(255,255,255,${alpha})`,
        'the image-editor brush color carries the same shared alpha');
    const levels = Array.from({length:32}, (_, index) => mask.put.slice(index * 4, index * 4 + 4));
    assert.deepEqual(levels[0], [255, 255, 255, 255]);
    assert.deepEqual(levels[9], [255, 255, 255, 255]);
    assert.deepEqual(levels[10], [0, 0, 0, 255], 'alpha 8 is below the image-editor threshold');
    assert.deepEqual(levels[1], [0, 0, 0, 255]);

    e.node('target').maskPreserveOutside = false;
    e.node('target').output_asset_id = '';
    assert.equal(await e.ctx.submitLocalEditRequest(e.node('target')), true);
    assert.equal(JSON.parse(requests[1]).selection.preserve_outside, false);
});

test('#704 the node overlay keeps overlapping strokes at the image-editor mask alpha', () => {
    const e = editor({mode:'mask'});
    const canvases = fakeCanvases(e, [[0, 255], [1, 100]]);
    e.ctx.paintLocalEditMask([{w:4, points:[[1, 1]]}], 2, 1, {scaleX:2, scaleY:2});
    const [layer] = canvases;
    assert.equal(canvases.length, 1, 'the overlay is not binarized');
    assert.deepEqual(layer.ops.filter(op => op[0] === 'lineWidth').map(op => op[1]), [8]);
    assert.deepEqual(layer.ops.filter(op => op[0] === 'moveTo').map(op => op.slice(1)), [[2, 2]]);
    const alpha = evaluate(e.ctx, 'MASK_BRUSH_ALPHA');
    assert.deepEqual([layer.put[3], layer.put[7]], [alpha, 100]);
    assert.deepEqual(layer.put.slice(0, 3), [255, 255, 255]);
});

test('#704 a connected reference blocks mask submit with an explicit reason instead of being dropped', async() => {
    const e = editor({mode:'mask', maskSourceSize:[8, 4], selection:[{w:2, points:[[4, 3]]}]});
    evaluate(e.ctx, "canvas.nodes.push({id:'ref',type:'smart-image',images:[{asset_id:'ref-asset'}]})");
    evaluate(e.ctx, "canvas.connections.push({from:'ref',to:'target',kind:'input',role:'references'})");
    const requests = captureRequests(e);
    const html = e.ctx.localEditBodyHtml(e.node('target'));
    assert.match(html, /local-edit-status is-blocked" data-local-edit-status role="status">smart\.localEditMaskNoReference</);
    assert.match(html, /data-local-edit-submit="target" disabled/);
    assert.equal(await e.ctx.submitLocalEditRequest(e.node('target')), false);
    assert.equal(requests.length, 0);
    assert.equal(e.harness.toasts.at(-1), 'smart.localEditMaskNoReference');

    e.node('target').mode = 'retain';
    e.node('target').selection = [[1, 1], [2, 2]];
    assert.doesNotMatch(e.ctx.localEditBodyHtml(e.node('target')), /localEditMaskNoReference/, 'other modes keep using references');
    // 底栏状态单行省略：说明要短到能完整显示。
    const reason = priceFrom('smart.localEditMaskNoReference', 'zh');
    assert.match(reason, /不用参考图.*断开参考连线/);
    assert.ok(reason.length <= 18, reason);
});

test('#704 a mask without strokes is not submitted', async() => {
    const e = editor({mode:'mask', maskSourceSize:[8, 4], selection:[]});
    const requests = captureRequests(e);
    assert.equal(await e.ctx.submitLocalEditRequest(e.node('target')), false);
    assert.equal(requests.length, 0);
    assert.equal(e.harness.toasts.at(-1), 'smart.localEditNeedMask');
});
