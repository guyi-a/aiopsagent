// Frame 联合类型——前端唯一 source of truth。
//
// 与后端 SSE event dict 严格对齐：
//   - 实时 SSE: text_delta / reasoning_delta（带 msg_uuid + index）
//   - 重放折叠后 / 历史 messages: text / reasoning（带 streaming 标志）
//   - tool_start / tool_end 配对成 ToolPair 渲染
//   - model_start / done / error 是控制帧
//
// reducer 按 (msg_uuid, index) 幂等 merge：
//   - 收到 *_delta，找到 streaming=true 的同 (msg_uuid, index) frame 追加 text；
//     不存在就 push 一个新 streaming frame
//   - 收到完整 text/reasoning frame（重放/历史），覆盖同 (msg_uuid, index) 的 frame

export type FrameKind =
  | "user_prompt"
  | "model_start"
  | "text_delta"
  | "reasoning_delta"
  | "text"
  | "reasoning"
  | "tool_start"
  | "tool_end"
  | "done"
  | "error";

export interface UserPromptFrame {
  type: "user_prompt";
  text: string;
  // 客户端给一个稳定 id 用于 list 渲染
  uid?: string;
}

export interface ModelStartFrame {
  type: "model_start";
  msg_uuid: string;
}

export interface TextDeltaFrame {
  type: "text_delta";
  msg_uuid: string;
  index: number;
  text: string;
}

export interface ReasoningDeltaFrame {
  type: "reasoning_delta";
  msg_uuid: string;
  index: number;
  text: string;
}

export interface TextFrame {
  type: "text";
  msg_uuid: string;
  index: number;
  text: string;
  streaming: boolean;
}

export interface ReasoningFrame {
  type: "reasoning";
  msg_uuid: string;
  index: number;
  text: string;
  streaming: boolean;
}

export interface ToolStartFrame {
  type: "tool_start";
  tool_name: string;
  tool_input: unknown;
  tool_call_id: string;
}

export interface ToolEndFrame {
  type: "tool_end";
  tool_name: string;
  tool_output: string;
  tool_call_id: string;
}

export interface DoneFrame {
  type: "done";
}

export interface ErrorFrame {
  type: "error";
  message: string;
}

// HITL: agent 调高风险工具时, 后端 middleware 暂停 graph 等审批,
// 后端 stream emit 这个 event. 前端 reducer 转 ApprovalRequestFrame 渲染审批卡.
// 用户点 允许/拒绝 后调 POST /api/chat/{sid}/approve.
export interface ApprovalRequestFrame {
  type: "approval_request";
  request_id: string;        // LangGraph 分配的稳定 interrupt id
  tool: string;              // 待审批的工具名 (restart_pod / scale_deployment / ...)
  args: Record<string, unknown>;
  allowed_decisions: string[];  // 一般 ["approve", "reject"]
  // 历史重建用: rejected 的 tool_call 在 checkpoint 里只有 "User rejected..." 的
  // ToolMessage, 没有 pending interrupt; 这时 sessions.py 把它转成
  // approval_request frame 带 initial_status="rejected", 前端直接渲染成"已拒绝"
  // 终态(不可点). 实时 SSE 不带这个字段(永远是 pending).
  initial_status?: "approved" | "rejected";
}

export type Frame =
  | UserPromptFrame
  | ModelStartFrame
  | TextDeltaFrame
  | ReasoningDeltaFrame
  | TextFrame
  | ReasoningFrame
  | ToolStartFrame
  | ToolEndFrame
  | ApprovalRequestFrame
  | DoneFrame
  | ErrorFrame;

// ─── Tool 配对（渲染时把 tool_start + tool_end 合并成一行） ─────

export interface ToolPair {
  type: "tool_pair";
  tool_call_id: string;
  tool_name: string;
  tool_input: unknown;
  tool_output: string | null; // null 表示还在跑
}

// ─── Skill 加载（特殊渲染） ─────────────────────────────────────
//
// load_skill 是个普通后端 @tool, SSE 走的也是 tool_start/tool_end. 但前端
// reducer 检测到 tool_name === "load_skill" 时, 不创建 ToolPair, 而是 push
// SkillLoadedFrame —— 设计意图: skill 内容是 agent 内部知识不暴露给用户,
// 卡片简洁、不可展开, 跟普通 ToolRow 区分.
export interface SkillLoadedFrame {
  type: "skill_loaded";
  tool_call_id: string;
  skill_name: string; // 从 tool_input.name 取
}

// 渲染层用的 frame 联合（tool_start/tool_end 已配对, load_skill 已转换）
export type RenderFrame =
  | UserPromptFrame
  | TextFrame
  | ReasoningFrame
  | ToolPair
  | SkillLoadedFrame
  | ApprovalRequestFrame
  | ErrorFrame;

// ─── Session meta（与后端 SessionMeta 对齐） ─────────────────

export interface SessionMeta {
  session_id: string;
  title: string | null;
  created_at: string;
  last_active_at: string;
  is_streaming: boolean;
}
