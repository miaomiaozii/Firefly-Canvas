"""#728: real ProjectStore, loopback HTTP only, no production scheduler in the test process."""
import asyncio
from concurrent.futures import Future
from pathlib import Path
import time
from urllib.parse import parse_qs

import pytest

import main
from app.routers import api_project_library as projects
from app.services import soon_reconciliation
from app.services.soon_reconciliation import SoonReconciler
from tests.fault_injection.fake_soon import _respond
from tests.fault_injection.test_soon_fault_matrix_730 import (
    _shared_tls_context_built, fake_soon, matrix_730, soon_edits_590,  # noqa: F401
)


@pytest.fixture
def lost_728(matrix_730, monkeypatch):
    h = matrix_730
    server = h.server
    server.reset(posts=['524_billed'], polls=['forever'])
    h.submit_browser()
    assert h.wait_browser()['status'] in {'timeout', 'failed'}
    h.forget_browser_worker()
    h.store.flush(h.pid)
    job, = server.settled()
    receipt = h.history_entry(h.store)['image_poll']['slots']['0']
    assert receipt['task_id'] == job.client_task_id
    assert job.client_task_id.startswith(soon_reconciliation.native.billing_prefix(h.pid))
    assert not h.history_entry(h.store).get('outputs')
    server.polls = ('success',)
    route = server._route
    h.pages, h.wire = [], []
    h.usage_status = h.media_status = 200
    h.row = {'task_id': job.client_task_id, 'id': job.id, 'billing_state': 'settled', 'created_at': time.time()}
    h.job = job

    async def ledger(method, url, headers, body, behavior, reader, writer):
        h.wire.append((method, url.path))
        if url.path == '/v1/api-key/usage':
            if h.usage_status != 200:
                return await _respond(writer, h.usage_status, {})
            params = parse_qs(url.query)
            page = int(params['page'][0])
            h.pages.append(page)
            rows = [{'task_id': f'older-{i}', 'billing_state': 'settled', 'created_at': time.time() - 7*3600}
                    for i in range(20)] if page == 1 else [h.row]
            return await _respond(writer, 200, {'data': rows, 'total': 21})
        if url.path.startswith('/r/'):
            assert 'authorization' not in headers
            if h.media_status != 200:
                return await _respond(writer, h.media_status, {})
        return await route(method, url, headers, body, behavior, reader, writer)

    monkeypatch.setattr(server, '_route', ledger)
    return h


def _cold_tick_728(h):
    with h.reopen() as store, h.monkeypatch.context() as patch:
        patch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        h.client.portal.call(SoonReconciler(main).scan_once)


def test_728_restarts_recover_billed_524_once(lost_728):
    h = lost_728
    _cold_tick_728(h)
    with h.reopen() as store:
        history = h.history_entry(store)
        assert history['status'] == 'succeeded' and history['recovered']
        output, = history['outputs']
        assert Path(store.media_record(h.pid, output['asset_id'])['path']).read_bytes() == h.job.png
    assert h.pages == [1, 2]
    _cold_tick_728(h)
    with h.reopen() as store:
        node = next(n for n in store.canvas(h.pid)['nodes'] if n['id'] == 'result')
        image, = node['images']
        assert image['output_id'] == output['output_id']
    assert all(method == 'GET' for method, _ in h.wire)
    assert sum(path.startswith('/v1/images/tasks/') for _, path in h.wire) == 1


def test_728_refund_retires_unknown_without_downloading(lost_728):
    h = lost_728
    h.row['billing_state'] = 'refunded'
    _cold_tick_728(h)
    with h.reopen() as store:
        row = h.history_entry(store)
        assert row.get('retry_eligible') and not row['submission_unknown']
        assert '未扣费' in row['error'] and not row.get('image_poll')
        assert row['status'] == 'failed' and not row['outputs']
    assert {path for _, path in h.wire} == {'/v1/api-key/usage'}


def test_728_unmatched_and_deleted_node_are_separate_inboxes(lost_728, monkeypatch):
    h = lost_728
    service = SoonReconciler(main)
    monkeypatch.setattr(main.app.state, 'soon_reconciler', service, raising=False)
    h.store.apply_mutations(h.pid, [{'op': 'remove_node', 'node_id': 'result'}],
                            base_revision=h.store.canvas(h.pid)['revision'])
    h.row['task_id'] = 'unknown-other-machine'
    h.row['id'] = 'unknown-other-id'
    h.client.portal.call(service.scan_once)
    url = '/api/soon/reconciliation'
    response = h.client.get(url)
    assert response.status_code == 200, response.text
    orphan, = response.json()['unmatched']
    assert orphan['task_id'] == 'unknown-other-machine'
    assert not response.json()['tray'] and all(path.endswith('/usage') for _, path in h.wire)
    h.row.update(task_id=h.job.client_task_id, id=h.job.id)
    h.client.portal.call(service.scan_once)
    tray, = h.client.get(url).json()['tray']
    assert tray['project_id'] == h.pid and tray['task_id'] == h.task_id
    with h.reopen() as store:
        assert not any(node['id'] == 'result' for node in store.canvas(h.pid)['nodes'])
        output, = tray['outputs']
        assert Path(store.media_record(h.pid, output['asset_id'])['path']).read_bytes() == h.job.png


def test_728_online_owner_excludes_reconciliation(lost_728, monkeypatch):
    h = lost_728
    service = SoonReconciler(main)

    with monkeypatch.context() as live:
        live.setitem(main.CANVAS_TASKS, h.task_id, {'status': 'running', 'project_id': h.pid})
        h.client.portal.call(service.scan_once)
        assert not h.history_entry(h.store)['outputs']
    with monkeypatch.context() as live:
        live.setitem(main.PROJECT_IMAGE_GENERATION_FUTURES, h.task_id, Future())
        h.client.portal.call(service.scan_once)
        assert not h.history_entry(h.store)['outputs']
    key = (h.pid, h.task_id)
    projects._MANUAL_IMAGE_POLLS.add(key)
    try:
        h.client.portal.call(service.scan_once)
        assert not h.history_entry(h.store)['outputs']
    finally:
        projects._MANUAL_IMAGE_POLLS.discard(key)
    async def overlap(*args, **kwargs):
        await service.scan_once()
        return {'status': 'running'}

    monkeypatch.setattr(projects._api_image_task_query, 'query_upstream_image_task', overlap)
    row = h.history_entry(h.store)
    legacy = {'status': 'failed', 'provider_id': row['actual_provider_id'], 'upstream_task_id': h.job.id}
    h.client.portal.call(projects._maybe_recover_project_image_task, h.pid, h.task_id, legacy, 1)
    assert not h.history_entry(h.store)['outputs']
    h.store.begin_image_generation(h.pid, 'result', {'taskId': h.task_id, 'count': 1},
                                   base_revision=h.store.canvas(h.pid)['revision'])
    h.client.portal.call(service.scan_once)
    assert not h.history_entry(h.store)['outputs']
    assert all(path.endswith('/usage') for _, path in h.wire)


def test_728_usage_backoff_media_retry_and_single_flight(lost_728, monkeypatch):
    h = lost_728
    monkeypatch.setenv('FIREFLY_GENERATION_DOWNLOAD_RETRY_ATTEMPTS', '1')
    service = SoonReconciler(main)
    h.usage_status = 503
    h.client.portal.call(service.scan_once)
    h.client.portal.call(service.scan_once)
    assert len(h.wire) == 1
    h.usage_status = 200
    h.media_status = 502
    monkeypatch.setattr(soon_reconciliation, 'PAGE_BUDGET', 1)
    service = SoonReconciler(main)

    async def concurrent():
        await asyncio.gather(service.scan_once(), service.scan_once())

    h.client.portal.call(concurrent)
    assert h.pages == [1] and all(path.endswith('/usage') for _, path in h.wire)
    h.client.portal.call(concurrent)
    assert h.pages == [1, 2] and any(path.startswith('/r/') for _, path in h.wire)
    assert not h.history_entry(h.store)['outputs']
    h.media_status = 200
    monkeypatch.setattr(soon_reconciliation, 'PAGE_BUDGET', 2)
    h.client.portal.call(service.scan_once)
    assert len(h.history_entry(h.store)['outputs']) == 1
    assert sum(path.startswith('/v1/images/tasks/') for _, path in h.wire) == 2


def test_728_background_guard_and_missing_key_never_start(matrix_730, monkeypatch):
    h = matrix_730
    service = SoonReconciler(main)
    monkeypatch.setattr(main, 'provider_env_key_value', lambda _: '')
    assert h.client.portal.call(service.start) is None
    h.client.portal.call(service.scan_once)
    assert not service.positions
    monkeypatch.setattr(main, 'provider_env_key_value', lambda _: 'offline-fixture')
    assert h.client.portal.call(service.start) is None
    assert not h.server.attempts and not h.server.unrouted


def test_728_upstream_already_archived_during_task_get(lost_728, monkeypatch):
    h = lost_728
    route = h.server._route

    async def concurrent_archive(method, url, *args):
        if url.path.startswith('/v1/images/tasks/'):
            item = h.store.import_media(h.pid, h.job.png, 'prior.png', 'image/png', {})
            with h.store._lock:
                opened = h.store.canvas(h.pid)
                h.store._commit_history_only_result_download(h.pid, opened, h.history_entry(h.store),
                    [{'asset_id': item['asset_id'], 'kind': 'image', 'output_id': 'output-' + 'a'*32,
                      'upstream_task_id': h.job.id}], {})
        return await route(method, url, *args)

    monkeypatch.setattr(h.server, '_route', concurrent_archive)
    h.client.portal.call(SoonReconciler(main).scan_once)
    output, = h.history_entry(h.store)['outputs']
    assert output['output_id'] == 'output-' + 'a'*32
    assert not any(node.get('images') for node in h.store.canvas(h.pid)['nodes'] if node['id'] == 'result')
