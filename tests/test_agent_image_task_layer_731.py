"""#731: Agent plan image tasks go through the project image task layer.

Only offline MockTransport servers are used; the Agent deadline is shortened instead of waiting 15 minutes.
"""
import asyncio
import base64
import json
import time
import uuid

import httpx
import pytest

import main
from app.services import agents
from tests.test_soon_async_edits_590 import _PROMPT, _PROVIDER, soon_edits_590  # noqa: F401
from tests.test_soon_h3_fal_585 import _H3, h3_fal_585  # noqa: F401
from tests.test_soon_runware_nb3_680 import _NB3, nb3_680  # noqa: F401

_NATIVE = 'gemini-nano-banana-3'
_SAFE_WORDING = ('安全失败', '未扣费', '可以直接重新生成', '可重试', '可以重试', '可按相同参数重试', '稍后重试', '请重试')
_PLAN, _EXECUTION = 'plan-731', 'exec-731'


@pytest.fixture
def agent_731(soon_edits_590):
    h = soon_edits_590
    h.agent_task_ids = []
    yield h
    with main.PROJECT_AGENT_TASKS_LOCK:
        for task_id in h.agent_task_ids:
            main.PROJECT_AGENT_TASKS.pop(task_id, None)
    with main.CANVAS_TASK_LOCK:
        for task_id, task in list(main.CANVAS_TASKS.items()):
            if task.get('project_id') == h.pid:
                main.CANVAS_TASKS.pop(task_id)


def _seed_agent_task(h, *, model, count=1, **params):
    task_id = f'agent-task-731-{uuid.uuid4().hex[:8]}'
    task = {'task_id': task_id, 'plan_id': _PLAN, 'index': 0, 'kind': 'image', 'model_type': 'online-image',
            'count': count, 'prompt': _PROMPT, 'references': [], 'dependencies': [],
            'params': {'provider_id': _PROVIDER, 'model': model, 'size': '1024x1024', 'aspect_ratio': '1:1',
                       'resolution': '1k', 'n': count, **params},
            'result_node_id': f'{task_id}-result'}
    actor = h.store.find_canvas_node(h.pid, 'actor')
    plan = {'plan_id': _PLAN, 'status': 'running', 'tasks': [{**task, 'status': 'queued'}],
            'executions': [{'execution_id': _EXECUTION, 'status': 'running', 'tasks': [{'task_id': task_id}]}]}
    h.store.apply_mutations(h.pid, [
        {'op': 'upsert_node', 'node': {**actor, 'agent_plan': plan}},
        {'op': 'upsert_node', 'node': agents._agent_task_node(task, agent_id='actor', execution_id=_EXECUTION)},
        {'op': 'upsert_node', 'node': agents._agent_result_node(task, agent_id='actor', execution_id=_EXECUTION)},
    ], base_revision=h.store.canvas(h.pid)['revision'])
    h.agent_task_ids.append(task_id)
    return task


def _run_agent_task(h, task, *, timeout=30):
    future = agents._agent_submit_task(task, h.pid, 'actor', _EXECUTION)
    assert future is not None
    future.result(timeout=timeout)
    return _canvas_node(h, task['task_id'])


def _canvas_node(h, node_id):
    with h.reopen() as reader:
        return next(node for node in reader.canvas(h.pid)['nodes'] if node['id'] == node_id)


def _plan_task(h, task_id):
    plan = _canvas_node(h, 'actor')['agent_plan']
    return next(item for item in plan['tasks'] if item['task_id'] == task_id)


def _assert_honest(text):
    assert '可能已扣费' in text, text
    for phrase in _SAFE_WORDING:
        assert phrase not in text, (phrase, text)


def _assert_result_node(h, task, count):
    task_node = _canvas_node(h, task['task_id'])
    assert task_node['status'] == 'succeeded', (task_node.get('error'), task_node.get('result'))
    media = task_node['result']['media']
    assert len(media) == count and all(item['asset_id'] for item in media)
    result_node = _canvas_node(h, task['result_node_id'])
    assert [image['asset_id'] for image in result_node['images']] == [item['asset_id'] for item in media]
    assert not result_node.get('pendingTasks')
    plan_task = _plan_task(h, task['task_id'])
    assert plan_task['status'] == 'succeeded'
    assert [item['asset_id'] for item in plan_task['outputs']] == [item['asset_id'] for item in media]
    return task_node


def test_731_four_8k_images_outliving_the_agent_deadline_keep_every_paid_result(agent_731, monkeypatch):
    h = agent_731
    h.provider.update(image_models=[_NATIVE], image_model_capabilities={})
    monkeypatch.setattr(main, 'PROJECT_AGENT_TASK_TIMEOUT_SECONDS', 1)
    task = _seed_agent_task(h, model=_NATIVE, count=4, resolution='8k')
    seen = {'uncertain': None, 'receipt_before_post': []}

    async def receive(request):
        h.calls.append((request.method, request.url))
        assert request.method == 'POST' and request.url.path.endswith(':generateContent'), request.url
        h.posts.append(request)
        with h.reopen() as reader:
            result = next(node for node in reader.canvas(h.pid)['nodes'] if node['id'] == task['result_node_id'])
        seen['receipt_before_post'].append([item.get('provider_task') for item in result.get('pendingTasks') or []])
        # Stand-in for a paid 8K request that is still in flight when the Agent deadline passes.
        deadline = time.monotonic() + 10
        while seen['uncertain'] is None and time.monotonic() < deadline:
            node = _canvas_node(h, task['task_id'])
            if node['status'] != 'running':
                seen['uncertain'] = node
                break
            await asyncio.sleep(0.02)
        data = base64.b64encode(h.output).decode('ascii')
        return httpx.Response(200, json={'candidates': [{'content': {'role': 'model', 'parts': [
            {'inlineData': {'mimeType': 'image/png', 'data': data}}]}, 'finishReason': 'STOP'}]})

    h.receive = receive
    task_node = _run_agent_task(h, task)

    waiting = seen['uncertain']
    assert waiting is not None and waiting['status'] == 'uncertain', (waiting, task_node.get('error'))
    _assert_honest(waiting['error'])
    assert len(h.posts) == 4, 'the deadline must neither cancel nor resend paid requests'
    assert seen['receipt_before_post'][0] and seen['receipt_before_post'][0][0], 'receipt must be durable before POST'
    _assert_result_node(h, task, 4)
    assert task_node['result']['image_task_id']
    with h.reopen() as reader:
        history = [item for item in reader.canvas(h.pid)['history']
                   if item.get('task_id') == task_node['result']['image_task_id']]
    assert len(history) == 1 and history[0]['status'] == 'succeeded' and len(history[0]['outputs']) == 4


def test_731_runware_nb3_runs_on_the_agent_plan_path(nb3_680):
    h = nb3_680
    h.agent_task_ids = []
    task = _seed_agent_task(h, model=_NB3)
    try:
        task_node = _run_agent_task(h, task)
        assert h.pending_at_post, task_node.get('error')
        (node_id, pending), = h.pending_at_post
        assert node_id == task['result_node_id']
        assert pending['provider_task']['slots']['0']['task_id'] == h.task_uuid
        assert len(h.posts) == 1
        _assert_result_node(h, task, 1)
    finally:
        with main.PROJECT_AGENT_TASKS_LOCK:
            main.PROJECT_AGENT_TASKS.pop(task['task_id'], None)


def test_731_h3_queue_runs_on_the_agent_plan_path(h3_fal_585):
    h = h3_fal_585
    h.agent_task_ids = []
    h.observe_submit = True
    task = _seed_agent_task(h, model=_H3)
    try:
        task_node = _run_agent_task(h, task)
        assert len(h.posts) == 1 and h.poll_count >= 1, task_node.get('error')
        assert h.before_submit, 'the H3 receipt slot must be durable before the paid POST'
        _assert_result_node(h, task, 1)
    finally:
        with main.PROJECT_AGENT_TASKS_LOCK:
            main.PROJECT_AGENT_TASKS.pop(task['task_id'], None)
        with main.CANVAS_TASK_LOCK:
            for task_id, item in list(main.CANVAS_TASKS.items()):
                if item.get('project_id') == h.pid:
                    main.CANVAS_TASKS.pop(task_id)


def test_731_custom_adapter_deadline_reports_possible_charge(agent_731, monkeypatch):
    h = agent_731
    monkeypatch.setattr(main, 'PROJECT_AGENT_TASK_TIMEOUT_SECONDS', 1)

    async def hanging_adapter(_request):
        await asyncio.sleep(30)

    monkeypatch.setattr(main, 'agent_image_adapter', hanging_adapter)
    task = _seed_agent_task(h, model=_NATIVE)
    task_node = _run_agent_task(h, task)

    assert task_node['status'] == 'uncertain', task_node
    _assert_honest(task_node['error'])
    plan_task = _plan_task(h, task['task_id'])
    assert plan_task['status'] == 'uncertain'
    _assert_honest(plan_task['error'])
    with main.PROJECT_AGENT_TASKS_LOCK:
        memory = dict(main.PROJECT_AGENT_TASKS[task['task_id']])
    assert memory['status'] == 'uncertain'
    _assert_honest(memory['error'])
    with h.reopen() as reader:
        history = json.dumps(reader.canvas(h.pid)['history'], ensure_ascii=False)
    assert '安全失败' not in history
