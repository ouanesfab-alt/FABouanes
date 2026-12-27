from __future__ import annotations

import base64
from collections.abc import Iterable
from decimal import Decimal
import json
import math
import os
import secrets
import shutil
from time import time
from typing import Any, Dict, List, Tuple
import uuid

from sqlmodel import col
from sqlalchemy import column, table
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import delete, func, literal, literal_column, select
from werkzeug.utils import secure_filename

from app.core.events import DomainEvent, emit
from app.core.exceptions import ConflictError, ValidationError
from pathlib import Path
from app.modules.admin.excel_import_service import parse_client_history_excel
from app.core.models import Client, ClientHistory, ClientKey
from app.infra.perf_cache import async_cached_result, invalidate_client_cache
from app.core.security import decrypt_val, encrypt_val
from app.infra.storage import IMPORT_DIR, ensure_runtime_dirs
from app.modules.clients.repository import ClientRepository
from app.modules.clients.schemas import ClientCreateSchema, ClientUpdateSchema
from app.utils.phone_normalize import normalize_phone_number

_IMPORT_PREVIEW_TTL_SECONDS = 30 * 60


class ClientService:
    """Asynchronous business service layer for Clients."""

    def __init__(self, session: AsyncSession):
        self.repo = ClientRepository(session)

    @staticmethod
    def _decrypted_copy(client: Client, key: bytes | None) -> Client:
        result = Client(**client.model_dump())
        result.phone = decrypt_val(client.phone, key)
        result.address = decrypt_val(client.address, key)
        return result

    async def _decrypt_client(self, client: Client) -> Client:
        stmt = select(ClientKey.client_id, ClientKey.encryption_key).where(ClientKey.client_id == client.id)
        res = await self.repo.session.execute(stmt)
        row = res.mappings().first()
        key = base64.b64decode(row["encryption_key"]) if row and row.get("encryption_key") else None

        return self._decrypted_copy(client, key)

    async def _decrypt_clients(self, clients: List[Client]) -> List[Client]:
        if not clients:
            return clients
        client_ids = [c.id for c in clients if c.id]
        if not client_ids:
            return clients

        stmt = select(ClientKey.client_id, ClientKey.encryption_key).where(col(ClientKey.client_id).in_(client_ids))
        res = await self.repo.session.execute(stmt)
        keys_map = {}
        for row in res.all():
            keys_map[row[0]] = base64.b64decode(row[1])

        return [self._decrypted_copy(client, keys_map.get(client.id)) for client in clients]

    async def shred_client(self, client_id: int) -> bool:
        """Shreds a client's sensitive PII."""
        client = await self.repo.get_by_id(client_id)
        if not client:
            return False

        # Delete key
        await self.repo.session.execute(delete(ClientKey).where(ClientKey.client_id == client_id))

        # Set phone & address to "[SHREDDED]"
        client.phone = "[SHREDDED]"
        client.address = "[SHREDDED]"

        await self.repo.update(client)
        invalidate_client_cache(client_id)

        emit(
            DomainEvent(
                "update",
                "client",
                client_id,
                f"Client #{client_id} anonymisé par crypto-shredding",
                after=client.model_dump(),
            )
        )
        return True

    async def get_client(self, client_id: int) -> Client | None:
        """Fetch client by ID."""
        client = await self.repo.get_by_id(client_id)
        return await self._decrypt_client(client) if client is not None else None

    async def list_clients(
        self, search: str | None = None, page: int = 1, page_size: int = 25
    ) -> Tuple[List[Client], int]:
        """List paginated clients."""
        clients, total = await self.repo.list_clients(search, page, page_size)
        return await self._decrypt_clients(clients), total

    async def list_clients_with_stats(
        self, search: str | None = None, page: int = 1, page_size: int = 25
    ) -> Tuple[List[dict], int]:
        """Lists clients with calculated statistics and balance from the database view."""
        cws_cols = [column(c.name) for c in Client.__table__.columns] + [
            column("current_balance"),
            column("total_sales"),
            (column("total_versements") + column("total_avances")).label("total_payments"),
        ]
        cws = table("clients_with_stats", *cws_cols[: -1], column("total_versements"), column("total_avances"))
        stmt = select(*cws_cols).select_from(cws)

        if search:
            pat = f"%{search.strip()}%"
            stmt = stmt.where(
                column("name").ilike(pat) | column("phone").ilike(pat) | column("address").ilike(pat)
            )

        offset = (page - 1) * page_size
        paginated = (
            stmt.add_columns(func.count().over().label("_total_count"))
            .order_by(literal_column("name"), literal_column("id"))
            .offset(offset)
            .limit(page_size)
        )

        res = await self.repo.session.execute(paginated)
        rows = [dict(row._mapping) for row in res.fetchall()]
        if not rows and offset > 0:
            total = await self.repo.session.scalar(select(func.count()).select_from(stmt.subquery()))
            return [], int(total or 0)

        if rows:
            client_ids = [c["id"] for c in rows if c.get("id")]
            if client_ids:
                import base64

                from app.core.security import decrypt_val

                stmt_keys = select(ClientKey.client_id, ClientKey.encryption_key).where(
                    col(ClientKey.client_id).in_(client_ids)
                )
                res_keys = await self.repo.session.execute(stmt_keys)
                keys_map = {}
                for row in res_keys.all():
                    keys_map[row[0]] = base64.b64decode(row[1])

                for client in rows:
                    key = keys_map.get(client["id"])
                    client["phone"] = decrypt_val(client["phone"], key)
                    client["address"] = decrypt_val(client["address"], key)

        total = int(rows[0]["_total_count"]) if rows else 0
        return rows, total

    async def create_client(
        self, schema: ClientCreateSchema, *, _pending_events: list[DomainEvent] | None = None
    ) -> Client:
        """Create and persist a new client."""
        existing = await self.repo.find_by_name(schema.name)
        if existing:
            raise ConflictError(f"Un client nommé '{schema.name}' existe déjà.")

        client = Client(
            name=schema.name,
            phone="",
            address="",
            notes=schema.notes,
            opening_credit=schema.opening_credit,
            credit_limit=schema.credit_limit,
        )
        created = await self.repo.create(client)

        key = os.urandom(32)
        b64_key = base64.b64encode(key).decode("utf-8")

        ck = ClientKey(client_id=created.id, encryption_key=b64_key)
        self.repo.session.add(ck)
        await self.repo.session.flush()

        normalized_phone = normalize_phone_number(schema.phone or "")
        created.phone = encrypt_val(normalized_phone, key)
        created.address = encrypt_val(schema.address, key)

        updated = await self.repo.update(created)
        decrypted = await self._decrypt_client(updated)

        # Publish domain event for auditing/logging
        event = DomainEvent(
            "create",
            "client",
            decrypted.id,
            f"Nouveau client créé: {decrypted.name}",
            after=decrypted.model_dump(),
        )
        if _pending_events is not None:
            _pending_events.append(event)
        else:
            emit(event)
        return decrypted

    async def update_client(
        self, client_id: int, schema: ClientUpdateSchema, *, _pending_events: list[DomainEvent] | None = None
    ) -> Client | None:
        """Update properties of an existing client."""
        client = await self.repo.get_by_id(client_id)
        if not client:
            return None

        existing = await self.repo.find_by_name(schema.name)
        if existing and existing.id != client_id:
            raise ConflictError(f"Un client nommé '{schema.name}' existe déjà.")

        # Fetch key
        stmt_key = select(ClientKey.client_id, ClientKey.encryption_key).where(ClientKey.client_id == client.id)
        res = await self.repo.session.execute(stmt_key)
        row = res.mappings().first()
        key = base64.b64decode(row["encryption_key"]) if row and row.get("encryption_key") else None
        if not key:
            key = os.urandom(32)
            b64_key = base64.b64encode(key).decode("utf-8")
            ck = ClientKey(client_id=client.id, encryption_key=b64_key)
            self.repo.session.add(ck)
            await self.repo.session.flush()

        decrypted_before = Client(
            id=client.id,
            name=client.name,
            phone=decrypt_val(client.phone, key),
            address=decrypt_val(client.address, key),
            notes=client.notes,
            opening_credit=client.opening_credit,
            credit_limit=client.credit_limit,
            created_at=client.created_at,
            updated_at=client.updated_at,
        )
        before_dump = decrypted_before.model_dump()

        client.name = schema.name
        provided = schema.model_fields_set
        if "phone" in provided:
            client.phone = encrypt_val(normalize_phone_number(schema.phone or ""), key)
        if "address" in provided:
            client.address = encrypt_val(schema.address, key)
        if "notes" in provided:
            client.notes = schema.notes
        if "opening_credit" in provided:
            client.opening_credit = schema.opening_credit
        if schema.credit_limit is not None:
            client.credit_limit = schema.credit_limit

        updated = await self.repo.update(client)

        # Invalidate cache for this specific client
        if _pending_events is None:
            invalidate_client_cache(client_id)

        decrypted_after = await self._decrypt_client(updated)

        # Publish domain event for auditing/logging
        event = DomainEvent(
            "update",
            "client",
            decrypted_after.id,
            f"Client mis à jour: {decrypted_after.name}",
            before=before_dump,
            after=decrypted_after.model_dump(),
        )
        if _pending_events is not None:
            _pending_events.append(event)
        else:
            emit(event)
        return decrypted_after

    async def delete_client(self, client_id: int) -> bool:
        """Delete an existing client (only if no operations linked)."""
        client = await self.repo.get_by_id(client_id)
        if not client:
            return False

        if await self.has_operations(client_id):
            raise ValidationError(
                "Impossible de supprimer ce client car il possède des opérations historiques (ventes ou règlements) associées."
            )

        before_dump = client.model_dump()

        try:
            await self.repo.session.execute(delete(ClientKey).where(ClientKey.client_id == client_id))
            success = await self.repo.delete(client_id)
        except IntegrityError as exc:
            raise ValidationError(
                "Impossible de supprimer ce client car il possède des opérations historiques (ventes ou règlements) associées."
            ) from exc

        if success:
            invalidate_client_cache(client_id)
            emit(
                DomainEvent(
                    "delete",
                    "client",
                    client_id,
                    f"Suppression client #{client_id}",
                    before=before_dump,
                )
            )

        return success

    async def has_operations(self, client_id: int) -> bool:
        """Check if client has linked sales or payments."""
        return await self.repo.has_operations(client_id)

    async def get_client_detail_context(self, client_id: int) -> Dict[str, Any] | None:
        """Build full client detail context with timeline and stats (async)."""
        async def _load():
            client = await self.get_client(client_id)
            if not client:
                return None

            events = await self.repo.get_timeline(client_id)

            timeline = []
            created_at_str = (
                client.created_at.isoformat()
                if hasattr(client.created_at, "isoformat")
                else str(client.created_at or "")
            )

            opening_dec = Decimal(str(client.opening_credit or 0))
            if opening_dec > Decimal("0"):
                timeline.append(
                    {
                        "row_id": None,
                        "document_id": None,
                        "sort_sequence": 0,
                        "event_date": created_at_str[:10],
                        "designation": "Credit initial (reprise Excel)",
                        "purchase_amount": float(opening_dec),
                        "payment_amount": 0.0,
                        "event_type": "opening",
                    }
                )

            for row in events:
                item = dict(row)
                dt_val = item.get("event_date")
                if hasattr(dt_val, "strftime"):
                    item["event_date"] = dt_val.strftime("%Y-%m-%d")
                elif hasattr(dt_val, "isoformat"):
                    item["event_date"] = dt_val.isoformat()[:10]
                else:
                    item["event_date"] = str(dt_val or "")[:10]

                if item["event_type"] in ("sale_finished", "sale_raw"):
                    suffix = " (matière première)" if item["event_type"] == "sale_raw" else ""
                    if str(item.get("sale_type") or "").lower() == "cash":
                        suffix += " (comptant)"
                    qty = _format_quantity(item["quantity"])
                    unit = item["unit"] or ""
                    item["designation"] = f"{item['item_name']}{suffix} - {qty} {unit}".strip()
                timeline.append(item)

            running_dec = Decimal("0")
            for item in timeline:
                running_dec += Decimal(str(item.get("purchase_amount", 0) or 0))
                running_dec -= Decimal(str(item.get("payment_amount", 0) or 0))
                item["running_balance"] = float(running_dec)

            total_sales_dec = sum(
                (
                    Decimal(str(item["purchase_amount"] or 0))
                    for item in timeline
                    if item["event_type"] in ("sale_finished", "sale_raw")
                ),
                Decimal("0"),
            )
            total_credit_sales_dec = sum(
                (
                    Decimal(str(item["purchase_amount"] or 0))
                    for item in timeline
                    if item["event_type"] in ("sale_finished", "sale_raw")
                    and str(item.get("sale_type") or "").lower() == "credit"
                ),
                Decimal("0"),
            )
            total_advance_dec = sum(
                (
                    Decimal(str(item["payment_amount"] or 0))
                    for item in timeline
                    if item["event_type"] == "advance"
                ),
                Decimal("0"),
            )
            total_paid_dec = sum(
                (
                    Decimal(str(item["payment_amount"] or 0))
                    for item in timeline
                    if item["event_type"] == "payment"
                ),
                Decimal("0"),
            )

            stats = {
                "opening_credit": float(opening_dec),
                "total_sales": float(total_sales_dec),
                "credit_sales_total": float(opening_dec + total_credit_sales_dec),
                "credit_sales_excluding_opening": float(total_credit_sales_dec),
                "total_paid": float(total_paid_dec),
                "total_advance": float(total_advance_dec),
                "current_balance": float(running_dec),
            }

            # Convert client to dict for template compatibility
            client_dict = {
                "id": client.id,
                "name": client.name,
                "phone": client.phone,
                "address": client.address,
                "notes": client.notes,
                "opening_credit": client.opening_credit,
                "created_at": client.created_at,
                "updated_at": client.updated_at,
            }

            return {
                "client": client_dict,
                "timeline": timeline,
                "stats": stats,
                "client_balance": float(running_dec),
            }

        return await async_cached_result(("client_detail", int(client_id)), _load, ttl_seconds=30.0)

    async def get_history_page_context(
        self, client_id: int, page: int = 1, page_size: int = 15
    ) -> Dict[str, Any] | None:
        """Build paginated history context for client history page."""
        client = await self.get_client(client_id)
        if not client:
            return None

        rows, total = await self.repo.get_history_paginated(client_id, page, page_size)
        total_pages = math.ceil(total / page_size) if page_size > 0 else 1
        stats = await self.repo.get_history_stats(client_id)

        balance = await self.repo.get_balance(client_id)
        client_balance = balance if balance is not None else float(client.opening_credit)

        client_dict = {
            "id": client.id,
            "name": client.name,
            "phone": client.phone,
            "address": client.address,
            "notes": client.notes,
            "opening_credit": client.opening_credit,
            "created_at": client.created_at,
            "updated_at": client.updated_at,
        }

        return {
            "client": client_dict,
            "client_balance": client_balance,
            "history": rows,
            "stats": stats,
            "page": page,
            "total_pages": total_pages,
            "total": total,
        }

    # --- EXCEL IMPORT LOGIC ---

    def _preview_path(self, token: str):
        clean = "".join(ch for ch in str(token or "") if ch.isalnum() or ch in {"-", "_"})
        if not clean:
            raise ValueError("Jeton de previsualisation invalide")
        return IMPORT_DIR / f"client_import_preview_{clean}.json"

    def _save_client_import_preview(self, rows: list[dict]) -> str:
        ensure_runtime_dirs()
        token = secrets.token_urlsafe(24)
        payload = {"created_at": time(), "rows": rows}
        self._preview_path(token).write_text(json.dumps(payload, ensure_ascii=True, default=str), encoding="utf-8")
        return token

    def _load_client_import_preview(self, token: str) -> list[dict]:
        path = self._preview_path(token)
        if not path.exists():
            raise ValueError("Previsualisation expiree ou introuvable")
        payload = json.loads(path.read_text(encoding="utf-8"))
        created_at = float(payload.get("created_at") or 0)
        if created_at <= 0 or (time() - created_at) > _IMPORT_PREVIEW_TTL_SECONDS:
            path.unlink(missing_ok=True)
            raise ValueError("Previsualisation expiree")
        rows = payload.get("rows") or []
        if not isinstance(rows, list):
            raise ValueError("Previsualisation invalide")
        return rows

    def _discard_client_import_preview(self, token: str) -> None:
        self._preview_path(token).unlink(missing_ok=True)

    async def _parse_client_import_files(self, files: Iterable[Any]) -> dict[str, Any]:
        ensure_runtime_dirs()
        parsed_rows = []
        errors = []
        seen: set[str] = set()
        duplicates: list[str] = []
        for index, uploaded in enumerate(files):
            if not uploaded or not uploaded.filename:
                continue
            filename = secure_filename(uploaded.filename)
            if not filename.lower().endswith((".xlsx", ".xlsm")):
                errors.append(f"{filename}: format non supporte")
                continue
            temp_path = IMPORT_DIR / f"{uuid.uuid4().hex}_{index}_{filename}"
            try:
                self._save_uploaded_file(uploaded, temp_path)
                data = parse_client_history_excel(str(temp_path), original_filename=uploaded.filename)
                rows = data.get("rows", [])
                opening = (
                    float(rows[-1].get("solde_cumule") or 0.0)
                    if rows
                    else float(data.get("solde_final") or 0.0)
                )

                client_name_val = data.get("client_name") or Path(filename).stem.replace("_", " ").strip()
                name_key = str(client_name_val).strip().casefold()
                if not name_key or name_key in ("client inconnu", "nom du client"):
                    errors.append(f"{filename}: nom client introuvable")
                    continue
                if name_key in seen:
                    duplicates.append(client_name_val)
                    continue
                seen.add(name_key)

                existing = await self.repo.find_by_name(name_key)
                parsed_rows.append(
                    {
                        "filename": filename,
                        "name": client_name_val,
                        "phone": data.get("phone") or "",
                        "address": "",
                        "opening_credit": opening,
                        "history_count": data["history_count"],
                        "status": "update" if existing else "create",
                        "existing_id": existing.id if existing else None,
                        "history_rows": rows,
                        "warnings": data.get("warnings") or [],
                        "nb_ecarts_solde": data.get("nb_ecarts_solde", 0),
                        "nb_dates_estimees": data.get("nb_dates_estimees", 0),
                        "nb_dates_hors_ordre": data.get("nb_dates_hors_ordre", 0),
                    }
                )
            except Exception as exc:
                errors.append(f"{filename}: {exc}")
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return {"rows": parsed_rows, "errors": errors, "duplicates": duplicates}

    def _save_uploaded_file(self, uploaded, temp_path) -> None:
        if hasattr(uploaded, "save"):
            uploaded.save(temp_path)
            return
        file_obj = getattr(uploaded, "file", None)
        if file_obj is not None:
            try:
                file_obj.seek(0)
            except (AttributeError, OSError):
                pass
            with open(temp_path, "wb") as output:
                shutil.copyfileobj(file_obj, output)
            return
        content = uploaded if isinstance(uploaded, (bytes, bytearray)) else bytes(uploaded)
        with open(temp_path, "wb") as output:
            output.write(content)

    async def preview_clients_from_files(self, files):
        parsed = await self._parse_client_import_files(files)
        token = ""
        if parsed["rows"] and not parsed["errors"] and not parsed["duplicates"]:
            token = self._save_client_import_preview(parsed["rows"])
        return {
            "rows": parsed["rows"],
            "errors": parsed["errors"],
            "duplicates": parsed["duplicates"],
            "created": sum(1 for row in parsed["rows"] if row["status"] == "create"),
            "updated": sum(1 for row in parsed["rows"] if row["status"] == "update"),
            "token": token,
        }

    async def _import_parsed_client_rows(self, rows: list[dict]):
        seen: set[str] = set()
        duplicate_names: list[str] = []
        for row in rows:
            name_key = str(row.get("name") or "").strip().casefold()
            if not name_key:
                duplicate_names.append(str(row.get("filename") or "ligne sans nom"))
            elif name_key in seen:
                duplicate_names.append(str(row.get("name") or name_key))
            seen.add(name_key)
        if duplicate_names:
            return {
                "created": 0,
                "updated": 0,
                "errors": [f"Doublon dans les fichiers: {name}" for name in duplicate_names],
                "preview": rows,
            }

        created = 0
        updated = 0
        errors = []
        pending_events: list[DomainEvent] = []
        try:
            # Pre-load all existing clients in one query to avoid N calls.
            stmt = select(Client)
            res = await self.repo.session.execute(stmt)
            all_clients = res.scalars().all()

            # Decrypt existing clients to compare phone and address
            clients_list = await self._decrypt_clients(list(all_clients))

            # Build lookup by normalized name
            clients_by_name: dict[str, Client] = {}
            for c in clients_list:
                key = str(c.name).strip().casefold()
                clients_by_name[key] = c

            from datetime import date

            for row in rows:
                name_key = str(row["name"]).strip().casefold()
                existing = clients_by_name.get(name_key)
                if existing:
                    assert existing.id is not None
                    existing_id = existing.id
                    phone_to_set = existing.phone or row.get("phone") or ""
                    address_to_set = existing.address or row.get("address") or ""
                    safe_opening = max(0.0, float(row.get("opening_credit") or 0.0))
                    schema = ClientUpdateSchema(
                        name=existing.name or row.get("name"),
                        phone=phone_to_set,
                        address=address_to_set,
                        notes=existing.notes or "",
                        opening_credit=safe_opening,
                    )
                    await self.update_client(existing_id, schema, _pending_events=pending_events)
                    updated += 1
                    client_id = existing_id
                else:
                    safe_opening = max(0.0, float(row.get("opening_credit") or 0.0))
                    schema = ClientCreateSchema(
                        name=row["name"],
                        phone=row["phone"] or "",
                        address=row["address"] or "",
                        notes="",
                        opening_credit=safe_opening,
                    )
                    created_client = await self.create_client(schema, _pending_events=pending_events)
                    created += 1
                    assert created_client.id is not None
                    client_id = created_client.id

                # Save history rows if present
                if "history_rows" in row and row["history_rows"]:
                    # Supprimer l'ancien historique Excel importé
                    await self.repo.session.execute(
                        delete(ClientHistory).where(
                            ClientHistory.client_id == client_id, ClientHistory.source == "import_excel"
                        )
                    )
                    history_objs = []
                    for r in row["history_rows"]:
                        dt_val = r.get("date")
                        if isinstance(dt_val, str):
                            try:
                                op_date = date.fromisoformat(dt_val.strip())
                            except ValueError as exc:
                                raise ValueError(f"Date d'historique invalide: {dt_val!r}") from exc
                        elif dt_val is None:
                            raise ValueError("Date d'historique manquante dans le fichier Excel.")
                        else:
                            op_date = dt_val

                        history_objs.append(
                            ClientHistory(
                                client_id=client_id,
                                operation_date=op_date,
                                designation=r["designation"],
                                montant_achat=r["montant_achat"],
                                montant_verse=r["montant_verse"],
                                solde_cumule=r["solde_cumule"],
                                ordre_import=r["ordre_import"],
                                source="import_excel",
                            )
                        )
                    self.repo.session.add_all(history_objs)
            await self.repo.session.commit()
        except Exception as exc:
            await self.repo.session.rollback()
            pending_events.clear()
            errors.append(f"Import annule: {exc}")
            created = 0
            updated = 0

        if not errors:
            for event in pending_events:
                if event.action == "update" and event.entity_id is not None:
                    invalidate_client_cache(event.entity_id)
                emit(event)
            from app.infra.storage import mark_backup_needed

            mark_backup_needed("import_excel")
        return {"created": created, "updated": updated, "errors": errors, "preview": rows}

    async def import_clients_from_preview(self, token: str):
        try:
            rows = self._load_client_import_preview(token)
        except Exception as exc:
            return {"created": 0, "updated": 0, "errors": [str(exc)], "preview": []}
        result = await self._import_parsed_client_rows(rows)
        if not result["errors"]:
            self._discard_client_import_preview(token)
        return result

    async def import_clients_from_files(self, files):
        parsed = await self._parse_client_import_files(files)
        if parsed["errors"] or parsed["duplicates"]:
            errors = list(parsed["errors"])
            errors.extend(f"Doublon dans les fichiers: {name}" for name in parsed["duplicates"])
            return {"created": 0, "updated": 0, "errors": errors, "preview": parsed["rows"]}
        return await self._import_parsed_client_rows(parsed["rows"])

    # --- CLIENT HISTORY EXCEL IMPORT ---

    async def import_client_history_from_excel(
        self, file_path: str, client_id: int | None = None, force_reimport: bool = True,
        *, original_filename: str | None = None,
    ) -> dict:
        """
        Importe l'historique complet d'un client à partir de son fichier Excel.
        """
        # 1. Parser le fichier Excel
        data = parse_client_history_excel(file_path, original_filename=original_filename)
        client_name = data["client_name"]
        rows = data["rows"]

        # Le dernier solde cumulé de l'historique = la dette actuelle réelle du client
        # (rows[0] = solde d'ouverture initial, rows[-1] = solde final après tous mouvements)
        raw_opening = rows[-1]["solde_cumule"] if rows else 0.0
        opening_credit = max(0.0, float(raw_opening or 0.0))

        # 2. Résoudre ou créer le client
        excel_phone = str(data.get("phone") or "").strip()
        pending_events: list[DomainEvent] = []
        if client_id is not None:
            # Vérifier que le client existe
            client = await self.repo.get_by_id(client_id)
            if not client:
                raise ValueError(f"Le client spécifié (ID {client_id}) n'existe pas.")
        else:
            # Recherche par nom (insensible à la casse, espaces nettoyés)
            client = await self.repo.find_by_name(client_name)
            if client:
                client_id = client.id
            else:
                # Créer le client avec le solde de départ comme opening_credit
                schema = ClientCreateSchema(
                    name=client_name, phone=excel_phone, address="", notes="", opening_credit=opening_credit
                )
                created = await self.create_client(schema, _pending_events=pending_events)
                client_id = created.id

        # 3. Vérifier s'il y a déjà un historique importé
        assert client_id is not None
        stmt_hist = (
            select(literal(1))
            .where(ClientHistory.client_id == client_id)
            .where(ClientHistory.source == "import_excel")
            .limit(1)
        )
        res_hist = await self.repo.session.execute(stmt_hist)
        existing_history = res_hist.first() is not None

        if existing_history:
            if not force_reimport:
                raise ValueError(
                    f"Un historique Excel importé existe déjà pour le client '{client_name}' "
                    "et force_reimport est désactivé."
                )
            # Supprimer l'ancien historique Excel importé
            stmt_del = delete(ClientHistory).where(
                ClientHistory.client_id == client_id, ClientHistory.source == "import_excel"
            )
            await self.repo.session.execute(stmt_del)

        # 4. Mettre à jour le solde (opening_credit) et le téléphone manquant du client
        client_to_update = await self.repo.get_by_id(client_id)
        if client_to_update:
            client_to_update.opening_credit = Decimal(str(opening_credit))
            stmt_key = select(ClientKey.client_id, ClientKey.encryption_key).where(
                ClientKey.client_id == client_to_update.id
            )
            res_key = await self.repo.session.execute(stmt_key)
            key_row = res_key.mappings().first()
            key = base64.b64decode(key_row["encryption_key"]) if key_row and key_row.get("encryption_key") else None
            if not key:
                key = os.urandom(32)
                b64_key = base64.b64encode(key).decode("utf-8")
                self.repo.session.add(ClientKey(client_id=client_to_update.id, encryption_key=b64_key))
                await self.repo.session.flush()
            existing_phone = decrypt_val(client_to_update.phone, key) if client_to_update.phone else ""
            if excel_phone and not str(existing_phone or "").strip():
                normalized_phone = normalize_phone_number(excel_phone)
                client_to_update.phone = encrypt_val(normalized_phone, key)
            self.repo.session.add(client_to_update)

        # 5. Insérer en lot les nouvelles lignes dans client_history (batch INSERT)
        if rows:
            from datetime import date, datetime

            history_objs = []
            for r in rows:
                dt_val = r["date"]
                if isinstance(dt_val, str):
                    cleaned_dt = dt_val.strip()
                    try:
                        op_date = date.fromisoformat(cleaned_dt)
                    except ValueError:
                        try:
                            op_date = datetime.strptime(cleaned_dt, "%Y-%m-%d").date()
                        except ValueError as exc:
                            raise ValueError(f"Date d'historique invalide: {dt_val!r}") from exc
                elif isinstance(dt_val, datetime):
                    op_date = dt_val.date()
                elif isinstance(dt_val, date):
                    op_date = dt_val
                elif dt_val is None:
                    raise ValueError("Date d'historique manquante dans le fichier Excel.")
                else:
                    raise ValueError(f"Date d'historique invalide: {dt_val!r}")

                history_objs.append(
                    ClientHistory(
                        client_id=client_id,
                        operation_date=op_date,
                        designation=r["designation"],
                        montant_achat=r["montant_achat"],
                        montant_verse=r["montant_verse"],
                        solde_cumule=r["solde_cumule"],
                        ordre_import=r["ordre_import"],
                        source="import_excel",
                    )
                )
            self.repo.session.add_all(history_objs)

        # Commit to persist
        await self.repo.session.commit()

        solde_final = rows[-1]["solde_cumule"] if rows else opening_credit
        invalidate_client_cache(client_id)
        for event in pending_events:
            emit(event)
        emit(
            DomainEvent(
                "update",
                "client",
                client_id,
                f"Historique Excel importé pour {client_name} ({len(rows)} lignes)",
                after={
                    "client_id": client_id,
                    "client_name": client_name,
                    "opening_credit": opening_credit,
                    "nb_lignes": len(rows),
                    "solde_final": solde_final,
                },
            )
        )
        return {
            "client_id": client_id,
            "client_name": client_name,
            "nb_lignes": len(rows),
            "solde_final": solde_final,
        }


def _format_quantity(value) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return "0.00"
    return f"{number:.2f}".rstrip("0").rstrip(".")
