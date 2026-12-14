"""#571: compare actual adapter/HTTPX request bytes to the pre-extraction wire contract."""
from __future__ import annotations

import asyncio
from base64 import b64decode
from dataclasses import dataclass, field
import errno
import importlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


BOUNDARY = b'qa571-wire-test-boundary'
AUTH = 'qa571-fixture-not-a-secret'
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFUlEQVR4nGNM4ZFvYGBgYGACESAMABBrARPGq5DrAAAAAElFTkSuQmCC'
MASK_PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFUlEQVR4nGNkYGD4z8DAwMAEIkAYAA4oAQOSwUJsAAAAAElFTkSuQmCC'
FILES = {'reference.png': b64decode(PNG), 'mask.png': b64decode(MASK_PNG)}
GEN, EDIT = '/v1/images/generations', '/v1/images/edits'
GENERIC_MODEL, GPT2, H3 = 'qa571-unlisted-image', 'gpt-image-2', 'MiniMax-H3-Image'
PROMPT = 'QA571 wire 绘制'
WIRE_HOST, SOON_HOST, H3_HOST = 'wire.qa571.invalid', 'api.soonstudio.ai', 'api.minimax.cn'
JSON_TYPE = 'application/json'
MULTIPART_TYPE = 'multipart/form-data; boundary=' + BOUNDARY.decode('ascii')


def _wire_provider_571(id_, host, models, mode, protocol='openai'):
    return {'id': id_, 'name': id_, 'base_url': f'https://{host}/v1', 'enabled': True,
            'protocol': protocol, 'image_request_mode': mode, 'image_models': models}


PROVIDERS = {
    host: _wire_provider_571(id_, host, models, mode, protocol) for host, id_, models, mode, protocol in (
        (WIRE_HOST, 'qa571-wire', [GENERIC_MODEL, GPT2], 'openai', 'openai'),
        (SOON_HOST, 'qa571-soon', [GPT2], 'openai-json', 'openai'),
        (H3_HOST, 'qa571-minimax', [H3], 'openai', 'minimax'),
    )
}
PROVIDERS[WIRE_HOST]['primary'] = True
PROVIDERS[WIRE_HOST]['model_request_modes'] = {'qa571-unlisted-json': 'openai-json'}
PROVIDERS[WIRE_HOST]['image_models'].append('qa571-unlisted-json')


@dataclass(frozen=True)
class Case:
    name: str
    host: str
    model: str
    prompt: str
    size: str
    path: str
    expected: bytes
    quality: str = ''
    image_parameters: dict = field(default_factory=dict)
    references: tuple = ()
    output_format: str = ''
    progress: bool = False

    @property
    def content_type(self):
        return MULTIPART_TYPE if self.references else JSON_TYPE


def multipart(quality):
    def field_bytes(name, value):
        return b'Content-Disposition: form-data; name="' + name + b'"\r\n\r\n' + value + b'\r\n'

    def file_bytes(name, filename):
        return (b'Content-Disposition: form-data; name="' + name + b'"; filename="' + filename.encode('ascii')
                + b'"\r\nContent-Type: image/png\r\n\r\n' + FILES[filename] + b'\r\n')

    delimiter = b'--' + BOUNDARY
    parts = [field_bytes(b'model', b'qa571-unlisted-image'), field_bytes(b'prompt', PROMPT.encode()),
             field_bytes(b'size', b'1024x768')]
    if quality == 'high':
        parts.append(field_bytes(b'quality', b'high'))
    parts += [file_bytes(b'image', 'reference.png'), file_bytes(b'mask', 'mask.png')]
    return b''.join(delimiter + b'\r\n' + part for part in parts) + delimiter + b'--\r\n'


def _cases_571():
    refs = ({'url': '/output/reference.png'}, {'url': '/output/mask.png', 'role': 'mask'})
    for label, quality in [('omitted', ''), ('auto', 'auto'), ('high', 'high')]:
        ordinary = ('{"model":"qa571-unlisted-image","prompt":"QA571 wire 绘制","size":"1024x768",'
                    '"response_format":"url","n":1').encode('utf-8')
        compat = ('{"model":"qa571-unlisted-json","prompt":"QA571 wire 绘制","size":"1024x768",'
                  '"extra_body":{"response_format":"url"}}').encode('utf-8')
        soon = (b'{"model":"gpt-image-2","prompt":"QA571 Soon same prompt","size":"2048x2048",'
                b'"response_format":"url","n":1}')
        yield Case(f'openai-{label}', WIRE_HOST, GENERIC_MODEL, PROMPT, '1024x768', GEN,
                   ordinary + (b',"quality":"high"}' if label == 'high' else b'}'), quality)
        yield Case(f'compat-json-{label}', WIRE_HOST, 'qa571-unlisted-json', PROMPT, '1024x768', GEN, compat, quality)
        yield Case(f'soon-{label}', SOON_HOST, GPT2, 'QA571 Soon same prompt', '2048x2048', GEN + '?async=true',
                   soon, quality, {'resolution': '2k', 'aspect_ratio': '1:1'})
        yield Case(f'multipart-{label}', WIRE_HOST, GENERIC_MODEL, PROMPT, '1024x768', EDIT,
                   multipart(quality), quality, references=refs)
    yield Case('multipart-progress', WIRE_HOST, GENERIC_MODEL, PROMPT, '1024x768', EDIT,
               multipart(''), references=refs, progress=True)
    yield Case('gpt2-clamp', WIRE_HOST, GPT2, 'QA571 trigger subject', '4096x4096', GEN,
               b'{"model":"gpt-image-2","prompt":"QA571 trigger subject","size":"2880x2880"}')
    for label, output in [('omitted', ''), ('jpeg', 'jpeg'), ('webp', 'webp')]:
        expected = (b'{"model":"MiniMax-H3-Image","prompt":"QA571 MiniMax same prompt","n":1,"size":"auto",'
                    b'"area":"2K","output_format":"' + (output or 'png').encode('ascii') +
                    b'","response_format":"url","aspect_ratio":"1:1"}')
        yield Case(f'minimax-{label}', H3_HOST, H3, 'QA571 MiniMax same prompt', '2048x2048', GEN,
                   expected, image_parameters={'resolution': '2k', 'aspect_ratio': '1:1'}, output_format=output)


def _child_environment_571(private):
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMDRIVE',
                                     'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'LD_LIBRARY_PATH') if k in os.environ}
    for key, sub in {'HOME': 'home', 'USERPROFILE': 'home', 'APPDATA': 'roaming', 'LOCALAPPDATA': 'local',
                     'TEMP': 'tmp', 'TMP': 'tmp', 'TMPDIR': 'tmp', 'FIREFLY_RUNTIME_ROOT': 'runtime',
                     'FIREFLY_PROJECTS_ROOT': 'projects'}.items():
        folder = private / sub
        folder.mkdir(exist_ok=True)
        env[key] = str(folder)
    return dict(env, NO_PROXY='*', FIREFLY_TEST_MODE='1', API_PROVIDER_QA571_WIRE_KEY='qa571-fixture-not-a-secret',
                API_PROVIDER_QA571_SOON_KEY='qa571-fixture-not-a-secret',
                API_PROVIDER_QA571_MINIMAX_KEY='qa571-fixture-not-a-secret')


if __name__ != '__main__':
    # The isolated probe must install its own audit hook before any third-party imports.
    import pytest

    @pytest.mark.allow_child('python', reason='Run the -I wire probe with its own audit hook, private roots and socketless in-memory transport')
    def test_image_adapter_exact_baseline_wire_571(tmp_path):
        # Isolate the real main import, including its process-global env and app state.
        script = Path(__file__).resolve()
        source = Path(os.environ.get('FIREFLY_WIRE_TEST_REPO', script.parents[1])).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix='wire-571-', dir=tmp_path) as work:
            result = subprocess.run([sys.executable, '-B', '-I', str(script), str(source)],
                                    env=_child_environment_571(Path(work)), cwd=work,
                                    capture_output=True, timeout=60, encoding='utf-8', errors='replace')
        assert result.returncode == 0, result.stdout + result.stderr


def same(actual, expected, label):
    if actual != expected:
        first = next((i for i, (left, right) in enumerate(zip(actual, expected)) if left != right),
                     min(len(actual), len(expected)))
        raise AssertionError(f'{label}: first mismatch at byte {first}; actual {len(actual)}, expected {len(expected)}; '
                             f'actual={actual[max(0, first - 28):first + 80]!r}; '
                             f'expected={expected[max(0, first - 28):first + 80]!r}')


def _assert_request_571(case, raw):
    head, body = raw.split(b'\r\n\r\n', 1)
    request, *lines = head.split(b'\r\n')
    headers = {name.lower(): value.strip() for name, value in (line.split(b':', 1) for line in lines)}
    same(request, f'POST {case.path} HTTP/1.1'.encode('ascii'), case.name + ' request line')
    assert headers[b'host'] == case.host.encode('ascii'), headers
    assert headers[b'authorization'] == f'Bearer {AUTH}'.encode('ascii'), headers
    assert headers[b'content-type'] == case.content_type.encode('ascii'), headers
    assert headers[b'content-length'] == str(len(body)).encode('ascii') and b'transfer-encoding' not in headers, headers
    if case.host == SOON_HOST:
        assert headers[b'x-studio-channel-group'] == b'default'
        assert headers[b'x-studio-request-model'] == case.model.encode('ascii')
    same(body, case.expected, case.name + ' fixture body')


def _configure_571(main, private):
    config = Path(main.API_PROVIDERS_FILE).resolve()
    assert config.is_relative_to(private / 'runtime')
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(list(PROVIDERS.values())), encoding='utf-8')
    by_id = {provider['id']: provider for provider in main.load_api_providers(read_only=True)}
    output = Path(main.OUTPUT_OUTPUT_DIR).resolve()
    assert output.is_relative_to(private)
    output.mkdir(parents=True, exist_ok=True)
    for name, content in FILES.items():
        (output / name).write_bytes(content)
        assert Path(main.output_file_from_url(f'/output/{name}')).resolve() == output / name
    by_host = {host: by_id[config['id']] for host, config in PROVIDERS.items()}
    for host, provider in by_host.items():
        assert provider['base_url'] == PROVIDERS[host]['base_url']
    return by_host


async def _exercise_571(backend, by_host, generation, agent_image_settings):
    for case in _cases_571():
        backend.host = case.host
        backend.streams.clear()
        progress = []
        params = dict(case.image_parameters)
        provider = by_host[case.host]
        if case.host == H3_HOST:
            # Prove the saved-setting mapping without claiming acceptance by the baseline Agent API patch schema.
            settings = {**params, 'model': case.model, 'provider_id': provider['id'], 'routingMode': 'manual'}
            if case.output_format:
                settings['outputFormat'] = case.output_format
            normalized = agent_image_settings.image_settings({'runSettings': settings}, {}, [provider], generation.model_spec_for)
            assert normalized['size'] == case.size and normalized['output_format'] == case.output_format, normalized
            assert all(normalized[key] == value for key, value in params.items()), normalized
            if normalized['output_format']:
                params['output_format'] = normalized['output_format']
        image, _ = await generation.generate_ai_image(
            case.prompt, case.size, case.quality, case.model, list(case.references) or None,
            provider_id=provider['id'], preserve_model=True, lock_model=True, approved_provider=provider,
            image_parameters=params or None,
            progress_callback=(lambda phase, **info: progress.append({'phase': phase, **info})) if case.progress else None,
        )
        assert image['value'] == PNG, image
        assert len(backend.streams) == 1, case.name
        stream = backend.streams[0]
        assert stream.closed and stream.tls == [case.host] and not stream.response
        _assert_request_571(case, b''.join(stream.chunks))
        if case.progress:
            uploaded = sum(map(len, FILES.values()))
            assert {'phase': 'uploading', 'bytes_done': 0, 'bytes_total': uploaded} in progress, progress
            assert {'phase': 'uploading', 'bytes_done': uploaded, 'bytes_total': uploaded} in progress, progress
            assert any(entry['phase'] == 'receiving' and entry.get('bytes_done', 0) > 0 for entry in progress), progress


def _child_571(source):
    private = Path.cwd()
    violations = []
    importing = True
    writable_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    ignored_source_dirs = {'data', 'output', 'assets', 'projects', '.git'}
    tool_roots = (private, Path(sys.base_prefix).resolve(), Path(sys.prefix).resolve())
    tool_roots += tuple(Path(p).resolve() for p in sys.path if Path(p).name == 'site-packages')

    def allowed_read(path):
        if path.is_relative_to(source):
            parts = tuple(part.lower() for part in path.relative_to(source).parts)
            return (not (parts and parts[0] in ignored_source_dirs)
                    and not any(part == '.env' or part.startswith('.env.') for part in parts)
                    and parts != ('api', 'api_key.txt'))
        return any(path.is_relative_to(root) for root in tool_roots)

    def audit(event, args):
        target = None
        if event.startswith('socket.') and event != 'socket.gethostname':
            caller = sys._getframe(2) if event == 'socket.__new__' else None
            if importing and caller and caller.f_globals.get('__name__') == 'urllib3.util.connection' and caller.f_code.co_name == '_has_ipv6':
                # urllib3's IPv6 probe binds a loopback socket; deny it before even creating the socket.
                raise PermissionError('offline test: denied urllib3 IPv6 probe')
            target = event
        elif event in ('subprocess.Popen', 'os.system', 'os.startfile', 'os.exec'):
            target = event
        elif event == 'open' and not isinstance(args[0], int):
            path = Path(os.fsdecode(args[0])).resolve()
            permitted = path.is_relative_to(private) if args[2] & writable_flags else allowed_read(path)
            if not permitted:
                target = path
        elif event in ('os.listdir', 'os.scandir') and args[0] is not None and not isinstance(args[0], int):
            path = Path(os.fsdecode(args[0])).resolve()
            if not allowed_read(path):
                target = path
        elif event in ('os.mkdir', 'os.remove', 'os.rmdir', 'os.rename', 'os.link', 'os.symlink', 'os.chmod', 'os.utime'):
            raw_paths = args[:2] if event in ('os.rename', 'os.link', 'os.symlink') else args[:1]
            paths = [Path(os.fsdecode(p)).resolve() for p in raw_paths]
            if event == 'os.mkdir' and paths == [source / 'static'] and paths[0].is_dir():
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), args[0])
            if not all(path.is_relative_to(private) for path in paths):
                target = paths
        elif event == 'sqlite3.connect':
            raw = os.fsdecode(args[0])
            if raw != ':memory:' and (raw.startswith('file:') or not Path(raw).resolve().is_relative_to(private)):
                target = raw
        if target is not None:
            violations.append((event, str(target)))
            raise PermissionError(f'offline test denied {event}: {target}')

    sys.addaudithook(audit)
    if sys.platform == 'win32':
        import platform
        if hasattr(platform, '_syscmd_ver'):
            # #781: -I skips the #655 guard. A WMI failure in truststore's platform.system()
            # must not fall back to shell ver (which opens NUL before the Popen audit event).
            def in_process_version(system='', release='', version='', supported_platforms=('win32', 'win16', 'dos')):
                if sys.platform not in supported_platforms:
                    return system, release, version
                parts = sys.getwindowsversion()[:3]
                return system or 'Windows', release or '.'.join(map(str, parts[:2])), '.'.join(map(str, parts))

            platform._syscmd_ver = in_process_version
    sys.path.insert(0, str(source))
    import httpcore
    import httpx
    import main
    from app.services import agent_image_settings, generation
    multipart_edit_budget = importlib.import_module('app.services.multipart_edit_budget')

    async def inline_blocking(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    # #589 prepares multipart references off-loop; this socketless single-thread loop proves bytes only.
    multipart_edit_budget.run_blocking_to_completion = inline_blocking
    # #699 builds the shared TLS context on a worker thread; memory streams never read it, so build it up front.
    from app.services import image_transport
    prebuilt_tls = httpx.create_ssl_context()

    async def built_tls_context(*, trust_env=True):
        return prebuilt_tls

    image_transport.shared_tls_context = built_tls_context

    importing = False
    assert Path(main.__file__).resolve() == source / 'main.py'
    assert Path(generation.__file__).resolve() == source / 'app/services/generation.py'
    assert Path(main.RUNTIME_ROOT).resolve() == private / 'runtime'
    assert main.FIREFLY_PROJECT_STORE.root.resolve() == private / 'projects'

    class MemoryStream(httpcore.AsyncNetworkStream):
        def __init__(self, host):
            body = b'{"data":[{"b64_json":"' + PNG.encode('ascii') + b'"}]}'
            self.response = bytearray(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\n'
                                      + f'Content-Length: {len(body)}\r\n\r\n'.encode('ascii') + body)
            self.host = host
            self.tls = []
            self.chunks = []
            self.closed = False

        async def read(self, max_bytes, timeout=None):
            result = bytes(self.response[:max_bytes])
            del self.response[:max_bytes]
            return result

        async def write(self, buffer, timeout=None):
            assert self.tls == [self.host] and not self.closed
            self.chunks.append(bytes(buffer))

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            self.tls.append(server_hostname)
            return self

        async def aclose(self):
            self.closed = True

        def get_extra_info(self, info):
            return False if info == 'is_readable' else None


    class MemoryNetwork(httpcore.AsyncNetworkBackend):
        def __init__(self):
            self.host = None
            self.streams = []

        async def connect_tcp(self, host, port, **kwargs):
            assert host == self.host and host in PROVIDERS and port == 443, (host, port)
            assert not self.streams, 'unexpected retry/additional endpoint'
            stream = MemoryStream(host)
            self.streams.append(stream)
            return stream

        async def connect_unix_socket(self, *args, **kwargs):
            raise AssertionError('unexpected UNIX transport')


    class NoSocketSelector(selectors.SelectSelector):
        def select(self, timeout=None):
            # Windows select rejects an empty set. In-memory traffic needs only timer/ready callbacks.
            assert not self.get_map() and timeout is not None, 'unexpected real I/O or stalled fixture'
            if timeout > 0:
                time.sleep(timeout)
            return []


    class SocketlessLoop(asyncio.SelectorEventLoop):
        def __init__(self):
            super().__init__(selector=NoSocketSelector())

        # Windows socketpair itself opens a loopback TCP connection; this single-thread fixture never needs a self-pipe.
        def _make_self_pipe(self):
            pass

        def _close_self_pipe(self):
            pass

        def _write_to_self(self):
            raise AssertionError('unexpected threaded wakeup')

    by_host = _configure_571(main, private)
    backend = MemoryNetwork()
    boundary_calls = []
    pool_init = httpcore.AsyncConnectionPool.__init__
    multipart_init = httpx._multipart.MultipartStream.__init__

    def memory_pool(pool, *args, **kwargs):
        assert kwargs.get('network_backend') is None and kwargs.get('proxy') is None
        kwargs['network_backend'] = backend
        return pool_init(pool, *args, **kwargs)

    def fixed_multipart(stream, data, files, boundary=None):
        assert boundary in (None, BOUNDARY)
        boundary_calls.append(backend.host)
        return multipart_init(stream, data, files, boundary=BOUNDARY)

    with patch.object(httpcore.AsyncConnectionPool, '__init__', memory_pool), \
         patch.object(httpx._multipart.MultipartStream, '__init__', fixed_multipart), \
         asyncio.Runner(loop_factory=SocketlessLoop) as runner:
        runner.run(_exercise_571(backend, by_host, generation, agent_image_settings))
    # #589 also builds an unsent request per edit to measure Content-Length; the byte checks above cover the sends.
    assert len(boundary_calls) >= 4 and set(boundary_calls) == {WIRE_HOST}, boundary_calls
    if sys.platform == 'win32':
        # #781: exercise the WMI failure even on an idle machine, without relying on shard load.
        with patch.object(platform, '_wmi_query', create=True, side_effect=OSError('WMI unavailable')):
            assert platform.win32_ver()[1]
    assert not violations, violations

    # Synthetic events test the installed hook without ever attempting an out-of-sandbox write.
    denied = [private.parent / 'wire-571-denied.txt']
    if sys.platform == 'win32':
        denied.extend([os.devnull, r'\\.\NUL'])
    for candidate in denied:
        try:
            sys.audit('open', str(candidate), 'w', os.O_WRONLY)
        except PermissionError:
            continue
        raise AssertionError(f'wire probe permitted {candidate}')
    assert violations == [('open', str(Path(candidate).resolve())) for candidate in denied]


if __name__ == '__main__':
    _child_571(Path(sys.argv[1]))
