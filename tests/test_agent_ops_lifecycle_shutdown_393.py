import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

import main
from app.routers import api_agent_tools as routes
from app.services.agent_host import agent_host_manager
from tests.test_agent_ops_generation_route_393 import GenerationJournalTests
from tests.agent_image_task_fakes import patch_candidate


class GenerationShutdownTests(GenerationJournalTests):
    async def test_shutdown_store_io_timeout_cannot_be_reported_as_clean(self):
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()

        def stalled_disk(method_name, *args, **kwargs):
            self.assertEqual(method_name, 'close')
            entered.set()
            try:
                if not release.wait(3):
                    raise AssertionError('private fault was not released')
            finally:
                exited.set()

        try:
            with patch.object(main, '_PROJECT_CLOSE_TIMEOUT', 0.12, create=True), \
                 patch.object(main, 'PROJECT_CONVERSATION_RUNNER', None), \
                 patch.object(main._r_api_project_library, 'shutdown_project_generation_tasks', new=AsyncMock()), \
                 patch.object(agent_host_manager, 'cleanup_all', new=AsyncMock()), \
                 patch.object(main, 'project_store_call', side_effect=stalled_disk):
                with self.assertRaisesRegex(TimeoutError, 'snapshot.*deadline'):
                    await asyncio.wait_for(main.shutdown_event(), 1.0)
                self.assertTrue(entered.is_set())
                self.assertFalse(exited.is_set(), 'the uninterruptible write must still be owned')
        finally:
            release.set()
            if entered.is_set():
                self.assertTrue(await asyncio.to_thread(exited.wait, 1.0))
            routes.start_agent_ops_lifetime()
            main._r_api_project_library._end_video_generation_shutdown()
            main._r_api_project_library.enable_project_local_edits()

    async def test_cleanup_when_active_turn_fills_retention_cap(self):
        from app.services import agent_ops_store
        async def provider(_):
            raise RuntimeError('provider failed')
        try:
            with patch.object(agent_ops_store, 'MAX_OPERATIONS', 3), \
                 patch_candidate(provider):
                result = await self.start()
                await asyncio.wait_for(self.workers[-1], 5)
                status = await routes.get_task_status(self.pid, result['task_id'])
                await routes.shutdown_agent_ops_lifetime()
                self.assertEqual(status['status'], 'failed')
                self.assertFalse(routes.agent_generation_is_running(self.store, self.pid, result['op_id']))
        finally:
            routes.start_agent_ops_lifetime()

    async def test_shutdown_stops_retry_before_store_close_and_keeps_uncertain_guard(self):
        calls = []
        closed = False
        def fail(*args, **kwargs):
            calls.append(closed)
            if closed:
                raise AssertionError('store accessed after close')
            raise OSError('disk unavailable')
        async def provider(_):
            raise RuntimeError('provider failed')
        store_call = main.project_store_call
        def close_store(method, *args, **kwargs):
            nonlocal closed
            self.assertFalse(closed, f'{method} accessed store after close')
            if method == 'close':
                closed = True
            return store_call(method, *args, **kwargs)
        try:
            with patch_candidate(provider), \
                 patch.object(self.store, 'fail_image_generation', side_effect=fail), \
                 patch.object(main, 'PROJECT_CONVERSATION_RUNNER', None), \
                 patch.object(main._r_api_project_library, 'shutdown_project_generation_tasks', new=AsyncMock()), \
                 patch.object(agent_host_manager, 'cleanup_all', new=AsyncMock()), \
                 patch.object(main, 'project_store_call', side_effect=close_store):
                result = await self.start()
                await asyncio.wait_for(self.workers[-1], 5)
                self.assertEqual((await routes.get_task_status(self.pid, result['task_id']))['status'], 'cleanup_pending')
                self.assertTrue(routes.agent_generation_is_running(self.store, self.pid, result['op_id']))
                await asyncio.wait_for(main.shutdown_event(), 5)
                before = len(calls)
                await asyncio.sleep(1.2)
                self.assertEqual(len(calls), before)
                self.assertTrue(closed)
                self.assertTrue(routes.agent_generation_is_running(self.store, self.pid, result['op_id']))
                self.assertEqual((await routes.get_task_status(self.pid, result['task_id']))['status'], 'cleanup_pending')
        finally:
            routes.start_agent_ops_lifetime()
