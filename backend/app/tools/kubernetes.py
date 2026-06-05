"""Kubernetes 集群查询工具。"""
from __future__ import annotations

import json
from typing import TypedDict

from kubernetes import client, config
from kubernetes.client.rest import ApiException
from langchain_core.tools import tool

from app.config import settings

_kube_loaded = False


class PodStatus(TypedDict):
    name: str
    phase: str
    ready: bool
    restarts: int
    node: str | None


def _ensure_kube():
    """懒加载 kubeconfig，本地 dev 走 ~/.kube/config，集群内运行走 in-cluster。"""
    global _kube_loaded
    if _kube_loaded:
        return
    try:
        config.load_incluster_config()
    except config.ConfigException:
        try:
            config.load_kube_config(context=settings.K8S_CONTEXT or None)
        except config.ConfigException:
            contexts, _ = config.list_kube_config_contexts()
            fallback = next(
                (
                    item["name"]
                    for item in contexts or []
                    if item.get("name") == settings.K8S_CONTEXT
                ),
                None,
            ) or next((item["name"] for item in contexts or []), None)
            if fallback is None:
                raise
            config.load_kube_config(context=fallback)
    _kube_loaded = True


@tool
def list_boutique_pods() -> str:
    """List all Pods in the boutique namespace with their status, restart count, and node.

    Returns a compact JSON array. Use this to check whether services are healthy
    or stuck in CrashLoopBackOff / Pending / etc.
    """
    return json.dumps(list_boutique_pod_statuses(), ensure_ascii=False)


def list_boutique_pod_statuses() -> list[PodStatus]:
    """Return current Pod statuses from Kubernetes for API/tool reuse."""
    _ensure_kube()
    v1 = client.CoreV1Api()
    pods = v1.list_namespaced_pod(settings.K8S_NAMESPACE)
    rows: list[PodStatus] = []
    for p in pods.items:
        cs = p.status.container_statuses or []
        restarts = sum(c.restart_count for c in cs)
        rows.append(
            {
                "name": p.metadata.name,
                "phase": p.status.phase,
                "ready": all(c.ready for c in cs) if cs else False,
                "restarts": restarts,
                "node": p.spec.node_name,
            }
        )
    return rows


@tool
def describe_pod(pod_name: str) -> str:
    """Get detailed status for a single Pod: phase, container states (waiting/running/terminated
    with reasons), labels, and the most recent K8s events on this Pod.

    Use this AFTER list_boutique_pods shows a Pod is unhealthy — describe_pod tells you WHY
    (CrashLoopBackOff reason, ImagePullBackOff message, OOMKilled, etc.).
    """
    _ensure_kube()
    v1 = client.CoreV1Api()
    try:
        pod = v1.read_namespaced_pod(pod_name, settings.K8S_NAMESPACE)
    except ApiException as exc:
        return json.dumps({"error": f"pod lookup failed: {exc.reason}", "pod": pod_name})

    containers = []
    for c in pod.status.container_statuses or []:
        info = {"name": c.name, "image": c.image, "ready": c.ready, "restarts": c.restart_count}
        st = c.state
        if st and st.waiting:
            info |= {"state": "waiting", "reason": st.waiting.reason, "message": st.waiting.message}
        elif st and st.running:
            info |= {"state": "running", "started_at": str(st.running.started_at)}
        elif st and st.terminated:
            info |= {
                "state": "terminated",
                "reason": st.terminated.reason,
                "exit_code": st.terminated.exit_code,
            }
        containers.append(info)

    events: list[dict] = []
    try:
        ev_resp = v1.list_namespaced_event(
            settings.K8S_NAMESPACE,
            field_selector=f"involvedObject.name={pod_name}",
        )
        sorted_evs = sorted(
            ev_resp.items,
            key=lambda e: e.last_timestamp or e.event_time or "",
        )[-10:]
        for e in sorted_evs:
            events.append(
                {
                    "type": e.type,
                    "reason": e.reason,
                    "message": e.message,
                    "count": e.count,
                    "last_seen": str(e.last_timestamp) if e.last_timestamp else None,
                }
            )
    except ApiException:
        # events 拉不到不致命，主体信息照样返回
        pass

    return json.dumps(
        {
            "name": pod.metadata.name,
            "phase": pod.status.phase,
            "node": pod.spec.node_name,
            "labels": pod.metadata.labels or {},
            "containers": containers,
            "events": events,
        },
        ensure_ascii=False,
        default=str,
    )


@tool
def get_pod_logs(pod_name: str, tail: int = 50, since_seconds: int = 300) -> str:
    """Fetch recent stdout/stderr logs from a Pod's main container.

    Args:
        pod_name: full Pod name (e.g. "frontend-7f8b9c-x2k9p")
        tail: max number of lines to return (default 50)
        since_seconds: only logs from the last N seconds (default 300 = 5 min)

    Use this to confirm error messages after describe_pod shows a Pod is failing,
    or to inspect a healthy Pod's behaviour. For multi-container Pods only the
    first container is read (boutique services are all single-container).
    """
    _ensure_kube()
    v1 = client.CoreV1Api()
    try:
        pod = v1.read_namespaced_pod(pod_name, settings.K8S_NAMESPACE)
        container_name = pod.spec.containers[0].name if pod.spec.containers else None
        # kubernetes client 经典坑: read_namespaced_pod_log 默认走 deserialize 时
        # 用 str(bytes) 而不是 bytes.decode()，结果是 "b'...'" 这种 repr 形式。
        # _preload_content=False 拿原始 urllib3 response, 自己 decode 干净。
        resp = v1.read_namespaced_pod_log(
            pod_name,
            settings.K8S_NAMESPACE,
            container=container_name,
            tail_lines=tail,
            since_seconds=since_seconds,
            _preload_content=False,
        )
        logs = resp.data.decode("utf-8", errors="replace") if resp.data else ""
    except ApiException as exc:
        return json.dumps({"error": f"log fetch failed: {exc.reason}", "pod": pod_name})

    return logs or "(no logs in this window)"
