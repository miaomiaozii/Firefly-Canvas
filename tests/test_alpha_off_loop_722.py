"""#722: the #703 transparency check decodes the whole image, so it must never run on the event loop thread.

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
from tests.test_nb3_transparent_703 import _rgba_png
from tests.test_parallel_result_downloads_580 import (  # noqa: F401
    _assert_archived_580, _canvas_result_580, _checkpoint_580, _resume_580, retrieval_580)


@pytest.fixture
def step_threads(monkeypatch):
    """Thread of every call to the whole-image steps, keyed by step; the real results are kept."""
    seen = {}

    def watch(owners, name, key):
        real = getattr(owners[0], name)

        def watched(*args):
            seen.setdefault(key, []).append(threading.get_ident())
            return real(*args)

        for owner in owners:
            monkeypatch.setattr(owner, name, watched)

    watch((core, generation), 'generated_image_has_alpha', 'alpha')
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
def test_722_archive_checks_alpha_off_the_loop_thread(step_threads, archive_host, source):
    loop_thread, output = asyncio.run(_on_loop(
        generation.archive_project_generated_image('project-722', dict(_SOURCES[source]), 0)))

    assert _placement(step_threads, loop_thread) == {'alpha': ['worker']}
    assert output.get('has_alpha') is True


def test_722_result_download_checks_alpha_off_the_loop_thread(step_threads, retrieval_580):
    f = retrieval_580

    async def run_case():
        run = await _checkpoint_580(f, [_rgba_png()])
        return threading.get_ident(), run, await _resume_580(f, run)

    loop_thread, run, result = asyncio.run(run_case())

    _assert_archived_580(f, run, result)
    assert _placement(step_threads, loop_thread) == {'alpha': ['worker']}
    history, node = _canvas_result_580(f, run)
    assert [output.get('has_alpha') for output in history['outputs']] == [True]


def test_722_no_coroutine_calls_the_alpha_check_directly():
    """New call sites must hand the check to a thread too; passing it to to_thread is not a direct call."""
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in sorted([root / 'main.py', *(root / 'app').rglob('*.py')]):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))

        def visit(node, coroutine):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.Lambda)):
                    visit(child, False)
                elif isinstance(child, ast.AsyncFunctionDef):
                    visit(child, True)
                else:
                    func = getattr(child, 'func', None) if isinstance(child, ast.Call) else None
                    name = getattr(func, 'id', None) or getattr(func, 'attr', None)
                    if coroutine and name == 'generated_image_has_alpha':
                        offenders.append(f'{path.relative_to(root).as_posix()}:{child.lineno}')
                    visit(child, coroutine)

        visit(tree, False)
    assert offenders == []
