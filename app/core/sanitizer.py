from __future__ import annotations

import html
import os
from typing import Any

try:
    MAX_INPUT_LENGTH = max(1, int(os.environ.get("FAB_MAX_INPUT_LENGTH", "65536") or "65536"))
except ValueError:
    MAX_INPUT_LENGTH = 65536

MAX_SANITIZE_DEPTH = 16


def sanitize_string(val: str) -> str:
    """
    Sanitizes a single string: strips null bytes (PostgreSQL safety),
    trims whitespace, enforces max length, and escapes HTML characters.
    """
    if not isinstance(val, str):
        return val
    cleaned = val.replace("\x00", "").strip()
    if len(cleaned) > MAX_INPUT_LENGTH:
        cleaned = cleaned[:MAX_INPUT_LENGTH] + "... [TRUNCATED]"
    return html.escape(cleaned, quote=True)


def sanitize_input(data: Any, *, _depth: int = 0) -> Any:
    """
    Recursively sanitizes input data (str, dict, list, tuple) with bounded recursion depth.
    """
    if _depth > MAX_SANITIZE_DEPTH:
        raise ValueError(f"Profondeur de données imbriquées excessive (max {MAX_SANITIZE_DEPTH}).")
    if isinstance(data, str):
        return sanitize_string(data)
    elif isinstance(data, dict):
        return {k: sanitize_input(v, _depth=_depth + 1) for k, v in data.items()}
    elif isinstance(data, (list, tuple)):
        return [sanitize_input(i, _depth=_depth + 1) for i in data]
    return data
