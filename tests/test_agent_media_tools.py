"""Tests for agent media tools API endpoints (issue #122)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main
from firefly_projects import ProjectStore


class AgentMediaToolsTests(unittest.TestCase):
    """Test the media tools API endpoints used by the Pi agent."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="firefly-media-tools-tests-")
        self.store = ProjectStore(Path(self.temp_dir.name) / "projects", snapshot_delay=0)
        self.previous_store = main.FIREFLY_PROJECT_STORE
        main.FIREFLY_PROJECT_STORE = self.store
        self.storage_dirs = {
            key: Path(self.temp_dir.name) / f"configured-{key}" for key in ("upload", "generated", "local")
        }
        self.enterContext(patch.multiple(
            main,
            OUTPUT_INPUT_DIR=str(self.storage_dirs["upload"]),
            OUTPUT_OUTPUT_DIR=str(self.storage_dirs["generated"]),
            LOCAL_UPLOAD_DIR=str(self.storage_dirs["local"]),
        ))
        self.client = TestClient(main.app, base_url="http://127.0.0.1", headers={"origin": "http://127.0.0.1"})

        self.project_id = self.store.create_project("Media Tools Test")["id"]
        self.actor_id = "agent-1"
        self.store.apply_mutations(
            self.project_id,
            [{"op": "upsert_node", "node": {"id": self.actor_id, "type": "smart-agent"}}],
            base_revision=0,
        )

        # #355: media.upload only reads from the project or user-selected directories.
        self.test_image = self.store.root / self.project_id / "test-image.png"
        self.test_image.parent.mkdir(parents=True, exist_ok=True)
        # Create a minimal valid PNG (1x1 red pixel)
        import struct
        import zlib

        def png_chunk(chunk_type, data):
            chunk = chunk_type + data
            crc = zlib.crc32(chunk) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + chunk + struct.pack(">I", crc)

        signature = b"\x89PNG\r\n\x1a\n"
        ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)  # 1x1, 8-bit, RGB
        ihdr = png_chunk(b"IHDR", ihdr_data)
        raw_row = b"\x00" + b"\xff\x00\x00"  # filter byte + red pixel
        idat_data = zlib.compress(raw_row)
        idat = png_chunk(b"IDAT", idat_data)
        iend = png_chunk(b"IEND", b"")

        with open(self.test_image, "wb") as f:
            f.write(signature + ihdr + idat + iend)

    def tearDown(self):
        self.client.close()
        self.store.close()
        main.FIREFLY_PROJECT_STORE = self.previous_store
        self.temp_dir.cleanup()

    def _upload(self, payload):
        return self.client.post(
            f"/api/projects/{self.project_id}/media/upload",
            headers={"X-Agent-Project": self.project_id},
            params={"agent_node_id": self.actor_id},
            json=payload,
        )

    def _assert_upload_path_hint(self, hint):
        for part in (
            "file_path", "当前项目目录", "设置 → 存储", "上传（输入）目录", "生成（输出）目录", "本地上传目录",
            "当前聊天", "附件", "media.upload {attachment_id}",
        ):
            self.assertIn(part, hint)

    def test_list_media_empty(self):
        """media.list returns empty list for new project."""
        response = self.client.get(
            f"/api/projects/{self.project_id}/media/list"
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("items", data)
        self.assertEqual(len(data["items"]), 0)

    def test_upload_media(self):
        """media.upload imports a file into the project."""
        response = self._upload({"file_path": str(self.test_image)})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertIn("success", data)
        self.assertTrue(data["success"])
        self.assertIn("asset_id", data)
        self.assertIn("media", data)
        self.assertIn("asset_id", data["media"])

    def test_upload_media_from_configured_storage_dirs(self):
        for key, root in self.storage_dirs.items():
            with self.subTest(storage=key):
                root.mkdir()
                image = root / f"{key}.png"
                image.write_bytes(self.test_image.read_bytes())
                response = self._upload({"file_path": str(image)})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["success"])

    def test_upload_media_rejects_missing_actor_before_import(self):
        response = self.client.post(
            f"/api/projects/{self.project_id}/media/upload",
            headers={"X-Agent-Project": self.project_id},
            json={"file_path": str(self.test_image)},
        )

        self.assertEqual(response.status_code, 400, response.text)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "INVALID_ARGUMENT")
        self.assertIn("Agent node identity", detail["message"])
        self.assertEqual(self.store.list_media(self.project_id), [])

    def test_upload_media_unavailable_paths_give_same_safe_guidance(self):
        other_name = "Private Other Project"
        other_id = self.store.create_project(other_name)["id"]
        outside_dir = Path(self.temp_dir.name) / "private-outside"
        outside_dir.mkdir()
        secret_name = "private-image.png"
        outside = outside_dir / secret_name
        other_image = self.store.root / other_id / secret_name
        for image in (outside, other_image):
            image.write_bytes(self.test_image.read_bytes())

        response = self._upload({"file_path": str(outside)})
        self.assertEqual(response.status_code, 404, response.text)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "ASSET_NOT_FOUND")
        self.assertIn("not available", detail["message"])
        self.assertFalse(detail["retryable"])
        self._assert_upload_path_hint(detail["hint"])
        for private in (self.temp_dir.name, outside_dir.name, secret_name, other_name, other_id,
                        *(root.name for root in self.storage_dirs.values())):
            self.assertNotIn(private, response.text)

        for case, path in (
            ("out of bounds and missing", outside_dir / "missing" / secret_name),
            ("in bounds and missing", self.test_image.with_name(secret_name)),
            ("other project", other_image),
            ("not a file", self.test_image.parent),
            ("invalid path", self.test_image.with_name("\0" + secret_name)),
        ):
            with self.subTest(case=case):
                rejected = self._upload({"file_path": str(path)})
                self.assertEqual(rejected.status_code, 404, rejected.text)
                self.assertEqual(rejected.json()["detail"], detail)
        self.assertEqual(self.store.list_media(self.project_id), [])

    def test_upload_media_missing_file_path(self):
        response = self._upload({})
        self.assertEqual(response.status_code, 400, response.text)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "INVALID_ARGUMENT")
        self.assertIn("file_path", detail["message"])
        self._assert_upload_path_hint(detail["hint"])

    def test_list_media_after_upload(self):
        """media.list shows uploaded media."""
        upload = self._upload({"file_path": str(self.test_image)})
        self.assertEqual(upload.status_code, 200, upload.text)

        response = self.client.get(
            f"/api/projects/{self.project_id}/media/list"
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["name"], "test-image.png")

    def test_project_not_found(self):
        """Media tools return 404 for missing project."""
        response = self.client.get(
            "/api/projects/nonexistent/media/list"
        )
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
