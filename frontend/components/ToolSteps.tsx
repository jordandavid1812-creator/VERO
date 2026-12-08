"use client";

import { useState } from "react";
import type { PendingApproval, ToolStep } from "@/lib/api";

const LABELS: Record<string, string> = {
  email_search: "Searched your email",
  email_read: "Read an email",
  email_draft: "Saved an email draft",
  email_send: "Send an email",
  calendar_list: "Looked at your calendar",
  calendar_create: "Create a calendar event",
  web_search: "Searched the web",
  web_fetch: "Read a web page",
  calculator: "Calculated",
  notes_list: "Listed notes",
  notes_read: "Read a note",
  notes_create: "Created a note",
  notes_update: "Updated a note",
  notes_delete: "Deleted a note",
  todo_list: "Checked to-dos",
  knowledge_search: "Searched your documents",
  todo_add: "Added a to-do",
  todo_complete: "Completed a to-do",
  todo_delete: "Deleted a to-do",
  files_list: "Listed files",
  files_read: "Read a file",
  files_write: "Wrote a file",
  shell_run: "Ran a command",
  python_run: "Ran Python code",
  memory_propose: "Suggested a memory",
  skill_use: "Read a skill",
  memory_search: "Searched memories",
  memory_forget: "Forget a memory",
  Agent: "Asked a helper",
  research_plan: "Planned the research",
  research_question: "Researched",
  research_report: "Wrote the report",
  artifact_create: "Made an artifact",
  artifact_update: "Updated an artifact",
  artifact_read: "Read an artifact",
  artifact_list: "Listed artifacts",
};

/** One short line that says what the step was about (query, URL, title, path...). */
function subject(step: Pick<ToolStep, "name" | "input">): string {
  const i = step.input ?? {};
  const pick = ["question", "query", "url", "title", "path", "expression", "command", "description", "subagent_type"];
  for (const k of pick) {
    const v = i[k];
    if (typeof v === "string" && v) return v.length > 90 ? v.slice(0, 90) + "…" : v;
  }
  return "";
}

export function toolLabel(name: string): string {
  // Tools from the operator's MCP connections: mcp_<connection>_<tool>.
  if (name.startsWith("mcp_")) {
    const sampling = /^mcp_(.+)__sampling$/.exec(name);
    if (sampling) return `let the connection ${sampling[1].replace(/_/g, " ")} use the AI model (uses your budget)`;
    const res = /^mcp_(.+)__resources_(list|read)$/.exec(name);
    if (res) return `${res[2] === "list" ? "Listed" : "Read"} resources of ${res[1].replace(/_/g, " ")}`;
    return `Connection tool: ${name.slice(4).replace(/_/g, " ")}`;
  }
  return LABELS[name] ?? name.replace(/_/g, " ");
}

function StatusIcon({ status }: { status: ToolStep["status"] }) {
  if (status === "running")
    return (
      <span
        aria-label="running"
        className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-zinc-400 border-t-transparent"
      />
    );
  if (status === "error")
    return (
      <span aria-label="failed" className="text-red-600">
        ✕
      </span>
    );
  return (
    <span aria-label="done" className="text-emerald-600">
      ✓
    </span>
  );
}

function Step({ step, all }: { step: ToolStep; all: ToolStep[] }) {
  const [open, setOpen] = useState(false);
  const children = all.filter((s) => s.parent === step.id);
  const sub = subject(step);
  return (
    <li data-testid="tool-step" data-tool={step.name} data-status={step.status}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-sm text-zinc-600 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-900"
      >
        <StatusIcon status={step.status} />
        <span className="font-medium">{toolLabel(step.name)}</span>
        {sub && <span className="min-w-0 flex-1 truncate text-zinc-500">{sub}</span>}
        <span className="ml-auto text-xs text-zinc-400">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="ml-6 mt-1 space-y-2 border-l border-zinc-200 pl-3 text-xs dark:border-zinc-800">
          <div>
            <div className="mb-0.5 font-medium text-zinc-500">Input</div>
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-zinc-100 p-2 dark:bg-zinc-900">
              {JSON.stringify(step.input, null, 2)}
            </pre>
          </div>
          {step.name === "python_run" && step.output != null && <RunFiles output={step.output} />}
          {step.output != null && (
            <div>
              <div className="mb-0.5 font-medium text-zinc-500">{step.status === "error" ? "Error" : "Result"}</div>
              <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-zinc-100 p-2 dark:bg-zinc-900">
                {step.output}
              </pre>
            </div>
          )}
        </div>
      )}
      {children.length > 0 && (
        <ul className="ml-5 border-l border-zinc-200 pl-2 dark:border-zinc-800">
          {children.map((c) => (
            <Step key={c.id} step={c} all={all} />
          ))}
        </ul>
      )}
    </li>
  );
}

const FILE_LINE = /^- (.+) \(vero-file:([0-9a-f]{32}), (\w+)\)$/;

/** Charts and tables a python_run made: listed by the server after its output. Only lines
 * after the last "Files made by this run:" header count, and only well-formed ids (files
 * are fetched from Vero itself, and only the signed-in user's own). */
export function RunFiles({ output }: { output: string }) {
  const at = output.lastIndexOf("Files made by this run:");
  if (at < 0) return null;
  const files = output
    .slice(at)
    .split("\n")
    .map((l) => FILE_LINE.exec(l.trim()))
    .filter((m): m is RegExpExecArray => m !== null)
    .map((m) => ({ name: m[1], id: m[2], kind: m[3] }));
  if (!files.length) return null;
  return (
    <div className="space-y-2" aria-label="Files from this run">
      {files.map((f) =>
        f.kind === "image" ? (
          <figure key={f.id} className="space-y-1">
            {/* eslint-disable-next-line @next/next/no-img-element -- a same-origin file, not a remote image */}
            <img
              src={`/api/documents/${f.id}/file`}
              alt={f.name}
              className="max-h-96 max-w-full rounded-lg bg-white"
            />
            <figcaption className="text-zinc-500">{f.name}</figcaption>
          </figure>
        ) : (
          <a
            key={f.id}
            href={`/api/documents/${f.id}/file`}
            download={f.name}
            className="block text-blue-400 underline"
          >
            Download {f.name}
          </a>
        ),
      )}
    </div>
  );
}

export default function ToolSteps({
  steps,
  live = false,
  defaultOpen = false,
}: {
  steps: ToolStep[];
  live?: boolean;
  defaultOpen?: boolean;
}) {
  // "Tool steps: Open" in Settings starts long runs unfolded.
  const [expanded, setExpanded] = useState(defaultOpen);
  if (!steps.length) return null;
  const ids = new Set(steps.map((s) => s.id));
  const roots = steps.filter((s) => !s.parent || !ids.has(s.parent));
  const failed = steps.filter((s) => s.status === "error").length;
  // While working, every step is visible. Afterwards, long runs fold into one summary line.
  const folded = !live && steps.length > 3 && !expanded;
  const list = (
    <ul aria-label="Tool steps" className="space-y-0.5">
      {roots.map((s) => (
        <Step key={s.id} step={s} all={steps} />
      ))}
    </ul>
  );
  if (live || steps.length <= 3) return <div className="mb-2">{list}</div>;
  return (
    <div className="mb-2">
      <button
        type="button"
        aria-expanded={!folded}
        onClick={() => setExpanded((e) => !e)}
        className="flex min-h-6 items-center gap-2 rounded-md px-2 py-1 text-sm text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-900"
      >
        <span>{folded ? "▸" : "▾"}</span>
        Used {steps.length} tools{failed ? ` · ${failed} failed` : ""}
      </button>
      {!folded && <div className="ml-2">{list}</div>}
    </div>
  );
}

const RISK_TEXT: Record<string, string> = {
  safe: "Read-only. Nothing will be changed.",
  web: "Contacts a website on the internet.",
  write: "Changes your saved data (notes or to-dos).",
  exec: "Runs a command or writes files. Check the details carefully.",
};

type CardProps = {
  approval: PendingApproval;
  onDecide: (decision: "allow" | "deny", remember: boolean) => Promise<void>;
  // Offered for code: allow this run and let later runs in this chat go without asking.
  onTrust?: () => Promise<void>;
};

const str = (v: unknown) => (typeof v === "string" ? v : "");
const list = (v: unknown) => (Array.isArray(v) ? v.filter((x) => typeof x === "string").join(", ") : "");

function when(v: unknown): string {
  const s = str(v);
  const d = new Date(s);
  return s && !Number.isNaN(d.getTime())
    ? `${d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })} (${s})`
    : s;
}

/** The exact email or event an approval would send or create, written out in full. */
export function ActionPreview({ tool, input }: { tool: string; input: Record<string, unknown> }) {
  const row = (label: string, value: string) =>
    value ? (
      <div className="flex gap-2">
        <dt className="w-16 shrink-0 text-zinc-500">{label}</dt>
        <dd className="min-w-0 break-words">{value}</dd>
      </div>
    ) : null;
  if (tool === "email_send" || tool === "email_draft") {
    return (
      <div data-testid="action-preview" className="mb-2 space-y-1 rounded-xl bg-black/30 p-2.5 text-xs text-zinc-200">
        <dl className="space-y-0.5">
          {row("To", list(input.to))}
          {row("Cc", list(input.cc))}
          {row("Subject", str(input.subject))}
        </dl>
        <p className="whitespace-pre-wrap break-words border-t border-white/10 pt-1.5">{str(input.body)}</p>
      </div>
    );
  }
  if (tool === "python_run") {
    const files = list(input.files);
    return (
      <div data-testid="action-preview" className="mb-2 space-y-1 rounded-xl bg-black/30 p-2.5 text-xs text-zinc-200">
        <p className="text-zinc-400">
          Runs in a sandbox with no internet{files ? <>, with read-only copies of: {files}</> : <>, with no files</>}.
        </p>
        <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words font-mono">{str(input.code)}</pre>
      </div>
    );
  }
  if (tool === "calendar_create") {
    const invites = list(input.attendees);
    return (
      <div data-testid="action-preview" className="mb-2 space-y-1 rounded-xl bg-black/30 p-2.5 text-xs text-zinc-200">
        <dl className="space-y-0.5">
          {row("Event", str(input.title))}
          {row("Starts", when(input.start))}
          {row("Ends", when(input.end))}
          {row("Where", str(input.location))}
          {row("Invites", invites)}
        </dl>
        {str(input.description) && (
          <p className="whitespace-pre-wrap break-words border-t border-white/10 pt-1.5">{str(input.description)}</p>
        )}
        {invites && <p className="text-amber-200">Google will email an invitation to each person invited.</p>}
      </div>
    );
  }
  return null;
}

export function ApprovalCard({ approval, onDecide, onTrust }: CardProps) {
  const [busy, setBusy] = useState(false);
  const domain =
    approval.tool === "web_fetch" && typeof approval.input.url === "string"
      ? (() => {
          try {
            return new URL(approval.input.url).hostname;
          } catch {
            return null;
          }
        })()
      : null;
  async function decide(d: "allow" | "deny", remember = false) {
    setBusy(true);
    try {
      await onDecide(d, remember);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div
      role="group"
      aria-label="Approval needed"
      data-testid="approval-card"
      className="vero-rise mb-2 rounded-2xl border border-amber-400/30 bg-amber-500/10 p-3 text-sm shadow-[0_10px_30px_-15px_rgba(245,158,11,0.5)]"
    >
      <div className="mb-1 font-medium">
        Vero wants to: {toolLabel(approval.tool)}
        {(approval.summary || subject({ name: approval.tool, input: approval.input })) && (
          <span className="font-normal text-zinc-600 dark:text-zinc-400">
            {" "}
            — {approval.summary || subject({ name: approval.tool, input: approval.input })}
          </span>
        )}
      </div>
      <p className="mb-1 text-xs text-zinc-600 dark:text-zinc-400" data-testid="approval-risk">
        {RISK_TEXT[approval.risk ?? "exec"]}
      </p>
      <ActionPreview tool={approval.tool} input={approval.input} />
      <details className="mb-2">
        <summary className="cursor-pointer text-xs text-zinc-500">Show details</summary>
        <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-white/70 p-2 text-xs dark:bg-black/30">
          {JSON.stringify(approval.input, null, 2)}
        </pre>
      </details>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => void decide("allow")}
          className="rounded-lg vero-primary px-3 py-1.5 font-medium text-white disabled:opacity-50"
        >
          Allow once
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void decide("deny")}
          className="rounded-lg border border-zinc-300 px-3 py-1.5 disabled:opacity-50 dark:border-zinc-700"
        >
          Deny
        </button>
        {onTrust && (
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              void onTrust().finally(() => setBusy(false));
            }}
            className="rounded-lg px-3 py-1.5 text-zinc-600 hover:underline disabled:opacity-50 dark:text-zinc-400"
            title="Code still runs in the sandbox, with no internet. You can stop trusting this chat at any time."
          >
            Allow and trust code in this chat
          </button>
        )}
        {/* No standing permission for commands, file writes or forgetting: those always ask. */}
        {approval.risk !== "exec" && !approval.once_only && (
          <button
            type="button"
            disabled={busy}
            onClick={() => void decide("allow", true)}
            className="rounded-lg px-3 py-1.5 text-zinc-600 hover:underline disabled:opacity-50 dark:text-zinc-400"
            title="Adds a rule in Settings; takes effect from your next message"
          >
            {domain ? `Always allow ${domain}` : "Always allow"}
          </button>
        )}
      </div>
    </div>
  );
}
