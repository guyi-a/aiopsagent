---
name: cpu_stress_response
description: 服务 CPU 飙升 / 响应变慢 / "亚健康" 类故障的诊断 + 应对 SOP
---

# CPU 压力 / 亚健康诊断 SOP

## 适用场景

用户报告：
- "X 服务响应变慢"
- "推荐 / 搜索类服务卡"
- 看着 Pod Running 但用户感受很差（K8s 视角看不出来的"亚健康"）

## 核心理念

K8s 给 Pod 标 Running 不等于它健康。CPU 偷偷飙到 80%+ 仍然 Running，K8s 不会告诉你，但 `detect_anomaly_kpi` 看 baseline 偏离量能识别出来——这是 demo 最强的对比展示。

## 推荐诊断步骤

1. **list_active_chaos**: 看是否有 StressChaos 实验在跑。

2. **rank_anomaly_pods("cpu", top_k=5)**: 一次性看所有 Pod 的 CPU 异常排序。score 最高的就是嫌疑。
   - score > +3σ → 真的 CPU 异常飙升
   - score < -3σ → 反向异常（流量异常低），也要关注但不是这场的典型

3. **detect_anomaly_kpi(<suspect>, "cpu")**: 用具体 σ 数值精确量化偏离程度。

4. **get_service_topology**: 看异常服务在调用链的位置：
   - 上游服务: 受嫌疑服务拖累的会有谁
   - 下游服务: 嫌疑服务可能因为下游 RPC 慢而 CPU 飙（被动 CPU 升）

5. **correlate_metrics(<suspect>, <upstream>, "cpu", 5)**: 验证传染假设。

## 诊断结论模板

按"症状 → 算法判断 → 拓扑解释 → 修复建议"组织：
- **症状**: 用户感受到 X 慢
- **算法判断**: detect_anomaly_kpi 给出 CPU score = +X.XX σ → 确认异常
- **拓扑解释**: X 服务的上游 / 下游影响范围
- **可能原因**: ChaosMesh StressChaos / 真实热点查询 / GC 风暴 / 死循环

## 修复建议（必须 HITL 确认）

- chaos 实验: `cancel_chaos("cpu_stress")` 立即解除
- 流量峰值: `scale_deployment(<suspect>, 2-3)` 横向扩容分流
- 应用问题（GC / 死循环）: `rollout_restart_deployment(<suspect>)` 重启释放
- OOM 边缘: 长期改 resource limits（演示场景不直接做，提建议即可）

## 避免

- 不要凭 query_prometheus 直接拉 raw CPU 数字让用户脑补"高不高"——用 detect_anomaly_kpi 算 σ 数值更精准
- 不要漏掉拓扑分析 —— 上下游解释才能说清"为啥用户感受到的不只是 X 一个服务"
