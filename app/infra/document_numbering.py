import logging

from app.core.database import db_manager, db_task

logger = logging.getLogger("fabouanes.document_numbering")


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


@db_task
def next_doc_number(doc_type: str, year: int) -> str:
    """
    doc_type : 'BV' (bon de vente) | 'BA' (bon d'achat)
    Retourne : 'BV-2026-00042'
    Thread-safe et concurrent-safe via transaction atomique + advisory lock libéré au commit.
    """
    key = f"seq_{doc_type}_{year}"

    import zlib

    lock_id = zlib.adler32(key.encode("utf-8")) & 0x7FFFFFFF
    with db_manager.db_transaction() as db:
        try:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))
        except Exception as exc:
            logger.debug("pg_advisory_xact_lock unavailable (fallback): %s", exc)

        # 1. Self-healing : Déterminer la séquence maximale existant réellement dans les tables de documents
        max_seq = 0
        if doc_type == "BA":
            cur = db.execute("SELECT doc_number FROM purchase_documents WHERE doc_number LIKE %s", (f"BA-{year}-%",))
            rows = cur.fetchall()
            cur.close()
            for r in rows:
                try:
                    seq_num = int(r["doc_number"].split("-")[-1])
                    if seq_num > max_seq:
                        max_seq = seq_num
                except Exception as exc:
                    logger.debug("Skipped malformed doc_number %r: %s", r.get("doc_number"), exc)
        elif doc_type == "BV":
            cur = db.execute("SELECT doc_number FROM sale_documents WHERE doc_number LIKE %s", (f"BV-{year}-%",))
            rows = cur.fetchall()
            cur.close()
            for r in rows:
                try:
                    seq_num = int(r["doc_number"].split("-")[-1])
                    if seq_num > max_seq:
                        max_seq = seq_num
                except Exception as exc:
                    logger.debug("Skipped malformed doc_number %r: %s", r.get("doc_number"), exc)

        # 2. Si un document avec une séquence plus grande existe, on met à jour la séquence dans app_settings
        if max_seq > 0:
            cur = db.execute("SELECT value FROM app_settings WHERE key = %s", (key,))
            cur_val = cur.fetchone()
            cur.close()
            if not cur_val or _safe_int(cur_val["value"], 0) < max_seq:
                cur = db.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (%s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (key) DO UPDATE
                    SET value = %s, updated_at = CURRENT_TIMESTAMP
                """,
                    (key, str(max_seq), str(max_seq)),
                )
                cur.close()

        # 3. Récupération, incrément atomique et double vérification anti-collision
        while True:
            cur = db.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (%s, '1', CURRENT_TIMESTAMP)
                ON CONFLICT (key) DO UPDATE
                SET value = (
                    CASE
                        WHEN app_settings.value ~ '^[0-9]+$' THEN app_settings.value::int
                        ELSE 0
                    END + 1
                )::text, updated_at = CURRENT_TIMESTAMP
                RETURNING value
            """,
                (key,),
            )
            row = cur.fetchone()
            cur.close()
            seq = _safe_int(row["value"] if row else None, 1)
            candidate = f"{doc_type}-{year}-{seq:05d}"

            # Double vérification finale anti-collision
            if doc_type == "BA":
                cur = db.execute("SELECT id FROM purchase_documents WHERE doc_number = %s", (candidate,))
                exists = cur.fetchone()
                cur.close()
            else:
                cur = db.execute("SELECT id FROM sale_documents WHERE doc_number = %s", (candidate,))
                exists = cur.fetchone()
                cur.close()

            if not exists:
                return candidate
