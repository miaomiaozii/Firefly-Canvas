"""#703: Nano Banana 3 transparent background on Soon's Runware channel, with a fake HTTP layer and no external I/O."""
import asyncio
import base64
import io
import json

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

import main
from app import core
from app.core import ProjectImageGenerationRequest
from app.routers import api_agent_tools, api_project_library
from app.services import agent_canvas_duplicate, agent_image_settings, generation, media
from app.services.model_specs import load_specs
from tests.test_agent_batch_400 import rest
from tests.test_soon_async_edits_590 import _PROMPT, _PROVIDER, _png_590, soon_edits_590  # noqa: F401
from tests.test_soon_runware_nb3_680 import _NB3, _SUBMIT, _body, _set_agent_nb3, nb3_680  # noqa: F401

_TRANSPARENT = {'background': 'transparent'}


def _rgba_png(alpha=0, mode='RGBA'):
    image = Image.new('RGBA', (9, 7), (200, 30, 30, 255))
    image.putpixel((0, 0), (0, 0, 0, alpha))
    buffer = io.BytesIO()
    image.convert(mode).save(buffer, 'PNG')
    return buffer.getvalue()


def _palette_png():
    image = Image.new('P', (9, 7), 1)
    image.putpalette([0, 0, 0, 200, 30, 30])
    image.putpixel((0, 0), 0)
    buffer = io.BytesIO()
    image.save(buffer, 'PNG', transparency=0)
    return buffer.getvalue()


def _submit_nb3_bg(h, *, background='transparent', output_format='', model=_NB3):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': model,
        'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k', 'output_format': output_format,
        'background': background, 'reference_asset_ids': [], 'result_node_id': 'result',
        'base_revision': h.revision, 'n': 1,
    })
    if response.status_code == 202:
        h.task_id = response.json()['task_id']
    return response


def _run_nb3_bg(h, **options):
    response = _submit_nb3_bg(h, **options)
    assert response.status_code == 202, response.text
    task = h.wait_browser()
    h.assert_archived(task)
    return task


def _result(h):
    with h.reopen() as reader:
        output, = h.history_entry(reader)['outputs']
        node, = [node for node in reader.canvas(h.pid)['nodes'] if node['id'] == 'result']
    image, = [image for image in node['images'] if image.get('asset_id') == output['asset_id']]
    return output, image


def _expected_body(h, output_format='PNG', **extra):
    return {'taskType': 'imageInference', 'taskUUID': h.task_uuid, 'model': 'google:gemini-nano-banana@3',
            'positivePrompt': _PROMPT, 'width': 1024, 'height': 1024, 'outputFormat': output_format,
            'includeCost': True, 'deliveryMethod': 'async', **extra}


def test_703_only_the_runware_entry_declares_background_with_a_price_not_below_the_measured_charge():
    specs = load_specs()['image_models']
    assert [model for model, spec in specs.items() if 'background' in spec.get('parameters', {})] == [_NB3]
    param = specs[_NB3]['parameters']['background']
    assert (param['type'], param['options'], param['default']) == ('enum', ['default', 'transparent'], 'default')
    # Settled upstream cost of one 1:1 transparent PNG per tier (R2 runs); the estimate may round up, never down.
    measured_usd = {'1K': 0.038559, '2K': 0.059319, '4K': 0.117384}
    estimate = param['estimated_usd']['transparent']
    assert sorted(estimate) == sorted(specs[_NB3]['parameters']['resolution']['options']) == sorted(measured_usd)
    assert all(estimate[tier] >= cost for tier, cost in measured_usd.items()), estimate
    # soon's USD-to-credit rate moved between the runs (6.9 -> 4.5), so no credit figure is stored.
    assert 'estimated_credits' not in param
    assert 'background' not in specs['gemini-nano-banana-3']['parameters']


def _alpha_marks(record):
    return {key: record[key] for key in ('has_alpha', 'transparent_missing') if key in record}


# Each full run costs ~0.8 s, so alpha bookkeeping rides on the wire runs instead of separate cases.
@pytest.mark.parametrize(('background', 'output', 'marks'), [
    pytest.param('', _png_590('red'), {}, id='unset-rgb'),
    pytest.param('default', _rgba_png(), {'has_alpha': True}, id='default-rgba'),
])
def test_703_opaque_requests_keep_the_680_wire_and_record_only_real_alpha(nb3_680, background, output, marks):
    h = nb3_680
    h.output = output
    _run_nb3_bg(h, background=background)

    post, = h.posts
    assert post.content == httpx.Request('POST', _SUBMIT, json=[_expected_body(h)]).content
    assert [_alpha_marks(record) for record in _result(h)] == [marks, marks]


@pytest.mark.parametrize(('output_format', 'wire_format'), [('', 'PNG'), ('webp', 'WEBP')])
def test_703_transparent_sends_settings_and_preview_keeps_alpha(nb3_680, output_format, wire_format):
    h = nb3_680
    h.output = _rgba_png()
    _run_nb3_bg(h, output_format=output_format)

    assert _body(h) == _expected_body(h, wire_format, settings=_TRANSPARENT)
    assert list(_body(h))[-1] == 'settings'
    output_entry, image = _result(h)
    assert [_alpha_marks(output_entry), _alpha_marks(image)] == [{'has_alpha': True}] * 2
    response = h.client.get(f"/api/project-library/{h.pid}/media/{output_entry['asset_id']}/preview?w=64")
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as preview:
        assert preview.format == 'WEBP' and preview.mode == 'RGBA'
        assert preview.getchannel('A').getextrema()[0] < 255


def test_703_missing_alpha_is_saved_untouched_with_a_hint(nb3_680):
    h = nb3_680
    # An alpha band that is fully opaque: a mode-only check would wrongly call this transparent.
    h.output = _rgba_png(alpha=255)
    task = _run_nb3_bg(h)

    assert task['status'] == 'succeeded'
    assert [_alpha_marks(record) for record in _result(h)] == [{'transparent_missing': True}] * 2


@pytest.mark.parametrize(('content', 'expected'), [
    pytest.param(_png_590('red'), False, id='rgb'),
    pytest.param(_rgba_png(alpha=255), False, id='opaque-rgba'),
    pytest.param(_rgba_png(), True, id='rgba'),
    pytest.param(_rgba_png(mode='LA'), True, id='la'),
    pytest.param(_palette_png(), True, id='palette'),
    pytest.param(b'not an image', False, id='broken'),
])
def test_703_alpha_is_judged_by_pixels(content, expected):
    assert core.generated_image_has_alpha(io.BytesIO(content)) is expected


def test_703_inline_and_recovered_results_carry_the_same_marks(nb3_680):
    h = nb3_680

    def archive(content, index):
        image = {'type': 'b64', 'value': base64.b64encode(content).decode()}
        return asyncio.run(generation.archive_project_generated_image(h.pid, image, index))

    assert _alpha_marks(archive(_rgba_png(), 0)) == {'has_alpha': True}
    assert _alpha_marks(archive(_png_590('red'), 1)) == {}
    flag = api_project_library._flag_missing_transparency
    durable = {'prompt': _PROMPT, 'output_format': '', 'background': 'transparent'}
    assert _alpha_marks(flag({'asset_id': 'a'}, durable)) == {'transparent_missing': True}
    assert _alpha_marks(flag({'asset_id': 'a', 'has_alpha': True}, durable)) == {'has_alpha': True}
    assert _alpha_marks(flag({'asset_id': 'a'}, {**durable, 'background': 'default'})) == {}


@pytest.mark.parametrize('output_format', ['jpeg', 'jpg', 'JPEG'])
def test_703_transparent_jpeg_is_refused_before_any_task_or_wire(nb3_680, output_format):
    h = nb3_680
    response = _submit_nb3_bg(h, output_format=output_format)

    assert response.status_code == 400, response.text
    detail = response.json()['detail']
    assert detail['incompatible_parameters'] == ['background', 'output_format']
    assert 'PNG' in detail['message'] and 'WebP' in detail['message']
    assert h.calls == [] and h.posts == []
    with h.reopen() as reader:
        assert not [record for record in reader.canvas(h.pid)['history'] if record.get('type') == 'online-image']


@pytest.mark.parametrize(('changes', 'named'), [
    pytest.param({'background': 'blue'}, ['background'], id='unknown-value'),
    pytest.param({'model': 'gemini-nano-banana-3'}, ['background'], id='other-model'),
])
def test_703_transparent_never_leaves_the_runware_route(nb3_680, changes, named):
    h = nb3_680
    if 'model' in changes:
        h.provider['image_models'].append(changes['model'])
    response = _submit_nb3_bg(h, **changes)

    assert response.status_code == 400, response.text
    assert response.json()['detail']['incompatible_parameters'] == named
    assert h.calls == [] and h.posts == []


def test_703_worker_wire_fields_refuse_the_same_conflict():
    from app.services.soon_runware import runware_nb3_wire_fields
    opaque = runware_nb3_wire_fields('1024x1024', {'output_format': 'jpeg', 'background': 'default'})
    assert 'background' not in opaque
    assert runware_nb3_wire_fields('1024x1024', {'output_format': 'webp', **_TRANSPARENT})['background'] == 'transparent'
    with pytest.raises(HTTPException) as caught:
        runware_nb3_wire_fields('1024x1024', {'output_format': 'jpg', **_TRANSPARENT})
    assert caught.value.status_code == 400


@pytest.mark.parametrize('mode', ['RGBA', 'LA', 'P'])
def test_703_preview_webp_keeps_alpha(tmp_path, mode):
    source = tmp_path / 'media' / 'cut.png'
    source.parent.mkdir()
    source.write_bytes(_palette_png() if mode == 'P' else _rgba_png(mode=mode))

    path = media.build_project_media_preview('p', 'cut', 64, store_call=lambda *_args: {'path': str(source)})
    with Image.open(path) as preview:
        assert preview.format == 'WEBP' and preview.mode == 'RGBA'
        assert preview.getchannel('A').getextrema()[0] < 255


def test_703_transparent_output_never_flattens_to_jpg(tmp_path, monkeypatch):
    sources = {'/output/cut.png': tmp_path / 'cut.png', '/output/flat.png': tmp_path / 'flat.png'}
    sources['/output/cut.png'].write_bytes(_rgba_png())
    sources['/output/flat.png'].write_bytes(_png_590('red'))
    monkeypatch.setattr(main, 'output_file_from_url', lambda url: str(sources[url]))
    monkeypatch.setattr(main, 'OUTPUT_DIR', str(tmp_path))
    monkeypatch.setattr(main, 'ASSETS_DIR', str(tmp_path / 'assets'))

    assert media.convert_output_to_jpg('/output/cut.png') == '/output/cut.png'
    assert not (tmp_path / 'cut.jpg').exists()
    assert media.convert_output_to_jpg('/output/flat.png') == '/output/flat.jpg'


def test_703_agent_cannot_reach_transparent_background(nb3_680):
    for key in ('background', 'imageBackground'):
        with pytest.raises(HTTPException) as caught:
            agent_image_settings.validate_patch({key: 'transparent'})
        assert caught.value.status_code == 400
    assert not {'background', 'imageBackground'} & agent_image_settings.RUN_SETTINGS_PROPERTIES.keys()

    h = nb3_680
    h.output = _rgba_png()
    _set_agent_nb3(h, imageBackground='transparent', outputFormat='png')
    # ADR 0006: a node saved as transparent must not be charged for an opaque image behind the user's back.
    with pytest.raises(HTTPException) as caught:
        asyncio.run(api_agent_tools.prepare_generation(h.pid, 'result'))
    assert caught.value.status_code == 400
    reported = json.dumps(caught.value.detail, ensure_ascii=False)
    assert 'imageBackground' in reported and 'Agent 暂不支持透明背景' in reported and '画布' in reported, reported
    # Batch preflight blockers carry only the code (existing contract); the node is still blocked before any request.
    status, preflight = rest(h, 'preflight', {'node_ids': ['result']})
    assert status == 200 and preflight['items'] == [], preflight
    assert preflight['blockers'] == [{'node_id': 'result', 'code': 'INVALID_ARGUMENT'}]
    assert h.posts == [] and h.calls == []

    providers = main.load_api_providers()
    saved = {'provider_id': _PROVIDER, 'model': _NB3, 'imageBackground': 'transparent'}
    refused = agent_image_settings.saved_transparent_background
    assert refused({'runSettings': saved}, {}, providers)
    assert refused({'runSettings': {'provider_id': _PROVIDER, 'model': _NB3}}, {'settings': {'imageBackground': 'transparent'}},
                   providers)
    # The canvas hides the control off Runware NB3 and never sends a stale choice, so neither does the Agent refuse it.
    assert not refused({'runSettings': {**saved, 'model': 'gemini-nano-banana-3'}}, {}, providers)
    assert not refused({'runSettings': {**saved, 'imageBackground': 'default'}}, {}, providers)


def test_703_agent_duplicate_keeps_the_saved_background():
    copied = agent_canvas_duplicate._duplicate_safe_settings(
        {'model': _NB3, 'outputFormat': 'webp', 'imageBackground': 'transparent'})
    assert copied == {'model': _NB3, 'outputFormat': 'webp', 'imageBackground': 'transparent'}


def test_703_old_durable_requests_keep_their_idempotency_signature():
    current = ProjectImageGenerationRequest(prompt=_PROMPT, result_node_id='result', base_revision=1)
    durable = current.model_dump()
    durable.pop('background', None)
    signature = api_project_library.project_image_idempotency_signature
    assert signature(durable) == signature(current)
    assert signature(durable) == signature(current.model_copy(update={'background': 'default'}))
    assert signature(durable) != signature(current.model_copy(update=_TRANSPARENT))
