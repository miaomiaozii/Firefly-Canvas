"""#681 冒烟 A：回执的 history_id 与失败历史行的 id 不同，按回执取回仍写进同一行。"""
import pytest

from tests import test_soon_async_edits_590 as edits
from tests.test_gemini_markdown_project_698 import _png_698
from tests.test_image_matting_681 import _SIZE, _assert_cutouts, _cutout_png
from tests.test_soon_async_edits_590 import soon_edits_590  # noqa: F401
from tests.test_soon_runware_nb3_680 import _MISSING, _NB3, _SUCCESS, _raise, _wire, nb3_680  # noqa: F401


@pytest.mark.parametrize('restart', [False, True], ids=['live-task', 'after-restart'])
def test_681_receipt_recovery_lands_on_the_failed_history_row(nb3_680, monkeypatch, restart):
    import httpx

    h = nb3_680
    monkeypatch.setattr(edits, '_png_590', lambda color: _png_698(_SIZE, color))
    h.output = _cutout_png((255, 0, 0))
    h.post_reply = _raise(httpx.ReadTimeout)
    h.replies = [_MISSING]
    matting = {'objects': ['狐狸'], 'placement': 'center'}
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json=dict(
        model=_NB3, resolution='1k', size='1024x1024', background='transparent', output_format='png',
        prompt='抠出物体', routing_mode='manual', provider_id=edits._PROVIDER, n=1,
        reference_asset_ids=[h.reference['asset_id']], result_node_id='result', base_revision=h.revision,
        image_parameters={'matting': matting}))
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    task = h.wait_browser()
    assert task['status'] == 'failed' and task['submission_unknown'] and task['can_recover'], task
    assert h.calls == _wire(h, gets=6, archived=False)
    with h.reopen() as reader:
        failed = h.history_entry(reader)
    # 冒烟 A 看到的就是这个形状：失败行另取随机 id，回执保留发起时的 history_id。
    assert failed['image_poll']['history_id'] != failed['id']
    if restart:
        h.forget_browser_worker()

    h.replies = [_SUCCESS]
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}', params={'recover': 1})
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'succeeded', response.json()
    assert h.calls == _wire(h, gets=7, archived=True)
    with h.reopen() as reader:
        row = h.history_entry(reader)
        ids = [record['id'] for record in reader.canvas(h.pid)['history']]
    assert row['id'] == failed['id'] and failed['image_poll']['history_id'] not in ids
    assert row['status'] == 'succeeded' and row['recovered'] and not row.get('image_poll'), row
    assert row['cost'] == 0.0336 and row['cost_channel'] == 'soon_runware' and 'cost_unit' not in row
    _assert_cutouts(h, matting, [(255, 0, 0)])
