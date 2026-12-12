// #194 测试侧假核心（harness）。
//
// static/js/ 下的画布脚本是 classic <script> 模块：它们共享同一个全局词法作用域
// （每个文件的顶层 let/const/function 落在同一作用域，跨文件重复声明会让整个
// 后加载文件解析失败，SyntaxError）。本文件用 node:vm 复刻同样的环境：
//   1. vm.createContext 建 context，window 指向 context 自身（浏览器里 window === 全局对象）；
//   2. 按 static/smart-canvas.html 的 <script> 标签顺序，把模块逐个 runInContext 进同一 context；
//   3. 预桩 vm context 里缺失的浏览器全局（document/location/localStorage/CustomEvent/
//      requestAnimationFrame/fetch/可控定时器等）。
//
// 用法（见各 test-*.mjs）：
//   import { createCanvasContext, loadModules, evaluate, globalFunction } from './harness.mjs';
//   const { ctx, harness } = createCanvasContext();
//   loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js']);
//   globalFunction(ctx, 'escapeHtml');   // 顶层 function/var：context 全局对象的属性
//   evaluate(ctx, 'settings.width');     // let/const：只活在词法环境，必须用表达式读
//
// 若 loadModules 抛 SyntaxError（"Identifier X has already been declared"），是加载顺序或
// HTML_SCRIPT_ORDER 表的问题（tests/test_canvas_core_layer.py 有文本侧守卫），不是被测代码问题。

import { readFileSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(here, '..', '..');
export const JS_DIR = path.join(ROOT, 'static', 'js');

// 画布相关脚本的相对加载顺序（与 static/smart-canvas.html 的 <script src> 顺序一致）。
// i18n-core.js 不是 HTML 里的 <script src>：static/js/i18n.js 在运行时注入它
// （解析期 document.write、否则异步 append），等效运行于 outpaint-ratios.js 之前，
// 故本表排在最前。HTML 变更时本表必须同步更新——
// tests/test_canvas_module_units.py::test_harness_order_matches_html 会钉住。
export const HTML_SCRIPT_ORDER = [
    'i18n-core.js',
    'outpaint-ratios.js',
    'canvas-node-types.js',
    'canvas-core.js',
    'canvas-state.js',
    'project-canvas-mutations.js',
    'canvas-layout-utils.js',
    'canvas-connections.js',
    // #223：下载层（见 static/js/canvas-download.js）
    'canvas-download.js',
    'canvas-result-retrieval.js',
    'canvas-media-history.js',
    'canvas-undo.js',
    // #272：画布批注层（见 static/js/canvas-annotations.js）
    'canvas-annotations.js',
    'canvas-node-ops.js',
    // #255：分数坐标骨架（0..1 公共坐标，crop/mask/brush 换算地基）。
    'canvas-geometry.js',
    // #246：freeSpot 落点扫描（右移碰撞扫描 + 200 步上限 + 批量行排）。
    'canvas-placement.js',
    // #255：ComfyArt vectorPath.ts MIT 移植（路径归一化 / 缩放纯函数）。
    'canvas-vector-path.js',
    'canvas-image-toolbar.js',
    'canvas-image-color.js',
    'canvas-image-editor.js',
    // #255：图像分层 + 图层面板（layers.ts MIT 移植 + store/合成/面板）。
    'canvas-layers.js',
    // #253：拖拽对齐吸附纯函数 + 参考线 overlay（零核心引用）。
    'canvas-snap.js',
    // #253：就地快速重命名 + 右键操作卡可见性纯函数（零核心引用）。
    'canvas-quick-edit.js',
    'canvas-generation-cascade.js',
    'canvas-generation-tasks.js',
    'canvas-agent-navigation.js',
    'canvas-agent-activity.js',
    'canvas-agent-completion.js',
    'canvas-agent-chat.js',
    'canvas-agent-viewport.js',
    'canvas-agent-tui.js',
    // #324（ADR-0026）：跨项目搜索面板（static/js/canvas-search.js，IIFE 自挂载）。
    'canvas-search.js',
    'canvas-chat-capture.js',
    'canvas-toolbar-tooltips.js',
    'smart-canvas.js',
];

function makeElement(tag = 'div') {
    const classes = new Set();
    const attrs = new Map();
    const listeners = new Map();
    const el = {
        tagName: String(tag).toUpperCase(),
        children: [],
        parentNode: null,
        style: {
            setProperty(name, value){ this[name] = String(value); },
            removeProperty(name){ delete this[name]; },
            getPropertyValue(name){ return this[name] || ''; },
        },
        get childNodes(){ return this.children; },
        set childNodes(value){ this.children = value; },
        dataset: {},
        value: '',
        checked: false,
        disabled: false,
        hidden: false,
        textContent: '',
        innerHTML: '',
        // <dialog> 表面（#317：fork 选择器从 prompt() 换成画布自有 <dialog>）。
        // 只补真实契约（open / returnValue / show / showModal / close→close 事件），
        // 不解析 innerHTML、不做焦点/模态语义——那些是浏览器 runner 的事。
        open: false,
        returnValue: '',
        classList: {
            add: (...cs) => cs.forEach((c) => classes.add(String(c))),
            remove: (...cs) => cs.forEach((c) => classes.delete(String(c))),
            contains: (c) => classes.has(String(c)),
            toggle: (c, force) => {
                const s = String(c);
                // DOM 语义：toggle(c) 翻转；toggle(c, force) 强制设置。
                const on = force === undefined ? !classes.has(s) : Boolean(force);
                if (on) classes.add(s); else classes.delete(s);
                return on;
            },
            toString: () => [...classes].join(' '),
        },
        hasAttribute: (n) => attrs.has(String(n)),
        getAttribute: (n) => (attrs.has(String(n)) ? attrs.get(String(n)) : null),
        setAttribute: (n, v) => { attrs.set(String(n), String(v)); },
        removeAttribute: (n) => { attrs.delete(String(n)); },
        addEventListener: (t, fn) => {
            const arr = listeners.get(t) || [];
            arr.push(fn);
            listeners.set(t, arr);
        },
        removeEventListener: () => {},
        dispatchEvent: (ev) => {
            (listeners.get(ev.type) || []).slice().forEach((fn) => fn.call(el, ev));
            return true;
        },
        appendChild: (child) => { el.children.push(child); child.parentNode = el; return child; },
        append: (...children) => children.forEach(child => el.appendChild(child)),
        contains: (node) => node === el || el.children.some(child => child.contains(node)),
        insertAdjacentHTML: () => {},
        removeChild: (child) => { el.children = el.children.filter((c) => c !== child); return child; },
        replaceChild: (newChild, oldChild) => {
            const i = el.children.indexOf(oldChild);
            if (i >= 0) el.children[i] = newChild;
            return oldChild;
        },
        remove: () => {},
        show: () => { el.open = true; },
        showModal: () => { el.open = true; },
        // 真实语义：close(retval) 先写 returnValue 再派发 close 事件（retval 省略则不动）。
        close: (retval) => {
            if (retval !== undefined) el.returnValue = String(retval);
            el.open = false;
            (listeners.get('close') || []).slice().forEach((fn) => fn.call(el, { type: 'close' }));
        },
        matches: (selector) => selector.split(',').some(part => {
            const singleClass = /^\.([\w-]+)$/.exec(part.trim());
            return singleClass ? classes.has(singleClass[1]) : false;
        }),
        querySelector: () => null,
        querySelectorAll: () => [],
        getBoundingClientRect: () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }),
        focus: () => {},
        blur: () => {},
        click: () => { (listeners.get('click') || []).slice().forEach((fn) => fn.call(el, { type: 'click' })); },
    };
    return el;
}

export function createCanvasContext({ locationSearch = '' } = {}) {
    const ctx = vm.createContext({});

    const harness = {
        ctx,
        makeElement,
        // 注册（或取回）一个 document.getElementById 能找到的元素。
        // 浏览器里 getElementById 找不到返回 null，所以测试必须显式注册被测元素，
        // 不能依赖桩自动造出来——那会把「页面里没有这个 DOM 节点」的缺陷盖掉。
        elementsById: new Map(),
        element(id, tag = 'div') {
            if (!harness.elementsById.has(id)) harness.elementsById.set(id, makeElement(tag));
            return harness.elementsById.get(id);
        },
        // document.createElement('dialog') 建出来的弹层，按创建顺序记录（#317 起
        // 画布自有弹层靠 document.body.appendChild + showModal 呈现，测试要从这里取句柄）。
        dialogs: [],
        // document.querySelector(All) 的结果，按选择器注册。
        queryResults: Object.create(null),
        querySelectorAll(selector, els) { harness.queryResults[selector] = els; return els; },
        // document.addEventListener 的记录。
        documentListeners: new Map(),
        fireDocumentEvent(type) {
            (harness.documentListeners.get(type) || []).slice().forEach((fn) => fn.call(document, { type }));
        },
        // window.addEventListener / dispatchEvent 的记录。
        windowListeners: new Map(),
        dispatchedEvents: [],
        // 可控定时器：被测代码的 setTimeout 记录在这里，测试显式 advanceTimers() 才触发。
        timers: [],
        timerSeq: 1,
        advanceTimers() {
            const due = harness.timers.filter((t) => !t.fired && !t.cancelled);
            due.forEach((t) => { t.fired = true; t.fn(...t.args); });
            return due.length;
        },
        intervals: [],
        clearIntervals() { harness.intervals.length = 0; return true; },
        // requestAnimationFrame 队列，测试显式 flushRafs() 才跑。
        rafQueue: [],
        rafSeq: 1,
        flushRafs() {
            const due = harness.rafQueue.splice(0);
            due.forEach((t) => t.fn(0));
            return due.length;
        },
        // localStorage 底层存储。
        store: new Map(),
    };

    const document = {
        readyState: 'complete',
        documentElement: makeElement('html'),
        head: makeElement('head'),
        body: makeElement('body'),
        currentScript: null,
        createElement: (t) => {
            const el = makeElement(t);
            if (String(t).toLowerCase() === 'dialog') harness.dialogs.push(el);
            return el;
        },
        getElementById: (id) => harness.elementsById.get(id) || null,
        querySelector: (sel) => (harness.queryResults[sel] || [])[0] || null,
        querySelectorAll: (sel) => harness.queryResults[sel] || [],
        addEventListener: (type, fn) => {
            const arr = harness.documentListeners.get(type) || [];
            arr.push(fn);
            harness.documentListeners.set(type, arr);
        },
        removeEventListener: () => {},
        write: () => {},
    };

    // window === 全局对象（classic script 的共享作用域载体）。
    ctx.window = ctx;

    // 宿主透传：裸 vm context 没有这些 WHATWG/宿主全局，不注入 canvas-core 顶层的
    // `new URLSearchParams(location.search)` 直接 ReferenceError。
    ctx.URL = URL;
    ctx.URLSearchParams = URLSearchParams;
    ctx.AbortSignal = AbortSignal;
    // #761：空页面也要订阅后挂载的浮窗。需要触发通知的用例自行注入可控观察器。
    ctx.MutationObserver = class { observe() {} disconnect() {} };
    ctx.console = console;
    ctx.queueMicrotask = (fn) => { Promise.resolve().then(fn); };
    ctx.setTimeout = (fn, ms, ...args) => {
        const id = harness.timerSeq++;
        harness.timers.push({ id, fn, ms: ms || 0, args, fired: false, cancelled: false });
        return id;
    };
    ctx.clearTimeout = (id) => {
        const t = harness.timers.find((x) => x.id === id);
        if (t) t.cancelled = true;
    };
    ctx.setInterval = (fn, ms, ...args) => {
        const id = harness.timerSeq++;
        harness.intervals.push({ id, fn, ms: ms || 0, args });
        return id;
    };
    ctx.clearInterval = (id) => { harness.intervals = harness.intervals.filter((t) => t.id !== id); };
    ctx.requestAnimationFrame = (fn) => {
        const id = harness.rafSeq++;
        harness.rafQueue.push({ id, fn });
        return id;
    };
    ctx.cancelAnimationFrame = (id) => { harness.rafQueue = harness.rafQueue.filter((t) => t.id !== id); };
    ctx.fetch = async () => { throw new Error('fetch is disabled in the unit harness'); };
    // #348：统一 toast（static/js/ui-toast.js）不属画布模块加载集（is_canvas_module 口径），
    // 被测代码里的 ffToast.error/info/success 走记录式桩，断言可读 harness.toasts。
    harness.toasts = [];
    ctx.ffToast = {
        error: (msg) => harness.toasts.push({ type: 'error', message: String(msg) }),
        info: (msg) => harness.toasts.push({ type: 'info', message: String(msg) }),
        success: (msg) => harness.toasts.push({ type: 'success', message: String(msg) }),
    };
    ctx.CustomEvent = class CustomEvent {
        constructor(type, options = {}) { this.type = type; this.detail = options && options.detail; }
    };
    ctx.Event = class Event {
        constructor(type) { this.type = type; }
    };
    ctx.addEventListener = (type, fn) => {
        const arr = harness.windowListeners.get(type) || [];
        arr.push(fn);
        harness.windowListeners.set(type, arr);
    };
    ctx.removeEventListener = () => {};
    ctx.dispatchEvent = (ev) => { harness.dispatchedEvents.push(ev); return true; };
    ctx.location = {
        search: locationSearch,
        hash: '',
        href: 'http://localhost/static/smart-canvas.html' + (locationSearch || ''),
        origin: 'http://localhost',
        protocol: 'http:',
        host: 'localhost',
        hostname: 'localhost',
        pathname: '/static/smart-canvas.html',
    };
    ctx.localStorage = {
        getItem: (k) => (harness.store.has(k) ? harness.store.get(k) : null),
        setItem: (k, v) => { harness.store.set(k, String(v)); },
        removeItem: (k) => { harness.store.delete(k); },
        clear: () => { harness.store.clear(); },
        key: (i) => [...harness.store.keys()][i] || null,
        get length() { return harness.store.size; },
    };
    ctx.navigator = { language: 'zh-CN', languages: ['zh-CN'], userAgent: 'node-unit-harness' };
    ctx.screen = { width: 1920, height: 1080 };
    ctx.performance = { now: () => 0 };
    ctx.alert = () => {};
    ctx.confirm = () => true;
    ctx.prompt = () => null;
    ctx.document = document;

    return { ctx, harness };
}

// 按 HTML_SCRIPT_ORDER 的相对顺序把 names 逐个加载进 ctx（共享全局词法作用域）。
export function loadModules(ctx, names) {
    const requested = [...new Set(names)];
    if (requested.length !== names.length) throw new Error(`harness: duplicate module requested: ${names.join(', ')}`);
    const unknown = requested.filter((n) => !HTML_SCRIPT_ORDER.includes(n));
    if (unknown.length > 0) throw new Error(`harness: module(s) not in HTML_SCRIPT_ORDER: ${unknown.join(', ')}`);
    const ordered = HTML_SCRIPT_ORDER.filter((n) => requested.includes(n));
    for (const name of ordered) {
        const source = readFileSync(path.join(JS_DIR, name), 'utf8');
        try {
            vm.runInContext(source, ctx, { filename: `static/js/${name}` });
        } catch (err) {
            throw new Error(`harness: failed to load static/js/${name}: ${err && err.message}`);
        }
    }
    return ctx;
}

// 读词法环境里的 let/const（顶层 let/const 不是全局对象的属性，只能这样取）。
export function evaluate(ctx, expression) {
    return vm.runInContext(expression, ctx, { filename: '<evaluate>' });
}

// 取顶层 function/var（是 context 全局对象的属性）。
export function globalFunction(ctx, name) {
    const value = ctx[name];
    if (typeof value !== 'function') {
        throw new Error(`harness: expected top-level function ${name}, got ${typeof value}`);
    }
    return value;
}

// vm context 是独立的 V8 realm：里面 new 出来的对象带 context 自己的 Object.prototype，
// 宿主侧 assert.deepEqual（prototype 敏感）会跨 realm 假红。
// 断言前把被测函数返回的纯数据 JSON 往返一次，转回宿主 realm（仅限可序列化结果）。
export function fromContext(value) {
    return JSON.parse(JSON.stringify(value));
}
