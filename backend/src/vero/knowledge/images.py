"""Clean an uploaded image before it is stored: no metadata, sensible size.

Photos carry EXIF (GPS position, camera, time), XMP and comments. The browser already
re-encodes photos before upload (frontend lib/images.ts), but that is a courtesy: this is the
check that counts. Every image is decoded and written again from its pixels only, so nothing
but the picture survives. The EXIF orientation is applied first, so a phone photo isn't left
sideways once its orientation tag is gone. Images larger than MAX_EDGE on their long side are
scaled down (Claude's high-resolution limit; larger only costs tokens).
"""

from __future__ import annotations

import io

MAX_EDGE = 2576
MAX_PIXELS = 50_000_000  # refuse decompression bombs before decoding
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP", "image/gif": "GIF"}


class ImageRejected(ValueError):
    pass


def clean_image(data: bytes, media_type: str) -> bytes:
    """The image re-encoded from its pixels: no EXIF, XMP, ICC text or comments."""
    from PIL import Image, ImageOps

    fmt = _FORMATS.get(media_type)
    if fmt is None:
        raise ImageRejected("This image type is not supported.")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format != fmt:
                raise ImageRejected("This file does not look like the image type its name says.")
            w, h = probe.size
            if w * h > MAX_PIXELS:
                raise ImageRejected("This image is too large.")
        img: Image.Image = Image.open(io.BytesIO(data))
        if fmt == "GIF" and getattr(img, "n_frames", 1) > 1:
            return _clean_animation(img)
        img.load()
    except ImageRejected:
        raise
    except Exception:  # Pillow raises many kinds for damaged or hostile files
        raise ImageRejected("This image is damaged or can't be read.") from None
    img = ImageOps.exif_transpose(img) or img
    if max(img.size) > MAX_EDGE:
        img.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    if fmt == "JPEG" and img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "P":
        img = img.convert("RGBA")
    # A fresh image holding only the pixels: its info (exif, icc, xmp, comments) is empty.
    clean = Image.new(img.mode, img.size)
    clean.paste(img)
    out = io.BytesIO()
    if fmt == "JPEG":
        clean.save(out, "JPEG", quality=90, optimize=True)
    elif fmt == "PNG":
        clean.save(out, "PNG", optimize=True)
    elif fmt == "WEBP":
        clean.save(out, "WEBP", quality=90)
    else:
        clean.save(out, "GIF")
    return out.getvalue()


def _clean_animation(img: object) -> bytes:
    """An animated GIF keeps its frames and timing, nothing else."""
    from PIL import Image, ImageSequence

    assert isinstance(img, Image.Image)
    frames = [f.copy() for f in ImageSequence.Iterator(img)]
    if max(img.size) > MAX_EDGE:
        raise ImageRejected("This animated image is too large.")
    out = io.BytesIO()
    frames[0].save(
        out,
        "GIF",
        save_all=True,
        append_images=frames[1:],
        loop=img.info.get("loop", 0),
        duration=img.info.get("duration", 100),
    )
    return out.getvalue()
