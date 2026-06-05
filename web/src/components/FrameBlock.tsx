import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useState, useSyncExternalStore } from "react";
import type {
  ApprovalRequestFrame,
  RenderFrame,
  SkillLoadedFrame,
  ToolPair,
} from "@/lib/types";
import { approveTool } from "@/api";
import { useChatStore } from "@/stores/chatStore";
import { cn } from "@/lib/utils";

export function FrameBlock({ frame }: { frame: RenderFrame }) {
  switch (frame.type) {
    case "user_prompt":
      return <UserMessage text={frame.text} />;
    case "text":
      return <AgentMessage text={frame.text} streaming={frame.streaming} />;
    case "reasoning":
      return <ThinkingBlock text={frame.text} streaming={frame.streaming} />;
    case "tool_pair":
      return <ExecBlock pair={frame} />;
    case "skill_loaded":
      return <SkillBlock frame={frame} />;
    case "approval_request":
      return <ApprovalBlock frame={frame} />;
    case "error":
      return <ErrorBlock message={frame.message} />;
  }
}

function UserMessage({ text }: { text: string }) {
  return (
    <article className="ml-auto max-w-[82%] rounded-2xl border border-accent/35 bg-accent-soft px-5 py-4">
      <div className="kicker mb-2 text-accent">Operator</div>
      <p className="whitespace-pre-wrap text-[16px] leading-7 text-ink">{text}</p>
    </article>
  );
}

function AgentMessage({ text, streaming }: { text: string; streaming?: boolean }) {
  return (
    <article className="console-card rounded-2xl p-5">
      <div className="mb-3 flex items-center justify-between">
        <div className="kicker text-ink-2">AIOps Agent</div>
        <div className="mono text-[12px] text-muted">analysis</div>
      </div>
      <div className="agent-prose">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
        {streaming && <span className="caret" aria-hidden />}
      </div>
    </article>
  );
}

function ThinkingBlock({ text, streaming }: { text: string; streaming?: boolean }) {
  const open = useSharedThinkingOpen();
  return (
    <section className="rounded-2xl border border-warn/35 bg-warn-soft">
      <button
        type="button"
        onClick={toggleSharedThinkingOpen}
        className="flex w-full items-center gap-3 px-5 py-3 text-left"
      >
        <span className={cn("h-2 w-2 rounded-full", streaming ? "soft-pulse bg-warn" : "bg-warn")} />
        <span className="kicker text-warn">Agent Thinking</span>
        {streaming && <span className="soft-pulse text-sm text-warn" aria-label="thinking">○</span>}
        <span className="ml-auto mono text-sm text-muted">{open ? "⌄" : "›"}</span>
      </button>
      {open && (
        <pre className="border-t border-warn/20 px-5 py-4 whitespace-pre-wrap text-[13px] leading-6 text-ink-2 mono">
          {text || "Thinking trace unavailable."}
          {streaming && <span className="caret caret-sm" aria-hidden />}
        </pre>
      )}
    </section>
  );
}

function ExecBlock({ pair }: { pair: ToolPair }) {
  const [open, setOpen] = useState(false);
  const running = pair.tool_output === null;
  const argsLine = formatArgs(pair.tool_input);

  return (
    <section className="overflow-hidden rounded-2xl border border-border bg-panel/75">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-3 px-5 py-4 text-left transition hover:bg-panel-2/65"
      >
        <span className={cn("mono rounded-lg px-2.5 py-1 text-[12px] font-semibold uppercase", running ? "bg-warn-soft text-warn" : "bg-ok-soft text-ok")}>
          {running ? "exec" : "done"}
        </span>
        <span className="text-[15px] font-extrabold text-ink">{pair.tool_name}</span>
        {argsLine && <span className="truncate text-sm text-muted">{argsLine}</span>}
        <span className="ml-auto mono text-sm text-muted">{open ? "⌄" : "›"}</span>
      </button>
      {open && (
        <div className="border-t border-border bg-panel-2/45">
          <Field label="input">
            <pre className="overflow-x-auto whitespace-pre-wrap break-words text-[13px] leading-6 text-ink-2 mono">
              {JSON.stringify(pair.tool_input ?? {}, null, 2)}
            </pre>
          </Field>
          {pair.tool_output !== null ? (
            <Field label="output">
              <pre className="whitespace-pre-wrap break-words text-[13px] leading-6 text-ink-2 mono">
                {pair.tool_output}
              </pre>
            </Field>
          ) : (
            <div className="border-t border-border px-5 py-4 text-sm font-semibold text-warn mono">
              Running<span className="caret caret-sm" aria-hidden />
            </div>
          )}
        </div>
      )}
    </section>
  );
}

function ErrorBlock({ message }: { message: string }) {
  return (
    <div className="rounded-2xl border border-bad/45 bg-bad-soft px-5 py-4">
      <div className="kicker mb-2 text-bad">Error</div>
      <p className="text-[15px] leading-7 text-bad">{message}</p>
    </div>
  );
}

function SkillBlock({ frame }: { frame: SkillLoadedFrame }) {
  return (
    <section className="overflow-hidden rounded-2xl border border-border bg-panel/75">
      <div className="flex w-full items-center gap-3 px-5 py-4">
        <span className="mono rounded-lg bg-accent-soft px-2.5 py-1 text-[12px] font-semibold uppercase text-accent">
          skill
        </span>
        <span className="text-[15px] font-extrabold text-ink">
          {frame.skill_name}
        </span>
        <span className="ml-auto mono text-sm text-muted">已加载</span>
      </div>
    </section>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="border-t border-border px-5 py-4 first:border-t-0">
      <div className="kicker mb-3 text-[10px]">{label}</div>
      {children}
    </div>
  );
}

function formatArgs(input: unknown): string {
  if (!input || typeof input !== "object") return "";
  const entries = Object.entries(input as Record<string, unknown>);
  if (!entries.length) return "";
  return entries
    .slice(0, 2)
    .map(([key, value]) => `${key}: ${String(value).slice(0, 42)}`)
    .join(" · ");
}

let sharedThinkingOpen = false;
const thinkingListeners = new Set<() => void>();

function subscribeThinkingOpen(listener: () => void): () => void {
  thinkingListeners.add(listener);
  return () => thinkingListeners.delete(listener);
}

function getSharedThinkingOpen(): boolean {
  return sharedThinkingOpen;
}

function toggleSharedThinkingOpen(): void {
  sharedThinkingOpen = !sharedThinkingOpen;
  for (const listener of thinkingListeners) listener();
}

function useSharedThinkingOpen(): boolean {
  return useSyncExternalStore(
    subscribeThinkingOpen,
    getSharedThinkingOpen,
    getSharedThinkingOpen,
  );
}

// ─── Approval (HITL 审批卡) ────────────────────────────────────

function ApprovalBlock({ frame }: { frame: ApprovalRequestFrame }) {
  // HITL 审批卡. agent 在副作用工具前被 middleware 拦, 用户必须点 允许/拒绝
  // 才会继续. 状态机:
  //   pending  → 完整卡片 + 拒绝/允许 按钮
  //   loading  → 按钮 disabled, 显示 "处理中..."
  //   approved/rejected → 一行紧凑 label, 不可再操作
  //   expired  → POST /approve 返 409 (request_id 不匹配, 通常是后端重启 / 多 tab 旧卡片)
  const activeId = useChatStore((s) => s.activeSessionId);
  // 历史重建里的 rejected/approved 卡片用 initial_status 进终态; 实时新来的是 pending
  const [status, setStatus] = useState<
    "pending" | "loading" | "approved" | "rejected" | "expired"
  >(frame.initial_status ?? "pending");

  const handle = async (approved: boolean) => {
    if (status !== "pending" || !activeId) return;
    setStatus("loading");
    try {
      await approveTool(activeId, frame.request_id, approved);
      setStatus(approved ? "approved" : "rejected");
    } catch (e) {
      if (e instanceof Error && e.message === "approval_expired") {
        setStatus("expired");
      } else {
        console.error("approve failed:", e);
        setStatus("rejected");
      }
    }
  };

  // ── 终态: 一行紧凑 label ──────────────────────────────
  if (status === "approved") {
    return (
      <section className="rounded-xl border border-ok/30 bg-ok-soft px-4 py-2.5">
        <div className="flex items-center gap-3">
          <span className="mono rounded-lg bg-ok/15 px-2 py-0.5 text-[11px] font-semibold uppercase text-ok">
            approval
          </span>
          <span className="mono text-[13px] font-bold text-ink">{frame.tool}</span>
          <span className="ml-auto mono text-sm text-ok">已允许</span>
        </div>
      </section>
    );
  }
  if (status === "rejected") {
    return (
      <section className="rounded-xl border border-bad/30 bg-bad-soft px-4 py-2.5">
        <div className="flex items-center gap-3">
          <span className="mono rounded-lg bg-bad/15 px-2 py-0.5 text-[11px] font-semibold uppercase text-bad">
            approval
          </span>
          <span className="mono text-[13px] font-bold text-ink">{frame.tool}</span>
          <span className="ml-auto mono text-sm text-bad">已拒绝</span>
        </div>
      </section>
    );
  }
  if (status === "expired") {
    return (
      <section className="rounded-xl border border-border bg-panel-2/55 px-4 py-2.5">
        <div className="flex items-center gap-3">
          <span className="mono rounded-lg bg-panel-3 px-2 py-0.5 text-[11px] font-semibold uppercase text-muted">
            approval
          </span>
          <span className="mono text-[13px] font-bold text-ink">{frame.tool}</span>
          <span className="ml-auto mono text-sm text-muted">审批已失效</span>
        </div>
      </section>
    );
  }

  // ── pending / loading: 完整卡片 ───────────────────────
  // 三段式: header (只 label + tool name, 不再塞 argsLine) → args JSON 展开
  // (跟 ExecBlock 展开后视觉一致) → 按钮区. 比 header+argsLine+JSON 三层信息
  // 更分层, JSON 完整不截断.
  const disabled = status === "loading";
  return (
    <section className="overflow-hidden rounded-2xl border border-border bg-panel/75">
      <div className="flex items-center gap-3 px-5 py-4">
        <span className="mono rounded-lg bg-warn-soft px-2.5 py-1 text-[12px] font-semibold uppercase text-warn">
          approval
        </span>
        <span className="text-[15px] font-extrabold text-ink">{frame.tool}</span>
      </div>
      <div className="border-t border-border bg-panel-2/45 px-5 py-3">
        <pre className="overflow-x-auto whitespace-pre-wrap break-words text-[13px] leading-6 text-ink-2 mono">
          {JSON.stringify(frame.args, null, 2)}
        </pre>
      </div>
      <div className="flex gap-2 border-t border-border bg-panel-2/55 px-5 py-3">
        <button
          type="button"
          onClick={() => handle(false)}
          disabled={disabled}
          className="rounded-xl border border-border bg-panel px-4 py-2 text-sm font-bold text-ink-2 transition hover:border-bad/45 hover:bg-bad-soft hover:text-bad disabled:cursor-not-allowed disabled:opacity-50"
        >
          拒绝
        </button>
        <button
          type="button"
          onClick={() => handle(true)}
          disabled={disabled}
          className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-accent px-4 py-2 text-sm font-bold text-accent-contrast transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
        >
          {disabled && (
            <span className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-current border-t-transparent" />
          )}
          {disabled ? "处理中..." : "允许"}
        </button>
      </div>
    </section>
  );
}
