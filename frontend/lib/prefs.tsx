"use client";

// Layered settings in the browser (M7): one place that loads the effective settings,
// applies the appearance ones to the page, and lets any panel change them.

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api, type PrefItem, type Prefs, type WorkspacePref } from "./api";

// The values the page can take. layout.tsx accepts only these from the cookie.
export const ACCENTS = ["night", "ocean", "dusk", "ember"] as const;
export const TEXT_SIZES = ["small", "default", "large", "larger"] as const;
export const MOTIONS = ["system", "reduce", "full"] as const;
export const LOOK_COOKIE = "vero_look";
// The built-in keys (the same as the server's), used until your settings have loaded.
export const DEFAULT_SHORTCUTS: Record<string, string> = {
  new_chat: "Mod+Shift+O",
  search: "Mod+K",
  focus_composer: "/",
  copy_last: "Mod+Shift+C",
  help: "Mod+/",
};

type Ctx = {
  prefs: Prefs | null;
  error: string | null;
  get: <T>(key: string, fallback: T) => T;
  item: (key: string) => PrefItem | undefined;
  set: (key: string, value: unknown) => Promise<void>;
  reset: (key: string) => Promise<void>;
  setWorkspace: (key: string, body: Partial<WorkspacePref>) => Promise<void>;
  resetWorkspace: (key: string) => Promise<void>;
  reload: () => Promise<void>;
};

const PrefsContext = createContext<Ctx | null>(null);

/** Put the appearance settings on <html>, and keep them in a cookie so the next page
 * load is drawn in the right colours straight away (no flash of the default look). */
export function applyLook(accent: string, text: string, motion: string) {
  const el = document.documentElement;
  el.dataset.accent = accent;
  el.dataset.text = text;
  el.dataset.motion = motion;
  el.dataset.settings = "ready"; // your own settings (shortcut keys too) are in effect
  const secure = location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${LOOK_COOKIE}=${accent}.${text}.${motion}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
  window.dispatchEvent(new Event("vero-motion"));
}

/** Whether animation should be off: your setting first, then the device's. */
export function prefersStill(): boolean {
  const m = document.documentElement.dataset.motion;
  if (m === "reduce") return true;
  if (m === "full") return false;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function PrefsProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<Prefs | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Changes go to the server one at a time, so a slow answer to an earlier change can't
  // land after a later one and undo it on screen.
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const change = useCallback((send: () => Promise<Prefs>): Promise<void> => {
    const next = queue.current.catch(() => undefined).then(send).then(setPrefs);
    queue.current = next;
    return next;
  }, []);

  const reload = useCallback(async () => {
    try {
      setPrefs(await api.prefs());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load settings");
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);
  // The owner may lock or change a setting at any time: look again when the tab comes
  // back into view, and every two minutes while it is open. (The server applies their
  // change at once either way; this keeps what the screen shows in step.)
  useEffect(() => {
    const again = () => {
      if (document.visibilityState === "visible") void change(() => api.prefs()).catch(() => undefined);
    };
    document.addEventListener("visibilitychange", again);
    const timer = window.setInterval(again, 120_000);
    return () => {
      document.removeEventListener("visibilitychange", again);
      window.clearInterval(timer);
    };
  }, [change]);

  const item = useCallback((key: string) => prefs?.items.find((i) => i.key === key), [prefs]);
  const get = useCallback(
    <T,>(key: string, fallback: T): T => {
      const it = prefs?.items.find((i) => i.key === key);
      return it === undefined || it.value === null || it.value === undefined ? fallback : (it.value as T);
    },
    [prefs],
  );

  const accent = get("appearance.accent", "night");
  const text = get("appearance.text_size", "default");
  const motion = get("appearance.motion", "system");
  useEffect(() => {
    if (prefs) applyLook(accent, text, motion);
  }, [prefs, accent, text, motion]);

  const value = useMemo<Ctx>(
    () => ({
      prefs,
      error,
      get,
      item,
      reload,
      set: (key, v) => change(() => api.setPref(key, v)),
      reset: (key) => change(() => api.resetPref(key)),
      setWorkspace: (key, body) => change(() => api.setWorkspacePref(key, body)),
      resetWorkspace: (key) => change(() => api.resetWorkspacePref(key)),
    }),
    [prefs, error, get, item, reload, change],
  );
  return <PrefsContext.Provider value={value}>{children}</PrefsContext.Provider>;
}

export function usePrefs(): Ctx {
  const ctx = useContext(PrefsContext);
  if (!ctx) throw new Error("usePrefs needs a PrefsProvider");
  return ctx;
}

// -- shortcuts --------------------------------------------------------------------------
const CODE_KEYS: Record<string, string> = {
  Slash: "/",
  Period: ".",
  Comma: ",",
  Semicolon: ";",
  Quote: "'",
  BracketLeft: "[",
  BracketRight: "]",
  Backslash: "\\",
  Equal: "=",
  Minus: "-",
  Escape: "Escape",
  Enter: "Enter",
};

/** The combination a key press makes, in the same form the server checks
 * ("Mod+Shift+O"); null for keys that can't be part of one. Uses the physical key, so
 * Alt and Shift don't change what is matched. */
export function comboOf(e: KeyboardEvent): string | null {
  let key: string | undefined;
  if (/^Key[A-Z]$/.test(e.code)) key = e.code.slice(3);
  else if (/^Digit[0-9]$/.test(e.code)) key = e.code.slice(5);
  else if (/^F([1-9]|1[0-2])$/.test(e.code)) key = e.code;
  else key = CODE_KEYS[e.code];
  if (!key) return null;
  return `${e.ctrlKey || e.metaKey ? "Mod+" : ""}${e.altKey ? "Alt+" : ""}${e.shiftKey ? "Shift+" : ""}${key}`;
}

/** A combination as people read it on this device. */
export function showCombo(combo: string): string {
  if (!combo) return "Off";
  const mac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
  return combo.replace("Mod", mac ? "⌘" : "Ctrl").replace("Alt", mac ? "⌥" : "Alt");
}

export const SOURCE_LABEL: Record<string, string> = {
  default: "Default",
  server: "Server",
  workspace: "Workspace",
  you: "Yours",
};
