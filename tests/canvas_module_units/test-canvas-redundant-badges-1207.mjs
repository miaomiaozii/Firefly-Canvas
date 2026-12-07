import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {JS_DIR} from './harness.mjs';

const smartCanvas = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const canvasStyles = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');
const listStyles = readFileSync(path.join(JS_DIR, '..', 'css', 'project-list.css'), 'utf8');

test('a regeneration panel in the node body is not repeated by an outside state badge', () => {
    assert.match(smartCanvas, /const regenPanelShown = nodeState === 'regen' && isSmartImageNode\(node\) && imgs\.length === 0;/);
    assert.match(smartCanvas, /const nodeStateLabel = regenPanelShown \? '' : nodeStateBadgeLabel\(/);
    assert.match(canvasStyles, /\.image-node\[data-state="regen"\]:not\(\[data-state-label\]\)::before \{ content: none; \}/);
});

test('project cards without a cover draw the placeholder mark again', () => {
    const rule = listStyles.match(/\.project-thumb-mark \{([^}]*)\}/)?.[1] || '';
    assert.doesNotMatch(rule, /display:\s*none/);
    assert.match(rule, /stroke: var\(--accent\);/);
});
