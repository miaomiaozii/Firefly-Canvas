"""Startup-only repair of settled Browser image downloads whose private ID went stale (#641)."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import stat
import struct

from PIL import Image

from firefly_projects import ProjectStoreError, _file_sha256, _write_json_atomic

_HISTORY_ID = re.compile(r"generation-[a-f0-9]{32}")
_TASK_ID = re.compile(r"project_img_[a-f0-9]{32}")
_ITEM_ID = re.compile(r"[a-f0-9]{32}")
_OUTPUT_ID = re.compile(r"output-[a-f0-9]{32}")
_ASSET_ID = re.compile(r"[a-f0-9]{64}")
_IMAGE_MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
_PROOF_ERRORS = (OSError, ValueError, RecursionError, ProjectStoreError)
_DOWNLOAD_STATES = ("succeeded", "generated_pending_download", "download_failed")


def _matches_repair_id(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique_repair_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key in repair evidence")
        result[key] = value
    return result


def _finite_repair_json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number in repair evidence")
    return number


def _repair_file_stat(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("repair evidence must be a singly linked regular file")
    return info


def _read_repair_primary(path):
    _repair_file_stat(path)
    with path.open(encoding="utf-8") as handle:
        document = json.load(handle, object_pairs_hook=_unique_repair_json_keys,
                             parse_float=_finite_repair_json_float, parse_constant=_finite_repair_json_float)
    if not isinstance(document, dict):
        raise ValueError("invalid repair document")
    return document


def _repair_entries_by_id(items, field, pattern=None):
    if not isinstance(items, list):
        raise ValueError("invalid repair entries")
    result = {}
    for item in items:
        ident = item.get(field) if isinstance(item, dict) else None
        if (not isinstance(ident, str) or not ident.strip() or ident in result
                or (pattern and not _matches_repair_id(pattern, ident))):
            raise ValueError("ambiguous repair identity")
        result[ident] = item
    return result


def _repair_history_task(row):
    task = row.get("task_id")
    return task if row.get("taskId", task) == task else None


def _repair_image_occurrence(output):
    output_id, asset, order = (output.get(k) for k in ("output_id", "asset_id", "output_order"))
    if (not _matches_repair_id(_OUTPUT_ID, output_id) or not _matches_repair_id(_ASSET_ID, asset)
            or type(order) is not int or order < 0):
        raise ValueError("invalid saved image occurrence")
    return output_id, asset, order


def _repair_has_blocking_state(row):
    return any(row.get(key) for key in ("download_restored", "restored", "originalDeleted",
                                       "deletedOutputTombstones", "deletedReferenceTombstones",
                                       "result_detached_reason", "submission_unknown", "bound_image_poll", "image_poll"))


def _repair_superseded_by_rerun(row, rows, tasks, node, images):
    finished = row.get("completed_at")
    if type(finished) is not int or finished <= 0:
        return False
    for later in rows.values():
        task, started, completed = _repair_history_task(later), later.get("created_at"), later.get("completed_at")
        if (later.get("result_node_id") != node["id"] or task == _repair_history_task(row)
                or not _matches_repair_id(_TASK_ID, task) or tasks[task] != 1
                or not _matches_repair_id(_HISTORY_ID, later["id"])
                or later.get("type") != "online-image" or later.get("status") != "succeeded"
                or type(started) is not int or type(completed) is not int or not finished <= started <= completed
                or completed == finished or _repair_has_blocking_state(later)):
            continue
        later_outputs = _repair_entries_by_id(later.get("outputs"), "output_id", _OUTPUT_ID)
        if images and images.keys() == later_outputs.keys() and all(
                output.get("kind") == "image"
                and _repair_image_occurrence(output) == _repair_image_occurrence(images[ident])
                for ident, output in later_outputs.items()):
            return True
    return False


def _verified_image_size(store, project_dir, index, asset, item, public):
    record = index.get(asset)
    if not isinstance(record, dict):
        return None
    filename, size = record.get("filename"), record.get("size")
    if (record.get("kind") != "image" or record.get("asset_id") != asset or record.get("sha256") != asset
            or not isinstance(filename, str) or not re.fullmatch(asset + r"\.[a-z0-9]{1,10}", filename)
            or type(size) is not int or not 0 < size <= 1024 ** 3):
        return None
    for value in (item.get("downloaded_bytes"), item.get("expected_bytes"), item.get("total_bytes"),
                  public.get("total_bytes")):
        if value is not None and (type(value) is not int or value != size):
            return None
    public_bytes = public.get("downloaded_bytes")
    if (public_bytes is not None and (type(public_bytes) is not int or not 0 <= public_bytes <= size
                                     or (public["status"] == "succeeded" and public_bytes != size))):
        return None
    # #580 records a receipt for remote bytes; inline outputs have no transport digest.
    if (item.get("url") and (item.get("actual_sha256") != asset or item.get("downloaded_bytes") != size)
            or any(item.get(key) not in (None, "", asset) for key in ("actual_sha256", "sha256"))):
        return None
    path = store._safe_project_path(project_dir, f"media/{filename}")
    if _repair_file_stat(path).st_size != size or _file_sha256(path) != asset:
        return None
    try:
        with Image.open(path, formats=list(_IMAGE_MIME)) as probe:
            mime = _IMAGE_MIME.get(probe.format)
            if (not mime or mime != record.get("mime_type")
                    or (Image.MAX_IMAGE_PIXELS and probe.width * probe.height > Image.MAX_IMAGE_PIXELS)):
                return None
            probe.verify()
        with Image.open(path, formats=list(_IMAGE_MIME)) as decoded:
            decoded.load()
            return size if decoded.width > 0 and decoded.height > 0 else None
    except (OSError, ValueError, EOFError, SyntaxError, struct.error,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None


def _repair_has_retirement_evidence(store, project_id, stale_id, row, receipts):
    task = _repair_history_task(row)
    for _, ident, receipt, _, _ in receipts:
        if ident in (stale_id, row["id"]) or task in (receipt["record"].get("task_id"), receipt["record"].get("taskId")):
            return True
    for ident in (stale_id, row["id"]):
        if store.is_image_result_download_retired(project_id, ident):
            return True
    return False


def _proven_download(store, project_id, project_dir, stale_id, queue, row, rows, tasks,
                     nodes, pending, occurrences, media, receipts):
    task, node_id = _repair_history_task(row), row.get("result_node_id")
    if (not _matches_repair_id(_HISTORY_ID, row["id"]) or not _matches_repair_id(_TASK_ID, task) or tasks[task] != 1
            or row.get("type") != "online-image" or row.get("status") not in ("failed", "partial_failed")
            or _repair_has_blocking_state(row) or task in pending
            or _repair_has_retirement_evidence(store, project_id, stale_id, row, receipts)
            or not store._result_queue_matches(queue, project_id, stale_id)):
        return None
    download, owner = row["download"], queue["history"]
    request = row.get("request_payload")
    # The Browser bug predates the partial-generation flag; the two persisted request snapshots prove the batch.
    if (not isinstance(request, dict) or request != owner.get("request_payload")
            or type(count := request.get("n")) is not int or count <= 1
            or request.get("result_node_id") != node_id
            or (request.get("idempotency_key") or task) != row.get("idempotency_key")
            or type(started := row.get("created_at")) is not int or started <= 0
            or type(owner.get("created_at")) is not int or owner["created_at"] != started):
        return None
    if (not isinstance(node_id, str) or not node_id.strip() or node_id not in nodes
            or download.get("node_exists", True) is not True or queue.get("node_exists", True) is not True
            or (_repair_history_task(download), _repair_history_task(queue), _repair_history_task(owner)) != (task, task, task)
            or (download.get("project_id"), download.get("node_id")) != (project_id, node_id)
            or (queue["node_id"], queue["generation"]) != (node_id, row.get("download_generation"))
            or row.get("project_id", project_id) != project_id or owner.get("project_id", project_id) != project_id
            or owner.get("type") != "online-image" or any(map(_repair_has_blocking_state, (owner, queue, download)))
            or not isinstance(row.get("idempotency_key"), str) or not row["idempotency_key"].strip()
            or row["idempotency_key"] != owner.get("idempotency_key")
            or download.get("status") not in _DOWNLOAD_STATES or queue.get("status") not in _DOWNLOAD_STATES):
        return None
    node = nodes[node_id]
    if node.get("type") not in ("image", "smart-image") or node.get("resultDeleted") or node.get("needsRegeneration"):
        return None
    if store._image_result_detachment(project_id, node_id, task, row):
        return None

    outputs = _repair_entries_by_id(row.get("outputs"), "output_id", _OUTPUT_ID)
    private = _repair_entries_by_id(queue["items"], "id", _ITEM_ID)
    public = _repair_entries_by_id(download.get("items"), "id", _ITEM_ID)
    slots = _repair_entries_by_id(row.get("result_download_slots"), "id", _ITEM_ID)
    if private.keys() != public.keys() or not slots.keys() <= private.keys():
        return None
    public_saved = sum(item.get("status") == "succeeded" for item in public.values())
    if (type(download.get("total")) is not int or download["total"] != len(private)
            or type(download.get("downloaded")) is not int or download["downloaded"] != public_saved
            or (download["status"] == "succeeded" and public_saved != len(private))):
        return None

    matched, orders, settled = set(), set(), []
    for ident, shown in public.items():
        item, slot = private[ident], slots.get(ident)
        output = item.get("output")
        if (not isinstance(output, dict) or item.get("status") != "succeeded" or item.get("error")
                or output.get("kind") != "image" or _repair_has_blocking_state(item) or _repair_has_blocking_state(shown)
                or _repair_has_blocking_state(output)):
            return None
        output_id, asset, order = _repair_image_occurrence(output)
        candidate, saved = item.get("candidate_index"), outputs.get(output_id)
        if (output_id in matched or order in orders or occurrences[output_id] != 1
                or not saved or saved.get("kind") != "image" or _repair_has_blocking_state(saved)
                or _repair_image_occurrence(saved) != (output_id, asset, order)
                or type(candidate) is not int or not 0 <= candidate < count
                or type(shown.get("candidate_index")) is not int or shown["candidate_index"] != candidate
                or any("candidate_index" in entry and (type(entry["candidate_index"]) is not int
                       or entry["candidate_index"] != candidate) for entry in (output, saved))
                or type(item.get("index")) is not int or item["index"] != order
                or item.get("output_id", output_id) != output_id
                or type(shown.get("index")) is not int or shown["index"] != order
                or shown.get("output_id") != output_id or shown.get("status") not in ("pending", "succeeded")
                or shown.get("can_retrieve") is not (shown["status"] == "pending" and bool(item.get("url")))
                or (item.get("url") and (slot is None or output_id != "output-" + ident))
                or (slot is not None and (slot.get("output_id") != output_id or type(slot.get("index")) is not int
                                          or slot["index"] != order))):
            return None
        size = _verified_image_size(store, project_dir, media, asset, item, shown)
        if size is None:
            return None
        matched.add(output_id)
        orders.add(order)
        settled.append({"id": ident, "index": order, "output_id": output_id, "candidate_index": candidate,
                        "status": "succeeded", "can_retrieve": False, "error": "", "remaining_seconds": None,
                        "expiry_estimated": False, "downloaded_bytes": size, "total_bytes": size,
                        **({"upstream_task_id": shown["upstream_task_id"]} if "upstream_task_id" in shown else {})})

    for other in nodes.values():
        tombstones = other.get("deletedOutputTombstones", [])
        if not isinstance(tombstones, list) or any(not isinstance(t, dict) for t in tombstones):
            return None
        for tombstone in tombstones:
            if (tombstone.get("history_id") in (stale_id, row["id"])
                    or any(tombstone.get("deleted_output_id") == ident for ident in matched)
                    or (not tombstone.get("deleted_output_id") and other is node and any(
                        tombstone.get("deleted_asset_id") == outputs[ident]["asset_id"] for ident in matched))):
                return None
        images = other.get("images", [])
        if any(isinstance(image, dict) and any(image.get("output_id") == ident for ident in matched)
               for image in images) and other is not node:
            return None
    images = _repair_entries_by_id(node.get("images", []), "output_id", _OUTPUT_ID)
    visible = matched & images.keys()
    if visible:
        if visible != matched or any(_repair_image_occurrence(images[ident]) != _repair_image_occurrence(outputs[ident])
                                     for ident in visible):
            return None
    elif not _repair_superseded_by_rerun(row, rows, tasks, node, images):
        # A newer committed generation can replace the node's images without taking the old row's occurrences.
        return None
    return {**download, "history_id": row["id"], "status": "succeeded", "items": settled,
            "downloaded": len(settled), "error": "", "expires_at": None, "remaining_seconds": None,
            "expiry_estimated": False}


def repair_browser_image_downloads(store, project_id, project_dir, folder, history, receipts) -> set[str]:
    """Before orphan cleanup, return every stale ID that startup must protect for this pass."""
    try:
        history_path = store._safe_project_path(project_dir, "history.json")
        document = _read_repair_primary(history_path)
        rows = _repair_entries_by_id(document.get("records"), "id")
        if rows != history:
            raise ValueError("startup history authority changed")
    except _PROOF_ERRORS:
        # A permissive read may have hidden a pointer behind a duplicate key. Do not guess which file is orphaned.
        return {path.stem for path in folder.glob("generation-*.json")}

    candidates = defaultdict(list)
    for row in rows.values():
        download = row.get("download")
        stale_id = download.get("history_id") if isinstance(download, dict) else None
        if _matches_repair_id(_HISTORY_ID, stale_id) and stale_id != row["id"]:
            candidates[stale_id].append(row)
    protected = set(candidates)
    if not protected:
        return protected

    try:
        canvas = _read_repair_primary(store._safe_project_path(project_dir, "canvas.json"))
        if canvas.get("id") != project_id or canvas.get("project_id") != project_id:
            return protected
        nodes = _repair_entries_by_id(canvas.get("nodes"), "id")
        pending = store._result_download_pending_tasks(canvas)
        for node in nodes.values():
            if not isinstance(node.get("images", []), list):
                return protected
        media = _read_repair_primary(store._safe_project_path(project_dir, "media/index.json")).get("items")
        if not isinstance(media, dict):
            return protected
    except _PROOF_ERRORS:
        return protected

    tasks = Counter(task for row in rows.values() for task in {
        row[key] for key in ("task_id", "taskId") if isinstance(row.get(key), str)
    })
    occurrences = Counter(output["output_id"] for row in rows.values()
                          for output in (row["outputs"] if isinstance(row.get("outputs"), list) else [])
                          if isinstance(output, dict) and _matches_repair_id(_OUTPUT_ID, output.get("output_id")))
    retire = []
    for stale_id, owners in candidates.items():
        if len(owners) != 1 or stale_id in rows:
            continue
        row = owners[0]
        try:
            path = Path(store.image_result_download_queue_path(project_id, stale_id))
            if path.parent != folder:
                continue
            download = _proven_download(store, project_id, project_dir, stale_id, _read_repair_primary(path), row,
                                        rows, tasks, nodes, pending, occurrences, media, receipts)
            if download is None:
                continue
        except _PROOF_ERRORS:
            continue
        row["download"] = download
        retire.append((stale_id, path))

    if not retire:
        return protected
    try:
        _write_json_atomic(history_path, document, keep_backup=False)
    except _PROOF_ERRORS:
        return protected
    for stale_id, path in retire:
        try:
            if path == Path(store.image_result_download_queue_path(project_id, stale_id)):
                path.unlink(missing_ok=True)
        except _PROOF_ERRORS:
            pass
    return protected
