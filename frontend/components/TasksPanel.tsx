"use client";

// Scheduled tasks: things Vero does on a schedule ("every weekday at 7am, brief me…"), their
// run history, and the actions they asked to take. Nobody is watching a scheduled run, so it
// may only read; anything that writes, sends or deletes waits here for your approval.

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, notifyApi, type PendingAction, type Reviews, type ScheduledTask, type TaskRun } from "@/lib/api";
import { errText } from "./KnowledgePanel";
import { ActionPreview } from "./ToolSteps";
import { ChannelPicker } from "./Notifications";

type Props = { onClose: () => void; onChanged?: () => void; onOpenChat?: (id: string) => void };

const field =
  "w-full rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2 text-sm text-zinc-100 outline-none focus:border-violet-400/60";
const chip = "vero-chip rounded-full px-3 py-1 text-xs text-zinc-200 disabled:opacity-50";
const dangerChip =
  "rounded-full border border-red-400/30 px-3 py-1 text-xs text-red-300 hover:bg-red-500/10 disabled:opacity-50";

const localZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

function when(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}
const cost = (usd: number | null) => (usd == null ? "" : usd < 0.01 ? "<$0.01" : `$${usd.toFixed(2)}`);

function RunLine({ r }: { r: TaskRun }) {
  const tone = r.status === "ok" ? "text-emerald-300" : r.status === "error" ? "text-red-300" : "text-zinc-300";
  const label = r.status === "ok" ? "Done" : r.status === "error" ? "Failed" : "Running";
  return (
    <li className="space-y-1 rounded-xl border border-white/5 bg-white/[0.02] p-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-x-2 text-zinc-400">
        <span className={`font-medium ${tone}`}>{label}</span>
        <span>{when(r.started_at)}</span>
        <span>· {r.trigger === "manual" ? "run now" : r.trigger === "retry" ? `retry ${r.attempt - 1}` : "on schedule"}</span>
        {r.cost_usd != null && <span>· {cost(r.cost_usd)}</span>}
        {r.actions > 0 && <span className="text-amber-200">· {r.actions} to approve</span>}
      </div>
      {r.error && <p className="text-red-200">{r.error}</p>}
      {r.output && <p className="line-clamp-4 whitespace-pre-wrap text-zinc-300">{r.output}</p>}
    </li>
  );
}

function ActionCard({ a, busy, onApprove, onDeny }: { a: PendingAction; busy: boolean; onApprove: () => void; onDeny: () => void }) {
  return (
    <li className="space-y-2 rounded-2xl border border-amber-400/30 bg-amber-500/[0.06] p-3">
      <div className="text-sm text-zinc-200">
        <span className="font-medium text-amber-100">{a.task_name ?? "A scheduled task"}</span> wants to use{" "}
        <code className="rounded bg-black/30 px-1 text-amber-100">{a.tool}</code>
        <span className="text-zinc-500"> · {when(a.created_at)}</span>
      </div>
      {a.tainted && (
        <p className="text-xs text-amber-200">
          Asked after reading outside content (a web page, file or message). Check it carefully: that content may be
          trying to steer Vero.
        </p>
      )}
      {["email_send", "email_draft", "calendar_create"].includes(a.tool) ? (
        <ActionPreview tool={a.tool} input={a.input} />
      ) : (
        <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-black/30 p-2.5 text-xs text-zinc-200">
          {JSON.stringify(a.input, null, 2)}
        </pre>
      )}
      <div className="flex gap-2">
        <button type="button" disabled={busy} onClick={onApprove} className="vero-primary rounded-full px-3 py-1 text-xs disabled:opacity-50">
          Approve
        </button>
        <button type="button" disabled={busy} onClick={onDeny} className={dangerChip}>
          Deny
        </button>
      </div>
    </li>
  );
}

function TaskCard({
  t,
  busy,
  act,
  onOpenChat,
}: {
  t: ScheduledTask;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => Promise<boolean>;
  onOpenChat?: (id: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [schedule, setSchedule] = useState(t.schedule);
  const [prompt, setPrompt] = useState(t.prompt);
  const [runs, setRuns] = useState<TaskRun[] | null>(null);

  async function showRuns() {
    if (runs) return setRuns(null);
    await act(async () => setRuns(await api.taskRuns(t.id)));
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    if (await act(() => api.editTask(t.id, { schedule, prompt }))) setEditing(false);
  }

  return (
    <li className="space-y-2 rounded-2xl border border-white/10 bg-white/[0.03] p-3" aria-label={t.name}>
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate text-sm font-medium text-white">{t.name}</span>
            {!t.enabled && <span className="rounded-full bg-white/10 px-2 text-xs text-zinc-400">Paused</span>}
          </div>
          <p className="text-xs text-zinc-400">{t.schedule_label}</p>
          <p className="text-xs text-zinc-500">
            {t.next_run_at ? `Next: ${when(t.next_run_at)}` : t.kind === "once" && t.last_run_at ? "Finished" : "Not scheduled"}
            {t.last_run && (
              <>
                {" · Last: "}
                <span className={t.last_run.status === "error" ? "text-red-300" : ""}>
                  {t.last_run.status === "ok" ? "done" : t.last_run.status === "error" ? "failed" : "running"}
                </span>
                {t.last_run.cost_usd != null && ` (${cost(t.last_run.cost_usd)})`}
              </>
            )}
            {t.retries > 0 && <span className="text-amber-200"> · retrying</span>}
          </p>
        </div>
      </div>

      {editing ? (
        <form onSubmit={save} className="space-y-2">
          <label className="block text-xs text-zinc-400">
            When
            <input value={schedule} onChange={(e) => setSchedule(e.target.value)} className={field} />
          </label>
          <label className="block text-xs text-zinc-400">
            What to do
            <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={3} className={field} />
          </label>
          <div className="flex gap-2">
            <button type="submit" disabled={busy} className={chip}>
              Save
            </button>
            <button type="button" onClick={() => setEditing(false)} className={chip}>
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <p className="line-clamp-3 whitespace-pre-wrap text-sm text-zinc-300">{t.prompt}</p>
      )}

      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy} onClick={() => void act(() => api.runTask(t.id))} className={chip}>
          Run now
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void act(() => api.editTask(t.id, { enabled: !t.enabled }))}
          className={chip}
        >
          {t.enabled ? "Pause" : "Resume"}
        </button>
        {!editing && !t.review && (
          <button type="button" onClick={() => setEditing(true)} className={chip}>
            Edit
          </button>
        )}
        <ChannelPicker
          name={t.name}
          channels={t.notify_channels}
          disabled={busy}
          onPick={(ch) => void act(() => notifyApi.setChannels("task", t.id, ch))}
        />
        <button type="button" onClick={() => void showRuns()} aria-expanded={!!runs} className={chip}>
          {runs ? "Hide results" : "Past results"}
        </button>
        {t.conversation_id && onOpenChat && (
          <button type="button" onClick={() => onOpenChat(t.conversation_id!)} className={chip}>
            Open chat
          </button>
        )}
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            if (confirm(`Delete the task "${t.name}"?`)) void act(() => api.deleteTask(t.id));
          }}
          className={dangerChip}
        >
          Delete
        </button>
      </div>

      {runs && (
        <ul className="space-y-2" aria-label={`Past results of ${t.name}`}>
          {runs.length === 0 ? <li className="text-xs text-zinc-500">No runs yet.</li> : runs.map((r) => <RunLine key={r.id} r={r} />)}
        </ul>
      )}
    </li>
  );
}

const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

function ReviewSettings({
  reviews,
  busy,
  act,
}: {
  reviews: Reviews | null;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => Promise<boolean>;
}) {
  const [dailyTime, setDailyTime] = useState(reviews?.daily?.time ?? "18:00");
  const [weeklyTime, setWeeklyTime] = useState(reviews?.weekly?.time ?? "17:00");
  const [day, setDay] = useState(reviews?.weekly?.day ?? "friday");
  const tz = localZone();
  const save = (kind: "daily" | "weekly", enabled: boolean, time: string, d?: string) =>
    void act(() => api.setReview(kind, { enabled, time, day: d ?? null, timezone: tz }));
  const dailyOn = !!reviews?.daily?.enabled;
  const weeklyOn = !!reviews?.weekly?.enabled;
  const small = "rounded-lg border border-white/10 bg-white/[0.04] px-2 py-1 text-xs text-zinc-100";
  return (
    <section aria-label="Reviews" className="space-y-2 rounded-2xl border border-white/10 bg-white/[0.02] p-3">
      <h3 className="text-sm font-medium text-zinc-200">Reviews</h3>
      <p className="text-xs text-zinc-500">
        A summary of what you did, open to-dos, deadlines and what&apos;s waiting for you, with a few suggested next
        steps. Reviews only write; they use no tools.
      </p>
      <div className="flex flex-wrap items-center gap-2 text-sm text-zinc-200">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={dailyOn}
            disabled={busy}
            onChange={(e) => save("daily", e.target.checked, dailyTime)}
          />
          Daily review at
        </label>
        <input
          type="time"
          aria-label="Daily review time"
          value={dailyTime}
          disabled={busy}
          onChange={(e) => setDailyTime(e.target.value)}
          onBlur={() => dailyOn && dailyTime !== reviews?.daily?.time && save("daily", true, dailyTime)}
          className={small}
        />
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm text-zinc-200">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={weeklyOn}
            disabled={busy}
            onChange={(e) => save("weekly", e.target.checked, weeklyTime, day)}
          />
          Weekly review on
        </label>
        <select
          aria-label="Weekly review day"
          value={day}
          disabled={busy}
          onChange={(e) => {
            setDay(e.target.value);
            if (weeklyOn) save("weekly", true, weeklyTime, e.target.value);
          }}
          className={small}
        >
          {DAYS.map((d) => (
            <option key={d} value={d}>
              {d[0].toUpperCase() + d.slice(1)}
            </option>
          ))}
        </select>
        <span>at</span>
        <input
          type="time"
          aria-label="Weekly review time"
          value={weeklyTime}
          disabled={busy}
          onChange={(e) => setWeeklyTime(e.target.value)}
          onBlur={() => weeklyOn && weeklyTime !== reviews?.weekly?.time && save("weekly", true, weeklyTime, day)}
          className={small}
        />
      </div>
    </section>
  );
}

export default function TasksPanel({ onClose, onChanged, onOpenChat }: Props) {
  const [tasks, setTasks] = useState<ScheduledTask[] | null>(null);
  const [actions, setActions] = useState<PendingAction[]>([]);
  const [reviews, setReviews] = useState<Reviews | null>(null);
  const [request, setRequest] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [t, a, r] = await Promise.all([api.tasks(), api.actions(), api.reviews()]);
      setTasks(t);
      setActions(a);
      setReviews(r);
    } catch (e) {
      setError(errText(e));
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const act = useCallback(
    async (fn: () => Promise<unknown>): Promise<boolean> => {
      setBusy(true);
      setError(null);
      setNotice(null);
      try {
        await fn();
        await load();
        onChanged?.();
        return true;
      } catch (e) {
        setError(errText(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [load, onChanged],
  );

  async function decide(a: PendingAction, approve: boolean) {
    await act(async () => {
      const done = approve ? await api.approveAction(a.id) : await api.denyAction(a.id);
      setNotice(
        done.status === "done"
          ? `Done: ${a.tool}.`
          : done.status === "denied"
            ? `Denied: ${a.tool}.`
            : `Not done: ${done.result ?? "it failed."}`,
      );
    });
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    if (!request.trim()) return;
    if (await act(() => api.createTask({ request: request.trim(), timezone: localZone() }))) setRequest("");
  }

  return (
    <div
      className="fixed inset-0 z-40 vero-backdrop flex items-end justify-center sm:items-center"
      role="dialog"
      aria-label="Scheduled tasks"
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <div className="max-h-[92%] w-full max-w-2xl space-y-4 overflow-y-auto rounded-t-3xl p-5 vero-sheet sm:rounded-3xl">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold text-white">Scheduled tasks</h2>
            <p className="text-sm text-zinc-400">
              Vero runs these on their own. A run can read and look things up; anything that writes, sends or deletes
              waits here for your approval.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close scheduled tasks"
            className="rounded-xl p-2 text-zinc-400 hover:bg-white/5 hover:text-white"
          >
            ✕
          </button>
        </div>

        {error && (
          <p role="alert" className="rounded-xl border border-red-400/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
            {error}
          </p>
        )}
        {notice && (
          <p role="status" className="rounded-xl border border-emerald-400/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-100">
            {notice}
          </p>
        )}

        {actions.length > 0 && (
          <section aria-label="Actions waiting for approval" className="space-y-2">
            <h3 className="text-sm font-semibold text-amber-200">Waiting for your approval ({actions.length})</h3>
            <ul className="space-y-2">
              {actions.map((a) => (
                <ActionCard key={a.id} a={a} busy={busy} onApprove={() => void decide(a, true)} onDeny={() => void decide(a, false)} />
              ))}
            </ul>
          </section>
        )}

        {reviews !== null && <ReviewSettings reviews={reviews} busy={busy} act={act} />}

        <form onSubmit={create} className="space-y-2">
          <label htmlFor="task-request" className="block text-sm font-medium text-zinc-200">
            New task
          </label>
          <textarea
            id="task-request"
            value={request}
            onChange={(e) => setRequest(e.target.value)}
            rows={2}
            maxLength={4200}
            placeholder="every weekday at 7am, brief me on the news about AI"
            className={field}
          />
          <div className="flex items-center gap-2">
            <button type="submit" disabled={busy || !request.trim()} className="vero-primary shrink-0 whitespace-nowrap rounded-full px-4 py-1.5 text-sm disabled:opacity-50">
              Add task
            </button>
            <span className="text-xs text-zinc-500">
              When, then a comma, then what to do. Times are in {localZone()}. At most every 5 minutes.
            </span>
          </div>
        </form>

        <section aria-label="Your tasks" className="space-y-2">
          {tasks === null ? (
            <div className="shimmer h-16 rounded-2xl" />
          ) : tasks.length === 0 ? (
            <p className="text-sm text-zinc-500">No scheduled tasks yet.</p>
          ) : (
            <ul className="space-y-2">
              {tasks.map((t) => (
                <TaskCard
                  key={`${t.id}:${t.schedule}:${t.prompt}`}
                  t={t}
                  busy={busy}
                  act={act}
                  onOpenChat={
                    onOpenChat
                      ? (id) => {
                          onClose();
                          onOpenChat(id);
                        }
                      : undefined
                  }
                />
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
