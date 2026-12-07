"use client";

import { useState, type FormEvent } from "react";
import { api, ApiError, ensureCsrf, type User } from "@/lib/api";

type Props = { mode: "setup" | "login"; onDone: (user: User) => void };

export default function AuthForm({ mode, onDone }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [setupToken, setSetupToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await ensureCsrf();
      const user =
        mode === "setup"
          ? await api.setup(username, password, setupToken)
          : await api.login(username, password);
      onDone(user);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  const input =
    "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 outline-none focus:border-blue-500 dark:border-zinc-700";

  return (
    <main className="flex min-h-full items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4" aria-label={mode}>
        <div>
          <h1 className="text-2xl font-semibold">Nova</h1>
          <p className="text-sm text-zinc-500">
            {mode === "setup"
              ? "Create the owner account. The setup code is printed in the API server log."
              : "Sign in to continue."}
          </p>
        </div>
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
            autoComplete={mode === "setup" ? "new-password" : "current-password"}
            minLength={mode === "setup" ? 12 : 1}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          {mode === "setup" && <span className="text-xs text-zinc-500">At least 12 characters.</span>}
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
          {mode === "setup" ? "Create account" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
