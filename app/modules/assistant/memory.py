import asyncio
import concurrent.futures
import logging
from typing import Any, Dict

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.uow import unit_of_work

logger = logging.getLogger("fabouanes.assistant.memory")


def _run_async(coro: Any) -> Any:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and loop.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


def remember(content: str, category: str = "general", source: str = "user_explicit") -> Dict[str, Any]:
    """Stocke un nouveau souvenir dans la mémoire persistante de l'assistant IA."""
    return _run_async(async_remember(content, category, source))


async def async_remember(
    content: str, category: str = "general", source: str = "user_explicit", db: AsyncSession | None = None
) -> Dict[str, Any]:
    """Version asynchrone native de remember utilisant unit_of_work."""
    try:
        content = content.strip()
        if not content:
            return {"error": "Contenu vide — impossible de mémoriser."}

        async with unit_of_work(db, auto_commit=True) as session:
            check_stmt = text(
                "SELECT id FROM sabrina_memory WHERE content = :content "
                "AND (expires_at IS NULL OR expires_at > NOW()) LIMIT 1"
            )
            res = await session.execute(check_stmt, {"content": content})
            existing_id = res.scalar_one_or_none()
            if existing_id is not None:
                return {
                    "status": "already_known",
                    "message": f"Je connais déjà cette information (mémoire #{existing_id}).",
                }

            ins_stmt = text(
                """INSERT INTO sabrina_memory (content, category, source)
                   VALUES (:content, :category, :source) RETURNING id"""
            )
            res_ins = await session.execute(ins_stmt, {"content": content, "category": category, "source": source})
            mem_id = res_ins.scalar()
            logger.info("Assistant memory created: id=%s category=%s source=%s", mem_id, category, source)
            return {
                "success": True,
                "memory_id": mem_id,
                "message": f"Mémorisé avec succès (mémoire #{mem_id}, catégorie: {category}).",
            }
    except Exception as e:
        logger.error("Error saving memory: %s", e, exc_info=True)
        return {"error": f"Erreur lors de la mémorisation : {str(e)}"}


def recall(query: str, limit: int = 10) -> Dict[str, Any]:
    """Recherche dans la mémoire de l'assistant IA par full-text search ou LIKE."""
    return _run_async(async_recall(query, limit))


async def async_recall(query: str, limit: int = 10, db: AsyncSession | None = None) -> Dict[str, Any]:
    """Version asynchrone native de recall utilisant unit_of_work."""
    try:
        query = query.strip()
        async with unit_of_work(db) as session:
            if not query:
                stmt = text(
                    """SELECT id, category, content, source, relevance_score, created_at
                       FROM sabrina_memory
                       WHERE expires_at IS NULL OR expires_at > NOW()
                       ORDER BY relevance_score DESC, created_at DESC
                       LIMIT :limit"""
                )
                res = await session.execute(stmt, {"limit": limit})
            else:
                stmt = text(
                    """SELECT id, category, content, source, relevance_score, created_at
                       FROM sabrina_memory
                       WHERE (expires_at IS NULL OR expires_at > NOW())
                         AND (
                           search_vector @@ plainto_tsquery('french', :q)
                           OR lower(content) LIKE :pat
                         )
                       ORDER BY
                         ts_rank(search_vector, plainto_tsquery('french', :q)) DESC,
                         relevance_score DESC
                       LIMIT :limit"""
                )
                res = await session.execute(stmt, {"q": query, "pat": f"%{query.lower()}%", "limit": limit})

            rows = res.mappings().all()
            memories = []
            for r in rows:
                memories.append({
                    "id": r["id"],
                    "category": r["category"],
                    "content": r["content"],
                    "source": r["source"],
                    "relevance_score": float(r["relevance_score"] or 1.0),
                    "created_at": str(r["created_at"]),
                })

            return {
                "count": len(memories),
                "memories": memories,
                "message": f"{len(memories)} souvenir(s) trouvé(s)." if memories else "Aucun souvenir trouvé.",
            }
    except Exception as e:
        logger.error("Error recalling memories: %s", e, exc_info=True)
        return {"error": f"Erreur lors du rappel : {str(e)}"}


def forget(memory_id: int) -> Dict[str, Any]:
    """Supprime un souvenir spécifique de la mémoire de l'assistant IA."""
    return _run_async(async_forget(memory_id))


async def async_forget(memory_id: int, db: AsyncSession | None = None) -> Dict[str, Any]:
    """Version asynchrone native de forget utilisant unit_of_work."""
    try:
        async with unit_of_work(db, auto_commit=True) as session:
            stmt = text("DELETE FROM sabrina_memory WHERE id = :id RETURNING id")
            res = await session.execute(stmt, {"id": int(memory_id)})
            deleted_id = res.scalar_one_or_none()
            if deleted_id:
                logger.info("Assistant memory deleted: id=%s", memory_id)
                return {"success": True, "message": f"Souvenir #{memory_id} supprimé."}
            return {"error": f"Souvenir #{memory_id} introuvable."}
    except Exception as e:
        logger.error("Error deleting memory %s: %s", memory_id, e, exc_info=True)
        return {"error": f"Erreur lors de la suppression : {str(e)}"}


def get_context_memories(limit: int = 10) -> str:
    """Récupère les souvenirs les plus pertinents pour injection dans le system prompt."""
    return _run_async(async_get_context_memories(limit))


async def async_get_context_memories(limit: int = 10, db: AsyncSession | None = None) -> str:
    """Version asynchrone native de get_context_memories utilisant unit_of_work."""
    try:
        async with unit_of_work(db) as session:
            stmt = text(
                """SELECT category, content FROM sabrina_memory
                   WHERE (expires_at IS NULL OR expires_at > NOW())
                   ORDER BY relevance_score DESC, created_at DESC
                   LIMIT :limit"""
            )
            res = await session.execute(stmt, {"limit": limit})
            rows = res.mappings().all()
            if not rows:
                return ""

            lines = []
            for r in rows:
                cat, content = r["category"], r["content"]
                icon = {"preference": "⭐", "rule": "📌", "context": "📋", "learned": "🧠", "correction": "⚠️"}.get(
                    cat, "💡"
                )
                lines.append(f"  {icon} [{cat}] {content}")

            return "\n🧠 MÉMOIRE PERSISTANTE DE L'ASSISTANT IA (souvenirs importants) :\n" + "\n".join(lines) + "\n"
    except Exception as e:
        logger.error("Error loading context memories: %s", e, exc_info=True)
        return ""
