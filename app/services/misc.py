# misc domain — extracted from app/services.py (W1d)
from ._base import *  # noqa: F401,F403
import app.services as _svc  # noqa: E402
from .multipart_edit_budget import multipart_edit_budget_scope
from .generation import (Image429RetryBudget, open_reference_preparation as _open_reference_preparation,
                         snapshot_reference_preparation as _snapshot_reference_preparation)
from .image_request_budget import report_note as _report_note
from .media import is_explicit_image_mask

# #212: 默认全局资源库的规范名 + 历史默认名（加载时一次性迁移）。
# 只认默认库的稳定身份 id='default' 且名字为已知历史名，用户自己重命名的库不受影响。
# （#236 误删后恢复：与即梦退役无关，d18a238 批量删即梦函数时误伤。）
DEFAULT_LIBRARY_NAME = '默认全局资源库'
DEFAULT_LIBRARY_LEGACY_NAMES = {'默认资产库', '默认素材抽屉'}

def default_asset_library():
    categories = [{'id': 'characters', 'name': '角色', 'type': 'image', 'items': []}, {'id': 'scenes', 'name': '场景', 'type': 'image', 'items': []}]
    return {'active_library_id': 'default', 'libraries': [{'id': 'default', 'name': '默认全局资源库', 'type': 'asset', 'categories': categories}], 'categories': categories, 'updated_at': _svc._main('now_ms')()}

def normalize_asset_library(lib):
    if not isinstance(lib, dict):
        lib = default_asset_library()
    legacy_categories = lib.get('categories') if isinstance(lib.get('categories'), list) else None
    libraries = lib.get('libraries') if isinstance(lib.get('libraries'), list) else []
    if not libraries:
        libraries = [{'id': 'default', 'name': '默认全局资源库', 'type': 'asset', 'categories': legacy_categories or default_asset_library()['categories']}]
    for library in libraries:
        library['id'] = re.sub('[^A-Za-z0-9_-]+', '_', str(library.get('id') or f'lib_{uuid.uuid4().hex[:8]}'))[:40]
        # #212: 默认库历史显示名一次性迁移（“默认资产库”/“默认素材抽屉” → “默认全局资源库”）
        if str(library.get('id')) == 'default' and str(library.get('name')) in DEFAULT_LIBRARY_LEGACY_NAMES:
            library['name'] = DEFAULT_LIBRARY_NAME
        library['name'] = sanitize_asset_name(library.get('name') or '全局资源库', '全局资源库')
        cats = library.get('categories') if isinstance(library.get('categories'), list) else []
        cats[:] = [cat for cat in cats if isinstance(cat, dict) and cat.get('type', 'image') != 'workflow']
        for cat in cats:
            for item in cat.get('items') or []:
                migrate_asset_item_registrations(item)
        library['categories'] = cats
    active = str(lib.get('active_library_id') or libraries[0].get('id') or 'default')
    if not any((item.get('id') == active for item in libraries)):
        active = libraries[0].get('id') or 'default'
    active_library = next((item for item in libraries if item.get('id') == active), libraries[0])
    lib['libraries'] = libraries
    lib['active_library_id'] = active
    lib['categories'] = active_library.get('categories') or []
    lib['updated_at'] = int(lib.get('updated_at') or _svc._main('now_ms')())
    sort_asset_library_items(lib)
    return lib

def find_asset_library(lib, library_id=''):
    lib = normalize_asset_library(lib)
    library_id = str(library_id or lib.get('active_library_id') or '').strip()
    return next((item for item in lib.get('libraries', []) if item.get('id') == library_id), None) or (lib.get('libraries') or [None])[0]

def normalize_apimart_video_reference(value: str) -> str:
    text = str(value or '').strip()
    if valid_apimart_video_image_input(text):
        return text
    return _svc._main('local_asset_public_url')(text)

async def agnes_video_image_url(ref):
    url = str(getattr(ref, 'url', '') or '').strip()
    if not url:
        return ''
    if url.startswith('http://') or url.startswith('https://'):
        return url
    uploaded = await _svc.upload_local_video_to_cloud(url, 'auto')
    return uploaded.get('url') or ''

def list_projects():
    projects = _svc.ensure_default_project()
    counts = {}
    for rec in _svc.iter_canvas_records(include_deleted=False):
        pid = rec.get('project') or DEFAULT_PROJECT_ID
        counts[pid] = counts.get(pid, 0) + 1
    out = []
    for p in sorted(projects, key=lambda x: (int(x.get('order') or 0), x.get('created_at') or 0)):
        rec = project_record(p)
        rec['canvas_count'] = counts.get(rec['id'], 0)
        out.append(rec)
    return out

def codex_output_image_files(since_time=0):
    exts = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
    root = os.path.abspath(_svc._main('OUTPUT_OUTPUT_DIR'))
    files = []
    try:
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if not os.path.isfile(path):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in exts:
                continue
            mtime = os.path.getmtime(path)
            if mtime + 1 < float(since_time or 0):
                continue
            files.append((mtime, path))
    except Exception:
        return []
    return [path for _mtime, path in sorted(files, reverse=True)]

def codex_output_url_from_path(path):
    path = os.path.abspath(str(path or ''))
    root = os.path.abspath(_svc._main('OUTPUT_OUTPUT_DIR'))
    try:
        if os.path.commonpath([root, path]) == root:
            return _svc.output_url_for(os.path.basename(path), 'output')
    except Exception:
        return ''
    return ''

def apimart_video_reference_error(value: str) -> str:
    text = str(value or '').strip()
    if not text:
        return '空的视频地址'
    if text.startswith(('/output/', '/assets/')):
        if not _svc._main('output_file_from_url')(text):
            return '这是本地项目文件路径，但后端没有找到对应文件，请重新上传视频后再试。'
        return '这是本地项目文件，APIMart 无法访问 127.0.0.1/局域网路径；请在 API/.env 配置 PUBLIC_MEDIA_BASE_URL 或 PUBLIC_BASE_URL 为可公网访问的媒体地址（例如内网穿透 HTTPS 地址），或改用公网 http/https 视频 URL、审核后的 asset:// 地址。'
    if text.startswith('data:') or text.startswith('blob:') or text.startswith('file:'):
        return 'APIMart 的 video_urls 不支持 data/blob/file 地址；请改用公网 http/https 视频 URL，或审核后的 asset:// 地址。'
    return 'APIMart 的 video_urls 只支持公网 http/https URL 或 asset:// 私域素材 URL。'

async def run_routed_image_candidate(provider_id, model, prompt, size, quality, references,
                                     image_parameters, **kwargs):
    try:
        from app.services.image_transport import image_upload_progress
    except ImportError:  # AST 独立装载夹具里没有真包，进度只是展示，缺了不影响生成。
        from contextlib import nullcontext as image_upload_progress
    callback = kwargs.get('progress_callback')

    def report_upload(done, total):
        # JSON 通道（Soon/Gemini 原生等）整包上传，按真实已发字节报进度；发完即进入「等待上游」。
        if not callable(callback) or total <= 0:
            return
        if done >= total:
            callback('provider_generating')
        else:
            callback('uploading', bytes_done=done, bytes_total=total)

    with image_upload_progress(report_upload if callable(callback) else None):
        return await _svc._main('run_provider_generation_with_backoff')(
            provider_id, _svc._main('generate_ai_image'), prompt, size, quality, model,
            references, provider_id, preserve_model=True, image_parameters=image_parameters, lock_model=True, **kwargs,
        )


def attach_reference_preparation(items, report):
    # #493 §4.4：每张图最终档位（格式/质量/尺寸/字节数）写进生成记录的 image_items；深拷贝隔离后续重试。
    if not report or not report.get('changed'):
        return
    references = copy.deepcopy(report.get('references') or [])
    for item in items or []:
        if isinstance(item, dict):
            item['budget'] = {'references': references}

async def build_online_image_result(payload: OnlineImageRequest, *, canvas_selection=None):
    require_online_image_project_media_scope(payload)
    if canvas_selection is None:
        provider = _svc._main('get_api_provider_required')(payload.provider_id)
        default_model = (provider.get('image_models') or [IMAGE_MODEL])[0]
        model = selected_model(payload.model, default_model)
        dispatch_options = {}
    else:
        provider, model = canvas_selection
        dispatch_options = {'lock_model': True}
    request_size = snap_size_to_multiple(payload.size, 16)
    refs = []
    for index, item in enumerate(payload.reference_images, start=1):
        ref = item.model_dump()
        if is_explicit_image_mask(ref):
            if item.url.strip():
                refs.append(ref)
            continue
        if not item.url.strip():
            raise HTTPException(status_code=400, detail=f'第 {index} 张参考图缺少地址，请重新选择参考图')
        # Legacy clients can omit both fields; an opaque image locator is still a reference.
        if (item.kind.strip() or item.mime.strip()) and not is_image_reference(ref):
            raise HTTPException(status_code=400, detail=f'第 {index} 个参考资源不是图片')
        refs.append(ref)
    count = max(1, min(8, int(payload.n or 1)))
    retry_budget = Image429RetryBudget(image_generation_task_timeout_seconds())

    async def generate_one():
        image_data, raw_item = await _svc._main('run_provider_generation_with_backoff')(
            provider['id'], _svc._main('generate_ai_image'),
            payload.prompt, request_size, payload.quality, model, refs, provider['id'],
            retry_budget=retry_budget, **dispatch_options,
        )
        try:
            image_items = extract_images(raw_item) if isinstance(raw_item, dict) else [image_data]
        except HTTPException:
            image_items = [image_data]
        local_urls = []
        local_items = []
        for item in image_items:
            local_url = await _svc.save_ai_image_to_output(item, prefix='online_')
            if local_url:
                local_urls.append(local_url)
                local_items.append(_svc.image_output_meta(local_url, item))
        return (local_urls, local_items, raw_item)
    try:
        # #493 §4.4：gather 子任务里 ContextVar 写入传不回父任务，先开共享 box；报告随生成记录落盘。
        _open_reference_preparation()
        with multipart_edit_budget_scope():
            generated = await asyncio.gather(*(generate_one() for _ in range(count)))
    except httpx.HTTPStatusError as exc:
        log_net_error(f"生图 HTTP状态错误 provider={provider.get('id')} model={model} size={request_size}", exc)
        text = exc.response.text or ''
        friendly = friendly_image_error_detail(text, request_size, model)
        detail = friendly or f'上游生图接口错误：{text[:300]}'
        raise HTTPException(status_code=exc.response.status_code, detail=detail) from exc
    except httpx.HTTPError as exc:
        log_net_error(f"生图 网络/TLS错误 provider={provider.get('id')} model={model}", exc)
        raise HTTPException(status_code=502, detail=f'请求上游生图接口失败：{exc}') from exc
    local_urls = [url for urls, _items, _raw in generated for url in urls or [] if url]
    local_items = [item for _urls, items, _raw in generated for item in items or [] if item.get('url')]
    raw = generated[0][2] if generated else {}
    if not local_urls:
        provider_name = provider.get('name') or provider['id']
        raw_text = json.dumps(raw, ensure_ascii=False)[:800] if isinstance(raw, (dict, list)) else str(raw)[:800]
        raise HTTPException(status_code=502, detail=f'{provider_name} 没有返回图片：{raw_text}')
    result = {'prompt': payload.prompt, 'images': local_urls, 'image_items': local_items, 'timestamp': time.time(), 'type': 'online', 'model': model, 'provider_id': provider['id'], 'provider_name': provider.get('name') or provider['id'], 'task_id': extract_task_id(raw) if isinstance(raw, dict) else None, 'request_id': raw.get('id') if isinstance(raw, dict) else None, 'params': {'provider_id': provider['id'], 'model': model, 'size': request_size, 'requested_size': payload.size, 'quality': payload.quality, 'n': count, 'reference_images': refs}, 'raw_usage': raw.get('usage') if isinstance(raw, dict) else None}
    _prep_report = _snapshot_reference_preparation()
    attach_reference_preparation(result['image_items'], _prep_report)
    if _prep_report and (_prep_report.get('changed') or
                         (_prep_report.get('transport') == 'multipart' and _prep_report.get('rejected_body_bytes'))):
        # #493 §4.4：历史和画布共用一份文案，避免两处实现压缩阶梯语义。
        result['reference_preparation'] = _prep_report
        result['reference_note'] = _report_note(_prep_report.get('references'))
    _svc.save_to_history(result)
    if GLOBAL_LOOP:
        asyncio.run_coroutine_threadsafe(_svc._main('manager').broadcast_new_image(result), GLOBAL_LOOP)
    return result

def project_video_references(project_id: str, asset_ids: List[str], kind: str) -> List[Dict[str, Any]]:
    references = []
    for index, asset_id in enumerate(asset_ids):
        try:
            record = _svc._main('project_store_call')('media_record', project_id, asset_id)
        except ProjectNotFound as exc:
            raise ProjectStoreError(f'参考资源不属于当前项目: {asset_id}') from exc
        if record.get('kind') != kind:
            raise ProjectStoreError(f"参考资源不是{ {'image': '图片', 'video': '视频', 'audio': '音频'}[kind]}: {asset_id}")
        source_path = Path(str(record.get('path') or '')).resolve()
        if not source_path.is_file():
            raise ProjectNotFound(f'项目媒体不存在: {asset_id}')
        references.append({'asset_id': asset_id, 'kind': kind, 'name': record.get('name') or f'reference-{index + 1}', 'mime': record.get('mime_type') or 'application/octet-stream', 'path': str(source_path), 'adapter_url': project_media_adapter_reference(project_id, asset_id)})
    return references

async def cleanup_project_generation_orphans(project_id: str):

    def cleanup():
        with project_lifecycle_lock(project_id):
            with CANVAS_TASK_LOCK:
                if any((item.get('type') in {'project-online-image', 'project-online-video'} and item.get('project_id') == project_id and (item.get('status') in {'queued', 'running'}) for item in CANVAS_TASKS.values())):
                    return
                candidates = PROJECT_IMAGE_GENERATION_ORPHANS.pop(project_id, set()) | PROJECT_VIDEO_GENERATION_ORPHANS.pop(project_id, set())
            for asset_id in candidates:
                try:
                    _svc._main('project_store_call')('delete_media_if_unreferenced', project_id, asset_id)
                except Exception:
                    continue
    await asyncio.to_thread(cleanup)
