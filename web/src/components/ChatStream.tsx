import { forwardRef, useEffect, useRef, useState } from "react";
import {
  postChatStream,
  getResume,
  getSessionMessages,
  listSessions,
  patchSessionTitle,
} from "@/api";
import { useChatStore, settleStreamingFrames } from "@/stores/chatStore";
import { FrameBlock } from "./FrameBlock";
import { cn } from "@/lib/utils";
import type { RenderFrame } from "@/lib/types";

export function ChatStream() {
  const activeId = useChatStore((s) => s.activeSessionId);
  const frames = useChatStore((s) => s.frames);
  const sessions = useChatStore((s) => s.sessions);
  const setActive = useChatStore((s) => s.setActiveSession);
  const setSessions = useChatStore((s) => s.setSessions);
  const resetFrames = useChatStore((s) => s.resetFrames);
  const loadHistory = useChatStore((s) => s.loadHistoryFrames);
  const applyFrame = useChatStore((s) => s.applyFrame);
  const isStreaming = useChatStore((s) => s.isStreaming);
  const setStreaming = useChatStore((s) => s.setStreaming);
  const setError = useChatStore((s) => s.setError);
  const [draft, setDraft] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  // handleSend 内部 setActive(handle.sessionId) 会触发 useEffect(activeId) 重跑,
  // 那次 useEffect 不应该再 resume — handle.frames 已经在消费这一路 SSE 了。
  // 多订阅一次 = 同一 StreamBuffer 两路消费 → 每个 delta 被前端 reducer 处理 2 次,
  // 用户气泡变 2 条 + agent 文本每个 token 重复。用 ref 跳过这一次 effect。
  const skipResumeOnNextActiveIdChange = useRef(false);

  useEffect(() => {
    let cancelled = false;
    if (!activeId) {
      resetFrames();
      return;
    }
    if (skipResumeOnNextActiveIdChange.current) {
      skipResumeOnNextActiveIdChange.current = false;
      return;
    }
    setError(null);
    (async () => {
      try {
        const hist = await getSessionMessages(activeId);
        if (cancelled) return;
        loadHistory(hist.frames);
        const stream = await getResume(activeId);
        if (stream && !cancelled) {
          setStreaming(true);
          for await (const f of stream) {
            if (cancelled) break;
            applyFrame(f);
          }
          settleStreamingFrames();
          setStreaming(false);
        }
      } catch (e) {
        if (!cancelled) setError(String(e));
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId]);

  const scrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [frames]);

  const handleSend = async (text: string) => {
    if (isStreaming) return;
    const activeSession = sessions.find((session) => session.session_id === activeId);
    if (activeId && activeSession && !activeSession.title) {
      const title = text.slice(0, 30) + (text.length > 30 ? "…" : "");
      patchSessionTitle(activeId, title)
        .then(() => listSessions().then(setSessions))
        .catch(console.error);
    }

    setStreaming(true);
    setError(null);
    applyFrame({ type: "user_prompt", text });
    try {
      const handle = await postChatStream(text, activeId);
      if (handle.sessionId !== activeId) {
        skipResumeOnNextActiveIdChange.current = true;
        setActive(handle.sessionId);
        listSessions().then(setSessions).catch(console.error);
      }
      for await (const f of handle.frames) applyFrame(f);
      settleStreamingFrames();
    } catch (e) {
      setError(String(e));
    } finally {
      setStreaming(false);
      // turn 结束后刷新 sidebar 状态（is_streaming / last_active_at / title 都可能变）
      listSessions().then(setSessions).catch(console.error);
    }
  };

  return (
    <main className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden">
      <header className="border-b border-border bg-panel/55 px-7 py-2.5 backdrop-blur-xl">
        <div className="flex items-center justify-between gap-6">
          <div className="flex items-baseline gap-3 min-w-0">
            <div className="kicker shrink-0">Investigation</div>
            <span className="mono truncate text-[12px] text-muted">
              {activeId ? `thread ${activeId.slice(0, 12)}` : "no thread"}
            </span>
          </div>
          <div className={cn("mono flex shrink-0 items-center gap-2 rounded-full border px-3 py-1 text-[11px] font-semibold uppercase tracking-wide2", isStreaming ? "border-warn/45 bg-warn-soft text-warn" : "border-border bg-panel-2 text-muted")}>
            <span className={cn("inline-block h-1.5 w-1.5 rounded-full", isStreaming ? "soft-pulse bg-warn" : "bg-faint")} />
            {isStreaming ? "Thinking" : "Idle"}
          </div>
        </div>
      </header>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-scroll overscroll-contain px-7 py-6">
        <div className="mx-auto flex max-w-4xl flex-col gap-5">
          {frames.length === 0 ? (
            <EmptyWorkspace
              onPickSuggestion={(text) => {
                setDraft(text);
                requestAnimationFrame(() => inputRef.current?.focus());
              }}
            />
          ) : (
            frames.map((frame, i) => <FrameBlock key={frameKey(frame, i)} frame={frame} />)
          )}
        </div>
      </div>

      <PromptInput
        ref={inputRef}
        value={draft}
        onChange={setDraft}
        onSend={handleSend}
        disabled={isStreaming}
      />
    </main>
  );
}

function frameKey(f: RenderFrame, i: number): string {
  switch (f.type) {
    case "user_prompt":
      return `u:${f.uid ?? i}`;
    case "text":
    case "reasoning":
      return `${f.type}:${f.msg_uuid}:${f.index}`;
    case "tool_pair":
      return `t:${f.tool_call_id}`;
    case "skill_loaded":
      return `s:${f.tool_call_id}`;
    case "approval_request":
      return `a:${f.request_id}`;
    case "error":
      return `e:${i}`;
  }
}

function EmptyWorkspace({
  onPickSuggestion,
}: {
  onPickSuggestion: (text: string) => void;
}) {
  const checks = [
    ["Kubernetes context", "minikube / boutique"],
    ["Tools", "pods + prometheus"],
    ["Memory", "checkpoint sqlite"],
  ];

  return (
    <section className="grid gap-5 pt-8 lg:grid-cols-[1fr_320px]">
      <div className="console-card rounded-3xl p-8">
        <div className="kicker text-accent">AIOps Incident Console</div>
        <h1 className="mt-4 max-w-2xl text-[48px] font-extrabold leading-[1.02] tracking-[-0.06em] text-ink">
          Describe a symptom. Get evidence, commands, and a next step.
        </h1>
        <p className="mt-5 max-w-2xl text-[17px] leading-8 text-ink-2">
          This console is for service reliability work: pod state, latency spikes,
          failed dependencies, PromQL checks, and Kubernetes inventory. No mascot,
          no mission fantasy — just an operator surface.
        </p>
        <div className="mt-7 grid gap-3 md:grid-cols-3">
          {checks.map(([label, value], index) => (
            <div key={label} className="boot-in rounded-2xl border border-border bg-panel-2/55 p-4" style={{ animationDelay: `${index * 80}ms` }}>
              <div className="kicker text-[10px]">{label}</div>
              <div className="mt-2 text-[15px] font-bold text-ink">{value}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="console-card-quiet rounded-3xl p-6">
        <div className="kicker">试试这些</div>
        <div className="mt-1.5 text-[11px] leading-snug text-faint">
          先点右侧 Fault injection 注入对应故障，再点话术发送
        </div>
        <div className="mt-4 space-y-3 text-sm leading-relaxed text-ink-2">
          <Suggestion
            text="frontend Pod 刚被重启了，集群恢复正常了吗？"
            onPick={onPickSuggestion}
          />
          <Suggestion
            text="checkoutservice 好像变慢了，有用户反馈结算卡顿，帮我看看怎么回事"
            onPick={onPickSuggestion}
          />
          <Suggestion
            text="recommendationservice 响应变慢，帮我查一下原因"
            onPick={onPickSuggestion}
          />
        </div>
      </div>
    </section>
  );
}

function Suggestion({ text, onPick }: { text: string; onPick: (text: string) => void }) {
  return (
    <button
      type="button"
      onClick={() => onPick(text)}
      className="block w-full rounded-xl border border-border bg-panel-2/45 p-3 text-left transition hover:border-accent/60 hover:bg-accent-soft"
    >
      <span className="mono mr-2 text-accent">›</span>
      {text}
    </button>
  );
}

const PromptInput = forwardRef<
  HTMLTextAreaElement,
  {
    value: string;
    onChange: (value: string) => void;
    onSend: (text: string) => void;
    disabled: boolean;
  }
>(function PromptInput({ value, onChange, onSend, disabled }, ref) {
  const canSend = Boolean(value.trim()) && !disabled;
  // Auto-resize textarea: 根据内容行数把高度撑开 (max-h-40 = 160px), 防止
  // 多行 paste / 多行输入时第二行被裁掉. 注意空 value 时也要重置回 1 行高.
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const setRefs = (node: HTMLTextAreaElement | null) => {
    taRef.current = node;
    if (typeof ref === "function") ref(node);
    else if (ref) (ref as { current: HTMLTextAreaElement | null }).current = node;
  };
  useEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`;
  }, [value]);
  const submit = () => {
    const trimmed = value.trim();
    if (!trimmed || disabled) return;
    onSend(trimmed);
    onChange("");
  };

  return (
    <footer className="border-t border-border bg-panel/80 px-7 pb-4 pt-7 backdrop-blur-xl">
      <div className="mx-auto max-w-4xl">
        <div
          className={cn(
            "rounded-[26px] border bg-panel/70 p-2 shadow-[0_18px_55px_var(--shadow)] transition",
            canSend ? "border-accent/45" : "border-border",
            disabled && "opacity-65",
          )}
        >
          <div className="flex items-center gap-3 rounded-[20px] border border-border bg-panel-2/55 px-4 py-3">
            <span className="mono flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-accent-soft text-[18px] font-bold leading-none text-accent">
              ›
            </span>
            <textarea
              ref={setRefs}
              value={value}
              onChange={(e) => onChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  submit();
                }
              }}
              rows={1}
              disabled={disabled}
              placeholder="Ask about pods, errors, latency, or service dependencies…"
              className="max-h-40 min-h-[32px] flex-1 resize-none bg-transparent py-0 text-[16px] leading-8 text-ink placeholder:text-faint focus:outline-none disabled:cursor-not-allowed"
            />
            <button
              type="button"
              onClick={submit}
              disabled={!canSend}
              className={cn(
                "h-11 shrink-0 rounded-2xl px-5 text-[14px] font-extrabold transition",
                canSend
                  ? "bg-accent text-accent-contrast hover:opacity-90"
                  : "bg-panel-3 text-faint",
              )}
            >
              {disabled ? "Wait" : "Send"}
            </button>
          </div>
        </div>
      </div>
    </footer>
  );
});
