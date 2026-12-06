"""#617: exercise saved-key removal over real HTTP on an isolated loopback server."""
import http.client
import json
import os
import subprocess
import sys
import time

import pytest


_A = 'remove-617-a'
_B = 'remove-617-b'
_A_SLOT = b'API_PROVIDER_REMOVE_617_A_KEY'
_B_SLOT = b'API_PROVIDER_REMOVE_617_B_KEY'
_WALLET_SLOT = b'RUNNINGHUB_WALLET_API_KEY'
_WALLET_KEY = b'fake-617-saved-wallet-2731'
_A_KEY = b'fake-617-saved-a-1029'
_A_OLD_KEY = b'fake-617-old-duplicate-a-5028'
_B_KEY = b'fake-617-saved-b-8314'
_FAULT_SECRET = b'fake-617-internal-storage-error-6418'
_REPLACEMENT_KEY = 'fake-617-synthetic-replacement-4501'
_A_LINES = [_A_SLOT + b'=' + _A_KEY + b'\n', b'  ' + _A_SLOT + b' = \n',
            _A_SLOT + b"='" + _A_OLD_KEY + b"'\n"]
_SECRET_FIELDS = {'api_key', 'wallet_api_key', 'volcengine_access_key_id', 'volcengine_secret_access_key'}
_PATH = '/api/providers'

# Import the real application only after the isolated child environment is in place.
_SERVER = '''
import json
import os
import socket
import sys
from pathlib import Path


def private_network_only(event, args):
    if event == 'socket.connect' and args[1][0] not in ('127.0.0.1', '::1'):
        raise RuntimeError('Provider settings test must not connect upstream')
    if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1', '::1'):
        raise RuntimeError('Provider settings test must not resolve upstream')


sys.addaudithook(private_network_only)
import uvicorn
import main

# Block only publication of the isolated private env file, at the atomic replace boundary.
ready_file, fault_file, provider_file = map(Path, sys.argv[1:])
replace = os.replace


def replace_unless_blocked(src, dst, *args, **kwargs):
    if fault_file.exists():
        target = fault_file.read_text(encoding='ascii')
        if ((target == 'env' and Path(dst) == Path(main.API_ENV_FILE))
                or (target == 'providers' and Path(dst) == provider_file)
                or (target == 'published-env' and Path(dst) == Path(main.API_ENV_FILE)
                    and 'remove-617-a' not in {row['id'] for row in json.loads(provider_file.read_text(encoding='utf-8'))})):
            raise PermissionError('fake-617-internal-storage-error-6418')
    return replace(src, dst, *args, **kwargs)


os.replace = replace_unless_blocked
with socket.socket() as listener:
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    assert port != 3000
    listener.listen()
    ready_file.write_text(str(port), encoding='ascii')
    uvicorn.Server(uvicorn.Config(main.app, host='127.0.0.1', port=port, proxy_headers=False,
                                  log_level='warning')).run(sockets=[listener])
'''


def _provider_617(provider_id):
    return {'id': provider_id, 'name': provider_id, 'protocol': 'openai',
            'base_url': f'https://{provider_id}.invalid/v1', 'image_models': ['offline-model']}


def _credential_slots_617(env_file, slot):
    return [line for line in env_file.read_bytes().splitlines(keepends=True)
            if line.partition(b'=')[0].strip() == slot]


def _saved_providers_617(receipt):
    return {row['id']: row for row in receipt['providers']}


@pytest.fixture
def private_settings_617(tmp_path, pytestconfig, request):
    paths = {key: tmp_path / folder for key, folder in {
        'FIREFLY_RUNTIME_ROOT': 'runtime', 'FIREFLY_PROJECTS_ROOT': 'projects',
        'HOME': 'home', 'USERPROFILE': 'home', 'APPDATA': 'appdata', 'LOCALAPPDATA': 'localappdata',
        'TMP': 'tmp', 'TEMP': 'tmp', 'TMPDIR': 'tmp', 'XDG_CONFIG_HOME': 'config',
        'XDG_CACHE_HOME': 'cache', 'XDG_DATA_HOME': 'data', 'XDG_STATE_HOME': 'state',
        'CODEX_HOME': 'codex-home',
    }.items()}
    for path in set(paths.values()):
        path.mkdir()
    runtime = paths['FIREFLY_RUNTIME_ROOT']
    providers_file = runtime / 'data' / 'api_providers.json'
    env_file = runtime / 'API' / '.env'
    providers_file.parent.mkdir()
    env_file.parent.mkdir()
    rows = [_provider_617(_A), _provider_617(_B)]
    variant = getattr(request, 'param', None)
    if variant in ('shared-slot', 'conflicting-slot'):
        alias = _A.replace('-', '_')
        # These two IDs resolve to the same local slot. Origin decides whether it can be retained.
        rows.append(dict(rows[0], id=alias) if variant == 'shared-slot' else _provider_617(alias))
    if variant == 'duplicate-wallet':
        rows.insert(0, dict(rows[0], protocol='runninghub'))
    providers_file.write_text(json.dumps(rows), encoding='utf-8')
    # Use portable legacy entries; B's quoting and spacing make a rewrite observable.
    env_bytes = (b'# synthetic credentials only\n' + b''.join(_A_LINES) + b'  '
                 + _B_SLOT + b" = '" + _B_KEY + b"'  \r\n# preserve slot bytes\n")
    if variant == 'duplicate-wallet':
        env_bytes += _WALLET_SLOT + b'=' + _WALLET_KEY + b'\n'
    env_file.write_bytes(env_bytes)
    env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'SYSTEMDRIVE', 'PATH')
           if key in os.environ}
    env.update({key: str(path) for key, path in paths.items()})
    env.update(FIREFLY_TEST_MODE='1', PYTHONUTF8='1')
    ready_file = tmp_path / 'port'
    fault_file = tmp_path / 'deny-env-replace'
    log_file = tmp_path / 'server.log'
    repo = pytestconfig.rootpath
    assert (repo / 'main.py').is_file()
    with log_file.open('wb') as log, subprocess.Popen(
            [sys.executable, '-B', '-s', '-c', _SERVER, str(ready_file), str(fault_file), str(providers_file)],
            cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT) as server:
        try:
            def request(method, *, payload=None, origin=True):
                headers = {}
                if origin:
                    headers['Origin'] = f'http://127.0.0.1:{port}' if origin is True else origin
                body = None
                if payload is not None:
                    body = json.dumps(payload).encode('utf-8')
                    headers['Content-Type'] = 'application/json'
                client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                try:
                    client.request(method, _PATH, body, headers)
                    response = client.getresponse()
                    data = response.read()
                    is_json = response.headers.get_content_type() == 'application/json'
                finally:
                    client.close()
                assert not any(key in data for key in (
                    _A_KEY, _A_OLD_KEY, _B_KEY, _WALLET_KEY, _FAULT_SECRET, _REPLACEMENT_KEY.encode())), (
                    'response exposed a secret')
                receipt = json.loads(data) if is_json else data.decode('utf-8')
                if is_json:
                    assert all(not (_SECRET_FIELDS & row.keys()) for row in receipt.get('providers', []))
                return response.status, receipt

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and server.poll() is None:
                if ready_file.exists() and (ready := ready_file.read_text(encoding='ascii')):
                    port = int(ready)
                    try:
                        status, _ = request('GET')
                    except (OSError, http.client.HTTPException):
                        pass
                    else:
                        assert status == 200
                        break
                time.sleep(0.05)
            else:
                pytest.fail(f'Private loopback server did not become ready; see {log_file}')
            yield request, env_file, providers_file, fault_file
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)


def test_remove_provider_erases_only_its_saved_slot_and_readd_is_keyless(private_settings_617):
    request, env_file, _, _ = private_settings_617
    status, initial = request('GET')
    rows = _saved_providers_617(initial)
    assert status == 200 and set(rows) == {_A, _B}
    assert rows[_A]['has_key'] is True and rows[_B]['has_key'] is True
    assert _credential_slots_617(env_file, _A_SLOT) == _A_LINES
    b_slot_before = _credential_slots_617(env_file, _B_SLOT)
    assert len(b_slot_before) == 1 and _B_KEY in b_slot_before[0]

    status, removed = request('PUT', payload={'revision': initial['revision'], 'providers': [rows[_B]]})
    assert status == 200 and removed['revision'] != initial['revision']
    assert set(_saved_providers_617(removed)) == {_B} and _saved_providers_617(removed)[_B]['has_key'] is True
    assert request('GET') == (200, {'providers': removed['providers'], 'revision': removed['revision']})
    a_slot_after_remove = _credential_slots_617(env_file, _A_SLOT)
    b_slot_after_remove = _credential_slots_617(env_file, _B_SLOT)

    status, restored = request('PUT', payload={'revision': removed['revision'],
                                              'providers': [*_saved_providers_617(removed).values(), _provider_617(_A)]})
    assert status == 200 and restored['revision'] != removed['revision']
    assert request('GET') == (200, {'providers': restored['providers'], 'revision': restored['revision']})
    rows = _saved_providers_617(restored)
    assert set(rows) == {_A, _B}
    assert rows[_A]['has_key'] is False and rows[_A]['key_preview'] == ''
    assert rows[_B]['has_key'] is True
    assert not a_slot_after_remove, 'deleting a provider must remove its local slot, not leave an empty assignment'
    assert not _credential_slots_617(env_file, _A_SLOT), 're-adding a provider without a key must not recreate its slot'
    assert b_slot_after_remove == b_slot_before == _credential_slots_617(env_file, _B_SLOT)


def test_rejected_removal_never_changes_saved_keys_or_settings(private_settings_617):
    request, env_file, providers_file, _ = private_settings_617
    status, initial = request('GET')
    assert status == 200
    rows = _saved_providers_617(initial)
    remove_a = {'revision': initial['revision'], 'providers': [rows[_B]]}
    before = env_file.read_bytes(), providers_file.read_bytes()
    for origin in (None, 'http://wrong-origin.invalid'):
        assert request('PUT', payload=remove_a, origin=origin)[0] == 403
        assert (env_file.read_bytes(), providers_file.read_bytes()) == before
        assert request('GET') == (200, initial)

    winner_payload = {**initial, 'providers': [rows[_A], dict(rows[_B], name='Changed by another window')]}
    status, winner = request('PUT', payload=winner_payload)
    assert status == 200 and winner['revision'] != initial['revision']
    assert env_file.read_bytes() == before[0]
    before_stale = env_file.read_bytes(), providers_file.read_bytes()
    assert request('PUT', payload=remove_a) == (409, {'detail': '另一个窗口改过设置'})
    assert (env_file.read_bytes(), providers_file.read_bytes()) == before_stale
    assert request('GET') == (200, winner)
    assert all(row['has_key'] is True for row in _saved_providers_617(winner).values())


def test_failed_slot_removal_is_explicit_and_does_not_publish_settings(private_settings_617):
    request, env_file, providers_file, fault_file = private_settings_617
    status, initial = request('GET')
    assert status == 200 and all(row['has_key'] is True for row in _saved_providers_617(initial).values())
    before = env_file.read_bytes(), providers_file.read_bytes()
    fault_file.write_text('env', encoding='ascii')
    result = request('PUT', payload={'revision': initial['revision'], 'providers': [_saved_providers_617(initial)[_B]]})
    assert (env_file.read_bytes(), providers_file.read_bytes()) == before
    assert request('GET') == (200, initial)
    assert result == (500, {'detail': '无法删除本机保存的服务商密钥，服务商设置未保存。'})


@pytest.mark.parametrize('private_settings_617', ['shared-slot'], indirect=True)
def test_removing_one_alias_preserves_the_retained_providers_shared_slot(private_settings_617):
    request, env_file, _, _ = private_settings_617
    status, initial = request('GET')
    alias = _A.replace('-', '_')
    rows = _saved_providers_617(initial)
    assert status == 200 and rows[_A]['has_key'] and rows[alias]['has_key']
    before = env_file.read_bytes()
    status, result = request('PUT', payload={'revision': initial['revision'], 'providers': [rows[_B], rows[alias]]})
    assert status == 200 and result['revision'] != initial['revision']
    remaining = _saved_providers_617(result)
    assert set(remaining) == {_B, alias}
    assert remaining[alias]['has_key'] is True, 'a remaining provider still owns this same-origin slot'
    assert env_file.read_bytes() == before


def test_failed_provider_publication_does_not_restore_the_removed_key(private_settings_617):
    request, env_file, providers_file, fault_file = private_settings_617
    status, initial = request('GET')
    assert status == 200 and _saved_providers_617(initial)[_A]['has_key']
    before, b_lines = providers_file.read_bytes(), _credential_slots_617(env_file, _B_SLOT)
    fault_file.write_text('providers', encoding='ascii')
    payload = {'revision': initial['revision'], 'providers': [_saved_providers_617(initial)[_B]]}
    result = request('PUT', payload=payload)
    assert providers_file.read_bytes() == before
    assert not _credential_slots_617(env_file, _A_SLOT)
    assert _credential_slots_617(env_file, _B_SLOT) == b_lines
    status, failed = request('GET')
    assert status == 200 and failed['revision'] == initial['revision']
    assert _saved_providers_617(failed)[_A]['has_key'] is False
    assert result == (500, {'detail': '本机密钥已清除，但无法保存服务商设置，请重试保存。'})
    fault_file.unlink()
    status, saved = request('PUT', payload=payload)
    assert status == 200 and set(_saved_providers_617(saved)) == {_B}


@pytest.mark.parametrize('private_settings_617', ['duplicate-wallet'], indirect=True)
def test_removing_duplicate_provider_rows_erases_the_old_wallet_slot(private_settings_617):
    request, env_file, _, _ = private_settings_617
    status, initial = request('GET')
    assert status == 200 and [p['id'] for p in initial['providers']].count(_A) == 2
    assert _credential_slots_617(env_file, _WALLET_SLOT) == [_WALLET_SLOT + b'=' + _WALLET_KEY + b'\n']
    b_lines = _credential_slots_617(env_file, _B_SLOT)
    status, saved = request('PUT', payload={'revision': initial['revision'], 'providers': [_saved_providers_617(initial)[_B]]})
    assert status == 200 and set(_saved_providers_617(saved)) == {_B}
    assert not _credential_slots_617(env_file, _WALLET_SLOT), 'removed legacy row owns the unshared wallet slot'
    assert not _credential_slots_617(env_file, _A_SLOT)
    assert _credential_slots_617(env_file, _B_SLOT) == b_lines


@pytest.mark.parametrize('private_settings_617', ['conflicting-slot'], indirect=True)
def test_failed_origin_clear_reports_that_deletion_was_not_saved(private_settings_617):
    request, env_file, providers_file, fault_file = private_settings_617
    status, initial = request('GET')
    alias = _A.replace('-', '_')
    rows = _saved_providers_617(initial)
    assert status == 200 and set(rows) == {_A, _B, alias}
    before = env_file.read_bytes(), providers_file.read_bytes()
    fault_file.write_text('env', encoding='ascii')
    result = request('PUT', payload={'revision': initial['revision'], 'providers': [rows[_B], rows[alias]]})
    assert (env_file.read_bytes(), providers_file.read_bytes()) == before
    assert request('GET') == (200, initial)
    assert result == (500, {'detail': '无法删除本机保存的服务商密钥，服务商设置未保存。'})


def test_replacement_fault_reports_that_removal_already_committed(private_settings_617):
    request, env_file, _, fault_file = private_settings_617
    status, initial = request('GET')
    assert status == 200
    b_lines = _credential_slots_617(env_file, _B_SLOT)
    fault_file.write_text('published-env', encoding='ascii')
    keep = dict(_saved_providers_617(initial)[_B], api_key=_REPLACEMENT_KEY)
    result = request('PUT', payload={'revision': initial['revision'], 'providers': [keep]})
    status, saved = request('GET')
    assert status == 200 and saved['revision'] != initial['revision']
    assert set(_saved_providers_617(saved)) == {_B}
    assert result == (500, {'detail': '平台删除已保存，但未能完成其余设置，请重新加载后再试。'})
    assert not _credential_slots_617(env_file, _A_SLOT)
    assert _credential_slots_617(env_file, _B_SLOT) == b_lines
