"""#551 recovery contract through real ASGI routes and a temporary ProjectStore."""
import re
import tempfile
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient
from PIL import Image

import main
from firefly_projects import ProjectStore


def missing_media_recovery_get(project_id: str) -> str:
    source = (Path(main.STATIC_DIR) / "js/smart-canvas.js").read_text(encoding="utf-8")
    # Bind the contract to the actual missing-media recovery branch, not another project fetch.
    branch = source.split("if(flushResult.response?.invalidMutation){", 1)[1].split("if(!flushResult.accepted){", 1)[0]
    urls = re.findall(r"fetch\(`(/api/project-library/\$\{encodeURIComponent\(projectId\)\}[^`]*)`", branch)
    if len(urls) != 1:
        raise AssertionError(f"Expected one project GET in missing-media recovery, got {urls!r}")
    return urls[0].replace("${encodeURIComponent(projectId)}", quote(project_id, safe=""))


class CanvasUndoMediaRoutes551Tests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.store = ProjectStore(Path(private.name) / "projects", snapshot_delay=0.01)
        self.addCleanup(self.store.close)
        original_store = main.FIREFLY_PROJECT_STORE
        self.addCleanup(setattr, main, "FIREFLY_PROJECT_STORE", original_store)
        main.FIREFLY_PROJECT_STORE = self.store
        # A context-managed TestClient would start unrelated background workers.
        self.client = TestClient(main.app, base_url="http://127.0.0.1:55415", headers={"Origin": "http://127.0.0.1:55415"})
        self.addCleanup(self.client.close)
        self.project_id = self.store.create_project("Synthetic #551 recovery")['id']
        self.project = f"/api/project-library/{self.project_id}"
        self.canvas_route = f"{self.project}/canvas"
        self.trash_route = f"{self.project}/trash/media"

    def _accepted(self, response, code=200):
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def _patch(self, revision, *nodes):
        return self.client.patch(self.canvas_route, json={
            "base_revision": revision,
            "mutations": [{"op": "upsert_node", "node": node} for node in nodes],
        })

    def test_archive_recovery_and_ordinary_patch_preserve_independent_content(self):
        stream = BytesIO()
        image = Image.new("RGB", (17, 11), "#f1b23a")
        image.putpixel((1, 3), (4, 5, 6))
        image.save(stream, "PNG")
        original = stream.getvalue()
        media = self.store.import_media(self.project_id, original, "synthetic-551.png", "image/png")
        asset = media["asset_id"]
        original_path = f"{self.project}/media/{asset}"
        independent = {"id": "independent", "type": "prompt", "title": "Independent title", "prompt": "Keep this text", "x": 85, "y": 29}
        pending = {"id": "pending-body", "type": "prompt", "title": "Independent pending edit", "x": 19, "y": 51}
        restored_image = {"id": "restored-image", "type": "smart-image", "images": [{"asset_id": asset, "name": "synthetic-551.png"}]}

        seed = self._accepted(self._patch(0, independent))
        self.assertTrue(seed["saved"])
        self.assertEqual(seed["revision"], seed["saved_revision"])
        before = self._accepted(self.client.get(self.project))["canvas"]
        revision = before["revision"]
        self.assertEqual(revision, seed["revision"])
        self.assertEqual(before["nodes"][0]["prompt"], independent["prompt"])

        archived = self._accepted(self.client.post(f"{original_path}/archive", json={"reason": "node-delete"}))
        self.assertEqual(archived["archived"], asset)
        self.assertEqual(self.client.get(original_path).status_code, 404)
        self.assertEqual(self._accepted(self.client.get(f"{self.project}/media"))["items"], [])
        trash = self._accepted(self.client.get(self.trash_route))["items"]
        self.assertEqual([(row["asset_id"], row["reason"]) for row in trash], [(asset, "node-delete")])
        trash_original = self.client.get(f"{self.trash_route}/{asset}/preview", params={"view": "original"})
        self.assertEqual(trash_original.status_code, 200)
        self.assertEqual(trash_original.headers["X-Canvas-Media-View"], "original")
        self.assertEqual(trash_original.content, original)

        rejected = self._accepted(self._patch(revision, pending, restored_image), 400)
        self.assertEqual(rejected["detail"], f"项目媒体不存在: {asset}")
        self.assertEqual(self.client.get(self.canvas_route).status_code, 405)
        authoritative = self._accepted(self.client.get(self.project))["canvas"]
        self.assertEqual(authoritative["project_id"], self.project_id)
        self.assertEqual(authoritative["revision"], revision)
        self.assertEqual(authoritative["nodes"], before["nodes"], "400 must not apply the valid sibling mutation")

        stale = self._accepted(self.client.post(f"{self.trash_route}/restore", json={"asset_id": asset, "base_revision": revision - 1}), 409)
        self.assertEqual(stale["detail"]["canvas"]["revision"], revision)
        self.assertEqual(self.client.get(original_path).status_code, 404)
        restored = self._accepted(self.client.post(f"{self.trash_route}/restore", json={"asset_id": asset, "base_revision": revision}))
        self.assertEqual(restored["restored"], asset)
        self.assertEqual(restored["canvas"]["revision"], revision + 1)
        self.assertEqual(restored["canvas"]["nodes"], before["nodes"], "Generic restore is not a canvas edit")
        self.assertEqual(self._accepted(self.client.get(self.trash_route))["items"], [])
        live = self.client.get(original_path)
        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.content, original)
        disk_file = Path(self.store.root) / self.project_id / "media" / media["filename"]
        self.assertEqual(disk_file.read_bytes(), original)

        saved = self._accepted(self._patch(restored["canvas"]["revision"], pending, restored_image))
        self.assertEqual(saved["revision"], revision + 2)
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["saved_revision"], saved["revision"])
        canvas = self._accepted(self.client.get(self.project))["canvas"]
        self.assertEqual(canvas["revision"], saved["revision"])
        nodes = {node["id"]: node for node in canvas["nodes"]}
        self.assertEqual(set(nodes), {independent["id"], pending["id"], restored_image["id"]})
        self.assertEqual(nodes[independent["id"]], before["nodes"][0])
        self.assertEqual(nodes[pending["id"]]["title"], pending["title"])
        self.assertEqual(nodes[restored_image["id"]]["images"][0]["asset_id"], asset)
        self.assertEqual(disk_file.read_bytes(), original)
        print(f"Store route receipts: archive 200; reject 400 id={asset}; GET project 200, /canvas 405; "
              f"stale restore 409; restore 200; PATCH 200 saved_revision {saved['saved_revision']}; "
              f"original PNG SHA256 {sha256(original).hexdigest()}")

    def test_browser_missing_media_recovery_get_opens_project(self):
        path = missing_media_recovery_get(self.project_id)
        response = self.client.get(path)
        print(f"Pinned browser recovery URL {path}: GET {response.status_code}")
        canvas = self._accepted(response)["canvas"]
        self.assertEqual(canvas["project_id"], self.project_id)
        self.assertIsInstance(canvas["nodes"], list)
        self.assertEqual(path, self.project)
