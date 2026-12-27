"""Unit and integration tests for FABouanes Google Agenda (/agenda) and Assistant IA integration."""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.utils import tool_pages


@pytest.fixture
def agenda_store(tmp_path, monkeypatch):
    folders = SimpleNamespace(notes_dir=tmp_path / "notes", pdf_reader_dir=tmp_path / "pdf")
    folders.notes_dir.mkdir()
    folders.pdf_reader_dir.mkdir()
    monkeypatch.setattr(tool_pages, "paths", folders)
    monkeypatch.setattr(tool_pages, "ensure_runtime_dirs", lambda: None)
    return folders


def test_agenda_validation_duration_allday_location(agenda_store):
    ev = tool_pages.create_user_note(
        "Livraison maïs",
        "Préparer 40 sacs",
        "yellow",
        date="2026-12-28",
        time_str="09:30",
        duration=90,
        all_day=False,
        location="Entrepôt Est",
        category="LIVRAISON",
        priority="HIGH",
        recurrence="WEEKLY",
        pinned=True,
        done=False,
    )
    assert ev["date"] == "2026-12-28"
    assert ev["time"] == "09:30"
    assert ev["duration"] == 90
    assert ev["all_day"] is False
    assert ev["location"] == "Entrepôt Est"
    assert ev["category"] == "livraison"
    assert ev["priority"] == "high"
    assert ev["recurrence"] == "weekly"
    assert tool_pages.get_user_note(ev["id"]) == ev

    # All-day clears time explicitly
    ad = tool_pages.create_user_note("Inventaire", date="2026-12-29", time_str="10:00", all_day=True)
    assert ad["all_day"] is True
    assert ad["time"] == ""

    # Validation errors
    with pytest.raises(ValueError, match="Date"):
        tool_pages.create_user_note("Bad date", date="28/12/2026")
    with pytest.raises(ValueError, match="calendaire"):
        tool_pages.create_user_note("Bad cal", date="2026-02-30")
    with pytest.raises(ValueError, match="Heure"):
        tool_pages.create_user_note("Bad time", time_str="25:00")
    with pytest.raises(ValueError, match="durée"):
        tool_pages.create_user_note("Too short", duration=2)
    with pytest.raises(ValueError, match="Durée"):
        tool_pages.create_user_note("Non int", duration="abc")
    with pytest.raises(ValueError, match="lieu"):
        tool_pages.create_user_note("Long loc", location="x" * 201)
    with pytest.raises(ValueError, match="titre"):
        tool_pages.create_user_note("x" * 201)

    fallback = tool_pages.create_user_note("Fallback", color="gray", category="unknown", priority="max", recurrence="decade")
    assert fallback["color"] == "black"
    assert fallback["category"] == "general"
    assert fallback["priority"] == "normal"
    assert fallback["recurrence"] == "none"


def test_agenda_partial_save_preserves_omitted_fields(agenda_store):
    ev = tool_pages.create_user_note(
        "Rappel paiement",
        "Appeler client",
        "mint",
        date="2026-12-30",
        time_str="14:15",
        duration=45,
        location="Alger",
        category="paiement",
        priority="high",
        recurrence="monthly",
        pinned=True,
    )
    updated = tool_pages.save_user_note(ev["id"], done=True)
    assert updated["done"] is True
    assert updated["title"] == "Rappel paiement"
    assert updated["duration"] == 45
    assert updated["location"] == "Alger"
    assert updated["date"] == "2026-12-30"
    assert updated["time"] == "14:15"
    assert updated["recurrence"] == "monthly"


def test_agenda_summary_and_corrupted_disk_metadata(agenda_store):
    notes = [
        {"date": "2026-12-20", "done": False},
        {"date": "2026-12-20", "done": True},
        {"date": "2026-12-27", "done": False},
        {"date": "2026-12-29", "done": False},
    ]
    summary = tool_pages.compute_agenda_summary(notes, today_iso="2026-12-27")
    assert summary["today"] == 1 and summary["overdue"] == 1 and summary["upcoming"] == 1 and summary["done"] == 1

    bad = agenda_store.notes_dir / "note_bad.json"
    bad.write_text('{"id":"bad","date":"oops","time":"99:99","duration":-5,"color":"gray"}', encoding="utf-8")
    loaded = tool_pages.get_user_note("bad")
    assert loaded is not None
    assert loaded["date"] == "" and loaded["time"] == "" and loaded["duration"] == 60 and loaded["color"] == "black"


@pytest.mark.integration
def test_agenda_http_routes_and_old_notes_removed(erp_client, agenda_store):
    # Old /notes route is completely gone
    assert erp_client.get("/notes").status_code == 404

    page = erp_client.get("/agenda")
    assert page.status_code == 200
    assert "gcalTimeView" in page.text
    assert "bloc-note" not in page.text.lower()
    assert "bg-light" not in page.text

    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    assert erp_client.post("/agenda/api/create", data={"csrf_token": token, "title": "Bad", "date": "2026-02-30"}).status_code == 400
    assert erp_client.post("/agenda/api/create", data={"csrf_token": token, "title": "Bad", "duration": "9999"}).status_code == 400

    res = erp_client.post(
        "/agenda/api/create",
        data={
            "csrf_token": token,
            "title": "Réception soja",
            "content": "20 sacs",
            "location": "Dépôt Nord",
            "color": "mint",
            "date": "2026-12-29",
            "time": "08:45",
            "duration": "120",
            "all_day": "false",
            "category": "fournisseur",
            "priority": "high",
            "recurrence": "weekly",
        },
    )
    assert res.status_code == 200
    ev = res.json()["event"]
    assert ev["duration"] == 120 and ev["location"] == "Dépôt Nord" and ev["recurrence"] == "weekly"

    done = erp_client.post("/agenda/api/save", data={"csrf_token": token, "id": ev["id"], "done": "true"}).json()["event"]
    assert done["done"] is True and done["duration"] == 120 and done["location"] == "Dépôt Nord"

    sum_res = erp_client.get("/agenda/api/summary")
    assert sum_res.status_code == 200 and sum_res.json()["success"] is True

    with patch("app.modules.reports.web.get_current_user", return_value=None):
        assert erp_client.get("/agenda/api/summary").status_code == 401

    assert erp_client.post("/agenda/api/delete", data={"csrf_token": token, "id": ev["id"]}).json()["success"] is True


@pytest.mark.asyncio
async def test_assistant_agenda_tools_and_intent(agenda_store):
    from app.modules.assistant.intent import detect_query_domains
    from app.modules.assistant.rag import search_user_notes
    from app.modules.assistant.tool_actions_tools import handle_tools

    assert "notes" in detect_query_domains("ajoute un rdv dans mon agenda demain")

    created = await handle_tools(
        "create_user_note",
        {
            "title": "RDV Client Amine",
            "content": "Livraison 50kg",
            "date": "2026-12-30",
            "time": "09:15",
            "category": "client",
            "priority": "high",
            "recurrence": "monthly",
        },
        None,
    )
    ev = created["note"]
    assert ev["date"] == "2026-12-30" and ev["recurrence"] == "monthly"

    hits = search_user_notes("2026-12-30 client", limit=3)
    assert any(h["id"] == ev["id"] for h in hits)

    updated = await handle_tools("save_user_note", {"note_id": ev["id"], "done": True}, None)
    assert updated["note"]["done"] is True and updated["note"]["date"] == "2026-12-30"

    # Google Tasks creation & update via Assistant IA
    assert "notes" in detect_query_domains("ajoute une tâche todo dans mes tâches")
    ai_task = await handle_tools(
        "create_user_note",
        {
            "kind": "task",
            "title": "Préparer commande Nord",
            "content": "Vérifier stock soja",
            "task_list": "Livraisons",
            "starred": True,
            "subtasks": [{"title": "Peser sacs", "done": False}],
            "date": "2026-12-31",
            "location": "Dépôt Nord",
            "duration": 45,
            "all_day": True,
            "pinned": False,
            "done": False,
        },
        None,
    )
    tk = ai_task["note"]
    assert tk["kind"] == "task" and tk["task_list"] == "Livraisons" and tk["starred"] is True
    assert len(tk["subtasks"]) == 1 and tk["duration"] == 45

    tk_upd = await handle_tools(
        "save_user_note",
        {
            "note_id": tk["id"],
            "kind": "task",
            "task_list": "Urgences",
            "starred": False,
            "all_day": False,
            "duration": 30,
            "location": "Alger",
            "subtasks": [{"title": "Peser sacs", "done": True}],
        },
        None,
    )
    assert tk_upd["note"]["task_list"] == "Urgences" and tk_upd["note"]["starred"] is False
    assert tk_upd["note"]["subtasks"][0]["done"] is True and tk_upd["note"]["duration"] == 30


def test_agenda_storage_welcome_history_rotation_and_guards(agenda_store):
    # First run creates welcome event + marker
    first = tool_pages.list_user_notes()
    assert len(first) == 1 and first[0]["id"] == "main"
    assert (agenda_store.notes_dir / tool_pages._NOTES_INIT_MARKER).exists()

    # Corrupted JSON file is skipped safely
    (agenda_store.notes_dir / "note_corrupt.json").write_text("{not-json", encoding="utf-8")
    (agenda_store.notes_dir / "note_list.json").write_text("[]", encoding="utf-8")
    assert all(n["id"] not in {"corrupt", "list"} for n in tool_pages.list_user_notes())
    assert tool_pages.get_user_note("") is None
    assert tool_pages.get_user_note("corrupt") is None
    assert tool_pages.get_user_note("absent_xyz") is None
    assert tool_pages.delete_user_note("") is False
    assert tool_pages.delete_user_note("absent_xyz") is False
    assert tool_pages._safe_updated_at({"updated_at": "bad"}) == 0.0

    # Validation guards on save_user_note
    with pytest.raises(ValueError, match="ID"):
        tool_pages.save_user_note("", title="x")
    with pytest.raises(ValueError, match="illisible"):
        tool_pages.save_user_note("corrupt", title="x")
    with pytest.raises(ValueError, match="description"):
        tool_pages.create_user_note("Long", content="a" * (tool_pages.MAX_NOTE_CONTENT_LEN + 1))

    # History backup & rotation (keeps max 15) + scoped delete cleanup
    ev = tool_pages.create_user_note("Hist", content="v0", date="2026-12-28")
    other = tool_pages.create_user_note("Other", content="o0", date="2026-12-28")
    tool_pages.save_user_note(other["id"], content="o1")
    for i in range(1, 18):
        tool_pages.save_user_note(ev["id"], content=f"v{i}")

    history_dir = agenda_store.notes_dir / "history"
    ev_hist = tool_pages._note_history_files(history_dir, ev["id"])
    other_hist = tool_pages._note_history_files(history_dir, other["id"])
    assert len(ev_hist) == 15
    assert len(other_hist) == 1

    assert tool_pages.delete_user_note(ev["id"]) is True
    assert tool_pages._note_history_files(history_dir, ev["id"]) == []
    assert len(tool_pages._note_history_files(history_dir, other["id"])) == 1

    # Summary handles undated events
    summary = tool_pages.compute_agenda_summary([{"date": "", "done": False}], today_iso="2026-12-27")
    assert summary["undated"] == 1 and summary["open"] == 1


@pytest.mark.integration
def test_agenda_http_error_and_auth_branches(erp_client, agenda_store):
    page = erp_client.get("/agenda")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    with patch("app.modules.reports.web.get_current_user", return_value=None):
        assert erp_client.get("/agenda", follow_redirects=False).status_code == 303
        assert erp_client.post("/agenda/api/create", data={"csrf_token": token}).status_code == 401
        assert erp_client.post("/agenda/api/save", data={"csrf_token": token}).status_code == 401
        assert erp_client.post("/agenda/api/delete", data={"csrf_token": token}).status_code == 401

    assert erp_client.post("/agenda/api/save", data={"csrf_token": token}).status_code == 400
    assert erp_client.post("/agenda/api/save", data={"csrf_token": token, "id": "bad", "date": "2026-02-30"}).status_code == 400
    assert erp_client.post("/agenda/api/delete", data={"csrf_token": token}).status_code == 400

    with patch("app.modules.reports.web.create_user_note", side_effect=RuntimeError("boom")):
        assert erp_client.post("/agenda/api/create", data={"csrf_token": token, "title": "X"}).status_code == 500
    with patch("app.modules.reports.web.save_user_note", side_effect=RuntimeError("boom")):
        assert erp_client.post("/agenda/api/save", data={"csrf_token": token, "id": "x", "title": "X"}).status_code == 500
    with patch("app.modules.reports.web.delete_user_note", side_effect=RuntimeError("boom")):
        assert erp_client.post("/agenda/api/delete", data={"csrf_token": token, "id": "x"}).status_code == 500


def test_agenda_google_tasks_model_and_validation(agenda_store):
    task = tool_pages.create_user_note(
        "Relancer paiement",
        "Appeler client",
        kind="TASK",
        task_list="Clients",
        starred=True,
        subtasks=[{"title": "Préparer reçu", "done": False}, {"title": "Envoyer SMS", "done": True}, {"title": "   "}],
        date="2026-12-20",
    )
    assert task["kind"] == "task"
    assert task["task_list"] == "Clients"
    assert task["starred"] is True
    assert len(task["subtasks"]) == 2
    assert task["subtasks"][0]["title"] == "Préparer reçu"

    # Partial update preserves Google Tasks fields
    updated = tool_pages.save_user_note(task["id"], done=True)
    assert updated["done"] is True
    assert updated["kind"] == "task"
    assert updated["task_list"] == "Clients"
    assert updated["starred"] is True
    assert len(updated["subtasks"]) == 2

    # Summary tracks open/done/starred/overdue tasks separately from events
    ev = tool_pages.create_user_note("Réunion", date="2026-12-27")
    summary = tool_pages.compute_agenda_summary(
        [
            ev,
            updated,
            {"kind": "task", "done": False, "starred": True, "date": "2026-12-20"},
        ],
        today_iso="2026-12-27",
    )
    assert summary["events_total"] == 1
    assert summary["tasks_done"] == 1
    assert summary["tasks_open"] == 1
    assert summary["tasks_starred"] == 1
    assert summary["tasks_overdue"] == 1

    # Strict validation guards
    with pytest.raises(ValueError, match="liste"):
        tool_pages.create_user_note("Long list", kind="task", task_list="x" * 61)
    with pytest.raises(ValueError, match="JSON"):
        tool_pages.create_user_note("Bad subtasks", kind="task", subtasks="{not-json")
    with pytest.raises(ValueError, match="liste"):
        tool_pages.create_user_note("Non-list subtasks", kind="task", subtasks='{"a":1}')
    with pytest.raises(ValueError, match="maximal"):
        tool_pages.create_user_note("Too many", kind="task", subtasks=[{"title": f"s{i}"} for i in range(51)])


@pytest.mark.integration
def test_agenda_google_tasks_http_crud(erp_client, agenda_store):
    page = erp_client.get("/agenda")
    assert page.status_code == 200
    assert "gcalTasksPanel" in page.text
    assert "gcalTasksBoard" in page.text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    bad = erp_client.post("/agenda/api/create", data={"csrf_token": token, "title": "Bad", "kind": "task", "subtasks": "nope"})
    assert bad.status_code == 400

    res = erp_client.post(
        "/agenda/api/create",
        data={
            "csrf_token": token,
            "kind": "task",
            "title": "Facturer client B",
            "task_list": "Facturation",
            "starred": "true",
            "date": "2026-12-29",
            "subtasks": '[{"id":"a","title":"Vérifier montant","done":false}]',
        },
    )
    assert res.status_code == 200
    tk = res.json()["event"]
    assert tk["kind"] == "task" and tk["task_list"] == "Facturation" and tk["starred"] is True
    assert tk["subtasks"][0]["title"] == "Vérifier montant"

    saved = erp_client.post(
        "/agenda/api/save",
        data={
            "csrf_token": token,
            "id": tk["id"],
            "starred": "false",
            "subtasks": '[{"id":"a","title":"Vérifier montant","done":true}]',
        },
    )
    assert saved.status_code == 200
    assert saved.json()["event"]["starred"] is False
    assert saved.json()["event"]["subtasks"][0]["done"] is True
    assert saved.json()["event"]["task_list"] == "Facturation"

    sum_res = erp_client.get("/agenda/api/summary").json()["summary"]
    assert sum_res["tasks_open"] == 1
