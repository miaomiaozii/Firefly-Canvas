"""#747: a late retrieval of an earlier image task must not replace a newer paid batch on the same node."""
import asyncio
import base64
import hashlib
import io
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.routers import api_image_task_query
from app.services import soon_native_recovery as snr
from firefly_projects import ProjectStore
from tests.image_test_support import rgba_png
from tests.test_gemini_markdown_project_698 import _submit_698, native_markdown_project_698  # noqa: F401
from tests.test_project_image_recover import PROVIDER_ID, UPSTREAM_TASK_ID, UpstreamImageError, upstream_success_payload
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
            'status': status, 'created_at': created, 'createdAt': created, 'completed_at': completed,
            'outputs': [dict(item) for item in outputs], **extra}


def _fail_747(store, pid, task_id, *, created):
    store.fail_image_generation(pid, NODE, task_id, _record_747(task_id, [], created=created, completed=created + 1_800_000,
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


def _late_write(store, pid, recovered, **kwargs):
    record = _record_747(OLDER, [recovered], created=T0, completed=T0 + 2_400_000, record_id='generation-late747',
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


@pytest.mark.parametrize('pending', [False, True], ids=['manual', 'automatic'])
def test_747_agent_slot_retrieval_write_keeps_the_newer_batch(store_747, pending):
    """The exact `recover_agent_image_slots` write (apl commit_recovery):
    require_pending=pending, append_recovered=not pending."""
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


def test_747_late_retrieval_keeps_a_newer_agent_run_batch(store_747):
    """Agent runs (app/services/agents.py) write an agent-image record without task_id or pending entry."""
    pid, _prior = _project(store_747)
    _begin(store_747, pid, OLDER)
    _fail_747(store_747, pid, OLDER, created=T0)
    agent = _image_747(store_747, pid, 4, 'output-' + 'd' * 32)
    store_747.complete_media_generation(pid, NODE, [agent], {
        'id': 'agent-generation-747', 'type': 'agent-image', 'status': 'succeeded', 'createdAt': T0 + 60_000,
        'completedAt': T0 + 90_000, 'outputs': [dict(agent)], 'result_node_id': NODE}, media_kind='image')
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

_PROVIDERS = [{
    'id': PROVIDER_ID, 'base_url': 'https://recover.example.invalid/v1', 'name': '假在线服务', 'enabled': True,
    'protocol': 'openai', 'image_models': ['fake-square'],
    'image_model_capabilities': {'fake-square': {'sizes': ['1024x1024'], 'aspect_ratios': ['1:1'],
                                                 'resolutions': ['1k'], 'max_reference_images': 0}},
}]


@pytest.fixture
def legacy_747(tmp_path):
    previous = main.FIREFLY_PROJECT_STORE
    opened = main.FIREFLY_PROJECT_STORE = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
    h = SimpleNamespace(store=opened, client=client, tasks=set())
    try:
        yield h
    finally:
        client.close()
        opened.close()
        main.FIREFLY_PROJECT_STORE = previous
        with main.CANVAS_TASK_LOCK:
            for task_id in h.tasks:
                main.CANVAS_TASKS.pop(task_id, None)
        main.PROJECT_IMAGE_GENERATION_ORPHANS.clear()


def _submit_failing(h, pid):
    failing = AsyncMock(side_effect=UpstreamImageError(f'上游生图失败：task_id={UPSTREAM_TASK_ID}'))
    payload = {'prompt': '失败后取回', 'routing_mode': 'auto', 'provider_id': PROVIDER_ID, 'size': '1024x1024',
               'width': 1024, 'height': 1024, 'aspect_ratio': '1:1', 'resolution': '1k', 'reference_asset_ids': [],
               'media_type': 'image', 'result_node_id': NODE, 'base_revision': _revision(h.store, pid)}
    with patch.object(main, 'load_api_providers', return_value=_PROVIDERS), patch.object(main, 'generate_ai_image', failing):
        response = h.client.post(f'/api/project-library/{pid}/image-generation-tasks', json=payload)
        assert response.status_code == 202, response.text
        task_id = response.json()['task_id']
        h.tasks.add(task_id)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            task = h.client.get(f'/api/canvas-image-tasks/{task_id}').json()
            if task['status'] in {'succeeded', 'failed', 'cancelled', 'timeout'}:
                break
            time.sleep(0.02)
    assert task['status'] == 'failed', task
    return task_id


@pytest.mark.parametrize('query', ['?recover=1', ''], ids=['manual', 'automatic'])
def test_747_upstream_id_retrieval_keeps_a_newer_batch(legacy_747, query):
    h = legacy_747
    pid, _prior = _project(h.store, with_prior=False)
    older = _submit_failing(h, pid)
    started = int(time.time() * 1000)
    newer = _complete_newer(h.store, pid, created=started, completed=started + 1)
    upstream = AsyncMock(return_value=upstream_success_payload())
    with patch.object(main, 'load_api_providers', return_value=_PROVIDERS), \
            patch.object(api_image_task_query, 'fetch_image_task_payload', upstream):
        response = h.client.get(f'/api/project-library/{pid}/image-generation-tasks/{older}{query}')
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'succeeded', response.text
    upstream.assert_awaited_once()
    visible = _visible(h.store, pid)
    recovered, = [row for row in _history_747(h.store, pid, older) if row.get('recovered')]
    assert visible == [newer['asset_id'], recovered['outputs'][0]['asset_id']]
    assert [item['asset_id'] for item in _history_747(h.store, pid, NEWER)[0]['outputs']] == [newer['asset_id']]


# --- #720 bound retrieval (soon native client task id), end to end ---

def _png_747(color):
    data = io.BytesIO()
    with Image.new('RGB', (40, 40), color) as picture:
        picture.save(data, 'PNG')
    return data.getvalue()


_NEWER_LAYERS = [_png_747('red'), _png_747('blue')]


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
