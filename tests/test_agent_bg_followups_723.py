"""#723: follow-ups to #712 for Agent runs of a node saved with a transparent background, offline only."""
import json

import main  # noqa: F401  # Binds the app module the Agent services resolve at import time.
from app.services.agent_host import DEFAULT_SYSTEM_PROMPT
from tests.test_agent_batch_400 import patch_node, status_until
from tests.test_agent_batch_confirmation_transports_487 import _transports_start_batch_487, dispatch, read_gate
from tests.test_agent_batch_preview_edit_487 import _preview_edit_mutate_487
from tests.test_soon_async_edits_590 import _MODEL, _PROVIDER, soon_edits_590  # noqa: F401
from tests.test_soon_runware_nb3_680 import _NB3, _set_agent_nb3, nb3_680  # noqa: F401


def _agent_write_723(h, run_settings):
    return h.client.patch(f'/api/projects/{h.pid}/canvas/nodes/result?agent_node_id=actor',
                          headers={'X-Agent-Project': h.pid}, json={'runSettings': run_settings})


def _names_format_and_background_723(response):
    assert response.status_code == 400, response.text
    detail = response.json()['detail']
    assert detail['code'] == 'INVALID_ARGUMENT', detail
    assert detail['details']['fields'] == ['runSettings.imageBackground', 'runSettings.outputFormat'], detail
    reported = json.dumps(detail, ensure_ascii=False)
    assert 'JPEG' in reported, reported


def test_723_agent_jpeg_write_on_a_saved_transparent_node_is_refused_before_saving(nb3_680):
    h = nb3_680
    # Agent-owned, so accepted writes apply now instead of waiting on the ownership confirmation.
    patch_node(h, 'result', createdBy='agent', agentNodeId='actor')
    _set_agent_nb3(h, imageBackground='transparent', outputFormat='png')
    before = h.store.canvas(h.pid)
    _names_format_and_background_723(_agent_write_723(h, {'outputFormat': 'jpeg'}))
    assert h.store.canvas(h.pid) == before

    # A format that keeps alpha still saves. Models without a background parameter never read the saved value
    # (#712 Q2, test_712_saved_transparency_is_ignored_where_the_model_declares_no_background).
    saved = _agent_write_723(h, {'outputFormat': 'webp'})
    assert saved.status_code == 200, saved.text
    assert h.store.find_canvas_node(h.pid, 'result')['runSettings']['outputFormat'] == 'webp'
    assert h.posts == [] and h.calls == []


def test_723_agent_jpeg_preview_edit_on_a_saved_transparent_node_is_refused(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, imageBackground='transparent', outputFormat='png')
    _, receipt, _ = _transports_start_batch_487(h, ['result'])
    gate = read_gate(h, receipt)
    before = h.store.canvas(h.pid)
    _names_format_and_background_723(_preview_edit_mutate_487(
        h, receipt, gate, patch={'runSettings': {'outputFormat': 'jpeg'}}))
    assert read_gate(h, receipt) == gate and h.store.canvas(h.pid) == before
    code, result = dispatch(h, 'http', {'confirm_id': gate['confirm_id'], 'approved': False})
    assert code == 200, result
    status_until(h, receipt['batch_id'], lambda data: data['status'] == 'rejected')
    assert h.posts == [] and h.calls == []


def test_723_model_switch_write_is_judged_on_the_final_settings(nb3_680):
    h = nb3_680
    patch_node(h, 'result', createdBy='agent', agentNodeId='actor')
    # The saved transparency is dormant on a model without a background parameter (#712 Q2).
    _set_agent_nb3(h, model=_MODEL, imageBackground='transparent', outputFormat='jpeg')
    before = h.store.canvas(h.pid)
    _names_format_and_background_723(_agent_write_723(h, {'model': _NB3}))
    assert h.store.canvas(h.pid) == before

    # An edit that touches no model, format or background field is not held hostage by an older conflict.
    _set_agent_nb3(h, imageBackground='transparent', outputFormat='jpeg')
    saved = h.client.patch(f'/api/projects/{h.pid}/canvas/nodes/result?agent_node_id=actor',
                           headers={'X-Agent-Project': h.pid}, json={'prompt': 'A firefly at dusk'})
    assert saved.status_code == 200, saved.text
    assert h.store.find_canvas_node(h.pid, 'result')['prompt'] == 'A firefly at dusk'
    assert h.posts == [] and h.calls == []


def test_723_model_switch_preview_edit_is_judged_on_the_final_settings(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, model=_MODEL, imageBackground='transparent', outputFormat='jpeg')
    _, receipt, _ = _transports_start_batch_487(h, ['result'])
    gate = read_gate(h, receipt)
    before = h.store.canvas(h.pid)
    _names_format_and_background_723(_preview_edit_mutate_487(
        h, receipt, gate, patch={'runSettings': {'model': _NB3}}))
    assert read_gate(h, receipt) == gate and h.store.canvas(h.pid) == before
    code, result = dispatch(h, 'http', {'confirm_id': gate['confirm_id'], 'approved': False})
    assert code == 200, result
    status_until(h, receipt['batch_id'], lambda data: data['status'] == 'rejected')
    assert h.posts == [] and h.calls == []


def test_723_created_node_is_judged_on_the_final_settings(nb3_680):
    h = nb3_680
    # Composer defaults are not persisted (firefly_projects strips canvas.settings) and the Agent cannot write
    # imageBackground, so a legacy in-memory default is the only way a created node inherits transparency.
    with h.store._lock:
        h.store._canvases[h.pid]['settings'] = {'imageBackground': 'transparent', 'outputFormat': 'jpeg'}
    before = h.store.canvas(h.pid)
    url = f'/api/projects/{h.pid}/canvas/nodes'
    card = {'type': 'smart-image', 'prompt': 'A firefly', 'runSettings': {'provider_id': _PROVIDER, 'model': _NB3}}
    _names_format_and_background_723(h.client.post(
        url, headers={'X-Agent-Project': h.pid}, json={'agent_node_id': 'actor', 'node': card}))
    assert h.store.canvas(h.pid) == before

    created = h.client.post(url, headers={'X-Agent-Project': h.pid},
                            json={'agent_node_id': 'actor', 'node': {'type': 'smart-image', 'prompt': 'A firefly'}})
    assert created.status_code == 200, created.text
    assert h.posts == [] and h.calls == []


def test_723_system_prompt_states_the_saved_background_rule():
    assert 'Agent 不能设置或修改 runSettings.imageBackground' in DEFAULT_SYSTEM_PROMPT
    assert '节点存了透明背景时，只能在声明支持背景的模型上运行' in DEFAULT_SYSTEM_PROMPT
    assert '改模型或输出格式时，不能改成「支持背景的模型 + 透明 + JPEG」' in DEFAULT_SYSTEM_PROMPT
    assert 'BACKGROUND_UNSUPPORTED：要落到的模型（自动路由、指定模型重试或备选）不支持背景' in DEFAULT_SYSTEM_PROMPT
