"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, securityApi, type ConnectionRow, type ToolPolicyRow } from "@/lib/api";
import { toolLabel } from "./ToolSteps";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");
const selectCls =
  "rounded-lg border border-white/10 bg-white/[0.04] px-2 py-1 text-xs text-zinc-200 outline-none focus:border-violet-400/60 disabled:opacity-60";

const ACTION: Record<string, string> = {
  send: "sends",
  delete: "deletes",
  pay: "pays",
  book: "books",
  write: "changes your data",
  run: "runs code",
  read: "reads",
};

/** The approval policy: which tools always ask. The owner may change the others. */
export function ToolPolicy({ isOwner }: { isOwner: boolean }) {
  const [rows, setRows] = useState<ToolPolicyRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => setRows(await securityApi.toolPolicy()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  async function change(tool: string, effect: "ask" | "deny" | "allow" | "default") {
    setError(null);
    try {
      const row = await securityApi.setToolPolicy(tool, effect);
      setRows((rs) => rs?.map((r) => (r.tool === tool ? row : r)) ?? null);
    } catch (e) {
      setError(errText(e));
    }
  }

  if (!rows) return error ? <p className="text-sm text-red-400">{error}</p> : null;
  const locked = rows.filter((r) => r.protected);
  const others = rows.filter((r) => !r.protected);
  return (
    <div className="space-y-3" data-testid="tool-policy">
      <p className="text-xs text-zinc-500">
        Anything that sends, deletes, pays or books always asks you first, in every mode, and is only queued when
        nobody is watching. Nobody can switch that off.
      </p>
      <ul aria-label="Always asks" className="space-y-1">
        {locked.map((r) => (
          <li key={r.tool} className="flex items-center gap-2 text-sm">
            <span className="rounded bg-amber-400/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-200">
              Always asks
            </span>
            <span className="min-w-0 flex-1 truncate" title={r.description}>
              {toolLabel(r.tool)} <span className="text-xs text-zinc-500">({ACTION[r.action] ?? r.action})</span>
            </span>
            {r.effect === "deny" && <span className="text-xs text-red-300">blocked</span>}
            {isOwner && (
              <select
                aria-label={`Policy for ${toolLabel(r.tool)}`}
                value={r.effect === "deny" ? "deny" : "default"}
                onChange={(e) => void change(r.tool, e.target.value as "deny" | "default")}
                className={selectCls}
              >
                <option value="default">Ask</option>
                <option value="deny">Block</option>
              </select>
            )}
          </li>
        ))}
      </ul>
      {isOwner && (
        <details>
          <summary className="cursor-pointer text-sm font-medium">Other tools ({others.length})</summary>
          <p className="mt-1 text-xs text-zinc-500">
            For everyone on this server. &ldquo;Ask&rdquo; and &ldquo;Block&rdquo; win over each person&apos;s mode and
            allow rules; &ldquo;Allow&rdquo; skips the question only where their mode would ask, never over their own
            ask rules, and never for web reads after outside content.
          </p>
          <ul aria-label="Tool policy" className="mt-2 space-y-1">
            {others.map((r) => (
              <li key={r.tool} className="flex items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 truncate" title={r.description}>
                  {toolLabel(r.tool)} <span className="text-xs text-zinc-500">({ACTION[r.action] ?? r.action})</span>
                </span>
                <select
                  aria-label={`Policy for ${toolLabel(r.tool)}`}
                  value={r.effect ?? "default"}
                  onChange={(e) => void change(r.tool, e.target.value as "ask" | "deny" | "allow" | "default")}
                  className={selectCls}
                >
                  <option value="default">Each person&apos;s settings</option>
                  <option value="ask">Ask</option>
                  <option value="allow">Allow</option>
                  <option value="deny">Block</option>
                </select>
              </li>
            ))}
          </ul>
        </details>
      )}
      {error && (
        <p role="alert" className="text-sm text-red-400">
          {error}
        </p>
      )}
    </div>
  );
}

function when(iso: string | null, empty: string): string {
  if (!iso) return empty;
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

/** Every stored credential: what it may do, when it was last used, when it expires. */
export function ConnectionsList() {
  const [rows, setRows] = useState<ConnectionRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const load = useCallback(async () => setRows(await securityApi.connections()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  async function revoke(r: ConnectionRow) {
    setError(null);
    try {
      await securityApi.revoke(r.kind, r.id);
      setConfirm(null);
      await load();
    } catch (e) {
      setError(errText(e));
    }
  }

  if (!rows) return error ? <p className="text-sm text-red-400">{error}</p> : null;
  return (
    <div className="space-y-2" data-testid="connections-list">
      <p className="text-xs text-zinc-500">
        Each service has its own access, limited to what it needs. Access expires and must be connected again;
        revoking stops it at once.
      </p>
      {rows.length === 0 ? (
        <p className="text-sm text-zinc-500">Nothing is connected.</p>
      ) : (
        <ul aria-label="Connections" className="space-y-2">
          {rows.map((r) => {
            const key = `${r.kind}:${r.id}`;
            return (
              <li key={key} className="rounded-xl border border-white/10 bg-white/[0.03] p-3 text-sm">
                <div className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate font-medium">{r.name}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                      r.status === "active" ? "bg-emerald-400/15 text-emerald-200" : "bg-red-400/15 text-red-200"
                    }`}
                  >
                    {r.status === "active" ? "Active" : r.status === "expired" ? "Expired" : "Revoked"}
                  </span>
                </div>
                <ul className="mt-1 list-disc pl-4 text-xs text-zinc-400">
                  {r.scopes.map((s) => (
                    <li key={s}>{s}</li>
                  ))}
                </ul>
                <p className="mt-1 text-xs text-zinc-500">
                  Last used: {when(r.last_used_at, "never")} · Expires: {when(r.expires_at, "never")}
                  {r.owner_only ? " · for everyone on this server" : ""}
                </p>
                {r.status !== "revoked" &&
                  (confirm === key ? (
                    <div className="mt-2 flex items-center gap-2 text-xs">
                      <span className="text-zinc-300">Revoke access now?</span>
                      <button
                        className="rounded-lg bg-red-600 px-2.5 py-1 font-medium text-white"
                        onClick={() => void revoke(r)}
                      >
                        Revoke
                      </button>
                      <button className="text-zinc-400 hover:underline" onClick={() => setConfirm(null)}>
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      className="mt-2 text-xs text-red-300 hover:underline"
                      aria-label={`Revoke ${r.name}`}
                      onClick={() => setConfirm(key)}
                    >
                      Revoke…
                    </button>
                  ))}
              </li>
            );
          })}
        </ul>
      )}
      {error && (
        <p role="alert" className="text-sm text-red-400">
          {error}
        </p>
      )}
    </div>
  );
}
