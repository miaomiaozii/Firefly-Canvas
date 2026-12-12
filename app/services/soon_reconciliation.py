"""Read-only Soon billing reconciliation. Timestamps and client prefixes never prove ownership."""
import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import logging
import os
import re
import time

from app.services import generation, soon_native_recovery as native
from app.services.agent_ops_async import run_blocking_to_completion

logger = logging.getLogger(__name__)
WINDOW = 6 * 3600
INTERVAL = 300
MAX_BACKOFF = 1800
ROUND_SECONDS = 120
PAGE_SIZE = 20
PAGE_BUDGET = 20
TASK_BUDGET = 40
TASK_PATTERN = re.compile(r'[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,255}')
RECOVERABLE = {'failed', 'timeout', 'partial_failed'}


def _usage_time(value):
    try:
        stamp = float(value)
        return stamp / 1000 if stamp > 1e11 else stamp
    except (ValueError, TypeError):
        try:
            return datetime.fromisoformat(str(value)).timestamp()
        except (ValueError, OverflowError, OSError):
            return 0


def _aliases(item):
    if not isinstance(item, dict):
        return set()
    return {v for k in ('client_task_id', 'upstream_task_id', 'task_id')
            if isinstance(v := item.get(k), str) and v}


@dataclass(frozen=True)
class Owner:
    project: str
    task: str
    history: str
    index: str
    provider: str
    poll_id: str
    slot: dict


@dataclass
class ScanPosition:
    page: int = 1
    offset: int = 0
    retry_at: float = 0
    backoff: int = 0


def _accounts(app):
    accounts = {}
    for provider in app.load_api_providers():
        if not provider.get('enabled', True) or not native.is_soon_native_endpoint(provider.get('base_url')):
            continue
        if not app.provider_env_key_value(provider['id']):
            continue
        auth = native.query_headers(app.api_headers(provider=provider)).get('Authorization')
        if auth:
            accounts.setdefault(auth, {})[provider['id']] = provider
    return accounts


def _published_billing_ids(row):
    keys = set(row.get('reconciled_task_ids') or [])
    for output in row.get('outputs') or []:
        keys.update(_aliases(output))
    if row.get('outputs') and row.get('upstream_task_id') and not row.get('image_poll'):
        keys.add(row['upstream_task_id'])
    return keys


def _pending_billing_ids(task):
    receipt = task.get('provider_task')
    if not isinstance(receipt, dict) or receipt.get('kind') != 'image-poll-v1':
        return set()
    return {key for slot in receipt.get('slots', {}).values() for key in _aliases(slot)}


def _local_ledger(store):
    owners, known, tray = {}, set(), []
    for project in store.list_projects():
        pid = project['id']
        try:
            pending, history = store.image_reconciliation_snapshot(pid)
        except Exception as exc:
            logger.warning('Soon ledger unavailable for %s (%s)', pid, type(exc).__name__)
            continue
        busy = {task.get('taskId') for task in pending}
        for task in pending:
            known.update(_pending_billing_ids(task))
        for record in history:
            task = record.get('task_id')
            known.update(_published_billing_ids(record))
            if record.get('reconciliation_tray'):
                outputs = [{k: item[k] for k in ('output_id', 'asset_id') if k in item}
                           for item in record.get('outputs') or []
                           if item.get('output_id') in record['reconciliation_tray']]
                if outputs:
                    tray.append(dict(project_id=pid, task_id=task, history_id=record['id'], outputs=outputs))
            receipt = record.get('image_poll') or {}
            if receipt.get('kind') != 'image-poll-v1' or not receipt.get('history_id'):
                continue
            provider = record['actual_provider_id']
            for index, slot in receipt.get('slots', {}).items():
                if not isinstance(slot, dict):
                    continue
                if (not task or task in busy or record.get('status') not in RECOVERABLE
                        or slot.get('settled') or slot.get('failure') or slot.get('download_pending')):
                    known.update(_aliases(slot))
                    continue
                # A terminal failure can have a new row ID while private ACKs retain the original poll ID.
                owner = Owner(pid, task, record['id'], index, provider, receipt['history_id'], slot)
                for key in _aliases(slot):
                    if key in owners:
                        known.update(_aliases(owners[key].slot) | _aliases(slot))
                    owners[key] = owner
    return owners, known, tray


class SoonReconciler:
    def __init__(self, app):
        self.app = app
        self.worker = None
        self.scanning = False
        self.store = None
        self.positions = {}
        self.account_start = 0
        self.unmatched = {}

    async def start(self):
        if self.worker or os.getenv('FIREFLY_QUALITY_GATE') or os.getenv('PYTEST_CURRENT_TEST'):
            return
        try:
            if await asyncio.to_thread(_accounts, self.app):
                self.worker = asyncio.create_task(self._run(), name='soon-reconciliation')
        except Exception as exc:
            logger.warning('Soon reconciliation not started (%s)', type(exc).__name__)
        return self.worker

    async def stop(self):
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except asyncio.CancelledError:
                pass
            self.worker = None

    async def _run(self):
        while True:
            started = time.monotonic()
            try:
                await self.scan_once()
            except Exception as exc:
                logger.warning('Soon reconciliation deferred (%s)', type(exc).__name__)
            await asyncio.sleep(max(1, INTERVAL - (time.monotonic() - started)))

    async def inbox(self):
        store = self.app.FIREFLY_PROJECT_STORE
        owners, known, tray = await asyncio.to_thread(_local_ledger, store)
        if store is not self.app.FIREFLY_PROJECT_STORE:
            return {'unmatched': [], 'tray': []}
        cutoff = time.time() - WINDOW
        unmatched = [item for item in self.unmatched.values() if item['created_at'] >= cutoff
                     and item['task_id'] not in owners and item['task_id'] not in known] if store is self.store else []
        return {'unmatched': unmatched, 'tray': tray}

    async def scan_once(self):
        if self.scanning:
            return
        self.scanning = True
        try:
            async with asyncio.timeout(ROUND_SECONDS):
                await self._scan()
        except TimeoutError:
            logger.info('Soon scan budget exhausted; continuing next round')
        finally:
            self.scanning = False

    async def _scan(self):
        store = self.app.FIREFLY_PROJECT_STORE
        if store is not self.store:
            self.store = store
            self.positions.clear()
            self.unmatched.clear()
        accounts = await asyncio.to_thread(_accounts, self.app)
        active = {hashlib.sha256(auth.encode()).digest(): auth for auth in accounts}
        self.positions = {k: self.positions.get(k, ScanPosition()) for k in active}
        cutoff = time.time() - WINDOW
        self.unmatched = {k: v for k, v in self.unmatched.items() if k[0] in active and v['created_at'] >= cutoff}
        if not active:
            return
        owners, known, _ = await asyncio.to_thread(_local_ledger, store)
        pages, tasks = PAGE_BUDGET, TASK_BUDGET
        # A large shared account must not spend every round's budget before the next account.
        keys = list(active)
        start = self.account_start % len(keys)
        self.account_start = start + 1
        for key in keys[start:] + keys[:start]:
            auth = active[key]
            position = self.positions[key]
            if position.retry_at > time.monotonic():
                continue
            providers = accounts[auth]
            try:
                async with native.query_client(next(iter(providers.values()))) as client:
                    while pages and tasks:
                        pages -= 1
                        rows, last = await self._page(client, auth, position.page)
                        position.backoff = 0
                        for row in rows[position.offset:]:
                            if self.app.FIREFLY_PROJECT_STORE is not store:
                                return
                            if not tasks:
                                return
                            position.offset += 1
                            match = self._match(key, providers, row, cutoff, owners, known)
                            if match is None:
                                continue
                            owner, task_id, ids, billing = match
                            tasks -= 1
                            try:
                                if await self._resolve(store, owner, task_id, ids, client, auth, billing):
                                    known.update(ids | _aliases(owner.slot))
                            except Exception as exc:
                                # Transport errors can contain signed URLs.
                                logger.warning('Soon task %s deferred (%s)', owner.task, type(exc).__name__)
                        position.offset = 0
                        position.page = 1 if last else position.page + 1
                        if last:
                            break
            except Exception as exc:
                position.backoff = min(MAX_BACKOFF, position.backoff * 2 or INTERVAL)
                position.retry_at = time.monotonic() + position.backoff
                logger.warning('Soon usage deferred %ds (%s)', position.backoff, type(exc).__name__)

    def _match(self, key, providers, row, cutoff, owners, known):
        if not isinstance(row, dict):
            return None
        created = _usage_time(row.get('created_at'))
        if not cutoff <= created <= time.time() + 60:
            return None
        task_id = row.get('task_id') or row.get('id')
        if not isinstance(task_id, str) or not TASK_PATTERN.fullmatch(task_id):
            return None
        ids = {v for v in (task_id, row.get('id')) if isinstance(v, str) and TASK_PATTERN.fullmatch(v)}
        billing = str(row.get('billing_state')).strip().lower()
        if billing not in {'settled', 'refunded'}:
            return None
        self.unmatched.pop((key, task_id), None)
        if ids & known:
            return None
        matches = [owners[i] for i in ids if i in owners]
        if not matches:
            if billing == 'settled':
                self.unmatched[key, task_id] = dict(task_id=task_id, created_at=created,
                    billing_state=billing, provider_id=next(iter(providers)))
            return None
        owner = matches[0]
        if (owner.provider not in providers or any(other != owner for other in matches)
                or known & _aliases(owner.slot)):
            return None
        # The billing row may list both client and upstream numbers. Query only a local receipt.
        bound = task_id if task_id in _aliases(owner.slot) else row['id']
        return owner, bound, ids, billing

    async def _page(self, client, auth, page):
        response = await client.get(native.ORIGIN + '/v1/api-key/usage',
            params={'page': page, 'limit': PAGE_SIZE, 'days': 1},
            headers={'Authorization': auth}, follow_redirects=False, timeout=native.QUERY_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        rows = payload['data']
        if not isinstance(rows, list):
            raise ValueError('Invalid usage rows')
        return rows, len(rows) < PAGE_SIZE or page * PAGE_SIZE >= int(payload.get('total') or 10**9)

    async def _resolve(self, store, owner, task_id, ids, client, auth, billing):
        from app.routers import api_project_library as apl
        key = (owner.project, owner.task)
        with apl.CANVAS_TASK_LOCK:
            current = apl.CANVAS_TASKS.get(owner.task) or {}
            future = apl.PROJECT_IMAGE_GENERATION_FUTURES.get(owner.task)
            if (key in apl._MANUAL_IMAGE_POLLS or key in apl._LEGACY_IMAGE_POLLS
                    or future is not None and not future.done()
                    or current and (current.get('status') not in RECOVERABLE or current.get('agent_settled') is False)):
                return False
            apl._MANUAL_IMAGE_POLLS.add(key)
        try:
            slot = owner.slot
            if slot.get('dispatching') and slot.get('client_task_id') == task_id and not slot.get('task_id'):
                # A pre-ACK client number works only with the billing GET, never as a fal request_id.
                slot = {**slot, 'task_id': task_id}
            _, headers, _ = await apl._bound_image_poll_profile(
                owner.project, owner.provider, owner.poll_id, owner.index, slot)
            if native.query_headers(headers)['Authorization'] != auth:
                return False
            media = []
            if billing == 'settled':
                outcome, raw = await native.query(client, task_id, headers)
                if outcome != 'completed':
                    return False
                for ordinal, candidate in enumerate(apl.extract_images(raw)):
                    if not str(candidate.get('value') or '').startswith('https://'):
                        return False
                    item = await generation.archive_project_generated_image(
                        owner.project, {**candidate, 'type': 'url', 'https_only': True}, ordinal, bound_store=store)
                    identity = apl._image_slot_output_key(owner.task, owner.index, ordinal)
                    media.append({**item, **native.output_task_ids(owner.slot, raw), 'output_id': f'output-{identity}',
                                  'candidate_index': int(owner.index), 'output_order': ordinal,
                                  'recovered_via': native.RECOVERED_VIA})
                if not media:
                    return False
            canvas = await run_blocking_to_completion(self._commit, store, owner, ids, media)
            if not canvas:
                return False
            durable = apl.durable_project_image_task(canvas, owner.task)
            result = apl.durable_project_image_result(owner.project, canvas, durable)
            with apl.CANVAS_TASK_LOCK:
                live = apl.CANVAS_TASKS.get(owner.task)
                if live and live.get('project_id') == owner.project and live.get('status') in RECOVERABLE:
                    live.pop('image_poll', None)
                    live.update(durable, result=result, project_id=owner.project, updated_at=time.time())
            await self.app.manager.broadcast_canvas_updated(owner.project, canvas['updated_at'])
            return True
        finally:
            with apl.CANVAS_TASK_LOCK:
                apl._MANUAL_IMAGE_POLLS.discard(key)

    def _commit(self, store, owner, ids, media):
        from app.routers import api_project_library as apl
        with self.app.PROJECT_LIBRARY_SWITCH_LOCK, store._lock:
            if self.app.FIREFLY_PROJECT_STORE is not store:
                return None
            canvas = store.canvas(owner.project)
            durable = apl.durable_project_image_task(canvas, owner.task)
            prior = (durable or {}).get('history_record') or {}
            receipt = prior.get('image_poll') or {}
            slots = dict(receipt.get('slots') or {})
            keys = ids | _aliases(owner.slot)
            for item in media:
                keys.update(_aliases(item))
            if (prior.get('id') != owner.history or prior.get('status') not in RECOVERABLE
                    or slots.get(owner.index) != owner.slot or receipt.get('history_id') != owner.poll_id
                    or any(t.get('taskId') == owner.task or keys & _pending_billing_ids(t)
                           for n in canvas['nodes'] for t in n.get('pendingTasks') or [])
                    or any(keys & _published_billing_ids(row) for row in canvas['history'])):
                return None
            node_id = durable['result_node_id']
            detached = (not any(n.get('id') == node_id for n in canvas['nodes'])
                        or store._image_result_detachment(owner.project, node_id, owner.task, prior))
            outputs = apl._history_output_entries(media, 'image')
            record = _resolution(prior, owner, slots, keys, outputs)
            if detached and outputs:
                record['reconciliation_tray'] = [*prior.get('reconciliation_tray', []),
                                                  *(o['output_id'] for o in outputs)]
            if owner.task.startswith('agent_img_'):
                from app.routers.api_agent_tools import recovered_generation_writer
                write = recovered_generation_writer(owner.project, durable)
                if write is None:
                    return None
            else:
                def write(method, *args, **kwargs):
                    return getattr(store, method)(*args, **kwargs)
            if detached or not media:
                result = write('_commit_history_only_result_download', owner.project, canvas, prior, outputs, record)
            else:
                result = write('complete_image_generation', owner.project, node_id, media, record,
                               task_id=owner.task, append_recovered=True)
            store.flush(owner.project)
            return result


def _resolution(prior, owner, slots, keys, outputs):
    from app.routers import api_project_library as apl
    refund = '未扣费，服务商已退款，可以重试。'
    slots[owner.index] = {'settled': True} if outputs else {'failure': refund}
    unknown = any(apl._image_slot_unresolved(slot) for slot in slots.values())
    total = int((prior.get('request_payload') or {}).get('n') or 1)
    success = len(slots) == total and all(slot.get('settled') for slot in slots.values())
    partial = bool(prior.get('outputs') or outputs) and not success
    refunded = not unknown and not partial and not outputs and len(slots) == total and all(
        slot.get('failure') == refund for slot in slots.values())
    record = {**prior, 'reconciled_task_ids': sorted(keys | set(prior.get('reconciled_task_ids') or [])),
              'image_poll': {**prior['image_poll'], 'slots': slots} if unknown else None,
              'outputs': [*(prior.get('outputs') or []), *outputs], 'recovered': bool(outputs or prior.get('recovered')),
              'status': 'succeeded' if success else 'partial_failed' if partial else 'failed',
              'submission_unknown': unknown, 'bound_image_poll': unknown,
              'error': '' if success else refund if refunded else prior.get('error', ''),
              'retry_eligible': refunded, 'automatic_retry': False}
    if outputs:
        record.update(recovered_via=native.RECOVERED_VIA)
    if success or refunded:
        record.update(failure=None if success else dict(code='IMAGE_REFUNDED', message=refund),
                      partial_generation=False, upstream_task_id='' if refunded else prior.get('upstream_task_id', ''))
    if prior.get('candidate_outcomes'):
        record['candidate_outcomes'] = [
            {**row, 'status': 'succeeded' if outputs else 'failed', 'reason': '' if outputs else refund,
             'possible_charge': bool(outputs), 'retry_eligible': not outputs,
             'output_ids': [o['output_id'] for o in outputs]}
            if row.get('candidate_index') == int(owner.index) else row for row in prior['candidate_outcomes']]
        record['retry_missing_count'] = len(apl._browser_partial_retry_slots(record))
    return record
