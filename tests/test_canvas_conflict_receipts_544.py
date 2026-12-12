import json

import pytest
from fastapi.testclient import TestClient

import main
from firefly_projects import ProjectStore


@pytest.fixture
def project_library(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
    try:
        yield store, client
    finally:
        client.close()
        store.close()


@pytest.mark.parametrize('media_kind', ['video', 'image'])
def test_canvas_conflict_hides_private_receipt_and_allows_history_save(project_library, media_kind):
    store, client = project_library
    project_id = store.create_project('Concurrent saves')['id']
    url = f'/api/project-library/{project_id}/canvas'
    store.apply_mutations(project_id, [
        {'op': 'upsert_node', 'node': {'id': 'prompt', 'type': 'text', 'text': 'City skyline'}},
        {'op': 'upsert_node', 'node': {'id': 'result', 'type': 'smart-image'}},
        {'op': 'upsert_edge', 'edge': {'id': 'link', 'from': 'prompt', 'to': 'result'}},
    ], base_revision=0)
    receipt_key = f'{media_kind}_poll'
    history_id = 'generation-unconfirmed'
    if media_kind == 'video':
        receipt = {'provider_task': {'task_id': 'private-video-task', 'binding': {'version': 1}},
                   'request_payload': {'duration': 5}, 'created_at': 123}
    else:
        receipt = {'kind': 'image-poll-v1', 'history_id': history_id,
                   'slots': {'1': {'task_id': 'private-image-task'}}}
    public_record = {
        'id': history_id, 'task_id': 'local-generation-task', 'type': f'online-{media_kind}',
        'status': 'failed', 'result_node_id': 'result', 'prompt': 'City skyline',
        'error': 'May have been charged', 'created_at': 123, 'outputs': [],
        'submission_unknown': True, 'can_recover': True, f'bound_{receipt_key}': True,
    }
    store.fail_media_generation(project_id, 'result', public_record['task_id'],
                                {**public_record, receipt_key: receipt})
    store.flush(project_id)
    before = store.canvas(project_id)
    history_file = store.root / project_id / 'history.json'
    stored_history = history_file.read_bytes()
    assert before['history'][0][receipt_key] == receipt

    stale = client.patch(url, json={'base_revision': 0, 'mutations': [
        {'op': 'set_canvas_meta', 'title': 'Stale tab'},
    ]})
    assert stale.status_code == 409, stale.text
    detail = stale.json()['detail']
    canvas = detail['canvas']
    assert detail['message'] == '画布已在其他窗口更新'
    assert store.canvas(project_id) == before
    assert history_file.read_bytes() == stored_history
    assert receipt_key not in canvas['history'][0]
    expected_record = {key: value for key, value in before['history'][0].items() if key != receipt_key}
    epoch = store.save_status(project_id)['epoch']
    assert len(epoch) == 32 and all(c in '0123456789abcdef' for c in epoch)
    proof = {
        'v': 1, 'epoch': epoch, 'saved_revision': before['revision'],
        'segments': [{'epoch': epoch, 'first': 1, 'last': before['revision']}],
    }
    assert canvas == {**before, 'history': [expected_record], 'revision_proof': proof}
    assert stale.json() == {'detail': {'message': '画布已在其他窗口更新', 'canvas': canvas}}
    assert f'private-{media_kind}-task' not in stale.text
    assert store.root.as_posix() not in stale.text.replace('\\\\', '/')
    for alias in ('project-library', 'canvases'):
        read = client.get(f'/api/{alias}/{project_id}')
        assert read.status_code == 200, read.text
        assert read.json()['canvas']['revision_proof'] == proof

    browser_record = {'id': 'browser-log', 'prompt': 'New entry'}
    saved = client.patch(url, json={'base_revision': canvas['revision'], 'mutations': [
        {'op': 'set_canvas_meta', 'history': [*canvas['history'], browser_record]},
    ]})
    assert saved.status_code == 200, saved.text
    assert saved.json()['revision'] == before['revision'] + 1
    assert store.canvas(project_id)['history'] == [*before['history'], browser_record]
    store.flush(project_id)
    assert json.loads(history_file.read_bytes())['records'] == [*json.loads(stored_history)['records'], browser_record]
