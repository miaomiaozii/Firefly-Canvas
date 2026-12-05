"""#594 B/C: real retrieval receipts, public history API, and cold-start cleanup."""
import asyncio
import builtins
import copy
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

import firefly_projects
from firefly_projects import InvalidMutation, ProjectStore

DAY_MS = 86_400_000
RESULT_URL = 'https://result-594.example.invalid/synthetic.png'
PROVIDER = {'id': 'offline-594', 'base_url': 'https://provider-594.example.invalid/v1', 'protocol': 'openai'}


@pytest.fixture(autouse=True)
def no_network_594(monkeypatch):
    attempts = []

    def deny(*args, **kwargs):
        attempts.append('outbound HTTP or socket')
        pytest.fail('Only in-process ASGI is allowed in #594 tests')

    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', deny)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', deny)
    monkeypatch.setattr(http.client.HTTPConnection, 'connect', deny)
    monkeypatch.setattr(socket, 'getaddrinfo', deny)
    yield
    assert not attempts


class Library:
    def __init__(self, root, monkeypatch):
        from app.routers import api_project_library
        from app.services.result_downloads import ResultDownloads

        self.root = root
        self.now_ms = firefly_projects._now_ms()
        monkeypatch.setattr(firefly_projects, '_now_ms', lambda: self.now_ms)
        self.app = SimpleNamespace(project_store_call=self.call, api_headers=lambda **_: {})
        self.manager = SimpleNamespace(broadcast_canvas_updated=AsyncMock())
        monkeypatch.setattr(api_project_library, '_app_main', self.app)
        monkeypatch.setattr(api_project_library, 'manager', self.manager)
        self.api = FastAPI()
        self.api.include_router(api_project_library.router)
        self.store = self.app.FIREFLY_PROJECT_STORE = ProjectStore(root, snapshot_delay=0)
        self.queue = ResultDownloads(root, self.app)

    def call(self, method, *args, **kwargs):
        return getattr(self.store, method)(*args, **kwargs)

    def reopen(self, root=None):
        self.store.close()
        if root is not None:
            self.root = root
        self.store = self.app.FIREFLY_PROJECT_STORE = ProjectStore(self.root, snapshot_delay=0)
        self.queue = type(self.queue)(self.root, self.app)

    def project(self, name):
        project = self.store.create_project(name)['id']
        self.store.apply_mutations(project, [
            {'op': 'upsert_node', 'node': {'id': 'result', 'type': 'smart-image', 'images': []}},
        ], base_revision=0)
        return project

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.api), base_url='http://asgi.test')

    async def checkpoint(self, project, *, created_at=None, candidate_index=0):
        key = uuid.uuid4().hex
        history = {'id': 'generation-' + key, 'task_id': 'synthetic-' + key, 'result_node_id': 'result',
                   'created_at': self.now_ms if created_at is None else created_at,
                   'actual_provider_id': PROVIDER['id'], 'actual_model': 'fixture-model', 'outputs': []}
        self.store.begin_image_generation(project, 'result', {'taskId': history['task_id'], 'count': 1},
                                          base_revision=self.store.canvas(project)['revision'])
        slots = await self.queue.checkpoint(project, history, [{'type': 'url', 'value': RESULT_URL}],
                                            {'task_id': 'upstream-' + key}, PROVIDER,
                                            candidate_index=candidate_index)
        assert len(slots) == 1
        return history['id']

    def sidecar(self, project, history_id):
        return Path(self.store.image_result_download_queue_path(project, history_id))

    def receipt(self, project, history_id):
        return Path(self.store.image_result_download_retirement_path(project, history_id))

    def history_path(self, project):
        return self.root / project / 'history.json'

    async def delete(self, client, project, history_id, *, route='delete'):
        assert self.sidecar(project, history_id).is_file()
        response = await client.post(f'/api/project-library/{project}/history/{route}', json={
            'history_id': history_id, 'base_revision': self.store.canvas(project)['revision'],
        })
        assert response.status_code == 200, response.text
        deleted = response.json()
        assert deleted['ok'] and all(row['id'] != history_id for row in deleted['canvas']['history'])
        assert not self.sidecar(project, history_id).exists()
        assert re.fullmatch(r'[a-f0-9]{32}', deleted['undo_id'])
        return deleted['undo_id']

    async def restore(self, client, project, undo_id):
        return await client.post(f'/api/project-library/{project}/history/restore', json={
            'undo_id': undo_id, 'base_revision': self.store.canvas(project)['revision'],
        })


@pytest.fixture
def library_594(tmp_path, monkeypatch, no_network_594):
    lib = Library(tmp_path / 'projects', monkeypatch)
    try:
        yield lib
    finally:
        lib.store.close()


def read_json_594(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json_594(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')


def settle_sidecars(lib, project, sidecars):
    # Every startup cleanup sample except the crash-window control must lack a pending owner.
    settled_tasks = set()
    for sidecar in sidecars:
        queue = read_json_594(sidecar)
        settled_tasks.add(queue['task_id'])
        queue['status'] = 'succeeded'
        for item in queue['items']:
            item.update(status='succeeded', error='', output={
                'asset_id': hashlib.sha256(item['id'].encode()).hexdigest(),
                'output_id': item['output_id'], 'output_order': item['index'],
            })
        write_json_594(sidecar, queue)
    canvas_path = lib.history_path(project).with_name('canvas.json')
    canvas = read_json_594(canvas_path)
    assert settled_tasks <= {task['taskId'] for node in canvas['nodes'] for task in node.get('pendingTasks', [])}
    for node in canvas['nodes']:
        pending = [task for task in node.get('pendingTasks', []) if task['taskId'] not in settled_tasks]
        node.update(pendingTasks=pending, pending=len(pending), running=bool(pending))
    write_json_594(canvas_path, canvas)


def assert_expired(response):
    assert response.status_code == 404, response.text
    detail = response.json()['detail']
    assert '撤销' in detail and re.search(r'过期|超期|清理|失效|超过', detail), detail


def assert_restored(lib, response, project, history_id):
    assert response.status_code == 200, response.text
    row, = [r for r in response.json()['canvas']['history'] if r['id'] == history_id]
    assert row['download_generation'] == lib.queue.load(history_id, project)['generation']
    assert not lib.receipt(project, history_id).exists()
    assert RESULT_URL not in response.text


def test_count_keeps_latest_64_deletions_per_project(library_594):
    lib = library_594
    hot, quiet = (lib.project(name) for name in ('seventy deletes', 'one delete'))
    start = lib.now_ms

    async def run():
        async with lib.client() as client:
            quiet_history = await lib.checkpoint(quiet)
            quiet_token = await lib.delete(client, quiet, quiet_history)
            hot_receipts = []
            for index in range(70):
                lib.now_ms += 1_000
                history_id = await lib.checkpoint(hot, created_at=start - index * DAY_MS)
                if index == 0:
                    stale_queue = lib.queue.load(history_id, hot)
                token = await lib.delete(client, hot, history_id)
                hot_receipts.append((history_id, token))

            quiet_receipt = lib.receipt(quiet, quiet_history)
            retained = {p.name for p in quiet_receipt.parent.glob('.deleted-generation-*.json')}
            assert retained == {quiet_receipt.name}, 'The 64-receipt quota must not cross project boundaries'
            oldest, newest = hot_receipts[0], hot_receipts[-1]
            hot_dir = lib.receipt(hot, newest[0]).parent
            retained = {p.name for p in hot_dir.glob('.deleted-generation-*.json')}
            expired = await lib.restore(client, hot, oldest[1])
            assert_restored(lib, await lib.restore(client, hot, newest[1]), hot, newest[0])
            assert_restored(lib, await lib.restore(client, quiet, quiet_token), quiet, quiet_history)
            assert (len(retained), expired.status_code) == (64, 404), '70 deletes: receipt count and oldest-token status'
            assert retained == {lib.receipt(hot, hid).name for hid, _ in hot_receipts[-64:]}
            assert_expired(expired)

            with pytest.raises(InvalidMutation):
                lib.store.checkpoint_image_result_download(hot, stale_queue['node_id'], stale_queue['task_id'],
                    stale_queue['history'], stale_queue['generation'], lib.queue.public(stale_queue))
            assert all(row['id'] != oldest[0] for row in lib.store.canvas(hot)['history'])
            assert not lib.sidecar(hot, oldest[0]).exists()

            # The canvas still owns the old pending task after reopening. Its durable
            # fence must deny a new sidecar before any checkpoint or download.
            lib.reopen()
            assert any(pending['taskId'] == stale_queue['task_id']
                       for node in lib.store.canvas(hot)['nodes']
                       for pending in node.get('pendingTasks', []))
            with pytest.raises(InvalidMutation, match='原生成记录已删除'):
                await lib.queue.checkpoint(hot, stale_queue['history'], [{'type': 'url', 'value': RESULT_URL}],
                                           {'task_id': 'synthetic-stale'}, PROVIDER, candidate_index=0)
            assert not lib.sidecar(hot, oldest[0]).exists()

    asyncio.run(run())


def test_seven_day_cap_uses_deletion_clock_not_generation_time(library_594):
    lib = library_594
    project = lib.project('old and recent deletes')
    start = lib.now_ms

    async def run():
        async with lib.client() as client:
            lib.now_ms = start - 8 * DAY_MS
            old = await lib.checkpoint(project, created_at=start - 30 * DAY_MS)
            old_token = await lib.delete(client, project, old)
            assert lib.receipt(project, old).is_file()

            lib.now_ms = start - 7 * DAY_MS
            boundary = await lib.checkpoint(project, created_at=start - 31 * DAY_MS)
            boundary_token = await lib.delete(client, project, boundary)

            lib.now_ms = start
            fresh = await lib.checkpoint(project, created_at=start - 32 * DAY_MS)
            fresh_token = await lib.delete(client, project, fresh, route='delete-with-media')
            old_receipt_exists = lib.receipt(project, old).exists()
            expired = await lib.restore(client, project, old_token)
            assert_restored(lib, await lib.restore(client, project, fresh_token), project, fresh)
            assert_restored(lib, await lib.restore(client, project, boundary_token), project, boundary)
            assert (old_receipt_exists, expired.status_code) == (False, 404), '8-day-old deletion under count cap'
            assert_expired(expired)

    asyncio.run(run())


def test_startup_ages_legacy_receipts_but_keeps_unresolved_transitions(library_594):
    lib = library_594
    project = lib.project('legacy receipts')
    other = lib.project('other receipt owner')

    async def seed():
        result = {}
        async with lib.client() as client:
            for name in ('expired', 'recent', 'restoring', 'ambiguous'):
                history_id = await lib.checkpoint(project)
                result[name] = (history_id, await lib.delete(client, project, history_id))
        return result

    cases = asyncio.run(seed())
    protected = {}
    for name, (history_id, _) in cases.items():
        path = lib.receipt(project, history_id)
        source = read_json_594(path)
        # The #580 receipt had no timestamp; the filesystem supplies its age.
        legacy = {key: source[key] for key in ('undo_id', 'record', 'queue')}
        if name == 'restoring':
            legacy['restoring'] = {**copy.deepcopy(legacy['queue']), 'generation': uuid.uuid4().hex,
                                   'restored': True}
        elif name == 'ambiguous':
            legacy['queue']['project_id'] = other
        write_json_594(path, legacy)
        timestamp = (lib.now_ms - (1 if name == 'recent' else 8) * DAY_MS) / 1_000
        os.utime(path, (timestamp, timestamp))
        if name in ('restoring', 'ambiguous'):
            protected[path] = path.read_bytes()

    lib.reopen()
    assert {path: path.read_bytes() for path in protected} == protected
    recent, token = cases['recent']

    async def restore_recent():
        async with lib.client() as client:
            assert_restored(lib, await lib.restore(client, project, token), project, recent)

    asyncio.run(restore_recent())
    assert not lib.receipt(project, cases['expired'][0]).exists(), 'Old legacy receipt still present after startup'


def test_startup_cleans_six_orphans_across_three_projects(library_594):
    lib = library_594

    async def seed():
        orphans = {}
        for i, count in enumerate((4, 1, 1)):
            project = lib.project(f'synthetic private project {i}')
            # #493 queues lack the #581 candidate index; both retain the same owner identity.
            orphans[project] = [await lib.checkpoint(project, candidate_index=None if (i + j) % 2 else 0)
                                for j in range(count)]
        project = next(iter(orphans))
        live = await lib.checkpoint(project)
        return orphans, lib.sidecar(project, live)

    orphans, live = asyncio.run(seed())
    lib.store.close()
    histories, stray_paths = {}, []
    for project, ids in orphans.items():
        path = lib.history_path(project)
        history = read_json_594(path)
        assert set(ids) <= {row['id'] for row in history['records']}
        history['records'] = [row for row in history['records'] if row['id'] not in ids]
        sidecars = [lib.sidecar(project, hid) for hid in ids]
        owns_live = live.parent == sidecars[0].parent
        settle_sidecars(lib, project, [*sidecars, live] if owns_live else sidecars)
        if owns_live:
            live_row, = history['records']
            assert live_row['id'] == live.stem
            live_row.update(status='succeeded', outputs=[item['output'] for item in read_json_594(live)['items']])
        write_json_594(path, history)
        histories[path] = path.read_bytes()
        stray_paths.append(sidecars)
    assert [sum(path.is_file() for path in group) for group in stray_paths] == [4, 1, 1]
    live_bytes = live.read_bytes()
    source = lib.root
    private_copy = source.with_name('private-copy')
    shutil.copytree(source, private_copy)

    def copied(path):
        return private_copy / path.relative_to(source)

    # Rebind only known synthetic files so the private clone owns these sidecars.
    projects_identity = hashlib.sha256(str(private_copy.resolve()).casefold().encode()).hexdigest()
    for path in [live, *(path for group in stray_paths for path in group)]:
        target = copied(path)
        write_json_594(target, {**read_json_594(target), 'projects_identity': projects_identity})
    live_copy_bytes = copied(live).read_bytes()
    lib.reopen(private_copy)
    assert copied(live).read_bytes() == live_copy_bytes
    assert live.read_bytes() == live_bytes
    assert {path: copied(path).read_bytes() for path in histories} == histories
    assert [sum(copied(path).exists() for path in group) for group in stray_paths] == [0, 0, 0]
    assert all(path.is_file() for group in stray_paths for path in group)


def test_startup_keeps_pre_history_checkpoint_with_pending_canvas_owner(library_594):
    lib = library_594
    project = lib.project('checkpoint crash window')
    history_id = asyncio.run(lib.checkpoint(project))
    sidecar = lib.sidecar(project, history_id)
    original = sidecar.read_bytes()
    lib.store.close()
    # Checkpoint writes the queue before the history commit; the durable canvas still owns the pending task.
    write_json_594(lib.history_path(project), {'records': []})
    queue = read_json_594(sidecar)
    assert any(task['taskId'] == queue['task_id']
               for node in read_json_594(lib.history_path(project).with_name('canvas.json'))['nodes']
               for task in node.get('pendingTasks', []))

    lib.reopen()
    assert sidecar.read_bytes() == original


def test_startup_keeps_sidecars_without_readable_valid_history(library_594, monkeypatch):
    lib = library_594

    async def seed():
        cases = {}
        for name in ('unreadable', 'missing', 'corrupt-json', 'invalid-records', 'invalid-row'):
            project = lib.project(name)
            cases[name] = lib.history_path(project), lib.sidecar(project, await lib.checkpoint(project))
        return cases

    cases = asyncio.run(seed())
    lib.store.close()
    for history_path, sidecar in cases.values():
        settle_sidecars(lib, history_path.parent.name, [sidecar])
    unreadable = cases['unreadable'][0]
    write_json_594(unreadable, {'records': []})
    cases['missing'][0].unlink()
    cases['corrupt-json'][0].write_text('{broken', encoding='utf-8')
    write_json_594(cases['invalid-records'][0], {'records': {}})
    write_json_594(cases['invalid-row'][0], {'records': [None]})
    protected = {sidecar: sidecar.read_bytes() for _, sidecar in cases.values()}

    def deny_history_read(open_file):
        def guarded(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)) and Path(file) == unreadable:
                raise PermissionError('synthetic sharing violation on history.json')
            return open_file(file, *args, **kwargs)
        return guarded

    # Windows administrator chmod does not reliably produce a read failure.
    with monkeypatch.context() as patch:
        patch.setattr(io, 'open', deny_history_read(io.open))
        patch.setattr(builtins, 'open', deny_history_read(builtins.open))
        lib.reopen()
    assert {path: path.read_bytes() for path in protected} == protected
    assert not cases['missing'][0].exists()
    assert cases['corrupt-json'][0].read_text(encoding='utf-8') == '{broken'
    assert read_json_594(cases['invalid-records'][0]) == {'records': {}}
    assert read_json_594(cases['invalid-row'][0]) == {'records': [None]}


def test_startup_keeps_sidecars_with_unprovable_identity(library_594):
    lib = library_594
    project = lib.project('unprovable identities')
    other = lib.project('wrong owner')

    async def seed():
        return [lib.sidecar(project, await lib.checkpoint(project)) for _ in range(6)]

    sidecars = asyncio.run(seed())
    wrong_project, wrong_history, wrong_library, mismatched_task, malformed, corrupt = sidecars
    lib.store.close()
    settle_sidecars(lib, project, sidecars)
    write_json_594(lib.history_path(project), {'records': []})
    write_json_594(wrong_project, {**read_json_594(wrong_project), 'project_id': other})
    write_json_594(wrong_history, {**read_json_594(wrong_history), 'history_id': wrong_project.stem})
    write_json_594(wrong_library, {**read_json_594(wrong_library), 'projects_identity': '0' * 64})
    queue = read_json_594(mismatched_task)
    queue['history']['task_id'] = 'other-synthetic-task'
    write_json_594(mismatched_task, queue)
    write_json_594(malformed, {**read_json_594(malformed), 'task_id': ['not a scalar task identity']})
    corrupt.write_text('{broken', encoding='utf-8')
    protected = {path: path.read_bytes() for path in sidecars}

    lib.reopen()
    assert {path: path.read_bytes() for path in protected} == protected
