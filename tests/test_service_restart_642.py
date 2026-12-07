import asyncio
from threading import Lock
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from app import core
from app.services import agent_host, result_downloads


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


def test_restart_preflight_counts_live_work_and_post_rechecks(monkeypatch):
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
    store = Mock(root='private-642-projects')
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


def test_idle_launch_has_no_confirmation_and_failed_signal_can_retry(monkeypatch):
    callback = Mock(side_effect=[OSError('internal scoped launcher error'), None])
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
