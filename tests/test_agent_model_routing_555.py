"""#555: Exercise paid Agent routes through ASGI and the real provider adapter."""
import base64
from copy import deepcopy
import io
import json
from queue import Queue

import httpx
from PIL import Image
import pytest

import main
from app.services import generation
from tests.test_agent_batch_400 import confirm, fx, mcp, patch_node, rest, status_until  # noqa: F401
from tests.test_agent_batch_confirmation_transports_487 import dispatch, read_gate, _transports_start_batch_487
from tests.test_agent_batch_preview_edit_487 import approve_current, next_gate, _preview_edit_mutate_487
from tests.test_agent_generation_failures_401 import operation_results, wait_task  # noqa: F401


AUTO = ('fixture', 'offline')
PICKED = ('picked-model', 'offline')
OTHER = ('picked-model', 'other-provider')
OTHER_AUTO = ('other-auto-model', 'other-provider')
HOSTS = {'offline.invalid': 'offline', 'other.invalid': 'other-provider'}


@pytest.fixture
def wire(fx, monkeypatch):
    first = fx.providers[0]
    caps = first['image_model_capabilities']['fixture']
    first.update(base_url='https://offline.invalid/v1', image_request_mode='openai-json',
                 image_models=[AUTO[0], PICKED[0]], image_model_capabilities={name: caps for name in (AUTO[0], PICKED[0])})
    second = deepcopy(first)
    second.update(id=OTHER[1], base_url='https://other.invalid/v1', primary=False,
                  image_models=[OTHER_AUTO[0], OTHER[0]], image_model_capabilities={name: caps for name in (OTHER_AUTO[0], OTHER[0])})
    fx.providers.append(second)
    for node, prompt in (('b', 'Synthetic subject'), ('blank', 'Synthetic peer')):
        patch_node(fx, node, prompt=prompt, createdBy='agent', agentNodeId='actor', runSettings={
            'model': PICKED[0], 'provider_id': PICKED[1], 'routingMode': 'auto', 'aspect_ratio': '1:1', 'count': 1})

    buffer = io.BytesIO()
    Image.new('RGB', (8, 8)).save(buffer, 'PNG')
    png = base64.b64encode(buffer.getvalue()).decode()
    posts, rejections = Queue(), Queue()

    def receive(request):
        assert request.method == 'POST' and request.url.scheme == 'https'
        assert request.url.host in HOSTS and request.url.path == '/v1/images/generations'
        assert request.headers['authorization'] == 'Bearer fixture-only'
        body = json.loads(request.content)
        posts.put(((body['model'], HOSTS[request.url.host]), body['prompt']))
        if not rejections.empty():
            return httpx.Response(rejections.get_nowait(), json={'error': {'code': 'model_not_found'}})
        return httpx.Response(200, json={'data': [{'b64_json': png}]})

    def factory(provider, **options):
        assert provider['base_url'] in {f'https://{host}/v1' for host in HOSTS}
        return httpx.AsyncClient(transport=httpx.MockTransport(receive), trust_env=False,
                                 timeout=options['timeout'])

    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'fixture-only')
    monkeypatch.setattr(generation, '_create_image_transport_client', factory)
    monkeypatch.setattr(main, 'generate_ai_image', generation.generate_ai_image)
    return posts, rejections


def paid_image_route_555(row):
    return row.get('model'), row.get('provider')


def assert_posts(wire, *expected):
    posts, _ = wire
    assert [posts.get(timeout=3) for _ in expected] == list(expected)
    assert posts.empty()


def assert_task(fx, task_id, expected):
    task = wait_task(fx, task_id)
    assert task['status'] == expected, task


def paid_call(fx, transport, tool, **args):
    code, result = (rest if transport == 'rest' else mcp)(fx, tool, args)
    assert code == (200 if transport == 'rest' else True), result
    return result


@pytest.mark.parametrize('patch,initial,expected_mode,expected_route', [
    ({'model': PICKED[0], 'routingMode': 'manual'}, 'auto', 'manual', PICKED),
    ({'model': PICKED[0], 'routingMode': 'auto'}, 'manual', 'auto', AUTO),
    ({'model': PICKED[0]}, 'auto', 'manual', PICKED),
    ({'provider_id': OTHER[1]}, 'auto', 'auto', OTHER_AUTO),
    ({'provider_id': OTHER[1]}, 'manual', 'manual', OTHER),
], ids=['explicit-manual', 'explicit-auto', 'implicit-manual', 'provider-only-auto', 'provider-only-manual'])
def test_patch_mode_matches_actual_post(fx, wire, patch, initial, expected_mode, expected_route):
    before = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    patch_node(fx, 'b', runSettings={**before, 'routingMode': initial})
    response = fx.client.patch(f'/api/projects/{fx.pid}/canvas/nodes/b?agent_node_id=actor',
                               headers={'X-Agent-Project': fx.pid}, json={'runSettings': patch})
    assert response.status_code == 200 and response.json()['success'], response.text
    saved = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    fx.session.autonomy = 'autonomous'
    receipt = paid_call(fx, 'rest', 'trigger', node_id='b')
    assert_task(fx, receipt['task_id'], 'succeeded')
    assert_posts(wire, (expected_route, 'Synthetic subject'))
    assert saved['routingMode'] == expected_mode and saved['model'] == PICKED[0]
    if 'model' in patch and 'routingMode' not in patch:
        assert response.json()['prev']['runSettings']['routingMode'] == initial
    assert fx.store.find_canvas_node(fx.pid, 'blank')['runSettings']['routingMode'] == 'auto'
    assert fx.events.empty()


@pytest.mark.parametrize('transport', ['rest', 'mcp'])
def test_trigger_human_sees_auto_route(fx, wire, transport, operation_results):
    pending = paid_call(fx, transport, 'trigger', node_id='b')
    event = next_gate(fx)
    assert pending['code'] == 'CONFIRM_PENDING' and pending['confirm_id'] == event['confirm_id']
    assert paid_image_route_555(event['params']['preflight']) == AUTO
    assert_posts(wire)
    confirm(fx, event)
    receipt = operation_results.get(timeout=5)
    assert_task(fx, receipt['task_id'], 'succeeded')
    assert_posts(wire, (AUTO, 'Synthetic subject'))
    assert f'{AUTO[0]} · {AUTO[1]}' in event['message'] and PICKED[0] not in event['message']
    assert paid_image_route_555(receipt) == AUTO


@pytest.mark.parametrize('transport', ['rest', 'mcp'])
def test_autonomous_trigger_receipt_has_actual_route_without_migration(fx, wire, transport):
    fx.session.autonomy = 'autonomous'
    before = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    receipt = paid_call(fx, transport, 'trigger', node_id='b')
    assert_task(fx, receipt['task_id'], 'succeeded')
    assert_posts(wire, (AUTO, 'Synthetic subject'))
    assert fx.events.empty() and fx.store.find_canvas_node(fx.pid, 'b')['runSettings'] == before
    assert paid_image_route_555(receipt) == AUTO


@pytest.mark.parametrize('transport', ['rest', 'mcp'])
@pytest.mark.parametrize('mode', ['standard', 'autonomous'])
def test_retry_receipt_and_human_gate_use_current_route(fx, wire, transport, mode, operation_results):
    wire[1].put(503)
    fx.session.autonomy = 'autonomous'
    first = paid_call(fx, transport, 'trigger', node_id='b')
    assert_task(fx, first['task_id'], 'failed')
    assert_posts(wire, (AUTO, 'Synthetic subject'))
    fx.session.autonomy = mode
    saved = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    patch_node(fx, 'b', runSettings={**saved, 'provider_id': OTHER[1]})
    receipt = paid_call(fx, transport, 'retry', task_id=first['task_id'], use_snapshot=False)
    if mode == 'standard':
        event = next_gate(fx)
        assert receipt['code'] == 'CONFIRM_PENDING' and receipt['confirm_id'] == event['confirm_id']
        assert_posts(wire)
        assert event['tool'] == 'generate.retry' and paid_image_route_555(event['params']) == OTHER_AUTO
        assert paid_image_route_555(event['params']['preflight']) == OTHER_AUTO
        assert f'{OTHER_AUTO[0]} · {OTHER_AUTO[1]}' in event['message'] and PICKED[0] not in event['message']
        confirm(fx, event)
        receipt = operation_results.get(timeout=5)
    assert_task(fx, receipt['task_id'], 'succeeded')
    assert_posts(wire, (OTHER_AUTO, 'Synthetic subject'))
    if mode == 'autonomous':
        assert fx.events.empty()
    assert paid_image_route_555(receipt) == OTHER_AUTO


@pytest.mark.parametrize('mode', ['standard', 'cautious'])
def test_batch_replacement_and_item_gates_describe_only_current_primary_routes(fx, wire, mode):
    fx.session.autonomy = mode
    preview, receipt, original = _transports_start_batch_487(fx, ['b', 'blank'])
    assert [paid_image_route_555(row) for row in preview['items']] == [AUTO, AUTO]
    assert receipt['status'] == 'awaiting_confirmation'
    old = read_gate(fx, receipt)
    response = _preview_edit_mutate_487(fx, receipt, old, patch={'runSettings': {
        'model': OTHER[0], 'provider_id': OTHER[1], 'routingMode': 'manual'}})
    assert response.status_code == 200, response.text
    current = response.json()['preflight']
    replacement = next_gate(fx)
    assert original['confirm_id'] != replacement['confirm_id']
    assert replacement['params']['preflight']['items'] == current['items']
    assert [paid_image_route_555(row) for row in current['items']] == [OTHER, AUTO]
    confirm(fx, original, expected=409)
    assert_posts(wire)
    stage = 'select' if mode == 'cautious' else 'pay_batch'
    assert original['params']['approval_stage'] == replacement['params']['approval_stage'] == stage
    code, answer = dispatch(fx, 'http', {'confirm_id': replacement['confirm_id'], 'approved': True,
        'approved_item_ids': [current['items'][0]['item_id']], 'snapshot_sha256': current['snapshot_sha256']})
    assert code == 200, answer
    if mode == 'cautious':
        item_fee = next_gate(fx)
        assert item_fee['params']['approval_stage'] == 'pay_item'
        assert [paid_image_route_555(row) for row in item_fee['params']['preflight']['items']] == [OTHER]
        assert_posts(wire)
        confirm(fx, item_fee)
    final = status_until(fx, receipt['batch_id'], lambda row: row['status'] == 'done')
    assert final['approved_count'] == final['spent'] == 1
    assert [row['status'] for row in final['items']] == ['succeeded', 'skipped'], final
    assert_posts(wire, (OTHER, 'Synthetic subject'))
    if mode == 'cautious':
        assert f'{OTHER[0]} · {OTHER[1]}' in item_fee['message'] and f'{AUTO[0]} · {AUTO[1]}' not in item_fee['message']
    assert original['message'].count(f'{AUTO[0]} · {AUTO[1]}') == 1 and OTHER[0] not in original['message']
    assert f'{OTHER[0]} · {OTHER[1]}' in replacement['message'] and f'{AUTO[0]} · {AUTO[1]}' in replacement['message']


def test_batch_model_only_edit_overrides_prior_explicit_auto(fx, wire):
    _, receipt, _ = _transports_start_batch_487(fx, ['b'])
    before = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    edited = _preview_edit_mutate_487(fx, receipt, read_gate(fx, receipt), patch={'runSettings': {
        'provider_id': OTHER[1], 'routingMode': 'auto'}})
    assert edited.status_code == 200, edited.text
    auto = edited.json()
    assert paid_image_route_555(auto['preflight']['items'][0]) == OTHER_AUTO
    assert next_gate(fx)['confirm_id'] == auto['confirm_id']
    edited = _preview_edit_mutate_487(fx, receipt, auto, patch={'runSettings': {'model': OTHER[0]}})
    assert edited.status_code == 200, edited.text
    manual = edited.json()
    assert_posts(wire)
    final = approve_current(fx, receipt)
    assert final['status'] == 'done' and final['spent'] == 1, final
    assert_posts(wire, (OTHER, 'Synthetic subject'))
    assert paid_image_route_555(manual['preflight']['items'][0]) == OTHER
    assert fx.store.find_canvas_node(fx.pid, 'b')['runSettings'] == before


def test_legacy_paid_batch_human_sees_both_primary_routes(fx, wire, operation_results):
    saved = fx.store.find_canvas_node(fx.pid, 'blank')['runSettings']
    patch_node(fx, 'blank', runSettings={**saved, 'provider_id': OTHER[1]})
    prompt = 'Synthetic legacy prompt'
    response = fx.client.post(f'/api/projects/{fx.pid}/canvas/batch_edit?agent_node_id=actor',
                              headers={'X-Agent-Project': fx.pid}, json={'node_ids': ['b', 'blank'], 'prompt': prompt})
    assert response.status_code == 200, response.text
    event = next_gate(fx)
    assert response.json()['confirm_id'] == event['confirm_id'] and event['tool'] == 'canvas.batch_edit'
    assert [paid_image_route_555(row) for row in event['params']['preflight']] == [AUTO, OTHER_AUTO]
    assert_posts(wire)
    confirm(fx, event)
    result = operation_results.get(timeout=5)
    assert result['success'], result
    posts = [wire[0].get(timeout=5) for _ in range(2)]
    assert sorted(posts) == sorted([(AUTO, prompt), (OTHER_AUTO, prompt)])
    assert_posts(wire)
    assert f'{AUTO[0]} · {AUTO[1]}' in event['message'] and f'{OTHER_AUTO[0]} · {OTHER_AUTO[1]}' in event['message']
    assert PICKED[0] not in event['message']
