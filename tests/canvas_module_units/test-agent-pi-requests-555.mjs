import assert from 'node:assert/strict';
import test from 'node:test';
import { loadCanvasExecutors } from './agent-canvas-executors.mjs';

const BASE = 'https://pi-executors.invalid';
const PROJECT = 'project-555';
const AGENT = 'agent &/?中文';
const NODE = 'target-555';
const PEER = 'peer-555';
const GROUP = 'frame &/?中文';
const ASSET = 'asset-555';
const TASK = 'task-555';
const ATTACHMENT = 'a'.repeat(32);
const PROJECT_PATH = `/api/projects/${PROJECT}`;
const ACTOR_QUERY = [['agent_node_id', AGENT]];
const RECT = { x: 0, y: 12, width: 48, height: 64 };

const load = (response) => loadCanvasExecutors({ base: BASE, project: PROJECT, agent: AGENT, ...response });
const cases = [];
function wire(name, label, params, method, path, { query = [], body } = {}) {
    cases.push({ name, label, params: structuredClone(params), method, path, query, body: structuredClone(body) });
}
function post(name, path, params, query = ACTOR_QUERY, label = 'JSON body') {
    wire(name, label, params, 'POST', path, { query, body: params });
}

// Expectations describe the REST wire, not the schema shape: selectors can live in paths/queries,
// and the host actor is carried separately from model-supplied fields.
post('agent.present', '/agent/present', { action: 'get', presentation_id: 'receipt-555' }, ACTOR_QUERY, 'read receipt');
post('agent.present', '/agent/present', {
    action: 'show', kind: 'plan', title: 'Plan', steps: [{ id: 's1', text: 'Draft' }],
}, ACTOR_QUERY, 'plan steps');
post('agent.present', '/agent/present', {
    action: 'show', kind: 'plan', title: 'Preview', plan_id: 'plan-555', generation: 2,
}, ACTOR_QUERY, 'saved plan preview');
post('agent.present', '/agent/present', {
    action: 'show', kind: 'question', title: 'Question', questions: [{
        id: 'q1', text: 'Which?', recommended: 'a', options: [{ id: 'a', text: 'Yes' }, { id: 'b', text: 'No' }],
    }],
}, ACTOR_QUERY, 'questions');
post('agent.present', '/agent/present', { action: 'show', kind: 'diff', title: 'Diff', diff_id: 'diff-555' }, ACTOR_QUERY, 'diff');
post('agent.present', '/agent/present', { action: 'show', kind: 'diff', title: 'Operation', op_id: 'op-555' }, ACTOR_QUERY, 'operation diff');
wire('chat.history', 'target, cursor and actor in query', {
    scope: 'node', node_id: NODE, host: 'pi', limit: 21, before_seq: 16,
}, 'GET', '/chat/history', { query: [
    ['scope', 'node'], ['node_id', NODE], ['host', 'pi'], ['limit', '21'], ['before_seq', '16'], ...ACTOR_QUERY,
] });
wire('chat.search', 'distinct search and actor query values', {
    query: 'draft & 中文+#', scope: 'node', node_id: NODE, host: 'codex', limit: 9,
}, 'GET', '/chat/search', { query: [
    ['query', 'draft & 中文+#'], ['scope', 'node'], ['node_id', NODE], ['host', 'codex'], ['limit', '9'], ...ACTOR_QUERY,
] });
wire('ops.list', 'filters without actor or body', { turn_id: 'turn +&', limit: 8 }, 'GET', '/ops', {
    query: [['turn_id', 'turn +&'], ['limit', '8']],
});
post('ops.undo', '/ops/undo', { op_id: 'op-555' }, [], 'operation selector');
post('ops.undo', '/ops/undo', { turn_id: 'turn-555' }, [], 'turn selector');

wire('canvas.list_nodes', 'repeated fields and filters', {
    group_id: GROUP, created_by: 'user', fields: ['prompt', 'run'],
}, 'GET', '/canvas/nodes', { query: [
    ['group_id', GROUP], ['created_by', 'user'], ['fields', 'prompt'], ['fields', 'run'],
] });
wire('canvas.list_nodes', 'query, type, status, false star and page cursor', {
    query: 'a+b & 中文', type: 'smart-image', status: 'result', starred: false, limit: 6, cursor: 'next/+/=',
}, 'GET', '/canvas/nodes', { query: [
    ['query', 'a+b & 中文'], ['type', 'smart-image'], ['status', 'result'], ['starred', 'false'], ['limit', '6'], ['cursor', 'next/+/='],
] });
wire('models.list', 'read image capabilities without mutations', {}, 'GET', '/agent/models');
wire('prompts.search', 'search library with cursor', {
    query: 'product & 中文', category: 'product', library_id: 'studio', limit: 2, cursor: 'next/+/=',
}, 'GET', '/agent/prompts/search', { query: [
    ['query', 'product & 中文'], ['category', 'product'], ['library_id', 'studio'], ['limit', '2'], ['cursor', 'next/+/='],
] });
wire('prompts.search', 'retrieve a whole prompt by id', { id: 'prompt-567', library_id: 'studio' },
    'GET', '/agent/prompts/search', { query: [['library_id', 'studio'], ['id', 'prompt-567']] });
wire('canvas.get_node', 'selector in path', { node_id: NODE }, 'GET', `/canvas/nodes/${NODE}`);
const newNode = {
    type: 'smart-image', title: 'Draft', x: 0, y: -40, w: 480, h: 320, text: 'Text', prompt: 'Draw',
    group_id: GROUP, runSettings: { model: 'fixture-model', count: 2 },
    refs: [{ source: { node_id: PEER, image_index: 0 }, role: 'detail', enabled: false }],
};
wire('canvas.create_node', 'node envelope and actor in body', newNode, 'POST', '/canvas/nodes', {
    body: { node: newNode, agent_node_id: AGENT },
});
wire('canvas.create_node', 'server owns id and omitted placement', { type: 'smart-prompt' }, 'POST', '/canvas/nodes', {
    body: { node: { type: 'smart-prompt' }, agent_node_id: AGENT },
});
const newNodes = { nodes: [
    { ...newNode, key: 'image', refs: [{ source: { key: 'prompt' } }, ...newNode.refs] },
    { type: 'smart-prompt', key: 'prompt', text: 'Shared prompt' },
] };
wire('canvas.create_node', 'batch keys, nested settings, and references are forwarded unchanged', newNodes,
    'POST', '/canvas/nodes', { body: { ...newNodes, agent_node_id: AGENT } });
const patch = {
    title: '', text: 'New text', prompt: 'New prompt', x: 0, y: -12.5, w: 360, h: 480,
    runSettings: { model: 'fixture-model', provider_id: 'fixture-provider', aspect_ratio: '16:9', count: 2, routingMode: 'manual' },
};
const updatePath = `/canvas/nodes/${NODE}`;
wire('canvas.update_node', 'all declared patch fields survive; target and actor stay outside body',
    { node_id: NODE, ...patch }, 'PATCH', updatePath, { query: ACTOR_QUERY, body: patch });
wire('canvas.update_node', 'sparse geometry patch ignores undeclared and undefined fields', {
    node_id: NODE, x: 0, title: undefined, status: 'hidden-field', type: 'smart-agent',
    agent_node_id: 'spoofed-actor', updates: { prompt: 'legacy wrapper' }, items: [PEER],
}, 'PATCH', updatePath, { query: ACTOR_QUERY, body: { x: 0 } });
post('canvas.update_nodes', '/canvas/update_nodes', {
    updates: [{ node_id: NODE, ...patch }, { node_id: PEER, title: 'Another card' }],
}, ACTOR_QUERY, 'ordered patches');
post('canvas.update_nodes', '/canvas/update_nodes', {
    group_id: GROUP, patch: { title: 'Group item', runSettings: { count: 3 } },
}, ACTOR_QUERY, 'group patch');
post('canvas.duplicate', '/canvas/duplicate', {
    node_ids: [NODE, PEER], dx: 0, dy: -40, replace_refs: { [ASSET]: 'new-asset' },
    prompt_replace: [{ from: '[draft]+', to: '$final' }], with_results: false,
}, ACTOR_QUERY, 'selection and literal replacements');
post('canvas.duplicate', '/canvas/duplicate', { group_id: GROUP, with_results: true }, ACTOR_QUERY, 'group');
post('media.star', '/media/star', { items: [
    { node_id: NODE, asset_id: ASSET, starred: false },
    { node_id: PEER, asset_id: 'another-asset', starred: true },
] }, ACTOR_QUERY, 'asset selector and exact boolean');
post('media.export', '/media/export', { node_ids: [NODE, PEER], name_template: '{index}-{title}.{ext}' },
    ACTOR_QUERY, 'project ZIP with explicitly selected nodes');
post('media.export', '/media/export', { starred: true }, ACTOR_QUERY, 'project starred ZIP');
post('media.export', '/media/export', { group_id: GROUP }, ACTOR_QUERY, 'project group ZIP');
post('media.export', '/media/export', { asset_ids: [ASSET] }, ACTOR_QUERY, 'explicit project assets ZIP');
wire('canvas.delete_node', 'selector in path and actor in query', { node_id: NODE }, 'DELETE', updatePath, { query: ACTOR_QUERY });
wire('canvas.connect', 'selectors renamed inside edge envelope', { from_node: NODE, to_node: PEER, kind: 'input' },
    'POST', '/canvas/edges', { query: ACTOR_QUERY, body: { edge: { from: NODE, to: PEER, kind: 'input' } } });
wire('canvas.connect', 'server owns edge id and default kind', { from_node: NODE, to_node: PEER },
    'POST', '/canvas/edges', { query: ACTOR_QUERY, body: { edge: { from: NODE, to: PEER } } });
wire('canvas.disconnect', 'both selectors in path', { from_node: NODE, to_node: PEER }, 'DELETE', `/canvas/edges/${NODE}/${PEER}`, { query: ACTOR_QUERY });

for (const [name, path, params] of [
    ['canvas.place_media', '/canvas/place_media', { asset_id: ASSET, node_id: NODE, group_id: GROUP, title: 'Reference' }],
    ['canvas.attach_refs', '/canvas/attach_refs', { node_id: NODE, mode: 'replace', refs: [
        { source: { asset_id: ASSET }, role: 'product', enabled: false },
        { source: { node_id: PEER, image_index: 0 }, role: 'detail' },
    ] }],
    ['canvas.set_ref_order', '/canvas/set_ref_order', { node_id: NODE, order: [ASSET], role_overrides: { [ASSET]: 'layout' } }],
]) {
    wire(name, 'host actor added to body, not query', params, 'POST', path, { body: { ...params, agent_node_id: AGENT } });
}
post('canvas.group_create', '/canvas/group_create', {
    title: 'Layout', node_ids: [NODE, PEER], plan_section: 'section', include_user_nodes: false, anchor: { x: 0, y: 35 },
});
post('canvas.group_add', '/canvas/group_add', { group_id: GROUP, node_ids: [NODE, PEER], include_user_nodes: true });
post('canvas.group_remove', '/canvas/group_remove', { group_id: GROUP, node_ids: [NODE, PEER], include_user_nodes: false });
post('canvas.ungroup', '/canvas/ungroup', { group_id: GROUP, include_user_nodes: true, named_member_ids: [NODE] });
post('canvas.group_arrange', '/canvas/group_arrange', { group_id: GROUP, layout: 'grid', sort_by: 'title', gap: 0 });
post('canvas.group_arrange', '/canvas/group_arrange', { group_id: GROUP, layout: 'grid', columns: 4, gap: 0 }, ACTOR_QUERY, 'explicit columns');
post('canvas.arrange_groups', '/canvas/arrange_groups', { group_ids: [GROUP, 'frame-2'], direction: 'column', gap: 24 });
post('canvas.align', '/canvas/align', { node_ids: [NODE, PEER], edge: 'left', include_user_nodes: false });
post('canvas.distribute', '/canvas/distribute', { node_ids: [NODE, PEER], axis: 'x', gap: 0, include_user_nodes: false });
wire('canvas.search_projects', 'cross-project route with q alias', { query: 'draft & 中文+#', limit: 11 }, 'GET', '/api/search/projects', {
    query: [['q', 'draft & 中文+#'], ['limit', '11']],
});
post('canvas.view', '/canvas/view', { scope: 'selection', node_ids: [NODE], max_px: 640 }, []);
post('canvas.view_media', '/canvas/view_media', { node_id: NODE, max_px: 768, frames: 8 }, []);
post('canvas.edit_crop', '/canvas/edit_crop', { node_id: NODE, rect: RECT });
post('canvas.batch_prompt_edit', '/canvas/batch_prompt_edit', { apply: false, edits: [
    { node_id: NODE, find: 'blue', replace: '' }, { node_id: PEER, append: ' in watercolor' }, { node_id: 'third', prompt: 'Sky' },
] }, ACTOR_QUERY, 'preview');
post('canvas.batch_prompt_edit', '/canvas/batch_prompt_edit', { apply: true, diff_id: 'diff-555' }, ACTOR_QUERY, 'apply');
post('canvas.batch_edit', '/canvas/batch_edit', { node_ids: [NODE, PEER], prompt: 'Batch prompt' });
post('canvas.edit_rotate', '/canvas/edit_rotate', { node_id: NODE, angle: 90 });
post('canvas.edit_flip', '/canvas/edit_flip', { node_id: NODE, direction: 'vertical' });
post('canvas.edit_outpaint', '/canvas/edit_outpaint', {
    node_id: NODE, outpaint_size: { width: 800, height: 600 }, offset: { x: 0, y: 100 }, fill: true,
});
post('canvas.edit_erase', '/canvas/edit_erase', { node_id: NODE, rect: RECT, prompt: 'Remove spot' });
post('canvas.edit_svg', '/canvas/edit_svg', { node_id: NODE, provider_id: 'provider-555' });
post('canvas.edit_upscale', '/canvas/edit_upscale', { node_id: NODE, provider_id: 'provider-555', target: '8k' });
post('canvas.edit_matting', '/canvas/edit_matting', {
    node_id: NODE, objects: ['狐狸', '树'], placement: 'original', provider_id: 'provider-555',
});

post('generate.trigger', '/generate/trigger', { node_id: NODE });
post('generate.retry', '/generate/retry', { task_id: TASK, model: 'fixture-model', use_snapshot: false }, ACTOR_QUERY, 'retry by task');
post('generate.retry', '/generate/retry', { node_id: NODE }, ACTOR_QUERY, 'retry by node');
post('video.preflight', '/video/preflight', {
    node_id: NODE, first_frame_asset_id: ASSET, provider_id: 'provider-random572', model: 'openrouter/google/veo-3.1',
}, ACTOR_QUERY, 'approved-plan inputs');
post('video.generate', '/video/generate', { preflight_id: 'a'.repeat(32) }, ACTOR_QUERY, 'original plan selector');
post('video.status', '/video/status', { task_id: TASK, recover: true }, ACTOR_QUERY, 'explicit original receipt lookup');
post('video.cancel', '/video/cancel', { task_id: TASK }, ACTOR_QUERY, 'local stop');
post('generate.preflight', '/generate/preflight', { group_id: GROUP }, ACTOR_QUERY, 'group scope');
post('generate.preflight', '/generate/preflight', { node_ids: [NODE, PEER] }, ACTOR_QUERY, 'node scope');
post('generate.request_batch', '/generate/request_batch', { preflight_id: 'preflight-555', fallback_models: ['fixture-model'], max_retries: 0 });
post('generate.batch_status', '/generate/batch_status', { batch_id: 'batch-555', wait_seconds: 0.5 });
post('generate.stop_batch', '/generate/stop_batch', { batch_id: 'batch-555' });
wire('generate.status', 'task selector in path', { task_id: TASK }, 'GET', `/generate/tasks/${TASK}`);
for (const [label, params, timeout] of [
    ['rounded timeout query alias', { task_id: TASK, timeout_seconds: 12.7 }, '13'],
    ['default timeout', { task_id: TASK }, '120'],
    ['minimum timeout', { task_id: TASK, timeout_seconds: 0 }, '1'],
    ['maximum timeout', { task_id: TASK, timeout_seconds: 900 }, '600'],
]) {
    wire('generate.wait', label, params, 'GET', `/generate/tasks/${TASK}/wait`, { query: [['timeout', timeout]] });
}

post('plan.import_excel', '/plan/import_excel', { attachment_id: ATTACHMENT, sheet: 'Sheet 1' });
post('plan.edit_preview', '/plan/edit_preview', { plan_id: 'plan-555', generation: 2, ops: [
    { task_id: 'one', select: false }, { task_id: 'two', rename: 'Renamed' },
    { task_id: 'three', merge_into: 'two' }, { task_id: 'four', set_section: 'New section' },
] });
post('plan.read_preview', '/plan/read_preview', { plan_id: 'plan-555', generation: 2, task_id: 'one', offset: 0 });
post('plan.apply', '/plan/apply', { plan_id: 'plan-555', generation: 2, task_ids: ['one', 'two'], layout: 'by_section' });
post('media.upload', '/media/upload', { attachment_id: ATTACHMENT }, ACTOR_QUERY, 'attachment source');
post('media.upload', '/media/upload', { file_path: 'D:/fixture/example.png' }, ACTOR_QUERY, 'local path source');
wire('media.list', 'no arguments', {}, 'GET', '/media/list');
wire('media.delete', 'asset selector in path', { asset_id: ASSET }, 'DELETE', `/media/${ASSET}`, { query: ACTOR_QUERY });
post('viewport.focus', '/viewport/focus', { node_id: NODE }, []);
post('viewport.zoom', '/viewport/zoom', { level: 1.25 }, []);
wire('viewport.state', 'no arguments', {}, 'GET', '/viewport/state');

function assertWireRequest(calls, { method, path, query = [], body }) {
    assert.equal(calls.length, 1, 'one REST request per invocation');
    const [{ url, options }] = calls;
    assert.equal(url.origin, BASE);
    assert.equal(url.pathname, path.startsWith('/api/') ? path : `${PROJECT_PATH}${path}`);
    assert.equal(url.hash, '');
    const queryByKey = (a, b) => a[0].localeCompare(b[0]);
    assert.deepEqual([...url.searchParams].sort(queryByKey), [...query].sort(queryByKey));
    assert.equal(options.method, method);
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.equal(options.headers['X-Agent-Project'], PROJECT);
    if (body === undefined) {
        assert.ok(!Object.hasOwn(options, 'body'), 'bodyless request must not send JSON');
    } else {
        assert.deepEqual(JSON.parse(options.body), body);
    }
}

test('#555 every registered REST executor and declared top-level argument has a wire fixture', () => {
    const { tools } = load();
    assert.deepEqual([...new Set(cases.map(({ name }) => name))].sort(), [...tools.keys()].sort());
    for (const [name, tool] of tools) {
        const covered = new Set(cases.filter(row => row.name === name)
            .flatMap(({ params }) => Object.keys(params).filter(key => params[key] !== undefined)));
        assert.deepEqual(Object.keys(tool.parameters.properties).filter(key => !covered.has(key)), [], `${name}: missing fixtures`);
    }
});

for (const { name, label, params, ...expected } of cases) {
    test(`#555 ${name}: ${label}`, async () => {
        const runner = load();
        await runner.execute(name, params);
        assertWireRequest(runner.calls, expected);
    });
}

for (const [label, params] of [
    ['only node_id', { node_id: NODE }],
    ['only undefined fields', { node_id: NODE, x: undefined, text: undefined, runSettings: undefined }],
    ['only undeclared fields', { node_id: NODE, status: 'hidden', updates: { prompt: 'legacy' }, agent_node_id: 'spoofed' }],
]) {
    test(`#555 canvas.update_node rejects an empty patch (${label}) without a request`, async () => {
        const runner = load();
        await assert.rejects(runner.execute('canvas.update_node', params), /canvas\.update_node.*at least one update field/i);
        assert.equal(runner.calls.length, 0);
    });
}

test('#555 canvas.update_node preserves the server confirmation receipt', async () => {
    const payload = { code: 'CONFIRM_PENDING', status: 'awaiting_confirmation', confirm_id: 'confirm-555' };
    const runner = load({ payload });
    const body = { title: 'Require confirmation' };
    const result = await runner.execute('canvas.update_node', { node_id: NODE, ...body });
    assertWireRequest(runner.calls, { method: 'PATCH', path: updatePath, query: ACTOR_QUERY, body });
    assert.deepEqual(JSON.parse(result.content[0].text), payload);
});

test('#555 canvas.update_node leaves nested runSettings validation to the server', async () => {
    const body = { runSettings: { count: 2, unsupported: 'server must reject' } };
    const runner = load({ ok: false, payload: { detail: { code: 'INVALID_ARGUMENT', message: 'Invalid runSettings' } } });
    await assert.rejects(runner.execute('canvas.update_node', { node_id: NODE, ...body }), /\[INVALID_ARGUMENT\] Invalid runSettings/);
    assertWireRequest(runner.calls, { method: 'PATCH', path: updatePath, query: ACTOR_QUERY, body });
});
