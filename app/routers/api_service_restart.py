"""Local restart handshake. Launcher capabilities exist only on owned server processes."""
import asyncio
import ipaddress
import logging
import os
import re
import secrets
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.responses import JSONResponse

from app import core

router = APIRouter(prefix='/api/service/restart')
logger = logging.getLogger(__name__)
_SAVE_CHECK_TIMEOUT = 2.5
_LOOPBACK_HOST = re.compile(r'(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?')
_JSON_UPLOAD_PATHS = frozenset({
    '/api/ai/upload-base64', '/api/ai/import-local-image', '/api/cloud-video/upload',
    '/api/local-assets/import-urls', '/api/runninghub/upload-asset', '/api/temp-sh/upload',
})


class LossConsent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    discard_token: str | None = Field(default=None, min_length=1, max_length=128)


class RestartRequest(LossConsent):
    confirmed: StrictBool = False


class DesktopTransitionRequest(LossConsent):
    action: Literal['exit', 'restart']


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


class ServiceStopAdmission:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope['type'] != 'http' or scope['method'] in {'GET', 'HEAD', 'OPTIONS'}
                or scope['path'].rstrip('/') in {'/api/service/restart', '/api/service/restart/desktop'}):
            await self.app(scope, receive, send)
            return
        state = scope['app'].state
        if state.service_save_check_active or state.service_restart_pending:
            await JSONResponse({'detail': {'code': 'SHUTDOWN_WRITE_NOT_ACCEPTED'}}, status_code=503)(scope, receive, send)
            return
        state.service_writes += 1
        try:
            await self.app(scope, receive, send)
        finally:
            state.service_writes -= 1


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


def _require_loss_consent(state, store, action, dirty, consent):
    if not dirty or consent == (store, action, dirty):
        return
    challenges = state.service_save_challenges
    for token, (expiry, *_scope) in tuple(challenges.items()):
        if expiry <= time.monotonic():
            del challenges[token]
    if len(challenges) >= 16:
        del challenges[next(iter(challenges))]
    token = secrets.token_urlsafe(24)
    challenges[token] = (time.monotonic() + 600, store, action, dirty)
    raise HTTPException(409, {'code': 'UNSAVED_PROJECTS', 'count': len(dirty), 'discard_token': token})


async def _wait_for_service_save_progress(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'})
    await asyncio.sleep(min(0.02, remaining))


async def _acquire_shutdown_library_lock(lock, deadline):
    # Media previews and save-status reads use this lock too; a brief reader is not evidence of a stuck save.
    while time.monotonic() < deadline:
        if lock.acquire(blocking=False):
            return
        await _wait_for_service_save_progress(deadline)
    raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'})


async def _save_shutdown_projects(store, deadline):
    try:
        # A blocked native write may outlive the deadline; this worker cannot signal the launcher.
        return await asyncio.wait_for(asyncio.to_thread(store.save_before_shutdown, deadline),
                                      timeout=max(0.0, deadline - time.monotonic()))
    except TimeoutError:
        raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'}) from None


async def _request_service_stop(request, *, action, launch, discard_token, check_work):
    state = request.app.state
    if state.service_restart_pending:
        raise HTTPException(409, {'code': 'RESTART_IN_PROGRESS'})
    if state.service_save_check_active:
        raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'})
    state.service_save_check_active = True
    try:
        # 用户 2026-12-09 裁定：默认不离开；放弃只授权当前动作和这一批未落盘修订。
        deadline = time.monotonic() + _SAVE_CHECK_TIMEOUT
        while state.service_writes:
            await _wait_for_service_save_progress(deadline)
        if check_work:
            try:
                counts = await asyncio.wait_for(check_work(), timeout=max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'}) from None
            if counts:
                raise HTTPException(409, {'code': 'RESTART_CONFIRMATION_REQUIRED', 'counts': counts})
        challenge = state.service_save_challenges.pop(discard_token, None) if discard_token else None
        consent = challenge[1:] if challenge and challenge[0] > time.monotonic() else None
        lock = core.PROJECT_LIBRARY_SWITCH_LOCK
        await _acquire_shutdown_library_lock(lock, deadline)
        try:
            store = state.restart_project_store()
        finally:
            lock.release()
        if store is None:
            raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'})
        dirty = await _save_shutdown_projects(store, deadline)
        _require_loss_consent(state, store, action, dirty, consent)
        rechecked = False
        while True:
            await _acquire_shutdown_library_lock(lock, deadline)
            try:
                if store is not state.restart_project_store():
                    raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'})
                reservation = store.reserve_shutdown(dirty)
                if reservation is not None:
                    reserved, current = reservation
                    if reserved:
                        state.service_restart_pending = True
                        try:
                            launch()
                        except (OSError, RuntimeError):
                            state.service_restart_pending = False
                            store.release_shutdown()
                            logger.exception('Could not request service %s', action)
                            raise HTTPException(503, {'code': 'RESTART_UNAVAILABLE'}) from None
                        break
            finally:
                lock.release()
            if reservation is None:
                await _wait_for_service_save_progress(deadline)
            elif not current:
                dirty = {}
            elif rechecked:
                raise HTTPException(503, {'code': 'SHUTDOWN_CHECK_BUSY'})
            else:
                # A newer revision that arrived after the disk check is not proof of a failed save.
                rechecked = True
                dirty = await _save_shutdown_projects(store, deadline)
                _require_loss_consent(state, store, action, dirty, consent)
    finally:
        state.service_save_check_active = False
    logger.info('Local service %s requested; acknowledged unsaved projects=%d', action, len(dirty))
    return {'accepted': True}


@router.post('', status_code=202)
async def restart_service(payload: RestartRequest, request: Request):
    require_local(request, write=True)
    restart = _restart_launcher(request)
    if restart is None:
        raise HTTPException(409, {'code': 'RESTART_UNSUPPORTED'})

    async def unconfirmed_work():
        counts = await active_counts(request)
        return counts if any(counts.values()) and not payload.confirmed else None

    return await _request_service_stop(request, action='restart', launch=restart,
                                       discard_token=payload.discard_token, check_work=unconfirmed_work)


@router.post('/desktop', status_code=202)
async def desktop_transition(payload: DesktopTransitionRequest, request: Request):
    require_local(request, write=True)
    state = request.app.state
    owner = getattr(state, 'desktop_control_token', None)
    offered = request.headers.getlist('x-firefly-desktop-control')
    if not owner or len(offered) != 1 or not secrets.compare_digest(owner.encode(), offered[0].encode()):
        raise HTTPException(403, core.SAME_ORIGIN_DETAIL)
    launch = _restart_launcher(request) if payload.action == 'restart' else getattr(state, 'exit_service', None)
    if launch is None or os.environ.get('FIREFLY_TEST_MODE'):
        raise HTTPException(409, {'code': 'RESTART_UNSUPPORTED'})
    return await _request_service_stop(request, action=payload.action, launch=launch,
                                       discard_token=payload.discard_token, check_work=None)
