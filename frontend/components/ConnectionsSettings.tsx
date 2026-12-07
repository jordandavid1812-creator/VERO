"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type HooksStatus, type McpOverview, type McpServer, type McpTool } from "@/lib/api";

const btn = "rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "rounded-lg vero-primary px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";
const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

const STATUS: Record<McpServer["status"], { text: string; cls: string }> = {
  ready: { text: "Connected", cls: "bg-emerald-500/15 text-emerald-300" },
  connecting: { text: "Connecting…", cls: "bg-sky-500/15 text-sky-300" },
  sign_in: { text: "Needs sign-in", cls: "bg-amber-400/15 text-amber-200" },
  error: { text: "Not connected", cls: "bg-red-500/15 text-red-300" },
  off: { text: "Off", cls: "bg-zinc-500/15 text-zinc-400" },
};

const STATE: Record<McpTool["state"], { text: string; cls: string }> = {
  approved: { text: "Approved", cls: "bg-emerald-500/15 text-emerald-300" },
  new: { text: "Needs review", cls: "bg-amber-400/15 text-amber-200" },
  changed: { text: "Changed since approval", cls: "bg-red-500/15 text-red-300" },
};

// Resources are offered as two built-in tools per connection.
const TOOL_NAMES: Record<string, string> = {
  "@resources/list": "List resources",
  "@resources/read": "Read a resource",
};

const RISK: Record<string, string> = {
  safe: "reads only",
  web: "reaches the internet",
  write: "changes data",
  exec: "runs actions (asks every time)",
};

function label(tool: McpTool) {
  if (tool.kind === "prompt") return `/${tool.tool}`;
  return TOOL_NAMES[tool.name] ?? tool.name;
}

function Tool({ server, tool, onChanged }: { server: string; tool: McpTool; onChanged: (o: McpOverview) => void }) {
  const [open, setOpen] = useState(tool.state !== "approved");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      onChanged(await api.approveMcpTool(server, tool.name, approve));
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="py-2" data-testid="mcp-tool" data-name={tool.name} data-state={tool.state}>
      <div className="flex flex-wrap items-center gap-2">
        <code className="text-sm">{label(tool)}</code>
        <span className={`rounded-full px-2 py-0.5 text-[11px] ${STATE[tool.state].cls}`}>{STATE[tool.state].text}</span>
        <span className="text-[11px] text-zinc-500">
          {tool.kind === "prompt" ? "started only by a person" : (RISK[tool.risk] ?? tool.risk)}
        </span>
      </div>
      <button
        type="button"
        className="mt-1 text-xs text-zinc-500 hover:underline"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        {open ? "Hide details" : "Show details"}
      </button>
      {open && (
        <div className="mt-1 space-y-1">
          <p className="whitespace-pre-wrap text-sm text-zinc-300">{tool.description || "(no description)"}</p>
          <p className="text-[11px] text-zinc-500">{tool.kind === "prompt" ? "Arguments" : "Input"}</p>
          <pre className="max-h-40 overflow-auto rounded-lg bg-black/25 p-2 text-[11px] text-zinc-400">
            {JSON.stringify(tool.input_schema.properties ?? {}, null, 2)}
          </pre>
          {tool.output_schema && (
            <>
              <p className="text-[11px] text-zinc-500">
                Output format (results that don&apos;t match it are refused)
              </p>
              <pre className="max-h-40 overflow-auto rounded-lg bg-black/25 p-2 text-[11px] text-zinc-400">
                {JSON.stringify(tool.output_schema, null, 2)}
              </pre>
            </>
          )}
        </div>
      )}
      {tool.state === "changed" && (
        <p className="mt-1 text-xs text-red-300">
          The connection changed this tool after you approved it, so it is switched off. Read the description again
          before approving.
        </p>
      )}
      <div className="mt-1 flex gap-2">
        {tool.state !== "approved" ? (
          <button
            type="button"
            className={primary}
            disabled={busy}
            aria-label={`Approve ${server} ${tool.kind} ${label(tool)}`}
            onClick={() => void decide(true)}
          >
            Approve
          </button>
        ) : (
          <button
            type="button"
            className={btn}
            disabled={busy}
            aria-label={`Turn off ${server} ${tool.kind} ${label(tool)}`}
            onClick={() => void decide(false)}
          >
            Turn off
          </button>
        )}
      </div>
      {error && (
        <p role="alert" className="text-xs text-red-500">
          {error}
        </p>
      )}
    </li>
  );
}

/** The owner's review of MCP connections. Connections are added only in the server's mcp.json. */
export function Connections() {
  const [data, setData] = useState<McpOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => setData(await api.mcp()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  // Status changes (connecting, waiting for sign-in) arrive on their own: poll while
  // something is in progress.
  const busy = data?.servers.some((s) => s.status === "connecting" || s.status === "sign_in");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => void load().catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [busy, load]);

  async function act(fn: () => Promise<unknown>, after = 800) {
    setError(null);
    try {
      await fn();
      setTimeout(() => void load().catch(() => {}), after);
    } catch (e) {
      setError(errText(e));
    }
  }

  return (
    <div className="space-y-3" data-testid="connections">
      <p className="text-sm text-zinc-500">
        Tools from other programs and services (MCP). Only the server operator adds connections, in{" "}
        <code className="break-all text-xs">{data?.config_path ?? "mcp.json"}</code>. Each tool stays off until you
        approve it, and is switched off again if the connection changes it. Their results are treated as outside
        content.
      </p>
      {error && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}
      {data?.error && (
        <p role="alert" className="rounded-lg bg-red-500/10 p-2 text-sm text-red-300">
          The connections file can&apos;t be used, so no connection was started: {data.error}
        </p>
      )}
      <button
        type="button"
        className={`${btn} text-xs`}
        onClick={() => void act(() => api.reloadExtensions(), 300)}
        title="Read mcp.json and hooks.json again (changes are also picked up on their own within seconds)"
      >
        Reload files
      </button>
      {data && data.servers.length === 0 && !data.error && (
        <p className="text-sm text-zinc-500">No connections are configured.</p>
      )}
      {data?.servers.map((s) => (
        <div key={s.name} className="rounded-xl vero-card p-3" data-testid="mcp-server" data-name={s.name}>
          <div className="flex flex-wrap items-center gap-2">
            <strong className="text-sm">{s.name}</strong>
            <span className={`rounded-full px-2 py-0.5 text-[11px] ${STATUS[s.status].cls}`} data-testid="mcp-status">
              {STATUS[s.status].text}
            </span>
            <span className="text-[11px] text-zinc-500">
              {s.transport === "program" ? (s.sandboxed ? "Local program, runs in Docker" : "Local program") : "Remote server"}{" "}
              · {s.users === "all" ? "everyone" : "owner and admins"}
            </span>
            <button
              type="button"
              className={`${btn} ml-auto py-1 text-xs`}
              aria-label={`Reconnect ${s.name}`}
              onClick={() => void act(() => api.reconnectMcp(s.name))}
            >
              Reconnect
            </button>
          </div>
          {s.status === "sign_in" && s.sign_in_url && (
            <div className="mt-2 rounded-lg bg-amber-400/10 p-2 text-sm text-amber-100" data-testid="mcp-sign-in">
              <p>
                {s.name} asks you to sign in. A new tab opens the service&apos;s own sign-in page; afterwards it sends
                you back here.
              </p>
              <a
                href={s.sign_in_url}
                target="_blank"
                rel="noopener noreferrer"
                className={`${primary} mt-2 inline-block`}
              >
                Sign in to {s.name}
              </a>
            </div>
          )}
          {s.auth === "oauth" && s.signed_in && s.status !== "sign_in" && (
            <button
              type="button"
              className="mt-1 text-xs text-zinc-400 hover:underline"
              aria-label={`Sign out of ${s.name}`}
              onClick={() => {
                if (window.confirm(`Sign out of ${s.name}? Vero forgets its saved sign-in.`))
                  void act(() => api.signOutMcp(s.name), 1500);
              }}
            >
              Sign out
            </button>
          )}
          {s.error && <p className="mt-1 text-xs text-red-300">{s.error}</p>}
          {s.sampling && (
            <p className="mt-1 text-xs text-zinc-400" data-testid="mcp-sampling">
              Can ask the AI model to write text, only while one of its tools runs in a chat (
              {s.sampling.mode === "ask" ? "the person in that chat approves each request" : "without asking"}
              ). Up to {s.sampling.per_hour} per hour and ${s.sampling.max_usd_per_day.toFixed(2)} a day; used{" "}
              {s.sampling.used_this_hour} this hour, ${s.sampling.spent_today.toFixed(2)} today.
            </p>
          )}
          {s.tools.some((t) => t.kind === "tool") && (
            <ul className="mt-2 divide-y divide-zinc-800">
              {s.tools
                .filter((t) => t.kind === "tool")
                .map((t) => (
                  <Tool key={`${t.name}:${t.state}`} server={s.name} tool={t} onChanged={setData} />
                ))}
            </ul>
          )}
          {s.tools.some((t) => t.kind === "prompt") && (
            <>
              <p className="mt-2 text-xs font-medium text-zinc-300">Prompts (type / in a chat to use one)</p>
              <ul className="divide-y divide-zinc-800" data-testid="mcp-prompts">
                {s.tools
                  .filter((t) => t.kind === "prompt")
                  .map((t) => (
                    <Tool key={`${t.name}:${t.state}`} server={s.name} tool={t} onChanged={setData} />
                  ))}
              </ul>
            </>
          )}
          {s.skipped.length > 0 && (
            <details className="mt-1 text-xs text-zinc-500">
              <summary>{s.skipped.length} tool(s) not offered</summary>
              <ul className="list-disc pl-5">
                {s.skipped.map((x) => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            </details>
          )}
        </div>
      ))}
    </div>
  );
}

/** Read-only view of the operator's hooks.json. */
export function Hooks() {
  const [data, setData] = useState<HooksStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api
      .hooks()
      .then(setData)
      .catch((e) => setError(errText(e)));
  }, []);
  const total = data ? Object.values(data.rules).reduce((n, r) => n + r.length, 0) : 0;
  return (
    <div className="space-y-2" data-testid="hooks">
      <p className="text-sm text-zinc-500">
        Rules the server operator sets in <code className="break-all text-xs">{data?.path ?? "hooks.json"}</code>. They
        can only refuse, pause or clean up; they can never allow something your settings don&apos;t.
      </p>
      {error && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}
      {data?.error && (
        <p role="alert" className="rounded-lg bg-red-500/10 p-2 text-sm text-red-300">
          The hooks file can&apos;t be used, so every tool call is refused until it is fixed: {data.error}
        </p>
      )}
      {data && !data.error && !data.loaded && <p className="text-sm text-zinc-500">No hooks are configured.</p>}
      {data?.loaded && (
        <details>
          <summary className="cursor-pointer text-sm">
            {total} rule{total === 1 ? "" : "s"} active
          </summary>
          <pre className="mt-1 max-h-60 overflow-auto rounded-lg bg-black/25 p-2 text-[11px] text-zinc-400">
            {JSON.stringify(data.rules, null, 2)}
          </pre>
        </details>
      )}
    </div>
  );
}
