import asyncio
import copy
import threading

import pytest

import main
from app.routers import api_project_library as api
from app.services import generation
from firefly_projects import ProjectStore
from tests.test_video_receipt_544 import (
    ASSET, MODEL, POLL, PROVIDER_ID, SUBMIT, TASK_ID, _client, _reopen_store, _submit, _task_result,
    project_env, video_stub,
)


def _actions(calls):
    return [call[:2] for call in calls]


def _poll_binding(receipt):
    return {key: value for key, value in receipt.items() if key != 'submitted_at'}


def _durable(store, project_id, task_id):
    return api.durable_project_video_task(store.open_project(project_id)['canvas'], task_id)


async def _wait_for_polls(calls, count):
    async with asyncio.timeout(10):
        while _actions(calls).count(('GET', POLL)) < count:
            await asyncio.sleep(.01)


async def _cancel_worker(worker):
    if not worker.done():
        worker.cancel()
    await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), 5)


async def _submit_and_resume(client, project_id, store, monkeypatch, video_stub, phase):
    _, calls, polling, _, _ = video_stub
    url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
    assert await asyncio.to_thread(polling.wait, 10), calls
    receipt = _durable(store, project_id, task_id)['provider_task']
    assert receipt['task_id'] == TASK_ID and receipt['binding']
    if phase == 'auto':
        await _cancel_worker(worker)
        store = _reopen_store(store, project_id, task_id, monkeypatch)
        response = await client.get(url)
        assert response.status_code == 200 and response.json()['resuming'], response.text
        worker = api._VIDEO_RESUME_WORKERS[task_id]
        await _wait_for_polls(calls, 2)
    assert _actions(calls) == [('POST', SUBMIT)] + [('GET', POLL)] * (1 + (phase == 'auto'))
    return url, task_id, worker, store, receipt


def _allow_stub_asset(monkeypatch, base):
    guard = generation.ensure_public_generation_target

    async def allow_one(locator, label):
        if locator == base + ASSET:
            return locator, {}, {}
        return await guard(locator, label)

    monkeypatch.setattr(generation, 'ensure_public_generation_target', allow_one)


@pytest.mark.parametrize('video_stub', ['manual-cancel'], indirect=True)
@pytest.mark.parametrize('phase', ['live', 'auto'])
def test_accepted_cancel_moves_receipt_once_then_repolls_575(project_env, video_stub, monkeypatch, phase):
    async def scenario():
        store, project_id, *_ = project_env
        base, calls, _, release, _ = video_stub
        _allow_stub_asset(monkeypatch, base)
        async with _client() as client:
            url, task_id, worker, store, receipt = await _submit_and_resume(
                client, project_id, store, monkeypatch, video_stub, phase,
            )
            polls = 1 + (phase == 'auto')
            try:
                if phase == 'live':
                    # Durable receipt outranks a disagreeing RAM snapshot for the same task.
                    with main.CANVAS_TASK_LOCK:
                        main.CANVAS_TASKS[task_id]['provider_task'] = {**receipt, 'task_id': 'stale-ram-id'}
                first, second = await asyncio.gather(client.post(url + '/cancel'), client.post(url + '/cancel'))
                await asyncio.wait_for(asyncio.wait({worker}), 5)
                stored = _durable(store, project_id, task_id)
                assert stored['history_record']['video_poll']['provider_task'] == _poll_binding(receipt)
                assert not any(p.get('taskId') == task_id for n in store.canvas(project_id)['nodes']
                               for p in n.get('pendingTasks', []))
                assert [record['id'] for record in store.canvas(project_id)['history']] == [stored['history_record']['id']]
                plain = await client.get(url)
                for response in (first, second, plain):
                    assert response.status_code == 200, response.text
                    body = response.json()
                    assert body['status'] == 'failed' and body['submission_unknown'] and body['can_recover']
                    assert body['result']['history_record']['id'] == stored['history_record']['id']
                    assert '仅停止本地取回，服务商可能已扣费' in body['error']
                    assert all(field not in response.text for field in ('"video_poll"', '"binding"', 'stale-ram-id'))
                assert _actions(calls) == [('POST', SUBMIT)] + [('GET', POLL)] * polls
                store = _reopen_store(store, project_id, task_id, monkeypatch)
                assert _durable(store, project_id, task_id) == stored
                plain = await client.get(url)
                assert plain.status_code == 200 and plain.json()['status'] == 'failed'
                assert task_id not in api._VIDEO_RESUME_WORKERS
                recovered = await client.get(url, params={'recover': '1'})
                assert recovered.status_code == 200 and recovered.json()['resuming'], recovered.text
                worker = api._VIDEO_RESUME_WORKERS[task_id]
                await _wait_for_polls(calls, polls + 1)
                release.set()
                await asyncio.wait_for(worker, 5)
                assert (await client.get(url)).json()['status'] == 'succeeded'
                assert _actions(calls) == [('POST', SUBMIT)] + [('GET', POLL)] * (polls + 1) + [('GET', ASSET)]
            finally:
                release.set()
                await _cancel_worker(worker)
                if store is not project_env[0]:
                    store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(('video_stub', 'manual'), [
    ('poll-diagnostic-500', True), ('poll-diagnostic-429', True), ('poll-diagnostic-html', True),
    ('poll-diagnostic-reset', True), ('poll-diagnostic-404', True), ('poll-diagnostic-401', True),
    ('poll-diagnostic-401', False),
], ids=['manual-500', 'manual-429', 'manual-html', 'manual-reset', 'manual-404', 'manual-401', 'restart-401'],
   indirect=['video_stub'])
def test_video_recovery_exposes_only_the_readable_poll_diagnostic_575(project_env, video_stub, monkeypatch, manual):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, _, release, mode = video_stub
        async with _client() as client:
            url, task_id, worker, store, receipt = await _submit_and_resume(
                client, project_id, store, monkeypatch, video_stub, 'live',
            )
            try:
                if manual:
                    stopped = await client.post(url + '/cancel')
                    assert stopped.status_code == 200 and stopped.json()['can_recover'], stopped.text
                await _cancel_worker(worker)
                store = _reopen_store(store, project_id, task_id, monkeypatch)
                started = await client.get(url, params={'recover': '1'} if manual else {})
                assert started.status_code == 200 and started.json()['resuming'], started.text
                worker = api._VIDEO_RESUME_WORKERS[task_id]
                await asyncio.wait_for(worker, 5)
                status = await _task_result(client, url)
                assert status['status'] == 'failed' and status['submission_unknown'] and status['can_recover']
                assert _actions(calls) == [
                    ('POST', SUBMIT), ('GET', POLL), ('GET', POLL),
                    ('GET', f'/v1/videos/generations/{TASK_ID}'), ('GET', f'/v1/tasks/{TASK_ID}'),
                ]
                assert _durable(store, project_id, task_id)['history_record']['video_poll']['provider_task'] == _poll_binding(receipt)
                diagnostic = status['error']
                assert not any(token in diagnostic for token in ('{', "'code'", '[redacted]', 'test-key')), diagnostic
                assert diagnostic.count('可能已扣费') == 1, diagnostic
                expected = '401' if mode.endswith('-401') else '本次查询未取回视频'
                assert expected in diagnostic, diagnostic
                if not manual:
                    assert _durable(store, project_id, task_id)['error'] == diagnostic
            finally:
                release.set()
                await _cancel_worker(worker)
                if store is not project_env[0]:
                    store.close()

    asyncio.run(scenario())


def test_stop_uses_receipt_published_during_cancel_if_disk_attach_failed_575(project_env, video_stub, monkeypatch):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, polling, release, _ = video_stub
        accepted, publish, stopping, commit_stop = (asyncio.Event() for _ in range(4))
        execute, store_io = main.execute_project_video_generation, api._video_store_io

        async def defer_receipt(*args, on_provider_task, **kwargs):
            async def notify(receipt):
                accepted.set()
                await publish.wait()
                await on_provider_task(receipt)
            return await execute(*args, on_provider_task=notify, **kwargs)

        async def defer_cancel(call, *args, **kwargs):
            if args and args[0] == 'end_accepted_video_poll':
                stopping.set()
                await commit_stop.wait()
            return await store_io(call, *args, **kwargs)

        def unavailable(*args):
            raise OSError('synthetic receipt attach failure')

        monkeypatch.setattr(main, 'execute_project_video_generation', defer_receipt)
        monkeypatch.setattr(api, '_video_store_io', defer_cancel)
        monkeypatch.setattr(store, 'attach_media_generation_provider_task', unavailable)
        async with _client() as client:
            url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            cancel = None
            try:
                await asyncio.wait_for(accepted.wait(), 5)
                cancel = asyncio.create_task(client.post(url + '/cancel'))
                await asyncio.wait_for(stopping.wait(), 5)
                with main.CANVAS_TASK_LOCK:
                    assert not main.CANVAS_TASKS[task_id].get('provider_task')
                publish.set()
                assert await asyncio.to_thread(polling.wait, 10), calls
                assert not _durable(store, project_id, task_id)['provider_task']
                with main.CANVAS_TASK_LOCK:
                    receipt = copy.deepcopy(main.CANVAS_TASKS[task_id]['provider_task'])
                assert receipt['task_id'] == TASK_ID and receipt['binding']
                commit_stop.set()
                response = await asyncio.wait_for(cancel, 5)
                assert response.status_code == 200 and response.json()['can_recover'], response.text
                assert _durable(store, project_id, task_id)['history_record']['video_poll']['provider_task'] == _poll_binding(receipt)
                assert _actions(calls) == [('POST', SUBMIT), ('GET', POLL)]
            finally:
                release.set()
                publish.set()
                commit_stop.set()
                if cancel is not None:
                    await _cancel_worker(cancel)
                await _cancel_worker(worker)

    asyncio.run(scenario())


@pytest.mark.parametrize('phase', ['registered', 'dispatching'])
def test_cancel_without_receipt_preserves_admission_classification_575(project_env, video_stub, monkeypatch, phase):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, _, release, _ = video_stub
        held, allow = asyncio.Event(), asyncio.Event()
        store_io, execute = api._video_store_io, main.execute_project_video_generation

        async def before_dispatch(call, *args, **kwargs):
            if args and args[0] == 'mark_video_generation_dispatching':
                held.set()
                await allow.wait()
            return await store_io(call, *args, **kwargs)

        async def before_receipt(*args, on_provider_task, **kwargs):
            async def notify(receipt):
                held.set()
                await allow.wait()
                await on_provider_task(receipt)
            return await execute(*args, on_provider_task=notify, **kwargs)

        if phase == 'registered':
            monkeypatch.setattr(api, '_video_store_io', before_dispatch)
        else:
            monkeypatch.setattr(main, 'execute_project_video_generation', before_receipt)
        async with _client() as client:
            url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            try:
                await asyncio.wait_for(held.wait(), 5)
                pending = _durable(store, project_id, task_id)
                assert pending['video_submission_state'] == phase and not pending['provider_task']
                response = await client.post(url + '/cancel')
                assert response.status_code == 200, response.text
                await asyncio.wait_for(asyncio.wait({worker}), 5)
                expected = 'cancelled' if phase == 'registered' else 'failed'
                durable = _durable(store, project_id, task_id)
                recover = await client.get(url, params={'recover': '1'})
                for body in (response.json(), durable, recover.json()):
                    assert body['status'] == expected
                    assert bool(body.get('submission_unknown')) == (phase == 'dispatching')
                    assert not body.get('can_recover')
                assert 'video_poll' not in durable['history_record']
                assert _actions(calls) == ([('POST', SUBMIT)] if phase == 'dispatching' else [])
            finally:
                release.set()
                allow.set()
                await _cancel_worker(worker)

    asyncio.run(scenario())


@pytest.mark.parametrize('video_stub', ['manual-cancel'], indirect=True)
def test_stale_status_read_cannot_restart_a_stopped_auto_poll_575(project_env, video_stub, monkeypatch):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, polling, release, _ = video_stub
        stale, return_stale = asyncio.Event(), asyncio.Event()
        store_io = api._video_store_io

        async def delay_first_status(call, *args, **kwargs):
            result = await store_io(call, *args, **kwargs)
            if call is api.recover_project_video_task and not stale.is_set():
                assert result[1]['status'] == 'pending'
                stale.set()
                await return_stale.wait()
            return result

        async with _client() as client:
            url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            status = None
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
                await _cancel_worker(worker)
                store = _reopen_store(store, project_id, task_id, monkeypatch)
                monkeypatch.setattr(api, '_video_store_io', delay_first_status)
                status = asyncio.create_task(client.get(url))
                await asyncio.wait_for(stale.wait(), 5)
                assert (await client.get(url)).json()['resuming']
                worker = api._VIDEO_RESUME_WORKERS[task_id]
                await _wait_for_polls(calls, 2)
                stopped = await client.post(url + '/cancel')
                assert stopped.status_code == 200 and stopped.json()['can_recover']
                await asyncio.wait_for(asyncio.wait({worker}), 5)
                return_stale.set()
                response = await asyncio.wait_for(status, 5)
                assert response.status_code == 200 and response.json()['status'] == 'failed'
                assert response.json()['history_record']['id'] == stopped.json()['result']['history_record']['id']
                assert task_id not in api._VIDEO_RESUME_WORKERS
                assert _actions(calls) == [('POST', SUBMIT), ('GET', POLL), ('GET', POLL)]
            finally:
                release.set()
                return_stale.set()
                if status is not None:
                    await _cancel_worker(status)
                await _cancel_worker(worker)
                if store is not project_env[0]:
                    store.close()

    asyncio.run(scenario())


def test_success_wins_over_stale_cancel_without_extra_store_write_575(project_env, video_stub, monkeypatch):
    async def scenario():
        store, project_id, *_ = project_env
        base, calls, polling, release, _ = video_stub
        _allow_stub_asset(monkeypatch, base)
        entered, continue_cancel = asyncio.Event(), asyncio.Event()
        store_io = api._video_store_io

        async def delay_cancel(call, *args, **kwargs):
            if args and args[0] == 'end_accepted_video_poll':
                entered.set()
                await continue_cancel.wait()
            return await store_io(call, *args, **kwargs)

        monkeypatch.setattr(api, '_video_store_io', delay_cancel)
        async with _client() as client:
            url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            cancel = None
            try:
                assert await asyncio.to_thread(polling.wait, 5), calls
                cancel = asyncio.create_task(client.post(url + '/cancel'))
                await asyncio.wait_for(entered.wait(), 5)
                release.set()
                await asyncio.wait_for(worker, 5)
                winner = _durable(store, project_id, task_id)
                assert winner['status'] == 'succeeded'
                disk = {file.name: file.read_bytes() for file in (store.root / project_id).glob('*.json*')}
                continue_cancel.set()
                action = await asyncio.wait_for(cancel, 5)
                assert action.status_code == 200 and action.json()['status'] == 'succeeded', action.text
                assert action.json()['result']['history_record']['id'] == winner['history_record']['id']
                assert _durable(store, project_id, task_id) == winner
                assert {file.name: file.read_bytes() for file in (store.root / project_id).glob('*.json*')} == disk
                assert _actions(calls) == [('POST', SUBMIT), ('GET', POLL), ('GET', ASSET)]
            finally:
                release.set()
                continue_cancel.set()
                if cancel is not None:
                    await _cancel_worker(cancel)
                await _cancel_worker(worker)

    asyncio.run(scenario())


@pytest.mark.parametrize('video_stub', ['manual-cancel'], indirect=True)
@pytest.mark.parametrize('phase', ['live', 'auto', 'executor'])
def test_shutdown_pauses_accepted_video_and_drains_before_close_575(project_env, video_stub, monkeypatch, phase):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, polling, release, _ = video_stub
        async with _client() as client:
            executor_future = None
            if phase == 'executor':
                monkeypatch.setattr(main, 'GLOBAL_LOOP', None)
                submitted = await client.post(f'/api/project-library/{project_id}/video-generation-tasks', json={
                    'prompt': 'executor fallback uses the same task', 'routing_mode': 'manual', 'provider_id': PROVIDER_ID,
                    'model': MODEL, 'duration': 5, 'result_node_id': 'video', 'base_revision': 1,
                })
                assert submitted.status_code == 202, submitted.text
                task_id = submitted.json()['task_id']
                executor_future = main.PROJECT_VIDEO_GENERATION_FUTURES[task_id]
                assert await asyncio.to_thread(polling.wait, 10), calls
                with main.CANVAS_TASK_LOCK:
                    worker, = api._VIDEO_LIVE_WORKERS[task_id]
                assert worker.get_loop() is not asyncio.get_running_loop()
                receipt = _durable(store, project_id, task_id)['provider_task']
            else:
                _, task_id, worker, store, receipt = await _submit_and_resume(
                    client, project_id, store, monkeypatch, video_stub, phase,
                )
            real_close = store.close
            at_close = []

            def close(*, timeout):
                assert executor_future is None or executor_future.done()
                at_close.append((worker.done(), _durable(store, project_id, task_id)))
                return real_close(timeout=timeout)

            try:
                with monkeypatch.context() as patch:
                    patch.setattr(store, 'close', close)
                    await asyncio.wait_for(main.shutdown_event(), 5)
                assert len(at_close) == 1 and at_close[0][0]
                reopen = ProjectStore(store.root, snapshot_delay=0)
                try:
                    actual = _durable(reopen, project_id, task_id)
                    assert actual and at_close[0][1]
                    for observed in (actual, at_close[0][1]):
                        assert observed['id'] == task_id and observed['status'] == 'pending'
                        assert observed['provider_task'] == receipt
                    assert not reopen.canvas(project_id)['history']
                finally:
                    reopen.close()
                assert _actions(calls) == [('POST', SUBMIT)] + [('GET', POLL)] * (1 + (phase == 'auto'))
                assert task_id not in api._VIDEO_RESUME_WORKERS
                assert task_id not in main.PROJECT_VIDEO_GENERATION_FUTURES
            finally:
                release.set()
                if executor_future is None:
                    await _cancel_worker(worker)
                else:
                    if not worker.done():
                        api._cancel_generation_worker(worker)
                    await asyncio.wait_for(asyncio.gather(asyncio.wrap_future(executor_future), return_exceptions=True), 10)
                api._end_video_generation_shutdown()
                if store is not project_env[0]:
                    store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('wait_times_out', [False, True], ids=['drains', 'keeps-store-open-on-deadline'])
def test_shutdown_tracks_manual_video_settlement_past_poll_phase_575(project_env, video_stub, monkeypatch, wait_times_out):
    async def scenario():
        store, project_id, *_ = project_env
        base, calls, polling, release, _ = video_stub
        _allow_stub_asset(monkeypatch, base)
        entered, resume_write, write_finished = (threading.Event() for _ in range(3))
        async with _client() as client:
            url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            shutdown = None
            try:
                assert await asyncio.to_thread(polling.wait, 5)
                stop = await client.post(url + '/cancel')
                assert stop.status_code == 200 and stop.json()['can_recover'], stop.text
                await asyncio.wait_for(asyncio.wait({worker}), 5)
                prior = _durable(store, project_id, task_id)['history_record']
                store = _reopen_store(store, project_id, task_id, monkeypatch)
                original_close = store.close
                at_close = []

                def complete(*args, **kwargs):
                    entered.set()
                    try:
                        assert resume_write.wait(5)
                        # An interrupted local settlement is not evidence of upstream failure.
                        raise OSError('synthetic blocked local completion failure')
                    finally:
                        write_finished.set()

                def close(*, timeout):
                    at_close.append((worker.done(), write_finished.is_set(), copy.deepcopy(_durable(store, project_id, task_id))))
                    return original_close(timeout=timeout)

                with monkeypatch.context() as patch:
                    patch.setattr(store, 'close', close)
                    patch.setattr(store, 'complete_media_generation', complete)
                    refetch = await client.get(url, params={'recover': '1'})
                    assert refetch.status_code == 200 and refetch.json()['resuming'], refetch.text
                    worker = api._VIDEO_RESUME_WORKERS[task_id]
                    release.set()
                    assert await asyncio.to_thread(entered.wait, 5)
                    assert task_id not in api._MANUAL_VIDEO_POLLS
                    cancel = await client.post(url + '/cancel')
                    assert cancel.status_code == 409 and not worker.done()
                    if wait_times_out:
                        patch.setattr(api, '_GENERATION_SHUTDOWN_TIMEOUT', .03)
                    shutdown = asyncio.create_task(main.shutdown_event())
                    if wait_times_out:
                        with pytest.raises(RuntimeError, match='ProjectStore left open'):
                            await asyncio.wait_for(shutdown, 3)
                        assert not worker.done() and not at_close and not write_finished.is_set()
                        assert _durable(store, project_id, task_id)['history_record'] == prior
                        blocked = await client.get(url, params={'recover': '1'})
                        assert blocked.status_code == 503
                    else:
                        async with asyncio.timeout(3):
                            while not worker.cancelling():
                                await asyncio.sleep(.01)
                        assert not shutdown.done() and not at_close and not write_finished.is_set()
                    resume_write.set()
                    await asyncio.wait_for(asyncio.wait({worker}), 5)
                    if wait_times_out:
                        await asyncio.wait_for(main.shutdown_event(), 5)
                    else:
                        await asyncio.wait_for(shutdown, 5)
                    assert len(at_close) == 1 and at_close[0][:2] == (True, True)
                    assert at_close[0][2]['history_record'] == prior
                assert _actions(calls) == [('POST', SUBMIT), ('GET', POLL), ('GET', POLL), ('GET', ASSET)]
            finally:
                release.set()
                resume_write.set()
                if shutdown is not None and not shutdown.done():
                    await asyncio.wait({shutdown})
                await _cancel_worker(worker)
                api._end_video_generation_shutdown()
                if store is not project_env[0]:
                    store.close()

    asyncio.run(scenario())
