"""Trusted brush import, live layer composition, and PNG evidence (#269, #666, #676)."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
from hashlib import sha256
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
COMPOSITE = "#layerCompositeCanvas"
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

    def shown_backing(self):
        # Inspect the displayed DOM surface, not the layer store or an offscreen export canvas.
        selectors = [COMPOSITE, "#previewCurrentImage", "#cropImage"]
        return self.browser.evaluate(f"""(async () => {{
            const isShown = el => el?.checkVisibility({{visibilityProperty: true, opacityProperty: true}})
                && el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0;
            const visible = {json.dumps(selectors)}.map(selector => document.querySelector(selector)).filter(isShown);
            const element = visible[0];
            const result = {{source: element?.id ?? null, visibleBackings: visible.map(el => el.id),
                brushShown: Boolean(isShown(document.querySelector({json.dumps(DRAW)})))}};
            if (!element) return result;
            let canvas = element;
            if (element instanceof HTMLImageElement) {{
                result.path = element.currentSrc ? new URL(element.currentSrc).pathname : '';
                canvas = document.createElement('canvas');
                canvas.width = element.naturalWidth;
                canvas.height = element.naturalHeight;
                if (!canvas.width || !canvas.height) return result;
                canvas.getContext('2d').drawImage(element, 0, 0);
            }}
            const {{width, height}} = canvas;
            const data = canvas.getContext('2d').getImageData(0, 0, width, height).data;
            const samples = {json.dumps(POINTS)}.map(([x, y]) => {{
                const offset = (Math.floor(y * height) * width + Math.floor(x * width)) * 4;
                return Array.from(data.subarray(offset, offset + 4));
            }});
            const hash = await crypto.subtle.digest('SHA-256', data);
            const rgbaSha256 = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('');
            return {{...result, size: [width, height], samples, rgbaSha256}};
        }})()""", await_promise=True)

    def check_shown_samples(self, label, colors):
        backing = self.shown_backing()
        expected = [list(color) if len(color) == 4 else [*color, 255] for color in colors]
        self.check(f"{label}: displayed backing pixels", backing.get("size") == list(IMAGE_SIZE)
                   and backing.get("samples") == expected,
                   {**backing, "expected": dict(zip(POINT_NAMES, expected))})
        return backing

    def check_layers_pixels(self, label, colors):
        shown = self.check_shown_samples(f"#676 {label}", colors)
        self.check(f"#676 {label}: composite replaces the original backing in Layers",
                   shown["visibleBackings"] == [COMPOSITE[1:]], shown["visibleBackings"])
        return shown["rgbaSha256"]

    def check_layers_mode_isolation(self, original_path, ink):
        self.mode("preview")
        # The transient preview is a compressed thumbnail, not the final original image.
        self.browser.wait_for(f"(() => {{const img = document.querySelector('#previewCurrentImage'); "
                              f"return img?.complete && img.naturalWidth > 0 && "
                              f"new URL(img.currentSrc).pathname === {json.dumps(original_path)};}})()")
        preview = self.check_shown_samples("#676 leaving Layers for Preview", (BASE_COLOR,) * len(POINTS))
        self.check("#676 Preview shows the original without Layers or brush backing",
                   preview["visibleBackings"] == ["previewCurrentImage"] and not preview["brushShown"], preview)
        self.mode("brush")
        brush = self.check_shown_samples("#676 leaving Layers for Brush", (BASE_COLOR,) * len(POINTS))
        self.check("#676 Brush shows the original under the editable draft, not Layers",
                   brush["visibleBackings"] == ["cropImage"] and brush["path"] == original_path
                   and brush["brushShown"], brush)
        restored = self.bitmap()
        self.check("import does not consume the editable brush draft", restored == ink, restored)
        self.mode("layers")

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

    def export(self, label, colors, shown_digest):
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
        exported_digest = sha256(rgba.tobytes()).hexdigest()
        self.check(f"#676 {label}: PNG equals the full displayed RGBA buffer", exported_digest == shown_digest,
                   {"displayedRgbaSha256": shown_digest, "exportedRgbaSha256": exported_digest})

    def check_layers_pixels_and_export(self, label, colors):
        digest = self.check_layers_pixels(label, colors)
        self.export(label, colors, digest)
        return digest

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
        button = ".layer-nudge:has(+ .layer-nudge)" if direction == "up" else ".layer-nudge + .layer-nudge"
        for _ in range(2):
            self.click(f"{self.row(id_)} {button}")
        rows = self.row_ids()
        self.check(f"moving {id_} {direction} changes the row order", rows == expected, rows)

    def drag_layer_before(self, id_, target, expected):
        source = self.observe("point", f"{self.row(id_)} .layer-drag", 0.5, 0.5)
        destination = self.observe("point", self.row(target), 0.5, 0.25)
        self.check("#676 drag handle and insertion point are unobscured", source and destination,
                   {"from": source, "to": destination})
        self.browser.evaluate("""(() => {
            window.layersOrderDrag = [];
            for (const type of ['dragstart', 'dragover']) {
                document.addEventListener(type, event => {
                    const row = event.target.closest('#layerList .layer-row');
                    if (event.isTrusted && row) window.layersOrderDrag.push([type, row.dataset.layerId]);
                }, {capture: true});
            }
        })()""")
        cdp = self.browser.cdp
        # Keep Chromium's trusted drag and its DataTransfer, but synchronize delivery to the target.
        cdp.command("Input.setInterceptDrags", {"enabled": True})
        event_start = len(cdp.events)
        try:
            self.mouse("mouseMoved", source)
            self.mouse("mousePressed", source, held=True)
            self.mouse("mouseMoved", {"x": source["x"] + 16, "y": source["y"]}, held=True)
            cdp.drain(0.25)
            data = next((event["params"]["data"] for event in cdp.events[event_start:]
                         if event.get("method") == "Input.dragIntercepted"), None)
            if data is None:
                raise RuntimeError("Chromium did not start a native layer drag")
            for event_type in ("dragEnter", "dragOver", "drop"):
                cdp.command("Input.dispatchDragEvent", {"type": event_type, **destination, "data": data})
        finally:
            self.mouse("mouseReleased", destination)
            cdp.command("Input.setInterceptDrags", {"enabled": False})
        events = self.browser.evaluate("window.layersOrderDrag")
        rows = self.row_ids()
        self.check("#676 a trusted drag to the upper half reorders the Layers rows",
                   ["dragstart", id_] in events and ["dragover", target] in events and rows == expected,
                   {"events": events, "rows": rows, "expectedRows": expected})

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
        base_colors = (BASE_COLOR,) * len(POINTS)
        red_colors = (RED, RED, BASE_COLOR, BASE_COLOR)
        blue_above_red = (RED, BLUE, BLUE, BASE_COLOR)
        red_above_blue = (RED, RED, BLUE, BASE_COLOR)
        red, ink = self.import_stroke("red", (0.10, 0.45), RED, {0, 1})
        red_digest = self.check_layers_pixels_and_export("first brush import", red_colors)
        self.check_layers_mode_isolation(original_path, ink)
        self.check_layers_pixels("return to Layers", red_colors)

        self.click("#layerAddBlankBtn")
        rows = self.row_ids()
        self.check("adding a blank layer stacks three rows", rows[1:] == [red, BASE_ID] and rows[0] not in rows[1:], rows)
        blank = rows[0]
        blank_digest = self.check_layers_pixels("add blank", red_colors)
        self.check("#676 blank layer leaves the entire display unchanged", blank_digest == red_digest,
                   {"before": red_digest, "after": blank_digest})
        blue, _ = self.import_stroke("blue", (0.25, 0.60), BLUE, {1, 2})
        initial = [blue, blank, red, BASE_ID]
        self.check("initial display order is blue, blank, red, base", self.row_ids() == initial, self.row_ids())
        self.check_layers_pixels_and_export("initial (blue above red)", blue_above_red)

        self.visibility((blue,), True)
        self.check_layers_pixels_and_export("blue hidden", red_colors)
        self.visibility((red,), True)
        self.check_layers_pixels_and_export("both brushes hidden", base_colors)
        self.export_enabled(True)
        self.visibility((blank, BASE_ID), True)
        self.export_enabled(False)
        self.check_layers_pixels("all layers hidden", ((0, 0, 0, 0),) * len(POINTS))
        self.visibility(tuple(initial), False)
        self.export_enabled(True)
        self.check_layers_pixels("visibility restored", blue_above_red)

        self.reorder(blue, "down", [blank, red, blue, BASE_ID])
        self.check_layers_pixels_and_export("red above blue after reorder", red_above_blue)
        self.reorder(blue, "up", initial)
        self.check_layers_pixels_and_export("blue back on top after reorder", blue_above_red)
        self.drag_layer_before(red, blue, [red, blue, blank, BASE_ID])
        self.check_layers_pixels_and_export("red above blue after drag", red_above_blue)

        self.click(f"{self.row(red)} .layer-del")
        rows = self.row_ids()
        self.check("#676 deleting red removes exactly its row", rows == [blue, blank, BASE_ID], rows)
        self.check_layers_pixels_and_export("red deleted", (BASE_COLOR, BLUE, BLUE, BASE_COLOR))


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
