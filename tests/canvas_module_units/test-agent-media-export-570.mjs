import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {createCanvasContext, loadModules, evaluate, JS_DIR} from './harness.mjs';

const projectId = 'project_570';
const nodeId = 'agent1';
const turnId = 'turn1';
const exportId = '6a0fc9eb4aab4cdaa511153610f8a5de';
const download = `/api/projects/${projectId}/agent/media/exports/${exportId}/download`;
const exported = {kind: 'media_export', export_id: exportId, filename: '交付 <draft> "7".zip', entry_count: 3,
    total_bytes: 1024, download_url: download};
const preview = {source: '组「<项目>」', entry_count: 3, total_bytes: 1024,
    examples: ['一.png', '二&.jpg', '<三>.png', '超出示例上限.png'],
    skipped: [{asset_id: 'asset<1>', reason: 'trashed'}, {asset_id: 'asset2', reason: '缺少 <文件>'}]};
const gate = {type: 'confirm', tool: 'media.export', confirm_id: 'confirm-export-1', message: '将所选素材打包 <说明>',
    params: {group_id: 'group1', export_preview: preview}};
const op = (effects, extra = {}) => ({op_id: 'op1', turn_id: turnId, agent_node_id: nodeId, tool: 'media.export',
    before: [], after: [], touched_node_ids: [], irreversible_effects: effects, undone: false, ...extra});

function setup() {
    const {ctx} = createCanvasContext();
    ctx.render = () => {};
    loadModules(ctx, ['i18n-core.js', 'canvas-node-types.js', 'canvas-core.js', 'canvas-state.js',
        'canvas-agent-activity.js', 'canvas-agent-completion.js', 'canvas-agent-tui.js']);
    evaluate(ctx, readFileSync(path.join(JS_DIR, 'i18n/smart-canvas.js'), 'utf8'));
    evaluate(ctx, `canvasId='${projectId}'; canvas={project_id:'${projectId}'};
        canvasState.nodes = [{id:'${nodeId}',type:'smart-agent',agentCli:'pi'}];`);
    const state = ctx.getAgentTuiState(nodeId);
    state.projectId = projectId;
    state.historyLoaded = true;
    const api = ctx.canvasAgentCompletion;
    api.configure({getProjectId: () => ctx.canvasId});
    ctx.agentCompletionBridge();
    const dialogs = [], requests = [];
    const event = value => ctx.applyAgentEventBody(nodeId, {host: 'pi', ...value});
    const html = () => ctx.agentNodeBodyHtml(ctx.canvasState.nodes[0]);
    const confirmHtml = () => ctx.agentPendingConfirmationHtml(nodeId, state, state.confirm, false);
    return {ctx, state, api, event, html, confirmHtml, dialogs, requests};
}

async function complete(f, operations) {
    f.ctx.fetch = async (url, options) => {
        f.requests.push({url, options});
        return {ok: true, json: async () => ({operations})};
    };
    f.event({type: 'agent_end', turn_id: turnId});
    for (let i = 0; i < 12; i++) await Promise.resolve();
    return f.state.messages.find(m => m.completion).completion;
}

const hasDownload = markup => /<a\b[^>]*\bdownload(?:[\s=>])/.test(markup);

test('#570 pending gate and its approval dialog show the proposed manifest as text, not an archive', async () => {
    const f = setup();
    f.ctx.ffDialog = {askDecision: options => new Promise(resolve => f.dialogs.push({options, resolve}))};
    f.event({...gate, params: {...gate.params, export_preview: {...preview, download_url: download}}});
    const html = f.confirmHtml();
    assert.match(html, /导出媒体/);
    assert.match(html, /批准后才会创建 ZIP/);
    assert.match(html, /组「&lt;项目&gt;」/);
    assert.match(html, /3 项.*1,?024 字节/);
    assert.match(html, /一\.png.*二&amp;\.jpg.*&lt;三&gt;\.png/s);
    assert.match(html, /跳过 2 项/);
    assert.match(html, /asset&lt;1&gt;.*已移入回收站/s);
    assert.match(html, /缺少 &lt;文件&gt;/);
    assert.match(html, /将所选素材打包 &lt;说明&gt;/);
    assert.doesNotMatch(html, /超出示例上限|trashed|<a\b|\/exports\/|<文件>|<三>/);
    const {options, resolve} = f.dialogs[0];
    assert.equal(options.danger, true);
    assert.equal(options.scrollMessage, true);
    assert.match(options.message, /组「<项目>」.*缺少 <文件>.*批准后才会创建 ZIP/s);
    assert.doesNotMatch(options.message, /超出示例上限|\/exports\//);
    resolve(null);
    await Promise.resolve();
    assert.equal(f.state.pendingConfirms.has(gate.confirm_id), true, 'dialog dismissal keeps the card pending');
    assert.equal(f.state.messages.length, 0);
});

test('#570 unindexed legacy media without an asset ID still has a structured skip reason', () => {
    const f = setup();
    f.event({...gate, params: {export_preview: {...preview, skipped: [{asset_id: null, reason: 'unindexed'}]}}});
    assert.match(f.confirmHtml(), /跳过 1 项.*无资源 ID.*没有项目媒体索引/s);
    assert.doesNotMatch(f.confirmHtml(), /<a\b/);
});

test('#570 absent or malformed optional preview uses the descriptive message without guessed totals', () => {
    for (const export_preview of [undefined, {...preview, entry_count: -1}, {...preview, skipped: [null]}]) {
        const f = setup();
        f.event({...gate, params: {...gate.params, export_preview}});
        const html = f.confirmHtml();
        assert.match(html, /导出媒体.*批准后才会创建 ZIP.*将所选素材打包 &lt;说明&gt;/s);
        assert.match(html, /data-agent-confirm-approve/);
        assert.doesNotMatch(html, /项目&gt;|跳过 2 项|字节|<a\b/);
    }
});

test('#570 approval, rejection, and replay still rely on the server and never manufacture an archive', () => {
    for (const [approved, reason] of [[true, undefined], [false, 'rejected'], [false, 'stopped'], [false, 'expired']]) {
        const f = setup();
        const decisions = [];
        f.ctx.AbortController = AbortController;
        f.ctx.WebSocket = {OPEN: 1};
        f.state.socket = {readyState: 1, send: data => decisions.push(JSON.parse(data))};
        f.state._applyingReplay = true;
        f.event({...gate});
        f.state._applyingReplay = false;
        if (!['stopped', 'expired'].includes(reason)) {
            f.ctx.sendAgentConfirm(nodeId, projectId, approved);
            assert.deepEqual(decisions, [{type: 'confirm', confirm_id: gate.confirm_id, approved}]);
        }
        assert.equal(f.state.pendingConfirms.has(gate.confirm_id), true);
        f.event({type: 'confirm_resolved', confirm_id: gate.confirm_id, tool: gate.tool, approved, reason});
        assert.equal(f.state.pendingConfirms.size, 0);
        assert.match(f.state.messages.at(-1).text, /^(已批准|已拒绝|会话已停止|确认已结束) · 导出媒体$/);
        assert.equal(hasDownload(f.html()), false);
    }
});

test('#570 completed export is actionable even with the operation details collapsed', async () => {
    const f = setup();
    const card = await complete(f, [op([exported, 'external <effect>'])]);
    const html = f.html();
    assert.equal(card.phase, 'ready');
    assert.equal(hasDownload(html), true);
    const link = html.match(new RegExp(`<a\\b[^>]*href="${download}"[^>]*>`));
    assert.ok(link && link.index < html.indexOf('data-completion-body hidden'));
    assert.doesNotMatch(link[0], /target|noreferrer|referrerpolicy/);
    assert.match(html, /下载 ZIP(.|\n)*交付 &lt;draft&gt; &quot;7&quot;\.zip|交付 &lt;draft&gt; &quot;7&quot;\.zip(.|\n)*下载 ZIP/);
    assert.match(html, /3 项.*1,?024 字节/);
    assert.match(html, /不可撤回的效果：\[&quot;external &lt;effect&gt;&quot;\]/);
    assert.doesNotMatch(html, /<draft>|<effect>/);
    assert.deepEqual(f.requests.map(r => r.url), [`/api/projects/${projectId}/ops?turn_id=${turnId}&limit=1000`]);
});

test('#570 only the exact path for the current project and effect ID can become a download link', async () => {
    const f = setup();
    const badUrls = [
        `https://evil.invalid${download}`, `https://localhost${download}`, `//evil.invalid${download}`,
        `javascript:alert(1)`, ` ${download}`, `${download}\n`, `${download}?x=1`, `${download}#a`, `${download}/`,
        download.replace(projectId, 'elsewhere'), download.replace(projectId, '%70roject_570'),
        download.replace('/agent/', '//agent/'), download.replace('/agent/', '/./agent/'),
        download.replace('/agent/', '/%2e%2e/agent/'), download.replace('/agent/', '\\agent/'),
        download.replace(exportId, 'abcdef'),
    ];
    const invalid = badUrls.map(download_url => ({...exported, download_url}));
    for (const id of ['a-not-hex', '%36a0f', 'a'.repeat(65), 'f\n', '']) {
        invalid.push({...exported, export_id: id, download_url: download.replace(exportId, id)});
    }
    invalid.push({...exported, entry_count: '3'}, {...exported, total_bytes: -1}, {...exported, filename: ''});
    const card = await complete(f, [op(invalid), op([exported], {op_id: 'foreign', agent_node_id: 'another-agent'})]);
    assert.equal(card.phase, 'ready', 'an invalid export must not hide other recorded operations');
    assert.equal(hasDownload(f.html()), false);
    card.operations = [op([exported])];
    f.ctx.canvasId = 'another_project';
    assert.equal(hasDownload(f.api.html(card, f.state)), false, 'a stale card cannot offer a cross-project link');
});

test('#570 undo uses only ops.undo, explains that the ZIP remains, and keeps its download', async () => {
    const f = setup();
    const card = await complete(f, [op([exported])]);
    let undone = false;
    f.ctx.ffDialog = {ask: async options => { f.dialogs.push(options); return true; }};
    f.ctx.fetch = async (url, options) => {
        f.requests.push({url, options});
        if (url.endsWith('/ops/undo')) {
            undone = true;
            return {ok: true, json: async () => ({status: 'reverted', reverted: ['op1'], already_reverted: [],
                conflicts: [], irreversible_effects: [{op_id: 'op1', effect: exported}, {op_id: 'op1', effect: 'other effect'}], error: null})};
        }
        return {ok: true, json: async () => ({operations: [op([exported], {undone})]})};
    };
    f.ctx.waitForCanvasRefresh = async () => true;
    await f.api.undo(nodeId, f.state, card, 'op1');
    assert.equal(undone, true);
    assert.match(f.dialogs[0].message, /撤销不会删除已导出的 ZIP/);
    assert.match(card.notice, /撤销不会删除已导出的 ZIP/);
    assert.match(card.notice, /other effect/);
    assert.doesNotMatch(card.notice, /download_url/);
    const writes = f.requests.filter(r => r.options?.method);
    assert.deepEqual(writes.map(r => [r.url, r.options.method, JSON.parse(r.options.body)]),
        [[`/api/projects/${projectId}/ops/undo`, 'POST', {op_id: 'op1'}]]);
    assert.equal(hasDownload(f.html()), true);
});
