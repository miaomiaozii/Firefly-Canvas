import asyncio
import io
import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import threading

import httpx
from fastapi import HTTPException
from PIL import Image
import pytest

from app import core
from app.services import download_route, generation

from tests.quiet_server import QuietThreadingHTTPServer


@pytest.fixture
def a1_capture_698():
    return json.loads((Path(__file__).parent / 'fixtures/native-markdown-698/a1-response.json').read_text(encoding='utf-8'))


@pytest.fixture
def a1_native_transport_698(monkeypatch):
    posted = []
    replies = []

    def respond(request):
        assert request.method == 'POST' and request.url.host == 'submit.invalid'
        posted.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    def transport(*args, **kwargs):
        if kwargs['phase_tag'] == 'generate':
            return httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        assert kwargs['phase_tag'] == 'download' and kwargs['trust_env'] is False
        return httpx.AsyncClient(trust_env=False, follow_redirects=False)

    monkeypatch.setattr(generation, '_create_image_transport_client', transport)
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    monkeypatch.setattr(generation._svc, 'gemini_endpoint_url', lambda *_: 'https://submit.invalid/v1beta/models/offline:generateContent')
    monkeypatch.setattr(generation._svc, '_main', lambda name: {'api_headers': lambda **_: {'Authorization': 'Bearer offline-sentinel'}}[name])
    monkeypatch.setattr(download_route, 'proxy_for', lambda _: None)

    async def native(body):
        replies.append(body)
        return await generation.generate_gemini_provider_image('offline fixture', '1:1', 'gemini-nano-banana-3',
            provider={'id': '698-offline'}, image_parameters={'aspect_ratio': '1:1', 'resolution': '1K'})

    return native, posted


def test_captured_a1_markdown_archives_png_from_loopback(a1_capture_698, a1_native_transport_698, tmp_path, monkeypatch):
    # Keep the captured response byte-for-byte apart from replacing the original URL; use matching pixels/format, not the paid artwork.
    buffer = io.BytesIO()
    Image.new('RGB', (1752, 2336), '#ff6e24').save(buffer, 'PNG')
    png = buffer.getvalue()
    gets = []

    class Origin(BaseHTTPRequestHandler):
        def do_GET(self):
            gets.append((self.path, self.headers.get('Authorization'), self.headers.get('Cookie')))
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(png)))
            self.end_headers()
            self.wfile.write(png)

        def log_message(self, *_args):
            pass

    native, posts = a1_native_transport_698
    with QuietThreadingHTTPServer(('127.0.0.1', 0), Origin) as origin:
        thread = threading.Thread(target=origin.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        try:
            async def fixture_route(url):
                assert url == 'https://result.invalid/a1.png'
                return f'http://127.0.0.1:{origin.server_port}/a1.png', {}, {}

            monkeypatch.setattr(generation, 'ensure_public_generation_target', fixture_route)
            monkeypatch.setattr(generation._svc, 'output_path_for', lambda name, _: str(tmp_path / name))
            monkeypatch.setattr(generation._svc, 'output_url_for', lambda name, _: name)

            async def run():
                image, raw = await native(a1_capture_698)
                assert raw['candidates'] == a1_capture_698['candidates']
                assert [candidate['value'] for candidate in core.extract_images(raw)] == ['https://result.invalid/a1.png']
                return await generation.save_ai_image_to_output(image)

            name = asyncio.run(run())
        finally:
            origin.shutdown()
            thread.join(timeout=2)
    assert gets == [('/a1.png', None, None)]
    assert [body['generationConfig']['imageConfig'] for body in posts] == [{'aspectRatio': '1:1', 'imageSize': '1K'}]
    with Image.open(tmp_path / name) as archived:
        assert (archived.format, archived.size) == ('PNG', (1752, 2336))


def test_markdown_images_keep_first_occurrence_order_and_skip_other_text(a1_capture_698):
    a1_capture_698['candidates'][0]['content']['parts'].extend([
        {'text': '[docs](https://result.invalid/not-an-image.png) ![first again](https://result.invalid/a1.png)'},
        {'text': '![not HTTPS](http://result.invalid/insecure.png) ![second](<https://result.invalid/download?id=2> "title")'},
    ])
    a1_capture_698['candidates'].append({'content': {'parts': [
        {'text': '![third](https://result.invalid/a(b).png) ![second again](https://result.invalid/download?id=2)'}]},
        'finishReason': 'STOP'})
    assert [item['value'] for item in core.extract_images(a1_capture_698)] == [
        'https://result.invalid/a1.png', 'https://result.invalid/download?id=2', 'https://result.invalid/a(b).png']


def test_inline_result_takes_precedence_over_markdown(a1_capture_698, a1_native_transport_698):
    a1_capture_698['candidates'][0]['content']['parts'].append(
        {'inlineData': {'mimeType': 'image/jpeg', 'data': 'YWJj'}})
    native, _ = a1_native_transport_698
    image, raw = asyncio.run(native(a1_capture_698))
    expected = {'type': 'b64', 'mime_type': 'image/jpeg', 'value': 'YWJj'}
    assert {key: image[key] for key in expected} == expected
    # #720: `response_index` is in-memory ordering only; the #698 precedence rule is unchanged.
    assert [{key: value for key, value in item.items() if key != 'response_index'}
            for item in core.extract_images(raw)] == [expected]


def test_missing_native_result_reports_finish_reason_and_bounded_text(a1_capture_698, a1_native_transport_698):
    candidate = a1_capture_698['candidates'][0]
    candidate['finishReason'] = 'SAFETY'
    candidate['content']['parts'] = [
        {'text': '上' * 193}, {'text': '下' * 20 + 'DO NOT INCLUDE'},
        {'text': '![not HTTPS](http://result.invalid/insecure.png)'}]
    native, posts = a1_native_transport_698
    with pytest.raises(HTTPException) as error:
        asyncio.run(native(a1_capture_698))
    assert error.value.status_code == 502
    assert 'finishReason: SAFETY' in error.value.detail
    assert '上' * 193 in error.value.detail
    assert error.value.detail.endswith('下' * 6)
    assert 'DO NOT INCLUDE' not in error.value.detail
    assert len(posts) == 1
