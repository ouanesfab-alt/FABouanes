from __future__ import annotations

import os
import secrets as _secrets
import warnings
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

APP_NAME = "FABOuanes"
BASE_DIR = Path(os.getenv("FAB_BASE_DIR", "").strip() or Path(__file__).resolve().parents[2])


def _default_data_dir() -> Path:
    explicit = os.getenv("FAB_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit)
    local = os.getenv("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / APP_NAME
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / APP_NAME
    xdg = os.getenv("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg) / APP_NAME
    return BASE_DIR / APP_NAME


APP_DATA_DIR = _default_data_dir()
APP_DATA_DIR.mkdir(parents=True, exist_ok=True)


def _ensure_env_file_exists() -> None:
    env_path = BASE_DIR / ".env"
    example_path = BASE_DIR / ".env.example"
    if not env_path.exists():
        try:
            generated_secret = _secrets.token_hex(32)
            if example_path.exists():
                content = example_path.read_text(encoding="utf-8")
                if "SECRET_KEY=" in content:
                    lines = []
                    for line in content.splitlines():
                        if line.startswith("SECRET_KEY="):
                            lines.append(f"SECRET_KEY={generated_secret}")
                        else:
                            lines.append(line)
                    content = "\n".join(lines) + "\n"
                else:
                    content += f"\nSECRET_KEY={generated_secret}\n"
                env_path.write_text(content, encoding="utf-8")
            else:
                env_path.write_text(
                    "DATABASE_URL=postgresql://postgres@127.0.0.1:5432/fabouanes\n"
                    f"SECRET_KEY={generated_secret}\n"
                    "FAB_HOST=127.0.0.1\n"
                    "FAB_PORT=5000\n",
                    encoding="utf-8",
                )
            try:
                os.chmod(env_path, 0o600)
            except OSError:
                pass
        except Exception as _e:  # noqa: S110
            warnings.warn(f"[config] Impossible de créer .env : {_e}", stacklevel=2)


_ensure_env_file_exists()
load_dotenv(BASE_DIR / ".env")
load_dotenv(APP_DATA_DIR / ".env", override=False)


def _parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Variable d'environnement invalide {name}={raw!r} : entier attendu.") from exc


@dataclass(slots=True)
class Settings:
    app_name: str = APP_NAME
    base_dir: Path = BASE_DIR
    app_data_dir: Path = APP_DATA_DIR
    env: str = os.getenv("FASTAPI_ENV", "production").lower()
    desktop_mode: bool = os.getenv("FAB_DESKTOP", "0") == "1"
    secret_key: str = os.getenv("SECRET_KEY", "").strip()
    session_cookie_secure: bool = os.getenv("SESSION_COOKIE_SECURE", "0") == "1"
    default_admin_username: str = os.getenv("DEFAULT_ADMIN_USERNAME", "admin")
    default_admin_password: str = os.getenv("DEFAULT_ADMIN_PASSWORD", "").strip()
    host: str = os.getenv("FAB_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port: int = _parse_int_env("FAB_PORT", 5000)
    session_max_age: int = _parse_int_env("SESSION_MAX_AGE", 60 * 60 * 12)
    strict_csp: bool = os.getenv("FAB_STRICT_CSP", "1") == "1"
    redis_url: str | None = os.getenv("REDIS_URL", "").strip() or None

    def __post_init__(self) -> None:
        testing = os.getenv("PYTEST_CURRENT_TEST") or os.getenv("FAB_TESTING", "") == "1"

        # Rejeter formellement les placeholders d'exemples connus
        insecure_placeholders = {
            "change-this-to-a-secure-secret-key",
            "change-this-to-a-secure-key",
            "secret",
            "secret-key",
        }
        if self.secret_key in insecure_placeholders or self.secret_key.startswith("change-this"):
            if not testing and self.env == "production" and not self.desktop_mode:
                raise RuntimeError(
                    "SECRET_KEY utilise une valeur d'exemple non sécurisée. "
                    'Définissez une clé sécurisée dans .env avec: python -c "import secrets; print(secrets.token_hex(32))"'
                )
            self.secret_key = ""

        if not self.secret_key:
            key_file = self.app_data_dir / "secret.key"
            if key_file.exists():
                try:
                    self.secret_key = key_file.read_text(encoding="utf-8").strip()
                except Exception as _e:  # noqa: S110
                    warnings.warn(f"[config] Impossible de lire secret.key : {_e}", stacklevel=2)
            else:
                try:
                    # En production locale ou desktop, si aucun SECRET_KEY n'est spécifié,
                    # on génère et stocke automatiquement une clé persistante dans le dossier de données.
                    generated_key = _secrets.token_hex(32)
                    key_file.write_text(generated_key, encoding="utf-8")
                    try:
                        os.chmod(key_file, 0o600)
                    except OSError:
                        pass
                    self.secret_key = generated_key
                except Exception as _e:  # noqa: S110
                    warnings.warn(f"[config] Impossible d'écrire secret.key : {_e}", stacklevel=2)

        if not self.secret_key:
            if not testing:
                raise RuntimeError(
                    "SECRET_KEY est obligatoire en production. "
                    'Generez-en un avec: python -c "import secrets; print(secrets.token_hex(32))"'
                )
            self.secret_key = _secrets.token_hex(32)

        if (
            self.default_admin_password.strip().lower() == "admin"
            and self.env == "production"
            and not self.desktop_mode
        ):
            raise RuntimeError(
                "DEFAULT_ADMIN_PASSWORD cannot be 'admin' in production server mode. Set a strong password in your .env file."
            )

        # In non-desktop production, default session cookies to HTTPS-only.
        # Explicit SESSION_COOKIE_SECURE=0 remains available for local HTTP deployments.
        if self.env == "production" and not self.desktop_mode:
            env_val = os.getenv("SESSION_COOKIE_SECURE", "").strip().lower()
            if env_val in ("1", "true", "yes", "on"):
                self.session_cookie_secure = True
            elif env_val in ("0", "false", "no", "off"):
                self.session_cookie_secure = False
            else:
                self.session_cookie_secure = False if os.getenv("FAB_HTTPS", "0") == "0" else True

    @property
    def database_url(self) -> str:
        configured = os.getenv("DATABASE_URL", "").strip()
        if not configured:
            raise RuntimeError("DATABASE_URL doit etre specifie. PostgreSQL est obligatoire.")
        if not configured.lower().startswith(("postgres://", "postgresql://")):
            raise RuntimeError(
                "Seul PostgreSQL est supporte. DATABASE_URL doit commencer par postgres:// ou postgresql://."
            )
        return configured

    @property
    def debug(self) -> bool:
        return self.env == "development"


def configured_worker_count() -> int:
    for name in ("FAB_WORKERS", "WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        raw = os.getenv(name, "").strip()
        if not raw:
            continue
        try:
            return max(1, int(raw))
        except ValueError:
            continue
    return 1


def validate_single_worker_runtime() -> None:
    workers = configured_worker_count()
    if workers <= 1:
        return
    allow = os.getenv("FAB_ALLOW_MULTI_WORKER", "0").strip().lower() in {"1", "true", "yes", "on"}
    if allow:
        import logging

        logging.getLogger("fabouanes").warning(
            "[MULTI-WORKER] FAB_ALLOW_MULTI_WORKER=1 activé avec %d workers. "
            "Le cache in-process est local à chaque worker — cohérence limitée. "
            "Les événements inter-workers passent par la table pubsub_events (1s de latence max).",
            workers,
        )
        return
    raise RuntimeError(
        "FABOuanes utilise un cache et un scheduler in-process: demarre 1 seul worker, "
        "ou activez explicitement FAB_ALLOW_MULTI_WORKER=1 (le multi-worker est gere par le Pub/Sub base de donnees)."
    )


def validate_security_runtime() -> None:
    import sys

    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return

    host = settings.host.strip()
    is_external = host not in ("127.0.0.1", "localhost", "::1")
    password_mode = os.environ.get("FAB_PASSWORD_MODE", "pin").strip().lower()
    is_termux = (
        "com.termux" in os.environ.get("PREFIX", "")
        or os.path.exists("/data/data/com.termux")
        or "com.termux" in sys.prefix
    )
    is_standalone_app = settings.desktop_mode or os.environ.get("FAB_DESKTOP") == "1" or is_termux

    if is_external and password_mode == "pin" and not is_standalone_app:
        allow_insecure = os.environ.get("FAB_ALLOW_INSECURE_NETWORK_PIN", "0").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        if not allow_insecure:
            raise RuntimeError(
                f"[SÉCURITÉ] FAB_HOST={host} (exposition réseau) combiné avec FAB_PASSWORD_MODE=pin (code à 4 chiffres) "
                "est hautement vulnérable au bruteforce. Configurez FAB_PASSWORD_MODE=password dans votre .env, "
                "ou écoutez sur 127.0.0.1, ou définissez FAB_ALLOW_INSECURE_NETWORK_PIN=1 pour outrepasser au besoin."
            )


settings = Settings()

DATABASE_URL = settings.database_url
SESSION_COOKIE_SECURE = settings.session_cookie_secure
DEFAULT_ADMIN_USERNAME = settings.default_admin_username
DEFAULT_ADMIN_PASSWORD = settings.default_admin_password
ENV = settings.env
DEBUG = settings.debug
