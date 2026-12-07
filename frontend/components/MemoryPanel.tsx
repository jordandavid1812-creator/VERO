"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type Memory, type MemoryList } from "@/lib/api";
import { errText } from "./KnowledgePanel";

const btn = "min-h-6 rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "min-h-6 rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";
const field =
  "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";

const FLAG_TEXT =
  "Suggested after Vero read a web page or document. Save it only if it's something you actually told Vero.";

/** A suggestion from Vero, waiting for the user's decision: Save, Edit, or Don't save. */
export function MemorySuggestion({ memory, onDone }: { memory: Memory; onDone: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(memory.content);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onDone();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      role="group"
      aria-label="Memory suggestion"
      data-testid="memory-suggestion"
      className={`rounded-xl border p-3 text-sm ${
        memory.flagged
          ? "border-amber-400 bg-amber-50 dark:border-amber-700 dark:bg-amber-950/40"
          : "border-zinc-300 bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-800/50"
      }`}
    >
      <div className="mb-1 text-xs font-medium text-zinc-600 dark:text-zinc-400">Vero suggests remembering</div>
      {memory.flagged && (
        <p className="mb-1 text-xs text-amber-800 dark:text-amber-300" data-testid="memory-flag">
          ⚠ {FLAG_TEXT}
        </p>
      )}
      {editing ? (
        <textarea
          className={field}
          aria-label="Edit memory"
          value={text}
          maxLength={500}
          rows={2}
          onChange={(e) => setText(e.target.value)}
        />
      ) : (
        <p className="whitespace-pre-wrap">{memory.content}</p>
      )}
      {error && (
        <p role="alert" className="mt-1 text-xs text-red-600">
          {error}
        </p>
      )}
      <div className="mt-2 flex flex-wrap gap-2">
        <button
          type="button"
          className={primary}
          disabled={busy || !text.trim()}
          onClick={() => void act(() => api.approveMemory(memory.id, editing ? text : undefined))}
        >
          Save
        </button>
        {!editing && (
          <button type="button" className={btn} disabled={busy} onClick={() => setEditing(true)}>
            Edit
          </button>
        )}
        <button
          type="button"
          className={btn}
          disabled={busy}
          onClick={() => void act(() => api.rejectMemory(memory.id))}
        >
          Don&apos;t save
        </button>
      </div>
    </div>
  );
}

function SavedMemory({ memory, onChanged }: { memory: Memory; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(memory.content);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setError(null);
    try {
      await api.editMemory(memory.id, text);
      setEditing(false);
      onChanged();
    } catch (e) {
      setError(errText(e));
    }
  }

  return (
    <li className="py-2" data-testid="memory">
      {editing ? (
        <div className="space-y-2">
          <textarea
            className={field}
            aria-label="Edit memory"
            value={text}
            maxLength={500}
            rows={2}
            onChange={(e) => setText(e.target.value)}
          />
          <div className="flex gap-2">
            <button type="button" className={primary} disabled={!text.trim()} onClick={() => void save()}>
              Save
            </button>
            <button
              type="button"
              className={btn}
              onClick={() => {
                setText(memory.content);
                setEditing(false);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="flex items-start gap-2">
          <p className="min-w-0 flex-1 whitespace-pre-wrap text-sm">{memory.content}</p>
          <button
            type="button"
            className="min-h-6 px-1 text-sm text-zinc-600 dark:text-zinc-400"
            aria-label={`Edit memory: ${memory.content}`}
            onClick={() => setEditing(true)}
          >
            Edit
          </button>
          <button
            type="button"
            className="min-h-6 px-1 text-sm text-red-600"
            aria-label={`Delete memory: ${memory.content}`}
            onClick={async () => {
              try {
                await api.deleteMemory(memory.id);
              } catch (e) {
                setError(errText(e));
              }
              onChanged();
            }}
          >
            Delete
          </button>
        </div>
      )}
      {error && (
        <p role="alert" className="mt-1 text-xs text-red-600">
          {error}
        </p>
      )}
    </li>
  );
}

type Props = { onClose: () => void; onChanged?: () => void };

export default function MemoryPanel({ onClose, onChanged }: Props) {
  const [data, setData] = useState<MemoryList | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => setData(await api.memories()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  const changed = () => {
    void load().catch((e) => setError(errText(e)));
    onChanged?.();
  };

  async function add(e: FormEvent) {
    e.preventDefault();
    if (!text.trim()) return;
    setError(null);
    try {
      await api.addMemory(text);
      setText("");
      changed();
    } catch (err) {
      setError(errText(err));
    }
  }

  const pending = data?.items.filter((m) => m.status === "pending") ?? [];
  const saved = data?.items.filter((m) => m.status === "active") ?? [];

  return (
    <div
      className="fixed inset-0 z-40 flex items-end justify-center bg-black/40 sm:items-center"
      role="dialog"
      aria-label="Memory"
    >
      <div className="max-h-[90%] w-full max-w-lg space-y-4 overflow-y-auto rounded-t-2xl bg-white p-5 dark:bg-zinc-900 sm:rounded-2xl">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold">Memory</h2>
          <button onClick={onClose} aria-label="Close memory" className="px-2 text-zinc-500">
            ✕
          </button>
        </div>
        <p className="text-sm text-zinc-500">
          Things Vero remembers about you in every chat. Vero can only suggest a memory; nothing is saved until you
          approve it. Don&apos;t store passwords or other secrets here.
        </p>
        {error && (
          <p role="alert" className="text-sm text-red-600">
            {error}
          </p>
        )}
        {data && !data.available ? (
          <p className="text-sm text-zinc-500">Memory is turned off on this server.</p>
        ) : data ? (
          <>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={data.enabled}
                onChange={async (e) => {
                  const enabled = e.target.checked;
                  setData((d) => (d ? { ...d, enabled } : d)); // show the change at once
                  try {
                    await api.setMemoryEnabled(enabled);
                  } catch (err) {
                    setError(errText(err));
                  }
                  changed();
                }}
              />
              Use memory in my chats
            </label>
            {!data.enabled && (
              <p className="text-xs text-zinc-500">
                Off: Vero neither sees nor suggests memories. Your saved memories are kept.
              </p>
            )}

            {pending.length > 0 && (
              <section aria-label="Waiting for your review" className="space-y-2">
                <h3 className="text-sm font-medium">Waiting for your review ({pending.length})</h3>
                {pending.map((m) => (
                  <MemorySuggestion key={m.id} memory={m} onDone={changed} />
                ))}
              </section>
            )}

            <form onSubmit={add} className="flex gap-2" aria-label="Add a memory">
              <input
                className={field}
                placeholder="Something Vero should remember about you"
                aria-label="New memory"
                value={text}
                maxLength={500}
                onChange={(e) => setText(e.target.value)}
              />
              <button className={primary} disabled={!text.trim()}>
                Add
              </button>
            </form>

            <section aria-label="Saved memories">
              <h3 className="text-sm font-medium">
                Saved ({saved.length} of {data.max_items})
              </h3>
              {saved.length === 0 ? (
                <p className="py-2 text-sm text-zinc-500">Nothing saved yet.</p>
              ) : (
                <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                  {saved.map((m) => (
                    <SavedMemory key={`${m.id}:${m.updated_at}`} memory={m} onChanged={changed} />
                  ))}
                </ul>
              )}
            </section>

            {data.items.length > 0 && (
              <button
                type="button"
                className="text-sm text-red-600 hover:underline"
                onClick={async () => {
                  if (!window.confirm("Forget everything Vero remembers about you, including suggestions?")) return;
                  try {
                    await api.clearMemories();
                    changed();
                  } catch (err) {
                    setError(errText(err));
                  }
                }}
              >
                Forget everything
              </button>
            )}
          </>
        ) : null}
      </div>
    </div>
  );
}
