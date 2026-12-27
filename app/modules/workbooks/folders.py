from __future__ import annotations

import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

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


def active_folder(request) -> Path | None:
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
