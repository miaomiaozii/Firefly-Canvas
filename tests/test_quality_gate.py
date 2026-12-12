import ast
import builtins
import hashlib
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from types import FunctionType, SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from tests.generation_lifecycle_fixture import build_fixture as build_generation_lifecycle_fixture
from tests.test_pre_commit_hook import git as hook_test_git
from tools import quality_gate
from tools.generation_lifecycle_evidence import validate_generation_lifecycle_artifacts
from tools.install_git_hooks import HOOKS_DIR, install as install_git_hooks
from tools.native_browser_evidence import (
    expected_native_focus,
    failed_native_browser_evidence,
    validate_native_browser_artifacts,
)
from tools.native_input_evidence import double_click_evidence, selector_owner_click_evidence
from tools.process_tree import kill_process_tree, process_alive
from tools.quality_gate import (
    _ACTIVE_STEP_PROCESSES,
    EXIT_HOOKS_INSTALLED,
    GUARD_SOURCE,
    MODE_BUDGETS,
    MODE_HANG_LIMITS,
    MODE_STEPS,
    STEP_DEFINITIONS,
    blocking_guard_events,
    build_severity_findings,
    classify_guard_events,
    execution_groups,
    merge_gate_exit_code,
    step_exit_code,
    stop_leaked_children,
    terminate_active_step_processes,
    trusted_node_executable,
    wait_for_process_exit,
)
from tools.quality_gate import BrowserDenyProxy as _ProductionBrowserDenyProxy


ROOT = Path(__file__).resolve().parents[1]
QUALITY_GATE = ROOT / "tools" / "quality_gate.py"


def node_modules_snapshot(repo_root):
    entries = {}

    def visit(path, relative, ancestors):
        info = path.lstat()
        metadata = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        is_link = stat.S_ISLNK(info.st_mode) or os.path.isjunction(path)
        if is_link:
            entries[relative] = (metadata, os.readlink(path))
            if not path.exists():
                return
            info = path.stat()
            metadata = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if stat.S_ISREG(info.st_mode):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()
            entries[relative] = (entries.get(relative), metadata, digest)
        elif stat.S_ISDIR(info.st_mode):
            identity = (info.st_dev, info.st_ino)
            entries[relative] = (entries.get(relative), metadata, "directory")
            if identity not in ancestors:
                with os.scandir(path) as children:
                    for child in children:
                        visit(Path(child.path), relative / child.name, ancestors | {identity})
        elif not is_link:
            entries[relative] = (metadata, "special")

    root = repo_root / "node_modules"
    if os.path.lexists(root):
        visit(root, Path("."), set())
    return entries


@contextmanager
def assert_node_modules_unchanged(test, repo_root):
    before = node_modules_snapshot(repo_root)
    try:
        yield
    finally:
        test.assertEqual(before, node_modules_snapshot(repo_root), "步骤写到了工作仓库的 node_modules")


class CanvasCouplingGateWiringTests(unittest.TestCase):
    def test_fast_parallel_groups_keep_application_and_egress_checks_separate(self):
        names = MODE_STEPS['fast']
        self.assertEqual(execution_groups(names, fast=True), [
            ('parallel', ['javascript-syntax', 'javascript-types', 'canvas-coupling']),
            ('parallel', ['excel-api-smoke', 'surface-contract']),
            ('sequential', ['egress-attribution']),
            ('parallel', ['doc-link-check', 'i18n-validate', 'studio-color-guard']),
        ])
        self.assertEqual(execution_groups(names), [('sequential', [name]) for name in names])

    def test_fast_mode_runs_canvas_coupling_ratchet(self):
        step = "canvas-coupling"
        self.assertIn(step, MODE_STEPS["fast"])
        self.assertEqual(
            STEP_DEFINITIONS[step](sys.executable),
            [sys.executable, "-m", "unittest", "-b", "tests.test_canvas_core_layer", "tests.test_canvas_coupling_report"],
        )


class StudioColorGateWiringTests(unittest.TestCase):
    def test_fast_mode_runs_studio_color_guard(self):
        step = "studio-color-guard"
        self.assertIn(step, MODE_STEPS["fast"])
        self.assertEqual(
            STEP_DEFINITIONS[step](sys.executable),
            [sys.executable, "-m", "unittest", "-b", "tests.test_studio_color_guard"],
        )


class GateTempPaths(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="firefly-quality-gate-test-")
        self.addCleanup(self.temp_dir.cleanup)
        self.fixture_root = Path(self.temp_dir.name) / "repo"
        self.evidence_dir = Path(self.temp_dir.name) / "evidence"


class GuardCacheSwitchPassthroughTests(GateTempPaths):
    def test_guard_cache_switch_reaches_gate_children(self):
        # #745：文档让怀疑缓存时用 FIREFLY_GUARD_CACHE=off 对照，门禁和 L0 的隔离环境不能把它丢掉。
        from tests.scan_guard_cache import GUARD_CACHE_SWITCH

        self.fixture_root.mkdir(parents=True)
        with mock.patch.dict(os.environ, {GUARD_CACHE_SWITCH: "off"}):
            environment = quality_gate.isolated_environment(
                Path(self.temp_dir.name) / "run", self.fixture_root, "http://127.0.0.1:9",
            )
        self.assertEqual(environment.get(GUARD_CACHE_SWITCH), "off")


class GateFixture(GateTempPaths):
    def setUp(self):
        super().setUp()
        (self.fixture_root / "static" / "js").mkdir(parents=True)
        (self.fixture_root / "tests").mkdir()
        (self.fixture_root / "static" / "js" / "smart-canvas.js").write_text(
            "const qualityGateFixture = true;\n",
            encoding="utf-8",
        )
        # Use trusted Node so the inherited-PATH test can detect an attempted override.
        (self.fixture_root / "tests" / "test_canvas_frontend_sources.py").write_text(
            "import subprocess\n"
            "import unittest\n"
            "from pathlib import Path\n\n"
            f"NODE = {trusted_node_executable()!r}\n"
            "ROOT = Path(__file__).resolve().parents[1]\n\n"
            "class CanvasFrontendSourceListTests(unittest.TestCase):\n"
            "    def test_every_canvas_module_passes_node_syntax_check(self):\n"
            "        for script in sorted((ROOT / 'static' / 'js').glob('*.js')):\n"
            "            result = subprocess.run(\n"
            "                [NODE, '--check', str(script)], capture_output=True, text=True,\n"
            "            )\n"
            "            self.assertEqual(result.returncode, 0, script.name + ': ' + result.stderr.strip())\n",
            encoding="utf-8",
        )
        # The minimal fixture exercises gate wiring, not the real analyses.
        for module_name in ("test_canvas_core_layer.py", "test_canvas_coupling_report.py", "test_studio_color_guard.py"):
            (self.fixture_root / "tests" / module_name).write_text(
                "import unittest\nclass CanvasFixture(unittest.TestCase):\n"
                "    def test_wiring(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
        # Keep the egress step present without sending any traffic in the fixture.
        (self.fixture_root / "tests" / "test_product_egress_attribution.py").write_text(
            "import unittest\n\n"
            "class EgressAttributionProbeStub(unittest.TestCase):\n"
            "    def test_stub(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        # The minimal workspace does not include the product's codegen inputs (#356).
        (self.fixture_root / "tests" / "test_tool_surface_consistency.py").write_text(
            "import unittest\n\n"
            "class SourceSameOriginTests(unittest.TestCase):\n"
            "    def test_stub(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        (self.fixture_root / "tools").mkdir(exist_ok=True)
        (self.fixture_root / "tools" / "doc_link_check.py").write_text(
            "import sys\n"
            "print('doc-link-check fixture stub')\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        (self.fixture_root / "static" / "js" / "i18n").mkdir(parents=True, exist_ok=True)
        (self.fixture_root / "static" / "js" / "i18n" / "validate-i18n.js").write_text(
            "console.log('i18n ok: fixture stub');\n",
            encoding="utf-8",
        )
        (self.fixture_root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import unittest\n\n"
            "class FixtureContract(unittest.TestCase):\n"
            "    def test_quality_gate_environment_is_isolated(self):\n"
            "        import os\n"
            "        from pathlib import Path\n"
            "        self.assertEqual(os.environ.get('FIREFLY_TEST_MODE'), '1')\n"
            "        self.assertTrue(Path(os.environ['FIREFLY_RUNTIME_ROOT']).is_dir())\n"
            "        self.assertTrue(Path(os.environ['FIREFLY_PROJECTS_ROOT']).is_dir())\n",
            encoding="utf-8",
        )
        for module_name in ("test_excel_importer.py", "test_excel_export.py"):
            (self.fixture_root / "tests" / module_name).write_text(
                "import unittest\n\n"
                "class FixtureExcelContract(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
        # The real offline type check is exercised separately against a complete workspace.
        (self.fixture_root / "tests" / "test_javascript_types.py").write_text(
            "import unittest\n\n"
            "class JavaScriptTypeCheckFixture(unittest.TestCase):\n"
            "    def test_noop_wiring(self): self.assertTrue(True)\n",
            encoding="utf-8",
        )
        if self.uses_git:
            self.init_git()

    uses_git = True

    def init_git(self):
        subprocess.run(
            ["git", "init", "--quiet"],
            cwd=self.fixture_root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def run_gate(self, mode="fast", evidence_dir=None, **environment):
        env = os.environ.copy()
        env.update(environment)
        return subprocess.run(
            [
                sys.executable,
                str(QUALITY_GATE),
                mode,
                "--repo-root",
                str(self.fixture_root),
                "--evidence-dir",
                str(evidence_dir or self.evidence_dir),
            ],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )

    def report(self):
        return json.loads((self.evidence_dir / "report.json").read_text(encoding="utf-8"))


@dataclass
class StepResponse:
    returncode: int = 0
    stdout: str | bytes = ""
    stderr: str | bytes = ""
    timed_out: bool = False


class FixtureProcess:
    def __init__(self, command, response):
        self.command = command
        self.returncode = response.returncode
        self.response = response
        self.stopped = False

    def communicate(self, timeout):
        if self.response.timed_out and not self.stopped:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.response.stdout, self.response.stderr

    def stop(self):
        self.stopped = True


class InProcessGateFixture(GateFixture):
    """Run the real scheduler and report writer without launching test steps."""

    uses_git = False

    @staticmethod
    def copy_fixture_workspace(repo_root, workspace_root):
        shutil.copytree(repo_root, workspace_root)
        return sum(path.is_file() for path in workspace_root.rglob("*"))

    def run_gate(self, mode="fast", evidence_dir=None, *, spawn=None, verify_git=False,
                 proxy_factory=None, **environment):
        def spawn_step(command, repo_root, step_environment):
            response = spawn(command, repo_root, step_environment) if spawn else None
            return FixtureProcess(command, response or StepResponse())

        argv = [mode, "--repo-root", str(self.fixture_root), "--evidence-dir", str(evidence_dir or self.evidence_dir)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with ExitStack() as stack:
            if verify_git:
                self.init_git()
            else:
                stack.enter_context(mock.patch.object(quality_gate, "git_state", return_value={
                    "available": True, "dirty": False, "entries": [], "fingerprints": {},
                }))
                stack.enter_context(mock.patch.object(
                    quality_gate, "create_execution_workspace", self.copy_fixture_workspace,
                ))
            stack.enter_context(mock.patch.dict(os.environ, environment))
            stack.enter_context(mock.patch.object(quality_gate, "_spawn_step", spawn_step))
            stack.enter_context(mock.patch.object(quality_gate, "stop_process_tree", FixtureProcess.stop))
            stack.enter_context(mock.patch.object(quality_gate, "gate_leftover_processes", return_value=[]))
            if proxy_factory is None:
                proxy_factory = lambda _: nullcontext(SimpleNamespace(url="http://127.0.0.1:41080"))
            stack.enter_context(mock.patch.object(quality_gate, "BrowserDenyProxy", side_effect=proxy_factory))
            stack.enter_context(redirect_stdout(stdout))
            stack.enter_context(redirect_stderr(stderr))
            returncode = quality_gate.main(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout.getvalue(), stderr.getvalue())


class GateWiringTests(unittest.TestCase):
    def test_egress_attribution_probe_runs_in_fast(self):
        # #232: the real product probe must produce process-tree attribution evidence.
        step = "egress-attribution"
        self.assertIn(step, MODE_STEPS["fast"])
        self.assertIn("tests.test_product_egress_attribution", STEP_DEFINITIONS[step](sys.executable))

    def test_javascript_syntax_step_covers_every_canvas_module(self):
        # #167: the frontend test owns the list of canvas modules checked for syntax.
        command = STEP_DEFINITIONS["javascript-syntax"](sys.executable)
        self.assertIn("tests.test_canvas_frontend_sources", command)
        self.assertNotIn("static/js/smart-canvas.js", " ".join(command))
        self.assertIn("javascript-syntax", MODE_STEPS["fast"])

    def test_javascript_types_step_registered_after_syntax_in_fast(self):
        step = "javascript-types"
        self.assertIn("tests.test_javascript_types", STEP_DEFINITIONS[step](sys.executable))
        steps = MODE_STEPS["fast"]
        self.assertEqual(steps.index(step), steps.index("javascript-syntax") + 1)

    def test_tabbit_e2e_suite_wires_mouse_scenario(self):
        # #360: discover scenario_*.sh so adding a suite cannot leave it unwired.
        from tests import tabbit_e2e_evidence

        root = Path(__file__).resolve().parents[1]
        on_disk = {f"tools/e2e/{p.name}" for p in (root / "tools" / "e2e").glob("scenario_*.sh")}
        self.assertEqual(set(tabbit_e2e_evidence.SCENARIO_SCRIPTS), on_disk,
                         "tools/e2e/ 下的 scenario_*.sh 必须全部接进入口，新增套件不需要改入口")
        self.assertIn(tabbit_e2e_evidence.QA_SCRIPT, tabbit_e2e_evidence.ENTRY_SCRIPTS,
                      "e2e_qa.sh 也是写型入口（#360），不能从入口漏掉")
        self.assertEqual(set(tabbit_e2e_evidence.ENTRY_SCRIPTS),
                         set(tabbit_e2e_evidence.SCENARIO_TIMEOUTS),
                         "每个入口都要有自己那份超时预算（#360：预算按套件拆）")
        self.assertEqual(
            on_disk & {
                "tools/e2e/scenario_keys.sh",
                "tools/e2e/scenario_delete_undo.sh",
                "tools/e2e/scenario_ux_rules.sh",
                "tools/e2e/scenario_mouse.sh",
            },
            {
                "tools/e2e/scenario_keys.sh",
                "tools/e2e/scenario_delete_undo.sh",
                "tools/e2e/scenario_ux_rules.sh",
                "tools/e2e/scenario_mouse.sh",
            },
            "#310 那四套不能从清单里掉出去",
        )
        for script in tabbit_e2e_evidence.SCENARIO_SCRIPTS:
            self.assertTrue((root / script).is_file(), f"套件脚本缺失: {script}")

    def test_all_browser_runners_resolve_their_repo_root(self):
        # A checkout must never load another checkout's assets (#172).
        offenders = []
        for runner in sorted((ROOT / "tests").glob("*browser*.py")):
            if "Firefly-Canvas" in runner.read_text(encoding="utf-8"):
                offenders.append(runner.name)
        self.assertEqual([], offenders)

    def test_standalone_browser_runner_arguments_match_their_launch_contract(self):
        # #377: default launchers must not fail at argparse before exercising the product.
        artifact_runners = {
            "core_surface_browser.py",
            "project_linked_generation_native_browser.py",
            "generation_lifecycle_browser.py",
            "composer_flow_native_browser.py",
            "edge_compatibility_browser.py",
        }
        default_runners = {
            "excel_import_browser.py",
            "conversation_browser.py",
            "layers_panel_browser.py",
            *self.canvas_runners,
        }
        for name in sorted(artifact_runners | default_runners):
            with self.subTest(runner=name):
                tree = ast.parse((ROOT / "tests" / name).read_text(encoding="utf-8"))
                required_flags = {
                    node.args[0].value
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_argument"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and any(
                        keyword.arg == "required"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True
                        for keyword in node.keywords
                    )
                }
                self.assertLessEqual(
                    required_flags, {"--artifacts-dir"} if name in artifact_runners else set()
                )

    canvas_runners = (
        "canvas_boundaries_browser.py",
        "video_failure_browser.py",
        "node_flow_browser.py",
        "canvas_project_gone_browser.py",
        "ws_stats_reconnect_browser.py",
    )

    def test_canvas_browser_runners_resolve_their_repo_root(self):
        for name in self.canvas_runners:
            with self.subTest(runner=name):
                source = (ROOT / "tests" / name).read_text(encoding="utf-8")
                self.assertNotIn("Firefly-Canvas", source)
                self.assertIn("Path(__file__).resolve().parents[1]", source)

    def test_every_browser_harness_that_spawns_kills_process_trees(self):
        # #361: terminating only the browser launcher leaves renderer/crashpad children alive.
        offenders = []
        for runner in sorted((ROOT / "tests").glob("*browser*.py")):
            if runner.name == "test_browser_process.py":  # Contains synthetic launch examples.
                continue
            source = runner.read_text(encoding="utf-8")
            if ("Popen(" in source or "browser_popen(" in source) and "process_tree" not in source:
                offenders.append(runner.name)
        self.assertEqual([], offenders, "起子进程的 browser 夹具必须走 kill_process_tree")

    def test_canvas_interactions_evidence_stays_out_of_the_gate(self):
        for name in ("canvas-interactions-evidence", "canvas-interactions"):
            self.assertNotIn(name, STEP_DEFINITIONS)
            self.assertNotIn(name, MODE_STEPS["fast"])

    def test_fast_runs_only_the_excel_api_smoke(self):
        step = "excel-api-smoke"
        self.assertIn(step, MODE_STEPS["fast"])
        self.assertEqual(STEP_DEFINITIONS[step](sys.executable), [
            sys.executable, "-m", "unittest", "tests.test_excel_importer", "tests.test_excel_export",
        ])

    def test_gate_configures_only_fast_and_its_nine_steps(self):
        self.assertEqual(MODE_BUDGETS, {"fast": 30})
        self.assertEqual(MODE_HANG_LIMITS, {"fast": 300})
        self.assertEqual(MODE_STEPS, {"fast": (
            "javascript-syntax",
            "javascript-types",
            "canvas-coupling",
            "excel-api-smoke",
            "surface-contract",
            "egress-attribution",
            "doc-link-check",
            "i18n-validate",
            "studio-color-guard",
        )})
        self.assertCountEqual(STEP_DEFINITIONS, MODE_STEPS["fast"])

    def test_native_focus_contract_recognizes_only_project_roundtrip_controls(self):
        accepted = [
            {"action": "click", "selector": "#showCreate", "focus_after": "button#showCreate.button.primary"},
            {"action": "click", "selector": "#projectName", "focus_after": "input#projectName"},
            {"action": "click", "selector": '#createForm button[type="submit"]', "focus_after": "button.button.primary"},
            {"action": "click", "selector": '#createMenu [data-create-type="prompt"]', "focus_after": "button.create-card"},
            {"action": "click", "selector": ".smart-back", "focus_after": "button.smart-back"},
            {"action": "click", "selector": "#projectGrid .project-card:nth-child(1) .project-open", "focus_after": "button.project-open"},
            {"action": "click", "selector": "#projectGrid .project-card:nth-child(1) .project-duplicate", "focus_after": "button.project-action.project-duplicate"},
            {"action": "click", "selector": "#projectGrid .project-card:nth-child(1) .project-cleanup-preview", "focus_after": "button.project-action.project-cleanup-preview"},
            {"action": "click", "selector": "#projectGrid .project-card:nth-of-type(1) .project-more", "focus_after": "button#project-more-seed.tool-button.tool-icon.project-more"},
            {"action": "click", "selector": "#closeCleanupPreview", "focus_after": "button#closeCleanupPreview.button.secondary"},
            {"action": "click", "selector": "#confirmCleanup", "focus_after": "button#confirmCleanup.button.danger"},
            {"action": "keyboard", "observed_target": "input#projectName", "focus_after": "input#projectName"},
        ]
        self.assertTrue(all(expected_native_focus(operation) for operation in accepted))
        self.assertFalse(
            expected_native_focus(
                {"action": "keyboard", "observed_target": "input#untrusted", "focus_after": "input#untrusted"}
            )
        )
        self.assertFalse(
            expected_native_focus(
                {
                    "action": "click",
                    "selector": "#projectGrid .project-card:nth-child(1) .project-duplicate",
                    "focus_after": "button.project-action.project-delete",
                }
            )
        )


class GateContractIntegrationTests(GateFixture):
    def test_real_unittest_failure_preserves_the_first_failure(self):
        surface = self.fixture_root / "tests" / "test_product_surface_behavior.py"
        surface.write_text(
            "import unittest\n"
            "class SurfaceContract(unittest.TestCase):\n"
            "    def test_failure(self): self.fail('intentional surface contract failure')\n",
            encoding="utf-8",
        )
        egress = self.fixture_root / "tests" / "test_product_egress_attribution.py"
        egress.write_text(
            "import unittest\n"
            "class EgressContract(unittest.TestCase):\n"
            "    def test_failure(self): self.fail('intentional later failure')\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(report["first_failure"]["status"], "failed")
        steps = {step["name"]: step for step in report["steps"]}
        self.assertIn("tests.test_product_surface_behavior", steps["surface-contract"]["command"])
        self.assertIn("intentional surface contract failure", steps["surface-contract"]["stderr_tail"])
        self.assertEqual(steps["egress-attribution"]["status"], "failed")
        self.assertIn("intentional later failure", steps["egress-attribution"]["stderr_tail"])

    def test_fast_denies_and_attributes_an_unrelated_executable(self):
        executable = "unrelated-gate-fixture.exe"
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import os\n"
            "import sitecustomize\n"
            "import subprocess\n"
            "import unittest\n"
            "from pathlib import Path\n\n"
            "class BoundaryContract(unittest.TestCase):\n"
            "    def test_unrelated_subprocess_is_denied(self):\n"
            "        run = Path(__file__).resolve().parents[2]\n"
            "        self.assertEqual(Path(sitecustomize.__file__).resolve(), run / 'guard' / 'sitecustomize.py')\n"
            "        self.assertEqual(Path(os.environ['FIREFLY_RUNTIME_ROOT']).resolve(),\n"
            "                         run / 'steps' / 'surface-contract' / 'runtime')\n"
            "        with self.assertRaises(PermissionError):\n"
            f"            subprocess.run([{executable!r}], check=False)\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(next(step["status"] for step in report["steps"] if step["name"] == "i18n-validate"), "passed")
        subprocess_events = [
            event
            for event in report["guard_events"]
            if event.get("kind") == "subprocess-executable" and event.get("target") == executable
        ]
        self.assertTrue(subprocess_events, report["guard_events"])
        self.assertTrue(
            all(isinstance(event.get("pid"), int) and event["pid"] > 0 for event in subprocess_events),
            f'守卫事件没带 pid：{subprocess_events}',
        )
        self.assertTrue(all(event["attributed_by"] == "process-tree" for event in subprocess_events))


class GateTerminationTests(InProcessGateFixture):
    def setUp(self):
        super().setUp()
        self.elapsed = 0.0
        # Only the gate's clock is synthetic; subprocess and thread waits use real time.
        self.enterContext(mock.patch.object(quality_gate, "time", SimpleNamespace(
            monotonic=lambda: self.elapsed, time=time.time,
        )))

    def assert_termination(self, report, **changes):
        expected = {
            "all_configured_steps_passed": True,
            "no_real_or_boundary_failures": True,
            "mode_budget_exceeded": False,
            "incomplete_steps": [],
            "failed_steps": [],
            "precondition_failures": [],
            "s0_boundary_failure": False,
            "retry_detected": False,
            "worktree_changed": False,
        }
        self.assertEqual(report.get("termination"), expected | changes)

    def test_clean_gate_completed_every_configured_step(self):
        result = self.run_gate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        self.assertIsNone(report["first_failure"])
        self.assert_termination(report)

    def test_slow_step_past_the_budget_is_not_killed_and_only_warns(self):
        def spawn(command, _root, _environment):
            if command == STEP_DEFINITIONS["javascript-types"](sys.executable):
                self.elapsed = 45.0

        result = self.run_gate(spawn=spawn, FIREFLY_QUALITY_GATE_PARALLEL_WORKERS="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[warning] fast", result.stderr)
        self.assertIn('"budget_exceeded": true', result.stdout)
        report = self.report()
        self.assertEqual(report["verdict"], "passed")
        self.assertIsNone(report["first_failure"])
        self.assertEqual([step["name"] for step in report["steps"]], list(MODE_STEPS["fast"]))
        self.assertTrue(all(step["status"] == "passed" for step in report["steps"]))
        self.assert_termination(report, mode_budget_exceeded=True)

    def test_finalization_past_the_budget_only_warns(self):
        git_state = quality_gate.git_state
        snapshots = []

        def slow_final_snapshot(root):
            snapshot = git_state(root)
            snapshots.append(snapshot)
            if len(snapshots) == 2:
                self.elapsed = 31.0
            return snapshot

        with mock.patch.object(quality_gate, "git_state", side_effect=slow_final_snapshot):
            result = self.run_gate(verify_git=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[warning] fast", result.stderr)
        report = self.report()
        self.assertEqual(report["effective_budget_seconds"], 30)
        self.assertIsNone(report["first_failure"])
        self.assertTrue(all(step["status"] == "passed" for step in report["steps"]))
        self.assert_termination(report, mode_budget_exceeded=True)

    def test_evidence_write_past_the_budget_only_warns(self):
        write_report = quality_gate.write_report

        def slow_write(evidence_dir, report):
            write_report(evidence_dir, report)
            self.elapsed = 31.0

        with mock.patch.object(quality_gate, "write_report", side_effect=slow_write) as writer:
            result = self.run_gate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[warning] fast", result.stderr)
        self.assertEqual(writer.call_count, 2)
        report = self.report()
        self.assertEqual(report["final_exit_code"], 0)
        self.assertIsNone(report["first_failure"])
        self.assert_termination(report, mode_budget_exceeded=True)

    def test_child_timeout_is_a_hang_not_a_budget_overrun(self):
        def spawn(command, _root, _environment):
            if command == STEP_DEFINITIONS["surface-contract"](sys.executable):
                return StepResponse(timed_out=True)

        result = self.run_gate(
            spawn=spawn, FIREFLY_TEST_MODE="1", FIREFLY_QUALITY_GATE_TEST_HANG_LIMIT_SECONDS="8",
        )

        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["budget_seconds"], 30)
        self.assertEqual(report["hang_limit_seconds"], 300)
        self.assertEqual(report["effective_hang_limit_seconds"], 8)
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(report["first_failure"]["status"], "timed-out")
        self.assert_termination(
            report, all_configured_steps_passed=False,
            incomplete_steps=[{"name": "surface-contract", "reason": "in-flight-timeout"}],
        )

    def test_failure_timeout_queue_and_omission_are_all_reported(self):
        launched = []

        def spawn(command, _root, _environment):
            launched.append(command)
            if command == STEP_DEFINITIONS["javascript-syntax"](sys.executable):
                return StepResponse(returncode=7)
            if command == STEP_DEFINITIONS["javascript-types"](sys.executable):
                self.elapsed = 301.0
                return StepResponse(timed_out=True)

        result = self.run_gate(spawn=spawn, FIREFLY_QUALITY_GATE_PARALLEL_WORKERS="1")

        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertEqual(launched, [STEP_DEFINITIONS[name](sys.executable) for name in MODE_STEPS["fast"][:2]])
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "javascript-syntax")
        self.assertEqual(report["first_failure"]["exit_code"], 7)
        self.assert_termination(
            report, all_configured_steps_passed=False, no_real_or_boundary_failures=False,
            mode_budget_exceeded=True, failed_steps=["javascript-syntax"],
            incomplete_steps=[
                {"name": "javascript-types", "reason": "in-flight-timeout"},
                {"name": "canvas-coupling", "reason": "hang-limit-before-worker"},
                {"name": "excel-api-smoke", "reason": "hang-limit-before-group"},
                {"name": "surface-contract", "reason": "hang-limit-before-group"},
                *({"name": name, "reason": "omitted-after-hang-limit"} for name in MODE_STEPS["fast"][5:]),
            ],
        )

    def test_precondition_failure_is_not_a_completed_step_failure(self):
        def spawn(command, _root, _environment):
            if command == STEP_DEFINITIONS["surface-contract"](sys.executable):
                raise OSError("fixture child unavailable")

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(report["first_failure"]["status"], "precondition-failed")
        self.assert_termination(
            report, all_configured_steps_passed=False, no_real_or_boundary_failures=False,
            precondition_failures=["surface-contract"],
            incomplete_steps=[{"name": "surface-contract", "reason": "precondition-failed"}],
        )

    def test_anonymous_s0_retry_worktree_drift_and_late_budget_are_independent(self):
        guard_environment = {}
        secret = "phase-b-retry-private-sentinel"

        def proxy_factory(sink):
            guard_environment[_GUARD_SINK] = str(sink)
            return nullcontext(SimpleNamespace(url="http://127.0.0.1:41080"))

        def spawn(command, _root, environment):
            if command == STEP_DEFINITIONS["surface-contract"](sys.executable):
                _deny_synthetic_proxy_request(guard_environment, "CONNECT", "anonymous.invalid:443", "anonymous.invalid:443")
                Path(environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"]).write_text(
                    json.dumps({"attempt": 2, "reason": secret}) + "\n", encoding="utf-8",
                )
                (self.fixture_root / "static" / "js" / "smart-canvas.js").write_text(
                    "const changedDuringGate = true;\n", encoding="utf-8",
                )

        write_report = quality_gate.write_report

        def slow_write(evidence_dir, report):
            write_report(evidence_dir, report)
            self.elapsed = 31.0

        with mock.patch.object(quality_gate, "write_report", side_effect=slow_write):
            result = self.run_gate(spawn=spawn, proxy_factory=proxy_factory, verify_git=True, GITHUB_TOKEN=secret)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(report["guard_attribution"]["blocking"], [
            {"kind": "network", "target": "<redacted>", "pid": None,
             "step": None, "attributed_by": "unattributed"},
        ])
        self.assertTrue(report["dirty_worktree"]["changed_during_run"])
        self.assertNotIn(secret, json.dumps(report))
        self.assert_termination(
            report, all_configured_steps_passed=False, no_real_or_boundary_failures=False,
            mode_budget_exceeded=True, s0_boundary_failure=True, retry_detected=True, worktree_changed=True,
        )


class GateOutcomeTests(InProcessGateFixture):
    @staticmethod
    def _append_outcome_event(event_path, event):
        with Path(event_path).open("a", encoding="utf-8") as events:
            events.write(json.dumps(event) + "\n")

    @staticmethod
    def _fail_javascript_syntax(command, _repo_root, _environment):
        if list(command) == STEP_DEFINITIONS["javascript-syntax"](sys.executable):
            return StepResponse(returncode=1, stderr="SyntaxError: Unexpected token ';'\n")

    def test_fast_mode_runs_isolated_syntax_and_contract_steps_and_reports_dirty_tree(self):
        app_steps = ("excel-api-smoke", "surface-contract")
        observed = {}

        def spawn(command, _repo_root, environment):
            for name in app_steps:
                if list(command) != STEP_DEFINITIONS[name](sys.executable):
                    continue
                self.assertEqual(environment.get("FIREFLY_TEST_MODE"), "1")
                paths = {key: Path(environment[key]) for key in (
                    "HOME", "USERPROFILE", "TMP", "TEMP", "FIREFLY_RUNTIME_ROOT", "FIREFLY_PROJECTS_ROOT",
                )}
                self.assertTrue(all(path.is_dir() for path in paths.values()))
                observed[name] = paths

        result = self.run_gate(spawn=spawn, verify_git=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set(observed), set(app_steps))
        self.assertTrue(set(observed[app_steps[0]].values()).isdisjoint(observed[app_steps[1]].values()))
        report = self.report()
        self.assertEqual(report["mode"], "fast")
        self.assertEqual(report["budget_seconds"], 30)
        self.assertEqual(report["verdict"], "passed")
        self.assertEqual(
            [step["name"] for step in report["steps"]],
            [
                "javascript-syntax", "javascript-types", "canvas-coupling", "excel-api-smoke",
                "surface-contract", "egress-attribution", "doc-link-check", "i18n-validate",
                "studio-color-guard",
            ],
        )
        self.assertTrue(all(step["status"] == "passed" for step in report["steps"]))
        self.assertTrue(report["dirty_worktree"]["before"]["dirty"])
        self.assertFalse(report["dirty_worktree"]["changed_during_run"])
        self.assertEqual(Path(report["evidence_dir"]), self.evidence_dir.resolve())
        self.assertIn("final_exit_code", report)

    def test_fast_mode_keeps_running_later_steps_after_an_early_failure(self):
        result = self.run_gate(mode="fast", spawn=self._fail_javascript_syntax)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["verdict"], "failed")
        self.assertEqual(
            [step["name"] for step in report["steps"]], list(MODE_STEPS["fast"])
        )
        by_name = {step["name"]: step for step in report["steps"]}
        self.assertEqual(by_name["javascript-syntax"]["status"], "failed")
        self.assertEqual(report["first_failure"]["name"], "javascript-syntax")
        for name in MODE_STEPS["fast"][1:]:
            self.assertEqual(
                by_name[name]["status"],
                "passed",
                f"{name} 该照样跑完并绿：{by_name[name]['stderr_tail']}",
            )
        # Hooks need both outcomes in stderr without opening the report (#370).
        self.assertIn("[failed] javascript-syntax", result.stderr)
        self.assertIn("[passed] doc-link-check", result.stderr)

    def test_fast_parallel_groups_report_one_injected_failure_without_losing_other_steps(self):
        for failed_name in ("javascript-syntax", "excel-api-smoke", "i18n-validate"):
            with self.subTest(step=failed_name):
                failing_command = STEP_DEFINITIONS[failed_name](sys.executable)

                def spawn(command, _repo_root, _environment):
                    if list(command) == failing_command:
                        return StepResponse(returncode=7, stderr="isolated step failure")

                result = self.run_gate(mode="fast", spawn=spawn)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                report = self.report()
                self.assertEqual(report["first_failure"]["name"], failed_name)
                self.assertEqual(report["first_failure"]["exit_code"], 7)
                self.assertEqual([
                    (step["name"], step["status"], step.get("parallel_group", False))
                    for step in report["steps"]
                ], [
                    (name, "failed" if name == failed_name else "passed", name != "egress-attribution")
                    for name in MODE_STEPS["fast"]
                ])

    def test_fast_mode_reports_every_failing_step_not_just_the_first(self):
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, repo_root, environment):
            if list(command) == surface_command:
                return StepResponse(returncode=1, stderr="AssertionError: surface contract sentinel\n")
            return self._fail_javascript_syntax(command, repo_root, environment)

        result = self.run_gate(mode="fast", spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        red = [step["name"] for step in report["steps"] if step["status"] != "passed"]
        self.assertEqual(red, ["javascript-syntax", "surface-contract"])
        self.assertEqual(report["first_failure"]["name"], "javascript-syntax")

    def test_parallel_group_boundary_event_does_not_redden_sibling_steps(self):
        violation = {"kind": "subprocess-executable", "target": "<redacted>"}
        offender_name = "surface-contract"
        offender_command = STEP_DEFINITIONS[offender_name](sys.executable)

        def spawn(command, _repo_root, environment):
            if list(command) == offender_command:
                # A caught denial leaves a private guard record but the child exits 0 (#174).
                self._append_outcome_event(
                    environment["FIREFLY_QUALITY_GATE_GUARD_EVENTS"],
                    {**violation, "pid": 12345, "ppid": os.getpid(), "exe": "<redacted>"},
                )

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        with self.subTest(phase="step-isolation"):
            steps = {step["name"]: step for step in report["steps"]}
            offender = steps[offender_name]
            self.assertTrue(offender["parallel_group"])
            self.assertEqual(offender["status"], "failed", offender.get("stderr_tail") or "")
            self.assertEqual(offender["exit_code"], 1)
            self.assertIn(
                (violation["kind"], violation["target"]),
                {(event["kind"], event["target"]) for event in offender["guard_events"]},
            )
            self.assertEqual(report["first_failure"]["name"], offender_name)
            for name in (name for name in MODE_STEPS["fast"] if name != offender_name):
                step = steps[name]
                self.assertEqual(
                    step["status"],
                    "passed",
                    f"{name} 被同组其它步骤的越界事件改红：{step.get('stderr_tail') or ''}",
                )
                self.assertEqual(step["exit_code"], 0, name)
                self.assertNotIn(
                    (violation["kind"], violation["target"]),
                    {(event["kind"], event["target"]) for event in step["guard_events"]},
                    f"{name} 的 guard_events 里出现了不属于它的边界事件",
                )
            self.assertIn(
                violation,
                [
                    {"kind": event.get("kind"), "target": event.get("target")}
                    for event in report["guard_events"]
                ],
            )
        with self.subTest(phase="verdict-reasons"):
            reasons = "\n".join(report["verdict_reasons"])
            self.assertIn(violation["kind"], reasons)
            self.assertIn(violation["target"], reasons)
            self.assertIn(offender_name, reasons)

    def test_evidence_directory_inside_repo_is_rejected_without_mutating_it(self):
        evidence_dir = self.fixture_root / "gate-evidence"

        result = self.run_gate(evidence_dir=evidence_dir)

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(evidence_dir.exists())

    def test_parent_secrets_are_redacted_from_process_output_evidence(self):
        secret = "s3cr3t"
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, _repo_root, environment):
            if list(command) == surface_command:
                self._append_outcome_event(
                    environment["FIREFLY_QUALITY_GATE_GUARD_EVENTS"],
                    {"kind": "subprocess-executable", "target": secret},
                )
                self._append_outcome_event(
                    environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"],
                    {secret: "must be redacted"},
                )
                return StepResponse(stdout=secret + "\n")

        result = self.run_gate(spawn=spawn, GITHUB_TOKEN=secret)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        serialized_report = json.dumps(self.report())
        self.assertNotIn(secret, serialized_report)
        self.assertIn("[REDACTED]", serialized_report)

    def test_retry_evidence_is_reported_as_failure_instead_of_green(self):
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, _repo_root, environment):
            if list(command) == surface_command:
                self._append_outcome_event(
                    environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"],
                    {"attempt": 2, "reason": "fixture retry"},
                )

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(
            (self.evidence_dir / "report.json").is_file(),
            result.stdout + result.stderr,
        )
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(report["retry_events"], [{"attempt": 2, "reason": "fixture retry"}])

    def test_parallel_step_retry_is_private_and_preserves_first_failure(self):
        source = "surface-contract"
        later = "egress-attribution"
        retry_event = {"attempt": 2}
        source_command = STEP_DEFINITIONS[source](sys.executable)
        later_command = STEP_DEFINITIONS[later](sys.executable)

        def spawn(command, _repo_root, environment):
            if list(command) == source_command:
                self._append_outcome_event(environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"], retry_event)
            if list(command) == later_command:
                return StepResponse(returncode=7, stderr="later failure")

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        steps = {step["name"]: step for step in report["steps"]}
        self.assertTrue(steps[source]["parallel_group"])
        self.assertEqual(steps[source]["status"], "failed")
        self.assertEqual(steps[source]["retry_events"], [retry_event])
        self.assertEqual(steps["excel-api-smoke"]["status"], "passed")
        self.assertEqual(steps["excel-api-smoke"]["retry_events"], [])
        self.assertEqual(steps[later]["status"], "failed")
        self.assertEqual(report["retry_events"], [retry_event])
        self.assertEqual(report["first_failure"]["name"], source)

    def test_utf8_step_output_is_captured_without_crashing_the_gate(self):
        expected_output = "quality evidence: \U0001f525"
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, _repo_root, _environment):
            if list(command) == surface_command:
                return StepResponse(stdout=(expected_output + "\n").encode("utf-8"))

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        surface_step = next(
            step for step in self.report()["steps"] if step["name"] == "surface-contract"
        )
        self.assertIn(expected_output, surface_step["stdout_tail"])

    def test_steps_run_in_a_snapshot_and_cannot_modify_an_already_dirty_file(self):
        relative_target = Path("static/js/smart-canvas.js")
        target = self.fixture_root / relative_target
        target.parent.mkdir(parents=True, exist_ok=True)
        original_content = b"const qualityGateFixture = true;\n"
        target.write_bytes(original_content)
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)
        mutated = False

        def spawn(command, repo_root, _environment):
            nonlocal mutated
            if list(command) == surface_command:
                snapshot_target = Path(repo_root) / relative_target
                self.assertEqual(snapshot_target.read_bytes(), original_content)
                snapshot_target.write_bytes(b"const mutatedDuringGate = true;\n")
                mutated = True

        result = self.run_gate(spawn=spawn, verify_git=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(mutated, "surface-contract did not make the snapshot write")
        self.assertEqual(target.read_bytes(), original_content)
        report = self.report()
        self.assertFalse(report["dirty_worktree"]["changed_during_run"])
        self.assertTrue(report["execution_workspace"]["isolated"])

    def test_skipped_contract_is_reported_as_failure_instead_of_green(self):
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, _repo_root, _environment):
            if list(command) == surface_command:
                return StepResponse(stderr="s\n\nRan 1 test in 0.000s\n\nOK (skipped=1)\n")

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        contract = next(step for step in report["steps"] if step["name"] == "surface-contract")
        self.assertEqual(contract["status"], "failed")
        self.assertEqual(contract["unittest"]["skipped"], 1)
        self.assertEqual(report["first_failure"]["name"], "surface-contract")

    def test_explicit_skip_marker_is_failure_instead_of_green(self):
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, _repo_root, _environment):
            if list(command) == surface_command:
                return StepResponse(stdout="SKIPPED: fixture prerequisite unavailable\n")

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        contract = next(step for step in report["steps"] if step["name"] == "surface-contract")
        self.assertTrue(contract["reported_skip"])
        self.assertEqual(contract["status"], "failed")

    def test_failed_non_critical_step_records_s2_finding_without_changing_verdict(self):
        result = self.run_gate(spawn=self._fail_javascript_syntax)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "javascript-syntax")
        s2_findings = [
            finding
            for finding in report["severity_frequency_findings"]
            if finding["severity"] == "S2"
        ]
        self.assertTrue(s2_findings)
        self.assertEqual(s2_findings[0]["step"], "javascript-syntax")
        self.assertEqual(s2_findings[0]["frequency"], "FU")
        self.assertEqual(s2_findings[0]["observations"], 1)

    def test_guard_and_evidence_retry_are_classified_s0_and_s1(self):
        surface_command = STEP_DEFINITIONS["surface-contract"](sys.executable)

        def spawn(command, _repo_root, environment):
            if list(command) == surface_command:
                guard = _isolated_python_guard(environment)
                with self.assertRaises(PermissionError) as denied:
                    guard.socket.create_connection(("provider.invalid", 443), timeout=0.1)
                self._append_outcome_event(
                    environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"], {"attempt": 2}
                )
                return StepResponse(returncode=1, stderr=str(denied.exception))

        result = self.run_gate(spawn=spawn)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        severities = [finding["severity"] for finding in report["severity_frequency_findings"]]
        self.assertIn("S0", severities)
        self.assertIn("S1", severities)
        s0 = next(
            finding
            for finding in report["severity_frequency_findings"]
            if finding["severity"] == "S0"
        )
        self.assertEqual(s0["source"], "guard")
        # #230 requires the S0 message to distinguish process-tree attribution from fallback.
        self.assertIn("attributed to the gate process tree", s0["message"])
        s1 = next(
            finding
            for finding in report["severity_frequency_findings"]
            if finding["severity"] == "S1"
        )
        self.assertEqual(s1["source"], "retry")
        self.assertEqual(s1["frequency"], "FU")
        self.assertEqual(s1["observations"], 1)
        self.assertIn("retries never convert failures into success", s1["message"])


_GUARD_SINK = "FIREFLY_QUALITY_GATE_GUARD_EVENTS"


_GUARD_PROXY = "FIREFLY_QUALITY_GATE_BROWSER_PROXY"


_GUARD_FIXTURE_PID = 41001


def _isolated_python_guard(environment, *, pid=_GUARD_FIXTURE_PID):
    """Install the actual sitecustomize hooks on disposable module facades."""
    def unexpected_io(*args, **kwargs):
        raise AssertionError("The guard fixture attempted unexpected external I/O")

    def fixture_lookup(host, port, *args, **kwargs):
        if host != "127.0.0.1":
            unexpected_io()
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (host, port))]

    def no_io(*args, **kwargs):
        pass

    def open_guard_sink(path, flags, mode):
        if path != environment[_GUARD_SINK]:
            unexpected_io()
        return os.open(path, flags, mode)

    class Socket:
        __init__ = settimeout = connect = close = no_io
        connect_ex = sendto = unexpected_io

    class HTTPConnection:
        __init__ = set_tunnel = no_io

    class BaseEventLoop:
        create_connection = create_datagram_endpoint = unexpected_io

    class Popen:
        __init__ = unexpected_io

    fake_socket = SimpleNamespace(
        socket=Socket,
        getaddrinfo=fixture_lookup,
        gethostbyname=unexpected_io,
        gethostbyname_ex=unexpected_io,
        gethostbyaddr=unexpected_io,
        getnameinfo=unexpected_io,
    )
    fake_http = SimpleNamespace(client=SimpleNamespace(HTTPConnection=HTTPConnection))
    facades = {
        "socket": fake_socket,
        "http.client": fake_http,
        "asyncio": SimpleNamespace(BaseEventLoop=BaseEventLoop),
        "subprocess": SimpleNamespace(Popen=Popen),
        "os": SimpleNamespace(
            environ=dict(environment), path=os.path,
            getpid=lambda: pid, getppid=lambda: 41000,
            open=open_guard_sink, write=os.write, close=os.close,
            O_APPEND=os.O_APPEND, O_CREAT=os.O_CREAT, O_WRONLY=os.O_WRONLY,
        ),
        "sys": SimpleNamespace(executable=sys.executable),
        "shutil": SimpleNamespace(which=unexpected_io),
    }

    def fixture_import(name, globals=None, locals=None, fromlist=(), level=0):
        if not level and name in facades:
            return facades[name]
        if not level and name in {"hashlib", "ipaddress", "json", "urllib.parse"}:
            return builtins.__import__(name, globals, locals, fromlist, level)
        raise ImportError(f"Unexpected isolated guard import: {name}")

    namespace = {
        "__name__": "_quality_gate_guard_fixture",
        "__builtins__": {**vars(builtins), "__import__": fixture_import},
    }
    exec(compile(GUARD_SOURCE, "<quality_gate.GUARD_SOURCE>", "exec"), namespace)

    # create_connection is not hooked itself. Its normal resolver and socket
    # calls must hit the installed wrappers, not the live socket module.
    create_connection = socket.create_connection
    fake_socket.create_connection = FunctionType(
        create_connection.__code__,
        {
            "_GLOBAL_DEFAULT_TIMEOUT": socket._GLOBAL_DEFAULT_TIMEOUT,
            "SOCK_STREAM": socket.SOCK_STREAM,
            "error": OSError,
            "getaddrinfo": fake_socket.getaddrinfo,
            "socket": fake_socket.socket,
        },
        argdefs=create_connection.__defaults__,
        closure=create_connection.__closure__,
    )
    fake_socket.create_connection.__kwdefaults__ = create_connection.__kwdefaults__
    return SimpleNamespace(socket=fake_socket, http=fake_http)


def _deny_synthetic_proxy_request(environment, method, target, host):
    """Dispatch an in-memory HTTP request through the real deny handler."""
    # Use the production constructor's handler closure without opening a listener
    # or patching http.server (the gate fixture may replace BrowserDenyProxy).
    initializer = _ProductionBrowserDenyProxy.__init__
    real_server = initializer.__globals__["http"].server

    def capture_handler(address, handler):
        return SimpleNamespace(RequestHandlerClass=handler, serve_forever=lambda: None)

    local_initializer = FunctionType(
        initializer.__code__,
        {
            **initializer.__globals__,
            "http": SimpleNamespace(server=SimpleNamespace(
                BaseHTTPRequestHandler=real_server.BaseHTTPRequestHandler,
                ThreadingHTTPServer=capture_handler,
            )),
        },
        argdefs=initializer.__defaults__,
        closure=initializer.__closure__,
    )
    proxy = _ProductionBrowserDenyProxy.__new__(_ProductionBrowserDenyProxy)
    local_initializer(proxy, Path(environment[_GUARD_SINK]))
    wire = f"{method} {target} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode("ascii")
    response = bytearray()
    request = SimpleNamespace(makefile=lambda *_: io.BytesIO(wire), sendall=response.extend)
    proxy.server.RequestHandlerClass(request, ("127.0.0.1", 41010), proxy.server)
    if response.split(b" ", 2)[1:2] != [b"403"]:
        raise AssertionError(f"Synthetic {method} was not denied: {bytes(response)!r}")


def _guarded_proxy_request(
    environment, method, target, host, *, pid=_GUARD_FIXTURE_PID, tunnel_host=None,
):
    guard = _isolated_python_guard(environment, pid=pid)
    proxy = urlsplit(environment[_GUARD_PROXY])
    if tunnel_host is not None:
        guard.http.client.HTTPConnection(proxy.hostname, proxy.port).set_tunnel(tunnel_host, 443)
    connection = guard.socket.create_connection((proxy.hostname, proxy.port), timeout=3)
    try:
        _deny_synthetic_proxy_request(environment, method, target, host)
    finally:
        connection.close()


class GuardRuleTests(InProcessGateFixture):
    @staticmethod
    def _kind_and_target(events):
        return [
            {"kind": event.get("kind"), "target": event.get("target")}
            for event in events or []
        ]

    def _run_guard_contract(
        self, exercise, *, module="tests.test_product_surface_behavior", **environment,
    ):
        seen = []

        def spawn(command, repo_root, step_environment):
            if module in command:
                seen.append(tuple(command))
                return exercise(step_environment)
            return None

        result = self.run_gate(spawn=spawn, **environment)
        # A missing or redirected contract must not make a green-case test pass.
        self.assertEqual(len(seen), 1, f"Expected one launch of {module}: {seen}")
        return result

    def _run_background_targets(self, *targets, recorded_kind=None):
        # An uninstrumented caller leaves only the proxy-side event, with no PID.
        def exercise(environment):
            for target in targets:
                if recorded_kind is not None:
                    quality_gate.append_event(Path(environment[_GUARD_SINK]), recorded_kind, target)
                else:
                    authority = f"{target}:443"
                    _deny_synthetic_proxy_request(environment, "CONNECT", authority, authority)

        return self._run_guard_contract(exercise)

    def _caught_network_denial(self, environment):
        guard = _isolated_python_guard(environment)
        with self.assertRaises(PermissionError):
            guard.socket.create_connection(("203.0.113.1", 443), timeout=0.01)

    def test_a_non_probe_proxy_hop_from_a_guarded_process_is_still_a_violation(self):
        def exercise(environment):
            # #232: a probe exemption in this event batch must stay scoped to
            # that PID, even though both clients use the same proxy endpoint.
            probe = "egress-attribution-probe.invalid"
            authority = f"{probe}:443"
            _guarded_proxy_request(
                environment, "CONNECT", authority, authority,
                pid=_GUARD_FIXTURE_PID + 1, tunnel_host=probe,
            )
            _guarded_proxy_request(
                environment, "GET", "http://not-the-probe.invalid/x", "not-the-probe.invalid",
            )

        result = self._run_guard_contract(exercise)
        self.assertNotEqual(result.returncode, 0, "非探针目标的外连却没判红，信封不隔离")
        blocking = (self.report().get("guard_attribution") or {}).get("blocking") or []
        self.assertTrue(
            any(
                event.get("kind") == "proxy-egress" and event.get("pid") == _GUARD_FIXTURE_PID
                for event in blocking
            ),
            f"非探针 pid 的 hop 被一起免掉了：{blocking}",
        )

    def test_fast_hard_denies_non_loopback_access_from_the_surface_contract(self):
        def exercise(environment):
            guard = _isolated_python_guard(environment)
            with self.assertRaises(PermissionError):
                guard.socket.create_connection(("provider.invalid", 443), timeout=0.1)

        result = self._run_guard_contract(exercise)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        network_events = [event for event in report["guard_events"] if event["kind"] == "network"]
        self.assertTrue(network_events)
        self.assertEqual(network_events[0]["target"], "provider.invalid")
        self.assertEqual(network_events[0]["attributed_by"], "process-tree")


    def test_caught_browser_proxy_attempt_is_reported_and_fails_the_gate(self):
        def exercise(environment):
            _guarded_proxy_request(environment, "CONNECT", "browser-escape.example:443", "browser-escape.example:443")
            _guarded_proxy_request(environment, "PROPFIND", "http://browser-method.example/resource", "browser-method.example")

        result = self._run_guard_contract(exercise)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        network_targets = {
            event["target"]
            for event in self.report()["guard_events"]
            if event["kind"] == "network"
        }
        self.assertEqual(network_targets, {"<redacted>"})

    def _run_with_shared_proxy_denial_during_doc_check(self, step_response, *, step_event=False):
        proxy_environment = {}
        seen = []

        def proxy_factory(sink):
            proxy_environment[_GUARD_SINK] = str(sink)
            return nullcontext(SimpleNamespace(url="http://127.0.0.1:41080"))

        def spawn(command, repo_root, step_environment):
            if "tools/doc_link_check.py" not in command:
                return None
            seen.append("doc-link-check")
            authority = "anonymous-connect.invalid:443"
            _deny_synthetic_proxy_request(proxy_environment, "CONNECT", authority, authority)
            if step_event:
                quality_gate.append_event(Path(step_environment[_GUARD_SINK]), "network", "<redacted>")
            return step_response

        result = self.run_gate(spawn=spawn, proxy_factory=proxy_factory)
        self.assertEqual(seen, ["doc-link-check"])
        return result, self.report()

    def test_anonymous_proxy_denial_is_a_gate_failure_not_a_sequential_step_failure(self):
        result, report = self._run_with_shared_proxy_denial_during_doc_check(
            StepResponse(stdout="local links checked"),
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        step = next(step for step in report["steps"] if step["name"] == "doc-link-check")
        self.assertEqual((step["status"], step["exit_code"]), ("passed", 0))
        self.assertIn("local links checked", step["stdout_tail"])
        self.assertEqual(step["guard_events"], [])
        self.assertEqual(report["first_failure"]["name"], "boundary-events")
        self.assertIn(
            {"kind": "network", "target": "<redacted>", "pid": None,
             "step": None, "attributed_by": "unattributed"},
            report["guard_attribution"]["blocking"],
        )
        self.assertTrue(any(
            finding["severity"] == "S0" and finding["step"] == "unattributed"
            for finding in report["severity_frequency_findings"]
        ))

    def test_shared_proxy_denial_keeps_its_own_attribution_next_to_identical_step_evidence(self):
        result, report = self._run_with_shared_proxy_denial_during_doc_check(
            StepResponse(returncode=7, stderr="local check failed"), step_event=True,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        failure = report["first_failure"]
        self.assertEqual((failure["name"], failure["exit_code"]), ("doc-link-check", 7))
        self.assertEqual(len(failure["guard_events"]), 1)
        self.assertCountEqual(
            [event["step"] for event in report["guard_attribution"]["blocking"]],
            ["doc-link-check", None],
        )
        self.assertCountEqual(
            [finding["step"] for finding in report["severity_frequency_findings"] if finding["severity"] == "S0"],
            ["doc-link-check", "unattributed"],
        )

    def test_blocked_browser_control_plane_noise_is_reported_without_failing_product_gate(self):
        result = self._run_background_targets("clients2.google.com")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            {"kind": "browser-background-network", "target": "clients2.google.com"},
            self._kind_and_target(self.report()["guard_events"]),
        )

    def test_microsoft_and_bing_control_plane_noise_is_a_background_observation(self):
        targets = ("edge.microsoft.com", "cn.bing.com", "www.bing.com")
        # Match the original unattributed event fixture; the live proxy redacts
        # these suffix-matched names before writing its own events.
        result = self._run_background_targets(*targets, recorded_kind="browser-background-network")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        attribution = report.get("guard_attribution") or {}
        self.assertEqual(
            attribution.get("unattributable_background"),
            (attribution.get("by_method") or {}).get("domain-fallback"),
            "背景噪声计数与 by_method 不自洽：" + json.dumps(attribution, ensure_ascii=False)[:800],
        )
        for target in targets:
            self.assertIn(
                {"kind": "browser-background-network", "target": target, "attributed_by": "domain-fallback"},
                report["guard_events"],
            )

    def test_chrome_update_control_plane_noise_is_a_background_observation(self):
        result = self._run_background_targets("update.googleapis.com")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            {"kind": "browser-background-network", "target": "update.googleapis.com"},
            self._kind_and_target(self.report()["guard_events"]),
        )

    def test_google_account_oauth_endpoint_is_browser_background_noise(self):
        result = self._run_background_targets("oauth2.googleapis.com")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            {"kind": "browser-background-network", "target": "oauth2.googleapis.com"},
            self._kind_and_target(self.report()["guard_events"]),
        )

    def test_host_ai_tool_control_plane_noise_is_a_background_observation(self):
        targets = (
            "antigravity-unleash.goog",
            "daily-cloudcode-pa.googleapis.com",
            "antigravity-cli-auto-updater-974169037036.us-central1.run.app",
        )
        result = self._run_background_targets(*targets)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        for target in targets:
            self.assertIn(
                {"kind": "host-tool-network", "target": target, "attributed_by": "domain-fallback"},
                report["guard_events"],
            )
        self.assertNotIn("antigravity-unleash.goog", json.dumps(report["verdict_reasons"], ensure_ascii=False))

    def test_host_noise_counts_are_reported_for_cross_machine_comparison(self):
        result = self._run_background_targets("antigravity-unleash.goog", "play.googleapis.com", "www.googleapis.com")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        counts = self.report()["guard_event_counts"]
        self.assertEqual(counts.get("host-tool-network"), 3, "宿主噪声计数缺失 = 换机器无法对比（#227 期望 3）")
        self.assertFalse(counts.get("network"), "没有真违规却出现 network 计数 = 分类把真违规洗掉了")

    def test_guard_events_carry_originating_process_identity(self):
        result = self._run_guard_contract(self._caught_network_denial)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        events = [
            event for event in report["guard_events"]
            if event.get("kind") == "network" and str(event.get("target")) == "203.0.113.1"
        ]
        self.assertTrue(events, f'没有 network 违规事件：{report["guard_events"]}')
        for event in events:
            self.assertIsInstance(event.get("pid"), int, f'缺 pid：{event}')
            self.assertIsInstance(event.get("ppid"), int, f'缺父进程 pid（#230 要求带父链）：{event}')
            self.assertTrue(str(event.get("exe") or "").strip(), f'缺可执行路径：{event}')

    def test_guard_attribution_counts_each_attribution_method(self):
        def exercise(environment):
            _deny_synthetic_proxy_request(environment, "CONNECT", "clients2.google.com:443", "clients2.google.com:443")
            self._caught_network_denial(environment)

        result = self._run_guard_contract(exercise)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        attribution = report.get("guard_attribution") or {}
        by_method = attribution.get("by_method") or {}
        self.assertTrue(str(attribution.get("by_method_scope") or "").strip(), "by_method 没标明统计口径")
        self.assertGreaterEqual(by_method.get("process-tree", 0), 1, f"门进程树自己发起的事件没按进程树归类：{by_method}")
        self.assertGreaterEqual(by_method.get("domain-fallback", 0), 1, f"归属不到的噪声没标明是域名兜底：{by_method}")
        labelled = [
            event for event in report["guard_events"]
            if str(event.get("kind")) in {"network", "browser-background-network"}
        ]
        self.assertTrue(all(event.get("attributed_by") for event in labelled), f"证据里看不出这条事件用的判据：{labelled}")

    def test_native_socket_connect_to_allowlisted_target_is_blocking(self):
        def exercise(environment):
            _guarded_proxy_request(environment, "CONNECT", "www.googleapis.com:443", "www.googleapis.com:443")

        result = self._run_guard_contract(exercise)
        report = self.report()
        self.assertEqual(
            result.returncode, 1,
            "原生连接连到域名清单里的目标被判成宿主噪声了（#230）：" + result.stdout[-2000:],
        )
        blocking = (report.get("guard_attribution") or {}).get("blocking") or []
        self.assertTrue(
            any(event.get("kind") == "proxy-egress" and event.get("attributed_by") == "process-tree" for event in blocking),
            f"出口代理 hop 没被按进程树归为违规：{blocking}",
        )

    def test_loopback_traffic_to_a_non_proxy_port_is_not_a_violation(self):
        def exercise(environment):
            proxy_port = urlsplit(environment[_GUARD_PROXY]).port
            # Pick an ordinary loopback port that cannot equal the proxy port.
            local_port = proxy_port % 65535 + 1
            guard = _isolated_python_guard(environment)
            guard.socket.create_connection(("127.0.0.1", local_port)).close()

        result = self._run_guard_contract(exercise)
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        self.assertFalse(
            [event for event in self.report()["guard_events"] if event.get("kind") == "proxy-egress"],
            "连本地非代理端口被记成了出口代理 hop",
        )

    def test_google_account_oauth_connect_is_classified_as_browser_noise(self):
        def exercise(environment):
            _guarded_proxy_request(environment, "CONNECT", "oauth2.googleapis.com:443", "oauth2.googleapis.com:443")

        result = self._run_guard_contract(exercise)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.report()
        self.assertIn(
            {"kind": "browser-background-network", "target": "oauth2.googleapis.com"},
            self._kind_and_target(report["guard_events"]),
        )
        blocking = (report.get("guard_attribution") or {}).get("blocking") or []
        self.assertTrue(
            any(event.get("kind") == "proxy-egress" and event.get("attributed_by") == "process-tree" for event in blocking),
            f"代理 hop 没按进程树归为违规：{blocking}",
        )

    def test_look_alike_hosts_are_blocking(self):
        # QualityGateTests.test_host_ai_tool_look_alike_host_is_still_a_blocking_network_target -> host-ai-tool
        # QualityGateTests.test_google_update_look_alike_host_is_still_a_blocking_network_target -> google-update
        # QualityGateTests.test_microsoft_look_alike_host_is_still_a_blocking_network_target -> microsoft
        for case, target, exact_exit in (
            ("host-ai-tool", "antigravity-unleash.goog.evil.com", None),
            ("google-update", "evil-update.googleapis.com", None),
            ("microsoft", "evil-microsoft.com", 1),
        ):
            with self.subTest(case=case):
                def exercise(environment):
                    authority = f"{target}:443"
                    _guarded_proxy_request(environment, "CONNECT", authority, authority)

                result = self._run_guard_contract(exercise)
                if exact_exit is None:
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                else:
                    self.assertEqual(result.returncode, exact_exit, result.stdout + result.stderr)
                self.assertIn(
                    {"kind": "network", "target": "<redacted>"},
                    self._kind_and_target(self.report()["guard_events"]),
                )

    def test_provider_configuration_paths_are_not_inherited(self):
        def exercise(environment):
            self.assertNotIn("CODEX_AUTH_FILE", environment)

        # Keep the inherited value an absolute path without creating a config file.
        synthetic_path = Path(tempfile.gettempdir()) / "synthetic-provider" / "real-auth.json"
        result = self._run_guard_contract(exercise, CODEX_AUTH_FILE=str(synthetic_path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class GateProxyIntegrationTests(GateFixture):
    def test_attribution_probe_attempt_is_evidence_not_a_violation(self):
        # #232：真实门跑里必须出现一类能按进程树归属的产品外连，否则 #230 的
        # 进程树判据只在 fixture 里成立。探针尝试的那次外连不能计 S0——但
        # 豁免不能变成“允许出网”：代理仍拒 CONNECT，字节出不去；豁免只把
        # 这一次尝试降级为归属证据，且只对写死的保留域名生效。
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import socket\n"
            "import unittest\n\n"
            "class ProbeAttemptContract(unittest.TestCase):\n"
            "    def test_probe_target_is_denied_but_recorded(self):\n"
            "        try:\n"
            "            socket.create_connection(('egress-attribution-probe.invalid', 443), timeout=3)\n"
            "        except OSError:\n"
            "            pass\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        report = self.report()
        probe_events = [
            event
            for event in report["guard_events"]
            if "egress-attribution-probe.invalid" in str(event.get("target", ""))
        ]
        self.assertTrue(probe_events, "探针尝试没进证据")
        self.assertTrue(
            all(event.get("pid") for event in probe_events),
            f"探针记录没带进程身份：{probe_events}",
        )
        attribution = report.get("guard_attribution") or {}
        self.assertGreaterEqual(
            (attribution.get("by_method") or {}).get("process-tree", 0),
            1,
            f"真实跑里进程树归属仍为 0：{attribution.get('by_method')}",
        )
        self.assertFalse(attribution.get("domain_fallback_only"), "有进程树归属却标成全靠域名兜底")
        self.assertEqual(attribution.get("blocking") or [], [])
        self.assertEqual(
            [reason for reason in report["verdict_reasons"] if "S0 boundary violation" in reason],
            [],
            "探针尝试仍被判 S0",
        )

    def test_gate_tree_process_reaching_a_host_tool_target_is_still_blocking(self):
        # #230：域名白名单回答的是「目标像不像宿主遥测」，不是「连接是谁发的」。
        # 产品自己的进程（在门进程树里）去连 play.googleapis.com 这种白名单目标，
        # 必须还是 S0——否则白名单就把真违规洗掉了（#227 期望 1 的反向版）。
        # 注意：必须覆写 fast 步骤实际会跑的那个文件，否则 fixture 根本不被执行，
        # 门当然绿——这是一个真实踩过的 vacuous 陷阱。
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import os\n"
            "import http.client\n"
            "import unittest\n"
            "from urllib.parse import urlsplit\n\n"
            "class ProductTreeReachesHostTarget(unittest.TestCase):\n"
            "    def test_connect(self):\n"
            "        proxy = urlsplit(os.environ['FIREFLY_QUALITY_GATE_BROWSER_PROXY'])\n"
            "        # 用真实 HTTP 客户端（requests/httpx 也是这么 CONNECT 的），\n"
            "        # 目标主机走 set_tunnel，守卫才能记下产品请求的目标。\n"
            "        connection = http.client.HTTPConnection(proxy.hostname, proxy.port)\n"
            "        connection.set_tunnel('play.googleapis.com', 443)\n"
            "        try:\n"
            "            connection.request('GET', '/')\n"
            "        except Exception:\n"
            "            pass\n"
            "        finally:\n"
            "            connection.close()\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        report = self.report()
        counts = report.get("guard_event_counts", {})
        self.assertEqual(
            result.returncode, 1,
            '门进程树自己的连接被判成宿主噪声放过了（#230）：' + result.stdout[-2000:],
        )
        self.assertGreaterEqual(
            counts.get("proxy-request", 0), 1,
            '证据里没有「这个进程请求了这个目标」的归属记录 = 无法按进程树归属（#230 期望 1）',
        )
        attributed = [
            event
            for step in report.get("steps", [])
            for event in (step.get("guard_events") or [])
            if event.get("kind") == "proxy-request"
        ]
        self.assertTrue(
            attributed and all(isinstance(event.get("pid"), int) and event["pid"] > 0 for event in attributed),
            f'归属记录没带发起进程 pid：{attributed}',
        )
        blocking = (report.get("guard_attribution") or {}).get("blocking") or []
        self.assertTrue(
            any(
                event.get("kind") == "proxy-request"
                and str(event.get("target", "")).lower() == "play.googleapis.com"
                and event.get("attributed_by") == "process-tree"
                and isinstance(event.get("pid"), int)
                for event in blocking
            ),
            f'产品自己的 CONNECT 记录（带 pid）没按进程树判红：{blocking}',
        )
        # 宿主噪声不能被改名成产品违规。判红靠的是带 pid 的那条 proxy-request，
        # 不需要给代理日志里那条噪声换归属；一换就会同现「产品连接数」虚高，
        # 而且 step 视图与全量视图会给出两个不同的归属。
        noise = [
            event
            for event in report["guard_events"]
            if event.get("kind") == "host-tool-network"
            and str(event.get("target", "")).lower() == "play.googleapis.com"
        ]
        self.assertTrue(noise, "代理日志里没有那条宿主噪声事件，fixture 没跑到")
        self.assertEqual(
            {event.get("attributed_by") for event in noise},
            {"domain-fallback"},
            f'宿主噪声被升级成产品归属：{noise}',
        )
        # 同一条事件在 step 视图和全量视图里必须同一个判据。
        step_view = {
            (event.get("kind"), str(event.get("target")), event.get("pid")): event.get("attributed_by")
            for step in report.get("steps", [])
            for event in (step.get("guard_events") or [])
        }
        merged_view = {
            (event.get("kind"), str(event.get("target")), event.get("pid")): event.get("attributed_by")
            for event in report["guard_events"]
        }
        shared = set(step_view) & set(merged_view)
        self.assertTrue(shared, "step 视图与全量视图没有共同事件，无法对账")
        self.assertEqual(
            {key: step_view[key] for key in shared},
            {key: merged_view[key] for key in shared},
            "同一条事件在两个视图里判据不同（#230 证据自相矛盾）",
        )
        attribution = report.get("guard_attribution") or {}
        self.assertEqual(
            attribution.get("unattributable_background"),
            (attribution.get("by_method") or {}).get("domain-fallback"),
            "背景噪声计数与 by_method 不自洽：" + json.dumps(attribution, ensure_ascii=False)[:800],
        )


class GateToolIntegrationTests(GateFixture):
    def test_javascript_types_step_installs_offline_and_rejects_bad_js(self):
        # #369：最小门禁 fixture 无类型检查配置，必须另用完整配置验证离线安装及类型检查红绿。
        scratch = Path(self.temp_dir.name) / "type-repo"
        (scratch / "static" / "js").mkdir(parents=True)
        (scratch / "tests").mkdir()
        (scratch / "packages" / "npm").mkdir(parents=True)
        shutil.copy2(ROOT / "package.json", scratch / "package.json")
        shutil.copy2(ROOT / "jsconfig.json", scratch / "jsconfig.json")
        shutil.copy2(ROOT / "package-lock.json", scratch / "package-lock.json")
        for tarball in sorted((ROOT / "packages" / "npm").glob("*.tgz")):
            shutil.copy2(tarball, scratch / "packages" / "npm" / tarball.name)
        shutil.copy2(
            ROOT / "tests" / "test_javascript_types.py",
            scratch / "tests" / "test_javascript_types.py",
        )
        (scratch / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (scratch / "static" / "js" / "typed.js").write_text(
            "// @ts-check\n/** @type {number} */\nconst value = 42;\nexport { value };\n",
            encoding="utf-8",
        )

        environment = os.environ.copy()
        environment["NPM_CONFIG_CACHE"] = str(Path(self.temp_dir.name) / "npm-cache-must-stay-empty")
        command = [sys.executable, "-m", "unittest", "-b", "tests.test_javascript_types"]
        with assert_node_modules_unchanged(self, ROOT):
            green = subprocess.run(
                command,
                cwd=scratch,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=120,
                check=False,
            )
        self.assertEqual(green.returncode, 0, green.stdout + green.stderr)
        self.assertTrue((scratch / "node_modules" / "typescript" / "lib" / "tsc.js").is_file())
        self.assertFalse(Path(environment["NPM_CONFIG_CACHE"]).exists(), "步骤跑了 npm / 写了 npm 缓存")

        (scratch / "static" / "js" / "bad.js").write_text(
            "// @ts-check\n/** @type {number} */\nconst value = \"not a number\";\nexport { value };\n",
            encoding="utf-8",
        )
        with assert_node_modules_unchanged(self, ROOT):
            red = subprocess.run(
                command,
                cwd=scratch,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=120,
                check=False,
            )
        self.assertNotEqual(red.returncode, 0)
        self.assertIn("TS2322", red.stderr)

    def test_gate_helper_imports_exist_when_run_as_a_script(self):
        # In-tree imports can pass even when the fallback for direct CLI execution is broken.
        probe = (
            "import pathlib, sys\n"
            f"sys.path.insert(0, str(pathlib.Path(r'{ROOT}') / 'tools'))\n"
            "import quality_gate\n"
            "required = ['ProcessJob', 'gate_leftover_processes', 'job_object_supported', "
            "'kill_process_tree', 'select_reapable_orphans']\n"
            "missing = [n for n in required if not hasattr(quality_gate, n)]\n"
            "raise SystemExit(1 if missing else 0)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True, encoding="utf-8", timeout=180
        )
        self.assertEqual(0, result.returncode, f"沙箱模式（顶层脚本）缺帮助函数：{result.stderr[-400:]}")


class GateCliIntegrationTests(GateFixture):
    def test_real_pre_commit_fast_gate_blocks_broken_canvas_and_runs_later_checks(self):
        # Git 实际调用仓库里的 hook；薄包装只把真门的证据指向夹具目录。
        hooks = self.fixture_root / HOOKS_DIR
        hooks.mkdir(parents=True)
        shutil.copy2(ROOT / HOOKS_DIR / "pre-commit", hooks / "pre-commit")
        (hooks.parent / "quality_gate.py").write_text(
            "import subprocess, sys\n"
            f"raise SystemExit(subprocess.call([sys.executable, {str(QUALITY_GATE)!r}, "
            f"*sys.argv[1:], '--repo-root', {str(self.fixture_root)!r}, "
            f"'--evidence-dir', {str(self.evidence_dir)!r}]))\n",
            encoding="utf-8",
        )
        for key, value in (("user.name", "gate test"), ("user.email", "gate@test.invalid")):
            result = hook_test_git(self.fixture_root, "config", key, value)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(install_git_hooks(self.fixture_root), 0)
        script = self.fixture_root / "static/js/smart-canvas.js"
        valid_source = script.read_text(encoding="utf-8")
        script.write_text("const broken = ;\n", encoding="utf-8")
        result = hook_test_git(self.fixture_root, "add", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)

        rejected = hook_test_git(self.fixture_root, "commit", "-m", "invalid canvas")
        self.assertNotEqual(rejected.returncode, 0, rejected.stderr)
        self.assertNotEqual(hook_test_git(self.fixture_root, "rev-parse", "--verify", "HEAD").returncode, 0)
        report = self.report()
        self.assertEqual(report["final_exit_code"], 1)
        self.assertEqual([step["name"] for step in report["steps"]], list(MODE_STEPS["fast"]))
        self.assertEqual(
            [(step["name"], step["status"]) for step in report["steps"]],
            [(name, "failed" if name == "javascript-syntax" else "passed") for name in MODE_STEPS["fast"]],
        )
        self.assertIn("[failed] javascript-syntax", rejected.stderr)
        self.assertIn("[passed] studio-color-guard", rejected.stderr)

        script.write_text(valid_source, encoding="utf-8")
        result = hook_test_git(self.fixture_root, "add", "--", "static/js/smart-canvas.js")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.evidence_dir.rename(self.evidence_dir.with_name("red-evidence"))
        accepted = hook_test_git(self.fixture_root, "commit", "-m", "valid canvas")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(self.report()["verdict"], "passed")

    def test_cli_rejects_every_retired_mode_before_creating_evidence(self):
        for mode in ("domain", "trial", "release"):
            with self.subTest(mode=mode):
                result = self.run_gate(mode=mode)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("invalid choice", result.stderr)
                self.assertIn(repr(mode), result.stderr)
                self.assertIn("fast", result.stderr)
                self.assertFalse(self.evidence_dir.exists())


class GatePolicyTests(InProcessGateFixture):
    def test_fast_report_retains_severity_and_zero_retry_policy(self):
        result = self.run_gate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["verdict"], "passed")
        self.assertIs(report["offline_dry_run"], True)
        self.assertEqual(report["budget_seconds"], MODE_BUDGETS["fast"])
        self.assertEqual([step["name"] for step in report["steps"]], list(MODE_STEPS["fast"]))
        self.assertEqual(report["severity_frequency_findings"], [])
        self.assertEqual(sorted(report["severity_policy"]), ["S0", "S1", "S2", "S3"])
        self.assertEqual(report["retry_policy"]["allowed_evidence_retries"], 0)
        self.assertIs(report["retry_policy"]["first_failure_preserved"], True)
        self.assertTrue(report["verdict_reasons"])


def write_native_browser_fixture(root: Path, *, variant: str | None = None) -> None:
    root.mkdir(parents=True)
    left_click_evidence = selector_owner_click_evidence()
    right_click_evidence = selector_owner_click_evidence(button="right")
    double_click = double_click_evidence()
    viewports = ((1920,1080),(1440,900),(1280,720),(1024,768),(800,600))
    attempts = []
    for width, height in viewports:
        folder = root / f'viewport-{width}x{height}'
        folder.mkdir()
        operations = [
            {'sequence':1,'action':'click','selector':'#showCreate','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button#showCreate','observed_target':'button#showCreate','observed_type':'mouseup','focus_after':'button#showCreate','trusted':True,'unobscured':True},
            {'sequence':2,'action':'click','selector':'#projectName','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'input#projectName','observed_target':'input#projectName','observed_type':'mouseup','focus_after':'input#projectName','trusted':True,'unobscured':True},
            {'sequence':3,'action':'keyboard','text_length':7,'observed_key':'e','observed_target':'input#projectName','observed_type':'keyup','focus_after':'input#projectName','trusted':True},
            {'sequence':4,'action':'click','selector':'#createForm button[type="submit"]','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.button.primary','observed_target':'button.button.primary','observed_type':'mouseup','focus_after':'button.button.primary','trusted':True,'unobscured':True},
            {'sequence':5,'action':'click','selector':'#shell','button':'right','observed_button':2,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'div#shell','observed_target':'div#shell','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':6,'action':'click','selector':'#createMenu [data-create-type="prompt"]','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.create-card','observed_target':'button.create-card','observed_type':'mouseup','focus_after':'button.create-card','trusted':True,'unobscured':True},
            {'sequence':7,'action':'click','selector':'.prompt-node-text','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'textarea.prompt-node-text','observed_target':'textarea.prompt-node-text','observed_type':'mouseup','focus_after':'textarea.prompt-node-text','trusted':True,'unobscured':True},
            {'sequence':8,'action':'keyboard','text_length':7,'observed_key':'e','observed_target':'textarea.prompt-node-text','observed_type':'keyup','focus_after':'textarea.prompt-node-text','trusted':True},
            {'sequence':9,'action':'drag','selector':'.image-node','observed_button':0,'observed_within_selector':True,'start':{'x':10,'y':10},'end':{'x':20,'y':20},'observed_point':{'x':20,'y':20},'hit':'div.image-node','observed_target':'div.image-node','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':10,'action':'click','selector':'#smartSaveButton','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button#smartSaveButton','observed_target':'button#smartSaveButton','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':11,'action':'click','selector':'.smart-back','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.smart-back','observed_target':'button.smart-back','observed_type':'mouseup','focus_after':'button.smart-back','trusted':True,'unobscured':True},
            {'sequence':12,'action':'click','selector':'#projectGrid .project-card:nth-child(1) .project-open','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'h2','observed_target':'h2','observed_type':'mouseup','focus_after':'button.project-open','trusted':True,'unobscured':True},
            {'sequence':13,'action':'drag','selector':'.image-node[data-id=generated-node]','observed_button':0,'observed_within_selector':True,'start':{'x':10,'y':10},'end':{'x':20,'y':20},'observed_point':{'x':20,'y':20},'hit':'div.image-node','observed_target':'div.image-node','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':14,'action':'click','selector':'#smartSaveButton','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button#smartSaveButton','observed_target':'button#smartSaveButton','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':15,'action':'click','selector':'.smart-back','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.smart-back','observed_target':'button.smart-back','observed_type':'mouseup','focus_after':'button.smart-back','trusted':True,'unobscured':True},
            {'sequence':16,'action':'click','selector':'#projectGrid .project-card:nth-child(1) .project-duplicate','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.project-action.project-duplicate','observed_target':'button.project-action.project-duplicate','observed_type':'mouseup','focus_after':'button.project-action.project-duplicate','trusted':True,'unobscured':True},
            {'sequence':17,'action':'click','selector':'#projectGrid .project-card:nth-child(1) .project-open','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'h2','observed_target':'h2','observed_type':'mouseup','focus_after':'button.project-open','trusted':True,'unobscured':True},
        ]
        for item in operations:
            if item.get("action") == "click":
                item.update(right_click_evidence if item.get("button") == "right" else left_click_evidence)
        (folder/'operations.jsonl').write_text(''.join(json.dumps(item)+'\n' for item in operations), encoding='utf-8')
        organization_payloads = {'landscape.png':b'landscape-source','portrait.png':b'portrait-source','square.png':b'square-source'}
        organization_files = [{'name':name,'size':len(payload),'sha256':hashlib.sha256(payload).hexdigest()} for name,payload in organization_payloads.items()]
        organization_operations = [
            {'sequence':1,'action':'click','selector':'#canvasEmptyImport','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button#canvasEmptyImport','observed_target':'button#canvasEmptyImport','observed_type':'mouseup','focus_after':'button#canvasEmptyImport','trusted':True,'unobscured':True},
            {'sequence':2,'action':'file-upload','selector':'body > input[type="file"]:not(#fileInput)','files':organization_files[:2],'observed_target':'input','focus_after':'input','observed_type':'change','observed_modifiers':[],'trusted':True},
            {'sequence':3,'action':'drag','selector':'.image-node[data-id=multi-image]','release_selector':'.image-node[data-id=multi-image]','modifiers':[],'observed_modifiers':[],'observed_button':0,'observed_within_selector':True,'start':{'x':20,'y':20},'end':{'x':80,'y':60},'observed_point':{'x':80,'y':60},'hit':'div.image-node','observed_target':'div.image-node','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':4,'action':'click','selector':'#shell','button':'right','observed_button':2,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'div#shell','observed_target':'div#shell','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':5,'action':'click','selector':'#createMenu [data-create-type="image"]','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.create-card','observed_target':'button.create-card','observed_type':'mouseup','focus_after':'button.create-card','trusted':True,'unobscured':True},
            {'sequence':6,'action':'double_click','selector':'.image-node[data-id=square-image] .node-drop','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'div.node-drop','observed_target':'div.node-drop','observed_type':'dblclick','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':7,'action':'file-upload','selector':'body > input[type="file"]:not(#fileInput)','files':organization_files[2:],'observed_target':'input','focus_after':'input','observed_type':'change','observed_modifiers':[],'trusted':True},
            {'sequence':8,'action':'drag','selector':'.image-node[data-id=square-image]','release_selector':'.image-node[data-id=square-image]','modifiers':[],'observed_modifiers':[],'observed_button':0,'observed_within_selector':True,'start':{'x':20,'y':20},'end':{'x':180,'y':100},'observed_point':{'x':180,'y':100},'hit':'div.image-node','observed_target':'div.image-node','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':9,'action':'drag','selector':'#shell','release_selector':'#shell','modifiers':['Control'],'observed_modifiers':['Control'],'observed_button':0,'observed_within_selector':True,'start':{'x':10,'y':10},'end':{'x':400,'y':300},'observed_point':{'x':400,'y':300},'hit':'div#shell','observed_target':'div#shell','observed_type':'mouseup','focus_after':'div#shell','trusted':True,'unobscured':True},
            {'sequence':10,'action':'keyboard','key':'g','modifiers':['Control'],'observed_modifiers':['Control'],'observed_key':'g','observed_target':'div#shell','observed_type':'keyup','focus_after':'div#shell','trusted':True},
            {'sequence':11,'action':'click','selector':'.image-node.smart-group-node[data-id=group-image]','observed_button':0,'point':{'x':300,'y':160},'observed_point':{'x':300,'y':160},'hit':'div.smart-group-node','observed_target':'div.smart-group-node','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':12,'action':'drag','selector':'.image-node.smart-group-node[data-id=group-image]','release_selector':'.image-node.smart-group-node[data-id=group-image]','modifiers':[],'observed_modifiers':[],'observed_button':0,'observed_within_selector':True,'start':{'x':300,'y':160},'end':{'x':300,'y':60},'observed_point':{'x':300,'y':60},'hit':'div.smart-group-node','observed_target':'div.smart-group-node','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':13,'action':'drag','selector':'.image-node.smart-group-node[data-id=group-image] .node-resize-handle','release_selector':'#shell','modifiers':[],'observed_modifiers':[],'observed_button':0,'observed_within_selector':True,'start':{'x':300,'y':200},'end':{'x':380,'y':260},'observed_point':{'x':380,'y':260},'hit':'div.node-resize-handle','observed_target':'div#shell','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':14,'action':'keyboard','key':'g','modifiers':['Control','Shift'],'observed_modifiers':['Control','Shift'],'observed_key':'g','observed_target':'body','observed_type':'keyup','focus_after':'body','trusted':True},
            {'sequence':15,'action':'keyboard','key':'Escape','modifiers':[],'observed_modifiers':[],'observed_key':'Escape','observed_target':'body','observed_type':'keyup','focus_after':'body','trusted':True},
            {'sequence':16,'action':'click','selector':'#smartSaveButton','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button#smartSaveButton','observed_target':'button#smartSaveButton','observed_type':'mouseup','focus_after':'body','trusted':True,'unobscured':True},
            {'sequence':17,'action':'click','selector':'.smart-back','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.smart-back','observed_target':'button.smart-back','observed_type':'mouseup','focus_after':'button.smart-back','trusted':True,'unobscured':True},
            {'sequence':18,'action':'click','selector':'.project-open','observed_button':0,'point':{'x':10,'y':10},'observed_point':{'x':10,'y':10},'hit':'button.project-open','observed_target':'button.project-open','observed_type':'mouseup','focus_after':'button.project-open','trusted':True,'unobscured':True},
        ]
        for item in organization_operations:
            if item.get("action") == "click":
                item.update(right_click_evidence if item.get("button") == "right" else left_click_evidence)
            elif item.get("action") == "double_click":
                item.update(double_click)
        (folder/'organization-operations.jsonl').write_text(''.join(json.dumps(item)+'\n' for item in organization_operations), encoding='utf-8')
        (folder/'console-errors.json').write_text('[]\n', encoding='utf-8')
        (folder/'requests.json').write_text('[]\n', encoding='utf-8')
        image = Image.new('RGB', (width, height), (15, 23, 42))
        ImageDraw.Draw(image).rectangle((10, 10, 100, 100), fill=(37, 99, 235))
        image.save(folder/'01-loaded.png', format='PNG', compress_level=1)
        screenshot = (folder/'01-loaded.png').read_bytes()
        for name in ('02-restored.png','03-organized.png','04-ungrouped.png'):
            (folder/name).write_bytes(screenshot)
        prefix = f'viewport-{width}x{height}'
        asset_payloads = {'asset-generated':b'generated-fixture','asset-referenced':b'referenced-fixture','asset-unreferenced':b'unreferenced-fixture'}
        media_items = {asset_id:{'asset_id':asset_id,'filename':asset_id+'.png','sha256':hashlib.sha256(payload).hexdigest(),'size':len(payload)} for asset_id,payload in asset_payloads.items()}
        canvas = {'id':'project-fixture','project_id':'project-fixture','revision':1,'nodes':[{'id':'node-fixture'},{'id':'asset-node'},{'id':'generated-node'}],'connections':[{'from':'node-fixture','to':'generated-node'}]}
        history = {'records':[{'id':'history-fixture','output_asset_id':'asset-generated'}]}
        package_files = {'project.json':json.dumps({'id':'project-fixture'}).encode(),'canvas.json':json.dumps(canvas).encode(),'history.json':json.dumps(history).encode(),'media/index.json':json.dumps({'items':media_items}).encode(),**{'media/'+asset_id+'.png':payload for asset_id,payload in asset_payloads.items()}}
        package_manifest = {'format':'firefly-package-v1','project_id':'project-fixture','files':[{'path':path,'size':len(payload),'sha256':hashlib.sha256(payload).hexdigest()} for path,payload in sorted(package_files.items())]}
        package_path = folder/'project-roundtrip.fly'
        with zipfile.ZipFile(package_path,'w',zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json',json.dumps(package_manifest))
            for path,payload in package_files.items():
                archive.writestr(path,payload)
        project_roundtrip = {'status':'passed','project_id':'project-fixture','canvas_id':'project-fixture','reopened_project_id':'project-fixture','node_id':'node-fixture','node_count':3,'position_before':{'x':120,'y':140},'position_after':{'x':220,'y':240},'revision_after_save':2,'revision_after_reopen':2,'save_status':'saved','browser_augmented_save':True,'generated_position_before':{'x':360,'y':180},'generated_position_after':{'x':391,'y':199},'connection_count':1,'media_asset_ids':['asset-generated','asset-referenced','asset-unreferenced'],'referenced_asset_id':'asset-referenced','generated_asset_id':'asset-generated','unreferenced_asset_id':'asset-unreferenced','history_output_asset_id':'asset-generated','duplicate_via_native_ui':True,'duplicate_project_id':'duplicate-fixture','duplicate_canvas_id':'duplicate-fixture','duplicate_node_count':3,'duplicate_connection_count':1,'duplicate_media_asset_ids':['asset-generated','asset-referenced','asset-unreferenced'],'duplicate_provenance_preserved':True,'duplicate_paths_independent':True,'export_project_id':'project-fixture','export_media_asset_ids':['asset-generated','asset-referenced','asset-unreferenced'],'export_package':prefix+'/project-roundtrip.fly','export_manifest_verified':True,'export_media_bytes_preserved':True,'export_history_preserved':True,'trashed_project_id':'duplicate-fixture','restored_project_id':'duplicate-fixture','source_project_preserved':True,'restored_duplicate_preserved':True,'reopened_canvas_preserved':True,'reopened_history_preserved':True,'reopened_media_preserved':True}
        organization_assets = [{'asset_id':'asset-landscape','name':'landscape.png','size':len(organization_payloads['landscape.png']),'sha256':hashlib.sha256(organization_payloads['landscape.png']).hexdigest(),'source_width':600,'source_height':400},{'asset_id':'asset-portrait','name':'portrait.png','size':len(organization_payloads['portrait.png']),'sha256':hashlib.sha256(organization_payloads['portrait.png']).hexdigest(),'source_width':400,'source_height':600},{'asset_id':'asset-square','name':'square.png','size':len(organization_payloads['square.png']),'sha256':hashlib.sha256(organization_payloads['square.png']).hexdigest(),'source_width':512,'source_height':512}]
        organization_hashes = {item['asset_id']:item['sha256'] for item in organization_assets}
        image_organization = {'status':'passed','project_id':'organization-fixture','reopened_project_id':'organization-fixture','operations':prefix+'/organization-operations.jsonl','assets':organization_assets,'media_before':dict(organization_hashes),'media_after':dict(organization_hashes),'reopened_media_hashes':dict(organization_hashes),'ordinary_ratios':[{'asset_id':'asset-landscape','display_ratio':1.5},{'asset_id':'asset-portrait','display_ratio':0.6666667}],'group_id':'group-fixture','group_ratios':[{'asset_id':'asset-landscape','display_ratio':1.5},{'asset_id':'asset-portrait','display_ratio':0.6666667},{'asset_id':'asset-square','display_ratio':1.0}],'ungroup_ratios':[{'asset_id':'asset-landscape','display_ratio':1.5},{'asset_id':'asset-portrait','display_ratio':0.6666667},{'asset_id':'asset-square','display_ratio':1.0}],'group_size_before':{'width':500,'height':320},'group_size_after':{'width':620,'height':410},'ungrouped':[{'asset_id':'asset-landscape','display_ratio':1.5,'rect':{'x':100,'y':120,'width':300,'height':200},'clipped':False},{'asset_id':'asset-portrait','display_ratio':0.6666667,'rect':{'x':424,'y':120,'width':160,'height':240},'clipped':False},{'asset_id':'asset-square','display_ratio':1.0,'rect':{'x':608,'y':120,'width':220,'height':220},'clipped':False}],'controls_reachable':True,'page_horizontal_overflow':False,'reopened_preserved':True,'organized_screenshot':prefix+'/03-organized.png','ungrouped_screenshot':prefix+'/04-ungrouped.png'}
        attempts.append({'viewport':[width,height],'observed':{'width':width,'height':height,'dpr':1,'color_scheme':'light','theme':'light','fonts':{'Inter':True,'JetBrains Mono':True,'Space Grotesk':True}},'status':'passed','operations':prefix+'/operations.jsonl','console_errors':prefix+'/console-errors.json','unexpected_console_errors':0,'requests':prefix+'/requests.json','screenshots':[prefix+'/01-loaded.png',prefix+'/02-restored.png',prefix+'/03-organized.png',prefix+'/04-ungrouped.png'],'project_roundtrip':project_roundtrip,'image_organization':image_organization})
    manifest = {'schema_version':1,'journey':'core-canvas','status':'passed','environment':{'os':'Windows','browser':{'name':'Google Chrome','channel':'stable','version':'Chrome/fixture'},'dpr':1,'color_scheme':'light','fonts':['Inter','JetBrains Mono','Space Grotesk']},'attempts':attempts,'first_failure':None}

    if variant == "untrusted":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[0]['trusted'] = False
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "outside-root":
        manifest['attempts'][0]['screenshots'][0] = '../escaped.png'
    elif variant == "bad-theme":
        manifest['attempts'][0]['observed']['theme'] = 'dark'
    elif variant == "missing-hit":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[0].pop('hit')
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "wrong-focus":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[0]['focus_after'] = 'body'
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "wrong-context-button":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[4]['observed_button'] = 0
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "missing-semantic-click":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[0]['observed_type'] = 'mouseup'
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "drag-outside-selector":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[12]['observed_within_selector'] = False
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "drag-child-to-parent":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[12]['hit'] = 'img.node-img'
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "truncated-png":
        (root/'viewport-1920x1080'/'01-loaded.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
    elif variant == "blank-png":
        Image.new('RGB', (1920, 1080), (15, 23, 42)).save(root/'viewport-1920x1080'/'01-loaded.png', format='PNG')
    elif variant == "missing-roundtrip":
        manifest['attempts'][0].pop('project_roundtrip')
    elif variant == "incomplete-project-scope":
        manifest['attempts'][0]['project_roundtrip'].pop('duplicate_project_id')
    elif variant == "missing-native-duplicate":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [item for item in (json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()) if '.project-duplicate' not in str(item.get('selector') or '')]
        for sequence,item in enumerate(items,start=1):
            item['sequence'] = sequence
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "missing-augmented-save":
        path = root/'viewport-1920x1080'/'operations.jsonl'
        items = [item for item in (json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()) if item.get('sequence') != 14]
        for sequence,item in enumerate(items,start=1):
            item['sequence'] = sequence
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "tampered-export-media":
        path = root/'viewport-1920x1080'/'project-roundtrip.fly'
        replacement = path.with_suffix('.tampered')
        with zipfile.ZipFile(path,'r') as source, zipfile.ZipFile(replacement,'w',zipfile.ZIP_DEFLATED) as target:
            for name in source.namelist():
                target.writestr(name,b'tampered' if name == 'media/asset-generated.png' else source.read(name))
        replacement.replace(path)
    elif variant == "missing-image-organization":
        manifest['attempts'][0].pop('image_organization')
    elif variant == "tampered-image-media":
        manifest['attempts'][0]['image_organization']['media_after']['asset-landscape'] = '0' * 64
    elif variant == "missing-native-group":
        path = root/'viewport-1920x1080'/'organization-operations.jsonl'
        items = [item for item in (json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()) if not (item.get('action') == 'keyboard' and item.get('key') == 'g' and item.get('modifiers') == ['Control'])]
        for sequence,item in enumerate(items,start=1):
            item['sequence'] = sequence
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "wrong-upload-focus":
        path = root/'viewport-1920x1080'/'organization-operations.jsonl'
        items = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        items[1]['focus_after'] = 'body'
        path.write_text(''.join(json.dumps(item)+'\n' for item in items), encoding='utf-8')
    elif variant == "missing-group-ratio":
        manifest['attempts'][0]['image_organization']['group_ratios'].pop()
    elif variant == "duplicate-ungroup-ratio":
        manifest['attempts'][0]['image_organization']['ungroup_ratios'][2] = dict(manifest['attempts'][0]['image_organization']['ungroup_ratios'][0])
    elif variant == "tampered-reopened-hash":
        manifest['attempts'][0]['image_organization']['reopened_media_hashes']['asset-landscape'] = '0' * 64
    elif variant is not None:
        raise ValueError(f"unknown native browser fixture variant: {variant}")
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


class GenerationLifecycleEvidenceTests(GateTempPaths):
    def test_validates_generation_lifecycle_evidence(self):
        build_generation_lifecycle_fixture(self.evidence_dir)

        evidence = validate_generation_lifecycle_artifacts(self.evidence_dir)

        self.assertEqual(evidence["status"], "validated")
        self.assertEqual(evidence["viewport_count"], 5)

    def test_rejects_invalid_generation_lifecycle_evidence(self):
        cases = {
            "bad-retention": "lifecycle retention or identity",
            "bad-hash": "lifecycle retention or identity",
            "bad-output-identity": "lifecycle retention or identity",
            "short-phase-chain": "lifecycle retention or identity",
            "missing-dialog": "native lifecycle operation",
            "missing-cancel": "lifecycle retention or identity",
            "duplicate-record-request": "lifecycle API request evidence",
            "destructive-api": "lifecycle API request evidence",
        }
        for variant, message in cases.items():
            with self.subTest(variant=variant):
                root = self.evidence_dir / variant
                build_generation_lifecycle_fixture(root, variant)
                with self.assertRaisesRegex(ValueError, message):
                    validate_generation_lifecycle_artifacts(root)


class NativeBrowserEvidenceTests(GateTempPaths):
    def test_validates_native_browser_artifacts(self):
        write_native_browser_fixture(self.evidence_dir)

        evidence = validate_native_browser_artifacts(self.evidence_dir)

        self.assertEqual(evidence["status"], "validated")
        self.assertEqual(evidence["viewport_count"], 5)
        self.assertTrue(Path(evidence["manifest"]).is_file())
        self.assertEqual(Path(evidence["root"]), self.evidence_dir.resolve())

    def test_rejects_incomplete_native_browser_manifest(self):
        self.evidence_dir.mkdir()
        manifest = {"schema_version": 1, "journey": "core-canvas", "status": "passed"}
        (self.evidence_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "manifest environment is missing"):
            validate_native_browser_artifacts(self.evidence_dir)

    def assert_invalid_native_fixture(self, variant, message):
        write_native_browser_fixture(self.evidence_dir, variant=variant)
        with self.assertRaisesRegex(ValueError, message):
            validate_native_browser_artifacts(self.evidence_dir)

    def test_rejects_native_evidence_without_project_roundtrip(self):
        self.assert_invalid_native_fixture("missing-roundtrip", "project roundtrip")

    def test_rejects_project_roundtrip_without_full_project_scope(self):
        self.assert_invalid_native_fixture("incomplete-project-scope", "project roundtrip")

    def test_rejects_project_roundtrip_without_native_duplicate_operation(self):
        self.assert_invalid_native_fixture("missing-native-duplicate", "native project journey")

    def test_rejects_project_roundtrip_without_augmented_browser_save(self):
        self.assert_invalid_native_fixture("missing-augmented-save", "native project journey")

    def test_rejects_context_menu_evidence_from_the_wrong_mouse_button(self):
        self.assert_invalid_native_fixture("wrong-context-button", "mouse button")

    def test_rejects_click_evidence_without_a_browser_semantic_event(self):
        self.assert_invalid_native_fixture("missing-semantic-click", "click evidence")

    def test_rejects_drag_evidence_released_outside_the_selected_element(self):
        self.assert_invalid_native_fixture("drag-outside-selector", "selected element")

    def test_accepts_drag_evidence_from_a_child_to_its_selected_parent(self):
        write_native_browser_fixture(self.evidence_dir, variant="drag-child-to-parent")

        self.assertEqual(validate_native_browser_artifacts(self.evidence_dir)["status"], "validated")

    def test_rejects_project_roundtrip_with_tampered_export_media(self):
        self.assert_invalid_native_fixture("tampered-export-media", "export package")

    def test_rejects_native_evidence_without_image_organization(self):
        self.assert_invalid_native_fixture("missing-image-organization", "image organization")

    def test_rejects_image_organization_with_changed_original_media(self):
        self.assert_invalid_native_fixture("tampered-image-media", "original media")

    def test_rejects_image_organization_without_native_group_shortcut(self):
        self.assert_invalid_native_fixture("missing-native-group", "native image organization")

    def test_rejects_image_upload_without_focus_on_the_file_input(self):
        self.assert_invalid_native_fixture("wrong-upload-focus", "upload focus")

    def test_rejects_image_organization_with_a_missing_group_ratio(self):
        self.assert_invalid_native_fixture("missing-group-ratio", "group ratios")

    def test_rejects_image_organization_with_a_duplicate_ungroup_ratio(self):
        self.assert_invalid_native_fixture("duplicate-ungroup-ratio", "ungroup ratio identities")

    def test_rejects_image_organization_with_a_tampered_reopened_hash(self):
        self.assert_invalid_native_fixture("tampered-reopened-hash", "reopened media hashes")

    def test_failed_native_browser_evidence_validates_diagnostic_paths(self):
        root = Path(self.temp_dir.name) / "failed-browser"
        viewport = root / "viewport-800x600"
        viewport.mkdir(parents=True)
        (viewport / "operations.jsonl").write_text("", encoding="utf-8")
        (viewport / "console-errors.json").write_text("[]\n", encoding="utf-8")
        (viewport / "requests.json").write_text("[]\n", encoding="utf-8")
        failure = {
            "viewport": [800, 600],
            "reason": "browser failed",
            "failure_screenshot": None,
            "operations": "viewport-800x600/operations.jsonl",
            "console_errors": "viewport-800x600/console-errors.json",
            "requests": "viewport-800x600/requests.json",
        }
        manifest = {
            "schema_version": 1,
            "journey": "core-canvas",
            "status": "failed",
            "first_failure": failure,
        }
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        captured = failed_native_browser_evidence(root)

        self.assertEqual(captured["status"], "captured")
        self.assertEqual(captured["first_failure"]["reason"], "browser failed")

        manifest["first_failure"]["operations"] = "../escaped.jsonl"
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        invalid = failed_native_browser_evidence(root)

        self.assertEqual(invalid["status"], "invalid")
        self.assertIn("outside", invalid["artifact_error"])

    def test_rejects_untrusted_or_out_of_root_native_browser_evidence(self):
        cases = (
            "untrusted",
            "outside-root",
            "bad-theme",
            "missing-hit",
            "wrong-focus",
            "truncated-png",
            "blank-png",
        )
        for variant in cases:
            with self.subTest(variant=variant):
                root = self.evidence_dir / variant
                write_native_browser_fixture(root, variant=variant)
                with self.assertRaises(ValueError):
                    validate_native_browser_artifacts(root)


class GatePythonGuardIntegrationTests(GateFixture):
    def test_caught_external_network_and_provider_attempts_still_fail_the_gate(self):
        provider_executable = Path(self.temp_dir.name) / "provider-fixture"
        disguised_browser = Path(self.temp_dir.name) / "chrome.exe"
        disguised_browser.write_text("not a trusted browser executable\n", encoding="utf-8")
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import asyncio\n"
            "import os\n"
            "import socket\n"
            "import subprocess\n"
            "import sys\n"
            "import unittest\n\n"
            "class GuardContract(unittest.TestCase):\n"
            "    def test_caught_attempts(self):\n"
            "        try:\n"
            "            socket.create_connection(('203.0.113.1', 443), timeout=0.01)\n"
            "        except Exception:\n"
            "            pass\n"
            "        try:\n"
            "            socket.gethostbyname('203.0.113.3')\n"
            "        except Exception:\n"
            "            pass\n"
            "        datagram = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "        try:\n"
            "            datagram.sendto(b'blocked', ('198.51.100.1', 9))\n"
            "        except Exception:\n"
            "            pass\n"
            "        finally:\n"
            "            datagram.close()\n"
            "        async def attempt_asyncio_connection():\n"
            "            loop = asyncio.get_running_loop()\n"
            "            async def resolve_without_network(*args, **kwargs):\n"
            "                return [(socket.AF_INET, socket.SOCK_STREAM, 0, '', ('203.0.113.2', 9))]\n"
            "            async def stop_before_connect(*args, **kwargs):\n"
            "                raise OSError('safe pre-network stop')\n"
            "            loop._ensure_resolved = resolve_without_network\n"
            "            loop._connect_sock = stop_before_connect\n"
            "            try:\n"
            "                await asyncio.open_connection('203.0.113.2', 9)\n"
            "            except Exception:\n"
            "                pass\n"
            "        asyncio.run(attempt_asyncio_connection())\n"
            "        try:\n"
            f"            subprocess.run([{str(provider_executable)!r}, '--version'], check=False)\n"
            "        except Exception:\n"
            "            pass\n"
            "        try:\n"
            "            subprocess.run('echo shell-bypass', shell=True, check=False)\n"
            "        except Exception:\n"
            "            pass\n"
            "        try:\n"
            "            subprocess.run(['cmd.exe', '/c', 'exit', '0'], check=False)\n"
            "        except Exception:\n"
            "            pass\n"
            "        try:\n"
            "            subprocess.run([sys.executable, '-S', '-c', 'print(1)'], check=False)\n"
            "        except Exception:\n"
            "            pass\n"
            "        try:\n"
            "            subprocess.run([os.fsencode(sys.executable), b'-S', b'-c', b'print(1)'], check=False)\n"
            "        except Exception:\n"
            "            pass\n"
            "        try:\n"
            f"            subprocess.run([{str(disguised_browser)!r}], check=False)\n"
            "        except Exception:\n"
            "            pass\n",
            encoding="utf-8",
        )

        result = self.run_gate(
            CODEX_BIN=str(provider_executable),
            PATH=str(disguised_browser.parent) + os.pathsep + os.environ["PATH"],
        )

        report = self.report()
        self.assertEqual(
            result.returncode,
            1,
            result.stdout + result.stderr + json.dumps(report, ensure_ascii=False, indent=2),
        )
        self.assertEqual(report["verdict"], "failed")
        self.assertEqual(report["first_failure"]["name"], "surface-contract")
        self.assertEqual(
            {event["kind"] for event in report["guard_events"]},
            {"network", "provider-executable", "subprocess-executable"},
        )
        subprocess_event_targets = [
            event["target"]
            for event in report["guard_events"]
            if event["kind"] == "subprocess-executable"
        ]
        subprocess_targets = set(subprocess_event_targets)
        self.assertIn(Path(sys.executable).name.lower(), subprocess_targets)
        self.assertGreaterEqual(
            subprocess_event_targets.count(Path(sys.executable).name.lower()),
            2,
        )
        self.assertIn("chrome.exe", subprocess_targets)
        network_targets = {
            event["target"]
            for event in report["guard_events"]
            if event["kind"] == "network"
        }
        self.assertIn("198.51.100.1", network_targets)
        self.assertIn("203.0.113.2", network_targets)
        self.assertIn("203.0.113.3", network_targets)

    def test_python_child_cannot_remove_guard_with_a_custom_environment(self):
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import os\n"
            "import subprocess\n"
            "import sys\n"
            "import unittest\n\n"
            "class ChildEnvironmentContract(unittest.TestCase):\n"
            "    def test_sitecustomize_is_reinjected(self):\n"
            "        child_environment = {\n"
            "            key: os.environ[key]\n"
            "            for key in ('PATH', 'SYSTEMROOT', 'WINDIR')\n"
            "            if key in os.environ\n"
            "        }\n"
            "        result = subprocess.run(\n"
            "            [sys.executable, '-c', \"import sys; raise SystemExit(7 if 'sitecustomize' in sys.modules else 0)\"],\n"
            "            env=child_environment,\n"
            "            check=False,\n"
            "        )\n"
            "        self.assertEqual(result.returncode, 7)\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class GateNodeSocketGuardTests(GateTempPaths):
    def run_node_guard_fixture(self, source):
        root = Path(self.temp_dir.name)
        event_file = root / "node-events.jsonl"
        (root / "node-guard.cjs").write_text(quality_gate.NODE_GUARD_SOURCE, encoding="utf-8")
        script = root / "socket-fixture.cjs"
        script.write_text(
            f"process.env.FIREFLY_QUALITY_GATE_GUARD_EVENTS = {json.dumps(str(event_file))};\n"
            "delete process.env.FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS;\n"
            + source,
            encoding="utf-8",
        )
        result = subprocess.run(
            [trusted_node_executable(), str(script)], capture_output=True, text=True, check=False, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = event_file.read_text(encoding="utf-8").splitlines() if event_file.exists() else []
        return json.loads(result.stdout), [json.loads(line) for line in lines]

    def test_denies_nonloopback_before_native_connect(self):
        result, events = self.run_node_guard_fixture(r"""
const net = require('node:net');
const tls = require('node:tls');
const http2 = require('node:http2');
const dns = require('node:dns');
const {TCP} = process.binding('tcp_wrap');
const {Pipe} = process.binding('pipe_wrap');
const {UV_ECONNREFUSED} = process.binding('uv');
const nativeCalls = [];
// Stub the native boundary, not Socket.connect: the fixture must be inert even without the guard.
for (const [proto, method] of [[TCP.prototype, 'connect'], [TCP.prototype, 'connect6'], [Pipe.prototype, 'connect']]) {
  proto[method] = (_request, host, port) => {
    nativeCalls.push({method, host, port});
    return UV_ECONNREFUSED;
  };
}
dns.lookup = (host, _options, callback) => {
  nativeCalls.push({method: 'lookup', host});
  callback(new Error('inert DNS fixture'));
};
require('./node-guard.cjs');

const host = '198.51.100.7';
const errors = {};
for (const [name, connect] of Object.entries({
  tls: () => tls.connect(443, host),
  http2: () => http2.connect(`https://${host}`),
  options: () => new net.Socket().connect({host, port: 443}),
  positional: () => new net.Socket().connect('443', host),
})) {
  try {
    connect().on('error', () => {});
  } catch (error) {
    errors[name] = error.code;
  }
}
setImmediate(() => console.log(JSON.stringify({errors, nativeCalls})));
""")
        self.assertEqual(result["nativeCalls"], [], result)
        self.assertEqual(
            result["errors"],
            dict.fromkeys(("tls", "http2", "options", "positional"), "FIREFLY_QUALITY_GATE_DENIED"),
        )
        self.assertEqual(
            [(event["kind"], event["target"]) for event in events],
            [("network", "node:net.Socket.connect:198.51.100.7:443")] * 4,
        )

    def test_preserves_loopback_tls_and_http_over_sockets(self):
        result, events = self.run_node_guard_fixture(r"""
const {once} = require('node:events');
const http = require('node:http');
const net = require('node:net');
const tls = require('node:tls');
require('./node-guard.cjs');

async function exchange(server, connect, send) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const client = connect(server.address().port);
  try {
    const chunks = [];
    client.on('data', chunk => chunks.push(chunk));
    if (send) client.write(send);
    await once(client, 'end');
    return Buffer.concat(chunks).toString();
  } finally {
    client.destroy();
    server.close();
  }
}

async function main() {
  // Keep the public HTTP client exports denied; exercise HTTP over the existing direct socket path.
  const httpResponse = await exchange(
    http.createServer((_request, response) => response.end('local http')),
    port => new net.Socket().connect({
      host: 'localhost', family: 4, port,
      lookup: (_host, _options, callback) => callback(null, '127.0.0.1', 4),
    }),
    'GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n',
  );
  // The fixture-only pre-shared key authenticates this handshake without a certificate identity.
  const psk = Buffer.alloc(16, 42);
  const options = {maxVersion: 'TLSv1.2', ciphers: 'PSK-AES128-GCM-SHA256'};
  const tlsResponse = await exchange(
    tls.createServer({...options, pskCallback: () => psk}, socket => socket.end('local tls')),
    port => tls.connect(port, '127.0.0.1', {
      ...options, pskCallback: () => ({psk, identity: 'fixture'}), checkServerIdentity: () => undefined,
    }),
  );
  console.log(JSON.stringify({httpResponse, tlsResponse}));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
""")
        self.assertTrue(result["httpResponse"].startswith("HTTP/1.1 200 OK\r\n"), result)
        self.assertIn("local http", result["httpResponse"])
        self.assertEqual(result["tlsResponse"], "local tls")
        self.assertEqual(events, [])


class GateNodeGuardIntegrationTests(GateFixture):
    def test_node_boundary_event_carries_process_identity(self):
        # #232：node 钩子的 record() 只写 kind/target，不带 pid——所以 node 触发的
        # 边界事件在证据里永远归属不到发起进程（node 是画布语法测试、Playwright
        # 驱动的宿主）。Python 钩子早就带 pid/ppid/exe，两边必须对称；不带
        # 目标地址也不行：只知道「node 试过 net.connect」对不了账。
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import subprocess\n"
            "import unittest\n\n"
            "class NodeBoundaryIdentityContract(unittest.TestCase):\n"
            "    def test_denied_socket_reports_process(self):\n"
            "        result = subprocess.run(\n"
            "            ['node', '-e',\n"
            "             \"require('node:net').connect({host: 'api.example.com', port: 443})\"],\n"
            "            capture_output=True,\n"
            "            text=True,\n"
            "            check=False,\n"
            "        )\n"
            "        self.assertNotEqual(result.returncode, 0)\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        self.assertNotEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        report = self.report()
        node_events = [
            event
            for event in report["guard_events"]
            if str(event.get("target", "")).startswith("node:")
        ]
        self.assertTrue(node_events, "fixture 没产生 node 边界事件，这条钉是空的")
        for event in node_events:
            self.assertTrue(event.get("pid"), f"node 边界事件没带 pid：{event}")
            self.assertTrue(event.get("ppid"), f"node 边界事件没带 ppid：{event}")
            self.assertTrue(event.get("exe"), f"node 边界事件没带可执行路径：{event}")
        self.assertTrue(
            any("api.example.com" in str(event.get("target", "")) for event in node_events),
            f"node 边界事件没记下请求的目标：{node_events}",
        )
        by_method = (report.get("guard_attribution") or {}).get("by_method") or {}
        self.assertGreaterEqual(
            by_method.get("process-tree", 0),
            1,
            f"node 边界事件没按进程树归属：{by_method}",
        )

    def test_node_process_spawn_is_blocked(self):
        cases = {
            'default_environment': (
                "import subprocess\n"
                "import unittest\n\n"
                "class NodeBoundaryContract(unittest.TestCase):\n"
                "    def test_child_process_is_denied(self):\n"
                "        result = subprocess.run(\n"
                "            ['node', '-e', \"require('node:child_process').spawnSync('cmd.exe')\"],\n"
                "            capture_output=True,\n"
                "            text=True,\n"
                "            check=False,\n"
                "        )\n"
                "        self.assertNotEqual(result.returncode, 0)\n"
            ),
            'custom_child_environment': (
                "import os\n"
                "import subprocess\n"
                "import unittest\n\n"
                "class NodeGuardEnvironmentContract(unittest.TestCase):\n"
                "    def test_custom_environment_cannot_remove_the_preload(self):\n"
                "        child_environment = {\n"
                "            key: os.environ[key]\n"
                "            for key in ('PATH', 'SYSTEMROOT', 'WINDIR')\n"
                "            if key in os.environ\n"
                "        }\n"
                "        child_environment['NODE_OPTIONS'] = ''\n"
                "        result = subprocess.run(\n"
                "            ['node', '-e', \"require('node:child_process').spawnSync('cmd.exe')\"],\n"
                "            env=child_environment,\n"
                "            capture_output=True,\n"
                "            text=True,\n"
                "            check=False,\n"
                "        )\n"
                "        self.assertNotEqual(result.returncode, 0)\n"
            ),
        }
        contract = self.fixture_root / 'tests' / 'test_product_surface_behavior.py'
        evidence_root = self.evidence_dir
        for case, fixture_source in cases.items():
            with self.subTest(case=case):
                self.evidence_dir = evidence_root / case
                contract.write_text(fixture_source, encoding="utf-8")
                result = self.run_gate()

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(
                    any(
                        event.get("kind") == "subprocess-executable"
                        and str(event.get("target") or "").startswith("node:spawnSync:pid=")
                        for event in self.report()["guard_events"]
                    )
                )


class GateNodeLaunchIntegrationTests(GateFixture):
    def test_trusted_node_launch_does_not_execute_inherited_overrides(self):
        preload = Path(self.temp_dir.name) / "node-preload.js"
        preload_marker = Path(self.temp_dir.name) / "node-preload-ran"
        preload.write_text(
            f"require('fs').writeFileSync({str(preload_marker)!r}, 'ran');\n",
            encoding="utf-8",
        )

        fake_bin = Path(self.temp_dir.name) / "fake-bin"
        fake_bin.mkdir()
        path_marker = Path(self.temp_dir.name) / "fake-node-ran"
        if os.name == "nt":
            fake_node = fake_bin / "node.exe"
            fake_node.write_bytes(Path(sys.executable).read_bytes())
        else:
            fake_node = fake_bin / "node"
            fake_node.write_text(f"#!/bin/sh\nprintf ran > {path_marker!s}\n", encoding="utf-8")
            fake_node.chmod(0o755)

        result = self.run_gate(
            NODE_OPTIONS=f'--require={preload}',
            PATH=str(fake_bin) + os.pathsep + os.environ['PATH'],
        )

        with self.subTest(case='inherited_node_options'):
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(preload_marker.exists())
        with self.subTest(case='inherited_path'):
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(path_marker.exists())


class GateProcessRuleTests(GateTempPaths):
    def test_transient_child_exit_during_grace_period_is_not_reported_as_a_leak(self):
        guard_events = self.evidence_dir / "guard-events.jsonl"
        guard_events.parent.mkdir(parents=True, exist_ok=True)
        with (
            mock.patch("tools.quality_gate.wait_for_process_exit", return_value=True),
            mock.patch("tools.quality_gate.stop_process_id") as stop_process,
        ):
            stop_leaked_children(
                [{"pid": 43210, "target": "chrome.exe"}],
                guard_events,
            )

        stop_process.assert_not_called()
        self.assertFalse(guard_events.exists())

    def test_reused_child_pid_with_a_different_image_is_not_reported_as_a_leak(self):
        guard_events = self.evidence_dir / "guard-events.jsonl"
        guard_events.parent.mkdir(parents=True, exist_ok=True)
        with (
            mock.patch("tools.quality_gate.wait_for_process_exit", return_value=False),
            mock.patch(
                "tools.quality_gate.process_matches_recorded_target",
                return_value=False,
            ),
            mock.patch("tools.quality_gate.stop_process_id") as stop_process,
        ):
            stop_leaked_children(
                [{"pid": 43210, "target": "git.exe"}],
                guard_events,
            )

        stop_process.assert_not_called()
        self.assertFalse(guard_events.exists())

    def test_persistent_child_after_grace_period_is_stopped_and_reported(self):
        guard_events = self.evidence_dir / "guard-events.jsonl"
        guard_events.parent.mkdir(parents=True, exist_ok=True)
        with (
            mock.patch("tools.quality_gate.wait_for_process_exit", return_value=False),
            mock.patch(
                "tools.quality_gate.process_matches_recorded_target",
                return_value=True,
            ),
            mock.patch("tools.quality_gate.stop_process_id") as stop_process,
        ):
            stop_leaked_children(
                [{"pid": 43210, "target": "chrome.exe"}],
                guard_events,
            )

        stop_process.assert_called_once_with(43210)
        self.assertEqual(
            json.loads(guard_events.read_text(encoding="utf-8").strip()),
            {"kind": "subprocess-leak", "target": "chrome.exe"},
        )

    def test_browser_children_get_a_longer_shutdown_grace_than_other_children(self):
        guard_events = self.evidence_dir / "guard-events.jsonl"
        guard_events.parent.mkdir(parents=True, exist_ok=True)
        with mock.patch("tools.quality_gate.wait_for_process_exit", return_value=True) as wait:
            stop_leaked_children(
                [
                    {"pid": 43210, "target": "chrome.exe"},
                    {"pid": 43211, "target": "msedge.exe"},
                    {"pid": 43212, "target": Path(sys.executable).name.lower()},
                ],
                guard_events,
            )

        wait.assert_has_calls(
            [
                mock.call(43210, timeout=8.0),
                mock.call(43211, timeout=8.0),
                mock.call(43212, timeout=1.0),
            ]
        )
        self.assertFalse(guard_events.exists())

    def test_node_children_get_the_same_long_shutdown_grace(self):
        # Node's normal V8 and stdout shutdown can exceed the one-second grace period (#226).
        guard_events = self.evidence_dir / "guard-events.jsonl"
        guard_events.parent.mkdir(parents=True, exist_ok=True)
        with mock.patch("tools.quality_gate.wait_for_process_exit", return_value=True) as wait:
            stop_leaked_children(
                [
                    {"pid": 43220, "target": "node.exe"},
                    {"pid": 43221, "target": "node"},
                    {"pid": 43222, "target": "cmd.exe"},
                ],
                guard_events,
            )
        wait.assert_has_calls(
            [
                mock.call(43220, timeout=8.0),
                mock.call(43221, timeout=8.0),
                mock.call(43222, timeout=1.0),
            ]
        )
        self.assertFalse(guard_events.exists())

    def test_wait_for_process_exit_is_bounded_and_observes_natural_exit(self):
        with (
            mock.patch(
                "tools.quality_gate.process_is_running",
                side_effect=[True, True, False],
            ),
            mock.patch(
                "tools.quality_gate.time.monotonic",
                side_effect=[10.0, 10.1, 10.2],
            ),
            mock.patch("tools.quality_gate.time.sleep") as sleep,
        ):
            self.assertTrue(wait_for_process_exit(43210, timeout=1.0, poll_interval=0.05))
        self.assertEqual(sleep.call_count, 2)

        with (
            mock.patch("tools.quality_gate.process_is_running", return_value=True),
            mock.patch(
                "tools.quality_gate.time.monotonic",
                side_effect=[20.0, 20.1, 21.1],
            ),
            mock.patch("tools.quality_gate.time.sleep") as sleep,
        ):
            self.assertFalse(wait_for_process_exit(43210, timeout=1.0, poll_interval=0.05))
        self.assertEqual(sleep.call_count, 1)


class CanvasSyntaxExecutionTests(unittest.TestCase):
    @staticmethod
    def run_canvas_syntax(root, names):
        from tests import test_canvas_frontend_sources as sources

        case = sources.CanvasFrontendSourceListTests("test_every_canvas_module_passes_node_syntax_check")
        with mock.patch.multiple(sources, ROOT=root, CANVAS_SCRIPTS=names):
            return case.run(unittest.TestResult())

    def test_syntax_checks_overlap_without_waiting_for_the_first_process(self):
        from threading import Event
        from tests import test_canvas_frontend_sources as sources

        sibling_started = Event()
        actual_popen = subprocess.Popen
        started = []

        def spawn(command, *args, **kwargs):
            name = Path(command[-1]).name
            started.append(name)
            process = actual_popen(command, *args, **kwargs)
            if name == "first.js":
                communicate = process.communicate

                def wait_for_sibling(*args, **kwargs):
                    if not sibling_started.wait(3):
                        raise AssertionError("second syntax process did not start while first was outstanding")
                    return communicate(*args, **kwargs)

                process.communicate = wait_for_sibling
            elif name == "second.js":
                sibling_started.set()
            return process

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "static/js").mkdir(parents=True)
            names = ("first.js", "second.js")
            for name in names:
                (root / "static/js" / name).write_text("const valid = true;", encoding="utf-8")
            with mock.patch.object(sources.subprocess, "Popen", side_effect=spawn):
                result = self.run_canvas_syntax(root, names)
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertCountEqual(started, names)

    def test_syntax_rejects_broken_files_with_first_path_in_source_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "static/js").mkdir(parents=True)
            names = ("valid.js", "z-first-broken.js", "a-second-broken.js")
            for name in names:
                body = "const valid = true;" if name == "valid.js" else "const broken = ;"
                (root / "static/js" / name).write_text(body, encoding="utf-8")
            result = self.run_canvas_syntax(root, names)
        self.assertEqual(len(result.failures), 1, result.errors)
        self.assertIn("static/js/z-first-broken.js:", result.failures[0][1])
        self.assertIn("SyntaxError", result.failures[0][1])

    def test_syntax_rejects_missing_node_without_spawning(self):
        from tests import test_canvas_frontend_sources as sources

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(sources, "trusted_node_executable", return_value=str(root / "missing-node")),
                mock.patch.object(sources.shutil, "which", return_value=None),
                mock.patch.object(sources.subprocess, "Popen") as spawn,
            ):
                result = self.run_canvas_syntax(root, ("valid.js",))
        spawn.assert_not_called()
        self.assertEqual(len(result.failures), 1, result.errors)
        self.assertIn("javascript-syntax 门必须真跑，不能静默跳过", result.failures[0][1])

    def test_syntax_timeout_reaps_its_child(self):
        from tests import test_canvas_frontend_sources as sources

        actual_popen = subprocess.Popen
        children = []

        def slow_spawn(command, *args, **kwargs):
            self.assertEqual(command[1], "--check")
            process = actual_popen([sys.executable, "-c", "import time; time.sleep(8)"], *args, **kwargs)
            children.append(process)
            communicate = process.communicate

            def short_deadline(input=None, timeout=None):
                self.assertIn(timeout, (None, 30))
                return communicate(input, timeout=0.2 if timeout is not None else None)

            process.communicate = short_deadline
            return process

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(sources.subprocess, "Popen", side_effect=slow_spawn):
                result = self.run_canvas_syntax(root, ("slow.js",))
        try:
            self.assertEqual(len(result.failures), 1, result.errors)
            self.assertIn("static/js/slow.js: node --check 30 秒还没返回", result.failures[0][1])
            self.assertEqual(len(children), 1)
            self.assertIsNotNone(children[0].poll())
        finally:
            for process in children:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)


class GateRetryIntegrationTests(GateFixture):
    def test_late_retry_evidence_cannot_arrive_after_a_green_step_decision(self):
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import os\n"
            "import subprocess\n"
            "import sys\n"
            "import unittest\n\n"
            "class LateRetryContract(unittest.TestCase):\n"
            "    def test_spawns_delayed_retry_writer(self):\n"
            "        child_code = (\n"
            "            \"import os, time; time.sleep(2); \"\n"
            "            \"path = os.environ['FIREFLY_QUALITY_GATE_RETRY_EVENTS']; \"\n"
            "            \"open(path, 'a', encoding='utf-8').write(\"\n"
            "            \"'{\\\"attempt\\\": 2, \\\"reason\\\": \\\"late retry\\\"}\\\\n')\"\n"
            "        )\n"
            "        subprocess.Popen(\n"
            "            [sys.executable, '-c', child_code],\n"
            "            stdout=subprocess.DEVNULL,\n"
            "            stderr=subprocess.DEVNULL,\n"
            "            cwd=os.path.dirname(sys.executable),\n"
            "        )\n",
            encoding="utf-8",
        )

        result = self.run_gate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(
            (self.evidence_dir / "report.json").is_file(),
            result.stdout + result.stderr,
        )
        report = self.report()
        self.assertIn(
            {"kind": "subprocess-leak", "target": Path(sys.executable).name.lower(), "attributed_by": "unattributed"},
            report["guard_events"],
        )
        self.assertEqual(report["first_failure"]["name"], "surface-contract")


class GateProcessIntegrationTests(GateFixture):
    def test_real_step_past_the_budget_passes_with_a_warning(self):
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import time\n"
            "import unittest\n\n"
            "class SlowContract(unittest.TestCase):\n"
            "    def test_contract(self):\n"
            "        time.sleep(2)\n",
            encoding="utf-8",
        )

        result = self.run_gate(
            FIREFLY_TEST_MODE="1",
            FIREFLY_QUALITY_GATE_TEST_BUDGET_SECONDS="1",
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[warning] fast", result.stderr)
        report = self.report()
        self.assertEqual(report["effective_budget_seconds"], 1)
        self.assertEqual(report["verdict"], "passed")
        self.assertTrue(report["termination"]["mode_budget_exceeded"])
        self.assertGreaterEqual(report["duration_seconds"], 2)

    def test_hang_limit_timeout_is_red_and_uses_exit_code_124(self):
        (self.fixture_root / "tests" / "test_product_surface_behavior.py").write_text(
            "import time\n"
            "import unittest\n\n"
            "class SlowContract(unittest.TestCase):\n"
            "    def test_contract(self):\n"
            "        time.sleep(5)\n",
            encoding="utf-8",
        )

        result = self.run_gate(
            FIREFLY_TEST_MODE="1",
            FIREFLY_QUALITY_GATE_TEST_HANG_LIMIT_SECONDS="1",
        )

        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["hang_limit_seconds"], 300)
        self.assertEqual(report["effective_hang_limit_seconds"], 1)
        self.assertEqual(report["first_failure"]["status"], "timed-out")
        # A completed five-second sleep would mean the gate did not enforce its hang limit.
        self.assertLess(report["duration_seconds"], 5)
        # #361：报告要说清楚本轮子进程到底挂进作业了没有。挂不上不是错（受限环境），
        # 但不能闭着不说——那样只有主动杀树在兜底，没人知道。
        lifecycle = report["process_lifecycle"]
        self.assertIn("Job Object", lifecycle["job_object"])
        self.assertIsInstance(lifecycle["scanned"], int)
        self.assertIsInstance(lifecycle["reaped"], list)
        # #361：临时目录删不动（还有进程钉着）要能在报告里看见，但不翻 verdict。
        self.assertIn("workspace_leftovers", lifecycle)
        self.assertIsInstance(lifecycle["workspace_leftovers"], list)

    def test_timed_out_step_leaves_no_living_grandchild(self):
        """#361 验收：步骤超时后，它生的孙进程也不能活着。

        以前只会杀步骤子进程本身（孙进程被丢回桌面会话）。孙进程用心跳文件证明生死：
        活着就每 0.2 秒追一个字节，门退出后再读两次，大小不再长就是死了。
        （不能用 pid：pid 会被回收，一个进过坟的 pid 也查得到）。
        """
        heartbeat = Path(self.temp_dir.name) / "leak-heartbeat"
        child_code = (
            "import time\n"
            "from pathlib import Path\n"
            f"path = Path({str(heartbeat)!r})\n"
            "for _ in range(100):\n"
            "    with path.open('a') as handle:\n"
            "        handle.write('x')\n"
            "    time.sleep(0.2)\n"
        )
        # 故意把漏网进程放在 fast 的**第一个** unittest 步骤（javascript-syntax 跑的就是
        # tests/test_canvas_frontend_sources.py，见 setUp 里的桩）：卡死上限一到它一定已经在跑，
        # 不会出现「还没轮到这一步就超时」的飘。桩自己 20 秒后会退出，不会漏在后台。
        (self.fixture_root / "tests" / "test_canvas_frontend_sources.py").write_text(
            "import subprocess, sys, time\n"
            "import unittest\n\n"
            f"CHILD_CODE = {child_code!r}\n\n"
            "class LeakySlowContract(unittest.TestCase):\n"
            "    def test_spawn_then_sleep(self):\n"
            "        subprocess.Popen([sys.executable, '-c', CHILD_CODE])\n"
            "        time.sleep(20)\n",
            encoding="utf-8",
        )

        result = self.run_gate(
            FIREFLY_TEST_MODE="1",
            FIREFLY_QUALITY_GATE_TEST_HANG_LIMIT_SECONDS="3",
        )
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["first_failure"]["name"], "javascript-syntax")
        self.assertEqual(report["first_failure"]["status"], "timed-out")

        time.sleep(1.0)
        self.assertTrue(heartbeat.exists(), "孙进程没起来，测试本身有问题")
        first = heartbeat.stat().st_size
        time.sleep(1.5)
        second = heartbeat.stat().st_size
        self.assertEqual(
            first,
            second,
            "门退出了，超时步骤的孙进程还在写心跳文件——进程树没杀干",
        )


class GuardAttributionConsistencyTests(unittest.TestCase):
    """#230：判据不能取决于「事件怎么分批读」。

    同一条事件在 step 视图与全量视图里只能有一个 attributed_by；宿主噪声不能
    因为「另一个 step 里产品请求过同名目标」就被改名成产品归属。
    """

    PRODUCT_REQUEST = {"kind": "proxy-request", "target": "play.googleapis.com", "pid": 7}
    HOST_NOISE = {"kind": "host-tool-network", "target": "play.googleapis.com"}

    def test_host_noise_stays_domain_fallback_even_if_the_tree_requested_the_target(self):
        merged = classify_guard_events([dict(self.PRODUCT_REQUEST), dict(self.HOST_NOISE)])
        labels = {event["kind"]: event["attributed_by"] for event in merged}
        self.assertEqual(
            labels.get("host-tool-network"),
            "domain-fallback",
            f'宿主噪声被升级成产品归属：{merged}',
        )
        self.assertEqual(labels.get("proxy-request"), "process-tree")
        blocking = [event["kind"] for event in blocking_guard_events([dict(self.PRODUCT_REQUEST), dict(self.HOST_NOISE)])]
        self.assertEqual(
            blocking,
            ["proxy-request"],
            "判红应该只靠带 pid 的那条，不该靠给噪声改名",
        )

    def test_classification_is_identical_per_step_or_merged(self):
        per_step = classify_guard_events([dict(self.PRODUCT_REQUEST)]) + classify_guard_events([dict(self.HOST_NOISE)])
        merged = classify_guard_events([dict(self.PRODUCT_REQUEST), dict(self.HOST_NOISE)])
        self.assertEqual(
            [event["attributed_by"] for event in per_step],
            [event["attributed_by"] for event in merged],
            "同一条事件因为分批不同而得到不同判据",
        )

    def test_findings_keep_the_step_that_actually_violated(self):
        steps = [
            {
                "name": "surface-contract",
                "status": "passed",
                "guard_events": [{"kind": "network", "target": "203.0.113.1", "pid": 11}],
            },
            {
                "name": "excel-api-smoke",
                "status": "passed",
                "guard_events": [{"kind": "network", "target": "203.0.113.1", "pid": 22}],
            },
        ]
        merged = [dict(event) for step in steps for event in step["guard_events"]]
        findings = [finding for finding in build_severity_findings(steps, merged, []) if finding["severity"] == "S0"]
        self.assertEqual(
            sorted(finding.get("step") for finding in findings),
            ["excel-api-smoke", "surface-contract"],
            f'两条同名目标的违规没能各自归到自己的 step：{findings}',
        )


class ProcessLifecycleHooksTests(unittest.TestCase):
    """#361：门被打断时，正在跑的步骤子进程连同它生的 node / chrome 也要一起走。

    Job Object 在受限环境里挂不上（GetLastError=5），那时只剩这条登记+杀树的路。
    """

    def test_exit_hooks_are_installed_on_import(self):
        self.assertTrue(EXIT_HOOKS_INSTALLED, "进模块就要把 atexit / 信号钩子装好")

    def test_terminate_active_step_processes_kills_whole_tree(self):
        with tempfile.TemporaryDirectory(prefix="firefly-lifecycle-hook-") as temporary:
            child = Path(temporary) / "child.py"
            child.write_text("import time\nwhile True:\n    time.sleep(0.2)\n", encoding="utf-8")
            parent = Path(temporary) / "parent.py"
            parent.write_text(
                "import subprocess, sys, time\n"
                "proc = subprocess.Popen([sys.executable, sys.argv[1]])\n"
                "print(proc.pid, flush=True)\n"
                "while True:\n    time.sleep(0.2)\n",
                encoding="utf-8",
            )
            tree_root = subprocess.Popen(
                [sys.executable, str(parent), str(child)],
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            _ACTIVE_STEP_PROCESSES.add(tree_root)
            try:
                grandchild_pid = int((tree_root.stdout.readline() or "").strip())
                self.assertGreater(grandchild_pid, 0)
                self.assertTrue(process_alive(grandchild_pid), "孙进程应该还在跑")

                terminate_active_step_processes()

                tree_root.wait(timeout=15)
                deadline = time.monotonic() + 15
                while process_alive(grandchild_pid) and time.monotonic() < deadline:
                    time.sleep(0.2)
                self.assertFalse(
                    process_alive(grandchild_pid),
                    f"门退出时没把孙进程（pid {grandchild_pid}）带走——就是 2026-11-14 那 26 个残留的成因",
                )
            finally:
                _ACTIVE_STEP_PROCESSES.discard(tree_root)
                if tree_root.poll() is None:
                    kill_process_tree(tree_root)


class ContinueOnFailureExitCodeTests(unittest.TestCase):
    """#370：门不再中途 break 后，多个红共存，退出码按「最严重」给。

    严重度：超时（124）> 前置条件不成立（2）> 步骤红（1）。否则后面的绿步会把
    前面的红盖掉，或一个普通失败遮掉超时这个最该优先看的事实。
    """

    def test_merge_never_downgrades(self):
        self.assertEqual(merge_gate_exit_code(0, 1), 1)
        self.assertEqual(merge_gate_exit_code(1, 0), 1)
        self.assertEqual(merge_gate_exit_code(2, 1), 2)
        self.assertEqual(merge_gate_exit_code(1, 2), 2)
        self.assertEqual(merge_gate_exit_code(2, 124), 124)
        self.assertEqual(merge_gate_exit_code(124, 2), 124)

    def test_unknown_codes_count_as_a_plain_failure(self):
        self.assertEqual(merge_gate_exit_code(0, 3), 3)
        self.assertEqual(merge_gate_exit_code(124, 3), 124)

    def test_step_exit_code_maps_status_to_the_right_severity(self):
        self.assertEqual(step_exit_code({"status": "passed"}), 0)
        self.assertEqual(step_exit_code({"status": "failed"}), 1)
        self.assertEqual(step_exit_code({"status": "timed-out"}), 124)
        self.assertEqual(step_exit_code({"status": "precondition-failed"}), 2)


if __name__ == "__main__":
    unittest.main()
