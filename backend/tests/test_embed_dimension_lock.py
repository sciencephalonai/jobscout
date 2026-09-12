"""The embedding width is a hard contract with the Weaviate index.

`Job` is a `Vectorizer.none()` collection — its dimension is fixed by the first
vector ever written. A model swap, a google-genai change, or accidentally
passing `output_dimensionality` could return a different width and silently
corrupt similarity search. `_embed_batch` must reject any off-width vector with
`EmbeddingDimensionError` (so the ingest layer stops the run instead of blaming
per-job data).

Round 7 Sprint 2 (S2-T2).
"""

from __future__ import annotations

import pytest

import jobscout.embed as embed
from jobscout.embed import EmbeddingDimensionError


class _FakeEmb:
    def __init__(self, values: list[float]) -> None:
        self.values = values


class _FakeModels:
    """embed_content returns one vector per input; widths[i] sets vector i's
    length (cycled if fewer widths than inputs)."""

    def __init__(self, widths: list[int]) -> None:
        self._widths = widths

    def embed_content(self, *, model, contents, config):  # noqa: ANN001, ANN201
        w = self._widths
        embs = [_FakeEmb([0.01] * w[i % len(w)]) for i in range(len(contents))]
        return type("_R", (), {"embeddings": embs})()


def _client(*widths: int):
    return type("_C", (), {"models": _FakeModels(list(widths))})()


def test_embed_dim_constant_is_the_indexed_width():
    # gemini-embedding-001 default. If this ever legitimately changes, the
    # Weaviate Job collection must be dropped + rebuilt — hence the loud guard.
    assert embed.EMBED_DIM == 3072


def test_correct_width_passes_through(monkeypatch):
    monkeypatch.setattr(embed, "_get_client", lambda: _client(embed.EMBED_DIM))
    out = embed._embed_batch(["a", "b"], embed._TASK_DOCUMENT)
    assert [len(v) for v in out] == [embed.EMBED_DIM, embed.EMBED_DIM]


def test_wrong_width_raises_dimension_error(monkeypatch):
    monkeypatch.setattr(embed, "_get_client", lambda: _client(768))
    with pytest.raises(EmbeddingDimensionError, match=r"768-dim vector, expected 3072"):
        embed._embed_batch(["a"], embed._TASK_DOCUMENT)


def test_empty_vector_is_a_dimension_error_not_generic(monkeypatch):
    # A len-0 response is the width check's zero case — it must raise
    # EmbeddingDimensionError (→ ingestion stops the run) rather than a bare
    # RuntimeError (→ per-job "bad description" fallback).
    monkeypatch.setattr(embed, "_get_client", lambda: _client(0))
    with pytest.raises(EmbeddingDimensionError, match=r"0-dim vector, expected 3072"):
        embed._embed_batch(["a"], embed._TASK_DOCUMENT)


def test_off_by_one_width_is_caught(monkeypatch):
    # The realistic regression is a near-miss (e.g. an output_dimensionality
    # default flip), not a coarse 768 vs 3072.
    monkeypatch.setattr(embed, "_get_client", lambda: _client(embed.EMBED_DIM - 1))
    with pytest.raises(EmbeddingDimensionError):
        embed._embed_batch(["a"], embed._TASK_DOCUMENT)


@pytest.mark.parametrize("widths", [
    [768, 3072],   # first vector wrong
    [3072, 768],   # a LATER vector wrong — the first-offender scan must still catch it
])
def test_mixed_width_batch_is_rejected(monkeypatch, widths):
    monkeypatch.setattr(embed, "_get_client", lambda: _client(*widths))
    with pytest.raises(EmbeddingDimensionError):
        embed._embed_batch(["a", "b"], embed._TASK_DOCUMENT)


def test_dimension_error_is_a_runtimeerror():
    # Ingestion's broad `except Exception` still catches it if the dedicated
    # `except EmbeddingDimensionError` is ever removed — no silent escape.
    assert issubclass(EmbeddingDimensionError, RuntimeError)
