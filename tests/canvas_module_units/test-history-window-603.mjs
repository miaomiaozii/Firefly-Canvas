import assert from 'node:assert/strict';
import test from 'node:test';
import {evaluate} from './harness.mjs';
import {Element} from './history-dom-493.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

function historyDrawer() {
    const rail = new Element();
    const modal = new Element();
    const {ctx, harness} = editor([], harness => {
        modal.classList = harness.makeElement().classList;
        harness.elementsById.set('smartHistoryList', rail);
        harness.elementsById.set('smartHistoryModal', modal);
    });
    Object.assign(ctx, {getComputedStyle: () => ({columnGap:'8px'}), refreshSmartProjectMediaTrashButton() {}});
    evaluate(ctx, `canvas.history = Array.from({length:2000}, (_, i) => ({
        id:'history-' + i, status:'cancelled', type:'online-image', prompt:'Example ' + i, createdAt:1700000000000-i,
    }))`);
    return {ctx, rail, modal, harness};
}

const historyCard = (rail, id) => rail.querySelector(`[data-canvas-history-id="${id}"]`);

test('#603 unchanged reopen retains the mounted history control, but a same-count update paints new content', () => {
    const {ctx, rail, modal} = historyDrawer();
    rail.clientWidth = 2277;
    ctx.openSmartCanvasLog();
    const card = historyCard(rail, 'history-0');
    assert.ok(card);
    const deleteButton = card.querySelector('[data-history-delete="record"]');
    assert.equal(typeof deleteButton.onclick, 'function');
    modal.classList.remove('open');
    ctx.openSmartCanvasLog();
    assert.ok(historyCard(rail, 'history-0') === card, 'unchanged reopen should not replace the DOM');
    assert.ok(card.querySelector('[data-history-delete="record"]') === deleteButton);

    evaluate(ctx, `canvas.history[0] = {...canvas.history[0], prompt:'Changed while the drawer was closed'}`);
    modal.classList.remove('open');
    ctx.openSmartCanvasLog();
    assert.match(rail.innerHTML, /Changed while the drawer was closed/);
    assert.equal(typeof historyCard(rail, 'history-0').querySelector('[data-history-delete="record"]').onclick, 'function');
});

test('#603 the 2,000-record drawer mounts a small window and can reach the oldest record', () => {
    const {ctx, rail} = historyDrawer();
    ctx.openSmartCanvasLog();
    assert.ok(rail.querySelectorAll('.log-item').length <= 32, 'a six-card viewport does not need 140 mounted cards');
    assert.ok(historyCard(rail, 'history-0'));
    assert.ok(historyCard(rail, 'history-5'));
    rail.scrollWidth = 2000 * 246;
    ctx.handleSmartHistoryKeydown({key:'End', stopPropagation(){}, preventDefault(){}});
    assert.ok(historyCard(rail, 'history-1994'));
    assert.ok(historyCard(rail, 'history-1999'));
    assert.equal(historyCard(rail, 'history-0'), null);
    assert.ok(rail.querySelectorAll('.log-item').length <= 32);
});

test('#603 removing and restoring an earlier record does not move the visible middle record', () => {
    const {ctx, rail} = historyDrawer();
    ctx.openSmartCanvasLog();
    rail.scrollWidth = 2000 * 246;
    ctx.scrollSmartHistoryRailTo(1000 * 246 + 123, true);
    const anchorOffset = () => Number(historyCard(rail, 'history-1000')?.dataset.historyIndex) * 246 - rail.scrollLeft;
    assert.equal(anchorOffset(), -123);

    evaluate(ctx, 'globalThis.removedHistory = canvas.history.splice(998, 1)[0]');
    ctx.renderSmartCanvasHistory();
    assert.equal(anchorOffset(), -123, 'delete keeps the same visible record at the same pixel');

    evaluate(ctx, 'canvas.history.splice(998, 0, globalThis.removedHistory)');
    ctx.renderSmartCanvasHistory();
    assert.equal(anchorOffset(), -123, 'undo keeps the same visible record at the same pixel');
});

test('#603 deleting a visible record lets the next one take its place, and undo puts it back', () => {
    const {ctx, rail} = historyDrawer();
    ctx.openSmartCanvasLog();
    rail.scrollWidth = 2000 * 246;
    ctx.scrollSmartHistoryRailTo(1000 * 246 + 5, true);
    const offsetOf = id => Number(historyCard(rail, id)?.dataset.historyIndex) * 246 - rail.scrollLeft;
    assert.equal(offsetOf('history-1000'), -5);

    evaluate(ctx, 'globalThis.removedHistory = canvas.history.splice(1000, 1)[0]');
    ctx.renderSmartCanvasHistory();
    assert.equal(rail.scrollLeft, 1000 * 246 + 5, 'the rail does not scroll back to a record the user already passed');
    assert.equal(offsetOf('history-999'), -251, 'the record before the viewport stays outside it');
    assert.equal(offsetOf('history-1001'), -5, 'the next record takes the freed place');

    evaluate(ctx, 'canvas.history.splice(1000, 0, globalThis.removedHistory)');
    ctx.renderSmartCanvasHistory();
    assert.equal(offsetOf('history-1000'), -5, 'undo puts the record back where it was');
    assert.equal(offsetOf('history-1001'), 241);
});

test('#603 removing the record just before the viewport does not move the visible records', () => {
    const {ctx, rail} = historyDrawer();
    ctx.openSmartCanvasLog();
    rail.scrollWidth = 2000 * 246;
    ctx.scrollSmartHistoryRailTo(1000 * 246 + 5, true);
    const offsetOf = id => Number(historyCard(rail, id)?.dataset.historyIndex) * 246 - rail.scrollLeft;

    evaluate(ctx, 'canvas.history.splice(999, 1)');
    ctx.renderSmartCanvasHistory();
    assert.equal(offsetOf('history-1000'), -5);
    assert.equal(offsetOf('history-1001'), 241);
});

const lastCardInView = rail => Math.ceil((rail.scrollLeft + rail.clientWidth) / 246) - 1;

test('#603 a first mount wider than the unmeasured window is filled once a card has been measured', () => {
    const {ctx, rail, harness} = historyDrawer();
    rail.clientWidth = 6400;
    ctx.openSmartCanvasLog();
    harness.flushRafs();
    assert.ok(historyCard(rail, `history-${lastCardInView(rail)}`), 'no blank space at the right edge of a very wide rail');
});
