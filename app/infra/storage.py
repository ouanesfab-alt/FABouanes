from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.modules.admin.activity_service import write_text_log
from app.core.config import APP_DATA_DIR, DATABASE_URL, settings
from app.core.database import execute_db, get_setting
from app.core.request_state import get_state_value

_logger = logging.getLogger("fabouanes.storage")

BACKUP_DIR = APP_DATA_DIR / "backups"
LOCAL_BACKUP_DIR = BACKUP_DIR / "local"
LOG_DIR = APP_DATA_DIR / "logs"
REPORT_DIR = APP_DATA_DIR / "reports_generated"
NOTES_DIR = APP_DATA_DIR / "notes"
PDF_READER_DIR = APP_DATA_DIR / "pdf_reader"
IMPORT_DIR = APP_DATA_DIR / "imports"
BACKUP_NEEDED_SETTING = "backup_needed"

# Extension des sauvegardes chiffrées
BACKUP_SUFFIX = ".sql.gz.enc"


_ENCRYPTION_KEY_CACHE: dict[str, bytes] = {}
_BACKGROUND_BACKUP_TASKS: set[asyncio.Task[object]] = set()


def _get_encryption_key() -> bytes:
    """Derives (and caches per secret hash) a 256-bit key using PBKDF2-HMAC-SHA256.

    PBKDF2 with 600k iterations provides brute-force resistance while caching avoids
    re-burning ~1s of CPU on every backup/restore/verify call (important on Termux/ARM).
    """
    secret = settings.secret_key.encode("utf-8")
    secret_digest = hashlib.sha256(secret).hexdigest()
    cached = _ENCRYPTION_KEY_CACHE.get(secret_digest)
    if cached is not None:
        return cached
    salt = hashlib.sha256(b"FABOuanes-backup-encryption-v1").digest()[:16]
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=600_000)
    derived = kdf.derive(secret)
    _ENCRYPTION_KEY_CACHE.clear()
    _ENCRYPTION_KEY_CACHE[secret_digest] = derived
    return derived


def _encrypt_file(input_path: Path, output_path: Path) -> None:
    """Encrypts a file using AES-GCM and writes to output_path."""
    key = _get_encryption_key()
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)
    with open(input_path, "rb") as f:
        data = f.read()
    ct = aesgcm.encrypt(nonce, data, None)
    with open(output_path, "wb") as f:
        f.write(nonce + ct)


def _decrypt_file_content(input_path: Path) -> bytes:
    """Decrypts a file and returns its raw bytes."""
    key = _get_encryption_key()
    aesgcm = AESGCM(key)
    with open(input_path, "rb") as f:
        nonce = f.read(12)
        ct = f.read()
    return aesgcm.decrypt(nonce, ct, None)


def _current_user_id() -> int | None:
    user = get_state_value("user")
    if user:
        try:
            return int(user["id"])
        except Exception:
            return None
    return None


def _event_backups_enabled() -> bool:
    return os.environ.get("FAB_ENABLE_EVENT_BACKUPS", "0").strip().lower() in {"1", "true", "yes", "on"}


def mark_backup_needed(reason: str = "event") -> None:
    payload = {
        "event_id": uuid4().hex,
        "reason": str(reason or "event"),
        "marked_at": datetime.now().isoformat(timespec="seconds"),
    }
    execute_db(
        """
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (%s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
        """,
        (BACKUP_NEEDED_SETTING, json.dumps(payload, ensure_ascii=True, sort_keys=True)),
    )

    # Broadcast to connected clients for real-time operations refresh
    try:
        from app.infra.websockets import manager

        manager.broadcast_sync("refresh_operations")
    except Exception as exc:
        _logger.debug("WS refresh_operations broadcast skipped: %s", exc)


def read_backup_marker_value() -> str:
    return get_setting(BACKUP_NEEDED_SETTING, "")


def get_pending_backup_marker(value: str | None = None) -> dict:
    raw = (read_backup_marker_value() if value is None else value).strip()
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except Exception:
        return {"reason": raw, "marked_at": ""}
    return payload if isinstance(payload, dict) else {}


def clear_backup_needed(expected_value: str) -> None:
    if expected_value:
        execute_db(
            "UPDATE app_settings SET value='', updated_at=CURRENT_TIMESTAMP WHERE key=%s AND value=%s",
            (BACKUP_NEEDED_SETTING, expected_value),
        )


def ensure_runtime_dirs() -> None:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    PDF_READER_DIR.mkdir(parents=True, exist_ok=True)
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)


def _sha256_of_file(path: Path) -> str:
    """Calcule le SHA-256 d'un fichier (fonctionne sur .gz aussi)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_pg_dump_binary_path(raw_path: str | None) -> str:
    path_str = (raw_path or "").strip()
    if not path_str or path_str == "pg_dump":
        resolved = shutil.which("pg_dump")
        return resolved or "pg_dump"

    target_path = Path(path_str).resolve()
    if not target_path.exists() or not target_path.is_file():
        raise ValueError(f"Le chemin du binaire pg_dump spécifié n'existe pas : {path_str}")

    executable_name = target_path.name.lower()
    if executable_name not in ("pg_dump", "pg_dump.exe"):
        raise ValueError(f"Binaire non autorisé pour la sauvegarde : {executable_name}. Seul pg_dump est permis.")

    return str(target_path)


def capture_local_backup_snapshot(reason: str = "manual") -> Path:
    """
    Produit une sauvegarde PostgreSQL compressée (.sql.gz).

    Stratégie :
    1. pg_dump  (natif, atomique, fiable)
    2. Fallback Python pg8000  (si pg_dump absent)

    La sauvegarde est écrite dans un fichier temporaire puis renommée
    atomiquement pour éviter les fichiers partiels.
    """
    ensure_runtime_dirs()
    if DATABASE_URL.startswith("sqlite"):
        from app.modules.admin.backup_service import create_hot_sqlite_backup

        return create_hot_sqlite_backup(reason=reason)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_reason = re.sub(r"[^a-zA-Z0-9_-]", "_", str(reason or "backup")).strip("_")[:64] or "backup"
    # Nom final (compressé et chiffré)
    final_name = f"database_{stamp}_{uuid4().hex}_{safe_reason}{BACKUP_SUFFIX}"
    final_path = LOCAL_BACKUP_DIR / final_name

    parsed = urlparse(DATABASE_URL)
    username = parsed.username or "postgres"
    password = parsed.password or ""
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 5432
    database = parsed.path.lstrip("/")

    env = os.environ.copy()
    if password:
        env["PGPASSWORD"] = password

    # ── 1. pg_dump ──────────────────────────────────────────────────────────
    # Écriture dans un fichier temporaire, puis compression, puis chiffrement
    with tempfile.NamedTemporaryFile(
        suffix=".sql",
        dir=LOCAL_BACKUP_DIR,
        delete=False,
    ) as tmp:
        tmp_sql = Path(tmp.name)

    try:
        raw_pg_dump = get_setting("pg_dump_path", "").strip() or "pg_dump"
        pg_dump_bin = validate_pg_dump_binary_path(raw_pg_dump)
        cmd = [
            pg_dump_bin,
            "-h",
            host,
            "-p",
            str(port),
            "-U",
            username,
            "-F",
            "p",  # format texte (plain SQL)
            "--clean",
            "--if-exists",
            "--inserts",
            "--column-inserts",
            "--no-owner",
            "--no-acl",
            "--no-password",
            "-f",
            str(tmp_sql),
            database,
        ]
        sub_kwargs = {
            "env": env,
            "check": True,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "timeout": 180,
        }
        if os.name == "nt":
            sub_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
            if startupinfo_cls is not None:
                si = startupinfo_cls()
                si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
                si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
                sub_kwargs["startupinfo"] = si
        subprocess.run(cmd, **sub_kwargs)
        # Compression
        gz_tmp = tmp_sql.with_name(tmp_sql.stem + ".sql.gz")
        with open(tmp_sql, "rb") as fi, gzip.open(gz_tmp, "wb", compresslevel=6) as fo:
            shutil.copyfileobj(fi, fo)
        tmp_sql.unlink(missing_ok=True)
        # Chiffrement puis renommage atomique
        enc_tmp = tmp_sql.with_name(tmp_sql.stem + ".sql.gz.enc")
        _encrypt_file(gz_tmp, enc_tmp)
        gz_tmp.unlink(missing_ok=True)
        enc_tmp.replace(final_path)
        return final_path

    except Exception as pg_exc:
        _logger.warning("pg_dump failed (%s); falling back to Python pg8000 dump.", pg_exc)
        tmp_sql.unlink(missing_ok=True)
        for leftover in (tmp_sql.with_name(tmp_sql.stem + ".sql.gz"), tmp_sql.with_name(tmp_sql.stem + ".sql.gz.enc")):
            leftover.unlink(missing_ok=True)

    # ── 2. Fallback Python ──────────────────────────────────────────────────
    # Génération via pg8000 dans une transaction READ ONLY pour cohérence.
    try:
        from app.core.database import connect_database

        conn = connect_database(DATABASE_URL)
        try:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY").close()
            # 1. Fetch tables
            cur = conn.execute(
                """
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = 'public'
                ORDER BY tablename
                """
            )
            tables = [r[0] if not hasattr(r, "keys") else r["tablename"] for r in cur.fetchall()]
            cur.close()

            # 2. Fetch foreign key dependencies
            cur = conn.execute(
                """
                SELECT
                    tc.table_name AS child_table,
                    ccu.table_name AS parent_table
                FROM
                    information_schema.table_constraints AS tc
                    JOIN information_schema.key_column_usage AS kcu
                      ON tc.constraint_name = kcu.constraint_name
                      AND tc.table_schema = kcu.table_schema
                    JOIN information_schema.constraint_column_usage AS ccu
                      ON ccu.constraint_name = tc.constraint_name
                      AND ccu.table_schema = tc.table_schema
                WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = 'public'
                """
            )
            deps_raw = cur.fetchall()
            cur.close()

            dependencies = {}
            for dep in deps_raw:
                child = dep[0] if not hasattr(dep, "keys") else dep["child_table"]
                parent = dep[1] if not hasattr(dep, "keys") else dep["parent_table"]
                if child not in dependencies:
                    dependencies[child] = set()
                dependencies[child].add(parent)

            # 3. Topological sort
            visited = {}
            ordered_tables = []

            def visit(node):
                if visited.get(node) == "visiting" or visited.get(node) == "visited":
                    return
                visited[node] = "visiting"
                for parent in dependencies.get(node, []):
                    if parent in tables:
                        visit(parent)
                visited[node] = "visited"
                ordered_tables.append(node)

            for table in tables:
                visit(table)

            with tempfile.NamedTemporaryFile(
                mode="wt",
                suffix=".sql",
                dir=LOCAL_BACKUP_DIR,
                delete=False,
                encoding="utf-8",
            ) as tmp_f:
                tmp_sql2 = Path(tmp_f.name)
                tmp_f.write("-- FABOuanes Fallback SQL Dump (pg8000)\n")
                tmp_f.write(f"-- Created at: {datetime.now().isoformat()}\n\n")
                tmp_f.write("SET CONSTRAINTS ALL DEFERRED;\n\n")

                from app.core.database import validate_identifier

                # Deletions in child-to-parent order
                for table in reversed(ordered_tables):
                    validate_identifier(table)
                    tmp_f.write(f"DELETE FROM {table};\n")
                tmp_f.write("\n")

                # Insertions in parent-to-child order
                for table in ordered_tables:
                    validate_identifier(table)
                    # Colonnes
                    cur = conn.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name=%s "
                        "ORDER BY ordinal_position",
                        (table,),
                    )
                    cols = [r[0] if not hasattr(r, "keys") else r["column_name"] for r in cur.fetchall()]
                    cur.close()

                    # SECURITY: table identifier is strictly validated via validate_identifier(table) above
                    cur = conn.execute(f'SELECT * FROM "{table}"')
                    rows = cur.fetchall()
                    cur.close()

                    cols_str = ", ".join(f'"{column}"' for column in cols)
                    for row in rows:
                        vals = []
                        for position, col in enumerate(cols):
                            val = row[col] if hasattr(row, "keys") else row[position]
                            if val is None:
                                vals.append("NULL")
                            elif isinstance(val, bool):
                                vals.append("TRUE" if val else "FALSE")
                            elif isinstance(val, (bytes, memoryview)):
                                raw_b = bytes(val)
                                vals.append(f"'\\x{raw_b.hex()}'::bytea")
                            elif isinstance(val, float):
                                if math.isnan(val) or math.isinf(val):
                                    vals.append("NULL")
                                else:
                                    vals.append(repr(val))
                            elif isinstance(val, int):
                                vals.append(str(val))
                            elif isinstance(val, (dict, list)):
                                escaped = json.dumps(val, ensure_ascii=False, default=str).replace("'", "''")
                                vals.append(f"'{escaped}'")
                            elif isinstance(val, (datetime, date)):
                                vals.append(f"'{val.isoformat()}'")
                            else:
                                escaped = str(val).replace("'", "''")
                                vals.append(f"'{escaped}'")
                        vals_str = ", ".join(vals)
                        tmp_f.write(f'INSERT INTO "{table}" ({cols_str}) VALUES ({vals_str});\n')
                    tmp_f.write("\n")

        finally:
            conn.close()

        # Compression + chiffrement + renommage atomique
        gz_tmp2 = tmp_sql2.with_name(tmp_sql2.stem + ".sql.gz")
        with open(tmp_sql2, "rb") as fi, gzip.open(gz_tmp2, "wb", compresslevel=6) as fo:
            shutil.copyfileobj(fi, fo)
        tmp_sql2.unlink(missing_ok=True)

        enc_tmp2 = tmp_sql2.with_name(tmp_sql2.stem + ".sql.gz.enc")
        _encrypt_file(gz_tmp2, enc_tmp2)
        gz_tmp2.unlink(missing_ok=True)

        enc_tmp2.replace(final_path)
        return final_path

    except Exception as fe:
        # Never write a fake error dump as a "successful" backup file
        for leftover in (
            locals().get("tmp_sql2"),
            locals().get("gz_tmp2"),
            locals().get("enc_tmp2"),
        ):
            if isinstance(leftover, Path):
                leftover.unlink(missing_ok=True)
        raise RuntimeError(f"Échec de la sauvegarde PostgreSQL (pg_dump et fallback Python) : {fe}") from fe


def backup_database(reason: str = "manual", backup_type: str = "event") -> Path:
    if backup_type == "event" and not _event_backups_enabled():
        mark_backup_needed(reason)
        return APP_DATA_DIR / "database.db"  # Chemin factice — aucune opération ici
    marker = read_backup_marker_value() if backup_type in {"manual", "nightly"} else ""
    target = capture_local_backup_snapshot(reason)
    try:
        from app.modules.admin.backup_service import enqueue_backup_upload

        requested_by = _current_user_id()

        async def queue_snapshot():
            await enqueue_backup_upload(reason, backup_type, target, requested_by_user_id=requested_by)
            if marker:
                await asyncio.to_thread(clear_backup_needed, marker)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():
            task = loop.create_task(queue_snapshot())
            _BACKGROUND_BACKUP_TASKS.add(task)
            task.add_done_callback(_BACKGROUND_BACKUP_TASKS.discard)
        else:
            asyncio.run(queue_snapshot())
    except Exception as cloud_exc:
        write_text_log("errors.log", f"backup queue failed: {cloud_exc}")
    return target


def _restore_statements(script: str) -> list[str]:
    from app.core.database import split_sql_script

    header = re.match(r"\A(?:\s*--[^\n]*\n)*\s*\\restrict[ \t]+([a-zA-Z0-9]+)[ \t]*\r?\n", script)
    if header:
        footer = re.search(r"\n\\unrestrict[ \t]+" + header.group(1) + r"\s*\Z", script)
        if not footer:
            raise RuntimeError("Archive PostgreSQL incomplète : fin de sauvegarde absente.")
        script = script[header.end():footer.start()]
    statements = split_sql_script(script)
    if statements and statements[0].upper() == "BEGIN" and statements[-1].upper() == "COMMIT":
        statements = statements[1:-1]
    if not statements:
        raise RuntimeError("Sauvegarde sans instruction SQL.")
    for statement in statements:
        if re.match(r"(?:BEGIN|COMMIT|END|ROLLBACK|ABORT|START\s+TRANSACTION|PREPARE\s+TRANSACTION)\b", statement, re.I):
            raise RuntimeError("Transaction interne incompatible avec une restauration atomique.")
    return statements


def restore_database_from(path_str: str) -> None:
    """
    Restaure la BDD depuis un fichier .sql.gz (ou .sql legacy).

    Sécurité :
    - Vérifie le SHA-256 stocké dans backup_jobs (si disponible)
    - Exécute tout dans UNE SEULE transaction PostgreSQL
    - En cas d'erreur → ROLLBACK complet, BDD inchangée
    """
    path = Path(path_str)
    stored_sha256 = _get_stored_sha256(path)
    verify_backup_file(path, expected_sha256=stored_sha256)

    from app.core.database import db_manager

    # Lire le SQL (déchiffrement puis décompression si applicable)
    if path.name.endswith(".enc"):
        decrypted_bytes = _decrypt_file_content(path)
        if path.name.endswith(".sql.gz.enc"):
            sql_content = gzip.decompress(decrypted_bytes).decode("utf-8")
        else:
            sql_content = decrypted_bytes.decode("utf-8")
    elif path.suffix == ".gz" or path.name.endswith(".sql.gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fz:
            sql_content = fz.read()
    else:
        sql_content = path.read_text(encoding="utf-8")

    statements = _restore_statements(sql_content)
    engine = db_manager.create_database_engine(DATABASE_URL)
    try:
        with engine.begin() as conn:
            for statement in statements:
                conn.exec_driver_sql(statement)
            conn.exec_driver_sql("""
                DO $restore$
                DECLARE
                    target RECORD;
                    sequence_name text;
                    highest_id bigint;
                BEGIN
                    IF EXISTS (SELECT FROM pg_matviews WHERE schemaname = 'public' AND matviewname = 'mv_client_balances') THEN
                        REFRESH MATERIALIZED VIEW public.mv_client_balances;
                    END IF;
                    FOR target IN
                        SELECT table_name, column_name FROM information_schema.columns
                        WHERE table_schema = 'public' AND (column_default LIKE 'nextval%' OR is_identity = 'YES')
                    LOOP
                        sequence_name := pg_get_serial_sequence(format('public.%I', target.table_name), target.column_name);
                        IF sequence_name IS NOT NULL THEN
                            EXECUTE format('SELECT max(%I) FROM public.%I', target.column_name, target.table_name) INTO highest_id;
                            IF highest_id IS NOT NULL AND COALESCE(pg_sequence_last_value(sequence_name::regclass), 0) < highest_id THEN
                                EXECUTE format('ALTER SEQUENCE %s RESTART WITH %s', sequence_name::regclass, highest_id + 1);
                            END IF;
                        END IF;
                    END LOOP;
                END $restore$;
            """)
    except Exception as exc:
        raise RuntimeError("Restauration annulée (ROLLBACK) : échec de la transaction PostgreSQL.") from exc
    finally:
        engine.dispose()

    try:
        from app.infra.perf_cache import clear_cache

        clear_cache()
    except Exception as exc:
        _logger.debug("Cache clear skipped after restore: %s", exc)


def _get_stored_sha256(backup_path: Path) -> str | None:
    """Récupère le SHA-256 stocké lors de la création de la sauvegarde."""
    try:
        row = _query_backup_sha256(backup_path.name)
        if row:
            ctx = json.loads(row.get("context_json") or "{}")
            return ctx.get("sha256") or None
    except Exception as exc:
        _logger.debug("Could not read stored backup SHA-256: %s", exc)
    return None


def _query_backup_sha256(filename: str):
    """Cherche le job de sauvegarde correspondant au nom de fichier."""
    try:
        from app.core.database import query_db

        # La colonne local_path contient le chemin complet
        rows = query_db(
            "SELECT context_json FROM backup_jobs WHERE local_path LIKE %s ORDER BY id DESC LIMIT 1",
            (f"%{filename}",),
        )
        return dict(rows[0]) if rows else None
    except Exception:
        return None


def verify_backup_file(path: Path, *, expected_sha256: str | None = None) -> dict[str, object]:
    """
    Vérifie l'intégrité du fichier de sauvegarde.

    - Vérifie l'existence et la lisibilité du fichier
    - Vérifie le SHA-256 si un hash attendu est fourni
    - Contrôle que le contenu ressemble à du SQL PostgreSQL valide
    """
    if not path.exists() or not path.is_file():
        raise RuntimeError("Fichier de sauvegarde introuvable.")

    # ── Vérification du SHA-256 ──────────────────────────────────────────────
    if expected_sha256:
        actual = _sha256_of_file(path)
        if actual.lower() != expected_sha256.lower():
            raise RuntimeError(
                f"Intégrité corrompue : SHA-256 attendu {expected_sha256[:16]}… "
                f"calculé {actual[:16]}… — restauration annulée."
            )

    # ── Vérification du contenu ──────────────────────────────────────────────
    try:
        if path.name.endswith(".enc"):
            decrypted_bytes = _decrypt_file_content(path)
            if path.name.endswith(".sql.gz.enc"):
                head_bytes = gzip.decompress(decrypted_bytes)[:2048]
            else:
                head_bytes = decrypted_bytes[:2048]
            head = head_bytes.decode("utf-8", errors="replace")
        elif path.suffix == ".gz" or path.name.endswith(".sql.gz"):
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fz:
                head = fz.read(2048)
        else:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                head = f.read(2048)

        if "postgresql backup failed." in head.lower():
            raise RuntimeError("Sauvegarde invalide : ce fichier contient un marqueur d'erreur de sauvegarde.")

        sql_keywords = ("--", "CREATE", "INSERT", "SET", "BEGIN", "COPY", "ALTER")
        if not any(kw in head for kw in sql_keywords):
            raise RuntimeError("Sauvegarde invalide : format SQL PostgreSQL non reconnu.")

    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Impossible de lire la sauvegarde : {exc}") from exc

    return {
        "ok": True,
        "engine": "postgres",
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": _sha256_of_file(path),
        "sha256_verified": expected_sha256 is not None,
        "compressed": path.name.endswith(".sql.gz") or path.name.endswith(".sql.gz.enc"),
    }


def get_google_drive_sync_dir() -> Path | None:
    raw = get_setting("gdrive_backup_dir", "").strip()
    if raw and Path(raw).exists():
        return Path(raw)

    home = Path.home()
    candidates = [
        home / "Google Drive",
        home / "Mon Drive",
        home / "My Drive",
        Path("G:/Mon Drive"),
        Path("G:/My Drive"),
        Path("/sdcard/Download/FABOuanes_Backups"),
        Path("/storage/emulated/0/Download/FABOuanes_Backups"),
    ]
    for c in candidates:
        if c.exists() and c.is_dir():
            return c
    return None


def list_restore_backups() -> list[dict[str, str]]:
    backups: list[dict[str, str]] = []
    seen_names: set[str] = set()
    # Chercher .sql.gz.enc en priorité, puis .sql.gz, puis .sql pour rétrocompatibilité
    patterns = ["*.sql.gz.enc", "*.sql.gz", "*.sql"]
    for pattern in patterns:
        for path in sorted(LOCAL_BACKUP_DIR.glob(pattern), reverse=True):
            if path.name in seen_names:
                continue
            seen_names.add(path.name)
            backups.append(
                {
                    "value": f"local:{path.name}",
                    "name": path.name,
                    "source": "local",
                    "label": f"Local - {path.name}",
                }
            )
    sync_dir = get_google_drive_sync_dir()
    if sync_dir and sync_dir.exists():
        for pattern in patterns:
            for path in sorted(sync_dir.glob(pattern), reverse=True):
                if path.name in seen_names:
                    continue
                seen_names.add(path.name)
                backups.append(
                    {
                        "value": f"drive:{path.name}",
                        "name": path.name,
                        "source": "drive",
                        "label": f"Google Drive - {path.name}",
                    }
                )
    return backups


def resolve_backup_path(backup_value: str) -> Path | None:
    raw = (backup_value or "").strip()
    if not raw or "\x00" in raw:
        return None
    if ":" in raw:
        source, name = raw.split(":", 1)
    else:
        source, name = "local", raw
    # Reject any path traversal sequence or directory separator
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    safe_name = Path(name).name
    if safe_name != name:
        return None
    if source == "local":
        base = LOCAL_BACKUP_DIR.resolve()
        path = (base / safe_name).resolve()
        if not path.is_relative_to(base):
            return None
        return path if path.exists() else None
    if source in {"drive", "cloud"}:
        sync_dir = get_google_drive_sync_dir()
        if sync_dir:
            base = sync_dir.resolve()
            path = (base / safe_name).resolve()
            if not path.is_relative_to(base):
                return None
            return path if path.exists() else None
    return None
