# -*- coding: utf-8 -*-
"""Safe GitHub update checker & fast-forward updater for FABouanes ERP."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from app.version import APP_VERSION

logger = logging.getLogger("fabouanes.updates")

OFFICIAL_GITHUB_REPO = "https://github.com/ouanesfab-alt/FABouanes.git"
OFFICIAL_GITHUB_WEB_URL = "https://github.com/ouanesfab-alt/FABouanes"
OFFICIAL_GITHUB_API_URL = "https://api.github.com/repos/ouanesfab-alt/FABouanes/commits/main"
OFFICIAL_REMOTE_SLUG = "github.com/ouanesfab-alt/fabouanes"
TARGET_BRANCH = "main"
CACHE_TTL_SECONDS = 60.0
GIT_TIMEOUT_SECONDS = 15
API_TIMEOUT_SECONDS = 5

_CACHE_LOCK = threading.Lock()
_CHECK_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


class UpdateError(RuntimeError):
    """Raised when checking or applying an update fails."""


class UpdateConflictError(UpdateError):
    """Raised when local repository state blocks a safe fast-forward update."""


def _default_repo_dir() -> Path:
    return Path(__file__).resolve().parents[3]


def _normalize_remote_url(raw_url: str) -> str:
    cleaned = str(raw_url or "").strip().lower()
    cleaned = cleaned.replace("git@github.com:", "github.com/")
    for prefix in ("https://", "http://", "ssh://git@", "ssh://"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    return cleaned.rstrip("/")


def is_official_remote(raw_url: str) -> bool:
    return _normalize_remote_url(raw_url) == OFFICIAL_REMOTE_SLUG


def _hidden_subprocess_kwargs() -> dict[str, Any]:
    if sys.platform != "win32":
        return {}
    kwargs: dict[str, Any] = {}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        kwargs["creationflags"] = create_no_window
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_cls is not None:
        startupinfo = startupinfo_cls()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
        startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _run_git(args: list[str], repo_dir: Path, timeout: int = GIT_TIMEOUT_SECONDS) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
        check=False,
        env=env,
        **_hidden_subprocess_kwargs(),
    )


def _fetch_github_api_latest() -> dict[str, str]:
    req = urllib.request.Request(
        OFFICIAL_GITHUB_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"FABOuanes-ERP/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8"))
    sha = str(payload.get("sha") or "")
    commit = payload.get("commit") or {}
    raw_msg = str(commit.get("message") or "").splitlines()
    committer = commit.get("committer") or {}
    return {
        "remote_sha": sha[:7] if sha else "",
        "remote_message": raw_msg[0].strip() if raw_msg else "",
        "remote_date": str(committer.get("date") or ""),
    }


def clear_update_cache() -> None:
    with _CACHE_LOCK:
        _CHECK_CACHE.clear()


def _base_status() -> dict[str, Any]:
    return {
        "app_version": APP_VERSION,
        "repo_url": OFFICIAL_GITHUB_WEB_URL,
        "mode": "unknown",
        "branch": "",
        "local_sha": "",
        "remote_sha": "",
        "remote_message": "",
        "remote_date": "",
        "commits_behind": 0,
        "pending_commits": [],
        "update_available": False,
        "has_local_changes": False,
        "can_apply": False,
        "message": "",
        "error": "",
        "checked_at": int(time.time()),
    }


def _check_non_git_install(result: dict[str, Any]) -> dict[str, Any]:
    result["mode"] = "archive"
    try:
        latest = _fetch_github_api_latest()
        result.update(latest)
        result["update_available"] = bool(latest["remote_sha"])
        result["message"] = (
            "Installation hors dépôt Git détectée. Dernière version officielle trouvée sur GitHub, "
            "mais la mise à jour automatique nécessite un clone Git officiel."
        )
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        logger.warning("GitHub API update check failed: %s", exc)
        result["error"] = "Impossible de contacter GitHub (vérifiez la connexion Internet)."
        result["message"] = result["error"]
    return result


def check_for_updates(repo_dir: Path | None = None, *, force: bool = False) -> dict[str, Any]:
    root = (repo_dir or _default_repo_dir()).resolve()
    cache_key = str(root)
    now = time.monotonic()

    if not force:
        with _CACHE_LOCK:
            cached = _CHECK_CACHE.get(cache_key)
            if cached and (now - cached[0]) < CACHE_TTL_SECONDS:
                return dict(cached[1])

    result = _base_status()
    if not (root / ".git").exists():
        result = _check_non_git_install(result)
        with _CACHE_LOCK:
            _CHECK_CACHE[cache_key] = (now, dict(result))
        return result

    result["mode"] = "git"
    try:
        remote_proc = _run_git(["remote", "get-url", "origin"], root)
        if remote_proc.returncode != 0 or not is_official_remote(remote_proc.stdout):
            result["error"] = "Le dépôt distant 'origin' ne correspond pas au dépôt officiel GitHub FABouanes."
            result["message"] = result["error"]
            return result

        branch_proc = _run_git(["branch", "--show-current"], root)
        branch = branch_proc.stdout.strip()
        result["branch"] = branch

        head_proc = _run_git(["rev-parse", "--short", "HEAD"], root)
        if head_proc.returncode == 0:
            result["local_sha"] = head_proc.stdout.strip()

        status_proc = _run_git(["status", "--porcelain"], root)
        has_changes = bool(status_proc.stdout.strip()) if status_proc.returncode == 0 else False
        result["has_local_changes"] = has_changes

        fetch_proc = _run_git(["fetch", "--quiet", "origin", TARGET_BRANCH], root)
        if fetch_proc.returncode != 0:
            stderr = (fetch_proc.stderr or "").strip()
            result["error"] = stderr or "Impossible de récupérer les informations depuis GitHub."
            result["message"] = "Vérification impossible : connexion à GitHub refusée ou indisponible."
            return result

        remote_sha_proc = _run_git(["rev-parse", "--short", f"origin/{TARGET_BRANCH}"], root)
        if remote_sha_proc.returncode == 0:
            result["remote_sha"] = remote_sha_proc.stdout.strip()

        log_head = _run_git(["log", "-1", "--format=%s%n%cI", f"origin/{TARGET_BRANCH}"], root)
        if log_head.returncode == 0:
            parts = log_head.stdout.splitlines()
            if parts:
                result["remote_message"] = parts[0].strip()
            if len(parts) > 1:
                result["remote_date"] = parts[1].strip()

        count_proc = _run_git(["rev-list", "--count", f"HEAD..origin/{TARGET_BRANCH}"], root)
        commits_behind = 0
        if count_proc.returncode == 0 and count_proc.stdout.strip().isdigit():
            commits_behind = int(count_proc.stdout.strip())
        result["commits_behind"] = commits_behind
        result["update_available"] = commits_behind > 0

        if commits_behind > 0:
            pending_proc = _run_git(
                ["log", "--oneline", "-n", "10", f"HEAD..origin/{TARGET_BRANCH}"],
                root,
            )
            if pending_proc.returncode == 0:
                result["pending_commits"] = [
                    line.strip() for line in pending_proc.stdout.splitlines() if line.strip()
                ]

        if commits_behind == 0:
            result["message"] = "Votre application FABouanes est à jour."
            result["can_apply"] = False
        elif branch != TARGET_BRANCH:
            result["message"] = (
                f"{commits_behind} mise(s) à jour disponible(s) sur '{TARGET_BRANCH}', "
                f"mais vous êtes actuellement sur la branche '{branch or 'détachée'}'."
            )
            result["can_apply"] = False
        elif has_changes:
            result["message"] = (
                f"{commits_behind} mise(s) à jour disponible(s), mais des modifications locales non enregistrées "
                "bloquent la mise à jour automatique."
            )
            result["can_apply"] = False
        else:
            result["message"] = f"{commits_behind} mise(s) à jour disponible(s) depuis GitHub officiel."
            result["can_apply"] = True
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("Git update check failed: %s", exc)
        result["error"] = "Git est introuvable ou la vérification a expiré."
        result["message"] = result["error"]
        return result

    with _CACHE_LOCK:
        _CHECK_CACHE[cache_key] = (now, dict(result))
    return result


def apply_github_update(repo_dir: Path | None = None) -> dict[str, Any]:
    root = (repo_dir or _default_repo_dir()).resolve()
    if not (root / ".git").exists():
        raise UpdateError("Cette installation n'est pas un dépôt Git : mise à jour automatique impossible.")

    remote_proc = _run_git(["remote", "get-url", "origin"], root)
    if remote_proc.returncode != 0 or not is_official_remote(remote_proc.stdout):
        raise UpdateError("Le dépôt distant 'origin' ne correspond pas au dépôt officiel GitHub FABouanes.")

    branch_proc = _run_git(["branch", "--show-current"], root)
    branch = branch_proc.stdout.strip()
    if branch != TARGET_BRANCH:
        raise UpdateConflictError(
            f"Mise à jour refusée sur la branche '{branch or 'détachée'}'. Basculez sur '{TARGET_BRANCH}'."
        )

    status_proc = _run_git(["status", "--porcelain"], root)
    if status_proc.returncode != 0:
        raise UpdateError("Impossible de vérifier l'état local du dépôt Git.")
    if status_proc.stdout.strip():
        raise UpdateConflictError(
            "Des modifications locales non commitées sont présentes. Enregistrez-les avant de mettre à jour."
        )

    before_sha = _run_git(["rev-parse", "--short", "HEAD"], root).stdout.strip()

    fetch_proc = _run_git(["fetch", "--quiet", "origin", TARGET_BRANCH], root, timeout=30)
    if fetch_proc.returncode != 0:
        raise UpdateError((fetch_proc.stderr or "").strip() or "Échec du téléchargement depuis GitHub.")

    count_proc = _run_git(["rev-list", "--count", f"HEAD..origin/{TARGET_BRANCH}"], root)
    commits_to_apply = int(count_proc.stdout.strip()) if count_proc.stdout.strip().isdigit() else 0
    if commits_to_apply == 0:
        clear_update_cache()
        return {
            "success": True,
            "before_sha": before_sha,
            "after_sha": before_sha,
            "updated_commits": 0,
            "already_up_to_date": True,
            "restart_required": False,
            "message": "FABouanes est déjà à jour.",
        }

    merge_proc = _run_git(["merge", "--ff-only", f"origin/{TARGET_BRANCH}"], root, timeout=30)
    if merge_proc.returncode != 0:
        raise UpdateConflictError(
            "La mise à jour rapide (fast-forward) a échoué à cause d'un historique divergent."
        )

    after_sha = _run_git(["rev-parse", "--short", "HEAD"], root).stdout.strip()
    clear_update_cache()
    return {
        "success": True,
        "before_sha": before_sha,
        "after_sha": after_sha,
        "updated_commits": commits_to_apply,
        "already_up_to_date": False,
        "restart_required": True,
        "message": (
            f"Mise à jour terminée ({commits_to_apply} commit(s) : {before_sha} → {after_sha}). "
            "Redémarrez FABouanes pour activer la nouvelle version."
        ),
    }
