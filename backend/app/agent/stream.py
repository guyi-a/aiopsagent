"""LangGraph agent.astream_events("v2") → 前端可消费的 SSE event dict。

事件契约（与前端 lib/types.ts 严格对齐）：
  - model_start         LLM 调用开始 (`{msg_uuid}`)
  - text_delta          chunk.content 增量 (`{msg_uuid, index, text}`)
  - reasoning_delta     chunk.additional_kwargs["reasoning_content"] 增量 (`{msg_uuid, index, text}`)
  - tool_start          工具调用开始 (`{tool_name, tool_input, tool_call_id}`)
  - tool_end            工具返回 (`{tool_name, tool_output, tool_call_id}`)
  - approval_request    HITL: graph 暂停在副作用工具前等审批
                        (`{request_id, tool, args, allowed_decisions}`)
                        agent 不会自己继续, 由 chat.py /approve 启新 task 调
                        stream_agent(run_input=Command(resume=...)) 推进
  - done                流结束 (turn 真正结束)
  - error               异常 (`{message}`)

为什么需要 (msg_uuid, index):
  StreamBuffer 的重连机制要求重放时把同 (msg_uuid, index) 的 delta 折叠成
  完整 frame；前端 reducer 也按 (msg_uuid, index) 幂等 merge。所以每条 delta
  必须携带稳定的 (msg_uuid, index) 才能跨连接合并不重不漏。

  msg_uuid 取自 LangGraph 事件的 `run_id` —— 一个 LLM 调用从 on_chat_model_start
  到 on_chat_model_end 同享一个 run_id，正好对应"一条 assistant message"语义。
  index 当前固定为 0：DeepSeek 的 chunk 里 text 和 reasoning 各只有一个流，
  type 已经把两路区分开（text vs reasoning），同 type 内一个 message 一个 block。

状态机 (跑完后的状态分支):
  - 检测到 pending interrupt → yield approval_request, 不 yield done
    (chat.py 看到 approval_request 会 buffer.mark_waiting_approval, 不 finish)
  - 正常 END → yield done
    (chat.py 看到 done 会 buffer.finish)
  - 异常 → yield error
    (chat.py 看到 error 会 buffer.finish, error 也算 turn 结束)
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator

from langchain_core.messages import HumanMessage

from .hitl import extract_pending_interrupt

logger = logging.getLogger(__name__)


async def stream_agent_message(
    agent: Any,
    message: str,
    *,
    thread_id: str,
) -> AsyncIterator[dict]:
    """跑 agent 一段 (新 turn): inputs = {"messages":[HumanMessage(message)]}."""
    async for ev in _stream_one_run(
        agent,
        run_input={"messages": [HumanMessage(content=message)]},
        thread_id=thread_id,
    ):
        yield ev


async def stream_agent_resume(
    agent: Any,
    decision: str,
    *,
    thread_id: str,
) -> AsyncIterator[dict]:
    """审批后继续: inputs = Command(resume={"decisions": [{"type": decision}]}).

    decision 必须是 "approve" 或 "reject" (跟 HumanInTheLoopMiddleware 的
    allowed_decisions 对齐). reject 时 middleware 自动注入 "User rejected..."
    ToolMessage, agent 接着推理 + END.
    """
    from langgraph.types import Command  # 延迟 import

    async for ev in _stream_one_run(
        agent,
        run_input=Command(resume={"decisions": [{"type": decision}]}),
        thread_id=thread_id,
    ):
        yield ev


async def _stream_one_run(
    agent: Any,
    *,
    run_input: Any,
    thread_id: str,
) -> AsyncIterator[dict]:
    """单段 graph 运行的核心循环.

    跑 astream_events → 转 SSE event dict → yield. 跑完后明确状态分支:
      pending interrupt → approval_request (不 done)
      正常结束          → done
      异常              → error (return, 不再 yield done)
    """
    # recursion_limit: 默认 25 对我们的复杂诊断 turn 太紧 — 一次根因分析常调 5+ 工具
    # (load_skill + list_active_chaos + rank_anomaly_pods + detect_anomaly_kpi × N
    # + get_service_topology + correlate_metrics ...), 每个工具 ≈ 2 super step,
    # 加 reasoning step 很快超 25. 设 100 留够余量.
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": 100,
    }
    current_msg_uuid: str | None = None

    try:
        async for ev in agent.astream_events(run_input, config=config, version="v2"):
            kind = ev.get("event")

            if kind == "on_chat_model_start":
                current_msg_uuid = ev.get("run_id")
                yield {"type": "model_start", "msg_uuid": current_msg_uuid}

            elif kind == "on_chat_model_stream":
                chunk = ev["data"].get("chunk")
                if chunk is None:
                    continue
                msg_uuid = current_msg_uuid or ev.get("run_id", "")

                # 思考链 (仅 deepseek-reasoner 有)
                rc = (chunk.additional_kwargs or {}).get("reasoning_content")
                if rc:
                    yield {
                        "type": "reasoning_delta",
                        "msg_uuid": msg_uuid,
                        "index": 0,
                        "text": rc,
                    }

                # 正文 token
                content = chunk.content
                if content:
                    yield {
                        "type": "text_delta",
                        "msg_uuid": msg_uuid,
                        "index": 0,
                        "text": content,
                    }

            elif kind == "on_chat_model_end":
                current_msg_uuid = None

            elif kind == "on_tool_start":
                yield {
                    "type": "tool_start",
                    "tool_name": ev.get("name", ""),
                    "tool_input": ev["data"].get("input"),
                    "tool_call_id": ev.get("run_id", ""),
                }

            elif kind == "on_tool_end":
                output = ev["data"].get("output")
                # output 可能是 ToolMessage 也可能是裸 str —— 都拍成字符串
                output_text = getattr(output, "content", None)
                if output_text is None:
                    output_text = str(output) if output is not None else ""
                yield {
                    "type": "tool_end",
                    "tool_name": ev.get("name", ""),
                    "tool_output": output_text,
                    "tool_call_id": ev.get("run_id", ""),
                }

        # ── 流跑完, 明确状态分支 ──────────────────────────────────────
        # 检查 graph 是真 END 了还是停在 HumanInTheLoopMiddleware 等审批.
        # 不能靠 state.next 的字符串名 (升级可能变), 用 extract_pending_interrupt
        # 解析 state.tasks[*].interrupts 是更稳的判断.
        state = await agent.aget_state(config)
        pending = extract_pending_interrupt(state)
        if pending is not None:
            yield {"type": "approval_request", **pending}
            return  # 不 yield done, chat.py 收到 approval_request 会 mark_waiting_approval

    except Exception as exc:
        logger.exception("stream_agent 出错")
        yield {"type": "error", "message": str(exc)}
        return

    yield {"type": "done"}
