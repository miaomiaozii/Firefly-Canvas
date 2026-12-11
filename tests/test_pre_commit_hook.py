"""#370：提交前 hook 的安装与拦截行为。

这些测试不碰真仓库的配置：全部在临时 git 仓库里跑，用假的
`tools/quality_gate.py`（立刻 exit 1 / exit 0）代替真门，验的是
「hook 装上了、git 真的会调它、红了的门真的能把提交挡下来」。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from tools.install_git_hooks import (
    HOOKS_DIR,
    check,
    configured_hooks_path,
    install,
    uninstall,
)

ROOT = Path(__file__).resolve().parents[1]
HOOK_SOURCE = ROOT / "tools" / "hooks" / "pre-commit"
INSTALLER = ROOT / "tools" / "install_git_hooks.py"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        # 本机默认编码是 GBK，hook 里的中文会让 text=True 直接炸；git/hook 输出都是 UTF-8。
        encoding="utf-8",
        errors="replace",
        env={
            **{k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
            "GIT_CONFIG_NOSYSTEM": "1",
            # 别把真仓库的 PATH 注入带进来（会把真 hook 挂到临时克隆上）。
            "GIT_CONFIG_GLOBAL": str(repo / "global.gitconfig"),
            "HOME": str(repo),
            "XDG_CONFIG_HOME": str(repo),
        },
    )


def shell_run(shell: str, script: Path, cwd: Path, extra_env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [shell, str(script)],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **extra_env},
    )


class PreCommitHookFileTests(unittest.TestCase):
    def test_hook_file_lives_in_the_repo_and_runs_the_fast_mode(self):
        self.assertTrue(HOOK_SOURCE.is_file(), f"缺少 {HOOK_SOURCE}")
        text = HOOK_SOURCE.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh"), "hook 必须有 sh shebang（Git for Windows 用自带的 sh 跑）")
        self.assertIn("quality_gate.py fast", text)
        # 必须留一条明确的一次性绕过口子，否则紧急提交只能改代码绕。
        self.assertIn("FIREFLY_SKIP_PRECOMMIT", text)

    def test_installer_is_wired_and_documented(self):
        self.assertTrue(INSTALLER.is_file())
        text = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("core.hooksPath", text)
        # 一键安装：不能要求开发者手工 git config（票面约束）。
        self.assertNotIn("请手工", text)


class HookInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="firefly-hook-test-")
        self.repo = Path(self.temp_dir.name) / "clone"
        self.repo.mkdir()
        result = git(self.repo, "init", "-q")
        self.assertEqual(result.returncode, 0, result.stderr)
        for key, value in (("user.name", "hook test"), ("user.email", "hook@test.invalid")):
            git(self.repo, "config", key, value)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _wire_repo_like_the_real_one(self, gate_exit_code: int) -> None:
        (self.repo / HOOKS_DIR).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOOK_SOURCE, self.repo / HOOKS_DIR / "pre-commit")
        (self.repo / "tools").mkdir(exist_ok=True)
        # 假门：立刻按指定码退出，并留一行可断言的标记。
        (self.repo / "tools" / "quality_gate.py").write_text(
            "import sys\n"
            # 把收到的参数记下来：hook 必须用位置参数 `fast`（门没有 --mode）。
            "open('gate_args.txt', 'w', encoding='utf-8').write(' '.join(sys.argv[1:]))\n"
            "print('fake quality gate ran', file=sys.stderr)\n"
            f"sys.exit({gate_exit_code})\n",
            encoding="utf-8",
        )

    def test_install_points_hooks_path_at_the_repo_hooks(self):
        # 真克隆里 tools/hooks 跟着代码走，所以这里先把它摆好（不带假门）。
        (self.repo / HOOKS_DIR).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOOK_SOURCE, self.repo / HOOKS_DIR / "pre-commit")
        self.assertEqual(configured_hooks_path(self.repo), None, "新克隆不该已有 hooksPath")
        self.assertEqual(check(self.repo), 1, "没装的时候 --check 必须红")
        self.assertEqual(install(self.repo), 0)
        self.assertEqual(configured_hooks_path(self.repo), HOOKS_DIR)
        self.assertEqual(check(self.repo), 0, "装完 --check 必须绿")
        # 幂等：重复安装不报错、不叠加配置。
        self.assertEqual(install(self.repo), 0)
        listed = git(self.repo, "config", "--get-all", "core.hooksPath")
        self.assertEqual(listed.stdout.split(), [HOOKS_DIR])

    def test_installer_refuses_a_repo_without_the_hook_files(self):
        self.assertEqual(install(self.repo), 2, "缺 tools/hooks/pre-commit 时不能只改配置")
        self.assertEqual(configured_hooks_path(self.repo), None)

    def test_uninstall_restores_git_default(self):
        install(self.repo)
        self.assertEqual(uninstall(self.repo), 0)
        self.assertEqual(configured_hooks_path(self.repo), None)

    def test_commit_is_blocked_when_the_gate_fails(self):
        # 票面验收：按文档安装 hook 后，一个会让 fast 档变红的改动提交不下去。
        self._wire_repo_like_the_real_one(gate_exit_code=1)
        self.assertEqual(install(self.repo), 0)
        (self.repo / "note.txt").write_text("would turn fast red\n", encoding="utf-8")
        self.assertEqual(git(self.repo, "add", "note.txt").returncode, 0)
        result = git(self.repo, "commit", "-m", "should be blocked")
        self.assertNotEqual(result.returncode, 0, "门红时必须挡住提交")
        self.assertIn("fake quality gate ran", result.stderr + result.stdout)
        self.assertEqual(
            (self.repo / "gate_args.txt").read_text(encoding="utf-8"),
            "fast",
            "hook 调门的参数必须是位置参数 fast",
        )
        log = git(self.repo, "log", "--oneline")
        self.assertNotEqual(log.returncode, 0, "仓库里不该多出这条提交")

    def test_commit_goes_through_when_the_gate_passes(self):
        self._wire_repo_like_the_real_one(gate_exit_code=0)
        self.assertEqual(install(self.repo), 0)
        (self.repo / "note.txt").write_text("fine\n", encoding="utf-8")
        self.assertEqual(git(self.repo, "add", "note.txt").returncode, 0)
        result = git(self.repo, "commit", "-m", "gate green")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fake quality gate ran", result.stderr + result.stdout)

    @pytest.mark.allow_child('sh', reason='Run the copied hook in a temporary repository to verify the local skip branch')
    @pytest.mark.allow_child('bash', reason='Fallback shell for the copied hook in a temporary repository when sh is unavailable')
    def test_skip_escape_hatch_skips_the_gate_for_one_commit(self):
        # 绕过口子只在显式设了变量的那一次生效（不是永久关 hook）。
        self._wire_repo_like_the_real_one(gate_exit_code=1)
        self.assertEqual(install(self.repo), 0)
        (self.repo / "note.txt").write_text("urgent\n", encoding="utf-8")
        self.assertEqual(git(self.repo, "add", "note.txt").returncode, 0)
        blocked = git(self.repo, "commit", "-m", "no escape")
        self.assertNotEqual(blocked.returncode, 0, "不设变量时照常挡")
        shell = shutil.which("sh") or shutil.which("bash")
        if shell is None:
            self.skipTest("本机没有 sh/bash，没法直接调 hook 验绕过口子")
        run = shell_run(shell, self.repo / HOOKS_DIR / "pre-commit", self.repo, {"FIREFLY_SKIP_PRECOMMIT": "1"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("已跳过质量门", run.stderr)
        self.assertNotIn("fake quality gate ran", run.stderr)


class SelectedL0HookTests(unittest.TestCase):
    """#694：hook 先跑按改动选测的 L0，选测器缺席或退出码 3 时退回 fast 档。

    缺席的情形由 HookInstallTests 覆盖：那里的临时仓库没有 tools/tia，门照样要拦、要放。
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="firefly-hook-l0-")
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "clone"
        self.repo.mkdir()
        self.assertEqual(git(self.repo, "init", "-q").returncode, 0)
        for key, value in (("user.name", "hook test"), ("user.email", "hook@test.invalid")):
            git(self.repo, "config", key, value)

    def wire(self, selector_exit: int, gate_exit: int) -> None:
        (self.repo / HOOKS_DIR).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOOK_SOURCE, self.repo / HOOKS_DIR / "pre-commit")
        (self.repo / "tools" / "tia").mkdir(parents=True)
        (self.repo / "tools" / "tia" / "run_selected.py").write_text(
            "import sys\n"
            "open('selector_args.txt', 'w', encoding='utf-8').write(' '.join(sys.argv[1:]))\n"
            "print('fake selector ran', file=sys.stderr)\n"
            f"sys.exit({selector_exit})\n",
            encoding="utf-8",
        )
        (self.repo / "tools" / "quality_gate.py").write_text(
            "import sys\n"
            "print('fake quality gate ran', file=sys.stderr)\n"
            f"sys.exit({gate_exit})\n",
            encoding="utf-8",
        )
        self.assertEqual(install(self.repo), 0)
        (self.repo / "note.txt").write_text("change\n", encoding="utf-8")
        self.assertEqual(git(self.repo, "add", "note.txt").returncode, 0)

    def selector_head(self) -> str:
        args = (self.repo / "selector_args.txt").read_text(encoding="utf-8")
        match = re.fullmatch(r"--layer L0 --head ([0-9a-f]{40})", args)
        self.assertIsNotNone(match, f"hook 调选测器的参数不对：{args!r}")
        return match.group(1)

    def test_passing_l0_commits_without_the_fast_gate(self):
        self.wire(selector_exit=0, gate_exit=1)
        result = git(self.repo, "commit", "-m", "l0 green")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fake selector ran", result.stderr)
        self.assertNotIn("fake quality gate ran", result.stderr)

    def test_failing_l0_blocks_the_commit_without_the_fast_gate(self):
        self.wire(selector_exit=1, gate_exit=0)
        result = git(self.repo, "commit", "-m", "l0 red")
        self.assertNotEqual(result.returncode, 0, "L0 红时必须挡住提交")
        self.assertNotIn("fake quality gate ran", result.stderr)
        self.assertNotEqual(git(self.repo, "log", "--oneline").returncode, 0, "仓库里不该多出这条提交")

    def test_exit_3_falls_back_to_the_fast_gate(self):
        for gate_exit, committed in ((1, False), (0, True)):
            with self.subTest(gate_exit=gate_exit):
                if (self.repo / "tools").exists():
                    shutil.rmtree(self.repo / "tools")
                self.wire(selector_exit=3, gate_exit=gate_exit)
                result = git(self.repo, "commit", "-m", f"fallback gate {gate_exit}")
                self.assertIn("fake selector ran", result.stderr)
                self.assertIn("fake quality gate ran", result.stderr)
                self.assertEqual(result.returncode == 0, committed, result.stderr)

    def test_l0_sees_unstaged_work_without_touching_the_index(self):
        self.wire(selector_exit=0, gate_exit=1)
        (self.repo / "unstaged.txt").write_text("not added\n", encoding="utf-8")
        result = git(self.repo, "commit", "-m", "staged only")
        self.assertEqual(result.returncode, 0, result.stderr)
        checked = git(self.repo, "ls-tree", "-r", "--name-only", self.selector_head()).stdout.split()
        self.assertIn("unstaged.txt", checked, "L0 要检查工作树，包括未暂存的改动")
        committed = git(self.repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.split()
        self.assertIn("note.txt", committed)
        self.assertNotIn("unstaged.txt", committed, "写工作树的树不能改动真正的暂存区")
        self.assertIn("?? unstaged.txt", git(self.repo, "status", "--porcelain").stdout)

    def test_clone_switch_returns_to_the_fast_gate(self):
        self.wire(selector_exit=0, gate_exit=1)
        git(self.repo, "config", "firefly.precommitGate", "fast")
        result = git(self.repo, "commit", "-m", "fast only")
        self.assertNotEqual(result.returncode, 0, "回退到 fast 档后，fast 红就要挡住")
        self.assertIn("fake quality gate ran", result.stderr)
        self.assertNotIn("fake selector ran", result.stderr)

    def test_env_switch_returns_to_the_fast_gate_for_one_commit(self):
        self.wire(selector_exit=1, gate_exit=0)
        with mock.patch.dict(os.environ, {"FIREFLY_PRECOMMIT_GATE": "fast"}):
            result = git(self.repo, "commit", "-m", "fast only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("fake selector ran", result.stderr)

    def test_unknown_switch_value_runs_the_fast_gate(self):
        self.wire(selector_exit=0, gate_exit=1)
        with mock.patch.dict(os.environ, {"FIREFLY_PRECOMMIT_GATE": "L0-typo"}):
            result = git(self.repo, "commit", "-m", "typo")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("fake quality gate ran", result.stderr)
        self.assertNotIn("fake selector ran", result.stderr)


if __name__ == "__main__":
    unittest.main()
