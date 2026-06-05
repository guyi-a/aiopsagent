# aiopsagent 镜像 — 单容器 serve 前后端 (跟 boutique 其他服务对齐 arm64 原生).
#
# 多阶段:
#   1) web-builder: node:20-alpine 用 pnpm build 前端 → /web/dist
#   2) runtime:     python:3.12-slim, pip install 后端 + 拷前端 dist + baseline 数据
#
# Build context: src/aiopsagent/ (Dockerfile 同级目录)
# baseline 数据由 build.sh 预先从 ~/Documents/.../data/baseline 复制到
# backend/baselines/ (该目录被 .gitignore 排除, 不进 git).

ARG BUILDPLATFORM=linux/arm64
ARG TARGETARCH=arm64

# ─── stage 1: 前端 build ────────────────────────────────────────────────
FROM --platform=$BUILDPLATFORM node:22-alpine AS web-builder

WORKDIR /web

RUN corepack enable

# 先只装依赖, 利用 layer cache. 改源码不会重装 npm.
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY web/ ./
RUN pnpm build
# 输出: /web/dist


# ─── stage 2: 后端 runtime ──────────────────────────────────────────────
FROM --platform=$BUILDPLATFORM python:3.12-slim

WORKDIR /app

# 先 COPY 依赖描述 + 最少 module 文件, pip install, 这层会被 cache.
# (改 app 业务代码不会重装 deps.)
COPY backend/pyproject.toml ./backend/
COPY backend/app/__init__.py ./backend/app/
RUN pip install --no-cache-dir /app/backend && rm -rf /root/.cache

# COPY 实际后端代码 (这层频繁变, 但只占很小空间)
COPY backend/app/ ./backend/app/
COPY backend/alembic/ ./backend/alembic/
COPY backend/alembic.ini ./backend/

# baseline 数据 (build.sh 负责把 ~/Documents/.../baseline 复制到这里)
COPY backend/baselines/ ./backend/baselines/

# 前端 dist (来自 stage 1)
COPY --from=web-builder /web/dist ./web/

# SQLite 写在这里 — 部署时建议用 emptyDir 或 PVC 挂在 /app/backend/data
RUN mkdir -p /app/backend/data

# 容器内 baseline 路径不同, 必须用 env 覆盖默认值 (默认是 ~/Documents/...)
ENV BASELINE_DIR=/app/backend/baselines

EXPOSE 8081

WORKDIR /app/backend

# 不用 [server] 而用 uvicorn 直接跑, 避免 reload / extra worker 复杂度
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8081"]
