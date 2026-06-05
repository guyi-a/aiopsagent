---
name: network_delay_response
description: 怀疑网络延迟造成服务变慢时的诊断 + 应对 SOP（包括确认是不是 NetworkChaos 实验）
---

# 网络延迟诊断 SOP

## 适用场景

用户报告某个服务"变慢"、"超时"、"卡顿"、"P99 飙升"，但表面看 Pod 还在 Running。
典型例子: checkoutservice 慢 + 用户结算页面卡顿。这种症状常伴随 NetworkChaos 实验或真实网络问题。

## 推荐诊断步骤（顺序很重要）

1. **list_active_chaos**: 首查。如果有 NetworkChaos 处于 phase=Run，大概率就是它造成的。也要注意 deletionTimestamp 字段——非空说明 CR 在被删，实际并没生效。

2. **detect_anomaly_kpi(<suspect_pod>, "cpu")** + **detect_anomaly_kpi(<suspect_pod>, "memory")**:
   - 算法判断目标 Pod 的 CPU/内存是否偏离 baseline。abs(score) < 3 → 资源正常。
   - 这一步用来 RULE OUT 资源问题。网络延迟的典型表现是 CPU 不动但响应慢。

3. **get_service_topology**: 看目标服务在调用链的位置。
   - 中枢服务（frontend / checkoutservice）一慢，下游链路必然跟着慢。
   - 输出"它调谁 / 谁调它"列表，用来解释症状传播范围。

4. **correlate_metrics(upstream_pod, suspect_pod, "cpu", 5)**: 选一个上游 Pod 算相关性。
   - pearson_r > 0.5 (p < 0.05) → 强相关，证实"上游被下游拖累"假设
   - pearson_r < 0.2 → 弱相关，假设不成立，得换思路

5. *(可选)* **describe_pod** + **get_pod_logs**: 应用日志看有没有 timeout 错误印证。

## 诊断结论模板

按三维证据组合输出：
- **资源维度**: CPU / Memory baseline 比对结果 + 算法 σ 数值
- **拓扑维度**: 受影响服务的传播范围 + 中枢节点解释
- **外部维度**: 是否有 NetworkChaos 在跑 / 是不是真网络问题

## 修复建议（按风险递增, 必须 HITL 确认）

- 如果是 chaos 实验造成: `cancel_chaos("net_delay")` 立即解除
- 真网络问题且短期需要缓解: `scale_deployment(<suspect>, 3)` 分担流量
- 实在不行: `rollout_restart_deployment(<suspect>)`（多副本无停机）或 `restart_pod(<suspect>)`（单副本但短暂中断）

## 避免

- 不要看到延迟高就直接 restart Pod —— 网络问题重启没用
- 不要跳过 list_active_chaos —— 演示场景大概率是 chaos 引起的
- 不要把"应用日志没错"当成"系统没问题"—— 网络层不出现在应用日志里
