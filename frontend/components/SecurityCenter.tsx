"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, securityApi, type ToolPolicyRow } from "@/lib/api";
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
