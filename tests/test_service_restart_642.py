import asyncio
import errno
import json
import os
from pathlib import Path
from threading import Event, Lock
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from app import core
from app.services import agent_host, result_downloads
from firefly_projects import ProjectShutdownPending, ProjectStore


BASE = 'http://127.0.0.1:3247'
PREFLIGHT = '/api/service/restart/preflight'
RESTART = '/api/service/restart'
ORIGIN = {'Origin': BASE}


def restart_test_client(peer='127.0.0.1'):
    return TestClient(main.app, base_url=BASE, client=(peer, 51111))


@pytest.mark.parametrize('headers', [
    {}, {'Referer': BASE + '/'}, {'Origin': 'null'}, {'Origin': 'http://127.0.0.1:9999'},
    {'Origin': BASE + '/foo'}, {'Host': 'example.test:3247', 'Origin': 'http://example.test:3247'},
    {'Host': '127.0.0.1:bad', 'Origin': 'http://127.0.0.1:bad'},
    {'Origin': BASE, 'Sec-Fetch-Site': 'cross-site'},
    [('Origin', BASE), ('Origin', BASE)],
])
def test_restart_rejects_requests_without_an_exact_local_origin(headers):
    response = restart_test_client().post(RESTART, headers=headers, json={'confirmed': True})
    assert response.status_code == 403
    assert response.json()['detail'] == core.SAME_ORIGIN_DETAIL


def test_remote_peer_and_cross_origin_preflight_are_rejected():
    assert restart_test_client('192.0.2.7').get(PREFLIGHT, headers=ORIGIN).status_code == 403
    assert restart_test_client('192.0.2.7').post(RESTART, headers=ORIGIN, json={'confirmed': True}).status_code == 403
    assert restart_test_client().get(PREFLIGHT, headers={'Origin': 'https://example.test'}).status_code == 403
    assert restart_test_client().get(PREFLIGHT, headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403


def test_restart_preflight_counts_live_work_and_post_rechecks(monkeypatch, tmp_path):
    callback = Mock()
    monkeypatch.delenv('FIREFLY_TEST_MODE', raising=False)
    monkeypatch.setattr(main.app.state, 'restart_service', callback, raising=False)
    monkeypatch.setattr(main.app.state, 'service_restart_pending', False, raising=False)
    monkeypatch.setattr(main.app.state, 'service_uploads', {object()}, raising=False)
    monkeypatch.setattr(core, 'CANVAS_TASKS', {
        'g1': {'type': 'project-online-image', 'status': 'queued'},
        'g2': {'type': 'project-online-video', 'status': 'running'},
        'g3': {'type': 'project-online-video', 'status': 'succeeded'},
    })
    monkeypatch.setattr(core, 'PROJECT_AGENT_TASKS', {
        'a1': {'status': 'queued'}, 'a2': {'status': 'failed'},
    })
    monkeypatch.setattr(core, 'PROJECT_MEDIA_IMPORT_TASKS', {
        'u1': {'status': 'pending'}, 'u2': {'status': 'running'}, 'u3': {'status': 'succeeded'},
    })
    monkeypatch.setattr(agent_host.agent_host_manager, 'snapshot_sessions', AsyncMock(return_value=[
        {'status': 'busy'}, {'status': 'waiting_confirm'}, {'status': 'running'},
    ]))
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    queue = Mock(guard=Lock(), store=store, active={object(): object()})
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(result_downloads, '_instances', {str(store.root): queue})
    counts = {'generation': 2, 'retrieval': 1, 'agent': 3, 'upload': 3}
    client = restart_test_client()
    response = client.get(PREFLIGHT)
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.json() == {'supported': True, 'counts': counts}
    callback.assert_not_called()
    rejected = client.post(RESTART, headers=ORIGIN, json={'confirmed': False})
    assert rejected.status_code == 409
    assert rejected.json() == {'detail': {'code': 'RESTART_CONFIRMATION_REQUIRED', 'counts': counts}}
    callback.assert_not_called()
    accepted = client.post(RESTART, headers=ORIGIN, json={'confirmed': True})
    assert accepted.status_code == 202
    assert accepted.json() == {'accepted': True}
    duplicate = client.post(RESTART, headers=ORIGIN, json={'confirmed': True})
    assert duplicate.status_code == 409
    assert duplicate.json() == {'detail': {'code': 'RESTART_IN_PROGRESS'}}
    callback.assert_called_once_with()


def test_idle_launch_has_no_confirmation_and_failed_signal_can_retry(monkeypatch, tmp_path):
    callback = Mock(side_effect=[OSError('internal scoped launcher error'), None])
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', ProjectStore(tmp_path / 'projects', snapshot_delay=0))
    monkeypatch.delenv('FIREFLY_TEST_MODE', raising=False)
    monkeypatch.setattr(main.app.state, 'restart_service', callback)
    monkeypatch.setattr(main.app.state, 'service_restart_pending', False)
    monkeypatch.setattr(main.app.state, 'service_uploads', set())
    monkeypatch.setattr(core, 'CANVAS_TASKS', {})
    monkeypatch.setattr(core, 'PROJECT_AGENT_TASKS', {})
    monkeypatch.setattr(core, 'PROJECT_MEDIA_IMPORT_TASKS', {})
    monkeypatch.setattr(agent_host.agent_host_manager, 'snapshot_sessions', AsyncMock(return_value=[]))
    monkeypatch.setattr(result_downloads, '_instances', {})
    client = restart_test_client()
    assert client.get(PREFLIGHT).json()['counts'] == dict.fromkeys(('generation', 'retrieval', 'agent', 'upload'), 0)
    assert result_downloads._instances == {}
    assert client.post(RESTART, headers=ORIGIN, json={'confirmed': 'false'}).status_code == 422
    assert client.post(RESTART, headers=ORIGIN, json={'confirmed': False, 'port': 3247}).status_code == 422
    callback.assert_not_called()
    failed = client.post(RESTART, headers=ORIGIN, json={'confirmed': False})
    assert failed.status_code == 503
    assert failed.json() == {'detail': {'code': 'RESTART_UNAVAILABLE'}}
    assert client.post(RESTART, headers=ORIGIN, json={'confirmed': False}).status_code == 202
    assert callback.call_count == 2


@pytest.fixture
def private_shutdown_650(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0.01)
    callbacks = {'restart': Mock(), 'exit': Mock()}
    monkeypatch.delenv('FIREFLY_TEST_MODE', raising=False)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(main.app.state, 'restart_service', callbacks['restart'])
    monkeypatch.setattr(main.app.state, 'exit_service', callbacks['exit'], raising=False)
    monkeypatch.setattr(main.app.state, 'desktop_control_token', 'private-650-owner', raising=False)
    monkeypatch.setattr(main.app.state, 'service_restart_pending', False)
    monkeypatch.setattr(main.app.state, 'service_save_challenges', {})
    monkeypatch.setattr(core, 'CANVAS_TASKS', {})
    monkeypatch.setattr(core, 'PROJECT_AGENT_TASKS', {})
    monkeypatch.setattr(core, 'PROJECT_MEDIA_IMPORT_TASKS', {})
    monkeypatch.setattr(agent_host.agent_host_manager, 'snapshot_sessions', AsyncMock(return_value=[]))
    monkeypatch.setattr(result_downloads, '_instances', {})
    client = restart_test_client()
    try:
        yield store, callbacks, client
    finally:
        client.close()
        store.close()


@pytest.mark.parametrize('action', ['exit', 'restart'])
def test_shutdown_keeps_failed_revision_and_saves_other_projects(private_shutdown_650, monkeypatch, action):
    store, callbacks, client = private_shutdown_650
    failed, healthy = [store.create_project(name)['id'] for name in ('failed', 'healthy')]
    broken_path = (store.root / failed / 'canvas.json').resolve()
    replace = os.replace

    def disk_unavailable(source, destination):
        if Path(destination).resolve() == broken_path:
            raise OSError(errno.ENOSPC, 'private fault')
        return replace(source, destination)

    def transition(token=None):
        payload = {} if token is None else {'discard_token': token}
        if action == 'restart':
            return client.post(RESTART, json=payload, headers=ORIGIN)
        return client.post(RESTART + '/desktop', json={'action': action, **payload},
                           headers={**ORIGIN, 'X-Firefly-Desktop-Control': 'private-650-owner'})

    def edit(project_id, revision, node_id):
        return store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {'id': node_id}}],
                                     base_revision=revision)

    edit(failed, 0, 'first-edit')
    edit(healthy, 0, 'other-project')
    with monkeypatch.context() as fault:
        fault.setattr(os, 'replace', disk_unavailable)
        denied = transition()
        assert denied.status_code == 409, denied.text
        challenge = denied.json()['detail']
        assert challenge['code'] == 'UNSAVED_PROJECTS' and challenge['count'] == 1
        assert json.loads(broken_path.read_bytes())['revision'] == 0
        assert json.loads((store.root / healthy / 'canvas.json').read_bytes())['revision'] == 1
        callbacks[action].assert_not_called()
        edit(failed, 1, 'concurrent-edit')
        stale = transition(challenge['discard_token'])
        assert stale.status_code == 409, stale.text
        assert stale.json()['detail']['discard_token'] != challenge['discard_token']
        callbacks[action].assert_not_called()
        assert store.save_status(failed)['revision'] == 2

    def observe_handoff():
        cold = json.loads(broken_path.read_bytes())
        assert cold['revision'] == 2
        assert [node['id'] for node in cold['nodes']] == ['first-edit', 'concurrent-edit']

    callbacks[action].side_effect = observe_handoff
    result = transition()
    assert result.status_code == 202, result.text
    callbacks[action].assert_called_once_with()


def test_shutdown_reconfirms_if_a_new_revision_lands_after_the_disk_check(private_shutdown_650, monkeypatch):
    store, callbacks, client = private_shutdown_650
    project_id = store.create_project('private race')['id']
    primary = (store.root / project_id / 'canvas.json').resolve()
    endpoint = RESTART + '/desktop'
    headers = {**ORIGIN, 'X-Firefly-Desktop-Control': 'private-650-owner'}
    replace = os.replace

    def fail_canvas(source, destination):
        if Path(destination).resolve() == primary:
            raise OSError(errno.ENOSPC, 'private fault')
        return replace(source, destination)

    def edit(revision, node_id):
        return store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {'id': node_id}}],
                                     base_revision=revision)

    edit(0, 'first')
    with monkeypatch.context() as fault:
        fault.setattr(os, 'replace', fail_canvas)
        start = client.post(endpoint, headers=headers, json={'action': 'exit'})
        token = start.json()['detail']['discard_token']
        disk_check = store.save_before_shutdown
        inserted = False

        def edit_after_check(deadline):
            nonlocal inserted
            observed = disk_check(deadline)
            if not inserted:
                inserted = True
                edit(1, 'just-after-check')
            return observed

        with monkeypatch.context() as race:
            race.setattr(store, 'save_before_shutdown', edit_after_check)
            stale = client.post(endpoint, headers=headers, json={'action': 'exit', 'discard_token': token})
        assert stale.status_code == 409, stale.text
        assert stale.json()['detail']['code'] == 'UNSAVED_PROJECTS'
        replacement = stale.json()['detail']['discard_token']
        assert replacement != token
        callbacks['exit'].assert_not_called()

        def late_writer_at_handoff():
            with pytest.raises(ProjectShutdownPending):
                edit(2, 'too-late')

        callbacks['exit'].side_effect = late_writer_at_handoff
        accepted = client.post(endpoint, headers=headers, json={'action': 'exit', 'discard_token': replacement})
        assert accepted.status_code == 202, accepted.text
        callbacks['exit'].assert_called_once_with()
        rejected = client.patch(f'/api/project-library/{project_id}/canvas', headers=ORIGIN, json={
            'base_revision': 2, 'mutations': [{'op': 'upsert_node', 'node': {'id': 'also-too-late'}}],
        })
        assert rejected.status_code == 503, rejected.text
        store.close()
        assert json.loads(primary.read_bytes())['revision'] == 0
        assert store.save_status(project_id)['saved'] is False
        assert [node['id'] for node in store.open_project(project_id)['canvas']['nodes']] == ['first', 'just-after-check']


@pytest.mark.parametrize('arrivals', [1, 2])
def test_shutdown_rechecks_a_late_revision_on_a_healthy_disk(private_shutdown_650, monkeypatch, arrivals):
    store, callbacks, client = private_shutdown_650
    project_id = store.create_project('private healthy race')['id']
    primary = store.root / project_id / 'canvas.json'
    disk_check = store.save_before_shutdown
    deadlines = []
    # The reservation, not the background timer, must account for this late write.
    monkeypatch.setattr(store, 'snapshot_delay', 0)

    def edit_after_disk_check(deadline):
        deadlines.append(deadline)
        observed = disk_check(deadline)
        if (check := len(deadlines)) <= arrivals:
            accepted = store.apply_mutations(project_id, [
                {'op': 'upsert_node', 'node': {'id': 'late-healthy', 'x': check}},
            ], base_revision=check - 1)
            assert accepted['revision'] == check
            assert json.loads(primary.read_bytes())['revision'] == check - 1
        return observed

    monkeypatch.setattr(store, 'save_before_shutdown', edit_after_disk_check)

    def observe_handoff():
        cold = json.loads(primary.read_bytes())
        assert cold['revision'] == 1 and cold['nodes'][0]['id'] == 'late-healthy'

    callbacks['exit'].side_effect = observe_handoff
    response = client.post(RESTART + '/desktop', json={'action': 'exit'},
                           headers={**ORIGIN, 'X-Firefly-Desktop-Control': 'private-650-owner'})
    assert len(deadlines) == 2 and deadlines[0] == deadlines[1]
    if arrivals == 1:
        assert response.status_code == 202, response.text
        callbacks['exit'].assert_called_once_with()
    else:
        assert response.status_code == 503 and response.json() == {'detail': {'code': 'SHUTDOWN_CHECK_BUSY'}}
        callbacks['exit'].assert_not_called()
        assert store.save_status(project_id)['save_state'] == 'saving'


def test_shutdown_check_timeout_never_accepts_an_edit_or_triggers_a_late_stop(private_shutdown_650, monkeypatch):
    store, callbacks, _client = private_shutdown_650
    project_id = store.create_project('private slow disk')['id']
    disk_check = store.save_before_shutdown
    entered, release, finished = Event(), Event(), Event()

    def blocked_disk_check(deadline):
        entered.set()
        try:
            assert release.wait(3), 'private fault was not released'
            return disk_check(deadline)
        finally:
            finished.set()

    monkeypatch.setattr(main._r_api_service_restart, '_SAVE_CHECK_TIMEOUT', 0.5)
    monkeypatch.setattr(store, 'save_before_shutdown', blocked_disk_check)

    async def exercise():
        transport = httpx.ASGITransport(app=main.app, client=('127.0.0.1', 51111))
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            async def edit():
                return await client.patch(f'/api/project-library/{project_id}/canvas', headers=ORIGIN, json={
                    'base_revision': 0, 'mutations': [{'op': 'upsert_node', 'node': {'id': 'edit'}}],
                })

            request = asyncio.create_task(client.post(RESTART, headers=ORIGIN, json={'confirmed': True}))
            try:
                assert await asyncio.to_thread(entered.wait, 2), 'private restart did not reach the disk check'
                rejected = await edit()
                assert rejected.status_code == 503, rejected.text
                assert rejected.json()['detail']['code'] == 'SHUTDOWN_WRITE_NOT_ACCEPTED'
                denied = await asyncio.wait_for(request, 2)
                assert denied.status_code == 503, denied.text
                assert denied.json()['detail']['code'] == 'SHUTDOWN_CHECK_BUSY'
            finally:
                release.set()
                await asyncio.gather(request, return_exceptions=True)
                if entered.is_set():
                    assert await asyncio.to_thread(finished.wait, 2)
            callbacks['restart'].assert_not_called()
            accepted = await edit()
            assert accepted.status_code == 200, accepted.text

    asyncio.run(exercise())
    assert store.save_status(project_id)['revision'] == 1


@pytest.mark.parametrize('phase', ['before-save', 'handoff'])
def test_shutdown_tolerates_a_short_library_read_without_retrying_the_request(private_shutdown_650, monkeypatch, phase):
    store, callbacks, _client = private_shutdown_650
    underlying = Lock()
    contended = Event()

    class ObservedLibraryLock:
        def acquire(self, *args, **kwargs):
            accepted = underlying.acquire(*args, **kwargs)
            if not accepted:
                contended.set()
            return accepted

        def release(self):
            underlying.release()

    monkeypatch.setattr(core, 'PROJECT_LIBRARY_SWITCH_LOCK', ObservedLibraryLock())
    if phase == 'before-save':
        underlying.acquire()
    else:
        disk_check = store.save_before_shutdown

        def save_while_read_begins(deadline):
            result = disk_check(deadline)
            underlying.acquire()
            return result

        monkeypatch.setattr(store, 'save_before_shutdown', save_while_read_begins)

    async def exercise():
        transport = httpx.ASGITransport(app=main.app, client=('127.0.0.1', 51111))
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            request = asyncio.create_task(client.post(RESTART, headers=ORIGIN, json={'confirmed': True}))
            try:
                assert await asyncio.to_thread(contended.wait, 2), 'restart did not meet the active library reader'
                callbacks['restart'].assert_not_called()
            finally:
                if underlying.locked():
                    underlying.release()
            response = await asyncio.wait_for(request, 3)
            assert response.status_code == 202, response.text

    asyncio.run(exercise())
    callbacks['restart'].assert_called_once_with()


def test_desktop_stop_requires_the_exact_owner(private_shutdown_650):
    _store, callbacks, client = private_shutdown_650
    for headers in (ORIGIN, {**ORIGIN, 'X-Firefly-Desktop-Control': 'not-the-owner'},
                    {'Origin': 'http://127.0.0.1:9999', 'X-Firefly-Desktop-Control': 'private-650-owner'}):
        response = client.post(RESTART + '/desktop', headers=headers, json={'action': 'exit'})
        assert response.status_code == 403, response.text
    callbacks['exit'].assert_not_called()


def test_preflight_includes_http_upload_until_response(monkeypatch):
    from fastapi import FastAPI, Request, Response
    from app.routers.api_service_restart import ServiceUploadActivity, router

    async def check():
        app = FastAPI()
        app.state.service_uploads = set()
        app.state.restart_project_store = lambda: None
        app.add_middleware(ServiceUploadActivity)
        app.include_router(router)
        read_started, send_response = asyncio.Event(), asyncio.Event()

        @app.post('/api/ai/upload-base64')
        async def upload(request: Request):
            assert await request.body() == b'private-mock-upload'
            read_started.set()
            await send_response.wait()
            return Response(status_code=204)

        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 51111))
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            assert (await client.get(PREFLIGHT)).json()['counts']['upload'] == 0
            request = asyncio.create_task(client.post('/api/ai/upload-base64', content=b'private-mock-upload'))
            try:
                await asyncio.wait_for(read_started.wait(), 5)
                assert (await client.get(PREFLIGHT)).json()['counts']['upload'] == 1
            finally:
                send_response.set()
                response = await request
            assert response.status_code == 204
            assert (await client.get(PREFLIGHT)).json()['counts']['upload'] == 0

    monkeypatch.setattr(core, 'PROJECT_MEDIA_IMPORT_TASKS', {})
    monkeypatch.setattr(agent_host.agent_host_manager, 'snapshot_sessions', AsyncMock(return_value=[]))
    asyncio.run(check())


@pytest.mark.parametrize('mode', ['test', 'console'])
def test_unsupported_launch_never_schedules_restart(monkeypatch, mode):
    callback = Mock()
    if mode == 'test':
        monkeypatch.setenv('FIREFLY_TEST_MODE', '1')
    else:
        monkeypatch.delenv('FIREFLY_TEST_MODE', raising=False)
    monkeypatch.setattr(main.app.state, 'restart_service', callback if mode == 'test' else None, raising=False)
    client = restart_test_client()
    assert client.get(PREFLIGHT).json()['supported'] is False
    response = client.post(RESTART, headers=ORIGIN, json={'confirmed': True})
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'RESTART_UNSUPPORTED'
    callback.assert_not_called()
