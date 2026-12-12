"""#543 return 3: old paid-task retrieval and partial cancel reconciliation."""
import asyncio
from collections import Counter
import json
import shutil
from threading import Event
import time

import httpx
import pytest

import main
from firefly_projects import ProjectStore
from tests.image_test_support import rgba_png
from tests.test_project_paid_image_recovery_543 import (
    PaidImageHarness, PROVIDER, PROVIDER_TASK, paid_stub_output,
)


SUBMIT = ('POST', 'https://paid-images.invalid/v1/images/generations')
STATUS_PREFIX = 'https://paid-images.invalid/v1/images/tasks/'
FIRST = f'{PROVIDER_TASK}-1'
SECOND = f'{PROVIDER_TASK}-2'


def settlement_poll(upstream_id):
    return ('GET', STATUS_PREFIX + upstream_id)


class SettleHarness(PaidImageHarness):
    def __init__(self, tmp_path, monkeypatch):
        self.accepted = []
        self.responses = {}
        self.gate = {}
        super().__init__(tmp_path, monkeypatch)

    def transport(self, *_args, **_kwargs):
        async def serve(request):
            call = (request.method, str(request.url))
            self.calls.append(call)
            if call == SUBMIT:
                upstream = f'{PROVIDER_TASK}-{len(self.accepted) + 1}'
                self.accepted.append(upstream)
                return httpx.Response(200, json={'task_id': upstream, 'status': 'queued'})
            upstream = request.url.path.rsplit('/', 1)[-1]
            assert upstream in self.accepted and call == settlement_poll(upstream), call
            if gate := self.gate.get(upstream):
                async with asyncio.timeout(10):
                    while not gate.is_set():
                        await asyncio.sleep(0.01)
            responses = self.responses.get(upstream) or []
            return responses.pop(0) if responses else httpx.Response(200, json=paid_stub_output())

        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    def get_task(self, task_id, recover):
        response = self.client.get(self.task_url(task_id) + f'?recover={recover}')
        assert response.status_code == 200, response.text
        return response.json()

    def history(self, task_id):
        return [record for record in self.store.canvas(self.project)['history']
                if record.get('task_id') == task_id]

    def node(self):
        return self.store.canvas(self.project)['nodes'][0]

    def worker_stopped(self, task_id):
        with main.CANVAS_TASK_LOCK:
            return task_id not in main.PROJECT_IMAGE_GENERATION_FUTURES

    def clear_workers(self):
        for gate in self.gate.values():
            gate.set()
        for task_id in self.ids:
            await_settlement_value(lambda: self.worker_stopped(task_id))


@pytest.fixture
def settlement_image_harness(tmp_path, monkeypatch):
    h = SettleHarness(tmp_path, monkeypatch)
    try:
        yield h
    finally:
        try:
            h.clear_workers()
        finally:
            h.close()


def await_settlement_value(predicate):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.01)
    pytest.fail('fixture did not reach the requested state')


def output_ids(items):
    return [item['output_id'] for item in items]


def evidence(label, h, task, **extra):
    fields = {key: task.get(key) for key in ('status', 'submission_unknown', 'can_recover', 'recover')}
    print(json.dumps({'case': label, 'provider': h.calls, **fields, **extra}, ensure_ascii=False), flush=True)


@pytest.mark.parametrize('timing', ['live-completed', 'reopened-completed', 'live-pending'])
def test_old_result_can_be_retrieved_after_acknowledged_retry(settlement_image_harness, timing):
    h = settlement_image_harness
    h.responses[FIRST] = [httpx.Response(403)]
    old = h.submit()
    old_url = h.task_url(old)
    original = h.wait_terminal(old)
    assert original['status'] == 'failed' and original['submission_unknown'] and original['can_recover'], original
    assert h.calls == [SUBMIT, settlement_poll(FIRST)]
    refused = h.client.post(old_url + '/retry')
    assert refused.status_code == 409 and refused.json()['detail']['code'] == 'image_submission_unknown'
    assert h.calls == [SUBMIT, settlement_poll(FIRST)]

    if timing == 'live-pending':
        h.gate[SECOND] = Event()
    accepted = h.client.post(old_url + '/retry?acknowledge_possible_charge=1')
    assert accepted.status_code == 202, accepted.text
    retry = accepted.json()['task_id']
    assert retry != old and accepted.json()['retry_of_task_id'] == old
    h.ids.append(retry)
    if timing == 'live-pending':
        await_settlement_value(lambda: settlement_poll(SECOND) in h.calls)
    else:
        assert h.wait_terminal(retry)['status'] == 'succeeded'
        await_settlement_value(lambda: h.worker_stopped(retry))
    if timing == 'reopened-completed':
        h.restart(retry)
        h.restart(old)
        assert h.get_task(retry, 0)['status'] == 'succeeded'

    prefix = [SUBMIT, settlement_poll(FIRST), SUBMIT, settlement_poll(SECOND)]
    before_new = h.get_task(retry, 0)
    before_old = h.get_task(old, 0)
    before_records = h.history(retry)
    before_pending = h.node().get('pendingTasks')
    assert h.calls == prefix and before_old['can_recover']
    recovered = h.get_task(old, 1)
    evidence(timing, h, recovered, new_task_before=before_new['status'], node_outputs=output_ids(h.node()['images']))
    assert h.calls == prefix + [settlement_poll(FIRST)]
    assert recovered['status'] == 'succeeded' and not recovered['can_recover'], recovered
    assert recovered['upstream_task_id'] == FIRST and not recovered['submission_unknown']
    old_output, = output_ids(recovered['result']['image_items'])
    assert h.history(retry) == before_records and h.node().get('pendingTasks') == before_pending
    assert h.get_task(retry, 0) == before_new
    if timing == 'live-pending':
        h.gate[SECOND].set()
        assert h.wait_terminal(retry)['status'] == 'succeeded'
    new_output, = output_ids(h.get_task(retry, 0)['result']['image_items'])
    assert old_output != new_output
    assert set(output_ids(h.node()['images'])) == {old_output, new_output}
    assert h.get_task(old, 1)['status'] == 'succeeded' and h.calls == prefix + [settlement_poll(FIRST)]


def test_interleaved_image_peers_restart_matches_live_settlement_741(settlement_image_harness, tmp_path):
    h = settlement_image_harness
    old = h.store.import_media(h.project, rgba_png((0, 0, 255, 255)), 'prior.png', 'image/png')
    old_id = 'output-' + 'a' * 32
    h.store.apply_mutations(h.project, [{'op': 'upsert_node', 'node': {
        'id': 'result-node', 'type': 'smart-image',
        'images': [{'asset_id': old['asset_id'], 'kind': 'image', 'output_id': old_id}],
    }}], base_revision=h.store.canvas(h.project)['revision'])

    def publish_one(peer, held):
        h.gate[held] = Event()
        response = h.client.post(h.endpoint + '/image-generation-tasks', json={
            'prompt': f'peer {peer}', 'provider_id': PROVIDER['id'], 'n': 2,
            'result_node_id': 'result-node', 'base_revision': h.store.canvas(h.project)['revision'],
            'idempotency_key': f'peer-741-{peer}',
        })
        assert response.status_code == 202, response.text
        task_id = response.json()['task_id']
        h.ids.append(task_id)

        def checkpointed():
            pending = next(row for row in h.node()['pendingTasks'] if row['taskId'] == task_id)
            slots = (pending.get('provider_task') or {}).get('slots', {})
            return settlement_poll(held) in h.calls and any(slot.get('settled') for slot in slots.values())

        await_settlement_value(checkpointed)
        record, = h.history(task_id)
        assert record['status'] == 'running'
        first, = output_ids(record['outputs'])
        return task_id, first

    a_tail, b_tail = SECOND, f'{PROVIDER_TASK}-4'
    h.responses[a_tail] = [httpx.Response(200, json={'status': 'failed'}) for _ in range(2)]
    task_a, a1 = publish_one('A', a_tail)
    task_b, b1 = publish_one('B', b_tail)
    mid = h.node()
    assert {row['taskId'] for row in mid['pendingTasks']} == {task_a, task_b}
    assert output_ids(mid['images']) == [old_id, a1, b1]
    # Both branches must start from the same paid slots, before either terminal write.
    h.store.flush(h.project)
    checkpoint = shutil.copytree(h.root, tmp_path / 'overlapping-peers')

    def finish():
        h.gate[a_tail].set()
        result_a = h.wait_terminal(task_a)
        assert [row['taskId'] for row in h.node()['pendingTasks']] == [task_b]
        h.gate[b_tail].set()
        result_b = h.wait_terminal(task_b)
        h.clear_workers()
        record_a, = h.history(task_a)
        record_b, = h.history(task_b)
        assert result_a['status'] == record_a['status'] == 'partial_failed'
        assert result_b['status'] == record_b['status'] == 'succeeded'
        ids_a, ids_b = output_ids(record_a['outputs']), output_ids(record_b['outputs'])
        assert ids_a == [a1]
        assert len(ids_b) == 2 and b1 in ids_b
        assert output_ids(result_a['result']['image_items']) == ids_a
        assert output_ids(result_b['result']['image_items']) == ids_b
        # The provider returns identical bytes; only output IDs distinguish paid occurrences.
        expected = ids_a + ids_b
        assert len(set(expected)) == 3 and old_id not in expected
        node = h.node()
        ids = output_ids(node['images'])
        assert sorted(ids) == sorted(expected)
        assert not node.get('pendingTasks') and not node.get('pending')
        return ids, ids_a, ids_b

    live = finish()
    assert h.posts == 4, h.calls
    before = len(h.calls)
    h.restart(task_a)
    h.root = checkpoint
    h.restart(task_b)
    assert h.node() == mid
    for gate in h.gate.values():
        gate.clear()
    for task_id in (task_a, task_b):
        assert h.get_task(task_id, recover=0)['status'] == 'running'
    assert finish() == live
    assert Counter(h.calls[before:]) == Counter([settlement_poll(a_tail), settlement_poll(b_tail)])


def snapshot_running_slots(h, tmp_path, monkeypatch):
    h.gate[SECOND] = Event()
    task_id = h.submit(count=2)

    def partial_saved():
        node = h.node()
        receipts = [row.get('provider_task') or {} for row in node.get('pendingTasks') or []]
        slots = receipts[0].get('slots', {}) if receipts else {}
        if slots.get('0', {}).get('settled') and settlement_poll(SECOND) in h.calls:
            assert slots['0']['task_id'] == FIRST and slots['1']['task_id'] == SECOND
            assert not slots['1'].get('settled') and len(node['images']) == 1
            return node

    partial = await_settlement_value(partial_saved)
    assert Counter(h.calls) == Counter([SUBMIT, SUBMIT, settlement_poll(FIRST), settlement_poll(SECOND)])
    h.store.flush(h.project)
    killed_root = tmp_path / 'hard-kill-copy'
    shutil.copytree(h.root, killed_root)

    # Drain only against the original store. The copy represents the process
    # that never observed slot 1's response or wrote shutdown state.
    h.gate[SECOND].set()
    assert h.wait_terminal(task_id)['status'] == 'succeeded'
    h.restart(task_id)
    h.store.close()
    h.root = killed_root
    h.store = ProjectStore(h.root, snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    assert h.node() == partial
    return task_id


CANCEL_WRITES = ('cancel_image_generation', 'fail_image_generation', 'attach_media_generation_provider_task')


@pytest.mark.parametrize('faults,slot_1_failed', [
    (0, False), (1, False), (2, False), (3, False), (3, True),
], ids=['cancel-success', 'cancel-write', 'cancel-and-fail-writes', 'all-writes', 'last-slot-failed'])
def test_partial_cancel_settles_only_outstanding_slot(settlement_image_harness, tmp_path, monkeypatch, faults, slot_1_failed):
    h = settlement_image_harness
    task_id = snapshot_running_slots(h, tmp_path, monkeypatch)
    url = h.task_url(task_id)
    prior, = h.history(task_id)
    first_output, = output_ids(prior['outputs'])
    assert prior['status'] == 'running' and output_ids(h.node()['images']) == [first_output]
    prefix = h.calls.copy()
    writes = []

    def fail_write(name):
        def fail(*_args, **_kwargs):
            writes.append(name)
            raise OSError(f'fixture: {name} write unavailable')
        return fail

    with monkeypatch.context() as faults_context:
        for method in CANCEL_WRITES[:faults]:
            faults_context.setattr(h.store, method, fail_write(method))
        cancelled = h.client.post(url + '/cancel')
    assert cancelled.status_code == (500 if faults else 200), cancelled.text
    assert writes == list(CANCEL_WRITES[:faults])
    assert h.calls == prefix
    if faults == 2:
        # Exercise the durable cancel-failed marker, not just the registry fallback.
        h.restart(task_id)
    if slot_1_failed:
        h.responses[SECOND] = [httpx.Response(200, json={'status': 'failed'})]

    before = h.get_task(task_id, 0)
    refused = h.client.post(url + '/retry')
    assert refused.status_code == 409, refused.text
    if faults:
        assert refused.json()['detail']['code'] == 'image_submission_unknown'
        assert before['status'] == 'failed' and before['submission_unknown'] and before['can_recover'], before
    else:
        assert before['status'] == 'cancelled' and not before['can_recover'], before
    assert h.calls == prefix and output_ids(h.node()['images']) == [first_output]

    result = h.get_task(task_id, 1)
    records = h.history(task_id)
    evidence(f'cancel-faults-{faults}-last-slot-failed-{slot_1_failed}', h, result,
             cancel_code=cancelled.status_code, retry_code=refused.status_code, writes=writes,
             node_outputs=output_ids(h.node()['images']), history_outputs=[output_ids(r['outputs']) for r in records],
             has_receipt=[bool(r.get('image_poll')) for r in records])
    expected = prefix + ([settlement_poll(SECOND)] if faults else [])
    assert h.calls == expected
    assert result['status'] == ('failed' if slot_1_failed else 'succeeded' if faults else 'cancelled'), result
    if slot_1_failed:
        assert result['error'].startswith('1 张图片服务商生成失败（1/2 已写回画布）'), result
    results = output_ids(result['result']['history_record']['outputs'])
    assert results[0] == first_output and len(results) == (2 if faults and not slot_1_failed else 1)
    assert output_ids(h.node()['images']) == results and not h.node().get('pendingTasks')
    record, = records
    if faults:
        assert record['id'] == prior['id']
    assert not result.get('submission_unknown') and not result['can_recover']
    if slot_1_failed:
        assert result['recover']['status'] == 'failed'
    else:
        assert 'recover' not in result
    assert 'image_poll' not in result and 'image_poll' not in record
    assert not record.get('submission_unknown')

    h.restart(task_id)
    reopened = h.get_task(task_id, 1)
    evidence(f'cancel-reopened-{faults}-last-slot-failed-{slot_1_failed}', h, reopened)
    assert reopened['status'] == result['status'] and output_ids(reopened['result']['image_items']) == results
    assert not reopened.get('submission_unknown') and not reopened['can_recover'] and 'recover' not in reopened
    assert h.history(task_id) == records and h.calls == expected
    if slot_1_failed:
        retried = h.client.post(url + '/retry')
        assert retried.status_code == 409, retried.text
        acknowledged = h.client.post(url + '/retry?acknowledge_possible_charge=1')
        assert acknowledged.status_code == 409, acknowledged.text
        assert h.calls == expected and output_ids(h.node()['images']) == [first_output]
    else:
        assert h.client.post(url + '/retry?acknowledge_possible_charge=1').status_code == 409
        assert h.calls == expected
