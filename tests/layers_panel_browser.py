"""Trusted brush import, layer reordering, and composited PNG evidence (#269, #666)."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectStore
from tests import conversation_browser as harness
from tests.canvas_browser_runner_support import finish_run
from tests.native_browser import NativeBrowser, find_browser

CLIENT_SCRIPT = ROOT / "tests" / "layers_panel_browser_client.js"
IMAGE_SIZE = (640, 480)
BASE_COLOR = (60, 64, 96)
VIEWPORTS = [(1424, 900)]
BASE_ID = "layer-base"
NODE = '.image-node[data-id="edit-node"]'
PREVIEW = '#smartImageToolbarHost [data-image-toolbar-action="preview"]'
DRAW = "#editDrawCanvas"
IMPORT = "#layerImportBrushBtn"
EXPORT = "#layerExportBtn"
RED = (255, 45, 85)
BLUE = (0, 0, 255)
POINTS = [(0.15, 0.27), (0.32, 0.27), (0.55, 0.27), (0.90, 0.90)]
POINT_NAMES = ["red-only", "overlap", "blue-only", "untouched"]


def base_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", IMAGE_SIZE, BASE_COLOR).save(buffer, "PNG")
    return buffer.getvalue()


def _seed_layers_browser_project(store: ProjectStore) -> tuple[str, str]:
    project = store.create_project("Issue 269 Layers Panel")
    media = store.import_media(
        project["id"], base_png(), "layers-base.png", "image/png",
        {"type": "user_import", "name": "layers-base.png"},
    )
    store.apply_mutations(
        project["id"],
        [{
            "op": "upsert_node",
            "node": {
                "id": "edit-node",
                "type": "smart-image",
                "images": [{"asset_id": media["asset_id"], "kind": "image", "name": "layers-base.png"}],
            },
        }],
        base_revision=0,
    )
    store.flush(project["id"])
    return project["id"], media["asset_id"]


class Journey:
    def __init__(self, browser: NativeBrowser, downloads: Path, assertions: list[dict]):
        self.browser = browser
        self.downloads = downloads
        self.assertions = assertions

    def check(self, name, ok, actual):
        self.assertions.append({"name": name, "pass": bool(ok), "actual": actual})
        if not ok:
            raise AssertionError(name)

    def observe(self, method: str, *args):
        arguments = ", ".join(map(json.dumps, args))
        return self.browser.evaluate(f"window.layersPanelEvidence.{method}({arguments})")

    def events(self, start: int = 0):
        return self.browser.evaluate(f"window.layersPanelEvidence.events.slice({start})")

    def event_index(self):
        return self.browser.evaluate("window.layersPanelEvidence.events.length")

    def click(self, selector: str):
        self.browser.wait_for(f"document.querySelector({json.dumps(selector)})?.getClientRects().length")
        operation = self.browser.native_click(selector)
        if not operation["trusted"]:
            raise RuntimeError(f"untrusted click on {selector}")

    def mode(self, name: str):
        self.click(f'[data-image-edit-mode="{name}"]')

    def mouse(self, event_type: str, point: dict, *, held: bool = False):
        self.browser.cdp.command("Input.dispatchMouseEvent", {
            "type": event_type,
            **point,
            "button": "left" if held or event_type == "mouseReleased" else "none",
            "buttons": int(held),
            "clickCount": 1,
        })

    def row_ids(self):
        return [row["id"] for row in self.observe("rows")]

    @staticmethod
    def row(id_: str):
        return f'#layerList .layer-row[data-layer-id={json.dumps(id_)}]'

    def bitmap(self):
        return self.observe("brushBitmap", POINTS)

    def draw(self, x0: float, x1: float):
        self.browser.wait_for(f"window.layersPanelEvidence.point({json.dumps(DRAW)}, {x0}, 0.27)")
        points = [self.observe("point", DRAW, x0 + (x1 - x0) * i / 8, 0.27) for i in range(9)]
        if not all(points):
            raise RuntimeError("the brush path is clipped or obscured")
        # The editor prevents pointerdown's compatibility mouse events; observe pointer events instead.
        self.mouse("mouseMoved", points[0])
        self.mouse("mousePressed", points[0], held=True)
        try:
            for point in points[1:]:
                self.mouse("mouseMoved", point, held=True)
        finally:
            self.mouse("mouseReleased", points[-1])

    def import_stroke(self, name: str, xs: tuple[float, float], color: tuple[int, int, int], painted: set[int]):
        before = self.row_ids()
        start = self.event_index()
        self.mode("brush")
        self.click('[data-brush-tool="free"]')
        if name == "blue":
            self.click('#imageBrushTools button[onclick="clearEditDrawing()"]')
            # Seed only the second color: Chromium's picker is browser chrome, not a CDP page control.
            self.browser.evaluate("document.querySelector('#paintBrushColor').value = '#0000ff'")
        blank = self.bitmap()
        self.check(f"{name}: drawing canvas is blank and sized to the original",
                   blank["size"] == list(IMAGE_SIZE) and blank["alphaPixels"] == 0, blank)
        self.draw(*xs)
        ink = self.bitmap()
        expected = [list(color) + [255] if i in painted else [0, 0, 0, 0] for i in range(len(POINTS))]
        pointer = [e["type"] for e in self.events(start) if e["type"].startswith("pointer")]
        self.check(f"{name}: a trusted brush drag paints the intended locations",
                   pointer[:1] == ["pointerdown"] and "pointermove" in pointer and pointer[-1:] == ["pointerup"]
                   and ink["alphaPixels"] > 0 and ink["samples"] == expected,
                   {"pointer": pointer, **ink})
        self.mode("layers")
        rows = self.row_ids()
        self.check(f"{name}: switching to Layers keeps existing rows", rows == before, rows)
        self.click(IMPORT)
        clicks = [e["control"] for e in self.events(start) if e["type"] == "click"]
        self.check(f"{name}: trusted Brush → Layers → Import without Apply",
                   clicks == ["brush", "layers", "layerImportBrushBtn"], clicks)
        rows = self.row_ids()
        self.check(f"{name}: importing the brush adds one new top layer",
                   len(rows) == len(before) + 1 and rows[1:] == before and rows[0] not in before,
                   {"before": before, "after": rows})
        return rows[0], ink

    def export(self, label, colors):
        self.click(EXPORT)
        deadline = time.monotonic() + 10
        target = self.downloads / "layers-base_layers.png"
        # Chrome may reserve the final filename before replacing it with the completed download.
        while True:
            try:
                with Image.open(target) as image:
                    actual = [image.format, image.size]
                    rgba = image.convert("RGBA")
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"{label}: composited PNG did not finish downloading") from exc
                time.sleep(0.05)
        target.unlink()
        self.check(f"{label}: PNG size matches the original image", actual == ["PNG", IMAGE_SIZE], actual)
        for (x, y), name, color in zip(POINTS, POINT_NAMES, colors):
            pixel = rgba.getpixel((int(x * rgba.width), int(y * rgba.height)))
            self.check(f"{label}: {name} pixel", pixel == (*color, 255), {"expected": color, "actual": pixel})

    def visibility(self, ids: tuple[str, ...], hidden: bool):
        for id_ in ids:
            self.click(f"{self.row(id_)} .layer-vis")
        rows = self.observe("rows")
        self.check(f"visibility controls {'hide' if hidden else 'show'} {', '.join(ids)}",
                   all(any(row["id"] == id_ and row["hidden"] == hidden for row in rows) for id_ in ids), rows)

    def export_enabled(self, enabled: bool):
        disabled = self.browser.evaluate(f"document.querySelector({json.dumps(EXPORT)}).disabled")
        self.check(f"export is {'enabled' if enabled else 'disabled'}", disabled == (not enabled), disabled)

    def reorder(self, id_: str, direction: str, expected):
        # Trusted move buttons retain order/composition coverage when the scrolling list clips the drag target.
        button = ".layer-nudge:has(+ .layer-nudge)" if direction == "up" else ".layer-nudge + .layer-nudge"
        for _ in range(2):
            self.click(f"{self.row(id_)} {button}")
        rows = self.row_ids()
        self.check(f"moving {id_} {direction} changes the row order", rows == expected, rows)

    def run(self, url, original_path):
        self.browser.navigate(url)
        self.browser.wait_for(f"document.querySelector({json.dumps(NODE)})", timeout=20)
        self.check("canvas boot exposes edit-node", True, NODE)
        self.click(NODE)
        # Open once: reopening during polling invalidates the pending preview-to-original upgrade (#513).
        self.click(PREVIEW)
        self.browser.wait_for(f"(() => {{const i = window.layersPanelEvidence.original(); "
                              f"return i.open && i.loaded && i.src === {json.dumps(original_path)} && "
                              f"i.size[0] === {IMAGE_SIZE[0]} && i.size[1] === {IMAGE_SIZE[1]};}})()", timeout=30)
        self.check("editor opens with full-size original image", True, self.observe("original"))

        self.mode("layers")
        base = self.row_ids()
        self.check("layers mode shows the base layer row", base == [BASE_ID], base)
        self.click(IMPORT)
        rows = self.row_ids()
        self.check("importing without a brush draft does not create a layer", rows == base, rows)
        red, ink = self.import_stroke("red", (0.10, 0.45), RED, {0, 1})
        self.export("first brush import", (RED, RED, BASE_COLOR, BASE_COLOR))
        self.mode("brush")
        restored = self.bitmap()
        self.check("import does not consume the editable brush draft", restored == ink, restored)
        self.mode("layers")

        self.click("#layerAddBlankBtn")
        rows = self.row_ids()
        self.check("adding a blank layer stacks three rows", rows[1:] == [red, BASE_ID] and rows[0] not in rows[1:], rows)
        blank = rows[0]
        blue, _ = self.import_stroke("blue", (0.25, 0.60), BLUE, {1, 2})
        initial = [blue, blank, red, BASE_ID]
        self.check("initial display order is blue, blank, red, base", self.row_ids() == initial, self.row_ids())
        self.export("initial (blue above red)", (RED, BLUE, BLUE, BASE_COLOR))

        self.visibility((blue,), True)
        self.export("blue hidden", (RED, RED, BASE_COLOR, BASE_COLOR))
        self.visibility((red,), True)
        self.export("both brushes hidden", (BASE_COLOR,) * len(POINTS))
        self.export_enabled(True)
        self.visibility((blank, BASE_ID), True)
        self.export_enabled(False)
        self.visibility(tuple(initial), False)
        self.export_enabled(True)

        self.reorder(blue, "down", [blank, red, blue, BASE_ID])
        self.export("red above blue after reorder", (RED, RED, BLUE, BASE_COLOR))
        self.reorder(blue, "up", initial)
        self.export("blue back on top after reorder", (RED, BLUE, BLUE, BASE_COLOR))


def _run_layers_browser():
    # 固定 UTF-8：中文 Windows 默认 locale（GBK）会编码失败或产出门无法解码的输出。
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    executable = find_browser()
    runs: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="firefly-269-layers-") as root:
        root = Path(root)
        store = ProjectStore(root / "projects", snapshot_delay=0)
        project, asset = _seed_layers_browser_project(store)
        app = harness.load_production_app(root, store)
        server = harness.ConversationBrowserServer(store, app, client_script=CLIENT_SCRIPT)
        server.start()
        try:
            for viewport in VIEWPORTS:
                result = {"pass": False, "viewport": viewport, "assertions": [], "errors": []}
                runs.append(result)
                browser = None
                try:
                    browser = NativeBrowser.launch(executable)
                    browser.set_environment(viewport)
                    downloads = root / "downloads"
                    downloads.mkdir(exist_ok=True)
                    browser.cdp.command("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(downloads)})
                    url = f"{server.base_url}/static/smart-canvas.html?id={quote(project)}&browserTest=1"
                    original_path = f"/api/project-library/{quote(project)}/media/{quote(asset)}"
                    journey = Journey(browser, downloads, result["assertions"])
                    journey.run(url, original_path)
                    nodes = store.open_project(project)["canvas"]["nodes"]
                    images = [(node["id"], [image["asset_id"] for image in node.get("images", [])]) for node in nodes]
                    source_unchanged = Path(store.media_record(project, asset)["path"]).read_bytes() == base_png()
                    journey.check("layer import and export preserve the original node and source image",
                                  images == [("edit-node", [asset])] and source_unchanged,
                                  {"images": images, "source_unchanged": source_unchanged})
                    result["pass"] = True
                except AssertionError:
                    if not any(not entry["pass"] for entry in result["assertions"]):
                        raise
                except Exception as exc:
                    result["errors"].append(str(exc))
                finally:
                    if browser is not None:
                        browser.close()
        finally:
            server.close()
            store.close()
    print(json.dumps({"issue": 269, "browser": str(executable), "viewports": VIEWPORTS, "runs": runs,
                      "pass": bool(runs) and all(run["pass"] for run in runs)}, ensure_ascii=False))
    return finish_run("layers-panel", runs)


if __name__ == "__main__":
    raise SystemExit(_run_layers_browser())
