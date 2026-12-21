from __future__ import annotations

import logging
import threading
import time
import uuid
import sqlglot

from app.core.database import db_manager
from app.modules.assistant.sql_guard import validate_write_sql as guard_write_sql

logger = logging.getLogger("fabouanes.assistant.confirmations")

# ── Server-side single-use pending action confirmations ──────────────────
_PENDING_LOCK = threading.Lock()
_PENDING_ACTIONS: dict[str, dict] = {}
_PENDING_TTL_SECONDS = 300.0
_PENDING_MAX_SIZE = 500


def _prune_expired_pending(now: float) -> None:
    expired = [k for k, v in _PENDING_ACTIONS.items() if now >= v["expires_at"]]
    for k in expired:
        _PENDING_ACTIONS.pop(k, None)
    if len(_PENDING_ACTIONS) >= _PENDING_MAX_SIZE:
        oldest = sorted(_PENDING_ACTIONS.items(), key=lambda kv: kv[1]["expires_at"])
        for k, _ in oldest[: max(1, len(_PENDING_ACTIONS) - _PENDING_MAX_SIZE + 50)]:
            _PENDING_ACTIONS.pop(k, None)


def create_pending_action(user_id: int | None, func_name: str, func_args: dict) -> str:
    """Store a proposed mutating action server-side and return an opaque single-use token."""
    now = time.monotonic()
    token = uuid.uuid4().hex
    with _PENDING_LOCK:
        _prune_expired_pending(now)
        _PENDING_ACTIONS[token] = {
            "user_id": int(user_id) if user_id is not None else None,
            "name": str(func_name),
            "args": dict(func_args or {}),
            "expires_at": now + _PENDING_TTL_SECONDS,
        }
    return token


def consume_pending_action(token: str, user_id: int | None) -> dict | None:
    """Atomically pop and validate a server-side confirmation token bound to user_id."""
    if not token or not isinstance(token, str):
        return None
    now = time.monotonic()
    with _PENDING_LOCK:
        entry = _PENDING_ACTIONS.pop(token.strip(), None)
    if not entry:
        return None
    if now >= entry["expires_at"]:
        return None
    expected_uid = entry.get("user_id")
    actual_uid = int(user_id) if user_id is not None else None
    if expected_uid is not None and expected_uid != actual_uid:
        return None
    return {"name": entry["name"], "args": entry["args"]}


class DryRunRollback(Exception):
    def __init__(self, data):
        self.data = data


def dry_run_sql(query: str) -> str:
    """Simule une requête SQL d'écriture dans une transaction temporaire puis effectue un rollback."""
    validation = guard_write_sql(query)
    if not validation.ok:
        return f"⚠️ Requête SQL refusée : {validation.error}"

    query_to_run = validation.sql_to_run or query
    try:
        stmts = validation.statements or sqlglot.parse(query_to_run, read="postgres")
        if not stmts:
            return "⚠️ Requête SQL invalide."
        stmt = stmts[0]
        table_names = [t.name.lower() for t in stmt.find_all(sqlglot.exp.Table)]

        try:
            from app.core.database import is_sqlite

            with db_manager.db_transaction() as conn:
                if is_sqlite():
                    try:
                        conn.execute("PRAGMA busy_timeout = 4000")
                    except Exception as exc:
                        logger.debug("SQLite busy_timeout skipped: %s", exc)
                else:
                    conn.execute("SET LOCAL statement_timeout = '4000'")
                client_balances_before = {}
                if "clients" in table_names:
                    rows = conn.execute("SELECT id, name, current_balance FROM clients_with_stats").fetchall()
                    client_balances_before = {r[0]: (r[1], r[2]) for r in rows}

                cur = conn.execute(query_to_run)
                rowcount = getattr(cur, "rowcount", None)
                inserted_id = None
                try:
                    row = cur.fetchone()
                    if row:
                        if isinstance(row, dict):
                            inserted_id = row.get("id")
                        elif isinstance(row, (list, tuple)) and len(row) > 0:
                            inserted_id = row[0]
                except Exception as exc:
                    logger.debug("Could not fetch inserted_id: %s", exc)

                client_balances_after = {}
                if "clients" in table_names:
                    rows = conn.execute("SELECT id, name, current_balance FROM clients_with_stats").fetchall()
                    client_balances_after = {r[0]: r[2] for r in rows}

                res_info = {
                    "inserted_id": inserted_id,
                    "rowcount": rowcount,
                    "balances_before": client_balances_before,
                    "balances_after": client_balances_after,
                }
                raise DryRunRollback(res_info)
        except DryRunRollback as dr:
            res_info = dr.data
            inserted_id = res_info["inserted_id"]
            rowcount = res_info["rowcount"]
            client_balances_before = res_info["balances_before"]
            client_balances_after = res_info["balances_after"]

            parts = ["📝 **[Simulation] Résumé des modifications de données :**"]
            if inserted_id:
                parts.append(
                    f"• Création d'un nouvel enregistrement (ID temporaire : `{inserted_id}`) dans la table `{', '.join(table_names)}`."
                )
            elif rowcount is not None and rowcount > 0:
                parts.append(f"• Modification de `{rowcount}` ligne(s) dans la table `{', '.join(table_names)}`.")
            else:
                parts.append(f"• Exécution d'une modification sur la table `{', '.join(table_names)}`.")

            for cid, (name, bal_before) in client_balances_before.items():
                from decimal import Decimal

                bal_before_val = Decimal(str(bal_before or 0))
                bal_after_val = Decimal(str(client_balances_after.get(cid) or 0))
                if bal_before_val != bal_after_val:
                    parts.append(
                        f"   - Le solde de **{name}** passe de `{bal_before_val:,.2f} DA` à `{bal_after_val:,.2f} DA`."
                    )

            return "\n".join(parts)
    except Exception as e:
        return f"⚠️ La simulation (dry-run) a échoué : {str(e)}"


READ_ONLY_TOOL_NAMES = frozenset(
    {
        "change_theme",
        "execute_readonly_sql",
        "get_active_alerts",
        "get_business_insights",
        "get_current_weather",
        "get_enum_values",
        "get_export_link",
        "get_print_link",
        "get_recent_activity_logs",
        "get_schema",
        "get_user_note",
        "list_app_backups",
        "list_bon_space_documents",
        "list_recipes",
        "list_user_notes",
        "recall",
        "redirect_to",
        "run_financial_reconciliation",
        "search_clients",
        "search_products",
        "search_web",
        "get_stock_status",
        "get_payment_status",
        "get_financial_report",
        "generate_quote",
    }
)


def tool_requires_confirmation(tool_name: str) -> bool:
    return tool_name not in READ_ONLY_TOOL_NAMES


def get_tool_confirmation_message(name: str, args: dict) -> str:
    if name == "batch_execute_actions":
        actions = args.get("actions", [])
        msg_parts = [f"Exécuter un plan d'actions groupé de **{len(actions)} opération(s)** :"]
        for idx, act in enumerate(actions, 1):
            act_name = act.get("name", "action")
            act_args = act.get("args", {})
            sub_msg = get_tool_confirmation_message(act_name, act_args)
            msg_parts.append(f"**{idx}.** {sub_msg}")
        return "\n\n".join(msg_parts)
    elif name == "execute_write_sql":
        query = args.get("query", "")
        dry_summary = dry_run_sql(query)
        return (
            f"Exécuter la requête SQL suivante :\n```sql\n{query}\n```\n"
            f"{dry_summary}\n\n"
            f"⚠️ **Attention** : Cette action va modifier directement la base de données."
        )
    elif name == "modify_app_file":
        filepath = args.get("filepath", "")
        old_c = args.get("old_content", "")
        new_c = args.get("new_content", "")
        return f"Modifier le fichier `{filepath}` :\n**Avant :**\n```\n{old_c}\n```\n**Après :**\n```\n{new_c}\n```"
    elif name == "restore_app_backup":
        return f"Restaurer la base de données à partir de la sauvegarde `{args.get('backup_name')}` ? Attention, cette action écrasera les données actuelles."
    elif name == "create_app_user":
        return f"Créer l'utilisateur `{args.get('username')}` avec le rôle `{args.get('role')}` ?"
    elif name == "change_app_user_password":
        return f"Changer le mot de passe de l'utilisateur `{args.get('username')}` ?"
    elif name == "delete_app_user":
        return f"Supprimer définitivement l'utilisateur `{args.get('username')}` ?"
    elif name == "update_setting":
        return f"Mettre à jour le paramètre `{args.get('key')}` avec la valeur `{args.get('value')}` ?"
    elif name == "add_client":
        return f"Créer le client `{args.get('name')}` (Téléphone: {args.get('phone', '-')}, Solde initial: {args.get('opening_credit', 0)} DA) ?"
    elif name == "modify_client":
        return f"Modifier le client ID `{args.get('client_id')}` ?"
    elif name == "delete_client":
        return f"Supprimer le client ID `{args.get('client_id')}` ?"
    elif name == "add_supplier":
        return f"Creer le fournisseur `{args.get('name')}` ?"
    elif name == "modify_supplier":
        return f"Modifier le fournisseur ID `{args.get('supplier_id')}` ?"
    elif name == "delete_supplier":
        return f"Supprimer le fournisseur ID `{args.get('supplier_id')}` ?"
    elif name == "create_invoice_document":
        return f"Enregistrer une facture pour le client ID `{args.get('client_id')}` de type `{args.get('sale_type', 'credit')}` avec {len(args.get('items', []))} article(s) (Montant payé: {args.get('amount_paid', 0)} DA) ?"
    elif name == "add_sale":
        return f"Enregistrer une vente de {args.get('quantity')} {args.get('unit')} à {args.get('unit_price')} DA/unit (Montant payé: {args.get('amount_paid', 0)} DA) ?"
    elif name == "add_purchase":
        return f"Enregistrer un achat de {args.get('quantity')} {args.get('unit')} à {args.get('unit_price')} DA/unit ?"
    elif name == "add_payment":
        return f"Enregistrer un versement de {args.get('amount')} DA pour le client ID `{args.get('client_id')}` ?"
    elif name == "add_supplier_payment":
        return f"Enregistrer un versement de {args.get('amount')} DA au fournisseur ID `{args.get('supplier_id')}` ({args.get('payment_type', 'versement')}) ?"
    elif name == "delete_operation":
        return f"Annuler/Supprimer l'opération de type `{args.get('tx_kind')}` ID `{args.get('tx_id')}` ?"
    elif name == "add_expense":
        return f"Enregistrer une dépense de {args.get('amount')} DA dans la catégorie `{args.get('category')}` ?"
    elif name == "modify_expense":
        return f"Modifier la dépense ID `{args.get('expense_id')}` ?"
    elif name == "delete_expense":
        return f"Supprimer la dépense ID `{args.get('expense_id')}` ?"
    elif name == "add_production_batch":
        return f"Lancer un lot de production pour le produit ID `{args.get('finished_product_id')}` de quantité {args.get('quantity')} ?"
    elif name == "delete_production":
        return f"Annuler/Supprimer le lot de production ID `{args.get('batch_id')}` ?"
    elif name == "create_user_note":
        return f"Créer une nouvelle note '{args.get('title', 'Sans titre')}' ?"
    elif name == "save_user_note":
        return f"Enregistrer les modifications sur la note '{args.get('title') or args.get('note_id')}' ?"
    elif name == "delete_user_note":
        return f"Supprimer la note ID '{args.get('note_id')}' ?"
    elif name == "add_product":
        cat = args.get("category", "produit")
        return f"Créer le produit `{args.get('name')}` ({cat}, prix: {args.get('price', '-')} DA, stock initial: {args.get('stock_qty', 0)}) ?"
    elif name == "modify_product":
        return f"Modifier le produit ID `{args.get('product_id')}` ({args.get('category', '')}) ?"
    elif name == "delete_product":
        return f"Supprimer définitivement le produit ID `{args.get('product_id')}` ({args.get('category', '')}) ?"
    elif name == "create_recipe":
        return f"Enregistrer la recette '{args.get('name', 'Sans nom')}' pour le produit ID `{args.get('finished_product_id')}` ({len(args.get('items', []))} ingrédient(s)) ?"
    elif name == "delete_recipe":
        return f"Supprimer définitivement la recette ID `{args.get('recipe_id')}` ?"
    elif name == "import_bulk_clients_excel":
        return f"Importer en masse les clients depuis le fichier `{args.get('filepath', '')}` ? Cette opération peut créer plusieurs enregistrements."
    elif name == "import_bulk_products_excel":
        kind = "matières premières" if args.get("is_raw_material") else "produits finis"
        return f"Importer en masse les {kind} depuis `{args.get('filepath', '')}` ?"
    elif name == "import_client_excel":
        return f"Importer le client depuis le fichier Excel `{args.get('filepath', '')}` ?"
    elif name == "import_client_history_excel":
        return f"Importer l'historique Excel pour le client ID `{args.get('client_id', 'auto-détecté')}` depuis `{args.get('filepath', '')}` ?"
    elif name == "save_backup_settings":
        return f"Enregistrer la configuration des sauvegardes (répertoire: `{args.get('gdrive_backup_dir', '-')}`) ?"
    elif name == "update_app_user":
        return f"Mettre à jour l'utilisateur ID `{args.get('user_id')}` (rôle: `{args.get('role', '-')}`) ?"
    elif name == "forget":
        return f"Supprimer définitivement le souvenir ID #{args.get('memory_id')} de la mémoire de l'assistant IA ?"
    return f"Confirmer l'opération '{name}' avec les paramètres : {args}"
