"use client";

import { useState } from "react";
import { api, ApiError, type ShareLink } from "@/lib/api";
import { usePrefs } from "@/lib/prefs";

/** Make a read-only link to the open chat. The link is shown once: only a hash of its
 * secret is kept, so it can't be shown again (it can be revoked in Settings). */
export default function ShareDialog({ chatId, title, onClose }: { chatId: string; title: string; onClose: () => void }) {
  const { get } = usePrefs();
  const scope = get<string>("sharing.links", "off");
  const longest = get<number>("sharing.max_days", 30);
  const [days, setDays] = useState(Math.min(7, longest));
  const [link, setLink] = useState<ShareLink | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      setLink(await api.createShare(chatId, days));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not make a link");
    } finally {
      setBusy(false);
    }
  }
  async function revoke() {
    if (!link) return;
    await api.revokeShare(link.id).catch(() => undefined);
    onClose();
  }

  return (
    <div className="vero-backdrop fixed inset-0 z-50 flex items-end justify-center sm:items-center" role="dialog" aria-label="Share chat">
      <div className="vero-sheet w-full max-w-md space-y-3 rounded-t-3xl p-5 sm:rounded-3xl">
        <div className="flex items-start justify-between gap-2">
          <h2 className="font-semibold">Share &ldquo;{title}&rdquo;</h2>
          <button onClick={onClose} aria-label="Close share" className="rounded-lg px-2 text-zinc-400 hover:bg-white/10 hover:text-white">
            ✕
          </button>
        </div>
        {scope === "off" ? (
          <p className="text-sm text-zinc-300">
            Sharing is turned off on this server. The owner can turn it on in Settings, Settings for everyone.
          </p>
        ) : link?.url ? (
          <>
            <p className="text-sm text-zinc-300">
              Anyone {link.scope === "members" ? "with an account here " : ""}who has this link can read the chat as it
              is now, until {new Date(link.expires_at).toLocaleDateString()}. Copy it now: it won&apos;t be shown again.
            </p>
            <div className="flex gap-2">
              <input
                readOnly
                value={link.url}
                aria-label="Share link"
                onFocus={(e) => e.target.select()}
                className="min-w-0 flex-1 rounded-lg border border-zinc-700 bg-transparent px-2.5 py-1.5 font-mono text-xs"
              />
              <button
                type="button"
                className="vero-primary rounded-lg px-3 py-1.5 text-sm text-white"
                onClick={() => {
                  void navigator.clipboard?.writeText(link.url!);
                  setCopied(true);
                }}
              >
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
            <button type="button" onClick={() => void revoke()} className="text-xs text-red-300 hover:underline">
              Stop sharing this link
            </button>
          </>
        ) : (
          <>
            <ul className="list-disc space-y-1 pl-5 text-sm text-zinc-300">
              <li>
                {scope === "public"
                  ? "Anyone who has the link can read it, without signing in."
                  : "Only people with an account on this Vero can open it."}
              </li>
              <li>It is a copy of the messages shown now. Later messages aren&apos;t added.</li>
              <li>Tool steps, sources, memories and file contents are never included.</li>
              <li>Search engines are asked not to index it. You can stop sharing at any time.</li>
            </ul>
            <label className="flex items-center gap-2 text-sm">
              Link works for
              <select
                aria-label="Days the link works"
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
                className="rounded-lg border border-zinc-700 bg-transparent px-2 py-1 text-sm"
              >
                {[1, 7, 30, 90, 365]
                  .filter((d) => d <= longest)
                  .concat([1, 7, 30, 90, 365].includes(longest) ? [] : [longest])
                  .map((d) => (
                    <option key={d} value={d}>
                      {d} {d === 1 ? "day" : "days"}
                    </option>
                  ))}
              </select>
            </label>
            <button
              type="button"
              disabled={busy}
              onClick={() => void create()}
              className="vero-primary w-full rounded-xl px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              Create link
            </button>
          </>
        )}
        {error && (
          <p role="alert" className="text-sm text-red-300">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
