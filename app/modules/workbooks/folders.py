from __future__ import annotations

import logging
import os
from contextlib import suppress
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from app.modules.workbooks.reader import list_books


def _identity(folder: Path) -> str:
    return sha256(os.path.normcase(str(folder)).encode()).hexdigest()


def _choices_dir() -> Path:
    base = Path(__file__).resolve().parents[3]
    root = Path(os.getenv("FAB_DATA_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "FABOuanes")
    return root / "register-folders" / _identity(base)


def remember_folder(path: str) -> str:
    folder = Path(path).resolve(strict=True)
    if not list_books(folder):
        raise ValueError("Aucun classeur .xlsx dans ce dossier.")
    if folder == folders().get("default"):
        return "default"
    directory = _choices_dir()
    directory.mkdir(parents=True, exist_ok=True)
    token = _identity(folder)
    (directory / token).write_text(str(folder), encoding="utf-8")
    return token


def folders() -> dict[str, Path]:
    result = {}
    default = Path(os.getenv("FAB_REGISTER_DIR", "").strip())
    if default.is_absolute():
        result["default"] = default.resolve()
    for entry in _choices_dir().glob("?" * 64):
        try:
            folder = Path(entry.read_text(encoding="utf-8"))
            if folder.is_absolute() and entry.name == _identity(folder) and folder != result.get("default"):
                result[entry.name] = folder
        except (OSError, UnicodeError):
            continue
    return result


def _preference(user_id, username):
    identity = sha256(f"{user_id}:{username}".encode()).hexdigest()
    return _choices_dir() / ("active-" + identity)


def select_for_user(request, user, token):
    folder = folders().get(token)
    if folder is None:
        raise ValueError("Dossier non disponible.")
    request.session["register_folder"] = token
    target = _preference(user["id"], user.get("username", ""))
    temp = target.with_suffix("." + uuid4().hex)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(token + ":" + _identity(folder), encoding="utf-8")
        temp.replace(target)
    except OSError:
        logging.getLogger(__name__).warning("Sélection du registre non persistée.")
        with suppress(OSError):
            temp.unlink(missing_ok=True)


def restore_folder(request, user_id, username):
    if "register_folder" in request.session or not user_id:
        return
    try:
        saved = _preference(user_id, username).read_text(encoding="utf-8")
        token, _, identity = saved.partition(":")
        folder = folders().get(token)
        if folder and _identity(folder) == identity:
            request.session["register_folder"] = token
    except (OSError, UnicodeError):
        return


def active_folder(request) -> Path | None:
    restore_folder(request, request.session.get("user_id"), request.session.get("username", ""))
    return folders().get(request.session.get("register_folder", "default"))


def scoped_books(folder: Path):
    books = list_books(folder)
    if folder == folders().get("default"):
        return books
    prefix = _identity(folder) + "."
    return [replace(item, key=prefix + item.key) for item in books]


def link_key(folder: Path, book: str) -> str:
    prefix = "" if folder == folders().get("default") else _identity(folder) + "."
    name_key = book.removeprefix(prefix)
    if book != prefix + name_key or len(name_key) != 64 or not all(char in "0123456789abcdef" for char in name_key):
        raise ValueError("Classeur hors du dossier courant.")
    return storage_key(folder, name_key)


def storage_key(folder: Path, name_key: str) -> str:
    return sha256(f"{folder}:{name_key}".encode()).hexdigest()
