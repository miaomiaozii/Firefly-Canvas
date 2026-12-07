"""Offline #633 regressions for the authenticated Soon Agent video route."""

import asyncio
from dataclasses import replace
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi import HTTPException

import main
from app.routers import api_project_library
from app.services import agent_video_wire, generation
from tests import test_agent_video_572 as existing
from tests import test_agent_video_provider_route_572 as configured
from tests.test_agent_video_572 import video572  # noqa: F401
from tests.test_agent_video_provider_route_572 import route572  # noqa: F401


MODEL_HEADER = 'x-studio-request-model'
NATIVE_MODEL = 'google/veo-3.1'
TASK = 'synthetic-task-model-header-633'
STATUS_URL = f'{existing.SUBMIT}/{TASK}'
CONTENT_URL = f'{STATUS_URL}/content?index=0'
V1 = 'agent-soon-v1'
V2 = 'agent-soon-v2'


def _sign_633(profile, purpose, provider, key, fields, *, model_header=(MODEL_HEADER, NATIVE_MODEL)):
    # Replay the persisted HMAC protocol without using the production signer or hashing a captured binding.
    message = [profile, purpose, provider['id'], existing.MODEL, provider['base_url'],
               existing.SUBMIT, 'x-studio-channel-group', 'openrouter']
    if profile == V2:
        message.extend(model_header)
    message.append(fields)
    wire = json.dumps(message, ensure_ascii=True, separators=(',', ':'), sort_keys=True).encode('ascii')
    return f'{profile}:' + hmac.new(f'Bearer {key}'.encode('ascii'), wire, hashlib.sha256).hexdigest()


def _successful_upstream_633(request, *, submit_status='pending', output_key='urls'):
    if (request.method, str(request.url)) == ('POST', existing.SUBMIT):
        return httpx.Response(200, json={'id': TASK, 'status': submit_status})
    if (request.method, str(request.url)) == ('GET', STATUS_URL):
        return httpx.Response(200, json={'id': TASK, 'status': 'completed',
                                         output_key: ['https://ignored-633.invalid/video.mp4']})
    assert (request.method, str(request.url)) == ('GET', CONTENT_URL)
    return httpx.Response(200, content=existing.VIDEO, headers={'Content-Type': 'video/mp4'})


def _assert_requests_633(calls, legs, key, expected_model):
    assert [(request.method, str(request.url)) for request in calls] == legs
    assert [request.headers.get('authorization') for request in calls] == [f'Bearer {key}'] * len(legs)
    assert [request.headers.get('x-studio-channel-group') for request in calls] == ['openrouter'] * len(legs)
    assert [request.headers.get(MODEL_HEADER) for request in calls] == [expected_model] * len(legs)


async def _approve_633(client, video572, confirm):
    token = existing._video572_ok(await existing._token(client, video572, confirm))['decision_token']
    existing._video572_ok(await existing._decide(client, video572, confirm, token))
    return token


async def _recover_633(client, video572, task_id):
    response = await existing._rest(client, video572, 'status', {'task_id': task_id, 'recover': True})
    for workers in (api_project_library._MANUAL_VIDEO_POLLS, api_project_library._VIDEO_RESUME_WORKERS):
        if worker := workers.get(task_id):
            await asyncio.wait_for(asyncio.shield(worker), existing.WAIT)
    return response


@pytest.mark.parametrize('cold', [False, True], ids=['approved', 'cold-recovery'])
def test_soon_agent_633_routes_all_authenticated_legs_by_native_model(video572, route572, cold, monkeypatch):
    configured._save_provider(video572, configured.PROVIDER_ID)
    approved_plans = []
    start = api_project_library.start_agent_project_video

    async def record_approved_plan(project, task_id, payload, snapshot, route, refs, provider, store, plan, claim):
        approved_plans.append(plan)
        return await start(project, task_id, payload, snapshot, route, refs, provider, store, plan, claim)

    monkeypatch.setattr(api_project_library, 'start_agent_project_video', record_approved_plan)

    async def scenario():
        async with existing._video572_client(video572) as client:
            preview, task_id, event = await existing._awaiting(client, video572)
            key, confirm = preview['preflight_id'], event['confirm_id']
            assert event['params']['video'] == preview['video']
            assert preview['video']['model'] == existing.MODEL
            assert not video572.upstream.calls

            directory = video572.store._project_directory(video572.pid)
            durable_gets = []
            approved_at_post = []
            recovering = False

            def upstream(request):
                if (request.method, str(request.url)) == ('POST', existing.SUBMIT):
                    approved_at_post.append(any(
                        e['type'] == 'confirm_resolved' and e['confirm_id'] == confirm and e.get('approved')
                        for e in video572.journal
                    ))
                elif not recovering:
                    saved = json.loads((directory / 'canvas.json').read_text(encoding='utf-8'))
                    durable = api_project_library.durable_project_video_task(saved, task_id)
                    durable_gets.append(durable['provider_task'])
                    if cold and (request.method, str(request.url)) == ('GET', STATUS_URL):
                        return httpx.Response(403)
                return _successful_upstream_633(request)

            video572.upstream.handle = upstream
            token = await _approve_633(client, video572, confirm)
            await existing._join(video572, key, task_id)
            assert approved_at_post == [True]
            receipt = durable_gets[0]
            assert (receipt['provider_id'], receipt['model'], receipt['task_id']) == (
                configured.PROVIDER_ID, existing.MODEL, TASK)
            assert durable_gets == [receipt] * (1 if cold else 2)

            args = {'task_id': task_id}
            if cold:
                status = existing._video572_ok(await existing._rest(client, video572, 'status', args))
                assert status['can_recover']
                history = json.loads((directory / 'history.json').read_text(encoding='utf-8'))
                failed, = (row for row in history['records'] if row['task_id'] == task_id)
                assert failed['video_poll']['provider_task'] == receipt
                video572.service._previews.clear()
                api_project_library.CANVAS_TASKS.clear()
                recovering = True
                existing._video572_ok(await _recover_633(client, video572, task_id))
            else:
                existing._error(await existing._decide(client, video572, confirm, token), 409, 'CONFIRM_STALE')
                replay = existing._video572_ok(await existing._rest(client, video572, 'generate', {'preflight_id': key}))
                assert replay['task_id'] == task_id

            status = existing._video572_ok(await existing._rest(client, video572, 'status', args))
            assert status['status'] == 'succeeded'
            ledger, session_id = existing._video572_quota(video572)
            assert ledger.status(session_id).used == 1
            existing._video572_assert_public(status, video572.upstream.key, TASK, token)

            calls = video572.upstream.calls
            expected = [('POST', existing.SUBMIT), ('GET', STATUS_URL), ('GET', CONTENT_URL)]
            if cold:
                expected.insert(1, ('GET', STATUS_URL))
            body = json.loads(calls[0].content)
            assert body['model'] == NATIVE_MODEL
            _assert_requests_633(calls, expected, video572.upstream.key, body['model'])

            provider, = route572
            plan, = approved_plans
            assert plan.binding == _sign_633(V2, 'plan', provider, video572.upstream.key, [
                body['prompt'], body['duration'], body['aspect_ratio'], body['resolution'],
                body['generate_audio'], None, None,
            ])
            assert receipt == {
                'provider_id': provider['id'], 'model': existing.MODEL, 'task_id': TASK,
                'binding': _sign_633(V2, 'receipt', provider, video572.upstream.key, [TASK, STATUS_URL, CONTENT_URL]),
            }

    asyncio.run(scenario())


def _wire_633(provider):
    return main.CanvasVideoRequest(provider_id=provider['id'], model=existing.MODEL, prompt=existing.PROMPT,
                                   aspect_ratio='9:16', resolution='720p', duration=6, generate_audio=True)


@pytest.mark.parametrize(('profile', 'model_header'), [
    pytest.param(V1, (MODEL_HEADER, NATIVE_MODEL), id='authentic-v1'),
    pytest.param(V2, (MODEL_HEADER, existing.MODEL), id='signed-prefixed-model'),
    pytest.param(V2, ('x-other-model', NATIVE_MODEL), id='signed-other-header'),
])
def test_soon_agent_633_wrong_plan_cannot_enter_dispatch(video572, route572, profile, model_header):
    provider, = route572
    payload = _wire_633(provider)
    plan = agent_video_wire.prepare_agent_video_plan(payload, provider)
    wrong = replace(plan, binding=_sign_633(profile, 'plan', provider, video572.upstream.key, [
        payload.prompt, payload.duration, payload.aspect_ratio, payload.resolution,
        payload.generate_audio, payload.seed, None,
    ], model_header=model_header))
    admission = []
    receipts = []

    async def permit():
        admission.append(True)
        return True

    async def attach(receipt):
        receipts.append(receipt)
        return True

    video572.upstream.handle = lambda request: _successful_upstream_633(request, submit_status='completed')
    with pytest.raises(HTTPException) as exc:
        asyncio.run(generation.execute_canvas_video(payload, provider, attach, agent_video_plan=wrong, before_submit=permit))
    assert exc.value.detail['code'] == 'agent_video_plan_changed'
    assert exc.value.definitely_not_sent
    assert not admission and not receipts and not video572.upstream.calls


def test_soon_agent_633_only_authentic_legacy_receipt_allows_original_gets(video572, route572):
    provider, = route572
    key = video572.upstream.key
    fields = [TASK, STATUS_URL, CONTENT_URL]
    v1 = _sign_633(V1, 'receipt', provider, key, fields)
    v2 = _sign_633(V2, 'receipt', provider, key, fields)
    receipt = {'provider_id': provider['id'], 'model': existing.MODEL, 'task_id': TASK, 'binding': v1}
    video572.upstream.handle = _successful_upstream_633

    async def scenario():
        for invalid in (
            {**receipt, 'binding': v1.replace(V1, V2, 1)},
            {**receipt, 'binding': v2.replace(V2, V1, 1)},
            {**receipt, 'binding': _sign_633(V2, 'receipt', provider, key, fields,
                                            model_header=(MODEL_HEADER, existing.MODEL))},
            {**receipt, 'binding': _sign_633(V2, 'receipt', provider, key, fields,
                                            model_header=('x-other-model', NATIVE_MODEL))},
            {**receipt, 'task_id': TASK + '-changed'},
        ):
            with pytest.raises(HTTPException) as exc:
                await generation.recover_agent_video(provider, invalid, existing.MODEL)
            assert exc.value.detail['code'] == 'agent_video_receipt_mismatch'
            assert not video572.upstream.calls

        result = await generation.recover_agent_video(provider, receipt, existing.MODEL)
        assert result['task_id'] == TASK
        assert len(result['videos']) == 1
        _assert_requests_633(video572.upstream.calls, [('GET', STATUS_URL), ('GET', CONTENT_URL)], key, NATIVE_MODEL)

    asyncio.run(scenario())


def test_soon_browser_633_default_execution_does_not_send_agent_model_header(video572, route572):
    provider, = route572
    video572.upstream.handle = lambda request: _successful_upstream_633(request, output_key='unsigned_urls')
    result = asyncio.run(generation.execute_canvas_video(_wire_633(provider), provider))
    assert result['task_id'] == TASK
    assert len(result['videos']) == 1
    assert json.loads(video572.upstream.calls[0].content)['model'] == NATIVE_MODEL
    _assert_requests_633(video572.upstream.calls,
                         [('POST', existing.SUBMIT), ('GET', STATUS_URL), ('GET', CONTENT_URL)],
                         video572.upstream.key, None)
