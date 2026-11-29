"""Isolated real ASGI app for the packaged dock canvas regression."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
import socket
import sys
import threading


def run_canvas_ws_fixture(private: Path) -> None:
    for key in tuple(os.environ):
        if key.startswith(('FIREFLY_', 'CODEX_', 'OPENAI_', 'GEMINI_', 'PI_', 'ANTHROPIC_')) or any(
            part in key.upper() for part in ('KEY', 'SECRET', 'TOKEN', 'PROXY')
        ):
            os.environ.pop(key, None)
    for key, folder in {
        'FIREFLY_RUNTIME_ROOT': 'runtime', 'FIREFLY_PROJECTS_ROOT': 'projects',
        'TEMP': 'tmp', 'TMP': 'tmp', 'HOME': 'home', 'USERPROFILE': 'home',
    }.items():
        path = private / folder
        path.mkdir(exist_ok=True)
        os.environ[key] = str(path)
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    loop = asyncio.new_event_loop()

    def guard(event, args):
        if event in {'socket.connect', 'socket.getaddrinfo', 'subprocess.Popen', 'os.system'}:
            raise RuntimeError(f'Offline dock fixture blocked {event}')
        if event == 'socket.bind' and args[1] != ('127.0.0.1', 0):
            raise RuntimeError('Offline dock fixture requires ephemeral loopback')

    sys.addaudithook(guard)
    import uvicorn
    import main

    @asynccontextmanager
    async def app_without_background_jobs(_app):
        yield

    main.app.router.lifespan_context = app_without_background_jobs
    store = main.FIREFLY_PROJECT_STORE
    assert Path(store.root).resolve() == private / 'projects'
    project = store.create_project('ui-test-528')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(main.app, host='127.0.0.1', port=port))

        def stop_when_parent_exits():
            sys.stdin.buffer.read()
            loop.call_soon_threadsafe(setattr, server, 'should_exit', True)

        threading.Thread(target=stop_when_parent_exits, daemon=True).start()
        print(json.dumps({'origin': f'http://127.0.0.1:{port}', 'project': project['id']}), flush=True)
        try:
            loop.run_until_complete(server.serve(sockets=[listener]))
        finally:
            store.close()
            loop.close()


if __name__ == '__main__':
    run_canvas_ws_fixture(Path(sys.argv[1]).resolve())
