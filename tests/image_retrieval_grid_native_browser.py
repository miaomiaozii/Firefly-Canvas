"""#581: production canvas and Store, native Chromium, no provider or URL transport.

Run: python -B tests/image_retrieval_grid_native_browser.py --source-commit <revision> --artifacts-dir <outside-repo>
Synthetic provider and byte-stream gates control candidate arrival and failure.
HTTP result transport, range resumption and provider credentials are not tested.
Production task submission, checkpoints, polling and rendering run unchanged.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firefly_projects import ProjectStore
from tests import conversation_browser as harness
from tests import native_browser as native
from tests.image_generation_browser_fixture import (
    PROVIDER,
    retrieval_fixture_api_581 as api,
    retrieval_fixture_png_581 as tiny_png,
    retrieval_fixture_wait_task_581 as wait_task,
)

VIEWPORT = (1900, 1250)
NODES = {"single": 1, "multi": 4, "mixed": 4, "partial": 4, "inline-first": 4}
CASES = {**NODES, "settled": 1}
URL_CANDIDATES = {("single", 0), ("multi", 0), ("mixed", 2), ("inline-first", 2), ("settled", 0)}
FIXTURE_URL = "https://result.invalid/"

SAMPLE = r"""(id => {
    const node = document.querySelector(`.image-node[data-id="${id}"]`);
    if (!node) return null;
    const rect = e => {
        const {x, y, width, height} = e.getBoundingClientRect();
        return [x, y, width, height].map(v => Math.round(v * 100) / 100);
    };
    const cells = [...node.querySelectorAll('.generation-placeholder, .generation-filled-cell, .retrieval-slot, .retrieval-node .thumb-item')].map(e => ({
        kind: e.matches('.retrieval-slot') ? 'download' : e.matches('.generation-placeholder') ? 'generation' : 'saved',
        rect: rect(e),
        visible: e.checkVisibility(),
        text: e.innerText,
        image: e.querySelector('img')?.getAttribute('src') ?? null,
        retry: [...e.querySelectorAll('[data-retrieval-item]')].map(b => ({text: b.innerText, disabled: b.disabled})),
        phase: e.querySelector('.cell-stage-label')?.innerText ?? null,
    }));
    return {
        rect: rect(node), cells,
        pending: node.classList.contains('node-pending'),
        cancels: [...node.querySelectorAll('[data-node-cancel-task]')].filter(b => b.checkVisibility()).map(b => b.dataset.nodeCancelTask),
        status: node.querySelector('.retrieval-summary')?.innerText ?? null,
        retrievalOnly: Boolean(node.querySelector('.retrieval-node')),
    };
})"""


def launch_offline():
    popen = native.browser_popen
    with patch.object(native, "browser_popen", side_effect=lambda argv, **kw: popen(
        [*argv[:-1], *harness.OFFLINE_BROWSER_ARGS, "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", argv[-1]],
        **kw,
    )):
        return native.NativeBrowser.launch(native.find_browser())


def submit_retrieval_grid_fixture(base, store, project_id, name):
    status, result = api(base, "POST", f"/api/project-library/{project_id}/image-generation-tasks", {
        "prompt": f"fixture-{name}", "routing_mode": "manual", "provider_id": PROVIDER["id"],
        "model": PROVIDER["image_models"][0], "size": "1024x1024", "aspect_ratio": "1:1",
        "resolution": "1k", "quality": "auto", "n": CASES[name], "reference_asset_ids": [],
        "media_type": "image", "result_node_id": name, "idempotency_key": f"retrieval-581-{name}",
        "base_revision": store.open_project(project_id)["canvas"]["revision"],
    })
    if status != 202:
        raise AssertionError(f"{name} submission: {status} {result}")
    return result["task_id"]


def kinds(sample):
    return [cell["kind"] for cell in sample["cells"] if cell["visible"]]


def dims(rect):
    return rect[2:]


def same_geometry(before, after):
    old = [cell["rect"] for cell in before["cells"]]
    new = [cell["rect"] for cell in after["cells"]]
    return len(old) == len(new) and all(
        abs(a - b) <= 1 for old_rect, new_rect in zip(old, new) for a, b in zip(old_rect, new_rect)
    ) and all(abs(a - b) <= 1 for a, b in zip(before["rect"], after["rect"]))


def run_retrieval_grid_browser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts-dir", required=True, type=Path)
    parser.add_argument("--source-commit", required=True, help="commit used to prepare the source tree")
    args = parser.parse_args()
    artifacts = args.artifacts_dir.resolve()
    if artifacts.is_relative_to(ROOT):
        parser.error("--artifacts-dir must be outside the source checkout")
    artifacts.mkdir(parents=True, exist_ok=True)
    shots = artifacts / "screenshots"
    shots.mkdir(exist_ok=True)
    report = {"source": str(ROOT), "source_commit": args.source_commit, "assertions": [], "states": {}, "shots": []}

    def check(name, got, expected):
        report["assertions"].append({"name": name, "actual": got, "expected": expected, "ok": got == expected})

    releases = {(name, index): threading.Event() for name, count in CASES.items() for index in range(count)}
    entered = {name: 0 for name in CASES}
    fail_downloads = {FIXTURE_URL + name: threading.Event() for name, _ in URL_CANDIDATES}
    manual_retry_started = threading.Event()
    fail_manual_retry = threading.Event()
    settled_stream_calls = 0

    async def wait_gate(event):
        while not event.is_set():
            await asyncio.sleep(0.025)

    async def fake_generate(prompt, *_args, **_kwargs):
        name = prompt.removeprefix("fixture-")
        index = entered[name]
        entered[name] += 1
        await wait_gate(releases[name, index])
        if (name, index) in URL_CANDIDATES:
            return {"type": "url", "value": FIXTURE_URL + name}, {}
        png = tiny_png(f"{name}-{index}")
        return {"type": "b64", "value": base64.b64encode(png).decode(), "mime_type": "image/png"}, {}

    async def fake_stream(url, _path, item, persist):
        nonlocal settled_stream_calls
        gate = fail_downloads[url]
        item.update(downloaded_bytes=393216, total_bytes=10170000)
        persist()
        if url == FIXTURE_URL + "settled":
            settled_stream_calls += 1
            # The original download owns four transport attempts; the browser retry starts a new cycle.
            if settled_stream_calls > 4:
                gate = fail_manual_retry
                manual_retry_started.set()
        await wait_gate(gate)
        raise OSError("intentional fixture download failure")

    def release_all():
        for event in [*fail_downloads.values(), *releases.values(), fail_manual_retry]:
            event.set()

    def create_project(store, names):
        project_id = store.create_project("#581 private Chromium fixture")["id"]
        store.apply_mutations(project_id, [
            {"op": "upsert_node", "node": {"id": name, "type": "smart-image", "images": [],
             "x": 1350 if name == "inline-first" else 110 + (i % 2) * 620,
             "y": 110 if name == "inline-first" else 110 + (i // 2) * 530}}
            for i, name in enumerate(names)
        ], base_revision=0)
        store.flush(project_id)
        return project_id

    completed = False
    try:
        with tempfile.TemporaryDirectory(prefix="private-", dir=artifacts) as private_name:
            private = Path(private_name)
            isolated_env = {
                "FIREFLY_TEST_MODE": "1", "FIREFLY_RUNTIME_ROOT": str(private / "runtime"),
                "FIREFLY_PROJECTS_ROOT": str(private / "projects"), "FIREFLY_QUALITY_GATE_BROWSER_USERPROFILE": str(private / "user"),
                "NO_PROXY": "127.0.0.1,localhost", "TMP": str(private), "TEMP": str(private),
                "FIREFLY_PROVIDER_GENERATION_MAX_CONCURRENCY": str(sum(CASES.values())),
            }
            with patch.dict(os.environ, isolated_env), patch.object(tempfile, "tempdir", str(private)), contextlib.ExitStack() as stack:
                store = ProjectStore(private / "projects", snapshot_delay=0)
                stack.callback(store.close)
                project_id = create_project(store, NODES)
                app = harness.load_production_app(private, store, runtime_root=private / "runtime", projects_root=store.root)
                production = app.state.issue13_module
                production.load_api_providers = lambda: [PROVIDER]
                production.api_headers = lambda *args, **kwargs: {}
                production.generate_ai_image = fake_generate
                from app.services import result_downloads

                stack.enter_context(patch.object(result_downloads, "stream_result", fake_stream))
                stack.enter_context(patch.object(result_downloads, "BACKOFF", (0, 0, 0)))
                server = stack.enter_context(native.AsgiBrowserServer(app))
                stack.callback(release_all)
                browser = launch_offline()
                stack.callback(browser.close)
                report["browser"] = browser.cdp.command("Browser.getVersion")
                report["server"] = server.base_url
                report["project_id"] = project_id
                tasks = {}
                for name, count in NODES.items():
                    tasks[name] = submit_retrieval_grid_fixture(server.base_url, store, project_id, name)
                    wait_task(server.base_url, project_id, tasks[name], {"running"})
                    deadline = time.monotonic() + 15
                    while entered[name] != count:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"{name}: provider called {entered[name]}/{count} times")
                        time.sleep(0.02)
                report["task_ids"] = tasks
                browser.set_environment(VIEWPORT)

                def open_canvas(id_):
                    quoted = urllib.parse.quote(id_)
                    browser.navigate(f"{server.base_url}/static/smart-canvas.html?id={quoted}&project={quoted}&project_mode=1")

                open_canvas(project_id)

                def record(name, step, ready):
                    expression = f"({SAMPLE})({json.dumps(name)})"
                    try:
                        native.wait_state(browser, f"(s => Boolean(s && ({ready})))({expression})", 25, step)
                    except TimeoutError:
                        report["states"][f"{step}-timeout"] = browser.evaluate(expression)
                        raise
                    sample = browser.evaluate(expression)
                    report["states"][step] = sample
                    return sample

                def snap(name):
                    path = browser.capture_screenshot(shots / f"{name}.png")
                    report["shots"].append(path.relative_to(artifacts).as_posix())

                before = {}
                for name, count in NODES.items():
                    before[name] = record(name, f"{name}-generating", "s.cancels.length > 0 && s.cells.length > 0")
                    check(f"{name}: pure n={count} cells", kinds(before[name]), ["generation"] * count)
                    check(f"{name}: initial generation Cancel", before[name]["cancels"], [tasks[name]])
                snap("01-generating")

                releases["partial", 0].set()
                releases["inline-first", 3].set()
                partial = record("partial", "partial-inline", "s.cells.some(c => c.kind === 'saved')")
                check("partial inline: one saved then three generating", kinds(partial), ["saved", "generation", "generation", "generation"])
                check("partial inline: stable geometry", same_geometry(before["partial"], partial), True)
                check("partial inline: Cancel continues", partial["cancels"], [tasks["partial"]])
                inline_first = record("inline-first", "out-of-order-inline", "s.cells.some(c => c.kind === 'saved')")
                check("out-of-order first inline: saved occupies candidate index 3", kinds(inline_first), ["generation", "generation", "generation", "saved"])
                check("out-of-order first inline: stable geometry", same_geometry(before["inline-first"], inline_first), True)
                snap("02-partial-inline")

                releases["inline-first", 2].set()
                inline_mixed = record("inline-first", "inline-then-url", "s.cells.some(c => c.kind === 'download' && c.text.includes('MB')) && s.cells.some(c => c.kind === 'saved')")
                check("inline then URL: download index 2, saved index 3", kinds(inline_mixed), ["generation", "generation", "download", "saved"])
                releases["mixed", 2].set()
                releases["multi", 0].set()
                releases["single", 0].set()
                mixed_url = record("mixed", "mixed-first-url", "s.cells.some(c => c.kind === 'download' && c.text.includes('MB'))")
                listing_path = f"/api/project-library/{project_id}/image-result-downloads"
                status, listing = api(server.base_url, "GET", listing_path)
                check("real retrieval listing is readable", status, 200)
                mixed_group = next(group for group in listing["groups"] if group["task_id"] == tasks["mixed"])
                check("first mixed URL has public arrival index 0", [item["index"] for item in mixed_group["items"]], [0])
                report["mixed_first_public_items"] = mixed_group["items"]
                releases["mixed", 3].set()
                mixed = record("mixed", "mixed-url-inline", "s.cells.some(c => c.kind === 'download' && c.text.includes('MB')) && s.cells.some(c => c.kind === 'saved')")
                multi = record("multi", "multi-downloading", "s.cells.some(c => c.kind === 'download' && c.text.includes('MB'))")
                single = record("single", "single-downloading", "s.cells.some(c => c.kind === 'download' && c.text.includes('MB'))")
                snap("03-active-downloads")
                active = {"single": single, "multi": multi, "mixed": mixed, "inline-first": inline_mixed}
                check("active n=4: one download and exactly three generating", kinds(multi), ["download", "generation", "generation", "generation"])
                check("out-of-order URL: download occupies candidate index 2", kinds(mixed_url), ["generation", "generation", "download", "generation"])
                check("mixed n=4: download index 2, saved index 3", kinds(mixed), ["generation", "generation", "download", "saved"])
                for name, sample in active.items():
                    check(f"{name}: pending during checkpoint", sample["pending"], True)
                    check(f"{name}: unchanged active cell and node geometry", same_geometry(before[name], sample), True)
                    check(f"{name}: correct active Cancel", sample["cancels"], [] if name == "single" else [tasks[name]])
                    card = next(cell for cell in sample["cells"] if cell["kind"] == "download")
                    check(f"{name}: reports downloading and megabytes", bool(re.search(r"下载中|Downloading", card["text"])) and "0.4 MB / 9.7 MB" in card["text"], True)
                    check(f"{name}: reports remaining time", bool(re.search(r"剩余|remaining", card["text"])), True)
                    check(f"{name}: retry affordance while downloading", len(card["retry"]) == 1 and bool(re.search(r"重新取回|Retrieve again", card["retry"][0]["text"])) and card["retry"][0]["disabled"], True)
                check("active n=1: exactly one retrieval cell", kinds(single), ["download"])
                check("active n=1: cell size preserved", dims(single["cells"][0]["rect"]), dims(before["single"]["cells"][0]["rect"]))

                queue_service = result_downloads.downloads(production)
                canvas = store.open_project(project_id)["canvas"]
                checkpoint_index = {}
                for name in active:
                    history = next(h for h in canvas["history"] if h.get("task_id") == tasks[name])
                    queue = queue_service.load(history["id"], project_id)
                    checkpoint_index[name] = [item.get("candidate_index") for item in queue["items"] if item.get("url")]
                    node = next(n for n in canvas["nodes"] if n["id"] == name)
                    check(f"{name}: Store owns active download checkpoint", any(p.get("taskId") == tasks[name] and p.get("download", {}).get("history_id") == history["id"] for p in node.get("pendingTasks", [])), True)
                check("durable candidate indices do not follow URL arrival order", checkpoint_index,
                      {"single": [0], "multi": [0], "mixed": [2], "inline-first": [2]})
                _, active_listing = api(server.base_url, "GET", listing_path)
                by_task = {group["task_id"]: group for group in active_listing["groups"]}
                check("listing: each original generation still active at checkpoint",
                      {name: by_task[tasks[name]].get("generation_active") for name in active},
                      dict.fromkeys(active, True))

                # The old mixed listing can contain duplicate arrival indices and reject the entire
                # refresh. A separate project keeps the settled control independent of that bug.
                settled_project = create_project(store, ["settled"])
                settle_task = submit_retrieval_grid_fixture(server.base_url, store, settled_project, "settled")
                wait_task(server.base_url, settled_project, settle_task, {"running"})
                open_canvas(settled_project)
                record("settled", "settle-control-generating", "s.cancels.length === 1 && s.cells.length === 1")
                releases["settled", 0].set()
                record("settled", "settle-control-downloading", "s.cells.some(c => c.kind === 'download' && c.text.includes('MB'))")
                fail_downloads[FIXTURE_URL + "settled"].set()
                terminal = wait_task(server.base_url, settled_project, settle_task, {"download_failed"})
                check("settled: real generation task ended with recoverable download failure", terminal["status"], "download_failed")
                settled_listing = f"/api/project-library/{settled_project}/image-result-downloads"

                def settled_group():
                    _, listing = api(server.base_url, "GET", settled_listing)
                    return next(group for group in listing["groups"] if group["task_id"] == settle_task)

                check("listing: settled original generation no longer active", settled_group().get("generation_active"), False)
                settled = record("settled", "single-settled-live", "s.cells.some(c => c.kind === 'download' && c.retry.some(b => !b.disabled))")
                check("settled: original retrieval view only", [settled["retrievalOnly"], kinds(settled), settled["cancels"]], [True, ["download"], []])
                check("settled: original generated + one awaiting retrieval", bool(re.search(r"原图已生成\s*·\s*1 张待取回|Original generated\s*·\s*1 awaiting retrieval", settled["status"] or "")), True)
                check("settled: retry enabled", [b["disabled"] for b in settled["cells"][0]["retry"]], [False])
                check("settled: legacy singleton dimensions", dims(settled["cells"][0]["rect"]), [260, 212])
                snap("04-settled-live")
                browser.native_click('.image-node[data-id="settled"] .retrieval-slot [data-retrieval-item]:not(:disabled)')
                if not manual_retry_started.wait(15):
                    raise TimeoutError("browser retry did not enter the real download queue")
                retry_group = settled_group()
                report["manual_retry_group"] = retry_group
                check("listing: retry downloading without restarting original generation",
                      [retry_group["status"], retry_group["items"][0]["status"], retry_group.get("generation_active")],
                      ["generated_pending_download", "downloading", False])
                retry = record("settled", "single-settled-retrying", "s.cells.some(c => c.kind === 'download' && c.retry.some(b => b.disabled) && /下载中|Downloading/.test(c.text))")
                check("settled retry: retains legacy retrieval geometry and no Cancel",
                      [retry["retrievalOnly"], kinds(retry), retry["cancels"], same_geometry(settled, retry)],
                      [True, ["download"], [], True])
                snap("05-settled-retrying")
                fail_manual_retry.set()
                record("settled", "single-settled-retry-finished", "s.cells.some(c => c.kind === 'download' && c.retry.some(b => !b.disabled))")
                open_canvas(settled_project)
                reloaded = record("settled", "single-settled-reloaded", "s.cells.some(c => c.kind === 'download' && c.retry.some(b => !b.disabled))")
                check("settled: reload retains retrieval shape and action", [reloaded["retrievalOnly"], kinds(reloaded), reloaded["cancels"], dims(reloaded["cells"][0]["rect"])], [True, ["download"], [], [260, 212]])
                snap("06-settled-reloaded")
                report["console_errors"] = browser.console_errors
                report["requests"] = browser.request_summaries
                external = sorted({row["url"] for row in browser.request_summaries
                                   if row["url"].startswith(("http:", "https:", "ws:", "wss:"))
                                   and not row["url"].startswith(server.base_url + "/")})
                check("no external browser requests", external, [])
                release_all()
                for task_id in tasks.values():
                    wait_task(server.base_url, project_id, task_id, {"succeeded", "download_failed", "failed"})
        completed = True
    finally:
        report["completed"] = completed
        report["pass"] = completed and all(check["ok"] for check in report["assertions"])
        (artifacts / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    failures = [check["name"] for check in report["assertions"] if not check["ok"]]
    print(json.dumps({"pass": report["pass"], "assertions": len(report["assertions"]), "failures": failures, "report": str(artifacts / "report.json")}, ensure_ascii=False))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(run_retrieval_grid_browser())
