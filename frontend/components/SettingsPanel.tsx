"use client";

import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import QRCode from "qrcode";
import {
  api,
  ApiError,
  downloadExport,
  type Account,
  type AdminUser,
  type GoogleService,
  type Integrations,
  type Invite,
  type PermissionMode,
  type PermissionRule,
  type ToolSettings,
  type User,
} from "@/lib/api";
import { toolLabel } from "./ToolSteps";
import { Connections, Hooks } from "./ConnectionsSettings";
import { Preferences, Provenance, ShareLinks, Shortcuts, Workspace } from "./PreferencesSettings";
import { usePrefs } from "@/lib/prefs";
import { SyncSources } from "./SyncSettings";
import { TelegramAccount } from "./TelegramSettings";
import { NotificationSettingsForm } from "./Notifications";
import { ConnectionsList, ToolPolicy } from "./SecurityCenter";

type Props = { user: User; onClose: () => void; onAccountDeleted: () => void };

const field =
  "w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-blue-500 dark:border-zinc-700";
const btn = "rounded-lg border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700 disabled:opacity-50";
const primary = "rounded-lg vero-primary px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";
const danger = "rounded-lg bg-red-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

const SERVICE_LABEL: Record<string, string> = { email: "Gmail", calendar: "Calendar", drive: "Drive (read-only)" };

function Accounts() {
  const [info, setInfo] = useState<Integrations | null>(null);
  const [email, setEmail] = useState(true);
  const [calendar, setCalendar] = useState(true);
  const [drive, setDrive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try {
      setInfo(await api.integrations());
    } catch (e) {
      setError(errText(e));
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);
  const g = info?.google;
  async function connect() {
    setBusy(true);
    setError(null);
    try {
      const services: GoogleService[] = [
        ...(email ? (["email"] as const) : []),
        ...(calendar ? (["calendar"] as const) : []),
        ...(drive ? (["drive"] as const) : []),
      ];
      const { url } = await api.startGoogle(services);
      window.location.assign(url);
    } catch (e) {
      setError(errText(e));
      setBusy(false);
    }
  }
  async function disconnect() {
    if (!confirm("Disconnect Google? Vero will lose access, and the sign-in is revoked at Google.")) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.disconnectGoogle();
      if (!r.revoked) setError("Disconnected here, but Google didn't confirm the revocation. You can also remove Vero in your Google account's security settings.");
      await load();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }
  if (!g) return <Msg error={error} />;
  return (
    <div className="space-y-2 text-sm" aria-label="Google">
      <Msg error={error} />
      {!g.available ? (
        <p className="text-zinc-500">
          Google isn&apos;t set up on this server. The operator adds a Google OAuth client (VERO_GOOGLE_CLIENT_ID and
          VERO_GOOGLE_CLIENT_SECRET) to turn it on.
        </p>
      ) : g.connected ? (
        <>
          <p>
            Google connected{g.email ? <> as <strong>{g.email}</strong></> : null}:{" "}
            {g.services.map((s) => SERVICE_LABEL[s] ?? s).join(", ")}.
          </p>
          <p className="text-xs text-zinc-500">
            Vero can search and read these. Sending an email or creating an event always asks you first, showing exactly
            what will be sent.
          </p>
          <button type="button" disabled={busy} onClick={() => void disconnect()} className={btn}>
            Disconnect Google
          </button>
        </>
      ) : (
        <>
          <p className="text-xs text-zinc-500">
            Connect your own Google account. Vero asks Google only for what you tick, keeps the sign-in encrypted on this
            server, and asks you before sending or booking anything.
          </p>
          <div className="flex flex-wrap gap-4">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={email} onChange={(e) => setEmail(e.target.checked)} /> Gmail
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={calendar} onChange={(e) => setCalendar(e.target.checked)} /> Calendar
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={drive} onChange={(e) => setDrive(e.target.checked)} /> Drive (read-only)
            </label>
          </div>
          <button type="button" disabled={busy || (!email && !calendar && !drive)} onClick={() => void connect()} className={primary}>
            Connect Google
          </button>
        </>
      )}
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-3 border-t border-zinc-200 pt-4 dark:border-zinc-800" aria-label={title}>
      <h3 className="font-medium">{title}</h3>
      {children}
    </section>
  );
}

function Msg({ ok, error }: { ok?: string | null; error?: string | null }) {
  if (error)
    return (
      <p role="alert" className="text-sm text-red-600">
        {error}
      </p>
    );
  if (ok)
    return (
      <p role="status" className="text-sm text-green-700 dark:text-green-500">
        {ok}
      </p>
    );
  return null;
}

function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  return (
    <div className="space-y-2 rounded-lg border border-amber-400 p-3">
      <p className="text-sm">
        Save these recovery codes somewhere safe. Each works once if you lose your authenticator.
        They will not be shown again.
      </p>
      <ul aria-label="Recovery codes" className="grid grid-cols-2 gap-1 font-mono text-sm">
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <button className={btn} onClick={() => void navigator.clipboard?.writeText(codes.join("\n"))}>
        Copy
      </button>{" "}
      <button className={primary} onClick={onDone}>
        I saved them
      </button>
    </div>
  );
}

// -- password -----------------------------------------------------------------------------
function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [msg, setMsg] = useState<{ ok?: string; error?: string }>({});
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await api.changePassword(current, next);
      setCurrent("");
      setNext("");
      setMsg({ ok: "Password changed. Other devices were signed out." });
    } catch (err) {
      setMsg({ error: errText(err) });
    }
  }
  return (
    <form onSubmit={submit} className="space-y-2" aria-label="Change password">
      <input className={field} type="password" placeholder="Current password" aria-label="Current password"
        autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
      <input className={field} type="password" placeholder="New password (12+ characters)" aria-label="New password"
        autoComplete="new-password" minLength={12} value={next} onChange={(e) => setNext(e.target.value)} required />
      <button className={btn} type="submit">Change password</button>
      <Msg {...msg} />
    </form>
  );
}

// -- two-factor -------------------------------------------------------------------------
function TwoFactor({ account, reload }: { account: Account; reload: () => Promise<void> }) {
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [enrol, setEnrol] = useState<{ secret: string; qr: string } | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function start(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const r = await api.totpSetup(password);
      setPassword("");
      setEnrol({ secret: r.secret, qr: await QRCode.toDataURL(r.otpauth_uri, { margin: 1, width: 192 }) });
    } catch (err) {
      setError(errText(err));
    }
  }
  async function confirm(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const r = await api.totpEnable(code);
      setCode("");
      setEnrol(null);
      setCodes(r.recovery_codes);
    } catch (err) {
      setError(errText(err));
    }
  }
  async function act(kind: "disable" | "regen") {
    setError(null);
    try {
      if (kind === "disable") await api.totpDisable(password, code);
      else setCodes((await api.newRecoveryCodes(password, code)).recovery_codes);
      setPassword("");
      setCode("");
      if (kind === "disable") await reload();
    } catch (err) {
      setError(errText(err));
    }
  }

  if (codes)
    return (
      <RecoveryCodes
        codes={codes}
        onDone={() => {
          setCodes(null);
          void reload();
        }}
      />
    );

  if (enrol)
    return (
      <form onSubmit={confirm} className="space-y-2" aria-label="Confirm two-factor">
        <p className="text-sm">Scan this with an authenticator app, then enter the code it shows.</p>
        {/* eslint-disable-next-line @next/next/no-img-element -- local data: URL, not a remote image */}
        <img src={enrol.qr} alt="Two-factor QR code" width={192} height={192} className="rounded bg-white" />
        <p className="text-xs text-zinc-500">
          Or enter this key: <code className="break-all" data-testid="totp-secret">{enrol.secret}</code>
        </p>
        <input className={field} inputMode="numeric" autoComplete="one-time-code" placeholder="6-digit code"
          aria-label="Authenticator code" value={code} onChange={(e) => setCode(e.target.value)} required />
        <button className={primary} type="submit">Turn on</button>
        <Msg error={error} />
      </form>
    );

  if (!account.totp_enabled)
    return (
      <form onSubmit={start} className="space-y-2" aria-label="Start two-factor">
        <p className="text-sm text-zinc-500">Off. Protect sign-in with a code from an authenticator app.</p>
        <input className={field} type="password" placeholder="Your password" aria-label="Password for two-factor"
          autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        <button className={btn} type="submit">Set up two-factor</button>
        <Msg error={error} />
      </form>
    );

  return (
    <form className="space-y-2" aria-label="Manage two-factor" onSubmit={(e) => {
        e.preventDefault();
        void act("disable");
      }}>
      <p className="text-sm">
        On · {account.recovery_codes_left} recovery code{account.recovery_codes_left === 1 ? "" : "s"} left
      </p>
      <input className={field} type="password" placeholder="Your password" aria-label="Password for two-factor"
        autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
      <input className={field} placeholder="Authenticator or recovery code" aria-label="Authenticator code"
        autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} required />
      <div className="flex gap-2">
        <button className={btn} type="submit">Turn off</button>
        <button className={btn} type="button" onClick={() => void act("regen")}>
          New recovery codes
        </button>
      </div>
      <Msg error={error} />
    </form>
  );
}

// -- data -------------------------------------------------------------------------------
function YourData({ account, onDeleted }: { account: Account; onDeleted: () => void }) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [typed, setTyped] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function remove(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api.deleteAccount(password, account.totp_enabled ? code : null);
      onDeleted();
    } catch (err) {
      setError(errText(err));
    }
  }

  return (
    <div className="space-y-3">
      <div>
        <button className={btn} onClick={() => void downloadExport().catch((e) => setError(errText(e)))}>
          Export my data
        </button>
        <p className="mt-1 text-xs text-zinc-500">
          A JSON file with your chats, presets and account history. Passwords and 2FA secrets are never included.
        </p>
      </div>
      {!open ? (
        <button className="text-sm text-red-600 hover:underline" onClick={() => setOpen(true)}>
          Delete my account…
        </button>
      ) : (
        <form onSubmit={remove} className="space-y-2 rounded-lg border border-red-400 p-3" aria-label="Delete account">
          <p className="text-sm">
            This permanently erases your account, chats, presets and history. It cannot be undone.
            {account.role === "owner" && " As the owner, remove every other user first."}
          </p>
          <input className={field} type="password" placeholder="Your password" aria-label="Password to delete"
            autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          {account.totp_enabled && (
            <input className={field} placeholder="Authenticator or recovery code" aria-label="Code to delete"
              value={code} onChange={(e) => setCode(e.target.value)} required />
          )}
          <input className={field} placeholder='Type "DELETE" to confirm' aria-label="Type DELETE to confirm"
            value={typed} onChange={(e) => setTyped(e.target.value)} required />
          <div className="flex gap-2">
            <button className={danger} type="submit" disabled={typed !== "DELETE"}>Delete forever</button>
            <button className={btn} type="button" onClick={() => setOpen(false)}>Cancel</button>
          </div>
        </form>
      )}
      <Msg error={error} />
    </div>
  );
}

// -- admin ------------------------------------------------------------------------------
function Admin({ me }: { me: Account }) {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [role, setRole] = useState<"user" | "admin">("user");
  const [link, setLink] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const isOwner = me.role === "owner";

  const load = useCallback(async () => {
    const [u, i] = await Promise.all([api.users(), api.invites()]);
    setUsers(u);
    setInvites(i);
  }, []);
  useEffect(() => {
    // Initial fetch when the panel opens.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  async function run(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(errText(e));
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <h4 className="mb-2 text-sm font-medium">Users</h4>
        <ul aria-label="Users" className="divide-y divide-zinc-200 text-sm dark:divide-zinc-800">
          {users.map((u) => {
            const canEditRole = isOwner && u.role !== "owner";
            const canRemove = u.id !== me.id && u.role !== "owner" && (isOwner || u.role === "user");
            return (
              <li key={u.id} className="flex items-center gap-2 py-1.5">
                <span className="min-w-0 flex-1 truncate">
                  {u.username}
                  {u.totp_enabled && <span className="ml-1 text-xs text-zinc-500">2FA</span>}
                </span>
                {canEditRole ? (
                  <select aria-label={`Role of ${u.username}`} value={u.role}
                    className="rounded border border-zinc-300 bg-transparent px-1 text-sm dark:border-zinc-700"
                    onChange={(e) => void run(() => api.setRole(u.id, e.target.value as "admin" | "user"))}>
                    <option value="user">user</option>
                    <option value="admin">admin</option>
                  </select>
                ) : (
                  <span className="text-zinc-500">{u.role}</span>
                )}
                {canRemove && (
                  <button aria-label={`Remove ${u.username}`} className="text-xs text-red-600 hover:underline"
                    onClick={() => {
                      if (window.confirm(`Remove ${u.username} and erase all of their data?`))
                        void run(() => api.removeUser(u.id));
                    }}>
                    Remove
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <div className="space-y-2">
        <h4 className="text-sm font-medium">Invites</h4>
        <div className="flex items-center gap-2">
          {isOwner && (
            <select aria-label="Invite role" value={role} onChange={(e) => setRole(e.target.value as "user" | "admin")}
              className="rounded border border-zinc-300 bg-transparent px-2 py-1 text-sm dark:border-zinc-700">
              <option value="user">user</option>
              <option value="admin">admin</option>
            </select>
          )}
          <button className={btn}
            onClick={() =>
              void run(async () => {
                const inv = await api.createInvite(isOwner ? role : "user");
                setLink(`${window.location.origin}/#invite=${inv.code}`);
              })
            }>
            Create invite link
          </button>
        </div>
        {link && (
          <div className="space-y-1 rounded-lg border border-amber-400 p-2 text-sm">
            <p>Send this link to the person you invite. It works once and is shown only now.</p>
            <code className="block break-all text-xs" data-testid="invite-link">{link}</code>
            <button className={btn} onClick={() => void navigator.clipboard?.writeText(link)}>Copy</button>
          </div>
        )}
        <ul aria-label="Invites" className="divide-y divide-zinc-200 text-sm dark:divide-zinc-800">
          {invites.map((i) => (
            <li key={i.id} className="flex items-center gap-2 py-1.5">
              <span className="flex-1">
                {i.role} · {i.status}
                <span className="ml-1 text-xs text-zinc-500">
                  {i.status === "pending" ? `expires ${new Date(i.expires_at).toLocaleString()}` : ""}
                </span>
              </span>
              {i.status === "pending" && (
                <button className="text-xs text-red-600 hover:underline" onClick={() => void run(() => api.revokeInvite(i.id))}>
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
      <Msg error={error} />
    </div>
  );
}

// -- tools and permissions -----------------------------------------------------------
const MODES: { id: PermissionMode; label: string; help: string }[] = [
  { id: "read_only", label: "Read-only", help: "Vero can look things up, but never changes anything. Web access still asks." },
  { id: "ask", label: "Ask (recommended)", help: "Safe lookups run on their own; anything that reaches the web or changes your data asks first." },
  { id: "trusted", label: "Trusted", help: "Web access and changes to notes and to-dos run without asking. Commands still ask." },
];
const RISK: Record<string, string> = {
  safe: "read-only",
  web: "uses the internet",
  write: "changes your data",
  exec: "runs code or writes files",
};

function ToolsAndPermissions() {
  const prefs = usePrefs();
  const modePref = prefs.item("tools.permission_mode");
  const modeAllowed = (id: PermissionMode) =>
    !modePref?.locked_by &&
    (modePref?.max == null || MODES.findIndex((m) => m.id === id) <= MODES.findIndex((m) => m.id === modePref.max));
  const [data, setData] = useState<ToolSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [effect, setEffect] = useState<PermissionRule["effect"]>("allow");
  const [tool, setTool] = useState("");
  const [domain, setDomain] = useState("");
  const load = useCallback(async () => setData(await api.toolSettings()), []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load().catch((e) => setError(errText(e)));
  }, [load]);

  async function run(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(errText(e));
    }
  }
  async function addRule(e: FormEvent) {
    e.preventDefault();
    if (!tool) return;
    await run(() => api.addRule({ effect, tool, ...(domain.trim() ? { domain: domain.trim() } : {}) }));
    setDomain("");
  }

  if (!data) return <Msg error={error} />;
  return (
    <div className="space-y-4">
      <fieldset className="space-y-2">
        <legend className="mb-1 text-sm text-zinc-500">When Vero wants to use a tool</legend>
        {modePref && <Provenance item={modePref} />}
        {MODES.map((m) => (
          <label key={m.id} className="flex cursor-pointer gap-2 text-sm">
            <input
              type="radio"
              name="permission-mode"
              value={m.id}
              checked={data.mode === m.id}
              disabled={!modeAllowed(m.id)}
              onChange={() => void run(() => api.setMode(m.id).then(prefs.reload))}
              className="mt-1"
            />
            <span>
              <span className="font-medium">{m.label}</span>
              <span className="block text-zinc-500">{m.help}</span>
            </span>
          </label>
        ))}
      </fieldset>

      <div>
        <h4 className="mb-1 text-sm font-medium">Your rules</h4>
        <p className="mb-2 text-xs text-zinc-500">
          Rules override the mode. A deny rule always wins. &ldquo;Always allow&rdquo; on an approval adds a rule here.
        </p>
        {!data.allow_rules && (
          <p className="mb-2 rounded-lg border border-amber-400/30 bg-amber-400/10 px-2.5 py-1.5 text-xs text-amber-200">
            The owner limits what Vero may do without asking, so allow rules are switched off. Ask and deny rules
            still work.
          </p>
        )}
        {data.rules.length === 0 ? (
          <p className="text-sm text-zinc-500">No rules yet.</p>
        ) : (
          <ul aria-label="Permission rules" className="space-y-1">
            {data.rules.map((r) => (
              <li key={r.id} className="flex items-center gap-2 text-sm">
                <span
                  className={`rounded px-1.5 py-0.5 text-xs font-medium ${
                    r.effect === "deny"
                      ? "bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300"
                      : r.effect === "allow"
                        ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300"
                        : "bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300"
                  }`}
                >
                  {r.effect}
                  {r.effect === "allow" && !data.allow_rules ? " (off)" : ""}
                </span>
                <span className="min-w-0 flex-1 truncate">
                  {r.tool === "*" ? "all tools" : toolLabel(r.tool)}
                  {r.domain && <span className="text-zinc-500"> on {r.domain}</span>}
                </span>
                <button className="text-xs text-zinc-500 hover:underline" onClick={() => void run(() => api.deleteRule(r.id))}>
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={addRule} className="mt-2 flex flex-wrap gap-2" aria-label="Add rule">
          <select aria-label="Effect" value={effect} onChange={(e) => setEffect(e.target.value as PermissionRule["effect"])} className={`${field} w-auto`}>
            <option value="allow" disabled={!data.allow_rules}>
              Allow
            </option>
            <option value="ask">Ask</option>
            <option value="deny">Deny</option>
          </select>
          <select aria-label="Tool" value={tool} onChange={(e) => setTool(e.target.value)} className={`${field} w-auto flex-1`}>
            <option value="">Choose a tool…</option>
            <option value="*">All tools</option>
            {data.tools.map((t) => (
              <option key={t.name} value={t.name}>
                {toolLabel(t.name)}
              </option>
            ))}
          </select>
          {(tool === "web_fetch" || tool === "*") && (
            <input
              aria-label="Domain"
              placeholder="example.com (optional)"
              value={domain}
              onChange={(e) => setDomain(e.target.value)}
              className={`${field} w-44`}
            />
          )}
          <button className={btn} disabled={!tool}>
            Add
          </button>
        </form>
      </div>

      <details>
        <summary className="cursor-pointer text-sm font-medium">Available tools ({data.tools.length})</summary>
        <ul className="mt-2 space-y-1 text-sm">
          {data.tools.map((t) => (
            <li key={t.name}>
              <span className="font-medium">{toolLabel(t.name)}</span>{" "}
              <span className="text-xs text-zinc-500">({RISK[t.risk] ?? t.risk})</span>
              <span className="block text-xs text-zinc-500">{t.description}</span>
            </li>
          ))}
        </ul>
        {data.subagents.length > 0 && (
          <p className="mt-2 text-xs text-zinc-500">
            Helpers Vero can hand work to: {data.subagents.join(", ")}. Helpers never get more access than Vero itself.
          </p>
        )}
      </details>
      <Msg error={error} />
    </div>
  );
}

export default function SettingsPanel({ user, onClose, onAccountDeleted }: Props) {
  const [account, setAccount] = useState<Account | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => setAccount(await api.account()), []);
  useEffect(() => {
    // Initial fetch when the panel opens.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    reload().catch((e) => setError(errText(e)));
  }, [reload]);

  return (
    <div className="fixed inset-0 z-40 vero-backdrop flex items-end justify-center sm:items-center" role="dialog" aria-label="Settings">
      <div className="max-h-[90%] w-full min-w-0 max-w-lg space-y-4 overflow-y-auto overflow-x-hidden overscroll-contain rounded-t-3xl p-5 vero-sheet sm:rounded-3xl">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold">Settings</h2>
          <button onClick={onClose} aria-label="Close settings" className="px-2 text-zinc-500">✕</button>
        </div>
        <p className="text-sm text-zinc-500">
          Signed in as <strong>{user.username}</strong> ({user.role})
        </p>
        <Msg error={error} />
        {account && (
          <>
            <Section title="Password">
              <PasswordForm />
            </Section>
            <Section title="Two-factor authentication">
              <TwoFactor account={account} reload={reload} />
            </Section>
            <Section title="Appearance and chat">
              <Preferences />
            </Section>
            <Section title="Keyboard">
              <Shortcuts />
            </Section>
            <Section title="Connected accounts">
              <Accounts />
              <TelegramAccount isOwner={user.role === "owner"} />
            </Section>
            <Section title="Notifications">
              <NotificationSettingsForm />
            </Section>
            <Section title="Notes and files">
              <SyncSources />
            </Section>
            <Section title="Tools and permissions">
              <ToolsAndPermissions />
            </Section>
            <Section title="Access and credentials">
              <ConnectionsList />
            </Section>
            <Section title="Approval policy">
              <ToolPolicy isOwner={user.role === "owner"} />
            </Section>
            <Section title="Shared chats">
              <ShareLinks />
            </Section>
            <Section title="Your data">
              <YourData account={account} onDeleted={onAccountDeleted} />
            </Section>
            {(account.role === "owner" || account.role === "admin") && (
              <Section title="Users and invites">
                <Admin me={account} />
              </Section>
            )}
            {account.role === "owner" && (
              <>
                <Section title="Settings for everyone">
                  <Workspace />
                </Section>
                <Section title="Connections">
                  <Connections />
                </Section>
                <Section title="Hooks">
                  <Hooks />
                </Section>
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}
