from __future__ import annotations

import os

import uvicorn


def main() -> None:
    """Run the API server (used by `nova` script and the Docker image)."""
    uvicorn.run(
        "nova.main:create_app",
        factory=True,
        host=os.environ.get("NOVA_HOST", "127.0.0.1"),
        port=int(os.environ.get("NOVA_PORT", "8000")),
        proxy_headers=False,
        server_header=False,
    )
