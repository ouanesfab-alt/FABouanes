"""
Module Registry — Auto-discovery et enregistrement des feature modules.

Usage:
    # Dans app/modules/expenses/__init__.py :
    from app.core.registry import ModuleDescriptor, register
    register(ModuleDescriptor(name="expenses", label="Dépenses", ...))

    # Au démarrage (main.py) :
    from app.core.registry import discover_modules
    discover_modules(Path("app/modules"))
"""

from __future__ import annotations

import importlib
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import APIRouter

    from app.modules.base import ModuleBase

logger = logging.getLogger("fabouanes.registry")


@dataclass
class ModuleDescriptor:
    """Décrit un feature module de l'application."""

    name: str  # Identifiant unique (ex: "catalog", "expenses")
    label: str  # Nom affiché en UI (ex: "Catalogue", "Dépenses")
    icon: str = "bi-box"  # Icône Bootstrap Icons
    nav_order: int = 100  # Ordre dans la navigation (plus petit = plus à gauche)
    schema_sql: list[str] = field(default_factory=list)  # DDL SQL du module
    permissions: list[str] = field(default_factory=list)  # Permissions déclarées
    role_permissions: dict[str, list[str]] = field(default_factory=dict)  # Permissions par rôle
    enabled: bool = True  # Peut être désactivé via env
    _source_module: Any = None
    _web_router: APIRouter | None = None  # Routes web (pages HTML)
    _api_router: APIRouter | None = None  # Routes API REST

    def __init__(
        self,
        name: str,
        label: str,
        icon: str = "bi-box",
        nav_order: int = 100,
        web_router: APIRouter | None = None,
        api_router: APIRouter | None = None,
        schema_sql: list[str] | None = None,
        permissions: list[str] | None = None,
        role_permissions: dict[str, list[str]] | None = None,
        enabled: bool = True,
        _source_module: Any = None,
        _web_router: APIRouter | None = None,
        _api_router: APIRouter | None = None,
    ):
        self.name = name
        self.label = label
        self.icon = icon
        self.nav_order = nav_order
        self._source_module = _source_module
        self._web_router = web_router if web_router is not None else _web_router
        self._api_router = api_router if api_router is not None else _api_router
        self.schema_sql = schema_sql if schema_sql is not None else []
        self.permissions = permissions if permissions is not None else []
        self.role_permissions = role_permissions if role_permissions is not None else {}
        self.enabled = enabled

    @property
    def web_router(self) -> APIRouter | None:
        if self._source_module is not None:
            return getattr(self._source_module, "web_router", None)
        return self._web_router

    @web_router.setter
    def web_router(self, value: APIRouter | None) -> None:
        self._web_router = value

    @property
    def api_router(self) -> APIRouter | None:
        if self._source_module is not None:
            return getattr(self._source_module, "api_router", None)
        return self._api_router

    @api_router.setter
    def api_router(self, value: APIRouter | None) -> None:
        self._api_router = value

    @classmethod
    def from_module(cls, module: "ModuleBase") -> ModuleDescriptor:
        return cls(
            name=module.name,
            label=module.label,
            icon=module.icon,
            nav_order=module.nav_order,
            schema_sql=module.schema_sql,
            permissions=module.permissions,
            role_permissions=getattr(module, "role_permissions", {}),
            _source_module=module,
        )


# ── Registre global ──
_modules: dict[str, ModuleDescriptor] = {}


def register(module: ModuleDescriptor | "ModuleBase") -> None:
    """Enregistre un module dans le registre global."""
    from app.modules.base import ModuleBase

    if isinstance(module, ModuleBase):
        descriptor = ModuleDescriptor.from_module(module)
    elif isinstance(module, ModuleDescriptor):
        descriptor = module
    else:
        raise TypeError(f"Expected ModuleBase or ModuleDescriptor, got {type(module)}")

    _modules[descriptor.name] = descriptor
    logger.info("Module registered: %s (%s)", descriptor.name, descriptor.label)


def get_module(name: str) -> ModuleDescriptor | None:
    """Récupère un module par son nom."""
    return _modules.get(name)


def get_all_modules() -> list[ModuleDescriptor]:
    """Retourne tous les modules triés par nav_order."""
    return sorted(_modules.values(), key=lambda m: m.nav_order)


def get_enabled_modules() -> list[ModuleDescriptor]:
    """Retourne uniquement les modules activés."""
    return [m for m in get_all_modules() if m.enabled]


def get_module_permissions() -> list[str]:
    """Collecte toutes les permissions déclarées par les modules."""
    perms: list[str] = []
    for module in get_all_modules():
        perms.extend(module.permissions)
    return perms


def discover_modules(modules_dir: Path) -> None:
    """Scanne app/modules/ et charge chaque package contenant un __init__.py.

    Chaque module doit appeler `register()` dans son __init__.py.
    Les modules listés dans FAB_MODULES_DISABLED sont désactivés.
    """
    if not modules_dir.is_dir():
        logger.debug("Modules directory not found: %s", modules_dir)
        return

    # Feature flags : désactivation via env
    disabled_raw = os.getenv("FAB_MODULES_DISABLED", "").strip()
    disabled_names = {name.strip().lower() for name in disabled_raw.split(",") if name.strip()}

    for child in sorted(modules_dir.iterdir()):
        if not child.is_dir():
            continue
        if not (child / "__init__.py").exists():
            continue

        module_name = child.name
        if module_name.startswith("_"):
            continue

        # Skip disabled modules BEFORE importing them (no side effects / faster boot)
        if module_name.lower() in disabled_names:
            mod = _modules.get(module_name)
            if mod:
                mod.enabled = False
            logger.info("Module skipped (disabled via FAB_MODULES_DISABLED): %s", module_name)
            continue

        try:
            importlib.import_module(f"app.modules.{module_name}")
            logger.info("Discovered module: %s", module_name)
        except Exception:
            logger.exception("Failed to load module: %s", module_name)


def mount_web_routes(parent_router: "APIRouter") -> int:
    """Monte les web_router de tous les modules activés. Retourne le nombre monté."""
    from fastapi import Depends

    from app.web.deps import verify_csrf_token

    count = 0
    for module in get_enabled_modules():
        if module.web_router:
            parent_router.include_router(module.web_router, dependencies=[Depends(verify_csrf_token)])
            count += 1
            logger.debug("Mounted web routes for module: %s", module.name)
    return count


def mount_api_routes(parent_router: "APIRouter") -> int:
    """Monte les api_router de tous les modules activés. Retourne le nombre monté."""
    count = 0
    for module in get_enabled_modules():
        if module.api_router:
            parent_router.include_router(module.api_router)
            count += 1
            logger.debug("Mounted API routes for module: %s", module.name)
    return count
