from __future__ import annotations

import os
import secrets
import subprocess
import threading
import time
from pathlib import Path

from app.modules.workbooks.folders import scoped_books

_lock = threading.Lock()
_tickets: dict[str, tuple[float, Path, str]] = {}


def issue_ticket(folder: Path, book: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _lock:
        for expired in [key for key, entry in _tickets.items() if entry[0] <= now]:
            del _tickets[expired]
        if len(_tickets) >= 64:
            raise OSError("Trop de demandes en cours.")
        _tickets[token] = (now + 30, folder, book)
    return token


def excel_executable() -> Path:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe") as key:
        executable = Path(winreg.QueryValueEx(key, "")[0].strip('"'))
    if not executable.is_absolute() or executable.name.lower() != "excel.exe" or not executable.is_file():
        raise FileNotFoundError
    return executable


def launch_excel(token: str) -> bool:
    if not isinstance(token, str):
        return False
    with _lock:
        ticket = _tickets.pop(token, None)
    if not ticket or ticket[0] <= time.monotonic() or os.getenv("FAB_REGISTER_WRITE") != "1":
        return False
    _, folder, book = ticket
    try:
        selected = next((item for item in scoped_books(folder) if item.key == book), None)
        if not selected:
            return False
        path = folder / selected.name
        if (path.resolve(strict=True).parent != folder or not os.access(path, os.W_OK)
                or path.with_name("~$" + path.name).exists()):
            return False
        subprocess.Popen([str(excel_executable()), str(path)], close_fds=True)
        return True
    except OSError:
        return False
