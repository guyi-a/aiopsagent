"""全局配置，pydantic-settings 读 .env。"""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ 根目录（config.py 位于 backend/app/config.py）
_BACKEND_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── LLM ──────────────────────────────────────────────
    DEEPSEEK_API_KEY: str = ""

    # ── Cluster 接入 ──────────────────────────────────────
    PROMETHEUS_URL: str = "http://prometheus.monitoring:9090"
    K8S_NAMESPACE: str = "boutique"
    K8S_CONTEXT: str = "minikube"

    # ── 通用 ──────────────────────────────────────────────
    AIOPSAGENT_ENV: str = "local"
    LOG_LEVEL: str = "INFO"

    # ── 数据库（仿 PentaLoom）────────────────────────────
    # 业务库：sessions / 未来其它业务表
    DATABASE_URL: str = f"sqlite+aiosqlite:///{_BACKEND_ROOT / 'data' / 'aiopsagent.db'}"
    # LangGraph checkpointer 库（与业务库分离，避免 schema 耦合）
    CHECKPOINT_DB_PATH: str = str(_BACKEND_ROOT / "data" / "checkpoints.db")
    # 数据目录
    DATA_DIR: Path = _BACKEND_ROOT / "data"

    # ── 异常检测 baseline ─────────────────────────────────
    # 健康基线 CSV 所在目录。本地默认指向用户 Documents；部署到 K8s 时
    # 可以通过 .env 覆盖（或者打进镜像里改成 /app/baselines）。
    BASELINE_DIR: Path = Path.home() / "Documents" / "软件测试与维护" / "data" / "baseline"

    def ensure_dirs(self) -> None:
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_dirs()
