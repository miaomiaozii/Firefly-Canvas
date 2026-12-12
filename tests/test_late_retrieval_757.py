"""#757/#758: late upstream retrieval respects manual placement and record deletion."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Request

import main
from app.routers import api_image_task_query
from app.routers.api_project_library import get_project_image_task
from tests.image_test_support import rgba_png
from tests.test_project_image_recover import PROVIDER_ID, RECOVER_PROVIDERS, upstream_success_payload
from tests.test_retrieve_newer_batch_747 import (
    NEWER, NODE, OLDER, T0, _begin, _complete_newer, _fail_747, _history_747, _image_747,
    _late_write, _project, _record_747, _revision, _visible, legacy_747, store_747,  # noqa: F401
)


def _place(store, pid, *images):
    node = store.find_canvas_node(pid, NODE)
    store.apply_mutations(pid, [{'op': 'upsert_node', 'node': {**node, 'images': list(images)}}],
                          base_revision=_revision(store, pid))


@pytest.mark.parametrize('source', ['upload', 'deleted-history', 'other-node'])
def test_757_retrieval_appends_after_unrelated_images(store_747, source):
    store = store_747
    pid, _ = _project(store, with_prior=False)
    _begin(store, pid, OLDER)
    _fail_747(store, pid, OLDER, created=T0)

    if source == 'upload':
        uploads = [store.import_media(pid, rgba_png((red, 10, 30, 255)), 'manual.png', 'image/png', {'type': 'upload'})
                   for red in (40, 80)]
        _place(store, pid, *[{'asset_id': upload['asset_id'], 'kind': 'image'} for upload in uploads])
        expected = [upload['asset_id'] for upload in uploads]
    elif source == 'deleted-history':
        image = _complete_newer(store, pid, created=T0 + 100, completed=T0 + 200)
        row, = _history_747(store, pid, NEWER)
        store.delete_history_record(pid, row['id'], base_revision=_revision(store, pid))
        expected = [image['asset_id']]
    else:
        origin = 'other-node'
        store.apply_mutations(pid, [{'op': 'upsert_node', 'node': {'id': origin, 'type': 'smart-image'}}],
                              base_revision=_revision(store, pid))
        store.begin_media_generation(pid, origin, {'taskId': NEWER, 'kind': 'image'}, base_revision=_revision(store, pid))
        image = _image_747(store, pid, 2)
        row = _record_747(NEWER, [image], created=T0 - 200, completed=T0 - 100, result_node_id=origin)
        store.complete_image_generation(pid, origin, [image], row, task_id=NEWER, require_pending=True)
        _place(store, pid, *store.find_canvas_node(pid, origin)['images'])
        expected = [image['asset_id']]

    assert _visible(store, pid) == expected
    recovered = _image_747(store, pid, 3)
    _late_write(store, pid, recovered, require_pending=False)
    assert _visible(store, pid) == [*expected, recovered['asset_id']]


def test_758_restart_cannot_replay_a_deleted_retrieval(legacy_747):
    h = legacy_747
    pid, _ = _project(h.store, with_prior=False)
    _begin(h.store, pid, OLDER)
    failure = _record_747(OLDER, [], created=T0, completed=T0 + 100, status='failed',
                          upstream_task_id='upstream-747', actual_provider_id=PROVIDER_ID)
    h.store.fail_image_generation(pid, NODE, OLDER, failure, require_pending=True)
    newer = _complete_newer(h.store, pid, created=T0 + 200, completed=T0 + 300)
    h.task_ids.add(OLDER)
    request = Request({'type': 'http', 'method': 'GET', 'scheme': 'http',
                       'path': f'/api/project-library/{pid}/image-generation-tasks/{OLDER}',
                       'headers': [(b'host', b'127.0.0.1'), (b'origin', b'http://127.0.0.1')]})
    upstream = AsyncMock(return_value=upstream_success_payload())
    with patch.object(main, 'load_api_providers', return_value=RECOVER_PROVIDERS), \
            patch.object(api_image_task_query, 'fetch_image_task_payload', upstream):
        assert asyncio.run(get_project_image_task(request, pid, OLDER, recover=1))['status'] == 'succeeded'
        recovered, = [row for row in _history_747(h.store, pid, OLDER) if row.get('recovered')]
        expected = [newer['asset_id'], recovered['outputs'][0]['asset_id']]
        h.store.delete_history_record(pid, recovered['id'], base_revision=_revision(h.store, pid))
        assert _visible(h.store, pid) == expected
        h.store.flush(pid)
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(OLDER, None)
        h.reopen()
        response = asyncio.run(get_project_image_task(request, pid, OLDER, recover=1))
    assert _visible(h.store, pid) == expected
    remaining, = _history_747(h.store, pid, OLDER)
    assert remaining['id'] == failure['id'] and remaining['upstream_task_id'] == 'upstream-747'
    assert response['task_id'] == OLDER and not response.get('upstream_task_id')
    upstream.assert_awaited_once()
