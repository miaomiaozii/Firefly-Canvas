"""A stall warning is observational: only real output advances its phase (#532)."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services import agent_host as agent_host_module
from app.services.agent_host import AgentHostManager, AgentSession, TURN_STALL_NOTIFY_SECONDS
from firefly_projects import ProjectStore


def run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class TurnStallWatchdogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="firefly-watchdog-")
        self.addCleanup(directory.cleanup)
        store = ProjectStore(Path(directory.name) / "projects", snapshot_delay=0)
        self.addCleanup(store.close)
        project_id = store.create_project("Watchdog test")["id"]
        self.enterContext(patch.object(agent_host_module, "_app_main", SimpleNamespace(FIREFLY_PROJECT_STORE=store)))
        self.manager = AgentHostManager()
        self.session = AgentSession(project_id=project_id, node_id="n1", model="bailian/qwen-plus")
        self.session.status = "busy"
        self.session._last_activity = time.time()
        self.captured = []
        self.session.event_handlers.append(lambda s, e: self.captured.append(e))
        self.manager.sessions["n1"] = self.session

    def tearDown(self):
        run_async(self.manager.cleanup_all())

    def test_stall_before_first_output_allows_prefill_and_never_marks_failure(self):
        self.session.model = 'strata/local-fixture'
        activity = self.session._last_activity
        previous_result = self.session.result
        run_async(self.manager._idle_watchdog_pass(activity + TURN_STALL_NOTIFY_SECONDS + 10))
        self.assertFalse(self.captured, '首段输出前允许更长预填充时间')
        run_async(self.manager._idle_watchdog_pass(activity + 250))
        run_async(self.manager._idle_watchdog_pass(activity + 260))
        stall, = [e for e in self.captured if e.get('stall')]
        self.assertEqual((stall['type'], stall.get('level'), stall.get('phase')), ('error', 'warning', 'first_output'))
        self.assertIn('首段', stall['message'])
        self.assertNotIn('重发', stall['message'])
        self.assertEqual(self.session.status, 'busy')
        self.assertEqual(self.session.result, previous_result)
        self.assertEqual(self.session._last_activity, activity)
        events = self.manager.load_events(self.session.project_id, self.session.node_id)['events']
        self.assertEqual([row['event'] for row in events if row['event'].get('stall')], [stall])

    def test_stream_stall_preserves_the_earlier_warning_window(self):
        run_async(self.manager._dispatch_event(self.session, {'type': 'message_update',
            'assistantMessageEvent': {'type': 'text_delta', 'delta': '部分回复'}}))
        activity = self.session._last_activity
        run_async(self.manager._idle_watchdog_pass(activity + TURN_STALL_NOTIFY_SECONDS - 1))
        self.assertFalse(any(e.get('stall') for e in self.captured))
        run_async(self.manager._idle_watchdog_pass(activity + TURN_STALL_NOTIFY_SECONDS + 1))
        stall, = [e for e in self.captured if e.get('stall')]
        self.assertEqual((stall.get('level'), stall.get('phase')), ('warning', 'stream'))
        self.assertIn('输出暂停', stall['message'])
        self.assertEqual(self.session.status, 'busy')

    def test_warning_does_not_postpone_hard_reclamation(self):
        from app.services.agent_host import IDLE_TIMEOUT_SECONDS

        self.session.model = 'local/model'
        activity = self.session._last_activity
        with patch.object(self.manager, '_kill_process_tree') as kill:
            run_async(self.manager._idle_watchdog_pass(activity + 250))
            kill.assert_not_called()
            run_async(self.manager._idle_watchdog_pass(activity + IDLE_TIMEOUT_SECONDS + 1))
            kill.assert_awaited_once_with(self.session, reason='idle timeout')
        self.assertEqual(self.session.result, {'status': 'error', 'error_kind': 'timeout_idle'})

    def test_no_notice_under_threshold_or_idle_status(self):
        run_async(self.manager._idle_watchdog_pass(time.time()))
        self.assertEqual(self.captured, [], "未过阈值不应发事件")
        self.session._last_activity = time.time() - (TURN_STALL_NOTIFY_SECONDS + 10)
        self.session.status = "running"
        run_async(self.manager._idle_watchdog_pass(time.time()))
        self.assertEqual(self.captured, [], "非 busy 会话不应发事件")

    def test_new_turn_resets_stall_flag(self):
        self.session._stall_notified = True
        run_async(self.manager._dispatch_event(self.session, {"type": "agent_start"}))
        self.assertFalse(self.session._stall_notified)


if __name__ == "__main__":
    unittest.main()
