"""Activate test mode and isolate imports of the production app (#539).

Importing any test module enables test mode for the whole process. In test
mode app/services/write_guard refuses writes that target the repository's
real config files (API/.env, data/api_providers.json, ...), so a test that
forgets to redirect API_ENV_FILE / API_PROVIDERS_FILE fails loudly instead
of silently overwriting the user's API keys.
"""
import os
import tempfile
from pathlib import Path

os.environ['FIREFLY_TEST_MODE'] = '1'

# Quality gates and browser harnesses supply their own roots; keep #329's
# rejection of an explicitly isolated runtime with a missing project root.
if not os.environ.get('FIREFLY_RUNTIME_ROOT', '').strip():
    _test_storage = tempfile.TemporaryDirectory(prefix='firefly-tests-')
    _test_root = Path(_test_storage.name).resolve()
    for _env, _folder in (('FIREFLY_RUNTIME_ROOT', 'runtime'), ('FIREFLY_PROJECTS_ROOT', 'projects')):
        if not os.environ.get(_env, '').strip():
            _path = _test_root / _folder
            _path.mkdir()
            os.environ[_env] = str(_path)
