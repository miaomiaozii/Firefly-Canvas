"""Attachment authority is independent of bounded replay (#562)."""
from io import StringIO
import json
from pathlib import Path
import time
from uuid import uuid4

import pytest

import main  # noqa: F401 - bind router globals before importing server modules
from app.routers import api_agent_tools as tools
from app.services import agent_host
from tests.test_agent_plan_399 import upload, workbook
from tests.test_agent_plan_apply_484 import drain, track_lifetime
from tests.test_agent_plan_present_binding_482 import binding_http
from tests.test_agent_plan_resumable_hosted_475 import (
    apply, end_response, hosted_committed_475, hosted_confirm_475, hosted_effects_475, live_http,
    operations, read, wait_record,
)


def _import(http, actor, source, *, project=None):
    return http.call('plan.import_excel', {'attachment_id': source['id']}, transport='hosted',
                     actor=actor, project=project)


def _receipt_stream(http, session, actor, *, prune):
    process = session.process
    if actor == 'codex-actor':
        process.emit({'type': 'turn.started'})
        item = {'id': 'offline-command', 'type': 'command_execution', 'command': 'offline fixture'}
        process.emit({'type': 'item.started', 'item': item})
        for i in range(5001):
            process.emit({'type': 'item.updated', 'item': {**item, 'aggregated_output': f'chunk {i}'}})
        process.emit({'type': 'item.completed', 'item': {**item, 'aggregated_output': 'done'}})
        event, marker = 'tool_execution_update', 'tool_execution_end'
    else:
        process.emit({'type': 'agent_start'})
        process.emit({'type': 'turn_start'})
        message = {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}]}
        process.emit({'type': 'message_start', 'message': message})
        for i in range(5001):
            process.emit({'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': f'chunk {i}'}})
        final = {**message, 'content': [{'type': 'text', 'text': 'final ' * (1500 if prune else 1)}]}
        process.emit({'type': 'message_end', 'message': final})
        event, marker = 'message_update', 'message_end'
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        emitted = [e for project, node, e in http.live if (project, node) == (http.project, actor)]
        if emitted and emitted[-1]['type'] == marker:
            assert sum(e['type'] == event for e in emitted) == 5001
            return
        time.sleep(.05)
    pytest.fail('Native reader did not consume the fixture stream')


@pytest.mark.parametrize('actor', ['actor', 'codex-actor'], ids=['Pi', 'Codex'])
@pytest.mark.parametrize('prune', [False, True], ids=['burst', 'whole-turn-pruned'])
def test_real_hosted_import_and_apply_after_stream(live_http, monkeypatch, actor, prune):
    http = live_http
    source = upload(http.client, http.project, 'receipt.xlsx', workbook(''), actor=actor)
    session = http.prime(actor=actor, source=source)
    assert source['id'] in session.process.stdin.getvalue()
    if actor == 'codex-actor':
        assert not session.input_branch
        session.process.emit({'type': 'thread.started', 'thread_id': str(uuid4())})
        http.wait_event(actor, 'input_branch_bound')
    branch, epoch, generation = session.input_branch, session.input_epoch, session.generation
    assert branch
    _receipt_stream(http, session, actor, prune=prune)
    if prune:
        end_response(http, session, actor)
        monkeypatch.setattr(agent_host, 'EVENTS_LOG_MAX_BYTES', 4096, raising=False)
        assert http.prime(actor=actor) is session
        assert (session.input_branch, session.input_epoch) == (branch, epoch)
        if actor == 'codex-actor':
            assert session.generation > generation
            assert session.process.argv[session.process.argv.index('resume') + 1] == branch
        assert source['id'] not in json.dumps(session.process.stdin.getvalue().splitlines()[-1:])
        history = http.records(http.project, actor)
        assert all(source['id'] not in json.dumps(r) and not r.get('input_binding') for r in history)

    ok, draft = _import(http, actor, source)
    assert ok, draft
    if prune:
        assert history[0]['event']['type'] == 'history_pruned'
    draft = http.human_merge(draft, actor=actor)
    original = session._current_turn_id
    before = hosted_effects_475(http)
    tasks = track_lifetime(monkeypatch)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    ok, pending = apply(http, draft, 'hosted', actor)
    event = http.wait_event(actor, 'confirm')['event']
    try:
        assert ok and pending['code'] == 'CONFIRM_PENDING', pending
        assert operations(http) == []
        hosted_confirm_475(http, actor, event)
        drain(http.client, tasks)
        application = read(http, draft, actor)
        assert application['state'] == 'applied', application
        receipt = application['receipt']['result']
        op, = operations(http)
        assert (op['op_id'], op['turn_id']) == (receipt['op_id'], original)
        hosted_committed_475(http, draft, actor, before, receipt)
        queued = wait_record(http, actor, lambda e: e['type'] == 'system_continuation' and e['delivery'] == 'queued')
        end_response(http, session, actor)
        sent = wait_record(http, actor, lambda e: e['type'] == 'system_continuation' and e['delivery'] == 'sent')
        assert (sent['turn_id'], sent['request_id']) == (original, queued['request_id'])
        assert sum(r['event'].get('delivery') == 'sent' for r in http.records(http.project, actor)
                   if r['event']['type'] == 'system_continuation') == 1
    finally:
        hosted_confirm_475(http, actor, event, False)
        drain(http.client, tasks)


def test_named_branch_cannot_authorize_a_new_epoch(live_http):
    http = live_http
    source = upload(http.client, http.project, 'aborted.xlsx', workbook(''))
    session = http.prime(source=source)
    branch, epoch = session.input_branch, session.input_epoch
    http.client.portal.call(http.manager.send_abort, session)
    assert session.input_branch == branch and session.input_epoch != epoch
    ok, error = _import(http, 'actor', source)
    assert not ok and error['code'] == 'FILE_NOT_ALLOWED', error


def _receipt_fixture_path(http, actor='actor'):
    from app.services.agent_attachment_receipts import RECEIPT_FILE

    return http.store._project_directory(http.project) / 'agent_nodes' / actor / RECEIPT_FILE


def _receipt_upload(http, name, *, actor='actor'):
    return upload(http.client, http.project, f'{name}.xlsx', workbook(''), actor=actor)


def _receipt_input(http, source, *, operation='steer', actor='actor', request_id=None):
    body = {'message': 'send the spreadsheet', 'attachments': [source['id']]}
    if request_id is not None:
        body['request_id'] = request_id
    return http.client.post(f'/api/projects/{http.project}/agent-nodes/{actor}/{operation}', json=body)


def _receipt_denied(http, source, *, code='FILE_NOT_ALLOWED', actor='actor', project=None):
    ok, error = _import(http, actor, source, project=project)
    assert not ok and error['code'] == code, error
    return error


def test_exact_bounded_cleanup_is_read_only_and_resend_restores_authority(live_http, monkeypatch):
    from app.services import agent_attachment_receipts as receipts

    monkeypatch.setattr(receipts, 'MAX_GRANTS', 2)
    monkeypatch.setattr(receipts, 'MAX_TOMBSTONES', 1)
    http = live_http
    old, first, second, third, never = [_receipt_upload(http, name) for name in ('old', 'one', 'two', 'three', 'never')]
    http.prime(source=old)
    ok, draft = _import(http, 'actor', old)
    assert ok, draft
    draft = http.human_merge(draft)
    http.prime(actor='other')
    http.prime(project=http.foreign)
    for source in (first, second):
        response = _receipt_input(http, source)
        assert response.status_code == 200, response.text

    path = _receipt_fixture_path(http)
    before = path.read_bytes(), path.stat().st_mtime_ns, http.state()
    document = json.loads(before[0])
    assert len(document['grants']) == 2 and len(document['cleaned']) == 1
    assert all(set(row[2]) == {'id', 'name', 'size', 'type'} for row in document['grants'])
    _receipt_denied(http, old, code='REF_REATTACH_REQUIRED')
    generic = _receipt_denied(http, never)
    assert _receipt_denied(http, old, actor='other') == generic
    assert _receipt_denied(http, old, project=http.foreign) == generic
    ok, result = apply(http, draft, 'hosted', 'actor')
    assert not ok and result['code'] == 'PLAN_STALE', result
    assert operations(http) == []
    assert (path.read_bytes(), path.stat().st_mtime_ns, http.state()) == before

    assert _receipt_input(http, third).status_code == 200
    assert _receipt_denied(http, old) == generic
    _receipt_denied(http, first, code='REF_REATTACH_REQUIRED')
    assert _receipt_input(http, old).status_code == 200
    ok, restored = _import(http, 'actor', old)
    assert ok, restored
    document = json.loads(path.read_bytes())
    assert len(document['grants']) == 2 and len(document['cleaned']) == 1
    assert document['cleaned'][0][2] == second['id']
    assert len(path.read_bytes()) <= receipts.MAX_BYTES


@pytest.mark.parametrize('post_replace', [False, True], ids=['before-replace', 'uncertain-replace'])
def test_successful_native_send_does_not_authorize_uncertain_receipts(live_http, monkeypatch, post_replace):
    from app.services import agent_attachment_receipts as receipts

    http = live_http
    old, candidate, resend = [_receipt_upload(http, name) for name in ('old', 'candidate', 'resend')]
    session = http.prime(source=old)
    path = _receipt_fixture_path(http)
    before = path.read_bytes()
    replace = receipts.os.replace

    def fail_receipt_replace(src, dst):
        if dst != path:
            return replace(src, dst)
        if post_replace:
            replace(src, dst)
        raise OSError('injected receipt replacement fault')

    with monkeypatch.context() as faults:
        faults.setattr(receipts.os, 'replace', fail_receipt_replace)
        response = _receipt_input(http, candidate)
        assert response.status_code == 200, response.text
        assert sum(candidate['id'] in line for line in session.process.stdin.getvalue().splitlines()) == 1
        assert any(r.get('accepted_input') and candidate['id'] in json.dumps(r)
                   for r in http.records(http.project, 'actor'))
        assert (path.read_bytes() != before) is post_replace
        _receipt_denied(http, candidate)
        if post_replace:
            _receipt_denied(http, old)
        else:
            assert _import(http, 'actor', old)[0]
    assert _receipt_input(http, resend).status_code == 200
    assert _import(http, 'actor', resend)[0]
    _receipt_denied(http, candidate)
    assert _import(http, 'actor', old)[0] is not post_replace
    assert not list(path.parent.glob(f'.{receipts.RECEIPT_FILE}.*.tmp'))


def test_queued_and_failed_pi_writes_are_not_admissions(live_http, monkeypatch):
    http = live_http
    session = http.prime()
    queued, failed = [_receipt_upload(http, name) for name in ('queued', 'failed')]
    path = _receipt_fixture_path(http)
    response = _receipt_input(http, queued, operation='follow_up', request_id='waiting-562')
    assert response.status_code == 200, response.text
    assert queued['id'] not in session.process.stdin.getvalue() and not path.exists()
    _receipt_denied(http, queued)

    def fail_native_flush():
        raise OSError('injected native flush failure')

    with monkeypatch.context() as faults:
        faults.setattr(session.process.stdin, 'flush', fail_native_flush)
        response = _receipt_input(http, failed)
        assert response.status_code == 502, response.text
        assert failed['id'] in session.process.stdin.getvalue() and not path.exists()
    _receipt_denied(http, failed)
    end_response(http, session, 'actor')
    wait_record(http, 'actor', lambda e: e['type'] == 'user_prompt' and e.get('request_id') == 'waiting-562')
    assert queued['id'] in session.process.stdin.getvalue()
    assert _import(http, 'actor', queued)[0]
    _receipt_denied(http, failed)


def test_replay_append_failure_cannot_revoke_a_committed_receipt(live_http, monkeypatch):
    http = live_http
    source = _receipt_upload(http, 'no-replay-append')
    persist = http.manager._persist_event

    def fail_accepted_append(session, event, **kwargs):
        if kwargs.get('accepted_input'):
            return False
        return persist(session, event, **kwargs)

    monkeypatch.setattr(http.manager, '_persist_event', fail_accepted_append)
    session = http.prime(source=source)
    assert source['id'] in session.process.stdin.getvalue()
    assert all(source['id'] not in json.dumps(row) for row in http.records(http.project, 'actor'))
    assert _import(http, 'actor', source)[0]


def test_only_trusted_exact_legacy_admission_remains_readable(live_http):
    http = live_http
    session = http.prime()
    trusted, forged, stale = [_receipt_upload(http, name) for name in ('legacy', 'forged', 'stale')]

    async def seed_history():
        assert http.manager._persist_event(session, {'type': 'user_prompt', 'attachments': [stale]}, accepted_input=True)
        session.input_epoch = uuid4().hex
        assert http.manager._persist_event(session, {'type': 'user_prompt', 'attachments': [trusted]}, accepted_input=True)
        assert http.manager._persist_event(session, {'type': 'user_prompt', 'attachments': [forged],
            'accepted_input': True, 'input_epoch': session.input_epoch, 'input_branch': session.input_branch})

    http.client.portal.call(seed_history)
    path = _receipt_fixture_path(http)
    before = http.state()
    assert _import(http, 'actor', trusted)[0]
    assert _receipt_denied(http, forged) == _receipt_denied(http, stale)
    assert not path.exists() and http.state() == before


def test_failed_codex_binding_cannot_promote_the_attempt_to_a_second_thread(live_http, monkeypatch):
    http = live_http
    actor = 'codex-actor'
    source = _receipt_upload(http, 'provisional', actor=actor)
    session = http.prime(actor=actor, source=source)
    path = _receipt_fixture_path(http, actor)
    before = path.read_bytes()
    assert json.loads(before)['grants'][0][1] == f'g{session.generation}'
    _receipt_denied(http, source, actor=actor)
    with monkeypatch.context() as faults:
        faults.setattr(http.manager, '_persist_ext_session_id', lambda *args, **kwargs: False)
        session.process.emit({'type': 'thread.started', 'thread_id': str(uuid4())})
        first = http.wait_event(actor, 'input_branch_bound')
        _receipt_denied(http, source, actor=actor)
    session.process.emit({'type': 'thread.started', 'thread_id': str(uuid4())})
    second = http.wait_event(actor, 'input_branch_bound', after_seq=first['seq'])
    assert session.input_branch == second['input_branch'] != first['input_branch']
    _receipt_denied(http, source, actor=actor)
    assert path.read_bytes() == before


def test_pi_fork_hides_original_receipt_and_switch_back_recovers_it(live_http, monkeypatch):
    http = live_http
    original, forked = [_receipt_upload(http, name) for name in ('original', 'forked')]
    session = http.prime(source=original)
    epoch = session.input_epoch
    end_response(http, session, 'actor')
    process = session.process
    process.native_state.update(model={'provider': 'fixture', 'id': 'offline'}, thinkingLevel='medium',
                                isStreaming=False, isCompacting=False, pendingMessageCount=0)
    original_state = process.native_state.copy()
    fork_state = {**original_state, 'sessionId': str(uuid4()),
                  'sessionFile': str(Path(session.input_branch).with_name('fork.jsonl'))}
    original_write = process.stdin.write

    def write_branch_rpc(line):
        count = original_write(line)
        command = json.loads(line)
        kind = command['type']
        if kind in ('fork', 'switch_session'):
            if kind == 'switch_session':
                assert command['sessionPath'] == original_state['sessionFile']
            process.native_state = fork_state if kind == 'fork' else original_state
            process.emit({'type': 'response', 'command': kind, 'id': command['id'], 'success': True})
        return count

    monkeypatch.setattr(process.stdin, 'write', write_branch_rpc)
    prefix = f'/api/projects/{http.project}/agent-nodes/actor'
    response = http.client.post(f'{prefix}/fork', json={'entry_id': 'entry-562', 'name': 'Receipt fork'})
    assert response.status_code == 200, response.text
    assert session.input_branch == fork_state['sessionFile'] and session.input_epoch == epoch
    _receipt_denied(http, original)
    http.prime(source=forked)
    assert _import(http, 'actor', forked)[0]
    end_response(http, session, 'actor')

    response = http.client.post(f'{prefix}/switch-branch', json='branch-original')
    assert response.status_code == 200, response.text
    assert session.input_branch == original_state['sessionFile'] and session.input_epoch == epoch
    assert _import(http, 'actor', original)[0]
    _receipt_denied(http, forked)


def test_codex_resumed_send_cannot_move_to_a_surprising_native_thread(live_http):
    http = live_http
    actor = 'codex-actor'
    session = http.prime(actor=actor)
    original_thread = str(uuid4())
    session.process.emit({'type': 'thread.started', 'thread_id': original_thread})
    bound = http.wait_event(actor, 'input_branch_bound')
    end_response(http, session, actor)

    source = _receipt_upload(http, 'resumed', actor=actor)
    assert http.prime(actor=actor, source=source) is session
    assert session.process.argv[session.process.argv.index('resume') + 1] == original_thread
    assert _import(http, actor, source)[0]
    path = _receipt_fixture_path(http, actor)
    before = path.read_bytes()
    session.process.emit({'type': 'thread.started', 'thread_id': str(uuid4())})
    changed = http.wait_event(actor, 'input_branch_bound', after_seq=bound['seq'])
    assert session.input_branch == changed['input_branch'] != original_thread
    _receipt_denied(http, source, actor=actor)
    assert path.read_bytes() == before


def _replayed_attachment_attempt(http, monkeypatch, *, fail_original=False, fail_replay=None):
    from app.services import agent_attachment_receipts as receipts

    actor = 'codex-actor'
    earlier = _receipt_upload(http, 'before-recovery', actor=actor)
    session = http.prime(actor=actor, source=earlier)
    original = str(uuid4())
    session.process.emit({'type': 'thread.started', 'thread_id': original})
    bound = http.wait_event(actor, 'input_branch_bound')['event']['seq']
    end_response(http, session, actor)
    assert _import(http, actor, earlier)[0]

    spawn = agent_host.subprocess.Popen

    def fail_transport(*args):
        raise OSError('offline transport failure')

    replay_failed = False

    def reject_missing_rollout(argv, **kwargs):
        nonlocal replay_failed
        if 'resume' not in argv and fail_replay == 'spawn' and not replay_failed:
            replay_failed = True
            fail_transport()
        process = spawn(argv, **kwargs)
        if 'resume' in argv and argv[argv.index('resume') + 1] == original:
            process.stderr = StringIO(f'Error: no rollout found for thread id {original}\n')
        elif 'resume' not in argv and fail_replay == 'stdin' and not replay_failed:
            replay_failed = True
            process.stdin.close = fail_transport
        return process

    monkeypatch.setattr(agent_host.subprocess, 'Popen', reject_missing_rollout)
    current = _receipt_upload(http, 'current-recovery', actor=actor)
    with monkeypatch.context() as faults:
        if fail_original:
            faults.setattr(receipts, '_sync_parent', fail_transport)
        assert http.prime(actor=actor, source=current) is session
    if fail_original:
        _receipt_denied(http, current, actor=actor)
    else:
        assert _import(http, actor, current)[0]
    rejected = session.process
    assert rejected.argv[rejected.argv.index('resume') + 1] == original
    sent = rejected.stdin.getvalue()
    assert current['id'] in sent and earlier['id'] not in sent
    replacement = _reject_codex_attempt(http, session, spawned=fail_replay != 'spawn')
    assert session.process is (None if fail_replay else replacement)
    if replacement is not None:
        replayed = replacement.stdin.getvalue()
        assert '画布历史重放' in replayed and replayed.endswith(sent) and earlier['id'] not in replayed
    return session, earlier, current, bound


def _reject_codex_attempt(http, session, *, spawned=True):
    rejected, reader = session.process, session._reader_task
    rejected.returncode = 1
    rejected.stdout.lines.put('')

    async def wait_for_replay():
        await reader

    http.client.portal.call(wait_for_replay)
    replacement = http.processes[-1]
    if not spawned:
        assert replacement is rejected
        return None
    assert replacement is not rejected and 'resume' not in replacement.argv
    return replacement


def test_codex_recovery_admits_only_the_current_resubmission_after_verified_binding(live_http, monkeypatch):
    http = live_http
    actor = 'codex-actor'
    session, earlier, current, bound = _replayed_attachment_attempt(http, monkeypatch)
    rejected_thread = session.input_branch
    replacement_thread = str(uuid4())
    session.process.emit({'type': 'thread.started', 'thread_id': replacement_thread})
    replacement = http.wait_event(actor, 'input_branch_bound', after_seq=bound)
    assert session.input_branch == replacement_thread
    _receipt_denied(http, earlier, actor=actor)
    ok, draft = _import(http, actor, current)
    assert ok, draft

    session.process.emit({'type': 'thread.started', 'thread_id': rejected_thread})
    http.wait_event(actor, 'input_branch_bound', after_seq=replacement['event']['seq'])
    assert session.input_branch == rejected_thread
    assert _receipt_denied(http, earlier, actor=actor) == _receipt_denied(http, current, actor=actor)


def test_codex_recovery_does_not_expose_rejected_branch_before_binding(live_http, monkeypatch):
    http = live_http
    actor = 'codex-actor'
    _, earlier, current, _ = _replayed_attachment_attempt(http, monkeypatch)
    assert _receipt_denied(http, earlier, actor=actor) == _receipt_denied(http, current, actor=actor)


@pytest.mark.parametrize('fault', ['original-receipt', 'replacement-stdin', 'binding', 'second-signal', 'aborted'])
def test_codex_recovery_does_not_regrant_from_a_failed_or_unverified_attempt(live_http, monkeypatch, fault):
    http = live_http
    actor = 'codex-actor'
    session, earlier, current, bound = _replayed_attachment_attempt(
        http, monkeypatch, fail_original=fault == 'original-receipt',
        fail_replay='stdin' if fault == 'replacement-stdin' else None)
    if fault != 'replacement-stdin':
        if fault == 'binding':
            monkeypatch.setattr(http.manager, '_persist_ext_session_id', lambda *args, **kwargs: False)
        elif fault == 'second-signal':
            session.process.emit({'type': 'thread.started', 'thread_id': session.input_branch})
        elif fault == 'aborted':
            # Force a late signal from the cancelled process instead of fixture EOF.
            monkeypatch.setattr(session.process, 'terminate', lambda: None)
            http.client.portal.call(http.manager.send_abort, session)
        session.process.emit({'type': 'thread.started', 'thread_id': str(uuid4())})
        http.wait_event(actor, 'input_branch_bound', after_seq=bound)
    assert _receipt_denied(http, earlier, actor=actor) == _receipt_denied(http, current, actor=actor)


@pytest.mark.parametrize('first_failure', ['spawn', 'stdin', 'stop', 'flush'])
def test_later_explicit_codex_prompt_can_reverify_in_the_same_epoch(live_http, monkeypatch, first_failure):
    http = live_http
    actor = 'codex-actor'
    session, earlier, current, bound = _replayed_attachment_attempt(
        http, monkeypatch, fail_replay=first_failure if first_failure in ('spawn', 'stdin') else None)
    epoch = session.input_epoch
    candidate = str(uuid4())
    if first_failure == 'stop':
        http.client.portal.call(http.manager.stop_session, session)
    elif first_failure == 'flush':
        persist = http.manager._persist_ext_session_id

        def uncertain_flush(*args, **kwargs):
            assert persist(*args, **kwargs)
            return False

        with monkeypatch.context() as faults:
            faults.setattr(http.manager, '_persist_ext_session_id', uncertain_flush)
            session.process.emit({'type': 'thread.started', 'thread_id': candidate})
            http.wait_event(actor, 'input_branch_bound', after_seq=bound)
        end_response(http, session, actor)

    new_source = _receipt_upload(http, 'later-explicit-prompt', actor=actor)
    assert http.prime(actor=actor, source=new_source) is session
    assert session.input_epoch == epoch
    _receipt_denied(http, new_source, actor=actor)
    if first_failure != 'flush':
        _reject_codex_attempt(http, session)
    else:
        argv = session.process.argv
        assert argv[argv.index('resume') + 1] == candidate
    latest_seq = max(row['event']['seq'] for row in http.records(http.project, actor))
    session.process.emit({'type': 'thread.started', 'thread_id': candidate})
    session.process.emit({'type': 'turn.started'})
    http.wait_event(actor, 'turn_start', after_seq=latest_seq)
    _receipt_denied(http, earlier, actor=actor)
    _receipt_denied(http, current, actor=actor)
    ok, draft = _import(http, actor, new_source)
    assert ok, draft
