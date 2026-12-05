import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, evaluate, fromContext, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const projectKey = 'firefly_canvas_viewport_v1:project-601';
const nodeId = 'node-"601';
const selector = '.image-node[data-id="node-\\"601"]';
const initialViewport = {x:40, y:-20, scale:0.75};

function searchFocusFixture({x, y, rendered = true}) {
    const {ctx, harness} = createCanvasContext();
    evaluate(ctx, declarations('smart-canvas.js'));
    evaluate(ctx, `const PROJECT_VIEWPORT_STORAGE_PREFIX = 'firefly_canvas_viewport_v1:';`);
    const viewport = {...initialViewport};
    const bounds = {left:50, top:80, right:850, bottom:680, width:800, height:600};
    const world = harness.makeElement();
    const card = harness.makeElement();
    const decoy = harness.makeElement();
    const timers = [];
    let paints = 0;
    card.getBoundingClientRect = () => {
        const left = bounds.left + viewport.x + x * viewport.scale;
        const top = bounds.top + viewport.y + y * viewport.scale;
        const width = 200 * viewport.scale;
        const height = 120 * viewport.scale;
        return {left, top, width, height, right:left + width, bottom:top + height};
    };
    card.scrollIntoView = decoy.scrollIntoView = () => assert.fail('native scrolling cannot move the transformed world');
    ctx.document.querySelector = () => decoy;
    world.querySelector = query => paints && rendered && query === selector ? card : null;
    Object.assign(ctx, {
        canvas:{format:'firefly-canvas-v1', nodes:[{id:nodeId}]},
        canvasState:{selectedId:'old', selectedIds:['old','other'], selectedImage:{nodeId:'old', index:2}},
        canvasId:'project-601', viewport, world,
        shell:{clientWidth:800, clientHeight:600, style:{}, getBoundingClientRect:() => bounds},
        CSS:{escape(value){assert.equal(value, nodeId); return 'node-\\"601';}},
        render(){paints++;}, schedulePreviewLodRefresh(){}, renderMinimap(){}, scheduleSmartNodeFloatingMenuPosition(){},
        setTimeout(fn, ms){timers.push({fn, ms});},
        saveCanvas(){assert.fail('focus must not save the document');},
        scheduleSave(){assert.fail('focus must not schedule a document save');},
    });
    return {ctx, harness, world, card, decoy, viewport, timers, paints:() => paints};
}

function assertFocusedCard(f) {
    assert.equal(f.ctx.canvasState.selectedId, nodeId);
    assert.deepEqual(fromContext(f.ctx.canvasState.selectedIds), []);
    assert.deepEqual(fromContext(f.ctx.canvasState.selectedImage), {nodeId:'', index:-1});
    assert.equal(f.paints(), 1);
    assert.equal(f.card.classList.contains('node-selected-pulse'), true);
    assert.equal(f.decoy.classList.contains('node-selected-pulse'), false);
    assert.equal(f.timers.length, 1);
    assert.equal(f.timers[0].ms, 2000);
    f.timers[0].fn();
    assert.equal(f.card.classList.contains('node-selected-pulse'), false);
}

test('search focus centers the rendered offscreen card at the current zoom and persists only the viewport', () => {
    const f = searchFocusFixture({x:1600, y:1100});
    // With no document-wide decoy, exercise the old implementation's no-card/no-pan path.
    f.ctx.document.querySelector = () => null;
    f.ctx.focusAndSelectNode(nodeId);
    assert.deepEqual(f.viewport, {x:-875, y:-570, scale:0.75});
    assert.equal(f.world.style.transform, 'translate(-875px, -570px) scale(0.75)');
    const card = f.card.getBoundingClientRect();
    assert.equal(card.left + card.width / 2, 450);
    assert.equal(card.top + card.height / 2, 380);
    assert.deepEqual(JSON.parse(f.ctx.localStorage.getItem(projectKey)), f.viewport);
    assertFocusedCard(f);
});

test('search focus pulses the actual card without panning a visible or partially visible result', () => {
    for (const x of [55, -215]) {
        const f = searchFocusFixture({x, y:80});
        f.ctx.focusAndSelectNode(nodeId);
        assert.deepEqual(f.viewport, initialViewport);
        assert.equal(f.ctx.localStorage.getItem(projectKey), null);
        assertFocusedCard(f);
    }
});

test('missing search results do not change selection; a known unrendered card does not pan', () => {
    const f = searchFocusFixture({x:1600, y:1100, rendered:false});
    f.ctx.document.querySelector = () => null;
    f.ctx.focusAndSelectNode('missing');
    assert.equal(f.ctx.canvasState.selectedId, 'old');
    assert.equal(f.paints(), 0);
    f.ctx.focusAndSelectNode(nodeId);
    assert.equal(f.ctx.canvasState.selectedId, nodeId);
    assert.equal(f.paints(), 1);
    assert.deepEqual(f.viewport, initialViewport);
    assert.equal(f.timers.length, 0);
    assert.equal(f.ctx.localStorage.getItem(projectKey), null);
});

test('a current-project search click keeps the new canvas selection instead of reaching the background', () => {
    const f = searchFocusFixture({x:55, y:80});
    const panel = f.harness.element('canvasSearchPanel');
    const results = f.harness.element('canvasSearchResults');
    f.harness.element('smartSearchToggle');
    f.harness.element('canvasSearchInput');
    loadModules(f.ctx, ['canvas-search.js']);
    const button = {dataset:{node:nodeId}, closest(query){return query === '.canvas-search-hit-open[data-node]' ? this : null;}};
    const click = {
        type:'click', target:button,
        preventDefault(){this.defaultPrevented = true;},
        stopPropagation(){this.cancelBubble = true;},
    };
    results.dispatchEvent(click);
    if(!click.cancelBubble){
        // The shell treats an unhandled click outside the world as a background selection clear.
        f.ctx.canvasState.selectedId = '';
        f.card.classList.remove('node-selected-pulse');
    }
    assert.equal(click.defaultPrevented, true);
    assert.equal(panel.hidden, true);
    assertFocusedCard(f);
});
