"""Browser process settings and static launch guard; never starts a browser."""
import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.scan_guard_cache import guard_cache_path, guard_cache_version, load_guard_cache, save_guard_cache
from tools import browser_process

ROOT = Path(__file__).resolve().parents[1]
SPAWN_NAMES = {"Popen", "run", "call", "check_call", "check_output"}
# The helper wraps subprocess; this test contains synthetic examples.
HELPER_FILES = {"tools/browser_process.py", "tests/test_browser_process.py"}
# #745：逐文件结果按「是否按 *_browser.py 脚本算 + 内容」哈希缓存，和依赖图同放 <git-common-dir>/tia。
BROWSER_LAUNCH_CACHE_NAME = "browser-launch-745.json"


def unguarded_launches(source, *, browser_runner=False):
    """Find direct subprocess launches in headless scripts or with browser argv.

    The headless check also catches argv assembled in a separate variable. The
    argument check catches Chrome/Edge launches without a headless flag. This is
    deliberately conservative, not a general Python data-flow analyzer.
    """
    tree = ast.parse(source)
    subprocess_modules = {"subprocess"}
    subprocess_functions = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            subprocess_modules.update(alias.asname or alias.name for alias in node.names if alias.name == "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            subprocess_functions.update(alias.asname or alias.name for alias in node.names if alias.name in SPAWN_NAMES)
    headless_script = any(
        isinstance(node, ast.Constant) and isinstance(node.value, str)
        and node.value.startswith("--headless") for node in ast.walk(tree)
    )
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        direct = (
            isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
            and func.value.id in subprocess_modules and func.attr in SPAWN_NAMES
        ) or (isinstance(func, ast.Name) and func.id in subprocess_functions)
        if not direct:
            continue
        arguments = list(node.args[:1]) + [kw.value for kw in node.keywords if kw.arg in {"args", "executable"}]
        browser_argv = any(
            (isinstance(part, ast.Name) and any(word in part.id.lower() for word in ("browser", "chrome", "msedge", "chromium")))
            or (isinstance(part, ast.Constant) and isinstance(part.value, str)
                and any(word in part.value.lower() for word in ("chrome.exe", "msedge.exe", "chromium.exe")))
            for arg in arguments for part in ast.walk(arg)
        )
        if browser_runner or headless_script or browser_argv:
            found.append(node.lineno)
    return found


def repository_python_files(root):
    output = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"], cwd=root
    )
    return [name for name in output.decode("utf-8").split("\0") if name]


def cached_launches(path, browser_runner, cache, used):
    if cache is None:
        return unguarded_launches(path.read_text(encoding="utf-8"), browser_runner=browser_runner)
    content = path.read_bytes()
    # 同一内容在 *_browser.py 脚本里按更严的规则查，标志必须进键。
    key = hashlib.sha256(b"%d\0" % browser_runner + content).hexdigest()
    used.add(key)
    lines = cache.get(key)
    if lines is None:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            # 让 read_text 自己抛：报错文本由同一条路径产生，和不缓存时逐字一致。
            path.read_text(encoding="utf-8")
            raise
        # 与 read_text 的通用换行一致，行号相同。
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = cache[key] = unguarded_launches(text, browser_runner=browser_runner)
    return lines


def browser_launch_cache_entries_valid(entries):
    return all(
        isinstance(key, str) and len(key) == 64 and isinstance(lines, list)
        and all(type(line) is int for line in lines)
        for key, lines in entries.items()
    )


def repository_launch_violations(root=ROOT):
    """Unguarded launches in tracked and untracked .py files; same result with or without the #745 cache."""
    path = guard_cache_path(root, BROWSER_LAUNCH_CACHE_NAME)
    cache = used = None
    if path is not None:
        version = guard_cache_version(Path(__file__))
        stored = load_guard_cache(path, version, browser_launch_cache_entries_valid)
        cache, used = dict(stored), set()
    violations = []
    for name in repository_python_files(root):
        if name in HELPER_FILES:
            continue
        file = root / name
        browser_runner = file.name.endswith("_browser.py") and not file.name.startswith("test_")
        violations.extend(f"{name}:{line}" for line in cached_launches(file, browser_runner, cache, used))
    if cache is not None:
        # 只留本次扫到的文件，缓存大小跟着仓库走，不随提交累积。
        kept = {key: cache[key] for key in used}
        if kept != stored:
            save_guard_cache(path, version, kept)
    return violations


class BrowserProcessTests(unittest.TestCase):
    def test_windows_flags_and_startupinfo_without_launch(self):
        startup = SimpleNamespace(dwFlags=0x20, wShowWindow=None)
        with mock.patch.object(browser_process.os, "name", "nt"), \
             mock.patch.object(browser_process.subprocess, "STARTUPINFO", return_value=startup, create=True), \
             mock.patch.object(browser_process.subprocess, "STARTF_USESHOWWINDOW", 1, create=True), \
             mock.patch.object(browser_process.subprocess, "SW_HIDE", 0, create=True), \
             mock.patch.object(browser_process.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             mock.patch.object(browser_process.subprocess, "Popen") as popen, \
             mock.patch.object(browser_process.subprocess, "run") as run:
            browser_process.browser_popen(["browser"], cwd="fixture")
            popen.assert_called_once_with(["browser"], cwd="fixture", creationflags=0x08000000, startupinfo=startup)
            self.assertEqual(startup.dwFlags, 0x21)
            self.assertEqual(startup.wShowWindow, 0)
            browser_process.browser_run(["browser"], timeout=1)
            run.assert_called_once_with(["browser"], timeout=1, creationflags=0x08000000, startupinfo=startup)

    @unittest.skipUnless(os.name == "nt", "Windows subprocess constants are unavailable")
    def test_real_windows_startupinfo_without_launch(self):
        kwargs = browser_process.hidden_browser_kwargs()
        self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertIsInstance(kwargs["startupinfo"], subprocess.STARTUPINFO)
        self.assertTrue(kwargs["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(kwargs["startupinfo"].wShowWindow, subprocess.SW_HIDE)

    def test_non_windows_preserves_kwargs_without_launch(self):
        with mock.patch.object(browser_process.os, "name", "posix"), \
             mock.patch.object(browser_process.subprocess, "Popen") as popen, \
             mock.patch.object(browser_process.subprocess, "run") as run:
            browser_process.browser_popen(["browser"], cwd="fixture")
            browser_process.browser_run(["browser"], timeout=1)
            popen.assert_called_once_with(["browser"], cwd="fixture")
            run.assert_called_once_with(["browser"], timeout=1)

    def test_guard_detects_direct_launch_variants(self):
        samples = (
            'import subprocess\nsubprocess.Popen([str(browser), "--headless=new"])',
            'import subprocess as sp\ncmd = [str(executable), "--headless=new"]\nsp.run(cmd)',
            'from subprocess import Popen as spawn\nspawn(["msedge.exe"])',
            'import subprocess\nsubprocess.run([browser_path])',
        )
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertTrue(unguarded_launches(sample))
        self.assertTrue(unguarded_launches('import subprocess\nsubprocess.run(command)', browser_runner=True))
        self.assertFalse(unguarded_launches('browser_popen([browser, "--headless=new"])'))

    def test_repository_browser_launches_use_helper(self):
        violations = repository_launch_violations()
        self.assertFalse(violations, "direct browser subprocess launches: " + ", ".join(violations))


class BrowserLaunchCacheTests(unittest.TestCase):
    """#745: the per-file cache may only save time, never change or hide a launch."""

    LAUNCH = 'import subprocess\nsubprocess.run(command)\n'
    SOURCES = {
        "tools/direct.py": 'import subprocess\r\n\r\nsubprocess.Popen(["msedge.exe"])\r\n',
        "tools/plain.py": LAUNCH,
        "tests/demo_browser.py": LAUNCH,
        "tools/browser_process.py": 'import subprocess\nsubprocess.Popen(["chrome.exe"])\n',
    }

    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name) / "repo"
        for rel, content in self.SOURCES.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_bytes(content.encode("utf-8"))
        self.cache_path = Path(storage.name) / "common" / "tia" / BROWSER_LAUNCH_CACHE_NAME
        module = sys.modules[__name__]
        self.cache_on = True
        for name, replacement in (
            ("guard_cache_path", lambda root, name: self.cache_path if self.cache_on else None),
            ("repository_python_files", lambda root: sorted(self.SOURCES)),
        ):
            patch = mock.patch.object(module, name, replacement)
            patch.start()
            self.addCleanup(patch.stop)
        self.parsed = []
        original = unguarded_launches

        def counted(source, *, browser_runner=False):
            self.parsed.append((source, browser_runner))
            return original(source, browser_runner=browser_runner)

        patch = mock.patch.object(module, "unguarded_launches", counted)
        patch.start()
        self.addCleanup(patch.stop)

    def uncached(self):
        self.cache_on = False
        try:
            return repository_launch_violations(self.root)
        finally:
            self.cache_on = True

    def test_cached_scan_matches_uncached_and_skips_unchanged_files(self):
        expected = ["tests/demo_browser.py:2", "tools/direct.py:3"]
        self.assertEqual(self.uncached(), expected)
        self.parsed.clear()
        self.assertEqual(repository_launch_violations(self.root), expected)
        # 同一内容按 *_browser.py 规则和普通规则各解析一次，CRLF 文件与 read_text 同行号。
        self.assertEqual(len(self.parsed), 3)
        self.parsed.clear()
        self.assertEqual(repository_launch_violations(self.root), expected)
        self.assertEqual(self.parsed, [])
        (self.root / "tools/plain.py").write_text('import subprocess\nsubprocess.run([browser])\n', encoding="utf-8")
        self.assertEqual(repository_launch_violations(self.root), [*expected, "tools/plain.py:2"])
        self.assertEqual([runner for _, runner in self.parsed], [False])
        self.parsed.clear()
        self.assertEqual(repository_launch_violations(self.root), self.uncached())

    def test_damaged_or_foreign_cache_is_rescanned_not_trusted(self):
        repository_launch_violations(self.root)
        header, body = self.cache_path.read_bytes().split(b"\n", 1)
        meta = json.loads(header)
        # 把有命中的条目改成「干净」：信了它守卫就会误报为绿。
        clean = json.dumps({key: [] for key in json.loads(body)}).encode("utf-8")
        signed = dict(meta, sha256=hashlib.sha256(clean).hexdigest())
        damaged = {
            "checksum": header + b"\n" + clean,
            "other_version": json.dumps(dict(signed, version="0" * 64)).encode("utf-8") + b"\n" + clean,
            "other_schema": json.dumps(dict(signed, schema=0)).encode("utf-8") + b"\n" + clean,
            "bad_shape": json.dumps(dict(meta, sha256=hashlib.sha256(b'{"k":["1"]}').hexdigest())).encode("utf-8")
                         + b'\n{"k":["1"]}',
            "truncated": header + b"\n" + body[: len(body) // 2],
            "not_json": b"\xff\xfe",
        }
        for label, data in damaged.items():
            with self.subTest(label):
                self.cache_path.write_bytes(data)
                self.parsed.clear()
                self.assertEqual(repository_launch_violations(self.root), ["tests/demo_browser.py:2", "tools/direct.py:3"])
                self.assertEqual(len(self.parsed), 3)
        self.cache_path.write_bytes(json.dumps(signed).encode("utf-8") + b"\n" + clean)
        self.parsed.clear()
        self.assertEqual(repository_launch_violations(self.root), [])
        self.assertEqual(self.parsed, [], "only a cache signed for this guard version is trusted")


if __name__ == "__main__":
    unittest.main()
