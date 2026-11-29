"""Activate test mode and isolate imports of the production app (#539)."""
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
