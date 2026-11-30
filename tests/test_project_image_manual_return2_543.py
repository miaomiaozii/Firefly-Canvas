"""#543: verify manual recovery through the task API without another upstream submit."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import httpx
import pytest

import main  # Initialize project route bindings before importing the router.
from app.routers import api_project_library
from app.services import generation
from tests.test_project_fal_recovery_543 import FalImageHarness, RESULT, STATUS, SUBMIT
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, paid_stub_output


@pytest.mark.parametrize('status,wrapped', [('running', False), ('running', True), ('failed', False), ('finished-ish', False)])
def test_manual_shared_image_requires_authoritative_status(tmp_path, monkeypatch, status, wrapped):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses = [httpx.Response(403)]
        key = h.submit()
        assert h.wait_terminal(key)['submission_unknown']
        h.restart(key)
        url = h.task_url(key)
        pending = h.client.get(url + '?recover=0').json()
        output = paid_stub_output()
        h.poll_responses = [{'status': status, 'data': output} if wrapped else {**output, 'status': status}]
        count = len(h.calls)
        result = h.client.get(url + '?recover=1').json()
        assert result['status'] == 'failed', result
        assert len(h.calls) == count + 1
        assert not h.store.canvas(h.project)['nodes'][0].get('images')
        assert pending.get('can_recover') is True
        assert result['recover']['status'] == {'finished-ish': 'unknown'}.get(status, status)
        if status == 'failed':
            assert not result.get('can_recover') and not result.get('submission_unknown')
            assert h.client.get(url + '?recover=1').json()['status'] == 'failed'
            assert len(h.calls) == count + 1
        else:
            assert result['can_recover'] and result['submission_unknown']
            assert h.client.get(url + '?recover=1').json()['status'] == 'succeeded'
            assert len(h.calls) == count + 2
    finally:
        h.close()
        assert h.posts == 1, h.calls


@pytest.mark.parametrize('status', ['IN_PROGRESS', 'FAILED'])
def test_manual_fal_queries_status_before_result(tmp_path, monkeypatch, status):
    h = FalImageHarness(tmp_path, monkeypatch)
    try:
        h.status_responses.append(httpx.Response(403))
        h.submit()
        assert h.wait_terminal()['submission_unknown']
        h.status_responses.append({'status': status, 'images': [{'url': 'https://unused.invalid/fixture.png'}]})
        result = h.get(h.task_url + '?recover=1')
        assert h.calls == [SUBMIT, STATUS, STATUS], h.calls
        assert result['recover']['status'] == ('running' if status == 'IN_PROGRESS' else 'failed')
        private_receipts = list(Path(h.root).glob('*/private-image-polls/*.json'))
        assert bool(private_receipts) == (status == 'IN_PROGRESS')
        if status == 'IN_PROGRESS':
            assert h.get(h.task_url + '?recover=1')['status'] == 'succeeded'
            assert h.calls[-2:] == [STATUS, RESULT]
    finally:
        h.close()


@pytest.mark.parametrize('archive_failure', [False, True])
def test_manual_image_checks_all_unsettled_slots_once(tmp_path, monkeypatch, archive_failure):
    h = PaidImageHarness(tmp_path, monkeypatch)
    manual = False
    selected = []
    archive = api_project_library.archive_project_generated_image

    async def save(project, candidate, ordinal):
        if archive_failure and selected[-1:] == ['1']:
            raise OSError('synthetic first archive failure')
        return await archive(project, candidate, ordinal)

    monkeypatch.setattr(api_project_library, 'archive_project_generated_image', save)

    async def serve(request):
        h.calls.append((request.method, str(request.url)))
        if request.method == 'POST':
            return httpx.Response(200, json={'task_id': str(h.posts), 'status': 'queued'})
        index = request.url.path.rsplit('/', 1)[-1]
        if manual:
            selected.append(index)
            if index == '2' or archive_failure:
                return httpx.Response(200, json=paid_stub_output())
        return httpx.Response(403)

    monkeypatch.setattr(generation, '_create_image_transport_client', lambda *_, **__: httpx.AsyncClient(
        transport=httpx.MockTransport(serve), trust_env=False))
    try:
        key = h.submit(count=2)
        assert h.wait_terminal(key)['submission_unknown']
        h.restart(key)
        manual = True
        result = h.client.get(h.task_url(key) + '?recover=1').json()
        assert sorted(selected) == ['1', '2'], selected
        assert result['submission_unknown'] and result['can_recover']
        assert len(result['result']['image_items']) == 1
        selected.clear()
        h.client.get(h.task_url(key) + '?recover=1')
        assert selected == ['1']
    finally:
        h.close()
        assert h.posts == 2, h.calls


def test_parallel_manual_queries_do_not_expose_guard_or_duplicate_get(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    entered, release = Event(), Event()
    try:
        h.poll_responses = [httpx.Response(403)]
        key = h.submit()
        assert h.wait_terminal(key)['submission_unknown']
        h.restart(key)
        url = h.task_url(key)
        h.client.get(url + '?recover=0')

        def hold():
            entered.set()
            assert release.wait(8)

        h.before_poll = hold
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(h.client.get, url + '?recover=1')
            try:
                assert entered.wait(8)
                concurrent = h.client.get(url + '?recover=1')
                assert concurrent.status_code == 200 and '_manual_image_poll' not in concurrent.json()
                assert len(h.calls) == 3, h.calls
            finally:
                release.set()
            assert future.result(timeout=8).json()['status'] == 'succeeded'
        assert len(h.calls) == 3, h.calls
    finally:
        h.close()
        assert h.posts == 1, h.calls
