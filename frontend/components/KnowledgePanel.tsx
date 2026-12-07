"use client";

import { useCallback, useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";
import { api, ApiError, uploadFile, type Doc, type KnowledgeBase, type Storage } from "@/lib/api";

type Props = { onClose: () => void; onChanged?: () => void };

const btn = "rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";
const field =
  "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";

export const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

export function DocStatus({ doc }: { doc: Doc }) {
  if (doc.status === "ready")
    return <span className="text-xs text-emerald-700 dark:text-emerald-400">Ready</span>;
  if (doc.status === "failed")
    return (
      <span className="text-xs text-red-600" title={doc.error ?? undefined}>
        Failed{doc.error ? `: ${doc.error}` : ""}
      </span>
    );
  return <span className="animate-pulse text-xs text-zinc-500">Reading…</span>;
}

function Documents({ kb, storage, onChanged }: { kb: KnowledgeBase; storage: Storage | null; onChanged: () => void }) {
  const [docs, setDocs] = useState<Doc[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const load = useCallback(async () => setDocs(await api.documents(kb.id)), [kb.id]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  // While anything is being read, refresh its status.
  const processing = docs.some((d) => d.status === "processing");
  useEffect(() => {
    if (!processing) return;
    const t = setInterval(() => void load().catch(() => undefined), 1500);
    return () => clearInterval(t);
  }, [processing, load]);

  async function upload(files: FileList | File[]) {
    setError(null);
    setBusy(true);
    const failures: string[] = [];
    for (const f of Array.from(files)) {
      try {
        await uploadFile({ kbId: kb.id }, f, (p) => setProgress(p));
      } catch (e) {
        failures.push(`${f.name}: ${errText(e)}`);
      }
      setProgress(null);
    }
    setBusy(false);
    if (failures.length) setError(failures.join("\n"));
    await load();
    onChanged();
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files.length) void upload(e.dataTransfer.files);
  }

  return (
    <div className="space-y-3">
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={`rounded-xl border-2 border-dashed p-4 text-center text-sm ${
          dragging ? "border-blue-500 bg-blue-50 dark:bg-blue-950/30" : "border-zinc-300 dark:border-zinc-700"
        }`}
      >
        <p className="mb-2 text-zinc-600 dark:text-zinc-400">Drop files here, or</p>
        <button type="button" className={primary} disabled={busy} onClick={() => inputRef.current?.click()}>
          {busy ? `Uploading…${progress !== null ? ` ${Math.round(progress * 100)}%` : ""}` : "Choose files"}
        </button>
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          aria-label="Upload documents"
          accept={storage?.accepted
            .filter((x) => storage.ocr || ![".png", ".jpg", ".jpeg", ".gif", ".webp"].includes(x))
            .join(",")}
          onChange={(e) => {
            if (e.target.files?.length) void upload(e.target.files);
            e.target.value = "";
          }}
        />
        {storage && (
          <p className="mt-2 text-xs text-zinc-500">
            PDF, Word, text, Markdown, HTML, CSV or JSON
            {storage.ocr ? ", scanned PDFs and photos of documents" : ""} · up to{" "}
            {formatBytes(storage.upload_max_bytes)} each
          </p>
        )}
      </div>
      {error && (
        <p role="alert" className="whitespace-pre-line text-sm text-red-600">
          {error}
        </p>
      )}
      {docs.length === 0 ? (
        <p className="text-sm text-zinc-500">No documents yet.</p>
      ) : (
        <ul aria-label="Documents" className="divide-y divide-zinc-200 dark:divide-zinc-800">
          {docs.map((d) => (
            <li key={d.id} className="flex items-center gap-2 py-2" data-testid="document" data-status={d.status}>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{d.name}</div>
                <div className="flex gap-2 text-xs text-zinc-500">
                  <DocStatus doc={d} />
                  <span>{formatBytes(d.size_bytes)}</span>
                  {d.pages ? <span>{d.pages} pages</span> : null}
                </div>
              </div>
              <button
                className="min-h-6 px-1 text-sm text-red-600"
                aria-label={`Delete ${d.name}`}
                onClick={async () => {
                  if (!window.confirm(`Delete "${d.name}"?`)) return;
                  try {
                    await api.deleteDocument(d.id);
                  } catch (e) {
                    setError(errText(e));
                  }
                  await load();
                  onChanged();
                }}
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function KnowledgePanel({ onClose, onChanged }: Props) {
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [storage, setStorage] = useState<Storage | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [list, st] = await Promise.all([api.knowledgeBases(), api.storage()]);
    setKbs(list);
    setStorage(st);
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  async function create(e: FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    try {
      const kb = await api.createKnowledgeBase(name.trim());
      setName("");
      await load();
      setSelected(kb.id);
      onChanged?.();
    } catch (err) {
      setError(errText(err));
    }
  }

  const kb = kbs.find((k) => k.id === selected) ?? null;

  return (
    <div className="fixed inset-0 z-40 flex items-end justify-center bg-black/40 sm:items-center" role="dialog" aria-label="Knowledge">
      <div className="max-h-[90%] w-full max-w-lg space-y-4 overflow-y-auto rounded-t-2xl bg-white p-5 dark:bg-zinc-900 sm:rounded-2xl">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold">
            {kb ? (
              <button className="mr-2 text-zinc-500" aria-label="Back to knowledge bases" onClick={() => setSelected(null)}>
                ←
              </button>
            ) : null}
            {kb ? kb.name : "Knowledge"}
          </h2>
          <button onClick={onClose} aria-label="Close knowledge" className="px-2 text-zinc-500">
            ✕
          </button>
        </div>
        {error && (
          <p role="alert" className="text-sm text-red-600">
            {error}
          </p>
        )}
        {kb ? (
          <Documents
            kb={kb}
            storage={storage}
            onChanged={() => {
              void load();
              onChanged?.();
            }}
          />
        ) : (
          <>
            <p className="text-sm text-zinc-500">
              Upload documents so Vero can answer from them and cite the passages it used. Group them into
              knowledge bases; a preset can be limited to some of them.
              {storage && !storage.vector_search && " Search is by keywords (no embedding service is configured)."}
            </p>
            <form onSubmit={create} className="flex gap-2" aria-label="New knowledge base">
              <input
                className={field}
                placeholder="New knowledge base name"
                aria-label="Knowledge base name"
                value={name}
                maxLength={100}
                onChange={(e) => setName(e.target.value)}
              />
              <button className={primary} disabled={!name.trim()}>
                Create
              </button>
            </form>
            {kbs.length === 0 ? (
              <p className="text-sm text-zinc-500">No knowledge bases yet.</p>
            ) : (
              <ul aria-label="Knowledge bases" className="divide-y divide-zinc-200 dark:divide-zinc-800">
                {kbs.map((k) => (
                  <li key={k.id} className="flex items-center gap-2 py-2">
                    <button className="min-w-0 flex-1 text-left" onClick={() => setSelected(k.id)}>
                      <span className="block truncate font-medium">{k.name}</span>
                      <span className="text-xs text-zinc-500">
                        {k.documents} {k.documents === 1 ? "document" : "documents"}
                      </span>
                    </button>
                    <button
                      className={btn}
                      aria-label={`Rename ${k.name}`}
                      onClick={async () => {
                        const n = window.prompt("Rename knowledge base", k.name)?.trim();
                        if (!n) return;
                        await api.patchKnowledgeBase(k.id, { name: n }).catch((e) => setError(errText(e)));
                        await load();
                      }}
                    >
                      Rename
                    </button>
                    <button
                      className="min-h-6 px-1 text-sm text-red-600"
                      aria-label={`Delete ${k.name}`}
                      onClick={async () => {
                        if (!window.confirm(`Delete "${k.name}" and all its documents?`)) return;
                        await api.deleteKnowledgeBase(k.id).catch((e) => setError(errText(e)));
                        await load();
                        onChanged?.();
                      }}
                    >
                      Delete
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {storage && (
              <p className="text-xs text-zinc-500">
                Storage used: {formatBytes(storage.used_bytes)} of {formatBytes(storage.quota_bytes)}
              </p>
            )}
          </>
        )}
      </div>
    </div>
  );
}
