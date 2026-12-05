"""Candidate-only persistence checks for #557 A; no upstream requests or real configuration."""
import json
import os

import pytest
from fastapi.testclient import TestClient


_PATH = '/api/providers'
_ORIGIN = 'http://127.0.0.1:3193'
_OLD = 'https://old-settings.invalid/v1'
_NEW = 'https://new-settings.invalid/v2'
_MAIN = 'API_PROVIDER_ORIGIN_FIXTURE_KEY'
_RH = 'API_PROVIDER_ORIGIN_RH_KEY'
_WALLET = 'RUNNINGHUB_WALLET_API_KEY'
_ARK = 'ARK_API_KEY'
_AK = 'VOLCENGINE_ACCESS_KEY_ID'
_SK = 'VOLCENGINE_SECRET_ACCESS_KEY'
_COMFLY = 'COMFLY_API_KEY'


def _provider_save_557(provider_id='origin-fixture', base_url=_OLD, **fields):
    return {'id': provider_id, 'name': provider_id, 'base_url': base_url, **fields}


@pytest.fixture
def isolated_save(tmp_path, monkeypatch):
    monkeypatch.setenv('FIREFLY_TEST_MODE', '1')
    for variable, folder in {'FIREFLY_RUNTIME_ROOT': 'runtime', 'FIREFLY_PROJECTS_ROOT': 'projects',
                             'HOME': 'home', 'USERPROFILE': 'home', 'APPDATA': 'appdata',
                             'LOCALAPPDATA': 'localappdata'}.items():
        root = tmp_path / folder
        root.mkdir(exist_ok=True)
        monkeypatch.setenv(variable, str(root))
    for env_key in (_MAIN, _RH, _WALLET, _ARK, _AK, _SK, _COMFLY, 'API_PROVIDER_ORIGIN_ALIAS_KEY',
                    'COMFLY_BASE_URL', 'IMAGE_MODELS', 'VIDEO_MODELS', 'CHAT_MODELS'):
        monkeypatch.setenv(env_key, '')

    import main
    from app.routers import api_providers
    from app.services import providers, secret_store

    provider_path = tmp_path / 'api_providers.json'
    env_path = tmp_path / 'API' / '.env'
    env_path.parent.mkdir()
    env_path.write_text('# fixture\n', encoding='utf-8')
    monkeypatch.setattr(main, 'API_PROVIDERS_FILE', str(provider_path))
    monkeypatch.setattr(main, 'API_ENV_FILE', str(env_path))
    monkeypatch.setattr(main, 'AI_BASE_URL', 'https://legacy-settings.invalid')
    monkeypatch.setattr(providers, 'AI_API_KEY', '')
    monkeypatch.setattr(api_providers, 'AI_API_KEY', '', raising=False)
    monkeypatch.setattr(api_providers, 'MODELSCOPE_API_KEY', '', raising=False)

    encrypted = {}

    def encrypt(value):
        if not value or value.startswith('dpapi:'):
            return value
        stored = f'dpapi:origin-fixture-{len(encrypted)}'
        encrypted[stored] = value
        return stored

    def decrypt(value):
        return encrypted.get(value, value)

    def no_upstream(*args, **kwargs):
        pytest.fail('Provider settings persistence must not construct an upstream client')

    monkeypatch.setattr(secret_store, 'encrypt_secret', encrypt)
    monkeypatch.setattr(secret_store, 'decrypt_secret', decrypt)
    monkeypatch.setattr(providers, '_create_upstream_async_client', no_upstream)
    monkeypatch.setattr(api_providers, '_create_upstream_async_client', no_upstream)
    client = TestClient(main.app, base_url=_ORIGIN, headers={'Origin': _ORIGIN}, raise_server_exceptions=False)
    try:
        yield main, client, provider_path, env_path
    finally:
        client.close()


def _seed(context, rows, disk=None, process=None):
    main, client, provider_path, _ = context
    provider_path.write_text(json.dumps(rows), encoding='utf-8')
    if disk:
        main.update_env_values(disk)
        for key in disk:
            os.environ[key] = ''
    if process:
        os.environ.update(process)
    return client.get(_PATH).json()['revision']


def _put(context, revision, rows):
    return context[1].put(_PATH, json={'revision': revision, 'providers': rows})


def _stored(context):
    return {row['id']: row for row in json.loads(context[2].read_text(encoding='utf-8'))}


def _check_not_disclosed(context, response, caplog, *values):
    sources = (response.text, caplog.text, context[2].read_text(encoding='utf-8'),
               context[3].read_text(encoding='utf-8'))
    assert all(value not in source for value in values for source in sources)


@pytest.mark.parametrize('new_base', [_NEW, 'https://old-settings.invalid:444/v2',
                                     'http://old-settings.invalid/v2', 'https://old-settings.invalid./v2', ''])
def test_origin_change_clears_disk_process_and_inline_main_key(isolated_save, caplog, new_base):
    main, client, _, _ = isolated_save
    disk, process, inline = 'fixture-old-disk', 'fixture-old-process', 'fixture-old-inline'
    revision = _seed(isolated_save, [_provider_save_557(api_key=inline, enabled=False)], {_MAIN: disk}, {_MAIN: process})
    response = _put(isolated_save, revision, [_provider_save_557(base_url=new_base, enabled=False)])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['cleared_credentials'] == [{'provider_id': 'origin-fixture', 'fields': ['api_key']}]
    assert body['revision'] != revision
    assert body['providers'][0]['has_key'] is False
    assert 'api_key' not in _stored(isolated_save)['origin-fixture']
    assert os.environ[_MAIN] == main.read_api_env_value(_MAIN) == ''
    assert client.get(_PATH).json() == {key: value for key, value in body.items() if key != 'cleared_credentials'}
    _check_not_disclosed(isolated_save, response, caplog, disk, process, inline)


def test_runninghub_and_ark_extra_slots_cleared_without_replacements(isolated_save, caplog):
    main, _, _, _ = isolated_save
    disk = {_WALLET: 'fixture-rh-wallet', _ARK: 'fixture-ark-bearer', _SK: 'fixture-ark-signing-secret'}
    process = {_RH: 'fixture-rh-bearer', _AK: 'fixture-ark-signing-access'}
    inline = 'fixture-ark-inline-access'
    revision = _seed(isolated_save, [_provider_save_557('origin-rh', protocol='runninghub'),
                                     _provider_save_557('volcengine', volcengine_access_key_id=inline)], disk, process)
    response = _put(isolated_save, revision, [_provider_save_557('origin-rh', _NEW, protocol='runninghub'),
                                            _provider_save_557('volcengine', _NEW)])
    assert response.status_code == 200, response.text
    assert response.json()['cleared_credentials'] == [
        {'provider_id': 'origin-rh', 'fields': ['api_key', 'wallet_api_key']},
        {'provider_id': 'volcengine', 'fields': ['api_key', 'volcengine_access_key_id', 'volcengine_secret_access_key']},
    ]
    for key in (*disk, *process):
        assert os.environ[key] == main.read_api_env_value(key) == ''
    assert 'volcengine_access_key_id' not in _stored(isolated_save)['volcengine']
    for item in response.json()['providers']:
        assert all(value is False for key, value in item.items() if key.startswith('has_'))
    _check_not_disclosed(isolated_save, response, caplog, *disk.values(), *process.values(), inline)


def test_same_origin_path_edit_preserves_env_and_encrypts_legacy_inline_keys(isolated_save, caplog):
    from app.services import secret_store

    main, _, _, env_path = isolated_save
    runninghub = {'api_key': 'fixture-inline-rh-main', 'wallet_api_key': 'fixture-inline-rh-wallet'}
    volcengine = {'volcengine_access_key_id': 'fixture-inline-ark-access',
                  'volcengine_secret_access_key': 'fixture-inline-ark-secret'}
    disk = {_WALLET: 'fixture-env-rh-wallet', _AK: 'fixture-env-ark-access'}
    process = {_RH: 'fixture-env-rh-main', _SK: 'fixture-env-ark-secret'}
    revision = _seed(isolated_save, [_provider_save_557('origin-rh', protocol='runninghub', **runninghub),
                                     _provider_save_557('volcengine', **volcengine)], disk, process)
    before = env_path.read_bytes()
    edited_base = 'https://OLD-settings.invalid:443/other/path'
    response = _put(isolated_save, revision, [_provider_save_557('origin-rh', edited_base, protocol='runninghub'),
                                            _provider_save_557('volcengine', edited_base)])
    assert response.status_code == 200, response.text
    assert 'cleared_credentials' not in response.json()
    assert env_path.read_bytes() == before
    assert {key: main.read_api_env_value(key) for key in disk} == disk
    assert {key: os.environ[key] for key in process} == process
    stored = _stored(isolated_save)
    for provider_id, fields in [('origin-rh', runninghub), ('volcengine', volcengine)]:
        for field, value in fields.items():
            assert secret_store.is_encrypted(stored[provider_id][field])
            assert secret_store.decrypt_secret(stored[provider_id][field]) == value
    _check_not_disclosed(isolated_save, response, caplog, *runninghub.values(), *volcengine.values(),
                         *disk.values(), *process.values())


def test_cross_origin_supplied_replacement_uses_only_new_credential(isolated_save, caplog):
    main, _, _, _ = isolated_save
    old_ak, old_sk, new_ak = 'fixture-old-access-id', 'fixture-old-signing-secret', 'fixture-new-access-id'
    revision = _seed(isolated_save, [_provider_save_557('volcengine', volcengine_access_key_id=old_ak)], {_AK: old_ak, _SK: old_sk})
    response = _put(isolated_save, revision, [_provider_save_557('volcengine', _NEW, volcengine_access_key_id=new_ak)])
    assert response.status_code == 200, response.text
    assert response.json()['cleared_credentials'] == [
        {'provider_id': 'volcengine', 'fields': ['volcengine_secret_access_key']},
    ]
    assert main.read_api_env_value(_AK) == os.environ[_AK] == new_ak
    assert main.read_api_env_value(_SK) == os.environ[_SK] == ''
    assert 'volcengine_access_key_id' not in _stored(isolated_save)['volcengine']
    _check_not_disclosed(isolated_save, response, caplog, old_ak, old_sk, new_ak)


@pytest.mark.parametrize('failure', ['preclear', 'provider-file', 'replacement', None])
def test_save_orders_clear_publication_and_replacement_and_fails_closed(isolated_save, monkeypatch, caplog, failure):
    main, client, _, _ = isolated_save
    from app.routers import api_providers

    old, new = 'fixture-before-sequence', 'fixture-after-sequence'
    revision = _seed(isolated_save, [_provider_save_557()], {_MAIN: old}, {_MAIN: old})
    stages = []
    update_env = main.update_env_values
    publish = api_providers.save_api_providers

    def observe_env(updates):
        stage = 'replacement' if updates[_MAIN] else 'preclear'
        stages.append(stage)
        if stage == 'preclear':
            assert _stored(isolated_save)['origin-fixture']['base_url'] == _OLD
            assert main.read_api_env_value(_MAIN) == os.environ[_MAIN] == old
        else:
            assert _stored(isolated_save)['origin-fixture']['base_url'] == _NEW
            assert main.read_api_env_value(_MAIN) == os.environ[_MAIN] == ''
        if stage == failure:
            raise OSError('fixture write failure')
        return update_env(updates)

    def observe_publish(providers):
        stages.append('provider-file')
        assert main.read_api_env_value(_MAIN) == os.environ[_MAIN] == ''
        if failure == 'provider-file':
            raise OSError('fixture write failure')
        return publish(providers)

    monkeypatch.setattr(main, 'update_env_values', observe_env)
    monkeypatch.setattr(api_providers, 'save_api_providers', observe_publish)
    response = _put(isolated_save, revision, [_provider_save_557(base_url=_NEW, api_key=new)])
    ordered = ['preclear', 'provider-file', 'replacement']
    assert stages == (ordered[:ordered.index(failure) + 1] if failure else ordered)
    assert response.status_code == (500 if failure else 200)
    published = failure not in ('preclear', 'provider-file')
    expected = new if not failure else old if failure == 'preclear' else ''
    assert main.read_api_env_value(_MAIN) == os.environ[_MAIN] == expected
    assert _stored(isolated_save)['origin-fixture']['base_url'] == (_NEW if published else _OLD)
    assert (client.get(_PATH).json()['revision'] != revision) is published
    _check_not_disclosed(isolated_save, response, caplog, old, new)


def test_put_fails_before_persistence_if_encryption_falls_back_to_plaintext(isolated_save, monkeypatch, caplog):
    from app.services import secret_store

    _, client, provider_path, env_path = isolated_save
    revision = _seed(isolated_save, [_provider_save_557()], {_MAIN: 'fixture-encrypted-initial'})
    before = provider_path.read_bytes(), env_path.read_bytes()
    monkeypatch.setattr(secret_store, 'encrypt_secret', lambda value: value)
    secret = 'fixture-unencryptable-credential'
    response = _put(isolated_save, revision, [_provider_save_557(base_url=_NEW, api_key=secret)])
    assert response.status_code == 500
    assert (provider_path.read_bytes(), env_path.read_bytes()) == before
    assert client.get(_PATH).json()['revision'] == revision
    _check_not_disclosed(isolated_save, response, caplog, secret)


def test_legacy_comfly_key_snapshot_is_cleared_before_publication(isolated_save, monkeypatch):
    main, _, _, _ = isolated_save
    from app.routers import api_providers
    from app.services import providers

    monkeypatch.setattr(providers, 'AI_API_KEY', 'fixture-old-comfly-snapshot')
    revision = _seed(isolated_save, [_provider_save_557('comfly')])
    publish = api_providers.save_api_providers

    def observe_publish(rows):
        assert providers.AI_API_KEY == ''
        return publish(rows)

    monkeypatch.setattr(api_providers, 'save_api_providers', observe_publish)
    response = _put(isolated_save, revision, [_provider_save_557('comfly', _NEW)])
    assert response.status_code == 200, response.text
    assert main.AI_BASE_URL == _NEW
    assert response.json()['cleared_credentials'] == [{'provider_id': 'comfly', 'fields': ['api_key']}]


def test_different_origins_cannot_share_one_custom_environment_slot(isolated_save):
    _, client, provider_path, env_path = isolated_save
    revision = _seed(isolated_save, [_provider_save_557('origin-alias')], {'API_PROVIDER_ORIGIN_ALIAS_KEY': 'fixture-alias'})
    before = provider_path.read_bytes(), env_path.read_bytes()
    response = _put(isolated_save, revision, [_provider_save_557('origin-alias'), _provider_save_557('origin_alias', _NEW)])
    assert response.status_code == 400, response.text
    assert (provider_path.read_bytes(), env_path.read_bytes()) == before
    assert client.get(_PATH).json()['revision'] == revision


def test_legacy_alias_key_clears_when_its_saved_binding_was_ambiguous(isolated_save):
    main, _, _, _ = isolated_save
    alias_key = 'API_PROVIDER_ORIGIN_ALIAS_KEY'
    revision = _seed(isolated_save, [_provider_save_557('origin-alias'), _provider_save_557('origin_alias', _NEW)],
                     {alias_key: 'fixture-ambiguous-alias'})
    response = _put(isolated_save, revision, [_provider_save_557('origin-alias'), _provider_save_557('origin_alias')])
    assert response.status_code == 200, response.text
    assert main.read_api_env_value(alias_key) == os.environ[alias_key] == ''
    assert response.json()['cleared_credentials'] == [
        {'provider_id': 'origin-alias', 'fields': ['api_key']},
        {'provider_id': 'origin_alias', 'fields': ['api_key']},
    ]


def test_legacy_retired_runninghub_binding_clears_ambiguous_wallet(isolated_save):
    main, _, _, _ = isolated_save
    active = _provider_save_557('origin-rh', _NEW, protocol='runninghub')
    revision = _seed(isolated_save, [_provider_save_557('runninghub'), active], {_WALLET: 'fixture-legacy-wallet'})
    response = _put(isolated_save, revision, [active])
    assert response.status_code == 200, response.text
    assert main.read_api_env_value(_WALLET) == os.environ[_WALLET] == ''
    assert response.json()['cleared_credentials'] == [{'provider_id': 'origin-rh', 'fields': ['wallet_api_key']}]


def test_same_origin_aliases_preserve_key_but_reject_conflicting_updates(isolated_save):
    main, client, provider_path, env_path = isolated_save
    alias_key = 'API_PROVIDER_ORIGIN_ALIAS_KEY'
    rows = [_provider_save_557('origin-alias'), _provider_save_557('origin_alias')]
    revision = _seed(isolated_save, rows, {alias_key: 'fixture-unambiguous-alias'})
    response = _put(isolated_save, revision, [dict(row, base_url=_OLD + '/alternate') for row in rows])
    assert response.status_code == 200, response.text
    assert 'cleared_credentials' not in response.json()
    assert main.read_api_env_value(alias_key) == 'fixture-unambiguous-alias'

    before = provider_path.read_bytes(), env_path.read_bytes()
    snapshot = client.get(_PATH).json()
    response = _put(isolated_save, snapshot['revision'], [dict(rows[0], clear_key=True),
                                                          dict(rows[1], api_key='fixture-new-alias')])
    assert response.status_code == 400, response.text
    assert (provider_path.read_bytes(), env_path.read_bytes()) == before
    assert client.get(_PATH).json() == snapshot


def test_new_provider_does_not_inherit_an_unbound_environment_key(isolated_save):
    main, _, _, _ = isolated_save
    revision = _seed(isolated_save, [_provider_save_557('other-provider')], {_MAIN: 'fixture-unbound-key'})
    response = _put(isolated_save, revision, [_provider_save_557('other-provider'), _provider_save_557(base_url=_NEW)])
    assert response.status_code == 200, response.text
    assert response.json()['cleared_credentials'] == [{'provider_id': 'origin-fixture', 'fields': ['api_key']}]
    assert main.read_api_env_value(_MAIN) == os.environ[_MAIN] == ''


def test_explicit_clear_also_removes_same_origin_inline_key(isolated_save, caplog):
    main, _, _, _ = isolated_save
    inline = 'fixture-inline-explicit-clear'
    revision = _seed(isolated_save, [_provider_save_557(api_key=inline)], {_MAIN: 'fixture-env-explicit-clear'})
    response = _put(isolated_save, revision, [_provider_save_557(clear_key=True)])
    assert response.status_code == 200, response.text
    assert 'cleared_credentials' not in response.json()
    assert 'api_key' not in _stored(isolated_save)['origin-fixture']
    assert main.read_api_env_value(_MAIN) == os.environ[_MAIN] == ''
    _check_not_disclosed(isolated_save, response, caplog, inline)


def test_synthetic_ark_provider_transition_clears_legacy_signing_slots(isolated_save):
    main, _, _, _ = isolated_save
    revision = _seed(isolated_save, [_provider_save_557('legacy-ark', protocol='volcengine')],
                     {_AK: 'fixture-legacy-ark-ak', _SK: 'fixture-legacy-ark-sk'})
    response = _put(isolated_save, revision, [_provider_save_557('legacy-ark', _NEW, protocol='volcengine')])
    assert response.status_code == 200, response.text
    assert response.json()['cleared_credentials'] == [
        {'provider_id': 'volcengine', 'fields': ['volcengine_access_key_id', 'volcengine_secret_access_key']},
    ]
    assert main.read_api_env_value(_AK) == main.read_api_env_value(_SK) == ''
