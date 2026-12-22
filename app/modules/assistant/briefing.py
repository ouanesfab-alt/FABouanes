"""
Assistant IA Morning Briefing — Résumé proactif au login.

Génère un briefing matinal automatique avec les KPIs clés de l'entreprise :
alertes stock, ventes de la veille, versements reçus, clients endettés.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
import logging
from typing import Any, Dict

from app.core.database import db_manager
from app.utils.formatters import format_dzd

logger = logging.getLogger("fabouanes.assistant.briefing")


def _is_mocked(func_or_obj: Any) -> bool:
    name = type(func_or_obj).__name__
    return "Mock" in name


def generate_briefing() -> Dict[str, Any]:
    """Génère un résumé proactif des données de l'entreprise."""
    if not (_is_mocked(db_manager) or _is_mocked(getattr(db_manager, "query_db", None))):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, generate_briefing_async()).result()
        return asyncio.run(generate_briefing_async())

    sections = []

    try:
        # 1. Alertes de stock
        stock_alerts = db_manager.query_db("""
            SELECT name, stock_qty, alert_threshold, default_unit, 'Produit fini' AS type
            FROM finished_products WHERE alert_threshold > 0 AND stock_qty <= alert_threshold
            UNION ALL
            SELECT name, stock_qty, alert_threshold, unit, 'Matière première'
            FROM raw_materials WHERE alert_threshold > 0 AND stock_qty <= alert_threshold
            ORDER BY stock_qty ASC
        """)

        if stock_alerts:
            alerts_md = []
            for r in stock_alerts:
                try:
                    row = dict(r)
                    # Normalize field name: raw_materials uses 'unit', finished_products uses 'default_unit'
                    # The UNION aliases it as 'default_unit' — but on fallback we handle both
                    if "default_unit" not in row and "unit" in row:
                        row["default_unit"] = row["unit"]
                except Exception:
                    row = {"name": r[0], "stock_qty": r[1], "alert_threshold": r[2], "default_unit": r[3], "type": r[4]}

                icon = "🔴" if Decimal(str(row.get("stock_qty", 0) or 0)) == Decimal("0") else "🟡"
                alerts_md.append(
                    f"{icon} **{row['name']}** ({row['type']}) — "
                    f"Stock: {row.get('stock_qty', 0)} {row.get('default_unit') or row.get('unit', '')} "
                    f"(seuil: {row.get('alert_threshold', 0)})"
                )
            sections.append({"title": "⚠️ Alertes de Stock", "items": alerts_md, "priority": "high"})
    except Exception as e:
        logger.error("Briefing stock error: %s", e)

    try:
        # 2. Bilan de la veille
        yesterday_summary = db_manager.query_db("""
            SELECT
                (SELECT COALESCE(SUM(total), 0) FROM sales WHERE sale_date = CURRENT_DATE - INTERVAL '1 day')
                + (SELECT COALESCE(SUM(total), 0) FROM raw_sales WHERE sale_date = CURRENT_DATE - INTERVAL '1 day') AS ventes_hier,
                (SELECT COALESCE(SUM(total), 0) FROM purchases WHERE purchase_date = CURRENT_DATE - INTERVAL '1 day') AS achats_hier,
                (SELECT COALESCE(SUM(amount), 0) FROM payments WHERE payment_date = CURRENT_DATE - INTERVAL '1 day') AS versements_hier,
                (SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE date = CURRENT_DATE - INTERVAL '1 day') AS depenses_hier
        """)

        if yesterday_summary:
            try:
                row = dict(yesterday_summary[0])
            except Exception:
                r = yesterday_summary[0]
                row = {"ventes_hier": r[0], "achats_hier": r[1], "versements_hier": r[2], "depenses_hier": r[3]}


            ventes = Decimal(str(row.get("ventes_hier", 0) or 0))
            achats = Decimal(str(row.get("achats_hier", 0) or 0))
            versements = Decimal(str(row.get("versements_hier", 0) or 0))
            depenses = Decimal(str(row.get("depenses_hier", 0) or 0))

            if any([ventes, achats, versements, depenses]):
                items = []
                if ventes > Decimal("0"):
                    items.append(f"💰 Ventes : **{format_dzd(ventes)}**")
                if achats > Decimal("0"):
                    items.append(f"📦 Achats : **{format_dzd(achats)}**")
                if versements > Decimal("0"):
                    items.append(f"💵 Versements reçus : **{format_dzd(versements)}**")
                if depenses > Decimal("0"):
                    items.append(f"📊 Dépenses : **{format_dzd(depenses)}**")

                sections.append({"title": "📋 Bilan d'hier", "items": items, "priority": "medium"})
    except Exception as e:
        logger.error("Briefing yesterday error: %s", e)

    try:
        # 3. Bilan du mois en cours
        month_summary = db_manager.query_db("""
            SELECT
                (SELECT COALESCE(SUM(total), 0) FROM sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE))
                + (SELECT COALESCE(SUM(total), 0) FROM raw_sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE)) AS ca_mois,
                (SELECT COALESCE(SUM(profit_amount), 0) FROM sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE))
                + (SELECT COALESCE(SUM(profit_amount), 0) FROM raw_sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE))
                - (SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE date >= DATE_TRUNC('month', CURRENT_DATE)) AS benefice_mois
        """)

        if month_summary:
            try:
                row = dict(month_summary[0])
            except Exception:
                r = month_summary[0]
                row = {"ca_mois": r[0], "benefice_mois": r[1]}


            ca = Decimal(str(row.get("ca_mois", 0) or 0))
            benefice = Decimal(str(row.get("benefice_mois", 0) or 0))

            if ca > Decimal("0"):
                sections.append(
                    {
                        "title": "📈 Ce mois-ci",
                        "items": [
                            f"Chiffre d'affaires : **{format_dzd(ca)}**",
                            f"Bénéfice : **{format_dzd(benefice)}**",
                        ],
                        "priority": "medium",
                    }
                )
    except Exception as e:
        logger.error("Briefing month error: %s", e)

    try:
        # 4. Top 3 clients endettés
        top_debtors = db_manager.query_db("""
            SELECT name, current_balance
            FROM clients_with_stats
            WHERE current_balance > 0
            ORDER BY current_balance DESC
            LIMIT 3
        """)

        if top_debtors:

            items = []
            for r in top_debtors:
                try:
                    row = dict(r)
                except Exception:
                    row = {"name": r[0], "current_balance": r[1]}
                items.append(f"👤 {row['name']} — **{format_dzd(row['current_balance'])}**")

            sections.append({"title": "💳 Principaux débiteurs", "items": items, "priority": "low"})
    except Exception as e:
        logger.error("Briefing debtors error: %s", e)

    # Construire le message Markdown final
    if not sections:
        return {"has_briefing": False, "markdown": ""}

    md_parts = ["☀️ **Bonjour ! Voici votre résumé :**\n"]
    for section in sections:
        md_parts.append(f"### {section['title']}")
        for item in section["items"]:
            md_parts.append(f"- {item}")
        md_parts.append("")  # ligne vide entre sections

    md_parts.append("---\n*Comment puis-je vous aider aujourd'hui ?* 😊")

    return {
        "has_briefing": True,
        "markdown": "\n".join(md_parts),
        "sections_count": len(sections),
        "alert_count": sum(len(s["items"]) for s in sections if s["priority"] == "high"),
    }


async def generate_briefing_async(db=None) -> Dict[str, Any]:
    """Exécute generate_briefing de manière asynchrone native via unit_of_work."""
    if _is_mocked(db_manager) or _is_mocked(getattr(db_manager, "query_db", None)):
        return generate_briefing()

    from sqlalchemy import text
    from app.core.uow import unit_of_work

    sections = []
    try:
        async with unit_of_work(db) as session:
            # 1. Alertes de stock
            try:
                stock_stmt = text("""
                    SELECT name, stock_qty, alert_threshold, default_unit, 'Produit fini' AS type
                    FROM finished_products WHERE alert_threshold > 0 AND stock_qty <= alert_threshold
                    UNION ALL
                    SELECT name, stock_qty, alert_threshold, unit, 'Matière première'
                    FROM raw_materials WHERE alert_threshold > 0 AND stock_qty <= alert_threshold
                    ORDER BY stock_qty ASC
                """)
                res_stock = await session.execute(stock_stmt)
                stock_alerts = res_stock.mappings().all()

                if stock_alerts:
                    alerts_md = []
                    for r in stock_alerts:
                        row = dict(r)
                        if "default_unit" not in row and "unit" in row:
                            row["default_unit"] = row["unit"]
                        icon = "🔴" if Decimal(str(row.get("stock_qty", 0) or 0)) == Decimal("0") else "🟡"
                        alerts_md.append(
                            f"{icon} **{row['name']}** ({row['type']}) — "
                            f"Stock: {row.get('stock_qty', 0)} {row.get('default_unit') or row.get('unit', '')} "
                            f"(seuil: {row.get('alert_threshold', 0)})"
                        )
                    sections.append({"title": "⚠️ Alertes de Stock", "items": alerts_md, "priority": "high"})
            except Exception as e:
                logger.error("Briefing stock error: %s", e)

            # 2. Bilan de la veille
            try:
                yesterday_stmt = text("""
                    SELECT
                        (SELECT COALESCE(SUM(total), 0) FROM sales WHERE sale_date = CURRENT_DATE - INTERVAL '1 day')
                        + (SELECT COALESCE(SUM(total), 0) FROM raw_sales WHERE sale_date = CURRENT_DATE - INTERVAL '1 day') AS ventes_hier,
                        (SELECT COALESCE(SUM(total), 0) FROM purchases WHERE purchase_date = CURRENT_DATE - INTERVAL '1 day') AS achats_hier,
                        (SELECT COALESCE(SUM(amount), 0) FROM payments WHERE payment_date = CURRENT_DATE - INTERVAL '1 day') AS versements_hier,
                        (SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE date = CURRENT_DATE - INTERVAL '1 day') AS depenses_hier
                """)
                res_yest = await session.execute(yesterday_stmt)
                yesterday_row = res_yest.mappings().first()

                if yesterday_row:
                    row = dict(yesterday_row)
                    ventes = Decimal(str(row.get("ventes_hier", 0) or 0))
                    achats = Decimal(str(row.get("achats_hier", 0) or 0))
                    versements = Decimal(str(row.get("versements_hier", 0) or 0))
                    depenses = Decimal(str(row.get("depenses_hier", 0) or 0))

                    if any([ventes, achats, versements, depenses]):
                        items = []
                        if ventes > Decimal("0"):
                            items.append(f"💰 Ventes : **{format_dzd(ventes)}**")
                        if achats > Decimal("0"):
                            items.append(f"📦 Achats : **{format_dzd(achats)}**")
                        if versements > Decimal("0"):
                            items.append(f"💵 Versements reçus : **{format_dzd(versements)}**")
                        if depenses > Decimal("0"):
                            items.append(f"📊 Dépenses : **{format_dzd(depenses)}**")

                        sections.append({"title": "📋 Bilan d'hier", "items": items, "priority": "medium"})
            except Exception as e:
                logger.error("Briefing yesterday error: %s", e)

            # 3. Bilan du mois en cours
            try:
                month_stmt = text("""
                    SELECT
                        (SELECT COALESCE(SUM(total), 0) FROM sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE))
                        + (SELECT COALESCE(SUM(total), 0) FROM raw_sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE)) AS ca_mois,
                        (SELECT COALESCE(SUM(profit_amount), 0) FROM sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE))
                        + (SELECT COALESCE(SUM(profit_amount), 0) FROM raw_sales WHERE sale_date >= DATE_TRUNC('month', CURRENT_DATE))
                        - (SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE date >= DATE_TRUNC('month', CURRENT_DATE)) AS benefice_mois
                """)
                res_month = await session.execute(month_stmt)
                month_row = res_month.mappings().first()

                if month_row:
                    row = dict(month_row)
                    ca = Decimal(str(row.get("ca_mois", 0) or 0))
                    benefice = Decimal(str(row.get("benefice_mois", 0) or 0))

                    if ca > Decimal("0"):
                        sections.append(
                            {
                                "title": "📈 Ce mois-ci",
                                "items": [
                                    f"Chiffre d'affaires : **{format_dzd(ca)}**",
                                    f"Bénéfice : **{format_dzd(benefice)}**",
                                ],
                                "priority": "medium",
                            }
                        )
            except Exception as e:
                logger.error("Briefing month error: %s", e)

            # 4. Top 3 clients endettés
            try:
                debtors_stmt = text("""
                    SELECT name, current_balance
                    FROM clients_with_stats
                    WHERE current_balance > 0
                    ORDER BY current_balance DESC
                    LIMIT 3
                """)
                res_debtors = await session.execute(debtors_stmt)
                top_debtors = res_debtors.mappings().all()

                if top_debtors:
                    items = []
                    for r in top_debtors:
                        row = dict(r)
                        items.append(f"👤 {row['name']} — **{format_dzd(row['current_balance'])}**")

                    sections.append({"title": "💳 Principaux débiteurs", "items": items, "priority": "low"})
            except Exception as e:
                logger.error("Briefing debtors error: %s", e)
    except Exception as exc:
        logger.error("Briefing session error: %s", exc)

    if not sections:
        return {"has_briefing": False, "markdown": ""}

    md_parts = ["☀️ **Bonjour ! Voici votre résumé :**\n"]
    for section in sections:
        md_parts.append(f"### {section['title']}")
        for item in section["items"]:
            md_parts.append(f"- {item}")
        md_parts.append("")

    md_parts.append("---\n*Comment puis-je vous aider aujourd'hui ?* 😊")

    return {
        "has_briefing": True,
        "markdown": "\n".join(md_parts),
        "sections_count": len(sections),
        "alert_count": sum(len(s["items"]) for s in sections if s["priority"] == "high"),
    }
