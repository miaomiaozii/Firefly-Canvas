import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import {JS_DIR} from './harness.mjs';

const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const start = source.indexOf("['keydown','pointerdown','mousedown','click','dblclick','contextmenu','blur','focusout'");
const end = source.indexOf('shell.onmousedown =', start);
assert.ok(start >= 0 && end > start);

function fixture({focused = false, embedded = true, inside = true} = {}) {
    const capture = [];
    let focusCalls = 0;
    const pressedTarget = {};
    const activeElement = {};
    const document = {
        activeElement,
        hasFocus: () => focused,
        addEventListener(type, callback, captures) {
            if(type === 'mousedown' && captures === true) capture.push(callback);
        },
    };
    const window = {focus() { focusCalls++; }};
    window.parent = embedded ? {} : window;
    vm.runInNewContext(source.slice(start, end), {
        document, window, shell: {contains: target => inside && target === pressedTarget}, blockRestoredCanvasInput() {},
    });
    const press = (overrides = {}) => {
        const event = {
            button: 0, isTrusted: true, target: pressedTarget,
            preventDefault() { assert.fail('the frame focus handler must not cancel the gesture'); },
            stopPropagation() { assert.fail('the frame focus handler must not consume the gesture'); },
            ...overrides,
        };
        capture.forEach(listener => listener(event));
        assert.equal(document.activeElement, activeElement);
        return focusCalls;
    };
    return {press};
}

test('#635: a real primary press in an unfocused canvas iframe asks the frame to take focus during capture', () => {
    assert.equal(fixture().press(), 1);
});

test('#635: pressing the canvas does not reset focus inside an already focused document', () => {
    assert.equal(fixture({focused: true}).press(), 0);
});

test('#635: top-level canvas and presses outside the canvas shell keep their existing focus behavior', () => {
    assert.equal(fixture({embedded: false}).press(), 0);
    assert.equal(fixture({inside: false}).press(), 0);
});

test('#635: synthetic and non-primary presses do not claim focus from a sibling frame', () => {
    const {press} = fixture();
    assert.equal(press({isTrusted: false}), 0);
    assert.equal(press({button: 1}), 0);
    assert.equal(press({button: 2}), 0);
});
