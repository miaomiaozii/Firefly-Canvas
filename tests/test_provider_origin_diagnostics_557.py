"""#557 A: diagnostic POSTs bind saved keys to their configured destination."""
import asyncio
import json
import logging
import selectors
import socket
import threading

import httpx
import pytest


_APP_ORIGIN = 'http://127.0.0.1:8765'
_SAVED_BASE = 'https://saved-provider.invalid/v1'
_OTHER_BASE = 'https://new-provider.invalid/v1'
_PROVIDER_ID = 'diagnostic-fixture'
_RH_PROVIDER_ID = 'runninghub-fixture'
_SAVED_KEY = 'fixture-saved-diagnostic-key-557'
_REQUEST_KEY = 'fixture-explicit-diagnostic-key-557'
_MODEL_ID = 'fixture-chat-model'
_DIAGNOSTICS = ('test-connection', 'probe-async', 'fetch-models')
_ADDRESS_CHANGED = '换了地址，请重新填写密钥'


class _NoSocketSelector(selectors.SelectSelector):
    def __init__(self):
        super().__init__()
        self.wake = threading.Event()

    def select(self, timeout=None):
        assert not self.get_map(), 'unexpected real I/O'
        signalled = self.wake.wait(10 if timeout is None else timeout)
        assert timeout is not None or signalled, 'stalled in-memory request'
        self.wake.clear()
        return []


class _SocketlessLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__(selector=_NoSocketSelector())

    # The Windows wakeup socketpair would open loopback TCP. Wake sync
    # FastAPI dependencies with a thread event instead.
    def _make_self_pipe(self):
        pass

    def _close_self_pipe(self):
        pass

    def _write_to_self(self):
        self._selector.wake.set()


def _snapshot_diagnostics_557(root):
    return {path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def post_diagnostic(tmp_path, monkeypatch, caplog):
    network_attempts = []

    def deny_socket(*args, **kwargs):
        network_attempts.append('socket or name-resolution operation')
        pytest.fail('diagnostics must only use the in-memory transports')

    for name in ('socketpair', 'create_connection', 'getaddrinfo', 'getnameinfo',
                 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
        monkeypatch.setattr(socket, name, deny_socket)
    for name in ('__init__', 'connect', 'connect_ex', 'bind', 'listen', 'sendto'):
        monkeypatch.setattr(socket.socket, name, deny_socket)

    with monkeypatch.context() as boot:
        # urllib3 otherwise opens a socket during import to check IPv6 availability.
        boot.setattr(socket, 'has_ipv6', False)
        import main

    providers_file = tmp_path / 'api_providers.json'
    providers_file.write_text(json.dumps([
        {'id': _PROVIDER_ID, 'base_url': _SAVED_BASE, 'protocol': 'openai'},
        {'id': 'volcengine', 'base_url': 'https://saved-ark.invalid/api/v3'},
        {'id': _RH_PROVIDER_ID, 'base_url': 'https://saved-rh.invalid/v1', 'protocol': 'runninghub'},
    ]), encoding='utf-8')
    env_file = tmp_path / '.env'
    env_file.write_text('# private diagnostic test fixture\n', encoding='utf-8')
    settings_file = tmp_path / 'global_settings.json'
    settings_file.write_text('{"upstream_direct": false}', encoding='utf-8')
    monkeypatch.setattr(main, 'API_PROVIDERS_FILE', str(providers_file))
    monkeypatch.setattr(main, 'API_ENV_FILE', str(env_file))
    monkeypatch.setattr(main, 'GLOBAL_SETTINGS_FILE', str(settings_file))
    monkeypatch.delenv('FIREFLY_ALLOWED_HOSTS', raising=False)
    private_keys = {
        main.provider_key_env(_PROVIDER_ID): _SAVED_KEY,
        main.provider_key_env('volcengine'): 'fixture-ark-diagnostic-key-557',
        main.provider_key_env(_RH_PROVIDER_ID): 'fixture-rh-custom-diagnostic-key-557',
        main.provider_key_env('runninghub'): 'fixture-rh-diagnostic-key-557',
        main.runninghub_wallet_key_env(): 'fixture-rh-wallet-diagnostic-key-557',
        main.volcengine_access_key_env(): 'fixture-volc-access-key-557',
        main.volcengine_secret_key_env(): 'fixture-volc-secret-key-557',
    }
    for name, key in private_keys.items():
        monkeypatch.setenv(name, key)
    secrets = (*private_keys.values(), _REQUEST_KEY)
    before = _snapshot_diagnostics_557(tmp_path)
    caplog.set_level(logging.DEBUG)
    asgi = httpx.ASGITransport(app=main.app)
    async_init, sync_init = httpx.AsyncClient.__init__, httpx.Client.__init__

    def post(diagnostic, *, base_url=_SAVED_BASE, api_key='', provider_id=_PROVIDER_ID,
             protocol=None, headers=None, upstream=None, redirect=False, reflect_key=False):
        calls = []
        expected_url, expected_key = upstream or (None, None)

        def upstream_reply(request):
            calls.append(request.url)
            if request.method != 'GET' or request.url != expected_url:
                pytest.fail('unexpected upstream request')
            assert request.headers.get('Authorization') == f'Bearer {expected_key}'
            if redirect:
                return httpx.Response(307, headers={'Location': 'https://redirect-target.invalid/v1'})
            if reflect_key:
                return httpx.Response(400, json={'error': {'message': f'fixture upstream detail: {expected_key}'}})
            if diagnostic == 'probe-async':
                return httpx.Response(400, json={'error': {'message': 'Invalid task ID'}})
            return httpx.Response(200, json={'data': [{'id': _MODEL_ID}]})

        transport = httpx.MockTransport(upstream_reply)

        def mock_options(options):
            # Keep the app's redirect policy; replacing it could hide a regression.
            return {**options, 'transport': transport, 'mounts': None, 'proxy': None, 'trust_env': False}

        def init_async(client, **options):
            return async_init(client, **(options if options.get('transport') is asgi else mock_options(options)))

        def init_sync(client, **options):
            return sync_init(client, **mock_options(options))

        payload = {'base_url': base_url, 'provider_id': provider_id, 'api_key': api_key,
                   'protocol': protocol or ('apimart' if diagnostic == 'probe-async' else 'openai')}

        async def send():
            async with httpx.AsyncClient(transport=asgi, base_url=_APP_ORIGIN, trust_env=False) as client:
                return await client.post(f'/api/providers/{diagnostic}', json=payload,
                                         headers={'Origin': _APP_ORIGIN} if headers is None else headers)

        with monkeypatch.context() as patch, asyncio.Runner(loop_factory=_SocketlessLoop) as runner:
            patch.setattr(httpx.AsyncClient, '__init__', init_async)
            patch.setattr(httpx.Client, '__init__', init_sync)
            response = runner.run(send())

        assert calls == ([expected_url] if upstream else [])
        for secret in secrets:
            assert secret not in response.text
            assert all(secret not in value for _, value in response.headers.multi_items())
            assert secret not in caplog.text
        return response

    yield post
    assert not network_attempts
    assert _snapshot_diagnostics_557(tmp_path) == before, 'diagnostic POST must not write credentials or settings'


def _upstream(diagnostic, base_url, key):
    suffix = 'tasks/healthcheck_probe_do_not_submit' if diagnostic == 'probe-async' else 'models'
    return httpx.URL(f'{base_url}/{suffix}'), key


def _assert_success(diagnostic, response):
    assert response.status_code == 200
    body = response.json()
    if diagnostic != 'fetch-models':
        assert body['ok'] is True
    if diagnostic != 'probe-async':
        assert _MODEL_ID in body['all']


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize(('base_url', 'expected_base'), [
    pytest.param(_SAVED_BASE, _SAVED_BASE, id='exact'),
    pytest.param('HTTPS://SAVED-PROVIDER.INVALID:443/alternate/v1',
                 'https://saved-provider.invalid/alternate/v1', id='path-case-default-port'),
])
def test_matching_origin_allows_saved_key_557(post_diagnostic, diagnostic, base_url, expected_base):
    response = post_diagnostic(diagnostic, base_url=base_url,
                               upstream=_upstream(diagnostic, expected_base, _SAVED_KEY))
    _assert_success(diagnostic, response)


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize('api_key', [pytest.param('', id='saved'), pytest.param(_REQUEST_KEY, id='explicit')])
@pytest.mark.parametrize('headers', [
    pytest.param({}, id='absent'),
    pytest.param({'Referer': f'{_APP_ORIGIN}/settings'}, id='referer-only'),
    pytest.param({'Origin': 'null'}, id='null'),
    pytest.param({'Origin': 'not-an-origin'}, id='malformed'),
    pytest.param({'Origin': f'{_APP_ORIGIN}/settings'}, id='origin-with-path'),
    pytest.param({'Origin': 'http://other-page.invalid:8765'}, id='cross-site'),
])
def test_diagnostics_require_explicit_same_origin_557(post_diagnostic, diagnostic, api_key, headers):
    response = post_diagnostic(diagnostic, api_key=api_key, headers=headers)
    assert response.status_code == 403


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize('base_url', [
    pytest.param(_OTHER_BASE, id='host'),
    pytest.param('https://saved-provider.invalid:444/v1', id='port'),
    pytest.param('http://saved-provider.invalid:443/v1', id='scheme'),
    pytest.param('https://saved-provider.invalid./v1', id='tail-dot'),
])
def test_saved_key_rejects_different_destination_557(post_diagnostic, diagnostic, base_url):
    response = post_diagnostic(diagnostic, base_url=base_url)
    assert response.status_code == 400
    assert response.json()['detail'] == _ADDRESS_CHANGED


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize('base_url', [
    pytest.param('https://saved-provider.invalid:invalid/v1', id='malformed-port'),
    pytest.param('https://fixture-user@saved-provider.invalid/v1', id='userinfo'),
])
def test_saved_key_rejects_invalid_destination_557(post_diagnostic, diagnostic, base_url):
    response = post_diagnostic(diagnostic, base_url=base_url)
    assert response.status_code == 400


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize(('protocol', 'provider_id'), [
    pytest.param('volcengine', '', id='implicit-ark'),
    pytest.param('runninghub', _RH_PROVIDER_ID, id='saved-runninghub-compatible'),
])
def test_protocol_specific_saved_key_cannot_cross_origins_557(post_diagnostic, diagnostic, protocol, provider_id):
    response = post_diagnostic(diagnostic, base_url=_OTHER_BASE, protocol=protocol, provider_id=provider_id)
    assert response.status_code == 400
    assert response.json()['detail'] == _ADDRESS_CHANGED


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
def test_runninghub_without_saved_destination_cannot_use_global_keys_557(post_diagnostic, diagnostic):
    response = post_diagnostic(diagnostic, base_url=_OTHER_BASE, protocol='runninghub', provider_id='')
    assert response.status_code == 400


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
def test_explicit_key_can_use_new_destination_557(post_diagnostic, diagnostic):
    response = post_diagnostic(diagnostic, base_url=_OTHER_BASE, api_key=_REQUEST_KEY,
                               upstream=_upstream(diagnostic, _OTHER_BASE, _REQUEST_KEY))
    _assert_success(diagnostic, response)


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize('api_key', [pytest.param('', id='saved'), pytest.param(_REQUEST_KEY, id='explicit')])
def test_upstream_error_does_not_echo_key_557(post_diagnostic, diagnostic, api_key):
    response = post_diagnostic(diagnostic, api_key=api_key, protocol='apimart', reflect_key=True,
                               upstream=_upstream(diagnostic, _SAVED_BASE, api_key or _SAVED_KEY))
    assert 'fixture upstream detail' in response.text
    if diagnostic == 'fetch-models':
        assert response.status_code == 400
    else:
        assert response.json()['ok'] is False


@pytest.mark.parametrize('diagnostic', _DIAGNOSTICS)
@pytest.mark.parametrize('api_key', [pytest.param('', id='saved'), pytest.param(_REQUEST_KEY, id='explicit')])
def test_diagnostic_does_not_follow_cross_origin_redirect_557(post_diagnostic, diagnostic, api_key):
    response = post_diagnostic(diagnostic, api_key=api_key, redirect=True,
                               upstream=_upstream(diagnostic, _SAVED_BASE, api_key or _SAVED_KEY))
    if response.is_success:
        assert response.json()['ok'] is False
    else:
        assert response.is_client_error or response.is_server_error
