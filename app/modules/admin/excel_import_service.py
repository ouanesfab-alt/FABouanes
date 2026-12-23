from __future__ import annotations

import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
import unicodedata

logger = logging.getLogger("fabouanes.excel_import")


def _norm_header(val: Any) -> str:
    """Lowercase and strip accents for robust Excel header matching."""
    text = str(val or "").strip().lower()
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


_LABEL_ONLY = {
    "CLIENT", "CLIENT:", "NOM", "NOM:", "NOM CLIENT", "NOM CLIENT:",
    "NOM DU CLIENT", "NOM DU CLIENT:", "RAISON SOCIALE", "RAISON SOCIALE:",
    "DATE", "DESIGNATION", "MONTANT A PAYER", "MONTANT", "VERSEMENT",
    "RESTE A PAYER", "RESTE A REGLE", "RESTE A REGLER", "SOLDE", "TOTAL", "SOMME",
    "TEL", "TEL:", "TELEPHONE", "TELEPHONE:", "MOBILE", "GSM",
}

_SUMMARY_KEYWORDS = (
    "total",
    "somme",
    "sous total",
    "sous-total",
    "reste a regle",
    "reste a regler",
    "reste a payer",
    "a reporter",
)

_PHONE_RE = re.compile(r"(?<!\d)(0[2-7](?:[\s./-]*\d){8,9})(?!\d)")
_EXCEL_ERROR_TOKENS = {"#ref!", "#value!", "#name?", "#div/0!", "#n/a", "#num!", "#null!"}
_EMPTY_STREAK_LIMIT = 60


def _cell_str(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in ("nan", "none") else text


def _is_opening_label(designation: str) -> bool:
    norm = _norm_header(designation)
    return "ancien" in norm or "solde d'ouverture" in norm or "ouverture" in norm


def _is_summary_row(raw_date: Any, designation: str) -> bool:
    norm_des = _norm_header(designation)
    norm_date = _norm_header(raw_date)
    if norm_date in ("total", "somme", "sous total", "sous-total"):
        return True
    if _is_opening_label(designation):
        return False
    if norm_des in ("total", "somme", "sous total", "sous-total"):
        return True
    return any(kw in norm_des for kw in _SUMMARY_KEYWORDS) and not _cell_str(raw_date)


def _extract_phone(text: str) -> str:
    match = _PHONE_RE.search(text or "")
    if not match:
        return ""
    return re.sub(r"[\s./-]+", "", match.group(1))


def _extract_client_header_info(top_rows: list[list[str]], file_path: str | Path) -> tuple[str, str]:
    """Extrait (nom_client, telephone) depuis les lignes d'en-tête avec repli sur le nom du fichier."""
    client_name = ""
    phone = ""
    for row in top_rows:
        for index, value in enumerate(row):
            if not value:
                continue
            upper = _norm_header(value).upper().rstrip(":").strip()
            if not phone:
                if "TEL" in upper or "MOBILE" in upper or "GSM" in upper:
                    inline = value.split(":", 1)[1].strip() if ":" in value else ""
                    cand = inline or (row[index + 1].strip() if index + 1 < len(row) else "")
                    extracted = _extract_phone(cand) or (cand if any(ch.isdigit() for ch in cand) else "")
                    if extracted:
                        phone = extracted
                else:
                    extracted = _extract_phone(value)
                    if extracted:
                        phone = extracted

        if not client_name:
            for value in row:
                if not value:
                    continue
                upper = _norm_header(value).upper().rstrip(":").strip()
                if upper in _LABEL_ONLY:
                    continue
                if (
                    "MONTANT A PAYER" in upper
                    or "RESTE A PAYER" in upper
                    or "DESIGNATION" in upper
                    or "VERSEMENT" in upper
                    or upper.startswith("TEL")
                ):
                    continue
                if _extract_phone(value) and not re.search(r"[A-Za-zÀ-ÿ]{3,}", value):
                    continue
                candidate = re.split(r"(?i)\s+tel\s*[:\-]?\s*", value)[0].strip()
                cand_upper = _norm_header(candidate).upper().rstrip(":").strip()
                if candidate and cand_upper not in _LABEL_ONLY:
                    client_name = candidate
                    break

    if not client_name:
        client_name = Path(file_path).stem.replace("_", " ").strip()
    return client_name, phone


def _to_decimal_optional(val: Any) -> Decimal | None:
    """Convertit une cellule Excel en Decimal ou None si vide / erreur de formule."""
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    if isinstance(val, (int, float)):
        return Decimal(str(val))
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "") or s.lower() in _EXCEL_ERROR_TOKENS:
        return None
    cleaned = s.replace("\xa0", "").replace(" ", "")
    cleaned = re.sub(r"(?i)\s*da$", "", cleaned).strip()
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif cleaned.count(",") == 1:
        int_part, frac_part = cleaned.split(",", 1)
        if re.fullmatch(r"\d{3}", frac_part) and re.fullmatch(r"[+-]?[1-9]\d{0,2}", int_part):
            cleaned = int_part + frac_part
        else:
            cleaned = cleaned.replace(",", ".")
    elif cleaned.count(",") > 1:
        cleaned = cleaned.replace(",", "")
    elif cleaned.count(".") > 1:
        cleaned = cleaned.replace(".", "")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def parse_client_history_excel(file_path: str) -> dict:
    """
    Parse un grand livre client au format Excel FABOuanes (robuste aux formules
    manquantes, Ancien Solde sans date, fautes de frappe de date et 3700 lignes vides).
    """
    import openpyxl

    try:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        sheet = wb[wb.sheetnames[0]]
    except Exception as e:
        raise ValueError(f"Impossible de lire le fichier Excel : {e}") from e

    try:
        # Lire les 12 premières lignes une seule fois pour détecter en-tête + client + téléphone
        probe_rows = [
            list(row) + [None] * max(0, 5 - len(row))
            for row in sheet.iter_rows(min_row=1, max_row=12, max_col=6, values_only=True)
        ]
        if not probe_rows:
            raise ValueError("Le fichier Excel est vide.")

        header_row_idx = None
        for idx, row in enumerate(probe_rows):
            row_vals = [_norm_header(val) for val in row if val is not None]
            if any("designation" in val for val in row_vals):
                header_row_idx = idx
                break
        if header_row_idx is None:
            header_row_idx = 3 if len(probe_rows) >= 4 else 2

        top_rows = [[_cell_str(v) for v in row] for row in probe_rows[:header_row_idx]]
        client_name, phone = _extract_client_header_info(top_rows, file_path)

        raw_entries: list[dict[str, Any]] = []
        empty_streak = 0
        data_start_row = header_row_idx + 2  # 1-based Excel row after header

        for row in sheet.iter_rows(min_row=data_start_row, max_col=5, values_only=True):
            row_vals = list(row) + [None] * max(0, 5 - len(row))
            raw_date, raw_des, raw_achat, raw_verse, raw_solde = row_vals[:5]

            has_payload = any(
                v is not None and _cell_str(v) != "" for v in (raw_date, raw_des, raw_achat, raw_verse)
            )
            if not has_payload:
                empty_streak += 1
                if empty_streak >= _EMPTY_STREAK_LIMIT:
                    break
                continue
            empty_streak = 0

            designation = _cell_str(raw_des)
            if isinstance(raw_date, str) and raw_date.strip().lower() == "date":
                continue
            if _is_summary_row(raw_date, designation):
                continue

            achat_dec = _to_decimal_optional(raw_achat) or Decimal("0")
            verse_dec = _to_decimal_optional(raw_verse) or Decimal("0")
            excel_solde_dec = _to_decimal_optional(raw_solde)
            is_opening = _is_opening_label(designation)

            # Ignorer les lignes totalement nulles sauf si ouverture avec solde explicite
            if achat_dec == 0 and verse_dec == 0 and not (is_opening and excel_solde_dec is not None and excel_solde_dec != 0):
                continue

            date_parsed = parse_flexible_date(raw_date, fallback_to_today=False) if raw_date is not None else None
            raw_entries.append(
                {
                    "date": date_parsed,
                    "designation": designation,
                    "achat": achat_dec,
                    "verse": verse_dec,
                    "excel_solde": excel_solde_dec,
                    "is_opening": is_opening,
                }
            )

        if not raw_entries:
            raise ValueError("Aucune ligne de données valide trouvée dans le fichier Excel.")

        # Résoudre les dates manquantes (ex: Ancien Solde sans date -> 1re date connue ou aujourd'hui)
        first_valid_date = next((e["date"] for e in raw_entries if e["date"]), None) or date.today().isoformat()
        last_valid_date = first_valid_date

        rows: list[dict[str, Any]] = []
        running_balance = Decimal("0")
        nb_ecarts_solde = 0
        nb_dates_estimees = 0
        nb_lignes_sans_date = 0
        warnings: list[str] = []

        for ordre, entry in enumerate(raw_entries):
            date_val = entry["date"]
            date_estimated = False
            if not date_val:
                date_val = first_valid_date if (ordre == 0 or entry["is_opening"]) else last_valid_date
                date_estimated = True
                nb_dates_estimees += 1
                nb_lignes_sans_date += 1
            else:
                last_valid_date = date_val

            achat = entry["achat"]
            verse = entry["verse"]
            excel_solde = entry["excel_solde"]

            if ordre == 0 and entry["is_opening"] and achat == 0 and verse == 0 and excel_solde is not None:
                running_balance = excel_solde
            else:
                running_balance = running_balance + achat - verse

            if excel_solde is not None and abs(running_balance - excel_solde) > Decimal("1"):
                nb_ecarts_solde += 1

            montant_achat = round(float(achat), 2)
            montant_verse = round(float(verse), 2)
            solde_cumule = round(float(running_balance), 2)
            type_op = _classify_operation(entry["designation"], montant_achat, montant_verse, ordre)

            rows.append(
                {
                    "ordre_import": ordre,
                    "date": date_val,
                    "date_estimated": date_estimated,
                    "designation": entry["designation"],
                    "montant_achat": montant_achat,
                    "montant_verse": montant_verse,
                    "solde_cumule": solde_cumule,
                    "solde_excel": round(float(excel_solde), 2) if excel_solde is not None else None,
                    "type_operation": type_op,
                }
            )

        # Compter les dates hors ordre
        nb_hors_ordre = 0
        for i in range(1, len(rows)):
            if rows[i]["date"] < rows[i - 1]["date"]:
                nb_hors_ordre += 1

        if nb_dates_estimees:
            warnings.append(f"{nb_dates_estimees} ligne(s) sans date (date estimée automatiquement)")
        if nb_ecarts_solde:
            warnings.append(f"{nb_ecarts_solde} écart(s) entre le solde recalculé et la formule Excel")
        if nb_hors_ordre:
            warnings.append(f"{nb_hors_ordre} date(s) hors ordre chronologique")

        return {
            "client_name": client_name,
            "phone": phone,
            "rows": rows,
            "solde_final": rows[-1]["solde_cumule"],
            "total_achats": round(sum(r["montant_achat"] for r in rows), 2),
            "total_verses": round(sum(r["montant_verse"] for r in rows), 2),
            "nb_lignes": len(rows),
            "history_count": len(rows),
            "nb_dates_hors_ordre": nb_hors_ordre,
            "nb_dates_estimees": nb_dates_estimees,
            "nb_lignes_sans_date": nb_lignes_sans_date,
            "nb_ecarts_solde": nb_ecarts_solde,
            "warnings": warnings,
        }
    finally:
        try:
            wb.close()
        except Exception as exc:
            logger.debug("Workbook close failed: %s", exc)


def _to_float(val) -> float:
    """Convertit une valeur brute Excel en float, 0.0 si vide/invalide."""
    dec = _to_decimal_optional(val)
    return float(dec) if dec is not None else 0.0


def _classify_operation(designation: str, montant_achat: float, montant_verse: float, ordre: int) -> str:
    """
    Classifie le type d'opération pour l'affichage.
    """
    if ordre == 0 and _is_opening_label(designation):
        return "ouverture"
    if montant_achat > 0 and montant_verse == 0:
        return "achat"
    if montant_achat == 0 and montant_verse > 0:
        return "versement"
    if montant_achat > 0 and montant_verse > 0:
        if abs(montant_achat - montant_verse) < 0.01:
            return "immediat"
        return "mixte"
    return "achat"


def parse_flexible_date(value, fallback_to_today: bool = True) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip() if value is not None else ""
    if not text or text.lower() in {"none", "nan", ""}:
        return date.today().isoformat() if fallback_to_today else None

    # Standardisation des séparateurs ET suppression des espaces parasites ('02 /08/2024' -> '02/08/2024')
    text = text.replace("-", "/").replace(".", "/").replace("\\", "/")
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s+", " ", text).strip()

    for fmt in ("%d/%m/%Y", "%Y/%m/%d", "%d/%m/%y", "%Y/%m/%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            d = datetime.strptime(text, fmt).date()
            if 1990 <= d.year <= 2100:
                return d.isoformat()
        except (ValueError, TypeError):
            pass

    # Gestion de l'année sur 3 chiffres (ex: 05/09/204 -> 2024-09-05, 27/06/203 -> 2023-06-27)
    match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s+.*)?$", text)
    if match:
        day, month, year = match.groups()
        if len(year) == 3:
            year = "202" + year[-1]
        elif len(year) == 2:
            year = "20" + year
        try:
            d = date(int(year), int(month), int(day))
            if 1990 <= d.year <= 2100:
                return d.isoformat()
        except (ValueError, TypeError):
            pass

    try:
        d = datetime.fromisoformat(text).date()
        if 1990 <= d.year <= 2100:
            return d.isoformat()
    except (ValueError, TypeError):
        pass

    try:
        from dateutil import parser as _du_parser

        d = _du_parser.parse(text, dayfirst=True).date()
        if 1990 <= d.year <= 2100:
            return d.isoformat()
    except Exception as exc:
        logger.debug("dateutil parse failed for %r: %s", text, exc)

    return date.today().isoformat() if fallback_to_today else None


def parse_flexible_amount(value) -> float:
    dec = _to_decimal_optional(value)
    if dec is not None:
        return float(dec)
    if value in (None, ""):
        return 0.0
    text = str(value).strip().replace("\xa0", "").replace(" ", "").replace("DA", "").replace("da", "")
    text = text.replace(",", ".") if text.count(",") == 1 and text.count(".") == 0 else text.replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else 0.0


def parse_excel_client_file(file_path) -> dict:
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Le module openpyxl est requis pour l'import Excel.") from exc

    workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]
        probe_rows = [
            list(row) + [None] * max(0, 5 - len(row))
            for row in sheet.iter_rows(min_row=1, max_row=12, max_col=6, values_only=True)
        ]

        header_row = None
        for idx, row in enumerate(probe_rows, start=1):
            joined = " | ".join(_norm_header(value) for value in row)
            if "designation" in joined and ("montant a payer" in joined or "reste a payer" in joined):
                header_row = idx
                break
            if header_row is None and any("designation" in _norm_header(v) for v in row if v is not None):
                header_row = idx

        top_rows = [
            [_cell_str(v) for v in row]
            for row in (probe_rows[: max(1, (header_row - 1))] if header_row else probe_rows[:6])
        ]
        client_name, phone = _extract_client_header_info(top_rows, file_path)

        history_count = 0
        opening_credit = Decimal("0")
        running_balance = Decimal("0")
        empty_streak = 0
        if header_row:
            for row in sheet.iter_rows(min_row=header_row + 1, max_col=5, values_only=True):
                raw_date, designation, amount, payment, balance = (list(row) + [None] * 5)[:5]
                designation_text = _cell_str(designation)
                if not any(v is not None and _cell_str(v) != "" for v in (raw_date, designation, amount, payment)):
                    empty_streak += 1
                    if empty_streak >= _EMPTY_STREAK_LIMIT:
                        break
                    continue
                empty_streak = 0
                if _is_summary_row(raw_date, designation_text):
                    continue
                achat_dec = _to_decimal_optional(amount) or Decimal("0")
                verse_dec = _to_decimal_optional(payment) or Decimal("0")
                balance_dec = _to_decimal_optional(balance)
                if achat_dec == 0 and verse_dec == 0 and not (_is_opening_label(designation_text) and balance_dec):
                    continue
                history_count += 1
                if history_count == 1 and _is_opening_label(designation_text) and achat_dec == 0 and verse_dec == 0 and balance_dec is not None:
                    running_balance = balance_dec
                else:
                    running_balance = running_balance + achat_dec - verse_dec
                if designation_text and "ancien solde" in _norm_header(designation_text):
                    opening_credit = balance_dec if balance_dec is not None else achat_dec
    finally:
        try:
            workbook.close()
        except Exception as exc:
            logger.debug("Workbook close failed in parse_excel_client_file: %s", exc)

    if opening_credit <= 0 and running_balance > 0:
        opening_credit = running_balance

    return {
        "name": client_name.strip(),
        "phone": phone.strip(),
        "address": "",
        "notes": f"Importe depuis Excel ({Path(file_path).name}). Lignes detectees: {history_count}.",
        "opening_credit": round(float(opening_credit or 0.0), 2),
        "final_balance": round(float(running_balance or 0.0), 2),
        "history_count": history_count,
        "source_file": Path(file_path).name,
    }


def parse_excel_bulk_clients(file_path: str) -> list[dict]:
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("Le module openpyxl est requis pour l'import Excel.") from exc

    workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]

        def cell_str(value: Any) -> str:
            return str(value).strip() if value is not None else ""

        header_row = None
        headers_map = {}

        for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            values = [_norm_header(value) for value in row]
            if any("nom" in val or "client" in val or "raison" in val for val in values):
                header_row = row_index
                for col_idx, val in enumerate(values):
                    if not val:
                        continue
                    if "nom" in val or "client" in val or "raison" in val:
                        headers_map["name"] = col_idx
                    elif "tel" in val or "phone" in val or "mobile" in val or "gsm" in val:
                        headers_map["phone"] = col_idx
                    elif "adresse" in val or "ville" in val or "location" in val:
                        headers_map["address"] = col_idx
                    elif "solde" in val or "credit" in val or "initial" in val:
                        headers_map["opening_credit"] = col_idx
                    elif "note" in val or "remarque" in val or "obs" in val:
                        headers_map["notes"] = col_idx
                break

        if header_row is None:
            header_row = 1
            headers_map = {"name": 0, "phone": 1, "address": 2, "opening_credit": 3, "notes": 4}

        clients = []
        for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
            row_vals = list(row)
            if not row_vals or not any(val is not None and str(val).strip() for val in row_vals):
                continue

            name_idx = headers_map.get("name")
            name = cell_str(row_vals[name_idx]) if name_idx is not None and name_idx < len(row_vals) else ""
            if not name or name.lower() in ["total", "somme"]:
                continue

            phone_idx = headers_map.get("phone")
            phone = cell_str(row_vals[phone_idx]) if phone_idx is not None and phone_idx < len(row_vals) else ""

            addr_idx = headers_map.get("address")
            address = cell_str(row_vals[addr_idx]) if addr_idx is not None and addr_idx < len(row_vals) else ""

            credit_idx = headers_map.get("opening_credit")
            credit_val = row_vals[credit_idx] if credit_idx is not None and credit_idx < len(row_vals) else 0.0
            opening_credit = parse_flexible_amount(credit_val)

            notes_idx = headers_map.get("notes")
            notes = cell_str(row_vals[notes_idx]) if notes_idx is not None and notes_idx < len(row_vals) else ""

            clients.append(
                {
                    "name": name,
                    "phone": phone,
                    "address": address,
                    "opening_credit": round(opening_credit, 2),
                    "notes": notes or f"Importé en masse depuis {Path(file_path).name}",
                }
            )

        return clients
    finally:
        try:
            workbook.close()
        except Exception as exc:
            logger.debug("Workbook close failed in parse_excel_bulk_clients: %s", exc)


def parse_excel_bulk_products(file_path: str) -> list[dict]:
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("Le module openpyxl est requis pour l'import Excel.") from exc

    workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]

        def cell_str(value: Any) -> str:
            return str(value).strip() if value is not None else ""

        header_row = None
        headers_map = {}

        for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            values = [_norm_header(value) for value in row]
            if any(
                "nom" in val or "designation" in val or "produit" in val or "article" in val
                for val in values
            ):
                header_row = row_index
                for col_idx, val in enumerate(values):
                    if not val:
                        continue
                    if "nom" in val or "designation" in val or "produit" in val or "article" in val:
                        headers_map["name"] = col_idx
                    elif "unite" in val or "unit" in val or "mesure" in val:
                        headers_map["unit"] = col_idx
                    elif "seuil" in val or "alerte" in val or "alert" in val:
                        headers_map["alert_threshold"] = col_idx
                    elif "stock" in val or "quantite" in val or "qte" in val:
                        headers_map["stock_qty"] = col_idx
                    elif "cout" in val or "achat" in val or "cost" in val:
                        headers_map["avg_cost"] = col_idx
                    elif "prix" in val or "vente" in val or "tarif" in val or "sale" in val:
                        headers_map["sale_price"] = col_idx
                break

        if header_row is None:
            header_row = 1
            headers_map = {"name": 0, "unit": 1, "stock_qty": 2, "sale_price": 3, "avg_cost": 4, "alert_threshold": 5}

        products = []
        for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
            row_vals = list(row)
            if not row_vals or not any(val is not None and str(val).strip() for val in row_vals):
                continue

            name_idx = headers_map.get("name")
            name = cell_str(row_vals[name_idx]) if name_idx is not None and name_idx < len(row_vals) else ""
            if not name or name.lower() in ["total", "somme"]:
                continue

            unit_idx = headers_map.get("unit")
            unit = cell_str(row_vals[unit_idx]) if unit_idx is not None and unit_idx < len(row_vals) else "kg"

            qty_idx = headers_map.get("stock_qty")
            qty_val = row_vals[qty_idx] if qty_idx is not None and qty_idx < len(row_vals) else 0.0
            stock_qty = parse_flexible_amount(qty_val)

            price_idx = headers_map.get("sale_price")
            price_val = row_vals[price_idx] if price_idx is not None and price_idx < len(row_vals) else 0.0
            sale_price = parse_flexible_amount(price_val)

            cost_idx = headers_map.get("avg_cost")
            cost_val = row_vals[cost_idx] if cost_idx is not None and cost_idx < len(row_vals) else 0.0
            avg_cost = parse_flexible_amount(cost_val)

            alert_idx = headers_map.get("alert_threshold")
            alert_val = row_vals[alert_idx] if alert_idx is not None and alert_idx < len(row_vals) else 0.0
            alert_threshold = parse_flexible_amount(alert_val)

            products.append(
                {
                    "name": name,
                    "unit": unit or "kg",
                    "stock_qty": round(stock_qty, 2),
                    "sale_price": round(sale_price, 2),
                    "avg_cost": round(avg_cost, 2),
                    "alert_threshold": round(alert_threshold, 2),
                }
            )

        return products
    finally:
        try:
            workbook.close()
        except Exception as exc:
            logger.debug("Workbook close failed in parse_excel_bulk_products: %s", exc)
