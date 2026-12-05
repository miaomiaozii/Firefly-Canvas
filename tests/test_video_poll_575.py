"""#575: retry accepted video queries, never paid submissions."""
import asyncio
from email.utils import formatdate
import inspect
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest

import main
from app.services import generation


TASK_ID = 'task-575-accepted'
HOST = 'https://video-575.invalid'
KEY = 'fixture-key-575'
PRIVATE = 'provider-private-marker'
OUTPUT = HOST + '/result.mp4'
PROVIDER = {'id': 'stub-575', 'base_url': HOST + '/v1', 'protocol': 'openai', 'video_models': ['veo3-fast']}
CANDIDATES = tuple(f'{HOST}/{i}/{TASK_ID}' for i in range(3))
COMPLETE = {'detail': {'task_status': 'COMPLETED', 'result': {'video_url': OUTPUT}}, 'meta': 42}
RUNNING = {'data': {'status': 'PROCESSING'}}


def assert_unknown(error, status=502):
    assert isinstance(error, generation.VideoPollUnknown)
    assert error.submission_unknown is True and error.status_code == status
    assert not isinstance(error, generation.VideoTaskFailed)
    assert set(error.detail) == {'code', 'message'}
    assert error.detail['code'] == 'video_submission_unknown'
    assert '可能已扣费' in error.detail['message']
    assert all(private not in str(error.detail) for private in (KEY, PRIVATE, HOST))


@pytest.fixture(name='poll')
def video_poll_clock_575(monkeypatch):
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: KEY)
    monkeypatch.setattr(generation, 'IMAGE_POLL_INTERVAL', 2)
    clock = SimpleNamespace(now=0.0, calls=[], sleeps=[])

    async def advance(delay):
        clock.sleeps.append(delay)
        clock.now += delay
        await asyncio.sleep(0)

    def run(handler, *, timeout=90, **kwargs):
        async def serve(request):
            clock.calls.append((request.method, str(request.url), clock.now))
            assert request.method == 'GET'
            result = handler(request)
            return await result if inspect.isawaitable(result) else result

        async def scenario():
            local.setattr(asyncio.get_running_loop(), 'time', lambda: clock.now)
            async with httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False,
                                         follow_redirects=True) as client:
                return await generation.wait_for_video_task(client, PROVIDER, TASK_ID, poll_urls=CANDIDATES,
                                                            **kwargs)

        with monkeypatch.context() as local:
            local.setattr(generation, 'time', SimpleNamespace(monotonic=lambda: clock.now,
                                                              time=lambda: 1_700_000_000))
            local.setattr(generation, 'asyncio', SimpleNamespace(sleep=advance, timeout_at=asyncio.timeout_at,
                                                                 get_running_loop=asyncio.get_running_loop))
            local.setattr(generation, 'VIDEO_POLL_TIMEOUT', timeout)
            try:
                return asyncio.run(scenario())
            finally:
                posts = sum(method == 'POST' for method, _, _ in clock.calls)
                print(f'task transport posts={posts}, calls={clock.calls}, sleeps={clock.sleeps}')

    return run, clock


def respond(spec, request):
    if isinstance(spec, type) and issubclass(spec, httpx.RequestError):
        raise spec(PRIVATE, request=request)
    if isinstance(spec, httpx.Response):
        return spec
    if isinstance(spec, int):
        return httpx.Response(spec, text=PRIVATE)
    if isinstance(spec, str):
        return httpx.Response(200, text=spec)
    return httpx.Response(200, json=spec)


def script(poll, specs, **kwargs):
    run, clock = poll
    pending = iter(specs)
    return run(lambda request: respond(next(pending, 403), request), **kwargs)


def paths(clock):
    return [url for _, url, _ in clock.calls]


def test_two_all_404_rounds_end_as_unknown(poll):
    with pytest.raises(HTTPException) as caught:
        script(poll, [404] * 6)
    assert paths(poll[1]) == list(CANDIDATES) * 2
    assert_unknown(caught.value)
    assert TASK_ID in caught.value.detail['message']


def test_two_effective_all_missing_observations_ignore_transient_round(poll):
    missing = [404, {'data': {'status': 'TASK_NOT_FOUND'}}, 404]
    with pytest.raises(HTTPException) as caught:
        script(poll, [*missing, 500, 404, 404, *missing])
    assert paths(poll[1]) == list(CANDIDATES) * 3
    assert_unknown(caught.value)
    assert '不存在' in caught.value.detail['message']


def test_explicit_missing_payload_allows_fallback_in_same_round(poll):
    assert script(poll, [{'data': {'status': 'UNKNOWN'}}, COMPLETE]) == COMPLETE
    assert paths(poll[1]) == list(CANDIDATES[:2])


def test_running_resets_missing_observation_count(poll):
    assert script(poll, [404, 404, 404, RUNNING, 404, 404, 404, COMPLETE]) == COMPLETE
    assert paths(poll[1]) == [*CANDIDATES, CANDIDATES[0], *CANDIDATES, CANDIDATES[0]]


@pytest.mark.parametrize('transient', [500, 408, 425, 429, '<html>gateway</html>', [], {'data': {}},
                                       httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadTimeout],
                         ids=['500', '408', '425', '429', 'html', 'json-array', 'empty-envelope',
                              'refusal', 'reset', 'read-timeout'])
def test_last_fallback_404_does_not_mask_transient(poll, transient):
    assert script(poll, [transient, 404, 404, COMPLETE]) == COMPLETE
    assert paths(poll[1]) == [*CANDIDATES, CANDIDATES[0]]


def test_empty_completion_keeps_waiting_for_video(poll):
    assert script(poll, [{'status': 'COMPLETED', 'outputs': []}, COMPLETE]) == COMPLETE
    assert paths(poll[1]) == [CANDIDATES[0]] * 2


def test_result_only_payload_is_returned_unmodified(poll):
    result = {'outputs': [{'url': OUTPUT}], 'extra': {'keep': 1}}
    assert script(poll, [500, result]) == result
    assert paths(poll[1]) == list(CANDIDATES[:2])


def test_explicit_failure_retains_humanized_reason_but_not_secrets(poll):
    failed = {'data': {'status': 'failed', 'error': {'message': f'render rejected {KEY} {OUTPUT}'},
                       'video_url': OUTPUT}}
    with pytest.raises(generation.VideoTaskFailed) as caught:
        script(poll, [failed])
    assert paths(poll[1]) == [CANDIDATES[0]]
    assert 'render rejected' in caught.value.detail
    assert KEY not in caught.value.detail and HOST not in caught.value.detail
    assert not getattr(caught.value, 'submission_unknown', False)


def test_587_terminal_video_poll_keeps_chinese_and_redacts_credentials(poll):
    reason = '参考图分辨率过高请缩小后再试一次谢谢合作好吗'
    failed = {'data': {'status': 'failed', 'error': {'message': f'{reason} {KEY} {OUTPUT}'}}}
    with pytest.raises(generation.VideoTaskFailed) as caught:
        script(poll, [failed])
    assert paths(poll[1]) == [CANDIDATES[0]]
    assert not getattr(caught.value, 'submission_unknown', False)
    assert caught.value.detail == f'视频生成任务失败：{reason} [redacted] [redacted]'


@pytest.mark.parametrize('auth_status', [401, 403])
def test_auth_failure_is_unknown_only_after_fallback(poll, auth_status):
    with pytest.raises(HTTPException) as caught:
        script(poll, [auth_status, 404, 404])
    assert paths(poll[1]) == list(CANDIDATES)
    assert_unknown(caught.value)
    assert str(auth_status) in caught.value.detail['message']


def test_valid_fallback_wins_over_auth_error_in_same_round(poll):
    assert script(poll, [401, COMPLETE]) == COMPLETE
    assert paths(poll[1]) == list(CANDIDATES[:2])


def test_poll_does_not_follow_redirect_and_keeps_bound_headers(poll):
    def serve(request):
        assert request.headers['authorization'] == 'Bearer bound-575'
        assert request.headers['x-bound-account'] == 'pinned'
        if str(request.url) == CANDIDATES[0]:
            return httpx.Response(302, headers={'Location': HOST + '/must-not-follow'})
        assert str(request.url) == CANDIDATES[1]
        return httpx.Response(200, json=COMPLETE)

    headers = {'Authorization': 'Bearer bound-575', 'X-Bound-Account': 'pinned'}
    assert poll[0](serve, headers=headers) == COMPLETE
    assert paths(poll[1]) == list(CANDIDATES[:2])


@pytest.mark.parametrize('header,delay', [('0', 3.2), ('8', 8), ('99999', 30), ('invalid', 3.2),
                                          (formatdate(1_700_000_012, usegmt=True), 12)])
def test_retry_after_uses_maximum_of_bounds_and_backoff(poll, header, delay):
    retry = httpx.Response(429, headers={'Retry-After': header})
    assert script(poll, [retry, 404, 404, COMPLETE]) == COMPLETE
    assert poll[1].sleeps == [2, delay]


def test_retry_after_does_not_extend_backoff_for_later_rounds(poll):
    retry = httpx.Response(429, headers={'Retry-After': '30'})
    assert script(poll, [retry, 404, 404, *[RUNNING] * 6, COMPLETE], timeout=200) == COMPLETE
    assert poll[1].sleeps == pytest.approx([2, 30, 5.12, 8.192, 12, 12, 12, 12])
    assert paths(poll[1]) == [*CANDIDATES, *[CANDIDATES[0]] * 7]


def test_retry_after_cannot_push_get_past_deadline(poll):
    with pytest.raises(HTTPException) as caught:
        script(poll, [httpx.Response(503, headers={'Retry-After': '30'}), 404, 404, COMPLETE], timeout=5)
    assert paths(poll[1]) == list(CANDIDATES)
    assert poll[1].sleeps == [2, 3]
    assert_unknown(caught.value, status=504)


def test_initial_sleep_cannot_push_first_get_past_deadline(poll):
    with pytest.raises(HTTPException) as caught:
        script(poll, [COMPLETE], timeout=1)
    assert not poll[1].calls
    assert poll[1].sleeps == [1]
    assert_unknown(caught.value, status=504)


def test_get_finishing_after_deadline_cannot_return_late_success(poll):
    def finish_late(request):
        poll[1].now = 6
        return httpx.Response(200, json=COMPLETE)

    with pytest.raises(HTTPException) as caught:
        poll[0](finish_late, timeout=5)
    assert paths(poll[1]) == [CANDIDATES[0]]
    assert_unknown(caught.value, status=504)


def test_deadline_cancels_inflight_get_and_prevents_fallback(poll):
    stopped = []

    async def pending_get(request):
        loop = asyncio.get_running_loop()
        release = asyncio.Event()
        # Release only after the deadline, so a broken poll fails instead of hanging.
        loop.call_at(6, release.set)
        poll[1].now = 6
        try:
            await release.wait()
        except asyncio.CancelledError:
            stopped.append(True)
            raise
        return httpx.Response(200, json=COMPLETE)

    with pytest.raises(HTTPException) as caught:
        poll[0](pending_get, timeout=5)
    assert paths(poll[1]) == [CANDIDATES[0]] and stopped == [True]
    assert_unknown(caught.value, status=504)


def test_caller_cancel_is_not_a_poll_result(poll):
    async def cancelled(request):
        asyncio.current_task().cancel()
        await asyncio.sleep(0)

    with pytest.raises(asyncio.CancelledError):
        poll[0](cancelled)
    assert paths(poll[1]) == [CANDIDATES[0]]


def test_manual_single_round_is_immediate_and_does_not_retry(poll):
    with pytest.raises(HTTPException) as caught:
        script(poll, [500, 404, 404], single_round=True)
    assert paths(poll[1]) == list(CANDIDATES)
    assert poll[1].sleeps == [] and poll[1].now == 0
    assert_unknown(caught.value)


def test_manual_running_first_candidate_needs_one_get(poll):
    with pytest.raises(HTTPException) as caught:
        script(poll, [RUNNING], single_round=True)
    assert paths(poll[1]) == [CANDIDATES[0]] and poll[1].sleeps == []
    assert_unknown(caught.value)


@pytest.fixture
def direct_transport(monkeypatch):
    def install(handler):
        calls = []

        def serve(request):
            calls.append((request.method, str(request.url)))
            assert request.headers['authorization'] == f'Bearer {KEY}'
            return handler(request)

        async def skip_delay(_):
            await asyncio.sleep(0)

        monkeypatch.setattr(main, 'provider_env_key_value', lambda _: KEY)
        monkeypatch.setattr(generation, 'asyncio', SimpleNamespace(sleep=skip_delay, timeout_at=asyncio.timeout_at,
                                                                   get_running_loop=asyncio.get_running_loop))
        monkeypatch.setattr(generation, '_create_upstream_async_client', lambda *a, **kw:
                            httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False))
        save = AsyncMock(return_value='/output/result.mp4')
        monkeypatch.setattr(main, 'save_remote_video_to_output', save)
        return calls, save

    return install


@pytest.mark.parametrize('reply', [401, 403])
def test_direct_canvas_diagnostic_uses_only_one_post(monkeypatch, direct_transport, reply):
    def serve(request):
        if request.method == 'POST':
            assert str(request.url) == HOST + '/v2/videos/generations'
            return httpx.Response(200, json={'task_id': TASK_ID})
        return httpx.Response(reply, json={'error': {'message': f'{PRIVATE} {KEY} {OUTPUT}'}})

    calls, save = direct_transport(serve)
    monkeypatch.setattr(main, 'get_api_provider_required', lambda *a, **kw: PROVIDER)
    client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
    try:
        response = client.post('/api/canvas-video', json={'provider_id': PROVIDER['id'], 'model': 'veo3-fast',
                                                         'prompt': 'synthetic accepted video'})
    finally:
        client.close()
    posts = sum(method == 'POST' for method, _ in calls)
    print(f'canvas diagnostic posts={posts}, calls={calls}, asset mock awaits={save.await_count}')
    assert calls == [('POST', HOST + '/v2/videos/generations'), *[('GET', f'{HOST}/{path}/{TASK_ID}')
                     for path in ('v2/videos/generations', 'v1/videos/generations', 'v1/tasks')]]
    save.assert_not_awaited()
    assert response.status_code == 502
    detail = response.json()['detail']
    assert detail['code'] == 'video_submission_unknown' and str(reply) in detail['message']
    assert all(private not in response.text for private in (PRIVATE, KEY, HOST))


@pytest.mark.parametrize('adapter,host,task_paths', [
    ('agnes', 'https://apihub.agnes-ai.com', (f'/agnesapi?video_id={TASK_ID}', f'/v1/videos/{TASK_ID}')),
    ('lingjing_openai', 'https://apistudio.vip', (f'/v1/videos/{TASK_ID}', f'/v1/video/query?id={TASK_ID}')),
    ('yuli_openai', 'https://yuli.host', (f'/v1/videos/{TASK_ID}', f'/v1/video/query?id={TASK_ID}')),
])
def test_shared_adapters_keep_submit_poll_auth_fallback_and_raw(direct_transport, adapter, host, task_paths):
    def serve(request):
        if request.method == 'POST':
            assert request.url.path == '/v1/videos'
            mime = request.headers['content-type']
            assert mime.startswith('application/json' if adapter == 'agnes' else 'multipart/form-data;')
            return httpx.Response(200, json={'task_id': TASK_ID})
        if str(request.url) == host + task_paths[1]:
            return httpx.Response(404)
        assert str(request.url) == host + task_paths[0]
        return httpx.Response(500) if len(calls) == 2 else httpx.Response(200, json=COMPLETE)

    calls, save = direct_transport(serve)
    provider = {**PROVIDER, 'base_url': host}
    model = 'agnes-video-v2.0' if adapter == 'agnes' else 'veo3.1-fast'
    payload = generation.CanvasVideoRequest(prompt='synthetic accepted video', model=model, duration=5,
                                           aspect_ratio='16:9')
    fn = getattr(generation, f'generate_{adapter}_video')

    async def scenario():
        async with generation._create_upstream_async_client(host) as client:
            return await fn(client, payload, provider, host, model)

    try:
        result = asyncio.run(scenario())
    finally:
        posts = sum(method == 'POST' for method, _ in calls)
        print(f'{adapter} posts={posts}, calls={calls}, asset mock awaits={save.await_count}')
    assert calls == [('POST', host + '/v1/videos'), *[('GET', host + path) for path in (*task_paths, task_paths[0])]]
    save.assert_awaited_once_with(OUTPUT)
    assert result['raw'] == COMPLETE and result['task_id'] == TASK_ID and result['videos'] == ['/output/result.mp4']
