"""Firefly Canvas server - app assembly (auto-split from monolith)."""
# Freeze the source snapshot before importing code that an update cannot reload (#488).
from app.backend_version import PROCESS_BACKEND_ID

import logging
import os as _os_boot
import sys
from threading import Thread

if _os_boot.environ.get("FIREFLY_TEST_MODE") and not _os_boot.environ.get("FIREFLY_RUNTIME_ROOT", "").strip():
    raise RuntimeError("FIREFLY_TEST_MODE 下必须设置隔离的 FIREFLY_RUNTIME_ROOT（#539）")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stdout,
)

# issue #364：文本日志另外落一份到 <FIREFLY_RUNTIME_ROOT>/logs/server.log（UTF-8、追加写、
# 7 天 / 100MB 轮转）。以前只有上面那个 stdout handler，内容全靠启动器重定向到
# data/server.stdout.log——固定文件名，下次启动就盖掉，崩溃前的日志就没了，也没轮转。
# 必须在导 app.* 之前装：导入期就报的行（system_trust、.env 加载失败）也要进得去。
# 守卫只看 __main__：测试里大量 `import main`，不能一导入就往仓库里写文件。
if __name__ == "__main__":
    import firefly_server_log

    _server_log = firefly_server_log.configure_server_logging()
    # 分离启动器的 stderr 保留启动故障；常态 INFO 只进轮转日志，
    # 不在无法轮转的启动日志中再存一份。
    _route_uvicorn_to_file = _server_log is not None and _os_boot.environ.get("FIREFLY_BOOT_REDIRECT") == "1"
    if _route_uvicorn_to_file:
        for _handler in logging.getLogger().handlers:
            if _handler is not _server_log:
                _handler.setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

# 必须在任何 HTTPS 之前：企业代理用自签证书拦截 TLS 时，Python 内置根证书库会报
# [SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate，改用系统信任库解决。
from app.services.system_trust import enable_system_trust_store

enable_system_trust_store()

from contextlib import asynccontextmanager

from app.core import *  # noqa: F401,F403
import app.core as _core_runtime
from app.static_pages import FireflyStaticFiles
from app.media_responses import MediaStaticFiles
from firefly_projects import ProjectDocumentUnavailable
import firefly_json_io

import sys as _sys_boot
_os_boot.environ.setdefault("FIREFLY_MAIN_MODULE", __name__)

# Refs #329（挂 #318 钉②，根治三连踩）：隔离实例口径=设了 FIREFLY_RUNTIME_ROOT 即算隔离；
# 此时若未同设 FIREFLY_PROJECTS_ROOT，projects 会静默落回用户真实库（默认根），
# 测程 scratch 污染用户数据。拒启+报错，不靠自觉。用户正常启动（两 env 都不设）不受影响。
if (_os_boot.environ.get("FIREFLY_RUNTIME_ROOT", "").strip()
        and not _os_boot.environ.get("FIREFLY_PROJECTS_ROOT", "").strip()):
    _sys_boot.stderr.write(
        "[FIREFLY] 拒绝启动：检测到隔离实例（FIREFLY_RUNTIME_ROOT 已设）但未设 "
        "FIREFLY_PROJECTS_ROOT——项目库会静默落回用户真实库（默认 "
        "D:\\Firefly-Canvas-Projects）造成污染。请同时设置 "
        "FIREFLY_PROJECTS_ROOT=<隔离路径> 再启动（Refs #329）。\n")
    _sys_boot.exit(2)

import app.services as _svc  # W1c services layer
from app.services import assets as _asset_services
from app.services import *
from app.core import route_configured_image_generation as route_image_generation
from app.services import agent_host as _agent_host_boot

# #279：sidecar 画布工具回连基址跟随实际监听端口——未显式设置
# FIREFLY_AGENT_API_BASE 时按 FIREFLY_PORT/默认 3000 生成并写入 os.environ；
# 旧兜底 8000 与监听端口不一致，sidecar 启动成功后所有画布工具调用全失败。
_agent_host_boot.ensure_agent_api_base_env(_os_boot.environ)
api_headers = _svc.api_headers
get_api_provider_exact = _svc.get_api_provider_exact
get_api_provider_required = _svc.get_api_provider_required

codex_cli_executable = _svc.codex_cli_executable
fetch_runninghub_model_registry = _svc.fetch_runninghub_model_registry
generate_ai_image = _svc.generate_ai_image
generate_project_video = _svc.generate_project_video
get_api_provider = _svc.get_api_provider
load_api_providers = _svc.load_api_providers
migrate_mislabeled_image_extensions = _svc.migrate_mislabeled_image_extensions
preflight_project_video_providers = _svc.preflight_project_video_providers
project_conversation_adapter = _svc.project_conversation_adapter
provider_env_key_value = _svc.provider_env_key_value
resolve_chat_provider = _svc.resolve_chat_provider
save_remote_video_to_output = _svc.save_remote_video_to_output
update_env_values = _svc.update_env_values

from app.services import (_agent_call_adapter, _agent_mark_task_terminal, _agent_submit_task, _local_upload_abs, _local_upload_caption_path, _local_upload_classification_path, _local_upload_item, _local_upload_tree_and_items, _photoshop_mark_returned, _photoshop_request_snapshot, _read_local_upload_caption, _read_local_upload_classification, _update_env_values_unlocked, _write_local_upload_classification)

from app.core import _AGENT_FORBIDDEN_VALUE_TOKENS, _AGENT_IMAGE_PARAM_SCHEMA, _AGENT_PROMPT_PARAM_SCHEMA, _AGENT_TASK_INPUT_KEYS, _AGENT_VIDEO_PARAM_SCHEMA, _DOUBLE_EXT_MEDIA, _DOUBLE_EXT_RE, _MODELSCOPE_CONFIGURED_CHAT_MODELS, _agent_clean_params, _agent_find_task_node, _agent_forbidden_value, _agent_history_output, _agent_int_param, _agent_nodes_by_id, _agent_normalize_candidates, _agent_plan_from_node, _agent_public_task, _agent_recovery_payload, _collect_video_url, _conversation_pending_task_keys_from_canvas, _ensure_photoshop_loopback, _local_upload_display_name, _local_upload_folder_node, _local_upload_kind_ext, _local_upload_rel_path, _local_upload_safe_file_stem, _local_upload_safe_folder_name, _offline_local_edit_adapter, _photoshop_protocol_error, _photoshop_public_request, _photoshop_reset_processing, _photoshop_validate_display_name, _photoshop_validate_media_type, _responses_wrap, _rh_field_cmp, _rh_natural_cmp, _safe_asset_tag, _sniff_image_ext, _sniff_image_ext_bytes, _storage_abs_path, _volc_hmac, _xlsx_cell_text, _xlsx_join_text, _xlsx_shared_strings, _xlsx_sheet_paths, _xml_local_name, _yuli_model_norm  # noqa: F401

app = FastAPI()

# #342：删除 CORSMiddleware(allow_origins=["*"])——前后端同源，本来就不需要 CORS；
# 留着等于对任意网页开放跨域读写。外部预检（OPTIONS）现在落到 protect_api_origin → 403，
# 响应不再带 access-control-allow-origin。

app.mount("/static", FireflyStaticFiles(directory=STATIC_DIR), name="static")

app.add_exception_handler(RequestValidationError, request_validation_exception_handler)


@app.exception_handler(firefly_json_io.CorruptJSONFile)
async def corrupt_config_response(_request: Request, exc: firefly_json_io.CorruptJSONFile):
    return JSONResponse(status_code=503, content={"code": "config_recovery_required", "detail": str(exc)})

@app.exception_handler(ProjectDocumentUnavailable)
async def project_document_unavailable_response(_request: Request, exc: ProjectDocumentUnavailable):
    return JSONResponse(status_code=503, content={"code": "project_document_unavailable", "detail": str(exc)})


DIAGNOSTICS_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'canvas-diagnostics.log')

@app.post('/api/canvas-diagnostics')
async def canvas_diagnostics(request: Request):
    ensure_same_origin_request(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        line = json.dumps(body, ensure_ascii=False)
        with open(DIAGNOSTICS_LOG, 'a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except Exception:
        pass
    return {'ok': True}

async def project_local_edit_online_adapter(request: Dict[str, Any]) -> bytes:
    """Run local-edit generation through the normal routed online boundary.

    Only send the prepared model input and project references; the endpoint owns
    selection coordinates, masks, compositing, and archiving.
    """
    from app.services.local_edit_provider import download_local_edit_result, local_edit_attempt, local_edit_error

    project_id = str(request.get("project_id") or "").strip()
    input_asset_id = str(request.get("input_asset_id") or "").strip()
    reference_asset_ids = [str(value).strip() for value in request.get("reference_asset_ids") or [] if str(value).strip()]
    if not project_id or not input_asset_id:
        raise local_edit_error("INVALID_PARAMS")
    if input_asset_id not in reference_asset_ids:
        reference_asset_ids.insert(0, input_asset_id)
    prompt = str(request.get("prompt") or "").strip()
    size = str(request.get("size") or "1024x1024").strip()
    request_snapshot = ImageGenerationRequest(
        prompt=prompt,
        size=size,
        width=None,
        height=None,
        aspect_ratio=str(request.get("aspect_ratio") or "1:1"),
        resolution=str(request.get("resolution") or "1k"),
        reference_asset_ids=tuple(reference_asset_ids),
        media_type="image",
        quality=str(request.get("quality") or "auto"),
        count=1,
    )
    route = route_image_generation(
        request_snapshot,
        load_api_providers(),
        provider_id=str(request.get("provider_id") or ""),
        model=str(request.get("model") or ""),
    )
    with local_edit_attempt():
        result = await project_routed_image_candidates({
            "project_id": project_id,
            "task_id": request.get("task_id") or f"local-edit-{uuid.uuid4().hex}",
            "model_type": "image",
            "count": 1,
            "prompt": prompt,
            "params": {
                "size": size,
                "aspect_ratio": request_snapshot.aspect_ratio,
                "resolution": request_snapshot.resolution,
                "quality": request_snapshot.quality,
                "provider_id": route.provider_id,
                "model": route.model,
                "reference_asset_ids": reference_asset_ids,
            },
        })
    candidate = ((result.get("images") if isinstance(result, dict) else None) or [None])[0]
    candidate_type = ""
    if isinstance(candidate, dict):
        value = candidate.get("url") or candidate.get("value")
        if value:
            candidate_type = str(candidate.get("type") or "").strip().lower()
        else:
            value = candidate.get("b64_json")
            candidate_type = "b64"
    else:
        value = candidate
    if isinstance(value, str):
        if value.startswith("data:") and ";base64," in value:
            value = value.split(";base64,", 1)[1]
            candidate_type = "b64"
        if candidate_type in {"b64", "base64", "inline_base64"}:
            def decode():
                encoded = re.sub(r"\s+", "", value)
                return base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)

            try:
                # #735：去空白和解码一起放进线程。去空白要用正则扫完整段结果，21 MB 的 base64 实测要 144 ms，比解码本身还慢。
                decoded = await asyncio.to_thread(decode)
            except (ValueError, binascii.Error):
                raise local_edit_error("DAMAGED_IMAGE") from None
            if not decoded:
                raise local_edit_error("DAMAGED_IMAGE")
            return decoded
        try:
            path = output_file_from_url(value)
            if path and Path(path).is_file():
                # #735：读的是已归档的输出文件，取消后没人删它，所以不用等线程读完。
                return await asyncio.to_thread(Path(path).read_bytes)
        except (OSError, HTTPException, ValueError):
            raise local_edit_error("DAMAGED_IMAGE") from None
        if value.lower().startswith(("http://", "https://")):
            return await download_local_edit_result(value)
    raise local_edit_error("DAMAGED_IMAGE" if value is not None else "SUBMISSION_UNKNOWN")

def conversation_pending_task_keys(
    project_id: str,
    *,
    canvas: Optional[Dict[str, Any]] = None,
    include_all_projects: bool = False,
) -> set[Tuple[str, str, str]]:
    """Return pending users; all-project scans are opt-in for bounded request I/O."""
    if canvas is None:
        try:
            canvas = project_store_call("open_project", project_id).get("canvas")
        except (ProjectNotFound, ProjectStoreError, OSError, ValueError):
            canvas = None
    keys = _conversation_pending_task_keys_from_canvas(project_id, canvas)
    if not include_all_projects:
        return keys
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = FIREFLY_PROJECT_STORE
        if store is None:
            return keys
        try:
            projects = store.list_projects()
        except (ProjectNotFound, ProjectStoreError, OSError, ValueError):
            return keys
        for project in projects:
            candidate_id = str(project.get("id") or "")
            if not candidate_id:
                continue
            if candidate_id == str(project_id) and canvas is not None:
                continue
            try:
                opened = store.open_project(candidate_id)
            except (ProjectNotFound, ProjectStoreError, OSError, ValueError):
                continue
            keys.update(_conversation_pending_task_keys_from_canvas(candidate_id, opened.get("canvas")))
    return keys


class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self.user_connections: Dict[str, WebSocket] = {}
        self.connection_clients: Dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket, client_id: str = None):
        await websocket.accept()
        self.active_connections.append(websocket)
        self.connection_clients[websocket] = client_id or f"anon-{id(websocket)}"
        if client_id:
            self.user_connections[client_id] = websocket
        logger.info(f"WS Connected. Total: {len(self.active_connections)}, Online: {self.online_count()}")
        await self.broadcast_count()
        if str(client_id or "").lower().startswith("ps_"):
            with PHOTOSHOP_ROUND_TRIP_LOCK:
                _photoshop_prune_requests_locked()
                pending = [
                    _photoshop_public_request(record)
                    for record in PHOTOSHOP_ROUND_TRIP_REQUESTS.values()
                    if record.get("state") == "pending"
                ]
            for binding in pending:
                try:
                    await websocket.send_text(json.dumps({"type": "photoshop_round_trip_created", "data": binding}))
                except Exception as exc:
                    logger.warning(f"Photoshop pending replay error: {exc}")
                    break

    async def disconnect(self, websocket: WebSocket, client_id: str = None):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self.connection_clients.pop(websocket, None)
        if client_id and self.user_connections.get(client_id) is websocket:
            del self.user_connections[client_id]
        logger.info(f"WS Disconnected. Total: {len(self.active_connections)}, Online: {self.online_count()}")
        await self.broadcast_count()

    def online_count(self):
        visible_clients = {
            client_id for client_id in self.connection_clients.values()
            if client_id and not str(client_id).startswith("canvas_")
        }
        return len(visible_clients)

    async def broadcast_count(self):
        count = self.online_count()
        data = json.dumps({"type": "stats", "online_count": count})
        for connection in self.active_connections[:]:
            try:
                await connection.send_text(data)
            except Exception as e:
                logger.warning(f"Broadcast error: {e}")
                self.active_connections.remove(connection)

    async def broadcast_new_image(self, image_data: dict):
        data = json.dumps({"type": "new_image", "data": image_data})
        for connection in self.active_connections[:]:
            try:
                await connection.send_text(data)
            except Exception as e:
                logger.warning(f"Broadcast image error: {e}")
                self.active_connections.remove(connection)

    async def broadcast_canvas_updated(self, canvas_id: str, updated_at: int, client_id: str = "", source: str = "", *,
                                       op_id: str = None, touched_node_ids: list[str] = None, phase: str = None,
                                       version_restore_revision: int | None = None):
        if phase is not None and phase not in ("start", "end", "undo"):
            raise ValueError("phase must be start, end, or undo")
        payload = {
            "type": "canvas_updated",
            "canvas_id": canvas_id,
            "updated_at": updated_at,
            "client_id": client_id or "",
            # #375: 更新来源标记（"agent"=MCP/REST 工具写入）。默认空串，
            # 默认路径（用户级联/他人标签页）行为零变化；前端据此只对
            # agent 写入做“合并前入撤回栈”。
            "source": source or "",
        }
        if op_id is not None:
            payload["op_id"] = op_id
        if touched_node_ids is not None:
            payload["touched_node_ids"] = touched_node_ids
        if phase is not None:
            payload["phase"] = phase
        if version_restore_revision is not None:
            payload["version_restore_revision"] = version_restore_revision
        data = json.dumps(payload)
        for connection in self.active_connections[:]:
            try:
                await connection.send_text(data)
            except Exception as e:
                logger.warning(f"Broadcast canvas error: {e}")
                self.active_connections.remove(connection)

    async def broadcast_asset_library_updated(self, updated_at: int = 0):
        data = json.dumps({
            "type": "asset_library_updated",
            "updated_at": updated_at or now_ms(),
        })
        for connection in self.active_connections[:]:
            try:
                await connection.send_text(data)
            except Exception as e:
                logger.warning(f"Broadcast asset library error: {e}")
                self.active_connections.remove(connection)

    async def send_personal_message(self, message: dict, client_id: str):
        ws = self.user_connections.get(client_id)
        if ws:
            try:
                await ws.send_text(json.dumps(message))
            except Exception as e:
                logger.warning(f"Personal message error for {client_id}: {e}")

    async def broadcast_photoshop_round_trip(self, binding: Dict[str, Any]):
        """Deliver a canvas-created binding only to connected PS connectors."""
        data = json.dumps({"type": "photoshop_round_trip_created", "data": binding})
        for connection in self.active_connections[:]:
            client_id = str(self.connection_clients.get(connection) or "")
            if not client_id.lower().startswith("ps_"):
                continue
            try:
                await connection.send_text(data)
            except Exception as exc:
                logger.warning(f"Broadcast Photoshop round-trip error: {exc}")
                if connection in self.active_connections:
                    self.active_connections.remove(connection)

async def startup_event():
    global GLOBAL_LOOP, PROJECT_MEDIA_IMPORT_ACCEPTING, PROJECT_MEDIA_IMPORT_SHUTTING_DOWN, PROJECT_CONVERSATION_RUNNER
    GLOBAL_LOOP = asyncio.get_running_loop()
    _core_runtime.GLOBAL_LOOP = GLOBAL_LOOP
    try:
        if not await _r_api_project_library.drain_project_local_edits():
            raise ProjectStoreError('仍有局部编辑未结算')
        resume_masks = []
        await asyncio.to_thread(project_store_call, 'recover_interrupted_local_edits', resume_masks=resume_masks)
        _r_api_project_library.resume_project_mask_edits(FIREFLY_PROJECT_STORE, resume_masks)
    except (OSError, ProjectStoreError):
        logger.warning('局部编辑任务对账失败，暂不接受新的在线局部编辑')
    else:
        _r_api_project_library.enable_project_local_edits()
    _r_api_agent_tools.start_agent_ops_lifetime()
    from app.services.result_downloads import downloads
    from app.routers.api_project_library import _recover_project_image_result_link
    app.state.result_download_startup = asyncio.create_task(
        downloads(sys.modules[__name__]).startup(refresh=_recover_project_image_result_link))
    from app.services.soon_reconciliation import SoonReconciler
    app.state.soon_reconciler = SoonReconciler(sys.modules[__name__])
    await app.state.soon_reconciler.start()
    if PROJECT_CONVERSATION_RUNNER is not None:
        await PROJECT_CONVERSATION_RUNNER.stop()
    PROJECT_CONVERSATION_RUNNER = ProjectConversationTaskRunner()
    with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
        PROJECT_MEDIA_IMPORT_SHUTTING_DOWN = False
        PROJECT_MEDIA_IMPORT_ACCEPTING = True
    ensure_project_media_import_executor()
    try:
        await asyncio.to_thread(migrate_asset_library_into_dirs)
    except Exception as exc:
        logger.warning(f"全局资源库分组整理失败: {exc}")
    # 修复历史遗留的双重扩展名素材（foo.png.png → foo.png），否则这些卡片无法显示
    try:
        await asyncio.to_thread(_asset_services.migrate_double_extension_uploads)
    except Exception as exc:
        logger.warning(f"修复双重扩展名素材失败: {exc}")
    # 纠正内容与扩展名不符的图片（如 WebP 内容却叫 .png），否则严格客户端解不出来
    try:
        await asyncio.to_thread(_asset_services.migrate_mislabeled_image_extensions)
    except Exception as exc:
        logger.warning(f"纠正图片扩展名失败: {exc}")
    await PROJECT_CONVERSATION_RUNNER.start()
    try:
        recovered = await asyncio.to_thread(recover_project_agent_tasks)
        if recovered:
            logger.info(f"Agent 任务恢复提交: {recovered}")
    except Exception as exc:
        logger.error(f"Agent 任务恢复失败: {exc}")
    try:
        recovered_tables = await asyncio.to_thread(_photoshop_recover_round_trips)
        if recovered_tables:
            logger.info(f"Photoshop 往返请求表对账: {recovered_tables} 个项目表")
    except Exception as exc:
        logger.error(f"Photoshop 往返请求表对账失败: {exc}")

    # #239: 启动孤儿终态化 pass + 空闲 reap watchdog（busy 会话 15min 无活动必杀进程树，
    # 防 pi sidecar 僵尸/进程树泄漏；shutdown 路径 cleanup_all 已含树杀）
    try:
        from app.services.agent_host import agent_host_manager
        reaped = await agent_host_manager.reap_orphan_sessions()
        if reaped:
            logger.warning(f"Reaped {reaped} orphaned agent session(s) at startup")
    except Exception as e:
        logger.warning(f"Startup warning (agent orphan reap): {e}")
    try:
        from app.services.agent_host import agent_host_manager
        await agent_host_manager.start_idle_watchdog()
    except Exception as e:
        logger.warning(f"Startup warning (agent idle watchdog): {e}")


_PROJECT_CLOSE_TIMEOUT = 5.0


async def _close_project_store_for_shutdown():
    completion = Future()
    timeout = _PROJECT_CLOSE_TIMEOUT

    def drain():
        if not completion.set_running_or_notify_cancel():
            return
        try:
            project_store_call('close', timeout=timeout)
        except BaseException as error:
            completion.set_exception(error)
        else:
            completion.set_result(None)

    # A kernel write cannot be interrupted; do not let the event loop's executor join hide a failed shutdown.
    Thread(target=drain, daemon=True, name='project-snapshot-shutdown').start()
    try:
        await asyncio.wait_for(asyncio.wrap_future(completion), timeout=timeout)
    except TimeoutError:
        raise TimeoutError('Project snapshot close deadline elapsed; not a clean shutdown') from None


async def shutdown_event():
    global GLOBAL_LOOP, PROJECT_MEDIA_IMPORT_EXECUTOR, PROJECT_MEDIA_IMPORT_ACCEPTING, PROJECT_MEDIA_IMPORT_SHUTTING_DOWN, PROJECT_CONVERSATION_RUNNER
    _r_api_project_library._begin_video_generation_shutdown()
    if reconciler := getattr(app.state, 'soon_reconciler', None):
        await reconciler.stop()
    download_startup = getattr(app.state, 'result_download_startup', None)
    if download_startup is not None and not download_startup.done():
        download_startup.cancel()
        try:
            await download_startup
        except asyncio.CancelledError:
            pass
    conversation_runner = PROJECT_CONVERSATION_RUNNER
    if conversation_runner is not None:
        await conversation_runner.stop()
        if PROJECT_CONVERSATION_RUNNER is conversation_runner:
            PROJECT_CONVERSATION_RUNNER = None
    with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
        PROJECT_MEDIA_IMPORT_SHUTTING_DOWN = True
        PROJECT_MEDIA_IMPORT_ACCEPTING = False
        executor = PROJECT_MEDIA_IMPORT_EXECUTOR
        PROJECT_MEDIA_IMPORT_EXECUTOR = None
        for task_id, task in PROJECT_MEDIA_IMPORT_TASKS.items():
            future = PROJECT_MEDIA_IMPORT_FUTURES.get(task_id)
            if task.get("status") == "pending" and future is not None and future.cancel():
                task.update({"status": "failed", "error": "应用关闭，媒体导入已取消", "updated_at": now_ms()})
    if executor is not None:
        await asyncio.to_thread(executor.shutdown, wait=True, cancel_futures=True)
    with PROJECT_MEDIA_IMPORT_TASKS_LOCK:
        if PROJECT_MEDIA_IMPORT_EXECUTOR is None:
            PROJECT_MEDIA_IMPORT_SHUTTING_DOWN = False
            PROJECT_MEDIA_IMPORT_ACCEPTING = True
    # Agent cleanup can still use the store; drain it before any store closes.
    await _r_api_agent_tools.shutdown_agent_ops_lifetime()
    local_edits_drained = await _r_api_project_library.drain_project_local_edits()
    video_drained = await _r_api_project_library.shutdown_project_generation_tasks()
    if video_drained is not False:
        with CANVAS_TASK_LOCK:
            generation_executor = _core_runtime.PROJECT_IMAGE_GENERATION_EXECUTOR
            _core_runtime.PROJECT_IMAGE_GENERATION_EXECUTOR = None
            image_futures = list(PROJECT_IMAGE_GENERATION_FUTURES.values())
        for future in image_futures:
            if not future.done():
                future.cancel()
        async_image_tasks = [future for future in image_futures if isinstance(future, asyncio.Task)]
        if async_image_tasks:
            await asyncio.gather(*async_image_tasks, return_exceptions=True)
        if generation_executor is not None:
            await asyncio.to_thread(generation_executor.shutdown, wait=True, cancel_futures=True)
        with CANVAS_TASK_LOCK:
            PROJECT_IMAGE_GENERATION_FUTURES.clear()
    # Clean up agent host subprocesses before closing the project store
    try:
        from app.services.agent_host import agent_host_manager
        await agent_host_manager.cleanup_all()
    except Exception as e:
        logger.warning(f"Failed to clean up agent host sessions: {e}")

    GLOBAL_LOOP = None
    _core_runtime.GLOBAL_LOOP = None
    if video_drained is False:
        # Joining the shared executor here would defeat the drain deadline. Leave the Store open
        # for remaining writes; on restart, any durable accepted receipt can resume querying.
        raise RuntimeError("Project generation workers did not drain; ProjectStore left open")
    if not local_edits_drained:
        raise RuntimeError("Local-edit workers did not drain; ProjectStore left open")
    await _close_project_store_for_shutdown()
    _r_api_project_library._end_video_generation_shutdown()
    _r_api_project_library.enable_project_local_edits()


@asynccontextmanager
async def lifespan_context(_app):
    if STORAGE_RECOVERY_ERROR is not None:
        # #345：不要启动会迁移文件、回收任务或写项目的后台工作。
        yield
        return
    await startup_event()
    yield
    await shutdown_event()


app.router.lifespan_context = lifespan_context

def load_storage_settings():
    # #345：保留原件，使损坏状态跨重启持续，直到用户恢复配置。
    raw = firefly_json_io.read_json(
        STORAGE_SETTINGS_FILE, default={}, encoding="utf-8-sig", quarantine=False,
        raise_on_corrupt=True, validate=lambda value: isinstance(value, dict) and all(
            isinstance(value[key], str) for key in DEFAULT_STORAGE_DIRS if key in value
        ),
    )
    dirs = {}
    for key, fallback in DEFAULT_STORAGE_DIRS.items():
        dirs[key] = _storage_abs_path((raw or {}).get(key), fallback)
    return {"dirs": dirs}


def apply_storage_settings(dirs=None):
    global OUTPUT_INPUT_DIR, OUTPUT_OUTPUT_DIR, LOCAL_UPLOAD_DIR
    dirs = dirs or load_storage_settings().get("dirs") or {}
    OUTPUT_INPUT_DIR = dirs.get("upload") or OUTPUT_INPUT_DIR
    OUTPUT_OUTPUT_DIR = dirs.get("generated") or OUTPUT_OUTPUT_DIR
    LOCAL_UPLOAD_DIR = dirs.get("local") or LOCAL_UPLOAD_DIR

def ensure_runtime_config_files():
    """首次运行时提前创建配置目录，避免第一次保存 API Key 时才创建目录/文件。"""
    try:
        os.makedirs(os.path.dirname(API_ENV_FILE), exist_ok=True)
        os.makedirs(DATA_DIR, exist_ok=True)
        if not os.path.exists(API_ENV_FILE):
            with open(API_ENV_FILE, "a", encoding="utf-8"):
                pass
    except Exception as e:
        logger.warning(f"初始化 API 配置目录失败: {e}")

def load_env_file():
    if not os.path.exists(API_ENV_FILE):
        return
    try:
        with open(API_ENV_FILE, 'r', encoding='utf-8-sig') as f:
            for raw_line in f.read().splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if value.startswith("dpapi:"):
                    continue
                os.environ.setdefault(key, value)
    except Exception as e:
        logger.warning(f"加载 API/.env 失败: {e}")














def now_ms():
    return int(time.time() * 1000)






























@app.exception_handler(IncompatibleGenerationParameterError)
async def incompatible_generation_parameter_exception_handler(request: Request, exc: IncompatibleGenerationParameterError):
    # ADR 0006：不兼容参数应停止生成并报告，而非静默修改。返回 400 让用户知道哪个参数不兼容。
    return JSONResponse(
        status_code=400,
        content={
            "detail": str(exc),
            "parameter": exc.parameter,
            "requested_value": exc.requested_value,
            "supported_values": exc.supported_values,
            "model_id": exc.model_id,
        }
    )

























@app.middleware("http")
async def no_cache_static_assets(request: Request, call_next):
    # 前端迭代频繁，静态资源一律 no-cache，避免浏览器缓存旧 JS/CSS（画布 UI 反复出旧布局的根因）。
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


from starlette.types import ASGIApp


class ShapeAgentToolErrorsMiddleware:
    """#391：agent 工具调用（带 X-Agent-Project 头）的错误响应统一成
    {code,message,hint,retryable,details}。api_agent_tools 已全部显式 agent_error；
    本中间件是兜底：把未带形状的 detail（含未捕获异常）也翻过去。
    纯 ASGI 实现，不用 BaseHTTPMiddleware——后者的 call_next 在内层报错时直接
    向上抛，本层永远看不到异常转换出的 500（实测踩过）。异常在本层被接住：
    就近年造一个形状化 JSON 错误（状态码 = 异常自身；非 HTTPException → 500/
    INTERNAL_ERROR）后继续向上抛，让 ServerErrorMiddleware 照常记日志。
    边界：只处理带 X-Agent-Project 头的流量（agent 工具专用头，#356）；
    translate_detail 只按状态码映射不猜文案（review 23:59 条件 1）；
    状态码一律不变（条件 2）。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        agent_project = b""
        for k, v in (scope.get("headers") or []):
            if k == b"x-agent-project":
                agent_project = v
                break
        if not agent_project:
            await self.app(scope, receive, send)
            return

        import json

        from app.services.agent_errors import is_agent_error_shape, translate_detail

        state = {"status": None, "media": "", "start_headers": None,
                 "chunks": [], "mode": "buffer"}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["start_headers"] = list(message.get("headers") or [])
                media = ""
                for k, v in message.get("headers") or []:
                    if k == b"content-type":
                        media = v.decode("latin-1")
                        break
                state["media"] = media
                if state["status"] < 400 or "application/json" not in media:
                    state["mode"] = "passthrough"
                    await send(message)
                # 需改写：暂存 start，缓冲完 body 再发
                return
            if message["type"] == "http.response.body" and state["mode"] == "buffer":
                state["chunks"].append(message.get("body", b""))
                if message.get("more_body"):
                    return
                payload_raw = b"".join(state["chunks"])
                try:
                    payload = json.loads(payload_raw.decode("utf-8")) if payload_raw else {}
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = None
                if payload is None:
                    hdrs = _drop_content_length(state["start_headers"])
                    await send({"type": "http.response.start", "status": state["status"], "headers": hdrs})
                    await send({"type": "http.response.body", "body": payload_raw})
                    return
                detail = payload.get("detail", payload) if isinstance(payload, dict) else payload
                if isinstance(payload, dict) and is_agent_error_shape(detail):
                    out = payload
                else:
                    shaped = translate_detail(state["status"], detail)
                    out = dict(payload) if isinstance(payload, dict) else {}
                    out["detail"] = shaped
                new_body = json.dumps(out, ensure_ascii=False).encode("utf-8")
                hdrs = _drop_content_length(state["start_headers"])
                hdrs.append((b"content-length", str(len(new_body)).encode("latin-1")))
                await send({"type": "http.response.start", "status": state["status"], "headers": hdrs})
                await send({"type": "http.response.body", "body": new_body})
                return
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # 内层未捕获异常：BaseHTTPMiddleware 不产生响应，本层就年造形状错误。
            if state["status"] is not None:
                raise  # 已经发过响应，不能重复发
            status = getattr(exc, "status_code", 500) or 500
            raw_detail = getattr(exc, "detail", None)
            if isinstance(raw_detail, dict) and is_agent_error_shape(raw_detail):
                shaped = raw_detail
            else:
                shaped = translate_detail(status, raw_detail if raw_detail else "Internal Server Error")
            body = json.dumps({"detail": shaped}, ensure_ascii=False).encode("utf-8")
            await send({"type": "http.response.start", "status": status,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode("latin-1"))]})
            await send({"type": "http.response.body", "body": body})
            raise


def _drop_content_length(headers):
    return [(k, v) for k, v in (headers or []) if k != b"content-length"]


# 纯 ASGI 中间件（类形态）。注册位置决定包裹关系：先注册 = 更外层。这里在
# protect_api_origin（后注册、更内层）之外，守卫拦下的 403 也会流经本层——
# 但守卫对 agent 流量不会带 X-Agent-Project 拦截成功的情况，互不影响。
app.add_middleware(ShapeAgentToolErrorsMiddleware)


class StorageRecoveryMiddleware:
    """#345：允许显式列出的恢复入口；普通 GET 也可能创建默认库或生成缓存。"""

    read_paths = frozenset({
        "/", "/api/healthz", "/api/app-info", "/api/global-settings",
        "/api/global-settings/preferences", "/api/config/data-diagnostics",
    })

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope, receive, send):
        if STORAGE_RECOVERY_ERROR is not None:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1013})
                return
            if scope["type"] == "http":
                path = scope["path"].rstrip("/") or "/"
                if scope["method"] not in {"GET", "HEAD"} or not (path in self.read_paths or path.startswith("/static/")):
                    response = JSONResponse(status_code=503, content={
                        "code": "storage_recovery_required", "detail": storage_recovery_message(),
                    })
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def storage_recovery_message():
    return f"{STORAGE_RECOVERY_ERROR}。存储操作已停用；请恢复原路径下的有效配置，再重启 Firefly。"


app.add_middleware(StorageRecoveryMiddleware)


def api_guard_covers(path: str) -> bool:
    """#342 同源守卫的覆盖谓词（tests/test_api_same_origin_guard.py 路由表遍历验证）。"""
    normalized = path.rstrip("/")
    return normalized == "/api" or normalized.startswith("/api/")


@app.middleware("http")
async def protect_api_origin(request: Request, call_next):
    # #342：/api* 全方法同源守卫——写请求、敏感读、OPTIONS 预检一体覆盖，
    # 新增路由自动在范围内（路由表遍历测试 tests/test_api_same_origin_guard.py 钉住）。
    # 口径 = ensure_agent_same_origin（#240）：Host 必须在白名单（默认回环，
    # FIREFLY_ALLOWED_HOSTS 可扩）；有 Origin/Referer 必须与应用来源精确匹配；
    # 没有则按本机程序化客户端（MCP / pi sidecar / UXP）放行——画布 agent 与
    # photoshop 路由另有传输层回环校验（_ensure_photoshop_loopback）兜底，
    # 旧中间件对 photoshop round-trip 的特判已被本口径吸收。
    path = request.url.path
    if api_guard_covers(path):
        try:
            ensure_agent_same_origin(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    if path.rstrip("/") == "/api/project-library/import" and request.method == "POST":
        try:
            content_length = int(request.headers.get("content-length") or 0)
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "请求体大小无效"})
        if content_length > FLY_MAX_REQUEST_BYTES:
            return JSONResponse(status_code=413, content={"detail": "Fly 项目包超过 20GB 安全限制"})
    return await call_next(request)


def load_asset_library():
    lib = firefly_json_io.read_global_json(ASSET_LIBRARY_PATH, dict)
    if lib is None:
        lib = default_asset_library()
        save_asset_library(lib)
        return lib
    # #212: 默认库历史名一次性迁移后回写一次磁盘，使存量数据与界面收敛
    migrated = any(isinstance(l, dict) and str(l.get('id')) == 'default' and str(l.get('name')) in DEFAULT_LIBRARY_LEGACY_NAMES for l in lib.get('libraries') or [])
    lib = normalize_asset_library(lib)
    if migrated:
        save_asset_library(lib)
    return lib




def save_asset_library(lib):
    with CANVAS_LOCK:
        firefly_json_io.read_global_json(ASSET_LIBRARY_PATH, dict)
        lib = normalize_asset_library(lib)
        sort_asset_library_items(lib)
        lib["updated_at"] = now_ms()
        # #345：以前 open("w") 先截断再 dump，中途死掉就是一个 0 字节的资源库。
        firefly_json_io.write_json_atomic(ASSET_LIBRARY_PATH, lib)
    if GLOBAL_LOOP:
        asyncio.run_coroutine_threadsafe(manager.broadcast_asset_library_updated(int(lib["updated_at"])), GLOBAL_LOOP)









































def project_store_call(method_name: str, *args, **kwargs):
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = FIREFLY_PROJECT_STORE
        return getattr(store, method_name)(*args, **kwargs)






def _agent_apply_mutations(project_id: str, mutations: List[Dict[str, Any]], *, retries: int = 8) -> Dict[str, Any]:
    """Apply agent-visible state changes against the latest project revision."""
    last_conflict: Optional[RevisionConflict] = None
    for _attempt in range(max(1, retries)):
        opened = project_store_call("open_project", project_id)
        try:
            result = project_store_call(
                "apply_mutations",
                project_id,
                mutations,
                base_revision=int(opened["canvas"].get("revision") or 0),
            )
            project_store_call("flush", project_id)
            return result
        except RevisionConflict as exc:
            last_conflict = exc
            continue
    if last_conflict is not None:
        raise last_conflict
    raise ProjectStoreError("Agent 项目状态无法保存")



def _agent_set_task_node(project_id: str, task_id: str, **changes: Any) -> Optional[Dict[str, Any]]:
    for _attempt in range(8):
        opened = project_store_call("open_project", project_id)
        current = _agent_find_task_node(opened["canvas"], task_id)
        if not current:
            return None
        updated = copy.deepcopy(current)
        updated.update(copy.deepcopy(changes))
        updated["updated_at"] = now_ms()
        try:
            _agent_apply_mutations(project_id, [{"op": "upsert_node", "node": updated}], retries=1)
            return updated
        except RevisionConflict:
            continue
    raise ProjectStoreError(f"Agent 任务 {task_id} 状态保存冲突，状态需要恢复")


def _agent_mark_recovered_uncertain(project_id: str, agent_id: str, plan: Mapping[str, Any], node: Mapping[str, Any]) -> None:
    """Close an in-flight provider call after a process crash without retrying it."""
    task_id = str(node.get("task_id") or node.get("id") or "")
    execution_id = str(node.get("execution_id") or "")
    plan_id = str(plan.get("plan_id") or node.get("plan_id") or "")
    if not task_id or not execution_id or not plan_id:
        return
    detail = "应用重启时在线调用状态未知；为避免重复计费，未自动重试，请重新生成计划"
    try:
        _agent_set_task_node(project_id, task_id, status="uncertain", uncertain=True, completed_at=now_ms(), error=detail)
        _agent_mark_task_terminal(
            project_id, agent_id, plan_id, execution_id, task_id, "uncertain", uncertain=True, error=detail,
        )
        project_store_call("flush", project_id)
    except Exception:
        # Recovery is best effort; leave the durable error for the next startup
        # scan rather than silently presenting a successful task.
        pass






























def _photoshop_persist_table_locked(project_id: str) -> None:
    """把项目的当前往返请求表落盘（issue #95）。调用方必须持有 PHOTOSHOP_ROUND_TRIP_LOCK。"""
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = FIREFLY_PROJECT_STORE
    if store is None:
        return
    table = {
        request_id: copy.deepcopy(record)
        for request_id, record in PHOTOSHOP_ROUND_TRIP_REQUESTS.items()
        if str(record.get("project_id")) == str(project_id)
    }
    try:
        store.save_photoshop_round_trips(str(project_id), table)
    except (OSError, ValueError, ProjectStoreError) as exc:
        logger.warning(f"Photoshop 往返请求表落盘失败: {exc}")


def _photoshop_recover_round_trips() -> int:
    """启动对账（issue #95）：把各项目的往返请求表加载回内存并修复状态。

    - 未过期 pending：原样恢复（PS 端可继续调 return）；
    - processing（进程在提交中途崩溃）：若画布已存在该 request_id 的结果节点
      → 补记 returned（提交成功但状态未及更新）；否则回退 pending 允许 PS 端重试；
    - 超龄 pending 标记 expired；超保留期的终态丢弃。
    返回有落盘修正的项目表数量。
    """
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = FIREFLY_PROJECT_STORE
    if store is None:
        return 0
    now_value = now_ms()
    recovered = 0
    with PHOTOSHOP_ROUND_TRIP_LOCK:
        for project in store.list_projects():
            project_id = str(project.get("id") or "")
            if not project_id:
                continue
            try:
                table = store.load_photoshop_round_trips(project_id)
            except (OSError, ValueError) as exc:
                logger.warning(f"项目 {project_id} 往返请求表加载失败: {exc}")
                continue
            if not table:
                continue
            # 直接读画布文件（不走 open_project）：避免启动时预热全部画布缓存、
            # 也避免触发画布损坏自动重写副作用。
            committed_by_request: Dict[str, Dict[str, Any]] = {}
            try:
                canvas = json.loads((store.root / project_id / "canvas.json").read_text(encoding="utf-8"))
                for node in canvas.get("nodes") or []:
                    if isinstance(node, dict) and str(node.get("type") or "") == "ps_edit_result" and node.get("request_id"):
                        committed_by_request[str(node["request_id"])] = node
            except (OSError, ValueError, json.JSONDecodeError):
                pass
            keep: Dict[str, Dict[str, Any]] = {}
            dirty = False
            for request_id, raw_record in table.items():
                record = copy.deepcopy(raw_record)
                record["project_id"] = project_id
                record["request_id"] = request_id
                state = record.get("state")
                if state == "processing":
                    node = committed_by_request.get(request_id)
                    if node is not None:
                        image = next((im for im in node.get("images") or [] if isinstance(im, dict) and im.get("asset_id")), None)
                        record.update({
                            "state": "returned",
                            "returned_at": now_value // 1000,
                            "result_node_id": str(node.get("id") or ""),
                            "result_media_id": str(image.get("asset_id") or "") if image else "",
                        })
                    else:
                        record["state"] = "pending"
                    state = record["state"]
                    dirty = True
                if state == "pending" and now_value >= int(record.get("expires_at_ms") or 0):
                    record["state"] = "expired"
                    state = "expired"
                    dirty = True
                if state == "returned":
                    terminal_at = int(record.get("returned_at") or 0) * 1000 or int(record.get("expires_at_ms") or 0)
                else:
                    terminal_at = int(record.get("expires_at_ms") or 0)
                if state in {"returned", "expired"} and now_value - terminal_at > PHOTOSHOP_ROUND_TRIP_RETENTION_MS:
                    dirty = True
                    continue
                if state != raw_record.get("state"):
                    dirty = True
                keep[request_id] = record
            if dirty or len(keep) != len(table):
                store.save_photoshop_round_trips(project_id, keep)
            PHOTOSHOP_ROUND_TRIP_REQUESTS.update({key: copy.deepcopy(value) for key, value in keep.items()})
            if dirty or len(keep) != len(table):
                recovered += 1
        _photoshop_prune_requests_locked(now_value)
    return recovered


def project_conversation_durable_path(project_id: str, node_id: str, request_id: str) -> Path:
    """Keep paid adapter outcomes outside canvas JSON but inside the owning project."""
    with PROJECT_LIBRARY_SWITCH_LOCK:
        store = FIREFLY_PROJECT_STORE
    if store is None:
        raise ProjectStoreError("项目存储尚未初始化")
    project_root = store._project_directory(str(project_id))
    digest = hashlib.sha256(f"{project_id}\0{node_id}\0{request_id}".encode("utf-8")).hexdigest()
    return store._safe_project_path(project_root, f".conversation-tasks/{digest}.json")



def forget_project_conversation_durable(project_id: str, node_id: str, request_id: str) -> None:
    try:
        with project_lifecycle_lock(str(project_id)):
            path = project_conversation_durable_path(project_id, node_id, request_id)
            path.unlink(missing_ok=True)
            try:
                path.parent.rmdir()
            except OSError:
                pass
    except (ProjectStoreError, OSError):
        pass


def schedule_project_conversation_task(
    project_id: str,
    node_id: str,
    request_id: str,
    *,
    adapter=None,
    recover_fifo: bool = False,
    canvas: Optional[Dict[str, Any]] = None,
) -> bool:
    runner = PROJECT_CONVERSATION_RUNNER
    if runner is None:
        return False
    if recover_fifo:
        try:
            opened = project_store_call("open_project", project_id)
            canvas = opened["canvas"]
            conversation = conversation_node_by_id(canvas, node_id)
            pending = next((
                item for item in (conversation or {}).get("messages") or []
                if is_registered_conversation_user_message(item)
                and item.get("status") == "pending"
                and str(item.get("request_id") or "")
            ), None)
            if pending is None:
                return False
            request_id = str(pending["request_id"])
        except (ProjectNotFound, ProjectStoreError):
            return False
    captured_adapter = adapter if adapter is not None else project_conversation_adapter
    return runner.submit(
        project_id,
        node_id,
        request_id,
        adapter=captured_adapter,
        allow_persisted_overage=recover_fifo,
        pending_keys=conversation_pending_task_keys(project_id, canvas=canvas) if canvas is not None else None,
    )


async def merge_project_conversation_result(
    project_id: str,
    node_id: str,
    request_id: str,
    *,
    user_message_id: str = "",
    assistant: Optional[Dict[str, Any]] = None,
    error: Optional[Exception] = None,
) -> Optional[Dict[str, Any]]:
    for _attempt in range(8):
        opened = await asyncio.to_thread(project_store_call, "open_project", project_id)
        current_canvas = opened["canvas"]
        conversation = conversation_node_by_id(current_canvas, node_id)
        if not isinstance(conversation, dict):
            return {}
        current_messages = [item for item in conversation.get("messages") or [] if isinstance(item, dict)]
        def is_target_user(item):
            if not is_registered_conversation_user_message(item):
                return False
            if user_message_id:
                return str(item.get("id") or "") == str(user_message_id)
            return str(item.get("request_id") or "") == request_id
        user_index = next(
            (
                index for index, item in enumerate(current_messages)
                if is_target_user(item)
            ),
            None,
        )
        if user_index is None:
            return {}
        if any(item.get("role") == "assistant" and str(item.get("request_id") or "") == request_id for item in current_messages):
            return conversation_task_snapshot(current_canvas, node_id, request_id)
        updated_node = copy.deepcopy(conversation)
        updated_messages = [item for item in updated_node.get("messages") or [] if isinstance(item, dict)]
        user = updated_messages[user_index]
        if error is not None:
            message = conversation_error_message(error)
            user.update({"status": "failed", "error": message, "failed_at": now_ms()})
            assistant_message = {
                "id": uuid.uuid4().hex,
                "role": "assistant",
                "status": "failed",
                "request_id": request_id,
                "text": f"对话任务失败：{message}",
                "error": message,
                "references": [],
                "created_at": now_ms(),
            }
        else:
            user.update({"status": "completed", "completed_at": now_ms()})
            assistant_message = copy.deepcopy(assistant or {})
        updated_messages.insert(user_index + 1, assistant_message)
        updated_node["messages"] = updated_messages[-500:]
        try:
            await asyncio.to_thread(
                project_store_call,
                "apply_mutations",
                project_id,
                [{"op": "upsert_node", "node": updated_node}],
                base_revision=int(current_canvas.get("revision") or 0),
            )
            await asyncio.to_thread(project_store_call, "flush", project_id)
            saved = await asyncio.to_thread(project_store_call, "open_project", project_id)
            await manager.broadcast_canvas_updated(project_id, int(saved["canvas"].get("updated_at") or now_ms()))
            return conversation_task_snapshot(saved["canvas"], node_id, request_id)
        except RevisionConflict:
            continue
    return None




logging.getLogger("uvicorn.access").addFilter(QuietAccessLogFilter())

FIREFLY_PROJECT_STORE: Optional[ProjectStore] = None

PROJECT_MEDIA_IMPORT_MAX_PER_PROJECT = 8

PROJECT_CONVERSATION_RUNNER: Optional["ProjectConversationTaskRunner"] = None

PROJECT_CONVERSATION_MAX_PENDING = 32

PROJECT_CONVERSATION_MAX_PER_PROJECT = 8

PROJECT_CONVERSATION_MAX_PER_NODE = 4

PROJECT_CONVERSATION_MAX_IMAGE_REFERENCES = 8

PROJECT_CONVERSATION_MEDIA_MAX_FILE_BYTES = 16 * 1024 * 1024

PROJECT_CONVERSATION_MEDIA_MAX_TOTAL_BYTES = 32 * 1024 * 1024

PROJECT_CONVERSATION_IMAGE_MAX_PIXELS = 24_000_000

PROJECT_GENERATED_VIDEO_MAX_BYTES = 1024 * 1024 * 1024

PROJECT_AGENT_MAX_PENDING = 32

PROJECT_AGENT_MAX_PER_NODE = 8

# 单条 agent（CLI）任务的等待上限：15 分钟，自设上限（上游 CLI 无 SLA）；由 app/services/agents.py 经 _svc._main() 动态读取。
# 默认生图适配器到点只停止等待、任务转 uncertain，不取消已发出的付费请求（#731）；其他适配器仍被 wait_for 取消。
PROJECT_AGENT_TASK_TIMEOUT_SECONDS = 15 * 60

agent_image_adapter = None

agent_video_adapter = None

local_edit_adapter = project_local_edit_online_adapter

# #704：蒙版模式固定 Runware，不受 wire_local_edit_adapter 替换影响。
from app.services.local_edit_mask import runware_mask_local_edit as local_edit_mask_adapter  # noqa: E402

FLY_MAX_PACKAGE_BYTES = 20 * 1024 * 1024 * 1024

FLY_MAX_REQUEST_BYTES = FLY_MAX_PACKAGE_BYTES + 1024 * 1024

manager = ConnectionManager()

OUTPUT_DIR = os.path.join(RUNTIME_ROOT, "output")

ASSETS_DIR = os.path.join(RUNTIME_ROOT, "assets")

OUTPUT_INPUT_DIR = os.path.join(ASSETS_DIR, "input")

OUTPUT_OUTPUT_DIR = os.path.join(ASSETS_DIR, "output")

ASSET_LIBRARY_DIR = os.path.join(ASSETS_DIR, "library")

LOCAL_UPLOAD_DIR = os.path.join(ASSETS_DIR, "uploads")

HISTORY_FILE = os.path.join(RUNTIME_ROOT, "history.json")

API_ENV_FILE = os.path.join(RUNTIME_ROOT, "API", ".env")

DATA_DIR = os.path.join(RUNTIME_ROOT, "data")

CONVERSATION_DIR = os.path.join(DATA_DIR, "conversations")

CANVAS_DIR = os.path.join(DATA_DIR, "canvases")

MEDIA_PREVIEW_DIR = os.path.join(DATA_DIR, "media_previews")

ASSET_LIBRARY_PATH = os.path.join(DATA_DIR, "asset_library.json")

PROMPT_LIBRARY_PATH = os.path.join(DATA_DIR, "prompt_libraries.json")

API_PROVIDERS_FILE = os.path.join(DATA_DIR, "api_providers.json")

GLOBAL_SETTINGS_FILE = os.path.join(DATA_DIR, "global_settings.json")

SHARED_FOLDERS_FILE = os.path.join(DATA_DIR, "shared_folders.json")

GLOBAL_CONFIG_FILE = os.path.join(RUNTIME_ROOT, "global_config.json")

STORAGE_SETTINGS_FILE = os.path.join(DATA_DIR, "storage_settings.json")

DEFAULT_STORAGE_DIRS = {
    "upload": OUTPUT_INPUT_DIR,
    "generated": OUTPUT_OUTPUT_DIR,
    "local": LOCAL_UPLOAD_DIR,
}

STORAGE_RECOVERY_ERROR = None
try:
    apply_storage_settings()
except firefly_json_io.CorruptJSONFile as exc:
    STORAGE_RECOVERY_ERROR = exc
    logger.error(storage_recovery_message())

FIREFLY_PROJECT_STORE = None
if STORAGE_RECOVERY_ERROR is None:
    ensure_runtime_config_files()
    load_env_file()
    # #290：本地编辑适配器需要先加载 API/.env。
    wire_local_edit_adapter(sys.modules[__name__])
    FIREFLY_PROJECT_STORE = ProjectStore()

AI_BASE_URL = os.getenv("COMFLY_BASE_URL", "https://ai.comfly.chat").rstrip("/")

PROJECT_VIDEO_REFERENCE_INLINE_MAX_BYTES = int(os.getenv("PROJECT_VIDEO_REFERENCE_INLINE_MAX_BYTES", str(64 * 1024 * 1024)))

CHAT_MODELS = model_list("CHAT_MODELS", CHAT_MODEL, ["gpt-4o-mini", "gemini-3.1-flash-image-preview-2k"])

IMAGE_MODELS = model_list("IMAGE_MODELS", IMAGE_MODEL, ["nano-banana-pro"])

VIDEO_MODELS = model_list("VIDEO_MODELS", "veo3-fast", [
    # —— Veo 系列 ——
    "veo2", "veo2-fast", "veo2-pro",
    "veo3", "veo3-fast", "veo3-pro",
    "veo3.1", "veo3.1-fast", "veo3.1-quality", "veo3.1-lite",
    # —— Sora ——
    "sora-2", "sora-2-pro",
    # —— 阿里 通义万相 ——
    "wan2.6-t2v", "wan2.6-i2v",
    "wan2.5-t2v-preview", "wan2.5-i2v-preview",
    "wan2.2-t2v-plus", "wan2.2-i2v-plus", "wan2.2-i2v-flash",
    # —— 火山 豆包 Seedance ——
    "doubao-seedance-2-0-260128",
    "doubao-seedance-2-0-fast-260128",
    "doubao-seedance-1-5-pro-251215",
    "doubao-seedance-1-0-pro-250528",
    "doubao-seedance-1-0-lite-t2v-250428",
    "doubao-seedance-1-0-lite-i2v-250428",
])

if STORAGE_RECOVERY_ERROR is None:
    for directory in (OUTPUT_DIR, ASSETS_DIR, OUTPUT_INPUT_DIR, OUTPUT_OUTPUT_DIR,
                      ASSET_LIBRARY_DIR, LOCAL_UPLOAD_DIR, CONVERSATION_DIR, CANVAS_DIR):
        os.makedirs(directory, exist_ok=True)
    app.mount("/output", MediaStaticFiles(directory=OUTPUT_DIR), name="output")
    app.mount("/assets", MediaStaticFiles(directory=ASSETS_DIR), name="assets")

PROJECTS_PATH = os.path.join(DATA_DIR, "projects.json")

ASSET_CLASSIFICATION_PROMPT_FILE = os.path.join(DATA_DIR, "asset_classification_prompt.txt")

agent_image_adapter = project_agent_default_image_adapter

agent_video_adapter = project_agent_default_video_adapter


# ---- router registration ----
from app.routers import root as _r_root
app.include_router(_r_root.router)
from app.routers import api_ai as _r_api_ai
app.include_router(_r_api_ai.router)
from app.routers import api_app_info as _r_api_app_info
app.include_router(_r_api_app_info.router)
from app.routers import api_health as _r_api_health
app.include_router(_r_api_health.router)
from app.routers import api_asset_classification_prompt as _r_api_asset_classification_prompt
app.include_router(_r_api_asset_classification_prompt.router)
from app.routers import api_asset_library as _r_api_asset_library
app.include_router(_r_api_asset_library.router)
from app.routers import api_canvas_assets as _r_api_canvas_assets
app.include_router(_r_api_canvas_assets.router)
from app.routers import api_canvas_image_tasks as _r_api_canvas_image_tasks
app.include_router(_r_api_canvas_image_tasks.router)
from app.routers import api_canvas_llm as _r_api_canvas_llm
app.include_router(_r_api_canvas_llm.router)
from app.routers import api_chat_media as _r_api_chat_media
app.include_router(_r_api_chat_media.router)
from app.routers import api_canvas_video as _r_api_canvas_video
app.include_router(_r_api_canvas_video.router)
from app.routers import api_canvases as _r_api_canvases
app.include_router(_r_api_canvases.router)

from app.routers import api_excel_import as _r_api_excel_import
app.include_router(_r_api_excel_import.router)
from app.routers import api_excel_expand as _r_api_excel_expand
app.include_router(_r_api_excel_expand.router)
from app.routers import api_excel_collect as _r_api_excel_collect
app.include_router(_r_api_excel_collect.router)
from app.routers import api_cloud_video as _r_api_cloud_video
app.include_router(_r_api_cloud_video.router)
from app.routers import api_codex as _r_api_codex
app.include_router(_r_api_codex.router)
from app.routers import api_agent_tools as _r_api_agent_tools
app.include_router(_r_api_agent_tools.router)
app.include_router(_r_api_agent_tools.generate_router)
app.include_router(_r_api_agent_tools.video_router)
app.include_router(_r_api_agent_tools.media_router)
app.include_router(_r_api_agent_tools.viewport_router)
app.include_router(_r_api_agent_tools.confirm_router)
from app.routers.api_agent_chat import router as _agent_chat_router
app.include_router(_agent_chat_router)
from app.routers.api_agent_plan import router as _agent_plan_router
app.include_router(_agent_plan_router)
from app.routers import api_agent_ops as _r_api_agent_ops
app.include_router(_r_api_agent_ops.router)
from app.routers import api_mcp as _r_api_mcp
app.include_router(_r_api_mcp.router)
from app.routers import api_agent_nodes as _r_api_agent_nodes
app.include_router(_r_api_agent_nodes.router)
from app.routers import api_config as _r_api_config
app.include_router(_r_api_config.router)

from app.routers import api_download_output as _r_api_download_output
app.include_router(_r_api_download_output.router)
from app.routers import api_gemini_cli as _r_api_gemini_cli
app.include_router(_r_api_gemini_cli.router)
from app.routers import api_global_settings as _r_api_global_settings
app.include_router(_r_api_global_settings.router)
from app.routers import api_global_tasks as _r_api_global_tasks
app.include_router(_r_api_global_tasks.router)

from app.routers import api_image_jpeg as _r_api_image_jpeg
app.include_router(_r_api_image_jpeg.router)
from app.routers import api_image_params as _r_api_image_params
app.include_router(_r_api_image_params.router)
from app.routers import api_image_task_query as _r_api_image_task_query
app.include_router(_r_api_image_task_query.router)
from app.routers import api_local_assets as _r_api_local_assets
app.include_router(_r_api_local_assets.router)
from app.routers import api_media_preview as _r_api_media_preview
app.include_router(_r_api_media_preview.router)
from app.routers import api_models as _r_api_models
app.include_router(_r_api_models.router)
from app.routers import api_online_image as _r_api_online_image
app.include_router(_r_api_online_image.router)
from app.routers import api_ocr as _r_api_ocr
app.include_router(_r_api_ocr.router)
from app.routers import api_project_library as _r_api_project_library
# Resolve live callbacks from the app serving this request, even if another app imported the router first.
app.state.project_media_preview_dependencies = lambda: (project_store_call, generate_video_preview_image)
app.state.project_media_copy_dependencies = lambda: (project_store_call, LOCAL_UPLOAD_DIR)
app.include_router(_r_api_project_library.router)
from app.routers import api_project_undo as _r_api_project_undo
app.include_router(_r_api_project_undo.router)
from app.routers import api_project_annotations as _r_api_project_annotations
app.include_router(_r_api_project_annotations.router)
from app.routers import api_project_usage as _r_api_project_usage
app.include_router(_r_api_project_usage.router)
from app.routers import api_projects as _r_api_projects
app.include_router(_r_api_projects.router)
from app.routers import api_search as _r_api_search
app.include_router(_r_api_search.router)
from app.routers import api_prompt_libraries as _r_api_prompt_libraries
app.include_router(_r_api_prompt_libraries.router)
from app.routers import api_providers as _r_api_providers
app.include_router(_r_api_providers.router)
from app.routers import api_queue_status as _r_api_queue_status
app.include_router(_r_api_queue_status.router)
from app.routers import api_runninghub as _r_api_runninghub
app.include_router(_r_api_runninghub.router)
from app.routers import api_service_restart as _r_api_service_restart
app.state.restart_service = None
app.state.exit_service = None
app.state.desktop_control_token = None
app.state.service_restart_pending = False
app.state.service_save_check_active = False
app.state.service_save_challenges = {}
app.state.service_writes = 0
app.state.service_uploads = set()
app.state.restart_project_store = lambda: FIREFLY_PROJECT_STORE
app.add_middleware(_r_api_service_restart.ServiceUploadActivity)
app.add_middleware(_r_api_service_restart.ServiceStopAdmission)
app.include_router(_r_api_service_restart.router)
from app.routers import api_shared_folders as _r_api_shared_folders
# A cached router can serve another composed app; resolve this application's current file at request time.
app.state.shared_folders_path = lambda: SHARED_FOLDERS_FILE
app.include_router(_r_api_shared_folders.router)
from app.routers import api_smart_canvas as _r_api_smart_canvas
app.include_router(_r_api_smart_canvas.router)
from app.routers import api_storage_files as _r_api_storage_files
app.include_router(_r_api_storage_files.router)
from app.routers import api_storage_settings as _r_api_storage_settings
app.include_router(_r_api_storage_settings.router)
from app.routers import api_temp_sh as _r_api_temp_sh
app.include_router(_r_api_temp_sh.router)
from app.routers import api_view as _r_api_view
app.include_router(_r_api_view.router)
from app.routers import startup as _r_startup
app.include_router(_r_startup.router)
from app.routers import unknown as _r_unknown
app.include_router(_r_unknown.router)
from app.routers import ws_stats as _r_ws_stats
app.include_router(_r_ws_stats.router)

# ---- compatibility re-exports from app.core (auto-generated) ----
from app.core import (AGENT_ACTIONS, AGENT_EDIT_KEYWORDS, AGENT_IMAGE_KEYWORDS, AGNES_DEFAULT_VIDEO_MODELS, AIReference, AI_API_KEY, AI_REQUEST_TIMEOUT, APIMART_IMAGE_INITIAL_POLL_DELAY, APIMART_IMAGE_POLL_INTERVAL, APIMART_IMAGE_TASK_TIMEOUT, APIMART_UPLOAD_RETRY_ATTEMPTS, API_ENV_LOCK, APP_VERSION, ASSET_CLASSIFICATION_DIMENSION_NAMES, ASSET_CLASSIFICATION_PROMPT, AVATAR_LEGACY_FLAT_FIELDS, AVATAR_SUPPORTED_PLATFORMS, AVATAR_TASK_DONE_STATUSES, AVATAR_TASK_FAIL_STATUSES, ApiProviderPayload, AssetAvatarRegisterRequest, AssetLibraryAddRequest, AssetLibraryBatchAddRequest, AssetLibraryBatchCropRequest, AssetLibraryBatchDeleteRequest, AssetLibraryBatchMoveRequest, AssetLibraryCategoryRequest, AssetLibraryClassifyRequest, AssetLibraryRenameRequest, AssetLibraryRequest, BASE_DIR, Base64UploadRequest, CANVAS_COLORS, CANVAS_LOCK, CANVAS_TASKS, CANVAS_TASK_LOCK, CANVAS_TRASH_RETENTION_MS, CHAT_ATTACHMENT_MAX, CHAT_MODEL, CHAT_RATIO_SIZE_OPTIONS, CLIENT_ID, CN_NUMERAL_MAP, CODEX_DEFAULT_CHAT_MODELS, CODEX_DEFAULT_IMAGE_MODELS, CONVERSATION_LOCK, CanvasAssetCheckRequest, CanvasAssetDownloadRequest, CanvasCreateRequest, CanvasLLMRequest, CanvasMetaUpdate, CanvasMutationBatch, CanvasSaveRequest, CanvasVideoRequest, CloudVideoUploadRequest, CodexHelpRequest, DEFAULT_PROJECT_ID, DeleteCanvasLogRequest, EXCEL_MAX_COLS_PER_ROW, EXCEL_MAX_ROWS_PER_SHEET, EXCEL_MAX_SHEETS, FIELD_LABELS, FIREFLY_REPO_URL, FIXED_PROTOCOL_PROVIDER_IDS, FLY_IMPORT_UPLOAD_LOCK, FireflyProjectCreateRequest, GEMINI_CLI_DEFAULT_CHAT_MODELS, GEMINI_CLI_DEFAULT_IMAGE_MODELS, GEMINI_IMAGE_ASPECT_RATIOS, GLOBAL_CONFIG_LOCK, GLOBAL_LOOP, GPT_IMAGE2_MAX_EDGE, GPT_IMAGE2_MAX_PIXELS, GPT_IMAGE2_MIN_PIXELS, GeminiCliHelpRequest, GlobalPreferencesPayload, HISTORY_LOCK, IMAGE_BASE64_KEY_HINTS, IMAGE_CONTAINER_KEY_HINTS, IMAGE_MODEL, IMAGE_OUTPUT_KEY_HINTS, IMAGE_PARAM_RATIOS, IMAGE_PARAM_RESOLUTIONS, IMAGE_POLL_INTERVAL, IMAGE_TASK_FAILED_STATUSES, IMAGE_TASK_SUCCESS_STATUSES, IMAGE_TASK_TIMEOUT, ImageTaskQueryRequest, IncompatibleGenerationParameterError, LINGJING_DEFAULT_BASE_URL, LLM_MESSAGE_MAX_LENGTH, LOAD_LOCK, LOCAL_IMAGE_IMPORT_EXTS, LOCAL_IMAGE_IMPORT_MAX_BYTES, LOCKED_RECOMMENDED_PROVIDER_RULES, LimitedFlyMultipartParser, LocalAssetCaptionRequest, LocalAssetCaptionSaveRequest, LocalAssetClassifyRequest, LocalAssetFolderRequest, LocalAssetRenameRequest, LocalAssetUrlImportItem, LocalAssetUrlImportRequest, LocalImageImportRequest, MAX_ATTACHMENT_TEXT_CHARS, MAX_HISTORY_MESSAGES, MODELSCOPE_API_KEY, MODELSCOPE_CHAT_BASE_URL, MODELSCOPE_CHAT_MODELS, MODELSCOPE_DEFAULTS_VERSION, MODELSCOPE_DEFAULT_CHAT_MODEL, MODELSCOPE_DEFAULT_CHAT_MODELS, MODELSCOPE_DEFAULT_IMAGE_MODEL, MODELSCOPE_DEFAULT_IMAGE_MODELS, MODELSCOPE_DEFAULT_LORAS, NEXT_TASK_ID, ONLINE_IMAGE_PROMPT_MAX_LENGTH, ONLINE_IMAGE_REFERENCE_MAX, ONLINE_VIDEO_REFERENCE_MAX, OnlineImageRequest, PER_MODEL_PROTOCOL_OPTIONS, PHOTOSHOP_ROUND_TRIP_LOCK, PHOTOSHOP_ROUND_TRIP_MAX_MEDIA_BYTES, PHOTOSHOP_ROUND_TRIP_MAX_REQUESTS, PHOTOSHOP_ROUND_TRIP_REQUESTS, PHOTOSHOP_ROUND_TRIP_RETENTION_MS, PROJECT_AGENT_ADMISSION_LOCK, PROJECT_AGENT_EXECUTION_LOCKS, PROJECT_AGENT_EXECUTION_LOCKS_GUARD, PROJECT_AGENT_FUTURES, PROJECT_AGENT_MAX_PER_PROJECT, PROJECT_AGENT_RECOVERY_LOCK, PROJECT_AGENT_RUNNING_IDS, PROJECT_AGENT_TASKS, PROJECT_AGENT_TASKS_LOCK, PROJECT_CONVERSATION_MAX_AUDIO_REFERENCES, PROJECT_CONVERSATION_MAX_VIDEO_REFERENCES, PROJECT_CONVERSATION_READY_RESULTS, PROJECT_CONVERSATION_TASKS, PROJECT_CONVERSATION_TASKS_LOCK, PROJECT_IMAGE_GENERATION_EXECUTOR, PROJECT_IMAGE_GENERATION_FUTURES, PROJECT_IMAGE_GENERATION_MAX_PENDING, PROJECT_IMAGE_GENERATION_MAX_PER_PROJECT, PROJECT_IMAGE_GENERATION_ORPHANS, PROJECT_LIBRARY_MIGRATION_ACTIVE, PROJECT_LIBRARY_SWITCH_LOCK, PROJECT_LIFECYCLE_LOCKS, PROJECT_LIFECYCLE_LOCKS_GUARD, PROJECT_MEDIA_ADAPTER_PROJECT, PROJECT_MEDIA_ADAPTER_SCHEME, PROJECT_MEDIA_IMPORT_ACCEPTING, PROJECT_MEDIA_IMPORT_EXECUTOR, PROJECT_MEDIA_IMPORT_FUTURES, PROJECT_MEDIA_IMPORT_MAX_PENDING, PROJECT_MEDIA_IMPORT_SHUTTING_DOWN, PROJECT_MEDIA_IMPORT_TASKS, PROJECT_MEDIA_IMPORT_TASKS_LOCK, PROJECT_VIDEO_CANDIDATE_INCOMPATIBLE_KEY, PROJECT_VIDEO_GENERATION_FUTURES, PROJECT_VIDEO_GENERATION_ORPHANS, PROMPT_BUILTIN_CATEGORY_IDS, PROMPT_TEMPLATE_EN, PROMPT_TEMPLATE_PATHS, PROVIDER_ID_RE, PUBLIC_BASE_URL, PUBLIC_MEDIA_BASE_URL, PhotoshopRoundTripCreateRequest, PhotoshopRoundTripReturnRequest, ProjectCreateRequest, ProjectHistoryDeleteRequest, ProjectImageGenerationRequest, ProjectLibraryChangeRequest, ProjectLocalEditRequest, ProjectMediaImportActive, ProjectMediaImportRequest, ProjectOriginalDeleteRequest, ProjectUpdateRequest, ProjectVideoGenerationRequest, PromptLibraryBatchDeleteRequest, PromptLibraryCategoryRequest, PromptLibraryItemRequest, PromptLibraryRequest, QUEUE, QUEUE_LOCK, QUIET_ACCESS_PATHS, QUIET_ACCESS_PREFIXES, QuietAccessLogFilter, REMOVED_PROVIDER_IDS, RESPONSES_POLL_INTERVAL, RESPONSES_POLL_MAX_SECONDS, RESPONSES_REJECT_STATUSES, RUNNINGHUB_DEFAULT_APPS, RUNNINGHUB_DEFAULT_BASE_URL, RUNNINGHUB_DEFAULT_IMAGE_MODELS, RUNNINGHUB_DEFAULT_VIDEO_MODELS, RUNNINGHUB_ENTRY_MODEL_RE, RUNNINGHUB_FALLBACK_CHAT_MODELS, RUNNINGHUB_FILE_HOST_REWRITES, RUNNINGHUB_LLM_BASE_URL, RUNNINGHUB_LLM_MODELS_URLS, RUNNINGHUB_MODEL_ENDPOINT_ALIASES, RUNNINGHUB_OPENAPI_BASE_URL, RUNNINGHUB_THUMBNAIL_EXTS, RUNTIME_ROOT, RunningHubSubmitRequest, RunningHubUploadAssetRequest, SEED_UINT32_MAX, SHARED_FOLDERS_LOCK, SHARED_MEDIA_EXTS, SHARED_SCAN_MAX_ENTRIES, STATIC_DIR, STATIC_PROMPT_TEMPLATE_MD, STATIC_RUNNINGHUB_API_PROVIDERS_FILE, STATIC_RUNNINGHUB_DIR, STATIC_RUNNINGHUB_MODEL_REGISTRY_FILE, STATIC_RUNNINGHUB_THUMBNAIL_DIR, STORAGE_IMAGE_EXTS, SUPPORTED_IMAGE_REQUEST_MODES, SUPPORTED_PROVIDER_PROTOCOLS, SYSTEM_PROMPT, SharedFolderImport, SharedFolderRegister, SmartCanvasGroupExportItem, SmartCanvasGroupExportRequest, TEXT_ATTACHMENT_EXTS, TempShUploadRequest, TestConnectionPayload, UPDATE_LOCK, VIDEO_POLL_TIMEOUT, VIDEO_PROMPT_MAX_LENGTH, VIDEO_TASK_FAILURE_STATUSES, VIDEO_TASK_SUCCESS_STATUSES, VIDEO_URL_KEYS, VOLCENGINE_ARK_ASSET_HOST, VOLCENGINE_ARK_ASSET_REGION, VOLCENGINE_ARK_ASSET_SERVICE, VOLCENGINE_ARK_ASSET_VERSION, VOLCENGINE_DEFAULT_BASE_URL, VOLCENGINE_DEFAULT_PROJECT_NAME, VOLCENGINE_DEFAULT_REGION, VOLCENGINE_MAX_EDGE, VOLCENGINE_MIN_EDGE, VOLCENGINE_MIN_PIXELS, VOLCENGINE_RATIO_CHOICES, XLSX_IMAGE_EXTS, _AGENT_FORBIDDEN_VALUE_TOKENS, _AGENT_IMAGE_PARAM_SCHEMA, _AGENT_PROMPT_PARAM_SCHEMA, _AGENT_TASK_INPUT_KEYS, _AGENT_VIDEO_PARAM_SCHEMA, _DOUBLE_EXT_MEDIA, _DOUBLE_EXT_RE, _MODELSCOPE_CONFIGURED_CHAT_MODELS, _agent_clean_params, _agent_find_task_node, _agent_forbidden_value, _agent_history_output, _agent_int_param, _agent_nodes_by_id, _agent_normalize_candidates, _agent_plan_from_node, _agent_public_task, _agent_recovery_payload, _app_main, _collect_video_url, _conversation_pending_task_keys_from_canvas, _ensure_photoshop_loopback, _local_upload_display_name, _local_upload_folder_node, _local_upload_kind_ext, _local_upload_rel_path, _local_upload_safe_file_stem, _local_upload_safe_folder_name, _offline_local_edit_adapter, _photoshop_protocol_error, _photoshop_public_request, _photoshop_reset_processing, _photoshop_validate_display_name, _photoshop_validate_media_type, _responses_wrap, _rh_field_cmp, _rh_natural_cmp, _safe_asset_tag, _sniff_image_ext, _sniff_image_ext_bytes, _storage_abs_path, _volc_hmac, _xlsx_cell_text, _xlsx_join_text, _xlsx_shared_strings, _xlsx_sheet_paths, _xml_local_name, _yuli_model_norm, acquire_fly_import_slot, agnes_video_dimensions, agnes_video_frame_count, antigravity_cli_winget_candidates, apimart_avatar_asset_type, apimart_size_resolution, apimart_upload_file_payload, apimart_upload_payload_from_bytes, apimart_upload_post, apimart_upload_raw_file_payload, apimart_veo31_aspect, apimart_veo31_duration, apimart_veo31_model, apimart_veo31_resolution, apimart_video_duration, apimart_video_size, apply_agnes_model_defaults, apply_locked_recommended_model_rules, apply_runninghub_system_thumbnails, apply_trusted_asset_prompt_index, asset_library_media_kind, asset_library_safe_extension, avatar_platform_for_provider, banana_image_request_params, banana_model_family, bearer_auth_value, build_image_param_fields, builtin_prompt_templates, canvas_asset_downloadable_url, canvas_asset_kind, canvas_asset_name, canvas_asset_url_value, canvas_has_pending_conversation, canvas_node_title, canvas_record, canvas_video_camera_fixed, canvas_video_project_media_values, chat_prompt_size_override, chat_provider_supports_audio, chat_requested_image_count, chat_split_parallel_prompts, chat_system_prompt, classify_upstream_model, codex_chat_prompt, codex_decode_output, codex_model_for_exec, codex_models_payload, codex_postprocess_image_to_requested_size, codex_timeout, collect_local_media_urls, compress_data_url_image, content_type_for_path, conversation_error_message, conversation_node_by_id, conversation_task_response, conversation_task_snapshot, current_app_version, defaultPromptTemplateCategories, default_api_providers, detect_image_request_mode, display_title, effective_image_request_mode, effective_protocol, ensure_project_image_generation_executor, ensure_project_media_import_executor, ensure_public_generation_target, ensure_same_origin_request, env_quote, extract_apimart_asset_url, extract_apimart_avatar_asset_uri, extract_canvas_assets, extract_image, extract_image_flexible, extract_images, extract_prompt_template_section, extract_task_id, extract_task_id_from_text, fetch_remote_media_bytes, filename_from_media_url, find_asset_category, find_asset_item_in_library, find_prompt_library, forget_project_conversation_ready_result, forget_project_conversation_task, friendly_chat_error_detail, friendly_image_error_detail, friendly_validation_error, gemini_cli_chat_prompt, gemini_cli_image_size_instruction, gemini_cli_image_timeout, gemini_cli_model, gemini_cli_models_payload, gemini_cli_parse_stdout, gemini_cli_reference_note, gemini_cli_text_from_raw, gemini_cli_timeout, gemini_image_config, gemini_model_name, gemini_supported_aspect_ratio, generated_image_filename, gpt_image_2_size_error_message, gpt_image_2_size_exceeds_supported, gpt_image_2_skill_access_token, gpt_image_2_skill_auth_json, gpt_image_2_skill_failure_message, gpt_image_2_skill_model_arg, gpt_image_2_skill_prompt_arg, gpt_image_2_skill_size_arg, heuristic_agent_decision, httpx_request_with_transient_retries, humanize_video_task_failure, image_has_alpha, image_path_to_data_url, image_payload_from_string, image_provider_model_ids, image_references, image_task_data, image_task_fail_reason, image_task_status, images_api_unsupported, invalid_video_image_preview, is_agnes_provider, is_antigravity_cli, is_apimart_provider, is_apimart_veo31_model, is_codex_provider, is_fhl_provider, is_gemini_cli_provider, is_gemini_provider, is_gpt_image_2_model, is_image_reference, is_lingjing_provider, is_private_asset_url, is_runninghub_provider, is_transient_tls_error, is_video_preview_file, is_volcengine_provider, is_volcengine_seedance2_model, is_volcengine_seedream_model, is_yuli_provider, iter_canvas_asset_values, latest_chat_image_refs, lingjing_openai_video_model, load_static_runninghub_provider, locked_recommended_provider_rule, log_net_error, looks_like_gemini_image_model, looks_like_generated_image_url, looks_like_html_response, looks_like_image_base64, looks_like_image_media_url, looks_like_vision_chat_model, mask_secret, merge_default_api_providers, merge_runninghub_entry_overlay, merge_runninghub_provider_with_static, merge_runninghub_system_entries, migrate_asset_item_registrations, model_list, model_list_from_values, modelscope_image_api_root, modelscope_size, normalize_available_models, normalize_canvas_color, normalize_canvas_kind, normalize_endpoint_override, normalize_gpt_image_2_size, normalize_image_request_mode, normalize_local_image_path, normalize_model_list, normalize_model_name_map, normalize_model_protocols, normalize_ms_loras, normalize_prompt_category_id, normalize_prompt_template_categories, normalize_provider, normalize_recommended_models, normalize_runninghub_entries, normalize_runninghub_entry, normalize_seed_uint32, normalize_volcengine_size, openai_compat_root_for_probe, origin_from_url, parse_agent_decision, parse_error_payload_text, parse_gpt_image_2_skill_output, parse_prompt_template_markdown, parse_size_pair, parse_upstream_models, post_openai_responses, post_openai_responses_stream, preferred_chat_model, preserve_runninghub_hidden_overrides, probe_openai_compat_bearer_endpoint, probe_openai_models_endpoint, probe_volcengine_auto_detect, probe_volcengine_task_endpoint, project_agent_execution_lock, project_agent_node, project_canvas_video_payload, project_conversation_ready_result, project_has_active_image_generation, project_has_active_media_import, project_has_active_video_generation, project_has_recoverable_conversation_sidecars, project_lifecycle_lock, project_media_adapter_project_id, project_media_adapter_reference, project_media_adapter_reference_from_url, project_record, project_video_candidate_preflight_incompatible_parameters, project_video_mark_candidate_incompatible, prompt_template_category, prompt_template_markdown_path, protocol_from_payload, provider_key_env, provider_protocol, provider_supports_avatar, public_media_url_suffix, public_project_media_import_task, read_text_attachment, read_xlsx_attachment, recommend_upstream_models, reload_env_globals, remember_project_conversation_ready_result, require_canvas_video_project_media_scope, require_online_image_project_media_scope, require_project_media_adapter_scope, require_project_media_values_scope, reserve_project_image_task, reserve_project_video_task, responses_image_size_instruction, responses_no_image_detail, responses_output_text_image, responses_proxy_tool_size, rewrite_runninghub_file_url, rh_default_value, rh_field_indexes, rh_field_kind, rh_field_role, rh_is_seed_like_name, rh_random_field_value, rh_sort_fields, route_openai_image_request, runninghub_apply_schema_defaults, runninghub_aspect_from_size, runninghub_configured_video_model_definition, runninghub_endpoint_alias_for_model, runninghub_endpoint_url, runninghub_entry_config_from_model, runninghub_entry_id, runninghub_extract_image, runninghub_extract_outputs, runninghub_extract_task_id, runninghub_fail_reason, runninghub_is_image_to_video, runninghub_model_display_name, runninghub_model_id, runninghub_openapi_base_url, runninghub_openapi_url, runninghub_output_ext, runninghub_query_status, runninghub_registry_fallback, runninghub_registry_items_from_raw, runninghub_registry_model_from_id, runninghub_registry_payload, runninghub_resolution_from_size, runninghub_schema_field, runninghub_schema_field_required, runninghub_schema_options, runninghub_schema_value, runninghub_size_for_aspect, runninghub_task_endpoint, runninghub_video_incompatible_parameters, runninghub_wallet_key_env, safe_user_id, sanitize_asset_name, sanitize_export_filename, sanitize_runninghub_node_info_list, sanitize_seed_like_values, scan_shared_tree, seed_system_prompt_library, selected_model, shared_child_abs, shared_folder_abs, shared_resolve_register, snap_size_to_multiple, sort_asset_library_items, sse_event, static_html_response, static_runninghub_thumbnail_url, storage_file_item, strip_auth_scheme, text_delta_from_chat_chunk, text_from_chat_response, unwrap_apimart_response, upload_video_to_litterbox, upload_video_to_temp_sh, upstream_model_headers, upstream_models_url, valid_apimart_video_image_input, valid_video_image_input, validate_generated_image, validate_generated_video, validate_project_media_source, video_output_urls, video_task_url_candidates, volcengine_access_key_env, volcengine_content_role, volcengine_default_model_payload, volcengine_secret_key_env, volcengine_sign_v4_headers, volcengine_task_probe_url, volcengine_video_duration, volcengine_video_prompt_text, volcengine_video_resolution, wire_local_edit_adapter, xlsx_embedded_image_data_urls, yuli_is_veo_openai_model, yuli_openai_model_name, yuli_openai_size, yuli_video_seconds)
# ---- compatibility re-exports from routers (auto-generated) ----
from app.routers.api_ai import Base64UploadRequest, LocalImageImportRequest, import_local_ai_reference, import_local_image_file, normalize_local_image_path, upload_ai_base64, upload_ai_reference  # noqa: F401
from app.routers.api_app_info import app_info, current_app_version  # noqa: F401
from app.routers.api_asset_classification_prompt import get_asset_classification_prompt, save_asset_classification_prompt, update_asset_classification_prompt  # noqa: F401
from app.routers.api_asset_library import AssetAvatarRegisterRequest, AssetLibraryAddRequest, AssetLibraryBatchAddRequest, AssetLibraryBatchCropRequest, AssetLibraryBatchDeleteRequest, AssetLibraryBatchMoveRequest, AssetLibraryCategoryRequest, AssetLibraryClassifyRequest, AssetLibraryRenameRequest, AssetLibraryRequest, _volc_hmac, add_asset_library_item, apimart_avatar_asset_type, avatar_platform_for_provider, batch_add_asset_library_items, batch_crop_asset_library_items, batch_delete_asset_library_items, batch_move_asset_library_items, check_apimart_avatar_task, check_asset_library_avatar, check_volcengine_avatar_task, classify_asset_library_items, create_asset_library, create_asset_library_category, delete_asset_library, delete_asset_library_category, delete_asset_library_item, extract_apimart_avatar_asset_uri, find_asset_category_with_library, find_asset_item_in_library, get_asset_library, register_asset_library_avatar, remove_asset_library_file, rename_asset_library, rename_asset_library_category, rename_asset_library_item, submit_apimart_avatar_asset, submit_volcengine_avatar_asset, upload_media_for_apimart, volcengine_ark_asset_call, volcengine_ensure_asset_group, volcengine_public_asset_url, volcengine_sign_v4_headers  # noqa: F401
from app.routers.api_canvas_assets import CanvasAssetCheckRequest, CanvasAssetDownloadRequest, canvas_asset_downloadable_url, canvas_asset_kind, canvas_asset_name, canvas_asset_url_value, canvas_assets_index, canvas_node_title, check_canvas_assets, download_canvas_assets, extract_canvas_assets, fetch_remote_media_bytes, iter_canvas_asset_values, list_canvas_assets  # noqa: F401
from app.routers.api_canvas_image_tasks import create_canvas_image_task, extract_task_id_from_text, get_canvas_image_task, run_canvas_image_task  # noqa: F401
from app.routers.api_canvas_llm import canvas_llm  # noqa: F401
from app.routers.api_canvas_video import canvas_video  # noqa: F401
from app.routers.api_canvases import CanvasCreateRequest, CanvasMetaUpdate, CanvasSaveRequest, DeleteCanvasLogRequest, canvas_path, canvases, collect_local_media_urls, create_canvas, delete_canvas, delete_canvas_log, delete_media_preview_cache, expand_canvas_generated_media_paths, generated_media_path_from_url, get_canvas, get_canvas_meta, iter_canvas_records, json_references_media_path, list_canvases, list_deleted_canvases, load_canvas, load_canvas_any, local_media_path_from_url, persisted_json_references_media_path, purge_canvas, reset_canvas_result_nodes_for_media, restore_canvas, save_canvas, smart_owned_result_items, touch_canvas, trashed_canvases, update_canvas, update_canvas_meta  # noqa: F401
from app.routers.api_cloud_video import CloudVideoUploadRequest, cloud_video_upload  # noqa: F401
from app.routers.api_codex import CodexHelpRequest, codex_help, codex_status, codex_status_core  # noqa: F401
from app.routers.api_config import ai_config, get_global_token  # noqa: F401
from app.routers.api_download_output import download_output  # noqa: F401
from app.routers.api_gemini_cli import GeminiCliHelpRequest, gemini_cli_help, gemini_cli_status, gemini_cli_status_core  # noqa: F401
from app.routers.api_global_settings import GlobalPreferencesPayload, ProjectLibraryChangeRequest, get_global_preferences, global_settings, load_global_preferences, photoshop_connection_status, project_library_status, save_global_preferences, switch_project_library, update_global_preferences, update_project_library  # noqa: F401
from app.routers.api_image_jpeg import image_jpeg  # noqa: F401
from app.routers.api_image_params import build_image_param_fields, image_params  # noqa: F401
from app.routers.api_image_task_query import ImageTaskQueryRequest, query_image_task  # noqa: F401
from app.routers.api_local_assets import LocalAssetCaptionRequest, LocalAssetCaptionSaveRequest, LocalAssetClassifyRequest, LocalAssetFolderRequest, LocalAssetRenameRequest, LocalAssetUrlImportItem, LocalAssetUrlImportRequest, _local_upload_abs, _local_upload_folder_node, _local_upload_safe_file_stem, _local_upload_safe_folder, _local_upload_safe_folder_name, _local_upload_safe_path, _local_upload_tree_and_items, _write_local_upload_classification, caption_local_assets, classify_local_assets, create_local_asset_folder, delete_local_assets, import_local_assets_from_urls, list_local_assets, move_local_assets, rename_local_asset_folder, rename_local_asset_item, save_local_asset_caption, upload_local_assets  # noqa: F401
from app.routers.api_media_preview import image_has_alpha, is_video_preview_file, media_preview, media_preview_cache_paths  # noqa: F401
from app.routers.api_models import ai_models  # noqa: F401
from app.routers.api_online_image import online_image  # noqa: F401
from app.routers.api_project_library import CanvasMutationBatch, FireflyProjectCreateRequest, LimitedFlyMultipartParser, PhotoshopRoundTripCreateRequest, PhotoshopRoundTripReturnRequest, ProjectHistoryDeleteRequest, ProjectImageGenerationRequest, ProjectLocalEditRequest, ProjectMediaImportActive, ProjectMediaImportRequest, ProjectOriginalDeleteRequest, ProjectVideoGenerationRequest, _agent_clean_params, _agent_forbidden_value, _agent_public_task, _photoshop_mark_returned, _photoshop_prune_requests_locked, _photoshop_public_request, _photoshop_request_snapshot, _photoshop_reset_processing, _photoshop_validate_display_name, _photoshop_validate_media_type, acquire_fly_import_slot, build_project_media_preview, canvas_has_pending_conversation, cleanup_project_generation_orphans, conversation_task_response, copy_project_media_to_global, copy_project_media_to_global_library, create_firefly_project, create_photoshop_round_trip, create_project_image_task, create_project_local_edit, create_project_video_task, delete_project_generated_original, delete_project_history, execute_project_video_generation, export_firefly_project, export_project_package, finalize_visible_project_conversation_terminal, firefly_project_save_status, flush_firefly_project, generate_project_video, get_photoshop_round_trip, get_photoshop_round_trip_source, get_project_conversation_message_task, get_project_library, get_project_media, get_project_media_preview, import_firefly_project, import_project_media, list_project_media, list_project_media_trash, list_project_trash, mutate_firefly_canvas, open_firefly_project, persist_project_conversation_pending, preflight_project_video_providers, project_agent_connected_inputs, project_agent_execution_lock, project_canvas_video_payload, project_has_active_conversation, project_has_active_image_generation, project_has_active_media_import, project_has_active_video_generation, project_has_recoverable_conversation_sidecars, project_image_references, project_image_request, project_lifecycle_store_call, project_media_import_status, project_media_source_path, project_video_adapter_incompatible_parameters, project_video_all_references, project_video_candidate_execution_incompatible_parameters, project_video_candidate_inline_reference_kinds, project_video_candidate_preflight_incompatible_parameters, project_video_mark_candidate_incompatible, project_video_references, project_video_request, public_project_media_import_task, purge_project_media_trash, purge_trashed_project, reserve_project_image_task, reserve_project_media_import, reserve_project_video_task, restore_project_generated_original, restore_trashed_project, return_photoshop_round_trip, run_project_image_task, run_project_video_task, trash_firefly_project, validate_project_media_source  # noqa: F401
from app.routers.api_projects import ProjectCreateRequest, ProjectUpdateRequest, create_project, delete_project, get_projects, update_project  # noqa: F401
from app.routers.api_prompt_libraries import PromptLibraryBatchDeleteRequest, PromptLibraryCategoryRequest, PromptLibraryItemRequest, PromptLibraryRequest, add_prompt_library_category, add_prompt_library_item, batch_delete_prompt_library_items, create_prompt_library, defaultPromptTemplateCategories, default_prompt_libraries, delete_prompt_library, delete_prompt_library_category, delete_prompt_library_item, find_prompt_library, get_prompt_libraries, load_prompt_libraries, normalize_prompt_category_id, normalize_prompt_libraries, normalize_prompt_library_item, normalize_prompt_template_categories, public_prompt_libraries, rename_prompt_library, rename_prompt_library_category, save_prompt_libraries, seed_system_prompt_library, update_prompt_library_item  # noqa: F401
from app.routers.api_providers import ApiProviderPayload, TestConnectionPayload, api_key_from_payload, api_providers, apply_agnes_model_defaults, apply_locked_recommended_model_rules, apply_runninghub_system_thumbnails, codex_models_payload, fetch_models_from_upstream, fetch_upstream_models, fetch_upstream_models_from_payload, gemini_cli_models_payload, load_static_runninghub_provider, model_list, openai_compat_root_for_probe, preserve_runninghub_hidden_overrides, probe_async_endpoint, probe_openai_compat_bearer_endpoint, probe_openai_models_endpoint, probe_volcengine_auto_detect, probe_volcengine_task_endpoint, protocol_from_payload, recommend_upstream_models, reload_env_globals, runninghub_model_display_name, runninghub_models_payload, runninghub_registry_payload, save_api_providers, save_providers, static_runninghub_thumbnail_url, test_provider_connection, upstream_model_headers, upstream_models_url, volcengine_default_model_payload, volcengine_provider_api_key, volcengine_task_probe_url  # noqa: F401
from app.routers.api_queue_status import get_queue_status  # noqa: F401
from app.routers.api_runninghub import RunningHubSubmitRequest, RunningHubUploadAssetRequest, normalize_seed_uint32, runninghub_app_info, runninghub_query, runninghub_submit, runninghub_upload_asset, sanitize_runninghub_node_info_list  # noqa: F401
from app.routers.api_shared_folders import SharedFolderImport, SharedFolderRegister, get_shared_folder_file, get_shared_folder_tree, import_shared_folder_files, list_shared_folders, register_shared_folder, scan_shared_tree, shared_child_abs, shared_folder_abs, shared_folder_by_id, shared_folders_load, shared_folders_save, shared_resolve_register, unregister_shared_folder  # noqa: F401
from app.routers.api_smart_canvas import SmartCanvasGroupExportItem, SmartCanvasGroupExportRequest, export_smart_canvas_group, smart_canvas_prompt_templates, smart_group_export_folder  # noqa: F401
from app.routers.api_storage_files import delete_storage_files, get_storage_file, list_storage_files, storage_file_item  # noqa: F401
from app.routers.api_storage_settings import get_storage_settings, save_storage_settings, update_storage_settings  # noqa: F401
from app.routers.api_temp_sh import TempShUploadRequest, temp_sh_upload  # noqa: F401
from app.routers.api_view import view_image  # noqa: F401
from app.routers.root import index  # noqa: F401
from app.routers.startup import ProjectConversationTaskRunner, _sniff_image_ext, load_project_conversation_durable, migrate_asset_library_into_dirs, migrate_double_extension_uploads, migrate_mislabeled_image_extensions, persist_project_conversation_uncertain, project_conversation_ready_result, recover_project_agent_tasks, remember_project_conversation_ready_result, run_project_conversation_task, save_project_conversation_durable  # noqa: F401
from app.routers.unknown import friendly_validation_error  # noqa: F401
from app.routers.ws_stats import websocket_endpoint  # noqa: F401


# ---- services binding (W1c) ----
_svc._bind_main(sys.modules[__name__])
_agent_host_boot.bind_agent_host_app(sys.modules[__name__])

if __name__ == "__main__":
    import runpy

    import uvicorn
    # 关闭服务端协议级 WebSocket ping：部分客户端（如 PS UXP 面板）不会自动回 pong，
    # 默认 20s ping/20s 超时会把这些连接每隔一会儿就踢掉造成"频繁断连"。
    # 客户端有自己的应用层心跳 + 断线重连兜底，这里禁用协议 ping 更稳。
    server_options = {
        "host": "127.0.0.1",
        "port": int(_os_boot.environ.get("FIREFLY_PORT", "3000")),
        "ws_ping_interval": None,
        "ws_ping_timeout": None,
    }
    if _route_uvicorn_to_file:
        server_options["log_config"] = None
    if sys.argv[1:] == ["--desktop"] and _os_boot.environ.get("FIREFLY_DESKTOP_READY_FILE"):
        desktop = runpy.run_path("tools/desktop-server.py")
        server = desktop["DesktopServer"](uvicorn.Config(app, **server_options))
        app.state.restart_service = server.request_restart
        app.state.exit_service = server.request_exit
        app.state.desktop_control_token = _os_boot.environ.pop("FIREFLY_DESKTOP_CONTROL_TOKEN", None)
        server.run()
    elif sys.argv[1:] == ["--restartable"] and sys.platform == "win32":
        request_restart = runpy.run_path("tools/restart-service.py")["request_detached_restart"]
        # Open WebSocket/SSE clients otherwise hold "Shutting down" forever, so the detached
        # helper never sees this process exit and never starts the successor.
        server = uvicorn.Server(uvicorn.Config(app, **server_options, timeout_graceful_shutdown=10))
        app.state.restart_service = lambda: request_restart(server, server_options["port"])
        server.run()
        # The detached helper may start a successor only after the Store drains and closes.
        if (server.force_exit or server.lifespan.shutdown_failed or server.lifespan.error_occurred):
            raise SystemExit(1)
    else:
        uvicorn.run(app, **server_options)
