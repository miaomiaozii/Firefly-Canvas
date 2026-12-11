"""#746: the full-pytest runner refuses to start on a nearly full disk and reclaims interrupted scratch."""
from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import time
import types
from pathlib import Path

import pytest

from tools import fullpytest_par as fp
from tools import process_tree

GIB = 2 ** 30
ENV = 'FIREFLY_FULLPYTEST_MIN_FREE_GB'
OWNER = 'fullpytest-owner.json'
# Windows PIDs are multiples of four and POSIX pid_max is far lower: nothing runs as this PID.
VANISHED_PID = 2 ** 31 - 4
DAY = 24 * 3600
RUN_SUITE = fp.run_suite
# Callers branch on this number (docs/agents/navigation-index.md); 3 collided with #694's tools/tia codes.
LOW_DISK = 75


@pytest.fixture
def runner(tmp_path, monkeypatch):
    """A runnable `_fullpytest_main` whose suite execution is replaced by a recorder."""
    tree = tmp_path / 'tree'
    tree.mkdir()
    output = tmp_path / 'out'
    output.mkdir()
    system_temp = tmp_path / 'system-temp'
    system_temp.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(system_temp))
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(fp, 'test_files', lambda *args: ['tests/test_probe.py'])
    calls = []

    def run_suite(args, tree_arg, output_arg, *rest):
        calls.append(output_arg)
        return 0

    monkeypatch.setattr(fp, 'run_suite', run_suite)

    def main(*extra, label='run'):
        return fp._fullpytest_main([str(tree), label, '--output-dir', str(output), *extra])

    return types.SimpleNamespace(tree=tree, output=output, temp=system_temp, calls=calls, main=main)


def fake_free_space(monkeypatch, free_by_root, default=500 * GIB):
    def disk_usage(path):
        resolved = Path(path).resolve()
        free = next((value for root, value in free_by_root.items()
                     if resolved == root.resolve() or root.resolve() in resolved.parents), default)
        return types.SimpleNamespace(total=1000 * GIB, used=1000 * GIB - free, free=free)

    monkeypatch.setattr(shutil, 'disk_usage', disk_usage)


def test_low_output_drive_refuses_before_creating_the_run(runner, monkeypatch, capsys):
    fake_free_space(monkeypatch, {runner.output: int(1.7 * GIB)})

    rc = runner.main()

    assert rc == LOW_DISK
    assert runner.calls == []
    assert getattr(fp, 'EXIT_LOW_DISK', None) == rc
    # The runner exits 0 clean, 1 red, 2 incomplete or usage error; a shard may report pytest's own codes or 124.
    assert rc not in {*map(int, pytest.ExitCode), 124}
    assert not (runner.output / 'run').exists()
    message = capsys.readouterr().err
    assert Path(runner.output).anchor in message
    assert str(runner.output) in message
    assert '1.7 GiB free' in message and '10.0 GiB required' in message


def test_low_temp_drive_refuses_and_names_the_temp_directory(runner, monkeypatch, capsys):
    fake_free_space(monkeypatch, {runner.temp: 2 * GIB})

    assert runner.main() == LOW_DISK
    assert runner.calls == []
    message = capsys.readouterr().err
    assert str(runner.temp) in message and '2.0 GiB free' in message
    assert str(runner.output) not in message


def test_threshold_comes_from_cli_then_environment_then_ten_gib(runner, monkeypatch):
    fake_free_space(monkeypatch, {}, default=5 * GIB)

    assert runner.main(label='default') == LOW_DISK
    assert runner.main('--min-free-gb', '4', label='cli-lower') == 0
    monkeypatch.setenv(ENV, '4')
    assert runner.main(label='env-lower') == 0
    assert runner.main('--min-free-gb', '6', label='cli-wins') == LOW_DISK
    assert [path.name for path in runner.calls] == ['cli-lower', 'env-lower']


@pytest.mark.parametrize('value', ['ten', '-1', 'nan', 'inf'])
def test_invalid_threshold_is_a_usage_error(runner, monkeypatch, value):
    fake_free_space(monkeypatch, {}, default=500 * GIB)
    monkeypatch.setenv(ENV, value)

    with pytest.raises(SystemExit) as raised:
        runner.main()
    assert raised.value.code == 2
    assert runner.calls == []


def make_work_dir(parent: Path, name: str, *, owner: object = None, age: float = 0.0) -> Path:
    work = parent / name
    (work / 'run-s0' / 'pytest').mkdir(parents=True)
    (work / 'run-s0' / 'pytest' / 'blob.bin').write_bytes(b'x' * 4096)
    (work / 'proxy-events.jsonl').write_text('', encoding='utf-8')
    if owner is not None:
        (work / OWNER).write_text(owner if isinstance(owner, str) else json.dumps(owner), encoding='utf-8')
    if age:
        stamp = time.time() - age
        for path in [*work.iterdir(), work]:
            os.utime(path, (stamp, stamp))
    return work


def test_startup_reclaims_only_interrupted_work_dirs_of_the_same_output_dir(runner, monkeypatch, capsys):
    assert not process_tree.process_alive(VANISHED_PID)
    host = socket.gethostname()
    out = runner.output
    for label in ('dead', 'reused', 'legacy', 'fresh', 'broken', 'elsewhere'):
        (out / label).mkdir()
    dead = make_work_dir(out / 'dead', 'work-dead0001', owner={'pid': VANISHED_PID, 'started': 1.0, 'host': host})
    # The live PID belongs to a later process: the recorded creation time is what tells them apart.
    reused = make_work_dir(out / 'reused', 'work-reuse001', owner={'pid': os.getpid(), 'started': 1.0, 'host': host})
    legacy = make_work_dir(out / 'legacy', 'work-legacy01', age=DAY + 3600)
    fresh = make_work_dir(out / 'fresh', 'work-fresh001', age=DAY - 3600)
    broken = make_work_dir(out / 'broken', 'work-broken01', owner='{not json')
    elsewhere = make_work_dir(out / 'elsewhere', 'work-other001',
                              owner={'pid': VANISHED_PID, 'started': 1.0, 'host': host + '-other'})
    evidence = [out / 'legacy' / 'legacy.json', out / 'legacy' / 'legacy-s0.log', out / 'legacy' / 'work-notadir']
    for path in evidence:
        path.write_text('evidence', encoding='utf-8')
    # `work-label01` is a run label; tempfile never makes a 9-character suffix.
    lookalikes = [out / 'legacy' / 'workspace', out / 'legacy' / 'work-legacy012', out / 'work-label01']
    for path in lookalikes:
        path.mkdir()
        (path / 'kept.txt').write_text('kept', encoding='utf-8')
    stamp = time.time() - 3 * DAY
    for path in [*evidence, *lookalikes]:
        os.utime(path, (stamp, stamp))
    elsewhere_root = runner.output.parent / 'other-output' / 'old'
    elsewhere_root.mkdir(parents=True)
    foreign = make_work_dir(elsewhere_root, 'work-foreign1', age=3 * DAY)
    fake_free_space(monkeypatch, {}, default=500 * GIB)

    assert runner.main(label='now') == 0

    assert not dead.exists() and not reused.exists() and not legacy.exists()
    assert fresh.is_dir() and broken.is_dir() and elsewhere.is_dir() and foreign.is_dir()
    assert all(path.is_file() for path in evidence)
    assert all((path / 'kept.txt').is_file() for path in lookalikes)
    err = capsys.readouterr().err
    for path in (dead, reused, legacy):
        assert str(path) in err


def test_reclaim_runs_before_the_free_space_check(runner, monkeypatch):
    (runner.output / 'dead').mkdir()
    dead = make_work_dir(runner.output / 'dead', 'work-dead0002',
                         owner={'pid': VANISHED_PID, 'started': 1.0, 'host': socket.gethostname()})
    fake_free_space(monkeypatch, {runner.output: 1 * GIB})

    assert runner.main() == LOW_DISK
    assert not dead.exists()


class _NoProxy:
    url = 'http://127.0.0.1:9'

    def __init__(self, events):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_running_suite_claims_its_work_dir_and_a_concurrent_start_keeps_it(runner, monkeypatch):
    monkeypatch.setenv(ENV, '0')
    monkeypatch.setattr(fp, 'run_suite', RUN_SUITE)
    monkeypatch.setattr(fp.gate, 'BrowserDenyProxy', _NoProxy)
    seen = {}

    def run_workers(tree, output, scratch, proxy_url, groups, limit, **kwargs):
        seen['owner'] = json.loads((scratch / OWNER).read_text(encoding='utf-8'))
        # Even when everything in it looks days old, a live owner keeps its work dir.
        stamp = time.time() - 3 * DAY
        for path in [*scratch.iterdir(), scratch]:
            os.utime(path, (stamp, stamp))
        monkeypatch.setattr(fp, 'run_suite', lambda *args: 0)
        seen['second'] = runner.main(label='second')
        seen['kept'] = scratch.is_dir()
        return {}

    monkeypatch.setattr(fp, 'run_workers', run_workers)

    assert runner.main(label='first') == 2  # every shard is reported incomplete
    assert seen['owner']['pid'] == os.getpid()
    assert seen['owner']['started'] == pytest.approx(process_tree.process_creation_time(os.getpid()) or seen['owner']['started'])
    assert seen['owner']['host'] == socket.gethostname()
    assert seen['second'] == 0 and seen['kept'] is True
    assert not list((runner.output / 'first').glob('work-*'))
