"""#544: real video entry points with an in-process upstream and project store."""
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from app.services import generation
from firefly_projects import ProjectStore
from tests.test_project_video_generation import small_structural_mp4


HOST = 'https://video-544.invalid'
V1 = ('POST', '/v1/videos/generations')
V2 = ('POST', '/v2/videos/generations')
MODEL = 'stub-video-544'
PROVIDER = {
    'id': 'stub-video-544', 'name': 'Video 544 stub', 'base_url': HOST + '/v1',
    'enabled': True, 'protocol': 'openai', 'video_models': [MODEL],
    'video_model_capabilities': {MODEL: {
        'sizes': ['1280x720'], 'aspect_ratios': ['16:9'], 'resolutions': ['720p'],
        'min_duration': 5, 'max_duration': 5,
        'max_image_references': 0, 'max_video_references': 0, 'max_audio_references': 0,
    }},
}
PAYLOAD = {'model': MODEL, 'provider_id': PROVIDER['id'], 'prompt': 'synthetic video #544'}
HTML = '<html><head>provider-private-marker</head></html>'
OUTPUT = HOST + '/fixture.mp4'
LOCAL_OUTPUT = '/output/fixture.mp4'
FIRST = 'task_544_first'
SECOND = 'task_544_second'


def accepted(task_id):
    return {'task_id': task_id, 'video_url': OUTPUT}


class VideoSubmitHarness:
    def __init__(self, monkeypatch, tmp_path, surface):
        self.surface = surface
        self.calls = []
        self.task_id = None
        self.store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
        self.client = TestClient(main.app, base_url='http://127.0.0.1',
                                 headers={'origin': 'http://127.0.0.1'}, raise_server_exceptions=False)
        self.first_reply = httpx.Response(200, json=accepted(FIRST))
        self.poll_path = f'{V1[1]}/{FIRST}'
        (tmp_path / 'fixture.mp4').write_bytes(small_structural_mp4())
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'OUTPUT_OUTPUT_DIR', str(tmp_path))
        monkeypatch.setattr(main, 'load_api_providers', lambda: [PROVIDER])
        monkeypatch.setattr(main, 'provider_env_key_value', lambda _id: 'fixture-key-544')
        monkeypatch.setattr(main, 'save_remote_video_to_output', self.save_video)
        monkeypatch.setattr(generation, '_create_upstream_async_client', self.transport)

    @staticmethod
    async def save_video(url):
        assert url == OUTPUT
        return LOCAL_OUTPUT

    def transport(self, *_args, **_kwargs):
        def serve(request):
            call = (request.method, request.url.path)
            self.calls.append(call)
            assert str(request.url) == HOST + request.url.path
            assert request.headers['authorization'] == 'Bearer fixture-key-544'
            if request.method == 'POST':
                body = json.loads(request.content)
                assert body['model'] == MODEL and body['prompt'] == PAYLOAD['prompt']
            if call == V1:
                if isinstance(self.first_reply, type):
                    raise self.first_reply('provider-private-marker', request=request)
                return self.first_reply
            if call == V2:
                return httpx.Response(200, json=accepted(SECOND))
            assert call == ('GET', self.poll_path), f'unexpected upstream request: {call}'
            return httpx.Response(200, json={'status': 'completed', 'video_url': OUTPUT})

        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    def submit(self):
        if self.surface == 'canvas':
            reply = self.client.post('/api/canvas-video', json=PAYLOAD)
            return reply.status_code, reply.json() if reply.headers.get('content-type') == 'application/json' else reply.text
        project_id = self.store.create_project('Synthetic #544 video')['id']
        self.store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {
            'id': 'video-node', 'type': 'smart-image', 'images': [],
        }}], base_revision=0)
        endpoint = f'/api/project-library/{project_id}/video-generation-tasks'
        reply = self.client.post(endpoint, json={
            **PAYLOAD, 'routing_mode': 'manual', 'result_node_id': 'video-node',
            'base_revision': 1, 'n': 1, 'duration': 5, 'media_type': 'video',
        })
        assert reply.status_code == 202, reply.text
        self.task_id = reply.json()['task_id']
        deadline = time.monotonic() + 10
        while True:
            reply = self.client.get(f'{endpoint}/{self.task_id}')
            assert reply.status_code == 200, reply.text
            task = reply.json()
            if task['status'] in {'succeeded', 'failed', 'timeout', 'cancelled'}:
                return reply.status_code, task
            assert time.monotonic() < deadline, (task, self.calls)
            time.sleep(0.01)

    def assert_success(self, result, upstream_id):
        status, body = result
        assert status == 200, result
        if self.surface == 'canvas':
            assert body['task_id'] == upstream_id and body['videos'] == [LOCAL_OUTPUT]
        else:
            assert body['status'] == 'succeeded', body
            assert body['provider_task']['task_id'] == upstream_id, body
            video, = body['result']['video_items']
            archived = self.client.get(video['url'])
            assert archived.status_code == 200 and archived.content == small_structural_mp4()

    def assert_unknown(self, result):
        status, body = result
        if self.surface == 'canvas':
            assert status == 502, result
            detail = body['detail']
            assert detail['code'] == 'video_submission_unknown' and detail['submission_unknown'] is True, detail
            message = detail['message']
        else:
            assert status == 200 and body['status'] == 'failed' and body['status_code'] == 502, result
            assert not body.get('provider_task'), body
            message = body['error']
        assert '可能已扣费' in message and '不会自动重发' in message, message
        assert 'provider-private-marker' not in str(body), body
        assert 'fixture-key-544' not in str(body), body
        return message

    def close(self):
        try:
            if self.task_id is not None:
                deadline = time.monotonic() + 10
                while True:
                    with main.CANVAS_TASK_LOCK:
                        if self.task_id not in main.PROJECT_VIDEO_GENERATION_FUTURES:
                            main.CANVAS_TASKS.pop(self.task_id, None)
                            break
                    assert time.monotonic() < deadline, (self.task_id, self.calls)
                    time.sleep(0.01)
        finally:
            self.client.close()
            self.store.close()


@pytest.fixture(params=['canvas', 'project'])
def video_544(request, monkeypatch, tmp_path):
    harness = VideoSubmitHarness(monkeypatch, tmp_path, request.param)
    try:
        yield harness
    finally:
        harness.close()


@pytest.mark.parametrize('status,body', [(200, HTML), (200, '{"task_id":'), (502, HTML)],
                         ids=['200-html', '200-truncated-json', '502-html'])
def test_historical_corruption_does_not_send_second_post(video_544, status, body):
    h = video_544
    h.first_reply = httpx.Response(status, text=body)
    result = h.submit()
    assert h.calls == [V1], (h.calls, result)
    print(f'{h.surface} corruption {status}: provider={h.calls}')
    message = h.assert_unknown(result)
    if body == HTML:
        assert 'Base URL 指到了第三方聚合平台的管理后台/网页入口' in message, message


@pytest.mark.parametrize('failure', [httpx.ReadTimeout, httpx.ReadError, httpx.WriteError,
                                    httpx.RemoteProtocolError, httpx.DecodingError])
def test_unconfirmed_transport_does_not_send_second_post(video_544, failure):
    h = video_544
    h.first_reply = failure
    result = h.submit()
    assert h.calls == [V1], h.calls
    h.assert_unknown(result)


@pytest.mark.parametrize('status,shape,reason', [
    (200, 'empty', ''),
    (200, 'nested-error', 'quota exceeded'),
    (200, 'coded-message', 'sensitive content'),
    (202, 'message', 'unrecognized response'),
    (302, 'message', 'moved upstream'),
    (408, 'message', 'request timed out'),
    (500, 'nested-error', 'no channel for model'),
    (503, 'string-error', 'no channel for model'),
], ids=['empty', 'quota', 'sensitive-content', 'unrecognized', 'redirect', '408', '500', '503'])
def test_unrecognized_reply_is_unknown(video_544, status, shape, reason):
    h = video_544
    text = reason + ' (provider-private-marker, fixture-key-544) ' + 'x ' * 400
    body = {'empty': [], 'nested-error': {'error': {'message': text}},
            'coded-message': {'code': 1001, 'message': text},
            'message': {'message': text}, 'string-error': {'error': text}}[shape]
    h.first_reply = httpx.Response(status, json=body, headers={'Location': HOST + '/never-follow'} if status == 302 else {})
    result = h.submit()
    print(f'{h.surface} {status} {reason}: provider={h.calls}')
    assert h.calls == [V1], (h.calls, result)
    message = h.assert_unknown(result)
    if reason:
        assert f'{reason} ([redacted], [redacted])' in message, message
        assert len(message) < 650, message
        if h.surface == 'project':
            assert result[1]['result']['history_record']['error'] == message


@pytest.mark.parametrize('status,body,reason', [
    (200, {'status': 'failed', 'error': 'rejected fixture-key-544'}, 'rejected [redacted]'),
    (404, {'status': 'failed', 'error': 'rejected fixture-key-544'}, 'rejected [redacted]'),
    (503, {'data': {'task_status': 'REJECTED', 'error': {'message': 'bad content fixture-key-544'}}},
     'bad content [redacted]'),
    (503, {'data': {'task_status': 'REJECTED', 'error': {'message':
        '图片像素总数超出最大限制（当前尺寸：8064x4536=36578304像素，最大允许… fixture-key-544'}}},
     '图片像素总数超出最大限制（当前尺寸：8064x4536=36578304像素，最大允许… [redacted]'),
], ids=['200-failed', '404-failed-no-fallback', '503-nested-rejected', '503-chinese-size-587'])
def test_explicit_submission_failure_without_output_is_definitive(video_544, status, body, reason):
    h = video_544
    h.first_reply = httpx.Response(status, json=body)
    result = h.submit()
    print(f'{h.surface} explicit failure {status}: provider={h.calls}')
    assert h.calls == [V1], (h.calls, result)
    code, body = result
    if h.surface == 'project':
        assert code == 200 and body['status'] == 'failed' and body['status_code'] == 502, result
        assert not body.get('provider_task'), body
        message = body['error']
        assert body['result']['history_record']['error'] == message
    else:
        assert code == 502, result
        message = body['detail']
    assert isinstance(message, str) and reason in message and '可能已扣费' not in message, message
    assert 'fixture-key-544' not in str(body) and 'submission_unknown' not in str(body), body


def test_failed_status_with_task_id_does_not_prove_rejection(video_544):
    h = video_544
    h.first_reply = httpx.Response(503, json={'status': 'failed', 'task_id': FIRST,
                                             'error': 'no channel for model fixture-key-544'})
    result = h.submit()
    print(f'{h.surface} conflicting failure 503: provider={h.calls}')
    assert h.calls == [V1], (h.calls, result)
    assert 'no channel for model [redacted]' in h.assert_unknown(result)


@pytest.mark.parametrize('task_id', ['.', '..', 'a\rb', 'a\x85b'], ids=['dot', 'dot-dot', 'c0', 'c1'])
def test_unqueryable_task_ids_never_poll_or_fall_back(video_544, task_id):
    h = video_544
    h.first_reply = httpx.Response(200, json={'task_id': task_id, 'status': 'processing'})
    result = h.submit()
    print(f'{h.surface} unqueryable ID {task_id!r}: provider={h.calls}')
    assert h.calls == [V1], (h.calls, result)
    assert '无法安全查询该服务商任务 ID' in h.assert_unknown(result)


@pytest.mark.parametrize('failure', [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, 404, 405])
def test_unsubmitted_first_candidate_allows_fallback(video_544, failure):
    h = video_544
    h.first_reply = (httpx.Response(404, json={'error': 'no route'}) if failure == 404 else
                     httpx.Response(405, text=HTML) if failure == 405 else failure)
    result = h.submit()
    assert h.calls == [V1, V2], (h.calls, result)
    h.assert_success(result, SECOND)


@pytest.mark.parametrize('status,body', [
    (404, {'status': 'accepted'}),
    (405, {'data': {'task_status': 'PROCESSING'}}),
])
def test_apparent_acceptance_without_task_id_does_not_fall_back(video_544, status, body):
    h = video_544
    h.first_reply = httpx.Response(status, json=body)
    result = h.submit()
    assert h.calls == [V1], (h.calls, result)
    h.assert_unknown(result)


@pytest.mark.parametrize('response', [
    httpx.Response(404, json={'data': {'error': 'no route'}, 'detail': {'status': 'accepted'}}),
    httpx.Response(405, json={'data': [{'error': 'no route'}, {'task_id': FIRST}]}),
    httpx.Response(404, text='{"task_id":'),
])
def test_route_error_with_conflicting_acceptance_evidence_does_not_fall_back(video_544, response):
    h = video_544
    h.first_reply = response
    result = h.submit()
    assert h.calls == [V1], (h.calls, result)
    h.assert_unknown(result)


@pytest.mark.parametrize('status', [200, 404, 405])
def test_first_candidate_has_task_evidence(video_544, status):
    h = video_544
    h.first_reply = httpx.Response(status, json={'data': [{'task_id': FIRST}]})
    result = h.submit()
    assert h.calls == [V1, ('GET', h.poll_path)], (h.calls, result)
    h.assert_success(result, FIRST)


def test_project_submission_unknown_survives_reopen(monkeypatch, tmp_path):
    h = VideoSubmitHarness(monkeypatch, tmp_path, 'project')
    try:
        h.first_reply = httpx.Response(200, text=HTML)
        result = h.submit()
        h.assert_unknown(result)
        live = result[1]
        assert live.get('submission_unknown') is True
        assert live.get('code') == 'video_submission_unknown'
        project = live['project_id']
        task_id = h.task_id
        h.close()
        h.task_id = None
        h.store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
        h.client = TestClient(main.app, base_url='http://127.0.0.1',
                              headers={'origin': 'http://127.0.0.1'})
        reopened = h.client.get(f'/api/project-library/{project}/video-generation-tasks/{task_id}')
        assert reopened.status_code == 200
        message = h.assert_unknown((200, reopened.json()))
        assert 'Base URL 指到了第三方聚合平台的管理后台/网页入口' in message
        assert reopened.json()['submission_unknown'] is True
        assert reopened.json()['code'] == 'video_submission_unknown'
        assert reopened.json()['history_record']['submission_unknown'] is True
        assert h.calls == [V1]
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(task_id, None)
    finally:
        h.close()


def test_method_miss_with_completed_video_does_not_fall_back(video_544):
    h = video_544
    h.first_reply = httpx.Response(405, json={'video_url': OUTPUT})
    result = h.submit()
    assert h.calls == [V1], (h.calls, result)
    status, body = result
    assert status == 200, result
    if h.surface == 'canvas':
        assert body['task_id'] is None and body['videos'] == [LOCAL_OUTPUT]
    else:
        assert body['status'] == 'succeeded' and not body.get('provider_task'), body
