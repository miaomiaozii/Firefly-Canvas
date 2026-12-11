"""#735: coroutines that decoded, validated, read or wrote a whole image file on the event loop thread.

Same evidence as #722: the thread that ran each step, not loop latency.
"""
import asyncio
import base64
import errno
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from app import core
from app.services import generation
from app.services.local_edit_provider import download_local_edit_result
from tests.test_alpha_off_loop_722 import (  # noqa: F401
    _cancel_while_held, _holding_file, _on_loop, _placement, _rgba_png, archive_host, step_threads)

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


_B64_RESULT = {'type': 'b64', 'value': base64.b64encode(_rgba_png()).decode()}


@pytest.fixture
def output_writes(monkeypatch):
    """Wraps every file generation opens for writing; `wrap(handle)` may replace the handle."""
    seen = {'threads': [], 'wrap': lambda handle: handle}

    def watched_open(path, mode='r', *args, **kwargs):
        handle = open(path, mode, *args, **kwargs)
        if 'w' not in mode:
            return handle
        seen['threads'].append(threading.get_ident())
        return seen['wrap'](handle)

    monkeypatch.setattr(generation, 'open', watched_open, raising=False)
    return seen


@pytest.fixture
def decodes(monkeypatch):
    """Thread of every base64.b64decode call; the real result is kept."""
    threads = []
    real_decode = base64.b64decode

    def decode(*args, **kwargs):
        threads.append(threading.get_ident())
        return real_decode(*args, **kwargs)

    monkeypatch.setattr(base64, 'b64decode', decode)
    return threads


def test_735_base64_output_is_decoded_validated_and_written_off_the_loop_thread(
        step_threads, upstream_result, output_writes, decodes):
    loop_thread, url = asyncio.run(_on_loop(generation.save_ai_image_to_output(dict(_B64_RESULT))))

    seen = {**step_threads, 'decode': decodes, 'write': output_writes['threads']}
    assert _placement(seen, loop_thread) == {'validate': ['worker'], 'decode': ['worker'], 'write': ['worker']}
    saved, = upstream_result.iterdir()
    assert saved.read_bytes() == _rgba_png() and url.endswith(saved.name)


class _DiskFullAfterHalf:
    def __init__(self, handle):
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.handle.close()

    def write(self, data):
        self.handle.write(data[:len(data) // 2])
        self.handle.flush()
        raise OSError(errno.ENOSPC, 'No space left on device')


def test_735_base64_save_that_fails_mid_write_leaves_no_file(upstream_result, output_writes):
    output_writes['wrap'] = _DiskFullAfterHalf

    with pytest.raises(OSError) as failure:
        asyncio.run(generation.save_ai_image_to_output(dict(_B64_RESULT)))

    assert failure.value.errno == errno.ENOSPC
    assert output_writes['threads'] and list(upstream_result.iterdir()) == []


def test_735_cancelled_base64_save_deletes_its_file_after_the_worker_exits(upstream_result, output_writes):
    held, release = threading.Event(), threading.Event()

    def hold(handle):
        held.set()
        if not release.wait(10):
            handle.close()
            raise AssertionError('the test never released the worker')
        return handle

    output_writes['wrap'] = hold

    async def run_case():
        task = asyncio.create_task(generation.save_ai_image_to_output(dict(_B64_RESULT)))
        return await _cancel_while_held(task, held, release)

    finished_early, outcome = asyncio.run(run_case())

    assert not finished_early, f'cancellation finished while a worker still held the output file: {outcome!r}'
    assert isinstance(outcome, asyncio.CancelledError), repr(outcome)
    assert output_writes['threads'] and list(upstream_result.iterdir()) == []


@pytest.fixture
def local_edit_result(monkeypatch):
    """The routed agent behind main.project_local_edit_online_adapter returns `result['image']`."""
    result = {}

    async def agent(_request):
        return {'images': [result['image']]}

    monkeypatch.setattr(main, 'route_image_generation',
                        lambda *_args, **_kwargs: SimpleNamespace(provider_id='custom-api', model='image-model'))
    monkeypatch.setattr(main, 'load_api_providers', lambda: [])
    monkeypatch.setattr(main, 'project_agent_default_image_adapter', agent)
    return result


def _local_edit():
    return main.project_local_edit_online_adapter(
        {'project_id': 'project-735', 'input_asset_id': 'asset-735', 'prompt': 'offline'})


def test_735_local_edit_reads_an_archived_result_off_the_loop_thread(local_edit_result, tmp_path, monkeypatch):
    archived = tmp_path / 'archived-735.png'
    archived.write_bytes(_rgba_png())
    reads = []
    real_read = Path.read_bytes

    def read_bytes(self):
        if self.name == archived.name:
            reads.append(threading.get_ident())
        return real_read(self)

    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    monkeypatch.setattr(main, 'output_file_from_url',
                        lambda value: str(archived) if value == '/output/archived-735.png' else None)
    local_edit_result['image'] = {'type': 'url', 'value': '/output/archived-735.png'}

    loop_thread, content = asyncio.run(_on_loop(_local_edit()))

    assert _placement({'read': reads}, loop_thread) == {'read': ['worker']}
    assert content == _rgba_png()


def test_735_local_edit_strips_and_decodes_a_base64_result_off_the_loop_thread(local_edit_result, decodes, monkeypatch):
    encoded = base64.b64encode(_rgba_png()).decode()
    wrapped = '\n'.join(encoded[start:start + 76] for start in range(0, len(encoded), 76))
    strips = []
    real_sub = re.sub

    def sub(pattern, repl, string, *args, **kwargs):
        if string is wrapped:
            strips.append(threading.get_ident())
        return real_sub(pattern, repl, string, *args, **kwargs)

    monkeypatch.setattr(re, 'sub', sub)
    local_edit_result['image'] = {'type': 'b64', 'value': wrapped}

    loop_thread, content = asyncio.run(_on_loop(_local_edit()))

    assert _placement({'strip': strips, 'decode': decodes}, loop_thread) == {'strip': ['worker'], 'decode': ['worker']}
    assert content == _rgba_png()


def test_735_archived_image_decodes_base64_off_the_loop_thread(archive_host, decodes):
    loop_thread, output = asyncio.run(_on_loop(
        generation.archive_project_generated_image('project-735', dict(_B64_RESULT), 0)))

    assert _placement({'decode': decodes}, loop_thread) == {'decode': ['worker']}
    assert output['asset_id'] == 'asset-722-import_media'


def test_735_archived_video_decodes_base64_off_the_loop_thread(archive_host, decodes, monkeypatch):
    monkeypatch.setattr(generation, 'validate_generated_video', lambda _source: (16, 16, 'video/mp4'))
    video = {'type': 'b64', 'value': base64.b64encode(b'video-735').decode()}

    loop_thread, output = asyncio.run(_on_loop(generation.archive_project_generated_video('project-735', video, 0)))

    assert _placement({'decode': decodes}, loop_thread) == {'decode': ['worker']}
    assert output['asset_id'] == 'asset-722-import_media'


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
