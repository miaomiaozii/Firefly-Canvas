import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {createCanvasContext, evaluate, fromContext, loadModules, JS_DIR} from './harness.mjs';

const smartCanvas = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const bundle = readFileSync(path.join(JS_DIR, 'i18n', 'smart-canvas.js'), 'utf8');
const styles = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');
const excelStyles = readFileSync(path.join(JS_DIR, '..', 'css', 'excel-import.css'), 'utf8');

function entries(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-core.js']);
    evaluate(ctx, bundle);
    return fromContext(ctx.window.StudioI18n.entries());
}

test('用户 2026-12-07 裁定：去掉「已选中」铭牌，选中只靠外环', () => {
    assert.doesNotMatch(smartCanvas, /data-selected-label|stateSelected/);
    assert.doesNotMatch(styles, /data-selected-label/);
    assert.equal(entries().zh['smart.stateSelected'], undefined);
    // #597 状态徽标仍由 render() 写入
    assert.equal(entries().zh['smart.stateRegen'], '需重新生成');
    assert.match(smartCanvas, /data-state-label="\$\{escapeHtml\(nodeStateLabel\)\}"/);
});

test('#620 状态徽标在节点内部，低缩放只留色点与环', () => {
    assert.doesNotMatch(styles, /bottom: -24px;/);
    assert.doesNotMatch(styles, /bottom: -17px;/);
    assert.match(styles, /\.image-node\[data-state-label\]::after \{[^}]*left: 10px;[^}]*top: 70px;/);
    assert.match(styles, /\.image-node:has\(> \.node-body > \.generation-failed\)::before \{[^}]*left: 18px;[^}]*top: 77px;/);
    assert.match(styles, /\.image-node\[data-state="regen"\]::after \{ color: var\(--page\); background: var\(--text\); border-color: var\(--text\); \}/);
    assert.match(styles, /\.canvas-low-zoom \.image-node\[data-state-label\]::after \{ opacity: 0; \}/);
});

test('选中的小图只有一道琥珀边，图片按边框内径切圆角', () => {
    const rule = styles.match(/\.image-node \.thumb-item\.image-selected,[^{]*\{([^}]*)\}/);
    assert.ok(rule);
    assert.match(rule[1], /box-shadow: 0 0 0 1px var\(--select\);/);
    assert.doesNotMatch(rule[1], /--select-halo/);
    assert.match(styles, /\.thumb-item > img, \.thumb-item > video, \.thumb-item > \.media-thumb \{ border-radius:calc\(var\(--radius-image\) - 1px\); \}/);
});

test('#620 Excel 导入 spinner 改成静态圆环，没有无限循环动画', () => {
    assert.doesNotMatch(excelStyles, /excel-spin/);
    assert.doesNotMatch(excelStyles, /infinite/);
    assert.match(excelStyles, /\.excel-import-spinner \{/);
});
