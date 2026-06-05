// chat store —— 单会话视图态。
//
// 核心是 `applyFrame` reducer：所有 frame 入口都走它，按 (msg_uuid, index)
// 幂等 merge。设计要点见 lib/types.ts。

import { create } from "zustand";
import type {
  Frame,
  RenderFrame,
  SessionMeta,
  TextFrame,
  ReasoningFrame,
  ToolPair,
  SkillLoadedFrame,
  ApprovalRequestFrame,
} from "@/lib/types";

interface ChatState {
  sessions: SessionMeta[];
  activeSessionId: string | null;
  // 当前会话的渲染帧序列（按时间顺序 push；同 (msg_uuid,index) 的同 type frame
  // 在原位被 merge/replace）
  frames: RenderFrame[];
  isStreaming: boolean;
  error: string | null;

  // ── actions ──
  setSessions: (s: SessionMeta[]) => void;
  setActiveSession: (sid: string | null) => void;
  resetFrames: () => void;
  loadHistoryFrames: (frames: Frame[]) => void;
  applyFrame: (frame: Frame) => void;
  setStreaming: (s: boolean) => void;
  setError: (e: string | null) => void;
}

export const useChatStore = create<ChatState>((set) => ({
  sessions: [],
  activeSessionId: null,
  frames: [],
  isStreaming: false,
  error: null,

  setSessions: (s) => set({ sessions: s }),
  setActiveSession: (sid) => set({ activeSessionId: sid }),
  resetFrames: () => set({ frames: [], error: null }),

  loadHistoryFrames: (frames) => {
    const out: RenderFrame[] = [];
    for (const f of frames) {
      mergeOne(out, f);
    }
    set({ frames: out });
  },

  applyFrame: (frame) => {
    set((state) => {
      const next = [...state.frames];
      mergeOne(next, frame);
      return { frames: next };
    });
  },

  setStreaming: (s) => set({ isStreaming: s }),
  setError: (e) => set({ error: e }),
}));

// ─── reducer 核心 ─────────────────────────────────────────────

/** 把所有 streaming=true 的 text/reasoning 设成 false（停掉打字机光标）。
 * 在 reducer 内部用，因为它 mutate 传入数组——同 mergeOne 风格。 */
function settleInPlace(frames: RenderFrame[]): void {
  for (let i = 0; i < frames.length; i++) {
    const x = frames[i];
    if ((x.type === "text" || x.type === "reasoning") && x.streaming) {
      frames[i] = { ...x, streaming: false };
    }
  }
}

/** 把一帧 merge 进 frames。直接 mutate 传入数组以减少分配。 */
function mergeOne(frames: RenderFrame[], f: Frame): void {
  switch (f.type) {
    case "user_prompt": {
      // 历史路径 (/sessions/messages) 和 /resume 路径 都可能 emit user_prompt
      // (用户刷新页面时两者会叠加触发). 按 text 幂等去重 — 已存在就跳过.
      // 缺陷: 如果用户真的连发两条相同 prompt 会被吞, 但 demo 场景几乎不会.
      const exists = frames.some(
        (x) => x.type === "user_prompt" && x.text === f.text,
      );
      if (exists) return;
      frames.push({ ...f, uid: cryptoUid() });
      return;
    }

    case "model_start":
    case "done": {
      // 控制帧 —— 不渲染本身，但用来 settle 已完成的 streaming frame：
      //   model_start  → 新一条 message 开始, 前面那条必然写完了
      //   done         → 整个 turn 结束, 所有 streaming 都该 settle
      // 这样 turn 中间已写完的 text/reasoning 卡片不再闪光标。
      settleInPlace(frames);
      return;
    }

    case "error": {
      frames.push(f);
      return;
    }

    case "approval_request": {
      // HITL 审批卡. 前面的 text/reasoning 写完了 (agent 调高风险工具被 middleware
      // 拦, agent 已经把 plan 输出过), settle 让光标停.
      settleInPlace(frames);
      // 按 request_id 幂等 — 重放/重连时不会双份
      const idx = frames.findIndex(
        (x) => x.type === "approval_request" && x.request_id === f.request_id,
      );
      const frame: ApprovalRequestFrame = {
        type: "approval_request",
        request_id: f.request_id,
        tool: f.tool,
        args: f.args,
        allowed_decisions: f.allowed_decisions,
        ...(f.initial_status ? { initial_status: f.initial_status } : {}),
      };
      if (idx >= 0) frames[idx] = frame;
      else frames.push(frame);
      return;
    }

    case "text_delta":
    case "reasoning_delta": {
      const targetType = f.type === "text_delta" ? "text" : "reasoning";
      const idx = frames.findIndex(
        (x) =>
          x.type === targetType &&
          x.msg_uuid === f.msg_uuid &&
          x.index === f.index,
      );
      if (idx >= 0) {
        const cur = frames[idx] as TextFrame | ReasoningFrame;
        frames[idx] = { ...cur, text: cur.text + f.text };
      } else {
        frames.push({
          type: targetType,
          msg_uuid: f.msg_uuid,
          index: f.index,
          text: f.text,
          streaming: true,
        } as TextFrame | ReasoningFrame);
      }
      return;
    }

    case "text":
    case "reasoning": {
      // 完整 frame（重放折叠或历史回填）—— 覆盖同 (msg_uuid, index)。
      const idx = frames.findIndex(
        (x) =>
          x.type === f.type &&
          x.msg_uuid === f.msg_uuid &&
          x.index === f.index,
      );
      if (idx >= 0) frames[idx] = { ...f };
      else frames.push({ ...f });
      return;
    }

    case "tool_start": {
      // agent 开始调工具 → 前面的 text/reasoning 必然写完了
      settleInPlace(frames);

      // load_skill 走特殊路径: 后端是普通 @tool, 但前端不显示 ToolRow,
      // 而是 SkillLoadedFrame (不可展开). skill 内容是 agent 内部知识,
      // 不暴露给用户. tool_call_id 用来后面 tool_end 时识别+忽略.
      if (f.tool_name === "load_skill") {
        const skillName =
          (f.tool_input as { name?: string } | null | undefined)?.name ??
          "(unknown)";
        const skillFrame: SkillLoadedFrame = {
          type: "skill_loaded",
          tool_call_id: f.tool_call_id,
          skill_name: skillName,
        };
        const idx = frames.findIndex(
          (x) =>
            x.type === "skill_loaded" && x.tool_call_id === f.tool_call_id,
        );
        if (idx >= 0) frames[idx] = skillFrame;
        else frames.push(skillFrame);
        return;
      }

      const pair: ToolPair = {
        type: "tool_pair",
        tool_call_id: f.tool_call_id,
        tool_name: f.tool_name,
        tool_input: f.tool_input,
        tool_output: null,
      };
      // 已有同 id 的 pair → 覆盖（重放幂等）
      const idx = frames.findIndex(
        (x) => x.type === "tool_pair" && x.tool_call_id === f.tool_call_id,
      );
      if (idx >= 0) frames[idx] = pair;
      else frames.push(pair);
      return;
    }

    case "tool_end": {
      // load_skill 的 tool_end output 是 skill markdown 全文 — 用户不需要看,
      // SkillLoadedFrame 已经在 tool_start 时 push, 这里直接吞.
      if (f.tool_name === "load_skill") return;

      const idx = frames.findIndex(
        (x) => x.type === "tool_pair" && x.tool_call_id === f.tool_call_id,
      );
      if (idx >= 0) {
        const cur = frames[idx] as ToolPair;
        frames[idx] = { ...cur, tool_output: f.tool_output };
      } else {
        // 没等到 tool_start 就来 tool_end？补一个 pair
        frames.push({
          type: "tool_pair",
          tool_call_id: f.tool_call_id,
          tool_name: f.tool_name,
          tool_input: undefined,
          tool_output: f.tool_output,
        });
      }
      return;
    }
  }
}

function cryptoUid(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return Math.random().toString(36).slice(2);
}

// ─── 给完整 streaming → 非 streaming 的扫尾（done 时调用） ─────

export function settleStreamingFrames(): void {
  useChatStore.setState((state) => ({
    frames: state.frames.map((f) =>
      f.type === "text" || f.type === "reasoning"
        ? { ...f, streaming: false }
        : f,
    ),
  }));
}
