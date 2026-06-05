"""FastAPI 入口。lifespan 负责 alembic 迁移 + agent runtime 初始化。"""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.agent.graph import init_agent_runtime, shutdown_agent_runtime
from app.config import settings
from app.routers import (
    chaos_router,
    chat_router,
    health_router,
    ops_router,
    sessions_router,
)

logging.basicConfig(level=settings.LOG_LEVEL)
logger = logging.getLogger(__name__)

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
_ALEMBIC_INI = _BACKEND_ROOT / "alembic.ini"


def _run_alembic_upgrade_sync() -> None:
    """同步函数，给 asyncio.to_thread 用。

    alembic env.py 内部用 `asyncio.run(run_async_migrations())` 启自己的
    event loop；如果在 lifespan 里直接调，会跟 uvicorn 已经在跑的 loop 撞，
    报 "coroutine never awaited"。所以 lifespan 用 to_thread 把整个 alembic
    流程隔离到子线程的独立 event loop 里。
    """
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(_ALEMBIC_INI))
    cfg.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    command.upgrade(cfg, "head")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(_run_alembic_upgrade_sync)
    logger.info("alembic upgrade head 完成")
    await init_agent_runtime()
    logger.warning("✅ AIOps Agent backend ready on http://0.0.0.0:8081")
    yield
    await shutdown_agent_runtime()
    logger.info("AIOps Agent backend stopped")


app = FastAPI(title="AIOps Agent", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5188", "http://127.0.0.1:5188"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Session-Id"],
)

app.include_router(health_router)
app.include_router(ops_router)
app.include_router(chat_router)
app.include_router(sessions_router)
app.include_router(chaos_router)

# 部署模式: serve 前端 SPA. 本地 dev 时 web/dist 不存在 (Vite dev server 自己 serve),
# 这里 graceful skip 不强制依赖. 默认路径是 /app/web (Docker 镜像里 COPY 的位置),
# 也可以由 env WEB_DIST 覆盖. 必须在所有 API router 注册之后 mount, 否则 "/"
# 会拦截 API 请求.
_web_dist = Path(os.environ.get("WEB_DIST", "/app/web"))
if _web_dist.is_dir() and (_web_dist / "index.html").is_file():
    app.mount(
        "/", StaticFiles(directory=str(_web_dist), html=True), name="web"
    )
    logger.warning("✅ serving frontend SPA from %s", _web_dist)
else:
    logger.info("no frontend dist at %s — dev mode (Vite serves frontend)", _web_dist)
