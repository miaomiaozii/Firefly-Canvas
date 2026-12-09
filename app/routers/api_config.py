"""Router: /api/config domain (auto-split from main.py)."""
from __future__ import annotations
import sys as _sys
import os as _os
_app_main = _sys.modules.get(_os.environ.get('FIREFLY_MAIN_MODULE', '')) or _sys.modules.get('main') or _sys.modules['__main__']
import os
import json
import firefly_json_io
from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from app.core import (AI_API_KEY, CHAT_MODEL, IMAGE_MODEL, MODELSCOPE_CHAT_MODELS, _os, _sys, effective_image_provider, h3_image_model_display_names, json, os, preferred_chat_model)
_from_main_names = ['AI_BASE_URL', 'CHAT_MODELS', 'GLOBAL_CONFIG_FILE', 'IMAGE_MODELS', 'VIDEO_MODELS', 'modelscope_api_key', 'public_api_providers']
import app.services as _svc
for _nm in _from_main_names:
    _v = getattr(_app_main, _nm, None)
    if _v is None:
        _v = getattr(_svc, _nm, None)
    globals()[_nm] = _v

router = APIRouter()

@router.get('/api/config')
async def ai_config():
    preferred_chat_model = next((m for hint in ('gpt-5.4', 'chatgpt-5.4') for m in CHAT_MODELS if str(m).lower() == hint or str(m).lower().startswith(hint)), CHAT_MODELS[0] if CHAT_MODELS else CHAT_MODEL)
    providers = []
    for provider in public_api_providers():
        provider = effective_image_provider(provider)
        if labels := h3_image_model_display_names(provider):
            provider = {**provider, 'model_names': {**(provider.get('model_names') or {}), **labels}}
        providers.append(provider)
    return {'base_url': _app_main.AI_BASE_URL, 'chat_model': preferred_chat_model, 'image_model': IMAGE_MODEL, 'chat_models': CHAT_MODELS, 'image_models': IMAGE_MODELS, 'video_models': VIDEO_MODELS, 'api_providers': providers, 'has_api_key': bool(AI_API_KEY), 'ms_chat_models': MODELSCOPE_CHAT_MODELS, 'has_ms_key': bool(modelscope_api_key())}

@router.get('/api/config/token')
async def get_global_token():
    # #342：不再回传明文 token——能访问本接口的任何页面/进程以前可以直接把密钥搬走。
    # 只回“已配置”标志；仓内调用方为零（勘查见 review-batch IMPL-NOTES #342 条）。
    configured = bool(modelscope_api_key())
    if not configured:
        config = firefly_json_io.read_global_json(_app_main.GLOBAL_CONFIG_FILE, dict)
        if isinstance(config, dict):
            configured = bool(config.get('modelscope_token', ''))
    return {'has_token': configured}


@router.get('/api/config/data-diagnostics')
async def data_diagnostics():
    """#345：提供诊断，不返回含密钥的配置内容。"""
    return {'items': firefly_json_io.recent_data_diagnostics()}