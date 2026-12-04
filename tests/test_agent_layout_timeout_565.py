"""#565: a hosted layout timeout must reach the next real native prompt, not start one."""
import pytest

from tests.test_agent_layout_lifetime_531 import (
    binding_http, decide, gate, layout, layout_canvas, layout_headers, layout_operations,
    layout_resolved, layout_start,
)
from tests.test_agent_pi_recovery_531 import finish_pi_response, pi_rpc
from tests.test_agent_plan_apply_484 import drain, track_lifetime
from tests.test_agent_plan_resumable_hosted_475 import inputs
from app.routers import api_agent_tools


def finish_turn(http, session, actor, after_seq):
    if actor == 'codex-actor':
        http.finish(session)
    else:
        finish_pi_response(session.process)
        http.wait_event(actor, 'agent_settled', after_seq=after_seq)
    return http.wait_event(actor, 'agent_end', after_seq=after_seq)['event']


def native_prompts(http, actor, pi_commands):
    if actor == 'codex-actor':
        return [process.stdin.getvalue() for process in http.processes]
    return [command['message'] for command in pi_commands if command['type'] == 'prompt']


def send_user_prompt(http, session, actor, previous_end, message, request_id):
    response = http.client.post(f'/api/projects/{http.project}/agent-nodes/{actor}/prompt',
        headers=layout_headers(http), json={'message': message, 'request_id': request_id})
    assert response.status_code == 200, response.text
    if actor == 'codex-actor':
        session.process.emit({'type': 'turn.started'})
    return http.wait_event(actor, 'agent_start', after_seq=previous_end['seq'])['event']


@pytest.mark.parametrize('actor', ['actor', 'codex-actor'], ids=['Pi', 'Codex'])
def test_hosted_layout_window_elapsed_reaches_only_next_user_prompt(binding_http, tmp_path, monkeypatch, request, actor):
    http = binding_http
    pi_commands = request.getfixturevalue('pi_rpc')[0] if actor == 'actor' else []
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'codex-home'))
    monkeypatch.setenv('FIREFLY_AGENT_API_BASE', str(http.client.base_url).rstrip('/'))
    monkeypatch.setattr(api_agent_tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', .01)
    tasks = track_lifetime(monkeypatch)

    session, turn = layout_start(http, actor)
    before = layout_canvas(http)
    original_prompts = native_prompts(http, actor, pi_commands)
    assert len(original_prompts) == 1 and len(http.processes) == 1
    original_inputs = inputs(http, actor)
    assert [record['event']['type'] for record in original_inputs] == ['user_prompt']

    ok, receipt = layout(http, 'hosted', actor=actor)
    event = gate(http, actor=actor)
    cid = event['confirm_id']
    assert event['turn_id'] == turn
    assert layout_canvas(http) == before and layout_operations(http) == []
    ended = finish_turn(http, session, actor, event['seq'])
    assert ended['turn_id'] == turn
    drain(http.client, tasks)
    layout_resolved(http, event, False, 'turn_ended', actor)
    decide(http, event, True, 'http', actor=actor, stale=True)
    assert layout_canvas(http) == before and layout_operations(http) == []
    assert inputs(http, actor) == original_inputs
    assert native_prompts(http, actor, pi_commands) == original_prompts and len(http.processes) == 1

    next_message, later_message = '先说明刚才发生了什么', '现在换一个话题'
    next_start = send_user_prompt(http, session, actor, ended, next_message, 'next-565')
    next_end = finish_turn(http, session, actor, next_start['seq'])
    later_start = send_user_prompt(http, session, actor, next_end, later_message, 'later-565')
    later_end = finish_turn(http, session, actor, later_start['seq'])
    native = native_prompts(http, actor, pi_commands)
    assert len(native) == 3 and native[:1] == original_prompts
    assert next_message in native[1] and later_message in native[2] and cid not in native[2]
    assert len({turn, next_end['turn_id'], later_end['turn_id']}) == 3

    history = inputs(http, actor)
    assert history[:1] == original_inputs and len(history) == 3
    assert [(r['event']['type'], r['event']['text'], r['event']['request_id']) for r in history[1:]] == [
        ('user_prompt', next_message, 'next-565'), ('user_prompt', later_message, 'later-565'),
    ]
    assert [r['event']['confirm_id'] for r in http.records(http.project, actor)
            if r['event']['type'] == 'confirm'] == [cid]
    assert layout_canvas(http) == before and layout_operations(http) == []

    # Evaluate both surfaces after settlement so RED identifies independent receipt and prompt regressions.
    details = receipt.get('details') or {}
    guidance = ' '.join(str(source.get(key, '')) for source in (receipt, details) for key in ('message', 'hint', 'note'))
    assert {
        'MCP ok': ok,
        'MCP code': receipt.get('code'),
        'MCP confirm_id': receipt.get('confirm_id') or details.get('confirm_id'),
        'MCP explains expiry and re-request': all(part in guidance for part in ('本轮结束后', '重新发起')),
        'next prompt gets the one unexecuted layout fact': (
            native[1].count(cid) == 1 and '对齐节点' in native[1] and '未执行' in native[1]),
    } == {
        'MCP ok': False,
        'MCP code': 'LAYOUT_CONFIRM_WINDOW_ELAPSED',
        'MCP confirm_id': cid,
        'MCP explains expiry and re-request': True,
        'next prompt gets the one unexecuted layout fact': True,
    }, (receipt, native[1])
