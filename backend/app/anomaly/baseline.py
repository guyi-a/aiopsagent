"""Baseline 数据访问层 + 异常打分 (robust z-score / MAD).

baseline CSV 在 settings.BASELINE_DIR (默认 ~/Documents/软件测试与维护/data/baseline/),
文件名 baseline_<metric>.csv (例如 baseline_cpu_usage_rate.csv).

CSV schema (我们关心的): timestamp, value, pod, namespace + 一堆 K8s metadata.

Pod 名带 ReplicaSet hash 后缀 (e.g. "frontend-5b69787fb8-zz5ks"), 我们按 service
聚合 → 把 hash 后缀剥掉拿"frontend"作 key.

打分方法 (Step A 升级: 3σ → robust z-score):
  score = (current - median) / (1.4826 * MAD)

  其中 MAD = median(|x - median(x)|), 1.4826 是正态分布校正系数让 MAD ≈ σ.
  对比 3σ (经典 z-score) 的好处:
    - median + MAD 是 robust statistics, 不被历史尖刺/outlier 拉偏
    - n_sigma=3 阈值的语义保留 ("99.7% 置信区间")
    - 算法签名/工具签名不变, agent / 前端 / skill 都不用动

  MAD == 0 (baseline 完全平稳) → fallback 到经典 z-score (mean/std);
  std 也 0 → degenerate (current == median 返 0, 否则 ±9).

启动时 lazy 加载 baseline → 模块级缓存 {mean, std, median, mad, n}. 一次加载多用.
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app.config import settings

logger = logging.getLogger(__name__)

# 正态分布下 MAD * 1.4826 ≈ σ (https://en.wikipedia.org/wiki/Median_absolute_deviation)
# 用这个常数把 MAD 标准化, robust z-score 跟经典 z-score 数值可比, n_sigma=3 含义一致.
_MAD_TO_SIGMA = 1.4826

# Pod 名 hash 后缀: <deployment>-<rs-hash>-<pod-hash>
# rs-hash 通常 8-10 位 hex, pod-hash 5 位 alphanumeric
_HASH_SUFFIX = re.compile(r"-[a-f0-9]{8,10}-[a-z0-9]{5}$")

# Agent 友好的简短指标名 → CSV 文件里的全名
METRIC_ALIASES: dict[str, str] = {
    "cpu": "cpu_usage_rate",
    "memory": "memory_working_set",
    "network_rx": "network_rx_rate",
    "network_tx": "network_tx_rate",
    "disk_read": "disk_read_rate",
    "disk_write": "disk_write_rate",
    "pod_ready": "pod_ready",
    "pod_restarts": "pod_restarts",
    "pod_status": "pod_status",
}

# 反向: 完整 metric 名也接受 (用户/agent 直接传 "cpu_usage_rate" 也能 work)
KNOWN_METRICS: set[str] = set(METRIC_ALIASES.values())


def normalize_pod_to_service(pod_name: str) -> str:
    """frontend-5b69787fb8-zz5ks → frontend.

    跟前端 OpsPanel.shortPodName 同正则, 保持归一化一致.
    """
    return _HASH_SUFFIX.sub("", pod_name)


def resolve_metric(metric: str) -> str | None:
    """简短别名 / 全名 → 全名. 不识别返 None."""
    if metric in KNOWN_METRICS:
        return metric
    return METRIC_ALIASES.get(metric)


@lru_cache(maxsize=1)
def _all_baseline_stats() -> dict[str, dict[str, dict[str, float]]]:
    """加载所有 baseline CSV → {metric_full_name: {service: {mean, std, median, mad, n}}}.

    一次加载, 模块级缓存. 同时算出经典 (mean/std) + robust (median/mad) 两套统计量,
    deviation_score 优先 robust, MAD == 0 时 fallback 到 mean/std.
    """
    base_dir = Path(settings.BASELINE_DIR)
    if not base_dir.is_dir():
        logger.warning("baseline dir 不存在: %s — 异常检测将无 baseline 可用", base_dir)
        return {}

    out: dict[str, dict[str, dict[str, float]]] = {}
    for csv_path in sorted(base_dir.glob("baseline_*.csv")):
        metric = csv_path.stem.removeprefix("baseline_")
        try:
            df = pd.read_csv(csv_path, usecols=["timestamp", "value", "pod"])
        except Exception as exc:  # noqa: BLE001 — load 失败不致命, 继续下一个
            logger.warning("failed to load %s: %s", csv_path.name, exc)
            continue

        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df = df.dropna(subset=["value", "pod"])
        if df.empty:
            continue

        df["service"] = df["pod"].astype(str).map(normalize_pod_to_service)
        out[metric] = {}
        for svc, group in df.groupby("service"):
            series = group["value"]
            n = len(series)
            if n < 5:
                continue  # 数据点太少, 统计无意义
            median = float(series.median())
            mad = float((series - median).abs().median())
            std_val = series.std()
            std = float(std_val) if n > 1 and pd.notna(std_val) else 0.0
            out[metric][svc] = {
                "mean": float(series.mean()),
                "std": std,
                "median": median,
                "mad": mad,
                "n": n,
            }
    logger.info(
        "baseline 加载完成: %d 个 metric, 共 %d 个 (metric, service) 组合",
        len(out),
        sum(len(v) for v in out.values()),
    )
    return out


def get_baseline(service: str, metric: str) -> dict[str, float] | None:
    """查 (service, metric) 的 baseline 统计 dict {mean, std, median, mad, n}. 找不到返 None."""
    metric_full = resolve_metric(metric)
    if metric_full is None:
        return None
    return _all_baseline_stats().get(metric_full, {}).get(service)


def list_baseline_services(metric: str | None = None) -> list[str]:
    """列出 baseline 里有数据的所有 service. metric 可选过滤."""
    stats = _all_baseline_stats()
    if metric:
        m = resolve_metric(metric)
        if m is None:
            return []
        return sorted(stats.get(m, {}).keys())
    services: set[str] = set()
    for svc_map in stats.values():
        services.update(svc_map.keys())
    return sorted(services)


# ─── 打分算法: robust z-score (MAD) + fallback 经典 z-score ──────────


def mad_sigma(baseline: dict[str, float]) -> float:
    """robust z-score 的分母: 1.4826 * MAD, 等价于"标准差"语义."""
    return _MAD_TO_SIGMA * baseline.get("mad", 0.0)


def deviation_score(
    current_value: float, baseline: dict[str, float]
) -> tuple[float, str]:
    """当前值偏离 baseline 多少个 σ. 返 (score, method).

    score > 0  →  current 比 baseline "更大"
    score < 0  →  current 比 baseline "更小"
    abs(score) >= n_sigma → 异常

    method 取值:
      "robust_z_mad"          → 用了 robust z-score (优先, MAD > 0 时)
      "z_mean_std_fallback"   → MAD == 0 时退化到经典 z-score (mean/std)
      "degenerate"            → MAD 和 std 都 0 (baseline 完全平稳), 返 0 或 ±9
    """
    median = baseline["median"]
    sigma_robust = mad_sigma(baseline)
    if sigma_robust > 0:
        return (current_value - median) / sigma_robust, "robust_z_mad"

    # MAD == 0 fallback: 经典 z-score (mean/std)
    mean = baseline["mean"]
    std = baseline["std"]
    diff = current_value - mean
    if std > 0:
        return diff / std, "z_mean_std_fallback"

    # std 也 0: baseline 完全不动
    if diff == 0:
        return 0.0, "degenerate"
    return (9.0 if diff > 0 else -9.0), "degenerate"


def is_anomaly(
    current_value: float, baseline: dict[str, float], n_sigma: float = 3.0
) -> bool:
    """n_sigma 阈值判异常. 用 robust z-score (MAD 优先, 否则 fallback)."""
    score, _ = deviation_score(current_value, baseline)
    return abs(score) >= n_sigma

