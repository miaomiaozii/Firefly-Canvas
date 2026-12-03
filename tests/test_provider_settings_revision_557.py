"""The ordinary provider settings GET/PUT are one compare-and-save surface (#557 B)."""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
import pytest

import main


_PATH = '/api/providers'
_ORIGIN = 'http://127.0.0.1'
_CONFLICT = {'detail': '另一个窗口改过设置'}
_KEY_ENV = 'API_PROVIDER_CAS_ALPHA_KEY'
_INITIAL_KEY = 'synthetic-initial-557-tail'
_NEW_KEY = 'synthetic-updated-557-tail'
_REJECTED_KEY = 'synthetic-rejected-557-tail'


def _provider_557(suffix):
    return {'id': f'cas-{suffix}', 'name': f'Synthetic {suffix}', 'protocol': 'openai',
            'base_url': 'https://settings-fixture.invalid/v1', 'image_models': ['synthetic-model']}


@pytest.fixture
def provider_settings_557(tmp_path, monkeypatch):
    providers_file = tmp_path / 'api_providers.json'
    env_file = tmp_path / 'API' / '.env'
    env_file.parent.mkdir()
    env_file.write_text('# synthetic fixture\n', encoding='utf-8')
    providers_file.write_text(json.dumps([_provider_557('alpha'), _provider_557('beta')]), encoding='utf-8')
    monkeypatch.setattr(main, 'API_PROVIDERS_FILE', str(providers_file))
    monkeypatch.setattr(main, 'API_ENV_FILE', str(env_file))
    monkeypatch.setenv(_KEY_ENV, 'restored by monkeypatch')
    monkeypatch.delenv(_KEY_ENV)
    client = TestClient(main.app, base_url=_ORIGIN, headers={'Origin': _ORIGIN})
    try:
        initial = client.get(_PATH)
        assert initial.status_code == 200
        body = initial.json()
        body['providers'][0]['api_key'] = _INITIAL_KEY
        assert client.put(_PATH, json=body).status_code == 200
        yield client, providers_file, env_file
    finally:
        client.close()


def _settings_disk_snapshot_557(root):
    return {path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
            for path in root.rglob('*') if path.is_file()}


@pytest.mark.parametrize('operation', ['add', 'delete', 'rename', 'key', 'order', 'unchanged'])
def test_stale_window_cannot_undo_winner_557(provider_settings_557, operation, caplog):
    client, providers_file, env_file = provider_settings_557
    first, second = client.get(_PATH).json(), client.get(_PATH).json()
    assert first == second
    assert set(first) == {'providers', 'revision'}
    assert isinstance(first['revision'], str) and first['revision']
    if operation == 'add':
        first['providers'].append(_provider_557('new-random-platform'))
    elif operation == 'delete':
        first['providers'].pop()
    elif operation == 'rename':
        first['providers'][0]['name'] = 'Renamed synthetic platform'
    elif operation == 'key':
        first['providers'][0]['api_key'] = _NEW_KEY
    elif operation == 'order':
        first['providers'].reverse()

    winner = client.put(_PATH, json=first)
    assert winner.status_code == 200, winner.text
    receipt = winner.json()
    assert receipt['revision'] != first['revision']
    assert [(item['id'], item['name']) for item in receipt['providers']] == [
        (item['id'], item['name']) for item in first['providers']]
    if operation in {'key', 'unchanged'}:
        assert receipt['providers'] == second['providers']

    disk_before = _settings_disk_snapshot_557(providers_file.parent)
    env_before = dict(os.environ)
    second['providers'][0].update(name='Stale window draft', api_key=_REJECTED_KEY)
    stale = client.put(_PATH, json=second)
    assert stale.status_code == 409
    assert stale.json() == _CONFLICT
    assert _settings_disk_snapshot_557(providers_file.parent) == disk_before
    assert dict(os.environ) == env_before
    final = client.get(_PATH)
    assert final.status_code == 200
    assert final.json() == receipt
    assert main.read_api_env_value(_KEY_ENV) == (_NEW_KEY if operation == 'key' else _INITIAL_KEY)
    assert env_file.exists()
    checked = [winner.text, stale.text, final.text, caplog.text,
               providers_file.read_text(encoding='utf-8'), env_file.read_text(encoding='utf-8')]
    for key in (_INITIAL_KEY, _NEW_KEY, _REJECTED_KEY):
        assert all(key not in source for source in checked)


@pytest.mark.parametrize('form', ['legacy array', 'no body', 'missing', 'null', 'empty', 'ill-typed', 'stale'])
def test_revision_rejection_precedes_body_validation_557(provider_settings_557, form):
    client, providers_file, _ = provider_settings_557
    snapshot = client.get(_PATH).json()
    providers = [dict(snapshot['providers'][0], api_key=_REJECTED_KEY, chat_models=123)]
    payload = {'providers': providers}
    if form == 'legacy array':
        payload = providers
    elif form == 'no body':
        payload = None
    elif form != 'missing':
        payload['revision'] = {'null': None, 'empty': '', 'ill-typed': 25, 'stale': 'old-token'}[form]
    disk_before = _settings_disk_snapshot_557(providers_file.parent)
    env_before = dict(os.environ)
    response = client.put(_PATH, json=payload)
    assert response.status_code == 409
    assert response.json() == _CONFLICT
    assert _settings_disk_snapshot_557(providers_file.parent) == disk_before
    assert dict(os.environ) == env_before
    assert client.get(_PATH).json() == snapshot


def test_valid_revision_malformed_payload_is_not_reflected_557(provider_settings_557, caplog):
    client, providers_file, _ = provider_settings_557
    snapshot = client.get(_PATH).json()
    disk_before = _settings_disk_snapshot_557(providers_file.parent)
    env_before = dict(os.environ)
    snapshot['providers'][0]['api_key'] = [_REJECTED_KEY]
    response = client.put(_PATH, json=snapshot)
    assert response.status_code == 422
    assert _REJECTED_KEY not in response.text and _REJECTED_KEY not in caplog.text
    assert _settings_disk_snapshot_557(providers_file.parent) == disk_before
    assert dict(os.environ) == env_before
    assert client.get(_PATH).json()['revision'] == snapshot['revision']


def test_only_one_concurrent_put_can_spend_revision_557(provider_settings_557):
    client, providers_file, _ = provider_settings_557
    old = client.get(_PATH).json()
    barrier = threading.Barrier(2)

    def save(suffix):
        payload = {'revision': old['revision'], 'providers': [*old['providers'], _provider_557(suffix)]}
        barrier.wait(timeout=5)
        return client.put(_PATH, json=payload)

    with ThreadPoolExecutor(2) as pool:
        pending = [pool.submit(save, suffix) for suffix in ('racer-a', 'racer-b')]
        winner, loser = sorted((job.result(timeout=10) for job in pending), key=lambda res: res.status_code)
    assert winner.status_code == 200 and loser.status_code == 409
    assert loser.json() == _CONFLICT
    assert client.get(_PATH).json() == winner.json()
    winner_id = winner.json()['providers'][-1]['id']
    assert winner_id in {'cas-racer-a', 'cas-racer-b'}
    assert [item['id'] for item in json.loads(providers_file.read_text(encoding='utf-8'))] == [
        'cas-alpha', 'cas-beta', winner_id]


def test_get_and_competing_put_wait_for_key_persistence_557(provider_settings_557, monkeypatch):
    client, _, _ = provider_settings_557
    before = client.get(_PATH).json()
    saved_by_winner = {**before, 'providers': [dict(before['providers'][0], api_key=_NEW_KEY), before['providers'][1]]}
    entered_env_update = threading.Event()
    release_env_update = threading.Event()
    original_update = main.update_env_values

    def paused_env_update(updates):
        entered_env_update.set()
        assert release_env_update.wait(timeout=10)
        return original_update(updates)

    monkeypatch.setattr(main, 'update_env_values', paused_env_update)
    with ThreadPoolExecutor(3) as pool:
        writer = pool.submit(client.put, _PATH, json=saved_by_winner)
        try:
            assert entered_env_update.wait(timeout=5)
            reader = pool.submit(client.get, _PATH)
            competitor = pool.submit(client.put, _PATH, json=before)
            for job in (reader, competitor):
                with pytest.raises(TimeoutError):
                    job.result(timeout=0.1)
        finally:
            release_env_update.set()
        winner, observed, rejected = (job.result(timeout=10) for job in (writer, reader, competitor))
    assert winner.status_code == observed.status_code == 200
    assert rejected.status_code == 409 and rejected.json() == _CONFLICT
    assert observed.json() == winner.json()
    assert main.read_api_env_value(_KEY_ENV) == _NEW_KEY
