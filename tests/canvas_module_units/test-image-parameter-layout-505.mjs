import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, evaluate} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

function imageLayoutContext(values = {}) {
    const {ctx} = createCanvasContext();
    evaluate(ctx, `let imageParamResizeObserver;\n${declarations('canvas-core.js')}\n${declarations('smart-canvas.js')}`);
    Object.assign(ctx, values);
    return ctx;
}

function rowFixture({modelWidth, labelWidth, labelScrollWidth, width, format=false}){
    const compact = [];
    const control = (width, key, label) => ({
        width:`${width}px`, minWidth:key === 'model-control' ? '44px' : 'max-content', offsetWidth:width,
        classList:{contains:className => className === key}, querySelector:() => label,
    });
    const model = control(modelWidth, 'model-control', {clientWidth:labelWidth, scrollWidth:labelScrollWidth});
    const formatControl = format ? control(54, 'output-format-control', {clientWidth:26, scrollWidth:26}) : null;
    const controls = [control(65, 'provider-control'), model, control(121, 'size-picker-control'), control(105, 'angle-preset-control')];
    if(formatControl) controls.push(formatControl);
    const rows = {
        clientWidth:width, columnGap:'6px',
        classList:{
            toggle(name, force){assert.equal(name, 'image-param-two-lines'); compact.push(force);},
            add(){compact[compact.length-1] = true;},
        },
        querySelector(selector){return selector === '.output-format-control' ? formatControl : null;},
        querySelectorAll(){return controls;},
    };
    let onResize;
    const dynamicParams = {querySelector:() => rows};
    const ctx = imageLayoutContext({dynamicParams, composer:{classList:{contains:() => true}}, getComputedStyle:entry => entry,
        ResizeObserver:class {constructor(callback){onResize = callback;} observe(target){assert.equal(target, dynamicParams);}},
    });
    return {compact, rows, model, sync:() => ctx.syncImageParamRows(), resize:() => onResize()};
}

test('only model text may shrink in a single row; below its floor the same rule wraps with or without format', () => {
    for(const format of [false,true]){
        const {compact, rows, model, sync, resize} = rowFixture({
            modelWidth:90, labelWidth:60, labelScrollWidth:202, width:399 + (format ? 60 : 0), format,
        });
        sync();
        rows.clientWidth -= 22;
        resize();
        rows.clientWidth--;
        resize();
        // Measuring from the two-row layout must not prevent returning to one row.
        model.width = '232px';
        model.querySelector = () => ({clientWidth:202, scrollWidth:202});
        rows.clientWidth++;
        resize();
        assert.deepEqual(compact, [false, false, true, false]);
    }
});

test('the model floor does not make a naturally shorter model control wider', () => {
    const {compact, rows, sync, resize} = rowFixture({modelWidth:50, labelWidth:20, labelScrollWidth:20, width:359});
    sync();
    rows.clientWidth--;
    resize();
    assert.deepEqual(compact, [false, true]);
});

test('#687 pill title preserves the ID and its accessible name preserves the visible label', () => {
    const label = 'Long model <"variant">';
    const id = 'model-"id"';
    const ctx = imageLayoutContext({settings:{provider_id:'fixture', model:id},
        apiProviders:[{id:'fixture', model_names:{[id]:label}}], searchableModelOptions:() => '',
        tr:value => value,
    });
    const html = ctx.renderModelControl([id]);
    assert.match(html, /title="model-&quot;id&quot;" aria-label="Long model &lt;&quot;variant&quot;&gt;"/);
    assert.match(html, /<span class="sub">Long model &lt;&quot;variant&quot;&gt;<\/span>/);
    assert.match(html, /class="smart-popover compact-popover"/);
});

test('composer stays below its node and only fits visible image editors horizontally', () => {
    const style = {removeProperty() {}};
    let image = true;
    const ctx = imageLayoutContext({
        composer:{style, offsetWidth:360, classList:{contains:() => image}}, composerPromptView:{mode:'manual'},
        nodeRect:node => node, shell:{getBoundingClientRect:() => ({left:20, right:620})},
        world:{offsetWidth:6000,getBoundingClientRect:() => ({left:0,width:3000})},
    });
    const node = {x:60, y:30, width:100, height:100};
    const check = (rect, left, top) => {
        ctx.positionComposerForNode(rect);
        assert.equal(style.left, `${left}px`);
        assert.equal(style.top, `${top}px`);
    };

    check(node, 40, 144);
    check({...node, x:430, y:90, height:140}, 300, 244);
    check({...node, x:1190}, 880, 144);
    image = false;
    check(node, -70, 144);
    image = true;
    check({...node, x:-200}, -330, 144);
});
