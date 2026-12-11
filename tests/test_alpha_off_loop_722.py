"""#722: decoding a whole generated image (validation, the #703 transparency check) and hashing the whole
result file must never run on the event loop thread.

Thread identity, not loop latency, is the evidence: a latency threshold depends on machine load.
"""
import ast
import asyncio
import base64
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from app import core
from app.services import generation
from app.services.result_downloads import ResultDownloads
from tests.test_nb3_transparent_703 import _rgba_png
from tests.test_parallel_result_downloads_580 import (  # noqa: F401
    _assert_archived_580, _canvas_result_580, _checkpoint_580, _resume_580, retrieval_580)


@pytest.fixture
def step_threads(monkeypatch):
    """Thread of every call to the whole-image steps, keyed by step; the real results are kept."""
    seen = {}

    def watch(owners, name, key, wrap=lambda function: function):
        real = getattr(owners[0], name)

        def watched(*args):
            seen.setdefault(key, []).append(threading.get_ident())
            return real(*args)

        for owner in owners:
            monkeypatch.setattr(owner, name, wrap(watched))

    watch((core, generation), 'generated_image_has_alpha', 'alpha')
    watch((core, generation), 'validate_generated_image', 'validate')
    watch((ResultDownloads,), '_digest', 'digest', staticmethod)
    return seen


def _placement(seen, loop_thread):
    return {key: sorted({'loop' if ident == loop_thread else 'worker' for ident in idents})
            for key, idents in seen.items()}


async def _on_loop(work):
    return threading.get_ident(), await work


@pytest.fixture
def archive_host(tmp_path, monkeypatch):
    local = tmp_path / 'local.png'
    local.write_bytes(_rgba_png())

    def store_call(op, project_id, source, filename, mime_type, info):
        return {'asset_id': f'asset-722-{op}', 'name': filename}

    async def download(value, temporary_path, timeout, **_):
        temporary_path.write_bytes(_rgba_png())

    monkeypatch.setattr(main, 'project_store_call', store_call)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', SimpleNamespace(prewarm_project_cover=lambda *_: None))
    monkeypatch.setattr(main, 'output_file_from_url', lambda value: str(local) if value == '/output/local.png' else None)
    monkeypatch.setattr(generation, '_download_generation_asset', download)


_SOURCES = {
    'b64': {'type': 'b64', 'value': base64.b64encode(_rgba_png()).decode()},
    'local': {'type': 'url', 'value': '/output/local.png'},
    'url': {'type': 'url', 'value': 'https://w722.invalid/result.png'},
}


@pytest.mark.parametrize('source', list(_SOURCES))
def test_722_archive_inspects_the_image_off_the_loop_thread(step_threads, archive_host, source):
    loop_thread, output = asyncio.run(_on_loop(
        generation.archive_project_generated_image('project-722', dict(_SOURCES[source]), 0)))

    assert _placement(step_threads, loop_thread) == {'alpha': ['worker'], 'validate': ['worker']}
    assert output.get('has_alpha') is True


def test_722_result_download_inspects_the_file_off_the_loop_thread(step_threads, retrieval_580):
    f = retrieval_580

    async def run_case():
        run = await _checkpoint_580(f, [_rgba_png()])
        return threading.get_ident(), run, await _resume_580(f, run)

    loop_thread, run, result = asyncio.run(run_case())

    _assert_archived_580(f, run, result)
    assert _placement(step_threads, loop_thread) == {'alpha': ['worker'], 'validate': ['worker'], 'digest': ['worker']}
    history, node = _canvas_result_580(f, run)
    assert [output.get('has_alpha') for output in history['outputs']] == [True]


def _holding_file(real, held, release):
    """Keeps the file open on its worker until released, as a long decode would."""
    paths = []

    def step(path):
        with open(path, 'rb'):
            paths.append(Path(path))
            if len(paths) == 1:
                held.set()
                assert release.wait(10), 'the test never released the worker'
        return real(path)

    return step, paths


async def _cancel_while_held(task, held, release):
    """Cancels while the worker holds the file; reports whether the caller finished before the worker did."""
    assert await asyncio.to_thread(held.wait, 10), 'the worker step never started'
    task.cancel()
    for _ in range(50):
        await asyncio.sleep(0)
    finished_early = task.done()
    release.set()
    outcome, = await asyncio.gather(task, return_exceptions=True)
    return finished_early, outcome


def test_722_cancelled_url_archive_deletes_its_temp_file_after_the_worker_exits(archive_host, monkeypatch):
    held, release = threading.Event(), threading.Event()
    step, paths = _holding_file(core.validate_generated_image, held, release)
    monkeypatch.setattr(generation, 'validate_generated_image', step)

    async def run_case():
        task = asyncio.create_task(generation.archive_project_generated_image('project-722', dict(_SOURCES['url']), 0))
        return await _cancel_while_held(task, held, release)

    finished_early, outcome = asyncio.run(run_case())

    assert not finished_early, f'cancellation finished while a worker still held the temp file: {outcome!r}'
    assert isinstance(outcome, asyncio.CancelledError), repr(outcome)
    assert not paths[0].exists()


def test_722_cancelled_result_download_keeps_its_slot_until_the_worker_exits(retrieval_580, monkeypatch):
    f = retrieval_580
    held, release = threading.Event(), threading.Event()
    step, _paths = _holding_file(ResultDownloads._digest, held, release)
    monkeypatch.setattr(ResultDownloads, '_digest', staticmethod(step))

    async def run_case():
        run = await _checkpoint_580(f, [_rgba_png()])
        task = asyncio.create_task(f.queue.archive(run.history, run.item_ids[0], project_id=run.project))
        cancelled = await _cancel_while_held(task, held, release)
        return run, cancelled, await _resume_580(f, run)

    run, (finished_early, outcome), result = asyncio.run(run_case())

    assert not finished_early, f'cancellation released the result slot while a worker still held its file: {outcome!r}'
    assert isinstance(outcome, asyncio.CancelledError), repr(outcome)
    _assert_archived_580(f, run, result)


# Out of #722's scope, still decoding on the loop; listed as open in the #722 delivery.
_UNDECIDED_VALIDATIONS = {'save_ai_image_to_output', 'download_local_edit_result'}


def test_722_no_coroutine_decodes_a_generated_image_directly():
    """New call sites must hand decoding to a thread too; passing the function to a thread helper is not a call."""
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in sorted([root / 'main.py', *(root / 'app').rglob('*.py')]):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))

        def visit(node, coroutine):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.Lambda)):
                    visit(child, None)
                elif isinstance(child, ast.AsyncFunctionDef):
                    visit(child, child.name)
                else:
                    func = getattr(child, 'func', None) if isinstance(child, ast.Call) else None
                    name = getattr(func, 'id', None) or getattr(func, 'attr', None)
                    if coroutine and (name == 'generated_image_has_alpha' or (
                            name == 'validate_generated_image' and coroutine not in _UNDECIDED_VALIDATIONS)):
                        offenders.append(f'{path.relative_to(root).as_posix()}:{child.lineno} {name}')
                    visit(child, coroutine)

        visit(tree, None)
    assert offenders == []
