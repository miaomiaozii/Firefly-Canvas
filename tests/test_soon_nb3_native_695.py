"""#695 soon 原生 Nano Banana 3（gemini-nano-banana-3）。

比例按用户裁定与 gemini-3.1-flash-image-preview 对齐（15 种，含 soon 文档未列的 9:21）；
1K/2K/4K 与最多 14 张参考图来自 https://soonstudio.ai/model/google/gemini-nano-banana-3 。
"""
import asyncio

import pytest
from fastapi import HTTPException
from unittest.mock import patch

import main as APP
from app.services.model_specs import get_model_spec
from firefly_generation import (
    GEMINI_ASPECT_RATIOS,
    GEMINI_FLASH_IMAGE_ASPECT_RATIOS,
    COMMON_IMAGE_SIZES,
    ImageGenerationRequest,
    _banana_aspect_ratios,
    normalize_image_model_capabilities,
    route_image_generation,
)
from tests.provider_contract import ProviderContractCapture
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
    assert nb3["resolutions"] == ["1k", "2k", "4k"]
    assert nb3["sizes"] == ALL_SIZES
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
    assert spec["parameters"]["image_size"]["options"] == ["1K", "2K", "4K"]
    assert spec["limits"]["max_reference_images"] == 14
    assert get_model_spec("runware/google-gemini-nano-banana-3")["api_type"] == "soon_runware"


@pytest.mark.parametrize("ratio,tier,dimensions", [
    ("8:1", "4k", (3840, 480)),
    ("1:4", "2k", (512, 2048)),
    ("9:21", "1k", (544, 1280)),
    ("3:2", "4k", (3520, 2352)),
])
def test_nb3_canvas_preflight_accepts_flash_ratios_and_tiers(ratio, tier, dimensions):
    route = _nb3_preflight(soon_nb3_provider(), ratio=ratio, tier=tier, dimensions=dimensions)
    assert route.model == NB3


def test_nb3_canvas_preflight_caps_references_at_14():
    assert _nb3_preflight(soon_nb3_provider(), refs=14).model == NB3
    with pytest.raises(Exception) as caught:
        _nb3_preflight(soon_nb3_provider(), refs=15)
    assert "reference" in str(caught.value).lower() or "参考图" in str(caught.value)


@pytest.mark.parametrize("parameters,expected", [
    ({"aspect_ratio": "8:1", "resolution": "4k"}, {"aspectRatio": "8:1", "imageSize": "4K"}),
    ({"aspect_ratio": "1:1", "resolution": "1k"}, {"aspectRatio": "1:1", "imageSize": "1K"}),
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


def test_agent_catalog_lists_nb3_with_flash_ratios(model_catalog_567_config):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, _ = model_catalog_567_config
    configure([soon_nb3_provider(id="soon")], with_keys=["soon"])
    rows = {row["model"]: row for row in list_agent_image_models() if row["provider_id"] == "soon"}
    assert NB3 in rows
    assert rows[NB3]["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    assert rows[NB3]["resolutions"] == ["1k", "2k", "4k"]
    assert rows[NB21]["aspect_ratios"] == GEMINI_FLASH_IMAGE_ASPECT_RATIOS
