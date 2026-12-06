import assert from 'node:assert/strict';
import test from 'node:test';
import {evaluate, globalFunction, fromContext} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const cards = [{id:'a', type:'smart-image'}, {id:'b', type:'smart-image'}];

test('port refusals have different explanations and neither stages a canvas edit', () => {
    const {ctx,harness} = editor(cards);
    const baseline = [{from:'a', to:'b', kind:'input'}];
    evaluate(ctx, `canvas.connections=${JSON.stringify(baseline)}`);
    const target = {dataset:{id:'b'}};
    let port = 'out';
    const link = {get dataset(){ return {port}; }, closest:() => target};
    ctx.document.elementFromPoint = () => ({closest:() => link});
    const release = globalFunction(ctx,'handlePortDrop');
    const capture = globalFunction(ctx,'capturePendingUndo');
    for(const p of ['out','in']){
        port = p;
        capture();
        release({fromId:'a',fromPort:'out',moved:true},{clientX:10,clientY:10});
        assert.deepEqual(fromContext(evaluate(ctx,'canvas.connections')),baseline);
        assert.equal(evaluate(ctx,'pendingUndoSnapshot'),null);
        assert.equal(evaluate(ctx,'undoStack.length'),0);
        assert.equal(evaluate(ctx,'contentDirty'),false);
    }
    assert.deepEqual(harness.toasts,['smart.connectIncompatiblePorts','smart.connectAlreadyExists']);
});

test('disconnect feedback happens once, only after a real removal', () => {
    const {ctx,harness} = editor(cards);
    evaluate(ctx, 'canvas.connections=[{from:"a",to:"b",kind:"input"}]');
    const disconnect = globalFunction(ctx,'disconnectConnections');
    disconnect('0');
    disconnect('0');
    assert.equal(evaluate(ctx,'canvas.connections.length'),0);
    assert.equal(evaluate(ctx,'undoStack.length'),1);
    assert.deepEqual(harness.toasts,['smart.connectionDisconnected']);
});

test('Undo and Redo describe the same original persisted action without writing any new fields', () => {
    const {ctx,harness} = editor(cards, h => {
        h.element('smartUndoButton');
        h.element('smartRedoButton');
    });
    ctx.tr = key => ({
        'smart.undoActionDeleteNodes':'Delete {count} nodes',
        'smart.undoActionTitle':'Undo: {action}', 'smart.redoActionTitle':'Redo: {action}',
        'smart.redoShortcut':'Redo shortcut'
    })[key] || key;
    evaluate(ctx, `undoStack.push({actionDeltaVersion:1, actionDelta:smartCanvasActionDelta(
        {nodes:canvas.nodes, connections:[]}, {nodes:[], connections:[]}
    )})`);
    const before = evaluate(ctx,'JSON.stringify(undoStack[0])');
    const sync = globalFunction(ctx,'syncUndoRedoButtons');
    sync();
    assert.equal(ctx.document.getElementById('smartUndoButton').title,'Undo: Delete 2 nodes');
    assert.equal(ctx.document.getElementById('smartRedoButton').title,'Redo shortcut');
    assert.equal(evaluate(ctx,'JSON.stringify(undoStack[0])'),before);
    evaluate(ctx,'redoStack.push(undoStack.pop())');
    sync();
    assert.equal(ctx.document.getElementById('smartRedoButton').title,'Redo: Delete 2 nodes');
    assert.equal(evaluate(ctx,'JSON.stringify(redoStack[0])'),before);
});

test('selection count is visible only for multiple cards and does not change their selection', () => {
    const {ctx,harness} = editor(cards);
    const badge = harness.element('smartSelectionCount');
    ctx.tr = key => key === 'smart.selectionCount' ? 'Selected: {count}' : key;
    const sync = globalFunction(ctx,'syncSmartSelectionCount');
    sync(1);
    assert.equal(badge.hidden,true);
    sync(2);
    assert.equal(badge.hidden,false);
    assert.equal(badge.textContent,'Selected: 2');
    sync(0);
    assert.equal(badge.hidden,true);
    assert.equal(badge.textContent,'');
    assert.equal(evaluate(ctx,'canvasState.selectedIds.length'),0);
});

test('native Files drag moves one marker between the card and canvas and ignores internal assets', () => {
    const {ctx,harness} = editor(cards);
    ctx.shell = harness.makeElement('div');
    const card = harness.makeElement('div');
    const target = {closest:selector => selector === '.image-node[data-id]' ? card : null};
    const blank = {closest:() => null};
    evaluate(ctx,'let smartExternalDropNode = null;');
    const highlight = globalFunction(ctx,'updateSmartExternalDropHighlight');
    const clear = globalFunction(ctx,'clearSmartExternalDropHighlight');
    const dataTransfer = {types:['Files'], files:[], items:[]};
    highlight({target, dataTransfer:{types:['Files','application/x-smart-asset']}});
    assert.equal(card.classList.contains('canvas-file-drop-node'),false);
    highlight({target, dataTransfer});
    assert.equal(card.classList.contains('canvas-file-drop-node'),true);
    highlight({target:blank, dataTransfer});
    assert.equal(card.classList.contains('canvas-file-drop-node'),false);
    assert.equal(ctx.shell.classList.contains('canvas-file-drop-target'),true);
    clear();
    assert.equal(ctx.shell.classList.contains('canvas-file-drop-target'),false);
    globalFunction(ctx,'reportUnsupportedSmartDrop')(dataTransfer);
    assert.deepEqual(harness.toasts,['smart.unsupportedCanvasDrop']);
});

test('marquee hint is one-shot even when storage is unavailable and stays dismissed after reload', () => {
    const {ctx,harness} = editor(cards);
    const key = 'firefly.canvas.marqueeHintShown';
    evaluate(ctx,`const SMART_MARQUEE_HINT_KEY=${JSON.stringify(key)}; let smartMarqueeHintShown=false;`);
    const hint = globalFunction(ctx,'showSmartMarqueeHintOnce');
    hint(); hint();
    assert.equal(ctx.localStorage.getItem(key),'1');
    evaluate(ctx,'smartMarqueeHintShown=false;');
    hint();
    assert.deepEqual(harness.toasts,['smart.marqueePanHint']);
    ctx.localStorage = {getItem(){ throw new Error('storage blocked'); }};
    evaluate(ctx,'smartMarqueeHintShown=false;');
    hint(); hint();
    assert.deepEqual(harness.toasts,['smart.marqueePanHint','smart.marqueePanHint']);
});
