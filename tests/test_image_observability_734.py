import asyncio
import json
import logging
import re
import threading
from datetime import datetime

import httpcore
import httpx
import pytest

import firefly_diagnostics as diagnostics
from app.services import image_transport
from tests.test_image_transport_493 import Stream, backend_for, response_bytes
from tests.test_project_image_failures_490 import http_failure, library, worker  # noqa: F401


@pytest.mark.parametrize('count, fails', [(1, False), (2, False), (2, True)])
def test_689_only_terminal_write_reports_generation_result(worker, tmp_path, monkeypatch, count, fails):
    monkeypatch.setenv('FIREFLY_RUNTIME_ROOT', str(tmp_path))
    outcomes = ['success'] * count
    if fails:
        outcomes[-1] = http_failure()
    state = asyncio.run(worker.run(outcomes))

    events = [(row['event'], row.get('provider_id')) for row in diagnostics.read_events()
              if row.get('task_id') == state.task_id and row['event'] in ('generation.succeeded', 'generation.failed')]
    assert events == [('generation.failed' if fails else 'generation.succeeded', 'offline-490')]


def _candidate_wire_734(status):
    async def generate(index, image):
        wire = response_bytes(b'ok', status) if status else httpcore.ReadTimeout('private-timeout')
        async with image_transport.create_image_transport_client(trust_env=False) as client:
            backend_for(client, [Stream([wire])])
            request = client.build_request('POST', 'http://fixture.invalid/upload?sig=private-link',
                                           headers={'Authorization': 'Bearer private-key'}, content=b'abc')
            response = await client._send_single_request(request)
            await response.aread()
            response.raise_for_status()
            image_transport.record_image_decode(response, 'base64', 1, 10)
        return image, {}
    return generate


@pytest.mark.parametrize('statuses', [(200,), (503, 524, None)])
def test_734_one_summary_per_candidate_and_one_row_per_attempt(worker, tmp_path, monkeypatch, caplog, statuses):
    monkeypatch.setenv('FIREFLY_RUNTIME_ROOT', str(tmp_path))
    caplog.set_level(logging.INFO, logger=library.logger.name)
    state = asyncio.run(worker.run([_candidate_wire_734(status) for status in statuses]))
    lines = sorted(line for line in caplog.messages if line.startswith(f'[gen-task {state.task_id}] candidate '))
    assert len(lines) == len(statuses)
    for slot, (line, status) in enumerate(zip(lines, statuses)):
        assert f"slot={slot} status={'success' if status == 200 else 'failed'} http={status or '-'} " in line
        assert re.search(r'elapsed=\d+ms bytes_up=3 bytes_down=' + ('2' if status else '-') + ' upstream_id=-', line)
    path, = diagnostics.log_dir().glob('image-transport.*.jsonl')
    data = path.read_text('utf-8')
    rows = sorted(map(json.loads, data.splitlines()), key=lambda row: row['slot'])
    assert [(r['task_id'], r['slot'], r['http'], r['error']) for r in rows] == [
        (state.task_id, i, status, None if status else 'ReadTimeout') for i, status in enumerate(statuses)]
    assert all(row['elapsed_ms'] >= 0 and row['attempt'] == 1 for row in rows)
    assert 'private-' not in data + str(lines)
    diagnostics.clear()
    assert not path.exists()


def test_734_daily_budget_retention_and_off_switch(tmp_path, monkeypatch):
    monkeypatch.delenv('FIREFLY_RUNTIME_ROOT', raising=False)
    row = {'ts': int(datetime(2025, 1, 2, 12).timestamp() * 1000), 'slot': 0}
    diagnostics.write_image_transport([row])
    monkeypatch.setenv('FIREFLY_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(diagnostics, 'IMAGE_TRANSPORT_DAY_BYTES', 45)
    monkeypatch.setattr(diagnostics, '_today', lambda: diagnostics.date(2025, 1, 2))
    diagnostics.write_image_transport([row, row])
    diagnostics.write_image_transport([row])
    first, = diagnostics.log_dir().glob('image-transport.*.jsonl')
    assert first.stat().st_size <= 45 and json.loads(first.read_bytes()) == row
    for days in (6, 7):
        monkeypatch.setattr(diagnostics, '_today', lambda: diagnostics.date(2025, 1, 2 + days))
        diagnostics.write_image_transport([dict(row, ts=row['ts'] + days * 86400000)])
        assert first.exists() == (days == 6)
    assert len(list(first.parent.glob('image-transport.*.jsonl'))) == 2


def test_734_telemetry_failure_does_not_fail_generation(worker, tmp_path, monkeypatch):
    monkeypatch.setenv('FIREFLY_RUNTIME_ROOT', str(tmp_path))
    writes = []
    loop_thread = threading.get_ident()

    def broken(rows):
        writes.append(threading.get_ident() != loop_thread)
        raise OSError('disk busy')

    monkeypatch.setattr(diagnostics, 'write_image_transport', broken)
    state = asyncio.run(worker.run([_candidate_wire_734(200)]))
    assert state.history['status'] == 'succeeded' and writes == [True]


@pytest.mark.parametrize('costs, expected', [
    ([0], 0), ([0.1, 0.2], 0.3), ([0.1, None], None),
    ([True], None), ([-1], None), (['private-key'], None), ([float('nan')], None),
])
def test_689_cost_sums_only_complete_receipted_slots(worker, costs, expected):
    async def result(index, image):
        key = f'runware-{index}'
        await library.IMAGE_POLL_RECEIPT.get()(key, {'id': 'offline-490'}, 'fixture',
                                              headers={}, soon_runware=True)
        return image, {'request_id': key, 'cost': costs[index]}

    state = asyncio.run(worker.run([result] * len(costs)))
    assert state.history['status'] == 'succeeded'
    record = state.history
    assert 'cost_unit' not in record and 'private-key' not in str(record)
    if expected is None:
        assert 'cost' not in record
    else:
        assert record['cost'] == expected and record['cost_channel'] == 'soon_runware'


def test_689_replayed_slot_does_not_double_count_or_trust_other_receipts():
    from app.services.soon_runware import RunwareCosts

    costs = RunwareCosts({'cost_channel': 'soon_runware', 'cost_by_slot': {'0': 0.1}}, 2)
    slot = {'soon_runware': True, 'task_id': 'first'}
    raw = {'request_id': 'first', 'cost': 0.1}
    costs.observe(0, slot, raw)
    costs.observe(1, dict(slot, task_id='second'), raw)
    assert 'cost' not in costs.fields()
    costs.observe(1, dict(slot, task_id='second'), {'request_id': 'second', 'cost': 0.2})
    assert costs.fields()['cost'] == 0.3


@pytest.mark.parametrize('key', ['https://fixture.invalid/?sig=private', 'sk-private', 'SK-private'])
def test_734_rejects_credential_shaped_upstream_ids(key):
    assert library._candidate_log_id({'task_id': key}) == '-'
