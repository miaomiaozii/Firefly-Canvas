"""Bounded authority for attachments actually written to a live Agent host (#562)."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import logging
import os
import re
from stat import S_ISDIR, S_ISREG
from tempfile import NamedTemporaryFile

from app.constants import NODE_TYPE_AGENT
from app.services.agent_attachments import AGENT_ATTACHMENT_MAX_BYTES
from app.services.agent_node_host_settings import read_host_fields
from firefly_projects import ProjectStoreError

RECEIPT_FILE = 'input-receipts.v1.json'
MAX_GRANTS = 1024
MAX_TOMBSTONES = 2048
MAX_BYTES = 2 * 1024 * 1024
_MAX_LEGACY_BYTES = 16 * 1024 * 1024
_MAX_REJECTED_THREADS = 32
_ID = re.compile(r'[0-9a-f]{32}')
_BRANCH_KEY = re.compile(r'(?:b[0-9a-f]{64}|g[0-9]{1,18})')
_HOSTS = ('pi', 'codex')
_METADATA = ('id', 'name', 'size', 'type')
_ERRORS = (OSError, ProjectStoreError, ValueError, TypeError, KeyError, RecursionError)
logger = logging.getLogger(__name__)


def _store():
    from .agent_host import _app_main
    return getattr(_app_main, 'FIREFLY_PROJECT_STORE', None)


def _safe_receipt_project_path(store, project, node, *parts):
    from .agent_host import _validate_workspace_component
    _validate_workspace_component('project_id', project)
    _validate_workspace_component('node_id', node)
    root = store._project_directory(project)
    return store._safe_project_path(root, '/'.join(parts))


def _receipt_path(store, project, node):
    return _safe_receipt_project_path(store, project, node, 'agent_nodes', node, RECEIPT_FILE)


def _receipt_directory_identity(path):
    identities = []
    for directory in (path.parents[2], path.parent):
        info = directory.stat()
        if not S_ISDIR(info.st_mode):
            raise ValueError('Not a receipt directory')
        identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


def _current(store, manager, session):
    return (store is _store() and not session._stopping
            and manager.conversation_session(session.project_id, session.node_id) is session)


def _branch_key(store, session, canvas=None):
    if canvas is None:
        canvas, _ = store.agent_inverse_snapshot(session.project_id)
    if canvas.get('project_id') != session.project_id:
        raise ValueError('Receipt canvas owner mismatch')
    node, = [n for n in canvas['nodes'] if n.get('id') == session.node_id
             and n.get('type') in (NODE_TYPE_AGENT, 'agent')]
    fields = read_host_fields(node)
    host, native_branch = session.agent_cli, session.input_branch
    if host != fields['agentCli']:
        raise ValueError('Receipt host not selected')
    binding = fields['agentHostSessions'][host]
    native_id = native_branch if host == 'codex' else (session.session_id or '')
    if binding['extSessionId'] != native_id or bool(native_branch) != bool(native_id):
        raise ValueError('Receipt branch not verified')
    if host == 'pi' and (binding['branches'] or binding['current_branch']):
        branch, = [b for b in binding['branches'] if isinstance(b, dict)
                   and b.get('id') == binding['current_branch'] and binding['current_branch']]
        if not native_branch or (branch.get('session_file'), branch.get('session_id')) != (native_branch, native_id):
            raise ValueError('Receipt branch not selected')
    if native_branch:
        # Include the Pi native ID, but not an alias like branch-original added on first fork.
        return 'b' + sha256(json.dumps((native_branch, native_id)).encode('ascii')).hexdigest()
    return f'g{session.generation}'


@dataclass(frozen=True)
class RecoveryFence:
    epoch: str
    rejected: frozenset[str]
    resolved: bool = False

    def allows(self, thread):
        return bool(thread) and len(self.rejected) < _MAX_REJECTED_THREADS and thread not in self.rejected


def _recovery_fence(session):
    fence = getattr(session, '_attachment_receipts_recovery', None)
    return fence if fence and session.agent_cli == 'codex' and fence.epoch == session.input_epoch else None


def _recovery_pending(session):
    fence = _recovery_fence(session)
    # A later native switch back must not reopen a known rejected rollout.
    return fence if fence and (not fence.resolved or session.input_branch in fence.rejected) else None


def receipt_conversation(store, manager, session, canvas=None):
    with store._lock:
        if not session or not _current(store, manager, session) or _recovery_pending(session):
            return None
        try:
            return session.input_epoch, session.agent_cli, _branch_key(store, session, canvas)
        except _ERRORS:
            return None


def _metadata(item):
    if not isinstance(item, dict):
        raise ValueError('Invalid receipt attachment')
    identifier, name, size, mime = (item[key] for key in _METADATA)
    if (not isinstance(identifier, str) or not _ID.fullmatch(identifier)
            or not isinstance(name, str) or not 1 <= len(name) <= 255
            or any(ord(c) < 32 or c in '/\\' for c in name)
            or type(size) is not int or not 0 <= size <= AGENT_ATTACHMENT_MAX_BYTES
            or not isinstance(mime, str) or len(mime) > 256 or any(ord(c) < 32 for c in mime)):
        raise ValueError('Invalid receipt metadata')
    return dict(zip(_METADATA, (identifier, name, size, mime)))


def _receipt_entry_key(row):
    host, branch, identifier = row
    if (host not in _HOSTS or not isinstance(branch, str) or not _BRANCH_KEY.fullmatch(branch)
            or not isinstance(identifier, str) or not _ID.fullmatch(identifier)):
        raise ValueError('Invalid receipt key')
    return host, branch, identifier


def _read_receipt_document(path, project, node, epoch):
    try:
        if not S_ISREG(path.stat().st_mode):
            raise ValueError('Not a receipt file')
        with path.open('rb') as file:
            raw = file.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(raw) > MAX_BYTES:
        raise ValueError('Receipt file exceeds byte limit')
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.keys() != {'version', 'project', 'node', 'epoch', 'grants', 'cleaned'}
            or type(data['version']) is not int or data['version'] != 1
            or (data['project'], data['node']) != (project, node)
            or not isinstance(data['epoch'], str) or not _ID.fullmatch(data['epoch'])
            or not isinstance(data['grants'], list) or len(data['grants']) > MAX_GRANTS
            or not isinstance(data['cleaned'], list) or len(data['cleaned']) > MAX_TOMBSTONES):
        raise ValueError('Invalid receipt document')
    grants = {}
    cleaned = {}
    for host, key, item in data['grants']:
        info = _metadata(item)
        entry = _receipt_entry_key((host, key, info['id']))
        if item.keys() != info.keys() or entry in grants:
            raise ValueError('Invalid live receipt')
        grants[entry] = info
    for row in data['cleaned']:
        entry = _receipt_entry_key(row)
        if entry in grants or entry in cleaned:
            raise ValueError('Duplicate receipt')
        cleaned[entry] = None
    return (grants, cleaned) if data['epoch'] == epoch else ({}, {})


def _encode_receipt_document(project, node, epoch, grants, cleaned):
    while True:
        raw = json.dumps({'version': 1, 'project': project, 'node': node, 'epoch': epoch,
                          'grants': [[host, key, item] for (host, key, _), item in grants.items()],
                          'cleaned': list(cleaned)}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(raw) <= MAX_BYTES:
            return raw
        if not cleaned:
            raise ValueError('Receipt batch exceeds the byte limit')
        del cleaned[next(iter(cleaned))]


def _receipt_fingerprint(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _sync_parent(path):
    if os.name == 'posix':
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _replace(admission, path, raw, still_current):
    before = _receipt_fingerprint(path)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f'.{RECEIPT_FILE}.', suffix='.tmp', delete=False) as file:
            temporary = file.name
            if file.write(raw) != len(raw):
                raise OSError('Short attachment receipt write')
            file.flush()
            os.fsync(file.fileno())
        if not still_current():
            return False
        try:
            os.replace(temporary, path)
            _sync_parent(path)
        except OSError:
            # A failure after replacement must not make its unverified bytes authoritative.
            try:
                unchanged = _receipt_fingerprint(path) == before
            except OSError:
                unchanged = False
            if not unchanged:
                admission.session._attachment_receipts_uncertain = admission.epoch
            raise
        return True
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning('Failed to remove attachment receipt staging file', exc_info=True)


@dataclass(frozen=True)
class Admission:
    store: object
    manager: object
    session: object
    path: object
    directories: tuple
    epoch: str
    host: str
    branch: str
    generation: int
    turn: str | None
    request: str | None
    process: object
    attachments: tuple
    native_thread: str
    fence: RecoveryFence | None

    def publish(self, *, generation, process):
        if self.host == 'codex':
            if process is None or generation != self.generation + 1:
                return None
            fence = _recovery_pending(self.session)
            if fence is not None or self.fence is not None:
                # A later explicit turn can earn its own in-memory witness, but
                # cannot publish a named grant into an unresolved conversation.
                try:
                    with self.store._lock:
                        if (fence is not None and fence is self.fence
                                and self._scope_current(generation, process)
                                and self.branch == _branch_key(self.store, self.session)):
                            return replace(self, process=process)
                except _ERRORS:
                    pass
                return None
        elif generation != self.generation or process is not self.process:
            return None
        provisional = self.host == 'codex' and self.branch.startswith('g')
        key = f'g{generation}' if provisional else self.branch
        if self._update(generation, process, key) and self.host == 'codex':
            return replace(self, process=process)
        return None

    def bind(self, *, generation, process, thread):
        if (self.host != 'codex' or self.turn is None or generation != self.generation + 1
                or process is not self.process or not thread):
            return
        if self.fence is not None:
            try:
                with self.store._lock:
                    if (needs_codex_binding_refresh(self, thread) and self._scope_current(generation, process)
                            and self._update(generation, process, self.branch)):
                        self.session._attachment_receipts_recovery = replace(self.fence, resolved=True)
            except _ERRORS:
                logger.warning('Could not verify the renewed attachment receipt scope', exc_info=True)
        elif self.branch.startswith('g'):
            self._update(generation, process, None, thread=thread)

    def _scope_current(self, generation, process):
        session = self.session
        return (_current(self.store, self.manager, session)
                and (session.input_epoch, session.agent_cli, session.generation,
                     session._current_turn_id, session._current_request_id)
                == (self.epoch, self.host, generation, self.turn, self.request)
                and session.process is process
                and _receipt_path(self.store, session.project_id, session.node_id) == self.path
                and _receipt_directory_identity(self.path) == self.directories)

    def _update(self, generation, process, key, *, thread=None):
        session = self.session
        project, node = session.project_id, session.node_id
        try:
            with self.store._lock:
                if not self._scope_current(generation, process):
                    return False
                branch = _branch_key(self.store, session)
                if (thread is None and key != branch) or (thread is not None and session.input_branch != thread):
                    return False
                uncertain = getattr(session, '_attachment_receipts_uncertain', None) == self.epoch
                if uncertain and thread is not None:
                    return False
                grants, cleaned = (None if uncertain else _read_receipt_document(self.path, project, node, self.epoch)) or ({}, {})
                for item in self.attachments:
                    entry = (self.host, branch, item['id'])
                    if thread is not None:
                        provisional = grants.pop((self.host, f'g{generation}', item['id']), None)
                        if provisional != item:
                            return False
                    grants.pop(entry, None)
                    grants[entry] = item
                    cleaned.pop(entry, None)
                # Keep a delivered batch intact and count only proven evictions as cleaned.
                if len({item['id'] for item in self.attachments}) > MAX_GRANTS:
                    return False
                while len(grants) > MAX_GRANTS:
                    oldest = next(iter(grants))
                    del grants[oldest]
                    cleaned[oldest] = None
                while len(cleaned) > MAX_TOMBSTONES:
                    del cleaned[next(iter(cleaned))]
                raw = _encode_receipt_document(project, node, self.epoch, grants, cleaned)
                if not _replace(self, self.path, raw, lambda: self._scope_current(generation, process)
                                and _branch_key(self.store, session) == branch):
                    return False
                session._attachment_receipts_uncertain = None
                return True
        except _ERRORS:
            logger.warning('Could not commit delivered attachment receipts for %s/%s', project, node, exc_info=True)
            return False


def needs_codex_binding_refresh(attempt, thread):
    # A failed flush may leave the replacement ID in memory. Only a subsequent
    # explicit send and the same native ID can reverify it, not an unexpected ID.
    return (isinstance(attempt, Admission) and attempt.fence is not None
            and attempt.fence is _recovery_pending(attempt.session) and attempt.fence.allows(thread)
            and thread == attempt.native_thread == attempt.session.input_branch)


@dataclass(frozen=True)
class CodexRecovery:
    store: object
    manager: object
    session: object
    fence: RecoveryFence
    rejected_thread: str
    generation: int
    turn: str | None
    request: str | None
    admission: Admission | None
    process: object = None

    def _current_attempt(self, generation, process):
        session = self.session
        return (_current(self.store, self.manager, session)
                and _recovery_pending(session) is self.fence
                and generation == self.generation + 1 == session.generation
                and (session._current_turn_id, session._current_request_id) == (self.turn, self.request)
                and process is not None and session.process is process)

    def publish(self, *, generation, process):
        # The rejected thread is still projected in the canvas. Keep the new
        # attempt provisional in memory until its own native binding is durable.
        if (self.process is None and self._current_attempt(generation, process)
                and self.session.input_branch == self.rejected_thread):
            return replace(self, process=process)
        return None

    def bind(self, *, generation, process, thread):
        session = self.session
        if process is not self.process or not self.fence.allows(thread) or session.input_branch != thread:
            return
        try:
            with self.store._lock:
                if not self._current_attempt(generation, process):
                    return
                branch = _branch_key(self.store, session)
                if self.admission is not None:
                    if (self.admission.fence is None
                            and getattr(session, '_attachment_receipts_uncertain', None) == self.fence.epoch):
                        return
                    if not self.admission._update(generation, process, branch):
                        return
                session._attachment_receipts_recovery = replace(self.fence, resolved=True)
        except _ERRORS:
            logger.warning('Could not verify replacement attachment receipt scope', exc_info=True)


def begin_codex_recovery(manager, session, *, generation, process, thread, delivered):
    store = _store()
    if store is None:
        return None
    with store._lock:
        if (not _current(store, manager, session) or session.agent_cli != 'codex'
                or session.generation != generation or session.input_branch != thread or not thread):
            return None
        epoch, turn, request = session.input_epoch, session._current_turn_id, session._current_request_id
        previous = _recovery_pending(session)
        existing = _recovery_fence(session)
        rejected = existing.rejected if existing else frozenset()
        # At capacity fail closed until the epoch changes rather than forgetting a rejection.
        fence = RecoveryFence(epoch, rejected | {thread} if len(rejected) < _MAX_REJECTED_THREADS else rejected)
        session._attachment_receipts_recovery = fence
        admission = None
        if (isinstance(delivered, Admission) and delivered.store is store and delivered.manager is manager
                and delivered.session is session and delivered.process is process
                and (delivered.epoch, delivered.host, delivered.generation + 1, delivered.turn, delivered.request)
                == (epoch, 'codex', generation, turn, request) and turn is not None
                and (delivered.fence is previous if previous is not None else
                     getattr(session, '_attachment_receipts_uncertain', None) != epoch)):
            # Neither replay rows nor any other attachment in the previous scope
            # are candidates. This witness came from the completed stdin write.
            try:
                if delivered.branch == _branch_key(store, session):
                    admission = delivered
            except _ERRORS:
                pass
        return CodexRecovery(store, manager, session, fence, thread, generation, turn, request, admission)


def capture(manager, session, items):
    if not items:
        return None
    # Once cut over, a failed/absent index must not resurrect authorization from replay.
    session._attachment_receipts_managed = True
    store = _store()
    if store is None:
        return None
    project, node = session.project_id, session.node_id
    try:
        with store._lock:
            if not _current(store, manager, session):
                return None
            path = _receipt_path(store, project, node)
            return Admission(store, manager, session, path, _receipt_directory_identity(path), session.input_epoch,
                             session.agent_cli, _branch_key(store, session), session.generation,
                             session._current_turn_id, session._current_request_id, session.process,
                             tuple(map(_metadata, items)), session.input_branch, _recovery_pending(session))
    except _ERRORS:
        logger.warning('Could not scope attachment receipts for %s/%s', project, node, exc_info=True)
        return None


def legacy_evidence(store, session, host, branch):
    """Read explicit, pre-cutover server evidence; normalized display rows are not receipts."""
    project, node = session.project_id, session.node_id
    path = _safe_receipt_project_path(store, project, node, 'agent-events', f'{node}.jsonl')
    try:
        if not S_ISREG(path.stat().st_mode):
            return {}
        with path.open('rb') as file:
            raw = file.read(_MAX_LEGACY_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(raw) > _MAX_LEGACY_BYTES:
        return {}
    accepted, bindings = [], {}
    for line in raw.split(b'\n'):
        try:
            record = json.loads(line)
        except (UnicodeError, ValueError, RecursionError):
            continue
        if (not isinstance(record, dict) or (record.get('project_id'), record.get('node_id'), record.get('host'),
                                            record.get('input_epoch')) != (project, node, host, session.input_epoch)):
            continue
        seq, generation, native = (record.get(k) for k in ('seq', 'generation', 'input_branch'))
        event = record.get('event')
        if (type(seq) is not int or seq < 1 or type(generation) is not int or generation < 0
                or not isinstance(native, str) or not isinstance(event, dict)):
            continue
        if (host == 'codex' and record.get('input_binding') is True and native
                and event.get('type') == 'input_branch_bound'):
            bindings.setdefault(generation, []).append((seq, native))
        elif record.get('accepted_input') is True and event.get('type') in ('user_prompt', 'queued_input'):
            items = event.get('attachments')
            if isinstance(items, list) and len(items) <= 20:
                accepted.append((seq, generation, native, items))
    found = {}
    for seq, generation, native, items in accepted:
        if not native and branch and host == 'codex':
            bound = bindings.get(generation, [])
            if len(bound) != 1 or bound[0][0] <= seq:
                continue
            native = bound[0][1]
        if native != branch or not native and (host != 'pi' or generation != session.generation):
            continue
        for item in items:
            try:
                info = _metadata(item)
            except _ERRORS:
                continue
            found[info['id']] = info
    return found


def lookup_receipt(store, manager, session, scope, identifier, canvas=None):
    """Return (metadata, exact cleanup evidence) from the selected live scope only."""
    with store._lock:
        try:
            if receipt_conversation(store, manager, session, canvas) != scope:
                return None, False
            epoch, host, branch = scope
            if (host == 'codex' and branch.startswith('g')
                    or getattr(session, '_attachment_receipts_uncertain', None) == epoch):
                return None, False
            project, node = session.project_id, session.node_id
            document = _read_receipt_document(_receipt_path(store, project, node), project, node, epoch)
            if document is not None:
                grants, cleaned = document
                key = (host, branch, identifier)
                return grants.get(key), key in cleaned
            if not getattr(session, '_attachment_receipts_managed', False):
                return legacy_evidence(store, session, host, session.input_branch).get(identifier), False
        except _ERRORS:
            return None, False
    return None, False
