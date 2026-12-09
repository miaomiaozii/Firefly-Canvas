"""#686: resolve the submitted ratio without persisting the submitted choice."""
import io
import json
from pathlib import Path

import pytest
from PIL import Image

import main
from app.core import normalize_image_model_capabilities
from app.services.agent_image_settings import image_settings
from app.services.model_specs import get_model_spec
from tests.test_agent_batch_400 import patch_node
from tests.test_agent_generation_settings_396 import approve, rest, wait
from tests.test_soon_runware_nb3_680 import _body, _set_agent_nb3, nb3_680, soon_edits_590  # noqa: F401


_FIXTURE = json.loads((Path(__file__).with_name('fixtures') / 'enum-image-ratio-686.json').read_text(encoding='utf-8'))
_MODEL = _FIXTURE['model']
_CASES = _FIXTURE['cases']


@pytest.mark.parametrize('case', [pytest.param(case, id=f"{case['ratio']}-to-{case['expected']}") for case in _CASES])
def test_enumerated_settings_snap_in_capability_order(case):
    options = get_model_spec(_MODEL)['parameters']['aspect_ratio']['options']
    capabilities = {'aspect_ratio_mode': 'enumerated', 'aspect_ratios': case.get('aspect_ratios', options)}
    provider = {'id': 'offline', 'image_models': [_MODEL], 'image_model_capabilities': {_MODEL: capabilities}}
    settings = {'model': _MODEL, 'provider_id': 'offline', 'ratio': 'custom', 'customRatio': case['ratio']}
    wire = image_settings({'runSettings': settings}, {}, [provider], main.model_spec_for)
    assert wire['aspect_ratio'] == case['expected']
    assert settings['ratio'] == 'custom' and settings['customRatio'] == case['ratio']


@pytest.mark.parametrize('settings', [{'aspect_ratio': '10:1'}, {'ratio': '10:1'}], ids=['legacy-alias', 'literal-choice'])
def test_enumerated_nb3_admitted_arbitrary_ratio_uses_table(nb3_680, settings):
    _set_agent_nb3(nb3_680, resolution='2k', **settings)
    node = nb3_680.store.find_canvas_node(nb3_680.pid, 'result')
    if 'aspect_ratio' in settings:
        del node['runSettings']['ratio']
    wire = image_settings(node, {}, [nb3_680.provider], main.model_spec_for)
    assert (wire['aspect_ratio'], wire['size']) == ('8:1', get_model_spec(_MODEL)['size_table']['2k']['8:1'])


def _spec(data):
    return data['aspect_ratio'], data['size'], data['resolution']


def _preflight(h):
    response = rest(h.client, h.pid, 'generate/preflight', {'node_ids': ['result']})
    assert response.is_success, response.text
    assert not response.json()['blockers'], response.text
    item, = response.json()['items']
    return item


def _import_image(h, width, height):
    buf = io.BytesIO()
    Image.new('RGB', (width, height)).save(buf, 'PNG')
    return h.store.import_media(h.pid, buf.getvalue(), 'source.png', 'image/png')['asset_id']


def test_agent_source_preflight_confirmation_result_and_offline_request_match(nb3_680, monkeypatch):
    h = nb3_680
    _set_agent_nb3(h, ratio='source', customRatio='16:9', resolution='2k')
    saved = h.store.find_canvas_node(h.pid, 'result')['runSettings']
    old = _import_image(h, 100, 10)
    old_entry = {'asset_id': old, 'width': 100, 'height': 10}
    patch_node(h, 'result', images=[old_entry])
    assert _spec(_preflight(h)) == ('8:1', get_model_spec(_MODEL)['size_table']['2k']['8:1'], '2k')

    source = _CASES[0]
    width, height = map(int, source['ratio'].split(':'))
    replacement = {**old_entry, 'asset_id': _import_image(h, width, height)}
    patch_node(h, 'result', images=[replacement])
    expected = (source['expected'], '2272x1817', '2k')
    assert _spec(_preflight(h)) == expected
    assert not h.calls

    confirmations = []

    async def yes(project, actor, tool, args, _message, _timeout):
        assert (project, actor, tool) == (h.pid, 'actor', 'generate.trigger')
        confirmations.append(_spec(args['preflight']))
        return {'approved': True}

    approve(monkeypatch, yes)
    response = rest(h.client, h.pid, 'generate/trigger', {'node_id': 'result'})
    assert response.is_success, response.text
    result = response.json()
    assert confirmations == [expected]
    assert _spec(result) == expected
    h.task_id = result['task_id']
    wait(h.client, f'/api/projects/{h.pid}/generate/tasks/{h.task_id}')
    payload = _body(h)
    assert (payload['width'], payload['height']) == (2272, 1817)
    node = h.store.find_canvas_node(h.pid, 'result')
    assert node['runSettings'] == saved and node['images'] == [replacement]


def test_agent_source_defaults_to_square_without_a_source_image(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, ratio='source', customRatio='16:9', resolution='2k')
    assert _spec(_preflight(h)) == ('1:1', '2048x2048', '2k')
    assert not h.calls


def test_agent_source_does_not_use_unowned_urls(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, ratio='source', customRatio='16:9', resolution='2k')
    canvas, _ = h.store.image_reference_snapshot(h.pid)
    node = h.store.find_canvas_node(h.pid, 'result')
    node['images'] = [{'url': 'https://source.invalid/image.png', 'width': 100, 'height': 10}]
    wire = image_settings(node, canvas, [h.provider], main.model_spec_for)
    assert _spec(wire) == ('1:1', '2048x2048', '2k')
    assert not h.calls


@pytest.mark.parametrize(('model', 'mode'), [('seedream-v5.5', 'bounded'), ('fixture-any-ratio', None)])
def test_non_enumerated_source_keeps_saved_ratio_and_size(model, mode):
    provider = {'id': 'offline', 'image_models': [model], 'protocol': 'openai', 'base_url': 'https://example.invalid'}
    if mode:
        provider['image_model_capabilities'] = normalize_image_model_capabilities({}, [model], provider)
        assert provider['image_model_capabilities'][model]['aspect_ratio_mode'] == mode
    settings = {'model': model, 'provider_id': 'offline', 'ratio': 'source', 'customRatio': '3029:2488', 'resolution': '2k'}
    node = {'runSettings': settings, 'images': [{'asset_id': 'different', 'width': 100, 'height': 10}]}
    wire = image_settings(node, {}, [provider], main.model_spec_for)
    assert (wire['aspect_ratio'], wire['size'], wire['resolution']) == ('3029:2488', '2048x1680', '2k')


def test_enumerated_nb3_outpaint_keeps_specialized_geometry(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, ratio='source', customRatio='16:9', resolution='2k')
    node = h.store.find_canvas_node(h.pid, 'result')
    node['outpaintSize'] = {'width': 3029, 'height': 2488}
    wire = image_settings(node, {}, [h.provider], main.model_spec_for)
    assert (wire['aspect_ratio'], wire['size'], wire['resolution']) == ('3029:2488', '', '2k')
