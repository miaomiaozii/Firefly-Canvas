"""#747: a late retrieval of an earlier image task must not replace a newer paid batch on the same node."""
import asyncio
import base64
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from app.routers import api_image_task_query
from app.services import soon_native_recovery as snr
from firefly_projects import ProjectStore
from tests.image_test_support import rgba_png
from tests.test_gemini_markdown_project_698 import _submit_698, native_markdown_project_698  # noqa: F401
from tests.test_project_image_recover import (
    RECOVER_PROVIDERS, project_task_harness, submit_failing_image_task, upstream_success_payload,
)
from tests.test_result_download_proxy_682 import _wait
from tests.test_soon_async_edits_590 import soon_edits_590  # noqa: F401
from tests.test_soon_native_retrieve_720 import _client_task_id, _gateway_timeout, _layer_bytes, nb3_720  # noqa: F401

NODE = 'result-node'
OLDER = 'project_img_older747'
NEWER = 'project_img_newer747'
T0 = 1_796_900_000_000


@pytest.fixture
def store_747(tmp_path):
    with closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as opened:
        yield opened


def _revision(store, pid):
    return store.open_project(pid)['canvas']['revision']


def _image_747(store, pid, red, output_id=None):
    asset = store.import_media(pid, rgba_png((red, 40, 80, 255)), f'{red}.png', 'image/png', {'type': 'online_generation'})
    item = {'asset_id': asset['asset_id'], 'kind': 'image'}
    if output_id:
        item['output_id'] = output_id
    return item


def _project(store, *, with_prior=True):
    pid = store.create_project('747')['id']
    prior = [_image_747(store, pid, 1)] if with_prior else []
    store.apply_mutations(pid, [{'op': 'upsert_node', 'node': {'id': NODE, 'type': 'smart-image', 'x': 0, 'y': 0,
                                                               'images': prior}}],
                          base_revision=_revision(store, pid))
    return pid, prior


def _begin(store, pid, task_id):
    store.begin_media_generation(pid, NODE, {'taskId': task_id, 'kind': 'image', 'count': 1, 'referenceAssetIds': []},
                                 base_revision=_revision(store, pid))


def _record_747(task_id, outputs, *, created, completed, record_id=None, status='succeeded', **extra):
    return {'id': record_id or f'h-{task_id}', 'task_id': task_id, 'result_node_id': NODE, 'type': 'online-image',
            'status': status, **({'created_at': created, 'createdAt': created} if created is not None else {}),
            'completed_at': completed, 'outputs': [dict(item) for item in outputs], **extra}


def _fail_747(store, pid, task_id, *, created):
    store.fail_image_generation(pid, NODE, task_id, _record_747(task_id, [], created=created, completed=(created or T0) + 1_800_000,
                                                                status='timeout', error='timeout'),
                                require_pending=True)


def _complete_newer(store, pid, *, created, completed):
    newer = _image_747(store, pid, 2, 'output-' + 'b' * 32)
    _begin(store, pid, NEWER)
    store.complete_image_generation(pid, NODE, [newer], _record_747(NEWER, [newer], created=created, completed=completed),
                                    task_id=NEWER, require_pending=True)
    return newer


def _visible(store, pid):
    return [item['asset_id'] for item in store.find_canvas_node(pid, NODE).get('images') or []]


def _history_747(store, pid, task_id):
    return [row for row in store.open_project(pid)['canvas']['history'] if row.get('task_id') == task_id]


def _late_write(store, pid, recovered, *, created=T0, **kwargs):
    record = _record_747(OLDER, [recovered], created=created, completed=T0 + 2_400_000, record_id='generation-late747',
                         recovered=True, upstream_task_id='upstream-747')
    return store.complete_image_generation(pid, NODE, [recovered], record, task_id=OLDER, **kwargs)


def _older_failed_then_newer(store):
    pid, prior = _project(store)
    _begin(store, pid, OLDER)
    _fail_747(store, pid, OLDER, created=T0)
    newer = _complete_newer(store, pid, created=T0 + 60_000, completed=T0 + 90_000)
    assert _visible(store, pid) == [newer['asset_id']]
    return pid, newer


def test_747_late_retrieval_of_an_older_task_keeps_the_newer_batch(store_747):
    """The `_maybe_recover_project_image_task` write: no pending entry, require_pending=False."""
    pid, newer = _older_failed_then_newer(store_747)
    recovered = _image_747(store_747, pid, 3)
    _late_write(store_747, pid, recovered, require_pending=False)
    assert _visible(store_747, pid) == [newer['asset_id'], recovered['asset_id']]
    newer_row, = _history_747(store_747, pid, NEWER)
    assert newer_row['status'] == 'succeeded'
    assert [item['asset_id'] for item in newer_row['outputs']] == [newer['asset_id']]
    assert any(row['id'] == 'generation-late747' and row.get('recovered') for row in _history_747(store_747, pid, OLDER))


def test_747_late_retrieval_uses_the_earliest_persisted_start_of_its_task(store_747):
    """A caller that rebuilt the task after a restart can stamp its record late; the failure row keeps the start."""
    pid, newer = _older_failed_then_newer(store_747)
    recovered = _image_747(store_747, pid, 3)
    _late_write(store_747, pid, recovered, created=T0 + 2_400_000, require_pending=False)
    assert _visible(store_747, pid) == [newer['asset_id'], recovered['asset_id']]


def test_747_late_retrieval_without_any_start_time_appends(store_747):
    """No start anywhere: appending can cost an extra image, replacing could lose a paid one."""
    pid, _prior = _project(store_747)
    stale = _complete_newer(store_747, pid, created=T0 - 120_000, completed=T0 - 60_000)
    _begin(store_747, pid, OLDER)
    _fail_747(store_747, pid, OLDER, created=None)
    assert not any(row.get('created_at') or row.get('createdAt') for row in _history_747(store_747, pid, OLDER))
    recovered = _image_747(store_747, pid, 3)
    _late_write(store_747, pid, recovered, created=None, require_pending=False)
    assert _visible(store_747, pid) == [stale['asset_id'], recovered['asset_id']]


@pytest.mark.parametrize('pending', [False, True], ids=['manual', 'automatic'])
def test_747_agent_slot_retrieval_write_keeps_the_newer_batch(store_747, pending):
    """Locks the Store half only: the flags are copied from apl `recover_agent_image_slots` commit_recovery
    (require_pending=pending, append_recovered=not pending). Going through that entry needs a real Agent
    batch, whose smallest existing run alone takes about 1.2 s."""
    pid, _prior = _project(store_747)
    agent_task = 'agent_img_' + 'a' * 32
    _begin(store_747, pid, agent_task)
    if not pending:
        _fail_747(store_747, pid, agent_task, created=T0)
    newer = _complete_newer(store_747, pid, created=T0 + 60_000, completed=T0 + 90_000)
    recovered = _image_747(store_747, pid, 3, 'output-' + 'c' * 32)
    record = _record_747(agent_task, [recovered], created=T0, completed=T0 + 2_400_000)
    store_747.complete_image_generation(pid, NODE, [recovered], record, task_id=agent_task,
                                    require_pending=pending, append_recovered=not pending)
    assert _visible(store_747, pid) == [newer['asset_id'], recovered['asset_id']]


def _agent_run_record_747(task_id, outputs, *, created, completed):
    """The success record app/services/agents.py writes, which also passes the #747 guard on its own write."""
    owner = {'task_id': task_id, 'plan_id': 'plan-747', 'execution_id': 'execution-747'}
    return {'id': f'agent-generation-{task_id}', 'type': 'agent-image', 'status': 'succeeded', 'createdAt': created,
            'completedAt': completed, 'runMs': completed - created, 'platform': 'Agent', 'request': dict(owner),
            'agent_id': 'agent-747', **owner, 'created_at': created, 'completed_at': completed,
            'outputs': [dict(item) for item in outputs], 'result_node_id': NODE}


def test_747_late_retrieval_keeps_a_newer_agent_run_batch(store_747):
    """An Agent run writes without a pending entry or task_id kwarg; its record carries the task_id."""
    pid, _prior = _project(store_747)
    _begin(store_747, pid, OLDER)
    _fail_747(store_747, pid, OLDER, created=T0)
    agent = _image_747(store_747, pid, 4, 'output-' + 'd' * 32)
    store_747.complete_media_generation(pid, NODE, [agent], _agent_run_record_747(
        'agent-task-747', [agent], created=T0 + 60_000, completed=T0 + 90_000), media_kind='image')
    assert _visible(store_747, pid) == [agent['asset_id']]
    recovered = _image_747(store_747, pid, 3)
    _late_write(store_747, pid, recovered, require_pending=False)
    assert _visible(store_747, pid) == [agent['asset_id'], recovered['asset_id']]


def test_747_late_retrieval_still_replaces_a_batch_that_finished_before_it_started(store_747):
    """Regenerating supersedes what the node showed when the task began; only later batches are live."""
    pid, _prior = _project(store_747)
    stale = _complete_newer(store_747, pid, created=T0 - 120_000, completed=T0 - 60_000)
    _begin(store_747, pid, OLDER)
    _fail_747(store_747, pid, OLDER, created=T0)
    assert _visible(store_747, pid) == [stale['asset_id']]
    recovered = _image_747(store_747, pid, 3)
    _late_write(store_747, pid, recovered, require_pending=False)
    assert _visible(store_747, pid) == [recovered['asset_id']]
    assert _history_747(store_747, pid, NEWER)[0]['outputs'][0]['asset_id'] == stale['asset_id']


def test_747_late_retrieval_replaces_media_without_a_generation_record(store_747):
    pid, prior = _project(store_747)
    _begin(store_747, pid, OLDER)
    _fail_747(store_747, pid, OLDER, created=T0)
    assert _visible(store_747, pid) == [prior[0]['asset_id']]
    recovered = _image_747(store_747, pid, 3)
    _late_write(store_747, pid, recovered, require_pending=False)
    assert _visible(store_747, pid) == [recovered['asset_id']]


# --- legacy upstream-id retrieval through the project task GET (manual recover=1 and automatic) ---

@pytest.fixture
def legacy_747(tmp_path):
    with project_task_harness(tmp_path / 'projects') as h:
        yield h


def _submit_failing(h, pid):
    return submit_failing_image_task(h, pid, base_revision=_revision(h.store, pid), node_id=NODE)[0]


def _older_failed_newer_done_747(h):
    pid, _prior = _project(h.store, with_prior=False)
    older = _submit_failing(h, pid)
    started = int(time.time() * 1000)
    return pid, older, _complete_newer(h.store, pid, created=started, completed=started + 1)


def _late_get_747(h, pid, older, query):
    upstream = AsyncMock(return_value=upstream_success_payload())
    with patch.object(main, 'load_api_providers', return_value=RECOVER_PROVIDERS), \
            patch.object(api_image_task_query, 'fetch_image_task_payload', upstream):
        response = h.client.get(f'/api/project-library/{pid}/image-generation-tasks/{older}{query}')
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'succeeded', response.text
    upstream.assert_awaited_once()
    recovered, = [row for row in _history_747(h.store, pid, older) if row.get('recovered')]
    return recovered


@pytest.mark.parametrize('query', ['?recover=1', ''], ids=['manual', 'automatic'])
def test_747_upstream_id_retrieval_keeps_a_newer_batch(legacy_747, query):
    h = legacy_747
    pid, older, newer = _older_failed_newer_done_747(h)
    recovered = _late_get_747(h, pid, older, query)
    assert _visible(h.store, pid) == [newer['asset_id'], recovered['outputs'][0]['asset_id']]
    assert [item['asset_id'] for item in _history_747(h.store, pid, NEWER)[0]['outputs']] == [newer['asset_id']]


@pytest.mark.parametrize('query', ['?recover=1', ''], ids=['manual', 'automatic'])
def test_747_upstream_id_retrieval_after_a_restart_keeps_a_newer_batch(legacy_747, query):
    """A restart or the 24 h registry sweep drops the task; the GET rebuilds it from history, which has
    no created_at on the task itself."""
    h = legacy_747
    pid, older, newer = _older_failed_newer_done_747(h)
    failed, = _history_747(h.store, pid, older)
    h.store.flush(pid)
    with main.CANVAS_TASK_LOCK:
        main.CANVAS_TASKS.pop(older)
    h.reopen()
    recovered = _late_get_747(h, pid, older, query)
    assert recovered['created_at'] == failed['created_at']
    assert _visible(h.store, pid) == [newer['asset_id'], recovered['outputs'][0]['asset_id']]


def test_747_concurrent_retrievals_write_the_task_once(legacy_747):
    """A polling GET and a click can both pass the failed check and both fetch the result."""
    h = legacy_747
    pid, older, newer = _older_failed_newer_done_747(h)
    arrived = []

    async def both_in_flight(*_args, **_kwargs):
        arrived.append(True)
        deadline = time.monotonic() + 5
        while len(arrived) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        return upstream_success_payload()

    def get(query):
        client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        try:
            return client.get(f'/api/project-library/{pid}/image-generation-tasks/{older}{query}')
        finally:
            client.close()

    with patch.object(main, 'load_api_providers', return_value=RECOVER_PROVIDERS), \
            patch.object(api_image_task_query, 'fetch_image_task_payload', side_effect=both_in_flight), \
            ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(get, ['?recover=1', '']))
    assert len(arrived) == 2
    assert [response.json()['status'] for response in responses] == ['succeeded', 'succeeded']
    recovered, = [row for row in _history_747(h.store, pid, older) if row.get('recovered')]
    assert _visible(h.store, pid) == [newer['asset_id'], recovered['outputs'][0]['asset_id']]


# --- #720 bound retrieval (soon native client task id), end to end ---

_NEWER_LAYERS = [rgba_png((255, 0, 0, 255)), rgba_png((0, 0, 255, 255))]


def _newer_reply(_request):
    parts = [{'inlineData': {'mimeType': 'image/png', 'data': base64.b64encode(data).decode()}} for data in _NEWER_LAYERS]
    return httpx.Response(200, json={'candidates': [{'content': {'role': 'model', 'parts': parts},
                                                     'finishReason': 'STOP'}]})


def _node_hashes(h):
    with h.reopen() as reader:
        node = reader.find_canvas_node(h.pid, 'result')
        return [hashlib.sha256(Path(reader.media_record(h.pid, image['asset_id'])['path']).read_bytes()).hexdigest()
                for image in node.get('images') or []]


@pytest.mark.parametrize('append_flag', [True, False], ids=['as-built', 'store-guard-without-append-flag'])
def test_747_bound_manual_retrieval_keeps_a_newer_batch(nb3_720, monkeypatch, append_flag):
    """`_recover_bound_image_once` appends; the Store must also hold when a caller omits that flag."""
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['running']
    monkeypatch.setattr(snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
    older = _submit_698(h)
    assert older['status'] in {'failed', 'timeout'} and older.get('can_recover'), older
    older_id, older_client = h.task_id, _client_task_id(h)

    h.posts.clear()
    h.post_reply = _newer_reply
    h.revision = h.store.canvas(h.pid)['revision']
    newer = _submit_698(h)
    assert newer['status'] == 'succeeded', newer
    newer_hashes = {hashlib.sha256(data).hexdigest() for data in _NEWER_LAYERS}
    before = _node_hashes(h)
    assert newer_hashes <= set(before), before

    if not append_flag:
        original = main.FIREFLY_PROJECT_STORE.complete_image_generation

        def without_flag(*args, **kwargs):
            return original(*args, **{**kwargs, 'append_recovered': False})

        monkeypatch.setattr(main.FIREFLY_PROJECT_STORE, 'complete_image_generation', without_flag)

    h.task_id = older_id
    h.tasks = ['success']
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{older_id}?recover=1')
    assert response.status_code == 200, response.text
    task = _wait(h)
    assert task['status'] == 'succeeded', task
    assert h.queries[-1] == ('task', older_client)
    after = _node_hashes(h)
    assert {hashlib.sha256(data).hexdigest() for data in _layer_bytes()} <= set(after), (before, after)
    assert newer_hashes <= set(after), ('newer batch wiped by the retrieval write', before, after)
