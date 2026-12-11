"""#745: per-file result cache for whole-repository scan guards (#471 duplicate names, terminology).

The cache sits next to the TIA graph in <git-common-dir>/tia and never in the worktree. Anything
damaged, truncated, from another schema/version or of the wrong shape is treated as no cache, so the
guard re-scans everything; a cache problem can cost time but never turn a red guard green.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

GUARD_CACHE_SCHEMA = 1
# 设为 off 时两个守卫都不读不写缓存，用来对照和回退。
GUARD_CACHE_SWITCH = "FIREFLY_GUARD_CACHE"


def guard_cache_path(root: Path, name: str) -> Path | None:
    if os.environ.get(GUARD_CACHE_SWITCH) == "off":
        return None
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"], cwd=root, capture_output=True, check=True, timeout=30,
        ).stdout.decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return (root / common).resolve() / "tia" / name


def guard_cache_version(*guard_files: Path) -> str:
    # 解释器、守卫规则或本文件任一变化都整体作废：ast.dump 随 Python 版本变，规则写在守卫文件里。
    digest = hashlib.sha256(sys.version.encode("utf-8"))
    for path in (Path(__file__), *guard_files):
        digest.update(b"\0" + Path(path).read_bytes())
    return digest.hexdigest()


def load_guard_cache(path: Path, version: str, valid: Callable[[object], bool]) -> dict:
    try:
        header, _, body = path.read_bytes().partition(b"\n")
        meta = json.loads(header)
        expected = {"schema": GUARD_CACHE_SCHEMA, "version": version, "sha256": hashlib.sha256(body).hexdigest()}
        if meta != expected:
            return {}
        entries = json.loads(body)
    except (OSError, ValueError):
        return {}
    return entries if isinstance(entries, dict) and valid(entries) else {}


def save_guard_cache(path: Path, version: str, entries: dict) -> None:
    body = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    meta = {"schema": GUARD_CACHE_SCHEMA, "version": version, "sha256": hashlib.sha256(body).hexdigest()}
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(json.dumps(meta, sort_keys=True).encode("utf-8") + b"\n" + body)
        os.replace(temporary, path)
    except OSError:
        # 缓存只省时间：并发替换、只读目录时放弃这次写入，下次照常扫描，结论不受影响。
        temporary.unlink(missing_ok=True)
