import asyncio
import base64
import threading
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

import main
from app import core
from app.services import generation, image_transport
from tests.test_alpha_off_loop_722 import (  # noqa: F401
    _cancel_while_held, _holding_file, _on_loop, _placement, archive_host)
from tests.test_decode_off_loop_735 import _B64_RESULT, _RESULT_URL, upstream_result  # noqa: F401
from tests.test_project_video_generation import small_structural_mp4


@pytest.fixture
def remote_video(monkeypatch):
    url = 'https://video.invalid/result.mp4'
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=small_structural_mp4()))
    monkeypatch.setattr(httpx, 'AsyncClient', partial(httpx.AsyncClient, transport=transport))
    monkeypatch.setattr(image_transport, 'shared_tls_context', AsyncMock(return_value=True))
    monkeypatch.setattr(generation, 'ensure_public_generation_target', AsyncMock(return_value=(url, {}, {})))
    return {'type': 'url', 'value': url}


@pytest.mark.parametrize('source', ['b64', 'local', 'remote'])
def test_743_video_archive_validates_off_loop(source, archive_host, remote_video, tmp_path, monkeypatch):
    video = remote_video
    if source == 'b64':
        video = {'type': 'b64', 'value': base64.b64encode(small_structural_mp4()).decode()}
    elif source == 'local':
        local = tmp_path / 'local.mp4'
        local.write_bytes(small_structural_mp4())
        monkeypatch.setattr(main, 'output_file_from_url', lambda _: local)
        video = {'type': 'url', 'value': '/output/local.mp4'}

    threads = []

    def validate(data):
        threads.append(threading.get_ident())
        return core.validate_generated_video(data)

    monkeypatch.setattr(generation, 'validate_generated_video', validate)
    loop, output = asyncio.run(_on_loop(generation.archive_project_generated_video('p743', video, 0)))

    assert _placement({'validate': threads}, loop) == {'validate': ['worker']}
    assert output['mime_type'] == 'video/mp4'


def test_743_cancelled_video_archive_waits_for_temp_file_reader(archive_host, remote_video, monkeypatch):
    held, release = threading.Event(), threading.Event()
    validate, paths = _holding_file(core.validate_generated_video, held, release)
    monkeypatch.setattr(generation, 'validate_generated_video', validate)

    async def run_case():
        task = asyncio.create_task(generation.archive_project_generated_video('p743', remote_video, 0))
        return await _cancel_while_held(task, held, release)

    early, outcome = asyncio.run(run_case())

    assert not early, repr(outcome)
    assert isinstance(outcome, asyncio.CancelledError)
    assert paths and not paths[0].exists()


@pytest.mark.parametrize('source', ['url', 'b64'])
@pytest.mark.parametrize('failure', [asyncio.CancelledError, OSError])
def test_743_image_cleanup_preserves_original_failure(source, failure, upstream_result, monkeypatch, caplog):
    original = failure('original failure')
    if source == 'b64':
        image = dict(_B64_RESULT)
        monkeypatch.setattr(generation, 'open', Mock(side_effect=original), raising=False)
    else:
        image = {'type': 'url', 'value': _RESULT_URL}
        monkeypatch.setattr(generation, '_download_generation_asset', AsyncMock(side_effect=original))

    def denied(path, **kwargs):
        assert path.parent == upstream_result
        raise PermissionError('cleanup denied')

    monkeypatch.setattr(Path, 'unlink', denied)
    with pytest.raises(failure, match='original failure'):
        asyncio.run(generation.save_ai_image_to_output(image))
    assert 'cleanup denied' in caplog.text
