"""Round 9 F2 fix: `execute_search(count_only=True)` must never call
`embed_query` — a poll that only reads `.total` (the new /api/jobs/count-since
banner, and the pre-existing saved-search "new for me" badge) must not spend a
real Gemini embed call every time it fires, even when `q` is set."""

from __future__ import annotations

from types import SimpleNamespace

import jobscout.search as search
from jobscout.services.query_service import _count_matches


class _FakeAggResult:
    total_count = 7


class _FakeColl:
    def query(self):  # pragma: no cover - not exercised in the count_only path
        raise AssertionError("count_only=True must not run a hybrid/fetch query")

    @property
    def aggregate(self):
        return self

    def over_all(self, **_: object) -> _FakeAggResult:
        return _FakeAggResult()


class _FakeStore:
    _client = SimpleNamespace(collections=SimpleNamespace(get=lambda _name: _FakeColl()))


def test_count_only_skips_embed_query_even_with_q(monkeypatch):
    def trip_wire(*_a, **_k):
        raise AssertionError("embed_query called for a count_only=True search")

    monkeypatch.setattr(search, "embed_query", trip_wire)
    res = search.execute_search(
        store=_FakeStore(), q="data engineer", alpha=0.75, filters=None,
        sort="relevance", page=1, page_size=1, count_only=True,
    )
    assert res.total == 7
    assert res.jobs == []
    assert res.facets == {}


def test_count_matches_uses_count_only(monkeypatch):
    """`_count_matches` (the saved-search badge AND the new count-since
    endpoint both route through this) must pass count_only=True through."""
    def trip_wire(*_a, **_k):
        raise AssertionError("embed_query called via _count_matches")

    monkeypatch.setattr(search, "embed_query", trip_wire)
    total = _count_matches(_FakeStore(), {"q": "data engineer"}, None)
    assert total == 7
