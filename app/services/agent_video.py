"""Agent-only approval and ownership for the shared project video queue (#572)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import unquote, urlsplit

from fastapi import HTTPException

from app.constants import NODE_TYPE_AGENT, NODE_TYPE_IMAGE
from app.services import agent_confirmation, agent_refs
from app.services.canvas_image_refs import ReferenceGraph, _input_key
from app.services.agent_errors import agent_error
from app.services.agent_host import agent_host_manager as host
from app.services.agent_video_quota import AgentVideoQuota, AgentVideoQuotaStorageError
from app.services.agent_video_wire import (
    AGENT_VIDEO_MODEL, AgentVideoFirstFrame, agent_video_profile_available, prepare_agent_video_plan,
)
from firefly_generation import ModelRoutingError
from firefly_projects import ProjectStoreError


TOOLS = ('video.preflight', 'video.generate', 'video.status', 'video.cancel')
CONFIRM_PREFIX = 'video-confirm-'
_TTL = 120
_MAX_PLANS = 256


def _router():
    from app.routers import api_project_library
    return api_project_library


def _video_store():
    return _router()._app_main.FIREFLY_PROJECT_STORE


def _video_preflight_stale():
    return agent_error(409, 'PREFLIGHT_STALE', '视频预检已失效；请按当前画布重新预检。')


def _sha(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=True).encode('ascii')).hexdigest()


def _video_route_unavailable():
    return agent_error(400, 'AGENT_VIDEO_UNAVAILABLE', 'Agent 视频仅支持 Soon 的 Veo 3.1 首发路线。')


@dataclass(frozen=True)
class Caller:
    project: str
    actor: str
    mcp_session: str = ''
    hosted: bool = False

    def check(self, canvas):
        node = next((row for row in canvas.get('nodes', []) if row.get('id') == self.actor), None)
        if not node or node.get('type') != NODE_TYPE_AGENT:
            raise agent_error(404, 'AGENT_NOT_FOUND', '找不到此项目的 Agent 节点。')
        carrier = node.get('mcp_session')
        if (self.mcp_session and carrier != self.mcp_session) or (not self.mcp_session and carrier):
            raise agent_error(403, 'PROJECT_MISMATCH', '此对话不属于当前调用会话。')
        runtime = node.get('agentCli') or 'pi'
        hosted = (node.get('agentHostSessions') or {}).get(runtime) or {}
        branch = hosted.get('current_branch') or node.get('current_branch') or hosted.get('extSessionId') or node.get('extSessionId')
        if not branch and not self.mcp_session:
            raise agent_error(409, 'AGENT_SESSION_REQUIRED', '请先在该 Agent 对话中开启会话。')
        # A turn, HTTP request or transient host epoch must not mint a new video balance.
        return _sha(self.project, self.actor, node.get('created_at'), runtime, branch, self.mcp_session)


@dataclass
class _Preview:
    caller: Caller
    session_id: str
    store: Any
    node_id: str
    frame: str | None
    task_id: str
    key: str
    expires: float
    fingerprint: str
    state: str = 'ready'
    note: str = ''
    job: asyncio.Task | None = field(default=None, repr=False)
    origin: agent_confirmation.Origin | None = field(default=None, repr=False)


_previews: dict[str, _Preview] = {}
_reset_gates: dict[tuple, asyncio.Task] = {}


def _quota(store, project):
    return AgentVideoQuota(store._project_directory(project))


def _quota_error(quota):
    return agent_error(429, 'VIDEO_QUOTA_EXHAUSTED', '已生成 50 条视频，额度已用完。',
                       '请在对话中等待用户决定是否重置；重置不会批准任何视频。',
                       details={'used': quota.used, 'limit': quota.limit})


def resolve_agent_video_provider(providers):
    eligible = [row for row in providers if isinstance(row, Mapping)
                and agent_video_profile_available(row, AGENT_VIDEO_MODEL)]
    if len(eligible) > 1:
        raise agent_error(409, 'AGENT_VIDEO_ROUTE_AMBIGUOUS', '有多个平台符合 Agent 视频首发路线，未选择平台。',
                          '请只保留一个符合条件的已启用平台，再重新预检。', retryable=False)
    if not eligible or not eligible[0].get('id'):
        raise _video_route_unavailable()
    return eligible[0]


def model_catalog(providers):
    try:
        provider = resolve_agent_video_provider(providers)
    except HTTPException as exc:
        # An ambiguous video route must not take the unrelated image catalog offline.
        return {'video_error': exc.detail} if exc.status_code == 409 else {}
    return {'video_models': [{
        'provider_id': provider['id'], 'provider_name': provider.get('name') or 'Soon', 'model': AGENT_VIDEO_MODEL,
        'input_modes': ['text', 'first_frame'], 'duration': [4, 6, 8], 'resolutions': ['720p'],
        'aspect_ratios': ['16:9', '9:16'], 'max_count': 1,
    }]}


def _video_frame_assets(graph, target, frame):
    def asset_of(item):
        if isinstance(item.get('asset_id'), str) and item['asset_id']:
            return item['asset_id']
        url = str(item.get('url') or item.get('localUrl') or '')
        if url.startswith(graph.prefix):
            return unquote(urlsplit(url).path[len(graph.prefix):])
        return ''

    blocked = {value for value in target.get('blockedInputRefs') or () if isinstance(value, str)}
    blocked_assets = {asset_of({'url': key[4:]}) for key in blocked if key.startswith('url|')}
    _, managed = graph._managed(target)
    # Evaluate exclusions on the whole identity set, before deduplication can hide an excluded alias.
    candidates = [*managed, *(item for source in graph._inputs(target) for item in graph._outputs(source, {target['id']}, {}))]
    for key in ('manualInputRefs', 'promptDraftAttachments', 'runPromptRefs'):
        candidates.extend(item for item in target.get(key) or () if isinstance(item, dict))
    candidates.extend(part for part in graph._saved_parts(target) if part.get('url'))
    for item in candidates:
        if _input_key(graph.hydrate(item)) in blocked:
            blocked_assets.add(asset_of(item))
    if frame and frame in blocked_assets:
        raise agent_refs.invalid('The selected first frame was excluded')
    for item in candidates:
        asset = asset_of(item)
        if _input_key(graph.hydrate(item)) in blocked or (asset and asset in blocked_assets):
            continue
        if (not frame or asset != frame or item.get('kind') not in (None, '', 'image')
                or item.get('role') in ('last_frame', 'reference_image')):
            raise agent_refs.invalid('Only one explicitly selected project first frame is supported')


def _build_video_plan(caller, node_id, frame, key, *, requested_provider=None):
    router = _router()
    store = _video_store()
    canvas = store.canvas(caller.project)
    session_id = caller.check(canvas)
    target = next((row for row in canvas.get('nodes', []) if row.get('id') == node_id), None)
    settings = (target or {}).get('runSettings')
    if (not target or target.get('type') != NODE_TYPE_IMAGE
            or not isinstance(settings, dict) or settings.get('apiKind') != 'video'):
        raise agent_refs.invalid('Select a saved project video target')
    provider = resolve_agent_video_provider(router._app_main.load_api_providers(read_only=True))
    provider_id = provider['id']
    if (requested_provider not in (None, provider_id)
            or settings.get('videoProvider') not in (None, '', provider_id)
            or settings.get('videoModel') not in (None, '', AGENT_VIDEO_MODEL)):
        raise _video_route_unavailable()
    if any(settings.get(name) for name in ('videoMultimodal', 'videoTrustedAsset', 'videoReturnLastFrame',
                                        'videoEnableUpsample', 'videoEnhancePrompt', 'videoCameraFixed', 'videoWatermark')):
        raise agent_refs.invalid('Agent video does not support these saved options')
    if (any(key in settings and (type(settings[key]) is not int or settings[key] != 1)
            for key in ('count', 'videoCount', 'n'))
            or any(isinstance(item, dict) and item.get('manual') and item.get('url')
                   for item in settings.get('videoTempShLinks') or ())):
        raise agent_refs.invalid('Agent video supports one result and no external input')
    graph = ReferenceGraph(canvas, caller.project)
    _video_frame_assets(graph, target, frame)
    if frame:
        frame = agent_refs.validate_asset_id(frame)
        agent_refs.media_image(store, caller.project, frame, reference=True)
    aspect = settings.get('videoAspect') or '16:9'
    resolution = settings.get('videoResolution') or '720p'
    size = {'16:9': '1280x720', '9:16': '720x1280'}.get(aspect) if isinstance(aspect, str) else None
    seconds = settings['videoDuration'] if 'videoDuration' in settings else 8
    seed = settings.get('videoSeed')
    if seed == '':
        seed = None
    prompt = graph.resolve(node_id)['prompt']
    if (not isinstance(prompt, str) or not prompt.strip() or type(seconds) is not int or not size
            or not isinstance(resolution, str) or (seed is not None and type(seed) is not int)
            or ('videoGenerateAudio' in settings and type(settings['videoGenerateAudio']) is not bool)):
        raise agent_refs.invalid('Save a video prompt and supported video settings first')
    owner = {'actor': caller.actor, 'session': session_id}
    payload = router.AgentVideoAdmission(
        provider_id=provider_id, model=AGENT_VIDEO_MODEL, routing_mode='manual', prompt=prompt,
        result_node_id=node_id, base_revision=canvas['revision'], idempotency_key=key,
        size=size, aspect_ratio=aspect, resolution=resolution.lower(), duration=seconds, seed=seed,
        generate_audio=settings.get('videoGenerateAudio') is True,
        quality=settings.get('videoQuality') or settings.get('quality') or 'auto',
        image_reference_asset_ids=[frame] if frame else [], agent_video_owner=owner,
    )
    snapshot = router.project_video_request(payload)
    refs = router.project_video_all_references(caller.project, payload)
    first_frame = None
    if refs:
        refs[0]['role'] = 'first_frame'
        with open(refs[0]['path'], 'rb') as source:
            content = source.read(10 * 1024 * 1024 + 1)
        if len(content) > 10 * 1024 * 1024:
            raise agent_refs.invalid('First frame is too large')
        first_frame = AgentVideoFirstFrame(refs[0]['adapter_url'], hashlib.sha256(content).hexdigest())
    wire = router.agent_project_video_wire(snapshot, provider_id, AGENT_VIDEO_MODEL, refs)
    token = router.PROJECT_MEDIA_ADAPTER_PROJECT.set(caller.project)
    try:
        approved = prepare_agent_video_plan(wire, provider, first_frame=first_frame)
    finally:
        router.PROJECT_MEDIA_ADAPTER_PROJECT.reset(token)
    route = router._app_main.route_video_generation(snapshot, [provider], provider_id=provider_id, model=AGENT_VIDEO_MODEL,
             adapter_incompatible_parameters=partial(router.project_video_adapter_incompatible_parameters, references=refs))
    latest = next((row for row in reversed(canvas.get('history') or [])
                   if isinstance(row, dict) and row.get('type') == 'online-video'
                   and row.get('result_node_id') == node_id and row.get('code') != router._VIDEO_UNSUBMITTED), {})
    preview = {**approved.public_preview(), 'provider_name': route.provider_name, 'count': 1,
               'possible_charge': True, 'prior_possible_charge': bool(latest.get('submission_unknown')),
               'references': [{'name': row['name'], 'role': 'first_frame'} for row in refs]}
    proof = _sha(session_id, target.get('created_at'), payload.model_dump(exclude={'base_revision'}), approved.binding, preview)
    return store, session_id, payload, snapshot, route, refs, provider, approved, proof, preview


def _video_origin(caller):
    session = host.conversation_session(caller.project, caller.actor)
    if not session or not session._current_turn_id or session._stopping:
        raise agent_error(409, 'AGENT_SESSION_REQUIRED', '请在此 Agent 的当前对话轮次中发起视频操作。')
    return agent_confirmation.Origin.capture(session)


def _fresh_video_plan(plan):
    if plan.origin is not None and not plan.origin.valid():
        raise _video_preflight_stale()
    state = _build_video_plan(plan.caller, plan.node_id, plan.frame, plan.key)
    if (state[0] is not plan.store or state[1] != plan.session_id or state[-2] != plan.fingerprint
            or (plan.origin is not None and not plan.origin.valid())):
        raise _video_preflight_stale()
    return state


def _forget_expired():
    now = time.monotonic()
    for key, row in list(_previews.items()):
        if row.expires < now and (row.job is None or row.job.done()):
            _previews.pop(key, None)


async def _gate(caller, tool, confirm_id, params, message, validate, *, origin=None):
    def decide(approved):
        if approved:
            try:
                validate()
            except (HTTPException, ProjectStoreError, ModelRoutingError, OSError, ValueError):
                raise _video_preflight_stale() from None
        result = {'approved': approved, 'reason': None if approved else 'rejected'}
        # Audit before eligibility; no model/tool response is a human acceptance.
        decide.audit(result)
        return result

    decide.strict_journal = True
    decide.origin = origin
    clock = asyncio.get_running_loop().time
    deadline = agent_confirmation.GuardDeadline(clock() + _TTL, clock)
    with agent_confirmation.confirmation_transport(hosted=caller.hosted):
        return await agent_confirmation.request(caller.project, caller.actor, tool, params, message, None,
                                                allow_automatic=False, confirm_id=confirm_id,
                                                decision_handler=decide, guard_deadline=deadline)


def _pending_gate(project, actor, confirm_id):
    session = host.conversation_session(project, actor)
    if session and isinstance(confirm_id, str) and confirm_id.startswith(CONFIRM_PREFIX):
        for handler in session.confirm_handlers:
            if getattr(handler, 'batch_confirm_id', None) == confirm_id and handler.batch_pending():
                return handler
    raise agent_error(409, 'CONFIRM_STALE', '此视频确认已结束或不属于当前对话。')


def human_token(project, actor, confirm_id):
    return _pending_gate(project, actor, confirm_id).batch_decision_token


async def human_decide(project, actor, body):
    args = agent_refs.require_object(body, 'video decision', required=('confirm_id', 'approved', 'decision_token'))
    approved, token, confirm_id = args['approved'], args['decision_token'], args['confirm_id']
    if type(approved) is not bool or not isinstance(token, str) or len(token) > 128 or not token.isascii():
        raise agent_refs.invalid('Invalid video decision')
    handler = _pending_gate(project, actor, confirm_id)
    if not hmac.compare_digest(token, handler.batch_decision_token):
        raise agent_error(403, 'CONFIRM_TOKEN_INVALID', '视频确认凭证不匹配。')
    try:
        await handler(confirm_id, approved)
    except HTTPException:
        # A valid human decision that cannot be validated or audited must consume the old grant.
        try:
            handler.batch_stop()
        except HTTPException:
            pass  # The strict handler still resolves the in-memory gate as denied.
        raise
    return {'ok': True, 'confirm_id': confirm_id, 'approved': approved}


def _show_reset(caller, store, session_id, quota):
    key = (id(store), caller.project, session_id, quota.epoch)
    if key in _reset_gates:
        return
    confirm_id = CONFIRM_PREFIX + uuid.uuid4().hex

    def validate():
        if store is not _video_store() or caller.check(store.canvas(caller.project)) != session_id:
            raise _video_preflight_stale()

    async def reset():
        try:
            decision = await _gate(caller, 'video.quota.reset', confirm_id,
                                   {'video_quota': {'used': quota.used, 'limit': quota.limit}},
                                   '已生成 50 条视频，是否重置额度继续？仅重置视频额度，不批准任何视频生成。', validate)
            if decision['approved']:
                validate()
                await asyncio.to_thread(_quota(store, caller.project).reset, session_id,
                                        expected_epoch=quota.epoch, approval_id=confirm_id, actor_id=caller.actor)
        except (HTTPException, AgentVideoQuotaStorageError, ProjectStoreError):
            # Reset errors never grant video approval or credit.
            return
        finally:
            _reset_gates.pop(key, None)

    _reset_gates[key] = asyncio.create_task(reset())


def _video_confirmation_message(video):
    refs = '、'.join(ref['name'] for ref in video['references']) or '无'
    audio = '开启' if video['generate_audio'] else '关闭'
    warning = '前一笔可能已扣费；' if video['prior_possible_charge'] else ''
    return (f'{warning}确认提交一条在线视频？服务商可能扣费。\n'
            f'{video["provider_name"]} · {video["model"]}｜1 条｜{video["duration"]} 秒｜'
            f'{video["resolution"]}｜{video["aspect_ratio"]}｜音频：{audio}｜首帧：{refs}\n'
            f'提示词：{video["prompt"]}')


async def _dispatch_after_approval(plan, quota):
    caller, store = plan.caller, plan.store
    confirm_id = CONFIRM_PREFIX + plan.key
    try:
        state = await asyncio.to_thread(_fresh_video_plan, plan)
        decision = await _gate(caller, 'video.generate', confirm_id, {'video': state[-1], 'node_id': plan.node_id},
                               _video_confirmation_message(state[-1]), lambda: _fresh_video_plan(plan),
                               origin=plan.origin)
        if not decision['approved']:
            plan.state, plan.note = 'not_submitted', decision.get('reason') or 'rejected'
            return
        _, _, payload, snapshot, route, refs, provider, approved, _, _ = await asyncio.to_thread(_fresh_video_plan, plan)
        ledger = _quota(store, caller.project)

        async def before_submit(enter_dispatch):
            # Read local config and media before locking; the adapter already holds the approved wire snapshot.
            current = await asyncio.to_thread(_fresh_video_plan, plan)
            result = await enter_dispatch(ledger.claim_dispatch, plan.session_id, confirm_id, expected_epoch=quota.epoch,
                                          expected_store=store, expected_revision=current[2].base_revision)
            if result is None:
                raise _video_preflight_stale()
            if result.outcome == 'exhausted':
                _show_reset(caller, store, plan.session_id, result.quota)
                raise _quota_error(result.quota)
            if result.outcome != 'claimed':
                raise _video_preflight_stale()

        # Registration uses blocking Store I/O. Once entered, cancellation must join it and use the shared CAS.
        plan.state = 'registering'
        await _router().start_agent_project_video(caller.project, plan.task_id, payload, snapshot, route, refs,
                                                 provider, store, approved, before_submit)
        plan.state = 'dispatched'
    except (HTTPException, AgentVideoQuotaStorageError, ProjectStoreError, ModelRoutingError, ValueError, OSError) as exc:
        detail = getattr(exc, 'detail', None)
        plan.state = 'not_submitted'
        plan.note = detail.get('code', 'PREFLIGHT_STALE') if isinstance(detail, dict) else 'PREFLIGHT_STALE'
    except asyncio.CancelledError:
        plan.state, plan.note = 'not_submitted', 'stopped'
        raise


async def call_agent_video(tool, caller, args):
    store = _video_store()
    try:
        canvas = await asyncio.to_thread(store.canvas, caller.project)
        session_id = caller.check(canvas)
        if tool == 'video.preflight':
            args = agent_refs.require_object(args, 'video preflight', required=('node_id',),
                optional=('provider_id', 'model', 'first_frame_asset_id'))
            if args.get('model', AGENT_VIDEO_MODEL) != AGENT_VIDEO_MODEL:
                raise _video_route_unavailable()
            requested_provider = (agent_refs.identifier(args['provider_id'], 'provider_id') if 'provider_id' in args else None)
            node_id = agent_refs.identifier(args['node_id'], 'node_id')
            frame = args.get('first_frame_asset_id')
            if 'first_frame_asset_id' in args:
                frame = agent_refs.validate_asset_id(frame)
            origin = _video_origin(caller) if caller.hosted else None
            key = uuid.uuid4().hex
            state = await asyncio.to_thread(_build_video_plan, caller, node_id, frame, key,
                                            requested_provider=requested_provider)
            if state[0] is not store or state[1] != session_id:
                raise _video_preflight_stale()
            _forget_expired()
            if len(_previews) >= _MAX_PLANS:
                raise agent_error(429, 'VIDEO_PREFLIGHT_BUSY', '视频预检队列已满，请稍后再试。')
            _previews[key] = _Preview(caller, session_id, store, node_id, frame, 'project_vid_' + key,
                                      key, time.monotonic() + _TTL, state[-2], origin=origin)
            return {'preflight_id': key, 'video': state[-1]}
        if tool == 'video.generate':
            key = agent_refs.require_object(args, 'video generate', required=('preflight_id',))['preflight_id']
            plan = _previews.get(key) if isinstance(key, str) else None
            if not plan:
                if isinstance(key, str) and len(key) == 32 and all(ch in '0123456789abcdef' for ch in key):
                    task_id = 'project_vid_' + key
                    durable = _router().durable_project_video_task(canvas, task_id)
                    if durable and _router()._video_task_owner(durable) == {'actor': caller.actor, 'session': session_id}:
                        # A restart can identify an earlier task, never reconstruct approval.
                        return {'task_id': task_id, 'status': durable['status']}
                raise _video_preflight_stale()
            if plan.caller != caller or plan.store is not store or plan.session_id != session_id:
                raise _video_preflight_stale()
            if plan.state == 'ready':
                if (plan.expires < time.monotonic() or (plan.origin is not None
                        and (not plan.origin.valid() or host.get_current_turn_id(caller.project, caller.actor) != plan.origin.turn))):
                    raise _video_preflight_stale()
                quota = await asyncio.to_thread(_quota(store, caller.project).status, session_id)
                if not quota.remaining:
                    _show_reset(caller, store, session_id, quota)
                    raise _quota_error(quota)
                if plan.state == 'ready':
                    plan.state = 'awaiting_confirmation'
                    plan.job = asyncio.create_task(_dispatch_after_approval(plan, quota))
            return {'task_id': plan.task_id, 'status': plan.state}
        if tool not in ('video.status', 'video.cancel'):
            raise agent_refs.invalid('Unknown video tool')
        args = agent_refs.require_object(args, tool, required=('task_id',),
                                        optional=('recover',) if tool == 'video.status' else ())
        task_id = agent_refs.identifier(args['task_id'], 'task_id')
        if type(args.get('recover', False)) is not bool:
            raise agent_refs.invalid('recover must be a boolean')
        plan = next((row for row in _previews.values() if row.task_id == task_id), None)
        if plan and plan.store is store and plan.caller == caller and plan.session_id == session_id:
            if tool == 'video.cancel' and plan.job:
                if plan.state == 'awaiting_confirmation':
                    plan.job.cancel()
                    await asyncio.gather(plan.job, return_exceptions=True)
                    plan.state, plan.note = 'not_submitted', 'stopped'
                elif plan.state == 'registering':
                    await asyncio.shield(plan.job)
            if plan.state != 'dispatched':
                return {'task_id': task_id, 'status': plan.state, 'reason': plan.note}
        return await _router().agent_project_video_control(caller.project, task_id, {'actor': caller.actor, 'session': session_id},
                       cancel=tool == 'video.cancel', recover=args.get('recover', False), store=store)
    except AgentVideoQuotaStorageError:
        raise agent_error(503, 'VIDEO_QUOTA_UNAVAILABLE', '无法安全确认视频额度；未发送请求。') from None
    except ModelRoutingError:
        raise _video_route_unavailable() from None
    except (ProjectStoreError, ValueError, OSError):
        raise agent_refs.invalid('Saved video settings or first frame are unavailable') from None
