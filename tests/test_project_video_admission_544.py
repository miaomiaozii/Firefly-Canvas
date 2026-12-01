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
        return httpx.Response(200, json={'videos': ['/output/result.mp4']})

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


def test_video_durable_pending_replay_requires_no_provider_preflight_544(video_admission_544, monkeypatch):
    harness, posts, _, _ = video_admission_544
    project = harness.store.create_project('video pending admission')
    harness.add_result_node(project)
    task_id = 'project_vid_544_pending'
    payload = harness.payload(idempotency_key='durable-544')
    canonical = fixtures.main.ProjectVideoGenerationRequest(**payload).model_dump()
    selected_provider = harness.providers[0]
    harness.store.begin_media_generation(project['id'], payload['result_node_id'], {
        'taskId': task_id, 'kind': 'video', 'count': 1, 'providerId': selected_provider['id'],
        'model': selected_provider['video_models'][0], 'requestPayload': canonical,
    }, base_revision=1, media_kind='video')
    harness.store.flush(project['id'])
    root = harness.store.root
    harness.store.close()
    harness.store = fixtures.ProjectStore(root, snapshot_delay=0)
    monkeypatch.setattr(fixtures.main, 'FIREFLY_PROJECT_STORE', harness.store)
    monkeypatch.setattr(fixtures.main, 'load_api_providers', lambda: pytest.fail('durable admission should precede preflight'))
    endpoint = f"/api/project-library/{project['id']}/video-generation-tasks"
    replay = harness.client.post(endpoint, json=payload)
    assert replay.status_code == 202, replay.text
    assert replay.json()['task_id'] == task_id
    blocked = harness.client.post(endpoint, json={**payload, 'base_revision': 2, 'idempotency_key': 'new-544'})
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()['detail']['code'] == 'video_generation_node_active'
    assert posts == []


def test_video_active_node_rejects_new_keys_and_legacy_requests_544(video_admission_544):
    harness, posts, submitted, finish = video_admission_544
    project = harness.store.create_project('video active admission')
    harness.add_result_node(project)
    endpoint = f"/api/project-library/{project['id']}/video-generation-tasks"
    first = harness.client.post(endpoint, json=harness.payload(idempotency_key='first-544'))
    assert first.status_code == 202, first.text
    try:
        assert submitted.wait(10)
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
