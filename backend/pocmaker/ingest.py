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
        rows = list(csv.reader(io.StringIO(path.read_text(errors="replace")), delimiter="\t" if ext == ".tsv" else ","))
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
    res = await llm.chat("vision", [{"role": "user", "content": content}], max_tokens=1500)
    return res.content


async def ingest(llm: LLM, project_dir: Path, filename: str, data: bytes, mime: str | None = None) -> Attachment:
    uploads = project_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    safe = Path(filename).name.replace(" ", "_") or "upload"
    dest = uploads / safe
    i = 1
    while dest.exists():
        dest = uploads / f"{Path(safe).stem}_{i}{Path(safe).suffix}"
        i += 1
    dest.write_bytes(data)
    mime = mime or mimetypes.guess_type(safe)[0] or "application/octet-stream"
    kind = classify(safe, mime)
    att = Attachment(filename=safe, mime=mime, kind=kind, size=len(data), path=str(dest.relative_to(project_dir)))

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
                att.preview = str(thumb.relative_to(project_dir))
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
                att.preview = str(frames[0].relative_to(project_dir))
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
    att.digest = _clip(att.digest)
    return att
