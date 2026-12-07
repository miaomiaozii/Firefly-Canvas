"""#629: settled video failures through the Browser and approved Agent routes."""

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

import main
from app import core
from app.routers import api_agent_nodes, api_agent_tools, api_project_library
from app.services import agent_video, generation
from app.services.agent_host import AgentSession, agent_host_manager as host
from app.services.agent_video_quota import AgentVideoQuota
from firefly_projects import ProjectStore


ORIGIN = 'http://localhost'
PROMPT = 'A synthetic paper lantern drifts across the screen.'
KEY = 'qa629key'
SECRET_URL = 'https://diagnostic.invalid/api?access=fixture629'
LABELLED_SECRET = 'qa629密钥'
OPAQUE_TOKEN = 'qa629opaquexxxxx123456789'
TOS = 'The request is prohibited due to a violation of provider Terms Of Service.'
SOON_MODEL = 'openrouter/google/veo-3.1'
SOON_SUBMIT = 'https://api.soonstudio.ai/openrouter/v1/videos'
BROWSER_MODEL = 'fixture-video-629'
BROWSER_HOST = 'https://video-629.invalid'
BROWSER_SUBMIT = BROWSER_HOST + '/v1/videos/generations'
WAIT = 10
FETCH_HEADERS = {'Sec-Fetch-Site': 'same-origin', 'Sec-Fetch-Mode': 'same-origin', 'Sec-Fetch-Dest': 'empty'}


def _video629_ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


class VideoCase:
    def __init__(self, monkeypatch, tmp_path, surface, reply):
        self.surface = surface
        self.monkeypatch = monkeypatch
        self.root = tmp_path / 'projects'
        self.calls = []
        self.verified_posts = 0
        self.reply = reply

        def forbid_http(*_args, **_kwargs):
            pytest.fail('A real HTTP transport was used')

        monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbid_http)
        monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbid_http)
        monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
        monkeypatch.setattr(generation, '_create_upstream_async_client', self.transport)
        for attr in ('CANVAS_TASKS', 'PROJECT_VIDEO_GENERATION_FUTURES', 'PROJECT_VIDEO_GENERATION_ORPHANS'):
            obj = {}
            for module in (main, core, api_project_library):
                monkeypatch.setattr(module, attr, obj)
        for attr in ('_MANUAL_VIDEO_POLLS', '_VIDEO_RESUME_WORKERS', '_VIDEO_LIVE_WORKERS'):
            monkeypatch.setattr(api_project_library, attr, {})
        monkeypatch.setattr(agent_video, '_previews', {})
        monkeypatch.setattr(agent_video, '_reset_gates', {})

        self.agent = surface == 'agent'
        self.provider_id = 'soon' if self.agent else 'video-629'
        self.model = SOON_MODEL if self.agent else BROWSER_MODEL
        provider = {
            'id': self.provider_id, 'name': 'Soon' if self.agent else 'Video 629 fixture',
            'base_url': 'https://api.soonstudio.ai' if self.agent else BROWSER_HOST + '/v1',
            'enabled': True, 'protocol': 'openai', 'video_models': [self.model],
        }
        if not self.agent:
            provider['video_model_capabilities'] = {self.model: {
                'sizes': ['1280x720'], 'aspect_ratios': ['16:9'], 'resolutions': ['720p'],
                'min_duration': 5, 'max_duration': 5,
                'max_image_references': 0, 'max_video_references': 0, 'max_audio_references': 0,
            }}
        monkeypatch.setattr(main, 'load_api_providers', lambda **_: [provider])
        monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: KEY if provider_id == self.provider_id else '')
        self.app = FastAPI()
        for router in (api_project_library.router, api_agent_tools.video_router, api_agent_nodes.router):
            self.app.include_router(router)
        self.open_store()

    def open_store(self):
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)

    def transport(self, *_args, **_kwargs):
        def handle(request):
            call = request.method, str(request.url)
            self.calls.append(call)
            assert self.calls == [('POST', SOON_SUBMIT if self.agent else BROWSER_SUBMIT)]
            assert request.headers['authorization'] == f'Bearer {KEY}'
            if self.agent:
                assert request.headers['x-studio-channel-group'] == 'openrouter'
            body = json.loads(request.content)
            assert body['model'] == ('google/veo-3.1' if self.agent else BROWSER_MODEL)
            assert body['prompt'] == PROMPT
            self.verified_posts += 1
            return self.reply(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False)

    def setup_project(self):
        self.pid = self.store.create_project('Synthetic #629 project')['id']
        self.browser_url = f'/api/project-library/{self.pid}/video-generation-tasks'
        node = {'id': 'video', 'type': 'smart-image', 'created_at': 629, 'prompt': PROMPT}
        if not self.agent:
            self.store.apply_mutations(self.pid, [{'op': 'upsert_node', 'node': node}], base_revision=0)
            return
        node['runSettings'] = {
            'apiKind': 'video', 'videoProvider': 'soon', 'videoModel': SOON_MODEL, 'videoAspect': '9:16',
            'videoDuration': 6, 'videoResolution': '720p', 'videoGenerateAudio': True,
        }
        actor = {
            'id': 'actor', 'type': 'smart-agent', 'agentCli': 'pi',
            'agentHostSettings': {'pi': {'model': '', 'effort': None}},
            'agentHostSessions': {'pi': {'current_branch': 'branch-629', 'extSessionId': '', 'branches': []}},
        }
        self.store.apply_agent_host_mutations(self.pid, [
            {'op': 'upsert_node', 'node': item} for item in (actor, node)
        ], base_revision=0)
        self.events = asyncio.Queue()
        session = AgentSession(project_id=self.pid, node_id='actor', autonomy='autonomous')
        session._current_turn_id = 'turn-629'

        async def get_session(project, actor, **_):
            assert (project, actor) == (self.pid, 'actor')
            return session

        def persist_event(seen_session, event, **_):
            assert seen_session is session
            if event['type'] == 'confirm':
                self.events.put_nowait(event)
            return True

        self.monkeypatch.setattr(host, 'sessions', {f'{self.pid}:actor': session})
        self.monkeypatch.setattr(host, 'get_or_create_session', get_session)
        self.monkeypatch.setattr(host, '_persist_event', persist_event)
        self.agent_headers = {'X-Agent-Project': self.pid}

    async def agent_call(self, client, verb, args):
        response = await client.post(f'/api/projects/{self.pid}/video/{verb}', params={'agent_node_id': 'actor'},
                                     json=args, headers=self.agent_headers)
        return _video629_ok(response)

    async def submit(self, client):
        if self.agent:
            key = (await self.agent_call(client, 'preflight', {'node_id': 'video'}))['preflight_id']
            pending = await self.agent_call(client, 'generate', {'preflight_id': key})
            assert pending['status'] == 'awaiting_confirmation'
            self.task_id = pending['task_id']
            event = await asyncio.wait_for(self.events.get(), WAIT)
            assert event['tool'] == 'video.generate'
            assert not self.calls
            confirm_id = event['confirm_id']
            url = f'/api/projects/{self.pid}/agent-nodes/actor/confirm'
            headers = {**self.agent_headers, **FETCH_HEADERS}
            token = _video629_ok(await client.get(f'{url}/{confirm_id}/token', headers=headers))['decision_token']
            _video629_ok(await client.post(url, headers=headers, json={
                'confirm_id': confirm_id, 'approved': True, 'decision_token': token,
            }))
            await asyncio.wait_for(asyncio.shield(agent_video._previews[key].job), WAIT)
        else:
            response = await client.post(self.browser_url, json={
                'model': self.model, 'provider_id': self.provider_id, 'prompt': PROMPT,
                'routing_mode': 'manual', 'result_node_id': 'video', 'base_revision': 1,
                'n': 1, 'duration': 5, 'media_type': 'video',
            })
            self.task_id = _video629_ok(response, 202)['task_id']
        # The task handle synchronizes settlement without polling upstream or sleeping.
        worker = api_project_library.PROJECT_VIDEO_GENERATION_FUTURES.get(self.task_id)
        if worker is not None:
            await asyncio.wait_for(asyncio.shield(worker), WAIT)

    async def status(self, client, *, recover=False):
        if self.agent:
            return await self.agent_call(client, 'status', {'task_id': self.task_id, 'recover': recover})
        return _video629_ok(await client.get(f'{self.browser_url}/{self.task_id}', params={'recover': int(recover)}))

    def quota_used(self):
        owner = agent_video.Caller(self.pid, 'actor', hosted=True).check(self.store.canvas(self.pid))
        return AgentVideoQuota(self.store._project_directory(self.pid)).status(owner).used

    async def settle(self, *, recover=False):
        for module in (main, core):
            self.monkeypatch.setattr(module, 'GLOBAL_LOOP', asyncio.get_running_loop())
        self.setup_project()
        if self.agent:
            assert self.quota_used() == 0
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=ORIGIN, headers={'Origin': ORIGIN},
        ) as client:
            await self.submit(client)
            live = await self.status(client)
            self.store.close()
            self.open_store()
            api_project_library.CANVAS_TASKS.clear()
            agent_video._previews.clear()
            cold = await self.status(client, recover=recover)
        canvas = self.store.canvas(self.pid)
        node = next(item for item in canvas['nodes'] if item['id'] == 'video')
        assert not node.get('pendingTasks')
        assert not self.store.list_media(self.pid)
        assert self.calls == [('POST', SOON_SUBMIT if self.agent else BROWSER_SUBMIT)]
        assert self.verified_posts == 1
        records = [row for row in canvas['history'] if row.get('task_id') == self.task_id]
        assert len(records) == 1
        if self.agent:
            assert self.quota_used() == 1
        assert live['task_id'] == cold['task_id'] == self.task_id
        assert live['status'] == cold['status'] == records[0]['status'] == 'failed'
        return live, cold, records[0]


def _settle(monkeypatch, tmp_path, surface, reply, *, recover=False):
    case = VideoCase(monkeypatch, tmp_path, surface, reply)
    try:
        return asyncio.run(case.settle(recover=recover))
    finally:
        case.store.close()


def _assert_structured_reason(live, cold, record, *, code, expected, ignored=()):
    live_record = live['result']['history_record']
    cold_record = cold['result']['history_record']
    assert live['result']['history_recorded'] is cold['result']['history_recorded'] is True
    assert live_record == cold_record
    failure = live_record.get('failure')
    assert failure is not None, f'#629 structured {code} missing from settled history: {live_record.get("error")!r}'
    assert failure['code'] == code
    assert failure['message'].strip() and failure['hint'].strip()
    assert cold_record['failure'] == record['failure'] == failure
    assert cold['history_record']['failure'] == failure
    for body in (live, cold, record):
        serialized = json.dumps(body, ensure_ascii=False)
        for private in (KEY, SECRET_URL, LABELLED_SECRET, OPAQUE_TOKEN, *ignored):
            assert private not in serialized
        assert expected in body['error']
    assert live['error'] == cold['error'] == live_record['error'] == cold_record['error'] == record['error']
    return failure


@pytest.mark.parametrize('surface', ['browser', 'agent'])
def test_definite_403_tos_preserves_shared_sanitized_reason(monkeypatch, tmp_path, surface):
    tail = 'diagnostic tail 629'
    payload = {
        'error': {'message': (
            f'{TOS} 诊断保留。 {KEY} api_key={LABELLED_SECRET}; {SECRET_URL} {OPAQUE_TOKEN} '
            + '测' * 510 + tail
        )},
        'fail_reason': 'noncanonical reason 629',
        'message': 'lower priority message 629',
        'detail': 'lower priority detail 629',
    }
    live, cold, record = _settle(
        monkeypatch, tmp_path, surface, lambda _: httpx.Response(403, json=payload), recover=True,
    )
    failure = _assert_structured_reason(
        live, cold, record, code='CONTENT_REJECTED', expected=TOS,
        ignored=(payload['fail_reason'], payload['message'], payload['detail'], tail),
    )
    assert '诊断保留。' in record['error']
    hint = failure['hint'].lower()
    assert any(term in hint for term in ('账号', '账户', '渠道', '通道', 'account', 'channel'))
    assert any(term in hint for term in ('服务商', '供应商', '提供商', 'provider'))
    assert record['error'].count('测') <= 500
    assert live['status_code'] == 403
    for item in (live, cold, record):
        _assert_no_recovery(item)
        if surface == 'agent':
            assert item['status_code'] == 403 and item['code'] == 'agent_video_submit_rejected'
            assert '没有自动重新提交' in item['error']

AGENT_REJECTED = 'Soon 明确拒绝了视频提交；没有自动重新提交。'
AGENT_UNKNOWN = '视频任务结果未知，服务商可能已扣费，未自动重新提交。'
BROWSER_UNKNOWN = '无法确认上游是否已接收视频任务，可能已扣费；系统不会自动重发，请先核对服务商任务。'
PROVIDER_TASK = 'synthetic-task-629'


def _assert_no_recovery(item):
    assert not item.get('submission_unknown')
    assert not item.get('can_recover') and not item.get('bound_video_poll')
    assert not item.get('video_poll')
    assert '可能已扣费' not in item['error']


def _assert_unknown_policy(items, *, error=None, bound=False):
    for item in items:
        assert item['code'] == 'video_submission_unknown'
        assert item['status_code'] == 502
        assert item['submission_unknown'] is True
        assert item['can_recover'] is item['bound_video_poll'] is bound
        if error is not None:
            assert item['error'] == error
        else:
            assert '可能已扣费' in item['error']
            assert '未自动重新提交' in item['error']


@pytest.mark.parametrize('surface', ['browser', 'agent'])
@pytest.mark.parametrize(('status', 'code', 'field', 'diagnostic'), [
    (400, 'INVALID_PARAMS', 'error', 'Duration must be an integer.'),
    (401, 'INVALID_API_KEY', 'message', 'Authentication rejected by upstream.'),
    (402, 'QUOTA_EXHAUSTED', 'detail', 'Prepaid balance exhausted.'),
], ids=['400-params', '401-key', '402-quota'])
def test_submit_4xx_status_classification(monkeypatch, tmp_path, surface, status, code, field, diagnostic):
    payload = {field: {'message': diagnostic} if field == 'error' else diagnostic}
    if field != 'detail':
        payload['detail'] = 'unselected diagnostic 629'
    items = _settle(monkeypatch, tmp_path, surface, lambda _: httpx.Response(status, json=payload), recover=True)
    _assert_structured_reason(
        *items, code=code, expected=diagnostic, ignored=('unselected diagnostic 629',),
    )
    if surface == 'agent' and status == 402:
        # Soon did not previously treat 402 as proof of non-acceptance; quota advice cannot change that.
        _assert_unknown_policy(items)
        assert all('video_poll' not in item for item in items)
    else:
        assert items[0]['status_code'] == status
        for item in items:
            _assert_no_recovery(item)
            if surface == 'agent':
                assert item['status_code'] == status and item['code'] == 'agent_video_submit_rejected'
                assert '没有自动重新提交' in item['error']


def _assert_no_new_failure(live, cold, record):
    live_record = live['result']['history_record']
    assert live_record == cold['result']['history_record'] == cold['history_record']
    for item in (live, cold, record, live_record):
        assert not item.get('failure')
        assert KEY not in json.dumps(item, ensure_ascii=False)
    assert live['error'] == cold['error'] == record['error'] == live_record['error']


@pytest.mark.parametrize('surface', ['browser', 'agent'])
@pytest.mark.parametrize('case', [
    '408', '425', '429', '503-tos', 'malformed', 'read-timeout', '403-with-acceptance',
])
def test_legacy_submit_outcome_does_not_become_structured_rejection(monkeypatch, tmp_path, surface, case):
    agent = surface == 'agent'
    accepted = case == '403-with-acceptance'
    status = (403 if accepted else (403 if agent else 404) if case == 'malformed'
              else int(case.partition('-')[0]) if case != 'read-timeout' else None)

    def reply(request):
        if case == 'read-timeout':
            raise httpx.ReadTimeout(f'synthetic timeout containing {KEY}', request=request)
        if case == 'malformed':
            return httpx.Response(status, text='{"error":')
        payload = {'error': {'message': TOS}}
        if accepted:
            payload.update(id=PROVIDER_TASK, status='queued')
        return httpx.Response(status, json=payload)

    # The bound Agent case must not poll automatically, but intentionally supports explicit recovery.
    live, cold, record = items = _settle(
        monkeypatch, tmp_path, surface, reply, recover=not (agent and accepted),
    )
    _assert_no_new_failure(*items)

    if agent and case == '429':
        for item in items:
            assert item['status_code'] == 429
            assert item['code'] == 'agent_video_submit_rejected'
            assert item['error'] == AGENT_REJECTED
            _assert_no_recovery(item)
    elif not agent and (case in ('425', '429') or accepted):
        assert live['status_code'] == status and 'status_code' not in cold and 'status_code' not in record
        for item in items:
            assert 'code' not in item and 'submission_unknown' not in item
            assert item['error'] == f'上游视频接口错误：{TOS}'
            _assert_no_recovery(item)
    elif agent:
        intro = ('Soon 返回了相互矛盾的提交状态，未开始查询。' if accepted else
                 'Soon 视频提交连接异常。' if case == 'read-timeout' else
                 'Soon 未返回可核验的原视频任务回执。')
        _assert_unknown_policy(items, error=f'{intro} {AGENT_UNKNOWN}', bound=accepted)
    else:
        diagnostic = '{"error":' if case == 'malformed' else TOS
        error = BROWSER_UNKNOWN if case == 'read-timeout' else (
            f'{BROWSER_UNKNOWN} 上游响应（HTTP {status}）：{diagnostic}'
        )
        _assert_unknown_policy(items, error=error)

    if agent and accepted:
        assert record['video_poll']['provider_task']['task_id'] == PROVIDER_TASK
        for public in (live, cold):
            serialized = json.dumps(public, ensure_ascii=False)
            assert PROVIDER_TASK not in serialized and '"video_poll":' not in serialized
    else:
        assert 'video_poll' not in record

