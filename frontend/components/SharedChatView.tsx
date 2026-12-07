"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError, type SharedChat } from "@/lib/api";
import Markdown from "./Markdown";

type State = { kind: "loading" } | { kind: "ok"; chat: SharedChat } | { kind: "signin" } | { kind: "gone" } | { kind: "error"; text: string };

/** A chat someone shared: read-only, a copy of the messages as they were then. */
export default function SharedChatView({ token }: { token: string }) {
  const [state, setState] = useState<State>({ kind: "loading" });
  useEffect(() => {
    api
      .openShare(token)
      .then((chat) => setState({ kind: "ok", chat }))
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) setState({ kind: "signin" });
        else if (e instanceof ApiError && e.status === 404) setState({ kind: "gone" });
        else setState({ kind: "error", text: e instanceof ApiError ? e.message : "Could not open this link." });
      });
  }, [token]);

  if (state.kind !== "ok") {
    const text =
      state.kind === "loading"
        ? "Opening the shared chat…"
        : state.kind === "signin"
          ? "This chat is shared only with people who have an account here. Sign in, then open the link again."
          : state.kind === "gone"
            ? "This link doesn't work: it may have expired, been stopped, or sharing was turned off."
            : state.text;
    return (
      <main className="flex h-full flex-col items-center justify-center gap-4 p-6 text-center" aria-busy={state.kind === "loading"}>
        <span aria-hidden="true" className="orb-mini h-12 w-12" data-live={state.kind === "loading"} />
        <p className="max-w-md text-zinc-300" role={state.kind === "loading" ? undefined : "alert"}>
          {text}
        </p>
        {state.kind === "signin" && (
          <Link href="/" className="vero-primary rounded-xl px-4 py-2 text-sm font-medium text-white">
            Sign in
          </Link>
        )}
      </main>
    );
  }
  const { chat } = state;
  return (
    <main className="h-full overflow-y-auto">
      <div className="mx-auto w-full max-w-3xl space-y-6 px-4 py-6">
        <header className="space-y-1 border-b border-white/5 pb-4">
          <h1 className="text-xl font-semibold text-zinc-100" data-testid="shared-title">
            {chat.title}
          </h1>
          <p className="text-sm text-zinc-400">
            Shared by {chat.shared_by} on {new Date(chat.created_at).toLocaleDateString()} · read-only copy · link
            works until {new Date(chat.expires_at).toLocaleDateString()}
          </p>
        </header>
        <ul aria-label="Shared messages" className="space-y-6">
          {chat.messages.map((m, i) =>
            m.role === "user" ? (
              <li key={i} className="flex justify-end">
                <div className="bubble-user max-w-[85%] whitespace-pre-wrap rounded-3xl rounded-tr-md px-4 py-2.5 text-white">
                  {m.content}
                  {m.attachments.length > 0 && (
                    <div className="mt-1 text-xs text-white/75">Attached: {m.attachments.join(", ")}</div>
                  )}
                </div>
              </li>
            ) : (
              <li key={i} className="flex gap-3">
                <span aria-hidden="true" className="orb-mini mt-1 h-8 w-8 shrink-0" />
                <div className="bubble-vero min-w-0 flex-1 rounded-3xl rounded-tl-md px-4 py-3 text-zinc-100">
                  <Markdown text={m.content} />
                </div>
              </li>
            ),
          )}
        </ul>
        <p className="text-center text-[11px] text-zinc-500">
          Answers come from an AI model and can be wrong. Tool steps, sources and files aren&apos;t part of a shared chat.
        </p>
      </div>
    </main>
  );
}
