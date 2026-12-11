"""#712: Agent runs of a Runware Nano Banana 3 node saved with a transparent background, offline only."""
import asyncio
import json

import pytest
from fastapi import HTTPException
from PIL import Image

import main
from app.routers import api_agent_tools
from app.services import agent_batch
from app.services.agent_generation_retry import model_plan
from app.services.model_specs import load_specs
from tests.test_agent_batch_400 import rest, status_until
from tests.test_agent_generation_failures_401 import start_batch, upstream
from tests.test_nb3_transparent_703 import _rgba_png
from tests.test_soon_async_edits_590 import _MODEL, _PROMPT, _PROVIDER, soon_edits_590  # noqa: F401
from tests.test_soon_runware_nb3_680 import _NB3, _body, _set_agent_nb3, nb3_680  # noqa: F401


def _canvas_payload_712(h, **settings):
    # The payload static/js/canvas-generation-tasks.js builds for the same saved node (square, 1K, product ref).
    return {
        'prompt': _PROMPT, 'reference_roles': ['product'], 'routing_mode': 'manual', 'provider_id': _PROVIDER,
        'model': _NB3, 'size': '1024x1024', 'width': 1024, 'height': 1024, 'aspect_ratio': '1:1',
        'resolution': '1k', 'quality': 'auto', 'n': 1, 'reference_asset_ids': [h.reference['asset_id']],
        'media_type': 'image', 'result_node_id': 'result', 'angle_preset': 'none',
        'base_revision': h.store.canvas(h.pid)['revision'], **settings,
    }


def _wire_without_task_uuid_712(h):
    body = dict(_body(h))
    body.pop('taskUUID')
    return body


def test_712_agent_transparent_run_sends_the_canvas_wire_and_keeps_alpha(nb3_680):
    h = nb3_680
    h.output = _rgba_png()
    _set_agent_nb3(h, ratio='square', resolution='1k', outputFormat='png', imageBackground='transparent')

    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json=_canvas_payload_712(
        h, output_format='png', background='transparent'))
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    h.assert_archived(h.wait_browser())
    canvas = _wire_without_task_uuid_712(h)
    assert canvas['settings'] == {'background': 'transparent'} and canvas['outputFormat'] == 'PNG', canvas
    h.posts.clear()
    h.calls.clear()
    h.poll_count = 0

    status, preflight = rest(h, 'preflight', {'node_ids': ['result']})
    assert status == 200 and preflight['blockers'] == [], preflight
    row, = preflight['items']
    assert row['background'] == 'transparent', row
    # Q3: the confirmation card prices the run from the same spec entry as the canvas control.
    prices = load_specs()['image_models'][_NB3]['parameters']['background']['estimated_usd']['transparent']
    assert row['background_estimated_usd'] == prices, row
    task = h.run('agent')
    h.assert_archived(task)

    agent = _wire_without_task_uuid_712(h)
    assert sorted(agent) == sorted(canvas)
    for field, value in canvas.items():
        assert agent[field] == value, field
    with h.reopen() as reader:
        output, = h.history_entry(reader)['outputs']
        path = reader.media_record(h.pid, output['asset_id'])['path']
    assert output['has_alpha'] is True and 'transparent_missing' not in output, output
    with Image.open(path) as stored:
        assert (stored.format, stored.mode) == ('PNG', 'RGBA')
        assert stored.getchannel('A').getextrema() == (0, 255)


def test_712_agent_refuses_transparent_jpeg_naming_both_settings(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, imageBackground='transparent', outputFormat='jpeg')
    # ADR 0006: the canvas marks this pair as a conflict; the Agent must not pick a format for the user.
    with pytest.raises(HTTPException) as caught:
        asyncio.run(api_agent_tools.prepare_generation(h.pid, 'result'))
    detail = caught.value.detail
    assert caught.value.status_code == 400 and detail['code'] == 'INVALID_ARGUMENT', detail
    reported = json.dumps(detail, ensure_ascii=False)
    assert 'runSettings.imageBackground' in reported and 'runSettings.outputFormat' in reported, reported
    assert 'Agent 暂不支持' not in reported, reported

    status, preflight = rest(h, 'preflight', {'node_ids': ['result']})
    assert status == 200 and preflight['items'] == [], preflight
    assert preflight['blockers'] == [{'node_id': 'result', 'code': 'INVALID_ARGUMENT'}]
    assert h.posts == [] and h.calls == []


def _background_refusal_712(detail, model):
    # #723: every refusal because the landing model cannot keep the saved transparency shares one code.
    assert detail['code'] == 'BACKGROUND_UNSUPPORTED', detail
    assert detail['details']['field'] == 'runSettings.imageBackground', detail
    reported = json.dumps(detail, ensure_ascii=False)
    assert model in reported and 'Agent 暂不支持' not in reported, reported


def test_712_saved_transparency_is_ignored_where_the_model_declares_no_background(nb3_680):
    h = nb3_680
    # #712 Q2: like the canvas, which hides the control there, the saved value is not part of this request.
    _set_agent_nb3(h, model=_MODEL, imageBackground='transparent', outputFormat='jpeg')
    plan = asyncio.run(api_agent_tools.prepare_generation(h.pid, 'result'))
    assert plan.payload.background == '' and 'background' not in plan.wire_spec, plan.wire_spec
    status, preflight = rest(h, 'preflight', {'node_ids': ['result']})
    assert status == 200 and preflight['blockers'] == [], preflight
    assert not {'background', 'background_estimated_usd'} & preflight['items'][0].keys()

    _set_agent_nb3(h, imageBackground='default', outputFormat='jpeg')
    plan = asyncio.run(api_agent_tools.prepare_generation(h.pid, 'result'))
    assert plan.payload.background == '' and 'background' not in plan.wire_spec, plan.wire_spec
    assert h.posts == [] and h.calls == []


def test_712_auto_route_to_a_model_without_background_is_refused(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, routingMode='auto', imageBackground='transparent', outputFormat='png')
    route = main.route_image_generation
    # Stands in for automatic routing choosing another checked model of the same provider.
    h.monkeypatch.setattr(main, 'route_image_generation', lambda request, providers, **_kw: route(
        request, providers, provider_id=_PROVIDER, model=_MODEL))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(api_agent_tools.prepare_generation(h.pid, 'result'))
    assert caught.value.status_code == 400
    _background_refusal_712(caught.value.detail, _MODEL)
    status, preflight = rest(h, 'preflight', {'node_ids': ['result']})
    assert status == 200 and preflight['items'] == [], preflight
    assert preflight['blockers'] == [{'node_id': 'result', 'code': 'BACKGROUND_UNSUPPORTED'}]
    assert h.posts == [] and h.calls == []


def test_712_retry_planning_never_drops_transparency(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, imageBackground='transparent', outputFormat='png')
    providers = main.load_api_providers()
    plan = asyncio.run(api_agent_tools.prepare_generation(h.pid, 'result'))
    same = model_plan(plan, providers, _NB3, provider_id=_PROVIDER)
    assert same.payload.background == 'transparent' and same.wire_spec['background'] == 'transparent'
    with pytest.raises(HTTPException) as caught:
        model_plan(plan, providers, _MODEL)
    _background_refusal_712(caught.value.detail, _MODEL)
    assert agent_batch._approved_fallback_plan(plan, providers, _MODEL) is None

    calls = []

    async def unavailable(*args, **_kw):
        calls.append(args[3])
        raise upstream(503, {'message': '无可用渠道'})

    h.monkeypatch.setattr(main, 'generate_ai_image', unavailable)
    batch = start_batch(h, ('result',), fallback_models=[_MODEL], max_retries=1)
    final = status_until(h, batch, lambda data: data['status'] in {'done', 'paused'}, timeout=12)
    row, = final['items']
    # The only approved fallback cannot keep the transparent background, so the batch stops and names it.
    assert row['status'] == 'failed' and row['attempts'] == 1, row
    # #723: its own code, so the Agent can tell this stop from an ordinary MODEL_UNAVAILABLE pause.
    assert row['failure']['code'] == 'BACKGROUND_UNSUPPORTED', row
    assert row['failure']['details']['field'] == 'runSettings.imageBackground', row
    assert 'runSettings.imageBackground' in row['failure']['hint'], row
    assert row['last_failure']['code'] == 'MODEL_UNAVAILABLE', row
    assert calls == [_NB3]

    status, body = rest(h, 'retry', {'task_id': row['task_id'], 'model': _MODEL})
    assert status == 400, body
    _background_refusal_712(body['detail'], _MODEL)
    assert h.events.empty() and calls == [_NB3]
