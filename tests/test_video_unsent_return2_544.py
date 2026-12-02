"""#544 ②: deleting a registered node through the public canvas route must settle its unsent task."""
import asyncio
import threading

import httpx
import pytest

import main
from app.services import generation
from firefly_projects import ProjectStore
from tests.test_video_submit_544 import PAYLOAD, PROVIDER


@pytest.mark.parametrize('recreate', [False, True], ids=['deleted', 'replaced'])
def test_removing_video_node_before_dispatch_is_terminal_544(monkeypatch, tmp_path, recreate):
    root = tmp_path / 'projects'
    store = ProjectStore(root, snapshot_delay=0)
    release_marker = threading.Event()
    marker_results = []
    provider_posts = []
    task_id = None

    def upstream(request):
        if request.method == 'POST':
            provider_posts.append(str(request.url))
        return httpx.Response(500, json={'error': 'unexpected upstream request'})

    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(main, 'load_api_providers', lambda: [PROVIDER])
    monkeypatch.setattr(main, 'provider_env_key_value', lambda _id: 'fixture-key-544')
    monkeypatch.setattr(generation, '_create_upstream_async_client', lambda *_args, **_kwargs:
                        httpx.AsyncClient(transport=httpx.MockTransport(upstream), trust_env=False))

    async def scenario():
        nonlocal store, task_id
        loop = asyncio.get_running_loop()
        marker_entered = asyncio.Event()
        store_call = main.project_store_call

        def pause_before_marker(method, *args, **kwargs):
            if method != 'mark_video_generation_dispatching':
                return store_call(method, *args, **kwargs)
            # Wait outside the store lock so PATCH can commit before the real marker call.
            loop.call_soon_threadsafe(marker_entered.set)
            assert release_marker.wait(15), 'test did not release the dispatch marker'
            marked = store_call(method, *args, **kwargs)
            marker_results.append(marked)
            return marked

        monkeypatch.setattr(main, 'GLOBAL_LOOP', loop)
        monkeypatch.setattr(main, 'project_store_call', pause_before_marker)
        project_id = store.create_project('removed video #544')['id']
        store.apply_mutations(project_id, [
            {'op': 'upsert_node', 'node': {'id': node_id, 'type': 'smart-image'}}
            for node_id in ('video', 'keeper')
        ], base_revision=0)
        project_url = f'/api/project-library/{project_id}'
        tasks_url = project_url + '/video-generation-tasks'
        global_url = f'/api/global-tasks?project_id={project_id}'

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://127.0.0.1',
                                     headers={'origin': 'http://127.0.0.1'}) as client:
            async def get_json(url):
                response = await client.get(url)
                assert response.status_code == 200, response.text
                return response.json()

            submitted = await client.post(tasks_url, json={
                **PAYLOAD, 'result_node_id': 'video', 'routing_mode': 'manual', 'duration': 5,
                'base_revision': 1, 'idempotency_key': 'remove-before-marker-544',
            })
            assert submitted.status_code == 202, submitted.text
            registration = submitted.json()
            task_id = registration['task_id']
            task_url = f'{tasks_url}/{task_id}'
            worker = main.PROJECT_VIDEO_GENERATION_FUTURES[task_id]
            try:
                await asyncio.wait_for(marker_entered.wait(), timeout=8)
                pending, = registration['registered_node']['pendingTasks']
                assert pending['taskId'] == task_id and pending['video_submission_state'] == 'registered'
                assert (await get_json(task_url))['status'] == 'running'
                mutations = [{'op': 'remove_node', 'node_id': 'video'}]
                if recreate:
                    mutations.append({'op': 'upsert_node', 'node': {'id': 'video', 'type': 'smart-image', 'x': 90}})
                patched = await client.patch(project_url + '/canvas', json={
                    'base_revision': registration['project_revision'], 'mutations': mutations,
                })
                assert patched.status_code == 200, patched.text
                patched_nodes = (await get_json(project_url))['canvas']['nodes']
                assert {node['id'] for node in patched_nodes} == ({'keeper', 'video'} if recreate else {'keeper'})
                assert not any(node.get('pendingTasks') for node in patched_nodes)
            finally:
                release_marker.set()
                await asyncio.wait_for(worker, timeout=10)

            settled = await get_json(task_url)
            active = await get_json(global_url + '&status=active')
            active_ids = [row['task_id'] for row in active['tasks']]
            print(f'PATCH {patched.status_code}, marker={marker_results}, provider POSTs={len(provider_posts)}, '
                  f'task={settled["status"]}, active={task_id in active_ids}, code={settled.get("code")}, '
                  f'error={settled.get("error")}')
            assert marker_results == [False] and provider_posts == []
            assert (settled['status'], task_id in active_ids) == ('failed', False)
            assert settled['code'] == 'video_registration_unsent'
            assert '未发送' in settled['error'] and '未扣费' in settled['error']
            assert not settled.get('submission_unknown') and not settled.get('can_recover')
            row, = [row for row in (await get_json(global_url))['tasks'] if row['task_id'] == task_id]
            assert row['status'] == 'failed' and row['error'] == settled['error']

            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(task_id)
            store.close()
            store = ProjectStore(root, snapshot_delay=0)
            monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
            reopened = await get_json(task_url + '?recover=1')
            assert (reopened['status'], reopened['code'], reopened['error']) == (
                'failed', 'video_registration_unsent', settled['error'],
            )
            canvas = (await get_json(project_url))['canvas']
            assert canvas['nodes'] == patched_nodes  # A fresh node must not inherit the old task's state.
            history, = [record for record in canvas['history'] if record.get('task_id') == task_id]
            assert (history['status'], history['code'], history['error'], history['result_node_id']) == (
                'failed', 'video_registration_unsent', settled['error'], 'video',
            )
            assert not history['outputs'] and provider_posts == []

    try:
        asyncio.run(scenario())
    finally:
        store.close()
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(task_id, None)
