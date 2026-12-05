import json
import asyncio
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main
from firefly_projects import ProjectStore, ProjectStoreError


class FakeProcess:
    def __init__(self, returncode, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

    async def communicate(self):
        return self.stdout, self.stderr


class FakeUpstreamResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)
        self.headers = {}

    def json(self):
        return self._payload


class FakeUpstreamClient:
    def __init__(self, response):
        self.response = response
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, **kwargs):
        self.request = {"url": url, **kwargs}
        return self.response


class ProjectLibraryMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.source = self.base / "source"
        self.store = ProjectStore(self.source, snapshot_delay=0)

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_copy_library_verifies_every_file_before_new_store_can_open(self):
        project = self.store.create_project("迁移项目")
        media = self.store.import_media(project["id"], b"verified-media", "source.png", "image/png")
        target = self.base / "target"

        result = self.store.copy_library_to(target)

        self.assertGreaterEqual(result["file_count"], 5)
        self.assertGreater(result["total_bytes"], 0)
        self.assertEqual(result["source"], str(self.source.resolve()))
        self.assertEqual(result["target"], str(target.resolve()))
        self.assertTrue((self.source / project["id"] / "project.json").is_file())
        migrated = ProjectStore(target, snapshot_delay=0)
        try:
            opened = migrated.open_project(project["id"])
            copied_media = migrated.media_record(project["id"], media["asset_id"])
            self.assertEqual(opened["project"]["name"], "迁移项目")
            self.assertEqual(Path(copied_media["path"]).read_bytes(), b"verified-media")
        finally:
            migrated.close()

    def test_copy_library_rejects_nonempty_target_without_touching_source(self):
        project = self.store.create_project("不能丢")
        target = self.base / "occupied"
        target.mkdir()
        (target / "foreign.txt").write_text("keep", encoding="utf-8")

        with self.assertRaisesRegex(ProjectStoreError, "目标项目库必须为空"):
            self.store.copy_library_to(target)

        self.assertEqual(self.store.open_project(project["id"])["project"]["name"], "不能丢")
        self.assertEqual((target / "foreign.txt").read_text(encoding="utf-8"), "keep")


class GlobalSettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.previous_store = main.FIREFLY_PROJECT_STORE
        self.previous_env_file = main.API_ENV_FILE
        self.previous_provider_file = main.API_PROVIDERS_FILE
        self.previous_settings_file = main.GLOBAL_SETTINGS_FILE
        self.previous_root_env = os.environ.get("FIREFLY_PROJECTS_ROOT")
        self.store = ProjectStore(self.base / "projects", snapshot_delay=0)
        main.FIREFLY_PROJECT_STORE = self.store
        main.API_ENV_FILE = str(self.base / "API" / ".env")
        main.API_PROVIDERS_FILE = str(self.base / "providers.json")
        main.GLOBAL_SETTINGS_FILE = str(self.base / "global_settings.json")
        Path(main.API_ENV_FILE).parent.mkdir(parents=True)
        Path(main.API_ENV_FILE).write_text("API_PROVIDER_SECRET_TEST_KEY=super-secret-value\n", encoding="utf-8")
        Path(main.API_PROVIDERS_FILE).write_text(json.dumps([{
            "id": "secret-test", "name": "Secret Test", "base_url": "https://example.test/v1",
            "protocol": "openai", "image_models": ["image-one"], "chat_models": ["chat-one"],
            "video_models": ["video-one"], "enabled": True,
        }]), encoding="utf-8")
        os.environ.pop("API_PROVIDER_SECRET_TEST_KEY", None)
        for index in range(12):
            os.environ.pop(f"FIREFLY_CONCURRENT_TEST_{index}", None)
        # #342：全局 /api 同源守卫要求回环 Host（默认 base_url testserver 会 403）；
        # /api/global-settings 与 fetch-models GET 属副作用 GET（D8），还需显式同源头。
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8765",
                                 headers={"origin": "http://127.0.0.1:8765"})

    def tearDown(self):
        self.client.close()
        if main.FIREFLY_PROJECT_STORE is not self.store:
            main.FIREFLY_PROJECT_STORE.close()
        self.store.close()
        main.FIREFLY_PROJECT_STORE = self.previous_store
        main.API_ENV_FILE = self.previous_env_file
        main.API_PROVIDERS_FILE = self.previous_provider_file
        main.GLOBAL_SETTINGS_FILE = self.previous_settings_file
        os.environ.pop("API_PROVIDER_SECRET_TEST_KEY", None)
        if self.previous_root_env is None:
            os.environ.pop("FIREFLY_PROJECTS_ROOT", None)
        else:
            os.environ["FIREFLY_PROJECTS_ROOT"] = self.previous_root_env
        self.temp_dir.cleanup()

    def test_global_settings_aggregates_masked_providers_cli_and_library(self):
        with (
            patch.object(main, "codex_status_core", AsyncMock(return_value={"installed": True, "logged_in": None})),
            patch.object(main, "gemini_cli_status_core", AsyncMock(return_value={"installed": False, "logged_in": False})),
        ):
            response = self.client.get("/api/global-settings")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        serialized = json.dumps(payload, ensure_ascii=False)
        provider = next(item for item in payload["providers"] if item["id"] == "secret-test")
        self.assertNotIn("super-secret-value", serialized)
        self.assertTrue(provider["has_key"])
        self.assertTrue(provider["key_preview"].endswith("alue"))
        self.assertEqual(provider["image_models"], ["image-one"])
        # #236：即梦已全量退役，CLI 状态只剩 codex/gemini。
        self.assertNotIn("jimeng", payload["cli"])
        self.assertIn("codex", payload["cli"])
        self.assertIn("gemini", payload["cli"])
        self.assertEqual(payload["project_library"]["path"], str(self.store.root))
        self.assertEqual(payload["photoshop"]["connected"], False)

    def test_legacy_provider_entries_are_filtered_from_the_global_registry(self):
        Path(main.API_PROVIDERS_FILE).write_text(json.dumps([
            {"id": "modelscope", "name": "ModelScope", "protocol": "openai"},
            {"id": "runninghub", "name": "RunningHub", "protocol": "runninghub"},
            {"id": "new-provider", "name": "新服务商", "protocol": "openai"},
        ]), encoding="utf-8")

        providers = main.load_api_providers()

        self.assertEqual([item["id"] for item in providers], ["new-provider"])

    def test_unsaved_provider_fetch_returns_grouped_models_and_recommendations(self):
        upstream = FakeUpstreamClient(FakeUpstreamResponse({
            "data": [
                {"id": "chat-model"},
                {"id": "nano-banana-pro"},
                {"id": "veo-3"},
            ],
        }))
        with patch.object(main.httpx, "AsyncClient", return_value=upstream):
            response = self.client.post("/api/providers/fetch-models", json={
                "provider_id": "new-provider",
                "base_url": "https://upstream.test/v1",
                "api_key": "temporary-key",
                "protocol": "openai",
            })

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["image_models"], ["nano-banana-pro"])
        self.assertEqual(payload["chat_models"], ["chat-model"])
        self.assertEqual(payload["video_models"], ["veo-3"])
        self.assertEqual(payload["recommended_models"]["image"], "nano-banana-pro")
        self.assertEqual(upstream.request["url"], "https://upstream.test/v1/models")

    def test_saved_provider_fetch_merges_saved_models_without_replacing(self):
        """#275：拉取结果与已保存清单合并去重，不覆盖手填模型。"""
        Path(main.API_PROVIDERS_FILE).write_text(json.dumps([{
            "id": "moss", "name": "Moss", "base_url": "https://upstream.test/v1",
            "protocol": "openai",
            "image_models": ["moss-image-sft-1.0"], "chat_models": [], "video_models": [],
            "available_models": {"image_models": ["moss-image-sft-1.0"], "chat_models": [], "video_models": []},
            "enabled": True,
        }]), encoding="utf-8")
        upstream = FakeUpstreamClient(FakeUpstreamResponse({"data": [
            {"id": "moss-image-prompt-enhancer-1.0"},
            {"id": "moss-image-sft-1.0"},
            {"id": "moss-chat"},
        ]}))
        with patch.object(main.httpx, "AsyncClient", return_value=upstream):
            response = self.client.post("/api/providers/fetch-models", json={
                "provider_id": "moss",
                "base_url": "https://upstream.test/v1",
                "api_key": "sk-test",
                "protocol": "openai",
            })

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["image_models"], ["moss-image-sft-1.0", "moss-image-prompt-enhancer-1.0"])
        self.assertEqual(payload["chat_models"], ["moss-chat"])
        self.assertEqual(payload["recommended_models"]["image"], "moss-image-sft-1.0")
        self.assertIn("可能不完整", payload["message"])

    def test_unsaved_provider_fetch_keeps_fetched_list_without_merge(self):
        """#275：未保存的平台没有历史清单，拉取结果原样返回（仍提示清单可能不完整）。"""
        upstream = FakeUpstreamClient(FakeUpstreamResponse({"data": [{"id": "moss-image-sft-1.0"}]}))
        with patch.object(main.httpx, "AsyncClient", return_value=upstream):
            response = self.client.post("/api/providers/fetch-models", json={
                "provider_id": "moss",
                "base_url": "https://upstream.test/v1",
                "api_key": "sk-test",
                "protocol": "openai",
            })

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["image_models"], ["moss-image-sft-1.0"])
        self.assertIn("可能不完整", payload["message"])

    def test_get_saved_provider_fetch_merges_saved_models(self):
        """#275：已保存平台的 GET 拉取端点同样合并手填模型。"""
        Path(main.API_PROVIDERS_FILE).write_text(json.dumps([{
            "id": "moss", "name": "Moss", "base_url": "https://upstream.test/v1",
            "protocol": "openai",
            "image_models": ["moss-image-sft-1.0"], "chat_models": [], "video_models": [],
            "available_models": {"image_models": ["moss-image-sft-1.0"]},
            "enabled": True,
        }]), encoding="utf-8")
        Path(main.API_ENV_FILE).write_text("API_PROVIDER_MOSS_KEY=moss-key\n", encoding="utf-8")
        upstream = FakeUpstreamClient(FakeUpstreamResponse({"data": [{"id": "moss-image-prompt-enhancer-1.0"}]}))
        with patch.object(main.httpx, "AsyncClient", return_value=upstream):
            response = self.client.get("/api/providers/moss/fetch-models")

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["image_models"], ["moss-image-sft-1.0", "moss-image-prompt-enhancer-1.0"])
        self.assertIn("可能不完整", payload["message"])

    def test_recommendations_prefer_chatgpt_5_4_and_nano_banana_pro(self):
        grouped = {
            "image": ["gpt-image-2", "nano-banana-pro"],
            "chat": ["gpt-5.5", "gpt-5.4"],
            "video": ["veo-3"],
        }
        self.assertEqual(main.recommend_upstream_models(grouped), {
            "image": "nano-banana-pro",
            "chat": "gpt-5.4",
            "video": "veo-3",
        })

    def test_global_settings_survives_cli_status_failure(self):
        with (
            patch.object(main, "codex_status_core", AsyncMock(side_effect=RuntimeError("codex probe failed"))),
            patch.object(main, "gemini_cli_status_core", AsyncMock(side_effect=RuntimeError("gemini probe failed"))),
        ):
            response = self.client.get("/api/global-settings")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIn("probe failed", payload["cli"]["codex"]["message"])

    def test_provider_key_is_written_to_global_env_and_only_masked_on_response(self):
        revision = self.client.get("/api/providers").json()["revision"]
        response = self.client.put("/api/providers", json={"revision": revision, "providers": [{
            "id": "secret-test", "name": "Secret Test", "base_url": "https://example.test/v1",
            "protocol": "openai", "image_models": ["image-two"], "chat_models": ["chat-two"],
            "video_models": [], "enabled": True, "api_key": "replacement-secret",
        }]})

        self.assertEqual(response.status_code, 200, response.text)
        serialized = json.dumps(response.json(), ensure_ascii=False)
        self.assertNotIn("replacement-secret", serialized)
        env_content = Path(main.API_ENV_FILE).read_text(encoding="utf-8")
        self.assertIn("API_PROVIDER_SECRET_TEST_KEY=dpapi:", env_content)
        self.assertNotIn("replacement-secret", env_content)
        self.assertEqual(main.read_api_env_value("API_PROVIDER_SECRET_TEST_KEY"), "replacement-secret")
        provider = next(item for item in response.json()["providers"] if item["id"] == "secret-test")
        self.assertEqual(provider["key_preview"], "••••••••cret")
        self.assertEqual(main.mask_secret("abc"), "••••••••")

    def test_concurrent_global_env_updates_preserve_every_key(self):
        barrier = threading.Barrier(13)
        threads = []
        for index in range(12):
            def write_key(item=index):
                barrier.wait()
                main.update_env_values({f"FIREFLY_CONCURRENT_TEST_{item}": f"value-{item}"})
            threads.append(threading.Thread(target=write_key))
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(5)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        content = Path(main.API_ENV_FILE).read_text(encoding="utf-8")
        for index in range(12):
            self.assertIn(f"FIREFLY_CONCURRENT_TEST_{index}=dpapi:", content)
        for index in range(12):
            self.assertEqual(main.read_api_env_value(f"FIREFLY_CONCURRENT_TEST_{index}"), f"value-{index}")

    def test_nonempty_library_requires_explicit_move_confirmation(self):
        self.store.create_project("需确认")

        response = self.client.post("/api/global-settings/project-library", json={
            "path": str(self.base / "not-confirmed"), "move_existing": False,
        })

        self.assertEqual(response.status_code, 409)
        self.assertIn("显式选择移动", response.json()["detail"])
        self.assertIs(main.FIREFLY_PROJECT_STORE, self.store)

    def test_preferences_are_shared_by_the_global_settings_api(self):
        saved = self.client.patch("/api/global-settings/preferences", json={"theme": "light", "language": "zh"})

        self.assertEqual(saved.status_code, 200)
        expected = {"theme": "light", "language": "zh", "agent_file_access": "read-only",
                    "upstream_direct": True, "chat_dock_enabled": False}
        self.assertEqual(saved.json()["preferences"], expected)
        with (
            patch.object(main, "codex_status_core", AsyncMock(return_value={})),
            patch.object(main, "gemini_cli_status_core", AsyncMock(return_value={})),
        ):
            loaded = self.client.get("/api/global-settings")
        self.assertEqual(loaded.json()["preferences"], expected)

    def test_new_install_defaults_are_persisted_only_on_save(self):
        path = Path(main.GLOBAL_SETTINGS_FILE)
        expected = {"theme": "light", "language": "zh", "agent_file_access": "read-only",
                    "upstream_direct": True, "chat_dock_enabled": False}
        self.assertEqual(self.client.get("/api/global-settings/preferences").json(),
                         {"preferences": expected, "theme_saved": False})
        self.assertFalse(path.exists())
        self.assertEqual(main.save_global_preferences("dark", "zh"), {**expected, "theme": "dark"})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {**expected, "theme": "dark"})
        self.assertEqual(self.client.get("/api/global-settings/preferences").json(),
                         {"preferences": {**expected, "theme": "dark"}, "theme_saved": True})

    def test_unrelated_patch_does_not_turn_theme_fallback_into_saved_theme(self):
        path = Path(main.GLOBAL_SETTINGS_FILE)
        path.write_text(json.dumps({"other": "keep"}), encoding="utf-8")
        saved = self.client.patch("/api/global-settings/preferences", json={"upstream_direct": False})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["preferences"]["theme"], "light")
        persisted = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("theme", persisted)
        self.assertEqual(persisted["other"], "keep")
        self.assertIs(persisted["upstream_direct"], False)
        self.assertIs(self.client.get("/api/global-settings/preferences").json()["theme_saved"], False)

        saved = self.client.patch("/api/global-settings/preferences", json={"theme": "light"})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["theme"], "light")
        self.assertIs(self.client.get("/api/global-settings/preferences").json()["theme_saved"], True)
        unrelated = self.client.patch("/api/global-settings/preferences", json={"upstream_direct": True})
        self.assertEqual(unrelated.status_code, 200)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["theme"], "light")
        self.assertIs(self.client.get("/api/global-settings/preferences").json()["theme_saved"], True)

    def test_corrupt_settings_are_not_overwritten_when_quarantine_fails(self):
        import firefly_json_io

        path = Path(main.GLOBAL_SETTINGS_FILE)
        path.write_text('{"theme":', encoding="utf-8")
        with patch.object(firefly_json_io, "quarantine_corrupt_json", return_value=None):
            with self.assertRaises(firefly_json_io.CorruptJSONFile):
                main.save_global_preferences("light", "zh")
        self.assertEqual(path.read_text(encoding="utf-8"), '{"theme":')

    def test_agent_access_migration_normalizes_on_read_and_persists_on_save(self):
        path = Path(main.GLOBAL_SETTINGS_FILE)
        for value in ("missing", None, "read-only", "workspace-write", "off", "", False, [], {}):
            with self.subTest(value=value):
                raw = {"theme": "light", "language": "en", "other": {"keep": [1, 2]}}
                if value != "missing":
                    raw["agent_file_access"] = value
                path.write_text(json.dumps(raw), encoding="utf-8")
                self.assertEqual(main.load_global_preferences(), {
                    "theme": "light", "language": "zh", "agent_file_access": "read-only",
                    "upstream_direct": True, "chat_dock_enabled": False,
                })
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), raw)
                main.save_global_preferences("light", "en")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {
                    "theme": "light", "language": "zh", "agent_file_access": "read-only",
                    "upstream_direct": True, "chat_dock_enabled": False,
                    "other": {"keep": [1, 2]},
                })

    def test_old_client_theme_save_preserves_other_settings_and_cannot_change_access(self):
        path = Path(main.GLOBAL_SETTINGS_FILE)
        path.write_text(json.dumps({
            "theme": "dark", "language": "zh", "agent_file_access": "read-only",
            "autosave_interval_minutes": 23, "future_setting": {"nested": [1, 2]},
        }), encoding="utf-8")
        saved = self.client.patch("/api/global-settings/preferences", json={
            "theme": "light", "language": "zh", "agent_file_access": "workspace-write",
            "autosave_interval_minutes": 45,
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["preferences"]["agent_file_access"], "read-only")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {
            "theme": "light", "language": "zh", "agent_file_access": "read-only",
            "autosave_interval_minutes": 23, "future_setting": {"nested": [1, 2]},
            "upstream_direct": True, "chat_dock_enabled": False,
        })

    def test_preference_entry_points_share_the_read_modify_write_lock(self):
        import firefly_json_io
        from app.services import providers

        path = Path(main.GLOBAL_SETTINGS_FILE)
        path.write_text(json.dumps({"theme": "dark", "future_setting": "keep"}), encoding="utf-8")
        entered = threading.Event()
        release = threading.Event()
        second_done = threading.Event()
        original_write = firefly_json_io.write_json_atomic
        errors = []

        def delayed_write(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("first preference save was not released")
            return original_write(*args, **kwargs)

        def save(func, theme, done=None):
            try:
                func(theme, "zh")
            except Exception as exc:
                errors.append(exc)
            finally:
                if done:
                    done.set()

        with patch.object(firefly_json_io, "write_json_atomic", side_effect=delayed_write):
            first = threading.Thread(target=save, args=(main.save_global_preferences, "light"))
            second = threading.Thread(target=save, args=(providers.save_global_preferences, "dark", second_done))
            first.start()
            try:
                self.assertTrue(entered.wait(5))
                second.start()
                self.assertFalse(second_done.wait(0.2))
            finally:
                release.set()
                first.join(5)
                if second.ident is not None:
                    second.join(5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {
            "theme": "dark", "language": "zh", "agent_file_access": "read-only", "future_setting": "keep",
            "upstream_direct": True, "chat_dock_enabled": False,
        })

    def test_global_agent_access_is_not_in_project_copies_or_exports(self):
        main.save_global_preferences("light", "zh")
        source = self.store.create_project("全局偏好隔离")
        duplicate = self.store.duplicate_project(source["id"])
        archive = self.base / "project.fly"
        self.store.export_fly_to(source["id"], archive)
        for project_id in (source["id"], duplicate["id"]):
            for path in (self.store.root / project_id).rglob("*.json"):
                self.assertNotIn('"agent_file_access"', path.read_text(encoding="utf-8-sig"), str(path))
        with zipfile.ZipFile(archive) as packaged:
            for name in packaged.namelist():
                if name.endswith('.json'):
                    self.assertNotIn(b'"agent_file_access"', packaged.read(name), name)

    def test_legacy_english_preference_is_migrated_to_chinese(self):
        """#365：旧配置里存的 en 要自动迁成 zh，不能报错也不能让页面停在英文。"""
        main.save_global_preferences("light", "en")
        # 写盘时已经落成 zh（文件里不会残留 en）。
        self.assertEqual(
            json.loads(Path(main.GLOBAL_SETTINGS_FILE).read_text(encoding="utf-8-sig"))["language"], "zh"
        )
        # 老页面/老缓存继续发 en：照接（不 400），存下来变 zh。
        saved = self.client.patch("/api/global-settings/preferences", json={"theme": "light", "language": "en"})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["preferences"]["language"], "zh")
        self.assertEqual(
            self.client.get("/api/global-settings/preferences").json()["preferences"]["language"], "zh"
        )

    def test_hand_written_english_preference_on_disk_is_read_back_as_chinese(self):
        """#365：直接用文本方式写成 en 的老文件（没经过 API），读出来也得是 zh。"""
        Path(main.GLOBAL_SETTINGS_FILE).write_text(
            json.dumps({"theme": "dark", "language": "en"}), encoding="utf-8"
        )
        self.assertEqual(main.load_global_preferences(), {
            "theme": "dark", "language": "zh", "agent_file_access": "read-only",
            "upstream_direct": True, "chat_dock_enabled": False,
        })

    def test_unknown_language_is_still_rejected(self):
        """#365：en 是为了兼容老客户端才继续接的；其它乱值仍要 400。"""
        response = self.client.patch("/api/global-settings/preferences", json={"theme": "light", "language": "fr"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("语言", response.json()["detail"])

    def test_settings_page_offers_no_language_choice(self):
        """#365：设置页不能再有语言下拉；前端也不再看存着的英文偏好。"""
        html = (ROOT / "static" / "global-settings.html").read_text(encoding="utf-8")
        self.assertNotIn("languageSelect", html, "设置页不能再有语言下拉")
        self.assertNotIn('<option value="en"', html, "设置页不能再有 English 选项")
        self.assertNotIn('data-i18n="globalSettings.language"', html)

        script = (ROOT / "static" / "js" / "global-settings.js").read_text(encoding="utf-8")
        self.assertNotIn("languageSelect", script, "设置页 JS 不能再去读语言下拉")

        preferences = (ROOT / "static" / "js" / "global-preferences.js").read_text(encoding="utf-8")
        self.assertIn("current.language = 'zh';", preferences,
                      "加载偏好时要强制 zh：下一行写回 localStorage 就把老用户的 studio_lang='en' 迁掉了")

    def test_no_product_page_renders_a_language_control(self):
        """#365 收尾：全仓只剩一个语言入口——而且它已经没了。

        review 要求“三页搜一遍确认没有第二个入口”。手搜的结果是：三个页面里带 lang 的
        只有 `<html lang="zh-CN">`（文档语言声明，不是控件）。这条守卫把“手搜”变成“钉住”：
        以后谁往画布顶栏（很多面板是 JS 拼的）再加一个语言下拉，这里直接红。
        """
        static = ROOT / "static"
        for name in ("global-settings.html", "smart-canvas.html", "project-list.html"):
            html = (static / name).read_text(encoding="utf-8")
            for tag in re.findall(r"<select\b[^>]*>", html):
                self.assertNotIn("lang", tag.lower(), f"{name} 里不该有语言下拉：{tag}")
            self.assertNotIn('<option value="en"', html, f"{name} 不该再有 English 选项")
            self.assertNotIn('data-i18n="globalSettings.language"', html)

        # 画布顶栏的下拉都是 JS 拼出来的，所以 HTML 干净不算数——连 JS 一起钉。
        for script in sorted(static.rglob("*.js")):
            text = script.read_text(encoding="utf-8")
            rel = script.relative_to(ROOT).as_posix()
            self.assertNotIn("languageSelect", text, f"{rel} 里不该再提 languageSelect")
            self.assertNotIn('<option value="en"', text, f"{rel} 不该再造 English 选项")
            self.assertNotIn("common.language", text,
                             f"{rel} 不该再用语言下拉的标签文案（下拉已经整个没了）")

    def test_i18n_validator_no_longer_requires_english(self):
        """#365：不补英文翻译，所以校验器不能再要求每个 key 都有 en。"""
        validator = (ROOT / "static" / "js" / "i18n" / "validate-i18n.js").read_text(encoding="utf-8")
        self.assertNotIn("!('en' in entry)", validator, "校验器不能再要求 en")
        self.assertIn("!('zh' in entry)", validator, "zh 仍然要钉（没文案的键会把 key 名喷到屏幕上）")

    def test_autosave_interval_field_is_ignored_for_backwards_compatibility(self):
        saved = self.client.patch("/api/global-settings/preferences", json={
            "theme": "dark", "language": "zh", "autosave_interval_minutes": 45,
        })

        self.assertEqual(saved.status_code, 200)
        expected = {"theme": "dark", "language": "zh", "agent_file_access": "read-only",
                    "upstream_direct": True, "chat_dock_enabled": False}
        self.assertEqual(saved.json()["preferences"], expected)
        self.assertEqual(self.client.get("/api/global-settings/preferences").json()["preferences"], expected)

    def test_photoshop_connector_websocket_is_reported_as_connected(self):
        marker = object()
        main.manager.connection_clients[marker] = "ps_connector_test"
        try:
            status = main.photoshop_connection_status()
        finally:
            main.manager.connection_clients.pop(marker, None)
        self.assertEqual(status["connected"], True)
        self.assertEqual(status["connection_count"], 1)

    def test_explicit_migration_switches_only_after_verified_copy(self):
        project = self.store.create_project("要移动")
        target = self.base / "migrated"

        response = self.client.post("/api/global-settings/project-library", json={
            "path": str(target), "move_existing": True,
        })

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(main.FIREFLY_PROJECT_STORE.root, target.resolve())
        self.assertEqual(main.FIREFLY_PROJECT_STORE.open_project(project["id"])["project"]["name"], "要移动")
        self.assertTrue((self.store.root / project["id"] / "project.json").is_file())
        self.assertIn(f"FIREFLY_PROJECTS_ROOT=dpapi:", Path(main.API_ENV_FILE).read_text(encoding="utf-8"))
        self.assertEqual(main.read_api_env_value("FIREFLY_PROJECTS_ROOT"), str(target.resolve()))

    def test_failed_migration_rolls_back_active_library_and_env(self):
        project = self.store.create_project("原库")
        target = self.base / "occupied"
        target.mkdir()
        (target / "foreign.txt").write_text("do not overwrite", encoding="utf-8")
        before_env = Path(main.API_ENV_FILE).read_text(encoding="utf-8")

        response = self.client.post("/api/global-settings/project-library", json={
            "path": str(target), "move_existing": True,
        })

        self.assertEqual(response.status_code, 409)
        self.assertIs(main.FIREFLY_PROJECT_STORE, self.store)
        self.assertEqual(self.store.open_project(project["id"])["project"]["name"], "原库")
        self.assertEqual(Path(main.API_ENV_FILE).read_text(encoding="utf-8"), before_env)
        self.assertEqual((target / "foreign.txt").read_text(encoding="utf-8"), "do not overwrite")

    def test_persistence_failure_removes_verified_copy_and_keeps_active_library(self):
        project = self.store.create_project("持久化失败")
        target = self.base / "copy-before-env-failure"
        target.mkdir()
        before_env = Path(main.API_ENV_FILE).read_text(encoding="utf-8")

        with patch.object(main, "update_env_values", side_effect=OSError("disk full")):
            response = self.client.post("/api/global-settings/project-library", json={
                "path": str(target), "move_existing": True,
            })

        self.assertEqual(response.status_code, 500)
        self.assertIs(main.FIREFLY_PROJECT_STORE, self.store)
        self.assertEqual(self.store.open_project(project["id"])["project"]["name"], "持久化失败")
        self.assertTrue(target.is_dir())
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(Path(main.API_ENV_FILE).read_text(encoding="utf-8"), before_env)

    def test_migration_waits_for_inflight_project_write_and_copies_it(self):
        project = self.store.create_project("并发写入")
        entered = threading.Event()
        release = threading.Event()
        original_apply = self.store.apply_mutations
        results = {}

        def slow_apply(*args, **kwargs):
            entered.set()
            release.wait(5)
            return original_apply(*args, **kwargs)

        def write_project():
            results["write"] = main.project_store_call(
                "apply_mutations", project["id"],
                [{"op": "upsert_node", "node": {"id": "kept-during-move", "type": "prompt"}}],
                base_revision=0,
            )

        target = self.base / "after-concurrent-write"
        with patch.object(self.store, "apply_mutations", side_effect=slow_apply):
            writer = threading.Thread(target=write_project)
            writer.start()
            self.assertTrue(entered.wait(2))
            mover = threading.Thread(target=lambda: results.setdefault(
                "move", main.switch_project_library(str(target), True)
            ))
            mover.start()
            time.sleep(0.05)
            self.assertTrue(mover.is_alive())
            release.set()
            writer.join(5)
            mover.join(5)

        self.assertFalse(writer.is_alive())
        self.assertFalse(mover.is_alive())
        opened = main.FIREFLY_PROJECT_STORE.open_project(project["id"])
        self.assertEqual([node["id"] for node in opened["canvas"]["nodes"]], ["kept-during-move"])

    def test_compatibility_read_and_library_status_share_the_switch_lock(self):
        project = self.store.create_project("锁内读取")
        entered = threading.Event()
        release = threading.Event()
        original_canvas = self.store.canvas
        results = {}

        def slow_canvas(*args, **kwargs):
            entered.set()
            release.wait(5)
            return original_canvas(*args, **kwargs)

        with patch.object(self.store, "canvas", side_effect=slow_canvas):
            reader = threading.Thread(target=lambda: results.setdefault("canvas", main.load_canvas(project["id"])))
            reader.start()
            self.assertTrue(entered.wait(2))
            target = self.base / "after-compatibility-read"
            mover = threading.Thread(target=lambda: results.setdefault("move", main.switch_project_library(str(target), True)))
            mover.start()
            time.sleep(0.05)
            self.assertTrue(mover.is_alive())
            release.set()
            reader.join(5)
            mover.join(5)

        self.assertFalse(reader.is_alive())
        self.assertFalse(mover.is_alive())
        self.assertEqual(results["canvas"]["id"], project["id"])
        status = main.project_library_status()
        self.assertEqual(status["path"], str(main.FIREFLY_PROJECT_STORE.root))
        self.assertEqual(status["project_count"], 1)

    def test_cli_status_reports_login_checks_instead_of_unknown(self):
        codex_processes = [
            FakeProcess(0, b"codex-cli 1.0"),
            FakeProcess(0, b"Logged in using ChatGPT"),
        ]
        with (
            patch.object(main, "codex_cli_executable", return_value="codex"),
            patch.object(main, "gpt_image_2_skill_executable", return_value="helper"),
            patch.object(main.asyncio, "create_subprocess_exec", AsyncMock(side_effect=codex_processes)),
        ):
            codex = asyncio.run(main.codex_status_core())
        self.assertEqual(codex["installed"], True)
        self.assertEqual(codex["logged_in"], True)

        agy_processes = [
            FakeProcess(0, b"agy 1.0"),
            FakeProcess(0, b"auto"),
        ]
        with (
            patch.object(main, "gemini_cli_executable", return_value="agy.exe"),
            patch.object(main.asyncio, "create_subprocess_exec", AsyncMock(side_effect=agy_processes)),
        ):
            antigravity = asyncio.run(main.gemini_cli_status_core())
        self.assertEqual(antigravity["installed"], True)
        self.assertEqual(antigravity["logged_in"], True)


class GlobalSettingsUiContractTests(unittest.TestCase):
    def test_provider_cards_show_the_incomplete_models_hint(self):
        """#275：服务商卡片提示模型清单可能不完整、可手动补充。"""
        settings_script = (ROOT / "static" / "js" / "global-settings.js").read_text(encoding="utf-8")
        i18n = (ROOT / "static" / "js" / "i18n" / "studio.js").read_text(encoding="utf-8")
        css = (ROOT / "static" / "css" / "global-settings.css").read_text(encoding="utf-8")
        self.assertIn("provider-models-hint", settings_script)
        self.assertIn("globalSettings.modelsHint", settings_script)
        self.assertIn("globalSettings.modelsHint", i18n)
        self.assertIn("可能不完整", i18n)
        self.assertIn(".provider-models-hint", css)

    def test_both_product_surfaces_open_the_same_global_settings_page(self):
        project_page = (ROOT / "static" / "project-list.html").read_text(encoding="utf-8")
        canvas_page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        settings_page = (ROOT / "static" / "global-settings.html").read_text(encoding="utf-8")
        settings_script = (ROOT / "static" / "js" / "global-settings.js").read_text(encoding="utf-8")

        self.assertIn('href="/static/global-settings.html"', project_page)
        self.assertIn('id="smartSettingsLink"', canvas_page)
        self.assertIn('id="smartSettingsModal"', canvas_page)
        self.assertIn('id="smartSettingsFrame"', canvas_page)
        canvas_script = (ROOT / "static" / "js" / "smart-canvas.js").read_text(encoding="utf-8")
        self.assertIn("/static/global-settings.html?embedded=1", canvas_script)
        self.assertIn("function openSmartSettings", canvas_script)
        self.assertIn("function closeSmartSettings", canvas_script)
        self.assertIn('/static/js/global-preferences.js', project_page)
        self.assertIn('/static/js/global-preferences.js', canvas_page)
        self.assertIn('/static/js/theme.js', project_page)
        self.assertIn('/static/js/i18n.js', project_page)
        self.assertIn('/static/js/i18n.js', settings_page)
        self.assertIn('data-i18n="globalSettings.heading"', settings_page)
        self.assertIn('data-i18n="projectList.newHeading"', project_page)
        self.assertIn("/api/global-settings", settings_script)
        self.assertIn("/api/providers", settings_script)
        self.assertIn("/api/providers/test-connection", settings_script)
        self.assertIn("/api/providers/fetch-models", settings_script)
        self.assertIn("data-provider-action", settings_script)
        self.assertNotIn('value="runninghub"', settings_script)
        self.assertNotIn("ModelScope", settings_script)
        self.assertIn("/api/global-settings/project-library", settings_script)
        self.assertIn("在线服务商与模型", settings_page)
        self.assertIn("CLI 状态", settings_page)
        self.assertIn("项目库", settings_page)
        self.assertIn("Photoshop", settings_page)
        self.assertNotIn('id="autosaveIntervalMinutes"', settings_page)
        self.assertIn('/static/js/global-preferences.js?v=', settings_page)
        self.assertNotIn("自动保存间隔", settings_page)
        self.assertNotIn("autosave_interval_minutes", settings_script)
        # #373 口径（维护者在 issue #373 确认；对应 ADR 0004 的 2026-11-15 修订与 ADR 0025）：
        # 设置页协议下拉里的 `comfyui（本地）` 是故意保留的——用户实际在用自己的 ComfyUI
        # 服务出图。守卫本意是防这个字样渗进无关文案，不是禁这个协议选项。所以改成：
        # 只允许它出现在 `data-field="protocol"` 那个下拉的 <option> 里，别处出现仍判红。
        protocol_option = re.compile(
            r'<select data-field="protocol">.*?<option value="comfyui"[^>]*>[^<]*</option>.*?</select>',
            re.IGNORECASE | re.DOTALL,
        )
        self.assertEqual(
            len(protocol_option.findall(settings_script)),
            1,
            '协议下拉里应有且只应有一处 comfyui 选项（`<option value="comfyui">`）',
        )
        for surface, text in (("global-settings.html", settings_page), ("global-settings.js", settings_script)):
            self.assertNotIn(
                "comfyui",
                protocol_option.sub("", text).lower(),
                f"{surface}：comfyui 只能出现在协议下拉的选项里，不能出现在其它文案",
            )
        self.assertNotIn("comfyui", (project_page + canvas_page).lower())
        self.assertFalse((ROOT / "static" / "comfyui-settings.html").exists())
        self.assertIn("clean.engine = normalizeSmartOnlineEngine(clean.engine)", settings_script := (ROOT / "static" / "js" / "smart-canvas.js").read_text(encoding="utf-8"))
        self.assertIn("node.runSettings.engine = normalizeSmartOnlineEngine", settings_script)

    def test_canvas_settings_is_an_overlay_without_reloading_canvas(self):
        canvas_script = (ROOT / "static" / "js" / "smart-canvas.js").read_text(encoding="utf-8")
        canvas_page = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
        settings_script = (ROOT / "static" / "js" / "global-settings.js").read_text(encoding="utf-8")
        self.assertIn('id="smartSettingsLink"', canvas_page)
        self.assertNotIn('target="_blank"', canvas_page)
        self.assertIn('id="smartSettingsModal"', canvas_page)
        self.assertIn('id="smartSettingsFrame"', canvas_page)
        self.assertIn("function openSmartSettings", canvas_script)
        self.assertIn("function closeSmartSettings", canvas_script)
        self.assertIn("smartSettingsModal", canvas_script)
        self.assertIn("embedded", settings_script)
        self.assertIn("notifyCanvas('close-settings'", settings_script)
        self.assertIn("BroadcastChannel('studio-api')", settings_script)
        self.assertIn("notifyCanvas('preferences-changed'", settings_script)
        self.assertIn("notifyCanvas('providers-changed'", settings_script)
        self.assertIn("settings-prepare-project-library", settings_script)
        self.assertIn("settings-project-library-ready", canvas_script)
        self.assertNotIn("applySettingsToNode(node)", canvas_script)


if __name__ == "__main__":
    unittest.main()
