// #675：画布页不显示任何滚动条；藏掉之后滚轮仍要够得到框里的内容。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const read = file => readFileSync(new URL(`../../${file}`, import.meta.url), 'utf8');
const strip = source => source.replace(/\/\*[\s\S]*?\*\//g, '');
const html = read('static/smart-canvas.html');
const linked = pattern => [...html.matchAll(pattern)].map(match => match[1]);
const stylesheets = linked(/href="\/(static\/css\/[^"?]+\.css)/g);
const scripts = linked(/src="\/(static\/js\/[^"?]+\.js)/g);
const rules = css => [...strip(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map(match => ({selector: match[1].trim().replace(/\s+/g, ' '), body: match[2].replace(/\s+/g, '')}));
const rule = (css, selector) => rules(css).filter(item => item.selector === selector).map(item => item.body).join('');
const script = read('static/js/smart-canvas.js');

test('675 画布页只有一处滚动条规则，而且是隐藏', () => {
    assert.ok(stylesheets.includes('static/css/smart-canvas.css'));
    const found = [];
    for (const file of stylesheets) {
        for (const {selector, body} of rules(read(file))) {
            if (selector.includes('-webkit-scrollbar')) found.push(`${selector}{${body}}`);
            for (const declaration of body.match(/scrollbar-[a-z]+:[^;]*/g) ?? []) found.push(`${selector}{${declaration}}`);
        }
    }
    assert.deepEqual(found, ['*{scrollbar-width:none}', '*::-webkit-scrollbar{display:none;}']);
});

test('675 画布页脚本不另外注入会显示滚动条的样式', () => {
    for (const file of scripts) {
        const source = strip(read(file));
        assert.doesNotMatch(source, /scrollbar-(width|color|gutter)\s*:|scrollbar(Width|Color|Gutter)\s*=/, file);
        for (const match of source.matchAll(/::-webkit-scrollbar[^{]*\{([^}]*)\}/g)) {
            assert.match(match[1].replace(/\s+/g, ''), /^(display:none|height:0(!important)?);?$/, `${file}: ${match[0]}`);
        }
    }
});

test('675 设置页只在嵌入画布时隐藏滚动条', () => {
    const css = read('static/css/global-settings.css');
    assert.equal(rule(css, 'html.settings-embedded, html.settings-embedded *'), 'scrollbar-width:none;');
    assert.equal(rule(css, 'html.settings-embedded::-webkit-scrollbar, html.settings-embedded *::-webkit-scrollbar'), 'display:none;');
    assert.match(read('static/js/global-settings.js'), /if\(embedded\) document\.documentElement\.classList\.add\('settings-embedded'\);/);
});

test('675 代码块和工具输出自动换行', () => {
    const css = read('static/css/smart-canvas.css');
    for (const selector of ['.agent-md-code-block', '.agent-tui-tool-details pre']) {
        const body = rule(css, selector);
        assert.match(body, /white-space:pre-wrap;/, selector);
        assert.match(body, /overflow-wrap:anywhere;/, selector);
        assert.doesNotMatch(body, /white-space:pre;/, selector);
    }
});

function box({overflowY = 'visible', scrollHeight = 100, clientHeight = 100, scrollTop = 0, parentElement = null} = {}) {
    return {overflowY, scrollHeight, clientHeight, scrollTop, parentElement, closest: () => null};
}
function wheelRoute() {
    let handler, zooms = 0;
    const shell = box({overflowY: 'auto', scrollHeight: 4000, clientHeight: 800});
    shell.getBoundingClientRect = () => ({left: 0, top: 0});
    shell.addEventListener = (type, listener) => { handler = listener; };
    const context = vm.createContext({
        shell, viewport: {x: 0, y: 0, scale: 1}, window: {innerHeight: 800},
        composerPromptView: {mode: 'normal'}, promptNodeFlowView: {mode: 'normal'},
        getComputedStyle: element => ({overflowY: element.overflowY}),
        canvasWheelZoomFactor: () => 2, safeScale: value => value, applyViewport: () => zooms++,
    });
    vm.runInContext(script.slice(script.indexOf('function canvasWheelIsReserved('), script.indexOf('shell.ondragover =')), context);
    return (target, extra = {}) => {
        const before = zooms;
        let prevented = false;
        handler({target, clientX: 1, clientY: 1, preventDefault: () => { prevented = true; }, ...extra});
        return {zoomed: zooms > before, prevented};
    };
}

test('675 指针下的框放不下时滚轮归框，滚到边界也不改去缩放', () => {
    const wheel = wheelRoute();
    const kept = {zoomed: false, prevented: false}, zoomed = {zoomed: true, prevented: true};
    const scroller = box({overflowY: 'auto', scrollHeight: 400});
    assert.deepEqual(wheel(scroller), kept);
    assert.deepEqual(wheel(box({parentElement: box({parentElement: scroller})})), kept);
    for (const scrollTop of [0, 300]) assert.deepEqual(wheel(box({overflowY: 'scroll', scrollHeight: 400, scrollTop})), kept);
    assert.deepEqual(wheel(box({overflowY: 'auto'})), zoomed, '放得下的框照旧缩放画布');
    assert.deepEqual(wheel(box({overflowY: 'auto', scrollHeight: 101})), zoomed, '1px 的取整误差不算放不下');
    assert.deepEqual(wheel(box({overflowY: 'hidden', scrollHeight: 400})), zoomed, '裁掉内容的框滚不动');
    assert.deepEqual(wheel(box()), zoomed, '画布容器自身不算');
});

test('675 Ctrl+滚轮和触控板捏合在框上仍缩放画布', () => {
    const wheel = wheelRoute();
    assert.deepEqual(wheel(box({overflowY: 'auto', scrollHeight: 400}), {ctrlKey: true}), {zoomed: true, prevented: true});
});

function stripWheel({selector = '.prompt-flow-context-list', overflowX = 'auto', scrollWidth = 900, scrollLeft = 0, ...event} = {}) {
    const start = script.indexOf('function horizontalStripWheel(');
    assert.ok(start >= 0, 'horizontalStripWheel 存在');
    const source = script.slice(start, script.indexOf('\n}', start) + 2);
    const context = vm.createContext({getComputedStyle: () => ({overflowX})});
    vm.runInContext(source, context);
    let position = scrollLeft, prevented = false, stopped = false;
    const strip = {clientWidth: 300, scrollWidth, get scrollLeft() { return position; }, set scrollLeft(value) { position = Math.max(0, Math.min(scrollWidth - 300, value)); }};
    context.horizontalStripWheel({target: {closest: list => list.split(',').map(item => item.trim()).includes(selector) ? strip : null},
        deltaX: 0, deltaY: 0, preventDefault: () => { prevented = true; }, stopPropagation: () => { stopped = true; }, ...event});
    return {scrollLeft: position, prevented, stopped};
}
const taken = scrollLeft => ({scrollLeft, prevented: true, stopped: true});
const passed = {scrollLeft: 0, prevented: false, stopped: false};

test('675 引用条：竖向滚轮转成横向滚动', () => {
    assert.deepEqual(stripWheel({deltaY: 100}), taken(100));
    assert.deepEqual(stripWheel({deltaX: 80, deltaY: 5}), taken(80));
    assert.deepEqual(stripWheel({deltaY: 100, ctrlKey: true}), passed);
    assert.deepEqual(stripWheel({deltaY: 100, overflowX: 'hidden'}), passed, '最近引用那一组按尺寸适配，不滚');
    assert.deepEqual(stripWheel({deltaY: 100, scrollWidth: 300}), passed);
    assert.match(script, /promptFlowContext\?\.addEventListener\('wheel', horizontalStripWheel, \{passive:false\}\);/);
});

test('675 悬浮菜单：放不下时竖向滚轮转成横向滚动，滚到头也不交给画布', () => {
    const menu = {selector: '.smart-node-floating-menu'};
    assert.deepEqual(stripWheel({...menu, deltaY: 100}), taken(100));
    assert.deepEqual(stripWheel({...menu, deltaX: -50, scrollLeft: 80}), taken(30));
    assert.deepEqual(stripWheel({...menu, deltaY: 100, scrollLeft: 600}), taken(600));
    assert.deepEqual(stripWheel({...menu, deltaY: -100}), taken(0));
    assert.deepEqual(stripWheel({...menu, deltaY: 100, scrollWidth: 300}), passed, '放得下就照旧缩放画布');
    assert.deepEqual(stripWheel({...menu, deltaY: 100, overflowX: 'visible'}), passed, '宽屏下菜单不是滚动框');
    assert.match(script, /world\.addEventListener\('wheel', horizontalStripWheel, \{passive:false\}\);/);
});

test('675 悬浮菜单上 Ctrl+滚轮仍缩放画布', () => {
    assert.deepEqual(stripWheel({selector: '.smart-node-floating-menu', deltaY: 100, ctrlKey: true}), passed);
    assert.deepEqual(wheelRoute()(box(), {ctrlKey: true}), {zoomed: true, prevented: true});
});
