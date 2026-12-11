"""Router: /api/gemini-cli domain (auto-split from main.py)."""
from __future__ import annotations
import sys as _sys
import os as _os
_app_main = _sys.modules.get(_os.environ.get('FIREFLY_MAIN_MODULE', '')) or _sys.modules.get('main') or _sys.modules['__main__']
import asyncio
import os
from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from app.core import (BASE_DIR, BaseModel, GeminiCliHelpRequest, HTTPException, _os, _sys, asyncio, codex_decode_output, ensure_same_origin_request, is_antigravity_cli, os)
from app.services.cli_status import read_cli_status, run_cli_status_command
_from_main_names = ['gemini_cli_display_name', 'gemini_cli_executable']
import app.services as _svc
for _nm in _from_main_names:
    _v = getattr(_app_main, _nm, None)
    if _v is None:
        _v = getattr(_svc, _nm, None)
    globals()[_nm] = _v

router = APIRouter()


@router.get('/api/gemini-cli/status')
async def gemini_cli_status(request: Request):
    # #342：status GET 会 spawn Antigravity CLI 子进程（--version / models，后者访问
    # 上游模型列表），属副作用 GET，要求显式同源头（Origin/Referer）。
    ensure_same_origin_request(request)
    return await read_cli_status(request.app, 'gemini', _app_main.gemini_cli_status_core)


async def gemini_cli_status_core():
    exe = _app_main.gemini_cli_executable()
    if not exe:
        return {'installed': False, 'logged_in': False, 'provider': 'antigravity', 'message': '未找到 Antigravity CLI，请先安装。'}
    display_name = gemini_cli_display_name(exe)
    is_agy = is_antigravity_cli(exe)
    status = {'path': exe, 'provider': 'antigravity' if is_agy else 'gemini', 'installed': False, 'logged_in': None}
    try:
        code, stdout, stderr = await run_cli_status_command(exe, '--version', timeout=10)
        out_text, err_text = codex_decode_output(stdout, stderr)
        raw = {'stdout': out_text, 'stderr': err_text, 'returncode': code, 'login_status_checked': False}
        status.update(version=out_text or err_text, raw=raw)
        if code != 0:
            return {**status, 'probe_status': 'error', 'message': err_text or out_text or f'{display_name} 检测失败'}
        status['installed'] = True
        if is_agy:
            auth_code, _, _ = await run_cli_status_command(exe, 'models', timeout=15)
            logged_in = auth_code == 0
        else:
            gemini_home = os.path.join(os.path.expanduser('~'), '.gemini')
            credential_files = (os.path.join(gemini_home, 'oauth_creds.json'), os.path.join(gemini_home, 'google_accounts.json'))
            logged_in = bool(os.getenv('GEMINI_API_KEY') or os.getenv('GOOGLE_API_KEY') or any(os.path.isfile(path) for path in credential_files))
        raw['login_status_checked'] = True
        return {**status, 'logged_in': logged_in, 'message': f"{display_name} 已安装，{'已登录' if logged_in else '未登录'}。"}
    except TimeoutError:
        return {**status, 'probe_status': 'timeout', 'message': f'{display_name} 检查超时。'}
    except Exception as exc:
        return {**status, 'probe_status': 'error', 'message': f'{display_name} 检测失败：{exc}'}

@router.post('/api/gemini-cli/help')
async def gemini_cli_help(payload: GeminiCliHelpRequest):
    exe = _app_main.gemini_cli_executable()
    if not exe:
        raise HTTPException(status_code=400, detail='未找到 Antigravity CLI。')
    is_agy = is_antigravity_cli(exe)
    allowed = {'', 'help', 'install', 'models', 'plugin', 'plugins', 'update', 'changelog'} if is_agy else {'', 'help', 'mcp', 'extensions'}
    command = str(payload.command or '').strip()
    if command not in allowed:
        raise HTTPException(status_code=400, detail=f'不允许的 {gemini_cli_display_name(exe)} 命令')
    args = [exe]
    if command:
        args.append(command)
    args.append('--help')
    proc = await asyncio.create_subprocess_exec(*args, cwd=BASE_DIR, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
    out_text, err_text = codex_decode_output(stdout, stderr)
    if proc.returncode != 0:
        raise HTTPException(status_code=502, detail=(err_text or out_text or f'exit={proc.returncode}')[:1000])
    return {'text': out_text or err_text, 'raw': {'stdout': out_text, 'stderr': err_text}}