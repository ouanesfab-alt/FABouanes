from __future__ import annotations

import json
import logging
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List

from pypdf import PdfReader

from app.core.runtime_paths import paths
from app.modules.admin.manual_web import SPECIFIC_CHAPTER_DATA

_logger = logging.getLogger("fabouanes.rag")
INDEX_FILE = paths.pdf_reader_dir / "index_rag.json"


def normalize_text(text: str) -> str:
    """Normalize text for simple keyword matching: lowercase, strip accents, remove non-alphanumeric."""
    text = text.lower()
    # Normalize accents
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    # Only keep letters, digits, and spaces
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


# Domain synonyms mapping for intelligent search matching
SYNONYM_MAP: dict[str, list[str]] = {
    "facture": ["vente", "operation", "bon", "facturation", "client", "document"],
    "vente": ["facture", "operation", "credit", "cash", "client", "recette", "revenu", "bl", "sel3a"],
    "client": ["contact", "creance", "compte", "clientele", "debiteur", "solde", "credit"],
    "fournisseur": ["achat", "contact", "dette", "approvisionnement", "crediteur", "chari"],
    "stock": ["produit", "matiere", "inventaire", "catalogue", "entrepot", "seuil", "sel3a", "chkara"],
    "produit": ["stock", "article", "catalogue", "marchandise", "prix", "sel3a", "aliment", "chkara"],
    "recette": ["production", "composition", "formule", "batch", "dosage", "formulation"],
    "production": ["recette", "fabrique", "transformation", "batch", "ordre", "dosage", "lot"],
    "depense": ["charge", "frais", "caisse", "sortie", "paiement"],
    "rapport": ["statistique", "bilan", "kpi", "chiffre", "synthese", "scf"],
    "dette": ["fournisseur", "impaye", "passif", "reglement", "credit"],
    "creance": ["client", "debiteur", "impaye", "recouvrement", "solde", "credit"],
    "caisse": ["encaisse", "especes", "banque", "fond", "paiement", "liquide"],
    "credit": ["solde", "creance", "client", "debiteur", "dette", "impaye", "versement"],
    "kredit": ["credit", "solde", "creance", "client", "dette"],
    "sel3a": ["produit", "stock", "marchandise", "article", "matiere"],
    "chkara": ["sac", "unite", "quantite", "stock", "produit"],
    "sac": ["chkara", "unite", "quantite", "stock", "produit"],
    "qtl": ["quintal", "unite", "quantite", "stock", "matiere"],
    "quintal": ["qtl", "unite", "quantite", "stock", "matiere"],
    "tonne": ["unite", "quantite", "stock", "matiere", "approvisionnement"],
    "mais": ["matiere", "stock", "approvisionnement", "achat"],
    "soja": ["tourteau", "matiere", "stock", "approvisionnement", "achat"],
    "bl": ["bon", "facture", "vente", "document", "livraison"],
    "bon": ["bl", "facture", "vente", "document", "livraison", "operation"],
}


def search_manual(query: str, limit: int = 3) -> List[Dict[str, Any]]:
    """Search SPECIFIC_CHAPTER_DATA for chapters matching query terms and synonyms with BM25 term weighting."""
    query_norm = normalize_text(query)
    base_words = [w for w in query_norm.split() if len(w) > 2]
    if not base_words:
        return []

    # Expand words with domain synonyms
    query_words = set(base_words)
    for word in base_words:
        if word in SYNONYM_MAP:
            query_words.update(SYNONYM_MAP[word])

    scored_chapters = []
    for key, data in SPECIFIC_CHAPTER_DATA.items():
        score = 0.0
        search_blob = []
        search_blob.append(data.get("fr_title", ""))
        search_blob.append(data.get("ar_title", ""))
        search_blob.extend(data.get("fr_usage", []))
        search_blob.extend(data.get("ar_usage", []))
        search_blob.append(data.get("fr_example", ""))
        search_blob.append(data.get("ar_example", ""))

        blob_norm = normalize_text(" ".join(search_blob))
        title_norm = normalize_text(data.get("fr_title", "") + " " + data.get("ar_title", ""))

        for word in query_words:
            if word in blob_norm:
                # Direct word matches carry higher weight than synonym matches
                weight = 3.0 if word in base_words else 1.5
                score += weight
                if word in title_norm:
                    score += weight * 2.0

        if score > 0:
            scored_chapters.append((score, key, data))

    scored_chapters.sort(key=lambda x: x[0], reverse=True)

    results = []
    for _score, key, data in scored_chapters[:limit]:
        results.append(
            {
                "chapter_id": key,
                "fr_title": data.get("fr_title"),
                "ar_title": data.get("ar_title"),
                "fr_usage": data.get("fr_usage", []),
                "ar_usage": data.get("ar_usage", []),
                "fr_example": data.get("fr_example"),
                "ar_example": data.get("ar_example"),
            }
        )
    return results


async def search_vector_manual(query: str, api_key: str, limit: int = 2) -> List[Dict[str, Any]]:
    """Recherche vectorielle sémantique dans les chapitres du manuel utilisateur indexés."""
    emb = await get_embedding(query, api_key)
    if not emb:
        return []

    from app.core.async_db import query_sql_async

    has_vector = False
    try:
        rows_ext = await query_sql_async("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        has_vector = bool(rows_ext)
    except Exception as exc:
        _logger.debug("pg_extension vector check failed: %s", exc)

    results = []
    if has_vector:
        emb_str = f"[{','.join(str(x) for x in emb)}]"
        rows = await query_sql_async(
            """SELECT item_id, 1 - (embedding <=> CAST(:emb AS vector)) AS score
               FROM catalog_embeddings
               WHERE item_kind = 'manual'
               ORDER BY embedding <=> CAST(:emb AS vector) ASC
               LIMIT :limit""",
            {"emb": emb_str, "limit": limit},
        )
        if rows:
            for r in rows:
                try:
                    m_id = r["item_id"]
                except (TypeError, KeyError):
                    m_id = r[0]
                major = m_id // 100
                minor = m_id % 100
                key = f"{major}-{minor}"
                data = SPECIFIC_CHAPTER_DATA.get(key)
                if data:
                    results.append(
                        {
                            "chapter_id": key,
                            "fr_title": data.get("fr_title"),
                            "ar_title": data.get("ar_title"),
                            "fr_usage": data.get("fr_usage", []),
                            "ar_usage": data.get("ar_usage", []),
                            "fr_example": data.get("fr_example"),
                            "ar_example": data.get("ar_example"),
                        }
                    )
    return results


def get_pdf_text_chunks(pdf_path: Path) -> List[Dict[str, Any]]:
    """Extract text from a PDF file and return chunks with page numbers."""
    chunks = []
    try:
        reader = PdfReader(str(pdf_path))
        for page_idx, page in enumerate(reader.pages):
            text = page.extract_text()
            if not text:
                continue
            # Split text by paragraphs or lines to avoid huge chunks
            paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
            for p_idx, para in enumerate(paragraphs):
                if len(para) < 20:
                    continue
                chunks.append({"text": para, "page": page_idx + 1, "para_idx": p_idx})
    except Exception as exc:
        _logger.warning("Failed extracting PDF text from %s: %s", pdf_path, exc)
    return chunks


def update_pdf_index() -> Dict[str, Any]:
    """Sync the index_rag.json file with the actual PDFs present in the pdf_reader directory."""
    paths.pdf_reader_dir.mkdir(parents=True, exist_ok=True)

    index_data = {}
    if INDEX_FILE.exists():
        try:
            with INDEX_FILE.open("r", encoding="utf-8") as f:
                index_data = json.load(f)
        except Exception as exc:
            _logger.warning("Failed reading index file %s: %s", INDEX_FILE, exc)
            index_data = {}

    pdf_files = list(paths.pdf_reader_dir.glob("*.pdf"))
    pdf_names = {f.name for f in pdf_files}

    # Remove deleted PDFs from index
    keys_to_delete = [k for k in index_data if k not in pdf_names]
    for k in keys_to_delete:
        del index_data[k]

    # Index new or modified PDFs
    updated = False
    for pdf_path in pdf_files:
        try:
            mtime = os.path.getmtime(pdf_path)
        except Exception:
            mtime = 0.0

        if pdf_path.name not in index_data or index_data[pdf_path.name].get("mtime") != mtime:
            chunks = get_pdf_text_chunks(pdf_path)
            index_data[pdf_path.name] = {"mtime": mtime, "chunks": chunks}
            updated = True

    if updated or keys_to_delete:
        try:
            with INDEX_FILE.open("w", encoding="utf-8") as f:
                json.dump(index_data, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            _logger.warning("Failed writing index file %s: %s", INDEX_FILE, exc)

    return index_data


def search_user_documents(query: str, limit: int = 3) -> List[Dict[str, Any]]:
    """Search through indexed user documents (PDFs) and return top matches."""
    query_norm = normalize_text(query)
    query_words = [w for w in query_norm.split() if len(w) > 2]
    if not query_words:
        return []

    index_data = update_pdf_index()
    scored_chunks = []

    for doc_name, doc_info in index_data.items():
        chunks = doc_info.get("chunks", [])
        for chunk in chunks:
            text = chunk.get("text", "")
            text_norm = normalize_text(text)
            score = 0
            for word in query_words:
                if word in text_norm:
                    score += 1
            if score > 0:
                scored_chunks.append({"score": score, "doc_name": doc_name, "page": chunk.get("page", 1), "text": text})

    scored_chunks.sort(key=lambda x: x["score"], reverse=True)
    return scored_chunks[:limit]


_embedding_cache: dict[str, tuple[float, List[float]]] = {}
CACHE_EXPIRY = 900.0  # 15 minutes


async def get_embedding(text: str, api_key: str) -> List[float] | None:
    """Fetch text embedding from Gemini API with fallback models, caching, and clean error handling."""
    if not api_key:
        return None

    now = time.time()
    expired_keys = [k for k, v in _embedding_cache.items() if now - v[0] > CACHE_EXPIRY]
    for k in expired_keys:
        _embedding_cache.pop(k, None)

    cached = _embedding_cache.get(text)
    if cached:
        return cached[1]

    import logging

    import httpx

    logger = logging.getLogger("fabouanes.rag")

    models_to_try = ["text-embedding-004", "embedding-001"]

    for model_name in models_to_try:
        base_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:embedContent"
        headers = {"Content-Type": "application/json"}
        url = base_url
        if api_key.startswith("AIzaSy") or api_key.startswith("AQ"):
            headers["x-goog-api-key"] = api_key
        else:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {"model": f"models/{model_name}", "content": {"parts": [{"text": text}]}}

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=headers)
                if res.status_code == 404:
                    continue
                res.raise_for_status()
                data = res.json()
                vals = data.get("embedding", {}).get("values")
                if vals:
                    _embedding_cache[text] = (time.time(), vals)
                    return vals
        except httpx.HTTPStatusError as err:
            if err.response.status_code == 404:
                continue
            logger.debug("Gemini embedding model %s returned HTTP error: %s", model_name, err)
        except Exception as exc:
            logger.debug("Gemini embedding request failed: %s", exc)

    return None


async def search_vector_catalog(query: str, api_key: str, limit: int = 5) -> List[Dict[str, Any]]:
    if not api_key:
        return []

    from app.core.async_db import query_sql_async

    has_vector = False
    try:
        rows_ext = await query_sql_async("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        has_vector = bool(rows_ext)
    except Exception as exc:
        _logger.debug("pg_extension vector check failed: %s", exc)

    emb = await get_embedding(query, api_key)
    if not emb or len(emb) not in (768, 1536):
        if emb:
            _logger.warning("Unsupported embedding dimension %d for catalog search (expected 768 or 1536)", len(emb))
        return []

    results = []
    if has_vector:
        emb_str = f"[{','.join(str(x) for x in emb)}]"
        try:
            rows = await query_sql_async(
                """
                SELECT item_kind, item_id, text_content, (embedding <=> CAST(:emb AS vector)) AS distance
                FROM catalog_embeddings
                WHERE item_kind IN ('finished', 'raw') AND embedding IS NOT NULL
                ORDER BY distance ASC
                LIMIT :limit
                """,
                {"emb": emb_str, "limit": limit},
            )
        except Exception as exc:
            _logger.warning("Vector search failed (embedding dim=%d): %s", len(emb), exc)
            return []
        for r in rows or []:
            score = 1.0 - float(r["distance"] or 0)
            # Enforce similarity threshold of 0.5
            if score >= 0.5:
                results.append({"kind": r["item_kind"], "id": r["item_id"], "text": r["text_content"], "score": score})
    else:
        rows = await query_sql_async(
            "SELECT item_kind, item_id, text_content, embedding FROM catalog_embeddings "
            "WHERE item_kind IN ('finished', 'raw') AND embedding IS NOT NULL"
        )
        scored = []
        for r in rows or []:
            try:
                item_emb = json.loads(r["embedding"])
                if len(item_emb) == len(emb):
                    import math

                    dot = sum(x * y for x, y in zip(emb, item_emb, strict=True))
                    norm1 = math.sqrt(sum(x * x for x in emb))
                    norm2 = math.sqrt(sum(y * y for y in item_emb))
                    sim = dot / (norm1 * norm2) if norm1 and norm2 else 0
                    # Enforce similarity threshold of 0.5
                    if sim >= 0.5:
                        scored.append((sim, r))
            except Exception as exc:
                _logger.debug("Failed parsing catalog embedding: %s", exc)
        scored.sort(key=lambda x: x[0], reverse=True)
        for sim, r in scored[:limit]:
            results.append({"kind": r["item_kind"], "id": r["item_id"], "text": r["text_content"], "score": sim})

    return results


def search_user_notes(query: str, limit: int = 3) -> List[Dict[str, Any]]:
    """Fast local search across user notes stored in app_data/notes (zero external API call)."""
    query_norm = normalize_text(query)
    words = [w for w in query_norm.split() if len(w) > 2]
    if not words:
        return []
    try:
        from app.utils.tool_pages import list_user_notes

        notes = list_user_notes()
    except Exception as exc:
        _logger.debug("search_user_notes skipped: %s", exc)
        return []

    scored: list[tuple[int, Dict[str, Any]]] = []
    for n in notes[:50]:
        title = str(n.get("title") or "")
        content = str(n.get("content") or "")
        event_date = str(n.get("date") or "")
        event_time = str(n.get("time") or "")
        category = str(n.get("category") or "")
        blob = normalize_text(f"{title} {content} {event_date} {category}")
        title_norm = normalize_text(title)
        score = sum(3 if w in title_norm else 1 for w in words if w in blob)
        if score > 0:
            scored.append((score, {"id": n.get("id", ""), "title": title, "content": content[:320], "date": event_date, "time": event_time, "category": category}))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


def search_saved_recipes(query: str, limit: int = 2) -> List[Dict[str, Any]]:
    """Fast local search across saved production recipes (zero external API call)."""
    query_norm = normalize_text(query)
    words = [w for w in query_norm.split() if len(w) > 2]
    if not words:
        return []
    try:
        from app.core.database import query_db

        rows = query_db("SELECT id, name, notes FROM saved_recipes ORDER BY id DESC LIMIT 40")
    except Exception as exc:
        _logger.debug("search_saved_recipes skipped: %s", exc)
        return []

    scored: list[tuple[int, Dict[str, Any]]] = []
    for r in rows:
        name = str(r["name"] or "")
        notes = str(r["notes"] or "")
        blob = normalize_text(f"{name} {notes}")
        score = sum(3 if w in normalize_text(name) else 1 for w in words if w in blob)
        if score > 0:
            scored.append((score, {"id": r["id"], "name": name, "notes": notes[:200]}))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


_PURE_GREETINGS: frozenset[str] = frozenset(
    {
        "bonjour",
        "bonsoir",
        "salut",
        "hello",
        "hi",
        "hey",
        "salam",
        "cc",
        "coucou",
        "merci",
        "merci beaucoup",
        "ok",
        "okay",
        "daccord",
        "parfait",
        "super",
    }
)


def get_rag_context(query: str) -> str:
    """Agrège le contexte RAG (manuel, catalogue vectoriel, PDF, notes, recettes) sans appel réseau sur requêtes générales."""
    if not query or not query.strip():
        return ""

    norm_q = normalize_text(query)
    if norm_q in _PURE_GREETINGS:
        return ""

    from app.modules.assistant.intent import classify_intent, detect_query_domains

    domains = detect_query_domains(query)
    use_vector_api = bool(domains) or classify_intent(query) == "full"

    manual_matches = []
    catalog_matches = []
    doc_matches = search_user_documents(query, limit=3)
    note_matches = search_user_notes(query, limit=3) if ("notes" in domains or len(query.split()) >= 3) else []
    recipe_matches = search_saved_recipes(query, limit=2) if ("production" in domains or "stock" in domains) else []

    if use_vector_api:
        try:
            from app.modules.assistant.schema_context import get_gemini_api_key

            api_key = get_gemini_api_key()
            if api_key:
                import asyncio
                from concurrent.futures import ThreadPoolExecutor

                async def _fetch_vectors():
                    return await asyncio.gather(
                        search_vector_manual(query, api_key, limit=2),
                        search_vector_catalog(query, api_key, limit=3),
                        return_exceptions=True,
                    )

                def _run_once():
                    loop = asyncio.new_event_loop()
                    try:
                        return loop.run_until_complete(_fetch_vectors())
                    finally:
                        loop.close()

                with ThreadPoolExecutor(max_workers=1) as executor:
                    res_m, res_c = executor.submit(_run_once).result(timeout=10.0)
                    if isinstance(res_m, list):
                        manual_matches = res_m
                    if isinstance(res_c, list):
                        catalog_matches = res_c
        except Exception as e:
            import logging

            logging.getLogger("fabouanes.rag").debug("Semantic RAG search failed: %s", e)

    # Fallback to BM25 if vector search returned nothing or was disabled
    if not manual_matches:
        manual_matches = search_manual(query, limit=2)

    if not manual_matches and not doc_matches and not catalog_matches and not note_matches and not recipe_matches:
        return ""

    context_lines = []

    if catalog_matches:
        context_lines.append("\n=== CONTEXTE CATALOGUE PRODUITS (RAG VECTORIEL SEMANTIQUE) ===")
        context_lines.append("Voici les articles du catalogue sémantiquement proches de la demande :")
        for c in catalog_matches:
            kind_str = "Produit Fini" if c["kind"] == "finished" else "Matière Première"
            context_lines.append(f"- [{kind_str} ID={c['id']}] {c['text']} (similarité: {c['score']:.2f})")
        context_lines.append("================================================================\n")

    if note_matches:
        context_lines.append("\n=== AGENDA UTILISATEUR PERTINENT ===")
        for n in note_matches:
            when = f" [{n.get('date', '')}{' ' + n['time'] if n.get('time') else ''}]" if n.get("date") else ""
            context_lines.append(f"- [Agenda #{n['id']}]{when} {n['title']}: {n['content']}")
        context_lines.append("=============================================\n")

    if recipe_matches:
        context_lines.append("\n=== RECETTES DE PRODUCTION PERTINENTES ===")
        for rc in recipe_matches:
            note_txt = f" — {rc['notes']}" if rc["notes"] else ""
            context_lines.append(f"- [Recette #{rc['id']}] {rc['name']}{note_txt}")
        context_lines.append("==========================================\n")

    if manual_matches:
        context_lines.append("\n=== CONTEXTE MANUEL UTILISATEUR ERP (RAG) ===")
        context_lines.append(
            "Voici les sections pertinentes du manuel d'utilisation de l'ERP pour guider votre réponse :"
        )
        for m in manual_matches:
            context_lines.append(f"\nSection {m['chapter_id']}: {m['fr_title']} / {m['ar_title']}")
            context_lines.append("Instructions d'utilisation (Français) :")
            for step in m["fr_usage"]:
                context_lines.append(f"- {step}")
            if m["fr_example"]:
                context_lines.append(f"Exemple : {m['fr_example']}")

            context_lines.append("Instructions d'utilisation (Arabe) :")
            for step in m["ar_usage"]:
                context_lines.append(f"- {step}")
            if m["ar_example"]:
                context_lines.append(f"Exemple : {m['ar_example']}")
        context_lines.append("=============================================\n")

    if doc_matches:
        context_lines.append("\n=== CONTEXTE DOCUMENTS UTILISATEURS IMPORTÉS (RAG) ===")
        context_lines.append("Voici les passages pertinents extraits des documents PDF importés par l'utilisateur :")
        for d in doc_matches:
            context_lines.append(f"\nDocument : {d['doc_name']} (Page {d['page']})")
            context_lines.append(f"Extrait : {d['text']}")
        context_lines.append("======================================================\n")

    return "\n".join(context_lines)
