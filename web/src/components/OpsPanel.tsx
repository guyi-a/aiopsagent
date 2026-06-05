import { useEffect, useMemo, useState } from "react";
import {
  getConsoleLinks,
  getPodsReadout,
  injectChaos,
  type ChaosScenario,
  type ConsoleLink,
  type PodsReadout,
} from "@/api";
import { cn } from "@/lib/utils";

const CLUSTER_INFO = [
  { label: "Engine", value: "minikube" },
  { label: "Namespace", value: "boutique" },
  { label: "Kubelet", value: "v1.35.1" },
];

const TOOL_GROUPS: { group: string; tools: { name: string; desc: string }[] }[] = [
  {
    group: "Observe",
    tools: [
      { name: "list_boutique_pods", desc: "pod inventory" },
      { name: "query_prometheus", desc: "promql query" },
    ],
  },
  {
    group: "Inspect",
    tools: [
      { name: "describe_pod", desc: "container state + events" },
      { name: "get_pod_logs", desc: "recent stdout/stderr" },
    ],
  },
  {
    group: "Chaos",
    tools: [
      { name: "inject_chaos", desc: "pod_kill / net_delay / cpu_stress" },
      { name: "cancel_chaos", desc: "cancel by scenario" },
      { name: "list_active_chaos", desc: "active experiments" },
    ],
  },
  {
    group: "Repair",
    tools: [
      { name: "restart_pod", desc: "delete pod, deployment recreates" },
      { name: "scale_deployment", desc: "patch replica count" },
      { name: "rollout_restart_deployment", desc: "rolling restart" },
    ],
  },
];

const MUTATING_GROUPS = new Set(["Chaos", "Repair"]);

const FAULT_SCENARIOS: {
  scenario: ChaosScenario;
  label: string;
  target: string;
  blurb: string;
}[] = [
  {
    scenario: "pod_kill",
    label: "Pod kill",
    target: "frontend",
    blurb: "瞬间杀一个 Pod，看 K8s 自愈",
  },
  {
    scenario: "net_delay",
    label: "Network delay",
    target: "checkoutservice",
    blurb: "+200ms ± 50ms 网络延迟",
  },
  {
    scenario: "cpu_stress",
    label: "CPU stress",
    target: "recommendationservice",
    blurb: "压到 80% CPU on 2 workers",
  },
];

export function OpsPanel() {
  const { readout, error } = usePodsReadout();
  const links = useConsoleLinks();
  const readoutError = error ?? readout?.error ?? null;
  const health = getHealth(readout);

  return (
    <aside className="flex h-full min-h-0 flex-col border-l border-border bg-panel/80 backdrop-blur-xl">
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        <Section title="Open consoles">
          <div className="grid gap-2">
            {links.map((link) => (
              <ConsoleLinkCard key={`${link.namespace}/${link.service}`} link={link} />
            ))}
          </div>
        </Section>

        <Section title="Cluster">
          <div className="rounded-2xl border border-border bg-panel/55 p-3">
            <div className="grid grid-cols-3 gap-2">
              {CLUSTER_INFO.map((item) => (
                <div key={item.label} className="rounded-xl border border-border bg-panel-2/55 px-3 py-2">
                  <div className="mono text-[10px] uppercase tracking-wide text-muted">
                    {item.label}
                  </div>
                  <div className="mt-1 truncate text-[13px] font-bold text-ink">
                    {item.value}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </Section>

        <Section title="Pod matrix">
          <PodSummary readout={readout} error={readoutError} health={health} />
          <div className="mt-2 grid grid-cols-2 gap-2">
            {(readout?.pods ?? []).map((pod) => (
              <div
                key={pod.name}
                className={cn(
                  "flex min-w-0 items-center gap-2 rounded-xl border px-3 py-2",
                  pod.ready
                    ? "border-border bg-panel-2/55"
                    : "border-bad/45 bg-bad-soft",
                )}
                title={`${pod.phase} · restarts ${pod.restarts}`}
              >
                <span className={cn("h-2 w-2 shrink-0 rounded-full", pod.ready ? "bg-ok" : "bg-bad")} />
                <span className="truncate text-[13px] font-semibold text-ink-2">
                  {shortPodName(pod.name)}
                </span>
              </div>
            ))}
            {readout && readout.pods.length === 0 && (
              <div className="col-span-2 rounded-xl border border-bad/45 bg-bad-soft px-3 py-3 text-sm font-semibold text-bad">
                No pods returned from Kubernetes.
              </div>
            )}
          </div>
        </Section>

        <Section title="Fault injection">
          <FaultInjectionPanel />
        </Section>

        <Section title="Agent tools">
          <div className="grid gap-3">
            {TOOL_GROUPS.map((grp) => {
              const isMutating = MUTATING_GROUPS.has(grp.group);
              return (
                <div key={grp.group}>
                  <div className="mb-1.5 flex items-center gap-2">
                    <div className="mono text-[10px] uppercase tracking-wide text-muted">
                      {grp.group}
                    </div>
                    {isMutating && (
                      <span className="mono rounded-full border border-warn/40 bg-warn-soft px-1.5 py-px text-[9px] font-bold uppercase tracking-wide text-warn">
                        confirm
                      </span>
                    )}
                  </div>
                  <div className="grid gap-2">
                    {grp.tools.map((tool) => (
                      <div
                        key={tool.name}
                        className={cn(
                          "rounded-xl border px-3 py-2.5",
                          isMutating
                            ? "border-warn/30 bg-warn-soft/40"
                            : "border-border bg-panel/45",
                        )}
                      >
                        <div className="mono text-[13px] font-semibold text-ink">
                          {tool.name}
                        </div>
                        <div className="mt-1 text-xs text-muted">{tool.desc}</div>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        </Section>
      </div>
    </aside>
  );
}

function usePodsReadout() {
  const [readout, setReadout] = useState<PodsReadout | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const refresh = async () => {
      try {
        const next = await getPodsReadout();
        if (!cancelled) {
          setReadout(next);
          setError(null);
        }
      } catch (err) {
        if (!cancelled) setError(String(err));
      }
    };
    refresh();
    const id = window.setInterval(refresh, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  return { readout, error };
}

function useConsoleLinks() {
  const [links, setLinks] = useState<ConsoleLink[]>([]);

  useEffect(() => {
    let cancelled = false;
    const refresh = async () => {
      try {
        const next = await getConsoleLinks();
        if (!cancelled) setLinks(next);
      } catch (error) {
        if (!cancelled) {
          setLinks([
            {
              label: "Console links",
              href: null,
              note: "unavailable",
              namespace: "",
              service: "",
              port: null,
              error: String(error),
            },
          ]);
        }
      }
    };
    refresh();
    const id = window.setInterval(refresh, 30000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  return links;
}

function ConsoleLinkCard({ link }: { link: ConsoleLink }) {
  const disabled = !link.href || Boolean(link.error);
  const content = (
    <div className="flex items-center justify-between gap-3">
      <div className="min-w-0">
        <div className="truncate text-[15px] font-extrabold text-ink group-hover:text-accent">
          {link.label}
        </div>
        <div className="mono mt-1 truncate text-[11px] uppercase tracking-wide text-muted">
          {link.error
            ? link.error
            : `${link.note} · ${new URL(link.href ?? "http://localhost").host}`}
        </div>
      </div>
      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-border bg-bg text-lg text-accent transition group-hover:border-accent/70 group-hover:bg-accent/15">
        ↗
      </div>
    </div>
  );

  if (disabled) {
    return (
      <div className="rounded-2xl border border-border bg-panel-2/50 px-4 py-3 opacity-70">
        {content}
      </div>
    );
  }

  return (
    <a
      href={link.href ?? undefined}
      target="_blank"
      rel="noreferrer"
      className="group rounded-2xl border border-border bg-panel-2/70 px-4 py-3 transition hover:border-accent/70 hover:bg-accent-soft"
    >
      {content}
    </a>
  );
}

function PodSummary({
  readout,
  error,
  health,
}: {
  readout: PodsReadout | null;
  error: string | null;
  health: string;
}) {
  const dots = useMemo(() => {
    if (!readout) return "○○○○○○○○○○○○";
    if (readout.pods.length === 0) return "○○○○○○○○○○○○";
    return readout.pods.map((pod) => (pod.ready ? "●" : "●")).join("");
  }, [readout]);

  if (error) {
    return (
      <div className="rounded-2xl border border-bad/35 bg-bad-soft p-3">
        <div className="mono text-[12px] font-semibold text-bad">Kubernetes read failed</div>
        <div className="mt-1 truncate text-xs text-bad/80">{error}</div>
      </div>
    );
  }

  const summary = !readout
    ? "loading pod status"
    : readout.total === 0
      ? "no pods found"
      : `${readout.ready}/${readout.total} ready`;

  return (
    <div
      className={cn(
        "rounded-2xl border p-3",
        health === "ok" && "border-ok/25 bg-ok-soft",
        health === "warn" && "border-warn/25 bg-warn-soft",
        (health === "down" || health === "unknown") && "border-bad/25 bg-bad-soft",
      )}
    >
      <div className={cn("mono text-[13px] font-semibold", health === "ok" ? "text-ok" : health === "warn" ? "text-warn" : "text-bad")}>
        {dots} {summary}
      </div>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mb-5">
      <div className="kicker mb-2.5">{title}</div>
      {children}
    </section>
  );
}

function shortPodName(name: string): string {
  return name.replace(/-[a-f0-9]{8,10}-[a-z0-9]{5}$/i, "");
}

function getHealth(readout: PodsReadout | null): "ok" | "warn" | "down" | "unknown" {
  if (!readout || readout.total === 0) return "unknown";
  if (readout.ready === readout.total) return "ok";
  if (readout.ready === 0) return "down";
  return "warn";
}

// ─── Fault injection panel ─────────────────────────────────────

interface InjectResult {
  ok: boolean;
  message: string;
}

function FaultInjectionPanel() {
  // pending = 当前正在注入的 scenario; null 表示空闲
  const [pending, setPending] = useState<ChaosScenario | null>(null);
  const [result, setResult] = useState<InjectResult | null>(null);

  const handleInject = async (scenario: ChaosScenario) => {
    if (pending !== null) return;
    setPending(scenario);
    setResult(null);
    try {
      const r = await injectChaos(scenario, 60);
      const clearedNote =
        r.cleared.length > 0 ? `, 清掉 ${r.cleared.length} 个旧实验` : "";
      setResult({
        ok: true,
        message: `已注入 ${r.injected} → ${Object.values(r.target).join(",")} (${r.duration}${clearedNote})`,
      });
    } catch (err) {
      setResult({ ok: false, message: String(err) });
    } finally {
      setPending(null);
    }
  };

  return (
    <div className="grid gap-2">
      {FAULT_SCENARIOS.map((s) => {
        const isPending = pending === s.scenario;
        const disabled = pending !== null;
        return (
          <button
            key={s.scenario}
            type="button"
            onClick={() => handleInject(s.scenario)}
            disabled={disabled}
            className={cn(
              "group rounded-xl border px-3 py-2.5 text-left transition",
              "border-warn/30 bg-warn-soft/40",
              !disabled && "hover:border-warn/60 hover:bg-warn-soft cursor-pointer",
              disabled && !isPending && "opacity-40 cursor-not-allowed",
              isPending && "border-warn/70 bg-warn-soft",
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="text-[13px] font-bold text-ink">{s.label}</div>
                <div className="mt-1 text-xs text-muted">
                  <span className="mono text-ink-2">{s.target}</span>
                  <span className="mx-1.5 text-faint">·</span>
                  {s.blurb}
                </div>
              </div>
              <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-warn/45 bg-warn/15 text-[12px] font-bold text-warn">
                {isPending ? <Spinner /> : "▶"}
              </div>
            </div>
          </button>
        );
      })}

      {result && (
        <div
          className={cn(
            "mt-1 rounded-xl border px-3 py-2 text-xs leading-relaxed",
            result.ok
              ? "border-ok/35 bg-ok-soft text-ok"
              : "border-bad/35 bg-bad-soft text-bad",
          )}
        >
          {result.message}
        </div>
      )}
    </div>
  );
}

function Spinner() {
  return (
    <span className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-warn border-t-transparent" />
  );
}
