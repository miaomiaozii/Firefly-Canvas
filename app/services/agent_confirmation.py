"""Live approval ownership and detached tool delivery, scoped to one logical turn."""
import asyncio
import contextvars
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
import inspect
import json
import logging
import secrets
import time
from typing import Callable
from uuid import uuid4

from fastapi import HTTPException

from app.constants import NODE_TYPE_AGENT, NODE_TYPE_GROUP
from app.services.agent_errors import agent_error, translate_detail
from app.services.agent_ops_context import current_agent_ops_context
from app.services.agent_tools_manifest import IMAGE_ACTION_TOOLS

_current = contextvars.ContextVar('agent_confirmation', default=None)
_transport_hosted = contextvars.ContextVar('agent_confirmation_hosted', default=True)


@contextmanager
def confirmation_transport(*, hosted):
    token = _transport_hosted.set(hosted)
    try:
        yield
    finally:
        _transport_hosted.reset(token)


_LOG = logging.getLogger(__name__)


def image_primary_routes_line(rows):
    fields = (('size', '尺寸'), ('aspect_ratio', '比例'), ('resolution', '分辨率'),
              ('quality', '质量'), ('output_format', '格式'), ('count', '张数'))
    routes = {}
    for row in rows:
        pair = (row['model'], row['provider'])
        values = tuple(row.get(key) for key, _ in fields)
        routes.setdefault(pair, {})[values] = None
    lines = []
    for (model, provider), variants in routes.items():
        lines.append(f'{model} · {provider}')
        for values in variants:
            lines.append(' · '.join(f'{label}：{value if value is not None else "服务商默认"}'
                                    for (_, label), value in zip(fields, values)))
    return '\n主路由（模型 · 服务商）：\n' + '\n'.join(lines) if lines else ''


def _api():
    from app.routers import api_agent_tools
    return api_agent_tools


@dataclass
class Origin:
    session: object
    host: str
    generation: int
    epoch: str
    turn: str | None
    user_turn: str | None
    hosted: bool

    @classmethod
    def capture(cls, session, turn=None):
        return cls(session, session.agent_cli, session.generation, session.input_epoch,
                   turn or session._current_turn_id,
                   session._last_user_turn_id or session._current_turn_id,
                   bool((session._current_turn_id or session._last_user_turn_id)
                        and (session.is_running or session._reader_task is not None)))

    def valid(self):
        from app.services.agent_host import agent_host_manager as host
        s = self.session
        return (host.conversation_session(s.project_id, s.node_id) is s and not s._stopping
                and (s.agent_cli, s.generation, s.input_epoch) == (self.host, self.generation, self.epoch)
                and (s._last_user_turn_id or s._current_turn_id) in (None, self.user_turn))

    async def continue_with(self, result):
        if self.hosted and self.turn and self.valid():
            from app.services.agent_host import agent_host_manager as host
            await host.send_system_continuation(self.session,
                '系统确认操作已结束，请根据结果继续，不要重复执行：' + json.dumps(result, ensure_ascii=False, default=str),
                turn_id=self.turn, host=self.host, generation=self.generation, epoch=self.epoch)


LAYOUT_CONFIRM_PREFIX = 'layout-confirm-'
_LAYOUT_ACTION_NAMES = {
    'canvas.align': '对齐节点',
    'canvas.distribute': '分布节点',
    'canvas.group_arrange': '组内排版',
    'canvas.arrange_groups': '排列组框',
    'canvas.group_create': '创建排版框',
    'canvas.group_add': '加入排版框',
    'canvas.group_remove': '移出排版框',
    'canvas.ungroup': '解组',
    'canvas.create_node': '创建卡片并加入组框',
}


def _stale_layout_approval():
    return agent_error(409, 'CONFIRM_STALE', 'Layout confirmation is no longer actionable',
                       '查看当前确认结果；如仍需要排版，请基于最新画布重新发起。', retryable=False)


async def decide_layout_approval(session, confirm_id, approved):
    if type(approved) is not bool:
        raise agent_error(400, 'INVALID_ARGUMENT', 'approved must be a boolean')
    for handler in list(session.confirm_handlers) if session else ():
        if getattr(handler, 'layout_confirm_id', None) == confirm_id:
            await handler(confirm_id, approved)
            return {'ok': True, 'confirm_id': confirm_id, 'approved': approved}
    raise _stale_layout_approval()


class LayoutApproval:
    """One human approval for a hosted response and one exact canvas revision (#531)."""

    def __init__(self, origin, store, revision):
        self.origin = origin
        self.store = store
        self.revision = revision
        session = origin.session
        self.epoch = session._layout_response_epoch
        self.reason = None if session._turn_open or session._retrying else 'turn_ended'
        self.publish_result = None
        self.committed = False

    def invalid_reason(self, canvas=None):
        session = self.origin.session
        if self.reason is None:
            if session._layout_response_epoch != self.epoch:
                self.reason = 'turn_ended'
            elif not self.origin.valid() or session._current_turn_id != self.origin.turn:
                self.reason = 'session_ended'
            else:
                if canvas is None:
                    canvas = self.store.canvas(session.project_id)
                if canvas.get('revision') != self.revision:
                    self.reason = 'canvas_changed'
        return self.reason

    def require_valid(self, canvas=None):
        if self.invalid_reason(canvas):
            raise _stale_layout_approval()

    def mark_committed(self):
        self.committed = True

    async def finish(self):
        if self.publish_result is not None:
            await self.publish_result({'approved': self.committed,
                                       'reason': None if self.committed else self.reason or 'execution_unverified'})


class WaitingOperation:
    def __init__(self, origin):
        self.origin = origin
        self.pending = asyncio.get_running_loop().create_future()
        self.snapshot = None
        self.admitted = False
        self.providers = None
        self.layout_approval = None

    def check(self, project, canvas, *, admit=False):
        if self.snapshot is None:
            return
        if (not self.origin.valid() or project != self.origin.session.project_id
                or not any(n.get('id') == self.origin.session.node_id and n.get('type') == NODE_TYPE_AGENT
                           for n in canvas.get('nodes', []))
                or (not self.admitted and canvas != self.snapshot)
                or (self.providers is not None and self.providers != _api()._app_main.load_api_providers(read_only=True))):
            raise agent_error(409, 'CONFIRM_STALE', 'Confirmation inputs or owning session changed',
                              '重新读取画布和预检，不复用旧批准。', retryable=False)
        if admit:
            self.admitted = True


def validate_pending(project, canvas, *, admit=False):
    state = _current.get()
    if state:
        state.check(project, canvas, admit=admit)


@contextmanager
def generation_settlement():
    """Already admitted image work must settle even after its approval origin expires."""
    token = _current.set(None)
    try:
        yield
    finally:
        _current.reset(token)


def originating_turn():
    state = _current.get()
    return state.origin.turn if state and state.origin else None


def resumable(function):
    """Let the HTTP/MCP receipt end while the original, single execution waits."""
    signature = inspect.signature(function)

    @wraps(function)
    async def wrapped(*args, **kwargs):
        if _current.get() is not None:
            return await function(*args, **kwargs)
        from app.services.agent_host import agent_host_manager as host
        values = signature.bind(*args, **kwargs).arguments
        context = current_agent_ops_context()
        caller = values.get('caller') or values.get('retry_caller')
        project = values.get('project_id') or getattr(caller, 'project', None)
        request = values.get('request')
        actor = (request.query_params.get('agent_node_id', '') if request else
                 values.get('agent_node_id') or getattr(caller, 'actor', None))
        session = host.conversation_session(project, actor) if project and actor else None
        origin = Origin.capture(session, context.turn_id if context else None) if session else None
        if origin and caller and getattr(caller, 'client', ''):
            origin.hosted = False
        state = WaitingOperation(origin)

        async def execute():
            token = _current.set(state)
            try:
                return await function(*args, **kwargs)
            finally:
                _current.reset(token)

        task = _api()._track_lifetime_task(asyncio.create_task(execute()))
        try:
            completed, _ = await asyncio.wait((task, state.pending), return_when=asyncio.FIRST_COMPLETED)
            if task in completed:
                return task.result()
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise

        async def finish():
            try:
                result = await task
            except asyncio.CancelledError:
                return
            except Exception as exc:
                result = {'error': translate_detail(getattr(exc, 'status_code', 500),
                                                    getattr(exc, 'detail', str(exc)))}
            layout = state.layout_approval
            if state.origin and not (layout and layout.reason in ('turn_ended', 'canvas_changed')):
                try:
                    await state.origin.continue_with(result)
                except Exception:
                    _LOG.exception('Approved operation completed but its system continuation could not be delivered')

        _api()._track_lifetime_task(contextvars.Context().run(asyncio.create_task, finish()))
        return state.pending.result()

    return wrapped


def _owned_entity(project, actor, tool, params, canvas, turn):
    """Only committed server journal creation deltas can grant the exception."""
    from app.services.agent_ops_store import list_operations, list_turn_snapshot
    from app.services.agent_ops_delta import _id
    from firefly_opsdb import OpsDb
    store = _api()._app_main.FIREFLY_PROJECT_STORE
    db = OpsDb(store.root)
    if tool == 'canvas.delete_node':
        if not turn:
            return False
        entity = next((n for n in canvas.get('nodes', []) if n['id'] == params.get('node_id')), None)
        if not entity or entity.get('userTouchedAt') is not None:
            return False
        kind, ident = 'node', entity['id']
        records = list_turn_snapshot(db, project, turn)
    elif tool in ('canvas.disconnect', 'canvas.delete_edge'):
        source, target = params.get('from_node', params.get('from')), params.get('to_node', params.get('to'))
        entity = next((e for e in canvas.get('connections', []) if (e.get('from'), e.get('to')) == (source, target)), None)
        if not entity:
            return False
        kind, ident = 'connection', _id(entity, 'connection')
        records = list_operations(db, project, limit=1000)
    else:
        return False
    for record in records:
        if record['undone'] or record['agent_node_id'] != actor:
            continue
        for change in record['after']:
            if (change['entity'], change['id'], change['path']) == (kind, ident, []):
                previous = next((old for old in record['before'] if
                                 (old['entity'], old['id'], old['path']) == (kind, ident, [])), None)
                if previous and not previous['before']['present'] and change['after'].get('value') == entity:
                    return True
    return False


def target_node_ids(params, *, prepared=None, tool=None):
    """Project execution targets; only server-side preparation may override them."""
    if not isinstance(params, dict):
        return []
    if prepared is not None:
        candidates = prepared
    elif tool in ('canvas.disconnect', 'canvas.delete_edge'):
        candidates = [params.get('from_node', params.get('from')), params.get('to_node', params.get('to'))]
    elif tool is not None and tool not in (
            'generate.trigger', 'generate.retry', 'generate.request_batch', 'canvas.batch_edit') and 'node_id' in params:
        candidates = [params['node_id']]
    else:
        preflight = params.get('preflight')
        rows = preflight.get('items', [preflight]) if isinstance(preflight, dict) else preflight
        candidates = [row.get('node_id') for row in rows or [] if isinstance(row, dict)] if isinstance(rows, list) else []
        if not candidates:
            ids = params.get('node_ids')
            candidates = [params.get('node_id'), *(ids if isinstance(ids, list) else []),
                          params.get('from_node', params.get('from')), params.get('to_node', params.get('to'))]
            nodes = params.get('nodes')
            candidates += [row.get('id') for row in nodes or [] if isinstance(row, dict)] if isinstance(nodes, list) else []
    return list(dict.fromkeys(value for value in candidates if isinstance(value, str) and value.strip())) if isinstance(candidates, list) else []


@dataclass(frozen=True)
class GuardDeadline:
    at: float
    clock: Callable[[], float]

    def expired(self):
        return self.clock() >= self.at

    def wall_ms(self):
        return int((time.time() + (self.at - self.clock())) * 1000)


async def request(project, actor, tool, params, message, timeout, *, allow_automatic=True,
                  transient_session=None, cancel_event=None, confirm_id=None, prepared_target_node_ids=None,
                  waiting_guard=None, decision_handler=None, layout_approval=None,
                  guard_deadline: GuardDeadline | None = None, outer_deadline: float | None = None):
    from app.services.agent_host import agent_host_manager as host, SAFETY_FLOOR_TOOLS
    store = _api()._app_main.FIREFLY_PROJECT_STORE
    canvas = store.canvas(project)
    node = next((n for n in canvas.get('nodes', []) if n.get('id') == actor and n.get('type') == NODE_TYPE_AGENT), None)
    if node is None:
        raise agent_error(404, 'NODE_NOT_FOUND', 'Confirmation Agent node does not exist',
                          '先选择当前画布上已有的 Agent 节点。', details={'node_id': actor})
    session = transient_session or await host.get_or_create_session(project, actor)
    if node.get('agentCli') and node['agentCli'] != session.agent_cli and not session.is_busy:
        from app.routers.api_agent_nodes import _apply_node_host
        _apply_node_host(project, actor, session)
    autonomy = node.get('autonomy') or session.autonomy or 'standard'
    session.autonomy = autonomy
    state = _current.get()
    origin = (getattr(decision_handler, 'origin', None)
              or (state.origin if state and state.origin else Origin.capture(session)))
    if not _transport_hosted.get():
        origin.hosted = False
    if state:
        state.origin = origin
    owned = _owned_entity(project, actor, tool, params, canvas, session._current_turn_id) if tool in (
        'canvas.delete_node', 'canvas.delete_edge', 'canvas.disconnect') else False
    paid_edit = tool in ('canvas.edit_erase', *IMAGE_ACTION_TOOLS) or (
        tool == 'canvas.edit_outpaint' and params.get('fill') is True)
    paid = paid_edit or tool in ('generate.trigger', 'generate.retry', 'canvas.batch_edit')
    if owned or (allow_automatic and not paid_edit and autonomy == 'autonomous' and tool not in SAFETY_FLOOR_TOOLS):
        return {'approved': True}
    if tool == 'canvas.delete_node':
        from app.services.agent_node_state import count_projected_group_images, project_group_member_ids

        # Describe the same saved canvas the approval gate inspected (#558).
        by_id = {row['id']: row for row in canvas.get('nodes', []) if row.get('id')}
        target = by_id.get(params.get('node_id'))
        if target and target.get('type') == NODE_TYPE_GROUP:
            images = count_projected_group_images(target)
            members = len(project_group_member_ids(target, by_id))
            if images or members:
                message += f'（内含 {images} 张图、{members} 个成员）'
    if layout_approval is not None:
        layout_approval.require_valid(canvas)
    if state:
        state.layout_approval = layout_approval
        state.snapshot = deepcopy(canvas)
        if paid:
            state.providers = deepcopy(_api()._app_main.load_api_providers(read_only=True))
    prefix = LAYOUT_CONFIRM_PREFIX if layout_approval is not None else 'confirm-'
    confirm_id = confirm_id or prefix + uuid4().hex[:12]
    decision = asyncio.get_running_loop().create_future()
    metadata = {'host': origin.host, 'generation': origin.generation, 'turn_id': origin.turn,
                'target_node_ids': target_node_ids(params, prepared=prepared_target_node_ids, tool=tool)}

    strict = getattr(decision_handler, 'strict_journal', False)
    if strict:
        metadata.update(getattr(decision_handler, 'audit_metadata', {}))
    audited_resolution = None
    resolution_saved = False
    guard_expired = False

    def persist(event, following=None):
        nonlocal resolution_saved
        # Resolving an old approval must remove its replay card after a host switch too.
        options = {'following': following} if following else {}
        persisted = host._persist_event(session, event, host=origin.host, generation=origin.generation,
                                        recovery=event['type'] == 'confirm_resolved', **options)
        if persisted and event['type'] == 'confirm_resolved':
            resolution_saved = True
        if strict and not persisted:
            raise agent_error(500, 'JOURNAL_WRITE_FAILED', 'Batch audit could not be saved',
                              'Read the current batch before deciding again; do not replay uncertain effects.',
                              retryable=False)

    async def publish(event, *, saved=False):
        if not saved:
            persist(event)
        for handler in list(session.event_handlers):
            try:
                await handler(session, event)
            except Exception:
                pass

    waiting_guard = waiting_guard or getattr(decision_handler, 'waiting_guard', None)

    def invalidation():
        if cancel_event and cancel_event.is_set():
            return 'stopped'
        if not origin.valid():
            return 'session_ended'
        # Opt-in guards reuse this waiter; stale human previews need no second task or user response.
        if waiting_guard is not None:
            try:
                waiting_guard()
            except HTTPException:
                return 'session_ended'
        if guard_deadline is not None and guard_deadline.expired():
            return 'timeout'
        return None

    async def response(cid, approved):
        nonlocal guard_expired
        if cid != confirm_id:
            if decision_handler is not None:
                raise agent_error(409, 'CONFIRM_STALE', 'Decision belongs to another batch confirmation')
            return
        if decision_handler is not None:
            if decision.done() or invalidation():
                raise agent_error(409, 'CONFIRM_STALE', 'Batch confirmation is no longer pending')
            result = decision_handler(approved)
            if inspect.isawaitable(result):
                result = await result
            if decision.done() or invalidation():
                raise agent_error(409, 'CONFIRM_STALE', 'Batch gate changed during decision validation')
            decision.set_result(result)
        elif layout_approval is not None:
            if decision.done():
                raise _stale_layout_approval()
            layout_approval.require_valid()
            decision.set_result({'approved': approved, 'reason': None if approved else 'rejected'})
        elif type(approved) is bool and not decision.done():
            invalid = invalidation()
            guard_expired = invalid == 'timeout'
            decision.set_result({'approved': approved and not invalid,
                                 'reason': 'session_ended' if invalid else (None if approved else 'rejected')})

    if layout_approval is not None:
        response.layout_confirm_id = confirm_id

    async def publish_resolution(result, *, timed_out=False):
        event = {'type': 'confirm_resolved', 'confirm_id': confirm_id, 'tool': tool, **result, **metadata}
        if timed_out:
            event['expiry_reason'] = 'timeout'
        await publish(event)

    if strict:
        def audit(result):
            nonlocal audited_resolution
            event = {'type': 'confirm_resolved', 'confirm_id': confirm_id, 'tool': tool, **result, **metadata}
            persist(event)
            audited_resolution = event

        decision_handler.audit = audit

        def stop():
            result = {'approved': False, 'reason': 'stopped'}
            try:
                audit(result)
            finally:
                if not decision.done():
                    decision.set_result(result)

        response.batch_stop = stop

    if decision_handler is not None:
        response.batch_confirm_id = confirm_id
        response.batch_decision_token = secrets.token_urlsafe(32)
        response.batch_pending = lambda: not decision.done() and not invalidation()

        def prepare_replace(new_id, new_params, new_message, revision):
            old_event = {'type': 'confirm_resolved', 'confirm_id': confirm_id, 'tool': tool,
                         'approved': False, 'reason': 'replaced' if new_id else 'empty_batch', **metadata, **revision}
            new_event = ({'type': 'confirm', 'confirm_id': new_id, 'tool': tool,
                          'params': deepcopy(new_params), 'message': new_message, **metadata, **revision,
                          'target_node_ids': target_node_ids(new_params, tool=tool)}
                         if new_id else None)
            persist(old_event, [new_event] if new_event is not None else None)
            return old_event, new_event

        def replace(saved=None):
            nonlocal audited_resolution
            if not decision.done():
                audited_resolution = saved
                decision.set_result({'approved': False, 'reason': 'replaced'})

        response.batch_prepare_replace = prepare_replace
        response.batch_replace = replace
    initial = getattr(decision_handler, 'initial_event', None)
    saved_initial = initial is not None
    if initial is None:
        initial = {'type': 'confirm', 'confirm_id': confirm_id, 'tool': tool,
                   'params': deepcopy(params), 'message': message, **metadata}
        # Shared audit metadata also builds replacement gates; deadlines belong only to this gate.
        deadline = guard_deadline
        if outer_deadline is not None:
            deadline = GuardDeadline(outer_deadline, asyncio.get_running_loop().time)
        if deadline is not None:
            initial['expires_at_ms'] = deadline.wall_ms()
    if strict and not saved_initial:
        persist(initial)
    # A published gate must already accept decisions, but never before its audit exists.
    host.on_confirm(session, response)

    def detach():
        if response in session.confirm_handlers:
            session.confirm_handlers.remove(response)

    async def wait():
        nonlocal guard_expired
        try:
            if not strict:
                await publish(initial)
            ready = getattr(decision_handler, 'gate_ready', None)
            if ready is not None:
                ready.set()
            while not decision.done():
                reason = (layout_approval.invalid_reason() if layout_approval is not None else None) or invalidation()
                if reason:
                    guard_expired = reason == 'timeout'
                    decision.set_result({'approved': False, 'reason': 'session_ended' if guard_expired else reason})
                    break
                await asyncio.wait((decision,), timeout=.1)
            result = decision.result()
            if layout_approval is not None and result['approved']:
                # A decision receipt is not evidence of admission or a committed layout.
                layout_approval.publish_result = publish_resolution
            elif strict and audited_resolution is not None:
                await publish(audited_resolution, saved=True)
            else:
                await publish_resolution(result, timed_out=guard_expired)
            return result
        except asyncio.CancelledError:
            if outer_deadline is None and not resolution_saved:
                await publish_resolution({'approved': False, 'reason': 'stopped'})
            raise
        finally:
            detach()

    if outer_deadline is not None:
        # The retry worker already owns this lifetime. Only its timer may turn cancellation into timeout.
        timer = asyncio.timeout_at(outer_deadline)
        try:
            try:
                async with timer:
                    if strict:
                        await publish(initial, saved=True)
                    return await wait()
            finally:
                detach()
        except (TimeoutError, asyncio.CancelledError) as exc:
            if not resolution_saved:
                timed_out = isinstance(exc, TimeoutError) and timer.expired() and not invalidation()
                await publish_resolution({'approved': False, 'reason': 'stopped'}, timed_out=timed_out)
            raise

    if strict:
        try:
            await publish(initial, saved=True)
        except BaseException:
            detach()
            raise
    waiter = _api()._track_lifetime_task(asyncio.create_task(wait()))
    duration = 0 if state and paid else timeout
    if duration is None:
        return await waiter
    try:
        completed, _ = await asyncio.wait((waiter,), timeout=max(0, duration))
    except asyncio.CancelledError:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        raise
    if completed:
        return waiter.result()
    if layout_approval is not None:
        operation = _LAYOUT_ACTION_NAMES.get(tool, '排版')
        error = agent_error(409, 'LAYOUT_CONFIRM_WINDOW_ELAPSED',
                            '排版确认未在同步窗口内收到答复，本轮结束后这次确认就会作废。',
                            '不要请用户批准旧确认；如仍需要排版，请等用户回复后基于最新画布重新发起。',
                            retryable=False, details={'confirm_id': confirm_id, 'operation': operation})

        def expired_layout_fact():
            if (not decision.done() and layout_approval.reason is None and origin.valid()
                    and session._current_turn_id == layout_approval.origin.turn
                    and session._layout_response_epoch == layout_approval.epoch):
                return f'确认 {confirm_id}：{operation}，未执行。'

        response.expired_layout_fact = expired_layout_fact
        if state and not state.pending.done():
            state.pending.set_exception(error)
            return await waiter
        raise error

    pending = {'approved': False, 'reason': 'pending', 'code': 'CONFIRM_PENDING',
               'status': 'awaiting_confirmation', 'confirm_id': confirm_id}
    if state:
        if not state.pending.done():
            state.pending.set_result(pending)
        return await waiter
    return pending
