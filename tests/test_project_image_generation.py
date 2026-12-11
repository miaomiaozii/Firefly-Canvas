import base64
import asyncio
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main
from app.routers import api_project_library
from firefly_projects import ProjectStore, ProjectStoreError

FAKE_PROVIDER_ID = "fake-http"


def tiny_png_base64(color=(38, 190, 133)):
    buffer = io.BytesIO()
    Image.new("RGB", (3, 2), color).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class ProjectImageGenerationContractTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store_root = Path(self.temp_dir.name) / "projects"
        self.store = ProjectStore(self.store_root, snapshot_delay=0)
        self.previous_store = main.FIREFLY_PROJECT_STORE
        main.FIREFLY_PROJECT_STORE = self.store
        self.client = TestClient(main.app, base_url="http://127.0.0.1", headers={"origin": "http://127.0.0.1"})
        self.providers = [
            {
                "id": FAKE_PROVIDER_ID,
                "name": "假在线服务",
                "enabled": True,
                "protocol": "openai",
                "base_url": "https://provider.invalid/v1",
                "image_models": ["fake-square", "fake-wide-4k"],
                "image_model_capabilities": {
                    "fake-square": {"sizes": ["1024x1024"], "aspect_ratios": ["1:1"], "resolutions": ["1k"], "max_reference_images": 0},
                    "fake-wide-4k": {"sizes": ["3840x1648"], "aspect_ratios": ["21:9"], "resolutions": ["4k"], "max_reference_images": 4},
                },
            }
        ]

    def tearDown(self):
        self.client.close()
        self.store.close()
        main.FIREFLY_PROJECT_STORE = self.previous_store
        main.PROJECT_IMAGE_GENERATION_ORPHANS.clear()
        self.temp_dir.cleanup()

    def wait_for_task(self, task_id):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            task = self.client.get(f"/api/canvas-image-tasks/{task_id}").json()
            if task["status"] in {"succeeded", "failed", "cancelled"}:
                return task
            time.sleep(0.02)
        self.fail(f"image task did not finish: {task}")

    def test_provider_configuration_preserves_sanitized_image_capabilities(self):
        saved_payload = main.ApiProviderPayload(**{
            "id": "capable", "name": "能力平台", "base_url": "https://example.test/v1",
            "image_models": ["image-a"],
            "image_model_capabilities": {
                "image-a": {"aspect_ratios": ["1:1", "1:1", "21:9"], "resolutions": ["4k"], "max_reference_images": "8"},
                "not-configured": {"resolutions": ["1k"]},
            },
        }).model_dump()
        normalized = main.normalize_provider(saved_payload)
        self.assertEqual(normalized["image_model_capabilities"], {
            "image-a": {"aspect_ratios": ["1:1", "21:9"], "resolutions": ["4k"], "max_reference_images": 8, "media_types": ["image"]}
        })

    def test_project_generation_routes_without_mutation_and_persists_original_node_and_history(self):
        project = self.store.create_project("统一生图")
        reference = self.store.import_media(
            project["id"], base64.b64decode(tiny_png_base64((110, 68, 155))), "reference.png", "image/png"
        )
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "x": 420, "y": 80, "images": [], "pending": 1}}],
            base_revision=0,
        )
        resolved_references = []

        observed_progress = []

        async def fake_generate_impl(*args, **_kwargs):
            resolved_references.append(main.output_file_from_url(args[4][0]["url"]))
            progress_callback = _kwargs.get("progress_callback")
            if progress_callback:
                progress_callback("uploading", bytes_done=4, bytes_total=8)
                with main.CANVAS_TASK_LOCK:
                    running = next(
                        task for task in main.CANVAS_TASKS.values()
                        if task.get("project_id") == project["id"]
                    )
                    observed_progress.append(dict(running.get("progress") or {}))
                progress_callback("provider_generating")
                with main.CANVAS_TASK_LOCK:
                    observed_progress.append(dict(running.get("progress") or {}))
            return (
                {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
                {"data": [{"b64_json": tiny_png_base64()}], "id": "upstream-1"},
            )

        fake_generate = AsyncMock(side_effect=fake_generate_impl)
        request = {
            "prompt": "产品放在木桌上",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "size": "3840x1648",
            "width": 3840,
            "height": 1648,
            "aspect_ratio": "21:9",
            "resolution": "4k",
            "quality": "high",
            "n": 1,
            "reference_asset_ids": [reference["asset_id"]],
            "media_type": "image",
            "result_node_id": "result-node",
            "angle_preset": "rear-three-quarter",
            "base_revision": 1,
        }

        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", fake_generate):
            response = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=request)
            self.assertEqual(response.status_code, 202, response.text)
            submitted = response.json()
            # Legacy project image tasks expose their task id as the stable
            # idempotency key.  Keep this response contract covered so an
            # Agent-only task variable cannot leak into the legacy endpoint.
            self.assertEqual(submitted["idempotency_key"], submitted["task_id"])
            self.assertEqual(submitted["route"]["model"], "fake-wide-4k")
            self.assertGreaterEqual(submitted["project_revision"], 2)
            self.assertEqual(submitted["registered_node"]["id"], "result-node")
            self.assertNotIn("registered_canvas", submitted)
            task = self.wait_for_task(submitted["task_id"])

        self.assertEqual(task["status"], "succeeded", task)
        call = fake_generate.await_args
        self.assertTrue(callable(call.kwargs.get("progress_callback")))
        self.assertEqual([item.get("phase") for item in observed_progress], ["uploading", "provider_generating"])
        self.assertEqual(observed_progress[0].get("bytes_done"), 4)
        self.assertEqual(observed_progress[0].get("bytes_total"), 8)
        self.assertEqual(task.get("progress", {}).get("phase"), "completed")
        self.assertEqual(task.get("progress", {}).get("phase_index"), 6)
        self.assertEqual(task.get("progress", {}).get("phase_count"), 6)
        self.assertEqual(task["result"]["registered_revision"], submitted["project_revision"])
        self.assertEqual(task["result"]["final_node"]["id"], "result-node")
        self.assertEqual(call.args[1], "3840x1648")
        self.assertEqual(call.args[3], "fake-wide-4k")
        self.assertEqual(call.args[4][0]["asset_id"], reference["asset_id"])
        self.assertEqual(resolved_references, [self.store.media_record(project["id"], reference["asset_id"])["path"]])
        self.assertIsNone(main.PROJECT_MEDIA_ADAPTER_PROJECT.get())
        self.assertEqual(call.kwargs["image_parameters"], {
            "width": 3840, "height": 1648, "aspect_ratio": "21:9", "resolution": "4k", "media_type": "image",
            "output_format": "",
        })
        self.assertTrue(call.kwargs["preserve_model"])
        self.assertIn("后侧四分之三", call.args[0])

        opened = self.store.open_project(project["id"])["canvas"]
        node = next(node for node in opened["nodes"] if node["id"] == "result-node")
        self.assertEqual((node["x"], node["y"]), (420, 80))
        self.assertEqual(len(node["images"]), 1)
        generated_image = node["images"][0]
        self.assertEqual(
            set(generated_image) - {"output_id", "output_order"},
            {"asset_id", "kind", "name", "natural_w", "natural_h"},
        )
        self.assertRegex(generated_image["output_id"], r"^output-[a-f0-9]{32}$")
        self.assertEqual(generated_image["output_order"], 0)
        generated_asset = generated_image["asset_id"]
        self.assertTrue(Path(self.store.media_record(project["id"], generated_asset)["path"]).is_file())
        self.assertNotEqual(generated_asset, reference["asset_id"])

        history = opened["history"][-1]
        self.assertEqual(history["prompt"], request["prompt"])
        self.assertEqual(history["executed_prompt"], call.args[0])
        self.assertEqual(history["actual_provider_id"], "fake-http")
        self.assertEqual(history["actual_model"], "fake-wide-4k")
        self.assertEqual(history["params"]["size"], "3840x1648")
        self.assertEqual(history["params"]["width"], 3840)
        self.assertEqual(history["params"]["height"], 1648)
        self.assertEqual(history["params"]["aspect_ratio"], "21:9")
        self.assertEqual(history["params"]["resolution"], "4k")
        self.assertEqual(history["params"]["reference_count"], 1)
        self.assertEqual(history["params"]["media_type"], "image")
        self.assertEqual(history["angle_preset"], "rear-three-quarter")
        self.assertEqual(
            [
                {key: value for key, value in item.items() if key not in {"output_id", "output_order"}}
                for item in history["outputs"]
            ],
            # #224：输出项必须带 name（归档文件名）——星标素材面板先读生成历史，
            # 拿不到名字就只好把 64 位 asset_id 当文件名显示。
            [{"asset_id": generated_asset, "kind": "image", "name": "generated-1.png",
              "natural_w": 3, "natural_h": 2}],
        )
        self.assertEqual(history["outputs"][0]["output_id"], generated_image["output_id"])
        self.assertEqual(history["outputs"][0]["output_order"], 0)
        self.assertEqual(history["createdAt"], history["created_at"])
        self.assertGreater(history["createdAt"], 0)

    def test_image_generation_rejects_unsupported_aspect_ratio_with_400(self):
        """#112 / ADR 0006: 不支持的宽高比 → 400 + 指出不兼容参数，不静默吸附、不建任务。"""
        project = self.store.create_project("宽高比拒绝")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        task_ids_before = set(main.CANVAS_TASKS.keys())
        with patch.object(main, "load_api_providers", return_value=self.providers):
            response = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json={
                    "prompt": "宽高比拒绝",
                    "routing_mode": "auto",
                    "provider_id": FAKE_PROVIDER_ID,
                    "size": "1024x1024",
                    "width": None,
                    "height": None,
                    "aspect_ratio": "5:3",
                    "resolution": "1k",
                    "quality": "auto",
                    "n": 1,
                    "reference_asset_ids": [],
                    "media_type": "image",
                    "result_node_id": "result-node",
                    "angle_preset": "none",
                    "base_revision": 1,
                },
            )
        self.assertEqual(response.status_code, 400)
        detail = response.json().get("detail") or {}
        self.assertEqual(detail.get("code"), "no_compatible_image_model")
        self.assertIn("aspect_ratio", detail.get("incompatible_parameters", []))
        # 路由失败在任务创建之前：没有新任务、结果节点未被注册为生成中
        self.assertEqual(set(main.CANVAS_TASKS.keys()), task_ids_before)

    def test_generated_original_download_preserves_exact_provider_bytes_and_asset_identity(self):
        project = self.store.create_project("原件字节下载")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        provider_bytes = base64.b64decode(tiny_png_base64())
        provider_base64 = base64.b64encode(provider_bytes).decode("ascii")
        adapter = AsyncMock(return_value=(
            {"type": "b64", "value": provider_base64, "mime_type": "image/png"},
            {"data": [{"b64_json": provider_base64}], "id": "upstream-exact-bytes"},
        ))
        payload = {
            "prompt": "preserve exact bytes",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "size": "1024x1024",
            "aspect_ratio": "1:1",
            "resolution": "1k",
            "quality": "auto",
            "n": 1,
            "reference_asset_ids": [],
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
        }

        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            task = self.wait_for_task(submitted.json()["task_id"])

        item = task["result"]["image_items"][0]
        asset_id = item["asset_id"]
        outputs = task["result"]["history_record"]["outputs"]
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["asset_id"], asset_id)
        self.assertEqual(outputs[0]["kind"], "image")
        # T4 修复：Store 分配的 canonical 生成输出身份（output_id/output_order）必须回写给调用方，
        # 否则前端日志输出无 output_id、在画布历史里无法删除。
        self.assertTrue(outputs[0].get("output_id"), "T4: outputs must carry canonical output_id")
        self.assertIsNotNone(outputs[0].get("output_order"), "T4: outputs must carry output_order")
        media = self.client.get(f"/api/project-library/{project['id']}/media/{asset_id}")
        self.assertEqual(media.status_code, 200, media.text)
        self.assertEqual(media.content, provider_bytes)
        downloaded = self.client.get("/api/download-output", params={"url": item["url"], "name": "original.png"})
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        self.assertEqual(downloaded.content, provider_bytes)
        self.assertIn("original.png", downloaded.headers.get("content-disposition", ""))

    def test_running_task_exposes_current_stage_for_refresh_recovery(self):
        project = self.store.create_project("刷新恢复生成阶段")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "x": 80, "y": 60, "images": [], "pending": 1}}],
            base_revision=0,
        )
        reached_provider = threading.Event()
        release_provider = threading.Event()

        async def fake_generate_impl(*_args, **kwargs):
            progress_callback = kwargs["progress_callback"]
            progress_callback("provider_generating")
            reached_provider.set()
            await asyncio.to_thread(release_provider.wait, 2)
            return (
                {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
                {"data": [{"b64_json": tiny_png_base64()}], "id": "upstream-refresh"},
            )

        request = {
            "prompt": "刷新后继续显示阶段",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "size": "1024x1024",
            "width": 1024,
            "height": 1024,
            "aspect_ratio": "1:1",
            "resolution": "1k",
            "quality": "auto",
            "n": 1,
            "reference_asset_ids": [],
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
        }

        fake_generate = AsyncMock(side_effect=fake_generate_impl)
        try:
            with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", fake_generate):
                response = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=request)
                self.assertEqual(response.status_code, 202, response.text)
                task_id = response.json()["task_id"]
                self.assertTrue(reached_provider.wait(1), "generation never reached the provider stage")
                running = self.client.get(f"/api/canvas-image-tasks/{task_id}").json()
                self.assertEqual(running["status"], "running")
                self.assertEqual(running["progress"]["phase"], "provider_generating")
                self.assertEqual(running["progress"]["phase_index"], 3)
                self.assertEqual(running["progress"]["phase_count"], 6)
                self.assertGreaterEqual(running["progress"]["elapsed_ms"], 0)
                release_provider.set()
                completed = self.wait_for_task(task_id)
        finally:
            release_provider.set()

        self.assertEqual(completed["status"], "succeeded", completed)
        self.assertEqual(completed["progress"]["phase"], "completed")

    def test_cancelling_one_overlapping_project_task_leaves_the_other_running(self):
        project = self.store.create_project("并发取消隔离")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        reached = {"first": threading.Event(), "second": threading.Event()}
        released = {"first": threading.Event(), "second": threading.Event()}

        async def blocking_generate(prompt, *_args, **_kwargs):
            key = "first" if prompt == "first" else "second"
            reached[key].set()
            await asyncio.to_thread(released[key].wait, 2)
            return (
                {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
                {"data": [{"b64_json": tiny_png_base64()}], "id": f"upstream-{key}"},
            )

        def payload(prompt, revision):
            return {
                "prompt": prompt,
                "routing_mode": "auto",
                "provider_id": FAKE_PROVIDER_ID,
                "size": "1024x1024",
                "aspect_ratio": "1:1",
                "resolution": "1k",
                "quality": "auto",
                "n": 1,
                "reference_asset_ids": [],
                "media_type": "image",
                "result_node_id": "result-node",
                "base_revision": revision,
            }

        adapter = AsyncMock(side_effect=blocking_generate)
        try:
            with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
                first = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks",
                    json=payload("first", 1),
                )
                self.assertEqual(first.status_code, 202, first.text)
                # The first adapter dispatch advances the canvas after its 202 receipt.
                # This independent non-loop intent starts from a fresh canvas, not a stale retry.
                self.assertTrue(reached['first'].wait(2))
                opened = self.client.get(f"/api/project-library/{project['id']}").json()['canvas']
                second = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks",
                    json=payload("second", opened['revision']),
                )
                self.assertEqual(second.status_code, 202, second.text)
                first_id = first.json()["task_id"]
                second_id = second.json()["task_id"]
                self.assertNotEqual(first_id, second_id)
                self.assertTrue(reached["first"].wait(1), "first task never reached adapter")
                self.assertTrue(reached["second"].wait(1), "second task never reached adapter")

                cancelled = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks/{first_id}/cancel"
                )
                self.assertEqual(cancelled.status_code, 200, cancelled.text)
                self.assertEqual(cancelled.json()["task_id"], first_id)
                self.assertEqual(cancelled.json()["status"], "cancelled")
                self.assertEqual(self.client.get(f"/api/canvas-image-tasks/{first_id}").json()["status"], "cancelled")
                self.assertEqual(self.client.get(f"/api/canvas-image-tasks/{second_id}").json()["status"], "running")

                node = next(
                    item for item in self.store.open_project(project["id"])["canvas"]["nodes"]
                    if item["id"] == "result-node"
                )
                self.assertEqual([item["taskId"] for item in node["pendingTasks"]], [second_id])

                released["second"].set()
                completed = self.wait_for_task(second_id)
                self.assertEqual(completed["status"], "succeeded", completed)
                self.assertEqual(adapter.await_count, 2)
        finally:
            released["first"].set()
            released["second"].set()

        first_terminal = self.wait_for_task(first_id)
        self.assertEqual(first_terminal["status"], "cancelled", first_terminal)
        history_by_task = {
            item.get("task_id"): item
            for item in self.store.open_project(project["id"])["canvas"].get("history") or []
        }
        self.assertEqual(history_by_task[first_id]["status"], "cancelled")
        self.assertEqual(history_by_task[second_id]["status"], "succeeded")

    def test_cancel_returns_immediate_terminal_result_with_final_node_and_partial_outputs(self):
        """#237：停止后 POST/GET 必须立即携带终态快照（final_node + 已取消历史含 partial outputs），
        前端不用等 worker 下轮轮询即可清除节点「生成中」占位。"""
        project = self.store.create_project("取消即时终态快照")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        released = threading.Event()
        sibling_started = threading.Event()
        call_state = {"calls": 0}
        call_lock = threading.Lock()

        async def blocking_generate(prompt, *_args, **_kwargs):
            with call_lock:
                call_state["calls"] += 1
                is_first = call_state["calls"] == 1
            if not is_first:
                # Read the test's save revision after the sibling's pre-send checkpoint.
                sibling_started.set()
                await asyncio.to_thread(released.wait, 10)
            return ({"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"}, {"data": [{"b64_json": tiny_png_base64()}], "id": "upstream-stop"})

        adapter = AsyncMock(side_effect=blocking_generate)
        try:
            with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
                response = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks",
                    json={
                        "prompt": "stop snapshot",
                        "routing_mode": "auto",
                        "provider_id": FAKE_PROVIDER_ID,
                        "size": "1024x1024",
                        "aspect_ratio": "1:1",
                        "resolution": "1k",
                        "quality": "auto",
                        "n": 2,
                        "reference_asset_ids": [],
                        "media_type": "image",
                        "result_node_id": "result-node",
                        "base_revision": 1,
                    },
                )
                self.assertEqual(response.status_code, 202, response.text)
                task_id = response.json()["task_id"]

                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    node = next(
                        item for item in self.store.open_project(project["id"])["canvas"]["nodes"]
                        if item["id"] == "result-node"
                    )
                    if len(node.get("images") or []) >= 1:
                        break
                    time.sleep(0.02)
                ready_image, = node["images"]
                self.assertTrue(sibling_started.wait(3), 'the sibling must still be in the provider at save time')
                project_url = f"/api/project-library/{project['id']}"
                snapshot = self.client.get(project_url).json()['canvas']
                move = {'base_revision': snapshot['revision'],
                        'mutations': [{'op': 'upsert_node', 'node': {**response.json()['registered_node'], 'x': 42}}]}
                saved = self.client.patch(f'{project_url}/canvas', json=move)
                if saved.status_code == 409:
                    # The browser rebases an outstanding drag against the returned revision.
                    move['base_revision'] = saved.json()['detail']['canvas']['revision']
                    saved = self.client.patch(f'{project_url}/canvas', json=move)
                self.assertEqual(saved.status_code, 200, saved.text)

                cancelled = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks/{task_id}/cancel"
                )
                self.assertEqual(cancelled.status_code, 200, cancelled.text)
                body = cancelled.json()
                self.assertEqual(body["status"], "cancelled")
                result = body.get("result") or {}
                self.assertTrue(result.get("history_recorded"), f"cancel response result missing history: {result}")
                record = result.get("history_record") or {}
                self.assertEqual(record.get("status"), "cancelled")
                # 中性措辞：取消历史不允许带失败/错误语义字样。
                self.assertIn("取消", str(record.get("error") or ""))
                self.assertNotIn("失败", str(record.get("error") or ""))
                self.assertNotIn("错误", str(record.get("error") or ""))
                self.assertEqual([item['output_id'] for item in record['outputs']], [ready_image['output_id']])
                # 即时终态快照：final_node 让前端立即清除「生成中」占位，
                # 不必等 worker 线程结束或下一轮 GET 轮询。
                final_node = result.get("final_node")
                self.assertIsInstance(final_node, dict, f"cancel response result missing final_node: {result}")
                self.assertEqual(final_node["id"], "result-node")
                self.assertEqual(final_node['x'], 42)
                self.assertEqual([item['output_id'] for item in final_node['images']], [ready_image['output_id']])
                self.assertNotIn(task_id, [item.get("taskId") for item in final_node.get("pendingTasks") or []])
                self.assertFalse(final_node.get("running"))
                self.assertEqual(final_node.get("pending"), 0)

                # POST 返回后立即 GET：终态 + 历史 + final_node 已可查，不依赖 worker 下轮。
                immediate = self.client.get(f"/api/canvas-image-tasks/{task_id}").json()
                self.assertEqual(immediate["status"], "cancelled")
                immediate_result = immediate.get("result") or {}
                self.assertTrue(immediate_result.get("history_recorded"), f"immediate GET result missing history: {immediate_result}")
                self.assertIsInstance(immediate_result.get("final_node"), dict)
                self.assertEqual(len((immediate_result.get("history_record") or {}).get("outputs") or []), 1)
        finally:
            released.set()

        terminal = self.wait_for_task(task_id)
        self.assertEqual(terminal["status"], "cancelled", terminal)
        # 历史里只有一条取消终态记录（running 进度记录被同 id 合并），且保留 partial outputs。
        records = [
            item for item in self.store.open_project(project["id"])["canvas"].get("history") or []
            if str(item.get("task_id") or "") == task_id
        ]
        self.assertEqual(len(records), 1, records)
        self.assertEqual(records[0]["status"], "cancelled")
        self.assertEqual(len(records[0].get("outputs") or []), 1)
        self.assertNotIn("失败", str(records[0].get("error") or ""))

    def test_cancel_flush_exception_reconciles_to_a_durable_terminal_state(self):
        project = self.store.create_project("取消落盘异常")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        reached = threading.Event()
        released = threading.Event()

        async def blocking_generate(*_args, **_kwargs):
            reached.set()
            await asyncio.to_thread(released.wait, 2)
            return (
                {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
                {"data": [{"b64_json": tiny_png_base64()}]},
            )

        adapter = AsyncMock(side_effect=blocking_generate)
        try:
            with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
                submitted = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks",
                    json={
                        "prompt": "cancel despite flush failure",
                        "routing_mode": "auto",
                        "provider_id": FAKE_PROVIDER_ID,
                        "n": 1,
                        "media_type": "image",
                        "result_node_id": "result-node",
                        "base_revision": 1,
                    },
                )
                self.assertEqual(submitted.status_code, 202, submitted.text)
                task_id = submitted.json()["task_id"]
                self.assertTrue(reached.wait(1))
                original_store_call = main.project_store_call
                failed_flush = False

                def fail_flush_after_commit(method_name, *args, **kwargs):
                    nonlocal failed_flush
                    result = original_store_call(method_name, *args, **kwargs)
                    if method_name == "flush" and not failed_flush:
                        failed_flush = True
                        raise OSError("simulated cancel flush failure")
                    return result

                with patch.object(main, "project_store_call", side_effect=fail_flush_after_commit):
                    cancelled = self.client.post(
                        f"/api/project-library/{project['id']}/image-generation-tasks/{task_id}/cancel"
                    )
                self.assertEqual(cancelled.status_code, 200, cancelled.text)
                self.assertEqual(cancelled.json()["status"], "cancelled")
        finally:
            released.set()

        terminal = self.wait_for_task(task_id)
        self.assertEqual(terminal["status"], "cancelled", terminal)
        history = [item for item in self.store.open_project(project["id"])["canvas"]["history"] if item.get("task_id") == task_id]
        self.assertEqual([item["status"] for item in history], ["cancelled"])

    def test_cancel_broadcast_failure_does_not_hide_the_durable_cancelled_terminal(self):
        project = self.store.create_project("取消广播异常")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        reached = threading.Event()
        released = threading.Event()

        async def blocking_generate(*_args, **_kwargs):
            reached.set()
            await asyncio.to_thread(released.wait, 2)
            return (
                {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
                {"data": [{"b64_json": tiny_png_base64()}]},
            )

        try:
            with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", AsyncMock(side_effect=blocking_generate)):
                submitted = self.client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks",
                    json={
                        "prompt": "cancel despite websocket failure",
                        "routing_mode": "auto",
                        "provider_id": FAKE_PROVIDER_ID,
                        "n": 1,
                        "media_type": "image",
                        "result_node_id": "result-node",
                        "base_revision": 1,
                    },
                )
                self.assertEqual(submitted.status_code, 202, submitted.text)
                task_id = submitted.json()["task_id"]
                self.assertTrue(reached.wait(1))
                with patch.object(
                    api_project_library.manager,
                    "broadcast_canvas_updated",
                    AsyncMock(side_effect=RuntimeError("websocket unavailable")),
                ):
                    cancelled = self.client.post(
                        f"/api/project-library/{project['id']}/image-generation-tasks/{task_id}/cancel"
                    )
        finally:
            released.set()

        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        self.assertEqual(self.wait_for_task(task_id)["status"], "cancelled")
        history = [item for item in self.store.open_project(project["id"])["canvas"]["history"] if item.get("task_id") == task_id]
        self.assertEqual([item["status"] for item in history], ["cancelled"])

    def test_repeating_an_idempotent_submission_reuses_task_without_adapter_recall(self):
        project = self.store.create_project("重复提交不重复计费")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        payload = {
            "prompt": "one paid call",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "size": "1024x1024",
            "aspect_ratio": "1:1",
            "resolution": "1k",
            "quality": "auto",
            "n": 1,
            "reference_asset_ids": [],
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
            "idempotency_key": "browser-run-1",
        }
        adapter = AsyncMock(return_value=(
            {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
            {"data": [{"b64_json": tiny_png_base64()}], "id": "upstream-idempotent"},
        ))
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
            first = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )
            self.assertEqual(first.status_code, 202, first.text)
            first_id = first.json()["task_id"]
            self.assertEqual(self.wait_for_task(first_id)["status"], "succeeded")
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(first_id, None)
                main.PROJECT_IMAGE_GENERATION_FUTURES.pop(first_id, None)
            repeated = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )

        self.assertEqual(repeated.status_code, 202, repeated.text)
        self.assertEqual(repeated.json()["task_id"], first_id)
        self.assertEqual(repeated.json()["idempotency_key"], "browser-run-1")
        self.assertEqual(adapter.await_count, 1)

        # A replay resolves the durable identity before validating mutable
        # provider configuration, so disabling a provider cannot induce a
        # second paid call under a fresh key.
        with patch.object(main, "load_api_providers", return_value=[]), patch.object(main, "generate_ai_image", adapter):
            replayed_after_provider_change = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )
        self.assertEqual(replayed_after_provider_change.status_code, 202, replayed_after_provider_change.text)
        self.assertEqual(replayed_after_provider_change.json()["task_id"], first_id)
        self.assertEqual(adapter.await_count, 1)

    def test_same_idempotency_key_rejects_a_different_generation_request(self):
        project = self.store.create_project("幂等冲突")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "stable-node", "type": "smart-image", "images": [], "pending": 1}}],
            base_revision=0,
        )
        fake_generate = AsyncMock(return_value=(
            {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
            {"data": [{"b64_json": tiny_png_base64()}]},
        ))
        payload = {
            "prompt": "第一次请求",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "n": 1,
            "media_type": "image",
            "result_node_id": "stable-node",
            "base_revision": 1,
            "idempotency_key": "one-action-one-payload",
        }
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", fake_generate):
            first = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload)
            self.assertEqual(first.status_code, 202, first.text)
            self.assertEqual(self.wait_for_task(first.json()["task_id"])["status"], "succeeded")
            payload.update(prompt="被错误复用的不同请求", base_revision=self.store.open_project(project["id"])["canvas"]["revision"])
            conflict = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload)

        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["detail"]["code"], "image_generation_idempotency_conflict")
        self.assertEqual(fake_generate.await_count, 1)

    def setup_loop_image_submission(self, *, with_reference=False, request_changes=None):
        project_id = self.store.create_project("并行循环登记")['id']
        settings = {'engine': 'api', 'model': 'fake-square', 'provider_id': FAKE_PROVIDER_ID,
                    'ratio': 'square', 'resolution': '1k', 'count': 1, 'routingMode': 'manual'}
        source = {'id': 'source', 'type': 'smart-image', 'promptDraftHtml': 'original draft',
                  'promptDraftText': 'original draft', 'runSettings': settings}
        body = {
            'prompt': 'original draft', 'provider_id': FAKE_PROVIDER_ID, 'model': 'fake-square',
            'routing_mode': 'manual', 'n': 1, 'size': '1024x1024', 'width': 1024, 'height': 1024,
            'aspect_ratio': '1:1', 'resolution': '1k', 'result_node_id': 'slot',
            'base_revision': 1, 'idempotency_key': 'loop-round-1', 'run_id': 'test-round-1',
            'loop_intent': {'run_settings': settings, 'prompt_html': 'original draft', 'english': False},
        }
        if with_reference:
            asset = self.store.import_media(project_id, base64.b64decode(tiny_png_base64()), 'base.png', 'image/png')
            source['manualInputRefs'] = [{'asset_id': asset['asset_id'], 'kind': 'image', 'agentRefRole': 'base_image'}]
            settings.update(model='fake-wide-4k', ratio='ultrawide', resolution='4k')
            body.update(model='fake-wide-4k', size='3840x1648', width=3840, height=1648,
                        aspect_ratio='21:9', resolution='4k', reference_asset_ids=[asset['asset_id']],
                        reference_roles=['base_image'])
        body.update(request_changes or {})
        canvas_url = f'/api/project-library/{project_id}/canvas'
        task_url = f'/api/project-library/{project_id}/image-generation-tasks'
        nodes = [source, {'id': 'loop', 'type': 'smart-loop'}, {'id': 'other', 'type': 'prompt', 'text': 'before'},
                 {'id': 'slot', 'type': 'smart-image', 'sourceNodeId': 'source', 'loopSourceId': 'loop',
                  'loopRootId': 'source', 'loopRoundIndex': 1, 'loopSlotIndex': 0,
                  'generationSubmissions': [{'idempotencyKey': body['idempotency_key'], 'requestPayload': body}]}]
        response = self.client.patch(canvas_url, json={
            'base_revision': 0, 'mutations': [
                *({'op': 'upsert_node', 'node': node} for node in nodes),
                {'op': 'upsert_edge', 'edge': {'id': 'loop-source', 'from': 'loop', 'to': 'source', 'kind': 'input'}},
            ],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['revision'], body['base_revision'])
        return canvas_url, task_url, body, source

    def loop_image_external_edit(self, url, revision, *mutations):
        writer = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        try:
            response = writer.patch(url, json={'base_revision': revision, 'mutations': list(mutations)})
        finally:
            writer.close()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreater(response.json()['revision'], revision)
        return response.json()['revision']

    def test_574_stale_canvas_patch_cannot_restore_receipted_submission(self):
        project_id = self.store.create_project('收据取代提交标记')['id']
        project_url = f'/api/project-library/{project_id}'
        canvas_url = f'{project_url}/canvas'
        task_url = f'{project_url}/image-generation-tasks'
        key = 'browser-marker-receipt'
        body = {
            'prompt': 'one paid call', 'provider_id': FAKE_PROVIDER_ID, 'model': 'fake-square',
            'routing_mode': 'manual', 'n': 1, 'size': '1024x1024', 'aspect_ratio': '1:1',
            'resolution': '1k', 'result_node_id': 'slot', 'base_revision': 1, 'idempotency_key': key,
        }
        marker = {'idempotencyKey': key, 'requestPayload': body}
        unknown = {'idempotencyKey': 'not-yet-receipted'}
        stale_node = {'id': 'slot', 'type': 'smart-image', 'pending': 2,
                      'generationSubmissions': [marker, unknown]}
        other_node = {'id': 'other', 'type': 'smart-image', 'generationSubmissions': [marker]}
        stale_upsert = {'op': 'upsert_node', 'node': stale_node}
        self.loop_image_external_edit(canvas_url, 0, stale_upsert, {'op': 'upsert_node', 'node': other_node})

        def canvas():
            response = self.client.get(project_url)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['canvas']

        def node(snapshot, node_id='slot'):
            return next(item for item in snapshot['nodes'] if item['id'] == node_id)

        canvas_path = self.store_root / project_id / 'canvas.json'
        entered = threading.Event()
        released = threading.Event()

        async def blocking_generate(*_args, **_kwargs):
            entered.set()
            self.assertTrue(await asyncio.to_thread(released.wait, 15))
            png = tiny_png_base64()
            return ({'type': 'b64', 'value': png, 'mime_type': 'image/png'}, {'data': [{'b64_json': png}]})

        adapter = AsyncMock(side_effect=blocking_generate)
        with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
            submitted = self.client.post(task_url, json=body)
            self.assertEqual(submitted.status_code, 202, submitted.text)
            receipt = submitted.json()
            task_id = receipt['task_id']
            try:
                registered = json.loads(canvas_path.read_text(encoding='utf-8'))
                rejected = self.client.patch(canvas_url, json={'base_revision': 1, 'mutations': [stale_upsert]})
                self.assertEqual(rejected.status_code, 409, rejected.text)
                self.assertTrue(entered.wait(5))
                forged = {'id': 'forged', 'type': 'online-image', 'status': 'succeeded',
                          'task_id': 'project_img_forged', 'result_node_id': 'slot',
                          'idempotency_key': unknown['idempotencyKey']}
                self.loop_image_external_edit(
                    canvas_url, canvas()['revision'],
                    {'op': 'set_canvas_meta', 'history': [forged]}, stale_upsert,
                    {'op': 'upsert_node', 'node': other_node},
                )
                pending = canvas()
                self.assertEqual(node(pending)['generationSubmissions'], [unknown])
                self.assertNotIn('forged', [row.get('id') for row in pending['history']])
                self.assertEqual(node(pending, 'other')['generationSubmissions'], [marker])
                for snapshot in (registered, pending):
                    self.assertEqual([task['taskId'] for task in node(snapshot)['pendingTasks']], [task_id])
                    self.assertEqual(node(snapshot)['generationSubmissions'], [unknown])
                self.assertEqual(receipt['registered_node']['generationSubmissions'], [unknown])
            finally:
                released.set()
                self.assertEqual(self.wait_for_task(task_id)['status'], 'succeeded')

            finished = canvas()
            self.assertEqual([(row['status'], row['idempotency_key']) for row in finished['history']
                              if row.get('task_id') == task_id], [('succeeded', key)])
            self.loop_image_external_edit(canvas_url, finished['revision'], {
                'op': 'upsert_node',
                'node': {**node(finished), 'pending': 1, 'running': True, 'queued': True,
                         'generationSubmissions': [marker]},
            })
            reloaded = canvas()
            self.assertNotIn('generationSubmissions', node(reloaded))
            self.assertNotIn('pendingTasks', node(reloaded))
            self.assertEqual(node(reloaded)['pending'], 0)
            self.assertFalse(node(reloaded)['running'])
            self.assertFalse(node(reloaded).get('queued'))

            # Recreate the legacy on-disk shape with a real terminal receipt but a leftover marker.
            self.store.flush(project_id)
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(task_id, None)
            for remaining in ([unknown], []):
                with self.subTest(unknown_marker=bool(remaining)):
                    legacy_canvas = json.loads(canvas_path.read_text(encoding='utf-8'))
                    markers = [marker, *remaining]
                    node(legacy_canvas).update(pending=len(markers), running=True, queued=True, generationSubmissions=markers)
                    canvas_path.write_text(json.dumps(legacy_canvas), encoding='utf-8')
                    legacy_store = ProjectStore(self.store_root, snapshot_delay=0)
                    try:
                        with patch.object(main, 'FIREFLY_PROJECT_STORE', legacy_store):
                            mismatch = self.client.post(task_url, json={**body, 'prompt': 'different request'})
                            self.assertEqual(mismatch.status_code, 409, mismatch.text)
                            self.assertEqual(node(canvas())['generationSubmissions'], markers)
                            replay = self.client.post(task_url, json=body)
                            self.assertEqual(replay.status_code, 202, replay.text)
                            self.assertEqual(replay.json()['task_id'], task_id)
                            self.assertEqual(replay.json()['registered_node'].get('generationSubmissions', []), remaining)
                            again = self.client.post(task_url, json=body)
                            self.assertEqual(again.status_code, 202, again.text)
                            self.assertEqual(again.json()['project_revision'], replay.json()['project_revision'])
                            self.assertEqual(node(canvas(), 'other')['generationSubmissions'], [marker])
                            persisted = node(json.loads(canvas_path.read_text(encoding='utf-8')))
                            self.assertEqual(persisted.get('generationSubmissions', []), remaining)
                            self.assertEqual(persisted['pending'], len(remaining))
                            self.assertNotIn('pendingTasks', persisted)
                            if not remaining:
                                self.assertNotIn('generationSubmissions', persisted)
                                self.assertFalse(persisted['running'])
                                self.assertFalse(persisted.get('queued'))
                    finally:
                        legacy_store.close()
        self.assertEqual(adapter.await_count, 1)

    def test_574_stale_loop_prompt_edit_conflicts_without_provider_work(self):
        canvas_url, task_url, body, source = self.setup_loop_image_submission()
        self.loop_image_external_edit(canvas_url, body['base_revision'], {'op': 'upsert_node',
            'node': {**source, 'promptDraftHtml': 'external edit', 'promptDraftText': 'external edit'}})
        adapter = AsyncMock(side_effect=AssertionError('must not submit stale prompt'))
        with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
            response = self.client.post(task_url, json=body)
            if response.status_code == 202:
                self.wait_for_task(response.json()['task_id'])
        self.assertEqual((response.status_code, adapter.await_count), (409, 0), response.text)

    def test_574_stale_unrelated_edit_allows_registration_and_keeps_original_receipt(self):
        canvas_url, task_url, body, source = self.setup_loop_image_submission()
        self.loop_image_external_edit(canvas_url, body['base_revision'],
            {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'prompt', 'text': 'unrelated edit'}})
        adapter = AsyncMock(return_value=(
            {'type': 'b64', 'value': tiny_png_base64(), 'mime_type': 'image/png'},
            {'data': [{'b64_json': tiny_png_base64()}]},
        ))
        with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
            first = self.client.post(task_url, json=body)
            self.assertEqual(first.status_code, 202, first.text)
            task_id = first.json()['task_id']
            self.assertEqual(self.wait_for_task(task_id)['status'], 'succeeded')
            latest = self.client.get(canvas_url.removesuffix('/canvas')).json()['canvas']['revision']
            self.loop_image_external_edit(canvas_url, latest,
                {'op': 'upsert_node', 'node': {**source, 'promptDraftHtml': 'later edit', 'promptDraftText': 'later edit'}})
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(task_id, None)
            replay = self.client.post(task_url, json=body)
            conflict = self.client.post(task_url, json={**body, 'prompt': 'different request'})
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertEqual(replay.json()['task_id'], task_id)
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()['detail']['code'], 'image_generation_idempotency_conflict')
        self.assertEqual(adapter.await_count, 1)

    def test_574_stale_reference_assets_and_roles_must_match_current_canvas(self):
        for change in ('asset', 'role', 'unrelated'):
            with self.subTest(change=change):
                canvas_url, task_url, body, source = self.setup_loop_image_submission(with_reference=True)
                ref, = source['manualInputRefs']
                changed_node = source
                if change == 'asset':
                    project_id = canvas_url.split('/')[-2]
                    asset = self.store.import_media(project_id, base64.b64decode(tiny_png_base64((2, 3, 4))), 'new.png', 'image/png')
                    changed_node = {**source, 'manualInputRefs': [{**ref, 'asset_id': asset['asset_id']}]}
                elif change == 'role':
                    changed_node = {**source, 'manualInputRefs': [{**ref, 'agentRefRole': 'mask'}]}
                else:
                    changed_node = {**source, 'x': 42}
                self.loop_image_external_edit(canvas_url, body['base_revision'], {'op': 'upsert_node', 'node': changed_node})
                adapter = AsyncMock(return_value=({
                    'type': 'b64', 'value': tiny_png_base64(), 'mime_type': 'image/png',
                }, {'data': [{'b64_json': tiny_png_base64()}]}))
                with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
                    response = self.client.post(task_url, json=body)
                    if response.status_code == 202:
                        self.assertEqual(self.wait_for_task(response.json()['task_id'])['status'], 'succeeded')
                self.assertEqual((response.status_code, adapter.await_count), (202, 1) if change == 'unrelated' else (409, 0), response.text)

    def test_574_current_revision_does_not_bypass_loop_proof_after_rebase(self):
        canvas_url, task_url, body, source = self.setup_loop_image_submission()
        latest = self.loop_image_external_edit(canvas_url, body['base_revision'], {'op': 'upsert_node', 'node': {
            **source, 'runSettings': {**source['runSettings'], 'count': 3},
        }})
        adapter = AsyncMock(side_effect=AssertionError('must not submit with stale source settings'))
        with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
            response = self.client.post(task_url, json={**body, 'base_revision': latest})
        self.assertEqual((response.status_code, adapter.await_count), (409, 0), response.text)

    def test_574_fresh_non_loop_cas_remains_supported_without_proof(self):
        canvas_url, task_url, body, _ = self.setup_loop_image_submission()
        body.pop('loop_intent')
        body['result_node_id'] = 'source'
        latest = self.loop_image_external_edit(canvas_url, body['base_revision'],
            {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'prompt', 'text': 'unrelated edit'}})
        adapter = AsyncMock(return_value=({
            'type': 'b64', 'value': tiny_png_base64(), 'mime_type': 'image/png',
        }, {'data': [{'b64_json': tiny_png_base64()}]}))
        with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
            stale = self.client.post(task_url, json=body)
            self.assertEqual((stale.status_code, adapter.await_count), (409, 0), stale.text)
            fresh = self.client.post(task_url, json={**body, 'base_revision': latest})
            self.assertEqual(fresh.status_code, 202, fresh.text)
            self.assertEqual(self.wait_for_task(fresh.json()['task_id'])['status'], 'succeeded')
        self.assertEqual(adapter.await_count, 1)

    def test_574_loop_request_must_be_bound_and_match_execution_settings(self):
        for changes in ({'n': 2}, {'base_revision': 99}, {'run_id': 'different-marker-binding'}):
            with self.subTest(changes=changes):
                _, task_url, body, _ = self.setup_loop_image_submission(request_changes=changes if 'n' in changes else None)
                adapter = AsyncMock(side_effect=AssertionError('must not submit unproven request'))
                with patch.object(main, 'load_api_providers', return_value=self.providers), patch.object(main, 'generate_ai_image', adapter):
                    response = self.client.post(task_url, json={**body, **changes})
                self.assertEqual((response.status_code, adapter.await_count), (409, 0), response.text)

    def test_concurrent_reservations_with_the_same_key_keep_one_task_identity(self):
        project = self.store.create_project("并发幂等预留")
        payload = main.ProjectImageGenerationRequest(
            prompt="同一次点击",
            routing_mode="auto",
            n=1,
            media_type="image",
            result_node_id="same-node",
            base_revision=0,
            idempotency_key="concurrent-action",
        )
        route = SimpleNamespace(provider_id="fake-http", model="fake-square", to_dict=lambda: {"provider_id": "fake-http", "model": "fake-square"})
        task_ids = ["concurrent-task-a", "concurrent-task-b"]

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda task_id: main.reserve_project_image_task(project["id"], task_id, payload, route), task_ids))

        with main.CANVAS_TASK_LOCK:
            reserved = [
                task for task in main.CANVAS_TASKS.values()
                if task.get("project_id") == project["id"] and task.get("idempotency_key") == "concurrent-action"
            ]
        self.assertEqual(len(reserved), 1)
        self.assertEqual(sum(result is None for result in results), 1)
        self.assertEqual({result["id"] for result in results if result is not None}, {reserved[0]["id"]})
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(reserved[0]["id"], None)

    def test_registration_flush_failure_terminates_the_reserved_task_without_a_ghost_pending(self):
        project = self.store.create_project("注册失败补偿")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        payload = {
            "prompt": "must not invoke provider",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "n": 1,
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
            "idempotency_key": "registration-failure",
        }
        adapter = AsyncMock(side_effect=AssertionError("adapter must not run before durable registration"))
        original_store_call = main.project_store_call
        flush_calls = 0

        def fail_first_flush(method_name, *args, **kwargs):
            nonlocal flush_calls
            result = original_store_call(method_name, *args, **kwargs)
            if method_name == "flush":
                flush_calls += 1
                if flush_calls == 1:
                    raise OSError("simulated registration flush failure")
            return result

        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(main, "project_store_call", side_effect=fail_first_flush):
            with self.assertRaisesRegex(OSError, "registration flush failure"):
                self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload)

        self.assertEqual(adapter.await_count, 0)
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertNotIn("pendingTasks", node)
        records = [item for item in canvas["history"] if item.get("idempotency_key") == "registration-failure"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "failed")
        self.assertEqual(records[0]["termination_reason"], "registration_failed")

    def test_executor_submission_failure_terminates_registration_without_a_ghost_task(self):
        project = self.store.create_project("调度失败补偿")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        payload = {
            "prompt": "must not invoke provider when scheduling fails",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "n": 1,
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
            "idempotency_key": "executor-failure",
        }
        adapter = AsyncMock(side_effect=AssertionError("adapter must not run when scheduling fails"))
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(
            api_project_library,
            "ensure_project_image_generation_executor",
            side_effect=RuntimeError("executor unavailable"),
        ):
            failed = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )

        self.assertEqual(failed.status_code, 503, failed.text)
        task_id = failed.json()["detail"]["task_id"]
        self.assertEqual(failed.json()["detail"]["code"], "image_generation_scheduling_failed")
        self.assertEqual(adapter.await_count, 0)
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertNotIn("pendingTasks", node)
        records = [item for item in canvas["history"] if item.get("task_id") == task_id]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "failed")
        self.assertEqual(records[0]["termination_reason"], "scheduling_failed")

        # Replaying the same key returns the same explicit failed identity and
        # cannot turn the uncompensated reservation back into a queued ghost.
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
            replayed = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )
        self.assertEqual(replayed.status_code, 202, replayed.text)
        self.assertEqual(replayed.json()["task_id"], task_id)
        self.assertEqual(replayed.json()["status"], "failed")
        self.assertEqual(adapter.await_count, 0)

    def test_failure_broadcast_exception_keeps_the_durable_failure_result_queryable(self):
        project = self.store.create_project("失败终态广播异常")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        adapter = AsyncMock(side_effect=RuntimeError("provider rejected request"))
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(
            api_project_library.manager,
            "broadcast_canvas_updated",
            AsyncMock(side_effect=RuntimeError("websocket unavailable")),
        ):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json={
                    "prompt": "failure survives broadcast outage",
                    "routing_mode": "auto",
                    "provider_id": FAKE_PROVIDER_ID,
                    "n": 1,
                    "media_type": "image",
                    "result_node_id": "result-node",
                    "base_revision": 1,
                },
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            terminal = self.wait_for_task(submitted.json()["task_id"])

        self.assertEqual(terminal["status"], "failed", terminal)
        self.assertTrue(terminal["result"]["history_recorded"])
        self.assertEqual(terminal["result"]["history_record"]["status"], "failed")
        self.assertEqual(terminal["result"]["history_record"]["error"], "provider rejected request")
        self.assertEqual(terminal["result"]["history_record"]["progress"]["phase"], "provider_generating")
        self.assertTrue(terminal["result"]["history_record"]["progress"]["failed"])

    def test_failure_commit_exception_reconciles_the_durable_history_into_memory(self):
        project = self.store.create_project("失败提交结果未知")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        original_commit = self.store.fail_image_generation

        def commit_then_raise(*args, **kwargs):
            original_commit(*args, **kwargs)
            raise OSError("simulated failure after failed history commit")

        adapter = AsyncMock(side_effect=RuntimeError("provider rejected request"))
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(
            self.store,
            "fail_image_generation",
            side_effect=commit_then_raise,
        ):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json={
                    "prompt": "reconcile failed commit",
                    "routing_mode": "auto",
                    "provider_id": FAKE_PROVIDER_ID,
                    "n": 1,
                    "media_type": "image",
                    "result_node_id": "result-node",
                    "base_revision": 1,
                },
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            terminal = self.wait_for_task(submitted.json()["task_id"])

        self.assertEqual(terminal["status"], "failed", terminal)
        self.assertTrue(terminal["result"]["history_recorded"])
        self.assertEqual(terminal["result"]["history_record"]["status"], "failed")
        records = [
            item
            for item in self.store.open_project(project["id"])["canvas"]["history"]
            if item.get("task_id") == submitted.json()["task_id"]
        ]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["error"], "provider rejected request")

    def test_lifespan_shutdown_stops_active_generation_before_store_close(self):
        project = self.store.create_project("真实生命周期关闭")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        started = threading.Event()
        stopped = threading.Event()

        async def blocking_generate(*_args, **_kwargs):
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()

        adapter = AsyncMock(side_effect=blocking_generate)
        task_id = ""
        started_shutdown = 0.0
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
            with TestClient(main.app, base_url="http://127.0.0.1", headers={"origin": "http://127.0.0.1"}) as lifespan_client:
                submitted = lifespan_client.post(
                    f"/api/project-library/{project['id']}/image-generation-tasks",
                    json={
                        "prompt": "shutdown must cancel",
                        "routing_mode": "auto",
                        "provider_id": FAKE_PROVIDER_ID,
                        "n": 1,
                        "media_type": "image",
                        "result_node_id": "result-node",
                        "base_revision": 1,
                    },
                )
                self.assertEqual(submitted.status_code, 202, submitted.text)
                task_id = submitted.json()["task_id"]
                self.assertTrue(started.wait(2))
                started_shutdown = time.monotonic()

        self.assertTrue(stopped.wait(2), "shutdown must cancel and await the active adapter task")
        self.assertLess(time.monotonic() - started_shutdown, 5)
        self.store = ProjectStore(self.store_root, snapshot_delay=0)
        main.FIREFLY_PROJECT_STORE = self.store
        canvas = self.store.open_project(project["id"])["canvas"]
        records = [item for item in canvas["history"] if item.get("task_id") == task_id]
        self.assertEqual(records, [])
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertEqual(node["pendingTasks"][0]["provider_task"]["slots"], {"0": {"dispatching": True}})
        self.assertEqual(adapter.await_count, 1)
        time.sleep(0.1)
        self.assertFalse(any(item.get("status") == "succeeded" for item in self.store.open_project(project["id"])["canvas"]["history"] if item.get("task_id") == task_id))

    def test_success_commit_exception_reconciles_to_succeeded_without_retry_or_orphan_cleanup(self):
        project = self.store.create_project("成功提交后异常恢复")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        original_store_call = main.project_store_call
        raised_after_success = False

        def raise_after_success_commit(method_name, *args, **kwargs):
            nonlocal raised_after_success
            result = original_store_call(method_name, *args, **kwargs)
            if method_name == "complete_image_generation" and not raised_after_success:
                raised_after_success = True
                raise OSError("simulated exception after success commit")
            return result

        adapter = AsyncMock(return_value=(
            {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
            {"data": [{"b64_json": tiny_png_base64()}]},
        ))
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(
            main,
            "project_store_call",
            side_effect=raise_after_success_commit,
        ):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json={
                    "prompt": "success remains success",
                    "routing_mode": "auto",
                    "provider_id": FAKE_PROVIDER_ID,
                    "n": 1,
                    "media_type": "image",
                    "result_node_id": "result-node",
                    "base_revision": 1,
                },
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            terminal = self.wait_for_task(submitted.json()["task_id"])

        self.assertEqual(terminal["status"], "succeeded", terminal)
        self.assertEqual(terminal["error"], "")
        self.assertTrue(terminal["result"]["history_recorded"])
        self.assertEqual(terminal["result"]["history_record"]["status"], "succeeded")
        self.assertEqual(adapter.await_count, 1)
        canvas = self.store.open_project(project["id"])["canvas"]
        records = [item for item in canvas["history"] if item.get("task_id") == submitted.json()["task_id"]]
        self.assertEqual([item["status"] for item in records], ["succeeded"])
        self.assertEqual(len(self.store.list_media(project["id"])), 1)
        with main.CANVAS_TASK_LOCK:
            self.assertFalse(main.PROJECT_IMAGE_GENERATION_ORPHANS.get(project["id"]))
        retry = self.client.post(
            f"/api/project-library/{project['id']}/image-generation-tasks/{submitted.json()['task_id']}/retry"
        )
        self.assertEqual(retry.status_code, 409, retry.text)

    def test_complete_race_reconciles_to_durable_cancelled_and_cannot_retry(self):
        project = self.store.create_project("取消终态赢得提交竞争")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        original_store_call = main.project_store_call
        cancelled_in_store = False

        def cancel_when_completion_commits(method_name, *args, **kwargs):
            nonlocal cancelled_in_store
            if method_name == "complete_image_generation" and not cancelled_in_store:
                cancelled_in_store = True
                project_id, result_node_id, _items, history_record = args[:4]
                task_id = kwargs["task_id"]
                original_store_call(
                    "cancel_image_generation",
                    project_id,
                    result_node_id,
                    task_id,
                    {
                        "id": f"cancel-{task_id}",
                        "task_id": task_id,
                        "idempotency_key": history_record.get("idempotency_key"),
                        "status": "cancelled",
                        "error": "cancel won the durable CAS",
                        "request_payload": history_record.get("request_payload"),
                    },
                )
                raise OSError("completion lost the durable terminal race")
            return original_store_call(method_name, *args, **kwargs)

        adapter = AsyncMock(return_value=(
            {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
            {"data": [{"b64_json": tiny_png_base64()}]},
        ))
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(
            main,
            "project_store_call",
            side_effect=cancel_when_completion_commits,
        ):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json={
                    "prompt": "cancelled remains cancelled",
                    "routing_mode": "auto",
                    "provider_id": FAKE_PROVIDER_ID,
                    "n": 1,
                    "media_type": "image",
                    "result_node_id": "result-node",
                    "base_revision": 1,
                },
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            terminal = self.wait_for_task(submitted.json()["task_id"])

        self.assertEqual(terminal["status"], "cancelled", terminal)
        self.assertEqual(terminal["result"]["history_record"]["status"], "cancelled")
        records = [item for item in self.store.open_project(project["id"])["canvas"]["history"] if item.get("task_id") == submitted.json()["task_id"]]
        self.assertEqual([item["status"] for item in records], ["cancelled"])
        self.assertEqual(self.store.list_media(project["id"]), [])
        retry = self.client.post(
            f"/api/project-library/{project['id']}/image-generation-tasks/{submitted.json()['task_id']}/retry"
        )
        self.assertEqual(retry.status_code, 409, retry.text)

    def test_post_commit_flush_failure_does_not_rewrite_success_as_failure(self):
        project = self.store.create_project("成功终态不被副作用改写")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        adapter = AsyncMock(return_value=(
            {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
            {"data": [{"b64_json": tiny_png_base64()}]},
        ))
        original_store_call = main.project_store_call
        faults = threading.Event()

        def fail_completion_flush(method_name, *args, **kwargs):
            if method_name == "flush" and any(h.get("status") == "succeeded"
                    for h in self.store.open_project(project["id"])["canvas"]["history"]):
                faults.set()
                raise OSError("simulated post-commit flush failure")
            return original_store_call(method_name, *args, **kwargs)

        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter), patch.object(main, "project_store_call", side_effect=fail_completion_flush):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json={
                    "prompt": "paid success",
                    "routing_mode": "auto",
                    "provider_id": FAKE_PROVIDER_ID,
                    "n": 1,
                    "media_type": "image",
                    "result_node_id": "result-node",
                    "base_revision": 1,
                },
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            terminal = self.wait_for_task(submitted.json()["task_id"])

            self.assertTrue(faults.wait(2), "post-commit flush was not reached")

        self.assertEqual(terminal["status"], "succeeded", terminal)
        records = [item for item in self.store.open_project(project["id"])["canvas"]["history"] if item.get("task_id") == submitted.json()["task_id"]]
        self.assertEqual([item["status"] for item in records], ["succeeded"])

    def test_restart_explicitly_terminates_durable_pending_task_without_adapter_recall(self):
        project = self.store.create_project("重启终止未知任务")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        task_id = "project_img_restart_pending"
        request_payload = {
            "prompt": "must not recall provider",
            "routing_mode": "auto",
            "provider_id": "",
            "model": "",
            "size": "1024x1024",
            "width": None,
            "height": None,
            "aspect_ratio": "1:1",
            "resolution": "1k",
            "quality": "auto",
            "n": 1,
            "reference_asset_ids": [],
            "media_type": "image",
            "result_node_id": "result-node",
            "angle_preset": "none",
            "base_revision": 1,
            "idempotency_key": "restart-request-1",
        }
        self.store.begin_image_generation(
            project["id"],
            "result-node",
            {
                "taskId": task_id,
                "kind": "image",
                "count": 1,
                "providerId": "fake-http",
                "model": "fake-square",
                "idempotencyKey": "restart-request-1",
                "requestPayload": request_payload,
                "route": {"provider_id": "fake-http", "provider_name": "假在线服务", "model": "fake-square"},
            },
            base_revision=1,
        )
        self.store.flush(project["id"])
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(task_id, None)
            main.PROJECT_IMAGE_GENERATION_FUTURES.pop(task_id, None)
        # Reconstruct the store from disk as a real process restart would; the
        # recovery path must not depend on the old store's in-memory project.
        self.store.close()
        self.store = ProjectStore(self.store_root, snapshot_delay=0)
        main.FIREFLY_PROJECT_STORE = self.store
        adapter = AsyncMock(side_effect=AssertionError("adapter must not be recalled after restart"))

        task_url = f"/api/project-library/{project['id']}/image-generation-tasks/{task_id}"
        with patch.object(main, "generate_ai_image", adapter):
            with ThreadPoolExecutor(max_workers=2) as executor:
                recovered_responses = list(executor.map(lambda _index: self.client.get(task_url), range(2)))

        for recovered in recovered_responses:
            self.assertEqual(recovered.status_code, 200, recovered.text)
            self.assertEqual(recovered.json()["task_id"], task_id)
            self.assertEqual(recovered.json()["status"], "failed")
            self.assertIn("避免重复计费", recovered.json()["error"])
        self.assertEqual(adapter.await_count, 0)
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertNotIn("pendingTasks", node)
        task_history = [item for item in canvas["history"] if item.get("task_id") == task_id]
        self.assertEqual(len(task_history), 1)
        self.assertEqual(task_history[0]["status"], "failed")
        self.assertEqual(task_history[0]["termination_reason"], "service_restart_unknown")

    def test_terminal_history_repairs_a_stale_pending_canvas_after_commit_interruption(self):
        project = self.store.create_project("终态日志修复 pending")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        task_id = "project_img_interrupted_commit"
        request_payload = {
            "prompt": "paid result survives",
            "routing_mode": "auto",
            "n": 1,
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
            "idempotency_key": "interrupted-commit",
        }
        self.store.begin_image_generation(
            project["id"],
            "result-node",
            {"taskId": task_id, "kind": "image", "count": 1, "idempotencyKey": "interrupted-commit", "requestPayload": request_payload},
            base_revision=1,
        )
        media = self.store.import_media(project["id"], base64.b64decode(tiny_png_base64()), "paid.png", "image/png")
        history = {
            "id": "generation-interrupted",
            "task_id": task_id,
            "idempotency_key": "interrupted-commit",
            "type": "online-image",
            "status": "succeeded",
            "prompt": "paid result survives",
            "request_payload": request_payload,
            "outputs": [{"asset_id": media["asset_id"], "kind": "image"}],
            "result_node_id": "result-node",
        }
        with patch.object(self.store, "_commit_generation_canvas", side_effect=RuntimeError("simulated crash after history persistence")):
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                self.store.complete_image_generation(
                    project["id"],
                    "result-node",
                    [{"asset_id": media["asset_id"], "kind": "image"}],
                    history,
                    task_id=task_id,
                    require_pending=True,
                )

        recovered = self.client.get(f"/api/project-library/{project['id']}/image-generation-tasks/{task_id}")
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["status"], "succeeded")
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertEqual(
            [
                {key: value for key, value in item.items() if key not in {"output_id", "output_order"}}
                for item in node["images"]
            ],
            [{"asset_id": media["asset_id"], "kind": "image"}],
        )
        self.assertRegex(node["images"][0]["output_id"], r"^output-[a-f0-9]{32}$")
        self.assertEqual(node["images"][0]["output_order"], 0)
        terminal_history = next(item for item in canvas["history"] if item.get("task_id") == task_id)
        self.assertEqual(terminal_history["outputs"][0]["output_id"], node["images"][0]["output_id"])
        self.assertNotIn("pendingTasks", node)
        self.assertEqual(len([item for item in canvas["history"] if item.get("task_id") == task_id]), 1)

    def test_727_ready_candidate_survives_canvas_save_and_timeout(self):
        project_id = self.store.create_project('Offline two-candidate timeout')['id']
        endpoint = f'/api/project-library/{project_id}'
        task_endpoint = f'{endpoint}/image-generation-tasks'
        node_id = 'result-727'
        calls = []

        def read_canvas():
            response = self.client.get(endpoint)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['canvas']

        def result_node(canvas):
            return next(node for node in canvas['nodes'] if node['id'] == node_id)

        async def fake_provider(*_args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                kwargs['progress_callback']('provider_generating')
                await asyncio.Event().wait()
            return {'type': 'b64', 'value': tiny_png_base64(), 'mime_type': 'image/png'}, {'id': 'offline-727'}

        def observe_task(task_id, condition):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                response = self.client.get(f'{task_endpoint}/{task_id}?recover=0')
                self.assertEqual(response.status_code, 200, response.text)
                task = response.json()
                if condition(task):
                    return task
                time.sleep(0.02)
            self.fail(f'project image task did not reach expected state: {task}')

        self.store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {
            'id': node_id, 'type': 'smart-image', 'images': [], 'x': 0, 'y': 0,
        }}], base_revision=0)
        with (patch.object(main, 'load_api_providers', return_value=self.providers),
              patch.object(main, 'generate_ai_image', fake_provider),
              patch.object(api_project_library, 'image_generation_task_timeout_seconds', return_value=4.0)):
            started = self.client.post(task_endpoint, json={
                'prompt': 'one ready, one hanging', 'routing_mode': 'manual', 'provider_id': FAKE_PROVIDER_ID,
                'model': 'fake-square', 'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k',
                'n': 2, 'result_node_id': node_id, 'base_revision': 1, 'idempotency_key': 'offline:727',
            })
            self.assertEqual(started.status_code, 202, started.text)
            task_id = started.json()['task_id']
            stale_node = started.json()['registered_node']
            self.assertEqual(stale_node['images'], [])
            observe_task(task_id, lambda task: task.get('progress', {}).get('candidate_phases') == [
                'completed', 'provider_generating',
            ])
            partial = read_canvas()
            live_node = result_node(partial)
            self.assertEqual(len(live_node['images']), 1, 'the ready image must appear before its sibling settles')
            ready_id = live_node['images'][0]['output_id']

            # Apply a drag from the browser's pre-output snapshot after it has the server revision.
            saved = self.client.patch(f'{endpoint}/canvas', json={
                'base_revision': partial['revision'],
                'mutations': [{'op': 'upsert_node', 'node': {**stale_node, 'x': 120}}],
            })
            self.assertEqual(saved.status_code, 200, saved.text)
            saved_node = result_node(read_canvas())
            terminal = observe_task(task_id, lambda task: task['status'] != 'running')
            final = read_canvas()
            final_node = result_node(final)
            record, = [row for row in final['history'] if row.get('task_id') == task_id]
            self.assertEqual((terminal['status'], record['status']), ('partial_failed', 'partial_failed'))
            self.assertEqual([out['output_id'] for out in record['outputs']], [ready_id])
            self.assertEqual(calls, [1, 1])
            self.assertEqual((saved_node['x'], final_node['x']), (120, 120))
            self.assertEqual(
                [[item['output_id'] for item in node['images']] for node in (saved_node, final_node)],
                [[ready_id], [ready_id]],
                'an overlapping canvas save and the timeout must both retain the ready image',
            )

            # A drag frozen while the task was running can also arrive just after settlement.
            late_save = self.client.patch(f'{endpoint}/canvas', json={
                'base_revision': final['revision'],
                'mutations': [{'op': 'upsert_node', 'node': {**stale_node, 'x': 160}}],
            })
            self.assertEqual(late_save.status_code, 200, late_save.text)
            after_late_save = read_canvas()
            late_node = result_node(after_late_save)
            self.assertEqual(([item['output_id'] for item in late_node['images']], late_node['x']), ([ready_id], 160))
            self.assertFalse(late_node.get('pendingTasks'))

            # A settled node observed by the client is editable; its history alone cannot restore an image.
            removal = self.client.patch(f'{endpoint}/canvas', json={
                'base_revision': after_late_save['revision'],
                'mutations': [{'op': 'upsert_node', 'node': {**late_node, 'images': []}}],
            })
            self.assertEqual(removal.status_code, 200, removal.text)
            self.assertEqual(result_node(read_canvas())['images'], [])

    def test_727_three_archived_candidates_settle_as_partial_failure_at_timeout(self):
        project_id = self.store.create_project('Offline four-candidate timeout')['id']
        endpoint = f'/api/project-library/{project_id}'
        task_endpoint = f'{endpoint}/image-generation-tasks'
        node_id = 'result-727-four'
        calls = []
        deferred_outputs = []
        complete_image_generation = self.store.complete_image_generation

        def interrupt_one_publish(project, result_node, images, history, **kwargs):
            if kwargs.get('partial') and images[0].get('candidate_index') == 3:
                deferred_outputs.append(images[0]['output_id'])
                raise ProjectStoreError('synthetic partial node publication failure')
            return complete_image_generation(project, result_node, images, history, **kwargs)

        async def fake_provider(*_args, **kwargs):
            index = len(calls)
            calls.append(index)
            if index == 1:
                checkpoint = api_project_library.IMAGE_POLL_RECEIPT.get()
                await checkpoint('offline-upstream-727', self.providers[0], 'fake-square', headers={})
                kwargs['progress_callback']('provider_generating')
                await asyncio.Event().wait()
            return {'type': 'b64', 'value': tiny_png_base64((index * 60, 40, 80)), 'mime_type': 'image/png'}, {}

        self.store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {
            'id': node_id, 'type': 'smart-image', 'images': [],
        }}], base_revision=0)
        with (patch.object(main, 'load_api_providers', return_value=self.providers),
              patch.object(main, 'generate_ai_image', fake_provider),
              patch.object(api_project_library, 'image_generation_task_timeout_seconds', return_value=4.0),
              patch.object(self.store, 'complete_image_generation', interrupt_one_publish),
              patch.object(api_project_library, '_reopen_image_poll', new_callable=AsyncMock) as reopen):
            started = self.client.post(task_endpoint, json={
                'prompt': 'three ready, one hanging', 'routing_mode': 'manual', 'provider_id': FAKE_PROVIDER_ID,
                'model': 'fake-square', 'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k',
                'n': 4, 'result_node_id': node_id, 'base_revision': 1, 'idempotency_key': 'offline:727-four',
            })
            self.assertEqual(started.status_code, 202, started.text)
            task_id = started.json()['task_id']
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                response = self.client.get(f'{task_endpoint}/{task_id}?recover=0')
                self.assertEqual(response.status_code, 200, response.text)
                terminal = response.json()
                if terminal['status'] != 'running':
                    break
                time.sleep(0.02)
            else:
                self.fail('the synthetic hanging candidate never settled')

            canvas = self.client.get(endpoint).json()['canvas']
            node, = [item for item in canvas['nodes'] if item['id'] == node_id]
            record, = [item for item in canvas['history'] if item.get('task_id') == task_id]
            node_ids = {out['output_id'] for out in node['images']}
            self.assertEqual(len(node['images']), 3)
            self.assertEqual(len(node_ids), 3)
            self.assertEqual(len(deferred_outputs), 1)
            self.assertLessEqual(set(deferred_outputs), node_ids)
            self.assertEqual({out['candidate_index'] for out in record['outputs']}, {0, 2, 3})
            self.assertEqual({out['output_id'] for out in record['outputs']}, node_ids)
            self.assertEqual(calls, [0, 1, 2, 3])
            self.assertFalse(node.get('pendingTasks'))
            self.assertEqual((terminal['status'], record['status']), ('partial_failed', 'partial_failed'))
            self.assertEqual(len(terminal['result']['image_items']), 3)
            self.assertTrue(terminal['submission_unknown'])
            self.assertFalse(terminal.get('retry_missing_count'))
            self.assertEqual([(row['candidate_index'], row['status'], row['retry_eligible'])
                              for row in record['candidate_outcomes']],
                             [(0, 'succeeded', False), (1, 'unknown', False),
                              (2, 'succeeded', False), (3, 'succeeded', False)])
            self.assertTrue(terminal['can_recover'])
            reopen.assert_not_awaited()

            # Reopen the original paid slot from durable history, not a new submission.
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(task_id, None)
            passive = self.client.get(f'{task_endpoint}/{task_id}?recover=0').json()
            self.assertEqual((passive['status'], passive['can_recover']), ('partial_failed', True))
            reopen.return_value = ('running', None)
            running = self.client.get(f'{task_endpoint}/{task_id}?recover=1').json()
            self.assertEqual((running['status'], running['recover']['status'], running['can_recover']),
                             ('partial_failed', 'running', True))
            reopen.return_value = ('completed', {'data': [{'b64_json': tiny_png_base64((60, 40, 80))}]})
            response = self.client.get(f'{task_endpoint}/{task_id}?recover=1')
            self.assertEqual(response.status_code, 200, response.text)
            recovered = response.json()
            self.assertEqual(recovered['status'], 'succeeded')
            final_ids = {out['output_id'] for out in recovered['result']['final_node']['images']}
            self.assertEqual(len(final_ids), 4)
            self.assertLess(node_ids, final_ids)
            self.assertEqual(recovered['result']['history_record']['candidate_outcomes'][1]['status'], 'succeeded')
            self.assertEqual(recovered['result']['image_items'][-1]['candidate_index'], 1)
            self.assertEqual([call.args[4]['task_id'] for call in reopen.await_args_list], ['offline-upstream-727'] * 2)
            self.assertEqual(calls, [0, 1, 2, 3])

    def test_partial_completion_stages_images_while_keeping_pending_placeholder_state(self):
        project = self.store.create_project("增量写回占位状态")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        task_id = "project_img_partial_stage"
        request_payload = {"prompt": "partial staging", "routing_mode": "auto", "n": 4, "media_type": "image", "result_node_id": "result-node", "base_revision": 1, "idempotency_key": "partial-stage"}
        self.store.begin_image_generation(
            project["id"],
            "result-node",
            {"taskId": task_id, "kind": "image", "count": 4, "idempotencyKey": "partial-stage", "requestPayload": request_payload},
            base_revision=1,
        )
        first = self.store.import_media(project["id"], base64.b64decode(tiny_png_base64()), "first.png", "image/png")
        second = self.store.import_media(project["id"], base64.b64decode(tiny_png_base64((216, 90, 58))), "second.png", "image/png")

        def progress_record(outputs):
            return {"id": "generation-partial", "task_id": task_id, "idempotency_key": "partial-stage", "type": "online-image", "status": "running", "prompt": "partial staging", "request_payload": request_payload, "outputs": outputs, "result_node_id": "result-node"}

        self.store.complete_image_generation(
            project["id"],
            "result-node",
            [{"asset_id": first["asset_id"], "kind": "image"}],
            progress_record([{"asset_id": first["asset_id"], "kind": "image"}]),
            task_id=task_id,
            partial=True,
        )
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertEqual([item["asset_id"] for item in node["images"]], [first["asset_id"]])
        self.assertFalse(node.get("running"))
        self.assertEqual([item.get("taskId") for item in node.get("pendingTasks", [])], [task_id])
        self.assertGreaterEqual(node.get("pending", 0), 3)
        running_logs = [item for item in canvas["history"] if item.get("id") == "generation-partial"]
        self.assertEqual(len(running_logs), 1)
        self.assertEqual(running_logs[0]["status"], "running")

        self.store.complete_image_generation(
            project["id"],
            "result-node",
            [{"asset_id": second["asset_id"], "kind": "image"}],
            progress_record([{"asset_id": first["asset_id"], "kind": "image"}, {"asset_id": second["asset_id"], "kind": "image"}]),
            task_id=task_id,
            partial=True,
        )
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertEqual([item["asset_id"] for item in node["images"]], [first["asset_id"], second["asset_id"]])
        self.assertIn("pendingTasks", node)

        terminal = {"id": "generation-partial", "task_id": task_id, "idempotency_key": "partial-stage", "type": "online-image", "status": "succeeded", "prompt": "partial staging", "request_payload": request_payload, "outputs": [{"asset_id": first["asset_id"], "kind": "image"}, {"asset_id": second["asset_id"], "kind": "image"}], "result_node_id": "result-node"}
        self.store.complete_image_generation(
            project["id"],
            "result-node",
            [{"asset_id": first["asset_id"], "kind": "image"}, {"asset_id": second["asset_id"], "kind": "image"}],
            terminal,
            task_id=task_id,
        )
        canvas = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in canvas["nodes"] if item["id"] == "result-node")
        self.assertNotIn("pendingTasks", node)
        self.assertEqual(node.get("pending", 0), 0)
        self.assertEqual(
            [item["asset_id"] for item in node["images"]],
            [first["asset_id"], second["asset_id"]],
        )
        self.assertNotIn("_generationBatchApplied", node)
        final_logs = [item for item in canvas["history"] if item.get("id") == "generation-partial"]
        self.assertEqual(len(final_logs), 1)
        self.assertEqual(final_logs[0]["status"], "succeeded")
        self.assertEqual(len(final_logs[0]["outputs"]), 2)

    def test_partial_completion_requires_pending_guard_like_terminal_completion(self):
        project = self.store.create_project("增量写回需 pending 守卫")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        media = self.store.import_media(project["id"], base64.b64decode(tiny_png_base64()), "stray.png", "image/png")
        with self.assertRaisesRegex(Exception, "生成任务已结束"):
            self.store.complete_image_generation(
                project["id"],
                "result-node",
                [{"asset_id": media["asset_id"], "kind": "image"}],
                {"id": "generation-stray", "type": "online-image", "status": "running", "outputs": [], "result_node_id": "result-node"},
                task_id="project_img_stray_partial",
                partial=True,
                require_pending=True,
            )

    def test_retrying_a_failed_task_uses_one_new_identity_and_one_new_adapter_call(self):
        project = self.store.create_project("失败重试幂等")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result-node", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        attempts = 0

        async def fail_then_succeed(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("fake first attempt failed")
            return (
                {"type": "b64", "value": tiny_png_base64(), "mime_type": "image/png"},
                {"data": [{"b64_json": tiny_png_base64()}], "id": "upstream-retry"},
            )

        payload = {
            "prompt": "retry once",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "size": "1024x1024",
            "aspect_ratio": "1:1",
            "resolution": "1k",
            "quality": "auto",
            "n": 1,
            "reference_asset_ids": [],
            "media_type": "image",
            "result_node_id": "result-node",
            "base_revision": 1,
        }
        adapter = AsyncMock(side_effect=fail_then_succeed)
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
            submitted = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks",
                json=payload,
            )
            self.assertEqual(submitted.status_code, 202, submitted.text)
            failed_id = submitted.json()["task_id"]
            original = self.wait_for_task(failed_id)
            self.assertEqual(original["status"], "failed")
            # Simulate process-memory loss: retry must resolve the durable
            # failed record rather than requiring the old registry entry.
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(failed_id, None)
                main.PROJECT_IMAGE_GENERATION_FUTURES.pop(failed_id, None)

            first_retry = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks/{failed_id}/retry"
            )
            self.assertEqual(first_retry.status_code, 202, first_retry.text)
            second_retry = self.client.post(
                f"/api/project-library/{project['id']}/image-generation-tasks/{failed_id}/retry"
            )
            self.assertEqual(second_retry.status_code, 202, second_retry.text)
            retry_id = first_retry.json()["task_id"]
            self.assertNotEqual(retry_id, failed_id)
            self.assertEqual(second_retry.json()["task_id"], retry_id)
            self.assertEqual(first_retry.json()["retry_of_task_id"], failed_id)
            self.assertEqual(first_retry.json()["idempotency_key"], f"retry:{failed_id}")
            retried = self.wait_for_task(retry_id)
            self.assertEqual(retried["status"], "succeeded")

        original_request = original["request_payload"]
        retry_request = retried["request_payload"]
        self.assertNotEqual(original_request["idempotency_key"], retry_request["idempotency_key"])
        mutable_fields = {"base_revision", "idempotency_key"}
        self.assertEqual(
            {key: value for key, value in retry_request.items() if key not in mutable_fields},
            {key: value for key, value in original_request.items() if key not in mutable_fields},
        )
        self.assertEqual(adapter.await_count, 2)
        history_by_task = {
            item.get("task_id"): item
            for item in self.store.open_project(project["id"])["canvas"].get("history") or []
        }
        self.assertEqual(history_by_task[failed_id]["status"], "failed")
        self.assertEqual(history_by_task[retry_id]["status"], "succeeded")

    def test_public_online_image_rejects_project_media_and_project_task_rejects_foreign_assets(self):
        project = self.store.create_project("公开生图隔离")
        other = self.store.create_project("其他生图项目")
        own = self.store.import_media(project["id"], b"own", "own.png", "image/png")
        foreign = self.store.import_media(other["id"], b"foreign", "foreign.png", "image/png")
        adapter = AsyncMock()
        forged_values = (
            main.project_media_adapter_reference(project["id"], own["asset_id"]),
            f"/api/project-library/{project['id']}/media/{own['asset_id']}",
        )
        endpoints = {
            "/api/online-image": {},
            "/api/canvas-image-tasks": {"provider_id": FAKE_PROVIDER_ID, "model": "fake-wide-4k"},
        }
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", adapter):
            for endpoint, selection in endpoints.items():
                for forged in forged_values:
                    with self.subTest(endpoint=endpoint, reference=forged):
                        response = self.client.post(endpoint, json={
                            "prompt": "不能公开读取项目图片",
                            "reference_images": [{"url": forged, "kind": "image"}],
                            **selection,
                        })
                        self.assertEqual(response.status_code, 400, response.text)
                        self.assertEqual(response.json()["detail"]["code"], "project_media_handle_requires_project_task")
        adapter.assert_not_awaited()

        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result", "type": "smart-image", "images": []}}],
            base_revision=0,
        )
        payload = {
            "prompt": "跨项目图片",
            "routing_mode": "auto",
            "provider_id": FAKE_PROVIDER_ID,
            "size": "3840x1648",
            "width": 3840,
            "height": 1648,
            "aspect_ratio": "21:9",
            "resolution": "4k",
            "reference_asset_ids": [foreign["asset_id"]],
            "media_type": "image",
            "result_node_id": "result",
            "base_revision": 1,
        }
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(
            main, "generate_ai_image", adapter
        ):
            response = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload)
        self.assertEqual(response.status_code, 404, response.text)
        adapter.assert_not_awaited()

    def test_manual_pin_and_no_compatible_route_fail_before_paid_call(self):
        project = self.store.create_project("路由错误")
        fake_generate = AsyncMock()
        payload = {
            "prompt": "宽幅画面", "routing_mode": "manual", "provider_id": FAKE_PROVIDER_ID, "model": "fake-square",
            "size": "3840x1648", "width": 3840, "height": 1648, "aspect_ratio": "21:9", "resolution": "4k",
            "reference_asset_ids": [], "media_type": "image", "result_node_id": "new-result",
            "base_revision": 0,
        }
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", fake_generate):
            response = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["code"], "no_compatible_image_model")
        self.assertEqual(response.json()["detail"]["incompatible_parameters"], ["size", "width", "height", "aspect_ratio", "resolution"])
        fake_generate.assert_not_awaited()
        self.assertEqual(self.store.open_project(project["id"])["canvas"]["nodes"], [])

    def test_invalid_generated_bytes_are_rejected_before_project_import(self):
        project = self.store.create_project("无效图片")
        with self.assertRaisesRegex(Exception, "有效图片"):
            asyncio.run(main.archive_project_generated_image(
                project["id"],
                {"type": "b64", "value": base64.b64encode(b"not-an-image").decode("ascii"), "mime_type": "image/png"},
                0,
            ))
        self.assertEqual(self.store.list_media(project["id"]), [])

    def test_archived_image_is_persisted_as_transient_before_project_commit(self):
        project = self.store.create_project("归档临时状态")
        encoded = base64.b64encode(base64.b64decode(tiny_png_base64())).decode("ascii")

        item = asyncio.run(main.archive_project_generated_image(
            project["id"],
            {"type": "b64", "value": encoded, "mime_type": "image/png"},
            0,
        ))

        record = self.store.media_record(project["id"], item["asset_id"])
        self.assertEqual(record["source"]["type"], "online_generation")
        self.assertEqual(record["source"]["lifecycle"], "transient")
        self.assertEqual(self.store.preview_project_cleanup(project["id"])["candidate_count"], 1)

    def test_verified_image_format_controls_archived_mime_and_extension(self):
        project = self.store.create_project("格式校验")
        misleading_path = Path(self.temp_dir.name) / "upstream-result.html"
        Image.new("RGB", (5, 4), (8, 16, 24)).save(misleading_path, format="PNG")
        with patch.object(main, "output_file_from_url", return_value=str(misleading_path)):
            item = asyncio.run(main.archive_project_generated_image(
                project["id"], {"type": "url", "value": "/output/upstream-result.html"}, 0,
            ))
        record = self.store.media_record(project["id"], item["asset_id"])
        self.assertEqual(record["mime_type"], "image/png")
        self.assertTrue(record["filename"].endswith(".png"))
        self.assertEqual((item["natural_w"], item["natural_h"]), (5, 4))

    def test_remote_image_target_is_ip_pinned_with_string_sni_and_rejects_private_ips(self):
        public_answer = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch.object(main.socket, "getaddrinfo", return_value=public_answer):
            url, headers, extensions = asyncio.run(main.ensure_public_generation_target("https://example.com/image.png"))
        self.assertEqual(url, "https://93.184.216.34/image.png")
        self.assertEqual(headers["host"], "example.com")
        self.assertEqual(extensions["sni_hostname"], "example.com")
        self.assertIsInstance(extensions["sni_hostname"], str)
        private_answer = [(2, 1, 6, "", ("127.0.0.1", 443))]
        with patch.object(main.socket, "getaddrinfo", return_value=private_answer):
            with self.assertRaisesRegex(Exception, "私有网络"):
                asyncio.run(main.ensure_public_generation_target("https://example.com/image.png"))

    def test_orphan_cleanup_waits_for_last_task_and_preserves_referenced_hashes(self):
        project = self.store.create_project("并发清理")
        orphan = self.store.import_media(project["id"], b"orphan", "orphan.png", "image/png")
        referenced = self.store.import_media(project["id"], b"shared", "shared.png", "image/png")
        self.store.apply_mutations(project["id"], [{
            "op": "upsert_node",
            "node": {"id": "result", "type": "smart-image", "images": [{"asset_id": referenced["asset_id"], "kind": "image"}]},
        }], base_revision=0)
        task_id = "cleanup-running"
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS[task_id] = {
                "id": task_id, "type": "project-online-image", "project_id": project["id"], "status": "running",
            }
            main.PROJECT_IMAGE_GENERATION_ORPHANS[project["id"]] = {orphan["asset_id"], referenced["asset_id"]}
        asyncio.run(main.cleanup_project_generation_orphans(project["id"]))
        self.assertEqual(len(self.store.list_media(project["id"])), 2)
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS[task_id]["status"] = "succeeded"
        asyncio.run(main.cleanup_project_generation_orphans(project["id"]))
        remaining = {item["asset_id"] for item in self.store.list_media(project["id"])}
        self.assertEqual(remaining, {referenced["asset_id"]})
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(task_id, None)

    def test_completion_reports_non_contiguous_revision_after_intervening_edit(self):
        project = self.store.create_project("生成期间编辑")
        self.store.apply_mutations(project["id"], [{
            "op": "upsert_node", "node": {"id": "result", "type": "smart-image", "x": 0, "y": 0},
        }], base_revision=0)
        release = threading.Event()

        async def delayed_generate(*_args, **_kwargs):
            await asyncio.to_thread(release.wait)
            encoded = tiny_png_base64()
            return ({"type": "b64", "value": encoded, "mime_type": "image/png"}, {})

        payload = {
            "prompt": "等待期间移动其他节点", "routing_mode": "auto", "provider_id": FAKE_PROVIDER_ID, "size": "3840x1648",
            "width": 3840, "height": 1648, "aspect_ratio": "21:9", "resolution": "4k",
            "reference_asset_ids": [], "media_type": "image", "result_node_id": "result", "base_revision": 1,
        }
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", side_effect=delayed_generate):
            submitted = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload).json()
            registered_revision = submitted["project_revision"]
            self.store.apply_mutations(project["id"], [{
                "op": "upsert_node", "node": {"id": "other", "type": "smart-prompt", "x": 900, "y": 700},
            }], base_revision=registered_revision)
            release.set()
            task = self.wait_for_task(submitted["task_id"])
        self.assertEqual(task["status"], "succeeded")
        self.assertGreater(task["result"]["project_revision"], registered_revision + 1)
        self.assertEqual(task["result"]["registered_revision"], registered_revision)
        opened = self.store.open_project(project["id"])["canvas"]
        self.assertTrue(any(node["id"] == "other" for node in opened["nodes"]))

    def test_failed_task_clears_server_pending_state_and_persists_failure_history(self):
        project = self.store.create_project("失败事务")
        self.store.apply_mutations(
            project["id"],
            [{"op": "upsert_node", "node": {"id": "result", "type": "smart-image", "x": 7, "y": 9, "pending": 1}}],
            base_revision=0,
        )
        invalid_generate = AsyncMock(return_value=(
            {"type": "b64", "value": base64.b64encode(b"invalid").decode("ascii"), "mime_type": "image/png"},
            {},
        ))
        payload = {
            "prompt": "失败也要记录", "routing_mode": "auto", "provider_id": FAKE_PROVIDER_ID, "size": "3840x1648",
            "width": 3840, "height": 1648, "aspect_ratio": "21:9", "resolution": "4k",
            "reference_asset_ids": [], "media_type": "image", "result_node_id": "result",
            "base_revision": 1,
        }
        with patch.object(main, "load_api_providers", return_value=self.providers), patch.object(main, "generate_ai_image", invalid_generate):
            response = self.client.post(f"/api/project-library/{project['id']}/image-generation-tasks", json=payload)
            self.assertEqual(response.status_code, 202, response.text)
            task = self.wait_for_task(response.json()["task_id"])

        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["result"]["final_node"]["id"], "result")
        self.assertGreater(task["result"]["project_revision"], task["result"]["registered_revision"])
        opened = self.store.open_project(project["id"])["canvas"]
        node = next(item for item in opened["nodes"] if item["id"] == "result")
        self.assertEqual(node["pending"], 0)
        self.assertNotIn("pendingTasks", node)
        self.assertEqual(opened["history"][-1]["status"], "failed")
        self.assertEqual(opened["history"][-1]["actual_model"], "fake-wide-4k")
        self.assertEqual(opened["history"][-1]["createdAt"], opened["history"][-1]["created_at"])
        self.assertGreater(opened["history"][-1]["createdAt"], 0)
        self.assertEqual(self.store.list_media(project["id"]), [])


@pytest.fixture
def compat_image_project(tmp_path, monkeypatch):
    # The setup PATCH waits for a real snapshot; disabling snapshots exercises its timeout instead.
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0.01)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    png = tiny_png_base64()
    provider = AsyncMock(return_value=(
        {'type': 'b64', 'value': png, 'mime_type': 'image/png'}, {'data': [{'b64_json': png}]},
    ))
    monkeypatch.setattr(main, 'generate_ai_image', provider)
    client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
    try:
        response = client.post('/api/project-library', json={'name': '循环兼容登记'})
        assert response.status_code == 200, response.text
        yield client, store, response.json()['project']['id'], provider
    finally:
        client.close()
        store.close()


@pytest.mark.parametrize('case', ['volcengine', 'explicit-auto-pixels', 'outpaint', 'legacy-ref', 'no-round-state'])
@pytest.mark.parametrize('stale', [False, True], ids=['latest', 'stale'])
def test_574_unsupported_loop_uses_main_cas(compat_image_project, monkeypatch, case, stale):
    submit_loop_compat_case(compat_image_project, monkeypatch, case, stale=stale,
                            expected_status=409 if stale else 202)


@pytest.mark.parametrize('case', ['browser-claims-dedicated', 'browser-claims-legacy', 'generic-api-volcengine',
                                  'implicit-auto-pixels', 'contradictory-round-state', 'wrong-submission-key'])
def test_574_supported_loop_mismatch_cannot_elect_main_cas(compat_image_project, monkeypatch, case):
    submit_loop_compat_case(compat_image_project, monkeypatch, case, stale=False, expected_status=409)


@pytest.mark.parametrize('case', ['generic-api-volcengine', 'implicit-auto-pixels'])
def test_574_supported_loop_with_similar_settings_can_prove_stale_intent(compat_image_project, monkeypatch, case):
    submit_loop_compat_case(compat_image_project, monkeypatch, case, stale=True, expected_status=202)


def test_574_saved_same_key_proof_cannot_be_omitted(compat_image_project, monkeypatch):
    submit_loop_compat_case(compat_image_project, monkeypatch, 'omitted-loop-proof', stale=False,
                            expected_status=202)


def submit_loop_compat_case(project, monkeypatch, case, *, stale, expected_status):
    client, store, project_id, adapter = project
    project_url = f'/api/project-library/{project_id}'
    canvas_url = f'{project_url}/canvas'
    task_url = f'{project_url}/image-generation-tasks'
    prompt = 'saved loop prompt'
    provider_id = 'volcengine' if case in {'volcengine', 'generic-api-volcengine'} else FAKE_PROVIDER_ID
    model = 'doubao-seedream-4-0-250828' if provider_id == 'volcengine' else 'gpt-image-2'
    capabilities = {'arbitrary_size': True, 'aspect_ratios': ['1:1', '3:2'], 'max_reference_images': 4}
    capabilities['resolutions'] = [] if case == 'implicit-auto-pixels' else ['1k', 'auto']
    monkeypatch.setattr(main, 'load_api_providers', lambda: [main.normalize_provider({
        'id': provider_id, 'name': 'Offline image', 'enabled': True,
        'protocol': 'volcengine' if provider_id == 'volcengine' else 'openai',
        'base_url': 'https://provider.invalid/v1', 'image_models': [model],
        'image_model_capabilities': {model: capabilities},
    })])
    settings = {'engine': 'volcengine' if case == 'volcengine' else 'api', 'model': model,
                'ratio': 'square', 'resolution': '1k', 'count': 1, 'routingMode': 'manual'}
    if case != 'volcengine':
        settings['provider_id'] = provider_id
    if case in {'explicit-auto-pixels', 'implicit-auto-pixels'}:
        settings['resolution'] = 'auto'
    source = {'id': 'source', 'type': 'smart-image', 'promptDraftHtml': prompt,
              'promptDraftText': prompt, 'runSettings': settings}
    slot = {'id': 'slot', 'type': 'smart-image', 'sourceNodeId': 'source'}
    if case != 'no-round-state':
        slot.update(loopSourceId='loop', loopRootId='source', loopRoundIndex=1, loopSlotIndex=0)
    body = {
        'prompt': prompt, 'routing_mode': 'manual', 'provider_id': provider_id, 'model': model,
        'size': '1024x1024', 'width': 1024, 'height': 1024, 'aspect_ratio': '1:1', 'resolution': '1k',
        'n': 1, 'result_node_id': 'slot', 'base_revision': 1, 'idempotency_key': 'loop-round-1',
        'loop_intent': {'run_settings': dict(settings), 'prompt_html': prompt, 'english': False},
    }
    if case == 'explicit-auto-pixels':
        body.update(size='', width=None, height=None, resolution='auto')
    elif case == 'outpaint':
        geometry = {'width': 1200, 'height': 800, 'aspectRatio': '3:2'}
        source['outpaintSize'] = slot['outpaintSize'] = geometry
        source['images'] = [{'asset_id': archive_compat_reference(store, project_id, 'outpaint.png'), 'kind': 'image'}]
        settings.update(ratio='custom', customRatio='3:2')
        body['loop_intent']['run_settings'] = dict(settings)
        body.update(size='', width=None, height=None, aspect_ratio='3:2',
                    reference_asset_ids=[source['images'][0]['asset_id']])
    elif case in {'legacy-ref', 'browser-claims-legacy'}:
        # A saved legacy @mention can survive without an owned locator even after browser import.
        html = (f'{prompt} <span class="mention-image-token" data-url="/output/input/legacy.png" '
                'data-name="legacy.png" data-kind="image">@legacy.png</span>')
        if case == 'legacy-ref':
            source.update(promptDraftHtml=html, promptDraftText=f'{prompt} @legacy.png')
        body['loop_intent']['prompt_html'] = html
        body['prompt'] = f'下面是参考图编号：\n图1：legacy.png\n\n用户需求：\n{prompt} 图1'
        body['reference_asset_ids'] = [archive_compat_reference(store, project_id, 'legacy.png')]
    elif case == 'browser-claims-dedicated':
        body['loop_intent']['run_settings']['engine'] = 'volcengine'
    elif case in {'generic-api-volcengine', 'implicit-auto-pixels'}:
        if case == 'implicit-auto-pixels':
            body.update(size='', width=None, height=None, resolution='')
        if expected_status == 409:
            body['prompt'] = 'different prompt'
    elif case == 'contradictory-round-state':
        slot['loopRoundIndex'] = 99
    marker_key = 'different-key' if case == 'wrong-submission-key' else body['idempotency_key']
    slot['generationSubmissions'] = [{'idempotencyKey': marker_key, 'requestPayload': body}]
    saved = client.patch(canvas_url, json={'base_revision': 0, 'mutations': [
        *({'op': 'upsert_node', 'node': node} for node in [source, slot, {'id': 'loop', 'type': 'smart-loop'}]),
        {'op': 'upsert_edge', 'edge': {'id': 'loop-source', 'from': 'loop', 'to': 'source', 'kind': 'input'}},
    ]})
    assert saved.status_code == 200, saved.text
    assert saved.json()['revision'] == body['base_revision']
    if stale:
        unrelated = client.patch(canvas_url, json={'base_revision': body['base_revision'], 'mutations': [
            {'op': 'upsert_node', 'node': {'id': 'unrelated', 'type': 'prompt', 'text': 'other editor'}},
        ]})
        assert unrelated.status_code == 200, unrelated.text
        assert unrelated.json()['revision'] > body['base_revision']

    if case == 'omitted-loop-proof':
        body = {key: value for key, value in body.items() if key != 'loop_intent'}
        omitted = client.post(task_url, json=body)
        assert omitted.status_code == 409, omitted.text
        assert 'canvas' in omitted.json()['detail'], omitted.text
        adapter.assert_not_awaited()
        body['idempotency_key'] = 'independent-request-on-same-node'

    response = client.post(task_url, json=body)
    assert response.status_code == expected_status, response.text
    if expected_status == 409:
        assert 'canvas' in response.json()['detail'], response.text
        adapter.assert_not_awaited()
        return
    receipt = response.json()
    assert receipt['idempotency_key'] == body['idempotency_key']
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        task = client.get(f"/api/canvas-image-tasks/{receipt['task_id']}").json()
        if task['status'] in {'succeeded', 'failed', 'cancelled'}:
            break
        time.sleep(0.02)
    assert task['status'] == 'succeeded', task
    if case == 'legacy-ref':
        with main.CANVAS_TASK_LOCK:
            main.CANVAS_TASKS.pop(receipt['task_id'], None)
        replay = client.post(task_url, json=body)
        assert replay.status_code == 202, replay.text
        assert replay.json()['task_id'] == receipt['task_id']
        conflict = client.post(task_url, json={**body, 'prompt': 'different request'})
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()['detail']['code'] == 'image_generation_idempotency_conflict'
    adapter.assert_awaited_once()


def archive_compat_reference(store, project_id, name):
    png = base64.b64decode(tiny_png_base64((90, 41, 130)))
    return store.import_media(project_id, png, name, 'image/png')['asset_id']


if __name__ == "__main__":
    unittest.main()
