"""Origin comparison for provider credentials, independent of HTTP route policy."""
from urllib.parse import urlsplit

import httpx


def provider_origin(value: str) -> tuple[str, str, int] | None:
    # Compare the same ASCII host the HTTP client will dial. A DNS trailing dot
    # is deliberately not stripped: DNS equivalence does not imply web origin equivalence.
    if not value or any(ch.isspace() or ord(ch) < 32 or ch in '\\?#' for ch in value):
        return None
    try:
        parts = urlsplit(value)
        if not parts.netloc or '@' in parts.netloc or '%' in parts.netloc or parts.netloc.endswith(':'):
            return None
        url = httpx.URL(value)
        if url.scheme not in ('http', 'https') or not url.raw_host:
            return None
        port = parts.port
        if port == 0:
            return None
        return url.scheme, url.raw_host.decode('ascii').lower(), port if port is not None else (443 if url.scheme == 'https' else 80)
    except (ValueError, httpx.InvalidURL):
        return None
