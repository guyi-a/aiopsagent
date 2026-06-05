"""根因定位工具 (Root Cause Analysis).

三个工具拼成一个"找症状源头"工作流:
- rank_anomaly_pods    : 算法对每个 Pod 打异常分, 排序返 top-K 嫌疑名单
- get_service_topology : 服务依赖图, 看异常 Pod 在调用链哪一段
- correlate_metrics    : 两个 Pod 同 metric 的时序相关性, 验"传染"假设

agent 一般顺序: rank → 看哪个最异常 → topology 看它的下游/上游 →
correlate 验证症状是不是从源头传到下游.
"""
from __future__ import annotations

import json
import time
from typing import Literal

import httpx
import networkx as nx
from langchain_core.tools import tool
from scipy import stats

from app.anomaly.baseline import normalize_pod_to_service, resolve_metric
from app.config import settings
from app.tools.anomaly import PROMQL_TEMPLATES, _detect_one_impl
from app.tools.kubernetes import list_boutique_pod_statuses

# Boutique 服务调用拓扑 (固定的, 来自源码各服务的 *_SERVICE_ADDR env).
# 长期可换成动态发现 (解析 deployment env), 但 demo 11 个服务硬编码够用.
_BOUTIQUE_EDGES: list[tuple[str, str]] = [
    ("loadgenerator", "frontend"),
    ("frontend", "adservice"),
    ("frontend", "cartservice"),
    ("frontend", "checkoutservice"),
    ("frontend", "currencyservice"),
    ("frontend", "productcatalogservice"),
    ("frontend", "recommendationservice"),
    ("frontend", "shippingservice"),
    ("checkoutservice", "cartservice"),
    ("checkoutservice", "currencyservice"),
    ("checkoutservice", "emailservice"),
    ("checkoutservice", "paymentservice"),
    ("checkoutservice", "productcatalogservice"),
    ("checkoutservice", "shippingservice"),
    ("cartservice", "redis-cart"),
    ("recommendationservice", "productcatalogservice"),
]


# ─── rank_anomaly_pods ───────────────────────────────────────────────


@tool
def rank_anomaly_pods(
    metric: Literal["cpu", "memory", "disk_read", "disk_write"] = "cpu",
    n_sigma: float = 3.0,
    top_k: int = 5,
) -> str:
    """Rank all boutique Pods by anomaly score on a given metric, return top-K suspects.

    Internally: list pods in boutique → run detect_anomaly_kpi on each → sort by |score|
    descending → return top_k.

    Args:
        metric: cpu / memory / network_rx / network_tx / disk_read / disk_write
        n_sigma: threshold for marking anomaly (default 3.0)
        top_k: how many top suspects to return (default 5)

    Use this when you don't yet know WHICH service is the source of trouble. The
    Pod with the highest |score| is the most likely culprit (or the most affected
    downstream — combine with get_service_topology to disambiguate).
    """
    try:
        pods = list_boutique_pod_statuses()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"list pods failed: {exc}"})

    rows: list[dict] = []
    skipped: list[dict] = []
    for p in pods:
        r = _detect_one_impl(p["name"], metric, n_sigma)
        if "error" in r:
            skipped.append({"pod": p["name"], "reason": r["error"]})
            continue
        rows.append(r)

    rows.sort(key=lambda r: abs(r.get("score", 0)), reverse=True)
    return json.dumps(
        {
            "metric": resolve_metric(metric),
            "n_sigma": n_sigma,
            "top": rows[:top_k],
            "skipped": skipped,
            "total_pods": len(pods),
        }
    )


# ─── get_service_topology ────────────────────────────────────────────


@tool
def get_service_topology() -> str:
    """Return the boutique service dependency graph.

    Nodes are services (frontend, checkoutservice, ...); edges are "X calls Y"
    (directed). Returned as {"nodes": [...], "edges": [{"from","to"}, ...]} plus
    helpful indices: each node carries its in/out neighbours so you don't have to
    walk edges yourself.

    Use this to see which services are upstream/downstream of a suspect — when X
    is the source of trouble, every service in X's downstream subtree may show
    correlated symptoms.
    """
    g = nx.DiGraph()
    g.add_edges_from(_BOUTIQUE_EDGES)

    nodes_payload = []
    for n in sorted(g.nodes()):
        nodes_payload.append(
            {
                "name": n,
                "calls": sorted(g.successors(n)),       # 我调谁
                "called_by": sorted(g.predecessors(n)), # 谁调我
            }
        )
    edges_payload = [{"from": u, "to": v} for u, v in sorted(g.edges())]
    return json.dumps({"nodes": nodes_payload, "edges": edges_payload})


# ─── correlate_metrics ──────────────────────────────────────────────


def _query_prom_range(
    promql: str, minutes: int, step_seconds: int = 15
) -> tuple[list[tuple[float, float]] | None, str | None]:
    """range 查 Prometheus, 返 (series, error). series=[(ts, value), ...]."""
    end_ts = time.time()
    start_ts = end_ts - minutes * 60
    url = f"{settings.PROMETHEUS_URL.rstrip('/')}/api/v1/query_range"
    try:
        resp = httpx.get(
            url,
            params={
                "query": promql,
                "start": start_ts,
                "end": end_ts,
                "step": step_seconds,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        return None, f"prometheus request failed: {exc}"

    payload = resp.json()
    if payload.get("status") != "success":
        return None, f"prometheus error: {payload}"
    result = payload.get("data", {}).get("result", [])
    if not result:
        return None, None

    raw_series = result[0].get("values", [])
    series: list[tuple[float, float]] = []
    for ts, raw in raw_series:
        try:
            series.append((float(ts), float(raw)))
        except (TypeError, ValueError):
            continue
    return series, None


@tool
def correlate_metrics(
    pod_a: str,
    pod_b: str,
    metric: Literal["cpu", "memory", "disk_read", "disk_write"] = "cpu",
    minutes: int = 5,
) -> str:
    """Compute Pearson correlation between two Pods' time series of the same metric.

    Pulls the last `minutes` of metric values for both Pods from Prometheus, aligns
    by timestamp, and computes Pearson r. r close to ±1 → they move together
    (suggesting one's symptoms propagated to / from the other). r near 0 → no
    relationship.

    Args:
        pod_a: full Pod name
        pod_b: full Pod name
        metric: cpu / memory / network_rx / network_tx / disk_read / disk_write
        minutes: lookback window (default 5)

    Returns JSON: {pearson_r, p_value, n_points, pod_a, pod_b, metric}.

    Use after rank_anomaly_pods finds multiple anomalous Pods to confirm whether
    they're truly related (传染链) or independent.
    """
    metric_full = resolve_metric(metric)
    if metric_full is None or metric_full not in PROMQL_TEMPLATES:
        return json.dumps({"error": f"unknown or unsupported metric: {metric}"})

    promql_a = PROMQL_TEMPLATES[metric_full].format(
        ns=settings.K8S_NAMESPACE, pod=pod_a
    )
    promql_b = PROMQL_TEMPLATES[metric_full].format(
        ns=settings.K8S_NAMESPACE, pod=pod_b
    )

    series_a, err_a = _query_prom_range(promql_a, minutes)
    if err_a:
        return json.dumps({"error": err_a, "pod": pod_a})
    series_b, err_b = _query_prom_range(promql_b, minutes)
    if err_b:
        return json.dumps({"error": err_b, "pod": pod_b})

    if not series_a or not series_b:
        return json.dumps(
            {
                "error": "one or both pods returned no time series",
                "pod_a": pod_a,
                "pod_b": pod_b,
                "n_a": len(series_a or []),
                "n_b": len(series_b or []),
            }
        )

    # 按 timestamp 对齐 — Prometheus query_range 不同查询的 evaluation 时间会
    # 有毫秒级漂移 (e.g. 1780547836.370 vs 1780547836.435), float 直接比对不上,
    # round 到秒精度对齐.
    a_by_ts = {round(ts): v for ts, v in series_a}
    b_by_ts = {round(ts): v for ts, v in series_b}
    common_ts = sorted(set(a_by_ts) & set(b_by_ts))
    if len(common_ts) < 3:
        return json.dumps(
            {
                "error": "fewer than 3 common timestamps; cannot correlate",
                "n_common": len(common_ts),
            }
        )
    xs = [a_by_ts[t] for t in common_ts]
    ys = [b_by_ts[t] for t in common_ts]

    # 任一序列常量 → pearson 未定义 (分母 std=0). scipy 会 warn + 返 NaN,
    # 后续 json.dumps(NaN) 违反 JSON spec, 前端/agent 拿到困惑. 显式拦截.
    if len(set(xs)) <= 1 or len(set(ys)) <= 1:
        return json.dumps(
            {
                "error": "one of the time series is constant (likely an idle service); pearson correlation undefined",
                "pod_a": pod_a,
                "pod_b": pod_b,
                "metric": metric_full,
                "n_points": len(common_ts),
                "hint": "对常驻 idle 的服务 (e.g. redis-cart), 选别的指标 (memory) 或别的 Pod 对",
            }
        )

    try:
        result = stats.pearsonr(xs, ys)
        r = float(result.statistic)
        p = float(result.pvalue)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"pearsonr failed: {exc}"})

    return json.dumps(
        {
            "pearson_r": round(r, 4),
            "p_value": round(p, 6),
            "n_points": len(common_ts),
            "pod_a": pod_a,
            "pod_b": pod_b,
            "service_a": normalize_pod_to_service(pod_a),
            "service_b": normalize_pod_to_service(pod_b),
            "metric": metric_full,
            "minutes": minutes,
        }
    )
