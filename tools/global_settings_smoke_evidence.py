"""Validate the global-settings screenshot smoke evidence (#694 ruling 2).

Contract: tests/global_settings_smoke_browser.py opens the shipped
``/static/global-settings.html`` against an isolated runtime, waits until the
page reports its settings as loaded, and captures one screenshot per viewport.
This is the low-risk screenshot lane: it proves the page still renders, not how
any control behaves.
"""

from __future__ import annotations

from pathlib import Path

try:
    from tools.evidence_common import artifact_path as _artifact, read_json as _read_json, validate_png as _validate_png
except ModuleNotFoundError:  # Direct `python tools/...py` execution.
    from evidence_common import artifact_path as _artifact, read_json as _read_json, validate_png as _validate_png


JOURNEY = "global-settings-smoke"
PAGE = "/static/global-settings.html"
# The phone width catches layout that only breaks once the settings nav collapses.
VIEWPORTS = ((1440, 900), (390, 844))


def validate_global_settings_smoke_artifacts(artifact_root: Path) -> dict:
    root = artifact_root.resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("global settings smoke manifest.json is missing")
    manifest = _read_json(manifest_path, "manifest.json")
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or manifest.get("journey") != JOURNEY:
        raise ValueError(f"manifest must be a schema 1 {JOURNEY} journey")
    if manifest.get("status") != "passed" or manifest.get("first_failure") is not None:
        raise ValueError(f"global settings smoke did not pass: {manifest.get('first_failure')!r}")
    attempt = manifest.get("attempt")
    if not isinstance(attempt, dict):
        raise ValueError("manifest attempt must be an object")
    if attempt.get("page") != PAGE:
        raise ValueError(f"global settings smoke must open {PAGE}")
    if attempt.get("page_status") != "success":
        raise ValueError("global settings page never reported its settings as ready")
    viewports = [tuple(item) for item in attempt.get("viewports") or [] if isinstance(item, list)]
    screenshots = attempt.get("screenshots")
    if viewports != list(VIEWPORTS) or not isinstance(screenshots, list) or len(screenshots) != len(VIEWPORTS):
        raise ValueError(f"global settings smoke needs one screenshot per viewport {list(VIEWPORTS)}")
    evidence = [
        _validate_png(_artifact(root, relative, "global settings screenshot"), viewport)
        for relative, viewport in zip(screenshots, VIEWPORTS)
    ]
    console_errors = _read_json(
        _artifact(root, attempt.get("console_errors"), "global settings console errors"), "console errors",
    )
    if console_errors != []:
        raise ValueError("global settings console must stay clean")
    return {
        "status": "validated",
        "root": str(root),
        "manifest": str(manifest_path),
        "screenshots": evidence,
        "first_failure": None,
    }
