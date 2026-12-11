"""#727: overlapping browser tasks publish independent occurrences on one node."""
import asyncio
import base64
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
import io
import time

from fastapi.testclient import TestClient
from PIL import Image
import pytest


NODE = 'overlap-result-727'
TERMINAL = {'succeeded', 'failed', 'partial_failed', 'timeout', 'cancelled'}


@pytest.mark.parametrize('b_first', [False, True], ids=['a-partial-before-b', 'b-before-a-partial'])
def test_browser_overlap_retains_a_partial_when_b_finishes(tmp_path, monkeypatch, b_first):
    import main
    from app import core
    from app.routers import api_project_library as router
    from firefly_projects import ProjectStore

    origin = 'http://127.0.0.1'
    provider, model = 'fixture-overlap-727', 'fixture-square-727'
    providers = [{
        'id': provider, 'name': 'Fixture overlap 727', 'enabled': True, 'protocol': 'openai',
        'base_url': 'https://provider.invalid/v1', 'image_models': [model],
        'image_model_capabilities': {model: {
            'sizes': ['1024x1024'], 'media_types': ['image'], 'aspect_ratios': ['1:1'],
            'resolutions': ['1k'], 'max_reference_images': 0,
        }},
    }]
    tasks, calls, hanging, release_ready = {}, [], Future(), Future()
    image = io.BytesIO()
    Image.new('RGB', (3, 2), (71, 29, 37)).save(image, format='PNG')
    encoded = base64.b64encode(image.getvalue()).decode('ascii')

    async def generate(prompt, *_args, **kwargs):
        calls.append(prompt)
        if prompt == 'task A':
            if calls.count(prompt) == 2:
                kwargs['progress_callback']('provider_generating')
                hanging.set_result((asyncio.get_running_loop(), router.image_candidate_timeout.get()))
                await asyncio.Event().wait()
            if b_first:
                ready = asyncio.Event()
                release_ready.set_result(ready.set)
                await ready.wait()
        return {'type': 'b64', 'value': encoded, 'mime_type': 'image/png'}, {'id': f'upstream-{prompt}'}

    for module in (main, core, router):
        monkeypatch.setattr(module, 'CANVAS_TASKS', tasks)
    for registry in ('PROJECT_IMAGE_GENERATION_FUTURES', 'PROJECT_IMAGE_GENERATION_ORPHANS'):
        isolated = {}
        for module in (main, core, router):
            monkeypatch.setattr(module, registry, isolated)
    monkeypatch.setattr(main, 'GLOBAL_LOOP', None)
    monkeypatch.setattr(main, 'load_api_providers', lambda: providers)
    monkeypatch.setattr(main, 'generate_ai_image', generate)
    monkeypatch.setattr(router, 'image_generation_task_timeout_seconds', lambda: 20.0)

    with (
        closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store,
        closing(TestClient(main.app, base_url=origin, headers={'Origin': origin})) as client,
        ThreadPoolExecutor(max_workers=2) as worker,
    ):
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        monkeypatch.setattr(core, 'PROJECT_IMAGE_GENERATION_EXECUTOR', worker)
        project_id = store.create_project('Offline browser overlap 727')['id']
        stale = store.import_media(project_id, image.getvalue(), 'preexisting.png', 'image/png') if b_first else None
        store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {
            'id': NODE, 'type': 'smart-image',
            'images': [{'asset_id': stale['asset_id'], 'kind': 'image'}] if stale else [],
        }}], base_revision=0)
        endpoint = f'/api/project-library/{project_id}'
        task_endpoint = f'{endpoint}/image-generation-tasks'

        def canvas():
            response = client.get(endpoint)
            assert response.status_code == 200, response.text
            return response.json()['canvas']

        def start(prompt, count, revision):
            response = client.post(task_endpoint, json={
                'prompt': prompt, 'routing_mode': 'manual', 'provider_id': provider, 'model': model,
                'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k', 'n': count,
                'result_node_id': NODE, 'base_revision': revision, 'idempotency_key': f'offline:727:{prompt[-1]}',
            })
            assert response.status_code == 202, response.text
            return response.json()['task_id']

        def observe(task_id, condition):
            deadline = time.monotonic() + 8
            while True:
                response = client.get(f'{task_endpoint}/{task_id}?recover=0')
                assert response.status_code == 200, response.text
                task = response.json()
                if condition(task):
                    return task
                assert time.monotonic() < deadline, task
                time.sleep(0.02)

        def result_node(snapshot):
            return next(node for node in snapshot['nodes'] if node['id'] == NODE)

        def partial_a():
            observe(task_a, lambda task: task.get('progress', {}).get('candidate_phases') == [
                'completed', 'provider_generating',
            ])
            snapshot = canvas()
            record, = [row for row in snapshot['history'] if row.get('task_id') == task_a]
            output, = record['outputs']
            assert [item['output_id'] for item in result_node(snapshot)['images']].count(output['output_id']) == 1
            return output

        def image_ids(node):
            return sorted(item['output_id'] for item in node['images'])

        task_a = start('task A', 2, canvas()['revision'])
        loop, timer = hanging.result(timeout=8)
        try:
            if not b_first:
                output_a = partial_a()
            task_b = start('task B', 1, canvas()['revision'])
            terminal_b = observe(task_b, lambda task: task['status'] in TERMINAL)
            assert terminal_b['status'] == 'succeeded', terminal_b
            output_b, = terminal_b['result']['history_record']['outputs']
            after_b = result_node(canvas())
            assert [task['taskId'] for task in after_b['pendingTasks']] == [task_a]
            if b_first:
                assert image_ids(after_b) == [output_b['output_id']]
                loop.call_soon_threadsafe(release_ready.result(timeout=8))
                output_a = partial_a()
            assert output_a['asset_id'] == output_b['asset_id']
            if stale:
                assert output_b['asset_id'] == stale['asset_id']
            assert output_a['output_id'] != output_b['output_id']
            expected_ids = sorted([output_a['output_id'], output_b['output_id']])
            assert image_ids(result_node(canvas()) if b_first else after_b) == expected_ids, (
                'once B is terminal and A has published, both occurrences must remain while A is pending'
            )
        finally:
            if release_ready.done():
                loop.call_soon_threadsafe(release_ready.result())
            # Expire the real candidate deadline only after observing the overlap.
            loop.call_soon_threadsafe(lambda: timer.reschedule(loop.time()))

        observe(task_a, lambda task: task['status'] in TERMINAL)
        settled = result_node(canvas())
        assert image_ids(settled) == expected_ids
        assert not settled.get('pendingTasks')

        task_c = start('task C', 1, canvas()['revision'])
        terminal_c = observe(task_c, lambda task: task['status'] in TERMINAL)
        assert terminal_c['status'] == 'succeeded', terminal_c
        output_c, = terminal_c['result']['history_record']['outputs']
        assert output_c['output_id'] not in expected_ids
        assert image_ids(result_node(canvas())) == [output_c['output_id']], 'a non-overlap batch replaces stale outputs'
        assert calls == ['task A', 'task A', 'task B', 'task C']
