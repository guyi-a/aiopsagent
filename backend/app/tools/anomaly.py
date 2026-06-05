"""异常检测工具 (KPI 维度).

把"K8s 标 Running 的 Pod 是不是真健康"这个判断, 从 agent 的文字推理转成
算法判断. 当前用 3σ 占位, 未来可换 IsolationForest / LSTM-AE 而工具签名不变.

代码结构:
- _detect_one_impl: 纯函数核心 (查 baseline + 查 Prometheus + 算 score), 返 dict
- @tool detect_anomaly_kpi: wrapper, 把 dict 序列化成 JSON 给 agent
- rca.rank_anomaly_pods 直接调 _detect_one_impl 复用核心逻辑
"""
from __future__ import annotations

import json
from typing import Literal

import httpx
from langchain_core.tools import tool

from app.anomaly.baseline import (
    deviation_score,
    get_baseline,
    list_baseline_services,
    mad_sigma,
    normalize_pod_to_service,
    resolve_metric,
)
from app.config import settings

# 简短/全名 metric → PromQL 模板. {ns} {pod} 占位 service-namespace + pod-name.
#
# 设计要点 — PromQL 必须跟 baseline 采集时的语义一致, 否则 mean/std 不可比:
# - baseline 采集用 rate(container_..._total{namespace="..."}[1m]) 不 sum, 所以
#   每个 (pod, cpu, timestamp) 是一条独立 sample, groupby(service).mean 是
#   per-row 平均 (即 per-cpu per-second). detect 当前值要复现这个形态, 用 avg.
# - cadvisor 在这个 minikube 不暴露 image label, 所以不能加 image!="" filter.
# - network rx/tx 的 baseline 是 per-interface (不带 pod 维度), KPI 异常检测
#   是 per-pod 形态, 形态不匹配, 这里不暴露 — 网络异常请用 query_prometheus
#   直接跑 PromQL.
PROMQL_TEMPLATES: dict[str, str] = {
    "cpu_usage_rate": (
        'avg(rate(container_cpu_usage_seconds_total{{namespace="{ns}",pod="{pod}"}}[1m]))'
    ),
    "memory_working_set": (
        'avg(container_memory_working_set_bytes{{namespace="{ns}",pod="{pod}"}})'
    ),
    "disk_read_rate": (
        'avg(rate(container_fs_reads_bytes_total{{namespace="{ns}",pod="{pod}"}}[1m]))'
    ),
    "disk_write_rate": (
        'avg(rate(container_fs_writes_bytes_total{{namespace="{ns}",pod="{pod}"}}[1m]))'
    ),
}


def _query_prom_instant(promql: str) -> tuple[float | None, str | None]:
    """instant 查 Prometheus, 返 (value, error). value 为 None 表示没数据."""
    url = f"{settings.PROMETHEUS_URL.rstrip('/')}/api/v1/query"
    try:
        resp = httpx.get(url, params={"query": promql}, timeout=10.0)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        return None, f"prometheus request failed: {exc}"

    payload = resp.json()
    if payload.get("status") != "success":
        return None, f"prometheus error: {payload}"
    result = payload.get("data", {}).get("result", [])
    if not result:
        return None, None
    raw = result[0].get("value", [None, None])[1]
    try:
        return float(raw), None
    except (TypeError, ValueError):
        return None, f"unparseable value: {raw!r}"


def _detect_one_impl(pod_name: str, metric: str, n_sigma: float) -> dict:
    """核心: 查 baseline + 查 Prometheus 当前值 + 算 deviation. 返 dict.

    rank_anomaly_pods 也调这个 (避免 ".invoke({...})" 的 schema 验证开销).
    """
    metric_full = resolve_metric(metric)
    if metric_full is None:
        return {"error": f"unknown metric: {metric}", "pod": pod_name}

    if metric_full not in PROMQL_TEMPLATES:
        return {
            "error": f"metric '{metric_full}' baseline 已加载但 PromQL 模板未定义",
            "supported": sorted(PROMQL_TEMPLATES.keys()),
            "pod": pod_name,
        }

    service = normalize_pod_to_service(pod_name)
    baseline = get_baseline(service, metric_full)
    if baseline is None:
        return {
            "error": f"no baseline for service={service}, metric={metric_full}",
            "available_services": list_baseline_services(metric_full),
            "pod": pod_name,
        }

    promql = PROMQL_TEMPLATES[metric_full].format(
        ns=settings.K8S_NAMESPACE, pod=pod_name
    )
    current, err = _query_prom_instant(promql)
    if err is not None:
        return {"error": err, "promql": promql, "pod": pod_name}
    if current is None:
        return {
            "error": "prometheus returned no data for this pod/metric",
            "promql": promql,
            "hint": "Pod 可能刚重启 / 不在 scrape 范围 / Prometheus 还没抓到第一个点",
            "pod": pod_name,
        }

    score, method = deviation_score(current, baseline)
    return {
        "anomaly": abs(score) >= n_sigma,
        "score": round(score, 3),
        "score_method": method,  # robust_z_mad / z_mean_std_fallback / degenerate
        "current": round(current, 6),
        "baseline": {
            "median": round(baseline["median"], 6),
            "mad": round(baseline["mad"], 6),
            "mad_sigma": round(mad_sigma(baseline), 6),  # robust z-score 的分母
            "mean": round(baseline["mean"], 6),
            "std": round(baseline["std"], 6),
            "n": baseline["n"],
        },
        # 旧字段保留兼容 (skill 文档里写过 baseline_mean/std, agent 可能引用)
        "baseline_mean": round(baseline["mean"], 6),
        "baseline_std": round(baseline["std"], 6),
        "n_sigma": n_sigma,
        "service": service,
        "pod": pod_name,
        "metric": metric_full,
    }


@tool
def detect_anomaly_kpi(
    pod_name: str,
    metric: Literal["cpu", "memory", "disk_read", "disk_write"] = "cpu",
    n_sigma: float = 3.0,
) -> str:
    """Detect whether a Pod's current KPI is anomalous compared to the healthy baseline.

    The healthy baseline was collected from a 99-minute window of the cluster running
    normally. This tool queries Prometheus for the Pod's CURRENT value, then computes
    a robust z-score: (current - median) / (1.4826 * MAD), where MAD is the Median
    Absolute Deviation. robust z-score is preferred over the classic (mean/std) one
    because it's insensitive to historical outliers/spikes; n_sigma=3 means "the
    current value is 3 robust σ away from baseline median", abs(score) >= n_sigma → anomaly.

    Edge cases: if MAD == 0 (baseline completely flat in median), falls back to
    classic z-score (mean/std). The `score_method` field in the response tells you
    which was used.

    Args:
        pod_name: full Pod name (e.g. "frontend-5b69787fb8-zz5ks")
        metric: cpu / memory / disk_read / disk_write
        n_sigma: deviation threshold (default 3.0)

    Returns JSON with: anomaly (bool), score (signed σ), current, baseline_mean,
    baseline_std, n_sigma, service, pod, metric.

    使用场景: K8s 标 Running 的 Pod 也可能"亚健康" (CPU 飙了/延迟涨了/内存爬升).
    K8s 自身不知道这种, 这个工具能算法识别. 诊断"用户反馈慢"时先调它确认是不是
    真有指标偏离, 而不是凭推理猜.
    """
    return json.dumps(_detect_one_impl(pod_name, metric, n_sigma))
