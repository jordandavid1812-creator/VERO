"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ensureCsrf, type AuthStatus, type User } from "@/lib/api";
import AuthForm from "./AuthForm";
import ChatShell from "./ChatShell";

export default function VeroApp() {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      await ensureCsrf();
      setStatus(await api.status());
      setError(null);
    } catch {
      setError("Cannot reach the Vero API. Is the backend running?");
    }
  }, []);

  useEffect(() => {
    // Initial load: fetch auth state once on mount.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
  }, [refresh]);

  if (error) {
    return (
      <main className="flex h-full items-center justify-center p-6 text-center">
        <div>
          <p className="mb-4 text-red-600">{error}</p>
          <button className="rounded-lg border px-4 py-2" onClick={() => void refresh()}>
            Retry
          </button>
        </div>
      </main>
    );
  }
  if (!status) {
    return <main className="flex h-full items-center justify-center text-zinc-500">Loading…</main>;
  }
  if (!status.user) {
    return (
      <AuthForm
        mode={status.setup_required ? "setup" : "login"}
        onDone={(user: User) => setStatus({ setup_required: false, user })}
      />
    );
  }
  return (
    <ChatShell
      user={status.user}
      onLogout={async () => {
        await api.logout().catch(() => undefined);
        await refresh();
      }}
    />
  );
}
