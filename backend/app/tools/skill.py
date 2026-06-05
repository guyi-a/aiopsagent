"""Skill 加载工具.

agent 看 SYSTEM_PROMPT 里的 skill 清单 → 按症状选 → 调这个 tool 拿完整 SOP →
按 SOP 执行其他真实工具. 前端把这个工具的调用渲染成"📚 已加载 Skill" 的特殊
卡片 (不可展开), 区别于普通 ToolRow.
"""
from __future__ import annotations

import json

from langchain_core.tools import tool

from app.skills import list_skills_metadata, load_skill_content


@tool
def load_skill(name: str) -> str:
    """Load the full step-by-step playbook (a "skill") for a specific scenario.

    The available skill names + one-line descriptions are listed under
    "Available skills" in your system prompt. Pick the one matching the user's
    symptom and call this tool BEFORE running diagnostic tools — the skill tells
    you which tools to call in what order, what evidence to gather, and how to
    phrase the conclusion.

    Args:
        name: skill name from the list (e.g. "network_delay_response")

    Returns:
        The skill's full markdown SOP, or an error JSON if name is unknown.
    """
    content = load_skill_content(name)
    if content is None:
        available = [n for n, _ in list_skills_metadata()]
        return json.dumps(
            {"error": f"unknown skill: {name}", "available": available},
            ensure_ascii=False,
        )
    return content
