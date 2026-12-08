"""Decide what an uploaded file is from its bytes AND its extension; both must agree.

Only a short allowlist is accepted. The browser-supplied Content-Type is ignored: it is
whatever the client says it is.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import PurePath

TEXT_EXT = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".log": "text/plain",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
}
HTML_EXT = {".html", ".htm"}
IMAGE_MAGIC = {
    ".png": (b"\x89PNG\r\n\x1a\n", "image/png"),
    ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
    ".jpeg": (b"\xff\xd8\xff", "image/jpeg"),
    ".gif": (b"GIF8", "image/gif"),
}
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ACCEPTED = sorted([*TEXT_EXT, *HTML_EXT, ".pdf", ".docx", ".xlsx", *IMAGE_MAGIC, ".webp"])


class UnsupportedFile(ValueError):
    """The file is not one of the accepted kinds (or lies about what it is)."""


@dataclass(frozen=True)
class Detected:
    kind: str  # text | markdown | html | pdf | docx | xlsx | image
    media_type: str


def _looks_like_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        # A multi-byte character cut at the end of the sample is fine.
        if exc.start >= len(head) - 4:
            return True
    try:
        sample = head.decode("cp1252")
    except UnicodeDecodeError:
        return False
    controls = sum(1 for c in sample if ord(c) < 32 and c not in "\r\n\t\f")
    return controls <= len(sample) // 100


def detect(filename: str, data: bytes) -> Detected:
    ext = PurePath(filename).suffix.lower()
    head = data[:8192]
    if ext == ".pdf":
        if not head.lstrip()[:5] == b"%PDF-":
            raise UnsupportedFile("This file does not look like a PDF.")
        return Detected("pdf", "application/pdf")
    if ext == ".docx":
        if not head.startswith(b"PK\x03\x04"):
            raise UnsupportedFile("This file does not look like a Word document.")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" not in z.namelist():
                    raise UnsupportedFile("This file does not look like a Word document.")
        except zipfile.BadZipFile:
            raise UnsupportedFile("This Word document is damaged.") from None
        return Detected(
            "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
    if ext == ".xlsx":
        if not head.startswith(b"PK\x03\x04"):
            raise UnsupportedFile("This file does not look like an Excel workbook.")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "xl/workbook.xml" not in z.namelist():
                    raise UnsupportedFile("This file does not look like an Excel workbook.")
        except zipfile.BadZipFile:
            raise UnsupportedFile("This Excel workbook is damaged.") from None
        return Detected("xlsx", XLSX_MEDIA)
    if ext in IMAGE_MAGIC:
        magic, media = IMAGE_MAGIC[ext]
        if not head.startswith(magic):
            raise UnsupportedFile("This file does not look like the image type its name says.")
        return Detected("image", media)
    if ext == ".webp":
        if not (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
            raise UnsupportedFile("This file does not look like a WebP image.")
        return Detected("image", "image/webp")
    if ext in HTML_EXT or ext in TEXT_EXT:
        if not _looks_like_text(head):
            raise UnsupportedFile("This file is not plain text.")
        if ext in HTML_EXT:
            return Detected("html", "text/html")
        kind = "markdown" if TEXT_EXT[ext] == "text/markdown" else "text"
        return Detected(kind, TEXT_EXT[ext])
    raise UnsupportedFile("This file type is not supported. Accepted: " + ", ".join(ACCEPTED) + ".")
