"""画布版本树（issue #257；ADR 0021 ops.db 租户 + ADR 0018 恢复语义）。

- 每次 flush（手动保存 / 自动保存 / 崩溃安全网）自动把画布快照进工程
  ops.db 的 ``versions_snapshots``；sha256 去重，相同内容不产生新快照。
- 回滚到历史版本前，必须先存当前状态为 ``pre-restore`` 快照（防止回滚毁数据），
  再恢复目标版本并 flush（canvas.json .bak 轮转），任何时刻都可从"回滚前"再回滚回去。
- 保留上限 ``KEEP_VERSIONS = 30``（对照上游 ComfyUI KEEP_VERSIONS），写入后裁剪最旧快照。

失败模型：
- 回滚流程（strict）：ops.db 出错直接上抛 = 可见报错，且发生在修改画布之前。
- flush 自动快照（non-strict）：出错仅记日志，不阻塞画布保存（canvas.json/.bak
  仍是 ADR 0018 主安全网）；版本 API 会原样暴露 ops.db 错误。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import sys
import uuid
from collections import Counter
from contextlib import closing
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlsplit

from firefly_opsdb import OpsDb, ops_utc_now_iso as _now_iso
from firefly_projects import (
    ProjectHistoryUnavailable, ProjectStoreError, RevisionConflict, _clean_project_id, _now_ms,
    _read_auxiliary_document, _read_project_document,
)
from firefly_withdrawn_refs import preserve_withdrawals, withdrawn_assets

# 节点级运行时字段：不参与版本 diff 对比（与 duplicate_project 的剥离口径一致）
RUNTIME_NODE_KEYS = {"prompt", "modelId", "provider", "engine", "pendingTasks", "pending"}

# 版本树保留上限（对照上游 ComfyUI KEEP_VERSIONS=30）
KEEP_VERSIONS = 30


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _node_id(node: Dict[str, Any]) -> str:
    return str(node.get("id") or "")


def _node_label(node: Dict[str, Any]) -> str:
    return str(node.get("label") or node.get("type") or _node_id(node))


def _normalize_node(node: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in node.items() if key not in RUNTIME_NODE_KEYS}


class ProjectVersionsMixin:
    """版本树操作。依赖 ProjectStore 提供 _lock / _canvases / root / _project_operation_lock / flush。"""

    KEEP_VERSIONS = KEEP_VERSIONS

    # ── 基础设施 ─────────────────────────────────────────────────────

    def _opsdb(self) -> OpsDb:
        db = getattr(self, "_opsdb_instance", None)
        if db is None:
            db = OpsDb(self.root)
            self._opsdb_instance = db
        return db

    def _require_project_id(self, project_id: str) -> str:
        """规范化项目 id；不存在时抛 KeyError（路由映射 404）。"""
        project_id = _clean_project_id(project_id)
        if not (self.root / project_id).is_dir():
            raise KeyError(project_id)
        return project_id

    # ── 快照 ─────────────────────────────────────────────────────────

    def capture_project_version(
        self,
        project_id: str,
        canvas: Dict[str, Any],
        label: str = "auto",
        strict: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """把画布快照写入版本树；与最新快照内容相同（sha256）时返回 None（去重）。

        strict=True（回滚"先存当前"）：ops.db 出错上抛（可见报错，且发生在改画布前）。
        strict=False（flush 自动快照）：出错记日志并返回 None，不阻塞画布保存。
        """
        project_id = self._require_project_id(project_id)
        canvas_json = json.dumps(canvas, ensure_ascii=False, separators=(",", ":"))
        digest = _sha256(canvas_json)
        node_count = len(canvas.get("nodes") or [])
        version_id: Optional[int] = None
        try:
            db = self._opsdb()
            with db.project_lock(project_id), db.connect(project_id) as conn:
                last = conn.execute(
                    "SELECT id, canvas_sha256 FROM versions_snapshots "
                    "WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                    (project_id,),
                ).fetchone()
                if last is not None and last["canvas_sha256"] == digest:
                    return None
                cursor = conn.execute(
                    "INSERT INTO versions_snapshots "
                    "(project_id, label, canvas_json, canvas_sha256, node_count, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (project_id, label, canvas_json, digest, node_count, _now_iso()),
                )
                version_id = cursor.lastrowid
                # 保留上限：只留最新 KEEP_VERSIONS 条，裁剪最旧（对照上游 KEEP_VERSIONS=30）
                conn.execute(
                    "DELETE FROM versions_snapshots WHERE id NOT IN ("
                    "SELECT id FROM versions_snapshots WHERE project_id = ? ORDER BY id DESC LIMIT ?)",
                    (project_id, self.KEEP_VERSIONS),
                )
                conn.commit()
        except Exception:
            if strict:
                raise
            print(
                f"[firefly-projects] 项目 {project_id} 版本快照写入失败（不影响画布保存）",
                file=sys.stderr,
            )
            return None
        return self._get_version_row(project_id, version_id)

    def _get_version_row(self, project_id: str, version_id: int, *, read_only: bool = False) -> Optional[Dict[str, Any]]:
        db = self._opsdb()
        with db.project_lock(project_id):
            if read_only:
                path = self._safe_project_path(self._project_directory(project_id), "ops.db")
                if not path.is_file():
                    return None
                connection = closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))
            else:
                connection = db.connect(project_id)
            with connection as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT id, label, node_count, created_at, canvas_sha256, canvas_json "
                    "FROM versions_snapshots WHERE project_id = ? AND id = ?",
                    (project_id, version_id),
                ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "label": row["label"],
            "node_count": row["node_count"],
            "created_at": row["created_at"],
            "sha256": row["canvas_sha256"],
            "canvas": json.loads(row["canvas_json"]),
        }

    def list_project_versions(self, project_id: str, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """版本列表（新→旧）。无 ops.db 文件 = 该工程空状态（ADR 0021）。"""
        project_id = _clean_project_id(project_id)
        if not self._opsdb().has_db(project_id):
            return []
        db = self._opsdb()
        sql = (
            "SELECT id, label, node_count, created_at, canvas_sha256 "
            "FROM versions_snapshots WHERE project_id = ? ORDER BY id DESC"
        )
        params: List[Any] = [project_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with db.project_lock(project_id), db.connect(project_id) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "id": row["id"],
                "label": row["label"],
                "node_count": row["node_count"],
                "created_at": row["created_at"],
                "sha256": row["canvas_sha256"],
            }
            for row in rows
        ]

    def get_project_version(self, project_id: str, version_id: int) -> Dict[str, Any]:
        record = self._get_version_row(project_id, version_id)
        if record is None:
            raise KeyError(version_id)
        return record

    # ── diff ─────────────────────────────────────────────────────────

    def _resolve_canvas(self, project_id: str, ref: str) -> Dict[str, Any]:
        """ref = 版本 id 或 'current'（内存画布优先；不在内存则取最新快照；再没有则读盘）。"""
        ref = str(ref or "current")
        if ref != "current":
            return self.get_project_version(project_id, int(ref))["canvas"]
        canvas = self._canvases.get(project_id)
        if canvas is None:
            versions = self.list_project_versions(project_id, limit=1)
            if versions:
                return self.get_project_version(project_id, versions[0]["id"])["canvas"]
            canvas = self.open_project(project_id)["canvas"]
        return copy.deepcopy(canvas)

    def diff_project_versions(self, project_id: str, base: Any, target: Any) -> Dict[str, Any]:
        """对比两个画布状态 base → target（回滚前确认用）。

        base/target 可为版本 id 或 'current'（target 不能是 current）。
        运行时字段（prompt/modelId/…）不参与对比。
        """
        project_id = self._require_project_id(project_id)
        base_ref = str(base or "current")
        target_ref = str(target)
        if target_ref == "current":
            raise ValueError("target 不能是 current")
        base_canvas = self._resolve_canvas(project_id, base_ref)
        target_record = self.get_project_version(project_id, int(target_ref))
        return self._diff_version_canvases(project_id, base_ref, base_canvas, target_record)

    @staticmethod
    def _diff_version_canvases(project_id, base_ref, base_canvas, target_record):
        target_canvas = target_record["canvas"]
        base_nodes = {_node_id(n): _normalize_node(n) for n in base_canvas.get("nodes") or [] if _node_id(n)}
        target_nodes = {_node_id(n): _normalize_node(n) for n in target_canvas.get("nodes") or [] if _node_id(n)}
        added = [
            {"id": nid, "label": _node_label(n)}
            for nid, n in target_nodes.items()
            if nid not in base_nodes
        ]
        removed = [
            {"id": nid, "label": _node_label(n)}
            for nid, n in base_nodes.items()
            if nid not in target_nodes
        ]
        changed = [
            {"id": nid, "label": _node_label(target_nodes[nid])}
            for nid in base_nodes
            if nid in target_nodes and base_nodes[nid] != target_nodes[nid]
        ]
        return {
            "project_id": project_id,
            "base": {"ref": base_ref, "node_count": len(base_canvas.get("nodes") or [])},
            "target": {
                "id": target_record["id"],
                "label": target_record["label"],
                "created_at": target_record["created_at"],
                "node_count": len(target_canvas.get("nodes") or []),
            },
            "title_from": str(base_canvas.get("title") or ""),
            "title_to": str(target_canvas.get("title") or ""),
            "added": added,
            "removed": removed,
            "changed": changed,
            "stats": {
                "nodes_from": len(base_canvas.get("nodes") or []),
                "nodes_to": len(target_canvas.get("nodes") or []),
                "connections_from": len(base_canvas.get("connections") or []),
                "connections_to": len(target_canvas.get("connections") or []),
            },
        }

    # ── 回滚 ─────────────────────────────────────────────────────────

    def preview_version_restore_media(
        self, project_id: str, version_id: int, *, include_diff: bool = False,
    ) -> Dict[str, Any]:
        """Classify target media without repairing, purging or changing the project."""
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id), self._lock:
            target = self._get_version_row(project_id, version_id, read_only=True)
            if target is None:
                raise KeyError(version_id)
            current, _, _, _, media_plan, _ = self._version_restore_media_plan(project_id, target)
            if include_diff:
                media_plan["diff"] = self._diff_version_canvases(project_id, "current", current, target)
            return media_plan

    def _version_restore_media_plan(self, project_id, target):
        project_dir = self._project_directory(project_id)
        if self._original_transaction_path(project_id).exists():
            raise ProjectStoreError("项目媒体事务尚未恢复，请先重新打开项目")
        current = self._canvases.get(project_id)
        if current is None:
            current = _read_project_document(self._safe_project_path(project_dir, "canvas.json"))
        if current.get("id") != project_id or current.get("project_id") != project_id:
            raise ProjectStoreError("画布不属于请求的项目")
        persisted_history = self._load_history(project_id, repair=False)
        history = self._histories.get(project_id, persisted_history)
        canvas = self._project_canvas_for_persistence(target["canvas"])
        # A canvas version may not undo an Agent withdrawal or overwrite live generation history.
        preserve_withdrawals(canvas, current)
        canvas.pop("logs", None)
        terminal_ids = {
            str(record.get("task_id") or record.get("taskId") or "")
            for record in history if isinstance(record, dict) and record.get("type") == "online-image"
            and record.get("status") in {"succeeded", "failed", "timeout", "cancelled"}
        }
        self._strip_paid_image_runtime(canvas, terminal_ids)

        revision = int(current.get("revision") or 0)
        withdrawn = withdrawn_assets(canvas)
        media_index = self._load_media_index(project_id, repair=False)
        trash_index = {"items": _read_auxiliary_document(
            self._safe_project_path(project_dir, "trash/index.json"), "items", list, repair=False,
        )}
        archived = {}
        original_owners, preview_owners = Counter(), Counter()
        for item in trash_index["items"]:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("asset_id"), str):
                archived.setdefault(item["asset_id"], []).append(item)
            if isinstance(item.get("media_filename"), str):
                original_owners[item["media_filename"].casefold()] += 1
            if isinstance(item.get("preview_filenames"), list):
                preview_owners.update(name.casefold() for name in item["preview_filenames"] if isinstance(name, str))
        live, restorable, missing = {}, {}, []
        now = _now_ms()
        for asset_id in sorted(self._collect_asset_ids(canvas)):
            if asset_id in withdrawn or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", asset_id):
                missing.append(asset_id)
                continue
            record = media_index["items"].get(asset_id)
            if isinstance(record, dict) and record.get("asset_id", asset_id) == asset_id:
                if stamp := self._media_file_stamp(project_dir, "media", record.get("filename")):
                    live[asset_id] = (record, stamp)
                    continue
            items = archived.get(asset_id, [])
            if len(items) == 1 and (entry := self._version_restore_archive(
                project_dir, asset_id, items[0], media_index["items"], original_owners, preview_owners, now,
            )):
                restorable[asset_id] = entry
            else:
                missing.append(asset_id)
        plan = {"project_id": project_id, "version_id": target["id"], "revision": revision,
                "restorable_asset_ids": sorted(restorable), "missing_asset_ids": missing}
        plan["plan_token"] = _sha256(json.dumps([plan, target["sha256"], live, restorable], sort_keys=True))
        return current, canvas, media_index, trash_index, plan, restorable

    def _version_restore_placeholders(self, project_id, canvas, missing):
        media_locators = {"url", "src", "path", "output", "uri", "output_url", "outputurl",
                          "local_path", "localpath", "remote_url", "remoteurl", "preview_url", "previewurl"}
        locator_keys = media_locators | {"file", "href"}

        def project_media_asset_id(locator):
            try:
                prefix, api, projects, owner, media, asset, *_ = urlsplit(locator).path.split("/", 6)
            except ValueError:
                return None
            if (prefix, api, projects, unquote(owner), media) == ("", "api", "project-library", project_id, "media"):
                return unquote(asset)
            return None

        def clean(value, *, keep_owner=False, canvas_root=False):
            if isinstance(value, list):
                return [item for child in value if (item := clean(child)) is not None or child is None]
            if not isinstance(value, dict):
                return value
            missing_owner = str(value.get("asset_id") or "").strip() in missing
            if missing_owner and not (keep_owner or canvas_root):
                return None
            result = {}
            for key, child in value.items():
                if canvas_root and key == "nodes" and isinstance(child, list):
                    result[key] = [clean_node(node) for node in child]
                    continue
                if ((key == "asset_id" and missing_owner)
                        or (key in self._MEDIA_ASSET_ID_FIELDS and isinstance(child, str) and child.strip() in missing)
                        or (key == "edit" and self._color_source_asset_id(child) in missing)):
                    continue
                locator = key.lower()
                if isinstance(child, str) and (locator in locator_keys or locator.endswith(("url", "uri", "path", "src"))):
                    # A descendant losing media does not invalidate its owner's unrelated links.
                    asset_id = project_media_asset_id(child)
                    if asset_id in missing or (asset_id is None and missing_owner and locator in media_locators):
                        continue
                if key in self._MEDIA_ASSET_ID_LIST_FIELDS and isinstance(child, list):
                    child = [item for item in child if not (isinstance(item, str) and item.strip() in missing)]
                if (cleaned := clean(child)) is not None or child is None:
                    result[key] = cleaned
            return result

        def clean_node(node):
            placeholder = clean(node, keep_owner=True)
            if isinstance(node, dict) and (lost := self._collect_asset_ids(node) & missing):
                prior = node.get("missingMediaAssetIds")
                if isinstance(prior, list):
                    lost.update(item for item in prior if isinstance(item, str))
                placeholder["missingMediaAssetIds"] = sorted(lost)
            return placeholder

        return clean(canvas, canvas_root=True)

    def _commit_version_restore_media(self, project_id, canvas, media_index, trash_index, restorable, detached_callbacks):
        project_dir = self._project_directory(project_id)
        history = self._load_history(project_id, repair=False)
        metadata = _read_project_document(self._safe_project_path(project_dir, "project.json"))
        current = _read_project_document(self._safe_project_path(project_dir, "canvas.json"))
        media_after = copy.deepcopy(media_index)
        media_after["items"].update({asset_id: item["record"] for asset_id, item in restorable.items()})
        trash_after = {"items": [item for item in trash_index["items"]
                                 if not isinstance(item, dict) or item.get("asset_id") not in restorable]}
        before = {"file_location": "trash", "canvas": current, "history": history,
                  "media_index": media_index, "trash_index": trash_index, "project": metadata}
        after = {"file_location": "live", "canvas": canvas, "history": history,
                 "media_index": media_after, "trash_index": trash_after,
                 "project": self._metadata_for_canvas(metadata, canvas)}
        self._commit_original_media_transaction(
            project_id, "restore-version", "", [path for item in restorable.values() for path in item["files"]],
            f"version-restore-{uuid.uuid4().hex}.json", before, after,
        )
        # Neither Agent persistence listeners nor image callbacks may observe a partial restore.
        self._canvases[project_id] = canvas
        self._saved_revisions[project_id] = canvas["revision"]
        self._detached_browser_image_tasks.update(detached_callbacks)
        errors = []
        for listener in tuple(self._persisted_canvas_listeners):
            try:
                listener(project_id, copy.deepcopy(canvas))
            except BaseException as error:
                errors.append(error)
        self._capture_version_snapshot_if_enabled(project_id, canvas)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("persisted canvas listener failures", errors)
        return {"revision": canvas["revision"], "saved_at": canvas["updated_at"]}

    def restore_project_version(
        self, project_id: str, version_id: int, *, base_revision: int | None = None, plan_token: str | None = None,
    ) -> Dict[str, Any]:
        """回滚到历史版本（ADR 0018 恢复语义）：

        1. 先存当前：把内存中未保存内容与当前状态存为 ``pre-restore`` 快照（strict，
           失败则中止回滚且不动画布）——回滚毁不了数据，"回滚前"永远在版本树里；
        2. 恢复目标版本进内存画布并 flush：canvas.json 原子写 + .bak 轮转，
           磁盘上同时保留 ADR 0018 的 .bak 副本，"回滚前"也可从 .bak 恢复。
        """
        project_id = _clean_project_id(project_id)
        with self._project_operation_lock(project_id):
            with self._lock:
                project_id = self._require_project_id(project_id)
                target = self._get_version_row(project_id, version_id, read_only=True)
                if target is None:
                    raise KeyError(version_id)
                current, _, _, _, plan, _ = self._version_restore_media_plan(project_id, target)
                if base_revision is not None or plan_token is not None or plan["missing_asset_ids"]:
                    if base_revision != plan["revision"] or plan_token != plan["plan_token"]:
                        raise RevisionConflict(copy.deepcopy(current), "版本恢复媒体计划已变化，请重新预览并确认")
                saved = self.flush(project_id)
                if saved.get("history_unavailable"):
                    raise ProjectHistoryUnavailable("history.json 暂不可用，请稍后重试")
                current, canvas, media_index, trash_index, checked_plan, restorable = self._version_restore_media_plan(
                    project_id, target,
                )
                if checked_plan != plan:
                    raise RevisionConflict(copy.deepcopy(current), "版本恢复媒体计划已变化，请重新预览并确认")

                latest_before = self.list_project_versions(project_id, limit=1)
                latest_before_id = latest_before[0]["id"] if latest_before else None
                pre_restore_id = latest_before_id
                current = self._canvases.get(project_id)
                if current is not None:
                    snapshot = self.capture_project_version(
                        project_id,
                        self._project_canvas_for_persistence(current),
                        label="pre-restore",
                        strict=True,
                    )
                    if snapshot is not None:
                        pre_restore_id = snapshot["id"]

                missing = set(plan["missing_asset_ids"])
                if missing:
                    canvas = self._version_restore_placeholders(project_id, canvas, missing)
                canvas["id"] = project_id
                canvas["project_id"] = project_id
                canvas["project"] = project_id
                # A revision identifies one authority even after reverting creative content.
                canvas["revision"] = max(int((current or {}).get("revision") or 0), int(canvas.get("revision") or 0)) + 1
                canvas["updated_at"] = max(_now_ms(), int((current or {}).get("updated_at") or 0) + 1)
                canvas["version_restore_revision"] = canvas["revision"]
                detached_callbacks = self._detached_image_callbacks_on_restore(project_id, current, canvas)
                if restorable or missing:
                    result = self._commit_version_restore_media(
                        project_id, canvas, media_index, trash_index, restorable, detached_callbacks,
                    )
                elif not detached_callbacks:
                    self._canvases[project_id] = canvas
                    result = self.flush(project_id)
                else:
                    # Detach from the original node only once the replacement owns the durable canvas.
                    self._canvases[project_id] = canvas
                    replaced = False

                    def canvas_replaced():
                        nonlocal replaced
                        replaced = True
                        self._detached_browser_image_tasks.update(detached_callbacks)

                    try:
                        result = self.flush(project_id, _on_canvas_replaced=canvas_replaced)
                    except BaseException:
                        if not replaced:
                            self._canvases[project_id] = current
                        raise
            return {
                "project_id": project_id,
                "version_id": version_id,
                "pre_restore_version_id": pre_restore_id,
                "revision": result["revision"],
                "saved_at": result["saved_at"],
            }

    # ── flush 自动快照钩子 ────────────────────────────────────────────

    def _capture_version_snapshot_if_enabled(self, project_id: str, canvas: Dict[str, Any]) -> None:
        """flush 自动快照（non-strict）：失败仅记日志，不阻塞画布保存。"""
        try:
            self.capture_project_version(project_id, canvas, label="auto", strict=False)
        except Exception:
            # 理论上 capture_project_version(strict=False) 已内部吞掉；
            # 这里兜底任何意外异常，保证 flush 路径健壮。
            print(f"[firefly-projects] 项目 {project_id} 版本快照钩子异常（不影响画布保存）", file=sys.stderr)
