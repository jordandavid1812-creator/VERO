import type { Metadata, Viewport } from "next";
import { connection } from "next/server";
import "./globals.css";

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
  return (
    <html lang="en" className="dark h-full antialiased">
      <body className="h-full">{children}</body>
    </html>
  );
}
