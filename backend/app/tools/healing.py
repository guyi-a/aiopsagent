"""故障恢复工具 — 高风险动作，未来需配合 HITL 审批。

restart_pod  → CoreV1.delete_namespaced_pod (Deployment 会自动重建)
scale_deployment → AppsV1.patch_namespaced_deployment_scale
rollout_restart_deployment → patch spec.template.metadata.annotations 加时间戳，
  跟 `kubectl rollout restart` 等价 (改 podTemplate 触发 rolling update)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from kubernetes import client
from kubernetes.client.rest import ApiException
from langchain_core.tools import tool

from app.config import settings
from app.tools.kubernetes import _ensure_kube


@tool
def restart_pod(pod_name: str) -> str:
    """Restart a Pod by deleting it (its Deployment / ReplicaSet recreates a new one).

    HIGH-RISK: this temporarily breaks the service until the new Pod is Ready.
    Use only when describe_pod / logs strongly indicate the Pod is stuck and
    a restart is the right fix.
    """
    _ensure_kube()
    v1 = client.CoreV1Api()
    try:
        v1.delete_namespaced_pod(pod_name, settings.K8S_NAMESPACE)
    except ApiException as exc:
        return json.dumps(
            {
                "error": f"delete pod failed: {exc.reason}",
                "pod": pod_name,
                "status": exc.status,
            }
        )
    return json.dumps({"deleted": pod_name, "note": "Deployment will recreate it"})


@tool
def scale_deployment(deployment_name: str, replicas: int) -> str:
    """Scale a Deployment to a target replica count.

    HIGH-RISK: scaling down can drop in-flight requests; scaling up consumes
    cluster resources. Sensible bounds are 1..5 for boutique demo services.

    Args:
        deployment_name: name in the boutique namespace (e.g. "checkoutservice")
        replicas: target replica count
    """
    if replicas < 0:
        return json.dumps({"error": "replicas must be >= 0", "given": replicas})

    _ensure_kube()
    apps = client.AppsV1Api()
    try:
        # patch /scale subresource — 比 patch 整个 deployment 更轻
        apps.patch_namespaced_deployment_scale(
            name=deployment_name,
            namespace=settings.K8S_NAMESPACE,
            body={"spec": {"replicas": replicas}},
        )
    except ApiException as exc:
        return json.dumps(
            {
                "error": f"scale failed: {exc.reason}",
                "deployment": deployment_name,
                "status": exc.status,
            }
        )
    return json.dumps({"scaled": deployment_name, "replicas": replicas})


@tool
def rollout_restart_deployment(deployment_name: str) -> str:
    """Trigger a rolling restart of a Deployment (equivalent to `kubectl rollout restart`).

    Adds a `kubectl.kubernetes.io/restartedAt` annotation on the podTemplate, which
    forces K8s to roll out new Pods one by one with no downtime (assuming
    replicas > 1 and a sensible RollingUpdate strategy).

    Use this for "I want fresh Pods but no downtime" — preferable to restart_pod
    when the Deployment has multiple replicas.
    """
    _ensure_kube()
    apps = client.AppsV1Api()

    # ISO8601 with Z suffix, matches kubectl behaviour
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    patch = {
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {
                        "kubectl.kubernetes.io/restartedAt": now,
                    }
                }
            }
        }
    }
    try:
        apps.patch_namespaced_deployment(
            name=deployment_name,
            namespace=settings.K8S_NAMESPACE,
            body=patch,
        )
    except ApiException as exc:
        return json.dumps(
            {
                "error": f"rollout restart failed: {exc.reason}",
                "deployment": deployment_name,
                "status": exc.status,
            }
        )
    return json.dumps({"rollout_restarted": deployment_name, "at": now})
