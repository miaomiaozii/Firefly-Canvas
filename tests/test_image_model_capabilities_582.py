"""#582: one offline capability contract for the provider picker and image preflight."""

import json
from fractions import Fraction
from types import SimpleNamespace

import pytest

from app.core import normalize_image_model_capabilities, route_image_generation
from firefly_generation import ImageGenerationRequest, ModelRoutingError
from tests.test_agent_batch_400 import confirm, fx  # noqa: F401
from tests.test_agent_generation_failures_401 import operation_results  # noqa: F401
from tests.test_agent_image_spec_transport_571 import pending, seed_image_spec_canvas, task, update


_H3_582 = (
    'MiniMax-h3-image', 'MiniMax-H3-Image', 'MiniMax-H3-Image-Highspeed',
    'minimax/MiniMax-H3-Image-Highspeed-2k',
)
_SEEDREAM_582 = 'seedream-v5.5'
_SEEDREAM_ALIASES_582 = (_SEEDREAM_582, 'bytedance/Seedream-v5.5')
_GEMINI_582 = 'gemini-nano-banana-2.1'
_GPT_582 = 'gpt-image-2'
_STALE_CAPS_582 = {
    'arbitrary_size': True,
    'arbitrary_aspect_ratio': True,
    'arbitrary_resolution': True,
    'max_reference_images': 20,
}
_H3_LIMITS_582 = {'min_pixels': 655_360, 'max_pixels': 20_000_000, 'max_ratio': 3}
_SEEDREAM_LIMITS_582 = {'min_pixels': 921_600, 'max_pixels': 8_294_400, 'max_ratio': 16}


@pytest.fixture
def soon_provider_582():
    models = [*_H3_582, *_SEEDREAM_ALIASES_582, _GEMINI_582, _GPT_582]
    return {
        'id': 'soon-fixture-582',
        'name': 'Soon fixture',
        'base_url': 'https://api.soonstudio.ai/v1',
        'protocol': 'openai',
        'image_request_mode': 'openai',
        'enabled': True,
        'image_models': models,
        'image_model_capabilities': {
            **{model: dict(_STALE_CAPS_582) for model in (*_H3_582, *_SEEDREAM_ALIASES_582)},
            _GEMINI_582: {
                'aspect_ratios': ['1:1'], 'resolutions': ['1k'],
                'sizes': ['1024x1024'], 'max_reference_images': 20,
            },
        },
    }


def _normalize_582(provider):
    return normalize_image_model_capabilities(
        provider['image_model_capabilities'], provider['image_models'], provider,
    )


def _preflight_582(provider, model, *, ratio='1:1', tier='2k', dimensions=(2048, 2048), refs=0):
    width, height = dimensions
    request = ImageGenerationRequest(
        prompt='offline capability check', size=f'{width}x{height}', width=width, height=height,
        aspect_ratio=ratio, resolution=tier, reference_asset_ids=tuple(f'ref-{i}' for i in range(refs)),
    )
    return route_image_generation(request, [provider], provider_id=provider['id'], model=model)


@pytest.mark.parametrize('model', _H3_582)
def test_582_h3_aliases_publish_bounded_capabilities(soon_provider_582, model):
    caps = _normalize_582(soon_provider_582)[model]
    assert caps.get('max_reference_images') == 16
    assert not any(caps.get(flag) for flag in _STALE_CAPS_582 if flag.startswith('arbitrary_'))
    ratios = caps.get('aspect_ratios', [])
    assert {'1:1', '16:9'} <= set(ratios)
    assert all(Fraction(1, 3) <= Fraction(ratio.replace(':', '/')) <= 3 for ratio in ratios)
    assert set(caps.get('resolutions', [])) == {'1k', '2k', '4k'}
    assert {key: caps.get(key) for key in _H3_LIMITS_582} == _H3_LIMITS_582


@pytest.mark.parametrize('model', _SEEDREAM_ALIASES_582)
def test_582_seedream_publishes_bounded_capabilities(soon_provider_582, model):
    caps = _normalize_582(soon_provider_582)[model]
    assert caps.get('max_reference_images') == 10
    assert not any(caps.get(flag) for flag in _STALE_CAPS_582 if flag.startswith('arbitrary_'))
    assert '1:1' in caps.get('aspect_ratios', [])
    assert set(caps.get('resolutions', [])) == {'1k', '1.5k', '2k'}
    assert {key: caps.get(key) for key in _SEEDREAM_LIMITS_582} == _SEEDREAM_LIMITS_582


@pytest.mark.parametrize(('model', 'limits', 'refs'), [
    pytest.param(_H3_582[1], _H3_LIMITS_582, 16, id='h3'),
    pytest.param(_H3_582[2], _H3_LIMITS_582, 16, id='h3-highspeed'),
    pytest.param(_SEEDREAM_582, _SEEDREAM_LIMITS_582, 10, id='seedream'),
])
def test_582_catalog_has_structured_image_limits(model, limits, refs):
    from app.services.model_specs import load_specs

    expected = {**limits, 'max_reference_images': refs}
    image_models = load_specs()['image_models']
    assert model in image_models
    configured = image_models[model]['limits']
    assert {key: configured.get(key) for key in expected} == expected


@pytest.mark.parametrize('model', ['comfyui-h3-image', 'minimax-h3-imagery', 'bytedance/seedream-v5.50'])
def test_582_unrecognized_lookalikes_remain_permissive(soon_provider_582, model):
    provider = {**soon_provider_582, 'image_models': [model], 'image_model_capabilities': {}}
    route = _preflight_582(provider, model, ratio='1:4', tier='3k', dimensions=(512, 2048), refs=20)
    assert route.model == model
    assert route.request['aspect_ratio'] == '1:4'
    assert route.request['resolution'] == '3k'
    assert route.request['reference_count'] == 20


@pytest.mark.parametrize(('model', 'options', 'parameter'), [
    pytest.param(_H3_582[0], {'ratio': '1:4', 'dimensions': (512, 2048)}, 'aspect_ratio', id='h3-1-to-4'),
    pytest.param(_SEEDREAM_582, {'tier': '4k', 'dimensions': (4096, 4096)}, 'resolution', id='seedream-square-4k'),
])
def test_582_preflight_rejects_unsupported_ratio_or_tier(soon_provider_582, model, options, parameter):
    with pytest.raises(ModelRoutingError) as caught:
        _preflight_582(soon_provider_582, model, **options)
    assert parameter in caught.value.incompatible_parameters


@pytest.mark.parametrize('dimensions', [
    pytest.param((512, 2048), id='explicit-1-to-4'),
    pytest.param((1024, 608), id='below-minimum-area'),
    pytest.param((5120, 4096), id='above-maximum-area'),
])
def test_582_h3_explicit_dimensions_reject_invalid_geometry(soon_provider_582, dimensions):
    with pytest.raises(ModelRoutingError) as caught:
        _preflight_582(soon_provider_582, _H3_582[1], ratio=None, tier=None, dimensions=dimensions)
    assert 'size' in caught.value.incompatible_parameters


@pytest.mark.parametrize(('model', 'dimensions'), [
    pytest.param(_H3_582[1], (1024, 640), id='h3-minimum-area'),
    pytest.param(_H3_582[1], (5000, 4000), id='h3-maximum-area'),
    pytest.param(_SEEDREAM_582, (3840, 2160), id='seedream-explicit-3840x2160'),
])
def test_582_preflight_preserves_valid_explicit_dimensions(soon_provider_582, model, dimensions):
    route = _preflight_582(soon_provider_582, model, ratio=None, tier=None, dimensions=dimensions)
    assert route.model == model
    assert (route.request['width'], route.request['height']) == dimensions
    assert route.request['size'] == '{}x{}'.format(*dimensions)


@pytest.mark.parametrize(('model', 'limit'), [
    pytest.param(_H3_582[0], 16, id='h3'),
    pytest.param(_SEEDREAM_582, 10, id='seedream'),
])
def test_582_preflight_enforces_reference_boundary(soon_provider_582, model, limit):
    accepted = _preflight_582(soon_provider_582, model, refs=limit)
    assert accepted.model == model
    assert accepted.request['reference_count'] == limit
    with pytest.raises(ModelRoutingError) as caught:
        _preflight_582(soon_provider_582, model, refs=limit + 1)
    assert caught.value.incompatible_parameters == ['reference_count']


@pytest.mark.parametrize('model', [_H3_582[0], _SEEDREAM_582])
def test_582_narrower_provider_caps_remain_in_force(soon_provider_582, model):
    declared = {
        'sizes': ['2048x2048'], 'aspect_ratios': ['1:1'],
        'resolutions': ['2k'], 'max_reference_images': 3,
        'min_pixels': 1_000_000, 'max_pixels': 5_000_000, 'max_ratio': 2,
    }
    soon_provider_582['image_model_capabilities'][model] = declared
    caps = _normalize_582(soon_provider_582)[model]
    assert {key: caps.get(key) for key in declared} == declared
    assert _preflight_582(soon_provider_582, model, refs=3).model == model
    with pytest.raises(ModelRoutingError) as caught:
        _preflight_582(soon_provider_582, model, refs=4)
    assert caught.value.incompatible_parameters == ['reference_count']


def test_582_unrelated_gemini_and_gpt_profiles_are_unchanged(soon_provider_582):
    caps = _normalize_582(soon_provider_582)
    gemini, gpt = caps[_GEMINI_582], caps[_GPT_582]
    assert set(gemini['resolutions']) == {'1k', '2k', '4k'}
    assert '1:4' in gemini['aspect_ratios']
    assert gemini['max_reference_images'] == 20
    assert set(gpt['resolutions']) == {'auto', '1k', '2k', '4k'}
    assert '1:4' not in gpt['aspect_ratios']
    assert gpt['arbitrary_size'] is True
    assert gpt['max_reference_images'] == 20


def test_582_normalization_is_idempotent(soon_provider_582):
    effective = _normalize_582(soon_provider_582)
    reloaded = {**soon_provider_582, 'image_model_capabilities': effective}
    assert _normalize_582(reloaded) == effective


def test_582_provider_list_publishes_effective_caps(soon_provider_582, tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import api_providers
    from app.services import _base, providers

    provider_file = tmp_path / 'providers.json'
    provider_file.write_text(json.dumps([soon_provider_582]), encoding='utf-8')
    binding = SimpleNamespace(
        API_PROVIDERS_FILE=provider_file,
        load_api_providers=providers.load_api_providers,
        provider_env_key_value=lambda _provider_id: '',
    )

    def reject_upstream(*args, **kwargs):
        pytest.fail('provider listing must not contact upstream')

    monkeypatch.setattr(_base, '_main_bound_module', binding)
    monkeypatch.setattr(api_providers, '_app_main', binding)
    monkeypatch.setattr(api_providers, 'public_api_providers', providers.public_api_providers)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', reject_upstream)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', reject_upstream)

    app = FastAPI()
    app.include_router(api_providers.router)
    with TestClient(app) as client:
        response = client.get('/api/providers')
    assert response.status_code == 200
    row = next(item for item in response.json()['providers'] if item['id'] == soon_provider_582['id'])
    assert row['has_key'] is False
    assert row['image_models'] == soon_provider_582['image_models']
    caps = row['image_model_capabilities']
    assert caps == _normalize_582(soon_provider_582)
    expected_refs = {**dict.fromkeys(_H3_582, 16), **dict.fromkeys(_SEEDREAM_ALIASES_582, 10)}
    assert {model: caps[model].get('max_reference_images') for model in expected_refs} == expected_refs

_H3_FAL_683 = 'MiniMax-H3-Image'
_H3_MEDIA_683 = 'MiniMax-h3-image:media'


@pytest.fixture
def soon_provider_683(soon_provider_582):
    return {**soon_provider_582, 'image_models': [_H3_FAL_683, _H3_582[2]],
            'model_names': {_H3_FAL_683: '用户设置的名称', _H3_582[2]: '高速'}}


@pytest.fixture
def config_client_683(tmp_path, monkeypatch, soon_provider_683):
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app import core
    from app.routers import api_config, api_providers
    from app.services import _base, providers

    provider_file = tmp_path / 'providers.json'
    provider_file.write_text(json.dumps([soon_provider_683]), encoding='utf-8')
    binding = SimpleNamespace(API_PROVIDERS_FILE=provider_file, AI_BASE_URL='https://example.invalid',
                              load_api_providers=providers.load_api_providers,
                              merge_default_api_providers=core.merge_default_api_providers,
                              provider_env_key_value=lambda _provider: '')

    def reject_upstream(*args, **kwargs):
        pytest.fail('provider catalog and settings must not contact upstream')

    monkeypatch.setattr(_base, '_main_bound_module', binding)
    monkeypatch.setattr(api_config, '_app_main', binding)
    monkeypatch.setattr(api_config, 'CHAT_MODELS', [])
    monkeypatch.setattr(api_config, 'IMAGE_MODELS', [])
    monkeypatch.setattr(api_config, 'VIDEO_MODELS', [])
    monkeypatch.setattr(api_config, 'modelscope_api_key', lambda: '')
    monkeypatch.setattr(api_config, 'public_api_providers', providers.public_api_providers)
    monkeypatch.setattr(api_providers, '_app_main', binding)
    monkeypatch.setattr(api_providers, 'public_api_providers', providers.public_api_providers)
    monkeypatch.setattr(api_providers, '_provider_env_credentials_present', lambda _keys: set())
    monkeypatch.setattr(api_providers, 'allowed_request_hosts', lambda: {'localhost'})
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', reject_upstream)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', reject_upstream)

    app = FastAPI()
    app.include_router(api_config.router)
    app.include_router(api_providers.router)
    with TestClient(app, base_url='http://localhost') as client:
        yield client, provider_file


def test_683_config_projects_channels_without_changing_provider_settings(config_client_683, soon_provider_683):
    client, provider_file = config_client_683
    before = provider_file.read_bytes()
    config = client.get('/api/config').json()['api_providers'][0]
    assert config['image_models'] == [_H3_FAL_683, _H3_MEDIA_683, _H3_582[2]]
    labels = config['model_names']
    assert 'fal 渠道' in labels[_H3_FAL_683]
    assert 'media 渠道' in labels[_H3_MEDIA_683]
    assert labels[_H3_582[2]] == '高速'
    caps = config['image_model_capabilities']
    assert caps[_H3_FAL_683] == caps[_H3_MEDIA_683]
    assert caps[_H3_MEDIA_683]['max_reference_images'] == 16
    assert {key: caps[_H3_MEDIA_683][key] for key in _H3_LIMITS_582} == _H3_LIMITS_582
    assert provider_file.read_bytes() == before

    settings = client.get('/api/providers').json()
    row = settings['providers'][0]
    assert row['image_models'] == soon_provider_683['image_models']
    assert row['model_names'] == soon_provider_683['model_names']
    assert _H3_MEDIA_683 not in row['image_model_capabilities']
    saved = client.put('/api/providers', headers={'Origin': 'http://localhost'}, json=settings)
    assert saved.status_code == 200, saved.text
    durable_row = json.loads(provider_file.read_bytes())[0]
    assert durable_row['image_models'] == row['image_models']
    assert durable_row['model_names'] == row['model_names']
    assert durable_row['image_model_capabilities'] == row['image_model_capabilities']
    assert _H3_MEDIA_683 not in provider_file.read_text(encoding='utf-8')


@pytest.mark.parametrize('fal', [_H3_FAL_683, _H3_582[0]])
def test_683_projection_is_idempotent_and_keeps_saved_fal_id_and_alias(soon_provider_683, fal):
    from app.core import checked_effective_image_model, effective_image_provider, h3_image_model_display_names

    provider = {**soon_provider_683, 'image_models': [fal, _H3_582[2], _H3_MEDIA_683.upper()],
                'image_model_capabilities': {fal: {'max_reference_images': 4}, _H3_MEDIA_683: {'max_reference_images': 1}},
                'model_names': {fal: 'H3 saved alias', _H3_MEDIA_683: 'Stale media label'},
                'available_models': {'image_models': [_H3_MEDIA_683, 'discoverable'], 'chat_models': ['chat']}}
    before = json.dumps(provider, sort_keys=True)
    projected = effective_image_provider(provider)
    assert projected == effective_image_provider(projected)
    assert projected['image_models'] == [fal, _H3_MEDIA_683, _H3_582[2]]
    assert projected['available_models'] == {'image_models': ['discoverable'], 'chat_models': ['chat']}
    assert projected['image_model_capabilities'][fal] == projected['image_model_capabilities'][_H3_MEDIA_683]
    assert projected['image_model_capabilities'][_H3_MEDIA_683]['max_reference_images'] == 4
    labels = h3_image_model_display_names(projected)
    assert set(labels) == {fal, _H3_MEDIA_683}
    assert checked_effective_image_model(projected, 'H3 saved alias') == fal
    assert checked_effective_image_model(projected, labels[fal]) == fal
    assert checked_effective_image_model(projected, labels[_H3_MEDIA_683]) == _H3_MEDIA_683
    assert json.dumps(provider, sort_keys=True) == before


@pytest.mark.parametrize('model', [_H3_FAL_683, _H3_MEDIA_683])
def test_683_canvas_route_preserves_channel_id_and_narrower_capabilities(soon_provider_683, model):
    from app.services.canvas_image_selection import route_canvas_image

    provider = {**soon_provider_683, 'image_models': [*soon_provider_683['image_models'], _H3_FAL_683 + '-2k'],
                'image_model_capabilities': {_H3_FAL_683: {'max_reference_images': 3}}}
    payload = SimpleNamespace(provider_id=provider['id'], model=model, routing_mode='manual')
    request = ImageGenerationRequest(prompt='offline', size='2048x2048', width=2048, height=2048,
                                     aspect_ratio='1:1', resolution='2k', reference_asset_ids=('a', 'b', 'c'))
    assert route_canvas_image(request, payload, [provider], route_image_generation).model == model
    with pytest.raises(ModelRoutingError) as caught:
        route_canvas_image(request.__class__(**{**vars(request), 'reference_asset_ids': ('a', 'b', 'c', 'd')}),
                           payload, [provider], route_image_generation)
    assert caught.value.incompatible_parameters == ['reference_count']


@pytest.mark.parametrize('override', [
    {'base_url': 'http://api.soonstudio.ai/v1'},
    {'base_url': 'https://api.soonstudio.ai/other'},
    {'base_url': 'https://api.soonstudio.ai.example.invalid/v1'},
    {'image_generation_endpoint': '/custom/generation'},
    {'image_edit_endpoint': '/custom/edit'},
    {'protocol': 'minimax'},
    {'image_request_mode': 'openai-json'},
    {'model_request_modes': {_H3_FAL_683: 'openai-json'}},
    {'model_protocols': {_H3_FAL_683: 'gemini'}},
    {'enabled': False},
    {'image_models': [_H3_582[2], 'not-MiniMax-h3-image']},
    {'image_models': [], 'available_models': {'image_models': [_H3_FAL_683, _H3_MEDIA_683]}},
])
def test_683_non_applicable_provider_cannot_route_reserved_media_model(soon_provider_683, override):
    provider = {**soon_provider_683, 'available_models': {'image_models': [_H3_MEDIA_683]}, **override}
    provider['image_models'] = [*provider['image_models'], _H3_MEDIA_683, _H3_MEDIA_683 + '-2k']
    with pytest.raises(ModelRoutingError) as caught:
        _preflight_582(provider, _H3_MEDIA_683)
    assert caught.value.code == 'image_model_not_found'


def test_683_agent_model_catalog_publishes_the_same_two_channel_choices(soon_provider_683, monkeypatch):
    from app import core
    from app.services.agent_model_catalog import list_agent_image_models

    provider = {**soon_provider_683, 'base_url': 'https://api.soonstudio.ai'}
    main = SimpleNamespace(AI_BASE_URL='https://example.invalid', provider_env_key_value=lambda _id: 'test-key-only')
    monkeypatch.setattr(core, '_app_main', lambda: main)
    rows = {row['model']: row for row in list_agent_image_models(configured=[provider])}
    fal, media = rows[_H3_FAL_683], rows[_H3_MEDIA_683]
    names = core.h3_image_model_display_names(core.effective_image_provider(provider))
    assert fal['display_name'] == names[_H3_FAL_683] == f'{_H3_FAL_683}（fal 渠道）'
    assert media['display_name'] == names[_H3_MEDIA_683] == 'MiniMax-h3-image（media 渠道）'
    assert fal['max_reference_images'] == media['max_reference_images'] == 16
    assert {key: value for key, value in fal.items() if key not in {'model', 'display_name'}} == {
        key: value for key, value in media.items() if key not in {'model', 'display_name'}}
    assert 'display_name' not in rows[_H3_582[2]]
    main.provider_env_key_value = lambda _id: ''
    assert list_agent_image_models(configured=[provider]) == []


@pytest.mark.parametrize('model', [_H3_FAL_683, _H3_MEDIA_683])
def test_683_agent_setting_preflight_and_approval_keep_channel(fx, operation_results, monkeypatch, soon_provider_683, model):
    import httpx
    import main

    def reject_upstream(*args, **kwargs):
        pytest.fail('approval test must only dispatch to the fixture generator')

    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', reject_upstream)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', reject_upstream)
    monkeypatch.setattr(main, 'provider_env_key_value', lambda _id: 'offline-test-key')
    fx.providers[:] = [soon_provider_683]
    provider_id = soon_provider_683['id']
    seed_image_spec_canvas(fx, provider=provider_id, model=_H3_FAL_683)
    saved = update(fx, {'model': model, 'resolution': '2k', 'outputFormat': 'webp'})
    assert saved.status_code == 200, saved.text
    card = pending(fx, 'trigger', node_id='b')
    row = card['params']['preflight']
    channel = 'media' if model == _H3_MEDIA_683 else 'fal'
    assert (row['provider'], row['model']) == (provider_id, model)
    assert row['display_name'].endswith(f'（{channel} 渠道）')
    assert (row['size'], row['aspect_ratio'], row['output_format']) == ('2048x2048', '1:1', 'webp')
    assert fx.calls.empty()

    confirm(fx, card)
    task(fx, operation_results.get(timeout=5))
    _, size, executed_model, executed_provider, _, kwargs = fx.calls.get_nowait()
    assert (size, executed_model, executed_provider) == (row['size'], row['model'], row['provider'])
    assert kwargs['image_parameters']['output_format'] == row['output_format']
    assert kwargs['approved_provider']['image_models'] == [_H3_FAL_683, _H3_582[2]]
    assert fx.calls.empty()


@pytest.mark.parametrize('model', [_H3_FAL_683, _H3_MEDIA_683])
def test_683_approved_preflight_uses_snapshot_without_reprojecting(model):
    from app.services.agent_image_specs import agent_image_preflight_spec

    channel = 'media' if model == _H3_MEDIA_683 else 'fal'
    approved = {'model': model, 'display_name': f'Approved H3（{channel} 渠道）', 'count': 1}
    plan = SimpleNamespace(wire_spec=approved, request=SimpleNamespace(count=3))
    assert agent_image_preflight_spec(plan) == {**approved, 'count': 3}
    assert approved['count'] == 1
