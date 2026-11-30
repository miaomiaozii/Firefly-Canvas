"""Review regressions at the paid-image task API (all upstream calls are in memory)."""
import asyncio
import io
from pathlib import Path
import zipfile

import httpx
import pytest

import main
from app.services import generation
from firefly_projects import ProjectStore
from tests.test_project_fal_recovery_543 import FalImageHarness, RESULT, STATUS, SUBMIT
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, PROVIDER_TASK, paid_stub_output


@pytest.mark.parametrize('code', [401, 403, 404, 302, 422])
def test_bound_shared_query_failure_requires_charge_ack_before_retry(tmp_path, monkeypatch, code):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses = [httpx.Response(code)] * (10 if code == 404 else 1)
        key = h.submit()
        task = h.wait_terminal(key)
        assert task.get('submission_unknown') is True, task
        assert task['upstream_task_id'] == PROVIDER_TASK
        response = h.client.post(h.task_url(key) + '/retry', json={})
        assert response.status_code == 409, response.text
    finally:
        h.close()
        assert h.posts == 1, h.calls


def test_bound_shared_manual_retrieval_recovers_after_deadline_without_new_post(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        monkeypatch.setattr(generation, 'IMAGE_TASK_TIMEOUT', 0.04)
        h.before_poll = lambda: None
        h.poll_responses = [{'status': 'running'}] * 30
        key = h.submit()
        assert h.wait_terminal(key).get('submission_unknown') is True
        h.restart(key)
        h.poll_responses.clear()
        count = len(h.calls)
        monkeypatch.setattr(main, 'api_headers', lambda **_: {'Authorization': 'Bearer different-fixture'})
        blocked = h.client.get(h.task_url(key) + '?recover=1').json()
        assert '账号已更换，无法核实' in blocked.get('recover', {}).get('error', ''), blocked
        assert len(h.calls) == count
        monkeypatch.setattr(main, 'api_headers', lambda **_: {'Authorization': 'Bearer fixture-only'})
        retrieved = h.client.get(h.task_url(key) + '?recover=1').json()
        assert retrieved['status'] == 'succeeded', retrieved
        assert len(retrieved['result']['image_items']) == 1
        assert len(h.calls) == count + 1
    finally:
        h.close()
        assert h.posts == 1, h.calls


def test_bound_manual_retrieval_adds_to_already_published_sibling(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses = [paid_stub_output(), httpx.Response(403)]
        key = h.submit(count=2)
        first = h.wait_terminal(key)
        assert first.get('submission_unknown') is True, first
        assert len(h.store.canvas(h.project)['nodes'][0]['images']) == 1
        h.restart(key)
        count = len(h.calls)
        task = h.client.get(h.task_url(key) + '?recover=1').json()
        assert task['status'] == 'succeeded', task
        images = h.store.canvas(h.project)['nodes'][0]['images']
        assert len({image['output_id'] for image in images}) == 2, images
        assert len(h.calls) == count + 1
    finally:
        h.close()
        assert h.posts == 2, h.calls


def test_bound_explicit_shared_failure_can_be_retried_without_ack(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses.append({'status': 'failed', 'error': {'message': 'provider rejected the job'}})
        key = h.submit()
        assert not h.wait_terminal(key).get('submission_unknown')
        response = h.client.post(h.task_url(key) + '/retry')
        assert response.status_code == 202, response.text
        retry_id = response.json()['task_id']
        h.ids.append(retry_id)
        assert h.wait_terminal(retry_id)['status'] == 'succeeded'
    finally:
        h.close()
        assert h.posts == 2, h.calls


@pytest.mark.parametrize('stage', ['status', 'result'])
def test_bound_fal_query_failure_requires_ack_and_keeps_manual_get(tmp_path, monkeypatch, stage):
    h = FalImageHarness(tmp_path, monkeypatch)
    try:
        replies = h.status_responses if stage == 'status' else h.result_responses
        replies.append(httpx.Response(403))
        h.submit()
        task = h.wait_terminal()
        assert task.get('submission_unknown') is True, task
        assert h.client.post(h.task_url + '/retry', json={}).status_code == 409
        h.forget_worker()
        h.store.close()
        h.store = ProjectStore(h.root, snapshot_delay=0)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
        count = len(h.calls)
        task = h.get(h.task_url + '?recover=1')
        assert task['status'] == 'succeeded', task
        assert len(task['result']['image_items']) == 1
        assert h.calls[count:] == [STATUS, RESULT], h.calls
    finally:
        h.close()
        assert h.calls.count(SUBMIT) == 1, h.calls


@pytest.mark.parametrize('kind', ['shared', 'fal'])
@pytest.mark.parametrize('write', ['once', 'always'])
def test_accepted_receipt_write_failure_does_not_stop_query(tmp_path, monkeypatch, kind, write):
    h = PaidImageHarness(tmp_path, monkeypatch) if kind == 'shared' else FalImageHarness(tmp_path, monkeypatch)
    accepted_writes = []
    original = ProjectStore.attach_media_generation_provider_task

    def attach(store, project, key, receipt):
        if any(slot.get('task_id') and not slot.get('settled') for slot in receipt.get('slots', {}).values()):
            accepted_writes.append(key)
            if write == 'always' or len(accepted_writes) == 1:
                raise OSError('synthetic receipt persistence error')
        return original(store, project, key, receipt)

    monkeypatch.setattr(ProjectStore, 'attach_media_generation_provider_task', attach)
    try:
        key = h.submit()
        task = h.wait_terminal(key) if kind == 'shared' else h.wait_terminal()
        assert task['status'] == 'succeeded', task
        assert len(task['result']['image_items']) == 1
        assert len(accepted_writes) >= 2
    finally:
        h.close()
        assert (h.posts if kind == 'shared' else h.calls.count(SUBMIT)) == 1, h.calls


def test_fal_token_stays_private_then_is_deleted(tmp_path, monkeypatch):
    h = FalImageHarness(tmp_path, monkeypatch)
    tokens = (b'state-token', b'result-token')
    try:
        h.restart_after_acceptance()
        paths = [p for p in Path(h.root).rglob('*') if p.is_file() and any(t in p.read_bytes() for t in tokens)]
        assert len(paths) == 1 and paths[0].parent.name == 'private-image-polls', paths
        response = h.client.get(h.endpoint)
        assert not any(t in response.content for t in tokens)
        package = h.client.get(h.endpoint + '/export')
        assert package.status_code == 200, package.text
        with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
            assert all(not any(t in archive.read(name) for t in tokens) for name in archive.namelist())
        assert h.wait_terminal()['status'] == 'succeeded'
        h.forget_worker()
        h.store.flush(h.project)
        assert all(not any(t in p.read_bytes() for t in tokens) for p in Path(h.root).rglob('*') if p.is_file())
    finally:
        h.close()
        assert h.calls.count(SUBMIT) == 1 and h.calls.count(STATUS) >= 1, h.calls


def test_restarted_task_can_be_cancelled_without_provider_query(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses = [asyncio.CancelledError()]
        key = h.submit()
        h.restart(key)
        calls = list(h.calls)
        response = h.client.post(h.task_url(key) + '/cancel')
        assert response.status_code == 200, response.text
        task = h.client.get(h.task_url(key) + '?recover=1').json()
        assert task['status'] == 'cancelled' and task['upstream_task_id'] == PROVIDER_TASK, task
        assert '可能已扣费' in task['error']
        assert h.calls == calls
    finally:
        h.close()
        assert h.posts == 1, h.calls
