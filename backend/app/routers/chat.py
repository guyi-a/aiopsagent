"""SSE 聊天接口 + 重连接口 + HITL 审批接口。

POST /api/chat/stream:
  - 解析/创建 session_id
  - StreamBufferManager.create_for_turn(sid)
  - asyncio.create_task 后台跑 agent → 每帧 buffer.append
  - 直接返 StreamingResponse(buf.stream_all()) 让首连也走 buffer 订阅
  - 客户端 abort 不影响 agent 跑完: 后续 GET /resume 仍能拉到完整流
  - HITL: 检测到 approval_request 时 buffer.mark_waiting_approval, 不 finish

POST /api/chat/{sid}/approve:
  - 用户在前端审批卡点 允许/拒绝 后调
  - aget_state 校验 request_id 跟当前 pending interrupt 匹配 (防过期/多 tab 误触)
  - 启新 background task 跑 stream_agent_resume(decision) → 写入同一 buffer

GET /api/chat/{sid}/resume:
  - buffer 活着 (STREAMING / WAITING_APPROVAL) → stream_all 重放 + 续订阅
  - buffer 不在但 checkpoint 有 pending interrupt → 重建 buffer + 注入 approval_request
    (后端重启后恢复的关键路径)
  - 都没有 → 204
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import get_agent
from app.agent.hitl import extract_pending_interrupt
from app.agent.stream import stream_agent_message, stream_agent_resume
from app.crud import chat_session as crud_chat
from app.infra.db import get_db
from app.infra.stream_buffer import StreamStatus, stream_buffers

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat", tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    session_id: str | None = Field(
        None,
        description="留空 → 自动创建会话；服务返回 X-Session-Id header 给前端记下",
    )


class ApprovalRequest(BaseModel):
    request_id: str = Field(..., description="approval_request event 里的 request_id")
    approved: bool = Field(..., description="True=允许, False=拒绝")


def _format_sse(event: dict) -> str:
    """单条 SSE block：event 行 + data 行 + 空行。"""
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _resolve_session(req: ChatRequest, db: AsyncSession) -> str:
    """没带 session_id → 新建一个；带了 → 校验存在。返回最终 sid。"""
    if req.session_id:
        existing = await crud_chat.get_chat_session(db, req.session_id)
        if existing is None:
            raise HTTPException(404, f"session {req.session_id} not found")
        await crud_chat.touch_last_active(db, req.session_id)
        return req.session_id

    sid = str(uuid.uuid4())
    title = req.message[:30] + ("…" if len(req.message) > 30 else "")
    await crud_chat.create_chat_session(db, session_id=sid, title=title)
    return sid


async def _consume_event_stream(sid: str, event_stream) -> None:
    """通用消费循环: 把 stream_agent_* 的 event dict 流接入 buffer.

    状态分支 (跟 stream.py 状态机对应):
      - approval_request → buffer.mark_waiting_approval (不 finish, 等 /approve)
      - done / error     → buffer.finish (turn 结束)
      - 其它             → buffer.append (普通 chunk)

    异常路径:
      - CancelledError: emit error + raise + 走 finally finish
      - 其它 Exception: emit error + 走 finally finish
    """
    buf = stream_buffers.get(sid)
    if buf is None:
        logger.error("stream_buffer should exist for sid=%s", sid)
        return

    waiting_approval = False
    try:
        async for ev in event_stream:
            chunk = _format_sse(ev)
            if ev.get("type") == "approval_request":
                buf.mark_waiting_approval(chunk)
                waiting_approval = True
                # generator return 后会自动退出, 不 break (留 finally 处理)
            else:
                buf.append(chunk)
    except asyncio.CancelledError:
        logger.info("chat task cancelled (session=%s)", sid)
        buf.append(_format_sse({"type": "error", "message": "cancelled"}))
        raise
    except Exception as exc:
        logger.exception("chat task failed (session=%s)", sid)
        buf.append(_format_sse({"type": "error", "message": str(exc)}))
    finally:
        if not waiting_approval:
            buf.finish()
        # WAITING_APPROVAL 状态: 不 finish, 等 /approve 启新 task


async def _run_agent_message(sid: str, message: str) -> None:
    """新 turn task."""
    await _consume_event_stream(
        sid,
        stream_agent_message(get_agent(), message, thread_id=sid),
    )


async def _run_agent_resume(sid: str, decision: str) -> None:
    """审批后 resume task."""
    await _consume_event_stream(
        sid,
        stream_agent_resume(get_agent(), decision, thread_id=sid),
    )


# ─── POST /stream ──────────────────────────────────────────────────────


@router.post("/stream", summary="发一条消息, SSE 流回 (支持后续 /resume 重连)")
async def chat_stream(
    req: ChatRequest, db: AsyncSession = Depends(get_db)
) -> StreamingResponse:
    sid = await _resolve_session(req, db)

    buf = stream_buffers.create_for_turn(sid)
    buf.set_user_prompt(req.message)
    task = asyncio.create_task(_run_agent_message(sid, req.message))
    buf.set_task(task)

    return StreamingResponse(
        buf.stream_all(),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, "X-Session-Id": sid},
    )


# ─── POST /approve ─────────────────────────────────────────────────────


@router.post("/{sid}/approve", summary="HITL 审批: 允许/拒绝当前 pending interrupt")
async def approve(sid: str, req: ApprovalRequest) -> dict:
    """用户在前端审批卡点 允许/拒绝 后调.

    - aget_state 校验当前真的有 pending interrupt 且 request_id 匹配 (防过期按钮 / 多 tab 误触)
    - 启新 background task 跑 stream_agent_resume(decision) → 写入同一 buffer
    - 前端继续从已建的 SSE 连接读后续 chunks (审批结果 + agent 继续推理)
    """
    # 1) 校验 graph 真的停在 interrupt 上, 且 request_id 匹配
    state = await get_agent().aget_state({"configurable": {"thread_id": sid}})
    pending = extract_pending_interrupt(state)
    if pending is None:
        raise HTTPException(
            status_code=409,
            detail="no pending interrupt for this session (already approved / rejected / expired)",
        )
    if pending["request_id"] != req.request_id:
        raise HTTPException(
            status_code=409,
            detail=f"request_id mismatch (current pending = {pending['request_id'][:8]}…)",
        )

    # 2) buffer 必须存在 (理论上一定在, 因为 pending interrupt 意味着 turn 还没结束)
    buf = stream_buffers.get(sid)
    if buf is None or buf.status == StreamStatus.COMPLETE:
        # 兜底: 重建一个 buffer 让新订阅有地方写. 不太可能走到 (除非进程刚重启,
        # /resume 还没来得及重建 buffer 就已经 /approve, 罕见)
        buf = stream_buffers.create_for_turn(sid)
        buf.status = StreamStatus.WAITING_APPROVAL

    # 3) 状态变回 STREAMING, 启新 task 跑 resume
    buf.resume_streaming()
    decision = "approve" if req.approved else "reject"
    task = asyncio.create_task(_run_agent_resume(sid, decision))
    buf.set_task(task)

    return {"status": "ok", "decision": decision}


# ─── GET /resume ───────────────────────────────────────────────────────


@router.get("/{sid}/resume", summary="重连/订阅当前 turn 的 SSE 流")
async def resume(sid: str) -> Response:
    """重连接当前 turn.

    分支:
      1. buffer 活着 (STREAMING / WAITING_APPROVAL) → stream_all 重放 + 续订阅
      2. buffer 不在或 COMPLETE, 但 checkpoint 有 pending interrupt → 重建 buffer +
         注入 approval_request 给前端 (后端重启后恢复路径)
      3. 都没有 → 204

    场景 2 是 "后端重启不丢审批" 的关键: in-memory buffer 没了, 但 LangGraph
    AsyncSqliteSaver 持久化了 state, 包括 pending interrupt 数据.
    """
    buf = stream_buffers.get(sid)

    # 分支 1: buffer 活着, 直接 stream
    if buf is not None and buf.status != StreamStatus.COMPLETE:
        user_prompt = buf.user_prompt
        stream = buf.stream_all()

        async def _with_user_prompt() -> AsyncIterator[str]:
            if user_prompt:
                yield _format_sse({"type": "user_prompt", "text": user_prompt})
            async for chunk in stream:
                yield chunk

        return StreamingResponse(
            _with_user_prompt(),
            media_type="text/event-stream",
            headers={**SSE_HEADERS, "X-Session-Id": sid},
        )

    # 分支 2: 看 checkpoint 是否有 pending interrupt (后端重启场景)
    try:
        state = await get_agent().aget_state({"configurable": {"thread_id": sid}})
        pending = extract_pending_interrupt(state)
    except Exception as exc:
        logger.warning("aget_state failed for sid=%s: %s", sid[:8], exc)
        pending = None

    if pending is not None:
        # 重建 buffer + 注入 approval_request, 让前端能看到审批卡 + 后续 /approve 能 work
        new_buf = stream_buffers.create_for_turn(sid)
        approval_chunk = _format_sse({"type": "approval_request", **pending})
        new_buf.mark_waiting_approval(approval_chunk)
        logger.info("resumed pending interrupt from checkpoint for sid=%s", sid[:8])

        async def _replay_one() -> AsyncIterator[str]:
            # 注: 后端重启场景下 buffer 是新建的, 历史已 emit 的 chunks 没了 (在前一个
            # 进程的内存里). 客户端能拿到的就是当前 approval_request. 历史对话依靠
            # /sessions/{sid}/messages 从 checkpoint 重建.
            async for chunk in new_buf.stream_all():
                yield chunk

        return StreamingResponse(
            _replay_one(),
            media_type="text/event-stream",
            headers={**SSE_HEADERS, "X-Session-Id": sid},
        )

    # 分支 3: 都没有 → 204
    return Response(status_code=204)
