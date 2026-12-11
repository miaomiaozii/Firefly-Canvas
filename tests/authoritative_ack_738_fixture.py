"""Serve #738 against one live ProjectStore, with Node as a stdio client."""
from contextlib import closing, suppress
import io
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Event, Timer

from PIL import Image
from firefly_projects import ProjectStore, RevisionConflict


def _seed_ack_738(store):
    pid = store.create_project('ACK identity fixture')['id']
    assets = []
    for index, color in enumerate(('red', 'blue')):
        png = io.BytesIO()
        Image.new('RGB', (8, 8), color).save(png, format='PNG')
        media = store.import_media(pid, png.getvalue(), f'fixture-{index}.png', 'image/png', {'type': 'upload'})
        assets.append(media['asset_id'])
    store.apply_mutations(pid, [{'op': 'upsert_node', 'node': {
        'id': 'result', 'type': 'smart-image', 'images': [], 'pending': 1,
    }}], base_revision=store.open_project(pid)['canvas']['revision'])
    store.flush(pid)
    return {'canvas': store.open_project(pid)['canvas'], 'assets': assets}


def _dispatch_ack_738(store, root, action, pid, body):
    def read():
        return store.open_project(pid)['canvas']

    if action == 'patch':
        try:
            receipt = store.apply_mutations(pid, body['mutations'], base_revision=body['base_revision'],
                                            force_empty=bool(body['force_empty']))
        except RevisionConflict as exc:
            return {'status': 409, 'body': {'detail': {'message': str(exc), 'canvas': exc.canvas}}}
        store.flush(pid)
        # Observe the write before open_project/save_status can independently normalize it.
        written = json.loads((root / pid / 'canvas.json').read_text(encoding='utf-8'))
        status = store.save_status(pid)
        receipt.update({key: status[key] for key in ('saved', 'saved_revision', 'save_state')})
        return {'status': 200, 'body': receipt, 'written': written}
    if action == 'remote-title':
        store.apply_mutations(pid, [{'op': 'set_canvas_meta', 'title': body['title']}], base_revision=read()['revision'])
        store.flush(pid)
        return read()
    if action == 'get':
        if body.get('reopen'):
            # Final-state checks must bypass the live Store cache.
            with closing(ProjectStore(root, snapshot_delay=0)) as reader:
                return {'canvas': reader.open_project(pid)['canvas']}
        return {'canvas': read()}
    raise ValueError(action)


def run_authoritative_ack_738(command: list[str], *, cwd: Path) -> str:
    with tempfile.TemporaryDirectory(prefix='firefly-ack-738-') as temp:
        root = Path(temp) / 'projects'
        with closing(ProjectStore(root, snapshot_delay=0)) as store, tempfile.TemporaryFile(
            mode='w+', encoding='utf-8', errors='replace',
        ) as stderr, subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            text=True, encoding='utf-8',
        ) as node:
            timed_out = Event()

            def abort():
                timed_out.set()
                node.kill()

            def send(payload):
                node.stdin.write(json.dumps(payload) + '\n')
                node.stdin.flush()

            # Bound reads as well as process exit if the Node client stops making progress.
            watchdog = Timer(15, abort)
            watchdog.start()
            receipt = None
            try:
                with suppress(BrokenPipeError):
                    # Seed the temp project while the Node client is starting.
                    send(_seed_ack_738(store))
                    for line in node.stdout:
                        request = json.loads(line)
                        if request.get('done'):
                            receipt = request
                            break
                        send(_dispatch_ack_738(store, root, request['action'], request['project_id'], request['body']))
                with suppress(BrokenPipeError):
                    node.stdin.close()
                node.wait()
            finally:
                watchdog.cancel()
                watchdog.join()
                if node.poll() is None:
                    node.kill()
            stderr.seek(0)
            if timed_out.is_set():
                raise AssertionError(f'ACK Node bridge timed out: {stderr.read()}')
            if node.returncode != 0 or receipt is None:
                raise AssertionError(f'ACK Node bridge did not finish (exit {node.returncode}): {stderr.read()}')
            return receipt['diagnostic']
