"""The pure router can run before the application and consumes injected family data."""
import subprocess
import sys

import pytest


PROBE_582 = r'''
import sys
sys.path.insert(0, sys.argv[1])
from firefly_generation import ImageGenerationRequest, ModelRoutingError, normalize_image_model_capabilities, route_image_generation

assert 'app' not in sys.modules, 'importing firefly_generation imported the application'
assert 'fastapi' not in sys.modules
model = 'Router-Test/H3-FAMILY-variant'
normal = normalize_image_model_capabilities({}, [model])
assert 'app' not in sys.modules, 'normalizing capabilities imported the application'
assert normal[model]['arbitrary_aspect_ratio'] is True

profile = {
    'bounded_image_family': True,
    'limits': {'max_ratio': 3, 'min_pixels': 655360, 'max_pixels': 20000000, 'max_reference_images': 16},
    'parameters': {'aspect_ratio': {'options': ['1:1', '3:4']},
                   'resolution': {'options': ['1K', '2K', '4K']}},
}
provider = {'id': 'offline', 'image_models': [model], 'base_url': 'https://fixture.invalid/v1',
            'protocol': 'openai', 'enabled': True}
kwargs = {'bounded_image_specs': {'h3-family': profile}}
cap = normalize_image_model_capabilities({}, [model], provider, **kwargs)[model]
assert cap['spec_model'] == 'h3-family' and cap['max_ratio'] == 3

def preflight(ratio):
    request = ImageGenerationRequest(prompt='offline', size='', width=None, height=None,
                                     aspect_ratio=ratio, resolution='4k')
    return route_image_generation(request, [provider], provider_id='offline', model=model, **kwargs)

assert preflight('3:4').model == model
try:
    preflight('1:4')
except ModelRoutingError as exc:
    assert exc.incompatible_parameters == ['aspect_ratio']
else:
    raise AssertionError('injected bounded ratio was ignored')
assert 'app' not in sys.modules, 'routing imported the application'
assert 'fastapi' not in sys.modules
'''


@pytest.mark.allow_child('python', reason='Run the -I import probe for pure model routing using injected offline model data')
def test_standalone_router_accepts_injected_bounded_model_specs_582():
    from pathlib import Path

    result = subprocess.run([sys.executable, '-I', '-B', '-c', PROBE_582, str(Path.cwd())],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
