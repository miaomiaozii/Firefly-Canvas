"""Status GET during result-download sidecar cleanup (#543 review)."""
import asyncio
import json

import httpx
import pytest

from tests.test_result_downloads_493 import Body, checkpoint, fixture, isolated_app, network, retrieval_result_png
from tests.test_result_downloads_d2_493 import client


@pytest.mark.parametrize('corrupt', [False, True], ids=['vanished', 'corrupt'])
def test_543_status_uses_canvas_only_when_enumerated_download_disappears(fixture, corrupt):
    f = fixture
    task_id = f.history['task_id']
    url = f'/api/project-library/{f.project}/image-generation-tasks/{task_id}?recover=0'
    network(f, lambda _: httpx.Response(200, stream=Body(retrieval_result_png())))

    async def run():
        await checkpoint(f)
        sidecar = next(f.queue._paths(f.history['id']))
        # Delay the real unlink until the status handler has enumerated this completed sidecar.
        with f.monkeypatch.context() as delayed:
            delayed.setattr(f.queue, 'discard', lambda _, **lease: None)
            assert (await f.queue.resume(f.project, f.history['id']))['status'] == 'succeeded'
        with f.main.CANVAS_TASK_LOCK:
            f.main.CANVAS_TASKS.pop(task_id, None)
        saved = f.store.canvas(f.project)['nodes'][0]['images'][0]
        original_paths = f.queue._paths
        seen = []

        def interleave(history_id='generation-*'):
            for path in original_paths(history_id):
                if history_id == 'generation-*' and path == sidecar:
                    seen.append(path)
                    if corrupt:
                        path.write_text('{', encoding='utf-8')
                    else:
                        path.unlink()
                yield path

        f.monkeypatch.setattr(f.queue, '_paths', interleave)
        async with client() as c:
            if corrupt:
                with pytest.raises(json.JSONDecodeError):
                    await c.get(url)
            else:
                response = await c.get(url)
                assert response.status_code == 200, response.text
                task = response.json()
                assert task['status'] == 'succeeded'
                assert [item['asset_id'] for item in task['result']['image_items']] == [saved['asset_id']]
        assert seen == [sidecar]

    try:
        asyncio.run(run())
    finally:
        with f.main.CANVAS_TASK_LOCK:
            f.main.CANVAS_TASKS.pop(task_id, None)
        assert [request.method for request in f.requests] == ['GET']
