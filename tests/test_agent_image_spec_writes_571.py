from copy import deepcopy

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import main
from app.project_sessions import register_project_session, unregister_project_session
from app.services import agent_image_spec_validation, agent_node_create, agent_node_update
from app.services.agent_image_settings import validate_patch
from app.services.agent_model_catalog import list_agent_image_models
from firefly_projects import ProjectStore

_GPT = "gpt-image-2"
_MINIMAX = "MiniMax-H3-Image"


def _image_spec_provider(*models, provider_id="stub", **fields):
    return {"id": provider_id, "name": provider_id, "base_url": "https://test.invalid/v1",
            "protocol": "openai", "image_models": list(models), **fields}


def _image_node(model=_GPT, provider_id="stub", **settings):
    return {"id": "source", "type": "smart-image", "prompt": "A firefly", "createdBy": "agent",
            "agentNodeId": "actor", "runSettings": {"provider_id": provider_id, "model": model,
                                                       "routingMode": "manual", "ratio": "square", **settings}}


def _invalid_details(caught, field, options):
    assert caught.value.status_code == 400
    assert caught.value.detail["code"] == "INVALID_ARGUMENT"
    details = caught.value.detail["details"]
    assert details["field"] == f"runSettings.{field}"
    assert details["options"] == options
    return details


@pytest.fixture(autouse=True)
def forbid_image_spec_outbound(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("An image spec write must not dispatch a provider request")

    monkeypatch.setattr(main, "generate_ai_image", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)


@pytest.mark.parametrize("field,value", [
    ("resolution", "2K"), ("resolution", " 2k"), ("resolution", "2048x2048"), ("resolution", "custom"),
    ("quality", False), ("quality", "HIGH"), ("outputFormat", "jpg"), ("outputFormat", ["png"]),
    ("customSize", "2048x2048"), ("width", 2048), ("height", 2048), ("anglePreset", "front"),
])
def test_image_spec_write_uses_exact_ui_values(field, value):
    with pytest.raises(HTTPException) as caught:
        validate_patch({field: value})
    assert caught.value.status_code == 400
    assert caught.value.detail["code"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize("model,base_url,protocols,available", [
    ("gemini-nano-banana-3", "https://api.soonstudio.ai/v1", {}, True),
    ("gemini-nano-banana-3", "https://api.soonstudio.ai/v1", {"gemini-nano-banana-3": "openai"}, False),
    ("runware/google-gemini-nano-banana-3", "https://api.soonstudio.ai/v1", {}, False),
    ("gemini-nano-banana-2.1", "https://api.soonstudio.ai/v1", {}, False),
    (_GPT, "https://test.invalid/v1", {}, False),
])
def test_8k_is_a_proven_agent_tool_setting_only_on_the_native_route(model, base_url, protocols, available):
    providers = [_image_spec_provider(model, base_url=base_url, model_protocols=protocols)]
    patch = {"resolution": "8k"}
    assert validate_patch(patch) == patch
    node = _image_node(model)
    options = agent_image_spec_validation.validate_spec_patch(node, {}, providers, {}, options_for="resolution")
    assert "4k" in options
    assert ("8k" in options) is available
    if available:
        agent_image_spec_validation.validate_spec_patch(node, {}, providers, patch)
    else:
        with pytest.raises(HTTPException) as caught:
            agent_image_spec_validation.validate_spec_patch(node, {}, providers, patch)
        _invalid_details(caught, "resolution", options)


@pytest.mark.parametrize('model,protocols,formats', [
    ('gemini-nano-banana-3', {}, ['png', 'jpeg', 'webp']),
    ('gemini-nano-banana-3', {'gemini-nano-banana-3': 'openai'}, []),
    ('runware/google-gemini-nano-banana-3', {}, ['png', 'jpeg', 'webp']),
    ('gemini-nano-banana-2.1', {}, []),
])
def test_agent_output_format_options_follow_the_selected_nb3_route(monkeypatch, model, protocols, formats):
    provider = _image_spec_provider(model, base_url='https://api.soonstudio.ai/v1', model_protocols=protocols)
    monkeypatch.setattr(main, 'load_api_providers', lambda *, read_only: [provider] if read_only else pytest.fail('read_only required'))
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'offline')
    row, = list_agent_image_models()
    assert row['output_formats'] == formats
    node = _image_node(model)
    options = agent_image_spec_validation.validate_spec_patch(node, {}, [provider], {}, options_for='outputFormat')
    assert options == formats
    if formats:
        for fmt in formats:
            patch = {'outputFormat': fmt}
            agent_image_spec_validation.validate_spec_patch(node, {}, [provider], patch)
    else:
        with pytest.raises(HTTPException) as caught:
            agent_image_spec_validation.validate_spec_patch(node, {}, [provider], {'outputFormat': 'png'})
        _invalid_details(caught, 'outputFormat', [])


def test_auto_cannot_use_8k_to_narrow_the_agent_model_candidates():
    native, other = "gemini-nano-banana-3", "gemini-nano-banana-2.1"
    providers = [_image_spec_provider(native, other, base_url="https://api.soonstudio.ai/v1")]
    node = _image_node(native, routingMode="auto")
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(node, {}, providers, {"resolution": "8k"})
    _invalid_details(caught, "resolution", ["1k", "2k", "4k"])


def test_wire_filter_rejects_soon_quality_and_response_format(monkeypatch):
    soon = _image_spec_provider(_GPT, provider_id="soon", base_url="https://api.soonstudio.ai/v1",
                     model_request_modes={_GPT: "openai-json"})
    other = _image_spec_provider(_GPT, provider_id="other")
    active = [soon, other]
    monkeypatch.setattr(main, "load_api_providers", lambda *, read_only: active if read_only else pytest.fail("read_only required"))
    monkeypatch.setattr(main, "provider_env_key_value", lambda provider_id: "fixture-only-key")
    row = next(model for model in list_agent_image_models() if model["provider_id"] == "soon")
    assert row["qualities"] == row["output_formats"] == []
    assert {"qualities", "output_formats"} <= row["unknown_fields"].keys()
    for field, value in [("quality", "high"), ("quality", "auto"), ("outputFormat", "jpeg")]:
        node = _image_node(provider_id="soon", **{field: value})
        with pytest.raises(HTTPException) as caught:
            agent_image_spec_validation.validate_spec_patch(node, {}, active, {field: value})
        details = _invalid_details(caught, field, [])
        assert (details["provider_id"], details["model"]) == ("soon", _GPT)
        assert "不会发送" in caught.value.detail["message"]
    agent_image_spec_validation.validate_spec_patch(_image_node(provider_id="other", quality="high"), {}, active,
                                                   {"quality": "high"})


def test_route_errors_report_gpt_wire_options_not_catalog_only_values():
    providers = [_image_spec_provider(_GPT)]
    for field, value, options in [("quality", "auto", ["low", "medium", "high"]),
                                  ("resolution", "auto", ["1k", "2k", "4k"])]:
        with pytest.raises(HTTPException) as caught:
            agent_image_spec_validation.validate_spec_patch(_image_node(**{field: value}), {}, providers, {field: value})
        _invalid_details(caught, field, options)


def test_minimax_area_and_output_format_are_distinct_from_response_format(monkeypatch):
    provider = _image_spec_provider(_MINIMAX, protocol="minimax")
    monkeypatch.setattr(main, "load_api_providers", lambda *, read_only: [provider] if read_only else pytest.fail("read_only required"))
    monkeypatch.setattr(main, "provider_env_key_value", lambda provider_id: "fixture-only-key")
    [entry] = list_agent_image_models()
    assert entry["output_formats"] == ["png", "jpeg", "webp"]
    patch = {"resolution": "2k", "outputFormat": "jpeg"}
    agent_image_spec_validation.validate_spec_patch(_image_node(_MINIMAX, **patch), {}, [provider], patch)
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(_image_node(_MINIMAX, quality="high"), {}, [provider],
                                                       {"quality": "high"})
    _invalid_details(caught, "quality", [])


def test_unknown_catalog_or_unprovable_adapter_rejects_explicit_specs(monkeypatch):
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(_image_node("unknown", resolution="2k"), {},
                                                       [_image_spec_provider("unknown")], {"resolution": "2k"})
    _invalid_details(caught, "resolution", [])
    monkeypatch.setattr(agent_image_spec_validation, "agent_image_wire_fields", lambda *args, **kwargs: None)
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(_image_node(quality="medium"), {}, [_image_spec_provider(_GPT)],
                                                       {"quality": "medium"})
    _invalid_details(caught, "quality", [])


def test_raster_rewrite_cannot_pass_as_another_tier(monkeypatch):
    monkeypatch.setattr(agent_image_spec_validation, "agent_image_wire_fields",
                        lambda provider, model, size, quality, params, **kw:
                        {"size": "2048x2048" if params["resolution"] in {"2k", "4k"} else "1024x1024"})
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(_image_node(resolution="4k"), {}, [_image_spec_provider(_GPT)],
                                                       {"resolution": "4k"})
    _invalid_details(caught, "resolution", ["1k"])


def test_auto_intersects_checked_route_options_before_resolution_can_narrow_candidates():
    provider = _image_spec_provider("nano-banana", "nano-banana-hd", available_models={"image_models": ["unselected"]})
    node = _image_node("nano-banana", routingMode="auto", resolution="2k")
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(node, {}, [provider], {"resolution": "2k"})
    _invalid_details(caught, "resolution", [])
    assert "先指定" in caught.value.detail["hint"]
    node["runSettings"]["routingMode"] = "manual"
    agent_image_spec_validation.validate_spec_patch(node, {}, [provider], {"resolution": "2k"})
    provider["available_models"]["image_models"].append(provider["image_models"].pop())
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(node, {}, [provider], {"resolution": "2k"})
    _invalid_details(caught, "resolution", ["1k"])


def test_auto_excludes_candidates_that_cannot_use_the_effective_references():
    provider = _image_spec_provider(_GPT, "text2image", image_model_capabilities={
        "text2image": {"arbitrary_size": True, "arbitrary_aspect_ratio": True, "arbitrary_resolution": True}})
    node = _image_node(routingMode="auto", quality="high")
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(node, {}, [provider], {"quality": "high"})
    _invalid_details(caught, "quality", [])
    source = {"id": "reference", "type": "smart-image", "images": [{"asset_id": "a" * 64, "kind": "image"}]}
    canvas = {"nodes": [node, source], "connections": [{"from": source["id"], "to": node["id"], "kind": "input"}]}
    agent_image_spec_validation.validate_spec_patch(node, canvas, [provider], {"quality": "high"})
    with pytest.raises(HTTPException) as caught:
        agent_image_spec_validation.validate_spec_patch(node, canvas, [provider], {"quality": "high"},
                                                       reference_asset_ids=[])
    _invalid_details(caught, "quality", [])


def test_update_omitting_specs_never_revalidates_legacy_fields(monkeypatch):
    node = _image_node("legacy-model", resolution="old-tier", quality="old-quality", outputFormat="old-format")
    monkeypatch.setattr(main, "load_api_providers", lambda **kwargs: pytest.fail("legacy patch read providers"))
    updates, run_patch = agent_node_update.prepare_update_patch({"runSettings": {"count": 2}})
    before = deepcopy(node)
    fields, prev = agent_node_update.materialize_update_patch(node, updates, run_patch, canvas={"nodes": [node]})
    assert node == before
    assert fields["runSettings"] == {**before["runSettings"], "count": 2}
    assert prev == {"runSettings": {"count": None}}


def test_update_merges_explicit_specs_with_saved_route(monkeypatch):
    providers = [_image_spec_provider(_GPT)]
    monkeypatch.setattr(main, "load_api_providers", lambda *, read_only: providers if read_only else pytest.fail("read_only required"))
    node = _image_node(outputFormat="legacy")
    specs = {"resolution": "4k", "quality": "medium"}
    updates, run_patch = agent_node_update.prepare_update_patch({"runSettings": specs})
    fields, prev = agent_node_update.materialize_update_patch(node, updates, run_patch, canvas={"nodes": [node]})
    assert fields["runSettings"] == {**node["runSettings"], **specs}
    assert prev["runSettings"] == {"resolution": None, "quality": None}


def test_create_reports_batch_index_for_rejected_spec(monkeypatch):
    providers = [_image_spec_provider(_GPT, model_request_modes={_GPT: "openai-json"})]
    monkeypatch.setattr(main, "load_api_providers", lambda *, read_only: providers if read_only else pytest.fail("read_only required"))
    cards = [{"id": "blank", "type": "smart-image"}, _image_node(quality="high")]
    with pytest.raises(HTTPException) as caught:
        agent_node_create.validate_created_image_specs(cards, {"nodes": cards}, batch=True)
    assert _invalid_details(caught, "quality", [])["index"] == 1


def test_scoped_rest_writes_save_exact_supported_settings_and_reject_before_mutation(tmp_path, monkeypatch):
    providers = [_image_spec_provider(_GPT), _image_spec_provider(_GPT, provider_id="soon", model_request_modes={_GPT: "openai-json"}),
                 _image_spec_provider(_MINIMAX, provider_id="minimax", protocol="minimax")]
    monkeypatch.setattr(main, "load_api_providers", lambda *, read_only: providers if read_only else pytest.fail("read_only required"))
    monkeypatch.setattr(main, "provider_env_key_value", lambda provider_id: "fixture-only-key")
    store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
    pid = store.create_project("image spec writes")['id']
    actor = "actor"
    nodes = [{"id": actor, "type": "smart-agent"}, _image_node(),
             {**_image_node(provider_id="soon"), "id": "soon-source"},
             {**_image_node(_MINIMAX, "minimax"), "id": "minimax-source"}]
    store.apply_mutations(pid, [{"op": "upsert_node", "node": node} for node in nodes], base_revision=0)
    token = object()
    register_project_session(token, pid)
    try:
        with TestClient(main.app, base_url="http://localhost",
                        headers={"origin": "http://localhost", "X-Agent-Project": pid}) as web:
            def patch(node, specs):
                return web.patch(f"/api/projects/{pid}/canvas/nodes/{node}?agent_node_id={actor}",
                                 json={"runSettings": specs})

            for node, specs in [("source", {"resolution": "2k", "quality": "high"}),
                                ("minimax-source", {"resolution": "2k", "outputFormat": "jpeg"})]:
                response = patch(node, specs)
                assert response.status_code == 200, response.text
                saved = store.find_canvas_node(pid, node)["runSettings"]
                assert {key: saved[key] for key in specs} == specs
            before = store.canvas(pid)
            rejected = patch("soon-source", {"quality": "high"})
            assert rejected.status_code == 400, rejected.text
            assert rejected.json()["detail"]["details"]["options"] == []
            assert store.canvas(pid) == before

            url = f"/api/projects/{pid}/canvas/nodes"
            settings = {"provider_id": "stub", "model": _GPT, "resolution": "2k", "quality": "medium"}
            card = {"type": "smart-image", "prompt": "A firefly", "runSettings": settings}
            created = web.post(url, json={"agent_node_id": actor, "node": card})
            assert created.status_code == 200, created.text
            saved = store.find_canvas_node(pid, created.json()["node_id"])["runSettings"]
            assert saved == {**settings, "routingMode": "manual"}
            before = store.canvas(pid)
            rejected_card = {**card, "runSettings": {**settings, "provider_id": "soon"}}
            rejected = web.post(url, json={"agent_node_id": actor, "nodes": [card, rejected_card]})
            assert rejected.status_code == 400, rejected.text
            assert rejected.json()["detail"]["details"]["options"] == []
            assert rejected.json()["detail"]["details"]["index"] == 1
            assert store.canvas(pid) == before
    finally:
        unregister_project_session(token)
        store.close()
