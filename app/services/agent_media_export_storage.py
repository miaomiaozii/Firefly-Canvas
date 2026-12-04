"""Project-lifetime ZIPs for approved Agent media exports (#570)."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import struct
import time
import unicodedata
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Callable, Iterable, Mapping

from firefly_projects import ProjectStore, ProjectStoreError, _canonical_drive_key

if os.name == "nt":
    import msvcrt
else:
    import fcntl


MAX_PROJECT_ARCHIVES = 20
MAX_PROJECT_ARCHIVE_BYTES = 2_000_000_000
_MAX_MEMBERS = 1000
_MAX_NAME_BYTES = 255
_CHUNK_BYTES = 1024 * 1024
_DIRECTORY = "agent_media_exports"
_LOCK_NAME = ".media-export.lock"
_ID = re.compile(r"[0-9a-fA-F]{1,64}")
_ARCHIVE_NAME = re.compile(r"media-export-([0-9a-fA-F]{1,64})\.zip")
_TEMP_NAME = re.compile(r"\.media-export-[0-9a-f]{32}\.tmp")
_PROJECT_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_ASSET_ID = re.compile(r"[A-Za-z0-9._-]{1,200}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FORBIDDEN_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_MAGIC = b"firefly-agent-media-export-v1\0"
_COMMENT_BYTES = len(_MAGIC) + 128
_ZIP_END = struct.Struct("<4s4H2LH")
_LOCAL_HEADER_BYTES = 30
_CENTRAL_HEADER_BYTES = 46
_ZIP64_LOCATOR_BYTES = 20
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_OPEN_FLAGS = getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class MediaExportStorageError(RuntimeError):
    """A storage failure whose message does not contain local paths."""


class ExportSourceUnavailable(MediaExportStorageError):
    """The owned original was missing, unsafe, or changed."""


class ExportCancelled(MediaExportStorageError):
    """Cancellation observed before publication."""


class ExportQuotaExceeded(MediaExportStorageError):
    """The archive would exceed the project retention budget."""


@dataclass(frozen=True)
class ExportSource:
    digest: str
    size: int


@dataclass(frozen=True)
class ProjectMediaExport:
    export_id: str
    filename: str
    size: int
    entry_count: int
    total_bytes: int


@dataclass(frozen=True)
class _Entry:
    asset_id: str
    source_parts: tuple[str, ...]
    archive_name: str
    digest: str


@dataclass(frozen=True)
class _FileSnapshot:
    path: Path
    parents: tuple[tuple[int, int], ...]
    fingerprint: tuple[int, ...]

    def check(self) -> None:
        if (_directory_identity(self.path.parent) != self.parents
                or _fingerprint(_regular(self.path)) != self.fingerprint):
            raise OSError("File changed")


class _CallbackFailure(Exception):
    def __init__(self, error: Exception):
        self.error = error


def _call(callback):
    try:
        return callback()
    except Exception as exc:
        raise _CallbackFailure(exc) from exc


def _check_cancelled(cancelled: Callable[[], bool]) -> None:
    if _call(cancelled):
        raise ExportCancelled("媒体导出已取消")


def _portable_component(name: object) -> bool:
    if not isinstance(name, str) or not name or name.endswith((".", " ")) or _FORBIDDEN_NAME.search(name):
        return False
    try:
        return len(name.encode("utf-8")) <= _MAX_NAME_BYTES and not PureWindowsPath(name).is_reserved()
    except UnicodeError:
        return False


def _name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name.casefold())


def _source_parts(record: Mapping[str, object]) -> tuple[str, ...]:
    filename = record.get("filename") if isinstance(record, Mapping) else None
    if not isinstance(filename, str) or len(filename) > 1024:
        raise ExportSourceUnavailable("项目媒体不可用或已变更")
    parts = tuple(filename.split("/"))
    if not all(_portable_component(part) for part in parts):
        raise ExportSourceUnavailable("项目媒体不可用或已变更")
    return parts


def _matches(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _export_storage_entries(entries: Iterable[tuple[str, Mapping[str, object], str, str]]) -> list[_Entry]:
    prepared = []
    ids, names = set(), set()
    for asset_id, record, name, digest in entries:
        if (len(prepared) == _MAX_MEMBERS or not _matches(_ASSET_ID, asset_id)
                or asset_id in ids or not _portable_component(name) or not _matches(_DIGEST, digest)):
            raise MediaExportStorageError("媒体导出清单无效")
        name_key = _name_key(name)
        if name_key in names:
            raise MediaExportStorageError("媒体导出文件名重复")
        names.add(name_key)
        ids.add(asset_id)
        prepared.append(_Entry(asset_id, _source_parts(record), name, digest))
    if not prepared:
        raise MediaExportStorageError("媒体导出清单为空")
    return prepared


def _not_redirect(info: os.stat_result) -> bool:
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _directory_identity(path: Path) -> tuple[tuple[int, int], ...]:
    identity = []
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if not _not_redirect(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError("Not an owned directory")
        identity.append((info.st_dev, info.st_ino))
    if _canonical_drive_key(str(path.resolve(strict=True))) != _canonical_drive_key(str(path)):
        raise OSError("Directory redirected")
    return tuple(identity)


def _project_directory(store: ProjectStore, project_id: str) -> Path:
    if not _matches(_PROJECT_ID, project_id) or not _portable_component(project_id):
        raise FileNotFoundError("项目不可用")
    path = store.root / project_id
    _directory_identity(path)
    return path


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if not _not_redirect(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("Not an owned regular file")
    return info


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _same_file(path_fingerprint: tuple[int, ...], handle_fingerprint: tuple[int, ...]) -> bool:
    # Windows fstat and lstat may expose different meanings for ctime;
    # compare ctime only between observations made through the same API.
    return (path_fingerprint[:4] == handle_fingerprint[:4] and path_fingerprint[5] == handle_fingerprint[5]
            and (os.name == "nt" or path_fingerprint[4] == handle_fingerprint[4]))


def _open_checked(path: Path) -> tuple[BinaryIO, _FileSnapshot]:
    snapshot = _FileSnapshot(path, _directory_identity(path.parent), _fingerprint(_regular(path)))
    stream = os.fdopen(os.open(path, os.O_RDONLY | _OPEN_FLAGS), "rb")
    try:
        if not _same_file(snapshot.fingerprint, _fingerprint(os.fstat(stream.fileno()))):
            raise OSError("File changed while opening")
        snapshot.check()
        return stream, snapshot
    except BaseException:
        stream.close()
        raise


def _source_stream(project: Path, source_parts: tuple[str, ...], *, write=None, check=lambda: None,
                   byte_limit: int | None = None) -> tuple[ExportSource, _FileSnapshot]:
    try:
        stream, snapshot = _open_checked(project.joinpath("media", *source_parts))
        with stream:
            initial_handle = _fingerprint(os.fstat(stream.fileno()))
            if not _same_file(snapshot.fingerprint, initial_handle):
                raise OSError("File changed before reading")
            size = snapshot.fingerprint[2]
            if byte_limit is not None and size > byte_limit:
                raise ExportQuotaExceeded("媒体导出超过项目存储限额")
            digest = hashlib.sha256()
            read_size = 0
            while True:
                check()
                data = stream.read(_CHUNK_BYTES)
                if not data:
                    break
                read_size += len(data)
                if read_size > size:
                    raise OSError("File grew while reading")
                digest.update(data)
                if write is not None:
                    write(data)
            snapshot.check()
            if read_size != size or _fingerprint(os.fstat(stream.fileno())) != initial_handle:
                raise OSError("File changed while reading")
        return ExportSource(digest.hexdigest(), size), snapshot
    except OSError:
        raise ExportSourceUnavailable("项目媒体不可用或已变更") from None


def inspect_export_source(store: ProjectStore, project_id: str, record: Mapping[str, object]) -> ExportSource:
    """Measure an original from the raw project media index, never its `path` field."""
    try:
        project = _project_directory(store, project_id)
        return _source_stream(project, _source_parts(record))[0]
    except OSError:
        raise ExportSourceUnavailable("项目媒体不可用或已变更") from None


def _export_name(export_id: str) -> str:
    if not _matches(_ID, export_id):
        raise MediaExportStorageError("媒体导出标识无效")
    return f"media-export-{export_id}.zip"


def _binding(project_id: str, export_id: str) -> bytes:
    return _MAGIC + hashlib.sha256(f"{project_id}\0{export_id}".encode("ascii")).hexdigest().encode("ascii")


def _manifest_key(entries: list[_Entry]) -> bytes:
    manifest = [(entry.asset_id, entry.source_parts, entry.archive_name, entry.digest) for entry in entries]
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode("ascii")).hexdigest().encode("ascii")


def _archive_metadata(stream: BinaryIO, project_id: str, export_id: str) -> tuple[ProjectMediaExport, bytes]:
    # Bound the central directory before ZipFile allocates it. Our STORED ZIPs
    # don't need Zip64 or arbitrary-length metadata under the project quota.
    size = os.fstat(stream.fileno()).st_size
    tail_size = _ZIP_END.size + _COMMENT_BYTES
    if not tail_size < size <= 2_000_000_000:
        raise ValueError("Invalid archive size")
    stream.seek(-tail_size, os.SEEK_END)
    end, comment = stream.read(_ZIP_END.size), stream.read(_COMMENT_BYTES)
    signature, disk, cd_disk, disk_count, count, cd_size, cd_start, comment_size = _ZIP_END.unpack(end)
    if (signature != b"PK\x05\x06" or disk or cd_disk or disk_count != count or not 1 <= count <= _MAX_MEMBERS
            or comment_size != _COMMENT_BYTES
            or not _CENTRAL_HEADER_BYTES * count <= cd_size <= (_CENTRAL_HEADER_BYTES + _MAX_NAME_BYTES) * count
            or cd_start + cd_size != size - tail_size or not comment.startswith(_binding(project_id, export_id))
            or not re.fullmatch(rb"[0-9a-f]{64}", comment[-64:])):
        raise ValueError("Not a project media ZIP")
    stream.seek(-tail_size - _ZIP64_LOCATOR_BYTES, os.SEEK_END)
    if stream.read(4) == _ZIP64_LOCATOR_SIGNATURE:
        raise ValueError("ZIP64 is not used by project media ZIPs")
    with zipfile.ZipFile(stream) as archive:
        members = archive.infolist()
        names = {_name_key(member.filename) for member in members}
        if len(members) != count or len(names) != count or archive.comment != comment:
            raise ValueError("Invalid media ZIP members")
        payload_bytes, local_offset = 0, 0
        for member in members:
            name = member.orig_filename
            if (not _portable_component(name) or member.extra or member.comment
                    or member.flag_bits != (0 if name.isascii() else 0x800)
                    or member.compress_type != zipfile.ZIP_STORED or member.file_size != member.compress_size
                    or member.header_offset != local_offset):
                raise ValueError("Invalid media ZIP member")
            payload_bytes += member.file_size
            local_offset += _LOCAL_HEADER_BYTES + len(name.encode("utf-8")) + member.file_size
        if local_offset != cd_start:
            raise ValueError("Invalid media ZIP payload length")
    stream.seek(0)
    return ProjectMediaExport(export_id, _export_name(export_id), size, count, payload_bytes), comment[-64:]


def _open_archive(path: Path, project_id: str, export_id: str) -> tuple[BinaryIO, ProjectMediaExport, bytes]:
    stream, snapshot = _open_checked(path)
    try:
        metadata, manifest = _archive_metadata(stream, project_id, export_id)
        snapshot.check()
        return stream, metadata, manifest
    except BaseException:
        stream.close()
        raise


def _lock_busy(exc: OSError) -> bool:
    return exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}


def _try_namespace_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if not _lock_busy(exc):
            raise
        return False
    return True


@contextmanager
def _namespace(directory: Path, *, create: bool, check=lambda: None):
    if create:
        directory.mkdir(exist_ok=True)
    identity = _directory_identity(directory)
    lock_path = directory / _LOCK_NAME
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_EXCL | _OPEN_FLAGS, 0o600)
    except FileExistsError:
        _regular(lock_path)
        fd = os.open(lock_path, os.O_RDWR | _OPEN_FLAGS)
    try:
        # The OS releases this lock even if a writer dies during the ZIP stream.
        while not _try_namespace_lock(fd):
            check()
            time.sleep(0.025)
        if (not _same_file(_fingerprint(_regular(lock_path)), _fingerprint(os.fstat(fd)))
                or _directory_identity(directory) != identity):
            raise OSError("Export directory changed")
        for entry in directory.iterdir():
            if _TEMP_NAME.fullmatch(entry.name):
                _unlink_temp(entry, identity)
        yield identity
    finally:
        os.close(fd)


def _unlink_temp(path: Path, identity: tuple[tuple[int, int], ...]) -> None:
    try:
        if _directory_identity(path.parent) != identity:
            return
        _regular(path)
        path.unlink()
    except OSError:
        # Suspicious or busy files are not followed; a later visit can retry.
        return


_ARCHIVE_ERRORS = (OSError, ValueError, zipfile.BadZipFile, struct.error, NotImplementedError)


def _evict_owned_export(path: Path, identity: tuple[tuple[int, int], ...], fingerprint: tuple[int, ...]) -> bool:
    try:
        if _directory_identity(path.parent) != identity or _fingerprint(_regular(path)) != fingerprint:
            raise OSError("Export eviction target changed")
        if os.name == "nt":
            # CRT download handles deny delete sharing until response close.
            path.unlink()
        else:
            stream, snapshot = _open_checked(path)
            with stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                snapshot.check()
                if snapshot.fingerprint != fingerprint or snapshot.parents != identity:
                    raise OSError("Export eviction target changed")
                path.unlink()
    except OSError:
        return False
    return True


def _enforce_quota(directory: Path, identity: tuple[tuple[int, int], ...], project_id: str, size: int) -> None:
    archives = []
    for path in directory.iterdir():
        match = _ARCHIVE_NAME.fullmatch(path.name)
        if match is None:
            continue
        try:
            handle, metadata, _ = _open_archive(path, project_id, match.group(1))
            with handle:
                fingerprint = _fingerprint(_regular(path))
                if not _same_file(fingerprint, _fingerprint(os.fstat(handle.fileno()))):
                    continue
            archives.append((fingerprint[3], path.name, path, metadata.size, fingerprint))
        except _ARCHIVE_ERRORS:
            continue
    count = len(archives) + 1
    total = sum(item[3] for item in archives) + size
    for _, _, path, archive_size, fingerprint in sorted(archives):
        if count <= MAX_PROJECT_ARCHIVES and total <= MAX_PROJECT_ARCHIVE_BYTES:
            break
        if _evict_owned_export(path, identity, fingerprint):
            count -= 1
            total -= archive_size
    if count > MAX_PROJECT_ARCHIVES or total > MAX_PROJECT_ARCHIVE_BYTES:
        raise ExportQuotaExceeded("媒体导出超过项目存储限额")


@contextmanager
def _project_operation(store: ProjectStore, project_id: str, check=lambda: None):
    lock = store._project_operation_lock(project_id)
    while not lock.acquire(timeout=0.025):
        check()
    try:
        yield
    finally:
        lock.release()


def _pack(temporary: Path, project: Path, comment: bytes, entries: list[_Entry], check) -> list[_FileSnapshot]:
    snapshots = []
    bytes_left = MAX_PROJECT_ARCHIVE_BYTES - _ZIP_END.size - len(comment)
    # STORED avoids recompressing media and lets us budget before the large reads.
    bytes_left -= sum(_LOCAL_HEADER_BYTES + _CENTRAL_HEADER_BYTES + 2 * len(entry.archive_name.encode("utf-8"))
                      for entry in entries)
    if bytes_left < 0:
        raise ExportQuotaExceeded("媒体导出超过项目存储限额")
    with temporary.open("xb") as output:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            archive.comment = comment
            for entry in entries:
                check()
                with archive.open(entry.archive_name, "w") as member:
                    info, snapshot = _source_stream(project, entry.source_parts, write=member.write,
                                                    check=check, byte_limit=bytes_left)
                if info.digest != entry.digest:
                    raise ExportSourceUnavailable("项目媒体不可用或已变更")
                snapshots.append(snapshot)
                bytes_left -= info.size
        output.flush()
        os.fsync(output.fileno())
    return snapshots


def _write_locked(store: ProjectStore, project: Path, project_id: str, export_id: str, name: str,
                  entries: list[_Entry], directory: Path, identity: tuple[tuple[int, int], ...],
                  validate, check) -> ProjectMediaExport:
    final = directory / name
    manifest = _manifest_key(entries)
    try:
        stream, metadata, existing = _open_archive(final, project_id, export_id)
    except FileNotFoundError:
        pass
    except _ARCHIVE_ERRORS:
        raise MediaExportStorageError("媒体导出标识已被占用") from None
    else:
        stream.close()
        if existing != manifest:
            raise MediaExportStorageError("该媒体导出已绑定其他清单")
        return metadata
    check()
    _call(validate)
    check()
    temporary = directory / f".media-export-{uuid.uuid4().hex}.tmp"
    try:
        if _directory_identity(directory) != identity:
            raise OSError("Export directory changed")
        snapshots = _pack(temporary, project, _binding(project_id, export_id) + manifest, entries, check)
        stream, metadata, _ = _open_archive(temporary, project_id, export_id)
        stream.close()
        if metadata.size > MAX_PROJECT_ARCHIVE_BYTES:
            raise ExportQuotaExceeded("媒体导出超过项目存储限额")
        # Keep the Store order used by trash/move: project operation first,
        # then Store lock. The last manifest validation and rename are one
        # critical section with respect to supported project mutations.
        with store._lock:
            check()
            _call(validate)
            try:
                for snapshot in snapshots:
                    snapshot.check()
            except OSError:
                raise ExportSourceUnavailable("项目媒体不可用或已变更") from None
            check()
            if _directory_identity(directory) != identity or os.path.lexists(final):
                raise OSError("Publication destination changed")
            temporary_fingerprint = _fingerprint(_regular(temporary))
            _enforce_quota(directory, identity, project_id, metadata.size)
            check()
            if (_directory_identity(directory) != identity or os.path.lexists(final)
                    or _fingerprint(_regular(temporary)) != temporary_fingerprint):
                raise OSError("Publication destination changed")
            # Within the OS-locked namespace a single rename is the commit point.
            if os.name == "nt":
                os.rename(temporary, final)
            else:
                os.replace(temporary, final)
    except BaseException:
        _unlink_temp(temporary, identity)
        raise
    return metadata


def write_project_media_export(
    store: ProjectStore, project_id: str, export_id: str,
    entries: Iterable[tuple[str, Mapping[str, object], str, str]], *,
    validate: Callable[[], None], cancelled: Callable[[], bool],
) -> ProjectMediaExport:
    """Commit an approved manifest or return its already-published result."""
    name = _export_name(export_id)
    try:
        prepared = _export_storage_entries(entries)
        if not _matches(_PROJECT_ID, project_id):
            raise FileNotFoundError("项目不可用")
        check = lambda: _check_cancelled(cancelled)
        with _project_operation(store, project_id, check):
            project = _project_directory(store, project_id)
            directory = project / _DIRECTORY
            if not os.path.lexists(directory):
                check()
            with _namespace(directory, create=True, check=check) as identity:
                return _write_locked(store, project, project_id, export_id, name, prepared, directory,
                                     identity, validate, check)
    except _CallbackFailure as exc:
        raise exc.error from None
    except (*_ARCHIVE_ERRORS, ProjectStoreError):
        raise MediaExportStorageError("项目媒体导出存储不可用") from None


def open_project_media_export(store: ProjectStore, project_id: str, export_id: str) -> tuple[BinaryIO, ProjectMediaExport]:
    """Open the owned archive once; the caller closes the returned download handle."""
    try:
        name = _export_name(export_id)
        if not _matches(_PROJECT_ID, project_id):
            raise FileNotFoundError("项目不可用")
        with _project_operation(store, project_id):
            directory = _project_directory(store, project_id) / _DIRECTORY
            with _namespace(directory, create=False):
                stream, metadata, _ = _open_archive(directory / name, project_id, export_id)
                try:
                    if os.name != "nt":
                        fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                    return stream, metadata
                except BaseException:
                    stream.close()
                    raise
    except (*_ARCHIVE_ERRORS, ProjectStoreError, MediaExportStorageError):
        raise FileNotFoundError("媒体导出不可用") from None


def discard_project_media_export(store: ProjectStore, project_id: str, export_id: str) -> None:
    """Roll back this exact already-published ID; never remove an unrelated file."""
    name = _export_name(export_id)
    if not _matches(_PROJECT_ID, project_id):
        return
    try:
        with _project_operation(store, project_id):
            directory = _project_directory(store, project_id) / _DIRECTORY
            with _namespace(directory, create=False) as identity:
                path = directory / name
                try:
                    stream, _, _ = _open_archive(path, project_id, export_id)
                    with stream:
                        fingerprint = _fingerprint(_regular(path))
                        if not _same_file(fingerprint, _fingerprint(os.fstat(stream.fileno()))):
                            raise OSError("Publication changed before rollback")
                except _ARCHIVE_ERRORS:
                    return
                if not _evict_owned_export(path, identity, fingerprint):
                    raise MediaExportStorageError("媒体导出暂时无法撤回")
    except FileNotFoundError:
        return
    except (*_ARCHIVE_ERRORS, ProjectStoreError):
        raise MediaExportStorageError("项目媒体导出存储不可用") from None
