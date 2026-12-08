"""#361：子进程树回收的回归测试。

这两条测试钉的是「门/测试运行器退出后不留孤儿」这件事。以前只有
``taskkill /PID x /T /F`` 一条主动路径，前提是执行者活着；门被 Ctrl+C、被杀、崩溃时
node/python/chrome 就全留在后台（2026-11-14 清出 26 个遗留进程）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from tools import fullpytest_par
from tools.browser_process import browser_popen
from tools.process_tree import (
    ProcessJob,
    _epoch_from_cim,
    _reap_orphan_children,
    descendant_pids,
    kill_process_tree,
    process_alive,
    process_creation_time,
    remove_execution_workspace,
    select_orphan_children,
    select_reapable_orphans,
)


class FullPytestSelectionTests(unittest.TestCase):
    def test_sharded_full_pytest_keeps_legacy_suite_selection(self):
        indexed = (
            'tests/test_agent_core.py', 'tests/test_codex_adapter.py',
            'tests/test_firefly_usage.py', 'tests/test_general.py', 'tests/test_agentish.py',
            'tests/eval/test_agent_nested.py', 'tests/eval/worker_test.py',
            'tests/eval/helpers.py', 'tests/test_notes.md',
            'tests/.git/test_hidden.py', 'tests/build/test_generated.py',
            'tests/out/node_modules/test_vendored.py', 'tests/venv/test_vendor.py',
            'tests/dist/test_packaged.py', 'tests/__pycache__/test_cached.py',
        )
        tree = Path(__file__).resolve().parents[1]
        with mock.patch.object(fullpytest_par.subprocess, 'check_output', return_value='\0'.join((*indexed, '')).encode()) as git:
            self.assertEqual(fullpytest_par.test_files(tree), [
                'tests/eval/test_agent_nested.py', 'tests/eval/worker_test.py',
                'tests/test_agentish.py', 'tests/test_codex_adapter.py', 'tests/test_firefly_usage.py', 'tests/test_general.py',
            ])
            self.assertEqual(fullpytest_par.test_files(tree, 'agent'), [
                'tests/test_agent_core.py', 'tests/test_codex_adapter.py', 'tests/test_firefly_usage.py',
            ])
            self.assertEqual(fullpytest_par.test_files(tree, 'agent', r'_usage\.py$'), ['tests/test_firefly_usage.py'])
        git.assert_called_with(['git', 'ls-files', '-z', '--', 'tests'], cwd=tree)


class FullPytestNativeChildTests(unittest.TestCase):
    @unittest.skipIf(os.getenv('FIREFLY_QUALITY_GATE') == '1', 'requires its own independent sitecustomize')
    def test_marked_native_children_are_scoped_and_audited(self):
        tree = Path(__file__).resolve().parents[1]
        if not fullpytest_par.gate.shutil.which('git'):
            self.skipTest('requires Git')
        with tempfile.TemporaryDirectory(prefix='firefly-native-policy-') as temporary:
            root = Path(temporary).resolve()
            probe = root / 'test_native_policy_probe.py'
            probe.write_text(textwrap.dedent('''\
                import os
                from pathlib import Path
                import socket
                import subprocess
                import sys
                from concurrent.futures import ThreadPoolExecutor
                from unittest import mock

                import pytest
                import sitecustomize as guard

                ROOT = Path.cwd()
                GIT = ['git', 'ls-files', 'pytest.ini']
                PYTHON = [sys.executable, '-S', '-c', 'print(21)']

                def denied(command, *args, **options):
                    with mock.patch.object(guard._real_popen, '__init__', side_effect=AssertionError('unexpected spawn')):
                        with pytest.raises(PermissionError):
                            subprocess.Popen(command, *args, cwd=ROOT, **options)

                @pytest.fixture
                def marked_fixture():
                    assert subprocess.check_output(PYTHON, cwd=ROOT).strip() == b'21'
                    yield
                    assert subprocess.check_output(PYTHON, cwd=ROOT).strip() == b'21'

                @pytest.mark.allow_child('python', reason='native policy regression check')
                def test_marked(marked_fixture):
                    assert subprocess.check_output(PYTHON, cwd=ROOT).strip() == b'21'
                    assert subprocess.check_output(GIT, cwd=ROOT).strip() == b'pytest.ini'
                    denied(['git', 'ls-remote'])
                    denied(['git', '-C', str(ROOT), 'fetch'])
                    denied(['git', 'submodule', 'update'])
                    denied(['codex', '--version'])
                    denied(GIT, shell=True)
                    denied([sys.executable, '-c', 'pass'], -1, guard.shutil.which('git'))
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(denied, PYTHON).result()

                def test_next_unmarked():
                    denied(PYTHON)
                    denied([sys.executable, '-I', '-c', 'pass'])

                @pytest.mark.skipif(sys.platform != 'win32' or not hasattr(sys, 'getwindowsversion'),
                                    reason='Windows version fallback')
                def test_windows_version_fallback_stays_in_process():
                    import platform

                    if not hasattr(platform, '_syscmd_ver'):
                        pytest.skip('stdlib has no shell fallback')
                    current = platform.win32_ver()[1]
                    expected = '.'.join(map(str, sys.getwindowsversion()[:3]))
                    with (mock.patch.object(platform, '_wmi_query', create=True, side_effect=OSError('synthetic WMI failure')),
                          mock.patch.object(platform, '_uname_cache', None),
                          mock.patch.object(platform, '_platform_cache', {}),
                          mock.patch.object(subprocess, 'check_output', side_effect=AssertionError('unexpected shell'))):
                        assert platform.win32_ver()[1] == expected == current
                        assert expected in platform.platform()
                    assert platform._syscmd_ver('a', 'b', 'c', ()) == ('a', 'b', 'c')

                @pytest.mark.skipif(sys.platform != 'win32', reason='Windows version fallback')
                def test_guard_starts_without_platform_shell_fallback():
                    code = ('import platform, runpy, sitecustomize; '
                            'vars(platform).pop("_syscmd_ver", None); '
                            'state = runpy.run_path(sitecustomize.__file__); '
                            'assert state["_fullpytest_guard"] and not hasattr(platform, "_syscmd_ver")')
                    subprocess.run([sys.executable, '-c', code], cwd=ROOT, check=True)

                def test_python_preserves_explicit_roots_and_uses_egress_guard(tmp_path):
                    isolated = tmp_path / 'fixture-runtime'
                    child = {**os.environ, 'FIREFLY_RUNTIME_ROOT': str(isolated), 'PYTHONPATH': str(tmp_path)}
                    code = ('import os, sitecustomize; assert os.environ["FIREFLY_RUNTIME_ROOT"] == '
                            + repr(str(isolated)) + '; assert os.environ["PYTHONPATH"].endswith(' + repr(str(tmp_path))
                            + '); print("owner-root")')
                    assert subprocess.check_output([sys.executable, '-s', '-c', code, '-SEI'],
                                                   cwd=ROOT, env=child).strip() == b'owner-root'
                    with pytest.raises(PermissionError):
                        socket.getaddrinfo('198.51.100.7', 443)
                '''), encoding='utf-8')
            invalid = root / 'test_native_policy_invalid.py'
            invalid.write_text(textwrap.dedent('''\
                import pytest

                pytestmark = pytest.mark.allow_child('python', reason='must be per test')

                def test_inherited():
                    raise AssertionError('invalid declaration must stop execution')
                '''), encoding='utf-8')
            options = [f'--rootdir={root}', f'--confcutdir={root}']
            executions = fullpytest_par.run_workers(tree, root, root / 'scratch', 'http://127.0.0.1:9',
                                                   {'probe': [*options, str(probe)], 'invalid': [*options, str(invalid)]}, 90)
            probe_result = fullpytest_par.worker_result('probe', root, root / 'scratch', executions['probe'])
            invalid_result = fullpytest_par.worker_result('invalid', root, root / 'scratch', executions['invalid'])
            self.assertEqual(probe_result['rc'], 0, (root / 'probe.log').read_text(encoding='utf-8'))
            self.assertIsNone(probe_result['incomplete'])
            self.assertEqual(probe_result['blocking_guard_events'], {
                'subprocess-executable': 8, 'provider-executable': 1, 'network': 1,
            })
            marked = probe_result['marked_children']
            self.assertEqual(len(marked), 3)  # Setup, call and teardown, never the next item.
            self.assertTrue(all(event['executable'] in {'python', 'python.exe'} and event['nodeid'].endswith('::test_marked')
                                and event['reason'] == 'native policy regression check' for event in marked))
            self.assertEqual(invalid_result['rc'], 4)
            self.assertIsNotNone(invalid_result['incomplete'])
            self.assertIn('invalid or inherited allow_child marker', (root / 'invalid.log').read_text(encoding='utf-8'))


class FullPytestGuardReturnTests(unittest.TestCase):
    @unittest.skipIf(os.getenv('FIREFLY_QUALITY_GATE') == '1', 'requires its own independent sitecustomize')
    def test_fullpytest_reports_item_and_repo_stack_for_python_and_node(self):
        node = fullpytest_par.gate.trusted_node_executable()
        if not node:
            self.skipTest('requires Node')
        with tempfile.TemporaryDirectory(prefix='firefly-fullpytest-context-') as temporary:
            root = Path(temporary).resolve()
            tree = root / 'repo'
            tree.mkdir()
            (root / 'foreign.cjs').write_text(
                "module.exports = () => require('node:child_process').spawn('missing-fixture-executable');\n",
                encoding='utf-8',
            )
            (tree / 'node-probe.cjs').write_text(textwrap.dedent('''\
                try {
                  require('../foreign.cjs')();
                  throw new Error('expected the guard to deny the native child');
                } catch (error) {
                  if (error.code !== 'FIREFLY_QUALITY_GATE_DENIED') throw error;
                }
                '''), encoding='utf-8')
            probe = tree / 'test_guard_context.py'
            probe.write_text(textwrap.dedent(f'''\
                import os, subprocess
                from unittest import mock

                import pytest
                import sitecustomize as guard

                @pytest.mark.parametrize('case', ['offline'])
                def test_python_denial(case):
                    with (mock.patch.object(guard._real_popen, '__init__', side_effect=AssertionError('unexpected spawn')),
                          pytest.raises(PermissionError)):
                        subprocess.Popen(['missing-fixture-executable'])

                def test_node_denial():
                    env = {{key: value for key, value in os.environ.items() if key != 'PYTEST_CURRENT_TEST'}}
                    subprocess.run([{node!r}, 'node-probe.cjs'], env=env, check=True)

                # A collection-time event has a real stack but no active item.
                with (mock.patch.object(guard._real_popen, '__init__', side_effect=AssertionError('unexpected spawn')),
                      pytest.raises(PermissionError)):
                    subprocess.Popen(['missing-fixture-executable'])
                '''), encoding='utf-8')
            output = root / 'output'
            output.mkdir()
            args = argparse.Namespace(label='context', limit=60, shards=1, no_rerun=True,
                                      baseline=None, match='', suite='nonagent')
            self.assertEqual(fullpytest_par.run_suite(args, tree, output, [probe.name], {}, set()), 1)
            report = json.loads((output / 'context.json').read_text(encoding='utf-8'))
            shard, = report['shards']
            self.assertEqual(shard['collected'], 2, (output / 'context-s0.log').read_text(encoding='utf-8'))
            self.assertEqual(shard['failed'], [], (output / 'context-s0.log').read_text(encoding='utf-8', errors='replace'))
            self.assertEqual(shard['blocking_guard_events'], {'subprocess-executable': 3})
            self.assertTrue(report['policy_violation'])
            details = {row['nodeid']: row for row in shard['blocking_guard_details']}
            self.assertEqual(set(details), {
                None, 'test_guard_context.py::test_python_denial[offline]', 'test_guard_context.py::test_node_denial',
            })
            self.assertEqual(details[None]['stack'], [{'file': probe.name, 'line': 20}])
            for suffix, frame in [('test_python_denial[offline]', {'file': probe.name, 'line': 11}),
                                  ('test_node_denial', {'file': 'node-probe.cjs', 'line': 2})]:
                detail = details[f'{probe.name}::{suffix}']
                self.assertEqual(detail['kind'], 'subprocess-executable')
                self.assertEqual(detail['stack'], [frame])
                self.assertNotIn(str(root), json.dumps(detail))

    @unittest.skipIf(os.getenv('FIREFLY_QUALITY_GATE') == '1', 'requires its own independent sitecustomize')
    def test_fullpytest_guards_provider_identity_and_child_environment(self):
        tree = Path(__file__).resolve().parents[1]
        if not all(fullpytest_par.gate.shutil.which(tool) for tool in ('node', 'git')):
            self.skipTest('requires Node and Git')
        with tempfile.TemporaryDirectory(prefix='firefly-fullpytest-policy-') as temporary:
            root = Path(temporary).resolve()
            shims = root / 'shims'
            shims.mkdir()
            wrapper = shims / 'codex.cmd'
            wrapper.write_text(r'"%_prog%" "%dp0%\inert-entry.js" %*' + '\n', encoding='utf-8')
            wrapper.chmod(0o700)
            (shims / 'inert-entry.js').write_text('// Test fixture: never executed.\n', encoding='utf-8')
            probe = root / 'test_guard_return_probe.py'
            probe.write_text(textwrap.dedent('''\
                import os
                import shutil
                from pathlib import Path
                import subprocess
                import sys
                from unittest import mock

                import pytest
                import sitecustomize as guard

                ROOT = Path.cwd()

                def blocked(argv, *, message=None, **options):
                    with (mock.patch.object(guard._real_popen, '__init__', side_effect=AssertionError('reached OS spawn')),
                          pytest.raises(PermissionError, match=message)):
                        subprocess.Popen(argv, cwd=ROOT, **options)

                @pytest.mark.parametrize('mode', ['direct', 'finalized', 'node-option'])
                def test_provider_identity(mode):
                    from app.services.agent_host import finalize_spawn_argv

                    wrapper = Path(shutil.which('codex.cmd'))
                    assert wrapper == Path(__file__).with_name('shims') / 'codex.cmd'
                    script = wrapper.with_name('inert-entry.js')
                    node = shutil.which('node')
                    resolved = finalize_spawn_argv([str(wrapper), '--version'])
                    assert Path(resolved[1]).resolve() == script.resolve()
                    argv = {'direct': [node, str(script), '--version'], 'finalized': resolved,
                            'node-option': [node, '--conditions', 'fixture', '--', str(script)]}[mode]
                    blocked(argv, message='provider executable')

                def captured_env(argv, env):
                    def inert_spawn(process, *_args, **_kwargs):
                        process.pid = os.getpid()

                    with (mock.patch.object(guard._real_popen, '__init__', autospec=True, side_effect=inert_spawn) as launch,
                          mock.patch.object(guard, '_record_child')):
                        subprocess.Popen(argv, cwd=ROOT, env=env)
                    return launch.call_args.kwargs['env']

                def test_no_nested_gate_exception_in_worker_children():
                    env = dict(os.environ, FIREFLY_QUALITY_GATE_SELF_TEST='1',
                               FIREFLY_QUALITY_GATE_SELF_TEST_SCRIPT='inert-script')
                    prepared = captured_env([sys.executable, '-c', 'pass'], env)
                    assert 'FIREFLY_QUALITY_GATE_SELF_TEST' not in prepared
                    assert 'FIREFLY_QUALITY_GATE_SELF_TEST_SCRIPT' not in prepared

                @pytest.mark.parametrize('flags', [('-bW', 'x', '-I'), ('-Wx', '-I'), ('-X', 'utf8', '-I')])
                def test_python_option_operand(flags):
                    blocked([sys.executable, *flags, '-c', 'pass'])

                @pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell fixture')
                @pytest.mark.allow_child('powershell', reason='Inspect native child environment without spawning it')
                def test_native_proxy_is_not_overridden():
                    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
                    for name in ('ALL_PROXY', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY'):
                        child = os.environ.copy()
                        child[name] = ''
                        blocked([str(powershell), '-NoProfile'], message='proxy', env=child)
                    python_env = guard._fullpytest_child_environment(dict(os.environ, HTTP_PROXY=''), python=True)
                    assert python_env['HTTP_PROXY'] == ''

                def test_git_transport_environment(tmp_path):
                    env = {**os.environ, 'FIREFLY_QUALITY_GATE_ALLOW_CHILD': 'python'}
                    prepared = captured_env(['git', 'ls-files'], env)
                    assert prepared['GIT_ALLOW_PROTOCOL'] == ''
                    assert prepared['GIT_NO_LAZY_FETCH'] == '1'
                    assert 'FIREFLY_QUALITY_GATE_ALLOW_CHILD' not in prepared
                    local = tmp_path / 'fixture.git'
                    subprocess.run(['git', 'init', '--bare', str(local)], cwd=ROOT, check=True, capture_output=True)
                    local_worktree = tmp_path / 'local'
                    subprocess.run(['git', 'init', str(local_worktree)], cwd=ROOT, check=True, capture_output=True)
                    result = subprocess.run(['git', '-c', 'alias.x=fetch', 'x', str(local)], cwd=local_worktree,
                                            env=dict(os.environ, LC_ALL='C'), capture_output=True, text=True)
                    assert result.returncode != 0 and "transport 'file' not allowed" in result.stderr

                def test_environment_cannot_forge_native_declaration(monkeypatch):
                    monkeypatch.setenv('FIREFLY_QUALITY_GATE_ALLOW_CHILD', 'python')
                    monkeypatch.setenv('PYTEST_CURRENT_TEST', 'test_marked')
                    blocked([sys.executable, '-I', '-c', 'pass'])

                def test_git_denies_lfs_before_native_launch():
                    blocked(['git', 'lfs', 'version'])
                '''), encoding='utf-8')
            roots = [f'--rootdir={root}', f'--confcutdir={root}']
            with mock.patch.dict(os.environ, {'PATH': os.pathsep.join((str(shims), os.environ['PATH']))}):
                results = fullpytest_par.run_workers(tree, root, root / 'scratch', 'http://127.0.0.1:9',
                                                    {'policy': [*roots, str(probe)]}, 100)
            result = fullpytest_par.worker_result('policy', root, root / 'scratch', results['policy'])
            self.assertEqual(result['rc'], 0, (root / 'policy.log').read_text(encoding='utf-8'))
            self.assertIsNone(result['incomplete'])
            self.assertEqual(result['blocking_guard_events'], {
                'provider-executable': 3, 'subprocess-executable': 9 if os.name == 'nt' else 5,
            })


PARENT_CODE = r"""
import json, subprocess, sys, time
sys.stdin.readline()   # 等测试把父进程挂进作业再开工——孙进程必须在「已在作业里」之后出生
marker = sys.argv[1]
child = subprocess.Popen([sys.executable, "-c",
    "import sys,time; open(sys.argv[1],'w').write(str(__import__('os').getpid())); time.sleep(120)",
    marker])
print(json.dumps({"child": child.pid}))
sys.stdout.flush()
time.sleep(120)
"""


def _spawn_parent_with_grandchild(tmp: Path):
    marker = tmp / "grandchild.pid"
    process = subprocess.Popen(
        [sys.executable, "-c", PARENT_CODE, str(marker)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )
    return process, marker


def _release_and_read_grandchild(process, marker: Path, timeout: float = 30.0):
    """放行父进程，等它把孙进程 pid 写出来。"""
    process.stdin.write("go\n")
    process.stdin.flush()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker.exists():
            try:
                pid = int(marker.read_text(encoding="utf-8").strip())
            except ValueError:
                pid = 0
            if pid > 0:
                return pid
        if process.poll() is not None:
            break
        time.sleep(0.1)
    return None


CHILD_ONE_PID_CODE = (
    "import os, sys, time\n"
    "from pathlib import Path\n"
    "with Path(sys.argv[1]).open('a') as handle:\n"
    "    handle.write(str(os.getpid()) + '\\n')\n"
    "time.sleep(30)\n"
)


class SpawnOnceTests(unittest.TestCase):
    """``spawn`` 只能把步骤起一遍。

    2026-11-15 门红过一次：挂不上作业时代码走「换普通启动重起一遍」，同一个 browser 步骤
    同时在跑两个进程，第二个报 ``artifact directory already exists``。步骤子进程可能已经写了
    东西，挂不上作业只能退到主动杀树，不能重跑。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="firefly-spawn-once-")
        self.marker = Path(self.temp_dir.name) / "pids.txt"

    def tearDown(self):
        process = getattr(self, "process", None)
        if process is not None:
            kill_process_tree(process)
        self.temp_dir.cleanup()

    def _count_pids(self, timeout: float = 15.0) -> list[str]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.marker.exists():
                pids = [line for line in self.marker.read_text(encoding="utf-8").split("\n") if line.strip()]
                if pids:
                    time.sleep(0.5)  # 多给半秒：要是真起了两遍，第二个也会写进来
                    return [line for line in self.marker.read_text(encoding="utf-8").split("\n") if line.strip()]
            time.sleep(0.05)
        self.fail("子进程没写 pid，测试本身有问题")

    def test_spawn_starts_exactly_one_process(self):
        job = ProcessJob(f"firefly-spawn-once-{os.getpid()}")
        try:
            self.process = job.spawn([sys.executable, "-c", CHILD_ONE_PID_CODE, str(self.marker)])
            pids = self._count_pids()
            self.assertEqual(len(pids), 1, f"一次 spawn 起了 {len(pids)} 个进程：{pids}")
            self.assertEqual(int(pids[0]), self.process.pid)
        finally:
            job.close()

    def test_spawn_starts_exactly_one_process_when_attach_fails(self):
        """挂不上作业（受限环境里常态化）时也不能重起。"""
        job = ProcessJob(f"firefly-spawn-denied-{os.getpid()}")
        job.attach = lambda process: False  # 模拟 ACCESS_DENIED
        try:
            self.process = job.spawn([sys.executable, "-c", CHILD_ONE_PID_CODE, str(self.marker)])
            pids = self._count_pids()
            self.assertEqual(len(pids), 1, f"挂不上作业时 spawn 起了 {len(pids)} 个进程：{pids}")
            self.assertTrue(job.failures, "挂不上必须留下原因")
        finally:
            job.close()


class OrphanSweepTests(unittest.TestCase):
    """开跑前清上一轮孤儿：挑不挑得对全靠这几个用例。"""

    NOW = 1_800_000_000.0

    def _row(self, pid, parent, command, age=3600.0):
        return {
            "pid": pid,
            "parent_pid": parent,
            "command_line": command,
            "created_at": self.NOW - age,
        }

    def test_reaps_orphaned_gate_children(self):
        rows = [
            self._row(101, 999, r'node --check C:\\Temp\\firefly-quality-gate-run-ab12\\workspace\\smart-canvas.js'),
            self._row(102, 999, r'node C:\\repo\\test-canvas-generation-tasks.mjs'),
            self._row(103, 999, r'chrome.exe --headless --user-data-dir=C:\\Temp\\firefly-e2e-profile-xy12'),
        ]
        self.assertEqual(
            select_reapable_orphans(rows, now=self.NOW, keep="firefly-quality-gate-run-zz99"),
            [101, 102, 103],
        )

    def test_keeps_live_parents_unrelated_and_fresh_processes(self):
        rows = [
            self._row(201, 200, r'node --check firefly-quality-gate-run-ab12\\smart-canvas.js'),
            self._row(200, 1, r'python tools/quality_gate.py --mode release'),
            self._row(202, 7, r'chrome.exe --profile-dir=C:\\Users\\me\\AppData\\Chrome'),
            self._row(203, 8, r'python main.py --port 8791'),
            self._row(204, 9, r'node --check firefly-quality-gate-run-ab12\\smart-canvas.js', age=30.0),
            self._row(205, 10, r'node --check firefly-quality-gate-run-cur00\\smart-canvas.js'),
        ]
        self.assertEqual(
            select_reapable_orphans(rows, now=self.NOW, keep="firefly-quality-gate-run-cur00"),
            [],
            "父进程还活着的、不带临时标记的、刚起来的、本轮自己的，一个都不能杀",
        )

    def test_missing_creation_time_is_not_reaped(self):
        row = self._row(301, 1, r'node --check firefly-quality-gate-run-ab12\\smart-canvas.js')
        row["created_at"] = None
        self.assertEqual(select_reapable_orphans([row], now=self.NOW), [])

    def test_reaps_whole_chrome_chain(self):
        """chrome 主进程（带临时 profile）+ 它的 ``--type=utility`` 子进程：整条链都是垃圾。

        2026-11-14 那个监听在后台四天的 chrome 就是这个形状：子进程「父进程还在快照里」，
        但那个父进程自己也是该杀的垃圾。
        """
        profile = r'C:\\Temp\\firefly-quality-gate-run-j07rxtji\\temp\\firefly-issue13-browser-profile-py3j6pmk'
        rows = [
            self._row(35376, 75764, f'"chrome.exe" --type=utility --user-data-dir="{profile}"'),
            self._row(75764, 40001, f'"chrome.exe" --headless=new --user-data-dir="{profile}"'),
        ]
        self.assertEqual(
            select_reapable_orphans(rows, now=self.NOW, keep="firefly-quality-gate-run-cur00"),
            [35376, 75764],
        )

    def test_keeps_chrome_of_a_still_running_gate(self):
        rows = [
            self._row(401, 400, r'chrome.exe --user-data-dir=C:\\Temp\\firefly-quality-gate-run-xyz\\temp\\prof'),
            self._row(400, 3, r'python tools/quality_gate.py fast'),
        ]
        self.assertEqual(select_reapable_orphans(rows, now=self.NOW, keep="cur"), [])

    def test_cim_creation_date_formats(self):
        """CIM 给的是 ``/Date(殫秒)/``；解错格式等于年龄永远判不了，不扫。"""
        self.assertEqual(_epoch_from_cim("/Date(1794302730490)/"), 1794302730.49)
        self.assertEqual(_epoch_from_cim("2026-11-10T17:25:30.038+08:00"), _epoch_from_cim("2026-11-10 17:25:30"))
        self.assertIsNone(_epoch_from_cim(None))
        self.assertIsNone(_epoch_from_cim("垃圾"))


class ProcessJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="firefly-process-tree-"))

    def tearDown(self) -> None:
        for path in self.tmp.glob("*"):
            path.unlink(missing_ok=True)
        self.tmp.rmdir()

    def _cleanup(self, process) -> None:
        if process.poll() is None:
            kill_process_tree(process)

    def test_job_close_kills_whole_tree(self):
        """作业关闭后，孙进程必须一起没——这条覆盖「门被杀/Ctrl+C」那条路径。"""
        job = ProcessJob(f"firefly-test-job-{os.getpid()}")
        try:
            process, marker = _spawn_parent_with_grandchild(self.tmp)
            # 先挂作业再放行：挂进去之后出生的子进程自动也在作业里（这条就是 Job Object 的价值）。
            if not job.attach(process):
                if job.last_error == 5:
                    self.skipTest(
                        "本机不允许把进程挂进新作业（ACCESS_DENIED）——常见于跑在别的作业/沙箱里；"
                        "这条测试在普通桌面上才有意义"
                    )
                self.fail(f"挂进作业失败：{job.failures}")
            grandchild_pid = _release_and_read_grandchild(process, marker)
            self.assertIsNotNone(grandchild_pid, "孙进程没起来，测试本身有问题")
            self.assertTrue(process_alive(grandchild_pid), "关作业前孙进程应该在跑")
            job.close()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process_alive(grandchild_pid):
                time.sleep(0.1)
            self.assertFalse(
                process_alive(grandchild_pid),
                f"关闭 Job Object 后孙进程 pid={grandchild_pid} 还活着——进程树泄漏（#361）",
            )
            self._cleanup(process)
        finally:
            job.close()

    def test_denied_assignment_is_reported_not_silent(self):
        """挂不上要说出来。悄悄退化成「只剩主动杀树」没人知道，#361 就是这么漏的。"""
        job = ProcessJob(f"firefly-test-denied-{os.getpid()}")
        try:
            if job.handle is None:
                self.assertTrue(job.failures, "作业建不起来时必须留下原因")
                self.assertIn("Job Object", job.status())
                return
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                if job.attach(process):
                    self.assertEqual(job.failures, [])
                    self.assertIn("生效", job.status())
                else:
                    self.assertTrue(job.failures, "挂不上时必须留下原因")
                    self.assertIn("仅主动杀树生效", job.status())
            finally:
                kill_process_tree(process)
        finally:
            job.close()

    def test_kill_process_tree_reaches_grandchild(self):
        """主动杀树路径：孙进程也要没（Chrome 那种 terminate 只杀主进程的情况）。"""
        process, marker = _spawn_parent_with_grandchild(self.tmp)
        grandchild_pid = _release_and_read_grandchild(process, marker)
        try:
            self.assertIsNotNone(grandchild_pid, "孙进程没起来，测试本身有问题")
            kill_process_tree(process)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process_alive(grandchild_pid):
                time.sleep(0.1)
            self.assertFalse(
                process_alive(grandchild_pid),
                f"kill_process_tree 之后孙进程 pid={grandchild_pid} 还活着（#361）",
            )
        finally:
            self._cleanup(process)


ORPHAN_PARENT_CODE = r"""
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
print(child.pid, flush=True)
"""


class OrphanedTreeTests(unittest.TestCase):
    """家长先退出时也要能把后代找回来，但不能拿 PID 复用去赌。

    2026-11-14 那 12 个 ``node --check`` 就是这个形状：父进程已退，孩子还在钉着临时目录。
    ``taskkill /PID 家长 /T`` 这时没用——树是从**活着的**根往下数的。所以
    :func:`kill_process_tree` 自己拿 Toolhelp32 快照按 ppid 数一遍（ppid 是建进程时记下的，
    家长退了也不会改写）。但 ppid 对得上不等于那孩子就是根留下的：PID 会被复用，所以还
    要求孤儿在原根的生存窗口内创建。
    """

    def _spawn_parent(self, job):
        return job.spawn(
            [sys.executable, "-c", ORPHAN_PARENT_CODE],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )

    def test_kill_process_tree_after_parent_exit_reaches_orphan(self):
        job = ProcessJob("orphan-test")
        parent = self._spawn_parent(job)
        try:
            orphan_pid = int((parent.stdout.readline() or "").strip() or 0)
            self.assertGreater(orphan_pid, 0, "没读到孤儿 pid，测试本身有问题")
            parent.wait(timeout=30)
            self.assertFalse(process_alive(parent.pid), "家长应该已经退了")
            self.assertTrue(process_alive(orphan_pid), "家长退了，孩子应该还活着（测试前提）")

            kill_process_tree(parent)

            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process_alive(orphan_pid):
                time.sleep(0.2)
            self.assertFalse(
                process_alive(orphan_pid),
                f"家长退出后 kill_process_tree 没把孤儿 pid={orphan_pid} 带走（#361）",
            )
        finally:
            parent.stdout.close()
            if process_alive(orphan_pid):
                kill_process_tree(orphan_pid)

    @unittest.skipUnless(os.name == "nt", "需要 Windows 的孤儿进程快照")
    def test_browser_launch_cleanup_reaches_child_after_parent_exits(self):
        # 用短命的 Python 夹具模拟浏览器启动器，不启动服务或使用真实浏览器配置。
        parent = browser_popen(
            [sys.executable, "-c", ORPHAN_PARENT_CODE.replace("sleep(120)", "sleep(10)")],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        child_pid = 0
        try:
            # 子进程延续了 stdout 句柄；不能对已退出的父进程等到管道 EOF。
            parent.wait(timeout=5)
            self.assertEqual(parent.returncode, 0)
            child_pid = int(parent.stdout.readline())
            self.assertTrue(process_alive(child_pid), "夹具子进程必须在父进程退出后仍存活")

            kill_process_tree(parent)

            deadline = time.monotonic() + 2
            while process_alive(child_pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(process_alive(child_pid), "浏览器启动器已退出，测试子进程仍残留")
        finally:
            parent.stdout.close()
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=5)
            if child_pid and process_alive(child_pid):
                kill_process_tree(child_pid)

    def test_bare_pid_without_start_time_leaves_orphans_alone(self):
        """裸 pid 没有启动时间就当判据不足：宁可漏，不能凭 ppid 数字杀陌生进程树。

        PID 复用后，那个 pid 可能已经是用户浏览器或编辑器的了——taskkill /T 下去连带整棵
        树都没了，比漏杀严重得多。
        """
        job = ProcessJob("bare-pid-test")
        parent = self._spawn_parent(job)
        orphan_pid = 0
        try:
            orphan_pid = int((parent.stdout.readline() or "").strip() or 0)
            self.assertGreater(orphan_pid, 0, "没读到孤儿 pid，测试本身有问题")
            parent.wait(timeout=30)
            self.assertTrue(process_alive(orphan_pid), "家长退了，孩子应该还活着（测试前提）")

            kill_process_tree(parent.pid)  # 裸 pid：没有创建时间判据

            time.sleep(2.0)
            self.assertTrue(
                process_alive(orphan_pid),
                f"判据不足时不该动孤儿 pid={orphan_pid}（PID 复用保护）",
            )
        finally:
            parent.stdout.close()
            if orphan_pid and process_alive(orphan_pid):
                kill_process_tree(orphan_pid)

    def test_descendant_pids_finds_a_live_child(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertIn(child.pid, descendant_pids(os.getpid()))
        finally:
            kill_process_tree(child)


class LeftoverMarkerTests(unittest.TestCase):
    """清扫只能命中门/端到端自己留下的东西，不能命中「命令行里提到了应用文件」。"""

    def test_bare_app_file_name_does_not_mark_a_process_as_leftover(self):
        snapshot = [
            {
                "pid": 4242,
                "parent_pid": 9999,
                "command_line": "node --check static/js/smart-canvas.js",
                "created_at": 0.0,
            }
        ]
        self.assertEqual(
            select_reapable_orphans(snapshot, now=time.time()),
            [],
            "带应用文件名的工具进程被当成垃圾——用户的真实应用在跑，误杀比泄漏更糟",
        )

    def test_gate_temp_directory_is_still_a_leftover(self):
        snapshot = [
            {
                "pid": 4243,
                "parent_pid": 9999,
                "command_line": "node --check C:/Users/x/AppData/Local/Temp/firefly-quality-gate-run-ab12/workspace/static/js/smart-canvas.js",
                "created_at": 0.0,
            }
        ]
        self.assertEqual(select_reapable_orphans(snapshot, now=time.time()), [4243])


class OrphanSelectionTests(unittest.TestCase):
    """回收孤儿的判据（纯函数层，不用真起进程）。

    PID 会被复用：ppid 等于一个早就退出的根，不等于那孩子是根留下的——可能是同一个 pid
    被新进程拿去之后生的。创建时间对不上就是陌生人，不能杀。
    """

    ROOT_STARTED = 1_800_000_000.0
    ROOT_EXITED = ROOT_STARTED + 10.0

    def test_without_a_complete_parent_lifetime_nothing_is_reaped(self):
        children = [(4245, self.ROOT_STARTED + 5.0)]
        self.assertEqual(select_orphan_children(children, None, self.ROOT_EXITED), [])
        self.assertEqual(select_orphan_children(children, self.ROOT_STARTED, None), [])

    def test_mixed_snapshot_keeps_only_children_born_while_the_parent_lived(self):
        children = [
            (10, self.ROOT_STARTED - 0.5),
            (11, self.ROOT_STARTED),
            (12, self.ROOT_STARTED + 1.0),
            (13, self.ROOT_EXITED),
            (14, self.ROOT_EXITED + 0.5),
            (15, None),
        ]
        self.assertEqual(select_orphan_children(children, self.ROOT_STARTED, self.ROOT_EXITED), [11, 12, 13])

    def test_reaping_keeps_candidate_handle_open_and_leaves_other_processes_alone(self):
        lifetime = {
            120: (self.ROOT_STARTED + 1.0, None),
            130: (self.ROOT_EXITED + 0.5, None),
            140: (self.ROOT_STARTED + 1.0, self.ROOT_EXITED + 1.0),
        }
        kernel = mock.Mock()
        kernel.OpenProcess.side_effect = lambda _access, _inherit, pid: pid * 10 if pid != 15 else None

        def check_handle_is_open(pid, *, process):
            self.assertEqual(pid, 12)
            self.assertIsNone(process)
            kernel.CloseHandle.assert_not_called()

        with (
            mock.patch("tools.process_tree._kernel32", return_value=kernel),
            mock.patch("tools.process_tree.process_parent_map", return_value={12: 11, 13: 11, 14: 11, 15: 11, 16: 99}),
            mock.patch("tools.process_tree._process_lifetime", side_effect=lifetime.__getitem__),
            mock.patch("tools.process_tree._kill_one", side_effect=check_handle_is_open) as kill,
        ):
            _reap_orphan_children(11, self.ROOT_STARTED, self.ROOT_EXITED)
        kill.assert_called_once_with(12, process=None)
        self.assertEqual([call.args[0].value for call in kernel.CloseHandle.call_args_list], [120, 130, 140])

    def test_process_creation_time_reads_a_live_process(self):
        created = process_creation_time(os.getpid())
        self.assertIsNotNone(created)
        self.assertGreater(created, 1_500_000_000.0)
        self.assertLessEqual(created, time.time() + 1.0)


class WorkspaceCleanupTests(unittest.TestCase):
    """#361：临时目录删不动要能被报告看见，不能静默吞。"""

    @unittest.skipUnless(os.name == "nt", "POSIX 上打开着的文件照样删得掉，验不出钉住")
    def test_pinned_file_is_reported_then_cleaned(self):
        with tempfile.TemporaryDirectory(prefix="firefly-workspace-") as outer:
            root = Path(outer) / "run"
            (root / "sub").mkdir(parents=True)
            pinned = root / "sub" / "pinned.txt"
            pinned.write_text("x", encoding="utf-8")
            handle = open(pinned, "r")  # 没 FILE_SHARE_DELETE：Windows 上这个文件删不掉
            try:
                leftovers = remove_execution_workspace(root)
            finally:
                handle.close()
            self.assertTrue(
                any("pinned.txt" in item for item in leftovers),
                f"被钉住的文件必须出现在 leftovers 里，实际：{leftovers}",
            )
            self.assertEqual(remove_execution_workspace(root), [], "放开后应该能删干净")

    def test_clean_directory_reports_nothing(self):
        with tempfile.TemporaryDirectory(prefix="firefly-workspace-") as outer:
            root = Path(outer) / "run"
            (root / "sub").mkdir(parents=True)
            (root / "sub" / "f.txt").write_text("x", encoding="utf-8")
            self.assertEqual(remove_execution_workspace(root), [])
            self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
