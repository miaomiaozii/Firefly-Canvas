import builtins
import hashlib
import io
import json
import os
import socket
import sys
from time import perf_counter
from types import ModuleType

import httpx
import pytest
from fastapi import HTTPException

from app import core
from app.services import _base, providers


_URL = 'https://image-catalog-567.invalid/private'
_KEY = 'sk-catalog567-never-expose-credential'
_HEADER = 'x-catalog567-never-expose-header'
_PRIVATE_OPTION = 'https://catalog567-never-expose-resolution.invalid'


def _model_catalog_567_provider(provider_id, models=(), **overrides):
    return {'id': provider_id, 'image_models': list(models), 'base_url': _URL, **overrides}


@pytest.fixture
def model_catalog_567_config(tmp_path, monkeypatch):
    config = tmp_path / 'providers.json'
    env_file = tmp_path / 'provider.env'
    calls = []

    def load_api_providers(*, read_only=False):
        calls.append(read_only)
        assert read_only is True
        return providers.load_api_providers(read_only=read_only)

    main = ModuleType('_test_model_catalog_567_main')
    main.API_PROVIDERS_FILE = config
    main.API_ENV_FILE = env_file
    main.AI_BASE_URL = ''
    main.load_api_providers = load_api_providers
    main.provider_env_key_value = providers.provider_env_key_value
    main.runninghub_wallet_key_value = providers.runninghub_wallet_key_value
    main.gemini_cli_executable = lambda: ''
    main.gpt_image_2_skill_executable = lambda: ''
    monkeypatch.setitem(sys.modules, main.__name__, main)
    monkeypatch.setenv('FIREFLY_MAIN_MODULE', main.__name__)
    monkeypatch.setattr(_base, '_main_bound_module', main)
    monkeypatch.setattr(providers, 'MODELSCOPE_API_KEY', '')

    def configure(records, *, with_keys=(), wallet=False):
        for record in records:
            monkeypatch.delenv(core.provider_key_env(record['id']), raising=False)
        monkeypatch.delenv(core.runninghub_wallet_key_env(), raising=False)
        env = {core.provider_key_env(provider_id): _KEY for provider_id in with_keys}
        if wallet:
            env[core.runninghub_wallet_key_env()] = _KEY
        env_file.write_text(''.join(f'{name}={value}\n' for name, value in env.items()), encoding='utf-8')
        config.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
        return config, env_file

    return configure, calls


def _model_catalog_567_snapshot(root):
    return {str(file.relative_to(root)): (file.stat().st_mtime_ns, hashlib.sha256(file.read_bytes()).hexdigest())
            for file in root.rglob('*') if file.is_file()}


def _model_catalog_567_forbid_io(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('model catalog must not write files, connect to upstreams, or invoke executables')

    def only_read(open_file):
        def guarded(file, mode='r', *args, **kwargs):
            if any(flag in mode for flag in 'wax+'):
                forbidden()
            return open_file(file, mode, *args, **kwargs)
        return guarded

    monkeypatch.setattr(builtins, 'open', only_read(builtins.open))
    monkeypatch.setattr(io, 'open', only_read(io.open))
    for name in ('mkdir', 'remove', 'replace', 'rename', 'unlink', 'utime'):
        monkeypatch.setattr(os, name, forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(httpx.Client, 'send', forbidden)
    monkeypatch.setattr(httpx.AsyncClient, 'send', forbidden)
    monkeypatch.setattr('subprocess.Popen', forbidden)


def test_catalog_projects_only_public_capabilities_read_only(model_catalog_567_config, monkeypatch):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, calls = model_catalog_567_config
    config, _ = configure([
        _model_catalog_567_provider('catalog-good', ['gpt-image-2', 'qwen-image-2.1-pro', 'local-custom'], name='Catalog 图像',
                  headers={_HEADER: _KEY}, api_key=_KEY, image_generation_endpoint='/hidden/catalog567',
                  available_models={'image_models': ['not-checked']}, chat_models=['chat-only'],
                  video_models=['video-only'], image_model_capabilities={
                      'gpt-image-2': {'sizes': ['*'], 'aspect_ratios': ['1:1', '16:9', _URL],
                                      'resolutions': ['1k', '2k', _PRIVATE_OPTION],
                                      'fal_request': {'params': {_HEADER: _KEY}}},
                  }),
    ], with_keys=['catalog-good'])
    before = _model_catalog_567_snapshot(config.parent)
    with monkeypatch.context() as guard:
        _model_catalog_567_forbid_io(guard)
        rows = list_agent_image_models()
    assert calls == [True]
    assert _model_catalog_567_snapshot(config.parent) == before
    assert [(row['provider_id'], row['model']) for row in rows] == [
        ('catalog-good', 'gpt-image-2'), ('catalog-good', 'qwen-image-2.1-pro'), ('catalog-good', 'local-custom'),
    ]
    assert rows[0] == {
        'provider_id': 'catalog-good', 'provider_name': 'Catalog 图像', 'model': 'gpt-image-2',
        'aspect_ratios': ['1:1', '16:9'], 'resolutions': ['1k', '2k'],
        'qualities': ['low', 'medium', 'high'], 'output_formats': [], 'max_count': None,
        'unknown_fields': {'output_formats': '默认手动生图请求没有可验证的图片格式写入值。',
                           'max_count': '未声明可验证的单次出图张数上限。'},
    }
    assert rows[1]['max_count'] == 4
    assert rows[2]['qualities'] == []
    assert rows[2]['max_count'] is None
    assert {'qualities', 'max_count'} <= rows[2]['unknown_fields'].keys()
    blob = json.dumps(rows, ensure_ascii=False)
    for private in (_URL, _KEY, _HEADER, _PRIVATE_OPTION, 'base_url', 'api_key', 'headers',
                    core.provider_key_env('catalog-good'), '/hidden/catalog567'):
        assert private not in blob


@pytest.mark.parametrize('scale', [1, 7], ids=['routes', '44-models'])
def test_model_catalog_reports_exact_writable_image_specs_571(model_catalog_567_config, monkeypatch, scale):
    from app.services.agent_image_spec_validation import validate_spec_patch
    from app.services.agent_image_settings import SPEC_UI_VALUES
    from app.services.agent_model_catalog import list_agent_image_models

    nano = 'gemini-nano-banana-2.1'
    seedream = 'doubao-seedream-4-5'
    moss = 'moss-image-sft-1.0'
    h3 = 'MiniMax-H3-Image'
    routes = [
        _model_catalog_567_provider('comfly-fixture', [seedream, nano, nano + '-2k', nano + '-4k'],
            protocol='openai', image_model_capabilities={
                m: {'sizes': ['*'], 'aspect_ratios': ['1:1'], 'resolutions': tiers}
                for m, tiers in ((seedream, ['1k', '2k', '4k']), (nano, ['1k']),
                                 (nano + '-2k', ['2k']), (nano + '-4k', ['4k']))}),
        _model_catalog_567_provider('moss', [moss], protocol='openai', image_request_mode='openai',
            image_model_capabilities={moss: {'arbitrary_size': True, 'aspect_ratios': ['1:1'],
                                             'resolutions': ['auto', '1k', '2k'], 'max_reference_images': 0}}),
        _model_catalog_567_provider('soon', [h3], protocol='openai', base_url='https://api.soonstudio.ai/v1',
                                   model_request_modes={h3: 'openai-json'}),
    ]
    extra = [_model_catalog_567_provider('separate-fixture', ['gpt-image-2', 'comfyui-h3-image'])]
    records = [{**route, 'id': f'{route["id"]}-{index}' if index else route['id']}
               for index in range(scale) for route in routes] + extra
    configure, _ = model_catalog_567_config
    config, _ = configure(records, with_keys=[route['id'] for route in records])
    before = _model_catalog_567_snapshot(config.parent)
    with monkeypatch.context() as guard:
        _model_catalog_567_forbid_io(guard)
        configured = providers.load_api_providers(read_only=True)
        start = perf_counter()
        rows = list_agent_image_models()
        elapsed = perf_counter() - start
        print(f'#571 models.list: {len(rows)} models in {elapsed:.3f}s')
        assert len(rows) == 6 * scale + 2
        by_pair = {(row['provider_id'], row['model']): row for row in rows}
        actual = {}
        for provider_id, model in by_pair:
            node = {'id': 'spec-card', 'type': 'smart-image', 'runSettings': {
                'provider_id': provider_id, 'model': model, 'routingMode': 'manual'}}
            fields = {}
            for field, values in SPEC_UI_VALUES.items():
                fields[field] = []
                for value in values:
                    try:
                        validate_spec_patch(node, {'nodes': [node]}, configured, {field: value})
                    except HTTPException as exc:
                        assert exc.status_code == 400 and exc.detail['code'] == 'INVALID_ARGUMENT'
                    else:
                        fields[field].append(value)
            actual[provider_id, model] = fields
    assert actual['comfly-fixture', seedream]['resolution'] == []
    assert actual['comfly-fixture', nano]['resolution'] == ['1k', '2k', '4k']
    assert actual['moss', moss]['resolution'] == ['1k']
    assert actual['soon', h3]['outputFormat'] == []
    assert actual['separate-fixture', 'gpt-image-2']['quality'] == ['low', 'medium', 'high']
    public = {'resolution': 'resolutions', 'quality': 'qualities', 'outputFormat': 'output_formats'}
    discrepancies = [(pair, field, by_pair[pair].get(key), values[field])
                     for pair, values in actual.items() for field, key in public.items()
                     if by_pair[pair].get(key) != values[field]]
    assert not discrepancies
    for pair, values in actual.items():
        for field, key in public.items():
            if not values[field]:
                assert by_pair[pair]['unknown_fields'][key]
    assert _model_catalog_567_snapshot(config.parent) == before


def test_catalog_excludes_routes_without_image_capability_endpoint_or_credentials(model_catalog_567_config):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, _ = model_catalog_567_config
    configure([
        _model_catalog_567_provider('good', ['usable', 'video-mode', 'no-size'], image_model_capabilities={
            'video-mode': {'media_types': ['video'], 'sizes': ['*']},
            'no-size': {'sizes': []},
        }),
        _model_catalog_567_provider('disabled', ['disabled-model'], enabled=False),
        _model_catalog_567_provider('no-credentials', ['no-key'], api_key=_KEY),
        _model_catalog_567_provider('no-base', ['no-base-model'], base_url=''),
        _model_catalog_567_provider('no-target', ['no-target-model'], base_url='https://?secret=567'),
        _model_catalog_567_provider('bad-endpoint', ['bad-endpoint-model'], image_generation_endpoint='https://?secret=567',
                  image_edit_endpoint='https://?secret=567'),
        _model_catalog_567_provider('only-chat', (), chat_models=['chat-only']),
        _model_catalog_567_provider('not-installed', ['local-cli-model'], protocol='gemini-cli'),
    ], with_keys=['good', 'disabled', 'no-base', 'no-target', 'bad-endpoint', 'only-chat'])
    assert [(row['provider_id'], row['model']) for row in list_agent_image_models()] == [('good', 'usable')]


def test_catalog_requires_an_endpoint_and_reference_shape_that_the_adapter_uses(model_catalog_567_config):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, _ = model_catalog_567_config
    configure([
        _model_catalog_567_provider('only-edits', ['usable-edit', 'no-references'], image_generation_endpoint='https://?invalid=567',
                  image_model_capabilities={'no-references': {'sizes': ['*'], 'max_reference_images': 0}}),
        _model_catalog_567_provider('json-only', ['not-usable'], image_request_mode='openai-json',
                  image_generation_endpoint='https://?invalid=567'),
        _model_catalog_567_provider('fal-edit', ['usable-queue', 'no-queue-references'], image_request_mode='fal',
                  image_model_capabilities={'no-queue-references': {'sizes': ['*'], 'max_reference_images': 0}}),
    ], with_keys=['only-edits', 'json-only', 'fal-edit'])
    assert [(row['provider_id'], row['model']) for row in list_agent_image_models()] == [
        ('only-edits', 'usable-edit'), ('fal-edit', 'usable-queue'),
    ]


def test_catalog_does_not_disclose_secrets_in_public_labels(model_catalog_567_config, monkeypatch):
    from app.services.agent_model_catalog import list_agent_image_models, validate_agent_image_model_selection

    configure, calls = model_catalog_567_config
    disabled_key_env = core.provider_key_env('disabled')
    disabled_key = 'catalog567-disabled-credential'
    config, env = configure([
        _model_catalog_567_provider('route-one', ['model-ok', _URL, disabled_key, disabled_key_env], name='Pasted: ' + _KEY),
        _model_catalog_567_provider('route-two', ['image-2'], name=_URL),
        _model_catalog_567_provider(disabled_key, ['unsafe-id']),
        _model_catalog_567_provider('disabled', ['not-enabled'], enabled=False),
    ], with_keys=['route-one', 'route-two', disabled_key])
    with env.open('a', encoding='utf-8') as handle:
        handle.write(f'{disabled_key_env}=Bearer {disabled_key}\n')
    before = _model_catalog_567_snapshot(config.parent)
    with monkeypatch.context() as guard:
        _model_catalog_567_forbid_io(guard)
        rows = list_agent_image_models()
        with pytest.raises(HTTPException) as caught:
            validate_agent_image_model_selection({'provider_id': 'route-one', 'model': disabled_key})
    assert [(row['provider_name'], row['model']) for row in rows] == [('route-one', 'model-ok'), ('route-two', 'image-2')]
    assert caught.value.status_code == 400
    assert set(caught.value.detail['details']['near_matches'][0]) == {'provider_id', 'model'}
    for secret in (_URL, _KEY, disabled_key, disabled_key_env):
        assert secret not in json.dumps([rows, caught.value.detail])
    assert calls == [True, True]
    assert _model_catalog_567_snapshot(config.parent) == before


def test_catalog_keeps_keyless_local_and_wallet_image_routes(model_catalog_567_config):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, _ = model_catalog_567_config
    records = [
        _model_catalog_567_provider('comfyui', ['comfyui-h3-image'], base_url=''),
        _model_catalog_567_provider('rh-catalog', ['catalog-standard-model'], protocol='runninghub'),
        _model_catalog_567_provider('runninghub', ['removed-platform-model']),
    ]
    configure(records, with_keys=['rh-catalog', 'runninghub'])
    assert [(row['provider_id'], row['model']) for row in list_agent_image_models()] == [
        ('comfyui', 'comfyui-h3-image'),
    ]
    configure(records, wallet=True)
    assert [(row['provider_id'], row['model']) for row in list_agent_image_models()] == [
        ('comfyui', 'comfyui-h3-image'), ('rh-catalog', 'catalog-standard-model'),
    ]


@pytest.fixture
def model_catalog_567_selection(model_catalog_567_config):
    configure, calls = model_catalog_567_config
    configure([
        _model_catalog_567_provider('route-one', ['gpt-image-2'], model_names={'gpt-image-2': 'GPT Image Two'},
                  available_models={'image_models': ['unchecked-model']}),
        _model_catalog_567_provider('route-two', ['nano-banana-2']),
        _model_catalog_567_provider('route-off', ['disabled-model'], enabled=False),
        _model_catalog_567_provider('route-unauthed', ['unauthed-model']),
    ], with_keys=['route-one', 'route-two', 'route-off'])
    return calls


@pytest.mark.parametrize('patch,saved', [
    ({'provider_id': 'route-one', 'model': 'gpt-image-2'}, None),
    ({'provider_id': ' ROUTE-ONE ', 'model': ' gpt image two '}, None),
    ({'model': 'GPT Image Two'}, None),
    ({'model': 'nano-banana-2'}, {'provider_id': ''}),
    ({'model': 'GPT Image Two'}, {'provider_id': 'route-one', 'model': 'legacy'}),
    ({'provider_id': 'route-two'}, {'model': 'nano-banana-2'}),
])
def test_accepts_actual_routes_and_aliases_without_normalizing_settings(patch, saved, model_catalog_567_selection, monkeypatch):
    from app.services.agent_model_catalog import validate_agent_image_model_selection

    old_patch = dict(patch)
    old_saved = dict(saved) if saved is not None else None
    with monkeypatch.context() as guard:
        _model_catalog_567_forbid_io(guard)
        assert validate_agent_image_model_selection(patch, saved=saved) is None
    assert patch == old_patch and saved == old_saved
    assert model_catalog_567_selection == [True]


@pytest.mark.parametrize('patch,saved,nearest', [
    ({'provider_id': 'route-one', 'model': 'gpt-image-22'}, None, ('route-one', 'gpt-image-2')),
    ({'provider_id': 'route-two', 'model': 'gpt-image-2'}, None, ('route-one', 'gpt-image-2')),
    ({'model': 'gpt-image-22'}, None, ('route-one', 'gpt-image-2')),
    ({'model': 'unchecked-model'}, None, None),
    ({'model': 'unauthed-model'}, None, None),
    ({'provider_id': 'route-off', 'model': 'disabled-model'}, None, None),
    ({'model': 'nano-banana-2'}, {'provider_id': 'route-one'}, ('route-two', 'nano-banana-2')),
    ({'provider_id': 'route-two'}, {'model': 'gpt-image-2'}, ('route-one', 'gpt-image-2')),
    ({'provider_id': 'route-two', 'model': _URL + '/' + _KEY}, None, None),
])
def test_rejects_unroutable_selection_with_only_safe_suggestions(patch, saved, nearest, model_catalog_567_selection):
    from app.services.agent_model_catalog import validate_agent_image_model_selection

    with pytest.raises(HTTPException) as caught:
        validate_agent_image_model_selection(patch, saved=saved)
    assert caught.value.status_code == 400
    detail = caught.value.detail
    assert detail['code'] == 'INVALID_ARGUMENT'
    assert 'models.list' in detail['hint']
    suggestions = [(row['provider_id'], row['model']) for row in detail['details']['near_matches']]
    assert set(suggestions) <= {('route-one', 'gpt-image-2'), ('route-two', 'nano-banana-2')}
    if nearest:
        assert suggestions[0] == nearest
    assert not any(marker in json.dumps(detail) for marker in (_URL, _KEY, 'unchecked-model', 'unauthed-model'))


@pytest.mark.parametrize('patch', [{}, {'aspect_ratio': '1:1', 'count': 2}, {'routingMode': 'manual'},
                                   {'model': '', 'provider_id': ''}])
def test_unrelated_or_cleared_selection_never_reads_catalog_or_changes_saved_settings(patch, model_catalog_567_selection):
    from app.services.agent_model_catalog import validate_agent_image_model_selection

    saved = {'model': 'historical-model', 'provider_id': 'historical-provider', 'quality': 'high'}
    assert validate_agent_image_model_selection(patch, saved=saved) is None
    assert model_catalog_567_selection == []
    assert saved == {'model': 'historical-model', 'provider_id': 'historical-provider', 'quality': 'high'}


@pytest.mark.parametrize('raw', ['{"secret": "' + _KEY + '"}', '[{"id": "' + _URL + '"}]', '[broken'])
def test_catalog_config_error_is_safe_and_never_quarantines_file(raw, model_catalog_567_config, monkeypatch):
    from app.services.agent_model_catalog import list_agent_image_models

    configure, calls = model_catalog_567_config
    config, _ = configure([])
    config.write_text(raw, encoding='utf-8')
    before = _model_catalog_567_snapshot(config.parent)
    with monkeypatch.context() as guard:
        _model_catalog_567_forbid_io(guard)
        with pytest.raises(HTTPException) as caught:
            list_agent_image_models()
    assert caught.value.status_code == 503
    assert caught.value.detail['code'] == 'SERVER_NOT_READY'
    assert not any(marker in json.dumps(caught.value.detail) for marker in (_KEY, _URL, str(config)))
    assert calls == [True]
    assert _model_catalog_567_snapshot(config.parent) == before
