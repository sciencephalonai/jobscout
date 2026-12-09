"""Embedding helpers using the Google Gemini embedding API (``google-genai`` SDK).

All functions are synchronous. The embedding model (e.g. ``gemini-embedding-001``)
and API key are pulled from ``jobscout.config.settings`` so there is a single
source of truth. Note: ``text-embedding-005`` is a Vertex-only model name and is
NOT served by the Gemini API — use a ``gemini-embedding-*`` model.

This module uses the current ``google-genai`` SDK (``from google import genai``),
not the deprecated ``google-generativeai`` package. The client is created once as
a module-level lazy singleton, mirroring ``jobscout.enrich``.
"""

from __future__ import annotations

from functools import lru_cache

from google import genai
from google.genai import types

from jobscout.config import settings


class EmbeddingQuotaError(RuntimeError):
    """Raised when the embedding provider rejects a call for quota/rate-limit
    reasons (e.g. Gemini free tier = 1,000 embeds/day). Callers can catch this to
    stop an ingest cleanly and surface a clear message instead of dropping jobs
    silently."""


class EmbeddingDimensionError(RuntimeError):
    """Raised when the provider returns vectors of a width other than
    :data:`EMBED_DIM`.

    Distinct from a per-job data failure: it means the model/SDK/config contract
    with the (dimension-locked) vector index broke, so the ingest layer must
    STOP the run and surface it — not fall back to per-job embedding and blame
    individual job descriptions."""


def _is_quota_error(exc: Exception) -> bool:
    """True if *exc* looks like a 429 / quota / rate-limit from the embed API."""
    name = type(exc).__name__.lower()
    if "resourceexhausted" in name or "ratelimit" in name:
        return True
    msg = str(exc).lower()
    return (
        "429" in msg
        or "quota" in msg
        or "resource_exhausted" in msg
        or "exceeded your current quota" in msg
    )


# App-level embedding-quota signal: set when the provider 429s, cleared on the
# next successful embed (so it auto-recovers after the daily reset). Read by
# /api/stats so the UI can show one honest, self-clearing quota banner for BOTH
# "Get latest jobs" and "Get companies" (both embed via this module).
_quota_hit: bool = False


def embedding_quota_hit() -> bool:
    """True if the last embedding attempt hit the provider quota (and none has
    succeeded since)."""
    return _quota_hit


def _mark_quota(hit: bool) -> None:
    global _quota_hit
    _quota_hit = hit


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_embed_text(
    title: str,
    company: str | None,
    skills: list[str],
    description: str | None,
) -> str:
    """Concatenate fields into a single embedding document string.

    Layout: title + company + comma-joined skills + first 1500 chars of
    description.  Keeps the total well inside the embedding model's context
    window.
    """
    parts: list[str] = [title]
    if company:
        parts.append(company)
    if skills:
        parts.append(", ".join(skills))
    if description:
        parts.append(description[:1500])
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Lazy singleton client
# ---------------------------------------------------------------------------

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    """Return a process-wide singleton ``google-genai`` client."""
    global _client
    if _client is None:
        _client = genai.Client(api_key=settings.google_api_key)
    return _client


# Gemini embedding task types (uppercase in the google-genai SDK).
_TASK_DOCUMENT = "RETRIEVAL_DOCUMENT"
_TASK_QUERY = "RETRIEVAL_QUERY"

# Output width of the configured model (``gemini-embedding-001`` default = 3072;
# the model also supports 128–3072 via ``output_dimensionality``, which we do
# NOT set). The Weaviate ``Job`` collection is ``Vectorizer.none()`` and takes
# its dimension from the FIRST vector written, so every vector produced here —
# document writes AND query vectors, which must match to compare — has to be
# this exact width. ``_embed_batch`` enforces it and raises
# :class:`EmbeddingDimensionError` on a mismatch (an SDK default flip, a config
# edit adding ``output_dimensionality``, Google shipping a different-width
# model). Changing this constant means dropping + rebuilding the collection.
#
# NOT covered: a *same-width* model swap (a different 3072-dim vector space).
# The length check passes, writes succeed, and similarity quietly degrades.
# Guarding that would need a stored model/space fingerprint — out of scope; a
# deliberate model change is a manual reindex regardless.
EMBED_DIM = 3072


def _embed(text: str, task_type: str) -> list[float]:
    """Embed *text* for the given Gemini ``task_type`` and return the vector.

    Wraps the raw SDK call with quota detection: a 429/rate-limit raises
    :class:`EmbeddingQuotaError` and sets the app-level quota flag; any success
    clears it.
    """
    return _embed_batch([text], task_type)[0]


def _embed_batch(texts: list[str], task_type: str) -> list[list[float]]:
    """Embed multiple texts in one Gemini call and return one vector per text.

    ``embed_content`` accepts a list for ``contents`` natively — batching N
    jobs into one call trades N sequential network round-trips (the dominant
    per-job latency during a large ingest) for one, same quota cost either
    way (each embedded text still counts as one embed against the daily
    limit). Order of returned vectors matches the input order.
    """
    if not texts:
        return []
    client = _get_client()
    try:
        result = client.models.embed_content(
            model=settings.embed_model,
            contents=texts,
            config=types.EmbedContentConfig(task_type=task_type),
        )
    except Exception as exc:
        if _is_quota_error(exc):
            _mark_quota(True)
            raise EmbeddingQuotaError(
                "Gemini embedding quota exhausted (free tier = 1,000/day); resets daily."
            ) from exc
        raise
    _mark_quota(False)  # a success means the quota has room again
    embeddings = result.embeddings
    if not embeddings or len(embeddings) != len(texts):
        raise RuntimeError(
            f"Gemini embedding response returned {len(embeddings) if embeddings else 0} "
            f"vectors for {len(texts)} inputs."
        )
    vectors = [list(e.values) if e.values else [] for e in embeddings]
    # An empty (len 0) vector is just the width check's zero case — let it raise
    # EmbeddingDimensionError too, so ingestion routes it to the stop-the-run
    # handler instead of the per-job "bad description" fallback.
    bad = next((len(v) for v in vectors if len(v) != EMBED_DIM), None)
    if bad is not None:
        raise EmbeddingDimensionError(
            f"Gemini returned a {bad}-dim vector, expected {EMBED_DIM} "
            f"(model={settings.embed_model!r}). The Weaviate 'Job' collection is "
            f"locked to {EMBED_DIM} (first-write dimension pinning); recovering "
            f"means dropping it and re-ingesting at the new width."
        )
    return vectors


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def embed_text(text: str) -> list[float]:
    """Embed an arbitrary document string.

    Uses ``task_type="RETRIEVAL_DOCUMENT"`` — the correct task for indexing
    passages into a vector store.

    Returns:
        Dense float vector produced by the configured Gemini embedding model.
    """
    return _embed(text, _TASK_DOCUMENT)


def embed_job(
    title: str,
    company: str | None,
    skills: list[str],
    description: str | None,
) -> list[float]:
    """Build the canonical embedding string for a job and embed it.

    This is the function called by the enrichment worker after LLM extraction
    has populated ``skills`` and other structured fields.

    Args:
        title:       Job title.
        company:     Company name (may be None).
        skills:      List of skill strings extracted by the LLM.
        description: Full job description (only first 1 500 chars are used).

    Returns:
        Dense float vector.
    """
    return embed_text(_build_embed_text(title, company, skills, description))


def embed_jobs_batch(
    jobs: list[tuple[str, str | None, list[str], str | None]],
) -> list[list[float]]:
    """Batch variant of :func:`embed_job`.

    Args:
        jobs: list of (title, company, skills, description) tuples, in the
            same field order as ``embed_job``'s arguments.

    Returns:
        One vector per input, same order. A quota error aborts the whole
        batch (matches ``embed_job``'s per-call behavior — callers already
        handle ``EmbeddingQuotaError`` to stop an ingest run cleanly).
    """
    texts = [_build_embed_text(title, company, skills, description)
             for title, company, skills, description in jobs]
    return _embed_batch(texts, _TASK_DOCUMENT)


@lru_cache(maxsize=512)
def _embed_query_cached(text: str) -> tuple[float, ...]:
    """Memoized remote embedding for query strings (deterministic per text).

    The recommendation pipeline embeds the SAME profile-derived query string on
    every request (and the UI polls) — without this cache that's a remote
    Gemini call each time. Tuple-typed so cached values are immutable.
    """
    return tuple(_embed(text, _TASK_QUERY))


def embed_query(text: str) -> list[float]:
    """Embed a user search query string (cached per query text).

    Uses ``task_type="RETRIEVAL_QUERY"`` so the model optimises the vector for
    querying against document-task vectors.

    Args:
        text: Free-form query string (keywords, resume snippet, NL request).

    Returns:
        Dense float vector.
    """
    return list(_embed_query_cached(text))
