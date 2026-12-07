"use client";

import { useState, type FormEvent } from "react";
import { api, ApiError, ensureCsrf, type User } from "@/lib/api";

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
    "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 outline-none focus:border-blue-500 dark:border-zinc-700";

  return (
    <main className="flex min-h-full items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4" aria-label={mfaToken ? "two-factor" : mode}>
        <div>
          <h1 className="text-2xl font-semibold">Vero</h1>
          <p className="text-sm text-zinc-500">
            {mfaToken
              ? "Enter the 6-digit code from your authenticator app, or a recovery code."
              : COPY[mode].intro}
          </p>
        </div>
        {mfaToken ? (
          <label className="block space-y-1">
            <span className="text-sm">Authentication code</span>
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
              <span className="text-sm">Username</span>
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
              <span className="text-sm">Password</span>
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
                <span className="text-sm">Setup code</span>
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
          <p role="alert" className="text-sm text-red-600">
            {error}
          </p>
        )}
        <button
          type="submit"
          disabled={busy}
          className="w-full rounded-lg bg-blue-600 px-4 py-2 font-medium text-white disabled:opacity-50"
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
