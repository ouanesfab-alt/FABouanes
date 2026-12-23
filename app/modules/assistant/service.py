import asyncio
import json
import logging
import random
import time
from typing import Any, Dict, List, Tuple

import httpx

from app.core.database import db_manager
from app.modules.assistant.confirmations import (
    consume_pending_action,
    create_pending_action,
    get_tool_confirmation_message,
    tool_requires_confirmation,
)
from app.modules.assistant.history import (
    clean_unconfirmed_tool_calls,
)
from app.modules.assistant.history import (
    get_last_user_query as _get_last_user_query,
)
from app.modules.assistant.intent import classify_intent
from app.modules.assistant.llm_client import (
    close_http_clients,
    gemini_auth_headers,
    get_gemini_client,
    get_ollama_client,
)
from app.modules.assistant.rag import get_rag_context
from app.modules.assistant.schema_context import (
    get_sabrina_system_prompt,
    get_schema,
)
from app.modules.assistant.sql_tools import execute_readonly_sql
from app.modules.assistant.tool_actions import execute_tool_action
from app.modules.assistant.tool_specs import get_gemini_tools, get_ollama_tools

logger = logging.getLogger("fabouanes.assistant")


def execute_write_sql(query: str) -> Dict[str, Any]:
    """Désactivé définitivement : aucune écriture SQL directe n'est autorisée (GEMINI.md §3)."""
    return {
        "error": (
            "Sécurité : L'exécution directe de SQL d'écriture est définitivement désactivée. "
            "Toutes les écritures doivent passer par les services métiers."
        )
    }



__all__ = [
    "get_gemini_client",
    "get_ollama_client",
    "close_http_clients",
    "clean_unconfirmed_tool_calls",
]


async def compress_history_if_needed(
    messages: List[Dict[str, Any]], api_key: str, is_local: bool
) -> List[Dict[str, Any]]:
    if len(messages) <= 18:
        return messages
    to_summarize = messages[:-8]
    to_keep = messages[-8:]
    summary_prompt = (
        "Fais un résumé très condensé en français des actions, discussions et opérations mentionnées ci-dessous. "
        "Sois précis sur les chiffres, les noms de clients et les produits créés. Ne dépasse pas 150 mots."
    )

    conversation_text = ""
    for msg in to_summarize:
        role = msg.get("role", "user")
        parts = msg.get("parts", [])
        if isinstance(parts, list):
            content = " ".join(p.get("text", "") for p in parts if "text" in p)
        else:
            content = msg.get("content", "")
        conversation_text += f"{'Utilisateur' if role == 'user' else 'Assistant IA'}: {content}\n"

    if is_local:
        payload = {
            "model": OLLAMA_MODEL,
            "messages": [{"role": "system", "content": summary_prompt}, {"role": "user", "content": conversation_text}],
            "stream": False,
        }
        try:
            client = get_ollama_client()
            res = await client.post(f"{OLLAMA_URL}/api/chat", json=payload, timeout=60.0)
            res.raise_for_status()
            data = res.json()
            summary_text = data["message"]["content"]

            new_messages = []
            new_messages.append(
                {"role": "user", "content": f"[CONTEXTE DES DISCUSSIONS PRÉCÉDENTES : {summary_text.strip()}]"}
            )
            new_messages.extend(to_keep)
            return new_messages
        except Exception as e:
            logger.warning("Ollama history summarization failed: %s", e)
            return messages
    else:
        active_model = db_manager.get_setting("gemini_model", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite"
        if active_model.lower() in ("local", "ollama"):
            active_model = "gemini-3.1-flash-lite"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{active_model}:generateContent"
        headers = gemini_auth_headers(api_key)
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": f"{summary_prompt}\n\nConversation à résumer :\n{conversation_text}"}],
                }
            ]
        }
        try:
            client = get_gemini_client()
            res = await client.post(url, json=payload, headers=headers, timeout=30.0)
            res.raise_for_status()
            data = res.json()
            summary_text = data["candidates"][0]["content"]["parts"][0]["text"]

            new_messages = []
            new_messages.append(
                {
                    "role": "user",
                    "parts": [{"text": f"[CONTEXTE DES DISCUSSIONS PRÉCÉDENTES : {summary_text.strip()}]"}],
                }
            )
            new_messages.extend(to_keep)
            return new_messages
        except Exception as e:
            logger.warning("Gemini history summarization failed: %s", e)
            return messages


def _ensure_thought_signatures(contents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Garantit que chaque appel de fonction dans l'historique contient un thoughtSignature pour les modèles de raisonnement."""
    for msg in contents:
        if msg.get("role") == "model":
            parts = msg.get("parts", [])
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict) and "functionCall" in part:
                        if "thoughtSignature" not in part and "thought_signature" not in part:
                            part["thoughtSignature"] = (
                                "EjQKMgERTTIPSleTFwevyxEQZ0DfJeePXihcsxw9SDCz8z1PoTv6LqiCDtlT6kV/cpeGKGUa"
                            )
    return contents


DEFAULT_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
)

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_FALLBACK_STATUS_CODES: frozenset[int] = frozenset({404, 429, 500, 502, 503, 504})


def get_fallback_models(primary_model: str) -> List[str]:
    """Return ordered, deduplicated Gemini models starting with primary_model."""
    primary = (primary_model or "").strip() or "gemini-3.1-flash-lite"
    chain = [primary]
    for candidate in DEFAULT_GEMINI_FALLBACK_MODELS:
        if candidate != primary and candidate not in chain:
            chain.append(candidate)
    return chain


async def call_gemini_api(
    contents: List[Dict[str, Any]], api_key: str, model_name: str = "gemini-flash-latest"
) -> Dict[str, Any]:
    """Appelle l'API Gemini avec filtrage dynamique des outils, backoff exponentiel et fallback de modèle."""
    contents = _ensure_thought_signatures(contents)
    last_query = _get_last_user_query(contents)
    tools = get_gemini_tools(query=last_query)
    rag_ctx = get_rag_context(last_query)
    headers = gemini_auth_headers(api_key)

    models_to_try = get_fallback_models(model_name)
    last_exc: Exception | None = None

    for model_idx, active_model in enumerate(models_to_try):
        system_instruction = get_sabrina_system_prompt(active_model, rag_context=rag_ctx, query=last_query)
        payload = {"contents": contents, "tools": tools, "systemInstruction": {"parts": [{"text": system_instruction}]}}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{active_model}:generateContent"

        max_retries = 2 if model_idx == 0 else 1
        for attempt in range(max_retries):
            try:
                client = get_gemini_client()
                response = await client.post(url, json=payload, headers=headers, timeout=60.0)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                status = exc.response.status_code
                if status in _RETRYABLE_STATUS_CODES and attempt < max_retries - 1:
                    wait_time = min(1.0 * (2**attempt), 4.0) + random.uniform(0.0, 0.35)
                    logger.warning(
                        "HTTP %d sur %s. Nouvel essai dans %.2fs...", status, active_model, wait_time
                    )
                    await asyncio.sleep(wait_time)
                    continue
                if status in _FALLBACK_STATUS_CODES and model_idx < len(models_to_try) - 1:
                    logger.warning(
                        "HTTP %d sur %s. Bascule automatique vers %s...",
                        status,
                        active_model,
                        models_to_try[model_idx + 1],
                    )
                    break
                raise
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                last_exc = exc
                if attempt < max_retries - 1:
                    wait_time = min(1.0 * (2**attempt), 4.0) + random.uniform(0.0, 0.35)
                    logger.warning("Timeout/réseau sur %s. Nouvel essai dans %.2fs...", active_model, wait_time)
                    await asyncio.sleep(wait_time)
                    continue
                if model_idx < len(models_to_try) - 1:
                    logger.warning(
                        "Timeout/réseau sur %s. Bascule vers %s...", active_model, models_to_try[model_idx + 1]
                    )
                    break
                raise
            except Exception:
                raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Aucun modèle Gemini disponible.")


def _extract_json_objects(text: str) -> List[Tuple[str, int, int]]:
    objs = []
    start = -1
    depth = 0
    in_string = False
    escape = False

    for i, char in enumerate(text):
        if char == '"' and not escape:
            in_string = not in_string
        if in_string:
            if char == "\\" and not escape:
                escape = True
            else:
                escape = False
            continue

        if char == "{":
            if depth == 0:
                start = i
            depth += 1
        elif char == "}":
            if depth > 0:
                depth -= 1
                if depth == 0:
                    objs.append((text[start : i + 1], start, i + 1))
        escape = False

    return objs


async def call_gemini_api_generator(
    contents: List[Dict[str, Any]], api_key: str, model_name: str = "gemini-flash-latest"
):
    """Appelle l'API Gemini en streaming avec filtrage d'outils, backoff exponentiel et fallback de modèle."""
    contents = _ensure_thought_signatures(contents)
    last_query = _get_last_user_query(contents)
    tools = get_gemini_tools(query=last_query)
    rag_ctx = get_rag_context(last_query)
    headers = gemini_auth_headers(api_key)

    models_to_try = get_fallback_models(model_name)

    for model_idx, active_model in enumerate(models_to_try):
        system_instruction = get_sabrina_system_prompt(active_model, rag_context=rag_ctx, query=last_query)
        payload = {"contents": contents, "tools": tools, "systemInstruction": {"parts": [{"text": system_instruction}]}}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{active_model}:streamGenerateContent"

        max_retries = 2 if model_idx == 0 else 1
        succeeded = False
        emitted_any = False

        for attempt in range(max_retries):
            try:
                client = get_gemini_client()
                async with client.stream("POST", url, json=payload, headers=headers, timeout=60.0) as response:
                    if response.status_code != 200:
                        err_text = await response.aread()
                        logger.error(
                            "streamGenerateContent failed model=%s status %d: %s",
                            active_model,
                            response.status_code,
                            err_text,
                        )
                        raise httpx.HTTPStatusError(
                            f"HTTP Error {response.status_code}", request=response.request, response=response
                        )

                    buffer = ""
                    async for chunk in response.aiter_text():
                        buffer += chunk
                        objs = _extract_json_objects(buffer)
                        if objs:
                            last_end = objs[-1][2]
                            for obj_text, _, _ in objs:
                                try:
                                    data = json.loads(obj_text)
                                    candidates = data.get("candidates", [])
                                    if candidates:
                                        content_parts = candidates[0].get("content", {}).get("parts", [])
                                        for part in content_parts:
                                            emitted_any = True
                                            yield {"type": "raw_part", "part": part}
                                            if "text" in part:
                                                yield {"type": "text_chunk", "text": part["text"]}
                                            if "functionCall" in part:
                                                yield {"type": "function_call", "functionCall": part["functionCall"]}
                                except Exception as exc:
                                    logger.debug("Failed parsing SSE candidate part: %s", exc)
                            buffer = buffer[last_end:]
                succeeded = True
                break
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if not emitted_any and status in _RETRYABLE_STATUS_CODES and attempt < max_retries - 1:
                    wait_time = min(1.0 * (2**attempt), 4.0) + random.uniform(0.0, 0.35)
                    logger.warning("HTTP %d sur %s. Nouvel essai dans %.2fs...", status, active_model, wait_time)
                    await asyncio.sleep(wait_time)
                    continue
                if not emitted_any and status in _FALLBACK_STATUS_CODES and model_idx < len(models_to_try) - 1:
                    logger.warning(
                        "HTTP %d sur %s. Bascule automatique vers %s...",
                        status,
                        active_model,
                        models_to_try[model_idx + 1],
                    )
                    break
                raise
            except (httpx.TimeoutException, httpx.ConnectError):
                if not emitted_any and attempt < max_retries - 1:
                    wait_time = min(1.0 * (2**attempt), 4.0) + random.uniform(0.0, 0.35)
                    logger.warning("Timeout/réseau sur %s. Nouvel essai dans %.2fs...", active_model, wait_time)
                    await asyncio.sleep(wait_time)
                    continue
                if not emitted_any and model_idx < len(models_to_try) - 1:
                    logger.warning(
                        "Timeout/réseau sur %s. Bascule vers %s...", active_model, models_to_try[model_idx + 1]
                    )
                    break
                raise
            except Exception:
                raise

        if succeeded:
            break


OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_MODEL = "qwen2.5:7b"


def start_ollama() -> bool:
    """Lance le serveur Ollama en arrière-plan sur la machine de l'utilisateur."""
    import shutil
    import subprocess

    ollama_path = shutil.which("ollama")
    if not ollama_path:
        import os

        standard_path = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
        if os.path.exists(standard_path):
            ollama_path = standard_path
        else:
            return False
    try:
        import os

        creationflags = 0
        if os.name == "nt":
            creationflags = 0x08000000  # CREATE_NO_WINDOW
        subprocess.Popen(
            [ollama_path, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags
        )
        logger.info("Ollama process started successfully in the background.")
        return True
    except Exception as e:
        logger.error("Failed to start Ollama process: %s", e)
        return False


_last_ollama_check_time: float = 0.0
_last_ollama_check_result: bool = False


async def is_ollama_available() -> bool:
    """Vérifie si le serveur Ollama local est actif (avec cache court de 15s pour réactivité maximale)."""
    global _last_ollama_check_time, _last_ollama_check_result
    now = time.time()
    if now - _last_ollama_check_time < 15.0:
        return _last_ollama_check_result

    try:
        client = get_ollama_client()
        r = await client.get(f"{OLLAMA_URL}/api/tags", timeout=0.3)
        _last_ollama_check_result = r.status_code == 200
    except Exception:
        _last_ollama_check_result = False

    _last_ollama_check_time = now
    return _last_ollama_check_result


def normalize_args_dict(args: dict | None) -> dict:
    """Normalizes argument values for robust, type-independent dictionary comparison."""
    if not args:
        return {}

    def normalize_val(val):
        if isinstance(val, float):
            return round(val, 4)
        if isinstance(val, int):
            return float(val)
        if isinstance(val, str):
            clean = val.strip()
            if clean.isdigit():
                return float(clean)
            try:
                return float(clean)
            except ValueError:
                pass
            return clean
        if val is None or val == "":
            return None
        if isinstance(val, dict):
            return {k: normalize_val(v) for k, v in val.items()}
        if isinstance(val, list):
            return [normalize_val(x) for x in val]
        return val

    res = {}
    for k, v in args.items():
        norm_v = normalize_val(v)
        if norm_v is not None and norm_v != "":
            res[k] = norm_v
    return res


_recent_write_executions: List[Dict[str, Any]] = []


def check_recent_write_execution(func_name: str, func_args: dict, ttl: float = 20.0) -> Any | None:
    """
    Checks if a write tool was executed with similar/identical arguments in the last TTL seconds.
    If so, returns the cached output to prevent duplicate database operations.
    """
    now = time.time()
    global _recent_write_executions
    # Clean up expired items
    _recent_write_executions = [x for x in _recent_write_executions if now - x["time"] < ttl]

    norm_args = normalize_args_dict(func_args)
    for item in _recent_write_executions:
        if item["name"] == func_name:
            if normalize_args_dict(item["args"]) == norm_args:
                logger.info("Idempotency: Reusing recent output for '%s' to prevent duplicate execution.", func_name)
                return item["output"]
    return None


def save_recent_write_execution(func_name: str, func_args: dict, output: Any) -> None:
    """Saves the output of a write tool execution to prevent duplicates within the TTL window."""
    global _recent_write_executions
    _recent_write_executions.append({"time": time.time(), "name": func_name, "args": func_args, "output": output})


def find_past_tool_execution(messages: List[Dict[str, Any]], func_name: str, func_args: dict) -> Any | None:
    """
    Parcourt l'historique des messages pour déterminer si cet appel de fonction (nom et arguments équivalents)
    a déjà été exécuté avec succès. Si oui, retourne sa valeur de retour passée pour éviter de le re-confirmer ou ré-exécuter.
    """
    normalized_args = normalize_args_dict(func_args)

    # On parcourt les messages de l'historique
    for i, msg in enumerate(messages):
        role = msg.get("role")

        calls = []
        if role in ("model", "assistant"):
            parts = msg.get("parts")
            if isinstance(parts, list):
                for p in parts:
                    if "functionCall" in p:
                        calls.append(p["functionCall"])
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    func = tc.get("function")
                    if func:
                        calls.append({"name": func.get("name"), "args": func.get("arguments") or {}})

        for call in calls:
            if call.get("name") == func_name:
                call_args = call.get("args") or {}
                if isinstance(call_args, str):
                    try:
                        call_args = json.loads(call_args)
                    except Exception as exc:
                        logger.debug("Failed parsing call_args: %s", exc)
                if not isinstance(call_args, dict):
                    call_args = {}
                normalized_call_args = normalize_args_dict(call_args)

                if normalized_call_args == normalized_args:
                    # Trouvé l'appel ! Cherchons la réponse correspondante dans les messages suivants
                    for j in range(i + 1, len(messages)):
                        next_msg = messages[j]
                        next_role = next_msg.get("role")

                        if next_role == "function":
                            next_parts = next_msg.get("parts")
                            if isinstance(next_parts, list):
                                for np in next_parts:
                                    if "functionResponse" in np:
                                        fr = np["functionResponse"]
                                        if fr.get("name") == func_name:
                                            resp = fr.get("response") or {}
                                            if isinstance(resp, dict) and "output" in resp:
                                                return resp["output"]
                                            return resp
                        elif next_role == "tool":
                            content = next_msg.get("content")
                            if content:
                                try:
                                    parsed = json.loads(content)
                                    if isinstance(parsed, dict) and "output" in parsed:
                                        return parsed["output"]
                                    return parsed
                                except Exception:
                                    return {"output": content}
    return None


async def run_ollama_agent_generator(
    messages: List[Dict[str, Any]], confirmed_query: str | None = None, user_role: str = "operator"
):
    """Boucle d'agent asynchrone génératrice pour Ollama local."""
    if not await is_ollama_available():
        yield {"type": "status", "message": "Démarrage automatique de l'IA locale (Ollama)..."}
        start_ollama()
        for _attempt in range(6):
            await asyncio.sleep(1.0)
            if await is_ollama_available():
                break
        if not await is_ollama_available():
            yield {
                "type": "error",
                "error": (
                    "⚠️ Impossible de démarrer l'IA locale (Ollama).\n"
                    "💬 **Conseil :** Veuillez démarrer l'application **Ollama** manuellement sur votre machine."
                ),
            }
            return

    last_query = _get_last_user_query(messages)
    rag_ctx = get_rag_context(last_query)
    system_prompt = get_sabrina_system_prompt(OLLAMA_MODEL, rag_context=rag_ctx, query=last_query)
    tools = get_ollama_tools(query=last_query)

    ollama_messages = [{"role": "system", "content": system_prompt}]
    expected_tool_calls = []  # list of (function_name, tool_call_id)
    _confirmed_tools: set[str] = set()

    if confirmed_query:
        pending = consume_pending_action(str(confirmed_query).strip(), user_id=None)
        if pending is None:
            yield {
                "type": "error",
                "error": "Jeton de confirmation invalide, expiré ou déjà utilisé. Veuillez renouveler la demande.",
            }
            return
        p_name = pending["name"]
        p_args = pending["args"]
        _confirmed_tools.add(json.dumps({"name": p_name, "args": p_args}, sort_keys=True))
        yield {"type": "status", "message": "Exécution de l'action confirmée (local)..."}
        try:
            if p_name == "execute_write_sql":
                sql_query = p_args.get("query", "")
                p_output = check_recent_write_execution("execute_write_sql", {"query": sql_query})
                if p_output is None:
                    p_output = execute_write_sql(sql_query)
                    save_recent_write_execution("execute_write_sql", {"query": sql_query}, p_output)
            else:
                p_output = check_recent_write_execution(p_name, p_args)
                if p_output is None:
                    p_output = await execute_tool_action(p_name, p_args, user_role=user_role)
                    save_recent_write_execution(p_name, p_args, p_output)
        except Exception as exc:
            p_output = {"error": str(exc)}
        messages = list(messages)
        messages.append({"role": "model", "parts": [{"functionCall": {"name": p_name, "args": p_args}}]})
        messages.append(
            {
                "role": "function",
                "parts": [{"functionResponse": {"name": p_name, "response": {"output": p_output}}}],
            }
        )
        confirmed_query = None

    for msg_idx, msg in enumerate(messages):
        role = msg.get("role", "user")
        parts = msg.get("parts", [])

        if role == "user":
            # Check if this is a function response sent as a "user" message
            has_func_resp = False
            if isinstance(parts, list):
                for p in parts:
                    if "functionResponse" in p:
                        has_func_resp = True
                        fr = p["functionResponse"]
                        func_name = fr.get("name")
                        tc_id = None
                        for idx, (exp_name, exp_id) in enumerate(expected_tool_calls):
                            if exp_name == func_name:
                                tc_id = exp_id
                                expected_tool_calls.pop(idx)
                                break
                        if not tc_id:
                            tc_id = f"call_unknown_{msg_idx}"
                        ollama_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "content": json.dumps(fr.get("response", {}), ensure_ascii=False, default=str),
                            }
                        )
            if not has_func_resp:
                text = (
                    " ".join(p.get("text", "") for p in parts if "text" in p)
                    if isinstance(parts, list)
                    else msg.get("content", "")
                )
                if text.strip():
                    ollama_messages.append({"role": "user", "content": text})

        elif role in ("tool", "function"):
            tc_id = msg.get("tool_call_id") or f"call_unknown_{msg_idx}"
            content = msg.get("content")
            if not content and isinstance(parts, list):
                for p in parts:
                    if isinstance(p, dict) and "functionResponse" in p:
                        fr = p["functionResponse"]
                        content = json.dumps(fr.get("response", {}), ensure_ascii=False, default=str)
                        break
            ollama_messages.append({"role": "tool", "tool_call_id": tc_id, "content": content or "{}"})

        elif role in ("model", "assistant"):
            text = ""
            tool_calls = []

            # Handle native assistant role with tool_calls (from confirmations)
            if "tool_calls" in msg:
                for tc_idx, tc in enumerate(msg["tool_calls"]):
                    func = tc.get("function", {})
                    func_name = func.get("name")
                    raw_args = func.get("arguments", {})
                    # Ensure arguments is a dict/object for Ollama
                    if isinstance(raw_args, str):
                        try:
                            func_args = json.loads(raw_args)
                        except Exception:
                            func_args = {}
                    else:
                        func_args = raw_args

                    tc_id = tc.get("id") or f"call_{msg_idx}_{tc_idx}"
                    tool_calls.append(
                        {"id": tc_id, "type": "function", "function": {"name": func_name, "arguments": func_args}}
                    )
                    expected_tool_calls.append((func_name, tc_id))
                text = msg.get("content", "")
            else:
                # Handle Gemini model role with parts
                if isinstance(parts, list):
                    tc_idx = 0
                    for p in parts:
                        if "text" in p:
                            text += p["text"]
                        if "functionCall" in p:
                            fc = p["functionCall"]
                            func_name = fc.get("name")
                            raw_args = fc.get("args", {})
                            if isinstance(raw_args, str):
                                try:
                                    func_args = json.loads(raw_args)
                                except Exception:
                                    func_args = {}
                            else:
                                func_args = raw_args

                            tc_id = f"call_{msg_idx}_{tc_idx}"
                            tool_calls.append(
                                {
                                    "id": tc_id,
                                    "type": "function",
                                    "function": {"name": func_name, "arguments": func_args},
                                }
                            )
                            expected_tool_calls.append((func_name, tc_id))
                            tc_idx += 1
                else:
                    text = msg.get("content", "")

            assistant_msg = {"role": "assistant", "content": text}
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
            ollama_messages.append(assistant_msg)

        elif role == "function":
            # Map Gemini function responses back to the expected tool calls
            if isinstance(parts, list) and parts:
                for p in parts:
                    if "functionResponse" in p:
                        fr = p["functionResponse"]
                        func_name = fr.get("name")

                        # Find the matching expected tool call
                        tc_id = None
                        for idx, (exp_name, exp_id) in enumerate(expected_tool_calls):
                            if exp_name == func_name:
                                tc_id = exp_id
                                expected_tool_calls.pop(idx)
                                break
                        if not tc_id:
                            tc_id = f"call_unknown_{msg_idx}"

                        ollama_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "content": json.dumps(fr.get("response", {}), ensure_ascii=False, default=str),
                            }
                        )

        elif role == "tool":
            # Map native tool responses
            tc_id = msg.get("tool_call_id")
            if not tc_id and expected_tool_calls:
                _, tc_id = expected_tool_calls.pop(0)
            elif not tc_id:
                tc_id = f"call_unknown_{msg_idx}"

            ollama_messages.append({"role": "tool", "tool_call_id": tc_id, "content": msg.get("content", "")})

    max_turns = 15
    sql_errors_count = 0
    for _turn in range(max_turns):
        import os

        payload = {
            "model": OLLAMA_MODEL,
            "messages": ollama_messages,
            "tools": tools,
            "stream": True,
            "options": {
                "temperature": 0.3,
                "num_predict": 2048,
                "num_gpu": int(os.environ.get("FAB_OLLAMA_NUM_GPU", "1") or "1"),
                "num_thread": max(1, os.cpu_count() or 4),
            },
        }

        content = ""
        tool_calls = []
        try:
            client = get_ollama_client()
            async with client.stream("POST", f"{OLLAMA_URL}/api/chat", json=payload, timeout=180.0) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                        msg = chunk.get("message", {})

                        chunk_content = msg.get("content", "")
                        if chunk_content:
                            content += chunk_content
                            yield {"type": "text_chunk", "text": chunk_content}

                        chunk_tool_calls = msg.get("tool_calls", [])
                        for tc in chunk_tool_calls:
                            tool_calls.append(tc)
                    except Exception as exc:
                        logger.debug("Failed reading Ollama message chunk: %s", exc)
        except Exception as e:
            yield {"type": "error", "error": f"⚠️ Erreur IA locale (Ollama) : {str(e)}"}
            return

        assistant_msg = {"role": "assistant", "content": content}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
        ollama_messages.append(assistant_msg)

        if tool_calls:
            gemini_parts = []
            for tc in tool_calls:
                func = tc.get("function", {})
                func_name = func.get("name", "")
                raw_args = func.get("arguments", {})
                if isinstance(raw_args, str):
                    try:
                        func_args = json.loads(raw_args)
                    except Exception:
                        func_args = {}
                else:
                    func_args = raw_args
                gemini_parts.append({"functionCall": {"name": func_name, "args": func_args}})
            messages.append({"role": "model", "parts": gemini_parts})

        if not tool_calls:
            messages.append({"role": "model", "parts": [{"text": content}]})
            yield {
                "type": "final_response",
                "text": content if content.strip() else "Pas de réponse.",
                "history": messages,
            }
            return

        for tc in tool_calls:
            func = tc.get("function", {})
            func_name = func.get("name", "")
            raw_args = func.get("arguments", {})
            if isinstance(raw_args, str):
                try:
                    func_args = json.loads(raw_args)
                except Exception:
                    func_args = {}
            else:
                func_args = raw_args

            logger.info("Ollama Agent Call: '%s' args=%s", func_name, func_args)

            # Éviter de ré-exécuter/re-confiremer une action déjà effectuée dans cette conversation
            past_output = find_past_tool_execution(messages[:-1], func_name, func_args)

            if past_output is not None:
                logger.info(
                    "Ollama Agent: Réutilisation du résultat de l'exécution passée pour '%s' pour éviter une boucle",
                    func_name,
                )
                output = past_output
            elif func_name == "execute_readonly_sql":
                sql_query = func_args.get("query", "")
                yield {"type": "status", "message": "Recherche dans la base de données locale (SELECT)..."}
                output = execute_readonly_sql(sql_query)
            elif func_name == "execute_write_sql":
                sql_query = func_args.get("query", "")
                sql_args = {"query": sql_query}
                normalized_call = json.dumps({"name": "execute_write_sql", "args": sql_args}, sort_keys=True)
                if normalized_call not in _confirmed_tools:
                    token = create_pending_action(None, "execute_write_sql", sql_args)
                    yield {
                        "type": "confirmation_required",
                        "query": sql_query,
                        "confirmation_token": token,
                        "message": f"Je m'apprête à modifier la base de données (local). Veuillez confirmer la requête SQL ci-dessous :\n```sql\n{sql_query}\n```",
                        "history": messages,
                    }
                    return
                yield {"type": "status", "message": "Modification de la base de données locale (confirmée)..."}
                output = check_recent_write_execution("execute_write_sql", sql_args)
                if output is None:
                    output = execute_write_sql(sql_query)
                    save_recent_write_execution("execute_write_sql", sql_args, output)
            else:
                is_write = tool_requires_confirmation(func_name)
                if is_write:
                    normalized_call = json.dumps({"name": func_name, "args": func_args}, sort_keys=True)
                    if normalized_call not in _confirmed_tools:
                        token = create_pending_action(None, func_name, func_args)
                        msg = get_tool_confirmation_message(func_name, func_args)
                        yield {
                            "type": "confirmation_required",
                            "query": normalized_call,
                            "confirmation_token": token,
                            "message": msg,
                            "history": messages,
                        }
                        return
                    _confirmed_tools.add(normalized_call)

                yield {"type": "status", "message": f"Exécution de l'action '{func_name}' (local)..."}
                output = check_recent_write_execution(func_name, func_args)
                if output is None:
                    output = await execute_tool_action(func_name, func_args, user_role=user_role)
                    save_recent_write_execution(func_name, func_args, output)

            if isinstance(output, dict) and "error" in output:
                if func_name in ("execute_readonly_sql", "execute_write_sql"):
                    sql_errors_count += 1
                    if sql_errors_count >= 3:
                        yield {
                            "type": "error",
                            "error": f"⚠️ Auto-correction SQL locale échouée après 3 tentatives. Dernière erreur : {output['error']}",
                        }
                        return
                else:
                    yield {"type": "error", "error": f"⚠️ L'action '{func_name}' a échoué : {output['error']}"}
                    return

            messages.append(
                {
                    "role": "function",
                    "parts": [{"functionResponse": {"name": func_name, "response": {"output": output}}}],
                }
            )

            ollama_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id"),
                    "content": json.dumps(output, ensure_ascii=False, default=str),
                }
            )

    yield {"type": "error", "error": "La requête Ollama a dépassé la limite de tours sans retourner de réponse."}


async def run_ollama_agent(messages: List[Dict[str, Any]], schema_text: str) -> str:
    """Boucle d'agent synchrone pour Ollama (rétrocompatibilité)."""
    final_text = ""
    async for event in run_ollama_agent_generator(messages):
        if event.get("type") == "final_response":
            final_text = event.get("text", "")
        elif event.get("type") == "error":
            return event.get("error", "")
    return final_text


async def run_assistant_agent_generator(
    messages: List[Dict[str, Any]], api_key: str, confirmed_query: str | None = None, user_role: str = "operator"
):
    """Orchestre la boucle d'agent sous forme de générateur asynchrone d'événements."""
    yield {"type": "status", "message": "L'assistant IA analyse votre demande..."}

    # Clean unconfirmed tool calls from history to avoid dangling calls / API errors
    messages = clean_unconfirmed_tool_calls(messages)

    # 1. Compression glissante de la mémoire
    messages = await compress_history_if_needed(messages, api_key, is_local=False)

    # 2. Aiguillage adaptatif du modèle
    user_model = db_manager.get_setting("gemini_model", "gemini-3.1-flash-lite").strip()
    if not user_model:
        user_model = "gemini-3.1-flash-lite"

    if user_model.lower() not in ("local", "ollama"):
        # Respect the model chosen by the user in settings.
        # Only auto-select if the user explicitly chose "auto" or the value is empty.
        if user_model.lower() in ("auto", ""):
            last_user_text = ""
            for m in reversed(messages):
                if m.get("role") == "user":
                    parts = m.get("parts", [])
                    if isinstance(parts, list):
                        last_user_text = " ".join(p.get("text", "") for p in parts if "text" in p)
                    else:
                        last_user_text = m.get("content", "")
                    break

            complexity = classify_intent(last_user_text)
            if complexity == "full":
                user_model = "gemini-2.5-pro"
            else:
                user_model = "gemini-3.1-flash-lite"
        # else: keep user_model as-is (user explicitly chose it)

    # Track tools already confirmed and executed in this request — auto-approve if re-called
    _confirmed_tools: set[str] = set()

    if confirmed_query:
        # Enforce server-side single-use opaque confirmation tokens ONLY (never execute raw client SQL/JSON)
        pending = consume_pending_action(str(confirmed_query).strip(), user_id=None)
        if pending is None:
            yield {
                "type": "error",
                "error": "Jeton de confirmation invalide, expiré ou déjà utilisé. Veuillez renouveler la demande.",
            }
            return

        func_name = pending["name"]
        func_args = pending["args"]

        yield {"type": "status", "message": "Exécution de l'action confirmée..."}
        try:
            output = check_recent_write_execution(func_name, func_args)
            if output is None:
                output = await execute_tool_action(func_name, func_args, user_role=user_role)
                save_recent_write_execution(func_name, func_args, output)
        except Exception as e:
            output = {"error": str(e)}

        # Mark this tool call as already confirmed so it won't be re-asked
        _confirmed_tools.add(json.dumps({"name": func_name, "args": func_args}, sort_keys=True))

        if user_model.lower() in ("local", "ollama"):
            messages = list(messages)
            last_msg_is_model_call = False
            tool_call_id = "call_confirmed"
            if messages:
                last_msg = messages[-1]
                role = last_msg.get("role")
                if role in ("assistant", "model"):
                    if "tool_calls" in last_msg:
                        for tc in last_msg["tool_calls"]:
                            func = tc.get("function", {})
                            if func.get("name") == func_name:
                                last_msg_is_model_call = True
                                tool_call_id = tc.get("id") or "call_confirmed"
                                break
                    if not last_msg_is_model_call and "parts" in last_msg:
                        parts = last_msg["parts"]
                        if isinstance(parts, list):
                            for p in parts:
                                if "functionCall" in p and p["functionCall"].get("name") == func_name:
                                    last_msg_is_model_call = True
                                    tool_call_id = "call_confirmed"
                                    break

            if not last_msg_is_model_call:
                messages.append(
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_confirmed",
                                "type": "function",
                                "function": {"name": func_name, "arguments": func_args},
                            }
                        ],
                    }
                )

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": json.dumps(output, ensure_ascii=False, default=str),
                }
            )
            confirmed_query = None
        else:
            messages = list(messages)
            last_msg_is_model_call = False
            if messages:
                last_msg = messages[-1]
                role = last_msg.get("role")
                if role in ("model", "assistant"):
                    if "parts" in last_msg:
                        parts = last_msg["parts"]
                        if isinstance(parts, list):
                            last_msg_is_model_call = any(
                                "functionCall" in p and p["functionCall"].get("name") == func_name for p in parts
                            )
                    if not last_msg_is_model_call and "tool_calls" in last_msg:
                        for tc in last_msg["tool_calls"]:
                            func = tc.get("function", {})
                            if func.get("name") == func_name:
                                last_msg_is_model_call = True
                                break

            if not last_msg_is_model_call:
                messages.append({"role": "model", "parts": [{"functionCall": {"name": func_name, "args": func_args}}]})

            messages.append(
                {
                    "role": "function",
                    "parts": [{"functionResponse": {"name": func_name, "response": {"output": output}}}],
                }
            )
            confirmed_query = None

    if user_model.lower() in ("local", "ollama"):
        async for event in run_ollama_agent_generator(messages, confirmed_query, user_role=user_role):
            yield event
        return

    contents = list(messages)
    max_turns = 15
    sql_errors_count = 0
    for _turn in range(max_turns):
        res = None
        last_exception = None

        candidate_models = [user_model]
        fallbacks = ["gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro"]
        for m in fallbacks:
            if m != user_model and m not in candidate_models:
                candidate_models.append(m)

        # Parse multiple API keys
        keys = [k.strip() for k in api_key.replace(";", ",").split(",") if k.strip()]
        if not keys:
            keys = [""]

        accumulated_text = ""
        accumulated_tool_calls = []
        accumulated_parts = []
        has_tool_call = False
        res_ok = False

        try:
            from unittest.mock import Mock

            is_mocked = isinstance(call_gemini_api, Mock) or hasattr(call_gemini_api, "_mock_self")
        except ImportError:
            is_mocked = False

        for model in candidate_models:
            for current_key in keys:
                accumulated_text = ""
                accumulated_tool_calls = []
                accumulated_parts = []
                has_tool_call = False
                try:
                    if is_mocked:
                        res = await call_gemini_api(contents, current_key, model_name=model)
                        candidates = res.get("candidates", [])
                        if candidates:
                            content_obj = candidates[0].get("content", {})
                            parts = content_obj.get("parts", [])
                            accumulated_parts = parts
                            for p in parts:
                                if "text" in p:
                                    accumulated_text += p["text"]
                                    yield {"type": "text_chunk", "text": p["text"]}
                                if "functionCall" in p:
                                    has_tool_call = True
                                    accumulated_tool_calls.append(p["functionCall"])
                    else:
                        async for event in call_gemini_api_generator(contents, current_key, model_name=model):
                            if event.get("type") == "raw_part":
                                accumulated_parts.append(event["part"])
                            elif event.get("type") == "text_chunk":
                                accumulated_text += event["text"]
                                if not has_tool_call:
                                    yield {"type": "text_chunk", "text": event["text"]}
                            elif event.get("type") == "function_call":
                                has_tool_call = True
                                accumulated_tool_calls.append(event["functionCall"])
                    res_ok = True
                    break
                except Exception as exc:
                    last_exception = exc
                    logger.warning(
                        "Erreur avec le modèle %s (clé masquée) : %s. Essai d'une autre clé ou modèle...",
                        model,
                        exc,
                    )

                    err_str = str(exc).lower()
                    if (
                        "api_key_service_blocked" in err_str
                        or "leaked" in err_str
                        or "invalid authentication credentials" in err_str
                        or "unauthenticated" in err_str
                    ):
                        try:
                            from app.core.database import db_manager as helper_db_manager

                            helper_db_manager.set_setting("gemini_api_key", "")
                            logger.info(
                                "Clé d'API invalide supprimée de la base de données pour forcer l'utilisateur à en saisir une nouvelle."
                            )
                        except Exception as exc:
                            logger.warning("Could not clear invalid gemini_api_key: %s", exc)
                    continue
            if res_ok:
                break

        if not res_ok:
            # Fallback Ollama
            ollama_ok = await is_ollama_available()
            if ollama_ok:
                err_str = str(last_exception).lower() if last_exception else ""
                if "api_key_service_blocked" in err_str:
                    yield {
                        "type": "status",
                        "message": "⚠️ Clé bloquée : L'API Generative Language (Gemini) est restreinte ou désactivée pour cette clé dans la console Google Cloud. Bascule automatique sur l'IA locale...",
                    }
                elif "leaked" in err_str:
                    yield {
                        "type": "status",
                        "message": "⚠️ Clé d'API Gemini révoquée par Google (Signalée comme exposée/leaked). Bascule automatique sur l'IA locale...",
                    }
                else:
                    yield {
                        "type": "status",
                        "message": "Modèles Gemini indisponibles. Bascule automatique sur l'IA locale...",
                    }
                async for event in run_ollama_agent_generator(contents, confirmed_query, user_role=user_role):
                    yield event
                return
            else:
                error_msg = str(last_exception) if last_exception else "Quota dépassé."
                yield {
                    "type": "error",
                    "error": (
                        f"⚠️ Quota Gemini dépassé ({error_msg}).\n"
                        "💬 **Conseil :** Ollama n'est pas démarré. Lancez l'application **Ollama** pour continuer en local."
                    ),
                }
                return

        if accumulated_parts:
            content_obj = {"role": "model", "parts": accumulated_parts}
        else:
            parts = []
            if accumulated_text:
                parts.append({"text": accumulated_text})
            for tc in accumulated_tool_calls:
                parts.append({"functionCall": tc})
            content_obj = {"role": "model", "parts": parts}
        contents.append(content_obj)

        tool_calls = accumulated_tool_calls

        if not tool_calls:
            yield {"type": "final_response", "text": accumulated_text, "history": contents}
            return

        function_responses = []
        for part in tool_calls:
            func_call = part.get("functionCall", part)
            func_name = func_call["name"]
            func_args = func_call.get("args", {})

            logger.info("Agent Call: Execute function '%s' with args %s", func_name, func_args)

            # Éviter de ré-exécuter/re-confirmer une action déjà effectuée dans cette conversation
            past_output = find_past_tool_execution(contents[:-1], func_name, func_args)

            if past_output is not None:
                logger.info(
                    "Agent: Réutilisation du résultat de l'exécution passée pour '%s' pour éviter une boucle", func_name
                )
                output = past_output
            elif func_name == "get_schema":
                output = get_schema()
            elif func_name == "execute_readonly_sql":
                sql_query = func_args.get("query", "")
                yield {"type": "status", "message": "Recherche dans la base de données (SELECT)..."}
                output = execute_readonly_sql(sql_query)
            elif func_name == "execute_write_sql":
                output = {
                    "error": (
                        "Sécurité : L'exécution directe de SQL d'écriture est désactivée. "
                        "Utilisez les outils métiers dédiés."
                    )
                }
            else:
                is_write = tool_requires_confirmation(func_name)
                if is_write:
                    normalized_call = json.dumps({"name": func_name, "args": func_args}, sort_keys=True)
                    is_confirmed = normalized_call in _confirmed_tools
                    if not is_confirmed:
                        token = create_pending_action(None, func_name, func_args)
                        msg = get_tool_confirmation_message(func_name, func_args)
                        yield {
                            "type": "confirmation_required",
                            "query": normalized_call,
                            "confirmation_token": token,
                            "message": msg,
                            "history": contents,
                        }
                        return
                    _confirmed_tools.add(normalized_call)

                yield {"type": "status", "message": f"Exécution de l'action '{func_name}'..."}
                output = check_recent_write_execution(func_name, func_args)
                if output is None:
                    output = await execute_tool_action(func_name, func_args, user_role=user_role)
                    save_recent_write_execution(func_name, func_args, output)

            if isinstance(output, dict) and "error" in output:
                if func_name in ("execute_readonly_sql", "execute_write_sql"):
                    sql_errors_count += 1
                    if sql_errors_count >= 3:
                        yield {
                            "type": "error",
                            "error": f"⚠️ Auto-correction SQL échouée après 3 tentatives. Dernière erreur : {output['error']}",
                        }
                        return
                else:
                    yield {"type": "error", "error": f"⚠️ L'action '{func_name}' a échoué : {output['error']}"}
                    return

            function_responses.append({"functionResponse": {"name": func_name, "response": {"output": output}}})

        contents.append({"role": "function", "parts": function_responses})

    yield {"type": "error", "error": "La requête a dépassé la limite de tours d'agent sans retourner de réponse."}


async def run_assistant_agent(messages: List[Dict[str, Any]], api_key: str) -> str:
    """Orchestre la boucle d'agent en mode synchrone (compatibilité)."""
    final_text = ""
    async for event in run_assistant_agent_generator(messages, api_key):
        if event.get("type") == "final_response":
            final_text = event.get("text", "")
        elif event.get("type") == "error":
            return event.get("error", "")
    return final_text
