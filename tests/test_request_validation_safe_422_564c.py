"""Regression coverage for the public validation response (#564 C)."""
import asyncio
import json

import pytest
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from starlette.requests import Request


@pytest.fixture(name='client')
def _validation_client_564():
    import main

    # No lifespan or listening socket: these requests exercise routing and validation only.
    return TestClient(main.app, base_url='http://localhost', headers={'Origin': 'http://localhost'},
                      raise_server_exceptions=False)


def assert_safe_422(response, *private_values):
    assert response.status_code == 422
    assert response.headers['content-type'] == 'application/json'
    raw = response.content if hasattr(response, 'content') else response.body
    payload = json.loads(raw)
    assert set(payload) == {'detail', 'errors'}
    assert isinstance(payload['detail'], str) and payload['detail']
    assert payload['errors']
    for error in payload['errors']:
        assert set(error) == {'loc', 'type', 'msg'}
        assert isinstance(error['loc'], list)
        assert all(type(part) in (str, int) for part in error['loc'])
        assert isinstance(error['type'], str) and error['type']
        assert isinstance(error['msg'], str) and error['msg']
    for value in private_values:
        assert value not in raw
    return payload


def test_bad_query_value_retains_parameter_location(client):
    response = client.get('/api/search/projects', params={'q': 'sample', 'limit': 'sample query value'})

    payload = assert_safe_422(response, b'sample query value')
    assert payload['errors'][0]['loc'] == ['query', 'limit']
    assert payload['errors'][0]['type'] == 'int_parsing'


def test_nested_body_values_do_not_leave_the_validation_handler(client):
    response = client.patch('/api/global-settings/preferences', json={
        'chat_dock_enabled': {'choices': ['sample nested body value']},
    })

    payload = assert_safe_422(response, b'sample nested body value', b'choices')
    assert payload['errors'][0]['loc'] == ['body', 'chat_dock_enabled']
    assert payload['errors'][0]['type'] == 'bool_type'


def test_malformed_json_returns_a_structured_error_without_document_content(client):
    response = client.patch('/api/global-settings/preferences',
                            content=b'{"theme":"sample incomplete document"',
                            headers={'Content-Type': 'application/json'})

    payload = assert_safe_422(response, b'sample incomplete document')
    error = payload['errors'][0]
    assert error['loc'][0] == 'body'
    assert error['type'] == 'json_invalid'


def test_dynamic_body_key_is_not_a_public_field_location(client):
    response = client.patch('/api/asset-classification-prompt', json={
        'sample_dictionary_key': ['sample dictionary value'],
    })

    payload = assert_safe_422(response, b'sample_dictionary_key', b'sample dictionary value')
    assert payload['errors'][0]['loc'][0] == 'body'
    assert payload['errors'][0]['type'] == 'string_type'


@pytest.mark.parametrize(('overlong', 'friendly_text'), [
    (False, '提示词格式不正确：String should have at least 1 character'),
    (True, '提示词过长：当前内容超过后端上限 {limit} 个字符。'),
])
def test_prompt_constraints_keep_friendly_detail_and_nested_locations(client, monkeypatch, overlong, friendly_text):
    from app.core import ONLINE_IMAGE_PROMPT_MAX_LENGTH
    from app.routers import api_online_image

    async def unexpected_generation(*args, **kwargs):
        pytest.fail('Invalid data must not reach image generation')

    monkeypatch.setattr(api_online_image, 'build_online_image_result', unexpected_generation)
    prompt = ('sample long prompt ' + 'x' * ONLINE_IMAGE_PROMPT_MAX_LENGTH) if overlong else ''
    response = client.post('/api/online-image', json={
        'prompt': prompt, 'reference_images': [{'url': ['sample nested URL value']}],
    })

    payload = assert_safe_422(response, b'sample long prompt', b'sample nested URL value')
    assert friendly_text.format(limit=ONLINE_IMAGE_PROMPT_MAX_LENGTH) in payload['detail']
    assert [error['loc'] for error in payload['errors']] == [
        ['body', 'prompt'], ['body', 'reference_images', 0, 'url'],
    ]


@pytest.mark.parametrize('sample', [b'sample unit bytes', b'sample unit bytes\xff'])
def test_direct_handler_does_not_serialize_bytes_or_validator_text(sample):
    from main import request_validation_exception_handler

    detail = {'type': 'value_error', 'loc': ('body', sample), 'msg': repr(sample),
              'input': {'items': [sample]}, 'ctx': {'error': ValueError(sample), 'nested': [sample]}}
    other = {'type': sample, 'loc': ('body',), 'msg': sample, 'input': sample,
             'ctx': {'limit_value': {'items': [sample]}}}
    exc = RequestValidationError([detail, other], body=sample)
    request = Request({'type': 'http', 'method': 'POST', 'path': '/'})

    response = asyncio.run(request_validation_exception_handler(request, exc))

    payload = assert_safe_422(response, b'sample unit bytes')
    assert len(payload['errors']) == 2
