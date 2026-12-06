"""Pi abort watchdog correlation with offline native I/O and real replay storage."""
import asyncio
import json
from io import StringIO
from types import SimpleNamespace

import pytest

from app.services import agent_host
from firefly_projects import ProjectStore


class _WatchdogPiProcess609:
    def __init__(self):
        self.stdin = StringIO()
        self.returncode = None
        self.can_stop = True

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode

    def terminate(self):
        if self.can_stop:
            self.returncode = 0


@pytest.fixture
def watchdog_session_609(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    try:
        project = store.create_project('Pi watchdog turn correlation')['id']
        monkeypatch.setattr(agent_host, '_app_main', SimpleNamespace(FIREFLY_PROJECT_STORE=store))
        monkeypatch.setattr(agent_host, 'PI_ABORT_GRACE_SECONDS', 0)
        manager = agent_host.AgentHostManager()
        session = agent_host.AgentSession(project, 'actor', process=_WatchdogPiProcess609(), status='running')
        live = []
        manager.on_event(session, lambda _, event: live.append(dict(event)))
        yield manager, session, live
    finally:
        store.close()


def _watchdog_events_609(manager, session):
    return [row['event'] for row in manager.load_events(session.project_id, session.node_id)['events']]


@pytest.mark.parametrize('runtime_stops', [True, False])
def test_pi_watchdog_correlates_original_turn_only_after_stop_609(watchdog_session_609, runtime_stops):
    manager, session, live = watchdog_session_609

    async def scenario():
        process = session.process
        process.can_stop = runtime_stops
        generation = session.generation
        await manager.send_prompt(session, 'Original')
        await manager._dispatch_event(session, {'type': 'agent_start'}, native_pi=True)
        prompt, _ = _watchdog_events_609(manager, session)
        original_turn = prompt['turn_id']
        assert original_turn and session._current_turn_id == original_turn

        await manager.send_abort(session)
        await asyncio.wait_for(session._pi_abort_watchdog, timeout=5)
        events = _watchdog_events_609(manager, session)
        assert [event['type'] for event in events] == ['user_prompt', 'agent_start', 'error']
        notice = events[-1]
        assert notice == live[-1] and notice['code'] == 'PI_ABORT_TIMEOUT'
        assert notice['runtime_stopped'] is runtime_stops
        assert [json.loads(line)['type'] for line in process.stdin.getvalue().splitlines()] == ['prompt', 'abort']
        if runtime_stops:
            assert process.poll() is not None and session.process is None and not session.is_running
            assert session._current_turn_id is None and session.status == 'stopped'
            assert notice['generation'] == generation + 1 == session.generation
            assert session.result == agent_host.normalize_result(agent_host.RESULT_ABORTED, agent_host.ERROR_KIND_STOPPED)
            assert notice.get('turn_id') == original_turn
        else:
            assert session.process is process and session.is_running and session.status == 'crashed'
            assert notice['generation'] == generation == session.generation
            assert 'turn_id' not in notice

    asyncio.run(scenario())


@pytest.mark.parametrize('will_retry', [True, False], ids=['different-owner', 'unknown-at-abort'])
def test_pi_watchdog_does_not_claim_next_turn_on_same_runtime_609(watchdog_session_609, will_retry):
    manager, session, live = watchdog_session_609

    async def scenario():
        process, generation = session.process, session.generation
        settled_dispatching, release_settled = asyncio.Event(), asyncio.Event()

        async def hold_settled_dispatch(_, event):
            if event['type'] == 'agent_settled':
                settled_dispatching.set()
                await release_settled.wait()

        manager.on_event(session, hold_settled_dispatch)
        await manager.send_prompt(session, 'Original')
        original_turn = session._current_turn_id
        await manager._dispatch_event(session, {'type': 'agent_end', 'willRetry': will_retry}, native_pi=True)
        assert live[-1]['turn_id'] == original_turn
        await manager.send_follow_up(session, 'Next', request_id='watchdog-next-609')

        # While settlement fans out, abort sees it as busy, but the rollover can still win
        # before the watchdog takes the node lock. The process and generation do not change.
        async with manager.node_lock(session.project_id, session.node_id):
            settled = asyncio.create_task(manager._dispatch_event(session, {'type': 'agent_settled'}, native_pi=True))
            await asyncio.wait_for(settled_dispatching.wait(), timeout=5)
            assert session._current_turn_id == (original_turn if will_retry else None)
            await manager.send_abort(session)
            watchdog = session._pi_abort_watchdog
            release_settled.set()
            await asyncio.wait_for(settled, timeout=5)
            event = _watchdog_events_609(manager, session)[-1]
            assert event['type'] == 'user_prompt' and event['request_id'] == 'watchdog-next-609'
            assert event['turn_id'] == session._current_turn_id != original_turn
            assert session.process is process and session.generation == generation

        await asyncio.wait_for(watchdog, timeout=5)
        events = _watchdog_events_609(manager, session)
        assert [event['turn_id'] for event in events if event['type'] == 'agent_end'] == [original_turn]
        notice = events[-1]
        assert notice == live[-1] and notice['code'] == 'PI_ABORT_TIMEOUT'
        assert notice['runtime_stopped'] is True and process.poll() is not None
        assert 'turn_id' not in notice

    asyncio.run(scenario())
