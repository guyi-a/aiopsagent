"""HITL helper: 从 LangGraph state 提取 pending interrupt 数据.

HumanInTheLoopMiddleware 触发 interrupt 时, 它把 (要审批的工具调用, 允许的决策类型)
打包成一个 Interrupt 对象写进 state.tasks[*].interrupts. 这个 helper 把那串结构
拍平成前端友好的 dict.

数据结构 (来自实测):
    state.tasks[i].interrupts[j] = Interrupt(
        value={
            "action_requests": [
                {"name": "restart_pod", "args": {"pod_name": "frontend-..."}, "description": "..."}
            ],
            "review_configs": [
                {"action_name": "restart_pod", "allowed_decisions": ["approve", "reject"]}
            ],
        },
        id="3ec174870e6f1d095e63f4612c0afc8b",  # LangGraph 分配的稳定 id, 我们当 request_id 用
    )

注意: 一次 interrupt 理论上可能多 action (agent 一次 plan 多 tool_call), 但 demo
场景单 tool 居多. 这里简化为返回第一个; 如果以后要支持批量审批, 改 list 返回即可.
"""
from __future__ import annotations

from typing import Any


def extract_pending_interrupt(state: Any) -> dict | None:
    """从 graph state 提取 pending interrupt. 找不到返 None.

    Args:
        state: agent.aget_state(config) 的返回值

    Returns:
        {
            "request_id": str,              # = LangGraph interrupt.id, 稳定不变
            "tool": str,                    # 待审批的工具名 (e.g. "restart_pod")
            "args": dict,                   # 工具入参 (脱敏后给用户看)
            "allowed_decisions": list[str], # ["approve", "reject"]
        }
        或 None (无 pending)
    """
    for task in (getattr(state, "tasks", None) or []):
        for irq in (getattr(task, "interrupts", None) or []):
            value = getattr(irq, "value", None) or {}
            actions = value.get("action_requests") or []
            if not actions:
                continue
            action = actions[0]  # 简化: 取第一个 action
            configs = value.get("review_configs") or []
            allowed: list[str] = ["approve", "reject"]  # 默认
            for cfg in configs:
                if cfg.get("action_name") == action.get("name"):
                    allowed = cfg.get("allowed_decisions") or allowed
                    break
            return {
                "request_id": getattr(irq, "id", ""),
                "tool": action.get("name") or "unknown",
                "args": action.get("args") or {},
                "allowed_decisions": allowed,
            }
    return None
