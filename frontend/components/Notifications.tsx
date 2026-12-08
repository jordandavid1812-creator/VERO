"use client";

// Notifications: the bell in the header (the in-app list), the settings for where they are
// sent (this browser, a verified email address, Telegram) and quiet hours, and the picker a
// task or watcher uses to choose its own channels.

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, notifyApi, type AppNotification, type NotifyChannel, type NotifySettings } from "@/lib/api";
import { disablePush, enablePush, pushState, type PushState } from "@/lib/push";
import { IconBell } from "./Icons";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");
const btn = "rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const field =
  "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";
const NAMES: Record<NotifyChannel, string> = { push: "This browser and your other browsers", email: "Email", telegram: "Telegram" };
const SHORT: Record<NotifyChannel, string> = { push: "Push", email: "Email", telegram: "Telegram" };
/** Fired when this page made a notification (a test, a task run now): the bell reloads. */
const REFRESH = "vero:notifications";
export const refreshNotifications = () => window.dispatchEvent(new Event(REFRESH));
const localZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

function ago(iso: string): string {
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  const s = Math.max(0, (Date.now() - d.getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** The header bell: unread count, and the list on click. */
export function NotificationsBell({ onOpen }: { onOpen: (link: string) => void }) {
  const [items, setItems] = useState<AppNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await notifyApi.list();
      setItems(r.items);
      setUnread(r.unread);
    } catch {
      // Optional, like memory.
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
    const t = window.setInterval(() => document.visibilityState === "visible" && void load(), 60_000);
    const onFocus = () => void load();
    window.addEventListener("focus", onFocus);
    window.addEventListener(REFRESH, onFocus);
    return () => {
      window.clearInterval(t);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener(REFRESH, onFocus);
    };
  }, [load]);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function toggle() {
    if (open) return setOpen(false);
    setOpen(true);
    await load();
    if (unread > 0) {
      await notifyApi.markRead().catch(() => undefined);
      setUnread(0);
    }
  }

  return (
    <div className="relative" ref={box}>
      <button
        type="button"
        onClick={() => void toggle()}
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
        aria-expanded={open}
        className="relative rounded-xl p-2 text-zinc-400 transition hover:bg-white/5 hover:text-white"
      >
        <IconBell className="h-5 w-5" />
        {unread > 0 && (
          <span aria-hidden="true" className="absolute -right-0.5 -top-0.5 min-w-4 rounded-full bg-amber-400 px-1 text-center text-[10px] font-semibold leading-4 text-amber-950">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div
          role="region"
          aria-label="Notifications list"
          className="fixed left-3 right-3 top-14 z-30 overflow-hidden rounded-2xl border border-white/10 bg-[#0c1024] shadow-2xl sm:absolute sm:left-auto sm:right-0 sm:top-11 sm:w-[22rem]"
        >
          <p className="border-b border-white/5 px-4 py-2.5 text-sm font-medium text-zinc-100">Notifications</p>
          {items.length === 0 ? (
            <p className="px-4 py-6 text-center text-sm text-zinc-500">
              Nothing yet. Scheduled tasks, watchers and reminders will show up here.
            </p>
          ) : (
            <ul className="max-h-96 divide-y divide-white/5 overflow-y-auto">
              {items.map((n) => (
                <li key={n.id}>
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      onOpen(n.link);
                    }}
                    className="flex w-full gap-3 px-4 py-2.5 text-left hover:bg-white/5"
                  >
                    <span aria-hidden="true" className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${n.read ? "bg-transparent" : "bg-cyan-400"}`} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm text-zinc-100">{n.title}</span>
                      {n.body && <span className="block text-xs text-zinc-400">{n.body}</span>}
                      <span className="block text-[11px] text-zinc-500">
                        {ago(n.created_at)}
                        {Object.entries(n.delivered).map(([ch, st]) => (
                          <span key={ch} title={st}>
                            {" · "}
                            {SHORT[ch as NotifyChannel] ?? ch} {st === "sent" ? "sent" : st.startsWith("held") ? "held" : "not sent"}
                          </span>
                        ))}
                      </span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** Settings, Notifications. */
export function NotificationSettingsForm() {
  const [s, setS] = useState<NotifySettings | null>(null);
  const [push, setPush] = useState<PushState>("off");
  const [msg, setMsg] = useState<{ ok?: string; error?: string }>({});
  const [busy, setBusy] = useState(false);
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [quiet, setQuiet] = useState({ start: "", end: "" });

  const load = useCallback(async () => {
    const r = await notifyApi.settings();
    setS(r);
    setQuiet({ start: r.quiet_start ?? "", end: r.quiet_end ?? "" });
    setEmail((e) => e || r.email || "");
    setPush(await pushState());
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setMsg({ error: errText(e) }));
  }, [load]);

  async function run(fn: () => Promise<string | void>) {
    setBusy(true);
    setMsg({});
    try {
      const ok = await fn();
      await load();
      if (ok) setMsg({ ok });
    } catch (e) {
      setMsg({ error: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  if (!s) return msg.error ? <p className="text-sm text-red-600">{msg.error}</p> : null;
  const toggleChannel = (ch: NotifyChannel, on: boolean) =>
    void run(async () => {
      const channels = on ? [...s.channels, ch] : s.channels.filter((c) => c !== ch);
      await notifyApi.save({ channels });
    });

  return (
    <div className="space-y-4 text-sm">
      <p className="text-xs text-zinc-500">
        Every notification is in the bell at the top. These say where else they go. Messages are short and written by Vero
        itself (never text from a web page or an email), and the details stay here behind your login.
      </p>
      {msg.error && (
        <p role="alert" className="text-sm text-red-600">
          {msg.error}
        </p>
      )}
      {msg.ok && (
        <p role="status" className="text-sm text-emerald-500">
          {msg.ok}
        </p>
      )}

      <fieldset className="space-y-1.5">
        <legend className="font-medium">Send them to</legend>
        {(["push", "email", "telegram"] as NotifyChannel[]).map((ch) => {
          const available = s.available.includes(ch);
          return (
            <label key={ch} className={`flex items-center gap-2 ${available ? "" : "opacity-50"}`}>
              <input
                type="checkbox"
                checked={s.channels.includes(ch)}
                disabled={busy || !available}
                onChange={(e) => toggleChannel(ch, e.target.checked)}
              />
              {NAMES[ch]}
              {!available && <span className="text-xs text-zinc-500">(not set up on this server)</span>}
            </label>
          );
        })}
        <p className="text-xs text-zinc-500">A scheduled task or a watcher can choose its own in its panel.</p>
      </fieldset>
      <button
        type="button"
        className={btn}
        disabled={busy}
        onClick={() => void run(async () => (await notifyApi.test(), refreshNotifications(), "Sent a test notification."))}
      >
        Send a test
      </button>

      <div className="space-y-2" aria-label="Browser notifications">
        <p className="font-medium">This browser</p>
        {push === "unsupported" ? (
          <p className="text-zinc-500">This browser can&apos;t show notifications from websites.</p>
        ) : push === "denied" ? (
          <p className="text-zinc-500">Notifications are blocked for this site. Allow them in the browser&apos;s site settings, then come back.</p>
        ) : (
          <div className="flex flex-wrap gap-2">
            {push === "on" ? (
              <button type="button" className={btn} disabled={busy} onClick={() => void run(async () => void (await disablePush()))}>
                Turn off for this browser
              </button>
            ) : (
              <button
                type="button"
                className={btn}
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const st = await enablePush(s.push_key);
                    if (st === "denied") throw new ApiError(400, "Notifications were blocked in the browser.");
                    return st === "on" ? "This browser will get notifications." : undefined;
                  })
                }
              >
                Turn on for this browser
              </button>
            )}
          </div>
        )}
        {s.browsers.length > 0 && (
          <ul aria-label="Browsers that get notifications" className="space-y-1">
            {s.browsers.map((b) => (
              <li key={b.id} className="flex items-center gap-2 text-xs text-zinc-400">
                <span className="flex-1">{b.label}</span>
                <button
                  type="button"
                  className="text-red-500 hover:underline"
                  aria-label={`Stop notifications to ${b.label}`}
                  disabled={busy}
                  onClick={() => void run(() => notifyApi.removeBrowser(b.id))}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
        <p className="text-xs text-zinc-500">
          Notifications go through your browser maker&apos;s push service (Google, Mozilla, Apple or Microsoft), encrypted
          so that only this browser can read them.
        </p>
      </div>

      {s.available.includes("email") && (
        <div className="space-y-2" aria-label="Email notifications">
          <p className="font-medium">Email</p>
          {s.email && s.email_verified && (
            <p className="text-xs text-emerald-500">
              Confirmed: <strong>{s.email}</strong>
            </p>
          )}
          <form
            className="flex gap-2"
            onSubmit={(e: FormEvent) => {
              e.preventDefault();
              void run(async () => {
                await notifyApi.setEmail(email);
                setCodeSent(true);
                return "We sent a 6-digit code to that address.";
              });
            }}
          >
            <input className={field} type="email" autoComplete="email" aria-label="Email address" placeholder="you@example.com" value={email} onChange={(e) => setEmail(e.target.value)} required />
            <button type="submit" className={`${btn} shrink-0`} disabled={busy}>
              Send code
            </button>
          </form>
          {(codeSent || (s.email && !s.email_verified)) && (
            <form
              className="flex gap-2"
              onSubmit={(e: FormEvent) => {
                e.preventDefault();
                void run(async () => {
                  await notifyApi.verifyEmail(code.trim());
                  setCode("");
                  setCodeSent(false);
                  return "Email confirmed.";
                });
              }}
            >
              <input className={field} inputMode="numeric" autoComplete="one-time-code" pattern="\d{6}" maxLength={6} aria-label="Confirmation code" placeholder="6-digit code" value={code} onChange={(e) => setCode(e.target.value)} required />
              <button type="submit" className={`${btn} shrink-0`} disabled={busy}>
                Confirm
              </button>
            </form>
          )}
        </div>
      )}

      {s.available.includes("telegram") && (
        <p className="text-xs text-zinc-500">
          Telegram: {s.telegram_paired ? "paired. Notifications can go to your chat with the bot." : "pair your account in Connected accounts first."}
        </p>
      )}

      <form
        className="space-y-2"
        aria-label="Quiet hours"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          void run(async () => {
            await notifyApi.save({ quiet_start: quiet.start || null, quiet_end: quiet.end || null, timezone: localZone() });
            return quiet.start ? "Quiet hours saved." : "Quiet hours are off.";
          });
        }}
      >
        <p className="font-medium">Quiet hours</p>
        <p className="text-xs text-zinc-500">
          Nothing is sent during these hours; it waits until they end. The bell still shows it. Times are in {s.timezone === localZone() ? s.timezone : localZone()}.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs text-zinc-400">
            From
            <input type="time" className={`${field} w-auto`} aria-label="Quiet from" value={quiet.start} onChange={(e) => setQuiet({ ...quiet, start: e.target.value })} />
          </label>
          <label className="flex items-center gap-1.5 text-xs text-zinc-400">
            to
            <input type="time" className={`${field} w-auto`} aria-label="Quiet until" value={quiet.end} onChange={(e) => setQuiet({ ...quiet, end: e.target.value })} />
          </label>
          <button type="submit" className={btn} disabled={busy}>
            Save
          </button>
          {(s.quiet_start || quiet.start) && (
            <button
              type="button"
              className={btn}
              disabled={busy}
              onClick={() => {
                setQuiet({ start: "", end: "" });
                void run(async () => (await notifyApi.save({ quiet_start: null, quiet_end: null }), "Quiet hours are off."));
              }}
            >
              Turn off
            </button>
          )}
        </div>
      </form>
    </div>
  );
}

const PICKS: { value: string; label: string; channels: NotifyChannel[] | null }[] = [
  { value: "default", label: "Notify: my defaults", channels: null },
  { value: "none", label: "Notify: in Vero only", channels: [] },
  { value: "push", label: "Notify: push", channels: ["push"] },
  { value: "email", label: "Notify: email", channels: ["email"] },
  { value: "telegram", label: "Notify: Telegram", channels: ["telegram"] },
  { value: "all", label: "Notify: everywhere", channels: ["push", "email", "telegram"] },
];

function pickOf(channels: NotifyChannel[] | null): string {
  if (channels === null) return "default";
  if (channels.length === 0) return "none";
  if (channels.length === 1) return channels[0];
  return "all";
}

/** Where a task's runs or a watcher's findings are sent. */
export function ChannelPicker({
  name,
  channels,
  disabled,
  onPick,
}: {
  name: string;
  channels: NotifyChannel[] | null;
  disabled: boolean;
  onPick: (channels: NotifyChannel[] | null) => void;
}) {
  return (
    <select
      aria-label={`Notifications for ${name}`}
      title="Where to tell you when this has news (besides the bell)"
      value={pickOf(channels)}
      disabled={disabled}
      onChange={(e) => {
        const pick = PICKS.find((p) => p.value === e.target.value);
        if (pick) onPick(pick.channels);
      }}
      className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-1 text-xs text-zinc-200"
    >
      {PICKS.map((p) => (
        <option key={p.value} value={p.value}>
          {p.label}
        </option>
      ))}
    </select>
  );
}
