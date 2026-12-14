import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {JS_DIR} from './harness.mjs';

const smartCanvas = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const canvasStyles = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');
const listStyles = readFileSync(path.join(JS_DIR, '..', 'css', 'project-list.css'), 'utf8');

test('a regeneration panel in the node body is not repeated by an outside state badge', () => {
    assert.match(smartCanvas, /const nodeStateLabel = state\?\.body === 'regen' \|\| !state \? ''\s*: nodeStateBadgeLabel\(/);
    // #643：主体已有卡片说明该状态时节点外不出圆点（判定读 state，不再匹配 HTML 字符串）。
    assert.match(smartCanvas, /function nodeStateDotVisible\(state, inGroup, hasDetails=false\)\{/);
    assert.match(canvasStyles, /\.image-node > \.node-state-dot \{/);
});

test('project cards without a cover draw the placeholder mark again', () => {
    const rule = listStyles.match(/\.project-thumb-mark \{([^}]*)\}/)?.[1] || '';
    assert.doesNotMatch(rule, /display:\s*none/);
    assert.match(rule, /stroke: var\(--accent\);/);
});
