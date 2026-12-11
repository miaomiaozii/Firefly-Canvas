"""#694 裁定 2：全局设置页截图冒烟旅程的证据校验。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from tests.browser_manifest_journeys import MANIFEST_CASES
from tools.global_settings_smoke_evidence import VIEWPORTS, validate_global_settings_smoke_artifacts


class GlobalSettingsSmokeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="firefly-gs-smoke-evidence-")
        self.root = Path(self.temp.name)
        shots = []
        for width, height in VIEWPORTS:
            name = f"screenshots/global-settings-{width}x{height}.png"
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            image = Image.new("RGB", (width, height), (250, 250, 250))
            ImageDraw.Draw(image).rectangle((10, 10, 120, 40), fill=(20, 20, 20))
            image.save(path, format="PNG")
            shots.append(name)
        (self.root / "console-errors.json").write_text("[]\n", encoding="utf-8")
        self.manifest = {
            "schema_version": 1,
            "journey": "global-settings-smoke",
            "status": "passed",
            "first_failure": None,
            "attempt": {
                "page": "/static/global-settings.html",
                "page_status": "success",
                "viewports": [list(viewport) for viewport in VIEWPORTS],
                "screenshots": shots,
                "console_errors": "console-errors.json",
            },
        }
        self.write_manifest()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self):
        (self.root / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_accepts_one_rendered_screenshot_per_viewport(self):
        receipt = validate_global_settings_smoke_artifacts(self.root)
        self.assertEqual(receipt["status"], "validated")
        self.assertEqual(len(receipt["screenshots"]), len(VIEWPORTS))

    def test_rejects_blank_screenshot(self):
        width, height = VIEWPORTS[0]
        Image.new("RGB", (width, height), (255, 255, 255)).save(self.root / self.manifest["attempt"]["screenshots"][0])
        with self.assertRaisesRegex(ValueError, "blank"):
            validate_global_settings_smoke_artifacts(self.root)

    def test_rejects_console_errors(self):
        (self.root / "console-errors.json").write_text('[{"method": "Runtime.exceptionThrown"}]', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "console"):
            validate_global_settings_smoke_artifacts(self.root)

    def test_rejects_page_that_never_finished_loading(self):
        self.manifest["attempt"]["page_status"] = "error"
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "ready"):
            validate_global_settings_smoke_artifacts(self.root)

    def test_rejects_missing_viewport_screenshot(self):
        self.manifest["attempt"]["screenshots"] = self.manifest["attempt"]["screenshots"][:1]
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "viewport"):
            validate_global_settings_smoke_artifacts(self.root)

    def test_runner_lane_owns_one_server_and_one_browser(self):
        module_name, entry, validator, ports = MANIFEST_CASES["global-settings-smoke"]
        self.assertEqual((module_name, entry, ports), ("global_settings_smoke_browser", "global_settings_smoke_main", (1, 1)))
        self.assertIs(validator, validate_global_settings_smoke_artifacts)


if __name__ == "__main__":
    unittest.main()
