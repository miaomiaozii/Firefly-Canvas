"""#735: the last two coroutines that validated a downloaded image on the event loop thread.

Same evidence as #722: the thread that ran each step, not loop latency.
"""
import asyncio
import base64
import threading
from pathlib import Path

import pytest

from app import core
from app.services import generation
from app.services.local_edit_provider import download_local_edit_result
from tests.test_alpha_off_loop_722 import (  # noqa: F401
    _cancel_while_held, _holding_file, _on_loop, _placement, _rgba_png, step_threads)

_RESULT_URL = 'https://w735.invalid/result.png'


@pytest.fixture
def upstream_result(tmp_path, monkeypatch):
    """Result URLs download the transparent PNG; saved outputs land in tmp_path."""
    async def download(value, temporary_path, timeout, **_):
        temporary_path.write_bytes(_rgba_png())

    monkeypatch.setattr(generation, '_download_generation_asset', download)
    monkeypatch.setattr(generation._svc, 'output_path_for', lambda filename, _category='output': str(tmp_path / filename))
    return tmp_path


@pytest.mark.parametrize('source', ['b64', 'url'])
def test_735_saved_output_is_validated_off_the_loop_thread(step_threads, upstream_result, source):
    image = {'type': 'b64', 'value': base64.b64encode(_rgba_png()).decode()} if source == 'b64' else {
        'type': 'url', 'value': _RESULT_URL}

    loop_thread, url = asyncio.run(_on_loop(generation.save_ai_image_to_output(image)))

    assert _placement(step_threads, loop_thread) == {'validate': ['worker']}
    saved, = upstream_result.iterdir()
    assert saved.read_bytes() == _rgba_png() and url.endswith(saved.name)


def test_735_cancelled_save_deletes_its_temp_file_after_the_worker_exits(upstream_result, monkeypatch):
    held, release = threading.Event(), threading.Event()
    step, paths = _holding_file(core.validate_generated_image, held, release)
    monkeypatch.setattr(generation, 'validate_generated_image', step)

    async def run_case():
        task = asyncio.create_task(generation.save_ai_image_to_output({'type': 'url', 'value': _RESULT_URL}))
        return await _cancel_while_held(task, held, release)

    finished_early, outcome = asyncio.run(run_case())

    assert not finished_early, f'cancellation finished while a worker still held the temp file: {outcome!r}'
    assert isinstance(outcome, asyncio.CancelledError), repr(outcome)
    assert paths and list(upstream_result.iterdir()) == []


def test_735_local_edit_result_is_validated_and_read_off_the_loop_thread(step_threads, upstream_result, monkeypatch):
    reads = []
    real_read = Path.read_bytes

    def read_bytes(self):
        if self.name == 'model-result':
            reads.append(threading.get_ident())
        return real_read(self)

    monkeypatch.setattr(Path, 'read_bytes', read_bytes)

    loop_thread, content = asyncio.run(_on_loop(download_local_edit_result(_RESULT_URL)))

    assert _placement({**step_threads, 'read': reads}, loop_thread) == {'validate': ['worker'], 'read': ['worker']}
    assert content == _rgba_png()


def test_735_cancelled_local_edit_download_removes_its_temp_dir_after_the_worker_exits(upstream_result, monkeypatch):
    held, release = threading.Event(), threading.Event()
    step, paths = _holding_file(core.validate_generated_image, held, release)
    monkeypatch.setattr(generation, 'validate_generated_image', step)

    async def run_case():
        task = asyncio.create_task(download_local_edit_result(_RESULT_URL))
        return await _cancel_while_held(task, held, release)

    finished_early, outcome = asyncio.run(run_case())

    assert not finished_early, f'cancellation finished while a worker still held the result file: {outcome!r}'
    assert isinstance(outcome, asyncio.CancelledError), repr(outcome)
    assert paths and not paths[0].parent.exists()
