"""Display-only receive sizes (#771). Never use an estimate as a transfer length."""
import hashlib
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from firefly_json_io import write_json_atomic


_FILE = 'receive_estimates.json'
_WRITE_LOCK = threading.Lock()
_MAX_KEYS = 256


@dataclass(frozen=True)
class _ReceiveKey:
    exact: str
    per_pixel: str | None
    pixels: int


def _sample_hash(fields):
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def key(kind, provider_id, model, params):
    if not provider_id or not model or not isinstance(params, dict):
        return None
    size = str(params.get('size') or '').strip().lower().replace('*', 'x').replace(' ', '')
    if params.get('width') and params.get('height'):
        size = f"{params['width']}x{params['height']}"
    tier = str(params.get('resolution') or '').strip().lower()
    ratio = str(params.get('aspect_ratio') or '').strip()
    if not size and not (tier and ratio):
        return None
    output_format = str(params.get('output_format') or '').lower()
    action = params.get('image_parameters') or params
    if isinstance(action, dict) and action.get('svg_layering') is not None:
        # #681：原生 JSON 同含预览和附件；分开下载时无法凭顺序判断哪份是 SVG。
        if kind == 'download':
            return None
        output_format = 'png+svg'
    # 白名单只包含接收路径和路由/规格，不落请求、URL、任务标识或凭据。
    exact = _sample_hash([kind, provider_id, model, size, tier, ratio, output_format])
    # #783：下载回执可能只有 size；不从分辨率档位或宽高比猜像素数。
    dimensions = re.fullmatch(r'([0-9]{1,9})x([0-9]{1,9})', size)
    pixels = int(dimensions[1]) * int(dimensions[2]) if dimensions else 0
    per_pixel = _sample_hash([kind, provider_id, model, output_format]) if pixels else None
    return _ReceiveKey(exact, per_pixel, pixels)


def _receive_samples(path):
    try:
        if path.stat().st_size > 128 * 1024:
            return {}
        rows = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(rows, dict):
        return {}
    return {k: values for k, values in rows.items()
            if re.fullmatch('[0-9a-f]{64}', k) and isinstance(values, list) and 1 <= len(values) <= 5
            and all(type(n) in (int, float) and 0 < n < 2 ** 50 for n in values)}


def lookup_bytes(data_dir, sample_key, *, count=1):
    if not data_dir or not sample_key:
        return None
    rows = _receive_samples(Path(data_dir) / _FILE)
    values = rows.get(sample_key.exact)
    if values and all(type(n) is int for n in values):
        return round(median(values)) * count
    rates = rows.get(sample_key.per_pixel)
    if rates:
        return round(median(rates) * sample_key.pixels * count) or None


def record_success(data_dir, sample_key, size):
    if not data_dir or not sample_key or type(size) is not int or not 0 < size < 2 ** 50:
        return
    # 候选、手动取回各自运行在不同线程；丢掉估算也不能把一次付费成功变成重试。
    try:
        with _WRITE_LOCK:
            path = Path(data_dir) / _FILE
            rows = _receive_samples(path)
            previous = rows.pop(sample_key.exact, [])
            rows[sample_key.exact] = ([n for n in previous if type(n) is int] + [size])[-5:]
            if sample_key.per_pixel:
                rates = rows.pop(sample_key.per_pixel, [])
                rows[sample_key.per_pixel] = (rates + [size / sample_key.pixels])[-5:]
            write_json_atomic(path, dict(list(rows.items())[-_MAX_KEYS:]))
    except OSError:
        pass
