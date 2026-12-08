import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tests import test_project_video_generation as fixtures


@pytest.fixture
def video_admission_544(monkeypatch):
    from app.services import generation

    harness = fixtures.ProjectVideoGenerationContractTests()
    harness.setUp()
    sent = []
    submitted = threading.Event()
    finish = threading.Event()
    local = fixtures.Path(harness.temp_dir.name) / 'result.mp4'
    local.write_bytes(fixtures.small_structural_mp4())

    async def receive_544(request):
        assert request.url.host == 'video.example.invalid'
        assert request.method == 'POST'
        sent.append(str(request.url))
        submitted.set()
        import asyncio
        assert await asyncio.to_thread(finish.wait, 15), 'test did not release provider'
        return httpx.Response(200, json=getattr(harness, 'video_response', {'videos': ['/output/result.mp4']}))

    monkeypatch.setattr(fixtures.main, 'load_api_providers', lambda: harness.providers)
    monkeypatch.setattr(generation, '_create_upstream_async_client', lambda *args, **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(receive_544)))
    monkeypatch.setattr(fixtures.main, 'output_file_from_url', lambda url: local if url == '/output/result.mp4' else None)
    with fixtures.main.CANVAS_TASK_LOCK:
        old_tasks = set(fixtures.main.CANVAS_TASKS)
    try:
        yield harness, sent, submitted, finish
    finally:
        finish.set()
        with fixtures.main.CANVAS_TASK_LOCK:
            new_futures = [future for key, future in fixtures.main.PROJECT_VIDEO_GENERATION_FUTURES.items() if key not in old_tasks]
        for future in new_futures:
            future.result(timeout=15)
        # #667：测试里模拟重启时直接把新 store 交给 main，由这里的 tearDown 还原成 setUp 之前的值。不能用
        # monkeypatch：它在 tearDown 之后才撤销，会把 main 改回 setUp 里那个已经关闭、目录已删的 store。
        harness.tearDown()


def test_video_same_key_replays_before_and_after_restart_544(video_admission_544, monkeypatch):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video idempotency')
    harness.add_result_node(project)
    endpoint = f"/api/project-library/{project['id']}/video-generation-tasks"
    payload = harness.payload(idempotency_key='lost-reply-544')
    with ThreadPoolExecutor(max_workers=2) as callers:
        requests = [callers.submit(harness.client.post, endpoint, json=payload) for _ in range(2)]
        replies = [request.result(timeout=12) for request in requests]
    try:
        assert [reply.status_code for reply in replies] == [202, 202], [reply.text for reply in replies]
        task_id = replies[0].json()['task_id']
        assert replies[1].json()['task_id'] == task_id
        assert submitted.wait(10)
        assert len(posts) == 1
        changed = harness.client.post(endpoint, json={**payload, 'prompt': 'different command'})
        assert changed.status_code == 409
        assert changed.json()['detail']['code'] == 'video_generation_idempotency_conflict'
    finally:
        finish.set()
    assert harness.wait_for_task(task_id)['status'] == 'succeeded'
    with fixtures.main.CANVAS_TASK_LOCK:
        fixtures.main.CANVAS_TASKS.pop(task_id, None)
    root = fixtures.Path(harness.temp_dir.name) / 'projects'
    harness.store.close()
    harness.store = fixtures.ProjectStore(root, snapshot_delay=0)
    fixtures.main.FIREFLY_PROJECT_STORE = harness.store
    monkeypatch.setattr(fixtures.main, 'load_api_providers', lambda: pytest.fail('replay must not preflight providers'))
    revision = harness.store.open_project(project['id'])['canvas']['revision']
    replay = harness.client.post(endpoint, json={**payload, 'base_revision': revision})
    assert replay.status_code == 202, replay.text
    assert replay.json()['task_id'] == task_id
    assert replay.json()['status'] == 'succeeded'
    assert len(posts) == 1


@pytest.mark.parametrize('evidence', [
    pytest.param({}, id='legacy-cannot-prove-unsent'),
    pytest.param({'video_submission_state': 'dispatching', 'provider_task': {'task_id': 'accepted-dispatch-544'}},
                 id='durable-dispatch-with-receipt'),
    pytest.param({'video_submission_state': 'registered', 'submission_unknown': True}, id='unknown-despite-registration-marker'),
    pytest.param({'video_submission_state': 'registered', 'provider_task': {'task_id': 'accepted-544'}},
                 id='receipt-despite-registration-marker'),
])
def test_video_durable_pending_replay_requires_no_provider_preflight_544(video_admission_544, monkeypatch, evidence):
    harness, posts, _, _ = video_admission_544
    project = harness.store.create_project('video pending admission')
    harness.add_result_node(project)
    task_id = 'project_vid_544_pending'
    payload = harness.payload(idempotency_key='durable-544')
    canonical = fixtures.main.ProjectVideoGenerationRequest(**payload).model_dump()
    selected_provider = harness.providers[0]
    harness.store.begin_media_generation(project['id'], payload['result_node_id'], {
        'taskId': task_id, 'kind': 'video', 'count': 1, 'providerId': selected_provider['id'],
        'model': selected_provider['video_models'][0], 'requestPayload': canonical, **evidence,
    }, base_revision=1, media_kind='video')
    harness.store.flush(project['id'])
    root = harness.store.root
    harness.store.close()
    harness.store = fixtures.ProjectStore(root, snapshot_delay=0)
    fixtures.main.FIREFLY_PROJECT_STORE = harness.store
    monkeypatch.setattr(fixtures.main, 'load_api_providers', lambda: pytest.fail('durable admission should precede preflight'))
    endpoint = f"/api/project-library/{project['id']}/video-generation-tasks"
    replay = harness.client.post(endpoint, json=payload)
    assert replay.status_code == 202, replay.text
    assert replay.json()['task_id'] == task_id
    blocked = harness.client.post(endpoint, json={**payload, 'base_revision': 2, 'idempotency_key': 'new-544'})
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()['detail']['code'] == 'video_generation_node_active'
    assert posts == []


@pytest.mark.parametrize('after_canvas_replacement', [False, True])
def test_video_failed_durable_registration_releases_pending_544(video_admission_544, monkeypatch, after_canvas_replacement):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video registration flush failure')
    project_id = project['id']
    harness.add_result_node(project)
    endpoint = f'/api/project-library/{project_id}/video-generation-tasks'
    payload = harness.payload(idempotency_key='flush-failure-544')
    harness.store.flush(project_id)
    original_flush = harness.store.flush
    published = []

    def fail_registration_flush(target):
        if target == project_id and not published:
            canvas = harness.store.open_project(project_id)['canvas']
            published.append(canvas['nodes'][0]['pendingTasks'][0]['taskId'])
            if after_canvas_replacement:
                original_flush(target)
            raise OSError('injected flush failure (private details)')
        return original_flush(target)

    monkeypatch.setattr(harness.store, 'flush', fail_registration_flush)
    client = fixtures.TestClient(fixtures.main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'},
                                 raise_server_exceptions=False)
    try:
        failed = client.post(endpoint, json=payload)
    finally:
        client.close()
    assert len(published) == 1 and not submitted.is_set() and posts == []
    canvas = harness.store.open_project(project_id)['canvas']
    assert not canvas['nodes'][0].get('pendingTasks'), canvas['nodes'][0]
    assert failed.status_code == 503, failed.text
    assert failed.json()['detail']['code'] == 'video_generation_registration_failed'
    assert 'private details' not in failed.text
    with fixtures.main.CANVAS_TASK_LOCK:
        assert published[0] not in fixtures.main.CANVAS_TASKS
    assert posts == []

    fresh = harness.client.post(endpoint, json={**payload, 'base_revision': canvas['revision']})
    assert fresh.status_code == 202, fresh.text
    assert fresh.json()['task_id'] != published[0]
    finish.set()
    assert harness.wait_for_task(fresh.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 1


def test_video_admission_retries_cleanup_after_registration_compensation_fails_544(video_admission_544, monkeypatch):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video registration storage unavailable')
    project_id = project['id']
    harness.add_result_node(project)
    endpoint = f'/api/project-library/{project_id}/video-generation-tasks'
    payload = harness.payload(idempotency_key='compensation-failure-544')
    harness.store.flush(project_id)
    original_flush = harness.store.flush

    def fail_after_canvas_replacement(target):
        original_flush(target)
        raise OSError('injected registration flush failure')

    def fail_compensation(*args, **kwargs):
        raise OSError('injected cleanup persistence failure')

    with monkeypatch.context() as patch:
        patch.setattr(harness.store, 'flush', fail_after_canvas_replacement)
        patch.setattr(harness.store, 'fail_media_generation', fail_compensation)
        registration = harness.client.post(endpoint, json=payload)
        assert registration.status_code == 503, registration.text
        assert registration.json()['detail']['code'] == 'video_generation_registration_failed'
        canvas = harness.store.open_project(project_id)['canvas']
        old_task = canvas['nodes'][0]['pendingTasks'][0]['taskId']
        assert not submitted.is_set() and posts == []
        payload['base_revision'] = canvas['revision']

        patch.setattr(fixtures.main, 'load_api_providers', lambda: pytest.fail('blocked cleanup must precede preflight'))
        unavailable = harness.client.post(endpoint, json=payload)
        assert unavailable.status_code == 503, unavailable.text
        assert unavailable.json()['detail']['code'] == 'video_generation_reservation_cleanup_failed'
        assert not submitted.is_set() and posts == []

    authorized = harness.client.post(endpoint, json=payload)
    assert authorized.status_code == 202, authorized.text
    assert authorized.json()['task_id'] != old_task
    finish.set()
    assert harness.wait_for_task(authorized.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 1


@pytest.mark.parametrize('request_has_current_revision', [False, True])
def test_video_admission_reaps_registered_reservation_after_restart_544(video_admission_544, monkeypatch, request_has_current_revision):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video process stopped before dispatch')
    project_id = project['id']
    harness.add_result_node(project)
    old_task = 'project_vid_544_registered_before_restart'
    payload = harness.payload(idempotency_key='never-sent-544')
    canonical = fixtures.main.ProjectVideoGenerationRequest(**payload).model_dump()
    selected_provider = harness.providers[0]
    harness.store.begin_media_generation(project_id, payload['result_node_id'], {
        'taskId': old_task, 'kind': 'video', 'count': 1, 'providerId': selected_provider['id'],
        'model': selected_provider['video_models'][0], 'requestPayload': canonical,
        'video_submission_state': 'registered',
    }, base_revision=1, media_kind='video')
    harness.store.flush(project_id)
    root = harness.store.root
    harness.store.close()
    harness.store = fixtures.ProjectStore(root, snapshot_delay=0)
    fixtures.main.FIREFLY_PROJECT_STORE = harness.store
    endpoint = f'/api/project-library/{project_id}/video-generation-tasks'
    canvas = harness.store.open_project(project_id)['canvas']
    assert canvas['nodes'][0]['pendingTasks'][0]['taskId'] == old_task
    assert not submitted.is_set() and posts == []

    if not request_has_current_revision:
        denied = harness.client.post(endpoint, json=payload)
        assert denied.status_code == 409, denied.text
        canvas = denied.json()['detail']['canvas']
        assert not canvas['nodes'][0].get('pendingTasks'), canvas['nodes'][0]
        assert not submitted.is_set() and posts == []

    authorized = harness.client.post(endpoint, json={**payload, 'base_revision': canvas['revision']})
    assert authorized.status_code == 202, authorized.text
    assert authorized.json()['task_id'] != old_task
    finish.set()
    assert harness.wait_for_task(authorized.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 1


def test_video_orphaned_dispatch_without_receipt_requires_acknowledgement_544(video_admission_544, monkeypatch):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video process stopped during dispatch')
    project_id = project['id']
    harness.add_result_node(project)
    old_task = 'project_vid_544_dispatching_before_restart'
    payload = harness.payload(idempotency_key='dispatched-544')
    canonical = fixtures.main.ProjectVideoGenerationRequest(**payload).model_dump()
    selected_provider = harness.providers[0]
    harness.store.begin_media_generation(project_id, payload['result_node_id'], {
        'taskId': old_task, 'kind': 'video', 'count': 1, 'providerId': selected_provider['id'],
        'model': selected_provider['video_models'][0], 'requestPayload': canonical,
        'video_submission_state': 'dispatching',
    }, base_revision=1, media_kind='video')
    harness.store.flush(project_id)
    root = harness.store.root
    harness.store.close()
    harness.store = fixtures.ProjectStore(root, snapshot_delay=0)
    fixtures.main.FIREFLY_PROJECT_STORE = harness.store
    endpoint = f'/api/project-library/{project_id}/video-generation-tasks'
    retry = {**payload, 'idempotency_key': 'after-dispatch-544', 'base_revision': 2}

    with monkeypatch.context() as patch:
        patch.setattr(fixtures.main, 'load_api_providers', lambda: pytest.fail('unconfirmed retry must precede preflight'))
        blocked = harness.client.post(endpoint, json=retry)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()['detail']['code'] == 'video_submission_unknown'
        assert blocked.json()['detail']['task_id'] == old_task
        assert blocked.json()['detail']['can_recover'] is False
        replay = harness.client.post(endpoint, json=payload)
        assert replay.status_code == 202, replay.text
        assert replay.json()['task_id'] == old_task
        assert replay.json()['status'] == 'failed'
        assert not submitted.is_set() and posts == []

    canvas = harness.store.open_project(project_id)['canvas']
    assert not canvas['nodes'][0].get('pendingTasks')
    assert canvas['history'][-1]['submission_unknown'] is True
    authorized = harness.client.post(endpoint, json={**retry, 'base_revision': canvas['revision'], 'acknowledge_possible_charge': True})
    assert authorized.status_code == 202, authorized.text
    assert authorized.json()['task_id'] != old_task
    snapshotted = authorized.json()['registered_node']['pendingTasks'][0]['requestPayload']
    assert 'acknowledge_possible_charge' not in snapshotted
    finish.set()
    assert harness.wait_for_task(authorized.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 1


def test_video_active_node_rejects_new_keys_and_legacy_requests_544(video_admission_544):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video active admission')
    harness.add_result_node(project)
    endpoint = f"/api/project-library/{project['id']}/video-generation-tasks"
    first = harness.client.post(endpoint, json=harness.payload(idempotency_key='first-544'))
    assert first.status_code == 202, first.text
    try:
        assert submitted.wait(10)
        durable = json.loads((harness.store.root / project['id'] / 'canvas.json').read_text(encoding='utf-8'))
        assert durable['nodes'][0]['pendingTasks'][0]['video_submission_state'] == 'dispatching'
        revision = harness.store.open_project(project['id'])['canvas']['revision']
        for key in ('second-544', ''):
            blocked = harness.client.post(endpoint, json=harness.payload(idempotency_key=key, base_revision=revision))
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()['detail']['code'] == 'video_generation_node_active'
        assert len(posts) == 1
    finally:
        finish.set()
    assert harness.wait_for_task(first.json()['task_id'])['status'] == 'succeeded'
    revision = harness.store.open_project(project['id'])['canvas']['revision']
    next_run = harness.client.post(endpoint, json=harness.payload(idempotency_key='second-544', base_revision=revision))
    assert next_run.status_code == 202, next_run.text
    assert next_run.json()['task_id'] != first.json()['task_id']
    assert harness.wait_for_task(next_run.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 2


def test_video_unknown_requires_acknowledgement_without_blocking_exact_replay_544(video_admission_544, monkeypatch):
    harness, posts, _, finish = video_admission_544
    project = harness.store.create_project('video unknown acknowledgement')
    project_id = project['id']
    harness.add_result_node(project)
    endpoint = f'/api/project-library/{project_id}/video-generation-tasks'
    payload = harness.payload(idempotency_key='unknown-544')
    harness.video_response = {'error': {'message': 'acceptance cannot be confirmed'}}
    finish.set()
    original = harness.client.post(endpoint, json=payload)
    assert original.status_code == 202, original.text
    task_id = original.json()['task_id']
    assert harness.wait_for_task(task_id)['submission_unknown'] is True
    assert len(posts) == 1
    revision = harness.store.open_project(project_id)['canvas']['revision']
    retry = {**payload, 'idempotency_key': 'confirmed-544', 'base_revision': revision}

    with monkeypatch.context() as patch:
        patch.setattr(fixtures.main, 'load_api_providers', lambda: pytest.fail('replay and unconfirmed retry must precede preflight'))
        replay = harness.client.post(endpoint, json={**payload, 'acknowledge_possible_charge': True})
        assert replay.status_code == 202, replay.text
        assert replay.json()['task_id'] == task_id
        denied = harness.client.post(endpoint, json=retry)
        assert denied.status_code == 409, denied.text
        assert denied.json()['detail']['code'] == 'video_submission_unknown'
        assert denied.json()['detail']['task_id'] == task_id
        legacy = harness.client.post(endpoint, json={**retry, 'idempotency_key': ''})
        assert legacy.status_code == 409, legacy.text
        assert legacy.json()['detail']['code'] == 'video_submission_unknown'
        for invalid_ack in ('true', 1):
            invalid = harness.client.post(endpoint, json={**retry, 'acknowledge_possible_charge': invalid_ack})
            assert invalid.status_code == 422, invalid.text
        assert len(posts) == 1

    del harness.video_response
    confirmed = harness.client.post(endpoint, json={**retry, 'acknowledge_possible_charge': True})
    assert confirmed.status_code == 202, confirmed.text
    assert confirmed.json()['task_id'] != task_id
    assert harness.wait_for_task(confirmed.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 2

    revision = harness.store.open_project(project_id)['canvas']['revision']
    new_generation = harness.client.post(endpoint, json={**payload, 'idempotency_key': 'after-confirmed-544', 'base_revision': revision})
    assert new_generation.status_code == 202, new_generation.text
    assert harness.wait_for_task(new_generation.json()['task_id'])['status'] == 'succeeded'
    assert len(posts) == 3
