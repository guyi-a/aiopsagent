from __future__ import annotations

import logging
from typing import Any

import aiosqlite
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.config import settings
from app.tools import ALL_TOOLS

from .llm import get_reasoner_llm
from .prompts import SYSTEM_PROMPT

logger = logging.getLogger(__name__)

# 高风险副作用工具集合: middleware 会在它们执行前 interrupt graph 等用户审批.
# 注意: 这里的名字必须跟 @tool 的 .name 完全一致, 否则 middleware 不会拦截.
HIGH_RISK_TOOLS: set[str] = {
    "inject_chaos",
    "cancel_chaos",
    "restart_pod",
    "scale_deployment",
    "rollout_restart_deployment",
}

_conn: aiosqlite.Connection | None = None
_saver: AsyncSqliteSaver | None = None
_agent: Any = None


async def init_agent_runtime() -> None:
    global _conn, _saver, _agent
    if _agent is not None:
        return

    _conn = await aiosqlite.connect(settings.CHECKPOINT_DB_PATH)
    _saver = AsyncSqliteSaver(_conn)
    await _saver.setup()

    # HumanInTheLoopMiddleware: 在 HIGH_RISK_TOOLS 执行前暂停 graph.
    # interrupt 数据 + state 自动持久化到 checkpointer, 即使后端重启也能恢复
    # (前端访问 session 时通过 aget_state 拿回 pending interrupt).
    hitl = HumanInTheLoopMiddleware(
        interrupt_on={
            name: {"allowed_decisions": ["approve", "reject"]}
            for name in HIGH_RISK_TOOLS
        }
    )

    _agent = create_agent(
        model=get_reasoner_llm(),
        tools=ALL_TOOLS,
        system_prompt=SYSTEM_PROMPT,
        checkpointer=_saver,
        middleware=[hitl],
    )
    logger.info("agent ready (model=deepseek-reasoner, HITL on %d tools)", len(HIGH_RISK_TOOLS))


async def shutdown_agent_runtime() -> None:
    global _conn, _saver, _agent
    if _conn is not None:
        await _conn.close()
    _conn = None
    _saver = None
    _agent = None


def get_agent() -> Any:
    if _agent is None:
        raise RuntimeError("agent runtime not initialized")
    return _agent


def get_checkpointer() -> AsyncSqliteSaver:
    if _saver is None:
        raise RuntimeError("agent runtime not initialized")
    return _saver
