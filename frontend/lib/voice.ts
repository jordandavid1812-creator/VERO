// Voice mode in the browser: record (PCM -> 16 kHz WAV), detect speech by its energy,
// cut replies into sentences, and speak them one after another so the first sentence plays
// while the rest is still being written. Nothing here keeps audio: recordings live in memory
// until they are sent for transcription.

const TARGET_RATE = 16_000;

/** Little-endian 16-bit mono WAV. */
export function encodeWav(samples: Float32Array, rate = TARGET_RATE): Blob {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buf);
  const str = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  str(0, "RIFF");
  v.setUint32(4, 36 + samples.length * 2, true);
  str(8, "WAVE");
  str(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  str(36, "data");
  v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

function downsample(input: Float32Array, from: number): Float32Array {
  if (from === TARGET_RATE) return input;
  const ratio = from / TARGET_RATE;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}

export function rms(frame: Float32Array): number {
  let s = 0;
  for (let i = 0; i < frame.length; i++) s += frame[i] * frame[i];
  return Math.sqrt(s / Math.max(1, frame.length));
}

/**
 * Energy-based voice activity detection with an adaptive noise floor: speech starts when the
 * level stays well above the room's background for a short while, and ends after a pause.
 */
export class Vad {
  noise = 0.005;
  speaking = false;
  private above = 0;
  private below = 0;
  constructor(
    private readonly startMs = 120,
    private readonly endMs = 900,
    public sensitivity = 3.0,
  ) {}
  /** Feed one frame; returns "start", "end" or null. */
  push(level: number, frameMs: number): "start" | "end" | null {
    const threshold = Math.max(0.012, this.noise * this.sensitivity);
    if (!this.speaking) this.noise = this.noise * 0.97 + Math.min(level, 0.05) * 0.03; // learn the room
    if (level > threshold) {
      this.above += frameMs;
      this.below = 0;
      if (!this.speaking && this.above >= this.startMs) {
        this.speaking = true;
        return "start";
      }
    } else {
      this.above = 0;
      if (this.speaking) {
        this.below += frameMs;
        if (this.below >= this.endMs) {
          this.speaking = false;
          this.below = 0;
          return "end";
        }
      }
    }
    return null;
  }
}

type RecorderEvents = {
  onLevel?: (level: number) => void;
  onSpeech?: (e: "start" | "end") => void;
};

/** Microphone capture as raw PCM. Opened only from a user action (see VoiceControls). */
export class PcmRecorder {
  private ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private node: ScriptProcessorNode | null = null;
  private chunks: Float32Array[] = [];
  private preroll: Float32Array[] = [];
  private recording = false;
  readonly vad = new Vad();
  rate = 48_000;

  constructor(private readonly events: RecorderEvents = {}) {}

  async open(): Promise<void> {
    if (this.stream) return;
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    this.ctx = new AudioContext();
    await this.ctx.resume();
    this.rate = this.ctx.sampleRate;
    const src = this.ctx.createMediaStreamSource(this.stream);
    // ScriptProcessor (not an AudioWorklet): a worklet module would need a script URL the
    // app's strict CSP doesn't allow. 4096 frames is ~85 ms at 48 kHz.
    this.node = this.ctx.createScriptProcessor(4096, 1, 1);
    this.node.onaudioprocess = (e) => {
      const frame = new Float32Array(e.inputBuffer.getChannelData(0));
      const level = rms(frame);
      this.events.onLevel?.(level);
      const ms = (frame.length / this.rate) * 1000;
      const ev = this.vad.push(level, ms);
      if (this.recording) this.chunks.push(frame);
      else {
        this.preroll.push(frame);
        if (this.preroll.length > 4) this.preroll.shift(); // ~350 ms kept before speech starts
      }
      if (ev) this.events.onSpeech?.(ev);
    };
    src.connect(this.node);
    this.node.connect(this.ctx.destination); // required for onaudioprocess to run; outputs silence
  }

  get isOpen(): boolean {
    return this.stream !== null;
  }

  start(withPreroll = false): void {
    this.chunks = withPreroll ? [...this.preroll] : [];
    this.recording = true;
  }

  get seconds(): number {
    return this.chunks.reduce((n, c) => n + c.length, 0) / this.rate;
  }

  /** The recording so far (for a live transcript), without stopping. */
  snapshot(): Blob {
    return this.wav(this.chunks);
  }

  stop(): Blob {
    this.recording = false;
    const out = this.wav(this.chunks);
    this.chunks = [];
    return out;
  }

  private wav(chunks: Float32Array[]): Blob {
    const total = chunks.reduce((n, c) => n + c.length, 0);
    const all = new Float32Array(total);
    let o = 0;
    for (const c of chunks) {
      all.set(c, o);
      o += c.length;
    }
    return encodeWav(downsample(all, this.rate));
  }

  /** Turns the microphone off completely (the browser's recording indicator goes away). */
  close(): void {
    this.recording = false;
    this.chunks = [];
    this.preroll = [];
    this.node?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    void this.ctx?.close();
    this.node = null;
    this.stream = null;
    this.ctx = null;
  }
}

/** Markdown to something worth saying: no code, links read as their text, no symbols. */
export function toSpeakable(md: string): string {
  return md
    .replace(/```[\s\S]*?(```|$)/g, " ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, "")
    .replace(/[*_~#|]+/g, "")
    .replace(/\s+/g, " ");
}

/** Collects streamed text and hands out whole sentences as soon as they end. */
export class SentenceChunker {
  private buf = "";
  private inCode = false;
  push(text: string): string[] {
    this.buf += text;
    const out: string[] = [];
    for (;;) {
      // Don't cut inside a code block: wait for it to close (it's skipped when spoken).
      const fences = (this.buf.match(/```/g) ?? []).length;
      this.inCode = fences % 2 === 1;
      if (this.inCode) break;
      const m = /[\s\S]*?(?:[.!?](?=\s)|\n\n)/.exec(this.buf);
      const cut = m ? m[0].length : this.buf.length > 240 ? this.softCut() : 0;
      if (!cut) break;
      const piece = toSpeakable(this.buf.slice(0, cut)).trim();
      this.buf = this.buf.slice(cut);
      if (piece) out.push(piece);
    }
    return out;
  }
  private softCut(): number {
    const i = this.buf.lastIndexOf(", ", 220);
    return i > 40 ? i + 1 : this.buf.lastIndexOf(" ", 240) + 1 || 240;
  }
  flush(): string[] {
    const piece = toSpeakable(this.buf).trim();
    this.buf = "";
    return piece ? [piece] : [];
  }
}

type SpeakerMode = "server" | "browser";

/**
 * Speaks sentences in order. Server mode fetches each sentence's audio (the next one is
 * fetched while the current one plays) and plays it with Web Audio; browser mode uses
 * speechSynthesis with on-device voices only. stop() empties the queue at once.
 */
export class Speaker {
  private queue: string[] = [];
  private ctx: AudioContext | null = null;
  private source: AudioBufferSourceNode | null = null;
  private pending: Map<string, Promise<AudioBuffer | null>> = new Map();
  private ctrl = new AbortController();
  private playing = false;
  private generation = 0;

  constructor(
    private readonly mode: SpeakerMode,
    private readonly fetchAudio: (text: string, signal: AbortSignal) => Promise<ArrayBuffer>,
    private readonly onSpeaking: (on: boolean) => void,
  ) {}

  /** Call from a click or key press: browsers only allow sound after one. */
  unlock(): void {
    if (this.mode !== "server") return;
    this.ctx ??= new AudioContext();
    void this.ctx.resume();
  }

  say(sentences: string[]): void {
    if (!sentences.length) return;
    this.queue.push(...sentences);
    if (this.mode === "server") this.prefetch();
    if (!this.playing) void this.next();
  }

  get active(): boolean {
    return this.playing || this.queue.length > 0;
  }

  stop(): void {
    this.generation++;
    this.queue = [];
    this.pending.clear();
    this.ctrl.abort();
    this.ctrl = new AbortController();
    try {
      this.source?.stop();
    } catch {
      /* already stopped */
    }
    this.source = null;
    if (this.mode === "browser" && typeof speechSynthesis !== "undefined") speechSynthesis.cancel();
    if (this.playing) {
      this.playing = false;
      this.onSpeaking(false);
    }
  }

  private prefetch(): void {
    for (const s of this.queue.slice(0, 2)) {
      if (this.pending.has(s)) continue;
      const signal = this.ctrl.signal;
      this.pending.set(
        s,
        this.fetchAudio(s, signal)
          .then((buf) => {
            this.ctx ??= new AudioContext();
            return this.ctx.decodeAudioData(buf);
          })
          .catch(() => null),
      );
    }
  }

  private async next(): Promise<void> {
    const gen = this.generation;
    const text = this.queue.shift();
    if (text === undefined) {
      if (this.playing) {
        this.playing = false;
        this.onSpeaking(false);
      }
      return;
    }
    if (!this.playing) {
      this.playing = true;
      this.onSpeaking(true);
    }
    if (this.mode === "browser") await this.speakBrowser(text);
    else {
      this.prefetch();
      const audio = await this.pending.get(text);
      this.pending.delete(text);
      if (gen !== this.generation) return;
      if (audio && this.ctx) await this.play(audio);
    }
    if (gen === this.generation) void this.next();
  }

  private play(buffer: AudioBuffer): Promise<void> {
    return new Promise((resolve) => {
      const ctx = this.ctx!;
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      src.connect(ctx.destination);
      src.onended = () => resolve();
      this.source = src;
      src.start();
    });
  }

  private speakBrowser(text: string): Promise<void> {
    return new Promise((resolve) => {
      if (typeof speechSynthesis === "undefined") return resolve();
      const voice = localVoice();
      if (!voice) return resolve();
      const u = new SpeechSynthesisUtterance(text);
      u.voice = voice;
      u.onend = () => resolve();
      u.onerror = () => resolve();
      speechSynthesis.speak(u);
    });
  }
}

/** An on-device voice in the page's language, or none (then Vero doesn't speak). Some
 * browsers' default voices are cloud voices that send the text to the vendor; those are
 * never used. */
export function localVoice(): SpeechSynthesisVoice | null {
  if (typeof speechSynthesis === "undefined") return null;
  const local = speechSynthesis.getVoices().filter((v) => v.localService);
  const lang = (navigator.language || "en").slice(0, 2).toLowerCase();
  return local.find((v) => v.default && v.lang.toLowerCase().startsWith(lang)) ?? local.find((v) => v.lang.toLowerCase().startsWith(lang)) ?? null;
}
