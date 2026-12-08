"use client";

// Usage and cost: what Vero's model calls cost, per day, feature, model and chat, the
// month's budget, prompt caching, and how Auto mode routed recent messages. Numbers only:
// the server keeps no message text with them. Charts are SVG with attributes (no inline
// styles, which the CSP blocks).

import { useCallback, useEffect, useState } from "react";
import { usageApi, type UsageDashboard, type UsageRow } from "@/lib/api";
import { errText } from "./KnowledgePanel";

type Props = { onClose: () => void; onOpenChat?: (id: string) => void };

const RANGES = [7, 30, 90];

export function usd(n: number): string {
  if (n === 0) return "$0";
  if (n < 0.01) return `$${n.toFixed(4)}`;
  return `$${n.toFixed(2)}`;
}
const num = (n: number) => n.toLocaleString();
const pct = (n: number) => `${Math.round(n)}%`;
const shortDay = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, { day: "numeric", month: "short", timeZone: "UTC" });

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-2xl border border-white/10 bg-white/[0.03] px-3 py-2.5">
      <div className="text-xs text-zinc-400">{label}</div>
      <div className="mt-0.5 text-xl font-semibold tabular-nums text-white">{value}</div>
      {note && <div className="text-xs text-zinc-500">{note}</div>}
    </div>
  );
}

/** The month against its budget: a thin meter with the warning line marked. */
function BudgetMeter({ d }: { d: UsageDashboard }) {
  const b = d.budget;
  if (b.state === "off") {
    return (
      <p className="text-sm text-zinc-400">
        No monthly budget is set. The owner can set one with <code>VERO_MONTHLY_BUDGET_USD</code>; Vero then warns
        at {b.warn_percent}% and stops (or moves to the cheapest model) at 100%.
      </p>
    );
  }
  const W = 400;
  const fill = Math.min(100, b.percent);
  const tone = b.state === "over" ? "fill-red-400" : b.state === "warn" ? "fill-amber-400" : "fill-violet-400";
  const status =
    b.state === "over"
      ? b.action === "stop"
        ? "Used up: model calls are stopped until the 1st."
        : "Used up: Vero is using the cheapest model until the 1st."
      : b.state === "warn"
        ? `Past ${b.warn_percent}%.`
        : "Within budget.";
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between gap-2 text-sm">
        <span className="text-zinc-300">
          This month (everyone): <span className="font-semibold tabular-nums text-white">{usd(b.spent_usd)}</span> of{" "}
          {usd(b.cap_usd)}
        </span>
        <span className={b.state === "over" ? "text-red-300" : b.state === "warn" ? "text-amber-300" : "text-zinc-400"}>
          {pct(b.percent)}
        </span>
      </div>
      <svg
        viewBox={`0 0 ${W} 10`}
        className="h-2.5 w-full"
        role="meter"
        aria-label="Monthly budget used"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(b.percent)}
        preserveAspectRatio="none"
      >
        <rect x={0} y={0} width={W} height={10} rx={5} className="fill-white/10" />
        <rect x={0} y={0} width={(W * fill) / 100} height={10} rx={5} className={tone} />
        <line
          x1={(W * b.warn_percent) / 100}
          x2={(W * b.warn_percent) / 100}
          y1={0}
          y2={10}
          className="stroke-zinc-300/70"
          strokeWidth={2}
        />
      </svg>
      <p className="text-xs text-zinc-400" role={b.state === "ok" ? undefined : "status"}>
        {status}
      </p>
    </div>
  );
}

/** Spend per day: one bar per day, hover or focus a bar for its numbers. */
function DayChart({ d }: { d: UsageDashboard }) {
  const [hover, setHover] = useState<number | null>(null);
  const days = d.per_day;
  const max = Math.max(...days.map((x) => x.cost_usd), 0);
  const W = 600;
  const H = 120;
  const gap = days.length > 40 ? 1 : 2;
  const bw = W / days.length;
  const shown = hover !== null ? days[hover] : null;
  return (
    <figure className="space-y-1">
      <figcaption className="flex items-baseline justify-between gap-2 text-sm">
        <span className="font-medium text-zinc-200">Spend per day</span>
        <span className="text-xs tabular-nums text-zinc-400" aria-live="polite">
          {shown
            ? `${shortDay(shown.day)}: ${usd(shown.cost_usd)} · ${num(shown.calls)} calls`
            : `Highest day: ${usd(max)}`}
        </span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="h-32 w-full" role="img" aria-label={`Spend per day over ${d.days} days`}>
        <line x1={0} x2={W} y1={H - 0.5} y2={H - 0.5} className="stroke-white/15" strokeWidth={1} />
        {days.map((x, i) => {
          const h = max > 0 ? Math.max(x.cost_usd > 0 ? 2 : 0, ((H - 4) * x.cost_usd) / max) : 0;
          return (
            <g key={x.day}>
              {/* The hit area is the whole column, wider and taller than the bar. */}
              <rect
                x={i * bw}
                y={0}
                width={bw}
                height={H}
                className="fill-transparent"
                onMouseEnter={() => setHover(i)}
                onMouseLeave={() => setHover(null)}
              >
                <title>{`${shortDay(x.day)}: ${usd(x.cost_usd)}, ${x.calls} calls`}</title>
              </rect>
              <rect
                x={i * bw + gap / 2}
                y={H - h}
                width={Math.max(1, bw - gap)}
                height={h}
                rx={Math.min(4, (bw - gap) / 2)}
                className={`pointer-events-none ${hover === i ? "fill-cyan-300" : "fill-violet-400"}`}
              />
            </g>
          );
        })}
      </svg>
      <div className="flex justify-between text-xs text-zinc-500">
        <span>{shortDay(days[0]?.day ?? d.since)}</span>
        <span>{shortDay(days[days.length - 1]?.day ?? d.since)}</span>
      </div>
      <details className="text-sm text-zinc-300">
        <summary className="cursor-pointer text-xs text-zinc-400 hover:text-zinc-200">Show as a table</summary>
        <table className="mt-2 w-full text-left text-xs tabular-nums">
          <thead className="text-zinc-400">
            <tr>
              <th className="py-1 font-medium">Day</th>
              <th className="py-1 text-right font-medium">Spend</th>
              <th className="py-1 text-right font-medium">Calls</th>
            </tr>
          </thead>
          <tbody>
            {days.map((x) => (
              <tr key={x.day} className="border-t border-white/5">
                <td className="py-1">{shortDay(x.day)}</td>
                <td className="py-1 text-right">{usd(x.cost_usd)}</td>
                <td className="py-1 text-right">{num(x.calls)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

/** A ranked list with a thin bar per row (share of the largest). */
function Breakdown<T extends UsageRow>({
  title,
  rows,
  label,
  empty,
  onPick,
}: {
  title: string;
  rows: T[];
  label: (r: T) => string;
  empty: string;
  onPick?: (r: T) => (() => void) | null;
}) {
  const max = Math.max(...rows.map((r) => r.cost_usd), 0);
  return (
    <section aria-label={title} className="space-y-2">
      <h3 className="text-sm font-medium text-zinc-200">{title}</h3>
      {rows.length === 0 ? (
        <p className="text-sm text-zinc-500">{empty}</p>
      ) : (
        <ul className="space-y-2">
          {rows.map((r, i) => {
            const pick = onPick?.(r) ?? null;
            const name = label(r);
            return (
              <li key={`${name}-${i}`} className="space-y-1">
                <div className="flex items-baseline gap-2 text-sm">
                  {pick ? (
                    <button
                      type="button"
                      onClick={pick}
                      className="min-w-0 flex-1 truncate text-left text-zinc-200 underline-offset-2 hover:underline"
                    >
                      {name}
                    </button>
                  ) : (
                    <span className="min-w-0 flex-1 truncate text-zinc-200">{name}</span>
                  )}
                  <span className="text-xs tabular-nums text-zinc-400">{num(r.calls)} calls</span>
                  <span className="w-16 text-right tabular-nums text-white">{usd(r.cost_usd)}</span>
                </div>
                <svg viewBox="0 0 100 4" preserveAspectRatio="none" className="h-1 w-full" aria-hidden="true">
                  <rect x={0} y={0} width={100} height={4} rx={2} className="fill-white/5" />
                  <rect
                    x={0}
                    y={0}
                    width={max > 0 ? Math.max(r.cost_usd > 0 ? 1 : 0, (100 * r.cost_usd) / max) : 0}
                    height={4}
                    rx={2}
                    className="fill-violet-400/80"
                  />
                </svg>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export default function UsagePanel({ onClose, onOpenChat }: Props) {
  const [days, setDays] = useState(30);
  const [scope, setScope] = useState<"me" | "all">("me");
  const [data, setData] = useState<UsageDashboard | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await usageApi.get(days, scope));
      setError(null);
    } catch (e) {
      setError(errText(e));
    }
  }, [days, scope]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const d = data;
  const t = d?.totals;
  return (
    <div
      className="fixed inset-0 z-40 vero-backdrop flex items-end justify-center sm:items-center"
      role="dialog"
      aria-label="Usage and cost"
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <div className="max-h-[92%] w-full max-w-2xl space-y-5 overflow-y-auto rounded-t-3xl p-5 vero-sheet sm:rounded-3xl">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold text-white">Usage and cost</h2>
            <p className="text-sm text-zinc-400">
              Every model call, counted: tokens, cost, time and tools. Only numbers are kept, never what was said.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close usage"
            className="rounded-xl p-2 text-zinc-400 hover:bg-white/5 hover:text-white"
          >
            ✕
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Period" className="flex gap-1">
            {RANGES.map((n) => (
              <button
                key={n}
                type="button"
                aria-pressed={days === n}
                onClick={() => setDays(n)}
                className="vero-chip rounded-full px-3 py-1 text-xs text-zinc-200"
              >
                {n} days
              </button>
            ))}
          </div>
          {d?.can_see_all && (
            <div role="group" aria-label="Whose usage" className="ml-auto flex gap-1">
              {(["me", "all"] as const).map((s) => (
                <button
                  key={s}
                  type="button"
                  aria-pressed={scope === s}
                  onClick={() => setScope(s)}
                  className="vero-chip rounded-full px-3 py-1 text-xs text-zinc-200"
                >
                  {s === "me" ? "Mine" : "Everyone"}
                </button>
              ))}
            </div>
          )}
        </div>

        {error && (
          <p role="alert" className="rounded-xl border border-red-400/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
            {error}
          </p>
        )}
        {!d && !error && <div className="loader-dots text-zinc-400" aria-label="Loading" />}

        {d && t && (
          <>
            <BudgetMeter d={d} />
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Tile label={`Spent, ${d.days} days`} value={usd(t.cost_usd)} note={scope === "me" ? "yours" : "everyone"} />
              <Tile label="Model calls" value={num(t.calls)} note={t.errors ? `${num(t.errors)} failed or stopped` : undefined} />
              <Tile label="Average time" value={t.avg_latency_ms ? `${(t.avg_latency_ms / 1000).toFixed(1)} s` : "–"} />
              <Tile
                label="Prompt cache"
                value={pct(d.cache.hit_rate * 100)}
                note={
                  d.cache.disabled
                    ? "turned off on the server"
                    : d.cache.saved_usd !== null
                      ? `saved ${usd(d.cache.saved_usd)}`
                      : `${num(d.cache.read_tokens)} tokens reused`
                }
              />
            </div>
            <DayChart d={d} />
            <div className="grid gap-5 sm:grid-cols-2">
              <Breakdown title="By feature" rows={d.per_feature} label={(r) => r.label} empty="Nothing yet." />
              <Breakdown title="By model" rows={d.per_model} label={(r) => r.label} empty="Nothing yet." />
              {scope === "me" ? (
                <Breakdown
                  title="Top chats"
                  rows={d.per_chat}
                  label={(r) => r.title}
                  empty="No chats in this period."
                  onPick={(r) => (r.id && onOpenChat ? () => onOpenChat(r.id as string) : null)}
                />
              ) : (
                <Breakdown title="By person" rows={d.per_user} label={(r) => r.name} empty="Nothing yet." />
              )}
              <section aria-label="Auto mode" className="space-y-2">
                <h3 className="text-sm font-medium text-zinc-200">Auto mode, latest choices</h3>
                {d.routes.length === 0 ? (
                  <p className="text-sm text-zinc-500">
                    No Auto chats yet. Pick Auto in a chat&apos;s thinking menu and Vero chooses Quick, Think or Deep for each
                    message.
                  </p>
                ) : (
                  <ul className="space-y-1 text-xs text-zinc-300">
                    {d.routes.slice(0, 8).map((r, i) => (
                      <li key={`${r.at}-${i}`} className="flex gap-2">
                        <span className="shrink-0 tabular-nums text-zinc-500">
                          {new Date(r.at.endsWith("Z") || r.at.includes("+") ? r.at : `${r.at}Z`).toLocaleTimeString(undefined, {
                            hour: "numeric",
                            minute: "2-digit",
                          })}
                        </span>
                        <span className="min-w-0 truncate">{r.route.replace(/^auto: /, "")}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
            <p className="text-xs text-zinc-500">
              Tokens in {num(t.input_tokens + d.cache.read_tokens + d.cache.write_tokens)}, out {num(t.output_tokens)},
              tool calls {num(t.tool_calls)}. Local models report no cost.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
