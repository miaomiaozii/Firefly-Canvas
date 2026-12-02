import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createCanvasContext, evaluate } from './harness.mjs';

const labels = {title: 'Delete this item?', message: 'This cannot be undone.', confirmText: 'Approve', cancelText: 'Reject'};

function setup() {
    const {ctx, harness} = createCanvasContext();
    const doc = ctx.document;
    let now = 0;
    ctx.performance.now = () => now;
    const make = doc.createElement;
    doc.createElement = tag => {
        const el = make.call(doc, tag);
        el.focus = () => { doc.activeElement = el; };
        el.remove = function () { this.parentNode?.removeChild(this); };
        el.isConnected = true;
        return el;
    };
    const composer = doc.createElement('textarea');
    doc.body.appendChild(composer);
    composer.focus();
    evaluate(ctx, readFileSync(new URL('../../static/js/ui-dialog.js', import.meta.url), 'utf8'));
    const declared = () => {
        const backdrop = doc.body.children.at(-1);
        const card = backdrop.children[0];
        const [reject, approve] = card.children.at(-1).children;
        return {backdrop, card, reject, approve};
    };
    const fireKey = (key, {type = 'keydown', target = doc.activeElement, repeat = false, isComposing = false} = {}) => {
        const event = {type, key, target, repeat, isComposing, prevented: false, stopped: false,
            preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; },
            stopImmediatePropagation() { this.stopped = true; }};
        for (const listener of [...harness.documentListeners.get(type) || []]) {
            listener(event);
            if (event.stopped) return event;
        }
        target.dispatchEvent(event);
        return event;
    };
    const advance = at => { now = at; harness.advanceTimers(); };
    return {ctx, doc, composer, declared, fireKey, advance};
}

test('#556 an unsolicited decision keeps the composer focused and Tab can enter the named prompt', async () => {
    const h = setup();
    const decision = h.ctx.ffDialog.askDecision({...labels, danger: true});
    const {card, reject} = h.declared();
    assert.equal(h.doc.activeElement, h.composer);
    assert.equal(card.getAttribute('aria-modal'), null);
    assert.ok(card.getAttribute('aria-labelledby'));
    assert.ok(card.getAttribute('aria-describedby'));
    assert.equal(h.fireKey('a').prevented, false);
    assert.equal(h.fireKey('Tab').prevented, true);
    assert.equal(h.doc.activeElement, reject);
    h.fireKey('Escape');
    assert.equal(await decision, null);
    assert.equal(h.doc.activeElement, h.composer);
});

test('#556 a clicked danger prompt starts on Cancel; the 400 ms gate blocks even a click', async () => {
    const h = setup();
    let result = 'pending';
    const decision = h.ctx.ffDialog.ask({...labels, danger: true}).then(value => { result = value; });
    const {reject, approve} = h.declared();
    assert.equal(h.doc.activeElement, reject);
    h.advance(399);
    approve.click();
    await Promise.resolve();
    assert.equal(result, 'pending');
    h.advance(400);
    approve.click();
    await decision;
    assert.equal(result, true);
});

test('#556 repeated Enter cannot activate a focused approval after the cooldown', async () => {
    const h = setup();
    const decision = h.ctx.ffDialog.ask(labels);
    const {approve} = h.declared();
    assert.equal(h.doc.activeElement, approve);
    h.advance(401);
    assert.equal(h.fireKey('Enter', {repeat: true}).prevented, true);
    assert.equal(h.fireKey('Enter', {isComposing: true}).prevented, true);
    assert.equal(h.fireKey('Enter').prevented, false);
    approve.click();
    assert.equal(await decision, true);
});

test('#556 Space must start after cooldown and remain a deliberate, non-repeated press', async () => {
    const h = setup();
    const decision = h.ctx.ffDialog.ask(labels);
    const {approve} = h.declared();
    h.advance(390);
    assert.equal(h.fireKey(' ').prevented, true);
    h.advance(410);
    assert.equal(h.fireKey(' ', {type:'keyup'}).prevented, true);
    assert.equal(h.fireKey(' ').prevented, false);
    assert.equal(h.fireKey(' ', {repeat:true}).prevented, true);
    assert.equal(h.fireKey(' ', {type:'keyup'}).prevented, true);
    assert.equal(h.fireKey(' ').prevented, false);
    assert.equal(h.fireKey(' ', {type:'keyup'}).prevented, false);
    approve.click();
    assert.equal(await decision, true);
});

test('#556 dismissing an unsolicited prompt does not move focus back to an older field', async () => {
    const h = setup();
    const decision = h.ctx.ffDialog.askDecision(labels);
    const other = h.doc.createElement('input');
    h.doc.body.appendChild(other);
    other.focus();
    h.fireKey('Escape');
    assert.equal(await decision, null);
    assert.equal(h.doc.activeElement, other);
});
