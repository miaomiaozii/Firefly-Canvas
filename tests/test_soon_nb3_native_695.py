"""#695 soon 原生 Nano Banana 3（gemini-nano-banana-3）。

比例按用户裁定与 gemini-3.1-flash-image-preview 对齐（15 种，含 soon 文档未列的 9:21）；
1K/2K/4K 与最多 14 张参考图来自 https://soonstudio.ai/model/google/gemini-nano-banana-3 。
"""
import asyncio
import threading
from io import BytesIO

import httpx
import pytest
from PIL import Image
from fastapi import HTTPException
from fastapi.testclient import TestClient
from unittest.mock import patch

import main as APP
from app.services import generation
from app.services.model_specs import get_model_spec
from firefly_generation import (
    GEMINI_ASPECT_RATIOS,
    GEMINI_FLASH_IMAGE_ASPECT_RATIOS,
    COMMON_IMAGE_SIZES,
    ImageGenerationRequest,
    ModelRoutingError,
    _banana_aspect_ratios,
    normalize_image_model_capabilities,
    route_image_generation,
)
from firefly_projects import ProjectStore
from tests.provider_contract import ProviderContractCapture, gemini_image_response
from tests.test_agent_model_catalog_567 import model_catalog_567_config  # noqa: F401

NB3 = "gemini-nano-banana-3"
NB21 = "gemini-nano-banana-2.1"
ALL_SIZES = [size for values in COMMON_IMAGE_SIZES.values() for size in values]
# 用户在 NB3 上架当天就可能已添加：旧推断把未知模型存成「任意尺寸 + 20 张参考图」。
STALE_UNKNOWN = {
    "media_types": ["image"],
    "aspect_ratios": list(GEMINI_ASPECT_RATIOS),
    "resolutions": ["1k", "2k", "4k"],
    "sizes": list(ALL_SIZES),
    "arbitrary_size": True,
    "arbitrary_aspect_ratio": True,
    "arbitrary_resolution": True,
    "max_reference_images": 20,
}
NATIVE_RESPONSE = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": "YWJj"}}]}}]}


def soon_nb3_provider(base_url="https://api.soonstudio.ai/v1", **extra):
    models = [NB3, NB21, "nano-banana-pro"]
    return {
        "id": "provider-soon-695",
        "name": "soon",
        "enabled": True,
        "protocol": "openai",
        "base_url": base_url,
        "image_request_mode": "openai",
        "image_models": models,
        "image_model_capabilities": {NB3: dict(STALE_UNKNOWN)},
        "model_protocols": {},
        **extra,
    }


def _nb3_preflight(provider, *, ratio="1:1", tier="1k", dimensions=(1024, 1024), refs=0):
    width, height = dimensions
    request = ImageGenerationRequest(
        prompt="nb3", size=f"{width}x{height}", width=width, height=height,
        aspect_ratio=ratio, resolution=tier, reference_asset_ids=tuple(f"ref-{i}" for i in range(refs)),
    )
    return route_image_generation(request, [provider], provider_id=provider["id"], model=NB3)


def test_nb3_ratio_set_matches_flash_family_and_leaves_21_and_pro_unchanged():
    assert _banana_aspect_ratios(NB3) == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    for variant in ("-1k", "-2k", "-4k"):
        assert _banana_aspect_ratios(NB3 + variant) == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert len(GEMINI_FLASH_IMAGE_ASPECT_RATIOS) == 15 and "9:21" in GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert _banana_aspect_ratios(NB21) == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert _banana_aspect_ratios("nano-banana-2") == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert _banana_aspect_ratios("nano-banana-pro") == GEMINI_ASPECT_RATIOS
    assert _banana_aspect_ratios("gemini-3-pro-image") == GEMINI_ASPECT_RATIOS


def test_soon_nb3_capabilities_heal_stale_unknown_snapshot():
    provider = soon_nb3_provider()
    caps = normalize_image_model_capabilities(provider["image_model_capabilities"], provider["image_models"], provider)
    nb3 = caps[NB3]
    assert nb3["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert nb3["resolutions"] == ["1k", "2k", "4k", "8k"]
    assert nb3["sizes"][:len(ALL_SIZES)] == ALL_SIZES
    assert "8192x8192" in nb3["sizes"]
    assert "8192x8192" not in caps[NB21]["sizes"]
    assert nb3["max_reference_images"] == 14
    assert not any(nb3.get(flag) for flag in ("arbitrary_size", "arbitrary_aspect_ratio", "arbitrary_resolution"))
    # 2.1 / pro 维持原样。
    assert caps[NB21]["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert caps[NB21]["max_reference_images"] == 20
    assert caps["nano-banana-pro"]["aspect_ratios"] == GEMINI_ASPECT_RATIOS


def test_nb3_inferred_without_saved_capabilities_is_not_arbitrary():
    nb3 = normalize_image_model_capabilities({}, [NB3])[NB3]
    assert nb3["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert nb3["max_reference_images"] == 14
    assert not any(nb3.get(flag) for flag in ("arbitrary_size", "arbitrary_aspect_ratio", "arbitrary_resolution"))


def test_nb3_model_spec_entry():
    spec = get_model_spec(NB3)
    assert spec and spec["display_name"] == "Nano Banana 3"
    assert spec["parameters"]["aspect_ratio"]["options"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert spec["parameters"]["image_size"]["options"] == ["1K", "2K", "4K", "8K"]
    assert spec["limits"]["max_reference_images"] == 14
    assert get_model_spec("runware/google-gemini-nano-banana-3")["api_type"] == "soon_runware"


@pytest.mark.parametrize("ratio,tier,dimensions", [
    ("8:1", "4k", (3840, 480)),
    ("1:4", "2k", (512, 2048)),
    ("9:21", "1k", (544, 1280)),
    ("3:2", "4k", (3520, 2352)),
    ("1:1", "8k", (8192, 8192)),
    ("3:2", "8k", (7040, 4704)),
])
def test_nb3_canvas_preflight_accepts_flash_ratios_and_tiers(ratio, tier, dimensions):
    route = _nb3_preflight(soon_nb3_provider(), ratio=ratio, tier=tier, dimensions=dimensions)
    assert route.model == NB3


def test_nb3_701_parameter_endpoint_only_advertises_8k_on_native_route():
    provider = soon_nb3_provider(image_models=[NB3, NB21, 'runware/google-gemini-nano-banana-3'])
    proxy = soon_nb3_provider(base_url='https://contract.invalid/v1', id='openai-701')
    client = TestClient(APP.app, base_url='http://127.0.0.1', client=('127.0.0.1', 9481))
    with patch.object(APP, 'load_api_providers', return_value=[provider, proxy]):
        for configured, model, has_8k in [(provider, NB3, True), (proxy, NB3, False), (provider, NB21, False),
                                           (provider, 'runware/google-gemini-nano-banana-3', False)]:
            response = client.get('/api/image-params', params={'provider_id': configured['id'], 'model': model})
            assert response.status_code == 200
            size = next(field for field in response.json()['fields'] if field['key'] == 'size')
            assert ('8k' in [option['value'] for option in size['resolutions']]) is has_8k


@pytest.mark.parametrize('model', [NB21, 'runware/google-gemini-nano-banana-3', 'custom-701'])
def test_nb3_701_unsupported_route_rejects_8k_even_with_arbitrary_saved_capabilities(model):
    provider = soon_nb3_provider(image_models=[model], image_model_capabilities={model: dict(STALE_UNKNOWN)})
    request = ImageGenerationRequest(prompt='offline contract', size='8192x8192', width=8192, height=8192,
                                     aspect_ratio='1:1', resolution='8k')
    with pytest.raises(ModelRoutingError) as caught:
        route_image_generation(request, [provider], provider_id=provider['id'], model=model)
    assert 'resolution' in caught.value.incompatible_parameters


def test_nb3_canvas_preflight_caps_references_at_14():
    assert _nb3_preflight(soon_nb3_provider(), refs=14).model == NB3
    with pytest.raises(Exception) as caught:
        _nb3_preflight(soon_nb3_provider(), refs=15)
    assert "reference" in str(caught.value).lower() or "参考图" in str(caught.value)


@pytest.mark.parametrize("parameters,expected", [
    ({"aspect_ratio": "8:1", "resolution": "4k"}, {"aspectRatio": "8:1", "imageSize": "4K"}),
    ({"aspect_ratio": "1:1", "resolution": "1k"}, {"aspectRatio": "1:1", "imageSize": "1K"}),
    ({"aspect_ratio": "1:1", "resolution": "8k"}, {"aspectRatio": "1:1", "imageSize": "8K"}),
])
def test_nb3_posts_native_generate_content_with_image_config(parameters, expected):
    provider = soon_nb3_provider()
    capture = ProviderContractCapture(NATIVE_RESPONSE)
    with (
        patch.object(APP, "get_api_provider_exact", return_value=provider),
        patch.object(APP, "provider_env_key_value", return_value="sk-soon-test"),
        patch.object(APP.httpx, "AsyncClient", capture.async_client),
    ):
        asyncio.run(APP.generate_ai_image(
            "red apple", "1024x1024", "auto", NB3, [], provider["id"],
            preserve_model=True, image_parameters=parameters,
        ))
    request = capture.only_request()
    assert request["url"] == "https://api.soonstudio.ai/v1beta/models/gemini-nano-banana-3:generateContent"
    body = request["json"]
    assert body["generationConfig"]["imageConfig"] == expected
    assert body["generationConfig"]["responseModalities"] == ["TEXT", "IMAGE"]
    assert "model" not in body and "aspect_ratio" not in body and "image_size" not in body


def test_nb3_705_declares_native_format_options_and_jpeg_default():
    declared = get_model_spec(NB3)['parameters']['output_format']
    assert declared['options'] == ['png', 'jpeg', 'webp']
    assert declared['default'] == 'jpeg'


@pytest.mark.parametrize('output_format,tier,with_reference', [
    (None, '1k', False), ('jpeg', '1k', False),
    ('png', '1k', False), ('webp', '1k', False),
    ('png', '1k', True), ('webp', '8k', True),
])
def test_nb3_705_format_fields_on_exact_native_wire(monkeypatch, output_format, tier, with_reference):
    provider = (soon_nb3_provider(model_protocols={NB3: 'gemini'})
                if with_reference and tier == '1k' else soon_nb3_provider())
    seen = []

    def upstream(request):
        seen.append(request)
        return httpx.Response(200, json=NATIVE_RESPONSE)

    def client_for_nb3_705(*args, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    reference_url = 'https://refs.invalid/nb3-705.png'
    refs = [{'url': reference_url, 'role': 'image'}] if with_reference else []
    parameters = {'aspect_ratio': '1:1', 'resolution': tier}
    if output_format is not None:
        parameters['output_format'] = output_format
    monkeypatch.setattr(generation, '_create_image_transport_client', client_for_nb3_705)
    monkeypatch.setattr(APP, 'get_api_provider_exact', lambda _provider_id: provider)
    monkeypatch.setattr(APP, 'provider_env_key_value', lambda *_: 'fake-nb3-705')
    image, _ = asyncio.run(APP.generate_ai_image(
        'offline output format', '1K' if tier == '1k' else '8K', 'auto', NB3, refs,
        provider['id'], preserve_model=True, image_parameters=parameters,
    ))
    request, = seen
    assert request.url.path == '/v1beta/models/gemini-nano-banana-3:generateContent'
    image_config = {'aspectRatio': '1:1', 'imageSize': tier.upper()}
    expected_config = {'responseModalities': ['TEXT', 'IMAGE'], 'imageConfig': image_config}
    if output_format in {'png', 'webp'}:
        image_config['imageOutputOptions'] = {'mimeType': f'image/{output_format}'}
    if output_format == 'png':
        expected_config['responseFormat'] = {'image': {'mimeType': 'IMAGE_PNG'}}
    parts = [{'text': 'offline output format'}]
    if with_reference:
        parts.append({'fileData': {'fileUri': reference_url}})
    expected_body = {'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': expected_config}
    assert request.content == httpx.Request('POST', request.url, json=expected_body).content
    assert image['gemini_image_config'] == {'aspectRatio': '1:1', 'imageSize': tier.upper()}
    assert image['requested_format'] == (output_format or 'jpeg')


def test_nb3_701_reference_request_keeps_8k_on_native_wire_and_read_budget():
    provider = soon_nb3_provider()
    capture = ProviderContractCapture(NATIVE_RESPONSE)
    reference = {'url': 'https://refs.invalid/nb3-701.png', 'role': 'image'}
    with (patch.object(APP, 'get_api_provider_exact', return_value=provider),
          patch.object(APP, 'provider_env_key_value', return_value='sk-test-701'),
          patch.object(APP.httpx, 'AsyncClient', side_effect=capture.async_client) as transport):
        asyncio.run(APP.generate_ai_image('red apple', '8192x8192', 'auto', NB3, [reference], provider['id'],
            preserve_model=True, image_parameters={'aspect_ratio': '1:1', 'resolution': '8k'}))
    request = capture.only_request()
    assert request['url'].endswith('/v1beta/models/gemini-nano-banana-3:generateContent')
    assert request['json']['generationConfig']['imageConfig'] == {'aspectRatio': '1:1', 'imageSize': '8K'}
    assert request['json']['contents'][0]['parts'][1] == {'fileData': {'fileUri': reference['url']}}
    assert transport.call_args.kwargs['timeout'].read >= 300


@pytest.mark.parametrize('provider,model,size,parameters', [
    (soon_nb3_provider(), NB21, '8192x8192', {'resolution': '8k'}),
    (soon_nb3_provider(model_protocols={NB3: 'openai'}), NB3, '8192x8192', {'resolution': '8k'}),
    (soon_nb3_provider(), 'runware/google-gemini-nano-banana-3', '8K', None),
])
def test_nb3_701_unsupported_direct_8k_does_not_contact_upstream(provider, model, size, parameters):
    capture = ProviderContractCapture(NATIVE_RESPONSE)
    with (patch.object(APP, 'get_api_provider_exact', return_value=provider),
          patch.object(APP, 'provider_env_key_value', return_value='sk-test-701'),
          patch.object(APP.httpx, 'AsyncClient', side_effect=capture.async_client) as transport):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(APP.generate_ai_image('red apple', size, 'auto', model, [], provider['id'],
                preserve_model=True, image_parameters=parameters))
    assert caught.value.status_code == 400
    assert '8K' in str(caught.value.detail)
    assert capture.requests == []
    transport.assert_not_called()


@pytest.mark.parametrize("extra", [{}, {"model_protocols": {NB3: "gemini"}}], ids=["soon-edits", "native"])
def test_nb3_generation_rejects_more_than_14_references_before_any_request(extra):
    provider = soon_nb3_provider(**extra)
    capture = ProviderContractCapture(NATIVE_RESPONSE)
    refs = [{"role": "image", "url": f"https://refs.invalid/nb3-{i}.png"} for i in range(15)]
    with (
        patch.object(APP, "get_api_provider_exact", return_value=provider),
        patch.object(APP, "provider_env_key_value", return_value="sk-soon-test"),
        patch.object(APP.httpx, "AsyncClient", capture.async_client),
        pytest.raises(HTTPException) as caught,
    ):
        asyncio.run(APP.generate_ai_image(
            "red apple", "1024x1024", "auto", NB3, refs, provider["id"],
            preserve_model=True, image_parameters={"aspect_ratio": "1:1", "resolution": "1k"},
        ))
    assert caught.value.status_code == 400
    assert "最多接收 14 张参考图" in str(caught.value.detail)
    assert capture.requests == []


@pytest.mark.parametrize('entry', ['project', 'direct'])
def test_nb3_701_inline_validation_leaves_the_event_loop_available(tmp_path, monkeypatch, entry):
    with BytesIO() as source, Image.new('RGB', (8, 8), 'navy') as image:
        image.save(source, 'JPEG')
        content = source.getvalue()
    raw = gemini_image_response(content)
    image_data = {'type': 'b64', 'mime_type': 'image/jpeg',
                  'value': raw['candidates'][0]['content']['parts'][0]['inlineData']['data']}
    store = ProjectStore(tmp_path / 'nb3-projects', snapshot_delay=0)
    project = store.create_project('Offline inline validation')
    monkeypatch.setattr(APP, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(generation._svc, 'output_path_for', lambda filename, _category: str(tmp_path / filename))
    validate = generation.validate_generated_image

    async def archive_while_loop_runs():
        loop = asyncio.get_running_loop()
        ran = threading.Event()

        def verify(source):
            loop.call_soon_threadsafe(ran.set)
            assert ran.wait(1.0), 'the event loop could not advance while verifying the original'
            return validate(source)

        monkeypatch.setattr(generation, 'validate_generated_image', verify)
        if entry == 'direct':
            url = await generation.save_ai_image_to_output(image_data)
            assert url.endswith('.jpg') and list(tmp_path.glob('*.jpg'))[0].read_bytes() == content
        else:
            result = await generation.archive_project_generated_image(project['id'], image_data, 0)
            assert (result['natural_w'], result['natural_h']) == (8, 8)
            assert result['name'] == 'generated-1.jpg'

    try:
        asyncio.run(archive_while_loop_runs())
    finally:
        store.close()


def test_agent_catalog_lists_nb3_with_flash_ratios(model_catalog_567_config):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, _ = model_catalog_567_config
    configure([soon_nb3_provider(id="soon")], with_keys=["soon"])
    rows = {row["model"]: row for row in list_agent_image_models() if row["provider_id"] == "soon"}
    assert NB3 in rows
    assert rows[NB3]["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert rows[NB3]["resolutions"] == ["1k", "2k", "4k", "8k"]
    assert rows[NB21]["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
