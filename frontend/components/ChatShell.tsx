"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import {
  api,
  ApiError,
  streamMessage,
  type Chat,
  type Message,
  type ModelInfo,
  type PendingApproval,
  type Preset,
  type SearchHit,
  type User,
} from "@/lib/api";
import Markdown from "./Markdown";
import PresetsPanel from "./PresetsPanel";
import SettingsPanel from "./SettingsPanel";
import ToolSteps, { ApprovalCard } from "./ToolSteps";

type Props = { user: User; onLogout: () => void; onAccountDeleted: () => void };

const money = (v: number | null | undefined) =>
  v == null ? "" : `$${v < 0.01 ? v.toFixed(4) : v.toFixed(2)}`;

export default function ChatShell({ user, onLogout, onAccountDeleted }: Props) {
  const [chats, setChats] = useState<Chat[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [active, setActive] = useState<Chat | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [model, setModel] = useState<string>("");
  const [presets, setPresets] = useState<Preset[]>([]);
  const [presetId, setPresetId] = useState<string>("");
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [presetsOpen, setPresetsOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const loadChats = useCallback(async () => setChats(await api.chats()), []);
  const loadPresets = useCallback(async () => setPresets(await api.presets()), []);

  useEffect(() => {
    void (async () => {
      try {
        const m = await api.models();
        setModels(m.models);
        setModel(m.default ?? m.models[0]?.id ?? "");
        await Promise.all([loadChats(), loadPresets()]);
      } catch (e) {
        setError(e instanceof ApiError ? e.message : "Failed to load");
      }
    })();
  }, [loadChats, loadPresets]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  // Debounced search across chats.
  useEffect(() => {
    const q = query.trim();
    if (!q) {
      // Clearing the query resets results synchronously; nothing to fetch.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setHits(null);
      return;
    }
    const t = setTimeout(() => {
      api.search(q).then(setHits).catch(() => setHits([]));
    }, 250);
    return () => clearTimeout(t);
  }, [query]);

  async function openChat(id: string) {
    abortRef.current?.abort();
    setSidebarOpen(false);
    setError(null);
    const detail = await api.chat(id);
    setActiveId(id);
    setActive(detail);
    setMessages(detail.messages);
    setApprovals([]);
    setModel(detail.model);
  }

  function newChat() {
    abortRef.current?.abort();
    setActiveId(null);
    setActive(null);
    setMessages([]);
    setApprovals([]);
    setError(null);
    setSidebarOpen(false);
  }

  async function changeModel(id: string) {
    setModel(id);
    if (activeId) setActive(await api.patchChat(activeId, { model: id }));
  }

  async function pollTitle(id: string) {
    for (const delay of [800, 2000, 4000]) {
      await new Promise((r) => setTimeout(r, delay));
      const list = await api.chats();
      setChats(list);
      const c = list.find((x) => x.id === id);
      if (c && c.title !== "New chat") {
        setActive((a) => (a && a.id === id ? { ...a, title: c.title } : a));
        return;
      }
    }
  }

  async function send(e?: FormEvent) {
    e?.preventDefault();
    const content = input.trim();
    if (!content || sending) return;
    setError(null);
    setSending(true);
    let chatId = activeId;
    let isNew = false;
    try {
      if (!chatId) {
        const chat = await api.createChat({ model, ...(presetId ? { preset_id: presetId } : {}) });
        chatId = chat.id;
        isNew = true;
        setActiveId(chat.id);
        setActive(chat);
      }
      setInput("");
      const now = new Date().toISOString();
      const userMsg: Message = {
        id: -Date.now(), seq: 0, role: "user", content, model, status: "complete",
        cost_usd: null, created_at: now,
      };
      const draft: Message = {
        id: -Date.now() - 1, seq: 0, role: "assistant", content: "", model,
        status: "streaming", cost_usd: null, created_at: now,
      };
      setMessages((m) => [...m, userMsg, draft]);
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      const patchDraft = (fn: (d: Message) => Message) =>
        setMessages((m) => m.map((x) => (x.id === draft.id ? fn(x) : x)));

      await streamMessage(
        chatId,
        content,
        model,
        (ev) => {
          if (ev.event === "delta") patchDraft((d) => ({ ...d, content: d.content + ev.data.text }));
          else if (ev.event === "done") {
            patchDraft((d) => ({ ...d, id: ev.data.message_id, status: "complete", cost_usd: ev.data.cost_usd }));
            setActive((a) => (a ? { ...a, total_cost_usd: ev.data.total_cost_usd } : a));
          } else if (ev.event === "error") {
            patchDraft((d) => ({ ...d, status: "error" }));
            setError(ev.data.message);
          } else if (ev.event === "tool_start") {
            patchDraft((d) => ({ ...d, tool_steps: [...(d.tool_steps ?? []), ev.data] }));
          } else if (ev.event === "tool_end") {
            patchDraft((d) => ({
              ...d,
              tool_steps: (d.tool_steps ?? []).map((s) =>
                s.id === ev.data.id ? { ...s, status: ev.data.status, output: ev.data.output } : s,
              ),
            }));
          } else if (ev.event === "approval") {
            setApprovals((a) => [...a, ev.data]);
          } else if (ev.event === "approval_done") {
            setApprovals((a) => a.filter((x) => x.approval_id !== ev.data.approval_id));
          }
        },
        ctrl.signal,
      );
      await loadChats();
      if (isNew) void pollTitle(chatId);
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        setMessages((m) => m.map((x) => (x.status === "streaming" ? { ...x, status: "stopped" } : x)));
      } else {
        setError(err instanceof ApiError ? err.message : "Sending failed");
        setMessages((m) => m.map((x) => (x.status === "streaming" ? { ...x, status: "error" } : x)));
      }
    } finally {
      abortRef.current = null;
      setSending(false);
      setApprovals([]);
    }
  }

  async function decideApproval(p: PendingApproval, decision: "allow" | "deny", remember: boolean) {
    if (!activeId) return;
    try {
      await api.decideApproval(activeId, p.approval_id, decision, remember);
    } catch (err) {
      // 409: already decided (e.g. timed out). Either way the card is stale.
      if (!(err instanceof ApiError && err.status === 409)) {
        setError(err instanceof ApiError ? err.message : "Could not send your decision");
        return;
      }
    }
    setApprovals((a) => a.filter((x) => x.approval_id !== p.approval_id));
  }

  async function renameChat(c: Chat) {
    const title = window.prompt("Rename chat", c.title)?.trim();
    if (!title) return;
    await api.patchChat(c.id, { title });
    if (c.id === activeId) setActive((a) => (a ? { ...a, title } : a));
    await loadChats();
  }

  async function deleteChat(c: Chat) {
    if (!window.confirm(`Delete "${c.title}"? This cannot be undone.`)) return;
    await api.deleteChat(c.id);
    if (c.id === activeId) newChat();
    await loadChats();
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void send();
    }
  }

  const modelLabel = (id: string | null) => models.find((m) => m.id === id)?.label ?? id ?? "";

  return (
    <div className="flex h-full">
      {/* Sidebar: a drawer on phones, fixed column on desktop */}
      <aside
        className={`fixed inset-y-0 left-0 z-30 flex w-72 flex-col border-r border-zinc-200 bg-zinc-50 transition-transform dark:border-zinc-800 dark:bg-zinc-950 md:static md:translate-x-0 ${
          sidebarOpen ? "translate-x-0" : "-translate-x-full"
        }`}
        aria-label="Chats"
        data-open={sidebarOpen}
      >
        <div className="flex items-center gap-2 p-3">
          <button
            onClick={newChat}
            className="flex-1 rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white"
          >
            + New chat
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setPresetsOpen(true);
            }}
            className="rounded-lg border border-zinc-300 px-3 py-2 text-sm dark:border-zinc-700"
          >
            Presets
          </button>
        </div>
        <div className="px-3 pb-2">
          <input
            type="search"
            placeholder="Search chats"
            aria-label="Search chats"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-blue-500 dark:border-zinc-700"
          />
        </div>
        <nav className="flex-1 overflow-y-auto px-2 pb-2">
          {hits ? (
            <ul aria-label="Search results">
              {hits.length === 0 && <li className="px-2 py-1 text-sm text-zinc-500">No matches</li>}
              {hits.map((h) => (
                <li key={`${h.conversation_id}-${h.message_id ?? "t"}`}>
                  <button
                    onClick={() => void openChat(h.conversation_id)}
                    className="w-full rounded-md px-2 py-1.5 text-left hover:bg-zinc-200 dark:hover:bg-zinc-800"
                  >
                    <div className="truncate text-sm font-medium">{h.title}</div>
                    <div className="truncate text-xs text-zinc-500">{h.snippet}</div>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <ul aria-label="Chat list">
              {chats.map((c) => (
                <li key={c.id} className="group flex items-center">
                  <button
                    onClick={() => void openChat(c.id)}
                    className={`min-w-0 flex-1 truncate rounded-md px-2 py-1.5 text-left text-sm hover:bg-zinc-200 dark:hover:bg-zinc-800 ${
                      c.id === activeId ? "bg-zinc-200 font-medium dark:bg-zinc-800" : ""
                    }`}
                  >
                    {c.title}
                  </button>
                  <button
                    aria-label={`Rename ${c.title}`}
                    onClick={() => void renameChat(c)}
                    className="px-1 text-xs text-zinc-500 opacity-60 hover:opacity-100 md:opacity-0 md:group-hover:opacity-100"
                  >
                    ✎
                  </button>
                  <button
                    aria-label={`Delete ${c.title}`}
                    onClick={() => void deleteChat(c)}
                    className="px-1 text-xs text-zinc-500 opacity-60 hover:opacity-100 md:opacity-0 md:group-hover:opacity-100"
                  >
                    ✕
                  </button>
                </li>
              ))}
            </ul>
          )}
        </nav>
        <div className="flex items-center justify-between border-t border-zinc-200 p-3 text-sm dark:border-zinc-800">
          <span className="min-w-0 flex-1 truncate text-zinc-500">{user.username}</span>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setSettingsOpen(true);
            }}
            className="mr-3 text-zinc-500 hover:underline"
          >
            Settings
          </button>
          <button onClick={onLogout} className="text-zinc-500 hover:underline">
            Sign out
          </button>
        </div>
      </aside>
      {sidebarOpen && (
        <div className="fixed inset-0 z-20 bg-black/30 md:hidden" onClick={() => setSidebarOpen(false)} />
      )}

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-2 border-b border-zinc-200 px-3 py-2 dark:border-zinc-800">
          <button
            className="rounded-md px-2 py-1 md:hidden"
            aria-label="Open chats"
            onClick={() => setSidebarOpen(true)}
          >
            ☰
          </button>
          <h2 className="min-w-0 flex-1 truncate font-medium" data-testid="chat-title">
            {active?.title ?? "New chat"}
          </h2>
          {!activeId && presets.length > 0 && (
            <select
              aria-label="Preset"
              value={presetId}
              onChange={(e) => {
                setPresetId(e.target.value);
                const p = presets.find((x) => x.id === e.target.value);
                if (p?.model) setModel(p.model);
              }}
              className="max-w-36 rounded-md border border-zinc-300 bg-transparent px-2 py-1 text-sm dark:border-zinc-700"
            >
              <option value="">No preset</option>
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          <select
            aria-label="Model"
            value={model}
            onChange={(e) => void changeModel(e.target.value)}
            className="max-w-48 rounded-md border border-zinc-300 bg-transparent px-2 py-1 text-sm dark:border-zinc-700"
          >
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
          {active && (
            <span className="text-xs tabular-nums text-zinc-500" title="Cost of this chat" data-testid="chat-cost">
              {money(active.total_cost_usd)}
            </span>
          )}
        </header>

        <section className="flex-1 overflow-y-auto" aria-label="Messages">
          <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
            {messages.length === 0 && (
              <p className="pt-20 text-center text-zinc-500">How can I help today?</p>
            )}
            {messages.map((m) => (
              <article key={m.id} data-role={m.role} data-status={m.status} className="flex flex-col">
                {m.role === "user" ? (
                  <div className="ml-auto max-w-[85%] whitespace-pre-wrap rounded-2xl bg-blue-600 px-4 py-2 text-white">
                    {m.content}
                  </div>
                ) : (
                  <div className="max-w-full">
                    <ToolSteps steps={m.tool_steps ?? []} />
                    {m.status === "streaming" &&
                      approvals.map((p) => (
                        <ApprovalCard
                          key={p.approval_id}
                          approval={p}
                          onDecide={(d, r) => decideApproval(p, d, r)}
                        />
                      ))}
                    {m.content ? (
                      <Markdown text={m.content} />
                    ) : m.status === "streaming" && approvals.length === 0 ? (
                      <span className="animate-pulse text-zinc-500">Thinking…</span>
                    ) : null}
                    <div className="mt-1 text-xs text-zinc-500">
                      {modelLabel(m.model)}
                      {m.cost_usd ? ` · ${money(m.cost_usd)}` : ""}
                      {m.status === "stopped" && " · stopped"}
                      {m.status === "error" && " · failed"}
                    </div>
                  </div>
                )}
              </article>
            ))}
            <div ref={bottomRef} />
          </div>
        </section>

        {error && (
          <p role="alert" className="mx-auto w-full max-w-3xl px-4 text-sm text-red-600">
            {error}
          </p>
        )}

        <form onSubmit={send} className="mx-auto w-full max-w-3xl p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
          <div className="flex items-end gap-2 rounded-2xl border border-zinc-300 p-2 dark:border-zinc-700">
            <textarea
              aria-label="Message"
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Message Vero"
              className="max-h-48 min-h-10 flex-1 resize-y bg-transparent px-2 py-2 outline-none"
            />
            {sending ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="rounded-xl border border-zinc-300 px-4 py-2 text-sm dark:border-zinc-700"
              >
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim() || !model}
                className="rounded-xl bg-blue-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-40"
              >
                Send
              </button>
            )}
          </div>
        </form>
      </main>

      {presetsOpen && (
        <PresetsPanel
          presets={presets}
          models={models}
          onClose={() => setPresetsOpen(false)}
          onChanged={loadPresets}
        />
      )}
      {settingsOpen && (
        <SettingsPanel user={user} onClose={() => setSettingsOpen(false)} onAccountDeleted={onAccountDeleted} />
      )}
    </div>
  );
}
