"""M1.5: invites and roles, TOTP 2FA, data export, full account deletion,
persistent rate limiting, and removal of Agent SDK transcripts."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from tests.conftest import BASE, OWNER, login, make_user, with_csrf
from vero.config import Settings
from vero.main import create_app
from vero.models import AuditLog, Conversation, Invite, Message, MfaChallenge, User
from vero.security import totp
from vero.services.transcripts import purge_conversation, purge_user, scoped_dirs

STEP = 60_000_000  # a fixed TOTP time step for deterministic codes


@pytest.fixture
def fixed_step(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Freeze TOTP time. Tests advance it by mutating the list."""
    now = [STEP]
    monkeypatch.setattr(totp, "current_step", lambda _now=None: now[0])
    return now


def anon(app: FastAPI) -> TestClient:
    return with_csrf(TestClient(app, base_url=BASE))


def invite(c: TestClient, role: str = "user", **extra: object) -> dict[str, object]:
    r = c.post("/api/admin/invites", json={"role": role, **extra})
    assert r.status_code == 201, r.text
    return dict(r.json())


def register(app: FastAPI, code: str, username: str) -> TestClient:
    c = anon(app)
    r = c.post(
        "/api/auth/register",
        json={"invite_code": code, "username": username, "password": "a long enough password"},
    )
    assert r.status_code == 201, r.text
    return with_csrf(c)


def enable_2fa(c: TestClient, password: str) -> tuple[str, list[str]]:
    r = c.post("/api/account/2fa/setup", json={"password": password})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    assert r.json()["otpauth_uri"].startswith("otpauth://totp/Vero")
    r = c.post("/api/account/2fa/enable", json={"code": totp.code_at(secret, STEP)})
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


# -- TOTP primitives -----------------------------------------------------------------
@pytest.mark.parametrize(
    ("t", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_matches_rfc6238_vectors(t: int, expected: str) -> None:
    # RFC 6238 appendix B, SHA-1, 8 digits, seed "12345678901234567890".
    assert totp.hotp(b"12345678901234567890", t // 30, digits=8) == expected


def test_totp_verify_drift_and_replay(fixed_step: list[int]) -> None:
    secret = totp.new_secret()
    assert totp.verify(secret, totp.code_at(secret, STEP), last_used_step=None) == STEP
    # One step of drift either way is accepted; two is not.
    assert totp.verify(secret, totp.code_at(secret, STEP - 1), last_used_step=None) == STEP - 1
    assert totp.verify(secret, totp.code_at(secret, STEP + 1), last_used_step=None) == STEP + 1
    assert totp.verify(secret, totp.code_at(secret, STEP - 2), last_used_step=None) is None
    # A used step (or anything older) can never be replayed.
    assert totp.verify(secret, totp.code_at(secret, STEP), last_used_step=STEP) is None
    assert totp.verify(secret, totp.code_at(secret, STEP - 1), last_used_step=STEP) is None
    for bad in ("", "12345", "abcdef", "1234567"):
        assert totp.verify(secret, bad, last_used_step=None) is None


def test_recovery_codes_are_single_use() -> None:
    codes = totp.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    hashes = [totp.hash_recovery(c) for c in codes]
    left = totp.use_recovery_code(hashes, codes[3].upper().replace("-", " "))
    assert left is not None and len(left) == 9
    assert totp.use_recovery_code(left, codes[3]) is None
    assert totp.use_recovery_code(left, "") is None


# -- encryption at rest ---------------------------------------------------------------
def test_secret_box_roundtrip_and_key_file(tmp_path: Path) -> None:
    from vero.security.crypto import DecryptionError, SecretBox, load_secret_box

    s = Settings(data_dir=tmp_path)
    box = load_secret_box(s)
    token = box.encrypt("JBSWY3DPEHPK3PXP")
    assert "JBSWY3DPEHPK3PXP" not in token
    # The generated key file is reused on restart, so old secrets stay readable.
    assert (tmp_path / "secret.key").exists()
    assert load_secret_box(s).decrypt(token) == "JBSWY3DPEHPK3PXP"
    from cryptography.fernet import Fernet

    with pytest.raises(DecryptionError):
        SecretBox(Fernet.generate_key()).decrypt(token)
    with pytest.raises(ValueError, match="Fernet"):
        load_secret_box(Settings(data_dir=tmp_path, secret_key="not-a-key"))  # type: ignore[arg-type]


# -- 2FA flows --------------------------------------------------------------------------
def test_2fa_enrolment_login_and_replay(
    owner: TestClient, app: FastAPI, fixed_step: list[int]
) -> None:
    # Setup needs the password.
    r = owner.post("/api/account/2fa/setup", json={"password": "wrong password!!"})
    assert r.status_code == 403
    r = owner.post("/api/account/2fa/setup", json={"password": OWNER["password"]})
    secret = r.json()["secret"]
    # A wrong code does not enable it.
    bad = owner.post("/api/account/2fa/enable", json={"code": "000000"})
    assert bad.status_code == 400
    r = owner.post("/api/account/2fa/enable", json={"code": totp.code_at(secret, STEP)})
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) == 10
    assert owner.get("/api/account").json()["totp_enabled"] is True

    # The seed is encrypted in the database, and recovery codes are hashed.
    with app.state.db.session() as db:
        u = db.scalar(select(User).where(User.username == "owner"))
        assert u is not None and u.totp_secret_enc and secret not in u.totp_secret_enc
        assert all(c not in json.dumps(u.recovery_codes) for c in r.json()["recovery_codes"])

    # Password alone no longer signs in.
    c = anon(app)
    r = c.post("/api/auth/login", json=OWNER)
    assert r.status_code == 200
    body = r.json()
    assert body["user"] is None and body["mfa_required"] is True
    assert "vero_session" not in c.cookies
    assert c.get("/api/auth/me").status_code == 401

    # The code used during enrolment (same step) cannot be replayed.
    r = c.post(
        "/api/auth/login/mfa",
        json={"mfa_token": body["mfa_token"], "code": totp.code_at(secret, STEP)},
    )
    assert r.status_code == 401
    fixed_step[0] += 1
    r = c.post(
        "/api/auth/login/mfa",
        json={"mfa_token": body["mfa_token"], "code": totp.code_at(secret, STEP + 1)},
    )
    assert r.status_code == 200, r.text
    assert r.json()["user"]["username"] == "owner"
    assert with_csrf(c).get("/api/auth/me").status_code == 200
    # The challenge is single use.
    r = c.post(
        "/api/auth/login/mfa",
        json={"mfa_token": body["mfa_token"], "code": totp.code_at(secret, STEP + 1)},
    )
    assert r.status_code == 401


def test_2fa_challenge_attempts_are_limited(
    owner: TestClient, app: FastAPI, fixed_step: list[int]
) -> None:
    secret, _ = enable_2fa(owner, OWNER["password"])
    c = anon(app)
    tok = c.post("/api/auth/login", json=OWNER).json()["mfa_token"]
    for _ in range(5):
        assert c.post(
            "/api/auth/login/mfa", json={"mfa_token": tok, "code": "111111"}
        ).status_code in (401, 429)
    fixed_step[0] += 1
    # After 5 failures the challenge is gone (or the user is rate limited): the right
    # code no longer works without entering the password again.
    r = c.post(
        "/api/auth/login/mfa", json={"mfa_token": tok, "code": totp.code_at(secret, STEP + 1)}
    )
    assert r.status_code in (401, 429)
    with app.state.db.session() as db:
        fails = db.scalars(select(AuditLog).where(AuditLog.action == "auth.mfa_failed")).all()
        assert len(fails) == 5


def test_2fa_expired_challenge_rejected(
    owner: TestClient, app: FastAPI, fixed_step: list[int]
) -> None:
    secret, _ = enable_2fa(owner, OWNER["password"])
    c = anon(app)
    tok = c.post("/api/auth/login", json=OWNER).json()["mfa_token"]
    with app.state.db.session() as db:
        db.execute(update(MfaChallenge).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        db.commit()
    fixed_step[0] += 1
    r = c.post(
        "/api/auth/login/mfa", json={"mfa_token": tok, "code": totp.code_at(secret, STEP + 1)}
    )
    assert r.status_code == 401 and "expired" in r.json()["detail"]


def test_recovery_code_signs_in_once(
    owner: TestClient, app: FastAPI, fixed_step: list[int]
) -> None:
    _, codes = enable_2fa(owner, OWNER["password"])
    for expected in (200, 401):
        c = anon(app)
        tok = c.post("/api/auth/login", json=OWNER).json()["mfa_token"]
        r = c.post("/api/auth/login/mfa", json={"mfa_token": tok, "code": codes[0]})
        assert r.status_code == expected
    assert owner.get("/api/account").json()["recovery_codes_left"] == 9


def test_disable_2fa_needs_password_and_code(owner: TestClient, fixed_step: list[int]) -> None:
    secret, _ = enable_2fa(owner, OWNER["password"])
    fixed_step[0] += 1
    code = totp.code_at(secret, STEP + 1)
    assert (
        owner.post("/api/account/2fa/disable", json={"password": OWNER["password"]}).status_code
        == 403
    )
    assert (
        owner.post(
            "/api/account/2fa/disable", json={"password": "nope nope nope", "code": code}
        ).status_code
        == 403
    )
    r = owner.post("/api/account/2fa/disable", json={"password": OWNER["password"], "code": code})
    assert r.status_code == 204
    assert owner.get("/api/account").json()["totp_enabled"] is False


def test_password_change_revokes_other_sessions(owner: TestClient, app: FastAPI) -> None:
    other = login(app, "owner", OWNER["password"])
    r = owner.post(
        "/api/account/password", json={"current_password": "wrong one", "new_password": "x" * 12}
    )
    assert r.status_code == 403
    r = owner.post(
        "/api/account/password",
        json={"current_password": OWNER["password"], "new_password": "a brand new password"},
    )
    assert r.status_code == 204
    assert other.get("/api/auth/me").status_code == 401  # other device signed out
    assert with_csrf(owner).get("/api/auth/me").status_code == 200  # this one kept
    login(app, "owner", "a brand new password")


# -- invites and roles ------------------------------------------------------------------
def test_invite_register_single_use_and_hashed(owner: TestClient, app: FastAPI) -> None:
    inv = invite(owner)
    code = str(inv["code"])
    with app.state.db.session() as db:
        stored = db.scalars(select(Invite)).one()
        assert code not in stored.token_hash
    alice = register(app, code, "alice")
    assert alice.get("/api/auth/me").json()["role"] == "user"
    # Reuse is refused.
    r = anon(app).post(
        "/api/auth/register",
        json={"invite_code": code, "username": "mallory", "password": "a long enough password"},
    )
    assert r.status_code == 403
    listed = owner.get("/api/admin/invites").json()
    assert listed[0]["status"] == "used" and "code" not in listed[0]


def test_expired_and_revoked_invites_rejected(owner: TestClient, app: FastAPI) -> None:
    expired = invite(owner)
    with app.state.db.session() as db:
        db.execute(
            update(Invite)
            .where(Invite.id == expired["id"])
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        db.commit()
    revoked = invite(owner)
    assert owner.delete(f"/api/admin/invites/{revoked['id']}").status_code == 204
    for inv in (expired, revoked):
        r = anon(app).post(
            "/api/auth/register",
            json={
                "invite_code": inv["code"],
                "username": "bob",
                "password": "a long enough password",
            },
        )
        assert r.status_code == 403


def test_role_rules(owner: TestClient, app: FastAPI) -> None:
    # A plain user cannot reach admin endpoints at all.
    make_user(app, "plain")
    plain = login(app, "plain")
    assert plain.get("/api/admin/users").status_code == 403
    assert plain.post("/api/admin/invites", json={"role": "user"}).status_code == 403

    admin = register(app, str(invite(owner, "admin")["code"]), "adminuser")
    assert admin.get("/api/auth/me").json()["role"] == "admin"
    # Admins can invite users but never admins (no escalation).
    assert admin.post("/api/admin/invites", json={"role": "admin"}).status_code == 403
    admin_inv = invite(admin, "user")
    # Admins see only their own invites; the owner sees all.
    assert [i["id"] for i in admin.get("/api/admin/invites").json()] == [admin_inv["id"]]
    assert len(owner.get("/api/admin/invites").json()) == 2

    users = {u["username"]: u["id"] for u in owner.get("/api/admin/users").json()}
    # Only the owner changes roles; the owner's own role is fixed.
    assert (
        admin.patch(f"/api/admin/users/{users['plain']}", json={"role": "admin"}).status_code == 403
    )
    assert (
        owner.patch(f"/api/admin/users/{users['owner']}", json={"role": "user"}).status_code == 403
    )
    assert (
        owner.patch(f"/api/admin/users/{users['plain']}", json={"role": "owner"}).status_code == 422
    )
    r = owner.patch(f"/api/admin/users/{users['plain']}", json={"role": "admin"})
    assert r.status_code == 200 and r.json()["role"] == "admin"
    # Admins cannot remove admins or the owner.
    assert admin.delete(f"/api/admin/users/{users['plain']}").status_code == 403
    assert admin.delete(f"/api/admin/users/{users['owner']}").status_code == 403
    owner.patch(f"/api/admin/users/{users['plain']}", json={"role": "user"})
    assert admin.delete(f"/api/admin/users/{users['plain']}").status_code == 204
    assert plain.get("/api/auth/me").status_code == 401  # removed user is signed out
    assert owner.delete(f"/api/admin/users/{users['owner']}").status_code == 403


# -- export and delete --------------------------------------------------------------------
def _chat(c: TestClient, text_: str) -> str:
    cid = str(c.post("/api/chats", json={"model": "fake:echo"}).json()["id"])
    r = c.post(f"/api/chats/{cid}/messages", json={"content": text_})
    assert r.status_code == 200
    return cid


def test_export_contains_own_data_only_and_no_credentials(
    owner: TestClient, app: FastAPI, fixed_step: list[int]
) -> None:
    enable_2fa(owner, OWNER["password"])
    owner.post("/api/presets", json={"name": "Brief", "system_prompt": "be brief"})
    _chat(owner, "owner secret recipe")
    make_user(app, "eve")
    _chat(login(app, "eve"), "eve private note")

    assert (
        TestClient(app, base_url=BASE, cookies=owner.cookies)
        .post("/api/account/export")
        .status_code
        == 403
    )  # CSRF
    r = owner.post("/api/account/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["format"] == "vero-export" and data["user"]["username"] == "owner"
    assert data["presets"][0]["name"] == "Brief"
    contents = [m["content"] for c in data["conversations"] for m in c["messages"]]
    assert "owner secret recipe" in contents
    raw = r.text
    assert "eve private note" not in raw
    with app.state.db.session() as db:
        u = db.scalar(select(User).where(User.username == "owner"))
        assert u is not None
        for secret in (u.password_hash, u.totp_secret_enc, *u.recovery_codes):
            assert secret and secret not in raw
    assert "password_hash" not in raw and "totp" not in raw.replace("totp_enabled", "")


def test_delete_account_erases_everything(
    owner: TestClient, app: FastAPI, settings: Settings
) -> None:
    make_user(app, "carol")
    carol = login(app, "carol")
    carol_cid = _chat(carol, "carol flamingo diary")
    eve_like = login(app, "owner", OWNER["password"])
    owner_cid = _chat(eve_like, "owner flamingo plans")
    with app.state.db.session() as db:
        carol_id = db.scalar(select(User.id).where(User.username == "carol"))
    assert carol_id is not None
    # Simulate the Agent SDK's on-disk files for carol.
    home, cwd = scoped_dirs(settings.claude_home, settings.claude_cwd, _scope(carol_id, carol_cid))
    (home / "projects" / "p").mkdir(parents=True)
    (home / "projects" / "p" / "s.jsonl").write_text('{"cwd": "x"}\n')
    cwd.mkdir(parents=True)

    body = {"password": "another long password", "confirm": "DELETE"}
    assert carol.post("/api/account/delete", json={**body, "password": "wrong!"}).status_code == 403
    assert (
        carol.post("/api/account/delete", json={"password": "another long password"}).status_code
        == 422
    )
    r = carol.post("/api/account/delete", json=body)
    assert r.status_code == 204
    assert carol.get("/api/auth/me").status_code == 401
    with app.state.db.session() as db:
        assert db.scalar(select(User).where(User.username == "carol")) is None
        assert db.scalars(select(Conversation).where(Conversation.user_id == carol_id)).all() == []
        assert db.scalars(select(Message).where(Message.user_id == carol_id)).all() == []
        assert db.scalars(select(AuditLog).where(AuditLog.user_id == carol_id)).all() == []
        assert (
            db.scalars(select(AuditLog).where(AuditLog.action == "account.deleted")).one().detail
            == {}
        )
        # The full-text index no longer holds carol's text.
        hits = db.execute(
            text("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'flamingo'")
        ).all()
        assert len(hits) == 2  # owner's message and its echo reply only
    assert not home.exists() and not cwd.exists()
    # Other users are unaffected and search still works.
    hits = with_csrf(eve_like).get("/api/search", params={"q": "flamingo"}).json()
    assert {h["conversation_id"] for h in hits} == {owner_cid}


def test_owner_delete_rules(owner: TestClient, app: FastAPI) -> None:
    make_user(app, "dave")
    body = {"password": OWNER["password"], "confirm": "DELETE"}
    assert owner.post("/api/account/delete", json=body).status_code == 409
    dave_id = next(u["id"] for u in owner.get("/api/admin/users").json() if u["username"] == "dave")
    assert owner.delete(f"/api/admin/users/{dave_id}").status_code == 204
    assert owner.post("/api/account/delete", json=body).status_code == 204
    # Back to first-run state: setup is possible again (with the setup code).
    assert anon(app).get("/api/auth/status").json()["setup_required"] is True


# -- persistent rate limit ----------------------------------------------------------------
def test_login_rate_limit_survives_restart(owner: TestClient, settings: Settings) -> None:
    app1 = create_app(settings)
    c = anon(app1)
    for _ in range(5):
        assert (
            c.post("/api/auth/login", json={"username": "owner", "password": "bad"}).status_code
            == 401
        )
    app2 = create_app(settings)  # a "restarted" API on the same database
    r = anon(app2).post("/api/auth/login", json=OWNER)
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    with app2.state.db.session() as db:
        stored = db.execute(text("SELECT key_hash FROM rate_events")).scalars().all()
    assert stored and all("owner" not in k and "testclient" not in k for k in stored)


# -- Agent SDK transcripts ------------------------------------------------------------
def _scope(uid: str, cid: str):  # type: ignore[no-untyped-def]
    from vero.providers.base import StorageScope

    return StorageScope(uid, cid)


def test_scoped_dirs_reject_path_tricks(tmp_path: Path) -> None:
    for uid, cid in (("../x", "a" * 32), ("a" * 32, "..\\..\\x"), ("A" * 32, "a" * 32)):
        with pytest.raises(ValueError):
            scoped_dirs(tmp_path / "h", tmp_path / "c", _scope(uid, cid))


def test_purge_conversation_removes_only_that_chat() -> None:
    # A short base dir: the CLI-style dir name embeds the whole cwd path, and pytest's
    # tmp_path is deep enough to pass Windows' 260-character limit.
    import shutil
    import tempfile

    base = Path(tempfile.mkdtemp(prefix="v"))
    try:
        _purge_case(base / "h", base / "c")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _purge_case(home: Path, cwd_base: Path) -> None:
    uid, keep, gone = "a" * 32, "b" * 32, "c" * 32
    user_home, gone_cwd = scoped_dirs(home, cwd_base, _scope(uid, gone))
    _, keep_cwd = scoped_dirs(home, cwd_base, _scope(uid, keep))
    for name, cwd in (("proj-gone", gone_cwd), ("proj-keep", keep_cwd)):
        d = user_home / "projects" / name
        d.mkdir(parents=True)
        (d / "s1.jsonl").write_text('{"type":"x"}\n' + json.dumps({"cwd": str(cwd)}) + "\n")
        cwd.mkdir(parents=True)
    # The CLI's own naming for short paths is also recognised.
    import re

    named = user_home / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(gone_cwd.resolve()))
    named.mkdir()
    assert purge_conversation(home, cwd_base, uid, gone) == 2
    assert not (user_home / "projects" / "proj-gone").exists() and not named.exists()
    assert (user_home / "projects" / "proj-keep").exists() and keep_cwd.exists()
    assert not gone_cwd.exists()
    purge_user(home, cwd_base, uid)
    assert not user_home.exists() and not (cwd_base / uid).exists()
    assert home.exists() and cwd_base.exists()


def test_deleting_chat_removes_its_transcripts(
    owner: TestClient, app: FastAPI, settings: Settings
) -> None:
    cid = _chat(owner, "hello")
    uid = owner.get("/api/auth/me").json()["id"]
    home, cwd = scoped_dirs(settings.claude_home, settings.claude_cwd, _scope(uid, cid))
    proj = home / "projects" / "whatever"
    proj.mkdir(parents=True)
    cwd.mkdir(parents=True)
    (proj / "s.jsonl").write_text(json.dumps({"cwd": str(cwd)}) + "\n")
    assert owner.delete(f"/api/chats/{cid}").status_code == 204
    assert not proj.exists() and not cwd.exists()


def test_claude_provider_uses_scoped_dirs(tmp_path: Path) -> None:
    from vero.providers.claude import ClaudeProvider

    p = ClaudeProvider(["claude-opus-5-5"], tmp_path / "home", tmp_path / "cwd", api_key=None)
    o = p.build_options(
        model="m",
        system_prompt="s",
        max_turns=1,
        max_budget_usd=None,
        resume=None,
        partial=False,
        scope=_scope("a" * 32, "b" * 32),
    )
    assert o.env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "home" / "users" / ("a" * 32))
    assert o.cwd == str(tmp_path / "cwd" / ("a" * 32) / ("b" * 32))


def test_lost_key_still_allows_recovery_codes(
    owner: TestClient, app: FastAPI, fixed_step: list[int]
) -> None:
    from cryptography.fernet import Fernet

    from vero.security.crypto import SecretBox

    secret, codes = enable_2fa(owner, OWNER["password"])
    app.state.secret_box = SecretBox(Fernet.generate_key())  # simulate a lost key
    c = anon(app)
    tok = c.post("/api/auth/login", json=OWNER).json()["mfa_token"]
    fixed_step[0] += 1
    # The authenticator code cannot be checked any more (refused, no crash) ...
    r = c.post(
        "/api/auth/login/mfa", json={"mfa_token": tok, "code": totp.code_at(secret, STEP + 1)}
    )
    assert r.status_code == 401
    # ... but a recovery code still signs in, and 2FA can then be reset.
    r = c.post("/api/auth/login/mfa", json={"mfa_token": tok, "code": codes[0]})
    assert r.status_code == 200
    c = with_csrf(c)
    r = c.post("/api/account/2fa/disable", json={"password": OWNER["password"], "code": codes[1]})
    assert r.status_code == 204
