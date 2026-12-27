"""
Service de Comptabilité Système Comptable Financier (SCF Algérie).
Génère la Balance Générale, le Bilan (Actif/Passif) et le Tableau des Comptes de Résultat (TCR).
Supporte l'accès par ORM Asynchrone (SQLAlchemy 2.0 / SQLModel) et fallback SQL natif.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, NotRequired, TypedDict

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_sessionmaker
from app.core.database import query_db
from app.core.models import (
    Expense,
    FinishedProduct,
    Payment,
    RawMaterial,
    RawSale,
    Sale,
)



class _BalanceRow(TypedDict):
    code: str
    label: str
    debit: Decimal
    credit: Decimal
    solde_debiteur: NotRequired[Decimal]
    solde_crediteur: NotRequired[Decimal]


_ZERO = Decimal("0.00")
_CENT = Decimal("0.01")

_CUSTOMER_BALANCES = """
    SELECT COALESCE(SUM(GREATEST(current_debt, 0)), 0) AS receivables,
           COALESCE(SUM(GREATEST(-current_debt, 0)), 0) AS advances
    FROM clients_with_stats
"""

_SUPPLIER_BALANCES = """
    WITH movements AS (
        SELECT supplier_id, total AS purchases, 0 AS paid FROM purchases
        UNION ALL
        SELECT supplier_id, 0, amount FROM supplier_payments
    ), balances AS (
        SELECT supplier_id, SUM(purchases) AS purchased, SUM(paid) AS paid
        FROM movements GROUP BY supplier_id
    )
    SELECT COALESCE(SUM(purchased), 0) AS purchased,
           COALESCE(SUM(paid), 0) AS paid,
           COALESCE(SUM(GREATEST(purchased - paid, 0)), 0) AS payables,
           COALESCE(SUM(GREATEST(paid - purchased, 0)), 0) AS advances
    FROM balances
"""


def _to_dec(val: Any) -> Decimal:
    if val is None:
        return _ZERO
    if isinstance(val, Decimal):
        return val.quantize(_CENT, rounding=ROUND_HALF_UP)
    try:
        return Decimal(str(val)).quantize(_CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return _ZERO


def _safe_float(val: Any) -> Decimal:
    """Backward-compatible helper name returning exact Decimal (GEMINI.md §2)."""
    return _to_dec(val)


class SCFService:
    """Calculateur d'états financiers selon les normes du SCF Algérie."""

    @staticmethod
    def validate_ecriture_comptable(lignes: List[Dict[str, Any]]) -> None:
        """
        Garde-fou bloquant de la comptabilité en partie double SCF Algérie.
        Vérifie que la somme des débits est strictement égale à la somme des crédits en Decimal.
        Lève une ValidationError métier explicite en cas de déséquilibre ou d'erreur sur les lignes.
        """
        from decimal import Decimal
        from app.core.exceptions import ValidationError

        if not lignes or len(lignes) < 2:
            raise ValidationError("Une écriture comptable doit contenir au moins deux lignes.")

        total_debit = Decimal("0.00")
        total_credit = Decimal("0.00")

        active_accounts = set()
        for idx, ligne in enumerate(lignes, start=1):
            compte = str(ligne.get("compte") or ligne.get("code") or "").strip()
            if not compte:
                raise ValidationError(f"Ligne #{idx} : Le numéro de compte SCF est obligatoire.")

            raw_debit = ligne.get("debit", 0)
            raw_credit = ligne.get("credit", 0)

            try:
                debit = Decimal(str(raw_debit or 0))
                credit = Decimal(str(raw_credit or 0))
                if not debit.is_finite() or not credit.is_finite():
                    raise ValidationError(f"Ligne #{idx} : Montant non fini.")
                if debit != debit.quantize(_CENT) or credit != credit.quantize(_CENT):
                    raise ValidationError(f"Ligne #{idx} : Montant limité à deux décimales.")
            except InvalidOperation as exc:
                raise ValidationError(f"Ligne #{idx} : Montant invalide.") from exc

            if debit < Decimal("0.00") or credit < Decimal("0.00"):
                raise ValidationError(f"Ligne #{idx} : Les montants de débit et crédit ne peuvent pas être négatifs.")

            if debit > Decimal("0.00") and credit > Decimal("0.00"):
                raise ValidationError(f"Ligne #{idx} : Une ligne ne peut pas avoir simultanément un débit et un crédit.")

            if debit or credit:
                active_accounts.add(compte)
            total_debit += debit
            total_credit += credit

        if len(active_accounts) < 2:
            raise ValidationError("Une écriture doit mouvementer deux comptes distincts au minimum.")
        diff = abs(total_debit - total_credit)
        if diff >= Decimal("0.01"):
            raise ValidationError(
                f"Écriture comptable déséquilibrée : Total Débit ({total_debit:.2f} DZD) ≠ "
                f"Total Crédit ({total_credit:.2f} DZD). Écart : {diff:.2f} DZD."
            )

    validate_journal_entry = validate_ecriture_comptable

    @staticmethod
    def get_plan_comptable() -> List[Dict[str, str]]:
        """Retourne la nomenclature standard des comptes du SCF."""
        return [
            {"code": "101", "name": "Capital social", "class": "1"},
            {"code": "215", "name": "Installations techniques & matériel", "class": "2"},
            {"code": "300", "name": "Stocks de matières premières", "class": "3"},
            {"code": "355", "name": "Stocks de produits finis", "class": "3"},
            {"code": "401", "name": "Fournisseurs d'exploitations", "class": "4"},
            {"code": "411", "name": "Clients", "class": "4"},
            {"code": "530", "name": "Caisse", "class": "5"},
            {"code": "600", "name": "Achats consommés de matières premières", "class": "6"},
            {"code": "607", "name": "Achats de marchandises", "class": "6"},
            {"code": "625", "name": "Déplacements, missions et réceptions", "class": "6"},
            {"code": "629", "name": "Autres dépenses d'exploitation", "class": "6"},
            {"code": "700", "name": "Ventes de produits finis", "class": "7"},
            {"code": "707", "name": "Ventes de marchandises / matières", "class": "7"},
        ]

    @staticmethod
    def _build_balance_accounts(
        *,
        val_stock_raw: Decimal | float,
        val_stock_fin: Decimal | float,
        solde_clients: Decimal | float,
        solde_caisse: Decimal | float,
        total_achats: Decimal | float,
        total_depenses: Decimal | float,
        total_ventes_prod: Decimal | float,
        total_ventes_raw: Decimal | float,
        solde_fournisseurs: Decimal | float = _ZERO,
        avances_clients: Decimal = _ZERO,
        avances_fournisseurs: Decimal = _ZERO,
        include_counterpart: bool = False,
    ) -> List[Dict[str, Any]]:
        d_raw = _to_dec(val_stock_raw)
        d_fin = _to_dec(val_stock_fin)
        d_cli = _to_dec(solde_clients)
        d_fou = _to_dec(solde_fournisseurs)
        d_cai = _to_dec(solde_caisse)
        d_ach = _to_dec(total_achats)
        d_dep = _to_dec(total_depenses)
        d_vp = _to_dec(total_ventes_prod)
        d_vr = _to_dec(total_ventes_raw)
        accounts: list[_BalanceRow] = [
            {"code": "300", "label": "Stocks de matières premières", "debit": d_raw, "credit": _ZERO},
            {"code": "355", "label": "Stocks de produits finis", "debit": d_fin, "credit": _ZERO},
            {
                "code": "401",
                "label": "Fournisseurs et comptes rattachés",
                "debit": avances_fournisseurs + max(-d_fou, _ZERO),
                "credit": d_fou if d_fou >= _ZERO else _ZERO,
            },
            {
                "code": "411",
                "label": "Clients — Créances d'exploitation",
                "debit": d_cli if d_cli >= _ZERO else _ZERO,
                "credit": avances_clients + max(-d_cli, _ZERO),
            },
            {
                "code": "530",
                "label": "Caisse / Trésorerie",
                "debit": d_cai if d_cai >= _ZERO else _ZERO,
                "credit": abs(d_cai) if d_cai < _ZERO else _ZERO,
            },
            {"code": "600", "label": "Achats consommés de matières premières", "debit": d_ach, "credit": _ZERO},
            {"code": "629", "label": "Autres charges et dépenses de gestion", "debit": d_dep, "credit": _ZERO},
            {"code": "700", "label": "Ventes de produits finis", "debit": _ZERO, "credit": d_vp},
            {"code": "707", "label": "Ventes de matières / marchandises", "debit": _ZERO, "credit": d_vr},
        ]

        if include_counterpart:
            total_debit = sum((acc["debit"] for acc in accounts), _ZERO)
            total_credit = sum((acc["credit"] for acc in accounts), _ZERO)
            ecart = (total_debit - total_credit).quantize(_CENT, rounding=ROUND_HALF_UP)
            if ecart != _ZERO:
                accounts.append(
                    {
                        "code": "101",
                        "label": "Capital social / Contrepartie d'ouverture synthétique",
                        "debit": abs(ecart) if ecart < _ZERO else _ZERO,
                        "credit": ecart if ecart > _ZERO else _ZERO,
                    }
                )

        # Calcul des soldes débiteurs et créditeurs en Decimal
        for acc in accounts:
            if acc["code"] in {"401", "411"}:
                acc["solde_debiteur"] = acc["debit"]
                acc["solde_crediteur"] = acc["credit"]
                continue
            net = (acc["debit"] - acc["credit"]).quantize(_CENT, rounding=ROUND_HALF_UP)
            acc["solde_debiteur"] = net if net > _ZERO else _ZERO
            acc["solde_crediteur"] = abs(net) if net < _ZERO else _ZERO

        return [dict(account) for account in accounts]

    @staticmethod
    async def _get_balance_generale_orm(
        session: AsyncSession, include_counterpart: bool = False
    ) -> List[Dict[str, Any]]:
        """Calcule la balance générale via requêtes typées SQLAlchemy 2.0 Asynchrones."""
        # 1. Ventilation des Ventes (Compte 700 / 707)
        ventes_prod_res = await session.execute(select(func.coalesce(func.sum(Sale.total), 0)))
        total_ventes_prod = _safe_float(ventes_prod_res.scalar())

        ventes_raw_res = await session.execute(select(func.coalesce(func.sum(RawSale.total), 0)))
        total_ventes_raw = _safe_float(ventes_raw_res.scalar())

        # 2. Ventilation des Achats (Compte 600)
        suppliers = (await session.execute(text(_SUPPLIER_BALANCES))).mappings().one()
        total_achats = _to_dec(suppliers["purchased"])

        # 3. Encaisse et Caisse (Compte 530):
        #    Encaissements = tous les Payment + ventes au comptant (sans ligne Payment)
        #    Décaissements = dépenses + paiements fournisseurs
        payments_res = await session.execute(select(func.coalesce(func.sum(Payment.amount), 0)))
        cash_sales_res = await session.execute(
            select(func.coalesce(func.sum(Sale.amount_paid), 0)).where(Sale.sale_type == "cash")
        )
        cash_raw_res = await session.execute(
            select(func.coalesce(func.sum(RawSale.amount_paid), 0)).where(RawSale.sale_type == "cash")
        )
        total_encaisse = (
            _safe_float(payments_res.scalar())
            + _safe_float(cash_sales_res.scalar())
            + _safe_float(cash_raw_res.scalar())
        )

        expenses_res = await session.execute(select(func.coalesce(func.sum(Expense.amount), 0)))
        total_depenses = _safe_float(expenses_res.scalar())

        solde_caisse = total_encaisse - total_depenses - _to_dec(suppliers["paid"])

        # 4. Solde Clients (Compte 411) depuis la vue clients_with_stats
        customers = (await session.execute(text(_CUSTOMER_BALANCES))).mappings().one()

        # 5. Stocks (Compte 300 & 355)
        raw_res = await session.execute(
            select(func.coalesce(func.sum(RawMaterial.stock_qty * RawMaterial.avg_cost), 0))
        )
        val_stock_raw = _safe_float(raw_res.scalar())

        fin_res = await session.execute(
            select(func.coalesce(func.sum(FinishedProduct.stock_qty * FinishedProduct.avg_cost), 0))
        )
        val_stock_fin = _safe_float(fin_res.scalar())

        return SCFService._build_balance_accounts(
            val_stock_raw=val_stock_raw,
            val_stock_fin=val_stock_fin,
            solde_clients=_to_dec(customers["receivables"]),
            avances_clients=_to_dec(customers["advances"]),
            solde_caisse=solde_caisse,
            total_achats=total_achats,
            total_depenses=total_depenses,
            total_ventes_prod=total_ventes_prod,
            total_ventes_raw=total_ventes_raw,
            solde_fournisseurs=_to_dec(suppliers["payables"]),
            avances_fournisseurs=_to_dec(suppliers["advances"]),
            include_counterpart=include_counterpart,
        )

    @staticmethod
    def _get_balance_generale_raw(include_counterpart: bool = False) -> List[Dict[str, Any]]:
        """Fallback via requêtes SQL brutes compatibles avec query_db."""
        sales_row = query_db("SELECT COALESCE(SUM(total), 0) as total FROM sales", one=True)
        raw_sales_row = query_db("SELECT COALESCE(SUM(total), 0) as total FROM raw_sales", one=True)
        total_ventes_prod = _safe_float(sales_row["total"]) if sales_row else _ZERO
        total_ventes_raw = _safe_float(raw_sales_row["total"]) if raw_sales_row else _ZERO

        suppliers = query_db(_SUPPLIER_BALANCES, one=True)
        total_achats = _to_dec(suppliers["purchased"])

        payments_row = query_db("SELECT COALESCE(SUM(amount), 0) as total FROM payments", one=True)
        cash_sales_row = query_db("SELECT COALESCE(SUM(amount_paid), 0) as total FROM sales WHERE sale_type = 'cash'", one=True)
        cash_raw_row = query_db("SELECT COALESCE(SUM(amount_paid), 0) as total FROM raw_sales WHERE sale_type = 'cash'", one=True)
        expenses_row = query_db("SELECT COALESCE(SUM(amount), 0) as total FROM expenses", one=True)
        total_encaisse = (
            (_safe_float(payments_row["total"]) if payments_row else _ZERO)
            + (_safe_float(cash_sales_row["total"]) if cash_sales_row else _ZERO)
            + (_safe_float(cash_raw_row["total"]) if cash_raw_row else _ZERO)
        )
        total_depenses = _safe_float(expenses_row["total"]) if expenses_row else _ZERO
        solde_caisse = total_encaisse - total_depenses - _to_dec(suppliers["paid"])
        customers = query_db(_CUSTOMER_BALANCES, one=True)

        raw_stock_row = query_db("SELECT COALESCE(SUM(stock_qty * avg_cost), 0) as val FROM raw_materials", one=True)
        fin_stock_row = query_db(
            "SELECT COALESCE(SUM(stock_qty * avg_cost), 0) as val FROM finished_products", one=True
        )
        val_stock_raw = _safe_float(raw_stock_row["val"]) if raw_stock_row else _ZERO
        val_stock_fin = _safe_float(fin_stock_row["val"]) if fin_stock_row else _ZERO

        return SCFService._build_balance_accounts(
            val_stock_raw=val_stock_raw,
            val_stock_fin=val_stock_fin,
            solde_clients=_to_dec(customers["receivables"]),
            avances_clients=_to_dec(customers["advances"]),
            solde_caisse=solde_caisse,
            total_achats=total_achats,
            total_depenses=total_depenses,
            total_ventes_prod=total_ventes_prod,
            total_ventes_raw=total_ventes_raw,
            solde_fournisseurs=_to_dec(suppliers["payables"]),
            avances_fournisseurs=_to_dec(suppliers["advances"]),
            include_counterpart=include_counterpart,
        )

    @staticmethod
    async def get_balance_generale(
        db: AsyncSession | None = None,
        include_counterpart: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Calcule la Balance Générale (Comptes 1 à 7) avec débits, crédits et soldes débiteurs/créditeurs.
        Si une session AsyncSession est fournie ou accessible, exécute des requêtes ORM Async typées.
        """
        if db is not None:
            return await SCFService._get_balance_generale_orm(db, include_counterpart=include_counterpart)

        try:
            async with get_async_sessionmaker()() as session:
                return await SCFService._get_balance_generale_orm(session, include_counterpart=include_counterpart)
        except Exception:
            return SCFService._get_balance_generale_raw(include_counterpart=include_counterpart)

    @staticmethod
    async def get_tcr(
        balance: List[Dict[str, Any]] | None = None,
        db: AsyncSession | None = None,
    ) -> Dict[str, Any]:
        """
        Génère le Tableau des Comptes de Résultat (TCR) selon la structure officielle SCF.
        """
        if balance is None:
            balance = await SCFService.get_balance_generale(db=db)

        ventes = sum((_to_dec(a["credit"]) for a in balance if a["code"].startswith("7")), _ZERO)
        achats = sum((_to_dec(a["debit"]) for a in balance if a["code"] in ("600", "607")), _ZERO)
        charges_autres = sum((_to_dec(a["debit"]) for a in balance if a["code"] in ("629", "625")), _ZERO)

        marge_brute = ventes - achats
        valeur_ajoutee = marge_brute - charges_autres
        resultat_net = valeur_ajoutee

        return {
            "chiffre_affaires": ventes.quantize(_CENT, rounding=ROUND_HALF_UP),
            "achats_consommes": achats.quantize(_CENT, rounding=ROUND_HALF_UP),
            "marge_brute": marge_brute.quantize(_CENT, rounding=ROUND_HALF_UP),
            "autres_charges_externes": charges_autres.quantize(_CENT, rounding=ROUND_HALF_UP),
            "valeur_ajoutee": valeur_ajoutee.quantize(_CENT, rounding=ROUND_HALF_UP),
            "resultat_exploitation": resultat_net.quantize(_CENT, rounding=ROUND_HALF_UP),
            "resultat_net": resultat_net.quantize(_CENT, rounding=ROUND_HALF_UP),
        }

    @staticmethod
    async def get_bilan(
        balance: List[Dict[str, Any]] | None = None,
        db: AsyncSession | None = None,
    ) -> Dict[str, Any]:
        """
        Génère le Bilan Synthétique (Actif vs Passif & Capitaux Propres) en Decimal exact.
        """
        if balance is None:
            balance = await SCFService.get_balance_generale(db=db)

        # Actif Circulant
        stocks = sum((_to_dec(a["solde_debiteur"]) for a in balance if a["code"].startswith("3")), _ZERO)
        creances = sum((_to_dec(a["solde_debiteur"]) for a in balance if a["code"] == "411"), _ZERO)
        trésorerie = sum((_to_dec(a["solde_debiteur"]) for a in balance if a["code"] == "530"), _ZERO)
        avances_fournisseurs = sum((_to_dec(a["solde_debiteur"]) for a in balance if a["code"] == "401"), _ZERO)
        total_actif = stocks + creances + trésorerie + avances_fournisseurs

        # Passif & Capitaux Propres (inclut dettes fournisseurs 401, avances clients 411 créditeur, découvert 530 créditeur)
        tcr = await SCFService.get_tcr(balance=balance, db=db)
        resultat = _to_dec(tcr["resultat_net"])
        fournisseurs = sum((_to_dec(a["solde_crediteur"]) for a in balance if a["code"] == "401"), _ZERO)
        avances_clients = sum((_to_dec(a["solde_crediteur"]) for a in balance if a["code"] == "411"), _ZERO)
        decouvert_caisse = sum((_to_dec(a["solde_crediteur"]) for a in balance if a["code"] == "530"), _ZERO)
        capitaux_propres = total_actif - fournisseurs - avances_clients - decouvert_caisse - resultat
        total_passif = capitaux_propres + resultat + fournisseurs + avances_clients + decouvert_caisse

        return {
            "actif": {
                "stocks": stocks.quantize(_CENT, rounding=ROUND_HALF_UP),
                "creances_clients": creances.quantize(_CENT, rounding=ROUND_HALF_UP),
                "avances_fournisseurs": avances_fournisseurs,
                "tresorerie_caisse": trésorerie.quantize(_CENT, rounding=ROUND_HALF_UP),
                "total": total_actif.quantize(_CENT, rounding=ROUND_HALF_UP),
            },
            "passif": {
                "capitaux_propres": capitaux_propres.quantize(_CENT, rounding=ROUND_HALF_UP),
                "resultat_exercice": resultat.quantize(_CENT, rounding=ROUND_HALF_UP),
                "dettes_fournisseurs": fournisseurs.quantize(_CENT, rounding=ROUND_HALF_UP),
                "avances_clients": avances_clients,
                "decouvert_caisse": decouvert_caisse,
                "total": total_passif.quantize(_CENT, rounding=ROUND_HALF_UP),
            },
        }
