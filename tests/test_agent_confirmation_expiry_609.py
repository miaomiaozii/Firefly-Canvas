"""#609: only the server's actual approval limits may appear in live or replayed events."""
import asyncio
from types import SimpleNamespace

import pytest

from tests.test_agent_batch_400 import confirm, fx, status_until
from app.routers import api_agent_tools
from app.services import agent_batch, agent_confirmation, agent_media_export
from tests.test_agent_batch_confirmation_transports_487 import _transports_start_batch_487, read_gate
from tests.test_agent_batch_preview_edit_487 import _preview_edit_mutate_487
from tests.test_agent_batch_recovery_501 import human, paused_batch, recovery_body
from tests.test_agent_layout_lifetime_531 import binding_http, decide, gate, layout, layout_start, resolutions
from tests.test_agent_media_export_570 import exported_assets_570, prepare_export_570
from tests.test_agent_node_batches_566 import batch
from tests.test_agent_pi_recovery_531 import finish_pi_response, pi_rpc
from tests.test_agent_plan_399 import env
from tests.test_agent_plan_apply_484 import drain, track_lifetime


WALL = 1_800_000_000


def events_for(client, project, cid):
    response = client.get(f'/api/projects/{project}/agent-nodes/actor/events/page', params={'host': 'pi'})
    assert response.status_code == 200, response.text
    return [record['event'] for record in response.json()['events'] if record['event'].get('confirm_id') == cid]


def assert_resolution(client, project, initial, resolved, *, reason, timed_out=False):
    assert resolved['type'] == 'confirm_resolved'
    assert resolved['confirm_id'] == initial['confirm_id']
    assert resolved['approved'] is False and resolved['reason'] == reason
    assert 'expires_at_ms' not in resolved
    if timed_out:
        assert resolved.get('expiry_reason') == 'timeout'
    else:
        assert 'expiry_reason' not in resolved
    assert events_for(client, project, initial['confirm_id']) == [initial, resolved]


@pytest.mark.parametrize('ending', ['timeout', 'conversation', 'rejected', 'approved'])
def test_export_expiry_is_the_actual_guard_not_the_sync_wait(batch, monkeypatch, ending):
    clock = SimpleNamespace(now=1_000.0)
    monkeypatch.setattr(agent_media_export, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(agent_confirmation, 'time', SimpleNamespace(time=lambda: WALL), raising=False)
    resolved_events = []

    async def observe(_session, event):
        if event['type'] == 'confirm_resolved':
            resolved_events.append(event)

    batch.session.event_handlers.append(observe)
    event = prepare_export_570(batch, {'asset_ids': [batch.media(batch.project)]}, 'pi')
    assert agent_media_export.EXPORT_APPROVAL_SECONDS == 300
    assert api_agent_tools.AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS == 0  # Fixture returns a pending receipt synchronously.
    assert events_for(batch.client, batch.project, event['confirm_id']) == [event]
    clock.now += 299.75
    if ending == 'rejected':
        batch.confirm(event['confirm_id'], False)
    elif ending == 'approved':
        batch.confirm(event['confirm_id'], True)
    else:
        async def finish():
            if ending == 'conversation':
                batch.session.input_epoch += '-new-conversation'
            clock.now = 1_300.0

        batch.client.portal.call(finish)
        drain(batch.client, batch.tasks)
        batch.pending.remove(event['confirm_id'])
    resolved, = resolved_events
    if ending == 'approved':
        assert resolved['approved'] is True and resolved['reason'] is None
        assert 'expiry_reason' not in resolved and 'expires_at_ms' not in resolved
        assert events_for(batch.client, batch.project, event['confirm_id']) == [event, resolved]
        assert len(exported_assets_570(batch)) == 1
    else:
        assert exported_assets_570(batch) == [] and batch.ops() == []
        assert_resolution(batch.client, batch.project, event, resolved,
                          reason='rejected' if ending == 'rejected' else 'session_ended', timed_out=ending == 'timeout')
    assert event.get('expires_at_ms') == (WALL + 300) * 1_000
    assert 'expiry_reason' not in event


@pytest.mark.parametrize('ending', ['timeout', 'external_cancel', 'conversation', 'rejected', 'audited_rejection'])
def test_paid_retry_projects_its_outer_limit_and_only_its_own_timeout(fx, monkeypatch, ending):
    batch_id, status, calls = paused_batch(fx, monkeypatch)
    body = recovery_body(status, status['items'][0])
    monkeypatch.setattr(agent_confirmation, 'time', SimpleNamespace(time=lambda: WALL), raising=False)
    assert api_agent_tools.AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS == 90
    clock = SimpleNamespace(now=10_000.0)

    async def install_clock():
        monkeypatch.setattr(asyncio.get_running_loop(), 'time', lambda: clock.now)

    fx.client.portal.call(install_clock)
    if ending == 'audited_rejection':
        async def delay_broadcast(_session, event):
            if event['type'] == 'confirm_resolved' and event.get('reason') == 'rejected':
                await asyncio.Event().wait()

        fx.session.event_handlers.append(delay_broadcast)
    reply = human(fx, batch_id, 'retry', body)
    assert reply.status_code == 200, reply.text
    event = fx.events.get(timeout=2)
    assert event['type'] == 'confirm' and event['tool'] == 'generate.retry'
    assert reply.json() == {'status': 'awaiting_confirmation', 'confirm_id': event['confirm_id']}
    assert events_for(fx.client, fx.pid, event['confirm_id']) == [event]
    assert calls == ['fixture']
    retry_task = agent_batch._BATCHES[batch_id].retry_gates[body['item_id']].task

    async def advance(now, finish=False):
        clock.now = now
        if finish and ending == 'external_cancel':
            retry_task.cancel()
        if finish and ending == 'conversation':
            fx.session.input_epoch += '-new-conversation'

    fx.client.portal.call(advance, 10_089.75)
    assert human(fx, batch_id).json()['items'][0]['retry_pending'] is True
    rejected = ending in ('rejected', 'audited_rejection')
    if rejected:
        assert confirm(fx, event, False) == {'ok': True, 'confirm_id': event['confirm_id'], 'approved': False}
    if not rejected:
        fx.client.portal.call(advance, 10_090.0, True)
    resolved = fx.events.get(timeout=2)
    if ending == 'audited_rejection':
        fx.client.portal.call(advance, 10_090.0, True)

    async def settled():
        await asyncio.gather(retry_task, return_exceptions=True)

    fx.client.portal.start_task_soon(settled).result(timeout=2)
    assert_resolution(fx.client, fx.pid, event, resolved, timed_out=ending == 'timeout',
                      reason='rejected' if rejected else 'stopped')
    assert event.get('expires_at_ms') == (WALL + 90) * 1_000
    assert 'expiry_reason' not in event and calls == ['fixture']
    assert api_agent_tools._GENERATION_COUNTS[fx.pid, 'actor'] == 2
    assert confirm(fx, event, True, expected=409)['detail']['code'] == 'CONFIRM_STALE'


def test_normal_confirmation_can_be_approved_after_its_sync_receipt(fx):
    response = fx.client.post(f'/api/projects/{fx.pid}/agent/confirm', json={
        'node_id': 'actor', 'tool': 'canvas.update_node', 'params': {'node_id': 'a'},
        'message': 'Fixture waits for human', 'timeout_seconds': 0,
    })
    assert response.status_code == 200, response.text
    event = fx.events.get(timeout=2)
    assert response.json() == {'approved': False, 'reason': 'pending', 'code': 'CONFIRM_PENDING',
                               'status': 'awaiting_confirmation', 'confirm_id': event['confirm_id']}
    assert 'expires_at_ms' not in event and 'expiry_reason' not in event
    assert confirm(fx, event)['approved'] is True
    resolved = fx.events.get(timeout=2)
    assert resolved['approved'] is True and 'expiry_reason' not in resolved and 'expires_at_ms' not in resolved
    assert events_for(fx.client, fx.pid, event['confirm_id']) == [event, resolved]


def test_layout_keeps_its_turn_lifetime_not_a_countdown(binding_http, pi_rpc, monkeypatch):
    monkeypatch.setattr(api_agent_tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    tasks = track_lifetime(monkeypatch)
    session, turn = layout_start(binding_http)
    ok, receipt = layout(binding_http, 'hosted')
    event = gate(binding_http)
    assert ok is False and receipt['code'] == 'LAYOUT_CONFIRM_WINDOW_ELAPSED'
    assert event['turn_id'] == turn and 'expires_at_ms' not in event and 'expiry_reason' not in event
    finish_pi_response(session.process)
    binding_http.wait_event('actor', 'agent_end', after_seq=event['seq'])
    drain(binding_http.client, tasks)
    resolved, = resolutions(binding_http, event)
    assert resolved['reason'] == 'turn_ended' and 'expiry_reason' not in resolved and 'expires_at_ms' not in resolved
    decide(binding_http, event, True, 'http', stale=True)


def test_audited_batch_replacement_has_no_deadline_to_inherit(fx):
    _, receipt, initial = _transports_start_batch_487(fx, ['a'])
    edited = _preview_edit_mutate_487(fx, receipt, read_gate(fx, receipt), patch={'prompt': 'Distinct replacement'})
    assert edited.status_code == 200, edited.text
    replaced, replacement = (fx.events.get(timeout=2) for _ in range(2))
    assert_resolution(fx.client, fx.pid, initial, replaced, reason='replaced')
    assert replacement['confirm_id'] == edited.json()['confirm_id'] != initial['confirm_id']
    assert all('expires_at_ms' not in event and 'expiry_reason' not in event for event in (initial, replacement))
    assert confirm(fx, replacement, False)['approved'] is False
    rejected = fx.events.get(timeout=2)
    assert_resolution(fx.client, fx.pid, replacement, rejected, reason='rejected')
    final = status_until(fx, receipt['batch_id'], lambda value: value['status'] == 'rejected')
    assert final['spent'] == 0 and fx.calls.empty()
