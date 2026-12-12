"""tools/validate_model_specs.py 对真实目录必须是绿的。

它原来只作为计费套件的 L1 命令跑，L2 全量不跑；c447c823 的 L1 才发现 main 上早就红了 4 条。
"""
from tools import validate_model_specs


def test_catalog_passes_every_validator_check(capsys):
    assert validate_model_specs.main() == 0, capsys.readouterr().out


def test_video_api_type_is_optional_but_image_api_type_is_still_required():
    spec = {'display_name': 'Example', 'supports_vision': False}
    errors = validate_model_specs.validate_structure(
        {'chat_models': {'c': {**spec, 'api_type': 'responses'}}, 'image_models': {'i': spec}, 'video_models': {'v': spec}})
    assert errors == ["image_models.i: missing field 'api_type'"]


def test_nano_banana_2_ratio_set_must_match_exactly():
    ratios = ['4:3', '3:4', '16:9', '9:16', '2:3', '3:2', '1:1', '4:5', '5:4', '21:9', '1:4', '4:1', '8:1', '1:8']

    def check(options):
        specs = {'image_models': {'nano-banana-2': {'parameters': {'aspect_ratio': {'options': options}}}}}
        return validate_model_specs.validate_aspect_ratios(specs)

    assert check([*ratios, '9:21']) == []
    assert check(ratios) == ['nano-banana-2: expected 15 aspect ratios, got 14', "nano-banana-2: missing aspect ratios: ['9:21']"]
