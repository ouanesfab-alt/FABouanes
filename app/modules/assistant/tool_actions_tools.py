# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
from typing import Any, Dict

logger = logging.getLogger("fabouanes.assistant")


async def handle_tools(
    func_name: str, func_args: dict, session_maker, user_role: str = "operator"
) -> Dict[str, Any] | None:

    if func_name == "list_user_notes":
        from app.utils.tool_pages import list_user_notes

        return {"notes": list_user_notes()}

    elif func_name == "get_user_note":
        from app.utils.tool_pages import get_user_note

        note_id = func_args.get("note_id", "")
        return {"note": get_user_note(note_id)}

    elif func_name == "create_user_note":
        from app.utils.tool_pages import create_user_note

        title = func_args.get("title", "Sans titre")
        content = func_args.get("content", "")
        color = func_args.get("color", "blue")
        kwargs = {}
        if func_args.get("kind") is not None:
            kwargs["kind"] = str(func_args.get("kind") or "event")
        if func_args.get("task_list") is not None:
            kwargs["task_list"] = str(func_args.get("task_list") or "Mes tâches")
        if func_args.get("starred") is not None:
            kwargs["starred"] = bool(func_args.get("starred"))
        if func_args.get("subtasks") is not None:
            kwargs["subtasks"] = func_args.get("subtasks")
        if func_args.get("location") is not None:
            kwargs["location"] = str(func_args.get("location") or "")
        if func_args.get("duration") is not None:
            kwargs["duration"] = func_args.get("duration")
        if func_args.get("all_day") is not None:
            kwargs["all_day"] = bool(func_args.get("all_day"))
        if func_args.get("date") is not None:
            kwargs["date"] = str(func_args.get("date") or "")
        if func_args.get("time") is not None:
            kwargs["time_str"] = str(func_args.get("time") or "")
        if func_args.get("category") is not None:
            kwargs["category"] = str(func_args.get("category") or "general")
        if func_args.get("priority") is not None:
            kwargs["priority"] = str(func_args.get("priority") or "normal")
        if func_args.get("recurrence") is not None:
            kwargs["recurrence"] = str(func_args.get("recurrence") or "none")
        if func_args.get("pinned") is not None:
            kwargs["pinned"] = bool(func_args.get("pinned"))
        if func_args.get("done") is not None:
            kwargs["done"] = bool(func_args.get("done"))
        return {"note": create_user_note(title, content, color, **kwargs)}

    elif func_name == "save_user_note":
        from app.utils.tool_pages import get_user_note, save_user_note

        note_id = func_args.get("note_id", "")
        existing = get_user_note(note_id) if note_id else None
        title = func_args.get("title") if "title" in func_args and func_args.get("title") is not None else ((existing or {}).get("title") or "")
        content = func_args.get("content") if "content" in func_args and func_args.get("content") is not None else ((existing or {}).get("content") or "")
        color = (
            func_args.get("color")
            if "color" in func_args and func_args.get("color") is not None
            else ((existing or {}).get("color") or "yellow")
        )
        pinned = (
            bool(func_args.get("pinned"))
            if "pinned" in func_args and func_args.get("pinned") is not None
            else bool((existing or {}).get("pinned", False))
        )
        kwargs = {}
        for arg_key, kw_key in (
            ("kind", "kind"),
            ("task_list", "task_list"),
            ("location", "location"),
            ("date", "date"),
            ("time", "time_str"),
            ("category", "category"),
            ("priority", "priority"),
            ("recurrence", "recurrence"),
        ):
            if arg_key in func_args and func_args.get(arg_key) is not None:
                kwargs[kw_key] = str(func_args.get(arg_key) or "")
        if "duration" in func_args and func_args.get("duration") is not None:
            kwargs["duration"] = func_args.get("duration")
        if "subtasks" in func_args and func_args.get("subtasks") is not None:
            kwargs["subtasks"] = func_args.get("subtasks")
        for bool_key in ("all_day", "starred", "done"):
            if bool_key in func_args and func_args.get(bool_key) is not None:
                kwargs[bool_key] = bool(func_args.get(bool_key))
        return {"note": save_user_note(note_id, title, content, color, pinned, **kwargs)}

    elif func_name == "delete_user_note":
        from app.utils.tool_pages import delete_user_note

        note_id = func_args.get("note_id", "")
        return {"success": delete_user_note(note_id)}

    elif func_name == "remember":
        from app.modules.assistant.memory import async_remember as mem_remember

        content = func_args.get("content", "").strip()
        category = func_args.get("category", "general").strip()
        return await mem_remember(content, category=category, source="user_explicit")

    elif func_name == "recall":
        from app.modules.assistant.memory import async_recall as mem_recall

        query = func_args.get("query", "").strip()
        return await mem_recall(query, limit=10)

    elif func_name == "forget":
        from app.modules.assistant.memory import async_forget as mem_forget

        memory_id = func_args.get("memory_id", 0)
        return await mem_forget(int(memory_id))

    elif func_name == "list_bon_space_documents":
        from app.modules.reports.bon_space_service import list_bon_space_documents

        q = func_args.get("query", "").strip()
        kind = func_args.get("kind", "").strip()
        limit = int(func_args.get("limit") or 80)
        docs = await list_bon_space_documents(q=q, kind=kind, limit=limit)
        for d in docs:
            d.pop("search_text", None)
        return {"documents": docs}

    elif func_name == "get_recent_activity_logs":
        from app.modules.admin.activity_service import list_admin_activity

        limit = int(func_args.get("limit") or 50)
        activities = await list_admin_activity(limit=limit)
        return {"logs": [act.get("sentence") for act in activities if act.get("sentence")]}

    elif func_name == "get_active_alerts":
        from sqlalchemy import select

        from app.core.models import FinishedProduct, RawMaterial
        from app.modules.admin.alert_service import check_overdue_clients

        alerts = []
        async with session_maker() as session:
            raws_res = await session.execute(
                select(RawMaterial.name, RawMaterial.stock_qty, RawMaterial.alert_threshold, RawMaterial.unit).where(
                    RawMaterial.stock_qty <= RawMaterial.alert_threshold, RawMaterial.alert_threshold > 0
                )
            )
            for row in raws_res.all():
                alerts.append(
                    f"Alerte Stock Matière : '{row.name}' est bas ({row.stock_qty} {row.unit} restant, seuil: {row.alert_threshold})"
                )

            finished_res = await session.execute(
                select(
                    FinishedProduct.name,
                    FinishedProduct.stock_qty,
                    FinishedProduct.alert_threshold,
                    FinishedProduct.default_unit,
                ).where(
                    FinishedProduct.stock_qty <= FinishedProduct.alert_threshold, FinishedProduct.alert_threshold > 0
                )
            )
            for row in finished_res.all():
                alerts.append(
                    f"Alerte Stock Produit : '{row.name}' est bas ({row.stock_qty} {row.default_unit} restant, seuil: {row.alert_threshold})"
                )

            overdue_clients = await check_overdue_clients(db=session)
            for cl in overdue_clients:
                alerts.append(
                    f"Alerte Paiement : Client '{cl['name']}' est inactif depuis {int(cl['jours_inactif'] or 0)} jours avec une dette en cours de {cl['balance']:,} DA"
                )

        return {"alerts": alerts if alerts else ["Aucune alerte active."]}

    elif func_name == "redirect_to":
        url = func_args.get("url", "/")
        return {"redirect_url": url}

    elif func_name == "change_theme":
        theme = func_args.get("theme", "light")
        return {"theme": theme}

    return None
