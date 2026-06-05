"""ChaosMesh 故障注入工具。

ChaosMesh CRD 在 chaos-mesh.org/v1alpha1，但实验本身部署到目标 ns
(boutique)，跟被注入服务同命名空间。

三个预设场景与 ~/Documents/软件测试与维护/chaos/ 下的 YAML 一一对应，
内联在代码里好处是不依赖外部文件，部署到 K8s 时直接打进镜像。

代码结构:
- _build_manifest / _inject_one_impl / _clear_all_chaos_impl 是纯函数 helper,
  返回 dict, 同时被 @tool wrapper (agent 用) 和 routers/chaos.py (HTTP API
  用, demo 按钮触发) 复用.
- @tool wrapper 只负责把 dict 序列化成 JSON 字符串给 LangChain.
"""
from __future__ import annotations

import copy
import json
import time
from typing import Literal

from kubernetes import client
from kubernetes.client.rest import ApiException
from langchain_core.tools import tool

from app.config import settings
from app.tools.kubernetes import _ensure_kube

CHAOS_GROUP = "chaos-mesh.org"
CHAOS_VERSION = "v1alpha1"

# 场景名 → ChaosMesh 元数据 + spec 模板
SCENARIOS: dict[str, dict] = {
    "pod_kill": {
        "kind": "PodChaos",
        "plural": "podchaos",
        "name": "boutique-pod-kill",
        "supports_duration": False,
        "spec": {
            "action": "pod-kill",
            "mode": "one",
            "selector": {
                "namespaces": ["boutique"],
                "labelSelectors": {"app": "frontend"},
            },
        },
    },
    "net_delay": {
        "kind": "NetworkChaos",
        "plural": "networkchaos",
        "name": "boutique-net-delay",
        "supports_duration": True,
        "spec": {
            "action": "delay",
            "mode": "all",
            "selector": {
                "namespaces": ["boutique"],
                "labelSelectors": {"app": "checkoutservice"},
            },
            "delay": {"latency": "200ms", "correlation": "50", "jitter": "50ms"},
            "duration": "5m",
        },
    },
    "cpu_stress": {
        "kind": "StressChaos",
        "plural": "stresschaos",
        "name": "boutique-cpu-stress",
        "supports_duration": True,
        "spec": {
            "mode": "one",
            "selector": {
                "namespaces": ["boutique"],
                "labelSelectors": {"app": "recommendationservice"},
            },
            "stressors": {"cpu": {"workers": 2, "load": 80}},
            "duration": "5m",
        },
    },
}

# list_active_chaos 扫描的 kind 列表（覆盖三个 demo 场景；其它 ChaosMesh kind
# 如 IOChaos / TimeChaos / DNSChaos 当前 demo 用不到，先不扫）
_KINDS_TO_LIST: list[tuple[str, str]] = [
    ("PodChaos", "podchaos"),
    ("NetworkChaos", "networkchaos"),
    ("StressChaos", "stresschaos"),
]


def _build_manifest(scenario: str, duration_seconds: int | None) -> dict:
    cfg = SCENARIOS[scenario]
    spec = copy.deepcopy(cfg["spec"])
    if cfg["supports_duration"] and duration_seconds:
        spec["duration"] = f"{duration_seconds}s"
    return {
        "apiVersion": f"{CHAOS_GROUP}/{CHAOS_VERSION}",
        "kind": cfg["kind"],
        "metadata": {"name": cfg["name"], "namespace": settings.K8S_NAMESPACE},
        "spec": spec,
    }


# ─── helper: 注入单个场景（删同名 + 等清完 + 创建）────────────────────────


def _inject_one_impl(scenario: str, duration_seconds: int) -> dict:
    """注入一个 chaos 场景。返回 dict (含 "injected" 或 "error")。

    流程: 删同名旧 CR (如有) → 轮询等真消失 → 创建新 CR.
    K8s delete 是异步软删除 (ChaosMesh CR 有 finalizer), 立刻 create 同名
    CR 会撞 409 Conflict, 所以必须等真消失.
    """
    if scenario not in SCENARIOS:
        return {"error": f"unknown scenario: {scenario}"}

    _ensure_kube()
    cfg = SCENARIOS[scenario]
    body = _build_manifest(scenario, duration_seconds)
    api = client.CustomObjectsApi()

    # 1) 删同名旧 CR（如果有）
    try:
        api.delete_namespaced_custom_object(
            group=CHAOS_GROUP,
            version=CHAOS_VERSION,
            namespace=settings.K8S_NAMESPACE,
            plural=cfg["plural"],
            name=cfg["name"],
        )
    except ApiException as exc:
        if exc.status != 404:
            return {
                "error": f"failed to clear previous experiment: {exc.reason}",
                "scenario": scenario,
                "status": exc.status,
            }

    # 2) 轮询等旧 CR 真消失（最多 10 秒）
    for _ in range(20):
        try:
            api.get_namespaced_custom_object(
                group=CHAOS_GROUP,
                version=CHAOS_VERSION,
                namespace=settings.K8S_NAMESPACE,
                plural=cfg["plural"],
                name=cfg["name"],
            )
            time.sleep(0.5)
        except ApiException as exc:
            if exc.status == 404:
                break
            return {
                "error": f"failed waiting for old CR deletion: {exc.reason}",
                "scenario": scenario,
                "status": exc.status,
            }

    # 3) 创建新 CR
    try:
        api.create_namespaced_custom_object(
            group=CHAOS_GROUP,
            version=CHAOS_VERSION,
            namespace=settings.K8S_NAMESPACE,
            plural=cfg["plural"],
            body=body,
        )
    except ApiException as exc:
        return {
            "error": f"chaos inject failed: {exc.reason}",
            "scenario": scenario,
            "status": exc.status,
        }

    return {
        "injected": scenario,
        "kind": cfg["kind"],
        "name": cfg["name"],
        "duration": f"{duration_seconds}s" if cfg["supports_duration"] else "instant",
        "target": cfg["spec"]["selector"]["labelSelectors"],
    }


# ─── helper: 强删所有 chaos CR（演示按钮的"先清干净"用）─────────────────


def _clear_all_chaos_impl() -> dict:
    """强删 boutique ns 里所有 chaos CR。返回 {"cleared": [...]} 或 error。

    流程: 列所有 kind → 每个 CR 先 patch finalizers=null → 再 delete →
    最后轮询等 list 真为空（最多 10 秒）.

    剥 finalizer 是因为 ChaosMesh 自身的 finalizer 经常卡住 (踩过坑),
    剥掉后 K8s 立刻清理, 不卡 demo 节奏.
    """
    _ensure_kube()
    api = client.CustomObjectsApi()
    cleared: list[str] = []

    for kind, plural in _KINDS_TO_LIST:
        try:
            resp = api.list_namespaced_custom_object(
                group=CHAOS_GROUP,
                version=CHAOS_VERSION,
                namespace=settings.K8S_NAMESPACE,
                plural=plural,
            )
        except ApiException as exc:
            if exc.status == 404:
                continue  # CRD 没装就跳过
            return {"error": f"list {kind} failed: {exc.reason}"}

        for item in resp.get("items", []):
            name = (item.get("metadata") or {}).get("name")
            if not name:
                continue
            # 剥 finalizer
            try:
                api.patch_namespaced_custom_object(
                    group=CHAOS_GROUP,
                    version=CHAOS_VERSION,
                    namespace=settings.K8S_NAMESPACE,
                    plural=plural,
                    name=name,
                    body={"metadata": {"finalizers": None}},
                )
            except ApiException:
                pass  # 剥失败也继续 delete (best effort)
            # delete
            try:
                api.delete_namespaced_custom_object(
                    group=CHAOS_GROUP,
                    version=CHAOS_VERSION,
                    namespace=settings.K8S_NAMESPACE,
                    plural=plural,
                    name=name,
                )
            except ApiException as exc:
                if exc.status != 404:
                    pass  # best effort; 已经被别人删了也没关系
            cleared.append(f"{kind}/{name}")

    # 轮询等 list 真为空
    for _ in range(20):
        any_left = False
        for _kind, plural in _KINDS_TO_LIST:
            try:
                resp = api.list_namespaced_custom_object(
                    group=CHAOS_GROUP,
                    version=CHAOS_VERSION,
                    namespace=settings.K8S_NAMESPACE,
                    plural=plural,
                )
                if resp.get("items"):
                    any_left = True
                    break
            except ApiException:
                pass
        if not any_left:
            break
        time.sleep(0.5)

    return {"cleared": cleared}


# ─── @tool wrapper ─────────────────────────────────────────────────────


@tool
def inject_chaos(
    scenario: Literal["pod_kill", "net_delay", "cpu_stress"],
    duration_seconds: int = 60,
) -> str:
    """Inject a ChaosMesh fault into the boutique namespace.

    Three predefined scenarios:
      - pod_kill   : kill the frontend Pod (instant, duration ignored)
      - net_delay  : add 200ms ± 50ms latency to checkoutservice traffic
      - cpu_stress : pin recommendationservice to 80% CPU on 2 workers

    Args:
        scenario: which fault to inject
        duration_seconds: how long the fault lasts (default 60s; ignored for pod_kill)

    Use this proactively to verify a hypothesis ("I think the slowness comes from
    network delay — let me inject a small delay and see if symptoms match"). The
    fault auto-revokes after duration. Returns success/error JSON.
    """
    return json.dumps(_inject_one_impl(scenario, duration_seconds))


@tool
def cancel_chaos(
    scenario: Literal["pod_kill", "net_delay", "cpu_stress"],
) -> str:
    """Cancel an active ChaosMesh experiment by scenario name.

    Returns {"cancelled": scenario} on success, or notes if no experiment was active.
    """
    if scenario not in SCENARIOS:
        return json.dumps({"error": f"unknown scenario: {scenario}"})

    _ensure_kube()
    cfg = SCENARIOS[scenario]
    api = client.CustomObjectsApi()
    try:
        api.delete_namespaced_custom_object(
            group=CHAOS_GROUP,
            version=CHAOS_VERSION,
            namespace=settings.K8S_NAMESPACE,
            plural=cfg["plural"],
            name=cfg["name"],
        )
    except ApiException as exc:
        if exc.status == 404:
            return json.dumps({"cancelled": scenario, "note": "no active experiment"})
        return json.dumps(
            {"error": f"chaos cancel failed: {exc.reason}", "status": exc.status}
        )
    return json.dumps({"cancelled": scenario})


@tool
def list_active_chaos() -> str:
    """List ChaosMesh experiments currently active in the boutique namespace.

    Returns a list of {kind, name, action, target, duration, phase} per experiment.
    Use this BEFORE diagnosing symptoms — if a chaos experiment is running, the
    symptoms may be intentional, not a real fault.
    """
    _ensure_kube()
    api = client.CustomObjectsApi()
    out: list[dict] = []
    for kind, plural in _KINDS_TO_LIST:
        try:
            resp = api.list_namespaced_custom_object(
                group=CHAOS_GROUP,
                version=CHAOS_VERSION,
                namespace=settings.K8S_NAMESPACE,
                plural=plural,
            )
        except ApiException as exc:
            if exc.status == 404:
                continue
            return json.dumps({"error": f"list {kind} failed: {exc.reason}"})

        for item in resp.get("items", []):
            spec = item.get("spec") or {}
            metadata = item.get("metadata") or {}
            status = item.get("status") or {}
            out.append(
                {
                    "kind": kind,
                    "name": metadata.get("name"),
                    "action": spec.get("action"),
                    "target": (spec.get("selector") or {}).get("labelSelectors") or {},
                    "duration": spec.get("duration"),
                    "phase": (status.get("experiment") or {}).get("desiredPhase"),
                    "created_at": metadata.get("creationTimestamp"),
                    "deletion_timestamp": metadata.get("deletionTimestamp"),
                }
            )
    return json.dumps(out, ensure_ascii=False)
