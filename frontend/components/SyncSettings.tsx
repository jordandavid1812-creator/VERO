"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, type SyncKind, type SyncOverview, type SyncSource } from "@/lib/api";

const field =
  "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";
const btn = "rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "rounded-lg vero-primary px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";

const KIND_LABEL: Record<SyncKind, string> = { obsidian: "Obsidian", notion: "Notion", drive: "Google Drive" };
const EVERY: Record<number, string> = { 60: "every hour", 360: "every 6 hours", 1440: "once a day" };
const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

function summary(s: SyncSource): string {
  if (!s.last_synced_at) return s.enabled ? "Waiting for the first sync." : "Paused.";
  const when = new Date(s.last_synced_at).toLocaleString();
  if (s.last_status === "error") return `Last sync failed (${when}).`;
  const r = s.last_result ?? {};
  const changed = ["added", "updated", "removed"]
    .filter((k) => r[k])
    .map((k) => `${r[k]} ${k}`)
    .join(", ");
  return `${s.items} item${s.items === 1 ? "" : "s"}, synced ${when}${changed ? ` (${changed})` : ""}.`;
}

/** Read-only copies of Obsidian, Notion and Google Drive folders, each in its own knowledge base. */
export function SyncSources() {
  const [data, setData] = useState<SyncOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [kind, setKind] = useState<SyncKind | "">("");
  const [vault, setVault] = useState("");
  const [folder, setFolder] = useState("");
  const [token, setToken] = useState("");
  const [name, setName] = useState("");
  const [interval, setInterval_] = useState(60);

  const load = useCallback(async () => {
    try {
      setData(await api.syncSources());
    } catch (e) {
      setError(errText(e));
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function act(id: string, fn: () => Promise<unknown>) {
    setBusy(id);
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(null);
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    if (!kind) return;
    await act("new", async () => {
      await api.addSyncSource({
        kind,
        interval_minutes: interval,
        ...(name.trim() ? { name: name.trim() } : {}),
        ...(kind === "obsidian" ? { vault, folder } : {}),
        ...(kind === "drive" ? { folder } : {}),
        ...(kind === "notion" ? { token } : {}),
      });
      setKind("");
      setFolder("");
      setToken("");
      setName("");
    });
  }

  if (!data) return <p className="text-sm text-red-600">{error}</p>;
  const av = data.available;
  const kinds: SyncKind[] = [
    ...(av.obsidian.length ? (["obsidian"] as const) : []),
    ...(av.notion ? (["notion"] as const) : []),
    ...(av.drive ? (["drive"] as const) : []),
  ];

  return (
    <div className="space-y-3 text-sm">
      <p className="text-xs text-zinc-500">
        Keep a read-only copy of your notes in a knowledge base Vero can search. Vero only reads: it never changes,
        moves or deletes anything at the source. Only changed items are copied again.
      </p>
      {error && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}
      {data.sources.length > 0 && (
        <ul className="space-y-2" aria-label="Synced sources">
          {data.sources.map((s) => (
            <li key={s.id} className="glass space-y-1 rounded-lg p-3" aria-label={`${KIND_LABEL[s.kind]}: ${s.name}`}>
              <div className="flex flex-wrap items-center gap-2">
                <strong>{KIND_LABEL[s.kind]}</strong>
                <span>{s.name}</span>
                <span className="text-xs text-zinc-500">{EVERY[s.interval_minutes] ?? `every ${s.interval_minutes} min`}</span>
                {!s.enabled && <span className="rounded bg-zinc-700/60 px-1.5 text-xs">Paused</span>}
              </div>
              <p className={s.last_status === "error" ? "text-xs text-red-500" : "text-xs text-zinc-500"}>{summary(s)}</p>
              {s.last_status === "error" && s.last_error && <p className="text-xs text-red-500">{s.last_error}</p>}
              <div className="flex flex-wrap gap-2 pt-1">
                <button type="button" className={btn} disabled={busy !== null} onClick={() => void act(s.id, () => api.syncNow(s.id))}>
                  {busy === s.id ? "Syncing…" : "Sync now"}
                </button>
                <button
                  type="button"
                  className={btn}
                  disabled={busy !== null}
                  onClick={() => void act(s.id, () => api.editSyncSource(s.id, { enabled: !s.enabled }))}
                >
                  {s.enabled ? "Pause" : "Resume"}
                </button>
                <button
                  type="button"
                  className={btn}
                  disabled={busy !== null}
                  aria-label={`Remove ${s.name}`}
                  onClick={() => {
                    if (confirm(`Remove "${s.name}"? Its copy in Vero is deleted; the originals are not touched.`))
                      void act(s.id, () => api.deleteSyncSource(s.id));
                  }}
                >
                  Remove
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={(e) => void add(e)} className="space-y-2" aria-label="Add a synced source">
        <label className="block space-y-1">
          <span className="text-xs text-zinc-500">Add a source</span>
          <select aria-label="Add a source" className={field} value={kind} onChange={(e) => setKind(e.target.value as SyncKind | "")}>
            <option value="">Choose…</option>
            {kinds.map((k) => (
              <option key={k} value={k}>
                {KIND_LABEL[k]}
              </option>
            ))}
          </select>
        </label>
        {!av.drive && (
          <p className="text-xs text-zinc-500">For Google Drive, connect Google with “Drive (read-only)” ticked above.</p>
        )}
        {kind === "obsidian" && (
          <>
            <label className="block space-y-1">
              <span className="text-xs text-zinc-500">Vault</span>
              <select aria-label="Vault" className={field} value={vault} onChange={(e) => setVault(e.target.value)} required>
                <option value="">Choose…</option>
                {av.obsidian.map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="text-xs text-zinc-500">Folder in the vault (leave empty for all of it)</span>
              <input className={field} value={folder} onChange={(e) => setFolder(e.target.value)} maxLength={500} />
            </label>
          </>
        )}
        {kind === "notion" && (
          <label className="block space-y-1">
            <span className="text-xs text-zinc-500">
              Notion internal integration token (give it “Read content” only, then share the pages you want with it)
            </span>
            <input
              className={field}
              type="password"
              autoComplete="off"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              maxLength={200}
              required
            />
          </label>
        )}
        {kind === "drive" && (
          <label className="block space-y-1">
            <span className="text-xs text-zinc-500">Drive folder id (the last part of the folder&apos;s address)</span>
            <input className={field} value={folder} onChange={(e) => setFolder(e.target.value)} maxLength={100} required />
          </label>
        )}
        {kind && (
          <div className="flex flex-wrap gap-2">
            <label className="min-w-40 flex-1 space-y-1">
              <span className="text-xs text-zinc-500">Name (optional)</span>
              <input className={field} value={name} onChange={(e) => setName(e.target.value)} maxLength={80} />
            </label>
            <label className="space-y-1">
              <span className="text-xs text-zinc-500">Sync</span>
              <select aria-label="Sync how often" className={field} value={interval} onChange={(e) => setInterval_(Number(e.target.value))}>
                {Object.entries(EVERY).map(([m, label]) => (
                  <option key={m} value={m}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}
        {kind && (
          <button type="submit" className={primary} disabled={busy !== null}>
            Add {KIND_LABEL[kind]}
          </button>
        )}
      </form>
    </div>
  );
}
