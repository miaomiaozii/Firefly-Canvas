"""#543: an accepted image task is re-polled, not re-submitted."""
import asyncio
from email.utils import formatdate
import socket
from types import SimpleNamespace

from fastapi import HTTPException
import httpx
import pytest

import main
from app.services import generation


TASK_ID = 'accepted-543'
PROVIDER = {'id': 'synthetic-543', 'protocol': 'openai', 'base_url': 'https://poll.invalid/v1'}
PATH = f'/v1/images/tasks/{TASK_ID}'
SUCCESS = {'status': 'SUCCESS', 'data': {'url': 'https://image.invalid/output.png'}}


@pytest.fixture
def poll(monkeypatch):
    monkeypatch.setattr(main, 'api_headers', lambda **kwargs: {})
    monkeypatch.setattr(generation, 'IMAGE_TASK_TIMEOUT', 90)
    monkeypatch.setattr(generation, 'IMAGE_POLL_INTERVAL', 2)
    clock = SimpleNamespace(now=0.0, calls=[])
    real_sleep = asyncio.sleep

    def denied(*args, **kwargs):
        pytest.fail('External network access is forbidden')

    async def advance(delay, *args, **kwargs):
        clock.now += delay
        return await real_sleep(0, *args, **kwargs)

    def run(handler, *, timeout=90, raw=False, provider=PROVIDER):
        def serve(request):
            assert request.method == 'GET' and request.url.host == 'poll.invalid'
            clock.calls.append((request.url.path, clock.now))
            return handler(request)

        async def scenario():
            with monkeypatch.context() as local:
                local.setattr(socket.socket, 'connect', denied)
                local.setattr(socket.socket, 'connect_ex', denied)
                local.setattr(socket, 'getaddrinfo', denied)
                local.setattr(asyncio.get_running_loop(), 'time', lambda: clock.now)
                local.setattr(asyncio, 'sleep', advance)
                local.setattr(generation, 'IMAGE_TASK_TIMEOUT', timeout)
                async with httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False) as client:
                    if raw:
                        return await generation.fetch_image_task_payload(client, TASK_ID, provider)
                    return await generation.wait_for_image_task(client, TASK_ID, provider)

        return asyncio.run(scenario())

    return run, clock


@pytest.mark.parametrize('status', [408, 425, 429, 500, 501, 503, 599])
def test_get_recovers_after_retryable_status(poll, status):
    run, clock = poll

    def serve(request):
        if len(clock.calls) == 1:
            return httpx.Response(status, text='temporary gateway failure')
        return httpx.Response(200, json=SUCCESS)

    assert run(serve) == SUCCESS
    assert clock.calls == [(PATH, 0), (PATH, 2)]


@pytest.mark.parametrize('error_type', [httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadTimeout])
def test_get_recovers_after_network_error_and_non_json(poll, error_type):
    run, clock = poll

    def serve(request):
        if len(clock.calls) == 1:
            raise error_type('temporary network failure', request=request)
        if len(clock.calls) == 2:
            return httpx.Response(200, text='<html>temporary proxy page</html>')
        if len(clock.calls) == 3:
            return httpx.Response(200, content=b'\xff\xff')
        return httpx.Response(200, json=SUCCESS)

    assert run(serve) == SUCCESS
    assert clock.calls == [(PATH, 0), (PATH, 2), (PATH, 4), (PATH, 6)]


@pytest.mark.parametrize('header,expected', [
    ('8', 8), ('1', 2), ('999999', 30), ('malformed', 2),
    ('Mon, 01 Jan 1900 00:00:00 -0000', 2),
    (formatdate(1_700_000_012, usegmt=True), 12),
])
def test_get_retry_after_is_bounded(poll, monkeypatch, header, expected):
    run, clock = poll
    monkeypatch.setattr(generation.time, 'time', lambda: 1_700_000_000)

    def serve(request):
        if len(clock.calls) == 1:
            return httpx.Response(429, headers={'Retry-After': header})
        return httpx.Response(200, json=SUCCESS)

    assert run(serve) == SUCCESS
    assert clock.calls == [(PATH, 0), (PATH, expected)]


def _assert_unknown(exc, last_http_status=None):
    assert exc.status_code == 504
    assert exc.upstream_task_id == TASK_ID
    assert exc.submission_unknown is True
    assert exc.upstream_status == last_http_status
    assert TASK_ID in exc.detail and '结果未知' in exc.detail


@pytest.mark.parametrize('status,header,calls', [
    (429, '999999', [0]), (500, None, [0, 2, 4]), (200, None, [0, 2, 4]),
])
def test_deadline_bounds_get_retries_and_waits(poll, status, header, calls):
    run, clock = poll
    headers = {'Retry-After': header} if header else {}
    with pytest.raises(HTTPException) as caught:
        run(lambda request: httpx.Response(status, headers=headers, text='temporarily unavailable'), timeout=5)
    _assert_unknown(caught.value, status if status != 200 else None)
    assert clock.calls == [(PATH, at) for at in calls]
    assert clock.now == 5


def test_deadline_cancels_in_flight_get(poll):
    run, clock = poll
    cancelled = []

    async def serve(request):
        release = asyncio.Event()
        # Release after the deadline so the regression fails without hanging if the poll never cancels GETs.
        asyncio.get_running_loop().call_at(6, release.set)
        clock.now = 6
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return httpx.Response(200, json=SUCCESS)

    with pytest.raises(HTTPException) as caught:
        run(serve, timeout=5)
    _assert_unknown(caught.value)
    assert clock.calls == [(PATH, 0)]
    assert cancelled == [True]


@pytest.mark.parametrize('status', [200, 403])
def test_deadline_wins_if_get_returns_late_without_yielding(poll, status):
    run, clock = poll

    def serve(request):
        clock.now = 6
        return httpx.Response(status, json=SUCCESS)

    with pytest.raises(HTTPException) as caught:
        run(serve, timeout=5)
    _assert_unknown(caught.value)
    assert clock.calls == [(PATH, 0)]


def test_external_cancellation_is_not_poll_timeout(poll):
    run, clock = poll

    async def serve(request):
        asyncio.current_task().cancel()
        await asyncio.sleep(0)

    with pytest.raises(asyncio.CancelledError):
        run(serve)
    assert clock.calls == [(PATH, 0)]


def test_apimart_initial_delay_is_inside_deadline(poll, monkeypatch):
    run, clock = poll
    monkeypatch.setattr(generation, 'APIMART_IMAGE_TASK_TIMEOUT', 5)
    monkeypatch.setattr(generation, 'APIMART_IMAGE_INITIAL_POLL_DELAY', 7)
    with pytest.raises(HTTPException) as caught:
        run(lambda request: pytest.fail('GET after deadline'), provider={**PROVIDER, 'protocol': 'apimart'})
    _assert_unknown(caught.value)
    assert clock.calls == []
    assert clock.now == 5


@pytest.mark.parametrize('status', [400, 401, 403, 409, 422])
def test_other_client_errors_are_terminal_and_keep_identity(poll, status):
    run, clock = poll
    with pytest.raises(httpx.HTTPStatusError) as caught:
        run(lambda request: httpx.Response(status, text='<html>request rejected</html>'))
    assert caught.value.response.status_code == status
    assert caught.value.upstream_status == status
    assert caught.value.upstream_task_id == TASK_ID
    assert not getattr(caught.value, 'submission_unknown', False)
    assert clock.calls == [(PATH, 0)]


def test_explicit_failed_payload_is_terminal(poll):
    run, clock = poll
    with pytest.raises(HTTPException) as caught:
        run(lambda request: httpx.Response(200, json={'status': 'FAILED', 'message': 'provider failed task'}))
    assert caught.value.status_code == 502
    assert caught.value.upstream_task_id == TASK_ID
    assert 'provider failed task' in caught.value.detail
    assert not getattr(caught.value, 'submission_unknown', False)
    assert clock.calls == [(PATH, 0)]


@pytest.mark.parametrize('statuses,terminal', [([404, 200], False), ([404, 503, 404], True)])
def test_not_found_debounce_counts_task_observations(poll, statuses, terminal):
    run, clock = poll

    def serve(request):
        status = statuses[len(clock.calls) - 1]
        return httpx.Response(status, json=SUCCESS if status == 200 else {})

    if terminal:
        with pytest.raises(HTTPException) as caught:
            run(serve)
        assert caught.value.status_code == 502
        assert caught.value.upstream_task_id == TASK_ID
        assert 'NOT_FOUND' in caught.value.detail
        assert not getattr(caught.value, 'submission_unknown', False)
    else:
        assert run(serve) == SUCCESS
    assert clock.calls == [(PATH, 2 * index) for index in range(len(statuses))]


def test_raw_query_preserves_legacy_retry_policy_and_status(poll):
    run, clock = poll

    def serve(request):
        return httpx.Response(503 if len(clock.calls) == 1 else 429, headers={'Retry-After': '20'})

    with pytest.raises(httpx.HTTPStatusError) as caught:
        run(serve, raw=True)
    assert caught.value.response.status_code == 429
    assert clock.calls == [(PATH, 0), (PATH, 1.2)]
