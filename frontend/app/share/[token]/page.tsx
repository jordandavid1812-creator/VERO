import type { Metadata } from "next";
import SharedChatView from "@/components/SharedChatView";

// Never indexed, and the link's secret never leaves in a Referer header (the API sends
// the same rules with the chat itself).
export const metadata: Metadata = {
  title: "Shared chat · Vero",
  robots: { index: false, follow: false, nocache: true, noarchive: true, nosnippet: true },
  referrer: "no-referrer",
};

export default async function SharePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return <SharedChatView token={token} />;
}
