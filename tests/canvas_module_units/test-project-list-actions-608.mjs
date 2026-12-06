import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { createCanvasContext, JS_DIR, ROOT } from './harness.mjs';

const base = '/api/project-library';
const html = readFileSync(join(ROOT, 'static/project-list.html'), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));
const project = (id, name) => ({ id, name, canvas_id: `${id}-canvas`, updated_at: 1 });
const active = project('active one', '母版设计');
const other = project('other', '保持原名');
const trashed = [project('first', '杏色目录'), project('second', '柚色目录'), project('third', '靛色目录')];
const path = `${base}/${encodeURIComponent(active.id)}`;
const packageName = '归档设计.fly';
const archiveBytes = Uint8Array.from({ length: 100 }, (_, index) => index);
const failureDetail = '测试回执：归档存储不可用';
const revision = 17;
const json = (data, status = 200) => Response.json(data, { status });
const deferred = () => {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return { promise, resolve };
};
const walk = function* (node) {
    for (const child of node.children) {
        yield child;
        yield* walk(child);
    }
};

// The shared canvas harness does not materialize markup. Give card menus and the
// status surfaces a small DOM tree so these tests can operate on rendered controls.
function projectDom(ctx, harness, downloads) {
    const { document } = ctx;
    const index = new Map();
    const voidTags = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);
    function parse(parent, markup) {
        const stack = [parent];
        for (const token of String(markup).matchAll(/<!--[\s\S]*?-->|<![^>]*>|<\/?[\w-]+\b[^>]*>|[^<]+/g)) {
            const value = token[0];
            const top = stack.at(-1);
            if (value.startsWith('<!')) continue;
            const tag = /^<(\/?)([\w-]+)/.exec(value);
            if (!tag) { top.ownText += value; continue; }
            if (tag[1]) {
                const at = stack.findLastIndex(node => node.tagName === tag[2].toUpperCase());
                if (at > 0) stack.length = at;
                continue;
            }
            const el = make(tag[2]);
            for (const [, key, double, single, bare] of value.slice(tag[0].length, -1).matchAll(/([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
                el.setAttribute(key, double ?? single ?? bare ?? '');
            }
            top.append(el);
            if (!voidTags.has(tag[2]) && !value.endsWith('/>')) stack.push(el);
        }
    }
    function make(tag, el = harness.makeElement(tag)) {
        let markup = '';
        let download = '';
        let href = '';
        let meterValue = 0;
        el.ownText = '';
        const set = el.setAttribute;
        const removeAttr = el.removeAttribute;
        Object.defineProperties(el, {
            textContent: {
                get: () => el.ownText + el.children.map(node => node.textContent).join(''),
                set: value => { el.replaceChildren(); el.ownText = String(value ?? ''); },
            },
            innerHTML: {
                get: () => markup,
                set: value => { markup = String(value); el.replaceChildren(); el.ownText = ''; parse(el, markup); },
            },
            href: { get: () => href, set: value => { href = String(value); set('href', href); } },
            download: { get: () => download, set: value => { download = String(value); set('download', download); } },
        });
        if (tag === 'progress') {
            Object.defineProperty(el, 'value', {
                get: () => meterValue,
                set: value => { meterValue = Number(value); set('value', value); },
            });
            el.max = 1;
        }
        el.setAttribute = (key, value) => {
            set(key, value);
            if (key === 'id') { el.id = value; index.set(value, el); }
            if (key === 'class') { el.className = value; el.classList.add(...value.split(/\s+/)); }
            if (['hidden', 'disabled', 'open'].includes(key)) el[key] = true;
            if (['href', 'download', 'value', 'max', 'type'].includes(key)) el[key] = value;
        };
        el.removeAttribute = key => {
            removeAttr(key);
            if (['hidden', 'disabled', 'open'].includes(key)) el[key] = false;
        };
        el.replaceChildren = (...children) => {
            for (const child of el.children) child.parentNode = null;
            el.children = [];
            el.append(...children);
        };
        el.insertAdjacentHTML = (_, value) => parse(el, value);
        el.remove = () => { el.parentNode?.removeChild(el); el.parentNode = null; };
        function matches(simple) {
            if (simple.endsWith(':not(:disabled)')) return !el.disabled && matches(simple.slice(0, -16));
            if (simple.startsWith('.')) return (el.className || '').split(/\s+/).includes(simple.slice(1)) || el.classList.contains(simple.slice(1));
            if (simple.startsWith('#')) return el.id === simple.slice(1);
            const attr = /^(\w*)\[([\w-]+)(?:="([^"]*)")?\]$/.exec(simple);
            if (attr) {
                const [, attrTag, key, value] = attr;
                const current = key === 'data-project-id' ? el.dataset.projectId : el.getAttribute(key);
                return (!attrTag || attrTag.toUpperCase() === el.tagName) && (value === undefined ? current != null : current === value);
            }
            return el.tagName === simple.toUpperCase();
        }
        el.matches = selector => selector.split(',').some(part => {
            const [leaf, ...ancestors] = part.trim().split(/ (?=[.#a-z])/).reverse();
            if (!matches(leaf)) return false;
            let parent = el.parentNode;
            return ancestors.every(ancestor => {
                while (parent && !parent.matches(ancestor)) parent = parent.parentNode;
                if (!parent) return false;
                parent = parent.parentNode;
                return true;
            });
        });
        el.closest = selector => el.matches(selector) ? el : el.parentNode?.closest(selector) ?? null;
        el.querySelectorAll = selector => [...walk(el)].filter(node => node.matches(selector));
        el.querySelector = selector => el.querySelectorAll(selector)[0] ?? null;
        el.focus = () => { document.activeElement = el; };
        el.click = () => {
            if (el.disabled) return;
            let prevented = false;
            el.dispatchEvent({ type: 'click', target: el, preventDefault() { prevented = true; }, stopPropagation() {} });
            if (!prevented && tag === 'a' && el.hasAttribute('download')) downloads.push({ href, filename: download });
        };
        return el;
    }
    const bodyMarkup = /<body>([\s\S]*)<\/body>/.exec(html)[1];
    make('body', document.body).innerHTML = bodyMarkup;
    document.createElement = make;
    document.getElementById = id => index.get(id) ?? document.body.querySelector(`#${id}`);
    document.querySelector = selector => document.body.querySelector(selector);
    document.querySelectorAll = selector => document.body.querySelectorAll(selector);
    document.activeElement = document.body;
    ctx.CSS = { escape: value => value };
    ctx.scrollTo = () => {};
    ctx.innerHeight = 900;
}

async function setup({ trash = trashed, downloadTotal = archiveBytes.length } = {}) {
    const { ctx, harness } = createCanvasContext();
    const downloads = [];
    projectDom(ctx, harness, downloads);
    const el = id => ctx.document.getElementById(id);
    const read = file => vm.runInContext(readFileSync(join(JS_DIR, file), 'utf8'), ctx, { filename: file });
    for (const file of ['i18n-core.js', 'i18n/common.js', 'i18n/studio.js']) read(file);
    ctx.FormData = FormData;
    ctx.Blob = Blob;
    ctx.File = File;
    ctx.Headers = Headers;
    ctx.ReadableStream = ReadableStream;
    ctx.TextDecoder = TextDecoder;
    const objectURLs = new Map();
    ctx.URL = class extends URL {
        static createObjectURL(blob) {
            const url = `blob:unit/${objectURLs.size}`;
            objectURLs.set(url, blob);
            return url;
        }
        static revokeObjectURL() {}
    };
    const dialogs = [];
    ctx.ffDialog = Object.fromEntries(['ask', 'input'].map(kind => [kind, options => {
        const result = deferred();
        dialogs.push({ kind, options, answer: result.resolve });
        return result.promise;
    }]));
    const toasts = [];
    ctx.ffToast = Object.fromEntries(['info', 'success', 'warning', 'error'].map(type => [type, (message, options) => {
        toasts.push({ type, message: String(message), options });
    }]));
    const live = new Map([active, other].map(item => [item.id, { ...item }]));
    const bin = new Map(trash.map(item => [item.id, { ...item }]));
    const requests = [];
    const streamChunks = [];
    let stream;
    const headers = new Headers({ 'Content-Type': 'application/zip', 'Content-Disposition': `attachment; filename*=utf-8''${encodeURIComponent(packageName)}` });
    if (downloadTotal !== null) headers.set('Content-Length', downloadTotal);
    function request(url, method, body, xhr) {
        assert.ok(String(url).startsWith(base), `unexpected URL (all traffic must stay stubbed): ${url}`);
        const result = deferred();
        const entry = { url, method, body, xhr, respond: result.resolve };
        requests.push(entry);
        if (method === 'GET' && url === base) result.resolve(json({ projects: [...live.values()] }));
        if (method === 'GET' && url === `${base}/trash`) result.resolve(json({ projects: [...bin.values()] }));
        if (method === 'GET' && (url === path || url === `${path}/canvas`)) {
            const current = live.get(active.id);
            result.resolve(json({ project: current, canvas: { id: current.canvas_id, title: current.name, revision, nodes: [], history: [] } }));
        }
        if (method === 'GET' && url === `${path}/export` && !xhr) {
            streamChunks.length = 0;
            entry.start = () => {
                const body = new ReadableStream({ start(controller) { stream = controller; } });
                result.resolve(new Response(body, { headers }));
            };
        }
        return result.promise;
    }
    ctx.fetch = (url, options = {}) => request(url, options.method || 'GET', options.body);
    class XHRTarget {
        listeners = new Map();
        addEventListener(type, listener) {
            this.listeners.set(type, [...(this.listeners.get(type) || []), listener]);
        }
        emit(type, fields = {}) {
            const event = { type, target: this, loaded: 0, total: 0, lengthComputable: false, ...fields };
            this[`on${type}`]?.(event);
            for (const listener of this.listeners.get(type) || []) listener.call(this, event);
        }
    }
    ctx.XMLHttpRequest = class extends XHRTarget {
        upload = new XHRTarget();
        readyState = 0;
        status = 0;
        responseType = '';
        open(method, url) { this.method = method; this.url = url; this.readyState = 1; }
        setRequestHeader() {}
        getResponseHeader(name) { return this.headers?.get(name) ?? null; }
        getAllResponseHeaders() { return [...(this.headers || [])].map(([key, value]) => `${key}: ${value}\r\n`).join(''); }
        send(body) {
            request(this.url, this.method, body, this).then(async response => {
                this.headers = response.headers;
                this.status = response.status;
                if (this.responseType === 'blob') this.response = await response.blob();
                else if (this.responseType === 'arraybuffer') this.response = await response.arrayBuffer();
                else if (this.responseType === 'json') this.response = await response.json();
                else this.response = this.responseText = await response.text();
                this.readyState = 4;
                this.emit('readystatechange');
                this.emit('load');
                this.emit('loadend');
            });
        }
    };
    for (const [, src] of html.matchAll(/<script src="\/static\/js\/([^"?]+)[^\"]*"/g)) {
        if (src.startsWith('project-')) read(src);
    }
    await settle();
    assert.equal(el('status').textContent, '', 'initial library loaded');
    const card = id => [...el('projectGrid').children].find(node => node.dataset.projectId === id);
    const visible = node => {
        for (let current = node; current; current = current.parentNode) if (current.hidden) return false;
        return true;
    };
    const visibleText = () => [...walk(ctx.document.body)].filter(visible).map(node => node.ownText.trim()).filter(Boolean).join('\n');
    const control = (root, label) => {
        const element = root.querySelectorAll('button, a').find(node => visible(node) && label.test(
            [node.textContent, node.getAttribute('aria-label'), node.getAttribute('title')].join(' ')));
        assert.ok(element, `missing visible control: ${label}`);
        return element;
    };
    const menuAction = label => {
        const current = card(active.id);
        current.querySelector('.project-more').click();
        control(current, label).click();
    };
    return { el, dialogs, toasts, live, bin, downloads, objectURLs, card, requests, visibleText,
        mutationRequests: () => requests.filter(item => item.method !== 'GET'),
        ask: async (index, answer) => {
            assert.equal(dialogs[index]?.kind, 'ask', `expected confirmation ${index + 1}`);
            dialogs[index].answer(answer);
            await settle();
        },
        startPurge: async () => {
            el('showTrash').click();
            await settle();
            control(el('trashPanel'), /清空|永久删除全部|全部永久删除/).click();
            await settle();
        },
        trashNames: () => el('trashGrid').querySelectorAll('h2').map(node => node.textContent),
        upload: async () => {
            const file = new File([archiveBytes], packageName, { type: 'application/zip' });
            el('importFile').files = [file];
            el('importFile').value = `C:\\fakepath\\${file.name}`;
            el('importFile').dispatchEvent({ type: 'change' });
            await settle();
            const entry = requests.find(item => item.method === 'POST' && item.url === `${base}/import`);
            assert.ok(entry, 'the selected .fly is posted to the existing import endpoint');
            assert.equal(entry.body.get('file').name, file.name);
            return entry;
        },
        location: () => ctx.location.href,
        rename: () => menuAction(/重命名|改名/),
        softDelete: () => menuAction(/移到回收站/),
        download: async () => {
            menuAction(/导出/);
            await settle();
            const entry = requests.find(item => item.url === `${path}/export` && item.method === 'GET');
            assert.ok(entry, 'export must observe the existing response, not fire an unobservable native download');
            return entry;
        },
        percentages: () => {
            const numbers = [...visibleText().matchAll(/(\d+(?:\.\d+)?)\s*[%％]/g)].map(([, value]) => Number(value));
            for (const node of [...walk(ctx.document.body)].filter(visible)) {
                if (node.tagName === 'PROGRESS' && node.hasAttribute('value')) numbers.push(100 * Number(node.value) / Number(node.max));
                const current = node.getAttribute('aria-valuenow');
                if (current !== null) numbers.push(100 * Number(current) / Number(node.getAttribute('aria-valuemax') || 100));
            }
            return [...new Set(numbers)];
        },
        downloadProgress: async (entry, loaded) => {
            if (entry.xhr) {
                entry.xhr.headers = headers;
                entry.xhr.status = 200;
                entry.xhr.readyState = 3;
                entry.xhr.emit('readystatechange');
                entry.xhr.emit('progress', { loaded, total: downloadTotal ?? 0, lengthComputable: downloadTotal !== null });
            } else {
                if (!stream) entry.start();
                const previous = streamChunks.at(-1) ?? 0;
                stream.enqueue(archiveBytes.slice(previous, loaded));
                streamChunks.push(loaded);
            }
            await settle();
        },
        endDownload: async entry => {
            if (entry.xhr) entry.respond(new Response(archiveBytes, { headers }));
            else {
                stream.enqueue(archiveBytes.slice(streamChunks.at(-1)));
                stream.close();
            }
            await settle();
        },
    };
}

function assertFailure(page, action) {
    const toast = page.toasts.find(({ type, message }) => type === 'error' && message.includes(failureDetail));
    assert.ok(toast, 'an error toast preserves the actual server detail');
    assert.match(toast.message.replace(failureDetail, ''), action, 'the operation failure context is localized');
}

// Keep transport pending while asserting the UI: neither selected file size nor
// bytes received so far alone can establish a percentage.
test('upload shows real byte progress and opens the imported project only after success', async () => {
    const page = await setup();
    const before = page.location();
    const upload = await page.upload();
    assert.deepEqual(page.percentages(), []);
    // Multipart upload counts include the envelope, not just the selected file.
    for (const [loaded, percent] of [[50, 25], [120, 60]]) {
        upload.xhr?.upload.emit('progress', { loaded, total: 200, lengthComputable: true });
        await settle();
        assert.deepEqual(page.percentages(), [percent], 'upload uses the browser byte counts');
        assert.equal(page.location(), before);
    }
    upload.respond(json({ project: project('imported', '导入完成') }));
    await settle();
    const params = new URL(page.location(), 'https://example.invalid').searchParams;
    assert.equal(params.get('project'), 'imported');
    assert.equal(params.get('id'), 'imported-canvas');
});

test('unknown-length upload shows activity without a false percentage; failure gives a localized toast', async () => {
    const page = await setup();
    const before = page.location();
    const upload = await page.upload();
    upload.xhr?.upload.emit('progress', { loaded: 25, total: 100, lengthComputable: false });
    await settle();
    assert.match(page.visibleText(), /正在[^\n]*(上传|导入)|(上传|导入)[^\n]*中/);
    assert.deepEqual(page.percentages(), []);
    upload.respond(json({ detail: failureDetail }, 409));
    await settle();
    assertFailure(page, /导入|上传/);
    assert.equal(page.location(), before);
    assert.equal(page.el('importFile').value, '', 'the rejected file can be chosen again');
});

for (const known of [true, false]) {
    test(`export ${known ? 'reports byte progress' : 'shows activity without a made-up percentage'} and downloads the .fly`, async () => {
        const page = await setup({ downloadTotal: known ? archiveBytes.length : null });
        const exportRequest = await page.download();
        for (const loaded of [25, 60]) {
            await page.downloadProgress(exportRequest, loaded);
            if (known) assert.deepEqual(page.percentages(), [loaded], 'download uses received/total bytes');
            else {
                assert.match(page.visibleText(), /正在[^\n]*(下载|导出|打包)|(下载|导出|打包)[^\n]*中/);
                assert.deepEqual(page.percentages(), []);
            }
            assert.deepEqual(page.downloads, [], 'a partial archive is not saved');
        }
        await page.endDownload(exportRequest);
        assert.equal(page.downloads.length, 1);
        assert.match(page.downloads[0].filename, /\.fly$/i);
        assert.deepEqual(new Uint8Array(await page.objectURLs.get(page.downloads[0].href).arrayBuffer()), archiveBytes);
    });
}

test('export failure shows a localized toast with actual failure and saves no archive', async () => {
    const page = await setup();
    const exportRequest = await page.download();
    exportRequest.respond(json({ detail: failureDetail }, 409));
    await settle();
    assertFailure(page, /导出|下载/);
    assert.deepEqual(page.downloads, []);
});

test('card rename sends the canvas title mutation and updates the named card after acknowledgement', async () => {
    const page = await setup();
    const name = '新版项目名';
    page.rename();
    assert.equal(page.dialogs[0]?.kind, 'input', 'rename prompts for a project name');
    assert.equal(page.dialogs[0].options.value, active.name);
    page.dialogs[0].answer(`  ${name}  `);
    await settle();
    const [patch] = page.mutationRequests();
    assert.equal(patch?.method, 'PATCH');
    assert.equal(patch.url, `${path}/canvas`);
    const body = JSON.parse(patch.body);
    assert.equal(body.base_revision, revision);
    assert.deepEqual(body.mutations, [{ op: 'set_canvas_meta', title: name }]);
    assert.equal(Boolean(body.force_empty), false, 'renaming may not clear an existing canvas');
    assert.equal(page.card(active.id).querySelector('h2').textContent, active.name);
    page.live.get(active.id).name = name;
    patch.respond(json({ canvas: { id: active.canvas_id, title: name, revision: revision + 1 }, revision: revision + 1, saved: true, saved_revision: revision + 1 }));
    await settle();
    assert.equal(page.card(active.id).querySelector('h2').textContent, name);
    assert.equal(page.card(other.id).querySelector('h2').textContent, other.name);
    assert.equal(page.mutationRequests().length, 1);
});

test('canceling rename leaves the card unchanged without any mutation', async () => {
    const page = await setup();
    page.rename();
    assert.equal(page.dialogs[0]?.kind, 'input');
    page.dialogs[0].answer(null);
    await settle();
    assert.deepEqual(page.mutationRequests(), []);
    assert.equal(page.card(active.id).querySelector('h2').textContent, active.name);
});

for (const stage of [1, 2]) {
    for (const answer of [false, null, 'true']) {
        test(`purge stops without mutation on confirmation ${stage} returning ${JSON.stringify(answer)}`, async () => {
            const page = await setup();
            await page.startPurge();
            if (stage === 2) await page.ask(0, true);
            assert.deepEqual(page.mutationRequests(), [], 'no mutation while awaiting approval');
            await page.ask(stage - 1, answer);
            assert.equal(page.dialogs.length, stage, 'only literal true advances a confirmation');
            assert.deepEqual(page.mutationRequests(), []);
            assert.deepEqual(page.trashNames(), trashed.map(item => item.name));
        });
    }
}

test('two affirmative confirmations start sequential DELETEs; the first failure stops and names remaining projects', async () => {
    const page = await setup();
    const routes = () => page.mutationRequests().map(({ method, url }) => `${method} ${url}`);
    await page.startPurge();
    assert.deepEqual(routes(), [], 'the first confirmation has not been accepted');
    await page.ask(0, true);
    assert.deepEqual(routes(), [], 'the second confirmation has not been accepted');
    assert.match(page.dialogs[1]?.options.message ?? '', /永久|无法撤销|不可撤销/);
    await page.ask(1, true);
    const first = `DELETE ${base}/trash/${trashed[0].id}`;
    const second = `DELETE ${base}/trash/${trashed[1].id}`;
    assert.deepEqual(routes(), [first], 'only one deletion may be in flight');
    page.bin.delete(trashed[0].id);
    page.mutationRequests()[0].respond(json({ ok: true }));
    await settle();
    assert.deepEqual(routes(), [first, second]);
    page.mutationRequests()[1].respond(json({ detail: failureDetail }, 409));
    await settle();
    assert.deepEqual(routes(), [first, second], 'the unattempted project must not be deleted');
    assert.deepEqual(page.trashNames(), trashed.slice(1).map(item => item.name));
    const report = [...page.toasts.map(({ message }) => message), page.el('status').textContent, page.dialogs[2]?.options.message]
        .find(message => trashed.slice(1).every(({ name }) => message?.includes(name)));
    assert.ok(report, 'the failure report explicitly names both failed and unattempted projects');
    assert.ok(!report.includes(trashed[0].name), 'the completed deletion is not reported as remaining');
});

test('single soft-delete has no confirmation and its toast undo restores the same project', async () => {
    const page = await setup();
    page.softDelete();
    await settle();
    const [deleted] = page.mutationRequests();
    assert.deepEqual([deleted?.method, deleted?.url], ['DELETE', path]);
    assert.deepEqual(page.dialogs, []);
    page.bin.set(active.id, page.live.get(active.id));
    page.live.delete(active.id);
    deleted.respond(json({ project: active }));
    await settle();
    assert.equal(page.card(active.id), undefined);
    const undo = page.toasts.find(item => item.message.includes(active.name))?.options?.action;
    assert.equal(undo?.label, '撤销');
    assert.equal(typeof undo.run, 'function');
    const finished = undo.run();
    await settle();
    const restored = page.mutationRequests()[1];
    assert.deepEqual([restored?.method, restored?.url], ['POST', `${base}/trash/${encodeURIComponent(active.id)}/restore`]);
    page.live.set(active.id, page.bin.get(active.id));
    page.bin.delete(active.id);
    restored.respond(json({ project: active }));
    await finished;
    assert.equal(page.card(active.id).querySelector('h2').textContent, active.name);
    assert.deepEqual(page.dialogs, []);
});
