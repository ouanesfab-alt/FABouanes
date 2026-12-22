"""Utilitaires partagés pour les modèles SQLModel (sans dépendance circulaire)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

TZ_ALGIERS = timezone(timedelta(hours=1))


def utcnow() -> datetime:
    """Retourne l'heure courante UTC consciente de son fuseau horaire."""
    return datetime.now(timezone.utc)


def _now() -> datetime:
    """Retourne l'heure courante UTC sans tzinfo (évite la dérive local/UTC avec PostgreSQL UTC)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_gmt1(dt: Any) -> Any:
    """Convertit un datetime (naïf supposé UTC ou conscient) vers le fuseau GMT+1 (Algérie)."""
    if not isinstance(dt, datetime):
        return dt
    if dt.tzinfo is not None:
        return dt.astimezone(TZ_ALGIERS)
    return dt.replace(tzinfo=timezone.utc).astimezone(TZ_ALGIERS)


def algiers_now() -> datetime:
    """Retourne la date/heure courante en heure locale Algérie (GMT+1)."""
    return datetime.now(TZ_ALGIERS)


def algiers_today() -> date:
    """Retourne la date du jour en heure locale Algérie (GMT+1)."""
    return datetime.now(TZ_ALGIERS).date()
