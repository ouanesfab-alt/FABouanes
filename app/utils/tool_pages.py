from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from werkzeug.utils import secure_filename

from app.core.runtime_paths import ensure_runtime_dirs, paths

_NOTES_LOCK = threading.Lock()
_NOTES_INIT_MARKER = ".notes_initialized"
AGENDA_CATEGORIES = ("general", "client", "fournisseur", "livraison", "paiement", "rappel", "urgent")
AGENDA_PRIORITIES = ("low", "normal", "high")
AGENDA_COLORS = ("yellow", "blue", "mint", "rose", "lavender", "black")
AGENDA_RECURRENCES = ("none", "daily", "weekly", "monthly", "yearly")
AGENDA_KINDS = ("event", "task")
DEFAULT_TASK_LIST = "Mes tâches"
MAX_TASK_LIST_LEN = 60
MAX_SUBTASKS = 50
MAX_SUBTASK_TITLE_LEN = 200
MAX_NOTE_TITLE_LEN = 200
MAX_NOTE_CONTENT_LEN = 50000
MAX_LOCATION_LEN = 200
DEFAULT_EVENT_DURATION_MIN = 60
MIN_EVENT_DURATION_MIN = 5
MAX_EVENT_DURATION_MIN = 1440
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")


def _normalize_agenda_date(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if not _DATE_RE.match(raw):
        raise ValueError("Date invalide (format attendu : AAAA-MM-JJ).")
    try:
        datetime.strptime(raw, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Date calendaire invalide.") from exc
    return raw


def _normalize_agenda_time(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if not _TIME_RE.match(raw):
        raise ValueError("Heure invalide (format attendu : HH:MM).")
    try:
        datetime.strptime(raw, "%H:%M")
    except ValueError as exc:
        raise ValueError("Heure invalide (00:00 à 23:59).") from exc
    return raw


def _normalize_choice(value: Any, allowed: tuple[str, ...], default: str) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return default
    return raw if raw in allowed else default


def _normalize_color(value: Any, default: str = "yellow") -> str:
    raw = str(value or "").strip().lower()
    if raw == "gray":
        raw = "black"
    if not raw:
        return default
    return raw if raw in AGENDA_COLORS else default


def _normalize_duration(value: Any, default: int = DEFAULT_EVENT_DURATION_MIN) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        minutes = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Durée invalide (nombre entier de minutes attendu).") from exc
    if minutes < MIN_EVENT_DURATION_MIN or minutes > MAX_EVENT_DURATION_MIN:
        raise ValueError(f"La durée doit être comprise entre {MIN_EVENT_DURATION_MIN} et {MAX_EVENT_DURATION_MIN} minutes.")
    return minutes


def _normalize_task_list(value: Any, default: str = DEFAULT_TASK_LIST) -> str:
    raw = str(value or "").strip()
    if not raw:
        return default
    if len(raw) > MAX_TASK_LIST_LEN:
        raise ValueError(f"Le nom de la liste ne doit pas dépasser {MAX_TASK_LIST_LEN} caractères.")
    return raw


def _normalize_subtasks(value: Any, *, strict: bool = False) -> list[dict[str, Any]]:
    if value is None or value == "":
        return []
    raw_items: Any = value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        try:
            raw_items = json.loads(stripped)
        except ValueError as exc:
            if strict:
                raise ValueError("Format des sous-tâches invalide (JSON attendu).") from exc
            return []
    if not isinstance(raw_items, list):
        if strict:
            raise ValueError("Les sous-tâches doivent être une liste.")
        return []
    if strict and len(raw_items) > MAX_SUBTASKS:
        raise ValueError(f"Nombre maximal de sous-tâches dépassé ({MAX_SUBTASKS}).")
    result: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items[:MAX_SUBTASKS]):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:MAX_SUBTASK_TITLE_LEN]
        if not title:
            continue
        sid = secure_filename(str(item.get("id") or "")) or f"st_{idx}_{secrets.token_hex(2)}"
        result.append({"id": sid, "title": title, "done": bool(item.get("done", False))})
    return result


def _normalize_note_dict(note: dict[str, Any], fallback_id: str = "", fallback_mtime: float = 0.0) -> dict[str, Any]:
    raw_date = str(note.get("date") or "").strip()
    try:
        safe_date = _normalize_agenda_date(raw_date)
    except ValueError:
        safe_date = ""
    raw_time = str(note.get("time") or "").strip()
    try:
        safe_time = _normalize_agenda_time(raw_time)
    except ValueError:
        safe_time = ""
    try:
        safe_duration = _normalize_duration(note.get("duration"), DEFAULT_EVENT_DURATION_MIN)
    except ValueError:
        safe_duration = DEFAULT_EVENT_DURATION_MIN
    try:
        safe_task_list = _normalize_task_list(note.get("task_list"), DEFAULT_TASK_LIST)
    except ValueError:
        safe_task_list = str(note.get("task_list") or DEFAULT_TASK_LIST)[:MAX_TASK_LIST_LEN]
    normalized = dict(note)
    normalized["id"] = str(note.get("id") or fallback_id)
    normalized["kind"] = _normalize_choice(note.get("kind"), AGENDA_KINDS, "event")
    normalized["title"] = str(note.get("title") if "title" in note else "Sans titre")
    normalized["content"] = str(note.get("content") if "content" in note else "")
    normalized["location"] = str(note.get("location") or "")[:MAX_LOCATION_LEN]
    normalized["color"] = _normalize_color(note.get("color"), default="blue")
    normalized["pinned"] = bool(note.get("pinned", False))
    normalized["starred"] = bool(note.get("starred", False))
    normalized["task_list"] = safe_task_list
    normalized["subtasks"] = _normalize_subtasks(note.get("subtasks"), strict=False)
    normalized["date"] = safe_date
    normalized["time"] = safe_time
    normalized["duration"] = safe_duration
    normalized["all_day"] = bool(note.get("all_day", False)) if safe_time else bool(note.get("all_day", not bool(safe_time)))
    normalized["category"] = _normalize_choice(note.get("category"), AGENDA_CATEGORIES, "general")
    normalized["priority"] = _normalize_choice(note.get("priority"), AGENDA_PRIORITIES, "normal")
    normalized["recurrence"] = _normalize_choice(note.get("recurrence"), AGENDA_RECURRENCES, "none")
    normalized["done"] = bool(note.get("done", False))
    normalized["updated_at"] = note.get("updated_at") if "updated_at" in note else fallback_mtime
    return normalized


def compute_agenda_summary(notes: list[dict[str, Any]], today_iso: str | None = None) -> dict[str, int]:
    today = today_iso or datetime.now().strftime("%Y-%m-%d")
    summary = {
        "total": len(notes),
        "today": 0,
        "overdue": 0,
        "upcoming": 0,
        "done": 0,
        "undated": 0,
        "open": 0,
        "events_total": 0,
        "tasks_open": 0,
        "tasks_done": 0,
        "tasks_starred": 0,
        "tasks_overdue": 0,
    }
    for note in notes:
        is_done = bool(note.get("done", False))
        is_task = str(note.get("kind") or "event").strip().lower() == "task"
        entry_date = str(note.get("date") or "").strip()
        if is_task:
            if is_done:
                summary["tasks_done"] += 1
            else:
                summary["tasks_open"] += 1
                if bool(note.get("starred", False)):
                    summary["tasks_starred"] += 1
                if entry_date and entry_date < today:
                    summary["tasks_overdue"] += 1
        else:
            summary["events_total"] += 1
        if is_done:
            summary["done"] += 1
        else:
            summary["open"] += 1
        if not entry_date:
            summary["undated"] += 1
        elif entry_date == today:
            summary["today"] += 1
        elif entry_date < today:
            if not is_done:
                summary["overdue"] += 1
        else:
            summary["upcoming"] += 1
    return summary


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _mark_notes_initialized() -> None:
    marker = paths.notes_dir / _NOTES_INIT_MARKER
    try:
        marker.touch(exist_ok=True)
    except OSError:
        pass


def _note_history_files(history_dir: Path, safe_id: str) -> list[Path]:
    pattern = re.compile(rf"^history_{re.escape(safe_id)}_\d{{8}}_\d{{6}}(?:_\d+)*\.json$")
    return sorted(
        (item for item in history_dir.iterdir() if item.is_file() and pattern.match(item.name)),
        key=lambda p: p.name,
        reverse=True,
    )


def _safe_updated_at(note: dict[str, Any]) -> float:
    try:
        return float(note.get("updated_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def _read_note(path: Path) -> dict[str, Any] | None:
    try:
        note = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return note if isinstance(note, dict) else None


def list_user_notes() -> list[dict[str, Any]]:
    ensure_runtime_dirs()

    with _NOTES_LOCK:
        main_note_path = paths.notes_dir / "note_main.json"
        marker_path = paths.notes_dir / _NOTES_INIT_MARKER

        # Read all agenda entries
        notes = []
        for item in paths.notes_dir.glob("note_*.json"):
            try:
                note = _read_note(item)
                if note is None:
                    continue
                note = _normalize_note_dict(
                    note,
                    fallback_id=item.stem.removeprefix("note_"),
                    fallback_mtime=item.stat().st_mtime,
                )
                notes.append(note)
            except OSError:
                pass

        # Create one initial welcome event on first run
        if not notes and not marker_path.exists() and not main_note_path.exists():
            welcome_note = _normalize_note_dict(
                {
                    "id": "main",
                    "title": "Bienvenue dans votre Agenda",
                    "content": "Planifiez vos livraisons, rendez-vous clients, paiements et rappels directement sur la grille horaire (vues Jour, Semaine, Mois et Planning).",
                    "location": "FABouanes",
                    "color": "blue",
                    "pinned": False,
                    "date": datetime.now().strftime("%Y-%m-%d"),
                    "time": "09:00",
                    "duration": 60,
                    "all_day": False,
                    "category": "general",
                    "priority": "normal",
                    "recurrence": "none",
                    "done": False,
                    "updated_at": time.time(),
                }
            )
            try:
                _atomic_write_json(main_note_path, welcome_note)
                _mark_notes_initialized()
                notes.append(welcome_note)
            except OSError:
                pass
        elif notes and not marker_path.exists():
            _mark_notes_initialized()

    # Sort: Pinned first, then by updated_at desc
    notes.sort(key=lambda x: (bool(x.get("pinned", False)), _safe_updated_at(x)), reverse=True)
    return notes


def get_user_note(note_id: str) -> dict[str, Any] | None:
    ensure_runtime_dirs()
    safe_id = secure_filename(note_id or "")
    if not safe_id:
        return None
    path = paths.notes_dir / f"note_{safe_id}.json"
    with _NOTES_LOCK:
        note = _read_note(path)
        if note is None:
            return None
        return _normalize_note_dict(note, fallback_id=safe_id, fallback_mtime=path.stat().st_mtime)


def save_user_note(
    note_id: str,
    title: str | None = None,
    content: str | None = None,
    color: str | None = None,
    pinned: bool | None = None,
    *,
    kind: str | None = None,
    task_list: str | None = None,
    starred: bool | None = None,
    subtasks: Any = None,
    date: str | None = None,
    time_str: str | None = None,
    duration: int | str | None = None,
    all_day: bool | None = None,
    location: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    recurrence: str | None = None,
    done: bool | None = None,
) -> dict[str, Any]:
    ensure_runtime_dirs()
    safe_id = secure_filename(note_id or "")
    if not safe_id:
        raise ValueError("ID d'événement invalide.")
    path = paths.notes_dir / f"note_{safe_id}.json"

    with _NOTES_LOCK:
        existing: dict[str, Any] | None = None
        if path.exists():
            raw_old = _read_note(path)
            if raw_old is None:
                raise ValueError("Événement illisible, enregistrement annulé.")
            existing = _normalize_note_dict(raw_old, fallback_id=safe_id, fallback_mtime=path.stat().st_mtime)

        base = existing or {}
        final_title = (
            (title or "").strip() if title is not None else str(base.get("title") or "")
        ) or "Sans titre"
        if len(final_title) > MAX_NOTE_TITLE_LEN:
            raise ValueError(f"Le titre ne doit pas dépasser {MAX_NOTE_TITLE_LEN} caractères.")

        final_content = content if content is not None else str(base.get("content") or "")
        if len(final_content) > MAX_NOTE_CONTENT_LEN:
            raise ValueError(f"La description ne doit pas dépasser {MAX_NOTE_CONTENT_LEN} caractères.")

        final_location = (
            str(location).strip() if location is not None else str(base.get("location") or "")
        )
        if len(final_location) > MAX_LOCATION_LEN:
            raise ValueError(f"Le lieu ne doit pas dépasser {MAX_LOCATION_LEN} caractères.")

        final_color = _normalize_color(color if color is not None else base.get("color"), default="blue")
        final_pinned = bool(pinned) if pinned is not None else bool(base.get("pinned", False))
        final_date = (
            _normalize_agenda_date(date) if date is not None else str(base.get("date") or "")
        )
        final_time = (
            _normalize_agenda_time(time_str) if time_str is not None else str(base.get("time") or "")
        )
        final_duration = (
            _normalize_duration(duration, DEFAULT_EVENT_DURATION_MIN)
            if duration is not None
            else int(base.get("duration", DEFAULT_EVENT_DURATION_MIN))
        )
        if all_day is not None:
            final_all_day = bool(all_day)
            if final_all_day:
                final_time = ""
        else:
            final_all_day = bool(base.get("all_day", False)) if final_time == str(base.get("time") or "") else not bool(final_time)
        final_category = _normalize_choice(
            category if category is not None else base.get("category"),
            AGENDA_CATEGORIES,
            "general",
        )
        final_priority = _normalize_choice(
            priority if priority is not None else base.get("priority"),
            AGENDA_PRIORITIES,
            "normal",
        )
        final_recurrence = _normalize_choice(
            recurrence if recurrence is not None else base.get("recurrence"),
            AGENDA_RECURRENCES,
            "none",
        )
        final_kind = _normalize_choice(
            kind if kind is not None else base.get("kind"),
            AGENDA_KINDS,
            "event",
        )
        final_task_list = (
            _normalize_task_list(task_list, DEFAULT_TASK_LIST)
            if task_list is not None
            else str(base.get("task_list") or DEFAULT_TASK_LIST)
        )
        final_starred = bool(starred) if starred is not None else bool(base.get("starred", False))
        final_subtasks = (
            _normalize_subtasks(subtasks, strict=True)
            if subtasks is not None
            else _normalize_subtasks(base.get("subtasks"), strict=False)
        )
        final_done = bool(done) if done is not None else bool(base.get("done", False))

        note = {
            "id": safe_id,
            "kind": final_kind,
            "title": final_title,
            "content": final_content,
            "location": final_location,
            "color": final_color,
            "pinned": final_pinned,
            "starred": final_starred,
            "task_list": final_task_list,
            "subtasks": final_subtasks,
            "date": final_date,
            "time": final_time,
            "duration": final_duration,
            "all_day": final_all_day,
            "category": final_category,
            "priority": final_priority,
            "recurrence": final_recurrence,
            "done": final_done,
            "updated_at": time.time(),
        }

        # Save a history version (backup) before overwriting when content changes
        if existing is not None:
            try:
                if (existing.get("content") or "").strip() != note["content"].strip():
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    history_dir = paths.notes_dir / "history"
                    history_dir.mkdir(exist_ok=True)
                    history_path = history_dir / f"history_{safe_id}_{stamp}.json"
                    counter = 1
                    while history_path.exists():
                        history_path = history_dir / f"history_{safe_id}_{stamp}_{counter:03d}.json"
                        counter += 1
                    _atomic_write_json(history_path, existing)

                    # Keep last 15 history items per note
                    for stale in _note_history_files(history_dir, safe_id)[15:]:
                        try:
                            stale.unlink()
                        except OSError:
                            pass
            except (json.JSONDecodeError, OSError):
                pass

        _atomic_write_json(path, note)
        _mark_notes_initialized()
    return note


def create_user_note(
    title: str = "Sans titre",
    content: str = "",
    color: str = "blue",
    *,
    kind: str = "event",
    task_list: str = DEFAULT_TASK_LIST,
    starred: bool = False,
    subtasks: Any = None,
    date: str = "",
    time_str: str = "",
    duration: int | str = DEFAULT_EVENT_DURATION_MIN,
    all_day: bool | None = None,
    location: str = "",
    category: str = "general",
    priority: str = "normal",
    recurrence: str = "none",
    pinned: bool = False,
    done: bool = False,
) -> dict[str, Any]:
    ensure_runtime_dirs()
    note_id = f"{int(time.time() * 1000)}_{secrets.token_hex(3)}"
    return save_user_note(
        note_id,
        title,
        content,
        color,
        pinned,
        kind=kind,
        task_list=task_list,
        starred=starred,
        subtasks=subtasks,
        date=date,
        time_str=time_str,
        duration=duration,
        all_day=all_day,
        location=location,
        category=category,
        priority=priority,
        recurrence=recurrence,
        done=done,
    )


def delete_user_note(note_id: str) -> bool:
    ensure_runtime_dirs()
    safe_id = secure_filename(note_id or "")
    if not safe_id:
        return False
    path = paths.notes_dir / f"note_{safe_id}.json"
    with _NOTES_LOCK:
        if path.exists():
            try:
                path.unlink()
                _mark_notes_initialized()
                # Clean history strictly matching this note_id
                history_dir = paths.notes_dir / "history"
                if history_dir.exists():
                    for item in _note_history_files(history_dir, safe_id):
                        try:
                            item.unlink()
                        except OSError:
                            pass
                return True
            except OSError:
                pass
    return False


def list_pdf_reader_files() -> list[str]:
    ensure_runtime_dirs()
    return sorted((path.name for path in paths.pdf_reader_dir.glob("*.[pP][dD][fF]") if path.is_file()), key=str.lower)


def get_pdf_reader_file_path(filename: str) -> Path | None:
    safe_name = secure_filename(filename or "")
    if not safe_name:
        return None
    path = paths.pdf_reader_dir / safe_name
    return path if path.exists() else None


def save_pdf_reader_upload(uploaded_file: Any) -> str:
    ensure_runtime_dirs()
    filename = secure_filename(getattr(uploaded_file, "filename", "") or "")
    if not filename:
        raise ValueError("Choisis un fichier PDF.")
    if not filename.lower().endswith(".pdf"):
        raise ValueError("Seuls les fichiers PDF sont acceptes.")
    target = paths.pdf_reader_dir / filename
    uploaded_file.file.seek(0)
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            shutil.copyfileobj(uploaded_file.file, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return filename


def delete_pdf_reader_file(filename: str) -> bool:
    path = get_pdf_reader_file_path(filename)
    if not path:
        return False
    path.unlink()
    return True
