"""app.services.model_specs 的查询接口按 model_specs.json 返回结果。

#716：从 tools/ 下的手写打印脚本迁来。get_api_type、get_image_sizes、
get_model_list_by_category 和 is_vision_model 的这些断言在 tests/ 里没有别的覆盖。
"""
from app.services.model_specs import (
    get_api_type,
    get_aspect_ratios,
    get_image_sizes,
    get_model_list_by_category,
    get_model_spec,
    is_vision_model,
    load_specs,
)


def test_load_specs():
    specs = load_specs()
    assert specs
    assert {'chat_models', 'image_models', 'video_models'} <= set(specs)


def test_get_model_spec():
    spec = get_model_spec("nano-banana-2")
    assert spec is not None
    assert spec['api_type'] == 'images_generations'
    # 不在表里的 ID 按前缀退回到同族条目。
    assert get_model_spec("gpt-4") is not None
    assert get_model_spec("non-existent-model") is None


def test_is_vision_model():
    # 以 JSON 的 supports_vision 为准；表外的 ID 才按名字猜。
    assert is_vision_model("gpt-4o") is True
    assert is_vision_model("nano-banana-2") is True
    assert is_vision_model("doubao-seedance-2-0-260128") is True, "seedance2.0 统一格式 ID"
    assert is_vision_model("gpt-image-2") is True, "JSON 声明了 image 参数，支持改图"
    assert is_vision_model("non-existent-model") is False


def test_get_api_type():
    assert get_api_type("gpt-4o") == "responses"
    assert get_api_type("nano-banana-2") == "images_generations"
    assert get_api_type("veo3-fast") == "v2_generations"


def test_get_aspect_ratios():
    ratios = get_aspect_ratios("nano-banana-2")
    assert len(ratios) == 15, "完整的 Gemini 图片比例，含 21:9 的镜像 9:21"
    assert {"1:1", "4:3", "9:21"} <= set(ratios)
    assert get_aspect_ratios("veo3-fast") == []


def test_get_image_sizes():
    sizes = get_image_sizes("nano-banana-2")
    assert len(sizes) == 3
    assert {"1K", "4K"} <= set(sizes)


def test_get_model_list_by_category():
    assert "gpt-4o-mini" in get_model_list_by_category("chat_models")
    assert get_model_list_by_category("image_models")
    assert get_model_list_by_category("video_models")
