"""#698: native generateContent response through the Browser's durable result-download path."""
import io
import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app import core
from app.services import image_transport
from app.services import result_downloads as rd
from tests.test_result_download_proxy_682 import _restart, _wait
from tests.test_soon_async_edits_590 import _KEY, _PROMPT, _PROVIDER, soon_edits_590  # noqa: F401


_MODEL = 'gemini-nano-banana-3'
_POST = httpx.URL(f'https://api.soonstudio.ai/v1beta/models/{_MODEL}:generateContent')
_HOST = 'result.invalid'
_FIRST_PATH = '/a1.png'
_SECOND_PATH = '/distinct.png'
_FIRST = f'https://{_HOST}{_FIRST_PATH}'
_SECOND = f'https://{_HOST}{_SECOND_PATH}'
_DOWNGRADE = f'http://{_HOST}{_SECOND_PATH}'
_A1 = Path(__file__).with_name('fixtures') / 'native-markdown-698' / 'a1-response.json'
_DIMENSIONS = (1752, 2336)
_CONNECT = socket.socket.connect
_CONNECT_EX = socket.socket.connect_ex
_SOCKETPAIR = socket.socketpair
_CREATE_CLIENT = image_transport.create_image_transport_client


def _png_698(size, color):
    data = io.BytesIO()
    with Image.new('RGB', size, color) as picture:
        picture.save(data, 'PNG')
    return data.getvalue()


class _PngOrigin(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        headers = {key.lower(): value for key, value in self.headers.items()}
        server.hits.append((self.path, headers))
        if self.path == _FIRST_PATH and server.redirect:
            self.send_response(302)
            self.send_header('Location', _DOWNGRADE)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        data = server.images.get(self.path)
        if data is None or server.unavailable:
            self.send_error(503 if server.unavailable else 404)
            return
        span = re.fullmatch(r'bytes=(\d+)-(\d+)', headers.get('range', ''))
        self.send_response(206 if span else 200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('ETag', '"fixture-698"')
        self.send_header('Accept-Ranges', 'bytes')
        if span:
            first, last = map(int, span.groups())
            self.send_header('Content-Range', f'bytes {first}-{last}/{len(data)}')
            data = data[first:last + 1]
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            # The segment probe can close the initial whole GET after reading its headers.
            pass

    def log_message(self, *_args):
        pass


@pytest.fixture
def native_markdown_project_698(soon_edits_590, monkeypatch):
    h = soon_edits_590
    h.provider.update(image_models=[_MODEL], image_model_capabilities={})
    body = json.loads(_A1.read_text(encoding='utf-8'))
    candidate = body['candidates'][0]
    part = candidate['content']['parts'][0]
    h.markdown = part['text']
    h.finish_reason = candidate['finishReason']
    h.rewrite = h.markdown.splitlines()[1].strip()
    origin = ThreadingHTTPServer(('127.0.0.1', 0), _PngOrigin)
    origin.daemon_threads = True
    assert origin.server_port != 3000
    h.origin = origin
    origin.images = {_FIRST_PATH: _png_698(_DIMENSIONS, 'orange'), _SECOND_PATH: _png_698((1024, 1024), 'navy')}
    origin.hits = []
    origin.unavailable = False
    origin.redirect = False
    h.resolved = []
    self_pipe_scope = threading.local()

    def receive(request):
        assert request.method == 'POST' and request.url == _POST
        h.posts.append(request)
        part['text'] = h.markdown
        candidate['finishReason'] = h.finish_reason
        return httpx.Response(200, json=body)

    def resolve_dns(host, port, *_args, **_kwargs):
        assert host == _HOST and port in {80, 443}, (host, port)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', port))]

    public_target = core.ensure_public_generation_target

    async def pin_to_origin(url, *args, **kwargs):
        h.resolved.append(url)
        assert httpx.URL(url).host == _HOST, url
        target, headers, _ = await public_target(url, *args, **kwargs)
        # Exercise the public-target validation above; the fixture's wire itself is plain loopback HTTP.
        local = httpx.URL(target).copy_with(scheme='http', host='127.0.0.1', port=origin.server_port)
        return str(local), headers, {}

    def self_pipe(*args, **kwargs):
        # Windows' stdlib socketpair uses its own temporary loopback listener.
        self_pipe_scope.active = True
        try:
            return _SOCKETPAIR(*args, **kwargs)
        finally:
            self_pipe_scope.active = False

    def local_only(connect):
        def guarded(sock, address):
            pipe = (getattr(self_pipe_scope, 'active', False) and address[0] in {'127.0.0.1', '::1'}
                    and address[1] != 3000)
            assert address == origin.server_address or pipe, f'non-fixture socket is forbidden: {address}'
            return connect(sock, address)
        return guarded

    offline_client = image_transport.create_image_transport_client

    def client(provider=None, **options):
        if options.get('phase_tag') == 'download':
            assert not options.get('proxy')
            assert options.get('trust_env') is False
            return _CREATE_CLIENT(provider, **options)
        return offline_client(provider, **options)

    h.receive = receive
    monkeypatch.setattr(image_transport, 'create_image_transport_client', client)
    monkeypatch.setattr(core, 'ensure_public_generation_target', pin_to_origin)
    monkeypatch.setattr(socket, 'getaddrinfo', resolve_dns)
    monkeypatch.setattr(socket, 'socketpair', self_pipe)
    monkeypatch.setattr(socket.socket, 'connect', local_only(_CONNECT))
    monkeypatch.setattr(socket.socket, 'connect_ex', local_only(_CONNECT_EX))
    monkeypatch.setattr(rd, 'BACKOFF', (0, 0, 0))
    thread = threading.Thread(target=origin.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    try:
        yield h
    finally:
        origin.shutdown()
        origin.server_close()
        thread.join(timeout=3)


def _submit_698(h):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': _MODEL,
        'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k', 'reference_asset_ids': [],
        'result_node_id': 'result', 'base_revision': h.revision, 'n': 1,
    })
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    task = _wait(h)
    post, = h.posts
    assert post.method == 'POST' and post.url == _POST
    assert post.headers['authorization'] == f'Bearer {_KEY}'
    payload = json.loads(post.content)
    assert payload['contents'] == [{'role': 'user', 'parts': [{'text': _PROMPT}]}]
    assert payload['generationConfig']['imageConfig'] == {'aspectRatio': '1:1', 'imageSize': '1K'}
    return task


def _history_698(h):
    with h.reopen() as reader:
        return h.history_entry(reader)


def _assert_archived(h, task, paths):
    assert task['status'] == 'succeeded', task.get('error')
    with h.reopen() as reader:
        row = h.history_entry(reader)
        node = reader.find_canvas_node(h.pid, 'result')
        assert row['status'] == 'succeeded', row
        assert len(row['outputs']) == len(paths), row
        images = {image['asset_id']: image for image in node['images']}
        for output, path in zip(row['outputs'], paths, strict=True):
            asset = reader.media_record(h.pid, output['asset_id'])
            archived = Path(asset['path'])
            assert archived.read_bytes() == h.origin.images[path]
            with Image.open(archived) as png:
                assert png.format == 'PNG'
                assert png.size == (_DIMENSIONS if path == _FIRST_PATH else (1024, 1024))
                image = images[output['asset_id']]
                assert (image['natural_w'], image['natural_h']) == png.size
                assert (output['natural_w'], output['natural_h']) == png.size
        assert h.rewrite not in json.dumps([task, row], ensure_ascii=False)
    return row


def _assert_credential_free_gets(h):
    assert h.origin.hits
    for _, headers in h.origin.hits:
        assert headers['host'] == _HOST
        assert not {'authorization', 'proxy-authorization', 'cookie', 'x-api-key', 'x-goog-api-key'} & headers.keys()
        assert not any(name.startswith('x-studio-') for name in headers)
        assert _KEY not in str(headers)


def _assert_history_geometry(row):
    # These saved values drive the independently tested history-detail mismatch warning.
    assert row['gemini_image_config'] == {'aspectRatio': '1:1', 'imageSize': '1K'}, row


def test_698_browser_archives_native_markdown_png(native_markdown_project_698):
    h = native_markdown_project_698
    row = _assert_archived(h, _submit_698(h), [_FIRST_PATH])
    assert h.resolved == [_FIRST] * len(h.origin.hits)
    whole_gets = [path for path, headers in h.origin.hits if 'range' not in headers]
    assert whole_gets == [_FIRST_PATH], 'the download link must not duplicate the image'
    _assert_credential_free_gets(h)
    _assert_history_geometry(row)


def test_698_browser_archives_distinct_https_images_in_order(native_markdown_project_698):
    h = native_markdown_project_698
    h.markdown = (f'![insecure](http://{_HOST}/refuse.png) ![first]({_FIRST}) '
                  f'[ordinary](https://{_HOST}/ignore.png) ![second]({_SECOND}) ![duplicate]({_FIRST})')
    _assert_archived(h, _submit_698(h), [_FIRST_PATH, _SECOND_PATH])
    assert set(h.resolved) == {_FIRST, _SECOND}
    whole_gets = [path for path, headers in h.origin.hits if 'range' not in headers]
    assert sorted(whole_gets) == [_FIRST_PATH, _SECOND_PATH]
    _assert_credential_free_gets(h)


def test_698_browser_persists_download_failure_then_retrieves_without_repost(native_markdown_project_698):
    h = native_markdown_project_698
    h.origin.unavailable = True
    task = _submit_698(h)
    assert task['status'] == 'download_failed', task.get('error')
    assert not task.get('submission_unknown')
    assert '可重新取回' in task['error'] and '不扣费' in task['error'], task
    h.forget_browser_worker()
    row = _history_698(h)
    assert row['status'] == 'download_failed' and row['outputs'] == [], row
    assert not row.get('submission_unknown')
    assert row['id'] == task['download']['history_id']
    item, = row['download']['items']
    assert item['status'] == 'failed' and item['can_retrieve']
    path = f"/api/project-library/{h.pid}/image-result-downloads/{row['id']}"
    failed_gets = len(h.origin.hits)
    assert failed_gets > 0

    _restart(h)
    status = h.client.get(path)
    assert status.status_code == 200, status.text
    assert status.json()['status'] == 'download_failed'
    assert len(h.posts) == 1 and len(h.origin.hits) == failed_gets
    h.origin.unavailable = False
    h.origin.redirect = True
    downgrade = h.client.post(f'{path}/redownload')
    assert downgrade.status_code == 200, downgrade.text
    assert downgrade.json()['status'] == 'download_failed'
    assert set(h.resolved) == {_FIRST}, 'a restarted downloader must reject the HTTP redirect before DNS'
    assert len(h.posts) == 1

    h.origin.redirect = False
    retry = h.client.post(f'{path}/redownload')
    assert retry.status_code == 200, retry.text
    recovered = _assert_archived(h, _wait(h), [_FIRST_PATH])
    assert recovered['id'] == row['id'], 'retrieval updates the existing history record'
    _assert_history_geometry(recovered)
    assert len(h.origin.hits) > failed_gets
    assert set(h.resolved) == {_FIRST}
    assert len(h.posts) == 1
    _assert_credential_free_gets(h)


def test_698_browser_persists_native_no_image_diagnostic(native_markdown_project_698):
    h = native_markdown_project_698
    snippet = 'task_id: prose-only ' + '没有图片' * 45
    marker = 'BEYOND THE FIRST 200 CHARACTERS'
    h.markdown = snippet + marker
    h.finish_reason = 'SAFETY'
    task = _submit_698(h)
    assert task['status'] == 'failed', task
    assert not h.origin.hits and not h.resolved

    _restart(h)
    row = _history_698(h)
    assert row['status'] == 'failed' and row['outputs'] == [], row
    assert not row['upstream_task_id'] and task.get('can_recover') is not True
    assert row['failure']['code'] == 'IMAGE_EMPTY_RESPONSE'
    for message in (task['error'], row['error'], row['failure']['message']):
        assert 'finishReason: SAFETY' in message and snippet in message, message
        assert marker not in message, message
    assert len(h.posts) == 1
