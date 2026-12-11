"""#730: a fake soon gateway on a real loopback TCP socket, with a billing ledger.

The server is deliberately dumb: every cell scripts what the next POST / poll / download does, and the
ledger records which upstream jobs were settled or refunded. The tests decide whether Firefly kept its
promises about those jobs; the server never guesses.
"""
import asyncio
import base64
import hashlib
import io
import itertools
import json
import os
import socket
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from PIL import Image


API_HOST = 'api.soonstudio.ai'
RESULT_HOST = 'result-730.invalid'
RESULT_IP = '93.184.216.34'
RESULT_ORIGIN = f'https://{RESULT_HOST}'

# Unbilled: the gateway never handed the request to a paid upstream.
UNBILLED_POSTS = frozenset({'rst_upload', '503_unbilled'})
POST_BEHAVIORS = UNBILLED_POSTS | {'ok', '503_billed', '524_billed', '524_refunded', '502', 'hang', 'trickle_cut'}
POLL_TOKENS = frozenset({'pending', 'success', 'forever', 502, 503, 504})
DOWNLOAD_BEHAVIORS = frozenset({'ok', 'hang', 409, 410})
_REASONS = {200: 'OK', 404: 'Not Found', 409: 'Conflict', 410: 'Gone', 502: 'Bad Gateway',
            503: 'Service Unavailable', 504: 'Gateway Timeout', 524: 'A Timeout Occurred'}


def unique_png(serial):
    buffer = io.BytesIO()
    Image.new('RGB', (16, 16), (serial % 256, (serial // 256) % 256, 200)).save(buffer, 'PNG')
    return buffer.getvalue()


@dataclass
class Job:
    id: str
    channel: str
    client_task_id: str
    png: bytes
    state: str = 'held'
    polls: int = 0

    @property
    def sha256(self):
        return hashlib.sha256(self.png).hexdigest()

    @property
    def ids(self):
        return tuple(value for value in (self.id, self.client_task_id) if value)


@dataclass
class Attempt:
    kind: str
    path: str
    behavior: str
    job: str = ''
    at: float = field(default_factory=time.monotonic)

    @property
    def unbilled_failure(self):
        return self.kind == 'refused' or self.behavior in UNBILLED_POSTS


class FakeSoon:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name='fake-soon-730', daemon=True)
        self.lock = threading.Lock()
        self.serial = itertools.count(1)
        self.server = None
        self.port = None
        self.connections = set()
        self.reset()

    def start(self):
        self.thread.start()
        self.server = self._call(asyncio.start_server(self._serve, '127.0.0.1', 0))
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def stop(self):
        self._call(self._close_all())
        self.server.close()
        self._call(self.server.wait_closed())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()

    def _call(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(5)

    def reset(self, *, posts=(), polls=('pending', 'success'), downloads=('ok',), refuse=0):
        assert set(posts) <= POST_BEHAVIORS and set(polls) <= POLL_TOKENS and set(downloads) <= DOWNLOAD_BEHAVIORS
        if self.server is not None:
            self._call(self._close_all())
        with self.lock:
            self.posts = list(posts)
            self.polls = tuple(polls)
            self.downloads = tuple(downloads)
            self.refuse = refuse
            self.jobs = {}
            self.attempts = []
            self.unrouted = []
            self.post_bodies = []

    # -- ledger -----------------------------------------------------------------------------------------

    def take_refusal(self, path):
        with self.lock:
            if self.refuse <= 0:
                return False
            self.refuse -= 1
            self.attempts.append(Attempt('refused', path, 'refused'))
            return True

    def settled(self):
        with self.lock:
            return [job for job in self.jobs.values() if job.state == 'settled']

    def settle_held(self):
        """The upstream finishes (and charges) jobs the client stopped waiting for."""
        with self.lock:
            for job in self.jobs.values():
                if job.state == 'held':
                    job.state = 'settled'

    def snapshot(self):
        with self.lock:
            return {'attempts': list(self.attempts), 'jobs': dict(self.jobs), 'unrouted': list(self.unrouted)}

    def _new_job(self, channel, client_task_id, job_id=None, state='held'):
        serial = next(self.serial)
        job = Job(job_id or f'fs730-{serial}-{uuid.uuid4().hex[:12]}', channel, client_task_id, unique_png(serial), state)
        with self.lock:
            self.jobs[job.id] = job
        return job

    def _find(self, task_id):
        with self.lock:
            return next((job for job in self.jobs.values() if task_id in job.ids), None)

    # -- wire -------------------------------------------------------------------------------------------

    async def _close_all(self):
        for writer in list(self.connections):
            _reset(writer)
        self.connections.clear()

    async def _serve(self, reader, writer):
        self.connections.add(writer)
        try:
            head = await reader.readuntil(b'\r\n\r\n')
            request_line, *lines = head.decode('latin-1').split('\r\n')
            method, target, _version = request_line.split(' ', 2)
            headers = {}
            for line in lines:
                if ':' in line:
                    name, value = line.split(':', 1)
                    headers[name.strip().lower()] = value.strip()
            url = urlsplit(target)
            behavior = 'ok'
            if method == 'POST':
                with self.lock:
                    behavior = self.posts.pop(0) if self.posts else 'ok'
                if behavior == 'rst_upload':
                    # Headers only: the paid upstream never sees the body, so this attempt is unbilled.
                    self.attempts.append(Attempt('post', url.path, behavior))
                    await asyncio.sleep(0.02)
                    _reset(writer)
                    return
            body = await _read_body(reader, headers)
            await self._route(method, url, headers, body, behavior, reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            pass
        finally:
            self.connections.discard(writer)
            if not writer.is_closing():
                writer.close()

    async def _route(self, method, url, headers, body, behavior, reader, writer):
        path = url.path
        if method == 'POST' and path.endswith(':generateContent'):
            return await self._submit(writer, reader, 'C1', path, headers, body, behavior)
        if method == 'POST' and path == '/runware/v1':
            return await self._submit(writer, reader, 'C2', path, headers, body, behavior)
        if method == 'POST' and path in {'/v1/images/edits', '/v1/images/generations'}:
            channel = 'C3' if path.endswith('edits') else 'C4'
            return await self._submit(writer, reader, channel, path, headers, body, behavior)
        if method == 'GET' and path.startswith('/runware/requests/'):
            return await self._poll(writer, path.rsplit('/', 1)[1], runware=True)
        if method == 'GET' and path.startswith('/v1/images/tasks/'):
            return await self._poll(writer, path.rsplit('/', 1)[1], runware=False)
        if method == 'GET' and path == '/v1/api-key/usage':
            task_id = (parse_qs(url.query).get('task_id') or [''])[0]
            job = self._find(task_id) if task_id else None
            rows = [] if job is None else [{'task_id': task_id, 'status': job.state, 'cost': 0.04}]
            return await _respond(writer, 200, {'data': rows})
        if method == 'GET' and path.startswith('/r/') and path.endswith('.png'):
            return await self._download(writer, reader, path[3:-4])
        with self.lock:
            self.unrouted.append((method, url.geturl()))
        return await _respond(writer, 404, {'error': {'message': 'route not found'}})

    async def _submit(self, writer, reader, channel, path, headers, body, behavior):
        client_task_id = headers.get('x-studio-task-id', '')
        job_id = None
        if channel == 'C2':
            task, = json.loads(body)
            job_id = client_task_id = task['taskUUID']
        with self.lock:
            self.post_bodies.append((channel, len(body)))
        if behavior == '503_unbilled':
            self.attempts.append(Attempt('post', path, behavior))
            return await _respond(writer, 503, {'error': {'message': 'Authentication service is temporarily unavailable'}})
        state = {'ok': 'held', '502': 'held', '524_refunded': 'refunded'}.get(behavior, 'settled')
        if channel == 'C1' and behavior == 'ok':
            state = 'settled'
        job = self._new_job(channel, client_task_id, job_id, state)
        self.attempts.append(Attempt('post', path, behavior, job.id))
        if behavior == '502':
            # The gateway gave up, the upstream did not: the job completes (and is charged) a moment later.
            self.loop.call_later(0.3, self._settle_later, job.id)
            return await _respond(writer, 502, {'error': {'message': 'bad gateway'}})
        if behavior == '503_billed':
            return await _respond(writer, 503, {'error': {'message': 'Authentication service is temporarily unavailable'}})
        if behavior in {'524_billed', '524_refunded'}:
            await asyncio.sleep(0.2)
            return await _respond(writer, 524, b'<html>error code: 524</html>', content_type='text/html')
        if behavior == 'hang':
            await reader.read()  # 0 response bytes until the client gives up
            return
        payload = self._accepted(channel, job)
        if behavior == 'trickle_cut':
            return await _trickle_then_close(writer, 200, payload)
        return await _respond(writer, 200, payload)

    def _settle_later(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is not None and job.state == 'held':
                job.state = 'settled'

    def _accepted(self, channel, job):
        if channel == 'C1':
            data = base64.b64encode(job.png).decode('ascii')
            return {'candidates': [{'content': {'role': 'model', 'parts': [
                {'inlineData': {'mimeType': 'image/png', 'data': data}}]}, 'finishReason': 'STOP'}]}
        if channel == 'C2':
            return {'data': [{'taskType': 'imageInference', 'taskUUID': job.id}]}
        return {'task_id': job.id, 'status': 'IN_PROGRESS', 'pollUrl': f'/v1/images/tasks/{job.id}'}

    async def _poll(self, writer, task_id, *, runware):
        job = self._find(task_id)
        if job is None:
            if runware:
                return await _respond(writer, 404, {'error': {'type': 'runware_task_not_found',
                                                              'code': 'runware_task_not_found', 'message': 'Task not found.'}})
            return await _respond(writer, 404, {'code': 'task_not_found', 'message': 'task not found'})
        with self.lock:
            job.polls += 1
            token = self.polls[min(job.polls, len(self.polls)) - 1]
            if token == 'success' and job.state == 'held':
                job.state = 'settled'
            state = job.state
        if isinstance(token, int):
            return await _respond(writer, token, {'error': {'message': f'gateway {token}'}})
        item = {'taskType': 'imageInference', 'taskUUID': job.id}
        if state == 'refunded':
            if runware:
                return await _respond(writer, 200, {'status': 'error', 'data': [item], 'errors': [
                    {'code': 'timeout', 'message': 'upstream timed out; refunded', 'taskUUID': job.id}]})
            return await _respond(writer, 200, {'status': 'FAILURE', 'fail_reason': 'upstream timed out; refunded'})
        if token in {'pending', 'forever'} or state != 'settled':
            if runware:
                return await _respond(writer, 200, {'status': 'processing', 'data': [item]})
            return await _respond(writer, 200, {'status': 'IN_PROGRESS', 'task_id': job.id})
        url = f'{RESULT_ORIGIN}/r/{job.id}.png'
        if runware:
            return await _respond(writer, 200, {'status': 'success', 'data': [{**item, 'imageURL': url, 'cost': 0.0336}]})
        return await _respond(writer, 200, {'status': 'SUCCESS', 'data': {'url': url, 'urls': [url]}})

    async def _download(self, writer, reader, job_id):
        job = self._find(job_id)
        behavior = self.downloads[0] if self.downloads else 'ok'
        if job is None or job.state != 'settled':
            return await _respond(writer, 404, {'error': {'message': 'no such result'}})
        if behavior == 'hang':
            await reader.read()
            return
        if behavior in {409, 410}:
            return await _respond(writer, behavior, {'error': {'message': f'result {behavior}'}})
        return await _respond(writer, 200, job.png, content_type='image/png')


async def _read_body(reader, headers):
    if headers.get('transfer-encoding', '').lower() == 'chunked':
        chunks = []
        while True:
            size = int((await reader.readuntil(b'\r\n')).split(b';')[0], 16)
            chunk = await reader.readexactly(size + 2)
            if not size:
                return b''.join(chunks)
            chunks.append(chunk[:-2])
    length = int(headers.get('content-length') or 0)
    return await reader.readexactly(length) if length else b''


def _fake_soon_encode(payload, content_type):
    if isinstance(payload, bytes):
        return payload, content_type
    return json.dumps(payload).encode('utf-8'), content_type or 'application/json'


def _head(code, body, content_type):
    # Connection: close keeps every request on a fresh socket, so no cell inherits a pooled connection.
    return (f'HTTP/1.1 {code} {_REASONS.get(code, "Status")}\r\nContent-Type: {content_type}\r\n'
            f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n').encode('latin-1')


async def _respond(writer, code, payload, *, content_type=None):
    body, content_type = _fake_soon_encode(payload, content_type)
    writer.write(_head(code, body, content_type) + body)
    await writer.drain()


async def _trickle_then_close(writer, code, payload):
    body, content_type = _fake_soon_encode(payload, None)
    writer.write(_head(code, body, content_type))
    for offset in range(0, min(len(body) - 1, 24), 8):
        writer.write(body[offset:offset + 8])
        await writer.drain()
        await asyncio.sleep(0.05)
    writer.close()


def _reset(writer):
    sock = writer.get_extra_info('socket')
    if sock is not None:
        try:
            # Windows' linger struct is two u_short; POSIX uses two ints.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('HH' if os.name == 'nt' else 'ii', 1, 0))
        except OSError:
            pass
    writer.transport.abort()
