import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler

import pytest

from tests.quiet_server import QuietThreadingHTTPServer
from tests.test_project_video_sibling_recovery_579 import (
    SUBMIT,
    _assert_outputs,
    _job,
    _poll,
    _video,
    _video_asset_path_579,
    _video_run_report_579,
    _video_terminal_report_579,
)


# The recovery harness uses this synthetic credential to authenticate the loopback requests.
_STUB_KEY_579 = 'local-stub-key'
_POST_REASON_579 = 'FF579-PROMPT 提示词不合规'
_POLL_REASONS_579 = {1: 'FF579-CONTENT 内容审核未通过', 2: 'FF579-RENDER 视频渲染失败'}
_RETAINED_579 = '已取得的视频已保留'
_POSSIBLE_CHARGE_579 = '可能已扣费'
_UNKNOWN_579 = 'video_submission_unknown'


def _submit_rejected_579():
    return 400, {'error': {'message': f'{_POST_REASON_579}\t{_STUB_KEY_579}'}}


def _query_failed_579(index):
    return 200, {'status': 'failed', 'error': f'{_POLL_REASONS_579[index]}\t{_STUB_KEY_579}'}


def _legacy_detail_579(mode, index):
    if mode == 'post':
        return f'上游视频接口错误：{_POST_REASON_579} [redacted]'
    return f'视频生成任务失败：{_POLL_REASONS_579[index]} [redacted]'


@contextmanager
def _failure_provider_579(*, posts=None, polls=None):
    calls = []
    indices = range(1, 4)
    posts = posts or {}
    polls = polls or {}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body, mime='application/json'):
            if mime == 'application/json':
                body = json.dumps(body).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            calls.append(('POST', self.path))
            index = sum(method == 'POST' for method, _ in calls)
            if self.path != SUBMIT:
                self._send(404, {})
                return
            self._send(*posts.get(index, (200, {'task_id': _job(index), 'status': 'processing'})))

        def do_GET(self):
            calls.append(('GET', self.path))
            for index in indices:
                if self.path == _poll(index):
                    default = (200, {'status': 'succeeded', 'video_url': base + _video_asset_path_579(index)})
                    self._send(*polls.get(index, default))
                    return
                if self.path == _video_asset_path_579(index):
                    self._send(200, _video(index), 'video/mp4')
                    return
            self._send(404, {})

        def log_message(self, *_args):
            pass

    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield base, calls
        finally:
            server.shutdown()
            thread.join(timeout=2)


def _checked_failure_579(report, outputs):
    task = report['task']
    history, = report['history']
    assert task['status'] == history['status'] == 'failed'
    assert task['error'] == history['error']
    assert _STUB_KEY_579 not in json.dumps(report, ensure_ascii=False)
    if outputs:
        _assert_outputs(report, outputs, 'failed')
    else:
        assert not history['outputs']
        assert not (task.get('result') or {}).get('video_items')
        assert not report['node'].get('images') and not report['node'].get('pendingTasks')
        assert not report['assets']
    return task, history


def _failure_flags_579(record):
    return {
        'submission_unknown': record.get('submission_unknown', False),
        'can_recover': record.get('can_recover', False),
        'unknown_code': record.get('code') == _UNKNOWN_579,
        'possible_charge': _POSSIBLE_CHARGE_579 in record['error'],
        'retained_notice': _RETAINED_579 in record['error'],
    }


def _expected_failure_flags_579(*, retained=False, unknown=False, recoverable=False):
    return {'submission_unknown': unknown, 'can_recover': recoverable, 'unknown_code': unknown,
            'possible_charge': unknown, 'retained_notice': retained}


@pytest.mark.parametrize('mode', ['post', 'get'], ids=['post-400', 'get-failed'])
def test_579_single_explicit_failure_keeps_exact_legacy_detail(tmp_path, mode):
    with _failure_provider_579(posts={1: _submit_rejected_579()} if mode == 'post' else None,
                               polls={1: _query_failed_579(1)} if mode == 'get' else None) as (base, calls):
        report = _video_terminal_report_579(tmp_path, base, 1, 'submit')
    assert calls == [('POST', SUBMIT)] + ([('GET', _poll(1))] if mode == 'get' else [])
    task, history = _checked_failure_579(report, [])
    assert task['error'] == _legacy_detail_579(mode, 1)
    assert _failure_flags_579(task) == _failure_flags_579(history) == _expected_failure_flags_579()


def test_579_first_batch_rejection_is_ordinary_failure_and_does_not_block_new_submission(tmp_path):
    with _failure_provider_579(posts={1: _submit_rejected_579()}) as (base, calls):
        report = _video_run_report_579(tmp_path, base, 2, 'submit')
        assert calls == [('POST', SUBMIT)]
        # Reopen the persisted failure and try a fresh key on the same node without charge acknowledgement.
        followup = _video_run_report_579(tmp_path, base, 2, 'partial')
    task, history = _checked_failure_579(report, [])
    status, reply = followup['next_submission']
    assert {'error': task['error'], 'task_flags': _failure_flags_579(task),
            'history_flags': _failure_flags_579(history), 'next_status': status} == {
        'error': _legacy_detail_579('post', 1), 'task_flags': _expected_failure_flags_579(),
        'history_flags': _expected_failure_flags_579(), 'next_status': 202,
    }
    assert reply['task_id'] != task['task_id']


@pytest.mark.parametrize(('count', 'rejected', 'failed', 'outputs'), [
    pytest.param(2, 2, (), [1], id='n2-second-post-400'),
    pytest.param(3, 2, (), [1], id='n3-second-post-400-third-unsent'),
    pytest.param(2, None, (1,), [2], id='n2-first-get-failed'),
    pytest.param(2, None, (2,), [1], id='n2-second-get-failed'),
    pytest.param(3, None, (1, 2), [3], id='n3-two-get-failures-in-slot-order'),
])
def test_579_explicit_sibling_failures_keep_video_and_numbered_sanitized_reasons(
    tmp_path, count, rejected, failed, outputs,
):
    with _failure_provider_579(posts={rejected: _submit_rejected_579()} if rejected else None,
                               polls={index: _query_failed_579(index) for index in failed}) as (base, calls):
        report = _video_terminal_report_579(tmp_path, base, count)
    expected_calls = [('POST', SUBMIT)] * (rejected or count)
    for index in range(1, rejected or count + 1):
        expected_calls.append(('GET', _poll(index)))
        if index in outputs:
            expected_calls.append(('GET', _video_asset_path_579(index)))
    assert calls == expected_calls
    task, history = _checked_failure_579(report, outputs)
    failure_slots = [('post', rejected)] if rejected else [('get', index) for index in failed]
    reasons = [f'第 {index} 条：{_legacy_detail_579(mode, index)}' for mode, index in failure_slots]
    assert {'task_flags': _failure_flags_579(task), 'history_flags': _failure_flags_579(history),
            'missing_or_repeated_reasons': [reason for reason in reasons if task['error'].count(reason) != 1]} == {
        'task_flags': _expected_failure_flags_579(retained=True),
        'history_flags': _expected_failure_flags_579(retained=True), 'missing_or_repeated_reasons': [],
    }
    if len(failed) > 1:
        assert task['error'].index('第 1 条：') < task['error'].index('第 2 条：')


@pytest.mark.parametrize(('count', 'index', 'outputs'), [
    pytest.param(1, 1, [], id='n1-first-post-no-receipt'),
    pytest.param(3, 2, [1], id='n3-second-post-no-receipt-third-unsent'),
])
def test_579_truly_ambiguous_submit_still_warns_and_blocks_new_submission(tmp_path, count, index, outputs):
    reply_without_receipt = 200, {'status': 'processing', 'message': 'FF579-NO-RECEIPT'}
    with _failure_provider_579(posts={index: reply_without_receipt}) as (base, calls):
        report = _video_run_report_579(tmp_path, base, count, 'submit')
        followup = _video_run_report_579(tmp_path, base, count, 'partial')
    expected_calls = [('POST', SUBMIT)] * index
    if outputs:
        expected_calls += [('GET', _poll(1)), ('GET', _video_asset_path_579(1))]
    assert calls == expected_calls
    task, history = _checked_failure_579(report, outputs)
    expected = _expected_failure_flags_579(retained=bool(outputs), unknown=True)
    assert _failure_flags_579(task) == _failure_flags_579(history) == expected
    status, response = followup['next_submission']
    assert status == 409
    assert response['detail']['code'] == _UNKNOWN_579
    assert response['detail']['task_id'] == task['task_id']
    assert response['detail']['can_recover'] is False


def test_579_accepted_but_unconfirmed_sibling_stays_unknown_and_recoverable(tmp_path):
    with _failure_provider_579(polls={2: (403, {'error': 'FF579-QUERY-UNAVAILABLE'})}) as (base, calls):
        report = _video_run_report_579(tmp_path, base, 2, 'submit')
        followup = _video_run_report_579(tmp_path, base, 2, 'partial')
    assert calls == [
        ('POST', SUBMIT), ('POST', SUBMIT), ('GET', _poll(1)), ('GET', _video_asset_path_579(1)),
        ('GET', _poll(2)), ('GET', '/v1/videos/generations/job-2'), ('GET', '/v1/tasks/job-2'),
    ]
    task, history = _checked_failure_579(report, [1])
    expected = _expected_failure_flags_579(retained=True, unknown=True, recoverable=True)
    assert _failure_flags_579(task) == _failure_flags_579(history) == expected
    status, response = followup['next_submission']
    assert status == 409
    assert response['detail']['code'] == _UNKNOWN_579
    assert response['detail']['task_id'] == task['task_id']
    assert response['detail']['can_recover'] is True
