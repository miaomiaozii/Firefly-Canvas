"""#543 return 2 §3: losing a local cancel write must not allow a second charge."""
import asyncio
from pathlib import Path

import pytest

import main
from firefly_projects import ProjectStore
from tests.test_project_fal_recovery_543 import FalImageHarness, REQUEST_ID, RESULT, STATUS, SUBMIT
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, PROVIDER_TASK


PAID_SUBMIT = ('POST', 'https://paid-images.invalid/v1/images/generations')
PAID_STATUS = ('GET', f'https://paid-images.invalid/v1/images/tasks/{PROVIDER_TASK}')
TOKENS = (b'state-token', b'result-token')


@pytest.fixture(params=['paid', 'fal'])
def accepted_image(request, tmp_path, monkeypatch):
    if request.param == 'paid':
        h = PaidImageHarness(tmp_path, monkeypatch)
        h.poll_responses.append(asyncio.CancelledError())
        task_id = h.submit()
        h.restart(task_id)
        assert h.calls == [PAID_SUBMIT, PAID_STATUS]
        try:
            yield h, task_id, h.task_url(task_id), PROVIDER_TASK
        finally:
            h.close()
    else:
        h = FalImageHarness(tmp_path, monkeypatch)
        h.restart_after_acceptance()
        try:
            yield h, h.task_id, h.task_url, REQUEST_ID
        finally:
            h.close()


def reopen(h, task_id, monkeypatch):
    if isinstance(h, PaidImageHarness):
        h.restart(task_id)
    else:
        h.forget_worker()
        h.store.close()
        h.store = ProjectStore(h.root, snapshot_delay=0)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)


def fal_sidecar(h):
    return {p: p.read_bytes() for p in Path(h.root).rglob('*') if p.is_file()
            and any(token in p.read_bytes() for token in TOKENS)}


def inject_cancel_writes(monkeypatch, *, both):
    writes = []
    real_cancel = ProjectStore.cancel_image_generation

    def cancel(store, *args, **kwargs):
        writes.append('cancel')
        if both or len(writes) == 1:
            raise OSError('fixture: cancel write failed')
        return real_cancel(store, *args, **kwargs)

    def fail(_store, *args, **kwargs):
        writes.append('fail')
        raise OSError('fixture: failure write failed')

    monkeypatch.setattr(ProjectStore, 'cancel_image_generation', cancel)
    if both:
        monkeypatch.setattr(ProjectStore, 'fail_image_generation', fail)
    return writes


def task_get(h, url, *, recover):
    response = h.client.get(f'{url}?recover={recover}')
    assert response.status_code == 200, response.text
    assert not any(token in response.content for token in TOKENS)
    return response.json()


@pytest.mark.parametrize('both', [False, True], ids=['cancel-write', 'both-writes'])
@pytest.mark.parametrize('restart', [False, True], ids=['same-process', 'reopen'])
def test_cancel_write_failure_preserves_manual_recovery(accepted_image, monkeypatch, both, restart):
    h, task_id, url, upstream_id = accepted_image
    calls = h.calls.copy()
    sidecar = fal_sidecar(h)
    if isinstance(h, FalImageHarness):
        path, = sidecar
        assert path.parent.name == 'private-image-polls'
        assert all(token in sidecar[path] for token in TOKENS)
    else:
        assert not sidecar
    writes = inject_cancel_writes(monkeypatch, both=both)

    cancel = h.client.post(url + '/cancel')
    assert cancel.status_code == 500, cancel.text
    assert not any(token in cancel.content for token in TOKENS)
    assert writes == (['cancel', 'fail'] if both else ['cancel'])
    assert fal_sidecar(h) == sidecar
    assert h.calls == calls
    if restart:
        reopen(h, task_id, monkeypatch)
        assert fal_sidecar(h) == sidecar

    # The paid case exercises retry before asserting the projection so the RED
    # also captures whether the endpoint actually submits another generation.
    task = task_get(h, url, recover=0)
    if isinstance(h, PaidImageHarness) or task.get('submission_unknown'):
        retry = h.client.post(url + '/retry')
        if retry.status_code == 202:
            retry_id = retry.json()['task_id']
            h.ids.append(retry_id)
            h.wait_terminal(retry_id)
        assert (retry.status_code, h.calls) == (409, calls), retry.text
        detail = retry.json()['detail']
        assert isinstance(detail, dict) and detail.get('code') == 'image_submission_unknown', retry.text
    assert task['status'] == 'failed' and task.get('submission_unknown') is True, task
    assert task['upstream_task_id'] == upstream_id
    assert '可能已扣费' in task['error'] and '明确终止' not in task['error']
    assert task.get('can_recover') is True, task
    assert h.calls == calls

    # A wrong account cannot be queried even when the receipt is only on disk.
    with monkeypatch.context() as provider:
        if isinstance(h, PaidImageHarness):
            provider.setattr(main, 'api_headers', lambda **_: {'Authorization': 'Bearer unrelated-fixture'})
        else:
            provider.setattr(h, 'api_key', 'unrelated-fixture')
        blocked = task_get(h, url, recover=1)
    assert blocked.get('recover', {}).get('status') == 'unknown', blocked
    assert h.calls == calls and fal_sidecar(h) == sidecar
    recovered = task_get(h, url, recover=1)
    assert recovered['status'] == 'succeeded', recovered
    assert len(recovered['result']['image_items']) == 1
    node = h.store.canvas(h.project)['nodes'][0]
    assert node['id'] == 'result-node' and len(node['images']) == 1 and not node.get('pendingTasks'), node
    assert h.calls == calls + ([PAID_STATUS] if isinstance(h, PaidImageHarness) else [STATUS, RESULT])
    assert not fal_sidecar(h)


def test_successfully_cancelled_receipt_is_not_recovered_after_reopen(accepted_image, monkeypatch):
    h, task_id, url, upstream_id = accepted_image
    calls = h.calls.copy()
    cancel = h.client.post(url + '/cancel')
    assert cancel.status_code == 200, cancel.text
    assert not fal_sidecar(h)
    for restart in (False, True):
        if restart:
            reopen(h, task_id, monkeypatch)
        task = task_get(h, url, recover=1)
        assert task['status'] == 'cancelled' and task['upstream_task_id'] == upstream_id, task
        assert '可能已扣费' in task['error'] and not task.get('can_recover')
        assert h.client.post(url + '/retry?acknowledge_possible_charge=1').status_code == 409
        assert h.calls == calls


def test_cancel_write_failure_allows_resend_only_after_explicit_ack(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses.append(asyncio.CancelledError())
        task_id = h.submit()
        h.restart(task_id)
        url = h.task_url(task_id)
        inject_cancel_writes(monkeypatch, both=False)
        assert h.client.post(url + '/cancel').status_code == 500
        h.restart(task_id)
        retry = h.client.post(url + '/retry')
        if retry.status_code == 202:
            retry_id = retry.json()['task_id']
            h.ids.append(retry_id)
            h.wait_terminal(retry_id)
        assert (retry.status_code, h.calls) == (409, [PAID_SUBMIT, PAID_STATUS]), retry.text
        assert retry.json()['detail']['code'] == 'image_submission_unknown'
        accepted = h.client.post(url + '/retry?acknowledge_possible_charge=1')
        assert accepted.status_code == 202, accepted.text
        retry_id = accepted.json()['task_id']
        h.ids.append(retry_id)
        assert h.wait_terminal(retry_id)['status'] == 'succeeded'
        assert h.calls == [PAID_SUBMIT, PAID_STATUS, PAID_SUBMIT, PAID_STATUS]
    finally:
        h.close()
