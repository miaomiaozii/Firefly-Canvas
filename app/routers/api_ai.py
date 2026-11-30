"""Router: /api/ai domain (auto-split from main.py)."""
from __future__ import annotations
import sys as _sys
import os as _os
_app_main = _sys.modules.get(_os.environ.get('FIREFLY_MAIN_MODULE', '')) or _sys.modules.get('main') or _sys.modules['__main__']
import os
import base64
import uuid
import mimetypes
from io import BytesIO
from struct import error as StructError
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from PIL import Image, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

from app.core import (
    Base64UploadRequest, LocalImageImportRequest, _local_upload_kind_ext,
    _sniff_image_ext_bytes, ensure_same_origin_request, normalize_local_image_path,
)
from app.services import local_assets as _local_assets
from app.services.local_assets import import_local_image_file  # noqa: F401 - re-exported by main
_from_main_names = ['output_path_for', 'output_url_for']
import app.services as _svc
for _nm in _from_main_names:
    _v = getattr(_app_main, _nm, None)
    if _v is None:
        _v = getattr(_svc, _nm, None)
    globals()[_nm] = _v

router = APIRouter()


_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_CANVAS_IMAGE_FORMATS = {
    'PNG': ('.png', 'image/png'), 'JPEG': ('.jpg', 'image/jpeg'),
    'WEBP': ('.webp', 'image/webp'), 'GIF': ('.gif', 'image/gif'),
}
_CANVAS_IMAGE_EXTS = {ext for ext, _ in _CANVAS_IMAGE_FORMATS.values()} | {'.jpeg'}
_CANVAS_IMAGE_MIMES = {mime for _, mime in _CANVAS_IMAGE_FORMATS.values()} | {'image/jpg'}
_CANVAS_UPLOAD_ERRORS = {
    'empty': '你上传的文件为空。',
    'oversize': '你上传的文件超过单个文件 50 MiB 的上限。',
    'unsupported': '你上传的文件格式不受支持。图片支持 PNG、JPEG、WebP、GIF。',
    'invalid': '你上传的文件已损坏或不是有效的媒体文件。图片支持 PNG、JPEG、WebP、GIF。',
}


def _canvas_iso_media_boxes(content: bytes, *, require_ftyp: bool) -> bool:
    # Box names in payload data are not evidence that a container has those boxes.
    offset = 0
    found = set()
    image_brands = {b'avif', b'avis', b'heic', b'heix', b'hevc', b'hevx', b'heim', b'heis', b'hevm', b'hevs', b'mif1', b'msf1', b'j2ki', b'jxl '}
    while offset + 8 <= len(content):
        size = int.from_bytes(content[offset:offset + 4], 'big')
        box = content[offset + 4:offset + 8]
        start = offset + 8
        if size == 1:
            if start + 8 > len(content):
                return False
            size = int.from_bytes(content[start:start + 8], 'big')
            start += 8
        elif size == 0:
            size = len(content) - offset
        end = offset + size
        if end < start or end > len(content):
            return False
        if box == b'ftyp':
            if end - start < 8 or (end - start) % 4:
                return False
            if content[start:start + 4] in image_brands or any(
                content[pos:pos + 4] in image_brands for pos in range(start + 8, end, 4)
            ):
                return False
        if box in {b'ftyp', b'moov', b'mdat'}:
            found.add(box)
        offset = end
    required = {b'moov', b'mdat'} | ({b'ftyp'} if require_ftyp else set())
    return offset == len(content) and required.issubset(found)


def _has_canvas_av_signature(content: bytes, kind: str, ext: str) -> bool:
    # Container recognition is not a decode or codec compatibility check.
    head = content[:64]
    if len(head) >= 16 and head[4:8] == b'ftyp':
        return _canvas_iso_media_boxes(content, require_ftyp=True)
    if head.startswith(b'OggS\x00'):
        return len(head) >= 27 and len(content) > 27 + head[26]
    if head[:4] in {b'RIFF', b'RIFX', b'RF64'}:
        return len(head) > 20 and head[8:12] in ({b'WAVE'} if kind == 'audio' else {b'AVI ', b'AVIX'})
    if head.startswith(b'\x1aE\xdf\xa3'):
        return b'webm' in head or b'matroska' in head
    if kind == 'video':
        if ext == '.mov' and head[4:8] in {b'moov', b'wide', b'free', b'mdat', b'skip', b'pnot'}:
            return _canvas_iso_media_boxes(content, require_ftyp=False)
        signatures = (b'FLV\x01', b'\x00\x00\x01\xba', b'\x00\x00\x01\xb3', b'0&\xb2u\x8ef\xcf\x11\xa6\xd9\x00\xaa\x00b\xcel')
        return (len(head) > 16 and head.startswith(signatures)) or (
            len(content) > 376 and content[0] == content[188] == content[376] == 0x47
        )
    if len(head) >= 42 and head.startswith((b'fLaC\x00\x00\x00\x22', b'fLaC\x80\x00\x00\x22')):
        return True
    if len(head) > 16 and head.startswith((b'#!AMR\n', b'#!AMR-WB\n', b'ADIF')):
        return True
    if len(head) > 20 and head[:4] == b'FORM' and head[8:12] in {b'AIFF', b'AIFC'}:
        return True
    offset = 0
    if len(head) >= 10 and head.startswith(b'ID3') and all(byte < 128 for byte in head[6:10]):
        offset = 10 + sum(byte << shift for byte, shift in zip(head[6:10], (21, 14, 7, 0)))
        if head[5] & 0x10:
            offset += 10
    frame = content[offset:offset + 4]
    if len(content) < offset + 8 or frame[0] != 0xff:
        return False
    if frame[1] & 0xf6 == 0xf0:  # ADTS AAC sync; its layer bits must be zero.
        return frame[2] & 0x3c < 0x34
    return (
        frame[1] & 0xe0 == 0xe0 and frame[1] & 0x18 != 0x08 and frame[1] & 0x06 != 0
        and frame[2] & 0xf0 != 0xf0 and frame[2] & 0x0c != 0x0c
    )


def _canvas_gif_has_trailer(content: bytes) -> bool:
    if len(content) < 13:
        return False
    packed = content[10]
    pos = 13 + (3 * (2 << (packed & 7)) if packed & 128 else 0)
    while pos < len(content):
        marker = content[pos]
        pos += 1
        if marker == 0x3B:
            return True
        if marker == 0x21:
            pos += 1
        elif marker == 0x2C and pos + 9 < len(content):
            packed = content[pos + 8]
            pos += 10 + (3 * (2 << (packed & 7)) if packed & 128 else 0)
        else:
            return False
        while pos < len(content) and content[pos]:
            pos += 1 + content[pos]
        pos += 1
    return False


def _canvas_png_has_end(content: bytes) -> bool:
    pos = 8
    while pos + 12 <= len(content):
        length = int.from_bytes(content[pos:pos + 4], 'big')
        end = pos + 12 + length
        if end > len(content):
            return False
        if content[pos + 4:pos + 8] == b'IEND':
            return length == 0 and content[pos + 8:end] == b'\xaeB`\x82'
        pos = end
    return False


def _canvas_upload_type(content: bytes, name: str, content_type: str) -> tuple[str, str, str]:
    """Return (kind, extension, MIME), or an error code in place of the kind."""
    ext = os.path.splitext(name)[1].lower()
    mime = content_type.split(';', 1)[0].strip()
    image_hint = ext in _CANVAS_IMAGE_EXTS or mime in _CANVAS_IMAGE_MIMES or (
        _sniff_image_ext_bytes(content[:16]) in _CANVAS_IMAGE_EXTS
    )
    try:
        with Image.open(BytesIO(content)) as probe:
            canonical = _CANVAS_IMAGE_FORMATS.get(probe.format)
            if canonical is None:
                return 'unsupported', '', ''
            image_hint = True
            probe.verify()
        # Pillow decodes some truncated files; check the terminator without rejecting trailing metadata.
        if (canonical[0] == '.png' and not _canvas_png_has_end(content)) or (
            canonical[0] == '.gif' and not _canvas_gif_has_trailer(content)
        ):
            return 'invalid', '', ''
        with Image.open(BytesIO(content)) as decoded:
            # Loading only the first frame leaves broken animated uploads undetected.
            for frame in range(getattr(decoded, 'n_frames', 1)):
                decoded.seek(frame)
                decoded.load()
        return 'image', *canonical
    except UnidentifiedImageError:
        pass
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, OverflowError, StructError, Image.DecompressionBombError):
        if image_hint:
            return 'invalid', '', ''

    kind, media_ext = _local_upload_kind_ext(name, content_type)
    if kind in {'audio', 'video'} and _has_canvas_av_signature(content, kind, media_ext):
        return kind, media_ext, content_type
    return ('invalid' if image_hint or kind in {'audio', 'video'} else 'unsupported'), '', ''


def _save_ai_reference(content: bytes, name: str, kind: str, ext: str, content_type: str) -> dict:
    filename = f'ai_ref_{uuid.uuid4().hex[:12]}{ext}'
    path = output_path_for(filename, 'input')
    with open(path, 'wb') as f:
        f.write(content)
    return {'url': output_url_for(filename, 'input'), 'name': name or filename, 'kind': kind, 'mime': content_type}


async def _upload_canvas_media(files: list[UploadFile]) -> dict:
    uploaded = []
    errors = []
    for index, file in enumerate(files):
        name = file.filename or ''
        if file.size is not None and file.size > _MAX_UPLOAD_BYTES:
            code = 'oversize'
        else:
            content = await file.read(_MAX_UPLOAD_BYTES + 1)
            if len(content) > _MAX_UPLOAD_BYTES:
                code = 'oversize'
            elif not content:
                code = 'empty'
            else:
                kind, ext, content_type = await run_in_threadpool(
                    _canvas_upload_type, content, name, (file.content_type or '').lower(),
                )
                if kind not in _CANVAS_UPLOAD_ERRORS:
                    uploaded.append(await run_in_threadpool(_save_ai_reference, content, name, kind, ext, content_type))
                    continue
                code = kind
        errors.append({'index': index, 'name': name, 'code': code, 'message': _CANVAS_UPLOAD_ERRORS[code]})
    return {'files': uploaded, 'errors': errors}


@router.post('/api/ai/upload')
async def upload_ai_reference(files: list[UploadFile] = File(...), canvas_media: Annotated[bool, Form()] = False):
    if canvas_media:
        return await _upload_canvas_media(files)
    uploaded = []
    for file in files:
        content = await file.read()
        if not content:
            continue
        name = file.filename or ''
        if len(content) > _MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"{name or '文件'} 超过 50MB，无法上传")
        content_type = (file.content_type or '').lower()
        kind, ext = _local_upload_kind_ext(name, content_type)
        if kind is None:
            kind = 'file'
            if not ext:
                ext = (mimetypes.guess_extension(content_type) if content_type.startswith(('text/', 'application/')) else None) or '.bin'
        uploaded.append(_save_ai_reference(content, name, kind, ext, content_type))
    return {'files': uploaded}


@router.post('/api/ai/upload-base64')
async def upload_ai_base64(payload: Base64UploadRequest):
    """以 base64 JSON 方式上传字节到 assets/input，返回 /assets 地址。
    给不便用 multipart/FormData 的客户端（如 PS UXP 面板）用——UXP 的 fetch+FormData 经常发不出有效 multipart。"""
    raw = (payload.data or '').strip()
    ct = (payload.content_type or '').split(';', 1)[0].strip().lower()
    if raw.startswith('data:'):
        header, _, raw = raw.partition(',')
        if not ct:
            ct = header[5:].split(';', 1)[0].strip().lower()
    try:
        content = base64.b64decode(raw, validate=False)
    except Exception:
        raise HTTPException(status_code=400, detail='数据无法解码')
    if not content:
        raise HTTPException(status_code=400, detail='内容为空')
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail='超过 50MB')
    kind, ext = _local_upload_kind_ext(payload.name or '', ct or 'image/png')
    if kind is None:
        kind, ext = ('image', '.png')
    filename = f'ai_ref_{uuid.uuid4().hex[:12]}{ext}'
    path = output_path_for(filename, 'input')
    with open(path, 'wb') as f:
        f.write(content)
    return {'files': [{'url': output_url_for(filename, 'input'), 'name': payload.name or filename, 'kind': kind}]}

@router.post('/api/ai/import-local-image')
async def import_local_ai_reference(payload: LocalImageImportRequest, request: Request):
    ensure_same_origin_request(request)
    requested = [payload.path] if payload.path else []
    requested.extend(payload.paths or [])
    requested = [p for p in requested if str(p or '').strip()][:20]
    if not requested:
        raise HTTPException(status_code=400, detail='没有可导入的本地图片')
    return {'files': [_local_assets.import_local_image_file(normalize_local_image_path(path)) for path in requested]}