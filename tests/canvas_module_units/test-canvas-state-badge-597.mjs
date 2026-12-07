import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {createCanvasContext, evaluate, fromContext, globalFunction, loadModules, JS_DIR} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

const smartCanvas = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const bundle = readFileSync(path.join(JS_DIR, 'i18n', 'smart-canvas.js'), 'utf8');
const STATE_KEYS = ['smart.stateCharged', 'smart.stateFetching', 'smart.stateFetchingShort', 'smart.stateRegen', 'smart.stateGenerating'];

// #597：徽标文案必须是纯函数并走真实 i18n 词条，这样切换语言时 render() 重跑即可刷新。
function badge(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-core.js']);
    evaluate(ctx, bundle);
    evaluate(ctx, declarations('smart-canvas.js'));
    const entries = fromContext(ctx.window.StudioI18n.entries());
    let lang = 'zh';
    ctx.window.StudioI18n.t = key => entries[lang]?.[key] ?? key;
    return {label: globalFunction(ctx, 'nodeStateBadgeLabel'), entries, setLang: next => { lang = next; }};
}

test('#597 state badge label comes from the registered i18n entries', () => {
    const {label, entries} = badge();
    for(const key of STATE_KEYS){
        assert.ok(entries.zh[key], `zh entry missing: ${key}`);
        assert.ok(entries.en[key], `en entry missing: ${key}`);
    }
    assert.equal(label('charged', [], {}, false), entries.zh['smart.stateCharged']);
    assert.equal(label('regen', [], {}, false), entries.zh['smart.stateRegen']);
    assert.equal(label('fetch', [{status:'downloading', downloaded_bytes:68, total_bytes:100}], {}, false), '取回中 68%');
    assert.equal(label('fetch', [{status:'retrying'}], {}, false), entries.zh['smart.stateFetchingShort']);
    assert.equal(label('', [], {images:[{}, {}], _batchTotal:4}, true), '生成中 2/4');
    assert.equal(label('', [], {running:true, images:[], pending:2}, false), '生成中 0/2');
    assert.equal(label('', [], {}, false), '');
});

test('#597 state badge label follows the language at call time', () => {
    const {label, entries, setLang} = badge();
    assert.equal(label('charged', [], {}, false), entries.zh['smart.stateCharged']);
    setLang('en');
    assert.equal(label('charged', [], {}, false), entries.en['smart.stateCharged']);
    assert.equal(label('fetch', [{status:'downloading', downloaded_bytes:68, total_bytes:100}], {}, false), 'Retrieving 68%');
    setLang('zh');
    assert.equal(label('charged', [], {}, false), entries.zh['smart.stateCharged']);
});

test('#613 only a known original deletion is labelled as deleted', () => {
    const {label, setLang} = badge();
    assert.equal(label('regen', [], {resultDeleted:true}, false), '原图已删除，可重新生成');
    assert.equal(label('regen', [], {needsRegeneration:true}, false), '需重新生成');
    setLang('en');
    assert.equal(label('regen', [], {resultDeleted:true}, false), 'Original deleted — can regenerate');
});

test('#597 render() rebuilds the badge attribute and the language listener re-renders', () => {
    assert.match(smartCanvas, /const nodeStateLabel = regenPanelShown \? '' : nodeStateBadgeLabel\(nodeState, retrievalItems, node, isPending\);/);
    assert.match(smartCanvas, /data-state-label="\$\{escapeHtml\(nodeStateLabel\)\}"/);
    // smart-canvas.js 在工作树里是 CRLF，行尾要同时允许 \n 与 \r\n。
    assert.match(smartCanvas, /window\.addEventListener\('studio-lang-change', \(\) => \{[\s\S]*?\r?\n {4}render\(\);\r?\n\}\);/);
});
