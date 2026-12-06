from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import socket
from threading import local

import httpx
import pytest
from fastapi.testclient import TestClient


ORIGIN = "http://127.0.0.1"
UPSTREAM = "https://provider.invalid/v1"
PROVIDER = "fixture-607"
MODEL = "fixture-square"
NODE = "image-result"
PROMPT = "Draw an offline test square"
API_KEY = "sk-fixture607"
BODY_SECRET = "secret607"
REASON_MARKER = "原始原因"
UPSTREAM_TASK = "task-fixture-607"
UNKNOWN = ("UNKNOWN", "生成失败", "已标红；请检查生成记录后决定下一步。")


def deny_outbound(monkeypatch, transport):
    attempted = []

    def denied(*args, **kwargs):
        attempted.append(args)
        raise AssertionError("real outbound traffic is not allowed")

    original_pair = socket.socketpair
    original_connect = socket.socket.connect
    state = local()

    def socketpair(*args, **kwargs):
        # Windows asyncio can implement its wakeup socketpair with an internal loopback connection.
        state.in_socketpair = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            state.in_socketpair = False

    def connect(sock, address):
        if getattr(state, "in_socketpair", False) and address[0] in ("127.0.0.1", "::1"):
            return original_connect(sock, address)
        return denied(address)

    async def mock_http_request(_transport, request):
        return await transport.handle_async_request(request)

    monkeypatch.setattr(socket, "socketpair", socketpair)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    monkeypatch.setattr(socket.socket, "sendto", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", denied)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", mock_http_request)
    return attempted


@pytest.fixture
def browser_image_failure_run_607(tmp_path, monkeypatch):
    def run(post_reply, *, poll_reply=None):
        exchange = [("POST", f"{UPSTREAM}/images/generations", post_reply)]
        if poll_reply is not None:
            exchange.append(("GET", f"{UPSTREAM}/images/tasks/{UPSTREAM_TASK}", poll_reply))
        seen = []

        def reply(request):
            actual = (request.method, str(request.url))
            seen.append(actual)
            index = len(seen) - 1
            assert index < len(exchange) and actual == exchange[index][:2], seen
            assert request.headers["Authorization"] == f"Bearer {API_KEY}"
            if request.method == "POST":
                body = json.loads(request.content)
                assert (body["model"], body["prompt"], body["n"]) == (MODEL, PROMPT, 1)
            return exchange[index][2]

        attempted = deny_outbound(monkeypatch, httpx.MockTransport(reply))
        import main
        from app import core
        from app.routers import api_project_library as router
        from app.services import generation
        from firefly_projects import ProjectStore

        providers = [{
            "id": PROVIDER, "name": "Fixture", "enabled": True, "protocol": "openai",
            "base_url": UPSTREAM, "image_models": [MODEL],
            "image_model_capabilities": {MODEL: {
                "sizes": ["1024x1024"], "media_types": ["image"],
                "aspect_ratios": ["1:1"], "resolutions": ["1k"], "max_reference_images": 0,
            }},
        }]
        monkeypatch.setattr(main, "load_api_providers", lambda: providers)
        monkeypatch.setattr(main, "provider_env_key_value", lambda _provider: API_KEY)
        monkeypatch.setattr(generation, "load_upstream_direct", lambda: False)
        tasks = {}
        for module in (main, core, router):
            monkeypatch.setattr(module, "CANVAS_TASKS", tasks)
        monkeypatch.setattr(router, "PROJECT_IMAGE_GENERATION_FUTURES", {})
        monkeypatch.setattr(router, "PROJECT_IMAGE_GENERATION_ORPHANS", {})

        root = tmp_path / "projects"
        with (
            closing(ProjectStore(root, snapshot_delay=0)) as store,
            closing(TestClient(main.app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as client,
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
            monkeypatch.setattr(core, "PROJECT_IMAGE_GENERATION_EXECUTOR", worker)
            project_id = store.create_project("Issue 607 offline")["id"]
            store.apply_mutations(project_id, [{
                "op": "upsert_node", "node": {"id": NODE, "type": "smart-image", "images": []},
            }], base_revision=0)
            start = client.post(f"/api/project-library/{project_id}/image-generation-tasks", json={
                "prompt": PROMPT, "provider_id": PROVIDER, "model": MODEL,
                "result_node_id": NODE, "idempotency_key": "browser:607:offline", "base_revision": 1,
            })
            assert start.status_code == 202, start.text
            task_id = start.json()["task_id"]
            url = f"/api/project-library/{project_id}/image-generation-tasks/{task_id}?recover=0"
            worker.shutdown(wait=True)
            live = client.get(url)
            assert live.status_code == 200, live.text
            store.flush(project_id)

        # Prove the response can be reconstructed from disk, not just copied out of the task registry.
        with main.CANVAS_TASK_LOCK:
            assert tasks.pop(task_id)["status"] == "failed"
        with (
            closing(ProjectStore(root, snapshot_delay=0)) as reopened,
            closing(TestClient(main.app, base_url=ORIGIN, headers={"Origin": ORIGIN})) as client,
        ):
            monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", reopened)
            canvas = reopened.open_project(project_id)["canvas"]
            durable, = [row for row in canvas["history"] if row.get("task_id") == task_id]
            cold = client.get(url)
            assert cold.status_code == 200, cold.text

        assert attempted == []
        assert seen == [row[:2] for row in exchange]
        returned = (live.json(), cold.json())
        for snapshot in returned:
            assert snapshot["status"] == "failed"
            assert snapshot["result"]["history_recorded"] is True
        return durable, returned

    return run


def provider_error(status, message, *, code=None):
    return httpx.Response(status, json={"error": {
        "message": f"{message}，{REASON_MARKER} token={BODY_SECRET} {API_KEY}",
        **({"code": code} if code is not None else {}),
    }})


@pytest.mark.parametrize(("reply", "expected", "reason_markers", "secrets"), [
    pytest.param(
        provider_error(402, "余额不足"),
        ("QUOTA_EXHAUSTED", "服务商额度用尽", "已暂停剩余生成；请充值或更换服务商。"),
        ("余额不足", REASON_MARKER), (API_KEY, BODY_SECRET), id="quota-402",
    ),
    pytest.param(
        provider_error(429, "额度不足", code="insufficient_quota"),
        ("QUOTA_EXHAUSTED", "服务商额度用尽", "已暂停剩余生成；请充值或更换服务商。"),
        ("额度不足", REASON_MARKER), (API_KEY, BODY_SECRET), id="quota-429",
    ),
    pytest.param(
        provider_error(401, "密钥错误"),
        ("INVALID_API_KEY", "服务商密钥无效", "已暂停剩余生成；请检查服务商密钥。"),
        ("密钥错误", REASON_MARKER), (API_KEY, BODY_SECRET), id="bad-key-401",
    ),
    pytest.param(
        provider_error(400, "内容审核拒绝", code="moderation"),
        ("CONTENT_REJECTED", "服务商拒绝了提示词", "提示词未被改写；请用户检查服务商内容政策。"),
        ("内容审核拒绝", REASON_MARKER), (API_KEY, BODY_SECRET), id="moderation",
    ),
    pytest.param(
        provider_error(422, "不支持该尺寸"),
        ("INVALID_PARAMS", "服务商不支持生成参数", "请检查模型支持的比例或尺寸。"),
        ("不支持该尺寸", REASON_MARKER), (API_KEY, BODY_SECRET), id="params",
    ),
    pytest.param(
        provider_error(400, "一般故障"), UNKNOWN, ("一般故障", REASON_MARKER),
        (API_KEY, BODY_SECRET), id="unclassified-rejection",
    ),
    pytest.param(
        httpx.Response(200, text=f"{REASON_MARKER} token={BODY_SECRET}"),
        UNKNOWN, ("图片接口返回非 JSON 响应（状态 200）", REASON_MARKER),
        (BODY_SECRET,), id="non-json",
    ),
    pytest.param(
        httpx.Response(200, json={"data": []}), UNKNOWN,
        ("生图接口没有返回图片数据",), (), id="empty-data",
    ),
])
def test_confirmed_browser_failure_survives_restart(browser_image_failure_run_607, reply, expected, reason_markers, secrets):
    durable, returned = browser_image_failure_run_607(reply)
    records = (durable, *(snapshot["result"]["history_record"] for snapshot in returned))
    for record in records:
        assert record["status"] == "failed"
        assert not record.get("submission_unknown")
        assert record["error"] == durable["error"]
        assert all(marker in record["error"] for marker in reason_markers), record["error"]
        assert not any(secret in record["error"] for secret in secrets)
    assert not any(snapshot.get("submission_unknown") for snapshot in returned)
    code, message, hint = expected
    for record in records:
        assert record.get("failure") == {"code": code, "message": message, "hint": hint}


def test_poll_auth_failure_does_not_classify_accepted_browser_submission(browser_image_failure_run_607):
    durable, returned = browser_image_failure_run_607(
        httpx.Response(200, json={"task_id": UPSTREAM_TASK}),
        poll_reply=provider_error(401, "密钥错误"),
    )
    records = (durable, *(snapshot["result"]["history_record"] for snapshot in returned))
    for record in records:
        assert record["status"] == "failed"
        assert record["submission_unknown"] is True
        assert record["upstream_task_id"] == UPSTREAM_TASK
        assert not record.get("failure")
        assert "无法确认服务商是否已完成生成" in record["error"]
        assert not any(secret in record["error"] for secret in (API_KEY, BODY_SECRET))
    assert all(snapshot["submission_unknown"] for snapshot in returned)
