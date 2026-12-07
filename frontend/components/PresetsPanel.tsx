"use client";

import { useState, type FormEvent } from "react";
import { api, ApiError, type ModelInfo, type Preset } from "@/lib/api";

type Props = {
  presets: Preset[];
  models: ModelInfo[];
  onClose: () => void;
  onChanged: () => Promise<void>;
};

type Draft = { id?: string; name: string; system_prompt: string; model: string };
const empty: Draft = { name: "", system_prompt: "", model: "" };

export default function PresetsPanel({ presets, models, onClose, onChanged }: Props) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    setError(null);
    const body = {
      name: draft.name,
      system_prompt: draft.system_prompt,
      model: draft.model || null,
      tools: [],
      knowledge: [],
    };
    try {
      if (draft.id) await api.updatePreset(draft.id, body);
      else await api.createPreset(body);
      await onChanged();
      setDraft(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Save failed");
    }
  }

  async function remove(p: Preset) {
    if (!window.confirm(`Delete preset "${p.name}"?`)) return;
    await api.deletePreset(p.id);
    await onChanged();
  }

  const field =
    "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";

  return (
    <div className="fixed inset-0 z-40 flex items-end justify-center bg-black/40 sm:items-center" role="dialog" aria-label="Presets">
      <div className="max-h-[90%] w-full max-w-lg overflow-y-auto rounded-t-2xl bg-white p-5 dark:bg-zinc-900 sm:rounded-2xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold">Presets</h2>
          <button onClick={onClose} aria-label="Close presets" className="px-2 text-zinc-500">
            ✕
          </button>
        </div>
        <p className="mb-4 text-sm text-zinc-500">
          A preset bundles a system prompt and model. Tools and knowledge arrive in later milestones.
        </p>

        {draft ? (
          <form onSubmit={save} className="space-y-3" aria-label="Preset form">
            <input
              aria-label="Preset name"
              placeholder="Name"
              className={field}
              value={draft.name}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              required
              maxLength={100}
            />
            <textarea
              aria-label="System prompt"
              placeholder="System prompt"
              rows={6}
              className={field}
              value={draft.system_prompt}
              onChange={(e) => setDraft({ ...draft, system_prompt: e.target.value })}
              maxLength={20000}
            />
            <select
              aria-label="Preset model"
              className={field}
              value={draft.model}
              onChange={(e) => setDraft({ ...draft, model: e.target.value })}
            >
              <option value="">Default model</option>
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))}
            </select>
            {error && (
              <p role="alert" className="text-sm text-red-600">
                {error}
              </p>
            )}
            <div className="flex gap-2">
              <button type="submit" className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white">
                Save preset
              </button>
              <button type="button" onClick={() => setDraft(null)} className="rounded-lg border px-4 py-2 text-sm">
                Cancel
              </button>
            </div>
          </form>
        ) : (
          <>
            <ul className="mb-4 divide-y divide-zinc-200 dark:divide-zinc-800">
              {presets.length === 0 && <li className="py-2 text-sm text-zinc-500">No presets yet.</li>}
              {presets.map((p) => (
                <li key={p.id} className="flex items-center gap-2 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{p.name}</div>
                    <div className="truncate text-xs text-zinc-500">
                      {models.find((m) => m.id === p.model)?.label ?? "Default model"}
                    </div>
                  </div>
                  <button
                    className="text-sm text-blue-600"
                    onClick={() =>
                      setDraft({ id: p.id, name: p.name, system_prompt: p.system_prompt, model: p.model ?? "" })
                    }
                  >
                    Edit
                  </button>
                  <button className="text-sm text-red-600" onClick={() => void remove(p)}>
                    Delete
                  </button>
                </li>
              ))}
            </ul>
            <button
              onClick={() => setDraft({ ...empty })}
              className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white"
            >
              New preset
            </button>
          </>
        )}
      </div>
    </div>
  );
}
