"""#558 group reads through the real ASGI routes and saved project canvas."""
from io import BytesIO
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.services.agent_node_state import count_projected_group_images, project_group_node_detail
from firefly_projects import ProjectStore


@pytest.fixture
def saved_group_projection_558(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
    try:
        project = store.create_project("Synthetic group projection")["id"]
        asset_ids = []
        for color in ("red", "blue"):
            png = BytesIO()
            Image.new("RGB", (1, 1), color).save(png, format="PNG")
            record = store.import_media(project, png.getvalue(), f"{color}.png", "image/png")
            asset_ids.append(record["asset_id"])
        images = [{"asset_id": asset_id, "width": 1, "height": 1} for asset_id in asset_ids]
        store.apply_mutations(project, [
            {"op": "upsert_node", "node": node}
            for node in (
                {"id": "actor", "type": "smart-agent"},
                {"id": "filled", "type": "smart-group", "items": [], "images": images},
                {"id": "empty", "type": "smart-group", "items": [], "images": []},
                {"id": "repeat", "type": "smart-group", "items": [], "images": [
                    images[1], {**images[0], "private_fixture_value": "omit-me-558"}, images[1],
                ]},
                {"id": "reference-layout", "type": "smart-group", "layoutFrame": True, "refFrame": True},
                {"id": "chat-layout", "type": "smart-group", "layoutFrame": True, "chatFrame": True},
                {"id": "image-control", "type": "smart-image", "images": [images[0]]},
            )
        ], base_revision=0)
        store.flush(project)
        # Avoid the app lifespan: this exercises ASGI dispatch without starting providers or listening on a port.
        client = TestClient(main.app, base_url="http://127.0.0.1")
        try:
            yield client, store, project, asset_ids
        finally:
            client.close()
    finally:
        store.close()


def group_projection_mcp_558(client, project, name, arguments):
    response = client.post("/api/mcp", params={"project": project, "caller": "hosted", "node": "actor"},
                           json={"jsonrpc": "2.0", "id": 558, "method": "tools/call",
                                 "params": {"name": name, "arguments": arguments}})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


@pytest.mark.parametrize("options", [{}, {"query": "absent", "type": "smart-image", "limit": 1}],
                         ids=["legacy", "expanded"])
def test_group_projection_558_list_distinguishes_two_assets_from_empty(saved_group_projection_558, options):
    client, store, project, asset_ids = saved_group_projection_558
    before = store.canvas(project)
    response = client.get(f"/api/projects/{project}/canvas/nodes", params=options)
    assert response.status_code == 200, response.text
    body = response.json()
    groups = {group["id"]: group for group in body["groups"]}
    assert groups["filled"]["items"] == groups["empty"]["items"] == []
    assert {key: groups[key].get("image_count") for key in ("filled", "empty", "repeat")} == {
        "filled": 2, "empty": 0, "repeat": 3,
    }
    assert all("images" not in row and "image_count" not in row for row in body["nodes"])
    assert all("images" not in row for row in body["groups"])
    assert all(asset_id not in response.text for asset_id in asset_ids)
    assert group_projection_mcp_558(client, project, "canvas.list_nodes", options) == body
    assert store.canvas(project) == before


def test_group_projection_558_list_preserves_reference_flag_but_excludes_chat_layout(saved_group_projection_558):
    client, _, project, _ = saved_group_projection_558
    response = client.get(f"/api/projects/{project}/canvas/nodes", params={"fields": "summary"})
    assert response.status_code == 200, response.text
    body = response.json()
    groups = {group["id"]: group for group in body["groups"]}
    assert groups["reference-layout"]["refFrame"] is groups["reference-layout"].get("layoutFrame") is True
    assert groups["chat-layout"]["chatFrame"] is True
    assert "layoutFrame" not in groups["chat-layout"]
    assert all({"prompt_preview", "refs", "run"}.isdisjoint(row) for row in body["nodes"])


def test_group_projection_558_detail_contains_only_asset_ids_in_occurrence_order(saved_group_projection_558):
    client, store, project, (first, second) = saved_group_projection_558
    before = store.canvas(project)
    prefix = f"/api/projects/{project}/canvas/nodes"
    for group, assets in {"filled": [first, second], "empty": [], "repeat": [second, first, second]}.items():
        response = client.get(f"{prefix}/{group}")
        assert response.status_code == 200, response.text
        actual = response.json()
        saved = next(node for node in before["nodes"] if node["id"] == group)
        assert actual == {**saved, "images": [{"asset_id": asset_id} for asset_id in assets]}
        assert group_projection_mcp_558(client, project, "canvas.get_node", {"node_id": group}) == actual
    for control in ("reference-layout", "image-control"):
        response = client.get(f"{prefix}/{control}")
        assert response.status_code == 200, response.text
        saved = next(node for node in before["nodes"] if node["id"] == control)
        if control == "reference-layout":
            assert "images" not in saved
        assert response.json() == saved
        assert group_projection_mcp_558(client, project, "canvas.get_node", {"node_id": control}) == saved
    assert store.canvas(project) == before


def test_group_projection_558_legacy_urls_count_without_leaking_detail():
    image_url = "https://example.invalid/legacy.png?token=private-fixture-558"
    group = {"id": "legacy", "type": "smart-group", "images": [
        {"asset_id": "asset-one", "url": image_url}, {"url": image_url}, {"asset_id": "asset-one"},
        None, "not-an-image", {}, {"url": " "}, {"asset_id": image_url}, {"asset_id": 1},
    ]}
    assert count_projected_group_images(group) == 3
    assert project_group_node_detail(group)["images"] == [{"asset_id": "asset-one"}] * 2
    assert group["images"][0]["url"] == image_url
    assert count_projected_group_images({**group, "images": {"asset_id": "asset-one"}}) == 0
