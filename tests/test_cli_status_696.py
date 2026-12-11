import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from app.routers import api_codex, api_gemini_cli


@asynccontextmanager
async def cli_status_client_696():
    app = FastAPI()
    app.include_router(api_codex.router)
    app.include_router(api_gemini_cli.router)
    origin = 'http://127.0.0.1:3696'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin,
                                 headers={'Origin': origin}) as client:
        yield client


def test_cli_status_696_coalesces_concurrent_antigravity_probes_and_reuses_fresh_result(monkeypatch):
    async def check():
        calls = Counter()
        started = asyncio.Event()
        release = asyncio.Event()

        async def spawn(exe, *args, **kwargs):
            calls[args] += 1

            async def communicate():
                if args == ('models',):
                    started.set()
                    await release.wait()
                return b'offline CLI', b''

            return SimpleNamespace(returncode=0, communicate=communicate)

        monkeypatch.setattr(main, 'gemini_cli_executable', lambda: 'agy.exe')
        monkeypatch.setattr(main, 'codex_cli_executable', lambda: '')
        monkeypatch.setattr(main, 'gpt_image_2_skill_executable', lambda: '')
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
        async with cli_status_client_696() as client:
            endpoint = '/api/gemini-cli/status'
            first = asyncio.create_task(client.get(endpoint))
            await asyncio.wait_for(started.wait(), 5)
            others = [asyncio.create_task(client.get(endpoint)) for _ in range(9)]
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            try:
                codex = await asyncio.wait_for(client.get('/api/codex/status'), 1)
                assert codex.status_code == 200 and codex.json()['installed'] is False
            finally:
                release.set()
                responses = await asyncio.gather(*others)
            cached = await client.get(endpoint)

        assert calls == {('--version',): 1, ('models',): 1}
        assert all(response.status_code == 200 and response.json() == cached.json() for response in responses)
        assert cached.json()['probe_status'] == 'checked'
        assert cached.json()['logged_in'] is True

    asyncio.run(check())


def test_cli_status_696_timeout_is_not_logged_out_and_retry_can_check_again(monkeypatch):
    async def check():
        attempts = 0
        timed_out = SimpleNamespace(returncode=None, communicate=AsyncMock(side_effect=TimeoutError),
                                    kill=Mock(), wait=AsyncMock(return_value=1))

        async def spawn(exe, *args, **kwargs):
            nonlocal attempts
            if args == ('--version',):
                return SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b'Version 1', b'')))
            assert args == ('models',)
            attempts += 1
            if attempts == 1:
                return timed_out
            return SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(b'', b'offline logged out')))

        monkeypatch.setattr(main, 'gemini_cli_executable', lambda: 'agy.exe')
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
        async with cli_status_client_696() as client:
            first = await client.get('/api/gemini-cli/status')
            assert first.status_code == 200
            assert first.json()['probe_status'] == 'timeout'
            assert first.json().get('logged_in') is None
            assert first.json()['last_checked'] is None
            timed_out.kill.assert_called_once_with()
            timed_out.wait.assert_awaited_once_with()
            retry = await client.get('/api/gemini-cli/status')
            assert retry.status_code == 200
            assert retry.json()['probe_status'] == 'checked'
            assert retry.json()['logged_in'] is False
            assert '未登录' in retry.json()['message']
        assert attempts == 2

    asyncio.run(check())


def test_cli_status_696_expired_success_is_labelled_last_value_after_timeout(monkeypatch):
    from app.services import cli_status

    async def check():
        probes = AsyncMock(side_effect=[
            {'installed': True, 'logged_in': True, 'version': 'fixture'},
            {'installed': True, 'logged_in': None, 'probe_status': 'timeout'},
            {'installed': True, 'logged_in': False},
        ])
        now = [30.0]
        monkeypatch.setattr(cli_status, 'monotonic', lambda: now[0])
        monkeypatch.setattr(main, 'codex_status_core', probes)
        async with cli_status_client_696() as client:
            fresh = (await client.get('/api/codex/status')).json()
            assert fresh['logged_in'] is True and fresh['probe_status'] == 'checked'
            now[0] += cli_status.CLI_STATUS_TTL_SECONDS + 1
            timeout = (await client.get('/api/codex/status')).json()
            assert timeout['probe_status'] == 'timeout' and timeout['logged_in'] is None
            assert timeout['last_checked'] == fresh
            retry = (await client.get('/api/codex/status')).json()
            assert retry['probe_status'] == 'checked' and retry['logged_in'] is False
            assert 'last_checked' not in retry
        assert probes.await_count == 3

    asyncio.run(check())


def test_project_entry_disabled_cli_status_never_invokes_real_cores_696(tmp_path, monkeypatch):
    from tests import project_entry_server

    origin = 'http://127.0.0.1'
    app = FastAPI()
    app.include_router(api_codex.router)
    app.include_router(api_gemini_cli.router)
    real_probe = AsyncMock(return_value={'installed': True, 'logged_in': True})
    for name in ('codex_status', 'gemini_cli_status', 'codex_status_core', 'gemini_cli_status_core',
                 'app', 'FIREFLY_PROJECT_STORE'):
        monkeypatch.setattr(main, name, getattr(main, name))
    monkeypatch.setattr(main, 'app', app)
    monkeypatch.setattr(main, 'codex_status_core', real_probe)
    monkeypatch.setattr(main, 'gemini_cli_status_core', real_probe)
    monkeypatch.setattr(project_entry_server, 'ProjectStore', Mock())
    monkeypatch.setenv('FIREFLY_TEST_PROJECT_ROOT', str(tmp_path))
    monkeypatch.setenv('FIREFLY_TEST_DISABLE_CLI_PROBES', '1')
    payloads = []

    def request_instead_of_listening(server_app, **kwargs):
        with TestClient(server_app, base_url=origin, headers={'Origin': origin}) as client:
            for endpoint in ('/api/codex/status', '/api/gemini-cli/status'):
                response = client.get(endpoint)
                assert response.status_code == 200
                payloads.append(response.json())

    monkeypatch.setattr(project_entry_server.uvicorn, 'run', request_instead_of_listening)
    project_entry_server.run()
    real_probe.assert_not_awaited()
    assert [payload['installed'] for payload in payloads] == [False, False]
    assert all(payload['message'] == '隔离测试未启用 CLI 探测' for payload in payloads)
