"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type Skill, type SkillInput, type SkillList } from "@/lib/api";
import { errText } from "./KnowledgePanel";

const btn = "min-h-6 rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "min-h-6 rounded-lg vero-primary px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";
const field =
  "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";

const EMPTY: SkillInput = { name: "", description: "", instructions: "" };

/** Turn "Weekly Report!" into "weekly-report" as the user types a name. */
function slug(v: string): string {
  return v
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+/, "")
    .slice(0, 40);
}

function SkillForm({
  initial,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  initial: SkillInput;
  submitLabel: string;
  onSubmit: (v: SkillInput) => Promise<void>;
  onCancel?: () => void;
}) {
  const [v, setV] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = v.name && v.description.trim() && v.instructions.trim();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit({ ...v, name: v.name.replace(/-+$/, "") });
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-2" aria-label={submitLabel}>
      <label className="block text-xs text-zinc-500">
        Name (you type <code>/name</code> to use it)
        <input
          className={field}
          aria-label="Skill name"
          placeholder="weekly-report"
          value={v.name}
          maxLength={40}
          onChange={(e) => setV({ ...v, name: slug(e.target.value) })}
        />
      </label>
      <label className="block text-xs text-zinc-500">
        When to use it
        <input
          className={field}
          aria-label="Skill description"
          placeholder="Turn my notes into the weekly status report"
          value={v.description}
          maxLength={300}
          onChange={(e) => setV({ ...v, description: e.target.value })}
        />
      </label>
      <label className="block text-xs text-zinc-500">
        Instructions
        <textarea
          className={`${field} font-mono`}
          aria-label="Skill instructions"
          placeholder={"Use three headings: Done, Next, Blocked.\nKeep each point to one line."}
          rows={6}
          value={v.instructions}
          maxLength={20000}
          onChange={(e) => setV({ ...v, instructions: e.target.value })}
        />
      </label>
      {error && (
        <p role="alert" className="text-xs text-red-600">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <button className={primary} disabled={busy || !ready}>
          {submitLabel}
        </button>
        {onCancel && (
          <button type="button" className={btn} onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}

function SkillRow({ skill, onChanged }: { skill: Skill; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mine = skill.source === "mine" && skill.id;

  async function run(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      onChanged();
    } catch (e) {
      setError(errText(e));
    }
  }

  if (editing && mine)
    return (
      <li className="py-3" data-testid="skill">
        <SkillForm
          initial={{ name: skill.name, description: skill.description, instructions: skill.instructions }}
          submitLabel="Save skill"
          onCancel={() => setEditing(false)}
          onSubmit={async (v) => {
            await api.updateSkill(skill.id!, v);
            setEditing(false);
            onChanged();
          }}
        />
      </li>
    );

  return (
    <li className="py-3" data-testid="skill" data-name={skill.name}>
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <code className="text-sm font-medium">/{skill.name}</code>
            {skill.source === "server" && (
              <span className="vero-chip rounded-full px-2 py-0.5 text-[11px] text-zinc-400">Shared by the server</span>
            )}
            {skill.source === "connection" && (
              <span className="vero-chip rounded-full px-2 py-0.5 text-[11px] text-zinc-400">
                From {skill.connection}
              </span>
            )}
            {!skill.enabled && (
              <span className="rounded-full bg-zinc-800 px-2 py-0.5 text-[11px] text-zinc-400">Off</span>
            )}
          </div>
          <p className="mt-0.5 text-sm text-zinc-400">{skill.description}</p>
          {skill.source === "connection" ? (
            <p className="mt-1 text-xs text-zinc-500" data-testid="prompt-usage">
              {(skill.arguments ?? []).length === 0
                ? `Type /${skill.name}`
                : (skill.arguments ?? []).length === 1
                  ? `Type /${skill.name} followed by the ${skill.arguments![0].name}`
                  : `Type /${skill.name} ${skill.arguments!.map((a) => `${a.name}=…`).join(" ")}` +
                    (skill.arguments!.some((a) => !a.required)
                      ? ` (optional: ${skill.arguments!.filter((a) => !a.required).map((a) => a.name).join(", ")})`
                      : "")}
            </p>
          ) : (
          <button
            type="button"
            className="mt-1 text-xs text-zinc-500 hover:underline"
            aria-expanded={open}
            onClick={() => setOpen((o) => !o)}
          >
            {open ? "Hide instructions" : "Show instructions"}
          </button>
          )}
          {open && skill.source !== "connection" && (
            <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-black/20 p-2 text-xs">
              {skill.instructions}
            </pre>
          )}
        </div>
        {(skill.source === "server" || skill.source === "connection") && (
          <label className="flex shrink-0 items-center gap-1 text-xs">
            <input
              type="checkbox"
              checked={skill.enabled}
              aria-label={`Use shared skill ${skill.name}`}
              onChange={(e) => void run(() => api.toggleSharedSkill(skill.name, e.target.checked))}
            />
            On
          </label>
        )}
        {mine && (
          <div className="flex shrink-0 flex-col items-end gap-1">
            <label className="flex items-center gap-1 text-xs">
              <input
                type="checkbox"
                checked={skill.enabled}
                aria-label={`Use skill ${skill.name}`}
                onChange={(e) => void run(() => api.updateSkill(skill.id!, { enabled: e.target.checked }))}
              />
              On
            </label>
            <div className="flex gap-1">
              <button
                type="button"
                className="min-h-6 px-1 text-sm text-zinc-400"
                aria-label={`Edit skill ${skill.name}`}
                onClick={() => setEditing(true)}
              >
                Edit
              </button>
              <button
                type="button"
                className="min-h-6 px-1 text-sm text-red-500"
                aria-label={`Delete skill ${skill.name}`}
                onClick={() => {
                  if (window.confirm(`Delete the skill /${skill.name}?`)) void run(() => api.deleteSkill(skill.id!));
                }}
              >
                Delete
              </button>
            </div>
          </div>
        )}
      </div>
      {error && (
        <p role="alert" className="mt-1 text-xs text-red-600">
          {error}
        </p>
      )}
    </li>
  );
}

type Props = { onClose: () => void; onChanged?: () => void };

export default function SkillsPanel({ onClose, onChanged }: Props) {
  const [data, setData] = useState<SkillList | null>(null);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => setData(await api.skills()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  const changed = () => {
    void load().catch((e) => setError(errText(e)));
    onChanged?.();
  };
  const mine = data?.items.filter((s) => s.source === "mine") ?? [];
  const shared = data?.items.filter((s) => s.source === "server") ?? [];
  const prompts = data?.items.filter((s) => s.source === "connection") ?? [];

  return (
    <div
      className="fixed inset-0 z-40 vero-backdrop flex items-end justify-center sm:items-center"
      role="dialog"
      aria-label="Skills"
    >
      <div className="max-h-[90%] w-full max-w-lg space-y-4 overflow-y-auto rounded-t-3xl p-5 vero-sheet sm:rounded-3xl">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold">Skills</h2>
          <button onClick={onClose} aria-label="Close skills" className="px-2 text-zinc-500">
            ✕
          </button>
        </div>
        <p className="text-sm text-zinc-500">
          Saved instructions for things you ask often. Start a message with <code>/name</code> to use one, or let Vero
          pick it up when a request fits. Vero sees only the names and descriptions until it needs a skill. Only you
          can create or change your skills.
        </p>
        {error && (
          <p role="alert" className="text-sm text-red-600">
            {error}
          </p>
        )}
        {data && !data.available ? (
          <p className="text-sm text-zinc-500">Skills are turned off on this server.</p>
        ) : data ? (
          <>
            {adding ? (
              <div className="rounded-xl vero-card p-3">
                <SkillForm
                  initial={EMPTY}
                  submitLabel="Create skill"
                  onCancel={() => setAdding(false)}
                  onSubmit={async (v) => {
                    await api.createSkill(v);
                    setAdding(false);
                    changed();
                  }}
                />
              </div>
            ) : (
              <button
                type="button"
                className={primary}
                disabled={mine.length >= data.max_items}
                onClick={() => setAdding(true)}
              >
                New skill
              </button>
            )}
            <section aria-label="Your skills">
              <h3 className="text-sm font-medium">
                Yours ({mine.length} of {data.max_items})
              </h3>
              {mine.length === 0 ? (
                <p className="py-2 text-sm text-zinc-500">No skills yet.</p>
              ) : (
                <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                  {mine.map((s) => (
                    <SkillRow key={`${s.id}:${s.updated_at}`} skill={s} onChanged={changed} />
                  ))}
                </ul>
              )}
            </section>
            {shared.length > 0 && (
              <section aria-label="Shared skills">
                <h3 className="text-sm font-medium">Shared by the server</h3>
                <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                  {shared.map((s) => (
                    <SkillRow key={s.name} skill={s} onChanged={changed} />
                  ))}
                </ul>
              </section>
            )}
            {prompts.length > 0 && (
              <section aria-label="Prompts from connections">
                <h3 className="text-sm font-medium">From connections</h3>
                <p className="text-xs text-zinc-500">
                  Prompts offered by connected services and approved by the owner. Their text comes from the service.
                </p>
                <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                  {prompts.map((s) => (
                    <SkillRow key={s.name} skill={s} onChanged={changed} />
                  ))}
                </ul>
              </section>
            )}
          </>
        ) : null}
      </div>
    </div>
  );
}
