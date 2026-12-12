"""An integer revision can be reused by a different writer after an unflushed ACK."""
from contextlib import closing
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from firefly_projects import ProjectStore


def test_same_number_after_restart_requires_the_observed_writer(tmp_path, monkeypatch):
    root = tmp_path / 'projects'
    origin = 'http://127.0.0.1:3346'
    with closing(TestClient(main.app, base_url=origin, headers={'Origin': origin})) as client:
        def restart():
            # No timers and no graceful flush: each new Store sees exactly the last durable prefix.
            store = ProjectStore(root, snapshot_delay=0)
            monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
            return store

        pid = restart().create_project('Empty')['id']
        path = f'/api/project-library/{pid}'

        def update(base, title, **fields):
            return client.patch(path + '/canvas', json={
                'base_revision': base, **fields,
                'mutations': [{'op': 'set_canvas_meta', 'title': title}],
            })

        first = update(0, 'Durable').json()
        assert client.post(path + '/flush').is_success
        lost = update(1, 'Not saved').json()
        assert lost['revision'] == 2 and lost['saved_revision'] == 1
        restart()
        peer = update(1, 'Server title').json()
        assert peer['revision'] == 2
        old = lost.get('epoch', '0' * 32)
        conflict = update(2, 'Blind overwrite', base_epoch=old)
        assert conflict.status_code == 409, conflict.text
        snapshot = conflict.json()['detail']['canvas']
        assert snapshot['title'] == 'Server title'
        assert old == first['epoch'] != peer['epoch']
        assert snapshot['revision_proof'] == {
            'v': 1, 'epoch': peer['epoch'], 'saved_revision': 1, 'segments': [
                {'epoch': old, 'first': 1, 'last': 1},
                {'epoch': peer['epoch'], 'first': 2, 'last': 2},
            ],
        }
        assert client.get(path + '/save-status').json()['epoch'] == peer['epoch']
        assert client.post(path + '/flush').json()['epoch'] == peer['epoch']
        for revision in range(3, 11):
            restart()
            read = client.get(f'/api/canvases/{pid}').json()['canvas']['revision_proof']
            assert read == client.get(path).json()['canvas']['revision_proof']
            assert read['saved_revision'] == revision - 1
            assert update(revision - 1, 'Newer', base_epoch=read['epoch']).status_code == 200
            assert client.post(path + '/flush').is_success
        restart()
        restart()
        history = client.get(path).json()['canvas']['revision_proof']['segments']
        assert [(s['first'], s['last']) for s in history] == [(i, i) for i in range(3, 11)]


@pytest.mark.parametrize('case', ['exact', 'output_id', 'submission', 'agent', 'no_epoch', 'duplicate', 'meta'])
def test_core_patch_certifies_only_an_exact_successor_749(tmp_path, monkeypatch, case):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    pid = store.create_project('Canvas')['id']
    node = {'id': 'n', 'type': 'smart-image', 'title': 'before'}
    setup = [{'op': 'upsert_node', 'node': node}]
    if case == 'output_id':
        image = BytesIO()
        Image.new('RGB', (1, 1)).save(image, 'PNG')
        asset = store.import_media(pid, image.getvalue(), 'result.png')['asset_id']
        node['images'] = [{'asset_id': asset}]
        setup.append({'op': 'set_canvas_meta', 'history': [
            {'id': 'row', 'result_node_id': 'n', 'outputs': [{'asset_id': asset}]},
        ]})
    store.apply_mutations(pid, setup, base_revision=0)
    if case == 'submission':
        store.begin_image_generation(pid, 'n', {'taskId': 't', 'kind': 'image', 'idempotencyKey': 'key'}, base_revision=1)
    base = store.canvas(pid, with_proof=True)
    revision = base['revision']
    epoch = base['revision_proof']['epoch']
    changed = {**base['nodes'][0], 'title': 'after'}
    mutations = [{'op': 'upsert_node', 'node': changed}]
    if case == 'output_id':
        del changed['images'][0]['output_id']
    elif case == 'submission':
        changed['generationSubmissions'] = [{'idempotencyKey': 'key'}]
    elif case == 'agent':
        # Broadcast is after CAS but before the snapshot wait, so no timing race is needed.
        async def publish(*args):
            store.apply_agent_host_mutations(pid, [{'op': 'set_canvas_meta', 'title': 'by Agent'}],
                                             base_revision=revision + 1)
        monkeypatch.setattr(main.manager, 'broadcast_canvas_updated', publish)
    elif case == 'duplicate':
        mutations *= 2
    elif case == 'meta':
        mutations.append({'op': 'set_canvas_meta', 'title': 'other'})

    origin = 'http://127.0.0.1:3346'
    with closing(TestClient(main.app, base_url=origin, headers={'Origin': origin})) as client:
        result = client.patch(f'/api/project-library/{pid}/canvas', json={
            'base_revision': revision, 'mutations': mutations,
            **({} if case == 'no_epoch' else {'base_epoch': epoch}),
        })
        assert result.status_code == 200, result.text
        ack = result.json()
        loaded = client.get(f'/api/canvases/{pid}').json()['canvas']
    assert ack['revision'] == revision + 1
    assert loaded['nodes'][0]['title'] == 'after'
    if case == 'exact':
        assert ack['exact_batch'] == {'v': 1, 'first': revision + 1, 'last': revision + 1}
        assert ack['revision_proof'] == loaded['revision_proof']
        assert not ack['saved'] and 'nodes' not in ack and 'history' not in ack
    else:
        assert 'exact_batch' not in ack and 'revision_proof' not in ack
    if case == 'output_id':
        assert loaded['nodes'][0]['images'][0]['output_id'] == loaded['history'][0]['outputs'][0]['output_id']
    elif case == 'submission':
        assert 'generationSubmissions' not in loaded['nodes'][0]
    elif case == 'agent':
        assert loaded['title'] == 'by Agent' and loaded['revision'] == revision + 2
