"""
Routes web du Tableau de Bord (Dashboard).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import Float, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.database import db_manager
from app.core.models import FinishedProduct, RawSale, Sale
from app.modules.assistant.schema_context import get_gemini_api_key
from app.modules.catalog.stock_service import _unit_kg_factor_expr
from app.infra.perf_cache import async_cached_result
from app.modules.reports.repository import (
    get_dashboard_snapshot,
    get_kpi_history_last_30_days,
    get_kpis_for_date,
    get_kpis_for_period,
)
from app.utils.mobile_connect import build_mobile_connect_context
from app.web.deps import get_current_user, template_context, templates

logger = logging.getLogger("fabouanes")

router = APIRouter()


def _money(value):
    try:
        amount = int(round(float(value or 0)))
    except Exception:
        amount = 0
    return f"{amount:,} DA".replace(",", " ")


def _assistant_context():
    """Build context variables for the inline AI assistant widget."""
    api_key = get_gemini_api_key()
    selected_model = db_manager.get_setting("gemini_model", "gemini-3.1-flash-lite").strip()
    if not selected_model:
        selected_model = "gemini-3.1-flash-lite"
    is_local = selected_model.lower() in ("local", "ollama")
    has_key = bool(api_key) or is_local
    return {"has_key": has_key, "selected_model": selected_model}


async def _assistant_context_cached() -> dict:
    """Charge la config de l'assistant IA hors event-loop avec cache court (15s)."""
    return await async_cached_result(
        ("dashboard", "assistant_context"),
        lambda: asyncio.to_thread(_assistant_context),
        ttl_seconds=15.0,
        tags=("dashboard", "settings"),
    )


@router.get("/", name="index")
async def index(request: Request, db: AsyncSession = Depends(get_async_session)):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)
    context = await get_dashboard_snapshot(db=db)
    context.update(build_mobile_connect_context(request))
    context.update(await _assistant_context_cached())
    return templates.TemplateResponse("dashboard.html", template_context(request, **context))


@router.get("/dashboard", name="dashboard")
async def dashboard(request: Request, db: AsyncSession = Depends(get_async_session)):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)
    context = await get_dashboard_snapshot(db=db)
    context.update(build_mobile_connect_context(request))
    context.update(await _assistant_context_cached())
    return templates.TemplateResponse("dashboard.html", template_context(request, **context))


@router.get("/mobile-connect", name="mobile_connect")
async def mobile_connect(request: Request):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)
    context = build_mobile_connect_context(request)
    context["server_status"] = "En ligne"
    return templates.TemplateResponse("mobile_connect.html", template_context(request, **context))


@router.get("/api/kpi-date", name="api_kpi_date")
async def api_kpi_date(request: Request, db: AsyncSession = Depends(get_async_session)):
    if not get_current_user(request):
        return JSONResponse({"error": "Authentification requise."}, status_code=401)
    target_date = request.query_params.get("date", date.today().isoformat())
    try:
        kpis = await get_kpis_for_date(target_date, db=db)
        payload = {k: float(v) if isinstance(v, Decimal) else v for k, v in kpis.items()}
        return JSONResponse(payload)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        logger.warning("KPI date error for %s", target_date, exc_info=True)
        return JSONResponse({"error": "Erreur interne."}, status_code=500)


@router.get("/api/kpi-at-date", name="api_kpi_at_date")
async def api_kpi_at_date(request: Request, db: AsyncSession = Depends(get_async_session)):
    if not get_current_user(request):
        return JSONResponse({"error": "Authentification requise."}, status_code=401)
    target_date = request.query_params.get("date", date.today().isoformat())
    metric = request.query_params.get("metric", "sales")
    labels = {
        "sales": "Ventes",
        "cash": "Encaisse",
        "profit": "Profit",
        "receivables": "Créances",
    }
    try:
        values = await get_kpis_for_date(target_date, db=db)
        value = values.get(metric)
        if value is None:
            return JSONResponse({"error": "Indicateur inconnu"}, status_code=400)
        return JSONResponse(
            {
                "date": target_date,
                "metric": metric,
                "label": labels.get(metric, metric),
                "value": float(value or 0),
                "display": _money(value),
            }
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        logger.warning("KPI at-date error for %s/%s", target_date, metric, exc_info=True)
        return JSONResponse({"error": "Erreur interne."}, status_code=500)


@router.get("/api/kpi-period", name="api_kpi_period")
async def api_kpi_period(request: Request, db: AsyncSession = Depends(get_async_session)):
    if not get_current_user(request):
        return JSONResponse({"error": "Authentification requise."}, status_code=401)
    period = request.query_params.get("period", "today").strip().lower()
    if period not in ("today", "week", "month"):
        return JSONResponse({"error": "Période invalide."}, status_code=400)
    try:
        kpis = await get_kpis_for_period(period, db=db)
        return JSONResponse(
            {
                "success": True,
                "sales": float(kpis["sales"]),
                "cash": float(kpis["cash"]),
                "profit": float(kpis["profit"]),
                "receivables": float(kpis["receivables"]),
            }
        )
    except Exception as exc:
        logger.error("Error fetching KPI for period %s: %s", period, exc)
        return JSONResponse({"success": False, "error": "Erreur interne."}, status_code=500)


@router.get("/api/kpi-history", name="api_kpi_history")
async def api_kpi_history(request: Request):
    if not get_current_user(request):
        return JSONResponse({"error": "Authentification requise."}, status_code=401)
    metric = request.query_params.get("metric", "sales").strip().lower()
    if metric not in ("sales", "cash", "profit", "receivables"):
        return JSONResponse({"error": "Indicateur invalide."}, status_code=400)

    try:
        days_param = int(request.query_params.get("days", 30))
        days_param = max(7, min(days_param, 90))
    except (ValueError, TypeError):
        days_param = 30

    try:
        labels, values = await get_kpi_history_last_30_days(metric, days=days_param)
        return JSONResponse({"success": True, "labels": labels, "values": values})
    except Exception as exc:
        logger.error("Error fetching KPI history for %s: %s", metric, exc)
        return JSONResponse({"success": False, "error": "Erreur interne."}, status_code=500)


@router.get("/api/sabrina/smart-summary", name="api_sabrina_smart_summary")
async def api_sabrina_smart_summary(
    request: Request,
    db: AsyncSession = Depends(get_async_session),
):
    """Generates daily predictive AI stock alerts and business summary for the AI assistant."""
    if not get_current_user(request):
        return JSONResponse({"error": "Authentification requise."}, status_code=401)

    try:
        cutoff_30d = date.today() - timedelta(days=30)
        sold_kg_expr = func.coalesce(func.sum(Sale.quantity * _unit_kg_factor_expr(Sale.unit)), Decimal("0"))
        daily_rate_expr = sold_kg_expr / Decimal("30")

        depletion_stmt = (
            select(
                FinishedProduct.name,
                cast(FinishedProduct.stock_qty, Float).label("stock"),
                cast(daily_rate_expr, Float).label("daily_rate"),
            )
            .outerjoin(
                Sale,
                (Sale.finished_product_id == FinishedProduct.id) & (Sale.sale_date >= cutoff_30d),
            )
            .group_by(FinishedProduct.id, FinishedProduct.name, FinishedProduct.stock_qty)
            .having(
                (FinishedProduct.stock_qty > 0)
                & (daily_rate_expr > 0)
                & ((FinishedProduct.stock_qty / daily_rate_expr) <= 7)
            )
            .limit(5)
        )
        depletions_res = await db.execute(depletion_stmt)
        predicted_depletions = depletions_res.mappings().all()

        yesterday = date.today() - timedelta(days=1)
        yesterday_fp = Decimal(
            str(
                await db.scalar(
                    select(func.coalesce(func.sum(Sale.total), Decimal("0"))).where(Sale.sale_date == yesterday)
                )
                or 0
            )
        )
        yesterday_raw = Decimal(
            str(
                await db.scalar(
                    select(func.coalesce(func.sum(RawSale.total), Decimal("0"))).where(RawSale.sale_date == yesterday)
                )
                or 0
            )
        )
        yesterday_total = float(yesterday_fp + yesterday_raw)

        alerts = []
        if predicted_depletions:
            for item in predicted_depletions:
                days_left = max(1, int(float(item["stock"]) / float(item["daily_rate"])))
                alerts.append(
                    f"• {item['name']} : ~{days_left} jour(s) de stock restant ({int(item['stock'])} en réserve)"
                )

        return JSONResponse(
            {
                "success": True,
                "yesterday_sales": yesterday_total,
                "yesterday_sales_fmt": _money(yesterday_total),
                "alerts": alerts,
                "alert_count": len(alerts),
            }
        )
    except Exception as exc:
        logging.getLogger("fabouanes").error("Smart summary error: %s", exc)
        return JSONResponse({"success": False, "alerts": [], "yesterday_sales_fmt": "0 DA"})
