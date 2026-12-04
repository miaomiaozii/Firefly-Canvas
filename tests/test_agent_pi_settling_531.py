"""Exercise Pi's native end/settled gap through the public Agent routes."""
import json
import time
from unittest.mock import Mock

import pytest

import main  # noqa: F401 - initialize the production app before its routers
from app.routers import api_agent_tools
from app.services import agent_host
from app.services.agent_node_state import ownership_fields
from tests.test_agent_plan_present_binding_482 import Pipe, binding_http  # noqa: F401
from tests.test_agent_pi_recovery_531 import node_request, pi_public_status


@pytest.fixture
def settling_pipe(monkeypatch):
    commands, rejected = [], []
    state = {'settling': False}
    original_write = Pipe.write

    def write(pipe, line):
        count = original_write(pipe, line)
        command = json.loads(line)
        if command['type'] not in ('prompt', 'steer', 'follow_up'):
            return count
        commands.append(command)
        reply = {'type': 'response', 'command': command['type'], 'id': command.get('id'), 'success': True}
        if state['settling']:
            if command['type'] == 'prompt' and command.get('streamingBehavior') not in ('followUp', 'steer'):
                reply.update(success=False, error='Agent is already processing. Specify streamingBehavior to queue the message.')
                rejected.append(command)
            else:
                # An ACK after Pi's last queue check cannot prove the input will run.
                reply['data'] = {'disposition': 'queued'}
        elif command['type'] == 'prompt':
            reply['data'] = {'disposition': 'started'}
            pipe.process.emit({'type': 'agent_start'})
        pipe.process.emit(reply)
        return count

    monkeypatch.setattr(Pipe, 'write', write)
    return state, commands, rejected


@pytest.mark.parametrize('delivery', ['approval', 'follow_up', 'steer', 'idle_steer'])
def test_pi_settling_preserves_exactly_one_native_delivery(binding_http, settling_pipe, monkeypatch, delivery):
    http = binding_http
    state, commands, rejected = settling_pipe
    if delivery == 'approval':
        monkeypatch.setattr(api_agent_tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
        nodes = [{'id': 'owned', 'type': 'smart-prompt', 'x': 10, 'y': 10, 'w': 300, 'h': 200,
                  **ownership_fields('actor')},
                 {'id': 'protected', 'type': 'smart-prompt', 'x': 100, 'y': 70, 'w': 300, 'h': 200}]
        before = http.store.canvas(http.project)
        http.store.apply_mutations(http.project, [{'op': 'upsert_node', 'node': n} for n in nodes],
                                   base_revision=before['revision'])
    session = http.prime()
    http.wait_event('actor', 'agent_start')
    if delivery == 'approval':
        ok, receipt = http.call('canvas.align', {'node_ids': ['owned', 'protected'], 'edge': 'left',
                                               'include_user_nodes': True}, transport='hosted')
        assert not ok and receipt['code'] == 'LAYOUT_CONFIRM_WINDOW_ELAPSED', receipt
        node_request(http, 'confirm', {'confirm_id': receipt['details']['confirm_id'], 'approved': True})
        assert http.wait_event('actor', 'system_continuation')['event']['delivery'] == 'queued'
    elif delivery == 'follow_up':
        node_request(http, 'follow_up', {'message': 'Queued ordinary user input', 'request_id': 'next'})

    process = session.process
    state['settling'] = True
    process.native_state['isStreaming'] = True
    process.emit({'type': 'agent_end'})
    end = http.wait_event('actor', 'agent_end')['event']
    if delivery == 'steer':
        node_request(http, 'steer', {'message': 'Steer while Pi settles', 'request_id': 'next'})
    process.emit({'type': 'test_pipe_barrier'})
    http.wait_event('actor', 'test_pipe_barrier', after_seq=end['seq'])
    assert not rejected, rejected
    assert len(commands) == 1, 'A queued ACK after the last Pi queue check would strand this input'
    if delivery != 'idle_steer':
        assert pi_public_status(http)['is_busy']

    state['settling'] = False
    process.native_state['isStreaming'] = False
    process.emit({'type': 'agent_settled', 'aborted': False})
    settled = http.wait_event('actor', 'agent_settled', after_seq=end['seq'])['event']
    if delivery == 'idle_steer':
        node_request(http, 'steer', {'message': 'Steer after Pi settles', 'request_id': 'next'})
    start = http.wait_event('actor', 'agent_start', after_seq=settled['seq'])['event']
    assert [cmd['type'] for cmd in commands] == ['prompt', 'prompt']
    assert commands[-1].get('streamingBehavior') == ('steer' if delivery.endswith('steer') else 'followUp')
    process.emit({'type': 'agent_end'})
    process.emit({'type': 'agent_settled', 'aborted': False})
    final = http.wait_event('actor', 'agent_end', after_seq=start['seq'])['event']
    http.wait_event('actor', 'agent_settled', after_seq=final['seq'])
    events = [record['event'] for record in http.records(http.project, 'actor')]
    assert not [event for event in events if event['type'] == 'input_delivery_terminal']
    assert sum(event['type'] == 'input_delivery_attempt' for event in events) == (delivery != 'idle_steer')
    if delivery == 'approval':
        assert final['turn_id'] == end['turn_id']
        assert sum(event['type'] == 'user_prompt' for event in events) == 1
        assert sum(event['type'] == 'system_continuation' and event.get('delivery') == 'sent' for event in events) == 1
        nodes = {node['id']: node for node in http.store.canvas(http.project)['nodes']}
        assert nodes['protected']['x'] == nodes['owned']['x']
    else:
        assert final['turn_id'] and final['turn_id'] != end['turn_id']
        assert sum(event['type'] == 'user_prompt' and event.get('request_id') == 'next' for event in events) == 1


@pytest.mark.parametrize('native_next', ['silence', 'process_exit', 'agent_start', 'agent_settled'])
def test_pi_missing_settlement_never_guesses_delivery(binding_http, settling_pipe, monkeypatch, native_next):
    http = binding_http
    state, commands, rejected = settling_pipe
    session = http.prime()
    process = session.process
    initial = http.wait_event('actor', 'agent_start')['event']
    state['settling'] = True
    process.native_state['isStreaming'] = True
    process.emit({'type': 'agent_end'})
    end = http.wait_event('actor', 'agent_end', after_seq=initial['seq'])['event']
    node_request(http, 'follow_up', {'message': 'Keep this input local until settlement', 'request_id': 'guarded'})
    before_deadline = time.time()
    http.client.portal.call(http.manager._idle_watchdog_pass, before_deadline)
    assert pi_public_status(http)['is_busy'] and len(commands) == 1 and not rejected

    if native_next == 'process_exit':
        process.terminate()
        http.wait_event('actor', 'process_exited', after_seq=end['seq'])
    elif native_next in ('agent_start', 'agent_settled'):
        if native_next == 'agent_settled':
            state['settling'] = process.native_state['isStreaming'] = False
        process.emit({'type': native_next})
        http.wait_event('actor', native_next, after_seq=end['seq'])

    deadline = before_deadline + agent_host.IDLE_TIMEOUT_SECONDS + 1
    if native_next != 'process_exit':
        # Recent pipe activity must not extend the old settlement deadline.
        clock = Mock(wraps=time)
        clock.time.return_value = deadline - 1
        with monkeypatch.context() as patch:
            patch.setattr(agent_host, 'time', clock)
            process.emit({'type': 'test_pipe_barrier'})
            http.wait_event('actor', 'test_pipe_barrier', after_seq=end['seq'])
    http.client.portal.call(http.manager._idle_watchdog_pass, deadline)
    if native_next in ('agent_start', 'agent_settled'):
        if native_next == 'agent_settled':
            http.wait_event('actor', 'agent_start', after_seq=end['seq'])
            assert len(commands) == 2 and commands[-1]['streamingBehavior'] == 'followUp'
        else:
            assert len(commands) == 1
        assert session.process is process and pi_public_status(http)['is_running']
        assert not [r for r in http.records(http.project, 'actor') if r['event']['type'] == 'error']
        return

    status = pi_public_status(http)
    assert status['status'] == 'stopped' and not status['is_running'] and not status['is_busy']
    events = [r['event'] for r in http.records(http.project, 'actor')]
    assert [(e['request_id'], e['delivery']) for e in events if e['type'] == 'input_delivery_terminal'] == [
        ('guarded', 'unsent')]
    assert not [e for e in events if e['type'] == 'input_delivery_attempt' or e.get('request_id') == 'guarded'
                and e['type'] == 'user_prompt']
    assert [e.get('code') for e in events if e['type'] == 'error'] == (
        ['PI_SETTLEMENT_TIMEOUT'] if native_next == 'silence' else [])
    assert len(commands) == 1 and not rejected
    state['settling'] = False
    node_request(http, 'prompt', {'message': 'A new input after recovery', 'request_id': 'recovered'})
    http.wait_event('actor', 'agent_start', after_seq=end['seq'])
    assert session.process is not process and len(commands) == 2
    assert commands[-1]['message'] == 'A new input after recovery'
