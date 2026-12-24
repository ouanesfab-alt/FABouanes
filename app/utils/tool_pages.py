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
    pattern = re.compile(rf"^history_{re.escape(safe_id)}_\d{{8}}_\d{{6}}(?:_\d+)?\.json$")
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


def notes_file_path() -> Path:
    ensure_runtime_dirs()
    return paths.notes_dir / "bloc_note.txt"


def list_user_notes() -> list[dict[str, Any]]:
    ensure_runtime_dirs()

    with _NOTES_LOCK:
        # Auto-migration of old flat notes file to multi-note JSON
        old_path = notes_file_path()
        main_note_path = paths.notes_dir / "note_main.json"
        marker_path = paths.notes_dir / _NOTES_INIT_MARKER
        if old_path.exists() and not main_note_path.exists():
            try:
                content = old_path.read_text(encoding="utf-8")
                main_note = {
                    "id": "main",
                    "title": "Mon Bloc-notes",
                    "content": content,
                    "color": "yellow",
                    "pinned": False,
                    "updated_at": old_path.stat().st_mtime,
                }
                _atomic_write_json(main_note_path, main_note)
                _mark_notes_initialized()
                # Rename legacy file to avoid migrating again
                old_path.rename(paths.notes_dir / "bloc_note.txt.bak")
            except OSError:
                pass

        # Read all notes
        notes = []
        for item in paths.notes_dir.glob("note_*.json"):
            try:
                note = json.loads(item.read_text(encoding="utf-8"))
                # Backwards compatibility fix for fields
                if "id" not in note:
                    note["id"] = item.stem.removeprefix("note_")
                if "title" not in note:
                    note["title"] = "Note sans titre"
                if "content" not in note:
                    note["content"] = ""
                if "color" not in note:
                    note["color"] = "yellow"
                if "pinned" not in note:
                    note["pinned"] = False
                if "updated_at" not in note:
                    note["updated_at"] = item.stat().st_mtime
                notes.append(note)
            except (json.JSONDecodeError, OSError):
                pass

        # If no notes exist and not yet initialized, create a default welcome note
        if not notes and not marker_path.exists():
            welcome_note = {
                "id": "main",
                "title": "Bienvenue dans votre Bloc-notes 📝",
                "content": "# Bienvenue !\n\nVoici votre nouveau bloc-notes moderne.\n\n### Fonctionnalités :\n- **Multi-notes** : Créez autant de notes que vous le souhaitez dans le panneau latéral.\n- **Épinglage** : Épinglez vos notes importantes en haut de la liste.\n- **Couleurs macOS** : Associez des couleurs à vos notes pour mieux les organiser.\n- **Éditeur Markdown** : Utilisez des balises simples comme `**gras**` ou `*italique*` et visualisez le rendu en temps réel.\n- **Checklists interactives** : Suivez vos tâches avec des cases à cocher `- [ ]` !\n\nProfitez-en !",
                "color": "yellow",
                "pinned": True,
                "updated_at": time.time(),
            }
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
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
    return None


def save_user_note(
    note_id: str, title: str, content: str, color: str = "yellow", pinned: bool = False
) -> dict[str, Any]:
    ensure_runtime_dirs()
    safe_id = secure_filename(note_id or "")
    if not safe_id:
        raise ValueError("ID de note invalide.")
    path = paths.notes_dir / f"note_{safe_id}.json"

    note = {
        "id": safe_id,
        "title": (title or "").strip() or "Sans titre",
        "content": content or "",
        "color": color or "yellow",
        "pinned": bool(pinned),
        "updated_at": time.time(),
    }

    with _NOTES_LOCK:
        # Save a history version (backup) before overwriting
        if path.exists():
            try:
                old_note = json.loads(path.read_text(encoding="utf-8"))
                if (old_note.get("content") or "").strip() != note["content"].strip():
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    history_dir = paths.notes_dir / "history"
                    history_dir.mkdir(exist_ok=True)
                    history_path = history_dir / f"history_{safe_id}_{stamp}.json"
                    _atomic_write_json(history_path, old_note)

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


def create_user_note(title: str = "Sans titre", content: str = "", color: str = "yellow") -> dict[str, Any]:
    ensure_runtime_dirs()
    note_id = f"{int(time.time() * 1000)}_{secrets.token_hex(3)}"
    return save_user_note(note_id, title, content, color, False)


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


def read_app_notes() -> str:
    # Backwards compatibility fallback: return content of first note
    notes = list_user_notes()
    if notes:
        return notes[0].get("content", "")
    return ""


def write_app_notes(content: str) -> None:
    # Backwards compatibility fallback: update main note
    save_user_note("main", "Mon Bloc-notes", content)


def list_notes_history() -> list[dict[str, str]]:
    # Backwards compatibility fallback
    ensure_runtime_dirs()
    history_dir = paths.notes_dir / "history"
    if not history_dir.exists():
        return []
    versions = []
    hist_re = re.compile(r"^history_(.+)_(\d{8}_\d{6})(?:_(\d+))?\.json$")
    for item in sorted(history_dir.glob("history_*.json"), reverse=True)[:20]:
        try:
            m = hist_re.match(item.name)
            if m:
                rendered = datetime.strptime(m.group(2), "%Y%m%d_%H%M%S").strftime("%d/%m/%Y %H:%M:%S")
                versions.append({"filename": item.name, "label": f"{rendered} ({m.group(1)})"})
            else:
                versions.append({"filename": item.name, "label": item.stem})
        except (ValueError, IndexError):
            versions.append({"filename": item.name, "label": item.stem})
    return versions


def read_notes_version(filename: str) -> str:
    ensure_runtime_dirs()
    if not filename or not filename.startswith("history_") or not filename.endswith(".json"):
        return ""
    if "/" in filename or "\\" in filename or ".." in filename:
        return ""
    history_dir = (paths.notes_dir / "history").resolve()
    path = (history_dir / filename).resolve()
    if not path.is_relative_to(history_dir):
        return ""
    if path.exists() and path.is_file():
        try:
            note = json.loads(path.read_text(encoding="utf-8"))
            return note.get("content", "")
        except (json.JSONDecodeError, OSError):
            pass
    return ""


def list_pdf_reader_files() -> list[str]:
    ensure_runtime_dirs()
    return sorted((path.name for path in paths.pdf_reader_dir.glob("*.pdf")), key=str.lower)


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
    with target.open("wb") as handle:
        shutil.copyfileobj(uploaded_file.file, handle)
    return filename


def delete_pdf_reader_file(filename: str) -> bool:
    path = get_pdf_reader_file_path(filename)
    if not path:
        return False
    path.unlink()
    return True
