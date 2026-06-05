"""ChatSession（用户视角的会话）CRUD。

仿 PentaLoom `pentaloom/crud/chat_session.py`。

设计要点:
  - session_id 由调用方生成（UUID），不在这里发——chat 路由 / streambuffer
    都需要拿同一个 sid 用，外部生成更顺。
  - touch_last_active 每次 /chat 续聊后刷，给前端做"最近会话"排序。
  - 没有 mounted_dirs 相关的方法（model 里就没这字段）。
"""
from __future__ import annotations

from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import func

from app.models.session import ChatSession


async def create_chat_session(
    db: AsyncSession, *, session_id: str, title: str | None = None
) -> ChatSession:
    row = ChatSession(session_id=session_id, title=title)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def get_chat_session(
    db: AsyncSession, session_id: str
) -> ChatSession | None:
    result = await db.execute(
        select(ChatSession).where(ChatSession.session_id == session_id)
    )
    return result.scalar_one_or_none()


async def list_chat_sessions(db: AsyncSession) -> list[ChatSession]:
    result = await db.execute(
        select(ChatSession).order_by(ChatSession.last_active_at.desc())
    )
    return list(result.scalars().all())


async def touch_last_active(db: AsyncSession, session_id: str) -> None:
    await db.execute(
        update(ChatSession)
        .where(ChatSession.session_id == session_id)
        .values(last_active_at=func.now())
    )
    await db.commit()


async def update_title(
    db: AsyncSession, session_id: str, title: str | None
) -> ChatSession | None:
    await db.execute(
        update(ChatSession)
        .where(ChatSession.session_id == session_id)
        .values(title=title)
    )
    await db.commit()
    return await get_chat_session(db, session_id)


async def delete_chat_session(db: AsyncSession, session_id: str) -> bool:
    result = await db.execute(
        sa_delete(ChatSession).where(ChatSession.session_id == session_id)
    )
    await db.commit()
    return (result.rowcount or 0) > 0
