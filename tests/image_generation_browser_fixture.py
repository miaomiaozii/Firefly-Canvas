"""Synthetic image provider and loopback helpers retained by the #581 browser runner."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

os.environ.setdefault("FIREFLY_TEST_MODE", "1")

PROVIDER = {
    "id": "native-image",
    "name": "Native Browser Fake Image",
    "enabled": True,
    "protocol": "openai",
    "image_models": ["native-image-model"],
    "chat_models": [],
    "video_models": [],
    "image_model_capabilities": {
        "native-image-model": {
            "arbitrary_size": True,
            "arbitrary_aspect_ratio": True,
            "arbitrary_resolution": True,
            "max_reference_images": 0,
        }
    },
}


def retrieval_fixture_png_581(label: str) -> bytes:
    digest = hashlib.sha256(label.encode("utf-8")).digest()

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + kind + data + checksum.to_bytes(4, "big")

    width = height = 5
    pixel = bytes((digest[0], digest[1], digest[2], 255))
    raw = b"".join(b"\x00" + pixel * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00")
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def retrieval_fixture_api_581(base_url: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        base_url + path,
        data=body,
        method=method,
        headers={"Origin": base_url, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")
        return error.code, json.loads(raw) if raw else {}


def retrieval_fixture_wait_task_581(base_url: str, project_id: str, task_id: str, statuses: set[str], timeout: float = 20) -> dict:
    path = f"/api/project-library/{urllib.parse.quote(project_id)}/image-generation-tasks/{urllib.parse.quote(task_id)}"
    deadline = time.monotonic() + timeout
    latest: dict = {}
    while time.monotonic() < deadline:
        status, latest = retrieval_fixture_api_581(base_url, "GET", path)
        if status == 200 and latest.get("status") in statuses:
            return latest
        time.sleep(0.05)
    raise TimeoutError(f"task did not reach {statuses}: {latest}")
