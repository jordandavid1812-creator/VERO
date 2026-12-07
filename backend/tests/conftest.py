from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from vero.config import Settings
from vero.main import create_app

BASE = "https://testserver"
SETUP_TOKEN = "test-setup-token"
OWNER = {"username": "owner", "password": "correct horse battery staple"}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        public_origin=BASE,
        cookie_secure=True,
        setup_token=SETUP_TOKEN,  # type: ignore[arg-type]
        enable_fake_provider=True,
        default_model="fake:echo",
        anthropic_api_key=None,
        enable_scheduler=False,  # tests drive tasks and watchers themselves
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


def with_csrf(client: TestClient) -> TestClient:
    token = client.get("/api/auth/csrf").json()["csrf_token"]
    client.headers["x-csrf-token"] = token
    return client


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=BASE) as c:
        yield with_csrf(c)


@pytest.fixture
def owner(client: TestClient) -> TestClient:
    r = client.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN})
    assert r.status_code == 201, r.text
    with_csrf(client)  # login rotates the CSRF cookie
    return client


def make_user(app: FastAPI, username: str, password: str = "another long password") -> None:
    from vero.models import User
    from vero.security.passwords import hash_password

    with app.state.db.session() as db:
        db.add(User(username=username, password_hash=hash_password(password), role="user"))
        db.commit()


def login(app: FastAPI, username: str, password: str = "another long password") -> TestClient:
    c = TestClient(app, base_url=BASE)
    with_csrf(c)
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return with_csrf(c)


def parse_sse(text: str) -> list[tuple[str, dict[str, object]]]:
    import json

    events = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev, data = "message", ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        events.append((ev, json.loads(data) if data else {}))
    return events
