"""#543: conflicting observations at the project image task API (no real upstream)."""
import json

import httpx
import pytest

from tests.test_project_paid_image_recovery_543 import PaidImageHarness, paid_stub_output


_IMAGE = paid_stub_output()['data']
_DONE = {'status': 'completed', 'data': _IMAGE}
_CASES = [
    ('success-running', {'status': 'success', 'data': {'status': 'running'}}, 'running'),
    ('success-processing', {'status': 'success', 'data': {'status': 'processing'}}, 'running'),
    ('ok-processing', {'status': 'ok', 'data': {'status': 'processing'}}, 'running'),
    ('task-status-success-running', {'task_status': 'success', 'data': {'task_status': 'running'}}, 'running'),
    ('status-task-status-running', {'status': 'success', 'data': {'task_status': 'running'}}, 'running'),
    ('code-success-running', {'code': 'success', 'data': {'status': 'running'}}, 'running'),
    ('200-running', {'status': 200, 'data': {'status': 'running'}}, 'running'),
    ('failed-running', {'status': 'failed', 'data': {'status': 'running'}}, 'running'),
    ('success-failed', {'status': 'success', 'data': {'status': 'failed'}}, 'failed'),
    ('200-failed', {'status': 200, 'data': {'status': 'failed'}}, 'failed'),
    ('200-completed', {'status': 200, 'data': _DONE}, 'completed'),
    ('true-completed', {'status': True, 'data': _DONE}, 'completed'),
    ('running-completed', {'status': 'running', 'data': _DONE}, 'completed'),
    ('running-task-status-completed', {'status': 'running', 'data': {'task_status': 'SUCCEED', 'data': _IMAGE}}, 'completed'),
    ('0-completed', {'status': 0, 'data': _DONE}, 'completed'),
    ('image-only', {'data': _IMAGE}, 'completed'),
    ('running-with-image', {'status': 'running', 'data': _IMAGE}, 'running'),
    ('failed-with-image', {'status': 'failed', 'data': _IMAGE}, 'failed'),
    ('outer-running-with-image', {'status': 'running', 'data': {'data': _IMAGE}}, 'running'),
    ('outer-failed-with-image', {'status': 'failed', 'data': {'data': _IMAGE}}, 'failed'),
    ('inner-running-with-image', {'status': 'success', 'data': {'status': 'running', 'data': _IMAGE}}, 'running'),
    ('inner-failed-with-image', {'status': 'success', 'data': {'status': 'failed', 'data': _IMAGE}}, 'failed'),
]


def _observe(h, task):
    return {'status': task['status'], 'unknown': bool(task.get('submission_unknown')),
            'recover': (task.get('recover') or {}).get('status'), 'can_recover': bool(task.get('can_recover')),
            'images': len(h.store.canvas(h.project)['nodes'][0].get('images') or []),
            'posts': h.posts, 'gets': sum(method == 'GET' for method, _ in h.calls)}


def _retry_without_ack(h, task_url):
    retry = h.client.post(task_url + '/retry')
    if retry.status_code == 202:
        key = retry.json()['task_id']
        h.ids.append(key)
        assert h.wait_terminal(key)['status'] == 'succeeded'
    return retry.status_code


def _retrieve(h, task_url):
    response = h.client.get(task_url + '?recover=1')
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('name,body,outcome', _CASES, ids=[row[0] for row in _CASES])
def test_543_automatic_query_status(tmp_path, monkeypatch, name, body, outcome):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        h.poll_responses = [body, body]
        key = h.submit()
        task = h.wait_terminal(key)
        observed = _observe(h, task)
        h.poll_responses.clear()
        retry = _retry_without_ack(h, h.task_url(key)) if task['status'] != 'succeeded' else None
        print('STATUS543 auto', name, json.dumps({'first': observed, 'retry': retry, 'total_posts': h.posts,
                                                'total_gets': len(h.calls) - h.posts}), flush=True)
        if outcome == 'failed':
            assert observed == {'status': 'failed', 'unknown': False, 'recover': None, 'can_recover': False,
                                'images': 0, 'posts': 1, 'gets': 1}
            assert retry == 202 and h.posts == 2 and len(h.calls) - h.posts == 2
        else:
            assert observed == {'status': 'succeeded', 'unknown': False, 'recover': None, 'can_recover': False,
                                'images': 1, 'posts': 1, 'gets': 3 if outcome == 'running' else 1}
            assert retry is None and h.posts == 1
    finally:
        h.close()


@pytest.mark.parametrize('name,body,outcome', _CASES, ids=[row[0] for row in _CASES])
def test_543_manual_query_status(tmp_path, monkeypatch, name, body, outcome):
    h = PaidImageHarness(tmp_path, monkeypatch)
    try:
        # Refusing a GET does not confirm an accepted task failed or release the retry gate.
        h.poll_responses = [httpx.Response(403)]
        key = h.submit()
        pending = h.wait_terminal(key)
        assert pending['submission_unknown'] and pending['can_recover']
        assert [method for method, _ in h.calls] == ['POST', 'GET']
        h.restart(key)
        h.poll_responses = [body]
        url = h.task_url(key)
        task = _retrieve(h, url)
        observed = _observe(h, task)
        retry = _retry_without_ack(h, url) if task['status'] != 'succeeded' else None
        recovered = (_observe(h, _retrieve(h, url))
                     if observed['can_recover'] and outcome == 'running' else None)
        print('STATUS543 manual', name, json.dumps({'first': observed, 'retry': retry, 'second': recovered,
                                                  'total_posts': h.posts, 'total_gets': len(h.calls) - h.posts}), flush=True)
        assert observed['posts'] == 1 and observed['gets'] == 2
        if outcome == 'running':
            assert (observed['status'], observed['recover'], observed['unknown'], observed['can_recover'],
                    observed['images']) == ('failed', 'running', True, True, 0)
            assert retry == 409
            assert (recovered['status'], recovered['unknown'], recovered['can_recover'], recovered['images'],
                    recovered['posts'], recovered['gets']) == ('succeeded', False, False, 1, 1, 3)
        elif outcome == 'failed':
            assert (observed['status'], observed['recover'], observed['unknown'], observed['can_recover'],
                    observed['images']) == ('failed', 'failed', False, False, 0)
            assert retry == 202 and h.posts == 2 and len(h.calls) - h.posts == 3
        else:
            assert (observed['status'], observed['unknown'], observed['can_recover'], observed['images']) == (
                'succeeded', False, False, 1)
            assert retry is None and h.posts == 1
    finally:
        h.close()
