"""Process-local continuation tokens for revision-bound Agent reads."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

from app.services.agent_errors import agent_error


# Like Agent event cursors, these are intentionally invalid across restarts.
_KEY = secrets.token_bytes(32)
_SIGNATURE_SIZE = hashlib.sha256().digest_size


def _cursor_json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _cursor_digest(value: object) -> str:
    return hashlib.sha256(_cursor_json_bytes(value)).hexdigest()


def _base64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def encode_read_cursor(*, scope: str, binding: dict, revision: int | str, offset: int) -> str:
    """Encode a positive next-page offset for a JSON-serializable request binding."""
    # Keep project IDs and query text out of tokens, and token length independent of filter length.
    body = _cursor_json_bytes([_cursor_digest([scope, binding]), _cursor_digest(revision), offset])
    return _base64(body + hmac.digest(_KEY, body, "sha256"))


def read_cursor_offset(cursor: object, *, scope: str, binding: dict, revision: int | str, restart_hint: str) -> int:
    """Return the offset, or raise INVALID_ARGUMENT / CURSOR_STALE (409)."""
    try:
        if not isinstance(cursor, str) or not 0 < len(cursor) <= 512:
            raise ValueError
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        if len(raw) <= _SIGNATURE_SIZE or _base64(raw) != cursor:
            raise ValueError
        body, signature = raw[:-_SIGNATURE_SIZE], raw[-_SIGNATURE_SIZE:]
        if not hmac.compare_digest(signature, hmac.digest(_KEY, body, "sha256")):
            raise ValueError
        request_hash, revision_hash, offset = json.loads(body)
        if request_hash != _cursor_digest([scope, binding]) or type(offset) is not int or offset < 1:
            raise ValueError
    except (ValueError, TypeError):
        raise agent_error(
            400, "INVALID_ARGUMENT", "The cursor is invalid or does not match this request.", restart_hint,
        ) from None
    if revision_hash != _cursor_digest(revision):
        raise agent_error(
            409, "CURSOR_STALE", "The data changed since the previous page.", restart_hint,
        )
    return offset
