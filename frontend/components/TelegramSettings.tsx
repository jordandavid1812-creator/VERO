"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type TelegramStatus } from "@/lib/api";

const btn = "rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "rounded-lg vero-primary px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";
const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

/** Pair a Telegram account with a one-time code; chat with Vero there. */
export function TelegramAccount({ isOwner }: { isOwner: boolean }) {
  const [info, setInfo] = useState<TelegramStatus | null>(null);
  const [code, setCode] = useState<{ code: string; expires_at: string; link: string | null } | null>(null);
  const [msg, setMsg] = useState<{ ok?: string; error?: string }>({});
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setInfo(await api.telegram());
    } catch (e) {
      setMsg({ error: errText(e) });
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setMsg({});
    try {
      await fn();
    } catch (e) {
      setMsg({ error: errText(e) });
    } finally {
      setBusy(false);
    }
  }

  if (!info) return msg.error ? <p className="text-sm text-red-600">{msg.error}</p> : null;
  return (
    <div className="space-y-2 border-t border-zinc-200 pt-3 text-sm dark:border-zinc-800" aria-label="Telegram">
      <p className="font-medium">Telegram</p>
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
      {!info.available ? (
        <p className="text-zinc-500">
          Telegram isn&apos;t set up on this server. The operator adds a bot (VERO_TELEGRAM_BOT_TOKEN and
          VERO_TELEGRAM_WEBHOOK_SECRET) to turn it on.
        </p>
      ) : info.paired ? (
        <>
          <p>
            Paired with Telegram{info.username ? <> as <strong>@{info.username}</strong></> : null}.
          </p>
          <p className="text-xs text-zinc-500">
            In Telegram, Vero can read and look things up. Adding or updating a note or to-do can be approved with a button
            there; anything that sends, deletes, books or pays still needs your OK here.
          </p>
          <button
            type="button"
            className={btn}
            disabled={busy}
            onClick={() =>
              void run(async () => {
                if (!confirm("Unpair Telegram? Messages from it will be ignored.")) return;
                await api.unpairTelegram();
                setCode(null);
                await load();
              })
            }
          >
            Unpair Telegram
          </button>
        </>
      ) : (
        <>
          <p className="text-xs text-zinc-500">
            Get a one-time code and send it to the bot{info.bot_username ? <> @{info.bot_username}</> : null}. Messages
            from Telegram accounts that aren&apos;t paired are ignored.
          </p>
          {code ? (
            <div className="glass space-y-1 rounded-lg p-3" aria-label="Pairing code">
              <p>
                Send <code className="font-mono font-semibold tracking-wider">/start {code.code}</code> to the bot within 10
                minutes.
              </p>
              {code.link && (
                <a className="text-blue-400 underline" href={code.link} target="_blank" rel="noopener noreferrer">
                  Open in Telegram
                </a>
              )}
              <div>
                <button
                  type="button"
                  className={btn}
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      const now = await api.telegram();
                      setInfo(now);
                      if (now.paired) setCode(null);
                      else setMsg({ error: "Not paired yet. Send the code to the bot, then try again." });
                    })
                  }
                >
                  I&apos;ve sent it
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              className={primary}
              disabled={busy}
              onClick={() => void run(async () => setCode(await api.pairTelegram()))}
            >
              Pair Telegram
            </button>
          )}
        </>
      )}
      {info.available && isOwner && (
        <button
          type="button"
          className={btn}
          disabled={busy}
          onClick={() =>
            void run(async () => {
              await api.setupTelegram();
              setMsg({ ok: "Telegram will now send messages to this server." });
            })
          }
        >
          Connect the bot to this server
        </button>
      )}
    </div>
  );
}
