"""Shared test fixtures — an in-process API client with fake Weaviate + real
in-memory DuckDB, so endpoint tests run with NO cloud Weaviate and NO API keys.

This is the safety net for the api/main.py refactor: it exercises the real
route → handler paths (and real DuckDB CRUD for profiles/saved-searches/job-state)
while stubbing the vector store + embeddings.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import jobscout.api.main as main
import jobscout.services.query_service as query_service
from jobscout.models import Job, JobsResponse
from jobscout.relational import DuckDBRelationalStore


def _job(jid: str, title: str = "Data Engineer", company: str = "Acme") -> Job:
    return Job(job_id=jid, source="ashby", title=title, url=f"http://x/{jid}", company=company)


_FAKE_JOBS = [_job("j1", "Data Engineer", "Acme"), _job("j2", "ML Engineer", "Beta")]


class _FakeAggResult:
    total_count = 0
    groups: list = []


class _FakeColl:
    @property
    def aggregate(self) -> _FakeColl:
        return self

    def over_all(self, **_: object) -> _FakeAggResult:
        return _FakeAggResult()


class _FakeCollections:
    def get(self, _name: str) -> _FakeColl:
        return _FakeColl()


class _FakeClient:
    collections = _FakeCollections()

    def close(self) -> None:
        pass


class FakeWeaviateStore:
    """Implements only the surface the API touches; returns canned data."""

    def __init__(self, *_: object, **__: object) -> None:
        self._client = _FakeClient()
        self.jobs = list(_FAKE_JOBS)

    def get_by_id(self, jid: str) -> Job | None:
        return next((j for j in self.jobs if j.job_id == jid), None)

    def search_near_vector(self, vector, filters=None, limit=5):  # noqa: ANN001
        return self.jobs[:limit]

    def near_vector_scores(self, vector, filters=None, limit=500):  # noqa: ANN001
        return {j.job_id: 0.8 for j in self.jobs}

    def purge_older_than(self, cutoff) -> int:  # noqa: ANN001
        return 0

    def upsert(self, *_: object, **__: object) -> None:
        pass

    def update_fields(self, *_: object, **__: object) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture
def client(monkeypatch):  # noqa: ANN001, ANN201
    """A TestClient with fake Weaviate + in-memory DuckDB (lifespan builds them)."""
    monkeypatch.setattr(main, "WeaviateStore", FakeWeaviateStore)
    monkeypatch.setattr(main, "make_relational_store", lambda *_a, **_k: DuckDBRelationalStore(":memory:"))
    # embeddings are referenced inside the query service now.
    monkeypatch.setattr(query_service, "embed_query", lambda *_a, **_k: [0.0] * 8)

    def _fake_execute_search(*, store, q=None, alpha=0.5, filters=None,
                             sort="relevance", page=1, page_size=20, **_):  # noqa: ANN001
        jobs = list(getattr(store, "jobs", _FAKE_JOBS))
        return JobsResponse(jobs=jobs, total=len(jobs), page=page,
                            page_size=page_size, facets={})

    # list_jobs calls execute_search via main; _count_matches via the query service.
    monkeypatch.setattr(main, "execute_search", _fake_execute_search)
    monkeypatch.setattr(query_service, "execute_search", _fake_execute_search)

    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_llm_breaker():
    """Keep the LLM rate-limit circuit breaker from leaking between tests.

    ``enrich._primary_rate_limited_until`` is module state: once a test exercises
    the 429 fallback, later tests would skip the (monkeypatched) primary client
    and try to build a real one.
    """
    import jobscout.enrich as enrich

    enrich._primary_rate_limited_until = 0.0
    yield
    enrich._primary_rate_limited_until = 0.0


@pytest.fixture(autouse=True)
def _block_real_network(monkeypatch):
    """No test may reach the real network.

    A test that does is a bug: flaky, slow, and — observed 2026-09-10 — one
    such test leaked a ThreadPoolExecutor worker stuck in CompliantHttpClient's
    429/503 retry-backoff loop against a live Workday tenant, which kept the
    interpreter alive (non-daemon thread) long after pytest printed
    "612 passed", hanging the whole ``scripts/check.sh`` run.

    Adapters / ingestion must be handed a fake http client or have their
    adapter layer monkeypatched. Starlette's TestClient uses httpx's
    ASGITransport (a different class), so endpoint tests are unaffected.
    """
    import httpx

    def _blocked(self, request, *_a, **_k):  # noqa: ANN001, ANN202
        raise RuntimeError(
            f"real network blocked in tests: {request.method} {request.url} — "
            "hand the code a fake http client or monkeypatch the adapter"
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _blocked)


@pytest.fixture(autouse=True)
def _no_first_run_seed(monkeypatch):
    """Never let the app lifespan's first-run seed fire during tests.

    Root cause of the `check.sh` hang (2026-09-10): the `client` fixture's
    in-memory DuckDB + FakeWeaviateStore is always "empty", so with a
    GOOGLE_API_KEY in the env `_should_seed_first_run()` returned True and every
    such test spawned `_seed_worker` → real `_run_ingestion` → a
    ThreadPoolExecutor of live ATS adapters parked in the rate-limiter's
    `time.sleep`. That pool's workers are non-daemon, so the interpreter
    blocked on them at exit — hanging long after pytest printed "passed".

    `test_seed_retention.py` re-enables the flag locally for its own unit tests
    of the gate logic (which use fake stores, no network).
    """
    from jobscout.config import settings

    monkeypatch.setattr(settings, "seed_on_first_run", False)
