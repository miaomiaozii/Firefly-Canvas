"""Router: /api/project-library domain (auto-split from main.py)."""
from __future__ import annotations
import sys as _sys
import os as _os
import logging

logger = logging.getLogger(__name__)
_app_main = _sys.modules.get(_os.environ.get('FIREFLY_MAIN_MODULE', '')) or _sys.modules.get('main') or _sys.modules['__main__']
import asyncio
import os
import json
import re
import time
import base64
import shutil
import uuid
import hashlib
from contextlib import ExitStack
from dataclasses import replace
from firefly_json_io import write_json_atomic
import mimetypes
from typing import Any, Optional
from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from PIL import ImageOps
from pydantic import BaseModel, Field, ValidationError
from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from local_edit import FLIP_DIRECTIONS, composite_model_mask, resize_rgba
from io import BytesIO
from app.core import (AIReference, Any, BackgroundTask, BaseModel, CANVAS_TASKS, CANVAS_TASK_LOCK, CanvasMutationBatch, CanvasVideoRequest, Dict, FLY_IMPORT_UPLOAD_LOCK, Field, FileResponse, FireflyProjectCreateRequest, Future, GLOBAL_LOOP, HTTPException, Image, ImageGenerationRequest, InvalidMutation, JSONResponse, LLM_MESSAGE_MAX_LENGTH, LimitedFlyMultipartParser, List, Lock, Mapping, ModelRoutingError, MultiPartException, MultiPartParser, NODE_TYPE_CONVERSATION, NODE_TYPE_IMAGE, NODE_TYPE_LOCAL_EDIT, NODE_TYPE_PROMPT, NODE_TYPE_TASK, ONLINE_IMAGE_PROMPT_MAX_LENGTH, ONLINE_IMAGE_REFERENCE_MAX, ONLINE_VIDEO_REFERENCE_MAX, Optional, PHOTOSHOP_ROUND_TRIP_LOCK, PHOTOSHOP_ROUND_TRIP_MAX_MEDIA_BYTES, PHOTOSHOP_ROUND_TRIP_MAX_REQUESTS, PHOTOSHOP_ROUND_TRIP_REQUESTS, PHOTOSHOP_ROUND_TRIP_RETENTION_MS, PROJECT_AGENT_ADMISSION_LOCK, PROJECT_AGENT_EXECUTION_LOCKS, PROJECT_AGENT_EXECUTION_LOCKS_GUARD, PROJECT_AGENT_FUTURES, PROJECT_AGENT_MAX_PER_PROJECT, PROJECT_AGENT_RUNNING_IDS, PROJECT_AGENT_TASKS, PROJECT_AGENT_TASKS_LOCK, PROJECT_CONVERSATION_TASKS, PROJECT_CONVERSATION_TASKS_LOCK, PROJECT_IMAGE_GENERATION_FUTURES, PROJECT_IMAGE_GENERATION_MAX_PENDING, PROJECT_IMAGE_GENERATION_MAX_PER_PROJECT, PROJECT_IMAGE_GENERATION_ORPHANS, PROJECT_LIBRARY_SWITCH_LOCK, PROJECT_MEDIA_ADAPTER_PROJECT, PROJECT_MEDIA_IMPORT_FUTURES, PROJECT_MEDIA_IMPORT_MAX_PENDING, PROJECT_MEDIA_IMPORT_TASKS, PROJECT_MEDIA_IMPORT_TASKS_LOCK, PROJECT_VIDEO_CANDIDATE_INCOMPATIBLE_KEY, PROJECT_VIDEO_GENERATION_FUTURES, PROJECT_VIDEO_GENERATION_ORPHANS, Path, PhotoshopRoundTripCreateRequest, PhotoshopRoundTripReturnRequest, ProjectHistoryDeleteRequest, ProjectImageGenerationRequest, ProjectLocalEditRequest, ProjectMediaImportActive, ProjectMediaImportRequest, ProjectNotFound, ProjectOriginalDeleteRequest, ProjectStore, ProjectStoreError, ProjectVideoGenerationRequest, Request, RevisionConflict, StarletteUploadFile, Tuple, VIDEO_PROMPT_MAX_LENGTH, VideoGenerationRequest, _AGENT_FORBIDDEN_VALUE_TOKENS, _AGENT_IMAGE_PARAM_SCHEMA, _AGENT_PROMPT_PARAM_SCHEMA, _AGENT_TASK_INPUT_KEYS, _AGENT_VIDEO_PARAM_SCHEMA, _agent_clean_params, _agent_execution_tasks_from_plan, _agent_find_task_node, _agent_forbidden_value, _agent_memory_task_active, _agent_nodes_by_id, _agent_normalize_task, _agent_plan_from_node, _agent_plan_hash, _agent_plan_response, _agent_public_task, _agent_recovery_payload, _agent_task_canonical, _agent_task_layout, _agent_task_specs, _ensure_photoshop_loopback, _local_upload_kind_ext, _os, _photoshop_protocol_error, _photoshop_public_request, _photoshop_reset_processing, _photoshop_validate_display_name, _photoshop_validate_media_type, _sys, acquire_fly_import_slot, apply_angle_preset, as_rgba, asyncio, base64, canvas_has_pending_conversation, composite_preserve, composite_rect, content_type_for_path, conversation_node_by_id, conversation_task_response, conversation_task_snapshot, copy, encode_png, ensure_project_image_generation_executor, ensure_project_media_import_executor, ensure_same_origin_request, extract_images, extract_task_id_from_text, forget_project_conversation_ready_result, forget_project_conversation_task, functools, hashlib, httpx, inspect, is_agnes_provider, is_apimart_provider, is_runninghub_provider, is_volcengine_provider, is_yuli_provider, json, mimetypes, nullcontext, os, parse_size_pair, project_agent_execution_lock, project_agent_node, project_canvas_video_payload, project_has_active_image_generation, project_has_active_media_import, project_has_active_video_generation, project_has_recoverable_conversation_sidecars, project_lifecycle_lock, project_media_adapter_reference, project_video_candidate_preflight_incompatible_parameters, project_video_mark_candidate_incompatible, public_project_media_import_task, rasterize_preserve_mask, re, require_project_media_adapter_scope, reserve_project_image_task, reserve_project_video_task, runninghub_configured_video_model_definition, runninghub_is_image_to_video, runninghub_video_incompatible_parameters, selection_json, shutil, tempfile, time, urllib, uuid, validate_generated_image, validate_generated_video, validate_project_media_source)
from app.core import _AGENT_FORBIDDEN_VALUE_TOKENS, _AGENT_IMAGE_PARAM_SCHEMA, _AGENT_PROMPT_PARAM_SCHEMA, _AGENT_TASK_INPUT_KEYS, _AGENT_VIDEO_PARAM_SCHEMA, _agent_clean_params, _agent_execution_tasks_from_plan, _agent_find_task_node, _agent_forbidden_value, _agent_memory_task_active, _agent_nodes_by_id, _agent_normalize_task, _agent_plan_from_node, _agent_plan_hash, _agent_plan_response, _agent_public_task, _agent_recovery_payload, _agent_task_canonical, _agent_task_layout, _agent_task_specs, _ensure_photoshop_loopback, _local_upload_kind_ext, _photoshop_protocol_error, _photoshop_public_request, _photoshop_reset_processing, _photoshop_validate_display_name, _photoshop_validate_media_type, image_generation_task_timeout_seconds, ProjectOriginalProjectWideRequest, ProjectOriginalRestoreRequest
from app.media_responses import SafeMediaFileResponse, media_response_headers
from app.media_types import TRACKED_IMAGE_OUTPUT_FORMATS, sniff_media_type
from app.services.agent_host import agent_host_manager
from app.services.agent_errors import agent_error
from app.services.agent_refs import with_role_prefix
from app.services.canvas_image_selection import require_canvas_image_provider, route_canvas_image
from app.services.canvas_viewport import invalidate_project
from app.services.media import is_explicit_image_mask
from app.services.misc import run_routed_image_candidate
from app.services.projects import is_persisted_local_edit_mask, project_image_references, require_project_image_reference
from app.services.project_image_tools import ImageToolError, MAX_BATCH_BYTES, MAX_IMAGE_BYTES, render_image
from app.services import generation as _image_generation, receive_estimates
from app.services.generation import (
    IMAGE_POLL_RECEIPT,
    _preflight_project_video_candidates,
    extract_image,
    image_task_url_for_provider,
    wait_for_image_task,
    open_reference_preparation as _open_reference_preparation,
    project_video_candidate_execution_incompatible_parameters,
    project_video_candidate_inline_reference_kinds,
    snapshot_reference_preparation as _snapshot_reference_preparation,
)
from app.services.image_request_budget import report_note as _report_note
from app.services.image_transport import CandidateTransport, shared_tls_context
from app.services.generation_failures import AGENT_IMAGE_ACCEPTED, AGENT_IMAGE_ATTEMPT, ImageSubmitNotSent, MultipartSizeFailure, SoonH3SubmitRejected, UpstreamImageFailure, describe_failure, provider_failure, redact_failure_detail, sensitive_provider_values
from app.services.multipart_edit_budget import multipart_edit_budget_scope
from app.core import SAME_ORIGIN_DETAIL, _reserve_project_video_under_lifecycle_lock, is_registered_conversation_user_message
from app.project_activity import (
    ProjectCleanupActive,
    assert_project_owner_admissible,
    project_cleanup_lease,
    project_has_active_download,
    project_owner_admission,
)
from app.project_downloads import ProjectMediaFileResponse
from app.services.result_downloads import downloads, provider_identity, result_metadata, ResultLinkExpired, ResultRecoveryPending, EXPIRED
from app.project_sessions import project_has_open_session
from firefly_generation import SOON_RUNWARE_NB3_MODEL, is_soon_native_layer_split_route
from app.services import image_actions, layer_split_results
from app.services.layer_split import build_layer_split_prompt
from firefly_projects import (
    CleanupDrift, HistoryTaskInProgress, MissingMutationMedia, ProjectDocumentUnavailable,
    ProjectImageReferenceError, _read_json, image_result_detachment_reason,
)
from app.services.agent_ops_async import run_blocking_to_completion
from app.services.project_history_settlement import image_candidate_timeout, settle_with_readable_history
from app.services import soon_native_recovery
from app import soon_h3_usage
from firefly_withdrawn_refs import AUTO_ARCHIVED_REFS, historical_image_retry_hint
from app.routers import api_image_task_query as _api_image_task_query
from app.routers.api_ai import _MAX_UPLOAD_BYTES
_from_main_names = ['FIREFLY_PROJECT_STORE', 'FLY_MAX_PACKAGE_BYTES', 'LOCAL_UPLOAD_DIR', 'PROJECT_AGENT_MAX_PENDING', 'PROJECT_AGENT_MAX_PER_NODE', 'PROJECT_MEDIA_IMPORT_MAX_PER_PROJECT', 'PROJECT_VIDEO_REFERENCE_INLINE_MAX_BYTES', '_agent_active_counts', '_agent_apply_mutations', '_agent_mark_recovered_uncertain', '_agent_result_node', '_agent_submit_task', '_agent_task_node', '_local_upload_item', '_photoshop_mark_returned', '_photoshop_prune_requests_locked', '_photoshop_request_snapshot', 'archive_project_generated_image', 'archive_project_generated_video', 'cleanup_project_generation_orphans', 'execute_canvas_video', 'execute_project_video_generation', 'export_project_package', 'finalize_visible_project_conversation_terminal', 'forget_project_conversation_durable', 'generate_ai_image', 'generate_project_video', 'generate_video_preview_image', 'get_api_provider', 'load_api_providers', 'local_edit_adapter', 'manager', 'now_ms', 'output_file_from_url', 'persist_project_conversation_pending', 'preflight_project_video_providers', 'project_agent_cancel_task', 'project_agent_connected_inputs', 'project_agent_retry_task', 'project_has_active_conversation', 'project_image_references', 'project_lifecycle_store_call', 'project_media_adapter_path', 'project_media_source_path', 'project_store_call', 'project_video_adapter_incompatible_parameters', 'project_video_all_references', 'project_video_references', 'provider_env_key_value', 'reserve_project_media_import', 'route_image_generation', 'route_video_generation', 'run_project_image_task', 'run_project_video_task', 'runninghub_api_key', 'runninghub_model_definition', 'runninghub_wallet_key_value', 'schedule_project_conversation_task', 'video_adapter_incompatible_parameters']
import app.services as _svc
from app.services.agents import _has_active_project_conversation
from app.services.generation import copy_project_media_to_global_library
from app.services.video_batch_receipts import (
    VIDEO_BATCH_RECEIPT_REQUIRED,
    is_video_batch,
    new_video_batch,
    published_video_batch,
    video_batch_pending,
    video_batch_recoverable,
    video_batch_unpublished,
)
from app.services.media import VideoPreviewExtractionError, build_project_media_preview, reserve_project_media_import as _reserve_media_import
from app.services.providers import _soon_reference_edit_provider, _soon_url_auto_provider, load_upstream_direct
from app.services.upstream_http import create_upstream_async_client as _create_upstream_async_client
for _nm in _from_main_names:
    _v = getattr(_app_main, _nm, None)
    if _v is None:
        _v = getattr(_svc, _nm, None)
    globals()[_nm] = _v

router = APIRouter()

PROJECT_EXPORTS_LOCK = Lock()
PROJECT_ACTIVE_EXPORTS: Dict[str, int] = {}

class ProjectTrashRestoreRequest(BaseModel):
    asset_id: str
    base_revision: int = Field(ge=0)


class ProjectVersionRestoreRequest(BaseModel):
    base_revision: int = Field(ge=0, strict=True)
    plan_token: str = Field(min_length=1, max_length=128)


def _normalize_generation_size_params(payload: Any, *, code: str, message: str) -> tuple:
    """Normalize empty size/resolution/aspect_ratio strings to None so they're treated
    as "not specified" rather than invalid values. The frontend sends empty strings for
    size/resolution/aspect_ratio when outpainting (扩图), and the routing logic only
    accepts None as "unspecified"."""
    size = (payload.size or '').strip() or None
    width, height = (payload.width, payload.height)
    parsed_width, parsed_height = parse_size_pair(size or '')
    if width is None:
        width = parsed_width or None
    if height is None:
        height = parsed_height or None
    if parsed_width and width != parsed_width or (parsed_height and height != parsed_height):
        raise HTTPException(status_code=400, detail={'code': code, 'message': message, 'incompatible_parameters': ['size', 'width', 'height']})
    aspect_ratio = (payload.aspect_ratio or '').strip() or None
    resolution = (payload.resolution or '').strip() or None
    return (size, width, height, aspect_ratio, resolution)

def project_image_request(payload: ProjectImageGenerationRequest) -> ImageGenerationRequest:
    if payload.image_parameters:
        split = payload.image_parameters.layer_split
        matting = payload.image_parameters.matting
        single = matting and len(matting.objects) == 1
        upscale = payload.image_parameters.upscale
        if (payload.n != 1 or len(payload.reference_asset_ids) != 1 or any(payload.reference_roles)
                or payload.routing_mode != 'manual' or not payload.model or payload.angle_preset not in ('none', '')
                or getattr(payload, 'loop_intent', None)):
            raise HTTPException(status_code=400, detail='图片操作只允许单张原图，不支持遮罩、附加参考图或其他生图选项')
        if upscale:
            side = int(upscale.target[0]) * 1024
            if (payload.background or payload.output_format or payload.resolution != upscale.target
                    or payload.size != f'{side}x{side}' or payload.aspect_ratio != '1:1' or payload.quality != 'auto'):
                raise HTTPException(status_code=400, detail='AI 放大仅指定目标档位，不能修改画幅或输出格式。')
        elif payload.image_parameters.svg_layering:
            if (payload.background or payload.output_format or payload.resolution != '2k'
                    or payload.size != '2048x2048' or payload.aspect_ratio != '1:1' or payload.quality != 'auto'):
                raise HTTPException(status_code=400, detail='分层 SVG 仅支持原生 2K，画幅跟随原图。')
        elif single:
            if (payload.background, payload.output_format, payload.resolution) != ('transparent', 'png', '1k'):
                raise HTTPException(status_code=400, detail='单物体抠图需要 1K 透明 PNG')
        elif payload.background not in ('', 'default') or payload.output_format or (matting and payload.resolution != '2k'):
            raise HTTPException(status_code=400, detail='图层输出使用原生 2K，不支持指定背景或图片格式')
        if split and (len(split.names) > split.count or any(len(name) > 120 or '\x00' in name for name in split.names)):
            raise HTTPException(status_code=400, detail='图层名不能多于请求层数，每个名称最多 120 个字符')
    if payload.media_type != 'image':
        raise HTTPException(status_code=400, detail={'code': 'unsupported_media_type', 'message': '图片生成任务的媒体类型必须是 image', 'incompatible_parameters': ['media_type']})
    if payload.routing_mode not in {'auto', 'manual'}:
        raise HTTPException(status_code=400, detail='路由模式必须是 auto 或 manual')
    if payload.n < 1 or payload.n > 8:
        raise HTTPException(status_code=400, detail='单次生图数量必须在 1 到 8 之间')
    if len(payload.reference_asset_ids) > ONLINE_IMAGE_REFERENCE_MAX:
        raise HTTPException(status_code=400, detail={'code': 'no_compatible_image_model', 'message': '参考图片数量超过应用安全上限', 'incompatible_parameters': ['reference_count']})
    if payload.reference_roles and len(payload.reference_roles) != len(payload.reference_asset_ids):
        raise HTTPException(status_code=400, detail='参考图角色必须和上传列表对应')
    size, width, height, aspect_ratio, resolution = _normalize_generation_size_params(
        payload, code='inconsistent_image_dimensions', message='size 与 width/height 不一致'
    )
    return ImageGenerationRequest(prompt=payload.prompt, size=size, width=width, height=height, aspect_ratio=aspect_ratio, resolution=resolution, reference_asset_ids=tuple(payload.reference_asset_ids), media_type=payload.media_type, quality=payload.quality, count=payload.n)

def project_video_request(payload: ProjectVideoGenerationRequest) -> VideoGenerationRequest:
    if payload.media_type != 'video':
        raise HTTPException(status_code=400, detail={'code': 'unsupported_media_type', 'message': '视频生成任务的媒体类型必须是 video', 'incompatible_parameters': ['media_type']})
    if payload.routing_mode not in {'auto', 'manual'}:
        raise HTTPException(status_code=400, detail='路由模式必须是 auto 或 manual')
    if payload.routing_mode == 'manual' and (not (payload.provider_id or payload.model)):
        raise HTTPException(status_code=400, detail='手动路由至少需要固定服务商或模型')
    if payload.n < 1 or payload.n > 4:
        raise HTTPException(status_code=400, detail='单次视频数量必须在 1 到 4 之间')
    reference_groups = (('image_reference_count', payload.image_reference_asset_ids), ('video_reference_count', payload.video_reference_asset_ids), ('audio_reference_count', payload.audio_reference_asset_ids))
    for parameter, asset_ids in reference_groups:
        if len(asset_ids) > ONLINE_VIDEO_REFERENCE_MAX:
            raise HTTPException(status_code=400, detail={'code': 'no_compatible_video_model', 'message': '参考素材数量超过应用安全上限', 'incompatible_parameters': [parameter]})
    size, width, height, aspect_ratio, resolution = _normalize_generation_size_params(
        payload, code='inconsistent_video_dimensions', message='size 与 width/height 不一致'
    )
    return VideoGenerationRequest(prompt=payload.prompt, size=size, width=width, height=height, aspect_ratio=aspect_ratio, resolution=resolution, duration=payload.duration, image_reference_asset_ids=tuple(payload.image_reference_asset_ids), video_reference_asset_ids=tuple(payload.video_reference_asset_ids), audio_reference_asset_ids=tuple(payload.audio_reference_asset_ids), media_type=payload.media_type, quality=payload.quality, count=payload.n, seed=payload.seed, enhance_prompt=payload.enhance_prompt, enable_upsample=payload.enable_upsample, watermark=payload.watermark, camera_fixed=payload.camera_fixed, return_last_frame=payload.return_last_frame, generate_audio=payload.generate_audio)

def project_video_references(project_id: str, asset_ids: List[str], kind: str) -> List[Dict[str, Any]]:
    references = []
    for index, asset_id in enumerate(asset_ids):
        try:
            record = _app_main.project_store_call('media_record', project_id, asset_id)
        except ProjectNotFound as exc:
            raise ProjectStoreError(f'参考资源不属于当前项目: {asset_id}') from exc
        if record.get('kind') != kind:
            raise ProjectStoreError(f"参考资源不是{ {'image': '图片', 'video': '视频', 'audio': '音频'}[kind]}: {asset_id}")
        source_path = Path(str(record.get('path') or '')).resolve()
        if not source_path.is_file():
            raise ProjectNotFound(f'项目媒体不存在: {asset_id}')
        references.append({'asset_id': asset_id, 'kind': kind, 'name': record.get('name') or f'reference-{index + 1}', 'mime': record.get('mime_type') or 'application/octet-stream', 'path': str(source_path), 'adapter_url': project_media_adapter_reference(project_id, asset_id)})
    return references

def project_video_all_references(project_id: str, payload: ProjectVideoGenerationRequest) -> List[Dict[str, Any]]:
    return [*project_video_references(project_id, payload.image_reference_asset_ids, 'image'), *project_video_references(project_id, payload.video_reference_asset_ids, 'video'), *project_video_references(project_id, payload.audio_reference_asset_ids, 'audio')]

def project_agent_connected_inputs(project_id: str, canvas: Mapping[str, Any], node_id: str) -> Dict[str, Any]:
    """Read only prompt/media nodes on direct incoming input edges.

    In particular, this intentionally does not walk a graph, inspect the
    project's other nodes, or trust asset URLs supplied by the client.  Every
    media identifier is resolved through the owning ProjectStore before it is
    admitted to the plan.
    """
    nodes = _agent_nodes_by_id(canvas)
    source_ids: List[str] = []
    for edge in canvas.get('connections') or []:
        if not isinstance(edge, dict):
            continue
        target = edge.get('to') or edge.get('target') or edge.get('toNode') or edge.get('targetNodeId')
        source = edge.get('from') or edge.get('source') or edge.get('fromNode') or edge.get('sourceNodeId')
        kind = str(edge.get('kind') or 'flow')
        if str(target or '') == str(node_id) and source and (kind in {'input', 'flow'}):
            source_ids.append(str(source))
    prompts: List[str] = []
    prompt_node_ids: List[str] = []
    media: List[Dict[str, Any]] = []
    seen_assets: set[str] = set()
    for source_id in source_ids:
        source = nodes.get(source_id)
        if not isinstance(source, dict):
            continue
        source_type = str(source.get('type') or '')
        if source_type == NODE_TYPE_PROMPT:
            text = str(source.get('text') or source.get('prompt') or '').strip()
            if text:
                prompts.append(text[:ONLINE_IMAGE_PROMPT_MAX_LENGTH])
                prompt_node_ids.append(source_id)
            continue
        if source_type not in {'', 'image', NODE_TYPE_IMAGE}:
            continue
        for item in source.get('images') or []:
            if not isinstance(item, dict):
                continue
            asset_id = str(item.get('asset_id') or '').strip()
            if not asset_id or asset_id in seen_assets:
                continue
            try:
                record = _app_main.project_store_call('media_record', project_id, asset_id)
            except ProjectNotFound as exc:
                raise HTTPException(status_code=400, detail={'code': 'agent_input_media_missing', 'message': f'Agent 的输入媒体不属于当前项目: {asset_id}'}) from exc
            except ProjectStoreError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            expected_kind = str(item.get('kind') or record.get('kind') or '').strip().lower()
            actual_kind = str(record.get('kind') or '').strip().lower()
            if expected_kind not in {'image', 'video', 'audio'} or expected_kind != actual_kind:
                raise HTTPException(status_code=400, detail={'code': 'agent_input_media_kind_mismatch', 'message': f'Agent 输入媒体类型不匹配: {asset_id}'})
            seen_assets.add(asset_id)
            media.append({'asset_id': asset_id, 'kind': actual_kind, 'name': str(record.get('name') or item.get('name') or asset_id)[:160]})
    return {'prompt': '\n\n'.join(prompts).strip(), 'prompts': prompts, 'prompt_node_ids': prompt_node_ids, 'media': media}

async def generate_project_video(request_snapshot: VideoGenerationRequest, route, references: List[Dict[str, Any]], provider: Optional[Mapping[str, Any]]=None, on_provider_task=None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Adapt project-owned references to the existing online video adapters."""
    legacy_payload = project_canvas_video_payload(request_snapshot, route.provider_id, route.model, references)
    requested_count = max(1, int(request_snapshot.count or 1))
    candidates = []
    raw_results = []
    for _ in range(requested_count):
        result = await _app_main.execute_canvas_video(legacy_payload, provider, on_provider_task=on_provider_task) if provider is not None else await _app_main.canvas_video(legacy_payload)
        videos = [str(value or '').strip() for value in result.get('videos') or [] if str(value or '').strip()]
        if not videos:
            raise ProjectStoreError('在线模型没有返回视频')
        candidates.extend(({'type': 'url', 'value': value, 'mime_type': content_type_for_path(value)} for value in videos))
        if isinstance(result, dict):
            raw_results.append(result.get('raw') if isinstance(result.get('raw'), dict) else {})
    raw = raw_results[0] if requested_count == 1 else {'results': raw_results}
    return (candidates, raw)

async def execute_project_video_generation(project_id: str, request_snapshot: VideoGenerationRequest, route, references: List[Dict[str, Any]], provider: Optional[Mapping[str, Any]]=None, on_provider_task=None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Run one adapter call inside a task-owned project-media capability scope."""
    clean_project_id = str(project_id or '').strip()
    if not clean_project_id:
        raise ProjectStoreError('在线视频任务缺少项目标识')
    scope_token = PROJECT_MEDIA_ADAPTER_PROJECT.set(clean_project_id)
    try:
        for item in references:
            adapter_url = item.get('adapter_url') or ''
            require_project_media_adapter_scope(adapter_url)
            project_media_adapter_path(adapter_url, item.get('kind') or '')
        if provider is None:
            return await _app_main.generate_project_video(request_snapshot, route, references, on_provider_task=on_provider_task)
        return await _app_main.generate_project_video(request_snapshot, route, references, provider=provider, on_provider_task=on_provider_task)
    finally:
        PROJECT_MEDIA_ADAPTER_PROJECT.reset(scope_token)

PROJECT_IMAGE_PROGRESS_PHASES = {
    'queued': (0, '排队'),
    'preparing_reference': (1, '准备参考图'),
    'uploading': (2, '上传'),
    'provider_generating': (3, '模型生成'),
    'retrieving': (3, soon_native_recovery.RETRIEVING_LABEL),
    'receiving': (4, '接收结果'),
    'downloading': (4, '图已生成，下载中'),
    'saving': (5, '写入画布'),
    'completed': (6, '已完成'),
    'cancelled': (6, '已取消'),
    'timeout': (6, '已超时'),
}
# soon 原生格子回报的这两个阶段只属于发出它的那一格（#720/#726）。其他适配器的同名阶段带着任务级细节
# （fal 排队位次等），仍按任务级进度上报。
_CANDIDATE_SCOPED_PHASES = frozenset({'provider_generating', 'retrieving'})


def update_project_image_task_progress(task_id: str, phase: str, **details):
    phase_value = str(phase or '').strip()
    if phase_value not in PROJECT_IMAGE_PROGRESS_PHASES:
        return
    now = _app_main.now_ms()
    phase_index, label = PROJECT_IMAGE_PROGRESS_PHASES[phase_value]
    with CANVAS_TASK_LOCK:
        task = CANVAS_TASKS.get(task_id)
        if not isinstance(task, dict):
            return
        previous = task.get('progress') if isinstance(task.get('progress'), dict) else {}
        previous_index = int(previous.get('phase_index') or 0)
        # 接收中途断流后切到按号取回，不能把已经停止的传输继续显示为「接收结果」。
        cut_to_retrieval = (phase_value == 'retrieving' and previous.get('native_response')
                            and details.get('candidate_phases') == ['retrieving'])
        # 同批先归档的候选能把任务推到 saving，剩余候选仍需显示原生接收量。
        phases = details.get('candidate_phases', previous.get('candidate_phases')) or ()
        estimate = details.get('estimated_bytes', previous.get('estimated_bytes'))
        if phase_index >= 6 or 'receiving' not in phases or details.get('bytes_total'):
            estimate = None
        if phase_index < previous_index and not cut_to_retrieval:
            # #733：任务阶段不能倒退，但其他候选仍在推进，必须保留它们实时的阶段和字节数。
            for key in ('bytes_done', 'bytes_total', 'current', 'total'):
                if details.get(key) is not None:
                    previous[key] = max(0, int(details[key]))
            if details.get('candidate_phases') is not None:
                previous['candidate_phases'] = [str(item) for item in details['candidate_phases']][:32]
            if estimate:
                previous['estimated_bytes'] = estimate
            else:
                previous.pop('estimated_bytes', None)
            if details.get('failed'):
                previous['failed'] = True
            task['progress'] = previous
            task['updated_at'] = time.time()
            return
        started_at = int(previous.get('started_at') or round(float(task.get('created_at') or time.time()) * 1000))
        progress = {
            'phase': phase_value,
            'label': label,
            'phase_index': phase_index,
            'phase_count': 6,
            'started_at': started_at,
            'phase_started_at': int(previous.get('phase_started_at') or now) if phase_index == previous_index else now,
            'elapsed_ms': max(0, now - started_at),
        }
        for key in ('bytes_done', 'bytes_total', 'current', 'total'):
            if details.get(key) is not None:
                progress[key] = max(0, int(details[key]))
            elif key in previous and not (previous.get('native_response') and phase_value != 'receiving' and not estimate):
                # 参考图上传等更新不能把已写入的每格进度抹掉。
                progress[key] = previous[key]
        if phase_value == 'receiving' and (details.get('native_response') or previous.get('native_response')):
            progress['native_response'] = True
        if details.get('candidate_phases') is not None:
            progress['candidate_phases'] = [str(phase) for phase in details['candidate_phases']][:32]
        elif previous.get('candidate_phases') is not None:
            progress['candidate_phases'] = list(previous['candidate_phases'])
        if estimate:
            progress['estimated_bytes'] = estimate
        if details.get('failed'):
            progress['failed'] = True
        elif previous.get('failed'):
            progress['failed'] = True
        task['progress'] = progress
        task['updated_at'] = time.time()


def fail_project_image_task_progress(task_id: str):
    with CANVAS_TASK_LOCK:
        task = CANVAS_TASKS.get(task_id)
        if not isinstance(task, dict):
            return
        progress = dict(task.get('progress') or {})
        started_at = int(progress.get('started_at') or round(float(task.get('created_at') or time.time()) * 1000))
        progress.pop('estimated_bytes', None)
        progress.update({'failed': True, 'elapsed_ms': max(0, _app_main.now_ms() - started_at)})
        task['progress'] = progress


_IMAGE_UNKNOWN = '无法确认服务商是否已完成生成，可能已扣费；系统不会自动重发。'
# A slot the provider already completed only lacks its original; retrieving it never generates again (#682).
_IMAGE_RETRIEVAL = '原图已生成，取回失败，可重新取回（不会重新生成、不扣费）'
_IMAGE_RECEIPT_KIND = 'image-poll-v1'
_MANUAL_IMAGE_POLLS = set()
_LEGACY_IMAGE_POLLS = {}


def _bound_image_receipt(task):
    prior = task.get('history_record') or (task.get('result') or {}).get('history_record') or {}
    return task.get('image_poll') or prior.get('image_poll') or {}


def _image_slot_unresolved(slot):
    return not (slot.get('settled') or slot.get('failure'))


def _image_slot_retrievable(slot):
    return bool(slot.get('completed')) and _image_slot_unresolved(slot)


def _image_slot_outcomes(slots):
    return {index: {'settled': True} if slot.get('settled') else {'failure': slot['failure']}
            for index, slot in slots.items() if not _image_slot_unresolved(slot)}


def _image_failure_summary(descriptions, written, total):
    categories = dict.fromkeys(label for label, _ in descriptions)
    summary = '；'.join(f'{sum(label == category for label, _ in descriptions)} 张图片{category}'
                       for category in categories)
    reasons = '；'.join(dict.fromkeys(reason for _, reason in descriptions))
    return f'{summary}（{written}/{total} 已写回画布）：{reasons}'


def _image_slot_output_key(task_id, index, ordinal):
    return hashlib.sha256(f'{task_id}:{index}:{ordinal}'.encode()).hexdigest()[:32]


def _browser_partial_retry_slots(record):
    if record.get('status') != 'partial_failed':
        return []
    rows = record.get('candidate_outcomes')
    count = (record.get('request_payload') or {}).get('n')
    if not isinstance(rows, list) or type(count) is not int or len(rows) != count:
        return []
    slots = {}
    for row in rows:
        if not isinstance(row, dict) or type(index := row.get('candidate_index')) is not int or index < 0 or index in slots:
            return []
        slots[index] = row
    return [index for index, row in sorted(slots.items())
            if (row.get('status') in {'not_sent', 'failed'} and row.get('possible_charge') is False
                and row.get('retry_eligible') is True and row.get('output_ids') == [])]


def _public_image_task(task):
    slots = _bound_image_receipt(task).get('slots') or {}
    if str(task.get('task_id') or task.get('id') or '').startswith('agent_img_'):
        task = _agent_image_public_snapshot(task)
    return {**task, 'can_recover': bool(task.get('status') in {'failed', 'timeout', 'partial_failed'} and any(
        (slot.get('task_id') or slot.get('download_pending')) and _image_slot_unresolved(slot)
        and (task.get('submission_unknown') or slot.get('completed'))
        for slot in slots.values()))}


def _image_poll_receipt(canvas, task_id):
    for node in canvas.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        for pending in node.get('pendingTasks') or []:
            if not isinstance(pending, dict):
                continue
            receipt = pending.get('provider_task')
            if pending.get('taskId') == task_id and isinstance(receipt, dict) and receipt.get('kind') == _IMAGE_RECEIPT_KIND:
                return receipt
    return None


def _agent_image_public_snapshot(task):
    public = {key: value for key, value in task.items() if key != 'image_poll'}
    for key in ('history_record', 'result'):
        if isinstance(public.get(key), dict):
            public[key] = _agent_image_public_snapshot(public[key])
    node = public.get('final_node')
    if isinstance(node, dict) and isinstance(node.get('pendingTasks'), list):
        public['final_node'] = {**node, 'pendingTasks': [
            {key: value for key, value in pending.items() if key != 'provider_task'}
            if isinstance(pending, dict) else pending for pending in node['pendingTasks']
        ]}
    return public


def _agent_image_receipt(task, canvas):
    receipt = (_image_poll_receipt(canvas, task['id']) if task.get('status') == 'pending'
               else _bound_image_receipt(task))
    if not receipt or receipt.get('kind') != _IMAGE_RECEIPT_KIND:
        return None
    owner = receipt.get('agent_owner')
    if isinstance(owner, dict) and all(task.get(key) and task[key] == owner.get(key) for key in ('op_id', 'source_node_id')):
        return receipt
    return None


def durable_project_image_task(canvas: Mapping[str, Any], task_id: str, *, for_poll: bool = False) -> Optional[Dict[str, Any]]:
    clean_task_id = str(task_id or '').strip()
    # A terminal history record is the durable commit marker.  Read it before a
    # stale pending node so a crash between the two snapshot writes cannot turn
    # an already-paid success into a synthetic restart failure.
    for record in reversed(canvas.get('history') or []):
        if not isinstance(record, dict) or str(record.get('task_id') or record.get('taskId') or '') != clean_task_id:
            continue
        nonterminal = {'running', 'generated_pending_download', 'download_failed'} if for_poll else {'running'}
        if record.get('status') in nonterminal and _image_poll_receipt(canvas, clean_task_id):
            break
        return {
            'id': clean_task_id,
            'task_id': clean_task_id,
            'type': 'project-online-image',
            'project_id': canvas.get('project_id') or canvas.get('project') or '',
            'result_node_id': record.get('result_node_id') or '',
            'status': record.get('status') or 'failed',
            'provider_id': record.get('actual_provider_id') or '',
            'model': record.get('actual_model') or record.get('model') or '',
            'route': copy.deepcopy(record.get('route') or {}),
            'request_payload': copy.deepcopy(record.get('request_payload') or {}),
            'idempotency_key': record.get('idempotency_key') or clean_task_id,
            'error': record.get('error') or '',
            # #758: keep the failed receipt for submission idempotency, not for another retrieval
            # after the user deleted the success record. The original ID stays in history.
            'upstream_task_id': '' if record.get('upstream_retrieved') else record.get('upstream_task_id') or '',
            'history_record': copy.deepcopy(record),
            **{key: record[key] for key in ('source_node_id', 'op_id', AUTO_ARCHIVED_REFS, 'submission_unknown', 'bound_image_poll',
                                            'candidate_outcomes', 'retry_missing_count', 'partial_generation',
                                            'h3_channel', 'h3_usage_estimate') if key in record},
        }
    for node in canvas.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        for pending in node.get('pendingTasks') or []:
            if not isinstance(pending, dict) or str(pending.get('taskId') or '') != clean_task_id:
                continue
            return {
                'id': clean_task_id,
                'task_id': clean_task_id,
                'type': 'project-online-image',
                'project_id': canvas.get('project_id') or canvas.get('project') or '',
                'result_node_id': node.get('id') or '',
                'status': 'pending',
                'provider_id': pending.get('providerId') or '',
                'model': pending.get('model') or '',
                'route': copy.deepcopy(pending.get('route') or {}),
                'request_payload': copy.deepcopy(pending.get('requestPayload') or {}),
                'idempotency_key': pending.get('idempotencyKey') or clean_task_id,
                'created_at': float(pending.get('createdAt') or pending.get('created_at') or time.time()),
                **{key: pending[key] for key in ('source_node_id', 'op_id', AUTO_ARCHIVED_REFS) if key in pending},
            }
    return None


def durable_project_image_task_by_idempotency(
    canvas: Mapping[str, Any],
    idempotency_key: str,
) -> Optional[Dict[str, Any]]:
    clean_key = str(idempotency_key or '').strip()
    if not clean_key:
        return None
    for node in canvas.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        for pending in node.get('pendingTasks') or []:
            if not isinstance(pending, dict) or str(pending.get('idempotencyKey') or '') != clean_key:
                continue
            return durable_project_image_task(canvas, str(pending.get('taskId') or ''))
    for record in canvas.get('history') or []:
        if not isinstance(record, dict) or str(record.get('idempotency_key') or '') != clean_key:
            continue
        return durable_project_image_task(canvas, str(record.get('task_id') or record.get('taskId') or ''))
    return None


def canvas_has_project_image_pending(canvas: Mapping[str, Any], task_id: str) -> bool:
    clean_task_id = str(task_id or '').strip()
    return any(
        str(pending.get('taskId') or '') == clean_task_id
        for node in canvas.get('nodes') or []
        if isinstance(node, dict)
        for pending in node.get('pendingTasks') or []
        if isinstance(pending, dict)
    )


def _history_output_entries(generated_items: Any, kind: str = '') -> List[Dict[str, Any]]:
    """History needs readable names (#224) and callback-stable occurrences (#491)."""
    entries: List[Dict[str, Any]] = []
    for item in generated_items or []:
        if not isinstance(item, dict):
            continue
        asset_id = str(item.get('asset_id') or '')
        if not asset_id:
            continue
        entry: Dict[str, Any] = {'asset_id': asset_id, 'kind': kind or str(item.get('kind') or 'image')}
        name = str(item.get('name') or '').strip()
        if name:
            entry['name'] = name[:160]
        if item.get('output_id'):
            entry['output_id'] = item['output_id']
        for key in ('output_order', 'candidate_index', 'layer_index'):
            if item.get(key) is not None:
                entry[key] = item[key]
        if entry['kind'] == 'image':
            if item.get('svg_attachment'):
                entry['svg_attachment'] = dict(item['svg_attachment'])
            if item.get('client_task_id'):
                for key in ('client_task_id', 'upstream_task_id'):
                    if item.get(key):
                        entry[key] = item[key]
            for key in ('natural_w', 'natural_h'):
                if type(item.get(key)) is int and item[key] > 0:
                    entry[key] = item[key]
            if all(item.get(key) in TRACKED_IMAGE_OUTPUT_FORMATS for key in ('requested_format', 'actual_format')):
                entry.update(requested_format=item['requested_format'], actual_format=item['actual_format'])
            for key in ('has_alpha', 'transparent_missing'):
                if item.get(key) is True:
                    entry[key] = True
            if item.get('recovered_via') == soon_native_recovery.RECOVERED_VIA:
                entry['recovered_via'] = soon_native_recovery.RECOVERED_VIA
        entries.append(entry)
    return entries


def _require_background_route(payload: ProjectImageGenerationRequest, route: Any, hooks: Any = None) -> None:
    from app.services import soon_runware
    if not soon_runware.runware_nb3_transparent(payload.background, payload.output_format):
        return
    # #703 / ADR 0006：透明背景只有 Runware NB3 认；路由落到别处时发任何请求前停下并点名，不静默丢弃。
    provider = (getattr(hooks, 'approved_provider', None) if hooks else None) or get_api_provider(route.provider_id)
    if not (provider and soon_runware.runware_nb3_matches(provider, route.model)):
        raise HTTPException(status_code=400, detail={
            'code': 'incompatible_image_parameters', 'message': '透明背景只支持 Runware 通道的 Nano Banana 3。',
            'incompatible_parameters': ['background'],
        })


def _requested_transparent(request_payload: Any) -> bool:
    # 恢复路径拿到的是落盘 dict，提交路径拿到的是请求模型；旧 payload 没有 background 字段。
    if isinstance(request_payload, Mapping):
        background = request_payload.get('background')
    else:
        background = getattr(request_payload, 'background', '')
    return str(background or '').strip().lower() == 'transparent'


def _flag_missing_transparency(item: Dict[str, Any], request_payload: Any) -> Dict[str, Any]:
    # #703：要了透明却没拿到 alpha 时照常保存、不转码，只打标记交给前端提示。
    if _requested_transparent(request_payload) and not item.get('has_alpha'):
        item['transparent_missing'] = True
    return item


def durable_project_image_result(project_id: str, canvas: Mapping[str, Any], durable: Mapping[str, Any]) -> Dict[str, Any]:
    history_record = copy.deepcopy(durable.get('history_record') or {})
    base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
    image_items = [
        {
            **copy.deepcopy(item),
            'url': base + urllib.parse.quote(str(item.get('asset_id') or ''), safe=''),
        }
        for item in history_record.get('outputs') or []
        if isinstance(item, dict) and item.get('asset_id')
    ]
    detached = bool(image_result_detachment_reason(history_record))
    final_node = None if detached else next(
        (item for item in canvas.get('nodes') or [] if item.get('id') == durable.get('result_node_id')),
        None,
    )
    return {
        'prompt': history_record.get('prompt') or '',
        'images': [item['url'] for item in image_items],
        'image_items': image_items,
        'history_recorded': bool(history_record),
        'history_record': history_record,
        **({'history_id': history_record['id']} if history_record.get('status') == 'partial_failed' else {}),
        'project_id': project_id,
        'project_revision': int(canvas.get('revision') or 0),
        'result_node_id': durable.get('result_node_id') or '',
        'final_node': final_node,
        # The browser must not fall back to attaching the response to an undone node.
        **({'project_node_applied': True} if detached else {}),
    }


def recover_project_image_task(
    project_id: str,
    task_id: str,
    *,
    write=None,
    terminal_status: str = 'failed',
    terminal_record=None,
    outputs=(),
    termination_reason: str = 'service_restart_unknown',
    termination_error: str = '服务重启后无法确认任务是否已调用在线模型；为避免重复计费，任务已终止，请显式重试',
    for_retry: bool = False,
    for_download: bool = False,
    for_poll: bool = False,
    lock_held: bool = False,
) -> tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Reconcile one durable task under the project lock after registry loss."""
    # project_lifecycle_lock is not reentrant; lock_held lets a caller check other owners and write in one hold.
    with nullcontext() if lock_held else project_lifecycle_lock(project_id):
        opened = _app_main.project_store_call('open_project', project_id)
        canvas = opened.get('canvas') or {}
        durable = durable_project_image_task(canvas, task_id, for_poll=for_poll)
        if durable is None:
            return opened, None
        receipt = _image_poll_receipt(canvas, task_id)
        if durable.get('status') == 'pending' and receipt and receipt.get('cancel_write_failed'):
            return opened, {**durable, **_uncertain_image_cancel(receipt)}
        if for_download or durable.get('status') in {'generated_pending_download', 'download_failed'}:
            return opened, durable
        if for_retry and not task_id.startswith('agent_img_') and durable['status'] in {'pending', 'failed'}:
            # A provider-less snapshot cannot be retried; don't write a recovery record first.
            require_canvas_image_provider(durable['request_payload'].get('provider_id'))
        if write is None and task_id.startswith('agent_img_') and canvas_has_project_image_pending(canvas, task_id):
            from app.routers.api_agent_tools import recovered_generation_writer
            write = recovered_generation_writer(project_id, durable)
            if write is None:
                return opened, {**durable, 'status': 'cleanup_pending', 'error': 'Cannot prove Agent generation journal ancestry'}
        write = write or _app_main.project_store_call
        if durable.get('status') == 'pending':
            uncertain_cancel = receipt and termination_reason == 'cancel_persistence_failed'
            if receipt and termination_reason == 'service_restart_unknown':
                if _agent_image_receipt(durable, canvas) or any(slot.get('task_id') or slot.get('settled') for slot in receipt['slots'].values()):
                    return opened, durable
                termination_error = _IMAGE_UNKNOWN
            request_payload = copy.deepcopy(durable.get('request_payload') or {})
            failed_at = _app_main.now_ms()
            created_at = round(durable['created_at'] * 1000) if task_id.startswith('agent_img_') else failed_at
            failure_record = {
                'id': receipt['history_id'] if uncertain_cancel else f'generation-{uuid.uuid4().hex}',
                'task_id': task_id,
                'idempotency_key': durable.get('idempotency_key') or task_id,
                'type': 'online-image',
                'status': terminal_status,
                'prompt': request_payload.get('prompt') or '',
                'created_at': created_at,
                'createdAt': created_at,
                'completed_at': failed_at,
                'runMs': max(0, failed_at - created_at),
                'request_payload': request_payload,
                'route': copy.deepcopy(durable.get('route') or {}),
                'result_node_id': durable.get('result_node_id') or '',
                'termination_reason': termination_reason,
                'error': termination_error,
                **({'submission_unknown': True} if termination_error == _IMAGE_UNKNOWN else {}),
                'outputs': _history_output_entries(outputs, 'image'),
                **{key: durable[key] for key in ('source_node_id', 'op_id', AUTO_ARCHIVED_REFS) if key in durable},
            }
            if uncertain_cancel:
                failure_record.update(_uncertain_image_cancel(receipt))
            if terminal_status == 'cancelled':
                canvas = write('cancel_image_generation', project_id, durable['result_node_id'], task_id, failure_record)
            else:
                canvas = write('fail_image_generation', project_id, durable['result_node_id'], task_id,
                               terminal_record or failure_record, require_pending=True,
                               **({'images': list(outputs)} if (terminal_record or {}).get('partial_generation') else {}))
            _app_main.project_store_call('flush', project_id)
            durable = durable_project_image_task(canvas, task_id)
            return {'canvas': canvas}, durable
        if canvas_has_project_image_pending(canvas, task_id):
            history_record = copy.deepcopy(durable.get('history_record') or {})
            if durable.get('status') == 'succeeded':
                canvas = write(
                    'complete_image_generation',
                    project_id,
                    durable.get('result_node_id') or '',
                    copy.deepcopy(history_record.get('outputs') or []),
                    history_record,
                    task_id=task_id,
                    require_pending=True,
                )
            elif durable.get('status') == 'cancelled':
                canvas = write(
                    'cancel_image_generation',
                    project_id,
                    durable.get('result_node_id') or '',
                    task_id,
                    history_record,
                )
            else:
                canvas = write(
                    'fail_image_generation',
                    project_id,
                    durable.get('result_node_id') or '',
                    task_id,
                    history_record,
                    require_pending=True,
                    **({'images': history_record['outputs']} if history_record.get('partial_generation') else {}),
                )
            _app_main.project_store_call('flush', project_id)
            durable = durable_project_image_task(canvas, task_id)
            return {'canvas': canvas}, durable
        return opened, durable


def reap_orphan_project_image_pending(project_id: str) -> Optional[Dict[str, Any]]:
    """Terminate pendingTasks no owner can settle; returns the new canvas, or None if nothing changed.

    Without this a pending entry whose history and download queue are gone stays
    "queued 0s" forever: nothing on the server will ever write its terminal.
    Only project_img_ tasks absent from the download queue, CANVAS_TASKS and history
    qualify; anything still known there may be a paid in-flight task.  agent_img_
    tasks are owned by the Agent journal and are skipped.
    """
    with project_lifecycle_lock(project_id):
        canvas = _app_main.project_store_call('open_project', project_id).get('canvas') or {}
        if canvas.get('history_unavailable'):
            return None
        history_ids = {str(item.get('task_id') or item.get('taskId') or '')
                       for item in canvas.get('history') or [] if isinstance(item, dict)}
        candidates = [
            str(pending.get('taskId') or '')
            for node in canvas.get('nodes') or [] if isinstance(node, dict)
            for pending in node.get('pendingTasks') or [] if isinstance(pending, dict)
            if str(pending.get('taskId') or '').startswith('project_img_')
            and str(pending.get('kind') or 'image') == 'image'
            and not (isinstance(pending.get('provider_task'), dict) and pending['provider_task'].get('kind') == _IMAGE_RECEIPT_KIND)
            and str(pending.get('taskId') or '') not in history_ids
        ]
        reaped = None
        for task_id in candidates:
            with CANVAS_TASK_LOCK:
                if task_id in CANVAS_TASKS:
                    continue
            if downloads(_app_main).find_task(project_id, task_id):
                continue
            opened, _durable = recover_project_image_task(
                project_id, task_id, lock_held=True, termination_reason='orphan_pending',
                termination_error='排队记录已没有对应的任务、历史或下载队列，已自动清理')
            reaped = opened.get('canvas') or reaped
        return reaped


def project_image_idempotency_signature(payload: Any) -> str:
    if isinstance(payload, BaseModel):
        data = payload.model_dump()
    elif isinstance(payload, Mapping):
        data = copy.deepcopy(dict(payload))
    else:
        data = {}
    data.pop('idempotency_key', None)
    data.pop('base_revision', None)
    # #396/#441/#703：缺省的可选元数据不能改变旧持久请求的幂等签名。
    if data.get('loop_intent') is None:
        data.pop('loop_intent', None)
    if not data.get('reference_roles'):
        data.pop('reference_roles', None)
    if not data.get('run_id'):
        data.pop('run_id', None)
    if str(data.get('background') or '').strip().lower() in ('', 'default'):
        data.pop('background', None)
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def ensure_project_image_idempotency_match(existing: Mapping[str, Any], payload: ProjectImageGenerationRequest) -> None:
    existing_payload = existing.get('request_payload')
    if existing_payload and project_image_idempotency_signature(existing_payload) != project_image_idempotency_signature(payload):
        raise HTTPException(status_code=409, detail={
            'code': 'image_generation_idempotency_conflict',
            'message': '同一幂等键已用于不同的生成请求，请创建新的操作',
        })


def project_image_task_cancel_requested(task_id: str) -> bool:
    with CANVAS_TASK_LOCK:
        task = CANVAS_TASKS.get(task_id)
        return bool(
            isinstance(task, dict)
            and (task.get('cancel_requested') or task.get('status') == 'cancelled')
        )


def raise_if_project_image_task_cancelled(task_id: str) -> None:
    if project_image_task_cancel_requested(task_id):
        raise asyncio.CancelledError()


class ImageGenerationTaskTimeout(Exception):
    """任务级硬超时：provider 挂起时终止任务并落 timeout 终态。"""


class VideoGenerationTaskTimeout(Exception):
    """视频任务级硬超时：与图片同一约束——provider 挂起必须到 timeout 终态（#80）。"""


def project_video_task_cancel_requested(task_id: str) -> bool:
    with CANVAS_TASK_LOCK:
        task = CANVAS_TASKS.get(task_id)
        return bool(
            isinstance(task, dict)
            and (task.get('cancel_requested') or task.get('status') == 'cancelled')
        )


class _CandidateWriteFailure(Exception):
    """候选在写回阶段（下载/归档）失败，区别于 provider 生成失败。"""

    def __init__(self, cause):
        super().__init__(str(getattr(cause, 'detail', None) or cause or '未知错误'))
        self.cause = cause


def _candidate_log_id(slot):
    key = str(slot.get('task_id') or '-')
    if not re.fullmatch(r'[\w.-]{1,128}', key, re.ASCII):
        return '-'
    # Runware's locally minted UUID is not an opaque provider credential.
    if slot.get('soon_runware') and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', key):
        return key
    return key if not key.lower().startswith('sk-') and redact_failure_detail(key) == key else '-'


def _candidate_failure_http_status(exc):
    """只取状态码用于日志；异常正文可能带提示词或服务商原文，不能进日志。"""
    for failure in (getattr(exc, 'cause', None), exc, getattr(exc, '__cause__', None)):
        for status in (getattr(failure, 'status', None), getattr(failure, 'status_code', None),
                       getattr(getattr(failure, 'response', None), 'status_code', None)):
            if isinstance(status, int):
                return status
    return None


def project_image_executed_prompt(payload):
    if payload.image_parameters:
        if payload.image_parameters.upscale:
            return ''
        if payload.image_parameters.svg_layering:
            return ('Recreate the reference image as a self-contained layered SVG. Preserve the layout, colors '
                    'and wording. Use named groups, editable text and vector paths. Include a flat PNG preview.')
        if payload.image_parameters.matting:
            return image_actions.matting_prompt(payload.image_parameters.matting)
        split = payload.image_parameters.layer_split
        return build_layer_split_prompt(split.count, split.names)
    return apply_angle_preset(with_role_prefix(payload.prompt, payload.reference_roles), payload.angle_preset)


class _ImageOutcomeUnknown(ProjectStoreError):
    submission_unknown = True


_IMAGE_ACCOUNT_CHANGED = '账号已更换，无法核实。' + _IMAGE_UNKNOWN


def _private_image_poll_path(project_id, history_id, index):
    key = hashlib.sha256(f'{history_id}:{index}'.encode()).hexdigest()
    return _app_main.FIREFLY_PROJECT_STORE.root / project_id / 'private-image-polls' / f'{key}.json'


async def _retire_private_image_polls(project_id, receipt, indexes):
    for index in indexes:
        if not receipt['slots'][str(index)].get('fal'):
            continue
        try:
            path = _private_image_poll_path(project_id, receipt['history_id'], index)
            await asyncio.to_thread(path.unlink, missing_ok=True)
        except OSError:
            logger.warning('已结束的图片查询地址暂未清理')


def _image_poll_route_digest(provider, task_id, model):
    return hashlib.sha256(image_task_url_for_provider(provider, task_id, model=model).encode()).hexdigest()


def _h3_usage_observation(project_id, task_id, index, slot, raw, total):
    if (not slot.get('soon_h3') or not slot.get('task_id') or not isinstance(raw, dict)
            or 'h3_result_usage' not in raw or raw.get('request_id') != slot['task_id']):
        return {}
    fields = soon_h3_usage.history_fields(slot.get('channel', 'fal'), total)
    key = soon_h3_usage.receipt_request_key(project_id, task_id, index, slot)
    if not fields or not key:
        return {}
    return {**fields, 'h3_usage_observations': {str(index): {'request_key': key, 'usage': raw['h3_result_usage']}}}


async def _bound_image_poll_profile(project_id, provider_id, history_id, index, receipt, *, saved_h3_urls=None):
    model = receipt['model']
    task_id = receipt['task_id']
    try:
        provider = _app_main.get_api_provider_exact(provider_id)
    except HTTPException as exc:
        raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED) from exc
    if not isinstance(provider, dict) or provider.get('id') != provider_id:
        raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
    if receipt.get('soon_reference_edit'):
        invocation = _soon_reference_edit_provider(provider, model)
        if invocation is provider:
            raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
        provider = invocation
    else:
        provider = _soon_url_auto_provider(provider, model)
    if receipt.get('soon_runware'):
        from app.services import soon_runware
        if not soon_runware.runware_nb3_matches(provider, model):
            raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
    fal = None
    h3_channel = None
    if receipt.get('fal'):
        if saved_h3_urls is not None and receipt.get('soon_h3'):
            fal = saved_h3_urls
        else:
            try:
                path = _private_image_poll_path(project_id, history_id, index)
                fal = json.loads(await asyncio.to_thread(path.read_text, encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise _ImageOutcomeUnknown('原查询地址已不可用。' + _IMAGE_UNKNOWN) from exc
        if not isinstance(fal, dict) or any(not isinstance(fal.get(key), str)
                                            for key in ('endpoint', 'prefix', 'status', 'result')):
            raise _ImageOutcomeUnknown('原查询地址已不可用。' + _IMAGE_UNKNOWN)
        if receipt.get('soon_h3'):
            from app.services import soon_h3_fal as h3
            h3_channel = receipt.get('channel', 'fal')
            if not h3.matches(provider, model) or receipt.get('fal_digest') != h3.receipt_digest(fal):
                raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
            if (fal.get('channel_mismatch') or h3_channel != h3.model_channel(model)
                    or not h3.receipt_matches(fal, task_id, h3_channel, model)):
                raise _ImageOutcomeUnknown(h3.CHANNEL_MISMATCH)
        else:
            spec = _image_generation.fal_request_spec(provider, model)
            if (
                _image_generation.effective_image_request_mode(provider, model) != 'fal'
                or (spec['endpoint'] or model) != fal['endpoint']
                or spec['path_prefix'] != fal['prefix']
                or not all(_image_generation.fal_same_origin(provider.get('base_url'), fal[key])
                           for key in ('status', 'result'))
            ):
                raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
    try:
        headers = _app_main.api_headers(provider=provider, model=fal['endpoint'] if fal and not receipt.get('soon_h3') else model)
    except HTTPException as exc:
        raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED) from exc
    if h3_channel is not None:
        headers = h3.channel_headers(headers, h3_channel)
    if provider_identity(provider, headers, model=model) != receipt['identity']:
        raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
    if 'route_digest' in receipt and receipt['route_digest'] != _image_poll_route_digest(provider, task_id, model):
        raise _ImageOutcomeUnknown(_IMAGE_ACCOUNT_CHANGED)
    return provider, headers, fal


async def cancel_bound_h3_image_requests(project_id, provider_id, receipt) -> bool:
    """Confirm all unresolved bound cancellations, without retrying or inferring a refund."""
    indexes = [index for index, slot in (receipt.get('slots') or {}).items()
               if slot.get('soon_h3') and slot.get('task_id')]
    unresolved = [index for index in indexes if _image_slot_unresolved(receipt['slots'][index])]
    confirmed = 0
    for index in unresolved:
        try:
            async with asyncio.timeout(5):
                provider, headers, fal = await _bound_image_poll_profile(
                    project_id, provider_id, receipt['history_id'], index, receipt['slots'][index])
                if fal and fal.get('cancel'):
                    async with _image_generation._create_image_transport_client(
                        provider, client_factory=httpx.AsyncClient, target_url=fal['cancel'], direct=load_upstream_direct(),
                        phase_tag='poll', max_upload_retries=0, timeout=5, verify=await shared_tls_context(),
                    ) as client:
                        response = await client.put(fal['cancel'], headers=headers, follow_redirects=False)
                    if response.is_success:
                        confirmed += 1
                        continue
        except (HTTPException, httpx.HTTPError, ProjectStoreError, OSError, TimeoutError):
            pass
        logger.warning('Soon H3 原任务取消未能确认；本地取消不代表退款')
    if indexes:
        await _retire_private_image_polls(project_id, receipt, indexes)
    return bool(unresolved) and confirmed == len(unresolved)


async def _reopen_image_poll(project_id, provider_id, history_id, index, receipt, *, manual=False, before_poll=None,
                             saved_h3_urls=None, log_task_id=''):
    model = receipt['model']
    task_id = receipt['task_id']
    if not manual and receipt['deadline'] <= time.time():
        raise _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
    provider, headers, fal = await _bound_image_poll_profile(
        project_id, provider_id, history_id, index, receipt, saved_h3_urls=saved_h3_urls)
    if receipt.get('soon_runware'):
        from app.services import soon_runware
        return await soon_runware.runware_nb3_reopen(provider, task_id, headers, manual=manual)
    if receipt.get('soon_native'):
        return await soon_native_recovery.soon_native_reopen(provider, task_id, headers, manual=manual,
                                                             deadline=receipt['deadline'],
                                                             origin=(history_id, index, log_task_id))
    h3_channel = receipt.get('channel', 'fal') if receipt.get('soon_h3') else None
    if h3_channel:
        from app.services import soon_h3_fal as h3
        if not fal or not (fal['status'] and fal['result']):
            raise _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
    sensitive = h3.sensitive_receipt_headers(headers) if h3_channel else ()
    urls = (fal['status'], fal['result']) if fal is not None else image_task_url_for_provider(provider, task_id, model=model)
    async with _image_generation._create_image_transport_client(
        provider, client_factory=httpx.AsyncClient, target_url=urls, direct=load_upstream_direct(),
        phase_tag='poll', max_upload_retries=0, timeout=_app_main.AI_REQUEST_TIMEOUT, verify=await shared_tls_context(),
    ) as client:
        if manual:
            if fal is not None:
                status_response = await client.get(fal['status'], headers=headers, follow_redirects=False)
                status_response.raise_for_status()
                outcome, _ = _image_generation.image_query_outcome(status_response.json(), fal=True)
                if outcome != 'completed':
                    if h3_channel and outcome == 'failed':
                        return outcome, {'error': f'{h3.task_label(h3_channel)}明确返回任务失败。'}
                    return outcome, None
                response = await client.get(fal['result'], headers=headers, follow_redirects=False)
                if h3_channel and response.status_code >= 300:
                    error = h3.h3_rejection(response, channel=h3_channel, sensitive=sensitive,
                                            stage='结果拉取', confirmed=True)
                    if error is not None:
                        return 'failed', {'error': error.detail, 'provider_confirmed_failure': True}
                response.raise_for_status()
                raw = response.json()
                if h3_channel:
                    raw = h3.result_payload(raw, task_id)
                    if raw is None:
                        raise _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
            else:
                raw = await _image_generation.fetch_image_task_payload(
                    client, task_id, provider, model=model, single_attempt=True, headers=headers)
                outcome, _ = _image_generation.image_query_outcome(raw)
                if outcome != 'completed':
                    return outcome, None
            return 'completed', raw
        elif fal is not None:
            raw = await _image_generation.poll_fal_image_queue(
                client, provider, task_id, fal, headers,
                h3_channel=h3_channel, sensitive=sensitive, before_poll=before_poll if h3_channel else None)
        else:
            raw = await wait_for_image_task(client, task_id, provider, model=model, headers=headers)
    return extract_image(raw), raw


_EXECUTOR_IMAGE_WORKERS: set[asyncio.Task] = set()


async def _run_executor_image_task(*args, **kwargs):
    # Future.cancel() cannot stop asyncio.run once the executor thread owns it.
    worker = asyncio.current_task()
    with CANVAS_TASK_LOCK:
        if _VIDEO_SHUTDOWN_ACTIVE:
            return
        _EXECUTOR_IMAGE_WORKERS.add(worker)
    try:
        await run_project_image_task(*args, **kwargs)
    finally:
        with CANVAS_TASK_LOCK:
            _EXECUTOR_IMAGE_WORKERS.discard(worker)


async def run_project_image_task(task_id: str, project_id: str, payload: ProjectImageGenerationRequest, request_snapshot: ImageGenerationRequest, route, registered_revision: int, *, hooks=None, restart=None, retry_slots=()):
    mutate = hooks.mutate if hooks else functools.partial(asyncio.to_thread, _app_main.project_store_call)
    settle = hooks.mutate if hooks else functools.partial(run_blocking_to_completion, _app_main.project_store_call)
    metadata = hooks.metadata if hooks else {}
    classify = hooks and hooks.failure_policy
    batch_item = bool(classify and metadata.get('retry_batch_id'))
    from app.services import soon_h3_fal as h3, soon_runware

    # #585/#680：队列路由在 Agent 路径上也要有回执，且服务商确认失败后不得自动重发。
    h3_route = queued_route = False
    if h3.model_channel(route.model) or str(route.model or '').strip().casefold() == SOON_RUNWARE_NB3_MODEL:
        selected = (getattr(hooks, 'approved_provider', None) if hooks else None) or get_api_provider(route.provider_id)
        restored = (restart or {}).get('receipt', {}).get('slots', {}).values()
        h3_route = bool(selected and h3.matches(selected, route.model)) or any(slot.get('soon_h3') for slot in restored)
        queued_route = (h3_route or bool(selected and soon_runware.runware_nb3_matches(selected, route.model))
                        or any(slot.get('soon_runware') for slot in restored))
    action = payload.image_parameters
    layer_batch = bool(action and image_actions.grouped_image_action(action.model_dump()))
    agent_poll = bool((batch_item or queued_route or action) and metadata.get('op_id') and metadata.get('source_node_id'))
    provider_errors = {}
    received_output = False
    retry_missing_count = 0
    retry_download_slots = set()
    reference_reports = {}  # #493 §4.4：每个候选自己的压缩报告（按候选序号）；随生成记录落盘
    writing_outputs = False
    browser_batch = not hooks and payload.n > 1
    browser_partial = None
    rejected_slots = {}
    written_slots = set()
    archived_slots = set()
    retry_parent_id = str(payload.idempotency_key or '').removeprefix('retry:') if (
        not hooks and str(payload.idempotency_key or '').startswith('retry:')) else ''
    output_slots = list(range(payload.n))

    def store_reference_reports(record):
        if reference_reports:
            reports = [reference_reports[index] for index in sorted(reference_reports)]
            # The Store rejects any history 'references' that are not project asset ids; these rows are
            # scalar budget projections, so they travel under a non-media key.
            record['reference_preparation'] = [
                {**{key: value for key, value in report.items() if key != 'references'},
                 'reference_rows': report.get('references') or []}
                for report in reports]
            notes = (_report_note(report.get('references')) for report in reports)
            record['reference_note'] = '；'.join(dict.fromkeys(note for note in notes if note))

    def browser_upstream_cause(cause):
        # Browser adapters may wrap a typed HTTP/transport cause in HTTPException.
        seen = set()
        while cause is not None and cause not in seen:
            if provider_failure(cause) is not None:
                return cause
            seen.add(cause)
            cause = cause.__cause__
        return None

    def browser_failure_description(failure, *, has_archive=False):
        cause = failure.cause if isinstance(failure, _CandidateWriteFailure) else failure
        if isinstance(cause, ImageSubmitNotSent):
            return '未发出', '部分图片请求未发出，请检查生成记录。' if has_archive else cause.detail
        if isinstance(cause, MultipartSizeFailure):
            # #741: the size rejection proves nothing about charges for the archived siblings.
            return '参考图太大', '请检查参考图或蒙版的文件大小。' if has_archive else cause.detail
        if isinstance(cause, SoonH3SubmitRejected):
            return '服务商拒绝提交', cause.detail
        raw = redact_failure_detail(getattr(cause, 'detail', None) or str(cause),
                                    sensitive=(payload.prompt, project_image_executed_prompt(payload)))
        if isinstance(failure, _CandidateWriteFailure):
            return '下载或归档失败', raw
        if cause in provider_errors and (cause := browser_upstream_cause(cause)) is not None:
            upstream = provider_failure(cause)
            if upstream is not None:
                if upstream.upstream_status is not None:
                    policy = describe_failure(cause, route.provider_id, sensitive=(payload.prompt, project_image_executed_prompt(payload)))
                    return '服务商请求失败', f"HTTP {upstream.upstream_status}：{policy['failure']['message']}；{policy['details']['raw']}"
                if isinstance(cause, httpx.TransportError):
                    raw = redact_failure_detail(str(cause), sensitive=(payload.prompt, project_image_executed_prompt(payload), *upstream.sensitive))
                    return '服务商连接或响应接收失败', f'{type(cause).__name__}：{raw}'
        return '服务商生成失败', raw

    prior_history = (restart or {}).get('history') or {}
    costs = soon_runware.RunwareCosts(prior_history, payload.n)
    gemini_config = prior_history.get('gemini_image_config')
    recovered_via = prior_history.get('recovered_via')
    h3_usage = (soon_h3_usage.merge_history_usage(prior_history, soon_h3_usage.history_fields(
        h3.model_channel(route.model), payload.n)) if h3_route else {})
    # Before the first history write, the pending task is the only durable start (in seconds).
    durable_created_at = (restart or {}).get('created_at')
    started_at = prior_history.get('created_at') or (
        round(durable_created_at * 1000) if durable_created_at else _app_main.now_ms()
    )
    generated_items = copy.deepcopy(prior_history.get('outputs') or [])
    preexisting_asset_ids = set()
    receipt = copy.deepcopy((restart or {}).get('receipt')) or {
        'kind': _IMAGE_RECEIPT_KIND, 'history_id': f'generation-{uuid.uuid4().hex}', 'slots': {},
    }
    if restart and not hooks:
        retry_slots = tuple(receipt.get('browser_retry_slots') or ())
    if retry_slots:
        receipt['browser_retry_slots'] = list(retry_slots)
    if agent_poll:
        receipt['agent_owner'] = {key: metadata[key] for key in ('op_id', 'source_node_id')}
    receipt_lock = asyncio.Lock()
    uncertain_dispatches = set()

    async def record_slot(index, slot, *, fal=None, observed=False):
        async with receipt_lock:
            raise_if_project_image_task_cancelled(task_id)
            slots = {**receipt['slots'], str(index): slot}
            if slot is None:
                del slots[str(index)]
            updated = {**receipt, 'slots': slots}
            flags = slot or {}

            def publish_memory():
                with CANVAS_TASK_LOCK:
                    if current := CANVAS_TASKS.get(task_id):
                        current['image_poll'] = copy.deepcopy(receipt)

            if observed:
                # Keep an accepted POST or confirmed failure even if the checkpoint write fails.
                receipt.update(updated)
                publish_memory()
            for attempt in range(2 if observed else 1):
                try:
                    if fal is not None:
                        path = _private_image_poll_path(project_id, receipt['history_id'], index)
                        await asyncio.to_thread(write_json_atomic, path, fal, keep_backup=False)
                    canvas = await mutate('attach_media_generation_provider_task', project_id, task_id, updated)
                    if canvas is None:
                        raise ProjectStoreError('生成任务已不存在')
                    await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
                    receipt.update(updated)
                    if not observed and (flags.get('soon_runware') or flags.get('client_task_id')):
                        publish_memory()
                    break
                except (OSError, ProjectStoreError):
                    if not observed:
                        raise
                    if attempt:
                        logger.warning('[gen-task %s] provider receipt persistence unavailable', task_id)
                        if agent_poll or flags.get('soon_reference_edit') or flags.get('soon_h3'):
                            raise _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
            raise_if_project_image_task_cancelled(task_id)
    with CANVAS_TASK_LOCK:
        task = CANVAS_TASKS.get(task_id)
        if not isinstance(task, dict) or task.get('cancel_requested') or task.get('status') == 'cancelled':
            return
        task['status'] = 'running'
        task['updated_at'] = time.time()
        task.update({key: h3_usage[key] for key in ('h3_channel', 'h3_usage_estimate') if key in h3_usage})
    update_project_image_task_progress(task_id, 'preparing_reference')
    try:
        preexisting_asset_ids = {item.get('asset_id') for item in await asyncio.to_thread(_app_main.project_store_call, 'list_media', project_id) if item.get('asset_id')}
        if retry_slots:
            if (len(retry_slots) != payload.n or len(set(retry_slots)) != payload.n
                    or any(type(index) is not int or index < 0 for index in retry_slots)):
                raise ProjectStoreError('补生成的原任务槽位已失效。')
            if not restart:
                opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
                parent = durable_project_image_task(opened['canvas'], retry_parent_id)
                if tuple(_browser_partial_retry_slots((parent or {}).get('history_record') or {})) != retry_slots:
                    raise ProjectStoreError('补生成的原任务已变更，未发送请求。')
            output_slots = retry_slots
        references = [] if restart else await asyncio.to_thread(project_image_references, project_id, payload.reference_asset_ids)
        executed_prompt = project_image_executed_prompt(payload)
        image_parameters = {'width': request_snapshot.width, 'height': request_snapshot.height, 'aspect_ratio': request_snapshot.aspect_ratio, 'resolution': request_snapshot.resolution, 'media_type': request_snapshot.media_type, 'output_format': payload.output_format,
                            **({'background': 'transparent'} if _requested_transparent(payload) else {})}
        if action:
            image_parameters.update(action.model_dump())
        if not references:
            update_project_image_task_progress(task_id, 'provider_generating')
        # #771：同批候选共用开始前的样本，不让先完成的响应改变其余格子的分母。
        native_key = receive_estimates.key('native', route.provider_id, route.model, image_parameters)
        data_dir = getattr(_app_main, 'DATA_DIR', None)
        native_size = await asyncio.to_thread(receive_estimates.lookup_bytes, data_dir, native_key)
        scope_token = PROJECT_MEDIA_ADAPTER_PROJECT.set(project_id)
        def progress_callback(phase, **details):
            update_project_image_task_progress(task_id, phase, **details)
        candidate_phases = ['queued'] * payload.n
        candidate_lock = asyncio.Lock()
        native_responses = {}

        def mark_candidate_phase(index, phase, **details):
            if not (isinstance(index, int) and 0 <= index < len(candidate_phases)):
                return
            candidate_phases[index] = phase
            # Ignore completed siblings so the task cannot appear done while candidates still run.
            active_phases = [p for p in candidate_phases if p != 'completed'] or ['queued']
            top_phase = max(active_phases, key=lambda name: PROJECT_IMAGE_PROGRESS_PHASES.get(name, (0, ''))[0])
            update_project_image_task_progress(task_id, top_phase, candidate_phases=list(candidate_phases), **details)

        async def set_candidate_phase(index, phase):
            async with candidate_lock:
                mark_candidate_phase(index, phase)

        def candidate_progress(index):
            def report(phase, **details):
                if phase == 'receiving' and details.get('native_response'):
                    # 各响应长度都已知才能报真实总量；估算永远不能写入 bytes_total。
                    native_responses[index] = (details['bytes_done'], details['bytes_total'])
                    lengths = [total for _, total in native_responses.values()]
                    total = sum(lengths) if len(lengths) == payload.n and all(lengths) else 0
                    mark_candidate_phase(index, phase, native_response=True,
                                         bytes_done=sum(done for done, _ in native_responses.values()),
                                         bytes_total=total,
                                         estimated_bytes=native_size * payload.n if native_size and not all(lengths) else None)
                elif phase in _CANDIDATE_SCOPED_PHASES and (
                        details.get('native_response') or (receipt['slots'].get(str(index)) or {}).get('soon_native')):
                    mark_candidate_phase(index, phase)
                else:
                    progress_callback(phase, **details)
            return report
        try:
            # Bounded concurrent candidates need a task deadline so a hung provider cannot leave pending slots forever.
            timeout_seconds = image_generation_task_timeout_seconds()
            # Running and terminal publications share an id so partial outputs are not duplicated.
            progress_history_id = receipt['history_id']
            deadline = time.time() + timeout_seconds
            if restart:
                # A completed slot only needs its result fetched; its poll deadline no longer applies (#682).
                saved_deadlines = [slot['deadline'] for slot in receipt['slots'].values()
                                   if slot.get('task_id') and _image_slot_unresolved(slot) and not slot.get('completed')]
                if saved_deadlines:
                    timeout_seconds = min(timeout_seconds, max(0.001, max(saved_deadlines) - time.time()))

            if hooks:
                validate_dispatch = getattr(hooks, 'validate_image_dispatch', None)
                if not restart and validate_dispatch is not None:
                    # Approval must still hold after asynchronous reference preparation.
                    await asyncio.to_thread(validate_dispatch)
                await hooks.effect('external image generation attempted')

            async def generate_one_candidate(candidate_index):
                candidate_start = _app_main.now_ms()
                raise_if_project_image_task_cancelled(task_id)
                await set_candidate_phase(candidate_index, 'uploading' if references else 'provider_generating')
                _open_reference_preparation()  # 本子任务内开 box：同一 await 链上的预算发送才能把报告写回来
                nonlocal received_output, h3_usage, gemini_config, recovered_via
                token = AGENT_IMAGE_ATTEMPT.set(bool(classify))
                accepted_token = AGENT_IMAGE_ACCEPTED.set(False)
                slot = receipt['slots'].get(str(candidate_index), {})

                async def checkpoint(upstream_id, provider, model, *, headers=None, fal=None,
                                     soon_reference_edit=False, soon_h3=False, soon_runware=False, h3_channel=None,
                                     soon_native=False, h3_dispatch=False):
                    # Persist the ACK before the first GET, including when it never returns.
                    pre_submit = soon_runware or soon_native or h3_dispatch
                    if fal is not None or pre_submit:
                        poll_timeout = _image_generation.RESPONSES_POLL_MAX_SECONDS
                    else:
                        poll_timeout = (_image_generation.APIMART_IMAGE_TASK_TIMEOUT if is_apimart_provider(provider)
                                        else _image_generation.IMAGE_TASK_TIMEOUT)
                    previous = receipt['slots'].get(str(candidate_index))
                    # #729: ACK switches the GET key, not the client number used for billing.
                    client_id = upstream_id if soon_native or h3_dispatch else (previous or {}).get('client_task_id')
                    checkpoint_slot = {
                        **({'dispatching': True, 'channel': h3_channel} if h3_dispatch else {'task_id': upstream_id}),
                        'model': model,
                        **({'client_task_id': client_id} if client_id else {}),
                        'identity': provider_identity(
                            provider, headers if headers is not None else _app_main.api_headers(provider=provider, model=model),
                            model=model,
                        ),
                        'deadline': min(deadline, time.time() + poll_timeout),
                        # A no-reference or legacy job can share this model but use a different auth profile.
                        **({'soon_reference_edit': True} if soon_reference_edit else {}),
                        **({'soon_h3': True, 'fal_digest': h3.receipt_digest(fal), 'channel': h3_channel,
                            **({'channel_mismatch': True} if fal.get('channel_mismatch') else {})} if soon_h3 else {}),
                        **({'soon_runware': True} if soon_runware else {}),
                        **({'soon_native': True} if soon_native else {}),
                        **({'fal': True} if fal is not None else
                           {'route_digest': _image_poll_route_digest(provider, upstream_id, model)}
                           if not h3_dispatch and (agent_poll or soon_reference_edit) else {}),
                    }
                    try:
                        await record_slot(candidate_index, checkpoint_slot, fal=fal, observed=not pre_submit)
                    except (OSError, ProjectStoreError):
                        if not pre_submit:
                            raise
                        # #680/#720: This checkpoint precedes the POST; later write failures cannot prove it was unsent.
                        raise ImageSubmitNotSent(
                            '本地任务回执保存失败', agent_replay_safe=False,
                            message='本地任务回执保存失败，请求未发出，不会扣费。请检查磁盘空间和写入权限后重试。',
                        ) from None
                    if h3_dispatch:
                        return
                    if soon_h3:
                        return lambda: raise_if_project_image_task_cancelled(task_id)
                    if pre_submit:
                        async def retract():
                            # 明确未受理时撤回任务号，否则会被当成可取回的已受理任务。
                            try:
                                await record_slot(candidate_index, previous, observed=True)
                            except _ImageOutcomeUnknown:
                                pass  # 内存已撤回；盘上残留的任务号重启后也只会被查询。
                        return retract

                receipt_token = IMAGE_POLL_RECEIPT.set(checkpoint if not restart and (not hooks or agent_poll) else None)
                log_token = soon_native_recovery.LOG_SCOPE.set((task_id, candidate_index, project_id))
                try:
                    if restart:
                        if slot.get('settled'):
                            if browser_batch:
                                written_slots.add(candidate_index)
                            await set_candidate_phase(candidate_index, 'completed')
                            return
                        if browser_batch and slot.get('browser_rejection'):
                            rejected_slots[candidate_index] = slot['browser_rejection']
                        if slot.get('failure'):
                            raise ProjectStoreError(slot['failure'])
                        if not slot.get('task_id'):
                            if slot:
                                raise _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
                            raise ProjectStoreError('服务重启前未提交这张图片')
                        if slot.get('soon_native'):
                            await set_candidate_phase(candidate_index, 'retrieving')
                        if slot.get('completed'):
                            # One status/result GET only; the provider already finished this slot (#682).
                            outcome, raw = await _reopen_image_poll(
                                project_id, route.provider_id, receipt['history_id'], candidate_index, slot, manual=True)
                            if outcome != 'completed':
                                raise ProjectStoreError(_IMAGE_RETRIEVAL)
                            image_data = extract_image(raw)
                        else:
                            async with asyncio.timeout(max(0.0, slot['deadline'] - time.time())):
                                image_data, raw = await _reopen_image_poll(
                                    project_id, route.provider_id, receipt['history_id'], candidate_index, slot,
                                    **({'before_poll': lambda: raise_if_project_image_task_cancelled(task_id)}
                                       if slot.get('soon_h3') else {}))
                        image_data = _image_generation._with_soon_reference_nb3_format(
                            image_data, slot['model'], image_parameters, slot.get('soon_reference_edit'))
                        if slot.get('soon_native'):
                            image_data = {**image_data, 'recovered_via': soon_native_recovery.RECOVERED_VIA}
                    else:
                        if not hooks:
                            # Crashing inside an adapter is not proof that its POST was never accepted.
                            await record_slot(candidate_index, {'dispatching': True})
                        image_data, raw = await run_routed_image_candidate(
                            route.provider_id, route.model, executed_prompt, request_snapshot.size if action else payload.size, payload.quality,
                            references, image_parameters, progress_callback=candidate_progress(candidate_index),
                            retry_budget=retry_budget,
                            **({'approved_provider': hooks.approved_provider}
                               if hooks and getattr(hooks, 'approved_provider', None) is not None else {}),
                        )
                    received_output = True
                    _prep_report = _snapshot_reference_preparation()
                    if _prep_report and (_prep_report.get('changed') or
                                         (_prep_report.get('transport') == 'multipart' and _prep_report.get('rejected_body_bytes'))):
                        reference_reports[candidate_index] = _prep_report
                except Exception as exc:
                    _prep_report = _snapshot_reference_preparation()
                    if _prep_report and _prep_report.get('transport') == 'multipart':
                        reference_reports[candidate_index] = _prep_report
                    # Only a terminal provider status confirms failure; HTTP and transport errors leave the outcome unknown.
                    if (not hooks or (agent_poll and receipt['slots'].get(str(candidate_index), {}).get('task_id'))) and getattr(exc, 'provider_confirmed_failure', False):
                        _, reason = browser_failure_description(exc)
                        await record_slot(candidate_index, {**receipt['slots'].get(str(candidate_index), {}),
                                                          'failure': reason or '服务商明确返回任务失败。'}, observed=True)
                    if restart and isinstance(exc, TimeoutError):
                        exc = _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
                    if getattr(exc, 'submission_unknown', False):
                        uncertain_dispatches.add(str(candidate_index))
                    policy_cause = exc
                    if not hooks and not isinstance(exc, MultipartSizeFailure):
                        typed_cause = browser_upstream_cause(exc)
                        if typed_cause is not None:
                            policy_cause = typed_cause
                        elif (getattr(exc, 'provider_confirmed_failure', False)
                              and not getattr(exc, 'charge_failure_code', None)):
                            # The task's rejection, not the synthetic HTTP status of its wrapper, is evidence.
                            # A #720 failure that was or may have been charged keeps its own category: no retry advice.
                            policy_cause = UpstreamImageFailure(getattr(exc, 'detail', None) or str(exc), uncertain=True)
                    provider_errors[exc] = describe_failure(
                        policy_cause, route.provider_id,
                        no_replay=AGENT_IMAGE_ACCEPTED.get() or bool(getattr(exc, 'upstream_task_id', '')),
                        sensitive=hooks.failure_secrets(executed_prompt) if classify else (executed_prompt, payload.prompt),
                        agent_batch=bool(classify))
                    if ((queued_route or getattr(exc, 'soon_native_retrieval', False))
                            and getattr(exc, 'provider_confirmed_failure', False)):
                        policy = provider_errors[exc]
                        policy.update(replay_safe=False, automatic_retry=False)
                        policy['failure'] = {**policy['failure'], 'message': browser_failure_description(exc)[1]}
                    if browser_batch and not restart:
                        policy = provider_errors[exc]
                        accepted_slot = receipt['slots'].get(str(candidate_index), {})
                        upstream = provider_failure(policy_cause)
                        if not (accepted_slot.get('task_id') or AGENT_IMAGE_ACCEPTED.get()
                                or getattr(exc, 'submission_unknown', False) or getattr(exc, 'upstream_task_id', '')):
                            not_sent = isinstance(exc, ImageSubmitNotSent)
                            rejected = (isinstance(exc, (MultipartSizeFailure, SoonH3SubmitRejected))
                                        or (upstream is not None and 400 <= (upstream.upstream_status or 0) < 500
                                            and upstream.upstream_status not in (408, 425) and policy.get('replay_safe')))
                            if not_sent or rejected:
                                _, reason = browser_failure_description(exc)
                                rejection = {'status': 'not_sent' if not_sent else 'failed', 'reason': reason,
                                             'possible_charge': False, 'retry_eligible': True}
                                rejected_slots[candidate_index] = rejection
                                await record_slot(candidate_index, {**accepted_slot, 'failure': reason,
                                                                   'browser_rejection': rejection}, observed=True)
                            elif accepted_slot.get('dispatching') and upstream is not None and upstream.uncertain:
                                # A gateway or read error can hide an accepted sibling even without a queryable receipt.
                                uncertain_dispatches.add(str(candidate_index))
                        elif accepted_slot.get('failure'):
                            # #720: 只有服务商用量明确显示已退回，这一格才算没扣费、可以补生成。
                            refunded = bool(getattr(exc, 'charge_refunded', False))
                            rejected_slots[candidate_index] = {
                                'status': 'failed', 'reason': accepted_slot['failure'],
                                'possible_charge': not refunded, 'retry_eligible': refunded,
                            }
                    raise exc
                finally:
                    IMAGE_POLL_RECEIPT.reset(receipt_token)
                    soon_native_recovery.LOG_SCOPE.reset(log_token)
                    AGENT_IMAGE_ACCEPTED.reset(accepted_token)
                    AGENT_IMAGE_ATTEMPT.reset(token)
                raise_if_project_image_task_cancelled(task_id)
                done_slot = receipt['slots'].get(str(candidate_index), {})
                if not hooks and done_slot.get('task_id') and not done_slot.get('completed'):
                    # From here on a failed download or restart is "retrieve again, no charge",
                    # never an unknown submission (#682). The in-memory marker still counts if the write fails.
                    try:
                        await record_slot(candidate_index, {**done_slot, 'completed': True}, observed=True)
                    except _ImageOutcomeUnknown:
                        pass
                try:
                    candidates = extract_images(raw, preserve_url_slots=layer_batch) if isinstance(raw, dict) else []
                except HTTPException:
                    candidates = []
                if not candidates:
                    candidates = [image_data]
                if (requested_format := image_data.get('requested_format')) in TRACKED_IMAGE_OUTPUT_FORMATS:
                    # The chosen format belongs to the invocation, not untrusted response metadata.
                    candidates = [{**candidate, 'requested_format': requested_format} for candidate in candidates]
                if wire_config := image_data.get('gemini_image_config'):
                    gemini_config = wire_config
                if image_data.get('recovered_via') == soon_native_recovery.RECOVERED_VIA:
                    # 按号取回成功也不能把中断的原生响应前缀当作完整样本。
                    native_responses.pop(candidate_index, None)
                    recovered_via = soon_native_recovery.RECOVERED_VIA
                provider_elapsed = _app_main.now_ms() - candidate_start
                poll_slot = receipt['slots'].get(str(candidate_index), {})
                costs.observe(candidate_index, poll_slot, raw)
                task_ids = soon_native_recovery.output_task_ids(poll_slot, raw)
                if isinstance(raw, dict) and (restart or poll_slot.get('soon_native')):
                    # 过期链接只用已绑定的查询号刷新，不信任响应里的对账号。
                    raw = {**raw, 'task_id': poll_slot['task_id']}
                observed_usage = (_h3_usage_observation(project_id, task_id, candidate_index, poll_slot, raw, payload.n)
                                  if h3_route else {})
                if observed_usage:
                    h3_usage = soon_h3_usage.merge_history_usage(h3_usage, observed_usage)
                    with CANVAS_TASK_LOCK:
                        if current := CANVAS_TASKS.get(task_id):
                            current.update(h3_channel=h3_usage['h3_channel'], h3_usage_estimate=h3_usage['h3_usage_estimate'])
                await set_candidate_phase(candidate_index, 'receiving')
                result_queue = downloads(_app_main)
                checkpoint_history = {'id': progress_history_id, 'task_id': task_id,
                    'idempotency_key': payload.idempotency_key or task_id, 'type': 'online-image',
                    'status': 'generated_pending_download', 'prompt': payload.prompt, 'executed_prompt': executed_prompt,
                    'created_at': started_at, 'createdAt': started_at, 'result_node_id': payload.result_node_id,
                    'actual_provider_id': route.provider_id, 'actual_model': route.model, 'model': route.model,
                    'route': route.to_dict(), 'request_payload': payload.model_dump(), 'outputs': [], **metadata, **h3_usage}
                if gemini_config:
                    checkpoint_history['gemini_image_config'] = gemini_config
                if recovered_via:
                    checkpoint_history['recovered_via'] = recovered_via
                checkpoint_history.update(costs.fields())
                store_reference_reports(checkpoint_history)
                if layer_batch:
                    candidates = layer_split_results.ordered_layers(candidates)
                download_ids = {}
                if any(str(candidate.get('value', '')).startswith(('https://', 'http://')) for candidate in candidates):
                    approved = getattr(hooks, 'approved_provider', None) if hooks else None
                    provider = approved or get_api_provider(route.provider_id)
                    if not provider or provider.get('id') != route.provider_id:
                        raise ProjectStoreError('原服务商配置不可用，已停止结果下载')
                    h3_request = (poll_slot.get('task_id') if h3_route and poll_slot.get('soon_h3')
                                  and isinstance(raw, dict) and raw.get('request_id') == poll_slot.get('task_id') else None)
                    if h3_request:
                        _, _, urls = await _bound_image_poll_profile(project_id, route.provider_id,
                            progress_history_id, candidate_index, poll_slot)
                        await asyncio.to_thread(_app_main.project_store_call, 'save_h3_result_download_receipt',
                            project_id, payload.result_node_id, task_id, progress_history_id, h3_request,
                            candidate_index, poll_slot, urls)
                        raw = {**raw, 'task_id': h3_request}
                    download_ids = await result_queue.checkpoint(project_id, checkpoint_history, candidates, raw,
                        provider, mutate=hooks.mutate if hooks else None,
                        **({'soon_task_ids': task_ids} if task_ids else {}),
                        candidate_index=None if hooks and not classify and not h3_request else candidate_index,
                        **({'soon_reference_edit': True} if poll_slot.get('soon_reference_edit') else {}))
                if layer_batch:
                    # #721: recording 'settled' before the group commit would make restart skip every layer.
                    async def archive_group():
                        if download_ids:
                            await set_candidate_phase(candidate_index, 'downloading')
                            return await result_queue.archive_layer_batch(project_id, progress_history_id,
                                list(download_ids.values()), refresh=_recover_project_image_result_link)
                        await set_candidate_phase(candidate_index, 'saving')
                        return await _direct_split_outputs(project_id, payload.model_dump(), candidates,
                                                           task_id, task_ids, recovered_via)
                    try:
                        outputs = await hooks.archive(archive_group) if hooks else await archive_group()
                    except Exception as exc:
                        raise _CandidateWriteFailure(exc) from exc
                    generated_items.extend(outputs)
                    await set_candidate_phase(candidate_index, 'completed')
                    return len(outputs)
                published = True
                slot_outputs = []
                async def write_candidate_output(output_index, candidate):
                    nonlocal published
                    raise_if_project_image_task_cancelled(task_id)
                    checkpoint_id = download_ids.get(id(candidate))
                    output_id = f'output-{checkpoint_id or _image_slot_output_key(task_id, candidate_index, output_index)}'
                    if not hooks and any(item.get('output_id') == output_id for item in generated_items):
                        return
                    download_id = checkpoint_id if (candidate.get('type', 'url') == 'url'
                        and str(candidate.get('value', '')).startswith(('https://', 'http://'))) else None
                    if not download_id:
                        await set_candidate_phase(candidate_index, 'saving')
                    archive_start = _app_main.now_ms()
                    try:
                        if download_id:
                            await set_candidate_phase(candidate_index, 'downloading')
                            async def archive_download(*_args):
                                return await result_queue.archive(progress_history_id, download_id,
                                    refresh=_recover_project_image_result_link, project_id=project_id)
                            if hooks:
                                item = await hooks.archive(archive_download)
                            else:
                                item = await archive_download()
                        elif hooks:
                            item = await hooks.archive(archive_project_generated_image, project_id, candidate, len(generated_items))
                        else:
                            item = await archive_project_generated_image(project_id, candidate, len(generated_items))
                    except BaseException as exc:
                        raise _CandidateWriteFailure(exc) from exc
                    logger.info(f'[gen-task {task_id}] provider={provider_elapsed}ms archive={_app_main.now_ms() - archive_start}ms item={len(generated_items) + 1}/{payload.n}')
                    if not download_id:
                        soon_native_recovery.record_archived_task_ids(item, task_ids, task_id, candidate_index)
                    _flag_missing_transparency(item, payload)
                    if image_data.get('recovered_via') == soon_native_recovery.RECOVERED_VIA:
                        # #720: 结果节点要标「超时后已取回」，让用户知道这张图来自网关超时后的取回。
                        item['recovered_via'] = soon_native_recovery.RECOVERED_VIA
                    # Content-addressed originals may repeat; preserve the captured slot across Agent journal yields.
                    if checkpoint_id:
                        result_queue.remember_saved(progress_history_id, item, checkpoint_id, project_id=project_id)
                    elif not item.get('output_id'):
                        item['output_id'] = f'output-{uuid.uuid4().hex}' if hooks and not agent_poll else output_id
                    # A later candidate can write back first; arrival order doesn't identify a batch slot.
                    if browser_batch or retry_slots:
                        item['candidate_index'] = output_slots[candidate_index]
                    generated_items.append(item)
                    slot_outputs.append(item)
                    update_project_image_task_progress(task_id, 'saving', current=len(generated_items), total=payload.n)
                    if hooks:
                        return  # The Agent journal publishes all owned outputs in one terminal write for undo.
                    # Keep the pending slot placeholders until the other browser candidates settle.
                    partial_start = _app_main.now_ms()
                    partial_timestamp = partial_start
                    partial_record = {'id': progress_history_id, 'task_id': task_id, 'idempotency_key': payload.idempotency_key or task_id, 'type': 'online-image', 'status': 'running', 'prompt': payload.prompt, 'executed_prompt': executed_prompt, 'angle_preset': payload.angle_preset, 'created_at': started_at, 'createdAt': started_at, 'updated_at': partial_timestamp, 'completed_at': partial_timestamp, 'runMs': max(0, partial_timestamp - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route': route.to_dict(), 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'request_payload': payload.model_dump(), 'outputs': _history_output_entries([item], 'image'), 'result_node_id': payload.result_node_id, **h3_usage}
                    partial_record.update(costs.fields())
                    if gemini_config:
                        partial_record['gemini_image_config'] = gemini_config
                    if recovered_via:
                        partial_record['recovered_via'] = recovered_via
                    partial_canvas = None
                    try:
                        partial_canvas = await asyncio.to_thread(
                            _app_main.project_store_call,
                            'complete_image_generation',
                            project_id,
                            payload.result_node_id,
                            [item],
                            partial_record,
                            task_id=task_id,
                            require_pending=True,
                            partial=True,
                        )
                    except Exception:
                        published = False  # Final completion may still publish this occurrence.
                    logger.info(f'[gen-task {task_id}] partial complete={_app_main.now_ms() - partial_start}ms')
                    if partial_canvas is not None:
                        try:
                            flush_start = _app_main.now_ms()
                            await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
                            await manager.broadcast_canvas_updated(project_id, int(partial_canvas.get('updated_at') or partial_timestamp))
                            logger.info(f'[gen-task {task_id}] flush+broadcast={_app_main.now_ms() - flush_start}ms')
                        except Exception:
                            pass
                if len(candidates) > 1 and download_ids:
                    # Drain every archive before settling; a failed link cannot erase a completed sibling.
                    results = await asyncio.gather(*(write_candidate_output(i, candidate)
                                                     for i, candidate in enumerate(candidates)),
                                                   return_exceptions=True)
                    for result in results:
                        if isinstance(result, BaseException):
                            raise result
                else:
                    for output_index, candidate in enumerate(candidates):
                        await write_candidate_output(output_index, candidate)
                if browser_batch and slot_outputs:
                    archived_slots.add(str(candidate_index))
                    if published:
                        written_slots.add(candidate_index)
                if (not hooks and published) or agent_poll:
                    try:
                        await record_slot(candidate_index, {**receipt['slots'].get(str(candidate_index), {}), 'settled': True,
                            **({'outputs': _history_output_entries(slot_outputs, 'image')} if agent_poll else {})})
                    except (ProjectStoreError, OSError):
                        # The Store can commit outputs even when its follow-on snapshot fails.
                        # If interrupted before terminal publication, recovery reconciles the same output IDs.
                        logger.warning('[gen-task %s] could not checkpoint settled slot', task_id)
                await set_candidate_phase(candidate_index, 'completed')
                return len(candidates)
            retry_budget = _image_generation.Image429RetryBudget(timeout_seconds)
            if retry_slots or action:
                # Consent covers one POST per missing slot or confirmed action, not a business retry budget.
                retry_budget.remaining = 0
            candidate_deadline = asyncio.get_running_loop().time() + timeout_seconds

            async def bounded_candidate(index):
                # Share the initial deadline, but a history lock on one accepted
                # result cannot extend the provider budget of a sibling.
                timer = asyncio.timeout_at(candidate_deadline)
                token = image_candidate_timeout.set(timer)
                try:
                    async with timer:
                        return await generate_one_candidate(index)
                finally:
                    image_candidate_timeout.reset(token)
                    if timer.expired():
                        raise ImageGenerationTaskTimeout(f'生成任务执行超时（{timeout_seconds:g}s），已终止') from None

            async def observed_candidate(index):
                metrics = CandidateTransport(task_id, index)
                started = time.monotonic()
                status, reason, http = 'success', 'success', None
                try:
                    with metrics.observe():
                        result = await bounded_candidate(index)
                    if result and index in native_responses and not project_image_task_cancel_requested(task_id):
                        await asyncio.to_thread(receive_estimates.record_success, data_dir, native_key,
                                                native_responses[index][0])
                    return result
                except BaseException as exc:
                    status = 'cancelled' if isinstance(exc, asyncio.CancelledError) else 'failed'
                    reason = type(exc).__name__
                    http = _candidate_failure_http_status(exc)
                    raise
                finally:
                    # #726: 任务终态会盖掉每个候选自己的结局；逐格记下来，并带上该格回执里的上游任务号，
                    # 排查时才能和取回日志、服务商用量对上。
                    upstream = _candidate_log_id(receipt['slots'].get(str(index)) or {})
                    if metrics.rows and http is None:
                        http = metrics.rows[-1]['http']
                    log = logger.info if status == 'success' else logger.warning
                    log('[gen-task %s] candidate %d (upstream task %s) slot=%d status=%s http=%s '
                        'elapsed=%dms bytes_up=%s bytes_down=%s upstream_id=%s ended by %s at phase %s, HTTP %s',
                        task_id, index, upstream, index, status, http or '-', (time.monotonic() - started) * 1000,
                        metrics.total('bytes_up'), metrics.total('bytes_down'), upstream, reason,
                        candidate_phases[index], http or '-')
                    await metrics.persist()

            with multipart_edit_budget_scope():
                candidate_results = await asyncio.gather(
                    *(observed_candidate(index) for index in range(payload.n)), return_exceptions=True,
                )
            timeouts = [result for result in candidate_results if isinstance(result, ImageGenerationTaskTimeout)]
            if timeouts:
                raise timeouts[0]
            # #490 (review-batch-ui:3721,3732): archive failure never authorizes another paid POST.
            candidate_failures = [(index, result) for index, result in enumerate(candidate_results) if isinstance(result, BaseException)]
            if candidate_failures and (classify or not hooks or not generated_items):
                def _unwrap(failure):
                    return failure.cause if isinstance(failure, _CandidateWriteFailure) else failure
                if classify:
                    causes = [_unwrap(failure) for _, failure in candidate_failures]
                    rejections = [provider_errors.get(cause, {}) for cause in causes]
                    # A missing-only retry must exclude every accepted slot and preserve the legacy 403 policy.
                    rejected = [outcome for outcome in rejections if outcome]
                    if (0 < len(rejected) < payload.n
                            and all(result == 1 for result in candidate_results if not isinstance(result, BaseException))
                            and all(outcome.get('replay_safe') and (outcome['failure']['code'] != 'QUOTA_EXHAUSTED'
                                    or outcome.get('pause_batch')) for outcome in rejected)):
                        retry_missing_count = len(rejected)
                        retry_download_slots = {index for (index, _), outcome in zip(candidate_failures, rejections)
                                                if not outcome}
                    # A paid sibling's success must not let later rows start after quota exhaustion.
                    for cause, outcome in zip(causes, rejections):
                        if outcome.get('pause_batch'):
                            raise cause
                    raise next((cause for cause, outcome in zip(causes, rejections)
                                if outcome.get('failure', {}).get('code') == 'QUOTA_EXHAUSTED'),
                               next((cause for cause in causes if not isinstance(cause, (ImageSubmitNotSent, MultipartSizeFailure))
                                     and cause in provider_errors),
                                    next((cause for cause in causes if not isinstance(cause, ImageSubmitNotSent)
                                          and cause in provider_errors),
                                         next((cause for cause in causes if not isinstance(cause, ImageSubmitNotSent)), causes[0]))))
                if not generated_items:
                    # Proof about one POST says nothing about a different candidate's failure.
                    failures = [failure for _, failure in candidate_failures]
                    failure = next((failure for failure in failures
                                    if not isinstance(_unwrap(failure), (ImageSubmitNotSent, MultipartSizeFailure))),
                                   next((failure for failure in failures if not isinstance(_unwrap(failure), ImageSubmitNotSent)),
                                        failures[0]))
                    raise _unwrap(failure) if hooks else failure
                descriptions = [browser_failure_description(failure, has_archive=True) for _, failure in candidate_failures]
                if browser_batch and written_slots and all(
                        index in rejected_slots for index, _ in candidate_failures):
                    # An archived file alone is not a successful slot: the Store must have published it.
                    rows = []
                    for index in range(payload.n):
                        ordinal = output_slots[index]
                        ids = [item['output_id'] for item in generated_items
                               if item.get('candidate_index') == ordinal and item.get('output_id')]
                        if index in written_slots and ids:
                            row = {'status': 'succeeded', 'reason': '', 'possible_charge': False, 'retry_eligible': False}
                        elif index in rejected_slots and not ids:
                            row = rejected_slots[index]
                        else:
                            break
                        slot = receipt['slots'].get(str(index), {})
                        rows.append({'candidate_index': ordinal, **row, 'output_ids': ids,
                                     **({'upstream_task_id': slot['task_id']} if slot.get('task_id') else {})})
                    if len(rows) == payload.n:
                        browser_partial = rows
                raise ProjectStoreError(_image_failure_summary(descriptions, len(generated_items), payload.n)) from _unwrap(candidate_failures[0][1])
        finally:
            PROJECT_MEDIA_ADAPTER_PROJECT.reset(scope_token)
        if not generated_items:
            raise ProjectStoreError('在线模型没有返回图片')
        timestamp = _app_main.now_ms()
        history_record = {'id': progress_history_id, 'task_id': task_id, 'idempotency_key': payload.idempotency_key or task_id, 'type': 'online-image', 'status': 'succeeded', 'prompt': payload.prompt, 'executed_prompt': executed_prompt, 'angle_preset': payload.angle_preset, 'created_at': started_at, 'createdAt': started_at, 'completed_at': timestamp, 'runMs': max(0, timestamp - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route': route.to_dict(), 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'request_payload': payload.model_dump(), 'outputs': _history_output_entries(generated_items, 'image'), 'result_node_id': payload.result_node_id}
        history_record.update(metadata)
        history_record.update(h3_usage)
        history_record.update(costs.fields())
        if gemini_config:
            history_record['gemini_image_config'] = gemini_config
        if recovered_via:
            history_record['recovered_via'] = recovered_via
        store_reference_reports(history_record)
        history_record['download'] = None
        raise_if_project_image_task_cancelled(task_id)
        canvas = None
        last_complete_error = None
        writing_outputs = True
        # Final completion replays all outputs; the Store deduplicates by this history's identity.
        for complete_attempt in range(3):
            try:
                owner = {'layer_agent_node_id': hooks.context.agent_node_id} if hooks and layer_batch else {}
                canvas = await settle_with_readable_history(settle, 'complete_image_generation', project_id,
                    payload.result_node_id, generated_items, history_record, task_id=task_id, require_pending=True, **owner)
                break
            except Exception as exc:
                last_complete_error = exc
                if hooks:
                    break  # Reconcile the durable terminal before attempting another mutation.
                await asyncio.sleep(min(2.0, 0.4 * (complete_attempt + 1)))
        if canvas is None:
            raise last_complete_error
        # Store filtering and ID canonicalization are authoritative even when a
        # mutation adapter copies its inputs. Never republish the raw candidates.
        history_record = copy.deepcopy(next(
            record for record in canvas.get('history') or []
            if record.get('id') == progress_history_id
        ))
        result = durable_project_image_result(project_id, canvas, {
            'history_record': history_record, 'result_node_id': payload.result_node_id,
        })
        # Preserve image dimensions from the committed node, matched by occurrence
        # rather than asset: different candidates can share the same original.
        node_images = {
            item['output_id']: item for item in (result['final_node'] or {}).get('images') or []
            if isinstance(item, dict) and item.get('output_id')
        }
        result['image_items'] = [
            {**copy.deepcopy(node_images.get(item.get('output_id'), {})), **item}
            for item in result['image_items']
        ]
        result.update({
            'executed_prompt': executed_prompt, 'provider_id': route.provider_id,
            'provider_name': route.provider_name, 'model': route.model, 'route': route.to_dict(),
            'history_id': history_record['id'], 'registered_revision': registered_revision,
            'reference_note': history_record.get('reference_note') or '',
        })
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].pop('image_poll', None)
            CANVAS_TASKS[task_id].update({'status': 'succeeded', 'result': result, 'error': '', 'updated_at': time.time()})
        await _retire_private_image_polls(project_id, receipt, receipt['slots'])
        update_project_image_task_progress(task_id, 'completed')
        downloads(_app_main).discard(progress_history_id)
        # The Store commit above decides the business terminal state.  Snapshot,
        # cleanup, and websocket failures must never rewrite that success as a
        # failed task; restart reconciliation uses the terminal history marker.
        try:
            await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
        except Exception:
            pass
        try:
            await cleanup_project_generation_orphans(project_id)
            if not hooks:
                await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
        except Exception:
            pass
        return
    except asyncio.CancelledError:
        if not project_image_task_cancel_requested(task_id):
            raise
        if not hooks:
            with CANVAS_TASK_LOCK:
                orphan_ids = PROJECT_IMAGE_GENERATION_ORPHANS.setdefault(project_id, set())
                orphan_ids.update((item.get('asset_id') for item in generated_items if item.get('asset_id') and item.get('asset_id') not in preexisting_asset_ids))
            await cleanup_project_generation_orphans(project_id)
    except Exception as exc:
        if project_image_task_cancel_requested(task_id):
            with CANVAS_TASK_LOCK:
                orphan_ids = PROJECT_IMAGE_GENERATION_ORPHANS.setdefault(project_id, set())
                orphan_ids.update((item.get('asset_id') for item in generated_items if item.get('asset_id') and item.get('asset_id') not in preexisting_asset_ids))
            await cleanup_project_generation_orphans(project_id)
            return
        result_queue = downloads(_app_main)
        queued_result = result_queue.find_task(project_id, task_id)
        if browser_partial and queued_result and (
                queued_result['history_id'] != progress_history_id
                or not all(item.get('output') for item in queued_result['items'])):
            browser_partial = None
        if queued_result and not hooks and not browser_partial:
            opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
            if result_queue.generation_pending(queued_result, opened['canvas']):
                queued_result = None
        # A download queue only tracks outputs the provider returned, not rejected slots.
        provider_failure_with_downloads = batch_item and queued_result and exc in provider_errors
        # 已归档的付费动作遇到人工编辑只能保留历史；队列的自动完成会绕过冲突检查。
        action_conflict = bool(action and hooks and getattr(hooks, 'conflict', False))
        archived_downloads = (bool((browser_partial or action_conflict) and queued_result)
                              or provider_failure_with_downloads and all(item.get('output') for item in queued_result['items']))
        if queued_result and not archived_downloads and not (agent_poll and any(
                slot.get('task_id') and _image_slot_unresolved(slot)
                for slot in receipt['slots'].values())):
            logger.warning('[gen-task %s] retrieval write failed (%s)', task_id,
                           type(exc.cause if isinstance(exc, _CandidateWriteFailure) else exc).__name__)
            generation_failure = None
            if provider_failure_with_downloads:
                generation_failure = {**provider_errors[exc], 'partial_generation': True,
                                      'replay_safe': False, 'automatic_retry': False}
                if isinstance(exc, ImageSubmitNotSent):
                    generation_failure['failure'] = {**generation_failure['failure'],
                                                     'message': '部分图片请求未发出，请检查生成记录。'}
                store_reference_reports(generation_failure)
                pending = [item for item in queued_result['items'] if not item.get('output')]
                # Each unfinished candidate must own exactly one recoverable output and no extra slots.
                if (retry_missing_count and len(generated_items) + len(pending) == payload.n - retry_missing_count
                        and len(pending) == len(retry_download_slots)
                        and {item.get('candidate_index') for item in pending if item.get('url')} == retry_download_slots
                        and not any(item.get('upstream_task_id') for item in queued_result['items'])):
                    generation_failure['retry_missing_count'] = retry_missing_count
            queued_result = await result_queue.failed(queued_result['history_id'],
                exc.cause if isinstance(exc, _CandidateWriteFailure) else exc,
                generation_failure=generation_failure, archived=hooks.archived if generation_failure else ())
            # failed() completes the task itself when every slot is archived; never downgrade that terminal.
            if queued_result.get('status') != 'succeeded':
                with CANVAS_TASK_LOCK:
                    CANVAS_TASKS[task_id].update(status=queued_result.get('status') or 'download_failed',
                        error=queued_result.get('error', ''),
                        download=result_queue.public(queued_result), updated_at=time.time())
            await manager.broadcast_canvas_updated(project_id, _app_main.now_ms())
            return
        detail = getattr(exc, 'detail', None) or str(exc)
        recovery_detail = detail
        if not hooks:
            # Classify by the failed boundary, not by words in an exception or the current UI phase.
            if isinstance(exc, _CandidateWriteFailure) or exc in provider_errors:
                label, reason = browser_failure_description(exc, has_archive=bool(generated_items))
                detail = f'图片{label}：{reason}' if isinstance(exc, _CandidateWriteFailure) else reason
                if label in {'服务商请求失败', '服务商连接或响应接收失败'}:
                    detail = f'{label}：{reason}'
            elif writing_outputs:
                detail = f'图片写回失败：{redact_failure_detail(detail, sensitive=(payload.prompt, project_image_executed_prompt(payload)))}'
            else:
                detail = redact_failure_detail(detail, sensitive=(payload.prompt, project_image_executed_prompt(payload)))
            upstream_status = getattr(getattr(exc, 'response', None), 'status_code', None)
            # The UI replaces an uncertain failure with the charge warning; keep the redacted provider reason
            # in the server log so a 5xx can still be diagnosed.
            logger.warning('[gen-task %s] failed (%s)%s: %s', task_id, type(exc).__name__,
                           f' HTTP {upstream_status}' if upstream_status else '', str(detail)[:300])
        # #234 手动取回：上游任务 id 随失败终态持久化（内存注册表 + canvas history），
        # 失败/重启后 GET 端点凭它主动重查上游成品。
        cause = exc.cause if isinstance(exc, _CandidateWriteFailure) else exc
        accepted = {index: slot for index, slot in receipt['slots'].items() if slot.get('task_id')}
        browser_archived_failure = not hooks and bool(generated_items)
        # Terminal writeback includes fully archived slots even if their earlier publication failed.
        resolved_archives = {index: {'settled': True} for index in archived_slots} if browser_archived_failure else {}
        if action_conflict:
            resolved_archives = {index: {'settled': True} for index in accepted}
        unresolved = {index: slot for index, slot in receipt['slots'].items()
                      if index not in resolved_archives and _image_slot_unresolved(slot)
                      and (slot.get('task_id') or index in uncertain_dispatches or isinstance(exc, ImageGenerationTaskTimeout))}
        # Only slots the provider never confirmed keep the unknown-charge rule (#682).
        retrieval_only = not hooks and bool(unresolved) and all(map(_image_slot_retrievable, unresolved.values()))
        unknown = (not hooks or agent_poll) and not retrieval_only and (
            bool(unresolved) or getattr(cause, 'submission_unknown', False))
        unknown_detail = getattr(cause, 'unknown_detail', '') or _IMAGE_UNKNOWN
        if h3_route:
            unknown_detail = (h3.CHANNEL_MISMATCH if any(slot.get('channel_mismatch') for slot in unresolved.values())
                              else f'{h3.task_label(h3.model_channel(route.model))}：{_IMAGE_UNKNOWN}')
        # Keep the sanitized sibling summary; the separate uncertainty flag carries the charge warning.
        if (unknown or retrieval_only) and not browser_archived_failure:
            detail = _IMAGE_RETRIEVAL if retrieval_only else unknown_detail
        bound_poll = (not hooks or agent_poll) and (restart is not None or bool(accepted))
        upstream_task_id = str(getattr(cause, 'upstream_task_id', '') or
                               next((slot['task_id'] for slot in unresolved.values() if slot.get('task_id')),
                                    next((slot['task_id'] for slot in accepted.values()), '')))
        # Rejection diagnostics can echo an ID; that does not establish a provider receipt.
        if browser_partial or action_conflict:
            upstream_task_id = ''
            unknown = bound_poll = False
        if (not upstream_task_id and not browser_batch and not classify and not bound_poll
                and not isinstance(cause, SoonH3SubmitRejected) and not getattr(cause, 'skip_text_task_id', False)):
            upstream_task_id = extract_task_id_from_text(str(recovery_detail))
        failure_time = _app_main.now_ms()
        fail_project_image_task_progress(task_id)
        with CANVAS_TASK_LOCK:
            failure_progress = copy.deepcopy((CANVAS_TASKS.get(task_id) or {}).get('progress') or {})
        failure_result = None
        resolved_status = ('partial_failed' if browser_archived_failure else
                           'timeout' if isinstance(exc, ImageGenerationTaskTimeout) else 'failed')
        # Agent archive ownership stays with its journal even when a deadline fired.
        archived = hooks.archived if hooks else generated_items
        failed_outputs = _history_output_entries(archived, 'image')
        partial_generation = bool(browser_archived_failure or (batch_item and failed_outputs and resolved_status == 'failed'))
        # A published Browser sibling and its download queue keep the original history identity even if another slot is unknown.
        history_id = progress_history_id if partial_generation or action_conflict or (agent_poll and bound_poll) or written_slots else f'generation-{uuid.uuid4().hex}'
        failure_record = {'id': history_id, 'task_id': task_id, 'idempotency_key': payload.idempotency_key or task_id, 'type': 'online-image', 'status': resolved_status, 'prompt': payload.prompt, 'executed_prompt': project_image_executed_prompt(payload), 'angle_preset': payload.angle_preset, 'created_at': started_at, 'createdAt': started_at, 'completed_at': failure_time, 'runMs': max(0, failure_time - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route': route.to_dict(), 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'request_payload': payload.model_dump(), 'progress': failure_progress, 'outputs': failed_outputs, 'result_node_id': payload.result_node_id, 'error': str(detail), 'upstream_task_id': upstream_task_id}
        failure_record.update(metadata)
        failure_record.update(h3_usage)
        failure_record.update(costs.fields())
        if gemini_config:
            failure_record['gemini_image_config'] = gemini_config
        if unknown or bound_poll or isinstance(cause, (ImageSubmitNotSent, MultipartSizeFailure, SoonH3SubmitRejected)):
            failure_record.update(submission_unknown=bool(unknown), bound_image_poll=bool(bound_poll))
        if isinstance(cause, ImageSubmitNotSent) and not unknown and not browser_archived_failure:
            public_failure = describe_failure(cause, route.provider_id)
            failure_record.update(failure=public_failure['failure'], details=public_failure['details'])
        if ((queued_route or getattr(cause, 'soon_native_retrieval', False)) and not unknown
                and getattr(cause, 'provider_confirmed_failure', False)):
            failure_record['provider_confirmed_failure'] = True
        store_reference_reports(failure_record)
        if unresolved:
            failure_record['image_poll'] = {**receipt, 'slots': {
                **_image_slot_outcomes(receipt['slots']), **resolved_archives, **unresolved}}
        if classify:
            if isinstance(detail, dict) and detail.get('code') in {'CONFIRM_STALE', 'PREFLIGHT_STALE'}:
                policy = {'failure': detail, 'replay_safe': False, 'automatic_retry': False}
            else:
                policy = provider_errors.get(exc) or describe_failure(None, route.provider_id)
            if received_output or failed_outputs or upstream_task_id or len(provider_errors) != payload.n or any(
                not outcome['replay_safe'] or outcome['failure']['code'] != policy['failure']['code']
                for outcome in provider_errors.values()
            ):
                policy = {**policy, 'replay_safe': False, 'automatic_retry': False}
            if isinstance(cause, ImageSubmitNotSent) and (received_output or failed_outputs or upstream_task_id):
                policy = {**policy, 'failure': {**policy['failure'],
                          'message': '部分图片请求未发出，请检查生成记录。'}}
            if policy['failure']['code'] == 'RATE_LIMITED':
                policy['retry_after_seconds'] = max(outcome.get('retry_after_seconds', 0)
                                                    for outcome in provider_errors.values())
            if unknown and agent_poll:
                policy = {**policy, 'failure': {'code': 'IMAGE_SUBMISSION_UNKNOWN', 'message': unknown_detail},
                          'replay_safe': False, 'automatic_retry': False}
            if action_conflict:
                policy = {'failure': {'code': 'CONFLICT', 'message': '图片已保存，节点已被编辑，未写回画布。'},
                          'replay_safe': False, 'automatic_retry': False}
            detail = policy['failure']['message']
            failure_record.update(policy, error=detail)
        elif not hooks and resolved_status == 'failed' and not unknown and not failed_outputs:
            # Browser history shares the display category, not the Agent's replay or batch policy.
            failure_record['failure'] = (provider_errors.get(exc) or describe_failure(None, route.provider_id))['failure']
        if browser_partial:
            failure_record.update(candidate_outcomes=browser_partial, submission_unknown=False, bound_image_poll=False,
                                  image_poll=None)
            failure_record['retry_missing_count'] = len(_browser_partial_retry_slots(failure_record))
        elif browser_archived_failure:
            # Without proved slot rejections, preserve original receipts and do not offer a replacement POST.
            outputs_by_slot = {}
            for item in failed_outputs:
                outputs_by_slot.setdefault(item.get('candidate_index'), []).append(item['output_id'])
            rows = []
            for index, ordinal in enumerate(output_slots):
                ids = outputs_by_slot.get(ordinal, [])
                outcome = ({'status': 'succeeded', 'possible_charge': False} if ids else
                           rejected_slots.get(index, {'status': 'unknown', 'possible_charge': True}))
                rows.append({**outcome, 'candidate_index': ordinal, 'output_ids': ids, 'retry_eligible': False})
            failure_record['candidate_outcomes'] = rows
        if partial_generation:
            failure_record['partial_generation'] = True
            if retry_missing_count and not retry_download_slots and not upstream_task_id:
                failure_record['retry_missing_count'] = retry_missing_count
            if archived_downloads:
                failure_record['download'] = {**result_queue.public(queued_result), 'status': 'succeeded'}
                if browser_partial:
                    failure_record['download'].update(error='', upstream_task_id='')
                    upstream_by_output = {item['output']['output_id']: item.get('upstream_task_id')
                                          for item in queued_result['items'] if item['output'].get('output_id')}
                    for row in browser_partial:
                        observed_ids = {upstream_by_output.get(output_id) for output_id in row['output_ids']} - {None, ''}
                        if len(observed_ids) == 1 and not row.get('upstream_task_id'):
                            row['upstream_task_id'] = next(iter(observed_ids))
        try:
            failed_canvas = await settle_with_readable_history(
                settle, 'fail_image_generation',
                project_id,
                payload.result_node_id,
                task_id,
                failure_record,
                require_pending=True,
                **({'images': archived} if partial_generation else {}),
            )
            if partial_generation:
                durable = durable_project_image_task(failed_canvas, task_id)
                failure_result = durable_project_image_result(project_id, failed_canvas, durable)
                failure_result['registered_revision'] = registered_revision
                if browser_archived_failure:
                    failure_record = durable['history_record']
            else:
                failure_result = {'history_recorded': True, 'history_record': failure_record, 'project_id': project_id, 'project_revision': failed_canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in failed_canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None)}
            browser_partial_flushed = False
            try:
                await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
            except Exception:
                pass
            else:
                browser_partial_flushed = True
                await _retire_private_image_polls(project_id, receipt, set(accepted) - set(unresolved))
            try:
                if archived_downloads and not browser_partial:
                    result_queue.discard(progress_history_id)
                elif browser_partial and archived_downloads and browser_partial_flushed:
                    result_queue.discard(progress_history_id, project_id=project_id,
                                         generation=queued_result['generation'])
                if not hooks:
                    await manager.broadcast_canvas_updated(project_id, int(failed_canvas.get('updated_at') or failure_time))
            except Exception:
                pass
        except Exception:
            if hooks:
                raise  # Agent supervision reconciles with the same journal writer.
            try:
                opened, durable = await asyncio.to_thread(
                    recover_project_image_task,
                    project_id,
                    task_id,
                    termination_reason='failure_commit_unknown',
                    termination_error=f'失败终态提交结果未知：{detail}',
                )
                if durable is not None and durable.get('status') != 'pending':
                    resolved_status = str(durable.get('status') or 'failed')
                    failure_record = copy.deepcopy(durable.get('history_record') or failure_record)
                    failure_result = durable_project_image_result(project_id, opened.get('canvas') or {}, durable)
                    detail = str(durable.get('error') or '')
            except Exception:
                pass
        with CANVAS_TASK_LOCK:
            if not hooks and resolved_status != 'succeeded':
                orphan_ids = PROJECT_IMAGE_GENERATION_ORPHANS.setdefault(project_id, set())
                orphan_ids.update((item.get('asset_id') for item in generated_items if item.get('asset_id') and item.get('asset_id') not in preexisting_asset_ids))
            CANVAS_TASKS[task_id].pop('image_poll', None)
            CANVAS_TASKS[task_id].update({
                **({'image_poll': failure_record['image_poll']} if 'image_poll' in failure_record else {}),
                'status': resolved_status,
                'error': '' if resolved_status == 'succeeded' else str(detail),
                'upstream_task_id': upstream_task_id,
                **{key: failure_record[key] for key in ('submission_unknown', 'bound_image_poll', 'candidate_outcomes',
                                                          'retry_missing_count', 'partial_generation') if key in failure_record},
                'status_code': 200 if resolved_status in {'succeeded', 'partial_failed'} else getattr(exc, 'status_code', 500),
                'result': failure_result,
                'updated_at': time.time(),
            })
        if resolved_status == 'succeeded':
            update_project_image_task_progress(task_id, 'completed')
        elif resolved_status == 'cancelled':
            update_project_image_task_progress(task_id, 'cancelled')
        elif resolved_status == 'timeout':
            update_project_image_task_progress(task_id, 'timeout')
        else:
            fail_project_image_task_progress(task_id)
        await cleanup_project_generation_orphans(project_id)

def _build_video_history_record(task_id: str, payload: ProjectVideoGenerationRequest, request_snapshot: VideoGenerationRequest, route, references: Optional[List[Dict[str, Any]]], generated_items: List[Dict[str, Any]], started_at: int, completed_at: int, status: str, error: str = '') -> Dict[str, Any]:
    record = {'id': f'generation-{uuid.uuid4().hex}', 'task_id': task_id, 'type': 'online-video', 'status': status, 'prompt': payload.prompt, 'executed_prompt': payload.prompt, 'created_at': started_at, 'createdAt': started_at, 'completed_at': completed_at, 'runMs': max(0, completed_at - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'references': [{'asset_id': item['asset_id'], 'kind': item['kind']} for item in (references or [])], 'outputs': _history_output_entries(generated_items, 'video'), 'result_node_id': payload.result_node_id}
    record.update(_video_history_admission(payload.model_dump()))
    if error:
        record['error'] = str(error)
    return record

async def _execute_agent_project_video(project_id, task_id, request_snapshot, route, references, provider, plan, receive, claim):
    async def before_submit():
        if project_video_task_cancel_requested(task_id):
            raise asyncio.CancelledError
        async def enter_dispatch(write, *args, **kwargs):
            return await _video_store_io(_app_main.project_store_call, 'claim_agent_video_dispatch',
                                         project_id, task_id, write, *args, **kwargs)

        await claim(enter_dispatch)
        if project_video_task_cancel_requested(task_id):
            raise asyncio.CancelledError
        return True

    token = PROJECT_MEDIA_ADAPTER_PROJECT.set(project_id)
    try:
        wire = agent_project_video_wire(request_snapshot, route.provider_id, route.model, references)
        raw = await _image_generation.execute_canvas_video(wire, provider, on_provider_task=receive,
                                                           agent_video_plan=plan, before_submit=before_submit)
    finally:
        PROJECT_MEDIA_ADAPTER_PROJECT.reset(token)
    return _agent_video_candidates(raw), raw


def _agent_video_archive_locator(task_id):
    return f'agent-video-task:{task_id}'


async def _find_agent_video_archive(project_id, task_id):
    locator = _agent_video_archive_locator(task_id)
    assets = await _video_store_io(_app_main.project_store_call, 'list_media', project_id)
    matches = [asset for asset in assets if asset.get('kind') == 'video' and any(
        source.get('type') == 'online_generation' and source.get('locator') == locator
        for source in asset.get('sources') or [] if isinstance(source, dict)
    )]
    if len(matches) > 1:
        raise ProjectStoreError('无法确认原 Agent 视频的唯一归档。')
    return [{key: asset[key] for key in ('asset_id', 'kind', 'name', 'mime_type')} for asset in matches]


def _agent_video_candidates(raw):
    urls = raw.get('videos') or []
    if len(urls) != 1:
        raise ProjectStoreError('原视频任务未返回唯一结果')
    return [{'type': 'url', 'value': urls[0], 'mime_type': 'video/mp4'}]


async def run_project_video_task(task_id: str, project_id: str, payload: ProjectVideoGenerationRequest, request_snapshot: VideoGenerationRequest, route, registered_revision: int, references: Optional[List[Dict[str, Any]]]=None, provider: Optional[Mapping[str, Any]]=None, *, agent_plan=None, agent_claim=None):
    started_at = _app_main.now_ms()
    generated_items = []
    references_seen: List[Dict[str, Any]] = []
    preexisting_asset_ids = set()
    dispatch_missing = False
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(task_id)
        if isinstance(current, dict) and (current.get('cancel_requested') or current.get('status') == 'cancelled'):
            return  # 取消路径接管终态；worker 不再调用 provider，避免重复计费。
        CANVAS_TASKS[task_id]['status'] = 'running'
        CANVAS_TASKS[task_id]['updated_at'] = time.time()

    if not _track_live_video_worker(task_id):
        return
    accepted_provider_task = {}

    async def on_provider_task(info: Dict[str, Any]):
        # #82：受理即保存原服务商任务 ID。首次 GET 前 flush，避免轮询期间重启却丢失可查询的编号。
        accepted_provider_task.update(copy.deepcopy(info))
        with CANVAS_TASK_LOCK:
            task = CANVAS_TASKS.get(task_id)
            if isinstance(task, dict):
                task['provider_task'] = copy.deepcopy(info)
        try:
            attached = await _video_store_io(_app_main.project_store_call, 'attach_media_generation_provider_task', project_id, task_id, copy.deepcopy(info))
            if attached is not None:
                await _video_store_io(_app_main.project_store_call, 'flush', project_id)
                return True
        except Exception:
            # Browser keeps its best-effort polling; the strict adapter requires a positive receipt write.
            logger.warning('Video provider receipt persistence unavailable for local task %s', task_id)
        return False

    try:
        preexisting_asset_ids = {item.get('asset_id') for item in await asyncio.to_thread(_app_main.project_store_call, 'list_media', project_id) if item.get('asset_id')}
        references = copy.deepcopy(references) if references is not None else await asyncio.to_thread(project_video_all_references, project_id, payload)
        references_seen = references
        if agent_plan is None:
            dispatch_missing = not await _video_store_io(_app_main.project_store_call, 'mark_video_generation_dispatching', project_id, task_id)
        if dispatch_missing:
            if project_video_task_cancel_requested(task_id):
                return
            raise HTTPException(status_code=409, detail='视频任务未发送到服务商，未扣费。')
        # #80：任务级硬超时——provider 挂起时必须到 timeout 终态，不能让节点无限「生成中」。
        timeout_seconds = float(_app_main.video_generation_task_timeout_seconds())
        if request_snapshot.count > 1:
            await _run_project_video_batch(
                task_id, project_id, payload, request_snapshot, route, references, provider, started_at,
                registered_revision, timeout_seconds,
            )
            return
        attempt = (
            _execute_agent_project_video(project_id, task_id, request_snapshot, route, references, provider,
                                         agent_plan, on_provider_task, agent_claim)
            if agent_plan is not None else
            _app_main.execute_project_video_generation(project_id, request_snapshot, route, references, provider, on_provider_task=on_provider_task)
        )
        try:
            candidates, raw = await asyncio.wait_for(attempt, timeout=timeout_seconds)
        except asyncio.TimeoutError:
            raise VideoGenerationTaskTimeout(f'视频生成任务超时：服务商 {int(timeout_seconds)} 秒内未返回结果') from None
        archive_options = {'source_locator': _agent_video_archive_locator(task_id)} if agent_plan is not None else {}
        for candidate in candidates:
            generated_items.append(await archive_project_generated_video(project_id, candidate, len(generated_items),
                                                                         store_io=_video_store_io, **archive_options))
        if not generated_items:
            raise ProjectStoreError('在线模型没有返回视频')
        completed_at = _app_main.now_ms()
        history_record = _build_video_history_record(task_id, payload, request_snapshot, route, references_seen, generated_items, started_at, completed_at, 'succeeded')
        canvas = await settle_with_readable_history(_video_store_io, _app_main.project_store_call, 'complete_media_generation', project_id, payload.result_node_id, generated_items, history_record, media_kind='video', task_id=task_id, require_pending=True)
        await _video_store_io(_app_main.project_store_call, 'flush', project_id)
        base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
        video_items = [{**item, 'url': base + urllib.parse.quote(item['asset_id'], safe='')} for item in generated_items]
        result = {'prompt': payload.prompt, 'videos': [item['url'] for item in video_items], 'video_items': video_items, 'media_items': video_items, 'provider_id': route.provider_id, 'provider_name': route.provider_name, 'model': route.model, 'route': route.to_dict(), 'history_id': history_record['id'], 'history_recorded': True, 'history_record': _public_video_history(history_record) if agent_plan is not None else history_record, 'project_id': project_id, 'project_revision': canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None), 'raw': raw if agent_plan is None and isinstance(raw, dict) else {}}
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].update({'status': 'succeeded', 'result': result, 'error': '', 'updated_at': time.time()})
        await cleanup_project_generation_orphans(project_id, store_io=_video_store_io)
        await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or completed_at))
    except Exception as exc:
        # #80/#83：timeout 与 failed 分开落终态；已下载的视频写入终态 outputs（#83 语义），
        # 不再以孤儿身份被清理（#79 改进后孤儿也进回收区，双保险）。
        terminal_status = 'timeout' if isinstance(exc, VideoGenerationTaskTimeout) else 'failed'
        detail = getattr(exc, 'detail', None) or str(exc)
        status_code = getattr(exc, 'status_code', 500)
        outcome = {}
        receipt = None
        if dispatch_missing or (agent_plan is not None and getattr(exc, 'definitely_not_sent', False)):
            outcome = {'code': _VIDEO_UNSUBMITTED, 'status_code': status_code}
        elif accepted_provider_task.get('task_id') and not isinstance(exc, _image_generation.VideoTaskFailed):
            receipt = _retained_video_poll({'request_payload': payload.model_dump(), 'created_at': started_at / 1000}, accepted_provider_task)
            outcome = {**_video_poll_fields(receipt), 'status_code': 504 if terminal_status == 'timeout' else 502}
            diagnostic = detail.get('message') if isinstance(detail, dict) else detail
            detail = redact_failure_detail(diagnostic, sensitive=(payload.prompt, *sensitive_provider_values(provider or {})))
            charge_notice = '服务商可能已扣费，不会自动重新提交。'
            if '可能已扣费' not in detail:
                detail = f'{detail}。{charge_notice}'
        elif getattr(exc, 'submission_unknown', False) and isinstance(detail, dict):
            outcome = {**_video_poll_fields(), 'code': detail['code'], 'status_code': status_code}
            detail = detail['message']
        if agent_plan is not None and isinstance(detail, dict):
            if detail.get('code') and not outcome:
                outcome = {'code': detail['code'], 'status_code': status_code}
            detail = detail.get('message') or '无法完成本次 Agent 视频。'
        if submit_failure := getattr(exc, 'video_submit_failure', None):
            outcome['failure'] = submit_failure
        failure_time = _app_main.now_ms()
        failure_record = _build_video_history_record(task_id, payload, request_snapshot, route, references_seen, generated_items, started_at, failure_time, terminal_status, error=detail)
        failure_record.update(outcome)
        if receipt:
            failure_record['video_poll'] = receipt
        failure_result = None
        failed_canvas = None
        # A lost reservation owns only its history entry, not a replacement node with the same ID.
        failed_node_id = '' if dispatch_missing else payload.result_node_id
        try:
            failed_canvas = await settle_with_readable_history(
                _video_store_io, _app_main.project_store_call, 'fail_media_generation', project_id, failed_node_id, task_id,
                failure_record, require_pending=bool(accepted_provider_task.get('task_id')),
            )
            await _video_store_io(_app_main.project_store_call, 'flush', project_id)
            await manager.broadcast_canvas_updated(project_id, int(failed_canvas.get('updated_at') or failure_time))
            failure_result = {'history_recorded': True, 'history_record': _public_video_history(failure_record), 'project_id': project_id, 'project_revision': failed_canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in failed_canvas.get('nodes') or [] if item.get('id') == failed_node_id), None)}
        except Exception:
            if accepted_provider_task.get('task_id') and failed_canvas is None:
                try:
                    failed_canvas = (await _video_store_io(_app_main.project_store_call, 'open_project', project_id))['canvas']
                except (OSError, ProjectStoreError):
                    pass
        if accepted_provider_task.get('task_id') and failed_canvas is not None:
            # Report the actual CAS winner, not the attempted failure after a completion or cancel.
            durable = durable_project_video_task(failed_canvas, task_id)
            if durable and durable.get('history_record'):
                terminal_status = durable['status']
                detail = durable['error']
                outcome = {key: durable[key] for key in (*_video_poll_fields(), 'failure') if key in durable}
                status_code = 200 if terminal_status == 'succeeded' else durable.get('status_code', status_code)
                failure_result = durable_project_video_result(project_id, failed_canvas, durable)
                failure_result['registered_revision'] = registered_revision
        with CANVAS_TASK_LOCK:
            if terminal_status == 'succeeded' or CANVAS_TASKS[task_id].get('cancelled_by_user'):
                if terminal_status == 'succeeded':
                    CANVAS_TASKS[task_id].update(status='succeeded', error='', result=failure_result, updated_at=time.time())
                return
            orphan_ids = PROJECT_VIDEO_GENERATION_ORPHANS.setdefault(project_id, set())
            orphan_ids.update((item.get('asset_id') for item in generated_items if item.get('asset_id') and item.get('asset_id') not in preexisting_asset_ids))
            CANVAS_TASKS[task_id].update({'status': terminal_status, 'error': str(detail), 'status_code': status_code, 'result': failure_result, 'updated_at': time.time(), **outcome})
        await cleanup_project_generation_orphans(project_id, store_io=_video_store_io)

async def shutdown_project_generation_tasks() -> bool:
    """Pause accepted video polls and downloads; report whether video workers drained."""
    result_queue = downloads(_app_main)
    await result_queue.shutdown()
    with CANVAS_TASK_LOCK:
        video_workers = set(PROJECT_VIDEO_GENERATION_FUTURES.values()) | set(_VIDEO_RESUME_WORKERS.values())
        video_workers.update(worker for workers in _VIDEO_LIVE_WORKERS.values() for worker in workers)
        workers_to_drain = video_workers | _EXECUTOR_IMAGE_WORKERS
    for worker in workers_to_drain:
        _cancel_generation_worker(worker)
    with CANVAS_TASK_LOCK:
        workers_to_drain.update(_VIDEO_STORE_WRITES)
    if not await _wait_generation_workers(workers_to_drain):
        return False
    with CANVAS_TASK_LOCK:
        active_tasks = []
        for task_id, task in CANVAS_TASKS.items():
            if task.get('type') not in {'project-online-image', 'project-online-video'}:
                continue
            if task.get('status') not in {'registering', 'queued', 'running'}:
                continue
            if str(task_id).startswith('agent_img_'):
                continue  # Agent lifetime drains first; never bypass its journal writer.
            active_tasks.append((str(task_id), copy.deepcopy(task)))

    for task_id, task in active_tasks:
        project_id = str(task.get('project_id') or '')
        result_node_id = str(task.get('result_node_id') or '')
        if not project_id or not result_node_id:
            continue
        if task.get('type') == 'project-online-video':
            try:
                opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
            except ProjectNotFound:
                opened = {}
            durable = durable_project_video_task(opened.get('canvas') or {}, task_id) or {}
            provider_task = durable.get('provider_task') or {}
            if (durable.get('status') != 'pending' or is_video_batch(provider_task) or provider_task.get('task_id')
                    or durable.get('video_submission_state') in {'dispatching', 'agent_dispatch_armed'}):
                # Restart may poll an accepted ID, or record a no-ID dispatch as ambiguous (#544).
                with CANVAS_TASK_LOCK:
                    current = CANVAS_TASKS.get(task_id)
                    if current is not None and current.get('status') in {'registering', 'queued', 'running'}:
                        CANVAS_TASKS.pop(task_id)
                continue
        if task.get('type') == 'project-online-image' and not task.get('cancel_requested'):
            try:
                opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
                if _image_poll_receipt(opened.get('canvas') or {}, task_id):
                    # Stop local writes without replacing a potentially accepted receipt with cancellation.
                    with CANVAS_TASK_LOCK:
                        current = CANVAS_TASKS.get(task_id)
                        if current is not None and current.get('status') in {'registering', 'queued', 'running'}:
                            current.update(cancel_requested=True, updated_at=time.time())
                    continue
            except (ProjectStoreError, OSError, ValueError):
                pass
            try:
                checkpoint = result_queue.find_task(project_id, task_id)
                if checkpoint is not None:
                    result_queue.validate(checkpoint, project_id)
                    # Shutdown is a pause, not user cancellation of an already-paid result (#493).
                    continue
            except (ProjectStoreError, OSError, ValueError):
                pass  # Unprovable ownership must not preserve a live generation.
        with CANVAS_TASK_LOCK:
            current = CANVAS_TASKS.get(task_id)
            if current is not None:
                current.update(cancel_requested=True, updated_at=time.time())
        request_payload = copy.deepcopy(task.get('request_payload') or {})
        route = copy.deepcopy(task.get('route') or {})
        completed_at = _app_main.now_ms()
        created_value = float(task.get('created_at') or 0)
        created_at = int(created_value * 1000) if 0 < created_value < 10_000_000_000 else int(created_value or completed_at)
        history_record = {
            'id': f'generation-{uuid.uuid4().hex}',
            'task_id': task_id,
            'idempotency_key': str(task.get('idempotency_key') or request_payload.get('idempotency_key') or ''),
            'type': 'online-image' if task.get('type') == 'project-online-image' else 'online-video',
            'status': 'cancelled',
            'prompt': str(request_payload.get('prompt') or ''),
            'executed_prompt': str(request_payload.get('prompt') or ''),
            'created_at': created_at,
            'createdAt': created_at,
            'completed_at': completed_at,
            'runMs': max(0, completed_at - created_at),
            'routing_mode': request_payload.get('routing_mode'),
            'requested_provider_id': request_payload.get('provider_id'),
            'requested_model': request_payload.get('model'),
            'actual_provider_id': route.get('provider_id') or task.get('provider_id'),
            'actual_provider_name': route.get('provider_name') or '',
            'actual_model': route.get('model') or task.get('model'),
            'model': route.get('model') or task.get('model'),
            'route_reason': route.get('reason') or '',
            'request_payload': request_payload,
            'params': request_payload,
            'outputs': [],
            'result_node_id': result_node_id,
            'error': '应用关闭，生成任务已明确终止',
            'termination_reason': 'service_shutdown',
        }
        try:
            canvas = await asyncio.to_thread(
                _app_main.project_store_call,
                'cancel_media_generation',
                project_id,
                result_node_id,
                task_id,
                history_record,
            )
            try:
                await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
            except Exception:
                pass
            with CANVAS_TASK_LOCK:
                current = CANVAS_TASKS.get(task_id)
                if current is not None:
                    current.update({
                        'status': 'cancelled',
                        'error': history_record['error'],
                        'termination_reason': 'service_shutdown',
                        'result': {
                            'history_recorded': True,
                            'history_record': history_record,
                            'project_id': project_id,
                            'project_revision': canvas.get('revision'),
                            'result_node_id': result_node_id,
                            'final_node': next((item for item in canvas.get('nodes') or [] if item.get('id') == result_node_id), None),
                        },
                        'updated_at': time.time(),
                    })
        except InvalidMutation:
            # A worker may have won the terminal CAS immediately before shutdown.
            continue
        except Exception:
            continue
    return True

async def cleanup_project_generation_orphans(project_id: str, *, store_io=asyncio.to_thread):
    def cleanup():
        with project_lifecycle_lock(project_id):
            with CANVAS_TASK_LOCK:
                if any((item.get('type') in {'project-online-image', 'project-online-video'} and item.get('project_id') == project_id and (item.get('status') in {'queued', 'running'}) for item in CANVAS_TASKS.values())):
                    return
                candidates = PROJECT_IMAGE_GENERATION_ORPHANS.pop(project_id, set()) | PROJECT_VIDEO_GENERATION_ORPHANS.pop(project_id, set())
            for asset_id in candidates:
                try:
                    # #79/D3: 系统回收默认进回收区（7 天可恢复），不再静默硬删。
                    # 记录层修复（#83）后，取消/失败的已归档图会被历史引用而留在资源库；
                    # 这里只处理真正的孤儿（记录层故障/重启竞态），移入回收区供用户找回。
                    _app_main.project_store_call('trash_unreferenced_generation_media', project_id, asset_id)
                except Exception:
                    continue
    await store_io(cleanup)

def reserve_project_image_task(project_id: str, task_id: str, payload: ProjectImageGenerationRequest, route) -> Optional[Dict[str, Any]]:
    idempotency_key = str(payload.idempotency_key or '').strip()
    with project_lifecycle_lock(project_id):
        with CANVAS_TASK_LOCK:
            expiry = time.time() - 24 * 60 * 60
            for expired_id, expired_task in list(CANVAS_TASKS.items()):
                if (expired_task.get('type') == 'project-online-image'
                        and expired_task.get('status') in {'succeeded', 'partial_failed', 'failed', 'timeout', 'cancelled'}
                        and float(expired_task.get('updated_at') or 0) < expiry):
                    CANVAS_TASKS.pop(expired_id, None)
                    PROJECT_IMAGE_GENERATION_FUTURES.pop(expired_id, None)
            if idempotency_key:
                existing = next(
                    (
                        task for task in CANVAS_TASKS.values()
                        if task.get('type') == 'project-online-image'
                        and str(task.get('project_id') or '') == str(project_id)
                        and str(task.get('idempotency_key') or '') == idempotency_key
                    ),
                    None,
                )
                if existing is not None:
                    ensure_project_image_idempotency_match(existing, payload)
                    return copy.deepcopy(existing)
            active_tasks = [task for task in CANVAS_TASKS.values() if task.get('type') == 'project-online-image' and task.get('status') in {'registering', 'queued', 'running'}]
            project_active = [task for task in active_tasks if task.get('project_id') == project_id]
            if len(active_tasks) >= PROJECT_IMAGE_GENERATION_MAX_PENDING:
                raise HTTPException(status_code=429, detail='在线生图队列已满，请等待已有任务完成')
            if len(project_active) >= PROJECT_IMAGE_GENERATION_MAX_PER_PROJECT:
                raise HTTPException(status_code=429, detail='当前项目同时最多运行 8 个在线生图任务')
            CANVAS_TASKS[task_id] = {'id': task_id, 'type': 'project-online-image', 'project_id': project_id, 'result_node_id': payload.result_node_id, 'status': 'registering', 'created_at': time.time(), 'updated_at': time.time(), 'result': None, 'error': '', 'provider_id': route.provider_id, 'model': route.model, 'route': route.to_dict(), 'request_payload': payload.model_dump(), 'idempotency_key': idempotency_key}
    # 首屏需要每个占位格的阶段标签，不能等到候选开始运行再写入。
    update_project_image_task_progress(task_id, 'queued', candidate_phases=['queued'] * int(payload.n))
    return None


async def wait_for_project_image_registration(project_id: str, task_id: str, *, timeout: float = 15) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with CANVAS_TASK_LOCK:
            current = copy.deepcopy(CANVAS_TASKS.get(str(task_id)) or {})
        if not current:
            raise HTTPException(status_code=409, detail='幂等任务注册失败，请重新发起操作')
        if str(current.get('project_id') or '') != str(project_id):
            raise HTTPException(status_code=404, detail='项目生图任务不存在')
        if current.get('status') != 'registering':
            return current
        await asyncio.sleep(0.01)
    raise HTTPException(status_code=409, detail='幂等任务注册超时，请稍后查询')


def _late_retrieval_started_ms(task: Mapping[str, Any]) -> Optional[int]:
    record = task.get('history_record') if isinstance(task.get('history_record'), Mapping) else {}
    for value in (task.get('created_at'), record.get('created_at'), record.get('createdAt')):
        try:
            stamp = float(value or 0)
        except (TypeError, ValueError):
            continue
        if stamp > 0:
            return int(stamp * 1000) if stamp < 1e12 else int(stamp)
    return None


async def _maybe_recover_project_image_task(project_id: str, task_id: str, task: Dict[str, Any], recover: Optional[int]) -> Optional[Dict[str, Any]]:
    """#234 手动取回：failed/timeout 且带上游任务 id 的任务，GET 主动重查上游成品（recover=0 显式关闭）。

    上游已出图 → 归档进项目媒体、succeeded 终态覆盖写入 canvas history（failed→succeeded）、
    同步内存注册表；仍在生成/失败/出错 → 保持原失败快照，响应附 recover 诊断。
    返回 None 表示未触发取回（调用方原样返回快照）。
    """
    if task_id.startswith('agent_img_'):
        return None  # Late retrieval cannot safely adopt an already-undone operation.
    if task.get('provider_confirmed_failure'):
        return None
    if task.get('bound_image_poll') or task.get('submission_unknown'):
        # A bound request can only be queried explicitly, using its own account and task ID.
        return await _recover_bound_image_once(project_id, task_id, task) if recover == 1 else None
    if recover is not None and not int(recover):
        return None
    if str(task.get('status') or '') not in {'failed', 'timeout'}:
        return None
    upstream_task_id = str(task.get('upstream_task_id') or '').strip()
    if not upstream_task_id:
        return None
    key = (project_id, task_id)
    with CANVAS_TASK_LOCK:
        if key in _MANUAL_IMAGE_POLLS:
            return None
        # #747 permits simultaneous click and polling retrievals. Reconciliation waits for both.
        _LEGACY_IMAGE_POLLS[key] = _LEGACY_IMAGE_POLLS.get(key, 0) + 1
    try:
        return await _retrieve_legacy_image(project_id, task_id, task, upstream_task_id)
    finally:
        with CANVAS_TASK_LOCK:
            _LEGACY_IMAGE_POLLS[key] -= 1
            if not _LEGACY_IMAGE_POLLS[key]:
                del _LEGACY_IMAGE_POLLS[key]


async def _retrieve_legacy_image(project_id, task_id, task, upstream_task_id):
    provider_id = str(task.get('provider_id') or (task.get('route') or {}).get('provider_id') or '').strip()
    provider = None
    if provider_id:
        try:
            # #381 有意留着用会静默换平台的旧函数：下一行自己比对 candidate['id']，
            # 认不出就退回“按记录里的原平台尝试”（见下方注释），不会发给别家。
            candidate = get_api_provider(provider_id)
            if isinstance(candidate, dict) and str(candidate.get('id') or '').strip().lower() == provider_id.lower():
                provider = candidate
        except Exception:
            provider = None
    if provider is None and provider_id:
        # 平台配置已变更/删除：仍按记录的原平台尝试（无 base_url 时 fetch 会自然失败），
        # 避免把「平台下线」误判成「不可取回」。
        provider = {'id': provider_id, 'name': ''}
    if provider is None:
        return None
    try:
        upstream = await _api_image_task_query.query_upstream_image_task(provider, upstream_task_id, record_history=False)
    except Exception as exc:
        logger.warning(f'[recover {task_id}] upstream query failed: {exc}')
        return {**task, 'recover': {'status': 'failed', 'error': str(exc)[:300]}}
    if not isinstance(upstream, dict) or upstream.get('status') != 'succeeded':
        return {
            **task,
            'recover': {
                'status': str(upstream.get('status') or 'unknown') if isinstance(upstream, dict) else 'unknown',
                'error': str((upstream or {}).get('error') or (upstream or {}).get('message') or '')[:300],
            },
        }
    image_urls = [str(url).strip() for url in (upstream.get('images') or []) if str(url or '').strip()]
    if not image_urls:
        return {**task, 'recover': {'status': 'failed', 'error': '上游已出图但未解析到图片成品'}}
    result_node_id = str(task.get('result_node_id') or (task.get('history_record') or {}).get('result_node_id') or '').strip()
    try:
        recovered_items: List[Dict[str, Any]] = []
        for image_url in image_urls:
            recovered_items.append(_flag_missing_transparency(await archive_project_generated_image(
                project_id, {'type': 'url', 'value': image_url, 'mime_type': 'image/png'}, len(recovered_items)),
                task.get('request_payload')))
    except Exception as exc:
        logger.warning(f'[recover {task_id}] 成品归档失败: {exc}')
        return {**task, 'recover': {'status': 'failed', 'error': f'成品归档失败：{str(exc)[:200]}'}}
    if not recovered_items:
        return {**task, 'recover': {'status': 'failed', 'error': '没有可归档的图片成品'}}
    now = _app_main.now_ms()
    # #747: the start decides which later batches this write may replace. A task rebuilt after a restart
    # or the 24 h registry sweep only has it on the durable record; never substitute now (unknown appends).
    created_ms = _late_retrieval_started_ms(task)
    started = {'created_at': created_ms, 'createdAt': created_ms, 'runMs': max(0, now - created_ms)} if created_ms else {}
    route = copy.deepcopy(task.get('route') or {})
    request_payload = copy.deepcopy(task.get('request_payload') or {})
    success_record = {
        # #747: a polling GET and a click can both retrieve; one id per task lets the Store replay the
        # second write as the same record (history and node dedupe by it) instead of appending twice.
        'id': 'generation-' + hashlib.sha256(f'{task_id}:{upstream_task_id}'.encode()).hexdigest()[:32],
        'task_id': task_id,
        'idempotency_key': str(task.get('idempotency_key') or task_id),
        'type': 'online-image',
        'status': 'succeeded',
        'prompt': str(request_payload.get('prompt') or ''),
        'executed_prompt': str(request_payload.get('prompt') or ''),
        **started,
        'completed_at': now,
        'routing_mode': str(request_payload.get('routing_mode') or ''),
        'requested_provider_id': str(request_payload.get('provider_id') or ''),
        'requested_model': str(request_payload.get('model') or ''),
        'actual_provider_id': str(task.get('provider_id') or route.get('provider_id') or ''),
        'actual_provider_name': str(route.get('provider_name') or ''),
        'actual_model': str(task.get('model') or route.get('model') or ''),
        'model': str(task.get('model') or route.get('model') or ''),
        'route': route,
        'request_payload': request_payload,
        'outputs': _history_output_entries(recovered_items, 'image'),
        'result_node_id': result_node_id,
        'recovered': True,
        'upstream_task_id': upstream_task_id,
    }
    try:
        canvas = await asyncio.to_thread(
            _app_main.project_store_call,
            'complete_image_generation',
            project_id,
            result_node_id,
            recovered_items,
            success_record,
            task_id=task_id,
            require_pending=False,
        )
    except Exception as exc:
        logger.warning(f'[recover {task_id}] succeeded 终态写入失败: {exc}')
        return {**task, 'recover': {'status': 'failed', 'error': f'落画布失败：{str(exc)[:200]}'}}
    base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
    image_items = [{**item, 'url': base + urllib.parse.quote(str(item.get('asset_id') or ''), safe='')} for item in recovered_items]
    result = {
        'prompt': success_record['prompt'],
        'executed_prompt': success_record['executed_prompt'],
        'images': [item['url'] for item in image_items],
        'image_items': image_items,
        'provider_id': success_record['actual_provider_id'],
        'provider_name': success_record['actual_provider_name'],
        'model': success_record['actual_model'],
        'route': route,
        'history_id': success_record['id'],
        'history_recorded': True,
        'history_record': success_record,
        'project_id': project_id,
        'project_revision': canvas.get('revision'),
        'result_node_id': result_node_id,
        'final_node': next((item for item in canvas.get('nodes') or [] if item.get('id') == result_node_id), None),
        'recovered': True,
    }
    with CANVAS_TASK_LOCK:
        CANVAS_TASKS[task_id].update({
            'status': 'succeeded',
            'result': result,
            'error': '',
            'upstream_task_id': upstream_task_id,
            'updated_at': time.time(),
        })
    try:
        await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or now))
    except Exception:
        pass
    return {
        **task,
        'task_id': task_id,
        'project_id': project_id,
        'status': 'succeeded',
        'error': '',
        'upstream_task_id': upstream_task_id,
        'result': result,
        'updated_at': time.time(),
    }


async def recover_agent_image_slots(project_id, task_id, *, manual=False):
    """Settle cold Agent candidates from original receipts, never from a new submission."""
    from app.routers.api_agent_tools import recovered_generation_writer

    key = (project_id, task_id)
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(task_id)
        if key in _MANUAL_IMAGE_POLLS or (current and (
                current.get('project_id') != project_id or not manual or current.get('agent_settled') is False
                or current.get('status') not in {'failed', 'timeout'})):
            return None
        _MANUAL_IMAGE_POLLS.add(key)
    try:
        canvas = (await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id))['canvas']
        task = durable_project_image_task(canvas, task_id, for_poll=True)
        if not task or task['status'] not in ({'pending', 'failed', 'timeout'} if manual else {'pending'}):
            return None
        pending = task['status'] == 'pending'
        receipt = _agent_image_receipt(task, canvas)
        node = next((node for node in canvas['nodes'] if node.get('id') == task['result_node_id']), None)
        write = await asyncio.to_thread(recovered_generation_writer, project_id, task) if receipt and node else None
        if write is None:
            return None
        history_id = receipt['history_id']
        total = int(task['request_payload'].get('n') or 1)
        slots = copy.deepcopy(receipt['slots'])
        prior = next((row for row in canvas.get('history') or [] if row.get('id') == history_id
                      and row.get('task_id') == task_id), {})
        if not pending and not prior:
            return None
        result_queue = downloads(_app_main)
        sidecar_items = {}
        download_generation = None
        try:
            queue = result_queue.load(history_id, project_id)
            await asyncio.to_thread(result_queue.validate, queue, project_id, agent_recovery=True)
            download_generation = queue['generation']
            for item in queue['items']:
                if item.get('candidate_index') is not None and item.get('upstream_output_index') is not None:
                    sidecar_items.setdefault(str(item['candidate_index']), {})[item['upstream_output_index']] = item
        except (OSError, ProjectStoreError, ValueError):
            pass  # A broken checkpoint cannot authorize a different retrieval or a new submission.

        from app.services.soon_runware import RunwareCosts
        costs = RunwareCosts(prior, total)
        retained = []
        h3_usage = {}
        published = {item.get('output_id'): item for item in prior.get('outputs') or []}
        parameters = task['request_payload'].get('image_parameters')
        grouped = bool(parameters and image_actions.grouped_image_action(parameters))
        for index in map(str, range(total)):
            slot = slots.setdefault(index, {'dispatching': True})
            items = sidecar_items.get(index, {})
            recovered = {ordinal: item['output'] for ordinal, item in items.items() if item.get('output')}
            if slot.get('settled'):
                if pending:
                    retained.extend(slot.get('outputs') or recovered.values())
                continue
            if slot.get('failure'):
                continue
            # Try the original, privately checkpointed result link before asking the provider again.
            async def retrieve_original(ordinal, item):
                try:
                    async with asyncio.timeout(min(10, _app_main.AI_REQUEST_TIMEOUT)):
                        recovered[ordinal] = await result_queue.archive(history_id, item['id'], agent_recovery=True,
                            project_id=project_id, generation=download_generation,
                            **({'refresh': _recover_project_image_result_link} if slot.get('soon_h3') else {}))
                except (HTTPException, httpx.HTTPError, ProjectStoreError, OSError, ValueError, TimeoutError):
                    pass
            if grouped and items:
                # 物体共用一次调用；未拿齐前不能把未归档的分片标成成功。
                try:
                    async with asyncio.timeout(min(10, _app_main.AI_REQUEST_TIMEOUT)):
                        batch = await result_queue.archive_layer_batch(project_id, history_id,
                            [item['id'] for item in items.values()], agent_recovery=True, generation=download_generation)
                        recovered = dict(enumerate(batch))
                except (HTTPException, httpx.HTTPError, ProjectStoreError, OSError, ValueError, TimeoutError):
                    recovered = {}
            else:
                await asyncio.gather(*(retrieve_original(ordinal, item) for ordinal, item in items.items()
                                       if ordinal not in recovered and item.get('url')))
            # 一个 SVG 结果横跨两个下载槽，成功后只有预览图占据输出序号。
            expected = {0} if items and parameters and parameters.get('svg_layering') is not None else set(items)
            if not (expected and expected <= recovered.keys()) and slot.get('task_id') and (manual or time.time() < slot['deadline']):
                try:
                    async with asyncio.timeout(min(10, _app_main.AI_REQUEST_TIMEOUT)):
                        outcome, raw = await _reopen_image_poll(
                            project_id, task['provider_id'], history_id, index, slot, manual=True,
                            log_task_id=task_id)
                        if outcome == 'failed':
                            queued = slot.get('soon_h3') or slot.get('soon_runware') or slot.get('soon_native')
                            slots[index] = {'failure': ((raw or {}).get('error') if queued else '')
                                                        or '服务商明确返回任务失败。'}
                            if queued:
                                slots[index]['provider_confirmed_failure'] = True
                        elif outcome == 'completed':
                            costs.observe(index, slot, raw)
                            observed = _h3_usage_observation(project_id, task_id, index, slot, raw, total)
                            if observed:
                                await asyncio.to_thread(write, 'merge_image_generation_usage', project_id,
                                    task['result_node_id'], task_id, history_id, index, observed)
                                h3_usage = soon_h3_usage.merge_history_usage(h3_usage, observed)
                            candidates = extract_images(raw, preserve_url_slots=grouped) or [extract_image(raw)]
                            if grouped:
                                candidates = layer_split_results.ordered_layers(candidates)
                                if items and len(items) != len(candidates):
                                    raise ProjectStoreError('取回的物体数量与原回执不符。')
                                batch = await _direct_split_outputs(project_id, task['request_payload'], candidates,
                                    task_id, soon_native_recovery.output_task_ids(slot, raw),
                                    soon_native_recovery.RECOVERED_VIA, items)
                                recovered = dict(enumerate(batch))
                                expected = set(recovered)
                            for ordinal, candidate in enumerate(() if grouped else candidates):
                                expected.add(ordinal)
                                if ordinal in recovered:
                                    continue
                                item = items.get(ordinal) or {}
                                output_id = item.get('output_id') or 'output-' + _image_slot_output_key(task_id, index, ordinal)
                                existing = published.get(output_id)
                                if existing:
                                    recovered[ordinal] = existing
                                    continue
                                candidate = _image_generation._with_soon_reference_nb3_format(
                                    candidate, slot['model'], task['request_payload'], slot.get('soon_reference_edit'))
                                archived = await archive_project_generated_image(project_id, candidate, ordinal)
                                _flag_missing_transparency(archived, task['request_payload'])
                                soon_native_recovery.record_archived_task_ids(
                                    archived, soon_native_recovery.output_task_ids(slot, raw), task_id, index)
                                if slot.get('soon_native'):
                                    archived['recovered_via'] = soon_native_recovery.RECOVERED_VIA
                                recovered[ordinal] = {**archived, 'output_id': output_id,
                                                      **({'output_order': item['index']} if 'index' in item else {})}
                except (HTTPException, httpx.HTTPError, ProjectStoreError, OSError, ValueError, TimeoutError):
                    pass
            retained.extend(recovered[ordinal] for ordinal in sorted(recovered))
            if expected and expected <= recovered.keys() and not slots[index].get('failure'):
                slots[index] = {'settled': True}
            elif not slots[index].get('failure') and any(item.get('url') for item in items.values()):
                slots[index] = {**slot, 'download_pending': True}

        outstanding = {index: slot for index, slot in slots.items() if _image_slot_unresolved(slot)}
        written = sum(bool(slot.get('settled')) for slot in slots.values())
        succeeded = not outstanding and written == total
        error = (_IMAGE_UNKNOWN if outstanding else '' if succeeded
                 else f'图片未全部写回画布（{written}/{total} 已写回画布）')
        h3_failures = [slot['failure'] for slot in slots.values() if slot.get('provider_confirmed_failure')]
        if h3_failures and not outstanding:
            error = _image_failure_summary([('服务商生成失败', detail) for detail in h3_failures], written, total)
        outputs = _history_output_entries(retained, 'image')
        record = {**prior, **receipt['agent_owner'], 'id': history_id, 'task_id': task_id,
                  'result_node_id': task['result_node_id'], 'type': 'online-image',
                  'status': 'succeeded' if succeeded else 'failed', 'error': error,
                  'request_payload': task['request_payload'], 'route': task['route'],
                  'idempotency_key': task['idempotency_key'], 'actual_provider_id': task['provider_id'],
                  'actual_model': task['model'], 'completed_at': _app_main.now_ms(),
                  'created_at': prior.get('created_at') or round((task.get('created_at') or time.time()) * 1000),
                  'prompt': task['request_payload'].get('prompt') or '', 'download': None,
                  'outputs': outputs,
                  'submission_unknown': bool(outstanding), 'bound_image_poll': bool(outstanding),
                  'failure': {'code': 'IMAGE_SUBMISSION_UNKNOWN' if outstanding else 'GENERATION_FAILED',
                              'message': error} if error else None,
                  **({'provider_confirmed_failure': True} if h3_failures and not outstanding else {}),
                  **({'recovered_via': soon_native_recovery.RECOVERED_VIA}
                     if any(item.get('recovered_via') == soon_native_recovery.RECOVERED_VIA for item in retained) else {}),
                  'partial_generation': bool(error and (outputs or prior.get('outputs'))),
                  'replay_safe': False, 'automatic_retry': False,
                  'image_poll': {**receipt, 'slots': {**_image_slot_outcomes(slots), **outstanding}} if outstanding else None}

        record.update(costs.fields())
        if h3_usage:
            record.update(soon_h3_usage.merge_history_usage(prior, h3_usage))

        def commit_recovery():
            store = _app_main.FIREFLY_PROJECT_STORE
            with store._lock:
                latest = store.open_project(project_id)['canvas']
                durable = durable_project_image_task(latest, task_id, for_poll=True)
                if (not durable or durable['status'] != task['status']
                        or _agent_image_receipt(durable, latest) != receipt
                        or not any(node.get('id') == task['result_node_id'] for node in latest['nodes'])):
                    return latest, False
                write = recovered_generation_writer(project_id, durable)
                if write is None:
                    return latest, False
                live_row = next((row for row in latest.get('history') or []
                                 if row.get('id') == history_id and row.get('task_id') == task_id), {})
                if prior and not live_row:
                    return latest, False
                # A provider GET cannot grant permission to restore a deleted occurrence.
                live_outputs = live_row.get('outputs') or []
                existing_ids = {item.get('output_id') for item in live_outputs}
                deleted_ids = {item.get('deleted_output_id') for item in live_row.get('deletedOutputTombstones') or []}
                seen = existing_ids | (deleted_ids - {None})
                fresh = [item for item in retained if item.get('output_id') not in seen]
                final = {**record, 'outputs': [*live_outputs, *_history_output_entries(fresh, 'image')],
                         'partial_generation': bool(error and (live_outputs or fresh))}
                for field in ('deletedOutputTombstones', 'result_download_slots', 'download_generation'):
                    if field in live_row:
                        final[field] = live_row[field]
                    else:
                        final.pop(field, None)
                if fresh:
                    if pending and not outstanding:
                        final.pop('image_poll')
                    owner = {'layer_agent_node_id': write.agent_node_id} if grouped else {}
                    committed = write('complete_image_generation', project_id, task['result_node_id'], fresh,
                                      final, task_id=task_id, require_pending=pending, append_recovered=not pending, **owner)
                else:
                    if not outstanding:
                        final.pop('image_poll')
                    committed = write('fail_image_generation', project_id, task['result_node_id'], task_id,
                                      final, require_pending=pending)
                store.flush(project_id)
                return committed, True

        if pending or retained or slots != receipt['slots']:
            canvas, committed = await settle_with_readable_history(run_blocking_to_completion, commit_recovery)
            if not committed:
                return None
            task = durable_project_image_task(canvas, task_id, for_poll=True)
            await _retire_private_image_polls(project_id, receipt, set(receipt['slots']) - set(outstanding))
            if not outstanding:
                result_queue.discard(history_id)
            await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
        snapshot = {**task, 'agent_settled': True, 'project_id': project_id,
                    'result': durable_project_image_result(project_id, canvas, task)}
        with CANVAS_TASK_LOCK:
            if current and CANVAS_TASKS.get(task_id) is current:
                current.pop('image_poll', None)
                current.update(snapshot)
        return snapshot
    except ProjectNotFound:
        return None
    finally:
        with CANVAS_TASK_LOCK:
            _MANUAL_IMAGE_POLLS.discard(key)


async def _direct_split_outputs(project_id, request, candidates, task_id, ids, recovered_via, items=None):
    slots = [{'output_id': items[index]['output_id'] if items else f'output-{_image_slot_output_key(task_id, 0, index)}',
              'soon_task_ids': ids} for index in range(len(candidates))]
    return await layer_split_results.archive_direct_layers(_app_main.project_store_call, project_id, request,
                                                            candidates, slots, task_id, recovered_via)


async def _recover_bound_image_once(project_id, task_id, task):
    recoverable_statuses = {'failed', 'timeout', 'partial_failed'}
    if task.get('status') not in recoverable_statuses:
        return None
    key = (project_id, task_id)
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(task_id)
        if key in _MANUAL_IMAGE_POLLS or not current or current.get('status') not in recoverable_statuses:
            return None
        receipt = _bound_image_receipt(current)
        slots = receipt.get('slots') or {}
        remaining = {index: slot for index, slot in slots.items() if _image_slot_unresolved(slot)}
        bound = [(index, slot) for index, slot in remaining.items() if slot.get('task_id')]
        if not bound:
            return None
        _MANUAL_IMAGE_POLLS.add(key)
        snapshot = copy.deepcopy(current)
    try:
        prior = snapshot.get('history_record') or (snapshot.get('result') or {}).get('history_record') or {}
        if not prior:
            # A failed cancel can leave only the pending receipt and its partial history on disk.
            try:
                opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
            except (HTTPException, ProjectStoreError, OSError):
                return {**snapshot, 'recover': {'status': 'unknown', 'error': _IMAGE_UNKNOWN}}
            prior = next((record for record in opened['canvas'].get('history') or []
                          if record.get('id') == receipt['history_id'] and record.get('task_id') == task_id), {})
        retired = set(slots) - set(remaining)
        outcomes = _image_slot_outcomes(slots)
        total = int(snapshot['request_payload'].get('n') or 1)
        from app.services.soon_runware import RunwareCosts
        costs = RunwareCosts(prior, total)
        # Older receipts pruned settled slots. Only matching output IDs prove which missing slots wrote an image.
        prior_outputs = prior.get('outputs') or []
        output_ids = {item.get('output_id') for item in prior_outputs}
        for index in map(str, range(total)):
            if index not in slots and any(f'output-{_image_slot_output_key(task_id, index, ordinal)}' in output_ids
                                          for ordinal in range(len(prior_outputs))):
                outcomes[index] = {'settled': True}
        diagnostics = {}
        changed = False
        for index, slot in bound:
            observed = {}
            confirmed_error = '服务商明确返回任务失败。'
            try:
                outcome, raw = await _reopen_image_poll(
                    project_id, snapshot.get('provider_id') or (snapshot.get('route') or {}).get('provider_id'),
                    receipt['history_id'], index, slot, manual=True, log_task_id=task_id)
                if outcome not in {'completed', 'failed'}:
                    diagnostics.setdefault(outcome, (raw or {}).get('error')
                                           or ('服务商仍在生成。' if outcome == 'running' else _IMAGE_UNKNOWN))
                    continue
                queued = slot.get('soon_h3') or slot.get('soon_runware') or slot.get('soon_native')
                if queued and outcome == 'failed':
                    confirmed_error = (raw or {}).get('error') or confirmed_error
                recovered = []
                partial = prior.get('status') == 'partial_failed'
                candidate_index = int(index)
                retry_slots = receipt.get('browser_retry_slots') or []
                if partial and candidate_index < len(retry_slots):
                    candidate_index = retry_slots[candidate_index]
                if outcome == 'completed':
                    if not isinstance(raw, dict):
                        raise _ImageOutcomeUnknown(_IMAGE_UNKNOWN)
                    costs.observe(index, slot, raw)
                    observed = _h3_usage_observation(project_id, task_id, index, slot, raw, total)
                    if observed:
                        await asyncio.to_thread(_app_main.project_store_call, 'merge_image_generation_usage',
                            project_id, snapshot['result_node_id'], task_id, receipt['history_id'], index, observed)
                    split = image_actions.grouped_image_action(snapshot['request_payload'].get('image_parameters'))
                    candidates = extract_images(raw, preserve_url_slots=bool(split)) or [extract_image(raw)]
                    if split:
                        recovered = await _direct_split_outputs(project_id, snapshot['request_payload'],
                            layer_split_results.ordered_layers(candidates), task_id,
                            soon_native_recovery.output_task_ids(slot, raw), soon_native_recovery.RECOVERED_VIA)
                        candidates = []
                    for ordinal, candidate in enumerate(candidates):
                        candidate = _image_generation._with_soon_reference_nb3_format(
                            candidate, slot['model'], snapshot['request_payload'], slot.get('soon_reference_edit'))
                        item = _flag_missing_transparency(await archive_project_generated_image(project_id, candidate, ordinal),
                                                          snapshot['request_payload'])
                        soon_native_recovery.record_archived_task_ids(
                            item, soon_native_recovery.output_task_ids(slot, raw), task_id, index)
                        if slot.get('soon_native'):
                            item['recovered_via'] = soon_native_recovery.RECOVERED_VIA
                        identity = _image_slot_output_key(task_id, index, ordinal)
                        recovered.append({**item, 'output_id': f'output-{identity}',
                                          **({'candidate_index': candidate_index} if partial else {})})
                outstanding = {k: v for k, v in remaining.items() if k != index}
                updated_outcomes = {**outcomes, index: {'settled': True} if recovered else {'failure': confirmed_error}}
                outputs = [*(prior.get('outputs') or []), *_history_output_entries(recovered, 'image')]
                written = sum(bool(item.get('settled')) for item in updated_outcomes.values())
                succeeded = not outstanding and written == total
                retrieval_only = bool(outstanding) and all(map(_image_slot_retrievable, outstanding.values()))
                if outstanding:
                    error = _IMAGE_RETRIEVAL if retrieval_only else _IMAGE_UNKNOWN
                elif succeeded:
                    error = ''
                else:
                    failures = [('服务商生成失败', item['failure']) for item in updated_outcomes.values() if item.get('failure')]
                    error = (_image_failure_summary(failures, written, total) if failures
                             else f'图片未全部写回画布（{written}/{total} 已写回画布）')
                record = {**prior, 'id': prior.get('id') or receipt['history_id'],
                          'task_id': task_id, 'type': 'online-image',
                          'result_node_id': snapshot['result_node_id'],
                          'request_payload': snapshot['request_payload'], 'route': snapshot.get('route') or {},
                          'actual_provider_id': snapshot.get('provider_id') or '',
                          'actual_model': snapshot.get('model') or '',
                          'upstream_task_id': next((item['task_id'] for item in outstanding.values()
                                                    if item.get('task_id')), slot['task_id']),
                          'status': 'succeeded' if succeeded else 'partial_failed' if partial else 'failed',
                          'submission_unknown': bool(outstanding) and not retrieval_only,
                          'bound_image_poll': not succeeded,
                          **({'provider_confirmed_failure': True}
                             if queued and outcome == 'failed' and not outstanding else {}),
                          'recovered': bool(recovered) or prior.get('recovered', False),
                          **({'recovered_via': soon_native_recovery.RECOVERED_VIA}
                             if recovered and slot.get('soon_native') else {}),
                          'error': error,
                          'image_poll': {**receipt, 'slots': {**updated_outcomes, **outstanding}} if outstanding else None,
                          'outputs': outputs}
                if partial:
                    slot_ids = [item['output_id'] for item in outputs if item.get('candidate_index') == candidate_index]
                    record['candidate_outcomes'] = [
                        {**row, 'status': 'succeeded' if slot_ids else 'failed',
                         'reason': '' if slot_ids else confirmed_error, 'possible_charge': not bool(slot_ids),
                         'retry_eligible': False, 'output_ids': slot_ids}
                        if row.get('candidate_index') == candidate_index else row
                        for row in prior.get('candidate_outcomes') or [] if isinstance(row, dict)]
                charge_code = (raw or {}).get('charge_failure_code') if queued and outcome == 'failed' else None
                if charge_code and not outstanding:
                    # #720: 已扣费或可能扣费，前端据此不配「未产生结果」和重试建议。
                    record['failure'] = {'code': charge_code, 'message': error, 'hint': ''}
                record.update(costs.fields())
                if observed:
                    record.update(soon_h3_usage.merge_history_usage(prior, observed))
                if recovered:
                    canvas = await asyncio.to_thread(
                        _app_main.project_store_call, 'complete_image_generation', project_id,
                        snapshot['result_node_id'], recovered, record, task_id=task_id, append_recovered=True)
                else:
                    if not outstanding:
                        record.pop('image_poll')
                    canvas = await asyncio.to_thread(
                        _app_main.project_store_call, 'fail_image_generation', project_id,
                        snapshot['result_node_id'], task_id, record)
            except _ImageOutcomeUnknown as exc:
                diagnostics['unknown'] = str(exc)
                continue
            except (HTTPException, httpx.HTTPError, ProjectStoreError, OSError, ValueError, TimeoutError):
                if slot.get('completed'):
                    diagnostics.setdefault('retrieval', _IMAGE_RETRIEVAL)
                else:
                    diagnostics.setdefault('unknown', _IMAGE_UNKNOWN)
                continue
            remaining = outstanding
            outcomes = updated_outcomes
            changed = True
            durable = durable_project_image_task(canvas, task_id)
            result = durable_project_image_result(project_id, canvas, durable)
            snapshot = {**durable, 'project_id': project_id, 'result': result}
            prior = durable['history_record']
            with CANVAS_TASK_LOCK:
                if CANVAS_TASKS.get(task_id) is current:
                    current.pop('image_poll', None)
                    current.update(snapshot)
            retired.add(index)
            try:
                await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
            except Exception:
                # A failed flush cannot authorize removal of the original URLs.
                pass
            else:
                await _retire_private_image_polls(project_id, receipt, retired)
                retired.clear()
            if outcome == 'failed':
                diagnostics['failed'] = confirmed_error
        if changed:
            try:
                await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
            except Exception:
                pass
        if snapshot['status'] != 'succeeded':
            status = next((value for value in ('unknown', 'running', 'retrieval', 'failed') if value in diagnostics), 'unknown')
            return {**snapshot, 'recover': {'status': status, 'error': diagnostics.get(status, _IMAGE_UNKNOWN)}}
        return snapshot
    finally:
        with CANVAS_TASK_LOCK:
            _MANUAL_IMAGE_POLLS.discard(key)

async def _recover_h3_result_link(queue, item, model):
    project_id, history_id = queue['project_id'], queue['history_id']
    request_id = item['upstream_task_id']
    try:
        saved = await asyncio.to_thread(_app_main.project_store_call, 'load_h3_result_download_receipt',
            project_id, queue['node_id'], queue['task_id'], history_id, queue['generation'], item['id'], request_id)
        slot = saved['slot']
        if not slot.get('soon_h3') or slot.get('model') != model or slot.get('task_id') != request_id:
            raise ResultLinkExpired(EXPIRED)
        outcome, raw = await _reopen_image_poll(project_id, queue['provider_id'], history_id,
            saved['candidate_index'], slot, manual=True, saved_h3_urls=saved['urls'])
        if outcome == 'failed':
            raise ResultLinkExpired(EXPIRED)
        if outcome != 'completed':
            raise ResultRecoveryPending('原任务查询暂不可用，可重新取回')
        candidate = extract_images(raw)[item['upstream_output_index']]
        if not str(candidate.get('value', '')).startswith(('https://', 'http://')):
            raise ResultLinkExpired(EXPIRED)
        return result_metadata(candidate, raw, time.time())
    except httpx.HTTPError as exc:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {403, 404, 410}:
            raise ResultLinkExpired(EXPIRED) from None
        raise ResultRecoveryPending('原任务查询暂不可用，可重新取回') from None
    except (KeyError, IndexError, ValueError, HTTPException, ProjectStoreError) as exc:
        if isinstance(exc, (ResultLinkExpired, ResultRecoveryPending)):
            raise
        raise ResultLinkExpired(EXPIRED) from None


async def _recover_project_image_result_link(queue, item):
    """ADR 0017: query the original Soon task; never submit a generation."""
    from firefly_generation import is_soon_provider
    from app.services.generation import image_task_url_for_provider
    opened, durable = await asyncio.to_thread(recover_project_image_task, queue['project_id'],
                                              queue['task_id'], for_download=True)
    upstream_id = item.get('upstream_task_id', '')
    if durable is None or not upstream_id:
        raise ResultLinkExpired(EXPIRED)
    try:
        provider = _app_main.get_api_provider_required(queue['provider_id'], allow_primary_when_empty=False)
    except HTTPException:
        raise ResultLinkExpired(EXPIRED) from None
    headers = _app_main.api_headers(provider=provider)
    if (not is_soon_provider(provider) or provider.get('id') != queue['provider_id']
            or provider_identity(provider, headers) != queue['provider_identity']
            or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}', upstream_id)):
        raise ResultLinkExpired(EXPIRED)
    original = queue.get('history') or {}
    model = queue.get('model') or original.get('actual_model') or (original.get('route') or {}).get('model') or original.get('model')
    if not isinstance(model, str) or not model.strip():
        raise ResultLinkExpired(EXPIRED)
    from app.services import soon_h3_fal as h3
    if h3.model_channel(model):
        if not h3.matches(provider, model):
            raise ResultLinkExpired(EXPIRED)
        return await _recover_h3_result_link(queue, item, model)
    if model.strip().casefold() == SOON_RUNWARE_NB3_MODEL:
        from app.services import soon_runware
        if soon_runware.runware_nb3_matches(provider, model):
            raise ResultLinkExpired(EXPIRED)  # 通用任务端点不是 Runware 任务的结果地址。
    headers = _app_main.api_headers(provider=provider, model=model)
    if queue.get('model_identity') and provider_identity(provider, headers, model=model) != queue['model_identity']:
        raise ResultLinkExpired(EXPIRED)
    if queue.get('soon_reference_edit'):
        invocation_provider = _soon_reference_edit_provider(provider, model)
        if invocation_provider is provider:
            raise ResultLinkExpired(EXPIRED)
    else:
        invocation_provider = _soon_url_auto_provider(provider, model)
    if queue.get('invocation_identity'):
        invocation_headers = _app_main.api_headers(provider=invocation_provider, model=model)
        if provider_identity(invocation_provider, invocation_headers, model=model) != queue['invocation_identity']:
            raise ResultLinkExpired(EXPIRED)
        provider, headers = invocation_provider, invocation_headers
    elif invocation_provider != provider:
        # Legacy queues cannot distinguish the automatic profile from an older native submission.
        raise ResultLinkExpired('无法核验原生成请求身份，不能安全取回；不会重新生成')
    await asyncio.to_thread(_app_main.project_store_call, 'image_result_download_path', queue['project_id'],
        queue['node_id'], queue['task_id'], queue['history_id'], queue['generation'], item['id'])
    try:
        from app.core import ensure_public_generation_target
        from app.services.result_downloads import _PRIVATE_DOWNLOAD
        target, pinned_headers, extensions = await ensure_public_generation_target(
            image_task_url_for_provider(provider, upstream_id, model=model))
        token = _PRIVATE_DOWNLOAD.set(True)
        try:
            from app.services.image_transport import create_image_transport_client, image_response_json, shared_tls_context
            async with create_image_transport_client(phase_tag='poll', timeout=30, follow_redirects=False, trust_env=False,
                                                     verify=await shared_tls_context(trust_env=False)) as client:
                if original.get('recovered_via') == soon_native_recovery.RECOVERED_VIA:
                    # 这批链接是超时后按客户端任务号查回来的；重查沿用取回时 V2 实测可用的 Bearer。
                    # 其他队列保持原鉴权（#493）。
                    headers = soon_native_recovery.query_headers(headers)
                response = await client.get(target, headers={**headers, **pinned_headers}, extensions=extensions)
                if response.status_code in {403, 404}:
                    raise ResultLinkExpired(EXPIRED)
                if response.status_code != 200:
                    raise ResultRecoveryPending('原任务查询暂不可用，可重新取回')
                raw = image_response_json(response)
        finally:
            _PRIVATE_DOWNLOAD.reset(token)
        candidates = extract_images(raw, preserve_url_slots=bool(queue.get('layer_split')))
        candidate = candidates[item['upstream_output_index']]
        if not str(candidate.get('value', '')).startswith(('https://', 'http://')):
            raise ResultLinkExpired(EXPIRED)
        return result_metadata(candidate, raw, time.time())
    except ResultRecoveryPending:
        raise
    except httpx.HTTPError:
        raise ResultRecoveryPending('原任务查询暂不可用，可重新取回') from None
    except (ValueError, IndexError, HTTPException, ProjectStoreError):
        raise ResultLinkExpired(EXPIRED) from None


@router.get('/api/soon/reconciliation')
async def list_soon_reconciliation(request: Request):
    ensure_same_origin_request(request)
    return await request.app.state.soon_reconciler.inbox()


@router.get('/api/project-library/{project_id}/image-result-downloads')
async def list_project_image_result_downloads(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        service = downloads(_app_main)
        # A manual retrieval keeps the old task marker but does not restart generation.
        with CANVAS_TASK_LOCK:
            generating = {task_id for task_id, record in CANVAS_TASKS.items()
                          if record.get('type') == 'project-online-image' and record.get('project_id') == project_id
                          and record.get('status') in {'registering', 'queued', 'running'}}
        groups = []
        for queue in service.project_queues(project_id):
            try:
                await asyncio.to_thread(_app_main.project_store_call, 'image_result_download_path', project_id,
                    queue['node_id'], queue['task_id'], queue['history_id'], queue['generation'], queue['items'][0]['id'])
                service.sync_saved(queue, opened['canvas'])
            except (ProjectNotFound, InvalidMutation):
                continue
            groups.append({**service.public(queue), 'generation_active': queue['task_id'] in generating})
        return {'groups': groups}
    except (ProjectNotFound, InvalidMutation) as exc:
        raise HTTPException(status_code=404, detail='项目不存在或已失效') from exc


@router.get('/api/project-library/{project_id}/image-result-downloads/{history_id}')
async def get_project_image_result_download(project_id: str, history_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        queue = downloads(_app_main).load(history_id, project_id)
        downloads(_app_main).validate(queue, project_id)
        await asyncio.to_thread(_app_main.project_store_call, 'image_result_download_path', project_id,
            queue['node_id'], queue['task_id'], history_id, queue['generation'], queue['items'][0]['id'])
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        downloads(_app_main).sync_saved(queue, opened['canvas'])
        return downloads(_app_main).public(queue)
    except FileNotFoundError as exc:
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        record = next((h for h in opened['canvas'].get('history', []) if h.get('id') == history_id), None)
        if record and (record.get('status') == 'succeeded' or (record.get('partial_generation')
                       and (record.get('download') or {}).get('status') == 'succeeded')):
            return {**(record.get('download') or {'history_id': history_id, 'status': 'succeeded'}),
                    'node_exists': any(n.get('id') == record.get('result_node_id')
                                       for n in opened['canvas'].get('nodes', []))}
        raise HTTPException(status_code=404, detail='待取回结果不存在或已失效') from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=404, detail='待取回结果不存在或已失效') from exc


@router.post('/api/project-library/{project_id}/image-result-downloads/{history_id}/redownload')
async def redownload_project_image_result(project_id: str, history_id: str, request: Request):
    ensure_same_origin_request(request)
    body = await request.body()
    try:
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate field')
                result[key] = value
            return result
        payload = json.loads(body, object_pairs_hook=unique_object) if body else {}
        if not isinstance(payload, dict) or set(payload) - {'item_ids'}:
            raise ValueError('unsupported fields')
        item_ids = payload.get('item_ids')
        if 'item_ids' in payload and (not isinstance(item_ids, list) or not item_ids
                or any(type(i) is not str for i in item_ids) or len(set(item_ids)) != len(item_ids)):
            raise ValueError('invalid items')
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail='只接受非空且不重复的 item_ids 列表') from None
    current = await get_project_image_result_download(project_id, history_id, request)
    if item_ids is not None and not set(item_ids) <= {i['id'] for i in current.get('items', [])}:
        raise HTTPException(status_code=422, detail='结果标识无效或不属于本次生成')
    if current['status'] == 'succeeded':
        return current
    queue = downloads(_app_main).load(history_id, project_id)
    with CANVAS_TASK_LOCK:
        original = CANVAS_TASKS.get(queue['task_id']) or {}
        if original.get('project_id') == project_id and (original.get('status') in {'registering', 'queued', 'running'}
                or original.get('agent_settled') is False):
            return current
    return await downloads(_app_main).resume(project_id, history_id, refresh=_recover_project_image_result_link, item_ids=item_ids)


def _forget_image_recovery_worker(task_id, future):
    with CANVAS_TASK_LOCK:
        if PROJECT_IMAGE_GENERATION_FUTURES.get(task_id) is future:
            PROJECT_IMAGE_GENERATION_FUTURES.pop(task_id, None)


_ADMITTED_BROWSER_IMAGE_STATUSES = (
    'queued', 'running', 'succeeded', 'failed', 'partial_failed', 'timeout', 'cancelled',
    'generated_pending_download', 'download_failed',
)


def _lookup_browser_image_task_id(project_id: str, idempotency_key: str, result_node_id: str) -> Optional[str]:
    matches: set[str] = set()

    def match(record: dict, task_id: Any, payload: Any) -> None:
        if (isinstance(task_id, str) and re.fullmatch(r'project_img_[0-9a-f]{32}', task_id)
                and 'source_node_id' not in record and 'op_id' not in record
                and record.get('project_id', project_id) == project_id
                and isinstance(payload, dict) and payload.get('media_type') == 'image'
                and payload.get('idempotency_key') == idempotency_key
                and payload.get('result_node_id') == result_node_id):
            matches.add(task_id)

    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = _app_main.FIREFLY_PROJECT_STORE
        if store is None:
            return None
        # open_project can repair files and migrate nodes; the hot canvas may contain an unflushed reservation.
        try:
            with store._lock:
                directory = store._project_directory(project_id)
                metadata = _read_json(store._safe_project_path(directory, 'project.json'))
                if metadata.get('id') != project_id or metadata.get('canvas_id') != project_id:
                    return None
                canvas = _read_json(store._safe_project_path(directory, 'canvas.json'))
                if canvas.get('id') != project_id or canvas.get('project_id') != project_id:
                    return None
                try:
                    history = _read_json(store._safe_project_path(directory, 'history.json')).get('records')
                except (OSError, ValueError, ProjectStoreError):
                    history = None
        except (OSError, ValueError, ProjectStoreError):
            return None

        with CANVAS_TASK_LOCK:
            for task_id, task in CANVAS_TASKS.items():
                # The registering reservation already has progress.phase == 'queued', but isn't an admission.
                if (isinstance(task, dict) and task.get('id') == task_id and task.get('type') == 'project-online-image'
                        and task.get('project_id') == project_id
                        and task.get('status') in _ADMITTED_BROWSER_IMAGE_STATUSES
                        and task.get('result_node_id') == result_node_id
                        and task.get('idempotency_key') == idempotency_key):
                    match(task, task_id, task.get('request_payload'))

    nodes = canvas.get('nodes')
    for node in nodes if isinstance(nodes, list) else ():
        if (not isinstance(node, dict) or node.get('id') != result_node_id
                or node.get('type') not in ('image', NODE_TYPE_IMAGE)):
            continue
        pending = node.get('pendingTasks')
        for task in pending if isinstance(pending, list) else ():
            if isinstance(task, dict) and task.get('kind') == 'image' and task.get('idempotencyKey') == idempotency_key:
                match(task, task.get('taskId'), task.get('requestPayload'))

    # A settled task's result node may have been removed; the history row carries its own node binding.
    for task in history if isinstance(history, list) else ():
        if (isinstance(task, dict) and task.get('type') == 'online-image'
                and task.get('status') in _ADMITTED_BROWSER_IMAGE_STATUSES
                and task.get('result_node_id') == result_node_id and task.get('idempotency_key') == idempotency_key):
            match(task, task.get('task_id'), task.get('request_payload'))

    return matches.pop() if len(matches) == 1 else None


@router.get('/api/project-library/{project_id}/image-generation-tasks/by-idempotency')
async def lookup_project_image_task(request: Request, project_id: str, idempotency_key: str = '', result_node_id: str = ''):
    ensure_same_origin_request(request)
    headers = {'Cache-Control': 'no-store'}
    if (0 < len(idempotency_key) <= 240 and idempotency_key == idempotency_key.strip()
            and not idempotency_key.startswith('agent_img_') and 0 < len(result_node_id) <= 200):
        task_id = await asyncio.to_thread(_lookup_browser_image_task_id, project_id, idempotency_key, result_node_id)
        if task_id is not None:
            return JSONResponse({'task_id': task_id, 'idempotency_key': idempotency_key}, headers=headers)
    raise HTTPException(status_code=404, detail='项目生图任务不存在', headers=headers)


@router.get('/api/project-library/{project_id}/image-generation-tasks/{task_id}')
async def get_project_image_task(request: Request, project_id: str, task_id: str, recover: Optional[int] = Query(default=None)):
    """查询项目生图任务。对 failed/timeout 且带上游任务 id 的任务默认主动重查上游成品
    （手动取回，#234；recover=0 显式关闭）。"""
    # #342：重查/恢复会下载上游成品、写入项目媒体并 complete/fail 任务（GET 改状态），
    # 属副作用 GET，要求显式同源头（Origin/Referer）。
    ensure_same_origin_request(request)
    if task_id.startswith('agent_img_') and recover == 1:
        snapshot = await recover_agent_image_slots(project_id, task_id, manual=True)
        if snapshot is not None:
            return _public_image_task(snapshot)
    result_queue = downloads(_app_main)
    queued_result = result_queue.find_task(project_id, task_id)
    poll_before_download = False
    if queued_result:
        opened, durable = await asyncio.to_thread(recover_project_image_task, project_id, task_id, for_download=True)
        if durable is None:
            raise HTTPException(status_code=404, detail='项目生图任务不存在')
        poll_before_download = result_queue.generation_pending(queued_result, opened['canvas'])
        if not poll_before_download:
            if durable['status'] in {'succeeded', 'failed', 'partial_failed', 'timeout', 'cancelled'}:
                snapshot = {**durable, 'result': durable_project_image_result(project_id, opened['canvas'], durable)}
                recovered = await _maybe_recover_project_image_task(project_id, str(task_id), snapshot, recover)
                return _public_image_task(recovered if recovered is not None else snapshot)
            snapshot = {**durable, 'task_id': task_id, 'project_id': project_id,
                        'status': queued_result.get('status'), 'download': result_queue.public(queued_result),
                        'result': durable_project_image_result(project_id, opened['canvas'], durable)}
            return _agent_image_public_snapshot(snapshot) if task_id.startswith('agent_img_') else snapshot
    with CANVAS_TASK_LOCK:
        current = copy.deepcopy(CANVAS_TASKS.get(str(task_id)) or {})
    if current:
        if current.get('type') != 'project-online-image' or str(current.get('project_id') or '') != str(project_id):
            raise HTTPException(status_code=404, detail='项目生图任务不存在')
        current['task_id'] = str(task_id)
        if current.get('agent_settled') is False and current.get('status') in {'succeeded', 'failed', 'timeout', 'cancelled'}:
            # #454: the Agent journal still owns the final write and blocks undo.
            return _agent_image_public_snapshot({**current, 'status': 'cleanup_pending', 'result': None})
        recovered = await _maybe_recover_project_image_task(project_id, str(task_id), current, recover)
        return _public_image_task(recovered if recovered is not None else current)

    try:
        opened, durable = await asyncio.to_thread(recover_project_image_task, project_id, str(task_id), for_poll=poll_before_download)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if durable is None:
        raise HTTPException(status_code=404, detail='项目生图任务不存在')
    canvas = opened.get('canvas') or {}
    receipt = _image_poll_receipt(canvas, str(task_id))
    if durable['status'] == 'pending' and receipt and task_id.startswith('agent_img_'):
        # This status read is passive; never start the browser worker for an Agent task.
        return _public_image_task({**durable, 'project_id': project_id,
                                   'result': durable_project_image_result(project_id, canvas, durable)})
    if durable['status'] == 'pending' and receipt:
        payload = ProjectImageGenerationRequest(**durable['request_payload'])
        snapshot = project_image_request(payload)
        route = _VideoRouteView(durable['route'])
        prior = next((item for item in canvas.get('history') or [] if item.get('id') == receipt['history_id']), None)
        restart = {'receipt': receipt, 'history': prior, 'created_at': durable['created_at']}
        executor = ensure_project_image_generation_executor()
        with CANVAS_TASK_LOCK:
            if existing := CANVAS_TASKS.get(str(task_id)):
                if existing.get('project_id') != project_id or existing.get('type') != 'project-online-image':
                    raise HTTPException(status_code=404, detail='项目生图任务不存在')
                return copy.deepcopy(existing)
            running = {**durable, 'project_id': project_id, 'status': 'running', 'result': None,
                       'image_poll': receipt, 'updated_at': time.time()}
            CANVAS_TASKS[str(task_id)] = running
            try:
                future = executor.submit(
                    lambda: asyncio.run(_run_executor_image_task(
                        str(task_id), project_id, payload, snapshot, route, canvas['revision'], restart=restart)))
            except Exception:
                CANVAS_TASKS.pop(str(task_id), None)
                raise
            PROJECT_IMAGE_GENERATION_FUTURES[str(task_id)] = future
        future.add_done_callback(functools.partial(_forget_image_recovery_worker, str(task_id)))
        return copy.deepcopy(running)
    result = durable_project_image_result(project_id, canvas, durable)
    if durable.get('status') == 'cleanup_pending':
        # Do not cache a recovery that could not prove provenance; the sidecar may become readable again.
        snapshot = {**durable, 'project_id': project_id, 'result': result}
        return _agent_image_public_snapshot(snapshot) if task_id.startswith('agent_img_') else snapshot
    with CANVAS_TASK_LOCK:
        CANVAS_TASKS[str(task_id)] = {
            **copy.deepcopy(durable),
            'project_id': project_id,
            'result': result,
            'updated_at': time.time(),
        }
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    snapshot = {
        **durable,
        'project_id': project_id,
        'task_id': str(task_id),
        'result': result,
    }
    recovered = await _maybe_recover_project_image_task(project_id, str(task_id), snapshot, recover)
    return _public_image_task(recovered if recovered is not None else snapshot)


def _uncertain_image_cancel(receipt):
    return {'status': 'failed', 'error': '取消未能保存。' + _IMAGE_UNKNOWN,
            'upstream_task_id': next((slot['task_id'] for slot in receipt['slots'].values() if slot.get('task_id')), ''),
            'submission_unknown': True, 'bound_image_poll': True, 'image_poll': receipt}


@router.post('/api/project-library/{project_id}/image-generation-tasks/{task_id}/cancel')
async def cancel_project_image_task(project_id: str, task_id: str, request: Request):
    ensure_same_origin_request(request)
    if task_id.startswith('agent_img_'):
        from app.routers.api_agent_tools import cancel_shared_agent_image_task
        return await cancel_shared_agent_image_task(project_id, task_id)
    with CANVAS_TASK_LOCK:
        registered = str(task_id) in CANVAS_TASKS
    restarted = None
    if not registered:
        try:
            opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail='项目生图任务不存在') from exc
        canvas = opened['canvas']
        durable = durable_project_image_task(canvas, task_id, for_poll=True)
        receipt = _image_poll_receipt(canvas, task_id)
        if receipt and durable and durable['status'] == 'pending':
            restarted = {**durable, 'project_id': project_id, 'status': 'running', 'image_poll': receipt}
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(str(task_id))
        if current is None and restarted is not None:
            CANVAS_TASKS[str(task_id)] = current = restarted
        if (
            not isinstance(current, dict)
            or current.get('type') != 'project-online-image'
            or str(current.get('project_id') or '') != str(project_id)
        ):
            raise HTTPException(status_code=404, detail='项目生图任务不存在')
        if current.get('status') == 'cancelled':
            return {'task_id': task_id, 'status': 'cancelled'}
        if current.get('status') not in {'queued', 'running'}:
            raise HTTPException(status_code=409, detail='任务已结束，无法取消')
        if current.get('cancel_requested') and any(
                slot.get('soon_h3') for slot in (current.get('image_poll') or {}).get('slots', {}).values()):
            raise HTTPException(status_code=409, detail='任务已在取消中')
        current['cancel_requested'] = True
        task = copy.deepcopy(current)

    payload = ProjectImageGenerationRequest(**task.get('request_payload', {}))
    route = dict(task.get('route') or {})
    receipt = task.get('image_poll') or {}
    slots = receipt.get('slots') or {}
    upstream_task_id = next((slot['task_id'] for slot in slots.values() if slot.get('task_id')), '')
    cancel_message = '任务已取消；仅停止本地取回，服务商可能已扣费。' if slots else '任务已取消'
    completed_at = _app_main.now_ms()
    created_at = round(float(task.get('created_at') or time.time()) * 1000)
    history_record = {
        'id': f'generation-{uuid.uuid4().hex}',
        'task_id': task_id,
        'idempotency_key': task.get('idempotency_key') or task_id,
        'type': 'online-image',
        'status': 'cancelled',
        'prompt': payload.prompt,
        'executed_prompt': project_image_executed_prompt(payload),
        'angle_preset': payload.angle_preset,
        'created_at': created_at,
        'createdAt': created_at,
        'completed_at': completed_at,
        'runMs': max(0, completed_at - created_at),
        'routing_mode': payload.routing_mode,
        'requested_provider_id': payload.provider_id,
        'requested_model': payload.model,
        'actual_provider_id': route.get('provider_id') or task.get('provider_id') or '',
        'actual_provider_name': route.get('provider_name') or '',
        'actual_model': route.get('model') or task.get('model') or '',
        'model': route.get('model') or task.get('model') or '',
        'route': route,
        'route_reason': route.get('reason') or '',
        'params': project_image_request(payload).to_dict(),
        'request_payload': payload.model_dump(),
        'outputs': [],
        'result_node_id': payload.result_node_id,
        'error': cancel_message,
        **({'upstream_task_id': upstream_task_id} if upstream_task_id else {}),
    }
    try:
        canvas = await asyncio.to_thread(
            _app_main.project_store_call,
            'cancel_image_generation',
            project_id,
            payload.result_node_id,
            task_id,
            history_record,
        )
        await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
    except Exception as exc:
        opened_after_failure = None
        durable_after_failure = None
        try:
            opened_after_failure, durable_after_failure = await asyncio.to_thread(
                recover_project_image_task,
                project_id,
                task_id,
                termination_reason='cancel_persistence_failed',
                termination_error=_IMAGE_UNKNOWN if slots else f'取消结果持久化失败，任务已明确终止：{exc}',
            )
        except Exception:
            durable_after_failure = None
            if slots:
                # Neither terminal write succeeded. Keep the pending receipt, but do not auto-resume it.
                try:
                    await asyncio.to_thread(_app_main.project_store_call, 'attach_media_generation_provider_task',
                                            project_id, task_id, {**receipt, 'cancel_write_failed': True})
                    await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
                except (OSError, ProjectStoreError):
                    logger.warning('取消失败的图片收据暂未能更新')
        recovered_result = None
        if durable_after_failure is not None:
            recovered_result = durable_project_image_result(
                project_id,
                (opened_after_failure or {}).get('canvas') or {},
                durable_after_failure,
            )
        with CANVAS_TASK_LOCK:
            current = CANVAS_TASKS.get(str(task_id))
            if isinstance(current, dict):
                if durable_after_failure is not None:
                    current.update(durable_after_failure, result=recovered_result, updated_at=time.time())
                elif slots:
                    current.update(_uncertain_image_cancel(receipt), updated_at=time.time())
                else:
                    current.update({
                        'status': 'failed',
                        'error': f'取消结果持久化失败，任务已停止：{exc}',
                        'updated_at': time.time(),
                    })
                current.pop('cancel_requested', None)
            future = PROJECT_IMAGE_GENERATION_FUTURES.get(str(task_id))
        if future is not None:
            future.cancel()
        if durable_after_failure is not None and durable_after_failure.get('status') == 'cancelled':
            canvas = (opened_after_failure or {}).get('canvas') or {}
            history_record = durable_after_failure
        else:
            status_code = 409 if isinstance(exc, (ProjectStoreError, InvalidMutation)) else 500
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    # #237：store 实际落历史的是合并记录（running 进度记录 + 取消终态 + partial outputs），
    # 响应/内存必须用合并后的版本——否则取消响应丢 partial outputs，「即时终态快照」不完整。
    for item in canvas.get('history') or []:
        if isinstance(item, dict) and str(item.get('task_id') or '') == task_id and str(item.get('status') or '') == 'cancelled':
            history_record = copy.deepcopy(item)
            break
    final_node = next((item for item in canvas.get('nodes') or [] if str(item.get('id') or '') == payload.result_node_id), None)
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(str(task_id))
        if isinstance(current, dict):
            current.update({
                'status': 'cancelled',
                'error': cancel_message,
                'upstream_task_id': upstream_task_id,
                'cancelled_by_user': True,
                'result': {
                    'history_recorded': True,
                    'history_record': history_record,
                    'project_id': project_id,
                    'project_revision': canvas['revision'],
                    'registered_revision': task.get('registered_revision') or 0,
                    'result_node_id': payload.result_node_id,
                    'final_node': final_node,
                },
                'updated_at': time.time(),
            })
            current.pop('cancel_requested', None)
            current.pop('image_poll', None)
        future = PROJECT_IMAGE_GENERATION_FUTURES.get(str(task_id))
    h3_slots = {index for index, slot in slots.items() if slot.get('soon_h3')}
    if h3_slots:
        if future is not None:
            future.cancel()
        await asyncio.shield(cancel_bound_h3_image_requests(
            project_id, route.get('provider_id') or task.get('provider_id'), receipt))
    await _retire_private_image_polls(project_id, receipt, set(slots) - h3_slots)
    update_project_image_task_progress(task_id, 'cancelled')
    if not h3_slots and future is not None:
        future.cancel()
    try:
        await cleanup_project_generation_orphans(project_id)
    except Exception:
        pass
    try:
        await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or completed_at))
    except Exception:
        pass
    return {
        'task_id': task_id,
        'status': 'cancelled',
        'project_revision': canvas['revision'],
        'result_node_id': payload.result_node_id,
        'result': current.get('result') if isinstance(current, dict) else None,
    }


@router.post('/api/project-library/{project_id}/image-generation-tasks/{task_id}/retry')
async def retry_project_image_task(project_id: str, task_id: str, request: Request, acknowledge_possible_charge: bool = False):
    ensure_same_origin_request(request)
    with CANVAS_TASK_LOCK:
        current = copy.deepcopy(CANVAS_TASKS.get(str(task_id)) or {})
    if current and (
        current.get('type') != 'project-online-image'
        or str(current.get('project_id') or '') != str(project_id)
    ):
        raise HTTPException(status_code=404, detail='项目生图任务不存在')
    if task_id.startswith('agent_img_'):
        try:
            opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        canvas = opened['canvas']
        hint = historical_image_retry_hint(canvas, task_id)
        if not current and not durable_project_image_task(canvas, task_id):
            raise HTTPException(status_code=404, detail='项目生图任务不存在')
        raise HTTPException(status_code=409, detail=hint or '请从 Agent 重新发起生成并确认')
    if not current:
        try:
            opened, current = await asyncio.to_thread(recover_project_image_task, project_id, str(task_id), for_retry=True)
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ModelRoutingError as exc:
            raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
        if current is None:
            raise HTTPException(status_code=404, detail='项目生图任务不存在')
    else:
        opened = None
    if current.get('submission_unknown') and not acknowledge_possible_charge:
        raise HTTPException(status_code=409, detail={'code': 'image_submission_unknown', 'message': _IMAGE_UNKNOWN})
    with CANVAS_TASK_LOCK:
        if (project_id, task_id) in _MANUAL_IMAGE_POLLS:
            raise HTTPException(status_code=409, detail='正在取回原任务，请等待查询结束。')
    if current.get('status') not in {'failed', 'partial_failed'} and not (
        current.get('status') == 'timeout' and current.get('submission_unknown')
    ):
        raise HTTPException(status_code=409, detail='只有失败的任务可以重试')
    request_payload = copy.deepcopy(current.get('request_payload') or {})
    try:
        require_canvas_image_provider(request_payload.get('provider_id'))
    except ModelRoutingError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
    if opened is None:
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
    canvas = opened.get('canvas') or {}
    if current.get('status') == 'partial_failed':
        durable = durable_project_image_task(canvas, task_id)
        record = (durable or {}).get('history_record') or {}
        slots = _browser_partial_retry_slots(record)
        node = next((node for node in canvas.get('nodes') or [] if node.get('id') == record.get('result_node_id')), {})
        owned_ids = {item.get('output_id') for item in record.get('outputs') or []}
        visible_ids = {item.get('output_id') for item in node.get('images') or []}
        if (not slots or len(set(slots)) != len(slots) or len(slots) != record.get('retry_missing_count')
                or not (owned_ids & visible_ids) - {None, ''}):
            raise HTTPException(status_code=409, detail='没有可补生成的图片，请先核实原任务。')
        request_payload = {**durable['request_payload'], 'n': len(slots)}
    request_payload['base_revision'] = int(canvas.get('revision') or 0)
    request_payload['idempotency_key'] = f'retry:{task_id}'
    retry_payload = ProjectImageGenerationRequest(**request_payload)
    if current.get('status') == 'partial_failed':
        response = await create_project_image_task_core(project_id, retry_payload, partial_retry=True)
    else:
        response = await create_project_image_task(project_id, retry_payload, request)
    content = json.loads(bytes(response.body).decode('utf-8'))
    retry_task_id = str(content.get('task_id') or '')
    with CANVAS_TASK_LOCK:
        retry_task = CANVAS_TASKS.get(retry_task_id)
        if isinstance(retry_task, dict):
            retry_task['retry_of_task_id'] = str(task_id)
    content['retry_of_task_id'] = str(task_id)
    return JSONResponse(status_code=202, content=content)


@router.post('/api/project-library/{project_id}/image-reference-resolution')
async def resolve_project_image_references(project_id: str, request: Request):
    """Evaluate the editor's live graph without saving it or importing media."""
    from app.services.canvas_image_refs import ReferenceGraph

    ensure_same_origin_request(request)
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get('graph'), dict) or not isinstance(body.get('node_id'), str):
        raise HTTPException(status_code=400, detail='Invalid reference resolution request')
    html = body.get('prompt_html')
    if html is not None and not isinstance(html, str):
        raise HTTPException(status_code=400, detail='Invalid prompt HTML')
    try:
        _, catalog = await asyncio.to_thread(_app_main.project_store_call, 'image_reference_snapshot', project_id, include_canvas=False)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    graph = ReferenceGraph(body['graph'], project_id, catalog)
    if body['node_id'] not in graph.nodes:
        raise HTTPException(status_code=404, detail='Reference target node not found')
    context = body.get('context')
    return graph.resolve(body['node_id'], html=html, ctx=context if isinstance(context, dict) else None,
                         override_source=body.get('loop_source_id') or body.get('self_source_id'),
                         cascade_fallback=body.get('cascade_fallback'))


class LoopImageIntent(BaseModel, extra='forbid'):
    run_settings: dict[str, Any] | None
    prompt_html: str = Field(max_length=4 * ONLINE_IMAGE_PROMPT_MAX_LENGTH)
    english: bool = Field(strict=True)


class BrowserProjectImageGenerationRequest(ProjectImageGenerationRequest):
    loop_intent: LoopImageIntent | None = None


def _loop_image_settings_need_cas(source, canvas, providers):
    from app.services.agent_image_settings import node_image_provider_id
    from firefly_generation import checked_image_model

    defaults, node_settings = canvas.get('settings'), source.get('runSettings')
    settings = {**(defaults if isinstance(defaults, dict) else {}),
                **(node_settings if isinstance(node_settings, dict) else {})}
    engine = settings.get('engine', 'api')
    if settings.get('apiKind') == 'video':
        return False
    if engine == 'volcengine':
        return True
    if engine not in ('', 'api') or settings.get('resolution') != 'auto':
        return False

    # An unbound model or malformed capability entry cannot establish this compatibility case.
    provider_id = node_image_provider_id(source).lower()
    if not provider_id:
        return False
    provider = next((p for p in providers if p.get('id') == provider_id), {})
    model = checked_image_model(provider, settings.get('model'))
    capabilities = provider.get('image_model_capabilities')
    cap = capabilities.get(model) if model and isinstance(capabilities, dict) else None
    if not isinstance(cap, dict):
        return False
    resolutions = cap.get('resolutions')
    return cap.get('arbitrary_resolution') is True or (isinstance(resolutions, list) and bool(resolutions))


def _saved_image_submission_requests(node, idempotency_key):
    submissions = node.get('generationSubmissions')
    if not idempotency_key or not isinstance(submissions, list):
        return []
    return [entry.get('requestPayload') for entry in submissions if isinstance(entry, dict)
            and entry.get('idempotencyKey') == idempotency_key]


def _matches_omitted_loop_image_intent(payload, canvas, _catalog) -> bool | None:
    # A proof persisted for this exact submission cannot be stripped to elect ordinary CAS.
    slot = next((node for node in canvas.get('nodes') or [] if node.get('id') == payload.result_node_id), {})
    if any(isinstance(saved, dict) and saved.get('loop_intent') is not None
           for saved in _saved_image_submission_requests(slot, payload.idempotency_key)):
        return False
    return None


def matches_saved_loop_image_intent(project_id, payload, providers, canvas, catalog) -> bool | None:
    """Return None only for persisted inputs outside the proof scope (#574), requiring strict CAS."""
    from app.constants import NODE_TYPE_LOOP
    from app.services.agent_image_settings import image_settings
    from app.services.canvas_image_refs import ReferenceGraph, outpaint_geometry, prompt_parts

    graph = ReferenceGraph(canvas, project_id, catalog)
    slot = graph.nodes.get(payload.result_node_id) or {}
    if slot.get('type') not in (NODE_TYPE_IMAGE, 'image'):
        return False
    if not any(key in slot for key in ('loopRootId', 'loopSourceId', 'loopRoundIndex', 'loopSlotIndex')):
        return None
    source_id, loop_id = slot.get('loopRootId'), slot.get('loopSourceId')
    if not (isinstance(source_id, str) and isinstance(loop_id, str)) or slot.get('sourceNodeId') != source_id:
        return False
    source, loop = graph.nodes.get(source_id) or {}, graph.nodes.get(loop_id) or {}
    if (slot.get('type') != NODE_TYPE_IMAGE or source.get('type') != NODE_TYPE_IMAGE or
            source_id == payload.result_node_id or loop.get('type') != NODE_TYPE_LOOP):
        return False

    try:
        # Reconstruct the selected upstream loop and round rather than trusting client-supplied graph/context.
        visited, stack, selected_loop = set(), [(source, False)], None
        while stack:
            node, expanded = stack.pop()
            if expanded:
                if node.get('type') == NODE_TYPE_LOOP:
                    selected_loop = node['id']
                continue
            if node['id'] in visited:
                continue
            visited.add(node['id'])
            stack.append((node, True))
            stack.extend((upstream, False) for upstream in reversed(graph._inputs(node, workflow=True)))
        if selected_loop != loop_id:
            return False
        start = max(1, int(float(loop.get('loopStart') or 1)))
        count = max(1, min(100, int(float(loop.get('count') or 1))))
        batch = max(1, min(100, int(float(loop.get('imageBatchSize') or 1)))) if loop.get('imageInput') else 1
        index, slot_index = slot.get('loopRoundIndex'), slot.get('loopSlotIndex')
        if (type(index) is not int or type(slot_index) is not int or not 0 <= slot_index < count
                or index != start + slot_index * batch):
            return False
        if outpaint_geometry(source) or outpaint_geometry(slot) or _loop_image_settings_need_cas(source, canvas, providers):
            return None
        ctx = {'index': index, 'total': start + (count - 1) * batch}
        resolved = graph.resolve(source_id, override_source=loop_id, ctx=ctx)
        pairs = list(graph.owned_image_ids(resolved))
        ids, roles = [asset for asset, _ in pairs], [role or None for _, role in pairs]
        if not all(ids):
            # Legacy locators can be imported by the browser but cannot prove equality to the imported IDs.
            return None

        # The persisted submission binds the exact intent to this slot/key. Revision is transport metadata.
        markers = _saved_image_submission_requests(slot, payload.idempotency_key)
        if (len(markers) != 1 or not isinstance(markers[0], dict)
                or markers[0].get('idempotency_key') != payload.idempotency_key):
            return False
        saved = BrowserProjectImageGenerationRequest.model_validate(markers[0])
        if project_image_idempotency_signature(saved) != project_image_idempotency_signature(payload):
            return False
        proof = payload.loop_intent
        if source.get('runSettings') != proof.run_settings or graph._saved_parts(source) != prompt_parts(proof.prompt_html):
            return False
        if proof.english:
            # Locale is part of prompt equality, not the saved reference classification.
            resolved = graph.resolve(source_id, override_source=loop_id, ctx={**ctx, 'english': True})
        if (resolved['prompt'].strip() != payload.prompt or ids != payload.reference_asset_ids
                or (roles if any(roles) else []) != payload.reference_roles):
            return False

        expected = image_settings(source, canvas, providers, _app_main.model_spec_for)
        expected.update(n=1, provider_id=expected.get('provider_id', '').lower())
        width, height = parse_size_pair(expected['size'])
        expected.update(width=width or None, height=height or None)
        return all(getattr(payload, field) == value for field, value in expected.items())
    except (HTTPException, ValidationError, ValueError, TypeError, OverflowError, RecursionError):
        return False


@router.post('/api/project-library/{project_id}/image-generation-tasks')
async def create_project_image_task(project_id: str, payload: BrowserProjectImageGenerationRequest, request: Request):
    ensure_same_origin_request(request)
    return await create_project_image_task_core(project_id, payload)


async def _replay_project_image_receipt(project_id, payload, receipt, idempotency_key):
    if receipt.get('status') == 'registering':
        receipt = await wait_for_project_image_registration(project_id, str(receipt.get('id') or ''))
    ensure_project_image_idempotency_match(receipt, payload)
    task_id, node_id = receipt['id'], receipt.get('result_node_id')
    # A matching request alone is not a receipt; the Store verifies the recorded task before retiring the marker.
    canvas = await asyncio.to_thread(
        _app_main.project_store_call, 'retire_image_generation_submission', project_id, node_id, idempotency_key, task_id,
    )
    return JSONResponse(status_code=202, content={
        'task_id': task_id,
        'idempotency_key': idempotency_key,
        'status': receipt.get('status') or 'queued',
        'route': receipt.get('route') or {},
        'project_revision': int(canvas.get('revision') or 0),
        'registered_node': next((item for item in canvas.get('nodes') or [] if item.get('id') == node_id), None),
    })


async def create_project_image_task_core(project_id: str, payload: ProjectImageGenerationRequest, *, prepared=None, hooks=None, partial_retry=False, schedule=None):
    """Admit browser and Agent requests before any provider work. Internal hooks may journal the writes.

    ``schedule`` lets an Agent plan worker run the image task in its own loop (#731): its thread already
    occupies the shared generation executor, so queueing the paid work behind it could starve.
    """
    try:
        require_canvas_image_provider(payload.provider_id)
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
    except ModelRoutingError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    idempotency_key = str(payload.idempotency_key or '').strip()
    retry_options = {}
    if not hooks and idempotency_key.startswith('retry:'):
        parent = durable_project_image_task(opened['canvas'], idempotency_key.removeprefix('retry:'))
        if partial_retry:
            record = (parent or {}).get('history_record') or {}
            slots = _browser_partial_retry_slots(record)
            if (len(slots) != payload.n or len(set(slots)) != payload.n
                    or record.get('result_node_id') != payload.result_node_id):
                raise HTTPException(status_code=409, detail='补生成的原任务已变更。')
            retry_options['retry_slots'] = tuple(slots)
        elif (parent or {}).get('status') == 'partial_failed':
            raise HTTPException(status_code=409, detail='请通过原任务补生成缺失图片。')
        if parent and not partial_retry:
            history = parent.get('history_record') or {}
            count = (parent.get('request_payload') or {}).get('n')
            if type(count) is int and count > 1 and history.get('outputs'):
                # Acknowledging the charge risk of one slot does not authorize re-sending its completed siblings.
                raise HTTPException(status_code=409, detail='原任务已有图片，不能整批重发。请先核实未完成的图片。')
    if idempotency_key:
        with CANVAS_TASK_LOCK:
            existing = next(
                (
                    copy.deepcopy(task) for task in CANVAS_TASKS.values()
                    if task.get('type') == 'project-online-image'
                    and str(task.get('project_id') or '') == str(project_id)
                    and str(task.get('idempotency_key') or '') == idempotency_key
                ),
                None,
            )
        canvas = opened.get('canvas') or {}
        if existing is None:
            existing = durable_project_image_task_by_idempotency(canvas, idempotency_key)
        if existing is not None:
            return await _replay_project_image_receipt(project_id, payload, existing, idempotency_key)
    if not hooks and idempotency_key.startswith('agent_img_'):
        raise HTTPException(status_code=409, detail='Agent 生图请求不能通过浏览器重新提交')
    loop_intent = getattr(payload, 'loop_intent', None)
    try:
        action = payload.image_parameters
        matting = action and action.matting
        upscale = action and action.upscale
        svg = action and action.svg_layering
        tool = ('canvas.edit_matting' if matting else 'canvas.edit_upscale' if upscale
                else 'canvas.edit_svg' if svg else None)
        if action and (prepared or (hooks and hooks.context.tool != tool)):
            raise HTTPException(status_code=400, detail='此图片操作不支持该提交方式')
        request_snapshot = prepared[0] if prepared else project_image_request(payload)
        planned = {image.asset_id for image in hooks.legacy_images} if hooks else set()
        for asset_id in payload.reference_asset_ids:
            if asset_id not in planned:
                record = await asyncio.to_thread(_app_main.project_store_call, 'media_record', project_id, asset_id)
                require_project_image_reference(record, asset_id)
                if upscale:
                    steps = await asyncio.to_thread(image_actions.upscale_steps, record['path'], upscale.target)
                    # 一次项目任务对应一笔计费；两步必须由确认过的前台或 Agent 分别提交。
                    if len(steps) != 1:
                        raise HTTPException(status_code=400, detail='原图不能直接放大到 8K，请先放大到 2K。')
                elif action:
                    request_snapshot = await asyncio.to_thread(layer_split_results.split_snapshot, request_snapshot, record,
                                                               runware=bool(matting and len(matting.objects) == 1))
        providers = [] if prepared else _app_main.load_api_providers()
        if action and hooks:
            providers = [hooks.approved_provider]
        route = prepared[1] if prepared else route_canvas_image(
            request_snapshot, payload, providers, _app_main.route_image_generation,
        )
        project_image_executed_prompt(payload)
    except ModelRoutingError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _require_background_route(payload, route, hooks)
    if action:
        provider = hooks.approved_provider if hooks else get_api_provider(route.provider_id)
        if matting or upscale or svg:
            try:
                if svg:
                    model = image_actions.svg_model(provider)
                elif upscale:
                    model = image_actions.upscale_model(provider, upscale.target)
                else:
                    model = image_actions.matting_model(provider, len(matting.objects))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if model != route.model:
                raise HTTPException(status_code=400, detail='图片操作与选定通道不匹配，请重新确认。')
        elif not is_soon_native_layer_split_route(provider, route.model):
            raise HTTPException(status_code=400, detail='图层拆分只支持 soon 原生 Nano Banana 3。')
        # Agent 的空结果节点在 register 的受保护事务中创建。
        if not hooks:
            node = next((item for item in opened['canvas']['nodes'] if item['id'] == payload.result_node_id), {})
            if node.get('type') != 'smart-image' or node.get('images') or node.get('pendingTasks'):
                raise HTTPException(status_code=409, detail='图片操作需要独立的空结果节点。')
    task_id = hooks.task_id if hooks else f'project_img_{uuid.uuid4().hex}'
    raced_existing = reserve_project_image_task(project_id, task_id, payload, route)
    if raced_existing is not None:
        return await _replay_project_image_receipt(project_id, payload, raced_existing, idempotency_key)
    stable_idempotency_key = idempotency_key or task_id
    durable_request_payload = payload.model_dump()
    if loop_intent is None:
        durable_request_payload.pop('loop_intent', None)
    durable_request_payload['idempotency_key'] = stable_idempotency_key
    with CANVAS_TASK_LOCK:
        CANVAS_TASKS[task_id]['idempotency_key'] = stable_idempotency_key
        CANVAS_TASKS[task_id]['request_payload'] = copy.deepcopy(durable_request_payload)
    payload = payload.model_copy(update={'idempotency_key': stable_idempotency_key})

    async def compensate_registration_failure(
        detail: str,
        *,
        termination_reason: str = 'registration_failed',
        termination_error: str = '任务注册未完成，未调用在线模型',
    ) -> None:
        durable = None
        opened_after_failure = None
        try:
            opened_after_failure, durable = await asyncio.to_thread(
                recover_project_image_task,
                project_id,
                task_id,
                termination_reason=termination_reason,
                termination_error=f'{termination_error}：{detail}',
            )
        except Exception:
            try:
                opened_after_failure = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
                durable = durable_project_image_task(opened_after_failure.get('canvas') or {}, task_id)
            except Exception:
                durable = None
        with CANVAS_TASK_LOCK:
            if durable is None:
                CANVAS_TASKS.pop(task_id, None)
            else:
                current = CANVAS_TASKS.get(task_id)
                if isinstance(current, dict):
                    current.update({
                        'status': durable.get('status') if durable.get('status') != 'pending' else 'failed',
                        'error': durable.get('error') or str(detail),
                        'result': durable_project_image_result(project_id, (opened_after_failure or {}).get('canvas') or {}, durable),
                        'updated_at': time.time(),
                    })

    try:
        task_record = {'taskId': task_id, 'kind': 'image', 'count': payload.n, 'providerId': route.provider_id, 'model': route.model, 'prompt': payload.prompt, 'size': payload.size, 'referenceAssetIds': list(payload.reference_asset_ids), 'idempotencyKey': stable_idempotency_key, 'requestPayload': copy.deepcopy(durable_request_payload), 'route': route.to_dict(), 'createdAt': time.time()}
        if hooks:
            task_record.update(hooks.metadata)
            registered_canvas = await hooks.register(task_record)
        else:
            intent_check = None
            if loop_intent is not None:
                intent_check = functools.partial(matches_saved_loop_image_intent, project_id, payload, providers)
            elif isinstance(payload, BrowserProjectImageGenerationRequest) and idempotency_key:
                intent_check = functools.partial(_matches_omitted_loop_image_intent, payload)
            registered_canvas = await asyncio.to_thread(
                _app_main.project_store_call, 'begin_image_generation', project_id, payload.result_node_id, task_record,
                base_revision=payload.base_revision, matches_loop_intent=intent_check,
            )
            await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
        logger.info(f'[gen-task {task_id}] register payload.size={payload.size!r} record_size={task_record.get("size")!r} rp_size={task_record.get("requestPayload", {}).get("size")!r}')
    except (Exception, asyncio.CancelledError) as exc:
        if hooks:
            if not (isinstance(exc, asyncio.CancelledError) and hooks.registered is not None):
                await hooks.registration_failed(exc)
                raise
            registered_canvas = hooks.registered
            hooks.start_error = exc
        else:
            if isinstance(exc, asyncio.CancelledError):
                raise
            await compensate_registration_failure(str(exc))
            await cleanup_project_generation_orphans(project_id)
            if isinstance(exc, RevisionConflict):
                raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
            if isinstance(exc, (ProjectStoreError, ValueError)):
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise
    if hooks:
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].update(hooks.metadata, agent_settled=False)
        await hooks.start_event()
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(task_id)
        if isinstance(current, dict):
            current['status'] = 'queued'
            current['updated_at'] = time.time()
    future = None
    try:
        current_loop = asyncio.get_running_loop()
        if hooks:
            future = hooks.schedule(functools.partial(run_project_image_task, task_id, project_id, payload, request_snapshot, route, registered_canvas['revision'], hooks=hooks))
        elif schedule is not None:
            future = schedule(functools.partial(_run_executor_image_task, task_id, project_id, payload, request_snapshot,
                                                route, registered_canvas['revision'], **retry_options))
        elif _app_main.GLOBAL_LOOP is current_loop:
            future = current_loop.create_task(run_project_image_task(
                task_id, project_id, payload, request_snapshot, route, registered_canvas['revision'], **retry_options))
        else:
            executor = ensure_project_image_generation_executor()
            future = executor.submit(lambda: asyncio.run(_run_executor_image_task(
                task_id, project_id, payload, request_snapshot, route, registered_canvas['revision'], **retry_options)))
        with CANVAS_TASK_LOCK:
            PROJECT_IMAGE_GENERATION_FUTURES[task_id] = future

        def forget_project_image_future(done_future: Future):
            with CANVAS_TASK_LOCK:
                if PROJECT_IMAGE_GENERATION_FUTURES.get(task_id) is done_future:
                    PROJECT_IMAGE_GENERATION_FUTURES.pop(task_id, None)
        future.add_done_callback(forget_project_image_future)
    except Exception as exc:
        if future is not None:
            future.cancel()
        with CANVAS_TASK_LOCK:
            PROJECT_IMAGE_GENERATION_FUTURES.pop(task_id, None)
        if hooks:
            await hooks.registration_failed(exc)
            raise
        await compensate_registration_failure(
            str(exc),
            termination_reason='scheduling_failed',
            termination_error='任务已注册但无法调度，未调用在线模型',
        )
        try:
            await cleanup_project_generation_orphans(project_id)
        except Exception:
            pass
        raise HTTPException(
            status_code=503,
            detail={
                'code': 'image_generation_scheduling_failed',
                'message': '任务已经明确终止，未调用在线模型；请稍后显式重试',
                'task_id': task_id,
            },
        ) from exc
    if hooks:
        if hooks.start_error is not None:
            raise hooks.start_error
    else:
        try:
            await manager.broadcast_canvas_updated(project_id, int(registered_canvas.get('updated_at') or _app_main.now_ms()))
        except Exception:
            pass
    return JSONResponse(status_code=202, content={'task_id': task_id, 'idempotency_key': stable_idempotency_key, 'status': 'queued', 'route': route.to_dict(), 'project_revision': registered_canvas['revision'], 'registered_node': next((item for item in registered_canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None)})

class ProjectVideoAdmissionRequest(ProjectVideoGenerationRequest):
    # Consent authorizes one POST and must not enter replayable task snapshots.
    acknowledge_possible_charge: bool = Field(default=False, strict=True, exclude=True)


class AgentVideoAdmission(ProjectVideoAdmissionRequest):
    agent_video_owner: Dict[str, str]


def agent_project_video_wire(request_snapshot, provider_id, model, references):
    # The strict adapter accepts exactly one explicit frame, never generic positional refs.
    if references and (len(references) != 1 or references[0].get('role') != 'first_frame'
                       or references[0].get('kind') != 'image'):
        raise HTTPException(status_code=400, detail='只接受一张项目首帧。')
    wire = project_canvas_video_payload(request_snapshot, provider_id, model, references)
    if references:
        # The legacy builder drops roles; keep this role only in the approved Agent wire.
        wire.images[0] = wire.images[0].model_copy(update={'role': 'first_frame'})
    return wire


def _video_admission_digest(request_payload: Mapping[str, Any]) -> str:
    signature = {name: value for name, value in request_payload.items()
                 if name not in {'base_revision', 'idempotency_key', 'acknowledge_possible_charge'}}
    return hashlib.sha256(json.dumps(signature, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _video_history_admission(request_payload: Mapping[str, Any]) -> dict:
    key = str(request_payload.get('idempotency_key') or '').strip()
    result = {'idempotency_key': key, 'request_digest': _video_admission_digest(request_payload)} if key else {}
    if owner := request_payload.get('agent_video_owner'):
        result['agent_video_owner'] = copy.deepcopy(owner)
    return result


def _video_admission_response(canvas, node, task_id, key, status, route):
    return JSONResponse(status_code=202, content={
        'task_id': task_id, 'idempotency_key': key, 'status': status, 'kind': 'video',
        'route': route, 'project_revision': canvas['revision'], 'registered_node': node,
    })


_VIDEO_UNSUBMITTED = 'video_registration_unsent'


def _retire_video_reservation(store: ProjectStore, project_id: str, node_id: str, pending: Mapping[str, Any]):
    now = _app_main.now_ms()
    request_payload = pending.get('requestPayload') or {}
    # Once dispatching was durable, even a missing receipt cannot make this a free retry.
    if pending['video_submission_state'] == 'dispatching':
        outcome = {**_video_history_admission(request_payload), **_video_poll_fields(),
                   'error': '视频任务已开始提交，但缺少服务商任务编号。可能已扣费，不会自动重新提交。'}
    else:
        outcome = {'code': _VIDEO_UNSUBMITTED, 'error': '视频任务未发送到服务商，请显式重试'}
        if request_payload.get('agent_video_owner'):
            outcome.update(_video_history_admission(request_payload))
    return store.fail_media_generation(project_id, node_id, pending['taskId'], {
        'id': f"generation-{pending['taskId']}", 'task_id': pending['taskId'], 'type': 'online-video',
        'status': 'failed', 'result_node_id': node_id,
        'prompt': request_payload.get('prompt') or '', 'model': pending.get('model') or '',
        'provider_id': pending.get('providerId') or '', 'outputs': [],
        'created_at': now, 'createdAt': now, 'completed_at': now, 'runMs': 0, **outcome,
    }, require_pending=True)


def _open_video_admission_canvas(store: ProjectStore, project_id: str, base_revision: int):
    canvas = store.open_project(project_id)['canvas']
    with CANVAS_TASK_LOCK:
        owned_ids = set(CANVAS_TASKS) | set(PROJECT_VIDEO_GENERATION_FUTURES)
    receipt_fields = ('provider_task', 'bound_video_poll', 'video_poll')
    prior_cleanups = {}
    for record in canvas.get('history') or []:
        if not isinstance(record, dict) or not (task_id := str(record.get('task_id') or record.get('taskId') or '')):
            continue
        # History can precede pending removal; retry only our own cleanup with the same outcome.
        if (record.get('id') == f'generation-{task_id}' and record.get('status') == 'failed'
                and not any(record.get(key) for key in receipt_fields)):
            prior_cleanups[task_id] = record.get('code')
        else:
            owned_ids.add(task_id)
    # A receipt is reserved for polling. A markerless legacy task does not prove whether it was posted.
    candidates = [
        (node['id'], pending)
        for node in canvas.get('nodes') or [] if isinstance(node, dict) and node.get('id')
        for pending in node.get('pendingTasks') or [] if isinstance(pending, dict)
        if pending.get('kind') == 'video'
        and isinstance(task_id := pending.get('taskId'), str) and task_id.startswith('project_vid_')
        and task_id not in owned_ids and (state := pending.get('video_submission_state')) in ('registered', 'dispatching')
        and not pending.get('submission_unknown') and not any(pending.get(key) for key in receipt_fields)
        and (task_id not in prior_cleanups or prior_cleanups[task_id] == (
            _VIDEO_UNSUBMITTED if state == 'registered' else 'video_submission_unknown'
        ))
    ]
    if not candidates:
        return canvas, base_revision
    current_revision = canvas['revision']
    try:
        for node_id, pending in candidates:
            canvas = _retire_video_reservation(store, project_id, node_id, pending)
        store.flush(project_id)
    except Exception as exc:
        logger.warning('Could not persist interrupted video reservation cleanup for %s', project_id, exc_info=True)
        raise HTTPException(status_code=503, detail={
            'code': 'video_generation_reservation_cleanup_failed',
            'message': '无法保存视频任务清理结果；本次请求未调用在线模型，请稍后显式重试',
        }) from exc
    # Preserve conflicts with client edits; only advance a revision that was current before this maintenance.
    return canvas, canvas['revision'] if base_revision == current_revision else base_revision


def _check_video_admission(project_id: str, canvas: Mapping[str, Any], payload: ProjectVideoAdmissionRequest):
    key = payload.idempotency_key
    nodes = canvas.get('nodes') or []
    node = next((item for item in nodes if item.get('id') == payload.result_node_id), None)
    active_node = bool(node and any(
        task.get('kind') == 'video' for task in node.get('pendingTasks') or [] if isinstance(task, dict)
    ))
    with CANVAS_TASK_LOCK:
        live = [item.copy() for item in CANVAS_TASKS.values()
                if item.get('type') == 'project-online-video' and item.get('project_id') == project_id]
    if key:
        digest = _video_admission_digest(payload.model_dump())

        def replay(existing_digest, task_id, status, route):
            if existing_digest != digest:
                raise HTTPException(status_code=409, detail={
                    'code': 'video_generation_idempotency_conflict', 'message': '同一幂等键已用于不同的视频生成请求',
                })
            return _video_admission_response(canvas, node, task_id, key, status, route)

        for record in reversed(canvas.get('history') or []):
            if isinstance(record, dict) and record.get('type') == 'online-video' and record.get('task_id') and record.get('idempotency_key') == key:
                return replay(record.get('request_digest'), record['task_id'], record['status'], _VideoRouteView({
                    'provider_id': record.get('actual_provider_id') or record.get('provider_id'), 'provider_name': record.get('actual_provider_name'),
                    'model': record.get('actual_model') or record.get('model'), 'reason': record.get('route_reason'),
                }).to_dict())
        for item in live:
            existing = item.get('request_payload') or {}
            if existing.get('idempotency_key') == key:
                return replay(_video_admission_digest(existing), item['id'], item['status'], item.get('route') or {})
        for item in nodes:
            for task in item.get('pendingTasks') or []:
                if not isinstance(task, dict) or task.get('kind') != 'video' or not task.get('taskId'):
                    continue
                existing = task.get('requestPayload') or {}
                if existing.get('idempotency_key') == key:
                    return replay(_video_admission_digest(existing), task['taskId'], 'queued', _VideoRouteView({
                        'provider_id': task.get('providerId'), 'model': task.get('model'),
                    }).to_dict())
    if active_node or any(item.get('result_node_id') == payload.result_node_id
                          and item.get('status') in {'queued', 'running'} for item in live):
        raise HTTPException(status_code=409, detail={
            'code': 'video_generation_node_active', 'message': '此节点正在生成视频，请等待当前任务完成',
        })
    latest = next((record for record in reversed(canvas.get('history') or [])
                   if isinstance(record, dict) and record.get('type') == 'online-video'
                   and record.get('result_node_id') == payload.result_node_id
                   and record.get('code') != _VIDEO_UNSUBMITTED), None)
    if latest and latest.get('submission_unknown') and not payload.acknowledge_possible_charge:
        raise HTTPException(status_code=409, detail={
            'code': 'video_submission_unknown', 'message': '上一个视频任务可能已扣费；请先查询原任务，或确认后显式重试',
            'task_id': latest.get('task_id'), 'submission_unknown': True,
            'can_recover': bool(latest.get('bound_video_poll')),
        })
    return None


def _check_current_video_admission(project_id: str, payload: ProjectVideoAdmissionRequest):
    with project_lifecycle_lock(project_id), PROJECT_LIBRARY_SWITCH_LOCK:
        store = _app_main.FIREFLY_PROJECT_STORE
        canvas, base_revision = _open_video_admission_canvas(store, project_id, payload.base_revision)
        return store, _check_video_admission(project_id, canvas, payload), base_revision


def _register_project_video(project_id: str, task_id: str, payload: ProjectVideoAdmissionRequest, route, store: ProjectStore, base_revision: int):
    # Serialize the final replay check and durable registration without holding locks during provider preflight.
    with project_lifecycle_lock(project_id), PROJECT_LIBRARY_SWITCH_LOCK:
        if store is not _app_main.FIREFLY_PROJECT_STORE:
            raise HTTPException(status_code=409, detail='项目库已更换，请重新打开项目后再提交')
        canvas, base_revision = _open_video_admission_canvas(store, project_id, base_revision)
        replay = _check_video_admission(project_id, canvas, payload)
        if replay is not None:
            return replay
        _reserve_project_video_under_lifecycle_lock(project_id, task_id, payload, route)
        pending = {
            'taskId': task_id, 'kind': 'video', 'count': payload.n, 'providerId': route.provider_id, 'model': route.model,
            'referenceAssetIds': list(dict.fromkeys([*payload.image_reference_asset_ids, *payload.video_reference_asset_ids, *payload.audio_reference_asset_ids])),
            'requestPayload': payload.model_dump(), 'video_submission_state': 'registered',
        }
        try:
            registered = store.begin_media_generation(project_id, payload.result_node_id, pending, base_revision=base_revision, media_kind='video')
        except Exception:
            with CANVAS_TASK_LOCK:
                CANVAS_TASKS.pop(task_id, None)
            raise
        try:
            store.flush(project_id)
        except Exception as exc:
            with CANVAS_TASK_LOCK:
                CANVAS_TASKS.pop(task_id, None)
            try:
                _retire_video_reservation(store, project_id, payload.result_node_id, pending)
                store.flush(project_id)
            except Exception:
                # Admission can reap the registered reservation once persistence becomes available again.
                logger.warning('Could not persist video registration rollback for %s', task_id, exc_info=True)
            raise HTTPException(status_code=503, detail={
                'code': 'video_generation_registration_failed',
                'message': '无法保存视频任务；未调用在线模型，请稍后显式重试',
            }) from exc
        return registered


@router.post('/api/project-library/{project_id}/video-generation-tasks')
async def create_project_video_task(project_id: str, payload: ProjectVideoAdmissionRequest, request: Request):
    ensure_same_origin_request(request)
    payload = payload.model_copy(update={'idempotency_key': payload.idempotency_key.strip()})
    try:
        store, replay, base_revision = await asyncio.to_thread(_check_current_video_admission, project_id, payload)
        if replay is not None:
            return replay
        request_snapshot = project_video_request(payload)
        references = await asyncio.to_thread(project_video_all_references, project_id, payload)
        providers = await _app_main.preflight_project_video_providers(request_snapshot, references, _app_main.load_api_providers(), provider_id=payload.provider_id if payload.routing_mode == 'manual' else '', model=payload.model if payload.routing_mode == 'manual' else '')
        route = _app_main.route_video_generation(request_snapshot, providers, provider_id=payload.provider_id if payload.routing_mode == 'manual' else '', model=payload.model if payload.routing_mode == 'manual' else '', adapter_incompatible_parameters=functools.partial(project_video_adapter_incompatible_parameters, references=references))
        provider_snapshot = copy.deepcopy(next((provider for provider in providers if str(provider.get('id') or '').strip().lower() == route.provider_id)))
        if is_runninghub_provider(provider_snapshot):
            runninghub_api_key(provider_snapshot, use_wallet=True)
    except ModelRoutingError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    task_id = f'project_vid_{uuid.uuid4().hex}'
    try:
        registered_canvas = await asyncio.to_thread(_register_project_video, project_id, task_id, payload, route, store, base_revision)
    except RevisionConflict as exc:
        await cleanup_project_generation_orphans(project_id)
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except (ProjectStoreError, ValueError) as exc:
        await cleanup_project_generation_orphans(project_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(registered_canvas, JSONResponse):
        return registered_canvas
    current_loop = asyncio.get_running_loop()
    if _app_main.GLOBAL_LOOP is current_loop:
        future = current_loop.create_task(run_project_video_task(task_id, project_id, payload, request_snapshot, route, registered_canvas['revision'], copy.deepcopy(references), provider_snapshot))
    else:
        executor = ensure_project_image_generation_executor()
        future = executor.submit(asyncio.run, run_project_video_task(task_id, project_id, payload, request_snapshot, route, registered_canvas['revision'], copy.deepcopy(references), provider_snapshot))
    with CANVAS_TASK_LOCK:
        PROJECT_VIDEO_GENERATION_FUTURES[task_id] = future

    def forget_project_video_future(done_future: Future):
        with CANVAS_TASK_LOCK:
            if PROJECT_VIDEO_GENERATION_FUTURES.get(task_id) is done_future:
                PROJECT_VIDEO_GENERATION_FUTURES.pop(task_id, None)
    future.add_done_callback(forget_project_video_future)
    node = next((item for item in registered_canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None)
    return _video_admission_response(registered_canvas, node, task_id, payload.idempotency_key, 'queued', route.to_dict())

async def start_agent_project_video(project_id, task_id, payload, request_snapshot, route, references,
                                    provider, store, plan, claim):
    registered = await _video_store_io(
        _register_project_video, project_id, task_id, payload.model_copy(update={'acknowledge_possible_charge': True}),
        route, store, payload.base_revision,
    )
    if isinstance(registered, JSONResponse):
        return
    with CANVAS_TASK_LOCK:
        worker = asyncio.create_task(run_project_video_task(
            task_id, project_id, payload, request_snapshot, route, registered['revision'], references,
            provider, agent_plan=plan, agent_claim=claim,
        ))
        PROJECT_VIDEO_GENERATION_FUTURES[task_id] = worker
        worker.add_done_callback(functools.partial(_forget_agent_video_worker, task_id))


def _forget_agent_video_worker(task_id, worker):
    with CANVAS_TASK_LOCK:
        if PROJECT_VIDEO_GENERATION_FUTURES.get(task_id) is worker:
            PROJECT_VIDEO_GENERATION_FUTURES.pop(task_id, None)


class _VideoRouteView:
    """重建 route 信息的最小视图（取消路由/重启重轮询共用；durable 记录里只存了 provider 三元组）。"""

    def __init__(self, data: Mapping[str, Any]):
        self.provider_id = str(data.get('provider_id') or '')
        self.provider_name = str(data.get('provider_name') or '')
        self.model = str(data.get('model') or '')
        self.reason = str(data.get('reason') or '')

    def to_dict(self) -> Dict[str, Any]:
        return {'provider_id': self.provider_id, 'provider_name': self.provider_name, 'model': self.model, 'reason': self.reason}


def _video_poll_fields(receipt=None):
    return {'submission_unknown': True, 'bound_video_poll': bool(receipt),
            'can_recover': bool(receipt), 'code': 'video_submission_unknown', 'status_code': 502}


def _video_task_binding(provider_task):
    receipt = {key: provider_task[key] for key in ('task_id', 'provider_id', 'provider_name', 'model', 'binding', 'legacy_submit_digest')
               if key in provider_task}
    if 'binding' not in receipt and 'legacy_submit_digest' not in receipt and provider_task.get('task_url'):
        receipt['legacy_submit_digest'] = hashlib.sha256(str(provider_task['task_url']).encode()).hexdigest()
    return receipt


def _retained_video_poll(durable, provider_task):
    if is_video_batch(provider_task):
        receipt = {**provider_task, 'slots': [
            {**{key: slot[key] for key in ('output', 'published', 'failed', 'failure', 'failure_status', 'submission_unknown',
                                          'submit_failure') if key in slot},
             **_video_task_binding(slot)} for slot in provider_task['slots']
        ]}
    elif provider_task.get('task_id'):
        receipt = _video_task_binding(provider_task)
    else:
        return None
    return {'provider_task': receipt, 'request_payload': durable.get('request_payload') or {},
            'created_at': durable.get('created_at')}


def _public_video_history(record):
    return {key: value for key, value in record.items() if key not in {'video_poll', 'agent_video_owner'}}


def _project_agent_video_canvas(canvas):
    from app.services.agent_node_state import project_agent_video_node

    for record in canvas.get('history') or []:
        if isinstance(record, dict) and 'agent_video_owner' in record:
            record.pop('agent_video_owner')
            record.pop('video_poll', None)
    if isinstance(canvas.get('nodes'), list):
        canvas['nodes'] = [project_agent_video_node(node) if isinstance(node, dict) else node
                           for node in canvas['nodes']]


def durable_project_video_task(canvas: Mapping[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
    """在 canvas 中查找视频任务：先终态历史（durable commit 标记），再 pending 节点。

    与图片同一约定：crash 在两次快照写之间时，不能把已付费成功合成成重启失败。
    """
    clean_task_id = str(task_id or '').strip()
    for record in reversed(canvas.get('history') or []):
        if not isinstance(record, dict) or str(record.get('task_id') or record.get('taskId') or '') != clean_task_id:
            continue
        if str(record.get('type') or '') not in {'online-video', 'video'}:
            continue
        return {
            'id': clean_task_id,
            'task_id': clean_task_id,
            'type': 'project-online-video',
            'project_id': canvas.get('project_id') or canvas.get('project') or '',
            'result_node_id': record.get('result_node_id') or '',
            'status': record.get('status') or 'failed',
            'provider_id': record.get('actual_provider_id') or '',
            'model': record.get('actual_model') or record.get('model') or '',
            'error': record.get('error') or '',
            'history_record': copy.deepcopy(record),
            **{key: record[key] for key in ('submission_unknown', 'bound_video_poll', 'can_recover', 'code', 'status_code', 'failure') if key in record},
        }
    for node in canvas.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        for pending in node.get('pendingTasks') or []:
            if not isinstance(pending, dict) or str(pending.get('taskId') or '') != clean_task_id:
                continue
            if str(pending.get('kind') or 'video') != 'video':
                continue
            return {
                'id': clean_task_id,
                'task_id': clean_task_id,
                'type': 'project-online-video',
                'project_id': canvas.get('project_id') or canvas.get('project') or '',
                'result_node_id': node.get('id') or '',
                'status': 'pending',
                'provider_id': pending.get('providerId') or '',
                'model': pending.get('model') or '',
                'request_payload': copy.deepcopy(pending.get('requestPayload') or {}),
                'provider_task': copy.deepcopy(pending.get('provider_task') or {}),
                'video_submission_state': pending.get('video_submission_state'),
                'created_at': float(pending.get('createdAt') or pending.get('created_at') or time.time()),
            }
    return None


_MANUAL_VIDEO_POLLS: dict[str, asyncio.Task] = {}
_VIDEO_RESUME_WORKERS: dict[str, asyncio.Task] = {}
_VIDEO_LIVE_WORKERS: dict[str, set[asyncio.Task]] = {}
_VIDEO_STORE_WRITES: set[asyncio.Task] = set()
_VIDEO_SHUTDOWN_ACTIVE = False
_VIDEO_SHUTDOWN_EPOCH = 0
_GENERATION_SHUTDOWN_TIMEOUT = 5.0


def _begin_video_generation_shutdown() -> None:
    global _VIDEO_SHUTDOWN_ACTIVE, _VIDEO_SHUTDOWN_EPOCH
    with CANVAS_TASK_LOCK:
        _VIDEO_SHUTDOWN_ACTIVE = True
        _VIDEO_SHUTDOWN_EPOCH += 1


def _end_video_generation_shutdown() -> None:
    global _VIDEO_SHUTDOWN_ACTIVE
    with CANVAS_TASK_LOCK:
        _VIDEO_SHUTDOWN_ACTIVE = False


def _discard_video_child(owners: set, worker: asyncio.Task) -> None:
    with CANVAS_TASK_LOCK:
        owners.discard(worker)


def _track_live_video_worker(task_id: str) -> bool:
    """Register the actual loop worker, including asyncio.run inside the fallback executor."""
    worker = asyncio.current_task()

    def finish(done):
        with CANVAS_TASK_LOCK:
            workers = _VIDEO_LIVE_WORKERS[task_id]
            workers.discard(done)
            if not workers:
                _VIDEO_LIVE_WORKERS.pop(task_id)

    with CANVAS_TASK_LOCK:
        if _VIDEO_SHUTDOWN_ACTIVE:
            return False
        _VIDEO_LIVE_WORKERS.setdefault(task_id, set()).add(worker)
        worker.add_done_callback(finish)
        return True


async def _video_store_io(call, *args, **kwargs):
    # Cancellation cannot interrupt an already-running Store operation or race its input cleanup.
    worker = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
    with CANVAS_TASK_LOCK:
        _VIDEO_STORE_WRITES.add(worker)
        worker.add_done_callback(functools.partial(_discard_video_child, _VIDEO_STORE_WRITES))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await asyncio.gather(asyncio.shield(worker), return_exceptions=True)
        raise


def _cancel_generation_worker(worker) -> None:
    if isinstance(worker, asyncio.Task):
        def cancel():
            if not worker.done() and not worker.cancelling():
                worker.cancel()
        loop = worker.get_loop()
        if loop is asyncio.get_running_loop():
            cancel()
        elif not worker.done():
            try:
                loop.call_soon_threadsafe(cancel)
            except RuntimeError:
                if not loop.is_closed():
                    raise
    elif not worker.done():
        worker.cancel()


async def _wait_generation_workers(workers) -> bool:
    deadline = time.monotonic() + _GENERATION_SHUTDOWN_TIMEOUT
    while any(not worker.done() for worker in workers):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        # A fallback executor Future and its asyncio.Task live on different threads/loops.
        await asyncio.sleep(min(0.01, remaining))
    return True


def _finish_video_resume_worker(task_id: str, entry: dict, worker: asyncio.Task) -> None:
    with CANVAS_TASK_LOCK:
        if _VIDEO_RESUME_WORKERS.get(task_id) is worker:
            _VIDEO_RESUME_WORKERS.pop(task_id)
        if _MANUAL_VIDEO_POLLS.get(task_id) is worker:
            _MANUAL_VIDEO_POLLS.pop(task_id)
            if worker.cancelled() and CANVAS_TASKS.get(task_id) is entry:
                entry.update(status='failed', resuming=False, updated_at=time.time())


async def _checkpoint_video_batch(project_id, task_id, batch, *, history_id=''):
    snapshot = copy.deepcopy(batch)
    if history_id:
        await settle_with_readable_history(
            _video_store_io, _app_main.project_store_call, 'checkpoint_recovered_video_batch',
            project_id, task_id, history_id, snapshot,
        )
    else:
        with CANVAS_TASK_LOCK:
            entry = CANVAS_TASKS.get(task_id)
            if entry is None or entry.get('cancelled_by_user'):
                raise InvalidMutation('视频任务已结束，无法保存收据')
            # Cancel may win the disk CAS while an accepted result is between memory and flush.
            entry['provider_task'] = snapshot
        if await _video_store_io(
            _app_main.project_store_call, 'attach_media_generation_provider_task', project_id, task_id, snapshot,
        ) is None:
            raise InvalidMutation('视频任务已结束，无法保存收据')
    await _video_store_io(_app_main.project_store_call, 'flush', project_id)


async def _archive_video_batch_slot(project_id, task_id, index, candidate):
    item = await archive_project_generated_video(project_id, candidate, index, store_io=_video_store_io)
    # Identity belongs to the paid occurrence, not the content-addressed asset.
    occurrence = hashlib.sha256(f'{task_id}:{index}'.encode()).hexdigest()[:32]
    return {**item, 'output_id': f'output-{occurrence}', 'output_order': index}


def _video_batch_failure(slot, exc, *, sensitive=()):
    detail = getattr(exc, 'detail', None)
    reason = detail.get('message') if isinstance(detail, dict) else detail
    # The video adapter already sanitizes explicit upstream rejections, as for n=1.
    slot['failure'] = (reason if isinstance(exc, HTTPException) and isinstance(reason, str) else
                       redact_failure_detail(reason or str(exc) or '没有取得视频', sensitive=sensitive))
    slot['failure_status'] = getattr(exc, 'status_code', 500)
    if submit_failure := getattr(exc, 'video_submit_failure', None):
        slot['submit_failure'] = submit_failure
    if getattr(exc, 'submission_unknown', False):
        slot['submission_unknown'] = True
    else:
        slot['failed'] = True


async def _settle_video_batch(task_id, project_id, payload, request_snapshot, route, references,
                              started_at, batch, *, prior=None, timeout=False, registered_revision=0):
    slots = batch['slots']
    items = video_batch_unpublished(batch)
    retained = any(slot.get('output') or slot.get('published') for slot in slots)
    complete = all(slot.get('output') or slot.get('published') for slot in slots)
    recoverable = video_batch_recoverable(batch)
    # Empty slots may never have been dispatched; only a bound or explicitly
    # inconclusive submission justifies the paid-unknown warning.
    unknown = recoverable or any(slot.get('submission_unknown') for slot in slots)
    status = 'succeeded' if complete else 'timeout' if timeout else 'failed'
    detail = ''
    outcome = {}
    receipt = None
    if not complete:
        reasons = [f"第 {index} 条：{slot['failure']}" for index, slot in enumerate(slots, 1)
                   if slot.get('failure')]
        if slots[0].get('failed') and len(reasons) == 1 and not (retained or unknown):
            detail = slots[0]['failure']
            outcome['status_code'] = slots[0]['failure_status']
        else:
            detail = '\n'.join(reasons) or '视频生成未取回全部请求结果。'
            if retained:
                detail += '\n已取得的视频已保留。'
        if unknown:
            if '可能已扣费' not in detail:
                detail += '\n服务商可能已扣费，不会自动重新提交。'
            outcome = _video_poll_fields(recoverable)
            if timeout:
                outcome['status_code'] = 504
        # Dispatch stops on the first rejected POST; other slots keep their own ordered diagnostics.
        if submit_failure := next((slot['submit_failure'] for slot in slots if slot.get('submit_failure')), None):
            outcome['failure'] = submit_failure
    if recoverable:
        receipt = _retained_video_poll(
            {'request_payload': payload.model_dump(), 'created_at': started_at / 1000}, published_video_batch(batch),
        )
    completed_at = _app_main.now_ms()
    record = _build_video_history_record(
        task_id, payload, request_snapshot, route, references, items, started_at, completed_at, status, error=detail,
    )
    record.update(outcome)
    if prior:
        # Preserve the original route, request, and history identity across explicit retrieval.
        record = {**prior, 'outputs': record['outputs'], 'completed_at': completed_at,
                  'runMs': record['runMs'], 'status': status, 'error': detail}
        for field in (*_video_poll_fields(), 'failure'):
            record.pop(field, None)
        record.update(outcome, video_poll=receipt)
    elif receipt:
        record['video_poll'] = receipt

    if items:
        canvas = await settle_with_readable_history(
            _video_store_io, _app_main.project_store_call, 'complete_media_generation',
            project_id, payload.result_node_id, items, record, media_kind='video', task_id=task_id,
            require_pending=not prior, append_recovered=bool(prior),
        )
    elif prior:
        canvas = await settle_with_readable_history(
            _video_store_io, _app_main.project_store_call, 'settle_failed_video_poll',
            project_id, prior['id'], detail, outcome={**outcome, **({'video_poll': receipt} if receipt else {})},
        )
    else:
        canvas = await settle_with_readable_history(
            _video_store_io, _app_main.project_store_call, 'fail_media_generation',
            project_id, payload.result_node_id, task_id, record, require_pending=True,
        )
    await _video_store_io(_app_main.project_store_call, 'flush', project_id)
    durable = durable_project_video_task(canvas, task_id)
    if durable is None or 'history_record' not in durable:
        raise InvalidMutation('视频任务缺少终态记录')
    result = durable_project_video_result(project_id, canvas, durable)
    result['registered_revision'] = registered_revision
    result['route'] = route.to_dict()
    result.update(provider_id=durable['provider_id'], provider_name=route.provider_name, model=durable['model'])
    with CANVAS_TASK_LOCK:
        entry = CANVAS_TASKS.get(task_id)
        if entry is not None and not entry.get('cancelled_by_user'):
            for field in (*_video_poll_fields(), 'failure'):
                entry.pop(field, None)
            entry.update(status=durable['status'], error=durable['error'], result=result, resuming=False,
                         history_record=durable['history_record'], updated_at=time.time(),
                         **{field: durable[field] for field in (*_video_poll_fields(), 'failure') if field in durable})
    try:
        await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or completed_at))
    except Exception:
        logger.warning('Could not broadcast settled video for task %s', task_id, exc_info=True)


async def _run_project_video_batch(task_id, project_id, payload, request_snapshot, route, references,
                                  provider, started_at, registered_revision, timeout_seconds):
    batch = new_video_batch(request_snapshot.count)
    single = replace(request_snapshot, count=1)
    workers = []
    sensitive = (payload.prompt, *sensitive_provider_values(provider or {}))

    async def execute(index, ready, poll):
        async def accept(info):
            batch['slots'][index] = _video_task_binding(info)
            await _checkpoint_video_batch(project_id, task_id, batch)
            ready.set()
            await poll.wait()

        token = VIDEO_BATCH_RECEIPT_REQUIRED.set(True)
        try:
            return await _app_main.execute_project_video_generation(
                project_id, single, route, references, provider, on_provider_task=accept,
            )
        finally:
            VIDEO_BATCH_RECEIPT_REQUIRED.reset(token)
            ready.set()

    async def collect():
        # Park each accepted adapter before its first GET. Admit only one POST at a
        # time; a submission error must not trigger another paid sibling.
        direct = set()
        for index in range(request_snapshot.count):
            ready, poll = asyncio.Event(), asyncio.Event()
            worker = asyncio.create_task(execute(index, ready, poll))
            workers.append((worker, poll))
            await ready.wait()
            if worker.done():
                direct.add(index)
                try:
                    candidates, _ = worker.result()
                    item = await _archive_video_batch_slot(project_id, task_id, index, candidates[0])
                except Exception as exc:
                    slot = batch['slots'][index]
                    if slot.get('task_id'):
                        raise  # No GET until every observed receipt has reached disk.
                    _video_batch_failure(slot, exc, sensitive=sensitive)
                    if index:
                        await _checkpoint_video_batch(project_id, task_id, batch)
                    break
                # Some adapters return a video without a queryable task ID. Preserve
                # what they returned before issuing another paid submission.
                batch['slots'][index] = {'output': item}
                await _checkpoint_video_batch(project_id, task_id, batch)
        for index, (worker, poll) in enumerate(workers):
            if index in direct:
                continue
            poll.set()
            try:
                candidates, _ = await worker
                item = await _archive_video_batch_slot(project_id, task_id, index, candidates[0])
            except _image_generation.VideoTaskFailed as exc:
                _video_batch_failure(batch['slots'][index], exc, sensitive=sensitive)
            except Exception:
                # Local and transport failures do not invalidate an accepted receipt.
                continue
            else:
                batch['slots'][index]['output'] = item
            # Commit candidate N before releasing GET for candidate N+1.
            await _checkpoint_video_batch(project_id, task_id, batch)

    timed_out = False
    try:
        await asyncio.wait_for(collect(), timeout_seconds)
    except asyncio.TimeoutError:
        timed_out = True
    except Exception:
        logger.warning('Video batch checkpoint unavailable for local task %s', task_id)
    finally:
        for worker, _ in workers:
            if not worker.done():
                worker.cancel()
        await asyncio.gather(*(worker for worker, _ in workers), return_exceptions=True)
    try:
        await _settle_video_batch(
            task_id, project_id, payload, request_snapshot, route, references, started_at, batch,
            timeout=timed_out, registered_revision=registered_revision,
        )
    except Exception:
        # Never fall back to a legacy failure write: the batch may be paid, or a
        # cancellation/completion may already own its terminal record.
        with CANVAS_TASK_LOCK:
            current = CANVAS_TASKS.get(task_id)
            if current and not current.get('cancelled_by_user'):
                CANVAS_TASKS.pop(task_id, None)
        logger.warning('Could not settle video batch for task %s', task_id)


async def _resume_video_batch(task_id, project_id, durable, source, prior, batch, finish_query_phase):
    payload = ProjectVideoGenerationRequest(**source['request_payload'])
    snapshot = project_video_request(payload)
    started_at = int(float(source.get('created_at') or time.time()) * 1000)
    history_id = prior['id'] if prior else ''
    route = _VideoRouteView(durable)
    for index, slot in enumerate(batch['slots']):
        if not video_batch_pending(slot):
            continue
        provider_task_id = slot['task_id']
        provider_id = str(slot.get('provider_id') or durable.get('provider_id') or '')
        model = str(slot.get('model') or durable.get('model') or '')
        verified = False
        try:
            provider = await asyncio.to_thread(_app_main.get_api_provider_exact, provider_id)
            submit_url, poll_urls = _image_generation.resolve_video_recovery_target(provider, slot, model)
            headers = await asyncio.to_thread(_app_main.api_headers, provider=provider, model=model)
            verified = True
            async with _create_upstream_async_client(poll_urls, direct=load_upstream_direct(),
                                                     timeout=_app_main.VIDEO_POLL_TIMEOUT, follow_redirects=False,
                                                     verify=await shared_tls_context()) as client:
                raw = await _app_main.wait_for_video_task(
                    client, provider, provider_task_id, submit_url, poll_urls=poll_urls, headers=headers,
                    single_round=bool(prior),
                )
            urls = [url for url in _app_main.video_output_urls(raw) if url]
            if not urls:
                continue
            item = await _archive_video_batch_slot(
                project_id, task_id, index, {'type': 'url', 'value': urls[0], 'mime_type': content_type_for_path(urls[0])},
            )
        except _image_generation.VideoTaskFailed as exc:
            if not verified:
                continue
            _video_batch_failure(slot, exc)
        except Exception:
            continue
        else:
            slot['output'] = item
        await _checkpoint_video_batch(project_id, task_id, batch, history_id=history_id)
    finish_query_phase()
    await _settle_video_batch(task_id, project_id, payload, snapshot, route, [], started_at, batch, prior=prior)


async def _resume_project_video_generation(task_id: str, project_id: str, durable: Mapping[str, Any]) -> None:
    """#82：只查原付费任务；浏览器旧任务失败文案保留 provider task ID。

    取消手动取回只停止原任务查询，不回滚已经进入结算的结果。
    """
    prior_history = durable.get('history_record') or {}
    manual = bool(prior_history.get('video_poll'))
    source = prior_history['video_poll'] if manual else durable

    def finish_query_phase() -> None:
        if manual:
            with CANVAS_TASK_LOCK:
                if _MANUAL_VIDEO_POLLS.get(task_id) is asyncio.current_task():
                    _MANUAL_VIDEO_POLLS.pop(task_id)

    provider_task = source.get('provider_task') or {}
    request_payload = copy.deepcopy(source.get('request_payload') or {})
    agent_owner = _video_task_owner(durable)
    count = request_payload.get('n')
    if not is_video_batch(provider_task) and type(count) is int and 1 < count <= 4 and provider_task.get('task_id'):
        # A pre-#579 multi receipt can only prove one paid candidate. Never promote
        # it to a whole-batch success or invent identities for missing siblings.
        batch = new_video_batch(count)
        batch['slots'][0] = _video_task_binding(provider_task)
        provider_task = batch
    if is_video_batch(provider_task):
        try:
            await _resume_video_batch(task_id, project_id, durable, source, prior_history, provider_task, finish_query_phase)
        except Exception:
            finish_query_phase()
            logger.warning('Could not settle recovered video batch for task %s', task_id)
            with CANVAS_TASK_LOCK:
                entry = CANVAS_TASKS.get(task_id)
                if entry and not entry.get('cancelled_by_user'):
                    # Release registry ownership so the next query reads the durable receipt.
                    CANVAS_TASKS.pop(task_id, None)
        return
    provider_id = str(provider_task.get('provider_id') or durable.get('provider_id') or '')
    model = str(provider_task.get('model') or durable.get('model') or '')
    result_node_id = str(durable.get('result_node_id') or '')
    provider_task_id = str(provider_task.get('task_id') or '')
    # The structured task ID is a support reference, not free-form provider error text.
    public_provider_task_id = (provider_task_id if re.fullmatch(r'[\w.+@=:/~-]{1,160}', provider_task_id)
                               and '://' not in provider_task_id else '')
    try:
        # #524: project_video_request rejects with HTTPException; it must not escape the background task.
        payload = ProjectVideoGenerationRequest(**request_payload)
        request_snapshot = project_video_request(payload)
    except (TypeError, ValueError, HTTPException):
        error = ('重启恢复失败：无法重建原 Agent 视频任务参数。' if agent_owner else
                 f'重启恢复失败：无法重建原任务参数（task_id={public_provider_task_id or "未知"}）')
        if manual:
            with CANVAS_TASK_LOCK:
                current = CANVAS_TASKS.get(task_id)
                if isinstance(current, dict):
                    current.update(status='failed', error=prior_history['error'], resuming=False, updated_at=time.time())
            return
        failed_at = _app_main.now_ms()
        stored_request = request_payload if isinstance(request_payload, Mapping) else {}
        try:
            await settle_with_readable_history(_video_store_io, _app_main.project_store_call, 'fail_media_generation', project_id, result_node_id, task_id, {'id': f'generation-{uuid.uuid4().hex}', 'task_id': task_id, 'type': 'online-video', 'status': 'failed', 'prompt': str(stored_request.get('prompt') or ''), 'created_at': failed_at, 'completed_at': failed_at, 'outputs': [], 'result_node_id': result_node_id, 'error': error, **_video_history_admission(stored_request)}, require_pending=True)
            await _video_store_io(_app_main.project_store_call, 'flush', project_id)
        except Exception:
            logger.exception('Could not persist invalid video recovery for task %s', task_id)
        with CANVAS_TASK_LOCK:
            current = CANVAS_TASKS.get(task_id)
            if isinstance(current, dict):
                current.update({'status': 'failed', 'error': error, 'updated_at': time.time()})
        return
    with CANVAS_TASK_LOCK:
        current = CANVAS_TASKS.get(task_id)
        if isinstance(current, dict):
            current.update({'status': 'running', 'resuming': True, 'updated_at': time.time()})
    started_at = int(float(source.get('created_at') or time.time()) * 1000)
    verified = False
    sensitive = ()
    try:
        generated_items = await _find_agent_video_archive(project_id, task_id) if agent_owner else []
        # A committed local archive wins over retrying any provider query, even if the account has since changed.
        if generated_items:
            provider = {}
        elif agent_owner:
            from app.services.agent_video import resolve_agent_video_provider

            configured = await asyncio.to_thread(_app_main.load_api_providers, read_only=True)
            provider = resolve_agent_video_provider(configured)
            if provider['id'] != provider_id:
                raise ProjectStoreError('Agent 视频原平台已变更。')
        else:
            provider = await asyncio.to_thread(_app_main.get_api_provider_exact, provider_id)
        if not provider_task_id:
            raise ProjectStoreError('没有记录到服务商任务 ID，无法查询原任务')
        if not model:
            raise ProjectStoreError('没有记录到原模型，无法验证原任务地址')
        candidates = []
        if agent_owner:
            if not generated_items:
                raw = await _image_generation.recover_agent_video(provider, provider_task, model, single_round=manual)
                candidates = _agent_video_candidates(raw)
                verified = True
        else:
            headers = await asyncio.to_thread(_app_main.api_headers, provider=provider, model=model)
            auth = headers.get('Authorization', '')
            sensitive = (*sensitive_provider_values(provider), auth, auth.partition(' ')[2], headers.get('x-goog-api-key', ''))
            if any(secret and secret in public_provider_task_id for secret in sensitive):
                public_provider_task_id = '[redacted]'
            submit_url, poll_urls = _image_generation.resolve_video_recovery_target(provider, provider_task, model)
            verified = True
            async with _create_upstream_async_client(poll_urls, direct=load_upstream_direct(),
                                                    timeout=_app_main.VIDEO_POLL_TIMEOUT, follow_redirects=False,
                                                    verify=await shared_tls_context()) as client:
                raw = await _app_main.wait_for_video_task(client, provider, provider_task_id, submit_url,
                                                          poll_urls=poll_urls, headers=headers, single_round=manual)
            urls = [str(url or '').strip() for url in _app_main.video_output_urls(raw) if str(url or '').strip()]
            if not urls:
                raise ProjectStoreError('服务商任务已完成但没有返回视频')
            candidates = [{'type': 'url', 'value': url, 'mime_type': content_type_for_path(url)} for url in urls]
        finish_query_phase()
        archive_options = {'source_locator': _agent_video_archive_locator(task_id)} if agent_owner else {}
        for candidate in candidates:
            generated_items.append(await archive_project_generated_video(project_id, candidate, len(generated_items),
                                                                         store_io=_video_store_io, **archive_options))
        route = _VideoRouteView({'provider_id': provider_id, 'provider_name': str(provider.get('name') or provider_task.get('provider_name') or ''), 'model': model, 'reason': 'restart-resume'})
        completed_at = _app_main.now_ms()
        history_record = _build_video_history_record(task_id, payload, request_snapshot, route, [], generated_items, started_at, completed_at, 'succeeded')
        if agent_owner:
            history_record.update(_video_history_admission(request_payload))
        if manual:
            history_record.update(id=prior_history['id'], video_poll=None, error='')
        canvas = await settle_with_readable_history(_video_store_io, _app_main.project_store_call, 'complete_media_generation', project_id, payload.result_node_id, generated_items, history_record, media_kind='video', task_id=task_id, require_pending=not manual, append_recovered=manual)
        history_record.pop('video_poll', None)
        await _video_store_io(_app_main.project_store_call, 'flush', project_id)
        base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
        video_items = [{**item, 'url': base + urllib.parse.quote(item['asset_id'], safe='')} for item in generated_items]
        with CANVAS_TASK_LOCK:
            current = CANVAS_TASKS.get(task_id)
            if isinstance(current, dict):
                for key in ('submission_unknown', 'bound_video_poll', 'can_recover', 'code', 'status_code'):
                    current.pop(key, None)
                current.update({'status': 'succeeded', 'resuming': False, 'result': {'prompt': payload.prompt, 'videos': [item['url'] for item in video_items], 'video_items': video_items, 'history_recorded': True, 'history_record': history_record, 'project_id': project_id, 'project_revision': canvas['revision'], 'result_node_id': payload.result_node_id}, 'error': '', 'updated_at': time.time()})
        try:
            await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or completed_at))
        except Exception:
            logger.warning('Could not broadcast recovered video for task %s', task_id, exc_info=True)
    except Exception as exc:
        finish_query_phase()
        diagnostic = getattr(exc, 'detail', None) or str(exc)
        if isinstance(diagnostic, dict):
            diagnostic = diagnostic.get('message') or '本次查询未取回视频。'
        if agent_owner and not isinstance(exc, (_image_generation.VideoPollUnknown, _image_generation.VideoTaskFailed)):
            diagnostic = '无法安全恢复原 Agent 视频任务。'
        detail = redact_failure_detail(diagnostic, sensitive=(*sensitive, provider_task_id) if agent_owner else sensitive)
        failure_time = _app_main.now_ms()
        route = _VideoRouteView({'provider_id': provider_id, 'provider_name': str(provider_task.get('provider_name') or ''), 'model': model, 'reason': 'restart-resume'})
        error = (f'视频恢复失败：{detail}' if agent_owner else
                 f'视频恢复失败：{detail}（task_id={public_provider_task_id or "未知"}）')
        # A local query or archive failure is not proof that the accepted task failed upstream.
        # The strict adapter can report an explicit failure only after checking its original binding.
        explicit_failure = (verified or agent_owner) and isinstance(exc, _image_generation.VideoTaskFailed)
        unknown = not explicit_failure
        receipt = _retained_video_poll(source, provider_task) if unknown else None
        fields = _video_poll_fields(receipt) if unknown else {}
        if unknown and '可能已扣费' not in detail:
            error = f'{error}。可能已扣费，不会自动重新提交。'
        failure_record = _build_video_history_record(task_id, payload, request_snapshot, route, [], [], started_at, failure_time, 'failed', error=error)
        if agent_owner:
            failure_record.update(_video_history_admission(request_payload))
        failure_record.update(fields)
        if receipt:
            failure_record['video_poll'] = receipt
        result = None
        try:
            if manual and unknown:
                failed_canvas = (await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id))['canvas']
                failure_record = prior_history
            elif manual:
                failed_canvas = await settle_with_readable_history(_video_store_io, _app_main.project_store_call, 'settle_failed_video_poll', project_id, prior_history['id'], error)
                failure_record = next(record for record in failed_canvas['history'] if record['id'] == prior_history['id'])
            else:
                failed_canvas = await settle_with_readable_history(_video_store_io, _app_main.project_store_call, 'fail_media_generation', project_id, result_node_id, task_id, failure_record, require_pending=True)
            if not manual or not unknown:
                await _video_store_io(_app_main.project_store_call, 'flush', project_id)
                await manager.broadcast_canvas_updated(project_id, int(failed_canvas.get('updated_at') or failure_time))
            result = durable_project_video_result(project_id, failed_canvas, {'history_record': failure_record, 'result_node_id': result_node_id})
        except Exception:
            logger.exception('Could not publish failed video recovery for task %s', task_id)
            if manual:
                fields = _video_poll_fields(prior_history.get('video_poll'))
        with CANVAS_TASK_LOCK:
            current = CANVAS_TASKS.get(task_id)
            if isinstance(current, dict) and not current.get('cancelled_by_user'):
                for key in ('submission_unknown', 'bound_video_poll', 'can_recover', 'code', 'status_code'):
                    current.pop(key, None)
                current.update(status='failed', resuming=False, error=error, result=result, updated_at=time.time(), **fields)


def _video_task_owner(task):
    return ((task.get('history_record') or {}).get('agent_video_owner')
            or (task.get('request_payload') or {}).get('agent_video_owner'))


def _require_video_task_owner(task, owner):
    if not task or _video_task_owner(task) != owner:
        raise HTTPException(status_code=404, detail='项目生视频任务不存在')


def _video_dispatch_is_uncertain(project_id, state, request_payload):
    if state != 'agent_dispatch_armed':
        return state == 'dispatching'
    from app.services.agent_video_quota import AgentVideoQuota, AgentVideoQuotaStorageError
    owner = request_payload.get('agent_video_owner') or {}
    key = request_payload.get('idempotency_key')
    if not owner.get('session') or not key:
        return True
    try:
        store = _app_main.FIREFLY_PROJECT_STORE
        ledger = AgentVideoQuota(store._project_directory(project_id))
        # Readback is evidence for status/cancel only. It cannot authorize a second sender.
        return ledger.dispatch_outcome(owner['session'], 'video-confirm-' + key) == 'claimed'
    except (AgentVideoQuotaStorageError, ProjectStoreError, OSError, ValueError):
        return True


def recover_project_video_task(project_id: str, task_id: str, *, owner=None) -> tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Registry 丢失后从 canvas 重建视频任务状态（与图片 recover 同构，#80/#82）。"""
    with project_lifecycle_lock(project_id):
        opened = _app_main.project_store_call('open_project', project_id)
        canvas = opened.get('canvas') or {}
        durable = durable_project_video_task(canvas, task_id)
        if durable is None:
            return {'canvas': canvas}, None
        _require_video_task_owner(durable, owner)
        if durable.get('status') == 'pending' and not durable.get('provider_task'):
            with CANVAS_TASK_LOCK:
                if task_id in CANVAS_TASKS:
                    return opened, durable
            # A durable dispatch marker with no receipt does not prove the provider rejected the POST.
            request_payload = durable.get('request_payload') or {}
            unknown = (_video_poll_fields()
                       if _video_dispatch_is_uncertain(project_id, durable.get('video_submission_state'), request_payload)
                       else {})
            failure_time = _app_main.now_ms()
            created_value = float(durable.get('created_at') or time.time())
            created_at = int(created_value * 1000) if 0 < created_value < 10_000_000_000 else int(created_value or failure_time)
            failure_record = {'id': f'generation-{uuid.uuid4().hex}', 'task_id': task_id, 'type': 'online-video', 'status': 'failed', 'prompt': str(request_payload.get('prompt') or ''), 'created_at': created_at, 'createdAt': created_at, 'completed_at': failure_time, 'runMs': max(0, failure_time - created_at), 'provider_id': durable.get('provider_id') or '', 'model': durable.get('model') or '', 'outputs': [], 'result_node_id': durable.get('result_node_id') or '', 'error': '服务重启后无法确认视频任务状态；为避免重复计费，任务已终止，请显式重试'}
            failure_record.update(_video_history_admission(request_payload), **unknown)
            if unknown:
                failure_record['error'] = '服务重启时视频已开始提交，但没有服务商任务编号。可能已扣费，不会自动重新提交。'
            elif owner is not None:
                failure_record.update(code=_VIDEO_UNSUBMITTED, error='服务重启前未提交视频，不会自动发送旧批准。')
            try:
                _app_main.project_store_call('fail_media_generation', project_id, durable.get('result_node_id') or '', task_id, failure_record)
                _app_main.project_store_call('flush', project_id)
            except Exception:
                pass
            durable = {**durable, 'status': 'failed', 'error': failure_record['error'], 'history_record': failure_record, **unknown}
        return opened, durable


def durable_project_video_result(project_id: str, canvas: Mapping[str, Any], durable: Mapping[str, Any]) -> Dict[str, Any]:
    history_record = copy.deepcopy(_public_video_history(durable.get('history_record') or {}))
    base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
    video_items = [
        {**copy.deepcopy(item), 'url': base + urllib.parse.quote(str(item.get('asset_id') or ''), safe='')}
        for item in history_record.get('outputs') or []
        if isinstance(item, dict) and item.get('asset_id')
    ]
    final_node = next((item for item in canvas.get('nodes') or [] if item.get('id') == durable.get('result_node_id')), None)
    return {
        'prompt': history_record.get('prompt') or '',
        'videos': [item['url'] for item in video_items],
        'video_items': video_items,
        'media_items': video_items,
        'history_recorded': bool(history_record),
        'history_record': history_record,
        'project_id': project_id,
        'project_revision': int(canvas.get('revision') or 0),
        'result_node_id': durable.get('result_node_id') or '',
        'final_node': final_node,
    }


def _public_video_task(task, task_id):
    result = copy.deepcopy(task)
    result['task_id'] = task_id
    agent_owned = _video_task_owner(task)
    if agent_owned:
        result.pop('request_payload', None)
    if agent_owned or is_video_batch(result.get('provider_task')):
        result.pop('provider_task', None)
    if isinstance(result.get('history_record'), dict):
        result['history_record'] = _public_video_history(result['history_record'])
    history = (result.get('result') or {}).get('history_record')
    if agent_owned and isinstance(result.get('result'), dict):
        # A current canvas node may contain other tasks or user inputs, not this task's receipt.
        result['result'].pop('final_node', None)
        if history:
            result['result']['history_record'] = _public_video_history(history)
    return result


@router.get('/api/project-library/{project_id}/video-generation-tasks/{task_id}')
async def get_project_video_task(request: Request, project_id: str, task_id: str, recover: bool = False):
    # #342: A status GET can reserve a worker that writes project state.
    ensure_same_origin_request(request)
    return await _get_project_video_task(project_id, task_id, recover)


async def _get_project_video_task(project_id, task_id, recover, *, owner=None):
    with CANVAS_TASK_LOCK:
        if _VIDEO_SHUTDOWN_ACTIVE:
            raise HTTPException(status_code=503, detail='应用正在关闭，请稍后查询视频任务')
        epoch = _VIDEO_SHUTDOWN_EPOCH
        current = copy.deepcopy(CANVAS_TASKS.get(task_id) or {})
    if current:
        if current.get('type') != 'project-online-video' or str(current.get('project_id') or '') != str(project_id):
            raise HTTPException(status_code=404, detail='项目生视频任务不存在')
        _require_video_task_owner(current, owner)
        if not (recover and current.get('status') in {'failed', 'timeout'} and current.get('can_recover')):
            return _public_video_task(current, task_id)
    try:
        scope = {'owner': owner} if owner is not None else {}
        opened, durable = await _video_store_io(recover_project_video_task, project_id, task_id, **scope)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if durable is None:
        raise HTTPException(status_code=404, detail='项目生视频任务不存在')
    canvas = opened.get('canvas') or {}
    result = durable_project_video_result(project_id, canvas, durable)
    provider_task = durable.get('provider_task') or {}
    should_resume = durable.get('status') == 'pending' and (is_video_batch(provider_task) or bool(provider_task.get('task_id')))
    receipt = (durable.get('history_record') or {}).get('video_poll')
    manual = recover and durable.get('status') in {'failed', 'timeout'} and bool(receipt) and durable.get('can_recover', True)
    with CANVAS_TASK_LOCK:
        # A status request that read before another request reserved recovery must not replace that entry (#82).
        existing = CANVAS_TASKS.get(task_id)
        if existing is not None:
            if existing.get('type') != 'project-online-video' or existing.get('project_id') != project_id:
                raise HTTPException(status_code=404, detail='项目生视频任务不存在')
            _require_video_task_owner(existing, owner)
            existing_history = existing.get('history_record') or (existing.get('result') or {}).get('history_record') or {}
            if not (manual and existing.get('status') in {'failed', 'timeout'} and existing.get('can_recover')
                    and existing_history.get('id') == durable['history_record']['id']):
                return _public_video_task(existing, task_id)
        if _VIDEO_SHUTDOWN_ACTIVE or epoch != _VIDEO_SHUTDOWN_EPOCH:
            raise HTTPException(status_code=503, detail='应用正在关闭，请稍后查询视频任务')
        # Reserve and track in the same critical section: shutdown must see every scheduled worker.
        entry = {**copy.deepcopy(durable), 'project_id': project_id, 'result': result, 'updated_at': time.time()}
        CANVAS_TASKS[task_id] = entry
        if should_resume or manual:
            entry.update(status='running', resuming=True)
            if should_resume:
                entry['result'] = None
            worker = asyncio.create_task(_resume_project_video_generation(task_id, project_id, copy.deepcopy(durable)))
            _VIDEO_RESUME_WORKERS[task_id] = worker
            if manual:
                _MANUAL_VIDEO_POLLS[task_id] = worker
            worker.add_done_callback(functools.partial(_finish_video_resume_worker, task_id, entry))
        response = _public_video_task(entry, task_id)
    if not should_resume and not manual:
        await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return response


@router.post('/api/project-library/{project_id}/video-generation-tasks/{task_id}/cancel')
async def cancel_project_video_task(project_id: str, task_id: str, request: Request):
    """#80：已受理只停止本地取回，历史保留原收据；无编号的 dispatching 按 #544 保留未知，registered 仍取消。

    取消和完成由 Store CAS 仲裁，不能覆盖先写入的终态。
    """
    ensure_same_origin_request(request)
    return await _cancel_project_video_task(project_id, task_id)


async def agent_project_video_control(project_id, task_id, owner, *, cancel, recover, store):
    if store is not _app_main.FIREFLY_PROJECT_STORE:
        raise HTTPException(status_code=409, detail='项目库已更换')
    if not cancel:
        return await _get_project_video_task(project_id, task_id, recover, owner=owner)
    with CANVAS_TASK_LOCK:
        cold = task_id not in CANVAS_TASKS
    if cold:
        canvas = await _video_store_io(store.canvas, project_id)
        durable = durable_project_video_task(canvas, task_id)
        _require_video_task_owner(durable, owner)
        if durable['status'] != 'pending':
            return _public_video_task({**durable, 'result': durable_project_video_result(project_id, canvas, durable)}, task_id)
        # Cancelling after restart must not open another provider GET first.
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS.setdefault(task_id, {**durable, 'project_id': project_id, 'status': 'running'})
    return await _cancel_project_video_task(project_id, task_id, owner=owner)


async def _cancel_project_video_task(project_id, task_id, *, owner=None):
    with CANVAS_TASK_LOCK:
        entry = CANVAS_TASKS.get(task_id)
        if (
            not isinstance(entry, dict)
            or entry.get('type') != 'project-online-video'
            or str(entry.get('project_id') or '') != str(project_id)
        ):
            raise HTTPException(status_code=404, detail='项目生视频任务不存在')
        _require_video_task_owner(entry, owner)
        if entry.get('status') == 'cancelled':
            return {'task_id': task_id, 'status': 'cancelled'}
        if entry.get('status') not in {'queued', 'running'}:
            return _public_video_task(entry, task_id)
        if _VIDEO_SHUTDOWN_ACTIVE:
            raise HTTPException(status_code=503, detail='应用正在关闭，请稍后查询视频任务')
        query = _MANUAL_VIDEO_POLLS.get(task_id)
        if query is None:
            if (entry.get('history_record') or {}).get('video_poll'):
                raise HTTPException(status_code=409, detail='本次取回查询已结束，正在结算结果')
            task = copy.deepcopy(entry)
        elif not query.cancelling():
            # 手动取回只取消查询，原终态收据仍可再次取回。
            query.cancel()
    if query is not None:
        await asyncio.wait({query})
        return _public_video_task(entry, task_id)

    result_node_id = str(task.get('result_node_id') or '')
    raw_payload = task.get('request_payload') or {}
    raw_payload = raw_payload if isinstance(raw_payload, Mapping) else {}
    completed_at = _app_main.now_ms()
    created = float(task.get('created_at') or time.time())
    created_at = round(created * 1000 if created < 10_000_000_000 else created)
    history_record = {
        **_video_history_admission(raw_payload),
        'id': f'generation-{uuid.uuid4().hex}', 'task_id': task_id, 'type': 'online-video',
        'status': 'failed', 'error': '仅停止本地取回，服务商可能已扣费', **_video_poll_fields(True),
        'prompt': raw_payload.get('prompt') or '（任务已取消）', 'created_at': created_at,
        'createdAt': created_at, 'completed_at': completed_at, 'runMs': max(0, completed_at - created_at),
        'provider_id': task.get('provider_id') or '', 'model': task.get('model') or '',
        'outputs': [], 'result_node_id': result_node_id,
    }

    def build_receipt(pending):
        request_payload = pending.get('requestPayload') or raw_payload
        history_record.update(_video_history_admission(request_payload))
        history_record['prompt'] = request_payload.get('prompt') or history_record['prompt']
        provider_task = pending.get('provider_task') or {}
        # Only the exact active reservation can have newer evidence than disk.
        with CANVAS_TASK_LOCK:
            if CANVAS_TASKS.get(task_id) is entry:
                observed = entry.get('provider_task') or {}
                if is_video_batch(observed) or not (is_video_batch(provider_task) or provider_task.get('task_id')):
                    provider_task = copy.deepcopy(observed)
        if is_video_batch(provider_task):
            history_record.update(_video_poll_fields(video_batch_recoverable(provider_task)))
        return _retained_video_poll({
            'request_payload': request_payload,
            'created_at': pending.get('createdAt') or pending.get('created_at') or task.get('created_at'),
        }, provider_task)

    def when_unaccepted(pending):
        record = {key: value for key, value in history_record.items() if key not in _video_poll_fields()}
        if _video_dispatch_is_uncertain(project_id, pending.get('video_submission_state'), pending.get('requestPayload') or raw_payload):
            return {**record, **_video_poll_fields(), 'error': '视频已开始提交，但没有服务商任务编号。可能已扣费，不会自动重新提交。'}
        return {**record, 'status': 'cancelled', 'error': '任务已取消'}

    try:
        canvas = await _video_store_io(
            _app_main.project_store_call, 'end_accepted_video_poll', project_id, result_node_id,
            task_id, history_record, build_receipt=build_receipt, when_unaccepted=when_unaccepted,
        )
    except InvalidMutation as exc:
        # The CAS lost. Report the winner without flushing, broadcasting or cancelling its worker.
        canvas = (await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id))['canvas']
        durable = durable_project_video_task(canvas, task_id)
        if not durable or durable.get('status') == 'pending':
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    else:
        durable = durable_project_video_task(canvas, task_id)
        if not durable or durable.get('status') == 'pending':
            raise HTTPException(status_code=409, detail='任务状态已改变，无法取消')

    record = durable['history_record']
    result = durable_project_video_result(project_id, canvas, durable)
    result['registered_revision'] = task.get('registered_revision') or 0
    fields = {key: durable[key] for key in _video_poll_fields() if key in durable}
    response = {
        'task_id': task_id, 'status': durable['status'], 'error': durable['error'], **fields,
        'project_revision': canvas['revision'], 'result_node_id': durable['result_node_id'], 'result': result,
    }
    if record.get('id') != history_record['id']:
        return response
    with CANVAS_TASK_LOCK:
        if CANVAS_TASKS.get(task_id) is entry:
            entry.update(status=durable['status'], error=durable['error'], resuming=False, result=result,
                         history_record=record, cancelled_by_user=True, updated_at=time.time(), **fields)
            entry.pop('provider_task', None)
            entry.pop('cancel_requested', None)
        workers = {_VIDEO_RESUME_WORKERS.get(task_id), PROJECT_VIDEO_GENERATION_FUTURES.get(task_id)} - {None}
        workers.update(_VIDEO_LIVE_WORKERS.get(task_id, ()))
        flush_now = not _VIDEO_SHUTDOWN_ACTIVE  # Store.close flushes a stop already committed at shutdown.
    for worker in workers:
        _cancel_generation_worker(worker)
    if flush_now:
        try:
            await _video_store_io(_app_main.project_store_call, 'flush', project_id)
        except Exception:
            logger.warning('Video stop snapshot flush unavailable for local task %s', task_id)
    try:
        await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or completed_at))
    except Exception:
        logger.warning('Could not broadcast stopped video for task %s', task_id, exc_info=True)
    return response


async def preflight_project_video_providers(request: VideoGenerationRequest, references: List[Dict[str, Any]], providers: List[Dict[str, Any]], *, provider_id: str='', model: str='') -> List[Dict[str, Any]]:
    """Resolve candidate execution blockers before routing can register a task."""
    def resolve(name):
        if name == 'route_video_generation':
            return _app_main.route_video_generation
        return globals()[name]

    return await _preflight_project_video_candidates(request, references, providers, provider_id=provider_id, model=model, resolve=resolve)

def project_video_adapter_incompatible_parameters(request: VideoGenerationRequest, provider: Mapping[str, Any], model: str, *, references: List[Dict[str, Any]]) -> List[str]:
    """Evaluate the real adapter and resolved project references before registration."""
    payload = project_canvas_video_payload(request, str(provider.get('id') or ''), model, references)
    incompatible = video_adapter_incompatible_parameters(payload, provider)
    incompatible.extend(project_video_candidate_preflight_incompatible_parameters(provider, model))
    if incompatible or not is_runninghub_provider(provider):
        return list(dict.fromkeys(incompatible))
    model_definition = runninghub_configured_video_model_definition(provider, model) or {}
    endpoint = str(model_definition.get('endpoint') or model)
    image_to_video = runninghub_is_image_to_video(model) or runninghub_is_image_to_video(endpoint)
    params = model_definition.get('params') if isinstance(model_definition.get('params'), list) else []
    incompatible.extend(runninghub_video_incompatible_parameters(payload, params, image_to_video=image_to_video))
    return list(dict.fromkeys(incompatible))

@router.get('/api/project-library')
async def get_project_library(request: Request):
    ensure_same_origin_request(request)
    projects = await asyncio.to_thread(_app_main.project_store_call, 'list_projects', include_cover=True)
    for project in projects:
        project['cleanup_preview_available'] = not project_has_open_session(
            str(project.get('id') or '')
        )
    return {'projects': projects}

@router.post('/api/project-library')
async def create_firefly_project(payload: FireflyProjectCreateRequest):
    project = await asyncio.to_thread(_app_main.project_store_call, 'create_project', payload.name)
    return {'project': project}

@router.post('/api/project-library/import')
async def import_firefly_project(request: Request):
    ensure_same_origin_request(request)
    form = None
    await acquire_fly_import_slot()
    try:
        parser = LimitedFlyMultipartParser(request.headers, request.stream(), max_files=1, max_fields=0, max_file_size=_app_main.FLY_MAX_PACKAGE_BYTES)
        form = await parser.parse()
        file = form.get('file')
        if not isinstance(file, StarletteUploadFile):
            raise HTTPException(status_code=400, detail='缺少 Fly 项目包')
        package_handle = getattr(file.file, '_file', file.file)
        project = await asyncio.to_thread(_app_main.project_store_call, 'import_fly', package_handle)
    except (KeyError, MultiPartException, ValueError) as exc:
        status_code = 413 if '20GB' in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        try:
            if form is not None:
                await form.close()
        finally:
            FLY_IMPORT_UPLOAD_LOCK.release()
    return {'project': project}

def project_media_source_path(source_url: str) -> Optional[str]:
    text = str(source_url or '').strip()
    if text.startswith(('/output/', '/assets/', '/api/storage-files/')):
        return _app_main.output_file_from_url(text)
    return None

def reserve_project_media_import(project_id: str, source_key: str):
    return _reserve_media_import(
        project_id, source_key,
        get_dispatch=lambda: _app_main.project_store_call,
        get_clock=lambda: _app_main.now_ms,
        get_project_cap=lambda: _app_main.PROJECT_MEDIA_IMPORT_MAX_PER_PROJECT,
    )

@router.post('/api/project-library/{project_id}/media/import')
async def import_project_media(project_id: str, payload: ProjectMediaImportRequest, request: Request):
    ensure_same_origin_request(request)
    expected_kind = str(payload.expected_kind or '').strip().lower()
    if expected_kind and expected_kind not in {'image', 'video', 'audio'}:
        raise HTTPException(status_code=400, detail='媒体预期类型不受支持')
    source_path = _app_main.project_media_source_path(payload.source_url)
    if not source_path:
        raise HTTPException(status_code=400, detail='媒体必须先成为本机输出或上传文件')
    source_key = f'{os.path.normcase(os.path.realpath(source_path))}\n{expected_kind}'
    try:
        executor, task, created = await asyncio.to_thread(reserve_project_media_import, project_id, source_key)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not created:
        return JSONResponse(status_code=202, content={'task': public_project_media_import_task(task)})
    task_id = task['id']
    media_name = payload.name or os.path.basename(source_path)
    media_type = payload.mime_type or content_type_for_path(source_path)
    source_locator = str(payload.source_locator or payload.source_url or '').strip()
    source_type = 'remote_url' if source_locator.startswith(('http://', 'https://')) else 'external_path' if source_locator.startswith('file:') else 'local_output'

    def archive_media():
        try:
            verified_media_type = validate_project_media_source(source_path, expected_kind, media_type)
            record = store.import_media_file(project_id, source_path, media_name, verified_media_type, source_info={'locator': source_locator, 'name': media_name, 'type': source_type})
            update = {'status': 'completed', 'media': record}
        except ProjectStoreError as exc:
            update = {'status': 'failed', 'error': str(exc)}
        except Exception:
            update = {'status': 'failed', 'error': '项目媒体归档失败'}
        with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
            current = PROJECT_MEDIA_IMPORT_TASKS.get(task_id)
            if current is not None:
                current.update(update)
                current['updated_at'] = _app_main.now_ms()
            PROJECT_MEDIA_IMPORT_FUTURES.pop(task_id, None)
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = _app_main.FIREFLY_PROJECT_STORE
        try:
            future = executor.submit(archive_media)
        except RuntimeError as exc:
            with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
                PROJECT_MEDIA_IMPORT_TASKS.pop(task_id, None)
            raise HTTPException(status_code=503, detail='媒体导入服务正在关闭') from exc
        with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
            PROJECT_MEDIA_IMPORT_FUTURES[task_id] = future

    def forget_future(done_future: Future):
        with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
            if PROJECT_MEDIA_IMPORT_FUTURES.get(task_id) is done_future:
                PROJECT_MEDIA_IMPORT_FUTURES.pop(task_id, None)
    future.add_done_callback(forget_future)
    return JSONResponse(status_code=202, content={'task': public_project_media_import_task(task)})

@router.get('/api/project-library/{project_id}/media/import/{task_id}')
async def project_media_import_status(project_id: str, task_id: str):
    with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
        task = PROJECT_MEDIA_IMPORT_TASKS.get(task_id)
        if not task or task.get('project_id') != project_id:
            raise HTTPException(status_code=404, detail='媒体导入任务不存在')
        return {'task': public_project_media_import_task(task)}

@router.get('/api/project-library/{project_id}/media')
async def list_project_media(project_id: str):
    try:
        records = await asyncio.to_thread(_app_main.project_store_call, 'list_media', project_id)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    items = []
    for record in records:
        asset_id = record['asset_id']
        base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/{urllib.parse.quote(asset_id, safe='')}"
        item = dict(record)
        item['original_url'] = base
        item['preview_url'] = f'{base}/preview' if item.get('kind') in {'image', 'video'} else ''
        items.append(item)
    return {'items': items}


@router.get('/api/project-library/{project_id}/media/{asset_id}/preview')
async def get_project_media_preview(project_id: str, asset_id: str, request: Request, w: int=512):
    width = max(64, min(2048, int(w or 512)))
    try:
        store_call, video_frame = request.app.state.project_media_preview_dependencies()
        path = await asyncio.to_thread(
            build_project_media_preview, project_id, asset_id, width,
            store_call=store_call, video_frame=video_frame,
        )
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except VideoPreviewExtractionError as exc:
        raise HTTPException(status_code=415, detail=f'无法生成预览图：{exc}') from exc
    except ProjectDocumentUnavailable:
        raise
    except (ProjectStoreError, OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await asyncio.to_thread(SafeMediaFileResponse, path)

@router.post('/api/project-library/{project_id}/media/{asset_id}/copy-to-global')
async def copy_project_media_to_global(project_id: str, asset_id: str, request: Request):
    try:
        store_call, upload_root = request.app.state.project_media_copy_dependencies()
        item = await asyncio.to_thread(
            copy_project_media_to_global_library, project_id, asset_id,
            store_call=store_call, upload_root=upload_root,
        )
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {'item': item, 'files': [item], 'count': 1}

def project_has_active_image_generation(project_id: str) -> bool:
    with CANVAS_TASK_LOCK:
        return any(task.get('type') == 'project-online-image' and task.get('project_id') == project_id
                   and (task.get('status') in {'registering', 'queued', 'running'} or task.get('agent_settled') is False)
                   for task in CANVAS_TASKS.values())

def project_has_pending_generation_handoff(project_id: str) -> bool:
    with CANVAS_TASK_LOCK:
        return bool(
            PROJECT_IMAGE_GENERATION_ORPHANS.get(str(project_id))
            or PROJECT_VIDEO_GENERATION_ORPHANS.get(str(project_id))
        )

def project_has_active_conversation(project_id: str, *, trashed: bool=False) -> bool:
    return _has_active_project_conversation(
        project_id, trashed=trashed,
        get_store=lambda: _app_main.FIREFLY_PROJECT_STORE,
        check_sidecars=project_has_recoverable_conversation_sidecars,
    )

def project_has_cleanup_blocking_conversation(project_id: str) -> bool:
    """Inspect conversation owners without pruning or reconciling durable state."""
    with PROJECT_CONVERSATION_TASKS_LOCK:
        if any(
            key[0] == str(project_id) and not handle.done()
            for key, handle in PROJECT_CONVERSATION_TASKS.items()
        ):
            return True
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = _app_main.FIREFLY_PROJECT_STORE
    if store is None:
        return False
    project_dir = Path(store.root) / str(project_id)
    if not project_dir.is_dir():
        return False
    try:
        with store._lock:
            loaded_canvas = store._canvases.get(str(project_id))
            canvas = copy.deepcopy(loaded_canvas) if isinstance(loaded_canvas, dict) else None
        if canvas is None:
            canvas = json.loads(
                store._safe_project_path(project_dir, 'canvas.json').read_text(encoding='utf-8')
            )
        if not isinstance(canvas, dict) or canvas_has_pending_conversation(canvas):
            return True
        sidecar_root = store._safe_project_path(project_dir, '.conversation-tasks')
        if not sidecar_root.exists():
            return False
        if not sidecar_root.is_dir():
            return True
        for entry in sidecar_root.iterdir():
            path = store._safe_project_path(project_dir, f'.conversation-tasks/{entry.name}')
            if not path.is_file() or entry.name.lower().endswith('.tmp'):
                return True
            payload = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(payload, dict) or str(payload.get('project_id') or '') != str(project_id):
                return True
            node_id = str(payload.get('node_id') or '')
            request_id = str(payload.get('request_id') or '')
            ready = payload.get('ready')
            if payload.get('state') != 'ready' or not node_id or not request_id or not isinstance(ready, dict):
                return True
            snapshot = conversation_task_snapshot(canvas, node_id, request_id)
            if not snapshot or snapshot.get('status') not in {'completed', 'failed'}:
                return True
            expected_user_id = str(ready.get('user_message_id') or '')
            actual_user_id = str((snapshot.get('message') or {}).get('id') or '')
            if expected_user_id and expected_user_id != actual_user_id:
                return True
            ready_assistant = ready.get('assistant')
            actual_assistant = snapshot.get('assistant')
            if isinstance(ready_assistant, dict):
                if not isinstance(actual_assistant, dict) or any(
                    str(ready_assistant.get(key) or '') != str(actual_assistant.get(key) or '')
                    for key in ('id', 'request_id')
                ):
                    return True
            elif not ready.get('error') or snapshot.get('status') != 'failed':
                return True
        return False
    except (ProjectStoreError, OSError, ValueError, json.JSONDecodeError):
        return True


def project_has_active_agent_task(project_id: str) -> bool:
    """Block lifecycle moves while any runtime or durable Agent task is active."""
    with PROJECT_AGENT_TASKS_LOCK:
        if any(
            str(task.get('project_id') or '') == str(project_id)
            and task.get('status') in {'queued', 'running'}
            for task in PROJECT_AGENT_TASKS.values()
        ):
            return True
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = _app_main.FIREFLY_PROJECT_STORE
    if store is None:
        return False
    project_dir = Path(store.root) / str(project_id)
    if not project_dir.is_dir():
        return False
    try:
        with store._lock:
            loaded_canvas = store._canvases.get(str(project_id))
            canvas = copy.deepcopy(loaded_canvas) if isinstance(loaded_canvas, dict) else None
        if canvas is None:
            canvas = json.loads(
                store._safe_project_path(project_dir, 'canvas.json').read_text(encoding='utf-8')
            )
        if not isinstance(canvas, dict) or not isinstance(canvas.get('nodes'), list):
            return True
        return any(
            isinstance(node, dict)
            and node.get('type') == NODE_TYPE_TASK
            and node.get('status') in {'queued', 'running'}
            for node in canvas['nodes']
        )
    except (ProjectStoreError, OSError, ValueError, json.JSONDecodeError):
        return True

def export_project_package(project_id: str, path: str):
    with project_lifecycle_lock(project_id):
        if project_has_active_media_import(project_id):
            raise ProjectMediaImportActive('项目仍有媒体正在导入，请稍后再导出')
        if project_has_active_image_generation(project_id):
            raise ProjectMediaImportActive('项目仍有图片正在生成，请稍后再导出')
        if project_has_active_video_generation(project_id):
            raise ProjectMediaImportActive('项目仍有视频正在生成，请稍后再导出')
        if project_has_active_local_edit(project_id):
            raise ProjectMediaImportActive('项目仍有局部编辑正在执行，请稍后再导出')
        if project_has_active_conversation(project_id):
            raise ProjectMediaImportActive('项目仍有对话任务待完成或待恢复，请稍后再导出')
        with PROJECT_LIBRARY_SWITCH_LOCK:
            store = _app_main.FIREFLY_PROJECT_STORE
        return store.export_fly_to(project_id, path)

def duplicate_project_snapshot(project_id: str):
    with project_lifecycle_lock(project_id):
        if project_has_active_media_import(project_id):
            raise ProjectMediaImportActive('项目仍有媒体正在导入，请稍后再复制')
        if project_has_active_image_generation(project_id):
            raise ProjectMediaImportActive('项目仍有图片正在生成，请稍后再复制')
        if project_has_active_video_generation(project_id):
            raise ProjectMediaImportActive('项目仍有视频正在生成，请稍后再复制')
        if project_has_active_local_edit(project_id):
            raise ProjectMediaImportActive('项目仍有局部编辑正在执行，请稍后再复制')
        if project_has_active_conversation(project_id):
            raise ProjectMediaImportActive('项目仍有对话任务待完成或待恢复，请稍后再复制')
        if project_has_active_agent_task(project_id):
            raise ProjectMediaImportActive('项目仍有 Agent 任务正在执行，请稍后再复制')
        with PROJECT_LIBRARY_SWITCH_LOCK:
            store = _app_main.FIREFLY_PROJECT_STORE
        return store.duplicate_project(project_id)

def _damaged_project_has_active_work(store: ProjectStore, project_id: str, *, trashed: bool = False) -> bool:
    # Inspect recoverable sidecars without repairing or pruning the damaged directory.
    with PROJECT_CONVERSATION_TASKS_LOCK:
        if any(key[0] == project_id and not handle.done() for key, handle in PROJECT_CONVERSATION_TASKS.items()):
            return True
    with PROJECT_AGENT_TASKS_LOCK:
        if any(task.get('project_id') == project_id and task.get('status') in {'queued', 'running'}
               for task in PROJECT_AGENT_TASKS.values()):
            return True
    with store._lock:
        parent = store.project_trash_root if trashed else store.root
        directory = store._lifecycle_directory(parent, project_id)
        sidecars = store._safe_project_path(directory, '.conversation-tasks')
        if sidecars.exists() and (not sidecars.is_dir() or any(sidecars.iterdir())):
            return True
        snapshots = [] if trashed else [store._canvases.get(project_id)]
        canvas_path = store._safe_project_path(directory, 'canvas.json')
        try:
            snapshots.append(json.loads(canvas_path.read_text(encoding='utf-8')))
        except (FileNotFoundError, ValueError):
            pass  # Without a readable canvas, a recoverable sidecar still blocks the lifecycle action.
        for snapshot in snapshots:
            if not isinstance(snapshot, dict):
                continue
            if canvas_has_pending_conversation(snapshot):
                return True
            if any(isinstance(node, dict) and node.get('type') == NODE_TYPE_TASK
                   and node.get('status') in {'queued', 'running'} for node in snapshot.get('nodes') or []):
                return True
    return False


def project_lifecycle_store_call(method_name: str, project_id: str, *, block_active_import: bool=False, capture_store: bool=False):
    with project_lifecycle_lock(project_id):
        with PROJECT_LIBRARY_SWITCH_LOCK:
            store = _app_main.FIREFLY_PROJECT_STORE
        trashed = method_name == 'purge_trashed_project'
        damaged = block_active_import and store.project_metadata_missing(project_id, trashed=trashed)
        if block_active_import and project_has_active_media_import(project_id):
            raise ProjectMediaImportActive('项目仍有媒体正在导入，请等待完成后再删除')
        if block_active_import and project_has_active_image_generation(project_id):
            raise ProjectMediaImportActive('项目仍有图片正在生成，请等待完成后再删除')
        if block_active_import and project_has_active_video_generation(project_id):
            raise ProjectMediaImportActive('项目仍有视频正在生成，请等待完成后再删除')
        if block_active_import and project_has_active_local_edit(project_id):
            raise ProjectMediaImportActive('项目仍有局部编辑正在执行，请等待完成后再删除')
        if block_active_import and damaged:
            if _damaged_project_has_active_work(store, project_id, trashed=trashed):
                raise ProjectMediaImportActive('缺失元数据的项目仍有任务待完成或待恢复，未移动或删除项目')
        if block_active_import and not damaged:
            if project_has_active_conversation(project_id, trashed=trashed):
                raise ProjectMediaImportActive('项目仍有对话任务待完成或待恢复，不能删除')
        if block_active_import and not damaged and project_has_active_agent_task(project_id):
            raise ProjectMediaImportActive('项目仍有 Agent 任务正在执行，请等待完成后再删除')
        with PROJECT_LIBRARY_SWITCH_LOCK:
            if _app_main.FIREFLY_PROJECT_STORE is not store:
                raise ProjectStoreError('项目库已切换，未移动或删除项目')
            result = getattr(store, method_name)(project_id)
        # #485: Retire the store performing the move, not a later library selection.
        return (store, result) if capture_store else result

def project_has_active_photoshop_round_trip(project_id: str) -> bool:
    now = _app_main.now_ms()
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        return any(
            str(record.get('project_id') or '') == str(project_id)
            and record.get('state') in {'pending', 'processing'}
            and (
                record.get('state') == 'processing'
                or now < int(record.get('expires_at_ms') or 0)
            )
            for record in PHOTOSHOP_ROUND_TRIP_REQUESTS.values()
            if isinstance(record, dict)
        )


def project_has_active_export(project_id: str) -> bool:
    with PROJECT_EXPORTS_LOCK:
        return int(PROJECT_ACTIVE_EXPORTS.get(str(project_id), 0)) > 0


def _begin_project_export(project_id: str) -> None:
    with project_owner_admission(project_id):
        with PROJECT_EXPORTS_LOCK:
            key = str(project_id)
            PROJECT_ACTIVE_EXPORTS[key] = int(PROJECT_ACTIVE_EXPORTS.get(key, 0)) + 1


def _finish_project_export(project_id: str, path: str = '') -> None:
    if path:
        Path(path).unlink(missing_ok=True)
    with PROJECT_EXPORTS_LOCK:
        key = str(project_id)
        remaining = int(PROJECT_ACTIVE_EXPORTS.get(key, 0)) - 1
        if remaining > 0:
            PROJECT_ACTIVE_EXPORTS[key] = remaining
        else:
            PROJECT_ACTIVE_EXPORTS.pop(key, None)


class ProjectCleanupConfirmationInvalid(RuntimeError):
    pass


def _assert_cleanup_owners_clear(project_id: str, *, action: str) -> None:
    """Fail closed while any runtime owner can still touch this project."""
    if project_has_active_export(project_id):
        raise ProjectMediaImportActive(f'项目正在导出，不能{action}永久清理')
    if project_has_open_session(project_id):
        raise ProjectMediaImportActive(f'项目仍在打开，不能{action}永久清理')
    if project_has_active_download(project_id):
        raise ProjectMediaImportActive(f'项目媒体正在下载，不能{action}永久清理')
    if project_has_active_media_import(project_id):
        raise ProjectMediaImportActive(f'项目仍有媒体正在导入，不能{action}永久清理')
    if project_has_active_image_generation(project_id):
        raise ProjectMediaImportActive(f'项目仍有图片正在生成，不能{action}永久清理')
    if project_has_active_video_generation(project_id):
        raise ProjectMediaImportActive(f'项目仍有视频正在生成，不能{action}永久清理')
    if project_has_active_local_edit(project_id):
        raise ProjectMediaImportActive(f'项目仍有局部编辑正在执行，不能{action}永久清理')
    if project_has_pending_generation_handoff(project_id):
        raise ProjectMediaImportActive(f'项目仍有生成媒体待处理，不能{action}永久清理')
    if project_has_cleanup_blocking_conversation(project_id):
        raise ProjectMediaImportActive(f'项目仍有对话任务待完成或待恢复，不能{action}永久清理')
    if project_has_active_agent_task(project_id):
        raise ProjectMediaImportActive(f'项目仍有 Agent 任务正在执行，不能{action}永久清理')
    if project_has_active_photoshop_round_trip(project_id):
        raise ProjectMediaImportActive(f'项目仍有 Photoshop 往返待完成，不能{action}永久清理')


def preview_project_cleanup_snapshot(project_id: str) -> Dict[str, Any]:
    _assert_cleanup_owners_clear(project_id, action='预览')
    with project_lifecycle_lock(project_id):
        _assert_cleanup_owners_clear(project_id, action='预览')
        with PROJECT_LIBRARY_SWITCH_LOCK:
            store = _app_main.FIREFLY_PROJECT_STORE
        if store is None:
            raise ProjectStoreError('项目库不可用')
        preview = store.preview_project_cleanup(project_id)
        _assert_cleanup_owners_clear(project_id, action='预览')
        return preview


def execute_project_cleanup_snapshot(project_id: str, confirmation: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a bound confirmation, then permanently delete its exact candidates."""
    if not isinstance(confirmation, dict):
        raise ProjectCleanupConfirmationInvalid('永久清理确认必须是对象')
    allowed_fields = {'revision', 'ownership_proof', 'candidate_asset_ids'}
    if set(confirmation) - allowed_fields:
        raise ProjectCleanupConfirmationInvalid('永久清理确认包含未知字段')
    revision = confirmation.get('revision')
    ownership_proof = confirmation.get('ownership_proof')
    candidate_asset_ids = confirmation.get('candidate_asset_ids')
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise ProjectCleanupConfirmationInvalid('永久清理确认包含无效版本')
    if not isinstance(ownership_proof, str) or not re.fullmatch(r'[0-9a-f]{64}', ownership_proof):
        raise ProjectCleanupConfirmationInvalid('永久清理确认包含无效所有权证明')
    if not isinstance(candidate_asset_ids, list) or any(
        not isinstance(item, str) or not re.fullmatch(r'[0-9a-f]{64}', item)
        for item in candidate_asset_ids
    ):
        raise ProjectCleanupConfirmationInvalid('永久清理确认包含无效候选')
    _assert_cleanup_owners_clear(project_id, action='执行')
    with project_cleanup_lease(project_id):
        _assert_cleanup_owners_clear(project_id, action='执行')
        with PROJECT_LIBRARY_SWITCH_LOCK:
            store = _app_main.FIREFLY_PROJECT_STORE
        if store is None:
            raise ProjectStoreError('项目库不可用')
        return store.execute_project_cleanup(
            project_id,
            revision=revision,
            ownership_proof=ownership_proof,
            candidate_asset_ids=candidate_asset_ids,
        )

@router.get('/api/project-library/{project_id}/cleanup-preview')
async def preview_firefly_project_cleanup(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        preview = await asyncio.to_thread(preview_project_cleanup_snapshot, project_id)
    except ProjectMediaImportActive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
    for candidate in preview.get('candidates') or []:
        if isinstance(candidate, dict):
            candidate['thumbnail_url'] = base + urllib.parse.quote(
                str(candidate.get('asset_id') or ''),
                safe='',
            )
    return {'preview': preview}

@router.post('/api/project-library/{project_id}/cleanup-execute')
async def execute_firefly_project_cleanup(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        confirmation = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail='永久清理确认格式无效')
    if not isinstance(confirmation, dict):
        raise HTTPException(status_code=400, detail='永久清理确认必须是对象')
    try:
        result = await asyncio.to_thread(execute_project_cleanup_snapshot, project_id, confirmation)
    except ProjectCleanupConfirmationInvalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CleanupDrift as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ProjectMediaImportActive, ProjectCleanupActive) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'result': result}

@router.post('/api/project-library/{project_id}/duplicate')
async def duplicate_firefly_project(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        project = await asyncio.to_thread(duplicate_project_snapshot, project_id)
    except ProjectMediaImportActive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'project': project}

@router.get('/api/project-library/{project_id}/export')
async def export_firefly_project(project_id: str, request: Request):
    ensure_same_origin_request(request)
    descriptor, path = tempfile.mkstemp(prefix='firefly-export-', suffix='.fly')
    os.close(descriptor)
    try:
        _begin_project_export(project_id)
        exported = await asyncio.to_thread(export_project_package, project_id, path)
    except (ProjectMediaImportActive, ProjectCleanupActive) as exc:
        _finish_project_export(project_id, path)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProjectNotFound as exc:
        _finish_project_export(project_id, path)
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectDocumentUnavailable:
        _finish_project_export(project_id, path)
        raise
    except (ProjectStoreError, OSError) as exc:
        _finish_project_export(project_id, path)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    filename = f"{str(exported.get('project_name') or 'firefly-project')[:60]}.fly"
    return FileResponse(
        path,
        media_type='application/zip',
        filename=filename,
        background=BackgroundTask(_finish_project_export, project_id, path),
    )

@router.get('/api/project-library/trash')
async def list_project_trash(request: Request):
    ensure_same_origin_request(request)
    return {'projects': await asyncio.to_thread(_app_main.project_store_call, 'list_trashed_projects', include_cover=True)}


async def _serve_project_cover(request: Request, project_id: str, asset_id: str, *, trashed: bool):
    ensure_same_origin_request(request)
    # Decode only on the image request, never under the global library-switch lock.
    store = _app_main.FIREFLY_PROJECT_STORE
    try:
        image = await asyncio.to_thread(store.read_project_cover, project_id, asset_id, trashed=trashed)
    except ProjectStoreError as exc:
        raise HTTPException(status_code=404, detail='项目封面不可用') from exc
    if _app_main.FIREFLY_PROJECT_STORE is not store:
        raise HTTPException(status_code=404, detail='项目封面不可用')
    media_type = sniff_media_type(image)
    headers = media_response_headers(media_type, f'{asset_id}.webp', inline=True)
    return Response(image, media_type=media_type, headers={**headers, 'Cache-Control': 'private, no-cache'})


@router.get('/api/project-library/{project_id}/cover/{asset_id}')
async def get_live_project_cover(request: Request, project_id: str, asset_id: str):
    return await _serve_project_cover(request, project_id, asset_id, trashed=False)


@router.get('/api/project-library/trash/{project_id}/cover/{asset_id}')
async def get_trashed_project_cover(request: Request, project_id: str, asset_id: str):
    return await _serve_project_cover(request, project_id, asset_id, trashed=True)


@router.post('/api/project-library/trash/{project_id}/restore')
async def restore_trashed_project(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        project = await asyncio.to_thread(project_lifecycle_store_call, 'restore_project', project_id)
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail='无法恢复项目，未覆盖现有目录') from exc
    return {'project': project}

@router.delete('/api/project-library/trash/{project_id}')
async def purge_trashed_project(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        # #387：先停宿主再动盘——旧顺序（store 移目录后才 cleanup）给了运行中
        # 会话在移走后的 live 路径重建 agent-events/ 的窗口，导致残留/反复 409。
        await agent_host_manager.cleanup_project(project_id)
        result = await asyncio.to_thread(project_lifecycle_store_call, 'purge_trashed_project', project_id, block_active_import=True)
    except ProjectMediaImportActive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=409, detail='无法完成永久删除，请检查回收站后重试') from exc
    return result

@router.delete('/api/project-library/{project_id}')
async def trash_firefly_project(project_id: str, request: Request):
    ensure_same_origin_request(request)
    try:
        # #387：先停宿主再移目录，避免会话在旧 live 路径重建 agent-events/。
        await agent_host_manager.cleanup_project(project_id)
        store, result = await asyncio.to_thread(project_lifecycle_store_call, 'trash_project', project_id, block_active_import=True, capture_store=True)
    except ProjectMediaImportActive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=409, detail='无法将项目移入回收站') from exc
    await invalidate_project(store, project_id)
    return result

@router.get('/api/project-library/{project_id}/media/unused')
async def list_project_media_unused(project_id: str):
    """检测项目内未被任何画布节点/历史引用的媒体资源（issue #56）。

    引用规则与删除清理（_collect_asset_ids）和自动清理
    （delete_media_if_unreferenced）一致；回收区（trash）内的
    资源本就不在媒体索引中，不会被列出。
    """
    try:
        assert_project_owner_admissible(project_id)
        def build_unused() -> List[Dict[str, Any]]:
            project_data = _app_main.project_store_call('open_project', project_id) or {}
            referenced = ProjectStore._collect_asset_ids(project_data)
            items = []
            for record in _app_main.project_store_call('list_media', project_id) or []:
                asset_id = str(record.get('asset_id') or '').strip()
                if not asset_id or asset_id in referenced:
                    continue
                items.append({
                    'asset_id': asset_id,
                    'name': str(record.get('name') or record.get('filename') or ''),
                    'kind': str(record.get('kind') or ''),
                    'mime_type': str(record.get('mime_type') or ''),
                    'size': record.get('size'),
                    'created_at': record.get('created_at'),
                })
            return items
        return {'items': await asyncio.to_thread(build_unused)}
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

class ProjectMediaArchiveRequest(BaseModel):
    reason: str = Field(default='node-delete', max_length=64)

@router.post('/api/project-library/{project_id}/media/{asset_id}/archive')
async def archive_project_media_asset(project_id: str, asset_id: str, payload: ProjectMediaArchiveRequest):
    """级联归档（issue #74 / D1）：节点/单图删除后，无引用的媒体移入回收区（7 天可恢复）。

    仍被画布节点或历史记录引用 → 409（前端保留在库并继续）；项目不存在 → 404。
    """
    try:
        assert_project_owner_admissible(project_id)
        await asyncio.to_thread(
            _app_main.project_store_call,
            'archive_unreferenced_media',
            project_id,
            asset_id,
            reason=str(payload.reason or 'node-delete')[:64] or 'node-delete',
        )
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await manager.broadcast_canvas_updated(project_id, int(_app_main.now_ms()))
    return {'ok': True, 'archived': asset_id}

_IMAGE_TOOL_ASSET_ID = re.compile(r'[A-Za-z0-9._-]{1,200}')
_IMAGE_TOOL_JSON_BYTES = 16 * 1024


class _ImageToolBodyTooLarge(MultiPartException):
    pass


def _require_image_tool_origin(request: Request) -> None:
    origins = request.headers.getlist('origin')
    referers = request.headers.getlist('referer')
    expected = f"{request.url.scheme}://{request.headers.get('host', '')}".lower()
    if len(origins) > 1 or len(referers) > 1 or (origins and origins[0].lower() != expected):
        raise HTTPException(403, detail=SAME_ORIGIN_DETAIL)
    ensure_same_origin_request(request)


async def _image_tool_body(request: Request, limit: int):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise _ImageToolBodyTooLarge
        yield chunk


def _valid_image_tool_asset_id(value) -> bool:
    return isinstance(value, str) and value not in {'.', '..'} and _IMAGE_TOOL_ASSET_ID.fullmatch(value) is not None


def _image_tool_media(project_id, asset_ids, *, direction='', pixels=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', project_id):
        raise HTTPException(404, detail='项目不存在')
    try:
        with project_lifecycle_lock(project_id), PROJECT_LIBRARY_SWITCH_LOCK:
            assert_project_owner_admissible(project_id)
            store = _app_main.FIREFLY_PROJECT_STORE
            sources = store.image_tool_sources(project_id, asset_ids)
        with tempfile.TemporaryDirectory(prefix='firefly-image-tool-') as temp:
            staged = []
            total = 0
            for index, (_, source, size, _, _, name, _) in enumerate(sources):
                if size > MAX_IMAGE_BYTES:
                    raise ImageToolError(413, 'image_too_large', '源图片超过 64 MiB 限制')
                path = Path(temp) / str(index)
                suffix, mime = render_image(Path(source), path, direction=direction, pixels=pixels)
                total += path.stat().st_size
                if total > MAX_BATCH_BYTES:
                    raise ImageToolError(413, 'image_batch_too_large', '批量编码结果超过 256 MiB 限制')
                stem = Path(str(name or 'image')).stem or 'image'
                label = '镜像' if pixels is None else '调色'
                staged.append((path, f'{stem}-{label}{suffix}', mime))
            # The library or its owned sources can change during encoding. Recheck
            # under the write locks before publishing any result; the browser owns canvas edits.
            with project_lifecycle_lock(project_id), PROJECT_LIBRARY_SWITCH_LOCK:
                assert_project_owner_admissible(project_id)
                if store is not _app_main.FIREFLY_PROJECT_STORE:
                    raise ImageToolError(409, 'project_library_changed', '项目库已切换，请重试')
                records = store.archive_image_tool_outputs(project_id, sources, staged)
    except ImageToolError as exc:
        raise HTTPException(exc.status, detail=exc.detail) from exc
    except (ProjectNotFound, FileNotFoundError) as exc:
        raise HTTPException(404, detail='项目或源图片不存在') from exc
    except ProjectImageReferenceError as exc:
        raise HTTPException(415, detail={'code': 'unsupported_media_kind', 'message': '源媒体不是项目图片'}) from exc
    except (ProjectStoreError, ProjectCleanupActive) as exc:
        raise HTTPException(409, detail={'code': 'project_media_conflict', 'message': '项目媒体当前不可用，请重新打开项目后重试'}) from exc
    except OSError as exc:
        logger.exception('Project image tool failed for %s', project_id)
        raise HTTPException(500, detail='项目图片编码或归档失败') from exc
    files = {}
    for source, record in zip(sources, records):
        asset_id = record['asset_id']
        files[source[0]] = {
            'source_asset_id': source[0], 'asset_id': asset_id, 'name': record['name'], 'kind': 'image',
            'mime_type': record['mime_type'], 'size': record['size'],
            'url': f'/api/project-library/{project_id}/media/{asset_id}',
        }
    return [files[source_id] for source_id in asset_ids]


@router.post('/api/project-library/{project_id}/image-tools/flip')
async def flip_project_images(project_id: str, request: Request):
    _require_image_tool_origin(request)
    if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, detail='请求必须为 JSON')
    try:
        payload = json.loads(b''.join([chunk async for chunk in _image_tool_body(request, _IMAGE_TOOL_JSON_BYTES)]))
    except _ImageToolBodyTooLarge as exc:
        raise HTTPException(413, detail='镜像请求过大') from exc
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(422, detail='镜像请求不是有效 JSON') from exc
    if not isinstance(payload, dict) or set(payload) != {'direction', 'asset_ids'}:
        raise HTTPException(422, detail='镜像请求只接受 direction 和 asset_ids')
    direction, asset_ids = payload['direction'], payload['asset_ids']
    if (direction not in FLIP_DIRECTIONS or not isinstance(asset_ids, list)
            or not 1 <= len(asset_ids) <= 32 or not all(map(_valid_image_tool_asset_id, asset_ids))):
        raise HTTPException(422, detail='镜像方向必须有效，且必须提供 1–32 个项目图片标识')
    files = await run_in_threadpool(_image_tool_media, project_id, asset_ids, direction=direction)
    return {'files': files}


@router.post('/api/project-library/{project_id}/image-tools/color-encode')
async def encode_project_image_colors(project_id: str, request: Request):
    _require_image_tool_origin(request)
    if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'multipart/form-data':
        raise HTTPException(415, detail='请求必须为 multipart/form-data')
    try:
        parser = MultiPartParser(request.headers, _image_tool_body(request, MAX_IMAGE_BYTES + _IMAGE_TOOL_JSON_BYTES),
                                 max_files=1, max_fields=1, max_part_size=1024)
        form = await parser.parse()
    except _ImageToolBodyTooLarge as exc:
        raise HTTPException(413, detail='浏览器像素超过 64 MiB 限制') from exc
    except (MultiPartException, MultipartParseError) as exc:
        raise HTTPException(422, detail='调色 multipart 请求无效') from exc
    try:
        source, pixels = form.get('source_asset_id'), form.get('pixels')
        if set(form) != {'source_asset_id', 'pixels'} or not _valid_image_tool_asset_id(source) or not isinstance(pixels, StarletteUploadFile):
            raise HTTPException(422, detail='调色请求必须提供 source_asset_id 和 pixels 文件')
        if pixels.size > MAX_IMAGE_BYTES:
            raise HTTPException(413, detail='浏览器像素超过 64 MiB 限制')
        files = await run_in_threadpool(_image_tool_media, project_id, [source], pixels=pixels.file)
        return {'file': files[0]}
    finally:
        await form.close()


_LAYER_EXPORT_LOCK = Lock()
_LAYER_EXPORT_BUSY = '正在导出图层，请稍后重试'


class ProjectExportLayer(BaseModel, extra='forbid'):
    asset_id: str = Field(pattern=r'^[A-Za-z0-9._-]{1,200}$')
    name: str = Field(max_length=255)


class ProjectLayerExportRequest(BaseModel, extra='forbid'):
    group_node_id: str = Field(min_length=1, max_length=200)
    layers: list[ProjectExportLayer] = Field(min_length=1)
    filename: str = Field(default='layers.psd', max_length=255)


def _layer_export_sources(project_id: str, layers: list[ProjectExportLayer], stack: ExitStack):
    # 固定同一个项目库，直接调用 store；project_store_call 会重入不可重入的切库锁。
    with project_lifecycle_lock(project_id), PROJECT_LIBRARY_SWITCH_LOCK:
        store = _app_main.FIREFLY_PROJECT_STORE
        asset_ids = dict.fromkeys(item.asset_id for item in layers)
        # media_record 会打开项目，须先排除会触发整项目回放的未完成原图事务。
        store.image_tool_sources(project_id, asset_ids)
        files = {}
        for asset_id in asset_ids:
            media = store.media_record(project_id, asset_id)
            if media.get('kind') != 'image':
                raise ProjectImageReferenceError('图层必须是项目图片')
            files[asset_id] = stack.enter_context(open(media['path'], 'rb'))
    return files


def _render_project_psd(project_id: str, payload: ProjectLayerExportRequest) -> bytes:
    # 未安装 PSD 依赖的环境也必须能启动主应用，且首次导入不能阻塞事件循环。
    try:
        from app.services.layer_export import ExportLayer, MAX_LAYERS, MAX_TOTAL_PIXELS, build_layered_psd
    except ImportError as exc:
        raise HTTPException(503, detail='无法加载 PSD 导出组件 psd-tools，请运行「安装依赖.bat」或改用 PNG 图层包') from exc

    if len(payload.layers) > MAX_LAYERS:
        raise HTTPException(413, detail=f'PSD 最多支持 {MAX_LAYERS} 个图层')
    with ExitStack() as stack:
        files = _layer_export_sources(project_id, payload.layers, stack)
        images = {}
        try:
            for asset_id, source in files.items():
                image = Image.open(source)
                stack.callback(image.close)
                images[asset_id] = image
            # 同一素材可多次入栈；像素预算按图层计，全部通过才允许解码任何一张。
            ordered = [images[item.asset_id] for item in payload.layers]
            if sum(image.width * image.height for image in ordered) > MAX_TOTAL_PIXELS:
                raise HTTPException(413, detail='图层总像素过大，请改用 PNG 图层包')
            if max(ordered[0].size) > 30000:
                raise HTTPException(413, detail='PSD 画布单边不能超过 30000 像素')
            for asset_id, image in images.items():
                ImageOps.exif_transpose(image, in_place=True)
                if image.mode != 'RGBA':
                    images[asset_id] = image.convert('RGBA')
                    stack.callback(images[asset_id].close)
                    image.close()
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise HTTPException(413, detail='图层像素过大，请改用 PNG 图层包') from exc
        except (OSError, ValueError, SyntaxError, EOFError) as exc:
            raise HTTPException(415, detail='图层图片无法解码') from exc

        width, height = images[payload.layers[0].asset_id].size
        layers = []
        for index, item in enumerate(payload.layers, 1):
            image = images[item.asset_id]
            layers.append(ExportLayer(
                name=item.name if item.name.strip() else f'图层 {index}', image=image,
                left=(width - image.width) // 2, top=(height - image.height) // 2,
            ))
        return build_layered_psd(layers, (width, height))


def _export_project_psd(project_id: str, payload: ProjectLayerExportRequest) -> bytes:
    # 请求取消不会停止 to_thread，互斥锁与项目导出登记必须由实际执行的线程持有和释放。
    if not _LAYER_EXPORT_LOCK.acquire(blocking=False):
        raise HTTPException(409, detail=_LAYER_EXPORT_BUSY)
    try:
        _begin_project_export(project_id)
        try:
            return _render_project_psd(project_id, payload)
        finally:
            _finish_project_export(project_id)
    except (ProjectNotFound, FileNotFoundError) as exc:
        raise HTTPException(404, detail='项目或图层媒体不存在') from exc
    except ProjectImageReferenceError as exc:
        raise HTTPException(415, detail='图层必须是项目图片') from exc
    except ProjectDocumentUnavailable:
        raise
    except (ProjectStoreError, ProjectCleanupActive) as exc:
        raise HTTPException(409, detail='项目媒体当前不可用，请重新打开项目后重试') from exc
    finally:
        _LAYER_EXPORT_LOCK.release()


@router.post('/api/project-library/{project_id}/layer-exports/psd')
async def export_project_psd(project_id: str, payload: ProjectLayerExportRequest, request: Request):
    _require_image_tool_origin(request)
    # 线程池已满时也要立即返回忙，不能排队等上一个导出结束。
    if _LAYER_EXPORT_LOCK.locked():
        raise HTTPException(409, detail=_LAYER_EXPORT_BUSY)
    content = await asyncio.to_thread(_export_project_psd, project_id, payload)
    filename = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', '_', payload.filename).strip() or 'layers.psd'
    if not filename.lower().endswith('.psd'):
        filename += '.psd'
    disposition = 'attachment; filename="layers.psd"; filename*=UTF-8\'\'' + urllib.parse.quote(filename, safe='')
    return Response(content, media_type='image/vnd.adobe.photoshop', headers={
        'Content-Disposition': disposition,
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'private, no-store',
    })


@router.get('/api/project-library/{project_id}/media/{asset_id}')
async def get_project_media(project_id: str, asset_id: str):
    def build_response() -> ProjectMediaFileResponse:
        with project_lifecycle_lock(project_id):
            record = _app_main.project_store_call('media_record', project_id, asset_id)
            return ProjectMediaFileResponse(
                record['path'],
                project_id=project_id,
                filename=record.get('name'),
            )

    try:
        assert_project_owner_admissible(project_id)
        return await asyncio.to_thread(build_response)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectDocumentUnavailable:
        raise
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProjectCleanupActive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.get('/api/project-library/{project_id}/media/{asset_id}/references')
async def get_project_media_references(project_id: str, asset_id: str):
    """列出直接引用该媒体资源的画布节点（与删除清理使用同一引用收集规则）。"""
    try:
        assert_project_owner_admissible(project_id)
        def build_references() -> List[Dict[str, Any]]:
            project_data = _app_main.project_store_call('open_project', project_id)
            if not project_data:
                return []
            canvas_data = project_data.get('canvas') or {}
            references = []
            seen = set()
            for node in canvas_data.get('nodes') or []:
                if asset_id not in ProjectStore._collect_asset_ids(node):
                    continue
                node_id = str(node.get('id') or '')
                if node_id in seen:
                    continue
                seen.add(node_id)
                references.append({
                    'node_id': node_id,
                    'node_type': str(node.get('type') or node.get('kind') or ''),
                    'node_title': str(node.get('title') or node.get('label') or ''),
                })
            return references
        return {'references': await asyncio.to_thread(build_references)}
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ProjectMediaDeleteRequest(BaseModel):
    """用户主动删除资源库媒体（硬删除 + 清理项目内直接引用，见 ADR 0015）。"""
    base_revision: int = Field(default=0, ge=0)

@router.delete('/api/project-library/{project_id}/media/{asset_id}')
async def delete_project_media(
    project_id: str,
    asset_id: str,
    payload: ProjectMediaDeleteRequest = ProjectMediaDeleteRequest(),
) -> JSONResponse:
    """删除项目媒体资源：硬删除文件并清理项目内全部直接引用。"""
    try:
        assert_project_owner_admissible(project_id)
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'delete_project_media_asset',
            project_id,
            asset_id,
            base_revision=int(payload.base_revision or 0),
        )
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProjectCleanupActive as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result.get('canvas') or {}
    await _app_main.manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return JSONResponse({'ok': True, 'canvas': canvas, 'deleted': result.get('deleted')})

@router.get('/api/project-library/{project_id}')
async def open_firefly_project(project_id: str):
    try:
        # Every client load and post-restart reopen passes here, so dead pendingTasks are reaped even when no tab polls them.
        reaped = await asyncio.to_thread(reap_orphan_project_image_pending, project_id)
        if reaped is not None:
            await manager.broadcast_canvas_updated(project_id, int(reaped.get('updated_at') or _app_main.now_ms()))
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id, with_proof=True)
        opened['canvas'].pop('_excel_import_receipts', None)
        _project_agent_video_canvas(opened['canvas'])
        for record in opened['canvas'].get('history') or []:
            if isinstance(record, dict):
                record.pop('video_poll', None)
        return opened
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectDocumentUnavailable:
        raise
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

def _photoshop_prune_requests_locked(now: Optional[int]=None) -> None:
    now_value = int(now if now is not None else _app_main.now_ms())
    changed_projects = set()
    for request_id, record in list(PHOTOSHOP_ROUND_TRIP_REQUESTS.items()):
        expires_at = int(record.get('expires_at_ms') or 0)
        if record.get('state') == 'pending' and now_value >= expires_at:
            record['state'] = 'expired'
            changed_projects.add(str(record.get('project_id') or ''))
        terminal_at = int(record.get('returned_at') or 0) * 1000 or expires_at
        if record.get('state') in {'returned', 'expired'} and now_value - terminal_at > PHOTOSHOP_ROUND_TRIP_RETENTION_MS:
            PHOTOSHOP_ROUND_TRIP_REQUESTS.pop(request_id, None)
            changed_projects.add(str(record.get('project_id') or ''))
    overflow = max(0, len(PHOTOSHOP_ROUND_TRIP_REQUESTS) - PHOTOSHOP_ROUND_TRIP_MAX_REQUESTS)
    if overflow > 0:
        terminal = sorted(((int(record.get('returned_at') or 0) * 1000 or int(record.get('expires_at_ms') or 0), request_id) for request_id, record in PHOTOSHOP_ROUND_TRIP_REQUESTS.items() if record.get('state') in {'returned', 'expired'}))
        for _, request_id in terminal[:overflow]:
            removed = PHOTOSHOP_ROUND_TRIP_REQUESTS.pop(request_id, None)
            if removed:
                changed_projects.add(str(removed.get('project_id') or ''))
    # issue #95：状态变化后同步落盘，避免重启后状态回退。
    for project_id in sorted(p for p in changed_projects if p):
        _app_main._photoshop_persist_table_locked(project_id)

def _photoshop_request_snapshot(request_id: str) -> Optional[Dict[str, Any]]:
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        _photoshop_prune_requests_locked()
        record = PHOTOSHOP_ROUND_TRIP_REQUESTS.get(str(request_id or ''))
        if not record:
            return None
        result = copy.deepcopy(record)
        if result.get('state') == 'pending' and _app_main.now_ms() >= int(result.get('expires_at_ms') or 0):
            record['state'] = 'expired'
            result['state'] = 'expired'
        if result.get('state') == 'processing':
            result['state'] = 'pending'
        result.pop('expires_at_ms', None)
        return result

def _photoshop_mark_returned(request_id: str, committed: Dict[str, Any]) -> Dict[str, Any]:
    """Publish the one-time result after durable project commit."""
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        current = PHOTOSHOP_ROUND_TRIP_REQUESTS.get(str(request_id or ''))
        if not current:
            raise _photoshop_protocol_error(404, 'REQUEST_NOT_FOUND', 'Photoshop 往返请求不存在')
        current.update({'state': 'returned', 'returned_at': _app_main.now_ms() // 1000, 'result_node_id': committed['result_node']['id'], 'result_media_id': committed['media']['asset_id']})
        # issue #95：终态落盘，重启后 PS 端重试会得到明确的 DUPLICATE_RETURN 而不是 404。
        _app_main._photoshop_persist_table_locked(str(current.get('project_id') or ''))
        return _photoshop_public_request(current)

@router.post('/api/project-library/{project_id}/photoshop/round-trips')
@router.post('/api/project-library/{project_id}/photoshop-round-trips')
async def create_photoshop_round_trip(project_id: str, payload: PhotoshopRoundTripCreateRequest, request: Request):
    _ensure_photoshop_loopback(request)
    try:
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        source = conversation_node_by_id(opened['canvas'], payload.source_node_id)
        if not source:
            raise _photoshop_protocol_error(404, 'SOURCE_NODE_NOT_FOUND', '来源节点不存在')
        source_assets = {str(image.get('asset_id') or '') for image in source.get('images') or [] if isinstance(image, dict) and image.get('asset_id')}
        if payload.source_media_id not in source_assets:
            raise _photoshop_protocol_error(409, 'SOURCE_NODE_MISMATCH', '来源媒体不属于来源节点')
        media = await asyncio.to_thread(_app_main.project_store_call, 'media_record', project_id, payload.source_media_id)
        if media.get('kind') != 'image':
            raise _photoshop_protocol_error(400, 'INVALID_IDENTIFIER', 'Photoshop 往返来源必须是图片')
        created_at_ms = _app_main.now_ms()
        request_id = uuid.uuid4().hex
        record = {'request_id': request_id, 'project_id': str(project_id), 'source_node_id': payload.source_node_id, 'source_media_id': payload.source_media_id, 'created_at': created_at_ms // 1000, 'expires_at': (created_at_ms + payload.ttl_seconds * 1000) // 1000, 'expires_at_ms': created_at_ms + payload.ttl_seconds * 1000, 'state': 'pending'}
        with project_owner_admission(project_id):
            with PHOTOSHOP_ROUND_TRIP_LOCK:
                _photoshop_prune_requests_locked(created_at_ms)
                PHOTOSHOP_ROUND_TRIP_REQUESTS[request_id] = copy.deepcopy(record)
                # issue #95：新建请求立即落盘，服务重启后 PS 端仍可继续取回/返回。
                _app_main._photoshop_persist_table_locked(project_id)
        await manager.broadcast_photoshop_round_trip(_photoshop_public_request(record))
        return _photoshop_public_request(record)
    except HTTPException:
        raise
    except ProjectCleanupActive as exc:
        raise _photoshop_protocol_error(409, 'PROJECT_CLEANUP_ACTIVE', str(exc)) from exc
    except ProjectNotFound as exc:
        raise _photoshop_protocol_error(404, 'PROJECT_NOT_FOUND', str(exc)) from exc
    except ProjectStoreError as exc:
        raise _photoshop_protocol_error(400, 'INVALID_IDENTIFIER', str(exc)) from exc

@router.get('/api/project-library/{project_id}/photoshop/round-trips/{request_id}')
@router.get('/api/project-library/{project_id}/photoshop-round-trips/{request_id}')
async def get_photoshop_round_trip(project_id: str, request_id: str, request: Request):
    _ensure_photoshop_loopback(request)
    record = _photoshop_request_snapshot(request_id)
    if record is None:
        raise _photoshop_protocol_error(404, 'REQUEST_NOT_FOUND', 'Photoshop 往返请求不存在')
    if str(record.get('project_id')) != str(project_id):
        raise _photoshop_protocol_error(409, 'PROJECT_MISMATCH', 'Photoshop 往返项目不匹配')
    return record

@router.get('/api/project-library/{project_id}/photoshop/round-trips/{request_id}/source')
@router.get('/api/project-library/{project_id}/photoshop-round-trips/{request_id}/source')
async def get_photoshop_round_trip_source(project_id: str, request_id: str, request: Request):
    _ensure_photoshop_loopback(request)
    record = _photoshop_request_snapshot(request_id)
    if record is None:
        raise _photoshop_protocol_error(404, 'REQUEST_NOT_FOUND', 'Photoshop 往返请求不存在')
    if str(record.get('project_id')) != str(project_id):
        raise _photoshop_protocol_error(409, 'PROJECT_MISMATCH', 'Photoshop 往返项目不匹配')
    if record.get('state') == 'expired':
        raise _photoshop_protocol_error(410, 'REQUEST_EXPIRED', 'Photoshop 往返请求已过期')
    try:
        media = await asyncio.to_thread(_app_main.project_store_call, 'media_record', project_id, record['source_media_id'])
        if Path(media['path']).stat().st_size > PHOTOSHOP_ROUND_TRIP_MAX_MEDIA_BYTES:
            raise _photoshop_protocol_error(413, 'MEDIA_TOO_LARGE', 'Photoshop 往返图片超过 128MB 限制')
        content = await asyncio.to_thread(Path(media['path']).read_bytes)
        actual_sha256 = hashlib.sha256(content).hexdigest()
        if media.get('sha256') and str(media.get('sha256')).lower() != actual_sha256:
            raise _photoshop_protocol_error(409, 'SOURCE_NODE_MISMATCH', '来源媒体校验失败')
        return {**{key: record[key] for key in ('project_id', 'source_node_id', 'source_media_id', 'request_id', 'created_at', 'expires_at')}, 'name': media.get('name') or media.get('filename') or record['source_media_id'], 'mime_type': media.get('mime_type') or 'image/png', 'sha256': actual_sha256, 'bytes_base64': base64.b64encode(content).decode('ascii')}
    except (ProjectNotFound, OSError) as exc:
        raise _photoshop_protocol_error(404, 'SOURCE_NODE_NOT_FOUND', str(exc)) from exc
    except ProjectStoreError as exc:
        raise _photoshop_protocol_error(400, 'INVALID_IDENTIFIER', str(exc)) from exc

@router.post('/api/project-library/{project_id}/photoshop/round-trips/{request_id}/return')
@router.post('/api/project-library/{project_id}/photoshop-round-trips/{request_id}/return')
async def return_photoshop_round_trip(project_id: str, request_id: str, payload: PhotoshopRoundTripReturnRequest, request: Request):
    _ensure_photoshop_loopback(request)
    now = _app_main.now_ms()
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        _photoshop_prune_requests_locked(now)
        record = PHOTOSHOP_ROUND_TRIP_REQUESTS.get(str(request_id or ''))
        if not record:
            raise _photoshop_protocol_error(404, 'REQUEST_NOT_FOUND', 'Photoshop 往返请求不存在')
        if str(record.get('project_id')) != str(project_id) or payload.project_id != str(project_id):
            raise _photoshop_protocol_error(409, 'PROJECT_MISMATCH', 'Photoshop 往返项目不匹配')
        if payload.request_id != request_id:
            raise _photoshop_protocol_error(409, 'REQUEST_CONFLICT', '返回请求标识不匹配')
        if payload.source_node_id != str(record.get('source_node_id')):
            raise _photoshop_protocol_error(409, 'SOURCE_NODE_MISMATCH', 'Photoshop 往返来源节点不匹配')
        if record.get('state') == 'returned' or record.get('state') == 'processing':
            raise _photoshop_protocol_error(409, 'DUPLICATE_RETURN', 'Photoshop 往返请求已经消费')
        if now >= int(record.get('expires_at_ms') or 0):
            record['state'] = 'expired'
            _app_main._photoshop_persist_table_locked(str(record.get('project_id') or ''))
            raise _photoshop_protocol_error(410, 'REQUEST_EXPIRED', 'Photoshop 往返请求已过期')
    name = _photoshop_validate_display_name(payload.name)
    mime_type = _photoshop_validate_media_type(payload.mime_type)
    expected_suffix = mimetypes.guess_extension(mime_type) or ''
    if expected_suffix and Path(name).suffix.lower() != expected_suffix.lower():
        name = f'{Path(name).stem}{expected_suffix}'
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        record = PHOTOSHOP_ROUND_TRIP_REQUESTS.get(str(request_id or ''))
        if not record:
            raise _photoshop_protocol_error(404, 'REQUEST_NOT_FOUND', 'Photoshop 往返请求不存在')
        if record.get('state') == 'returned' or record.get('state') == 'processing':
            raise _photoshop_protocol_error(409, 'DUPLICATE_RETURN', 'Photoshop 往返请求已经消费')
        if _app_main.now_ms() >= int(record.get('expires_at_ms') or 0):
            record['state'] = 'expired'
            _app_main._photoshop_persist_table_locked(str(record.get('project_id') or ''))
            raise _photoshop_protocol_error(410, 'REQUEST_EXPIRED', 'Photoshop 往返请求已过期')
        record['state'] = 'processing'
    encoded = str(payload.bytes_base64 or payload.data or '').strip()
    if not encoded:
        with PHOTOSHOP_ROUND_TRIP_LOCK:
            PHOTOSHOP_ROUND_TRIP_REQUESTS[request_id]['state'] = 'pending'
        raise _photoshop_protocol_error(422, 'EMPTY_MEDIA', '未提供返回媒体')
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError, base64.binascii.Error) as exc:
        with PHOTOSHOP_ROUND_TRIP_LOCK:
            PHOTOSHOP_ROUND_TRIP_REQUESTS[request_id]['state'] = 'pending'
        raise _photoshop_protocol_error(422, 'EMPTY_MEDIA', '返回媒体编码无效') from exc
    if not content:
        with PHOTOSHOP_ROUND_TRIP_LOCK:
            PHOTOSHOP_ROUND_TRIP_REQUESTS[request_id]['state'] = 'pending'
        raise _photoshop_protocol_error(422, 'EMPTY_MEDIA', '返回媒体为空')
    if len(content) > PHOTOSHOP_ROUND_TRIP_MAX_MEDIA_BYTES:
        with PHOTOSHOP_ROUND_TRIP_LOCK:
            PHOTOSHOP_ROUND_TRIP_REQUESTS[request_id]['state'] = 'pending'
        raise _photoshop_protocol_error(413, 'MEDIA_TOO_LARGE', 'Photoshop 返回图片超过 128MB 限制')
    declared = str(payload.sha256 or '').lower()
    if not re.fullmatch('[0-9a-f]{64}', declared) or hashlib.sha256(content).hexdigest() != declared:
        with PHOTOSHOP_ROUND_TRIP_LOCK:
            PHOTOSHOP_ROUND_TRIP_REQUESTS[request_id]['state'] = 'pending'
        raise _photoshop_protocol_error(422, 'MEDIA_HASH_MISMATCH', '返回媒体 SHA-256 校验失败')
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        current = PHOTOSHOP_ROUND_TRIP_REQUESTS.get(request_id)
        if not current or _app_main.now_ms() >= int(current.get('expires_at_ms') or 0):
            if current:
                current['state'] = 'expired'
                _app_main._photoshop_persist_table_locked(str(current.get('project_id') or ''))
            raise _photoshop_protocol_error(410, 'REQUEST_EXPIRED', 'Photoshop 往返请求已过期')
    commit_task = asyncio.create_task(asyncio.to_thread(_app_main.project_store_call, 'complete_photoshop_round_trip', project_id, str(record['source_node_id']), str(record['source_media_id']), request_id, content, name, mime_type))
    try:
        committed = await asyncio.shield(commit_task)
    except asyncio.CancelledError:
        try:
            committed = await asyncio.shield(commit_task)
        except asyncio.CancelledError:

            def reconcile_cancelled_commit(task):
                if task.cancelled():
                    _photoshop_reset_processing(request_id)
                    return
                try:
                    completed = task.result()
                    _photoshop_mark_returned(request_id, completed)
                    asyncio.create_task(manager.broadcast_canvas_updated(project_id, int(completed['canvas'].get('updated_at') or _app_main.now_ms())))
                except BaseException:
                    _photoshop_reset_processing(request_id)
            commit_task.add_done_callback(reconcile_cancelled_commit)
            raise
        except Exception:
            _photoshop_reset_processing(request_id)
            raise
        else:
            public_record = _photoshop_mark_returned(request_id, committed)
            await manager.broadcast_canvas_updated(project_id, int(committed['canvas'].get('updated_at') or _app_main.now_ms()))
            raise
    except ProjectNotFound as exc:
        _photoshop_reset_processing(request_id)
        raise _photoshop_protocol_error(404, 'SOURCE_NODE_NOT_FOUND', str(exc)) from exc
    except (ProjectStoreError, ValueError, TypeError) as exc:
        _photoshop_reset_processing(request_id)
        raise _photoshop_protocol_error(400, 'INVALID_IDENTIFIER', str(exc)) from exc
    except Exception as exc:
        _photoshop_reset_processing(request_id)
        raise _photoshop_protocol_error(500, 'ROUND_TRIP_FAILED', 'Photoshop 返回暂未写入项目') from exc
    public_record = _photoshop_mark_returned(request_id, committed)
    await manager.broadcast_canvas_updated(project_id, int(committed['canvas'].get('updated_at') or _app_main.now_ms()))
    return {**public_record, 'media': committed['media'], 'result_node': committed['result_node'], 'edge': committed['edge'], 'canvas': committed['canvas']}

def _conversation_original_outboxes(outboxes: Any, request_id: str) -> List[Dict[str, Any]]:
    originals = []
    for entry in outboxes or []:
        if not isinstance(entry, dict) or entry.get('kind') != 'conversation':
            continue
        payload = entry.get('payload')
        if not isinstance(payload, dict) or payload.get('requestId') != request_id:
            continue
        version = payload.get('conversationProtocol')
        if not isinstance(version, bool) and version == 1:
            originals.append(payload)
    return originals


def _flush_conversation_receipt(project_id: str, node_id: str, request_id: str, user_message_id: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Even an in-memory existing receipt must cross the durable save boundary."""
    _app_main.project_store_call('flush', project_id)
    canvas = _app_main.project_store_call('open_project', project_id)['canvas']
    snapshot = conversation_task_snapshot(canvas, node_id, request_id)
    if not snapshot or str(snapshot['message'].get('id') or '') != user_message_id:
        raise agent_error(409, 'CANVAS_CONFLICT', '保存后无法确认原对话回执', '查询原请求回执，不要更换请求标识。')
    return canvas, snapshot

async def persist_project_conversation_pending(project_id: str, node_id: str, user_message: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Reconcile a saved receipt and its same-key leftovers without admitting work."""
    request_id = str(user_message.get('request_id') or '')
    def same_request(entry):
        return isinstance(entry, dict) and entry.get('kind') == 'conversation' and isinstance(entry.get('payload'), dict) and entry['payload'].get('requestId') == request_id

    def same_local_message(item):
        return isinstance(item, dict) and item.get('role') == 'user' and not is_registered_conversation_user_message(item) and str(item.get('request_id') or '') == request_id

    def persist_once():
        with project_lifecycle_lock(str(project_id)):
            opened = _app_main.project_store_call('open_project', project_id)
            current_canvas = opened['canvas']
            conversation = conversation_node_by_id(current_canvas, node_id)
            if not isinstance(conversation, dict) or conversation.get('type') != NODE_TYPE_CONVERSATION:
                raise HTTPException(status_code=400, detail='目标节点不是对话节点')
            existing = conversation_task_snapshot(current_canvas, node_id, request_id)
            outboxes = conversation.get('pendingActionResumes') or []
            originals = _conversation_original_outboxes(outboxes, request_id)
            for original in originals:
                if original.get('projectId') != project_id or original.get('nodeId') != node_id or original.get('text') != user_message.get('text') or type(original.get('humanIntent')) is not bool or original['humanIntent'] != user_message.get('user_edit', False):
                    raise agent_error(400, 'INVALID_ARGUMENT', '对话请求与原始待发意图不一致', '沿用原请求的文本、定位和人工标志。')
            if not existing:
                raise agent_error(409, 'CANVAS_CONFLICT', '原对话回执已变更', '刷新并查询原请求，不要从状态查询重新登记消息。')
            receipt = existing['message']
            if 'user_edit' in receipt and (receipt.get('text') != user_message.get('text') or receipt['user_edit'] != user_message.get('user_edit', False)):
                raise agent_error(400, 'INVALID_ARGUMENT', '对话请求标识已用于不同的文本或人工标志', '使用原请求的文本和人工标志查询回执。')
            if any(same_request(entry) for entry in outboxes) or any(same_local_message(item) for item in conversation.get('messages') or []):
                cleaned = copy.deepcopy(conversation)
                cleaned['messages'] = [item for item in cleaned.get('messages') or [] if not same_local_message(item)]
                if any(same_request(entry) for entry in outboxes):
                    cleaned['pendingActionResumes'] = [copy.deepcopy(entry) for entry in outboxes if not same_request(entry)]
                _app_main.project_store_call('apply_mutations', project_id, [{'op': 'upsert_node', 'node': cleaned}], base_revision=int(current_canvas.get('revision') or 0))
            return _flush_conversation_receipt(project_id, node_id, request_id, str(receipt.get('id') or ''))

    for _attempt in range(8):
        try:
            return await asyncio.to_thread(persist_once)
        except RevisionConflict:
            continue
    raise agent_error(409, 'CANVAS_CONFLICT', '项目持续被修改，对话任务尚未登记', '刷新画布并查询原请求回执，保留原待发意图和请求标识。')

async def finalize_visible_project_conversation_terminal(project_id: str, node_id: str, request_id: str) -> None:
    """Make terminal API visibility include all recovery-state cleanup."""
    forget_project_conversation_task(project_id, node_id, request_id)
    forget_project_conversation_ready_result(project_id, node_id, request_id)
    await asyncio.to_thread(_app_main.forget_project_conversation_durable, project_id, node_id, request_id)

@router.post('/api/project-library/{project_id}/conversation/{node_id}/messages')
async def reject_retired_conversation_post(project_id: str, node_id: str):
    raise agent_error(410, 'CONVERSATION_NODE_RETIRED', '对话节点已停用', '请在画布工具栏打开对话面板。')


@router.get('/api/project-library/{project_id}/conversation/{node_id}/messages/{request_id}')
async def get_project_conversation_message_task(request: Request, project_id: str, node_id: str, request_id: str):
    # #342：状态 GET 会 schedule_project_conversation_task(recover_fifo=True) 启动 LLM
    # 生成任务或清理持久化终态，属副作用 GET，要求显式同源头（Origin/Referer）。
    ensure_same_origin_request(request)
    clean_request_id = str(request_id or '').strip()
    try:
        opened = await asyncio.to_thread(_app_main.project_store_call, 'open_project', project_id)
        snapshot = conversation_task_snapshot(opened['canvas'], node_id, clean_request_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail='对话任务不存在')
        # Recovery may encounter a legacy receipt beside a saved local bubble or
        # outbox. Consume only those same-key leftovers through the existing CAS;
        # this existing-receipt path never allocates time or retrofits a flag.
        receipt = copy.deepcopy(snapshot['message'])
        conversation = conversation_node_by_id(opened['canvas'], node_id)
        originals = _conversation_original_outboxes(conversation.get('pendingActionResumes'), clean_request_id)
        if 'user_edit' not in receipt:
            receipt['user_edit'] = originals[0].get('humanIntent', False) if originals else False
        saved_canvas, snapshot = await persist_project_conversation_pending(project_id, node_id, receipt)
        if snapshot['status'] == 'pending':
            schedule_project_conversation_task(project_id, node_id, clean_request_id, recover_fifo=True)
        else:
            await finalize_visible_project_conversation_terminal(project_id, node_id, clean_request_id)
        return conversation_task_response(saved_canvas, snapshot)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.patch('/api/project-library/{project_id}/canvas')
async def mutate_firefly_canvas(project_id: str, payload: CanvasMutationBatch):
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call, 'apply_mutations', project_id, payload.mutations,
            base_revision=payload.base_revision, force_empty=bool(payload.force_empty),
            **({'base_epoch': payload.base_epoch} if payload.base_epoch is not None else {}),
        )
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidMutation as exc:
        # #732: even the operation name and exception text can contain client data.
        known = {'upsert_node', 'remove_node', 'upsert_edge', 'remove_edge', 'set_viewport', 'set_canvas_meta'}
        ops = set()
        for mutation in payload.mutations:
            op = mutation.get('op')
            ops.add(op if isinstance(op, str) and op in known else 'unknown')
        logger.warning('Canvas PATCH 400 error=%s ops=%s count=%d',
                       'missing_media' if isinstance(exc, MissingMutationMedia) else 'invalid_mutation',
                       ','.join(sorted(ops)), len(payload.mutations))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RevisionConflict as exc:
        # Recovery receipts stay server-owned even when the browser rebases its history.
        canvas = copy.deepcopy(exc.canvas)
        _project_agent_video_canvas(canvas)
        if isinstance(history := canvas.get('history'), list):
            canvas['history'] = [
                {key: value for key, value in record.items() if key not in {'video_poll', 'image_poll'}}
                if isinstance(record, dict) else record
                for record in history
            ]
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': canvas}) from exc
    # #353：UI 路径删 agent 节点也要终止宿主进程——扫本批 remove_node，逐个 drop
    # 对应会话（非 agent 节点/无会话时 no-op，幂等）；失败不阻断画布保存。
    for _mutation in payload.mutations or []:
        if isinstance(_mutation, dict) and _mutation.get("op") == "remove_node":
            _removed = str(_mutation.get("node_id") or "").strip()
            if _removed:
                try:
                    await agent_host_manager.drop_node_session(project_id, _removed)
                except Exception as exc:
                    logger.warning("#353 drop_node_session failed for %s: %s", _removed, exc)
    await manager.broadcast_canvas_updated(project_id, int(result.get('updated_at') or _app_main.now_ms()), payload.client_id)
    deadline = time.monotonic() + 1.9
    while True:
        status, due_at = await asyncio.to_thread(_app_main.project_store_call, '_snapshot_wait_status', project_id)
        if status.get('epoch') != result.get('epoch') or status.get('revision') != result.get('revision'):
            # #749: a peer write while waiting still needs a full read, even under the same writer.
            result.pop('exact_batch', None)
            result.pop('revision_proof', None)
        if status.get('epoch') != result.get('epoch'):
            # A library switch during the wait cannot certify this PATCH.
            status = {'saved': False, 'saved_revision': 0, 'save_state': 'saving'}
            break
        now = time.monotonic()
        # An unscheduled or later snapshot cannot acknowledge this PATCH within its wait budget.
        if status['save_state'] != 'saving' or due_at is None or max(now, due_at) >= deadline:
            break
        await asyncio.sleep(min(0.05, deadline - now))
    result['saved'] = bool(status.get('saved'))
    result['saved_revision'] = int(status.get('saved_revision') or 0)
    result['save_state'] = status['save_state']
    _project_agent_video_canvas(result)
    return result

def _is_local_edit_mask_occurrence(node: dict, image: dict) -> bool:
    if is_explicit_image_mask(image):
        return True
    # Historical retain nodes recorded the mask by asset ID; source_media_id pins an original, not a mask.
    return (not str(image.get('role') or '').strip()
            and node.get('type') == NODE_TYPE_LOCAL_EDIT and node.get('mode') == 'retain'
            and bool(node.get('mask_asset_id')) and node['mask_asset_id'] == image.get('asset_id'))


def _resolve_local_edit_original(store: ProjectStore, project_id: str, target: dict, connected: dict, requested_id: str) -> dict:
    items = [item for item in (connected.get('images') or []) if isinstance(item, dict)]
    # 只有旧节点（字段缺失）可以按顺序取图；显式固定的资源失效时不能换图发单。
    if 'source_media_id' in target:
        pinned_id = target['source_media_id']
        if not isinstance(pinned_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,200}', pinned_id):
            raise ProjectStoreError('局部编辑选定的原图资源标识无效，请重新选择原图')
        matching = [item for item in items if item.get('asset_id') == pinned_id]
        if not matching:
            raise ProjectStoreError('局部编辑选定的原图不在原图角色连线上，请重新选择原图')
        if all(_is_local_edit_mask_occurrence(connected, item) for item in matching):
            raise ProjectStoreError('局部编辑选定的原图是遮罩，不能作为原图')
        try:
            original = store.media_record(project_id, pinned_id)
        except ProjectNotFound as exc:
            raise ProjectStoreError('局部编辑选定的原图资源不存在，请重新选择原图') from exc
        if original.get('kind') != 'image':
            raise ProjectStoreError('局部编辑选定的原图资源不是图片')
        if is_persisted_local_edit_mask(original):
            raise ProjectStoreError('局部编辑选定的原图是遮罩，不能作为原图')
        if requested_id != pinned_id:
            raise ProjectStoreError('请求原图与节点选定的原图不一致')
        return original
    for item in items:
        asset_id = item.get('asset_id')
        if _is_local_edit_mask_occurrence(connected, item) or not isinstance(asset_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,200}', asset_id):
            continue
        try:
            original = store.media_record(project_id, asset_id)
        except ProjectNotFound:
            continue
        if original.get('kind') == 'image' and not is_persisted_local_edit_mask(original):
            if requested_id != asset_id:
                raise ProjectStoreError('未固定原图的局部编辑节点必须使用原图连线的首张非遮罩图片')
            return original
    raise ProjectStoreError('原图角色连线上没有可用的非遮罩项目图片')


_LOCAL_EDIT_WORKERS: dict[asyncio.Task, str] = {}
_LOCAL_EDIT_SHUTTING_DOWN = False


def project_has_active_local_edit(project_id: str | None = None) -> bool:
    with CANVAS_TASK_LOCK:
        return any(not worker.done() and (project_id is None or owner == project_id)
                   for worker, owner in _LOCAL_EDIT_WORKERS.items())


async def drain_project_local_edits() -> bool:
    global _LOCAL_EDIT_SHUTTING_DOWN
    with CANVAS_TASK_LOCK:
        _LOCAL_EDIT_SHUTTING_DOWN = True
        workers = [worker for worker in _LOCAL_EDIT_WORKERS if not worker.done()]
    if not workers:
        return True
    # A paid edit owns the Store through archiving and settlement, not just until the HTTP request exits.
    _, pending = await asyncio.wait(workers, timeout=30)
    return not pending


def enable_project_local_edits() -> None:
    global _LOCAL_EDIT_SHUTTING_DOWN
    with CANVAS_TASK_LOCK:
        _LOCAL_EDIT_SHUTTING_DOWN = False


def _local_edit_source_binding(canvas, target_id):
    nodes = {str(node.get('id')): node for node in canvas.get('nodes') or []}
    role_edges = {
        role: [edge for edge in canvas.get('connections') or []
               if str(edge.get('to')) == target_id and edge.get('kind', 'flow') == 'input' and edge.get('role') == role]
        for role in ('original', 'references', 'prompt', 'mask')
    }
    if len(role_edges['original']) != 1:
        raise ProjectStoreError('局部编辑必须连接恰好一个原图输入')
    if len(role_edges['mask']) > 1:
        raise ProjectStoreError(f'「蒙版」输入口只能连一张图片；当前连了 {len(role_edges["mask"])} 张')
    source_id = str(role_edges['original'][0].get('from'))
    return nodes, role_edges, source_id


def _local_edit_mask_binding(store, project_id, nodes, edges, mode, selection):
    mask_source = selection.get('mask_source') if isinstance(selection, dict) else None
    if not edges and mask_source is None:
        return None
    if mode != 'mask':
        raise ProjectStoreError('连入蒙版时必须使用「模型重绘（蒙版）」模式')
    if not edges or not isinstance(mask_source, dict):
        raise ProjectStoreError('蒙版资源必须来自「蒙版」输入口，请先连接并选择一张图片')
    asset_id = mask_source.get('asset_id')
    edge = edges[0]
    if edge.get('asset_id') and edge['asset_id'] != asset_id:
        raise ProjectStoreError('连线选中的蒙版已更换，请确认新蒙版后再提交')
    source = nodes.get(str(edge.get('from'))) or {}
    if not isinstance(asset_id, str) or not any(
        isinstance(item, dict) and item.get('asset_id') == asset_id for item in source.get('images') or []
    ):
        raise ProjectStoreError('选定的蒙版不在「蒙版」输入口连接的图片节点上')
    try:
        record = store.media_record(project_id, asset_id)
    except ProjectNotFound as exc:
        raise ProjectStoreError('连入的蒙版无法读取，请重新选择本项目中的图片') from exc
    if record.get('kind') != 'image':
        raise ProjectStoreError('连入的蒙版不是图片，请换成 PNG、JPEG 或 WebP 图片')
    return Path(record['path'])


def _local_edit_prepare(store, project_id, payload, canvas, mode):
    from local_edit import crop_rect, validate_rect

    nodes, role_edges, source_id = _local_edit_source_binding(canvas, payload.result_node_id)
    target = nodes.get(payload.result_node_id)
    if not target or target.get('type') != NODE_TYPE_LOCAL_EDIT:
        raise ProjectStoreError('局部编辑结果节点必须先存在于当前项目')
    original = _resolve_local_edit_original(store, project_id, target, nodes.get(source_id) or {}, payload.original_asset_id)
    connected_mask = _local_edit_mask_binding(store, project_id, nodes, role_edges['mask'], mode, payload.selection)
    connected_reference_assets, connected_masks = set(), set()
    for edge in role_edges['references']:
        node = nodes.get(str(edge.get('from'))) or {}
        for image in node.get('images') or []:
            if isinstance(image, dict) and image.get('asset_id'):
                assets = connected_masks if _is_local_edit_mask_occurrence(node, image) else connected_reference_assets
                assets.add(str(image['asset_id']))
    missing_references = set(payload.reference_asset_ids) - connected_reference_assets
    if missing_references & connected_masks or (mode == 'mask' and connected_masks):
        raise ProjectStoreError('这是蒙版，请连到「蒙版」输入口')
    if missing_references:
        raise ProjectStoreError('参考资源必须来自局部编辑的参考角色连线')
    if mode == 'mask' and role_edges['references']:
        # Runware 蒙版重绘只接受一张底图加一张蒙版；连着参考图却不发会变成静默丢弃（ADR 0006）。
        raise ProjectStoreError('模型重绘（蒙版）只发送原图和蒙版，不接收参考图；请先断开参考图连线')
    prompt_sources = [nodes.get(str(edge.get('from'))) for edge in role_edges['prompt']]
    texts = [str(item.get('text') or item.get('prompt') or '').strip() for item in prompt_sources if item is not None]
    composed_prompt = '\n\n'.join(text for text in texts if text)
    if composed_prompt and payload.prompt.strip() != composed_prompt:
        raise ProjectStoreError('提示词必须按直接连接的提示词节点顺序组合，或在没有提示词连线时显式输入')
    references = []
    for asset_id in payload.reference_asset_ids:
        record = store.media_record(project_id, asset_id)
        require_project_image_reference(record, asset_id)
        references.append(Path(record['path']).read_bytes())
    try:
        source_image = as_rgba(Path(original['path']).read_bytes())
    except (OSError, Image.DecompressionBombError) as exc:
        raise ProjectStoreError('局部编辑原图无法读取') from exc
    selection = payload.selection
    soft_mask = None
    if mode == 'modify':
        raw_rect = selection.get('rect') if isinstance(selection, dict) and selection.get('rect') is not None else selection
        region = validate_rect(raw_rect, source_image.size, payload.aspect_ratio or None)
        selection = list(region)
        model_input = encode_png(crop_rect(source_image, region))
        selection_bytes = selection_json({'type': 'rect', 'rect': selection, 'aspect_ratio': payload.aspect_ratio})
    elif mode == 'mask':
        from app.services.local_edit_mask import prepare_mask_edit

        if connected_mask is None:
            region, model_input, selection_bytes, selection = prepare_mask_edit(source_image, selection, payload.prompt)
        else:
            try:
                if connected_mask.stat().st_size > _MAX_UPLOAD_BYTES:
                    raise ProjectStoreError('连入的蒙版文件过大，超过单个上传文件的大小上限')
                raw_mask = connected_mask.read_bytes()
            except OSError as exc:
                raise ProjectStoreError('连入的蒙版无法读取，请换成 PNG、JPEG 或 WebP 图片') from exc
            region, model_input, selection_bytes, selection, soft_mask = prepare_mask_edit(
                source_image, selection, payload.prompt, user_mask=raw_mask)
    else:
        region = rasterize_preserve_mask(selection, source_image.size, 0)
        if region.getbbox() is None:
            raise ValueError('局部保留选区不能为空')
        model_input = encode_png(source_image)
        selection_bytes = encode_png(region)
    return original, source_id, source_image, references, selection, region, model_input, selection_bytes, soft_mask


def _local_edit_save_inputs(store, project_id, mode, original, model_input, selection_bytes):
    if mode == 'modify':
        model_asset = store.import_media(project_id, model_input, 'local-edit-input.png', 'image/png',
                                         {'type': 'local_edit_model_input', 'mode': mode})
        selection_asset = store.import_media(project_id, selection_bytes, 'selection.json', 'application/json',
                                             {'type': 'local_edit_selection', 'mode': mode})
    elif mode == 'mask':
        # 底图超过 Runware 发送上限时才另存缩小后的副本；蒙版存实际发给模型的那一张。
        with Image.open(Path(original['path'])) as source, Image.open(BytesIO(model_input)) as sent:
            resized = source.size != sent.size
        model_asset = store.import_media(project_id, model_input, 'local-edit-input.png', 'image/png',
                                         {'type': 'local_edit_model_input', 'mode': mode}) if resized else original
        selection_asset = store.import_media(project_id, selection_bytes, 'local-edit-mask.png', 'image/png',
                                             {'type': 'local_edit_mask', 'mode': mode})
    else:
        model_asset = original
        selection_asset = store.import_media(project_id, selection_bytes, 'preserve-mask.png', 'image/png',
                                             {'type': 'local_edit_mask', 'mode': mode})
    return model_asset, selection_asset


def _local_edit_begin(store, project_id, key, digest, payload, history):
    with project_lifecycle_lock(project_id), PROJECT_LIBRARY_SWITCH_LOCK:
        if _app_main.FIREFLY_PROJECT_STORE is not store:
            raise ProjectStoreError('项目库已切换，请重新打开项目')
        return store.begin_local_edit(project_id, key, digest, base_revision=payload.base_revision, history=history)


def _local_edit_public_response(store, project_id, receipt, *, replayed):
    failure = receipt.get('failure')
    if failure:
        raise HTTPException(status_code=failure['http_status'], detail=failure['detail'])
    history = receipt['history']
    if history['status'] == 'running':
        return JSONResponse(status_code=202, content={
            'ok': True, 'replayed': replayed, 'task': {'id': history['id'], 'status': 'running'},
        })
    opened = store.open_project(project_id)
    opened['canvas'].pop('_excel_import_receipts', None)
    for record in opened['canvas'].get('history') or []:
        if isinstance(record, dict):
            record.pop('video_poll', None)
    # A retry returns the original result, but must not hand the UI a stale canvas to apply.
    return {'ok': True, 'mode': history['mode'], 'replayed': replayed, 'node': receipt.get('node'),
            'assets': receipt.get('assets'), 'canvas': opened, 'task': {'id': history['id'], 'status': history['status']}}


def _archive_local_edit_result(store, project_id, history, raw, source_image, region, soft_mask,
                               model_input_asset, selection_asset):
    selection = history['selection']
    mode = history['mode']
    feather = history['feather_radius']
    model_image = as_rgba(raw)
    if mode == 'modify':
        result_image = composite_rect(source_image, model_image, region, feather)
    elif mode == 'mask':
        result_image = (composite_model_mask(source_image, model_image, region, feather, soft_mask=soft_mask)
                        if selection['preserve_outside'] else resize_rgba(model_image, source_image.size))
    else:
        result_image = composite_preserve(source_image, model_image, region, feather)

    try:
        model_asset = store.import_media(project_id, encode_png(model_image), 'model-result.png', 'image/png',
                                         {'type': 'local_edit_model_result', 'mode': mode})
        history['model_result_asset_id'] = model_asset['asset_id']
        output_asset = store.import_media(project_id, encode_png(result_image), 'local-edit-output.png', 'image/png',
                                          {'type': 'local_edit_composite', 'mode': mode})
    except (OSError, ValueError, TypeError) as exc:
        raise ProjectStoreError('局部编辑结果存档失败') from exc
    history['output_asset_id'] = output_asset['asset_id']
    inputs = {'original': {'asset_id': history['original_asset_id']},
              'references': [{'asset_id': item} for item in history['reference_asset_ids']],
              'prompt': history['prompt']}
    node_fields = {
        'inputs': inputs, 'input_roles': inputs, 'outputKind': 'image',
        'images': [{'asset_id': output_asset['asset_id'], 'kind': 'image', 'name': 'local-edit-output.png'}],
        **{name: history[name] for name in (
            'mode', 'feather_radius', 'generation_size', 'generation_resolution', 'original_asset_id',
            'reference_asset_ids', 'model_input_asset_id', 'model_result_asset_id', 'selection_asset_id',
            'mask_asset_id', 'output_asset_id')},
    }
    # 蒙版节点保留浏览器笔画供再次修改；实际发出的蒙版存为 mask_asset_id。
    if mode != 'mask':
        node_fields['selection'] = selection
    assets = {'original': history['original_asset_id'], 'model_input': model_input_asset, 'model_result': model_asset,
              'selection': selection_asset, 'output': output_asset}
    return node_fields, assets


async def _settle_project_local_edit(store, project_id, key, history, source_id, node_fields, assets, failure=None):
    def compatible(latest, node):
        nodes, role_edges, current_source = _local_edit_source_binding(latest, history['result_node_id'])
        if source_id != current_source:
            return False
        _resolve_local_edit_original(store, project_id, node, nodes.get(current_source) or {}, history['original_asset_id'])
        _local_edit_mask_binding(store, project_id, nodes, role_edges['mask'], history['mode'], history['selection'])
        return True

    completed_at = _app_main.now_ms()
    history.update(status='failed' if failure else 'succeeded', completed_at=completed_at,
                   runMs=max(0, completed_at - history['created_at']))
    if failure:
        detail = failure['detail']
        history.update(error=detail['message'], code=detail['code'], submission_unknown=detail['submission_unknown'])
    try:
        receipt = await settle_with_readable_history(
            run_blocking_to_completion, store.finish_local_edit, project_id, key, history=history, node_fields=node_fields,
            assets=assets, failure=failure, compatible=compatible,
        )
    except (ProjectStoreError, OSError):
        logger.warning('Cannot settle local edit %s in ProjectStore', history['id'])
        raise HTTPException(status_code=503, detail={
            'code': 'local_edit_settlement_unavailable', 'message': '局部编辑结果暂未写入历史，请勿重新提交；服务商可能已扣费',
        }) from None
    await manager.broadcast_canvas_updated(project_id, completed_at)
    return receipt


def _mask_recovery_weight(store, project_id, region, soft_mask, sent_mask_id, resized):
    if soft_mask is None and not resized:
        return sent_mask_id
    # 缩小后的二值发送蒙版不能还原原图边界或 #717 合并笔刷后的灰度权重。
    stream = BytesIO()
    (soft_mask if soft_mask is not None else region).save(stream, 'PNG')
    asset = store.import_media(project_id, stream.getvalue(), 'local-edit-weight.png', 'image/png',
                               {'type': 'local_edit_mask', 'mode': 'mask'})
    return asset['asset_id']


def _restore_mask_result(store, project_id, history, recovery, raw):
    original = store.media_record(project_id, history['original_asset_id'])
    source_image = as_rgba(Path(original['path']).read_bytes())
    weight = store.media_record(project_id, recovery['weight_asset_id'])
    with Image.open(weight['path']) as image:
        if image.size != source_image.size:
            raise ValueError('回拼蒙版尺寸与原图不符')
        region = image.convert('L')
    model_input = store.media_record(project_id, recovery['model_input_asset_id'])
    selection = store.media_record(project_id, recovery['mask_asset_id'])
    model_input.pop('path', None)
    selection.pop('path', None)
    history.update(model_input_asset_id=model_input['asset_id'], mask_asset_id=selection['asset_id'],
                   selection_asset_id='')
    return _archive_local_edit_result(store, project_id, history, raw, source_image, region,
                                      region if recovery['soft'] else None, model_input, selection)


async def _resume_project_mask_edit(store, project_id, key, history, recovery):
    from app.services import soon_runware
    from app.services.local_edit_mask import download_mask_result

    try:
        task_uuid = history['upstream_task_id']
        if (history['model'] != SOON_RUNWARE_NB3_MODEL or str(uuid.UUID(task_uuid)) != task_uuid
                or not recovery['source_id']):
            raise ValueError('回执不完整')
        # 只从本地原账号取凭据，不能从回执指定地址，也不能换账号或重新提交。
        profile = {'model': history['model'], 'task_id': task_uuid, 'soon_runware': True,
                   'identity': recovery['identity']}
        provider, headers, _ = await _bound_image_poll_profile(
            project_id, history['provider_id'], history['id'], 0, profile)
        image, _ = await soon_runware.runware_nb3_reopen(provider, task_uuid, headers)
        raw = await download_mask_result(image)
        node_fields, assets = await run_blocking_to_completion(
            _restore_mask_result, store, project_id, history, recovery, raw)
    except Exception as exc:
        logger.warning('Cannot recover local edit %s (%s)', history['id'], type(exc).__name__)
        await settle_with_readable_history(
            run_blocking_to_completion, store.settle_unknown_local_edit, project_id, key, history)
        await manager.broadcast_canvas_updated(project_id, _app_main.now_ms())
        return
    # 已有结果后的落账失败不能改判未知；#545 的 settling 意图会在重启时修复。
    await _settle_project_local_edit(store, project_id, key, history, recovery['source_id'], node_fields, assets)


def _track_local_edit(project_id, coroutine):
    worker = asyncio.create_task(coroutine)
    _LOCAL_EDIT_WORKERS[worker] = project_id

    def finished(task):
        with CANVAS_TASK_LOCK:
            _LOCAL_EDIT_WORKERS.pop(task, None)
        if not task.cancelled() and (error := task.exception()):
            logger.warning('Local edit worker failed in %s (%s)', project_id, type(error).__name__)

    worker.add_done_callback(finished)
    return worker


def resume_project_mask_edits(store, resume_masks):
    # 同时解码多幅原图、权重和结果会耗尽内存；排队期间也须持有项目生命周期。
    limit = asyncio.Semaphore(2)

    async def resume_one(project_id, key, history, recovery):
        async with limit:
            await _resume_project_mask_edit(store, project_id, key, history, recovery)

    with PROJECT_LIBRARY_SWITCH_LOCK, CANVAS_TASK_LOCK:
        for project_id, key, history, recovery in resume_masks:
            _track_local_edit(project_id, resume_one(project_id, key, history, recovery))


async def _run_project_local_edit(store: ProjectStore, project_id: str, payload: ProjectLocalEditRequest):
    from app.services.local_edit_provider import local_edit_error, local_edit_failure

    mode = str(payload.mode or '').strip().lower()
    if mode not in {'modify', 'retain', 'mask', '局部修改', '局部保留'}:
        raise HTTPException(status_code=400, detail='局部编辑模式必须是 modify、retain 或 mask')
    mode = {'局部修改': 'modify', '局部保留': 'retain'}.get(mode, mode)
    task_id = f'local-edit-{uuid.uuid4().hex}'
    key = payload.idempotency_key or task_id
    started_at = _app_main.now_ms()
    try:
        normalized = payload.model_dump(mode='json', exclude={'base_revision', 'idempotency_key'})
        normalized['mode'] = mode
        digest = hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                                           allow_nan=False).encode('utf-8')).hexdigest()
        receipt = await asyncio.to_thread(store.lookup_local_edit, project_id, key, digest)
        if receipt is not None:
            return await asyncio.to_thread(_local_edit_public_response, store, project_id, receipt, replayed=True)
        canvas = (await asyncio.to_thread(store.open_project, project_id))['canvas']
        if payload.base_revision != canvas['revision']:
            receipt = await asyncio.to_thread(store.lookup_local_edit, project_id, key, digest)
            if receipt is not None:
                return await asyncio.to_thread(_local_edit_public_response, store, project_id, receipt, replayed=True)
            raise RevisionConflict(canvas)
        (original, source_id, source_image, references, selection, region,
         model_input, selection_bytes, soft_mask) = await asyncio.to_thread(_local_edit_prepare, store, project_id, payload, canvas, mode)
        mask_provider = None
        if mode == 'mask':
            from app.services.local_edit_mask import mask_channel

            mask_provider = mask_channel(_app_main.load_api_providers())
        history = {
            'id': task_id, 'type': NODE_TYPE_LOCAL_EDIT, 'status': 'running', 'mode': mode,
            'prompt': payload.prompt, 'selection': selection, 'aspect_ratio': payload.aspect_ratio,
            'feather_radius': payload.feather_radius, 'generation_size': payload.size,
            'generation_resolution': payload.resolution, 'created_at': started_at, 'createdAt': started_at,
            'platform': 'Local Edit', 'model': mode, 'original_asset_id': payload.original_asset_id,
            'reference_asset_ids': list(payload.reference_asset_ids), 'result_node_id': payload.result_node_id,
        }
        if mask_provider is not None:
            history.update(model=SOON_RUNWARE_NB3_MODEL, provider_id=mask_provider['id'])
            if selection.get('mask_source'):
                history['user_mask_asset_id'] = selection['mask_source']['asset_id']
        admission = await asyncio.to_thread(_local_edit_begin, store, project_id, key, digest, payload, history)
        if not admission['admitted']:
            return await asyncio.to_thread(_local_edit_public_response, store, project_id, admission['receipt'], replayed=True)
    except RevisionConflict as exc:
        canvas = copy.deepcopy(exc.canvas)
        canvas.pop('_excel_import_receipts', None)
        for record in canvas.get('history') or []:
            if isinstance(record, dict):
                record.pop('video_poll', None)
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProjectStoreError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail='局部编辑登记失败，未提交模型') from exc

    failure = None
    node_fields = assets = None
    upstream = {}
    try:
        model_input_asset, selection_asset = await asyncio.to_thread(
            _local_edit_save_inputs, store, project_id, mode, original, model_input, selection_bytes)
        history.update(model_input_asset_id=model_input_asset['asset_id'],
                       selection_asset_id=selection_asset['asset_id'] if mode == 'modify' else '',
                       mask_asset_id=selection_asset['asset_id'] if mode != 'modify' else '')
    except (ProjectStoreError, OSError, ValueError, TypeError):
        failure = {'http_status': 503, 'detail': {'code': 'local_edit_input_unavailable',
                   'message': '局部编辑输入无法存档，未提交模型', 'submission_unknown': False}}

    if failure is None:
        request_data = {
            'project_id': project_id, 'task_id': task_id, 'input_asset_id': model_input_asset['asset_id'],
            'reference_asset_ids': [model_input_asset['asset_id'], *payload.reference_asset_ids],
            'mode': mode, 'image': model_input, 'references': references, 'prompt': payload.prompt,
            'selection': selection, 'aspect_ratio': payload.aspect_ratio, 'size': payload.size,
            'resolution': payload.resolution, 'source_size': list(source_image.size),
        }
        adapter = _app_main.local_edit_adapter
        if mode == 'mask':
            async def record_upstream(task_uuid, provider, model, *, headers, **_kwargs):
                weight = await asyncio.to_thread(
                    _mask_recovery_weight, store, project_id, region, soft_mask,
                    history['mask_asset_id'], history['model_input_asset_id'] != history['original_asset_id'])
                recovery = {'source_id': source_id, 'identity': provider_identity(provider, headers, model=model),
                            'model_input_asset_id': history['model_input_asset_id'], 'mask_asset_id': history['mask_asset_id'],
                            'weight_asset_id': weight, 'soft': soft_mask is not None}
                # 落盘失败直接抛出，Runware 适配器不会发 POST。
                await asyncio.to_thread(store.note_local_edit_upstream, project_id, key, task_uuid, recovery=recovery)
                upstream['task_id'] = task_uuid

                async def retract():
                    upstream.pop('task_id', None)
                    try:
                        await asyncio.to_thread(store.note_local_edit_upstream, project_id, key, None)
                    except (ProjectStoreError, OSError):
                        logger.warning('Cannot withdraw rejected Runware task for local edit %s', task_id)
                return retract

            request_data.update(mask=selection_bytes, provider=mask_provider, upstream_checkpoint=record_upstream)
            adapter = _app_main.local_edit_mask_adapter
        try:
            raw = adapter(request_data) if inspect.iscoroutinefunction(adapter) else await asyncio.to_thread(adapter, request_data)
            if inspect.isawaitable(raw):
                raw = await raw
        except Exception as exc:
            error = local_edit_failure(exc)
            failure = {'http_status': error.status, 'detail': {'code': error.code, 'message': error.message,
                       'submission_unknown': error.submission_unknown}}
        else:
            try:
                node_fields, assets = await run_blocking_to_completion(
                    _archive_local_edit_result, store, project_id, history, raw, source_image, region,
                    soft_mask, model_input_asset, selection_asset)
            except ProjectStoreError:
                failure = {'http_status': 503, 'detail': {'code': 'local_edit_archive_failed',
                           'message': '模型已返回局部编辑结果，但保存项目媒体失败', 'submission_unknown': False}}
            except (OSError, ValueError, TypeError, Image.DecompressionBombError):
                error = local_edit_error('DAMAGED_IMAGE')
                failure = {'http_status': error.status, 'detail': {'code': error.code, 'message': error.message,
                           'submission_unknown': error.submission_unknown}}

    if upstream.get('task_id'):
        history['upstream_task_id'] = upstream['task_id']
    receipt = await _settle_project_local_edit(store, project_id, key, history, source_id, node_fields, assets, failure)
    return await asyncio.to_thread(_local_edit_public_response, store, project_id, receipt, replayed=False)


@router.post('/api/project-library/{project_id}/local-edit')
@router.post('/api/project-library/{project_id}/local-edit-tasks')
async def create_project_local_edit(project_id: str, payload: ProjectLocalEditRequest):
    with PROJECT_LIBRARY_SWITCH_LOCK, CANVAS_TASK_LOCK:
        if _LOCAL_EDIT_SHUTTING_DOWN:
            raise HTTPException(status_code=503, detail='应用正在关闭，未提交局部编辑')
        store = _app_main.FIREFLY_PROJECT_STORE
        if store is None:
            raise HTTPException(status_code=503, detail='项目库不可用')
        worker = _track_local_edit(project_id, _run_project_local_edit(store, project_id, payload))

    # Unplugging the browser does not cancel a possibly charged operation.
    return await asyncio.shield(worker)


@router.post('/api/project-library/{project_id}/flush')
async def flush_firefly_project(project_id: str):
    try:
        result = await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OSError, ProjectStoreError):
        try:
            status = await asyncio.to_thread(_app_main.project_store_call, 'save_status', project_id)
        except (OSError, ProjectStoreError):
            status = {'project_id': project_id}
        raise HTTPException(503, {**status, 'saved': False, 'save_state': 'failed'}) from None
    return {**result, 'saved': True, 'saved_revision': result['revision'], 'save_state': 'saved'}

@router.get('/api/project-library/{project_id}/save-status')
async def firefly_project_save_status(project_id: str, response: Response):
    try:
        status = await asyncio.to_thread(_app_main.project_store_call, 'save_status', project_id)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    response.headers['Cache-Control'] = 'no-store'
    return status

@router.post('/api/project-library/{project_id}/history/delete')
async def delete_project_history(project_id: str, payload: ProjectHistoryDeleteRequest):
    try:
        canvas = await asyncio.to_thread(_app_main.project_store_call, 'delete_history_record', project_id, payload.history_id, base_revision=payload.base_revision)
    except HistoryTaskInProgress as exc:
        raise HTTPException(status_code=409, detail={'code': 'history_task_in_progress', 'message': str(exc)}) from exc
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    undo_id = canvas.pop('history_undo_id', None)
    return {'ok': True, 'canvas': canvas, **({'undo_id': undo_id} if undo_id else {})}

@router.post('/api/project-library/{project_id}/history/delete-with-media')
async def delete_project_history_with_media(project_id: str, payload: ProjectHistoryDeleteRequest):
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'delete_history_record_with_media',
            project_id,
            payload.history_id,
            base_revision=payload.base_revision,
        )
    except HistoryTaskInProgress as exc:
        raise HTTPException(status_code=409, detail={'code': 'history_task_in_progress', 'message': str(exc)}) from exc
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectDocumentUnavailable:
        raise
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result['canvas']
    await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {
        'ok': True,
        'canvas': canvas,
        'deleted': result.get('deleted', []),
        'removed_files': result.get('removed_files', []),
        'reset_node_ids': result.get('reset_node_ids', []),
        **({'undo_id': result['undo_id']} if result.get('undo_id') else {}),
    }

class ProjectHistoryRestoreRequest(BaseModel):
    undo_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    base_revision: int = Field(ge=0)


@router.post('/api/project-library/{project_id}/history/restore')
async def restore_project_history(project_id: str, payload: ProjectHistoryRestoreRequest):
    try:
        canvas = await asyncio.to_thread(_app_main.project_store_call, 'restore_history_record',
            project_id, payload.undo_id, base_revision=payload.base_revision)
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidMutation as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await asyncio.to_thread(_app_main.project_store_call, 'flush', project_id)
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {'ok': True, 'canvas': canvas}


@router.post('/api/project-library/{project_id}/original/delete')
async def delete_project_generated_original(project_id: str, payload: ProjectOriginalDeleteRequest):
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'delete_generated_original',
            project_id,
            payload.asset_id,
            base_revision=payload.base_revision,
            history_id=payload.history_id,
            output_id=payload.output_id,
            output_index=payload.output_index,
        )
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except InvalidMutation as exc:
        try:
            canvas_data = _app_main.project_store_call('open_project', project_id)['canvas']
        except Exception:
            canvas_data = None
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': canvas_data}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result['canvas']
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {'ok': True, 'canvas': canvas, 'deleted': result['deleted']}

@router.post('/api/project-library/{project_id}/original/restore')
async def restore_project_generated_original(project_id: str, payload: ProjectOriginalRestoreRequest):
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'restore_deleted_original',
            project_id,
            payload.asset_id,
            base_revision=payload.base_revision,
            deletion_id=payload.deletion_id,
        )
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result['canvas']
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {'ok': True, 'canvas': canvas, 'restored': result['restored']}

@router.post('/api/project-library/{project_id}/original/delete-project-wide')
async def delete_project_generated_original_project_wide(project_id: str, payload: ProjectOriginalProjectWideRequest):
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'delete_generated_original_project_wide',
            project_id,
            payload.asset_id,
            base_revision=payload.base_revision,
        )
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result['canvas']
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {'ok': True, 'canvas': canvas, 'deleted': result['deleted']}

@router.post('/api/project-library/{project_id}/original/restore-project-wide')
async def restore_project_generated_original_project_wide(project_id: str, payload: ProjectOriginalProjectWideRequest):
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'restore_deleted_original_project_wide',
            project_id,
            payload.asset_id,
            base_revision=payload.base_revision,
        )
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result['canvas']
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {'ok': True, 'canvas': canvas, 'restored': result['restored']}

@router.get('/api/project-library/{project_id}/trash/media')
async def list_project_media_trash(request: Request, project_id: str):
    # #342：列表 GET 会触发过期回收媒体删除（_cleanup_expired_deleted_media_locked，
    # unlink + 重写 trash/index.json），属副作用 GET，要求显式同源头（Origin/Referer）。
    ensure_same_origin_request(request)
    try:
        items = await asyncio.to_thread(_app_main.project_store_call, 'list_deleted_media', project_id)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {'items': items}

@router.get('/api/project-library/{project_id}/trash/media/{asset_id}/preview')
async def get_project_trash_media_preview(request: Request, project_id: str, asset_id: str, view: str = 'preview'):
    """#86/#208：回收区条目预览。

    view=preview（默认）：第一张预览图，无预览回退原文件（列表缩略图）；
    view=original：返回生成原件，原件缺失时回退预览图。
    响应头 X-Canvas-Media-View 告知前端本次实际返回的是哪一种（preview|original）。

    #342：本 GET 走 trash_media_preview_path，会触发过期回收媒体删除（unlink + 重写
    # trash/index.json），属副作用 GET，要求显式同源头（同域 <img> 自带 Referer，不受影响）。
    """
    ensure_same_origin_request(request)
    normalized_view = 'original' if str(view or 'preview').strip() == 'original' else 'preview'

    def build_response() -> ProjectMediaFileResponse:
        with project_lifecycle_lock(project_id):
            record = _app_main.project_store_call('trash_media_preview_path', project_id, asset_id, view=normalized_view)
            return ProjectMediaFileResponse(
                record['path'],
                project_id=project_id,
                filename=record.get('name'),
                headers={'X-Canvas-Media-View': 'original' if record.get('is_original') else 'preview'},
            )

    try:
        assert_project_owner_admissible(project_id)
        return await asyncio.to_thread(build_response)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.post('/api/project-library/{project_id}/trash/media/restore')
async def restore_project_trash_media(project_id: str, payload: ProjectTrashRestoreRequest):
    """通用回收区恢复（无撤销身份的条目：只移回文件与资源库，不恢复画布引用）。"""
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'restore_trash_media',
            project_id,
            payload.asset_id,
            base_revision=payload.base_revision,
        )
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    canvas = result['canvas']
    await manager.broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _app_main.now_ms()))
    return {'ok': True, 'canvas': canvas, 'restored': result['restored']}

@router.delete('/api/project-library/{project_id}/trash/media')
async def purge_project_media_trash(project_id: str, asset_id: str | None=None):
    try:
        removed = await asyncio.to_thread(_app_main.project_store_call, 'purge_deleted_media', project_id, asset_id)
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'ok': True, 'removed': removed}

# ── 版本树（issue #257；ADR 0021 ops.db 租户 + ADR 0018 回滚语义）──────────────────

@router.get('/api/project-library/{project_id}/versions')
async def list_project_versions(project_id: str):
    """版本列表（新→旧）。无 ops.db 文件 = 空状态（ADR 0021）。"""
    try:
        versions = await asyncio.to_thread(_app_main.project_store_call, 'list_project_versions', project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='项目不存在') from exc
    return {'project_id': project_id, 'versions': versions}

@router.get('/api/project-library/{project_id}/versions/{version_id}/diff')
async def diff_project_versions_endpoint(project_id: str, version_id: int, base: str = 'current', preview_restore: bool = False):
    """回滚前 diff：对比 base（'current' 或版本 id）与目标版本，供前端确认弹窗展示。"""
    try:
        if preview_restore:
            if base != 'current':
                raise ValueError('回滚预览只能与当前画布对比')
            preview = await asyncio.to_thread(
                _app_main.project_store_call, 'preview_version_restore_media', project_id, version_id, include_diff=True,
            )
            diff = preview.pop('diff')
            return {**diff, 'restore_preview': preview}
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'diff_project_versions',
            project_id,
            base,
            version_id,
        )
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='项目或版本不存在') from exc
    except (ValueError, ProjectStoreError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result

@router.post('/api/project-library/{project_id}/versions/{version_id}/restore')
async def restore_project_version_endpoint(project_id: str, version_id: int, payload: ProjectVersionRestoreRequest | None = None):
    """回滚到历史版本：先存当前为 pre-restore 快照，再恢复目标版本（ADR 0018 语义）。"""
    try:
        result = await asyncio.to_thread(
            _app_main.project_store_call,
            'restore_project_version',
            project_id,
            version_id,
            **(payload.model_dump() if payload is not None else {}),
        )
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail={'message': str(exc), 'canvas': exc.canvas}) from exc
    except ProjectNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='项目或版本不存在') from exc
    except ProjectStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await manager.broadcast_canvas_updated(
        project_id, result['saved_at'], source='version_restore',
        version_restore_revision=result['revision'],
    )
    return result
