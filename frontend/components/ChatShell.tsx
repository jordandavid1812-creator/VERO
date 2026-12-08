"use client";

import {
  Fragment,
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
  voiceApi,
  researchApi,
  type ResearchStatus,
  type VoiceStatus,
  fileUrl,
  uploadFile,
  type Artifact,
  type Chat,
  type ChatDetail,
  type Doc,
  type Memory,
  type Message,
  type AttachmentRef,
  type TurnTarget,
  type Passage,
  type ModelInfo,
  type PendingApproval,
  type Preset,
  type SearchHit,
  type SelfCheck,
  type Skill,
  type ThinkingMode,
  type User,
} from "@/lib/api";
import { namePasted, prepareImage } from "@/lib/images";
import Markdown from "./Markdown";
import KnowledgePanel, { DocStatus, errText } from "./KnowledgePanel";
import MemoryPanel, { MemorySuggestion } from "./MemoryPanel";
import GraphPanel from "./GraphPanel";
import TasksPanel from "./TasksPanel";
import WatchersPanel from "./WatchersPanel";
import UsagePanel from "./UsagePanel";
import PresetsPanel from "./PresetsPanel";
import SettingsPanel from "./SettingsPanel";
import { NotificationsBell, refreshNotifications } from "./Notifications";
import ShareDialog from "./ShareDialog";
import { comboOf, DEFAULT_SHORTCUTS, showCombo, usePrefs } from "@/lib/prefs";
import SkillsPanel from "./SkillsPanel";
import ToolSteps, { ApprovalCard, toolLabel } from "./ToolSteps";
import ArtifactPanel, { ARTIFACT_REF } from "./ArtifactPanel";
import VoiceControls from "./VoiceControls";
import { SentenceChunker, Speaker } from "@/lib/voice";
import Orb from "./Orb";
import {
  IconArrowDown,
  IconArrowUp,
  IconBell,
  IconBook,
  IconBranch,
  IconChevron,
  IconClock,
  IconChart,
  IconEye,
  IconGraph,
  IconLayers,
  IconRefresh,
  IconCalendar,
  IconCheck,
  IconClip,
  IconCopy,
  IconFile,
  IconGear,
  IconGhost,
  IconGlobe,
  IconLogout,
  IconMenu,
  IconPencil,
  IconPlus,
  IconWand,
  IconSearch,
  IconShare,
  IconShield,
  IconSliders,
  IconSpark,
  IconStop,
  IconTrash,
} from "./Icons";

// The open chat: list fields, plus branch and summary details once loaded.
type ActiveChat = Chat & Partial<Pick<ChatDetail, "summary" | "summary_upto_id" | "forked_from_title">>;

type Props = { user: User; onLogout: () => void; onAccountDeleted: () => void };

const STARTERS = [
  { title: "Plan my day", hint: "From my to-dos and reminders", prompt: "Look at my to-dos and reminders and suggest a plan for today.", icon: IconCalendar, tint: "text-sky-300" },
  { title: "Read a web page", hint: "Summarize a link for me", prompt: "Summarize this page in five bullet points: ", icon: IconGlobe, tint: "text-cyan-300" },
  { title: "Remember something", hint: "About you, in every chat", prompt: "Please remember that I ", icon: IconSpark, tint: "text-violet-300" },
  { title: "Add a reminder", hint: "A to-do with a time", prompt: "Remind me tomorrow at 9am to ", icon: IconBell, tint: "text-fuchsia-300" },
];

function greeting(d = new Date()) {
  const h = d.getHours();
  return h < 5 ? "Up late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

const clock = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
};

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
      className="inline-flex min-h-7 items-center gap-1 rounded-lg px-2 text-zinc-400 transition hover:bg-white/5 hover:text-zinc-100"
    >
      {copied ? <IconCheck className="h-3.5 w-3.5" /> : <IconCopy className="h-3.5 w-3.5" />}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

/** A research report as a Markdown file, or printed (the browser's "Save as PDF"). */
function ReportExport({ id, text }: { id: number; text: string }) {
  const name = (/^# (.+)$/m.exec(text)?.[1] ?? "Research").replace(/[^\w\- ]+/g, "").trim().slice(0, 80) || "Research";
  function download() {
    const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${name}.md`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function print() {
    const el = document.getElementById(`reply-${id}`);
    if (!el) return;
    document.body.classList.add("vero-printing");
    el.classList.add("vero-print-target");
    const done = () => {
      document.body.classList.remove("vero-printing");
      el.classList.remove("vero-print-target");
      window.removeEventListener("afterprint", done);
    };
    window.addEventListener("afterprint", done);
    window.print();
  }
  return (
    <>
      <button type="button" onClick={download} className={ACT} title="Download the report as a Markdown file">
        <IconFile className="h-3.5 w-3.5" />
        Markdown
      </button>
      <button type="button" onClick={print} className={ACT} title="Print the report, or choose Save as PDF">
        <IconFile className="h-3.5 w-3.5" />
        PDF
      </button>
    </>
  );
}

const ACT =
  "inline-flex min-h-7 items-center gap-1 rounded-lg px-2 text-zinc-400 transition hover:bg-white/5 hover:text-zinc-100 disabled:opacity-40";

/** ‹ 2/3 › for a message that was edited or retried. */
function Versions({ m, onPick, disabled }: { m: Message; onPick: (id: number) => void; disabled: boolean }) {
  const ids = m.sibling_ids ?? [];
  const i = ids.indexOf(m.id);
  if (ids.length < 2 || i < 0) return null;
  return (
    <span role="group" aria-label="Versions" className="inline-flex items-center text-zinc-400">
      <button
        type="button"
        aria-label="Previous version"
        disabled={disabled || i === 0}
        onClick={() => onPick(ids[i - 1])}
        className="rounded-md p-1 hover:bg-white/5 hover:text-white disabled:opacity-30"
      >
        <IconChevron left />
      </button>
      <span className="min-w-8 text-center tabular-nums" data-testid="version" aria-label={`Version ${i + 1} of ${ids.length}`}>
        {i + 1}/{ids.length}
      </span>
      <button
        type="button"
        aria-label="Next version"
        disabled={disabled || i === ids.length - 1}
        onClick={() => onPick(ids[i + 1])}
        className="rounded-md p-1 hover:bg-white/5 hover:text-white disabled:opacity-30"
      >
        <IconChevron />
      </button>
    </span>
  );
}

const MODES: { id: ThinkingMode; label: string; hint: string }[] = [
  { id: "auto", label: "Auto", hint: "Vero picks Quick, Think or Deep for each message (simple ones cost less)" },
  { id: "quick", label: "Quick", hint: "Fast answers: the quickest model, no extended thinking" },
  { id: "think", label: "Think", hint: "Thinks before answering, on the model you picked" },
  { id: "deep", label: "Deep", hint: "The strongest model thinks longer and checks its answer (costs more)" },
];

// The model's own short summary of how it reasoned, folded away by default.
function ReasoningSummary({ text }: { text: string }) {
  return (
    <details className="mb-2 rounded-2xl border border-white/10 bg-white/[0.03] px-3 py-2 text-sm text-zinc-400">
      <summary className="cursor-pointer select-none text-xs font-medium text-zinc-400 hover:text-zinc-200">
        Reasoning summary
      </summary>
      <p className="mt-2 whitespace-pre-wrap leading-relaxed">{text}</p>
    </details>
  );
}

const CHECK_KINDS: Record<string, string> = {
  factual: "Factual error",
  unsupported: "Unsupported claim",
  logic: "Logic gap",
  alternative: "Missed alternative",
  overconfidence: "Overconfident",
};

// The self-check's result: a badge that opens what the review found and changed.
function CheckBadge({ check }: { check: SelfCheck }) {
  const [showOriginal, setShowOriginal] = useState(false);
  const label =
    check.status === "revised" ? "Checked ✓ · corrected" : check.status === "ok" ? "Checked ✓" : "Couldn't check";
  const tone =
    check.status === "failed"
      ? "border-white/10 text-zinc-400"
      : check.status === "revised"
        ? "border-violet-400/30 text-violet-200"
        : "border-emerald-400/30 text-emerald-300";
  return (
    <details className="group mt-2 text-xs">
      <summary
        className={`inline-flex cursor-pointer select-none items-center gap-1 rounded-full border bg-white/[0.03] px-2.5 py-1 ${tone}`}
      >
        {label}
      </summary>
      <div className="glass mt-2 space-y-2 rounded-2xl p-3 text-sm text-zinc-300">
        {check.status === "failed" ? (
          <p>The review couldn&apos;t be completed, so this answer wasn&apos;t checked.</p>
        ) : check.issues.length === 0 ? (
          <p>A second look found nothing to correct.</p>
        ) : (
          <>
            <p className="text-zinc-400">
              {check.status === "revised" ? "A second look found and fixed:" : "A second look noted:"}
            </p>
            <ul className="list-disc space-y-1 pl-5">
              {check.issues.map((i, n) => (
                <li key={n}>
                  <span className="font-medium text-zinc-200">{CHECK_KINDS[i.kind] ?? "Note"}:</span> {i.note}
                </li>
              ))}
            </ul>
          </>
        )}
        {check.original && (
          <div>
            <button
              type="button"
              aria-expanded={showOriginal}
              onClick={() => setShowOriginal((s) => !s)}
              className="vero-chip rounded-full px-2.5 py-1 text-xs text-zinc-300"
            >
              {showOriginal ? "Hide the first answer" : "Show the first answer"}
            </button>
            {showOriginal && (
              <div className="mt-2 rounded-xl border border-white/10 bg-white/[0.02] p-3 text-zinc-400">
                <Markdown text={check.original} />
              </div>
            )}
          </div>
        )}
      </div>
    </details>
  );
}

function ThinkingIndicator({ label = "Thinking" }: { label?: string }) {
  return (
    <span className="inline-flex items-center gap-2.5 py-1 text-sm">
      <span className="loader-dots" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
      <span className="shimmer font-medium">{label}…</span>
    </span>
  );
}

const money = (v: number | null | undefined) =>
  v == null ? "" : `$${v < 0.01 ? v.toFixed(4) : v.toFixed(2)}`;

export default function ChatShell({ user, onLogout, onAccountDeleted }: Props) {
  const [chats, setChats] = useState<Chat[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [active, setActive] = useState<ActiveChat | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [models, setModels] = useState<ModelInfo[]>([]);
  // Local models (Private chats) and the one a new private chat starts with; null: none.
  const [localModels, setLocalModels] = useState<string[]>([]);
  const [privateModel, setPrivateModel] = useState<string | null>(null);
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
  const [shareOpen, setShareOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const prefs = usePrefs();
  const enterToSend = prefs.get("chat.enter_to_send", true);
  // Voice mode: what the server offers, and the speaker that reads replies aloud.
  const readAloud = prefs.get("voice.read_aloud", false);
  const [voice, setVoice] = useState<VoiceStatus | null>(null);
  const [speaking, setSpeaking] = useState(false);
  const speakerRef = useRef<Speaker | null>(null);
  const speakChatRef = useRef<string | null>(null);
  useEffect(() => {
    speakChatRef.current = activeId;
  }, [activeId]);
  useEffect(() => {
    voiceApi.status().then(
      (v) => {
        setVoice(v);
        if (v.tts !== "off")
          speakerRef.current = new Speaker(v.tts, (t, signal) => voiceApi.speak(t, signal, speakChatRef.current), setSpeaking);
      },
      () => setVoice(null),
    );
    return () => speakerRef.current?.stop();
  }, []);
  const stopSpeaking = useCallback(() => speakerRef.current?.stop(), []);
  // Deep Research: the composer's Research switch, when the server offers it.
  const [research, setResearch] = useState<ResearchStatus | null>(null);
  const [researchOn, setResearchOn] = useState(false);
  useEffect(() => {
    researchApi.status().then(setResearch, () => setResearch(null));
  }, []);
  const preferredModel = prefs.get<string | null>("chat.default_model", null);
  const stepsOpen = prefs.get<string>("chat.tool_steps", "collapsed") === "expanded";
  const shortcutsOn = prefs.get("shortcuts.enabled", true);
  const shortcutKeys = prefs.get<Record<string, string>>("shortcuts.keys", DEFAULT_SHORTCUTS);
  const [serverDefault, setServerDefault] = useState("");
  // New chats start on your chosen model if the server still offers it.
  const startModel = models.some((m) => m.id === preferredModel) ? preferredModel! : serverDefault;
  useEffect(() => {
    // Settings arrive after the models: a new chat starts on the chosen model.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (!activeId && startModel) setModel(startModel);
  }, [startModel, activeId]);
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const [knowledgeOpen, setKnowledgeOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [graphOpen, setGraphOpen] = useState(false);
  const [tasksOpen, setTasksOpen] = useState(false);
  const [watchersOpen, setWatchersOpen] = useState(false);
  const [usageOpen, setUsageOpen] = useState(false);
  // Things watchers noticed that haven't been read yet (the sidebar badge).
  const [watchNews, setWatchNews] = useState(0);
  // Actions scheduled tasks asked to take, waiting for approval (the sidebar badge).
  const [actionsWaiting, setActionsWaiting] = useState(0);
  // Knowledge-graph suggestions waiting for review (the sidebar badge).
  const [graphToReview, setGraphToReview] = useState(0);
  const [skillsOpen, setSkillsOpen] = useState(false);
  // Skills the user can call with /name (enabled ones), and the "/" popup's state.
  const [skills, setSkills] = useState<Skill[]>([]);
  const [slashIndex, setSlashIndex] = useState(0);
  const [slashDismissed, setSlashDismissed] = useState<string | null>(null);
  // For the next new chat: temporary (no memory, not kept in history).
  const [temporary, setTemporary] = useState(false);
  // For the next new chat: private (a local model only; nothing leaves the server).
  const [privateNew, setPrivateNew] = useState(false);
  // The thinking mode picked for the next new chat (otherwise the personal default).
  const [newMode, setNewMode] = useState<ThinkingMode | null>(null);
  const chatMode: ThinkingMode = active?.mode ?? newMode ?? prefs.get<ThinkingMode>("chat.default_mode", "think");
  const [memories, setMemories] = useState<Memory[]>([]);
  // Files attached to the message being written (uploaded to the chat already).
  const [pending, setPending] = useState<Doc[]>([]);
  const [uploading, setUploading] = useState(0);
  const [passage, setPassage] = useState<Passage | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [announce, setAnnounce] = useState("");
  // Branches and compaction (M5).
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [compacting, setCompacting] = useState(false);
  const [summarising, setSummarising] = useState(false);
  const activeIdRef = useRef<string | null>(null);
  const tempIdRef = useRef(0); // ids for messages not saved yet (negative)
  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);
  // Artifacts of this chat; the one open in the side panel; the one the next message is about.
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [openArtifact, setOpenArtifact] = useState<string | null>(null);
  const [artifactRefresh, setArtifactRefresh] = useState(0);
  const [askArtifact, setAskArtifact] = useState<Artifact | null>(null);
  const loadArtifacts = useCallback(async (cid: string | null) => {
    if (!cid) return setArtifacts([]);
    try {
      const list = await api.artifacts(cid);
      if (activeIdRef.current === cid) setArtifacts(list);
    } catch {
      /* the chat may be gone; the list just stays empty */
    }
  }, []);
  useEffect(() => {
    speakerRef.current?.stop();
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setOpenArtifact(null);
    setAskArtifact(null);
    void loadArtifacts(activeId);
  }, [activeId, loadArtifacts]);
  // After signing in to a connection, the server sends the browser back to /?connected=name.
  useEffect(() => {
    const url = new URL(window.location.href);
    const name = url.searchParams.get("connected");
    if (!name) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setNotice(`Signed in to ${name.slice(0, 32)}. New tools from it wait for your approval in Settings, Connections.`);
    url.searchParams.delete("connected");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }, []);
  // After connecting Google, the server sends the browser back to /?integration=google&result=…
  useEffect(() => {
    const url = new URL(window.location.href);
    if (url.searchParams.get("integration") !== "google") return;
    const result = url.searchParams.get("result");
    const message = (url.searchParams.get("message") ?? "").slice(0, 200);
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setNotice(
      result === "connected"
        ? "Google is connected. Vero can read your email and calendar; sending and booking always ask you first."
        : result === "declined"
          ? "Google wasn't connected (you declined)."
          : `Google wasn't connected. ${message}`,
    );
    for (const k of ["integration", "result", "message"]) url.searchParams.delete(k);
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }, []);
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
  const loadGraph = useCallback(async () => {
    try {
      const g = await api.graph();
      setGraphToReview(g.relations.filter((r) => r.status === "pending").length);
    } catch {
      // Optional, like memory.
    }
  }, []);
  const loadActions = useCallback(async () => {
    try {
      setActionsWaiting((await api.actions()).length);
    } catch {
      // Optional, like memory.
    }
  }, []);
  const loadWatchNews = useCallback(async () => {
    try {
      setWatchNews((await api.watchEvents(true)).length);
    } catch {
      // Optional, like memory.
    }
  }, []);
  const loadSkills = useCallback(async () => {
    try {
      const list = await api.skills();
      setSkills(list.available ? list.items.filter((s) => s.enabled) : []);
    } catch {
      // Optional: the panel shows errors when opened.
    }
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        const m = await api.models();
        setModels(m.models);
        setLocalModels(m.local ?? []);
        setPrivateModel(m.private_model ?? null);
        setServerDefault(m.default ?? m.models[0]?.id ?? "");
        setModel(m.default ?? m.models[0]?.id ?? "");
        await Promise.all([loadChats(), loadPresets(), loadMemories(), loadSkills(), loadGraph(), loadActions(), loadWatchNews()]);
      } catch (e) {
        setError(e instanceof ApiError ? e.message : "Failed to load");
      }
    })();
  }, [loadChats, loadPresets, loadMemories, loadSkills, loadGraph, loadActions, loadWatchNews]);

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
    setEditing(null);
    setNotice(null);
    setModel(detail.model);
    void loadMemories(); // suggestions may have arrived from another tab or device
  }

  /** Opens what a notification points at: a chat, or the tasks or watchers panel. */
  function openLink(link: string) {
    const url = new URL(link, window.location.origin);
    if (url.origin !== window.location.origin) return;
    const chat = url.searchParams.get("chat");
    const panel = url.searchParams.get("panel");
    if (chat && /^[A-Za-z0-9_-]{1,64}$/.test(chat)) void openChat(chat).catch(() => setError("That chat isn't there any more."));
    else if (panel === "tasks") setTasksOpen(true);
    else if (panel === "watchers") setWatchersOpen(true);
    else if (panel === "usage") setUsageOpen(true);
  }
  // A clicked push notification opens /?chat=… or /?panel=….
  const linkHandled = useRef(false);
  useEffect(() => {
    if (linkHandled.current) return;
    linkHandled.current = true;
    const url = new URL(window.location.href);
    if (!url.searchParams.has("chat") && !url.searchParams.has("panel")) return;
    const link = `/?${url.searchParams}`;
    for (const k of ["chat", "panel"]) url.searchParams.delete(k);
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    // eslint-disable-next-line react-hooks/set-state-in-effect
    openLink(link);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function newChat() {
    abortRef.current?.abort();
    setModel(startModel);
    setNewMode(null);
    setActiveId(null);
    setActive(null);
    setMessages([]);
    setApprovals([]);
    setPending([]);
    setError(null);
    setNotice(null);
    setEditing(null);
    setSidebarOpen(false);
    setTemporary(false);
    setPrivateNew(false);
  }

  // Keyboard shortcuts, as set in Settings, Keyboard (defaults: Ctrl/Cmd+Shift+O new chat,
  // Ctrl/Cmd+K search, "/" message box, Ctrl/Cmd+Shift+C copy the last reply,
  // Ctrl/Cmd+/ this list). A shortcut without Ctrl/Cmd or Alt doesn't fire while typing.
  useEffect(() => {
    if (!shortcutsOn) return;
    function onKey(e: globalThis.KeyboardEvent) {
      if (e.isComposing) return;
      const combo = comboOf(e);
      if (!combo) return;
      const action = Object.entries(shortcutKeys).find(([, c]) => c === combo)?.[0];
      if (!action) return;
      const typing = e.target instanceof HTMLElement && e.target.closest("input, textarea, select, [contenteditable]");
      if (typing && !e.ctrlKey && !e.metaKey && !e.altKey) return;
      if (settingsOpen && action !== "help") return; // the shortcut recorder owns the keys there
      e.preventDefault();
      if (action === "new_chat") {
        newChat();
        composerRef.current?.focus();
      } else if (action === "search") {
        setSidebarOpen(true);
        searchRef.current?.focus();
      } else if (action === "focus_composer") {
        composerRef.current?.focus();
      } else if (action === "copy_last") {
        const last = [...messages].reverse().find((m) => m.role === "assistant" && m.content);
        if (last) {
          void navigator.clipboard?.writeText(last.content);
          setNotice("Copied Vero's last reply.");
        }
      } else if (action === "help") {
        setHelpOpen((o) => !o);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  function togglePrivate() {
    const on = !privateNew;
    setPrivateNew(on);
    if (on) {
      setResearchOn(false);
      if (privateModel && !localModels.includes(model)) setModel(privateModel);
    } else if (!localModels.includes(serverDefault)) {
      setModel(serverDefault);
    }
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

  async function changeMode(mode: ThinkingMode) {
    if (!active) {
      setNewMode(mode);
      return;
    }
    try {
      const c = await api.patchChat(active.id, { mode });
      setActive((a) => (a && a.id === c.id ? { ...a, mode: c.mode } : a));
    } catch (e) {
      setError(errText(e));
    }
  }

  async function ensureChat(): Promise<string> {
    if (activeId) return activeId;
    const chat = await api.createChat({
      // A private chat takes only a local model; the server picks one if this isn't.
      ...(!privateNew || localModels.includes(model) ? { model } : {}),
      ...(presetId ? { preset_id: presetId } : {}),
      ...(temporary ? { temporary: true } : {}),
      ...(privateNew ? { private: true } : {}),
      ...(newMode ? { mode: newMode } : presetId ? {} : { mode: chatMode }),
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
        const doc = await uploadFile({ chatId }, await prepareImage(f));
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

  /** What the user said, as text: sent at once, and the reply is spoken. */
  async function sendSpoken(text: string) {
    if (sending || reading || uploading) return;
    const files = pending.filter((d) => d.status === "ready");
    await runTurn({
      content: text,
      attachments: files.map((d) => ({ id: d.id, name: d.name, kind: d.kind })),
      target: { kind: "continue" },
      keep: messages,
      artifactId: askArtifact?.id,
      speak: true,
      onStarted: () => {
        setPending([]);
        setAskArtifact(null);
      },
    });
  }

  async function send(e?: FormEvent) {
    e?.preventDefault();
    const content = input.trim();
    if (!content || sending || reading || uploading) return;
    if (readAloud) speakerRef.current?.unlock(); // a click: the browser allows sound now
    const files = pending.filter((d) => d.status === "ready");
    await runTurn({
      content,
      attachments: files.map((d) => ({ id: d.id, name: d.name, kind: d.kind })),
      target: { kind: "continue" },
      keep: messages,
      artifactId: askArtifact?.id,
      research: researchOn,
      onStarted: () => {
        setInput("");
        setPending([]);
        setAskArtifact(null);
      },
    });
  }

  /** Save an edited message as a new version (the old one stays, reachable with ‹ ›). */
  async function saveEdit(m: Message, text: string) {
    const content = text.trim();
    if (!content || sending) return;
    const idx = messages.findIndex((x) => x.id === m.id);
    setEditing(null);
    await runTurn({
      content,
      attachments: m.attachments ?? [],
      target: { kind: "edit", parentId: m.parent_id ?? null },
      keep: messages.slice(0, Math.max(idx, 0)),
    });
  }

  /** Answer the same message again; the new reply sits beside the old one. */
  async function retryReply(m: Message) {
    if (sending) return;
    const idx = messages.findIndex((x) => x.id === m.id);
    await runTurn({
      content: "",
      attachments: [],
      target: { kind: "retry", messageId: m.id },
      keep: messages.slice(0, Math.max(idx, 0)),
    });
  }

  async function showVersion(id: number) {
    if (!activeId || sending) return;
    try {
      const detail = await api.selectBranch(activeId, id);
      setActive(detail);
      setMessages(detail.messages);
      setAnnounce("Showing another version.");
    } catch (err) {
      setError(errText(err));
    }
  }

  async function branchFrom(m: Message) {
    if (!activeId) return;
    try {
      const chat = await api.forkChat(activeId, m.id);
      await loadChats();
      await openChat(chat.id);
      setAnnounce("Opened a new chat that continues from that message.");
    } catch (err) {
      setError(errText(err));
    }
  }

  async function summariseNow() {
    if (!activeId || sending || summarising) return;
    setSummarising(true);
    setError(null);
    try {
      const out = await api.compactChat(activeId);
      setActive((a) =>
        a ? { ...a, summary: out.summary, summary_upto_id: out.summary_upto_id, total_cost_usd: out.total_cost_usd } : a,
      );
      setAnnounce("Earlier messages were summarised.");
    } catch (err) {
      setError(errText(err));
    } finally {
      setSummarising(false);
    }
  }

  async function refreshActive(chatId: string) {
    try {
      const detail = await api.chat(chatId);
      if (activeIdRef.current !== chatId) return;
      setActive(detail);
      setMessages(detail.messages);
    } catch {
      // Keep what is on screen; opening the chat again reloads it.
    }
  }

  async function runTurn(opts: {
    content: string;
    attachments: AttachmentRef[];
    target: TurnTarget;
    keep: Message[];
    artifactId?: string;
    speak?: boolean;
    research?: boolean;
    onStarted?: () => void;
  }) {
    if (sending) return;
    setError(null);
    setNotice(null);
    setSending(true);
    const isNew = messages.length === 0;
    let chatId: string | null = null;
    let aborted = false;
    try {
      chatId = await ensureChat();
      opts.onStarted?.();
      setFollowing(true);
      setAnnounce("");
      const now = new Date().toISOString();
      tempIdRef.current -= 2;
      const userMsg: Message = {
        id: tempIdRef.current, seq: 0, role: "user", content: opts.content, model, status: "complete",
        cost_usd: null, created_at: now, attachments: opts.attachments,
      };
      const draft: Message = {
        id: tempIdRef.current - 1, seq: 0, role: "assistant", content: "", model,
        status: "streaming", cost_usd: null, created_at: now,
      };
      setMessages([...opts.keep, ...(opts.target.kind === "retry" ? [] : [userMsg]), draft]);
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      const patchDraft = (fn: (d: Message) => Message) =>
        setMessages((m) => m.map((x) => (x.id === draft.id ? fn(x) : x)));
      // Read the reply aloud sentence by sentence while it is still being written.
      const speaker = isPrivate && voice?.tts === "server" ? null : speakerRef.current;
      const chunker = speaker && (opts.speak || readAloud) ? new SentenceChunker() : null;
      if (chunker) speaker?.stop();

      await streamMessage(
        chatId,
        opts.content,
        model,
        (ev) => {
          if (ev.event === "delta") {
            patchDraft((d) => ({ ...d, content: d.content + ev.data.text }));
            if (chunker) speaker?.say(chunker.push(ev.data.text));
          }
          else if (ev.event === "start") patchDraft((d) => ({ ...d, model: ev.data.model, mode: ev.data.mode ?? null, route: ev.data.route ?? null }));
          else if (ev.event === "checking") {
            patchDraft((d) => ({ ...d, checking: true }));
            setAnnounce("Vero is checking its answer.");
          } else if (ev.event === "checked")
            patchDraft((d) => ({ ...d, checking: false, check: ev.data.check, content: ev.data.text }));
          else if (ev.event === "reasoning")
            patchDraft((d) => ({ ...d, reasoning: d.reasoning ? `${d.reasoning}\n\n${ev.data.text}` : ev.data.text }));
          else if (ev.event === "done") {
            if (chunker) speaker?.say(chunker.flush());
            patchDraft((d) => ({
              ...d,
              id: ev.data.message_id,
              status: "complete",
              cost_usd: ev.data.cost_usd,
              sources: ev.data.sources ?? [],
            }));
            setActive((a) => (a ? { ...a, total_cost_usd: ev.data.total_cost_usd } : a));
            const b = ev.data.budget;
            if (b && b.state !== "ok" && b.state !== "off")
              setNotice(
                b.state === "over"
                  ? `This month's model budget is used up (${b.percent}%).`
                  : `This month's model spend is at ${b.percent}% of the budget.`,
              );
            if (ev.data.graph_proposals?.length) void loadGraph();
            if (ev.data.memory_proposals?.length) {
              void loadMemories();
              setAnnounce("Vero has replied and suggested something to remember. Review it below the reply.");
            } else if (ev.data.graph_proposals?.length)
              setAnnounce("Vero has replied and suggested a fact for your knowledge graph. Review it in Knowledge graph.");
            else setAnnounce("Vero has replied.");
          } else if (ev.event === "error") {
            patchDraft((d) => ({ ...d, status: "error" }));
            setError(ev.data.message);
            setAnnounce("The reply failed.");
          } else if (ev.event === "compacting") {
            setCompacting(true);
            setAnnounce("This chat is long. Summarising the earlier messages first.");
          } else if (ev.event === "compacted") {
            setCompacting(false);
            setActive((a) => (a ? { ...a, summary: ev.data.summary, summary_upto_id: ev.data.summary_upto_id } : a));
          } else if (ev.event === "notice") {
            setCompacting(false);
            setNotice(ev.data.message);
          } else if (ev.event === "tool_start") {
            patchDraft((d) => ({ ...d, tool_steps: [...(d.tool_steps ?? []), ev.data] }));
          } else if (ev.event === "tool_end") {
            const made = typeof ev.data.output === "string" && ev.data.status === "done" ? ARTIFACT_REF.exec(ev.data.output) : null;
            if (made && chatId) {
              setOpenArtifact(made[1]);
              setArtifactRefresh((n) => n + 1);
              void loadArtifacts(chatId);
            }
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
        opts.attachments.map((a) => a.id),
        opts.target,
        opts.artifactId,
        opts.research,
      );
      await loadChats();
      if (isNew && !temporary) void pollTitle(chatId);
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        aborted = true;
        setMessages((m) => m.map((x) => (x.status === "streaming" ? { ...x, status: "stopped" } : x)));
      } else {
        setError(err instanceof ApiError ? err.message : "Sending failed");
        setMessages((m) => m.map((x) => (x.status === "streaming" ? { ...x, status: "error" } : x)));
      }
    } finally {
      abortRef.current = null;
      setSending(false);
      setCompacting(false);
      setApprovals([]);
    }
    // Reload from the server: real ids and versions for edit, retry and ‹ ›.
    // After Stop, the server saves the partial reply a moment later.
    if (chatId) {
      const id = chatId;
      if (aborted) setTimeout(() => void refreshActive(id), 600);
      else await refreshActive(id);
    }
  }

  async function setTrustCode(on: boolean) {
    if (!activeId) return;
    try {
      const c = await api.patchChat(activeId, { trust_code: on });
      setChats((cs) => cs.map((x) => (x.id === c.id ? { ...x, trust_code: c.trust_code } : x)));
    } catch (err) {
      setError(errText(err));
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

  // "/" at the start of the message offers the user's skills (until a space is typed).
  const slashMatch = /^\/([a-z0-9-]*)$/.exec(input);
  const slashOptions =
    slashMatch && slashDismissed !== input ? skills.filter((s) => s.name.startsWith(slashMatch[1])).slice(0, 8) : [];
  const slashActive = Math.min(slashIndex, Math.max(slashOptions.length - 1, 0));

  function pickSkill(s: Skill) {
    setInput(`/${s.name} `);
    setSlashIndex(0);
    composerRef.current?.focus();
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (slashOptions.length > 0) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const n = slashOptions.length;
        setSlashIndex((slashActive + (e.key === "ArrowDown" ? 1 : n - 1)) % n);
        return;
      }
      if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
        e.preventDefault();
        pickSkill(slashOptions[slashActive]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setSlashDismissed(input);
        return;
      }
    }
    if (e.key === "Escape" && sending) {
      e.preventDefault();
      abortRef.current?.abort();
      return;
    }
    if (isSendKey(e)) {
      e.preventDefault();
      void send();
    }
  }

  // Enter sends, or with "Enter sends" off, Ctrl/Cmd+Enter does (Enter makes a new line).
  function isSendKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return false;
    return enterToSend || e.ctrlKey || e.metaKey;
  }

  const modelLabel = (id: string | null) => models.find((m) => m.id === id)?.label ?? id ?? "";

  const empty = messages.length === 0;
  const isTemporary = active ? active.temporary : temporary;
  const isPrivate = active ? !!active.private : privateNew;
  const initial = (user.username[0] ?? "?").toUpperCase();
  const navBtn =
    "flex w-full items-center gap-3 rounded-xl px-3 py-2 text-sm text-zinc-300 transition hover:bg-white/5 hover:text-white";
  const selectCls =
    "rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-1.5 text-sm text-zinc-200 outline-none transition hover:bg-white/[0.07] focus:border-violet-400/60";

  return (
    <div className="flex h-full">
      {/* Sidebar: a drawer on phones, fixed column on desktop */}
      <aside
        className={`fixed inset-y-0 left-0 z-30 flex w-72 flex-col border-r border-white/5 bg-[#080b1a]/95 backdrop-blur-xl transition-transform md:static md:translate-x-0 md:bg-white/[0.02] ${
          sidebarOpen ? "translate-x-0" : "-translate-x-full"
        }`}
        aria-label="Chats"
        data-open={sidebarOpen}
      >
        <div className="flex items-center gap-3 px-4 pb-3 pt-4">
          <span className="flex h-10 w-10 items-center justify-center rounded-2xl bg-[#0b0e1c] shadow-[0_0_24px_-6px_rgba(124,58,237,0.8)] ring-1 ring-white/10">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/vero-mark.png" alt="" className="h-5 w-5 object-contain" />
          </span>
          <div className="leading-tight">
            <div className="text-lg font-semibold tracking-[0.18em]">VERO</div>
            <div className="text-[10px] uppercase tracking-[0.22em] text-zinc-500">Your AI companion</div>
          </div>
        </div>

        <div className="space-y-0.5 px-3">
          <button
            onClick={newChat}
            aria-keyshortcuts="Control+Shift+O Meta+Shift+O"
            title="New chat (Ctrl+Shift+O)"
            className="vero-primary mb-2 flex w-full items-center justify-center gap-2 rounded-xl px-3 py-2.5 text-sm font-semibold"
          >
            <IconPlus className="h-4 w-4" />
            New chat
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setPresetsOpen(true);
            }}
            className={navBtn}
          >
            <IconSliders className="h-4.5 w-4.5 text-sky-300" />
            Presets
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setKnowledgeOpen(true);
            }}
            className={navBtn}
          >
            <IconBook className="h-4.5 w-4.5 text-cyan-300" />
            Knowledge
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setMemoryOpen(true);
            }}
            aria-label={toReview.length ? `Memory, ${toReview.length} to review` : "Memory"}
            className={navBtn}
          >
            <IconSpark className="h-4.5 w-4.5 text-violet-300" />
            Memory
            {toReview.length > 0 && (
              <span
                aria-hidden="true"
                className="ml-auto min-w-5 rounded-full bg-amber-400 px-1.5 text-center text-xs font-semibold text-amber-950"
              >
                {toReview.length}
              </span>
            )}
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setGraphOpen(true);
            }}
            aria-label={graphToReview ? `Knowledge graph, ${graphToReview} to review` : "Knowledge graph"}
            className={navBtn}
          >
            <IconGraph className="h-4.5 w-4.5 text-fuchsia-300" />
            Knowledge graph
            {graphToReview > 0 && (
              <span
                aria-hidden="true"
                className="ml-auto min-w-5 rounded-full bg-amber-400 px-1.5 text-center text-xs font-semibold text-amber-950"
              >
                {graphToReview}
              </span>
            )}
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setTasksOpen(true);
            }}
            aria-label={actionsWaiting ? `Scheduled tasks, ${actionsWaiting} to approve` : "Scheduled tasks"}
            className={navBtn}
          >
            <IconClock className="h-4.5 w-4.5 text-cyan-300" />
            Scheduled tasks
            {actionsWaiting > 0 && (
              <span
                aria-hidden="true"
                className="ml-auto min-w-5 rounded-full bg-amber-400 px-1.5 text-center text-xs font-semibold text-amber-950"
              >
                {actionsWaiting}
              </span>
            )}
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setWatchersOpen(true);
            }}
            aria-label={watchNews ? `Watchers, ${watchNews} new` : "Watchers"}
            className={navBtn}
          >
            <IconEye className="h-4.5 w-4.5 text-emerald-300" />
            Watchers
            {watchNews > 0 && (
              <span
                aria-hidden="true"
                className="ml-auto min-w-5 rounded-full bg-amber-400 px-1.5 text-center text-xs font-semibold text-amber-950"
              >
                {watchNews}
              </span>
            )}
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setUsageOpen(true);
            }}
            className={navBtn}
          >
            <IconChart className="h-4.5 w-4.5 text-violet-300" />
            Usage and cost
          </button>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setSkillsOpen(true);
            }}
            className={navBtn}
          >
            <IconWand className="h-4.5 w-4.5 text-amber-200" />
            Skills
          </button>
        </div>

        <div className="px-3 pb-2 pt-3">
          <div className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] px-3 transition focus-within:border-violet-400/60">
            <IconSearch className="h-4 w-4 shrink-0 text-zinc-500" />
            <input
              type="search"
              ref={searchRef}
              placeholder="Search chats"
              aria-keyshortcuts="Control+K Meta+K"
              aria-label="Search chats"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="min-w-0 flex-1 bg-transparent py-2 text-sm outline-none placeholder:text-zinc-500"
            />
            <kbd className="hidden rounded-md border border-white/10 px-1.5 text-[10px] text-zinc-500 md:inline">Ctrl K</kbd>
          </div>
        </div>
        <div className="px-5 pb-1 text-[11px] font-medium uppercase tracking-wider text-zinc-500">
          {hits ? "Results" : "Recent"}
        </div>
        <nav className="flex-1 overflow-y-auto px-2 pb-2">
          {hits ? (
            <ul aria-label="Search results" className="space-y-0.5">
              {hits.length === 0 && <li className="px-3 py-2 text-sm text-zinc-500">No matches</li>}
              {hits.map((h) => (
                <li key={`${h.conversation_id}-${h.message_id ?? "t"}`}>
                  <button
                    onClick={() => void openChat(h.conversation_id)}
                    className="w-full rounded-xl px-3 py-2 text-left transition hover:bg-white/5"
                  >
                    <div className="truncate text-sm font-medium">{h.title}</div>
                    <div className="truncate text-xs text-zinc-500">{h.snippet}</div>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <ul aria-label="Chat list" className="space-y-0.5">
              {chats.length === 0 && (
                <li className="px-3 py-2 text-sm text-zinc-500">Your chats will appear here.</li>
              )}
              {chats.map((c) => (
                <li key={c.id} className="group flex items-center gap-0.5">
                  <button
                    onClick={() => void openChat(c.id)}
                    className={`min-w-0 flex-1 truncate rounded-xl px-3 py-2 text-left text-sm transition ${
                      c.id === activeId
                        ? "bg-gradient-to-r from-violet-500/25 to-blue-500/5 font-medium text-white ring-1 ring-violet-400/25"
                        : "text-zinc-300 hover:bg-white/5"
                    }`}
                  >
                    {c.private && (
                      <>
                        <IconShield className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-emerald-300" />
                        <span className="sr-only">Private: </span>
                      </>
                    )}
                    {c.title}
                  </button>
                  <button
                    aria-label={`Rename ${c.title}`}
                    onClick={() => void renameChat(c)}
                    className="rounded-lg p-1.5 text-zinc-500 opacity-70 transition hover:bg-white/5 hover:text-zinc-100 hover:opacity-100 md:opacity-0 md:group-hover:opacity-100"
                  >
                    <IconPencil className="h-3.5 w-3.5" />
                  </button>
                  <button
                    aria-label={`Delete ${c.title}`}
                    onClick={() => void deleteChat(c)}
                    className="rounded-lg p-1.5 text-zinc-500 opacity-70 transition hover:bg-red-500/10 hover:text-red-300 hover:opacity-100 md:opacity-0 md:group-hover:opacity-100"
                  >
                    <IconTrash className="h-3.5 w-3.5" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </nav>
        <div className="flex items-center gap-2 border-t border-white/5 p-3">
          <span
            aria-hidden="true"
            className="vero-gradient flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-sm font-semibold text-white"
          >
            {initial}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium">{user.username}</span>
            <span className="block text-xs capitalize text-zinc-500">{user.role}</span>
          </span>
          <button
            onClick={() => {
              setSidebarOpen(false);
              setSettingsOpen(true);
            }}
            aria-label="Settings"
            title="Settings"
            className="rounded-xl p-2 text-zinc-400 transition hover:bg-white/5 hover:text-white"
          >
            <IconGear className="h-5 w-5" />
          </button>
          <button
            onClick={onLogout}
            aria-label="Sign out"
            title="Sign out"
            className="rounded-xl p-2 text-zinc-400 transition hover:bg-white/5 hover:text-white"
          >
            <IconLogout className="h-5 w-5" />
          </button>
        </div>
      </aside>
      {sidebarOpen && <div className="vero-backdrop fixed inset-0 z-20 md:hidden" onClick={() => setSidebarOpen(false)} />}

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="relative z-20 flex items-center gap-2 border-b border-white/5 bg-[#060814]/40 px-3 py-2 backdrop-blur-xl">
          <button
            className="relative rounded-xl p-2 text-zinc-300 hover:bg-white/5 md:hidden"
            aria-label="Open chats"
            title={toReview.length ? "Memory suggestions are waiting for review" : undefined}
            onClick={() => setSidebarOpen(true)}
          >
            <IconMenu className="h-5 w-5" />
            {toReview.length > 0 && (
              <span aria-hidden="true" className="absolute right-1 top-1 h-2 w-2 rounded-full bg-amber-400" />
            )}
          </button>
          <h2 className="min-w-0 flex-1 truncate font-medium text-zinc-100" data-testid="chat-title">
            {active?.title ?? "New chat"}
          </h2>
          <span
            className={`hidden items-center gap-1 rounded-full border border-emerald-400/20 bg-emerald-400/5 px-2.5 py-1 text-xs text-emerald-300 ${openArtifact ? "2xl:inline-flex" : "lg:inline-flex"}`}
            title="Your chats, files and memories are stored on your own server. Messages are sent only to the model provider you pick."
          >
            <IconShield className="h-3.5 w-3.5" />
            Self-hosted
          </span>
          {!activeId && presets.length > 0 && (
            <select
              aria-label="Preset"
              value={presetId}
              onChange={(e) => {
                setPresetId(e.target.value);
                const p = presets.find((x) => x.id === e.target.value);
                if (p?.model) setModel(p.model);
              }}
              className={`max-w-32 ${selectCls}`}
            >
              <option value="">No preset</option>
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          {artifacts.length > 0 && (
            <button
              type="button"
              onClick={() => setOpenArtifact((o) => (o ? null : artifacts[artifacts.length - 1].id))}
              aria-label={`Artifacts, ${artifacts.length}`}
              aria-pressed={openArtifact !== null}
              title="Show what Vero made in this chat"
              className="relative rounded-xl p-2 text-zinc-400 transition hover:bg-white/5 hover:text-white aria-pressed:text-violet-300"
            >
              <IconFile className="h-5 w-5" />
              <span aria-hidden="true" className="absolute -right-0.5 -top-0.5 rounded-full bg-violet-500 px-1 text-[10px] leading-4 text-white">
                {artifacts.length}
              </span>
            </button>
          )}
          {active && !active.temporary && messages.length > 0 && prefs.get("sharing.links", "off") !== "off" && (
            <button
              type="button"
              onClick={() => setShareOpen(true)}
              disabled={sending}
              aria-label="Share chat"
              title="Make a read-only link to this chat"
              className="rounded-xl p-2 text-zinc-400 transition hover:bg-white/5 hover:text-white disabled:opacity-40"
            >
              <IconShare className="h-5 w-5" />
            </button>
          )}
          {active && messages.length >= 4 && (
            <button
              type="button"
              onClick={() => void summariseNow()}
              disabled={sending || summarising}
              aria-label="Summarise earlier messages"
              title="Summarise earlier messages: Vero works from a summary of them, so long chats stay fast and affordable. Nothing is deleted."
              className="rounded-xl p-2 text-zinc-400 transition hover:bg-white/5 hover:text-white disabled:opacity-40"
            >
              {summarising ? <span className="loader-ring" aria-hidden="true" /> : <IconLayers className="h-5 w-5" />}
            </button>
          )}
          <NotificationsBell onOpen={openLink} />
          <select
            aria-label="Model"
            value={model}
            onChange={(e) => void changeModel(e.target.value)}
            className={`max-w-44 ${selectCls}`}
          >
            {(isPrivate ? models.filter((m) => localModels.includes(m.id)) : models).map((m) => (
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
          className={`relative flex-1 overflow-y-auto ${empty ? "flex flex-col" : ""}`}
          aria-label="Messages"
        >
          <div
            className={`mx-auto w-full max-w-3xl px-4 ${empty ? "flex flex-1 flex-col justify-end pb-4 pt-4" : "space-y-6 py-6"}`}
          >
            {isPrivate && (
              <p
                data-testid="private-banner"
                className="mb-4 flex items-start gap-2 rounded-2xl border border-emerald-400/25 bg-emerald-500/10 px-3 py-2 text-left text-sm text-emerald-100"
              >
                <IconShield className="mt-0.5 h-4 w-4 shrink-0 text-emerald-300" />
                <span>
                  Private chat: answered only by {modelLabel(active?.model ?? privateModel)} on your own server. No
                  cloud model, web, tools, connections, memory or sharing, and files you attach aren&apos;t sent
                  for embedding.
                </span>
              </p>
            )}
            {isTemporary && (
              <p
                data-testid="temporary-banner"
                className="mb-4 flex items-start gap-2 rounded-2xl border border-violet-400/25 bg-violet-500/10 px-3 py-2 text-left text-sm text-violet-100"
              >
                <IconGhost className="mt-0.5 h-4 w-4 shrink-0 text-violet-300" />
                <span>
                  Temporary chat: Vero won&apos;t use or suggest memories here, it won&apos;t appear in your chat
                  list or search, and it&apos;s erased
                  {active?.expires_at ? ` on ${new Date(active.expires_at).toLocaleString()}` : " a day after it starts"}.
                </span>
              </p>
            )}
            {active?.forked_from && (
              <p
                data-testid="forked-banner"
                className="glass flex items-center gap-2 rounded-2xl px-3 py-2 text-sm text-zinc-300"
              >
                <IconBranch className="h-4 w-4 shrink-0 text-sky-300" />
                <span>
                  Branched from{" "}
                  {active.forked_from_title ? (
                    <button
                      type="button"
                      onClick={() => void openChat(active.forked_from!)}
                      className="font-medium text-sky-200 underline underline-offset-2 hover:text-white"
                    >
                      {active.forked_from_title}
                    </button>
                  ) : (
                    "a chat that has since been deleted"
                  )}
                  . Changes here don&apos;t affect it.
                </span>
              </p>
            )}
            {empty && (
              <div className="vero-rise flex flex-col items-center text-center">
                <Orb state={sending ? "thinking" : "idle"} className="h-36 w-36 sm:h-52 sm:w-52" />
                <p className="mt-1 text-xl font-medium text-zinc-400 sm:text-2xl">
                  {greeting()}, <span className="vero-gradient-text">{user.username}</span>
                </p>
                <h1 className="mt-1 text-3xl font-semibold tracking-tight text-white sm:text-4xl">How can I help today?</h1>
                <p className="mt-3 max-w-md text-sm text-zinc-400">
                  Ask anything, drop in a file, or start from an idea below. Vero asks before it acts for you.
                </p>
              </div>
            )}
            {messages.map((m) => (
              <Fragment key={m.id}>
              <article data-role={m.role} data-status={m.status} className="vero-rise group/msg flex flex-col">
                <h3 className="sr-only">{m.role === "user" ? "You said" : "Vero said"}</h3>
                {m.role === "user" ? (
                  <div className={`ml-auto flex flex-col items-end gap-1.5 ${editing?.id === m.id ? "w-full" : "max-w-[85%]"}`}>
                    {(m.attachments ?? []).length > 0 && (
                      <ul aria-label="Attached files" className="flex flex-wrap justify-end gap-1.5">
                        {(m.attachments ?? []).map((a) => (
                          <li key={a.id}>
                            {a.kind === "image" ? (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img
                                src={fileUrl(a.id)}
                                alt={a.name}
                                className="h-20 max-w-40 rounded-2xl border border-white/10 object-cover"
                              />
                            ) : (
                              <span className="glass inline-flex items-center gap-1.5 rounded-xl px-2.5 py-1 text-xs text-zinc-200">
                                <IconFile className="h-3.5 w-3.5 text-sky-300" />
                                {a.name}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                    {editing?.id === m.id ? (
                      <form
                        aria-label="Edit message"
                        className="w-full"
                        onSubmit={(e) => {
                          e.preventDefault();
                          void saveEdit(m, editing.text);
                        }}
                      >
                        <textarea
                          aria-label="Edited message"
                          value={editing.text}
                          autoFocus
                          rows={3}
                          onChange={(e) => setEditing({ id: m.id, text: e.target.value })}
                          onKeyDown={(e) => {
                            if (e.key === "Escape") setEditing(null);
                            else if (isSendKey(e)) {
                              e.preventDefault();
                              void saveEdit(m, editing.text);
                            }
                          }}
                          className="vero-composer block max-h-72 w-full resize-y rounded-2xl p-3 text-[15px] text-zinc-100 outline-none"
                        />
                        <div className="mt-2 flex items-center justify-end gap-2">
                          <span className="mr-auto hidden text-[11px] text-zinc-500 sm:inline">Your original stays as an earlier version.</span>
                          <button type="button" onClick={() => setEditing(null)} className="vero-chip whitespace-nowrap rounded-full px-3 py-1.5 text-sm">
                            Cancel
                          </button>
                          <button
                            type="submit"
                            disabled={!editing.text.trim() || sending}
                            className="vero-primary whitespace-nowrap rounded-full px-4 py-1.5 text-sm font-medium"
                          >
                            Save and send
                          </button>
                        </div>
                      </form>
                    ) : (
                      <div className="bubble-user whitespace-pre-wrap rounded-3xl rounded-br-md px-4 py-2.5 text-white">
                        {m.content}
                      </div>
                    )}
                    <div className="flex items-center gap-0.5 pr-1 text-xs text-zinc-500">
                      <Versions m={m} onPick={(id) => void showVersion(id)} disabled={sending} />
                      {m.id > 0 && !sending && editing?.id !== m.id && (
                        <button
                          type="button"
                          onClick={() => setEditing({ id: m.id, text: m.content })}
                          title="Edit and send again as a new version"
                          className={ACT}
                        >
                          <IconPencil className="h-3.5 w-3.5" />
                          Edit
                        </button>
                      )}
                      <span className="pl-1 text-[11px]">{clock(m.created_at)}</span>
                    </div>
                  </div>
                ) : (
                  <div className="flex max-w-full gap-3">
                    <span
                      aria-hidden="true"
                      className="orb-mini mt-1 h-8 w-8 shrink-0"
                      data-live={m.status === "streaming"}
                    />
                    <div className="min-w-0 flex-1">
                      <ToolSteps steps={m.tool_steps ?? []} live={m.status === "streaming"} defaultOpen={stepsOpen} />
                      <ArtifactLinks steps={m.tool_steps ?? []} artifacts={artifacts} onOpen={setOpenArtifact} />
                      {m.status === "streaming" &&
                        approvals.map((p) => (
                          <ApprovalCard
                            key={p.approval_id}
                            approval={p}
                            onDecide={(d, r) => decideApproval(p, d, r)}
                            onTrust={
                              p.tool === "python_run"
                                ? async () => {
                                    await setTrustCode(true);
                                    await decideApproval(p, "allow", false);
                                  }
                                : undefined
                            }
                          />
                        ))}
                      {m.reasoning && <ReasoningSummary text={m.reasoning} />}
                      {m.content ? (
                        <div id={`reply-${m.id}`} className="bubble-vero rounded-3xl rounded-tl-md px-4 py-3 text-zinc-100">
                          <Markdown text={m.content} />
                          {m.checking && (
                            <div className="mt-2">
                              <ThinkingIndicator label="Checking the answer" />
                            </div>
                          )}
                        </div>
                      ) : m.status === "streaming" && approvals.length === 0 ? (
                        <ThinkingIndicator
                          label={
                            compacting
                              ? "Summarising earlier messages"
                              : (m.tool_steps ?? []).some((s) => s.status === "running")
                                ? "Working"
                                : "Thinking"
                          }
                        />
                      ) : null}
                      {(m.sources ?? []).length > 0 && (
                        <div className="mt-2">
                          <div className="mb-1 text-xs font-medium text-zinc-500">Sources</div>
                          <ul aria-label="Sources" className="flex flex-wrap gap-1.5">
                            {(m.sources ?? []).map((src) => (
                              <li key={src.chunk_id}>
                                <button
                                  type="button"
                                  onClick={() => void openPassage(src.chunk_id)}
                                  className="vero-chip min-h-7 rounded-full px-2.5 py-0.5 text-xs text-zinc-200"
                                >
                                  [S{src.n}] {src.document_name}
                                  {src.page ? ` · p. ${src.page}` : ""}
                                </button>
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                      {m.check && <CheckBadge check={m.check} />}
                      <div className="mt-1 flex flex-wrap items-center gap-x-1.5 text-xs text-zinc-500">
                        {m.content && m.status !== "streaming" && <CopyButton text={m.content} />}
                        {m.status === "complete" && (m.tool_steps ?? []).some((s) => s.name === "research_report") && (
                          <ReportExport id={m.id} text={m.content} />
                        )}
                        {m.status !== "streaming" && m.id > 0 && !sending && (
                          <>
                            <button
                              type="button"
                              onClick={() => void retryReply(m)}
                              title="Answer again with the model selected above. The current reply stays as a version."
                              className={ACT}
                            >
                              <IconRefresh className="h-3.5 w-3.5" />
                              Retry
                            </button>
                            <button
                              type="button"
                              onClick={() => void branchFrom(m)}
                              title="Continue from this reply in a new, separate chat"
                              className={ACT}
                            >
                              <IconBranch className="h-3.5 w-3.5" />
                              Branch
                            </button>
                          </>
                        )}
                        <Versions m={m} onPick={(id) => void showVersion(id)} disabled={sending} />
                        <span>{modelLabel(m.model)}</span>
                        {m.route ? (
                          <span title={`Auto mode chose this: ${m.route.replace(/^auto: /, "")}`}>
                            · Auto: {MODES.find((x) => x.id === m.mode)?.label}
                          </span>
                        ) : (
                          m.mode && m.mode !== "think" && <span>· {MODES.find((x) => x.id === m.mode)?.label}</span>
                        )}
                        {m.cost_usd ? <span>· {money(m.cost_usd)}</span> : null}
                        {m.status !== "streaming" && clock(m.created_at) && <span>· {clock(m.created_at)}</span>}
                        {m.status === "stopped" && <span className="text-amber-300/80">· stopped</span>}
                        {m.status === "error" && <span className="text-red-300">· failed</span>}
                      </div>
                    </div>
                  </div>
                )}
              </article>
              {active?.summary && active.summary_upto_id === m.id && (
                <details data-testid="summary-divider" className="group/sum rounded-2xl border border-dashed border-violet-400/30 bg-violet-500/5 px-4 py-2 text-sm">
                  <summary className="flex cursor-pointer list-none items-center gap-2 text-violet-200">
                    <IconLayers className="h-4 w-4 shrink-0" />
                    <span className="flex-1">
                      Earlier messages summarised. Vero now works from a summary of everything above.
                    </span>
                    <span className="text-xs text-violet-300/80 group-open/sum:hidden">Show summary</span>
                    <span className="hidden text-xs text-violet-300/80 group-open/sum:inline">Hide</span>
                  </summary>
                  <p className="mt-2 whitespace-pre-wrap text-zinc-300">{active.summary}</p>
                </details>
              )}
              </Fragment>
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
          {!following && !empty && (
            <button
              type="button"
              onClick={() => {
                setFollowing(true);
                bottomRef.current?.scrollIntoView({ block: "end", behavior: "smooth" });
              }}
              className="glass sticky bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full px-3.5 py-1.5 text-sm text-zinc-100 shadow-lg"
            >
              <IconArrowDown className="h-4 w-4" />
              Jump to latest
            </button>
          )}
        </section>
        {/* One polite live region: announces state changes, never the streaming text itself. */}
        <div role="status" aria-live="polite" className="sr-only">
          {announce}
        </div>

        {notice && (
          <div className="mx-auto w-full max-w-3xl px-3">
            <p
              role="status"
              data-testid="notice"
              className="flex items-start gap-2 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-100"
            >
              <span className="flex-1">{notice}</span>
              <button type="button" aria-label="Dismiss" onClick={() => setNotice(null)} className="px-1 text-amber-200/80 hover:text-white">
                ✕
              </button>
            </p>
          </div>
        )}
        {error && (
          <div className="mx-auto w-full max-w-3xl px-3">
            <p role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
              {error}
            </p>
          </div>
        )}

        <form
          onSubmit={send}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
          className={`mx-auto w-full max-w-3xl px-3 pt-2 ${empty ? "pb-3" : "pb-[max(0.75rem,env(safe-area-inset-bottom))]"}`}
        >
          {speaking && (
            <div role="status" className="mb-2 flex items-center gap-2 rounded-xl border border-cyan-400/30 bg-cyan-500/10 px-3 py-1.5 text-xs text-cyan-100" data-testid="speaking">
              <span className="loader-dots" aria-hidden="true" />
              <span className="flex-1">Vero is speaking.{voice?.stt ? " Start talking or tap Stop to interrupt." : ""}</span>
              <button type="button" onClick={stopSpeaking} className="rounded-lg px-2 py-0.5 font-medium hover:bg-white/10">
                Stop speaking
              </button>
            </div>
          )}
          {askArtifact && (
            <div className="mb-2 flex items-center gap-2 rounded-xl border border-violet-400/30 bg-violet-500/10 px-3 py-1.5 text-xs text-violet-100" data-testid="ask-artifact">
              <IconFile className="h-3.5 w-3.5" />
              <span className="flex-1 truncate">About: {askArtifact.title}</span>
              <button type="button" aria-label="Remove the artifact from this message" onClick={() => setAskArtifact(null)} className="px-1 text-violet-200 hover:text-white">
                ✕
              </button>
            </div>
          )}
          {chats.find((c) => c.id === activeId)?.trust_code && (
            <div
              role="status"
              className="mb-2 flex items-center gap-2 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-100"
            >
              <span className="flex-1">Code runs without asking in this chat (in the sandbox, no internet).</span>
              <button type="button" className="underline" onClick={() => void setTrustCode(false)}>
                Stop trusting
              </button>
            </div>
          )}
          {(pending.length > 0 || uploading > 0) && (
            <ul aria-label="Files to send" className="mb-2 flex flex-wrap gap-2">
              {pending.map((d) => (
                <li
                  key={d.id}
                  data-testid="pending-file"
                  data-status={d.status}
                  className="glass flex items-center gap-2 rounded-xl px-2.5 py-1 text-xs text-zinc-200"
                >
                  <IconFile className="h-3.5 w-3.5 shrink-0 text-sky-300" />
                  <span className="max-w-40 truncate">{d.name}</span>
                  <DocStatus doc={d} />
                  <button
                    type="button"
                    aria-label={`Remove ${d.name}`}
                    onClick={() => void removePending(d)}
                    className="min-h-6 min-w-6 rounded-md text-zinc-400 hover:bg-white/10 hover:text-white"
                  >
                    ✕
                  </button>
                </li>
              ))}
              {uploading > 0 && (
                <li className="flex items-center gap-2 text-xs text-zinc-400">
                  <span className="loader-ring" aria-hidden="true" />
                  Uploading…
                </li>
              )}
            </ul>
          )}
          <div
            className={`vero-composer relative rounded-[1.6rem] p-2 ${dragOver ? "border-violet-400! ring-4 ring-violet-500/25" : ""}`}
          >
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
            {slashOptions.length > 0 && (
              <ul
                id="slash-skills"
                role="listbox"
                aria-label="Skills"
                className="mb-1 max-h-60 overflow-y-auto rounded-2xl border border-white/10 bg-[#0b1024]/95 p-1 shadow-xl"
              >
                {slashOptions.map((s, i) => (
                  <li
                    key={s.name}
                    id={`slash-skill-${s.name}`}
                    role="option"
                    aria-selected={i === slashActive}
                    onMouseDown={(e) => {
                      e.preventDefault(); // keep focus in the message box
                      pickSkill(s);
                    }}
                    onMouseEnter={() => setSlashIndex(i)}
                    className={`cursor-pointer rounded-xl px-3 py-2 text-sm ${
                      i === slashActive ? "bg-white/10 text-white" : "text-zinc-300"
                    }`}
                  >
                    <code className="font-medium">/{s.name}</code>
                    <span className="ml-2 text-zinc-400">{s.description}</span>
                  </li>
                ))}
              </ul>
            )}
            <textarea
              ref={composerRef}
              aria-label="Message"
              aria-keyshortcuts="/"
              role="combobox"
              aria-autocomplete="list"
              aria-expanded={slashOptions.length > 0}
              aria-controls={slashOptions.length > 0 ? "slash-skills" : undefined}
              aria-activedescendant={
                slashOptions.length > 0 ? `slash-skill-${slashOptions[slashActive].name}` : undefined
              }
              rows={1}
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                setSlashIndex(0);
              }}
              onKeyDown={onKeyDown}
              onPaste={(e) => {
                // Pasted screenshots and copied files are attached; pasted text stays text.
                const files = Array.from(e.clipboardData.files);
                if (!files.length) return;
                e.preventDefault();
                void attachFiles(files.map(namePasted));
              }}
              placeholder={dragOver ? "Drop files to attach them" : researchOn ? "What should Vero research?" : "Ask Vero anything…"}
              className="block max-h-48 min-h-11 w-full resize-none bg-transparent px-3 pb-1 pt-2.5 text-[15px] text-zinc-100 outline-none placeholder:text-zinc-500"
            />
            <div className="flex items-center gap-1.5 px-1">
              <button
                type="button"
                aria-label="Attach files"
                title="Attach files or images"
                onClick={() => fileRef.current?.click()}
                className="vero-chip inline-flex h-9 items-center gap-1.5 rounded-full px-3 text-sm text-zinc-300"
              >
                <IconClip className="h-4 w-4" />
                <span className="hidden sm:inline">Attach</span>
              </button>
              {!activeId && empty && (
                <button
                  type="button"
                  aria-pressed={temporary}
                  onClick={() => setTemporary((t) => !t)}
                  aria-label="Temporary chat"
                  title="A chat that doesn't use memory, isn't kept in your history and is erased after a day"
                  className="vero-chip inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-sm text-zinc-300"
                >
                  <IconGhost className="h-4 w-4" />
                  <span className={voice?.stt || research?.available ? "hidden sm:inline" : ""}>Temporary chat</span>
                </button>
              )}
              {!activeId && empty && privateModel && (
                <button
                  type="button"
                  aria-pressed={privateNew}
                  onClick={() => togglePrivate()}
                  aria-label="Private chat"
                  title={`Answered only by ${modelLabel(privateModel)} on your server: no cloud model, web, tools, connections or memory`}
                  className="vero-chip inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-sm text-zinc-300"
                >
                  <IconShield className="h-4 w-4" />
                  <span className="hidden sm:inline">Private</span>
                </button>
              )}
              <select
                aria-label="Thinking mode"
                value={chatMode}
                disabled={sending}
                onChange={(e) => void changeMode(e.target.value as ThinkingMode)}
                title={MODES.find((x) => x.id === chatMode)?.hint}
                className="vero-chip h-9 rounded-full bg-transparent px-3 text-sm text-zinc-300"
              >
                {MODES.map((x) => (
                  <option key={x.id} value={x.id} className="bg-zinc-900">
                    {x.label}
                  </option>
                ))}
              </select>
              {research?.available && !isPrivate && (
                <button
                  type="button"
                  aria-pressed={researchOn}
                  onClick={() => setResearchOn((r) => !r)}
                  aria-label="Research"
                  title={`Deep Research: Vero splits your question into up to ${research.max_questions} parts, reads up to ${research.max_sources} sources${research.web ? " on the web and" : ""} in your documents, checks the quotes, and writes a report with citations (saved to your notes). Costs up to $${research.max_budget_usd.toFixed(2)}.`}
                  className="vero-chip inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-sm text-zinc-300"
                >
                  <IconGlobe className="h-4 w-4" />
                  <span className="hidden sm:inline">Research</span>
                </button>
              )}
              <span className="flex-1" />
              {voice?.stt && !isPrivate && (
                <VoiceControls
                  status={voice}
                  conversationId={activeId}
                  disabled={sending}
                  speaking={speaking}
                  interruptible={speaking || sending}
                  onTranscript={(t) => void sendSpoken(t)}
                  onInterrupt={() => {
                    stopSpeaking();
                    abortRef.current?.abort();
                  }}
                  onError={(m) => setError(m)}
                />
              )}
              <span className="hidden text-[11px] text-zinc-500 md:inline">
                {enterToSend
                  ? "Enter to send · Shift+Enter for a new line"
                  : `${showCombo("Mod+Enter")} to send · Enter for a new line`}
              </span>
              {sending ? (
                <button
                  type="button"
                  onClick={() => abortRef.current?.abort()}
                  aria-label="Stop"
                  title="Stop (Esc)"
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-white/15 bg-white/5 text-zinc-100 transition hover:bg-white/10"
                >
                  <IconStop className="h-4 w-4" />
                </button>
              ) : (
                <button
                  type="submit"
                  aria-label="Send"
                  disabled={!input.trim() || !model || reading || uploading > 0}
                  title={
                    reading || uploading > 0
                      ? "Wait until your files are ready"
                      : `Send (${enterToSend ? "Enter" : showCombo("Mod+Enter")})`
                  }
                  className="vero-primary flex h-10 w-10 shrink-0 items-center justify-center rounded-full"
                >
                  <IconArrowUp className="h-5 w-5" />
                </button>
              )}
            </div>
          </div>
        </form>
        {empty && (
          <div className="mx-auto w-full max-w-3xl px-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
            <ul aria-label="Suggestions" className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {STARTERS.map((st) => (
                <li key={st.title}>
                  <button
                    type="button"
                    onClick={() => {
                      setInput(st.prompt);
                      composerRef.current?.focus();
                    }}
                    className="vero-card flex h-full w-full flex-col items-start gap-1 rounded-2xl p-3 text-left"
                  >
                    <span className="flex items-center gap-2 text-sm font-medium text-zinc-100">
                      <st.icon className={`h-4 w-4 shrink-0 ${st.tint}`} />
                      {st.title}
                    </span>
                    <span className="text-xs leading-snug text-zinc-400">{st.hint}</span>
                  </button>
                </li>
              ))}
            </ul>
            <p className="mt-3 text-center text-[11px] text-zinc-500">
              Vero can make mistakes. Check important facts, and look at what a tool will do before you approve it.
            </p>
          </div>
        )}
      </main>
      {openArtifact && activeId && (
        <ArtifactPanel
          key={openArtifact}
          artifacts={artifacts}
          openId={openArtifact}
          refresh={artifactRefresh}
          onOpen={setOpenArtifact}
          onClose={() => setOpenArtifact(null)}
          onAsk={(a) => {
            setAskArtifact(a);
            if (window.matchMedia("(max-width: 1023px)").matches) setOpenArtifact(null);
            composerRef.current?.focus();
          }}
          onChanged={() => void loadArtifacts(activeId)}
        />
      )}

      {presetsOpen && (
        <PresetsPanel
          presets={presets}
          models={models}
          onClose={() => setPresetsOpen(false)}
          onChanged={loadPresets}
        />
      )}
      {knowledgeOpen && <KnowledgePanel onClose={() => setKnowledgeOpen(false)} />}
      {skillsOpen && (
        <SkillsPanel
          onClose={() => {
            setSkillsOpen(false);
            void loadSkills();
          }}
          onChanged={() => void loadSkills()}
        />
      )}
      {memoryOpen && <MemoryPanel onClose={() => setMemoryOpen(false)} onChanged={() => void loadMemories()} />}
      {graphOpen && <GraphPanel onClose={() => setGraphOpen(false)} onChanged={() => void loadGraph()} />}
      {usageOpen && (
        <UsagePanel
          onClose={() => setUsageOpen(false)}
          onOpenChat={(id) => {
            setUsageOpen(false);
            void openChat(id).catch(() => setError("That chat isn't there any more."));
          }}
        />
      )}
      {watchersOpen && (
        <WatchersPanel
          onClose={() => {
            setWatchersOpen(false);
            void loadWatchNews();
          }}
          onChanged={() => {
            void loadWatchNews();
            refreshNotifications();
          }}
        />
      )}
      {tasksOpen && (
        <TasksPanel
          onClose={() => {
            setTasksOpen(false);
            void loadActions();
            void loadChats();
          }}
          onChanged={() => {
            void loadActions();
            refreshNotifications();
          }}
          onOpenChat={(id) => void openChat(id)}
        />
      )}
      {passage && (
        <div
          className="vero-backdrop fixed inset-0 z-50 flex items-end justify-center sm:items-center"
          role="dialog"
          aria-label="Source passage"
        >
          <div className="vero-sheet max-h-[85%] w-full max-w-xl overflow-y-auto rounded-t-3xl p-5 sm:rounded-3xl">
            <div className="mb-3 flex items-start justify-between gap-2">
              <h2 className="font-semibold">
                {passage.document_name}
                {passage.page ? <span className="font-normal text-zinc-500"> · page {passage.page}</span> : null}
              </h2>
              <button
                onClick={() => setPassage(null)}
                aria-label="Close passage"
                className="rounded-lg px-2 text-zinc-400 hover:bg-white/10 hover:text-white"
              >
                ✕
              </button>
            </div>
            <p className="whitespace-pre-wrap text-sm leading-relaxed text-zinc-200">{passage.text}</p>
          </div>
        </div>
      )}
      {shareOpen && active && (
        <ShareDialog chatId={active.id} title={active.title} onClose={() => setShareOpen(false)} />
      )}
      {helpOpen && (
        <div className="vero-backdrop fixed inset-0 z-50 flex items-end justify-center sm:items-center" role="dialog" aria-label="Keyboard shortcuts">
          <div className="vero-sheet w-full max-w-sm space-y-3 rounded-t-3xl p-5 sm:rounded-3xl">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">Keyboard shortcuts</h2>
              <button onClick={() => setHelpOpen(false)} aria-label="Close shortcuts" className="rounded-lg px-2 text-zinc-400 hover:bg-white/10 hover:text-white">
                ✕
              </button>
            </div>
            <ul className="space-y-1.5 text-sm">
              {(prefs.prefs?.shortcut_actions ?? []).map((a) => (
                <li key={a.action} className="flex items-center justify-between gap-3">
                  <span>{a.label}</span>
                  <kbd className="rounded-md border border-white/15 bg-white/5 px-2 py-0.5 font-mono text-xs">
                    {showCombo(shortcutKeys[a.action] ?? "")}
                  </kbd>
                </li>
              ))}
              <li className="flex items-center justify-between gap-3">
                <span>Send the message</span>
                <kbd className="rounded-md border border-white/15 bg-white/5 px-2 py-0.5 font-mono text-xs">
                  {enterToSend ? "Enter" : showCombo("Mod+Enter")}
                </kbd>
              </li>
              <li className="flex items-center justify-between gap-3">
                <span>Stop Vero while it answers</span>
                <kbd className="rounded-md border border-white/15 bg-white/5 px-2 py-0.5 font-mono text-xs">Esc</kbd>
              </li>
            </ul>
            <p className="text-xs text-zinc-500">Change them in Settings, Keyboard.</p>
          </div>
        </div>
      )}
      {settingsOpen && (
        <SettingsPanel user={user} onClose={() => setSettingsOpen(false)} onAccountDeleted={onAccountDeleted} />
      )}
    </div>
  );
}

/** Under a reply: a button for each artifact Vero made or changed in it. */
function ArtifactLinks({ steps, artifacts, onOpen }: { steps: { name: string; status: string; output?: string | null }[]; artifacts: Artifact[]; onOpen: (id: string) => void }) {
  const ids = [
    ...new Set(
      steps
        .filter((s) => s.status === "done" && (s.name === "artifact_create" || s.name === "artifact_update"))
        .map((s) => (typeof s.output === "string" ? ARTIFACT_REF.exec(s.output)?.[1] : undefined))
        .filter((x): x is string => !!x),
    ),
  ];
  const shown = ids.map((id) => artifacts.find((a) => a.id === id)).filter((a): a is Artifact => !!a);
  if (!shown.length) return null;
  return (
    <div className="mb-2 flex flex-wrap gap-2">
      {shown.map((a) => (
        <button key={a.id} type="button" onClick={() => onOpen(a.id)} className="vero-card flex items-center gap-2 rounded-xl px-3 py-2 text-left text-sm text-zinc-100" data-testid="artifact-link">
          <IconFile className="h-4 w-4 text-violet-300" />
          <span className="truncate">{a.title}</span>
          <span className="text-xs text-zinc-500">Open</span>
        </button>
      ))}
    </div>
  );
}
