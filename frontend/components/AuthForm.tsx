"use client";

import { useState, type FormEvent } from "react";
import { api, ApiError, ensureCsrf, type User } from "@/lib/api";
import Orb from "./Orb";

export type AuthMode = "setup" | "login" | "register";
type Props = { mode: AuthMode; inviteCode?: string; onDone: (user: User) => void };

const COPY: Record<AuthMode, { intro: string; submit: string }> = {
  setup: {
    intro: "Create the owner account. The setup code is printed in the API server log.",
    submit: "Create account",
  },
  login: { intro: "Sign in to continue.", submit: "Sign in" },
  register: { intro: "You were invited to Vero. Choose a username and password.", submit: "Join" },
};

export default function AuthForm({ mode, inviteCode, onDone }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [setupToken, setSetupToken] = useState("");
  const [mfaToken, setMfaToken] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const newPassword = mode !== "login";

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await ensureCsrf();
      if (mfaToken) {
        const res = await api.loginMfa(mfaToken, code);
        if (res.user) onDone(res.user);
      } else if (mode === "setup") {
        onDone(await api.setup(username, password, setupToken));
      } else if (mode === "register") {
        onDone(await api.register(inviteCode ?? "", username, password));
      } else {
        const res = await api.login(username, password);
        if (res.user) onDone(res.user);
        else if (res.mfa_required && res.mfa_token) {
          setMfaToken(res.mfa_token);
          setPassword("");
        }
      }
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : "Something went wrong";
      if (mfaToken && err instanceof ApiError && /expired/i.test(msg)) {
        setMfaToken(null); // challenge gone: start over with the password
        setCode("");
      }
      setError(msg);
    } finally {
      setBusy(false);
    }
  }

  const input =
    "w-full rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2.5 text-zinc-100 outline-none transition placeholder:text-zinc-500 focus:border-violet-400/70 focus:bg-white/[0.06]";

  return (
    <main className="flex min-h-full flex-col items-center justify-center p-6">
      <Orb className="-mb-6 h-40 w-40 sm:h-48 sm:w-48" />
      <form
        onSubmit={submit}
        className="vero-sheet vero-rise w-full max-w-sm space-y-4 rounded-3xl p-6"
        aria-label={mfaToken ? "two-factor" : mode}
      >
        <div className="text-center">
          <div className="mb-3 flex justify-center">
            <span className="flex h-11 w-11 items-center justify-center rounded-2xl bg-[#0b0e1c] shadow-[0_0_24px_-6px_rgba(124,58,237,0.8)] ring-1 ring-white/10">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/vero-mark.png" alt="" className="h-6 w-6 object-contain" />
            </span>
          </div>
          <h1 className="text-2xl font-semibold tracking-[0.18em]">VERO</h1>
          <p className="mt-1 text-sm text-zinc-400">
            {mfaToken
              ? "Enter the 6-digit code from your authenticator app, or a recovery code."
              : COPY[mode].intro}
          </p>
        </div>
        {mfaToken ? (
          <label className="block space-y-1">
            <span className="text-sm text-zinc-300">Authentication code</span>
            <input
              className={input}
              name="code"
              inputMode="numeric"
              autoComplete="one-time-code"
              autoFocus
              value={code}
              onChange={(e) => setCode(e.target.value)}
              required
            />
          </label>
        ) : (
          <>
            <label className="block space-y-1">
              <span className="text-sm text-zinc-300">Username</span>
              <input
                className={input}
                name="username"
                autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
              />
            </label>
            <label className="block space-y-1">
              <span className="text-sm text-zinc-300">Password</span>
              <input
                className={input}
                name="password"
                type="password"
                autoComplete={newPassword ? "new-password" : "current-password"}
                minLength={newPassword ? 12 : 1}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
              {newPassword && <span className="text-xs text-zinc-500">At least 12 characters.</span>}
            </label>
            {mode === "setup" && (
              <label className="block space-y-1">
                <span className="text-sm text-zinc-300">Setup code</span>
                <input
                  className={input}
                  name="setup_token"
                  autoComplete="off"
                  value={setupToken}
                  onChange={(e) => setSetupToken(e.target.value)}
                  required
                />
              </label>
            )}
          </>
        )}
        {error && (
          <p role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
            {error}
          </p>
        )}
        <button
          type="submit"
          disabled={busy}
          className="vero-primary w-full rounded-xl px-4 py-2.5 font-semibold"
        >
          {mfaToken ? "Verify" : COPY[mode].submit}
        </button>
        {mfaToken && (
          <button
            type="button"
            className="w-full text-sm text-zinc-500 hover:underline"
            onClick={() => {
              setMfaToken(null);
              setCode("");
              setError(null);
            }}
          >
            Back
          </button>
        )}
      </form>
    </main>
  );
}
