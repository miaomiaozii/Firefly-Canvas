"""#750: a test that fails on the rerun as its xfail mark declares is loadonly, not new."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

from tools import fullpytest_par as fp

ROOT = Path(__file__).resolve().parents[1]
PHASE = 'FIREFLY_750_PHASE'
CELLS = 'tests/test_cells.py'
# As in tests/test_process_tree.py: a real worker installs its own sitecustomize, which a gate run cannot nest.
real_workers = pytest.mark.skipif(os.getenv('FIREFLY_QUALITY_GATE') == '1',
                                  reason='requires its own independent sitecustomize')

# Every cell is red in the shard; FIREFLY_750_PHASE=rerun selects how it ends on the rerun.
CELL_SOURCE = '''\
import os

import pytest


class KnownGap(Exception):
    pass


RERUN = os.environ.get('FIREFLY_750_PHASE') == 'rerun'
declared = pytest.mark.xfail(strict=True, raises=KnownGap, reason='declared gap')


@declared
def test_back_to_declared_gap():
    raise KnownGap('declared') if RERUN else AssertionError('red only under load')


@declared
def test_xpass_on_rerun():
    assert RERUN, 'red only under load'


@declared
def test_other_exception_on_rerun():
    raise ValueError('not the declared gap') if RERUN else AssertionError('red only under load')


@declared
def test_still_failing():
    raise AssertionError('red every time')


def test_imperative_xfail_on_rerun():
    if RERUN:
        pytest.xfail('declared in the body, not by the mark')
    raise AssertionError('red only under load')


def test_passes_on_rerun():
    assert RERUN, 'red only under load'


@declared
def test_skipped_on_rerun():
    if RERUN:
        pytest.skip('resource busy on rerun')
    raise AssertionError('red only under load')


@pytest.fixture
def teardown_breaks():
    yield
    if RERUN:
        raise RuntimeError('teardown broke after the declared gap')


@declared
def test_gap_then_teardown_error(teardown_breaks):
    raise KnownGap('declared') if RERUN else AssertionError('red only under load')


@declared
def test_marked_but_xfailed_in_the_body():
    if RERUN:
        pytest.xfail('declared in the body of a marked test')
    raise AssertionError('red only under load')
'''
VERDICTS = {
    'test_back_to_declared_gap': 'loadonly',
    'test_passes_on_rerun': 'loadonly',
    'test_xpass_on_rerun': 'new',
    'test_other_exception_on_rerun': 'new',
    'test_still_failing': 'new',
    'test_imperative_xfail_on_rerun': 'new',
    'test_skipped_on_rerun': 'new',
    'test_gap_then_teardown_error': 'new',
    'test_marked_but_xfailed_in_the_body': 'new',
}
GAP = f'{CELLS}::test_back_to_declared_gap'


def _load_l2_full_750():
    with mock.patch.object(sys, 'path', [str(ROOT / 'tools' / 'tia'), str(ROOT / 'tools'), *sys.path]):
        spec = importlib.util.spec_from_file_location('l2_full_750', ROOT / 'tools' / 'tia' / 'l2_full.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class _NoBrowserProxy:
    url = 'http://127.0.0.1:9'

    def __init__(self, path):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def suite_args(label: str) -> argparse.Namespace:
    return argparse.Namespace(label=label, limit=60, shards=1, no_rerun=False, baseline=None, match='', suite='nonagent')


@real_workers
def test_rerun_back_to_the_declared_xfail_is_loadonly(tmp_path, monkeypatch):
    tree, output = tmp_path / 'tree', tmp_path / 'out'
    (tree / 'tests').mkdir(parents=True)
    (tree / CELLS).write_text(CELL_SOURCE, encoding='utf-8')
    output.mkdir()
    phase = {}
    run_workers = fp.run_workers
    environment = fp.gate.isolated_environment

    def phased(*args, rerun=False, **kwargs):
        phase['now'] = 'rerun' if rerun else 'shard'
        return run_workers(*args, rerun=rerun, **kwargs)

    monkeypatch.setattr(fp, 'run_workers', phased)
    # The gate passes only allow-listed variables to its workers.
    monkeypatch.setattr(fp.gate, 'isolated_environment', lambda *args: {**environment(*args), PHASE: phase['now']})

    assert fp.run_suite(suite_args('cells'), tree, output, [CELLS], {}, set()) == 1
    report = json.loads((output / 'cells.json').read_text(encoding='utf-8'))
    logs = '\n'.join(path.read_text(encoding='utf-8', errors='replace') for path in sorted(output.glob('*.log')))
    assert report['failed'] == sorted(f'{CELLS}::{name}' for name in VERDICTS), logs
    assert report['rerun']['incomplete'] is None, logs
    verdicts = {nodeid.split('::')[1]: kind for kind in ('loadonly', 'new') for nodeid in report[kind]}
    assert verdicts == VERDICTS, logs
    assert report['rerun']['xfailed'] == [GAP]
    assert (output / 'cells.loadonly').read_text(encoding='utf-8').splitlines() == report['loadonly']


def test_only_the_marks_verdict_records_the_declared_gap(tmp_path, monkeypatch):
    # In-process, so the hook is exercised inside the gates too, where the real workers above are skipped.
    cells = tmp_path / 'test_cells_750.py'
    cells.write_text(CELL_SOURCE, encoding='utf-8')
    (tmp_path / 'pytest.ini').write_text('[pytest]\n', encoding='utf-8')
    monkeypatch.setenv(PHASE, 'rerun')
    evidence = fp.PytestEvidence(tmp_path / 'failures.jsonl')
    rc = pytest.main([str(cells), '-q', '-p', 'no:cacheprovider', '--import-mode=importlib', f'--rootdir={tmp_path}',
                      '-c', str(tmp_path / 'pytest.ini'), f'--basetemp={tmp_path / "basetemp"}'],
                     plugins=[evidence, fp._fullpytest_expected_xfail(pytest, evidence)])
    result = evidence.result(int(rc))
    ended = {kind: sorted(nodeid.split('::')[1] for nodeid in result[kind]) for kind in ('xfailed', 'passed', 'failed')}
    assert ended == {
        'xfailed': ['test_back_to_declared_gap'],
        'passed': ['test_passes_on_rerun'],
        'failed': ['test_gap_then_teardown_error', 'test_other_exception_on_rerun', 'test_still_failing',
                   'test_xpass_on_rerun'],
    }, result
    assert result['complete'] and result['finished'] == len(VERDICTS), result


def write_receipt(output: Path, scratch: Path, name: str, receipt: dict, summary: str) -> dict:
    """What a worker leaves behind, as `fullpytest_par.worker_result` reads it."""
    receipt = {'complete': True, 'collected': 3, 'finished': 3, 'deselected': 0, 'passed': [], 'xfailed': [], **receipt}
    receipt['rc'] = int(bool(receipt['failed']))
    (scratch / name).mkdir()
    (scratch / name / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    (scratch / name / 'failures.jsonl').write_text(
        ''.join(json.dumps(nodeid) + '\n' for nodeid in receipt['failed']), encoding='utf-8')
    (output / f'{name}.log').write_text(f'{summary}\n', encoding='utf-8')
    return {'rc': receipt['rc'], 'seconds': 0.1, 'incomplete': None}


def test_alone_run_back_to_the_declared_xfail_is_not_red(tmp_path, monkeypatch):
    # The alone run is the rerun's worker on one node (real above); a third real worker would cost ~2 s.
    l2 = _load_l2_full_750()
    fpp = l2.run_selected.fpp

    def run_workers(tree, output, scratch, proxy_url, groups, limit, **kwargs):
        return {name: write_receipt(output, scratch, name, {'collected': 1, 'finished': 1, 'failed': [], 'xfailed': [GAP]},
                                    '1 xfailed in 0.10s') for name in groups}

    monkeypatch.setattr(fpp, 'run_workers', run_workers)
    monkeypatch.setattr(fpp.gate, 'BrowserDenyProxy', _NoBrowserProxy)
    monkeypatch.setattr(l2, 'store_dir', lambda tree: tmp_path / 'store')

    alone = l2.rerun_alone(tmp_path, tmp_path, [GAP])
    assert alone[GAP]['red'] is False, alone
    clean = {'rc': 0, 'new': [], 'loadonly': [], 'broken': [], 'policy_violation': False}
    decision = l2.l2_decision({'nonagent': {**clean, 'rc': 1, 'loadonly': [GAP]}, 'agent': clean}, {}, alone=alone)
    assert decision['install'] and decision['loadonly'] == [GAP] and decision['red_alone'] == [], decision


def test_rerun_receipt_of_an_expected_xfail_counts_as_recovered(tmp_path, monkeypatch):
    # Runs inside the gates too, where the real-worker cases above are skipped.
    xpass, plain = f'{CELLS}::test_xpass_on_rerun', f'{CELLS}::test_passes_on_rerun'
    receipts = {'cells-s0': {'failed': [GAP, xpass, plain]},
                'cells-rerun': {'failed': [xpass], 'passed': [plain], 'xfailed': [GAP]}}

    def run_workers(tree, output, scratch, proxy_url, groups, limit, **kwargs):
        return {name: write_receipt(output, scratch, name, receipts[name], '') for name in groups}

    monkeypatch.setattr(fp, 'run_workers', run_workers)
    monkeypatch.setattr(fp.gate, 'BrowserDenyProxy', _NoBrowserProxy)
    assert fp.run_suite(suite_args('cells'), tmp_path, tmp_path, [CELLS], {}, set()) == 1
    report = json.loads((tmp_path / 'cells.json').read_text(encoding='utf-8'))
    assert (report['loadonly'], report['new']) == (sorted([GAP, plain]), [xpass])
