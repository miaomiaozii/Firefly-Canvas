"""A .fly copy cannot own the source project's accepted paid image task."""
import asyncio
import hashlib
import io
import json
import zipfile

import pytest

from tests.test_project_paid_image_recovery_543 import paid_image_543


def _paid_fixture_node(canvas):
    return next(node for node in canvas['nodes'] if node['id'] == 'result-node')


def _open(h, endpoint):
    response = h.client.get(endpoint)
    assert response.status_code == 200, response.text
    return response.json()['canvas']


def _interrupt_paid_task(h):
    h.poll_responses = [asyncio.CancelledError()]
    task_id = h.submit()
    h.restart(task_id)
    node = _paid_fixture_node(_open(h, h.endpoint))
    pending, = node['pendingTasks']
    assert pending['taskId'] == task_id
    assert pending['provider_task']['kind'] == 'image-poll-v1'
    assert [method for method, _ in h.calls] == ['POST', 'GET']
    return task_id, node


def _export(h):
    response = h.client.get(h.endpoint + '/export')
    assert response.status_code == 200, response.text
    return response.content


def _legacy_package(package, pending_node, *, signed_urls):
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    canvas = json.loads(files['canvas.json'])
    _paid_fixture_node(canvas).update(pending_node)
    if signed_urls:
        receipt = _paid_fixture_node(canvas)['pendingTasks'][0]['provider_task']
        receipt['slots']['0'].update(
            status_url='https://paid-images.invalid/status?token=legacy-state',
            response_url='https://paid-images.invalid/result?token=legacy-result',
        )
    files['canvas.json'] = json.dumps(canvas).encode()
    manifest = json.loads(files['manifest.json'])
    entry = next(item for item in manifest['files'] if item['path'] == 'canvas.json')
    entry.update(size=len(files['canvas.json']), sha256=hashlib.sha256(files['canvas.json']).hexdigest())
    files['manifest.json'] = json.dumps(manifest).encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return output.getvalue()


def _assert_idle(node):
    assert not node.get('pendingTasks'), node
    assert not node.get('pending'), node
    assert not node.get('running'), node
    assert not node.get('queued'), node
    assert '_generationBatchApplied' not in node, node


def test_543_export_drops_receipt_from_package_not_source(paid_image_543):
    h = paid_image_543
    task_id, _ = _interrupt_paid_task(h)
    with zipfile.ZipFile(io.BytesIO(_export(h))) as archive:
        canvas = json.loads(archive.read('canvas.json'))
        history = json.loads(archive.read('history.json'))
    assert _paid_fixture_node(_open(h, h.endpoint))['pendingTasks'][0]['taskId'] == task_id
    assert not history['records']
    assert [method for method, _ in h.calls] == ['POST', 'GET']
    _assert_idle(_paid_fixture_node(canvas))


@pytest.mark.parametrize('package_kind', ['current', 'legacy', 'legacy-signed'])
def test_543_copy_opened_first_does_not_steal_original_paid_output(paid_image_543, package_kind):
    h = paid_image_543
    task_id, pending_node = _interrupt_paid_task(h)
    package = _export(h)
    if package_kind != 'current':
        package = _legacy_package(package, pending_node, signed_urls=package_kind == 'legacy-signed')
    imported = h.client.post('/api/project-library/import', files={'file': ('copy.fly', package, 'application/zip')})
    assert imported.status_code == 200, imported.text
    copy_endpoint = f"/api/project-library/{imported.json()['project']['id']}"
    assert copy_endpoint != h.endpoint
    copy_canvas = _open(h, copy_endpoint)
    copy_status = h.client.get(copy_endpoint + f'/image-generation-tasks/{task_id}?recover=0')
    if copy_status.status_code == 200:
        _wait_for_copy_terminal(h, copy_endpoint, task_id)
    original = h.client.get(h.task_url(task_id) + '?recover=0')
    assert original.status_code == 200, (original.text, copy_status.text)
    assert h.wait_terminal(task_id)['status'] == 'succeeded'
    assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']
    assert copy_status.status_code == 404, copy_status.text
    assert len(_paid_fixture_node(_open(h, h.endpoint))['images']) == 1
    for snapshot in (copy_canvas, _open(h, copy_endpoint)):
        _assert_idle(_paid_fixture_node(snapshot))
        assert not _paid_fixture_node(snapshot)['images']
        assert not snapshot.get('history')


def _wait_for_copy_terminal(h, copy_endpoint, task_id):
    source_endpoint = h.endpoint
    try:
        h.endpoint = copy_endpoint
        assert h.wait_terminal(task_id)['status'] == 'succeeded'
    finally:
        h.endpoint = source_endpoint


def test_543_version_rollback_does_not_revive_finished_paid_receipt(paid_image_543):
    h = paid_image_543
    task_id, _ = _interrupt_paid_task(h)
    flushed = h.client.post(h.endpoint + '/flush')
    assert flushed.status_code == 200, flushed.text
    versions = h.client.get(h.endpoint + '/versions')
    assert versions.status_code == 200, versions.text
    pending_version = versions.json()['versions'][0]['id']

    assert h.wait_terminal(task_id)['status'] == 'succeeded'
    assert len(_paid_fixture_node(_open(h, h.endpoint))['images']) == 1
    restored = h.client.post(h.endpoint + f'/versions/{pending_version}/restore')
    assert restored.status_code == 200, restored.text
    h.restart(task_id)
    restored_canvas = _open(h, h.endpoint)
    status = h.client.get(h.task_url(task_id) + '?recover=0')
    assert status.status_code == 200, status.text
    assert status.json()['status'] == 'succeeded'
    assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']
    for snapshot in (restored_canvas, _open(h, h.endpoint)):
        _assert_idle(_paid_fixture_node(snapshot))
        assert not _paid_fixture_node(snapshot)['images']
