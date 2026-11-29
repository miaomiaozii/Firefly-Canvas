"""Hosted Codex JSONL → real project usage endpoint; only the native pipes are replaced."""
from io import StringIO

import pytest

from tests.test_agent_plan_present_binding_482 import binding_http
from app.routers import api_agent_nodes
from app.services import agent_host


ACTOR = 'codex-actor'
A = 'thread-a'
B = 'thread-b'
COUNTERS = ('input_tokens', 'output_tokens', 'cached_input_tokens',
            'cache_write_input_tokens', 'reasoning_output_tokens')
INITIAL = dict(zip(COUNTERS, (100, 20, 10, 0, 3)))
SECOND = dict(zip(COUNTERS, (170, 32, 25, 0, 7)))
THIRD = dict(zip(COUNTERS, (200, 40, 29, 0, 9)))


def codex_usage_total(http):
    response = http.client.get(f'/api/project-library/{http.project}/usage')
    assert response.status_code == 200, response.text
    summary = response.json()
    total = summary['total']
    return (summary['turns'], total['input_tokens'], total['output_tokens'],
            total['cache_read_input_tokens'], total['total_tokens'])


def start_usage_turn(http, binding):
    session = http.prime(actor=ACTOR)
    process = session.process
    assert process.host == 'codex'
    if binding is None:
        assert 'resume' not in process.argv
    else:
        assert process.argv[process.argv.index('resume') + 1] == binding
    return session, process


def wait_usage_reader(http, task):
    async def drained_usage_reader():
        await task

    http.client.portal.call(drained_usage_reader)


def finish_usage_turn(http, session, process, *, thread, usage, terminal='turn.completed',
                      repeats=1, exit_code=0, after=()):
    task = session._reader_task
    if thread is not None:
        process.emit({'type': 'thread.started', 'thread_id': thread})
    process.emit({'type': 'turn.started'})
    for _ in range(repeats):
        process.emit({'type': terminal, 'usage': usage})
    for event in after:
        process.emit(event)
    process.returncode = exit_code
    process.stdout.lines.put('')
    wait_usage_reader(http, task)


def run_usage_turn(http, *, binding=None, thread=A, usage=INITIAL, **opts):
    session, process = start_usage_turn(http, binding)
    finish_usage_turn(http, session, process, thread=thread, usage=usage, **opts)


@pytest.mark.parametrize('replacement_id', [B, A])
def test_hosted_codex_usage_records_fresh_then_delta_then_replacement(binding_http, monkeypatch, replacement_id):
    http = binding_http
    run_usage_turn(http)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)
    run_usage_turn(http, binding=A, usage=SECOND)
    assert codex_usage_total(http) == (2, 170, 32, 25, 202)

    spawn = agent_host.subprocess.Popen

    def reject_resume_at_native_boundary(argv, **kwargs):
        process = spawn(argv, **kwargs)
        if 'resume' in argv:
            process.stderr = StringIO(f'Error: no rollout found for thread id {A}\n')
        return process

    monkeypatch.setattr(agent_host.subprocess, 'Popen', reject_resume_at_native_boundary)
    session, rejected = start_usage_turn(http, A)
    reader = session._reader_task
    rejected.returncode = 1
    rejected.stdout.lines.put('')
    wait_usage_reader(http, reader)
    replacement = session.process
    assert replacement is not rejected and 'resume' not in replacement.argv
    finish_usage_turn(http, session, replacement, thread=replacement_id,
                      usage=dict(zip(COUNTERS, (40, 9, 4, 0, 1))))
    expected = (3, 210, 41, 29, 251) if replacement_id == B else (2, 170, 32, 25, 202)
    assert codex_usage_total(http) == expected


def test_hosted_codex_usage_after_host_restart_seeds_without_counting_history(binding_http, monkeypatch):
    http = binding_http
    run_usage_turn(http)
    # The canvas stores the verified native binding, not the in-process counter baseline.
    replacement = agent_host.AgentHostManager()
    monkeypatch.setattr(agent_host, 'agent_host_manager', replacement)
    monkeypatch.setattr(api_agent_nodes, 'agent_host_manager', replacement)
    http.manager = replacement
    run_usage_turn(http, binding=A, usage=SECOND)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)
    run_usage_turn(http, binding=A, usage=THIRD)
    assert codex_usage_total(http) == (2, 130, 28, 14, 158)


@pytest.mark.parametrize('case', ['failed', 'aborted', 'nonzero', 'late_failure', 'duplicate', 'missing-thread',
                                  'mismatched-thread', 'missing-counter', 'boolean', 'negative', 'nonfinite',
                                  'overflow', 'invalid-subset', 'all-zero', 'decreased', 'impossible-delta'])
def test_hosted_codex_usage_skips_uncertain_attempts(binding_http, case):
    http = binding_http
    run_usage_turn(http)
    opts = {'binding': A, 'usage': SECOND.copy()}
    if case == 'failed':
        opts.update(terminal='turn.failed', exit_code=1)
    elif case == 'aborted':
        opts.update(terminal='turn_aborted')
    elif case == 'nonzero':
        opts.update(exit_code=1)
    elif case == 'late_failure':
        opts.update(after=({'type': 'error', 'message': 'synthetic failure after completion'},))
    elif case == 'duplicate':
        opts.update(repeats=2)
    elif case in ('missing-thread', 'mismatched-thread'):
        opts.update(thread=None if case == 'missing-thread' else B)
    elif case == 'missing-counter':
        del opts['usage']['reasoning_output_tokens']
    elif case == 'boolean':
        opts['usage']['cached_input_tokens'] = True
    elif case == 'negative':
        opts['usage']['cache_write_input_tokens'] = -1
    elif case == 'nonfinite':
        opts['usage']['reasoning_output_tokens'] = float('nan')
    elif case == 'overflow':
        opts['usage']['input_tokens'] = (1 << 63) - 1
    elif case == 'invalid-subset':
        opts['usage']['cached_input_tokens'] = 171
    elif case == 'all-zero':
        opts['usage'] = dict.fromkeys(COUNTERS, 0)
    elif case == 'impossible-delta':
        opts['usage'].update(input_tokens=101, cached_input_tokens=25)
    elif case == 'decreased':
        # Even a counter not stored in SQLite must not decrease.
        opts['usage']['reasoning_output_tokens'] = 2
    run_usage_turn(http, **opts)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)
    binding = B if case == 'mismatched-thread' else A
    run_usage_turn(http, binding=binding, thread=binding, usage=THIRD)
    expected = {'decreased': (2, 130, 28, 14, 158),
                'impossible-delta': (2, 199, 28, 14, 227)}.get(case, (1, 100, 20, 10, 120))
    assert codex_usage_total(http) == expected
    fourth = dict(zip(COUNTERS, (250, 50, 30, 0, 11)))
    run_usage_turn(http, binding=binding, thread=binding, usage=fourth)
    turns, inputs, outputs, cache, total = expected
    assert codex_usage_total(http) == (turns + 1, inputs + 50, outputs + 10, cache + 1, total + 60)


def test_hosted_codex_usage_waits_for_exit_and_discards_concurrent_abort(binding_http):
    http = binding_http
    run_usage_turn(http)
    before = http.wait_event(ACTOR, 'agent_end')['event']['seq']
    session, process = start_usage_turn(http, A)
    reader = session._reader_task
    process.emit({'type': 'thread.started', 'thread_id': A})
    process.emit({'type': 'turn.started'})
    process.emit({'type': 'turn.completed', 'usage': SECOND})
    http.wait_event(ACTOR, 'agent_end', after_seq=before)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)

    def finish_aborted_process():
        process.returncode = 0
        process.stdout.lines.put('')

    process.terminate = finish_aborted_process
    response = http.client.post(f'/api/projects/{http.project}/agent-nodes/{ACTOR}/abort')
    assert response.is_success, response.text
    wait_usage_reader(http, reader)
    run_usage_turn(http, binding=A, usage=THIRD)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)


@pytest.mark.parametrize('switch_host', [False, True])
def test_hosted_codex_usage_invalidates_on_stop_or_switch(binding_http, switch_host):
    http = binding_http
    run_usage_turn(http)
    if switch_host:
        session = http.manager.conversation_session(http.project, ACTOR)
        # Exercise runtime replacement without overwriting the persisted Codex binding.
        http.client.portal.call(http.manager.select_runtime, session, 'pi')
    else:
        response = http.client.delete(f'/api/projects/{http.project}/agent-nodes/{ACTOR}')
        assert response.is_success, response.text
    run_usage_turn(http, binding=A, usage=SECOND)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)
    run_usage_turn(http, binding=A, usage=THIRD)
    assert codex_usage_total(http) == (2, 130, 28, 14, 158)


def test_hosted_codex_usage_skips_identical_snapshot_without_forgetting_it(binding_http):
    http = binding_http
    run_usage_turn(http)
    run_usage_turn(http, binding=A)
    assert codex_usage_total(http) == (1, 100, 20, 10, 120)
    run_usage_turn(http, binding=A, usage=SECOND)
    assert codex_usage_total(http) == (2, 170, 32, 25, 202)


def test_hosted_codex_usage_keeps_snapshot_and_advances_after_storage_failure(binding_http, monkeypatch):
    http = binding_http
    original = agent_host._app_main.project_store_call
    attempted = []

    def fail_first_usage_insert(method, *args, **kwargs):
        if method == 'record_usage_turn':
            attempted.append(kwargs)
            if len(attempted) == 1:
                raise OSError('synthetic telemetry failure')
        return original(method, *args, **kwargs)

    monkeypatch.setattr(agent_host._app_main, 'project_store_call', fail_first_usage_insert)
    session, process = start_usage_turn(http, None)
    submitted = session.model
    session.model = 'different-model'
    finish_usage_turn(http, session, process, thread=A, usage=INITIAL)
    assert codex_usage_total(http) == (0, 0, 0, 0, 0)
    assert attempted[0]['model'] == submitted
    run_usage_turn(http, binding=A, usage=SECOND)
    assert codex_usage_total(http) == (1, 70, 12, 15, 82)
