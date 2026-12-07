import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, evaluate} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

function shortcuts616(){
    const {ctx, harness} = createCanvasContext();
    evaluate(ctx, declarations('smart-canvas.js'));
    const focus = declarations('canvas-agent-tui.js').match(/^function focusAgentPanelInput\(node\)\{[\s\S]*?^}/m)?.[0];
    if(focus) evaluate(ctx, focus);
    const calls = [];
    const filter = harness.element('smartShortcutSearch');
    const empty = harness.element('smartShortcutEmpty');
    const modal = harness.element('smartShortcutModal');
    const save = Object.assign(harness.makeElement(), {textContent:'Ctrl / ⌘ S 保存项目'});
    const search = Object.assign(harness.makeElement(), {textContent:'Alt K 跨项目搜索'});
    modal.querySelectorAll = () => [save, search];
    const anchor = {focus: () => calls.push('anchor')};
    const shell = harness.makeElement();
    shell.getBoundingClientRect = () => ({left:20, top:10, width:800, height:600});
    Object.assign(ctx, {
        calls, smartShortcutModal:modal, shell, canvas:{}, canvasProjectGone:false,
        smartSettingsModal:harness.makeElement(), createMenu:harness.makeElement(), canvasState:{nodes:[]},
        isSmartAgentNode: n => n?.type === 'agent', selectedNode: () => ctx.currentNode,
        focusAndSelectNode: id => calls.push(`select:${id}`),
        agentDockState: n => n.docked, agentDockIsCollapsed: () => true,
        agentDockCollapseToggle: id => calls.push(`expand:${id}`),
        agentNodeRefsInput: id => ({focus: () => calls.push(`focus:${id}`)}),
        requestAnimationFrame: () => {}, refreshIcons: () => {},
    });
    ctx.document.activeElement = anchor;
    filter.focus = () => calls.push('filter');
    harness.element('smartSearchToggle').addEventListener('click', () => calls.push('search'));
    return {ctx, harness, calls, filter, empty, modal, save, search, anchor};
}

test('#616 translates keyboard chords into panel actions without capturing typing or repeats', () => {
    const f = shortcuts616();
    function press(key, overrides = {}){
        let prevented = false;
        f.ctx.handleSmartPanelShortcut({key, target:null, preventDefault(){prevented = true;}, ...overrides});
        return prevented;
    }
    const frames = [];
    f.ctx.requestAnimationFrame = callback => frames.push(callback);
    f.ctx.positionSmartCanvasShortcuts = () => {};
    assert.equal(press('?', {shiftKey:true}), true);
    assert.equal(f.modal.classList.contains('open'), true);
    frames.shift()();
    assert.deepEqual(f.calls, ['filter']);
    assert.equal(press('k', {altKey:true, target:{closest:() => true}}), false);
    assert.equal(press('j', {altKey:true, isComposing:true}), false);
    assert.equal(press('?', {repeat:true}), false);
    assert.equal(press('j', {altKey:true, ctrlKey:true}), false);
    assert.deepEqual(f.calls, ['filter']);
    f.ctx.closeSmartCanvasShortcuts();
    assert.equal(press('k', {altKey:true}), true);
    assert.deepEqual(f.calls, ['filter','search']);
    f.ctx.canvas.versionRestoreRequiresReload = 7;
    assert.equal(press('?', {shiftKey:true}), false);
});

test('#616 focuses help after the opening frame but not after a synchronous close', () => {
    for(const close of [false,true]){
        const f = shortcuts616();
        const frames = [];
        f.ctx.requestAnimationFrame = callback => frames.push(callback);
        f.ctx.positionSmartCanvasShortcuts = () => {};
        f.ctx.openSmartCanvasShortcuts();
        assert.deepEqual(f.calls, []);
        if(close) f.ctx.closeSmartCanvasShortcuts();
        for(const callback of frames) callback();
        assert.deepEqual(f.calls, close ? [] : ['filter']);
    }
});

test('#616 toolbar Agent activation does not bubble to the canvas deselection handler', () => {
    const f = shortcuts616();
    f.ctx.currentNode = {id:'existing', type:'agent'};
    const event = {stopPropagation(){f.calls.push('stop-propagation');}};
    f.ctx.openSmartAgentPanel(event);
    assert.deepEqual(f.calls, ['stop-propagation','select:existing','focus:existing']);
});

test('#616 filters localized descriptions and compact key combinations', () => {
    const f = shortcuts616();
    f.filter.value = 'CTRL+S';
    f.ctx.filterSmartCanvasShortcuts();
    assert.equal(f.save.hidden, false);
    assert.equal(f.search.hidden, true);
    f.filter.value = '跨项目';
    f.ctx.filterSmartCanvasShortcuts();
    assert.equal(f.save.hidden, true);
    assert.equal(f.search.hidden, false);
    f.filter.value = 'absent';
    f.ctx.filterSmartCanvasShortcuts();
    assert.equal(f.empty.hidden, false);
});

test('#616 opens the selected Agent without sending and offers existing create UI when there is none', () => {
    const f = shortcuts616();
    const docked = {id:'docked', type:'agent', docked:true};
    f.ctx.currentNode = {id:'selected', type:'agent'};
    f.ctx.canvasState.nodes = [docked, f.ctx.currentNode];
    f.ctx.openSmartAgentPanel();
    assert.deepEqual(f.calls, ['select:selected','focus:selected']);
    f.ctx.currentNode = null;
    f.ctx.openSmartAgentPanel();
    assert.deepEqual(f.calls.slice(-3), ['select:docked','expand:docked','focus:docked']);
    f.ctx.canvasState.nodes = [];
    f.ctx.openCreateMenu = point => f.calls.push(`create-menu:${point.clientX},${point.clientY}`);
    f.ctx.createMenu.querySelector = selector => ({focus:() => f.calls.push(selector)});
    f.ctx.openSmartAgentPanel();
    assert.deepEqual(f.calls.slice(-2), ['create-menu:420,310','[data-create-type="agent"]']);
});
