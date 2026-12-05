import base64
import json
import random
import re
import zipfile
from pathlib import Path

import pytest

import firefly_projects
from firefly_projects import ProjectStore, ProjectStoreError


METADATA_MEMBERS = ("project.json", "canvas.json", "history.json", "media/index.json", "manifest.json")


@pytest.fixture
def store(tmp_path):
    project_store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    try:
        yield project_store
    finally:
        project_store.close()


def _synthetic_text(size):
    return base64.b64encode(random.Random(561).randbytes((size * 3 + 3) // 4))[:size].decode("ascii")


def _create_prompt_project(store, size):
    project_id = store.create_project("交换包元数据")["id"]
    text = _synthetic_text(size)
    store.apply_mutations(project_id, [
        {"op": "upsert_node", "node": {"id": "prompt", "type": "prompt", "text": text}},
    ], base_revision=0)
    return project_id, text


@pytest.mark.parametrize("size", [1024, 17_200_000], ids=["tiny", "17.2MB"])
def test_fly_round_trips_prompt_metadata(store, tmp_path, size):
    project_id, text = _create_prompt_project(store, size)
    target = tmp_path / "roundtrip.fly"

    result = store.export_fly_to(project_id, target)

    assert result["size"] == target.stat().st_size > 0
    with zipfile.ZipFile(target) as archive:
        canvas = archive.getinfo("canvas.json")
        assert size <= canvas.file_size < size + 1024
        assert canvas.file_size <= 20 * canvas.compress_size
    imported_id = store.import_fly(target)["id"]
    assert imported_id != project_id
    assert store.open_project(imported_id)["canvas"]["nodes"][0]["text"] == text


def test_fly_export_rejects_canvas_over_64_mib_before_writing(store, tmp_path, monkeypatch):
    project_id, _ = _create_prompt_project(store, 64 * 1024 * 1024 + 1)
    exports = tmp_path / "exports"
    exports.mkdir()
    new_target = exports / "new.fly"
    existing_target = exports / "existing.fly"
    existing_target.write_bytes(b"previous export")
    original_zip_file = zipfile.ZipFile
    write_attempts = []

    def observe_zip_file(file, mode="r", *args, **kwargs):
        if mode != "r":
            write_attempts.append(file)
        return original_zip_file(file, mode, *args, **kwargs)

    monkeypatch.setattr(zipfile, "ZipFile", observe_zip_file)
    for target in (new_target, existing_target):
        with pytest.raises(ProjectStoreError, match=r"canvas\.json.*64 MiB"):
            store.export_fly_to(project_id, target)
    assert write_attempts == []
    assert sorted(exports.iterdir()) == [existing_target]
    assert existing_target.read_bytes() == b"previous export"


def _extend_json(path, values):
    document = json.loads(path.read_text(encoding="utf-8"))
    document.update(values)
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("member", METADATA_MEMBERS)
def test_fly_checks_all_metadata_members_on_export_and_import(store, tmp_path, monkeypatch, member):
    limit = 2048
    project_id = store.create_project("元数据字节上限")["id"]
    project_path = store.root / project_id
    text = _synthetic_text(600) + "字" * 800
    if member == "project.json":
        _extend_json(project_path / member, {"description": text})
    elif member == "canvas.json":
        store.apply_mutations(project_id, [
            {"op": "upsert_node", "node": {"id": "prompt", "type": "prompt", "text": text}},
        ], base_revision=0)
    elif member == "history.json":
        store.apply_mutations(project_id, [
            {"op": "set_canvas_meta", "history": [{"id": "generation", "prompt": text}]},
        ], base_revision=0)
    elif member == "media/index.json":
        media = store.import_media(project_id, b"synthetic original", "original.png", "image/png")
        index = project_path / member
        items = json.loads(index.read_text(encoding="utf-8"))["items"]
        items[media["asset_id"]]["description"] = text
        _extend_json(index, {"items": items})
    else:
        sessions = project_path / "agent_nodes" / "agent" / "sessions"
        sessions.mkdir(parents=True)
        for i in range(24):
            (sessions / f"session-{i}.json").write_text(str(i), encoding="utf-8")

    original = tmp_path / "original.fly"
    store.export_fly_to(project_id, original)
    with zipfile.ZipFile(original) as archive:
        oversized = archive.getinfo(member)
        assert oversized.file_size > limit
        assert oversized.file_size <= 20 * oversized.compress_size
        assert all(archive.getinfo(other).file_size <= limit for other in METADATA_MEMBERS if other != member)
        if member != "manifest.json":
            assert len(archive.read(member).decode("utf-8")) <= limit

    monkeypatch.setattr(firefly_projects, "FLY_MAX_METADATA_BYTES", limit)
    rejected = tmp_path / "rejected.fly"
    with pytest.raises(ProjectStoreError, match=rf"超过安全限制: {re.escape(member)}"):
        store.export_fly_to(project_id, rejected)
    assert not rejected.exists()
    with pytest.raises(ProjectStoreError, match="超过安全限制"):
        store.import_fly(original)
    assert [project["id"] for project in store.list_projects()] == [project_id]


def test_fly_accepts_metadata_at_limit_and_larger_original_media(store, tmp_path, monkeypatch):
    project_id, _ = _create_prompt_project(store, 2048)
    original = _synthetic_text(4096).encode("ascii")
    media = store.import_media(project_id, original, "original.png", "image/png")
    probe = tmp_path / "probe.fly"
    store.export_fly_to(project_id, probe)
    with zipfile.ZipFile(probe) as archive:
        limit = archive.getinfo("canvas.json").file_size
        assert all(archive.getinfo(member).file_size <= limit for member in METADATA_MEMBERS)
        assert archive.getinfo(f"media/{media['filename']}").file_size > limit

    monkeypatch.setattr(firefly_projects, "FLY_MAX_METADATA_BYTES", limit)
    target = tmp_path / "at-limit.fly"
    store.export_fly_to(project_id, target)
    with zipfile.ZipFile(target) as archive:
        assert archive.getinfo("canvas.json").file_size == limit
    imported_id = store.import_fly(target)["id"]
    imported_path = store.media_record(imported_id, media["asset_id"])["path"]
    assert Path(imported_path).read_bytes() == original
