import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, loadModules, globalFunction} from './harness.mjs';

function drawers(initialSpace = 407){
    const {ctx, harness} = createCanvasContext();
    const rail = harness.element('smartHistoryModal');
    const shortcut = harness.element('smartShortcutModal');
    const assets = harness.element('assetPanel');
    const marked = harness.element('smartMarkedPanel');
    marked.hidden = true;
    shortcut.dataset.historyFit = assets.dataset.historyFit = 'open';
    marked.dataset.historyFit = 'hidden';
    harness.querySelectorAll('[data-history-fit]', [shortcut, assets, marked]);
    rail.classList.add('open');
    let space = initialSpace;
    const watched = new Map();
    ctx.MutationObserver = class {
        constructor(notify){ this.notify = notify; }
        observe(target, opts){ watched.set(target, {notify:this.notify, opts}); }
    };
    const metrics = new Map([[shortcut, [64, 350]], [assets, [72, 406]], [marked, [62, 358]]]);
    ctx.getComputedStyle = (el, pseudo) => {
        if(el === rail && pseudo === '::before') return {height:`${space}px`};
        const [top, min] = metrics.get(el) || [0, 0];
        return {getPropertyValue: name => ({
            '--floating-panel-leading':`${top}px`,
            '--floating-panel-min-height':`${min}px`
        })[name] || ''};
    };
    loadModules(ctx, ['canvas-node-types.js','canvas-core.js','canvas-state.js','canvas-media-history.js']);
    globalFunction(ctx, 'setupSmartHistoryDrawer')();
    function show(target, open){
        const attributeName = target === marked ? 'hidden' : 'class';
        const oldValue = target.classList.toString();
        if(target === marked) target.hidden = !open;
        else target.classList.toggle('open', open);
        const observer = watched.get(target);
        if(observer?.opts.attributeFilter.includes(attributeName)) observer.notify([{target, attributeName, oldValue}]);
        harness.flushRafs();
    }
    function manual(){
        globalFunction(ctx, 'toggleSmartHistoryDrawerCollapsed')();
    }
    function resize(newSpace){
        space = newSpace;
        ctx.dispatchEvent(new ctx.Event('resize'));
        harness.flushRafs();
    }
    return {ctx, rail, shortcut, assets, marked, show, manual, resize,
        collapsed: () => rail.classList.contains('collapsed')};
}

test('opening a float in a short viewport folds the rail temporarily; closing it restores the rail', () => {
    for(const which of ['shortcut','assets','marked']){
        const d = drawers();
        d.show(d[which], true);
        assert.equal(d.collapsed(), true, which);
        assert.equal(d.rail.getAttribute('aria-expanded'), 'false');
        assert.equal(d.ctx.canvasState.smartHistoryDrawerCollapsed, false);
        assert.equal(drawers().collapsed(), false, 'a fresh page keeps the normal preference');
        d.show(d[which], false);
        assert.equal(d.collapsed(), false);
        assert.equal(d.rail.getAttribute('aria-expanded'), 'true');
    }
});

test('manual expand wins even when a second float opens or the viewport shrinks', () => {
    const d = drawers();
    d.show(d.shortcut, true);
    d.manual();
    assert.equal(d.collapsed(), false);
    d.show(d.marked, true);
    d.resize(280);
    assert.equal(d.collapsed(), false);
    d.show(d.shortcut, false);
    d.show(d.marked, false);
    assert.equal(d.collapsed(), false);
    d.show(d.assets, true);
    assert.equal(d.collapsed(), true, 'the next independent opening can fold again');
});

test('manual collapse is honored after tools close; sufficient room is not collapsed', () => {
    const d = drawers(732);
    d.show(d.assets, true);
    assert.equal(d.collapsed(), false);
    d.manual();
    d.show(d.assets, false);
    assert.equal(d.collapsed(), true);
    assert.equal(d.ctx.canvasState.smartHistoryDrawerCollapsed, true);
});

test('two cramped panels share the temporary fold until the last one closes', () => {
    const d = drawers();
    d.show(d.shortcut, true);
    d.show(d.marked, true);
    d.show(d.shortcut, false);
    assert.equal(d.collapsed(), true);
    d.show(d.marked, false);
    assert.equal(d.collapsed(), false);
});
