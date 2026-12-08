"use client";

// The panel beside the chat where artifacts open: documents, tables, charts, diagrams and
// small HTML apps. Markdown, tables and charts are drawn by the app itself (no scripts from
// the artifact ever run here). HTML and Mermaid run only in <SandboxFrame>: a sandboxed
// iframe with an opaque origin and a no-network CSP set by the API (api/artifacts.py).

import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, type Artifact, type ArtifactDetail, type ArtifactKind } from "@/lib/api";
import { IconCheck, IconFile, IconPencil, IconRefresh, IconSpark, IconTrash } from "./Icons";
import Markdown from "./Markdown";

const KIND_LABEL: Record<ArtifactKind, string> = {
  markdown: "Document",
  table: "Table",
  chart: "Chart",
  mermaid: "Diagram",
  html: "App",
};
const EXT: Record<ArtifactKind, [string, string]> = {
  markdown: ["md", "text/markdown"],
  table: ["csv", "text/csv"],
  chart: ["json", "application/json"],
  mermaid: ["mmd", "text/plain"],
  html: ["html", "text/html"],
};
const SOURCE_LABEL = { vero: "Vero", user: "You", restore: "Restored" } as const;

export const ARTIFACT_REF = /^(?:Created|Updated) [\s\S]*vero-artifact:([0-9a-f]{32})$/;

// -- CSV -----------------------------------------------------------------------------------------
/** RFC 4180-style: quoted fields, doubled quotes, commas and newlines inside quotes. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') {
        field += '"';
        i++;
      } else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"' && field === "") quoted = true;
    else if (c === ",") {
      row.push(field);
      field = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else field += c;
  }
  if (field !== "" || row.length) {
    row.push(field);
    rows.push(row);
  }
  return rows.filter((r) => r.some((x) => x.trim() !== ""));
}

function TableView({ content }: { content: string }) {
  const rows = useMemo(() => parseCsv(content), [content]);
  if (!rows.length) return <p className="p-4 text-sm text-zinc-400">This table is empty.</p>;
  const [head, ...body] = rows;
  const numeric = head.map((_, c) => body.length > 0 && body.every((r) => r[c] === undefined || r[c] === "" || !Number.isNaN(Number(r[c]))));
  return (
    <div className="overflow-auto p-3">
      <table className="w-full border-collapse text-sm" data-testid="artifact-table">
        <thead>
          <tr>
            {head.map((h, i) => (
              <th key={i} scope="col" className={`sticky top-0 border-b border-white/10 bg-[#0c1024] px-3 py-2 font-medium text-zinc-200 ${numeric[i] ? "text-right" : "text-left"}`}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.map((r, ri) => (
            <tr key={ri} className="odd:bg-white/[0.02]">
              {head.map((_, ci) => (
                <td key={ci} className={`border-b border-white/5 px-3 py-1.5 text-zinc-300 ${numeric[ci] ? "text-right tabular-nums" : ""}`}>
                  {r[ci] ?? ""}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// -- charts (drawn here as SVG: data only, nothing runs) --------------------------------------
type ChartSpec = {
  type: "bar" | "line" | "area" | "pie" | "scatter";
  title?: string;
  x: (string | number)[];
  series: { name: string; values: (number | null)[] }[];
  x_label?: string;
  y_label?: string;
};
// Categorical order for a dark surface; checked with the dataviz validator against Vero's
// navy (#0c1024): lightness band, chroma, colour-blind separation and 3:1 contrast all pass.
const SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];

function niceTicks(min: number, max: number, count = 5): number[] {
  if (min === max) {
    min = min === 0 ? 0 : min - Math.abs(min) * 0.5;
    max = max === 0 ? 1 : max + Math.abs(max) * 0.5;
  }
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const out: number[] = [];
  for (let v = Math.floor(min / step) * step; v <= max + step * 1e-9; v += step) out.push(Number(v.toPrecision(12)));
  if (out[out.length - 1] < max) out.push(out[out.length - 1] + step);
  return out;
}

const fmt = (v: number) =>
  Math.abs(v) >= 1e6 ? `${(v / 1e6).toLocaleString(undefined, { maximumFractionDigits: 1 })}M`
    : Math.abs(v) >= 1e4 ? `${(v / 1e3).toLocaleString(undefined, { maximumFractionDigits: 1 })}k`
      : v.toLocaleString(undefined, { maximumFractionDigits: 2 });

function Tip({ x, y, w, lines, bound }: { x: number; y: number; w: number; lines: string[]; bound: number }) {
  const h = 10 + lines.length * 16;
  const left = Math.min(Math.max(x - w / 2, 4), bound - w - 4);
  const top = Math.max(y - h - 10, 4);
  return (
    <g pointerEvents="none">
      <rect x={left} y={top} width={w} height={h} rx={8} fill="#060814" stroke="rgba(255,255,255,0.15)" />
      {lines.map((l, i) => (
        <text key={i} x={left + 10} y={top + 20 + i * 16} fontSize={13} fill={i === 0 ? "#e4e7f5" : "#aab1d0"}>
          {l}
        </text>
      ))}
    </g>
  );
}

function ChartView({ content }: { content: string }) {
  const spec = useMemo<ChartSpec | null>(() => {
    try {
      return JSON.parse(content) as ChartSpec;
    } catch {
      return null;
    }
  }, [content]);
  const [hover, setHover] = useState<number | null>(null);
  const [showData, setShowData] = useState(false);
  if (!spec || !Array.isArray(spec.x) || !Array.isArray(spec.series)) {
    return <p className="p-4 text-sm text-red-300">This chart&apos;s data can&apos;t be read.</p>;
  }
  const W = 640;
  const H = 360;
  const series = spec.series.slice(0, SERIES.length);
  const color = (i: number) => SERIES[i];
  const legend = series.length >= 2 || spec.type === "pie";
  const summary = `${KIND_LABEL.chart}: ${spec.title ?? ""} (${spec.type}, ${series.map((s) => s.name).join(", ")})`;

  let plot: React.ReactNode;
  if (spec.type === "pie") {
    const s = series[0];
    const vals = s.values.map((v) => Math.max(0, v ?? 0));
    const total = vals.reduce((a, b) => a + b, 0) || 1;
    const cx = W / 2;
    const cy = H / 2;
    const r = 140;
    const r0 = 80;
    const start = (k: number) => -Math.PI / 2 + (vals.slice(0, k).reduce((x, y) => x + y, 0) / total) * Math.PI * 2;
    const arcs = vals.map((v, i) => {
      const a0 = start(i);
      const a1 = start(i + 1);
      const large = a1 - a0 > Math.PI ? 1 : 0;
      const p = (rad: number, a: number) => `${cx + rad * Math.cos(a)} ${cy + rad * Math.sin(a)}`;
      const d = `M ${p(r, a0)} A ${r} ${r} 0 ${large} 1 ${p(r, a1)} L ${p(r0, a1)} A ${r0} ${r0} 0 ${large} 0 ${p(r0, a0)} Z`;
      const mid = (a0 + a1) / 2;
      return { d, i, v, mid };
    });
    plot = (
      <>
        {arcs.map((a) => (
          <path key={a.i} d={a.d} fill={SERIES[a.i % SERIES.length]} stroke="#0c1024" strokeWidth={2}
            onMouseEnter={() => setHover(a.i)} onMouseLeave={() => setHover(null)} />
        ))}
        {hover !== null && arcs[hover] && (
          <Tip x={cx + 110 * Math.cos(arcs[hover].mid)} y={cy + 110 * Math.sin(arcs[hover].mid)} w={170} bound={W}
            lines={[String(spec.x[hover]), `${fmt(arcs[hover].v)} (${Math.round((arcs[hover].v / total) * 100)}%)`]} />
        )}
      </>
    );
  } else {
    const m = { l: 56, r: 16, t: 16, b: spec.x_label ? 52 : 36 };
    const iw = W - m.l - m.r;
    const ih = H - m.t - m.b;
    const nums = series.flatMap((s) => s.values.filter((v): v is number => typeof v === "number"));
    const lo = Math.min(0, ...nums);
    const hi = Math.max(0, ...nums);
    const ticks = niceTicks(lo, hi);
    const y0 = ticks[0];
    const y1 = ticks[ticks.length - 1];
    const Y = (v: number) => m.t + ih - ((v - y0) / (y1 - y0 || 1)) * ih;
    const n = spec.x.length;
    const band = iw / n;
    const X = (i: number) => m.l + band * i + band / 2;
    const every = Math.max(1, Math.ceil(n / 10));
    const bars = spec.type === "bar";
    const gw = Math.min(band * 0.8, 28 * series.length + 2 * (series.length - 1));
    const bw = (gw - 2 * (series.length - 1)) / series.length;
    plot = (
      <>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={m.l} x2={W - m.r} y1={Y(t)} y2={Y(t)} stroke="rgba(255,255,255,0.07)" />
            <text x={m.l - 8} y={Y(t) + 4} fontSize={11} textAnchor="end" fill="#8089b2">{fmt(t)}</text>
          </g>
        ))}
        <line x1={m.l} x2={W - m.r} y1={Y(0)} y2={Y(0)} stroke="rgba(255,255,255,0.25)" />
        {spec.x.map((lab, i) =>
          i % every === 0 ? (
            <text key={i} x={X(i)} y={H - m.b + 18} fontSize={11} textAnchor="middle" fill="#8089b2">
              {String(lab).length > 12 ? `${String(lab).slice(0, 11)}…` : String(lab)}
            </text>
          ) : null,
        )}
        {spec.x_label && <text x={m.l + iw / 2} y={H - 8} fontSize={12} textAnchor="middle" fill="#aab1d0">{spec.x_label}</text>}
        {spec.y_label && (
          <text x={14} y={m.t + ih / 2} fontSize={12} textAnchor="middle" fill="#aab1d0" transform={`rotate(-90 14 ${m.t + ih / 2})`}>
            {spec.y_label}
          </text>
        )}
        {hover !== null && !bars && <line x1={X(hover)} x2={X(hover)} y1={m.t} y2={m.t + ih} stroke="rgba(255,255,255,0.25)" />}
        {series.map((s, si) => {
          if (bars) {
            return s.values.map((v, i) => {
              if (typeof v !== "number") return null;
              const x = X(i) - gw / 2 + si * (bw + 2);
              const top = Math.min(Y(v), Y(0));
              const h = Math.max(1, Math.abs(Y(v) - Y(0)));
              const r = Math.min(4, bw / 2, h);
              // Rounded only at the data end; the baseline end stays square.
              const d = v >= 0
                ? `M${x},${top + h} V${top + r} Q${x},${top} ${x + r},${top} H${x + bw - r} Q${x + bw},${top} ${x + bw},${top + r} V${top + h} Z`
                : `M${x},${top} V${top + h - r} Q${x},${top + h} ${x + r},${top + h} H${x + bw - r} Q${x + bw},${top + h} ${x + bw},${top + h - r} V${top} Z`;
              return <path key={`${si}-${i}`} d={d} fill={color(si)} opacity={hover === null || hover === i ? 1 : 0.55} />;
            });
          }
          const pts = s.values.map((v, i) => (typeof v === "number" ? [X(i), Y(v)] : null));
          const segs: string[] = [];
          let cur = "";
          pts.forEach((p) => {
            if (!p) {
              if (cur) segs.push(cur);
              cur = "";
            } else cur += `${cur ? "L" : "M"}${p[0]},${p[1]} `;
          });
          if (cur) segs.push(cur);
          return (
            <g key={si}>
              {spec.type === "area" &&
                segs.map((d, k) => {
                  const xs = d.match(/[ML]([\d.]+),/g)?.map((t) => t.slice(1, -1)) ?? [];
                  return <path key={k} d={`${d}L${xs[xs.length - 1]},${Y(0)} L${xs[0]},${Y(0)} Z`} fill={color(si)} opacity={0.18} />;
                })}
              {spec.type !== "scatter" && segs.map((d, k) => <path key={k} d={d} fill="none" stroke={color(si)} strokeWidth={2} strokeLinejoin="round" />)}
              {pts.map((p, i) =>
                p && (spec.type === "scatter" || hover === i || n <= 24) ? (
                  <circle key={i} cx={p[0]} cy={p[1]} r={spec.type === "scatter" || hover === i ? 5 : 3} fill={color(si)} stroke="#0c1024" strokeWidth={2} />
                ) : null,
              )}
            </g>
          );
        })}
        {/* Hit targets: one column per x, wider than any mark. */}
        {spec.x.map((_, i) => (
          <rect key={i} x={m.l + band * i} y={m.t} width={band} height={ih} fill="transparent"
            onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} />
        ))}
        {hover !== null && (
          <Tip x={X(hover)} y={Math.min(...series.map((s) => Y(s.values[hover] ?? 0)))} w={190} bound={W}
            lines={[String(spec.x[hover]), ...series.map((s) => `${s.name}: ${s.values[hover] == null ? "–" : fmt(s.values[hover] as number)}`)]} />
        )}
      </>
    );
  }

  const names = spec.type === "pie" ? spec.x.map(String) : series.map((s) => s.name);
  return (
    <div className="p-4">
      {spec.title && <h3 className="mb-2 text-base font-medium text-zinc-100">{spec.title}</h3>}
      {legend && (
        <ul className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-zinc-300" aria-label="Legend">
          {names.map((nm, i) => (
            <li key={i} className="flex items-center gap-1.5">
              <svg width="10" height="10" aria-hidden="true"><rect width="10" height="10" rx="2" fill={SERIES[i % SERIES.length]} /></svg>
              {nm}
            </li>
          ))}
        </ul>
      )}
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={summary} className="h-auto w-full" data-testid="artifact-chart">
        <title>{summary}</title>
        {plot}
      </svg>
      <button type="button" className="vero-chip mt-2 inline-flex items-center rounded-full px-2.5 py-1 text-xs text-zinc-300" aria-expanded={showData} onClick={() => setShowData((v) => !v)}>
        {showData ? "Hide data" : "Show data as a table"}
      </button>
      {showData && (
        <TableView
          content={[["", ...series.map((s) => s.name)], ...spec.x.map((x, i) => [String(x), ...series.map((s) => (s.values[i] ?? "").toString())])]
            .map((r) => r.map(csvCell).join(","))
            .join("\n")}
        />
      )}
    </div>
  );
}

const csvCell = (v: string) => (/[",\n\r]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);

// -- the sandboxed frame -----------------------------------------------------------------------
let mermaidLib: Promise<string> | null = null;
function loadMermaid(): Promise<string> {
  mermaidLib ??= fetch("/vendor/mermaid.min.js", { credentials: "omit" }).then((r) => {
    if (!r.ok) throw new Error("Diagram support is not installed");
    return r.text();
  });
  return mermaidLib;
}

/** Runs HTML or a Mermaid diagram in a frame that can't reach the app, cookies or network. */
export function SandboxFrame({ kind, content, title }: { kind: "html" | "mermaid"; content: string; title: string }) {
  const ref = useRef<HTMLIFrameElement>(null);
  const [failed, setFailed] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    const onMessage = (ev: MessageEvent) => {
      const win = ref.current?.contentWindow;
      // Only the frame's own first "ready", from its opaque origin; anything else is ignored.
      if (!win || ev.source !== win || ev.origin !== "null") return;
      if (!ev.data || typeof ev.data !== "object" || (ev.data as { type?: unknown }).type !== "vero-frame-ready") return;
      window.removeEventListener("message", onMessage);
      if (kind === "html") win.postMessage({ type: "html", html: content }, "*");
      else
        loadMermaid().then(
          (lib) => !cancelled && win.postMessage({ type: "mermaid", lib, source: content }, "*"),
          (err: Error) => !cancelled && setFailed(err.message),
        );
    };
    window.addEventListener("message", onMessage);
    return () => {
      cancelled = true;
      window.removeEventListener("message", onMessage);
    };
  }, [kind, content]);
  if (failed) return <p className="p-4 text-sm text-red-300">{failed}</p>;
  return (
    <iframe
      ref={ref}
      // Opaque origin: scripts run, but no same-origin, forms, popups, top navigation,
      // downloads or modals. The API adds the same sandbox and a no-network CSP.
      sandbox="allow-scripts"
      src="/api/artifact-frame"
      title={title}
      referrerPolicy="no-referrer"
      allow=""
      data-testid="artifact-frame"
      className="h-full min-h-[420px] w-full rounded-b-2xl border-0 bg-white"
    />
  );
}

function Preview({ kind, content, title }: { kind: ArtifactKind; content: string; title: string }) {
  if (kind === "markdown")
    return (
      <div className="prose-vero p-4 text-sm leading-relaxed text-zinc-200">
        <Markdown text={content} />
      </div>
    );
  if (kind === "table") return <TableView content={content} />;
  if (kind === "chart") return <ChartView content={content} />;
  // Remount on every change so the frame starts clean.
  return <SandboxFrame key={content} kind={kind} content={content} title={title} />;
}

// -- diff (line based, longest common subsequence) ---------------------------------------------
type DiffLine = { op: " " | "+" | "-"; text: string };
export function diffLines(before: string, after: string): DiffLine[] | null {
  const a = before.split("\n");
  const b = after.split("\n");
  if (a.length * b.length > 4_000_000) return null;
  const n = a.length;
  const m = b.length;
  const dp: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--) dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ op: " ", text: a[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) out.push({ op: "-", text: a[i++] });
    else out.push({ op: "+", text: b[j++] });
  }
  while (i < n) out.push({ op: "-", text: a[i++] });
  while (j < m) out.push({ op: "+", text: b[j++] });
  return out;
}

function DiffView({ before, after }: { before: string; after: string }) {
  const lines = useMemo(() => diffLines(before, after), [before, after]);
  if (!lines) return <p className="text-sm text-zinc-400">These versions are too large to compare line by line.</p>;
  if (lines.every((l) => l.op === " ")) return <p className="text-sm text-zinc-400">No differences.</p>;
  return (
    <pre className="max-h-[50vh] overflow-auto rounded-xl bg-black/30 p-2 text-xs leading-5" data-testid="artifact-diff">
      {lines.map((l, k) => (
        <div
          key={k}
          className={l.op === "+" ? "bg-emerald-500/15 text-emerald-200" : l.op === "-" ? "bg-red-500/15 text-red-200 line-through decoration-red-300/40" : "text-zinc-400"}
        >
          <span aria-hidden="true" className="select-none pr-2 text-zinc-500">{l.op}</span>
          <span className="sr-only">{l.op === "+" ? "Added: " : l.op === "-" ? "Removed: " : ""}</span>
          {l.text || " "}
        </div>
      ))}
    </pre>
  );
}

// -- the panel ---------------------------------------------------------------------------------
type Tab = "view" | "edit" | "history";

export default function ArtifactPanel({
  artifacts,
  openId,
  refresh,
  onOpen,
  onClose,
  onAsk,
  onChanged,
}: {
  artifacts: Artifact[];
  openId: string;
  refresh: number;
  onOpen: (id: string) => void;
  onClose: () => void;
  onAsk: (a: Artifact) => void;
  onChanged: () => void;
}) {
  const [detail, setDetail] = useState<ArtifactDetail | null>(null);
  const [tab, setTab] = useState<Tab>("view");
  const [draft, setDraft] = useState("");
  const [draftTitle, setDraftTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState<{ number: number; content: string } | null>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let live = true;
    api.artifact(openId).then(
      (d) => {
        if (!live) return;
        setDetail(d);
        setPicked(null);
        setError(null);
      },
      (err) => live && setError(err instanceof ApiError ? err.message : "Couldn't open it"),
    );
    return () => {
      live = false;
    };
  }, [openId, refresh]);

  // The panel is remounted for each artifact (key), so it starts on Preview.
  useEffect(() => {
    closeRef.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && tab !== "edit") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, onClose]);

  function startEdit() {
    if (!detail) return;
    setDraft(detail.content);
    setDraftTitle(detail.title);
    setTab("edit");
  }

  async function save() {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      const d = await api.saveArtifact(detail.id, draft, detail.version, draftTitle.trim() || undefined);
      setDetail(d);
      setTab("view");
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Saving failed");
    } finally {
      setBusy(false);
    }
  }

  async function pick(n: number) {
    if (!detail) return;
    try {
      const v = await api.artifactVersion(detail.id, n);
      setPicked({ number: n, content: v.content });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load that version");
    }
  }

  async function restore(n: number) {
    if (!detail) return;
    setBusy(true);
    try {
      const d = await api.restoreArtifact(detail.id, n);
      setDetail(d);
      setPicked(null);
      setTab("view");
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Restoring failed");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!detail || !window.confirm(`Delete "${detail.title}" and all its versions?`)) return;
    try {
      await api.deleteArtifact(detail.id);
      onChanged();
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Deleting failed");
    }
  }

  function download() {
    if (!detail) return;
    const [ext, type] = EXT[detail.kind];
    const url = URL.createObjectURL(new Blob([detail.content], { type }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${detail.title.replace(/[^\w\- ]+/g, "").trim() || "artifact"}.${ext}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const tabBtn = (t: Tab, label: string) => (
    <button
      type="button"
      role="tab"
      aria-selected={tab === t}
      onClick={() => (t === "edit" ? startEdit() : setTab(t))}
      className={`rounded-lg px-2.5 py-1 text-xs transition ${tab === t ? "bg-white/10 text-white" : "text-zinc-400 hover:text-zinc-200"}`}
    >
      {label}
    </button>
  );

  return (
    <section
      aria-label={`Artifact: ${detail?.title ?? "loading"}`}
      data-testid="artifact-panel"
      className="fixed inset-0 z-40 flex flex-col bg-[#080b1a] lg:static lg:z-auto lg:w-[40%] lg:max-w-[780px] 2xl:w-[46%] lg:shrink-0 lg:border-l lg:border-white/5 lg:bg-[#080b1a]/80"
    >
      <header className="flex items-center gap-2 border-b border-white/5 px-3 py-2">
        <IconFile className="h-4 w-4 shrink-0 text-violet-300" />
        {artifacts.length > 1 ? (
          <select
            aria-label="Artifact"
            value={openId}
            onChange={(e) => onOpen(e.target.value)}
            className="min-w-0 flex-1 truncate rounded-lg border border-white/10 bg-white/[0.04] px-2 py-1 text-sm text-zinc-100"
          >
            {artifacts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.title}
              </option>
            ))}
          </select>
        ) : (
          <h2 className="min-w-0 flex-1 truncate text-sm font-medium text-zinc-100" data-testid="artifact-title">
            {detail?.title ?? "…"}
          </h2>
        )}
        {detail && (
          <span className="shrink-0 rounded-full border border-white/10 px-2 py-0.5 text-[11px] text-zinc-400">
            {KIND_LABEL[detail.kind]} · v{detail.version}
          </span>
        )}
        <button ref={closeRef} type="button" onClick={onClose} aria-label="Close artifact" className="rounded-lg p-1.5 text-zinc-400 hover:bg-white/5 hover:text-white">
          ✕
        </button>
      </header>
      <div className="flex flex-wrap items-center gap-1 border-b border-white/5 px-3 py-1.5" role="tablist" aria-label="Artifact view">
        {tabBtn("view", "Preview")}
        {tabBtn("edit", "Edit")}
        {tabBtn("history", "Versions")}
        <span className="flex-1" />
        {detail && (
          <>
            <button type="button" className="vero-chip inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs text-zinc-300" onClick={() => onAsk(detail)} title="Ask Vero to change this artifact">
              <IconSpark className="h-3.5 w-3.5" /> Ask Vero to change
            </button>
            <button type="button" className="vero-chip inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs text-zinc-300" onClick={download}>
              Download {detail.kind === "table" ? "CSV" : EXT[detail.kind][0].toUpperCase()}
            </button>
            <button type="button" aria-label="Delete artifact" onClick={() => void remove()} className="rounded-lg p-1.5 text-zinc-500 hover:bg-red-500/10 hover:text-red-300">
              <IconTrash className="h-4 w-4" />
            </button>
          </>
        )}
      </div>
      {error && (
        <p role="alert" className="mx-3 mt-2 rounded-lg border border-red-400/30 bg-red-500/10 px-3 py-1.5 text-xs text-red-200">
          {error}
        </p>
      )}
      <div className="min-h-0 flex-1 overflow-auto">
        {!detail ? (
          <div className="loader-dots m-6" aria-label="Loading" />
        ) : tab === "view" ? (
          <Preview kind={detail.kind} content={detail.content} title={detail.title} />
        ) : tab === "edit" ? (
          <div className="flex h-full flex-col gap-2 p-3">
            <label className="text-xs text-zinc-400">
              Title
              <input value={draftTitle} onChange={(e) => setDraftTitle(e.target.value)} maxLength={200}
                className="mt-1 w-full rounded-lg border border-white/10 bg-white/[0.04] px-2 py-1.5 text-sm text-zinc-100" />
            </label>
            <label className="flex min-h-0 flex-1 flex-col text-xs text-zinc-400">
              {detail.kind === "table" ? "CSV (first row is the header)" : detail.kind === "chart" ? "Chart data (JSON)" : detail.kind === "html" ? "HTML" : detail.kind === "mermaid" ? "Mermaid source" : "Markdown"}
              <textarea value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={detail.kind === "markdown"}
                aria-label="Artifact content"
                className="mt-1 min-h-[300px] flex-1 resize-none rounded-lg border border-white/10 bg-black/30 p-2 font-mono text-xs leading-5 text-zinc-100" />
            </label>
            <div className="flex gap-2">
              <button type="button" className="vero-primary inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-medium text-white disabled:opacity-50" disabled={busy} onClick={() => void save()}>
                <IconCheck className="h-4 w-4" /> Save as version {detail.version + 1}
              </button>
              <button type="button" className="vero-chip inline-flex items-center rounded-xl px-4 py-2 text-sm text-zinc-300" onClick={() => setTab("view")}>
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <div className="space-y-3 p-3">
            <ol className="space-y-1" aria-label="Versions">
              {detail.versions.map((v) => (
                <li key={v.number}>
                  <button
                    type="button"
                    aria-pressed={picked?.number === v.number}
                    onClick={() => void pick(v.number)}
                    disabled={v.number === detail.version}
                    className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm text-zinc-300 hover:bg-white/5 disabled:cursor-default disabled:hover:bg-transparent aria-pressed:bg-violet-500/15"
                  >
                    <span className="w-10 shrink-0 font-medium text-zinc-100">v{v.number}</span>
                    <span className="flex items-center gap-1 text-xs text-zinc-400">
                      {v.source === "user" ? <IconPencil className="h-3 w-3" /> : v.source === "restore" ? <IconRefresh className="h-3 w-3" /> : <IconSpark className="h-3 w-3" />}
                      {SOURCE_LABEL[v.source]}
                      {v.restored_from ? ` (from v${v.restored_from})` : ""}
                    </span>
                    <span className="flex-1" />
                    <time className="text-xs text-zinc-500" dateTime={v.created_at}>
                      {new Date(v.created_at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
                    </time>
                    {v.number === detail.version && <span className="text-xs text-emerald-300">current</span>}
                  </button>
                </li>
              ))}
            </ol>
            {picked ? (
              <div className="space-y-2">
                <p className="text-xs text-zinc-400">
                  Changes from v{picked.number} to the current version (v{detail.version}):
                </p>
                <DiffView before={picked.content} after={detail.content} />
                <button type="button" className="vero-primary inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-medium text-white disabled:opacity-50" disabled={busy} onClick={() => void restore(picked.number)}>
                  <IconRefresh className="h-4 w-4" /> Restore v{picked.number}
                </button>
                <p className="text-[11px] text-zinc-500">Restoring adds it as a new version; nothing is deleted.</p>
              </div>
            ) : (
              detail.versions.length > 1 && <p className="text-xs text-zinc-500">Pick an older version to compare it with the current one.</p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
