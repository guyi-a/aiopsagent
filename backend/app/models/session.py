"""ChatSession 业务表。

仿 PentaLoom `pentaloom/models/session.py`。

历史持久化（messages / tool_calls）不自建表，由 LangGraph 的 AsyncSqliteSaver
checkpointer 自动写入 `data/checkpoints.db`，session_id ↔ thread_id 一一对应。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db import Base


class ChatSession(Base):
    """用户视角的会话：标题 + 时间戳。

    没有 mounted_dirs（PentaLoom 特有的工作区挂载概念，AIOps Agent 不需要——
    工具直接读集群，没有"用户授权目录"语义）。
    """

    __tablename__ = "chat_sessions"

    session_id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
