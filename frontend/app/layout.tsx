import type { Metadata, Viewport } from "next";
import { connection } from "next/server";
import { cookies } from "next/headers";
import "./globals.css";

// Kept in step with lib/prefs.tsx (a server file can't import the client module's values
// without pulling it into the server bundle). Anything else in the cookie is ignored.
const ACCENTS = new Set(["night", "ocean", "dusk", "ember"]);
const TEXT_SIZES = new Set(["small", "default", "large", "larger"]);
const MOTIONS = new Set(["system", "reduce", "full"]);

/** The look saved by the browser last time, so the page is drawn right on first paint. */
async function savedLook() {
  const raw = (await cookies()).get("vero_look")?.value ?? "";
  const [accent, text, motion] = raw.split(".");
  return {
    accent: ACCENTS.has(accent) ? accent : "night",
    text: TEXT_SIZES.has(text) ? text : "default",
    motion: MOTIONS.has(motion) ? motion : "system",
  };
}

export const metadata: Metadata = {
  title: "Vero",
  description: "Your self-hosted personal AI assistant",
  applicationName: "Vero",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  // Android: shrink the layout when the on-screen keyboard opens, so the composer stays visible.
  interactiveWidget: "resizes-content",
  themeColor: "#060814",
  colorScheme: "dark",
};

export default async function RootLayout({ children }: LayoutProps<"/">) {
  // Render per request so every page gets a fresh CSP nonce (see proxy.ts).
  await connection();
  const look = await savedLook();
  return (
    <html
      lang="en"
      className="dark h-full antialiased"
      data-accent={look.accent}
      data-text={look.text}
      data-motion={look.motion}
    >
      <body className="h-full">{children}</body>
    </html>
  );
}
