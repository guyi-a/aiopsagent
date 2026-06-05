#!/usr/bin/env bash
# 一键起前后端 dev：后端 8081 + 前端 5188。
# Ctrl+C 同时杀两个子进程（trap EXIT 兜底）。
set -eo pipefail

cd "$(dirname "$0")"
ROOT="$PWD"

# 后端 venv 检查
if [[ ! -d backend/.venv ]]; then
  echo "❌ backend/.venv 不存在。先在 backend/ 跑 'python3 -m venv .venv && source .venv/bin/activate && pip install -e .'"
  exit 1
fi

# 前端 node_modules 检查
if [[ ! -d web/node_modules ]]; then
  echo "❌ web/node_modules 不存在。先在 web/ 跑 'pnpm install'"
  exit 1
fi

# 子进程 PID 收集，trap EXIT 时一并杀
PIDS=()

cleanup() {
  echo
  echo "🛑 stopping..."
  for pid in "${PIDS[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
    fi
  done
  # 给 1s 优雅退出，超时 -9
  sleep 1
  for pid in "${PIDS[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill -9 "$pid" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT INT TERM

wait_for_backend() {
  local url="http://127.0.0.1:8081/api/health"
  local max_attempts=60
  local attempt=1

  echo "⏳ waiting for backend health..."
  while [[ $attempt -le $max_attempts ]]; do
    if curl -fsS "$url" >/dev/null 2>&1; then
      echo "✅ backend ready"
      return 0
    fi

    # 如果 backend 进程已经退出，不继续等 web 启动。
    for pid in "${PIDS[@]}"; do
      if ! ps -p "$pid" >/dev/null 2>&1; then
        echo "❌ backend exited before becoming healthy"
        wait "$pid" || true
        exit 1
      fi
    done

    sleep 0.5
    attempt=$((attempt + 1))
  done

  echo "❌ backend health check timed out: $url"
  exit 1
}

# ── backend ──────────────────────────────────────────────
(
  cd "$ROOT/backend"
  source .venv/bin/activate
  exec uvicorn app.main:app \
    --host 0.0.0.0 --port 8081 2>&1 | sed -e 's/^/[backend] /'
) &
PIDS+=($!)

wait_for_backend

# ── frontend ─────────────────────────────────────────────
(
  cd "$ROOT/web"
  exec pnpm dev --host 0.0.0.0 --port 5188 --strictPort 2>&1 | sed -e 's/^/[web] /'
) &
PIDS+=($!)

echo "🚀 backend=8081 / web=5188 — Ctrl+C 退出"
echo

# 等任一子进程退出（健康检查：任何一个挂了就一起收）。
# macOS 自带 Bash 3.2 不支持 `wait -n`，所以用轮询兼容旧版本。
while true; do
  for pid in "${PIDS[@]}"; do
    if ! ps -p "$pid" >/dev/null 2>&1; then
      wait "$pid" || true
      exit 1
    fi
  done
  sleep 1
done
