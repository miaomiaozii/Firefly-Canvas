"""An integer revision can be reused by a different writer after an unflushed ACK."""
from contextlib import closing

from fastapi.testclient import TestClient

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
