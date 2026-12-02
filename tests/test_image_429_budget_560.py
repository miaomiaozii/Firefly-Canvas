"""#560 E: make actual public image tasks hit an in-memory provider, not a paid account."""
import asyncio
import base64
from collections import Counter
from email.utils import formatdate
import json
from threading import Event, Lock
import time
from types import SimpleNamespace

import httpx
import pytest

import main
from app.services import generation, generation_failures
from tests.test_fal_queue_image_mode import MODEL as FAL_MODEL, provider as fal_provider
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, PROVIDER, paid_stub_output


OUTPUT = paid_stub_output()
REFERENCE = OUTPUT['data'][0]['b64_json']
NOW = 1_800_000_000


def rejected(retry_after='0', **body):
    headers = {} if retry_after is None else {'Retry-After': retry_after}
    return httpx.Response(429, headers=headers, json=body or {'error': {'code': 'rate_limit_exceeded'}})


class Image429Harness(PaidImageHarness):
    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.provider = {**PROVIDER, 'image_model_capabilities': {'stub-square': {
            **PROVIDER['image_model_capabilities']['stub-square'], 'max_reference_images': 1,
        }}}
        self.reference = self.store.import_media(self.project, base64.b64decode(REFERENCE), 'owned.png', 'image/png')['asset_id']
        self.reply = lambda *_: rejected()
        self.delays = []
        self.calls = []
        self.started = Counter()
        self.lock = Lock()
        self.submit_path = '/v1/images/generations'
        monkeypatch.setattr(main, 'load_api_providers', lambda: [self.provider])
        monkeypatch.setattr(generation, 'asyncio', self)
        monkeypatch.setattr(generation_failures, 'time', SimpleNamespace(time=lambda: NOW))

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, delay):
        self.delays.append(delay)
        await asyncio.sleep(0)

    def transport(self, *_args, **_kwargs):
        async def serve(request):
            assert request.url.host == 'paid-images.invalid'
            body = json.loads(request.content) if request.content else {}
            prompt = body.get('prompt') or body.get('contents', [{}])[0].get('parts', [{}])[0].get('text', '')
            refs = body.get('extra_body', {}).get('image', [])
            if 'image_url' in body:
                refs = [body['image_url']]
            if 'contents' in body:
                refs = [part['inlineData']['data'] for part in body['contents'][0]['parts'] if 'inlineData' in part]
            with self.lock:
                self.calls.append((request.method, request.url.path, prompt, refs))
                if request.method == 'POST' and request.url.path == self.submit_path:
                    self.started[prompt] += 1
                index = self.started[prompt]
            result = self.reply(request, prompt, index, body)
            if asyncio.iscoroutine(result):
                return await result
            return result
        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    def submit(self, prompt='synthetic image', *, count=1, with_refs=True):
        revision = self.store.open_project(self.project)['canvas']['revision']
        response = self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': prompt, 'provider_id': self.provider['id'], 'size': '1024x1024', 'n': count,
            'reference_asset_ids': [self.reference] if with_refs else [], 'result_node_id': 'result-node',
            'base_revision': revision, 'idempotency_key': prompt,
        })
        assert response.status_code == 202, response.text
        task_id = response.json()['task_id']
        self.ids.append(task_id)
        return task_id

    def assert_refs(self):
        refs = [refs for method, path, _, refs in self.calls if method == 'POST' and path == self.submit_path]
        assert refs and [len(row) for row in refs] == [1] * len(refs)
        assert all(row[0].split(',')[-1] == REFERENCE for row in refs)


@pytest.fixture
def image_429(tmp_path, monkeypatch):
    harness = Image429Harness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.close()


@pytest.mark.parametrize('count,attempt_setting', [(1, None), (1, '20'), (4, None), (4, '20')])
def test_project_explicit_429_bound_across_slots(image_429, monkeypatch, count, attempt_setting):
    if attempt_setting is not None:
        monkeypatch.setenv('FIREFLY_PROVIDER_429_RETRY_ATTEMPTS', attempt_setting)
    assert image_429.wait_terminal(image_429.submit(count=count))['status'] == 'failed'
    image_429.assert_refs()
    assert len(image_429.calls) == count + 4
    assert image_429.delays == [1] * 4


def test_overlapping_tasks_on_same_node_get_separate_budgets(image_429):
    entered = {prompt: Event() for prompt in ('first synthetic image', 'second synthetic image')}

    async def reply(_request, prompt, index, _body):
        if index <= (4 if prompt == 'first synthetic image' else 1):
            if index == (4 if prompt == 'first synthetic image' else 1):
                entered[prompt].set()
            other = next(event for name, event in entered.items() if name != prompt)
            assert await asyncio.to_thread(other.wait, 4), 'The second real task did not overlap the first'
        return rejected()

    image_429.reply = reply
    first = image_429.submit('first synthetic image', count=4)
    assert entered['first synthetic image'].wait(4)
    second = image_429.submit('second synthetic image', count=1)
    assert first != second
    assert [image_429.wait_terminal(task_id)['status'] for task_id in (first, second)] == ['failed', 'failed']
    image_429.assert_refs()
    assert image_429.started == {'first synthetic image': 8, 'second synthetic image': 5}
    assert image_429.delays == [1] * 8


@pytest.mark.parametrize('header,seconds', [
    ('0', 1), ('0.25', 1), ('17.5', 17.5), ('3600', 60),
    (formatdate(NOW + 12, usegmt=True), 12), (formatdate(NOW + 120, usegmt=True), 60),
    (formatdate(NOW - 12, usegmt=True), 1), ('malformed', 30), (None, 1),
])
def test_project_retry_after_normalized_before_next_post(image_429, header, seconds):
    image_429.reply = lambda _request, _prompt, index, _body: rejected(header) if index == 1 else httpx.Response(200, json=OUTPUT)
    assert image_429.wait_terminal(image_429.submit())['status'] == 'succeeded'
    image_429.assert_refs()
    assert len(image_429.calls) == 2
    assert image_429.delays == [seconds]


def test_project_retry_that_would_cross_task_deadline_does_not_post(image_429, monkeypatch):
    monkeypatch.setenv('FIREFLY_IMAGE_GENERATION_TASK_TIMEOUT_SECONDS', '5')
    image_429.reply = lambda *_: rejected('60')
    assert image_429.wait_terminal(image_429.submit())['status'] == 'failed'
    image_429.assert_refs()
    assert len(image_429.calls) == 1
    assert image_429.delays == []


def test_project_retry_rechecks_deadline_after_waiting(image_429, monkeypatch):
    monkeypatch.setenv('FIREFLY_IMAGE_GENERATION_TASK_TIMEOUT_SECONDS', '5')
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(generation, 'time', SimpleNamespace(
        monotonic=lambda: clock.now, time=time.time, perf_counter=time.perf_counter,
    ))
    sleep = image_429.sleep

    async def delayed_wakeup(delay):
        clock.now += 6
        await sleep(delay)

    monkeypatch.setattr(image_429, 'sleep', delayed_wakeup)
    assert image_429.wait_terminal(image_429.submit())['status'] == 'failed'
    image_429.assert_refs()
    assert len(image_429.calls) == 1
    assert image_429.delays == [1]


@pytest.mark.parametrize('variant', ['known', 'accepted-with-429', 'read-timeout'])
def test_project_unknown_or_accepted_429_never_reposts(image_429, variant):
    def reply(request, *_):
        if variant == 'read-timeout':
            raise httpx.ReadTimeout('Synthetic no-ACK timeout', request=request)
        if variant == 'accepted-with-429':
            return rejected(task_id='not-a-rejection', status='queued')
        if request.method == 'POST':
            return httpx.Response(200, json={'task_id': 'paid-known-560', 'status': 'queued'})
        assert request.url.path == '/v1/images/tasks/paid-known-560'
        if variant == 'known' and len(image_429.calls) == 2:
            return rejected()
        return httpx.Response(200, json=OUTPUT)

    image_429.reply = reply
    terminal = image_429.wait_terminal(image_429.submit())
    assert terminal['status'] == ('succeeded' if variant == 'known' else 'failed')
    image_429.assert_refs()
    assert [method for method, *_ in image_429.calls] == (['POST', 'GET', 'GET'] if variant == 'known' else ['POST'])


@pytest.mark.parametrize('route', ['/api/online-image', '/api/canvas-image-tasks'])
@pytest.mark.parametrize('count', [1, 4])
def test_legacy_public_image_task_also_shares_four_retries(image_429, monkeypatch, route, count):
    monkeypatch.setenv('FIREFLY_PROVIDER_429_RETRY_ATTEMPTS', '20')
    monkeypatch.setattr(main, 'get_api_provider_required', lambda _provider_id: image_429.provider)
    payload = {
        'prompt': 'synthetic legacy image', 'provider_id': image_429.provider['id'],
        'model': 'stub-square', 'size': '1024x1024', 'n': count,
        'reference_images': [{'url': 'data:image/png;base64,' + REFERENCE, 'kind': 'image'}],
    }
    image_429.reply = lambda *_: rejected('0')

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'}) as client:
            response = await client.post(route, json=payload)
            if route == '/api/online-image':
                assert response.status_code == 429, response.text
                return
            assert response.status_code == 200, response.text
            task_id = response.json()['task_id']
            try:
                async with asyncio.timeout(5):
                    while (await client.get(f'{route}/{task_id}')).json()['status'] != 'failed':
                        await asyncio.sleep(0)
            finally:
                with main.CANVAS_TASK_LOCK:
                    main.CANVAS_TASKS.pop(task_id, None)

    asyncio.run(run())
    assert len(image_429.calls) == count + 4
    image_429.assert_refs()
    assert image_429.delays == [1] * 4


def test_project_fal_submit_429_keeps_existing_no_replay_policy(image_429, monkeypatch):
    image_429.provider = {**fal_provider(), 'base_url': PROVIDER['base_url']}
    image_429.submit_path = '/fal/' + FAL_MODEL

    async def public_ref(_ref):
        return 'https://refs.invalid/owned.png'

    monkeypatch.setattr(generation._svc, 'fal_reference_public_url', public_ref)
    assert image_429.wait_terminal(image_429.submit())['status'] == 'failed'
    assert image_429.calls == [('POST', image_429.submit_path, '', ['https://refs.invalid/owned.png'])]
    assert image_429.delays == []


@pytest.mark.parametrize('variant', ['gemini', 'runninghub-429', 'runninghub-query-429'])
def test_project_dedicated_adapter_retries_only_admission(image_429, monkeypatch, variant):
    if variant == 'gemini':
        image_429.provider.update(protocol='gemini', image_models=['gemini-2.5-flash-image'], image_model_capabilities={
            'gemini-2.5-flash-image': image_429.provider['image_model_capabilities']['stub-square'],
        })
        image_429.submit_path = '/v1beta/models/gemini-2.5-flash-image:generateContent'
    else:
        image_429.provider.update(protocol='runninghub', wallet_api_key='fixture-only')
        image_429.submit_path = '/openapi/v2/stub-square'
        monkeypatch.setattr(generation, 'runninghub_task_endpoint', lambda *_: 'https://paid-images.invalid' + image_429.submit_path)
        monkeypatch.setattr(generation, 'runninghub_openapi_url', lambda *_: 'https://paid-images.invalid/openapi/v2/query')

        async def definition(*_):
            return {'endpoint': 'stub-square', 'params': []}

        monkeypatch.setattr(main, 'runninghub_model_definition', definition)

        if variant == 'runninghub-query-429':
            def reply(request, _prompt, _index, body):
                if request.url.path == image_429.submit_path:
                    return httpx.Response(200, json={'taskId': 'accepted-runninghub', 'status': 'running'})
                assert body == {'taskId': 'accepted-runninghub'}
                return rejected()
            image_429.reply = reply

    task = image_429.wait_terminal(image_429.submit(with_refs=variant == 'gemini'))
    assert task['status'] == 'failed'
    if variant == 'gemini':
        image_429.assert_refs()
    if variant == 'runninghub-query-429':
        assert task['submission_unknown'] is True
        assert [path for _, path, _, _ in image_429.calls] == [image_429.submit_path, '/openapi/v2/query']
    else:
        assert len(image_429.calls) == 5
        assert image_429.delays == [1] * 4
