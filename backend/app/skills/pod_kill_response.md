---
name: pod_kill_response
description: Pod 被杀 / 重启 / CrashLoopBackOff 类故障的诊断 + 自愈确认 SOP
---

# Pod 被杀 / 重启故障诊断 SOP

## 适用场景

用户报告：
- "X Pod 被重启了 / 杀了"
- "K8s 自愈机制工作没"
- 看到某个 Pod 的 restarts 计数 > 0
- 用户主动注入了 pod_kill chaos 想看效果

## 推荐诊断步骤

1. **list_active_chaos**: 看是否有 PodChaos 实验在跑/跑过。pod_kill 是瞬间动作，注入后 phase 会很快变 Stop，这是正常的。

2. **list_boutique_pods**: 看目标 Pod 当前状态。
   - phase=Running + ready=true → K8s 已经成功重建，自愈完成
   - phase=Pending / ready=false → 还在重建中，需要等
   - phase=Failed / CrashLoopBackOff → **真问题**，进入下一步

3. **describe_pod(<pod>)**: 看 events 字段，找原因：
   - `Killing` event → 谁杀的（chaos / OOM / manual）
   - `BackOff` event → 启动失败的根本原因
   - `Pulled` / `Started` event 时间戳 → 自愈用了多久

4. **get_pod_logs(<pod>, tail=50)**: 应用层日志，看应用启动是否正常 / 是否有 panic。

## 诊断结论模板

- **自愈成功**（最常见）: 报告 K8s 自愈时间线 + Pod 已恢复, 无需介入
- **重建失败**: 报告失败原因（ImagePullBackOff / OOMKilled / 配置错误等）, 建议手动介入手段

## 修复建议（必须 HITL 确认）

- 启动失败但 Deployment 配置正确: `restart_pod(<pod>)` 再触发一次重建
- 怀疑配置 / 镜像问题: `rollout_restart_deployment(<deploy>)` 走 ReplicaSet 重建
- OOMKilled: 短期 `scale_deployment(<deploy>, 2)` 分担, 长期改 resource limit

## 避免

- 不要看到 restarts=1 就报警 —— 历史重启不代表现在有问题, 看当前 phase / ready
- pod_kill 是瞬间事件, 别期待 list_active_chaos 看到 phase=Run, 否则永远找不到对应实验
