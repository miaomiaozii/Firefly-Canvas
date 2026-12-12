"""#721: one paid native result, one ordered set of normalized project originals."""
from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path
import tempfile

import httpx
from PIL import Image

from app.core import gemini_supported_aspect_ratio
from app.services.agent_ops_async import run_blocking_to_completion
from app.services.layer_split import normalize_layers, split_source_size
from app.services.project_image_tools import MAX_IMAGE_BYTES, MAX_BATCH_BYTES
from app.services.soon_native_recovery import record_archived_task_ids
from firefly_generation import COMMON_IMAGE_SIZES
from firefly_projects import ProjectStoreError


def split_snapshot(snapshot, source, *, runware=False):
    width, height = split_source_size(read_layer(source['path']))
    if runware:
        from app.services.local_edit_mask import mask_geometry
        size, ratio, tier = mask_geometry((width, height), '1k')
        width, height = map(int, size.split('x'))
        return replace(snapshot, size=size, width=width, height=height, aspect_ratio=ratio, resolution=tier)
    ratio = gemini_supported_aspect_ratio(f'{width}x{height}')
    # The order of the pixel presets differs from the order of the aspect ratio enum.
    size = next(size for size in COMMON_IMAGE_SIZES['2k'] if gemini_supported_aspect_ratio(size) == ratio)
    width, height = map(int, size.split('x'))
    return replace(snapshot, size=size, width=width, height=height, aspect_ratio=ratio, resolution='2k')


def ordered_layers(candidates):
    if not candidates or len(candidates) > 32:
        raise ProjectStoreError('拆分结果应为 1 至 32 张图片')
    if len({item.get('type', 'url') for item in candidates}) != 1:
        # A queue checkpoint must cover the whole batch; inline bytes cannot be reconstructed from a URL slot.
        raise ProjectStoreError('不支持混合图片来源的拆分结果')
    # #720 only exposes response_index during extraction; the download queue persists its own slot indices.
    return sorted(candidates, key=lambda item: item.get('response_index', 0))


def read_layer(path):
    path = Path(path)
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ProjectStoreError('图层图片过大')
    return path.read_bytes()


def archive_layers(store_call, project_id, request, images, slots, task_id, recovered_via):
    params = request['image_parameters']
    if params.get('svg_layering') is not None:
        from app.core import generated_image_has_alpha
        from app.services.svg_layers import svg_pair
        from io import BytesIO
        png, svg, width, height = svg_pair(images)
        origin = {'type': 'online_generation', 'lifecycle': 'transient'}
        file = store_call('import_media', project_id, svg, 'layers.svg', 'application/octet-stream', origin)
        preview = store_call('import_media', project_id, png, 'preview.png', 'image/png', origin)
        output = {'asset_id': preview['asset_id'], 'kind': 'image', 'name': 'preview.png',
                  'natural_w': width, 'natural_h': height, 'output_id': slots[0]['output_id'], 'output_order': 0,
                  'svg_attachment': {'asset_id': file['asset_id'], 'name': 'layers.svg'}}
        if generated_image_has_alpha(BytesIO(png)):
            output['has_alpha'] = True
        if recovered_via:
            output['recovered_via'] = recovered_via
        record_archived_task_ids(output, slots[0].get('soon_task_ids'), task_id, 0)
        return [output]
    objects = (params.get('matting') or {}).get('objects')
    options = params.get('layer_split') or {}
    source = b''
    if options.get('repair_background'):
        record = store_call('media_record', project_id, request['reference_asset_ids'][0])
        source = read_layer(record['path'])
    if sum(map(len, images)) > MAX_BATCH_BYTES:
        raise ProjectStoreError('图层图片总量过大')
    try:
        layers = normalize_layers(images, source, repair_background=bool(source), names=objects or options['names'],
                                  objects_only=bool(objects))
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ProjectStoreError('图层图片无法解码或对齐') from exc
    outputs = []
    for layer, slot in zip(layers, slots, strict=True):
        # A display name can include path separators; never use it as a filename.
        media = store_call('import_media', project_id, layer.content, f'layer-{layer.layer_index}.png', 'image/png',
                           {'type': 'online_generation', 'lifecycle': 'transient'})
        output = {'asset_id': media['asset_id'], 'kind': 'image', 'name': layer.name,
                  'natural_w': layer.width, 'natural_h': layer.height, 'layer_index': layer.layer_index,
                  'output_id': slot['output_id'], 'output_order': layer.layer_index}
        if layer.has_alpha:
            output['has_alpha'] = True
        elif objects:
            output['transparent_missing'] = True
        if recovered_via:
            output['recovered_via'] = recovered_via
        record_archived_task_ids(output, slot.get('soon_task_ids'), task_id, 0)
        outputs.append(output)
    return outputs


async def archive_direct_layers(store_call, project_id, request, candidates, slots, task_id, recovered_via):
    """Inline completion or an explicit GET on a terminal receipt without a live queue owner."""
    from app.services.generation import _download_generation_asset
    if request['image_parameters'].get('svg_layering') is not None and candidates[0].get('type') == 'b64':
        if {part.get('mime_type') for part in candidates} != {'image/svg+xml', 'image/png'}:
            raise ProjectStoreError('分层 SVG 需要 PNG 预览和 SVG 附件')
    images = []
    for candidate in candidates:
        value = candidate['value']
        if candidate.get('type') == 'b64':
            try:
                content = await run_blocking_to_completion(base64.b64decode, value + '=' * (-len(value) % 4), validate=True)
            except (ValueError, TypeError) as exc:
                raise ProjectStoreError('图层图片编码无效') from exc
        elif value.startswith(('https://', 'http://')):
            with tempfile.TemporaryDirectory(prefix='firefly-layer-') as temp:
                path = Path(temp) / 'image.part'
                await _download_generation_asset(value, path, httpx.Timeout(connect=20, read=90, write=60, pool=20),
                                                 https_only=bool(candidate.get('https_only')))
                content = await run_blocking_to_completion(read_layer, path)
        else:
            raise ProjectStoreError('不支持的图层图片来源')
        if len(content) > MAX_IMAGE_BYTES:
            raise ProjectStoreError('图层图片过大')
        images.append(content)
        if sum(map(len, images)) > MAX_BATCH_BYTES:
            raise ProjectStoreError('图层图片总量过大')
    return await run_blocking_to_completion(archive_layers, store_call, project_id, request, images, slots,
                                            task_id, recovered_via)
