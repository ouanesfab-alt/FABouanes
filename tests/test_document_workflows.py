import io
import json
import re
from types import SimpleNamespace

import pytest

from app.utils import tool_pages


@pytest.fixture
def library(tmp_path, monkeypatch):
    folders = SimpleNamespace(notes_dir=tmp_path / "notes", pdf_reader_dir=tmp_path / "pdf")
    folders.notes_dir.mkdir()
    folders.pdf_reader_dir.mkdir()
    monkeypatch.setattr(tool_pages, "paths", folders)
    monkeypatch.setattr(tool_pages, "ensure_runtime_dirs", lambda: None)
    return folders


def test_legacy_note_migrates_once_and_stays_deleted(library):
    legacy = library.notes_dir / "bloc_note.txt"
    legacy.write_text("Ancienne note", encoding="utf-8")
    note, = tool_pages.list_user_notes()
    assert note["content"] == "Ancienne note"
    assert legacy.with_suffix(".txt.bak").read_text(encoding="utf-8") == note["content"]
    assert tool_pages.delete_user_note(note["id"])
    assert tool_pages.list_user_notes() == []


@pytest.mark.parametrize("damaged", [b"null", b"[]", b"{", b"\xff"])
def test_bad_file_does_not_hide_valid_notes(library, damaged):
    valid = tool_pages.create_user_note("Inventaire", "Stock vérifié")
    broken = library.notes_dir / "note_damaged.json"
    broken.write_bytes(damaged)
    assert tool_pages.list_user_notes() == [valid]
    assert tool_pages.get_user_note("damaged") is None
    assert broken.read_bytes() == damaged


def test_damaged_main_note_is_not_replaced_by_welcome(library):
    main = library.notes_dir / "note_main.json"
    main.write_bytes(b'{"content":')
    assert tool_pages.list_user_notes() == []
    assert main.read_bytes() == b'{"content":'


def test_note_history_keeps_latest_fifteen_changes(library):
    for version in range(18):
        tool_pages.save_user_note("daily", "Clôture", str(version))
    tool_pages.save_user_note("daily", "Épinglée", "17", pinned=True)
    history = library.notes_dir / "history"
    contents = [json.loads(path.read_text(encoding="utf-8"))["content"] for path in sorted(history.glob("*.json"))]
    assert contents == [str(version) for version in range(2, 17)]
    assert tool_pages.get_user_note("daily")["content"] == "17"
    assert tool_pages.delete_user_note("daily")
    assert not list(history.iterdir())
    assert not tool_pages.delete_user_note("daily")


def test_interrupted_upload_keeps_original_pdf(library):
    class Interrupted(io.BytesIO):
        def read(self, size=-1):
            if self.tell():
                raise OSError("transfert interrompu")
            return super().read(4)

    original = library.pdf_reader_dir / "bon.pdf"
    original.write_bytes(b"%PDF-1.4 original")
    upload = SimpleNamespace(filename=original.name, file=Interrupted(b"%PDF-1.4 nouveau"))
    with pytest.raises(OSError, match="interrompu"):
        tool_pages.save_pdf_reader_upload(upload)
    assert original.read_bytes() == b"%PDF-1.4 original"
    assert list(library.pdf_reader_dir.iterdir()) == [original]


@pytest.mark.integration
def test_note_and_pdf_http_lifecycle(erp_client, library):
    page = erp_client.get("/notes")
    assert page.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    form = {"csrf_token": token}
    for operation in ("save", "delete"):
        assert erp_client.post("/notes/api/" + operation, data=form).status_code == 400
    note = erp_client.post("/notes/api/create", data={**form, "title": "Bon", "content": "A"}).json()["note"]
    update = {**form, "id": note["id"], "title": "Réception", "content": "B", "pinned": "on"}
    saved = erp_client.post("/notes/api/save", data=update).json()["note"]
    assert saved["pinned"] is True
    assert tool_pages.get_user_note(note["id"]) == saved
    assert erp_client.post("/notes/api/delete", data=update).json()["success"]
    assert tool_pages.get_user_note(note["id"]) is None
    data = b"%PDF-1.4\n%%EOF"
    uploaded = erp_client.post("/bons", data=form, files={"pdf_file": ("Bon.PDF", data, "application/pdf")})
    assert uploaded.status_code == 303
    assert tool_pages.list_pdf_reader_files() == ["Bon.PDF"]
    assert erp_client.get("/bons/file/Bon.PDF").content == data
    deleted = erp_client.post("/bons", data={**form, "action": "delete", "filename": "Bon.PDF"})
    assert deleted.status_code == 303
    assert erp_client.get("/bons/file/Bon.PDF").status_code == 404
