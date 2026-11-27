"""Zip uploads: safe extraction, per-file ingestion, digest budget, staging into the POC workspace."""

import io
import zipfile
from types import SimpleNamespace as NS

from docx import Document
from PIL import Image

from pocmaker.domain import Project
from pocmaker.ingest import ingest_archive
from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop
from pocmaker.workspace import Workspace
from tests.test_core import FakeLLM


def make_zip() -> bytes:
    doc = Document()
    doc.add_paragraph("Claims process: adjusters review FNOL forms within 48 hours.")
    dbuf = io.BytesIO(); doc.save(dbuf)
    img = io.BytesIO(); Image.new("RGB", (40, 30), "navy").save(img, "PNG")
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("nested_note.txt", "inside the nested zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Project X/specs/process.docx", dbuf.getvalue())
        z.writestr("Project X/data/claims.csv", "id,amount\n1,1200\n2,560\n")
        z.writestr("Project X/readme.md", "# Project X\nA claims triage idea.")
        z.writestr("Project X/screens/mock.png", img.getvalue())
        z.writestr("Project X/archive/old.zip", inner.getvalue())
        z.writestr("__MACOSX/Project X/._readme.md", "junk")
        z.writestr("Project X/.DS_Store", "junk")
        z.writestr("Project X/~$process.docx", "office lock file")
        z.writestr("../escape.txt", "path trick")
    return buf.getvalue()


async def test_zip_is_unpacked_safely_and_every_document_read(tmp_path):
    atts = await ingest_archive(FakeLLM(), tmp_path, "Project X.zip", make_zip())
    archive, members = atts[0], atts[1:]
    assert archive.kind == "archive"
    names = sorted(a.filename for a in members if a.kind != "archive")
    assert names == ["Project X/archive/old.zip/nested_note.txt", "Project X/data/claims.csv",
                     "Project X/readme.md", "Project X/screens/mock.png", "Project X/specs/process.docx"]
    nested = next(a for a in members if a.kind == "archive")
    assert nested.meta["archive"] == archive.id  # the inner zip belongs to the outer one
    assert all(a.meta.get("archive") in (archive.id, nested.id) for a in members)
    assert next(a for a in members if a.filename.endswith("nested_note.txt")).meta["archive"] == nested.id
    docx = next(a for a in members if a.filename.endswith("process.docx"))
    assert "FNOL" in docx.digest and (tmp_path / docx.meta["text_path"]).read_text().count("FNOL") == 1
    assert "escape.txt (unsafe path)" in " ".join(archive.meta["skipped"])
    assert not (tmp_path.parent / "escape.txt").exists()
    assert "junk" not in " ".join(a.digest for a in members)
    assert "Project X/data/claims.csv" in archive.digest  # the archive digest is the contents index


async def test_many_files_share_a_digest_budget_and_reach_the_workspace(tmp_path, monkeypatch):
    atts = await ingest_archive(FakeLLM(), tmp_path / "proj", "Project X.zip", make_zip())
    for i in range(300):  # pretend the zip held 300 long documents
        a = atts[1].model_copy(update={"id": f"att_{i}", "digest": "x" * 12_000})
        atts.append(a)
    p = Project(attachments=atts)
    orch = Orchestrator.__new__(Orchestrator)
    digests = orch.attachment_digests(p)
    assert len(digests) < 260_000  # bounded no matter how many files
    assert digests.startswith("### Project X.zip (archive)")

    p2 = Project(attachments=(await ingest_archive(FakeLLM(), tmp_path / "proj2", "Project X.zip", make_zip())))
    ws = Workspace(tmp_path / "ws")
    fake_orch = NS(store=NS(dir=lambda pid: tmp_path / "proj2"))
    note = develop.stage_user_files(fake_orch, p2, ws)
    assert note and "Copied 5" in note
    assert (ws.root / "data/uploads/Project_X/Project X/specs/process.docx").is_file() or \
        any(f.endswith("process.docx") for f in [str(x) for x in (ws.root / "data/uploads").rglob("*")])
    assert any(str(x).endswith("process.docx.txt") for x in (ws.root / "data/uploads/_text").rglob("*"))
    rows = [l for l in (ws.root / "data/uploads/INDEX.md").read_text().splitlines() if l.startswith("| data/uploads/")]
    assert len(rows) == 5
    assert not any(f.startswith("data/uploads") for f in ws.tree())  # keeps the code listing readable
    assert "data/uploads/" in develop.files_index(p2)


def test_api_message_with_zip_shows_one_chip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    from pocmaker import config
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as c:
        api.state["orch"].llm = FakeLLM()
        api.state["orch"].run = lambda pid, step: None  # don't start the pipeline
        pid = c.post("/api/projects", json={}).json()["id"]
        r = c.post(f"/api/projects/{pid}/messages", data={"text": "Here are the docs"},
                   files=[("files", ("Project X.zip", make_zip(), "application/zip"))]).json()
        assert len(r["attachments"]) == 7  # the archive, the nested zip and the 5 documents
        assert len(r["message"]["attachments"]) == 1  # the chat shows the zip only
    config.get_settings.cache_clear()
