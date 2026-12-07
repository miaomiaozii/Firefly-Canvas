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

test('#620 选中态铭牌「已选中」文案来自 i18n 词条', () => {
    const zh = entries().zh;
    const en = entries().en;
    assert.equal(zh['smart.stateSelected'], '已选中');
    assert.equal(en['smart.stateSelected'], 'Selected');
    // #597 回归保护：状态徽标词条不变
    assert.equal(zh['smart.stateRegen'], '需重新生成');
    assert.equal(en['smart.stateRegen'], 'Needs regeneration');
});

test('#620 render() 选中时挂 data-selected-label，语言切换后重新渲染', () => {
    assert.match(smartCanvas, /const isImageBodyNode = isImageNode && imgs\.length > 0;/);
    assert.match(smartCanvas, /const nodeSelectedLabel = isImageBodyNode \? tr\('smart\.stateSelected'\) : '';/);
    assert.match(smartCanvas, /data-selected-label="\$\{escapeHtml\(nodeSelectedLabel\)\}"/);
    assert.match(smartCanvas, /\$\{nodeStateAttr\}\$\{nodeStateLabelAttr\}\$\{nodeSelectedLabelAttr\} style=/);
    // #597 回归保护：状态徽标写法不变
    assert.match(smartCanvas, /data-state-label="\$\{escapeHtml\(nodeStateLabel\)\}"/);
    // 徽标文案在 render() 里现算，studio-lang-change 监听器末尾再 render() 一次，切换语言后才会刷新
    const listener = smartCanvas.match(/window\.addEventListener\('studio-lang-change', \(\) => \{([\s\S]*?)\n\s*\}\);/);
    assert.ok(listener);
    assert.match(listener[1], /render\(\);\s*$/);
});

test('#620 状态徽标移进节点内部，选中态铭牌与其同盒，低缩放只留色点与环', () => {
    // 不再挂在节点底边下方（会被下方相邻节点整块盖住）
    assert.doesNotMatch(styles, /bottom: -24px;/);
    assert.doesNotMatch(styles, /bottom: -17px;/);
    // 药丸与色点都落在节点根相对坐标内
    assert.match(styles, /\.image-node\[data-state-label\]::after,\s*\.image-node\[data-selected-label\]:not\(\[data-state-label\]\)\.selected::after \{[^}]*left: 10px;[^}]*top: 70px;/);
    assert.match(styles, /\.image-node\[data-selected-label\]:not\(\[data-state-label\]\)\.selected::before \{[^}]*left: 18px;[^}]*top: 77px;/);
    // 有状态标签的节点仍走 #597 的状态规则：选中态的盒子/色点不能压过 regen 反白等状态样式
    assert.match(styles, /\.image-node\[data-state="regen"\]::after \{ color: var\(--page\); background: var\(--text\); border-color: var\(--text\); \}/);
    assert.doesNotMatch(styles, /\.image-node\[data-selected-label\]\.selected::(before|after) \{/);
    // 只有选中时用 --select 色；状态与选中同时成立时两者都显示
    assert.match(styles, /\.image-node\[data-selected-label\]:not\(\[data-state-label\]\)\.selected::after \{[^}]*content: attr\(data-selected-label\);[^}]*color: var\(--select\);/);
    assert.match(styles, /\.image-node\[data-state-label\]\[data-selected-label\]\.selected::after \{[^}]*content: attr\(data-state-label\) " · " attr\(data-selected-label\);/);
    // 取消选中后不能残留「已选中」：凡是显示 attr(data-selected-label) 的规则都必须带 .selected
    const selectedLabelRules = [...styles.matchAll(/([^{}]*\[data-selected-label\][^{}]*)\{([^}]*)\}/g)]
        .filter((match) => match[2].includes('attr(data-selected-label)'));
    assert.ok(selectedLabelRules.length >= 2);
    for (const rule of selectedLabelRules) assert.match(rule[1], /\.selected/);
    // 低缩放：文字全部淡出，只留色点与环
    assert.match(styles, /\.canvas-low-zoom \.image-node\[data-state-label\]::after,\s*\.canvas-low-zoom \.image-node\[data-selected-label\]::after \{ opacity: 0; \}/);
});

test('#620 返工：只有主体是图片/视频的节点写「已选中」，其他节点只靠选中外环', () => {
    // 判定只看「是不是图片节点且有图」：空节点、失败节点（无图）和所有非图片类型都不写这个属性
    assert.match(smartCanvas, /const isImageBodyNode = isImageNode && imgs\.length > 0;/);
    assert.match(smartCanvas, /const nodeSelectedLabel = isImageBodyNode \? tr\('smart\.stateSelected'\) : '';/);
    assert.match(smartCanvas, /const nodeSelectedLabelAttr = nodeSelectedLabel \? ` data-selected-label="\$\{escapeHtml\(nodeSelectedLabel\)\}"` : '';/);
    // 属性不写就不可能显示：CSS 里凡是输出 attr(data-selected-label) 的规则都必须同时要求 [data-selected-label]
    const rules = [...styles.matchAll(/([^{}]*\[data-selected-label\][^{}]*)\{([^}]*)\}/g)].filter(m => m[2].includes('attr(data-selected-label)'));
    assert.ok(rules.length >= 2);
    for (const rule of rules) assert.match(rule[1], /\[data-selected-label\]/);
});

test('#620 Excel 导入 spinner 改成静态圆环，没有无限循环动画', () => {
    assert.doesNotMatch(excelStyles, /excel-spin/);
    assert.doesNotMatch(excelStyles, /infinite/);
    assert.match(excelStyles, /\.excel-import-spinner \{/);
});
