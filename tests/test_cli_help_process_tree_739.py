import asyncio
import sys

import pytest

import main
from tests.cli_cmd_process_tree import STUB, cmd_process_tree
from tests.test_cli_status_696 import cli_status_client_696

HELP_ROUTES = {
    'codex': ('/api/codex/help', 'codex_cli_executable'),
    'gemini': ('/api/gemini-cli/help', 'gemini_cli_executable'),
}


def help_timeout_shrunk_739(monkeypatch):
    # The routes hard-code 20 s; record that request, then fire after 0.2 s so the test stays fast.
    real_wait_for = asyncio.wait_for
    requested = []

    def wait_for(awaitable, timeout=None):
        if timeout == 20:
            requested.append(timeout)
            timeout = 0.2
        return real_wait_for(awaitable, timeout)

    monkeypatch.setattr(asyncio, 'wait_for', wait_for)
    return requested


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows CLI batch wrapper')
# All three failures end in run_cli_status_command; the routes only need to prove they are wired to it,
# so each failure runs on one route and the timeout (the reported symptom) runs on both.
@pytest.mark.parametrize(('route', 'failure'), [
    ('codex', 'timeout'),
    ('gemini', 'timeout'),
    ('codex', 'cancel'),
    ('gemini', 'error'),
])
def test_help_route_reaps_owned_cmd_tree_739(monkeypatch, tmp_path, route, failure):
    path, executable = HELP_ROUTES[route]
    monkeypatch.setattr(main, executable, lambda: str(STUB))
    requested = help_timeout_shrunk_739(monkeypatch) if failure == 'timeout' else None

    async def check():
        async with cmd_process_tree(monkeypatch, tmp_path) as tree:
            if failure == 'error':
                spawn_tree = asyncio.create_subprocess_exec

                async def spawn_with_broken_pipe(*args, **kwargs):
                    proc = await spawn_tree(*args, **kwargs)

                    async def communicate():
                        raise RuntimeError('pipe read failed')

                    proc.communicate = communicate
                    return proc

                monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn_with_broken_pipe)
            async with cli_status_client_696() as client:
                request = client.post(path, json={'command': ''})
                if failure == 'timeout':
                    with pytest.raises(TimeoutError):
                        await request
                elif failure == 'error':
                    with pytest.raises(RuntimeError, match='pipe read failed'):
                        await request
                else:
                    task = asyncio.create_task(request)
                    await asyncio.wait_for(tree.ready.wait(), 5)
                    await asyncio.sleep(0.1)  # let the route reach its communicate() wait
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            await tree.assert_reaped()

    asyncio.run(check())
    assert requested == ([20] if failure == 'timeout' else None)


@pytest.mark.parametrize(('path', 'core', 'cli'), [
    ('/api/codex/status', 'codex_status_core', 'codex'),
    ('/api/gemini-cli/status', 'gemini_cli_status_core', 'gemini'),
])
def test_cli_status_probe_failure_log_names_cli_and_error_type_739(monkeypatch, caplog, path, core, cli):
    diagnostic = 'private executable path from failed probe'

    async def failing_probe():
        raise OSError(diagnostic)

    monkeypatch.setattr(main, core, failing_probe)

    async def check():
        async with cli_status_client_696() as client:
            return await client.get(path)

    response = asyncio.run(check())

    assert response.json()['probe_status'] == 'error'
    records = [record for record in caplog.records if record.name == 'app.services.cli_status']
    assert [record.getMessage() for record in records] == [f'CLI status probe failed (cli={cli}, error=OSError)']
    assert records[0].levelname == 'WARNING' and records[0].exc_info is None
    assert diagnostic not in caplog.text
