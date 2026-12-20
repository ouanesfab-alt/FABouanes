"""
llm_client.py — Managed async HTTP clients for multi-provider AI Agent (Gemini, OpenAI-compatible, Ollama).
"""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger("fabouanes.assistant.llm_client")

_gemini_client: httpx.AsyncClient | None = None
_openai_client: httpx.AsyncClient | None = None
_ollama_client: httpx.AsyncClient | None = None


def get_gemini_client() -> httpx.AsyncClient:
    global _gemini_client
    if _gemini_client is None:
        _gemini_client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _gemini_client


def get_openai_client() -> httpx.AsyncClient:
    global _openai_client
    if _openai_client is None:
        _openai_client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _openai_client


def get_ollama_client() -> httpx.AsyncClient:
    global _ollama_client
    if _ollama_client is None:
        _ollama_client = httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0), trust_env=False)
    return _ollama_client


def gemini_auth_headers(api_key: str) -> dict[str, str]:
    """Return HTTP auth headers for Google Gemini without exposing the key in URLs."""
    key = (api_key or "").strip()
    headers = {"Content-Type": "application/json"}
    if key.startswith("AIzaSy") or key.startswith("AQ"):
        headers["x-goog-api-key"] = key
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


async def close_http_clients() -> None:
    """Ferme proprement les clients HTTP globaux lors du shutdown."""
    global _gemini_client, _openai_client, _ollama_client
    for name, client in [("gemini", _gemini_client), ("openai", _openai_client), ("ollama", _ollama_client)]:
        if client is not None:
            try:
                await client.aclose()
                logger.info("Client HTTP %s fermé.", name)
            except Exception as e:
                logger.warning("Erreur lors de la fermeture du client HTTP %s: %s", name, e)
    _gemini_client = None
    _openai_client = None
    _ollama_client = None
