"""所有 @tool 在此聚合，注入到 agent。"""
from .anomaly import detect_anomaly_kpi
from .chaos import cancel_chaos, inject_chaos, list_active_chaos
from .healing import restart_pod, rollout_restart_deployment, scale_deployment
from .kubernetes import describe_pod, get_pod_logs, list_boutique_pods
from .monitoring import query_prometheus
from .rca import correlate_metrics, get_service_topology, rank_anomaly_pods
from .skill import load_skill

ALL_TOOLS = [
    # Skill 加载 (agent 看症状决定加载哪个, 先调这个再调其它)
    load_skill,
    # 监控 & 集群只读
    list_boutique_pods,
    describe_pod,
    get_pod_logs,
    query_prometheus,
    # 异常检测 (算法判断 vs 健康基线)
    detect_anomaly_kpi,
    # 根因定位
    rank_anomaly_pods,
    get_service_topology,
    correlate_metrics,
    # 故障注入与验证
    inject_chaos,
    cancel_chaos,
    list_active_chaos,
    # 故障恢复（高风险，需 HITL 审批）
    restart_pod,
    scale_deployment,
    rollout_restart_deployment,
]

__all__ = [
    "ALL_TOOLS",
    "load_skill",
    "list_boutique_pods",
    "describe_pod",
    "get_pod_logs",
    "query_prometheus",
    "detect_anomaly_kpi",
    "rank_anomaly_pods",
    "get_service_topology",
    "correlate_metrics",
    "inject_chaos",
    "cancel_chaos",
    "list_active_chaos",
    "restart_pod",
    "scale_deployment",
    "rollout_restart_deployment",
]
