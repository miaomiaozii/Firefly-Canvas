"""#764: tests marked solo leave the parallel workers and run afterwards in one process of their own."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from tools import fullpytest_par as fp

ROOT = Path(__file__).resolve().parents[1]
TIA = ROOT / 'tools' / 'tia'
# As in tests/test_process_tree.py: a real worker installs its own sitecustomize, which a gate run cannot nest.
real_workers = pytest.mark.skipif(os.getenv('FIREFLY_QUALITY_GATE') == '1',
                                  reason='requires its own independent sitecustomize')

INI = '[pytest]\nmarkers =\n    solo: runs alone after the parallel workers\n'
# Every test leaves one ledger file named after its node ID; mode 'x' makes a second run of the same test red.
# A solo test is red unless every plain test has already finished, i.e. unless it runs after all the shards.
LEDGER = '''\
import hashlib
import json
import os
import unittest
from pathlib import Path

import pytest

RAN = Path(__file__).resolve().parents[1] / 'ran'
PLAIN = 3


def record(kind):
    nodeid = os.environ['PYTEST_CURRENT_TEST'].rsplit(' ', 1)[0]
    RAN.mkdir(exist_ok=True)
    with open(RAN / f'{kind}-{hashlib.sha256(nodeid.encode()).hexdigest()[:16]}', 'x', encoding='utf-8') as ledger:
        ledger.write(json.dumps({'nodeid': nodeid, 'pid': os.getpid(),
                                 'solo_env': os.environ.get('FIREFLY_QUALITY_GATE_FULLPYTEST_SOLO')}))
    if kind == 'solo':
        assert len(list(RAN.glob('plain-*'))) == PLAIN, 'a solo test ran before every plain test had finished'
'''
MIXED = LEDGER + '''

@pytest.mark.solo
def test_solo_function():
    record('solo')


def test_plain_function():
    record('plain')


@pytest.mark.solo
@pytest.mark.parametrize('case', ['a', 'b'])
def test_solo_cases(case):
    record('solo')


class TestPlainCase(unittest.TestCase):
    @pytest.mark.solo
    def test_solo_method(self):
        record('solo')

    def test_plain_method(self):
        record('plain')


@pytest.mark.solo
class TestSoloCase(unittest.TestCase):
    def test_first(self):
        record('solo')

    def test_second(self):
        record('solo')


def test_plain_last():
    record('plain')
'''
ALL_SOLO = LEDGER + '''
pytestmark = pytest.mark.solo


def test_first():
    record('solo')


def test_second():
    record('solo')
'''
MIXED_PATH, ALL_SOLO_PATH = 'tests/test_mixed.py', 'tests/test_all_solo.py'
SOLO = sorted([
    f'{MIXED_PATH}::test_solo_function', f'{MIXED_PATH}::test_solo_cases[a]', f'{MIXED_PATH}::test_solo_cases[b]',
    f'{MIXED_PATH}::TestPlainCase::test_solo_method', f'{MIXED_PATH}::TestSoloCase::test_first',
    f'{MIXED_PATH}::TestSoloCase::test_second', f'{ALL_SOLO_PATH}::test_first', f'{ALL_SOLO_PATH}::test_second',
])
PLAIN = sorted([f'{MIXED_PATH}::test_plain_function', f'{MIXED_PATH}::TestPlainCase::test_plain_method',
                f'{MIXED_PATH}::test_plain_last'])


def _solo764_tree(tmp_path: Path) -> Path:
    tree = tmp_path / 'tree'
    (tree / 'tests').mkdir(parents=True)
    (tree / 'pytest.ini').write_text(INI, encoding='utf-8')
    (tree / MIXED_PATH).write_text(MIXED, encoding='utf-8')
    (tree / ALL_SOLO_PATH).write_text(ALL_SOLO, encoding='utf-8')
    return tree


def _solo764_pytest(tree: Path, targets: list[str], plugins: list, *extra: str) -> int:
    # importlib mode caches tests.test_mixed in sys.modules: without dropping it, the next in-process run
    # would reuse the module of another tree and write its ledger there.
    before = set(sys.modules)
    try:
        return int(pytest.main([*targets, '-q', '-p', 'no:cacheprovider', '--import-mode=importlib',
                                f'--rootdir={tree}', '-c', str(tree / 'pytest.ini'),
                                f'--basetemp={tree.parent / "basetemp"}', *extra], plugins=plugins))
    finally:
        for name in set(sys.modules) - before:
            if not str(getattr(sys.modules[name], '__file__', None) or '').startswith(str(tree)):
                continue
            parent, _, child = name.rpartition('.')
            sys.modules.pop(name)
            if parent in sys.modules and getattr(sys.modules[parent], child, None) is not None:
                delattr(sys.modules[parent], child)


def _solo764_collected(tree: Path) -> list[str]:
    class Collected:
        nodeids: list[str] = []

        def pytest_collection_finish(self, session):
            Collected.nodeids = [item.nodeid for item in session.items]
    _solo764_pytest(tree, [str(tree / 'tests')], [Collected()], '--collect-only')
    return Collected.nodeids


def _solo764_args(**overrides) -> argparse.Namespace:
    values = dict(label='cells', limit=60, shards=2, no_rerun=False, baseline=None, match='', suite='nonagent')
    return argparse.Namespace(**{**values, **overrides})


@real_workers
def test_shards_leave_solo_tests_to_one_process_after_them_and_none_is_lost(tmp_path, monkeypatch):
    tree, output = _solo764_tree(tmp_path), tmp_path / 'out'
    output.mkdir()
    monkeypatch.chdir(tree)
    collected = _solo764_collected(tree)
    assert sorted(collected) == sorted(SOLO + PLAIN)

    assert fp.run_suite(_solo764_args(), tree, output, [ALL_SOLO_PATH, MIXED_PATH], {}, set()) == 0
    report = json.loads((output / 'cells.json').read_text(encoding='utf-8'))
    logs = '\n'.join(path.read_text(encoding='utf-8', errors='replace') for path in sorted(output.glob('*.log')))
    # Two shards, one file each: the all-solo file leaves its shard with nothing to run, which must still count.
    assert [shard['paths'] for shard in report['shards']] == [[ALL_SOLO_PATH], [MIXED_PATH]], logs
    assert [shard['incomplete'] for shard in report['shards']] == [None, None], logs
    assert report['solo']['nodeids'] == SOLO and report['solo']['incomplete'] is None, logs
    assert report['broken_shards'] == [] and report['failed'] == [], logs
    assert sum(shard['collected'] for shard in report['shards']) + report['solo']['collected'] == len(collected)
    ran = [json.loads(path.read_text(encoding='utf-8')) for path in (tree / 'ran').iterdir()]
    assert sorted(row['nodeid'] for row in ran) == sorted(collected), logs
    solo_pids = {row['pid'] for row in ran if row['nodeid'] in SOLO}
    assert len(solo_pids) == 1 and solo_pids.isdisjoint(row['pid'] for row in ran if row['nodeid'] in PLAIN)
    # Only the solo process tells the dependency probe to skip its audit hook.
    assert {row['nodeid']: row['solo_env'] for row in ran} == {**dict.fromkeys(PLAIN), **dict.fromkeys(SOLO, '1')}
    assert ' solo=8 ' in (output / 'cells.done').read_text(encoding='utf-8')
    assert (output / 'cells-solo.log').is_file()


def test_worker_takes_solo_tests_out_of_its_items_and_lists_them(tmp_path, monkeypatch):
    # In-process, so the plugin is exercised inside the gates too, where the real workers above are skipped.
    tree = _solo764_tree(tmp_path)
    monkeypatch.chdir(tree)
    listed = tmp_path / 'solo.txt'
    evidence = fp.PytestEvidence(tmp_path / 'failures.jsonl')
    rc = _solo764_pytest(tree, [str(tree / 'tests')], [evidence, fp._fullpytest_leave_solo(pytest, evidence, listed)])
    result = evidence.result(rc)
    assert rc == 0 and result['complete'], result
    assert sorted(result['solo']) == SOLO and sorted(fp.read_solo(listed)) == SOLO
    assert result['collected'] == len(PLAIN) and result['passed'] == PLAIN and result['deselected'] == 0

    only_solo = fp.PytestEvidence(tmp_path / 'failures-only.jsonl')
    rc = _solo764_pytest(tree, [str(tree / ALL_SOLO_PATH)],
                         [only_solo, fp._fullpytest_leave_solo(pytest, only_solo, tmp_path / 'only.txt')])
    assert rc == pytest.ExitCode.NO_TESTS_COLLECTED
    # _fullpytest_worker turns this exit into 0: everything was handed to the solo phase.
    assert only_solo.result(0)['complete'] and only_solo.result(0)['collected'] == 0


class _Solo764Proxy:
    url = 'http://127.0.0.1:9'

    def __init__(self, path):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _solo764_receipt(root: Path, output: Path, name: str, collected: int, failed=(), solo=()) -> None:
    root.mkdir(parents=True, exist_ok=True)
    receipt = {'complete': True, 'collected': collected, 'finished': collected, 'deselected': 0, 'failed': list(failed),
               'passed': [], 'xfailed': [], 'rc': int(bool(failed)), 'solo': list(solo)}
    (root / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    (root / 'failures.jsonl').write_text(''.join(json.dumps(nodeid) + '\n' for nodeid in failed), encoding='utf-8')
    if solo:
        (root / fp.SOLO_LIST).write_text(''.join(nodeid + '\n' for nodeid in solo), encoding='utf-8')
    (output / f'{name}.log').write_text(f'{len(failed)} failed, {collected - len(failed)} passed in 0.1s\n',
                                        encoding='utf-8')


def _solo764_suite(tmp_path: Path, monkeypatch, solo_end, shard_failed=(), **overrides):
    """Shard s1 hands over two solo tests; `solo_end(root, output, name, ids)` decides how the solo worker ends.

    Shard s0 fails `shard_failed`.
    """
    output = tmp_path / 'out'
    output.mkdir(parents=True)
    calls = []
    handed = [f'{MIXED_PATH}::test_solo_cases[b]', f'{MIXED_PATH}::test_solo_function']

    def run_workers(tree, output, scratch, proxy_url, groups, limit, *, rerun=False, bytecode=None, leave_solo=False,
                    solo=False):
        calls.append({'groups': dict(groups), 'limit': limit, 'leave_solo': leave_solo, 'rerun': rerun, 'solo': solo})
        done = {}
        for name, targets in groups.items():
            if name.endswith('-solo'):
                done[name] = solo_end(scratch / name, output, name, targets)
            else:
                _solo764_receipt(scratch / name, output, name, 2, solo=handed if name.endswith('-s1') else (),
                                 failed=shard_failed if name.endswith('-s0') else ())
                done[name] = {'rc': int(bool(shard_failed) and name.endswith('-s0')), 'seconds': 0.1, 'incomplete': None}
        return done

    monkeypatch.setattr(fp, 'run_workers', run_workers)
    monkeypatch.setattr(fp.gate, 'BrowserDenyProxy', _Solo764Proxy)
    code = fp.run_suite(_solo764_args(**overrides), tmp_path, output, ['tests/test_a.py', 'tests/test_b.py'], {}, set())
    return code, calls, json.loads((output / 'cells.json').read_text(encoding='utf-8')), output


def _solo764_green(root, output, name, ids):
    _solo764_receipt(root, output, name, len(ids))
    return {'rc': 0, 'seconds': 0.1, 'incomplete': None}


def test_solo_phase_runs_the_handed_over_ids_after_the_shards_under_the_same_limit(tmp_path, monkeypatch):
    code, calls, report, output = _solo764_suite(tmp_path, monkeypatch, _solo764_green, limit=37)
    assert code == 0
    assert [sorted(call['groups']) for call in calls] == [['cells-s0', 'cells-s1'], ['cells-solo']]
    assert [call['leave_solo'] for call in calls] == [True, False]
    assert [call['solo'] for call in calls] == [False, True]
    assert calls[1]['groups']['cells-solo'] == sorted([f'{MIXED_PATH}::test_solo_cases[b]',
                                                       f'{MIXED_PATH}::test_solo_function'])
    assert [call['limit'] for call in calls] == [37, 37]
    assert report['solo']['nodeids'] == calls[1]['groups']['cells-solo'] and report['solo']['collected'] == 2
    assert ' solo=2 ' in (output / 'cells.done').read_text(encoding='utf-8')


def test_red_solo_test_counts_like_a_shard_failure(tmp_path, monkeypatch):
    def red(root, output, name, ids):
        _solo764_receipt(root, output, name, len(ids), failed=[ids[0]])
        return {'rc': 1, 'seconds': 0.1, 'incomplete': None}

    code, _, report, output = _solo764_suite(tmp_path, monkeypatch, red, no_rerun=True)
    red_id = f'{MIXED_PATH}::test_solo_cases[b]'
    assert code == 1 and report['failed'] == [red_id] and report['new'] == [red_id]
    assert (output / 'cells.new').read_text(encoding='utf-8') == red_id + '\n'


def test_rerun_of_a_red_solo_test_is_also_marked_solo(tmp_path, monkeypatch):
    # Under the dependency probe's audit hook, the 500-node test is red even alone; its rerun skips the hook too.
    def red(root, output, name, ids):
        _solo764_receipt(root, output, name, len(ids), failed=[ids[0]])
        return {'rc': 1, 'seconds': 0.1, 'incomplete': None}

    _, calls, _, _ = _solo764_suite(tmp_path / 'solo', monkeypatch, red)
    assert [(sorted(call['groups']), call['rerun'], call['solo']) for call in calls][1:] == [
        (['cells-solo'], False, True), (['cells-rerun'], True, True)]

    plain_red = f'{MIXED_PATH}::test_plain_function'
    _, calls, _, _ = _solo764_suite(tmp_path / 'plain', monkeypatch, _solo764_green, shard_failed=[plain_red])
    assert [(sorted(call['groups']), call['rerun'], call['solo']) for call in calls][1:] == [
        (['cells-solo'], False, True), (['cells-rerun'], True, False)]


def test_solo_timeout_or_lost_solo_test_is_incomplete_not_green(tmp_path, monkeypatch):
    def timeout(root, output, name, ids):
        (output / f'{name}.log').write_text('', encoding='utf-8')
        return {'rc': 124, 'seconds': 37.0, 'incomplete': 'timeout'}

    code, _, report, _ = _solo764_suite(tmp_path / 'timeout', monkeypatch, timeout)
    assert code == 2 and report['broken_shards'] == ['solo'] and report['solo']['incomplete'] == 'timeout'

    def lost(root, output, name, ids):
        _solo764_receipt(root, output, name, len(ids) - 1)
        return {'rc': 0, 'seconds': 0.1, 'incomplete': None}

    code, _, report, _ = _solo764_suite(tmp_path / 'lost', monkeypatch, lost)
    assert code == 2 and report['broken_shards'] == ['solo']
    assert report['solo']['incomplete'] == 'collected 1 of 2 solo tests'


def _solo764_run_selected():
    # tools/tia 的脚本按同目录平铺导入：只在加载期间把目录放进 sys.path，别改同进程其他测试的导入路径。
    with mock.patch.object(sys, 'path', [str(TIA), str(ROOT / 'tools'), *sys.path]):
        spec = importlib.util.spec_from_file_location('tia764_run_selected', TIA / 'run_selected.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


RS = _solo764_run_selected()


def test_solo_marks_in_source_are_found_for_packing(tmp_path):
    (tmp_path / 'tests').mkdir()
    (tmp_path / 'tests/test_module.py').write_text('import pytest\npytestmark = [pytest.mark.slow, pytest.mark.solo]\n',
                                                   encoding='utf-8')
    (tmp_path / 'tests/test_members.py').write_text(
        'import pytest\nfrom pytest import mark\n\n\n'
        '@pytest.mark.solo\ndef test_function():\n    pass\n\n\n'
        '@mark.solo()\nclass TestWhole:\n    def test_a(self):\n        pass\n\n\n'
        'class TestSome:\n    @pytest.mark.solo\n    def test_marked(self):\n        pass\n\n'
        '    @pytest.mark.soloist\n    def test_other_mark(self):\n        pass\n\n\n'
        'def test_plain():\n    pass\n', encoding='utf-8')
    found = RS.solo_marked(tmp_path, ['tests/test_module.py::test_x', 'tests/test_members.py::test_plain',
                                      'tests/missing.py::test_y'])
    assert found == ['tests/test_members.py::test_function', 'tests/test_members.py::TestWhole',
                     'tests/test_members.py::TestSome::test_marked', 'tests/test_module.py']
    assert RS._under('tests/test_members.py::TestWhole::test_a', found)
    assert RS._under('tests/test_members.py::test_function[1]', found)
    assert not RS._under('tests/test_members.py::test_functional', found)


def _solo764_selected(tmp_path: Path, workers: int, collected_solo=None, instrument=False):
    """run_pytest with the worker processes replaced; w0 hands over one solo test when asked to."""
    solo_id = 'tests/test_store.py::StoreTests::test_budget'
    (tmp_path / 'tests').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'tests/test_store.py').write_text(
        'import pytest\nimport unittest\n\n\nclass StoreTests(unittest.TestCase):\n'
        '    @pytest.mark.solo\n    def test_budget(self):\n        pass\n\n    def test_plain(self):\n        pass\n',
        encoding='utf-8')
    nodeids = [solo_id, 'tests/test_store.py::StoreTests::test_plain', 'tests/test_a.py::test_a',
               'tests/test_b.py::test_b']
    seconds = {solo_id: 9.0, 'tests/test_store.py::StoreTests::test_plain': 1.0, 'tests/test_a.py::test_a': 1.0,
               'tests/test_b.py::test_b': 1.0}
    calls, packed = [], {}

    def run_workers(tree, output, scratch, proxy_url, groups, limit, *, rerun=False, bytecode=None, leave_solo=False,
                    solo=False):
        calls.append({'names': sorted(groups), 'leave_solo': leave_solo, 'groups': dict(groups), 'solo': solo})
        for name in groups:
            (scratch / name).mkdir(parents=True, exist_ok=True)
            listed = next(arg.split('=', 1)[1] for arg in groups[name] if arg.startswith('--tia-select='))
            if leave_solo and solo_id in Path(listed).read_text(encoding='utf-8').split():
                (scratch / name / RS.fpp.SOLO_LIST).write_text(solo_id + '\n', encoding='utf-8')
        return {name: {'rc': 0, 'seconds': 0.1, 'incomplete': None} for name in groups}

    def worker_result(name, output, scratch, execution):
        collected = (1 if collected_solo is None else collected_solo) if name == 'solo' else 1
        return {'rc': 0, 'failed': [], 'counts': {'passed': collected}, 'collected': collected,
                'incomplete': 'pytest did not attest complete execution'}

    def slots_for(nodeids, seconds, workers, isolate):
        packed.update(seconds)
        return original_slots(nodeids, seconds, workers, isolate)

    original_slots = RS.slots_for
    with mock.patch.object(RS.fpp, 'run_workers', run_workers), \
            mock.patch.object(RS.fpp, 'worker_result', worker_result), \
            mock.patch.object(RS.fpp.gate, 'BrowserDenyProxy', _Solo764Proxy), \
            mock.patch.object(RS, 'slots_for', slots_for):
        result = RS.run_pytest(tmp_path, tmp_path / 'out', nodeids, seconds, workers, tmp_path / 'pycache', 60.0,
                               instrument_run=instrument)
    return result, calls, packed, solo_id


def test_selected_solo_tests_run_after_the_parallel_workers(tmp_path):
    result, calls, packed, solo_id = _solo764_selected(tmp_path, 3)
    assert packed[solo_id] == 0.0 and packed['tests/test_a.py::test_a'] == 1.0
    assert len(calls) >= 2 and all(call['leave_solo'] for call in calls[:-1])
    assert calls[-1]['names'] == ['solo'] and not calls[-1]['leave_solo']
    assert [call['solo'] for call in calls] == [False] * (len(calls) - 1) + [True]
    assert (tmp_path / 'out/select-solo.txt').read_text(encoding='utf-8') == solo_id + '\n'
    # The worker receipts are always "incomplete" here (tia_select deselects); that alone must not break the run.
    assert result['rc'] == 0 and result['broken'] == []
    assert result['solo'] == {'nodeids': [solo_id], 'rc': 0, 'failed': [], 'seconds': 0.1, 'missing': None}
    assert 'solo' in result['worker_seconds']


def test_single_slot_runs_solo_tests_in_place(tmp_path):
    result, calls, _, _ = _solo764_selected(tmp_path, 1)
    assert [call['leave_solo'] for call in calls] == [False] and result['solo'] is None


def test_instrumented_single_slot_still_runs_solo_tests_in_their_own_process(tmp_path):
    # In place, the solo test would run under the probe's audit hook, which alone doubles its time.
    result, calls, _, solo_id = _solo764_selected(tmp_path, 1, instrument=True)
    assert [(call['names'], call['leave_solo'], call['solo']) for call in calls] == [
        (['w0'], True, False), (['solo'], False, True)]
    assert result['rc'] == 0 and result['solo']['nodeids'] == [solo_id]


def test_selected_solo_test_lost_in_the_solo_phase_is_broken(tmp_path):
    result, _, _, _ = _solo764_selected(tmp_path, 3, collected_solo=0)
    assert result['rc'] == 1 and result['broken'] == ['solo']
    assert result['solo']['missing'] == 'collected 0 of 1 solo tests'


# Project code inside the probed tree: every kind of read the probe records, plus writes it must not record.
PROBED_READER = '''\
import glob
import io
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def run():
    data = Path(__file__).resolve().parent / 'data'
    with open(data / 'a.txt', encoding='utf-8') as handle:
        handle.read()
    (data / 'b.json').read_text(encoding='utf-8')
    with io.open(str(data / 'c.txt'), 'rb') as handle:
        handle.read()
    os.close(os.open(data / 'd.txt', os.O_RDONLY))
    with open(file=data / 'e.txt', mode='r', encoding='utf-8') as handle:
        handle.read()
    with open(data / 'written.txt', 'w', encoding='utf-8') as handle:
        handle.write('x')
    os.close(os.open(data / 'created.txt', os.O_WRONLY | os.O_CREAT))
    os.listdir(data / 'listed')
    with os.scandir(data / 'scanned') as entries:
        list(entries)
    list((data / 'iterated').iterdir())
    glob.glob(str(data / 'globbed' / '*.txt'))
    list(os.walk(data / 'walked'))
    os.path.exists(data / 'missing.txt')
    sqlite3.connect(data / 'store.sqlite').close()
    subprocess.run([sys.executable, '-S', '-c', 'pass', str(data / 'argument.txt')], check=True)
'''
# Outside the tree, so the probe never takes it for the reader. Installs the probe the way the guard
# sitecustomize does, counting audit hooks on the way.
PROBE_RUNNER = '''\
import json
import os
import sys

guard, tree, solo = sys.argv[1:4]
os.environ['FIREFLY_QUALITY_GATE_FULLPYTEST_TREE'] = tree
os.environ.pop('FIREFLY_QUALITY_GATE_FULLPYTEST_SOLO', None)
if solo:
    os.environ['FIREFLY_QUALITY_GATE_FULLPYTEST_SOLO'] = solo
hooks = []
install = sys.addaudithook


def counting(hook):
    hooks.append(hook)
    install(hook)


sys.addaudithook = counting
sys.path[:0] = [guard, tree]
import tia_probe  # noqa: E402
import reader  # noqa: E402

tia_probe.push('item:case')
reader.run()
tia_probe.pop()
print(json.dumps({'hooks': len(hooks)}))
'''


def _solo764_probed(tmp_path: Path, solo: str) -> tuple[int, dict]:
    tree, run = tmp_path / 'tree', tmp_path / solo
    guard = run / 'guard'
    guard.mkdir(parents=True)
    (guard / 'tia_probe.py').write_bytes((TIA / 'probe.py').read_bytes())
    (run / 'runner.py').write_text(PROBE_RUNNER, encoding='utf-8')
    completed = subprocess.run([sys.executable, '-S', str(run / 'runner.py'), str(guard), str(tree), solo],
                               capture_output=True, text=True, encoding='utf-8', timeout=60, cwd=tree)
    assert completed.returncode == 0, completed.stderr
    recorded: dict[str, set] = {}
    for path in sorted((run / 'tia').glob('*.jsonl')):
        for line in path.read_text(encoding='utf-8').splitlines():
            row = json.loads(line)
            if row.get('ctx') == 'item:case':
                for kind, values in row.items():
                    if kind not in ('t', 'ctx'):
                        recorded.setdefault(kind, set()).update(map(json.dumps, values))
    return json.loads(completed.stdout)['hooks'], {kind: sorted(values) for kind, values in recorded.items()}


@pytest.mark.allow_child('python', reason='Run the copied probe with -S in a temporary tree, once with its audit hook and once in solo mode')
def test_solo_probe_records_the_same_dependencies_without_an_audit_hook(tmp_path):
    tree = tmp_path / 'tree'
    for name in ('a.txt', 'b.json', 'c.txt', 'd.txt', 'e.txt', 'argument.txt', 'listed/x.txt', 'scanned/x.txt',
                 'iterated/x.txt', 'globbed/x.txt', 'walked/inner/x.txt'):
        (tree / 'data' / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / 'data' / name).write_text('x', encoding='utf-8')
    (tree / 'reader.py').write_text(PROBED_READER, encoding='utf-8')
    hooks, audited = _solo764_probed(tmp_path, '')
    solo_hooks, wrapped = _solo764_probed(tmp_path, '1')
    assert (hooks, solo_hooks) == (1, 0)
    assert wrapped == audited
    read = {json.loads(value) for value in audited['r']}
    assert {f'data/{name}' for name in ('a.txt', 'b.json', 'c.txt', 'd.txt', 'e.txt', 'store.sqlite')} <= read
    assert not read & {'data/written.txt', 'data/created.txt'}
    assert {json.loads(value) for value in audited['d']} >= {
        f'data/{name}' for name in ('listed', 'scanned', 'iterated', 'globbed', 'walked', 'walked/inner')}
    assert json.dumps('data/argument.txt') in audited['a']
    assert json.dumps('data/a.txt\treader.py\trun') in audited['R']
