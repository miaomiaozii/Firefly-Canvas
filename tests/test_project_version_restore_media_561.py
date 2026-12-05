import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from firefly_projects import (
    ProjectDocumentUnavailable, ProjectHistoryUnavailable, ProjectNotFound, ProjectStore, ProjectStoreError, RevisionConflict,
)


@pytest.fixture
def library(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=60.0)
    monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
    client = TestClient(main.app, base_url="http://127.0.0.1", headers={"origin": "http://127.0.0.1"})
    try:
        yield store, client
    finally:
        client.close()
        store.close()


def _mutate(store, project, *mutations, force_empty=False):
    return store.apply_mutations(project, mutations, base_revision=store.canvas(project)["revision"], force_empty=force_empty)


def _media_version(store, *contents):
    project = store.create_project("media version")["id"]
    assets = [store.import_media(project, data, f"input-{i}.png", "image/png") for i, data in enumerate(contents)]
    node = {"id": "image", "type": "image", "x": 10, "y": 20, "label": "keep",
            "href": "https://example.invalid/notes",
            "images": [{"asset_id": media["asset_id"], "kind": "image"} for media in assets]}
    _mutate(store, project, {"op": "upsert_node", "node": node})
    store.flush(project)
    version = store.list_project_versions(project)[0]["id"]
    _mutate(store, project, {"op": "remove_node", "node_id": "image"}, force_empty=True)
    store.flush(project)
    return project, version, assets


@pytest.mark.parametrize("archived", [False, "node-delete", "generation-orphan"], ids=["live-control", "archived", "orphan"])
def test_restoring_version_allows_editing_media_node(library, archived):
    store, client = library
    project, version, (media,) = _media_version(store, b"original bytes")
    if archived == "generation-orphan":
        assert store.trash_unreferenced_generation_media(project, media["asset_id"])
    elif archived:
        store.archive_unreferenced_media(project, media["asset_id"])
    url = f"/api/project-library/{project}"
    restored = client.post(f"{url}/versions/{version}/restore")
    assert restored.status_code == 200, restored.text
    canvas = client.get(url).json()["canvas"]
    assert len(canvas["nodes"]) == 1
    moved = client.patch(f"{url}/canvas", json={
        "base_revision": canvas["revision"],
        "mutations": [{"op": "upsert_node", "node": {**canvas["nodes"][0], "x": 50}}],
    })
    assert moved.status_code == 200, moved.text
    assert Path(store.media_record(project, media["asset_id"])["path"]).read_bytes() == b"original bytes"
    assert not store.list_deleted_media(project)


def _version_restore_plan_561(store, project, version):
    preview = store.preview_version_restore_media(project, version)
    return preview, {"base_revision": preview["revision"], "plan_token": preview["plan_token"]}


def _read_primaries(directory):
    return {name: (directory / name).read_bytes() for name in (
        "canvas.json", "project.json", "history.json", "media/index.json", "trash/index.json",
    )}


def test_preview_is_read_only_and_missing_media_requires_confirmation(library):
    store, client = library
    project, version, (archive, purged, live) = _media_version(store, b"archive", b"purged", b"live")
    store.archive_unreferenced_media(project, archive["asset_id"])
    store.archive_unreferenced_media(project, purged["asset_id"])
    assert store.purge_deleted_media(project, purged["asset_id"]) == 1
    directory = store.root / project
    prior = _read_primaries(directory)
    preview, confirmation = _version_restore_plan_561(store, project, version)
    assert preview == {
        "project_id": project, "version_id": version, "revision": store.canvas(project)["revision"],
        "plan_token": preview["plan_token"], "restorable_asset_ids": [archive["asset_id"]],
        "missing_asset_ids": [purged["asset_id"]],
    }
    version_url = f"/api/project-library/{project}/versions/{version}"
    diff = client.get(f"{version_url}/diff?base=current&preview_restore=1")
    assert diff.status_code == 200, diff.text
    assert diff.json()["restore_preview"] == preview
    assert _read_primaries(directory) == prior
    declined = client.post(f"{version_url}/restore")
    assert declined.status_code == 409, declined.text
    assert _read_primaries(directory) == prior

    restored = client.post(f"{version_url}/restore", json=confirmation)
    assert restored.status_code == 200, restored.text
    result = restored.json()
    assert result["revision"] > preview["revision"]
    node, = store.canvas(project)["nodes"]
    assert node["missingMediaAssetIds"] == [purged["asset_id"]]
    assert (node["id"], node["label"], node["x"], node["y"]) == ("image", "keep", 10, 20)
    assert node["href"] == "https://example.invalid/notes"
    assert [image["asset_id"] for image in node["images"]] == [archive["asset_id"], live["asset_id"]]
    with pytest.raises(ProjectNotFound):
        store.media_record(project, purged["asset_id"])
    moved = client.patch(f"/api/project-library/{project}/canvas", json={
        "base_revision": result["revision"],
        "mutations": [{"op": "upsert_node", "node": {**node, "x": 55}}],
    })
    assert moved.status_code == 200, moved.text


def test_version_restore_only_drops_legacy_locators_bound_to_missing_media(library):
    store, _ = library
    project, _, (deleted, live) = _media_version(store, b"deleted", b"live")
    missing_id, live_id = deleted["asset_id"], live["asset_id"]
    prefix = f"/api/project-library/{project}/media/"
    display = {
        "asset_id": live_id, "url": prefix + live_id,
        "mask_asset_id": missing_id, "maskUrl": f"{prefix}{missing_id}/preview?size=256",
        "href": "https://example.invalid/notes",
        "details": {"previewUrl": f"https://example.invalid{prefix}{missing_id}/preview", "layout": [None, "keep"]},
    }
    nodes = [
        {"id": "display", "type": "image", "display": display},
        {"id": "legacy-owner", "type": "image", "asset_id": missing_id,
         "src": "https://example.invalid/deleted.png", "href": "https://example.invalid/notes"},
    ]
    target = store.capture_project_version(project, {**store.canvas(project), "nodes": nodes})["id"]
    store.archive_unreferenced_media(project, missing_id)
    assert store.purge_deleted_media(project, missing_id) == 1
    _, confirmation = _version_restore_plan_561(store, project, target)
    store.restore_project_version(project, target, **confirmation)

    restored, owner = store.canvas(project)["nodes"]
    assert restored["missingMediaAssetIds"] == [missing_id]
    assert restored["display"] == {
        "asset_id": live_id, "url": prefix + live_id, "href": display["href"], "details": {"layout": [None, "keep"]},
    }
    assert owner == {"id": "legacy-owner", "type": "image", "href": nodes[1]["href"],
                     "missingMediaAssetIds": [missing_id]}


def test_preflight_diff_uses_unopened_projects_durable_canvas_not_latest_snapshot(library):
    store, _ = library
    project, version, _ = _media_version(store, b"file")
    current = store.canvas(project)
    store.capture_project_version(project, {**current, "nodes": [{"id": "from-other-snapshot", "type": "text"}]})
    before = _read_primaries(store.root / project)
    reopened = ProjectStore(store.root, snapshot_delay=60.0)
    try:
        preview = reopened.preview_version_restore_media(project, version, include_diff=True)
        assert preview["revision"] == current["revision"]
        assert preview["diff"]["base"] == {"ref": "current", "node_count": 0}
        assert preview["diff"]["removed"] == []
        assert [node["id"] for node in preview["diff"]["added"]] == ["image"]
        assert project not in reopened._canvases
        assert _read_primaries(store.root / project) == before
    finally:
        reopened.close()


@pytest.mark.parametrize("drift", ["purge", "revision", "file-replacement"])
def test_bound_media_preview_is_revalidated(library, drift):
    store, _ = library
    project, version, (media,) = _media_version(store, b"archive")
    store.archive_unreferenced_media(project, media["asset_id"])
    preview, confirmation = _version_restore_plan_561(store, project, version)
    directory = store.root / project
    if drift == "purge":
        store.purge_deleted_media(project, media["asset_id"])
    elif drift == "revision":
        _mutate(store, project, {"op": "upsert_node", "node": {"id": "new", "type": "text"}})
    else:
        archived = directory / "trash" / "media" / media["filename"]
        archived.unlink()
        archived.write_bytes(b"changed")
    prior = _read_primaries(directory)
    with pytest.raises(RevisionConflict):
        store.restore_project_version(project, version, **confirmation)
    assert _read_primaries(directory) == prior
    if drift != "revision":
        assert store.canvas(project)["revision"] == preview["revision"]


def test_agent_recycle_is_not_version_restore_authority(library):
    store, _ = library
    project, version, (media,) = _media_version(store, b"agent-recycled")
    asset = media["asset_id"]
    store.recycle_agent_media(project, asset, deletion_id="explicit-agent-delete")
    preview, confirmation = _version_restore_plan_561(store, project, version)
    assert preview["restorable_asset_ids"] == []
    assert preview["missing_asset_ids"] == [asset]
    store.restore_project_version(project, version, **confirmation)
    assert store.canvas(project)["nodes"][0]["missingMediaAssetIds"] == [asset]
    assert store.list_deleted_media(project)[0]["agent_deletion_id"] == "explicit-agent-delete"
    assert (store.root / project / "trash" / "media" / media["filename"]).is_file()
    with pytest.raises(ProjectNotFound):
        store.media_record(project, asset)


@pytest.mark.parametrize("state", ["hard-deleted", "expired", "same-size-corruption", "ambiguous-ownership", "withdrawn"])
def test_preflight_does_not_grant_unproven_media_restore_authority(library, state):
    store, _ = library
    project, version, (media,) = _media_version(store, b"archive")
    asset = media["asset_id"]
    directory = store.root / project
    if state == "hard-deleted":
        store.delete_project_media_asset(project, asset, base_revision=store.canvas(project)["revision"])
    else:
        store.archive_unreferenced_media(project, asset)
    archive = directory / "trash" / "media" / media["filename"]
    if state == "same-size-corruption":
        archive.write_bytes(b"changed")
    if state in {"expired", "ambiguous-ownership"}:
        index = directory / "trash" / "index.json"
        payload = json.loads(index.read_text(encoding="utf-8"))
        item, = payload["items"]
        if state == "expired":
            item.update(deleted_at=1, expires_at=2)
        else:
            payload["items"].append({**item, "asset_id": "not-in-the-target"})
        index.write_text(json.dumps(payload), encoding="utf-8")
    if state == "withdrawn":
        store._canvases[project]["withdrawn_agent_image_refs"] = {"agent_img_" + "a" * 32: [asset]}
        store.flush(project)

    preview, confirmation = _version_restore_plan_561(store, project, version)
    assert preview["restorable_asset_ids"] == []
    assert preview["missing_asset_ids"] == [asset]
    store.restore_project_version(project, version, **confirmation)
    assert store.canvas(project)["nodes"][0]["missingMediaAssetIds"] == [asset]
    assert archive.is_file() == (state != "hard-deleted")
    assert not (directory / "media" / media["filename"]).exists()


def test_busy_history_sidecar_does_not_move_archived_media(library, monkeypatch):
    store, _ = library
    project, version, (media,) = _media_version(store, b"archive")
    store.archive_unreferenced_media(project, media["asset_id"])
    _, confirmation = _version_restore_plan_561(store, project, version)
    directory = store.root / project
    before = _read_primaries(directory)

    def busy(_project_id):
        raise ProjectDocumentUnavailable("injected history write failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_persist_history", busy)
        with pytest.raises(ProjectHistoryUnavailable):
            store.restore_project_version(project, version, **confirmation)
    assert _read_primaries(directory) == before
    assert (directory / "trash" / "media" / media["filename"]).is_file()
    assert not store._original_transaction_path(project).exists()


@pytest.mark.parametrize("failure_point", ["after_media_move", "after_canvas", "after_project"])
def test_native_journal_rolls_back_all_version_restore_changes(library, monkeypatch, failure_point):
    store, _ = library
    project, version, assets = _media_version(store, b"archive a", b"archive b")
    directory = store.root / project
    preview_name = f"{assets[0]['asset_id']}-p.webp"
    (directory / "previews" / preview_name).write_bytes(b"thumbnail")
    for media in assets:
        store.archive_unreferenced_media(project, media["asset_id"])
    _mutate(store, project, {"op": "set_canvas_meta", "history": [{"id": "current-history"}]})
    store.flush(project)
    _, confirmation = _version_restore_plan_561(store, project, version)
    before = _read_primaries(directory)
    journal = store._original_transaction_path(project)
    visited = []

    def fail(checkpoint):
        visited.append(checkpoint)
        if checkpoint == failure_point:
            assert journal.is_file()
            assert all((directory / "media" / item["filename"]).exists() for item in assets)
            raise OSError("injected native restore write failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_original_transaction_checkpoint", fail)
        with pytest.raises(OSError, match="injected native restore write failure"):
            store.restore_project_version(project, version, **confirmation)
    assert failure_point in visited
    assert not journal.exists()
    assert _read_primaries(directory) == before
    assert not store.canvas(project)["nodes"]
    assert (directory / "trash" / "previews" / preview_name).read_bytes() == b"thumbnail"
    for item in assets:
        assert not (directory / "media" / item["filename"]).exists()
        assert (directory / "trash" / "media" / item["filename"]).is_file()
    _, retry = _version_restore_plan_561(store, project, version)
    store.restore_project_version(project, version, **retry)
    reopened = ProjectStore(store.root).canvas(project)
    assert len(reopened["nodes"][0]["images"]) == 2
    assert reopened["history"][0]["id"] == "current-history"
    assert (directory / "previews" / preview_name).read_bytes() == b"thumbnail"


@pytest.mark.parametrize("live_index", ["absent", "unreadable", "readable"])
def test_manual_trash_restore_checks_readability_not_just_canvas_reference(library, live_index):
    store, _ = library
    project, version, (media,) = _media_version(store, b"archive")
    asset = media["asset_id"]
    store.archive_unreferenced_media(project, asset)
    directory = store.root / project
    # Recreate the dangling canvas left by an older version restore.
    (directory / "canvas.json").write_text(json.dumps(store.get_project_version(project, version)["canvas"]), encoding="utf-8")
    if live_index != "absent":
        (directory / "media" / "index.json").write_text(json.dumps({"items": {asset: media}}), encoding="utf-8")
    if live_index == "readable":
        (directory / "media" / media["filename"]).write_bytes(b"archive")
    reopened = ProjectStore(store.root, snapshot_delay=60.0)
    try:
        revision = reopened.canvas(project)["revision"]
        if live_index == "readable":
            with pytest.raises(ProjectStoreError, match="该媒体已被画布引用，无需恢复"):
                reopened.restore_trash_media(project, asset, base_revision=revision)
        else:
            reopened.restore_trash_media(project, asset, base_revision=revision)
            assert Path(reopened.media_record(project, asset)["path"]).read_bytes() == b"archive"
            assert not reopened.list_deleted_media(project)
    finally:
        reopened.close()
