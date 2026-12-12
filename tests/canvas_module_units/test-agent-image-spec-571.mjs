import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createCanvasContext, loadModules, evaluate } from './harness.mjs';

const project = 'project/571';
const actor = 'actor/571';
const hash = 'a'.repeat(64);
const nextHash = 'b'.repeat(64);
const spec = (patch = {}) => ({
    provider: 'wire-route', model: 'wire-model', size: '2880x2880',
    aspect_ratio: null, resolution: '2K', quality: 'high', output_format: 'webp', count: 2,
    ...patch,
});
const row = (patch = {}) => ({
    item_id: 'item-a', node_id: 'asset-a', user_prompt: 'user text', final_prompt: 'final text', ...spec(), ...patch,
});
const gate = (items, stage = 'pay_batch', revision = 1) => ({
    type: 'confirm', confirm_id: `batch-confirm-${revision}`, tool: 'generate.request_batch',
    params: { batch_id: 'batch/571', approval_stage: stage, preflight: {
        preview_revision: revision, snapshot_sha256: revision === 1 ? hash : nextHash, items,
    } },
});

function setup() {
    const { ctx, harness } = createCanvasContext();
    const script = name => evaluate(ctx, readFileSync(new URL(`../../static/js/${name}`, import.meta.url), 'utf8'));
    loadModules(ctx, ['i18n-core.js']);
    script('i18n/smart-canvas.js');
    loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-agent-navigation.js', 'canvas-agent-tui.js']);
    const node = { id: actor, type: 'smart-agent', agentCli: 'pi' };
    ctx.canvasState.nodes.push(node, { id: 'asset-a', title: '第一项', runSettings: {
        size: '4096x4096', resolution: '4k', quality: 'low', outputFormat: 'jpeg', provider_id: 'stale-route',
    } }, { id: 'asset-b', title: '第二项' });
    evaluate(ctx, `canvasId=${JSON.stringify(project)}; canvas={project_id:canvasId}`);
    const state = ctx.getAgentTuiState(actor);
    state.historyLoaded = true;
    state.reconnectStopped = true;
    state.projectId = project;
    const calls = [];
    ctx.AbortController = AbortController;
    ctx.fetch = (url, options) => new Promise(resolve => calls.push({ url, options, resolve }));
    const event = value => ctx.handleAgentEvent(actor, { host: 'pi', ...value });
    return { ctx, harness, state, calls, event, script, html: () => ctx.agentNodeBodyHtml(node) };
}

function findClass(parent, name) {
    if (parent.className === name) return parent;
    for (const child of parent.children) {
        const found = findClass(child, name);
        if (found) return found;
    }
    return null;
}

const populated = /平台：wire-route.*模型：wire-model.*尺寸：2880x2880.*比例：服务商默认.*分辨率：2K.*质量：high.*格式：webp.*生成数量：2/s;
const omitted = /平台：soon-route.*模型：gpt-image-2.*尺寸：2880x2880.*比例：服务商默认.*分辨率：服务商默认.*质量：服务商默认.*格式：服务商默认.*生成数量：服务商默认/s;
const soon = spec({ provider: 'soon-route', model: 'gpt-image-2', resolution: null, quality: null, output_format: null, count: null,
    response_format: 'url', api_key: 'secret-config', headers: { Authorization: 'secret-header' },
});
const leak = /4096x4096|stale-route|secret-(?:config|header)|response_format|Authorization/;

test('trigger and retry use the actual flat preflight in inline and modal confirmations', () => {
    for (const [tool, preflight, expected] of [['generate.trigger', soon, omitted],
        ['generate.retry', spec({ provider: 'wire-route', model: '<wire-model>' }), populated]]) {
        const h = setup();
        h.script('ui-dialog.js');
        h.event({ type: 'confirm', confirm_id: 'one', tool, target_node_ids: ['asset-a'], message: '消耗外部额度',
            params: { preflight: { node_id: 'asset-a', ...preflight }, n: 7, quality: 'never-from-params' } });
        const modal = findClass(h.ctx.document.body, 'ff-dialog-message').textContent;
        const html = h.html();
        if (tool === 'generate.retry') {
            assert.match(html, /模型：&lt;wire-model&gt;/);
            assert.doesNotMatch(html, /<wire-model>/);
            assert.match(modal, /模型：<wire-model>/);
        }
        for (const text of [html, modal]) {
            assert.match(text.replace(/(?:&lt;|<)wire-model(?:&gt;|>)/g, 'wire-model'), expected, tool);
            assert.doesNotMatch(text, leak);
            assert.doesNotMatch(text, /never-from-params|生成数量：7/);
        }
        assert.equal(h.calls.length, 0);
    }
});

test('batch_edit retains per-item association in both surfaces, without adding specs to a prompt-only gate', () => {
    const h = setup();
    h.script('ui-dialog.js');
    h.event({ type: 'confirm', confirm_id: 'batch-edit', tool: 'canvas.batch_edit', message: 'Edit and generate',
        params: { preflight: [{ node_id: 'asset-a', ...spec() }, { node_id: 'asset-b', ...soon }] } });
    const modal = findClass(h.ctx.document.body, 'ff-dialog-message').textContent;
    for (const text of [h.html(), modal]) {
        assert.match(text, /第一项[^\n]*平台：wire-route[^\n]*格式：webp/);
        assert.match(text, /第二项[^\n]*平台：soon-route[^\n]*质量：服务商默认/);
        assert.doesNotMatch(text, leak);
    }
    const promptOnly = setup();
    promptOnly.event({ type: 'confirm', confirm_id: 'prompt-only', tool: 'canvas.batch_edit', message: 'Edit only', params: { node_count: 2 } });
    assert.match(promptOnly.html(), /Edit only/);
    assert.doesNotMatch(promptOnly.html(), /分辨率：|服务商默认/);
});

test('preview and cautious card show per-item actual data; nullable wire count never invents a total or loses the binding', async () => {
    const h = setup();
    h.script('ui-dialog.js');
    const legacy = { item_id: 'item-b', node_id: 'asset-b', aspect_ratio: '16:9', size: '1024x576', count: 1, model: 'old-model' };
    h.event(gate([row(), legacy], 'select'));
    assert.match(h.html(), /<div class="agent-batch-meta">16:9 · 1024x576 · 1 张 · old-model<\/div>/);
    assert.match(h.html(), /2880x2880.*平台：wire-route.*分辨率：2K.*质量：high.*格式：webp/s);
    assert.match(h.html(), /确认所选 3 张/);
    assert.equal(findClass(h.ctx.document.body, 'ff-dialog-message'), null);

    h.event({ type: 'confirm_resolved', confirm_id: 'batch-confirm-1', approved: false, reason: 'replaced' });
    h.event(gate([row(soon)], 'pay_item', 2));
    const html = h.html();
    assert.match(html, /逐项生成确认.*2880x2880.*生成数量：服务商默认.*平台：soon-route.*质量：服务商默认.*格式：服务商默认/s);
    assert.doesNotMatch(html, /NaN|已选 0 张|data-agent-batch-edit|data-agent-batch-remove/);
    assert.doesNotMatch(html, leak);
    const confirmation = h.state.pendingConfirms.get('batch-confirm-2');
    const decision = h.ctx.sendAgentConfirm(actor, project, true, confirmation);
    assert.equal(h.calls.length, 1);
    assert.deepEqual(JSON.parse(h.calls[0].options.body), { confirm_id: 'batch-confirm-2', approved: true,
        snapshot_sha256: nextHash, approved_item_ids: ['item-a'] });
    h.calls[0].resolve({ ok: true, json: async () => ({ ok: true, confirm_id: 'batch-confirm-2', approved: true }) });
    await decision;
});

function openEditor(h, confirmation) {
    const { ctx, harness } = h;
    const form = harness.makeElement('form'), dialog = harness.makeElement('dialog');
    const save = harness.makeElement('button'), close = harness.makeElement('button'), error = harness.makeElement('p');
    const create = ctx.document.createElement;
    form.setAttribute('data-agent-batch-edit-row', 'item-a');
    form.querySelector = selector => selector === 'button[type="submit"]' ? save : null;
    dialog.querySelector = selector => ({ '[data-agent-batch-editor-close]': close, '[data-agent-batch-editor-error]': error })[selector];
    dialog.querySelectorAll = selector => selector === 'form' ? [form] : [];
    ctx.document.createElement = tag => tag === 'dialog' ? dialog : create(tag);
    ctx.FormData = class { constructor(element) { assert.equal(element, form); } get(name) { return form.values[name] ?? null; } };
    ctx.openAgentBatchEditor(actor, project, h.state, confirmation, ctx.agentBatchSnapshot(confirmation));
    return { dialog, submit(fields = {}) {
        form.values = { prompt: 'user text', aspect_ratio: '', count: '2', model: 'wire-model', provider_id: 'wire-route',
            resolution: '', quality: '', outputFormat: '', ...fields };
        form.dispatchEvent({ type: 'submit', preventDefault() {} });
    } };
}

test('editor starts with keep-current choices and saves only changes using the canvas field names', async () => {
    const h = setup();
    const gate1 = gate([row()]);
    h.event(gate1);
    const original = h.state.pendingConfirms.get(gate1.confirm_id);
    let editor = openEditor(h, original);
    for (const [field, values] of [['resolution', ['auto', '1k', '2k', '4k']],
        ['quality', ['auto', 'low', 'medium', 'high']], ['outputFormat', ['png', 'jpeg', 'webp']]]) {
        const options = editor.dialog.innerHTML.match(new RegExp(`<select name="${field}">([^]*?)</select>`))?.[1];
        assert.ok(options, field);
        assert.deepEqual([...options.matchAll(/<option value="([^"]*)"/g)].map(m => m[1]), ['', ...values]);
        assert.doesNotMatch(options, /\bselected\b/);
    }
    assert.match(editor.dialog.innerHTML, populated);
    assert.match(editor.dialog.innerHTML, /任务正文（参考图前缀由预检生成）<textarea name="prompt"[^>]*>user text<\/textarea>[^]*?<button class="agent-tui-confirm-btn" type="submit">保存并重新预检<\/button><\/form>/);
    assert.doesNotMatch(editor.dialog.innerHTML, /name="(?:size|customSize|anglePreset|width|height)"/);
    editor.submit();
    assert.equal(h.calls.length, 0, 'saving with untouched spec choices must not send an edit');
    assert.equal(editor.dialog.open, false);

    editor = openEditor(h, original);
    editor.submit({ resolution: '2k', quality: 'high', outputFormat: 'webp' });
    assert.equal(h.calls.length, 0, 'even reselecting the effective values is not an edit');

    editor = openEditor(h, original);
    editor.submit({ prompt: 'updated text', resolution: '4k', quality: 'medium', outputFormat: 'jpeg' });
    assert.equal(h.calls.length, 1);
    assert.equal(h.calls[0].url, '/api/projects/project%2F571/agent-nodes/actor%2F571/batches/batch%2F571/preview/edit');
    assert.deepEqual(JSON.parse(h.calls[0].options.body), { preview_revision: 1, snapshot_sha256: hash, item_id: 'item-a',
        patch: { prompt: 'updated text', runSettings: { resolution: '4k', quality: 'medium', outputFormat: 'jpeg' } } });
    const next = gate([row({ resolution: '4K', quality: 'medium', output_format: 'jpeg', user_prompt: 'updated text' })], 'pay_batch', 2);
    h.calls[0].resolve({ ok: true, json: async () => ({ batch_id: 'batch/571', status: 'awaiting_confirmation', actionable: true,
        confirm_id: next.confirm_id, preflight: next.params.preflight }) });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(editor.dialog.open, false);
    assert.match(h.html(), /分辨率：4K.*质量：medium.*格式：jpeg/);
    assert.doesNotMatch(h.html(), /data-agent-approval-id="batch-confirm-1"/);
});

test('only eligible native Agent rows offer 8K, and explicit selection only requests re-preflight', () => {
    for (const [model, supported] of [['gemini-nano-banana-3', true], ['gemini-nano-banana-3', false],
        ['runware/google-gemini-nano-banana-3', false]]) {
        const h = setup();
        const g = gate([row({ model, ...(supported && { supports_8k: true }) })]);
        h.event(g);
        const confirmation = h.state.pendingConfirms.get(g.confirm_id);
        let editor = openEditor(h, confirmation);
        if (supported) {
            assert.match(editor.dialog.innerHTML, /<option value="8k">8K<\/option>/);
            assert.match(editor.dialog.innerHTML, /约 2–3 分钟，单张约 20–40 MB/);
        } else assert.doesNotMatch(editor.dialog.innerHTML, /value="8k"|20–40 MB/);
        editor.submit({ model });
        assert.equal(h.calls.length, 0, '8K must not be selected based on capability alone');
        editor = openEditor(h, confirmation);
        editor.submit({ model, resolution: '8k' });
        assert.equal(h.calls.length, supported ? 1 : 0);
        if (supported) {
            assert.match(h.calls[0].url, /\/preview\/edit$/);
            assert.deepEqual(JSON.parse(h.calls[0].options.body).patch, { runSettings: { resolution: '8k' } });
            assert.equal(h.state.pendingConfirms.get(g.confirm_id), confirmation);
        }
    }
});

test('editing only the prompt leaves null and legacy missing settings out of the patch', () => {
    for (const item of [{ item_id: 'item-a', user_prompt: 'user text', count: 1 }, row({ ...soon, model: null, provider: null })]) {
        const h = setup();
        const g = gate([item]);
        h.event(g);
        const editor = openEditor(h, h.state.pendingConfirms.get(g.confirm_id));
        editor.submit({ prompt: 'prompt only', count: item.count == null ? '' : String(item.count), model: '', provider_id: '' });
        assert.equal(h.calls.length, 1);
        assert.deepEqual(JSON.parse(h.calls[0].options.body).patch, { prompt: 'prompt only' });
    }
});
