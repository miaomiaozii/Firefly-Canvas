"""#553: paid local edits and Agent batches retain their results through a Win32 sharing violation."""
import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import perf_counter

import pytest

import main
from app.project_sessions import unregister_project_session
from app.services import generation
from firefly_projects import ProjectDocumentUnavailable
from tests import test_agent_batch_partial_560 as batch_fixture
from tests.test_agent_batch_400 import rest, status_until
from tests.test_agent_batch_partial_560 import (
    assert_originals, assert_paid_batch_posts, paid, paid_batch_canvas, set_nodes,
)
from tests.test_agent_generation_failures_401 import start_batch, wait_task
from tests.test_local_edit_safety_545 import local_edit_545
from tests.test_paid_history_lock_553 import _exclusive_history

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='requires Win32 file-sharing semantics')
SEED = {'id': 'existing-history-553-extra', 'prompt': 'Preserve the original history entry', 'status': 'succeeded'}
TIMEOUT = 5


@pytest.fixture
def paid_with_tab(request, monkeypatch):
    tabs = []
    register = batch_fixture.register_project_session

    def capture(tab, project):
        register(tab, project)
        tabs.append(tab)

    monkeypatch.setattr(batch_fixture, 'register_project_session', capture)
    state = request.getfixturevalue('paid')
    tab, = tabs
    return state, tab


def _json(path):
    return json.loads(path.read_bytes())


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _seed_history(store, project):
    revision = store.apply_mutations(project, [{'op': 'set_canvas_meta', 'history': [SEED]}],
                                     base_revision=store.canvas(project)['revision'])['revision']
    store.flush(project)
    history = store.root / project / 'history.json'
    seed, = _json(history)['records']
    assert {key: seed[key] for key in SEED} == SEED
    return history, seed, revision


def _watch_settlement(monkeypatch, store, method, successful_asset):
    blocked = Event()
    evidence = {}
    settle = getattr(store, method)

    def observe(*args, **kwargs):
        try:
            return settle(*args, **kwargs)
        except ProjectDocumentUnavailable as exc:
            if 'history.json' in str(exc) and (asset := successful_asset(*args, **kwargs)) and not blocked.is_set():
                evidence.update(asset=asset, error=type(exc).__name__)
                blocked.set()
            raise

    monkeypatch.setattr(store, method, observe)
    return blocked, evidence


@contextmanager
def _lock_during_settlement(history, release, blocked, evidence):
    with _exclusive_history(history):
        started = perf_counter()
        with pytest.raises(PermissionError):
            history.read_bytes()
        release.set()
        assert blocked.wait(TIMEOUT), 'successful provider result did not reach a real blocked history settlement'
        yield evidence['asset']
    print(f"history lock: {perf_counter() - started:.3f}s; real Store raised {evidence['error']}")


def _history_lock_node(canvas, node_id):
    return next(node for node in canvas['nodes'] if node['id'] == node_id)


def _history_lock_snapshot(directory, node_id, asset_id):
    node = _history_lock_node(_json(directory / 'canvas.json'), node_id)
    return (len(node.get('pendingTasks') or []), [item['asset_id'] for item in node.get('images') or []],
            asset_id in _json(directory / 'media' / 'index.json')['items'])


def _completed_history(history, seed, opened):
    durable = _json(history)['records']
    assert [record for record in durable if record['id'] == seed['id']] == [seed]
    assert not opened.get('history_unavailable')
    assert [record for record in opened['history'] if record['id'] == seed['id']] == [seed]
    new, = [record for record in durable if record['id'] != seed['id']]
    public, = [record for record in opened['history'] if record['id'] != seed['id']]
    assert new['status'] == public['status'] == 'succeeded' and new['id'] == public['id']
    return new, public


def _local_asset(_project, _key, *, history, **_):
    if history['status'] == 'succeeded':
        return history['output_asset_id']


def test_local_edit_settles_paid_result_after_win32_history_unlock(local_edit_545, monkeypatch):
    edit = local_edit_545
    history, seed, revision = _seed_history(edit.store, edit.project)
    blocked, evidence = _watch_settlement(monkeypatch, edit.store, 'finish_local_edit', _local_asset)
    preview_url = edit.endpoint + '/cleanup-preview'
    edit.release.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(edit.submit, base_revision=revision)
        try:
            assert edit.entered.wait(TIMEOUT), 'local-edit provider was not reached'
            with _lock_during_settlement(history, edit.release, blocked, evidence) as asset_id:
                preview = pool.submit(edit.client.get, preview_url).result(timeout=TIMEOUT)
                returned = job.done()
                locked = _history_lock_snapshot(history.parent, 'local', asset_id)
        finally:
            edit.release.set()
        result = job.result(timeout=TIMEOUT)

    durable = _history_lock_snapshot(history.parent, 'local', asset_id)
    print(f'local-edit: locked returned={returned}, pending/images/archived={locked}, '
          f'cleanup={preview.status_code}, terminal={result.status_code}, durable={durable}, POSTs={edit.posts}')
    assert edit.posts == 1, edit.calls
    body = _ok(result)
    assert not returned and locked == (1, [], True)
    assert preview.status_code == 409 and '局部编辑正在执行' in preview.text, preview.text
    assert body['task']['status'] == 'succeeded' and body['assets']['output']['asset_id'] == asset_id
    assert durable == (0, [asset_id], True)
    canvas = edit.canvas()
    node = _history_lock_node(canvas, 'local')
    assert not node.get('pendingTasks') and [item['asset_id'] for item in node['images']] == [asset_id]
    for record in _completed_history(history, seed, canvas):
        assert record['id'] == body['task']['id'] and record['output_asset_id'] == asset_id
    asset = edit.client.get(f'{edit.endpoint}/media/{asset_id}')
    assert asset.status_code == 200 and asset.content.startswith(b'\x89PNG\r\n\x1a\n')
    assert _ok(edit.client.get(preview_url))['preview']['candidates'] == []


def _agent_asset(_project, _node_id, images, history, **_):
    if history['status'] == 'succeeded' and len(images) == 1:
        return images[0]['asset_id']


def test_agent_batch_journals_paid_result_after_win32_history_unlock(paid_with_tab, monkeypatch):
    fx, tab = paid_with_tab
    set_nodes(fx, 1)
    store = main.FIREFLY_PROJECT_STORE
    history, seed, _ = _seed_history(store, fx.pid)
    blocked, evidence = _watch_settlement(monkeypatch, store, 'complete_image_generation', _agent_asset)
    entered, release = Event(), Event()
    transport = generation._create_image_transport_client

    async def hold_response(response):
        assert response.request.method == 'POST' and response.status_code == 200
        entered.set()
        assert await asyncio.to_thread(release.wait, 2 * TIMEOUT), 'test did not release the Agent provider'

    def gated_transport(*args, **kwargs):
        client = transport(*args, **kwargs)
        client.event_hooks['response'].append(hold_response)
        return client

    monkeypatch.setattr(generation, '_create_image_transport_client', gated_transport)
    preview_url = f'/api/project-library/{fx.pid}/cleanup-preview'
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            batch = start_batch(fx)
            assert entered.wait(TIMEOUT), 'Agent provider did not produce the synthetic response'
            status, before = rest(fx, 'batch_status', {'batch_id': batch})
            assert status == 200, before
            row, = before['items']
            node_id, task_id = row['result_node_id'], row['task_id']
            task_url = f'/api/projects/{fx.pid}/generate/tasks/{task_id}'
            # Closing the synthetic tab lets cleanup exercise the paid owner, not the open-tab veto.
            unregister_project_session(tab)
            def observe_locked():
                task = _ok(fx.client.get(task_url))
                status, current = rest(fx, 'batch_status', {'batch_id': batch})
                assert status == 200, current
                return task, current, fx.client.get(preview_url)

            with _lock_during_settlement(history, release, blocked, evidence) as asset_id:
                locked_task, locked_batch, preview = pool.submit(observe_locked).result(timeout=TIMEOUT)
                locked = _history_lock_snapshot(history.parent, node_id, asset_id)
        finally:
            release.set()

    final = status_until(fx, batch, lambda item: item['status'] in {'done', 'paused', 'stopped'}, timeout=10)
    row, = final['items']
    task = wait_task(fx, task_id)
    durable = _history_lock_snapshot(history.parent, node_id, asset_id)
    failure = (row.get('failure') or {}).get('code')
    print(f"Agent: locked task/batch/row={locked_task['status']}/{locked_batch['status']}/"
          f"{locked_batch['items'][0]['status']}, pending/images/archived={locked}, cleanup={preview.status_code}, "
          f"terminal task/batch/row={task['status']}/{final['status']}/{row['status']}, failure={failure}, "
          f"durable={durable}, POSTs={len(fx.posts)}")
    assert_paid_batch_posts(fx, 'D560 primary')
    assert final['status'] == 'done' and row['status'] == 'succeeded', final
    assert row['attempts'] == 1 and row['task_id'] == task_id and row['result_node_id'] == node_id
    assert locked_task['status'] == locked_batch['status'] == locked_batch['items'][0]['status'] == 'running'
    assert locked == (1, [], True)
    assert preview.status_code == 409 and any(reason in preview.text for reason in (
        '图片正在生成', 'Agent 任务正在执行',
    )), preview.text
    assert task['status'] == 'succeeded', task
    assert durable == (0, [asset_id], True)
    canvas = paid_batch_canvas(fx)
    node = _history_lock_node(canvas, node_id)
    assert not node.get('pendingTasks') and not node['running']
    assert [item['asset_id'] for item in node['images']] == [asset_id]
    for record in (*_completed_history(history, seed, canvas), task['result']['history_record']):
        assert record['task_id'] == task_id and record['status'] == 'succeeded'
        assert [item['asset_id'] for item in record['outputs']] == [asset_id]
    assert_originals(fx, node['images'], [fx.originals[1]])
    assert _ok(fx.client.get(preview_url))['preview']['candidates'] == []

    ops_url = f'/api/projects/{fx.pid}/ops'
    operations = _ok(fx.client.get(ops_url))['operations']
    root, = [op for op in operations if not op.get('parent_op_id')]
    assert root['tool'] == 'generate.request_batch'
    children = [op for op in operations if op.get('parent_op_id') == root['op_id']]
    terminal, = [op for op in children if any(
        change['entity'] == 'node' and change['id'] == node_id and change['path'] == ['images']
        and [image['asset_id'] for image in change['after'].get('value', [])] == [asset_id]
        for change in op['after']
    )]
    assert not terminal['undone'] and node_id in terminal['touched_node_ids']
    undo = _ok(fx.client.post(ops_url + '/undo', headers={'X-Agent-Project': fx.pid}, json={'op_id': root['op_id']}))
    assert undo['status'] == 'reverted' and undo['irreversible_effects'] and terminal['op_id'] in undo['reverted']
    canvas = paid_batch_canvas(fx)
    assert all(node['id'] != node_id for node in canvas['nodes'])
    _completed_history(history, seed, canvas)
    assert_originals(fx, node['images'], [fx.originals[1]])
    assert_paid_batch_posts(fx, 'D560 primary')
