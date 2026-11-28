"""Legacy receipt reconciliation against the production project routes and an isolated store."""
import asyncio
import os
import tempfile
import threading
import time
from contextlib import asynccontextmanager, closing
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from app.routers import api_project_library
from firefly_projects import ProjectStore


@pytest.fixture
def api():
    # The production router only needs the conversation runner; avoid unrelated application startup.
    with tempfile.TemporaryDirectory(dir=os.environ.get('FIREFLY_PROJECTS_ROOT')) as directory, \
         closing(ProjectStore(Path(directory), snapshot_delay=0.01)) as store:
        runner = main.ProjectConversationTaskRunner()

        @asynccontextmanager
        async def lifespan(_app):
            await runner.start()
            try:
                yield
            finally:
                await runner.stop()

        app = FastAPI(lifespan=lifespan)
        app.include_router(api_project_library.router)

        async def offline_provider(_request):
            return {'text': 'offline reply'}

        with patch.object(main, 'FIREFLY_PROJECT_STORE', store), \
             patch.object(main, 'PROJECT_CONVERSATION_RUNNER', runner), \
             patch.object(main, 'project_conversation_adapter', side_effect=offline_provider), \
             TestClient(app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'}) as client:
            yield client, store, runner


def seed(api, *, messages=None, **fields):
    store = api[1]
    project_id = store.create_project('ownership protocol')['id']
    node = {'id': 'conversation', 'type': 'smart-conversation', 'messages': messages or [], **fields}
    store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': node}], base_revision=0)
    store.flush(project_id)
    return project_id, f'/api/project-library/{project_id}/conversation/conversation/messages'


def local(request_id):
    return {'id': f'local-{request_id}', 'role': 'user', 'request_id': request_id,
            'status': 'pending', 'text': 'original', 'created_at': 7}


def formal(request_id, **fields):
    return {'id': f'formal-{request_id}', 'role': 'user', 'request_id': request_id,
            'status': 'pending', 'text': 'original', 'created_at': 50, **fields}


def outbox(project_id, request_id, **fields):
    return {'actionId': f'send-{request_id}', 'kind': 'conversation', 'payload': {
        'conversationProtocol': 1, 'projectId': project_id, 'nodeId': 'conversation',
        'requestId': request_id, 'text': 'original', 'humanIntent': True, **fields,
    }, 'enqueuedAt': 7}


def save_node(api, project_id, **fields):
    client = api[0]
    canvas = client.get(f'/api/project-library/{project_id}').json()['canvas']
    response = client.patch(f'/api/project-library/{project_id}/canvas', json={
        'base_revision': canvas['revision'],
        'mutations': [{'op': 'upsert_node', 'node': {**canvas['nodes'][0], **fields}}],
    })
    assert response.status_code == 200, response.text
    return response.json()


def opened_node(api, project_id):
    response = api[0].get(f'/api/project-library/{project_id}')
    assert response.status_code == 200, response.text
    return response.json()['canvas']['nodes'][0]


def wait_terminal(api, endpoint, request_id):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        response = api[0].get(f'{endpoint}/{request_id}')
        if response.status_code == 200 and response.json()['status'] in {'completed', 'failed'}:
            return response.json()
        time.sleep(0.01)
    pytest.fail(f'no terminal receipt: {response.text}')


@pytest.mark.parametrize('legacy', [False, True])
def test_get_formal_receipt_consumes_saved_leftovers_without_restamping(api, legacy):
    user = formal('existing')
    user['status'] = 'completed'
    if not legacy:
        user['user_edit'] = True
    assistant = {'id': 'reply', 'role': 'assistant', 'request_id': 'existing', 'text': 'reply'}
    project_id, endpoint = seed(api, messages=[local('existing'), user, assistant, local('other')],
                                userTouchedAt=88, promptEditedByUser=True, createdBy='agent', agentNodeId='owner')
    leftovers = [outbox(project_id, 'existing'), outbox(project_id, 'other'),
                 {'kind': 'video', 'payload': {'requestId': 'existing'}}]
    assert save_node(api, project_id, pendingActionResumes=leftovers, title='keep title')['saved'] is True
    api[2].accepting = False
    with patch.object(main, 'now_ms', return_value=9999):
        response = api[0].get(f'{endpoint}/existing')
    assert response.status_code == 200, response.text
    assert response.json()['message'] == user
    assert response.json()['assistant'] == assistant
    assert response.json()['saved'] is True
    node = opened_node(api, project_id)
    assert node['messages'] == [user, assistant, local('other')]
    assert node['pendingActionResumes'] == leftovers[1:]
    assert (node['userTouchedAt'], node['promptEditedByUser'], node['createdBy'], node['agentNodeId'], node['title']) == (88, True, 'agent', 'owner', 'keep title')
    with closing(ProjectStore(api[1].root)) as disk:
        assert disk.open_project(project_id)['canvas']['nodes'][0] == node


def test_status_get_never_recreates_a_receipt_evicted_after_its_first_read(api):
    user = formal('evicted', user_edit=False)
    user['status'] = 'completed'
    project_id, endpoint = seed(api, messages=[local('evicted'), user], userTouchedAt=88)
    mark = outbox(project_id, 'evicted', humanIntent=False)
    save_node(api, project_id, pendingActionResumes=[mark])
    original = main.project_store_call
    evicted = False

    def evict_after_read(method, *args, **kwargs):
        nonlocal evicted
        result = original(method, *args, **kwargs)
        if method == 'open_project' and not evicted:
            evicted = True
            node = {**result['canvas']['nodes'][0], 'messages': [local('evicted')]}
            api[1].apply_mutations(project_id, [{'op': 'upsert_node', 'node': node}], base_revision=result['canvas']['revision'])
            api[1].flush(project_id)
        return result

    with patch.object(main, 'project_store_call', side_effect=evict_after_read), \
         patch.object(main, 'project_conversation_adapter') as provider:
        response = api[0].get(f'{endpoint}/evicted')
        assert response.status_code == 409, response.text
        assert response.json()['detail']['code'] == 'CANVAS_CONFLICT'
        assert api[0].get(f'{endpoint}/evicted').status_code == 404
        provider.assert_not_awaited()
    node = opened_node(api, project_id)
    assert node['messages'] == [local('evicted')]
    assert node['pendingActionResumes'] == [mark]
    assert node['userTouchedAt'] == 88


def test_legacy_formal_receipt_without_id_or_new_flag_is_still_existing(api):
    user = {'role': 'user', 'request_id': 'old', 'status': 'completed', 'text': 'legacy'}
    assistant = {'role': 'assistant', 'request_id': 'old', 'text': 'old reply'}
    project_id, endpoint = seed(api, messages=[user, assistant])
    response = api[0].get(f'{endpoint}/old')
    assert response.status_code == 200, response.text
    assert response.json()['message'] == user
    assert response.json()['assistant'] == assistant
    assert 'userTouchedAt' not in opened_node(api, project_id)


def test_get_flush_failure_replay_must_confirm_disk_without_restamping(api):
    receipt = {**formal('flush', user_edit=True), 'created_at': 1000}
    project_id, endpoint = seed(api, messages=[local('flush'), receipt], userTouchedAt=1000)
    save_node(api, project_id, pendingActionResumes=[outbox(project_id, 'flush')])
    store = api[1]
    store.snapshot_delay = 60
    with patch.object(store, 'flush', side_effect=main.ProjectStoreError('injected disk failure')), \
         patch.object(main, 'project_conversation_adapter') as provider:
        for _ in range(2):
            response = api[0].get(f'{endpoint}/flush')
            assert response.status_code == 400, response.text
            assert opened_node(api, project_id)['messages'] == [receipt]
        provider.assert_not_awaited()
    with closing(ProjectStore(store.root)) as disk:
        assert disk.open_project(project_id)['canvas']['nodes'][0]['messages'] == [local('flush'), receipt]
    with patch.object(main, 'now_ms', return_value=2000):
        confirmed = api[0].get(f'{endpoint}/flush')
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()['saved'] is True
        result = wait_terminal(api, endpoint, 'flush')
    assert result['status'] == 'completed'
    assert result['message'] == {**receipt, 'status': 'completed', 'completed_at': 2000}
    with closing(ProjectStore(store.root)) as disk:
        saved = disk.open_project(project_id)['canvas']['nodes'][0]
        assert saved['userTouchedAt'] == 1000
        assert saved['pendingActionResumes'] == []


@pytest.mark.parametrize('override', [{'text': 'changed'}, {'projectId': 'other-project'}, {'nodeId': 'other-node'},
                                      {'humanIntent': 'true'}, {'humanIntent': False}])
def test_get_inconsistent_outbox_cannot_change_saved_receipt(api, override):
    project_id, endpoint = seed(api, messages=[local('mismatch'), formal('mismatch', user_edit=True)])
    mark = outbox(project_id, 'mismatch', **override)
    save_node(api, project_id, pendingActionResumes=[mark])
    before = opened_node(api, project_id)
    response = api[0].get(f'{endpoint}/mismatch')
    assert response.status_code == 400, response.text
    assert response.json()['detail']['code'] == 'INVALID_ARGUMENT'
    assert opened_node(api, project_id) == before


def test_get_mixed_local_and_formal_legacy_pending_uses_only_formal_turn(api):
    receipt = {**formal('mixed'), 'text': 'formal text'}
    project_id, endpoint = seed(api, messages=[local('mixed'), receipt, local('next')])
    calls = []

    async def provider(request):
        calls.append(request)
        return {'text': 'formal reply'}

    with patch.object(main, 'project_conversation_adapter', side_effect=provider):
        first = api[0].get(f'{endpoint}/mixed')
        assert first.status_code == 200, first.text
        assert first.json()['message']['id'] == receipt['id']
        result = wait_terminal(api, endpoint, 'mixed')
    assert result['message']['id'] == receipt['id']
    assert result['status'] == 'completed'
    assert len(calls) == 1
    assert calls[0]['messages'] == [receipt]
    node = opened_node(api, project_id)
    assert node['messages'][0]['id'] == receipt['id']
    assert local('next') in node['messages']
    assert all(item.get('id') != 'local-mixed' for item in node['messages'])
    assert 'userTouchedAt' not in node
    assert 'user_edit' not in result['message']


def test_recovered_messages_keep_existing_500_message_limit(api):
    history = [{'id': f'history-{index}', 'role': 'assistant', 'status': 'completed', 'text': 'old history'} for index in range(499)]
    receipt = formal('window', user_edit=True)
    project_id, endpoint = seed(api, messages=[*history, receipt], userTouchedAt=50)
    response = api[0].get(f'{endpoint}/window')
    assert response.status_code == 200, response.text
    assert len(response.json()['canvas']['nodes'][0]['messages']) == 500
    result = wait_terminal(api, endpoint, 'window')
    assert result['status'] == 'completed'
    node = opened_node(api, project_id)
    assert node['messages'] == [*history[1:], result['message'], result['assistant']]
    assert node['userTouchedAt'] == 50


def test_stopped_runner_leaves_saved_receipt_pending_for_later_recovery(api):
    receipt = formal('stopping', user_edit=True)
    project_id, endpoint = seed(api, messages=[receipt], userTouchedAt=50)
    api[2].accepting = False
    with patch.object(main, 'project_conversation_adapter') as provider:
        response = api[0].get(f'{endpoint}/stopping')
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'pending'
        assert response.json()['message'] == receipt
        provider.assert_not_awaited()
    assert opened_node(api, project_id)['messages'] == [receipt]
    api[2].accepting = True
    assert wait_terminal(api, endpoint, 'stopping')['status'] == 'completed'
    assert opened_node(api, project_id)['userTouchedAt'] == 50


def test_exhausted_status_cleanup_conflicts_keep_receipt_outbox_and_no_touch(api):
    receipt = formal('busy', user_edit=True)
    project_id, endpoint = seed(api, messages=[local('busy'), receipt])
    mark = outbox(project_id, 'busy')
    save_node(api, project_id, pendingActionResumes=[mark])
    store = api[1]
    original_apply = store.apply_mutations

    def concurrent_edit_then_cas(*args, **kwargs):
        current = store.canvas(project_id)
        node = {**current['nodes'][0], 'title': f"edit at {current['revision']}"}
        original_apply(project_id, [{'op': 'upsert_node', 'node': node}], base_revision=current['revision'])
        return original_apply(*args, **kwargs)

    with patch.object(store, 'apply_mutations', side_effect=concurrent_edit_then_cas) as apply, \
         patch.object(main, 'project_conversation_adapter') as provider:
        response = api[0].get(f'{endpoint}/busy')
        assert response.status_code == 409, response.text
        assert response.json()['detail']['code'] == 'CANVAS_CONFLICT'
        assert apply.call_count == 8
        provider.assert_not_awaited()
    node = opened_node(api, project_id)
    assert node['messages'] == [local('busy'), receipt]
    assert node['pendingActionResumes'] == [mark]
    assert 'userTouchedAt' not in node


def test_status_cleanup_cas_retry_preserves_receipt_time_and_newer_node_edits(api):
    receipt = formal('cas', user_edit=True)
    project_id, endpoint = seed(api, messages=[local('cas'), receipt], userTouchedAt=100,
                                createdBy='agent', agentNodeId='old-owner', promptEditedByUser=False)
    marks = [outbox(project_id, 'cas'), outbox(project_id, 'other', humanIntent=False)]
    save_node(api, project_id, pendingActionResumes=marks)
    store = api[1]
    original_apply = store.apply_mutations
    injected = False

    def concurrent_edit_then_cas(*args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            current = store.canvas(project_id)
            latest = {**current['nodes'][0], 'userTouchedAt': 5000, 'title': 'newer edit',
                      'createdBy': 'user', 'agentNodeId': 'new-owner', 'promptEditedByUser': True,
                      'customDirtyField': {'keep': 'latest'},
                      'conversation_adapter': {'provider': 'new-provider', 'model': 'new-model'}}
            original_apply(project_id, [{'op': 'upsert_node', 'node': latest}], base_revision=current['revision'])
        return original_apply(*args, **kwargs)

    with patch.object(store, 'apply_mutations', side_effect=concurrent_edit_then_cas), \
         patch.object(main, 'now_ms', return_value=9999):
        response = api[0].get(f'{endpoint}/cas')
        assert response.status_code == 200, response.text
        assert response.json()['message'] == receipt
        result = wait_terminal(api, endpoint, 'cas')
    assert injected
    assert result['message']['created_at'] == 50
    node = opened_node(api, project_id)
    assert node['userTouchedAt'] == 5000
    assert (node['createdBy'], node['agentNodeId'], node['promptEditedByUser']) == ('user', 'new-owner', True)
    assert node['title'] == 'newer edit'
    assert node['customDirtyField'] == {'keep': 'latest'}
    assert node['conversation_adapter'] == {'provider': 'new-provider', 'model': 'new-model'}
    assert node['pendingActionResumes'] == marks[1:]


def test_concurrent_same_key_gets_reuse_one_durable_receipt_and_one_provider_turn(api):
    receipt = {**formal('parallel', user_edit=True), 'created_at': 1234}
    project_id, endpoint = seed(api, messages=[local('parallel'), receipt], userTouchedAt=1234)
    save_node(api, project_id, pendingActionResumes=[outbox(project_id, 'parallel')])
    calls = []
    release = threading.Event()
    started = threading.Event()
    barrier = threading.Barrier(6)
    responses = []
    errors = []

    async def provider(request):
        calls.append(request)
        started.set()
        await asyncio.to_thread(release.wait, 4)
        return {'text': 'one reply'}

    def poll():
        try:
            barrier.wait(3)
            responses.append(api[0].get(f'{endpoint}/parallel'))
        except Exception as exc:
            errors.append(exc)

    with patch.object(main, 'project_conversation_adapter', side_effect=provider), \
         patch.object(main, 'now_ms', return_value=9999):
        threads = [threading.Thread(target=poll) for _ in range(6)]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            assert not errors, errors
            assert all(not thread.is_alive() for thread in threads)
            assert [response.status_code for response in responses] == [200] * 6, [response.text for response in responses]
            assert all(response.json()['message'] == receipt for response in responses)
            assert started.wait(2)
        finally:
            release.set()
        result = wait_terminal(api, endpoint, 'parallel')
    assert result['status'] == 'completed'
    assert len(calls) == 1
    node = opened_node(api, project_id)
    assert node['userTouchedAt'] == 1234
    assert node['messages'] == [result['message'], result['assistant']]
    assert node['pendingActionResumes'] == []
    with closing(ProjectStore(api[1].root)) as disk:
        assert disk.open_project(project_id)['canvas']['nodes'][0] == node


def test_local_placeholders_do_not_take_quota_fifo_or_provider_history(api):
    history = {'id': 'legacy-history', 'role': 'user', 'text': 'old history'}
    receipt = {**formal('formal', user_edit=False), 'text': 'automatic', 'references': []}
    project_id, endpoint = seed(api, messages=[history, local('earlier'), receipt])
    calls = []

    async def provider(request):
        calls.append(request)
        return {'text': 'registered reply'}

    with patch.object(main, 'PROJECT_CONVERSATION_MAX_PER_NODE', 1), \
         patch.object(main, 'project_conversation_adapter', side_effect=provider):
        result = wait_terminal(api, endpoint, 'formal')
    assert result['status'] == 'completed'
    assert result['message']['user_edit'] is False
    assert result['message']['references'] == []
    assert [request['request_id'] for request in calls] == ['formal']
    assert calls[0]['messages'] == [history, receipt]
    assert 'userTouchedAt' not in opened_node(api, project_id)


def test_get_local_only_is_not_a_registered_task_and_keeps_lifecycle_guard(api):
    project_id, endpoint = seed(api, messages=[local('only')])
    mark = outbox(project_id, 'only', conversationProtocol=True)
    save_node(api, project_id, pendingActionResumes=[mark])
    with patch.object(main, 'project_conversation_adapter') as provider:
        response = api[0].get(f'{endpoint}/only')
        assert response.status_code == 404, response.text
        provider.assert_not_awaited()
    node = opened_node(api, project_id)
    assert node['messages'] == [local('only')]
    assert node['pendingActionResumes'] == [mark]
    assert 'userTouchedAt' not in node
    assert api[0].delete(f'/api/project-library/{project_id}').status_code == 409
