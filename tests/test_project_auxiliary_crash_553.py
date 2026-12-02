"""#553: hard-kill overwrite durability and canvas recovery-inventory parity."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time

import pytest

import firefly_json_io
from firefly_projects import ProjectStore


HISTORY = "history.json"
MEDIA = "media/index.json"
CANVAS = "canvas.json"
DOCUMENTS = (HISTORY, MEDIA)
CUTS = ("before-write", "before-replace", "after-replace")
INTERRUPTED = "unacknowledged"
TIMEOUT = 20
REPO = Path(__file__).resolve().parents[1]


def _history_record(tag):
    return {"id": f"history-{tag}", "type": "online-image", "prompt": f"Synthetic #553 {tag}"}


def _media_bytes(tag):
    return f"Synthetic #553 media original: {tag}\n".encode()


def _auxiliary_content_digest(data):
    return hashlib.sha256(data).hexdigest()


def _write_generation(store, project_id, document, tag):
    if document == HISTORY:
        mutation = store.apply_mutations(
            project_id, [{"op": "set_canvas_meta", "history": [_history_record(tag)]}],
            base_revision=store.canvas(project_id)["revision"],
        )
        assert store.flush(project_id)["revision"] == mutation["revision"]
    else:
        data = _media_bytes(tag)
        receipt = store.import_media(project_id, data, f"{tag}.bin", "application/octet-stream")
        assert receipt["sha256"] == receipt["asset_id"] == _auxiliary_content_digest(data)


@pytest.fixture
def seeded_project(tmp_path, monkeypatch):
    with tempfile.TemporaryDirectory(dir=tmp_path, prefix="crash-553-") as sandbox:
        workspace = Path(sandbox)
        root = workspace / "projects"
        for key, value in {
            "FIREFLY_TEST_MODE": "1",
            "FIREFLY_PROJECTS_ROOT": str(root),
            "FIREFLY_RUNTIME_ROOT": str(workspace / "runtime"),
        }.items():
            monkeypatch.setenv(key, value)
        snapshots = {doc: [] for doc in (*DOCUMENTS, CANVAS)}
        tags = ("oldest", "older", "previous", "acknowledged")
        with closing(ProjectStore(root, snapshot_delay=0)) as store:
            project_id = store.create_project("Synthetic crash matrix #553")["id"]
            for tag in (None, *tags):
                if tag is not None:
                    for doc in DOCUMENTS:
                        _write_generation(store, project_id, doc, tag)
                for doc in snapshots:
                    snapshots[doc].append((root / project_id / doc).read_bytes())
        # Verify the acknowledged fixture independently so a silently dropped write cannot pass the crash oracle.
        assert json.loads(snapshots[HISTORY][-1])["records"] == [_history_record(tag) for tag in tags]
        assert set(json.loads(snapshots[MEDIA][-1])["items"]) == {_auxiliary_content_digest(_media_bytes(tag)) for tag in tags}
        yield workspace, project_id, snapshots


def _crash_writer(workspace, project_id, document, cut):
    workspace = Path(workspace)
    root = workspace / "projects"
    target = root / project_id / document
    assert document in DOCUMENTS and cut in CUTS and target.is_file()
    store = ProjectStore(root, snapshot_delay=0)

    def hold(staging=None):
        signal_file = workspace / "ready.json"
        pending = workspace / "ready.pending"
        pending.write_text(json.dumps({"cut": cut, "staging": staging}), encoding="utf-8")
        os.replace(pending, signal_file)
        # If the pytest host dies, the watchdog still leaves the write stack untouched.
        threading.Event().wait(2 * TIMEOUT)
        os._exit(93)

    if cut == "before-write":
        real_write = firefly_json_io.write_json_atomic

        def write(path, *args, **kwargs):
            if Path(path) == target:
                hold()
            return real_write(path, *args, **kwargs)

        firefly_json_io.write_json_atomic = write
    else:
        real_replace = firefly_json_io._replace_staged

        def replace(staging, path):
            if path == target and cut == "before-replace":
                hold(staging.name)
            real_replace(staging, path)
            if path == target and cut == "after-replace":
                hold(staging.name)

        firefly_json_io._replace_staged = replace

    _write_generation(store, project_id, document, INTERRUPTED)
    raise AssertionError(f"Interrupted write returned without reaching {document} {cut}")


def _hard_kill_at_cut(workspace, project_id, document, cut):
    ready = workspace / "ready.json"
    log = workspace / "writer.log"
    args = [
        sys.executable, "-B", "-m", "tests.test_project_auxiliary_crash_553",
        str(workspace), project_id, document, cut,
    ]
    with log.open("wb") as output:
        child = subprocess.Popen(
            args, cwd=REPO, stdout=output, stderr=subprocess.STDOUT,
            env=dict(os.environ, TMP=str(workspace), TEMP=str(workspace), TMPDIR=str(workspace)),
        )
        try:
            deadline = time.monotonic() + TIMEOUT
            while not ready.is_file() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            reached_live = ready.is_file() and child.poll() is None
        finally:
            if child.poll() is None:
                child.kill()  # Windows TerminateProcess / POSIX SIGKILL, never graceful shutdown.
            exit_code = child.wait(timeout=TIMEOUT)
    assert reached_live, (document, cut, exit_code, log.read_text(encoding="utf-8", errors="replace"))
    assert exit_code == (1 if os.name == "nt" else -signal.SIGKILL)
    checkpoint = json.loads(ready.read_bytes())
    assert checkpoint["cut"] == cut
    return checkpoint["staging"], exit_code


def _assert_generation(document, actual, acknowledged, *, replaced):
    if document == HISTORY:
        candidate = [_history_record(INTERRUPTED)] if replaced else []
        assert actual == {"records": acknowledged["records"] + candidate}
    else:
        assert actual.keys() == {"items"}
        items = actual["items"].copy()
        if replaced:
            data = _media_bytes(INTERRUPTED)
            asset_id = _auxiliary_content_digest(data)
            candidate = items.pop(asset_id)
            assert candidate["asset_id"] == candidate["sha256"] == asset_id
            assert candidate["name"] == f"{INTERRUPTED}.bin"
            assert candidate["size"] == len(data)
        assert items == acknowledged["items"]


@pytest.mark.parametrize("document", DOCUMENTS, ids=("history", "media-index"))
@pytest.mark.parametrize("cut", CUTS)
def test_hard_kill_preserves_acknowledged_auxiliary_content(seeded_project, document, cut):
    workspace, project_id, snapshots = seeded_project
    root = workspace / "projects"
    target = root / project_id / document
    acknowledged_bytes = snapshots[document][-1]
    acknowledged = json.loads(acknowledged_bytes)

    staging_name, exit_code = _hard_kill_at_cut(workspace, project_id, document, cut)
    assert (staging_name is None) == (cut == "before-write")
    if staging_name is not None:
        assert Path(staging_name).name == staging_name
    staging = target.with_name(staging_name) if staging_name else None
    if cut == "before-replace":
        # This is the complete candidate, flushed by the real writer, not a kill during serialization.
        _assert_generation(document, json.loads(staging.read_bytes()), acknowledged, replaced=True)
    elif cut == "after-replace":
        assert not staging.exists()

    primary_bytes = target.read_bytes()
    if cut != "after-replace":
        assert primary_bytes == acknowledged_bytes
    primary = json.loads(primary_bytes)
    _assert_generation(document, primary, acknowledged, replaced=cut == "after-replace")

    with closing(ProjectStore(root, snapshot_delay=0)) as reopened:
        opened = reopened.open_project(project_id)
        assert opened["project"]["id"] == project_id
        assert opened["canvas"]["id"] == opened["project"]["canvas_id"]
        if document == HISTORY:
            assert opened["canvas"]["history"] == primary["records"]
        else:
            listed = {record["asset_id"]: record for record in reopened.list_media(project_id)}
            assert listed == primary["items"]
            for asset_id, record in listed.items():
                original = Path(reopened.media_record(project_id, asset_id)["path"])
                assert original.name == record["filename"]
                assert _auxiliary_content_digest(original.read_bytes()) == record["sha256"]
        inventory = reopened.list_recovery_backups(project_id)
    assert target.read_bytes() == primary_bytes

    # Temp/orphan retention and inventory coverage are observations, not crash-safety assertions.
    candidate_asset = _auxiliary_content_digest(_media_bytes(INTERRUPTED))
    print("#553 crash characterization", json.dumps({
        "document": document,
        "cut": cut,
        "exit_code": exit_code,
        "primary_generation": "candidate" if primary_bytes != acknowledged_bytes else "acknowledged",
        "reopened_count": len(primary["records"] if document == HISTORY else primary["items"]),
        "staging_files_after_reopen": len(list(target.parent.glob(f".{target.name}.*.tmp"))),
        "unindexed_candidate_blob_after_reopen": document == MEDIA
        and candidate_asset not in primary["items"]
        and (target.parent / f"{candidate_asset}.bin").is_file(),
        "canvas_revision_before_write": json.loads(snapshots[CANVAS][-1])["revision"],
        "canvas_revision_after_reopen": opened["canvas"]["revision"],
        "recovery_mark": opened["canvas"].get("_recovery"),
        "recovery_inventory": [entry["file"] for entry in inventory],
        "on_disk_backups": sorted(path.name for path in target.parent.glob(f"{target.name}.bak*")),
    }, sort_keys=True))


@pytest.mark.parametrize("document", DOCUMENTS, ids=("history", "media-index"))
def test_auxiliary_recovery_inventory_matches_canvas(seeded_project, document):
    workspace, project_id, snapshots = seeded_project
    root = workspace / "projects"
    with closing(ProjectStore(root, snapshot_delay=0)) as reopened:
        inventory = {entry["file"]: entry for entry in reopened.list_recovery_backups(project_id)}

    suffixes = ("", ".bak", ".bak-2", ".bak-3")

    def check(doc):
        for suffix, expected in zip(suffixes, reversed(snapshots[doc][-4:]), strict=True):
            name = doc + suffix
            entry = inventory[name]
            assert entry["primary"] is (suffix == "")
            assert entry["exists"] is entry["valid"] is True
            assert entry["size"] == len(expected)
            assert entry["sha256"] == _auxiliary_content_digest(expected)
            assert isinstance(entry["mtime"], int)
            assert (root / project_id / name).read_bytes() == expected

    check(CANVAS)
    check(document)


if __name__ == "__main__":
    _crash_writer(*sys.argv[1:])
