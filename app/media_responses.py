"""Keep user media separate from executable application resources (#564)."""
from pathlib import Path
from urllib.parse import quote

from starlette.datastructures import Headers
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles

from app.media_types import MEDIA_EXTENSIONS, UNKNOWN_MEDIA_TYPE, sniff_media_path


def media_response_headers(media_type: str, filename: str, *, inline: bool) -> dict[str, str]:
    name = str(filename).replace('\\', '/').rsplit('/', 1)[-1]
    encoded = quote(''.join(c for c in name if c.isprintable())[:200] or 'media', safe='')
    disposition = 'inline' if inline and media_type in MEDIA_EXTENSIONS else 'attachment'
    return {
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "sandbox; default-src 'none'",
        'Content-Disposition': f"{disposition}; filename*=UTF-8''{encoded}",
    }


class SafeMediaFileResponse(FileResponse):
    def __init__(self, path, *, filename=None, inline=True, headers=None, **kwargs):
        try:
            media_type = sniff_media_path(path)
        except OSError:
            media_type = UNKNOWN_MEDIA_TYPE
        safe_headers = media_response_headers(media_type, filename or Path(path).name, inline=inline)
        protected = {'content-type', *(name.lower() for name in safe_headers)}
        merged = {name: value for name, value in (headers or {}).items() if name.lower() not in protected}
        super().__init__(path, media_type=media_type, headers={**merged, **safe_headers}, **kwargs)


class MediaStaticFiles(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = SafeMediaFileResponse(full_path, status_code=status_code, stat_result=stat_result)
        if self.is_not_modified(response.headers, Headers(scope=scope)):
            keys = ('etag', 'last-modified', 'x-content-type-options', 'content-security-policy', 'content-disposition')
            return Response(status_code=304, headers={key: response.headers[key] for key in keys})
        return response
