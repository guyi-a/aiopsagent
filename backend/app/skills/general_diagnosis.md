---
name: general_diagnosis
description: 用户描述不明确 / 多个症状混合 / 没有显著匹配上面任何 skill 时的兜底诊断 SOP
---

# 通用诊断 SOP（兜底）

## 适用场景

当其他专门 skill 都不匹配时用这个。比如：
- "boutique 现在整体怎么样" / "集群健康吗"
- "我看着不对劲, 但说不清哪儿"
- 多个症状叠加, 不确定走哪条专门路径

也可以在专门 skill 跑完发现假设不成立后回退到这里。

## 推荐诊断步骤

1. **list_boutique_pods**: 拿全局状态. 看是否有 phase != Running 或 ready=false 的 Pod.

2. **list_active_chaos**: 排除人为干扰. 这步永远先做.

3. **rank_anomaly_pods("cpu", top_k=5)** + **rank_anomaly_pods("memory", top_k=5)**:
   - 一次性扫所有 Pod 的资源异常排序
   - 如果出现 |score| > 3 的, 锁定为 suspect, 进入对应专门诊断
   - 如果全部 |score| < 3, 说明资源面健康, 问题可能在网络 / 应用逻辑

4. **如果 step 3 出现 suspect**: 切到对应 skill (`load_skill("cpu_stress_response")` 或 `load_skill("network_delay_response")`).

5. **如果整体健康**: 直接报告 "集群无异常" + 12/12 ready 的具体数字.

## 健康检查报告模板

- **基础态**: N/N Pod Running, M 个曾重启 (历史, 当前已恢复)
- **算法面**: top 异常分排序前 3, 都在 3σ 内 = 健康
- **chaos 面**: 当前活跃实验数 (含 phase=Run / Stop)
- **结论**: 一句话

## 避免

- 不要"诊断完了不出结论"—— 一定要给"健康/异常"二元判断 + 关键数字
- 不要把 step 3 跳掉直接看应用日志 —— 算法判断比文字描述精准
