# AIOps Agent

> 面向 Online Boutique 微服务集群的智能运维助手——基于 LangChain 1.x + LangGraph + DeepSeek-R1，把"思考链 + 工具调用 + Skill SOP + 算法异常检测 + HITL 审批"做成一个可对话、可重连、可演示的 Web 应用。

南开大学软件学院《软件测试与维护》（2026 春）大作业 · 加分项二（智能体自动智能运维）+ 评分第三档（微服务开发）。AIOps Agent 作为 boutique 命名空间的第 13 个 Pod 部署，覆盖**故障注入 / 异常检测 / 根因诊断 / 故障恢复**全闭环。

## 核心差异化

跟一般"ChatGPT 接 Kubernetes" 类项目相比，这个 agent 在四个维度上"工程化"：

1. **算法判异常，不靠 LLM 文字猜**——`detect_anomaly_kpi` 用 robust z-score (median / MAD)，跟 99 分钟健康基线对比给出 σ 数值。比经典 3σ (mean/std) 对历史尖刺/outlier 不敏感
2. **Skill 化 SOP，agent 自己挑剧本**——4 个故障场景预写 markdown 处置手册（pod_kill / network_delay / cpu_stress / general_diagnosis），agent 看症状先 `load_skill(name)` 加载详细步骤再按 SOP 调真工具，避免凭直觉胡乱诊断
3. **HITL 硬卡审批，不靠 prompt 软约束**——5 个副作用工具 (restart_pod / scale_deployment / rollout_restart_deployment / inject_chaos / cancel_chaos) 通过 LangChain `HumanInTheLoopMiddleware` 在 graph 层暂停，前端弹审批卡，用户点 允许/拒绝 才会继续。后端进程重启时 pending interrupt 在 LangGraph checkpointer 里持久化，前端重新进 session 能从 checkpoint 重建审批卡
4. **流式重连 + 思考链可视化**——DeepSeek-R1 的 `reasoning_content` (思考链) 跟 `content` (回答) 拆成两路 SSE 推给前端；per-session StreamBuffer 让客户端 abort / 刷新 / 切 session 不影响 agent 跑完

## 工具集（15 个）

| 类别 | 工具 |
|---|---|
| **Skill 加载** | `load_skill` |
| **只读监控** | `list_boutique_pods` · `describe_pod` · `get_pod_logs` · `query_prometheus` |
| **异常检测** | `detect_anomaly_kpi` |
| **根因定位** | `rank_anomaly_pods` · `get_service_topology` · `correlate_metrics` |
| **混沌注入** ⚠️ | `inject_chaos` · `cancel_chaos` · `list_active_chaos` |
| **故障恢复** ⚠️ | `restart_pod` · `scale_deployment` · `rollout_restart_deployment` |

⚠️ 标的是高风险工具，会被 HITL middleware 拦下等审批。

## 安全模型: HITL（Human In The Loop）

高风险工具一律走"graph 层硬卡 + 前端审批"流程，不依赖 prompt 软约束：

```
agent 调 restart_pod
    │
    ▼
HumanInTheLoopMiddleware 拦截 → graph 暂停 (写 checkpoint)
    │
    ▼
后端 stream emit approval_request → 前端弹橙色审批卡
    │
    ▼
用户点 允许 / 拒绝
    │
    ▼
POST /api/chat/{sid}/approve { request_id, approved }
    │
    ▼
aget_state 校验 request_id 匹配当前 pending interrupt → 409 防过期/多 tab 误触
    │
    ▼
agent.astream_events(Command(resume={"decisions":[{"type":"approve"|"reject"}]}))
    │
    ▼
graph 继续: approve → 工具真执行; reject → middleware 自动注入 "User rejected" ToolMessage, agent 自然推理 "OK, 那不做了"
```

**抗后端重启**：interrupt 数据在 LangGraph `AsyncSqliteSaver` checkpointer 里持久化。前端 `GET /api/chat/{sid}/resume` 在内存 buffer 没了时会 `aget_state` 看 checkpoint，发现 pending interrupt 就重建 buffer + 重新 emit `approval_request` 给前端。

**历史审批结果展示**：`sessions.py /messages` 重建历史时预扫 ToolMessage，识别 "User rejected..." 的 tool_call_id，转成 `approval_request{initial_status:"rejected"}` frame——刷新页面 / 切 session 仍能看到"已拒绝"红色终态。

## 异常检测算法

baseline 数据：99 分钟健康集群采的 9 维 Prometheus 指标 CSV（cpu / memory / network / disk / pod 状态）。

打分：

```
score = (current - median) / (1.4826 × MAD)
```

其中 `MAD = median(|x - median(x)|)`，`1.4826` 是正态分布校正系数让 robust σ 等价于经典 σ。

**为什么不用 3σ (mean/std)**：

- baseline 历史数据偶尔有尖刺，mean/std 被拉偏，正常点也会被误判异常
- MAD 用 median 和绝对偏离中位数，对历史 outlier 鲁棒
- 同样 n_sigma=3 阈值，robust z-score 比经典 z-score 在我们这种 Prometheus 时序数据上更稳

**降级路径**：MAD == 0 (baseline 完全平稳) → fallback 到经典 z-score；std 也 0 → degenerate（current == median 返 0，否则 ±9）。`score_method` 字段告诉 agent 用了哪种。

## Skill 机制

启动时扫描 `backend/app/skills/*.md`，解析 YAML frontmatter 拼成"可用 skill 清单"注入 SYSTEM_PROMPT。agent 看症状选最匹配的 skill 调 `load_skill(name)` 拿完整 SOP，再按 SOP 调真工具。

当前 skill：

| skill | 适用场景 |
|---|---|
| `network_delay_response` | 服务变慢但 CPU/内存正常 (典型: net_delay chaos) |
| `pod_kill_response` | Pod 被杀 / 重启 / CrashLoopBackOff |
| `cpu_stress_response` | 服务 CPU 飙升 / 响应变慢 / "亚健康" |
| `general_diagnosis` | 症状不明确 / 多症状混合 / 兜底 |

**前端渲染**：`load_skill` 是普通 @tool，但前端 reducer 检测到 `tool_name === "load_skill"` 时不渲成 ToolRow，而是 `SkillLoadedFrame`（克制版卡片，不可展开——skill 内容是 agent 内部知识不暴露给用户）。

新增 skill 只需写 md 文件 + 重启后端，agent 自动看到。

## 流式 + 重连

DeepSeek-R1 的 `reasoning_content` 跟 `content` 两路独立 token，后端拆成不同 SSE event：

| Event | 字段 | 渲染 |
|---|---|---|
| `model_start` | `msg_uuid` | 控制帧 |
| `reasoning_delta` | `msg_uuid, index, text` | 折叠的 "thinking" 卡 |
| `text_delta` | `msg_uuid, index, text` | 主对话气泡 (markdown) |
| `tool_start` / `tool_end` | `tool_call_id, tool_name, tool_input/output` | ToolRow / SkillLoadedFrame |
| `approval_request` | `request_id, tool, args, allowed_decisions` | 审批卡 |
| `done` / `error` | — | 终止帧 |

per-session `StreamBuffer` 累积所有已 emit chunks。客户端 abort 不打断 agent，`GET /resume` 重连时 `_fold_delta_for_replay` 把同 `(msg_uuid, index)` 的 delta 折叠成完整 frame 一次性发出，续订阅段继续 raw delta。前端 reducer 按 `(msg_uuid, index)` / `tool_call_id` / `request_id` 幂等 merge，重连 / 多 tab / 历史回填都不出双份。

`WAITING_APPROVAL` 状态：检测到 approval_request 时 buffer 不 `finish()`，订阅者继续 await；`/approve` 启新 task 跑 `Command(resume=...)` 继续往同一 buffer push events。

## 快速开始

### 环境要求

- Python 3.11+（推荐 3.12）
- Node.js 22+ + pnpm
- DeepSeek API Key（[platform.deepseek.com](https://platform.deepseek.com/)）
- 一个跑着 Online Boutique 的本地 Kubernetes 集群（`boutique` 命名空间），含 `monitoring`（Prometheus / Grafana）和 `chaos-testing`（ChaosMesh）

### 本地开发模式

```bash
cd src/aiopsagent

# 后端
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cd ..

# 前端
cd web && pnpm install && cd ..

# 配置
cp backend/.env.example backend/.env
# 编辑 backend/.env, 至少填 DEEPSEEK_API_KEY 和 PROMETHEUS_URL

# 一键起前后端
bash dev.sh
```

访问 http://localhost:5188 。

### 集群部署（作为 boutique 第 13 个微服务）

```bash
cd src/aiopsagent

# 1. Secret (含 DEEPSEEK_API_KEY)
cp k8s/secret.yaml.example k8s/secret.yaml
# 编辑 k8s/secret.yaml 填真实 key (不会进 git, 已 .gitignore)
kubectl apply -f k8s/secret.yaml

# 2. build 镜像 (cp baseline 数据 + minikube image build, 5-10 分钟)
bash build.sh

# 3. apply manifest
kubectl apply -f k8s/aiopsagent.yaml
kubectl rollout status deploy/aiopsagent -n boutique --timeout=120s

# 4. 拿浏览器 URL (NodePort 30100)
minikube service aiopsagent -n boutique --url
```

之后改代码迭代：`bash build.sh && kubectl rollout restart deploy/aiopsagent -n boutique`。

### 环境变量

`backend/.env`（开发模式用，集群部署走 K8s Secret + env）：

```bash
# LLM (必填)
DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxx

# 集群接入 (开发模式用 NodePort, 集群内自动改 K8s DNS)
PROMETHEUS_URL=http://192.168.64.3:31090
K8S_NAMESPACE=boutique
K8S_CONTEXT=minikube

# OpsPanel 外链 (可选, 不填 OpsPanel 会显示获取失败但不影响 agent)
GRAFANA_URL=http://192.168.64.3:31300
CHAOS_DASHBOARD_URL=http://192.168.64.3:32429

# 异常检测 baseline 数据目录
BASELINE_DIR=/Users/<you>/Documents/软件测试与维护/data/baseline

# 通用
AIOPSAGENT_ENV=local
LOG_LEVEL=INFO
```

集群部署时 `PROMETHEUS_URL` 改成 `http://prometheus.monitoring:9090`，`BASELINE_DIR` 改成 `/app/backend/baselines`（已在 Dockerfile 内置默认）。

## 项目结构

```
src/aiopsagent/
├── Dockerfile / .dockerignore  # 多阶段 arm64 原生镜像
├── build.sh                    # 拷 baseline + minikube image build
├── dev.sh                      # 本地起前后端
├── k8s/
│   ├── aiopsagent.yaml         # SA + ClusterRole + Deployment + Service
│   └── secret.yaml.example     # DEEPSEEK_API_KEY (cp + 填 + 不进 git)
├── backend/                    # FastAPI 后端
│   ├── pyproject.toml
│   ├── alembic/                # 业务表迁移 (chat_sessions)
│   ├── data/                   # SQLite (业务库 + LangGraph checkpointer)
│   ├── baselines/              # Prometheus baseline CSV (gitignored, build.sh 拷)
│   └── app/
│       ├── main.py             # lifespan: alembic + init_agent + StaticFiles
│       ├── config.py           # pydantic-settings
│       ├── agent/
│       │   ├── llm.py          # ChatDeepSeek 工厂
│       │   ├── prompts.py      # SYSTEM_PROMPT (skill 清单动态注入)
│       │   ├── graph.py        # create_agent + HumanInTheLoopMiddleware
│       │   ├── stream.py       # astream_events → SSE event dict; interrupt-aware while loop
│       │   └── hitl.py         # extract_pending_interrupt helper
│       ├── anomaly/baseline.py # baseline 加载 + robust z-score (MAD) + 经典 z-score fallback
│       ├── skills/             # *.md SOP, frontmatter (name + description)
│       │   ├── network_delay_response.md
│       │   ├── pod_kill_response.md
│       │   ├── cpu_stress_response.md
│       │   └── general_diagnosis.md
│       ├── tools/              # 15 个 @tool: skill / k8s / monitoring / anomaly / rca / chaos / healing
│       ├── infra/
│       │   ├── db.py
│       │   └── stream_buffer.py  # STREAMING / WAITING_APPROVAL / COMPLETE 状态机
│       ├── models/session.py
│       ├── crud/chat_session.py
│       └── routers/
│           ├── chat.py         # POST /stream + POST /{sid}/approve + GET /{sid}/resume
│           ├── sessions.py     # 会话 CRUD + GET /messages (从 checkpoint 重建 frames, HITL-aware)
│           ├── ops.py          # /pods + /links 给 OpsPanel
│           ├── chaos.py        # POST /chaos/inject (OpsPanel 一键注入)
│           └── health.py
└── web/                        # React 19 + TypeScript + Vite + Tailwind
    └── src/
        ├── api/index.ts        # SSE 消费 + REST + approveTool / injectChaos
        ├── stores/chatStore.ts # frames reducer (按 msg_uuid+index / tool_call_id / request_id 幂等)
        ├── lib/types.ts        # Frame 联合类型
        └── components/
            ├── Sidebar.tsx     # 会话列表
            ├── ChatStream.tsx  # 中间栏 + auto-resize textarea + 切会话拉历史 + 自动 resume
            ├── FrameBlock.tsx  # 7 种 frame 渲染: User/Text/Reasoning/ToolPair/SkillBlock/ApprovalBlock/Error
            └── OpsPanel.tsx    # 右栏: 外链 + Pod 矩阵 + Agent tools 分组 + Fault injection 按钮
```

## 核心 API

| 方法 | 端点 | 说明 |
|---|---|---|
| `GET` | `/api/health` | 健康检查 |
| `GET` | `/api/ops/pods` | Pod readout (OpsPanel 5s 轮询) |
| `GET` | `/api/ops/links` | Prometheus / Grafana / ChaosMesh NodePort 链接 (30s 轮询) |
| `POST` | `/api/chaos/inject` | OpsPanel 一键注入故障 (先清干净再注入) |
| `POST` | `/api/sessions` | 新建会话 |
| `GET` | `/api/sessions` | 会话列表 (按 `last_active_at` 降序) |
| `PATCH` | `/api/sessions/{sid}` | 改标题 |
| `DELETE` | `/api/sessions/{sid}` | 删 (业务表 + 内存 buffer) |
| `GET` | `/api/sessions/{sid}/messages` | 历史 frames (从 checkpoint 重建, HITL-aware) |
| `POST` | `/api/chat/stream` | SSE 流式聊天 (留空 session_id 自动建; X-Session-Id header 回写) |
| `GET` | `/api/chat/{sid}/resume` | 重连/订阅当前 turn; buffer 没了但 checkpoint 有 pending interrupt 时从 checkpoint 重建 |
| `POST` | `/api/chat/{sid}/approve` | HITL 审批: `{request_id, approved}` |

## 技术栈

| 层 | 选型 | 备注 |
|---|---|---|
| Agent 框架 | LangChain 1.x + LangGraph 1.x | `create_agent` + `HumanInTheLoopMiddleware` |
| LLM | DeepSeek-R1 (`langchain-deepseek`) | OpenAI 兼容协议拿不到 `reasoning_content` |
| 后端 | FastAPI async + SSE | `astream_events("v2")` 桥 SSE event dict |
| 业务库 | SQLAlchemy 2 + aiosqlite + Alembic | `chat_sessions` |
| Agent 状态 | LangGraph `AsyncSqliteSaver` checkpointer | `data/checkpoints.db`, thread_id == session_id |
| 异常算法 | robust z-score (MAD) + 经典 z-score fallback | `app/anomaly/baseline.py` |
| 前端 | React 19 + Vite + TypeScript + Tailwind + Zustand | |
| 部署 | Dockerfile (arm64 多阶段) + minikube image build + K8s manifest | RBAC 最小权限 |

## License

MIT
