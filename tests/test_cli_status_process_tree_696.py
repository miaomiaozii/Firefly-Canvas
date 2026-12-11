import asyncio
import sys
from types import SimpleNamespace

import pytest

from app.services.cli_status import read_cli_status, run_cli_status_command
from tests.cli_cmd_process_tree import STUB, cmd_process_tree


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows CLI batch wrapper')
@pytest.mark.slow
def test_cli_status_timeout_reaps_cmd_grandchild(monkeypatch, tmp_path):
    async def check():
        async with cmd_process_tree(monkeypatch, tmp_path) as tree:
            with pytest.raises(TimeoutError):
                await run_cli_status_command(str(STUB), timeout=0.1)
            await tree.assert_reaped()

    asyncio.run(check())


def test_cli_status_probe_failure_warns_without_exception_diagnostics(caplog):
    app = SimpleNamespace(state=SimpleNamespace())
    diagnostic = 'private executable path from failed probe'

    async def probe():
        raise OSError(diagnostic)

    result = asyncio.run(read_cli_status(app, 'codex', probe))

    assert result == {'probe_status': 'error', 'message': 'CLI 状态检查失败。', 'last_checked': None}
    warnings = [record for record in caplog.records if record.name == 'app.services.cli_status']
    assert [record.levelname for record in warnings] == ['WARNING']
    assert diagnostic not in caplog.text
    assert warnings[0].exc_info is None
