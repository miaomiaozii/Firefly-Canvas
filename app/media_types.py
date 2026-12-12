"""Byte-based classification used by project storage and HTTP delivery (#564)."""
from pathlib import Path

MEDIA_PROBE_BYTES = 8192
UNKNOWN_MEDIA_TYPE = 'application/octet-stream'
TRACKED_IMAGE_OUTPUT_FORMATS = ('jpeg', 'png', 'webp')
MEDIA_EXTENSIONS = {
    'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp',
    'image/gif': '.gif', 'video/mp4': '.mp4', 'video/webm': '.webm',
    'video/quicktime': '.mov', 'audio/mpeg': '.mp3', 'audio/wav': '.wav',
    'audio/mp4': '.m4a',
}


def validated_image_format_metadata(requested_format: object, mime_type: str) -> dict[str, str]:
    """Attach provenance only for opted-in requests and byte-validated MIME types."""
    if not isinstance(requested_format, str) or requested_format not in TRACKED_IMAGE_OUTPUT_FORMATS:
        return {}
    if not mime_type.startswith('image/'):
        return {}
    actual_format = mime_type.removeprefix('image/')
    if actual_format not in TRACKED_IMAGE_OUTPUT_FORMATS:
        return {}
    return {'requested_format': requested_format, 'actual_format': actual_format}


def webp_canvas_dimensions(header: bytes) -> tuple[int, int] | None:
    # Pillow 的动画解码器可能在 Image.open 时就分配整个画布，必须允许调用方提前限制尺寸。
    if header[:4] != b'RIFF' or header[8:12] != b'WEBP':
        return None
    chunk = header[12:16]
    if chunk == b'VP8X' and len(header) >= 30:
        return 1 + int.from_bytes(header[24:27], 'little'), 1 + int.from_bytes(header[27:30], 'little')
    if chunk == b'VP8L' and len(header) >= 25 and header[20] == 0x2f:
        bits = int.from_bytes(header[21:25], 'little')
        return 1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff)
    if chunk == b'VP8 ' and len(header) >= 30 and header[23:26] == b'\x9d\x01\x2a':
        return int.from_bytes(header[26:28], 'little') & 0x3fff, int.from_bytes(header[28:30], 'little') & 0x3fff
    return None


def _ebml_number(data: bytes, offset: int, *, keep_marker: bool = False) -> tuple[int, int]:
    if offset >= len(data) or not data[offset]:
        return 0, offset
    width = 9 - data[offset].bit_length()
    end = offset + width
    if end > len(data):
        return 0, offset
    number = int.from_bytes(data[offset:end], 'big')
    return (number if keep_marker else number ^ (1 << (7 * width))), end


def _is_webm(data: bytes) -> bool:
    size, cursor = _ebml_number(data, 4)
    if cursor == 4 or cursor + size > len(data):
        return False
    end = cursor + size
    while cursor < end:
        tag, after_tag = _ebml_number(data, cursor, keep_marker=True)
        length, after_length = _ebml_number(data, after_tag)
        if after_tag == cursor or after_length == after_tag or after_length + length > end:
            return False
        if tag == 0x4282:
            return data[after_length:after_length + length] == b'webm'
        cursor = after_length + length
    return False


def _is_mp3(data: bytes) -> bool:
    if data.startswith(b'ID3'):
        if len(data) < 10 or data[3] not in (2, 3, 4) or any(part & 128 for part in data[6:10]):
            return False
        size = 0
        for part in data[6:10]:
            size = (size << 7) | part
        footer = 10 if data[3] == 4 and data[5] & 16 else 0
        data = data[10 + size + footer:]
    return (len(data) >= 4 and data[0] == 255 and data[1] & 0xe6 == 0xe2
            and (data[1] >> 3) & 3 != 1 and data[2] >> 4 not in (0, 15)
            and (data[2] >> 2) & 3 != 3)


def sniff_media_type(data: bytes) -> str:
    data = data[:MEDIA_PROBE_BYTES]
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if data[:4] == b'RIFF':
        if data[8:16] in (b'WEBPVP8 ', b'WEBPVP8L', b'WEBPVP8X'):
            return 'image/webp'
        if data[8:12] == b'WAVE':
            return 'audio/wav'
    if data[4:8] == b'ftyp':
        # Generic ISO BMFF is not sufficient: image and other formats use it too.
        size = int.from_bytes(data[:4], 'big')
        if 16 <= size <= len(data) and size % 4 == 0:
            brand = data[8:12]
            if brand == b'qt  ':
                return 'video/quicktime'
            if brand in (b'M4A ', b'M4B '):
                return 'audio/mp4'
            if brand in (b'isom', b'iso2', b'iso4', b'iso5', b'iso6', b'mp41', b'mp42', b'avc1', b'dash', b'M4V ', b'MSNV'):
                return 'video/mp4'
    if data.startswith(b'\x1a\x45\xdf\xa3') and _is_webm(data):
        return 'video/webm'
    if _is_mp3(data):
        return 'audio/mpeg'
    return UNKNOWN_MEDIA_TYPE


def sniff_media_path(path: str | Path) -> str:
    with Path(path).open('rb') as source:
        return sniff_media_type(source.read(MEDIA_PROBE_BYTES))


def media_kind(media_type: str) -> str:
    return media_type.split('/', 1)[0] if media_type in MEDIA_EXTENSIONS else 'file'


def media_preview_source_kind(path: str | Path) -> str:
    with Path(path).open('rb') as source:
        data = source.read(MEDIA_PROBE_BYTES)
    # Existing AVI files can be decoded into raster previews, never served inline as originals.
    if data[:4] == b'RIFF' and data[8:12] == b'AVI ':
        return 'video'
    return media_kind(sniff_media_type(data))
