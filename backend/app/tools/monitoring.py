"""Prometheus 查询工具。"""
from __future__ import annotations

import json

import httpx
from langchain_core.tools import tool

from app.config import settings


@tool
def query_prometheus(promql: str) -> str:
    """Run an instant PromQL query against the cluster Prometheus and return the raw JSON.

    Use this to read metrics like CPU usage, memory, request rate, error rate.
    Example queries:
      - sum(rate(container_cpu_usage_seconds_total{namespace="boutique"}[1m])) by (pod)
      - up{namespace="boutique"}
      - kube_pod_container_status_restarts_total{namespace="boutique"}
    """
    url = f"{settings.PROMETHEUS_URL.rstrip('/')}/api/v1/query"
    try:
        resp = httpx.get(url, params={"query": promql}, timeout=10.0)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        return json.dumps({"error": f"prometheus request failed: {exc}", "url": url})
    return resp.text
