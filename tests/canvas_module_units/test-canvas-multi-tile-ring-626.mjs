import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import path from 'node:path';

const root = process.env.FIREFLY_UI_FINAL_SOURCE || fileURLToPath(new URL('../../', import.meta.url));
const css = readFileSync(path.join(root, 'static/css/smart-canvas.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(block => ({
    selectors: block[1].split(',').map(part => part.trim()).filter(Boolean),
    body: block[2],
}));
const rulesFor = selector => rules.filter(rule => rule.selectors.includes(selector));
const tileRules = rulesFor('.image-node .thumb-item');

// #626：多图节点选中后，每张小格都继承 --select-outer 画出琥珀环，分不清选的是哪一张。
test('#626 tiles are not part of the node frame list and never draw the node selection ring', () => {
    assert.equal(tileRules.length, 0, '.image-node .thumb-item must not appear in any rule selector list');
    const leaking = rules.filter(rule => rule.selectors.some(selector => selector === '.image-node .thumb-item')
        && /var\(--select-outer\)|var\(--ring-outer\)/.test(rule.body));
    assert.deepEqual(leaking.map(rule => rule.selectors.join(', ')), []);
});

test('#626 only the clicked tile carries the amber border and ring', () => {
    const selected = rulesFor('.image-node .thumb-item.image-selected');
    assert.equal(selected.length, 1, 'one .image-node .thumb-item.image-selected rule');
    assert.match(selected[0].body, /border-color:\s*var\(--select\)/);
    assert.match(selected[0].body, /box-shadow:[^;]*var\(--select\)/);
});

test('#626 single-image nodes keep the frame list, so the image itself still draws the node ring', () => {
    const frame = rules.find(rule => rule.body.includes('box-shadow: var(--ring-outer), var(--select-outer)'));
    assert.ok(frame, 'frame rule with the ring variables exists');
    for (const selector of ['.image-node .image-wrap > img', '.image-node .image-wrap > .node-img', '.image-node .image-wrap > .media-video-card']) {
        assert.ok(frame.selectors.includes(selector), `frame list keeps ${selector}`);
    }
    assert.ok(!frame.selectors.includes('.image-node .thumb-item'), 'frame list drops .image-node .thumb-item');
    assert.match(css, /\.image-node\.selected \{[\s\S]*?--select-outer: 0 0 0 calc\(1px \+ var\(--ring-extra\)\) var\(--select-halo\), 0 0 0 calc\(3px \+ var\(--ring-extra\)\) var\(--select\);/);
});
