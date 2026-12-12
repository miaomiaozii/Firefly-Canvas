"""Validate model_specs.json consistency with actual code behavior.

Checks:
1. All models in model_specs.json have valid structure
2. Vision detection matches between JSON and code
3. Aspect ratios in JSON are complete for nano-banana-2

Usage:
    python tools/validate_model_specs.py
"""
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SPECS_PATH = os.path.join(ROOT, 'app', 'data', 'model_specs.json')


def load_specs():
    """Load model specs from JSON file."""
    with open(SPECS_PATH, 'r', encoding='utf-8') as f:
        return json.load(f)


def _positive_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _validate_size_limits(label, spec):
    limits = spec.get('limits') or {}
    errors = []
    numeric = ('min_edge', 'max_edge', 'min_pixels', 'max_pixels', 'max_ratio', 'size_multiple')
    if limits.get('size_rule') and not any(_positive_number(limits.get(key)) for key in numeric):
        errors.append(f"{label}: size_rule requires numeric size limits")
    for key in (*numeric, 'max_reference_images'):
        if key in limits and (not _positive_number(limits[key]) or (key == 'max_ratio' and limits[key] < 1)):
            if not (key == 'max_reference_images' and type(limits[key]) is int and limits[key] == 0):
                errors.append(f"{label}.limits.{key}: invalid numeric limit")
    if spec.get('bounded_image_family'):
        for key in ('min_pixels', 'max_pixels', 'max_ratio', 'max_reference_images'):
            if key not in limits:
                errors.append(f"{label}.limits.{key}: required for a bounded image family")
    for lower, upper in (('min_pixels', 'max_pixels'), ('min_edge', 'max_edge')):
        minimum, maximum = limits.get(lower), limits.get(upper)
        if _positive_number(minimum) and _positive_number(maximum) and minimum > maximum:
            errors.append(f"{label}.limits: {lower} exceeds {upper}")
    return errors


def validate_structure(specs):
    """Validate that all model entries have valid structure."""
    errors = []
    
    required_fields = ['display_name', 'api_type', 'supports_vision']
    categories = ['chat_models', 'image_models', 'video_models']
    # 视频按模型名和服务商协议路由（app/core.py 的 doubao-seedance 前缀、is_volcengine_seedance2_model），
    # 运行时不读视频的 api_type；#236 删掉即梦 CLI 的 jimeng_video 后，三个 doubao-seedance 2.0 没有可填的真值。
    optional = {'video_models': {'api_type'}}
    
    for category in categories:
        models = specs.get(category, {})
        if not models:
            errors.append(f"WARNING: {category} is empty")
            continue
        
        for model_id, spec in models.items():
            # Check required fields
            for field in required_fields:
                if field not in spec and field not in optional.get(category, ()):
                    errors.append(f"{category}.{model_id}: missing field '{field}'")
            
            # Check parameters structure
            params = spec.get('parameters', {})
            for param_name, param_spec in params.items():
                if not isinstance(param_spec, dict):
                    errors.append(f"{category}.{model_id}.{param_name}: must be dict")
                elif 'type' not in param_spec:
                    errors.append(f"{category}.{model_id}.{param_name}: missing 'type'")
            errors.extend(_validate_size_limits(f"{category}.{model_id}", spec))
    
    return errors


def validate_vision_detection(specs):
    """Validate vision detection matches between JSON and code."""
    errors = []
    
    # Import the function
    from app.core import looks_like_vision_chat_model
    
    # Check all chat models
    for model_id, spec in specs.get('chat_models', {}).items():
        json_vision = spec.get('supports_vision', False)
        code_vision = looks_like_vision_chat_model(model_id)
        
        if json_vision != code_vision:
            errors.append(
                f"MISMATCH: {model_id} - JSON says vision={json_vision}, "
                f"code says vision={code_vision}"
            )
    
    return errors


def validate_aspect_ratios(specs):
    """Validate aspect ratios are complete for key models."""
    errors = []
    
    nano_banana_2 = specs.get('image_models', {}).get('nano-banana-2')
    if nano_banana_2:
        ratios = nano_banana_2.get('parameters', {}).get('aspect_ratio', {}).get('options', [])
        # 9:21 是 21:9 的镜像档位（544x1280），1e036027 按服务商文档补入，那次提交没有票号；
        # 依据见 docs/api-parameter-rules.md 与 tests/test_aspect_ratio_validation.py 的 Banana2DocumentedRatioTests。
        expected_ratios = ['4:3', '3:4', '16:9', '9:16', '2:3', '3:2', '1:1', '4:5', '5:4', '21:9', '1:4', '4:1', '8:1',
                           '1:8', '9:21']

        if len(ratios) != len(expected_ratios):
            errors.append(f"nano-banana-2: expected {len(expected_ratios)} aspect ratios, got {len(ratios)}")
        
        missing = [r for r in expected_ratios if r not in ratios]
        if missing:
            errors.append(f"nano-banana-2: missing aspect ratios: {missing}")
    
    # seedance video models should have 3 aspect ratios (1:1, 16:9, 9:16)
    for model_id in ['seedance-2.0-pro', 'seedance-2.0-fast', 'seedance-1.5-pro', 'seedance-1.0-pro', 'seedance-1.0-pro-fast']:
        seedance = specs.get('video_models', {}).get(model_id)
        if seedance:
            ratios = seedance.get('parameters', {}).get('aspect_ratio', {}).get('options', [])
            expected_ratios = ['1:1', '16:9', '9:16']
            if len(ratios) != 3:
                errors.append(f"{model_id}: expected 3 aspect ratios, got {len(ratios)}")
            missing = [r for r in expected_ratios if r not in ratios]
            if missing:
                errors.append(f"{model_id}: missing aspect ratios: {missing}")
    
    return errors


def main():
    """Run all validation checks."""
    print("Validating model_specs.json...")
    print("=" * 60)
    
    specs = load_specs()
    
    all_errors = []
    
    # Run validations
    print("\n[1/3] Checking structure...")
    errors = validate_structure(specs)
    if errors:
        for e in errors:
            print(f"  ERROR: {e}")
        all_errors.extend(errors)
    else:
        print("  OK: Structure valid")
    
    print("\n[2/3] Checking vision detection consistency...")
    errors = validate_vision_detection(specs)
    if errors:
        for e in errors:
            print(f"  ERROR: {e}")
        all_errors.extend(errors)
    else:
        print("  OK: Vision detection consistent")
    
    print("\n[3/3] Checking aspect ratios...")
    errors = validate_aspect_ratios(specs)
    if errors:
        for e in errors:
            print(f"  ERROR: {e}")
        all_errors.extend(errors)
    else:
        print("  OK: Aspect ratios complete")
    
    # Summary
    print("\n" + "=" * 60)
    if all_errors:
        print(f"ERROR: Found {len(all_errors)} error(s)")
        return 1
    else:
        print("OK: All validations passed")
        return 0


if __name__ == '__main__':
    sys.exit(main())
