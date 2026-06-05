"""演示按钮用的 chaos 注入 API。

跟 @tool 里的 inject_chaos 区别:
- @tool 给 agent 用, 只清理同名旧 CR (避免误伤别人的实验)
- 这里给 OpsPanel 一键注入按钮用, 演示场景里要"先彻底清干净再注入新的",
  所以走 _clear_all_chaos_impl + _inject_one_impl 两步.

kubernetes Python client 是同步的, 用 asyncio.to_thread 包一下避免阻塞
event loop (尤其 _clear + _inject 加起来最多 20+ 秒).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.tools.chaos import _clear_all_chaos_impl, _inject_one_impl

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chaos", tags=["chaos"])


class InjectRequest(BaseModel):
    scenario: Literal["pod_kill", "net_delay", "cpu_stress"] = Field(
        ..., description="要注入的故障场景"
    )
    duration_seconds: int = Field(
        60, ge=5, le=600, description="实验持续时长 (pod_kill 忽略)"
    )


class InjectResponse(BaseModel):
    injected: str
    kind: str
    name: str
    duration: str
    target: dict
    cleared: list[str]


@router.post(
    "/inject",
    response_model=InjectResponse,
    summary="一键注入故障 (先清掉所有旧 chaos 再注入)",
)
async def inject(req: InjectRequest) -> InjectResponse:
    cleared = await asyncio.to_thread(_clear_all_chaos_impl)
    if "error" in cleared:
        logger.error("chaos clear failed: %s", cleared["error"])
        raise HTTPException(500, detail=cleared["error"])

    result = await asyncio.to_thread(
        _inject_one_impl, req.scenario, req.duration_seconds
    )
    if "error" in result:
        logger.error("chaos inject failed: %s", result["error"])
        raise HTTPException(500, detail=result["error"])

    return InjectResponse(
        injected=result["injected"],
        kind=result["kind"],
        name=result["name"],
        duration=result["duration"],
        target=result["target"],
        cleared=cleared.get("cleared", []),
    )
