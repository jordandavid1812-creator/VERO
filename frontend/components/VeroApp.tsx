"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ensureCsrf, type AuthStatus, type User } from "@/lib/api";
import AuthForm from "./AuthForm";
import ChatShell from "./ChatShell";
import { PrefsProvider } from "@/lib/prefs";

export default function VeroApp() {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Invite links carry the code in the URL fragment (#invite=...), which browsers
  // never send to the server, so it stays out of request logs and Referer headers.
  const [inviteCode, setInviteCode] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const m = /^#invite=([A-Za-z0-9_-]{10,128})$/.exec(window.location.hash);
    setInviteCode(m ? m[1] : null);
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
          <p className="mb-4 text-red-300">{error}</p>
          <button className="vero-chip rounded-xl px-4 py-2" onClick={() => void refresh()}>
            Retry
          </button>
        </div>
      </main>
    );
  }
  if (!status) {
    return (
      <main className="flex h-full flex-col items-center justify-center gap-4" aria-busy="true">
        <span aria-hidden="true" className="orb-mini h-12 w-12" data-live="true" />
        <span className="shimmer text-sm font-medium">Loading…</span>
      </main>
    );
  }
  if (!status.user) {
    const mode = status.setup_required ? "setup" : inviteCode ? "register" : "login";
    return (
      <AuthForm
        key={mode}
        mode={mode}
        inviteCode={inviteCode ?? undefined}
        onDone={(user: User) => {
          if (inviteCode) history.replaceState(null, "", window.location.pathname);
          setInviteCode(null);
          setStatus({ setup_required: false, user });
        }}
      />
    );
  }
  return (
    <PrefsProvider key={status.user.id}>
      <ChatShell
        user={status.user}
        onLogout={async () => {
          await api.logout().catch(() => undefined);
          await refresh();
        }}
        onAccountDeleted={() => void refresh()}
      />
    </PrefsProvider>
  );
}
