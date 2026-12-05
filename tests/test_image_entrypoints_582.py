"""Known-family bounds must survive every application's router or capability entry point."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import main
from app import core
from app.routers.api_project_library import project_image_request
from app.services import agent_generation_retry, agent_image_spec_validation, agent_model_catalog
from app.services.canvas_image_selection import route_canvas_image
from firefly_generation import ImageGenerationRequest, ModelRoutingError


_MODEL_582 = 'seedream-v5.5'


def _seedream_provider_582():
    return {
        'id': 'soon', 'name': 'Offline fixture', 'protocol': 'openai',
        'base_url': 'https://fixture.invalid/v1', 'enabled': True,
        'image_models': [_MODEL_582],
        'image_model_capabilities': {_MODEL_582: {
            'arbitrary_size': True, 'arbitrary_resolution': True, 'resolutions': ['1k', '2k', '4k'],
        }},
    }


def _seedream_payload_582(tier):
    return core.ProjectImageGenerationRequest(prompt='offline', result_node_id='node', base_revision=0,
                                              size='2048x2048', aspect_ratio='1:1', resolution=tier,
                                              provider_id='soon', model=_MODEL_582, routing_mode='manual')


def test_model_bounds_582_provider_normalization_and_minimax_preset():
    normalized = core.normalize_provider(_seedream_provider_582())
    cap = normalized['image_model_capabilities'][_MODEL_582]
    assert cap['resolutions'] == ['1k', '1.5k', '2k'] and not cap['arbitrary_resolution']
    native = core.minimax_default_provider()
    for cap in native['image_model_capabilities'].values():
        assert cap['max_ratio'] == 3 and cap['resolutions'] == ['1k', '2k', '4k']
        assert cap['max_reference_images'] == 16 and not cap['arbitrary_size']


@pytest.mark.parametrize('entrypoint', ['main', 'canvas', 'agent-retry'])
def test_model_bounds_582_reject_seedream_4k_in_application_routes(entrypoint, monkeypatch):
    providers = [_seedream_provider_582()]
    payload = _seedream_payload_582('4k')
    if entrypoint == 'agent-retry':
        monkeypatch.setattr(agent_generation_retry, '_api', lambda: SimpleNamespace(_app_main=main))
        route = lambda: agent_generation_retry.model_plan(SimpleNamespace(payload=payload), providers,
                                                          _MODEL_582, provider_id='soon')
    elif entrypoint == 'canvas':
        route = lambda: route_canvas_image(project_image_request(payload), payload, providers, main.route_image_generation)
        allowed = _seedream_payload_582('2k')
        assert route_canvas_image(project_image_request(allowed), allowed, providers, main.route_image_generation).model == _MODEL_582
    else:
        route = lambda: main.route_image_generation(project_image_request(payload), providers, provider_id='soon', model=_MODEL_582)
    with pytest.raises(ModelRoutingError) as error:
        route()
    assert error.value.incompatible_parameters == ['resolution']


def test_model_bounds_582_local_edit_stops_before_dispatch(monkeypatch):
    monkeypatch.setattr(main, 'load_api_providers', lambda: [_seedream_provider_582()])

    async def never_dispatch(_request):
        pytest.fail('unsupported 4K reached the adapter')

    monkeypatch.setattr(main, 'project_agent_default_image_adapter', never_dispatch)
    with pytest.raises(ModelRoutingError) as error:
        asyncio.run(main.project_local_edit_online_adapter({
            'project_id': 'synthetic', 'input_asset_id': 'reference', 'prompt': 'offline', 'resolution': '4k',
            'provider_id': 'soon', 'model': _MODEL_582,
        }))
    assert error.value.incompatible_parameters == ['resolution']


def test_model_bounds_582_catalog_membership_and_capability_listing(monkeypatch):
    provider = _seedream_provider_582()
    runtime = SimpleNamespace(load_api_providers=lambda *, read_only: [provider] if read_only else pytest.fail('expected read-only'),
                              provider_env_key_value=lambda _: 'offline-credential')
    monkeypatch.setattr(core, '_app_main', lambda: runtime)
    monkeypatch.setattr(agent_model_catalog, '_agent_model_catalog_dispatch', lambda *_: True)
    [(_, model, caps)] = list(agent_model_catalog._agent_model_catalog_eligible_pairs())
    assert model == _MODEL_582 and '2k' in caps['resolutions'] and '4k' not in caps['resolutions']
    assert not caps['arbitrary_size'] and not caps['arbitrary_resolution']
    assert agent_model_catalog._agent_model_catalog_route_candidate(provider, model, {})

    # Membership normally routes a neutral request. Feed it a tier to verify this path uses the same catalog.
    monkeypatch.setattr(agent_model_catalog, 'ImageGenerationRequest',
                        lambda **kwargs: replace(ImageGenerationRequest(**kwargs), resolution='4k'))
    assert not agent_model_catalog._agent_model_catalog_route_candidate(provider, model, {})


def test_model_bounds_582_agent_spec_write_rejects_seedream_4k():
    node = {'type': 'smart-image', 'runSettings': {
        'provider_id': 'soon', 'model': _MODEL_582, 'routingMode': 'manual', 'aspect_ratio': '1:1',
    }}
    with pytest.raises(HTTPException) as error:
        agent_image_spec_validation.validate_spec_patch(node, {}, [_seedream_provider_582()], {'resolution': '4k'})
    assert error.value.status_code == 400
    assert error.value.detail['details']['field'] == 'runSettings.resolution'
    assert '4k' not in error.value.detail['details']['options']
