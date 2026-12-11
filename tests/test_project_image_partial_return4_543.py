"""#543 return 4: partial generation settles by slot, across manual queries and reloads."""
import asyncio
import base64
from collections import Counter
import io
import json
import shutil
from threading import Event
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app import services
from app.services import generation
from firefly_projects import ProjectStore


PARTIAL4_HOST = 'https://partial-return4.invalid'
PARTIAL4_REFERENCE_URL = 'https://references.invalid/partial4.png'
PARTIAL4_SUBMIT = ('POST', f'{PARTIAL4_HOST}/fal/offline/partial')
PARTIAL4_PROVIDER = {
    'id': 'partial-return4', 'name': 'Partial failure fixture', 'base_url': PARTIAL4_HOST + '/v1',
    'enabled': True, 'protocol': 'openai', 'image_request_mode': 'openai',
    'image_models': ['partial-fixture-model'], 'model_request_modes': {'partial-fixture-model': 'fal'},
    'image_model_capabilities': {'partial-fixture-model': {
        'sizes': ['1024x1024'], 'aspect_ratios': ['1:1'], 'resolutions': ['1k'], 'max_reference_images': 1,
        'fal_request': {'endpoint': 'offline/partial', 'path_prefix': 'fal', 'params': {'output_format': 'png'}},
    }},
}


def partial4_query(number, stage='status'):
    return ('GET', f'{PARTIAL4_HOST}/{stage}/{number}?token=partial4-{stage}-{number}')


def partial4_png(number):
    buffer = io.BytesIO()
    Image.new('RGB', (3, 2), (number, 0, 123)).save(buffer, format='PNG')
    return buffer.getvalue()


class PartialFailureReturn4Harness:
    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / 'isolated-projects'
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        self.project = self.store.create_project('Offline partial failure')['id']
        self.store.apply_mutations(self.project, [{'op': 'upsert_node', 'node': {
            'id': 'partial-result', 'type': 'smart-image', 'images': [],
        }}], base_revision=0)
        self.reference = self.store.import_media(self.project, partial4_png(99), 'input.png', 'image/png')
        self.endpoint = f'/api/project-library/{self.project}'
        self.monkeypatch = monkeypatch
        self.task_ids = []
        self.answers = {}
        self.output_numbers = {}
        self.interruptions = {}
        self.calls = []
        self.submissions = []
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'load_api_providers', lambda: [PARTIAL4_PROVIDER])
        monkeypatch.setattr(main, 'api_headers', lambda **_: {'Authorization': 'Bearer offline-partial-fixture'})
        monkeypatch.setattr(services, 'fal_reference_public_url', self.relay_reference)
        monkeypatch.setattr(generation, 'RESPONSES_POLL_INTERVAL', 0.01)
        monkeypatch.setattr(generation, '_create_image_transport_client', self.transport)

    async def relay_reference(self, ref):
        assert ref['asset_id'] == self.reference['asset_id']
        return PARTIAL4_REFERENCE_URL

    def transport(self, *_args, **_kwargs):
        async def serve(request):
            call = (request.method, str(request.url))
            self.calls.append(call)
            assert request.headers['Authorization'] == 'Bearer offline-partial-fixture'
            if call == PARTIAL4_SUBMIT:
                body = json.loads(request.content)
                assert body == {'image_url': PARTIAL4_REFERENCE_URL, 'output_format': 'png', 'upscale_factor': 1}
                self.submissions.append(body)
                number = len(self.submissions)
                return httpx.Response(200, json={
                    'request_id': f'partial4-{number}',
                    'status_url': partial4_query(number)[1], 'result_url': partial4_query(number, 'result')[1],
                })
            stage, suffix = request.url.path.strip('/').split('/')
            number = int(suffix)
            assert 1 <= number <= len(self.submissions) and call == partial4_query(number, stage), call
            answer = self.answers[number]
            if stage == 'result':
                assert answer == 'completed', call
                images = [{'url': 'data:image/png;base64,' + base64.b64encode(partial4_png(n)).decode()}
                          for n in self.output_numbers.get(number, (number,))]
                return httpx.Response(200, json={'images': images})
            assert stage == 'status', call
            if answer == 'interrupted':
                async with asyncio.timeout(8):
                    while not self.interruptions[number].is_set():
                        await asyncio.sleep(0.01)
                raise asyncio.CancelledError
            if answer == 'denied':
                return httpx.Response(403)
            if answer == 'failed':
                return httpx.Response(200, json={'status': 'FAILED', 'logs': ['fixture job rejected']})
            assert answer == 'completed', answer
            return httpx.Response(200, json={'status': 'COMPLETED'})

        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    def task_url(self, task_id):
        return self.endpoint + f'/image-generation-tasks/{task_id}'

    def submit(self):
        response = self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': 'Offline test prompt', 'routing_mode': 'manual', 'provider_id': PARTIAL4_PROVIDER['id'],
            'model': 'partial-fixture-model', 'size': '1024x1024', 'width': 1024, 'height': 1024,
            'aspect_ratio': '1:1', 'resolution': '1k', 'reference_asset_ids': [], 'media_type': 'image',
            'result_node_id': 'partial-result', 'base_revision': 1, 'idempotency_key': 'partial-return4', 'n': 2,
            'reference_asset_ids': [self.reference['asset_id']],
        })
        assert response.status_code == 202, response.text
        task_id = response.json()['task_id']
        self.task_ids.append(task_id)
        return task_id

    def get(self, task_id, recover=0):
        response = self.client.get(self.task_url(task_id) + f'?recover={recover}')
        assert response.status_code == 200, response.text
        return response.json()

    def forget_worker(self, task_id):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with main.CANVAS_TASK_LOCK:
                if task_id not in main.PROJECT_IMAGE_GENERATION_FUTURES:
                    main.CANVAS_TASKS.pop(task_id, None)
                    return
            time.sleep(0.01)
        pytest.fail(f'partial failure worker did not end: {self.calls}')

    def wait_terminal(self, task_id):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            task = self.get(task_id)
            if task['status'] in {'succeeded', 'partial_failed', 'failed', 'timeout'}:
                return task
            time.sleep(0.01)
        pytest.fail(f'partial failure task did not reach terminal state: {task}; {self.calls}')

    def restart(self, task_id, snapshot_root=None):
        self.forget_worker(task_id)
        self.client.close()
        self.store.close()
        if snapshot_root is not None:
            self.root = snapshot_root
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})

    def snapshot(self, task_id):
        canvas = self.store.open_project(self.project)['canvas']
        node, = canvas['nodes']
        row, = [row for row in canvas['history'] if row['task_id'] == task_id]
        return node, row

    def private_files(self):
        return list((self.root / self.project / 'private-image-polls').glob('*.json'))

    def close(self):
        try:
            for event in self.interruptions.values():
                event.set()
            for task_id in self.task_ids:
                self.forget_worker(task_id)
        finally:
            self.client.close()
            self.store.close()


@pytest.fixture
def partial_failure_return4(tmp_path, monkeypatch):
    harness = PartialFailureReturn4Harness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.close()


# Slot positions are POST identities. A denied query never reports a provider outcome.
PARTIAL4_VARIANTS = [
    pytest.param(('denied', 'denied'), (('failed', 'completed'),), id='one-click-failed-then-done'),
    pytest.param(('denied', 'denied'), (('completed', 'failed'),), id='one-click-done-then-failed'),
    pytest.param(('denied', 'denied'), (('failed', 'denied'), ('failed', 'completed')), id='two-clicks-failed-then-done'),
    pytest.param(('denied', 'denied'), (('completed', 'denied'), ('completed', 'failed')), id='two-clicks-done-then-failed'),
    pytest.param(('failed', 'denied'), (('failed', 'completed'),), id='auto-failed-manual-done'),
    pytest.param(('completed', 'denied'), (('completed', 'failed'),), id='auto-done-manual-failed'),
    pytest.param(('denied', 'denied'), (('completed', 'completed'),), id='control-both-done'),
    pytest.param(('denied', 'denied'), (('failed', 'failed'),), id='control-both-failed'),
]


def assert_partial4_terminal(h, task_id, task, expected_done, *, archived_numbers=None, partial_at_settlement=False):
    count = len(expected_done)
    if archived_numbers is None:
        archived_numbers = expected_done
    status = 'succeeded' if count == 2 else 'partial_failed' if partial_at_settlement else 'failed'
    assert task['status'] == status, (task['status'], task['error'], count)
    assert task['submission_unknown'] is False and task['can_recover'] is False
    if count == 1:
        assert task['error'].startswith('1 张图片服务商生成失败（1/2 已写回画布）：'), task['error']
    elif count == 0:
        assert task['error']
    else:
        assert task['error'] == ''
    node, row = h.snapshot(task_id)
    assert row['status'] == status and row.get('error', '') == task['error']
    assert row['submission_unknown'] is False and 'image_poll' not in row
    assert not node.get('pendingTasks') and not h.private_files()
    assert len(node.get('images', [])) == len(row['outputs']) == len(archived_numbers)
    assert {image['output_id'] for image in node.get('images', [])} == {output['output_id'] for output in row['outputs']}
    landed = []
    for item in row['outputs']:
        response = h.client.get(h.endpoint + '/media/' + item['asset_id'])
        assert response.status_code == 200
        landed.append(response.content)
    assert Counter(landed) == Counter(partial4_png(number) for number in archived_numbers)


@pytest.mark.parametrize('restart', [False, True], ids=['live', 'restarted'])
@pytest.mark.parametrize('automatic,clicks', PARTIAL4_VARIANTS)
def test_return4_partial_failure_matrix(partial_failure_return4, automatic, clicks, restart):
    h = partial_failure_return4
    h.answers.update(enumerate(automatic, 1))
    task_id = h.submit()
    initial = h.wait_terminal(task_id)
    # #727: a result already archived at settlement is partial even if a sibling still needs retrieval.
    partial_at_settlement = 'completed' in automatic
    initial_status = 'partial_failed' if partial_at_settlement else 'failed'
    assert initial['status'] == initial_status and initial.get('submission_unknown') and initial['can_recover'], (initial['error'], h.calls)
    expected_queries = [PARTIAL4_SUBMIT, PARTIAL4_SUBMIT]
    expected_queries.extend(partial4_query(n) for n in (1, 2))
    expected_queries.extend(partial4_query(n, 'result') for n, answer in enumerate(automatic, 1) if answer == 'completed')
    assert Counter(h.calls) == Counter(expected_queries)
    assert len(h.private_files()) == automatic.count('denied')

    unresolved = [number for number, outcome in enumerate(automatic, 1) if outcome == 'denied']
    for click, outcomes in enumerate(clicks):
        # For a second click, reload after the first click has pruned the settled slot.
        if restart and click == len(clicks) - 1:
            h.restart(task_id)
        h.answers.update(enumerate(outcomes, 1))
        before = len(h.calls)
        task = h.get(task_id, recover=1)
        expected = [query for n in unresolved for query in (
            [partial4_query(n), partial4_query(n, 'result')] if h.answers[n] == 'completed' else [partial4_query(n)]
        )]
        assert h.calls[before:] == expected
        unresolved = [number for number in unresolved if h.answers[number] == 'denied']
        if unresolved:
            assert task['status'] == initial_status and task['submission_unknown'] and task['can_recover']
            assert len(h.private_files()) == len(unresolved)
            assert 'image_poll' in h.snapshot(task_id)[1]

    completed = [number for number in (1, 2) if h.answers[number] == 'completed']
    assert_partial4_terminal(h, task_id, task, completed, partial_at_settlement=partial_at_settlement)
    h.store.flush(h.project)
    if restart:
        h.restart(task_id)
    before = h.calls.copy()
    stored = h.get(task_id, recover=1)
    assert_partial4_terminal(h, task_id, stored, completed, partial_at_settlement=partial_at_settlement)
    assert h.calls == before
    assert [call for call in h.calls if call[0] == 'POST'] == [PARTIAL4_SUBMIT] * 2

    h.answers.update({3: 'completed', 4: 'completed'})
    retry = h.client.post(h.task_url(task_id) + '/retry')
    if len(completed) == 2:
        assert retry.status_code == 409, retry.text
        assert h.calls == before
    elif completed:
        # #641: a resolved paid slot does not authorize submitting its successful sibling again.
        assert retry.status_code == 409, retry.text
        acknowledged = h.client.post(h.task_url(task_id) + '/retry?acknowledge_possible_charge=true')
        assert acknowledged.status_code == 409, acknowledged.text
        assert h.calls == before
    else:
        assert retry.status_code == 202, retry.text
        retry_id = retry.json()['task_id']
        h.task_ids.append(retry_id)
        assert retry_id != task_id and retry.json()['retry_of_task_id'] == task_id
        assert h.wait_terminal(retry_id)['status'] == 'succeeded'
        assert Counter(h.calls[len(before):]) == Counter([
            PARTIAL4_SUBMIT, PARTIAL4_SUBMIT, partial4_query(3), partial4_query(4),
            partial4_query(3, 'result'), partial4_query(4, 'result'),
        ])
    assert len(h.submissions) == (2 if completed else 4)
    print(f'partial4 {automatic=} {clicks=} {restart=} status={task["status"]} outputs={completed} '
          f'unknown={task["submission_unknown"]} recoverable={task["can_recover"]} '
          f'retry={retry.status_code} submits={len(h.submissions)} error={task["error"]}')


def test_return4_partial_failure_checkpoint_before_terminal(partial_failure_return4, tmp_path):
    h = partial_failure_return4
    h.interruptions[2] = Event()
    h.answers.update({1: 'failed', 2: 'interrupted'})
    task_id = h.submit()
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        node, = h.store.open_project(h.project)['canvas']['nodes']
        pending = next((row for row in node.get('pendingTasks', []) if row['taskId'] == task_id), {})
        slot = (pending.get('provider_task') or {}).get('slots', {}).get('0', {})
        if slot.get('failure') and partial4_query(2) in h.calls:
            break
        time.sleep(0.01)
    else:
        pytest.fail(f'provider-confirmed failure was not checkpointed while its sibling was running: {h.calls}')

    # Reopen the pre-terminal disk snapshot, not any history written while draining the original worker.
    h.store.flush(h.project)
    saved_root = tmp_path / 'pre-terminal-copy'
    shutil.copytree(h.root, saved_root)
    h.interruptions[2].set()
    h.restart(task_id, saved_root)
    assert not h.store.open_project(h.project)['canvas']['history']
    before = len(h.calls)
    h.answers.update({1: 'completed', 2: 'completed'})
    task = h.wait_terminal(task_id)
    assert_partial4_terminal(h, task_id, task, [2], partial_at_settlement=True)
    assert 'fixture job rejected' in task['error']
    assert h.calls[before:] == [partial4_query(2), partial4_query(2, 'result')]
    assert len(h.submissions) == 2


def test_return4_partial_failure_counts_slots_not_image_occurrences(partial_failure_return4):
    h = partial_failure_return4
    h.answers.update({1: 'denied', 2: 'denied'})
    task_id = h.submit()
    assert h.wait_terminal(task_id)['can_recover']
    h.answers.update({1: 'completed', 2: 'failed'})
    h.output_numbers[1] = (1, 9)
    task = h.get(task_id, recover=1)
    assert_partial4_terminal(h, task_id, task, [1], archived_numbers=[1, 9])
    assert len(h.submissions) == 2
