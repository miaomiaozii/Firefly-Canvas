"""Tests for Issue #243: MCP streamable-HTTP endpoint (ADR 0022).

Covers:
- protocol subset: initialize (version negotiation + session id), ping,
  tools/list, tools/call, JSON-RPC error codes (-32601/-32602/-32600/-32700),
  batch rejection, GET 405
- three-level project arbitration (ADR 0022)
- materialized external Agent node (决议 Q12-a)
- confirmation gate on destructive tools (approve / reject / pending)
- canvas_updated broadcast after mutations + viewport targeted dispatch
- event recorder (dirty flag + persist interval aggregation)
- generate.wait timeout honoring (server core)
- #240 same-origin guard on the MCP endpoint
"""
import asyncio
import json
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main
from firefly_projects import ProjectStore
from app.core import CANVAS_TASKS, CANVAS_TASK_LOCK
from app.project_sessions import register_project_session, unregister_project_session
from app.routers import api_mcp
from app.routers.api_agent_tools import wait_for_task_core
from app.services.agent_host import agent_host_manager
from app.services.agent_tools_manifest import TOOL_NAMES
from tests.fake_agent_host import FakeAgentProcess, install_stub_pi_cli, restore_stub_pi_cli
from tests.test_canvas_viewport_485 import protocol_roundtrip, quiet_lifetime, open_socket


def run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def setUpModule():
    """Never let this module resolve the real pi CLI ('pi' -> pi.cmd)."""
    global _PREVIOUS_PI_CLI
    _PREVIOUS_PI_CLI = install_stub_pi_cli()


def tearDownModule():
    restore_stub_pi_cli(_PREVIOUS_PI_CLI)


class FakeTab:
    """In-memory canvas tab: records every text frame the server sends."""

    def __init__(self, client_id=None):
        self.client_id = client_id or f"client-{uuid.uuid4().hex[:8]}"
        self.sent = []

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    def sent_of(self, mtype):
        return [m for m in self.sent if m.get("type") == mtype]


class McpTestBase(unittest.TestCase):
    """Shared fixtures: temp store, loopback TestClient, one project."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="firefly-mcp-tests-")
        self.store = ProjectStore(Path(self.temp_dir.name) / "projects", snapshot_delay=0)
        self.previous_store = main.FIREFLY_PROJECT_STORE
        main.FIREFLY_PROJECT_STORE = self.store
        # sidecar-style client: loopback Host, no Origin (canvas-tools.ts form)
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8124")
        self.project = self.store.create_project("MCP Test")
        self.project_id = self.project["id"]
        self.tabs = []

    def tearDown(self):
        run_async(agent_host_manager.cleanup_all())
        for tab in self.tabs:
            unregister_project_session(tab)
            if tab in main.manager.active_connections:
                main.manager.active_connections.remove(tab)
            main.manager.connection_clients.pop(tab, None)
            main.manager.user_connections.pop(tab.client_id, None)
        self.client.close()
        self.store.close()
        main.FIREFLY_PROJECT_STORE = self.previous_store
        self.temp_dir.cleanup()

    # -- helpers -----------------------------------------------------------

    def open_tab(self, project_id=None):
        tab = FakeTab()
        pid = project_id or self.project_id
        register_project_session(tab, pid)
        main.manager.active_connections.append(tab)
        main.manager.connection_clients[tab] = tab.client_id
        main.manager.user_connections[tab.client_id] = tab
        self.tabs.append(tab)
        return tab

    def mcp(self, payload, project=""):
        url = f"/api/mcp?project={project}" if project else "/api/mcp"
        return self.client.post(url, json=payload)

    def tool_call(self, name, args, request_id=1, project=""):
        return self.mcp(
            {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
             "params": {"name": name, "args": args}},
            project=project,
        )

    def tool_result(self, resp):
        """Unpack an MCP tools/call result; asserts HTTP 200 + JSON-RPC ok."""
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertNotIn("error", body, body)
        return body["result"]

    def seed_external_agent_node(self, node_id="mcp-agent-seed"):
        """#350 后契约：共享外部节点不再被只读调用物化——测试直接预置归属节点。"""
        canvas = self.store.canvas(self.project_id)
        self.store.apply_mutations(self.project_id, [{"op": "upsert_node", "node": {
            "id": node_id, "type": "smart-agent", "title": "MCP 外部 Agent",
            "mcp_session": "test-mcp-session", "x": 0, "y": 0}}],
            base_revision=int(canvas.get("revision") or 0))
        return node_id

    def materialized_agent_node(self):
        canvas = self.store.canvas(self.project_id)
        nodes = [n for n in canvas.get("nodes", []) if n.get("type") == "smart-agent"]
        self.assertEqual(len(nodes), 1, f"expected exactly one materialized agent node, got {nodes}")
        return nodes[0]


class McpProtocolTests(McpTestBase):
    """Protocol subset behavior (pure JSON, no SSE)."""

    def test_initialize_negotiates_default_version_and_mints_session(self):
        resp = self.mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(resp.status_code, 200, resp.text)
        sid = resp.headers.get("mcp-session-id")
        self.assertTrue(sid, "Mcp-Session-Id header must be present")
        body = resp.json()
        self.assertEqual(body["jsonrpc"], "2.0")
        self.assertEqual(body["id"], 1)
        self.assertEqual(body["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(body["result"]["serverInfo"]["name"], "firefly-canvas")

    def test_initialize_echoes_client_session_id(self):
        resp = self.mcp({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}})
        minted = resp.headers.get("mcp-session-id")
        resp2 = self.client.post(
            "/api/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {}},
            headers={"Mcp-Session-Id": minted},
        )
        self.assertEqual(resp2.headers.get("mcp-session-id"), minted)

    def test_initialize_unsupported_version_negotiates_down(self):
        resp = self.mcp(
            {"jsonrpc": "2.0", "id": 4, "method": "initialize",
             "params": {"protocolVersion": "2099-01-01"}}
        )
        body = resp.json()
        self.assertEqual(body["result"]["protocolVersion"], "2025-06-18")

    def test_supported_version_is_kept(self):
        resp = self.mcp(
            {"jsonrpc": "2.0", "id": 5, "method": "initialize",
             "params": {"protocolVersion": "2025-03-26"}}
        )
        self.assertEqual(resp.json()["result"]["protocolVersion"], "2025-03-26")

    def test_ping(self):
        resp = self.mcp({"jsonrpc": "2.0", "id": 6, "method": "ping"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["result"], {})

    def test_tools_list_returns_full_surface_without_fake_get_selection(self):
        resp = self.mcp({"jsonrpc": "2.0", "id": 7, "method": "tools/list"})
        tools = resp.json()["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(names, TOOL_NAMES)
        self.assertEqual(len(tools), len(names), "tools/list must not contain duplicate names")
        # ADR 0022 已知缺口「假 canvas.get_selection」→ 摘除，不得再出现
        self.assertNotIn("canvas.get_selection", names)
        for expected in (
            "canvas.list_nodes", "canvas.get_node", "canvas.create_node",
            "canvas.update_node", "canvas.update_nodes", "canvas.duplicate", "canvas.delete_node", "canvas.connect", "canvas.search_projects",
            "canvas.disconnect", "canvas.view", "canvas.view_media", "canvas.edit_crop", "canvas.batch_edit", "canvas.edit_rotate", "canvas.edit_flip", "canvas.edit_outpaint", "canvas.edit_erase",
            "canvas.group_add", "canvas.group_remove", "canvas.ungroup",
            "generate.trigger", "generate.status", "generate.wait", "generate.preflight",
            "generate.request_batch", "generate.batch_status", "generate.stop_batch", "media.upload", "media.list", "media.star", "media.export", "media.delete",
            "models.list", "prompts.search", "viewport.focus", "viewport.zoom", "viewport.state", "ops.list", "ops.undo",
        ):
            self.assertIn(expected, names)
        # destructive tools must document the confirmation gate
        by_name = {t["name"]: t for t in tools}
        self.assertIn("确认门", by_name["canvas.delete_node"]["description"])
        self.assertIn("确认门", by_name["media.delete"]["description"])
        self.assertIn("每次都需人工批准", by_name["media.export"]["description"])
        # every tool has an inputSchema with required fields
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertIsInstance(tool["inputSchema"]["required"], list)

    def test_empty_resource_and_prompt_lists(self):
        init = self.mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init.json()["result"]["capabilities"], {"tools": {"listChanged": False}})
        sid = init.headers["Mcp-Session-Id"]
        for method, key in (("resources/list", "resources"),
                            ("resources/templates/list", "resourceTemplates"),
                            ("prompts/list", "prompts")):
            with self.subTest(method=method):
                payload = {"jsonrpc": "2.0", "method": method, "id": 8, "params": {}}
                resp = self.client.post("/api/mcp", json=payload, headers={"Mcp-Session-Id": sid})
                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertEqual(resp.json(), {"jsonrpc": "2.0", "id": 8, "result": {key: []}})
                self.assertEqual(resp.headers["Mcp-Session-Id"], sid)
                del payload["id"]
                notification = self.client.post("/api/mcp", json=payload, headers={"Mcp-Session-Id": sid})
                self.assertEqual(notification.status_code, 202, notification.text)
                self.assertEqual(notification.content, b"")
                self.assertEqual(notification.headers["Mcp-Session-Id"], sid)

    def test_unknown_method(self):
        resp = self.mcp({"jsonrpc": "2.0", "id": 8, "method": "resources/read"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["error"]["code"], -32601)

    def test_unknown_tool(self):
        resp = self.tool_call("canvas.get_selection", {}, project=self.project_id)
        self.assertEqual(resp.status_code, 200)
        result = resp.json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("Unknown tool", result["content"][0]["text"])

    def test_parse_error(self):
        resp = self.client.post("/api/mcp", content=b"{not json",
                                headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], -32700)

    def test_batch_request_rejected(self):
        resp = self.mcp([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                         {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
        self.assertEqual(resp.status_code, 400)
        error = resp.json()["error"]
        self.assertEqual(error["code"], -32600)
        self.assertEqual(error["message"], "MCP batch requests are not supported")

    def test_non_jsonrpc_message_rejected(self):
        resp = self.mcp({"hello": "world"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], -32600)

    def test_get_returns_405(self):
        resp = self.client.get("/api/mcp")
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.headers.get("allow"), "POST")


class McpProjectArbitrationTests(McpTestBase):
    """Three-level project arbitration (ADR 0022)."""

    def test_no_open_tabs_errors(self):
        result = self.tool_result(self.tool_call("canvas.list_nodes", {}))
        self.assertTrue(result["isError"])
        self.assertIn("没有打开的画布标签页", result["content"][0]["text"])

    def test_multiple_open_tabs_require_explicit_project(self):
        other = self.store.create_project("Second Project")
        self.open_tab()
        self.open_tab(project_id=other["id"])
        result = self.tool_result(self.tool_call("canvas.list_nodes", {}))
        self.assertTrue(result["isError"])
        self.assertIn("多个项目", result["content"][0]["text"])
        self.assertIn("?project=", result["content"][0]["text"])

    def test_single_open_tab_auto_resolved(self):
        self.open_tab()
        import json as _json
        r0 = self.tool_result(self.tool_call("canvas.create_node",
                       {"node": {"type": "prompt", "title": "t"}},
                       request_id=10))
        nid = _json.loads(r0["content"][0]["text"])["node_id"]  # #343
        result = self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=11))
        self.assertFalse(result["isError"], result)
        text = result["content"][0]["text"]
        self.assertIn(nid, text)

    def test_explicit_project_wins_over_single_tab(self):
        other = self.store.create_project("Explicit Target")
        self.open_tab()          # tab for self.project
        self.open_tab(project_id=other["id"])  # tab for the explicit target
        import json as _json
        ro = self.tool_result(self.tool_call("canvas.create_node",
                       {"node": {"type": "prompt"}},
                       request_id=12, project=other["id"]))
        other_id = _json.loads(ro["content"][0]["text"])["node_id"]  # #343：服务端生成
        rh = self.tool_result(self.tool_call("canvas.create_node",
                       {"node": {"type": "prompt"}},
                       request_id=12, project=self.project_id))
        home_id = _json.loads(rh["content"][0]["text"])["node_id"]
        # ambiguous without ?project=
        ambiguous = self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=13))
        self.assertTrue(ambiguous["isError"])
        self.assertIn("多个项目", ambiguous["content"][0]["text"])
        # explicit target returns only that project's nodes
        result2 = self.tool_result(
            self.tool_call("canvas.list_nodes", {}, request_id=14, project=other["id"]))
        text2 = result2["content"][0]["text"]
        self.assertIn(other_id, text2)
        self.assertNotIn(home_id, text2)

    def test_explicit_project_without_tab_errors(self):
        other = self.store.create_project("Never Opened")
        self.open_tab()
        result = self.tool_result(
            self.tool_call("canvas.list_nodes", {}, request_id=15, project=other["id"]))
        self.assertTrue(result["isError"])
        self.assertIn("没有打开的画布标签页", result["content"][0]["text"])


class McpHostedStoreReadTests(McpTestBase):
    def call(self, name, args, **overrides):
        headers = overrides.pop("headers", {})
        params = {"project": self.project_id, "node": "hosted-agent", "caller": "hosted", **overrides}
        return self.client.post(
            "/api/mcp", params=params, headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": name, "arguments": args}},
        )

    def test_store_reads_with_hosted_binding_and_no_tabs(self):
        png = BytesIO()
        Image.new("RGB", (8, 8), "red").save(png, format="PNG")
        asset = self.store.import_media(self.project_id, png.getvalue(), "sample.png", "image/png")["asset_id"]
        self.store.apply_mutations(self.project_id, [
            {"op": "upsert_node", "node": {"id": "hosted-agent", "type": "smart-agent"}},
            {"op": "upsert_node", "node": {"id": "stored-image", "type": "smart-image",
                                           "images": [{"asset_id": asset, "kind": "image"}]}},
        ], base_revision=0)
        before = self.store.canvas(self.project_id)
        sessions = dict(agent_host_manager.sessions)
        cases = (
            ("canvas.list_nodes", {}, "nodes", ["hosted-agent", "stored-image"]),
            ("canvas.get_node", {"node_id": "stored-image"}, "id", "stored-image"),
            ("canvas.search_projects", {"query": "MCP Test"}, "total", 1),
            ("canvas.view", {}, "node_count", 1),
            ("canvas.view_media", {"node_id": "stored-image"}, "kind", "image"),
            ("media.list", {}, "items", [asset]),
            ("chat.history", {}, "messages", []),
            ("chat.search", {"query": "absent"}, "hits", []),
            ("ops.list", {}, "operations", []),
        )
        for name, args, key, expected in cases:
            with self.subTest(tool=name):
                result = self.tool_result(self.call(name, args))
                self.assertFalse(result["isError"], result)
                blocks = {block["type"]: block for block in result["content"]}
                value = json.loads(blocks["text"]["text"])[key]
                if name == "canvas.list_nodes":
                    value = sorted(node["id"] for node in value)
                if name == "media.list":
                    value = [item["asset_id"] for item in value]
                if name in {"canvas.view", "canvas.view_media"}:
                    self.assertEqual(blocks["image"]["mimeType"], "image/png")
                    self.assertTrue(blocks["image"]["data"])
                self.assertEqual(value, expected)
        self.assertEqual(self.store.canvas(self.project_id), before)
        self.assertEqual(agent_host_manager.sessions, sessions)
        self.assertFalse((self.store.root / "ops.db").exists())

    def test_only_hosted_explicit_reads_bypass_legacy_arbitration(self):
        for overrides in ({"caller": "external"}, {"project": ""}):
            with self.subTest(overrides=overrides):
                result = self.tool_result(self.call("canvas.list_nodes", {}, **overrides))
                self.assertTrue(result["isError"])
                self.assertIn("没有打开的画布标签页", result["structuredContent"]["message"])
        other = self.store.create_project("Other Tab")
        self.open_tab(other["id"])
        self.store.apply_mutations(self.project_id, [
            {"op": "upsert_node", "node": {"id": "hosted-agent", "type": "smart-agent"}},
        ], base_revision=0)
        hosted = self.tool_result(self.call("canvas.list_nodes", {}))
        implicit = self.tool_result(self.call("canvas.list_nodes", {}, project=""))
        self.assertFalse(hosted["isError"], hosted)
        self.assertIn("hosted-agent", hosted["content"][0]["text"])
        self.assertFalse(implicit["isError"], implicit)
        self.assertNotIn("hosted-agent", implicit["content"][0]["text"])

    def test_project_binding_and_tool_validation_are_enforced_without_tabs(self):
        for tool, args, overrides, code, fragment in (
            ("canvas.list_nodes", {}, {"node": ""}, "INVALID_ARGUMENT", "node is required"),
            ("canvas.list_nodes", {}, {"turn_id": "forged"}, "INVALID_ARGUMENT", "turn_id cannot be supplied"),
            ("canvas.list_nodes", {"fields": None}, {}, "INVALID_ARGUMENT", "fields"),
            ("chat.history", {}, {"headers": {"X-Agent-Project": "other"}}, "PROJECT_MISMATCH", "X-Agent-Project"),
        ):
            with self.subTest(tool=tool, overrides=overrides):
                result = self.tool_result(self.call(tool, args, **overrides))
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["code"], code)
                self.assertIn(fragment, result["structuredContent"]["message"])
        for tool, args in (("canvas.list_nodes", {}), ("canvas.view_media", {"node_id": "image"}),
                           ("canvas.search_projects", {"query": "MCP Test"}), ("chat.search", {"query": "absent"})):
            with self.subTest(tool=tool):
                result = self.tool_result(self.call(tool, args, project="missing-project"))
                self.assertTrue(result["isError"])
                error = result["structuredContent"]
                self.assertEqual(error["code"], "PROJECT_NOT_FOUND")
                self.assertIn("?project=", error["hint"])
                self.assertNotIn("截图", error["hint"])
                self.assertNotIn("打开", error["hint"])

    def test_hosted_attribution_does_not_bypass_same_origin_checks(self):
        for headers in ({"origin": "http://evil.example"}, {"host": "10.0.0.5:8124"}):
            with self.subTest(headers=headers):
                result = self.call("canvas.list_nodes", {}, headers=headers)
                self.assertEqual(result.status_code, 403, result.text)

    def test_viewport_still_requires_ready_tab(self):
        for tool, args in (("viewport.state", {}), ("viewport.zoom", {"level": 1.5})):
            with self.subTest(tool=tool):
                result = self.tool_result(self.call(tool, args))
                self.assertTrue(result["isError"])
                error = result["structuredContent"]
                self.assertEqual(error["code"], "SERVER_NOT_READY")
                self.assertEqual(error["details"]["reason"], "VIEWPORT_NOT_READY")
                self.assertIn("打开", error["hint"])
                self.assertNotIn("截图", error["hint"])

    def test_mutators_and_runtime_previews_still_require_tab(self):
        for tool, args in (
            ("canvas.create_node", {"type": "smart-prompt"}),
            ("canvas.batch_prompt_edit", {"apply": False, "edits": [{"node_id": "prompt", "append": "new"}]}),
            ("canvas.batch_prompt_edit", {"apply": True, "diff_id": "diff-1"}),
            ("generate.status", {"task_id": "agent_img_missing"}),
            ("generate.wait", {"task_id": "agent_img_missing"}),
            ("generate.request_batch", {"plan_id": "plan-1"}),
            ("generate.stop_batch", {"batch_id": "batch-1"}),
            ("ops.undo", {"op_id": "op-1"}),
            ("plan.import_excel", {"attachment_id": "a" * 32}),
            ("plan.edit_preview", {"plan_id": "plan-1", "ops": [{"task_id": "task-1", "select": True}]}),
            ("plan.read_preview", {"plan_id": "plan-1", "generation": 1}),
            ("agent.present", {"action": "show", "kind": "plan", "title": "Plan",
                               "steps": [{"id": "step-1", "text": "Review"}]}),
        ):
            with self.subTest(tool=tool, args=args):
                result = self.tool_result(self.call(tool, args))
                self.assertTrue(result["isError"])
                error = result["structuredContent"]
                self.assertEqual(error["code"], "INVALID_ARGUMENT")
                self.assertIn("没有打开的画布标签页", error["message"])
                self.assertIn("在浏览器中打开该项目", error["hint"])
                self.assertNotIn("canvas.get_node", error["hint"])
                self.assertNotIn("截图", error["hint"])
        self.open_tab()
        result = self.tool_result(self.call("canvas.create_node", {"type": "smart-prompt"}))
        self.assertTrue(result["isError"])
        self.assertIn("hosted write requires an active turn", result["structuredContent"]["message"])
        self.assertEqual(self.store.canvas(self.project_id)["nodes"], [])


class McpToolBehaviorTests(McpTestBase):
    """Tool execution, materialization, broadcast, viewport, event recorder."""

    def test_tools_call_materializes_agent_node_once(self):
        # #350 后契约：只有写类工具无 node= 时才回退物化共享外部节点，且幂等。
        self.open_tab()
        first = self.tool_result(self.tool_call(
            "canvas.connect", {"edge": {"from": "prompt-1", "to": "image-1"}}, request_id=21))
        self.assertFalse(first["isError"], first)
        node = self.materialized_agent_node()
        self.assertTrue(node.get("mcp_session"), "agent node must carry its MCP session id")
        # a second call reuses (does not duplicate) the materialized node
        self.tool_result(self.tool_call(
            "canvas.connect", {"edge": {"from": "image-1", "to": "prompt-1"}}, request_id=22))
        canvas = self.store.canvas(self.project_id)
        self.assertEqual(
            len([n for n in canvas["nodes"] if n.get("type") == "smart-agent"]), 1)

    def test_create_node_and_get(self):
        self.open_tab()
        import json as _json
        result = self.tool_result(self.tool_call("canvas.create_node", {
            "node": {"type": "prompt", "title": "from mcp", "x": 5, "y": 6}
        }, request_id=31))
        nid = _json.loads(result["content"][0]["text"])["node_id"]  # #343：id 服务端生成
        self.assertFalse(result["isError"], result)
        self.assertIn(nid, result["content"][0]["text"])  # #343：返回体带服务端生成 id
        canvas = self.store.canvas(self.project_id)
        nodes = {n["id"]: n for n in canvas["nodes"]}
        self.assertEqual(nodes[nid]["type"], "prompt")
        result2 = self.tool_result(
            self.tool_call("canvas.get_node", {"node_id": nid}, request_id=32))
        self.assertIn("from mcp", result2["content"][0]["text"])

    def test_connect_and_disconnect(self):
        self.open_tab()
        result = self.tool_call("canvas.connect", {
            "edge": {"from": "conn-a", "to": "conn-b"}}, request_id=42)
        result = self.tool_result(result)
        self.assertFalse(result["isError"], result)
        canvas = self.store.canvas(self.project_id)
        self.assertTrue(any(
            str(e.get("from")) == "conn-a" and str(e.get("to")) == "conn-b"
            for e in canvas.get("connections", [])))
        # #357：disconnect 在 MCP 侧同样过服务端确认门——批准后才删。
        self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=43))
        agent_node_id = self.materialized_agent_node()["id"]
        session = run_async(agent_host_manager.get_or_create_session(
            self.project_id, agent_node_id))
        session.process = FakeAgentProcess(script=[])
        outcome = {}

        async def scenario():
            async def decide(sess, event):
                if event.get("type") == "confirm":
                    for handler in list(sess.confirm_handlers):
                        await handler(event["confirm_id"], True)
            agent_host_manager.on_event(session, decide)
            try:
                outcome["result"] = await api_mcp._impl_disconnect(
                    self.project_id, agent_node_id,
                    {"from_node": "conn-a", "to_node": "conn-b"})
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                session.event_handlers.remove(decide)

        run_async(scenario())
        self.assertNotIn("error", outcome, str(outcome.get("error")))
        canvas = self.store.canvas(self.project_id)
        self.assertFalse(any(
            str(e.get("from")) == "conn-a" and str(e.get("to")) == "conn-b"
            for e in canvas.get("connections", [])))

    def test_mutation_broadcasts_canvas_updated_to_tab(self):
        tab = self.open_tab()
        result = self.tool_result(self.tool_call("canvas.create_node",
                                                {"node": {"type": "prompt"}},
                                                request_id=51))
        self.assertFalse(result["isError"], result)
        frames = tab.sent_of("canvas_updated")
        self.assertTrue(frames, f"tab must receive canvas_updated, got: {tab.sent}")
        self.assertEqual(frames[-1]["canvas_id"], self.project_id)

    def test_agent_mutation_broadcast_carries_agent_source(self):
        """#375: 工具写入的 canvas_updated 必须带 source=="agent"，前端据此把
        合并前快照推进撤回栈（Ctrl+Z 才能撤掉 agent 写入）。"""
        tab = self.open_tab()
        result = self.tool_result(self.tool_call("canvas.create_node",
                                                {"node": {"type": "prompt"}},
                                                request_id=52))
        self.assertFalse(result["isError"], result)
        frames = tab.sent_of("canvas_updated")
        self.assertTrue(frames, f"tab must receive canvas_updated, got: {tab.sent}")
        self.assertEqual(frames[-1].get("source"), "agent", frames[-1])

    def test_default_broadcast_source_is_empty(self):
        """#375/#371 口径：不传 source 的默认广播帧 source 为空串——非 agent
        路径（用户级联/他人标签页）行为零变化，前端不会把它们推进撤回栈。"""
        tab = self.open_tab()
        run_async(main.manager.broadcast_canvas_updated(self.project_id, 123))
        frames = tab.sent_of("canvas_updated")
        self.assertTrue(frames, f"tab must receive canvas_updated, got: {tab.sent}")
        self.assertEqual(frames[-1].get("source"), "", frames[-1])

    def test_viewport_focus_targets_single_tab(self):
        self.store.apply_mutations(self.project_id, [{'op': 'upsert_node', 'node': {
            'id': 'viewport-prompt', 'type': 'smart-prompt', 'x': 10, 'y': 20,
        }}], base_revision=0)
        other = self.store.create_project('Other Project')
        with patch.object(main.app.router, 'lifespan_context', quiet_lifetime), patch(
            'subprocess.Popen', side_effect=AssertionError('native startup forbidden')
        ), TestClient(main.app, base_url='http://127.0.0.1') as client, ThreadPoolExecutor(max_workers=2) as pool:
            with open_socket(client, other['id'], 'canvas_other') as other_tab:
                result = self.tool_result(protocol_roundtrip(client, pool, self.project_id, 'focus',
                                                            {'node_id': 'viewport-prompt'}, transport='mcp'))
                self.assertFalse(result['isError'], result)
                body = json.loads(result['content'][0]['text'])
                self.assertTrue(body['dispatched'])
                self.assertEqual(body['node_id'], 'viewport-prompt')
                self.assertEqual(body['viewport'], {'x': -420, 'y': 73.5, 'scale': 1.75})
                from tests.test_canvas_viewport_485 import frame
                other_tab.send_text('ping')
                self.assertEqual(frame(other_tab), {'type': 'pong'})

    def test_viewport_zoom_without_ready_tab_rejects_without_cached_state(self):
        with patch.object(main.app.router, 'lifespan_context', quiet_lifetime), TestClient(
            main.app, base_url='http://127.0.0.1'
        ) as client, open_socket(client, self.project_id):
            from tests.test_canvas_viewport_485 import viewport_mcp
            for command, args in (('zoom', {'level': 1.5}), ('state', {})):
                result = self.tool_result(viewport_mcp(client, self.project_id, command, args))
                self.assertTrue(result['isError'], result)
                self.assertEqual(result['structuredContent']['code'], 'SERVER_NOT_READY')
                self.assertEqual(result['structuredContent']['details']['reason'], 'VIEWPORT_NOT_READY')

    def test_generate_wait_timeout_honored(self):
        task_id = "task-mcp-wait-test"
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id] = {
                "id": task_id, "type": "project-online-image",
                "project_id": self.project_id, "status": "running",
                "created_at": time.time(), "updated_at": time.time(),
                "result": None, "error": "",
            }
        try:
            t0 = time.time()
            res = run_async(wait_for_task_core(self.project_id, task_id, 1))
            elapsed = time.time() - t0
        finally:
            with CANVAS_TASK_LOCK:
                CANVAS_TASKS.pop(task_id, None)
        self.assertEqual(res["status"], "timeout")
        self.assertLess(elapsed, 5, "timeout=1 must be honored (not the old 120s default)")
        self.assertIn("1s", res["error"])

    def test_successful_call_is_recorded(self):
        self.open_tab()
        # drain any leftovers from other tests
        api_mcp.mcp_event_recorder.flush()
        self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=71))
        batch = api_mcp.mcp_event_recorder.flush()
        tools = [e["tool"] for e in batch]
        self.assertIn("canvas.list_nodes", tools)
        self.assertTrue(all(e["ok"] for e in batch if e["tool"] == "canvas.list_nodes"))

    def test_event_recorder_aggregates_within_interval(self):
        batches = []
        rec = api_mcp.McpEventRecorder(sink=batches.append, persist_interval_s=0.05)

        async def run():
            rec.record({"tool": "a"})
            rec.record({"tool": "b"})
            rec.record({"tool": "c"})
            await asyncio.sleep(0.25)

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(run())
        finally:
            loop.close()
        self.assertEqual(len(batches), 1, "one aggregated batch, not per-event flushes")
        self.assertEqual([e["tool"] for e in batches[0]], ["a", "b", "c"])
        self.assertTrue(all("ts" in e for e in batches[0]))

    def test_failed_call_is_recorded(self):
        # no open tab -> arbitration failure is also an event
        api_mcp.mcp_event_recorder.flush()
        result = self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=72))
        self.assertTrue(result["isError"])
        batch = api_mcp.mcp_event_recorder.flush()
        bad = [e for e in batch if not e["ok"]]
        self.assertTrue(bad, f"failure must be recorded, batch={batch}")
        self.assertIn("没有打开的画布标签页", bad[0]["error"])


class McpConfirmationGateTests(McpTestBase):
    """Destructive tools must pass the materialized confirmation gate.

    The gate is exercised on a single event loop: the destructive tool blocks
    in ``request_confirmation_core``, dispatches its confirm event to the
    owning session's event handlers, and the human's decision is delivered by
    invoking the gate's registered confirm handler directly (the same handler
    the WS stream endpoint calls on a real 'confirm' frame).

    Residual risk (recorded, not a code bug): the full WS round-trip — a real
    browser reading the confirm frame over the network and replying with the
    decision — cannot be driven under the starlette TestClient, whose single
    anyio portal serializes the in-flight gate request against a competing
    WS-frame read (verified by diagnostic: the confirm frame is written by the
    gate but only reaches the client-side reader at connection close). Production
    runs one loop with a real socket, so no such serialization exists. What is
    verified here is the dispatch mechanism the WS relies on (confirm event ->
    session.event_handlers) plus the gate's approve/reject/pending decision
    logic end to end through the real ``_impl_delete_node`` -> ``_confirm_gate``
    -> ``request_confirmation_core`` path.
    """

    def _setup_delete_scenario(self):
        self.open_tab()
        import json as _json
        res = self.tool_result(self.tool_call("canvas.create_node",
                                        {"node": {"type": "prompt"}},
                                        request_id=81))
        # #343：id 服务端生成，取返回值供 delete 断言。
        self.doomed_id = _json.loads(res["content"][0]["text"])["node_id"]
        # materialize the agent node + its session
        self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=82))
        agent_node_id = self.materialized_agent_node()["id"]
        session = run_async(agent_host_manager.get_or_create_session(
            self.project_id, agent_node_id))
        # get_or_create_session only returns the cached session while it is
        # running (live process) — mirror the real WS stream endpoint which
        # spawns the session, so the gate and this test see ONE session.
        session.process = FakeAgentProcess(script=[])
        return session, agent_node_id

    def _run_gated_delete(self, approve):
        """Run the real destructive tool through the confirmation gate on one
        event loop, delivering the human's decision via the gate's own confirm
        handler.

        ``approve`` is True/False to decide, or None to let the receipt window end.
        Returns (tool_result_dict | raised_exception, [confirm_events]).
        """
        from app.routers.api_mcp import _impl_delete_node
        session, agent_node_id = self._setup_delete_scenario()
        captured = []
        outcome = {}

        async def scenario():
            async def decide_handler(sess, event):
                captured.append(event)
                if event.get("type") == "confirm" and approve is not None:
                    for handler in list(sess.confirm_handlers):
                        await handler(event["confirm_id"], approve)
            agent_host_manager.on_event(session, decide_handler)
            try:
                outcome["result"] = await _impl_delete_node(
                    self.project_id, agent_node_id, {"node_id": self.doomed_id})
            except Exception as exc:
                outcome["error"] = exc
            finally:
                session.event_handlers.remove(decide_handler)

        run_async(scenario())
        confirms = [e for e in captured if e.get("type") == "confirm"]
        self.assertEqual(
            len(confirms), 1,
            f"gate must dispatch exactly one confirm event, got {captured}")
        self.assertEqual(confirms[0]["tool"], "canvas.delete_node")
        return (outcome.get("error") or outcome.get("result")), confirms

    def test_delete_node_approval(self):
        result, _ = self._run_gated_delete(approve=True)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result.get("node_id"), self.doomed_id)
        canvas = self.store.canvas(self.project_id)
        self.assertFalse(any(n.get("id") == self.doomed_id for n in canvas["nodes"]))
        # the owning tab saw the canvas_updated broadcast
        self.assertTrue(self.tabs[0].sent_of("canvas_updated"))

    def test_delete_node_rejection(self):
        outcome, _ = self._run_gated_delete(approve=False)
        self.assertIsInstance(outcome, api_mcp.McpToolError)
        self.assertIn("拒绝", str(outcome))
        canvas = self.store.canvas(self.project_id)
        self.assertTrue(any(n.get("id") == self.doomed_id for n in canvas["nodes"]),
                        "rejected deletion must not touch the canvas")

    def test_unwrapped_delete_node_stops_at_pending_confirmation(self):
        with patch.object(api_mcp, "CONFIRM_TIMEOUT_SECONDS", .01):
            outcome, confirms = self._run_gated_delete(approve=None)
        self.assertIsInstance(outcome, HTTPException)
        self.assertEqual(outcome.detail["code"], "CONFIRM_PENDING")
        self.assertEqual(outcome.detail["details"]["confirm_id"], confirms[0]["confirm_id"])
        self.assertEqual(outcome.detail["details"]["status"], "awaiting_confirmation")
        self.assertFalse(outcome.detail["retryable"])
        canvas = self.store.canvas(self.project_id)
        self.assertTrue(any(n.get("id") == self.doomed_id for n in canvas["nodes"]),
                        "pending confirmation must not delete")


class McpSameOriginTests(McpTestBase):
    """#240 guard applies to the MCP endpoint as well (ADR 0022 v1 boundary)."""

    def test_remote_origin_rejected(self):
        remote = TestClient(main.app, base_url="http://10.0.0.5:8124")
        try:
            resp = remote.post(
                "/api/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            self.assertEqual(resp.status_code, 403, resp.text)
        finally:
            remote.close()

    def test_cross_origin_browser_request_rejected(self):
        resp = self.client.post(
            "/api/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"origin": "http://evil.example"},
        )
        self.assertEqual(resp.status_code, 403, resp.text)



class McpNodeBinding350Tests(McpTestBase):
    """#350：&node= 精确绑定 + 只读工具绝不 upsert 画布节点。"""

    def test_readonly_call_does_not_upsert_agent_node(self):
        self.open_tab()
        before = [n for n in self.store.canvas(self.project_id).get("nodes", [])
                  if n.get("type") == "smart-agent"]
        result = self.tool_result(self.tool_call("canvas.list_nodes", {}, request_id=90))
        self.assertFalse(result.get("isError"), result)
        after = [n for n in self.store.canvas(self.project_id).get("nodes", [])
                 if n.get("type") == "smart-agent"]
        self.assertEqual(after, before, "#350：只读工具不得 upsert agent 节点")

    def test_write_without_node_falls_back_to_shared_node_once(self):
        self.open_tab()
        for rid in (91, 92):
            result = self.tool_result(self.tool_call(
                "canvas.connect",
                {"edge": {"from": "prompt-1", "to": "image-1"}}, request_id=rid))
            self.assertFalse(result.get("isError"), result)
        agents = [n for n in self.store.canvas(self.project_id).get("nodes", [])
                  if n.get("type") == "smart-agent"]
        self.assertEqual(len(agents), 1, "#350：无 node= 的写工具回退共享外部节点，且幂等")

    def test_node_param_binds_call_attribution(self):
        self.open_tab()
        canvas = self.store.canvas(self.project_id)
        self.store.apply_mutations(self.project_id, [{"op": "upsert_node", "node": {
            "id": "agent-ext-1", "type": "smart-agent", "title": "codex 绑定节点",
            "x": 0, "y": 0}}], base_revision=int(canvas.get("revision") or 0))
        resp = self.client.post(
            f"/api/mcp?project={self.project_id}&node=agent-ext-1",
            json={"jsonrpc": "2.0", "id": 93, "method": "tools/call",
                  "params": {"name": "canvas.create_node",
                             "args": {"node": {"type": "smart-prompt", "title": "bound"}}}})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertNotIn("error", body, body)
        data = json.loads(body["result"]["content"][0]["text"])
        node = next(n for n in self.store.canvas(self.project_id).get("nodes", [])
                    if n.get("id") == data["node_id"])
        # #350：归属语义由下方「不得再造共享外部节点」断言承担——createdBy* 盖章系超范围改动已 revert。
        titles = {n.get("title") for n in self.store.canvas(self.project_id).get("nodes", [])}
        self.assertNotIn("MCP 外部 Agent", titles,
                         "#350：带 node= 时不得再造共享外部节点")

    def test_node_param_confirm_card_targets_bound_node(self):
        self.open_tab()
        # 票面验收：带 node= 的确认卡片归属该节点（request_confirmation_core 收到
        # 的 agent_node_id 必须是绑定节点，而非外部共享节点）。
        canvas = self.store.canvas(self.project_id)
        self.store.apply_mutations(self.project_id, [{"op": "upsert_node", "node": {
            "id": "agent-ext-2", "type": "smart-agent", "title": "codex 绑定节点2",
            "x": 0, "y": 0}}], base_revision=int(canvas.get("revision") or 0))
        seen = {}
        import app.routers.api_mcp as _m
        prev = _m.request_confirmation_core

        async def spy(project_id, agent_node_id, tool, args, message, timeout_seconds=60):
            seen["agent_node_id"] = agent_node_id
            return {"approved": False, "reason": "rejected"}

        _m.request_confirmation_core = spy
        try:
            resp = self.client.post(
                f"/api/mcp?project={self.project_id}&node=agent-ext-2",
                json={"jsonrpc": "2.0", "id": 94, "method": "tools/call",
                      "params": {"name": "canvas.delete_node",
                                 "args": {"node_id": "image-1"}}})
        finally:
            _m.request_confirmation_core = prev
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(seen.get("agent_node_id"), "agent-ext-2",
                         "#350：确认门必须绑定到 node= 指定节点")



if __name__ == "__main__":
    unittest.main()
