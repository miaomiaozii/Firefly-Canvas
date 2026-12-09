"""#571: compare real Agent approval cards with serialized provider POSTs."""
import base64
from dataclasses import dataclass
import io
import json
import math
from queue import Queue
import re
import threading

import httpx
from PIL import Image
import pytest

import main
from app.routers import api_project_library
from app.services import generation
from tests.test_agent_batch_400 import confirm, fx, mcp, patch_node, rest, status_until  # noqa: F401
from tests.test_agent_batch_confirmation_transports_487 import _transports_start_batch_487, dispatch, read_gate
from tests.test_agent_batch_preview_edit_487 import _preview_edit_mutate_487, next_gate
from tests.test_agent_generation_failures_401 import operation_results, wait_task  # noqa: F401


GPT = 'gpt-image-2'
NB3 = 'gemini-nano-banana-3'
H3 = 'MiniMax-H3-Image'
DIRECT, MINIMAX, SOON = 'spec571-direct', 'spec571-h3', 'spec571-soon'
HOSTS = {'direct571.invalid': DIRECT, 'minimax571.invalid': MINIMAX, 'api.soonstudio.ai': SOON}

# Recorded at 76fb4afd by the independent real-red capture. Do not reserialize these controls.
DIRECT_OMITTED = b'{"model":"gpt-image-2","prompt":"QA571 trigger subject","size":"2880x2880"}'
SOON_OMITTED = (b'{"model":"gpt-image-2","prompt":"QA571 Soon same prompt","size":"2048x2048",'
                b'"response_format":"url","n":1}')
CARD_FIELDS = ('provider', 'model', 'size', 'aspect_ratio', 'resolution', 'quality', 'output_format', 'count')


@dataclass(frozen=True)
class Post:
    provider: str
    raw: bytes

    @property
    def body(self):
        return json.loads(self.raw)


@pytest.fixture
def spec_wire_capture(fx, monkeypatch):
    fx.providers[:] = [
        {'id': provider, 'name': provider, 'enabled': True, 'primary': provider == DIRECT,
         'base_url': f'https://{host}/v1', 'protocol': 'minimax' if provider == MINIMAX else 'openai',
         'image_request_mode': 'openai-json' if provider == SOON else 'openai',
         'image_models': [H3 if provider == MINIMAX else GPT]}
        for host, provider in HOSTS.items()
    ]
    images = {}
    for fmt in ('png', 'jpeg', 'webp'):
        buffer = io.BytesIO()
        Image.new('RGB', (8, 8), '#336699').save(buffer, fmt)
        images[fmt] = base64.b64encode(buffer.getvalue()).decode('ascii')
    posts, failures = Queue(), Queue()

    def receive(request):
        assert request.method == 'POST' and request.url.scheme == 'https'
        assert request.url.path == '/v1/images/generations'
        provider = HOSTS[request.url.host]
        assert request.url.query == (b'async=true' if provider == SOON else b'')
        assert request.headers['authorization'] == 'Bearer fixture-571-not-a-secret'
        post = Post(provider, request.content)
        body = post.body
        if provider == SOON:
            assert request.headers['x-studio-request-model'] == GPT
        posts.put(post)
        if not failures.empty():
            return httpx.Response(failures.get_nowait(), json={'error': {'code': 'model_not_found'}})
        fmt = body.get('output_format', 'png')
        return httpx.Response(200, json={'output_format': fmt, 'data': [{'b64_json': images[fmt]}]})

    def client(**options):
        return httpx.AsyncClient(transport=httpx.MockTransport(receive), trust_env=False, timeout=options['timeout'])

    def openai_client(provider, **options):
        assert options['phase_tag'] == 'generate' and provider['id'] in (DIRECT, SOON)
        return client(**options)

    def minimax_client(target, **options):
        assert target == 'https://minimax571.invalid/v1/images/generations'
        return client(**options)

    def forbid_real_http(*args, **kwargs):
        raise AssertionError('all provider HTTP must use MockTransport')

    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbid_real_http)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbid_real_http)
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'fixture-571-not-a-secret')
    monkeypatch.setattr(main, 'generate_ai_image', generation.generate_ai_image)
    monkeypatch.setattr(generation, '_create_image_transport_client', openai_client)
    monkeypatch.setattr(generation, '_create_upstream_async_client', minimax_client)
    yield posts, failures
    assert fx.calls.empty(), 'the mock generator inherited from the ASGI fixture must not be used'


def seed_image_spec_canvas(fx, node='b', *, provider=DIRECT, model=None, prompt='QA571 trigger subject', **settings):
    # Represent settings saved by the browser independently of Agent PATCH acceptance.
    patch_node(fx, node, prompt=prompt, createdBy='agent', agentNodeId='actor', runSettings={
        'provider_id': provider, 'model': model or (H3 if provider == MINIMAX else GPT),
        'routingMode': 'manual', 'ratio': 'square', 'count': 1, **settings})


def update(fx, settings):
    return fx.client.patch(f'/api/projects/{fx.pid}/canvas/nodes/b?agent_node_id=actor',
                           headers={'X-Agent-Project': fx.pid}, json={'runSettings': settings})


def call_image_spec_route(fx, tool, **args):
    code, result = rest(fx, tool, args)
    assert code == 200, result
    return result


def pending(fx, tool, **args):
    receipt = call_image_spec_route(fx, tool, **args)
    event = next_gate(fx)
    assert receipt['code'] == 'CONFIRM_PENDING' and receipt['confirm_id'] == event['confirm_id']
    assert event['tool'] == f'generate.{tool}'
    return event


def task(fx, receipt, status='succeeded'):
    final = wait_task(fx, receipt['task_id'])
    assert final['status'] == status, final
    return final


def take_image_spec_posts(spec_wire_capture, count=1):
    posts, _ = spec_wire_capture
    received = [posts.get(timeout=5) for _ in range(count)]
    assert posts.empty(), 'unexpected extra provider POST'
    return received


def assert_card(row, posts):
    first, *others = posts
    body = first.body
    assert all(p.provider == first.provider and p.body == body for p in others)
    assert row['size'] == body['size'], (row, body)
    missing = sorted(set(CARD_FIELDS) - row.keys())
    assert not missing, (missing, row, body)
    width_height = re.fullmatch(r'(\d+)x(\d+)', body['size'])
    ratio = body.get('aspect_ratio')
    if ratio is None and width_height is not None:
        w, h = map(int, width_height.groups())
        gcd = math.gcd(w, h)
        ratio = f'{w // gcd}:{h // gcd}'
    actual = {
        'provider': first.provider, 'model': body['model'], 'size': body['size'], 'aspect_ratio': ratio,
        'resolution': body.get('area', body.get('resolution')), 'quality': body.get('quality'),
        'output_format': body.get('output_format'), 'count': len(posts) * body.get('n', 1),
    }
    card = {name: row[name] for name in CARD_FIELDS}
    if actual['resolution'] is not None and isinstance(card['resolution'], str):
        actual['resolution'] = actual['resolution'].lower()
        card['resolution'] = card['resolution'].lower()
    assert card == actual


def assert_message(event, *rows):
    message = event['message']
    for row in rows:
        for key in CARD_FIELDS:
            value = row[key]
            if value is not None:
                assert re.search(rf'(?<![\w:-]){re.escape(str(value))}(?![\w:-])', message, re.IGNORECASE), (key, message)
    if any(row[key] is None for row in rows for key in ('quality', 'output_format')):
        assert re.search(r'默认|未发送|不发送|default|not sent', message, re.IGNORECASE), message


def assert_gpt(post, *, size, quality, prompt='QA571 trigger subject'):
    assert post.provider == DIRECT
    assert post.body == {'model': GPT, 'prompt': prompt, 'size': size, **({'quality': quality} if quality else {})}


def assert_h3(post, *, area, fmt, prompt='QA571 H3 subject'):
    assert post.provider == MINIMAX
    assert post.body == {'model': H3, 'prompt': prompt, 'n': 1, 'size': 'auto', 'area': area,
                         'output_format': fmt, 'response_format': 'url', 'aspect_ratio': '16:9'}


def approved_trigger(fx, spec_wire_capture, operation_results):
    event = pending(fx, 'trigger', node_id='b')
    assert spec_wire_capture[0].empty()
    confirm(fx, event)
    task(fx, operation_results.get(timeout=5))
    return event, take_image_spec_posts(spec_wire_capture)[0]


@pytest.mark.parametrize('provider', [DIRECT, SOON])
def test_legacy_trigger_omits_new_fields_and_matches_pinned_bytes(fx, spec_wire_capture, operation_results, provider):
    if provider == DIRECT:
        seed_image_spec_canvas(fx)
    else:
        # Omitted quality/format on the 2K canvas from the recorded Soon control.
        seed_image_spec_canvas(fx, provider=SOON, prompt='QA571 Soon same prompt', resolution='2k')
    _, post = approved_trigger(fx, spec_wire_capture, operation_results)
    assert post.provider == provider
    assert post.raw == {DIRECT: DIRECT_OMITTED, SOON: SOON_OMITTED}[provider]


def test_trigger_approval_projects_clamped_gpt2_wire(fx, spec_wire_capture, operation_results):
    seed_image_spec_canvas(fx, resolution='4k', quality='high')
    event, post = approved_trigger(fx, spec_wire_capture, operation_results)
    assert_gpt(post, size='2880x2880', quality='high')
    row = event['params']['preflight']
    assert_card(row, [post])
    assert_message(event, row)


def test_retry_approval_uses_latest_valid_specs(fx, spec_wire_capture, operation_results):
    seed_image_spec_canvas(fx, resolution='2k', quality='low')
    fx.session.autonomy = 'autonomous'
    spec_wire_capture[1].put(503)
    first = call_image_spec_route(fx, 'trigger', node_id='b')
    task(fx, first, 'failed')
    initial, = take_image_spec_posts(spec_wire_capture)
    assert_gpt(initial, size='2048x2048', quality='low')
    assert fx.events.empty()
    fx.session.autonomy = 'standard'
    seed_image_spec_canvas(fx, resolution='4k', quality='medium')
    event = pending(fx, 'retry', task_id=first['task_id'], use_snapshot=False)
    assert spec_wire_capture[0].empty()
    confirm(fx, event)
    task(fx, operation_results.get(timeout=5))
    post, = take_image_spec_posts(spec_wire_capture)
    assert_gpt(post, size='2880x2880', quality='medium')
    row = event['params']['preflight']
    assert_card(row, [post])
    assert_message(event, row)


def seed_batch(fx, *, gpt_count=1):
    seed_image_spec_canvas(fx, resolution='2k', quality='high', count=gpt_count)
    seed_image_spec_canvas(fx, 'blank', provider=MINIMAX, prompt='QA571 H3 subject', ratio='wide',
         resolution='2k', outputFormat='jpeg')


def assert_batch_cards(rows, posts, *, gpt_count=1, prompt=None):
    gpt = [post for post in posts if post.provider == DIRECT]
    h3, = [post for post in posts if post.provider == MINIMAX]
    assert len(gpt) == gpt_count
    for post in gpt:
        assert_gpt(post, size='2048x2048', quality='high', **({'prompt': prompt} if prompt else {}))
    assert_h3(h3, area='2K', fmt='jpeg', **({'prompt': prompt} if prompt else {}))
    gpt_row, h3_row = rows
    assert_card(gpt_row, gpt)
    assert_card(h3_row, [h3])


def test_batch_approval_counts_fanout_and_compares_each_provider(fx, spec_wire_capture):
    seed_batch(fx, gpt_count=2)
    preview, receipt, event = _transports_start_batch_487(fx, ['b', 'blank'])
    assert receipt['status'] == 'awaiting_confirmation' and preview['total_images'] == 3
    assert spec_wire_capture[0].empty()
    confirm(fx, event)
    final = status_until(fx, receipt['batch_id'], lambda row: row['status'] == 'done')
    assert final['spent'] == final['approved_count'] == 3
    assert [row['status'] for row in final['items']] == ['succeeded'] * 2
    rows = event['params']['preflight']['items']
    assert rows == preview['items']
    assert_batch_cards(rows, take_image_spec_posts(spec_wire_capture, 3), gpt_count=2)
    assert_message(event, *rows)


def test_legacy_batch_edit_approval_compares_each_provider(fx, spec_wire_capture, operation_results):
    seed_batch(fx)
    prompt = 'QA571 legacy batch prompt'
    response = fx.client.post(f'/api/projects/{fx.pid}/canvas/batch_edit?agent_node_id=actor',
                              headers={'X-Agent-Project': fx.pid}, json={'node_ids': ['b', 'blank'], 'prompt': prompt})
    assert response.status_code == 200, response.text
    event = next_gate(fx)
    assert event['tool'] == 'canvas.batch_edit' and response.json()['confirm_id'] == event['confirm_id']
    assert spec_wire_capture[0].empty()
    confirm(fx, event)
    result = operation_results.get(timeout=5)
    assert result['success'] and result['count'] == 2, result
    for item in result['tasks']:
        task(fx, item)
    rows = event['params']['preflight']
    assert_batch_cards(rows, take_image_spec_posts(spec_wire_capture, 2), prompt=prompt)
    assert_message(event, *rows)


@pytest.mark.parametrize('change_specs', [False, True], ids=['legacy-prompt-control', 'new-specs'])
def test_preview_edit_replaces_gate_and_cautious_item_uses_current_plan(fx, spec_wire_capture, change_specs):
    seed_batch(fx)
    fx.session.autonomy = 'cautious'
    _, receipt, original = _transports_start_batch_487(fx, ['blank', 'b'])
    old = read_gate(fx, receipt)
    before = fx.store.find_canvas_node(fx.pid, 'blank')['runSettings']
    patch = {'prompt': 'QA571 edited preview'}
    if change_specs:
        patch['runSettings'] = {'resolution': '4k', 'outputFormat': 'webp'}
    response = _preview_edit_mutate_487(fx, receipt, old, patch=patch)
    assert response.status_code == 200, response.text
    edited = response.json()
    replacement = next_gate(fx)
    assert edited['confirm_id'] == replacement['confirm_id'] != original['confirm_id']
    assert edited['preflight']['snapshot_sha256'] != old['preflight']['snapshot_sha256']
    assert replacement['params']['preflight'] == edited['preflight']
    assert replacement['params']['approval_stage'] == 'select'
    confirm(fx, original, expected=409)
    assert spec_wire_capture[0].empty()
    row = edited['preflight']['items'][0]
    assert row['node_id'] == 'blank'
    code, result = dispatch(fx, 'http', {'confirm_id': replacement['confirm_id'], 'approved': True,
        'approved_item_ids': [row['item_id']], 'snapshot_sha256': edited['preflight']['snapshot_sha256']})
    assert code == 200, result
    pay_item = next_gate(fx)
    assert pay_item['params']['approval_stage'] == 'pay_item'
    assert pay_item['params']['preflight']['items'] == [row]
    assert spec_wire_capture[0].empty()
    confirm(fx, pay_item)
    final = status_until(fx, receipt['batch_id'], lambda r: r['status'] == 'done')
    assert final['spent'] == final['approved_count'] == 1
    assert [r['status'] for r in final['items']] == ['succeeded', 'skipped'], final
    post, = take_image_spec_posts(spec_wire_capture)
    expected_area, expected_format = ('4K', 'webp') if change_specs else ('2K', 'jpeg')
    assert_h3(post, area=expected_area, fmt=expected_format, prompt=patch['prompt'])
    assert fx.store.find_canvas_node(fx.pid, 'blank')['runSettings'] == before
    if change_specs:
        assert old['preflight']['items'][0]['output_format'] == 'jpeg'
        assert_card(row, [post])
        assert_message(replacement, row)
        assert_message(pay_item, row)


def test_soon_approval_does_not_claim_quality_or_treat_url_as_image_format(fx, spec_wire_capture, operation_results):
    seed_image_spec_canvas(fx, provider=SOON, prompt='QA571 Soon same prompt', resolution='2k')
    event, post = approved_trigger(fx, spec_wire_capture, operation_results)
    assert post.provider == SOON and post.raw == SOON_OMITTED
    row = event['params']['preflight']
    assert_card(row, [post])
    assert_message(event, row)


@pytest.mark.parametrize('provider,settings', [
    (DIRECT, {'resolution': '2k', 'quality': 'medium'}),
    (MINIMAX, {'resolution': '2k', 'outputFormat': 'jpeg'}),
])
def test_agent_can_save_supported_ui_settings(fx, spec_wire_capture, provider, settings):
    seed_image_spec_canvas(fx, provider=provider)
    response = update(fx, settings)
    assert response.status_code == 200 and response.json()['success'], response.text
    saved = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    assert {key: saved[key] for key in settings} == settings
    assert spec_wire_capture[0].empty() and fx.events.empty()


@pytest.mark.parametrize('quality', ['high', 'auto'])
def test_soon_catalog_quality_is_rejected_without_post(fx, spec_wire_capture, quality):
    seed_image_spec_canvas(fx, provider=SOON, resolution='2k')
    assert quality in generation.model_spec_for(GPT)['parameters']['quality']['options']
    assert update(fx, {'count': 1}).status_code == 200
    before = fx.store.find_canvas_node(fx.pid, 'b')['runSettings']
    response = update(fx, {'quality': quality})
    assert response.status_code == 400, response.text
    assert spec_wire_capture[0].empty() and fx.events.empty()
    assert fx.store.find_canvas_node(fx.pid, 'b')['runSettings'] == before
    detail = response.json()['detail']
    assert 'quality' in json.dumps(detail, ensure_ascii=False)
    message = ' '.join(str(detail.get(key, '')) for key in ('message', 'hint'))
    assert re.search(r'不(?:会|能)?发送|未发送|不下发|does not send|not sent|not serialize', message, re.IGNORECASE), detail
    assert re.search(r'无(?:可选|支持)|(?:选项|可选值).*(?:空|无)|\[\]|no (?:supported |available )?options',
                     json.dumps(detail, ensure_ascii=False), re.IGNORECASE), detail


def seed_native_nb3(fx):
    fx.providers[:] = [{'id': SOON, 'enabled': True, 'primary': True, 'protocol': 'openai',
                        'base_url': 'https://api.soonstudio.ai/v1', 'api_key': 'offline', 'image_models': [NB3]}]
    seed_image_spec_canvas(fx, provider=SOON, model=NB3, resolution='1k')


@pytest.mark.parametrize('requested_format', ['png', 'jpeg', 'webp', None])
def test_native_nb3_agent_write_is_visible_in_preflight(fx, requested_format):
    seed_native_nb3(fx)
    if requested_format:
        response = update(fx, {'outputFormat': requested_format})
        assert response.status_code == 200 and response.json()['success'], response.text
    preview = call_image_spec_route(fx, 'preflight', node_ids=['b'])
    row, = preview['items']
    assert row['output_format'] == requested_format
    event = pending(fx, 'trigger', node_id='b')
    assert event['params']['preflight']['output_format'] == requested_format
    assert fx.calls.empty()


@pytest.mark.parametrize('actual_format,autonomy', [('jpeg', 'standard'), ('png', 'autonomous'), ('webp', 'autonomous')])
def test_native_nb3_agent_tools_report_archived_format_after_restart(
    fx, monkeypatch, operation_results, actual_format, autonomy,
):
    seed_native_nb3(fx)
    response = update(fx, {'outputFormat': 'png'})
    assert response.status_code == 200 and response.json()['success'], response.text
    fx.session.autonomy = autonomy
    image = io.BytesIO()
    Image.new('RGB', (8, 8), '#336699').save(image, actual_format)
    raw = image.getvalue()
    body = base64.b64encode(raw).decode('ascii')
    posts = []

    def receive(request):
        assert request.method == 'POST' and request.url.host == 'api.soonstudio.ai'
        assert request.url.path == f'/v1beta/models/{NB3}:generateContent'
        posts.append(json.loads(request.content))
        # The advertised type is deliberately wrong for JPEG and WebP.
        return httpx.Response(200, json={'candidates': [{'content': {'parts': [
            {'inlineData': {'mimeType': 'image/png', 'data': body}}]}}]})

    def client(provider, **options):
        return httpx.AsyncClient(transport=httpx.MockTransport(receive), trust_env=False, timeout=options['timeout'])

    def deny(*args, **kwargs):
        pytest.fail('provider HTTP must use MockTransport')

    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', deny)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', deny)
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'offline')
    monkeypatch.setattr(main, 'generate_ai_image', generation.generate_ai_image)
    monkeypatch.setattr(generation, '_create_image_transport_client', client)

    if autonomy == 'standard':
        event = pending(fx, 'trigger', node_id='b')
        assert event['params']['preflight']['output_format'] == 'png'
        assert not posts
        confirm(fx, event)
        receipt = operation_results.get(timeout=5)
    else:
        receipt = call_image_spec_route(fx, 'trigger', node_id='b')
    task_id = receipt['task_id']
    live = task(fx, receipt)
    output, = live['result']['image_items']
    archive = fx.client.get(output['url'])
    assert archive.status_code == 200 and archive.content == raw
    expected = {'requested_format': 'png', 'actual_format': actual_format}
    assert {key: output.get(key) for key in expected} == expected
    assert fx.calls.empty() and len(posts) == 1
    assert posts[0]['generationConfig']['imageConfig']['imageOutputOptions']['mimeType'] == 'image/png'
    assert posts[0]['generationConfig']['responseFormat']['image']['mimeType'] == 'IMAGE_PNG'

    with main.CANVAS_TASK_LOCK:
        main.CANVAS_TASKS.pop(task_id)
    ok, replayed = mcp(fx, 'wait', {'task_id': task_id, 'timeout_seconds': 5})
    assert ok and replayed['status'] == 'succeeded', replayed
    replayed_output, = replayed['result']['image_items']
    replayed_history, = replayed['result']['history_record']['outputs']
    assert replayed_output['asset_id'] == replayed_history['asset_id'] == output['asset_id']
    assert {key: replayed_output.get(key) for key in expected} == expected
    assert {key: replayed_history.get(key) for key in expected} == expected
    assert len(posts) == 1, 'replayed metadata must not resubmit generation'


def test_latest_settings_change_after_approval_before_first_post(fx, spec_wire_capture, operation_results, monkeypatch):
    seed_image_spec_canvas(fx, resolution='2k', quality='high')
    entered, release = threading.Event(), threading.Event()
    original = api_project_library.project_image_references

    def pause_worker(project, asset_ids):
        entered.set()
        assert release.wait(timeout=10), 'blocked task remained paused'
        return original(project, asset_ids)

    monkeypatch.setattr(api_project_library, 'project_image_references', pause_worker)
    event = pending(fx, 'trigger', node_id='b')
    try:
        confirm(fx, event)
        receipt = operation_results.get(timeout=5)
        assert entered.wait(timeout=5), 'confirmed task did not reach provider preparation'
        assert spec_wire_capture[0].empty()
        seed_image_spec_canvas(fx, resolution='4k', quality='medium')
    finally:
        release.set()
    final = wait_task(fx, receipt['task_id'])
    assert spec_wire_capture[0].empty(), (final, spec_wire_capture[0].get_nowait())
    assert final['status'] in ('failed', 'cancelled'), final
    assert re.search(r'CONFIRM_STALE|PREFLIGHT_STALE', json.dumps(final)), final
