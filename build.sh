#!/usr/bin/env bash
# build aiopsagent 镜像并推到 minikube 内置 containerd.
# 跟 boutique 其他服务的 build 流程一致 (minikube image build, 不用本机 Podman).
set -eo pipefail

cd "$(dirname "$0")"
ROOT="$PWD"

BASELINE_SRC="$HOME/Documents/软件测试与维护/data/baseline"
BASELINE_DST="$ROOT/backend/baselines"

# ── 准备 baseline 数据 ──────────────────────────────────────
if [[ ! -d "$BASELINE_SRC" ]]; then
  echo "⚠️  baseline 数据源不存在: $BASELINE_SRC"
  echo "   异常检测工具会因为没 baseline 而 fallback 报错, 但 agent 其它工具仍可用."
  echo "   要修复, 把 baseline_*.csv 放到上述目录."
  mkdir -p "$BASELINE_DST"  # 空目录, 让 Dockerfile 的 COPY 不报错
else
  echo "→ 同步 baseline 数据到 backend/baselines/"
  mkdir -p "$BASELINE_DST"
  cp -R "$BASELINE_SRC"/. "$BASELINE_DST/"
  echo "  共 $(find "$BASELINE_DST" -name '*.csv' | wc -l | tr -d ' ') 个 CSV 文件"
fi

# ── build 镜像 ──────────────────────────────────────────────
TAG="boutique-local/aiopsagent:v1"
echo
echo "→ minikube image build -t $TAG"
echo "  (build 在 minikube VM 内部, 不依赖本机 Podman/Docker)"
minikube image build -t "$TAG" -f Dockerfile .

# minikube image build 即使内部 docker build 失败有时也 exit 0, 显式确认镜像
# 真的在 minikube containerd 里, 别让 ✅ 误导.
if ! minikube image ls 2>/dev/null | grep -qF "$TAG"; then
  echo
  echo "❌ build 命令退出, 但镜像没出现在 minikube containerd —— 上面有 ERROR 日志, 修后重跑."
  exit 1
fi

echo
echo "✅ 镜像已建好并加载到 minikube containerd:"
minikube image ls | grep -F "$TAG"

echo
echo "下一步: kubectl apply -f k8s/"
