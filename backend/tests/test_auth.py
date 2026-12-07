from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import BASE, OWNER, SETUP_TOKEN, login, make_user, with_csrf
from vero.models import User


def test_fresh_instance_requires_setup(client: TestClient) -> None:
    r = client.get("/api/auth/status")
    assert r.json() == {"setup_required": True, "user": None}


def test_setup_needs_csrf(app: FastAPI) -> None:
    with TestClient(app, base_url=BASE) as c:
        r = c.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN})
        assert r.status_code == 403
        assert "CSRF" in r.json()["detail"]


def test_setup_rejects_wrong_token(client: TestClient) -> None:
    r = client.post("/api/auth/setup", json={**OWNER, "setup_token": "nope"})
    assert r.status_code == 403
    assert client.get("/api/auth/status").json()["setup_required"] is True


def test_setup_creates_owner_with_argon2id_and_secure_cookie(
    client: TestClient, app: FastAPI
) -> None:
    r = client.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN})
    assert r.status_code == 201
    assert r.json()["role"] == "owner"
    cookies = r.headers.get_list("set-cookie")
    session = next(c for c in cookies if c.startswith("vero_session="))
    lowered = session.lower()
    assert "httponly" in lowered and "secure" in lowered and "samesite=lax" in lowered
    csrf = next(c for c in cookies if c.startswith("vero_csrf="))
    assert "httponly" not in csrf.lower()  # must be readable by the web app
    with app.state.db.session() as db:
        user = db.query(User).one()
        assert user.password_hash.startswith("$argon2id$")
        assert OWNER["password"] not in user.password_hash


def test_setup_only_once(owner: TestClient) -> None:
    r = owner.post(
        "/api/auth/setup",
        json={"username": "second", "password": "x" * 20, "setup_token": SETUP_TOKEN},
    )
    assert r.status_code == 409


def test_short_password_and_extra_fields_rejected(client: TestClient) -> None:
    r = client.post(
        "/api/auth/setup", json={"username": "a1b", "password": "short", "setup_token": SETUP_TOKEN}
    )
    assert r.status_code == 422
    r = client.post("/api/auth/setup", json={**OWNER, "setup_token": SETUP_TOKEN, "role": "x"})
    assert r.status_code == 422


def test_login_logout_flow(owner: TestClient, app: FastAPI) -> None:
    assert owner.get("/api/auth/me").json()["username"] == "owner"
    assert owner.post("/api/auth/logout").status_code == 204
    assert owner.get("/api/auth/me").status_code == 401

    c = login(app, "owner", OWNER["password"])
    assert c.get("/api/auth/me").status_code == 200


def test_session_token_not_stored_in_plaintext(owner: TestClient, app: FastAPI) -> None:
    from vero.models import AuthSession

    token = owner.cookies.get("vero_session")
    assert token
    with app.state.db.session() as db:
        rows = db.query(AuthSession).all()
        assert rows and all(r.token_hash != token for r in rows)


def test_login_wrong_password_is_generic(owner: TestClient, app: FastAPI) -> None:
    with TestClient(app, base_url=BASE) as c:
        with_csrf(c)
        bad_user = c.post("/api/auth/login", json={"username": "ghost", "password": "whatever1"})
        bad_pass = c.post("/api/auth/login", json={"username": "owner", "password": "whatever1"})
        assert bad_user.status_code == bad_pass.status_code == 401
        assert bad_user.json() == bad_pass.json()


def test_login_rate_limited(owner: TestClient, app: FastAPI) -> None:
    with TestClient(app, base_url=BASE) as c:
        with_csrf(c)
        codes = [
            c.post(
                "/api/auth/login", json={"username": "owner", "password": f"wrong-{i}"}
            ).status_code
            for i in range(6)
        ]
        assert codes[:5] == [401] * 5
        assert codes[5] == 429
        # Even the right password is refused while limited.
        r = c.post("/api/auth/login", json=OWNER)
        assert r.status_code == 429
        assert int(r.headers["retry-after"]) > 0


def test_protected_routes_require_auth(client: TestClient) -> None:
    for path in ("/api/chats", "/api/presets", "/api/models", "/api/search?q=x", "/api/auth/me"):
        assert client.get(path).status_code == 401, path


def test_cross_origin_post_rejected_even_with_token(owner: TestClient) -> None:
    r = owner.post("/api/chats", json={}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert "Cross-origin" in r.json()["detail"]


def test_csrf_mismatch_rejected(owner: TestClient) -> None:
    r = owner.post("/api/chats", json={}, headers={"x-csrf-token": "forged"})
    assert r.status_code == 403


def test_no_cors_and_security_headers(client: TestClient) -> None:
    r = client.options(
        "/api/chats",
        headers={"origin": "https://evil.example", "access-control-request-method": "POST"},
    )
    assert "access-control-allow-origin" not in r.headers
    h = client.get("/healthz").headers
    assert h["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY"
    assert "max-age=" in h["strict-transport-security"]


def test_non_owner_user_can_log_in(owner: TestClient, app: FastAPI) -> None:
    make_user(app, "bob")
    c = login(app, "bob")
    assert c.get("/api/auth/me").json()["role"] == "user"
