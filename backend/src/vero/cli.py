from __future__ import annotations

import os

import uvicorn


def main() -> None:
    """Run the API server (used by `vero` script and the Docker image)."""
    uvicorn.run(
        "vero.main:create_app",
        factory=True,
        host=os.environ.get("VERO_HOST", "127.0.0.1"),
        port=int(os.environ.get("VERO_PORT", "8000")),
        proxy_headers=False,
        server_header=False,
    )
