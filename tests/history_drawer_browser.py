"""Run Issue #12's history drawer contract in a real headless Chrome session.

The server serves the shipped smart-canvas page and JavaScript, but supplies a
fresh temporary ProjectStore and a small local HTTP boundary for its API calls.
No application data, .env values, online providers, or paid models are used.
"""

from __future__ import annotations

import errno
import http.server
import json
import os
import random
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectNotFound, ProjectStore, ProjectStoreError, RevisionConflict
from tests.native_browser import NativeBrowser
from tests.quiet_server import QuietThreadingHTTPServer


CLIENT_SCRIPT = ROOT / "tests" / "history_drawer_browser_client.js"
VIEWPORTS = [(1424, 805), (1008, 673)]


def _history_port_candidates_477() -> list[int]:
    ports = list(range(3100, 3300))
    random.SystemRandom().shuffle(ports)
    return ports


class ExclusiveHistoryHTTPServer(QuietThreadingHTTPServer):
    # SO_REUSEADDR on Windows can share a live listener; never route tests to one.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def find_browser() -> Path:
    candidates = (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    )
    browser = next((candidate for candidate in candidates if candidate.is_file()), None)
    if browser is None:
        raise RuntimeError("Chrome or Edge is required for the real browser contract")
    return browser


def image_bytes(label: str, color: tuple[int, int, int]) -> bytes:
    image = Image.new("RGB", (640, 480), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 620, 460), outline=(255, 255, 255), width=6)
    draw.text((42, 42), label, fill=(255, 255, 255))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def seed_store(store: ProjectStore) -> dict[str, str]:
    first_project = store.create_project("e2e-tabbit-浏览器历史项目")
    other_project = store.create_project("e2e-tabbit-另一个浏览器项目")

    first_media = store.import_media(
        first_project["id"],
        image_bytes("FIRST", (44, 82, 130)),
        "first.png",
        "image/png",
        {"type": "online_generation", "name": "first.png"},
    )
    second_media = store.import_media(
        first_project["id"],
        image_bytes("SECOND", (132, 70, 56)),
        "second.png",
        "image/png",
        {"type": "online_generation", "name": "second.png"},
    )
    third_media = store.import_media(
        first_project["id"],
        image_bytes("THIRD", (88, 76, 145)),
        "third.png",
        "image/png",
        {"type": "online_generation", "name": "third.png"},
    )
    imported_media = store.import_media(
        first_project["id"],
        image_bytes("IMPORTED", (72, 112, 112)),
        "imported.png",
        "image/png",
        {"type": "user_import", "name": "imported.png"},
    )
    downstream_media = store.import_media(
        first_project["id"],
        image_bytes("DOWNSTREAM", (50, 116, 74)),
        "downstream.png",
        "image/png",
        {"type": "online_generation", "name": "downstream.png"},
    )
    partial_media = store.import_media(
        first_project["id"],
        image_bytes("PARTIAL", (150, 110, 50)),
        "partial.png",
        "image/png",
        {"type": "online_generation", "name": "partial.png"},
    )
    other_media = store.import_media(
        other_project["id"],
        image_bytes("OTHER", (101, 63, 139)),
        "other.png",
        "image/png",
        {"type": "online_generation", "name": "other.png"},
    )

    generator = {
        "id": "generator",
        "type": "smart-image",
        "x": 340,
        "y": 160,
        "images": [{"asset_id": first_media["asset_id"], "kind": "image", "name": "first.png"}],
        "runPrompt": "第一条历史提示词",
        "runModelPrompt": "first model prompt",
        "runPromptRefs": [],
        "runInputRefs": [{"asset_id": first_media["asset_id"], "kind": "image", "name": "first.png"}],
        "runSettings": {"model": "offline-browser-model", "size": "1024x1024"},
        "runFinishedAt": 10,
    }
    downstream = {
        "id": "downstream",
        "type": "smart-image",
        "x": 740,
        "y": 160,
        "images": [{"asset_id": downstream_media["asset_id"], "kind": "image", "name": "downstream.png"}],
        "runInputRefs": [{"asset_id": first_media["asset_id"], "kind": "image", "name": "first.png"}],
    }
    history_records = [
        {
            "id": "history-first",
            "type": "online-image",
            "status": "succeeded",
            "prompt": "第一条历史提示词",
            "actual_provider_id": "history-provider",
            "actual_provider_name": "comfly",
            "actual_model": "gemini-3.1-flash-image-preview",
            "runMs": 104319,
            "createdAt": 5000000,
            "params": {"provider_id": "history-provider", "model": "offline-browser-model", "size": "1024x1024", "resolution": "4k"},
            "outputs": [{"asset_id": first_media["asset_id"], "kind": "image", "name": "first.png"}],
            "result_node_id": "generator",
        },
        {
            "id": "history-second",
            "type": "online-image",
            "status": "succeeded",
            "prompt": "第二条历史提示词",
            "createdAt": 2000000,
            "params": {"provider_id": "history-provider", "model": "removed-history-model", "size": "1024x1024"},
            "outputs": [{"asset_id": second_media["asset_id"], "kind": "image", "name": "second.png"}],
            "result_node_id": "second-generator",
        },
        {
            "id": "history-third",
            "type": "online-image",
            "status": "succeeded",
            "prompt": "第三条历史提示词",
            "createdAt": 3000000,
            "outputs": [{"asset_id": third_media["asset_id"], "kind": "image", "name": "third.png"}],
            "result_node_id": "third-generator",
        },
        {
            "id": "history-imported",
            "type": "online-image",
            "status": "succeeded",
            "prompt": "导入素材不允许删除原图",
            "createdAt": 4000000,
            "outputs": [{"asset_id": imported_media["asset_id"], "kind": "image", "name": "imported.png"}],
            "result_node_id": "imported-node",
        },
        # #697：内容比普通成功卡多的一类卡（带每张失败说明的部分成功）。抽屉的等高、填满断言靠它和失败卡守住按钮行不被裁。
        {
            "id": "history-partial",
            "type": "online-image",
            "status": "partial_failed",
            "prompt": "部分成功历史提示词",
            "createdAt": 3500000,
            "actual_provider_id": "history-provider",
            "actual_provider_name": "comfly",
            "actual_model": "gemini-3.1-flash-image-preview",
            "runMs": 104319,
            "params": {"provider_id": "history-provider", "model": "offline-browser-model", "size": "1024x1024", "resolution": "4k"},
            "outputs": [{"output_id": "partial-output", "asset_id": partial_media["asset_id"], "kind": "image", "name": "partial.png"}],
            "result_node_id": "partial-node",
            "candidate_outcomes": [
                {"candidate_index": 0, "status": "succeeded", "possible_charge": False, "output_ids": ["partial-output"]},
                {"candidate_index": 1, "status": "failed", "possible_charge": False, "reason": "上游超时，已确认未扣费，请稍后重试", "output_ids": []},
                {"candidate_index": 2, "status": "not_sent", "possible_charge": False, "reason": "请求从未发出", "output_ids": []},
            ],
        },
    ]
    history_records.extend(
        {
            "id": f"history-filler-{index:04d}",
            "type": "online-image",
            "status": "failed" if index == 0 else "succeeded",
            "prompt": f"分页历史 {index}",
            "createdAt": 1500000 if index == 0 else 1000 + index,
            "error": "测试失败记录：模型不支持当前生成参数" if index == 0 else "",
            "outputs": [],
        }
        for index in range(4995)
    )
    # The project store returns append order (oldest to newest).
    featured = history_records[:5]
    history_records = [*history_records[5:], *featured[1:], featured[0]]
    store.apply_mutations(
        first_project["id"],
        [
            {"op": "upsert_node", "node": generator},
            {"op": "upsert_node", "node": downstream},
            {"op": "upsert_edge", "edge": {"id": "generator-downstream", "from": "generator", "to": "downstream", "kind": "flow"}},
            {
                "op": "set_canvas_meta",
                "history": history_records,
            },
        ],
        base_revision=0,
    )
    store.apply_mutations(
        other_project["id"],
        [
            {
                "op": "set_canvas_meta",
                "history": [
                    {
                        "id": "history-other",
                        "type": "online-image",
                        "status": "succeeded",
                        "prompt": "另一个项目的历史提示词",
                        "outputs": [{"asset_id": other_media["asset_id"], "kind": "image", "name": "other.png"}],
                    }
                ],
            }
        ],
        base_revision=0,
    )
    store.flush(first_project["id"])
    store.flush(other_project["id"])
    return {
        "project_id": first_project["id"],
        "first_asset": first_media["asset_id"],
        "second_asset": second_media["asset_id"],
        "third_asset": third_media["asset_id"],
        "imported_asset": imported_media["asset_id"],
        "other_prompt": "另一个项目的历史提示词",
    }


class HistoryBrowserServer:
    def __init__(self, store: ProjectStore):
        self.store = store
        self.results: list[dict] = []
        self.request_counts = {
            "history_delete_with_media": 0, "original_delete": 0, "original_restore": 0,
            "trash_purge": 0, "trash_items_purged": 0,
        }
        self.release_purge = threading.Event()
        owner = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(ROOT), **kwargs)

            def log_message(self, _format, *_args):
                return

            def send_bytes(self, payload: bytes, content_type: str, status: int = 200):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    pass

            def send_json(self, value, status: int = 200):
                self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json", status)

            def read_json(self):
                length = int(self.headers.get("Content-Length", "0"))
                return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

            def api_error(self, message: str, status: int = 400):
                self.send_json({"detail": message}, status)

            def project_id_from_parts(self, parts):
                if len(parts) < 3 or parts[0:2] != ["api", "project-library"]:
                    return ""
                return urllib.parse.unquote(parts[2])

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/static/smart-canvas.html":
                    source = (ROOT / "static" / "smart-canvas.html").read_text(encoding="utf-8")
                    injection = '<script src="/tests/history_drawer_browser_client.js"></script>'
                    self.send_bytes(source.replace("</body>", f"{injection}</body>").encode("utf-8"), "text/html; charset=utf-8")
                    return
                if parsed.path == "/tests/history_drawer_browser_client.js":
                    self.send_bytes(CLIENT_SCRIPT.read_bytes(), "text/javascript; charset=utf-8")
                    return
                if parsed.path == "/__history_request_counts":
                    self.send_json(dict(owner.request_counts))
                    return
                parts = [urllib.parse.unquote(item) for item in parsed.path.split("/") if item]
                if parts == ["api", "config"]:
                    # Keep the default distinct so the reuse assertion detects fallback.
                    image_models = ["gemini-3.1-flash-image-preview", "offline-browser-model"]
                    self.send_json({
                        "api_providers": [{
                            "id": "history-provider",
                            "name": "comfly",
                            "image_models": image_models,
                            "model_names": {"gemini-3.1-flash-image-preview": "Nano Banana 2"},
                        }],
                        "chat_models": [],
                        "image_models": image_models,
                        "video_models": [],
                    })
                    return
                if parts == ["api", "prompt-libraries"]:
                    self.send_json({"library": {"libraries": []}})
                    return
                if parts == ["api", "smart-canvas", "prompt-templates"]:
                    self.send_json({"templates": []})
                    return
                if parts == ["api", "asset-library"]:
                    self.send_json({"libraries": [], "categories": []})
                    return
                if parts == ["api", "local-assets"]:
                    self.send_json({"items": [], "tree": {"id": "__root__", "name": "全部上传", "items": [], "children": []}})
                    return
                if parts == ["api", "global-settings", "preferences"]:
                    self.send_json({"preferences": {"theme": "light", "language": "zh"}})
                    return
                if parts[:2] == ["api", "canvases"] and (len(parts) == 3 or parts[3:] == ["meta"]):
                    try:
                        canvas = owner.store.canvas(parts[2])
                        # The fixture has no WebSocket. After a failed upgrade the page
                        # treats a meta 404 as project deletion and disables autosave.
                        data = ({key: canvas.get(key) for key in ("id", "updated_at", "title", "icon", "kind")}
                                if parts[3:] == ["meta"] else {"canvas": canvas})
                        self.send_json(data)
                    except ProjectNotFound as exc:
                        self.api_error(str(exc), 404)
                    return
                project_id = self.project_id_from_parts(parts)
                if project_id and len(parts) == 3:
                    try:
                        self.send_json(owner.store.open_project(project_id))
                    except ProjectNotFound as exc:
                        self.api_error(str(exc), 404)
                    return
                if project_id and len(parts) == 4 and parts[3] == "media":
                    try:
                        items = []
                        for item in owner.store.list_media(project_id):
                            asset_id = item["asset_id"]
                            base = f"/api/project-library/{urllib.parse.quote(project_id)}/media/{urllib.parse.quote(asset_id)}"
                            item["original_url"] = base
                            item["preview_url"] = f"{base}/preview" if item.get("kind") == "image" else ""
                            items.append(item)
                        self.send_json({"items": items})
                    except ProjectNotFound as exc:
                        self.api_error(str(exc), 404)
                    return
                if project_id and len(parts) in {5, 6} and parts[3] == "media":
                    asset_id = parts[4]
                    try:
                        record = owner.store.media_record(project_id, asset_id)
                        payload = Path(record["path"]).read_bytes()
                        if len(parts) == 6 and parts[5] == "preview":
                            self.send_bytes(payload, "image/png")
                        else:
                            self.send_bytes(payload, record.get("mime_type") or "application/octet-stream")
                    except (ProjectNotFound, OSError) as exc:
                        self.api_error(str(exc), 404)
                    return
                if project_id and parts[3:] == ["save-status"]:
                    try:
                        self.send_json(owner.store.save_status(project_id))
                    except ProjectNotFound as exc:
                        self.api_error(str(exc), 404)
                    return
                if project_id and parts[3:] == ["trash", "media"]:
                    try:
                        self.send_json({"items": owner.store.list_deleted_media(project_id)})
                    except ProjectNotFound as exc:
                        self.api_error(str(exc), 404)
                    return
                super().do_GET()

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/__history_browser_results":
                    owner.results.append(self.read_json())
                    self.send_json({"ok": True})
                    return
                if parsed.path == "/__history_release_purge":
                    owner.release_purge.set()
                    self.send_json({"ok": True})
                    return
                parts = [urllib.parse.unquote(item) for item in parsed.path.split("/") if item]
                project_id = self.project_id_from_parts(parts)
                body = self.read_json()
                try:
                    if project_id and len(parts) == 5 and parts[3] == "history" and parts[4] == "delete-with-media":
                        owner.request_counts["history_delete_with_media"] += 1
                        deleted = owner.store.delete_history_record_with_media(
                            project_id,
                            body["history_id"],
                            base_revision=body["base_revision"],
                        )
                        owner.store.flush(project_id)
                        self.send_json({"ok": True, **deleted})
                        return
                    if project_id and len(parts) == 5 and parts[3] == "history" and parts[4] == "delete":
                        canvas = owner.store.delete_history_record(project_id, body["history_id"], base_revision=body["base_revision"])
                        owner.store.flush(project_id)
                        self.send_json({"ok": True, "canvas": canvas})
                        return
                    if project_id and len(parts) == 5 and parts[3] == "original" and parts[4] == "delete":
                        owner.request_counts["original_delete"] += 1
                        deleted = owner.store.delete_generated_original(
                            project_id,
                            body["asset_id"],
                            base_revision=body["base_revision"],
                            history_id=body.get("history_id"),
                            output_id=body.get("output_id"),
                            output_index=body.get("output_index"),
                        )
                        self.send_json({"ok": True, **deleted})
                        return
                    if project_id and len(parts) == 5 and parts[3] == "original" and parts[4] == "restore":
                        owner.request_counts["original_restore"] += 1
                        restored = owner.store.restore_deleted_original(
                            project_id,
                            body["asset_id"],
                            base_revision=body["base_revision"],
                            deletion_id=body.get("deletion_id"),
                        )
                        self.send_json({"ok": True, **restored})
                        return
                    if project_id and len(parts) == 4 and parts[3] == "flush":
                        self.send_json(owner.store.flush(project_id))
                        return
                except RevisionConflict as exc:
                    self.send_json({"detail": {"message": str(exc), "canvas": exc.canvas}}, 409)
                    return
                except ProjectNotFound as exc:
                    self.api_error(str(exc), 404)
                    return
                except ProjectStoreError as exc:
                    self.api_error(str(exc), 409)
                    return
                self.api_error("not found", 404)

            def do_DELETE(self):
                parsed = urllib.parse.urlparse(self.path)
                parts = [urllib.parse.unquote(item) for item in parsed.path.split("/") if item]
                project_id = self.project_id_from_parts(parts)
                if project_id and parts[3:] == ["trash", "media"]:
                    # Keep the request in flight until the browser checks its pending UI.
                    owner.request_counts["trash_purge"] += 1
                    if not owner.release_purge.wait(timeout=12):
                        self.api_error("browser did not release trash purge", 504)
                        return
                    try:
                        removed = owner.store.purge_deleted_media(project_id)
                        owner.request_counts["trash_items_purged"] += removed
                        self.send_json({"ok": True, "removed": removed})
                    except ProjectNotFound as exc:
                        self.api_error(str(exc), 404)
                    return
                self.api_error("not found", 404)

            def do_PATCH(self):
                parsed = urllib.parse.urlparse(self.path)
                parts = [urllib.parse.unquote(item) for item in parsed.path.split("/") if item]
                project_id = self.project_id_from_parts(parts)
                body = self.read_json()
                if not project_id or parts[-1:] != ["canvas"]:
                    self.api_error("not found", 404)
                    return
                try:
                    result = owner.store.apply_mutations(project_id, body.get("mutations", []), base_revision=body.get("base_revision", 0))
                    owner.store.flush(project_id)
                    self.send_json({**result, "saved": True, "saved_revision": result.get("revision", 0)})
                except RevisionConflict as exc:
                    self.send_json({"detail": {"message": str(exc), "canvas": exc.canvas}}, 409)
                except ProjectNotFound as exc:
                    self.api_error(str(exc), 404)
                except ProjectStoreError as exc:
                    self.api_error(str(exc), 400)

        last_bind_error = None
        # Keep the successful listener: probing then rebinding races other runners (#477).
        for port in _history_port_candidates_477():
            try:
                self.httpd = ExclusiveHistoryHTTPServer(("127.0.0.1", port), Handler)
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) != 10048:
                    raise
                last_bind_error = exc
            else:
                break
        else:
            raise RuntimeError(
                "Cannot bind isolated history browser server to 127.0.0.1:3100-3299: all 200 candidate ports are in use"
            ) from last_bind_error
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="issue-12-history-browser", daemon=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.httpd.server_port}"

    def start(self):
        self.thread.start()

    def close(self):
        self.httpd.stop()
        self.thread.join(timeout=5)


def launch(browser: Path, server: HistoryBrowserServer, viewport: tuple[int, int], fixture: dict[str, str]):
    before = len(server.results)
    evidence_dir = os.environ.get("FIREFLY_HISTORY_EVIDENCE_DIR")
    query = urllib.parse.urlencode(
        {
            "historyProject": fixture["project_id"],
            "otherPrompt": fixture["other_prompt"],
            "firstAsset": fixture["first_asset"],
            "secondAsset": fixture["second_asset"],
            "thirdAsset": fixture["third_asset"],
            "importedAsset": fixture["imported_asset"],
            "captureEvidence": "1" if evidence_dir else "0",
        }
    )
    url = f"{server.base_url}/static/smart-canvas.html?id={urllib.parse.quote(fixture['project_id'])}&{query}"
    native_browser = NativeBrowser.launch(browser)
    server.release_purge.clear()
    try:
        native_browser.set_environment(viewport)
        native_browser.navigate(url)
        deadline = time.monotonic() + 60
        driven = 0
        while len(server.results) <= before:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"history drawer validation timed out at {viewport}, after {driven} inputs")
            pending = native_browser.evaluate("({input:window.__historyInput, screenshot:window.__historyScreenshot})")
            request = pending.get("input")
            screenshot = pending.get("screenshot")
            if evidence_dir and screenshot:
                filename = f"{viewport[0]}x{viewport[1]}-{screenshot}.png"
                native_browser.capture_screenshot(Path(evidence_dir) / filename)
                native_browser.evaluate("window.__historyScreenshot = null")
            if request and request["id"] > driven:
                if evidence_dir and request.get("screenshot"):
                    filename = f"{viewport[0]}x{viewport[1]}-{request['screenshot']}.png"
                    native_browser.capture_screenshot(Path(evidence_dir) / filename)
                native_browser.native_click(request["selector"])
                driven = request["id"]
            else:
                time.sleep(0.035)
        result = {**server.results[before], "native_clicks": native_browser.operations}
        result["relevant_network"] = [
            item for item in native_browser.request_summaries
            if item["url"].endswith(("/meta", "/canvas", "/media/import", "/flush"))
        ]
        if not result["pass"]:
            result["uncaught_browser_errors"] = [
                item["params"]["exceptionDetails"] for item in native_browser.console_errors
                if item["method"] == "Runtime.exceptionThrown"
            ]
        return result
    finally:
        server.release_purge.set()
        native_browser.close()


def main():
    # 固定 stdout/stderr 为 UTF-8：本 runner 的输出（含中文 DOM 断言文本）会被
    # tests/test_generation_log_reuse_ui.py 以 UTF-8 解码；若按 locale（中文
    # Windows 为 GBK/cp936）编码会与之不匹配（或遇到 GBK 无法编码的字符直接崩溃）。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    browser = find_browser()
    with tempfile.TemporaryDirectory(prefix="firefly-issue12-history-") as root:
        runtime_root = (Path(root) / "runtime").resolve()
        projects_root = (Path(root) / "projects").resolve()
        runtime_root.mkdir()
        projects_root.mkdir()
        roots = {
            "FIREFLY_RUNTIME_ROOT": str(runtime_root),
            "FIREFLY_PROJECTS_ROOT": str(projects_root),
        }
        previous_roots = {name: os.environ.get(name) for name in roots}
        os.environ.update(roots)
        try:
            store = ProjectStore(projects_root, snapshot_delay=0)
            try:
                server = HistoryBrowserServer(store)
                try:
                    server.start()
                except BaseException:
                    server.httpd.server_close()
                    raise
                try:
                    print(json.dumps({"port": server.httpd.server_port, **roots}, ensure_ascii=False), file=sys.stderr, flush=True)
                    results = []
                    for viewport in VIEWPORTS:
                        fixture = seed_store(store)
                        results.append(launch(browser, server, viewport, fixture))
                finally:
                    server.close()
            finally:
                store.close()
        finally:
            for name, value in previous_roots.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    summary = {
        "issue": 12,
        "browser": str(browser),
        "viewports": VIEWPORTS,
        "runs": results,
        "pass": all(item.get("pass") for item in results),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
