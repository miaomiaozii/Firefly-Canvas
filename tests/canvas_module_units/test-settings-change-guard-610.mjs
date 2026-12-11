import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { createCanvasContext, JS_DIR, ROOT } from './harness.mjs';

const markup = readFileSync(join(ROOT, 'static/global-settings.html'), 'utf8');
const settingsScript = readFileSync(join(JS_DIR, 'global-settings.js'), 'utf8');
const canvasScript = readFileSync(join(JS_DIR, 'smart-canvas.js'), 'utf8');
const settingsUrl = '/api/global-settings';
const providersUrl = '/api/providers';
const preferencesUrl = `${settingsUrl}/preferences`;
const libraryUrl = `${settingsUrl}/project-library`;
const cliUrls = { codex: '/api/codex/status', gemini: '/api/gemini-cli/status' };
const startingPath = '/library/current';
const newPath = '/library/new';
const provider = {
    id: 'test-provider', name: 'Test provider', protocol: 'openai', base_url: 'https://provider.example',
    has_key: true, key_preview: '••••1234', image_models: ['model-a'], model_selection_version: 1,
    available_models: { image_models: ['model-a', 'model-b'] },
};
const turn = () => new Promise(resolve => setImmediate(resolve));
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => structuredClone(data) });

// Only these DOM operations are needed by the settings page. Use its actual markup and
// handlers so form wiring, dynamically rendered pickers and dialog actions are covered.
function settingsDom(ctx, harness) {
    const { document: doc } = ctx;
    const handlers = new WeakMap();
    const listeners = owner => {
        if (!handlers.has(owner)) handlers.set(owner, new Map());
        return handlers.get(owner);
    };
    function wire(owner) {
        owner.addEventListener = (type, fn, options) => {
            const entry = { fn, once: options?.once };
            listeners(owner).set(type, [...(listeners(owner).get(type) || []), entry]);
        };
        owner.removeEventListener = (type, fn) => listeners(owner).set(type, (listeners(owner).get(type) || []).filter(entry => entry.fn !== fn));
    }
    function fire(target, type, props = {}, bubbles = false) {
        const event = { type, target, defaultPrevented: false, ...props };
        let stopped = false;
        event.preventDefault = () => { event.defaultPrevented = true; };
        event.stopPropagation = () => { stopped = true; };
        for (let current = target; current; current = bubbles && !stopped && current.parentNode) {
            event.currentTarget = current;
            for (const { fn, once } of [...(listeners(current).get(type) || [])]) {
                if (once) current.removeEventListener(type, fn);
                fn.call(current, event);
            }
        }
        return event;
    }
    function matches(el, selector) {
        if (selector.startsWith(':is(')) return selector.slice(4, -1).split(',').some(part => matches(el, part.trim()));
        if (selector.endsWith(':checked')) return el.checked && matches(el, selector.slice(0, -8));
        const [simple, attribute, expected] = /^(.*?)(?:\[([\w-]+)(?:="([^"]*)")?\])?$/.exec(selector).slice(1);
        if (attribute && (!el.hasAttribute(attribute) || (expected !== undefined && el.getAttribute(attribute) !== expected))) {
            // dataset updates must be visible to selectors on dynamically created controls.
            const key = attribute.startsWith('data-') && attribute.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
            if (!key || !(key in el.dataset) || (expected !== undefined && el.dataset[key] !== expected)) return false;
        }
        return !simple || (simple.startsWith('.') ? el.classList.contains(simple.slice(1)) : el.tagName.toLowerCase() === simple);
    }
    function query(root, selectors) {
        const descendants = el => el.children.flatMap(child => [child, ...descendants(child)]);
        return descendants(root).filter(el => selectors.split(/,(?![^()]*\))/).some(selector => {
            const parts = selector.trim().split(/\s+(?![^()]*\))/);
            return matches(el, parts.at(-1)) && (parts.length === 1 || Boolean(el.parentNode?.closest(parts[0])));
        }));
    }
    function mount(root, html) {
        const stack = [root];
        for (const match of html.matchAll(/<!--[\s\S]*?-->|<(\/?)([a-z][\w-]*)\b([^>]*)>|([^<]+)/gi)) {
            const [, closing, tag, attrs, literal] = match;
            const parent = stack.at(-1);
            if (literal) { if (literal.trim()) parent.appendText(literal); continue; }
            if (!tag) continue;
            if (closing) { if (stack.length > 1) stack.pop(); continue; }
            const el = make(tag);
            for (const [, name, quoted] of attrs.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) {
                el.setAttribute(name, quoted ?? '');
                if (name === 'id') harness.elementsById.set(quoted, el);
                else if (name === 'class') el.className = quoted;
                else if (['value', 'type'].includes(name)) el[name] = quoted;
                else if (['checked', 'disabled', 'hidden'].includes(name)) el[name] = true;
            }
            parent.append(el);
            if (!['input', 'img', 'br', 'hr', 'link', 'meta'].includes(tag) && !attrs.endsWith('/')) stack.push(el);
        }
    }
    function make(tag = 'div', el = harness.makeElement(tag)) {
        wire(el);
        let text = '';
        Object.defineProperties(el, {
            innerHTML: { set(html) { el.replaceChildren(); mount(el, html); } },
            textContent: { get: () => text + el.children.map(child => child.textContent).join(''), set: value => { text = value; } },
            className: { get: () => el.classList.toString(), set(value) {
                el.classList.toString().split(/\s+/).forEach(name => el.classList.remove(name));
                value.split(/\s+/).forEach(name => el.classList.add(name));
            } },
            options: { get: () => el.children },
        });
        el.appendText = value => { text += value; };
        el.matches = selectors => selectors.split(',').some(selector => matches(el, selector.trim()));
        el.closest = selector => el.matches(selector) ? el : el.parentNode?.closest?.(selector) ?? null;
        el.querySelectorAll = selectors => query(el, selectors);
        el.querySelector = selectors => query(el, selectors)[0] ?? null;
        el.replaceChildren = (...children) => { el.children = []; text = ''; el.append(...children); };
        el.remove = () => el.parentNode?.removeChild(el);
        el.focus = () => { doc.activeElement = el; };
        el.showModal = () => { el.open = true; el.querySelector('[autofocus]')?.focus(); };
        el.close = (value = el.returnValue) => { el.open = false; el.returnValue = value; fire(el, 'close'); };
        el.click = () => {
            if (el.disabled) return;
            const event = fire(el, 'click', {}, true);
            const form = el.closest('form[method="dialog"]');
            if (!event.defaultPrevented && form && el.tagName === 'BUTTON' && el.type !== 'button') el.closest('dialog').close(el.value);
        };
        return el;
    }
    wire(doc);
    wire(ctx);
    doc.createElement = make;
    doc.body = make('body');
    doc.body.parentNode = doc;
    doc.querySelector = selector => doc.body.querySelector(selector);
    doc.querySelectorAll = selector => doc.body.querySelectorAll(selector);
    doc.activeElement = doc.body;
    mount(doc.body, markup.split('<body')[1].replace(/^[^>]*>/, '').split('</body>')[0]);
    return fire;
}

async function setup({ embedded = false, savedTheme = 'dark', initialAppliedTheme = 'dark', search = '', language = 'en', tasks = [],
    translate = key => key, fetchFixture, readyKind = 'success' } = {}) {
    const { ctx, harness } = createCanvasContext();
    const fire = settingsDom(ctx, harness);
    const el = id => ctx.document.getElementById(id);
    const active = { path: startingPath, project_count: 3 };
    const preferences = { theme: savedTheme ?? 'light', upstream_direct: true };
    let appliedTheme = initialAppliedTheme;
    const applyTheme = theme => {
        appliedTheme = theme;
        fire(ctx, 'studio-theme-change', { detail: { theme } });
    };
    ctx.StudioTheme = { getApplied: () => appliedTheme, set: applyTheme };
    const providerSnapshot = { revision: 'rev-1', providers: [provider] };
    const timeline = [];
    const writes = [];
    const messages = [];
    const navigation = [];
    let receiveParentMessage = () => {};
    const parent = { postMessage(data, origin) {
        timeline.push(data.type);
        messages.push({ data, origin });
        receiveParentMessage(data, origin);
    } };
    ctx.self = ctx;
    ctx.top = ctx.parent = embedded ? parent : ctx;
    ctx.location.search = search;
    ctx.location.assign = path => navigation.push(path);
    ctx.history = { length: 1, back: () => navigation.push('back') };
    ctx.StudioI18n = { lang: () => language, t: translate };
    ctx.scrollTo = () => {};
    ctx.fetch = async (url, options = {}) => {
        const fixture = fetchFixture?.(url, options);
        if (fixture !== undefined) return fixture;
        if (options.method && options.method !== 'GET') return new Promise(resolve => {
            timeline.push(options.method);
            writes.push({ url, method: options.method, body: JSON.parse(options.body), resolve });
        });
        if (url === settingsUrl) return response({ project_library: active, preferences, photoshop: { connected: true } });
        if (Object.values(cliUrls).includes(url)) return response({ probe_status: 'checked' });
        if (url === preferencesUrl) return response({ preferences, theme_saved: savedTheme !== null });
        if (url === providersUrl) return response(providerSnapshot);
        if (url === `${settingsUrl}/chat-dock`) return response({ available: false });
        if (url.startsWith('/api/global-tasks?')) return response({tasks});
        if (url === '/api/config/data-diagnostics') return response({});
        throw new Error(`Unexpected fetch: ${url}`);
    };
    const end = settingsScript.lastIndexOf('})();');
    vm.runInContext(`${settingsScript.slice(0, end)}
        window.guardTest = {
            settingsDirty: typeof settingsDirty === 'function' && settingsDirty,
            settingsCloseDecision: typeof settingsCloseDecision === 'function' && settingsCloseDecision,
            waitForCanvasReadyForLibrarySwitch,
            clearProviderRevision: () => { providerRevision = null; updateWriteControls(); },
        };
    ${settingsScript.slice(end)}`, ctx, { filename: 'static/js/global-settings.js' });
    await turn();
    assert.equal(el('pageStatus').dataset.kind, readyKind, el('pageStatus').textContent);
    const card = () => el('providerList').querySelector('.provider-card');
    const update = (control, value, type = 'input') => {
        control[typeof value === 'boolean' ? 'checked' : 'value'] = value;
        fire(control, type, {}, true);
    };
    const currentPrepare = () => messages.filter(({ data }) => data.type === 'settings-prepare-project-library').at(-1);
    const ready = (ok, { origin = ctx.location.origin, source = parent, requestId = currentPrepare()?.data.requestId } = {}) => {
        assert.ok(requestId, 'the canvas must first receive a prepare request');
        fire(ctx, 'message', { origin, source, data: { type: 'settings-project-library-ready', requestId, ok } });
    };
    const dialog = () => el('settingsConfirmDialog');
    const dialogButton = approve => {
        assert.equal(dialog()?.open, true, 'a native settings confirmation must be open');
        const buttons = dialog().querySelectorAll('button');
        assert.equal(buttons.length, 2);
        return buttons[approve ? 1 : 0];
    };
    return {
        ctx, harness, el, card, update, applyTheme, writes, timeline, navigation, currentPrepare, ready, dialog, dialogButton,
        connectParent: receive => { receiveParentMessage = receive; },
        receive: (data, origin = ctx.location.origin, source = parent) => fire(ctx, 'message', {data, origin, source}),
        dirty: () => ctx.guardTest.settingsDirty(), closeDecision: () => ctx.guardTest.settingsCloseDecision(),
        prepare: () => ctx.guardTest.waitForCanvasReadyForLibrarySwitch(),
        unload: () => fire(ctx, 'beforeunload').defaultPrevented,
        dismissDialog: () => { if (!fire(dialog(), 'cancel').defaultPrevented) dialog().close(); },
        submitLibrary: () => fire(el('libraryForm'), 'submit', {}, true),
        respond: async (index, data, status) => {
            assert.ok(writes[index], `expected write #${index + 1}`);
            writes[index].resolve(response(data, status));
            await turn();
        },
    };
}

function h3ConsoleTask(id, channel, status, overrides = {}) {
    const complete = status === 'known';
    return {
        task_id: id, h3_channel: channel, status: 'running', kind: 'image', project_id: 'p1',
        model: channel === 'media' ? 'MiniMax-h3-image:media' : 'MiniMax-H3-Image',
        h3_usage_estimate: {
            pricing_version: 'soon-h3-v1', status,
            known_candidates: status === 'unknown' ? 0 : 1, total_candidates: complete ? 1 : 2,
            estimated_cost_usd: complete ? 0.1048467 : null,
            input_text_tokens: complete ? 8495 : null,
            input_image_tokens: complete ? 15366 : null,
            output_image_tokens: complete ? 16384 : null,
            ...overrides,
        },
    };
}

const consoleRow = (page, id) => page.el('taskConsoleList').querySelector(`[data-task-id="${id}"]`);

const studioMessages = {};
vm.runInNewContext(readFileSync(join(JS_DIR, 'i18n/studio.js'), 'utf8'), {
    window: { StudioI18n: { register: entries => Object.assign(studioMessages, entries) } },
});

function cliObserver({ language = 'zh', recovery = false } = {}) {
    const requests = { codex: [], gemini: [] };
    let settingsRecovery = recovery;
    const fetchFixture = (url, options) => {
        const provider = Object.keys(cliUrls).find(key => cliUrls[key] === url);
        if (provider) return new Promise((resolve, reject) => requests[provider].push({ options, resolve, reject }));
        if (url === settingsUrl && settingsRecovery) return response({ storage_recovery: { message: 'Storage recovery' } });
    };
    return {
        setup: () => setup({ language, translate: key => studioMessages[key]?.[language] ?? key, fetchFixture,
            readyKind: settingsRecovery ? 'error' : 'success' }),
        recovery: value => { settingsRecovery = value; },
        requests,
        card: (page, provider) => {
            const card = page.el('cliGrid').querySelector(`[data-cli-provider="${provider}"]`);
            assert.ok(card, `expected ${provider} status in the CLI grid`);
            return card;
        },
        complete: async (provider, index, data, status = 200) => {
            assert.ok(requests[provider][index], `expected ${provider} GET #${index + 1}`);
            requests[provider][index].resolve(response(data, status));
            await turn();
        },
    };
}

const checkedCli = (loggedIn, version = 'fixture 1.0') => ({
    probe_status: 'checked', installed: true, logged_in: loggedIn, raw: { login_status_checked: true }, version,
});
const cliState = card => card.dataset.probeStatus;
const cliPill = card => card.querySelector('.status-pill');
const cliRetry = card => card.querySelector('[data-cli-retry]');

function openCliPanel(page) {
    page.el('settingsNav').querySelector('[aria-controls="cliPanel"]').click();
}

test('#696 the settings page is usable while both same-origin status GETs are pending', async () => {
    const observer = cliObserver();
    const page = await observer.setup();
    for (const request of [observer.requests.codex, observer.requests.gemini]) {
        assert.equal(request.length, 1, 'GET settings without cli starts one independent request per host');
        assert.equal(request[0].options.method ?? 'GET', 'GET');
        assert.equal(request[0].options.mode, 'same-origin');
    }
    const codex = observer.card(page, 'codex');
    const gemini = observer.card(page, 'gemini');
    for (const card of [codex, gemini]) {
        assert.equal(cliState(card), 'pending');
        assert.equal(cliPill(card).textContent, '检查中…');
        assert.equal(cliRetry(card).hidden, true);
    }
    assert.equal(page.el('refreshAll').disabled, false);
    assert.equal(page.el('addProvider').disabled, false);
    assert.equal(page.el('photoshopStatus').dataset.connected, 'true');
    assert.match(page.el('librarySummary').textContent, /\/library\/current/);
    assert.equal(page.dirty(), false);

    const secret = page.card().querySelector('[data-field="api_key"]');
    page.update(secret, 'fake-draft-key');
    page.update(page.el('themeSelect'), 'light', 'change');
    page.update(page.el('libraryPath'), newPath);
    assert.equal(page.el('saveProviders').disabled, false);
    assert.equal(page.el('savePreferences').disabled, false);
    page.el('savePreferences').click();
    secret.focus();
    await observer.complete('codex', 0, checkedCli(true));
    assert.equal(cliState(codex), 'checked');
    assert.equal(cliPill(codex).textContent, '已安装 · 已登录');
    assert.equal(cliState(gemini), 'pending');
    assert.equal(page.ctx.document.activeElement, secret);
    assert.equal(secret.value, 'fake-draft-key');
    assert.equal(page.el('libraryPath').value, newPath);
    assert.equal(page.dirty(), true);
    await page.respond(0, { preferences: { theme: 'light', upstream_direct: true } });
    assert.equal(page.el('savePreferences').disabled, true);
    assert.equal(page.el('saveProviders').disabled, false);

    page.el('refreshAll').click();
    await turn();
    assert.equal(observer.requests.codex.length, 2);
    assert.equal(observer.requests.gemini.length, 1, 'global refresh never duplicates a pending host request');
    assert.equal(page.card().querySelector('[data-field="api_key"]'), secret);
    await observer.complete('gemini', 0, checkedCli(false));
    assert.equal(cliState(gemini), 'checked');
    assert.equal(cliPill(gemini).textContent, '已安装 · 未登录');
    assert.equal(cliPill(gemini).dataset.tone, 'warning');
    assert.equal(page.el('settingsIssues').hidden, false);
    assert.equal(page.ctx.document.activeElement, secret);
    assert.equal(page.dirty(), true);
    await observer.complete('codex', 1, checkedCli(true));
});

test('#696 timeout, failed checks and last checked values are distinct, with independent retry', async () => {
    const observer = cliObserver();
    const page = await observer.setup();
    openCliPanel(page);
    const codex = observer.card(page, 'codex');
    const gemini = observer.card(page, 'gemini');
    const lastChecked = checkedCli(false, 'cached version');
    delete lastChecked.probe_status;
    await observer.complete('codex', 0, { probe_status: 'timeout', last_checked: lastChecked });
    assert.equal(cliState(codex), 'timeout');
    assert.equal(cliPill(codex).textContent, '检查超时');
    assert.match(codex.textContent, /上次检查.*未登录.*cached version/);
    assert.equal(cliState(gemini), 'pending');
    assert.equal(page.el('settingsIssues').hidden, true, 'a last-known sign-out is not current');
    const retry = cliRetry(codex);
    assert.equal(retry.hidden, false);
    assert.equal(retry.textContent, '重试');
    retry.focus();
    retry.click();
    retry.click();
    assert.equal(observer.requests.codex.length, 2);
    assert.equal(observer.requests.gemini.length, 1);
    assert.equal(cliState(codex), 'pending');
    assert.equal(page.el('refreshAll').disabled, false);
    assert.equal(page.ctx.document.activeElement, retry);
    await observer.complete('gemini', 0, { probe_status: 'error', last_checked: null });
    assert.equal(cliState(gemini), 'error');
    assert.equal(cliPill(gemini).textContent, '检查失败');
    assert.doesNotMatch(gemini.textContent, /上次检查|未登录/);
    assert.equal(page.ctx.document.activeElement, retry);
    cliRetry(gemini).click();
    assert.equal(observer.requests.gemini.length, 2);
    await observer.complete('codex', 1, checkedCli(true));
    assert.equal(cliRetry(codex).hidden, true);
    assert.equal(page.ctx.document.activeElement, codex.querySelector('h3'));
    assert.doesNotMatch(codex.textContent, /上次检查|cached version/);
    observer.requests.gemini[1].reject(new Error('fixture network error'));
    await turn();
    assert.equal(cliState(gemini), 'error');
    assert.equal(cliRetry(gemini).hidden, false);
});

test('#696 failed CLI checks show the reason as plain text without extra diagnostics', async t => {
    const message = 'fixture CLI check reason <b>as text</b>';
    const extra = { path: 'fake-private-path', version: 'fake-private-version', raw: { stderr: 'fake-private-stderr' } };
    const cases = [
        ['timeout receipt', '检查超时', observer => observer.complete('codex', 0, {
            ...extra, probe_status: 'timeout', message, last_checked: checkedCli(true, 'cached version'),
        })],
        ['error receipt', '检查失败', observer => observer.complete('codex', 0, {
            ...extra, probe_status: 'error', message,
        })],
        ['HTTP error', '检查失败', observer => observer.complete('codex', 0, { ...extra, detail: message }, 503)],
        ['fetch rejection', '检查失败', async observer => {
            observer.requests.codex[0].reject(Object.assign(new Error(message), extra));
            await turn();
        }],
    ];
    for (const [name, pill, complete] of cases) {
        await t.test(name, async () => {
            const observer = cliObserver();
            const page = await observer.setup();
            openCliPanel(page);
            const card = observer.card(page, 'codex');
            await complete(observer);
            assert.equal(cliPill(card).textContent, pill);
            const detail = card.querySelector('[data-cli-detail]');
            assert.equal(detail.textContent, message);
            assert.equal(detail.hidden, false);
            assert.equal(detail.children.length, 0);
            assert.doesNotMatch(card.textContent, /fake-private/);
            if (name === 'timeout receipt') assert.match(card.textContent, /上次检查.*已登录.*cached version/);
        });
    }
});

test('#696 English status copy handles timeout and a genuine missing CLI', async () => {
    const observer = cliObserver({ language: 'en' });
    const page = await observer.setup();
    const codex = observer.card(page, 'codex');
    const gemini = observer.card(page, 'gemini');
    assert.equal(cliPill(codex).textContent, 'Checking…');
    await observer.complete('gemini', 0, { probe_status: 'checked', installed: false, message: '未找到 Antigravity CLI，请先安装。' });
    await observer.complete('codex', 0, { probe_status: 'timeout', last_checked: null });
    assert.equal(cliPill(gemini).textContent, 'Not installed');
    assert.equal(cliPill(gemini).dataset.tone, 'warning');
    assert.equal(cliPill(codex).textContent, 'Check timed out');
    assert.equal(cliRetry(codex).textContent, 'Retry');
});

test('#696 storage recovery starts no CLI GET and invalidates late results from before recovery', async () => {
    const observer = cliObserver({ recovery: true });
    const page = await observer.setup();
    openCliPanel(page);
    assert.deepEqual(observer.requests, { codex: [], gemini: [] });
    page.el('refreshAll').click();
    await turn();
    assert.deepEqual(observer.requests, { codex: [], gemini: [] });
    observer.recovery(false);
    page.el('refreshAll').click();
    await turn();
    const codex = observer.card(page, 'codex');
    assert.equal(cliState(codex), 'pending');

    await observer.complete('gemini', 0, { probe_status: 'timeout', last_checked: null });
    observer.recovery(true);
    page.el('refreshAll').click();
    await turn();
    assert.equal(cliRetry(observer.card(page, 'gemini')).hidden, true);
    assert.equal(observer.requests.codex.length, 1);
    assert.equal(observer.requests.gemini.length, 1);
    assert.notEqual(cliState(codex), 'pending');
    assert.equal(page.el('pageStatus').textContent, 'Storage recovery');

    observer.recovery(false);
    page.el('refreshAll').click();
    await turn();
    await observer.complete('codex', 1, checkedCli(true, 'new result'));
    await observer.complete('codex', 0, checkedCli(false, 'obsolete result'));
    assert.equal(cliPill(codex).textContent, '已安装 · 已登录');
    assert.doesNotMatch(codex.textContent, /obsolete result/);
    await observer.complete('gemini', 1, checkedCli(true));
});

test('#696 the Photoshop menu reads only the settings GET without a cli payload', async () => {
    const { ctx } = createCanvasContext();
    const requests = [];
    ctx.fetch = async url => {
        requests.push(url);
        return response({ photoshop: { connected: true } });
    };
    ctx.scheduleSmartNodeFloatingMenuPosition = () => {};
    const start = canvasScript.indexOf('async function refreshSmartImageToolbarPhotoshop()');
    const end = canvasScript.indexOf('function mountSmartImageToolbar()', start);
    assert.ok(start >= 0 && end > start, 'the canvas still owns the Photoshop menu check');
    vm.runInContext(`let smartImageToolbarPsRequest, smartImageToolbarPsConnected;\n${canvasScript.slice(start, end)}`, ctx);
    const connected = await vm.runInContext('refreshSmartImageToolbarPhotoshop().then(() => smartImageToolbarPsConnected)', ctx);
    assert.equal(connected, true);
    assert.deepEqual(requests, [settingsUrl]);
});

for (const [status, labels] of [
    ['timeout', { zh: '超时', en: 'Timed out' }],
    ['partial_failed', { zh: '部分完成', en: 'Partially complete' }],
]) {
    for (const [language, label] of Object.entries(labels)) {
        test(`#727 console displays the ${status} status label in ${language}`, async () => {
            const page = await setup({ language, tasks: [{ task_id: 't', status, kind: 'image', project_id: 'p1' }] });
            assert.equal(consoleRow(page, 't').querySelector('.task-console-status').textContent, label);
        });
    }
}

test('#727 failed task filter includes partially completed tasks without changing their status', async () => {
    const tasks = ['failed', 'partial_failed', 'succeeded', 'timeout'].map(status => ({
        task_id: status, status, kind: 'image', project_id: 'p1',
    }));
    const page = await setup({
        fetchFixture(url) {
            if (!url.startsWith('/api/global-tasks?')) return;
            const wanted = new URL(url, 'http://localhost').searchParams.get('status')?.split(',');
            return response({tasks: wanted ? tasks.filter(task => wanted.includes(task.status)) : tasks});
        },
    });
    page.update(page.el('consoleStatusFilter'), 'failed', 'change');
    await turn();
    assert.ok(consoleRow(page, 'failed'));
    assert.equal(consoleRow(page, 'partial_failed')?.querySelector('.task-console-status').textContent, 'Partially complete');
    assert.equal(consoleRow(page, 'succeeded'), null);
    assert.equal(consoleRow(page, 'timeout'), null);
});

for (const { language, fal, media, falChannel, mediaChannel } of [
    { language: 'zh', fal: 'MiniMax-H3-Image（fal 渠道）', media: 'MiniMax-h3-image（media 渠道）', falChannel: 'fal 渠道', mediaChannel: 'media 渠道' },
    { language: 'en', fal: 'MiniMax-H3-Image (fal channel)', media: 'MiniMax-h3-image (media channel)', falChannel: 'fal channel', mediaChannel: 'media channel' },
]) {
    test(`#683 H3 console labels identify both channels in ${language} without changing ordinary model labels`, async () => {
        const page = await setup({ language, tasks: [
            h3ConsoleTask('fal', 'fal', 'known'),
            h3ConsoleTask('media', 'media', 'partial'),
            { task_id: 'queued-media', status: 'queued', kind: 'image', project_id: 'p1', model: 'MiniMax-h3-image:media' },
            { task_id: 'ordinary-h3', kind: 'image', project_id: 'p1', model: 'MiniMax-H3-Image', cost_usd: 0.002 },
            { task_id: 'ordinary-alias', kind: 'image', project_id: 'p1', model: 'other:media' },
        ] });
        const modelFor = id => consoleRow(page, id).querySelector('.task-console-meta').textContent.split(' · ')[2];
        const labelsFor = id => [modelFor(id), ...['summary', 'details p'].map(selector => (
            consoleRow(page, id).querySelector(selector).textContent.split(' · ')[0]
        ))];
        assert.deepEqual([labelsFor('fal'), labelsFor('media')], [
            [fal, falChannel, falChannel], [media, mediaChannel, mediaChannel],
        ]);
        assert.equal(modelFor('queued-media'), media);
        assert.equal(modelFor('ordinary-h3'), 'MiniMax-H3-Image');
        assert.equal(modelFor('ordinary-alias'), 'other:media');
        assert.equal(consoleRow(page, 'queued-media').querySelector('details'), null);
        assert.match(consoleRow(page, 'ordinary-h3').querySelector('.task-console-meta').textContent, / · \$0\.0020$/);
    });
}

test('#683 H3 list and details distinguish estimated USD from recorded cost', async () => {
    const page = await setup({tasks: [
        {...h3ConsoleTask('known', 'fal', 'known', {request_key: 'private-key'}), cost_usd: 0.002},
        h3ConsoleTask('partial', 'media', 'partial', {estimated_cost_usd: 999, input_text_tokens: 999}),
        h3ConsoleTask('unknown', 'media', 'unknown'),
        h3ConsoleTask('invalid', 'fal', 'known', {input_image_tokens: '0'}),
        h3ConsoleTask('zero', 'fal', 'known', {
            estimated_cost_usd: 0, input_text_tokens: 0, input_image_tokens: 0, output_image_tokens: 0,
        }),
        {...h3ConsoleTask('legacy', undefined, 'known'), cost_usd: 0.007},
        {...h3ConsoleTask('other', 'fal', 'known'), kind: 'video'},
    ]});
    const known = consoleRow(page, 'known');
    assert.equal(known.querySelector('details').open, false);
    assert.match(known.querySelector('summary').textContent, /Estimated image cost \(not a bill\): \$0\.1048$/);
    assert.match(known.querySelector('.task-console-meta').textContent, /Recorded cost: \$0\.0020$/);
    assert.match(known.querySelector('details p').textContent, /whole task; not a bill\): \$0\.1048 · .*1\/1.*Input text 8,495.*Input image 15,366.*Output image 16,384/);
    assert.doesNotMatch(known.textContent, /private-key/);
    const partial = consoleRow(page, 'partial');
    assert.match(partial.querySelector('summary').textContent, /Incomplete.*1\/2/);
    assert.match(partial.querySelector('.task-console-meta').textContent, /Recorded cost: —$/);
    assert.match(consoleRow(page, 'unknown').querySelector('details p').textContent, /Unknown.*0\/2/);
    for (const id of ['partial', 'unknown', 'invalid']) {
        const detail = consoleRow(page, id).querySelector('details');
        assert.doesNotMatch(detail.textContent, /\$|999|Observed tokens/);
    }
    assert.match(consoleRow(page, 'invalid').querySelector('summary').textContent, /Unknown/);
    assert.match(consoleRow(page, 'zero').querySelector('summary').textContent, /\$0\.0000$/);
    const legacy = consoleRow(page, 'legacy');
    assert.match(legacy.querySelector('.task-console-meta').textContent, /· \$0\.0070$/);
    assert.equal(legacy.querySelector('details'), null);
    assert.equal(consoleRow(page, 'other').querySelector('details'), null);
});

test('#683 H3 details keep focus and expansion on refresh for the same task and project', async () => {
    const tasks = [h3ConsoleTask('media', 'media', 'partial')];
    const page = await setup({language: 'zh', tasks});
    let detail = consoleRow(page, 'media').querySelector('details');
    assert.match(detail.querySelector('summary').textContent, /出图费用估算（非账单）: 不完整.*1\/2/);
    detail.open = true;
    detail.querySelector('summary').focus();
    tasks[0] = { ...h3ConsoleTask('media', 'media', 'known'), cost_usd: 0.1048467 };
    page.el('consoleRefresh').click();
    await turn();
    detail = consoleRow(page, 'media').querySelector('details');
    assert.equal(detail.open, true);
    assert.equal(page.ctx.document.activeElement, detail.querySelector('summary'));
    assert.match(detail.querySelector('summary').textContent, /出图费用估算（非账单）: US\$0\.1048$/);
    assert.match(consoleRow(page, 'media').querySelector('.task-console-meta').textContent, /已记录成本: US\$0\.1048$/);
    assert.match(detail.querySelector('p').textContent, /整个任务，非账单）: US\$0\.1048 · .*输入文本 8,495.*输入图像 15,366.*输出图像 16,384/);

    tasks[0].project_id = 'p2';
    page.el('consoleRefresh').click();
    await turn();
    assert.equal(consoleRow(page, 'media').querySelector('details').open, false);
    assert.equal(page.ctx.document.activeElement, page.el('consoleRefresh'));
});

test('#610 normalized edits and reverts independently gate the two Save buttons', async () => {
    const page = await setup();
    const { el, update } = page;
    const providerSave = el('saveProviders');
    const preferenceSave = el('savePreferences');
    const name = page.card().querySelector('[data-field="name"]');
    const models = page.card().querySelector('[data-models="image_models"]');
    const secret = page.card().querySelector('[data-field="api_key"]');
    assert.equal(providerSave.disabled, true);
    assert.equal(preferenceSave.disabled, true);
    assert.equal(page.dirty(), false);

    update(name, `  ${provider.name}  `);
    update(models, '  model-a, \n  ');
    update(secret, '  ');
    assert.equal(page.dirty(), false);
    assert.equal(providerSave.disabled, true);
    update(secret, 'fake-draft-key');
    assert.equal(page.dirty(), true);
    assert.equal(providerSave.disabled, false);
    assert.equal(preferenceSave.disabled, true);
    update(secret, '');
    assert.equal(providerSave.disabled, true);

    update(el('themeSelect'), 'light', 'change');
    assert.equal(page.dirty(), true);
    assert.equal(preferenceSave.disabled, false);
    assert.equal(providerSave.disabled, true);
    update(el('upstreamDirect'), false, 'change');
    update(el('themeSelect'), 'dark', 'change');
    assert.equal(preferenceSave.disabled, false);
    update(el('upstreamDirect'), true, 'change');
    assert.equal(preferenceSave.disabled, true);

    update(el('moveExisting'), true, 'change');
    update(el('libraryPath'), ` ${startingPath} `);
    assert.equal(page.dirty(), false);
    update(el('libraryPath'), newPath);
    assert.equal(page.dirty(), true);
    update(el('libraryPath'), startingPath);
    assert.equal(page.dirty(), false);
    assert.equal(page.writes.length, 0);
});

test('#610 an unsaved server theme fallback does not make the applied browser theme dirty', async () => {
    const page = await setup({ savedTheme: null, initialAppliedTheme: 'dark' });
    const select = page.el('themeSelect');
    const save = page.el('savePreferences');
    assert.equal(select.value, 'dark');
    assert.equal(save.disabled, true);
    assert.equal(page.unload(), false);
    assert.equal(await page.closeDecision(), 'close');
    assert.equal(page.dialog().open, false);
    assert.deepEqual(page.writes, []);

    page.update(select, 'light', 'change');
    assert.equal(save.disabled, false);
    assert.equal(page.unload(), true);
    page.applyTheme('light');
    assert.equal(save.disabled, true, 'an applied-theme change can settle the draft');
    assert.equal(page.unload(), false);
    page.applyTheme('dark');
    assert.equal(select.value, 'dark');
    assert.equal(save.disabled, true);
});

test('#610 expanding and searching model pickers is passive, selecting a model is not', async () => {
    const page = await setup();
    const card = page.card();
    card.querySelector('.provider-toggle').click();
    const picker = card.querySelector('[data-model-picker="image_models"]');
    page.update(picker.querySelector('.model-picker-search'), 'MODEL-B');
    assert.equal(Boolean(picker.querySelector('.model-option').hidden), true);
    assert.equal(page.dirty(), false);
    assert.equal(page.el('saveProviders').disabled, true);
    assert.equal(page.unload(), false);

    const second = picker.querySelectorAll('[data-model-choice]')[1];
    page.update(second, true, 'change');
    assert.equal(card.querySelector('[data-models="image_models"]').value, 'model-a\nmodel-b');
    assert.equal(page.dirty(), true);
    assert.equal(page.el('saveProviders').disabled, false);
    page.update(second, false, 'change');
    assert.equal(page.dirty(), false);
    assert.equal(page.el('saveProviders').disabled, true);
});

test('#610 beforeunload and close decisions distinguish untouched, pending, cancelled and discarded edits', async () => {
    const page = await setup();
    const { el, update } = page;
    assert.equal(page.unload(), false);
    assert.equal(await page.closeDecision(), 'close');
    update(el('themeSelect'), 'light', 'change');
    assert.equal(page.unload(), true);
    const cancelled = page.closeDecision();
    const cancelButton = page.dialogButton(false);
    assert.equal(page.ctx.document.activeElement, cancelButton, 'focus defaults to the safe action');
    cancelButton.click();
    assert.equal(await cancelled, 'cancel');
    assert.equal(page.dirty(), true);

    el('savePreferences').click();
    assert.equal(el('savePreferences').disabled, true);
    assert.equal(await page.closeDecision(), 'cancel');
    assert.equal(page.dialog().open, false);
    assert.equal(page.unload(), true);
    await page.respond(0, { detail: 'failed preference write' }, 500);
    assert.equal(page.dirty(), true);
    assert.equal(el('savePreferences').disabled, false);
    assert.equal(page.unload(), true);
    const discarded = page.closeDecision();
    page.dialogButton(true).click();
    assert.equal(await discarded, 'discard');
});

test('#610 standalone Back does not navigate until discard is confirmed', async () => {
    const page = await setup();
    page.update(page.el('themeSelect'), 'light', 'change');
    page.el('backButton').click();
    assert.deepEqual(page.navigation, []);
    assert.equal(page.dialog().open, true);
    page.dismissDialog();
    await turn();
    assert.deepEqual(page.navigation, []);
    assert.equal(page.dirty(), true);
    page.el('backButton').click();
    page.dialogButton(true).click();
    await turn();
    assert.deepEqual(page.navigation, ['/']);
    assert.equal(page.unload(), false, 'the confirmed navigation does not prompt again');
});

test('#610 successful preference receipt records the value sent, not a newer edit', async () => {
    const page = await setup();
    const { el, update } = page;
    update(el('themeSelect'), 'light', 'change');
    el('savePreferences').click();
    await turn();
    assert.deepEqual(page.writes[0].body, { theme: 'light', upstream_direct: true });
    assert.equal(page.writes[0].url, preferencesUrl);
    update(el('themeSelect'), 'dark', 'change');
    await page.respond(0, { preferences: { theme: 'light', upstream_direct: true } });
    assert.equal(page.dirty(), true);
    assert.equal(el('savePreferences').disabled, false);
    el('savePreferences').click();
    await turn();
    assert.deepEqual(page.writes[1].body, { theme: 'dark', upstream_direct: true });
    await page.respond(1, { preferences: { theme: 'dark', upstream_direct: true } });
    assert.equal(page.dirty(), false);
    assert.equal(el('savePreferences').disabled, true);
    assert.equal(page.unload(), false);
});

test('#610 provider failures preserve the draft, and a conflict or missing revision still gates Save', async () => {
    const page = await setup();
    const { el, update } = page;
    const save = el('saveProviders');
    const name = page.card().querySelector('[data-field="name"]');
    update(name, 'Provider draft');
    save.click();
    assert.equal(page.writes[0].url, providersUrl);
    assert.equal(page.writes[0].body.revision, 'rev-1');
    await page.respond(0, { detail: 'failed provider write' }, 500);
    assert.equal(page.dirty(), true);
    assert.equal(save.disabled, false);
    save.click();
    await page.respond(1, { detail: 'stale provider revision' }, 409);
    assert.equal(name.value, 'Provider draft');
    assert.equal(page.dirty(), true);
    assert.equal(save.disabled, true);
    assert.equal(el('reloadProviders').disabled, false);
    save.click();
    assert.equal(page.writes.length, 2);

    const noRevision = await setup();
    noRevision.ctx.guardTest.clearProviderRevision();
    noRevision.update(noRevision.card().querySelector('[data-field="name"]'), 'Unsavable draft');
    assert.equal(noRevision.el('saveProviders').disabled, true);
    assert.equal(noRevision.dirty(), true);
});

test('#610 provider receipt advances the revision and resets only the provider baseline', async () => {
    const page = await setup();
    const save = page.el('saveProviders');
    page.update(page.el('themeSelect'), 'light', 'change');
    page.update(page.card().querySelector('[data-field="name"]'), 'Saved name');
    save.click();
    await page.respond(0, { revision: 'rev-2', providers: [{ ...provider, name: 'Saved name' }] });
    assert.equal(save.disabled, true);
    assert.equal(page.el('savePreferences').disabled, false);
    assert.equal(page.dirty(), true);
    page.update(page.el('themeSelect'), 'dark', 'change');
    assert.equal(page.dirty(), false);
    page.update(page.card().querySelector('[data-field="name"]'), 'New draft');
    save.click();
    assert.equal(page.writes[1].body.revision, 'rev-2');
    await page.respond(1, { revision: 'rev-3', providers: [{ ...provider, name: 'New draft' }] });
});

test('#610 canvas readiness is tied to the parent, exact origin and current request ID', async () => {
    const standalone = await setup();
    assert.equal(await standalone.prepare(), 'ready');
    const page = await setup({ embedded: true });
    let result = 'pending';
    const waiting = page.prepare().then(value => { result = value; });
    const { data, origin } = page.currentPrepare();
    assert.equal(origin, page.ctx.location.origin);
    assert.equal(data.source, 'global-settings');
    page.ready(true, { origin: 'https://elsewhere.example' });
    page.ready(true, { source: {} });
    page.ready(true, { requestId: `${data.requestId}-stale` });
    page.ready('true');
    await turn();
    assert.equal(result, 'pending');
    page.ready(false);
    await waiting;
    assert.equal(result, 'unsaved');
    assert.equal(page.harness.advanceTimers(), 0);

    const timeout = page.prepare();
    assert.notEqual(page.currentPrepare().data.requestId, data.requestId);
    page.ready(true, { requestId: data.requestId });
    assert.equal(page.harness.advanceTimers(), 1);
    assert.equal(await timeout, 'timeout');
});

function draftLibrary(page) {
    page.update(page.el('libraryPath'), `  ${newPath}  `);
    page.update(page.el('moveExisting'), true, 'change');
    page.submitLibrary();
}

test('#610 library cancellation is safe and acceptance precedes canvas preparation and POST', async () => {
    const page = await setup({ embedded: true });
    page.update(page.el('libraryPath'), newPath);
    page.submitLibrary();
    assert.equal(page.dialog().open, false, 'moving a populated library requires the explicit checkbox');
    assert.deepEqual(page.timeline, []);
    draftLibrary(page);
    assert.deepEqual(page.timeline, []);
    const cancelButton = page.dialogButton(false);
    assert.equal(page.ctx.document.activeElement, cancelButton);
    cancelButton.click();
    await turn();
    assert.deepEqual(page.timeline, []);
    assert.equal(page.el('libraryPath').value, `  ${newPath}  `);
    assert.equal(page.dirty(), true);

    page.submitLibrary();
    assert.deepEqual(page.timeline, []);
    page.dialogButton(true).click();
    await turn();
    assert.deepEqual(page.timeline, ['settings-prepare-project-library']);
    page.ready(true);
    await turn();
    assert.deepEqual(page.timeline, ['settings-prepare-project-library', 'POST']);
    assert.equal(page.writes[0].url, libraryUrl);
    assert.deepEqual(page.writes[0].body, { path: newPath, move_existing: true });
    const originalSummary = page.el('librarySummary').textContent;
    await page.respond(0, { detail: 'migration not committed' }, 500);
    assert.equal(page.el('librarySummary').textContent, originalSummary);
    assert.equal(page.el('libraryPath').value, `  ${newPath}  `);
    assert.equal(page.dirty(), true);

    page.submitLibrary();
    page.dialogButton(true).click();
    await turn();
    page.ready(true);
    await turn();
    await page.respond(1, { project_library: { path: newPath, project_count: 3 }, migration: { file_count: 12 } });
    assert.equal(page.dirty(), false);
    assert.equal(page.el('libraryPath').value, newPath);
});

test('#610 canvas refusal and timeout never POST and surface different failures', async () => {
    async function refused(timedOut) {
        const page = await setup({ embedded: true });
        draftLibrary(page);
        page.dialogButton(true).click();
        await turn();
        if (timedOut) page.harness.advanceTimers();
        else page.ready(false);
        await turn();
        assert.deepEqual(page.timeline, ['settings-prepare-project-library']);
        assert.equal(page.el('pageStatus').dataset.kind, 'error');
        assert.equal(page.dirty(), true);
        return page.el('pageStatus').textContent;
    }
    assert.match(await refused(false), /globalSettings\.libraryCanvasUnsaved/);
    assert.match(await refused(true), /globalSettings\.libraryCanvasTimeout/);
});

test('#610 provider removal waits for explicit confirmation and defaults to Cancel', async () => {
    const page = await setup();
    const card = page.card();
    card.querySelector('.provider-toggle').click();
    const remove = card.querySelector('.remove-provider');
    remove.click();
    const cancelButton = page.dialogButton(false);
    assert.equal(page.ctx.document.activeElement, cancelButton);
    cancelButton.click();
    await turn();
    assert.equal(page.card(), card);
    assert.equal(page.dirty(), false);
    remove.click();
    page.dialogButton(true).click();
    await turn();
    assert.equal(page.card(), null);
    assert.equal(page.dirty(), true);
    assert.equal(page.writes.length, 0);
});

test('#615 providers deep link selects the real panel at startup and on a same-origin iframe message', async () => {
    const standalone = await setup({ search:'?panel=providers' });
    assert.equal(standalone.el('providersPanel').hidden, false);
    assert.equal(standalone.el('preferencesPanel').hidden, true);
    const embedded = await setup({embedded:true});
    assert.equal(embedded.el('providersPanel').hidden, true);
    embedded.receive({type:'settings-open-providers'}, 'https://elsewhere.example');
    embedded.receive({type:'settings-open-providers'}, embedded.ctx.location.origin, {});
    assert.equal(embedded.el('providersPanel').hidden, true);
    embedded.receive({type:'settings-open-providers'});
    assert.equal(embedded.el('providersPanel').hidden, false);
    assert.equal(embedded.el('preferencesPanel').hidden, true);
    assert.equal(embedded.writes.length, 0);
});

function canvasSettingsParent(page) {
    const { ctx, harness } = createCanvasContext();
    const modal = harness.element('smartSettingsModal');
    const opener = harness.element('smartSettingsLink', 'button');
    const frame = harness.element('smartSettingsFrame', 'iframe');
    const closeButton = harness.element('smartSettingsClose', 'button');
    const src = '/static/global-settings.html?embedded=1';
    frame.setAttribute('src', src);
    frame.contentWindow = page.ctx;
    frame.contentDocument = page.ctx.document;
    modal.classList.add('open');
    let releases = 0;
    let focusRestores = 0;
    opener.focus = () => { focusRestores++; };
    Object.assign(ctx, {
        smartSettingsModal: modal, smartSettingsLink: opener, smartSettingsFrame: frame, smartSettingsClose: closeButton,
        smartSettingsLastFocus: opener, smartSettingsClosePending: false,
        closeCreateMenu: () => {}, releaseSmartSettingsEscape: () => { releases++; },
    });
    const overlayStart = canvasScript.indexOf('function openSmartSettings(');
    const overlayEnd = canvasScript.indexOf('function positionSmartCanvasShortcuts(', overlayStart);
    const messageStart = canvasScript.lastIndexOf("window.addEventListener('message',", canvasScript.indexOf("'settings-prepare-project-library'"));
    const messageEnd = canvasScript.indexOf('\n});', messageStart) + '\n});'.length;
    vm.runInContext(`${canvasScript.slice(overlayStart, overlayEnd)}\n${canvasScript.slice(messageStart, messageEnd)}\nsetupSmartSettingsOverlay();`, ctx,
        { filename: 'static/js/smart-canvas.js (settings overlay and message handler)' });
    const deliver = (data, origin = ctx.location.origin, source = frame.contentWindow) => {
        for (const receive of harness.windowListeners.get('message')) receive({ data, origin, source });
    };
    page.connectParent(deliver);
    return { modal, src, opener, frame, closeButton, deliver, open: panel => ctx.openSmartSettings(panel),
        releases: () => releases, focusRestores: () => focusRestores };
}

test('#615 canvas opens the providers panel in a cold, loaded or still-loading settings iframe', async () => {
    const page = await setup({embedded:true});
    const parent = canvasSettingsParent(page);
    const posted = [];
    parent.frame.contentWindow.postMessage = (data, origin) => posted.push([data.type, origin]);
    parent.modal.classList.remove('open');
    parent.frame.removeAttribute('src');
    parent.open('providers');
    assert.equal(parent.frame.getAttribute('src'), `${parent.src}&panel=providers`);
    assert.deepEqual(posted, []);

    parent.frame.contentDocument.readyState = 'complete';
    parent.open('providers');
    assert.deepEqual(posted, [['settings-open-providers', page.ctx.location.origin]]);
    assert.equal(parent.frame.getAttribute('src'), `${parent.src}&panel=providers`);
    parent.frame.contentDocument.readyState = 'loading';
    parent.open('providers');
    assert.equal(posted.length, 1);
    parent.frame.dispatchEvent({type:'load'});
    parent.frame.dispatchEvent({type:'load'});
    assert.deepEqual(posted, Array(2).fill(['settings-open-providers', page.ctx.location.origin]));
});

test('#610 parent keeps the overlay, iframe and focus intact until the active frame accepts discard', async () => {
    const page = await setup({ embedded: true });
    const parent = canvasSettingsParent(page);
    page.update(page.el('themeSelect'), 'light', 'change');
    parent.deliver({ type: 'close-settings' }, page.ctx.location.origin, {});
    parent.deliver({ type: 'close-settings' }, 'https://elsewhere.example');
    assert.equal(page.dialog().open, false, 'unrelated messages do not trigger a close decision');

    page.el('backButton').click();
    parent.closeButton.dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} });
    assert.equal(parent.modal.classList.contains('open'), true);
    assert.equal(parent.frame.getAttribute('src'), parent.src);
    assert.equal(parent.releases(), 0);
    assert.equal(parent.focusRestores(), 0);
    page.dialogButton(false).click();
    await turn();
    assert.equal(parent.modal.classList.contains('open'), true);
    assert.equal(parent.frame.getAttribute('src'), parent.src);
    assert.equal(page.el('themeSelect').value, 'light');

    parent.modal.dispatchEvent({ type: 'click', target: parent.modal, stopPropagation() {} });
    assert.equal(parent.modal.classList.contains('open'), true);
    page.dialogButton(true).click();
    await turn();
    assert.equal(parent.modal.classList.contains('open'), false);
    assert.equal(parent.frame.getAttribute('src'), null);
    assert.equal(parent.releases(), 1);
    assert.equal(parent.focusRestores(), 1);
});
