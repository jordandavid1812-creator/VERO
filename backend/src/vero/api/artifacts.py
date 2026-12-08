"""Artifacts API, and the sandboxed frame that HTML apps and diagrams run in.

The frame (GET /api/artifact-frame) is an empty page with a tiny loader. The panel puts it
in <iframe sandbox="allow-scripts"> and posts the content to it. Its own response header
also says `sandbox allow-scripts`, so even opened on its own it gets an opaque origin:
  - no cookies, no storage, no access to the app's pages or the parent window;
  - connect-src/img-src/... allow no network at all (only data: and blob: for pictures);
  - no forms, popups, top-level navigation or downloads (not in the sandbox list);
  - the app's own CSP (default-src 'self') limits where the frame may navigate itself.
The content never comes from the frame's URL, so nothing about an artifact is in a link.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import In
from vero.models import Artifact, ArtifactVersion, User
from vero.services import artifacts as svc
from vero.services.audit import audit

router = APIRouter(prefix="/api", tags=["artifacts"])


class ArtifactOut(BaseModel):
    id: str
    conversation_id: str
    kind: str
    title: str
    version: int
    created_at: datetime
    updated_at: datetime


class VersionInfo(BaseModel):
    number: int
    title: str
    source: str
    restored_from: int | None
    created_at: datetime
    size: int


class VersionOut(VersionInfo):
    content: str


class ArtifactDetailOut(ArtifactOut):
    content: str
    versions: list[VersionInfo]


class ArtifactEdit(In):
    content: str = Field(max_length=svc.MAX_CONTENT)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    base_version: int = Field(ge=1)


class RestoreIn(In):
    number: int = Field(ge=1)


def _out(a: Artifact) -> ArtifactOut:
    return ArtifactOut(
        id=a.id,
        conversation_id=a.conversation_id,
        kind=a.kind,
        title=a.title,
        version=a.version,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


def _info(v: ArtifactVersion) -> VersionInfo:
    return VersionInfo(
        number=v.number,
        title=v.title,
        source=v.source,
        restored_from=v.restored_from,
        created_at=v.created_at,
        size=len(v.content),
    )


def _owned(db: Session, user: User, aid: str) -> Artifact:
    art = svc.owned_artifact(db, user.id, aid)
    if art is None:
        raise HTTPException(404, "Artifact not found")
    return art


def _detail(db: Session, art: Artifact) -> ArtifactDetailOut:
    versions = list(
        db.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.artifact_id == art.id)
            .order_by(ArtifactVersion.number.desc())
        )
    )
    current = next((v for v in versions if v.number == art.version), None)
    return ArtifactDetailOut(
        **_out(art).model_dump(),
        content=current.content if current else "",
        versions=[_info(v) for v in versions],
    )


@router.get("/chats/{cid}/artifacts", response_model=list[ArtifactOut])
def list_artifacts(
    cid: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[ArtifactOut]:
    return [_out(a) for a in svc.chat_artifacts(db, user.id, cid)]


@router.get("/artifacts/{aid}", response_model=ArtifactDetailOut)
def get_artifact(
    aid: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ArtifactDetailOut:
    return _detail(db, _owned(db, user, aid))


@router.get("/artifacts/{aid}/versions/{number}", response_model=VersionOut)
def get_version(
    aid: str, number: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> VersionOut:
    v = svc.version_of(db, _owned(db, user, aid), number)
    if v is None:
        raise HTTPException(404, "No such version")
    return VersionOut(**_info(v).model_dump(), content=v.content)


@router.put("/artifacts/{aid}", response_model=ArtifactDetailOut)
def edit_artifact(
    aid: str,
    body: ArtifactEdit,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ArtifactDetailOut:
    art = _owned(db, user, aid)
    try:
        svc.update(db, art, body.content, body.title, "user", base_version=body.base_version)
    except svc.VersionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except svc.ArtifactError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return _detail(db, art)


@router.post("/artifacts/{aid}/restore", response_model=ArtifactDetailOut)
def restore_artifact(
    aid: str, body: RestoreIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ArtifactDetailOut:
    art = _owned(db, user, aid)
    try:
        svc.restore(db, art, body.number)
    except svc.ArtifactError as exc:
        raise HTTPException(404, str(exc)) from None
    db.commit()
    return _detail(db, art)


@router.delete("/artifacts/{aid}", status_code=204)
def delete_artifact(
    aid: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Response:
    art = _owned(db, user, aid)
    audit(db, user.id, "artifact.deleted", kind=art.kind)
    db.delete(art)
    db.commit()
    return Response(status_code=204)


# -- the sandboxed frame ------------------------------------------------------------------
# The loader accepts one message, only from the window that embeds it, then replaces itself
# with the content. Everything after that runs under this response's CSP.
FRAME_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>html,body{margin:0;background:#fff;color:#111;font-family:system-ui,sans-serif}
#d{padding:16px;display:flex;justify-content:center}
#e{color:#b91c1c;padding:16px;white-space:pre-wrap}</style>
</head><body><script>
(function () {
  var used = false;
  function fail(msg) {
    var p = document.createElement("pre"); p.id = "e"; p.textContent = msg;
    document.body.replaceChildren(p);
  }
  addEventListener("message", function (ev) {
    if (used || ev.source !== parent) return;
    var m = ev.data;
    if (!m || typeof m !== "object") return;
    used = true;
    if (m.type === "html" && typeof m.html === "string") {
      document.open(); document.write(m.html); document.close();
    } else if (m.type === "mermaid" && typeof m.lib === "string" && typeof m.source === "string") {
      var s = document.createElement("script"); s.textContent = m.lib;
      document.head.appendChild(s);
      try {
        window.mermaid.initialize({
          startOnLoad: false, securityLevel: "strict", theme: "default"
        });
        window.mermaid.render("vero-diagram", m.source).then(function (r) {
          var d = document.createElement("div"); d.id = "d"; d.innerHTML = r.svg;
          document.body.replaceChildren(d);
        }, function (err) { fail("This diagram has an error:\\n" + (err && err.message || err)); });
      } catch (err) { fail("The diagram could not be drawn:\\n" + (err && err.message || err)); }
    }
  });
  parent.postMessage({ type: "vero-frame-ready" }, "*");
})();
</script></body></html>
"""


def frame_csp(public_origin: str) -> str:
    return "; ".join(
        [
            "sandbox allow-scripts",
            "default-src 'none'",
            "script-src 'unsafe-inline'",
            "style-src 'unsafe-inline'",
            "img-src data: blob:",
            "font-src data:",
            "media-src data: blob:",
            "connect-src 'none'",
            "frame-src 'none'",
            "worker-src 'none'",
            "manifest-src 'none'",
            "form-action 'none'",
            "base-uri 'none'",
            f"frame-ancestors 'self' {public_origin}",
        ]
    )


@router.get("/artifact-frame", include_in_schema=False)
def artifact_frame(request: Request) -> Response:
    return Response(
        FRAME_HTML,
        media_type="text/html; charset=utf-8",
        headers={
            "content-security-policy": frame_csp(request.app.state.settings.public_origin),
            "x-frame-options": "SAMEORIGIN",
            "cross-origin-resource-policy": "same-origin",
            "permissions-policy": (
                "camera=(), microphone=(), geolocation=(), usb=(), serial=(), bluetooth=(), "
                "payment=(), clipboard-read=(), clipboard-write=(), display-capture=()"
            ),
        },
    )
