import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {createCanvasContext, evaluate, fromContext, globalFunction, loadModules, JS_DIR} from './harness.mjs';
import {declarations, editor} from './smart-human-handlers-harness-392.mjs';

const smartCanvas = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const bundle = readFileSync(path.join(JS_DIR, 'i18n', 'smart-canvas.js'), 'utf8');
const styles = readFileSync(path.join(JS_DIR, '..', 'css', 'smart-canvas.css'), 'utf8');

// #643：圆点判定必须是纯函数并走真实 i18n 词条，这样切换语言时 render() 重跑即可刷新。
function helpers(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-core.js']);
    evaluate(ctx, bundle);
    evaluate(ctx, declarations('smart-canvas.js'));
    const entries = fromContext(ctx.window.StudioI18n.entries());
    let lang = 'zh';
    ctx.window.StudioI18n.t = key => entries[lang]?.[key] ?? key;
    return {
        entries,
        setLang: next => { lang = next; },
        cardShown: globalFunction(ctx, 'nodeStateCardShown'),
        dotVisible: globalFunction(ctx, 'nodeStateDotVisible'),
        groupEntries: globalFunction(ctx, 'groupStateDotEntries'),
        groupLabel: globalFunction(ctx, 'groupStateDotLabel'),
        groupDotHtml: globalFunction(ctx, 'groupStateDotHtml'),
        fillGroupDot: globalFunction(ctx, 'fillGroupStateDot'),
    };
}

// #643：#639 起状态由 deriveImageNodeState 一次推导，判定直接读 state（body / badge / review / reviewInBody），
// 不再匹配主体 HTML——HTML 一改文案或类名，正则就会悄悄失效。
const state = (body, extra = {}) => ({badge: '', body, review: null, reviewInBody: false, ...extra});

test('#643 闲置 regen 节点的斜条纹与 #597 的药丸 / 色点都不再存在', () => {
    assert.doesNotMatch(styles, /repeating-linear-gradient\(135deg, color-mix\(in srgb, var\(--regen\)/);
    assert.doesNotMatch(styles, /\.image-node\[data-state-label\]::after/);
    assert.doesNotMatch(styles, /\.image-node\[data-state\]::before/);
    assert.doesNotMatch(styles, /content: attr\(data-state-label\)/);
    assert.doesNotMatch(styles, /\.image-node\[data-state="regen"\]::after/);
    assert.doesNotMatch(styles, /\.image-node\[data-state="regen"\]:not\(\[data-state-label\]\)::before/);
});

test('#643 圆点是真按钮，按 --canvas-scale 补偿至 8px，组框受内边距约束', () => {
    assert.match(styles, /\.image-node \{\r?\n  --state-dot-size: clamp\(4px, calc\(8px \/ var\(--canvas-scale, 1\)\), 32px\);/);
    assert.match(styles, /--state-dot-halo: max\(2px, calc\(2px \/ var\(--canvas-scale, 1\)\)\);/);
    const dot = styles.match(/\.image-node > \.node-state-dot \{([^}]*)\}/);
    assert.ok(dot, 'dot rule missing');
    assert.match(dot[1], /width: var\(--state-dot-size\);/);
    assert.match(dot[1], /height: var\(--state-dot-size\);/);
    assert.match(dot[1], /border-radius: 50%;/);
    assert.match(dot[1], /box-shadow: 0 0 0 var\(--state-dot-halo\) var\(--card\);/);
    assert.match(dot[1], /left: min\(var\(--state-dot-inset\), calc\(var\(--state-dot-band\) - var\(--state-dot-size\)\)\);/);
    assert.match(dot[1], /top: min\(var\(--state-dot-inset\), calc\(var\(--state-dot-band\) - var\(--state-dot-size\)\)\);/);
    assert.match(styles, /\.image-node\.group-node,\r?\n\.image-node\.history-group-node,\r?\n\.image-node\.smart-group-node \{\r?\n  --state-dot-inset: 3px;\r?\n  --state-dot-band: 14px;/);
    // 有框外文件名时圆点与文件名同一行、垂直居中、放在文件名左边（间距 4px）。
    assert.match(styles, /\.image-node:not\(\.group-node, \.history-group-node, \.smart-group-node\):has\(> \.node-body > \.image-wrap > \.image-name-badge\.image-name-badge-outside\) > \.node-state-dot \{\r?\n  left: calc\(-1 \* \(var\(--state-dot-size\) \+ 4px\)\);\r?\n  top: calc\(-20px \+ \(14px - var\(--state-dot-size\)\) \/ 2\);/);
    assert.match(smartCanvas, /<button type="button" class="node-state-dot" data-state-dot="\$\{escapeAttr\(node\.id\)\}"/);
    assert.match(smartCanvas, /data-state-dot-hint="\$\{escapeAttr\(stateDotHint\)\}" aria-label="\$\{escapeAttr\(dotLabel\)\}" title="\$\{escapeAttr\(dotLabel\)\}"/);
});

test('#643 圆点与浮层只用设计 token，不新增颜色字面量', () => {
    const start = styles.indexOf('/* #643 状态圆点');
    const end = styles.indexOf('.node-state-popover button:focus-visible');
    assert.ok(start > 0 && end > start, 'dot block not found');
    const block = styles.slice(start, end).replace(/\/\*[\s\S]*?\*\//g, '');
    assert.doesNotMatch(block, /#[0-9a-fA-F]{3,8}\b/);
    assert.doesNotMatch(block, /\brgba?\(/);
    assert.doesNotMatch(block, /\bhsla?\(/);
    assert.match(block, /\.image-node > \.node-state-dot \{[\s\S]*?background: var\(--muted\);/);
    assert.match(block, /\.image-node\[data-state="charged"\] > \.node-state-dot \{ background: var\(--charged\); \}/);
    assert.match(block, /\.image-node > \.node-state-dot:focus-visible \{[\s\S]*?outline: var\(--state-dot-halo\) solid var\(--accent\);/);
    assert.match(block, /\.node-state-popover \{[\s\S]*?box-shadow: var\(--shadow-overlay\);/);
});

test('#643 主体里已有卡片说明该状态时，节点外不出圆点', () => {
    const {cardShown, dotVisible} = helpers();
    assert.equal(cardShown(state('media')), false);
    assert.equal(cardShown(null), false);
    // deriveImageNodeState 里「主体自带卡片」的 body。
    for(const body of ['failure', 'review', 'regen', 'retrieval', 'recover', 'video', 'partial']){
        assert.equal(cardShown(state(body)), true, body);
        assert.equal(dotVisible(state(body, {badge: 'charged'}), false), false, body);
        assert.equal(dotVisible(state(body, {badge: 'charged'}), false, true), true, body);
        assert.equal(dotVisible(state(body, {badge: 'regen'}), false), false, body);
    }
    // 未确认提交卡挂在主体外（reviewInBody 为假）时也算有卡片；挂进主体时由 body === 'review' 覆盖。
    assert.equal(cardShown(state('media', {review: {waiting: true, unverified: []}, reviewInBody: false})), true);
    assert.equal(cardShown(state('media', {review: {waiting: true, unverified: []}, reviewInBody: true})), false);
    assert.equal(cardShown(state('media', {review: {waiting: false, unverified: []}, reviewInBody: false})), false);
    assert.equal(cardShown(state('media', {review: {abandoned: true}})), true);
    // 主体只有图片、状态是「可能已扣费」时出圆点；regen 状态一定带重新生成面板，所以不出。
    assert.equal(dotVisible(state('media', {badge: 'charged'}), false), true);
    assert.equal(dotVisible(state('regen', {badge: 'regen'}), false), false);
    // 生成中 / 取回中 / 无状态不出圆点；被收进分组的成员也不出自己的圆点。
    assert.equal(dotVisible(state('retrieval', {badge: 'fetch'}), false), false);
    assert.equal(dotVisible(state('generating'), false), false);
    assert.equal(dotVisible(state('media', {badge: 'charged'}), true), false);
    assert.equal(dotVisible(state('regen', {badge: 'regen'}), true), false);
    assert.equal(dotVisible(null, false), false);
});

test('#643 分组聚合圆点只收 charged / regen 且无卡片的成员，标题写「N 个节点：…」', () => {
    const {groupEntries, groupLabel, entries, setLang} = helpers();
    const members = [
        {id: 'a', title: 'A', state: 'charged', labelKey: 'smart.stateCharged', label: entries.zh['smart.stateCharged'], cardShown: false},
        {id: 'b', title: 'B', state: 'regen', labelKey: 'smart.stateOriginalDeleted', label: entries.zh['smart.stateOriginalDeleted'], cardShown: false},
        {id: 'c', title: 'C', state: 'regen', labelKey: 'smart.stateRegen', label: entries.zh['smart.stateRegen'], cardShown: true},
        {id: 'd', title: 'D', state: 'fetch', labelKey: 'smart.stateFetchingShort', label: entries.zh['smart.stateFetchingShort'], cardShown: false},
        {id: 'e', title: 'E', state: '', labelKey: '', label: '', cardShown: true},
        null,
    ];
    const picked = groupEntries(members);
    assert.deepEqual(Array.from(picked, entry => entry.id), ['a', 'b']);
    assert.equal(groupLabel(picked), `2 ${entries.zh['smart.agentPresentDiffNodes']}：${entries.zh['smart.stateCharged']} / ${entries.zh['smart.stateOriginalDeleted']}`);
    assert.equal(groupLabel([]), `0 ${entries.zh['smart.agentPresentDiffNodes']}`);
    setLang('en');
    const pickedEn = groupEntries(members.map(member => member ? {...member, label: entries.en[member.labelKey]} : member));
    assert.equal(groupLabel(pickedEn), `2 ${entries.en['smart.agentPresentDiffNodes']}：${entries.en['smart.stateCharged']} / ${entries.en['smart.stateOriginalDeleted']}`);
});

test('#643 成员不出自己的圆点，组框出聚合圆点，条目可定位到成员节点', () => {
    assert.match(smartCanvas, /const stateGroup = smartGroupContainingNode\(node\.id\);/);
    assert.match(smartCanvas, /const stateDotVisible = nodeStateDotVisible\(state, Boolean\(stateGroup\), Boolean\(warning \|\| node\.reference_note\)\);/);
    assert.match(smartCanvas, /stateDotEntryMap\.set\(node\.id, \{id: node\.id, title, state: nodeState, label: nodeStateLabel, cardShown: nodeStateCardShown\(state\), note: node\.reference_note, warning\}\);/);
    assert.match(smartCanvas, /function nodeStateCardShown\(state\)\{/);
    assert.match(smartCanvas, /function nodeStateDotVisible\(state, inGroup, hasDetails=false\)\{/);
    // 成员条目在 map 里收集，组框圆点在 map 之后回填（分组节点排在成员前面渲染）。
    assert.match(smartCanvas, /const entries = groupStateDotEntries\(\[group, \.\.\.smartGroupMembers\(group\)\]\.map\(member => stateDotEntryMap\.get\(member\.id\)\)\);/);
    assert.match(smartCanvas, /data-state-dot-group="1" data-state-dot-items="\$\{escapeAttr\(JSON\.stringify\(items\)\)\}"/);
    // 不重新推导成员状态：那条路会给核心新增跨模块引用，耦合守卫钉死了总数。
    assert.doesNotMatch(smartCanvas, /function memberStateEntry/);
    assert.match(smartCanvas, /canvasState\.nodes\.filter\(node => isSmartGroupNode\(node\)\)\.forEach\(group => \{/);
    assert.match(smartCanvas, /data-state-dot-locate="\$\{escapeAttr\(item\.id\)\}"/);
    assert.match(smartCanvas, /const nodeId = locate\.dataset\.stateDotLocate \|\| '';/);
    assert.match(smartCanvas, /if\(nodeId\) focusRevealNode\(nodeId\);/);
});

test('#643 圆点不参与选中与拖拽，浮层挂 body、可关、可重新贴锚', () => {
    assert.match(smartCanvas, /\['mousedown', 'pointerdown', 'click', 'dblclick', 'keydown', 'contextmenu'\]\.forEach\(type => \{/);
    assert.match(smartCanvas, /const dot = event\.target\?\.closest\?\.\('\.node-state-dot'\);\r?\n        if\(!dot\) return;\r?\n        event\.stopPropagation\(\);/);
    assert.match(smartCanvas, /el\.className = 'node-state-popover';\r?\n    el\.setAttribute\('role', 'dialog'\);/);
    assert.match(smartCanvas, /document\.body\.appendChild\(el\);/);
    assert.match(smartCanvas, /if\(event\.key === 'Escape' && stateDotPopover\) closeStateDotPopover\(\);/);
    assert.match(smartCanvas, /if\(event\.target\?\.closest\?\.\('\.node-state-popover, \.node-state-dot'\)\) return;\r?\n    closeStateDotPopover\(\);/);
    assert.match(smartCanvas, /smartCanvasAgentActivityBridge\(\)\?\.sync\(\);\r?\n    syncStateDotPopover\(\);/);
    // 浮层文案沿用现有 i18n，不新增词条；内容从圆点的数据属性读，不重新推导状态。
    assert.match(smartCanvas, /const stateDotHint = stateDotVisible \? \(nodeState === 'charged' \? tr\('smart\.submissionUnconfirmed'\) : tr\('smart\.regenerateNewCharge'\)\) : '';/);
    assert.match(smartCanvas, /const title = dotEl\.getAttribute\('aria-label'\) \|\| '';/);
    assert.match(smartCanvas, /items = JSON\.parse\(dotEl\.dataset\.stateDotItems \|\| '\[\]'\);/);
    assert.match(smartCanvas, /const count = `\$\{list\.length\} \$\{tr\('smart\.agentPresentDiffNodes'\)\}`;/);
});

test('#643 data-state-label 仍是浮层与 aria 的数据来源，但不再驱动可见元素', () => {
    // #639 起标签由一次推导的 state 决定（重新生成面板自带说明时不出标签）；圆点只把它当数据源。
    assert.match(smartCanvas, /const nodeStateLabel = state\?\.body === 'regen' \|\| !state \? ''\s*: nodeStateBadgeLabel\(/);
    assert.match(smartCanvas, /data-state-label="\$\{escapeHtml\(nodeStateLabel\)\}"/);
    assert.match(smartCanvas, /const dotLabel = stateDotLabel\(stateDotVisible \? nodeStateLabel : '', node\.reference_note, warning\);/);
    assert.match(smartCanvas, /aria-label="\$\{escapeAttr\(dotLabel\)\}" title="\$\{escapeAttr\(dotLabel\)\}"/);
});

// #643（review 1091 / #639 的 13dc4524）：有图但原图已删除的节点由推导给出 badge=regen，
// 圆点只读 state.badge，不再在展示层判断 resultDeleted / needsRegeneration。
// deriveImageNodeState 依赖 canvas-node-ops / canvas-agent-tui，所以这里用完整 harness + 真实 i18n 词条。
test('#643 有图 + resultDeleted 的节点保留圆点，aria-label 是「原图已删除」', () => {
    const {ctx, node} = editor([{id: 'result', images: [{url: '/kept.png', output_id: 'kept'}], resultDeleted: true}]);
    loadModules(ctx, ['i18n-core.js', 'canvas-node-ops.js', 'canvas-agent-tui.js']);
    evaluate(ctx, bundle);
    ctx.projectVideoFailure = () => null;
    ctx.setTimeout = () => 1;
    ctx.clearTimeout = () => {};
    evaluate(ctx, 'canvas.history=[]; Date.now=()=>1800000005000;');
    const entries = fromContext(ctx.window.StudioI18n.entries());
    ctx.window.StudioI18n.t = key => entries.zh?.[key] ?? key;
    const cardShown = globalFunction(ctx, 'nodeStateCardShown');
    const dotVisible = globalFunction(ctx, 'nodeStateDotVisible');
    const badgeLabel = globalFunction(ctx, 'nodeStateBadgeLabel');

    const derived = ctx.deriveImageNodeState({node: node()});
    assert.equal(derived.body, 'media');
    assert.equal(derived.badge, 'regen');
    assert.equal(cardShown(derived), false);
    assert.equal(dotVisible(derived, false), true);
    // 分组里由组框出聚合圆点，成员自己不出。
    assert.equal(dotVisible(derived, true), false);
    const label = badgeLabel(derived.badge, derived.retrievalItems, node(), false);
    assert.equal(label, entries.zh['smart.stateOriginalDeleted']);
    assert.ok(label.startsWith('原图已删除'), label);

    // 需要重新生成但原图未删除时是同一个圆点，只是文案不同。
    const regenNode = {...node(), resultDeleted: false, needsRegeneration: true};
    const regen = ctx.deriveImageNodeState({node: regenNode});
    assert.equal(regen.body, 'media');
    assert.equal(regen.badge, 'regen');
    assert.equal(dotVisible(regen, false), true);
    assert.equal(badgeLabel(regen.badge, regen.retrievalItems, regenNode, false), entries.zh['smart.stateRegen']);

    // 主体有卡片时仍然不出圆点（卡片自己说明）。
    const failed = ctx.deriveImageNodeState({node: {...node(), images: []}, failures: [{taskId: 'project_img_x', error: 'invalid_size', at: 1800000001000}]});
    assert.equal(failed.body, 'failure');
    assert.equal(failed.badge, '');
    assert.equal(dotVisible(failed, false), false);
});

test('#643 组框圆点的颜色跟成员里最需要处理的状态走：有「可能已扣费」就不是中性灰', () => {
    const {groupDotHtml, entries} = helpers();
    const charged = {id: 'a', title: 'Image', state: 'charged', label: entries.zh['smart.stateCharged'], cardShown: false};
    const regen = {id: 'b', title: 'Image', state: 'regen', label: entries.zh['smart.stateOriginalDeleted'], cardShown: false};
    assert.match(groupDotHtml('g', [regen, charged]), / data-state-dot-tone="charged"/);
    assert.match(groupDotHtml('g', [regen]), / data-state-dot-tone="regen"/);
    assert.equal(groupDotHtml('g', []), '');
    assert.match(styles, /\.image-node > \.node-state-dot\[data-state-dot-tone="charged"\] \{ background: var\(--charged\); \}/);
});

test('#643 回填组框圆点时，成员标题里的 $ 序列按原样进属性，不展开成节点自己的 HTML', () => {
    const {groupDotHtml, fillGroupDot, entries} = helpers();
    const head = '<div class="image-node" data-id="g">';
    const tail = '<div class="node-body">body</div></div>';
    for(const title of ["A$'B", 'A$&B', 'A$$B', 'A$`B']){
        const dot = groupDotHtml('g', [{id: 'a', title, state: 'charged', label: entries.zh['smart.stateCharged'], cardShown: false}]);
        assert.equal(fillGroupDot(`${head}<!--state-dot-group-->${tail}`, dot), head + dot + tail, title);
    }
    assert.equal(fillGroupDot(`${head}<!--state-dot-group-->${tail}`, ''), head + tail);
});
