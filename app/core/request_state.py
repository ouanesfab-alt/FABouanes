from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar, Token
from types import SimpleNamespace
from typing import Any

_request_state: ContextVar[SimpleNamespace | None] = ContextVar("fab_request_state", default=None)


def push_request_state(**values: Any) -> Token:
    state = SimpleNamespace(**values)
    return _request_state.set(state)


def get_request_state() -> SimpleNamespace | None:
    return _request_state.get()


def ensure_request_state() -> SimpleNamespace:
    state = get_request_state()
    if state is None:
        state = SimpleNamespace()
        _request_state.set(state)
    return state


def set_state_value(name: str, value: Any) -> None:
    setattr(ensure_request_state(), name, value)


def get_state_value(name: str, default: Any = None) -> Any:
    state = get_request_state()
    if state is None:
        return default
    return getattr(state, name, default)


def reset_request_state(token: Token) -> None:
    _request_state.reset(token)


def close_request_connections() -> None:
    state = get_request_state()
    for name in ("db", "read_db"):
        connection = getattr(state, name, None)
        if connection is not None:
            setattr(state, name, None)
            try:
                connection.close()
            except Exception:
                logging.getLogger(__name__).warning("Erreur de fermeture de la connexion %s", name, exc_info=True)


@contextmanager
def isolated_connection_scope():
    parent = get_request_state()
    values = vars(parent).copy() if parent is not None else {}
    values.update(db=None, read_db=None, db_tx_depth=0)
    token = push_request_state(**values)
    try:
        yield
    finally:
        close_request_connections()
        reset_request_state(token)


def get_current_request():
    """Reads from the ContextVar and raises a clear error if called outside a request context.

    Note: This is part of the new dependency injection way. The global ContextVar approach is legacy.
    """
    state = get_request_state()
    if state is None or not hasattr(state, "request") or state.request is None:
        raise RuntimeError("No active request context found.")
    return state.request
