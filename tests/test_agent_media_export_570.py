"""Real project media export through Agent admission, audit, and download (#570)."""
import hashlib
import io
import json
from zipfile import ZipFile

import pytest

from app.services import agent_confirmation, agent_host
from tests.test_agent_node_batches_566 import batch, owned_batch_node
from tests.test_agent_plan_399 import env
from tests.test_agent_plan_apply_484 import drain


def submit_export_570(batch, args, transport='pi'):
    if transport != 'pi':
        return batch.call('media.export', args, transport=transport)
    response = batch.client.post(f'/api/projects/{batch.project}/media/export?agent_node_id=actor',
                                 headers={'X-Agent-Project': batch.project}, json=args)
    return response.json().get('detail', response.json())


def exported_assets_570(batch):
    return list((batch.store.root / batch.project).glob('**/*.zip'))


def prepare_export_570(batch, args, transport):
    receipt = submit_export_570(batch, args, transport)
    assert receipt.get('code') == 'CONFIRM_PENDING', receipt
    event = batch.events.get(timeout=3)
    assert event['tool'] == 'media.export' and event['confirm_id'] == receipt['confirm_id']
    assert exported_assets_570(batch) == [] and batch.ops() == []
    return event


@pytest.mark.parametrize('autonomy', ['cautious', 'standard', 'autonomous'])
@pytest.mark.parametrize('decision', ['approve', 'reject', 'stop', 'expire'])
def test_media_export_requires_one_human_decision_570(batch, monkeypatch, autonomy, decision):
    batch.add({'id': 'actor', 'type': 'smart-agent', 'autonomy': autonomy})
    asset = batch.media(batch.project)
    record = batch.store.media_record(batch.project, asset)
    expected_sha = hashlib.sha256((batch.store.root / batch.project / 'media' / record['filename']).read_bytes()).hexdigest()
    initial = batch.canvas()
    if decision == 'expire':
        from app.services import agent_media_export
        monkeypatch.setattr(agent_media_export, 'EXPORT_APPROVAL_SECONDS', .15)
    event = prepare_export_570(batch, {'asset_ids': [asset], 'name_template': 'CON.{ext}'}, 'pi')
    preview = event['params']['export_preview']
    assert preview['entry_count'] == 1 and preview['total_bytes'] == record['size']
    assert preview['skipped'] == [] and len(preview['examples']) == 1
    if decision == 'stop':
        batch.client.portal.call(batch.host.stop_session, batch.session)
        drain(batch.client, batch.tasks)
        batch.pending.remove(event['confirm_id'])
    elif decision == 'expire':
        drain(batch.client, batch.tasks)
        batch.pending.remove(event['confirm_id'])
    else:
        batch.confirm(event['confirm_id'], decision == 'approve')
    assert batch.canvas() == initial
    if decision != 'approve':
        assert exported_assets_570(batch) == [] and batch.ops() == []
        return
    op, = batch.ops()
    effect, = op['irreversible_effects']
    assert effect['kind'] == 'media_export' and effect['entry_count'] == 1
    assert effect['download_url'].startswith(f'/api/projects/{batch.project}/agent/media/exports/')
    assert str(batch.store.root) not in json.dumps(op)
    same = {'Referer': 'http://127.0.0.1:3198/smart-canvas.html'}
    response = batch.client.get(effect['download_url'], headers=same)
    assert response.status_code == 200, response.text
    assert response.headers['content-disposition'].startswith('attachment;')
    assert response.headers['x-content-type-options'] == 'nosniff'
    for headers in ({}, {'Origin': 'http://127.0.0.1:3199'}):
        assert batch.client.get(effect['download_url'], headers=headers).status_code == 403
    assert batch.client.get(effect['download_url'].replace(batch.project, batch.foreign), headers=same).status_code == 404
    with ZipFile(io.BytesIO(response.content)) as archive:
        entry, = archive.namelist()
        assert entry == preview['examples'][0] and entry.upper() != 'CON.PNG'
        assert hashlib.sha256(archive.read(entry)).hexdigest() == expected_sha
    batch.confirm(event['confirm_id'])
    assert len(exported_assets_570(batch)) == 1 and len(batch.ops()) == 1
    batch.undo(op['op_id'])
    assert batch.client.get(effect['download_url'], headers=same).content == response.content


def test_registry_still_forces_confirmation_if_caller_uses_default_570(batch, monkeypatch):
    batch.add({'id': 'actor', 'type': 'smart-agent', 'autonomy': 'autonomous'})
    original = agent_confirmation.request

    async def verify_floor(*args, **kwargs):
        assert kwargs['allow_automatic'] is False  # The endpoint also opts out explicitly.
        kwargs['allow_automatic'] = True  # Exercise the independent registry as a regression guard.
        return await original(*args, **kwargs)

    monkeypatch.setattr(agent_confirmation, 'request', verify_floor)
    event = prepare_export_570(batch, {'asset_ids': [batch.media(batch.project)]}, 'pi')
    assert 'media.export' in agent_host.SAFETY_FLOOR_TOOLS
    batch.confirm(event['confirm_id'], False)
    assert exported_assets_570(batch) == []


@pytest.mark.parametrize('transport', ['external', 'hosted', 'pi'])
def test_media_export_scope_and_approval_snapshot_570(batch, monkeypatch, transport):
    asset = batch.media(batch.project)
    batch.add(owned_batch_node('image-export', type='smart-image', title='Approved title',
                               images=[{'asset_id': asset, 'marked': True}]))
    event = prepare_export_570(batch, {'starred': True}, transport)
    assert event['params']['export_preview']['entry_count'] == 1
    record = batch.store.media_record(batch.project, asset)
    media_path = batch.store.root / batch.project / 'media' / record['filename']
    contents = media_path.read_bytes()
    media_path.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
    batch.confirm(event['confirm_id'])
    assert exported_assets_570(batch) == [] and batch.ops() == []
    media_path.write_bytes(contents)


@pytest.mark.parametrize('selector', ['group_id', 'node_ids', 'asset_ids'])
def test_export_uses_owned_index_and_reports_skips_without_io_fallback_570(batch, monkeypatch, selector):
    from unittest.mock import Mock

    from PIL import Image
    from app.routers import api_canvas_assets
    from app.services import media

    def import_color(color):
        with io.BytesIO() as output:
            Image.new('RGB', (4, 4), color).save(output, format='PNG')
            content = output.getvalue()
        record = batch.store.import_media(batch.project, content, 'same-name.png', 'image/png')
        return record, content

    first, first_bytes = import_color('red')
    second, second_bytes = import_color('blue')
    missing, _ = import_color('green')
    trash, _ = import_color('yellow')
    foreign = batch.store.import_media(batch.foreign, first_bytes + b'foreign', 'same-name.png', 'image/png')['asset_id']
    assert batch.store.trash_unreferenced_generation_media(batch.project, trash['asset_id'])
    (batch.store.root / batch.project / 'media' / missing['filename']).unlink()
    forbidden = Mock(side_effect=AssertionError('Export may not use global lookup or HTTP'))
    monkeypatch.setattr(media, 'local_media_file_by_basename', forbidden)
    monkeypatch.setattr(api_canvas_assets, 'local_media_file_by_basename', forbidden)
    monkeypatch.setattr(api_canvas_assets, 'fetch_remote_media_bytes', forbidden)
    batch.add(owned_batch_node('images-for-export', type='smart-image', images=[
        {'asset_id': first['asset_id']}, {'asset_id': second['asset_id']}, {'asset_id': first['asset_id']},
    ]), {'id': 'group-for-export', 'type': 'smart-group', 'title': 'Delivery', 'items': ['images-for-export']})
    if selector == 'asset_ids':
        selection = {selector: [first['asset_id'], missing['asset_id'], foreign, trash['asset_id'], second['asset_id']]}
    else:
        selection = {selector: 'group-for-export' if selector == 'group_id' else ['images-for-export']}
    event = prepare_export_570(batch, {**selection, 'name_template': '划' * 100 + '.{ext}'}, 'pi')
    preview = event['params']['export_preview']
    assert preview['entry_count'] == 2
    assert preview['total_bytes'] == len(first_bytes) + len(second_bytes)
    assert len({name.casefold() for name in preview['examples']}) == 2
    assert all(len(name.encode('utf-8')) <= 255 for name in preview['examples'])
    assert {row['asset_id']: row['reason'] for row in preview['skipped']} == ({
        foreign: 'not_in_project', missing['asset_id']: 'file_unavailable', trash['asset_id']: 'trashed',
    } if selector == 'asset_ids' else {})
    batch.confirm(event['confirm_id'])
    op, = batch.ops()
    effect, = op['irreversible_effects']
    response = batch.client.get(effect['download_url'], headers={'Referer': 'http://127.0.0.1:3198/smart-canvas.html'})
    assert response.status_code == 200
    with ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == preview['examples']
        assert [archive.read(name) for name in archive.namelist()] == [first_bytes, second_bytes]
    forbidden.assert_not_called()


@pytest.mark.parametrize('args', [{}, {'starred': False}, {'starred': True, 'node_ids': ['image']},
                                  {'starred': True, 'export_dir': 'not-accepted'},
                                  {'starred': True, 'name_template': '{title.attr}'}])
def test_media_export_rejects_out_of_contract_selectors_570(batch, args):
    result = submit_export_570(batch, args)
    assert result.get('code') == 'INVALID_ARGUMENT', result
    assert exported_assets_570(batch) == [] and batch.ops() == [] and batch.events.empty()
