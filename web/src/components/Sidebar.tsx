import { useEffect, useState } from "react";
import { listSessions, createSession, deleteSession, getPodsReadout } from "@/api";
import { useChatStore } from "@/stores/chatStore";
import { cn } from "@/lib/utils";
import { useTheme } from "@/hooks/useTheme";
import type { SessionMeta } from "@/lib/types";

export function Sidebar() {
  const sessions = useChatStore((s) => s.sessions);
  const setSessions = useChatStore((s) => s.setSessions);
  const activeId = useChatStore((s) => s.activeSessionId);
  const setActive = useChatStore((s) => s.setActiveSession);
  const resetFrames = useChatStore((s) => s.resetFrames);
  const [creating, setCreating] = useState(false);
  const [podReadout, setPodReadout] = useState<{
    ready: number;
    total: number;
    error?: string | null;
  } | null>(null);
  const { theme, toggleTheme } = useTheme();

  useEffect(() => {
    listSessions().then(setSessions).catch(console.error);
  }, [setSessions]);

  useEffect(() => {
    let cancelled = false;
    const refresh = async () => {
      try {
        const readout = await getPodsReadout();
        if (!cancelled) {
          setPodReadout({
            ready: readout.ready,
            total: readout.total,
            error: readout.error,
          });
        }
      } catch (error) {
        if (!cancelled) {
          setPodReadout({ ready: 0, total: 0, error: String(error) });
        }
      }
    };
    refresh();
    const id = window.setInterval(refresh, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  const handleNew = async () => {
    const draft = sessions.find((session) => !session.title && !session.is_streaming);
    if (draft) {
      setActive(draft.session_id);
      resetFrames();
      return;
    }

    setCreating(true);
    try {
      const meta = await createSession(null);
      setSessions([meta, ...sessions]);
      setActive(meta.session_id);
      resetFrames();
    } finally {
      setCreating(false);
    }
  };

  const handleDelete = async (sid: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!confirm("Delete this investigation?")) return;
    await deleteSession(sid);
    setSessions(sessions.filter((s) => s.session_id !== sid));
    if (activeId === sid) {
      setActive(null);
      resetFrames();
    }
  };

  return (
    <aside className="flex h-full min-h-0 flex-col overflow-hidden border-r border-border bg-panel/80 backdrop-blur-xl">
      <header className="border-b border-border px-5 py-5">
        <div className="flex items-center justify-between">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-accent-soft text-lg font-black text-accent">
            AI
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleTheme}
              className="mono rounded-full border border-border bg-panel-2 px-3 py-1.5 text-[11px] font-semibold uppercase text-muted transition hover:border-accent/60 hover:text-accent"
              title="Toggle theme"
            >
              {theme === "dark" ? "Light" : "Dark"}
            </button>
            <StatusPill label="online" tone="ok" />
          </div>
        </div>
        <div className="mt-5">
          <h1 className="text-[28px] font-extrabold leading-tight tracking-[-0.04em] text-ink">
            AIOps Incident Console
          </h1>
          <p className="mt-2 text-[14px] leading-relaxed text-ink-2">
            Diagnose the boutique cluster with Kubernetes and Prometheus context.
          </p>
        </div>
        <div className="mt-5 grid grid-cols-2 gap-2">
          <Metric label="Namespace" value="boutique" />
          <Metric
            label="Pods"
            value={formatPods(podReadout)}
            good={Boolean(podReadout && !podReadout.error && podReadout.total > 0 && podReadout.ready === podReadout.total)}
            warn={Boolean(podReadout && !podReadout.error && podReadout.total > 0 && podReadout.ready !== podReadout.total)}
          />
        </div>
      </header>

      <section className="flex min-h-0 flex-1 flex-col">
        <div className="flex items-center justify-between px-5 pb-3 pt-5">
          <div>
            <div className="kicker">Investigations</div>
            <div className="mt-1 text-sm text-muted">{sessions.length} saved threads</div>
          </div>
          <button
            type="button"
            onClick={handleNew}
            disabled={creating}
            className="rounded-lg border border-accent/50 bg-accent-soft px-3 py-2 text-sm font-bold text-accent transition hover:border-accent hover:bg-accent/20 hover:text-ink disabled:opacity-40"
            title="Create or focus a draft investigation"
          >
            New
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-scroll overscroll-contain px-3 pb-4">
          {sessions.length === 0 ? (
            <EmptyList />
          ) : (
            <div className="space-y-2">
              {sessions.map((session, index) => (
                <SessionRow
                  key={session.session_id}
                  session={session}
                  index={index}
                  active={activeId === session.session_id}
                  onClick={() => setActive(session.session_id)}
                  onDelete={(e) => handleDelete(session.session_id, e)}
                />
              ))}
            </div>
          )}
        </div>
      </section>
    </aside>
  );
}

function StatusPill({ label, tone }: { label: string; tone: "ok" | "warn" }) {
  return (
    <div className={cn("mono flex items-center gap-2 rounded-full border px-3 py-1.5 text-[12px] font-semibold uppercase tracking-wide2", tone === "ok" ? "border-ok/40 bg-ok-soft text-ok" : "border-warn/40 bg-warn-soft text-warn")}>
      <span className={cn("h-2 w-2 rounded-full", tone === "ok" ? "bg-ok" : "bg-warn")} />
      {label}
    </div>
  );
}

function Metric({
  label,
  value,
  good,
  warn,
}: {
  label: string;
  value: string;
  good?: boolean;
  warn?: boolean;
}) {
  return (
    <div className="console-card-quiet rounded-xl px-3 py-3">
      <div className="kicker text-[10px]">{label}</div>
      <div
        className={cn(
          "mt-1 text-lg font-extrabold",
          good && "text-ok",
          warn && "text-warn",
          !good && !warn && "text-ink",
        )}
      >
        {value}
      </div>
    </div>
  );
}

function formatPods(
  readout: { ready: number; total: number; error?: string | null } | null,
): string {
  if (!readout) return "…";
  if (readout.error) return "error";
  return `${readout.ready}/${readout.total}`;
}

function EmptyList() {
  return (
    <div className="console-card-quiet rounded-2xl px-4 py-5 text-sm text-ink-2">
      <div className="font-bold text-ink">No investigations yet</div>
      <p className="mt-2 leading-relaxed">
        Start a thread to ask about pods, latency, errors, or service health.
      </p>
      <div className="mono mt-4 space-y-1 text-[12px] text-muted">
        <div>✓ cluster profile loaded</div>
        <div>✓ tools registered</div>
        <div>• waiting for first question</div>
      </div>
    </div>
  );
}

function SessionRow({
  session,
  index,
  active,
  onClick,
  onDelete,
}: {
  session: SessionMeta;
  index: number;
  active: boolean;
  onClick: () => void;
  onDelete: (e: React.MouseEvent) => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "group w-full rounded-2xl border p-4 text-left transition",
        active
          ? "border-accent/60 bg-accent-soft shadow-[0_0_0_1px_rgba(56,189,248,0.18)]"
          : "border-border bg-panel-2/45 hover:border-border-strong hover:bg-panel-2/70",
      )}
    >
      <div className="flex items-center justify-between gap-3">
        <div className="mono text-[12px] font-semibold text-muted">#{String(index + 1).padStart(2, "0")}</div>
        <div className={cn("mono rounded-full px-2 py-1 text-[10px] font-semibold uppercase", session.is_streaming ? "bg-warn-soft text-warn" : "bg-ok-soft text-ok")}>
          {session.is_streaming ? "running" : "ready"}
        </div>
      </div>
      <div className="mt-3 line-clamp-2 text-[15px] font-bold leading-snug text-ink">
        {session.title || "Untitled investigation"}
      </div>
      <div className="mt-3 flex items-center justify-between">
        <span className="mono text-[12px] text-muted">{formatTime(session.last_active_at)}</span>
        <span
          role="button"
          tabIndex={0}
          onClick={onDelete}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") onDelete(e as unknown as React.MouseEvent);
          }}
          className="mono text-[11px] font-semibold uppercase text-muted opacity-0 transition hover:text-bad group-hover:opacity-100"
        >
          delete
        </span>
      </div>
    </button>
  );
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--";
  return d.toLocaleString([], { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}
