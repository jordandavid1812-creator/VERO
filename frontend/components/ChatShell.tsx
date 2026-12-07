"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  api,
  ApiError,
  streamMessage,
  fileUrl,
  uploadFile,
  type Chat,
  type Doc,
  type Memory,
  type Message,
  type Passage,
  type ModelInfo,
  type PendingApproval,
  type Preset,
  type SearchHit,
  type User,
} from "@/lib/api";
import Markdown from "./Markdown";
import KnowledgePanel, { DocStatus, errText } from "./KnowledgePanel";
import MemoryPanel, { MemorySuggestion } from "./MemoryPanel";
import PresetsPanel from "./PresetsPanel";
import SettingsPanel from "./SettingsPanel";
import ToolSteps, { ApprovalCard, toolLabel } from "./ToolSteps";

type Props = { user: User; onLogout: () => void; onAccountDeleted: () => void };

const STARTERS = [
  { title: "Plan my day", hint: "From my to-dos and reminders", prompt: "Look at my to-dos and reminders and suggest a plan for today." },
  { title: "Read a web page", hint: "Summarize a link for me", prompt: "Summarize this page in five bullet points: " },
  { title: "Remember something", hint: "About you, in every chat", prompt: "Please remember that I " },
  { title: "Add a reminder", hint: "A to-do with a time", prompt: "Remind me tomorrow at 9am to " },
];

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={() => {
        navigator.clipboard
          ?.writeText(text)
          .then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          })
          .catch(() => undefined);
      }}
      className="min-h-6 rounded px-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800"
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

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
  const [knowledgeOpen, setKnowledgeOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  // For the next new chat: temporary (no memory, not kept in history).
  const [temporary, setTemporary] = useState(false);
  const [memories, setMemories] = useState<Memory[]>([]);
  // Files attached to the message being written (uploaded to the chat already).
  const [pending, setPending] = useState<Doc[]>([]);
  const [uploading, setUploading] = useState(0);
  const [passage, setPassage] = useState<Passage | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [announce, setAnnounce] = useState("");
  const [following, setFollowing] = useState(true);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const scrollerRef = useRef<HTMLElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  const loadChats = useCallback(async () => setChats(await api.chats()), []);
  const loadPresets = useCallback(async () => setPresets(await api.presets()), []);
  const loadMemories = useCallback(async () => {
    try {
      setMemories((await api.memories()).items);
    } catch {
      // Memory is optional; the panel shows errors when opened.
    }
  }, []);
  const toReview = memories.filter((m) => m.status === "pending");

  useEffect(() => {
    void (async () => {
      try {
        const m = await api.models();
        setModels(m.models);
        setModel(m.default ?? m.models[0]?.id ?? "");
        await Promise.all([loadChats(), loadPresets(), loadMemories()]);
      } catch (e) {
        setError(e instanceof ApiError ? e.message : "Failed to load");
      }
    })();
  }, [loadChats, loadPresets, loadMemories]);

  // Follow new output only while the reader is at the bottom; scrolling up stops it.
  useEffect(() => {
    if (following) bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages, approvals, following]);

  function onScroll() {
    const el = scrollerRef.current;
    if (!el) return;
    setFollowing(el.scrollHeight - el.scrollTop - el.clientHeight < 80);
  }

  // A pending approval shows in the tab title, so it is noticed from another tab.
  useEffect(() => {
    document.title = approvals.length ? `(${approvals.length}) Approval needed · Vero` : "Vero";
  }, [approvals.length]);

  // Grow the composer with its content, up to a limit.
  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 192)}px`;
  }, [input]);

  // Keyboard shortcuts. Ctrl/Cmd+Shift+O: new chat. Ctrl/Cmd+K: search chats.
  // "/" (when not typing): focus the message box.
  useEffect(() => {
    function onKey(e: globalThis.KeyboardEvent) {
      const mod = e.ctrlKey || e.metaKey;
      const typing = e.target instanceof HTMLElement && e.target.closest("input, textarea, select, [contenteditable]");
      if (mod && e.shiftKey && e.key.toLowerCase() === "o") {
        e.preventDefault();
        newChat();
        composerRef.current?.focus();
      } else if (mod && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSidebarOpen(true);
        searchRef.current?.focus();
      } else if (e.key === "/" && !mod && !typing) {
        e.preventDefault();
        composerRef.current?.focus();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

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
    setPending([]);
    setModel(detail.model);
    void loadMemories(); // suggestions may have arrived from another tab or device
  }

  function newChat() {
    abortRef.current?.abort();
    setActiveId(null);
    setActive(null);
    setMessages([]);
    setApprovals([]);
    setPending([]);
    setError(null);
    setSidebarOpen(false);
    setTemporary(false);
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

  async function ensureChat(): Promise<string> {
    if (activeId) return activeId;
    const chat = await api.createChat({
      model,
      ...(presetId ? { preset_id: presetId } : {}),
      ...(temporary ? { temporary: true } : {}),
    });
    setActiveId(chat.id);
    setActive(chat);
    void loadChats();
    return chat.id;
  }

  async function attachFiles(files: FileList | File[]) {
    const list = Array.from(files).slice(0, 10);
    if (!list.length) return;
    setError(null);
    let chatId: string;
    try {
      chatId = await ensureChat();
    } catch (err) {
      setError(errText(err));
      return;
    }
    setUploading((n) => n + list.length);
    const failures: string[] = [];
    for (const f of list) {
      try {
        const doc = await uploadFile({ chatId }, f);
        setPending((p) => [...p, doc]);
      } catch (err) {
        failures.push(`${f.name}: ${errText(err)}`);
      } finally {
        setUploading((n) => n - 1);
      }
    }
    if (failures.length) setError(failures.join(" · "));
  }

  // Refresh attachments that are still being read.
  const reading = pending.some((d) => d.status === "processing");
  const pendingRef = useRef<Doc[]>([]);
  useEffect(() => {
    pendingRef.current = pending;
  });
  useEffect(() => {
    if (!reading) return;
    const t = setInterval(() => {
      for (const d of pendingRef.current.filter((x) => x.status === "processing")) {
        api
          .document(d.id)
          .then((fresh) => setPending((p) => p.map((x) => (x.id === fresh.id ? fresh : x))))
          .catch(() => undefined);
      }
    }, 1200);
    return () => clearInterval(t);
  }, [reading]);

  async function removePending(d: Doc) {
    setPending((p) => p.filter((x) => x.id !== d.id));
    await api.deleteDocument(d.id).catch(() => undefined);
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragOver(false);
    if (e.dataTransfer.files.length) void attachFiles(e.dataTransfer.files);
  }

  async function openPassage(chunkId: number) {
    try {
      setPassage(await api.passage(chunkId));
    } catch (err) {
      setError(errText(err));
    }
  }

  async function send(e?: FormEvent) {
    e?.preventDefault();
    const content = input.trim();
    if (!content || sending || reading || uploading) return;
    setError(null);
    setSending(true);
    const isNew = messages.length === 0;
    const files = pending.filter((d) => d.status === "ready");
    try {
      const chatId = await ensureChat();
      setInput("");
      setPending([]);
      setFollowing(true);
      setAnnounce("");
      const now = new Date().toISOString();
      const userMsg: Message = {
        id: -Date.now(), seq: 0, role: "user", content, model, status: "complete",
        cost_usd: null, created_at: now,
        attachments: files.map((d) => ({ id: d.id, name: d.name, kind: d.kind })),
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
            patchDraft((d) => ({
              ...d,
              id: ev.data.message_id,
              status: "complete",
              cost_usd: ev.data.cost_usd,
              sources: ev.data.sources ?? [],
            }));
            setActive((a) => (a ? { ...a, total_cost_usd: ev.data.total_cost_usd } : a));
            if (ev.data.memory_proposals?.length) {
              void loadMemories();
              setAnnounce("Vero has replied and suggested something to remember. Review it below the reply.");
            } else setAnnounce("Vero has replied.");
          } else if (ev.event === "error") {
            patchDraft((d) => ({ ...d, status: "error" }));
            setError(ev.data.message);
            setAnnounce("The reply failed.");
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
            setAnnounce(`Vero needs your approval: ${toolLabel(ev.data.tool)}.`);
          } else if (ev.event === "approval_done") {
            setApprovals((a) => a.filter((x) => x.approval_id !== ev.data.approval_id));
          }
        },
        ctrl.signal,
        files.map((d) => d.id),
      );
      await loadChats();
      if (isNew && !temporary) void pollTitle(chatId);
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
    if (e.key === "Escape" && sending) {
      e.preventDefault();
      abortRef.current?.abort();
      return;
    }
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
        <div className="space-y-2 p-3">
          <button
            onClick={newChat}
            aria-keyshortcuts="Control+Shift+O Meta+Shift+O"
            title="New chat (Ctrl+Shift+O)"
            className="w-full rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white"
          >
            + New chat
          </button>
          <div className="grid grid-cols-3 gap-2">
            <button
              onClick={() => {
                setSidebarOpen(false);
                setPresetsOpen(true);
              }}
              className="rounded-lg border border-zinc-300 px-2 py-2 text-sm dark:border-zinc-700"
            >
              Presets
            </button>
            <button
              onClick={() => {
                setSidebarOpen(false);
                setKnowledgeOpen(true);
              }}
              className="rounded-lg border border-zinc-300 px-2 py-2 text-sm dark:border-zinc-700"
            >
              Knowledge
            </button>
            <button
              onClick={() => {
                setSidebarOpen(false);
                setMemoryOpen(true);
              }}
              aria-label={toReview.length ? `Memory, ${toReview.length} to review` : "Memory"}
              className="relative rounded-lg border border-zinc-300 px-2 py-2 text-sm dark:border-zinc-700"
            >
              Memory
              {toReview.length > 0 && (
                <span
                  aria-hidden="true"
                  className="absolute -right-1.5 -top-1.5 min-w-5 rounded-full bg-amber-500 px-1 text-center text-xs font-semibold text-white"
                >
                  {toReview.length}
                </span>
              )}
            </button>
          </div>
        </div>
        <div className="px-3 pb-2">
          <input
            type="search"
            ref={searchRef}
            placeholder="Search chats"
            aria-keyshortcuts="Control+K Meta+K"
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
            className="relative rounded-md px-2 py-1 md:hidden"
            aria-label="Open chats"
            title={toReview.length ? "Memory suggestions are waiting for review" : undefined}
            onClick={() => setSidebarOpen(true)}
          >
            ☰
            {toReview.length > 0 && (
              <span aria-hidden="true" className="absolute right-0.5 top-0.5 h-2 w-2 rounded-full bg-amber-500" />
            )}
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

        <section
          ref={scrollerRef}
          onScroll={onScroll}
          className="relative flex-1 overflow-y-auto"
          aria-label="Messages"
        >
          <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
            {(active ? active.temporary : temporary) && (
              <p
                data-testid="temporary-banner"
                className="rounded-lg border border-violet-300 bg-violet-50 px-3 py-2 text-sm text-violet-900 dark:border-violet-800 dark:bg-violet-950/40 dark:text-violet-200"
              >
                Temporary chat: Vero won&apos;t use or suggest memories here, it won&apos;t appear in your chat
                list or search, and it&apos;s erased
                {active?.expires_at ? ` on ${new Date(active.expires_at).toLocaleString()}` : " a day after it starts"}.
              </p>
            )}
            {messages.length === 0 && (
              <div className="pt-16 text-center">
                <p className="mb-3 text-lg text-zinc-600 dark:text-zinc-300">How can I help today?</p>
                {!activeId && (
                  <button
                    type="button"
                    aria-pressed={temporary}
                    onClick={() => setTemporary((t) => !t)}
                    title="A chat that doesn't use memory, isn't kept in your history and is erased after a day"
                    className={`mb-6 rounded-full border px-3 py-1 text-sm ${
                      temporary
                        ? "border-violet-500 bg-violet-50 text-violet-800 dark:bg-violet-950/40 dark:text-violet-200"
                        : "border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300"
                    }`}
                  >
                    {temporary && <span aria-hidden="true">✓ </span>}
                    Temporary chat
                  </button>
                )}
                <ul aria-label="Suggestions" className="mx-auto grid max-w-xl gap-2 text-left sm:grid-cols-2">
                  {STARTERS.map((st) => (
                    <li key={st.title}>
                      <button
                        type="button"
                        onClick={() => {
                          setInput(st.prompt);
                          composerRef.current?.focus();
                        }}
                        className="w-full rounded-xl border border-zinc-200 p-3 text-sm hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-900"
                      >
                        <span className="block font-medium">{st.title}</span>
                        <span className="block text-zinc-500">{st.hint}</span>
                      </button>
                    </li>
                  ))}
                </ul>
                <p className="mt-6 text-xs text-zinc-500">
                  Vero can make mistakes. Check important facts, and look at what a tool will do before you approve it.
                </p>
              </div>
            )}
            {messages.map((m) => (
              <article key={m.id} data-role={m.role} data-status={m.status} className="group/msg flex flex-col">
                <h3 className="sr-only">{m.role === "user" ? "You said" : "Vero said"}</h3>
                {m.role === "user" ? (
                  <div className="ml-auto flex max-w-[85%] flex-col items-end gap-1">
                    {(m.attachments ?? []).length > 0 && (
                      <ul aria-label="Attached files" className="flex flex-wrap justify-end gap-1">
                        {(m.attachments ?? []).map((a) => (
                          <li key={a.id}>
                            {a.kind === "image" ? (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img
                                src={fileUrl(a.id)}
                                alt={a.name}
                                className="h-20 max-w-40 rounded-lg border border-zinc-200 object-cover dark:border-zinc-700"
                              />
                            ) : (
                              <span className="inline-block rounded-lg border border-zinc-300 px-2 py-1 text-xs dark:border-zinc-700">
                                📄 {a.name}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                    <div className="whitespace-pre-wrap rounded-2xl bg-blue-600 px-4 py-2 text-white">{m.content}</div>
                  </div>
                ) : (
                  <div className="max-w-full">
                    <ToolSteps steps={m.tool_steps ?? []} live={m.status === "streaming"} />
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
                    {(m.sources ?? []).length > 0 && (
                      <div className="mt-2">
                        <div className="mb-1 text-xs font-medium text-zinc-500">Sources</div>
                        <ul aria-label="Sources" className="flex flex-wrap gap-1">
                          {(m.sources ?? []).map((src) => (
                            <li key={src.chunk_id}>
                              <button
                                type="button"
                                onClick={() => void openPassage(src.chunk_id)}
                                className="min-h-6 rounded-lg border border-zinc-300 px-2 py-0.5 text-xs hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
                              >
                                [S{src.n}] {src.document_name}
                                {src.page ? ` · p. ${src.page}` : ""}
                              </button>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    <div className="mt-1 flex flex-wrap items-center gap-x-1 text-xs text-zinc-500">
                      {m.content && m.status !== "streaming" && <CopyButton text={m.content} />}
                      {modelLabel(m.model)}
                      {m.cost_usd ? ` · ${money(m.cost_usd)}` : ""}
                      {m.status === "stopped" && " · stopped"}
                      {m.status === "error" && " · failed"}
                    </div>
                  </div>
                )}
              </article>
            ))}
            {activeId && toReview.some((m) => m.conversation_id === activeId) && (
              <section aria-label="Memory suggestions" className="space-y-2">
                {toReview
                  .filter((m) => m.conversation_id === activeId)
                  .map((m) => (
                    <MemorySuggestion key={m.id} memory={m} onDone={() => void loadMemories()} />
                  ))}
              </section>
            )}
            <div ref={bottomRef} />
          </div>
          {!following && messages.length > 0 && (
            <button
              type="button"
              onClick={() => {
                setFollowing(true);
                bottomRef.current?.scrollIntoView({ block: "end", behavior: "smooth" });
              }}
              className="sticky bottom-3 left-1/2 block -translate-x-1/2 rounded-full border border-zinc-300 bg-white px-3 py-1.5 text-sm shadow dark:border-zinc-700 dark:bg-zinc-900"
            >
              ↓ Jump to latest
            </button>
          )}
        </section>
        {/* One polite live region: announces state changes, never the streaming text itself. */}
        <div role="status" aria-live="polite" className="sr-only">
          {announce}
        </div>

        {error && (
          <p role="alert" className="mx-auto w-full max-w-3xl px-4 text-sm text-red-600">
            {error}
          </p>
        )}

        <form
          onSubmit={send}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
          className="mx-auto w-full max-w-3xl p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]"
        >
          {(pending.length > 0 || uploading > 0) && (
            <ul aria-label="Files to send" className="mb-2 flex flex-wrap gap-2">
              {pending.map((d) => (
                <li
                  key={d.id}
                  data-testid="pending-file"
                  data-status={d.status}
                  className="flex items-center gap-2 rounded-lg border border-zinc-300 px-2 py-1 text-xs dark:border-zinc-700"
                >
                  <span className="max-w-40 truncate">{d.name}</span>
                  <DocStatus doc={d} />
                  <button
                    type="button"
                    aria-label={`Remove ${d.name}`}
                    onClick={() => void removePending(d)}
                    className="min-h-6 min-w-6 text-zinc-500"
                  >
                    ✕
                  </button>
                </li>
              ))}
              {uploading > 0 && <li className="animate-pulse text-xs text-zinc-500">Uploading…</li>}
            </ul>
          )}
          <div
            className={`flex items-end gap-2 rounded-2xl border p-2 ${
              dragOver ? "border-blue-500 bg-blue-50 dark:bg-blue-950/30" : "border-zinc-300 dark:border-zinc-700"
            }`}
          >
            <button
              type="button"
              aria-label="Attach files"
              title="Attach files or images"
              onClick={() => fileRef.current?.click()}
              className="min-h-10 min-w-10 rounded-xl text-lg text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            >
              📎
            </button>
            <input
              ref={fileRef}
              type="file"
              multiple
              hidden
              aria-label="Attach files input"
              accept=".pdf,.docx,.txt,.md,.markdown,.csv,.tsv,.json,.log,.yaml,.yml,.html,.htm,.png,.jpg,.jpeg,.gif,.webp"
              onChange={(e) => {
                if (e.target.files?.length) void attachFiles(e.target.files);
                e.target.value = "";
              }}
            />
            <textarea
              ref={composerRef}
              aria-label="Message"
              aria-keyshortcuts="/"
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Message Vero"
              className="max-h-48 min-h-10 flex-1 resize-none bg-transparent px-2 py-2 outline-none"
            />
            {sending ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                title="Stop (Esc)"
                className="rounded-xl border border-zinc-300 px-4 py-2 text-sm dark:border-zinc-700"
              >
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim() || !model || reading || uploading > 0}
                title={reading || uploading > 0 ? "Wait until your files are ready" : undefined}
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
      {knowledgeOpen && <KnowledgePanel onClose={() => setKnowledgeOpen(false)} />}
      {memoryOpen && <MemoryPanel onClose={() => setMemoryOpen(false)} onChanged={() => void loadMemories()} />}
      {passage && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 sm:items-center" role="dialog" aria-label="Source passage">
          <div className="max-h-[85%] w-full max-w-xl overflow-y-auto rounded-t-2xl bg-white p-5 dark:bg-zinc-900 sm:rounded-2xl">
            <div className="mb-3 flex items-start justify-between gap-2">
              <h2 className="font-semibold">
                {passage.document_name}
                {passage.page ? <span className="font-normal text-zinc-500"> · page {passage.page}</span> : null}
              </h2>
              <button onClick={() => setPassage(null)} aria-label="Close passage" className="px-2 text-zinc-500">
                ✕
              </button>
            </div>
            <p className="whitespace-pre-wrap text-sm leading-relaxed">{passage.text}</p>
          </div>
        </div>
      )}
      {settingsOpen && (
        <SettingsPanel user={user} onClose={() => setSettingsOpen(false)} onAccountDeleted={onAccountDeleted} />
      )}
    </div>
  );
}
