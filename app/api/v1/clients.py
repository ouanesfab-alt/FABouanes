from __future__ import annotations

import asyncio
from pathlib import Path, PureWindowsPath

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import case, column, func, literal_column, select, table
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import api_error, api_success, require_api_user
from app.api.v1._common import (
    add_cache_headers,
    client_history_payload,
    client_payload,
    finished_product_payload,
    json_response,
    raw_material_payload,
    supplier_payload,
)
from app.modules.admin.activity_service import log_activity
from app.core.async_db import get_async_session
from app.core.audit import _csv_safe, audit_event
from app.infra.perf_cache import invalidate_cache_domains
from app.core.models import Client, ClientHistory, Payment, RawSale, Sale, Supplier
from app.core.permissions import (
    PERMISSION_CATALOG_DELETE,
    PERMISSION_CATALOG_READ,
    PERMISSION_CATALOG_WRITE,
    PERMISSION_CONTACTS_DELETE,
    PERMISSION_CONTACTS_READ,
    PERMISSION_CONTACTS_WRITE,
)
from app.modules.catalog.repository import list_finished_products, list_raw_materials, list_suppliers
from app.modules.catalog.schemas import (
    FinishedProductCreateSchema,
    FinishedProductUpdateSchema,
    RawMaterialCreateSchema,
    RawMaterialUpdateSchema,
    SupplierCreateSchema,
    SupplierUpdateSchema,
)
from app.modules.catalog.service import CatalogService
from app.modules.clients.schemas import ClientCreateSchema, ClientUpdateSchema
from app.modules.clients.service import ClientService

router = APIRouter(prefix="/api/v1", tags=["contacts"])


@router.get("/clients")
async def api_get_clients(request: Request, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CONTACTS_READ)
    page = max(int(request.query_params.get("page", 1)), 1)
    page_size = min(max(int(request.query_params.get("page_size", 50)), 1), 100)
    service = ClientService(db)
    rows, total = await service.list_clients_with_stats(
        search=request.query_params.get("q"), page=page, page_size=page_size
    )
    meta = {"page": page, "page_size": page_size, "returned": len(rows), "total": total}
    res_data = api_success(rows, meta)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.post("/clients", status_code=201)
async def api_create_client(
    payload: ClientCreateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CONTACTS_WRITE)
    service = ClientService(db)
    client = await service.create_client(payload)
    return json_response(api_success(await client_payload(client.id, db=db), status_code=201))


@router.get("/clients/export")
async def export_clients_csv(request: Request, db: AsyncSession = Depends(get_async_session)):
    """
    Exporte tous les clients avec solde, total achats, total versements,
    dernière opération. Format CSV téléchargeable.
    """
    require_api_user(request, PERMISSION_CONTACTS_READ)
    import csv
    import io
    from datetime import date

    async def _build_export():
        c_id = literal_column("c.id")
        sub_sales = select(func.max(Sale.sale_date)).where(Sale.client_id == c_id).scalar_subquery()
        sub_raw_sales = select(func.max(RawSale.sale_date)).where(RawSale.client_id == c_id).scalar_subquery()
        derniere_vente_expr = case(
            (sub_sales.is_(None), sub_raw_sales),
            (sub_raw_sales.is_(None), sub_sales),
            (sub_sales >= sub_raw_sales, sub_sales),
            else_=sub_raw_sales,
        )

        dernier_paiement_expr = (
            select(func.max(Payment.payment_date)).where(Payment.client_id == c_id).scalar_subquery()
        )

        stmt = (
            select(
                literal_column("c.id").label("id"),
                literal_column("c.name").label("name"),
                literal_column("c.current_balance").label("balance"),
                literal_column("c.total_sales").label("total_achats"),
                (column("total_versements") + column("total_avances")).label("total_verses"),
                derniere_vente_expr.label("derniere_vente"),
                dernier_paiement_expr.label("dernier_paiement"),
            )
            .select_from(table("clients_with_stats").alias("c"))
            .order_by(literal_column("c.current_balance").desc())
        )

        res = await db.execute(stmt)
        rows = [dict(row._mapping) for row in res.fetchall()]

        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=[
                "id",
                "nom",
                "solde_actuel",
                "total_achats",
                "total_versements",
                "derniere_vente",
                "dernier_paiement",
            ],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "id": row["id"],
                    "nom": _csv_safe(row["name"]),
                    "solde_actuel": row["balance"],
                    "total_achats": row["total_achats"],
                    "total_versements": row["total_verses"],
                    "derniere_vente": _csv_safe(str(row["derniere_vente"] or "")),
                    "dernier_paiement": _csv_safe(str(row["dernier_paiement"] or "")),
                }
            )
        return buf.getvalue()

    csv_content = await _build_export()
    filename = f"clients_export_{date.today().isoformat()}.csv"
    return Response(
        content=csv_content.encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/clients/{client_id}")
async def api_get_client_detail(request: Request, client_id: int, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CONTACTS_READ)
    client = await client_payload(client_id, db=db)
    if not client:
        api_error("not_found", "Client introuvable.", 404)
    detail = await client_history_payload(client_id, db)
    client["summary"] = detail.get("stats", {}) if detail else {}
    res_data = api_success(client)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.put("/clients/{client_id}")
async def api_update_client(
    client_id: int, payload: ClientUpdateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CONTACTS_WRITE)
    client = await client_payload(client_id, db=db)
    if not client:
        api_error("not_found", "Client introuvable.", 404)
    service = ClientService(db)
    await service.update_client(client_id, payload)
    client = await client_payload(client_id, db=db)
    detail = await client_history_payload(client_id, db)
    client["summary"] = detail.get("stats", {}) if detail else {}
    return json_response(api_success(client))


@router.post("/clients/{client_id}/shred")
async def api_shred_client(request: Request, client_id: int, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CONTACTS_DELETE)
    service = ClientService(db)
    client = await service.get_client(client_id)
    if not client:
        api_error("not_found", "Client introuvable.", 404)
    before_dump = client.model_dump()
    success = await service.shred_client(client_id)
    if not success:
        api_error("bad_request", "Erreur lors de l'anonymisation.", 400)
    after_client = await service.get_client(client_id)
    log_activity("shred_client", "client", client_id, client.name)
    audit_event(
        "shred_client",
        "client",
        client_id,
        before=before_dump,
        after=after_client.model_dump() if after_client else None,
    )
    return json_response(api_success({"shredded": True}))


async def _fetch_client_history(client_id: int, page: int, page_size: int, db: AsyncSession) -> tuple[list, int]:
    # 1. Fetch total count first
    count_stmt = select(func.count(ClientHistory.id)).where(ClientHistory.client_id == client_id)
    total = (await db.execute(count_stmt)).scalar_one()
    if total == 0:
        return [], 0

    # 2. Fetch only the paginated slice
    offset = (page - 1) * page_size
    stmt = (
        select(ClientHistory)
        .where(ClientHistory.client_id == client_id)
        .order_by(
            case((ClientHistory.source == "import_excel", 0), else_=1),
            case((ClientHistory.source == "import_excel", ClientHistory.ordre_import), else_=None),
            case((ClientHistory.source == "app", ClientHistory.operation_date), else_=None),
            case((ClientHistory.source == "app", ClientHistory.id), else_=None),
        )
        .offset(offset)
        .limit(page_size)
    )

    res = await db.execute(stmt)
    rows = res.scalars().all()

    # 3. Process only the paginated rows
    processed_rows = []

    for r in rows:
        m_achat = float(r.montant_achat or 0)
        m_verse = float(r.montant_verse or 0)
        solde = float(r.solde_cumule or 0)

        designation = r.designation or ""
        ordre = r.ordre_import or 0
        if r.source == "import_excel" and ordre == 0 and "ancien" in designation.lower():
            type_op = "ouverture"
        elif m_achat > 0 and m_verse == 0:
            type_op = "achat"
        elif m_achat == 0 and m_verse > 0:
            type_op = "versement"
        elif m_achat > 0 and m_verse > 0:
            if abs(m_achat - m_verse) < 0.01:
                type_op = "immediat"
            else:
                type_op = "mixte"
        else:
            type_op = "achat"

        processed_rows.append(
            {
                "operation_date": str(r.operation_date),
                "designation": designation,
                "montant_achat": m_achat,
                "montant_verse": m_verse,
                "solde_cumule": round(solde, 2),
                "ordre_import": int(ordre),
                "source": r.source,
                "type_operation": type_op,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )

    return processed_rows, total


@router.post("/clients/import-history")
async def import_client_history(
    request: Request,
    file: UploadFile = File(...),
    client_id: int | None = Form(None),
    force_reimport: bool = Form(True),
):
    require_api_user(request, PERMISSION_CONTACTS_WRITE)
    import os
    import tempfile

    MAX_EXCEL_SIZE = 50 * 1024 * 1024
    filename = (file.filename or "").strip()
    suffix = os.path.splitext(filename)[1].lower()
    if suffix not in {".xlsx", ".xls"}:
        api_error("bad_request", "Format de fichier non autorisé (seuls .xlsx et .xls sont acceptés).", 400)
    if file.size is not None and file.size > MAX_EXCEL_SIZE:
        api_error("bad_request", "Le fichier est trop volumineux (max 50 Mo).", 400)

    temp_path = ""
    total_bytes = 0
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            temp_path = tmp.name
            while chunk := await file.read(65536):
                total_bytes += len(chunk)
                if total_bytes > MAX_EXCEL_SIZE:
                    raise HTTPException(400, "Le fichier est trop volumineux (max 50 Mo).")
                tmp.write(chunk)
    except HTTPException:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise

    try:
        from app.infra.worker import enqueue_background_task

        job_id = await enqueue_background_task("import_excel_task", temp_path, client_id, force_reimport)
        return json_response(
            api_success(
                {
                    "task_id": job_id,
                    "status": "enqueued",
                    "message": "L'importation de l'historique a été lancée en arrière-plan.",
                }
            )
        )
    except Exception as e:
        try:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
        except OSError:
            pass
        api_error("bad_request", f"Erreur lors du lancement de l'import : {str(e)}", 400)


@router.get("/clients/{client_id}/history")
async def api_client_history(
    request: Request, client_id: int, page: int = 1, page_size: int = 50, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CONTACTS_READ)
    client_exists = (await db.execute(select(1).select_from(Client).where(Client.id == client_id))).scalar()
    if not client_exists:
        api_error("not_found", "Client introuvable.", 404)

    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    rows, total = await _fetch_client_history(client_id, page, page_size, db)
    import math

    total_pages = math.ceil(total / page_size) if page_size > 0 else 1

    res_data = api_success(
        {
            "client_id": client_id,
            "rows": rows,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }
    )
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=30)
    return response


@router.get("/suppliers")
async def api_get_suppliers(request: Request, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CONTACTS_READ)
    page = max(int(request.query_params.get("page", 1)), 1)
    page_size = min(max(int(request.query_params.get("page_size", 50)), 1), 100)
    rows, total = await list_suppliers(search=request.query_params.get("q"), page=page, page_size=page_size, db=db)
    meta = {"page": page, "page_size": page_size, "returned": len(rows), "total": total}
    res_data = api_success(rows, meta)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.post("/suppliers", status_code=201)
async def api_create_supplier(
    payload: SupplierCreateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CONTACTS_WRITE)
    supplier = Supplier(
        name=payload.name,
        phone=payload.phone or "",
        address=payload.address or "",
        notes=payload.notes or "",
    )
    db.add(supplier)
    await db.commit()
    await db.refresh(supplier)
    supplier_id = supplier.id
    invalidate_cache_domains("contacts_context", "supplier_detail_context", "supplier", "clients")
    supplier_dict = await supplier_payload(supplier_id, db=db)
    audit_event("create_supplier", "supplier", supplier_id, source="api", after=supplier_dict)
    log_activity("create_supplier", "supplier", supplier_id, supplier.name)
    return json_response(api_success(supplier_dict, status_code=201))


@router.get("/suppliers/{supplier_id}")
async def api_get_supplier_detail(request: Request, supplier_id: int, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CONTACTS_READ)
    supplier = await supplier_payload(supplier_id, db=db)
    if not supplier:
        api_error("not_found", "Fournisseur introuvable.", 404)
    res_data = api_success(supplier)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.put("/suppliers/{supplier_id}")
async def api_update_supplier(
    supplier_id: int, payload: SupplierUpdateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CONTACTS_WRITE)
    supplier_dict = await supplier_payload(supplier_id, db=db)
    if not supplier_dict:
        api_error("not_found", "Fournisseur introuvable.", 404)
    supplier = await db.get(Supplier, supplier_id)
    if not supplier:
        api_error("not_found", "Fournisseur introuvable.", 404)
    before = dict(supplier_dict)
    if payload.name:
        supplier.name = payload.name
    if payload.phone is not None:
        supplier.phone = payload.phone
    if payload.address is not None:
        supplier.address = payload.address
    if payload.notes is not None:
        supplier.notes = payload.notes
    db.add(supplier)
    await db.commit()
    invalidate_cache_domains("contacts_context", "supplier_detail_context", "supplier", "clients")
    supplier_dict = await supplier_payload(supplier_id, db=db)
    audit_event("update_supplier", "supplier", supplier_id, source="api", before=before, after=supplier_dict)
    return json_response(api_success(supplier_dict))


@router.delete("/suppliers/{supplier_id}")
async def api_delete_supplier(request: Request, supplier_id: int, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CONTACTS_DELETE)
    supplier_dict = await supplier_payload(supplier_id, db=db)
    if not supplier_dict:
        api_error("not_found", "Fournisseur introuvable.", 404)
    supplier = await db.get(Supplier, supplier_id)
    if not supplier:
        api_error("not_found", "Fournisseur introuvable.", 404)

    from app.modules.clients.directory_service import has_supplier_operations

    if await has_supplier_operations(supplier_id, db=db):
        api_error("conflict", "Impossible de supprimer ce fournisseur car il possède des achats associés.", 409)

    before = dict(supplier_dict)
    await db.delete(supplier)
    await db.commit()
    invalidate_cache_domains("contacts_context", "supplier_detail_context", "supplier", "clients")
    audit_event("delete_supplier", "supplier", supplier_id, source="api", before=before, after=None)
    return json_response(api_success({"deleted": True}))


@router.get("/raw-materials")
async def api_get_raw_materials(request: Request, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CATALOG_READ)
    page = max(int(request.query_params.get("page", 1)), 1)
    page_size = min(max(int(request.query_params.get("page_size", 50)), 1), 100)
    rows, total = await list_raw_materials(
        search=request.query_params.get("q"),
        status=request.query_params.get("status"),
        page=page,
        page_size=page_size,
        db=db,
    )
    meta = {"page": page, "page_size": page_size, "returned": len(rows), "total": total}
    res_data = api_success(rows, meta)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.post("/raw-materials", status_code=201)
async def api_create_raw_material(
    payload: RawMaterialCreateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CATALOG_WRITE)
    service = CatalogService(db)
    material = await service.create_raw_material(payload)
    return json_response(api_success(await raw_material_payload(material.id, db=db), status_code=201))


@router.get("/raw-materials/{material_id}")
async def api_get_raw_material_detail(
    request: Request, material_id: int, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CATALOG_READ)
    material = await raw_material_payload(material_id, db=db)
    if not material:
        api_error("not_found", "Matiere premiere introuvable.", 404)
    res_data = api_success(material)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.put("/raw-materials/{material_id}")
async def api_update_raw_material(
    material_id: int, payload: RawMaterialUpdateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CATALOG_WRITE)
    material = await raw_material_payload(material_id, db=db)
    if not material:
        api_error("not_found", "Matiere premiere introuvable.", 404)
    service = CatalogService(db)
    await service.update_raw_material(material_id, payload)
    material = await raw_material_payload(material_id, db=db)
    return json_response(api_success(material))


@router.delete("/raw-materials/{material_id}")
async def api_delete_raw_material(request: Request, material_id: int, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CATALOG_DELETE)
    material = await raw_material_payload(material_id, db=db)
    if not material:
        api_error("not_found", "Matiere premiere introuvable.", 404)
    service = CatalogService(db)
    if not await service.delete_raw_material(material_id):
        api_error("conflict", "Suppression impossible.", 409)
    return json_response(api_success({"deleted": True}))


@router.get("/finished-products")
async def api_get_finished_products(request: Request, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CATALOG_READ)
    page = max(int(request.query_params.get("page", 1)), 1)
    page_size = min(max(int(request.query_params.get("page_size", 50)), 1), 100)
    rows, total = await list_finished_products(
        search=request.query_params.get("q"), page=page, page_size=page_size, db=db
    )
    meta = {"page": page, "page_size": page_size, "returned": len(rows), "total": total}
    res_data = api_success(rows, meta)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.post("/finished-products", status_code=201)
async def api_create_finished_product(
    payload: FinishedProductCreateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CATALOG_WRITE)
    service = CatalogService(db)
    product = await service.create_finished_product(payload)
    return json_response(api_success(await finished_product_payload(product.id, db=db), status_code=201))


@router.get("/finished-products/{product_id}")
async def api_get_finished_product_detail(
    request: Request, product_id: int, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CATALOG_READ)
    product = await finished_product_payload(product_id, db=db)
    if not product:
        api_error("not_found", "Produit fini introuvable.", 404)
    res_data = api_success(product)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=300)
    return response


@router.put("/finished-products/{product_id}")
async def api_update_finished_product(
    product_id: int, payload: FinishedProductUpdateSchema, request: Request, db: AsyncSession = Depends(get_async_session)
):
    require_api_user(request, PERMISSION_CATALOG_WRITE)
    product = await finished_product_payload(product_id, db=db)
    if not product:
        api_error("not_found", "Produit fini introuvable.", 404)
    service = CatalogService(db)
    await service.update_finished_product(product_id, payload)
    product = await finished_product_payload(product_id, db=db)
    return json_response(api_success(product))


@router.delete("/finished-products/{product_id}")
async def api_delete_finished_product(request: Request, product_id: int, db: AsyncSession = Depends(get_async_session)):
    require_api_user(request, PERMISSION_CATALOG_DELETE)
    product = await finished_product_payload(product_id, db=db)
    if not product:
        api_error("not_found", "Produit fini introuvable.", 404)
    service = CatalogService(db)
    if not await service.delete_finished_product(product_id):
        api_error("conflict", "Suppression impossible.", 409)
    return json_response(api_success({"deleted": True}))


@router.post("/clients/import-history/bulk")
async def bulk_import_client_history(
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_async_session),
):
    """
    Accepte un fichier ZIP contenant plusieurs .xlsx (un par client).
    Importe chaque fichier et retourne un rapport global.
    """
    require_api_user(request, PERMISSION_CONTACTS_WRITE)
    import os
    import tempfile
    import zipfile

    # Enforce a strict 50MB file size limit for ZIP uploads
    MAX_SIZE = 50 * 1024 * 1024
    if file.size is not None and file.size > MAX_SIZE:
        raise HTTPException(400, "Le fichier est trop volumineux (max 50 Mo)")

    results = []
    errors = []

    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = os.path.join(tmpdir, "upload.zip")
        buf = bytearray()
        while chunk := await file.read(8192):
            buf.extend(chunk)
            if len(buf) > MAX_SIZE:
                raise HTTPException(400, "Le fichier est trop volumineux (max 50 Mo)")
        await asyncio.to_thread(Path(zip_path).write_bytes, buf)

        try:
            tmpdir_resolved = Path(tmpdir).resolve()
            MAX_UNCOMPRESSED_SIZE = 100 * 1024 * 1024
            with zipfile.ZipFile(zip_path, "r") as zf:
                infos = zf.infolist()
                total_uncompressed = 0
                xlsx_infos = []
                for zinfo in infos:
                    name = zinfo.filename
                    win_path = PureWindowsPath(name)
                    if (
                        name.startswith(("/", "\\"))
                        or win_path.is_absolute()
                        or bool(win_path.drive)
                        or ".." in win_path.parts
                        or ".." in Path(name).parts
                        or ((zinfo.external_attr >> 16) & 0o170000) == 0o120000
                    ):
                        raise HTTPException(400, "Chemin de fichier invalide dans l'archive ZIP")
                    total_uncompressed += max(int(zinfo.file_size or 0), 0)
                    if total_uncompressed > MAX_UNCOMPRESSED_SIZE:
                        raise HTTPException(400, "Archive ZIP trop volumineuse après décompression (max 100 Mo)")
                    if name.lower().endswith(".xlsx") and not name.startswith("__MACOSX"):
                        xlsx_infos.append(zinfo)

                if not xlsx_infos:
                    raise HTTPException(400, "Aucun fichier .xlsx trouvé dans le ZIP")

                for zinfo in xlsx_infos:
                    extracted = Path(zf.extract(zinfo, tmpdir)).resolve()
                    if not extracted.is_relative_to(tmpdir_resolved):
                        raise HTTPException(400, "Chemin de fichier invalide dans l'archive ZIP")
                    try:
                        service = ClientService(db)
                        rapport = await service.import_client_history_from_excel(str(extracted), None, True)
                        results.append(rapport)
                    except Exception as e:
                        errors.append({"fichier": zinfo.filename, "erreur": str(e)})
        except zipfile.BadZipFile as exc:
            raise HTTPException(400, "Fichier ZIP invalide ou corrompu") from exc

    return {
        "success": len(errors) == 0,
        "importes": len(results),
        "erreurs": len(errors),
        "detail_succes": results,
        "detail_erreurs": errors,
    }
