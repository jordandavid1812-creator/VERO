"use client";

// Watchers: web pages Vero checks on a timer, for any change, a price below a number, or a
// word appearing. Pages are only compared as text; no model reads them, so nothing a page
// says can make Vero act. What they notice is listed here.

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, notifyApi, type WatchEvent, type WatchKind, type Watcher } from "@/lib/api";
import { ChannelPicker } from "./Notifications";
import { errText } from "./KnowledgePanel";

type Props = { onClose: () => void; onChanged?: () => void };

const field =
  "w-full rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 outline-none focus:border-violet-400/60";
const chip = "vero-chip rounded-full px-3 py-1 text-xs text-zinc-200 disabled:opacity-50";
const dangerChip =
  "rounded-full border border-red-400/30 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10 disabled:opacity-50";

const INTERVALS: { m: number; label: string }[] = [
  { m: 15, label: "every 15 minutes" },
  { m: 30, label: "every 30 minutes" },
  { m: 60, label: "every hour" },
  { m: 180, label: "every 3 hours" },
  { m: 360, label: "every 6 hours" },
  { m: 720, label: "every 12 hours" },
  { m: 1440, label: "every day" },
];
const KINDS: { id: WatchKind; label: string }[] = [
  { id: "change", label: "Any change" },
  { id: "price", label: "Price below" },
  { id: "keyword", label: "A word appears" },
];
const EVENT_LABEL: Record<WatchEvent["kind"], string> = {
  changed: "Changed",
  price: "Price drop",
  keyword: "Word found",
  paused: "Paused",
};

function when(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}
const every = (m: number) => INTERVALS.find((i) => i.m === m)?.label ?? `every ${m} minutes`;

function WatcherCard({ w, busy, act }: { w: Watcher; busy: boolean; act: (fn: () => Promise<unknown>) => Promise<boolean> }) {
  const what =
    w.kind === "price"
      ? `Price below ${w.threshold?.toLocaleString()}${w.near ? ` near “${w.near}”` : ""}${w.last_value ? ` · now ${Number(w.last_value).toLocaleString()}` : ""}`
      : w.kind === "keyword"
        ? `Looking for “${w.keyword}”${w.last_value === "found" ? " · found" : ""}`
        : "Any change";
  return (
    <li className="space-y-1.5 rounded-2xl border border-white/10 bg-white/[0.03] p-3" aria-label={w.name}>
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-sm font-medium text-white">{w.name}</span>
        {!w.enabled && <span className="rounded-full bg-white/10 px-2 text-xs text-zinc-400">Paused</span>}
        {w.unseen > 0 && (
          <span className="rounded-full bg-amber-400 px-1.5 text-xs font-semibold text-amber-950">{w.unseen} new</span>
        )}
      </div>
      <p className="truncate text-xs text-zinc-400">{w.url}</p>
      <p className="text-xs text-zinc-400">
        {what} · {every(w.interval_minutes)}
      </p>
      <p className="text-xs text-zinc-500">
        {w.last_checked_at ? `Checked ${when(w.last_checked_at)}` : "Not checked yet"}
        {w.next_check_at && ` · next ${when(w.next_check_at)}`}
      </p>
      {w.last_status === "error" && w.last_error && <p className="text-xs text-red-300">{w.last_error}</p>}
      <div className="flex flex-wrap gap-2 pt-1">
        <button type="button" disabled={busy} onClick={() => void act(() => api.checkWatcher(w.id))} className={chip}>
          Check now
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void act(() => api.editWatcher(w.id, { enabled: !w.enabled }))}
          className={chip}
        >
          {w.enabled ? "Pause" : "Resume"}
        </button>
        <label className="sr-only" htmlFor={`every-${w.id}`}>
          How often
        </label>
        <select
          id={`every-${w.id}`}
          value={w.interval_minutes}
          disabled={busy}
          onChange={(e) => void act(() => api.editWatcher(w.id, { interval_minutes: Number(e.target.value) }))}
          className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-1 text-xs text-zinc-200"
        >
          {INTERVALS.map((i) => (
            <option key={i.m} value={i.m}>
              {i.label}
            </option>
          ))}
        </select>
        <ChannelPicker
          name={w.name}
          channels={w.notify_channels}
          disabled={busy}
          onPick={(ch) => void act(() => notifyApi.setChannels("watcher", w.id, ch))}
        />
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            if (confirm(`Stop watching "${w.name}"?`)) void act(() => api.deleteWatcher(w.id));
          }}
          className={dangerChip}
        >
          Delete
        </button>
      </div>
    </li>
  );
}

export default function WatchersPanel({ onClose, onChanged }: Props) {
  const [list, setList] = useState<Watcher[] | null>(null);
  const [events, setEvents] = useState<WatchEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [url, setUrl] = useState("");
  const [kind, setKind] = useState<WatchKind>("change");
  const [threshold, setThreshold] = useState("");
  const [near, setNear] = useState("");
  const [keyword, setKeyword] = useState("");
  const [pollMinutes, setPollMinutes] = useState(60);

  const load = useCallback(async () => {
    try {
      const [w, e] = await Promise.all([api.watchers(), api.watchEvents()]);
      setList(w);
      setEvents(e);
    } catch (e) {
      setError(errText(e));
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const act = useCallback(
    async (fn: () => Promise<unknown>): Promise<boolean> => {
      setBusy(true);
      setError(null);
      try {
        await fn();
        await load();
        onChanged?.();
        return true;
      } catch (e) {
        setError(errText(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [load, onChanged],
  );

  async function add(e: FormEvent) {
    e.preventDefault();
    const body = {
      url: url.trim(),
      kind,
      interval_minutes: pollMinutes,
      threshold: kind === "price" ? Number(threshold) : null,
      near: kind === "price" ? near : null,
      keyword: kind === "keyword" ? keyword : null,
    };
    if (await act(() => api.createWatcher(body))) {
      setUrl("");
      setThreshold("");
      setNear("");
      setKeyword("");
    }
  }

  const unseen = events.filter((e) => !e.seen).length;

  return (
    <div
      className="fixed inset-0 z-40 vero-backdrop flex items-end justify-center sm:items-center"
      role="dialog"
      aria-label="Watchers"
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <div className="max-h-[92%] w-full max-w-2xl space-y-4 overflow-y-auto rounded-t-3xl p-5 vero-sheet sm:rounded-3xl">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold text-white">Watchers</h2>
            <p className="text-sm text-zinc-400">
              Vero checks these pages for you and tells you here when something changes. Pages are only compared as
              text: nothing on them can make Vero do anything.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close watchers"
            className="rounded-xl p-2 text-zinc-400 hover:bg-white/5 hover:text-white"
          >
            ✕
          </button>
        </div>

        {error && (
          <p role="alert" className="rounded-xl border border-red-400/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
            {error}
          </p>
        )}

        {events.length > 0 && (
          <section aria-label="What your watchers noticed" className="space-y-2">
            <div className="flex items-center gap-2">
              <h3 className="flex-1 text-sm font-semibold text-amber-200">
                Noticed{unseen > 0 ? ` (${unseen} new)` : ""}
              </h3>
              {unseen > 0 && (
                <button type="button" disabled={busy} onClick={() => void act(() => api.markWatchEventsSeen())} className={chip}>
                  Mark all as read
                </button>
              )}
            </div>
            <ul className="space-y-2">
              {events.slice(0, 20).map((e) => (
                <li
                  key={e.id}
                  className={`space-y-1 rounded-xl border p-2.5 text-xs ${e.seen ? "border-white/5 bg-white/[0.02]" : "border-amber-400/30 bg-amber-500/[0.06]"}`}
                >
                  <div className="flex flex-wrap gap-x-2 text-zinc-400">
                    <span className={e.kind === "paused" ? "font-medium text-red-300" : "font-medium text-amber-100"}>
                      {EVENT_LABEL[e.kind]}
                    </span>
                    <span className="text-zinc-200">{e.watcher_name}</span>
                    <span>· {when(e.created_at)}</span>
                  </div>
                  <p className="whitespace-pre-wrap break-words text-zinc-300">{e.summary}</p>
                </li>
              ))}
            </ul>
          </section>
        )}

        <form onSubmit={add} className="space-y-2" aria-label="New watcher">
          <h3 className="text-sm font-medium text-zinc-200">Watch a page</h3>
          <label className="block text-xs text-zinc-400">
            Page address
            <input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              type="url"
              required
              placeholder="https://"
              className={field}
            />
          </label>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="block text-xs text-zinc-400">
              Tell me about
              <select value={kind} onChange={(e) => setKind(e.target.value as WatchKind)} className={field}>
                {KINDS.map((k) => (
                  <option key={k.id} value={k.id}>
                    {k.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-xs text-zinc-400">
              Check
              <select value={pollMinutes} onChange={(e) => setPollMinutes(Number(e.target.value))} className={field}>
                {INTERVALS.map((i) => (
                  <option key={i.m} value={i.m}>
                    {i.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {kind === "price" && (
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="block text-xs text-zinc-400">
                Below
                <input
                  value={threshold}
                  onChange={(e) => setThreshold(e.target.value)}
                  type="number"
                  min="0"
                  step="any"
                  required
                  className={field}
                />
              </label>
              <label className="block text-xs text-zinc-400">
                Near the words (optional)
                <input value={near} onChange={(e) => setNear(e.target.value)} maxLength={200} placeholder="e.g. Our price" className={field} />
              </label>
            </div>
          )}
          {kind === "keyword" && (
            <label className="block text-xs text-zinc-400">
              Word or phrase
              <input value={keyword} onChange={(e) => setKeyword(e.target.value)} maxLength={200} required className={field} />
            </label>
          )}
          <button type="submit" disabled={busy || !url.trim()} className="vero-primary whitespace-nowrap rounded-full px-4 py-1.5 text-sm disabled:opacity-50">
            Add watcher
          </button>
        </form>

        <section aria-label="Your watchers" className="space-y-2">
          {list === null ? (
            <div className="shimmer h-16 rounded-2xl" />
          ) : list.length === 0 ? (
            <p className="text-sm text-zinc-500">No watchers yet.</p>
          ) : (
            <ul className="space-y-2">
              {list.map((w) => (
                <WatcherCard key={w.id} w={w} busy={busy} act={act} />
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
