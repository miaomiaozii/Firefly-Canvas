"""Excel 计划展开 API：将 Plan IR 原子展开为工作流节点。"""

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import sys
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from typing import Dict, Any, List, Optional
from uuid import UUID, uuid4

from layout_engine import DeterministicLayout

from app.core import PROJECT_LIBRARY_SWITCH_LOCK, ProjectNotFound, RevisionConflict
from firefly_projects import InvalidMutation
from app.services.excel_plan_mutation import build_mutations

logger = logging.getLogger(__name__)

router = APIRouter()

_app_main = sys.modules.get(os.environ.get('FIREFLY_MAIN_MODULE', '')) or sys.modules.get('main') or sys.modules['__main__']


class ExpandPlanRequest(BaseModel):
    project_id: str
    plan: Dict[str, Any]
    import_key: UUID | None = None


@router.post("/api/excel/expand-plan")
async def expand_plan(request: Request, payload: ExpandPlanRequest) -> Dict[str, Any]:
    project_id = payload.project_id
    plan = payload.plan
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks or any(not isinstance(task, dict) for task in tasks):
        raise HTTPException(status_code=400, detail="Plan IR 中没有有效任务")

    try:
        serialized = json.dumps(plan, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(serialized.encode('utf-8')).hexdigest()
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=400, detail="无效的 Plan IR") from error

    key = (payload.import_key or uuid4()).hex
    for index, task in enumerate(tasks, 1):
        task['task_id'] = f'excel-{key}-{index}'

    def expand():
        with PROJECT_LIBRARY_SWITCH_LOCK:
            store = _app_main.FIREFLY_PROJECT_STORE
            replay = store.find_excel_import(project_id, key, digest)
        if replay is not None:
            return replay

        # Each media write owns its own lock; neither library nor canvas is reserved for the whole upload.
        _upload_reference_images(store, project_id, tasks)

        def prepare(canvas):
            operations = DeterministicLayout().generate_canvas_operations(plan, canvas)
            return build_mutations(operations), _calculate_bounds(operations)

        with PROJECT_LIBRARY_SWITCH_LOCK:
            if store is not _app_main.FIREFLY_PROJECT_STORE:
                raise HTTPException(status_code=409, detail="项目库已切换，请重新打开项目后导入")
            return store.append_excel_import(project_id, key, digest, prepare)

    try:
        receipt = await asyncio.to_thread(expand)
    except ProjectNotFound as error:
        raise HTTPException(status_code=404, detail="项目不存在") from error
    except RevisionConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except InvalidMutation as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    nodes_created, edges_created = len(receipt['node_ids']), len(receipt['edge_ids'])
    return {
        "success": True,
        "message": f"展开成功：{nodes_created} 节点, {edges_created} 边",
        "project_id": project_id,
        "nodes_created": nodes_created,
        "edges_created": edges_created,
        **receipt,
    }


def _upload_reference_images(store, project_id: str, tasks: List[Dict[str, Any]]) -> None:
    for task in tasks:
        refs = task.get("generation_references", [])
        if not refs:
            continue
        for ref in refs:
            data_b64 = ref.get("data")
            if not data_b64:
                continue
            try:
                data = base64.b64decode(data_b64)
            except Exception:
                continue
            if not data:
                continue
            # 从 asset_id（路径）提取文件名
            fake_id = ref.get("asset_id", "")
            filename = Path(fake_id).name if fake_id else "reference.png"
            # 推断 MIME 类型
            mime_type, _ = mimetypes.guess_type(filename)
            if not mime_type:
                mime_type = "image/png"
            try:
                record = store.import_media(project_id, data, filename, mime_type, {"source": ref.get("source", "Excel参考图")})
                # 用真实 asset_id 替换（不设置 url，避免被项目存储校验为外部引用）。
                ref["asset_id"] = record.get("asset_id", "")
            except Exception as error:
                logger.warning("[ExcelExpand] 参考图上传失败: %s: %s", filename, error)
            finally:
                ref.pop("data", None)


def _calculate_bounds(operations: List[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    """计算新建节点的包围盒。"""
    if not operations:
        return None

    min_x = float('inf')
    min_y = float('inf')
    max_x = float('-inf')
    max_y = float('-inf')

    for op in operations:
        if op['type'] != 'create_node':
            continue
        x = float(op.get('x', 0))
        y = float(op.get('y', 0))
        w = float(op.get('width', 0))
        h = float(op.get('height', 0))
        min_x = min(min_x, x)
        min_y = min(min_y, y)
        max_x = max(max_x, x + w)
        max_y = max(max_y, y + h)

    if min_x == float('inf'):
        return None

    return {
        "min_x": min_x,
        "min_y": min_y,
        "max_x": max_x,
        "max_y": max_y,
    }
