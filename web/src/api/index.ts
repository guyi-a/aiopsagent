// SSE 消费 + sessions REST。
//
// SSE 不用 EventSource —— EventSource 不支持 POST。
// 用 fetch + ReadableStream 自己解析 "event: <type>\ndata: <json>\n\n"。

import type { Frame, SessionMeta } from "@/lib/types";

const API_BASE = ""; // vite proxy 把 /api → 后端 8081

export interface StreamHandle {
  sessionId: string;
  frames: AsyncGenerator<Frame>;
}

export interface PodStatus {
  name: string;
  phase: string;
  ready: boolean;
  restarts: number;
  node: string | null;
}

export interface PodsReadout {
  namespace: string;
  total: number;
  ready: number;
  pods: PodStatus[];
  error?: string | null;
}

export interface ConsoleLink {
  label: string;
  href: string | null;
  note: string;
  namespace: string;
  service: string;
  port: number | null;
  error?: string | null;
}

/** POST /api/chat/stream —— 留空 sessionId 让后端自动建会话（X-Session-Id 回写）。 */
export async function postChatStream(
  message: string,
  sessionId: string | null,
  signal?: AbortSignal,
): Promise<StreamHandle> {
  const resp = await fetch(`${API_BASE}/api/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, session_id: sessionId }),
    signal,
  });
  if (!resp.ok || !resp.body) {
    throw new Error(`chat stream failed: ${resp.status}`);
  }
  const sid = resp.headers.get("X-Session-Id") ?? sessionId ?? "";
  return { sessionId: sid, frames: parseSSE(resp.body) };
}

/** GET /api/chat/{sid}/resume —— 重连。204 → 返 null。 */
export async function getResume(
  sessionId: string,
  signal?: AbortSignal,
): Promise<AsyncGenerator<Frame> | null> {
  const resp = await fetch(`${API_BASE}/api/chat/${sessionId}/resume`, {
    method: "GET",
    signal,
  });
  if (resp.status === 204) return null;
  if (!resp.ok || !resp.body) {
    throw new Error(`resume failed: ${resp.status}`);
  }
  return parseSSE(resp.body);
}

/** 解析 SSE chunk 流为 Frame 异步迭代器。 */
async function* parseSSE(
  body: ReadableStream<Uint8Array>,
): AsyncGenerator<Frame> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    // 按 SSE block 切（每个 block 以 \n\n 结束）
    let idx;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const block = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const frame = parseBlock(block);
      if (frame) yield frame;
    }
  }
}

function parseBlock(block: string): Frame | null {
  for (const line of block.split("\n")) {
    if (line.startsWith("data: ")) {
      try {
        return JSON.parse(line.slice(6)) as Frame;
      } catch {
        return null;
      }
    }
  }
  return null;
}

// ─── Sessions REST ─────────────────────────────────────────────

export async function listSessions(): Promise<SessionMeta[]> {
  const resp = await fetch(`${API_BASE}/api/sessions`);
  if (!resp.ok) throw new Error(`list sessions: ${resp.status}`);
  return (await resp.json()) as SessionMeta[];
}

export async function createSession(
  title?: string | null,
): Promise<SessionMeta> {
  const resp = await fetch(`${API_BASE}/api/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: title ?? null }),
  });
  if (!resp.ok) throw new Error(`create session: ${resp.status}`);
  return (await resp.json()) as SessionMeta;
}

export async function getSessionMessages(
  sessionId: string,
): Promise<{ session_id: string; frames: Frame[] }> {
  const resp = await fetch(`${API_BASE}/api/sessions/${sessionId}/messages`);
  if (!resp.ok) throw new Error(`get messages: ${resp.status}`);
  return await resp.json();
}

export async function deleteSession(sessionId: string): Promise<void> {
  const resp = await fetch(`${API_BASE}/api/sessions/${sessionId}`, {
    method: "DELETE",
  });
  if (!resp.ok && resp.status !== 404) {
    throw new Error(`delete session: ${resp.status}`);
  }
}

export async function patchSessionTitle(
  sessionId: string,
  title: string | null,
): Promise<SessionMeta> {
  const resp = await fetch(`${API_BASE}/api/sessions/${sessionId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!resp.ok) throw new Error(`patch session: ${resp.status}`);
  return (await resp.json()) as SessionMeta;
}

export async function getPodsReadout(): Promise<PodsReadout> {
  const resp = await fetch(`${API_BASE}/api/ops/pods`);
  if (!resp.ok) throw new Error(`pods readout: ${resp.status}`);
  return (await resp.json()) as PodsReadout;
}

export async function getConsoleLinks(): Promise<ConsoleLink[]> {
  const resp = await fetch(`${API_BASE}/api/ops/links`);
  if (!resp.ok) throw new Error(`console links: ${resp.status}`);
  return (await resp.json()) as ConsoleLink[];
}

/** POST /api/chat/{sid}/approve — HITL 审批 (允许/拒绝当前 pending interrupt).
 *
 * 用户在 ApprovalBlock 上点按钮后调. 后端会:
 *   1. aget_state 校验 request_id 跟当前 pending interrupt 匹配 (防过期/多 tab 误触)
 *   2. 启新 background task 调 Command(resume={"decisions":[{"type": decision}]})
 *   3. 新 events 写入同一 StreamBuffer, 已订阅的 SSE 连接继续读后续
 *
 * 返:
 *   200 + {decision: "approve"|"reject"} — 成功
 *   409 — request_id 不匹配 (审批已失效)
 */
export async function approveTool(
  sessionId: string,
  requestId: string,
  approved: boolean,
): Promise<{ decision: "approve" | "reject" }> {
  const resp = await fetch(`${API_BASE}/api/chat/${sessionId}/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request_id: requestId, approved }),
  });
  if (resp.status === 409) {
    throw new Error("approval_expired");
  }
  if (!resp.ok) {
    const detail = await resp.text();
    throw new Error(`approve failed (${resp.status}): ${detail}`);
  }
  return (await resp.json()) as { decision: "approve" | "reject" };
}

// ─── Chaos 注入（演示按钮用）─────────────────────────────────────

export type ChaosScenario = "pod_kill" | "net_delay" | "cpu_stress";

export interface ChaosInjectResponse {
  injected: ChaosScenario;
  kind: string;
  name: string;
  duration: string;
  target: Record<string, string>;
  cleared: string[];
}

/** POST /api/chaos/inject —— 后端会先清掉所有旧 chaos 再注入. */
export async function injectChaos(
  scenario: ChaosScenario,
  durationSeconds: number = 60,
): Promise<ChaosInjectResponse> {
  const resp = await fetch(`${API_BASE}/api/chaos/inject`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenario, duration_seconds: durationSeconds }),
  });
  if (!resp.ok) {
    const detail = await resp.text();
    throw new Error(`inject chaos failed (${resp.status}): ${detail}`);
  }
  return (await resp.json()) as ChaosInjectResponse;
}
