"""Session 管理接口 (列表 / meta / 历史 / 删除 / 改 title)。

跟 /chat 拆开, 因为这些是无 LLM 的纯 CRUD + 历史读取。

历史接口 GET /api/sessions/{sid}/messages:
  - 走 LangGraph CompiledStateGraph.aget_state(thread_id=sid)
  - state.values["messages"] 是 list[BaseMessage] (HumanMessage / AIMessage / ToolMessage)
  - 这里转成跟 /chat SSE 帧一致的 dict 列表 (text / tool_use / tool_result),
    给每个 frame 带上 (msg_uuid, index), 前端只需一套 renderer
  - 没有 model_start / done 这种瞬时帧 (运行时 emit, 不入 checkpoint)
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import get_agent
from app.agent.hitl import extract_pending_interrupt
from app.crud import chat_session as crud_chat
from app.infra.db import get_db
from app.infra.stream_buffer import stream_buffers
from app.models.session import ChatSession

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


# ─── Schemas ────────────────────────────────────────────────


class SessionMeta(BaseModel):
    """单 session 元数据 — 前端列表 / 详情都用这个."""

    session_id: str
    title: str | None
    created_at: str
    last_active_at: str
    is_streaming: bool

    @classmethod
    def from_row(cls, row: ChatSession, *, is_streaming: bool) -> "SessionMeta":
        # SQLite `func.now()` 写的是 UTC naive datetime, isoformat 不带时区 →
        # JS new Date(iso) 会当成本地时间解析, 北京时区下差 8h. 补 "Z" 显式标 UTC.
        return cls(
            session_id=row.session_id,
            title=row.title,
            created_at=_iso_z(row.created_at),
            last_active_at=_iso_z(row.last_active_at),
            is_streaming=is_streaming,
        )


def _iso_z(dt: datetime) -> str:
    return dt.isoformat() + "Z"


class CreateSessionRequest(BaseModel):
    title: str | None = None


class PatchSessionRequest(BaseModel):
    title: str | None = None


# ─── Routes ─────────────────────────────────────────────────


@router.post("", response_model=SessionMeta, summary="新建会话")
async def create_session(
    req: CreateSessionRequest, db: AsyncSession = Depends(get_db)
) -> SessionMeta:
    sid = str(uuid.uuid4())
    row = await crud_chat.create_chat_session(db, session_id=sid, title=req.title)
    return SessionMeta.from_row(row, is_streaming=False)


@router.get("", response_model=list[SessionMeta], summary="列出会话 (按 last_active_at 降序)")
async def list_sessions(db: AsyncSession = Depends(get_db)) -> list[SessionMeta]:
    rows = await crud_chat.list_chat_sessions(db)
    return [
        SessionMeta.from_row(r, is_streaming=stream_buffers.is_streaming(r.session_id))
        for r in rows
    ]


@router.get("/{sid}", response_model=SessionMeta, summary="单会话 meta")
async def get_session(sid: str, db: AsyncSession = Depends(get_db)) -> SessionMeta:
    row = await crud_chat.get_chat_session(db, sid)
    if row is None:
        raise HTTPException(404, f"session {sid} not found")
    return SessionMeta.from_row(row, is_streaming=stream_buffers.is_streaming(sid))


@router.patch("/{sid}", response_model=SessionMeta, summary="改 title")
async def patch_session(
    sid: str, req: PatchSessionRequest, db: AsyncSession = Depends(get_db)
) -> SessionMeta:
    row = await crud_chat.update_title(db, sid, req.title)
    if row is None:
        raise HTTPException(404, f"session {sid} not found")
    return SessionMeta.from_row(row, is_streaming=stream_buffers.is_streaming(sid))


@router.delete("/{sid}", summary="删 session (业务表 + 内存 buffer; checkpoint 暂保留)")
async def delete_session(sid: str, db: AsyncSession = Depends(get_db)) -> dict:
    ok = await crud_chat.delete_chat_session(db, sid)
    if not ok:
        raise HTTPException(404, f"session {sid} not found")
    stream_buffers.remove(sid)
    # checkpointer 的 thread state 暂不主动清理 — 量小且无 PII; 真要清可调
    # checkpointer.adelete_thread(...) 但接口因版本而异, 留作 v2.
    return {"deleted": sid}


@router.get("/{sid}/messages", summary="历史消息 (从 checkpoint 重建为 frame 列表)")
async def get_session_messages(
    sid: str, db: AsyncSession = Depends(get_db)
) -> dict:
    row = await crud_chat.get_chat_session(db, sid)
    if row is None:
        raise HTTPException(404, f"session {sid} not found")

    snapshot = await get_agent().aget_state({"configurable": {"thread_id": sid}})
    messages: list[Any] = (snapshot.values or {}).get("messages", []) if snapshot else []

    # HITL: 如果当前有 pending interrupt, 历史重建时把对应 tool_call 转 approval_request
    # frame 而不是 tool_start frame, 这样前端看到的是审批卡而不是 ExecBlock.
    # pending 只对应最后一条 AIMessage 上的 tool_call (历史 turn 的 tool_call 已 resolve).
    pending = extract_pending_interrupt(snapshot) if snapshot else None
    last_ai_idx = -1
    if pending:
        for i in range(len(messages) - 1, -1, -1):
            if isinstance(messages[i], AIMessage):
                last_ai_idx = i
                break

    # 预扫: 找出所有"被用户拒绝过的 tool_call_id" — middleware 自动注入的
    # ToolMessage 内容以 "User rejected the tool call" 开头. 这些 tool_call 既不
    # 应该显示成 ExecBlock(DONE), 也不该再显示按钮 — 转 approval_request frame
    # 带 initial_status="rejected" 渲染成"已拒绝"终态.
    rejected_ids: set[str] = set()
    for msg in messages:
        if isinstance(msg, ToolMessage):
            content = _content_to_text(msg.content)
            if content.startswith("User rejected the tool call"):
                tc_id = getattr(msg, "tool_call_id", "") or ""
                if tc_id:
                    rejected_ids.add(tc_id)

    frames: list[dict] = []
    for i, msg in enumerate(messages):
        frames.extend(
            _message_to_frames(
                msg,
                pending=pending if i == last_ai_idx else None,
                rejected_ids=rejected_ids,
            )
        )

    return {
        "session_id": sid,
        "frames": frames,
    }


# ─── Message → Frame 转换 ───────────────────────────────────


def _message_to_frames(
    msg: Any,
    *,
    pending: dict | None = None,
    rejected_ids: set[str] | None = None,
) -> list[dict]:
    """LangChain message → 前端 frame 列表，与 SSE 实时事件对齐 schema.

    Args:
        msg: HumanMessage / AIMessage / ToolMessage
        pending: 当 msg 是 last AIMessage 且当前有 pending interrupt 时, 传入
                 extract_pending_interrupt 的结果. AIMessage.tool_calls 里
                 name 匹配 pending.tool 的 tool_call 会转 approval_request frame
                 (而不是 tool_start frame).
        rejected_ids: 全集合 — 所有被用户拒绝过的 tool_call_id. AIMessage 里在
                      这个集合的 tool_call 转 approval_request(initial_status=rejected),
                      对应的 "User rejected..." ToolMessage 跳过 (避免出 ExecBlock).
    """
    raw_id = getattr(msg, "id", None) or ""
    # LangChain 给 message id 加了 "lc_run--" prefix，但实时 SSE 流里 msg_uuid
    # 来自 astream_events 的 run_id（裸 UUID 无 prefix）。两边要对齐前端 reducer
    # 才能按 (msg_uuid, index) 幂等 merge 同一条消息——否则历史帧和实时帧会被
    # 当成两条不同 message，渲染出双份。
    msg_uuid = raw_id.removeprefix("lc_run--")
    rejected_ids = rejected_ids or set()

    if isinstance(msg, HumanMessage):
        return [{"type": "user_prompt", "text": _content_to_text(msg.content)}]

    if isinstance(msg, AIMessage):
        out: list[dict] = []
        # 思考链 (deepseek-reasoner 调用时会带在 additional_kwargs 上)
        rc = (msg.additional_kwargs or {}).get("reasoning_content")
        if rc:
            out.append(
                {
                    "type": "reasoning",
                    "msg_uuid": msg_uuid,
                    "index": 0,
                    "text": rc,
                    "streaming": False,
                }
            )
        text = _content_to_text(msg.content)
        if text:
            out.append(
                {
                    "type": "text",
                    "msg_uuid": msg_uuid,
                    "index": 0,
                    "text": text,
                    "streaming": False,
                }
            )
        # tool_calls 是 AIMessage 上发起工具调用的列表
        for tc in getattr(msg, "tool_calls", None) or []:
            tc_name = tc.get("name", "")
            tc_id = tc.get("id", "")
            # 优先级: pending interrupt (待审批) > rejected (已拒绝终态) > 普通 tool_start
            if pending and pending.get("tool") == tc_name:
                out.append(
                    {
                        "type": "approval_request",
                        "request_id": pending["request_id"],
                        "tool": pending["tool"],
                        "args": pending["args"],
                        "allowed_decisions": pending["allowed_decisions"],
                    }
                )
            elif tc_id in rejected_ids:
                # 已拒绝终态 — request_id 用 tool_call_id 替代 (interrupt 已 resolve,
                # 原 interrupt id 拿不到了, tool_call_id 是稳定唯一的代替).
                out.append(
                    {
                        "type": "approval_request",
                        "request_id": tc_id,
                        "tool": tc_name,
                        "args": tc.get("args") or {},
                        "allowed_decisions": ["approve", "reject"],
                        "initial_status": "rejected",
                    }
                )
            else:
                out.append(
                    {
                        "type": "tool_start",
                        "tool_name": tc_name,
                        "tool_input": tc.get("args"),
                        "tool_call_id": tc_id,
                    }
                )
        return out

    if isinstance(msg, ToolMessage):
        content = _content_to_text(msg.content)
        # middleware 注入的 "User rejected..." ToolMessage 跳过 — 对应 tool_call 已经
        # 转成 approval_request(rejected), 再发 tool_end 前端会渲出 ExecBlock(DONE).
        if content.startswith("User rejected the tool call"):
            return []
        return [
            {
                "type": "tool_end",
                "tool_name": getattr(msg, "name", "") or "",
                "tool_output": content,
                "tool_call_id": getattr(msg, "tool_call_id", "") or "",
            }
        ]

    return []


def _content_to_text(content: Any) -> str:
    """LangChain content 可能是 str 也可能是 list[block dict]，统一拍成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out_parts: list[str] = []
        for b in content:
            if isinstance(b, dict):
                t = b.get("type")
                if t == "text":
                    out_parts.append(str(b.get("text", "")))
                else:
                    out_parts.append(json.dumps(b, ensure_ascii=False))
            else:
                out_parts.append(str(b))
        return "".join(out_parts)
    return str(content) if content is not None else ""
