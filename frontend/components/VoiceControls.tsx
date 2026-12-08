"use client";

// Voice mode controls in the composer. The microphone opens only when the user presses the
// mic button or turns hands-free on, and closes as soon as they stop (the browser's
// recording indicator goes away). Push to talk: tap to start and tap to stop, or hold and
// release. Hands-free: speech is detected by its energy; talking while Vero speaks
// interrupts it.

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, voiceApi, type VoiceStatus } from "@/lib/api";
import { PcmRecorder } from "@/lib/voice";

type Props = {
  status: VoiceStatus;
  conversationId: string | null;
  disabled: boolean;
  speaking: boolean;
  /** Vero is speaking or still writing: speech from the user interrupts it. */
  interruptible: boolean;
  onTranscript: (text: string) => void;
  onInterrupt: () => void;
  onError: (message: string) => void;
};

const LIVE_EVERY_MS = 2500;

function MicIcon({ className = "h-5 w-5" }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={className}>
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
    </svg>
  );
}

export default function VoiceControls({ status, conversationId, disabled, speaking, interruptible, onTranscript, onInterrupt, onError }: Props) {
  const rec = useRef<PcmRecorder | null>(null);
  const [mode, setMode] = useState<"off" | "ptt" | "handsfree">("off");
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [live, setLive] = useState("");
  const [level, setLevel] = useState(0);
  const [interrupted, setInterrupted] = useState(false);
  const pressedAt = useRef(0);
  const liveBusy = useRef(false);
  const lastLive = useRef(0);
  const modeRef = useRef(mode);
  const interruptRef = useRef(interruptible);
  const handlers = useRef({ onTranscript, onInterrupt, onError });
  useEffect(() => {
    modeRef.current = mode;
    interruptRef.current = interruptible;
    handlers.current = { onTranscript, onInterrupt, onError };
  });
  useEffect(() => {
    // A higher bar while Vero talks, so its own voice from the speaker isn't taken as speech.
    if (rec.current) rec.current.vad.sensitivity = speaking ? 6 : 3;
  }, [speaking]);

  const finish = useCallback(async () => {
    const r = rec.current;
    if (!r) return;
    const seconds = r.seconds;
    const audio = r.stop();
    setRecording(false);
    setLive("");
    if (modeRef.current === "ptt") {
      r.close(); // push to talk: the microphone is off between turns
      rec.current = null;
      setMode("off");
    }
    if (seconds < 0.3) return;
    setTranscribing(true);
    try {
      const { text } = await voiceApi.transcribe(audio, { conversationId });
      if (text.trim()) handlers.current.onTranscript(text.trim());
      else handlers.current.onError("I didn't catch that. Try again a little closer to the microphone.");
    } catch (err) {
      handlers.current.onError(err instanceof ApiError ? err.message : "Transcription failed");
    } finally {
      setTranscribing(false);
    }
  }, [conversationId]);

  const open = useCallback(async (): Promise<PcmRecorder | null> => {
    if (rec.current) return rec.current;
    const r = new PcmRecorder({
      onLevel: (l) => {
        setLevel(l);
        const now = Date.now();
        // Live transcript of what has been said so far (never kept on the server).
        if (r.seconds > 1.2 && !liveBusy.current && now - lastLive.current > LIVE_EVERY_MS) {
          liveBusy.current = true;
          lastLive.current = now;
          voiceApi
            .transcribe(r.snapshot(), { partial: true })
            .then((t) => rec.current === r && setLive(t.text))
            .catch(() => undefined)
            .finally(() => (liveBusy.current = false));
        }
        if (r.seconds > status.max_seconds - 1) void finish();
      },
      onSpeech: (ev) => {
        if (modeRef.current !== "handsfree") return;
        if (ev === "start") {
          // Talking over Vero stops it.
          const cut = interruptRef.current;
          if (cut) handlers.current.onInterrupt();
          setInterrupted(cut);
          r.start(true);
          lastLive.current = Date.now();
          setRecording(true);
        } else void finish();
      },
    });
    try {
      await r.open();
    } catch {
      handlers.current.onError("The microphone isn't available. Check the browser's permission for this site.");
      return null;
    }
    rec.current = r;
    return r;
  }, [finish, status.max_seconds]);

  const close = useCallback(() => {
    rec.current?.close();
    rec.current = null;
    setRecording(false);
    setLive("");
    setLevel(0);
    setMode("off");
  }, []);

  useEffect(() => () => rec.current?.close(), []);

  async function begin() {
    if (disabled && !interruptible) return;
    const r = await open();
    if (!r) return;
    if (interruptRef.current) handlers.current.onInterrupt();
    setMode("ptt");
    r.start(false);
    lastLive.current = Date.now();
    setRecording(true);
  }

  async function toggleHandsFree() {
    if (mode === "handsfree") return close();
    const r = await open();
    if (!r) return;
    setMode("handsfree");
  }

  const bars = [0.02, 0.05, 0.1, 0.18];
  return (
    <>
      {(recording || transcribing || live || mode === "handsfree") && (
        <div role="status" aria-live="polite" data-testid="voice-live" className="absolute -top-12 left-3 right-3 z-10 flex items-center gap-2 rounded-xl border border-cyan-400/25 bg-[#0c1024]/95 px-3 py-2 text-xs text-zinc-200 shadow-lg backdrop-blur">
          <svg width="18" height="14" aria-hidden="true">
            {bars.map((b, i) => (
              <rect key={i} x={i * 5} y={level > b ? 0 : 9} width="3" height={level > b ? 14 : 5} rx="1.5" fill={level > b ? "#22d3ee" : "#475069"} />
            ))}
          </svg>
          <span className="min-w-0 flex-1 truncate" data-testid="voice-transcript">
            {transcribing ? "Turning your words into text…" : live ? live : recording ? (interrupted ? "You interrupted Vero. Listening…" : "Listening…") : "Hands-free is on. Just start talking."}
          </span>
          {mode === "handsfree" && (
            <button type="button" onClick={close} className="rounded-lg px-2 py-0.5 text-zinc-300 hover:bg-white/10">
              Turn off
            </button>
          )}
        </div>
      )}
      <button
        type="button"
        onClick={() => void toggleHandsFree()}
        aria-pressed={mode === "handsfree"}
        aria-label="Hands-free"
        title="Hands-free: talk without pressing anything. Speaking interrupts Vero."
        className="vero-chip inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 text-sm text-zinc-300"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" aria-hidden="true" className="h-4 w-4">
          <path d="M3 12h2M7 8v8M11 5v14M15 8v8M19 10v4M21 12h0" />
        </svg>
        <span className="hidden sm:inline">Hands-free</span>
      </button>
      <button
        type="button"
        aria-label={recording && mode === "ptt" ? "Stop recording and send" : "Talk to Vero"}
        aria-pressed={recording}
        title="Tap to talk, tap again to send. Or hold while you talk."
        disabled={transcribing || mode === "handsfree"}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          pressedAt.current = Date.now();
          if (recording && mode === "ptt") void finish();
          else void begin();
        }}
        onPointerUp={() => {
          // Held and released: send. A short tap keeps recording until the next tap.
          if (recording && mode === "ptt" && Date.now() - pressedAt.current > 500) void finish();
        }}
        onClick={(e) => {
          if (e.detail !== 0) return; // pointer presses are handled above; this is the keyboard
          if (recording && mode === "ptt") void finish();
          else void begin();
        }}
        className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full border transition disabled:opacity-40 ${
          recording ? "border-cyan-300/60 bg-cyan-400/20 text-cyan-100" : "border-white/10 bg-white/[0.04] text-zinc-300 hover:bg-white/10"
        }`}
      >
        <MicIcon />
      </button>
    </>
  );
}
