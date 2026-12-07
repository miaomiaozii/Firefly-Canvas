"""#572 regression coverage for the Agent video provider's configured identity."""

import asyncio
import json

import httpx
import pytest

import main
from app.routers import api_agent_tools, api_project_library
from tests import test_agent_video_572 as existing
from tests.test_agent_video_572 import video572  # noqa: F401


PROVIDER_ID = 'provider-mwiob4sh'
OTHER_ID = 'provider-other572'
CATALOG_PROVIDER = {
    'id': PROVIDER_ID, 'name': 'soon', 'enabled': True, 'protocol': 'openai',
    'base_url': 'https://api.soonstudio.ai', 'video_models': [existing.MODEL],
}


@pytest.fixture
def route572(video572, monkeypatch):
    providers = [dict(CATALOG_PROVIDER)]
    video572.app.include_router(api_agent_tools.confirm_router)

    monkeypatch.setattr(main, 'load_api_providers', lambda **_: providers)
    monkeypatch.setattr(main, 'provider_env_key_value',
                        lambda provider_id: video572.upstream.key
                        if any(row['id'] == provider_id for row in providers) else '')
    return providers


async def _catalog(client, video572):
    response = await client.get(f'/api/projects/{video572.pid}/agent/models',
                                headers={'X-Agent-Project': video572.pid})
    return existing._video572_ok(response)


def _model_pairs(catalog):
    return [(row['provider_id'], row['model']) for row in catalog.get('video_models', [])]


def _save_provider(video572, provider_id):
    video572.nodes({**video572.target, 'runSettings': {**existing.VIDEO_SETTINGS, 'videoProvider': provider_id}})


def test_generated_provider_id_is_listed_by_models_list(video572, route572):
    async def scenario():
        async with existing._video572_client(video572) as client:
            assert _model_pairs(await _catalog(client, video572)) == [(PROVIDER_ID, existing.MODEL)]
            assert not video572.upstream.calls

    asyncio.run(scenario())


def test_configured_provider_approval_durable_receipt_and_recovery(video572, route572):
    _save_provider(video572, PROVIDER_ID)

    async def scenario():
        async with existing._video572_client(video572) as client:
            preview, task_id, event = await existing._awaiting(
                client, video572, provider_id=PROVIDER_ID, model=existing.MODEL)
            key, confirm = preview['preflight_id'], event['confirm_id']
            assert event['params']['video'] == preview['video']
            assert preview['video']['provider_id'] == PROVIDER_ID
            assert not video572.upstream.calls
            assert api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id) is None

            status_url = f'{existing.SUBMIT}/{existing.PROVIDER_TASK}'
            content_url = f'{status_url}/content?index=0'
            directory = video572.store._project_directory(video572.pid)
            receipts = []
            recovering = False

            def upstream(request):
                assert request.headers['authorization'] == f'Bearer {video572.upstream.key}'
                assert request.headers['x-studio-channel-group'] == 'openrouter'
                if request.method == 'POST':
                    assert str(request.url) == existing.SUBMIT
                    assert any(e['type'] == 'confirm_resolved' and e.get('approved') for e in video572.journal)
                    assert json.loads(request.content)['model'] == 'google/veo-3.1'
                    return httpx.Response(200, json={'id': existing.PROVIDER_TASK, 'status': 'queued'})
                assert request.method == 'GET'
                if not recovering:
                    assert str(request.url) == status_url
                    # Read the persisted canvas, not the worker's in-memory view of the receipt.
                    saved = json.loads((directory / 'canvas.json').read_text(encoding='utf-8'))
                    durable = api_project_library.durable_project_video_task(saved, task_id)
                    receipts.append(durable['provider_task'])
                    return httpx.Response(403)
                if str(request.url) == status_url:
                    return httpx.Response(200, json={'id': existing.PROVIDER_TASK, 'status': 'completed',
                                                     'unsigned_urls': ['https://unexpected.invalid/video.mp4']})
                assert str(request.url) == content_url
                return httpx.Response(200, content=existing.VIDEO, headers={'Content-Type': 'video/mp4'})

            video572.upstream.handle = upstream
            token = existing._video572_ok(await existing._token(client, video572, confirm))['decision_token']
            existing._video572_ok(await existing._decide(client, video572, confirm, token))
            await existing._join(video572, key, task_id)

            def calls():
                return [(r.method, str(r.url)) for r in video572.upstream.calls]

            dispatch = [('POST', existing.SUBMIT), ('GET', status_url)]
            assert calls() == dispatch
            receipt, = receipts
            assert (receipt['provider_id'], receipt['model'], receipt['task_id']) == (
                PROVIDER_ID, existing.MODEL, existing.PROVIDER_TASK)
            history = json.loads((directory / 'history.json').read_text(encoding='utf-8'))
            failed, = (row for row in history['records'] if row['task_id'] == task_id)
            assert failed['status'] == 'failed'
            original_receipt = failed['video_poll']['provider_task']
            assert {key: original_receipt[key] for key in receipt} == receipt
            assert existing._video572_ok(await existing._rest(client, video572, 'status', {
                'task_id': task_id,
            }))['can_recover']

            video572.service._previews.clear()
            api_project_library.CANVAS_TASKS.clear()
            recovering = True
            args = {'task_id': task_id, 'recover': True}

            async def recover():
                response = await existing._rest(client, video572, 'status', args)
                worker = api_project_library._VIDEO_RESUME_WORKERS.get(task_id)
                if worker is not None:
                    await asyncio.wait_for(asyncio.shield(worker), existing.WAIT)
                return response

            for changed in (
                [{**CATALOG_PROVIDER, 'id': OTHER_ID}],
                [{**CATALOG_PROVIDER, 'base_url': CATALOG_PROVIDER['base_url'] + '/v1'}],
                [CATALOG_PROVIDER, {**CATALOG_PROVIDER, 'id': OTHER_ID}],
            ):
                route572[:] = changed
                response = await recover()
                assert not response.is_success or response.json()['status'] != 'succeeded'
                assert calls() == dispatch
                history = json.loads((directory / 'history.json').read_text(encoding='utf-8'))
                saved, = (row for row in history['records'] if row['task_id'] == task_id)
                assert saved['video_poll']['provider_task'] == original_receipt
                api_project_library.CANVAS_TASKS.clear()

            route572[:] = [CATALOG_PROVIDER]
            existing._video572_ok(await recover())
            assert calls() == [*dispatch, ('GET', status_url), ('GET', content_url)]
            status = existing._video572_ok(await existing._rest(client, video572, 'status', {'task_id': task_id}))
            assert status['status'] == 'succeeded'

    asyncio.run(scenario())


def test_route_selection_ignores_display_name_but_rejects_stale_provider_pins(video572, route572):
    route572[:] = [
        {**CATALOG_PROVIDER, 'id': 'soon', 'base_url': 'https://api.soonstudio.ai.example.invalid'},
        {**CATALOG_PROVIDER, 'name': 'My video platform'},
    ]
    _save_provider(video572, '')

    async def scenario():
        async with existing._video572_client(video572) as client:
            assert _model_pairs(await _catalog(client, video572)) == [(PROVIDER_ID, existing.MODEL)]
            args = {'node_id': 'video'}
            preview = existing._video572_ok(await existing._rest(client, video572, 'preflight', args))
            assert preview['video']['provider_id'] == PROVIDER_ID
            existing._error(await existing._rest(client, video572, 'preflight', {**args, 'provider_id': 'soon'}),
                            400, 'AGENT_VIDEO_UNAVAILABLE')

            _save_provider(video572, 'soon')
            for pin in ({}, {'provider_id': PROVIDER_ID}):
                existing._error(await existing._rest(client, video572, 'preflight', {**args, **pin}),
                                400, 'AGENT_VIDEO_UNAVAILABLE')
            assert not video572.upstream.calls

    asyncio.run(scenario())


@pytest.mark.parametrize('override', [
    pytest.param({'enabled': False}, id='disabled'),
    pytest.param({'base_url': 'https://api.soonstudio.ai.example.invalid'}, id='lookalike-host'),
    pytest.param({'base_url': 'https://api.soonstudio.ai/openrouter'}, id='unapproved-base-path'),
    pytest.param({'protocol': 'gemini'}, id='wrong-protocol'),
    pytest.param({'video_models': ['unrelated/model']}, id='model-not-configured'),
    pytest.param({'video_generation_endpoint': existing.SUBMIT}, id='endpoint-override'),
    pytest.param({'model_protocols': {existing.MODEL: 'openai'}}, id='model-protocol-override'),
    pytest.param({'model_request_modes': {existing.MODEL: 'chat'}}, id='model-request-mode-override'),
    pytest.param({'video_model_capabilities': {existing.MODEL: {'adapter_schema': 'openai_video'}}},
                 id='adapter-override'),
])
def test_soon_provider_id_and_name_do_not_bypass_wire_requirements(video572, route572, override):
    route572[:] = [{**CATALOG_PROVIDER, 'id': 'soon', **override}]

    async def scenario():
        async with existing._video572_client(video572) as client:
            catalog = await _catalog(client, video572)
            assert not _model_pairs(catalog)
            existing._error(await existing._rest(client, video572, 'preflight', {'node_id': 'video'}),
                            400, 'AGENT_VIDEO_UNAVAILABLE')
            assert not video572.upstream.calls

    asyncio.run(scenario())


def test_two_matching_provider_rows_fail_closed_even_with_explicit_pin(video572, route572):
    route572.append({**CATALOG_PROVIDER, 'id': OTHER_ID, 'name': 'Second matching provider'})
    _save_provider(video572, PROVIDER_ID)

    async def scenario():
        async with existing._video572_client(video572) as client:
            for order in (route572[:], route572[::-1]):
                route572[:] = order
                catalog = await _catalog(client, video572)
                assert isinstance(catalog['models'], list)
                assert 'video_models' not in catalog
                error = catalog['video_error']
                assert error['code'] == 'AGENT_VIDEO_ROUTE_AMBIGUOUS'
                assert not any(value in json.dumps(error) for value in (
                    PROVIDER_ID, OTHER_ID, CATALOG_PROVIDER['base_url'], video572.upstream.key))
                for pin in ({}, {'provider_id': PROVIDER_ID}):
                    response = await existing._rest(client, video572, 'preflight', {'node_id': 'video', **pin})
                    existing._error(response, 409, 'AGENT_VIDEO_ROUTE_AMBIGUOUS')
            assert not video572.upstream.calls

    asyncio.run(scenario())


def test_provider_replacement_after_preflight_does_not_spend_approval(video572, route572):
    _save_provider(video572, '')

    async def scenario():
        async with existing._video572_client(video572) as client:
            preview, task_id, event = await existing._awaiting(client, video572)
            confirm = event['confirm_id']
            token = existing._video572_ok(await existing._token(client, video572, confirm))['decision_token']
            route572[:] = [{**CATALOG_PROVIDER, 'id': OTHER_ID}]
            revised = existing._video572_ok(await existing._rest(client, video572, 'preflight', {'node_id': 'video'}))
            assert (preview['video']['provider_id'], revised['video']['provider_id']) == (PROVIDER_ID, OTHER_ID)
            await existing._decide(client, video572, confirm, token)
            await existing._join(video572, preview['preflight_id'], task_id)
            status = existing._video572_ok(await existing._rest(client, video572, 'status', {'task_id': task_id}))
            assert status['status'] == 'not_submitted'
            assert not video572.upstream.calls
            assert api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id) is None
            ledger, session_id = existing._video572_quota(video572)
            assert ledger.status(session_id).used == 0

    asyncio.run(scenario())
