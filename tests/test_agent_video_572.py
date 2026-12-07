"""#572 server contract with a private project store and a synthetic Soon transport."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image, PngImagePlugin

import main
from app import core
from app.routers import api_agent_nodes, api_agent_tools, api_mcp, api_project_library
from app.services import generation
from app.services.agent_host import AgentSession, agent_host_manager as host
from firefly_projects import ProjectStore


MODEL = 'openrouter/google/veo-3.1'
SUBMIT = 'https://api.soonstudio.ai/openrouter/v1/videos'
PROVIDER_TASK = 'synthetic-task-572'
ORIGIN = 'http://localhost'
MCP_SESSION = 'external-572'
PROMPT = 'A paper lantern drifts across the screen.'
WAIT = 10
VIDEO_SETTINGS = {
    'apiKind': 'video', 'videoProvider': 'soon', 'videoModel': MODEL, 'videoAspect': '9:16',
    'videoDuration': 6, 'videoResolution': '720p', 'videoGenerateAudio': True,
}
FETCH_HEADERS = {'Sec-Fetch-Site': 'same-origin', 'Sec-Fetch-Mode': 'same-origin', 'Sec-Fetch-Dest': 'empty'}


def _video572_box(kind, payload):
    return (len(payload) + 8).to_bytes(4, 'big') + kind + payload


VIDEO = (_video572_box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2avc1mp41')
         + _video572_box(b'moov', _video572_box(b'trak', _video572_box(b'mdia', _video572_box(b'hdlr', b'\0' * 8 + b'vide' + b'\0' * 4))))
         + _video572_box(b'mdat', b'\0'))


def _video572_png(color):
    buffer = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text('private', 'not part of the approved first frame')
    Image.new('RGB', (8, 8), color).save(buffer, 'PNG', pnginfo=metadata)
    return buffer.getvalue()


@pytest.fixture
def video572(tmp_path, monkeypatch):
    from app.services import agent_video
    from app.services.agent_video_quota import AgentVideoQuota

    def forbid_egress(*_args, **_kwargs):
        pytest.fail('Unexpected use of a real HTTP transport')

    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbid_egress)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbid_egress)
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    output = tmp_path / 'output'
    output.mkdir()
    monkeypatch.setattr(main, 'OUTPUT_OUTPUT_DIR', output)
    monkeypatch.setattr(agent_video, '_previews', {})
    monkeypatch.setattr(agent_video, '_reset_gates', {})
    monkeypatch.setattr(api_project_library, 'CANVAS_TASKS', {})
    monkeypatch.setattr(api_project_library, 'PROJECT_VIDEO_GENERATION_FUTURES', {})
    monkeypatch.setattr(api_project_library, '_MANUAL_VIDEO_POLLS', {})
    monkeypatch.setattr(api_project_library, '_VIDEO_RESUME_WORKERS', {})
    for module in (main, core):
        monkeypatch.setattr(module, 'CANVAS_TASKS', api_project_library.CANVAS_TASKS)
        monkeypatch.setattr(module, 'PROJECT_VIDEO_GENERATION_FUTURES', api_project_library.PROJECT_VIDEO_GENERATION_FUTURES)
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    provider = {'id': 'soon', 'name': 'Soon', 'enabled': True, 'protocol': 'openai',
                'base_url': 'https://api.soonstudio.ai', 'video_models': [MODEL]}
    upstream = SimpleNamespace(key='synthetic-key-572', calls=[], handle=None)
    monkeypatch.setattr(main, 'load_api_providers', lambda **_: [provider])
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: upstream.key if provider_id == 'soon' else '')

    def handle(request):
        upstream.calls.append(request)
        if upstream.handle is None:
            pytest.fail(f'Unexpected provider request: {request.method} {request.url}')
        return upstream.handle(request)

    monkeypatch.setattr(generation, '_create_upstream_async_client',
                        lambda _url, **_: httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False))

    pid = store.create_project('572 fixture')['id']
    other = store.create_project('572 other')['id']
    first = store.import_media(pid, _video572_png('#336699'), 'first.png', 'image/png')['asset_id']
    alternate = store.import_media(pid, _video572_png('#cc9933'), 'alternate.png', 'image/png')['asset_id']
    foreign = store.import_media(other, _video572_png('#eecc77'), 'foreign.png', 'image/png')['asset_id']
    actors = [{'id': name, 'type': 'smart-agent', 'agentCli': 'pi',
               'agentHostSettings': {'pi': {'model': '', 'effort': None}},
               'agentHostSessions': {'pi': {'current_branch': 'branch-572', 'extSessionId': '', 'branches': []}}}
              for name in ('actor', 'second')]
    external = {'id': 'external', 'type': 'smart-agent', 'mcp_session': MCP_SESSION}
    target = {'id': 'video', 'type': 'smart-image', 'created_at': 572, 'prompt': PROMPT, 'runSettings': VIDEO_SETTINGS}

    def mutate(*ops, project=pid):
        return store.apply_agent_host_mutations(project, list(ops), base_revision=store.canvas(project)['revision'])

    def nodes(*items, project=pid):
        return mutate(*({'op': 'upsert_node', 'node': item} for item in items), project=project)

    nodes(*actors, external, target)
    nodes(actors[0], target, project=other)
    events = asyncio.Queue()
    journal = []
    session = AgentSession(project_id=pid, node_id='actor', autonomy='autonomous')
    session._current_turn_id = 'turn-572'
    monkeypatch.setattr(host, 'sessions', {f'{pid}:actor': session})

    async def synthetic_host(project, actor, **_):
        assert (project, actor) == (pid, 'actor')
        return session

    state = SimpleNamespace(reject_resolution=False)

    def persist_event(seen_session, event, **_):
        assert seen_session is session
        if state.reject_resolution and event['type'] == 'confirm_resolved' and event.get('approved'):
            return False
        journal.append(event)
        if event['type'] == 'confirm':
            events.put_nowait(event)
        return True

    monkeypatch.setattr(host, 'get_or_create_session', synthetic_host)
    monkeypatch.setattr(host, '_persist_event', persist_event)

    app = FastAPI()
    for router in (api_agent_tools.video_router, api_agent_nodes.router, api_mcp.router):
        app.include_router(router)
    result = SimpleNamespace(app=app, store=store, pid=pid, other=other, actor=actors[0], target=target,
                             mutate=mutate, nodes=nodes, first=first, alternate=alternate, foreign=foreign,
                             upstream=upstream, journal=journal, events=events, session=session, state=state,
                             service=agent_video, quota_class=AgentVideoQuota)
    try:
        yield result
    finally:
        store.close()


def _video572_client(video572):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=video572.app), base_url=ORIGIN, headers={'Origin': ORIGIN})


async def _rest(client, video572, verb, args, *, actor='actor', project=None, project_header=None):
    project = project or video572.pid
    return await client.post(f'/api/projects/{project}/video/{verb}', params={'agent_node_id': actor},
                             json=args, headers={'X-Agent-Project': project if project_header is None else project_header})


async def _mcp(client, video572, verb, args, *, actor='external', sid=MCP_SESSION, params=None, headers=None):
    context = {'project': video572.pid, 'node': actor, 'caller': 'external'}
    context.update(params or {})
    request_headers = {} if sid is None else {'Mcp-Session-Id': sid}
    request_headers.update(headers or {})
    result = await client.post('/api/mcp', params=context, headers=request_headers,
                               json={'jsonrpc': '2.0', 'id': 572, 'method': 'tools/call',
                                     'params': {'name': f'video.{verb}', 'arguments': args}})
    payload = _video572_ok(result)['result']
    if payload['isError']:
        return False, payload['structuredContent']
    return True, json.loads(payload['content'][0]['text'])


def _video572_ok(response):
    assert response.is_success, response.text
    return response.json()


def _error(response, status, code=None):
    assert response.status_code == status, response.text
    if code is not None:
        assert response.json()['detail']['code'] == code


def _video572_quota(video572):
    session = video572.service.Caller(video572.pid, 'actor', hosted=True).check(video572.store.canvas(video572.pid))
    return video572.quota_class(video572.store._project_directory(video572.pid)), session


def _confirm_url(video572, actor='actor'):
    return f'/api/projects/{video572.pid}/agent-nodes/{actor}/confirm'


async def _token(client, video572, confirm, *, actor='actor', fetch=True):
    headers = {'X-Agent-Project': video572.pid, **(FETCH_HEADERS if fetch else {})}
    return await client.get(f'{_confirm_url(video572, actor)}/{confirm}/token', headers=headers)


async def _decide(client, video572, confirm, token, *, approved=True, fetch=True, actor='actor'):
    headers = {'X-Agent-Project': video572.pid, **(FETCH_HEADERS if fetch else {})}
    return await client.post(_confirm_url(video572, actor), headers=headers,
                             json={'confirm_id': confirm, 'approved': approved, 'decision_token': token})


def _video572_assert_public(payload, *private_values):
    text = json.dumps(payload, ensure_ascii=False)
    for value in (PROVIDER_TASK, SUBMIT, 'data:image/', *private_values):
        assert value not in text, value
    for key in ('decision_token', 'agent_video_owner', 'request_payload', 'provider_task',
                'video_poll', 'adapter_url', 'fingerprint', 'binding'):
        assert f'{json.dumps(key)}:' not in text, key


async def _awaiting(client, video572, **args):
    preflight = _video572_ok(await _rest(client, video572, 'preflight', {'node_id': 'video', **args}))
    key = preflight['preflight_id']
    task = _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': key}))
    assert task['status'] == 'awaiting_confirmation'
    event = await asyncio.wait_for(video572.events.get(), WAIT)
    assert event['tool'] == 'video.generate'
    return preflight, task['task_id'], event


async def _join(video572, key, task_id):
    # API responses do not wait for registration or the worker; these handles are only synchronization points.
    await asyncio.wait_for(asyncio.shield(video572.service._previews[key].job), WAIT)
    worker = api_project_library.PROJECT_VIDEO_GENERATION_FUTURES.get(task_id)
    if worker is not None:
        await asyncio.wait_for(asyncio.shield(worker), WAIT)


def test_video572_direct_surface_routes_to_project_scope_guard():
    app = FastAPI()
    if router := getattr(api_agent_tools, 'video_router', None):
        app.include_router(router)

    async def scenario():
        async with _video572_client(SimpleNamespace(app=app)) as client:
            response = await client.post('/api/projects/fixture-572/video/preflight', json={'node_id': 'video'},
                                         headers={'X-Agent-Project': 'wrong-project-572'})
            _error(response, 403, 'PROJECT_MISMATCH')

    asyncio.run(scenario())


def test_direct_tools_require_the_saved_project_actor_and_mcp_binding(video572):
    async def scenario():
        async with _video572_client(video572) as client:
            args = {'node_id': 'video'}
            initial = video572.store.canvas(video572.pid)
            _error(await _rest(client, video572, 'preflight', args, project_header=video572.other), 403, 'PROJECT_MISMATCH')
            _error(await _rest(client, video572, 'preflight', args, actor='missing'), 404, 'AGENT_NOT_FOUND')
            _error(await _rest(client, video572, 'preflight', args, actor='external'), 403, 'PROJECT_MISMATCH')
            hosted = _video572_ok(await _rest(client, video572, 'preflight', args))
            for kwargs in ({'actor': 'second'}, {'project': video572.other}):
                _error(await _rest(client, video572, 'generate', {'preflight_id': hosted['preflight_id']}, **kwargs),
                       409, 'PREFLIGHT_STALE')
            for kwargs in ({'sid': None}, {'sid': 'different'}, {'actor': 'actor'},
                           {'params': {'project': ''}}, {'params': {'turn_id': 'forged-turn'}},
                           {'headers': {'X-Agent-Project': video572.other}}):
                ok, error = await _mcp(client, video572, 'preflight', args, **kwargs)
                assert not ok, error
            ok, external = await _mcp(client, video572, 'preflight', args)
            assert ok, external
            assert external['video'] == hosted['video']
            _error(await _rest(client, video572, 'generate', {'preflight_id': external['preflight_id']}), 409, 'PREFLIGHT_STALE')
            assert video572.store.canvas(video572.pid) == initial
            assert not video572.journal and not video572.upstream.calls

    asyncio.run(scenario())


@pytest.mark.parametrize('attachment', [
    {'kind': 'video', 'url': 'https://input.invalid/video.mp4'},
    {'kind': 'audio', 'url': 'https://input.invalid/audio.wav'},
    {'kind': 'image', 'url': 'https://input.invalid/frame.png'},
    {'kind': 'image', 'role': 'last_frame'},
    {'kind': 'image', 'role': 'reference_image'},
])
def test_unsupported_typed_draft_attachments_cannot_be_hidden_by_frame_selection(video572, attachment, monkeypatch):
    async def scenario():
        saved = {'asset_id': video572.first, **attachment} if 'url' not in attachment else attachment
        if 'url' in saved:
            # ProjectStore refuses external media writes; model a legacy/corrupt saved snapshot at the read boundary.
            original_canvas = video572.store.canvas

            def canvas(project):
                result = original_canvas(project)
                if project == video572.pid:
                    next(n for n in result['nodes'] if n['id'] == 'video')['promptDraftAttachments'] = [saved]
                return result

            monkeypatch.setattr(video572.store, 'canvas', canvas)
        else:
            video572.nodes({**video572.target, 'promptDraftAttachments': [saved]})
        async with _video572_client(video572) as client:
            for frame in ({}, {'first_frame_asset_id': video572.first}):
                _error(await _rest(client, video572, 'preflight', {'node_id': 'video', **frame}), 400)
        assert not video572.upstream.calls

    asyncio.run(scenario())


def test_owned_first_frame_exclusion_follows_asset_identity_across_aliases(video572):
    async def scenario():
        async with _video572_client(video572) as client:
            args = {'node_id': 'video'}
            _error(await _rest(client, video572, 'preflight', {**args, 'first_frame_asset_id': video572.foreign}), 400)
            _error(await _rest(client, video572, 'preflight', {**args, 'first_frame_asset_id': 'https://input.invalid/image'}), 400)
            video572.nodes(*({'id': alias, 'type': 'smart-image', 'images': [{'asset_id': video572.first}]}
                       for alias in ('alias-one', 'alias-two')))
            video572.mutate(*({'op': 'upsert_edge', 'edge': {'id': alias, 'from': alias, 'to': 'video', 'kind': 'input'}}
                        for alias in ('alias-one', 'alias-two')))
            _error(await _rest(client, video572, 'preflight', args), 400)
            video572.nodes({**video572.target, 'blockedInputRefs': ['alias-one|0']})
            assert _video572_ok(await _rest(client, video572, 'preflight', args))['video']['input_mode'] == 'text'
            video572.nodes({**video572.target, 'blockedInputRefs': ['alias-one|0'],
                      'promptDraftAttachments': [{'kind': 'image', 'asset_id': video572.alternate}]})
            _error(await _rest(client, video572, 'preflight', {**args, 'first_frame_asset_id': video572.first}), 400)
            frame = _video572_ok(await _rest(client, video572, 'preflight', {**args, 'first_frame_asset_id': video572.alternate}))['video']
            assert frame['input_mode'] == 'first_frame'
            assert frame['references'] == [{'name': 'alternate.png', 'role': 'first_frame'}]
            assert not video572.upstream.calls

    asyncio.run(scenario())


def test_video572_elapsed_preflight_and_forged_generate_args_are_inert(video572, monkeypatch):
    async def scenario():
        now = 999.0
        monkeypatch.setattr(video572.service, 'time', SimpleNamespace(monotonic=lambda: now))
        async with _video572_client(video572) as client:
            result = _video572_ok(await _rest(client, video572, 'preflight', {'node_id': 'video'}))
            key = result['preflight_id']
            _error(await _rest(client, video572, 'generate', {'preflight_id': key, 'approved': True}), 400)
            _error(await _rest(client, video572, 'generate', {'preflight_id': 'a' * 32}), 409, 'PREFLIGHT_STALE')
            now += video572.service._TTL + 1
            _error(await _rest(client, video572, 'generate', {'preflight_id': key}), 409, 'PREFLIGHT_STALE')
            ledger, session_id = _video572_quota(video572)
            assert ledger.status(session_id).used == 0
            assert not video572.journal and not video572.upstream.calls
            assert api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), 'project_vid_' + key) is None

    asyncio.run(scenario())


def test_cancel_before_human_approval_invalidates_token_and_preflight_replay(video572):
    async def scenario():
        async with _video572_client(video572) as client:
            preview, task_id, event = await _awaiting(client, video572)
            confirm = event['confirm_id']
            _error(await _token(client, video572, confirm, fetch=False), 403, 'CONFIRM_BROWSER_REQUIRED')
            _error(await _token(client, video572, confirm, actor='second'), 409, 'CONFIRM_STALE')
            response = await _token(client, video572, confirm)
            assert response.headers['Cache-Control'] == 'no-store'
            token = _video572_ok(response)['decision_token']
            _error(await _decide(client, video572, confirm, token, fetch=False), 403, 'CONFIRM_BROWSER_REQUIRED')
            _error(await _decide(client, video572, confirm, 'wrong-token'), 403, 'CONFIRM_TOKEN_INVALID')
            for verb in ('status', 'cancel'):
                assert (await _rest(client, video572, verb, {'task_id': task_id}, actor='second')).status_code in (403, 404)
            stopped = _video572_ok(await _rest(client, video572, 'cancel', {'task_id': task_id}))
            assert (stopped['status'], stopped['reason']) == ('not_submitted', 'stopped')
            _error(await _decide(client, video572, confirm, token), 409, 'CONFIRM_STALE')
            replay = _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': preview['preflight_id']}))
            assert replay == {'task_id': task_id, 'status': 'not_submitted'}
            assert not video572.upstream.calls and video572.events.empty()
            assert api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id) is None
            ledger, session_id = _video572_quota(video572)
            assert ledger.status(session_id).used == 0

    asyncio.run(scenario())


@pytest.mark.parametrize('change', ['prompt', 'replacement', 'branch', 'credential', 'journal'])
def test_stale_or_unjournalled_human_approval_cannot_dispatch(video572, change):
    async def scenario():
        async with _video572_client(video572) as client:
            preview, task_id, event = await _awaiting(client, video572)
            confirm = event['confirm_id']
            token = _video572_ok(await _token(client, video572, confirm))['decision_token']
            if change == 'prompt':
                video572.nodes({**video572.target, 'prompt': 'Different saved prompt'})
            elif change == 'replacement':
                replacement = {**video572.target, 'created_at': video572.target['created_at'] + 1}
                video572.mutate({'op': 'remove_node', 'node_id': 'video'}, {'op': 'upsert_node', 'node': replacement})
                saved = next(node for node in video572.store.canvas(video572.pid)['nodes'] if node['id'] == 'video')
                assert saved['created_at'] == replacement['created_at']
                assert saved['prompt'] == PROMPT and saved['runSettings'] == VIDEO_SETTINGS
            elif change == 'branch':
                binding = {**video572.actor['agentHostSessions']['pi'], 'current_branch': 'other-branch-572'}
                video572.nodes({**video572.actor, 'agentHostSessions': {'pi': binding}})
            elif change == 'credential':
                video572.upstream.key = 'other-key-572'
            else:
                video572.state.reject_resolution = True
            response = await _decide(client, video572, confirm, token)
            assert not response.is_success, response.text
            _error(await _token(client, video572, confirm), 409, 'CONFIRM_STALE')
            if change in ('prompt', 'replacement'):
                video572.nodes(video572.target)
            elif change == 'branch':
                video572.nodes(video572.actor)
            elif change == 'credential':
                video572.upstream.key = 'synthetic-key-572'
            else:
                video572.state.reject_resolution = False
            _error(await _decide(client, video572, confirm, token), 409, 'CONFIRM_STALE')
            key = preview['preflight_id']
            await _join(video572, key, task_id)
            status = _video572_ok(await _rest(client, video572, 'status', {'task_id': task_id}))
            assert status['status'] == 'not_submitted'
            replay = _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': key}))
            assert replay == {'task_id': task_id, 'status': 'not_submitted'}
            assert not video572.upstream.calls and video572.events.empty()
            assert api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id) is None
            ledger, session_id = _video572_quota(video572)
            assert ledger.status(session_id).used == 0

    asyncio.run(scenario())


def test_video572_saved_settings_change_after_registration_cannot_spend_or_submit(video572, monkeypatch):
    async def scenario():
        entered_worker, resume_worker = asyncio.Event(), asyncio.Event()
        original = generation.execute_canvas_video

        async def pause_before_submit(*args, **kwargs):
            entered_worker.set()
            await resume_worker.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(generation, 'execute_canvas_video', pause_before_submit)
        async with _video572_client(video572) as client:
            preview, task_id, event = await _awaiting(client, video572)
            ledger, session_id = _video572_quota(video572)
            quota_before = ledger.status(session_id)
            confirm = event['confirm_id']
            token = _video572_ok(await _token(client, video572, confirm))['decision_token']
            _video572_ok(await _decide(client, video572, confirm, token))
            try:
                await asyncio.wait_for(entered_worker.wait(), WAIT)
                assert any(e['type'] == 'confirm_resolved' and e.get('approved') for e in video572.journal)
                prior = api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id)
                assert prior is not None and not prior.get('provider_task')
                video572.nodes({**video572.target, 'runSettings': {**VIDEO_SETTINGS, 'videoDuration': 8}})
                revised = _video572_ok(await _rest(client, video572, 'preflight', {'node_id': 'video'}))
                assert (preview['video']['duration'], revised['video']['duration']) == (6, 8)
            finally:
                resume_worker.set()
            await _join(video572, preview['preflight_id'], task_id)
            status = _video572_ok(await _rest(client, video572, 'status', {'task_id': task_id}))
            assert status['status'] in ('not_submitted', 'failed')
            assert not status.get('submission_unknown') and not status.get('can_recover')
            _error(await _decide(client, video572, confirm, token), 409, 'CONFIRM_STALE')
            replay = _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': preview['preflight_id']}))
            assert replay['task_id'] == task_id
            assert ledger.status(session_id) == quota_before
            assert video572.events.empty() and not video572.upstream.calls

    asyncio.run(scenario())


def test_exact_approved_first_frame_post_is_once_and_receipt_precedes_download(video572):
    async def scenario():
        async with _video572_client(video572) as client:
            preview, task_id, event = await _awaiting(client, video572, first_frame_asset_id=video572.first)
            assert event['params']['video'] == preview['video']
            assert preview['video']['n'] == 1
            key, confirm = preview['preflight_id'], event['confirm_id']
            duplicate = _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': key}))
            assert duplicate == {'task_id': task_id, 'status': 'awaiting_confirmation'}
            assert video572.events.empty() and not video572.upstream.calls

            def upstream(request):
                if request.method == 'POST':
                    assert any(e['type'] == 'confirm_resolved' and e.get('approved') for e in video572.journal)
                    return httpx.Response(200, json={'id': PROVIDER_TASK, 'status': 'completed'})
                cold = api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id)
                assert cold['provider_task']['task_id'] == PROVIDER_TASK
                return httpx.Response(200, content=VIDEO, headers={'Content-Type': 'video/mp4'})

            video572.upstream.handle = upstream
            token = _video572_ok(await _token(client, video572, confirm))['decision_token']
            _video572_ok(await _decide(client, video572, confirm, token))
            await _join(video572, key, task_id)
            calls = video572.upstream.calls
            assert [(r.method, str(r.url)) for r in calls] == [
                ('POST', SUBMIT), ('GET', f'{SUBMIT}/{PROVIDER_TASK}/content?index=0')]
            for request in calls:
                assert request.headers['Authorization'] == 'Bearer synthetic-key-572'
                assert request.headers['x-studio-channel-group'] == 'openrouter'
            body = json.loads(calls[0].content)
            frames = body.pop('frame_images')
            assert body == {'model': 'google/veo-3.1', 'prompt': PROMPT, 'duration': 6, 'generate_audio': True,
                            'aspect_ratio': '9:16', 'resolution': '720p'}
            assert len(frames) == 1
            frame = frames[0]
            assert set(frame) == {'type', 'frame_type', 'image_url'}
            assert (frame['type'], frame['frame_type']) == ('image_url', 'first_frame')
            prefix, encoded = frame['image_url']['url'].split(',', 1)
            assert prefix == 'data:image/png;base64'
            with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as image:
                assert image.convert('RGB').getpixel((0, 0)) == (51, 102, 153)
                assert 'private' not in image.info
            status = _video572_ok(await _rest(client, video572, 'status', {'task_id': task_id}))
            assert status['status'] == 'succeeded'
            ledger, session_id = _video572_quota(video572)
            for public in (preview, event, status):
                _video572_assert_public(public, video572.upstream.key, token, session_id)
            cold = api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id)
            assert cold['status'] == 'succeeded'
            _error(await _decide(client, video572, confirm, token), 409, 'CONFIRM_STALE')
            assert _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': key}))['task_id'] == task_id
            assert len(calls) == 2
            assert ledger.status(session_id).used == 1

    asyncio.run(scenario())


def test_receipt_write_failure_never_polls_and_cold_recovery_is_owner_and_account_bound(video572, monkeypatch):
    async def scenario():
        async with _video572_client(video572) as client:
            preview, task_id, event = await _awaiting(client, video572)

            def fail_attach(*_args, **_kwargs):
                raise OSError('synthetic provider receipt write fault')

            with monkeypatch.context() as patch:
                patch.setattr(video572.store, 'attach_media_generation_provider_task', fail_attach)
                video572.upstream.handle = lambda request: httpx.Response(200, json={'id': PROVIDER_TASK, 'status': 'completed'})
                confirm = event['confirm_id']
                token = _video572_ok(await _token(client, video572, confirm))['decision_token']
                _video572_ok(await _decide(client, video572, confirm, token))
                await _join(video572, preview['preflight_id'], task_id)
            observed = [(r.method, str(r.url)) for r in video572.upstream.calls]
            assert observed == [('POST', SUBMIT)]
            cold = api_project_library.durable_project_video_task(video572.store.canvas(video572.pid), task_id)
            assert cold['status'] == 'failed' and cold['submission_unknown']
            receipt = cold['history_record']['video_poll']
            assert PROVIDER_TASK in json.dumps(receipt), 'Recovery must use a positively persisted receipt'
            status = _video572_ok(await _rest(client, video572, 'status', {'task_id': task_id}))
            assert status['submission_unknown'] and status['can_recover']
            _video572_assert_public(status, video572.upstream.key, token)
            assert len(video572.upstream.calls) == 1
            video572.service._previews.clear()
            api_project_library.CANVAS_TASKS.clear()
            args = {'task_id': task_id, 'recover': True}
            assert (await _rest(client, video572, 'status', args, actor='second')).status_code in (403, 404)
            video572.upstream.key = 'changed-account-572'
            wrong_account = await _rest(client, video572, 'status', args)
            assert not wrong_account.is_success or wrong_account.json()['status'] != 'succeeded'
            blocked_worker = api_project_library._MANUAL_VIDEO_POLLS.get(task_id)
            if blocked_worker is not None:
                await asyncio.wait_for(asyncio.shield(blocked_worker), WAIT)
            assert len(video572.upstream.calls) == 1
            video572.upstream.key = 'synthetic-key-572'

            def recover(request):
                if str(request.url).endswith(f'/{PROVIDER_TASK}'):
                    return httpx.Response(200, json={'id': PROVIDER_TASK, 'status': 'completed',
                                                     'unsigned_urls': ['https://unexpected.invalid/video.mp4']})
                return httpx.Response(200, content=VIDEO, headers={'Content-Type': 'video/mp4'})

            video572.upstream.handle = recover
            _video572_ok(await _rest(client, video572, 'status', args))
            worker = api_project_library._MANUAL_VIDEO_POLLS.get(task_id)
            if worker is not None:
                await asyncio.wait_for(asyncio.shield(worker), WAIT)
            assert [(r.method, str(r.url)) for r in video572.upstream.calls] == [
                *observed, ('GET', f'{SUBMIT}/{PROVIDER_TASK}'), ('GET', f'{SUBMIT}/{PROVIDER_TASK}/content?index=0')]
            assert _video572_ok(await _rest(client, video572, 'status', {'task_id': task_id}))['status'] == 'succeeded'

    asyncio.run(scenario())


def _video572_fill_quota(video572):
    ledger, session_id = _video572_quota(video572)
    quota = ledger.status(session_id)
    for index in range(quota.remaining):
        assert ledger.claim_dispatch(session_id, f'fill-{quota.epoch}-{index}', expected_epoch=quota.epoch).outcome == 'claimed'
    return ledger, session_id, quota.epoch


async def _video572_reset_card(client, video572):
    preview = _video572_ok(await _rest(client, video572, 'preflight', {'node_id': 'video'}))
    args = {'preflight_id': preview['preflight_id']}
    _error(await _rest(client, video572, 'generate', args), 429, 'VIDEO_QUOTA_EXHAUSTED')
    event = await asyncio.wait_for(video572.events.get(), WAIT)
    assert event['tool'] == 'video.quota.reset'
    assert event['params']['video_quota'] == {'used': 50, 'limit': 50}
    _error(await _rest(client, video572, 'generate', args), 429, 'VIDEO_QUOTA_EXHAUSTED')
    assert video572.events.empty() and not video572.upstream.calls
    return event['confirm_id']


def test_video572_quota_reset_rejects_forged_and_expired_human_decisions(video572, monkeypatch):
    async def scenario():
        loop = asyncio.get_running_loop()
        wall_clock = loop.time
        advance = 0
        monkeypatch.setattr(loop, 'time', lambda: wall_clock() + advance)
        ledger, session_id, epoch = _video572_fill_quota(video572)
        async with _video572_client(video572) as client:
            confirm = await _video572_reset_card(client, video572)
            worker, = video572.service._reset_gates.values()
            token = _video572_ok(await _token(client, video572, confirm))['decision_token']
            _error(await _token(client, video572, confirm, fetch=False), 403, 'CONFIRM_BROWSER_REQUIRED')
            _error(await _decide(client, video572, confirm, token, fetch=False), 403, 'CONFIRM_BROWSER_REQUIRED')
            _error(await _decide(client, video572, confirm, token, actor='second'), 409, 'CONFIRM_STALE')
            _error(await _decide(client, video572, confirm, 'forged-token'), 403, 'CONFIRM_TOKEN_INVALID')
            forged_id = video572.service.CONFIRM_PREFIX + 'forged-reset-572'
            _error(await _decide(client, video572, forged_id, token), 409, 'CONFIRM_STALE')
            assert ledger.status(session_id).used == 50

            advance += video572.service._TTL + 1
            await asyncio.wait_for(asyncio.shield(worker), WAIT)
            _error(await _token(client, video572, confirm), 409, 'CONFIRM_STALE')
            _error(await _decide(client, video572, confirm, token), 409, 'CONFIRM_STALE')
            quota = ledger.status(session_id)
            assert (quota.epoch, quota.used) == (epoch, 50)
            assert not any(e.get('approved') for e in video572.journal)
            assert not video572.upstream.calls

    asyncio.run(scenario())


def test_video572_human_reset_does_not_enable_a_video_approval_from_old_epoch(video572):
    async def scenario():
        async with _video572_client(video572) as client:
            preview, task_id, event = await _awaiting(client, video572)
            confirm = event['confirm_id']
            old_token = _video572_ok(await _token(client, video572, confirm))['decision_token']
            ledger, session_id, epoch = _video572_fill_quota(video572)
            reset = await _video572_reset_card(client, video572)
            worker, = video572.service._reset_gates.values()
            token = _video572_ok(await _token(client, video572, reset))['decision_token']
            _video572_ok(await _decide(client, video572, reset, token))
            await asyncio.wait_for(asyncio.shield(worker), WAIT)
            quota = ledger.status(session_id)
            assert quota.epoch == epoch + 1 and quota.used == 0
            _error(await _decide(client, video572, reset, token), 409, 'CONFIRM_STALE')
            rejected = await _decide(client, video572, confirm, old_token)
            assert rejected.status_code in (200, 409), rejected.text
            await _join(video572, preview['preflight_id'], task_id)
            status = _video572_ok(await _rest(client, video572, 'status', {'task_id': task_id}))
            # Epoch may be rechecked at the human gate or at the final claim, but never after a send.
            assert status['status'] in ('not_submitted', 'failed')
            assert not status.get('submission_unknown') and not status.get('can_recover')
            _error(await _decide(client, video572, confirm, old_token), 409, 'CONFIRM_STALE')
            replay = _video572_ok(await _rest(client, video572, 'generate', {'preflight_id': preview['preflight_id']}))
            assert replay['task_id'] == task_id
            assert ledger.status(session_id) == quota
            assert video572.events.empty() and not video572.upstream.calls

    asyncio.run(scenario())


def test_quota_last_slot_is_atomic_and_reset_does_not_replay_old_approvals(tmp_path):
    from app.services.agent_video_quota import AgentVideoQuota

    path = tmp_path / 'private-project'
    path.mkdir()
    ledger = AgentVideoQuota(path)
    session = 'actor-session-572'
    epoch = ledger.status(session).epoch
    for index in range(49):
        assert ledger.claim_dispatch(session, f'approval-{index}', expected_epoch=epoch).outcome == 'claimed'
    together = threading.Barrier(2)

    def finish(index):
        together.wait(WAIT)
        return AgentVideoQuota(path).claim_dispatch(session, f'last-{index}', expected_epoch=epoch).outcome

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(finish, (0, 1))) == ['claimed', 'exhausted']
    restarted = AgentVideoQuota(path)
    assert restarted.status(session).used == 50
    assert restarted.reset(session, expected_epoch=epoch, approval_id='reset-1', actor_id='actor').outcome == 'reset'
    assert restarted.reset(session, expected_epoch=epoch, approval_id='reset-1', actor_id='actor').outcome == 'duplicate'
    fresh_epoch = restarted.status(session).epoch
    assert fresh_epoch != epoch and restarted.status(session).used == 0
    assert restarted.claim_dispatch(session, 'obsolete', expected_epoch=epoch).outcome == 'stale'
    for index in (0, 1):
        assert restarted.claim_dispatch(session, f'last-{index}', expected_epoch=fresh_epoch).outcome != 'claimed'
    assert restarted.claim_dispatch(session, 'fresh', expected_epoch=fresh_epoch).outcome == 'claimed'
    assert AgentVideoQuota(path).status(session).used == 1
