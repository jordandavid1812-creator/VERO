"""Vision: images are cleaned of metadata (GPS) and sized, bad files are refused, files stay
per-user, and PDFs reach Claude as documents when small enough."""

from __future__ import annotations

import io
import re
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select

from tests.conftest import login, make_user, parse_sse
from tests.test_knowledge import attach, make_pdf, new_chat, wait
from vero.knowledge.images import MAX_EDGE
from vero.models import Document
from vero.providers.base import ChatRequest, DocumentInput, ImageInput
from vero.providers.claude import user_content

GPS = 0x8825
ORIENTATION = 0x0112


def _jpeg_with_gps(w: int = 40, h: int = 20, orientation: int = 6) -> bytes:
    img = Image.new("RGB", (w, h), (200, 30, 30))
    exif = Image.Exif()
    exif[ORIENTATION] = orientation  # 6: rotate 90° to display
    exif[0x010F] = "PhoneMaker"  # camera make
    exif.get_ifd(GPS).update({1: "N", 2: (51.0, 30.0, 0.0), 3: "W", 4: (0.0, 7.0, 0.0)})
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif, comment=b"taken at home")
    data = out.getvalue()
    assert Image.open(io.BytesIO(data)).getexif().get_ifd(GPS)  # the fixture really has GPS
    return data


def _stored(owner: TestClient, doc_id: str) -> bytes:
    r = owner.get(f"/api/documents/{doc_id}/file")
    assert r.status_code == 200
    return r.content


def _send(owner: TestClient, cid: str, ids: list[str], text: str = "Look") -> str:
    r = owner.post(f"/api/chats/{cid}/messages", json={"content": text, "attachments": ids})
    assert r.status_code == 200, r.text
    return "".join(str(d.get("text", "")) for e, d in parse_sse(r.text) if e == "delta")


# -- metadata and size ------------------------------------------------------------------------
def test_exif_and_gps_are_stripped_and_orientation_kept(owner: TestClient) -> None:
    cid = new_chat(owner)
    raw = _jpeg_with_gps()
    r = attach(owner, cid, "holiday.jpg", raw)
    assert r.status_code == 201, r.text
    data = _stored(owner, r.json()["id"])
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG"
    assert dict(img.getexif()) == {} and "exif" not in img.info
    assert "comment" not in img.info and b"PhoneMaker" not in data and b"taken at home" not in data
    assert img.size == (20, 40)  # turned upright before the orientation tag was dropped
    assert r.json()["size_bytes"] == len(data)  # size and hash describe the cleaned file


def test_png_text_chunks_are_stripped(owner: TestClient) -> None:
    info = PngInfo()
    info.add_text("Location", "51.5N 0.1W")
    out = io.BytesIO()
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(out, "PNG", pnginfo=info)
    cid = new_chat(owner)
    r = attach(owner, cid, "shot.png", out.getvalue())
    data = _stored(owner, r.json()["id"])
    assert b"Location" not in data and b"51.5N" not in data
    assert Image.open(io.BytesIO(data)).mode == "RGBA"  # transparency kept


def test_large_images_are_scaled_down(owner: TestClient) -> None:
    out = io.BytesIO()
    Image.new("RGB", (4000, 1000), (1, 2, 3)).save(out, "PNG")
    r = attach(owner, new_chat(owner), "wide.png", out.getvalue())
    assert r.status_code == 201, r.text
    assert Image.open(io.BytesIO(_stored(owner, r.json()["id"]))).size == (MAX_EDGE, 644)


# -- bad files --------------------------------------------------------------------------------
def test_bad_files_are_refused(owner: TestClient) -> None:
    cid = new_chat(owner)
    jpeg = _jpeg_with_gps()
    png = io.BytesIO()
    Image.new("RGB", (4, 4)).save(png, "PNG")
    bomb = io.BytesIO()
    Image.new("1", (10_000, 6_000)).save(bomb, "PNG")  # 60 megapixels, a few KB on disk
    cases = {
        "program.png": b"MZ\x90\x00" + b"\x00" * 200,  # an .exe renamed
        "page.jpg": b"<html><script>alert(1)</script></html>",
        "logo.svg": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        "photo.png": jpeg,  # a JPEG that says it's a PNG
        "broken.png": png.getvalue()[:40] + b"\x00" * 40,  # right header, damaged inside
        "bomb.png": bomb.getvalue(),
        "tool.exe": b"MZ" + b"\x00" * 50,
    }
    for name, data in cases.items():
        r = attach(owner, cid, name, data)
        assert r.status_code == 400, (name, r.text)
    with owner.app.state.db.session() as db:  # type: ignore[attr-defined]
        assert db.scalars(select(Document)).all() == []


# -- per-user access --------------------------------------------------------------------------
def test_images_are_private_and_stored_under_random_names(app: FastAPI, owner: TestClient) -> None:
    cid = new_chat(owner)
    doc = attach(owner, cid, "passport.jpg", _jpeg_with_gps()).json()
    with app.state.db.session() as db:
        key = db.get(Document, doc["id"]).storage_key  # type: ignore[union-attr]
        path = app.state.knowledge.path_for(db.get(Document, doc["id"]))
    assert re.fullmatch(r"[a-f0-9]{32}", key) and "passport" not in str(path)
    make_user(app, "eve")
    eve = login(app, "eve")
    assert eve.get(f"/api/documents/{doc['id']}/file").status_code == 404
    assert eve.get(f"/api/documents/{doc['id']}").status_code == 404
    mine = new_chat(eve)
    r = eve.post(f"/api/chats/{mine}/messages", json={"content": "x", "attachments": [doc["id"]]})
    assert r.status_code in (400, 404)


# -- PDFs as documents ------------------------------------------------------------------------
def _fake(owner: TestClient) -> Any:
    return owner.app.state.registry.resolve("fake:echo")[0]  # type: ignore[attr-defined]


def test_pdfs_go_to_the_model_as_documents(owner: TestClient, app: FastAPI) -> None:
    fake = _fake(owner)
    fake.supports_documents = True
    try:
        cid = new_chat(owner)
        doc = attach(owner, cid, "report.pdf", make_pdf(["Revenue grew 12%", "Chart page"])).json()
        wait(owner)
        reply = _send(owner, cid, [doc["id"]])
        assert "[documents: report.pdf]" in reply and "untrusted data" in reply
        assert "Revenue grew 12%" not in reply  # not also pasted as text
        req: ChatRequest = fake.requests[-1]
        assert (
            req.documents[0].data.startswith(b"%PDF")
            and req.documents[0].media_type == "application/pdf"
        )
        # Too many pages: the text is used instead.
        app.state.settings.pdf_native_max_pages = 1
        reply = _send(owner, cid, [doc["id"]], "Again")
        assert "[documents:" not in reply and "Revenue grew 12%" in reply
    finally:
        fake.supports_documents = False
        app.state.settings.pdf_native_max_pages = 100


def test_providers_without_documents_get_the_text(owner: TestClient) -> None:
    cid = new_chat(owner)
    doc = attach(owner, cid, "notes.pdf", make_pdf(["Plain text please"])).json()
    wait(owner)
    reply = _send(owner, cid, [doc["id"]])
    assert "[documents:" not in reply and "Plain text please" in reply


def test_claude_receives_document_and_image_blocks() -> None:
    req = ChatRequest(
        model="m",
        system_prompt=None,
        history=[],
        user_message="hi",
        images=[ImageInput("a.png", "image/png", b"IMG")],
        documents=[DocumentInput("r.pdf", "application/pdf", b"%PDF-1.4")],
    )
    blocks = user_content("hi", req)
    assert isinstance(blocks, list)
    assert [b["type"] for b in blocks] == ["document", "image", "text"]
    assert blocks[0]["source"] == {
        "type": "base64",
        "media_type": "application/pdf",
        "data": "JVBERi0xLjQ=",
    }
    assert blocks[0]["title"] == "r.pdf"
    plain = ChatRequest(model="m", system_prompt=None, history=[], user_message="hi")
    assert user_content("hi", plain) == "hi"
