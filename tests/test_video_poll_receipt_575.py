import asyncio
import json
import shutil

import pytest

import main
from app.services import generation
from firefly_projects import ProjectStore, ProjectStoreError
from tests.test_video_receipt_544 import (
    ASSET, MODEL, POLL, PROVIDER_ID, SUBMIT, TASK_ID, VIDEO,
    _canvas, _client, _reopen_store, _submit, _task_result, project_env, video_stub,
)


def _pending_video_receipt_575(canvas, local_id):
    return next((pending.get('provider_task') for node in canvas['nodes']
                 for pending in node.get('pendingTasks', []) if pending.get('taskId') == local_id), None)


def _video_http_actions_575(calls):
    return [entry[:2] for entry in calls]


def test_receipt_is_durable_before_first_video_get_575(project_env, video_stub, monkeypatch, tmp_path):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, polling, release, _ = video_stub
        store.snapshot_delay = 3600
        async with _client() as client:
            url, local_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
                assert _video_http_actions_575(calls) == [('POST', SUBMIT), ('GET', POLL)]
                actual = _pending_video_receipt_575(store.open_project(project_id)['canvas'], local_id)
                assert actual['task_id'] == TASK_ID and actual['binding']
                copied = tmp_path / 'disk-at-first-get'
                shutil.copytree(store.root, copied)
                disk = json.loads((copied / project_id / 'canvas.json').read_text(encoding='utf-8'))
                restart = ProjectStore(copied, snapshot_delay=0)
                try:
                    after_reopen = _pending_video_receipt_575(restart.open_project(project_id)['canvas'], local_id)
                finally:
                    restart.close()
            finally:
                release.set()
                await asyncio.wait_for(worker, 15)
            assert (await client.get(url)).json()['status'] == 'succeeded'
        assert _video_http_actions_575(calls) == [('POST', SUBMIT), ('GET', POLL), ('GET', ASSET)]
        assert _pending_video_receipt_575(disk, local_id) == after_reopen == actual

    asyncio.run(scenario())


@pytest.mark.parametrize('failure_site', ['attach', 'flush'])
def test_receipt_persistence_failure_does_not_interrupt_original_video_poll_575(
    project_env, video_stub, monkeypatch, caplog, failure_site,
):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, polling, release, _ = video_stub
        store.snapshot_delay = 3600
        attempts = []
        attach = store.attach_media_generation_provider_task
        flush = store.flush

        def attach_with_fault(*args):
            if failure_site == 'attach':
                attempts.append('attach')
                raise OSError('synthetic secret from local persistence')
            return attach(*args)

        def flush_with_fault(*args, **kwargs):
            if failure_site == 'flush' and not polling.is_set() and any(
                entry.get('provider_task') for node in store.open_project(project_id)['canvas']['nodes']
                for entry in node.get('pendingTasks', [])
            ):
                attempts.append('flush')
                raise OSError('synthetic secret from local persistence')
            return flush(*args, **kwargs)

        monkeypatch.setattr(store, 'attach_media_generation_provider_task', attach_with_fault)
        monkeypatch.setattr(store, 'flush', flush_with_fault)
        async with _client() as client:
            url, _, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
            finally:
                release.set()
                await asyncio.wait_for(worker, 15)
            result = (await client.get(url)).json()
            assert result['status'] == 'succeeded', result
        assert _video_http_actions_575(calls) == [('POST', SUBMIT), ('GET', POLL), ('GET', ASSET)]
        assert attempts and len(attempts) <= 2
        assert 'provider receipt persistence unavailable' in caplog.text
        assert 'synthetic secret from local persistence' not in caplog.text

    asyncio.run(scenario())


@pytest.mark.parametrize('boundary', ['outer-timeout', 'archive'])
def test_uncertain_live_video_retains_original_receipt_for_manual_query_after_reopen_575(
    project_env, video_stub, monkeypatch, boundary,
):
    async def scenario():
        store, project_id, *_ = project_env
        base, calls, polling, release, _ = video_stub
        asset_guard = generation.ensure_public_generation_target

        async def allow_stub_video_only(locator, label):
            if locator == base + ASSET:
                return locator, {}, {}
            return await asset_guard(locator, label)

        monkeypatch.setattr(generation, 'ensure_public_generation_target', allow_stub_video_only)
        first_actions = [('POST', SUBMIT), ('GET', POLL)]
        if boundary == 'outer-timeout':
            monkeypatch.setattr(generation, 'IMAGE_POLL_INTERVAL', 2.0)
            monkeypatch.setattr(main, 'video_generation_task_timeout_seconds', lambda: 6.0)
        else:
            first_actions.append(('GET', ASSET))

            def archive_write_fails(*args, **kwargs):
                raise ProjectStoreError('synthetic local archive failure')

            monkeypatch.setattr(store, 'import_media_file', archive_write_fails)
        project_url = f'/api/project-library/{project_id}'
        async with _client() as client:
            url, local_id, worker = await _submit(client, project_url, monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
                if boundary == 'archive':
                    release.set()
                await asyncio.wait_for(worker, 15)
            finally:
                release.set()
            assert _video_http_actions_575(calls) == first_actions
            reopened = _reopen_store(store, project_id, local_id, monkeypatch)
            try:
                failed = (await client.get(url)).json()
                assert failed['status'] in {'failed', 'timeout'}, failed
                assert failed.get('submission_unknown') and failed.get('can_recover'), failed
                assert '可能已扣费' in failed['error']
                record, = reopened.open_project(project_id)['canvas']['history']
                assert record['video_poll']['provider_task']['task_id'] == TASK_ID
                assert record['video_poll']['provider_task']['binding']
                assert 'video_poll' not in failed['result']['history_record']
                blocked = await client.post(project_url + '/video-generation-tasks', json={
                    'prompt': 'do not dispatch a replacement', 'routing_mode': 'manual', 'provider_id': PROVIDER_ID,
                    'model': MODEL, 'duration': 5, 'result_node_id': 'video',
                    'base_revision': (await _canvas(client, project_url))['revision'],
                    'idempotency_key': 'explicit-new-attempt',
                })
                assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'video_submission_unknown'
                assert _video_http_actions_575(calls) == first_actions
                started = await client.get(url, params={'recover': 1})
                assert started.status_code == 200 and started.json()['resuming']
                result = await _task_result(client, url)
                assert result['status'] == 'succeeded', result.get('error')
                item, = result['result']['video_items']
                assert (await client.get(item['url'])).content == VIDEO
                record, = reopened.open_project(project_id)['canvas']['history']
                assert record['status'] == 'succeeded' and not record.get('video_poll')
            finally:
                reopened.close()
        assert _video_http_actions_575(calls) == [*first_actions, ('GET', POLL), ('GET', ASSET)]

    asyncio.run(scenario())
