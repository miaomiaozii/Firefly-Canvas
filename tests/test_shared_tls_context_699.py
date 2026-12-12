"""#699: per-request clients on the server loop share one CA context built off the loop."""
import ast
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socketserver
import ssl
import subprocess
import sys
import threading

import httpx
import pytest

import main
import firefly_generation
from app import core
from app.routers import api_image_task_query, api_project_library as api
from app.services import download_route, generation, image_transport, media

from tests.quiet_server import QuietThreadingHTTPServer, QuietThreadingTCPServer

REPO = Path(__file__).resolve().parents[1]


class _Origin(BaseHTTPRequestHandler):
    # A proxy receives absolute-form targets, so one handler serves as both origin and proxy.
    def _route(self):
        return '/' + self.path.rsplit('/', 1)[-1]

    def _reply(self, status, body=b'', content_type='application/octet-stream'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        self.server.paths.append(self.path)
        self._reply(204 if self._route() == '/cancel' else 404)

    def do_GET(self):
        self.server.paths.append(self.path)
        route = self._route()
        if route == '/status':
            self._reply(200, json.dumps({'status': 'IN_PROGRESS'}).encode(), 'application/json')
        elif route == '/result.bin':
            self._reply(200, b'699-result')
        else:
            self._reply(404)

    def log_message(self, *_args):
        pass


@pytest.fixture
def origin():
    with QuietThreadingHTTPServer(('127.0.0.1', 0), _Origin) as server:
        server.paths = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', server.paths
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def ca_loads(monkeypatch):
    loads = []
    original = ssl.SSLContext.load_verify_locations

    def record(self, *args, **kwargs):
        loads.append(threading.get_ident())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, 'load_verify_locations', record)
    monkeypatch.setattr(image_transport, '_TLS_CONTEXTS', {}, raising=False)
    return loads


@pytest.fixture
def entries(origin, monkeypatch, tmp_path):
    origin, paths = origin
    provider = {'id': 'soon-699', 'base_url': origin}

    async def bound_profile(*_args, **_kwargs):
        return provider, {}, {'cancel': f'{origin}/cancel', 'status': f'{origin}/status', 'result': f'{origin}/status'}

    async def retire(*_args):
        return None

    async def public_target(url, *_label):
        return url, {}, {}

    # Direct mode mounts one transport per origin; each used to load the CA roots again.
    monkeypatch.setattr(api, 'load_upstream_direct', lambda: True)
    monkeypatch.setattr(api, '_bound_image_poll_profile', bound_profile)
    monkeypatch.setattr(api, '_retire_private_image_polls', retire)
    monkeypatch.setattr(api, 'recover_project_image_task', lambda *_a, **_k: ({}, {}))
    monkeypatch.setattr(api, 'provider_identity', lambda *_a, **_k: 'identity')
    monkeypatch.setattr(api, '_soon_url_auto_provider', lambda current, _model: current)
    monkeypatch.setattr(main, 'get_api_provider_required', lambda *_a, **_k: provider)
    monkeypatch.setattr(main, 'api_headers', lambda **_k: {})
    monkeypatch.setattr(main, 'project_store_call', lambda *_a: None)
    monkeypatch.setattr(firefly_generation, 'is_soon_provider', lambda _p: True)
    monkeypatch.setattr(core, 'ensure_public_generation_target', public_target)
    monkeypatch.setattr(generation, 'ensure_public_generation_target', public_target)
    monkeypatch.setattr(generation, 'image_task_url_for_provider', lambda *_a, **_k: f'{origin}/task')

    receipt = {'history_id': 'h699', 'model': 'plain-699', 'task_id': 't699',
               'slots': {'0': {'soon_h3': True, 'task_id': 't699'}}}
    queue = {'project_id': 'p699', 'task_id': 'task-699', 'provider_id': provider['id'], 'model': 'plain-699',
             'provider_identity': 'identity', 'node_id': 'n', 'history_id': 'h699', 'generation': 1}
    timeout = httpx.Timeout(5)

    async def cancel():
        assert await api.cancel_bound_h3_image_requests('p699', provider['id'], receipt) is True

    async def reopen():
        assert await api._reopen_image_poll('p699', provider['id'], 'h699', '0', receipt, manual=True) == ('running', None)

    async def result_link():
        with pytest.raises(api.ResultLinkExpired):
            await api._recover_project_image_result_link(queue, {'id': 'i', 'upstream_task_id': 'up-699'})

    async def agent_download():
        path = tmp_path / 'direct.bin'
        await generation._download_generation_asset(f'{origin}/result.bin', path, timeout)
        assert path.read_bytes() == b'699-result'

    async def proxied_download():
        path = tmp_path / 'proxied.bin'
        with monkeypatch.context() as route:
            route.setattr(download_route, 'direct_then_proxy', lambda _url, _direct, via_proxy: via_proxy(origin))
            await generation._download_generation_asset(f'{origin}/result.bin', path, timeout)
        assert path.read_bytes() == b'699-result'

    async def video_archive():
        with pytest.raises(httpx.HTTPStatusError):
            await generation.archive_project_generated_video('p699', {'type': 'url', 'value': f'{origin}/missing.mp4'}, 0)

    async def video_result_save():
        url = f'{origin}/upstream-video.mp4'
        assert await generation.save_remote_video_to_output(url) == url
        assert paths[-1] == '/upstream-video.mp4'

    async def image_task_query():
        result = await api_image_task_query.query_upstream_image_task(provider, 'up-699', record_history=False)
        assert result['status'] != 'succeeded' and paths[-1] == '/task'

    async def video_reference_frames():
        # Volcengine video submit turns a remote video reference into frames once per task.
        assert await media.video_reference_to_frame_data_urls(f'{origin}/reference.mp4') == []
        assert paths[-1] == '/reference.mp4'

    return {'cancel': cancel, 'reopen': reopen, 'result-link': result_link, 'agent-download': agent_download,
            'proxied-download': proxied_download, 'video-archive': video_archive,
            'video-result-save': video_result_save, 'image-task-query': image_task_query,
            'video-reference-frames': video_reference_frames}


def test_699_server_loop_clients_never_load_ca_roots_on_the_loop(ca_loads, entries):
    # Each client parsed the CA bundle on the loop: 0.33-1.44 s per poll round stalled every request (#699).
    async def run_case():
        for _round in range(2):
            for entry in entries.values():
                await entry()
        return threading.get_ident()

    loop_thread = asyncio.run(run_case())
    assert len(ca_loads) == 1, f'{len(ca_loads)} CA loads, {ca_loads.count(loop_thread)} on the loop thread'
    assert ca_loads[0] != loop_thread


@pytest.mark.parametrize('name', ['cancel', 'reopen', 'result-link', 'agent-download', 'proxied-download', 'video-archive',
                                  'video-result-save', 'image-task-query', 'video-reference-frames'])
def test_699_each_entry_uses_the_off_loop_context(ca_loads, entries, name):
    async def run_case():
        await entries[name]()
        return threading.get_ident()

    loop_thread = asyncio.run(run_case())
    assert len(ca_loads) == 1, f'{len(ca_loads)} CA loads, {ca_loads.count(loop_thread)} on the loop thread'
    assert ca_loads[0] != loop_thread


def test_699_caller_verify_is_not_replaced(ca_loads):
    async def build():
        async with image_transport.create_image_transport_client(
                target_url='https://custom-ca.invalid/v1', direct=True, verify=False, trust_env=False) as client:
            return [transport._pool._ssl_context for transport in [client._transport, *client._mounts.values()]]

    contexts = asyncio.run(build())
    assert len(contexts) == 2 and all(c.verify_mode == ssl.CERT_NONE and not c.check_hostname for c in contexts)
    assert ca_loads == []


class _Capture(socketserver.StreamRequestHandler):
    # Raw bytes rather than a parsed request: the paid submit must reach the wire byte-for-byte unchanged.
    def handle(self):
        head = b''
        while not head.endswith(b'\r\n\r\n'):
            line = self.rfile.readline()
            if not line:
                return
            head += line
        fields = (line.partition(b':') for line in head.split(b'\r\n')[1:])
        length = next((int(value) for name, _, value in fields if name.strip().lower() == b'content-length'), 0)
        self.server.requests.append(head + self.rfile.read(length))
        body = b'{"error": {"message": "stub-699 rejects the submit"}}'
        self.wfile.write(b'HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n'
                         b'Content-Length: %d\r\nConnection: close\r\n\r\n%s' % (len(body), body))


@contextmanager
def _capture_server():
    with QuietThreadingTCPServer(('127.0.0.1', 0), _Capture) as server:
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(params=['direct', 'env-proxy'])
def image_submit(request, monkeypatch):
    """The paid OpenAI-compatible submit (#553 path); the proxy route comes from HTTP_PROXY like a user's system proxy."""
    direct = request.param == 'direct'
    with _capture_server() as origin, _capture_server() as proxy:
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'):
            monkeypatch.delenv(name, raising=False)
            monkeypatch.delenv(name.lower(), raising=False)
        monkeypatch.setenv('HTTP_PROXY', f'http://127.0.0.1:{proxy.server_address[1]}')
        monkeypatch.setattr(generation, 'load_upstream_direct', lambda: direct)
        monkeypatch.setattr(main, 'provider_env_key_value', lambda _provider_id: 'offline-699-key')
        provider = {'id': 'paid-submit-699', 'name': 'Paid submit stub', 'enabled': True, 'protocol': 'openai',
                    'base_url': f'http://127.0.0.1:{origin.server_address[1]}/v1', 'models': ['stub-image-699']}

        async def submit():
            with pytest.raises(Exception, match='stub-699 rejects the submit'):
                await generation._generate_ai_image_impl('Synthetic paid submit', '1024x1024', 'auto', 'stub-image-699',
                                                         provider_id=provider['id'], approved_provider=provider)

        yield submit, (origin if direct else proxy).requests, (proxy if direct else origin).requests


def test_699_image_submit_loads_ca_roots_off_the_loop(ca_loads, image_submit):
    # #553 under load: the submit client's five on-loop CA loads (3.7-8 s) consumed the whole 4 s generation deadline.
    submit, requests, bypassed = image_submit

    async def run_case():
        await submit()
        await submit()
        return threading.get_ident()

    loop_thread = asyncio.run(run_case())
    assert len(requests) == 2 and bypassed == []
    assert len(ca_loads) == 1, f'{len(ca_loads)} CA loads, {ca_loads.count(loop_thread)} on the loop thread'
    assert ca_loads[0] != loop_thread


def _transports(client):
    return [client._transport, *(t for t in client._mounts.values() if t is not None)]


def _client_shape(client):
    def pool(transport):
        return type(transport).__name__, type(transport._pool).__name__, str(getattr(transport._pool, '_proxy_url', ''))
    return {'type': type(client).__name__, 'timeout': repr(client.timeout), 'trust_env': client._trust_env,
            'follow_redirects': client.follow_redirects, 'headers': sorted(client.headers.multi_items()),
            'transport': pool(client._transport),
            'mounts': sorted((pattern.pattern, pool(t) if t is not None else None) for pattern, t in client._mounts.items())}


def test_699_image_submit_wire_is_unchanged(monkeypatch, image_submit):
    """Only the TLS context source changes: CA choice, proxy route, timeouts and request bytes stay httpx's defaults."""
    submit, requests, bypassed = image_submit
    clients = []
    original_init = httpx.AsyncClient.__init__

    def record(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        clients.append(self)

    monkeypatch.setattr(httpx.AsyncClient, '__init__', record)

    def observe():
        requests.clear()
        clients.clear()
        asyncio.run(submit())
        contexts = [t._pool._ssl_context for client in clients for t in _transports(client)]
        return list(requests), [_client_shape(client) for client in clients], contexts

    shared_wire, shared_shape, shared_contexts = observe()
    shared = asyncio.run(image_transport.shared_tls_context())
    with monkeypatch.context() as default:
        async def httpx_default(*, trust_env=True):
            return True
        default.setattr(image_transport, 'shared_tls_context', httpx_default)
        default_wire, default_shape, default_contexts = observe()

    assert len(shared_wire) == 1 and bypassed == []
    assert shared_wire == default_wire
    assert shared_shape == default_shape
    assert len(shared_contexts) >= 2 and all(context is shared for context in shared_contexts)
    assert len({id(context) for context in default_contexts}) == len(default_contexts)


_CLIENT_FACTORIES = {'AsyncClient', 'create_image_transport_client', '_create_image_transport_client',
                     'create_upstream_async_client', '_create_upstream_async_client'}
# Built once per user action (connection test, model list, chat, OCR, asset registration), not per generation
# task; moving these onto the shared context is a separate ticket.
_USER_ACTION_CLIENTS = {
    'app/routers/api_asset_library.py': {'submit_apimart_avatar_asset', 'check_apimart_avatar_task',
                                         'submit_volcengine_avatar_asset', 'check_volcengine_avatar_task',
                                         'register_asset_library_avatar'},
    'app/routers/api_canvas_llm.py': {'canvas_llm'},
    'app/routers/api_chat_media.py': {'_resolve_media_path'},
    'app/routers/api_local_assets.py': {'import_local_assets_from_urls'},
    'app/routers/api_ocr.py': {'_fetch_http_bytes'},
    'app/routers/api_providers.py': {'comfyui_test_connection', '_test_provider_connection', '_probe_async_endpoint',
                                     'fetch_models_from_upstream'},
    'app/routers/api_runninghub.py': {'runninghub_app_info'},
    'app/services/conversation.py': {'codex_prepare_local_media', 'decide_chat_agent_action', 'build_chat_text_reply'},
    'app/services/generation.py': {'submit_volcengine_avatar_asset', 'check_volcengine_avatar_task',
                                   'submit_apimart_avatar_asset', 'check_apimart_avatar_task',
                                   'caption_image_with_provider'},
    'app/services/providers.py': {'fetch_runninghub_llm_models', 'fetch_models_from_upstream',
                                  'fetch_runninghub_model_registry'},
}


def _client_calls(tree):
    found, stack = [], []

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            stack.append(node)
            self.generic_visit(node)
            stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
            if name in _CLIENT_FACTORIES and stack:
                found.append((stack[-1], stack[0], node))
            self.generic_visit(node)

    Visitor().visit(tree)
    return found


def _imports_shared_context(node):
    return any(isinstance(child, ast.ImportFrom) and any(alias.name == 'shared_tls_context' for alias in child.names)
               for child in ast.walk(node))


def _literal_keyword(call, name, default):
    return next((ast.literal_eval(keyword.value) for keyword in call.keywords if keyword.arg == name), default)


def _context_calls(verify, outermost):
    sources = [verify]
    if isinstance(verify, ast.Name):
        sources = [node.value for node in ast.walk(outermost) if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == verify.id for target in node.targets)]
    return [node for source in sources for node in ast.walk(source)
            if isinstance(node, ast.Call) and getattr(node.func, 'id', '') == 'shared_tls_context']


def test_699_per_task_clients_take_the_shared_context():
    """Every per-task client (submit, poll, result download, archive) passes the shared context as ``verify``."""
    missing, mismatched, exempt_seen = [], [], set()
    sources = [*REPO.glob('app/**/*.py'), REPO / 'main.py', REPO / 'firefly_generation.py']
    for path in sorted(sources):
        rel = path.relative_to(REPO).as_posix()
        if rel in {'app/services/image_transport.py', 'app/services/upstream_http.py'}:
            continue  # the factories themselves
        text = path.read_text(encoding='utf-8')
        tree = ast.parse(text)
        module_import = any(_imports_shared_context(node) for node in tree.body if isinstance(node, ast.ImportFrom))
        for function, outermost, call in _client_calls(tree):
            if function.name in _USER_ACTION_CLIENTS.get(rel, ()):
                exempt_seen.add((rel, function.name))
                continue
            verify = next((keyword.value for keyword in call.keywords if keyword.arg == 'verify'), None)
            params = {arg.arg for arg in (*function.args.args, *function.args.kwonlyargs)}
            wrapper = isinstance(verify, ast.Name) and verify.id in params
            # Generation adapters import it locally (tests exec their bodies), so the binding is checked too.
            shared = ('shared_tls_context(' in ast.get_source_segment(text, outermost)
                      and (module_import or _imports_shared_context(outermost)))
            if verify is None or not (wrapper or shared):
                missing.append(f'{rel}:{call.lineno} {function.name}')
            elif not wrapper:
                # The context's trust_env picks SSL_CERT_FILE/SSL_CERT_DIR; it must match the client's own.
                client_env = _literal_keyword(call, 'trust_env', True)
                if any(_literal_keyword(context, 'trust_env', True) != client_env
                       for context in _context_calls(verify, outermost)):
                    mismatched.append(f'{rel}:{call.lineno} {function.name}')
    assert missing == []
    assert mismatched == [], 'CA source of the shared context differs from the client trust_env'
    listed = {(rel, name) for rel, names in _USER_ACTION_CLIENTS.items() for name in names}
    assert listed - exempt_seen == set(), 'stale user-action entries'


@pytest.mark.slow
def test_699_first_context_is_built_after_main_injects_the_system_trust_store():
    # Enterprise TLS interception relies on main.py swapping in truststore before any context exists.
    probe = (
        'import asyncio, ssl\n'
        'from app.services import image_transport, result_downloads, agent_model_capabilities\n'
        'from app.routers import api_project_library\n'
        'assert image_transport._TLS_CONTEXTS == {}, "context built at import"\n'
        'import main, truststore\n'
        'assert ssl.SSLContext is truststore.SSLContext\n'
        'assert image_transport._TLS_CONTEXTS == {}, "context built while importing main"\n'
        'contexts = [asyncio.run(image_transport.shared_tls_context(trust_env=t)) for t in (True, False, True)]\n'
        'assert all(isinstance(c, truststore.SSLContext) for c in contexts), contexts\n'
        'assert contexts[0] is contexts[2]\n'
        'print("ok")\n'
    )
    env = {key: value for key, value in os.environ.items() if key not in ('SSL_CERT_FILE', 'SSL_CERT_DIR')}
    env['PYTHONIOENCODING'] = 'utf-8'
    done = subprocess.run([sys.executable, '-B', '-c', probe], cwd=REPO, env=env, capture_output=True,
                          text=True, encoding='utf-8', errors='replace', timeout=120)
    assert done.returncode == 0 and done.stdout.strip().endswith('ok'), done.stdout[-2000:] + done.stderr[-4000:]
