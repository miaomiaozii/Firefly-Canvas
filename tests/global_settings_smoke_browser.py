"""Global settings screenshot smoke (#694 ruling 2).

Low-risk changes (pure style or copy) skip the backend suites and rely on a
screenshot smoke of every affected page. This journey is the cheapest proof that
``/static/global-settings.html`` still renders: it loads the shipped page against
an isolated runtime, waits for the page's own "settings ready" status and takes
one screenshot per viewport. Behaviour stays covered by the existing contract tests.

Evidence: ``manifest.json`` (journey ``global-settings-smoke``),
``screenshots/*.png`` and ``console-errors.json`` under ``--artifacts-dir``,
validated by ``tools.global_settings_smoke_evidence``.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import tempfile
import traceback
from unittest.mock import AsyncMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectStore
from tests import conversation_browser as harness
from tests.native_browser import AsgiBrowserServer, NativeBrowser, find_browser
from tools.global_settings_smoke_evidence import JOURNEY, PAGE, VIEWPORTS

READY = "document.getElementById('pageStatus')?.dataset.kind"


def _global_settings_smoke_write(path: pathlib.Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def global_settings_smoke_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts-dir", type=pathlib.Path, required=True)
    args = parser.parse_args(argv)
    artifacts = args.artifacts_dir
    screenshots = artifacts / "screenshots"
    screenshots.mkdir(parents=True, exist_ok=True)

    failure = None
    page_status = None
    shots: list[str] = []
    console_errors: list = []
    browser = None
    try:
        with tempfile.TemporaryDirectory(prefix="firefly-gs-smoke-") as runtime:
            store = ProjectStore(pathlib.Path(runtime) / "projects", snapshot_delay=0)
            try:
                app = harness.load_production_app(pathlib.Path(runtime) / "runtime-root", store)
                production = app.state.issue13_module
                # The page asks for CLI status on load; the real probes spawn the user's
                # installed CLIs, which a render smoke has no business touching.
                with (
                    patch.object(production, "codex_status_core", AsyncMock(return_value={"installed": False})),
                    patch.object(production, "gemini_cli_status_core", AsyncMock(return_value={})),
                    AsgiBrowserServer(app) as server,
                ):
                    browser = NativeBrowser.launch(find_browser("chrome"))
                    browser.set_environment(VIEWPORTS[0])
                    browser.navigate(f"{server.base_url}{PAGE}")
                    browser.wait_for(f"['success', 'error'].includes({READY})", timeout=30)
                    page_status = browser.evaluate(READY)
                    if page_status != "success":
                        text = browser.evaluate("document.getElementById('pageStatus').textContent")
                        raise AssertionError(f"global settings page reported {page_status!r}: {text!r}")
                    browser.wait_for("document.fonts.status === 'loaded'", timeout=10)
                    for width, height in VIEWPORTS:
                        browser.set_environment((width, height))
                        browser.evaluate(
                            "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))",
                            await_promise=True,
                        )
                        name = f"screenshots/global-settings-{width}x{height}.png"
                        browser.capture_screenshot(artifacts / name)
                        shots.append(name)
                    console_errors = list(browser.console_errors)
            finally:
                store.close()
    except Exception as error:  # noqa: BLE001 - the manifest must carry the first failure
        failure = {"message": str(error), "traceback": traceback.format_exc()}
        print(f"FAILED: {error}", file=sys.stderr)
    finally:
        if browser is not None:
            browser.close()
        passed = failure is None and console_errors == [] and len(shots) == len(VIEWPORTS)
        _global_settings_smoke_write(artifacts / "console-errors.json", console_errors)
        manifest = {
            "schema_version": 1,
            "journey": JOURNEY,
            "status": "passed" if passed else "failed",
            "first_failure": failure,
            "attempt": {
                "page": PAGE,
                "page_status": page_status,
                "viewports": [list(viewport) for viewport in VIEWPORTS],
                "screenshots": shots,
                "console_errors": "console-errors.json",
            },
        }
        _global_settings_smoke_write(artifacts / "manifest.json", manifest)
        print(json.dumps({"status": manifest["status"], "first_failure": failure}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(global_settings_smoke_main())
