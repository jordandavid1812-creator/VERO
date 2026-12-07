"use client";

// Knowledge graph memory: the people, projects, places, organisations and goals Vero
// knows about, and dated facts that link them. Vero only suggests; you save, edit,
// merge and delete here. Shown as a list or as a small graph.

import { useCallback, useEffect, useMemo, useState, type FormEvent, type KeyboardEvent } from "react";
import {
  api,
  type GraphEntity,
  type GraphKind,
  type GraphOverview,
  type GraphPredicate,
  type GraphRelation,
} from "@/lib/api";
import { errText } from "./KnowledgePanel";

type Props = { onClose: () => void; onChanged?: () => void };

const KINDS: { id: GraphKind; label: string; dot: string; fill: string }[] = [
  { id: "person", label: "Person", dot: "bg-sky-400", fill: "#38bdf8" },
  { id: "project", label: "Project", dot: "bg-violet-400", fill: "#a78bfa" },
  { id: "place", label: "Place", dot: "bg-emerald-400", fill: "#34d399" },
  { id: "organisation", label: "Organisation", dot: "bg-amber-400", fill: "#fbbf24" },
  { id: "goal", label: "Goal", dot: "bg-fuchsia-400", fill: "#e879f9" },
  { id: "other", label: "Other", dot: "bg-zinc-400", fill: "#9ca3af" },
];
const PREDICATES: { id: GraphPredicate; label: string }[] = [
  { id: "works_on", label: "works on" },
  { id: "decided", label: "decided" },
  { id: "prefers", label: "prefers" },
  { id: "deadline", label: "deadline" },
  { id: "related_to", label: "related to" },
];
const kindOf = (k: string) => KINDS.find((x) => x.id === k) ?? KINDS[5];
const predLabel = (p: string) => PREDICATES.find((x) => x.id === p)?.label ?? p;
const field =
  "w-full rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 outline-none focus:border-violet-400/60";
const chip = "vero-chip rounded-full px-3 py-1 text-xs text-zinc-200 disabled:opacity-50";
const dangerChip = "rounded-full border border-red-400/30 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10";

function day(iso: string | null): string {
  if (!iso) return "";
  // Stored as UTC; the database may drop the zone, so read a bare time as UTC.
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

/** "Ada works on Apollo · 5 Jan 2026" */
function FactText({ r, names }: { r: GraphRelation; names: Map<string, string> }) {
  return (
    <span>
      <span className="font-medium text-zinc-100">{names.get(r.subject_id) ?? "?"}</span> {predLabel(r.predicate)}{" "}
      {r.object_id && <span className="font-medium text-zinc-100">{names.get(r.object_id) ?? "?"}</span>}
      {r.object_id && r.value ? " · " : ""}
      {r.value && <span>&ldquo;{r.value}&rdquo;</span>}
      {r.happened_at && <span className="text-zinc-500"> · {day(r.happened_at)}</span>}
    </span>
  );
}

export default function GraphPanel({ onClose, onChanged }: Props) {
  const [data, setData] = useState<GraphOverview | null>(null);
  const [view, setView] = useState<"list" | "graph">("list");
  const [selected, setSelected] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await api.graph());
    } catch (e) {
      setError(errText(e));
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await load();
      onChanged?.();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  const names = useMemo(() => new Map((data?.entities ?? []).map((e) => [e.id, e.name])), [data]);
  const saved = (data?.entities ?? []).filter((e) => e.status === "active");
  const pending = (data?.relations ?? []).filter((r) => r.status === "pending");
  const facts = (data?.relations ?? []).filter((r) => r.status === "active");

  return (
    <div
      className="fixed inset-0 z-40 vero-backdrop flex items-end justify-center sm:items-center"
      role="dialog"
      aria-label="Knowledge graph"
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <div className="max-h-[92%] w-full max-w-2xl space-y-4 overflow-y-auto rounded-t-3xl p-5 vero-sheet sm:rounded-3xl">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold text-white">Knowledge graph</h2>
            <p className="text-sm text-zinc-400">
              People, projects, places and goals Vero knows about, and dated facts about them. Vero only suggests;
              nothing is used until you save it.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close knowledge graph"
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
        {data && !data.available && (
          <p className="text-sm text-amber-200">Memory is turned off on this server, so Vero can&apos;t use the graph.</p>
        )}

        {pending.length > 0 && (
          <section aria-label="Graph suggestions to review" className="space-y-2">
            <h3 className="text-sm font-semibold text-amber-200">To review ({pending.length})</h3>
            <ul className="space-y-2">
              {pending.map((r) => (
                <li
                  key={r.id}
                  data-testid="graph-suggestion"
                  className={`rounded-2xl border p-3 text-sm text-zinc-300 ${
                    r.flagged ? "border-amber-400/40 bg-amber-500/5" : "border-white/10 bg-white/[0.03]"
                  }`}
                >
                  <FactText r={r} names={names} />
                  {r.flagged && (
                    <p className="mt-1 text-xs text-amber-200/90">
                      Suggested after Vero read a web page or document. Save it only if you actually told Vero this.
                    </p>
                  )}
                  <div className="mt-2 flex gap-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void act(() => api.approveGraphRelation(r.id))}
                      className="vero-primary rounded-full px-3 py-1 text-xs font-medium text-white disabled:opacity-50"
                    >
                      Save
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void act(() => api.rejectGraphRelation(r.id))}
                      className={chip}
                    >
                      Don&apos;t save
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )}

        {(data?.duplicates.length ?? 0) > 0 && (
          <section aria-label="Possible duplicates" className="space-y-2">
            <h3 className="text-sm font-semibold text-zinc-200">Possible duplicates</h3>
            <ul className="space-y-2">
              {data!.duplicates.map(([a, b]) => (
                <li
                  key={`${a}-${b}`}
                  className="flex flex-wrap items-center gap-2 rounded-2xl border border-white/10 bg-white/[0.03] p-3 text-sm text-zinc-300"
                >
                  <span className="min-w-0 flex-1">
                    <b className="text-zinc-100">{names.get(a)}</b> and <b className="text-zinc-100">{names.get(b)}</b> may
                    be the same.
                  </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void act(() => api.mergeGraphEntities(a, b))}
                    className={chip}
                  >
                    Merge into {names.get(a)}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void act(() => api.mergeGraphEntities(b, a))}
                    className={chip}
                  >
                    Merge into {names.get(b)}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}

        <div className="flex items-center gap-2" role="group" aria-label="View">
          <button type="button" aria-pressed={view === "list"} onClick={() => setView("list")} className={chip}>
            List
          </button>
          <button type="button" aria-pressed={view === "graph"} onClick={() => setView("graph")} className={chip}>
            Graph
          </button>
          <span className="ml-auto text-xs text-zinc-500">
            {saved.length} entries · {facts.length} facts
          </span>
        </div>

        {view === "graph" && (
          <GraphView entities={saved} relations={facts} selected={selected} onSelect={setSelected} />
        )}

        <ul aria-label="Entries" className="space-y-2">
          {saved.length === 0 && (
            <li className="rounded-2xl border border-dashed border-white/10 p-4 text-sm text-zinc-500">
              Nothing yet. Tell Vero about the people and projects in your life, or add them below.
            </li>
          )}
          {saved
            .filter((e) => view === "list" || !selected || e.id === selected)
            .map((e) => (
              <EntityRow
                key={e.id}
                entity={e}
                facts={facts.filter((r) => r.subject_id === e.id || r.object_id === e.id)}
                names={names}
                editing={editing === e.id}
                busy={busy}
                onEdit={(on) => setEditing(on ? e.id : null)}
                act={act}
              />
            ))}
        </ul>

        <AddForms entities={saved} busy={busy} act={act} />
      </div>
    </div>
  );
}

function EntityRow({
  entity: e,
  facts,
  names,
  editing,
  busy,
  onEdit,
  act,
}: {
  entity: GraphEntity;
  facts: GraphRelation[];
  names: Map<string, string>;
  editing: boolean;
  busy: boolean;
  onEdit: (on: boolean) => void;
  act: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  const [name, setName] = useState(e.name);
  const [kind, setKind] = useState<GraphKind>(e.kind);
  const [description, setDescription] = useState(e.description);
  const k = kindOf(e.kind);

  async function save(ev: FormEvent) {
    ev.preventDefault();
    await act(() => api.editGraphEntity(e.id, { name, kind, description }));
    onEdit(false);
  }

  return (
    <li
      data-testid="graph-entity"
      aria-label={e.name}
      className="rounded-2xl border border-white/10 bg-white/[0.03] p-3"
    >
      {editing ? (
        <form onSubmit={(ev) => void save(ev)} className="space-y-2">
          <input aria-label="Name" className={field} value={name} maxLength={120} onChange={(x) => setName(x.target.value)} />
          <select aria-label="Kind" className={field} value={kind} onChange={(x) => setKind(x.target.value as GraphKind)}>
            {KINDS.map((x) => (
              <option key={x.id} value={x.id}>
                {x.label}
              </option>
            ))}
          </select>
          <input
            aria-label="Description"
            className={field}
            value={description}
            maxLength={500}
            placeholder="Who or what this is"
            onChange={(x) => setDescription(x.target.value)}
          />
          <div className="flex gap-2">
            <button type="submit" disabled={busy || !name.trim()} className={chip}>
              Save changes
            </button>
            <button type="button" onClick={() => onEdit(false)} className={chip}>
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <div className="flex items-start gap-2">
          <span aria-hidden="true" className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${k.dot}`} />
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium text-zinc-100">
              {e.name} <span className="text-xs font-normal text-zinc-500">· {k.label}</span>
            </div>
            {e.description && <div className="text-xs text-zinc-400">{e.description}</div>}
          </div>
          <button type="button" onClick={() => onEdit(true)} className={chip} aria-label={`Edit ${e.name}`}>
            Edit
          </button>
          <button
            type="button"
            disabled={busy}
            aria-label={`Delete ${e.name}`}
            onClick={() => {
              if (confirm(`Delete ${e.name} and every fact about it?`)) void act(() => api.deleteGraphEntity(e.id));
            }}
            className={dangerChip}
          >
            Delete
          </button>
        </div>
      )}
      {facts.length > 0 && (
        <ul aria-label={`Facts about ${e.name}`} className="mt-2 space-y-1 border-t border-white/5 pt-2">
          {facts.map((r) => (
            <li key={r.id} className="flex items-center gap-2 text-sm text-zinc-300">
              <span className="min-w-0 flex-1">
                <FactText r={r} names={names} />
              </span>
              <button
                type="button"
                disabled={busy}
                aria-label="Delete this fact"
                title="Delete this fact"
                onClick={() => void act(() => api.deleteGraphRelation(r.id))}
                className="rounded-lg px-2 text-zinc-500 hover:text-red-300"
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function AddForms({
  entities,
  busy,
  act,
}: {
  entities: GraphEntity[];
  busy: boolean;
  act: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<GraphKind>("person");
  const [subject, setSubject] = useState("");
  const [predicate, setPredicate] = useState<GraphPredicate>("works_on");
  const [object, setObject] = useState("");
  const [value, setValue] = useState("");
  const [when, setWhen] = useState("");

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <form
        aria-label="Add an entry"
        className="space-y-2 rounded-2xl border border-white/10 p-3"
        onSubmit={(ev) => {
          ev.preventDefault();
          void act(() => api.addGraphEntity({ name, kind })).then(() => setName(""));
        }}
      >
        <h3 className="text-sm font-semibold text-zinc-200">Add an entry</h3>
        <input aria-label="New entry name" className={field} value={name} maxLength={120} placeholder="e.g. Ada" onChange={(x) => setName(x.target.value)} />
        <select aria-label="New entry kind" className={field} value={kind} onChange={(x) => setKind(x.target.value as GraphKind)}>
          {KINDS.map((x) => (
            <option key={x.id} value={x.id}>
              {x.label}
            </option>
          ))}
        </select>
        <button type="submit" disabled={busy || !name.trim()} className={chip}>
          Add entry
        </button>
      </form>
      <form
        aria-label="Add a fact"
        className="space-y-2 rounded-2xl border border-white/10 p-3"
        onSubmit={(ev) => {
          ev.preventDefault();
          void act(() =>
            api.addGraphRelation({ subject_id: subject, predicate, object_id: object || null, value, when: when || null }),
          ).then(() => {
            setValue("");
            setWhen("");
          });
        }}
      >
        <h3 className="text-sm font-semibold text-zinc-200">Add a fact</h3>
        <select aria-label="Fact about" className={field} value={subject} onChange={(x) => setSubject(x.target.value)}>
          <option value="">Who or what…</option>
          {entities.map((e) => (
            <option key={e.id} value={e.id}>
              {e.name}
            </option>
          ))}
        </select>
        <select aria-label="Relation" className={field} value={predicate} onChange={(x) => setPredicate(x.target.value as GraphPredicate)}>
          {PREDICATES.map((p) => (
            <option key={p.id} value={p.id}>
              {p.label}
            </option>
          ))}
        </select>
        <select aria-label="Linked entry" className={field} value={object} onChange={(x) => setObject(x.target.value)}>
          <option value="">No linked entry</option>
          {entities
            .filter((e) => e.id !== subject)
            .map((e) => (
              <option key={e.id} value={e.id}>
                {e.name}
              </option>
            ))}
        </select>
        <input aria-label="Detail" className={field} value={value} maxLength={300} placeholder="Detail, e.g. the decision" onChange={(x) => setValue(x.target.value)} />
        <input aria-label="Date" type="date" className={field} value={when} onChange={(x) => setWhen(x.target.value)} />
        <button type="submit" disabled={busy || !subject || (!object && !value.trim())} className={chip}>
          Add fact
        </button>
      </form>
    </div>
  );
}

/** A small, still graph: entries on a circle, facts between them as lines. */
function GraphView({
  entities,
  relations,
  selected,
  onSelect,
}: {
  entities: GraphEntity[];
  relations: GraphRelation[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  const size = 360;
  const c = size / 2;
  const r = entities.length > 1 ? c - 48 : 0;
  const pos = new Map(
    entities.map((e, i) => {
      const a = (2 * Math.PI * i) / Math.max(entities.length, 1) - Math.PI / 2;
      return [e.id, { x: c + r * Math.cos(a), y: c + r * Math.sin(a) }];
    }),
  );
  const links = relations.filter((x) => x.object_id && pos.has(x.subject_id) && pos.has(x.object_id));
  const key = (ev: KeyboardEvent, id: string) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      onSelect(selected === id ? null : id);
    }
  };
  if (entities.length === 0) return null;
  return (
    <div className="glass rounded-2xl p-2">
      <svg viewBox={`0 0 ${size} ${size}`} className="mx-auto block h-auto w-full max-w-md" role="group" aria-label="Graph of entries">
        {links.map((x) => {
          const a = pos.get(x.subject_id)!;
          const b = pos.get(x.object_id!)!;
          const on = !selected || selected === x.subject_id || selected === x.object_id;
          return (
            <g key={x.id} opacity={on ? 1 : 0.15}>
              <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke="#8b5cf6" strokeOpacity={0.55} strokeWidth={1.5} />
              <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2 - 4} textAnchor="middle" fontSize={9} fill="#a5b4fc">
                {predLabel(x.predicate)}
              </text>
            </g>
          );
        })}
        {entities.map((e) => {
          const p = pos.get(e.id)!;
          const on = !selected || selected === e.id;
          return (
            <g
              key={e.id}
              role="button"
              tabIndex={0}
              aria-label={`${e.name}, ${kindOf(e.kind).label}`}
              aria-pressed={selected === e.id}
              onClick={() => onSelect(selected === e.id ? null : e.id)}
              onKeyDown={(ev) => key(ev, e.id)}
              className="cursor-pointer outline-none"
              opacity={on ? 1 : 0.35}
            >
              <circle cx={p.x} cy={p.y} r={selected === e.id ? 13 : 10} fill={kindOf(e.kind).fill} fillOpacity={0.9} stroke="#fff" strokeOpacity={0.35} />
              <text x={p.x} y={p.y + 26} textAnchor="middle" fontSize={11} fill="#e4e7f5">
                {e.name.length > 18 ? `${e.name.slice(0, 17)}…` : e.name}
              </text>
            </g>
          );
        })}
      </svg>
      <p className="px-2 pb-1 text-center text-xs text-zinc-500">
        {selected ? "Showing one entry. Select it again to show all." : "Select an entry to see its facts."}
      </p>
    </div>
  );
}
