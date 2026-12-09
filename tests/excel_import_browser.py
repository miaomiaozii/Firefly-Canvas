"""Issues #96 / #552：本地生产 ASGI + 真实 Chromium 的 Excel 导入验收。

通过浏览器 DOM 事件拖放工作簿和图片，编辑提示词，点击展开、重试及撤销。
覆盖无效输入、复导入命名空间、提交后响应丢失，以及重载后的节点、边和素材。

运行：python -B tests\\excel_import_browser.py
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectStore  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_browser as harness  # noqa: E402
from test_excel_importer import make_xlsx_bytes  # noqa: E402

CLIENT_SCRIPT = Path(__file__).resolve().parent / "excel_import_browser_client.js"

# 1 个主图（1 个子任务）+ 1 个 A+ 方案（2 个子任务）→ 3 任务
FIXTURE_SHEETS = {
    "图片方案A": [
        ["名称", "要求"],
        ["1、主图1", "整体产品图"],
        ["A+1、卖点模块1", "卖点特写"],
        ["A+1、场景模块2", "使用场景"],
    ],
}


def seed_store(store: ProjectStore) -> dict[str, str]:
    project = store.create_project("excel-import-e2e")
    return {
        "project_id": project["id"] if isinstance(project, dict) else project.id,
        "selected_text": "excel import e2e fixture",
    }


def verify_disk(projects: Path, project_id: str, persisted: dict) -> str:
    path = projects / project_id / "canvas.json"
    canvas = json.loads(path.read_text(encoding="utf-8"))
    nodes = {node["id"]: node for node in canvas["nodes"]}
    if (sorted(node["id"] for node in canvas["nodes"]) != sorted(persisted["ids"])
            or sorted(edge["id"] for edge in canvas["connections"]) != sorted(persisted["edges"])
            or nodes[persisted["promptId"]]["text"] != persisted["editedText"]
            or [img["asset_id"] for img in nodes[persisted["imageId"]]["images"]] != [persisted["assetId"]]):
        raise AssertionError(f"{path} did not persist the first import with the edited prompt and image")
    return f"落盘 canvas.json：revision={canvas['revision']}，仅保留首批节点、连接、提示词与素材引用"


def main() -> int:
    browser = harness.find_browser()
    xlsx = make_xlsx_bytes(FIXTURE_SHEETS)
    png = harness.image_bytes("excel prior node", (46, 92, 138))
    with tempfile.TemporaryDirectory(prefix="firefly-excel-e2e-") as root:
        projects = Path(root) / "projects"
        store = ProjectStore(projects, snapshot_delay=0.05)
        fixture = seed_store(store)
        print(f"excel e2e browser={browser} project={fixture['project_id']} xlsx_bytes={len(xlsx)}", flush=True)
        app = harness.load_production_app(Path(root) / "runtime", store)
        server = harness.ConversationBrowserServer(store, app, client_script=CLIENT_SCRIPT)
        server.start()
        print(f"excel e2e server listening on {server.base_url}", flush=True)
        try:
            try:
                result = harness.launch(
                    browser,
                    server,
                    (1280, 800),
                    fixture,
                    result_timeout=180,
                    extra_query={"xlsx": base64.b64encode(xlsx).decode("ascii"), "png": base64.b64encode(png).decode("ascii")},
                    extra_args=harness.OFFLINE_BROWSER_ARGS,
                )
                disk_check = verify_disk(projects, fixture["project_id"], result["persisted"])
                if server.conversation_requests or app.state.conversation_adapter_calls:
                    raise AssertionError("Excel browser flow unexpectedly used conversation routes or adapter")
            except (RuntimeError, AssertionError) as error:
                print(f"Excel 导入浏览器验收未通过：{error}")
                return 1
        finally:
            server.close()
            store.close()

    assertions = result.get("assertions") or []
    print(f"PASS: Excel 导入浏览器验收通过：{len(assertions)} 项浏览器断言全部通过。")
    for item in assertions:
        detail = f"（{item['detail']}）" if item.get("detail") else ""
        print(f"- {item['name']}{detail}")
    print(f"- {disk_check}")
    print("- 未触发对话路由或对话适配器")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
