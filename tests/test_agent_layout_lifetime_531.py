"""Hosted layout confirmation races through the public transports and native readers (#531)."""
import asyncio
import base64
import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from uuid import uuid4

import pytest
from PIL import Image

import main
from app.routers import api_agent_tools as tools
from tests.test_agent_pi_recovery_531 import eventually_status, finish_pi_response, pi_rpc  # noqa: F401
from tests.test_agent_plan_apply_484 import drain, track_lifetime
from tests.test_agent_plan_present_binding_482 import ORIGIN, binding_http  # noqa: F401
from tests.test_agent_plan_resumable_hosted_475 import apply, hosted_confirm_475, hosted_imported_475, read, wait_record


NODES = ('left', 'middle', 'right')
ORIGINAL_X = (10, 380, 850)
LAYOUTS = {
    'align': ({'edge': 'left'}, (10, 10, 10), ['middle', 'right']),
    'distribute': ({'axis': 'x'}, (10, 430, 850), ['middle']),
}


def layout_headers(http):
    return {'X-Agent-Project': http.project, 'Origin': ORIGIN}


def layout_canvas(http):
    return http.store.canvas(http.project)


def layout_node(snapshot, node_id):
    return next(n for n in snapshot['nodes'] if n['id'] == node_id)


def positions(snapshot):
    return tuple(layout_node(snapshot, name)['x'] for name in NODES)


def human_write(http, snapshot, *nodes):
    response = http.client.patch(f'/api/project-library/{http.project}/canvas', headers=layout_headers(http),
        json={'base_revision': snapshot['revision'],
              'mutations': [{'op': 'upsert_node', 'node': n} for n in nodes]})
    assert response.status_code == 200, response.text
    updated = layout_canvas(http)
    assert updated['revision'] == snapshot['revision'] + 1 == response.json()['revision']
    return updated


def seed_layout(http):
    http.store.apply_mutations(http.project, [
        {'op': 'upsert_node', 'node': dict(id=name, type='smart-prompt', x=x, y=20, w=300, h=200)}
        for name, x in zip(NODES, ORIGINAL_X)], base_revision=layout_canvas(http)['revision'])


def layout_start(http, actor='actor'):
    seed_layout(http)
    session = http.prime(actor=actor)
    if actor == 'codex-actor':
        session.process.emit({'type': 'thread.started', 'thread_id': str(uuid4())})
        http.wait_event(actor, 'input_branch_bound')
        session.process.emit({'type': 'turn.started'})
    http.wait_event(actor, 'agent_start')
    turn = http.wait_event(actor, 'user_prompt')['event']['turn_id']
    assert turn
    return session, turn


def layout(http, transport, name='align', actor='actor'):
    args, _, _ = LAYOUTS[name]
    return http.call(f'canvas.{name}', {'node_ids': list(NODES), 'include_user_nodes': True, **args},
                     transport=transport, actor=actor)


def gate(http, name='align', actor='actor'):
    return wait_record(http, actor, lambda e: e['type'] == 'confirm' and e['tool'] == f'canvas.{name}')


def resolutions(http, event, actor='actor'):
    return [r['event'] for r in http.records(http.project, actor, 'events/page')
            if r['event']['type'] == 'confirm_resolved' and r['event']['confirm_id'] == event['confirm_id']]


def layout_resolved(http, event, approved, reason, actor='actor'):
    actual, = resolutions(http, event, actor)
    assert (actual['approved'], actual.get('reason'), actual['turn_id']) == (approved, reason, event['turn_id'])


def decide(http, event, approved, via, *, actor='actor', stale=False):
    cid = event['confirm_id']
    body = {'confirm_id': cid, 'approved': approved}
    url = f'/api/projects/{http.project}/agent-nodes/{actor}'
    if via == 'http':
        response = http.client.post(url + '/confirm', headers=layout_headers(http), json=body)
        assert response.status_code == (409 if stale else 200), response.text
        receipt = response.json()['detail'] if stale else response.json()
    else:
        with http.client.websocket_connect('ws://127.0.0.1:3198' + url + '/stream', headers={'Origin': ORIGIN}) as ws:
            assert ws.receive_json()['type'] == 'session'
            ws.send_json({'type': 'confirm', **body})
            # The endpoint processes commands in order; the next error bounds the receipt scan.
            ws.send_json([])
            receipts = []
            while True:
                message = ws.receive_json()
                if message['type'] == 'error' and message.get('code') == 'INVALID_ARGUMENT':
                    break
                if message['type'] == 'confirm_result' and message['confirm_id'] == cid:
                    receipts.append(message)
            receipt, = receipts
        assert receipt['ok'] is (not stale)
        if stale:
            assert receipt['status'] == 409
    if stale:
        assert receipt['code'] == 'CONFIRM_STALE', receipt
    else:
        assert {key: receipt[key] for key in ('ok', 'confirm_id', 'approved')} == {'ok': True, **body}


def assert_layout_window_elapsed_565(ok, receipt, event):
    assert not ok and receipt['code'] == 'LAYOUT_CONFIRM_WINDOW_ELAPSED', receipt
    assert receipt['details']['confirm_id'] == event['confirm_id']


def layout_operations(http):
    response = http.client.get(f'/api/projects/{http.project}/ops', headers=layout_headers(http))
    assert response.status_code == 200, response.text
    return response.json()['operations']


def committed(http, before, turn, name, receipt=None):
    op, = layout_operations(http)
    _, expected, touched = LAYOUTS[name]
    assert (op['tool'], op['agent_node_id'], op['turn_id'], op['touched_node_ids'], op['undone']) == (
        f'canvas.{name}', 'actor', turn, touched, False)
    if receipt is not None:
        assert (receipt['op_id'], receipt['touched_node_ids']) == (op['op_id'], touched)
    after = layout_canvas(http)
    assert after['revision'] == before['revision'] + 1
    assert positions(after) == expected
    return op, after


def no_continuation(http, actor='actor'):
    assert not any(r['event']['type'] == 'system_continuation' for r in http.records(http.project, actor))


@contextmanager
def hold_broadcast(http, monkeypatch, phase):
    reached, events = Event(), []
    release = http.client.portal.call(asyncio.Event)
    original = main.manager.broadcast_canvas_updated
    paused = None

    async def broadcast(project, *args, **kwargs):
        nonlocal paused
        await original(project, *args, **kwargs)
        if project != http.project or kwargs.get('op_id') is None:
            return
        events.append(kwargs)
        if paused is None and kwargs.get('phase') == phase:
            paused = kwargs['op_id']
            reached.set()
            await release.wait()

    monkeypatch.setattr(main.manager, 'broadcast_canvas_updated', broadcast)
    try:
        yield reached, release, events
    finally:
        http.client.portal.call(release.set)


@pytest.mark.parametrize('transport', ['rest', 'hosted'], ids=['REST', 'MCP'])
@pytest.mark.parametrize(('mode', 'approved', 'via'), [
    ('sync', True, 'http'), ('sync', False, 'ws'), ('pending', True, 'ws'),
], ids=['sync-approve', 'sync-reject', 'pending-approve'])
def test_active_response_layout_decisions(binding_http, pi_rpc, monkeypatch, transport, mode, approved, via):
    http = binding_http
    session, turn = layout_start(http)
    before = layout_canvas(http)
    native = session.process.stdin.getvalue()
    tasks = track_lifetime(monkeypatch)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01 if mode == 'pending' else 15)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(layout, http, transport)
        event = gate(http)
        assert event['turn_id'] == turn
        if mode == 'pending':
            ok, pending = request.result(timeout=5)
            assert_layout_window_elapsed_565(ok, pending, event)
        else:
            assert not request.done()
        assert layout_canvas(http) == before and layout_operations(http) == []
        decide(http, event, approved, via)
        if mode == 'sync':
            ok, receipt = request.result(timeout=5)
            assert ok is approved, receipt
            if not approved:
                assert receipt['code'] == 'CONFIRM_REJECTED'
    drain(http.client, tasks)
    layout_resolved(http, event, approved, None if approved else 'rejected')
    if approved:
        op, _ = committed(http, before, turn, 'align', receipt if mode == 'sync' else None)
        if mode == 'pending':
            delivery = http.wait_event('actor', 'system_continuation')['event']
            assert delivery['turn_id'] == turn and delivery['delivery'] == 'queued'
            assert op['op_id'] in delivery['text']
    else:
        assert layout_canvas(http) == before and layout_operations(http) == []
    assert session.process.stdin.getvalue() == native


@pytest.mark.parametrize('phase', ['start', 'end'], ids=['pre-CAS', 'post-CAS'])
@pytest.mark.parametrize(('invalidate', 'pending'), [('terminal', False), ('human-edit', False), ('terminal', True)],
                         ids=['terminal', 'human-edit', 'pending-terminal'])
def test_layout_admission_on_either_side_of_cas(binding_http, pi_rpc, monkeypatch, phase, invalidate, pending):
    http = binding_http
    session, turn = layout_start(http)
    before = layout_canvas(http)
    native = session.process.stdin.getvalue()
    tasks = track_lifetime(monkeypatch)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01 if pending else 15)
    with ThreadPoolExecutor(max_workers=1) as pool, hold_broadcast(http, monkeypatch, phase) as (reached, release, events):
        request = pool.submit(layout, http, 'hosted')
        event = gate(http)
        if pending:
            ok, receipt = request.result(timeout=5)
            assert_layout_window_elapsed_565(ok, receipt, event)
        decide(http, event, True, 'http')
        assert reached.wait(5), 'Real layout broadcast was not reached'
        if phase == 'start':
            assert layout_canvas(http) == before and layout_operations(http) == [] and resolutions(http, event) == []
            current = before
        else:
            _, current = committed(http, before, turn, 'align')
        if invalidate == 'terminal':
            finish_pi_response(session.process)
            assert http.wait_event('actor', 'agent_end')['event']['turn_id'] == turn
            eventually_status(http, 'running')
        else:
            current = human_write(http, current, dict(layout_node(current, 'middle'), y=777))
        decide(http, event, False, 'ws', stale=True)
        http.client.portal.call(release.set)
        if not pending:
            ok, receipt = request.result(timeout=5)
    drain(http.client, tasks)
    assert layout_canvas(http) == current
    if pending and phase == 'end':
        delivery = wait_record(http, 'actor', lambda e: e['type'] == 'system_continuation' and e['delivery'] == 'sent')
        assert delivery['turn_id'] == turn
        ok, receipt = True, json.loads(delivery['text'].split('：', 1)[1])
        assert [cmd['message'] for cmd in pi_rpc[0] if cmd['type'] == 'prompt'][-1] == delivery['text']
    else:
        assert session.process.stdin.getvalue() == native
        no_continuation(http)
    assert [frame['phase'] for frame in events] == ['start', 'end']
    start_frame, end_frame = events
    assert start_frame['op_id'] == end_frame['op_id']
    if phase == 'start':
        if not pending:
            assert not ok and receipt['code'] == 'CONFIRM_STALE', receipt
        assert start_frame['touched_node_ids'] == LAYOUTS['align'][2] and end_frame['touched_node_ids'] == []
        assert positions(current) == ORIGINAL_X and layout_operations(http) == []
        layout_resolved(http, event, False, 'turn_ended' if invalidate == 'terminal' else 'canvas_changed')
        undo = http.client.post(f'/api/projects/{http.project}/ops/undo', headers=layout_headers(http),
                               json={'op_id': start_frame['op_id']})
        assert undo.status_code == 404, undo.text
    else:
        assert ok and receipt['op_id'] == start_frame['op_id'], receipt
        assert end_frame['touched_node_ids'] == receipt['touched_node_ids'] == LAYOUTS['align'][2]
        layout_resolved(http, event, True, None)
        undo = http.client.post(f'/api/projects/{http.project}/ops/undo', headers=layout_headers(http), json={'turn_id': turn})
        assert undo.status_code == 200 and undo.json()['reverted'] == [receipt['op_id']], undo.text
        reverted, = layout_operations(http)
        assert reverted['undone'] and reverted['turn_id'] == turn
        final = layout_canvas(http)
        assert final['revision'] == current['revision'] + 1 and positions(final) == ORIGINAL_X
        assert layout_node(final, 'middle')['y'] == (777 if invalidate == 'human-edit' else 20)


@pytest.mark.parametrize(('first', 'second'), [('align', 'distribute'), ('distribute', 'align')])
@pytest.mark.parametrize('first_decision', ['reject', 'commit', 'approved-stale'])
def test_parallel_layout_gates_resolve_independently(binding_http, pi_rpc, monkeypatch, first, second, first_decision):
    http = binding_http
    _, turn = layout_start(http)
    before = layout_canvas(http)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', 15)
    with ThreadPoolExecutor(max_workers=2) as pool, hold_broadcast(http, monkeypatch, 'start') as (reached, release, _):
        f1 = pool.submit(layout, http, 'rest', first)
        one = gate(http, first)
        f2 = pool.submit(layout, http, 'hosted', second)
        two = gate(http, second)
        assert one['confirm_id'] != two['confirm_id'] and one['turn_id'] == two['turn_id'] == turn
        if first_decision != 'approved-stale':
            http.client.portal.call(release.set)
        decide(http, one, first_decision != 'reject', 'http')
        if first_decision == 'reject':
            ok, error = f1.result(timeout=5)
            assert not ok and error['code'] == 'CONFIRM_REJECTED', error
            layout_resolved(http, one, False, 'rejected')
            assert not f2.done() and layout_canvas(http) == before and layout_operations(http) == []
            decide(http, two, True, 'ws')
            won, lost, loser = f2, None, None
        elif first_decision == 'commit':
            assert f1.result(timeout=5)[0]
            decide(http, two, True, 'ws', stale=True)
            won, lost, loser = f1, f2, two
        else:
            assert reached.wait(5), 'First approved layout did not reach the real start broadcast'
            assert not f1.done() and layout_canvas(http) == before and layout_operations(http) == []
            decide(http, two, True, 'ws')
            assert f2.result(timeout=5)[0]
            http.client.portal.call(release.set)
            won, lost, loser = f2, f1, one
        if lost:
            ok, error = lost.result(timeout=5)
            assert not ok and error['code'] == 'CONFIRM_STALE', error
            layout_resolved(http, loser, False, 'canvas_changed')
        ok, receipt = won.result(timeout=5)
        assert ok, receipt
    layout_resolved(http, one if won is f1 else two, True, None)
    committed(http, before, turn, first if won is f1 else second, receipt)
    no_continuation(http)


@pytest.mark.parametrize('boundary', ['terminal', 'sibling-write'])
def test_parallel_layout_after_pending_window(binding_http, pi_rpc, monkeypatch, boundary):
    http = binding_http
    session, turn = layout_start(http)
    before = layout_canvas(http)
    native = session.process.stdin.getvalue()
    tasks = track_lifetime(monkeypatch)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    gates = []
    for name, transport in [('align', 'rest'), ('distribute', 'hosted')]:
        ok, receipt = layout(http, transport, name)
        event = gate(http, name)
        assert_layout_window_elapsed_565(ok, receipt, event)
        gates.append(event)
    one, two = gates
    assert one['confirm_id'] != two['confirm_id'] and one['turn_id'] == two['turn_id'] == turn
    if boundary == 'terminal':
        finish_pi_response(session.process)
        eventually_status(http, 'running')
        stale, reason = gates, 'turn_ended'
    else:
        decide(http, two, True, 'ws')
        stale, reason = [one], 'canvas_changed'
    drain(http.client, tasks)
    for event in stale:
        layout_resolved(http, event, False, reason)
        for via, approved in [('ws', True), ('http', False), ('ws', True)]:
            decide(http, event, approved, via, stale=True)
        layout_resolved(http, event, False, reason)
    if boundary == 'terminal':
        assert layout_canvas(http) == before and layout_operations(http) == []
        no_continuation(http)
        assert session._pi_abort_watchdog is None
    else:
        layout_resolved(http, two, True, None)
        committed(http, before, turn, 'distribute')
    assert session.process.stdin.getvalue() == native


def test_plan_continuation_does_not_revive_layout_in_the_same_turn(binding_http, pi_rpc, monkeypatch):
    http = binding_http
    seed_layout(http)
    _, draft, session = hosted_imported_475(http, 'hosted', 'actor')
    http.wait_event('actor', 'agent_start')
    tasks = track_lifetime(monkeypatch)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    ok, pending = apply(http, draft, 'hosted', 'actor')
    plan_gate = wait_record(http, 'actor', lambda e: e['type'] == 'confirm' and e['tool'] == 'plan.apply')
    assert ok and pending['confirm_id'] == plan_gate['confirm_id']
    ok, pending = layout(http, 'rest')
    layout_gate = gate(http)
    assert_layout_window_elapsed_565(ok, pending, layout_gate)
    assert layout_gate['turn_id'] == plan_gate['turn_id']
    before = layout_canvas(http)
    finish_pi_response(session.process)
    ended = http.wait_event('actor', 'agent_end')['event']
    wait_record(http, 'actor', lambda e: e['type'] == 'confirm_resolved' and e['confirm_id'] == layout_gate['confirm_id'])
    assert read(http, draft, 'actor')['state'] == 'awaiting_confirmation'
    assert layout_canvas(http) == before and layout_operations(http) == []
    no_continuation(http)
    hosted_confirm_475(http, 'actor', plan_gate)
    drain(http.client, tasks)
    resumed = wait_record(http, 'actor', lambda e: e['type'] == 'system_continuation' and e['delivery'] == 'sent')
    http.wait_event('actor', 'agent_start', after_seq=ended['seq'])
    assert resumed['turn_id'] == layout_gate['turn_id']
    assert read(http, draft, 'actor')['state'] == 'applied'
    decide(http, layout_gate, True, 'ws', stale=True)
    layout_resolved(http, layout_gate, False, 'turn_ended')
    op, = layout_operations(http)
    after = layout_canvas(http)
    assert op['tool'] == 'plan.apply' and op['turn_id'] == resumed['turn_id']
    assert after['revision'] == before['revision'] + 1 and positions(after) == ORIGINAL_X


def test_layout_expiry_does_not_revoke_admitted_batch(binding_http, pi_rpc, monkeypatch):
    http = binding_http
    monkeypatch.setattr(main, 'load_api_providers', lambda **_: [
        {'id': 'offline', 'enabled': True, 'primary': True, 'protocol': 'openai',
         'base_url': 'https://example.invalid/v1', 'api_key': 'stub', 'image_models': ['fixture'],
         'image_model_capabilities': {'fixture': {'max_references': 20, 'arbitrary_size': True,
                                                  'resolutions': ['1k', '2k'], 'aspect_ratios': ['1:1', '16:9']}}},
    ])
    image = io.BytesIO()
    Image.new('RGB', (8, 8), '#336699').save(image, 'PNG')
    entered, release = Event(), Event()
    calls = []

    async def provider(prompt, *args, **kwargs):
        calls.append(prompt)
        entered.set()
        assert await asyncio.to_thread(release.wait, 10)
        return {'type': 'b64', 'value': base64.b64encode(image.getvalue()).decode(), 'mime_type': 'image/png'}, {}

    monkeypatch.setattr(main, 'generate_ai_image', provider)
    human_write(http, layout_canvas(http), {'id': 'batch-image', 'type': 'smart-image', 'prompt': 'fixture',
        'runSettings': {'model': 'fixture', 'provider_id': 'offline', 'routingMode': 'manual',
                        'ratio': 'landscape169', 'count': 1}})
    session, turn = layout_start(http)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    ok, preview = http.call('generate.preflight', {'node_ids': ['batch-image']}, transport='hosted')
    assert ok and not preview['blockers'], json.dumps(preview, ensure_ascii=False)
    ok, batch = http.call('generate.request_batch', {'preflight_id': preview['preflight_id']}, transport='hosted')
    assert ok and batch['status'] == 'awaiting_confirmation', batch
    batch_gate = wait_record(http, 'actor', lambda e: e['type'] == 'confirm' and e['tool'] == 'generate.request_batch')
    try:
        submit = http.client.post(f'/api/projects/{http.project}/agent-nodes/actor/confirm',
            headers=layout_headers(http), json={'confirm_id': batch_gate['confirm_id'], 'approved': True})
        assert submit.status_code == 200, submit.text
        assert entered.wait(5), 'batch did not submit to the stub provider'
        ok, pending = layout(http, 'hosted')
        layout_gate = gate(http)
        assert_layout_window_elapsed_565(ok, pending, layout_gate)
        finish_pi_response(session.process)
        wait_record(http, 'actor', lambda e: e['type'] == 'confirm_resolved'
                    and e['confirm_id'] == layout_gate['confirm_id'])
        layout_resolved(http, layout_gate, False, 'turn_ended')
        layout_resolved(http, batch_gate, True, None)
        assert positions(layout_canvas(http)) == ORIGINAL_X
    finally:
        release.set()
    for _ in range(10):
        ok, final = http.call('generate.batch_status', {'batch_id': batch['batch_id'], 'wait_seconds': .5})
        assert ok, final
        if final['status'] == 'done':
            break
    assert final['status'] == 'done' and final['spent'] == 1 and len(calls) == 1, final
    assert final['items'][0]['status'] == 'succeeded'
    assert layout_node(layout_canvas(http), final['items'][0]['result_node_id'])['images']
    ops = layout_operations(http)
    assert ops and {op['turn_id'] for op in ops} == {turn}
    assert all(op['tool'] != 'canvas.align' for op in ops)


def test_codex_completed_closes_pending_layout_before_reader_eof(binding_http, monkeypatch):
    http, actor = binding_http, 'codex-actor'
    session, turn = layout_start(http, actor)
    process = session.process
    native = process.stdin.getvalue()
    before = layout_canvas(http)
    tasks = track_lifetime(monkeypatch)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    ok, pending = layout(http, 'hosted', actor=actor)
    event = gate(http, actor=actor)
    assert_layout_window_elapsed_565(ok, pending, event)
    process.emit({'type': 'turn.completed'})
    assert http.wait_event(actor, 'agent_end')['event']['turn_id'] == turn
    assert process.poll() is None
    for via, approved in [('ws', True), ('http', False), ('ws', True)]:
        decide(http, event, approved, via, actor=actor, stale=True)
    drain(http.client, tasks)
    layout_resolved(http, event, False, 'turn_ended', actor)
    assert layout_canvas(http) == before and layout_operations(http) == []
    no_continuation(http, actor)
    assert http.processes == [process] and process.stdin.getvalue() == native


@pytest.mark.parametrize('boundary', ['turn_end', 'retry'])
def test_pi_nonterminal_native_events_do_not_expire_layout(binding_http, pi_rpc, monkeypatch, boundary):
    http = binding_http
    session, turn = layout_start(http)
    before = layout_canvas(http)
    monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', 15)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(layout, http, 'rest')
        event = gate(http)
        if boundary == 'turn_end':
            session.process.emit({'type': 'turn_end', 'message': {'stopReason': 'toolUse'}})
            http.wait_event('actor', 'turn_end')
        else:
            session.process.emit({'type': 'agent_end', 'willRetry': True})
            assert http.wait_event('actor', 'agent_end')['event']['willRetry'] is True
        decide(http, event, True, 'http')
        ok, receipt = request.result(timeout=5)
        assert ok, receipt
    layout_resolved(http, event, True, None)
    committed(http, before, turn, 'align', receipt)
    no_continuation(http)
