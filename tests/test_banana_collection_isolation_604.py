"""Collect Banana in a fresh interpreter before making a real Agent journal write."""
import os
from pathlib import Path
import subprocess
import sys


def test_banana_collection_preserves_agent_journal_store(tmp_path):
    # A fresh interpreter keeps unrelated pytest collection from masking the import order.
    repo = Path.cwd()
    env = dict(os.environ, FIREFLY_RUNTIME_ROOT=str(tmp_path / 'runtime'),
               FIREFLY_PROJECTS_ROOT=str(tmp_path / 'startup-projects'),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHONUTF8='1')
    env.pop('FIREFLY_MAIN_MODULE', None)
    env.pop('PYTEST_ADDOPTS', None)
    result = subprocess.run([sys.executable, '-B', '-c', '''
import json
import os
from pathlib import Path

import pytest
import tests
import main
from app.services.agent_host import AgentHostManager, AgentSession
from firefly_projects import ProjectStore

assert pytest.main(['--collect-only', '-q', '-p', 'no:cacheprovider',
                    'tests/test_banana_outpaint_request.py']) == 0
startup_store = main.FIREFLY_PROJECT_STORE
store = ProjectStore(Path(os.environ['FIREFLY_PROJECTS_ROOT']).parent / 'fixture-projects',
                     snapshot_delay=0)
try:
    with pytest.MonkeyPatch.context() as fixture:
        fixture.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        project = store.create_project('collection isolation fixture')['id']
        session = AgentSession(project_id=project, node_id='actor', agent_cli='pi')
        event = {'type': 'agent_start'}
        assert AgentHostManager()._persist_event(session, event), 'Agent journal missed its fixture Store after Banana collection'
        relative = Path(project) / 'agent-events' / 'actor.jsonl'
        records = (store.root / relative).read_text(encoding='utf-8').splitlines()
        assert len(records) == 1
        record = json.loads(records[0])
        assert record['project_id'] == project and record['node_id'] == 'actor'
        assert record['event']['type'] == 'agent_start'
        assert not (startup_store.root / relative).exists()
finally:
    store.close()
    startup_store.close()
'''], cwd=repo, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
