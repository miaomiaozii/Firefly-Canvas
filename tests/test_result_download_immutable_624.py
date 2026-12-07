import asyncio
import gzip
import json

import httpx
import pytest

from app.services import result_downloads as rd
from firefly_projects import ProjectStoreError


_PAYLOAD_624 = b'0123456789'
_PREFIX_624 = _PAYLOAD_624[:4]
_URL_624 = 'https://fixture.invalid/result'
_HEADERS_624 = {'content-length': '10', 'accept-ranges': 'bytes',
                'cache-control': 'public, max-age=5184000, immutable'}


class ImmutableDownloadBody624(httpx.AsyncByteStream):
    def __init__(self, body, *, fail=False):
        self.body, self.fail = body, fail

    async def __aiter__(self):
        yield self.body
        if self.fail:
            raise httpx.ReadError('injected disconnect')


def _download_trial_624(path, state, handler):
    async def resolve(url):
        assert url.startswith('https://fixture.invalid/')
        return url, {}, {}

    def factory(**opts):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **opts)

    asyncio.run(rd.stream_result(_URL_624, path, state, lambda: None, client_factory=factory, resolve=resolve))


def _seed_partial_624(path, headers, *, prefix=_PREFIX_624):
    state = {}

    def response(request):
        assert request.method == 'GET' and 'range' not in request.headers
        return httpx.Response(200, headers=headers, stream=ImmutableDownloadBody624(prefix, fail=True))

    with pytest.raises(httpx.ReadError):
        _download_trial_624(path, state, response)
    assert path.stat().st_size > 0
    return json.loads(json.dumps(state))


@pytest.mark.parametrize('cache', ['public, max-age=5184000, immutable', 'Max-Age=60, IMMUTABLE'])
def test_immutable_result_resumes_without_if_range_624(tmp_path, cache):
    path = tmp_path / 'result.part'
    state = _seed_partial_624(path, {**_HEADERS_624, 'cache-control': cache})
    assert path.read_bytes() == _PREFIX_624
    state['downloaded_bytes'] = 0

    def ranged(request):
        assert request.method == 'GET' and request.headers.get('range') == 'bytes=4-'
        assert 'if-range' not in request.headers
        assert request.headers.get('accept-encoding') == 'identity'
        return httpx.Response(206, headers={'content-range': 'bytes 4-9/10', 'content-length': '6'},
                              stream=ImmutableDownloadBody624(_PAYLOAD_624[4:]))

    _download_trial_624(path, state, ranged)
    assert path.read_bytes() == _PAYLOAD_624


@pytest.mark.parametrize(('change', 'prefix'), [
    ({'cache-control': 'public'}, _PREFIX_624),
    ({'cache-control': 'private, x-immutable'}, _PREFIX_624),
    ({'cache-control': 'extension="a, immutable, b"'}, _PREFIX_624),
    ({'cache-control': 'immutable=yes'}, _PREFIX_624),
    ({'accept-ranges': 'none'}, _PREFIX_624),
    ({'content-length': None}, _PREFIX_624),
    ({'content-encoding': 'gzip', 'content-length': '24'}, gzip.compress(_PREFIX_624, mtime=0)),
    ({'etag': 'W/"fixture"'}, _PREFIX_624),
])
def test_immutable_ineligible_representation_restarts_624(tmp_path, change, prefix):
    path = tmp_path / 'result.part'
    headers = {k: v for k, v in {**_HEADERS_624, **change}.items() if v is not None}
    state = _seed_partial_624(path, headers, prefix=prefix)

    def full(request):
        assert request.method == 'GET' and 'range' not in request.headers
        return httpx.Response(200, headers=_HEADERS_624, stream=ImmutableDownloadBody624(_PAYLOAD_624))

    _download_trial_624(path, state, full)
    assert path.read_bytes() == _PAYLOAD_624


def test_immutable_resume_follows_same_validated_redirect_624(tmp_path):
    path = tmp_path / 'result.part'
    state = {}
    seen = []

    def redirecting(request):
        range_header = request.headers.get('range')
        seen.append((request.url.path, range_header))
        if request.url.path == '/result':
            return httpx.Response(302, headers={'location': '/asset'})
        if not range_header:
            return httpx.Response(200, headers=_HEADERS_624,
                                  stream=ImmutableDownloadBody624(_PREFIX_624, fail=True))
        return httpx.Response(206, headers={'content-range': 'bytes 4-9/10', 'content-length': '6'},
                              stream=ImmutableDownloadBody624(_PAYLOAD_624[4:]))

    with pytest.raises(httpx.ReadError):
        _download_trial_624(path, state, redirecting)
    _download_trial_624(path, state, redirecting)
    assert seen == [('/result', None), ('/asset', None), ('/result', 'bytes=4-'), ('/asset', 'bytes=4-')]
    assert path.read_bytes() == _PAYLOAD_624


def test_immutable_206_cannot_rebind_to_another_redirect_target_624(tmp_path):
    path = tmp_path / 'result.part'
    state = _seed_partial_624(path, _HEADERS_624)
    requests = []

    def changed(request):
        requests.append(request.url.path)
        if request.url.path == '/result':
            return httpx.Response(302, headers={'location': '/changed'})
        assert request.headers.get('range') == 'bytes=4-'
        return httpx.Response(206, headers={'content-range': 'bytes 4-9/10', 'content-length': '6'},
                              stream=ImmutableDownloadBody624(b'abcdef'))

    with pytest.raises(ProjectStoreError, match='结果续传校验失败'):
        _download_trial_624(path, state, changed)
    assert requests == ['/result', '/changed'] and not path.exists()


def test_immutable_206_length_change_discards_prefix_624(tmp_path):
    path = tmp_path / 'result.part'
    state = _seed_partial_624(path, _HEADERS_624)

    def changed(request):
        assert request.headers.get('range') == 'bytes=4-'
        return httpx.Response(206, headers={'content-range': 'bytes 4-10/11', 'content-length': '7'},
                              stream=ImmutableDownloadBody624(b'ABCDEFG'))

    with pytest.raises(ProjectStoreError, match='结果续传范围不匹配'):
        _download_trial_624(path, state, changed)
    assert not path.exists() and state['downloaded_bytes'] == 0

    def full(request):
        assert 'range' not in request.headers
        return httpx.Response(200, headers={'content-length': '11'}, stream=ImmutableDownloadBody624(b'0123ABCDEFG'))

    _download_trial_624(path, state, full)
    assert path.read_bytes() == b'0123ABCDEFG'


def test_immutable_200_replaces_instead_of_appending_624(tmp_path):
    path = tmp_path / 'result.part'
    state = _seed_partial_624(path, _HEADERS_624)

    def replacement(request):
        assert request.headers.get('range') == 'bytes=4-'
        return httpx.Response(200, headers={'content-length': '11'}, stream=ImmutableDownloadBody624(b'0123ABCDEFG'))

    _download_trial_624(path, state, replacement)
    assert path.read_bytes() == b'0123ABCDEFG'
