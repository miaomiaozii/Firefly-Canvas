"""A paid image occurrence survives the other registered writer's terminal write (#738)."""
import asyncio
import base64
from concurrent.futures import Future
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient
from PIL import Image, ImageColor
import pytest

from tests.image_test_support import rgba_png


AGENT, BROWSER, NEXT = 'agent prompt', 'browser prompt', 'standalone prompt'
PROVIDER, MODEL = 'fixture-writer-738', 'fixture-square-738'
TERMINAL = {'succeeded', 'failed', 'partial_failed', 'timeout', 'cancelled', 'download_failed'}


class ProviderGate:
    def __init__(self):
        self.entered = Future()
        self.released = False

    async def wait(self):
        event = asyncio.Event()
        self.entered.set_result((asyncio.get_running_loop(), event))
        if not self.released:
            await event.wait()

    def release(self):
        self.released = True
        if self.entered.done():
            loop, event = self.entered.result()
            loop.call_soon_threadsafe(event.set)


def _writer_json_738(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def _writer_pending_738(node):
    return {task['taskId'] for task in node.get('pendingTasks', [])}


def _ids(items):
    return [item['output_id'] for item in items]


def _writer_history_738(rows, task_id):
    record, = [row for row in rows if row.get('task_id') == task_id]
    return record


class ImageWriters:
    def __init__(self, client, store, pid):
        self.client, self.store, self.pid = client, store, pid
        self.endpoint = f'/api/project-library/{pid}'
        self.agent_url = f'/api/projects/{pid}/generate'
        self.browser_url = f'{self.endpoint}/image-generation-tasks'
        self.agent_headers = {'X-Agent-Project': pid}
        self.agent = _writer_json_738(client.post(f'{self.agent_url}/trigger?agent_node_id=actor',
                                       headers=self.agent_headers, json={'node_id': 'source'}))
        self.agent_id, self.node_id = self.agent['task_id'], self.agent['result_node_id']
        self.agent_task_url = f'{self.agent_url}/tasks/{self.agent_id}'

    def canvas(self):
        return _writer_json_738(self.client.get(self.endpoint))['canvas']

    def node(self, snapshot):
        return next(item for item in snapshot['nodes'] if item['id'] == self.node_id)

    def disk(self, name='canvas.json'):
        return json.loads((self.store.root / self.pid / name).read_text(encoding='utf-8'))

    def start_browser(self, prompt, count, key, *, base_revision=None):
        if base_revision is None:
            base_revision = self.canvas()['revision']
        return _writer_json_738(self.client.post(self.browser_url, json={
            'prompt': prompt, 'routing_mode': 'manual', 'provider_id': PROVIDER, 'model': MODEL,
            'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k', 'n': count,
            'result_node_id': self.node_id, 'base_revision': base_revision, 'idempotency_key': key,
        }), 202)['task_id']

    def cancel(self, task_id):
        response = _writer_json_738(self.client.post(f'{self.browser_url}/{task_id}/cancel'))
        assert response['status'] == 'cancelled'

    def undo(self):
        response = self.client.post(f'/api/projects/{self.pid}/ops/undo', headers=self.agent_headers,
                                    json={'op_id': self.agent['op_id']})
        detail = _writer_json_738(response, 409)['detail']
        assert detail['code'] == 'UNDO_CONFLICT', detail
        return detail['details']

    def observe(self, url, condition):
        deadline = time.monotonic() + 6
        while True:
            task = _writer_json_738(self.client.get(url, headers=self.agent_headers))
            if condition(task):
                return task
            assert time.monotonic() < deadline, task
            time.sleep(.02)

    def terminal(self, url, status='succeeded'):
        task = self.observe(url, lambda task: task['status'] in TERMINAL)
        assert task['status'] == status, task
        return task['result']

    def archived(self, task_id, status, colors, *, live=None, history=None):
        # The route's terminal/progress state is not itself proof of a durable publication.
        live = _writer_history_738((self.canvas() if live is None else live)['history'], task_id)
        record = _writer_history_738((self.disk('history.json') if history is None else history)['records'], task_id)
        assert live['id'] == record['id'] and live['status'] == record['status'] == status
        assert live['result_node_id'] == record['result_node_id'] == self.node_id
        assert _ids(live['outputs']) == _ids(record['outputs'])
        assert len(record['outputs']) == len(colors)
        for output, color in zip(record['outputs'], colors):
            original = self.store.media_record(self.pid, output['asset_id'])
            with Image.open(Path(original['path'])) as image:
                assert image.convert('RGB').getpixel((0, 0)) == ImageColor.getrgb(color)
        return record['outputs']

    def operations(self):
        from app.services.agent_ops_store import list_operations
        from firefly_opsdb import OpsDb

        return list_operations(OpsDb(self.store.root), self.pid)


@contextmanager
def _image_writers(tmp_path, monkeypatch, *, agent_color='red', hold_b1=False):
    import main
    from app import core
    from app.project_sessions import register_project_session, unregister_project_session
    from app.routers import api_agent_tools, api_project_library
    from firefly_projects import ProjectStore

    origin = 'http://localhost'
    caps = {'sizes': ['1024x1024'], 'media_types': ['image'], 'aspect_ratios': ['1:1'], 'resolutions': ['1k']}
    providers = [{
        'id': PROVIDER, 'name': 'Fixture #738', 'protocol': 'openai', 'enabled': True,
        'base_url': 'https://provider.invalid/v1', 'api_key': 'fixture-only',
        'image_models': [MODEL], 'image_model_capabilities': {MODEL: caps},
    }]
    calls, approvals = [], []
    agent_gate, b1_gate, b2_gate = ProviderGate(), ProviderGate(), ProviderGate()
    a_png, b1_png, b2_png, c_png = [
        rgba_png((*ImageColor.getrgb(color), 255)) for color in (agent_color, 'green', 'blue', 'yellow')
    ]

    async def approve(*args):
        approvals.append(args)
        return {'approved': True}

    async def generate(prompt, *_args, **kwargs):
        calls.append(prompt)
        if prompt == AGENT:
            await agent_gate.wait()
            png = a_png
        elif prompt == BROWSER:
            if calls.count(BROWSER) == 2:
                kwargs['progress_callback']('provider_generating')
                await b2_gate.wait()
                png = b2_png
            else:
                if hold_b1:
                    await b1_gate.wait()
                png = b1_png
        else:
            assert prompt == NEXT
            png = c_png
        return {'type': 'b64', 'value': base64.b64encode(png).decode(), 'mime_type': 'image/png'}, {}

    tasks = {}
    for module in (main, core, api_agent_tools, api_project_library):
        monkeypatch.setattr(module, 'CANVAS_TASKS', tasks)
    for name in ('PROJECT_IMAGE_GENERATION_FUTURES', 'PROJECT_IMAGE_GENERATION_ORPHANS'):
        registry = {}
        for module in (main, core, api_project_library):
            monkeypatch.setattr(module, name, registry)
    monkeypatch.setattr(main, 'load_api_providers', lambda *, read_only=False: providers)
    monkeypatch.setattr(main, 'generate_ai_image', generate)
    monkeypatch.setattr(api_agent_tools, 'request_confirmation_core', approve)

    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    pid = store.create_project('Offline image writer overlap #738')['id']
    store.apply_mutations(pid, [
        {'op': 'upsert_node', 'node': {'id': 'source', 'type': 'smart-image', 'prompt': AGENT,
         'runSettings': {'engine': 'api', 'provider_id': PROVIDER, 'model': MODEL, 'routingMode': 'manual',
                         'ratio': '1:1', 'resolution': '1k', 'count': '1', 'quality': 'auto'}}},
        {'op': 'upsert_node', 'node': {'id': 'actor', 'type': 'smart-agent'}},
    ], base_revision=0)
    token = object()
    register_project_session(token, pid)
    try:
        with TestClient(main.app, base_url=origin, headers={'Origin': origin}) as client:
            try:
                run = ImageWriters(client, store, pid)
                assert len(approvals) == 1 and run.agent_id.startswith('agent_img_')
                agent_gate.entered.result(timeout=6)
                assert _writer_pending_738(run.node(run.canvas())) == {run.agent_id}
                yield run, calls, agent_gate, b1_gate, b2_gate
            finally:
                for gate in (agent_gate, b1_gate, b2_gate):
                    gate.release()
    finally:
        unregister_project_session(token)
        api_agent_tools.reset_generation_counts(pid)
        store.close()


def _agent_result(run, b1, browser_ids, agent_color):
    result = run.terminal(run.agent_task_url)
    output, = run.archived(run.agent_id, 'succeeded', [agent_color])
    output_id = output['output_id']
    assert _ids(result['image_items']) == [output_id]
    records = run.operations()
    children = [record for record in records if record.get('parent_op_id') == run.agent['op_id']]
    assert len(children) + 1 == len(records)
    assert any(record['op_id'] == run.agent['op_id'] for record in records)
    assert (b1['asset_id'] == output['asset_id']) == (agent_color == 'green')
    image_writes = [(child, change) for child in children for change in child['after']
                    if change['id'] == run.node_id and change['path'] == ['images']]
    (child, after), = image_writes
    assert child['agent_node_id'] == 'actor' and child['tool'] == 'generate.trigger'
    assert output_id in _ids(after['after']['value'])
    before, = [change for change in child['before'] if change['id'] == run.node_id and change['path'] == ['images']]
    assert _ids(before['before']['value']) == browser_ids
    return output_id, result['final_node']


@pytest.mark.parametrize(('first', 'browser_status', 'same_bytes'), [
    pytest.param('agent', 'succeeded', False, id='agent-first'),
    pytest.param('browser', 'succeeded', True, id='browser-first-same-bytes'),
    pytest.param('browser', 'cancelled', False, id='browser-cancel-before-agent'),
])
def test_registered_image_writers_share_replacement_boundary(tmp_path, monkeypatch, first, browser_status, same_bytes):
    agent_color = 'green' if same_bytes else 'red'
    with _image_writers(tmp_path, monkeypatch, agent_color=agent_color) as fixture:
        run, calls, agent_gate, _, b2_gate = fixture
        b_id = run.start_browser(BROWSER, 2, 'offline:738:browser')
        b_url = f'{run.browser_url}/{b_id}?recover=0'
        assert b_id.startswith('project_img_')
        b2_gate.entered.result(timeout=6)
        run.observe(b_url, lambda task: task.get('progress', {}).get('candidate_phases') == [
            'completed', 'provider_generating',
        ])
        live = run.canvas()
        b1, = run.archived(b_id, 'running', ['green'], live=live)
        b1_id = b1['output_id']
        for snapshot in (live, run.disk()):
            assert _writer_pending_738(run.node(snapshot)) == {run.agent_id, b_id}
            assert _ids(run.node(snapshot)['images']) == [b1_id]

        if first == 'agent':
            agent_gate.release()
            a_output, a_final_node = _agent_result(run, b1, [b1_id], agent_color)
            live, disk = run.canvas(), run.disk()
            assert _writer_pending_738(run.node(live)) == _writer_pending_738(run.node(disk)) == {b_id}
            assert run.archived(b_id, 'running', ['green'], live=live)[0]['output_id'] == b1_id
            agent_first_disk = _ids(run.node(disk)['images'])
            agent_first_live = _ids(run.node(live)['images'])

        if browser_status == 'cancelled':
            run.cancel(b_id)
        b2_gate.release()
        run.terminal(b_url, browser_status)
        browser_colors = ['green', 'blue'] if browser_status == 'succeeded' else ['green']
        live, disk = run.canvas(), run.disk()
        browser_outputs = run.archived(b_id, browser_status, browser_colors, live=live)
        browser_ids = _ids(browser_outputs)
        assert browser_ids[0] == b1_id
        if same_bytes:
            # B1 shares Agent's bytes while B2 still exercises the distinct-original overlap.
            assert browser_outputs[0]['asset_id'] != browser_outputs[1]['asset_id']
        if first == 'browser':
            assert _writer_pending_738(run.node(live)) == _writer_pending_738(run.node(disk)) == {run.agent_id}
            assert _ids(run.node(live)['images']) == browser_ids
            agent_gate.release()
            a_output, a_final_node = _agent_result(run, b1, browser_ids, agent_color)
            assert _ids(a_final_node['images']) == browser_ids + [a_output], (
                'Browser settled first, but its archived outputs vanished when Agent settled'
            )
            expected = browser_ids + [a_output]
            live, disk = run.canvas(), run.disk()
        else:
            assert agent_first_disk == agent_first_live == [b1_id, a_output], (
                'Agent settled durably while Browser was pending, but erased its published B1 occurrence'
            )
            assert _ids(a_final_node['images']) == [b1_id, a_output]
            expected = [b1_id, a_output, *browser_ids[1:]]
        assert len(set(expected)) == len(browser_ids) + 1
        for snapshot in (live, disk):
            assert _writer_pending_738(run.node(snapshot)) == set()
            assert _ids(run.node(snapshot)['images']) == expected
            assert (run.node(snapshot)['x'], run.node(snapshot)['y']) == (run.agent['x'], run.agent['y'])

        run.undo()
        live = run.canvas()
        assert _ids(run.node(live)['images']) == expected

        expected_calls = [AGENT, BROWSER, BROWSER]
        if first == 'agent':
            # All variants already prove no pending peer remains; one real follow-up covers independent admission.
            c_id = run.start_browser(NEXT, 1, 'offline:738:standalone', base_revision=live['revision'])
            run.terminal(f'{run.browser_url}/{c_id}?recover=0')
            live, disk = run.canvas(), run.disk()
            c_ids = _ids(run.archived(c_id, 'succeeded', ['yellow'], live=live))
            assert c_ids[0] not in expected
            for snapshot in (live, disk):
                assert _ids(run.node(snapshot)['images']) == c_ids, 'the next independent batch must replace prior images'
                assert _writer_pending_738(run.node(snapshot)) == set()
            expected_calls.append(NEXT)
        history = run.disk('history.json')
        assert _ids(run.archived(b_id, browser_status, browser_colors, live=live, history=history)) == browser_ids
        assert _ids(run.archived(run.agent_id, 'succeeded', [agent_color], live=live, history=history)) == [a_output]
        assert calls == expected_calls


def test_browser_partial_before_agent_flush_is_not_agent_delta(tmp_path, monkeypatch):
    with _image_writers(tmp_path, monkeypatch, hold_b1=True) as fixture:
        from app.routers.api_agent_tools import _journal_for
        from app.services.agent_ops_context import current_agent_ops_context

        run, calls, agent_gate, b1_gate, b2_gate = fixture
        b_id = run.start_browser(BROWSER, 2, 'offline:738:before-flush')
        b_url = f'{run.browser_url}/{b_id}?recover=0'
        b1_gate.entered.result(timeout=6)
        b2_gate.entered.result(timeout=6)
        saved = run.disk()
        assert _writer_pending_738(run.node(saved)) == {run.agent_id, b_id}
        assert not run.node(saved).get('images')

        journal = _journal_for(run.store)
        real_flush = run.store.flush
        at_flush, flushed = Future(), Future()
        allow_flush = threading.Event()

        def pause_terminal_flush(pid, **kwargs):
            ctx = current_agent_ops_context()
            if pid == run.pid and ctx is not None and not at_flush.done():
                key = (pid, ctx.op_id)
                with journal._lock:
                    entry = journal._entries.get(key)
                    if entry and entry['record'].get('parent_op_id') == run.agent['op_id'] and any(
                        change['id'] == run.node_id and change['path'] == ['images'] for change in entry['delta']
                    ):
                        staged = deepcopy(entry)
                    else:
                        staged = None
                if staged is not None:
                    # The mutation context has returned. Stop before real_flush takes the Store lock.
                    at_flush.set_result((key, staged))
                    assert allow_flush.wait(6), 'the real Agent flush was not released'
                    result = real_flush(pid, **kwargs)
                    flushed.set_result(result)
                    return result
            return real_flush(pid, **kwargs)

        monkeypatch.setattr(run.store, 'flush', pause_terminal_flush)
        try:
            agent_gate.release()
            key, staged = at_flush.result(timeout=6)
            assert staged['status'] == 'pending'
            change, = [change for change in staged['delta']
                       if change['id'] == run.node_id and change['path'] == ['images']]
            a_id, = _ids(change['after']['value'])
            a_output, = run.archived(run.agent_id, 'succeeded', ['red'])
            assert a_output['output_id'] == a_id
            assert _ids(run.node(run.canvas())['images']) == [a_id]
            assert _writer_pending_738(run.node(run.canvas())) == {b_id}
            assert run.disk() == saved, 'the A-only canvas has not been persisted'

            b1_gate.release()
            run.observe(b_url, lambda task: task.get('progress', {}).get('candidate_phases') == [
                'completed', 'provider_generating',
            ])
            b1, = run.archived(b_id, 'running', ['green'])
            expected = [a_id, b1['output_id']]
            published = run.disk()
            assert published['revision'] > saved['revision']
            assert _ids(run.node(published)['images']) == expected
            assert _writer_pending_738(run.node(published)) == {b_id}
            assert not flushed.done(), 'Browser had to publish before the Agent operation called its real flush'
            with journal._lock:
                after_browser = deepcopy(journal._entries[key])
            assert after_browser['delta'] == staged['delta']
            assert after_browser['record'] == staged['record']
            assert after_browser['status'] == 'conflict'
            assert any(conflict.get('path') == ['images'] for conflict in after_browser['conflicts'])
        finally:
            allow_flush.set()

        assert flushed.result(timeout=6)['revision'] == published['revision']
        run.observe(run.agent_task_url, lambda task: task['status'] == 'cleanup_pending')
        assert not any(record['op_id'] == key[1] for record in run.operations())
        disk_before = run.disk()
        undo = run.undo()
        assert any(item['op_id'] == key[1] and item['reason'] == 'original operation is conflict'
                   for item in undo['conflicts'])
        assert not undo['reverted'] and run.disk() == disk_before
        assert _ids(run.node(run.canvas())['images']) == expected
        run.cancel(b_id)
        run.terminal(b_url, 'cancelled')
        assert _ids(run.archived(b_id, 'cancelled', ['green'])) == expected[1:]
        assert _ids(run.node(run.disk())['images']) == expected
        assert not _writer_pending_738(run.node(run.disk()))
        assert calls == [AGENT, BROWSER, BROWSER]
