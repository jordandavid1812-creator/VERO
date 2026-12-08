"""A stand-in for a local model server (Ollama's OpenAI-compatible API), for the e2e tests.

Listens on 127.0.0.1 only. Streams "Local reply: <the last user message>" for chats and
returns a fixed title for plain completions. Standard library only.

    python -I tests/local_model_server.py 11439
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # quiet
        return

    def do_GET(self) -> None:
        body = json.dumps({"data": [{"id": "llama3"}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        size = int(self.headers.get("content-length") or 0)
        req = json.loads(self.rfile.read(size) or b"{}")
        last = ""
        for m in req.get("messages", []):
            if m.get("role") == "user":
                c = m.get("content")
                last = c if isinstance(c, str) else " ".join(p.get("text", "") for p in c)
        if not req.get("stream"):
            body = json.dumps({"choices": [{"message": {"content": "Local chat"}}]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for piece in ("Local reply: ", last[:500]):
            chunk = {"choices": [{"delta": {"content": piece}}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 11439
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
