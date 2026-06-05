"""Operational readout endpoints for the frontend side panel."""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from kubernetes import client

from app.config import settings
from app.tools.kubernetes import _ensure_kube
from app.tools.kubernetes import list_boutique_pod_statuses

router = APIRouter(prefix="/api/ops", tags=["ops"])


class PodStatus(BaseModel):
    name: str
    phase: str
    ready: bool
    restarts: int
    node: str | None = None


class PodsReadout(BaseModel):
    namespace: str
    total: int
    ready: int
    pods: list[PodStatus]
    error: str | None = None


class ConsoleLink(BaseModel):
    label: str
    href: str | None = None
    note: str
    namespace: str
    service: str
    port: int | None = None
    error: str | None = None


CONSOLES = [
    {
        "label": "Prometheus",
        "namespace": "monitoring",
        "service": "prometheus",
        "service_port": 9090,
        "note": "metrics",
    },
    {
        "label": "Grafana",
        "namespace": "monitoring",
        "service": "grafana",
        "service_port": 80,
        "note": "dashboards",
    },
    {
        "label": "Chaos Mesh",
        "namespace": "chaos-testing",
        "service": "chaos-dashboard",
        "service_port": 2333,
        "note": "faults",
    },
]


@router.get("/pods", response_model=PodsReadout, summary="Current boutique pod statuses")
async def get_pods() -> PodsReadout:
    try:
        pods = [PodStatus(**row) for row in list_boutique_pod_statuses()]
    except Exception as exc:
        return PodsReadout(
            namespace=settings.K8S_NAMESPACE,
            total=0,
            ready=0,
            pods=[],
            error=str(exc),
        )
    return PodsReadout(
        namespace=settings.K8S_NAMESPACE,
        total=len(pods),
        ready=sum(1 for pod in pods if pod.ready),
        pods=pods,
    )


@router.get("/links", response_model=list[ConsoleLink], summary="Dynamic console NodePort links")
async def get_console_links() -> list[ConsoleLink]:
    try:
        _ensure_kube()
        v1 = client.CoreV1Api()
        node_ip = _get_node_ip(v1)
    except Exception as exc:
        return [
            ConsoleLink(
                label=item["label"],
                note=item["note"],
                namespace=item["namespace"],
                service=item["service"],
                error=str(exc),
            )
            for item in CONSOLES
        ]

    links: list[ConsoleLink] = []
    for item in CONSOLES:
        try:
            svc = v1.read_namespaced_service(item["service"], item["namespace"])
            node_port = _find_node_port(svc, int(item["service_port"]))
            href = f"http://{node_ip}:{node_port}" if node_port else None
            links.append(
                ConsoleLink(
                    label=item["label"],
                    href=href,
                    note=item["note"],
                    namespace=item["namespace"],
                    service=item["service"],
                    port=node_port,
                    error=None if node_port else "service has no matching NodePort",
                )
            )
        except Exception as exc:
            links.append(
                ConsoleLink(
                    label=item["label"],
                    note=item["note"],
                    namespace=item["namespace"],
                    service=item["service"],
                    error=str(exc),
                )
            )
    return links


def _get_node_ip(v1: client.CoreV1Api) -> str:
    nodes = v1.list_node().items
    if not nodes:
        raise RuntimeError("no Kubernetes nodes found")
    addresses = nodes[0].status.addresses or []
    for address_type in ("ExternalIP", "InternalIP", "Hostname"):
        for address in addresses:
            if address.type == address_type and address.address:
                return address.address
    raise RuntimeError("node has no reachable address")


def _find_node_port(svc: client.V1Service, service_port: int) -> int | None:
    for port in svc.spec.ports or []:
        if port.port == service_port or port.target_port == service_port:
            return port.node_port
    return None
