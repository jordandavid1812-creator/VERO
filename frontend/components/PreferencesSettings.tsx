"use client";

// Settings that come in layers (M7): the default, the server's settings.json, the
// owner's workspace choices, then yours. Each control says where its value comes from,
// and a value the owner or the server locked can't be changed here.

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type PrefItem, type ShareLink } from "@/lib/api";
import { comboOf, showCombo, SOURCE_LABEL, usePrefs } from "@/lib/prefs";

const field =
  "rounded-lg border border-zinc-700 bg-transparent px-2.5 py-1.5 text-sm outline-none focus:border-blue-500 disabled:opacity-50";
const btn = "rounded-lg border border-zinc-700 px-2.5 py-1 text-xs disabled:opacity-50";
const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

export const CHOICE_LABEL: Record<string, string> = {
  night: "Night",
  ocean: "Ocean",
  dusk: "Dusk",
  ember: "Ember",
  small: "Small",
  default: "Default",
  large: "Large",
  larger: "Larger",
  system: "Follow my device",
  reduce: "Reduced",
  full: "Full",
  collapsed: "Folded",
  expanded: "Open",
  read_only: "Read only",
  ask: "Ask first",
  trusted: "Trusted",
  off: "Off",
  members: "People with an account here",
  public: "Anyone with the link",
};
const label = (v: unknown) => (typeof v === "string" ? (CHOICE_LABEL[v] ?? v) : String(v));

const SWATCH: Record<string, string> = {
  night: "bg-[linear-gradient(135deg,#3b82f6,#7c3aed)]",
  ocean: "bg-[linear-gradient(135deg,#2563eb,#0891b2)]",
  dusk: "bg-[linear-gradient(135deg,#db2777,#7c3aed)]",
  ember: "bg-[linear-gradient(135deg,#ea580c,#be185d)]",
};

/** Where a value comes from, and whether someone else decided it. */
export function Provenance({ item }: { item: PrefItem }) {
  const lockedBy = item.locked_by === "server" ? "the server" : "the owner";
  return (
    <span className="flex flex-wrap items-center gap-1 text-[11px]" data-testid={`source-${item.key}`}>
      {item.locked_by ? (
        <span
          className="rounded-full border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 text-amber-200"
          title={`Set for everyone by ${lockedBy}; it can't be changed here.`}
        >
          Locked by {lockedBy}
        </span>
      ) : (
        <span className="rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-zinc-400">
          {SOURCE_LABEL[item.source] ?? item.source}
        </span>
      )}
      {item.max !== null && item.max_by && !item.locked_by && (
        <span className="rounded-full border border-white/10 px-2 py-0.5 text-zinc-400">
          At most {label(item.max)} ({item.max_by === "server" ? "server" : "owner"})
        </span>
      )}
    </span>
  );
}

function allowed(item: PrefItem, choice: unknown): boolean {
  if (!item.ordered || item.max === null || item.max === undefined) return true;
  return item.choices.indexOf(choice as string) <= item.choices.indexOf(item.max as string);
}

/** One control for one setting, of whatever kind it is. */
function Control({
  item,
  value,
  disabled,
  onChange,
  name,
  emptyLabel = "Server default",
  allowEmpty = false,
}: {
  item: PrefItem;
  value: unknown;
  disabled: boolean;
  onChange: (v: unknown) => void;
  name: string;
  emptyLabel?: string;
  allowEmpty?: boolean;
}) {
  if (allowEmpty && item.kind === "bool") {
    return (
      <select
        aria-label={name}
        value={value === true ? "on" : value === false ? "off" : ""}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value === "" ? null : e.target.value === "on")}
        className={`${field} max-w-56`}
      >
        <option value="">{emptyLabel}</option>
        <option value="on">On</option>
        <option value="off">Off</option>
      </select>
    );
  }
  if (item.key === "appearance.accent" && !allowEmpty) {
    return (
      <div role="radiogroup" aria-label={name} className="flex gap-2">
        {item.choices.map((c) => (
          <button
            key={String(c)}
            type="button"
            role="radio"
            aria-checked={value === c}
            aria-label={label(c)}
            title={label(c)}
            disabled={disabled}
            onClick={() => onChange(c)}
            className={`h-8 w-8 rounded-full ${SWATCH[String(c)] ?? ""} ring-offset-2 ring-offset-[#0a0d1f] disabled:opacity-50 ${
              value === c ? "ring-2 ring-white" : "opacity-80 hover:opacity-100"
            }`}
          />
        ))}
      </div>
    );
  }
  if (item.kind === "bool") {
    return (
      <input
        type="checkbox"
        aria-label={name}
        checked={value === true}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        className="h-4 w-4"
      />
    );
  }
  if (item.kind === "int") {
    return (
      <input
        type="number"
        aria-label={name}
        min={item.low}
        max={item.high}
        defaultValue={typeof value === "number" ? value : ""}
        key={String(value)}
        disabled={disabled}
        onBlur={(e) => {
          const n = Number(e.target.value);
          if (e.target.value && n !== value) onChange(n);
          else if (!e.target.value && allowEmpty && value !== undefined) onChange(null);
        }}
        className={`${field} w-24`}
      />
    );
  }
  if (item.kind === "choice" || item.kind === "model") {
    return (
      <select
        aria-label={name}
        value={value === null || value === undefined ? "" : String(value)}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value === "" ? null : e.target.value)}
        className={`${field} max-w-56`}
      >
        {(item.kind === "model" || allowEmpty) && <option value="">{emptyLabel}</option>}
        {item.choices.map((c) => (
          <option key={String(c)} value={String(c)} disabled={!allowed(item, c)}>
            {label(c)}
            {!allowed(item, c) ? " (not allowed)" : ""}
          </option>
        ))}
      </select>
    );
  }
  return null;
}

// -- your settings ----------------------------------------------------------------------
const MINE_GROUPS = ["Appearance", "Chat"];

export function Preferences() {
  const { prefs, error, set, reset } = usePrefs();
  const [msg, setMsg] = useState<string | null>(null);
  if (!prefs) return <p className="text-sm text-red-300">{error}</p>;

  async function run(fn: () => Promise<void>) {
    setMsg(null);
    try {
      await fn();
    } catch (e) {
      setMsg(errText(e));
    }
  }
  return (
    <div className="space-y-4">
      {MINE_GROUPS.map((g) => (
        <div key={g} className="space-y-3" role="group" aria-label={g}>
          <h4 className="text-sm font-medium text-zinc-300">{g}</h4>
          {prefs.items
            .filter((i) => i.group === g && i.personal)
            .map((i) => (
              <div key={i.key} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                <div className="min-w-0 flex-1">
                  <div className="text-sm">{i.label}</div>
                  {i.help && <div className="text-xs text-zinc-500">{i.help}</div>}
                  <Provenance item={i} />
                </div>
                <div className="flex items-center gap-2">
                  <Control
                    item={i}
                    name={i.label}
                    value={i.value}
                    disabled={!!i.locked_by}
                    onChange={(v) => void run(() => set(i.key, v))}
                  />
                  {i.mine && !i.locked_by && (
                    <button
                      type="button"
                      className={btn}
                      onClick={() => void run(() => reset(i.key))}
                      aria-label={`Reset ${i.label}`}
                      title="Go back to the value from the default, the server or the owner"
                    >
                      Reset
                    </button>
                  )}
                </div>
              </div>
            ))}
        </div>
      ))}
      {msg && (
        <p role="alert" className="text-sm text-red-300">
          {msg}
        </p>
      )}
    </div>
  );
}

// -- keyboard shortcuts -----------------------------------------------------------------
export function Shortcuts() {
  const { prefs, item, set, reset } = usePrefs();
  const [recording, setRecording] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const enabled = item("shortcuts.enabled");
  const keys = item("shortcuts.keys");

  useEffect(() => {
    if (!recording || !keys) return;
    const current = (keys.value ?? {}) as Record<string, string>;
    function onKey(e: KeyboardEvent) {
      if (["Control", "Meta", "Alt", "Shift"].includes(e.key)) return;
      e.preventDefault();
      e.stopPropagation();
      if (e.key === "Escape" && !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey) {
        setRecording(null);
        return;
      }
      const combo = comboOf(e);
      if (!combo) {
        setMsg("That key can't be used for a shortcut.");
        return;
      }
      setRecording(null);
      setMsg(null);
      set("shortcuts.keys", { ...current, [recording!]: combo }).catch((err) => setMsg(errText(err)));
    }
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [recording, keys, set]);

  if (!prefs || !enabled || !keys) return null;
  const current = (keys.value ?? {}) as Record<string, string>;
  const locked = !!keys.locked_by;
  return (
    <div className="space-y-3">
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={enabled.value === true}
          disabled={!!enabled.locked_by}
          onChange={(e) => void set("shortcuts.enabled", e.target.checked).catch((err) => setMsg(errText(err)))}
          className="h-4 w-4"
        />
        Use keyboard shortcuts
        <Provenance item={enabled} />
      </label>
      <ul aria-label="Shortcut keys" className="space-y-1.5">
        {prefs.shortcut_actions.map((a) => (
          <li key={a.action} className="flex items-center gap-2 text-sm">
            <span className="min-w-0 flex-1">{a.label}</span>
            <kbd className="rounded-md border border-white/15 bg-white/5 px-2 py-0.5 font-mono text-xs" data-testid={`combo-${a.action}`}>
              {recording === a.action ? "Press keys…" : showCombo(current[a.action] ?? "")}
            </kbd>
            <button
              type="button"
              className={btn}
              disabled={locked}
              aria-label={`Change shortcut: ${a.label}`}
              onClick={() => {
                setMsg(null);
                setRecording(recording === a.action ? null : a.action);
              }}
            >
              {recording === a.action ? "Cancel" : "Change"}
            </button>
            <button
              type="button"
              className={btn}
              disabled={locked || !current[a.action]}
              aria-label={`Turn off shortcut: ${a.label}`}
              onClick={() =>
                void set("shortcuts.keys", { ...current, [a.action]: "" }).catch((err) => setMsg(errText(err)))
              }
            >
              Off
            </button>
          </li>
        ))}
      </ul>
      {recording && <p className="text-xs text-zinc-400">Press the new keys, or Esc to cancel.</p>}
      <div className="flex items-center gap-2">
        <Provenance item={keys} />
        {keys.mine && !locked && (
          <button type="button" className={btn} onClick={() => void reset("shortcuts.keys")}>
            Reset all shortcuts
          </button>
        )}
      </div>
      {msg && (
        <p role="alert" className="text-sm text-red-300">
          {msg}
        </p>
      )}
    </div>
  );
}

// -- share links ------------------------------------------------------------------------
export function ShareLinks({ all = false }: { all?: boolean }) {
  const [links, setLinks] = useState<ShareLink[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => setLinks(await api.shares(all)), [all]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  if (!links) return error ? <p className="text-sm text-red-300">{error}</p> : null;
  const live = links.filter((l) => !l.revoked && new Date(l.expires_at) > new Date());
  if (live.length === 0)
    return <p className="text-sm text-zinc-500">{all ? "Nobody has shared a chat." : "You haven't shared any chats."}</p>;
  return (
    <ul aria-label={all ? "Everyone's share links" : "Your share links"} className="space-y-1.5">
      {live.map((l) => (
        <li key={l.id} className="flex items-center gap-2 text-sm">
          <span className="min-w-0 flex-1 truncate">
            {l.title}
            <span className="block text-xs text-zinc-500">
              {all && l.owner ? `${l.owner} · ` : ""}
              {l.scope === "public" ? "Anyone with the link" : "Members"} · until{" "}
              {new Date(l.expires_at).toLocaleDateString()} · {l.views} {l.views === 1 ? "view" : "views"}
            </span>
          </span>
          <button
            type="button"
            className="rounded-lg border border-red-500/40 px-2.5 py-1 text-xs text-red-300"
            aria-label={`Stop sharing ${l.title}`}
            onClick={() =>
              void api
                .revokeShare(l.id)
                .then(load)
                .catch((e) => setError(errText(e)))
            }
          >
            Stop sharing
          </button>
        </li>
      ))}
    </ul>
  );
}

// -- the owner's workspace layer ----------------------------------------------------------
function WorkspaceRow({ item }: { item: PrefItem }) {
  const { prefs, setWorkspace, resetWorkspace } = usePrefs();
  const [msg, setMsg] = useState<string | null>(null);
  const entry = prefs?.server?.workspace[item.key];
  const serverLock = item.locked_by === "server";
  const run = (fn: () => Promise<void>) => {
    setMsg(null);
    fn().catch((e) => setMsg(errText(e)));
  };
  const body = (patch: Partial<{ value: unknown; has_value: boolean; locked: boolean; max: unknown }>) => ({
    value: entry?.value ?? null,
    has_value: entry?.has_value ?? false,
    locked: entry?.locked ?? false,
    max: entry?.max ?? null,
    ...patch,
  });
  const shown = entry?.has_value ? entry.value : undefined;

  return (
    <li className="space-y-1.5 rounded-xl border border-white/5 p-2.5" aria-label={`Everyone: ${item.label}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 text-sm">{item.label}</span>
        {item.kind !== "shortcuts" && (
          <Control
            item={{ ...item, max: null }}
            name={`Default for everyone: ${item.label}`}
            value={shown}
            disabled={serverLock}
            emptyLabel="No default"
            allowEmpty
            onChange={(v) =>
              run(() =>
                v === null
                  ? setWorkspace(item.key, body({ has_value: false, value: null, locked: false }))
                  : setWorkspace(item.key, body({ value: v, has_value: true })),
              )
            }
          />
        )}
      </div>
      <div className="flex flex-wrap items-center gap-3 text-xs text-zinc-400">
        {serverLock ? (
          <span className="text-amber-200">Locked by the server&apos;s settings file</span>
        ) : (
          <>
            {item.kind !== "shortcuts" && item.personal && (
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={entry?.locked ?? false}
                  disabled={!entry?.has_value}
                  onChange={(e) => run(() => setWorkspace(item.key, body({ locked: e.target.checked })))}
                  aria-label={`Lock for everyone: ${item.label}`}
                />
                Lock for everyone
              </label>
            )}
            {item.ordered && (
              <label className="flex items-center gap-1.5">
                At most
                <select
                  aria-label={`Most allowed: ${item.label}`}
                  value={entry?.max === null || entry?.max === undefined ? "" : String(entry.max)}
                  onChange={(e) => run(() => setWorkspace(item.key, body({ max: e.target.value || null })))}
                  className={`${field} py-0.5 text-xs`}
                >
                  <option value="">No limit</option>
                  {item.choices.map((c) => (
                    <option key={String(c)} value={String(c)}>
                      {label(c)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {entry && (
              <button type="button" className={btn} onClick={() => run(() => resetWorkspace(item.key))}>
                Clear
              </button>
            )}
          </>
        )}
      </div>
      {msg && (
        <p role="alert" className="text-xs text-red-300">
          {msg}
        </p>
      )}
    </li>
  );
}

export function Workspace() {
  const { prefs } = usePrefs();
  if (!prefs?.server) return null;
  const s = prefs.server;
  const fromFile = Object.keys(s.defaults).length + Object.keys(s.locked).length + Object.keys(s.max).length;
  return (
    <div className="space-y-3">
      <p className="text-xs text-zinc-500">
        Defaults apply to everyone who hasn&apos;t chosen for themselves. A lock fixes the value for everyone, and a
        limit caps how far anyone can go. The server&apos;s settings file, if there is one, comes first.
      </p>
      {s.error ? (
        <p role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-2.5 text-xs text-red-200">
          {s.error} Until it is fixed, every setting is locked at its safe default.
        </p>
      ) : (
        <p className="text-xs text-zinc-500" data-testid="server-file">
          Settings file: <code className="break-all">{s.path}</code> ·{" "}
          {fromFile ? `${fromFile} ${fromFile === 1 ? "entry" : "entries"}` : "not used"}
        </p>
      )}
      <ul aria-label="Settings for everyone" className="space-y-2">
        {prefs.items
          .filter((i) => i.kind !== "shortcuts")
          .map((i) => (
            <WorkspaceRow key={i.key} item={i} />
          ))}
      </ul>
      <h4 className="pt-2 text-sm font-medium">Everyone&apos;s share links</h4>
      <ShareLinks all />
    </div>
  );
}
