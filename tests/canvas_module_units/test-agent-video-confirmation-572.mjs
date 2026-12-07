import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { createCanvasContext, evaluate, JS_DIR, loadModules } from './harness.mjs';

const projectId = 'project/572';
const nodeId = 'agent/572';
const base = '/api/projects/project%2F572/agent-nodes/agent%2F572';
const video = { provider_name: 'soon', model: 'openrouter/google/veo-3.1', prompt: '广角 <夜间>\n固定机位 $&',
    duration: 8, resolution: '1080p', aspect_ratio: '16:9', generate_audio: false, references: [], count: 1, possible_charge: true };
const generateGate = spec => ({ type: 'confirm', confirm_id: 'video-confirm-generate', tool: 'video.generate',
    params: { video: spec }, message: '后端视频明细 <备用>' });
const resetGate = { type: 'confirm', confirm_id: 'video-confirm-reset', tool: 'video.quota.reset',
    params: { video_quota: { used: 50, limit: 50 } }, message: '视频额度 50/50；仅重置视频额度，不批准视频。' };

function setup() {
    const { ctx } = createCanvasContext();
    const script = name => evaluate(ctx, readFileSync(path.join(JS_DIR, name), 'utf8'));
    loadModules(ctx, ['i18n-core.js']);
    script('i18n/smart-canvas.js');
    loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-agent-tui.js']);
    script('ui-dialog.js');
    const node = { id: nodeId, type: 'smart-agent', agentCli: 'pi' };
    ctx.canvasState.nodes.push(node);
    evaluate(ctx, `canvasId=${JSON.stringify(projectId)}; canvas={project_id:canvasId}`);
    const state = ctx.getAgentTuiState(nodeId);
    Object.assign(state, { projectId, historyLoaded: true, reconnectStopped: true });
    const sockets = [], requests = [];
    let now = 100;
    ctx.performance = { now: () => now };
    ctx.AbortController = AbortController;
    ctx.WebSocket = { OPEN: 1 };
    state.socket = { readyState: 1, send: value => sockets.push(JSON.parse(value)) };
    ctx.fetch = (url, options) => new Promise(resolve => requests.push({ url, options,
        answer: (data, status = 200) => resolve({ ok: status === 200, status, json: async () => data }) }));
    const event = value => ctx.handleAgentEvent(nodeId, { host: 'pi', ...value });
    const resolve = (gate, approved, extra = {}) => event({ type: 'confirm_resolved', confirm_id: gate.confirm_id,
        tool: gate.tool, approved, ...extra });
    return { ctx, state, event, resolve, sockets, requests, advance: ms => { now += ms; },
        html: () => ctx.agentNodeBodyHtml(node), dialog: () => ctx.document.body.children.at(-1) };
}

function findClass(root, name) {
    if (root.className?.split(' ').includes(name)) return root;
    for (const child of root.children) {
        const found = findClass(child, name);
        if (found) return found;
    }
    return null;
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const token = 'browser-only-approval-token';

function assertScoped(request, url, method) {
    assert.equal(request?.url, url);
    const { options } = request;
    assert.equal(options.method, method);
    for (const key of ['mode', 'credentials', 'referrerPolicy']) assert.equal(options[key], 'same-origin');
    assert.equal(options.redirect, 'error');
    assert.equal(options.headers['X-Agent-Project'], projectId);
    if (method === 'GET') {
        assert.equal(options.body, undefined);
        assert.equal(options.cache, 'no-store');
    } else {
        assert.equal(options.headers['Content-Type'], 'application/json');
    }
}

async function acceptDecision(f, gate, approved) {
    const lookup = f.requests.at(-1);
    assertScoped(lookup, `${base}/confirm/${gate.confirm_id}/token`, 'GET');
    lookup.answer({ decision_token: token });
    await flush();
    const decision = f.requests.at(-1);
    assertScoped(decision, `${base}/confirm`, 'POST');
    assert.deepEqual(JSON.parse(decision.options.body), { confirm_id: gate.confirm_id, approved, decision_token: token });
    assert.equal(f.state.pendingConfirms.get(gate.confirm_id).decision_token, undefined);
    assert.doesNotMatch(f.html(), new RegExp(token));
    assert.deepEqual(f.sockets, []);
    decision.answer({ ok: true, confirm_id: gate.confirm_id, approved });
    await flush();
    assert.equal(f.state.pendingConfirms.has(gate.confirm_id), true, 'a matching HTTP receipt is not terminal');
    assert.match(f.html(), /已提交，等待会话确认结果/);
    const replay = f.requests.at(-1);
    assert.ok(replay.url.startsWith(`${base}/events?`));
    assert.equal(replay.options?.method ?? 'GET', 'GET');
    replay.answer({ events: [] });
    await flush();
}

for (const autonomy of ['cautious', 'standard', 'autonomous']) {
    test(`#572 ${autonomy}: effective video spec is visible inline and in a guarded modal`, async () => {
        const f = setup();
        f.state.autonomy = autonomy;
        const firstFrame = autonomy !== 'cautious';
        const priorPossibleCharge = autonomy === 'autonomous';
        const gate = generateGate({ ...video, duration: firstFrame ? '8' : 8, generate_audio: firstFrame, api_key: 'private-config',
            prior_possible_charge: priorPossibleCharge,
            references: firstFrame ? [{ role: 'first_frame', name: '片头 <参考>.png', url: 'https://private.invalid/asset' }] : [] });
        f.event(gate);
        const html = f.html();
        const message = findClass(f.dialog(), 'ff-dialog-message');
        for (const copy of [html, message.textContent]) {
            assert.match(copy, /生成视频.*视频平台：soon.*视频模型：openrouter\/google\/veo-3\.1.*时长（秒）：8.*视频分辨率：1080p.*画面比例：16:9/s);
            assert.match(copy, firstFrame ? /输出音频：开启.*参考首帧：片头/s : /输出音频：关闭.*参考素材：无/s);
            assert.match(copy, /生成 1 条视频，可能产生服务商费用/);
            assert.equal(copy.includes('前一笔可能已扣费。本次确认会提交一笔独立的新任务。'), priorPossibleCharge);
            assert.doesNotMatch(copy, /private-config|private\.invalid|后端视频明细/);
        }
        assert.match(html, /agent-tui-confirm-plan/);
        assert.match(html, /提示词：广角 &lt;夜间&gt;\n固定机位 \$&amp;/);
        assert.match(message.textContent, /提示词：广角 <夜间>\n固定机位 \$&/);
        if (firstFrame) {
            assert.match(html, /片头 &lt;参考&gt;\.png/);
            assert.match(message.textContent, /片头 <参考>\.png/);
        }
        assert.doesNotMatch(html, /<夜间>|<参考>|<img\b/);
        assert.equal(message.style.overflowY, 'auto');
        findClass(f.dialog(), 'ff-dialog-btn-danger').click();
        f.ctx.ffDialog.close();
        await flush();
        assert.equal(f.state.pendingConfirms.has(gate.confirm_id), true, 'an early click or dialog dismissal cannot decide');
        assert.deepEqual([f.requests, f.sockets], [[], []]);
    });
}

test('#572 missing or unsupported structured details use escaped backend message without guessing', () => {
    for (const spec of [undefined, { ...video, generate_audio: undefined }, { ...video,
        references: [{ role: 'last_frame', name: '错误参考.png' }] }]) {
        const f = setup();
        f.event(generateGate(spec));
        const html = f.html();
        assert.match(html, /生成视频.*后端视频明细 &lt;备用&gt;/s);
        assert.doesNotMatch(html, /输出音频|<备用>|错误参考/);
        assert.match(findClass(f.dialog(), 'ff-dialog-message').textContent, /后端视频明细 <备用>/);
    }
});

test('#572 reset is a separate quota-only decision, including on replay', async () => {
    const f = setup();
    f.state.autonomy = 'autonomous';
    f.state._applyingReplay = true;
    f.event(resetGate);
    f.state._applyingReplay = false;
    assert.equal(findClass(f.ctx.document.body, 'ff-dialog-message'), null);
    const html = f.html();
    assert.match(html, /重置视频额度.*已用完本会话的视频生成额度（50\/50 条）.*只重置视频额度，不影响图片额度，也不会批准或启动任何视频。之后每条视频仍需逐次批准。/s);
    assert.match(html, /data-agent-confirm-approve="video-confirm-reset"/);
    assert.doesNotMatch(html, /video-confirm-generate|服务商费用|输出音频/);
    assert.deepEqual([f.requests, f.sockets], [[], []]);
    const generate = generateGate(video);
    f.event(generate);
    f.ctx.ffDialog.close();
    f.ctx.sendAgentConfirm(nodeId, projectId, true, f.state.pendingConfirms.get(resetGate.confirm_id));
    await acceptDecision(f, resetGate, true);
    f.resolve(resetGate, true);
    assert.deepEqual([...f.state.pendingConfirms.keys()], [generate.confirm_id]);
    assert.match(f.state.messages.at(-1).text, /已批准 · 重置视频额度/);
    assert.equal(f.requests.filter(request => request.options?.method === 'POST').length, 1);
});

test('#572 a deliberate modal approval uses one scoped HTTP decision while WS is connected', async () => {
    const f = setup();
    const gate = generateGate(video);
    f.event(gate);
    assert.deepEqual([f.requests, f.sockets], [[], []], 'pending card display does not fetch credentials');
    f.advance(401);
    findClass(f.dialog(), 'ff-dialog-btn-danger').click();
    await flush();
    f.ctx.sendAgentConfirm(nodeId, projectId, true);
    assert.equal(f.requests.length, 1, 'decision already in flight');
    await acceptDecision(f, gate, true);
    f.resolve(gate, true);
    f.event(gate);
    assert.equal(f.state.pendingConfirms.size, 0, 'a resolved gate cannot be reopened by replay');
    assert.match(f.state.messages.at(-1).text, /已批准 · 生成视频/);
    assert.equal(f.requests.length, 3);
});

test('#572 a deliberate rejection is scoped too and an invalid receipt cannot settle it', async () => {
    const f = setup();
    const gate = generateGate(video);
    f.event(gate);
    findClass(f.dialog(), 'ff-dialog-btn').click();
    await flush();
    assertScoped(f.requests[0], `${base}/confirm/${gate.confirm_id}/token`, 'GET');
    f.requests[0].answer({ decision_token: token });
    await flush();
    const decision = f.requests[1];
    assertScoped(decision, `${base}/confirm`, 'POST');
    assert.deepEqual(JSON.parse(decision.options.body), { confirm_id: gate.confirm_id, approved: false, decision_token: token });
    decision.answer({ ok: true, confirm_id: gate.confirm_id, approved: true });
    await flush();
    assert.equal(f.state.pendingConfirms.has(gate.confirm_id), true);
    assert.match(f.html(), /尚未核验确认结果/);
    assert.equal(f.requests.length, 3);
    assert.ok(f.requests[2].url.startsWith(`${base}/events?`));
    assert.deepEqual(f.sockets, []);
    f.requests[2].answer({ events: [] });
    await flush();
    f.resolve(gate, false, { reason: 'rejected' });
    assert.equal(f.state.pendingConfirms.size, 0);
    assert.match(f.state.messages.at(-1).text, /已拒绝 · 生成视频/);
});

test('#572 denial or missing token fails closed, without POST or socket fallback', async () => {
    for (const [payload, status, warning] of [[{ detail: { message: 'forbidden' } }, 403, /无权提交此确认/],
        [{}, 200, /尚未核验确认结果/]]) {
        const f = setup();
        const gate = generateGate(video);
        f.event(gate);
        findClass(f.dialog(), 'ff-dialog-btn').click();
        await flush();
        assertScoped(f.requests[0], `${base}/confirm/${gate.confirm_id}/token`, 'GET');
        f.requests[0].answer(payload, status);
        await flush();
        assert.equal(f.requests.length, 2);
        assert.ok(f.requests[1].url.startsWith(`${base}/events?`));
        assert.deepEqual(f.sockets, []);
        assert.match(f.html(), warning);
        assert.equal(f.state.pendingConfirms.has(gate.confirm_id), true);
        f.requests[1].answer({ events: [] });
        await flush();
    }
});

test('#572 expiration during token lookup closes the gate without sending a decision', async () => {
    const f = setup();
    const gate = { ...generateGate(video), expires_at_ms: Date.now() + 60_000 };
    f.event(gate);
    assert.match(f.html(), /data-agent-approval-countdown="video-confirm-generate"/);
    f.advance(401);
    findClass(f.dialog(), 'ff-dialog-btn-danger').click();
    await flush();
    assertScoped(f.requests[0], `${base}/confirm/${gate.confirm_id}/token`, 'GET');
    f.resolve(gate, false, { expiry_reason: 'timeout' });
    f.requests[0].answer({ decision_token: token });
    await flush();
    assert.equal(f.state.pendingConfirms.size, 0);
    assert.match(f.state.messages.at(-1).text, /已过期，未执行 · 生成视频/);
    assert.equal(f.requests.length, 1);
    assert.deepEqual(f.sockets, []);
});

test('#572 ordinary confirmation preserves its existing connected-socket decision flow', () => {
    const f = setup();
    const gate = { type: 'confirm', confirm_id: 'confirm-crop', tool: 'canvas.edit_crop', message: '普通确认' };
    f.event(gate);
    assert.match(f.html(), /裁切素材.*普通确认/s);
    f.ctx.sendAgentConfirm(nodeId, projectId, false);
    assert.deepEqual(f.sockets, [{ type: 'confirm', confirm_id: gate.confirm_id, approved: false }]);
    assert.deepEqual(f.requests, []);
    f.event({ type: 'confirm_resolved', confirm_id: gate.confirm_id, tool: gate.tool, approved: false, reason: 'rejected' });
    assert.equal(f.state.pendingConfirms.size, 0);
});
