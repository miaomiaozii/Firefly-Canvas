#!/usr/bin/env python3
"""Run a sharded full pytest from an ordinary shell (not inside a quality gate).

    python -B tools/fullpytest_par.py <worktree> <label> --output-dir <directory>
    python -B tools/fullpytest_par.py --seed <log> [<log> ...] --output-dir <directory>

Each run owns a new <directory>/<label>/, with <label>-s<N>.log, optional
<label>-solo.log and <label>-rerun.log, and <label>.{failed,new,loadonly,json,done}.
Tests marked ``solo`` (absolute wall-clock budgets, #764) are left out of the
shards and run after all of them in one process of their own, under the same
--limit; their results count like any shard's. The .failed
list is the raw first-pass failure IDs; .new holds non-baseline failures not
shown to recover on the diagnostic serial rerun (or all candidates with --no-rerun).
.loadonly holds candidates that passed on rerun, or failed there as their xfail
mark judges it (any `raises` it names matched; strict is not required; #750).
An explicitly supplied --baseline only affects classification, never the
verdict. The default is empty.
Exit and .done status: 0 clean, 1 failures or policy violations, 2 incomplete.
No .done means no verdict. Treat test logs as private run evidence.

Before a run starts, interrupted runs' <directory>/*/work-* scratch is removed
and exit 75 (no .done) refuses to start while the output or system temp volume
has less than --min-free-gb (or FIREFLY_FULLPYTEST_MIN_FREE_GB, default 10) free.

The quality-gate envelope supplies per-worker private runtime, project, home
and temp roots, Python socket/DNS and subprocess hooks, a Node preload for
supported tool launches, and a loopback deny proxy for supported browser
launches. Reviewed function-level ``allow_child`` marks authorize a narrow
native launch for one test (including its fixture setup and teardown). Every
use is reported; Python and Node hooks do not control native code's sockets.
This is not an OS firewall or a filesystem sandbox. Tests run the supplied
worktree (including local edits to tracked files).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath

if __package__:
    from firefly_json_io import write_json_atomic
    from tools.process_tree import ProcessJob, kill_process_tree
    from tools import disk_guard, quality_gate as gate
else:
    from process_tree import ProcessJob, kill_process_tree
    import disk_guard
    import quality_gate as gate

    # Import the writer from this runner's checkout without changing pytest's
    # import precedence when the target is a different checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from firefly_json_io import write_json_atomic
    finally:
        sys.path.pop(0)


DURATIONS = Path(__file__).with_name('fullpytest_durations.json')
# #746: sysexits' EX_TEMPFAIL, i.e. free space and retry. Not 3: that is pytest's INTERNAL_ERROR and
# #694's EXIT_FULL / EXIT_REFUSED in tools/tia; shards also report pytest's 0-5 and 124 on timeout.
EXIT_LOW_DISK = 75
MIN_FREE_ENV = 'FIREFLY_FULLPYTEST_MIN_FREE_GB'
# #746: 12-11 a run on a 1.7 GiB-free D: died of ENOSPC mid-run. Sampled at 2 s on the review-1212b
# acceptance run: one suite peaks at ~1.3 GiB (work-* 1.17 / 1.29 GiB, %TEMP% +0.69 / +0.00 GiB,
# largest drop in free space 1.24 / 1.34 GiB, non-Agent / Agent). 10 GiB leaves room for two full
# runs side by side plus env and source snapshots (300 MB+ each). A false refusal costs one
# cleanup; a full disk costs a whole run and false reds.
DEFAULT_MIN_FREE_GB = 10.0
SKIP_DIRS = {'node_modules', 'build', 'dist', 'venv', '__pycache__'}
AGENT_EXTRA = {'tests/test_codex_adapter.py', 'tests/test_firefly_usage.py'}
DEFAULT_WEIGHT = 2.5  # Budget for importing each file even when no test phase was measured.
# tools/tia/run_selected.py runs L1 with the same number of workers (#694 ruling 2230).
DEFAULT_SHARDS = 8
PYTEST = ['-q', '-p', 'no:cacheprovider', '-rfE', '--color=no']


def test_files(tree: Path, suite: str = 'nonagent', match: str = '') -> list[str]:
    pattern = re.compile(match)
    # NUL-delimited index paths avoid Git quoting Unicode and preserve the tracked-only rule.
    listed = subprocess.check_output(['git', 'ls-files', '-z', '--', 'tests'], cwd=tree)
    files = []
    for path in listed.decode('utf-8').split('\0'):
        *parents, name = path.split('/')
        if not name.endswith('.py') or not (name.startswith('test_') or name.endswith('_test.py')):
            continue
        if any(part in SKIP_DIRS or part.startswith('.') for part in parents):
            continue
        agent = len(parents) == 1 and name.startswith('test_agent_')
        if suite == 'agent' and not (agent or path in AGENT_EXTRA):
            continue
        if suite != 'agent' and agent:
            continue
        if pattern.search(path):
            files.append(path)
    return sorted(set(files))


def phase_seconds(text: str) -> dict[str, float]:
    totals: dict[str, float] = defaultdict(float)
    for match in re.finditer(r'^\s*([\d.]+)s (?:call|setup|teardown)\s+([^\n]+)', text, re.M):
        path = match[2].split('::', 1)[0].strip().replace('\\', '/')
        totals[path] += float(match[1])
    return {path: round(seconds, 2) for path, seconds in totals.items()}


def pack(files: list[str], shards: int, known: dict[str, float]) -> tuple[list[list[str]], list[float]]:
    weight = {path: known.get(path, 0.0) + DEFAULT_WEIGHT for path in files}
    bins: list[list[str]] = [[] for _ in range(shards)]
    load = [0.0] * shards
    for path in sorted(files, key=lambda item: (-weight[item], item)):
        slot = load.index(min(load))
        bins[slot].append(path)
        load[slot] += weight[path]
    return [sorted(group) for group in bins], [round(value, 1) for value in load]


class PytestEvidence:
    """Use pytest report node IDs, not human output (which can truncate parametrized IDs)."""

    def __init__(self, failures: Path) -> None:
        self.failures = failures
        self.collected: list[str] = []
        self.deselected = 0
        self.phases: dict[str, dict[str, str]] = defaultdict(dict)
        self.failed: set[str] = set()
        self.not_passed: set[str] = set()
        self.xfailed: set[str] = set()
        self.solo: list[str] = []
        self.duplicate_phase = False

    def pytest_collection_finish(self, session) -> None:
        self.collected = [item.nodeid for item in session.items]

    def pytest_deselected(self, items) -> None:
        self.deselected += len(items)

    def record_failure(self, nodeid: str) -> None:
        if nodeid not in self.failed:
            self.failed.add(nodeid)
            # A timed-out or crashed worker never gets to write its final receipt.
            with self.failures.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(nodeid) + '\n')

    def pytest_collectreport(self, report) -> None:
        if report.failed:
            self.record_failure(report.nodeid)

    def pytest_runtest_logreport(self, report) -> None:
        if report.failed:
            self.record_failure(report.nodeid)
        if not report.passed or hasattr(report, 'wasxfail'):
            self.not_passed.add(report.nodeid)
        # Pytest's subtest reports share their parent's node ID; only its own
        # setup/call/teardown can certify that the item reached the end.
        if hasattr(report, 'context'):
            return
        phases = self.phases[report.nodeid]
        self.duplicate_phase |= report.when in phases
        phases[report.when] = report.outcome

    def result(self, rc: int) -> dict:
        collected = set(self.collected)
        finished = {
            nodeid for nodeid, phases in self.phases.items()
            if {'setup', 'teardown'} <= phases.keys()
            and ('call' in phases or phases['setup'] in {'failed', 'skipped'})
        }
        return {
            'rc': rc,
            # A worker whose every item is marked solo runs nothing here; the solo phase runs them.
            'complete': bool(collected or self.solo) and len(collected) == len(self.collected)
            and collected == finished and not self.deselected and not self.duplicate_phase
            and rc == int(bool(self.failed)),
            'collected': len(self.collected),
            'finished': len(finished),
            'deselected': self.deselected,
            'failed': sorted(self.failed),
            'passed': sorted(finished - self.not_passed - self.failed),
            'xfailed': sorted((finished & self.xfailed) - self.failed),
            'solo': list(self.solo),
        }


def shard_files(tree: Path, targets: list[str]) -> list[str] | None:
    """#694: a shard of tracked test files runs as one `tests` argument plus an ignore filter.

    One argument per file makes pytest rebuild the `tests` package for every argument
    (80 files: 20.1 s collection versus 5.4 s). Anything else (options, node IDs, files outside
    `tests/`) keeps the explicit arguments.
    """
    if not targets or any(not target.startswith('tests/') or not target.endswith('.py') or '::' in target
                          or not (tree / target).is_file() for target in targets):
        return None
    return sorted(set(targets))


class ShardFiles:
    def __init__(self, tree: Path, files: list[str]) -> None:
        self.files = {(tree / path).resolve() for path in files}
        self.dirs = {parent for path in self.files for parent in path.parents}

    def pytest_ignore_collect(self, collection_path, config):
        path = Path(collection_path).resolve()
        if path.is_dir():
            return None if path in self.dirs else True
        name = path.name
        # Only test modules: conftest and helpers are not collection targets either way.
        if name.endswith('.py') and (name.startswith('test_') or name.endswith('_test.py')) and path not in self.files:
            return True
        return None


SOLO_MARK = 'solo'
LEAVE_SOLO = 'leave-solo'
SOLO_LIST = 'solo.txt'
# Set only in serial processes that run solo tests: the solo phase, and a rerun that retries one. The #694
# dependency probe (tools/tia/probe.py) reads it and skips its audit hook there: any audit hook doubles the
# 500-node test's apply time (#764), so under the probe a failed solo test could never recover on rerun.
SOLO_ENV = 'FIREFLY_QUALITY_GATE_FULLPYTEST_SOLO'


def _fullpytest_leave_solo(pytest, evidence: PytestEvidence, listed: Path):
    """#764: a parallel worker leaves the tests marked solo to the serial phase after every worker has ended.

    Their absolute wall-clock budgets mean something only without concurrency. They are taken out of the item
    list, not deselected: the worker still attests complete execution of everything it kept. The list is written
    when collection ends, so a worker killed later still hands its solo tests to the serial phase.
    """
    class LeaveSolo:
        # Last, so the list holds only what the other plugins (tia_select, ShardFiles) left to run.
        @pytest.hookimpl(trylast=True)
        def pytest_collection_modifyitems(self, session, config, items):
            evidence.solo = [item.nodeid for item in items if item.get_closest_marker(SOLO_MARK)]
            if evidence.solo:
                items[:] = [item for item in items if not item.get_closest_marker(SOLO_MARK)]
            pending = listed.with_suffix('.pending')
            pending.write_text(''.join(nodeid + '\n' for nodeid in evidence.solo), encoding='utf-8', newline='\n')
            os.replace(pending, listed)

    return LeaveSolo()


def read_solo(path: Path) -> list[str]:
    try:
        return [line for line in path.read_text(encoding='utf-8').splitlines() if line]
    except FileNotFoundError:
        return []


def _fullpytest_native_policy(pytest, scope, tree: Path, run_root: Path):
    class NativeChildren:
        declarations = {}

        def pytest_configure(self, config):
            config.addinivalue_line('markers', 'allow_child(executable, reason): reviewed native child')

        def pytest_collection_finish(self, session):
            for item in session.items:
                allowed = {}
                for owner, marker in item.iter_markers_with_node('allow_child'):
                    def invalid():
                        return pytest.UsageError(f'{item.nodeid}: invalid or inherited allow_child marker')

                    if owner is not item or len(marker.args) != 1:
                        raise invalid()
                    name = marker.args[0]
                    reason = marker.kwargs.get('reason')
                    if (type(name) is not str or name not in {'bash', 'cmd', 'powershell', 'python', 'sh'} or name in allowed
                            or marker.kwargs.keys() != {'reason'} or type(reason) is not str or not reason.strip()
                            or len(reason) > 300 or not reason.isprintable()):
                        raise invalid()
                    allowed[name] = reason.strip()
                if allowed:
                    self.declarations[item.nodeid] = allowed

        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_runtest_protocol(self, item):
            allowed = self.declarations.get(item.nodeid)
            if not allowed:
                return (yield)
            with scope(item.nodeid, allowed, str(tree), str(run_root)):
                return (yield)

    return NativeChildren()


def _fullpytest_expected_xfail(pytest, evidence: PytestEvidence):
    class ExpectedXfail:
        # Outermost wrapper: runs after pytest's skipping plugin has turned a matching exception into xfail.
        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_runtest_makereport(self, item, call):
            report = yield
            # #750: only the mark's verdict says the declared gap is back. An imperative pytest.xfail()
            # (or run=False) is reported the same way but proves no more than a skip.
            if (report.skipped and hasattr(report, 'wasxfail') and call.excinfo is not None
                    and not isinstance(call.excinfo.value, pytest.xfail.Exception)):
                evidence.xfailed.add(report.nodeid)
            return report

    return ExpectedXfail()


def _fullpytest_worker(receipt: Path, args: list[str]) -> int:
    # sitecustomize import errors are ordinarily just warnings: refuse to start
    # pytest itself unless the expected bootstrap is already active.
    guard_root = Path(os.environ['FIREFLY_QUALITY_GATE_GUARD_EVENTS']).parent / 'guard'
    site = sys.modules.get('sitecustomize')
    startup = getattr(site, '__file__', None)
    scope = getattr(site, '_pytest_native_child_scope', None)
    if not callable(scope) or not startup or Path(startup).resolve() != guard_root / 'sitecustomize.py' or not all(
        getattr(hook, '__module__', '') == 'sitecustomize'
        for hook in (socket.socket.connect, socket.getaddrinfo, subprocess.Popen)
    ):
        print('fullpytest: quality-gate sitecustomize did not start', file=sys.stderr)
        return 2
    # Match `python -m pytest` in the target without exporting its source
    # path to subprocesses that run in a different, test-owned checkout.
    sys.path.insert(0, str(Path.cwd()))
    import pytest

    evidence = PytestEvidence(receipt.with_name('failures.jsonl'))
    native_policy = _fullpytest_native_policy(pytest, scope, Path.cwd().resolve(), guard_root.parent)
    plugins = [evidence, native_policy, _fullpytest_expected_xfail(pytest, evidence)]
    listed = receipt.with_name('targets.txt')
    if listed.is_file():
        plugins.append(ShardFiles(Path.cwd(), listed.read_text(encoding='utf-8').splitlines()))
    if receipt.with_name(LEAVE_SOLO).is_file():
        plugins.append(_fullpytest_leave_solo(pytest, evidence, receipt.with_name(SOLO_LIST)))
    rc = int(pytest.main(args, plugins=plugins))
    if rc == pytest.ExitCode.NO_TESTS_COLLECTED and evidence.solo and not evidence.collected:
        rc = 0
    write_json_atomic(receipt, evidence.result(rc))
    return rc


def read_log(path: Path) -> str:
    return path.read_text(encoding='utf-8', errors='replace')


def read_shard_weights(path: Path) -> dict[str, float]:
    known = json.loads(read_log(path))
    if not isinstance(known, dict) or not all(
        type(weight) in {int, float} and math.isfinite(weight) and weight >= 0 for weight in known.values()
    ):
        raise ValueError('duration weights must be finite non-negative numbers')
    return known


def summary_counts(text: str) -> tuple[str, Counter]:
    lines = [line for line in text.splitlines() if re.search(r'\bin [\d.]+s(?: \([^)]*\))?\s*$', line)]
    line = lines[-1].strip() if lines else ''
    counts: Counter = Counter()
    for number, what in re.findall(r'(\d+) (subtests passed|passed|failed|skipped|xfailed|xpassed|errors?)', line):
        counts['error' if what.startswith('error') else what] += int(number)
    return line, counts


def run_workers(
    tree: Path,
    output: Path,
    scratch: Path,
    proxy_url: str,
    groups: dict[str, list[str]],
    limit: float,
    *,
    rerun: bool = False,
    bytecode: Path | None = None,
    leave_solo: bool = False,
    solo: bool = False,
) -> dict[str, dict]:
    results: dict[str, dict] = {}
    active: dict[str, tuple[subprocess.Popen, float]] = {}
    with ProcessJob() as job:
        try:
            for name, targets in groups.items():
                root = scratch / name
                env = gate.isolated_environment(root, tree, proxy_url)
                # #655: Match direct pytest; a locale-default parent must not decode forced UTF-8 child output.
                env.pop('PYTHONUTF8', None)
                env.pop('PYTHONIOENCODING', None)
                env.pop('PYTEST_CURRENT_TEST', None)
                if solo:
                    env[SOLO_ENV] = '1'
                env['PYTHONPATH'] = str(root / 'guard')
                env.update(PYTHONDONTWRITEBYTECODE='1', FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS='1',
                           FIREFLY_QUALITY_GATE_FULLPYTEST='1',
                           FIREFLY_QUALITY_GATE_FULLPYTEST_TREE=str(tree),
                           FIREFLY_QUALITY_GATE_FULLPYTEST_PYTHON=sys.executable,
                           FIREFLY_QUALITY_GATE_NODE_OPTIONS=f'--require "{(root / "guard" / "node-guard.cjs").as_posix()}"')
                if bytecode is not None:
                    # #694 ruling 5: selected runs keep compiled modules in one cache outside every
                    # worktree (no .pyc in the tree); a fresh per-run cache costs ~1.5 s per worker.
                    env.pop('PYTHONDONTWRITEBYTECODE', None)
                    env['PYTHONPYCACHEPREFIX'] = str(bytecode)
                options = ['--tb=short'] if rerun else ['--tb=line', '--durations=0', '--durations-min=0.5']
                files = None if rerun else shard_files(tree, targets)
                listed = root / 'targets.txt'
                root.mkdir(parents=True, exist_ok=True)
                (root / SOLO_LIST).unlink(missing_ok=True)
                if leave_solo:
                    (root / LEAVE_SOLO).write_bytes(b'')
                else:
                    (root / LEAVE_SOLO).unlink(missing_ok=True)
                if files is None:
                    listed.unlink(missing_ok=True)
                else:
                    listed.write_text(''.join(path + '\n' for path in files), encoding='utf-8', newline='\n')
                command = [sys.executable, *(['-B'] if bytecode is None else []), str(Path(__file__).resolve()), '__worker',
                           str(root / 'receipt.json'), *PYTEST, *options, f'--basetemp={root / "pytest"}',
                           *(targets if files is None else ['tests'])]
                start = time.monotonic()
                with (output / f'{name}.log').open('wb') as log:
                    try:
                        process = job.spawn(command, cwd=tree, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                            stderr=subprocess.STDOUT, start_new_session=os.name != 'nt')
                    except OSError:
                        results[name] = {'rc': None, 'seconds': 0, 'incomplete': 'spawn failed'}
                    else:
                        active[name] = process, start
            while active:
                for name, (process, start) in list(active.items()):
                    rc = process.poll()
                    elapsed = time.monotonic() - start
                    incomplete = None
                    if rc is None:
                        if elapsed < limit:
                            continue
                        kill_process_tree(process)
                        rc, incomplete = 124, 'timeout'
                    results[name] = {'rc': rc, 'seconds': round(elapsed, 1), 'incomplete': incomplete}
                    if process.poll() is not None:
                        del active[name]
                    else:
                        # Exiting the job can still reap a child whose explicit kill failed.
                        return results
                if active:
                    time.sleep(0.1)
        finally:
            for process, _ in active.values():
                if process.poll() is None:
                    kill_process_tree(process)
    return results


def failed_ids(path: Path) -> tuple[set[str], bool]:
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return set(), True
    except (OSError, UnicodeError):
        return set(), False
    failed = set()
    valid = True
    for line in lines:
        try:
            nodeid = json.loads(line)
        except ValueError:
            nodeid = None
        if isinstance(nodeid, str) and nodeid:
            failed.add(nodeid)
        else:
            valid = False
    return failed, valid


def node_ids(value: object) -> set[str]:
    if isinstance(value, list) and all(isinstance(nodeid, str) and nodeid for nodeid in value):
        return set(value)
    return set()


def worker_result(name: str, output: Path, scratch: Path, execution: dict) -> dict:
    root = scratch / name
    try:
        receipt = json.loads((root / 'receipt.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        receipt = {}
    if not isinstance(receipt, dict):
        receipt = {}
    failed, valid_failure_log = failed_ids(root / 'failures.jsonl')
    reported_failures = node_ids(receipt.get('failed'))
    passed = node_ids(receipt.get('passed'))
    xfailed = node_ids(receipt.get('xfailed'))
    collected = receipt.get('collected')
    finished = receipt.get('finished')
    solo = read_solo(root / SOLO_LIST)
    complete = (receipt.get('complete') is True and receipt.get('rc') == execution['rc'] == int(bool(failed))
                and type(collected) is int and (collected > 0 or bool(solo)) and collected == finished
                and receipt.get('solo', []) == solo
                and receipt.get('deselected') == 0 and valid_failure_log
                and failed == reported_failures and not failed & (passed | xfailed))
    incomplete = execution['incomplete'] or (None if complete else 'pytest did not attest complete execution')
    try:
        summary, counts = summary_counts(read_log(output / f'{name}.log'))
    except FileNotFoundError:
        summary, counts = '', Counter()
        incomplete = incomplete or 'worker log missing'
    events = gate.read_guard_events(root / 'guard-events.jsonl', [])
    blocked = gate.blocking_guard_events(events)
    retries = gate.read_retry_events(root / 'retry-events.jsonl', [])
    return {
        **execution, 'incomplete': incomplete, 'summary': summary, 'counts': counts,
        'collected': collected, 'finished': finished, 'deselected': receipt.get('deselected'),
        'failed': sorted(failed | reported_failures), 'passed': sorted(passed) if complete else [],
        'xfailed': sorted(xfailed) if complete else [], 'solo': solo,
        'guard_events': gate.summarize_guard_events(events),
        'marked_children': [{key: event[key] for key in ('nodeid', 'executable', 'reason') if key in event}
                            for event in events if event.get('kind') == 'pytest-marked-child'],
        'blocking_guard_events': gate.summarize_guard_events(blocked),
        'blocking_guard_details': [{'kind': event['kind'], 'nodeid': event.get('nodeid'), 'stack': event.get('stack', [])}
                                   for event in blocked],
        'retry_events': len(retries),
    }


def retry_target(nodeid: str) -> str:
    return nodeid.split('[', 1)[0] if nodeid.count('[') != nodeid.count(']') else nodeid


def rerun_recovered(nodeid: str, recovered: set[str], failed: set[str]) -> bool:
    target = retry_target(nodeid)
    if target == nodeid:
        return nodeid in recovered
    # Pytest cannot always address an unbalanced parameter ID directly.
    return nodeid in recovered and not any(item.split('[', 1)[0] == target for item in failed)


def run_suite(args: argparse.Namespace, tree: Path, output: Path, files: list[str],
              known: dict[str, float], baseline: set[str]) -> int:
    label = args.label
    started = time.monotonic()
    bins, planned = pack(files, min(args.shards, len(files)), known)
    groups = {f'{label}-s{index}': group for index, group in enumerate(bins)}
    rerun = None
    with tempfile.TemporaryDirectory(prefix='work-', dir=output, ignore_cleanup_errors=True) as temporary:
        scratch = Path(temporary).resolve()
        # A killed runner skips TemporaryDirectory cleanup; the record lets a later start reclaim it.
        disk_guard.claim_work_dir(scratch, label=label, tree=str(tree))
        proxy_events = scratch / 'proxy-events.jsonl'
        with gate.BrowserDenyProxy(proxy_events) as proxy:
            executions = run_workers(tree, output, scratch, proxy.url, groups, args.limit, leave_solo=True)
            parallel_seconds = round(time.monotonic() - started, 1)
        shards = []
        failed: set[str] = set()
        totals: Counter = Counter()
        for index, (name, group) in enumerate(groups.items()):
            execution = executions.get(name, {'rc': None, 'seconds': None, 'incomplete': 'worker not completed'})
            result = worker_result(name, output, scratch, execution)
            failed.update(result['failed'])
            totals.update(result['counts'])
            result.pop('passed', None)
            result.pop('xfailed', None)
            shards.append({'shard': index, 'paths': group, 'planned': planned[index], **result})
        # #764: what the shards left out runs here, in one process, after every shard has ended.
        solo = sorted({nodeid for shard in shards for nodeid in shard['solo']})
        solo_run = None
        if solo:
            name = f'{label}-solo'
            solo_proxy_events = scratch / 'solo-proxy-events.jsonl'
            with gate.BrowserDenyProxy(solo_proxy_events) as proxy:
                executions = run_workers(tree, output, scratch, proxy.url, {name: solo}, args.limit, solo=True)
            solo_run = worker_result(name, output, scratch,
                                     executions.get(name, {'rc': None, 'seconds': None, 'incomplete': 'worker not completed'}))
            solo_run.pop('passed', None)
            solo_run.pop('xfailed', None)
            # Exact node IDs: anything collected but not this many means a solo test was lost or doubled.
            if not solo_run['incomplete'] and solo_run['collected'] != len(solo):
                solo_run['incomplete'] = f'collected {solo_run["collected"]} of {len(solo)} solo tests'
            solo_run['blocking_proxy_events'] = gate.summarize_guard_events(
                gate.blocking_guard_events(gate.read_guard_events(solo_proxy_events, []))
            )
            failed.update(solo_run['failed'])
            totals.update(solo_run['counts'])
            solo_run = {'nodeids': solo, **solo_run}
        broken = [shard['shard'] for shard in shards if shard['incomplete']]
        if solo_run and solo_run['incomplete']:
            broken.append('solo')
        candidates = failed - baseline
        loadonly: set[str] = set()
        proxy_blocked = Counter(gate.summarize_guard_events(
            gate.blocking_guard_events(gate.read_guard_events(proxy_events, []))
        ))
        if solo_run:
            proxy_blocked.update(solo_run['blocking_proxy_events'])
        if candidates and not args.no_rerun and not broken:
            name = f'{label}-rerun'
            targets = sorted({retry_target(nodeid) for nodeid in candidates})
            # A proxy rejection during the diagnostic rerun cannot count as a recovery.
            rerun_proxy_events = scratch / 'rerun-proxy-events.jsonl'
            with gate.BrowserDenyProxy(rerun_proxy_events) as proxy:
                executions = run_workers(tree, output, scratch, proxy.url, {name: targets}, args.limit, rerun=True,
                                         solo=not candidates.isdisjoint(solo))
            rerun = worker_result(name, output, scratch, executions[name])
            rerun['blocking_proxy_events'] = gate.summarize_guard_events(
                gate.blocking_guard_events(gate.read_guard_events(rerun_proxy_events, []))
            )
            proxy_blocked.update(rerun['blocking_proxy_events'])
            # #750: failing as its xfail mark declares is the test's expected state, as a pass is.
            recovered = set(rerun.pop('passed')) | set(rerun['xfailed'])
            if not any(rerun[key] for key in ('incomplete', 'blocking_guard_events', 'blocking_proxy_events', 'retry_events')):
                again = set(rerun['failed'])
                loadonly = {nodeid for nodeid in candidates if rerun_recovered(nodeid, recovered, again)}
    new = candidates - loadonly
    for name, rows in (('failed', failed), ('new', new), ('loadonly', loadonly)):
        (output / f'{label}.{name}').write_text(''.join(row + '\n' for row in sorted(rows)), encoding='utf-8', newline='\n')
    workers = [*shards, *([solo_run] if solo_run is not None else []), *([rerun] if rerun is not None else [])]
    policy = bool(proxy_blocked) or any(item.get('blocking_guard_events') or item.get('retry_events') for item in workers)
    incomplete = bool(broken) or bool(rerun and rerun['incomplete'])
    verdict = 2 if incomplete else int(bool(failed) or policy)
    wall = round(time.monotonic() - started, 1)
    report = {
        'label': label, 'tree': str(tree), 'suite': args.suite, 'match': args.match,
        'shards': shards, 'files': len(files), 'totals': dict(totals), 'rerun': rerun,
        'parallel_seconds': parallel_seconds, 'wall_seconds': wall, 'solo': solo_run,
        'baseline': str(args.baseline.resolve()) if args.baseline else None,
        'failed': sorted(failed), 'new': sorted(new), 'loadonly': sorted(loadonly),
        'broken_shards': broken, 'blocking_proxy_events': proxy_blocked, 'policy_violation': policy, 'rc': verdict,
    }
    write_json_atomic(output / f'{label}.json', report, indent=1)
    counted = ' '.join(f'{key}={totals[key]}' for key in ('passed', 'failed', 'skipped', 'xfailed', 'xpassed', 'error', 'subtests passed') if totals[key])
    line = (f'rc={verdict} {wall}s parallel={parallel_seconds}s suite={args.suite} shards={len(bins)} files={len(files)} '
            f'solo={len(solo)} failed={len(failed)} new={len(new)} loadonly={len(loadonly)} broken={broken} policy_violation={policy} '
            f'[{counted}] baseline={args.baseline.name if args.baseline else "none"}\n')
    done = output / f'{label}.done'
    pending = done.with_suffix('.pending')
    pending.write_text(line, encoding='utf-8', newline='\n')
    pending.rename(done)
    print(f'{done}: {line}', end='')
    return verdict


def refuse_low_disk(output: Path, cli_threshold: float | None) -> int | None:
    """Reclaim interrupted scratch, then refuse a run the free space cannot carry to the end."""
    # Removed whole, as TemporaryDirectory does on a normal exit: work-* holds per-shard runtime, home
    # and temp roots, caches, receipts, event journals and pytest basetemp; logs and verdicts go to output.
    for path, reason in disk_guard.interrupted_work_dirs(output):
        size = disk_guard.tree_size(path)
        error = disk_guard.remove_tree(path)
        outcome = f'could not remove ({error})' if error else 'removed'
        print(f'fullpytest: {outcome} interrupted scratch {path} ({disk_guard.gib(size)}; {reason})', file=sys.stderr)
    raw = os.environ.get(MIN_FREE_ENV, '').strip()
    if cli_threshold is not None:
        threshold, source = cli_threshold, '--min-free-gb'
    elif raw:
        threshold, source = raw, MIN_FREE_ENV
    else:
        threshold, source = DEFAULT_MIN_FREE_GB, 'default'
    try:
        threshold = float(threshold)
    except ValueError:
        threshold = math.nan
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError(f'{source} must be a finite, non-negative number of GiB, not {raw or cli_threshold!r}')
    shortfalls = disk_guard.free_space_shortfalls(
        {'output-dir': output, 'temp': Path(tempfile.gettempdir())}, int(threshold * disk_guard.GIB))
    for item in shortfalls:
        print(f'fullpytest: refusing to start: {item["volume"]} has {disk_guard.gib(item["free"])} free, '
              f'{disk_guard.gib(item["required"])} required ({source}) for {item["role"]} {item["path"]}; '
              f'free space, or lower --min-free-gb / {MIN_FREE_ENV}', file=sys.stderr)
    return EXIT_LOW_DISK if shortfalls else None


def _fullpytest_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('worktree', nargs='?', type=Path)
    parser.add_argument('label', nargs='?', help='unique run name under --output-dir')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--shards', type=int, default=DEFAULT_SHARDS)
    parser.add_argument('--limit', type=float, default=1800.0, help='seconds per shard and serial rerun')
    parser.add_argument('--no-rerun', action='store_true')
    parser.add_argument('--suite', choices=('nonagent', 'agent'), default='nonagent')
    parser.add_argument('--match', default='', help='regex on the tracked test file path')
    parser.add_argument('--baseline', type=Path, help='explicit historical IDs, for classification only')
    parser.add_argument('--durations', type=Path, default=DURATIONS, help='shard weights (default: repository seed)')
    parser.add_argument('--seed', type=Path, nargs='+', help='write a new durations.json from pytest duration logs instead of running')
    parser.add_argument('--min-free-gb', type=float,
                        help=f'free GiB required on the output and temp volumes (env {MIN_FREE_ENV}, '
                             f'default {DEFAULT_MIN_FREE_GB:g}); below it exit {EXIT_LOW_DISK}')
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    try:
        if args.seed:
            if args.worktree or args.label:
                parser.error('--seed does not take worktree or label')
            measured: dict[str, float] = {}
            for path in args.seed:
                measured.update(phase_seconds(read_log(path)))
            output.mkdir(parents=True, exist_ok=True)
            with (output / 'durations.json').open('x', encoding='utf-8', newline='\n') as stream:
                stream.write(json.dumps(measured, sort_keys=True, indent=1) + '\n')
            return 0
        if not args.worktree or not args.label:
            parser.error('worktree and label are required')
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', args.label) or PureWindowsPath(args.label).is_reserved():
            parser.error('label must be a single portable name (letters, digits, underscores, hyphens)')
        if args.shards < 1 or not math.isfinite(args.limit) or args.limit <= 0:
            parser.error('--shards and --limit must be positive (and finite)')
        tree = args.worktree.resolve(strict=True)
        if output.is_relative_to(tree):
            parser.error('--output-dir must be outside the worktree')
        if (refused := refuse_low_disk(output, args.min_free_gb)) is not None:
            return refused
        files = test_files(tree, args.suite, args.match)
        if not files:
            parser.error('no test files selected')
        known = read_shard_weights(args.durations)
        baseline = set(read_log(args.baseline).splitlines()) if args.baseline else set()
        output = output / args.label
        output.mkdir(parents=True, exist_ok=False)
    except (OSError, ValueError, re.error, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    return run_suite(args, tree, output, files, known, baseline)


if __name__ == '__main__':
    if sys.argv[1:2] == ['__worker']:
        raise SystemExit(_fullpytest_worker(Path(sys.argv[2]), sys.argv[3:]))
    raise SystemExit(_fullpytest_main())
