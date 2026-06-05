from langchain_deepseek import ChatDeepSeek

from app.config import settings


def get_chat_llm() -> ChatDeepSeek:
    return ChatDeepSeek(
        model="deepseek-chat",
        api_key=settings.DEEPSEEK_API_KEY,
        streaming=True,
        temperature=0.2,
    )


def get_reasoner_llm() -> ChatDeepSeek:
    # deepseek-reasoner 已同时支持思考链 (reasoning_content) + tool calling，
    # 直接当主 agent 模型用即可。
    return ChatDeepSeek(
        model="deepseek-reasoner",
        api_key=settings.DEEPSEEK_API_KEY,
        streaming=True,
    )
