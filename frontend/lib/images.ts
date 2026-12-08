// Prepare a photo or screenshot before it is uploaded: scale it down and re-encode it from
// its pixels. Drawing to a canvas keeps only the picture, so EXIF (GPS position, camera,
// time) never leaves the device. The server cleans every image again: this is a courtesy
// that also makes uploads smaller, not the check that counts.

const MAX_EDGE = 2576; // Claude's high-resolution limit; the server applies the same cap
const REENCODE_ABOVE = 4_000_000; // PNG/WebP screenshots under this are sent as they are
const TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);

function stamp(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

/** A pasted image has a generic name ("image.png"); give it a useful one. */
export function namePasted(file: File, index: number): File {
  if (!file.type.startsWith("image/") || !/^image\.\w+$/i.test(file.name)) return file;
  const ext = file.name.split(".").pop() ?? "png";
  return new File([file], `pasted-${stamp()}${index ? `-${index + 1}` : ""}.${ext}`, { type: file.type });
}

export async function prepareImage(file: File): Promise<File> {
  if (!TYPES.has(file.type) || typeof createImageBitmap !== "function") return file;
  let bitmap: ImageBitmap;
  try {
    // "from-image" applies the EXIF orientation, so the photo stays upright once it's gone.
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    return file; // the server will say what's wrong with it
  }
  try {
    const long = Math.max(bitmap.width, bitmap.height);
    const mustShrink = long > MAX_EDGE;
    // Photos (JPEG) carry EXIF: always re-encoded. Screenshots only when big.
    if (file.type !== "image/jpeg" && !mustShrink && file.size <= REENCODE_ABOVE) return file;
    const scale = mustShrink ? MAX_EDGE / long : 1;
    const w = Math.max(1, Math.round(bitmap.width * scale));
    const h = Math.max(1, Math.round(bitmap.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) return file;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(bitmap, 0, 0, w, h);
    const quality = file.type === "image/png" ? undefined : 0.85;
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, file.type, quality));
    if (!blob || blob.type !== file.type) return file; // the browser can't write this type
    return new File([blob], file.name, { type: file.type, lastModified: Date.now() });
  } finally {
    bitmap.close();
  }
}
