"""Turn any upload into a text digest the agents can read.

text/code/markdown -> text; PDF -> text per page; docx -> paragraphs + tables; pptx -> slide text + notes;
xlsx/csv -> sheet previews; images -> vision-model description (or basic metadata); video -> keyframes
described by the vision model; audio -> metadata (transcription can be added as a role later).
"""

from __future__ import annotations

import csv
import io
import logging
import mimetypes
from pathlib import Path

from .domain import Attachment
from .llm import LLM, image_part

log = logging.getLogger(__name__)

MAX_DIGEST = 12_000
TEXT_EXT = {".txt", ".md", ".markdown", ".rst", ".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".log"}
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".cpp", ".c", ".h", ".cs", ".rb", ".php", ".sql", ".sh", ".ipynb"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}

VISION_PROMPT = (
    "You are helping scope a software proof-of-concept. Describe this image precisely: what it shows, any UI "
    "layout, text (transcribe it), diagrams, data, branding and visual style. Be concrete; no preamble."
)


def classify(filename: str, mime: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext in {".docx", ".doc", ".odt", ".rtf"}:
        return "document"
    if ext in {".pptx", ".ppt", ".odp", ".key"}:
        return "presentation"
    if ext in {".xlsx", ".xls", ".csv", ".tsv", ".ods"}:
        return "spreadsheet"
    if ext in IMAGE_EXT or mime.startswith("image/"):
        return "image"
    if ext in VIDEO_EXT or mime.startswith("video/"):
        return "video"
    if ext in AUDIO_EXT or mime.startswith("audio/"):
        return "audio"
    if ext in CODE_EXT:
        return "code"
    if ext in TEXT_EXT or mime.startswith("text/"):
        return "text"
    return "other"


def _clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_DIGEST else text[:MAX_DIGEST] + f"\n...[truncated, {len(text)} chars total]"


def _pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages = [f"--- page {i + 1} ---\n{(pg.extract_text() or '').strip()}" for i, pg in enumerate(reader.pages)]
    return "\n".join(pages)


def _docx(path: Path) -> str:
    import docx

    d = docx.Document(str(path))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for ti, table in enumerate(d.tables):
        parts.append(f"--- table {ti + 1} ---")
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _pptx(path: Path) -> str:
    from pptx import Presentation

    prs = Presentation(str(path))
    out = []
    for i, slide in enumerate(prs.slides, 1):
        texts = [sh.text_frame.text for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        notes = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""
        out.append(f"--- slide {i} ---\n" + "\n".join(texts) + (f"\n[notes] {notes}" if notes.strip() else ""))
    return "\n".join(out)


def _sheet(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in {".csv", ".tsv"}:
        rows = list(csv.reader(io.StringIO(path.read_text(errors="replace", encoding="utf-8")), delimiter="\t" if ext == ".tsv" else ","))
        head = rows[:30]
        return f"{len(rows)} rows. First rows:\n" + "\n".join(" | ".join(r) for r in head)
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append(f"--- sheet {ws.title} ({ws.max_row} rows x {ws.max_column} cols) ---")
        for r, row in enumerate(ws.iter_rows(values_only=True)):
            if r >= 25:
                break
            out.append(" | ".join("" if v is None else str(v) for v in row))
    return "\n".join(out)


def _thumbnail(src: Path, dest: Path, size: int = 480) -> Path | None:
    try:
        from PIL import Image

        with Image.open(src) as im:
            im.thumbnail((size, size))
            im.convert("RGB").save(dest, "JPEG", quality=80)
        return dest
    except Exception as e:
        log.warning("thumbnail failed for %s: %s", src, e)
        return None


def _video_frames(path: Path, out_dir: Path, n: int = 6) -> tuple[list[Path], dict]:
    import cv2

    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    meta = {"frames": total, "fps": round(fps, 2), "duration_s": round(total / fps, 1) if fps else None}
    frames: list[Path] = []
    if total <= 0:
        cap.release()
        return frames, meta
    for k in range(n):
        idx = int((k + 0.5) * total / n)
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok:
            continue
        f = out_dir / f"{path.stem}_frame{k + 1}.jpg"
        h, w = frame.shape[:2]
        scale = 768 / max(h, w)
        if scale < 1:
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)))
        cv2.imwrite(str(f), frame)
        frames.append(f)
    cap.release()
    return frames, meta


async def _describe_images(llm: LLM, images: list[Path], prompt: str) -> str:
    if not llm.supports_vision("vision"):
        return ""
    content = [{"type": "text", "text": prompt}] + [image_part(p, "image/jpeg" if p.suffix == ".jpg" else mimetypes.guess_type(p.name)[0] or "image/png") for p in images]
    res = await llm.chat("vision", [{"role": "user", "content": content}], max_tokens=1500, purpose="ingest:describe-images")
    return res.content


async def ingest(llm: LLM, project_dir: Path, filename: str, data: bytes, mime: str | None = None, *,
                 subdir: str | None = None, display_name: str | None = None) -> Attachment:
    """Save one file under uploads/ (or uploads/<subdir>/ for files from an archive) and extract its text.

    The full extracted text is also written to text/<same path>.txt (att.meta["text_path"]) so the build can give
    coding agents the whole document; `digest` is the clipped version agents read in prompts."""
    uploads = project_dir / "uploads"
    base = uploads / subdir if subdir else uploads
    base.mkdir(parents=True, exist_ok=True)
    safe = Path(filename).name.replace(" ", "_") or "upload"
    dest = base / safe
    i = 1
    while dest.exists():
        dest = base / f"{Path(safe).stem}_{i}{Path(safe).suffix}"
        i += 1
    dest.write_bytes(data)
    mime = mime or mimetypes.guess_type(safe)[0] or "application/octet-stream"
    kind = classify(safe, mime)
    att = Attachment(filename=display_name or safe, mime=mime, kind=kind, size=len(data),
                     path=dest.relative_to(project_dir).as_posix())

    try:
        if kind in {"text", "code"}:
            att.digest = data.decode("utf-8", errors="replace")
        elif kind == "pdf":
            att.digest = _pdf(dest)
        elif kind == "document":
            att.digest = _docx(dest) if dest.suffix.lower() == ".docx" else "(legacy document format; convert to .docx for full text)"
        elif kind == "presentation":
            att.digest = _pptx(dest) if dest.suffix.lower() == ".pptx" else "(legacy presentation; convert to .pptx for full text)"
        elif kind == "spreadsheet":
            att.digest = _sheet(dest)
        elif kind == "image":
            thumb = _thumbnail(dest, uploads / f"{dest.stem}.thumb.jpg")
            if thumb:
                att.preview = thumb.relative_to(project_dir).as_posix()
            try:
                desc = await _describe_images(llm, [thumb or dest], VISION_PROMPT)
            except Exception as e:
                desc, att.meta["vision_error"] = "", str(e)[:200]
            att.digest = desc or f"Image {safe} ({len(data)} bytes); no vision model available to describe it."
        elif kind == "video":
            frames_dir = uploads / f"{dest.stem}_frames"
            frames_dir.mkdir(exist_ok=True)
            frames, meta = _video_frames(dest, frames_dir)
            att.meta.update(meta)
            if frames:
                att.preview = frames[0].relative_to(project_dir).as_posix()
            try:
                desc = await _describe_images(
                    llm, frames, "These are keyframes in order from a video the user shared to explain a POC. "
                    "Describe what the video shows and demonstrates, frame by frame, then summarise."
                )
            except Exception as e:
                desc, att.meta["vision_error"] = "", str(e)[:200]
            att.digest = desc or f"Video {safe}: {meta}. {len(frames)} keyframes extracted; no vision model to describe them."
        elif kind == "audio":
            att.digest = f"Audio file {safe} ({len(data)} bytes). Transcription not configured yet."
        else:
            att.digest = f"Binary file {safe} ({mime}, {len(data)} bytes)."
    except Exception as e:
        log.exception("ingest failed for %s", safe)
        att.digest = f"Could not extract {safe}: {e}"
        att.meta["error"] = str(e)[:300]
    # A failed extraction has no text: its error message must not be handed to agents as the document's content.
    if (kind in {"text", "code", "pdf", "document", "presentation", "spreadsheet"} and att.digest.strip()
            and not att.meta.get("error")):
        text_file = project_dir / "text" / dest.relative_to(uploads).with_suffix(dest.suffix + ".txt")
        text_file.parent.mkdir(parents=True, exist_ok=True)
        text_file.write_text(att.digest, encoding="utf-8")
        att.meta["text_path"] = text_file.relative_to(project_dir).as_posix()
        att.meta["text_chars"] = len(att.digest)
    att.digest = _clip(att.digest)
    return att


# ---------- archives ----------

MAX_ARCHIVE_FILES = 400  # documents read from one archive
MAX_ARCHIVE_BYTES = 500 * 1024 * 1024  # total uncompressed
MAX_MEMBER_BYTES = 100 * 1024 * 1024  # one file
MAX_RATIO = 200  # compression ratio above which a big member is treated as a zip bomb
JUNK = ("__MACOSX/", ".DS_Store", "Thumbs.db", "desktop.ini")


def is_archive(filename: str, mime: str | None) -> bool:
    return Path(filename).suffix.lower() == ".zip" or (mime or "") in {"application/zip", "application/x-zip-compressed"}


async def ingest_archive(llm: LLM, project_dir: Path, filename: str, data: bytes, progress=None,
                         _depth: int = 0, _budget: dict[str, int] | None = None) -> list[Attachment]:
    """Unpack a .zip safely and ingest every document in it.

    Returns [archive attachment, *member attachments]. Members keep their folder path (as filename and under
    uploads/<archive>/...), carry meta["archive"] = archive id, and nested zips are unpacked one level deep.
    Skips junk (__MACOSX, .DS_Store, Office lock files), encrypted members, path tricks and zip bombs.
    The file and byte limits cover the whole upload: nested zips draw from the same budget as their parent."""
    import zipfile

    budget = _budget if _budget is not None else {"files": MAX_ARCHIVE_FILES, "bytes": MAX_ARCHIVE_BYTES}

    safe = Path(filename).name.replace(" ", "_") or "archive.zip"
    uploads = project_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    stem = Path(safe).stem
    folder, i = stem, 1
    while (uploads / folder).exists() or (uploads / f"{folder}.zip").exists():
        folder, i = f"{stem}_{i}", i + 1
    zpath = uploads / f"{folder}.zip"
    zpath.write_bytes(data)
    archive = Attachment(filename=Path(filename).name or safe, mime="application/zip", kind="archive", size=len(data),
                         path=zpath.relative_to(project_dir).as_posix())
    members: list[Attachment] = []
    skipped: list[str] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        archive.digest = f"Could not open {safe}: {e}"
        archive.meta["error"] = str(e)[:300]
        return [archive]

    infos = [zi for zi in zf.infolist() if not zi.is_dir()]
    readable = []
    for zi in infos:
        name = zi.filename.replace("\\", "/")
        parts = [x for x in name.split("/") if x not in ("", ".")]
        base = parts[-1] if parts else ""
        if not parts or any(j in name for j in JUNK) or base.startswith(("~$", "._")) or base.startswith("."):
            continue
        if ".." in parts or name.startswith("/") or ":" in parts[0]:
            skipped.append(f"{name} (unsafe path)")
            continue
        if zi.flag_bits & 0x1:
            skipped.append(f"{name} (encrypted)")
            continue
        if zi.file_size > MAX_MEMBER_BYTES or (zi.compress_size and zi.file_size > 10 * 1024 * 1024
                                               and zi.file_size / zi.compress_size > MAX_RATIO):
            skipped.append(f"{name} (too large: {zi.file_size} bytes)")
            continue
        if budget["files"] <= 0 or zi.file_size > budget["bytes"]:
            skipped.append(f"{name} (archive limit reached)")
            continue
        budget["files"] -= 1
        budget["bytes"] -= zi.file_size
        readable.append((zi, "/".join(parts)))

    for n, (zi, inner) in enumerate(readable, 1):
        if progress:
            progress(f"Reading {safe}: {n}/{len(readable)} {inner}")
        try:
            blob = zf.read(zi)
        except Exception as e:  # corrupt member: note it and carry on
            skipped.append(f"{inner} (could not read: {e})")
            continue
        sub = "/".join([folder, *inner.split("/")[:-1]])
        if is_archive(inner, None) and _depth < 1:
            nested = await ingest_archive(llm, project_dir, Path(inner).name, blob, progress, _depth + 1, budget)
            for a in nested:
                a.meta.setdefault("archive", archive.id)
                if a.kind != "archive":
                    a.filename = f"{inner}/{a.filename}"
            members += nested
            continue
        att = await ingest(llm, project_dir, Path(inner).name, blob, None, subdir=sub, display_name=inner)
        att.meta["archive"] = archive.id
        att.meta["archive_path"] = inner
        members.append(att)

    kinds: dict[str, int] = {}
    for a in members:
        kinds[a.kind] = kinds.get(a.kind, 0) + 1
    tree = "\n".join(f"- {a.filename} ({a.kind}, {a.size:,} bytes)" for a in members if a.kind != "archive")
    archive.digest = _clip(
        f"Archive {archive.filename}: {len(members)} files read ("
        + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])) + ")"
        + (f", {len(skipped)} skipped" if skipped else "") + f".\n\nContents:\n{tree}"
        + ("\n\nSkipped:\n" + "\n".join(f"- {x}" for x in skipped[:50]) if skipped else ""))
    archive.meta.update({"files": len(members), "kinds": kinds, "skipped": skipped[:200],
                         "children": [a.id for a in members]})
    return [archive, *members]
