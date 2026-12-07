"use client";

import { useRef, useState, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

// Raw HTML in model output is never rendered (react-markdown escapes it by default),
// and unsafe URL schemes (javascript:, data:) are stripped by its urlTransform.
function CodeBlock({ children }: { children?: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);
  async function copy() {
    const text = ref.current?.innerText ?? "";
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable (e.g. plain http on a LAN) */
    }
  }
  return (
    <div className="group/code relative">
      {/* tabIndex: a scrollable region must be reachable by keyboard */}
      <pre ref={ref} tabIndex={0}>
        {children}
      </pre>
      <button
        type="button"
        onClick={() => void copy()}
        className="absolute right-2 top-2 min-h-6 rounded border border-zinc-300 bg-white/90 px-2 text-xs text-zinc-600 opacity-100 focus:opacity-100 dark:border-zinc-700 dark:bg-zinc-900/90 dark:text-zinc-300 md:opacity-0 md:group-hover/code:opacity-100"
      >
        {copied ? "Copied" : "Copy code"}
      </button>
    </div>
  );
}

const components: Components = {
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow">
      {children}
    </a>
  ),
  // Never auto-load remote images from model output: an injected image URL can
  // leak conversation data. Show it as a link the user chooses to open.
  img: ({ src, alt }) =>
    typeof src === "string" ? (
      <a href={src} target="_blank" rel="noopener noreferrer nofollow">
        [image: {alt || src}]
      </a>
    ) : null,
};

export default function Markdown({ text }: { text: string }) {
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[[rehypeHighlight, { detect: true, ignoreMissing: true }]]}
        components={components}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
