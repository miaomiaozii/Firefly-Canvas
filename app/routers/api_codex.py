"""Router: /api/codex domain (auto-split from main.py)."""
from __future__ import annotations
import sys as _sys
import os as _os
_app_main = _sys.modules.get(_os.environ.get('FIREFLY_MAIN_MODULE', '')) or _sys.modules.get('main') or _sys.modules['__main__']
import asyncio
from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from app.core import (BASE_DIR, BaseModel, CodexHelpRequest, HTTPException, _os, _sys, asyncio, codex_decode_output, ensure_same_origin_request)
from app.services.cli_status import read_cli_status, run_cli_status_command
_from_main_names = ['codex_cli_executable', 'gpt_image_2_skill_executable']
import app.services as _svc
for _nm in _from_main_names:
    _v = getattr(_app_main, _nm, None)
    if _v is None:
        _v = getattr(_svc, _nm, None)
    globals()[_nm] = _v

router = APIRouter()


@router.get('/api/codex/status')
async def codex_status(request: Request):
    # #342：status GET 会 spawn Codex CLI 子进程（--version / login status，后者可能
    # 访问上游认证），属副作用 GET，要求显式同源头（Origin/Referer）。
    ensure_same_origin_request(request)
    return await read_cli_status(request.app, 'codex', _app_main.codex_status_core)


async def codex_status_core():
    exe = _app_main.codex_cli_executable()
    image2_exe = _app_main.gpt_image_2_skill_executable()
    helper = {'image2_helper_installed': bool(image2_exe), 'image2_helper_path': image2_exe}
    if not exe:
        return {**helper, 'installed': False, 'logged_in': False, 'message': '未找到 OpenAI Codex CLI，请先安装。'}
    status = {**helper, 'path': exe, 'installed': False, 'logged_in': None}
    try:
        code, stdout, stderr = await run_cli_status_command(exe, '--version', timeout=10)
        out_text, err_text = codex_decode_output(stdout, stderr)
        raw = {'stdout': out_text, 'stderr': err_text, 'returncode': code, 'login_status_checked': False}
        status.update(version=out_text or err_text, raw=raw)
        if code != 0:
            return {**status, 'probe_status': 'error', 'message': err_text or out_text or 'Codex CLI 检测失败'}
        status['installed'] = True
        login_code, _, _ = await run_cli_status_command(exe, 'login', 'status', timeout=10)
        logged_in = login_code == 0
        raw['login_status_checked'] = True
        helper_message = 'GPT Image 2 helper 已安装，OpenAI CLI 生图会使用 GPT Image 2。' if image2_exe else '未找到 GPT Image 2 helper，OpenAI CLI 生图不可用；已禁用 Codex 内置 $imagegen 回退。'
        return {**status, 'logged_in': logged_in, 'message': f"OpenAI Codex CLI 已安装，{'已登录' if logged_in else '未登录'}。{helper_message}"}
    except TimeoutError:
        return {**status, 'probe_status': 'timeout', 'message': 'OpenAI Codex CLI 检查超时。'}
    except Exception as exc:
        return {**status, 'probe_status': 'error', 'message': f'Codex CLI 检测失败：{exc}'}

@router.post('/api/codex/help')
async def codex_help(payload: CodexHelpRequest):
    exe = _app_main.codex_cli_executable()
    if not exe:
        raise HTTPException(status_code=400, detail='未找到 OpenAI Codex CLI。')
    allowed = {'', 'exec', 'login', 'logout', 'doctor', 'mcp', 'app', 'update'}
    command = str(payload.command or '').strip()
    if command not in allowed:
        raise HTTPException(status_code=400, detail='不允许的 Codex CLI 命令')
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