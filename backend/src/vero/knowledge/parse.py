"""Turn a stored file into text sections. Runs in a separate, time-limited process
(see run_parser): a malformed or hostile PDF/DOCX can hang or exhaust a parser, and
that must not take the API down with it.

Run as: python -I -m vero.knowledge.parse <kind> <path> <max_chars>
Prints JSON: {"sections": [{"text": str, "page": int | null}], "pages": int | null}
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_PDF_PAGES = 3000
# Uncompressed size limit for the DOCX body: guards against zip bombs.
MAX_DOCX_XML_BYTES = 60_000_000
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class ParseError(Exception):
    pass


@dataclass(frozen=True)
class Section:
    text: str
    page: int | None = None


def decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_pdf(path: Path) -> tuple[list[Section], int]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            unlocked = bool(reader.decrypt(""))
        except Exception:
            unlocked = False
        if not unlocked:
            raise ParseError("This PDF is password-protected.")
    n = len(reader.pages)
    if n > MAX_PDF_PAGES:
        raise ParseError(f"This PDF has more than {MAX_PDF_PAGES} pages.")
    sections = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            sections.append(Section(text, i))
    if not sections:
        raise ParseError("No text found in this PDF (it may be scanned images).")
    return sections, n


def parse_docx(path: Path) -> list[Section]:
    from defusedxml import ElementTree

    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > MAX_DOCX_XML_BYTES:
            raise ParseError("This Word document is too large to read.")
        with z.open(info) as f:
            raw = f.read(MAX_DOCX_XML_BYTES + 1)
    if len(raw) > MAX_DOCX_XML_BYTES:
        raise ParseError("This Word document is too large to read.")
    root = ElementTree.fromstring(raw)
    paras: list[str] = []
    for p in root.iter(f"{W}p"):
        parts: list[str] = []
        for el in p.iter():
            if el.tag == f"{W}t" and el.text:
                parts.append(el.text)
            elif el.tag == f"{W}tab":
                parts.append("\t")
            elif el.tag in (f"{W}br", f"{W}cr"):
                parts.append("\n")
        paras.append("".join(parts))
    text = "\n\n".join(p for p in paras if p.strip())
    if not text.strip():
        raise ParseError("No text found in this Word document.")
    return [Section(text)]


def parse_file(kind: str, path: Path, max_chars: int) -> dict[str, Any]:
    pages: int | None = None
    if kind == "pdf":
        sections, pages = parse_pdf(path)
    elif kind == "docx":
        sections = parse_docx(path)
    elif kind == "html":
        from vero.net.html_text import html_to_text

        title, text = html_to_text(decode_text(path.read_bytes()))
        sections = [Section(f"{title}\n\n{text}" if title else text)]
    elif kind in ("text", "markdown"):
        sections = [Section(decode_text(path.read_bytes()))]
    else:
        raise ParseError(f"Cannot extract text from {kind} files.")
    out: list[dict[str, Any]] = []
    total = 0
    for s in sections:
        text = s.text.replace("\x00", "")
        if total + len(text) > max_chars:
            text = text[: max_chars - total]
        if text.strip():
            out.append({"text": text, "page": s.page})
        total += len(text)
        if total >= max_chars:
            break
    if not out:
        raise ParseError("No text found in this file.")
    return {"sections": out, "pages": pages, "truncated": total >= max_chars}


async def run_parser(kind: str, path: Path, max_chars: int, time_limit: float) -> dict[str, Any]:
    """Parse in a child process with a hard timeout; the child is killed on timeout."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-m",
        "vero.knowledge.parse",
        kind,
        str(path),
        str(max_chars),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout=time_limit)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise ParseError("Reading this file took too long.") from None
    try:
        result: dict[str, Any] = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ParseError("This file could not be read.") from None
    if "error" in result:
        raise ParseError(str(result["error"])[:300])
    return result


def _main(argv: list[str]) -> int:
    kind, path, max_chars = argv[1], Path(argv[2]), int(argv[3])
    try:
        result = parse_file(kind, path, max_chars)
    except ParseError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "This file could not be read (it may be damaged)."}
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
