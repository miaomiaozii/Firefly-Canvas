import hashlib
import os
import subprocess
import sys
import tracemalloc
import zipfile
from dataclasses import asdict
from pathlib import Path

import pytest

from app.services import agent_media_export_storage as storage
from firefly_projects import ProjectStore


@pytest.fixture(name='project')
def media_export_storage_project_570(tmp_path):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    project_id = store.create_project("Synthetic ZIP storage test")["id"]
    directory = store.root / project_id
    source = directory / "media" / "asset.png"
    source.write_bytes(b"synthetic project media\x00\xff")
    record = {"filename": source.name, "path": str(tmp_path / "not-the-source")}
    return store, project_id, directory, source, record


def _test_export_entries_570(source, record, archive_name="图像.png"):
    return [("asset", record, archive_name, hashlib.sha256(source.read_bytes()).hexdigest())]


def _test_export_write_570(project, export_id="a1", *, entries=None, validate=lambda: None, cancelled=lambda: False):
    store, project_id, _, source, record = project
    return storage.write_project_media_export(
        store, project_id, export_id, _test_export_entries_570(source, record) if entries is None else entries,
        validate=validate, cancelled=cancelled,
    )


def _test_export_open_570(project, export_id="a1"):
    return storage.open_project_media_export(*project[:2], export_id)


def _redirect(link, target):
    if os.name == "nt" and target.is_dir():
        assert subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
                              capture_output=True).returncode == 0
    else:
        link.symlink_to(target, target_is_directory=target.is_dir())


def _remove_redirect(link):
    if os.name == "nt" and link.is_junction():
        link.rmdir()
    else:
        link.unlink()


def test_zip_publication_and_replay_come_from_single_project_file(project):
    store, project_id, directory, source, record = project
    validated = []
    assert storage.inspect_export_source(store, project_id, record).digest == _test_export_entries_570(source, record)[0][3]
    assert storage.inspect_export_source(store, project_id, record).size == source.stat().st_size
    assert not (directory / "agent_media_exports").exists()
    entries = _test_export_entries_570(source, record)
    meta = _test_export_write_570(project, "A1", entries=iter(entries), validate=lambda: validated.append(True))
    assert len(validated) == 2
    assert asdict(meta) == {"export_id": "A1", "filename": "media-export-A1.zip", "size": meta.size, "entry_count": 1, "total_bytes": source.stat().st_size}
    output_dir = directory / "agent_media_exports"
    target = output_dir / meta.filename
    assert target.stat().st_size == meta.size
    before = target.stat().st_mtime_ns
    original = source.read_bytes()
    source.unlink()
    assert _test_export_write_570(project, "A1", entries=entries, validate=lambda: pytest.fail("replayed committed ZIP")) == meta
    assert target.stat().st_mtime_ns == before
    with pytest.raises(storage.MediaExportStorageError):
        _test_export_write_570(project, "A1", entries=[(*entries[0][:2], "other.png", entries[0][3])])
    stream, opened_meta = _test_export_open_570(project, "A1")
    with stream, zipfile.ZipFile(stream) as archive:
        assert opened_meta == meta
        assert archive.namelist() == ["图像.png"]
        assert archive.read("图像.png") == original
        assert archive.testzip() is None
        assert str(directory).encode() not in archive.comment
    assert sorted(p.name for p in output_dir.glob("*.zip")) == [meta.filename]


@pytest.mark.parametrize("bad", ["../x.png", "..\\x.png", "/x.png", "C:alt.png", "C:/x.png", "//x/y.png", "x.png:ads"])
def test_source_requires_relative_portable_media_filename(project, bad):
    with pytest.raises(storage.ExportSourceUnavailable) as exc:
        storage.inspect_export_source(*project[:2], {"filename": bad})
    assert str(project[2]) not in str(exc.value)


@pytest.mark.parametrize("name", ["../x.png", "foo/x.png", "foo\\x.png", "x\x00.png", "foo:bar.png", "CON.png", "x.png."])
def test_member_names_are_flat_and_portable(project, name):
    with pytest.raises(storage.MediaExportStorageError):
        _test_export_write_570(project, entries=_test_export_entries_570(project[3], project[4], name))
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project)


def test_duplicate_member_names_are_rejected_case_insensitively(project):
    one = _test_export_entries_570(project[3], project[4], "first.png")[0]
    two = ("asset2", one[1], "FIRST.png", one[3])
    with pytest.raises(storage.MediaExportStorageError):
        _test_export_write_570(project, entries=[one, two])


@pytest.mark.allow_child('cmd', reason='Create an NTFS junction inside the temporary media input fixture')
def test_media_directory_and_nested_redirect_are_refused(project, tmp_path):
    store, project_id, directory, source, record = project
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / source.name).write_bytes(source.read_bytes())
    nested = source.parent / "other"
    _redirect(nested, outside)
    try:
        with pytest.raises(storage.ExportSourceUnavailable):
            storage.inspect_export_source(store, project_id, {"filename": f"other/{source.name}"})
    finally:
        _remove_redirect(nested)
    saved = directory / "saved-media"
    source.parent.rename(saved)
    _redirect(source.parent, outside)
    try:
        with pytest.raises(storage.ExportSourceUnavailable):
            storage.inspect_export_source(store, project_id, record)
        with pytest.raises(storage.ExportSourceUnavailable):
            _test_export_write_570(project)
    finally:
        _remove_redirect(source.parent)
        saved.rename(source.parent)


@pytest.mark.allow_child('cmd', reason='Create an NTFS junction inside the temporary source-file fixture')
def test_regular_file_symlink_refused(project, tmp_path):
    source = project[3]
    outside = tmp_path / "external.png"
    outside.write_bytes(source.read_bytes())
    source.unlink()
    _redirect(source, outside)
    try:
        with pytest.raises(storage.ExportSourceUnavailable):
            storage.inspect_export_source(*project[:2], project[4])
        with pytest.raises(storage.ExportSourceUnavailable):
            _test_export_write_570(project)
    finally:
        _remove_redirect(source)


def test_hardlinked_source_refused(project, tmp_path):
    linked = tmp_path / "copy.png"
    os.link(project[3], linked)
    with pytest.raises(storage.ExportSourceUnavailable):
        storage.inspect_export_source(*project[:2], project[4])


@pytest.mark.allow_child('cmd', reason='Create an NTFS junction inside the temporary final-validation fixture')
def test_source_redirect_at_final_validation_never_publishes(project, tmp_path):
    _, _, directory, source, _ = project
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / source.name).write_bytes(source.read_bytes())
    saved = directory / "saved-media"
    calls = 0

    def validate():
        nonlocal calls
        calls += 1
        if calls == 2:
            source.parent.rename(saved)
            _redirect(source.parent, outside)

    try:
        with pytest.raises(storage.ExportSourceUnavailable):
            _test_export_write_570(project, validate=validate)
        assert calls == 2
    finally:
        if saved.exists():
            _remove_redirect(source.parent)
            saved.rename(source.parent)
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project)
    assert not list((directory / "agent_media_exports").glob("*.tmp"))


def test_bad_digest_validation_error_and_cancel_never_publish(project):
    source, record = project[3:]
    entry = _test_export_entries_570(source, record)[0]
    with pytest.raises(storage.ExportSourceUnavailable):
        _test_export_write_570(project, entries=[(*entry[:3], "0" * 64)])
    validator_error = RuntimeError("manifest drift")
    calls = 0

    def validate():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise validator_error

    with pytest.raises(RuntimeError) as exc:
        _test_export_write_570(project, validate=validate)
    assert exc.value is validator_error
    with pytest.raises(storage.ExportCancelled):
        _test_export_write_570(project, validate=lambda: pytest.fail("cancelled before write"), cancelled=lambda: True)
    calls = 0

    def count_validation():
        nonlocal calls
        calls += 1

    with pytest.raises(storage.ExportCancelled):
        _test_export_write_570(project, validate=count_validation, cancelled=lambda: calls == 2)
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project)
    assert not list((project[2] / "agent_media_exports").glob("*.tmp"))


def test_safe_name_whitelist_and_project_binding(project):
    store, _, directory, _, _ = project
    meta = _test_export_write_570(project)
    artifact = directory / "agent_media_exports" / meta.filename
    other_id = store.create_project("Other project")["id"]
    other = store.root / other_id / "agent_media_exports"
    other.mkdir()
    (other / meta.filename).write_bytes(artifact.read_bytes())
    with pytest.raises(FileNotFoundError):
        storage.open_project_media_export(store, other_id, meta.export_id)
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project, "../" + meta.export_id)
    plain = artifact.with_name("media-export-abc.zip")
    with zipfile.ZipFile(plain, "w") as zip_out:
        zip_out.writestr("foreign.txt", "not a Firefly archive")
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project, "abc")
    with pytest.raises(storage.MediaExportStorageError):
        _test_export_write_570(project, "abc")
    assert plain.exists()


def test_discard_only_unlinks_exact_owned_unopened_archive(project):
    first = _test_export_write_570(project, "A1")
    other = _test_export_write_570(project, "02")
    directory = project[2] / "agent_media_exports"
    unknown = directory / "media-export-ff.zip"
    unknown.write_bytes(b"not an owned ZIP")
    storage.discard_project_media_export(*project[:2], "ff")
    storage.discard_project_media_export(*project[:2], "a1")
    assert unknown.read_bytes() == b"not an owned ZIP"
    held, _ = _test_export_open_570(project, "A1")
    with held:
        with pytest.raises(storage.MediaExportStorageError):
            storage.discard_project_media_export(*project[:2], "A1")
        assert (directory / first.filename).is_file()
    storage.discard_project_media_export(*project[:2], "A1")
    storage.discard_project_media_export(*project[:2], "A1")
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project, "A1")
    assert (directory / other.filename).is_file()
    assert unknown.is_file()


@pytest.mark.allow_child('cmd', reason='Create an NTFS junction inside the temporary media output fixture')
def test_output_directory_redirect_cannot_publish_or_reap(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "sentinel.txt"
    marker.write_bytes(b"keep")
    link = project[2] / "agent_media_exports"
    _redirect(link, outside)
    try:
        with pytest.raises(storage.MediaExportStorageError):
            _test_export_write_570(project)
        with pytest.raises(FileNotFoundError):
            _test_export_open_570(project)
        assert list(outside.iterdir()) == [marker]
        assert marker.read_bytes() == b"keep"
    finally:
        _remove_redirect(link)


def test_quota_preserves_open_download_and_leaves_unknown_files(project, monkeypatch):
    monkeypatch.setattr(storage, "MAX_PROJECT_ARCHIVES", 2)
    first = _test_export_write_570(project, "01")
    _test_export_write_570(project, "02")
    output_dir = project[2] / "agent_media_exports"
    unknown = output_dir / "unknown.zip"
    unknown.write_bytes(b"keep")
    held, _ = _test_export_open_570(project, "01")
    with held:
        _test_export_write_570(project, "03")
        with zipfile.ZipFile(held) as archive:
            assert archive.testzip() is None
        assert (output_dir / first.filename).exists()
        with pytest.raises(FileNotFoundError):
            _test_export_open_570(project, "02")
    _test_export_write_570(project, "04")
    assert {p.name for p in output_dir.glob("media-export-*.zip")} == {"media-export-03.zip", "media-export-04.zip"}
    assert unknown.read_bytes() == b"keep"


def test_byte_quota_refuses_oversized_export_without_evicting_existing(project, monkeypatch):
    first = _test_export_write_570(project)
    monkeypatch.setattr(storage, "MAX_PROJECT_ARCHIVE_BYTES", first.size)
    _test_export_write_570(project, "02")
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project)
    project[3].write_bytes(b"x" * (first.size + 1))
    with pytest.raises(storage.ExportQuotaExceeded):
        _test_export_write_570(project, "03")
    stream, _ = _test_export_open_570(project, "02")
    stream.close()
    assert not list((project[2] / "agent_media_exports").glob("*.tmp"))


_CRASH_WRITER = """
import sys, time
from firefly_projects import ProjectStore
from app.services.agent_media_export_storage import write_project_media_export
root, project_id, expected = sys.argv[1:]
store = ProjectStore(root, snapshot_delay=0)
calls = 0
def validate():
    global calls
    calls += 1
    if calls == 2:
        print('ready', flush=True)
        time.sleep(60)
write_project_media_export(store, project_id, 'ca5', [('asset', {'filename': 'asset.png'}, 'asset.png', expected)], validate=validate, cancelled=lambda: False)
"""


def test_killed_writer_reaps_temp_on_reopen_without_touching_unknown(project):
    store, project_id, directory, source, record = project
    expected = _test_export_entries_570(source, record)[0][3]
    _test_export_write_570(project, "a2")
    output_dir = directory / "agent_media_exports"
    unknown = output_dir / "unrecognized.tmp"
    unknown.write_bytes(b"keep")
    with subprocess.Popen([sys.executable, "-c", _CRASH_WRITER, str(store.root), project_id, expected],
                          cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as writer:
        try:
            assert writer.stdout.readline().strip() == "ready"
            assert len(list(output_dir.glob("*.tmp"))) == 2
            assert not (output_dir / "media-export-ca5.zip").exists()
            with pytest.raises(storage.ExportCancelled):
                _test_export_write_570(project, "c0", cancelled=lambda: True)
            assert len(list(output_dir.glob("*.tmp"))) == 2
        finally:
            writer.kill()
            writer.communicate(timeout=15)
    fresh_store = ProjectStore(store.root, snapshot_delay=0)
    with pytest.raises(FileNotFoundError):
        storage.open_project_media_export(fresh_store, project_id, "ca5")
    assert list(output_dir.glob("*.tmp")) == [unknown]
    assert unknown.read_bytes() == b"keep"
    stream, _ = storage.open_project_media_export(fresh_store, project_id, "a2")
    stream.close()
    assert _test_export_write_570(project, "ca5").export_id == "ca5"


_CRASH_AFTER_RENAME = """
import os, sys
from firefly_projects import ProjectStore
from app.services.agent_media_export_storage import write_project_media_export
root, project_id, expected = sys.argv[1:]
store = ProjectStore(root, snapshot_delay=0)
real_rename = os.rename if os.name == 'nt' else os.replace
def kill_after_rename(source, target):
    real_rename(source, target)
    os._exit(17)
if os.name == 'nt':
    os.rename = kill_after_rename
else:
    os.replace = kill_after_rename
write_project_media_export(store, project_id, 'ca5', [('asset', {'filename': 'asset.png'}, 'asset.png', expected)], validate=lambda: None, cancelled=lambda: False)
"""


def test_process_death_after_rename_leaves_replayable_zip(project):
    store, project_id, directory, source, record = project
    entries = _test_export_entries_570(source, record, "asset.png")
    child = subprocess.run([sys.executable, "-c", _CRASH_AFTER_RENAME, str(store.root), project_id, entries[0][3]],
                           cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
    assert child.returncode == 17, child.stderr
    assert not list((directory / "agent_media_exports").glob("*.tmp"))
    reopened = ProjectStore(store.root, snapshot_delay=0)
    stream, metadata = storage.open_project_media_export(reopened, project_id, "ca5")
    with stream, zipfile.ZipFile(stream) as archive:
        assert archive.read("asset.png") == source.read_bytes()
    assert _test_export_write_570(project, "ca5", entries=entries, validate=lambda: pytest.fail("replay rebuilt ZIP")) == metadata


def test_large_source_inspection_and_zip_stream_use_bounded_python_memory(project):
    store, project_id, _, source, record = project
    chunk = b"ab\x00\xff" * (256 * 1024)
    expected = hashlib.sha256()
    with source.open("wb") as handle:
        for _ in range(48):
            handle.write(chunk)
            expected.update(chunk)
    tracemalloc.start()
    try:
        info = storage.inspect_export_source(store, project_id, record)
        meta = _test_export_write_570(project, entries=[("asset", record, "asset.png", expected.hexdigest())])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert info.digest == expected.hexdigest()
    assert meta.size > info.size == 48 * 1024**2
    assert peak < 12 * 1024**2
    result = hashlib.sha256()
    stream, _ = _test_export_open_570(project)
    with stream, zipfile.ZipFile(stream) as archive, archive.open("asset.png") as member:
        for payload in iter(lambda: member.read(1024**2), b""):
            result.update(payload)
    assert result.hexdigest() == expected.hexdigest()


def test_export_200_large_members_has_bounded_python_memory_570(project):
    store, project_id, _, source, record = project
    chunk = b'\x00\xff' * (512 * 1024)
    entries = []
    for index in range(200):
        filename = f'fixture-{index}.jpg'
        suffix = index.to_bytes(2, 'big')
        with source.with_name(filename).open('wb') as stream:
            stream.write(chunk)
            stream.write(chunk)
            stream.write(suffix)
        digest = hashlib.sha256()
        digest.update(chunk)
        digest.update(chunk)
        digest.update(suffix)
        entries.append((f'asset-{index}', {**record, 'filename': filename}, filename, digest.hexdigest()))

    tracemalloc.start()
    try:
        meta = _test_export_write_570(project, entries=entries)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f'200 ZIP entries / {meta.total_bytes} original bytes / {peak} peak Python bytes')
    assert meta.entry_count == 200 and meta.total_bytes == 200 * (2 * len(chunk) + 2)
    assert peak < 12 * 1024**2
    stream, _ = _test_export_open_570(project)
    with stream, zipfile.ZipFile(stream) as archive:
        assert archive.namelist() == [entry[2] for entry in entries]
        for _, _, name, expected in entries:
            digest = hashlib.sha256()
            with archive.open(name) as member:
                for payload in iter(lambda: member.read(1024**2), b''):
                    digest.update(payload)
            assert digest.hexdigest() == expected


def test_project_duplication_fly_and_trash_keep_export_private(project, tmp_path):
    store, project_id, directory, _, _ = project
    meta = _test_export_write_570(project)
    duplicate_id = store.duplicate_project(project_id)["id"]
    assert not (store.root / duplicate_id / "agent_media_exports").exists()
    fly = tmp_path / "portable.fly"
    store.export_fly_to(project_id, fly)
    with zipfile.ZipFile(fly) as archive:
        assert not any(name.startswith("agent_media_exports/") for name in archive.namelist())
    store.trash_project(project_id)
    assert not directory.exists()
    with pytest.raises(FileNotFoundError):
        _test_export_open_570(project)
    store.restore_project(project_id)
    handle, opened_meta = _test_export_open_570(project)
    handle.close()
    assert opened_meta == meta
