"""Browser batches on the same node retain already-published output when a peer settles."""
import asyncio
import base64
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
import io
import time

from fastapi.testclient import TestClient
from PIL import Image
import pytest


@pytest.mark.parametrize(('a_end', 'overlap'), [
    ('cancel', True), ('error', True), ('error', False),
    ('timeout', True), ('success', True), ('unsent', False),
], ids=[
    'cancel-before-peer', 'error-before-peer', 'partial-on-error',
    'timeout-before-peer', 'success-before-peer', 'partial-on-unsent',
])
def test_browser_image_peer_settlement_727(tmp_path, monkeypatch, a_end, overlap):
    import main
    from app import core
    from app.routers import api_project_library as router
    from app.services.generation_failures import ImageSubmitNotSent
    from firefly_projects import ProjectStore

    origin = 'http://127.0.0.1'
    node_id = 'peer-settlement-727'
    provider, model = 'fixture-peer-727', 'fixture-square-727'
    providers = [{
        'id': provider, 'name': 'Fixture peer 727', 'enabled': True, 'protocol': 'openai',
        'base_url': 'https://provider.invalid/v1', 'image_models': [model],
        'image_model_capabilities': {model: {
            'sizes': ['1024x1024'], 'media_types': ['image'], 'aspect_ratios': ['1:1'],
            'resolutions': ['1k'], 'max_reference_images': 0,
        }},
    }]
    tasks, calls = {}, []
    a_gate, b_gate = Future(), Future()
    image = io.BytesIO()
    Image.new('RGB', (3, 2), (71, 29, 37)).save(image, format='PNG')
    encoded = base64.b64encode(image.getvalue()).decode('ascii')

    async def generate(prompt, *_args, **kwargs):
        calls.append(prompt)
        if prompt == 'task A' and calls.count(prompt) == 2:
            kwargs['progress_callback']('provider_generating')
            event = asyncio.Event()
            a_gate.set_result((asyncio.get_running_loop(), event.set, router.image_candidate_timeout.get()))
            await event.wait()
            if a_end in {'cancel', 'error'}:
                raise RuntimeError('synthetic provider failure after the first archive')
            if a_end == 'unsent':
                raise ImageSubmitNotSent('synthetic connection failure', agent_replay_safe=False)
        if prompt == 'task B':
            event = asyncio.Event()
            b_gate.set_result((asyncio.get_running_loop(), event.set, None))
            await event.wait()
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
        project_id = store.create_project('Offline browser settlement 727')['id']
        prior_png = io.BytesIO()
        Image.new('RGB', (3, 2), (13, 41, 79)).save(prior_png, format='PNG')
        prior = store.import_media(project_id, prior_png.getvalue(), 'old.png', 'image/png')
        store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {
            'id': node_id, 'type': 'smart-image', 'images': [{'asset_id': prior['asset_id'], 'kind': 'image'}],
        }}], base_revision=0)
        endpoint = f'/api/project-library/{project_id}'
        task_endpoint = f'{endpoint}/image-generation-tasks'
        terminal = {'succeeded', 'failed', 'partial_failed', 'timeout', 'cancelled'}

        def canvas():
            response = client.get(endpoint)
            assert response.status_code == 200, response.text
            return response.json()['canvas']

        def result_node(snapshot):
            return next(node for node in snapshot['nodes'] if node['id'] == node_id)

        def start(prompt, count):
            response = client.post(task_endpoint, json={
                'prompt': prompt, 'routing_mode': 'manual', 'provider_id': provider, 'model': model,
                'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k', 'n': count,
                'result_node_id': node_id, 'base_revision': canvas()['revision'],
                'idempotency_key': f'offline-peer:727:{prompt[-1]}',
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

        def history(task_id, snapshot):
            record, = [row for row in snapshot['history'] if row.get('task_id') == task_id]
            return record

        def release(future):
            loop, wake, _ = future.result(timeout=8)
            if not loop.is_closed():
                loop.call_soon_threadsafe(wake)

        task_a = start('task A', 2)
        try:
            a_gate.result(timeout=8)
            observe(task_a, lambda task: task.get('progress', {}).get('candidate_phases') == [
                'completed', 'provider_generating',
            ])
            snapshot = canvas()
            image_a, = history(task_a, snapshot)['outputs']
            assert [item.get('output_id') for item in result_node(snapshot)['images']].count(image_a['output_id']) == 1
            if overlap:
                task_b = start('task B', 1)
                b_gate.result(timeout=8)
                assert {task['taskId'] for task in result_node(canvas())['pendingTasks']} == {task_a, task_b}
            if a_end == 'cancel':
                cancelled = client.post(f'{task_endpoint}/{task_a}/cancel')
                assert cancelled.status_code == 200, cancelled.text
            if a_end == 'timeout':
                loop, _, timer = a_gate.result()
                loop.call_soon_threadsafe(lambda: timer.reschedule(loop.time()))
            else:
                release(a_gate)
            settled_a = observe(task_a, lambda task: task['status'] in terminal)
            after_a = canvas()
            record_a = history(task_a, after_a)
            output_ids_a = [item['output_id'] for item in record_a['outputs']]
            assert len(output_ids_a) == (2 if a_end == 'success' else 1) and image_a['output_id'] in output_ids_a
            if not overlap:
                assert settled_a['status'] == record_a['status'] == 'partial_failed'
                assert not any(text in record_a['error'] for text in ('未扣费', '不会扣费'))
                if a_end == 'unsent':
                    assert '未发出' in record_a['error']
                assert [item['output_id'] for item in result_node(after_a)['images']] == output_ids_a
                return

            assert [task['taskId'] for task in result_node(after_a)['pendingTasks']] == [task_b]
            release(b_gate)
            settled_b = observe(task_b, lambda task: task['status'] in terminal)
            assert settled_b['status'] == 'succeeded', settled_b
            final = canvas()
            image_b, = history(task_b, final)['outputs']
            final_ids = [item['output_id'] for item in result_node(final)['images']]
            assert image_a['asset_id'] == image_b['asset_id'] and image_a['output_id'] != image_b['output_id']
            assert sorted(final_ids) == sorted([*output_ids_a, image_b['output_id']]), (
                'B finishing must not remove the already-published outputs of settled task A or keep stale media'
            )
            expected_status = {'cancel': 'cancelled', 'error': 'partial_failed',
                               'timeout': 'partial_failed', 'success': 'succeeded'}[a_end]
            assert settled_a['status'] == record_a['status'] == expected_status
            assert history(task_a, final)['outputs'] == record_a['outputs']
            assert not result_node(final).get('pendingTasks')
            assert calls == ['task A', 'task A', 'task B']
        finally:
            for gate in (a_gate, b_gate):
                if gate.done():
                    release(gate)
