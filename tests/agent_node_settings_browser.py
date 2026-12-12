"""#737 Agent node settings in a real browser: the autonomy choice persists across a reload.

The app comes from the shared loader and the pi host is fake. Any non-loopback connection or
non-browser child process is refused and fails the run (tests/browser_offline.py).
It runs on uvicorn: the node only unlocks its settings once its WebSocket connects, and the
conversation_browser bridge has no WebSocket.
"""
import json
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectStore  # noqa: E402
from tests import conversation_browser as harness  # noqa: E402
from tests.browser_offline import go_offline, install_fake_pi, prepare_fake_pi_env  # noqa: E402
from tests.native_browser import AsgiBrowserServer  # noqa: E402
from tools.browser_process import browser_popen  # noqa: E402
from tools.process_tree import kill_process_tree  # noqa: E402

CLIENT_SCRIPT = ROOT / "tests" / "agent_node_settings_browser_client.js"
CLIENT_URL = f"/tests/{CLIENT_SCRIPT.name}"
PAGE_PATH = "/static/smart-canvas.html"
RESULTS_PATH = "/__conversation_browser_results"
NODE_ID = "settings-agent"
VIEWPORT = (1424, 900)


async def _send_body(send, body: bytes, content_type: bytes, status: int = 200, headers=None):
    headers = [*(headers or [(b"content-type", content_type), (b"cache-control", b"no-store")])]
    headers.append((b"content-length", str(len(body)).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body, "more_body": False})


def page_app(app, results: list, done: threading.Event):
    """Production app plus the client script, injected into the canvas page, and a results sink."""
    client_js = CLIENT_SCRIPT.read_bytes()

    async def composed(scope, receive, send):
        path, method = scope.get("path", ""), scope.get("method", "GET")
        if scope["type"] != "http":
            await app(scope, receive, send)
        elif path == CLIENT_URL and method == "GET":
            await _send_body(send, client_js, b"text/javascript; charset=utf-8")
        elif path == RESULTS_PATH and method == "POST":
            chunks = []
            while True:
                message = await receive()
                chunks.append(message.get("body", b""))
                if message.get("type") != "http.request" or not message.get("more_body"):
                    break
            results.append(json.loads(b"".join(chunks).decode("utf-8")))
            done.set()
            await _send_body(send, b'{"ok": true}', b"application/json")
        elif path == PAGE_PATH:
            start, parts = {}, []

            async def capture(message):
                if message["type"] == "http.response.start":
                    start.update(message)
                else:
                    parts.append(message.get("body", b""))

            await app(scope, receive, capture)
            html = b"".join(parts).decode("utf-8", "replace")
            if int(start.get("status") or 500) != 200 or "</body>" not in html:
                raise RuntimeError(f"canvas page did not load: status={start.get('status')}")
            html = html.replace("</body>", f'<script src="{CLIENT_URL}"></script></body>', 1)
            headers = [(k, v) for k, v in start.get("headers") or [] if k.lower() != b"content-length"]
            await _send_body(send, html.encode("utf-8"), b"", headers=headers)
        else:
            await app(scope, receive, send)

    return composed


def run_agent_page(app, browser: Path, fixture: dict, timeout: float = 60, while_open=None) -> dict:
    """Run the canvas page once and return what the client reports.

    Checks that read the host session go in while_open: closing the server runs the lifespan
    shutdown, which drops the sessions.
    """
    results, done = [], threading.Event()
    server = AsgiBrowserServer(page_app(app, results, done)).start()
    process = None
    profile = Path(tempfile.mkdtemp(prefix="firefly-agent-settings-profile-"))
    try:
        query = urllib.parse.urlencode({
            "id": fixture["project_id"], "project": fixture["project_id"],
            "conversationProject": fixture["project_id"], "selectedText": "", "browserTest": "1",
        })
        process = browser_popen(
            [
                str(browser), "--headless=new", "--disable-gpu", "--disable-background-networking",
                "--disable-component-update", "--disable-extensions", "--no-first-run",
                "--no-default-browser-check", "--hide-scrollbars",
                f"--window-size={VIEWPORT[0]},{VIEWPORT[1]}", f"--user-data-dir={profile}",
                f"{server.base_url}{PAGE_PATH}?{query}",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT,
        )
        if not done.wait(timeout):
            raise RuntimeError(f"agent node settings result timed out after {timeout} s")
        if while_open is not None:
            while_open(results[-1])
        return results[-1]
    finally:
        if process is not None:
            kill_process_tree(process)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_process_tree(process)
        harness.remove_profile(profile)
        server.close()


def seed_store(store: ProjectStore) -> dict:
    project = store.create_project("Agent Node Settings Suite")
    store.apply_mutations(
        project["id"],
        [
            {"op": "upsert_node", "node": {"id": NODE_ID, "type": "smart-agent", "x": 470, "y": 140, "w": 382, "h": 360, "title": "Settings Agent", "agentGoal": ""}},
        ],
        base_revision=0,
    )
    store.flush(project["id"])
    return {"project_id": project["id"], "canvas_id": project["id"], "selected_text": ""}


def load_app(root: Path, store: ProjectStore):
    prepare_fake_pi_env(root)
    app = harness.load_production_app(root, store)
    module = app.state.issue13_module

    async def cli_unavailable():
        return {"installed": False, "logged_in": False, "message": "隔离浏览器测试未启用 CLI"}

    module.codex_status_core = cli_unavailable
    module.gemini_cli_status_core = cli_unavailable
    manager, _spawned = install_fake_pi("node-settings")
    return app, manager


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    browser = harness.find_browser()
    audit = go_offline(browser)
    with tempfile.TemporaryDirectory(prefix="agent-node-settings-project-") as root:
        store = ProjectStore(Path(root) / "projects", snapshot_delay=0)
        fixture = seed_store(store)
        app, manager = load_app(Path(root) / "runtime", store)
        sessions = {}

        def read_session(_result):
            session = manager.sessions.get(f"{fixture['project_id']}:{NODE_ID}")
            sessions["autonomy"] = None if session is None else session.autonomy

        try:
            result = run_agent_page(app, browser, fixture, while_open=read_session)
            if not result.get("pass"):
                raise RuntimeError(json.dumps(result, ensure_ascii=False, indent=2))
            node = next(n for n in store.open_project(fixture["project_id"])["canvas"]["nodes"] if n.get("id") == NODE_ID)
            checks = {
                "server node keeps autonomy=autonomous": node.get("autonomy") == "autonomous",
                "session autonomy follows the node": sessions.get("autonomy") == "autonomous",
                "nothing left the machine": not audit.refused,
            }
        finally:
            store.close()
    summary = {"viewport": VIEWPORT, "assertions": result.get("assertions"), "pythonChecks": checks,
               "refused": audit.refused, "pass": all(checks.values())}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
