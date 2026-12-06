"""Resolve and approve an immutable project-media manifest before creating a ZIP."""
import asyncio
import re
import string
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePath

from app.constants import NODE_TYPE_GROUP
from app.core import sanitize_export_filename
from app.services.agent_errors import agent_error
from app.services.agent_node_state import project_group_member_ids
from app.services.agent_node_update import bind_update_context, has_update_actor
from app.services.agent_refs import identifier, invalid, require_object, validate_asset_id
from firefly_projects import ProjectNotFound


EXPORT_APPROVAL_SECONDS = 300
_EXPORT_TOOL = 'media.export'
_EXPORT_SELECTORS = ('starred', 'node_ids', 'group_id', 'asset_ids')
_EXPORT_TEMPLATE_FIELDS = frozenset(('index', 'title', 'node', 'asset', 'ext'))
_EXPORT_RESERVED_NAME = re.compile(r'(?i)^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])$')
_EXPORT_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


def _parse_media_export_570(args):
    require_object(args, _EXPORT_TOOL, optional=(*_EXPORT_SELECTORS, 'name_template'))
    selected = [name for name in _EXPORT_SELECTORS if name in args]
    if len(selected) != 1:
        raise invalid('Choose exactly one of starred, node_ids, group_id or asset_ids')
    selector, = selected
    value = args[selector]
    if selector == 'starred':
        if value is not True:
            raise invalid('starred must be true')
    elif selector == 'group_id':
        identifier(value, 'group_id')
    else:
        maximum = 200 if selector == 'node_ids' else 500
        if not isinstance(value, list) or not 1 <= len(value) <= maximum:
            raise invalid(f'{selector} must contain between 1 and {maximum} IDs')
        for ident in value:
            identifier(ident, 'node_id') if selector == 'node_ids' else validate_asset_id(ident)
        value = list(dict.fromkeys(value))
    template = args.get('name_template', '{index}-{title}.{ext}')
    if not isinstance(template, str) or not template.strip() or len(template) > 240:
        raise invalid('name_template must be a nonblank string of at most 240 characters')
    # Reject traversal of the formatting object itself, not just its resulting filename.
    try:
        for _, field, spec, conversion in string.Formatter().parse(template):
            if field is not None and (field not in _EXPORT_TEMPLATE_FIELDS or spec or conversion is not None):
                raise ValueError('unsupported placeholder')
    except ValueError as exc:
        raise invalid('name_template only supports {index}, {title}, {node}, {asset} and {ext}') from exc
    return selector, value, template


def _safe_media_export_entry_570(name, ordinal, existing):
    fallback = f'media-{ordinal}'
    safe = sanitize_export_filename(_EXPORT_CONTROL.sub('_', name), fallback).strip().rstrip('. ')
    # Leave room for a collision suffix under the ZIP member's 255-byte limit.
    safe = unicodedata.normalize('NFC', safe).encode('utf-8', errors='replace')[:240].decode('utf-8', errors='ignore')
    safe = safe.rstrip('. ') or fallback
    if _EXPORT_RESERVED_NAME.fullmatch(safe.split('.', 1)[0].rstrip(' ')):
        safe = '_' + safe
    path = PurePath(safe)
    stem, ext = path.stem, path.suffix
    candidate, suffix = safe, 2
    while candidate.casefold() in existing:
        candidate = f'{stem}-{suffix}{ext}'
        suffix += 1
    existing.add(candidate.casefold())
    return candidate


@dataclass(frozen=True)
class _ExportManifest570:
    source: str
    entries: tuple
    skipped: tuple
    target_ids: tuple
    total_bytes: int

    def preview(self):
        return {'source': self.source, 'entry_count': len(self.entries), 'total_bytes': self.total_bytes,
                'examples': [entry[2] for entry in self.entries[:3]],
                'skipped': [{'asset_id': asset, 'reason': reason} for asset, reason in self.skipped]}

    def signature(self):
        return (self.source, self.target_ids, self.skipped, self.total_bytes,
                tuple((asset, filename, record.get('filename'), digest)
                      for asset, record, filename, digest in self.entries))


def _plan_media_export_570(store, project_id, canvas, selection):
    from app.services.agent_media_export_storage import ExportSourceUnavailable, inspect_export_source

    selector, ids, template = selection
    nodes = {node['id']: node for node in canvas.get('nodes', []) if node.get('id')}
    candidates, targets = [], []
    if selector == 'asset_ids':
        source = f'{len(ids)} 个资源'
        candidates.extend((asset, '', '', '') for asset in ids)
    else:
        if selector == 'group_id':
            group = nodes.get(ids)
            if not group or group.get('type') != NODE_TYPE_GROUP:
                raise agent_error(404, 'NODE_NOT_FOUND', 'Export group does not exist')
            source = f'组：{str(group.get("title") or ids)[:180]}'
            selected = [ids, *project_group_member_ids(group, nodes)]
        elif selector == 'node_ids':
            source, selected = f'{len(ids)} 个节点', ids
            if any(node_id not in nodes for node_id in selected):
                raise agent_error(404, 'NODE_NOT_FOUND', 'One or more export nodes do not exist')
        else:
            source, selected = '星标', list(nodes)
        for node_id in selected:
            node = nodes[node_id]
            images = node.get('images')
            if selector != 'starred':
                targets.append(node_id)
            if not isinstance(images, list):
                continue
            for image in images:
                if selector == 'starred' and (not isinstance(image, dict) or not image.get('marked')):
                    continue
                asset = image.get('asset_id') if isinstance(image, dict) else None
                name = (image.get('name') or '') if isinstance(image, dict) else ''
                candidates.append((asset, str(node.get('title') or ''), node_id, str(name)))
                if selector == 'starred':
                    targets.append(node_id)

    index = store._load_media_index(project_id, repair=False)['items']
    trashed = {row.get('asset_id') for row in store._load_media_trash_index(project_id)['items']
               if isinstance(row, dict) and isinstance(row.get('asset_id'), str)}
    seen, used_names, entries, skipped = set(), set(), [], []
    total_bytes = 0
    for asset, title, node, occurrence_name in candidates:
        if not isinstance(asset, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,200}', asset):
            skipped.append((None, 'unindexed'))
            continue
        if asset in seen:
            continue
        seen.add(asset)
        record = index.get(asset)
        if not isinstance(record, dict):
            skipped.append((asset, 'trashed' if asset in trashed else 'not_in_project'))
            continue
        try:
            approved = inspect_export_source(store, project_id, record)
        except ExportSourceUnavailable:
            skipped.append((asset, 'file_unavailable'))
            continue
        suffix = PurePath(str(record.get('filename') or '')).suffix.lstrip('.') or 'bin'
        picked_title = title or occurrence_name or PurePath(str(record.get('name') or '')).stem or asset
        ordinal = len(entries) + 1
        name = _safe_media_export_entry_570(template.format(index=ordinal, title=picked_title, node=node or 'media',
                                                           asset=asset, ext=suffix), ordinal, used_names)
        entries.append((asset, record, name, approved.digest))
        total_bytes += approved.size
    return _ExportManifest570(source, tuple(entries), tuple(skipped), tuple(dict.fromkeys(targets)), total_bytes)


def _export_stale_570():
    return agent_error(409, 'CONFIRM_STALE', 'Export selection, source contents or owning session changed',
                       '重新查看项目媒体后发起新导出，不复用旧批准。', retryable=False)


def _export_approval_message_570(preview):
    label = {'unindexed': '没有项目媒体索引', 'not_in_project': '不在本项目',
             'file_unavailable': '文件缺失或不可安全读取', 'trashed': '已进回收站'}
    counts = {}
    for item in preview['skipped']:
        reason = item['reason']
        counts[reason] = counts.get(reason, 0) + 1
    names = '、'.join(preview['examples']) or '—'
    reasons = '、'.join(f'{label[key]} {count}' for key, count in counts.items()) or '无'
    return (f"导出 {preview['source']}：{preview['entry_count']} 项，共 {preview['total_bytes']} 字节。"
            f"文件名示例：{names}。跳过 {len(preview['skipped'])} 项（{reasons}）。撤销不会删除 ZIP。")


async def media_export_core(project_id: str, args: dict) -> dict:
    from app.routers import api_agent_tools as api
    from app.services.agent_confirmation import GuardDeadline
    from app.services.agent_media_export_storage import (
        ExportCancelled, ExportQuotaExceeded, ExportSourceUnavailable, MediaExportStorageError,
        discard_project_media_export, write_project_media_export,
    )

    selection = _parse_media_export_570(args)
    store = api._app_main.FIREFLY_PROJECT_STORE
    if store is None:
        raise agent_error(404, 'PROJECT_NOT_FOUND', 'Project does not exist')
    try:
        canvas, _ = store.agent_inverse_snapshot(project_id)
    except ProjectNotFound as exc:
        raise agent_error(404, 'PROJECT_NOT_FOUND', 'Project does not exist') from exc
    context, origin = bind_update_context(project_id, _EXPORT_TOOL, canvas)
    if context.args != args:
        raise invalid('Arguments do not match the bound export operation')
    bound = await asyncio.to_thread(_plan_media_export_570, store, project_id, canvas, selection)
    preview = bound.preview()
    if not bound.entries:
        return {'success': False, 'entry_count': 0, 'total_bytes': 0, 'skipped': preview['skipped']}

    deadline = GuardDeadline(time.monotonic() + EXPORT_APPROVAL_SECONDS, time.monotonic)
    decision = await api.request_confirmation_core(
        project_id, context.agent_node_id, _EXPORT_TOOL,
        {'export_preview': preview}, _export_approval_message_570(preview),
        api.AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS, allow_automatic=False,
        prepared_target_node_ids=list(bound.target_ids), guard_deadline=deadline,
    )
    if not decision.get('approved'):
        if decision.get('reason') == 'pending':
            return decision
        if decision.get('reason') == 'rejected':
            raise agent_error(409, 'CONFIRM_REJECTED', 'User declined the export', retryable=False)
        raise _export_stale_570()
    if deadline.expired():
        raise _export_stale_570()
    cancelled = threading.Event()

    def export_stopped_570():
        return cancelled.is_set() or (origin is not None and not origin.valid())

    def validate_bound_export_570():
        try:
            current, _ = store.agent_inverse_snapshot(project_id)
            if not has_update_actor(current, context.agent_node_id) or export_stopped_570():
                raise _export_stale_570()
            if _plan_media_export_570(store, project_id, current, selection).signature() != bound.signature():
                raise _export_stale_570()
        except ProjectNotFound as exc:
            raise _export_stale_570() from exc

    worker = asyncio.create_task(asyncio.to_thread(write_project_media_export, store, project_id, context.op_id,
                                                   bound.entries, validate=validate_bound_export_570,
                                                   cancelled=export_stopped_570))
    try:
        archive = await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancelled.set()
        outcome, = await asyncio.gather(worker, return_exceptions=True)
        if not isinstance(outcome, BaseException):
            await asyncio.to_thread(discard_project_media_export, store, project_id, context.op_id)
        raise
    except (ExportCancelled, ExportSourceUnavailable) as exc:
        raise _export_stale_570() from exc
    except ExportQuotaExceeded as exc:
        raise invalid('The ZIP exceeds the project export storage limit') from exc
    except (MediaExportStorageError, OSError) as exc:
        raise agent_error(500, 'INTERNAL_ERROR', 'Export could not be written', retryable=False) from exc

    effect = {'kind': 'media_export', 'export_id': archive.export_id, 'filename': archive.filename,
              'entry_count': archive.entry_count, 'total_bytes': archive.total_bytes,
              'download_url': f'/api/projects/{project_id}/agent/media/exports/{archive.export_id}/download'}
    record = {'op_id': context.op_id, 'turn_id': context.turn_id, 'agent_node_id': context.agent_node_id,
              'tool': _EXPORT_TOOL, 'args': args, 'before': [], 'after': [], 'touched_node_ids': [],
              'created_at': datetime.now(timezone.utc).isoformat(), 'irreversible_effects': [effect], 'undone': False}
    if export_stopped_570():
        await asyncio.to_thread(discard_project_media_export, store, project_id, context.op_id)
        raise _export_stale_570()
    try:
        api._append_effect_preflight(store, project_id, record)
    except Exception as exc:
        await asyncio.to_thread(discard_project_media_export, store, project_id, context.op_id)
        raise agent_error(500, 'INTERNAL_ERROR', 'Export journal could not be settled', retryable=False) from exc
    return {**effect, 'success': True, 'op_id': context.op_id, 'skipped': preview['skipped']}
