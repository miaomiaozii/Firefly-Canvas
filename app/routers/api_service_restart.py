"""Local restart handshake. Launcher capabilities exist only on owned server processes."""
import ipaddress
import logging
import os
import re

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool

from app import core

router = APIRouter(prefix='/api/service/restart')
logger = logging.getLogger(__name__)
_LOOPBACK_HOST = re.compile(r'(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?')
_JSON_UPLOAD_PATHS = frozenset({
    '/api/ai/upload-base64', '/api/ai/import-local-image', '/api/cloud-video/upload',
    '/api/local-assets/import-urls', '/api/runninghub/upload-asset', '/api/temp-sh/upload',
})


class RestartRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirmed: StrictBool = False


def require_local(request: Request, *, write: bool = False):
    hosts = request.headers.getlist('host')
    origins = request.headers.getlist('origin')
    host = hosts[0].lower() if len(hosts) == 1 else ''
    match = _LOOPBACK_HOST.fullmatch(host)
    try:
        local = request.client and ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    if not local or not match or (match[1] and not 1 <= int(match[1]) <= 65535):
        raise HTTPException(403, core.SAME_ORIGIN_DETAIL)
    if request.headers.get('sec-fetch-site') not in {None, 'same-origin', 'none'}:
        raise HTTPException(403, core.SAME_ORIGIN_DETAIL)
    # Browsers omit Origin on same-origin GET, but a Referer alone cannot authorize a restart.
    if write or origins:
        expected = f'{request.url.scheme}://{host}'.lower()
        if len(origins) != 1 or origins[0].lower() != expected:
            raise HTTPException(403, core.SAME_ORIGIN_DETAIL)
        core.ensure_same_origin_request(request)
    elif request.headers.get('referer'):
        core.ensure_same_origin_request(request)


def _restart_launcher(request: Request):
    if os.environ.get('FIREFLY_TEST_MODE'):
        return None
    return getattr(request.app.state, 'restart_service', None)


class ServiceUploadActivity:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] not in {'POST', 'PUT', 'PATCH'}:
            await self.app(scope, receive, send)
            return
        path = scope['path'].rstrip('/')
        content_type = next((value for name, value in scope['headers'] if name == b'content-type'), b'')
        multipart = content_type.partition(b';')[0].strip().lower() == b'multipart/form-data'
        if path not in _JSON_UPLOAD_PATHS and not (path.startswith('/api/') and multipart):
            await self.app(scope, receive, send)
            return
        active = scope['app'].state.service_uploads
        token = object()
        active.add(token)
        try:
            await self.app(scope, receive, send)
        finally:
            active.remove(token)


async def active_counts(request: Request):
    from app.services.agent_host import agent_host_manager
    from app.services.result_downloads import active_retrieval_count

    active_generation = {'registering', 'queued', 'running'}
    with core.CANVAS_TASK_LOCK:
        generation = sum(task.get('status') in active_generation for task in core.CANVAS_TASKS.values())
    with core.PROJECT_AGENT_TASKS_LOCK:
        agent = sum(task.get('status') in active_generation for task in core.PROJECT_AGENT_TASKS.values())
    with core.PROJECT_MEDIA_IMPORT_TASKS_LOCK:
        upload = sum(task.get('status') in {'pending', 'queued', 'running'}
                     for task in core.PROJECT_MEDIA_IMPORT_TASKS.values())
    agent += sum(session['status'] in {'starting', 'busy', 'waiting_confirm'}
                 for session in await agent_host_manager.snapshot_sessions())
    return {'generation': generation, 'retrieval': active_retrieval_count(request.app.state.restart_project_store()),
            'agent': agent, 'upload': upload + len(request.app.state.service_uploads)}


@router.get('/preflight')
async def restart_preflight(request: Request, response: Response):
    require_local(request)
    response.headers['Cache-Control'] = 'no-store'
    return {'supported': _restart_launcher(request) is not None, 'counts': await active_counts(request)}


@router.post('', status_code=202)
async def restart_service(payload: RestartRequest, request: Request):
    require_local(request, write=True)
    restart = _restart_launcher(request)
    if restart is None:
        raise HTTPException(409, {'code': 'RESTART_UNSUPPORTED'})
    counts = await active_counts(request)
    state = request.app.state
    # No await between checking and claiming: only one request can signal this process.
    if state.service_restart_pending:
        raise HTTPException(409, {'code': 'RESTART_IN_PROGRESS'})
    if any(counts.values()) and not payload.confirmed:
        raise HTTPException(409, {'code': 'RESTART_CONFIRMATION_REQUIRED', 'counts': counts})
    state.service_restart_pending = True
    try:
        restart()
    except (OSError, RuntimeError):
        state.service_restart_pending = False
        logger.exception('Could not request service restart')
        raise HTTPException(503, {'code': 'RESTART_UNAVAILABLE'}) from None
    logger.info('Local service restart requested by %s; active work=%s', request.client.host, counts)
    return {'accepted': True}
