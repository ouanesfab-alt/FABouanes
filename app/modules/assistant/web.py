import json
import logging
import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse

from app.core.database import db_manager
from app.core.permissions import PERMISSION_SETTINGS_MANAGE
from app.core.security import encrypt_val
from app.modules.assistant.schema_context import get_encryption_key, get_gemini_api_key
from app.modules.assistant.service import run_assistant_agent_generator, start_ollama
from app.web.deps import require_permission, verify_csrf_token

_logger = logging.getLogger("fabouanes.assistant.web")

router = APIRouter(dependencies=[Depends(verify_csrf_token)])


@router.get("/assistant", name="assistant_chat_page")
async def assistant_page(request: Request):
    """Redirect to dashboard — the AI assistant is now integrated directly there."""
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/assistant/briefing")
async def assistant_briefing(request: Request):
    """Endpoint pour le Morning Briefing proactif de l'assistant IA."""
    denied = require_permission(request, "assistant.read")
    if denied:
        return JSONResponse({"has_briefing": False}, status_code=403)
    try:
        from app.modules.assistant.briefing import generate_briefing_async

        result = await generate_briefing_async()
        return JSONResponse(result)
    except Exception:
        _logger.exception("Morning briefing generation failed")
        return JSONResponse({"has_briefing": False, "error": "Impossible de générer le briefing."})


def _resolve_api_key(req_api_key: str, allow_persist: bool = False) -> str:
    """Détermine la clé d'API Gemini active. Seuls les admins peuvent la persister globalement."""
    api_key = ""
    if allow_persist and req_api_key and not req_api_key.startswith("••••"):
        api_key = req_api_key
        try:
            stored_key_encrypted = db_manager.get_setting("gemini_api_key", "").strip()
            from app.core.security import decrypt_val

            stored_key_decrypted = decrypt_val(stored_key_encrypted, get_encryption_key()) or ""
            if api_key != stored_key_decrypted:
                encrypted_key = encrypt_val(api_key, get_encryption_key())
                if not encrypted_key:
                    raise ValueError("Chiffrement de la clé impossible")
                db_manager.set_setting("gemini_api_key", encrypted_key)
        except Exception as exc:
            _logger.warning("Failed persisting encrypted API key: %s", exc)

    if not api_key:
        api_key = get_gemini_api_key()
    return api_key


def _parse_audio_message(message: str) -> tuple[str, dict | None]:
    """Extrait le texte et les données inline base64 d'une note vocale enregistrée."""
    import re

    audio_match = re.match(r"^\[AUDIO:([^|]+)\|(.*)\]$", message)
    if not audio_match:
        return message, None

    data_url = audio_match.group(1).strip()
    transcript = audio_match.group(2).strip()
    audio_inline = None
    if data_url.startswith("data:") and ";base64," in data_url:
        meta, b64_data = data_url.split(";base64,", 1)
        mime_type_audio = meta.split("data:")[1]
        audio_inline = {"mimeType": mime_type_audio, "data": b64_data}

    message_text_for_llm = transcript if transcript else "Transcris ce message audio et réponds en conséquence."
    return message_text_for_llm, audio_inline


def _handle_file_attachment(file_obj: dict | None, new_message: dict) -> None:
    """Traite et attache un fichier (Excel ou générique) au message LLM."""
    if not file_obj or not isinstance(file_obj, dict):
        return

    mime_type = file_obj.get("mime_type")
    data = file_obj.get("data")
    filename = file_obj.get("name", "upload.xlsx")

    is_excel = filename.lower().endswith((".xlsx", ".xlsm")) or (
        mime_type and ("sheet" in mime_type.lower() or "excel" in mime_type.lower())
    )

    if is_excel and mime_type and data:
        import base64
        from pathlib import Path

        from app.core.config import BASE_DIR

        import_dir = Path(BASE_DIR) / "app" / "runtime" / "imports"
        import_dir.mkdir(parents=True, exist_ok=True)

        safe_name = "".join(c for c in filename if c.isalnum() or c in (".", "_", "-")).strip()
        if not safe_name:
            safe_name = "temp_upload.xlsx"

        target_path = import_dir / safe_name
        try:
            file_bytes = base64.b64decode(data)
            with open(target_path, "wb") as f:
                f.write(file_bytes)

            abs_path_str = os.path.abspath(str(target_path))
            new_message["parts"][0]["text"] += (
                f"\n\n[INFO SYSTÈME : Fichier Excel joint '{filename}' enregistré temporairement sur le serveur à l'emplacement : {abs_path_str}. Pour l'importer, appelle l'outil approprié comme `import_client_excel` ou `import_client_history_excel` avec cet emplacement exact.]"
            )
        except Exception as e:
            new_message["parts"][0]["text"] += (
                f"\n\n[INFO SYSTÈME : Échec de l'enregistrement du fichier Excel joint '{filename}' : {str(e)}]"
            )
    elif mime_type and data:
        new_message["parts"].append({"inlineData": {"mimeType": mime_type, "data": data}})


def _create_chat_stream(
    history: list, new_message: dict, confirmed_query: str | None, api_key: str, user_role: str
) -> StreamingResponse:
    """Génère le flux StreamingResponse SSE pour le chat assistant."""

    async def chat_event_generator():
        try:
            if confirmed_query:
                messages_to_send = history
            else:
                if history and history[-1].get("role") == "user":
                    messages_to_send = history
                else:
                    messages_to_send = history + [new_message]
            async for event in run_assistant_agent_generator(
                messages_to_send, api_key or "", confirmed_query, user_role=user_role
            ):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception:
            _logger.exception("Assistant streaming error")
            yield f"data: {json.dumps({'type': 'error', 'error': 'Une erreur interne est survenue.'}, ensure_ascii=False)}\n\n"
        finally:
            from app.core.request_state import get_request_state

            state = get_request_state()
            if state is not None:
                db = getattr(state, "db", None)
                if db is not None:
                    try:
                        db.close()
                    except Exception as exc:
                        _logger.debug("Error closing db connection on generator exit: %s", exc)
                read_db = getattr(state, "read_db", None)
                if read_db is not None:
                    try:
                        read_db.close()
                    except Exception as exc:
                        _logger.debug("Error closing read_db connection on generator exit: %s", exc)

    return StreamingResponse(chat_event_generator(), media_type="text/event-stream")


@router.post("/assistant/chat")
async def assistant_chat(request: Request):
    denied = require_permission(request, "assistant.write")
    if denied:
        return JSONResponse({"success": False, "error": "Permission refusée."}, status_code=403)

    selected_model = db_manager.get_setting("gemini_model", "gemini-3.1-flash-lite").strip()
    is_local = selected_model.lower() in ("local", "ollama")

    try:
        body = await request.json()
        message = body.get("message", "").strip()
        history = body.get("history", [])
        file_obj = body.get("file")
        confirmed_query = body.get("confirmed_query")
        req_api_key = body.get("gemini_api_key", "").strip()

        from app.web.deps import get_current_user

        user = get_current_user(request)
        user_role = user.get("role", "operator") if isinstance(user, dict) else getattr(user, "role", "operator")
        api_key = _resolve_api_key(req_api_key, allow_persist=(user_role == "admin"))

        if not is_local and not api_key:
            return JSONResponse(
                {
                    "success": False,
                    "error": "Clé d'API Gemini manquante. Veuillez la configurer dans la barre latérale.",
                }
            )

        if not message:
            return JSONResponse({"success": False, "error": "Message vide."})

        message_text_for_llm, audio_inline = _parse_audio_message(message)

        parts: list[dict[str, object]] = [{"text": message_text_for_llm}]
        if audio_inline:
            parts.append({"inlineData": audio_inline})
        new_message = {"role": "user", "parts": parts}

        _handle_file_attachment(file_obj, new_message)

        return _create_chat_stream(history, new_message, confirmed_query, api_key, user_role)

    except Exception:
        _logger.exception("Erreur interne dans /assistant/chat")
        return JSONResponse({"success": False, "error": "Une erreur interne s'est produite."})


@router.post("/assistant/settings", name="assistant_save_settings")
async def save_settings(request: Request):
    denied = require_permission(request, PERMISSION_SETTINGS_MANAGE)
    if denied:
        return denied

    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        data = await request.json()
        api_key = data.get("gemini_api_key", "").strip()
        selected_model = data.get("gemini_model", "").strip()
    else:
        form = await request.form()
        api_key = form.get("gemini_api_key", "").strip()
        selected_model = form.get("gemini_model", "").strip()

    if api_key:
        # Si la clé saisie n'est pas masquée, on la chiffre avant de l'enregistrer
        if not api_key.startswith("••••"):
            encrypted_key = encrypt_val(api_key, get_encryption_key())
            if not encrypted_key:
                return JSONResponse({"success": False, "error": "Chiffrement impossible."}, status_code=500)
            db_manager.set_setting("gemini_api_key", encrypted_key)

    if selected_model:
        db_manager.set_setting("gemini_model", selected_model)
        if selected_model.lower() in ("local", "ollama"):
            try:
                start_ollama()
            except Exception as exc:
                _logger.warning("Failed auto-starting Ollama process: %s", exc)

    is_ajax = (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        or "application/json" in request.headers.get("accept", "")
        or "application/json" in content_type
    )

    if is_ajax:
        return JSONResponse({"success": True})

    return RedirectResponse("/dashboard", status_code=303)


@router.post("/assistant/test-key")
async def test_api_key_endpoint(request: Request):
    denied = require_permission(request, PERMISSION_SETTINGS_MANAGE)
    if denied:
        return JSONResponse({"success": False, "error": "Permission refusée."}, status_code=403)
    try:
        from app.modules.assistant.schema_context import get_gemini_api_key

        key = get_gemini_api_key()
        if not key:
            return JSONResponse({"success": False, "error": "Aucune clé d'API enregistrée."})

        import httpx

        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent"
        headers = {"x-goog-api-key": key}
        payload = {"contents": [{"parts": [{"text": "Say ok"}]}]}
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.post(url, json=payload, headers=headers)
            if res.status_code == 200:
                return JSONResponse({"success": True, "message": "Connexion établie avec succès avec Google Gemini !"})
            else:
                try:
                    err_data = res.json()
                    err_msg = err_data.get("error", {}).get("message", res.text)
                    err_reason = ""
                    details = err_data.get("error", {}).get("details", [])
                    if details and isinstance(details, list):
                        err_reason = details[0].get("reason", "")
                except Exception:
                    err_msg = res.text
                    err_reason = ""

                if "API_KEY_SERVICE_BLOCKED" in err_reason or "api_key_service_blocked" in err_msg.lower():
                    friendly_err = "Clé bloquée : L'API Generative Language (Gemini) est restreinte ou désactivée pour cette clé dans la console Google Cloud. Veuillez créer une clé directement depuis Google AI Studio."
                elif "leaked" in err_msg.lower():
                    friendly_err = "Clé révoquée : Google a signalé et désactivé cette clé pour des raisons de sécurité (exposée/leakée)."
                else:
                    friendly_err = f"Erreur de l'API Google ({res.status_code}) : {err_msg}"
                return JSONResponse({"success": False, "error": friendly_err})
    except Exception as e:
        return JSONResponse({"success": False, "error": f"Erreur de communication : {str(e)}"})


@router.get("/api/assistant/threads")
async def get_assistant_threads(request: Request):
    """Récupère l'historique des discussions sauvegardé en base de données."""
    denied = require_permission(request, "assistant.read")
    if denied:
        return JSONResponse({"threads": []}, status_code=403)
    from app.modules.assistant.history import async_list_persisted_threads

    threads = await async_list_persisted_threads(limit=20)
    return JSONResponse({"threads": threads})


@router.post("/api/assistant/threads/save")
async def save_assistant_thread(request: Request):
    """Enregistre ou met à jour un fil de discussion dans la base de données."""
    denied = require_permission(request, "assistant.write")
    if denied:
        return JSONResponse({"success": False, "error": "Non autorisé"}, status_code=403)
    try:
        data = await request.json()
    except ValueError:
        return JSONResponse({"success": False, "error": "JSON invalide"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"success": False, "error": "Objet attendu"}, status_code=400)
    thread_id = data.get("thread_id")
    title = data.get("title", "Discussion")
    history = data.get("history", [])
    if not isinstance(thread_id, str) or not thread_id.strip():
        return JSONResponse({"success": False, "error": "thread_id manquant"}, status_code=400)
    if not isinstance(title, str) or not isinstance(history, list) or not all(isinstance(item, dict) for item in history):
        return JSONResponse({"success": False, "error": "Discussion invalide"}, status_code=400)
    try:
        from app.modules.assistant.history import async_persist_thread

        ok = await async_persist_thread(thread_id.strip(), title.strip(), history)
        return JSONResponse({"success": ok})
    except Exception:
        _logger.exception("Failed to save assistant thread")
        return JSONResponse({"success": False, "error": "Erreur serveur interne."}, status_code=500)
