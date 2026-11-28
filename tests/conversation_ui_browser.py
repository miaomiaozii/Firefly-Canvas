"""Exercise empty, completed and failed legacy history through the shipped canvas."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectStore
from tests import conversation_browser as harness


CLIENT_SCRIPT = ROOT / "tests" / "conversation_ui_browser_client.js"
VIEWPORT = (1424, 805)


def seed_store(store: ProjectStore) -> dict[str, str]:
    project = store.create_project("Conversation UI Suite")
    pid = project["id"]
    asset = store.import_media(pid, harness.image_bytes("REF-IMG", (120, 180, 200)), "reference.png", "image/png")
    history = {
        "conv-main": [
            {"id": "ui-user", "role": "user", "status": "completed", "text": "请查看直连图片。",
             "request_id": "ui-completed-history", "created_at": 1,
             "references": [{"asset_id": asset["asset_id"], "kind": "image"}]},
            {"id": "ui-assistant", "role": "assistant", "status": "completed", "text": "已看到你直连的参考图片。",
             "request_id": "ui-completed-history", "created_at": 2},
        ],
        "conv-failed": [
            {"id": "ui-failed", "role": "user", "status": "failed", "text": "这条历史消息没有得到回复。",
             "request_id": "ui-failed-history", "created_at": 3},
        ],
        "conv-empty": [],
    }
    image_node = {
        "id": "img-ref",
        "type": "smart-image",
        "x": 30,
        "y": 160,
        "w": 180,
        "h": 194,
        "images": [{"asset_id": asset["asset_id"], "name": asset["name"], "mime_type": asset["mime_type"]}],
    }
    store.apply_mutations(
        pid,
        [
            *(
                {"op": "upsert_node", "node": {
                    "id": node_id, "type": "smart-conversation", "x": 240 + index * 400, "y": 160,
                    "w": 380, "h": 300, "messages": messages,
                    "conversation_adapter": {"provider": "synthetic", "model": "historical-model"},
                }}
                for index, (node_id, messages) in enumerate(history.items())
            ),
            {"op": "upsert_node", "node": image_node},
            {"op": "upsert_edge", "edge": {"from": "img-ref", "to": "conv-main", "kind": "input"}},
        ],
        base_revision=0,
    )
    store.flush(pid)
    return {"project_id": pid, "selected_text": ""}


def main():
    browser = harness.find_browser()
    with tempfile.TemporaryDirectory(prefix="firefly-ui-") as root:
        store = ProjectStore(Path(root) / "projects", snapshot_delay=0)
        fixture = seed_store(store)
        project_id = fixture["project_id"]
        before = store.open_project(project_id)["canvas"]
        app = harness.load_production_app(Path(root) / "app", store)
        server = harness.ConversationBrowserServer(store, app, client_script=CLIENT_SCRIPT)
        server.start()
        try:
            result = harness.launch(browser, server, VIEWPORT, fixture, extra_args=harness.OFFLINE_BROWSER_ARGS)
            final = harness.checked_legacy_result(server, result, project_id, before)
        finally:
            server.close()
            store.close()
    print(json.dumps(final, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
