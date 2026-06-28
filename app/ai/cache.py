"""Semantic cache using pgvector.

Embeds prompt, searches for cosine-similar prior responses above threshold,
and returns cached text without an LLM call. Saves cost and latency.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = structlog.get_logger(__name__)

_EMBED_MODEL = "text-embedding-3-small"  # via LiteLLM; swap for Yandex embeddings when available


async def _get_embedding(text_input: str) -> list[float]:
    """Generate a text embedding via LiteLLM.

    Uses OpenAI-compatible endpoint (swap model for Yandex Embeddings when available).

    Args:
        text_input: Raw text to embed.

    Returns:
        Embedding vector as a list of floats.

    Raises:
        RuntimeError: If the embedding call fails.
    """
    import litellm  # noqa: PLC0415

    try:
        response = await litellm.aembedding(model=_EMBED_MODEL, input=[text_input])
        return response.data[0]["embedding"]
    except Exception as exc:
        logger.warning("embedding_failed", error=str(exc))
        raise RuntimeError(f"Embedding generation failed: {exc}") from exc


class SemanticCache:
    """pgvector-backed semantic cache.

    Cache entries stored in `semantic_cache` table (created in initial migration).
    TTL-based invalidation uses a timestamp comparison rather than a DB TTL trigger.
    """

    def __init__(
        self,
        session: AsyncSession,
        similarity_threshold: float = 0.92,
        ttl_seconds: int = 86400,
    ) -> None:
        self._session = session
        self._threshold = similarity_threshold
        self._ttl_seconds = ttl_seconds

    async def get(self, prompt_hash: str, prompt: str) -> str | None:
        """Look up a cached response by semantic similarity.

        Args:
            prompt_hash: SHA-256 of the raw prompt (fast path check before embedding).
            prompt: Full prompt text for semantic search.

        Returns:
            Cached response text, or None if no match above threshold.
        """
        # Fast path: exact hash match avoids embedding cost
        exact_result = await self._session.execute(
            text(
                "SELECT response_text FROM semantic_cache "
                "WHERE prompt_hash = :hash AND expires_at > NOW() "
                "LIMIT 1"
            ),
            {"hash": prompt_hash},
        )
        row = exact_result.fetchone()
        if row:
            logger.debug("semantic_cache_exact_hit", prompt_hash=prompt_hash)
            return str(row[0])

        # Semantic path: embed prompt and search by cosine similarity
        try:
            embedding = await _get_embedding(prompt)
        except RuntimeError:
            return None  # Embedding failure → cache miss, proceed to LLM

        embedding_str = json.dumps(embedding)

        semantic_result = await self._session.execute(
            text(
                "SELECT response_text, 1 - (embedding <=> :embedding::vector) AS similarity "
                "FROM semantic_cache "
                "WHERE expires_at > NOW() "
                "  AND 1 - (embedding <=> :embedding::vector) >= :threshold "
                "ORDER BY embedding <=> :embedding::vector "
                "LIMIT 1"
            ),
            {"embedding": embedding_str, "threshold": self._threshold},
        )
        semantic_row = semantic_result.fetchone()
        if semantic_row:
            logger.info(
                "semantic_cache_hit",
                similarity=float(semantic_row[1]),
                threshold=self._threshold,
            )
            return str(semantic_row[0])

        return None

    async def set(self, prompt_hash: str, prompt: str, response_text: str) -> None:
        """Store a response in the semantic cache with TTL.

        Args:
            prompt_hash: SHA-256 of the prompt.
            prompt: Full prompt text (embedded and stored as vector).
            response_text: LLM response to cache.
        """
        try:
            embedding = await _get_embedding(prompt)
        except RuntimeError:
            logger.warning("semantic_cache_set_skipped_embedding_failed")
            return

        embedding_str = json.dumps(embedding)
        expires_at = datetime.now(timezone.utc).timestamp() + self._ttl_seconds

        await self._session.execute(
            text(
                "INSERT INTO semantic_cache (prompt_hash, prompt_text, embedding, response_text, expires_at) "
                "VALUES (:hash, :prompt, :embedding::vector, :response, to_timestamp(:expires)) "
                "ON CONFLICT (prompt_hash) DO UPDATE SET "
                "  response_text = EXCLUDED.response_text, "
                "  expires_at = EXCLUDED.expires_at"
            ),
            {
                "hash": prompt_hash,
                "prompt": prompt[:2000],  # truncate for storage
                "embedding": embedding_str,
                "response": response_text,
                "expires": expires_at,
            },
        )
        logger.debug("semantic_cache_stored", prompt_hash=prompt_hash)
