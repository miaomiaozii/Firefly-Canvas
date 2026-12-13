"""Project-owned persistence for Firefly Canvas.

The store intentionally has no default project.  Each project directory owns
exactly one ``canvas.json`` and callers submit small mutations; full JSON
snapshots are written by a throttled background timer.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import math
import mimetypes
from app.media_types import MEDIA_EXTENSIONS, media_kind, sniff_media_path, sniff_media_type
import os
from app.constants import NODE_TYPE_AGENT, NODE_TYPE_GROUP, NODE_TYPE_IMAGE, NODE_TYPE_LOCAL_EDIT
from app import soon_h3_usage
import re
import shutil
import stat
import threading
import time
import uuid
from contextlib import contextmanager
import zipfile
import zlib
import urllib.parse
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Iterable, List

from firefly_diagnostics import emit as _diag_emit
from firefly_project_cover import COVER_ERRORS, cover_live_image_path, first_live_project_image, warm_project_cover
import firefly_json_io


DEFAULT_PROJECTS_ROOT = Path(r"D:\Firefly-Canvas-Projects")
MEDIA_TRASH_RETENTION_MS = 7 * 24 * 60 * 60 * 1000
ORIGINAL_MEDIA_TRANSACTION_FORMAT = "firefly-original-media-transaction-v1"
ORIGINAL_MEDIA_TRANSACTION_NAME = "original-media-transaction.json"
LOCAL_EDIT_RECEIPTS_NAME = "local-edit-receipts.json"
LOCAL_EDIT_TERMINAL_RECEIPTS = 64
FLY_MAX_METADATA_BYTES = 64 * 1024 * 1024
logger = logging.getLogger(__name__)


class ProjectStoreError(RuntimeError):
    pass


class ProjectDocumentUnavailable(ProjectStoreError):
    """Reading failed without evidence that the document is damaged."""


class ProjectHistoryUnavailable(ProjectDocumentUnavailable):
    """A generation settlement cannot write its history sidecar yet."""


class ProjectNotFound(ProjectStoreError):
    pass


class ProjectShutdownPending(ProjectStoreError):
    """This process has already committed to a controlled stop."""


class ProjectImageReferenceError(ProjectStoreError):
    """The requested media exists but is not a project image."""


class InvalidMutation(ProjectStoreError):
    pass


class MissingMutationMedia(InvalidMutation):
    """Distinguish missing references without logging the untrusted asset ID."""


class HistoryTaskInProgress(ProjectStoreError):
    """A generation callback still owns the progress record and its outputs."""


class RevisionConflict(ProjectStoreError):
    def __init__(self, canvas: Dict[str, Any], message: str = "画布已在其他窗口更新"):
        super().__init__(message)
        self.canvas = canvas


class CleanupDrift(ProjectStoreError):
    """A cleanup confirmation no longer matches the project's current state."""


def _canonical_drive_key(path_text: str) -> str:
    """返回用于包含比较的路径形式（规范化大小写，并去掉 Windows 扩展长度前缀）。

    ``Path.resolve()``（``ntpath.realpath``）在非严格解析时可能保留 ``\\?\\``
    前缀：它对同一目标做两次 ``_getfinalpathname`` 查询，仅当两次 winerror
    一致才剥离前缀；父目录被并发创建时 winerror 由 3 变为 2，前缀残留。
    ``splitdrive`` 把 ``\\?\\c:`` 当作与 ``c:`` 不同的盘，会把同盘的合法
    路径误判为越界，因此比较前先把两侧都归一化。
    """
    text = os.path.normcase(path_text)
    if text.startswith("\\\\?\\unc\\"):
        return "\\\\" + text[len("\\\\?\\unc\\"):]
    if text.startswith("\\\\?\\"):
        return text[len("\\\\?\\"):]
    return text


def path_is_within(root: Path | str, candidate: Path | str) -> bool:
    """``candidate`` 是否位于 ``root`` 内（含相等）；跨盘或不可比时返回 ``False``。

    #195：两侧先过 ``_canonical_drive_key``。直接 ``os.path.commonpath`` 在
    一侧带 ``\\?\\`` 扩展前缀、另一侧不带时会抛
    ``ValueError: Paths don't have the same drive``；调用方若用
    ``except ValueError: pass`` 兑底，就会把安全检查静默跳过。
    """
    root_key = _canonical_drive_key(str(root))
    candidate_key = _canonical_drive_key(str(candidate))
    try:
        return os.path.commonpath([root_key, candidate_key]) == root_key
    except ValueError:
        return False


def _validated_projects_root(value: Path | str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        raise ProjectStoreError("项目库路径必须是绝对路径")
    resolved = candidate.resolve()
    repository = Path(__file__).resolve().parent
    if path_is_within(repository, resolved):
        raise ProjectStoreError("项目库不能位于 Git 代码仓库内")
    if os.environ.get("FIREFLY_TEST_MODE") and DEFAULT_PROJECTS_ROOT.is_absolute():
        if path_is_within(DEFAULT_PROJECTS_ROOT.resolve(), resolved):
            raise ProjectStoreError(
                "FIREFLY_TEST_MODE 拒绝使用真实项目库或其子目录；请将 FIREFLY_PROJECTS_ROOT 指向隔离目录"
            )
    return resolved


def default_projects_root() -> Path:
    configured = os.environ.get("FIREFLY_PROJECTS_ROOT", "").strip()
    if not configured and os.environ.get("FIREFLY_TEST_MODE"):
        raise ProjectStoreError("FIREFLY_TEST_MODE 下必须设置隔离的 FIREFLY_PROJECTS_ROOT")
    return _validated_projects_root(configured or DEFAULT_PROJECTS_ROOT)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clean_project_id(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", str(value or ""))
    if not cleaned or cleaned != value:
        raise ProjectNotFound("项目不存在")
    return cleaned


def _read_json(path: Path, *, object_pairs_hook=None) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle, object_pairs_hook=object_pairs_hook)
    if not isinstance(value, dict):
        raise ValueError("JSON root must be an object")
    return value


def _read_project_document(path: Path, *, object_pairs_hook=None) -> Dict[str, Any]:
    for delay in (0.01, 0.02, 0.04, None):
        try:
            return (_read_json(path) if object_pairs_hook is None else
                    _read_json(path, object_pairs_hook=object_pairs_hook))
        except FileNotFoundError:
            raise
        except OSError as exc:
            if delay is None:
                raise ProjectDocumentUnavailable(f"{path.name} 暂不可用，请稍后重试") from exc
            time.sleep(delay)
    raise AssertionError("unreachable")


def _read_auxiliary_document(path: Path, field: str, kind: type, *, repair: bool = True) -> Any:
    try:
        value = _read_project_document(path).get(field)
        if not isinstance(value, kind):
            raise ValueError(f"invalid {field}")
        return value
    except FileNotFoundError:
        return kind()
    except ValueError as exc:
        if not repair:
            raise ProjectStoreError(f"{path.name} 损坏，请先恢复") from exc
        if firefly_json_io.quarantine_corrupt_json(path) is None:
            raise ProjectDocumentUnavailable(f"{path.name} 损坏且无法隔离，原文件未覆盖") from exc
        return kind()


def _write_auxiliary_document(path: Path, field: str, value: Any, kind: type) -> None:
    existing = _read_auxiliary_document(path, field, kind)
    # The flush contract still reports write failures for unchanged history.
    # Only rotate backups when the incumbent contains a different nonempty value.
    try:
        _write_json_atomic(path, {field: value}, keep_backup=bool(existing) and existing != value, backup_count=3)
    except PermissionError as exc:
        raise ProjectDocumentUnavailable(f"{path.name} 暂不可用，请稍后重试") from exc


def _write_json_atomic(
    path: Path, value: Dict[str, Any], *, keep_backup: bool, backup_count: int = 1,
    on_replaced: Callable[[], None] | None = None,
) -> None:
    if on_replaced is None:
        firefly_json_io.write_json_atomic(path, value, keep_backup=keep_backup, backup_count=backup_count)
    else:
        firefly_json_io.write_json_atomic(
            path, value, keep_backup=keep_backup, backup_count=backup_count, on_replaced=on_replaced
        )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _library_manifest(root: Path) -> Dict[str, Any]:
    if not root.exists():
        return {"directories": [], "files": {}}
    directories: List[str] = []
    files: Dict[str, Dict[str, Any]] = {}
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix().casefold()):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ProjectStoreError("项目库不能包含符号链接")
        if path.is_dir():
            directories.append(relative)
        elif path.is_file():
            files[relative] = {"size": path.stat().st_size, "sha256": _file_sha256(path)}
        else:
            raise ProjectStoreError(f"项目库包含不支持的文件类型: {relative}")
    return {"directories": directories, "files": files}


from firefly_projects_deletion import ProjectDeletionMixin
from firefly_projects_cleanup import ProjectCleanupMixin
from firefly_project_versions import ProjectVersionsMixin
from firefly_project_undo import ProjectUndoStackMixin
from firefly_project_annotations import ProjectAnnotationsMixin
from firefly_usage import ProjectUsageMixin
from firefly_withdrawn_refs import (
    AUTO_ARCHIVED_REFS, WITHDRAWN_HISTORY_REFS, WITHDRAWN_REFS, annotate_history, preserve_withdrawals,
)

# 生成原件的媒体 name 常常就是 <asset_id>.png；这种“名字”写回列表等于又把裸 ID
# 塞回用户眼前（#224 要修的就是这个），所以按裸 ID 形态剔除。
_BARE_ASSET_ID_RE = re.compile(r"^[0-9a-f]{24,}$", re.IGNORECASE)


_IMAGE_RESULT_DETACHMENT_NOTES = {
    "node_deleted": "原节点已删除",
    "restored_without_pending": "画布已恢复到未等待此结果的版本",
}


def image_result_detachment_reason(history) -> str:
    reason = (history or {}).get("result_detached_reason")
    return reason if isinstance(reason, str) and reason in _IMAGE_RESULT_DETACHMENT_NOTES else ""


def _generation_diagnostic_provider(record, pending=None):
    return str(record.get("actual_provider_id") or record.get("provider_id") or record.get("providerId")
               or (pending or {}).get("providerId") or record.get("requested_provider_id") or "unknown")


def _generation_history_run_id(record: Dict[str, Any], pending_tasks: List[Dict[str, Any]], task_id: str) -> str:
    # #441：分组由请求明确指定，不按结果节点猜测；旧无分组请求维持原语义。
    pending = next((item for item in pending_tasks if str(item.get("taskId") or "") == task_id), {})
    return str(record.get("run_id") or (record.get("request_payload") or {}).get("run_id")
               or pending.get("run_id") or (pending.get("requestPayload") or {}).get("run_id") or "")


def _image_retry_preserves_recovered_outputs(
    node: Dict[str, Any], history: List[Dict[str, Any]], task_id: str,
) -> bool:
    # #543: a recovery is part of a retry only if its durable ancestry proves it.
    pending = next((task for task in node.get("pendingTasks") or []
                    if isinstance(task, dict) and task.get("taskId") == task_id), {})
    retry_key = str(pending.get("idempotencyKey") or "")
    if not retry_key.startswith("retry:"):
        return False
    # A recovery that has already been removed or replaced must not affect later completions.
    visible_ids = {str(item["output_id"]) for item in node.get("images") or []
                   if isinstance(item, dict) and item.get("output_id")}
    if not visible_ids:
        return False
    history_by_task = {
        str(record["task_id"]): record for record in history
        if isinstance(record, dict) and record.get("type") == "online-image"
        and record.get("result_node_id") == node.get("id") and record.get("task_id")
    }
    seen = set()
    while retry_key.startswith("retry:"):
        parent_id = retry_key.removeprefix("retry:")
        record = history_by_task.get(parent_id)
        if record is None or parent_id in seen:
            break
        seen.add(parent_id)
        if (record.get("recovered") or record.get("status") == "partial_failed") and any(
            str(item.get("output_id") or "") in visible_ids
            for item in record.get("outputs") or [] if isinstance(item, dict)
        ):
            return True
        retry_key = str(record.get("idempotency_key") or "")
    return False


def _history_epoch_ms(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number * 1000 if number < 1e12 else number


def _late_image_write_keeps_live_outputs(
    node: Dict[str, Any], history: List[Dict[str, Any]], task_id: str, record: Dict[str, Any],
) -> bool:
    # #747: a task that already left pendingTasks (failed, then retrieved) may only replace what the
    # node showed when it started. Another generation that finished after that start is a newer paid
    # batch. #738's replacement boundary lives on the pending entry, which is gone by now, so the
    # durable history is the only witness. The start is the task's earliest persisted one: a caller that
    # rebuilt the task after a restart may not know it. Unknown times count as live: an extra image can
    # be deleted, a lost one cannot be brought back. Any record type counts (Agent runs write agent-image).
    if any(isinstance(task, dict) and task.get("taskId") == task_id for task in node.get("pendingTasks") or []):
        return False
    images = [item for item in node.get("images") or [] if isinstance(item, dict)]
    output_ids = {str(item["output_id"]) for item in images if item.get("output_id")}
    assets = {str(item.get("asset_id") or "") for item in images} - {""}
    bare_assets = {str(item.get("asset_id") or "") for item in images if not item.get("output_id")} - {""}
    if not assets and not output_ids:
        return False
    task_rows = [
        row for row in history if isinstance(row, dict)
        and str(row.get("task_id") or row.get("taskId") or "") == task_id
    ]
    if record.get("recovered"):
        # #757: an upload or a deleted history has no completion timestamp. Only the original
        # ordered occurrences can authorize replacement; matching bytes cannot prove placement.
        failed = next((row for row in reversed(task_rows) if row.get("result_node_id") == node.get("id")
                       and row.get("status") in ("failed", "timeout")), None)
        if not failed or _history_epoch_ms(failed.get("created_at") or failed.get("createdAt")) is None:
            return True
        upstream_id = str(failed.get("upstream_task_id") or "").strip()
        if upstream_id and upstream_id != record.get("upstream_task_id"):
            return True
        current_ids = [item.get("output_id") for item in images]
        if len(output_ids) != len(images) or failed.get("retrieval_prior_output_ids") != current_ids:
            return True
    starts = [
        _history_epoch_ms(row.get("created_at") or row.get("createdAt")) for row in (record, *task_rows)
    ]
    started = min((value for value in starts if value is not None), default=None)
    record_id = str(record.get("id") or "")
    for row in history:
        if (not isinstance(row, dict) or row.get("result_node_id") != node.get("id")
                or str(row.get("task_id") or "") == task_id or (record_id and str(row.get("id") or "") == record_id)):
            continue
        if not any(
            (str(output["output_id"]) in output_ids if output.get("output_id") else str(output.get("asset_id") or "") in assets)
            or str(output.get("asset_id") or "") in bare_assets
            for output in row.get("outputs") or [] if isinstance(output, dict)
        ):
            continue
        finished = _history_epoch_ms(row.get("completed_at") or row.get("completedAt"))
        if started is None or finished is None or finished >= started:
            return True
    return False


def _exact_canvas_batch(before, before_history, after, history, mutations) -> bool:
    """ADR 0031: certify the entire post-normalization document, not just submitted nodes."""
    if not mutations or "logs" in before or any(item.get("op") != "upsert_node" for item in mutations):
        return False
    nodes = list(before.get("nodes") or [])
    positions = {}
    for index, node in enumerate(nodes):
        key = node.get("id") if isinstance(node, dict) else None
        if not isinstance(key, str) or not key or key in positions:
            return False
        positions[key] = index
    for item in mutations:
        node = item["node"]
        key = node.get("id")
        index = positions.pop(key, None) if isinstance(key, str) else None
        if index is None or node.get("type") != nodes[index].get("type"):
            return False
        nodes[index] = node
    # Python equality accepts True == 1. JSON also catches key reordering that would dirty a JS snapshot.
    try:
        expected = json.dumps(({**before, "nodes": nodes}, before_history), ensure_ascii=False, allow_nan=False)
        return expected == json.dumps((after, history), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return False


class _CanvasRevisionLine:
    """Only a cold load starts a new writer. Coalesced saves cover the whole interval (#754)."""

    def __init__(self, start=0, history=None):
        self.epoch = uuid.uuid4().hex
        self.start = start
        self.prefix = []
        self.reset = None
        if history is None:
            return
        if isinstance(history, dict) and history.get("v") == 1:
            reset = history.get("reset")
            segments = history.get("segments")
            if (reset is None or self._valid_id(reset)) and self._valid_suffix(segments, start):
                self.prefix = segments
                self.reset = reset
                return
        # Invalid or discontinuous proof must never be filled from the snapshot's revision.
        self.reset = uuid.uuid4().hex

    @staticmethod
    def _valid_id(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value)

    @classmethod
    def _valid_suffix(cls, segments, end):
        if not isinstance(segments, list) or len(segments) > 8:
            return False
        seen = set()
        for item in reversed(segments):
            if not isinstance(item, dict) or set(item) != {"epoch", "first", "last"}:
                return False
            if not cls._valid_id(item["epoch"]) or item["epoch"] in seen:
                return False
            seen.add(item["epoch"])
            if (type(item["last"]) is not int or item["last"] != end or
                    type(item["first"]) is not int or not 1 <= item["first"] <= end):
                return False
            end = item["first"] - 1
        return True

    def history(self, revision):
        segments = [dict(item) for item in self.prefix]
        if revision > self.start:
            segments.append({"epoch": self.epoch, "first": self.start + 1, "last": revision})
        return {"v": 1, "segments": segments[-8:], **({"reset": self.reset} if self.reset else {})}

    def document(self, content):
        history = self.history(int(content.get("revision") or 0))
        if history["segments"] or self.reset:
            return {**content, "_revision_history": history}
        return content


class ProjectStore(ProjectDeletionMixin, ProjectCleanupMixin, ProjectVersionsMixin, ProjectUsageMixin, ProjectUndoStackMixin, ProjectAnnotationsMixin):
    _MEDIA_ASSET_ID_FIELDS = frozenset({
        "original_asset_id", "originalAssetId",
        "input_asset_id", "inputAssetId",
        "output_asset_id", "outputAssetId",
        "model_input_asset_id", "modelInputAssetId",
        "model_result_asset_id", "modelResultAssetId",
        "selection_asset_id", "selectionAssetId",
        "mask_asset_id", "maskAssetId",
    })
    _MEDIA_ASSET_ID_LIST_FIELDS = frozenset({
        "asset_ids", "assetIds",
        "reference_asset_ids", "referenceAssetIds",
        "image_reference_asset_ids", "imageReferenceAssetIds",
        "video_reference_asset_ids", "videoReferenceAssetIds",
        "audio_reference_asset_ids", "audioReferenceAssetIds",
    })
    _OUTPUT_ID_PATTERN = re.compile(r"output-[a-f0-9]{32}")
    _DELETION_ID_PATTERN = re.compile(r"deletion-[a-f0-9]{32}")

    def __init__(self, root: Path | str | None = None, *, snapshot_delay: float = 1.2):
        self.root = _validated_projects_root(root) if root is not None else default_projects_root()
        self.snapshot_delay = max(0.0, float(snapshot_delay))
        self._lock = threading.RLock()
        self.result_download_io = threading.RLock()
        self._evicted_image_result_receipts: set[tuple[str, str]] = set()
        self._persisted_canvas_listeners: List[Callable[[str, Dict[str, Any]], None]] = []
        self._canvases: Dict[str, Dict[str, Any]] = {}
        self._recovery_marks: Dict[str, Dict[str, Any]] = {}
        self._histories: Dict[str, List[Dict[str, Any]]] = {}
        self._timers: Dict[str, threading.Timer] = {}
        self._snapshot_workers: Dict[threading.Timer, str] = {}
        self._saved_revisions: Dict[str, int] = {}
        self._revision_lines: Dict[str, _CanvasRevisionLine] = {}
        self._snapshot_failures: Dict[str, tuple[int, int]] = {}
        self._closing_snapshots = False
        self._shutdown_revisions: dict[str, int] | None = None
        self._project_operations: Dict[str, threading.RLock] = {}
        self._generation_written_assets: Dict[str, set] = {}
        self._detached_browser_image_tasks: dict[tuple[str, str, str], str] = {}
        self._agent_generation_tasks: dict[tuple[str, str], set[str]] = {}
        self._agent_generation_unregistered: set[tuple[str, str]] = set()
        self._agent_ops_journals = []
        self._fly_import_lock = threading.Lock()
        self._recover_original_media_transactions()
        self._recover_history_result_transitions()
        self._cleanup_orphan_media_imports()
        self.cleanup_expired_deleted_media()

    def _project_operation_lock(self, project_id: str) -> threading.RLock:
        with self._lock:
            return self._project_operations.setdefault(project_id, threading.RLock())

    @staticmethod
    def _project_canvas_for_persistence(canvas: Dict[str, Any]) -> Dict[str, Any]:
        """Return the project-owned canvas shape without application UI state.

        Viewport/pan/zoom and the composer defaults are local application state,
        not creative content.  Strip them at the storage seam as a second line
        of defence so an older client or a recovery transaction cannot put them
        back into ``canvas.json``. Read-side status belongs in neither the
        cached canvas nor the snapshot; a later read must recompute it.
        """
        persisted = copy.deepcopy(canvas or {})
        persisted.pop("viewport", None)
        persisted.pop("settings", None)
        persisted.pop("history", None)
        persisted.pop("_recovery", None)
        persisted.pop("history_unavailable", None)
        persisted.pop("_revision_history", None)
        persisted.pop("revision_proof", None)
        return persisted

    @staticmethod
    def _migrate_retired_jimeng_nodes(canvas: Dict[str, Any]) -> bool:
        """#236: 即梦服务商全量退役 —— 把遗留 jimengPending 节点定格为失败终态（幂等）。

        即梦服务商已移除，其 in-flight 提交无法再轮询/取回：将每个带 jimengPending
        的节点（含卡在“生成中”的僵尸态）写入 failedGenerationTasks（message 携带
        submit_id，引导重新生成/服务商侧核对），并清空 running/pending/queued/
        pendingTasks 等运行时忙态。首次迁移后即幂等：jimengPending 键已删，
        后续打开不再变更。历史记录（canvas history）不做删除，保留可追溯性。
        """
        changed = False
        now_val = _now_ms()
        for node in canvas.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            jp = node.get("jimengPending")
            if not isinstance(jp, dict):
                continue
            submit_id = str(jp.get("submitId") or "").strip()
            node.pop("jimengPending", None)
            pending_tasks = node.get("pendingTasks")
            tasks = [t for t in pending_tasks if isinstance(t, dict)] if isinstance(pending_tasks, list) else []
            failed_tasks = node.get("failedGenerationTasks")
            if not isinstance(failed_tasks, list):
                failed_tasks = []
            seen = {str(t.get("taskId")) for t in failed_tasks if isinstance(t, dict)}
            candidates = [str(t.get("taskId")) for t in tasks if str(t.get("taskId") or "")]
            if not candidates:
                candidates = [submit_id or "jimeng-retired"]
            if submit_id:
                message = f"即梦服务商已退役，任务未完成（提交号 {submit_id}）；可重新生成或到服务商侧核对"
            else:
                message = "即梦服务商已退役，任务未完成；可重新生成"
            for task_id in candidates:
                if task_id and task_id not in seen:
                    failed_tasks.append({"taskId": task_id, "error": message, "at": now_val})
                    seen.add(task_id)
            node["failedGenerationTasks"] = failed_tasks
            node["running"] = False
            node["pending"] = 0
            node["queued"] = False
            node.pop("pendingTasks", None)
            if not node.get("runFinishedAt"):
                node["runFinishedAt"] = now_val
            node["runTimerHidden"] = False
            changed = True
        return changed

    @staticmethod
    def _is_path_redirect(path: Path) -> bool:
        """Return whether an existing component can redirect filesystem access."""
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise ProjectStoreError("无法验证项目路径") from exc
        if stat.S_ISLNK(info.st_mode):
            return True
        attributes = int(getattr(info, "st_file_attributes", 0) or 0)
        reparse_flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or 0x400)
        if not attributes & reparse_flag:
            return False
        # Name-surrogate reparse points include Windows junctions and symlinks.
        # Other tags (for example cloud placeholders) do not redirect traversal
        # and remain valid project storage.
        tag = int(getattr(info, "st_reparse_tag", 0) or 0)
        return not tag or bool(tag & 0x20000000)
    @classmethod
    def _safe_project_path(cls, project_dir: Path, relative_name: Any) -> Path:
        if not isinstance(relative_name, str) or not relative_name.strip():
            raise ProjectStoreError("项目媒体路径无效")
        relative = Path(relative_name)
        if relative.is_absolute() or relative.drive or any(part == ".." for part in relative.parts):
            raise ProjectStoreError("项目媒体路径越界")
        project_dir = Path(project_dir)
        if cls._is_path_redirect(project_dir):
            raise ProjectStoreError("项目目录不能是符号链接或重解析路径")
        try:
            resolved_root = project_dir.resolve(strict=True)
        except (OSError, FileNotFoundError) as exc:
            raise ProjectStoreError("项目目录路径无效") from exc
        current = project_dir
        for part in relative.parts:
            if part in {"", "."}:
                continue
            current = current / part
            if cls._is_path_redirect(current):
                raise ProjectStoreError("项目路径不能经过符号链接或重解析点")
        try:
            candidate = (project_dir / relative).resolve(strict=False)
            root_key = _canonical_drive_key(str(resolved_root))
            candidate_key = _canonical_drive_key(str(candidate))
            if os.path.commonpath([root_key, candidate_key]) != root_key:
                raise ProjectStoreError(f"项目媒体路径越界: {candidate_key} 不在 {root_key} 内")
        except (OSError, ValueError) as exc:
            raise ProjectStoreError(f"项目媒体路径无效: {exc.__class__.__name__}: {exc}") from exc
        return candidate

    def _project_directory(self, project_id: str) -> Path:
        project_id = _clean_project_id(project_id)
        lexical = self.root / project_id
        if self._is_path_redirect(lexical):
            raise ProjectStoreError("项目目录不能是符号链接或重解析路径")
        try:
            root = self.root.resolve(strict=True)
            resolved = lexical.resolve(strict=True)
            # #195：strict=True 只保护第一次 _getfinalpathname 调用；对已存在路径
            # realpath 的第二次校验调用以不同 winerror 失败时（并发删除 / 瞬时
            # FS 错误）仍会残留 \\?\\ 前缀。比较前两侧都过 _canonical_drive_key，
            # 否则 commonpath 把 \\?\\c: 与 c: 判为不同盘抛 ValueError。
            root_key = _canonical_drive_key(str(root))
            resolved_key = _canonical_drive_key(str(resolved))
            contained = os.path.commonpath([root_key, resolved_key]) == root_key
        except FileNotFoundError as exc:
            raise ProjectNotFound("项目不存在") from exc
        except (OSError, ValueError) as exc:
            raise ProjectStoreError("项目目录路径无效") from exc
        if not contained or not resolved.is_dir():
            raise ProjectStoreError("项目目录路径越界")
        return resolved

    def _original_transaction_checkpoint(self, _checkpoint: str) -> None:
        """Crash-test seam at durable transaction boundaries.

        Production leaves this as a no-op.  Tests may replace it with a callback
        that raises ``BaseException`` to model abrupt process termination; normal
        operation errors still take the in-process rollback path.
        """

    def _original_transaction_path(self, project_id: str) -> Path:
        project_dir = self._project_directory(project_id)
        return self._safe_project_path(
            project_dir,
            f"trash/{ORIGINAL_MEDIA_TRANSACTION_NAME}",
        )

    def _recover_original_media_transactions(self) -> None:
        if not self.root.is_dir():
            return
        for project_dir in self.root.iterdir():
            if self._is_path_redirect(project_dir):
                continue
            if not project_dir.is_dir() or not (project_dir / "project.json").is_file():
                continue
            try:
                transaction_path = self._safe_project_path(
                    project_dir,
                    f"trash/{ORIGINAL_MEDIA_TRANSACTION_NAME}",
                )
            except ProjectStoreError:
                continue
            if transaction_path.is_file():
                self._recover_original_media_transaction(project_dir.name)

    def _recover_original_media_transaction(self, project_id: str) -> None:
        transaction_path = self._original_transaction_path(project_id)
        try:
            transaction = _read_json(transaction_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise ProjectStoreError("项目原图事务日志损坏，无法安全恢复") from exc
        if (
            transaction.get("format") != ORIGINAL_MEDIA_TRANSACTION_FORMAT
            or transaction.get("project_id") != project_id
            or transaction.get("phase") not in {"prepared", "applying", "committed"}
        ):
            raise ProjectStoreError("项目原图事务日志无效，无法安全恢复")
        state_name = "after" if transaction["phase"] == "committed" else "before"
        self._apply_original_media_transaction_state(
            project_id,
            transaction,
            state_name,
            checkpoints=False,
            strict_moves=False,
        )
        transaction_path.unlink(missing_ok=True)
        timer = self._timers.pop(project_id, None)
        if timer is not None:
            timer.cancel()
        self._canvases.pop(project_id, None)
        self._histories.pop(project_id, None)
        self._saved_revisions.pop(project_id, None)
        self._revision_lines.pop(project_id, None)

    def _ensure_original_media_transaction_recovered(self, project_id: str) -> None:
        # A pending journal can replay an old whole-project state; recover before
        # accepting newer edits, and discard caches of the partial transaction (#442).
        if self._original_transaction_path(project_id).exists():
            try:
                self._recover_original_media_transaction(project_id)
            except OSError as exc:
                raise ProjectStoreError("项目原图事务尚未恢复，请等待文件解除占用后重试") from exc

    def _commit_original_media_transaction(
        self,
        project_id: str,
        operation: str,
        asset_id: str,
        files: List[Dict[str, Any]],
        snapshot_filename: str,
        before: Dict[str, Any],
        after: Dict[str, Any],
    ) -> None:
        transaction_path = self._original_transaction_path(project_id)
        if transaction_path.exists():
            self._recover_original_media_transaction(project_id)
        transaction = {
            "format": ORIGINAL_MEDIA_TRANSACTION_FORMAT,
            "project_id": project_id,
            "operation": operation,
            "asset_id": asset_id,
            "phase": "prepared",
            "files": copy.deepcopy(files),
            "snapshot_filename": snapshot_filename,
            "before": copy.deepcopy(before),
            "after": copy.deepcopy(after),
        }
        # Freeze both outcomes in the journal. Crash recovery must not attribute either to the recovery process.
        for side in ("before", "after"):
            state = transaction[side]
            state["canvas"] = self._revision_lines[project_id].document(state["canvas"])
        _write_json_atomic(transaction_path, transaction, keep_backup=False)
        self._original_transaction_checkpoint("after_journal")
        transaction["phase"] = "applying"
        _write_json_atomic(transaction_path, transaction, keep_backup=False)
        try:
            self._apply_original_media_transaction_state(
                project_id,
                transaction,
                "after",
                checkpoints=True,
                strict_moves=True,
            )
            transaction["phase"] = "committed"
            _write_json_atomic(transaction_path, transaction, keep_backup=False)
            self._original_transaction_checkpoint("after_commit")
        except Exception:
            try:
                self._apply_original_media_transaction_state(
                    project_id,
                    transaction,
                    "before",
                    checkpoints=False,
                    strict_moves=False,
                )
            except Exception:
                # Keep the prepared/applying journal for deterministic recovery on
                # the next store open if the immediate rollback itself is blocked.
                raise
            else:
                transaction_path.unlink(missing_ok=True)
            raise
        transaction_path.unlink(missing_ok=True)

    def _apply_original_media_transaction_state(
        self,
        project_id: str,
        transaction: Dict[str, Any],
        state_name: str,
        *,
        checkpoints: bool,
        strict_moves: bool,
    ) -> None:
        state = transaction.get(state_name)
        if not isinstance(state, dict):
            raise ProjectStoreError("项目原图事务缺少状态快照")
        project_dir = self._project_directory(project_id)
        desired_location = str(state.get("file_location") or "")
        if desired_location not in {"live", "trash"}:
            raise ProjectStoreError("项目原图事务文件状态无效")
        snapshot_filename = str(transaction.get("snapshot_filename") or "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,240}", snapshot_filename) or not snapshot_filename.endswith(".json"):
            raise ProjectStoreError("项目原图事务撤销路径无效")
        media_index_path = self._safe_project_path(project_dir, "media/index.json")
        trash_index_path = self._safe_project_path(project_dir, "trash/index.json")
        canvas_path = self._safe_project_path(project_dir, "canvas.json")
        canvas_backup_path = self._safe_project_path(project_dir, "canvas.json.bak")
        history_path = self._safe_project_path(project_dir, "history.json")
        metadata_path = self._safe_project_path(project_dir, "project.json")
        undo_path = self._safe_project_path(
            project_dir,
            (Path("trash") / "undo" / snapshot_filename).as_posix(),
        )
        resolved_files = []
        for mapping in transaction.get("files") or []:
            if not isinstance(mapping, dict):
                raise ProjectStoreError("项目原图事务文件清单无效")
            live = self._safe_project_path(project_dir, mapping.get("live"))
            trash = self._safe_project_path(project_dir, mapping.get("trash"))
            resolved_files.append((mapping, live, trash))
        for mapping, live, trash in resolved_files:
            desired, other = (live, trash) if desired_location == "live" else (trash, live)
            if desired.exists() and other.exists():
                if strict_moves or _file_sha256(desired) != _file_sha256(other):
                    raise ProjectStoreError("项目原图事务发现冲突文件")
                other.unlink()
            elif not desired.exists() and other.exists():
                desired.parent.mkdir(parents=True, exist_ok=True)
                os.replace(other, desired)
            elif not desired.exists() and bool(mapping.get("required", True)):
                raise ProjectStoreError("项目原图事务缺少媒体文件")
        if checkpoints:
            self._original_transaction_checkpoint("after_media_move")

        media_index = state.get("media_index")
        trash_index = state.get("trash_index")
        canvas = state.get("canvas")
        history = state.get("history")
        metadata = state.get("project")
        history_only = transaction.get("operation") == "history_failure"
        if not isinstance(canvas, dict) or not isinstance(metadata, dict) or not isinstance(history, list):
            raise ProjectStoreError("项目原图事务 JSON 状态无效")
        if not history_only:
            if not isinstance(media_index, dict) or not isinstance(trash_index, dict):
                raise ProjectStoreError("项目原图事务 JSON 状态无效")
            if checkpoints:
                _write_auxiliary_document(media_index_path, "items", media_index["items"], dict)
                self._original_transaction_checkpoint("after_media_index")
            else:
                # Journal replay and rollback restore authoritative state, not another backup generation.
                _write_json_atomic(media_index_path, media_index, keep_backup=False)
            _write_json_atomic(trash_index_path, trash_index, keep_backup=False)
            if checkpoints:
                self._original_transaction_checkpoint("after_trash_index")
        persisted_canvas = self._project_canvas_for_persistence(canvas)
        if "_revision_history" in canvas:
            persisted_canvas["_revision_history"] = canvas["_revision_history"]
        _write_json_atomic(
            canvas_path,
            persisted_canvas,
            keep_backup=state_name == "after",
            backup_count=3,
        )
        if checkpoints:
            self._original_transaction_checkpoint("after_canvas")
        if checkpoints:
            _write_auxiliary_document(history_path, "records", history, list)
            self._original_transaction_checkpoint("after_history")
        else:
            _write_json_atomic(history_path, {"records": history}, keep_backup=False)
        _write_json_atomic(metadata_path, metadata, keep_backup=True, backup_count=1)
        if checkpoints:
            self._original_transaction_checkpoint("after_project")

        undo_snapshot = state.get("undo_snapshot")
        if undo_snapshot is None:
            if not history_only:
                undo_path.unlink(missing_ok=True)
        elif isinstance(undo_snapshot, dict):
            _write_json_atomic(undo_path, undo_snapshot, keep_backup=False)
        else:
            raise ProjectStoreError("项目原图事务撤销快照无效")
        # A grouped Agent inverse shares the same native transaction and rollback
        # boundary, including all of its recycle snapshots (#442).
        for filename, snapshot in state.get("undo_snapshots", {}).items():
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,240}\.json", filename):
                raise ProjectStoreError("项目原图事务撤销路径无效")
            path = self._safe_project_path(project_dir, f"trash/undo/{filename}")
            if snapshot is None:
                path.unlink(missing_ok=True)
            elif isinstance(snapshot, dict):
                _write_json_atomic(path, snapshot, keep_backup=False)
            else:
                raise ProjectStoreError("项目原图事务撤销快照无效")
        if checkpoints:
            self._original_transaction_checkpoint("after_undo_snapshot")
        # ``canvas.json`` is only one member of this project-wide transaction.
        # Once every companion file has reached the selected state, make every
        # ADR-0010/0018 backup slot represent that same committed state.
        # Leaving the pre-transaction canvas in any slot would resurrect
        # references to media that the post-transaction indexes and history
        # have deleted.
        _write_json_atomic(
            canvas_backup_path,
            persisted_canvas,
            keep_backup=False,
        )
        for rotated_name in ("canvas.json.bak-2", "canvas.json.bak-3"):
            _write_json_atomic(
                self._safe_project_path(project_dir, rotated_name),
                persisted_canvas,
                keep_backup=False,
            )

    def _cleanup_orphan_media_imports(self) -> None:
        if not self.root.exists():
            return
        for project_dir in self.root.iterdir():
            if self._is_path_redirect(project_dir) or not project_dir.is_dir():
                continue
            try:
                media_root = self._safe_project_path(project_dir, "media")
            except ProjectStoreError:
                continue
            if not media_root.is_dir():
                continue
            for temporary in media_root.glob(".incoming.*.tmp"):
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def _cover_source(self, directory: Path, *, trashed: bool):
        # A derived listing must not open/repair a project or consult a trashed project's old live cache.
        if (directory / ORIGINAL_MEDIA_TRANSACTION_NAME).exists():
            return None
        try:
            if self._is_path_redirect(directory.parent) or self._is_path_redirect(directory):
                return None

            def local_path(relative):
                # These paths are fixed by the cover reader or have one validated media basename.
                current = directory
                for part in relative.split('/'):
                    current = current / part
                    if self._is_path_redirect(current):
                        raise ProjectStoreError('项目封面路径不能经过符号链接或重解析点')
                return current

            ident = directory.name
            canvas = None if trashed else self._canvases.get(ident)
            history = None if trashed else self._histories.get(ident)
            if history is None:
                history_path = directory / 'history.json'
                if not history_path.is_file():
                    return None
                history = _read_json(local_path('history.json')).get('records')
            if not isinstance(history, list) or not history:
                return None
            if canvas is None:
                canvas = _read_json(local_path('canvas.json'))
            if canvas.get('id') != ident or canvas.get('project_id') != ident:
                return None
            items = _read_json(local_path('media/index.json')).get('items')
            if not isinstance(items, dict):
                return None
            def source(asset):
                try:
                    return cover_live_image_path(lambda _base, name: local_path(name), directory, asset, items)
                except ProjectStoreError:
                    return None  # #508: a nonlocal/invalid media path is not a surviving original.
            return first_live_project_image(canvas, history, source)
        except (ProjectStoreError, OSError, ValueError, TypeError, AttributeError):
            return None  # #508: unreadable cover metadata must not hide the project card.

    def _cover_thumbnail_url(self, directory: Path, *, trashed: bool) -> str:
        with self._lock:
            selected = self._cover_source(directory, trashed=trashed)
        if not selected:
            return ''
        prefix = '/api/project-library/trash' if trashed else '/api/project-library'
        return f'{prefix}/{urllib.parse.quote(directory.name, safe="")}/cover/{urllib.parse.quote(selected[0], safe="")}'

    def read_project_cover(self, project_id: str, asset_id: str, *, trashed: bool) -> bytes:
        project_id = _clean_project_id(project_id)
        root = self.project_trash_root if trashed else self.root
        directory = root / project_id
        with self._project_operation_lock(project_id):
            with self._lock:
                selected = self._cover_source(directory, trashed=trashed)
                if not selected or selected[0] != asset_id:
                    raise ProjectNotFound('项目封面不存在')
            try:
                source = self._safe_project_path(directory, f'media/{selected[1].name}')
                thumbnail = warm_project_cover(self._safe_project_path, source, asset_id)
                with self._lock:
                    if self._cover_source(directory, trashed=trashed) != selected:
                        raise ProjectNotFound('项目封面已更改')
                    return thumbnail.read_bytes()
            except COVER_ERRORS as exc:
                raise ProjectNotFound('项目封面不可用') from exc

    def prewarm_project_cover(self, project_id: str, asset_id: str) -> None:
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id):
            try:
                with self._lock:
                    directory = self._project_directory(project_id)
                    items = self._load_media_index(project_id)['items']
                    source = cover_live_image_path(self._safe_project_path, directory, asset_id, items)
                if source:
                    warm_project_cover(self._safe_project_path, source, asset_id)
            except (ProjectStoreError, *COVER_ERRORS) as exc:
                _diag_emit('project_cover_prewarm_failed', level='warning', project_id=project_id,
                           error_type=type(exc).__name__)

    def list_projects(self, *, include_cover: bool = False) -> List[Dict[str, Any]]:
        if not self.root.exists():
            return []
        projects: List[Dict[str, Any]] = []
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            try:
                metadata = _read_json(directory / "project.json")
                if metadata.get("id") != directory.name:
                    continue
                project = self._project_record(metadata)
                if include_cover:
                    project['cover_thumbnail_url'] = self._cover_thumbnail_url(directory, trashed=False)
                projects.append(project)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
        return sorted(projects, key=lambda item: (int(item.get("updated_at") or 0) * -1, item["id"]))

    def create_project(self, name: str) -> Dict[str, Any]:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            project_id = uuid.uuid4().hex
            timestamp = _now_ms()
            metadata = {
                "format": "firefly-project-v1",
                "id": project_id,
                "name": (str(name or "").strip() or "新项目")[:60],
                "canvas_id": project_id,
                "created_at": timestamp,
                "updated_at": timestamp,
            }
            canvas = {
                "format": "firefly-canvas-v1",
                "id": project_id,
                "project_id": project_id,
                "project": project_id,
                "title": metadata["name"],
                "icon": "sparkles",
                "kind": "core",
                "created_at": timestamp,
                "updated_at": timestamp,
                "revision": 0,
                "nodes": [],
                "connections": [],
            }
            directory = self.root / project_id
            created_directory = False
            try:
                directory.mkdir(parents=False, exist_ok=False)
                created_directory = True
                for child in ("media", "previews", "trash"):
                    (directory / child).mkdir()
                _write_json_atomic(directory / "media" / "index.json", {"items": {}}, keep_backup=False)
                _write_json_atomic(directory / "trash" / "index.json", {"items": []}, keep_backup=False)
                _write_json_atomic(directory / "project.json", metadata, keep_backup=False)
                _write_json_atomic(directory / "canvas.json", canvas, keep_backup=False)
                _write_json_atomic(directory / "history.json", {"records": []}, keep_backup=False)
            except Exception:
                if created_directory:
                    shutil.rmtree(directory, ignore_errors=True)
                raise
            self._canvases[project_id] = canvas
            self._histories[project_id] = []
            self._saved_revisions[project_id] = 0
            self._revision_lines[project_id] = _CanvasRevisionLine()
            # #257: the empty canvas is the initial version, before any edit.
            self._capture_version_snapshot_if_enabled(project_id, self._project_canvas_for_persistence(canvas))
            return self._project_record(metadata)

    def duplicate_project(self, project_id: str) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id):
            with self._lock:
                self.flush(project_id)
                source = self.open_project(project_id)
                source_name = str(source["project"].get("name") or "未命名项目")
                canvas = self._project_canvas_for_persistence(source["canvas"])
                canvas.pop("_excel_import_receipts", None)
                history = copy.deepcopy(self._history_for_update(project_id))
                media_snapshot = []
                for asset_id in self._load_media_index(project_id)["items"]:
                    record = self.media_record(project_id, asset_id)
                    media_snapshot.append((asset_id, copy.deepcopy(record), Path(record["path"])))

            duplicate = self.create_project(f"{source_name[:57]} 副本")
            duplicate_id = duplicate["id"]
            duplicate_dir = self.root / duplicate_id
            try:
                timestamp = duplicate["created_at"]
                canvas.update({
                    "id": duplicate_id,
                    "project_id": duplicate_id,
                    "project": duplicate_id,
                    "title": duplicate["name"],
                    "created_at": timestamp,
                    "updated_at": timestamp,
                    "revision": 0,
                })
                runtime_keys = {
                    "pending", "running", "queued", "pendingTasks",
                    "runStartedAt", "runFinishedAt", "runElapsedMs", "runTimerHidden",
                    "_runMetaTargetId", "conversationSending", "agentPlanning", "agentExecuting",
                }
                for node in canvas.get("nodes") or []:
                    if isinstance(node, dict):
                        for key in runtime_keys:
                            node.pop(key, None)
                self._strip_portable_generation_history(history)
                media_index = {"items": {}}
                for asset_id, record, source_path in media_snapshot:
                    record.pop("path", None)
                    target_path = self._safe_project_path(
                        duplicate_dir,
                        (Path("media") / str(record.get("filename") or "")).as_posix(),
                    )
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source_path, target_path)
                    media_index["items"][asset_id] = copy.deepcopy(record)
                _write_json_atomic(duplicate_dir / "media" / "index.json", media_index, keep_backup=False)
                self._canvases[duplicate_id] = canvas
                self._histories[duplicate_id] = history
                self.flush(duplicate_id)
                _write_json_atomic(
                    duplicate_dir / "canvas.json.bak",
                    self._project_canvas_for_persistence(canvas),
                    keep_backup=False,
                )
                return self._project_record(_read_json(duplicate_dir / "project.json"))
            except Exception:
                self._canvases.pop(duplicate_id, None)
                self._histories.pop(duplicate_id, None)
                self._saved_revisions.pop(duplicate_id, None)
                self._revision_lines.pop(duplicate_id, None)
                shutil.rmtree(duplicate_dir, ignore_errors=True)
                raise

    @staticmethod
    def _strip_paid_image_runtime(canvas: Dict[str, Any], terminal_ids: Optional[set[str]] = None) -> None:
        # A portable snapshot does not confer ownership of a paid request.
        # Local rollback separately reconciles image receipts against live history.
        # Local-edit ownership instead resides in its independent ledger, never in a snapshot.
        for node in canvas.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            ProjectStore._drop_local_edit_markers(node)
            tasks = node.get("pendingTasks")
            if not isinstance(tasks, list):
                continue
            kept = [task for task in tasks if not (
                isinstance(task, dict) and (
                    terminal_ids is None and task.get("kind") == "video"
                    and isinstance(task.get("requestPayload"), dict) and task["requestPayload"].get("agent_video_owner")
                    or isinstance(task.get("provider_task"), dict)
                    and (task["provider_task"].get("kind") == "image-poll-v1"
                         and (terminal_ids is None or str(task.get("taskId") or "") in terminal_ids)
                         or task["provider_task"].get("kind") == "video-poll-v1" and terminal_ids is None)
                )
            )]
            if len(kept) == len(tasks):
                continue
            if kept:
                node["pendingTasks"] = kept
                node["pending"] = sum(max(1, task.get("count", 1)) if isinstance(task, dict)
                                      and type(task.get("count", 1)) is int else 1 for task in kept)
            else:
                for key in ("pendingTasks", "pending", "running", "queued", "_generationBatchApplied", "runStartedAt"):
                    node.pop(key, None)

    @staticmethod
    def _strip_portable_generation_history(records: list) -> None:
        for record in records:
            if not isinstance(record, dict):
                continue
            if record.get("type") == "online-image":
                record.pop("image_poll", None)
            # The observation key belongs to its original project, not a portable snapshot.
            soon_h3_usage.replace_history_usage(record, {})
            if record.get("type") == "online-video":
                record.pop("agent_video_owner", None)
                if record.pop("video_poll", None):
                    record.pop("bound_video_poll", None)
                    record.pop("can_recover", None)

    def export_fly_to(self, project_id: str, target: Path | str) -> Dict[str, Any]:
        def encode_metadata(path: str, payload: Dict[str, Any]) -> bytes:
            content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            if len(content) > FLY_MAX_METADATA_BYTES:
                limit_mib = FLY_MAX_METADATA_BYTES / (1024 * 1024)
                raise ProjectStoreError(f"Fly 项目元数据超过安全限制: {path}（单个 JSON 上限 {limit_mib:g} MiB）")
            return content

        project_id = _clean_project_id(project_id)
        destination = Path(target).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.parent / f".{destination.name}.{uuid.uuid4().hex}.tmp"
        operation_lock = self._project_operation_lock(project_id)
        with operation_lock:
            with self._lock:
                indexed = self._load_media_index(project_id, repair=False)["items"]
                self._history_for_update(project_id, repair=False)
                saved = self.flush(project_id)
                if saved.get("history_unavailable"):
                    raise ProjectDocumentUnavailable("history.json 暂不可用，请稍后重试")
                directory = self.root / project_id
                project_payload = _read_json(directory / "project.json")
                canvas_payload = _read_project_document(directory / "canvas.json")
                canvas_payload.pop("_excel_import_receipts", None)
                canvas_payload.pop("_revision_history", None)
                history_payload = {"records": self._load_history(project_id, repair=False)}
                self._strip_paid_image_runtime(canvas_payload)
                self._strip_portable_generation_history(history_payload["records"])
                referenced = self._collect_asset_ids(canvas_payload.get("nodes") or []) | self._collect_asset_ids(history_payload["records"])
                missing = sorted(referenced - indexed.keys())
                if missing:
                    raise ProjectStoreError("项目媒体索引缺少: " + ", ".join(missing))
                media_index = {"items": {}}
                media_files: List[tuple[str, Path]] = []
                media_root = (directory / "media").resolve()
                packaged_paths: set[str] = set()
                for asset_id in indexed:
                    record = self.media_record(project_id, asset_id)
                    source_path = Path(record.pop("path"))
                    relative_name = source_path.relative_to(media_root).as_posix()
                    archive_path = f"media/{relative_name}"
                    if Path(relative_name).stem != asset_id or archive_path.casefold() in packaged_paths:
                        raise ProjectStoreError("项目媒体索引无法安全导出")
                    packaged_paths.add(archive_path.casefold())
                    record["filename"] = relative_name
                    record.pop("source", None)
                    record.pop("sources", None)
                    media_index["items"][asset_id] = record
                    media_files.append((archive_path, source_path))

                # US-27: Agent sessions must travel with their project.
                agent_files: List[tuple[str, Path]] = []
                agent_root = directory / "agent_nodes"
                if agent_root.is_dir():
                    for agent_dir in agent_root.iterdir():
                        if not agent_dir.is_dir():
                            continue
                        sessions_dir = agent_dir / "sessions"
                        if not sessions_dir.is_dir():
                            continue
                        for session_file in sessions_dir.rglob("*"):
                            if session_file.is_file():
                                relative = session_file.relative_to(agent_root).as_posix()
                                agent_files.append((f"agent_nodes/{relative}", session_file))

                json_files = {
                    "project.json": encode_metadata("project.json", project_payload),
                    "canvas.json": encode_metadata("canvas.json", canvas_payload),
                    "history.json": encode_metadata("history.json", history_payload),
                    "media/index.json": encode_metadata("media/index.json", media_index),
                }
            declared = [
                {"path": path, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
                for path, content in json_files.items()
            ]
            declared.extend(
                {"path": path, "size": source.stat().st_size, "sha256": _file_sha256(source)}
                for path, source in media_files
            )
            declared.extend(
                {"path": path, "size": source.stat().st_size, "sha256": _file_sha256(source)}
                for path, source in agent_files
            )
            manifest = {
                "format": "firefly-package-v1",
                "version": 1,
                "project_id": project_id,
                "files": sorted(declared, key=lambda item: item["path"]),
            }
            manifest_content = encode_metadata("manifest.json", manifest)
            try:
                with zipfile.ZipFile(temporary, "w", allowZip64=True) as archive:
                    for path, content in json_files.items():
                        archive.writestr(path, content, compress_type=zipfile.ZIP_DEFLATED)
                    for path, source in media_files:
                        archive.write(source, path, compress_type=zipfile.ZIP_STORED)
                    for path, source in agent_files:
                        archive.write(source, path, compress_type=zipfile.ZIP_DEFLATED)
                    archive.writestr("manifest.json", manifest_content, compress_type=zipfile.ZIP_DEFLATED)
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        return {
            "project_id": project_id,
            "project_name": str(project_payload.get("name") or "firefly-project"),
            "path": str(destination),
            "file_count": len(declared),
            "size": destination.stat().st_size,
        }

    @property
    def project_trash_root(self) -> Path:
        return self.root / ".project-trash"

    def _lifecycle_directory(self, parent: Path, project_id: str) -> Path:
        path = parent / _clean_project_id(project_id)
        for component in (self.root, parent, path):
            if self._is_path_redirect(component) or (component.exists() and not component.is_dir()):
                raise ProjectStoreError("项目目录不是普通目录，未移动或删除")
        return path

    def project_metadata_missing(self, project_id: str, *, trashed: bool = False) -> bool:
        with self._lock:
            parent = self.project_trash_root if trashed else self.root
            directory = self._lifecycle_directory(parent, project_id)
            primary = directory / "project.json"
            if self._is_path_redirect(primary) or (primary.exists() and not primary.is_file()):
                raise ProjectStoreError("项目元数据不是普通文件，未移动或删除")
            return directory.is_dir() and not primary.exists()

    def reap_leftover_agent_events(self, project_id: str) -> bool:
        with self._lock:
            if not self.project_metadata_missing(project_id):
                return False
            directory = self.root / project_id
            children = list(directory.iterdir())
            events = directory / "agent-events"
            if children and (children != [events] or self._is_path_redirect(events) or not events.is_dir()):
                return False
            logs = list(events.iterdir()) if children else []
            # #387 only authorizes removing host event residue, not arbitrary files in its directory.
            for log in logs:
                if (not re.fullmatch(r"[a-zA-Z0-9_-]+\.jsonl", log.name)
                        or self._is_path_redirect(log) or not log.is_file()):
                    return False
                try:
                    with log.open(encoding="utf-8") as stream:
                        for line in stream:
                            record = json.loads(line)
                            if not isinstance(record, dict) or type(record.get("seq")) is not int:
                                return False
                            if set(record) != {"seq"} and (
                                record.get("project_id") != project_id or record.get("node_id") != log.stem
                                or not isinstance(record.get("event"), dict)
                            ):
                                return False
                except (OSError, ValueError):
                    return False
            for log in logs:
                log.unlink()
            if children:
                events.rmdir()
            directory.rmdir()
            return True

    def _trashed_project_record(self, directory: Path, *, include_cover: bool = False) -> tuple[Dict[str, Any], Path]:
        project_id = directory.name
        primary = self._safe_project_path(directory, "project.json")
        if primary.exists():
            metadata = _read_json(primary)
            if metadata.get("id") != project_id or metadata.get("canvas_id") != project_id:
                raise ProjectStoreError("项目回收站元数据与项目标识不一致")
            item = self._project_record(metadata)
            marker = self._safe_project_path(directory, "trash.json")
        else:
            # A damaged project is moved as-is; only the trash view gets a display record.
            item = {"id": project_id, "canvas_id": project_id, "name": project_id, "metadata_missing": True}
            marker = self._safe_project_path(directory, ".firefly-damaged-trash.json")
        trash = _read_json(marker)
        if trash.get("project_id") != project_id:
            raise ProjectStoreError("项目回收站元数据与项目标识不一致")
        item["deleted_at"] = int(trash.get("deleted_at") or 0)
        if include_cover:
            item['cover_thumbnail_url'] = (None if item.get("metadata_missing")
                                           else self._cover_thumbnail_url(directory, trashed=True))
        return item, marker

    def list_trashed_projects(self, *, include_cover: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            if (self._is_path_redirect(self.root) or self._is_path_redirect(self.project_trash_root)
                    or not self.project_trash_root.is_dir()):
                return []
            items = []
            for directory in self.project_trash_root.iterdir():
                try:
                    self._lifecycle_directory(self.project_trash_root, directory.name)
                    item, _ = self._trashed_project_record(directory, include_cover=include_cover)
                    items.append(item)
                except (ProjectStoreError, KeyError, OSError, TypeError, ValueError):
                    continue
            return sorted(items, key=lambda item: (-int(item.get("deleted_at") or 0), item["id"]))

    def trash_project(self, project_id: str) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id):
            with self._lock:
                directory = self._lifecycle_directory(self.root, project_id)
                target = self._lifecycle_directory(self.project_trash_root, project_id)
                if not directory.is_dir():
                    raise ProjectNotFound("项目不存在")
                if target.exists():
                    # A matching trash receipt is required before treating a live tree as #387 residue.
                    self._trashed_project_record(target)
                    if self.reap_leftover_agent_events(project_id):
                        raise ProjectNotFound("项目不存在")
                    raise ProjectStoreError("项目回收站中已存在同名项目")
                damaged = self.project_metadata_missing(project_id)
                marker = ".firefly-damaged-trash.json" if damaged else "trash.json"
                trash_metadata = self._safe_project_path(directory, marker)
                if trash_metadata.exists():
                    raise ProjectStoreError("项目中已有同名回收元数据，原目录未移动")
                if not damaged:
                    self.flush(project_id)
                self.project_trash_root.mkdir(parents=True, exist_ok=True)
                deleted_at = _now_ms()
                _write_json_atomic(
                    trash_metadata,
                    {"project_id": project_id, "deleted_at": deleted_at},
                    keep_backup=False,
                )
                try:
                    os.replace(directory, target)
                except Exception:
                    trash_metadata.unlink(missing_ok=True)
                    raise
                timer = self._timers.pop(project_id, None)
                if timer is not None and timer is not threading.current_thread():
                    timer.cancel()
                self._canvases.pop(project_id, None)
                self._histories.pop(project_id, None)
                self._saved_revisions.pop(project_id, None)
                self._revision_lines.pop(project_id, None)
                self._detached_browser_image_tasks = {
                    key: reason for key, reason in self._detached_browser_image_tasks.items() if key[0] != project_id
                }
                result = {"id": project_id, "deleted_at": deleted_at, "path": str(target)}
                if damaged:
                    result["metadata_missing"] = True
                return result

    def restore_project(self, project_id: str) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id):
            with self._lock:
                source = self._lifecycle_directory(self.project_trash_root, project_id)
                target = self._lifecycle_directory(self.root, project_id)
                if not source.is_dir():
                    raise ProjectStoreError("项目回收站中不存在该项目")
                try:
                    item, marker = self._trashed_project_record(source)
                except FileNotFoundError as exc:
                    raise ProjectStoreError("项目回收站中不存在该项目") from exc
                if target.exists() and not self.reap_leftover_agent_events(project_id):
                    raise ProjectStoreError("项目库中已存在同名目录，保留原内容，无法恢复")
                if not item.get("metadata_missing"):
                    canvas_path = self._safe_project_path(source, "canvas.json")
                    try:
                        canvas = _read_json(canvas_path)
                    except (FileNotFoundError, ValueError):
                        canvas = None  # Opening can recover the original canvas without stale ownership.
                    if canvas is not None and self._drop_canvas_local_edit_markers(canvas):
                        document = self._project_canvas_for_persistence(canvas)
                        if "_revision_history" in canvas:
                            document["_revision_history"] = canvas["_revision_history"]
                        _write_json_atomic(canvas_path, document, keep_backup=False)
                os.replace(source, target)
                try:
                    (target / marker.name).unlink()
                except Exception:
                    os.replace(target, source)
                    raise
                item.pop("deleted_at", None)
                return item

    def _remove_confirmed_trash_tree(self, target: Path) -> None:
        def validate_directory(directory: Path) -> None:
            self._lifecycle_directory(self.project_trash_root, target.name)
            self._safe_project_path(self.project_trash_root, directory.relative_to(self.project_trash_root).as_posix())

        def remove_directory(directory: Path) -> None:
            validate_directory(directory)
            for entry in directory.iterdir():
                validate_directory(directory)
                if self._is_path_redirect(entry):
                    # Windows removes directory junctions with rmdir; neither call traverses the target.
                    info = entry.lstat()
                    if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                        entry.rmdir()
                    else:
                        entry.unlink()
                elif stat.S_ISDIR(entry.lstat().st_mode):
                    remove_directory(entry)
                else:
                    entry.unlink()
            validate_directory(directory)
            directory.rmdir()

        remove_directory(target)

    def purge_trashed_project(self, project_id: str) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id):
            with self._lock:
                target = self._lifecycle_directory(self.project_trash_root, project_id)
                if not target.is_dir():
                    raise ProjectStoreError("项目回收站中不存在该项目")
                try:
                    self._trashed_project_record(target)
                except (FileNotFoundError, TypeError, ValueError) as exc:
                    raise ProjectStoreError("无法确认回收站条目，未删除项目") from exc
                self._remove_confirmed_trash_tree(target)
                try:
                    self.project_trash_root.rmdir()
                except OSError:
                    pass
                return {"id": project_id, "permanently_deleted": True}

    def import_fly(self, package: bytes | Path | str | BinaryIO) -> Dict[str, Any]:
        with self._fly_import_lock:
            try:
                return self._import_fly(package)
            except ProjectStoreError:
                raise
            except (
                EOFError,
                NotImplementedError,
                OSError,
                RuntimeError,
                ValueError,
                zipfile.BadZipFile,
                zipfile.LargeZipFile,
                zlib.error,
            ) as exc:
                raise ProjectStoreError("Fly 项目包损坏或无法读取") from exc

    def _import_fly(self, package: bytes | Path | str | BinaryIO) -> Dict[str, Any]:
        if isinstance(package, (str, Path)):
            source: Any = Path(package)
            if not source.is_file():
                raise ProjectStoreError("Fly 项目包为空")
        elif hasattr(package, "read") and hasattr(package, "seek"):
            source = package
            source.seek(0)
        else:
            if not package:
                raise ProjectStoreError("Fly 项目包为空")
            source = io.BytesIO(package)
        try:
            archive = zipfile.ZipFile(source)
        except zipfile.BadZipFile as exc:
            raise ProjectStoreError("不是有效的 Fly 项目包") from exc
        with archive:
            members = archive.infolist()
            if len(members) > 10000 or sum(item.file_size for item in members) > 20 * 1024 * 1024 * 1024:
                raise ProjectStoreError("Fly 项目包超过安全限制")
            safe_members: Dict[str, zipfile.ZipInfo] = {}
            windows_targets: Dict[str, str] = {}
            for member in members:
                if member.filename.startswith(("/", "\\")):
                    raise ProjectStoreError("Fly 项目包含不安全路径")
                raw_name = member.filename.replace("\\", "/")
                name = raw_name.rstrip("/")
                parts = [part for part in name.split("/") if part]
                if not parts or any(part in {".", ".."} for part in parts) or any(":" in part or "\x00" in part for part in parts) or name != "/".join(parts):
                    raise ProjectStoreError("Fly 项目包含不安全路径")
                if (member.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ProjectStoreError("Fly 项目不能包含符号链接")
                windows_parts = []
                for part in parts:
                    normalized_part = part.rstrip(" .")
                    reserved_stem = normalized_part.split(".", 1)[0].upper()
                    if normalized_part != part or not normalized_part or reserved_stem in {
                        "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5",
                        "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5",
                        "LPT6", "LPT7", "LPT8", "LPT9",
                    }:
                        raise ProjectStoreError("Fly 项目包含 Windows 不安全路径")
                    windows_parts.append(normalized_part.casefold())
                windows_key = "/".join(windows_parts)
                previous_name = windows_targets.get(windows_key)
                if previous_name is not None and previous_name != name:
                    raise ProjectStoreError("Fly 项目包含 Windows 路径冲突")
                windows_targets[windows_key] = name
                safe_name = name + ("/" if member.is_dir() else "")
                if safe_name in safe_members:
                    raise ProjectStoreError("Fly 项目包含重复路径")
                safe_members[safe_name] = member
            windows_file_keys = {
                "/".join(part.rstrip(" .").casefold() for part in name.rstrip("/").split("/"))
                for name, member in safe_members.items() if not member.is_dir()
            }
            windows_all_keys = {
                "/".join(part.rstrip(" .").casefold() for part in name.rstrip("/").split("/"))
                for name in safe_members
            }
            if any(
                other != file_key and other.startswith(file_key + "/")
                for file_key in windows_file_keys for other in windows_all_keys
            ):
                raise ProjectStoreError("Fly 项目包含文件与目录路径冲突")
            if any(required not in safe_members for required in ("manifest.json", "project.json", "canvas.json")):
                raise ProjectStoreError("Fly 项目缺少 manifest.json、project.json 或 canvas.json")
            if any(
                safe_members[name].file_size > FLY_MAX_METADATA_BYTES
                for name in ("manifest.json", "project.json", "canvas.json")
            ):
                raise ProjectStoreError("Fly 项目元数据超过安全限制")
            try:
                manifest = json.loads(archive.read(safe_members["manifest.json"]).decode("utf-8"))
                source_project = json.loads(archive.read(safe_members["project.json"]).decode("utf-8"))
                source_canvas = json.loads(archive.read(safe_members["canvas.json"]).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProjectStoreError("Fly 项目元数据不可读取") from exc
            if not isinstance(manifest, dict) or manifest.get("format") != "firefly-package-v1":
                raise ProjectStoreError("Fly 项目包格式版本不受支持")
            try:
                package_version = int(manifest.get("version"))
            except (TypeError, ValueError) as exc:
                raise ProjectStoreError("Fly 项目包格式版本不受支持") from exc
            if package_version != 1:
                raise ProjectStoreError("Fly 项目包格式版本不受支持")
            if not isinstance(source_project, dict) or source_project.get("format") != "firefly-project-v1":
                raise ProjectStoreError("Fly 项目元数据格式版本不受支持")
            if not isinstance(source_canvas, dict) or source_canvas.get("format") != "firefly-canvas-v1":
                raise ProjectStoreError("Fly 画布格式版本不受支持")
            declared_files = manifest.get("files")
            if not isinstance(declared_files, list):
                raise ProjectStoreError("Fly 项目清单无效")
            declared: Dict[str, Dict[str, Any]] = {}
            for item in declared_files:
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    raise ProjectStoreError("Fly 项目清单条目无效")
                path = item["path"]
                if path in declared:
                    raise ProjectStoreError("Fly 项目清单包含重复路径")
                declared[path] = item
            actual_files = {name for name, member in safe_members.items() if not member.is_dir() and name != "manifest.json"}
            if set(declared) != actual_files:
                raise ProjectStoreError("Fly 项目清单与实际文件不一致")
            fixed_files = {"project.json", "canvas.json", "history.json", "media/index.json"}
            if any(path not in fixed_files and not path.startswith("media/") and not path.startswith("agent_nodes/") for path in actual_files):
                raise ProjectStoreError("Fly 项目包含格式未声明的文件")
            media_members = [
                (name, safe_members[name]) for name in actual_files
                if name.startswith("media/") and name != "media/index.json"
            ]
            if any(
                member.flag_bits & 0x1
                or member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                or (member.compress_type == zipfile.ZIP_STORED and member.compress_size != member.file_size)
                or member.file_size > 1024 * 1024 * 1024
                for _name, member in media_members
            ):
                raise ProjectStoreError("Fly 项目媒体压缩格式或文件大小不受支持")
            if any(
                member.compress_type == zipfile.ZIP_DEFLATED
                and member.file_size > max(1024 * 1024, member.compress_size * 20)
                for _name, member in media_members
            ):
                raise ProjectStoreError("Fly 项目媒体压缩比超过安全限制")
            media_bytes = sum(member.file_size for _name, member in media_members)
            try:
                space_probe = self.root
                while not space_probe.exists() and space_probe.parent != space_probe:
                    space_probe = space_probe.parent
                free_bytes = shutil.disk_usage(space_probe).free
            except OSError as exc:
                raise ProjectStoreError("无法检查项目库可用空间") from exc
            reserve = max(256 * 1024 * 1024, media_bytes // 20)
            if media_bytes + reserve > free_bytes:
                raise ProjectStoreError("项目库可用空间不足，无法导入 Fly 项目")
            for path, item in declared.items():
                try:
                    declared_size = int(item.get("size", -1))
                except (TypeError, ValueError) as exc:
                    raise ProjectStoreError(f"Fly 文件大小清单无效: {path}") from exc
                declared_hash = str(item.get("sha256") or "").lower()
                member = safe_members[path]
                if declared_size != member.file_size:
                    raise ProjectStoreError(f"Fly 文件大小校验失败: {path}")
                digest = hashlib.sha256()
                with archive.open(member) as source_handle:
                    for chunk in iter(lambda: source_handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                if not re.fullmatch(r"[0-9a-f]{64}", declared_hash) or declared_hash != digest.hexdigest():
                    raise ProjectStoreError(f"Fly 文件校验失败: {path}")
            if not isinstance(source_project, dict) or not isinstance(source_canvas, dict):
                raise ProjectStoreError("Fly 项目元数据格式无效")
            source_nodes = source_canvas.get("nodes") or []
            source_connections = source_canvas.get("connections") or []
            if not isinstance(source_nodes, list) or not isinstance(source_connections, list):
                raise ProjectStoreError("Fly 画布节点或连线格式无效")
            self._strip_paid_image_runtime(source_canvas)
            for node in source_nodes:
                if not isinstance(node, dict):
                    raise ProjectStoreError("Fly 画布包含无效节点")
                if self._contains_external_media_reference(node):
                    raise ProjectStoreError("Fly 画布包含外部媒体引用")
            for edge in source_connections:
                if not isinstance(edge, dict) or not self._entity_id(edge):
                    raise ProjectStoreError("Fly 画布包含无效连线")
            source_history: List[Dict[str, Any]] = []
            if "history.json" in safe_members:
                if safe_members["history.json"].file_size > FLY_MAX_METADATA_BYTES:
                    raise ProjectStoreError("Fly 生成历史超过安全限制")
                try:
                    history_payload = json.loads(archive.read(safe_members["history.json"]).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ProjectStoreError("Fly 生成历史不可读取") from exc
                if not isinstance(history_payload, dict) or not isinstance(history_payload.get("records"), list):
                    raise ProjectStoreError("Fly 生成历史格式无效")
                source_history = copy.deepcopy(history_payload["records"][-5000:])
            self._strip_portable_generation_history(source_history)
            if self._contains_external_media_reference(source_history):
                raise ProjectStoreError("Fly 生成历史包含外部媒体引用")
            packaged_media_index: Dict[str, Dict[str, Any]] = {}
            if "media/index.json" in safe_members:
                index_member = safe_members["media/index.json"]
                if index_member.file_size > FLY_MAX_METADATA_BYTES:
                    raise ProjectStoreError("Fly 项目媒体索引超过安全限制")
                try:
                    index_payload = json.loads(archive.read(index_member).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ProjectStoreError("Fly 项目媒体索引不可读取") from exc
                index_items = index_payload.get("items") if isinstance(index_payload, dict) else None
                if not isinstance(index_items, dict):
                    raise ProjectStoreError("Fly 项目媒体索引格式无效")
                for asset_id, record in index_items.items():
                    if (
                        not isinstance(asset_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", asset_id)
                        or not isinstance(record, dict)
                        or str(record.get("asset_id") or asset_id) != asset_id
                    ):
                        raise ProjectStoreError("Fly 项目媒体索引条目无效")
                    packaged_media_index[asset_id] = record
            referenced_assets = self._collect_asset_ids(source_nodes) | self._collect_asset_ids(source_history)
            packaged_assets: set[str] = set()
            for name, _member in media_members:
                asset_id = Path(name).stem
                if asset_id in packaged_assets:
                    raise ProjectStoreError(f"Fly 项目媒体 ID 冲突: {asset_id}")
                packaged_assets.add(asset_id)
                indexed = packaged_media_index.get(asset_id)
                if indexed is not None:
                    indexed_filename = str(indexed.get("filename") or "").replace("\\", "/")
                    if indexed_filename != name.removeprefix("media/"):
                        raise ProjectStoreError(f"Fly 项目媒体索引路径不一致: {asset_id}")
            if set(packaged_media_index) - packaged_assets:
                raise ProjectStoreError("Fly 项目媒体索引包含不存在的原件")
            missing_assets = referenced_assets - packaged_assets
            if missing_assets:
                raise ProjectStoreError(f"Fly 项目缺少媒体原件: {sorted(missing_assets)[0]}")

            project = self.create_project(str(source_project.get("name") or source_canvas.get("title") or "导入项目"))
            project_id = project["id"]
            directory = self.root / project_id
            try:
                canvas = {
                    "format": "firefly-canvas-v1",
                    "id": project_id,
                    "project_id": project_id,
                    "project": project_id,
                    "title": str(source_canvas.get("title") or project["name"])[:80],
                    "icon": str(source_canvas.get("icon") or "sparkles")[:32],
                    "kind": "core",
                    "created_at": project["created_at"],
                    "updated_at": _now_ms(),
                    "revision": 0,
                    "nodes": copy.deepcopy(source_nodes),
                    "connections": copy.deepcopy(source_connections),
                }
                preserve_withdrawals(canvas, source_canvas)
                history = copy.deepcopy(source_history)
                for name, member in safe_members.items():
                    if member.is_dir() or not name.startswith("media/") or name == "media/index.json":
                        continue
                    relative = Path(*name.split("/")[1:])
                    media_root = (directory / "media").resolve()
                    target = (media_root / relative).resolve()
                    if not path_is_within(media_root, target):
                        raise ProjectStoreError("Fly 项目包含不安全媒体路径")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, target.open("wb") as destination:
                        shutil.copyfileobj(source, destination)
                media_index = {"items": {}}
                for name, member in safe_members.items():
                    if member.is_dir() or not name.startswith("media/") or name == "media/index.json":
                        continue
                    asset_id = Path(name).stem
                    relative_name = str(Path(*name.split("/")[1:]))
                    exported_record = packaged_media_index.get(asset_id) or {}
                    original_name = Path(str(exported_record.get("name") or Path(name).name)).name
                    mime_type = sniff_media_path(directory / "media" / relative_name)
                    try:
                        created_at = max(0, int(exported_record.get("created_at") or 0))
                    except (TypeError, ValueError):
                        created_at = 0
                    media_index["items"][asset_id] = {
                        "asset_id": asset_id,
                        "filename": relative_name,
                        "name": original_name,
                        "mime_type": mime_type,
                        "size": member.file_size,
                        "sha256": str(declared[name]["sha256"]).lower(),
                        "kind": media_kind(mime_type),
                        "created_at": created_at,
                    }
                _write_json_atomic(directory / "media" / "index.json", media_index, keep_backup=False)
                # US-27: Agent conversations must survive project exchange.
                for name, member in safe_members.items():
                    if member.is_dir() or not name.startswith("agent_nodes/"):
                        continue
                    relative = Path(*name.split("/")[1:])
                    agent_root = (directory / "agent_nodes").resolve()
                    target = (agent_root / relative).resolve()
                    if not path_is_within(agent_root, target):
                        raise ProjectStoreError("Fly 项目包含不安全 Agent 会话路径")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, target.open("wb") as destination:
                        shutil.copyfileobj(source, destination)
                self._canvases[project_id] = canvas
                self._histories[project_id] = history
                self.flush(project_id)
                return self._project_record(_read_json(directory / "project.json"))
            except Exception:
                self._canvases.pop(project_id, None)
                self._histories.pop(project_id, None)
                self._saved_revisions.pop(project_id, None)
                self._revision_lines.pop(project_id, None)
                shutil.rmtree(directory, ignore_errors=True)
                raise

    def _revision_proof(self, project_id, canvas):
        line = self._revision_lines[project_id]
        revision = int(canvas.get("revision") or 0)
        return {**line.history(revision), "epoch": line.epoch, "saved_revision": self._saved_revisions[project_id]}

    def open_project(self, project_id: str, *, with_proof=False) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._lock:
            self._ensure_original_media_transaction_recovered(project_id)
            project_dir = self._project_directory(project_id)
            metadata_path = self._safe_project_path(project_dir, "project.json")
            if not metadata_path.is_file():
                raise ProjectNotFound("项目不存在")
            try:
                metadata = _read_json(metadata_path)
            except (OSError, ValueError, json.JSONDecodeError) as metadata_error:
                # 元数据损坏回退单份 .bak（issue #94，ADR 0018）。
                backup_path = self._safe_project_path(project_dir, "project.json.bak")
                try:
                    metadata = _read_json(backup_path)
                except (OSError, ValueError, json.JSONDecodeError):
                    raise ProjectStoreError("项目元数据文件和备份均不可读取") from metadata_error
                _write_json_atomic(metadata_path, metadata, keep_backup=False)
                self._recovery_marks.setdefault(project_id, {
                    "file": "project.json",
                    "restored_from": "project.json.bak",
                    "at": _now_ms(),
                })
            if metadata.get("id") != project_id or metadata.get("canvas_id") != project_id:
                raise ProjectStoreError("项目与唯一画布标识不一致")
            canvas = self._canvases.get(project_id)
            if canvas is None:
                canvas = self._load_canvas_with_recovery(project_id)
                self._canvases[project_id] = canvas
                self._saved_revisions[project_id] = int(canvas.get("revision") or 0)
            try:
                history = self._history_for_update(project_id)
            except ProjectDocumentUnavailable:
                history = None
            # #236: 即梦已全量退役 —— 遗留 jimengPending 节点定格为失败终态（幂等，变更即持久化）。
            if not (history is None and canvas.get("logs")) and self._migrate_retired_jimeng_nodes(canvas):
                self.flush(project_id)
            if history is not None:
                self._ensure_output_occurrence_ids(canvas, history)
            opened_canvas = copy.deepcopy(canvas)
            opened_canvas.pop("logs", None)
            if with_proof:
                opened_canvas["revision_proof"] = self._revision_proof(project_id, canvas)
            if history is None:
                opened_canvas["history_unavailable"] = True
            opened_canvas["history"] = annotate_history(canvas, copy.deepcopy(history or []))
            mark = self._recovery_marks.get(project_id)
            if mark:
                opened_canvas["_recovery"] = dict(mark)
            return {"project": self._project_record(metadata), "canvas": opened_canvas}

    def canvas(self, canvas_id: str, *, with_proof=False) -> Dict[str, Any]:
        return self.open_project(canvas_id, with_proof=True)["canvas"] if with_proof else self.open_project(canvas_id)["canvas"]

    def agent_inverse_snapshot(self, project_id):
        """Undo must not repair documents or migrate nodes during conflict preflight."""
        project_id = _clean_project_id(project_id)
        with self._lock:
            directory = self._project_directory(project_id)
            if not self._safe_project_path(directory, 'project.json').is_file():
                raise ProjectNotFound('项目不存在')
            canvas = self._canvases.get(project_id)
            if canvas is None:
                try:
                    canvas = _read_json(self._safe_project_path(directory, 'canvas.json'))
                except (OSError, ValueError) as exc:
                    raise ProjectStoreError('画布不可读；请先在浏览器中打开项目恢复') from exc
            if canvas.get('id') != project_id or canvas.get('project_id') != project_id:
                raise ProjectStoreError('画布不属于请求的项目')
            history = self._load_history(project_id, repair=False)
            history = self._histories.get(project_id, history or canvas.get("logs") or canvas.get("history") or [])
            canvas, history = copy.deepcopy(canvas), copy.deepcopy(history)
            self._ensure_output_occurrence_ids(canvas, history)
            return canvas, history

    def image_reference_snapshot(self, project_id: str, *, include_canvas: bool = True):
        """Read generation inputs without triggering open_project's on-disk repairs/migrations."""
        project_id = _clean_project_id(project_id)
        with self._lock:
            directory = self._project_directory(project_id)
            if not self._safe_project_path(directory, 'project.json').is_file():
                raise ProjectNotFound('项目不存在')
            canvas = None
            if include_canvas:
                canvas = self._canvases.get(project_id)
                if canvas is None:
                    try:
                        canvas = _read_json(self._safe_project_path(directory, 'canvas.json'))
                    except (OSError, ValueError) as exc:
                        raise ProjectStoreError('画布不可读；请先在浏览器中打开项目恢复') from exc
                if canvas.get('id') != project_id or canvas.get('project_id') != project_id:
                    raise ProjectStoreError('画布不属于请求的项目')
            catalog = {}
            for asset_id, record in self._load_media_index(project_id, repair=False)['items'].items():
                if isinstance(record, dict):
                    catalog[asset_id] = {
                        'name': record.get('name'),
                        'kind': record.get('kind') or self._media_kind(record.get('mime_type') or '', record.get('filename') or ''),
                    }
            return copy.deepcopy(canvas), catalog

    def check_image_reference_files(self, project_id: str, asset_ids, *, fingerprint=False):
        """Validate selected owned assets without rewriting the index."""
        files = []
        with self._lock:
            directory = self._project_directory(project_id)
            media_root = self._safe_project_path(directory, 'media')
            items = self._load_media_index(project_id)['items']
            for asset_id in sorted(set(asset_ids)):
                record = items.get(asset_id)
                if not isinstance(record, dict):
                    raise ProjectNotFound('项目媒体不存在')
                path = (media_root / str(record.get('filename') or '')).resolve()
                if not path_is_within(media_root, path) or not path.is_file():
                    raise ProjectNotFound('项目媒体不存在')
                if (record.get('kind') or self._media_kind(record.get('mime_type') or '', path.name)) != 'image':
                    raise ProjectImageReferenceError('参考图不是项目图片')
                if fingerprint:
                    stat = path.stat()
                    files.append((asset_id, str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                                  record.get('name'), record.get('mime_type')))
        return tuple(files) if fingerprint else None

    def image_tool_sources(self, project_id, asset_ids):
        with self._lock:
            directory = self._project_directory(project_id)
            if not self._safe_project_path(directory, 'project.json').is_file():
                raise ProjectNotFound('项目不存在')
            # Replaying a pending transaction would mutate the canvas and could replace
            # the entire media index. Only normal project opening may recover it.
            if self._original_transaction_path(project_id).exists():
                raise ProjectStoreError('项目原图事务尚未恢复，请先打开项目')
            return self.check_image_reference_files(project_id, asset_ids, fingerprint=True)

    def archive_image_tool_outputs(self, project_id, sources, outputs):
        with self._lock:
            if self.image_tool_sources(project_id, [source[0] for source in sources]) != sources:
                raise ProjectStoreError('项目源图片已变化，请重试')
            return [self.import_media_file(project_id, path, name, mime, _media_only=True)
                    for path, name, mime in outputs]

    def import_media(
        self,
        project_id: str,
        content: bytes,
        filename: str,
        mime_type: str = "",
        source_info: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        if not content:
            raise ProjectStoreError("媒体文件为空")
        if len(content) > 1024 * 1024 * 1024:
            raise ProjectStoreError("媒体文件超过 1GB 限制")
        mime_type = sniff_media_type(content)
        with self._lock:
            self.open_project(project_id)
            digest = hashlib.sha256(content).hexdigest()
            index = self._load_media_index(project_id)
            existing = self._existing_media_record(project_id, index, digest, source_info)
            if existing is not None:
                return existing
            index_path = self.root / project_id / "media" / "index.json"
            try:
                previous_index_bytes = index_path.read_bytes()
            except FileNotFoundError:
                previous_index_bytes = None
            except OSError as exc:
                raise ProjectDocumentUnavailable("index.json 暂不可用，请稍后重试") from exc
            suffix = Path(str(filename or "")).suffix.lower()
            if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
                suffix = MEDIA_EXTENSIONS.get(mime_type, ".bin")
            stored_name = f"{digest}{suffix}"
            media_root = self.root / project_id / "media"
            media_path = media_root / stored_name
            if not media_path.exists():
                temporary = media_root / f".{stored_name}.{uuid.uuid4().hex}.tmp"
                try:
                    with temporary.open("wb") as handle:
                        handle.write(content)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, media_path)
                finally:
                    temporary.unlink(missing_ok=True)
            record = self._new_media_record(digest, stored_name, filename, mime_type, len(content), source_info)
            index["items"][digest] = record
            try:
                _write_auxiliary_document(index_path, "items", index["items"], dict)
            except Exception:
                # Do not leave a content-addressed file behind when the index
                # commit fails.  A pre-existing file belongs to another valid
                # record and must remain untouched.
                index["items"].pop(digest, None)
                if not existing and media_path.exists():
                    media_path.unlink(missing_ok=True)
                if previous_index_bytes is None:
                    index_path.unlink(missing_ok=True)
                else:
                    rollback_index = index_path.with_name(f".{index_path.name}.{uuid.uuid4().hex}.rollback")
                    try:
                        rollback_index.write_bytes(previous_index_bytes)
                        os.replace(rollback_index, index_path)
                    finally:
                        rollback_index.unlink(missing_ok=True)
                raise
            return copy.deepcopy(record)

    def import_media_file(
        self,
        project_id: str,
        source_path: Path | str,
        filename: str,
        mime_type: str = "",
        source_info: Dict[str, Any] | None = None,
        *,
        _media_only: bool = False,
    ) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        source = Path(source_path).resolve()
        try:
            size = source.stat().st_size
        except OSError as exc:
            raise ProjectStoreError("媒体源文件不存在") from exc
        if size <= 0:
            raise ProjectStoreError("媒体文件为空")
        if size > 1024 * 1024 * 1024:
            raise ProjectStoreError("媒体文件超过 1GB 限制")
        with self._lock:
            if _media_only:
                media_root = self._safe_project_path(self._project_directory(project_id), 'media')
            else:
                self.open_project(project_id)
                media_root = self.root / project_id / 'media'
        temporary = media_root / f".incoming.{uuid.uuid4().hex}.tmp"
        digest_builder = hashlib.sha256()
        copied_size = 0
        try:
            with source.open("rb") as source_handle, temporary.open("wb") as destination:
                for chunk in iter(lambda: source_handle.read(1024 * 1024), b""):
                    copied_size += len(chunk)
                    if copied_size > 1024 * 1024 * 1024:
                        raise ProjectStoreError("媒体文件超过 1GB 限制")
                    digest_builder.update(chunk)
                    destination.write(chunk)
                destination.flush()
                os.fsync(destination.fileno())
            if copied_size <= 0:
                raise ProjectStoreError("媒体文件为空")
            mime_type = sniff_media_path(temporary)
            digest = digest_builder.hexdigest()
            with self._lock:
                if not _media_only:
                    self.open_project(project_id)
                index = self._load_media_index(project_id)
                existing = self._existing_media_record(
                    project_id, index, digest, source_info, media_only_root=media_root if _media_only else None)
                if existing is not None:
                    return existing
                suffix = Path(str(filename or source.name)).suffix.lower()
                if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
                    suffix = MEDIA_EXTENSIONS.get(mime_type, ".bin")
                stored_name = f"{digest}{suffix}"
                media_path = self._safe_project_path(media_root, stored_name) if _media_only else media_root / stored_name
                if not media_path.exists():
                    os.replace(temporary, media_path)
                record = self._new_media_record(digest, stored_name, filename or source.name, mime_type, copied_size, source_info)
                index["items"][digest] = record
                _write_auxiliary_document(media_root / "index.json", "items", index["items"], dict)
                return copy.deepcopy(record)
        except ProjectStoreError:
            raise
        except OSError as exc:
            raise ProjectStoreError("项目媒体归档失败") from exc
        finally:
            temporary.unlink(missing_ok=True)

    def import_agent_reference_file(self, project_id, staged_path, digest, name, mime, locator):
        """The staged file has already been fingerprinted by the server (#460)."""
        with self._lock:
            index = self._load_media_index(project_id)
            if self._existing_media_record(project_id, index, digest, None) is not None:
                self.check_image_reference_files(project_id, [digest])
                return False
            self.import_media_file(project_id, staged_path, name, mime,
                                   source_info={'type': 'agent_legacy_reference', 'locator': locator, 'name': name})
            return True

    def media_record(self, project_id: str, asset_id: str) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", str(asset_id or "")):
            raise ProjectStoreError("媒体资源标识无效")
        with self._lock:
            self.open_project(project_id)
            index = self._load_media_index(project_id)
            record = index["items"].get(asset_id)
            if not isinstance(record, dict):
                raise ProjectNotFound("项目媒体不存在")
            media_root = (self.root / project_id / "media").resolve()
            path = (media_root / str(record.get("filename") or "")).resolve()
            if not path_is_within(media_root, path) or not path.is_file():
                raise ProjectNotFound("项目媒体不存在")
            cleaned_source = self._media_source(record["source"]) if isinstance(record.get("source"), dict) else None
            cleaned_sources = [self._media_source(item) for item in record.get("sources") or [] if isinstance(item, dict)] if isinstance(record.get("sources"), list) else None
            source_changed = cleaned_source is not None and record.get("source") != cleaned_source
            sources_changed = cleaned_sources is not None and record.get("sources") != cleaned_sources
            if source_changed:
                record["source"] = cleaned_source
            if sources_changed:
                record["sources"] = cleaned_sources
            if source_changed or sources_changed:
                _write_auxiliary_document(media_root / "index.json", "items", index["items"], dict)
            result = copy.deepcopy(record)
            result.setdefault("kind", self._media_kind(str(result.get("mime_type") or ""), str(result.get("filename") or "")))
            result["path"] = str(path)
            return result

    PHOTOSHOP_ROUND_TRIP_FILENAME = "photoshop-round-trips.json"

    def load_photoshop_round_trips(self, project_id: str) -> Dict[str, Dict[str, Any]]:
        """读取项目持久化的 Photoshop 往返请求表（issue #95）。

        文件不存在返回空表；文件损坏时隔离为 ``.corrupt-<ts>`` 并返回空表。
        该文件是服务端状态表（非用户内容），不纳入 .bak 轮转。
        """
        project_id = _clean_project_id(project_id)
        path = self.root / project_id / "photoshop-round-trips.json"
        # #345：损坏隔离以前这里又自己写了一份改名（第三份）；收进 firefly_json_io，
        # 读失败会先保住坏文件并记诊断，然后返回空表。
        table = firefly_json_io.read_json(path, default=None)
        if table is None:
            return {}
        requests = table.get("requests") if isinstance(table, dict) else None
        if not isinstance(requests, dict):
            return {}
        return {str(key): value for key, value in requests.items() if isinstance(value, dict) and str(key)}

    def save_photoshop_round_trips(self, project_id: str, requests: Dict[str, Dict[str, Any]]) -> None:
        """持久化项目 Photoshop 往返请求表（issue #95）；空表直接删文件。"""
        project_id = _clean_project_id(project_id)
        path = self.root / project_id / "photoshop-round-trips.json"
        if not requests:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        _write_json_atomic(path, {"version": 1, "requests": requests}, keep_backup=False)

    def complete_photoshop_round_trip(
        self,
        project_id: str,
        source_node_id: str,
        source_media_id: str,
        request_id: str,
        content: bytes,
        filename: str,
        mime_type: str = "image/png",
    ) -> Dict[str, Any]:
        """Atomically attach a Photoshop return as a new project result.

        The source node/media are checked while holding the project lock.  The
        source remains untouched; the returned bytes become a project media
        original and a fresh ``ps_edit_result`` node plus ``derived_from`` edge
        are appended to the current canvas.
        """
        project_id = _clean_project_id(project_id)
        source_node_id = str(source_node_id or "").strip()
        source_media_id = str(source_media_id or "").strip()
        request_id = str(request_id or "").strip()
        if not source_node_id or not source_media_id or not request_id:
            raise InvalidMutation("Photoshop 往返缺少绑定标识")
        if not content:
            raise InvalidMutation("返回媒体为空")
        with self._lock:
            opened = self.open_project(project_id)
            canvas = opened["canvas"]
            source = next(
                (node for node in canvas.get("nodes") or []
                 if isinstance(node, dict) and str(node.get("id") or "") == source_node_id),
                None,
            )
            if source is None:
                raise ProjectNotFound("来源节点不存在")
            source_assets = {
                str(image.get("asset_id") or "")
                for image in source.get("images") or []
                if isinstance(image, dict) and image.get("asset_id")
            }
            if source_media_id not in source_assets:
                raise InvalidMutation("来源媒体不属于来源节点")
            source_record = self.media_record(project_id, source_media_id)
            if source_record.get("kind") != "image":
                raise InvalidMutation("Photoshop 往返仅支持图片来源")
            try:
                source_x = float(source.get("x") or 0)
                source_y = float(source.get("y") or 0)
                source_w = float(source.get("w") or 320)
                source_h = float(source.get("h") or 240)
            except (TypeError, ValueError) as exc:
                raise InvalidMutation("来源节点尺寸无效") from exc

            media_index = self._load_media_index(project_id)
            digest = hashlib.sha256(content).hexdigest()
            preexisting = isinstance(media_index.get("items", {}).get(digest), dict)
            result_media = self.import_media(
                project_id,
                content,
                filename or "photoshop-edit.png",
                mime_type or "image/png",
                {"type": "photoshop_round_trip", "name": filename or "photoshop-edit.png"},
            )
            result_node_id = f"ps-edit-{uuid.uuid4().hex}"
            edge_id = f"derived-{uuid.uuid4().hex}"
            node = {
                "id": result_node_id,
                "type": "ps_edit_result",
                "title": Path(filename or "photoshop-edit.png").stem[:120] or "Photoshop 编辑结果",
                "x": source_x + 360,
                "y": source_y,
                "w": source_w,
                "h": source_h,
                "source_node_id": source_node_id,
                "source_media_id": source_media_id,
                "request_id": request_id,
                "images": [{
                    "asset_id": result_media["asset_id"],
                    "kind": "image",
                    "name": Path(filename or "photoshop-edit.png").name,
                }],
                "outputKind": "image",
            }
            edge = {
                "id": edge_id,
                "from": source_node_id,
                "to": result_node_id,
                "kind": "derived_from",
                "request_id": request_id,
            }
            previous_canvas = copy.deepcopy(self._canvases.get(project_id))
            project_dir = self._project_directory(project_id)
            durable_paths = [
                project_dir / "canvas.json",
                project_dir / "canvas.json.bak",
                project_dir / "canvas.json.bak-2",
                project_dir / "canvas.json.bak-3",
                project_dir / "history.json",
                project_dir / "project.json",
            ]
            previous_durable = {
                path: path.read_bytes() if path.is_file() else None
                for path in durable_paths
            }
            try:
                next_canvas = self._project_canvas_for_persistence(canvas)
                next_canvas.setdefault("nodes", []).append(node)
                next_canvas.setdefault("connections", []).append(edge)
                next_canvas["revision"] = int(next_canvas.get("revision") or 0) + 1
                next_canvas["updated_at"] = max(_now_ms(), int(next_canvas.get("updated_at") or 0) + 1)
                self._canvases[project_id] = next_canvas
                self._schedule_snapshot(project_id)
                # A Photoshop return is an explicit round-trip commit.  Flush
                # it before reporting success so a process exit cannot leave
                # a durable media original without its result node/edge.
                self.flush(project_id)
            except Exception:
                # Scheduling a durable snapshot is part of this operation's
                # commit boundary.  If it fails, restore the in-memory canvas
                # before removing the newly imported media so a retry cannot
                # observe a half-committed Photoshop result.
                if previous_canvas is None:
                    self._canvases.pop(project_id, None)
                else:
                    self._canvases[project_id] = previous_canvas
                cleanup_error = None
                if not preexisting:
                    try:
                        self.delete_media_if_unreferenced(project_id, result_media["asset_id"])
                    except Exception as exc:
                        # Continue restoring canvas/history even if media
                        # cleanup itself fails; otherwise a transient index or
                        # filesystem error can leave a half-committed canvas.
                        cleanup_error = exc
                # ``flush`` writes canvas/history/project as separate atomic
                # files.  Restore the pre-call bytes if a later companion file
                # fails, otherwise a restart could load a node whose media was
                # already rolled back.
                for path, content_before in previous_durable.items():
                    if content_before is None:
                        path.unlink(missing_ok=True)
                        continue
                    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.rollback")
                    try:
                        temporary.write_bytes(content_before)
                        os.replace(temporary, path)
                    finally:
                        temporary.unlink(missing_ok=True)
                if cleanup_error is not None:
                    raise cleanup_error
                raise
            return {
                "media": copy.deepcopy(result_media),
                "result_node": copy.deepcopy(node),
                "edge": copy.deepcopy(edge),
                "canvas": copy.deepcopy(next_canvas),
            }

    def list_media(self, project_id: str) -> List[Dict[str, Any]]:
        project_id = _clean_project_id(project_id)
        with self._lock:
            self.open_project(project_id)
            records = []
            for asset_id in self._load_media_index(project_id)["items"]:
                try:
                    record = self.media_record(project_id, asset_id)
                except ProjectNotFound:
                    continue
                record.pop("path", None)
                records.append(record)
            return sorted(records, key=lambda item: (int(item.get("created_at") or 0), str(item.get("asset_id") or "")), reverse=True)

    def delete_media(self, project_id: str, asset_id: str, delete_file: bool = True) -> Dict[str, Any]:
        """删除项目媒体资源。delete_file=True 同时删除物理文件。"""
        project_id = _clean_project_id(project_id)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", str(asset_id or "")):
            raise ProjectStoreError("媒体资源标识无效")
        with self._lock:
            # 检查项目是否存在
            project_dir = self._project_directory(project_id)
            metadata_path = self._safe_project_path(project_dir, "project.json")
            if not metadata_path.is_file():
                raise ProjectNotFound("项目不存在")
            
            # 直接加载媒体索引，避免 open_project 的副作用
            media_root = (self.root / project_id / "media").resolve()
            index = self._load_media_index(project_id)
            record = index["items"].get(asset_id)
            if not isinstance(record, dict):
                raise ProjectNotFound("项目媒体不存在")
            # 删除物理文件
            if delete_file:
                path = (media_root / str(record.get("filename") or "")).resolve()
                if path_is_within(media_root, path) and path.is_file():
                    path.unlink(missing_ok=True)
            # 从索引中移除
            del index["items"][asset_id]
            _write_auxiliary_document(media_root / "index.json", "items", index["items"], dict)
            return {"deleted": asset_id}

    @classmethod
    def _is_generated_original(cls, record: Dict[str, Any]) -> bool:
        sources = []
        if isinstance(record.get("source"), dict):
            sources.append(record["source"])
        if isinstance(record.get("sources"), list):
            sources.extend(item for item in record["sources"] if isinstance(item, dict))
        return any(str(source.get("type") or "") == "online_generation" for source in sources)

    @staticmethod
    def _has_explicit_generation_metadata(node: Dict[str, Any]) -> bool:
        """Distinguish an output owner from a node that merely reuses its media.

        History send/drag creates an ordinary image node with the same ``images``
        entry, so image membership alone is not proof of ownership.  A real
        generator keeps its run snapshot on the node even when the corresponding
        history record has already been removed.
        """
        return any(
            key in node
            for key in (
                "runPrompt",
                "runModelPrompt",
                "runSettings",
                "runAt",
                "runStartedAt",
                "runFinishedAt",
                "runElapsedMs",
            )
        )

    @classmethod
    def _merge_generation_outputs(
        cls,
        old_outputs: List[Dict[str, Any]],
        new_outputs: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """#83/#491: cumulative callbacks replay identities, not unique originals.

        Distinct explicit occurrences may share bytes. Legacy callbacks without
        identities still replay by asset, preserving the first canonical entry.
        """
        merged: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_assets: set[str] = set()
        for item in list(old_outputs or []) + list(new_outputs or []):
            if not isinstance(item, dict):
                merged.append(copy.deepcopy(item))
                continue
            asset_id = str(item.get("asset_id") or "").strip()
            output_id = cls._valid_output_id(item.get("output_id"))
            if output_id:
                if output_id in seen_ids:
                    continue
                seen_ids.add(output_id)
            elif asset_id and asset_id in seen_assets:
                continue
            if asset_id:
                seen_assets.add(asset_id)
            merged.append(copy.deepcopy(item))
        return merged

    @classmethod
    def _node_owns_generated_output(
        cls,
        node: Any,
        asset_id: str,
        history_producer_ids: set,
    ) -> bool:
        """#63: 「节点是否为该资产的生成输出所有者」统一判定（三条批量删除路径共用）。

        前端 run 状态机给所有 smart-image 节点盖 runStartedAt 戳并 autosave 回写，
        单凭 run 字段会把「拖入图片的普通节点」误判为生成节点（误写
        deletedOutputTombstones + 回退节点状态）。归属需同时满足：节点展示该资产，且
        ① history_producer_ids 命中（历史记录 result_node_id 指向该节点且 outputs 含该资产），或
        ② 有 run 快照且 images 条目带生成输出身份 output_id（complete_media_generation 归档时固化）。
        """
        if not isinstance(node, dict):
            return False
        asset_id = str(asset_id or "").strip()
        if not asset_id:
            return False
        if asset_id not in cls._collect_asset_ids(node.get("images") or []):
            return False
        node_id = str(node.get("id") or "").strip()
        if node_id and node_id in history_producer_ids:
            return True
        return cls._has_explicit_generation_metadata(node) and any(
            isinstance(image, dict) and str(image.get("output_id") or "").strip()
            for image in node.get("images") or []
        )

    @classmethod
    def _active_generation_references_asset(cls, canvas: Dict[str, Any], asset_id: str) -> List[str]:
        blocking_task_ids: List[str] = []
        for node in canvas.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            tasks = [task for task in node.get("pendingTasks") or [] if isinstance(task, dict)]
            if not tasks:
                continue
            legacy_task_ids = []
            for task in tasks:
                explicit_ids = set()
                has_reference_snapshot = False
                for key in ("referenceAssetIds", "reference_asset_ids", "assetIds", "asset_ids"):
                    if key in task:
                        has_reference_snapshot = True
                    values = task.get(key)
                    if isinstance(values, list):
                        explicit_ids.update(str(value) for value in values if isinstance(value, str))
                explicit_ids.update(cls._collect_asset_ids(task))
                task_id = str(task.get("taskId") or task.get("task_id") or task.get("id") or "").strip()
                if not task_id:
                    task_id = f"node:{str(node.get('id') or '').strip() or 'unknown'}"
                if asset_id in explicit_ids:
                    blocking_task_ids.append(task_id)
                elif not has_reference_snapshot:
                    legacy_task_ids.append(task_id)
            node_references = cls._collect_asset_ids(
                {
                    "runInputRefs": node.get("runInputRefs") or [],
                    "runPromptRefs": node.get("runPromptRefs") or [],
                    "manualReferenceImages": node.get("manualReferenceImages") or [],
                }
            )
            if asset_id in node_references:
                blocking_task_ids.extend(legacy_task_ids)
        return list(dict.fromkeys(blocking_task_ids))

    @staticmethod
    def _reset_deleted_original_owner_state(node: Dict[str, Any]) -> bool:
        active_tasks = [task for task in node.get("pendingTasks") or [] if isinstance(task, dict)]
        if active_tasks:
            return False
        node["needsRegeneration"] = True
        node["generationState"] = "ready"
        node["resultDeleted"] = True
        node["pending"] = 0
        node["running"] = False
        node["queued"] = False
        for key in ("pendingTasks", "runFinishedAt", "runElapsedMs"):
            node.pop(key, None)
        return True

    @classmethod
    def _restore_deleted_history_records(
        cls,
        current_history: List[Dict[str, Any]],
        snapshots: List[Any],
        asset_id: str,
    ) -> List[Dict[str, Any]]:
        snapshots_by_id = {
            str(record.get("id")): record
            for record in snapshots
            if isinstance(record, dict) and record.get("id")
        }
        restored_history = []
        for record in current_history:
            snapshot = snapshots_by_id.get(str(record.get("id") or "")) if isinstance(record, dict) else None
            if not isinstance(snapshot, dict):
                restored_history.append(record)
                continue
            output_deleted = cls._has_deleted_asset_tombstone(record, "deletedOutputTombstones", asset_id)
            reference_deleted = cls._has_deleted_asset_tombstone(record, "deletedReferenceTombstones", asset_id)
            if not output_deleted and not reference_deleted:
                restored_history.append(record)
                continue
            restored = cls._merge_deleted_asset_references(record, snapshot, asset_id)
            if output_deleted:
                restored.pop("originalDeleted", None)
                restored["status"] = snapshot.get("status") or "succeeded"
            cls._remove_deleted_asset_tombstone(restored, "deletedOutputTombstones", asset_id)
            cls._remove_deleted_asset_tombstone(restored, "deletedReferenceTombstones", asset_id)
            restored_history.append(restored)
        return restored_history

    @classmethod
    def _restore_deleted_nodes(
        cls,
        current_nodes: List[Dict[str, Any]],
        snapshots: List[Any],
        asset_id: str,
    ) -> List[Dict[str, Any]]:
        snapshots_by_id = {
            str(node.get("id")): node
            for node in snapshots
            if isinstance(node, dict) and node.get("id")
        }
        restored_nodes = []
        generation_keys = (
            "needsRegeneration", "generationState", "resultDeleted", "pending",
            "running", "queued", "pendingTasks", "runFinishedAt", "runElapsedMs",
        )
        for node in current_nodes:
            snapshot = snapshots_by_id.get(str(node.get("id") or "")) if isinstance(node, dict) else None
            if not isinstance(snapshot, dict):
                restored_nodes.append(node)
                continue
            output_deleted = cls._has_deleted_asset_tombstone(node, "deletedOutputTombstones", asset_id)
            input_deleted = cls._has_deleted_asset_tombstone(node, "deletedInputTombstones", asset_id)
            if not output_deleted and not input_deleted:
                restored_nodes.append(node)
                continue
            restored = cls._merge_deleted_asset_references(node, snapshot, asset_id)
            if output_deleted:
                for key in generation_keys:
                    if key in snapshot:
                        restored[key] = copy.deepcopy(snapshot[key])
                    else:
                        restored.pop(key, None)
                cls._drop_local_edit_markers(restored)
                cls._carry_local_edit_markers(node, restored)
            cls._remove_deleted_asset_tombstone(restored, "deletedOutputTombstones", asset_id)
            cls._remove_deleted_asset_tombstone(restored, "deletedInputTombstones", asset_id)
            restored_nodes.append(restored)
        return restored_nodes

    @staticmethod
    def _stable_list_item_identity(value: Any) -> tuple[tuple[str, str], ...] | None:
        if not isinstance(value, dict):
            return None
        identity = tuple(
            (key, str(value[key]))
            for key in ("id", "taskId", "task_id", "nodeId", "node_id", "outputIndex", "output_index")
            if value.get(key) not in (None, "")
        )
        return identity or None

    @staticmethod
    def _media_kind(mime_type: str, filename: str) -> str:
        mime = str(mime_type or mimetypes.guess_type(filename)[0] or "").lower()
        if mime.startswith("video/"):
            return "video"
        if mime.startswith("audio/"):
            return "audio"
        return "image" if mime.startswith("image/") else "file"

    @classmethod
    def _media_source(cls, source: Dict[str, Any]) -> Dict[str, Any]:
        cleaned = {
            key: str(source.get(key) or "")[:2048]
            for key in ("locator", "name", "type", "lifecycle")
            if source.get(key) not in (None, "")
        }
        if cleaned.get("locator"):
            cleaned["locator"] = cls._safe_source_locator(cleaned["locator"])
        return cleaned

    @staticmethod
    def _safe_source_locator(locator: str) -> str:
        value = str(locator or "").strip()[:2048]
        try:
            parsed = urllib.parse.urlsplit(value)
        except ValueError:
            return value.split("?", 1)[0].split("#", 1)[0]
        if parsed.scheme in {"http", "https"}:
            host = parsed.hostname or ""
            try:
                port = parsed.port
            except ValueError:
                port = None
            if port:
                host = f"{host}:{port}"
            return urllib.parse.urlunsplit((parsed.scheme, host, parsed.path, "", ""))
        if parsed.scheme == "file":
            return urllib.parse.urlunsplit((parsed.scheme, parsed.hostname or "", parsed.path, "", ""))
        return value.split("?", 1)[0].split("#", 1)[0]

    def _existing_media_record(
        self,
        project_id: str,
        index: Dict[str, Any],
        digest: str,
        source_info: Dict[str, Any] | None,
        *,
        media_only_root: Path | None = None,
    ) -> Dict[str, Any] | None:
        existing = index["items"].get(digest)
        if not isinstance(existing, dict):
            return None
        if media_only_root is not None:
            # The public reader can repair both the canvas and media records.
            if not self._safe_project_path(media_only_root, existing.get('filename') or '.').is_file():
                return None
        else:
            try:
                self.media_record(project_id, digest)
            except ProjectNotFound:
                return None
        if source_info and self._merge_media_source(existing, source_info):
            _write_auxiliary_document(self.root / project_id / "media" / "index.json", "items", index["items"], dict)
        return copy.deepcopy(existing)

    @classmethod
    def _merge_media_source(cls, record: Dict[str, Any], source_info: Dict[str, Any]) -> bool:
        incoming = cls._media_source(source_info)
        if not incoming:
            return False
        sources = [cls._media_source(item) for item in record.get("sources") or [] if isinstance(item, dict)]
        if not sources and isinstance(record.get("source"), dict):
            sources.append(cls._media_source(record["source"]))
        if incoming not in sources:
            sources.append(incoming)
        changed = record.get("sources") != sources or record.get("source") != sources[0]
        record["sources"] = sources
        record["source"] = sources[0]
        return changed

    def _set_generated_media_lifecycle(
        self,
        project_id: str,
        asset_ids: Iterable[str],
        lifecycle: str,
    ) -> None:
        lifecycle = str(lifecycle or "").strip()
        if lifecycle not in {"transient", "failed", "succeeded"}:
            raise ProjectStoreError("生成媒体生命周期无效")
        index = self._load_media_index(project_id)
        changed = False
        for asset_id in sorted({str(item or "") for item in asset_ids if str(item or "")}):
            record = index.get("items", {}).get(asset_id)
            if not isinstance(record, dict):
                raise ProjectStoreError(f"项目媒体不存在: {asset_id}")
            sources = [
                self._media_source(item)
                for item in record.get("sources") or []
                if isinstance(item, dict)
            ]
            if not sources and isinstance(record.get("source"), dict):
                sources = [self._media_source(record["source"])]
            source_changed = False
            for source in sources:
                if str(source.get("type") or "") == "online_generation":
                    if source.get("lifecycle") != lifecycle:
                        source["lifecycle"] = lifecycle
                        source_changed = True
            if not source_changed:
                continue
            record["sources"] = sources
            record["source"] = sources[0]
            changed = True
        if changed:
            _write_auxiliary_document(self.root / project_id / "media" / "index.json", "items", index["items"], dict)

    @classmethod
    def _new_media_record(
        cls,
        digest: str,
        stored_name: str,
        filename: str,
        mime_type: str,
        size: int,
        source_info: Dict[str, Any] | None,
    ) -> Dict[str, Any]:
        record = {
            "asset_id": digest,
            "filename": stored_name,
            "name": Path(str(filename or stored_name)).name,
            "mime_type": mime_type,
            "size": size,
            "sha256": digest,
            "kind": media_kind(mime_type),
            "created_at": _now_ms(),
        }
        if source_info:
            cls._merge_media_source(record, source_info)
        return record

    _HISTORY_UNDO_LIMIT = 64
    _HISTORY_UNDO_TTL_MS = 7 * 24 * 60 * 60 * 1000
    _HISTORY_UNDO_NOT_FOUND = "生成历史撤销记录不存在或已过期（最多保留最近 64 条，最长 7 天）"

    def image_result_download_retirement_path(self, project_id, history_id):
        path = Path(self.image_result_download_queue_path(project_id, history_id))
        return self._safe_project_path(path.parent.parent, f"private-result-downloads/.deleted-{history_id}.json")

    def _image_result_download_fence_path(self, project_id, history_id):
        marker = self.image_result_download_retirement_path(project_id, history_id)
        return self._safe_project_path(marker.parent.parent, f"private-result-downloads/.retired-{history_id}.json")

    def is_image_result_download_retired(self, project_id, history_id):
        project_id = _clean_project_id(project_id)
        with self.result_download_io:
            return ((project_id, history_id) in self._evicted_image_result_receipts
                    or self.image_result_download_retirement_path(project_id, history_id).exists()
                    or self._image_result_download_fence_path(project_id, history_id).exists())

    def _result_download_history_by_id(self, project_dir, *, strict_keys=False):
        path = self._safe_project_path(project_dir, "history.json")
        # Unlike normal UI reads, missing or malformed history is not an empty authority.
        # A duplicate key can hide a legacy download claim and make its sidecar appear orphaned (#641).
        def unique_history_keys(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key in result download history")
                result[key] = value
            return result

        rows = (_read_project_document(path, object_pairs_hook=unique_history_keys) if strict_keys else
                _read_project_document(path)).get("records")
        if not isinstance(rows, list):
            raise ValueError("invalid history")
        by_id = {}
        for row in rows:
            key = row.get("id") if isinstance(row, dict) else None
            if not isinstance(key, str) or not key.strip() or key in by_id:
                raise ValueError("invalid history identity")
            by_id[key] = row
        return by_id

    def _result_queue_matches(self, queue, project_id, history_id):
        if not isinstance(queue, dict):
            return False
        embedded = queue.get("history")
        generation = queue.get("generation")
        task_id, node_id = queue.get("task_id"), queue.get("node_id")
        if (queue.get("project_id") != project_id or queue.get("history_id") != history_id
                or queue.get("projects_identity") != self.image_result_download_projects_identity()
                or not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation)
                or not isinstance(task_id, str) or not task_id.strip()
                or not isinstance(node_id, str) or not node_id.strip()
                or not isinstance(embedded, dict)
                or (embedded.get("id"), embedded.get("task_id"), embedded.get("result_node_id"))
                    != (history_id, task_id, node_id)
                or embedded.get("download_generation", generation) != generation):
            return False
        items = queue.get("items")
        return isinstance(items, list) and bool(items) and all(
            isinstance(item, dict) and isinstance(item.get("id"), str)
            and re.fullmatch(r"[a-f0-9]{32}", item["id"]) for item in items
        )

    def image_result_download_projects_identity(self):
        return hashlib.sha256(str(self.root.resolve()).casefold().encode()).hexdigest()

    def _history_undo_receipts(self, project_id, folder):
        for marker in folder.glob(".deleted-generation-*.json"):
            history_id = marker.stem.removeprefix(".deleted-")
            try:
                if marker != self.image_result_download_retirement_path(project_id, history_id):
                    continue
                info = marker.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                receipt = _read_json(marker)
                record, queue = receipt.get("record"), receipt.get("queue")
                token = receipt.get("undo_id")
                if (not isinstance(record, dict) or record.get("id") != history_id
                        or any(not isinstance(record.get(key), str) or not record[key].strip()
                               for key in ("task_id", "result_node_id"))
                        or not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token)):
                    continue
                if queue is not None and (not self._result_queue_matches(queue, project_id, history_id)
                        or (queue["task_id"], queue["node_id"], queue["generation"]) != (
                            record.get("task_id"), record.get("result_node_id"), record.get("download_generation"))):
                    continue
                failures = receipt.get("failure_projection")
                if failures is not None and (not isinstance(failures, list) or not failures or any(
                        not isinstance(item, dict) or type(item.get("index")) is not int or item["index"] < 0
                        or not isinstance(item.get("entry"), dict) or item["entry"].get("taskId") != record["task_id"]
                        for item in failures)):
                    continue
                deleted_at = receipt.get("deleted_at", info.st_mtime_ns // 1_000_000)
                if type(deleted_at) is not int or deleted_at <= 0:
                    continue
                yield marker, history_id, receipt, deleted_at, info.st_mtime_ns
            except (OSError, ValueError, ProjectStoreError):
                continue

    @staticmethod
    def _result_download_pending_tasks(canvas):
        nodes = canvas.get("nodes")
        if not isinstance(nodes, list):
            raise ValueError("invalid canvas")
        pending = set()
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(tasks := node.get("pendingTasks", []), list):
                raise ValueError("invalid canvas pending tasks")
            for task in tasks:
                task_id = task.get("taskId") if isinstance(task, dict) else None
                if not isinstance(task_id, str) or not task_id.strip():
                    raise ValueError("invalid pending task identity")
                pending.add(task_id)
        return pending

    def image_reconciliation_snapshot(self, project_id):
        """Unopened projects must not be mounted or repaired by a periodic scan."""
        with self._lock:
            canvas = self._canvases.get(project_id)
            if canvas is None:
                directory = self._project_directory(project_id)
                canvas = _read_project_document(self._safe_project_path(directory, "canvas.json"))
            records = self._histories.get(project_id)
            if records is None:
                records = self._load_history(project_id, repair=False)
            # Do not copy prompts, inline references or complete request snapshots under the generation lock.
            pending = [{"taskId": task.get("taskId"), "provider_task": task.get("provider_task")}
                       for node in canvas.get("nodes") or [] for task in node.get("pendingTasks") or []
                       if isinstance(task, dict)]
            fields = ("id", "task_id", "status", "upstream_task_id", "actual_provider_id", "image_poll",
                      "outputs", "reconciled_task_ids", "reconciliation_tray")
            rows = [{**{field: row[field] for field in fields if field in row},
                     "actual_provider_id": row.get("actual_provider_id") or (row.get("route") or {}).get("provider_id")}
                    for row in records if isinstance(row, dict) and row.get("type") == "online-image"]
            return copy.deepcopy((pending, rows))

    def _read_result_download_pending_tasks(self, project_dir):
        canvas = _read_project_document(self._safe_project_path(project_dir, "canvas.json"))
        return self._result_download_pending_tasks(canvas)

    def _prune_history_undo_receipts(self, project_id, receipts, history, *, startup=False):
        committed = []
        for marker, history_id, receipt, deleted_at, mtime in receipts:
            if history_id in history or "restoring" in receipt:
                continue
            try:
                if Path(self.image_result_download_queue_path(project_id, history_id)).exists():
                    continue
            except (OSError, ProjectStoreError):
                continue
            committed.append((deleted_at, mtime, marker, history_id, receipt["record"].get("task_id")))
        cutoff = _now_ms() - self._HISTORY_UNDO_TTL_MS
        pending = set()
        pending_checked = False
        for index, (deleted_at, _, marker, history_id, task_id) in enumerate(sorted(committed, reverse=True)):
            if index < self._HISTORY_UNDO_LIMIT and deleted_at >= cutoff:
                continue
            if not pending_checked:
                pending_checked = True
                try:
                    pending = self._read_result_download_pending_tasks(marker.parent.parent)
                    if project_id in self._canvases:
                        pending |= self._result_download_pending_tasks(self._canvases[project_id])
                except (OSError, ValueError, ProjectStoreError):
                    pending = None
            try:
                if pending is None or task_id in pending:
                    # A paid pending task can outlive this process. Keep the fence but drop its undo data.
                    fence = self._image_result_download_fence_path(project_id, history_id)
                    _write_json_atomic(fence, {"task_id": task_id}, keep_backup=False)
                marker.unlink()
            except (OSError, ProjectStoreError):
                continue
            if not startup:
                # A live callback can still hold the old lease after the undo payload is evicted.
                self._evicted_image_result_receipts.add((project_id, history_id))

    @staticmethod
    def _has_image_failure_recovery_evidence(record):
        if any(record.get(key) for key in (
            "submissionUnknown", "submission_unknown", "canRecover", "can_recover", "retryable",
            "bound_image_poll", "image_poll", "recoverTaskId", "upstream_task_id", "upstreamTaskId",
            "download", "download_generation", "retry_missing_count",
        )):
            return True
        # The legacy UI can recover an upstream ID embedded in a failure message.
        return bool(re.search(r"(?:task_id|taskId|task id)\s*[=:：]\s*[A-Za-z0-9_.:-]+",
                              str(record.get("error") or ""), re.IGNORECASE))

    @staticmethod
    def _node_has_image_receipt(node, task_id, idempotency_key):
        for field in ("pendingTasks", "recoveredGenerationTasks", "generationSubmissions"):
            for item in node.get(field) or []:
                if not isinstance(item, dict):
                    continue
                if task_id in (item.get("taskId"), item.get("task_id"), item.get("recoverTaskId")):
                    return True
                if idempotency_key and idempotency_key in (item.get("idempotencyKey"), item.get("idempotency_key")):
                    return True
        return False

    def _remove_history_failure_projection(self, canvas, record):
        task_id, node_id = record.get("task_id"), record.get("result_node_id")
        if (record.get("type") != "online-image" or record.get("status") != "failed"
                or not all(isinstance(key, str) and key.strip() for key in (task_id, node_id))
                or not re.fullmatch(r"generation-[a-f0-9]{32}", str(record.get("id") or ""))
                or self._has_image_failure_recovery_evidence(record)):
            return []
        node = next((n for n in canvas["nodes"] if n.get("id") == node_id), None)
        if node is None or self._node_has_image_receipt(node, task_id, record.get("idempotency_key")):
            return []
        failures = node.get("failedGenerationTasks")
        if not isinstance(failures, list):
            return []
        removed = [i for i, entry in enumerate(failures) if isinstance(entry, dict) and entry.get("taskId") == task_id]
        if not removed or any(self._has_image_failure_recovery_evidence(failures[i]) for i in removed):
            return []
        node["failedGenerationTasks"] = [entry for i, entry in enumerate(failures) if i not in removed]
        return [{"index": i, "entry": failures[i]} for i in removed]

    def _commit_history_failure_transition(self, project_id, history_id, before_canvas, canvas, before_history, history):
        # A restart must not observe the row deletion without its canvas projection change, or vice versa (#639).
        project_dir = self._project_directory(project_id)
        metadata = _read_json(self._safe_project_path(project_dir, "project.json"))

        def snapshot(current_canvas, current_history):
            return {"file_location": "live", "canvas": current_canvas, "history": current_history,
                    "project": self._metadata_for_canvas(metadata, current_canvas)}

        self._commit_original_media_transaction(
            project_id, "history_failure", history_id, [], f"{history_id}.json",
            snapshot(before_canvas, before_history), snapshot(canvas, history),
        )
        self._histories[project_id] = history
        self._saved_revisions[project_id] = int(canvas["revision"])

    @contextmanager
    def _retire_history_result(self, project_id, record, failure_projection=()):
        history_id = str(record.get("id") or "")
        if not re.fullmatch(r"generation-[a-f0-9]{32}", history_id):
            yield None
            return
        with self.result_download_io:
            path = Path(self.image_result_download_queue_path(project_id, history_id))
            marker = self.image_result_download_retirement_path(project_id, history_id)
            if not path.exists() and not record.get("download_generation") and not failure_projection:
                yield None
                return
            queue = _read_json(path) if path.exists() else None
            if queue and any(queue.get(key) != value for key, value in (
                    ("project_id", project_id), ("history_id", history_id), ("task_id", record.get("task_id")),
                    ("node_id", record.get("result_node_id")), ("generation", record.get("download_generation")))):
                raise InvalidMutation("原取回记录身份不匹配")
            token = uuid.uuid4().hex
            # Keep the private lease fenced until the authoritative history commit is known.
            receipt = {"undo_id": token, "record": record, "queue": queue, "deleted_at": _now_ms()}
            if failure_projection:
                receipt["failure_projection"] = failure_projection
            _write_json_atomic(marker, receipt, keep_backup=False)
            try:
                yield token if queue or failure_projection else None
            except BaseException:
                try:
                    if history_id in self._result_download_history_by_id(marker.parent.parent):
                        marker.unlink(missing_ok=True)
                except (OSError, ValueError, ProjectStoreError):
                    pass
                raise
            else:
                path.unlink(missing_ok=True)
                try:
                    history = self._result_download_history_by_id(marker.parent.parent)
                    self._prune_history_undo_receipts(project_id, self._history_undo_receipts(project_id, marker.parent), history)
                except (OSError, ValueError, ProjectStoreError):
                    # Maintenance must not turn an already committed deletion into a failed request.
                    pass

    def _recover_history_result_transitions(self):
        for project_dir in self.root.iterdir() if self.root.is_dir() else ():
            project_id = project_dir.name
            try:
                project_dir = self._project_directory(project_id)
                folder = self._safe_project_path(project_dir, "private-result-downloads")
                if not folder.is_dir():
                    continue
                history = self._result_download_history_by_id(project_dir, strict_keys=True)
            except (ProjectStoreError, OSError, ValueError):
                # An unreadable authority cannot prove either deletion or restoration.
                continue
            receipts = list(self._history_undo_receipts(project_id, folder))
            for marker, history_id, receipt, _, _ in receipts:
                live = history.get(history_id)
                if live is None:
                    continue
                try:
                    path = Path(self.image_result_download_queue_path(project_id, history_id))
                    if (restoring := receipt.get("restoring")) and self._result_queue_matches(
                            restoring, project_id, history_id) and (
                            live.get("download_generation"), live.get("task_id"), live.get("result_node_id")
                            ) == (restoring["generation"], restoring["task_id"], restoring["node_id"]):
                        _write_json_atomic(path, restoring, keep_backup=False)
                        marker.unlink()
                    elif ("restoring" not in receipt
                          and live.get("download_generation") == receipt["record"].get("download_generation")
                          and live.get("task_id") == receipt["record"].get("task_id")
                          and live.get("result_node_id") == receipt["record"].get("result_node_id")):
                        marker.unlink()
                except (ProjectStoreError, OSError, ValueError):
                    continue
            protected = set()
            if any(isinstance(download := row.get("download"), dict) and download.get("history_id")
                   and download["history_id"] != ident for ident, row in history.items()):
                from app.services.image_partial_repair import repair_browser_image_downloads

                # A mismatched history ID alone does not establish that a download is orphaned (#641).
                protected = repair_browser_image_downloads(self, project_id, project_dir, folder, history, receipts)
            self._cleanup_orphan_result_downloads(project_id, project_dir, folder, history, receipts, protected=protected)
            self._cleanup_image_result_download_fences(project_id, project_dir, folder, history, protected=protected)
            self._prune_history_undo_receipts(project_id, receipts, history, startup=True)

    def _cleanup_image_result_download_fences(self, project_id, project_dir, folder, history, *, protected=()):
        pending = None
        for fence in folder.glob(".retired-generation-*.json"):
            history_id = fence.stem.removeprefix(".retired-")
            try:
                if (history_id in history or history_id in protected
                        or fence != self._image_result_download_fence_path(project_id, history_id)
                        or not stat.S_ISREG(fence.lstat().st_mode)
                        or self.image_result_download_retirement_path(project_id, history_id).exists()):
                    continue
                task_id = _read_json(fence).get("task_id")
                if not isinstance(task_id, str) or not task_id.strip():
                    continue
                if pending is None:
                    try:
                        pending = self._read_result_download_pending_tasks(project_dir)
                    except (OSError, ValueError, ProjectStoreError):
                        return
                if task_id not in pending:
                    fence.unlink()
            except (OSError, ValueError, ProjectStoreError):
                continue

    def _cleanup_orphan_result_downloads(self, project_id, project_dir, folder, history, receipts, *, protected=()):
        retired = {ident: receipt.get("queue") for _, ident, receipt, _, _ in receipts if "restoring" not in receipt}
        pending = None
        pending_checked = False
        for path in folder.glob("generation-*.json"):
            history_id = path.stem
            if history_id in history or history_id in protected:
                continue
            try:
                if path != Path(self.image_result_download_queue_path(project_id, history_id)):
                    continue
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                queue = _read_json(path)
                if not self._result_queue_matches(queue, project_id, history_id):
                    continue
                marker = self.image_result_download_retirement_path(project_id, history_id)
                if marker.exists():
                    if queue != retired.get(history_id):
                        continue
                else:
                    # The queue precedes its history write; a pending task can still own it.
                    if not pending_checked:
                        pending_checked = True
                        try:
                            pending = self._read_result_download_pending_tasks(project_dir)
                        except (OSError, ValueError, ProjectStoreError):
                            pass
                    if pending is None or queue["task_id"] in pending:
                        continue
                path.unlink()
            except (ProjectStoreError, OSError, TypeError, ValueError):
                continue

    def _reject_retired_image_result(self, project_id, history_id, task_id, generation=None):
        if (re.fullmatch(r"generation-[a-f0-9]{32}", str(history_id or ""))
                and self.is_image_result_download_retired(project_id, history_id)):
            raise InvalidMutation("原生成记录已删除")
        for record in self._histories.get(project_id, []):
            if record.get("task_id") == task_id and record.get("download_restored"):
                if generation != record.get("download_generation"):
                    raise InvalidMutation("原取回批次已失效")
                return

    def _restore_history_failure_projection(self, node, row, failures):
        if node is None or self._node_has_image_receipt(node, row["task_id"], row.get("idempotency_key")):
            return
        current = node.get("failedGenerationTasks", [])
        if not isinstance(current, list) or any(
            isinstance(item, dict) and row["task_id"] in (item.get("taskId"), item.get("task_id")) for item in current
        ):
            return
        for item in sorted(failures, key=lambda entry: entry["index"]):
            current.insert(item["index"], copy.deepcopy(item["entry"]))
        node["failedGenerationTasks"] = current

    def restore_history_record(self, project_id, undo_id, *, base_revision):
        if not re.fullmatch(r"[a-f0-9]{32}", undo_id):
            raise ProjectNotFound(self._HISTORY_UNDO_NOT_FOUND)
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id), self._lock, self.result_download_io:
            opened, revision = self._open_project_at_revision(project_id, base_revision)
            history = copy.deepcopy(self._history_for_update(project_id))
            folder = self._safe_project_path(self._project_directory(project_id), "private-result-downloads")
            receipts = list(self._history_undo_receipts(project_id, folder))
            self._prune_history_undo_receipts(project_id, receipts, {row["id"] for row in history})
            cutoff = _now_ms() - self._HISTORY_UNDO_TTL_MS
            for marker, _, receipt, deleted_at, _ in receipts:
                if (receipt["undo_id"] == undo_id and (receipt.get("queue") or receipt.get("failure_projection"))
                        and deleted_at >= cutoff and marker.exists()):
                    break
            else:
                raise ProjectNotFound(self._HISTORY_UNDO_NOT_FOUND)
            row, queue = copy.deepcopy(receipt["record"]), copy.deepcopy(receipt["queue"])
            history_id, task_id, node_id = row["id"], row["task_id"], row["result_node_id"]
            if (marker != self.image_result_download_retirement_path(project_id, history_id)
                    or any(r.get("id") == history_id or r.get("task_id") == task_id for r in history)):
                raise InvalidMutation("原生成记录冲突")
            original_canvas = self._project_canvas_for_persistence(opened["canvas"])
            canvas = copy.deepcopy(original_canvas)
            node = next((n for n in canvas["nodes"] if n.get("id") == node_id), None)
            media = self._load_media_index(project_id)["items"]
            if "outputs" in row:
                row["outputs"] = [o for o in row["outputs"] if o.get("asset_id") in media]
            if queue is None:
                self._restore_history_failure_projection(node, row, receipt["failure_projection"])
                after_history = [*history, row][-5000:]
                canvas["revision"] = revision + 1
                canvas["updated_at"] = max(_now_ms(), int(canvas.get("updated_at") or 0) + 1)
                self._commit_history_failure_transition(project_id, history_id, original_canvas, canvas, history, after_history)
                self._canvases[project_id] = canvas
                marker.unlink()
                return {**copy.deepcopy(canvas), "history": copy.deepcopy(after_history)}
            generation = uuid.uuid4().hex
            queue.update(generation=generation, restored=True, status="generated_pending_download", error="")
            for item in queue["items"]:
                if item.get("output") and item["output"].get("asset_id") not in media:
                    # A moved original belongs only to media trash, not to a new download.
                    for key in ("output", "url", "segments", "etag"):
                        item.pop(key, None)
                    item.update(status="retired", error="")
                elif not item.get("output") and item.get("url") and item.get("status") != "unavailable":
                    item.update(status="pending", error="")
            row.update(download_generation=generation, download_restored=True,
                       status="generated_pending_download", error="")
            if node is not None:
                for pending in node.get("pendingTasks", []):
                    if pending.get("taskId") == task_id:
                        pending["download_generation"] = generation
                        break
                else:
                    # History-only undo cannot attach to a different or no-longer-pending task.
                    row.update(result_detached_reason="restored_without_pending",
                               result_node_note=_IMAGE_RESULT_DETACHMENT_NOTES["restored_without_pending"])
            if isinstance(row.get("download"), dict):
                active_ids = {i["id"] for i in queue["items"] if i.get("url") and not i.get("output")}
                status = row["download"] = {**row["download"], "status": row["status"], "error": ""}
                for item in status.get("items", []):
                    if item.get("id") in active_ids:
                        item.update(status="pending", error="", can_retrieve=True)
            queue["history"] = copy.deepcopy(row)
            # On reopen the persisted generation distinguishes committed undo from a staged queue.
            _write_json_atomic(marker, {**receipt, "restoring": queue}, keep_backup=False)
            history.append(row)
            self._persist_settlement_history(project_id, history[-5000:])
            path = Path(self.image_result_download_queue_path(project_id, history_id))
            _write_json_atomic(path, queue, keep_backup=False)
            marker.unlink()
            return self._commit_generation_canvas(project_id, canvas)

    def _delete_history_without_moving_media(self, project_id, opened, revision, history, target):
        history_id = target["id"]
        remaining = [item for item in history if item.get("id") != history_id]
        before_canvas = self._project_canvas_for_persistence(opened)
        canvas = copy.deepcopy(before_canvas)
        removed = self._remove_history_failure_projection(canvas, target)
        canvas["revision"] = revision + 1
        canvas["updated_at"] = max(_now_ms(), int(canvas.get("updated_at") or 0) + 1)
        with self._retire_history_result(project_id, target, removed) as undo_id:
            if removed:
                self._commit_history_failure_transition(project_id, history_id, before_canvas, canvas, history, remaining)
            else:
                self._persist_settlement_history(project_id, remaining)
        self._canvases[project_id] = canvas
        if not removed:
            self._schedule_snapshot(project_id)
        return {**copy.deepcopy(canvas), "history": copy.deepcopy(remaining)}, undo_id

    def _history_deletion_target(self, project_id, canvas, history, history_id):
        target = next((row for row in history if str(row.get("id") or "") == history_id), None)
        if target is None:
            raise ProjectNotFound("生成历史不存在")
        task_id = str(target.get("task_id") or target.get("taskId") or "")
        if target.get("status") == "running" and task_id:
            # #732: a callback can still publish after node removal. Retrieval queues instead
            # retire their own lease on deletion and must remain undoable (#580).
            pending = any(
                (task.get("taskId") or task.get("task_id")) == task_id
                for node in canvas.get("nodes") or [] if isinstance(node, dict)
                for task in node.get("pendingTasks") or [] if isinstance(task, dict)
            )
            detached = (project_id, str(target.get("result_node_id") or ""), task_id)
            if pending or detached in self._detached_browser_image_tasks:
                raise HistoryTaskInProgress("任务进行中，结束后可删除")
        return target

    def delete_history_record(self, project_id: str, history_id: str, *, base_revision: int) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id), self._lock:
            opened, revision = self._open_project_at_revision(project_id, base_revision)
            history = copy.deepcopy(self._history_for_update(project_id))
            target = self._history_deletion_target(project_id, opened["canvas"], history, history_id)
            result, undo_id = self._delete_history_without_moving_media(project_id, opened["canvas"], revision, history, target)
            if undo_id:
                result["history_undo_id"] = undo_id
            _diag_emit(
                "deletion.completed",
                project_id=project_id,
                history_id=str(history_id),
                revision=result["revision"],
                state="deleted",
            )
            return result

    def delete_history_record_with_media(
        self,
        project_id: str,
        history_id: str,
        *,
        base_revision: int,
    ) -> Dict[str, Any]:
        """Delete one generation record and all of its generated originals atomically."""
        project_id = _clean_project_id(project_id)
        history_id = str(history_id or "").strip()
        with self._project_operation_lock(project_id):
            with self._lock:
                opened, current_revision = self._open_project_at_revision(project_id, base_revision)
                history = copy.deepcopy(self._history_for_update(project_id))
                target = self._history_deletion_target(project_id, opened["canvas"], history, history_id)

                output_asset_ids = sorted({
                    str(item.get("asset_id") or "").strip()
                    for item in target.get("outputs") or []
                    if isinstance(item, dict) and str(item.get("asset_id") or "").strip()
                })
                if not output_asset_ids:
                    result, undo_id = self._delete_history_without_moving_media(
                        project_id, opened["canvas"], current_revision, history, target,
                    )
                    return {"canvas": result, "deleted": [], "removed_files": [], "reset_node_ids": [],
                            **({"undo_id": undo_id} if undo_id else {})}

                self._cleanup_expired_deleted_media_locked(project_id)
                media_index = self._load_media_index(project_id)
                project_dir = self._project_directory(project_id)
                preview_root = self._safe_project_path(project_dir, "previews")
                for relative in ("media", "trash", "trash/media", "trash/previews", "trash/undo"):
                    self._safe_project_path(project_dir, relative)

                old_media_index = copy.deepcopy(media_index)
                old_trash_index = self._load_media_trash_index(project_id)
                trash_index = copy.deepcopy(old_trash_index)
                move_plan = []
                deleted_items = []
                deleted_ids = set()
                deleted_at = _now_ms()
                snapshot_filename = f"history-{history_id or uid('delete')}-{deleted_at}.json"
                for asset_id in output_asset_ids:
                    original = media_index["items"].get(asset_id)
                    if not isinstance(original, dict) or not self._is_generated_original(original):
                        continue
                    blocking_task_ids = self._active_generation_references_asset(opened["canvas"], asset_id)
                    if blocking_task_ids:
                        raise ProjectStoreError(
                            "该原图正在被生成任务引用，请等待任务完成后再删除："
                            + "、".join(blocking_task_ids)
                        )
                    media_path = self._safe_project_path(
                        project_dir,
                        (Path("media") / str(original.get("filename") or "")).as_posix(),
                    )
                    if not media_path.is_file():
                        raise ProjectNotFound("项目媒体不存在")
                    preview_files = []
                    for path in sorted(preview_root.glob(f"{asset_id}-*")):
                        if path.is_file():
                            preview_files.append(self._safe_project_path(project_dir, path.relative_to(project_dir).as_posix()))
                    item = copy.deepcopy(original)
                    item.update({
                        "asset_id": asset_id,
                        "deleted_at": deleted_at,
                        "expires_at": deleted_at + MEDIA_TRASH_RETENTION_MS,
                        "media_filename": media_path.name,
                        "preview_filenames": [path.name for path in preview_files],
                        "reason": "delete-generated-history",
                        "undo": {
                            "operation": "restore-generated-history",
                            "asset_id": asset_id,
                            "deleted_revision": current_revision + 1,
                            "snapshot_filename": snapshot_filename,
                        },
                    })
                    trash_index["items"] = [
                        candidate for candidate in trash_index.get("items", [])
                        if not (isinstance(candidate, dict) and str(candidate.get("asset_id") or "") == asset_id)
                    ]
                    trash_index["items"].append(item)
                    media_index["items"].pop(asset_id, None)
                    deleted_ids.add(asset_id)
                    deleted_items.append(item)
                    move_plan.append((
                        media_path,
                        self._safe_project_path(project_dir, (Path("trash") / "media" / media_path.name).as_posix()),
                    ))
                    move_plan.extend(
                        (
                            path,
                            self._safe_project_path(project_dir, (Path("trash") / "previews" / path.name).as_posix()),
                        )
                        for path in preview_files
                    )

                old_history = copy.deepcopy(history)
                original_nodes = copy.deepcopy(opened["canvas"].get("nodes") or [])
                undo_snapshot = {
                    "nodes": [node for node in original_nodes if deleted_ids.intersection(self._collect_asset_ids(node))],
                    "history": [record for record in old_history if deleted_ids.intersection(self._collect_asset_ids(record)) or str(record.get("id") or "") == history_id],
                }
                history_producer_ids = self._history_producer_ids_for_assets(old_history, deleted_ids)

                cleaned_history = []
                for record in old_history:
                    if str(record.get("id") or "") == history_id:
                        continue
                    matching = deleted_ids.intersection(self._collect_asset_ids(record))
                    if not matching:
                        cleaned_history.append(record)
                        continue
                    cleaned = copy.deepcopy(record)
                    for asset_id in matching:
                        cleaned = self._apply_history_record_asset_removal(
                            cleaned, asset_id, old_media_index.get("items", {}).get(asset_id, {}), owns_output=False,
                        )
                    cleaned_history.append(cleaned)

                projected_canvas = {"nodes": copy.deepcopy(original_nodes)}
                removed = self._remove_history_failure_projection(projected_canvas, target)
                nodes = []
                reset_node_ids = []
                for node in projected_canvas["nodes"]:
                    matching = deleted_ids.intersection(self._collect_asset_ids(node))
                    cleaned_node = node
                    if matching:
                        # #63: 统一归属判定（拖入图片节点带 runStartedAt 戳不再误判为生成节点）
                        owns_original = any(
                            self._node_owns_generated_output(node, asset_id, history_producer_ids)
                            for asset_id in deleted_ids
                        )
                        for asset_id in matching:
                            cleaned_node = self._remove_asset_references(cleaned_node, asset_id) or {}
                            self._append_deleted_asset_tombstone(cleaned_node, "deletedOutputTombstones" if owns_original else "deletedInputTombstones", asset_id, old_media_index.get("items", {}).get(asset_id, {}))
                        if owns_original and not self._collect_asset_ids(cleaned_node.get("images") or []):
                            if self._reset_deleted_original_owner_state(cleaned_node):
                                reset_node_ids.append(str(node.get("id") or ""))
                    nodes.append(cleaned_node)

                canvas = self._project_canvas_for_persistence(opened["canvas"])
                canvas["nodes"] = nodes
                canvas["revision"] = current_revision + 1
                canvas["updated_at"] = max(_now_ms(), int(canvas.get("updated_at") or 0) + 1)
                metadata = _read_json(self._safe_project_path(project_dir, "project.json"))
                before_canvas = self._project_canvas_for_persistence(opened["canvas"])
                before_metadata = self._metadata_for_canvas(metadata, before_canvas)
                after_metadata = self._metadata_for_canvas(metadata, canvas)
                files = [
                    {"live": source.relative_to(project_dir).as_posix(), "trash": destination.relative_to(project_dir).as_posix(), "required": True}
                    for source, destination in move_plan
                ]
                with self._retire_history_result(project_id, target, removed) as undo_id:
                    self._commit_original_media_transaction(
                        project_id,
                        "delete",
                        history_id,
                        files,
                        snapshot_filename,
                        {
                            "file_location": "live",
                            "canvas": before_canvas,
                            "history": old_history,
                            "media_index": old_media_index,
                            "trash_index": old_trash_index,
                            "project": before_metadata,
                            "undo_snapshot": None,
                        },
                        {
                            "file_location": "trash",
                            "canvas": canvas,
                            "history": cleaned_history,
                            "media_index": media_index,
                            "trash_index": trash_index,
                            "project": after_metadata,
                            "undo_snapshot": undo_snapshot,
                        },
                    )
                self._canvases[project_id] = canvas
                self._histories[project_id] = cleaned_history
                self._saved_revisions[project_id] = int(canvas["revision"])
                result = copy.deepcopy(canvas)
                result["history"] = copy.deepcopy(cleaned_history)
                return {
                    "canvas": result,
                    "deleted": copy.deepcopy(deleted_items),
                    "removed_files": [item.get("media_filename") for item in deleted_items],
                    "reset_node_ids": reset_node_ids,
                    **({"undo_id": undo_id} if undo_id else {}),
                }

    @staticmethod
    def _is_local_edit_marker(task: Any) -> bool:
        return isinstance(task, dict) and task.get("kind") == NODE_TYPE_LOCAL_EDIT

    @classmethod
    def _drop_local_edit_markers(cls, node: Dict[str, Any], task_id: str | None = None) -> bool:
        tasks = node.get("pendingTasks")
        if not isinstance(tasks, list):
            return False
        kept = [task for task in tasks if not (
            cls._is_local_edit_marker(task) and (task_id is None or task.get("taskId") == task_id)
        )]
        if len(kept) == len(tasks):
            return False
        if kept:
            node["pendingTasks"] = kept
            node["pending"] = sum(max(1, task["count"]) if isinstance(task, dict)
                                  and type(task.get("count")) is int else 1 for task in kept)
        else:
            node.pop("pendingTasks", None)
            submissions = node.get("generationSubmissions")
            if isinstance(submissions, list) and submissions:
                node["pending"] = len(submissions)
            else:
                node.pop("pending", None)
        return True

    @classmethod
    def _drop_canvas_local_edit_markers(cls, canvas: Dict[str, Any]) -> bool:
        changed = False
        for node in canvas.get("nodes") or []:
            if isinstance(node, dict) and cls._drop_local_edit_markers(node):
                changed = True
        return changed

    @staticmethod
    def _append_local_edit_marker(node: Dict[str, Any], marker: Dict[str, Any]) -> None:
        tasks = node.get("pendingTasks")
        kept = tasks if isinstance(tasks, list) else []
        node["pendingTasks"] = [*kept, copy.deepcopy(marker)]
        node["pending"] = 1 + sum(max(1, task["count"]) if isinstance(task, dict)
                                  and type(task.get("count")) is int else 1 for task in kept)

    @classmethod
    def _carry_local_edit_markers(cls, existing: Dict[str, Any], node: Dict[str, Any]) -> None:
        if existing.get("type") != NODE_TYPE_LOCAL_EDIT or node.get("type") != NODE_TYPE_LOCAL_EDIT:
            return
        tasks = existing.get("pendingTasks")
        if isinstance(tasks, list):
            for task in tasks:
                if cls._is_local_edit_marker(task):
                    cls._append_local_edit_marker(node, task)

    @staticmethod
    def _valid_local_edit_receipt(record: Any) -> bool:
        if not isinstance(record, dict) or record.get("state") not in ("admitting", "running", "settling", "terminal"):
            return False
        if not all(isinstance(record.get(name), str) for name in ("digest", "node_id", "task_id")):
            return False
        receipt = record.get("receipt")
        if not isinstance(receipt, dict) or not {"history", "node", "assets", "failure"} <= receipt.keys():
            return False
        history = receipt["history"]
        failure = receipt["failure"]
        if not isinstance(history, dict) or history.get("id") != record["task_id"] or type(history.get("created_at")) is not int:
            return False
        if any(receipt[name] is not None and not isinstance(receipt[name], dict) for name in ("node", "assets", "failure")):
            return False
        if failure is not None and (type(failure.get("http_status")) is not int or not isinstance(failure.get("detail"), dict)):
            return False
        return record["state"] != "settling" or (
            isinstance(record.get("base_canvas"), str) and isinstance(record.get("settled_canvas"), str)
            and type(record.get("revision")) is int and type(record.get("updated_at")) is int
        )

    def _local_edit_receipts(self, project_id: str) -> tuple[Path, Dict[str, Any]]:
        path = self._safe_project_path(self._project_directory(project_id), LOCAL_EDIT_RECEIPTS_NAME)
        try:
            payload = _read_json(path)
        except FileNotFoundError:
            return path, {}
        except (OSError, ValueError) as exc:
            raise ProjectStoreError("无法读取局部编辑任务记录，未继续提交") from exc
        receipts = payload.get("receipts")
        if not isinstance(receipts, dict) or not all(self._valid_local_edit_receipt(record) for record in receipts.values()):
            raise ProjectStoreError("局部编辑任务记录格式无效，未继续提交")
        return path, receipts

    def _local_edit_replay(
        self, project_id: str, path: Path, receipts: Dict[str, Any], key: str, digest: str, canvas: Dict[str, Any],
    ) -> Dict[str, Any]:
        record = receipts[key]
        if record["digest"] != digest:
            raise RevisionConflict(canvas, "此幂等键已用于不同的局部编辑请求")
        if record["state"] == "settling":
            return self._apply_local_edit_intent(project_id, path, receipts, key)
        return copy.deepcopy(record["receipt"])

    @staticmethod
    def _local_edit_target(canvas: Dict[str, Any], node_id: str) -> Dict[str, Any] | None:
        return next((node for node in canvas.get("nodes") or [] if isinstance(node, dict)
                     and node.get("id") == node_id), None)

    def lookup_local_edit(self, project_id: str, key: str, digest: str) -> Dict[str, Any] | None:
        with self._lock:
            canvas = self.canvas(project_id)
            path, receipts = self._local_edit_receipts(project_id)
            return self._local_edit_replay(project_id, path, receipts, key, digest, canvas) if key in receipts else None

    def begin_local_edit(
        self, project_id: str, key: str, digest: str, *, base_revision: int, history: Dict[str, Any],
    ) -> Dict[str, Any]:
        with self._lock:
            opened = self.canvas(project_id)
            path, receipts = self._local_edit_receipts(project_id)
            if key in receipts:
                receipt = self._local_edit_replay(project_id, path, receipts, key, digest, opened)
                return {"admitted": False, "receipt": receipt}
            if base_revision != int(opened.get("revision") or 0):
                raise RevisionConflict(opened)
            node_id = str(history.get("result_node_id") or "")
            canvas = self._project_canvas_for_persistence(opened)
            node = self._local_edit_target(canvas, node_id)
            if node is None or node.get("type") != NODE_TYPE_LOCAL_EDIT:
                raise InvalidMutation("局部编辑任务必须绑定已保存的局部编辑节点")
            if any(record["node_id"] == node_id and record["state"] != "terminal" for record in receipts.values()):
                raise RevisionConflict(opened, "该节点已有进行中的局部编辑任务")
            task_id = str(history.get("id") or f"local-edit-{uuid.uuid4().hex}")
            started = int(history.get("created_at") or history.get("createdAt") or _now_ms())
            pending_history = {**copy.deepcopy(history), "id": task_id,
                               "type": NODE_TYPE_LOCAL_EDIT, "status": "running", "result_node_id": node_id,
                               "created_at": started, "createdAt": started}
            receipt = {"history": pending_history, "node": None, "assets": None, "failure": None}
            record = {"digest": digest, "task_id": task_id, "node_id": node_id, "state": "admitting", "receipt": receipt}
            receipts[key] = record
            self._append_local_edit_marker(node, {
                "kind": NODE_TYPE_LOCAL_EDIT, "taskId": task_id, "count": 1, "created_at": started, "createdAt": started,
            })
            previous = self._canvases[project_id]
            canvas.update(revision=int(previous.get("revision") or 0) + 1,
                          updated_at=max(_now_ms(), int(previous.get("updated_at") or 0) + 1))
            try:
                # Only a durable running receipt permits payment. An interrupted admission cannot have called the provider.
                _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)
                self._canvases[project_id] = canvas
                self.flush(project_id)
                record["state"] = "running"
                _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)
            except BaseException:
                self._canvases[project_id] = previous
                try:
                    self.flush(project_id)
                    del receipts[key]
                    _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)
                except Exception as exc:
                    logger.warning("Local edit admission rollback failed for %s (%s)", project_id, type(exc).__name__)
                raise
            return {"admitted": True, "receipt": copy.deepcopy(receipt)}

    def note_local_edit_upstream(
        self, project_id: str, key: str, upstream_task_id: str | None, *, recovery: dict | None = None,
    ) -> None:
        """付费 POST 前原子保存任务号和私有回拼依据；明确拒绝时一起撤回。"""
        with self._lock:
            path, receipts = self._local_edit_receipts(project_id)
            record = receipts.get(key)
            if record is None or record["state"] != "running":
                if upstream_task_id is None:
                    return
                raise InvalidMutation("局部编辑任务未在运行，未提交模型")
            history = record["receipt"]["history"]
            record.pop("mask_recovery", None)
            if upstream_task_id is None:
                history.pop("upstream_task_id", None)
            else:
                history["upstream_task_id"] = str(upstream_task_id)
                if recovery:
                    record["mask_recovery"] = recovery
            _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)

    def _local_edit_canvas_digest(self, canvas: Dict[str, Any]) -> str:
        data = json.dumps(self._project_canvas_for_persistence(canvas), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def _local_edit_owned_node(self, canvas: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any] | None:
        node = self._local_edit_target(canvas, record["node_id"])
        if node is not None and node.get("type") == NODE_TYPE_LOCAL_EDIT and any(
            self._is_local_edit_marker(task) and task.get("taskId") == record["task_id"]
            for task in node.get("pendingTasks") or []
        ):
            return node
        return None

    def _local_edit_terminal_history(self, project_id: str, history: Dict[str, Any]) -> list[Dict[str, Any]]:
        return copy.deepcopy([
            item for item in self._histories[project_id]
            if not isinstance(item, dict) or item.get("id") != history["id"]
        ][-4999:] + [history])

    def _apply_local_edit_intent(self, project_id: str, path: Path, receipts: Dict[str, Any], key: str) -> Dict[str, Any]:
        record = receipts[key]
        canvas = self._project_canvas_for_persistence(self.canvas(project_id))
        receipt = record["receipt"]
        fingerprint = self._local_edit_canvas_digest(canvas)
        if fingerprint == record["base_canvas"]:
            node = self._local_edit_owned_node(canvas, record)
            if node is not None:
                node_index = canvas["nodes"].index(node)
                if receipt["node"] is not None:
                    canvas["nodes"][node_index] = copy.deepcopy(receipt["node"])
                else:
                    self._drop_local_edit_markers(node, record["task_id"])
            canvas.update(revision=record["revision"], updated_at=record["updated_at"])
        elif fingerprint != record["settled_canvas"]:
            # If the canvas diverged after intent, the archived payment is known but attachment is not safe.
            receipt["node"] = None
            node = self._local_edit_owned_node(canvas, record)
            if node is not None:
                self._drop_local_edit_markers(node, record["task_id"])
            canvas.update(revision=int(canvas.get("revision") or 0) + 1,
                          updated_at=max(_now_ms(), int(canvas.get("updated_at") or 0) + 1))
        self._history_for_update(project_id)
        self._persist_settlement_history(project_id, self._local_edit_terminal_history(project_id, receipt["history"]))
        self._canvases[project_id] = canvas
        self.flush(project_id)
        # Order terminal receipts by settlement, not admission or replay. Keep all unfinished intents.
        del receipts[key]
        receipts[key] = {name: record[name] for name in ("digest", "node_id", "task_id", "receipt")}
        receipts[key]["state"] = "terminal"
        terminal_keys = [saved_key for saved_key, saved in receipts.items() if saved["state"] == "terminal"]
        for expired_key in terminal_keys[:-LOCAL_EDIT_TERMINAL_RECEIPTS]:
            del receipts[expired_key]
        _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)
        return copy.deepcopy(receipt)

    def finish_local_edit(
        self, project_id: str, key: str, *, history: Dict[str, Any], node_fields: Dict[str, Any] | None = None,
        assets: Dict[str, Any] | None = None, failure: Dict[str, Any] | None = None,
        compatible: Callable[[Dict[str, Any], Dict[str, Any]], bool] | None = None,
    ) -> Dict[str, Any]:
        with self._lock:
            opened = self.canvas(project_id)
            path, receipts = self._local_edit_receipts(project_id)
            record = receipts.get(key)
            if record is None or record["state"] == "admitting":
                raise InvalidMutation("局部编辑任务未登记")
            if record["state"] == "terminal":
                return copy.deepcopy(record["receipt"])
            if record["state"] == "settling":
                return self._apply_local_edit_intent(project_id, path, receipts, key)
            submitted = record["receipt"]["history"]
            terminal = {**copy.deepcopy(submitted), **copy.deepcopy(history), "id": submitted["id"],
                        "type": NODE_TYPE_LOCAL_EDIT, "result_node_id": record["node_id"],
                        "created_at": submitted["created_at"], "createdAt": submitted["createdAt"],
                        "status": "failed" if failure is not None else "succeeded"}
            canvas = self._project_canvas_for_persistence(opened)
            base_canvas = self._local_edit_canvas_digest(canvas)
            node = self._local_edit_owned_node(canvas, record)
            applied = None
            if node is not None:
                matches = failure is None and node_fields is not None
                if matches and compatible is not None:
                    try:
                        matches = compatible(opened, copy.deepcopy(node))
                    except Exception as exc:
                        matches = False
                        logger.warning("Local edit compatibility check failed for %s (%s)", project_id, type(exc).__name__)
                self._drop_local_edit_markers(node, record["task_id"])
                if matches:
                    node.update(copy.deepcopy({name: value for name, value in node_fields.items()
                                               if name not in {"id", "type", "pending", "pendingTasks"}}))
                    applied = node
            canvas.update(revision=int(canvas.get("revision") or 0) + 1,
                          updated_at=max(_now_ms(), int(canvas.get("updated_at") or 0) + 1))
            receipt = {"history": terminal, "node": applied, "assets": copy.deepcopy(assets), "failure": copy.deepcopy(failure)}
            # Store the known terminal outcome before either projection. Recovery must never turn it into an unknown charge.
            record.update(state="settling", base_canvas=base_canvas, settled_canvas=self._local_edit_canvas_digest(canvas),
                          revision=canvas["revision"], updated_at=canvas["updated_at"], receipt=receipt)
            _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)
            return self._apply_local_edit_intent(project_id, path, receipts, key)

    def settle_unknown_local_edit(self, project_id: str, key: str, history: dict) -> None:
        completed = _now_ms()
        detail = {"code": "local_edit_submission_unknown", "submission_unknown": True,
                  "message": "服务重启后局部编辑结果不明，可能已扣费；请先核对服务商任务与用量"}
        self.finish_local_edit(project_id, key, history={
            "completed_at": completed, "runMs": max(0, completed - history["created_at"]),
            "error": detail["message"], "code": detail["code"], "submission_unknown": True,
        }, failure={"http_status": 409, "detail": detail})

    def recover_interrupted_local_edits(self, *, resume_masks: list | None = None) -> int:
        recovered = 0
        with self._lock:
            for directory in self.root.iterdir() if self.root.exists() else ():
                if not (directory / LOCAL_EDIT_RECEIPTS_NAME).is_file():
                    continue
                project_id = directory.name
                try:
                    path, receipts = self._local_edit_receipts(project_id)
                    for key in [key for key, record in receipts.items() if record["state"] == "settling"]:
                        self._apply_local_edit_intent(project_id, path, receipts, key)
                        recovered += 1
                    for key in [key for key, record in receipts.items() if record["state"] != "terminal"]:
                        record = receipts[key]
                        if record["state"] == "admitting":
                            canvas = self.canvas(project_id)
                            node = self._local_edit_owned_node(canvas, record)
                            if node is not None:
                                self._drop_local_edit_markers(node, record["task_id"])
                                self._canvases[project_id] = self._project_canvas_for_persistence(canvas)
                                self.flush(project_id)
                            del receipts[key]
                            _write_json_atomic(path, {"receipts": receipts}, keep_backup=False)
                        elif record["state"] == "running":
                            history = record["receipt"]["history"]
                            recovery = record.get("mask_recovery")
                            if (resume_masks is not None and history.get("mode") == "mask"
                                    and history.get("upstream_task_id") and isinstance(recovery, dict)):
                                # 仍持有 running 回执；网络等待必须在 Store 锁外，不阻塞服务就绪。
                                resume_masks.append((project_id, key, history, recovery))
                                continue
                            self.settle_unknown_local_edit(project_id, key, history)
                            # finish reads from disk; retain its new state if this scan also discards an admission.
                            path, receipts = self._local_edit_receipts(project_id)
                            recovered += 1
                except (ProjectStoreError, OSError, ValueError) as exc:
                    logger.warning("Local edit recovery failed for %s (%s)", project_id, type(exc).__name__)
        return recovered

    @staticmethod
    def _image_submission_history_key(record: Any) -> str:
        if (isinstance(record, dict) and record.get("type") == "online-image"
                and (record.get("task_id") or record.get("taskId")) and record.get("result_node_id")):
            return str(record.get("idempotency_key") or "").strip()
        return ""

    def _image_submission_receipt_keys(
        self, project_id: str, node_id: str, tasks: Any, *, task_id: str = "",
    ) -> set[str]:
        keys = {
            str(task.get("idempotencyKey") or "").strip()
            for task in (tasks if isinstance(tasks, list) else [])
            if isinstance(task, dict) and task.get("kind") in (None, "image")
            and (receipt_id := str(task.get("taskId") or task.get("task_id") or ""))
            and (not task_id or receipt_id == task_id)
        }
        for record in self._histories.get(project_id, []):
            if not (key := self._image_submission_history_key(record)) or record["result_node_id"] != node_id:
                continue
            if task_id:
                if str(record.get("task_id") or record.get("taskId")) != task_id:
                    continue
            elif record.get("status") not in (
                "succeeded", "partial_failed", "failed", "timeout", "cancelled", "original_deleted",
            ):
                continue
            keys.add(key)
        keys.discard("")
        return keys

    @staticmethod
    def _drop_receipted_image_submissions(node: Dict[str, Any], keys: set[str]) -> bool:
        submissions = node.get("generationSubmissions")
        if not keys or not isinstance(submissions, list):
            return False
        remaining = [entry for entry in submissions if not (
            isinstance(entry, dict) and str(entry.get("idempotencyKey") or "").strip() in keys
        )]
        if len(remaining) == len(submissions):
            return False
        if remaining:
            node["generationSubmissions"] = remaining
        else:
            node.pop("generationSubmissions", None)
        return True

    @staticmethod
    def _settle_retired_image_submissions(node: Dict[str, Any]) -> None:
        if node.get("pendingTasks"):
            return
        node["pending"] = len(node.get("generationSubmissions") or [])
        if not node["pending"]:
            # A stale node can carry busy flags even after its last marker is gone.
            node["running"] = False
            node.pop("queued", None)

    def retire_image_generation_submission(
        self, project_id: str, result_node_id: str, idempotency_key: str, task_id: str,
    ) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        node_id = str(result_node_id or "").strip()
        key = str(idempotency_key or "").strip()
        task_id = str(task_id or "").strip()
        with self._lock:
            canvas = self.open_project(project_id)["canvas"]
            node = next((item for item in canvas.get("nodes") or [] if item.get("id") == node_id), None)
            if node is None or not key or not task_id or not node.get("generationSubmissions"):
                return canvas
            if key not in self._image_submission_receipt_keys(project_id, node_id, node.get("pendingTasks"), task_id=task_id):
                return canvas
            if not self._drop_receipted_image_submissions(node, {key}):
                return canvas
            self._settle_retired_image_submissions(node)
            canvas = self._project_canvas_for_persistence(canvas)
            previous = self._canvases[project_id]
            replaced = False

            def canvas_replaced():
                nonlocal replaced
                replaced = True

            result = self._commit_generation_canvas(project_id, canvas)
            try:
                self.flush(project_id, _on_canvas_replaced=canvas_replaced)
            except BaseException:
                # A retry must not acknowledge a cleanup that never reached disk.
                if not replaced:
                    self._canvases[project_id] = previous
                    self._schedule_snapshot(project_id)
                raise
            return result

    def _capture_image_replacement_boundary(self, node: Dict[str, Any]) -> List[str]:
        boundary = []
        for item in node.get("images") or []:
            if not isinstance(item, dict):
                continue
            output_id = self._valid_output_id(item.get("output_id"))
            if not output_id:
                # Independent legacy copies are occurrences, not aliases of the same archived asset.
                output_id = item["output_id"] = f"output-{uuid.uuid4().hex}"
            boundary.append(output_id)
        return boundary

    @staticmethod
    def _image_replacement_carrier(tasks: List[Dict[str, Any]]) -> Dict[str, Any] | None:
        return next((task for task in tasks if isinstance(task, dict)
                     and isinstance(task.get("imageReplacementBoundary"), list)), None)

    @staticmethod
    def _inherit_image_replacement(target: Dict[str, Any], source: Dict[str, Any]) -> None:
        for key in ("imageReplacementBoundary", "imageReplacementRecoveryTasks"):
            if key in source:
                target[key] = source[key]

    @staticmethod
    def _image_replacement_recovery_tasks(history: List[Dict[str, Any]], node_id: str) -> Dict[str, str]:
        # #543: only a bound Browser receipt already terminal at admission is part of the old batch.
        return {record["id"]: record["task_id"] for record in history
                if isinstance(record, dict) and isinstance(record.get("id"), str) and record["id"]
                and record.get("type") == "online-image" and record.get("result_node_id") == node_id
                and isinstance(record.get("task_id"), str) and record["task_id"].startswith("project_img_")
                and str(record.get("status") or "") in {"failed", "timeout", "cancelled", "partial_failed"}
                and isinstance(record.get("image_poll"), dict)}

    def _remaining_media_tasks(self, tasks: List[Dict[str, Any]], task_id: str) -> List[Dict[str, Any]]:
        remaining = [task for task in tasks if str(task.get("taskId") or "") != task_id]
        source = self._image_replacement_carrier(tasks)
        if remaining and source is not None and self._image_replacement_carrier(remaining) is None:
            # Video/local-edit cleanup must not detach the proof from an active image peer.
            carrier = next((task for task in remaining if task.get("kind") in (None, "image")), remaining[0])
            self._inherit_image_replacement(carrier, source)
        return remaining

    def _replace_image_batch_priors(self, node: Dict[str, Any], carrier: Dict[str, Any]) -> None:
        boundary = carrier["imageReplacementBoundary"]
        if boundary:
            prior_ids = set(boundary)
            node["images"] = [item for item in node.get("images") or [] if not isinstance(item, dict)
                              or self._valid_output_id(item.get("output_id")) not in prior_ids]
            boundary.clear()
        carrier.pop("imageReplacementRecoveryTasks", None)

    def begin_media_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_record: Dict[str, Any],
        *,
        base_revision: int,
        media_kind: str = "image",
    ) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        node_id = str(result_node_id or "").strip()
        task = copy.deepcopy(task_record)
        task_id = str(task.get("taskId") or "").strip()
        if not node_id or not task_id:
            raise InvalidMutation("媒体生成任务缺少节点或任务标识")
        if media_kind not in {"image", "video"}:
            raise InvalidMutation("生成任务媒体类型不受支持")
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            if int(base_revision) != int(opened.get("revision") or 0):
                raise RevisionConflict(opened)
            canvas = self._project_canvas_for_persistence(opened)
            node = next((item for item in canvas.get("nodes") or [] if str(item.get("id") or "") == node_id), None)
            if node is None or str(node.get("type") or "") not in {"image", NODE_TYPE_IMAGE}:
                raise InvalidMutation("媒体生成任务必须绑定已保存的媒体节点")
            existing_tasks = list(node.get("pendingTasks") or [])
            retry = str(task.get("idempotencyKey") or "").startswith("retry:")
            task.pop("imageReplacementBoundary", None)
            task.pop("imageReplacementRecoveryTasks", None)
            task.pop("retrievalPriorOutputIds", None)
            task["kind"] = media_kind
            source = self._image_replacement_carrier(existing_tasks)
            tasks = self._remaining_media_tasks(existing_tasks, task_id)
            carrier = self._image_replacement_carrier(tasks)
            if carrier is None:
                carrier = task
                if source is not None:
                    self._inherit_image_replacement(carrier, source)
            if media_kind == "image":
                node.pop("_generationBatchApplied", None)
                if "imageReplacementBoundary" not in carrier:
                    # A live legacy group cannot prove which images predate its admission.
                    carrier["imageReplacementBoundary"] = [] if existing_tasks else self._capture_image_replacement_boundary(node)
                    if not existing_tasks and not retry and task_id.startswith("project_img_"):
                        if recoveries := self._image_replacement_recovery_tasks(opened.get("history") or [], node_id):
                            carrier["imageReplacementRecoveryTasks"] = recoveries
                if task_id.startswith("project_img_") and not retry and node.get("images"):
                    # #757: #738's shared boundary can be consumed or extended by a peer. Retrieval
                    # needs this task's admission snapshot, never a later registration or settlement.
                    if not existing_tasks:
                        task["retrievalPriorOutputIds"] = carrier["imageReplacementBoundary"].copy()
                    else:
                        existing = next((item for item in existing_tasks if item.get("taskId") == task_id), None)
                        task["retrievalPriorOutputIds"] = (existing.get("retrievalPriorOutputIds", []) if existing
                                                           else self._capture_image_replacement_boundary(node))
                if retry and node.get("images"):
                    # #441: an explicit retry only fills missing outputs.
                    carrier["imageReplacementBoundary"].clear()
                    carrier.pop("imageReplacementRecoveryTasks", None)
            elif not existing_tasks:
                node["_generationBatchApplied"] = False
            tasks.append(task)
            node["pendingTasks"] = tasks
            if media_kind == "image" and (key := str(task.get("idempotencyKey") or "").strip()):
                self._drop_receipted_image_submissions(node, {key})
            node["pending"] = max(len(tasks), sum(max(1, int(item.get("count") or 1)) for item in tasks))
            node["running"] = False
            node.pop("queued", None)
            result = self._commit_generation_canvas(project_id, canvas)
            _diag_emit(
                "generation.started",
                project_id=project_id,
                task_id=task_id,
                node_id=node_id,
                provider_id=str(task.get("providerId") or ""),
                model=str(task.get("model") or ""),
                prompt=str(task.get("prompt") or ""),
                media_kind=media_kind,
                state="started",
            )
            return result

    def begin_image_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_record: Dict[str, Any],
        *,
        base_revision: int,
        matches_loop_intent: Callable[[Dict[str, Any], Dict[str, Any]], bool | None] | None = None,
    ) -> Dict[str, Any]:
        if matches_loop_intent is not None:
            with self._lock:
                opened = self.open_project(project_id)["canvas"]
                revision = int(opened.get("revision") or 0)
                if base_revision > revision:
                    raise RevisionConflict(opened)
                try:
                    _, catalog = self.image_reference_snapshot(project_id, include_canvas=False)
                    match = matches_loop_intent(opened, catalog)
                    # An unprovable intent retains ordinary CAS; only a positive proof may cross revisions.
                    if match is not True and (match is not None or base_revision != revision):
                        raise RevisionConflict(opened)
                    if match is True:
                        self.check_image_reference_files(project_id, task_record["referenceAssetIds"])
                except ProjectStoreError as exc:
                    if isinstance(exc, RevisionConflict):
                        raise
                    raise RevisionConflict(opened) from exc
                if match is None:
                    for asset_id in task_record["referenceAssetIds"]:
                        self.media_record(project_id, asset_id)
                # #574: accepting proven intent and writing the task must share the CAS lock.
                return self.begin_media_generation(
                    project_id, result_node_id, task_record, base_revision=revision, media_kind="image",
                )
        return self.begin_media_generation(
            project_id, result_node_id, task_record, base_revision=base_revision, media_kind="image",
        )

    @staticmethod
    def _image_usage_history(records, node_id, task_id):
        return next((row for row in reversed(records) if isinstance(row, dict)
                     and row.get("type") == "online-image" and row.get("task_id") == task_id
                     and row.get("result_node_id") == node_id), None)

    def merge_image_generation_usage(self, project_id, node_id, task_id, receipt_history_id, candidate_index, incoming):
        """Persist one verified result observation without publishing an output or settling its slot."""
        project_id = _clean_project_id(project_id)
        if not all(isinstance(value, str) and value for value in (node_id, task_id, receipt_history_id)):
            raise InvalidMutation("原节点或生成记录已失效")
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            if opened.get("history_unavailable"):
                raise ProjectHistoryUnavailable("history.json 暂不可用，请稍后重试")
            records = self._histories[project_id]
            prior = self._image_usage_history(records, node_id, task_id)
            node = next((n for n in opened.get("nodes", []) if n.get("id") == node_id
                         and n.get("type") in {"image", NODE_TYPE_IMAGE}), None)
            if not prior or node is None or prior.get("download_restored") or self._image_result_detachment(
                    project_id, node_id, task_id, prior):
                raise InvalidMutation("原节点或生成记录已失效")
            generation = prior.get("download_generation")
            self._reject_retired_image_result(project_id, prior.get("id"), task_id, generation)
            if prior.get("id") != receipt_history_id:
                self._reject_retired_image_result(project_id, receipt_history_id, task_id, generation)
            status = prior.get("status")
            if status in {"failed", "timeout"} and prior.get("bound_image_poll") is True:
                # #682 also keeps a receipt when generation is certain but retrieval is still outstanding.
                receipt = prior.get("image_poll")
            elif status in {"running", "generated_pending_download", "download_failed"}:
                pending = next((p for p in node.get("pendingTasks", []) if p.get("taskId") == task_id), None)
                receipt = (pending or {}).get("provider_task")
            else:
                receipt = None
            if (not isinstance(receipt, dict) or receipt.get("kind") != "image-poll-v1"
                    or receipt.get("history_id") != receipt_history_id):
                raise InvalidMutation("原生图收据已失效")
            if task_id.startswith("agent_img_"):
                owner = receipt.get("agent_owner") or {}
                # recovered_generation_writer revalidates the journal before holding this guard.
                if (not all(prior.get(key) and owner.get(key) == prior[key] for key in ("op_id", "source_node_id"))
                        or task_id not in self._agent_generation_tasks.get((project_id, owner.get("op_id")), ())):
                    raise InvalidMutation("无法确认原 Agent 操作归属")
            index = str(candidate_index)
            slots = receipt.get("slots")
            slot = slots.get(index) if isinstance(slots, dict) else None
            key = (soon_h3_usage.receipt_request_key(project_id, task_id, index, slot)
                   if isinstance(slot, dict) and not (slot.get("settled") or slot.get("failure")) else None)
            fields = soon_h3_usage.merge_history_usage(None, incoming)
            row = fields.get("h3_usage_observations", {}).get(index)
            if not key or not row or row["request_key"] != key:
                raise InvalidMutation("原生图候选收据已失效")
            total = (prior.get("request_payload") or {}).get("n", 1)
            bound = soon_h3_usage.history_fields(slot.get("channel", "fal"), total)
            if (fields.get("h3_channel") != bound.get("h3_channel")
                    or fields["h3_usage_estimate"]["total_candidates"] != total):
                raise InvalidMutation("原生图用量与收据不匹配")
            bound["h3_usage_observations"][index] = row
            merged = soon_h3_usage.merge_history_usage(prior, bound)
            if merged != {key: prior[key] for key in soon_h3_usage.HISTORY_KEYS if key in prior}:
                updated = {**prior, **merged}
                self._persist_settlement_history(project_id, [updated if r is prior else r for r in records])
                opened = self.open_project(project_id)["canvas"]
            return opened

    def _commit_detached_image_result(self, project_id, canvas, task_id, record, detachment):
        history = copy.deepcopy(self._histories.get(project_id, []))
        prior = next((item for item in reversed(history)
                      if isinstance(item, dict) and item.get("task_id") == task_id), {})
        if prior and prior.get("status") not in {"running", "generated_pending_download", "download_failed"}:
            raise InvalidMutation("生成任务已结束，无法写入结果")
        merged = {**prior, **record, **detachment}
        owned = self._image_usage_history(history, record.get("result_node_id"), task_id)
        usage = soon_h3_usage.merge_history_usage(owned, record)
        soon_h3_usage.replace_history_usage(merged, usage)
        merged["outputs"] = self._merge_generation_outputs(prior.get("outputs") or [], record.get("outputs") or [])
        history = [item for item in history if not isinstance(item, dict) or item.get("task_id") != task_id]
        history.append(merged)
        self._ensure_output_occurrence_ids(canvas, history)
        self._persist_settlement_history(project_id, history[-5000:])
        soon_h3_usage.replace_history_usage(record, usage)
        return self._commit_generation_canvas(project_id, canvas)

    def _image_result_download_owner(self, project_id, node_id, task_id, history_id, generation, *, agent_recovery=False):
        self._reject_retired_image_result(project_id, history_id, task_id, generation)
        opened = self.open_project(project_id)["canvas"]
        if opened.get("history_unavailable"):
            raise ProjectHistoryUnavailable("history.json 暂不可用，请稍后重试")
        node = next((n for n in opened.get("nodes", []) if n.get("id") == node_id), None)
        pending = next((p for p in (node or {}).get("pendingTasks", [])
                        if p.get("taskId") == task_id), None)
        history = next((h for h in opened.get("history", [])
                        if h.get("id") == history_id and h.get("task_id") == task_id
                        and h.get("result_node_id") == node_id), None)
        detached = self._image_result_detachment(project_id, node_id, task_id, history)
        # Only the original Agent's recovery reader may retrieve a sidecar after terminal uncertainty.
        receipt = (history or {}).get("image_poll") or {}
        bound_agent = (agent_recovery and node is not None and not detached and history
                       and history.get("status") in {"failed", "timeout"} and history.get("submission_unknown")
                       and receipt.get("history_id") == history_id and history.get("download_generation") == generation
                       and str(task_id).startswith("agent_img_")
                       and all(history.get(key) and (receipt.get("agent_owner") or {}).get(key) == history[key]
                               for key in ("op_id", "source_node_id")))
        if bound_agent:
            return opened, history
        if (not history or history.get("status") not in {"running", "generated_pending_download", "download_failed", "original_deleted"}
                or (node is not None and not detached and (pending is None
                    or pending.get("download_generation", history.get("download_generation")) != generation))
                or ((node is None or detached) and history.get("download_generation") != generation)
                or history.get("download_generation", generation) != generation):
            raise InvalidMutation("原节点或生成记录已失效")
        return opened, history

    @staticmethod
    def _browser_image_callback_keys(project_id, node):
        if (not isinstance(node, dict) or not isinstance(node.get("id"), str)
                or node.get("type") not in ("image", NODE_TYPE_IMAGE)):
            return set()
        return {
            (project_id, node["id"], task["taskId"])
            for task in node.get("pendingTasks") or []
            if isinstance(task, dict) and task.get("kind") == "image"
            and re.fullmatch(r"project_img_[0-9a-f]{32}", str(task.get("taskId") or ""))
        }

    def _detached_image_callbacks_on_restore(self, project_id, current, replacement):
        restored = replacement.get("nodes") or []
        retained_ids = {
            node["id"] for node in restored
            if isinstance(node, dict) and isinstance(node.get("id"), str)
        }
        pending = {key for node in restored for key in self._browser_image_callback_keys(project_id, node)}
        # Restoring the same node does not preserve its callback unless that exact task is still pending.
        return {
            key: "restored_without_pending" if key[1] in retained_ids else "node_deleted"
            for node in current.get("nodes") or []
            for key in self._browser_image_callback_keys(project_id, node)
            if key not in pending
        }

    def _image_result_detachment(self, project_id, node_id, task_id, history=None):
        reason = image_result_detachment_reason(history) or self._detached_browser_image_tasks.get(
            (project_id, node_id, task_id)
        )
        if not reason:
            return {}
        return {"result_detached_reason": reason, "result_node_note": _IMAGE_RESULT_DETACHMENT_NOTES[reason]}

    def checkpoint_image_result_download(self, project_id, node_id, task_id, history, generation, download):
        project_id = _clean_project_id(project_id)
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            node = next((n for n in opened.get("nodes", []) if n.get("id") == node_id), None)
            pending = next((p for p in (node or {}).get("pendingTasks", []) if p.get("taskId") == task_id), None)
            self._reject_retired_image_result(project_id, history["id"], task_id, generation)
            prior = next((h for h in opened.get("history", []) if h.get("id") == history["id"]), None)
            detached = self._image_result_detachment(project_id, node_id, task_id, prior)
            if detached:
                # The original task can be detached before its first download checkpoint.
                if prior and (prior.get("status") not in {"running", "generated_pending_download", "download_failed"}
                              or prior.get("download_generation", generation) != generation):
                    raise InvalidMutation("原生成任务已失效")
                if any(isinstance(h, dict) and h.get("task_id") == task_id
                       and h.get("status") in {"cancelled", "failed", "timeout", "succeeded"}
                       for h in opened.get("history", [])):
                    raise InvalidMutation("原生成任务已失效")
            elif node is None:
                self._image_result_download_owner(project_id, node_id, task_id, history["id"], generation)
            elif pending is None or pending.get("download_generation", generation) != generation:
                raise InvalidMutation("原生成任务已失效")
            canvas = self._project_canvas_for_persistence(opened)
            if not detached and pending is not None:
                for n in canvas["nodes"]:
                    if n.get("id") == node_id:
                        for p in n.get("pendingTasks", []):
                            if p.get("taskId") == task_id:
                                p["download_generation"] = generation
                                p["download"] = copy.deepcopy(download)
            records = copy.deepcopy(self._histories.get(project_id, []))
            prior = next((h for h in records if h.get("id") == history["id"]), None)
            if prior and (prior.get("task_id") != task_id or prior.get("result_node_id") != node_id):
                raise InvalidMutation("原生成记录已失效")
            owned = self._image_usage_history(records, node_id, task_id)
            usage = soon_h3_usage.merge_history_usage(owned, history)
            if prior is None:
                prior = copy.deepcopy(history)
                records.append(prior)
            soon_h3_usage.replace_history_usage(prior, usage)
            # Later slots can contribute sending-copy reports and costs without changing the download owner.
            if len(history.get("cost_by_slot") or {}) > len(prior.get("cost_by_slot") or {}):
                prior.update({key: history[key] for key in ("cost_by_slot", "cost_channel", "cost") if key in history})
            for key in ("reference_preparation", "reference_note"):
                if key in history:
                    prior[key] = copy.deepcopy(history[key])
            prior.update(status="generated_pending_download", download=copy.deepcopy(download),
                         download_generation=generation)
            prior.update(detached)
            slots = prior.setdefault("result_download_slots", [])
            known_slots = {item["id"] for item in slots}
            slots.extend({key: item.get(key) for key in ("id", "index", "output_id")}
                         for item in download.get("items", []) if item["id"] not in known_slots)
            self._persist_settlement_history(project_id, records[-5000:])
            return self._commit_generation_canvas(project_id, canvas)

    def update_image_result_download(self, project_id, node_id, task_id, history_id, generation, download):
        with self._lock:
            opened, history = self._image_result_download_owner(project_id, node_id, task_id, history_id, generation)
            return self.checkpoint_image_result_download(project_id, node_id, task_id,
                {**history, "status": download["status"]}, generation, download) if download["status"] != "download_failed" else self._fail_image_result_download(
                    project_id, opened, history, task_id, download)

    def _fail_image_result_download(self, project_id, opened, history, task_id, download, *, generation_failure=None):
        canvas = self._project_canvas_for_persistence(opened)
        detached = self._image_result_detachment(project_id, history.get("result_node_id"), task_id, history)
        if not detached:
            for node in canvas["nodes"]:
                for pending in node.get("pendingTasks", []):
                    if pending.get("taskId") == task_id:
                        pending["download"] = copy.deepcopy(download)
        records = copy.deepcopy(self._histories[project_id])
        for record in records:
            if record.get("id") == history["id"]:
                usage = soon_h3_usage.merge_history_usage(record, generation_failure)
                record.update(copy.deepcopy(generation_failure or {}))
                soon_h3_usage.replace_history_usage(record, usage)
                record.update(detached, status="download_failed", download=copy.deepcopy(download),
                              error=download.get("error", ""))
        self._persist_settlement_history(project_id, records)
        return self._commit_generation_canvas(project_id, canvas)

    def prepare_image_result_download(self, project_id, node_id, task_id, history_id, generation, download):
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            node = next((n for n in opened.get("nodes", []) if n.get("id") == node_id), None)
            pending = next((p for p in (node or {}).get("pendingTasks", []) if p.get("taskId") == task_id), None)
            history = next((h for h in opened.get("history", []) if h.get("id") == history_id
                            and h.get("task_id") == task_id and h.get("result_node_id") == node_id), None)
            # History is written before the canvas snapshot; repair only that provable crash window.
            # Missing history or missing server-owned pending task may instead be a human deletion.
            if (pending is not None and not pending.get("download_generation") and history is not None
                    and history.get("status") in {"generated_pending_download", "download_failed"}
                    and (history.get("download") or {}).get("history_id") == history_id):
                self.checkpoint_image_result_download(project_id, node_id, task_id, history, generation, download)
            return self._image_result_download_owner(project_id, node_id, task_id, history_id, generation)[0]

    def image_result_download_queue_path(self, project_id, history_id):
        if not re.fullmatch(r"generation-[a-f0-9]{32}", history_id):
            raise InvalidMutation("生成记录标识无效")
        return str(self._safe_project_path(self._project_directory(project_id),
                   f"private-result-downloads/{history_id}.json"))

    def _h3_result_download_receipt_path(self, project_id, history_id, identity):
        folder = Path(self.image_result_download_queue_path(project_id, history_id)).parent
        key = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return self._safe_project_path(folder.parent, f"private-result-downloads/.h3-receipt-{key}.json")

    def save_h3_result_download_receipt(self, project_id, node_id, task_id, history_id, request_id,
                                        candidate_index, slot, urls):
        project_id = _clean_project_id(project_id)
        if (not all(isinstance(value, str) and value for value in (node_id, task_id, history_id, request_id))
                or not re.fullmatch(r"[0-7]", str(candidate_index))
                or not isinstance(slot, dict) or not isinstance(urls, dict)):
            raise InvalidMutation("原生图候选收据已失效")
        identity = dict(project_id=project_id, node_id=node_id, task_id=task_id, history_id=history_id,
                        request_id=request_id)
        with self._lock, self.result_download_io:
            self._reject_retired_image_result(project_id, history_id, task_id)
            path = self._h3_result_download_receipt_path(project_id, history_id, identity)
            # Poll receipts can retire after settlement; only the live queue lease can authorize this copy.
            _write_json_atomic(path, {**identity, "candidate_index": int(candidate_index), "slot": slot, "urls": urls},
                               keep_backup=False)

    def load_h3_result_download_receipt(self, project_id, node_id, task_id, history_id, generation, item_id,
                                        request_id):
        project_id = _clean_project_id(project_id)
        if not all(isinstance(value, str) and value for value in (node_id, task_id, history_id, generation, item_id,
                                                                  request_id)):
            raise InvalidMutation("原生图候选收据已失效")
        identity = dict(project_id=project_id, node_id=node_id, task_id=task_id, history_id=history_id,
                        request_id=request_id)
        with self._lock, self.result_download_io:
            try:
                queue = _read_json(Path(self.image_result_download_queue_path(project_id, history_id)))
                if (not self._result_queue_matches(queue, project_id, history_id)
                        or (queue["node_id"], queue["task_id"], queue["generation"]) != (node_id, task_id, generation)):
                    raise InvalidMutation("原生成记录已失效")
                selected = [item for item in queue["items"] if item["id"] == item_id]
                if len(selected) != 1 or selected[0].get("upstream_task_id") != request_id:
                    raise InvalidMutation("原结果槽身份已失效")
                item = selected[0]
                # Agent journal authorization remains with the queue caller; check its durable owner here.
                _, history = self._image_result_download_owner(project_id, node_id, task_id, history_id, generation,
                                                                agent_recovery=True)
                slots = history.get("result_download_slots", (history.get("download") or {}).get("items", []))
                if not any(public.get("id") == item_id
                           and all(public.get(key) == item.get(key) for key in ("index", "output_id")) for public in slots):
                    raise InvalidMutation("原结果槽身份已失效")
                path = self._h3_result_download_receipt_path(project_id, history_id, identity)
                receipt = _read_json(path)
            except (FileNotFoundError, ValueError) as exc:
                raise InvalidMutation("原生图候选收据已失效") from exc
            index = receipt.get("candidate_index")
            if (any(receipt.get(key) != value for key, value in identity.items())
                    or type(index) is not int or not 0 <= index < 8
                    or (item.get("candidate_index") is not None and item["candidate_index"] != index)
                    or not isinstance(receipt.get("slot"), dict) or not isinstance(receipt.get("urls"), dict)):
                raise InvalidMutation("原生图候选收据已失效")
            return {key: receipt[key] for key in ("slot", "urls", "candidate_index")}

    def image_result_download_path(self, project_id, node_id, task_id, history_id, generation, item_id, *, agent_recovery=False):
        with self._lock:
            self._image_result_download_owner(project_id, node_id, task_id, history_id, generation,
                                             agent_recovery=agent_recovery)
            history = next(h for h in self._histories[project_id] if h.get("id") == history_id)
            if (not re.fullmatch(r"[a-f0-9]{32}", item_id)
                    or item_id not in {i.get("id") for i in history.get("result_download_slots", (history.get("download") or {}).get("items", []))}):
                raise InvalidMutation("结果标识无效")
            return str(self._safe_project_path(self._project_directory(project_id), f"media/.result-{item_id}.part"))

    def import_image_result_download(self, project_id, node_id, task_id, history_id, generation, item_id, filename, mime, digest,
                                     *, agent_recovery=False):
        with self._lock:
            path = Path(self.image_result_download_path(project_id, node_id, task_id, history_id, generation, item_id,
                                                        agent_recovery=agent_recovery))
            actual = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    actual.update(chunk)
            if actual.hexdigest() != digest:
                raise InvalidMutation("结果 SHA256 校验失败")
            return self.import_media_file(project_id, path, filename, mime,
                {"type": "online_generation", "lifecycle": "transient", "sha256": digest})

    def publish_image_result_download(self, project_id, node_id, task_id, history_id, generation, outputs, download,
                                      *, generation_failure=None):
        with self._lock:
            opened, prior = self._image_result_download_owner(project_id, node_id, task_id, history_id, generation)
            metadata = {**(generation_failure or {}), "download": download, "status": download["status"]}
            detached = self._image_result_detachment(project_id, node_id, task_id, prior)
            if detached or not any(n.get("id") == node_id for n in opened["nodes"]):
                return self._commit_history_only_result_download(project_id, opened, prior, outputs, {**metadata, **detached})
            if outputs:
                self.complete_image_generation(project_id, node_id, outputs,
                    {**prior, **metadata, "outputs": outputs},
                    task_id=task_id, require_pending=True, partial=True)
            elif generation_failure:
                return self._fail_image_result_download(project_id, opened, prior, task_id, download,
                                                        generation_failure=generation_failure)
            return self.update_image_result_download(project_id, node_id, task_id, history_id, generation, download)

    @staticmethod
    def _order_image_result_download_outputs(node, record):
        # Completion arrival is not output order. Do not move any other history's occurrences.
        record["outputs"] = sorted(record.get("outputs") or [], key=lambda o: o.get("output_order", 0))
        order = {o.get("output_id"): index for index, o in enumerate(record["outputs"]) if o.get("output_id")}
        images = node.get("images") or []
        ordered = iter(sorted((o for o in images if o.get("output_id") in order),
                              key=lambda o: order[o["output_id"]]))
        node["images"] = [next(ordered) if o.get("output_id") in order else o for o in images]

    @staticmethod
    def _order_browser_partial_retry(node, history, child):
        # An original slot, not an arrival position or asset hash, owns the visual order (#641).
        key = str(child.get("idempotency_key") or "")
        if not key.startswith("retry:"):
            return
        parent = next((row for row in history if row.get("status") == "partial_failed"
                       and row.get("task_id") == key.removeprefix("retry:")
                       and row.get("result_node_id") == node.get("id")), {})
        if not parent:
            return
        order = {item["output_id"]: (item["candidate_index"], item.get("output_order") or 0)
                 for record in (parent, child) for item in record.get("outputs") or []
                 if item.get("output_id") and type(item.get("candidate_index")) is int}
        images = node.get("images") or []
        ordered = iter(sorted((item for item in images if item.get("output_id") in order),
                              key=lambda item: order[item["output_id"]]))
        node["images"] = [next(ordered) if item.get("output_id") in order else item for item in images]

    def _commit_history_only_result_download(self, project_id, opened, prior, outputs, metadata):
        # A missing node or detached task permits archival, not a new attachment.
        tombstones = {(t.get("deleted_asset_id"), t.get("deleted_output_id"))
                      for t in prior.get("deletedOutputTombstones", [])
                      if t.get("deletion_id") and t.get("history_id") == prior["id"]}
        outputs = [o for o in outputs if (o.get("asset_id"), o.get("output_id")) not in tombstones]
        for output in outputs:
            self.media_record(project_id, output["asset_id"])
        records = copy.deepcopy(self._histories[project_id])
        record = next(h for h in records if h.get("id") == prior["id"])
        usage = soon_h3_usage.merge_history_usage(record, metadata)
        record.update(copy.deepcopy(metadata))
        soon_h3_usage.replace_history_usage(record, usage)
        record["outputs"] = self._merge_generation_outputs(record.get("outputs") or [], outputs)
        record["outputs"].sort(key=lambda o: o.get("output_order", 0))
        self._persist_settlement_history(project_id, records)
        return self._commit_generation_canvas(project_id, self._project_canvas_for_persistence(opened))

    def complete_image_result_download(self, project_id, node_id, task_id, history_id, generation, outputs, history,
                                       *, layer_agent_node_id=""):
        with self._lock:
            opened, prior = self._image_result_download_owner(project_id, node_id, task_id, history_id, generation)
            merged = self._merge_generation_outputs(prior.get("outputs") or [], outputs)
            merged.sort(key=lambda item: item.get("output_order", 0))
            node = next((n for n in opened["nodes"] if n.get("id") == node_id), None)
            # Retrieval can finish without making an explicitly rejected provider slot succeed.
            failure = prior.get("failure") if prior.get("partial_generation") else None
            terminal = {"status": "failed" if failure else "succeeded", "completed_at": history["completed_at"],
                        "download": history.get("download"), "error": (failure or {}).get("message", "")}
            # A queue snapshot can predate another slot's checkpoint; it cannot override live usage.
            if (history.get("id"), history.get("task_id"), history.get("result_node_id")) == (history_id, task_id, node_id):
                terminal.update(soon_h3_usage.merge_history_usage(prior, history))
            detached = self._image_result_detachment(project_id, node_id, task_id, prior)
            if detached or node is None:
                result = self._commit_history_only_result_download(project_id, opened, prior, outputs, {**terminal, **detached})
                self._detached_browser_image_tasks.pop((project_id, node_id, task_id), None)
                return result
            # Completion owns only this history's media; keep sibling occurrences, provenance and undo identities.
            record = {**prior, **terminal, "outputs": merged}
            return self.complete_image_generation(project_id, node_id, merged, record, task_id=task_id,
                                                  require_pending=True, layer_agent_node_id=layer_agent_node_id)

    def attach_media_generation_provider_task(
        self,
        project_id: str,
        task_id: str,
        provider_task: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """把服务商侧任务标识（task_id/提交地址等）持久化到节点的 pendingTasks 条目。

        用于服务重启后按 provider task id 重新轮询（避免重复计费，#82）。
        只写元数据、不动媒体/历史；任务已结束（pendingTasks 无此 task）时返回 None。
        """
        project_id = _clean_project_id(project_id)
        task_id = str(task_id or "").strip()
        if not task_id or not isinstance(provider_task, dict) or not provider_task:
            return None
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            # Receipt checkpoints may proceed under a history lock, but must not
            # turn the read projection's temporary outage into cached canvas state (#553, #578).
            canvas = self._project_canvas_for_persistence(opened)
            found = False
            for node in canvas.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                for item in node.get("pendingTasks") or []:
                    if isinstance(item, dict) and str(item.get("taskId") or "") == task_id:
                        item["provider_task"] = copy.deepcopy(provider_task)
                        found = True
                        break
                if found:
                    break
            if not found:
                return None
            return self._commit_generation_canvas(project_id, canvas)

    def mark_video_generation_dispatching(self, project_id: str, task_id: str) -> bool:
        with self._lock:
            canvas = self._project_canvas_for_persistence(self.open_project(project_id)["canvas"])
            for node in canvas.get("nodes") or []:
                for entry in node.get("pendingTasks") or []:
                    if isinstance(entry, dict) and entry.get("taskId") == task_id and entry.get("kind") == "video":
                        # A crash after this write cannot establish that the paid POST was never sent.
                        entry["video_submission_state"] = "dispatching"
                        # This server-only marker must not invalidate a browser canvas revision.
                        self._canvases[project_id] = canvas
                        self.flush(project_id)
                        return True
            return False

    def claim_agent_video_dispatch(self, project_id, task_id, claim, *args, expected_store, expected_revision, **kwargs):
        if self is not expected_store:
            return None
        with self._lock:
            canvas = self._project_canvas_for_persistence(self.open_project(project_id)["canvas"])
            # The just-verified approval may not survive another canvas edit before the claim.
            if canvas["revision"] != expected_revision:
                return None
            for node in canvas.get("nodes") or []:
                for entry in node.get("pendingTasks") or []:
                    if (isinstance(entry, dict) and entry.get("taskId") == task_id and entry.get("kind") == "video"
                            and entry.get("video_submission_state") == "registered"
                            and (entry.get("requestPayload") or {}).get("agent_video_owner")):
                        # Arm the reservation before the ledger claim. The claim is the paid boundary;
                        # the Store lock orders it against cancellation, even if the process dies here.
                        entry["video_submission_state"] = "agent_dispatch_armed"
                        self._canvases[project_id] = canvas
                        self.flush(project_id)
                        return claim(*args, **kwargs)
            return None

    def checkpoint_recovered_video_batch(
        self, project_id: str, task_id: str, history_id: str, batch: Dict[str, Any],
    ) -> Dict[str, Any]:
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            if opened.get("history_unavailable"):
                raise ProjectHistoryUnavailable("history.json 暂不可用，请稍后重试")
            history = copy.deepcopy(opened.get("history") or [])
            for record in history:
                if (record.get("id") == history_id and record.get("task_id") == task_id
                        and record.get("video_poll")):
                    record["video_poll"]["provider_task"] = copy.deepcopy(batch)
                    self._persist_settlement_history(project_id, history)
                    return self._commit_generation_canvas(project_id, self._project_canvas_for_persistence(opened))
            raise InvalidMutation("原视频收据已结清")

    def end_accepted_video_poll(
        self, project_id: str, result_node_id: str, task_id: str, history_record: Dict[str, Any],
        *, build_receipt: Callable[[Dict[str, Any]], Dict[str, Any] | None],
        when_unaccepted: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> Dict[str, Any]:
        with self._lock:
            canvas = self.open_project(project_id)["canvas"]
            node = next((item for item in canvas.get("nodes") or [] if item.get("id") == result_node_id), None)
            pending = next((item for item in (node or {}).get("pendingTasks") or []
                            if isinstance(item, dict) and item.get("taskId") == task_id
                            and item.get("kind") == "video"), None)
            if pending is None:
                raise InvalidMutation("视频任务已结束，无法停止本地取回")
            receipt = build_receipt(pending)
            record = {**history_record, "video_poll": receipt} if receipt is not None else when_unaccepted(pending)
            # Cancel owns the same CAS as completion, including sibling media already archived.
            if receipt is not None:
                from app.services.video_batch_receipts import (
                    is_video_batch, published_video_batch, video_batch_unpublished,
                )
                batch = receipt["provider_task"]
                if is_video_batch(batch) and (outputs := video_batch_unpublished(batch)):
                    record["video_poll"] = {**receipt, "provider_task": published_video_batch(batch)}
                    record["outputs"] = copy.deepcopy(outputs)
                    if not record.get("can_recover"):
                        record.pop("video_poll")
                    return self.complete_media_generation(
                        project_id, result_node_id, outputs, record, media_kind="video",
                        task_id=task_id, require_pending=True,
                    )
                if is_video_batch(batch) and not record.get("can_recover"):
                    record.pop("video_poll")
            return self._end_media_generation(project_id, result_node_id, task_id, record, require_pending=True)

    def settle_failed_video_poll(
        self, project_id: str, history_id: str, error: str, *, outcome: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            if opened.get("history_unavailable"):
                raise ProjectHistoryUnavailable("history.json 暂不可用，请稍后重试")
            history = copy.deepcopy(opened.get("history", []))
            for record in history:
                if record.get("id") == history_id and record.get("video_poll"):
                    for key in ("video_poll", "bound_video_poll", "submission_unknown", "can_recover", "code", "status_code"):
                        record.pop(key, None)
                    record.update(outcome or {}, error=error)
                    self._persist_settlement_history(project_id, history)
                    return self._commit_generation_canvas(project_id, self._project_canvas_for_persistence(opened))
            raise InvalidMutation("原视频收据已结清")

    def _end_media_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_id: str,
        history_record: Dict[str, Any],
        *,
        require_pending: bool,
    ) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        node_id = str(result_node_id or "").strip()
        clean_task_id = str(task_id or "").strip()
        clean_history = copy.deepcopy(history_record)
        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            canvas = self._project_canvas_for_persistence(opened)
            node = next((item for item in canvas.get("nodes") or [] if str(item.get("id") or "") == node_id), None)
            history = copy.deepcopy(self._history_for_update(project_id))
            self._reject_retired_image_result(project_id, clean_history.get("id"), clean_task_id,
                                              clean_history.get("download_generation"))
            detached_key = (project_id, node_id, clean_task_id)
            if require_pending and detached_key in self._detached_browser_image_tasks:
                detachment = self._image_result_detachment(*detached_key)
                result = self._commit_detached_image_result(project_id, canvas, clean_task_id, clean_history, detachment)
                soon_h3_usage.replace_history_usage(history_record, soon_h3_usage.merge_history_usage(None, clean_history))
                self._detached_browser_image_tasks.pop(detached_key, None)
                return result
            if run_id := _generation_history_run_id(clean_history, (node or {}).get("pendingTasks") or [], clean_task_id):
                clean_history["run_id"] = history_record["run_id"] = run_id
            owned_usage = self._image_usage_history(history, node_id, clean_task_id)
            usage = soon_h3_usage.merge_history_usage(owned_usage, clean_history)
            replaced_prior_id = ""
            if require_pending:
                prior = next(
                    (
                        item for item in history
                        if str(item.get("task_id") or item.get("taskId") or "") == clean_task_id
                    ),
                    None,
                )
                pending_ids = {
                    str(item.get("taskId") or "")
                    for item in (node or {}).get("pendingTasks") or []
                    if isinstance(item, dict)
                }
                if prior is not None:
                    prior_status = str(prior.get("status") or "")
                    new_status = str(clean_history.get("status") or "")
                    merged_terminal = None
                    if prior_status in {"running", "generated_pending_download", "download_failed"} and new_status in {"failed", "timeout", "cancelled"}:
                        # #83/#79：终态替换进度记录，但必须保留已归档的 partial 输出以便取回。
                        merged_terminal = copy.deepcopy(prior)
                        for key, value in clean_history.items():
                            if key != "outputs":
                                merged_terminal[key] = copy.deepcopy(value)
                        merged_terminal["outputs"] = self._merge_generation_outputs(
                            merged_terminal.get("outputs") or [],
                            clean_history.get("outputs") or [],
                        )
                        replaced_prior_id = str(prior.get("id") or "")
                    elif prior_status != new_status:
                        raise InvalidMutation("生成任务已结束，无法写入另一个终态")
                    if clean_task_id not in pending_ids:
                        result = copy.deepcopy(opened)
                        result["history"] = history
                        soon_h3_usage.replace_history_usage(history_record, soon_h3_usage.merge_history_usage(None, owned_usage))
                        return result
                    if merged_terminal is not None:
                        clean_history = merged_terminal
                    else:
                        clean_history = copy.deepcopy(prior)
                elif clean_task_id not in pending_ids:
                    raise InvalidMutation("生成任务已结束，无法写入终态")
            if node is not None:
                pending = node.get("pendingTasks") or []
                if clean_history.get("status") in ("failed", "timeout"):
                    owner = next((item for item in pending if item.get("taskId") == clean_task_id), None)
                    if priors := (owner or {}).get("retrievalPriorOutputIds"):
                        clean_history["retrieval_prior_output_ids"] = priors
                tasks = self._remaining_media_tasks(pending, clean_task_id)
                if tasks:
                    node["pendingTasks"] = tasks
                    node["pending"] = max(len(tasks), sum(max(1, int(item.get("count") or 1)) for item in tasks))
                else:
                    node.pop("pendingTasks", None)
                    node["pending"] = 0
                    node.pop("_generationBatchApplied", None)
                node["running"] = False
                node.pop("queued", None)
            history_id = str(clean_history.get("id") or "") if isinstance(clean_history, dict) else ""
            replace_ids = {value for value in (history_id, replaced_prior_id) if value}
            if replace_ids:
                history = [item for item in history if str(item.get("id") or "") not in replace_ids]
            soon_h3_usage.replace_history_usage(clean_history, usage)
            history.append(clean_history)
            # 取回的输出也必须有稳定身份，才能在历史抽屉独立删除。
            self._ensure_output_occurrence_ids(canvas, history)
            self._persist_settlement_history(project_id, history[-5000:])
            soon_h3_usage.replace_history_usage(history_record, usage)
            result = self._commit_generation_canvas(project_id, canvas)
            status = str(clean_history.get("status") or "") if isinstance(clean_history, dict) else ""
            _diag_emit(
                "generation.succeeded" if status == "succeeded" else "generation.failed",
                project_id=project_id,
                task_id=clean_task_id,
                node_id=node_id,
                provider_id=_generation_diagnostic_provider(clean_history),
                state=status or "failed",
            )
            return result

    def fail_media_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_id: str,
        history_record: Dict[str, Any],
        *,
        require_pending: bool = False,
    ) -> Dict[str, Any]:
        return self._end_media_generation(
            project_id,
            result_node_id,
            task_id,
            history_record,
            require_pending=require_pending,
        )

    def cancel_media_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_id: str,
        history_record: Dict[str, Any],
    ) -> Dict[str, Any]:
        clean_history = copy.deepcopy(history_record)
        clean_history["status"] = "cancelled"
        return self._end_media_generation(
            project_id,
            result_node_id,
            task_id,
            clean_history,
            require_pending=True,
        )

    def fail_image_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_id: str,
        history_record: Dict[str, Any],
        *,
        require_pending: bool = False,
        images: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        if images:
            # A failed paid batch can still own valid outputs. Keep node and history
            # linked by the same occurrence IDs in the terminal journal mutation.
            return self.complete_image_generation(
                project_id, result_node_id, images, history_record,
                task_id=task_id, require_pending=require_pending,
            )
        return self.fail_media_generation(
            project_id,
            result_node_id,
            task_id,
            history_record,
            require_pending=require_pending,
        )

    def cancel_image_generation(
        self,
        project_id: str,
        result_node_id: str,
        task_id: str,
        history_record: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Cancel one pending image task without touching overlapping tasks."""
        return self.cancel_media_generation(project_id, result_node_id, task_id, history_record)

    def _commit_generation_canvas(self, project_id: str, canvas: Dict[str, Any]) -> Dict[str, Any]:
        canvas["revision"] = int(canvas.get("revision") or 0) + 1
        canvas["updated_at"] = max(_now_ms(), int(canvas.get("updated_at") or 0) + 1)
        self._canvases[project_id] = canvas
        self._schedule_snapshot(project_id)
        result = copy.deepcopy(canvas)
        result["history"] = copy.deepcopy(self._histories.get(project_id, []))
        return result

    def _persist_history(self, project_id: str) -> None:
        """立即把内存中的生成历史写盘，不依赖前端后续 flush 触发。

        生成任务在服务端完成/失败时即落盘，前端即使未保存、进程重启也不会丢成功记录。
        """
        project_id = _clean_project_id(project_id)
        history = self._history_for_update(project_id)
        try:
            _write_auxiliary_document(self.root / project_id / "history.json", "records", history, list)
        except ProjectDocumentUnavailable as exc:
            raise ProjectHistoryUnavailable(str(exc)) from exc

    def _persist_settlement_history(self, project_id: str, history: List[Dict[str, Any]]) -> None:
        previous = self._history_for_update(project_id)
        self._histories[project_id] = history
        try:
            self._persist_history(project_id)
        except ProjectHistoryUnavailable:
            # A lock after validation must not publish an uncommitted terminal in memory.
            self._histories[project_id] = previous
            raise

    def _readable_output_name(self, project_id: str, canvas: Dict[str, Any], asset_id: str) -> str:
        """给一个 asset_id 找可读名字：先媒体记录（生成时保存的文件名），再引用它的画布节点。

        找不到就返回空串，让前端按自己的顺序回退到素材 ID，不编造名字。
        """
        candidates: List[str] = []
        try:
            candidates.append(str(self.media_record(project_id, asset_id).get("name") or ""))
        except ProjectStoreError:
            pass
        for node in canvas.get("nodes") or []:
            if isinstance(node, dict) and asset_id in self._collect_asset_ids(node):
                candidates.append(str(node.get("alias") or node.get("name") or ""))
        for candidate in candidates:
            cleaned = str(candidate or "").strip()
            if not cleaned or _BARE_ASSET_ID_RE.match(Path(cleaned).stem):
                continue
            return cleaned[:160]
        return ""

    def backfill_history_output_names(
        self,
        *,
        project_id: str | None = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """一次性回填：给老生成历史里的 outputs 补上可读 name（#224 存量数据）。

        改动前写入的 outputs 只有 {asset_id, kind}，名字其实在媒体记录里存着。
        只补没有 name 的项，已有名字一律不动，所以第二次跑是空操作（幂等）。
        持久化画布不包含 history；回填必须在 store 内部改 _histories，
        再走 _persist_history，不能直接编辑 data 下的 JSON。
        """
        summary = {
            "projects_scanned": 0,
            "projects_changed": 0,
            "records_scanned": 0,
            "outputs_total": 0,
            "outputs_named": 0,
            "outputs_unresolved": 0,
            "changed_projects": [],
            "dry_run": bool(dry_run),
        }
        with self._lock:
            if project_id is None:
                project_ids = [str(item.get("id") or "") for item in self.list_projects()]
            else:
                project_ids = [_clean_project_id(project_id)]
            for current_project_id in project_ids:
                if not current_project_id:
                    continue
                summary["projects_scanned"] += 1
                try:
                    canvas = self.open_project(current_project_id)["canvas"]
                except ProjectNotFound:
                    continue
                history = copy.deepcopy(
                    self._histories.get(current_project_id) or self._load_history(current_project_id)
                )
                changed = False
                for record in history:
                    if not isinstance(record, dict):
                        continue
                    summary["records_scanned"] += 1
                    for entry in record.get("outputs") or []:
                        if not isinstance(entry, dict):
                            continue
                        summary["outputs_total"] += 1
                        if str(entry.get("name") or "").strip():
                            continue
                        asset_id = str(entry.get("asset_id") or "").strip()
                        if not asset_id:
                            continue
                        name = self._readable_output_name(current_project_id, canvas, asset_id)
                        if not name:
                            summary["outputs_unresolved"] += 1
                            continue
                        entry["name"] = name
                        summary["outputs_named"] += 1
                        changed = True
                if changed and not dry_run:
                    self._histories[current_project_id] = history
                    self._persist_history(current_project_id)
                    summary["projects_changed"] += 1
                if changed:
                    # 预演时也要知道是哪个项目会变，运维脚本才能先备份再写。
                    summary["changed_projects"].append(current_project_id)
        return summary

    def _write_browser_image_outputs(self, node, owner, prior_record, media, *, partial):
        publication = owner.setdefault("imageOutputPublication", {})
        images = list(node.get("images") or [])
        live_ids = {self._valid_output_id(item.get("output_id")) for item in images if isinstance(item, dict)}
        written_ids = set(publication.get("outputIds") or [])
        legacy_assets = self._collect_asset_ids(prior_record.get("outputs") or [])
        explicit_assets = {item.get("asset_id") for item in media if self._valid_output_id(item.get("output_id"))}
        for image in images:
            if isinstance(image, dict) and image.get("asset_id") in explicit_assets and not self._valid_output_id(image.get("output_id")):
                # Do not let legacy asset-based repair assign this new occurrence's ID to an old image.
                image["output_id"] = f"output-{uuid.uuid4().hex}"
        for item in media:
            output_id = self._valid_output_id(item.get("output_id"))
            asset_id = str(item.get("asset_id") or "")
            if output_id:
                # History alone is not proof of a node write. Retry unpublished archives, not removed occurrences.
                already_written = output_id in live_ids or output_id in written_ids
                written_ids.add(output_id)
                if already_written:
                    continue
                live_ids.add(output_id)
            elif asset_id and asset_id in legacy_assets:
                continue
            legacy_assets.add(asset_id)
            images.append(item)
        node["images"] = images
        if partial:
            publication["outputIds"] = sorted(written_ids)

    @staticmethod
    def _group_image_layers(nodes, node, title, record, agent_node_id):
        # #721: match occurrences, not asset hashes. Equal transparent layers must remain editable separately.
        outputs = record["outputs"]
        by_id = {o["output_id"]: o for o in outputs}
        layers = {item["output_id"]: item for item in node["images"] if item.get("output_id") in by_id}
        if len(layers) != len(outputs):
            raise InvalidMutation("拆分图层与生成记录不匹配")
        node["images"] = [item for item in node["images"] if item.get("output_id") not in layers]
        # A concurrent edit or pending peer owns the placeholder now; keep it outside the group.
        reuse = not node["images"] and not node.get("pendingTasks") and not any(
            g.get("type") == NODE_TYPE_GROUP and node["id"] in (g.get("items") or []) for g in nodes
        )
        x, y = round(node.get("x") or 0), round(node.get("y") or 0)
        if not reuse:
            node["title"] = title
            x += 360
        params = record["request_payload"]["image_parameters"]
        objects = (params.get("matting") or {}).get("objects")
        requested = len(objects) if objects else params["layer_split"]["count"]
        owner = {}
        if agent_node_id:
            # 只有本次提交上下文或恢复时的操作日志能证明归属，不能从历史或占位节点推断。
            from app.services.agent_node_state import ownership_fields
            owner = ownership_fields(agent_node_id)
        group = {
            **owner,
            "id": f"group-{uuid.uuid4().hex}", "type": NODE_TYPE_GROUP, "title": title or "图层拆分",
            "x": x - 24, "y": y - 56, "images": [], "items": [], "created_at": _now_ms(),
            "layerSplit": {**({"kind": "matting"} if objects else {}), "requested": requested, "returned": len(outputs),
                           "recovered": bool(record.get("recovered_via"))},
        }
        for index, output in enumerate(outputs):
            image = layers[output["output_id"]]
            if index == 0 and reuse:
                member = node
            else:
                member = {**owner, "id": f"image-{uuid.uuid4().hex}", "type": NODE_TYPE_IMAGE, "created_at": _now_ms()}
                nodes.append(member)
            width = max(48, min(160, round(200 * image["natural_w"] / image["natural_h"])))
            height = max(48, min(200, round(160 * image["natural_h"] / image["natural_w"])))
            member.update(title=image["name"], images=[image], outputKind="image", scale=1,
                          x=x + index * 12, y=y, w=width, h=height)
            y += height + 36
            group["items"].append(member["id"])
            output["layer_node_id"] = member["id"]
        group.update(w=max(300, 208 + (len(outputs) - 1) * 12), h=y - group["y"] - 12)
        record["layer_group_id"] = group["id"]
        nodes.append(group)

    def complete_media_generation(
        self,
        project_id: str,
        result_node_id: str,
        media: List[Dict[str, Any]],
        history_record: Dict[str, Any],
        *,
        media_kind: str = "image",
        task_id: str = "",
        require_pending: bool = False,
        partial: bool = False,
        append_recovered: bool = False,
        layer_agent_node_id: str = "",
    ) -> Dict[str, Any]:
        """Atomically attach generated project originals to a visible node and history.

        Online tasks finish independently of the browser's save cadence, so this
        mutation intentionally operates on the latest server revision instead of
        accepting a stale browser revision.  Existing node metadata is retained.
        """
        project_id = _clean_project_id(project_id)
        node_id = str(result_node_id or "").strip()
        if not node_id:
            raise InvalidMutation("生成结果缺少画布节点标识")
        clean_media = copy.deepcopy(media)
        clean_history = copy.deepcopy(history_record)
        # #543: bound retrieval merges into the original row, so there is no separate failure to retire.
        legacy_retrieval = (media_kind == "image" and not append_recovered and clean_history.get("recovered")
                            and clean_history.get("status") == "succeeded" and bool(clean_history.get("upstream_task_id")))
        # #543: an explicit null retires the bound receipt in the same commit as the last output.
        retire_image_poll = append_recovered and media_kind == "image" and (
            "image_poll" in clean_history and clean_history["image_poll"] is None
        )
        if retire_image_poll:
            clean_history.pop("image_poll")
        retire_video_poll = append_recovered and media_kind == "video" and (
            "video_poll" in clean_history and clean_history["video_poll"] is None
        )
        if retire_video_poll:
            clean_history.pop("video_poll")
        if media_kind not in {"image", "video"}:
            raise InvalidMutation("生成结果媒体类型不受支持")
        if not clean_media:
            raise InvalidMutation("生成结果没有项目媒体原件")
        if self._contains_external_media_reference(clean_media) or self._contains_external_media_reference(clean_history):
            raise InvalidMutation("生成结果只能引用项目媒体资源 ID")

        with self._lock:
            opened = self.open_project(project_id)["canvas"]
            if opened.get("history_unavailable"):
                raise ProjectHistoryUnavailable("history.json 暂不可用，请稍后重试")
            history_id = str(clean_history.get("id") or "")
            if media_kind == "image":
                self._reject_retired_image_result(project_id, history_id, task_id, clean_history.get("download_generation"))
            prior_record = next((
                record for record in opened.get("history") or []
                if isinstance(record, dict) and history_id and str(record.get("id") or "") == history_id
            ), {})
            if retire_video_poll and not prior_record.get("video_poll"):
                raise InvalidMutation("原视频收据已结清，不能再次取回")
            # #491: callbacks replay a task's archived outputs, not a new user
            # occurrence. Only this history's deletion identities suppress them;
            # the same original in another history or an independent copy survives.
            deleted_callback_outputs = {
                (str(item.get("deleted_asset_id") or ""), self._valid_output_id(item.get("deleted_output_id")))
                for item in prior_record.get("deletedOutputTombstones") or []
                if isinstance(item, dict) and item.get("deletion_id")
                and str(item.get("history_id") or "") == history_id
                and self._valid_output_id(item.get("deleted_output_id"))
            }

            # Known identities match exactly; only legacy callbacks need the
            # conservative per-history asset fallback to avoid reviving deletions.
            def retained_output(item: Any) -> bool:
                if not isinstance(item, dict):
                    return True
                return not any(
                    str(item.get("asset_id") or "") == asset_id
                    and (not self._valid_output_id(item.get("output_id"))
                         or self._valid_output_id(item.get("output_id")) == output_id)
                    for asset_id, output_id in deleted_callback_outputs
                )

            clean_media = [item for item in clean_media if retained_output(item)]
            if isinstance(clean_history.get("outputs"), list):
                clean_history["outputs"] = [item for item in clean_history["outputs"] if retained_output(item)]
            # Deleted media may already be in trash; validate only retained outputs.
            generated_asset_ids = self._collect_asset_ids(clean_media)
            history_asset_ids = self._collect_asset_ids(clean_history) - generated_asset_ids
            # SVG 附件跟随预览保留，但不能让普通文件通过主图的媒体类型检查。
            attachments = set()
            if media_kind == "image":
                for item in clean_media:
                    if isinstance(item, dict) and isinstance(item.get("svg_attachment"), dict):
                        attachment = item["svg_attachment"]
                        if attachment.get("name") == "layers.svg" and isinstance(attachment.get("asset_id"), str):
                            attachments.add(attachment["asset_id"])
                attachments.difference_update(item.get("asset_id") for item in clean_media if isinstance(item, dict))
            for asset_id in generated_asset_ids:
                try:
                    record = self.media_record(project_id, asset_id)
                except ProjectStoreError as exc:
                    raise InvalidMutation(f"项目媒体不存在: {asset_id}") from exc
                if asset_id in attachments and record.get("kind") == "file" and record.get("mime_type") == "application/octet-stream":
                    continue
                if record.get("kind") != media_kind:
                    raise InvalidMutation(f"生成结果媒体类型不是 {media_kind}")
            for asset_id in history_asset_ids:
                try:
                    self.media_record(project_id, asset_id)
                except ProjectStoreError as exc:
                    raise InvalidMutation(f"项目媒体不存在: {asset_id}") from exc
            canvas = self._project_canvas_for_persistence(opened)
            nodes = canvas.setdefault("nodes", [])
            node = next((item for item in nodes if str(item.get("id") or "") == node_id), None)
            detached_key = (project_id, node_id, task_id)
            if (media_kind == "image" and require_pending and not append_recovered
                    and detached_key in self._detached_browser_image_tasks):
                clean_history["outputs"] = clean_history.get("outputs") or clean_media
                detachment = self._image_result_detachment(*detached_key)
                result = self._commit_detached_image_result(project_id, canvas, task_id, clean_history, detachment)
                soon_h3_usage.replace_history_usage(history_record, soon_h3_usage.merge_history_usage(None, clean_history))
                self._set_generated_media_lifecycle(project_id, generated_asset_ids, "succeeded")
                if not partial:
                    self._detached_browser_image_tasks.pop(detached_key, None)
                return result
            if node is not None and str(node.get("type") or "") not in {"image", NODE_TYPE_IMAGE}:
                raise InvalidMutation("生成结果只能写入图片节点")
            if node is None and append_recovered:
                raise InvalidMutation("原结果节点已删除，不能写回取回的媒体")
            if node is None:
                node = {
                    "id": node_id,
                    "type": NODE_TYPE_IMAGE,
                    "x": 0,
                    "y": 0,
                    "created_at": _now_ms(),
                }
                nodes.append(node)
            pending_tasks = list(node.get("pendingTasks") or [])
            completed_task_id = str(task_id or clean_history.get("task_id") or clean_history.get("taskId") or "").strip()
            if not completed_task_id and len(pending_tasks) == 1:
                completed_task_id = str(pending_tasks[0].get("taskId") or "").strip()
            if run_id := _generation_history_run_id(clean_history, pending_tasks, completed_task_id):
                clean_history["run_id"] = history_record["run_id"] = run_id
            owner = next((task for task in pending_tasks if isinstance(task, dict)
                          and str(task.get("taskId") or "") == completed_task_id), None)
            if require_pending and owner is None:
                raise InvalidMutation("生成任务已结束，无法写入结果")
            carrier = self._image_replacement_carrier(pending_tasks)
            image_group = carrier is not None or any(
                task.get("kind") != "video" for task in pending_tasks if isinstance(task, dict)
            )
            if (carrier is not None and owner is not None and not partial and not append_recovered and clean_media
                    and not _image_retry_preserves_recovered_outputs(node, opened.get("history") or [], completed_task_id)):
                self._replace_image_batch_priors(node, carrier)
            recovery_tasks = (carrier or {}).get("imageReplacementRecoveryTasks")
            recovered_prior = (append_recovered and media_kind == "image" and isinstance(recovery_tasks, dict)
                               and completed_task_id and recovery_tasks.get(history_id) == completed_task_id
                               and prior_record.get("task_id") == completed_task_id
                               and prior_record.get("result_node_id") == node_id)
            browser_owner = owner if (media_kind == "image" and not append_recovered
                                      and completed_task_id.startswith("project_img_")) else None
            merge_ledger = set(self._generation_written_assets.get(history_id, ())) if history_id and browser_owner is None else None

            def remember_output(item: Dict[str, Any]) -> None:
                if merge_ledger is None:
                    return
                if asset_id := str(item.get("asset_id") or "").strip():
                    merge_ledger.add(("asset", asset_id))
                if output_id := self._valid_output_id(item.get("output_id")):
                    merge_ledger.add(("output", output_id))

            if browser_owner is not None:
                self._write_browser_image_outputs(node, browser_owner, prior_record, clean_media, partial=partial)
            else:
                # The durable history owns replay deduplication across restarts for legacy writers.
                for item in prior_record.get("outputs") or []:
                    if isinstance(item, dict):
                        remember_output(item)
                # Only video-only batches use the legacy flag; a mixed group has the image occurrence fence.
                legacy_video_batch = media_kind == "video" and not image_group and (
                    bool(pending_tasks) or "_generationBatchApplied" in node
                )
                should_append = append_recovered or partial or image_group or (
                    legacy_video_batch and bool(node.get("_generationBatchApplied"))
                )
                if not should_append and media_kind == "image" and owner is None and completed_task_id:
                    # #747: a late write has no pending carrier, so no #738 boundary; durable history decides.
                    should_append = _late_image_write_keeps_live_outputs(
                        node, opened.get("history") or [], completed_task_id, clean_history,
                    )
                if should_append:
                    if legacy_retrieval:
                        # #757: a manually placed copy must not inherit the recovery's output_id
                        # when legacy history alignment sees identical bytes on this node.
                        self._capture_image_replacement_boundary(node)
                    merged_media = copy.deepcopy(node.get("images") or [])
                    for item in clean_media:
                        output_id = self._valid_output_id(item.get("output_id"))
                        key = ("output", output_id) if output_id else ("asset", str(item.get("asset_id") or "").strip())
                        if merge_ledger is not None and key[1] and key in merge_ledger:
                            continue
                        merged_media.append(copy.deepcopy(item))
                        if recovered_prior and output_id:
                            # The original remains in history; only this newly attached occurrence can be replaced.
                            carrier["imageReplacementBoundary"].append(output_id)
                        remember_output(item)
                    node["images"] = merged_media
                else:
                    node["images"] = clean_media
                    if legacy_video_batch:
                        node["_generationBatchApplied"] = True
                    for item in clean_media:
                        remember_output(item)
            result_count = len(node.get("images") or [])
            original_title = node.get("title")
            node["title"] = (
                "Videos" if result_count > 1 else "Video"
            ) if media_kind == "video" else ("Group" if result_count > 1 else "Image")
            node["outputKind"] = media_kind
            # Regeneration supersedes producer-only state, but occurrence undo
            # identities must outlive callbacks and unrelated later generations.
            for key in ("needsRegeneration", "generationState", "resultDeleted"):
                node.pop(key, None)
            occurrence_tombstones = [
                item for item in node.get("deletedOutputTombstones") or []
                if isinstance(item, dict) and item.get("deletion_id")
                and self._valid_output_id(item.get("deleted_output_id"))
            ]
            if occurrence_tombstones:
                node["deletedOutputTombstones"] = occurrence_tombstones
            else:
                node.pop("deletedOutputTombstones", None)
            node["running"] = False
            node.pop("queued", None)
            if partial:
                # partial 不是任务终态，必须保留剩余占位和进度。
                node["pendingTasks"] = list(pending_tasks)
                node["pending"] = max(
                    len(pending_tasks),
                    sum(max(1, int(item.get("count") or 1)) for item in pending_tasks),
                )
            else:
                remaining_tasks = self._remaining_media_tasks(pending_tasks, completed_task_id)
                if remaining_tasks:
                    node["pendingTasks"] = remaining_tasks
                    node["pending"] = max(
                        len(remaining_tasks),
                        sum(max(1, int(item.get("count") or 1)) for item in remaining_tasks),
                    )
                else:
                    node.pop("pendingTasks", None)
                    node["pending"] = 0
                    node.pop("_generationBatchApplied", None)
            history = copy.deepcopy(self._histories.get(project_id, []))
            if legacy_retrieval and completed_task_id:
                # #758: the success row is deletable. Retire its source in the same history write,
                # without rejecting a parallel retrieval already in flight (#747).
                for row in history:
                    if (isinstance(row, dict) and row.get("task_id") == completed_task_id
                            and row.get("result_node_id") == node_id and row.get("status") in ("failed", "timeout")
                            and str(row.get("upstream_task_id") or "").strip() == clean_history["upstream_task_id"]):
                        row["upstream_retrieved"] = True
            owned_usage = self._image_usage_history(history, node_id, completed_task_id) if media_kind == "image" else None
            usage = soon_h3_usage.merge_history_usage(owned_usage, clean_history) if media_kind == "image" else {}
            soon_h3_usage.replace_history_usage(clean_history, usage)
            # #83：同记录的 partial 与 final 累加合并，历史与节点不能丢失已写回的输出。
            if history_id:
                existing_index = next(
                    (
                        index
                        for index, item in enumerate(history)
                        if isinstance(item, dict) and str(item.get("id") or "") == history_id
                    ),
                    None,
                )
                if existing_index is None:
                    history.append(clean_history)
                else:
                    merged_record = copy.deepcopy(history[existing_index])
                    for key, value in clean_history.items():
                        if key != "outputs":
                            merged_record[key] = copy.deepcopy(value)
                    soon_h3_usage.replace_history_usage(merged_record, usage)
                    if retire_image_poll:
                        merged_record.pop("image_poll", None)
                    if retire_video_poll:
                        for key in ("video_poll", "bound_video_poll", "submission_unknown", "can_recover", "code", "status_code"):
                            if key not in clean_history:
                                merged_record.pop(key, None)
                    merged_record["outputs"] = self._merge_generation_outputs(
                        merged_record.get("outputs") or [],
                        clean_history.get("outputs") or [],
                    )
                    if merged_record["outputs"]:
                        merged_record.pop("originalDeleted", None)
                    if append_recovered and media_kind == "video":
                        from app.services.video_batch_receipts import is_video_batch
                        receipt = (prior_record.get("video_poll") or {}).get("provider_task")
                        if is_video_batch(receipt):
                            # Only reorder this batch's occurrences, not independent node media.
                            merged_record["outputs"].sort(key=lambda item: item["output_order"])
                            order = {item["output_id"]: index for index, item in enumerate(merged_record["outputs"])}
                            images = node.get("images") or []
                            ordered = iter(sorted(
                                (item for item in images if item.get("output_id") in order),
                                key=lambda item: order[item["output_id"]],
                            ))
                            node["images"] = [next(ordered) if item.get("output_id") in order else item for item in images]
                    history[existing_index] = merged_record
            else:
                history.append(clean_history)
            history = history[-5000:]
            self._ensure_output_occurrence_ids(canvas, history)
            if media_kind == "image":
                current_record = next((r for r in history if r.get("id") == history_id), {})
                if current_record.get("result_download_slots"):
                    self._order_image_result_download_outputs(node, current_record)
                self._order_browser_partial_retry(node, history, current_record)
                if (not partial and current_record.get("status") == "succeeded" and clean_media
                        and all("layer_index" in image for image in clean_media)
                        and (current_record.get("request_payload") or {}).get("image_parameters")):
                    self._group_image_layers(nodes, node, original_title, current_record, layer_agent_node_id)
            self._persist_settlement_history(project_id, history)
            soon_h3_usage.replace_history_usage(history_record, usage)
            # 去重账本不能随已删除的历史无限增长。
            live_ids = {str(item.get("id") or "") for item in history}
            if merge_ledger is not None:
                self._generation_written_assets[history_id] = merge_ledger
            self._generation_written_assets = {
                key: value for key, value in self._generation_written_assets.items() if key in live_ids
            }
            # #83：响应必须带稳定输出身份；partial 合并可能改变顺序，不能按索引回填。
            if history_id and isinstance(history_record, dict):
                # Task responses reuse this record; they must not publish the
                # filtered outputs again after the Store accepted the deletion.
                if deleted_callback_outputs:
                    history_record["outputs"] = copy.deepcopy(clean_history.get("outputs") or [])
                caller_outputs = history_record.get("outputs")
                if isinstance(caller_outputs, list):
                    canonical_record = next(
                        (
                            item
                            for item in history
                            if isinstance(item, dict) and str(item.get("id") or "") == history_id
                        ),
                        None,
                    )
                    canonical_by_id = {
                        self._valid_output_id(output.get("output_id")): output
                        for output in (canonical_record.get("outputs") or []) if isinstance(output, dict)
                        if self._valid_output_id(output.get("output_id"))
                    } if isinstance(canonical_record, dict) else {}
                    canonical_by_asset = {
                        str(output.get("asset_id") or "").strip(): output
                        for output in (canonical_record.get("outputs") or []) if isinstance(output, dict)
                        if str(output.get("asset_id") or "").strip()
                    } if isinstance(canonical_record, dict) else {}
                    for caller_output in caller_outputs:
                        if not isinstance(caller_output, dict):
                            continue
                        output_id = self._valid_output_id(caller_output.get("output_id"))
                        canonical_item = (canonical_by_id.get(output_id) if output_id else
                                          canonical_by_asset.get(str(caller_output.get("asset_id") or "").strip()))
                        if not isinstance(canonical_item, dict):
                            continue
                        # Partial callbacks have already published these IDs;
                        # backfilling another same-asset occurrence would rebind them.
                        if not caller_output.get("output_id") and canonical_item.get("output_id"):
                            caller_output["output_id"] = canonical_item["output_id"]
                        if caller_output.get("output_order") is None and canonical_item.get("output_order") is not None:
                            caller_output["output_order"] = canonical_item["output_order"]
            result = self._commit_generation_canvas(project_id, canvas)
            self._set_generated_media_lifecycle(
                project_id,
                generated_asset_ids,
                "succeeded",
            )
            if partial:
                return result
            failed = clean_history.get("partial_generation") is True
            _diag_emit(
                "generation.failed" if failed else "generation.succeeded",
                project_id=project_id,
                task_id=completed_task_id,
                node_id=node_id,
                provider_id=_generation_diagnostic_provider(clean_history, owner),
                model=str(clean_history.get("model") or "") if isinstance(clean_history, dict) else "",
                state=clean_history["status"] if failed else "succeeded",
            )
            return result

    def find_canvas_node(self, project_id: str, node_id: str) -> Optional[Dict[str, Any]]:
        """只读查询画布节点（#375：agent 写回前确认目标结果卡仍在）。

        节点缺失时 complete_media_generation 会在 (0,0) 新建幽灵卡——调用方先用
        本方法检查，不要依赖写回本身探节点。
        """
        try:
            canvas = self.open_project(_clean_project_id(project_id))["canvas"]
        except ProjectStoreError:
            return None
        for item in canvas.get("nodes") or []:
            if str(item.get("id") or "") == str(node_id or "").strip():
                return item
        return None

    def complete_image_generation(
        self,
        project_id: str,
        result_node_id: str,
        images: List[Dict[str, Any]],
        history_record: Dict[str, Any],
        *,
        task_id: str = "",
        require_pending: bool = False,
        partial: bool = False,
        append_recovered: bool = False,
        layer_agent_node_id: str = "",
    ) -> Dict[str, Any]:
        """Backward-compatible image specialization of complete_media_generation."""
        return self.complete_media_generation(
            project_id,
            result_node_id,
            images,
            history_record,
            media_kind="image",
            task_id=task_id,
            require_pending=require_pending,
            partial=partial,
            append_recovered=append_recovered,
            layer_agent_node_id=layer_agent_node_id,
        )

    def apply_mutations(
        self,
        project_id: str,
        mutations: Iterable[Dict[str, Any]],
        *,
        base_revision: int,
        force_empty: bool = False,
        base_epoch: str | None = None,
    ) -> Dict[str, Any]:
        """Apply untrusted canvas/tool mutations; JSON cannot grant binding writes."""
        return self._apply_mutations(
            project_id, mutations, base_revision=base_revision,
            force_empty=force_empty, trusted_agent_bindings=False, base_epoch=base_epoch,
        )

    @staticmethod
    def _excel_import_replay(canvas: Dict[str, Any], key: str, digest: str) -> Dict[str, Any] | None:
        saved = (canvas.get("_excel_import_receipts") or {}).get(key)
        if saved is None:
            return None
        if saved["digest"] != digest:
            raise RevisionConflict(canvas, "此导入确认已用于不同的计划")
        return {**saved["receipt"], "replayed": True}

    def find_excel_import(self, project_id: str, key: str, digest: str) -> Dict[str, Any] | None:
        return self._excel_import_replay(self.open_project(project_id)["canvas"], key, digest)

    def append_excel_import(self, project_id: str, key: str, digest: str, prepare: Callable) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._lock:
            canvas = self.open_project(project_id)["canvas"]
            previous = self._canvases[project_id]
            replay = self._excel_import_replay(canvas, key, digest)
            if replay is not None:
                return replay

            mutations, bounds = prepare(canvas)
            node_ids, edge_ids = [], []
            occupied_nodes = {self._entity_id(node) for node in canvas.get("nodes", [])}
            occupied_edges = {self._entity_id(edge) for edge in canvas.get("connections", [])}
            for mutation in mutations:
                operation = mutation.get("op")
                if operation == "upsert_node":
                    item, occupied, added = mutation["node"], occupied_nodes, node_ids
                elif operation == "upsert_edge":
                    item, occupied, added = mutation["edge"], occupied_edges, edge_ids
                    if item["from"] not in node_ids or item["to"] not in node_ids:
                        raise InvalidMutation("Excel 导入只能连接本次新增的节点")
                else:
                    raise InvalidMutation("Excel 导入只能追加节点和连线")
                identity = self._entity_id(item)
                if not identity or identity in occupied:
                    raise RevisionConflict(previous, "导入目标标识已存在，未修改画布")
                occupied.add(identity)
                added.append(identity)
                self._apply_mutation(canvas, mutation, trusted_agent_bindings=False)

            canvas = self._project_canvas_for_persistence(canvas)
            revision = int(previous.get("revision") or 0) + 1
            canvas.update(revision=revision, updated_at=max(_now_ms(), int(previous.get("updated_at") or 0) + 1))
            receipt = {"revision": revision, "node_ids": node_ids, "edge_ids": edge_ids, "bounds": bounds}
            # Commit order bounds the replay window; neither replay nor normal undo moves a receipt.
            receipts = canvas.setdefault("_excel_import_receipts", {})
            receipts[key] = {"digest": digest, "receipt": receipt}
            while len(receipts) > 64:
                del receipts[next(iter(receipts))]
            replaced = False

            def canvas_replaced():
                nonlocal replaced
                replaced = True

            self._canvases[project_id] = canvas
            try:
                self.flush(project_id, _on_canvas_replaced=canvas_replaced)
            except BaseException:
                if not replaced:
                    self._canvases[project_id] = previous
                    self._schedule_snapshot(project_id)
                raise
            return {**receipt, "replayed": False}

    def apply_agent_host_mutations(
        self,
        project_id: str,
        mutations: Iterable[Dict[str, Any]],
        *,
        base_revision: int,
        force_empty: bool = False,
    ) -> Dict[str, Any]:
        """Internal settings/native/MCP writes, with the same canvas CAS contract."""
        return self._apply_mutations(
            project_id, mutations, base_revision=base_revision,
            force_empty=force_empty, trusted_agent_bindings=True,
        )

    def apply_agent_inverse(self, project_id, mutations, *, base_revision, force_empty, withdrawals):
        # A withdrawal must never persist separately from the canvas inverse (#460).
        return self._apply_mutations(project_id, mutations, base_revision=base_revision, force_empty=force_empty,
                                     trusted_agent_bindings=True, withdrawals=withdrawals)

    def _apply_mutations(
        self,
        project_id: str,
        mutations: Iterable[Dict[str, Any]],
        *,
        base_revision: int,
        force_empty: bool,
        trusted_agent_bindings: bool,
        base_epoch: str | None = None,
        withdrawals=None,
    ) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        items = list(mutations)
        if not items and not withdrawals and base_epoch is None:
            return {"project_id": project_id, "applied": 0, "revision": self.canvas(project_id)["revision"]}
        with self._lock:
            if self._shutdown_revisions is not None:
                raise ProjectShutdownPending("Service is stopping; edits were not accepted")
            canvas = self.open_project(project_id)["canvas"]
            current_revision = int(canvas.get("revision") or 0)
            epoch = self._revision_lines[project_id].epoch
            if int(base_revision) != current_revision or (base_epoch is not None and base_epoch != epoch):
                canvas["revision_proof"] = self._revision_proof(project_id, canvas)
                raise RevisionConflict(canvas)
            if not items and not withdrawals:
                return {"project_id": project_id, "applied": 0, "revision": current_revision, "epoch": epoch}
            # H39: a failed browser load must not silently wipe a nonempty canvas.
            original_node_count = len(canvas.get("nodes") or [])
            history_unavailable = canvas.get("history_unavailable", False)
            canvas = self._project_canvas_for_persistence(canvas)
            if history_unavailable and (legacy := self._canvases[project_id].get("logs")):
                canvas["logs"] = copy.deepcopy(legacy)
            history = copy.deepcopy(self._histories.get(project_id, []))
            deleted_browser_tasks = set()
            for mutation in items:
                normalized = copy.deepcopy(mutation)
                if normalized.get("op") == "remove_node":
                    node_id = str(normalized.get("node_id") or "")
                    owner = next((node for node in canvas.get("nodes", []) if node.get("id") == node_id), {})
                    # Keep the admitted callback's identity, not permission to republish onto an undone node.
                    deleted_browser_tasks.update(self._browser_image_callback_keys(project_id, owner))
                if normalized.get("op") == "set_canvas_meta" and "history" in normalized:
                    incoming_history = normalized.pop("history")
                    if history_unavailable:
                        raise ProjectDocumentUnavailable("history.json 暂不可用，未应用历史变更")
                    if not isinstance(incoming_history, list):
                        raise InvalidMutation("生成历史必须是数组")
                    if self._contains_external_media_reference(incoming_history):
                        raise InvalidMutation("生成历史只能引用项目媒体资源 ID")
                    # Top-level task_id records are server-owned generation terminal markers. A canvas save may
                    # round-trip an existing marker, but it may neither invent nor rewrite one; otherwise a client
                    # could forge success and erase a paid active task from pendingTasks/restart recovery.
                    trusted_by_id = {
                        str(item.get("id")): copy.deepcopy(item)
                        for item in history
                        if isinstance(item, dict)
                        and str(item.get("id") or "")
                        and str(item.get("task_id") or item.get("taskId") or "")
                    }
                    trusted_by_task = {
                        str(item.get("task_id") or item.get("taskId")): copy.deepcopy(item)
                        for item in history
                        if isinstance(item, dict)
                        and str(item.get("task_id") or item.get("taskId") or "")
                    }
                    active_generation_task_ids = {
                        str(task.get("taskId") or task.get("task_id") or "")
                        for node in canvas.get("nodes") or []
                        if isinstance(node, dict) and str(node.get("type") or "") in {"image", NODE_TYPE_IMAGE}
                        for task in node.get("pendingTasks") or []
                        if isinstance(task, dict) and str(task.get("taskId") or task.get("task_id") or "")
                    }
                    incoming = []
                    client_records = []
                    for item in copy.deepcopy(incoming_history[-5000:]):
                        if not isinstance(item, dict):
                            client_records.append(item)
                            incoming.append(item)
                            continue
                        item_id = str(item.get("id") or "")
                        task_id = str(item.get("task_id") or item.get("taskId") or "")
                        trusted = trusted_by_id.get(item_id) or trusted_by_task.get(task_id)
                        if trusted is not None:
                            incoming.append(trusted)
                        elif task_id and (task_id.startswith('agent_img_') or task_id in active_generation_task_ids
                                          or self._image_submission_history_key(item)):
                            # A browser history save cannot mint a paid Agent replay snapshot or an image receipt (#574).
                            continue
                        else:
                            item.pop(AUTO_ARCHIVED_REFS, None)
                            item.pop(WITHDRAWN_HISTORY_REFS, None)
                            item.pop("result_detached_reason", None)
                            soon_h3_usage.replace_history_usage(item, {})
                            client_records.append(item)
                            incoming.append(item)
                    # #773: stale references in a discarded browser copy must not veto an
                    # unrelated edit. Server-owned task records are never rewritten here.
                    for asset_id in self._collect_asset_ids(client_records):
                        try:
                            self.media_record(project_id, asset_id)
                        except ProjectDocumentUnavailable:
                            raise
                        except ProjectStoreError as exc:
                            raise MissingMutationMedia(f"项目媒体不存在: {asset_id}") from exc
                    incoming_by_id = {
                        str(item.get("id")): item
                        for item in incoming
                        if isinstance(item, dict) and str(item.get("id") or "")
                    }
                    existing_ids = {
                        str(item.get("id"))
                        for item in history
                        if isinstance(item, dict) and str(item.get("id") or "")
                    }
                    incoming_has_idless = any(
                        not isinstance(item, dict) or not str(item.get("id") or "")
                        for item in incoming
                    )
                    merged = []
                    seen_ids = set()
                    for item in history:
                        item_id = str(item.get("id") or "") if isinstance(item, dict) else ""
                        if item_id and item_id in incoming_by_id:
                            merged.append(incoming_by_id[item_id])
                            seen_ids.add(item_id)
                        elif item_id or not incoming_has_idless:
                            merged.append(item)
                    for item in incoming:
                        item_id = str(item.get("id") or "") if isinstance(item, dict) else ""
                        if not item_id or (item_id not in seen_ids and item_id not in existing_ids):
                            merged.append(item)
                            if item_id:
                                seen_ids.add(item_id)
                    history = merged[-5000:]
                self._apply_mutation(canvas, normalized, trusted_agent_bindings=trusted_agent_bindings)
            if not force_empty and original_node_count and not (canvas.get("nodes") or []):
                raise RevisionConflict(
                    self.open_project(project_id, with_proof=True)["canvas"],
                    "检测到空画布覆盖，已拒绝以防数据丢失",
                )
            if withdrawals:
                preserve_withdrawals(canvas, {WITHDRAWN_REFS: withdrawals})
            self._ensure_output_occurrence_ids(canvas, history)
            exact = (base_epoch == epoch and not trusted_agent_bindings and not withdrawals
                     and not history_unavailable and project_id not in self._recovery_marks
                     and _exact_canvas_batch(self._canvases[project_id], self._histories.get(project_id, []),
                                             canvas, history, items))
            canvas["revision"] = int(canvas.get("revision") or 0) + 1
            canvas["updated_at"] = max(_now_ms(), int(canvas.get("updated_at") or 0) + 1)
            self._canvases[project_id] = canvas
            if not history_unavailable:
                self._histories[project_id] = history
            self._detached_browser_image_tasks.update(dict.fromkeys(deleted_browser_tasks, "node_deleted"))
            self._schedule_snapshot(project_id)
            synced = any(
                str(mutation.get("op") or "") == "set_canvas_meta" for mutation in items
            )
            _diag_emit(
                "persistence.saved",
                project_id=project_id,
                revision=canvas["revision"],
                ops=len(items),
                state="saved",
            )
            if synced:
                _diag_emit(
                    "sync.applied",
                    project_id=project_id,
                    revision=canvas["revision"],
                    merged=True,
                    state="merged",
                )
            receipt = {
                "project_id": project_id,
                "canvas_id": canvas["id"],
                "applied": len(items),
                "epoch": epoch,
                "revision": canvas["revision"],
                "updated_at": canvas["updated_at"],
            }
            if exact:
                receipt["exact_batch"] = {"v": 1, "first": current_revision + 1, "last": canvas["revision"]}
                receipt["revision_proof"] = self._revision_proof(project_id, canvas)
            return receipt

    def add_persisted_canvas_listener(self, listener: Callable[[str, Dict[str, Any]], None]) -> None:
        """Subscribe once to future flush replacements, until explicitly removed.

        Listeners run synchronously under the store lock, in registration order, with
        independent copies. They must not mutate the store or block on its lock.
        All listeners run even if one fails; failures propagate after notification
        and cannot undo the replacement. Multiple failures are grouped.
        """
        with self._lock:
            if listener not in self._persisted_canvas_listeners:
                self._persisted_canvas_listeners.append(listener)

    def remove_persisted_canvas_listener(self, listener: Callable[[str, Dict[str, Any]], None]) -> None:
        """Remove a subscription; raise ValueError if it is not registered."""
        with self._lock:
            self._persisted_canvas_listeners.remove(listener)

    def flush(self, project_id: str, *, _on_canvas_replaced: Callable[[], None] | None = None) -> Dict[str, Any]:
        """Persist the canvas and related documents; retain the existing result contract.

        Subscribers observe the canvas replacement under the store lock before
        cleanup and history/metadata writes. Any subsequent failure still propagates.
        """
        project_id = _clean_project_id(project_id)
        with self._lock, self._track_snapshot_save(project_id):
            self._ensure_original_media_transaction_recovered(project_id)
            timer = self._timers.pop(project_id, None)
            if timer is not None and timer is not threading.current_thread():
                timer.cancel()
            canvas = self._canvases.get(project_id)
            if canvas is None:
                self.open_project(project_id)
                canvas = self._canvases[project_id]
            history_unavailable = False
            if "logs" in canvas:
                try:
                    self._persist_history(project_id)
                except ProjectDocumentUnavailable:
                    # Keep the last durable inline records until their sidecar can be written.
                    history_unavailable = True
            persisted_canvas = self._project_canvas_for_persistence(canvas)
            line = self._revision_lines[project_id]
            document = line.document(persisted_canvas)
            if self._persisted_canvas_listeners or _on_canvas_replaced is not None:
                listeners = tuple(self._persisted_canvas_listeners)

                def notify_replaced() -> None:
                    if _on_canvas_replaced is not None:
                        _on_canvas_replaced()
                    errors: List[BaseException] = []
                    for listener in listeners:
                        try:
                            listener(project_id, copy.deepcopy(persisted_canvas))
                        except BaseException as error:
                            errors.append(error)
                    if len(errors) == 1:
                        raise errors[0]
                    if errors:
                        raise BaseExceptionGroup("persisted canvas listener failures", errors)

                _write_json_atomic(
                    self.root / project_id / "canvas.json", document,
                    keep_backup=True, backup_count=3, on_replaced=notify_replaced,
                )
            else:
                _write_json_atomic(self.root / project_id / "canvas.json", document, keep_backup=True, backup_count=3)
            if self._recovery_marks.get(project_id, {}).get("file") == "canvas.json":
                self._recovery_marks.pop(project_id, None)
            if not history_unavailable:
                try:
                    self._persist_history(project_id)
                except ProjectDocumentUnavailable:
                    # A busy sidecar must not roll back creative content already saved.
                    history_unavailable = True
            metadata_path = self.root / project_id / "project.json"
            metadata = _read_json(metadata_path)
            metadata["name"] = canvas.get("title") or metadata.get("name") or "未命名项目"
            metadata["updated_at"] = canvas["updated_at"]
            _write_json_atomic(metadata_path, metadata, keep_backup=True, backup_count=1)
            self._saved_revisions[project_id] = int(canvas.get("revision") or 0)
            # ADR 0021: version capture is non-strict; it cannot block saving the canvas.
            self._capture_version_snapshot_if_enabled(project_id, persisted_canvas)
            result = {"project_id": project_id, "revision": canvas["revision"], "saved_at": canvas["updated_at"], "epoch": line.epoch}
            if history_unavailable:
                result["history_unavailable"] = True
            return result

    # ── 文档恢复（issue #94，ADR 0018）──────────────────────────────────────

    def _recovery_candidates(self, project_id: str, file: str) -> List[Tuple[str, Path, bool]]:
        """[(name, path, valid)] for the rotated backups of ``file``."""
        names = self._document_backups(file)
        project_dir = self.root / project_id
        result: List[Tuple[str, Path, bool]] = []
        for name in names:
            candidate = self._safe_project_path(project_dir, name)
            if candidate.is_file():
                result.append((name, candidate, self._recovery_valid(file, candidate)))
        return result

    @staticmethod
    def _document_backups(file: str) -> list[str]:
        suffixes = (".bak",) if file == "project.json" else (".bak", ".bak-2", ".bak-3")
        return [file + suffix for suffix in suffixes]

    def _recovery_valid(self, file: str, path: Path) -> bool:
        """Inspect a backup without quarantining it or substituting a default."""
        try:
            data = _read_json(path)
        except (OSError, ValueError, json.JSONDecodeError):
            return False
        if not isinstance(data, dict):
            return False
        if file == "canvas.json":
            return data.get("id") is not None and (
                data.get("project_id") in (None, data.get("id"))
            )
        if file == "history.json":
            return isinstance(data.get("records"), list)
        if file == "media/index.json":
            return isinstance(data.get("items"), dict)
        return data.get("id") is not None and data.get("canvas_id") is not None

    def list_recovery_backups(self, project_id: str) -> List[Dict[str, Any]]:
        """Enumerate the primary + rotated backup copies for each recoverable file."""
        project_id = _clean_project_id(project_id)
        with self._lock:
            project_dir = self._project_directory(project_id)
            entries: List[Dict[str, Any]] = []
            documents = ("project.json", "canvas.json", "history.json", "media/index.json")
            candidates = [(file, relative) for file in documents for relative in (file, *self._document_backups(file))]
            for file, relative in candidates:
                path = self._safe_project_path(project_dir, relative)
                info: Dict[str, Any] = {
                    "file": relative,
                    "primary": not relative.endswith((".bak", ".bak-2", ".bak-3")),
                    "exists": False,
                }
                try:
                    stat = path.stat()
                    info.update(exists=True, size=stat.st_size, mtime=int(stat.st_mtime * 1000))
                    info.update(sha256=_file_sha256(path), valid=self._recovery_valid(file, path))
                except FileNotFoundError:
                    pass
                except OSError:
                    info.update(valid=False, unavailable=True)
                entries.append(info)
            return entries

    def restore_from_backup(
        self,
        project_id: str,
        file: str,
        backup: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Restore one recoverable document from a rotated backup copy.

        The current primary is quarantined as ``<file>.corrupt-<ms>`` (never
        overwritten) so a later investigation can still read it.
        """
        project_id = _clean_project_id(project_id)
        if file not in ("canvas.json", "project.json", "history.json", "media/index.json"):
            raise ProjectStoreError("不支持恢复该文件")
        with self._lock:
            self._ensure_original_media_transaction_recovered(project_id)
            project_dir = self.root / project_id
            primary = self._safe_project_path(project_dir, file)
            candidates = self._recovery_candidates(project_id, file)
            if not candidates and file in ("history.json", "media/index.json"):
                # Older projects did not rotate these sidecars, so there is nothing to restore.
                raise ProjectStoreError("不支持恢复该文件：该项目尚无此文档的备份")
            if backup is not None:
                matches = [item for item in candidates if item[0] == backup]
                if not matches or not matches[0][2]:
                    raise ProjectStoreError("所选备份不存在或不可读取")
                chosen = matches[0]
            else:
                valid = [item for item in candidates if item[2]]
                if not valid:
                    raise ProjectStoreError("没有可读取的备份")
                chosen = valid[0]
            data = _read_project_document(chosen[1])
            if file in ("canvas.json", "project.json") and data.get("id") != project_id:
                raise ProjectStoreError("备份不属于请求的项目")
            try:
                current = _read_project_document(primary)
            except (FileNotFoundError, ValueError):
                current = None
            detached_callbacks = {}
            if file == "canvas.json" and data.get("id") == project_id:
                self._drop_canvas_local_edit_markers(data)
                if isinstance(current, dict) and current.get("id") == project_id:
                    preserve_withdrawals(data, current)
                # The admitted worker owns the live canvas, which can be ahead of the primary.
                live = self._canvases.get(project_id, current)
                if isinstance(live, dict) and live.get("id") == project_id:
                    detached_callbacks = self._detached_image_callbacks_on_restore(project_id, live, data)
            quarantined = None
            if primary.is_file():
                # #345：改名走公共实现（第三副本收掉）；改不动就报错不恢复——
                # 把现场顶掉再“恢复”，就再也没人知道当时到底坏成什么样。
                moved = firefly_json_io.quarantine_corrupt_json(primary)
                if moved is None:
                    raise ProjectStoreError(f"{file} 损坏但改名隔离失败，未执行恢复（坏文件仍在原地）")
                quarantined = moved.name

            def canvas_replaced():
                self._detached_browser_image_tasks.update(detached_callbacks)
                self._canvases.pop(project_id, None)
                self._saved_revisions.pop(project_id, None)
                self._revision_lines.pop(project_id, None)

            _write_json_atomic(
                primary,
                self._restored_canvas_document(data) if file == "canvas.json" else data,
                keep_backup=False,
                **({"on_replaced": canvas_replaced} if detached_callbacks else {}),
            )
            if file == "canvas.json" and not detached_callbacks:
                canvas_replaced()
            if file == "history.json":
                self._histories.pop(project_id, None)
            mark = self._recovery_marks.get(project_id)
            if mark and mark.get("file") == file:
                self._recovery_marks.pop(project_id, None)
            return {
                "project_id": project_id,
                "file": file,
                "restored_from": chosen[0],
                "quarantined": quarantined,
                "size": primary.stat().st_size,
            }

    def save_status(self, project_id: str) -> Dict[str, Any]:
        project_id = _clean_project_id(project_id)
        with self._lock:
            canvas = self.open_project(project_id)["canvas"]
            revision = int(canvas.get("revision") or 0)
            saved_revision = int(self._saved_revisions.get(project_id, revision))
            failed_revision, _ = self._snapshot_failures.get(project_id, (0, 0))
            saved = saved_revision >= revision
            return {
                "project_id": project_id,
                "revision": revision,
                "saved_revision": saved_revision,
                "epoch": self._revision_lines[project_id].epoch,
                "saved": saved,
                "save_state": "saved" if saved else "failed" if failed_revision > saved_revision else "saving",
            }

    def _snapshot_wait_status(self, project_id: str) -> tuple[Dict[str, Any], float | None]:
        # A flush between separate reads could make a completed save look unscheduled.
        project_id = _clean_project_id(project_id)
        with self._lock:
            status = self.save_status(project_id)
            due_at = getattr(self._timers.get(project_id), "due_at", None)
            return status, due_at

    def copy_library_to(self, target: Path | str) -> Dict[str, Any]:
        """Copy and fully verify this library without changing the active root.

        The caller may switch to ``target`` only after this method returns.  The
        source is deliberately retained as a safety copy; deleting it is a
        separate user-owned cleanup decision.
        """
        destination = _validated_projects_root(target)
        source = self.root.resolve()
        if os.path.normcase(str(destination)) == os.path.normcase(str(source)):
            raise ProjectStoreError("新项目库与当前项目库相同")
        if path_is_within(source, destination) or path_is_within(destination, source):
            raise ProjectStoreError("新旧项目库不能互相嵌套")
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ProjectStoreError("目标项目库必须为空")

        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = destination.parent / f".{destination.name}.firefly-migration-{uuid.uuid4().hex}.tmp"
        destination_was_empty = destination.is_dir()
        destination_committed = False
        with self._lock:
            try:
                pending_projects = set(self._canvases) | set(self._timers)
                for project_id in pending_projects:
                    self.flush(project_id)
                source_manifest = _library_manifest(source)
                if source.exists():
                    shutil.copytree(source, staging, copy_function=shutil.copy2)
                else:
                    staging.mkdir()
                copied_manifest = _library_manifest(staging)
                if copied_manifest != source_manifest:
                    raise ProjectStoreError("项目库复制完整性校验失败")
                if destination_was_empty:
                    destination.rmdir()
                os.replace(staging, destination)
                destination_committed = True
                final_manifest = _library_manifest(destination)
                if final_manifest != source_manifest:
                    raise ProjectStoreError("项目库切换前完整性校验失败")
            except Exception:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                if destination_committed and destination.exists():
                    shutil.rmtree(destination, ignore_errors=True)
                if destination_was_empty and not destination.exists():
                    destination.mkdir(parents=True, exist_ok=True)
                raise
        files = source_manifest["files"]
        return {
            "source": str(source),
            "target": str(destination),
            "file_count": len(files),
            "directory_count": len(source_manifest["directories"]),
            "total_bytes": sum(int(item["size"]) for item in files.values()),
            "source_retained": True,
            "target_preexisted": destination_was_empty,
            "verified": True,
        }

    def _unsaved_revisions(self) -> dict[str, int]:
        return {
            project_id: revision for project_id, canvas in self._canvases.items()
            if (revision := int(canvas.get("revision") or 0)) > self._saved_revisions.get(project_id, revision)
        }

    def save_before_shutdown(self, deadline: float) -> dict[str, int]:
        if not self._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise TimeoutError("Project snapshot lock did not become available")
        try:
            for project_id in self._unsaved_revisions():
                if time.monotonic() >= deadline:
                    raise TimeoutError("Project save check deadline elapsed")
                try:
                    self.flush(project_id)
                except (OSError, ProjectStoreError):
                    continue
            if time.monotonic() >= deadline:
                raise TimeoutError("Project save check deadline elapsed")
            return self._unsaved_revisions()
        finally:
            self._lock.release()

    def reserve_shutdown(self, expected: dict[str, int]) -> tuple[bool, dict[str, int]] | None:
        # Recheck and close mutation admission together, after the asynchronous disk pass.
        if not self._lock.acquire(blocking=False):
            return None
        try:
            if self._shutdown_revisions is not None:
                return None
            current = self._unsaved_revisions()
            if current != expected:
                return False, current
            self._shutdown_revisions = dict(expected)
            return True, current
        finally:
            self._lock.release()

    def release_shutdown(self) -> None:
        with self._lock:
            self._shutdown_revisions = None

    def close(self, *, timeout: float = 5.0) -> None:
        """调用方须先停止写入；磁盘错误不能跳过其他项目，仍须在锁外回收快照线程（#474）。"""
        if self._lock._is_owned():
            raise RuntimeError("ProjectStore.close() cannot run while the caller owns the store lock")
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise TimeoutError("ProjectStore.close() could not obtain the snapshot lock")
        first_error = None
        workers = []
        try:
            if threading.current_thread() in self._snapshot_workers:
                raise RuntimeError("ProjectStore.close() cannot run from its own snapshot Timer")
            self._closing_snapshots = True
            try:
                # An earlier failed flush removed its timer but not its unsaved revision.
                for project_id in dict.fromkeys((*self._timers, *self._unsaved_revisions())):
                    if time.monotonic() >= deadline:
                        first_error = first_error or TimeoutError("ProjectStore.close() save deadline elapsed")
                        break
                    try:
                        self.flush(project_id)
                    except (OSError, ProjectStoreError) as exc:
                        current = self._unsaved_revisions().get(project_id)
                        approved = (self._shutdown_revisions or {}).get(project_id)
                        if approved is None or current != approved:
                            canvas = self._canvases.get(project_id, {})
                            title = canvas.get("title") or "未命名项目"
                            revision = current if current is not None else canvas.get("revision", 0)
                            details = f"项目 {title!r} (id={project_id}) 的修订 {revision} 未能在关闭时保存"
                            # Preserve the original I/O error while giving the close traceback a project identity.
                            exc.add_note(details)
                            logger.error("%s: %s", details, exc)
                            first_error = first_error or exc
            finally:
                for timer in self._timers.values():
                    timer.cancel()
                self._timers.clear()
                workers = self._live_snapshot_workers()
                self._closing_snapshots = False
        finally:
            self._lock.release()
            for timer in workers:
                timer.join(max(0.0, deadline - time.monotonic()))
        if first_error is not None:
            raise first_error
        if any(timer.is_alive() for timer in workers) or time.monotonic() > deadline:
            raise TimeoutError("ProjectStore.close() save deadline elapsed")

    def _project_record(self, metadata: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": metadata["id"],
            "name": metadata.get("name") or "未命名项目",
            "canvas_id": metadata["canvas_id"],
            "created_at": metadata.get("created_at", 0),
            "updated_at": metadata.get("updated_at", 0),
        }

    @staticmethod
    def _metadata_for_canvas(metadata: Dict[str, Any], canvas: Dict[str, Any]) -> Dict[str, Any]:
        result = copy.deepcopy(metadata)
        result["name"] = canvas.get("title") or result.get("name") or "未命名项目"
        result["updated_at"] = int(canvas.get("updated_at") or result.get("updated_at") or 0)
        return result

    def _restored_canvas_document(self, canvas):
        # A backup can rewind a formerly durable prefix. It is not a normal cold start.
        return {**self._project_canvas_for_persistence(canvas),
                "_revision_history": {"v": 1, "segments": [], "reset": uuid.uuid4().hex}}

    def _load_canvas_with_recovery(self, project_id: str) -> Dict[str, Any]:
        project_dir = self._project_directory(project_id)
        primary = self._safe_project_path(project_dir, "canvas.json")
        recovery_error = None
        recovery_source = None
        try:
            canvas = _read_project_document(primary)
        except (FileNotFoundError, ValueError) as primary_error:
            recovery_error = primary_error
            # 回退链 .bak → .bak-2 → .bak-3（issue #94，ADR 0018 轮转备份）。
            for name in ("canvas.json.bak", "canvas.json.bak-2", "canvas.json.bak-3"):
                candidate = self._safe_project_path(project_dir, name)
                try:
                    canvas = _read_json(candidate)
                    if canvas.get("project_id") == project_id and canvas.get("id") == project_id:
                        recovery_source = candidate
                        break
                except (OSError, ValueError, json.JSONDecodeError):
                    continue
            else:
                raise ProjectStoreError("画布文件和备份均不可读取") from primary_error
        if canvas.get("project_id") != project_id or canvas.get("id") != project_id:
            raise ProjectStoreError("画布不属于请求的项目")
        # Older canvases stored generation history under "logs" or "history"; retain it until the sidecar is durable.
        inline_history = canvas.pop("history", None)
        legacy_history = canvas.get("logs") or inline_history
        legacy_history = legacy_history if isinstance(legacy_history, list) else []
        if legacy_history:
            canvas["logs"] = legacy_history
        else:
            canvas.pop("logs", None)
        had_application_state = "viewport" in canvas or "settings" in canvas
        canvas.pop("viewport", None)
        canvas.pop("settings", None)
        if recovery_source is not None:
            if legacy_history:
                disk = self._load_history(project_id)
                self._save_legacy_canvas_history(project_id, recovery_source, disk, legacy_history)
                canvas.pop("logs")
            # #345：用备份覆盖 canvas.json 之前先把坏文件改名 .corrupt-<UTC> 保住现场，便于定因。
            corrupt_saved = None
            if not isinstance(recovery_error, FileNotFoundError):
                corrupt_saved = firefly_json_io.quarantine_corrupt_json(primary)
                if corrupt_saved is None:
                    raise ProjectDocumentUnavailable("canvas.json 损坏且无法隔离，原文件未覆盖") from recovery_error
            self._drop_canvas_local_edit_markers(canvas)
            canvas = self._restored_canvas_document(canvas)
            _write_json_atomic(primary, canvas, keep_backup=False)
            # 记录自动回退（issue #94，ADR 0018）：前端据此打开恢复向导，
            # 让用户显式确认恢复目标，而不是静默使用旧状态。
            self._recovery_marks[project_id] = {
                "file": "canvas.json",
                "restored_from": recovery_source.name,
                "corrupt_saved": corrupt_saved.name if corrupt_saved is not None else None,
                "at": _now_ms(),
            }
        line = _CanvasRevisionLine(int(canvas.get("revision") or 0), canvas.pop("_revision_history", None))
        canvas.pop("revision_proof", None)
        self._revision_lines[project_id] = line
        if had_application_state and not legacy_history:
            # One-time migration for projects created before the persistence
            # boundary was tightened. Keep both recovery copies canonical.
            canonical = line.document(self._project_canvas_for_persistence(canvas))
            _write_json_atomic(primary, canonical, keep_backup=False)
            _write_json_atomic(
                self._safe_project_path(project_dir, "canvas.json.bak"),
                canonical,
                keep_backup=False,
            )
        return canvas

    @staticmethod
    def _merge_legacy_canvas_history(disk: list, legacy: list) -> list:
        # The sidecar may already contain newer revisions of inline rows. Id-less rows
        # are matched by content and multiplicity so a retry after sidecar commit is safe.
        seen_ids = set()
        unkeyed = {}
        for row in disk:
            row_id = str(row.get("id") or "") if isinstance(row, dict) else ""
            if row_id:
                seen_ids.add(row_id)
            else:
                key = json.dumps(row, sort_keys=True)
                unkeyed[key] = unkeyed.get(key, 0) + 1
        merged = list(disk)
        for row in legacy:
            row_id = str(row.get("id") or "") if isinstance(row, dict) else ""
            if row_id:
                if row_id in seen_ids:
                    continue
                seen_ids.add(row_id)
            else:
                key = json.dumps(row, sort_keys=True)
                if unkeyed.get(key, 0):
                    unkeyed[key] -= 1
                    continue
            merged.append(copy.deepcopy(row))
        return merged

    def _save_legacy_canvas_history(self, project_id: str, source: Path, disk: list, legacy: list) -> list:
        merged = self._merge_legacy_canvas_history(disk, legacy)
        try:
            # #561: neither the primary nor any canvas backup may change before the sidecar commits.
            if len(merged) != len(disk):
                path = self._safe_project_path(source.parent, "history.json")
                _write_auxiliary_document(path, "records", merged, list)
            backup = self._safe_project_path(source.parent, "canvas.json.pre-migration.bak")
            if not backup.exists():
                firefly_json_io._atomic_copy(source, backup)
        except (OSError, ProjectDocumentUnavailable) as exc:
            raise ProjectHistoryUnavailable(str(exc)) from exc
        if project_id in self._histories:
            self._histories[project_id] = self._merge_legacy_canvas_history(self._histories[project_id], legacy)
        return merged

    def _load_history(self, project_id: str, *, repair: bool = True) -> List[Dict[str, Any]]:
        project_dir = self._project_directory(project_id)
        try:
            return _read_auxiliary_document(self._safe_project_path(project_dir, "history.json"), "records", list, repair=repair)
        except ProjectDocumentUnavailable as exc:
            raise ProjectHistoryUnavailable(str(exc)) from exc

    def _history_for_update(self, project_id: str, *, repair: bool = True) -> List[Dict[str, Any]]:
        if _clean_project_id(project_id) != project_id:
            raise ProjectNotFound("项目不存在")
        disk = self._load_history(project_id, repair=repair)
        canvas = self._canvases.get(project_id, {})
        if repair and (legacy := canvas.get("logs")):
            primary = self._safe_project_path(self._project_directory(project_id), "canvas.json")
            # A retry can run with unsaved canvas edits in memory; only migrate the durable snapshot.
            original = _read_project_document(primary)
            disk = self._save_legacy_canvas_history(project_id, primary, disk, legacy)
            canonical = self._project_canvas_for_persistence(original)
            canonical.pop("logs", None)
            _write_json_atomic(primary, self._revision_lines[project_id].document(canonical), keep_backup=False)
            canvas.pop("logs")
        # A cache can contain pending local edits, but it is not proof the sidecar is readable.
        return self._histories.setdefault(project_id, disk)

    def _load_media_index(self, project_id: str, *, repair: bool = True) -> Dict[str, Any]:
        project_dir = self._project_directory(project_id)
        items = _read_auxiliary_document(self._safe_project_path(project_dir, "media/index.json"), "items", dict, repair=repair)
        return {"items": items}

    def wait_for_snapshot(self, project_id: str, timeout: float = 30.0) -> bool:
        """等待项目快照线程静默，不把取消标志或 pending 表为空当作完成。

        所有工作者共用一个 deadline；持业务锁或身处回调时不能 join，
        此时若仍有工作者则返回 False，而不新增异步保存错误的抛出协议。
        """
        project_id = _clean_project_id(project_id)
        deadline = time.monotonic() + max(0.0, float(timeout))
        owns_lock = self._lock._is_owned()
        while True:
            with self._lock:
                workers = self._live_snapshot_workers(project_id)
                pending = project_id in self._timers
            if not workers:
                return not pending
            if owns_lock or threading.current_thread() in workers:
                return False
            for timer in workers:
                timer.join(max(0.0, deadline - time.monotonic()))
            with self._lock:
                if not self._live_snapshot_workers(project_id) and project_id not in self._timers:
                    return True
            if time.monotonic() >= deadline:
                return False

    @contextmanager
    def _track_snapshot_save(self, project_id: str):
        try:
            yield
        except (OSError, ProjectStoreError) as error:
            canvas = self._canvases.get(project_id)
            if canvas is not None and not isinstance(error, ProjectNotFound):
                revision = int(canvas.get("revision") or 0)
                saved_revision = self._saved_revisions.get(project_id, revision)
                if saved_revision < revision:
                    failed_revision, attempts = self._snapshot_failures.get(project_id, (0, 0))
                    failures = attempts if failed_revision > saved_revision else 0
                    if not failures:
                        logger.warning("Project %s snapshot not saved; pending revision %d", project_id, revision)
                    self._snapshot_failures[project_id] = (revision, min(failures + 1, 8))
                    # 用户 2026-12-09 裁定：重试当前内存修订，不重放编辑，也不等下一次编辑。
                    if self.snapshot_delay > 0 and not self._closing_snapshots:
                        self._schedule_snapshot(project_id, delay=min(15.0, max(0.15, self.snapshot_delay) * 2**failures))
            raise
        else:
            self._snapshot_failures.pop(project_id, None)

    def _flush_snapshot(self, project_id: str, timer: threading.Timer) -> None:
        # 身份检查与写盘共用锁；finished 仅作取消令牌，线程退出另由 is_alive 证明（#474）。
        with self._lock:
            if self._timers.get(project_id) is not timer or timer.finished.is_set():
                return
            try:
                self.flush(project_id)
            except (OSError, ProjectStoreError):
                if project_id not in self._snapshot_failures:
                    logger.exception("Background snapshot failed for project %s", project_id)

    def _live_snapshot_workers(self, project_id: str | None = None) -> List[threading.Timer]:
        # cancel 只设标志；未进入回调的 Timer 也必须等线程退出后才回收（#474）。
        self._snapshot_workers = {
            timer: owner for timer, owner in self._snapshot_workers.items() if timer.is_alive()
        }
        return [timer for timer, owner in self._snapshot_workers.items() if project_id is None or owner == project_id]

    def _schedule_snapshot(self, project_id: str, *, delay: float | None = None) -> None:
        self._live_snapshot_workers()
        previous = self._timers.pop(project_id, None)
        if previous is not None:
            previous.cancel()
        delay = self.snapshot_delay if delay is None else delay
        if delay <= 0:
            return
        timer = threading.Timer(delay, lambda: self._flush_snapshot(project_id, timer))
        timer.due_at = time.monotonic() + delay
        timer.daemon = True
        self._timers[project_id] = timer
        self._snapshot_workers[timer] = project_id
        timer.start()

    def _carry_published_image_batch_outputs(self, history, existing, node, active_tasks, incoming_tasks):
        if not existing or not existing.get("images"):
            return
        active_ids = {task["taskId"] for task in active_tasks if task.get("kind") == "image"}
        incoming_ids = {str(task.get("taskId") or "") for task in (incoming_tasks or [])
                        if isinstance(task, dict) and task.get("kind") == "image"}
        if not any(task_id.startswith("project_img_") for task_id in active_ids | incoming_ids):
            return
        # A stale save cannot delete candidates published while the node was busy.
        # An incoming pending marker only matches a terminal receipt, never mints
        # ownership. Require the live occurrence too: history is not a restore.
        terminal = {"succeeded", "partial_failed", "failed", "timeout", "cancelled"}
        published = {
            output_id
            for row in history if isinstance(row, dict) and row.get("type") == "online-image"
            and row.get("result_node_id") == node["id"]
            and (task_id := str(row.get("task_id") or "")).startswith("project_img_")
            and (task_id in active_ids or (task_id in incoming_ids and row.get("status") in terminal))
            for output in row.get("outputs") or [] if isinstance(output, dict)
            and type(output.get("candidate_index")) is int and (output_id := self._valid_output_id(output.get("output_id")))
        }
        if not published:
            return
        incoming = node.get("images")
        if not isinstance(incoming, list):
            incoming = []
        missing = published - {self._valid_output_id(image.get("output_id")) for image in incoming if isinstance(image, dict)}
        retained = [image for image in existing["images"] if isinstance(image, dict)
                    and self._valid_output_id(image.get("output_id")) in missing]
        if retained:
            node["images"] = incoming + copy.deepcopy(retained)

    def _apply_mutation(
        self, canvas: Dict[str, Any], mutation: Dict[str, Any], *, trusted_agent_bindings: bool, restoring_media=(),
    ) -> None:
        if not isinstance(mutation, dict):
            raise InvalidMutation("变更必须是对象")
        operation = mutation.get("op")
        if operation == "upsert_node":
            node = copy.deepcopy(mutation.get("node"))
            if not isinstance(node, dict) or not str(node.get("id") or ""):
                raise InvalidMutation("节点缺少 id")
            existing = next(
                (item for item in canvas.get("nodes") or [] if str(item.get("id") or "") == str(node.get("id") or "")),
                None,
            )
            existing_tasks = existing.get("pendingTasks") if isinstance(existing, dict) else None
            existing_type = str(existing.get("type") or "") if isinstance(existing, dict) else ""
            incoming_type = str(node.get("type") or "")
            server_owned_generation_node = existing_type in {"image", NODE_TYPE_IMAGE} or incoming_type in {"image", NODE_TYPE_IMAGE}
            self._drop_local_edit_markers(node)
            retired_submissions = False
            if server_owned_generation_node and node.get("generationSubmissions"):
                # Only the existing node and stored history can attest a submitted key.
                receipt_keys = self._image_submission_receipt_keys(
                    str(canvas.get("project_id") or ""), str(node["id"]), existing_tasks,
                )
                retired_submissions = self._drop_receipted_image_submissions(node, receipt_keys)
            incoming_tasks = node.get("pendingTasks")
            if server_owned_generation_node and isinstance(incoming_tasks, list):
                for task in incoming_tasks:
                    if isinstance(task, dict) and (task.get("kind") or "video") == "video":
                        receipt = task.get("provider_task")
                        if isinstance(receipt, dict):
                            # #544: tolerate this legacy field only in the discarded client copy.
                            receipt.pop("task_url", None)
            if self._contains_external_media_reference(node):
                raise InvalidMutation("项目节点只能引用项目媒体资源 ID")
            for asset_id in self._collect_asset_ids(node):
                # Only the Agent inverse preflight may admit media that its same
                # native project transaction has already proved recoverable (#442).
                if trusted_agent_bindings and asset_id in restoring_media:
                    continue
                try:
                    self.media_record(str(canvas.get("project_id") or ""), asset_id)
                except ProjectStoreError as exc:
                    raise MissingMutationMedia(f"项目媒体不存在: {asset_id}") from exc
            # Protect legacy Agent nodes too, so changing type twice cannot launder forged bindings.
            agent_node_types = (NODE_TYPE_AGENT, "agent")
            if not trusted_agent_bindings and (existing_type in agent_node_types or incoming_type in agent_node_types):
                from app.services.agent_node_host_settings import protect_agent_bindings

                if existing_type in agent_node_types and incoming_type not in agent_node_types:
                    raise InvalidMutation("保存画布时不能更改 Agent 节点的类型")
                try:
                    node = protect_agent_bindings(node, existing if existing_type in agent_node_types else None)
                except ValueError as exc:
                    raise InvalidMutation(str(exc)) from exc
            if server_owned_generation_node and (isinstance(existing_tasks, list) or "pendingTasks" in node):
                if existing_type in {"image", NODE_TYPE_IMAGE}:
                    node["type"] = existing_type
                generation_history = self._histories.get(str(canvas.get("project_id") or ""), [])
                terminal_task_ids = {
                    str(record.get("task_id") or "")
                    for record in generation_history
                    if isinstance(record, dict)
                    and str(record.get("status") or "") in {"succeeded", "partial_failed", "failed", "timeout", "cancelled"}
                    and str(record.get("task_id") or "")
                }
                # Canvas upserts must not invent a paid task or replace its registered request or receipt.
                # Only begin_media_generation and the terminal Store methods mutate this list.
                active_tasks: List[Dict[str, Any]] = []
                for task in existing_tasks or []:
                    if not isinstance(task, dict) or self._is_local_edit_marker(task):
                        continue
                    task_id = str(task.get("taskId") or task.get("task_id") or "")
                    if not task_id or task_id in terminal_task_ids:
                        continue
                    active_tasks.append({**copy.deepcopy(task), "taskId": task_id})
                if not trusted_agent_bindings:
                    self._carry_published_image_batch_outputs(
                        generation_history, existing, node, active_tasks,
                        incoming_tasks if isinstance(incoming_tasks, list) else [],
                    )
                if active_tasks:
                    node["pendingTasks"] = active_tasks
                    node["pending"] = max(
                        len(active_tasks),
                        sum(max(1, int(task.get("count") or 1)) if isinstance(task.get("count", 1), (int, float)) else 1 for task in active_tasks),
                    )
                else:
                    node.pop("pendingTasks", None)
                    submissions = node.get("generationSubmissions")
                    node["pending"] = len(submissions) if isinstance(submissions, list) else 0
            elif isinstance(incoming_tasks, list):
                # #544: a non-image node cannot host a server-registered video task.
                non_video_tasks = [
                    task for task in incoming_tasks
                    if not isinstance(task, dict) or (task.get("kind") or "video") != "video"
                ]
                if len(non_video_tasks) != len(incoming_tasks):
                    if non_video_tasks:
                        node["pendingTasks"] = non_video_tasks
                    else:
                        node.pop("pendingTasks", None)
            # Carry only the server marker of this incarnation, not one copied by a client from a stale node.
            if isinstance(existing, dict):
                self._carry_local_edit_markers(existing, node)
            if retired_submissions:
                self._settle_retired_image_submissions(node)
            canvas["nodes"] = self._upsert(canvas.get("nodes") or [], node)
        elif operation == "remove_node":
            node_id = str(mutation.get("node_id") or "")
            if not node_id:
                raise InvalidMutation("缺少 node_id")
            canvas["nodes"] = [item for item in canvas.get("nodes") or [] if str(item.get("id")) != node_id]
            canvas["connections"] = [
                edge for edge in canvas.get("connections") or []
                if node_id not in self._edge_endpoints(edge)
            ]
        elif operation == "upsert_edge":
            edge = copy.deepcopy(mutation.get("edge"))
            if not isinstance(edge, dict) or not self._entity_id(edge):
                raise InvalidMutation("连线缺少稳定标识")
            canvas["connections"] = self._upsert(canvas.get("connections") or [], edge)
        elif operation == "remove_edge":
            edge_id = str(mutation.get("edge_id") or "")
            if not edge_id:
                raise InvalidMutation("缺少 edge_id")
            canvas["connections"] = [edge for edge in canvas.get("connections") or [] if self._entity_id(edge) != edge_id]
        elif operation == "set_viewport":
            viewport = mutation.get("viewport")
            if not isinstance(viewport, dict):
                raise InvalidMutation("viewport 必须是对象")
            # Kept as a compatibility no-op for stale clients. Viewport is
            # persisted by the browser per project, never by ProjectStore.
        elif operation == "set_canvas_meta":
            for key in ("title", "icon"):
                if key in mutation:
                    canvas[key] = copy.deepcopy(mutation[key])
        else:
            raise InvalidMutation(f"不支持的变更类型: {operation}")

    def _upsert(self, values: List[Dict[str, Any]], incoming: Dict[str, Any]) -> List[Dict[str, Any]]:
        incoming_id = self._entity_id(incoming)
        result = copy.deepcopy(values)
        for index, item in enumerate(result):
            if self._entity_id(item) == incoming_id:
                result[index] = incoming
                return result
        result.append(incoming)
        return result

    @staticmethod
    def _entity_id(value: Dict[str, Any]) -> str:
        explicit = str(value.get("id") or "")
        if explicit:
            return explicit
        source = value.get("from") or value.get("source") or value.get("fromNode") or value.get("sourceNodeId")
        target = value.get("to") or value.get("target") or value.get("toNode") or value.get("targetNodeId")
        if source and target:
            return f"{source}->{target}:{value.get('fromPort') or value.get('sourcePort') or ''}:{value.get('toPort') or value.get('targetPort') or ''}"
        return ""

    @staticmethod
    def _edge_endpoints(edge: Dict[str, Any]) -> set[str]:
        return {
            str(edge.get(key))
            for key in ("from", "to", "source", "target", "fromNode", "toNode", "sourceNodeId", "targetNodeId")
            if edge.get(key) is not None
        }

    @classmethod
    def _contains_external_media_reference(cls, value: Any) -> bool:
        if isinstance(value, list):
            return any(cls._contains_external_media_reference(item) for item in value)
        if not isinstance(value, dict):
            return False
        media_keys = {"image", "images", "video", "videos", "audio", "media", "outputs", "references", "input_images"}
        locator_keys = {"url", "src", "path", "output", "output_url", "outputurl", "uri"}
        for key, child in value.items():
            normalized_key = str(key).lower()
            looks_like_locator = normalized_key in locator_keys or normalized_key.endswith(("url", "uri", "path", "src"))
            if looks_like_locator and child not in (None, "", []):
                return True
            if normalized_key in media_keys and cls._invalid_project_media_value(child):
                return True
            if isinstance(child, (dict, list)) and cls._contains_external_media_reference(child):
                return True
        return False

    @classmethod
    def _invalid_project_media_value(cls, value: Any) -> bool:
        if isinstance(value, list):
            return any(cls._invalid_project_media_value(item) for item in value)
        if not isinstance(value, dict):
            return value not in (None, "")
        asset_id = value.get("asset_id")
        if not isinstance(asset_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", asset_id.strip()):
            return True
        return any(
            key in value and value[key] not in (None, "", [])
            for key in (
                "url", "src", "path", "output", "output_url", "outputUrl", "uri", "href",
                "file", "local_path", "localPath", "remote_url", "remoteUrl", "preview_url", "previewUrl",
            )
        )

    @staticmethod
    def _color_source_asset_id(edit: Any) -> str:
        if not isinstance(edit, dict) or edit.get("op") != "color" or edit.get("algo_version") != 1:
            return ""
        source = edit.get("source_asset_id")
        if isinstance(source, str) and source not in (".", "..") and re.fullmatch(r"[A-Za-z0-9._-]{1,200}", source):
            return source
        return ""

    @classmethod
    def _collect_asset_ids(cls, value: Any) -> set[str]:
        if isinstance(value, list):
            result: set[str] = set()
            for item in value:
                result.update(cls._collect_asset_ids(item))
            return result
        if not isinstance(value, dict):
            return set()
        result = set()
        asset_id = value.get("asset_id")
        if isinstance(asset_id, str) and asset_id.strip():
            result.add(asset_id.strip())
        # A color result needs the actual original for a later edit, not just a recorded ID.
        if isinstance(asset_id, str) and asset_id.strip():
            source = cls._color_source_asset_id(value.get("edit"))
            if source:
                result.add(source)
        for key, child in value.items():
            if key in cls._MEDIA_ASSET_ID_FIELDS and isinstance(child, str) and child.strip():
                result.add(child.strip())
            elif key in cls._MEDIA_ASSET_ID_LIST_FIELDS and isinstance(child, list):
                result.update(item.strip() for item in child if isinstance(item, str) and item.strip())
            if isinstance(child, (dict, list)):
                result.update(cls._collect_asset_ids(child))
        return result
