"""#744: soon 原生上传阶段的写入看门狗。

沿用 #726 的 loopback 真 socket；写阻塞放在客户端网络流上，按请求体字节位置卡住或限速。
只让假网关停止读不够：系统发送缓冲区可能已经接下整包，卡不住写。时限用环境变量缩到秒级。
"""
import asyncio
import io
import json
import random
import time

import httpcore
import httpx
import pytest
from PIL import Image

import main
from app.services import generation, image_transport
from app.services import soon_native_recovery as snr
from app.services.generation_failures import describe_failure
from tests import test_soon_native_watchdog_726 as w726
from tests.test_gemini_markdown_project_698 import native_markdown_project_698  # noqa: F401
from tests.test_soon_async_edits_590 import _PROMPT, soon_edits_590  # noqa: F401
from tests.test_soon_native_retrieve_720 import _MODEL, _RETRY_WORDING, _assert_layers, nb3_720  # noqa: F401
from tests.test_soon_native_watchdog_726 import _FIRST_BYTE, _posted_task_id, _submit_726, soon_726  # noqa: F401

_UPLOAD_STALL = 'FIREFLY_SOON_NATIVE_UPLOAD_STALL_SECONDS'
_PIECE = 64 * 1024
# 产品没断开时，卡住的写最多挂这么久；比 10 s 任务时限长，RED 时由任务时限收尾。
_BLOCK_LIMIT = 30.0


class _Gate:
    """mode：pass 原样写；middle 卡住第 2 块起、末块之前的写；last 卡住带最后一个字节的写；slow 按 rate 限速。"""

    def __init__(self):
        self.mode, self.rate = 'pass', None
        self.attempts = []

    async def hold(self, attempt, buffer):
        written = sum(attempt['writes'])
        end = written + len(buffer)
        if self.mode == 'slow':
            await asyncio.sleep(len(buffer) / self.rate)
        elif (self.mode == 'middle' and written >= _PIECE and end < attempt['length']) or (
                self.mode == 'last' and end == attempt['length']):
            attempt['blocked_at'] = written
            blocked = time.monotonic()
            try:
                await asyncio.sleep(_BLOCK_LIMIT)
            except asyncio.CancelledError:
                attempt['cut_after'] = time.monotonic() - blocked
                raise
            raise httpcore.WriteError('gate released after the block limit')
        attempt['writes'].append(len(buffer))


class _GatedStream(w726._PlainStream):
    def __init__(self, stream, gate):
        super().__init__(stream)
        self.gate, self.attempt = gate, None

    async def write(self, buffer, timeout=None):
        buffer = bytes(buffer)
        if buffer.startswith(b'POST '):
            lines = buffer.partition(b'\r\n\r\n')[0].decode('latin-1').split('\r\n')
            headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines[1:])}
            self.attempt = {'task_id': headers.get('x-studio-task-id'), 'length': int(headers['content-length']),
                            'writes': [], 'blocked_at': None, 'cut_after': None}
            self.gate.attempts.append(self.attempt)
        elif self.attempt is not None and buffer:
            await self.gate.hold(self.attempt, buffer)
        await super().write(buffer, timeout)


def _incompressible_reference_png():
    # 随机噪点压不小，请求体能切成好几块。
    pixels = random.Random(744).randbytes(300 * 300 * 3)
    out = io.BytesIO()
    Image.frombytes('RGB', (300, 300), pixels).save(out, format='PNG')
    return out.getvalue()


@pytest.fixture
def stall_744(soon_726, monkeypatch):
    h = soon_726
    gate = _Gate()
    monkeypatch.setattr(w726, '_PlainStream', lambda stream: _GatedStream(stream, gate))
    monkeypatch.setenv(_UPLOAD_STALL, '1')
    h.reference = h.store.import_media(h.pid, _incompressible_reference_png(), 'upload-744.png', 'image/png')
    return h, gate


def _only_attempt(gate):
    # 只有一次 POST：传输层不重传，业务层也不重发。
    attempt, = gate.attempts
    assert attempt['length'] > 3 * _PIECE, attempt
    return attempt


def test_744_upload_stalled_midway_is_cut_withdrawn_and_retryable(stall_744):
    h, gate = stall_744
    gate.mode = 'middle'
    task = _submit_726(h)
    attempt = _only_attempt(gate)
    # 停滞时限 1 s：远早于 120 s 写超时和 10 s 任务时限，任务也不是按超时收尾。
    assert attempt['cut_after'] is not None and attempt['cut_after'] < 4, attempt
    assert h.gateway.posts == [] and h.posts == [] and h.queries == []
    assert task['status'] == 'failed', task
    assert not task.get('submission_unknown') and not task.get('can_recover'), task
    assert '未提交' in task['error'] and '可以重试' in task['error'], task['error']
    with h.reopen() as reader:
        row = h.history_entry(reader)
    assert row['failure']['code'] == 'IMAGE_SUBMIT_NOT_SENT', row
    # 回执已撤回：失败记录里找不到这次的客户端任务号。
    assert attempt['task_id'] not in json.dumps(row, ensure_ascii=False)


@pytest.mark.parametrize('outcome', ['success', 'missing'])
def test_744_stall_on_the_last_piece_keeps_the_receipt_and_retrieves(stall_744, outcome):
    h, gate = stall_744
    gate.mode = 'last'
    h.tasks = [outcome]
    task = _submit_726(h)
    attempt = _only_attempt(gate)
    assert attempt['blocked_at'] > 0 and attempt['cut_after'] is not None and attempt['cut_after'] < 4, attempt
    task_id = attempt['task_id']
    # 末块已交给传输层，对端可能收到了整包：只按任务号 GET，不重发。
    assert h.gateway.posts == [] and h.posts == []
    if outcome == 'success':
        _assert_layers(h, task, recovered=True)
        assert h.queries == [('task', task_id)]
        return
    assert task['status'] in {'failed', 'timeout'}, task
    assert snr.MISSING_MESSAGE in task['error'], task['error']
    assert task.get('submission_unknown') and task.get('can_recover'), task
    assert not [word for word in _RETRY_WORDING if word in task['error']], task['error']
    assert set(h.queries) == {('task', task_id), ('usage', task_id)}


def test_744_slow_upload_that_keeps_moving_is_not_cut(stall_744, monkeypatch):
    h, gate = stall_744
    # 64 KiB 一块要 0.4 s；按界面进度的 256 KiB 一块观察要 1.6 s，会超过 1.5 s 的停滞时限。
    monkeypatch.setenv(_UPLOAD_STALL, '1.5')
    gate.mode, gate.rate = 'slow', 160 * 1024
    h.gateway.modes = ['ok']
    task = _submit_726(h)
    _assert_layers(h, task, recovered=False)
    attempt = _only_attempt(gate)
    assert max(attempt['writes']) <= _PIECE and sum(attempt['writes']) == attempt['length'], attempt
    # 整段上传比停滞时限长，仍然成功：按进展计时，不是按上传总时长。
    assert attempt['length'] / gate.rate > 1.5 + 0.5, attempt
    assert h.queries == []


def test_744_after_the_body_is_written_the_726_watchdog_takes_over(stall_744, monkeypatch):
    h, gate = stall_744
    # 首字节时限比上传停滞时限长：写完后若仍按停滞时限计时，1 s 就会断开。
    monkeypatch.setenv(_FIRST_BYTE, '2.5')
    task = _submit_726(h)
    _assert_layers(h, task, recovered=True)
    post, task_id = _posted_task_id(h)
    assert h.queries == [('task', task_id)]
    assert post['closed_after'] is not None and 2 < post['closed_after'] < 5, post['closed_after']


def test_744_last_piece_stall_without_a_receipt_reports_a_possible_charge(stall_744, monkeypatch):
    h, gate = stall_744
    gate.mode = 'last'
    monkeypatch.setattr(main, 'get_api_provider_exact', lambda _provider_id: h.provider)

    async def run():
        token = generation.IMAGE_POLL_RECEIPT.set(None)
        try:
            return await main.generate_ai_image(_PROMPT, '1K', 'auto', _MODEL, [], h.provider['id'],
                                                preserve_model=True, image_parameters={'aspect_ratio': '1:1',
                                                                                       'resolution': '1k'})
        finally:
            generation.IMAGE_POLL_RECEIPT.reset(token)

    with pytest.raises(Exception) as caught:
        asyncio.run(asyncio.wait_for(run(), 8))
    attempt, = gate.attempts
    assert attempt['cut_after'] is not None and attempt['cut_after'] < 4, attempt
    assert h.queries == [] and h.gateway.posts == []
    policy = describe_failure(caught.value, h.provider)
    failure = policy['failure']
    assert failure['code'] == snr.CHARGE_UNCERTAIN and not policy['replay_safe'], policy
    assert attempt['task_id'] in failure['message'], failure
    assert not [word for word in _RETRY_WORDING if word in failure['message'] + failure['hint']], failure


def test_744_write_watch_slices_the_body_but_keeps_the_ui_progress_steps():
    body = bytes(range(256)) * (2600 * 4)  # 2.6 MiB 左右，不是 256 KiB 的整数倍

    async def collect(watch):
        record = image_transport._Record(lambda _record: None, 'generate', 1)
        tap = image_transport._UploadTap(httpx.ByteStream(body), record)
        tap.total, tap.watch, tap.length = len(body), watch, len(body)
        ui, pieces = [], []
        with image_transport.image_upload_progress(lambda done, total: ui.append(done)):
            async for piece in tap:
                pieces.append(len(piece))
        return ui, pieces

    calls = []
    ui, pieces = asyncio.run(collect(lambda written, handed, length: calls.append((written, handed, length))))
    plain_ui, plain_pieces = asyncio.run(collect(None))
    assert ui == plain_ui and max(plain_pieces) == 256 * 1024
    assert max(pieces) <= _PIECE and sum(pieces) == len(body)
    # 开写报一次；每块交出前报上界，写完后报进展。
    assert calls[0] == (0, 0, len(body)) and calls[-1] == (len(body), len(body), len(body))
    assert len(calls) == 1 + 2 * len(pieces)
    for (written, handed, _), (after, again, _) in zip(calls[1::2], calls[2::2]):
        assert handed > written and after == again == handed
