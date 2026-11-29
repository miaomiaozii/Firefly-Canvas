"""#539: tests must not use the installed project library by accident."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import firefly_projects


def test_test_mode_requires_an_explicit_default_library(monkeypatch):
    monkeypatch.setenv('FIREFLY_TEST_MODE', '1')
    monkeypatch.delenv('FIREFLY_PROJECTS_ROOT', raising=False)
    with pytest.raises(firefly_projects.ProjectStoreError, match='FIREFLY_TEST_MODE.*FIREFLY_PROJECTS_ROOT'):
        firefly_projects.default_projects_root()


@pytest.mark.parametrize('descendant', ['', 'nested-fixture'])
def test_test_mode_rejects_the_configured_real_library_before_mkdir(monkeypatch, tmp_path, descendant):
    real_root = tmp_path / 'installed-projects'
    monkeypatch.setattr(firefly_projects, 'DEFAULT_PROJECTS_ROOT', real_root, raising=False)
    monkeypatch.setenv('FIREFLY_TEST_MODE', '1')
    target = real_root / descendant
    monkeypatch.setenv('FIREFLY_PROJECTS_ROOT', str(target))
    with patch.object(Path, 'mkdir', side_effect=AssertionError('test reached mkdir in the installed library')):
        with pytest.raises(firefly_projects.ProjectStoreError, match='FIREFLY_TEST_MODE.*FIREFLY_PROJECTS_ROOT'):
            firefly_projects.ProjectStore()
        with pytest.raises(firefly_projects.ProjectStoreError, match='FIREFLY_TEST_MODE.*FIREFLY_PROJECTS_ROOT'):
            firefly_projects.ProjectStore(target)
    assert not real_root.exists()


def test_library_guard_leaves_non_test_default_and_explicit_library_supported(monkeypatch, tmp_path):
    installed = tmp_path / 'configured-library'
    monkeypatch.setattr(firefly_projects, 'DEFAULT_PROJECTS_ROOT', installed, raising=False)
    monkeypatch.delenv('FIREFLY_TEST_MODE', raising=False)
    monkeypatch.delenv('FIREFLY_PROJECTS_ROOT', raising=False)
    assert firefly_projects.default_projects_root() == installed
    with monkeypatch.context() as test:
        test.setenv('FIREFLY_TEST_MODE', '1')
        test.setenv('FIREFLY_PROJECTS_ROOT', str(tmp_path / 'isolated'))
        assert firefly_projects.default_projects_root() == tmp_path / 'isolated'


@pytest.mark.parametrize('preconfigured', [False, True])
def test_package_bootstrap_does_not_use_application_roots(tmp_path, preconfigured):
    env = dict(os.environ)
    for key in ('FIREFLY_RUNTIME_ROOT', 'FIREFLY_PROJECTS_ROOT', 'FIREFLY_TEST_MODE'):
        env.pop(key, None)
    env.update(TEMP=str(tmp_path), TMP=str(tmp_path), TMPDIR=str(tmp_path))
    if preconfigured:
        for key, name in (('FIREFLY_RUNTIME_ROOT', 'explicit-runtime'), ('FIREFLY_PROJECTS_ROOT', 'explicit-projects')):
            path = tmp_path / name
            path.mkdir()
            env[key] = str(path)
    result = subprocess.run([sys.executable, '-B', '-c', '''
import os
from pathlib import Path
import tests

root = Path(os.environ['TMP']).resolve()
runtime = Path(os.environ['FIREFLY_RUNTIME_ROOT']).resolve(strict=True)
projects = Path(os.environ['FIREFLY_PROJECTS_ROOT']).resolve(strict=True)
assert runtime.is_relative_to(root) and projects.is_relative_to(root) and runtime != projects
if os.environ['EXPLICIT_ROOTS'] == '1':
    assert runtime == root / 'explicit-runtime' and projects == root / 'explicit-projects'
import main
assert main.FIREFLY_PROJECT_STORE.root == projects
assert Path(main.API_ENV_FILE).is_relative_to(runtime)
main.FIREFLY_PROJECT_STORE.close()
'''], env=dict(env, EXPLICIT_ROOTS=str(int(preconfigured))), cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == (['explicit-projects', 'explicit-runtime'] if preconfigured else [])


def test_application_without_test_runtime_stops_before_config_initialization(tmp_path):
    env = dict(os.environ, FIREFLY_TEST_MODE='1', FIREFLY_PROJECTS_ROOT=str(tmp_path / 'projects'))
    env.pop('FIREFLY_RUNTIME_ROOT', None)
    result = subprocess.run([sys.executable, '-B', '-c', '''
import os
import sys

def block_writes(event, args):
    if event == 'os.mkdir' or (event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
        raise AssertionError('application reached filesystem writes without a test runtime')

sys.addaudithook(block_writes)
import main
'''], env=env, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'FIREFLY_TEST_MODE 下必须设置隔离的 FIREFLY_RUNTIME_ROOT' in result.stderr
    assert not list(tmp_path.iterdir())
