"""Public Pi lifecycle against the native RPC boundary, without making model requests."""
import asyncio
import json
import time

import pytest

import main  # noqa: F401 - bind production routers to the app before importing them
from app.routers import api_agent_tools
from app.services import agent_host
from app.services.agent_node_state import ownership_fields
from tests.test_agent_plan_present_binding_482 import ORIGIN, Pipe, binding_http  # noqa: F401


def pi_public_status(http):
    reply = http.client.get(f'/api/projects/{http.project}/agent-nodes/actor/status')
    assert reply.status_code == 200, reply.text
    return reply.json()


def eventually_status(http, expected, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = pi_public_status(http)
        if state['status'] == expected and (expected != 'running' or not state['is_busy']):
            return state
        time.sleep(.01)
    pytest.fail(f'Agent did not reach {expected!r}: {state}')


@pytest.fixture
def pi_rpc(monkeypatch):
    original_write = Pipe.write
    commands = []
    control = {'abort_terminal': False}

    def write(pipe, line):
        command = json.loads(line)
        if command['type'] == 'get_state':
            return original_write(pipe, line)
        count = super(Pipe, pipe).write(line)
        commands.append(command)
        pipe.process.emit({'type': 'response', 'command': command['type'], 'id': command.get('id'), 'success': True})
        if command['type'] == 'prompt':
            pipe.process.emit({'type': 'agent_start'})
        if command['type'] == 'abort' and control['abort_terminal']:
            finish_pi_response(pipe.process)
        return count

    monkeypatch.setattr(Pipe, 'write', write)
    return commands, control


def finish_pi_response(process):
    process.emit({'type': 'agent_end'})
    process.emit({'type': 'agent_settled', 'aborted': False})


def node_request(http, route, body):
    reply = http.client.post(f'/api/projects/{http.project}/agent-nodes/actor/{route}', json=body,
        headers={'X-Agent-Project': http.project, 'Origin': ORIGIN})
    assert reply.status_code == 200, reply.text
    return reply.json()


@pytest.mark.parametrize('approved', [True, False])
@pytest.mark.parametrize('transport', ['rest', 'hosted'])
def test_ended_layout_gate_rejects_late_decisions_without_native_input(binding_http, pi_rpc, monkeypatch, approved, transport):
    http = binding_http
    commands, _ = pi_rpc
    monkeypatch.setattr(api_agent_tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    nodes = [{'id': 'owned', 'type': 'smart-prompt', 'x': 10, 'y': 10, 'w': 300, 'h': 200,
              **ownership_fields('actor')},
             {'id': 'protected', 'type': 'smart-prompt', 'x': 100, 'y': 70, 'w': 300, 'h': 200}]
    before = http.store.canvas(http.project)
    http.store.apply_mutations(http.project, [{'op': 'upsert_node', 'node': node} for node in nodes],
                               base_revision=before['revision'])
    session = http.prime()
    http.wait_event('actor', 'agent_start')
    ok, receipt = http.call('canvas.align', {'node_ids': ['owned', 'protected'], 'edge': 'left',
                               'include_user_nodes': True}, transport=transport)
    assert not ok and receipt['code'] == 'LAYOUT_CONFIRM_WINDOW_ELAPSED', receipt
    confirm_id = receipt['details']['confirm_id']
    canvas = http.store.canvas(http.project)
    finish_pi_response(session.process)
    ended = http.wait_event('actor', 'agent_end')['event']
    eventually_status(http, 'running')
    decision = {'confirm_id': confirm_id, 'approved': approved}
    for _ in range(2):
        response = http.client.post(f'/api/projects/{http.project}/agent-nodes/actor/confirm', json=decision,
            headers={'X-Agent-Project': http.project, 'Origin': ORIGIN})
        assert response.status_code == 409, response.text
        assert response.json()['detail']['code'] == 'CONFIRM_STALE'
    http.wait_event('actor', 'confirm_resolved', after_seq=ended['seq'])
    assert http.store.canvas(http.project) == canvas
    events = [row['event'] for row in http.records(http.project, 'actor')]
    resolutions = [event for event in events if event['type'] == 'confirm_resolved'
                   and event['confirm_id'] == confirm_id]
    assert [(event['approved'], event['reason']) for event in resolutions] == [(False, 'turn_ended')]
    assert not [event for event in events if event['type'] == 'system_continuation']
    assert [command['type'] for command in commands] == ['prompt']
    node_request(http, 'follow_up', {'message': 'A genuine later user message', 'request_id': 'later'})
    started = http.wait_event('actor', 'agent_start', after_seq=ended['seq'])['event']
    assert [command['type'] for command in commands] == ['prompt', 'prompt']
    finish_pi_response(session.process)
    latest = http.wait_event('actor', 'agent_end', after_seq=started['seq'])['event']
    assert latest['turn_id'] != ended['turn_id']


def test_idle_steer_starts_a_logical_turn(binding_http, pi_rpc):
    http = binding_http
    commands, _ = pi_rpc
    session = http.prime()
    finish_pi_response(session.process)
    old = http.wait_event('actor', 'agent_end')['event']
    eventually_status(http, 'running')
    node_request(http, 'steer', {'message': 'A new idle input', 'request_id': 'idle-steer'})
    assert commands[-1]['type'] == 'prompt'
    start = http.wait_event('actor', 'agent_start', after_seq=old['seq'])['event']
    finish_pi_response(session.process)
    latest = http.wait_event('actor', 'agent_end', after_seq=start['seq'])['event']
    assert latest['turn_id'] and latest['turn_id'] != old['turn_id']


def test_abort_without_native_terminal_stops_only_this_runtime_and_next_input_recovers(binding_http, pi_rpc, monkeypatch):
    http = binding_http
    commands, _ = pi_rpc
    monkeypatch.setattr(agent_host, 'PI_ABORT_GRACE_SECONDS', .25, raising=False)
    session = http.prime()
    old_process = session.process
    initial = http.wait_event('actor', 'agent_start')['event']
    node_request(http, 'follow_up', {'message': 'Do not auto-resend after stop', 'request_id': 'stop-queued'})
    node_request(http, 'abort', {})
    stopped = eventually_status(http, 'stopped')
    assert not stopped['is_running'] and not stopped['is_busy'] and '超时' in stopped['stop_error']
    assert old_process.poll() is not None
    notice = http.wait_event('actor', 'error', after_seq=initial['seq'])['event']
    assert notice['code'] == 'PI_ABORT_TIMEOUT' and notice['runtime_stopped'] is True
    assert notice['message'] == stopped['stop_error']
    events = [row['event'] for row in http.records(http.project, 'actor')]
    assert any(event['type'] == 'input_delivery_terminal' and event.get('request_id') == 'stop-queued'
               and event['delivery'] == 'unsent' for event in events)
    assert [command['type'] for command in commands] == ['prompt', 'abort']
    node_request(http, 'prompt', {'message': 'Recover without restarting Firefly'})
    assert session.process is not old_process
    started = http.wait_event('actor', 'agent_start', after_seq=initial['seq'])['event']
    finish_pi_response(session.process)
    assert http.wait_event('actor', 'agent_end', after_seq=started['seq'])['event']['turn_id']
    assert not eventually_status(http, 'running')['stop_error']


def test_native_abort_terminal_disarms_watchdog_before_later_user_turn(binding_http, pi_rpc, monkeypatch):
    http = binding_http
    commands, _ = pi_rpc
    session = http.prime()
    old_process = session.process
    initial = http.wait_event('actor', 'agent_start')['event']
    sleeping, deadline = asyncio.Event(), asyncio.Event()

    class AbortClock:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay, result=None):
            # Gate only the watchdog's grace sleep so its real timeout path can still run.
            if asyncio.current_task() is session._pi_abort_watchdog and not sleeping.is_set():
                sleeping.set()
                await deadline.wait()
                return result
            return await asyncio.sleep(delay, result)

    async def armed_watchdog():
        await asyncio.wait_for(sleeping.wait(), timeout=5)
        watchdog = session._pi_abort_watchdog
        assert watchdog is not None and not watchdog.done()
        return watchdog

    async def expire_deadline(watchdog):
        deadline.set()
        done, _ = await asyncio.wait({watchdog}, timeout=5)
        assert watchdog in done, 'Abort watchdog did not finish after the grace period'
        return watchdog.cancelled()

    monkeypatch.setattr(agent_host, 'asyncio', AbortClock())
    node_request(http, 'abort', {})
    watchdog = http.client.portal.call(armed_watchdog)
    finish_pi_response(old_process)
    ended = http.wait_event('actor', 'agent_end', after_seq=initial['seq'])['event']
    http.wait_event('actor', 'agent_settled', after_seq=ended['seq'])
    assert session._pi_abort_watchdog is None

    node_request(http, 'prompt', {'message': 'Keep the native runtime for the next turn'})
    started = http.wait_event('actor', 'agent_start', after_seq=ended['seq'])['event']
    assert http.client.portal.call(expire_deadline, watchdog), 'Native terminal did not cancel the watchdog'
    current = pi_public_status(http)
    assert current['is_running'] and current['is_busy'] and not current['stop_error']
    assert session.process is old_process and old_process.poll() is None
    assert [cmd['type'] for cmd in commands] == ['prompt', 'abort', 'prompt']
    finish_pi_response(old_process)
    assert http.wait_event('actor', 'agent_end', after_seq=started['seq'])['event']['turn_id'] != ended['turn_id']
    assert not any(row['event'].get('code') == 'PI_ABORT_TIMEOUT' for row in http.records(http.project, 'actor'))
