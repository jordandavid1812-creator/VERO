"""Artifacts: Vero makes and changes them through tools, the user edits them, every change is
a version that can be compared and restored, they stay private, and HTML/diagrams only run
in a frame whose headers sandbox it."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user, parse_sse
from tests.test_knowledge import new_chat
from vero.models import Artifact, ArtifactVersion, Conversation
from vero.services import artifacts as svc

CHART = {"type": "bar", "x": ["Jan", "Feb"], "series": [{"name": "Sales", "values": [10, 32]}]}


def _tools(c: TestClient, cid: str, *calls: tuple[str, dict[str, Any]]) -> list[Any]:
    text = "\n".join(f"tool: {n} {json.dumps(a)}" for n, a in calls)
    r = c.post(f"/api/chats/{cid}/messages", json={"content": text, "model": "fake:tools"})
    assert r.status_code == 200, r.text
    return [d for e, d in parse_sse(r.text) if e == "tool_end"]


def _make(c: TestClient, cid: str, kind: str, content: str, title: str = "Doc") -> str:
    ends = _tools(c, cid, ("artifact_create", {"kind": kind, "title": title, "content": content}))
    assert ends[0]["status"] == "done", ends
    aid = str(ends[0]["output"]).split("vero-artifact:")[1][:32]
    return aid


# -- made by Vero ------------------------------------------------------------------------------
def test_vero_creates_and_updates_without_asking(owner: TestClient) -> None:
    cid = new_chat(owner, "fake:tools")
    aid = _make(owner, cid, "markdown", "# Plan\n\n- one")
    ends = _tools(owner, cid, ("artifact_update", {"id": aid, "content": "# Plan\n\n- one\n- two"}))
    assert ends[0]["status"] == "done" and "version 2" in str(ends[0]["output"])
    listed = owner.get(f"/api/chats/{cid}/artifacts").json()
    assert [(a["id"], a["kind"], a["version"]) for a in listed] == [(aid, "markdown", 2)]
    read = _tools(owner, cid, ("artifact_read", {"id": aid, "version": 1}))
    assert "- one" in str(read[0]["output"]) and "- two" not in str(read[0]["output"])


def test_tools_only_reach_this_chats_artifacts(owner: TestClient) -> None:
    first = new_chat(owner, "fake:tools")
    aid = _make(owner, first, "markdown", "secret plan")
    other = new_chat(owner, "fake:tools")
    for name, args in (
        ("artifact_read", {"id": aid}),
        ("artifact_update", {"id": aid, "content": "x"}),
    ):
        end = _tools(owner, other, (name, args))[0]
        assert end["status"] == "error" and "secret" not in str(end["output"])


def test_chart_content_is_checked(owner: TestClient) -> None:
    cid = new_chat(owner, "fake:tools")
    bad = [
        "not json",
        json.dumps({"type": "bar", "x": ["a"], "series": [{"name": "s", "values": [1, 2]}]}),
        json.dumps({**CHART, "type": "3d-explode"}),
        json.dumps({**CHART, "script": "alert(1)"}),  # unknown fields are refused
    ]
    for content in bad:
        end = _tools(
            owner, cid, ("artifact_create", {"kind": "chart", "title": "c", "content": content})
        )[0]
        assert end["status"] == "error", content
    aid = _make(owner, cid, "chart", json.dumps(CHART))
    assert json.loads(owner.get(f"/api/artifacts/{aid}").json()["content"]) == CHART


# -- edited by the user: versions, diff, restore -----------------------------------------------
def test_versions_conflicts_and_restore(owner: TestClient) -> None:
    cid = new_chat(owner, "fake:tools")
    aid = _make(owner, cid, "table", "name,qty\napples,3")  # tool input is trimmed
    r = owner.put(
        f"/api/artifacts/{aid}", json={"content": "name,qty\napples,4\n", "base_version": 1}
    )
    assert r.status_code == 200 and r.json()["version"] == 2
    # Editing on top of an old version is refused, not silently undone.
    stale = owner.put(f"/api/artifacts/{aid}", json={"content": "lost", "base_version": 1})
    assert stale.status_code == 409
    # Saving the same thing again makes no empty version.
    same = owner.put(
        f"/api/artifacts/{aid}", json={"content": "name,qty\napples,4\n", "base_version": 2}
    )
    assert same.json()["version"] == 2
    v1 = owner.get(f"/api/artifacts/{aid}/versions/1").json()
    assert v1["content"] == "name,qty\napples,3" and v1["source"] == "vero"
    r = owner.post(f"/api/artifacts/{aid}/restore", json={"number": 1})
    detail = r.json()
    assert detail["version"] == 3 and detail["content"] == "name,qty\napples,3"
    assert [(v["number"], v["source"], v["restored_from"]) for v in detail["versions"]] == [
        (3, "restore", 1),
        (2, "user", None),
        (1, "vero", None),
    ]
    assert owner.post(f"/api/artifacts/{aid}/restore", json={"number": 9}).status_code == 404


def test_old_versions_are_pruned_but_the_first_is_kept(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner)
    with app.state.db.session() as db:
        uid = db.get(Conversation, cid).user_id  # type: ignore[union-attr]
        art = svc.create(db, uid, cid, "markdown", "t", "v1", "vero")
        for i in range(2, svc.MAX_VERSIONS + 6):
            svc.update(db, art, f"v{i}", None, "user")
        db.commit()
        numbers = sorted(
            db.scalars(select(ArtifactVersion.number).where(ArtifactVersion.artifact_id == art.id))
        )
    assert len(numbers) == svc.MAX_VERSIONS and numbers[0] == 1
    assert numbers[-1] == svc.MAX_VERSIONS + 5


# -- private --------------------------------------------------------------------------------
def test_artifacts_are_private(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner, "fake:tools")
    aid = _make(owner, cid, "html", "<p>mine</p>")
    make_user(app, "eve")
    eve = login(app, "eve")
    assert eve.get(f"/api/chats/{cid}/artifacts").json() == []
    assert eve.get(f"/api/artifacts/{aid}").status_code == 404
    assert eve.get(f"/api/artifacts/{aid}/versions/1").status_code == 404
    assert (
        eve.put(f"/api/artifacts/{aid}", json={"content": "x", "base_version": 1}).status_code
        == 404
    )
    assert eve.post(f"/api/artifacts/{aid}/restore", json={"number": 1}).status_code == 404
    assert eve.delete(f"/api/artifacts/{aid}").status_code == 404
    # Asking about someone else's artifact passes nothing about it to the model.
    mine = new_chat(eve)
    r = eve.post(f"/api/chats/{mine}/messages", json={"content": "hi", "artifact_id": aid})
    assert aid not in r.text and "mine" not in r.text
    assert owner.get(f"/api/artifacts/{aid}").status_code == 200


def test_the_open_artifact_is_named_to_the_model(owner: TestClient) -> None:
    cid = new_chat(owner, "fake:tools")
    aid = _make(owner, cid, "markdown", "# Notes", title="Trip notes")
    r = owner.post(
        f"/api/chats/{cid}/messages",
        json={"content": "make it shorter", "model": "fake:echo", "artifact_id": aid},
    )
    text = "".join(str(d.get("text", "")) for e, d in parse_sse(r.text) if e == "delta")
    assert f'"Trip notes" open (id {aid}' in text and "artifact_update" in text


def test_deleting_a_chat_deletes_its_artifacts(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner, "fake:tools")
    aid = _make(owner, cid, "markdown", "x")
    assert owner.delete(f"/api/chats/{cid}").status_code in (200, 204)
    with app.state.db.session() as db:
        assert db.get(Artifact, aid) is None
        assert db.scalars(select(ArtifactVersion)).all() == []


# -- the sandboxed frame --------------------------------------------------------------------
def test_frame_is_sandboxed_by_its_headers(client: TestClient) -> None:
    r = client.get("/api/artifact-frame")  # no session needed: it holds no data
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    parts = {p.strip().split(" ")[0]: p.strip() for p in csp.split(";")}
    assert parts["sandbox"] == "sandbox allow-scripts"  # opaque origin: no cookies, no app
    assert "allow-same-origin" not in csp and "allow-top-navigation" not in csp
    assert "allow-popups" not in csp and "allow-forms" not in csp
    assert parts["default-src"] == "default-src 'none'"
    assert parts["connect-src"] == "connect-src 'none'"
    assert parts["form-action"] == "form-action 'none'"
    assert parts["img-src"] == "img-src data: blob:"
    assert parts["frame-ancestors"].startswith("frame-ancestors 'self'")
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    assert "set-cookie" not in r.headers
    # The loader takes content only from the window that embeds it, once.
    assert "ev.source !== parent" in r.text and "used = true" in r.text
    # Everything else the API serves still refuses to be framed.
    assert client.get("/healthz").headers["x-frame-options"] == "DENY"
