"""#488: freeze startup source identity before importing backend dependencies."""
from pathlib import Path
from threading import Lock
from uuid import uuid4

from app.backend_source import _hash_source_signature, source_digest, source_signature

_REPO_ROOT = Path(__file__).resolve().parents[1]

# The refresh tool uses the pure digest module, so failed checks still allow cleanup.
# main imports this snapshot before backend dependencies, never first from a request.
PROCESS_BACKEND_ID = source_digest(_REPO_ROOT)
_PROCESS_INSTANCE = uuid4().hex
_LIVE_SOURCE_LOCK = Lock()
_live_source_cache: tuple[tuple[tuple[str, int, int], ...], str] | None = None


def _live_backend_source() -> str:
    global _live_source_cache
    with _LIVE_SOURCE_LOCK:
        signature = source_signature(_REPO_ROOT)
        if _live_source_cache is not None and signature == _live_source_cache[0]:
            return _live_source_cache[1]
        _live_source_cache = None
        current = _hash_source_signature(_REPO_ROOT, signature)
        # A deployment in progress must not poison the cache with mixed source bytes.
        if source_signature(_REPO_ROOT) != signature:
            raise OSError("backend source changed during read")
        _live_source_cache = (signature, current)
        return current


def backend_version_info() -> dict:
    try:
        current = _live_backend_source()
    except OSError:
        # Public diagnostics must not disclose private paths or claim a match.
        current = None
    return {
        "schema": 1,
        "loaded": PROCESS_BACKEND_ID,
        "instance": _PROCESS_INSTANCE,
        "source": current,
        "source_status": "unreadable" if current is None else "readable",
        "restart_required": current != PROCESS_BACKEND_ID if current is not None else None,
    }
