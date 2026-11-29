"""BE-8: MCP reports ended confirmations, not an expiry of the receipt window."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

# The fixture imports main before the routers bind to the app module.
from tests.test_agent_batch_400 import confirm, fx
from app.routers import api_mcp
from app.services.agent_host import agent_host_manager


def _delete_node(fx):
    response = fx.client.post(
        f'/api/mcp?project={fx.pid}&node=actor&caller=hosted',
        headers={'Mcp-Session-Id': 'confirmation-diagnostics-532'},
        json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
              'params': {'name': 'canvas.delete_node', 'arguments': {'node_id': 'b'}}},
    )
    assert response.status_code == 200, response.text
    return response.json()['result']


@pytest.mark.parametrize(('ending', 'reason', 'message'), [
    ('stop-route', 'session_ended', '会话已结束'),
    ('project-cleanup', 'session_ended', '会话已结束'),
    ('cancel-event', 'stopped', '已停止'),
])
def test_ended_mcp_confirmation_reports_its_reason(fx, monkeypatch, ending, reason, message):
    if ending == 'cancel-event':
        cancel = asyncio.Event()
        request = api_mcp.request_confirmation_core

        async def cancellable_request(*args, **kwargs):
            return await request(*args, **kwargs, cancel_event=cancel)

        # The ordinary MCP gate has no cancel event; opt in to exercise the
        # distinct stopped reason without changing how the stop route works.
        monkeypatch.setattr(api_mcp, 'request_confirmation_core', cancellable_request)

    before = fx.store.canvas(fx.pid)
    with ThreadPoolExecutor(max_workers=1) as pool:
        rpc = pool.submit(_delete_node, fx)
        event = fx.events.get(timeout=5)
        assert event['type'] == 'confirm' and event['target_node_ids'] == ['b']
        if ending == 'stop-route':
            response = fx.client.delete(f'/api/projects/{fx.pid}/agent-nodes/actor',
                                        headers={'X-Agent-Project': fx.pid})
            assert response.status_code == 200 and response.json()['status'] == 'stopped', response.text
        elif ending == 'project-cleanup':
            fx.client.portal.call(agent_host_manager.cleanup_project, fx.pid)
            assert agent_host_manager.conversation_session(fx.pid, 'actor') is None
        else:
            fx.client.portal.call(cancel.set)
        result = rpc.result(timeout=5)

    resolved = fx.events.get(timeout=5)
    assert resolved['type'] == 'confirm_resolved' and resolved['confirm_id'] == event['confirm_id']
    assert resolved['approved'] is False and resolved['reason'] == reason
    assert not fx.session.confirm_handlers
    assert fx.store.canvas(fx.pid) == before
    assert result['isError'] is True
    text = result['content'][0]['text']
    assert '确认超时' not in text and '90 秒' not in text and '重试' not in text, result
    detail = result['structuredContent']
    assert detail['code'] == 'CONFIRM_STALE' and detail['details']['reason'] == reason
    assert detail['retryable'] is False and message in detail['message'] and message in text
    assert '未执行' in text


def test_mcp_receipt_window_preserves_pending_confirmation(fx, monkeypatch):
    monkeypatch.setattr(api_mcp, 'CONFIRM_TIMEOUT_SECONDS', .01)
    before = fx.store.canvas(fx.pid)
    result = _delete_node(fx)
    assert result['isError'] is False, result
    event = fx.events.get(timeout=5)
    assert event['type'] == 'confirm'
    assert json.loads(result['content'][0]['text']) == {
        'approved': False, 'reason': 'pending', 'code': 'CONFIRM_PENDING',
        'status': 'awaiting_confirmation', 'confirm_id': event['confirm_id'],
    }
    assert fx.session.confirm_handlers
    confirm(fx, event, approved=False)
    resolved = fx.events.get(timeout=5)
    assert resolved['type'] == 'confirm_resolved' and resolved['confirm_id'] == event['confirm_id']
    assert resolved['reason'] == 'rejected' and fx.store.canvas(fx.pid) == before
