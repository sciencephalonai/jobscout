"""Tests for quota-aware ingestion (the "jobs not saving / flat count" fix).

- When the embedding provider 429s (EmbeddingQuotaError), `_run_ingestion` stops
  cleanly and records WHY on the run (so /api/sources/status shows it) instead of
  silently dropping every remaining job.
- A single run never embeds more than `settings.embed_daily_budget` jobs, so one
  "Get latest jobs" click can't exhaust the day's Gemini free-tier quota.
"""

from __future__ import annotations

import pytest

import jobscout.embed as embed_mod
import jobscout.services.ingestion_service as ing
from jobscout.config import settings
from jobscout.embed import EmbeddingQuotaError
from jobscout.models import Company, UserProfile
from jobscout.relational import DuckDBRelationalStore


def test_embed_daily_budget_stays_under_the_real_gemini_ceiling():
    """Round 9 S1-T1: raised from 500 (half the real 1,000/day free-tier
    ceiling, chosen arbitrarily) to 900 (a deliberate 10% buffer). This is a
    tripwire, not a behavior test — if someone bumps it further, make sure
    it's a decision, not an accident that exceeds the real external limit."""
    assert settings.embed_daily_budget == 900
    assert settings.embed_daily_budget < 1000, "must stay under the real Gemini free-tier ceiling"


class _RecordingStore:
    """Minimal Weaviate stand-in: every job is new; records what gets saved."""

    def __init__(self) -> None:
        self.upserts: list[str] = []

    def get_by_id(self, _jid):  # noqa: ANN001
        return None

    def find_by_company(self, _company, limit=50):  # noqa: ANN001
        return []

    def upsert(self, job, vector=None) -> None:  # noqa: ANN001
        self.upserts.append(job.job_id)


class _FakeAdapter:
    name = "greenhouse"

    def __init__(self, n: int) -> None:
        self._n = n

    def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
        for i in range(self._n):
            yield {
                "title": f"Data Engineer {i}", "company": "Acme",
                "url": f"http://x/{i}", "location": "New York, NY",
                "country": "us", "source_job_id": str(i),
            }


def _setup(monkeypatch, adapter):  # noqa: ANN001
    monkeypatch.setattr(ing, "_load_sources_cfg", lambda: {"sources": {}})
    monkeypatch.setattr(ing, "_build_adapters", lambda _cfg: [adapter])
    monkeypatch.setattr(ing, "_company_size_map", lambda _cfg: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())


def test_already_indexed_jobs_are_skipped_no_embed(monkeypatch):
    """The core efficiency fix: jobs already in the index (enriched) must NOT be
    re-embedded — the embed budget should be spent only on genuinely-new jobs."""
    from jobscout.models import Job

    class _ExistingStore:
        """get_by_id returns a 'done' job for everything → all are already indexed."""

        def __init__(self):
            self.upserts = []

        def get_by_id(self, jid):  # noqa: ANN001
            return Job(job_id=jid, source="greenhouse", title="x",
                       url="http://x", company="Acme", enrichment_status="done")

        def find_by_company(self, _company, limit=50):  # noqa: ANN001
            return []

        def upsert(self, job, vector=None):  # noqa: ANN001
            self.upserts.append(job.job_id)

    def trip_wire(*a, **k):
        raise AssertionError("embed_jobs_batch called for an already-indexed job!")

    monkeypatch.setattr(ing, "embed_jobs_batch", trip_wire)
    _setup(monkeypatch, _FakeAdapter(5))
    store = _ExistingStore()
    rel = DuckDBRelationalStore(":memory:")
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)  # must NOT raise
        assert store.upserts == []   # nothing re-embedded / re-upserted
    finally:
        rel.close()


def test_cross_source_repost_is_not_re_embedded(monkeypatch):
    """Round 9 S1-T3/S1-T4: same company + a fuzzy-similar title, but a fresh
    job_id (this source phrased the title slightly differently) — must be
    skipped, not re-embedded, since the posting is already searchable under
    its existing job_id."""
    from jobscout.models import Job

    class _FuzzyMatchStore:
        """get_by_id → None (fresh job_id) but find_by_company returns an
        already-indexed job with a near-identical title for the same company."""

        def __init__(self):
            self.upserts = []

        def get_by_id(self, _jid):
            return None

        def find_by_company(self, _company, limit=50):
            return [Job(job_id="existing", source="lever", title="Data Engineer 0",
                        url="http://other-source/0", company="Acme")]

        def upsert(self, job, vector=None):
            self.upserts.append(job.job_id)

    def trip_wire(*a, **k):
        raise AssertionError("embed_jobs_batch called for a cross-source repost!")

    monkeypatch.setattr(ing, "embed_jobs_batch", trip_wire)
    _setup(monkeypatch, _FakeAdapter(1))  # yields "Data Engineer 0" @ "Acme"
    store = _FuzzyMatchStore()
    rel = DuckDBRelationalStore(":memory:")
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)  # must NOT raise
        assert store.upserts == []
    finally:
        rel.close()


def test_denylisted_occupation_is_not_embedded(monkeypatch):
    """Round 9 S1-T3/S1-T4: an obviously-unrelated occupation (nursing, in
    this case) must be filtered before the embed call, unconditionally —
    no profile is required to know a data/tech job board has no business
    embedding it."""

    class _DenylistAdapter:
        name = "greenhouse"

        def search(self, keywords, location, results_wanted, since, http):
            yield {
                "title": "Registered Nurse", "company": "Acme Health",
                "url": "http://x/0", "location": "New York, NY",
                "country": "us", "source_job_id": "0",
            }

    def trip_wire(*a, **k):
        raise AssertionError("embed_jobs_batch called for a denylisted title!")

    monkeypatch.setattr(ing, "embed_jobs_batch", trip_wire)
    _setup(monkeypatch, _DenylistAdapter())
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    try:
        ing._run_ingestion(["nurse"], None, 10, store, rel)  # must NOT raise
        assert store.upserts == []
    finally:
        rel.close()


def test_new_jobs_are_embedded(monkeypatch):
    """A genuinely-new job (get_by_id → None) IS embedded + saved."""
    calls = {"n": 0}

    def fake_embed_batch(jobs):
        calls["n"] += len(jobs)
        return [[0.0] * 8 for _ in jobs]

    monkeypatch.setattr(ing, "embed_jobs_batch", fake_embed_batch)
    _setup(monkeypatch, _FakeAdapter(3))
    store = _RecordingStore()  # get_by_id → None (all new)
    rel = DuckDBRelationalStore(":memory:")
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)
        assert len(store.upserts) == 3 and calls["n"] == 3   # all 3 embedded + saved
    finally:
        rel.close()


def test_dimension_error_stops_the_run_without_reflushing(monkeypatch):
    """A dimension-contract break must stop _run_ingestion promptly — NOT keep
    re-entering _flush_pending once per remaining raw (log-spam + hammering a
    broken endpoint). Regression guard for the ingestion-vs-refresh flush
    divergence found in Round 7 F3 review."""
    from jobscout.embed import EmbeddingDimensionError

    calls = {"n": 0}

    def boom(_jobs):
        calls["n"] += 1
        raise EmbeddingDimensionError("Gemini returned a 768-dim vector, expected 3072")

    monkeypatch.setattr(ing, "embed_jobs_batch", boom)
    monkeypatch.setattr(ing, "llm_is_configured", lambda: False)
    _setup(monkeypatch, _FakeAdapter(12))
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    try:
        ing._run_ingestion(["data"], None, 50, store, rel)  # must not raise
        assert store.upserts == []
        assert calls["n"] <= 2, f"_flush_pending re-entered {calls['n']}x — should stop after the first dimension error"
    finally:
        rel.close()


def test_profile_refresh_persists_candidates_for_query_time_ranking(monkeypatch):
    """A plausible title/category candidate must survive even when incomplete
    enrichment would make its current verdict Flag rather than Apply."""
    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])
    monkeypatch.setattr(ing, "llm_is_configured", lambda: False)
    _setup(monkeypatch, _FakeAdapter(1))
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    profile = UserProfile(
        label="junior data profile",
        target_titles=["data engineer"],
        seniority_max="junior",
        yoe_max=2,
        needs_sponsorship=True,
        skills=["python", "sql"],
    )
    try:
        ing._run_ingestion(["data engineer"], None, 10, store, rel, profile)
        assert len(store.upserts) == 1
        status = rel.get_sources_status()[0]
        assert status["last_filtered"] == 0
        assert status["last_ingested"] == 1
    finally:
        rel.close()


def test_for_you_refill_targets_direct_sources_and_clears_inflight(monkeypatch):
    captured: list[tuple] = []
    monkeypatch.setattr(ing, "_run_ingestion", lambda *args: captured.append(args))
    key = "profile:test:fingerprint"
    ing._autofetch_inflight.add(key)
    profile = UserProfile(label="candidate", target_titles=["data engineer"])

    ing._profile_autofetch_and_clear(
        ["data engineer"], object(), object(), profile, key, 50,  # type: ignore[arg-type]
    )

    assert captured[0][2] == 50
    # Refill covers every direct class (ATS boards, government, curated feeds)
    # plus the keyword-search aggregators, which also feed /api/companies/discover.
    assert captured[0][-1] == (
        ing.PRIMARY_SOURCES | ing.GOVERNMENT_SOURCES | ing.CURATED_SOURCES | ing.AGGREGATOR_SOURCES
    )
    assert key not in ing._autofetch_inflight


def test_quota_error_stops_run_and_records_reason(monkeypatch):
    def boom(*a, **k):
        raise EmbeddingQuotaError(
            "Gemini embedding quota exhausted (free tier = 1,000/day); resets daily."
        )

    monkeypatch.setattr(ing, "embed_jobs_batch", boom)
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    _setup(monkeypatch, _FakeAdapter(3))
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)
        assert store.upserts == []  # nothing saved when the quota is gone
        errs = [s["last_error"] for s in rel.get_sources_status() if s["last_error"]]
        assert any("quota" in (e or "").lower() for e in errs)
    finally:
        rel.close()


def test_embed_quota_flag_sets_on_429_and_clears_on_success(monkeypatch):
    import jobscout.embed as e

    calls = {"n": 0}

    class _FakeEmbedding:
        values = [0.0] * e.EMBED_DIM  # must match the width guard in _embed_batch

    class _FakeResult:
        embeddings = [_FakeEmbedding()]

    class _FakeModels:
        def embed_content(self, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("429 You exceeded your current quota")
            return _FakeResult()

    class _FakeClient:
        models = _FakeModels()

    monkeypatch.setattr(e, "_get_client", lambda: _FakeClient())
    e._mark_quota(False)

    # First call 429s → flag set + EmbeddingQuotaError.
    try:
        e.embed_text("x")
        raise AssertionError("expected EmbeddingQuotaError")
    except EmbeddingQuotaError:
        pass
    assert embed_mod.embedding_quota_hit() is True

    # Next call succeeds → flag clears (quota recovered).
    e.embed_text("y")
    assert embed_mod.embedding_quota_hit() is False


def test_refresh_watchlist_stops_on_quota_without_crashing(monkeypatch):


    def boom(*a, **k):
        raise EmbeddingQuotaError("quota exhausted")

    monkeypatch.setattr(ing, "embed_jobs_batch", boom)
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": lambda slugs: _FakeAdapter(3)})

    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    try:
        result = ing._refresh_watchlist(store, rel, 800, ["data"])
        assert store.upserts == []            # nothing embedded/saved
        assert result["stopped_early"] is True  # stopped cleanly, no crash
    finally:
        rel.close()


def test_refresh_watchlist_skips_cross_source_repost(monkeypatch):
    """Round 9 S1-T4: the fuzzy-dup check applies to _refresh_watchlist too,
    not just _run_ingestion."""
    from jobscout.models import Job

    class _FuzzyMatchStore:
        def __init__(self):
            self.upserts = []

        def get_by_id(self, _jid):
            return None

        def find_by_company(self, _company, limit=50):
            return [Job(job_id="existing", source="lever", title="Data Engineer 0",
                        url="http://other-source/0", company="Acme", is_active=True)]

        def upsert(self, job, vector=None):
            self.upserts.append(job.job_id)

    def trip_wire(*a, **k):
        raise AssertionError("embed_jobs_batch called for a cross-source repost!")

    monkeypatch.setattr(ing, "embed_jobs_batch", trip_wire)
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": lambda slugs: _FakeAdapter(1)})

    store = _FuzzyMatchStore()
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    try:
        ing._refresh_watchlist(store, rel, 10, ["data"])  # must not raise
        assert store.upserts == []
    finally:
        rel.close()


def test_refresh_watchlist_skips_denylisted_occupation(monkeypatch):
    """Round 9 S1-T4: the unconditional occupation denylist applies to
    _refresh_watchlist too, not just _run_ingestion."""

    class _DenylistAdapter:
        def search(self, keywords, location, results_wanted, since, http):
            yield {
                "title": "Registered Nurse", "company": "Acme Health",
                "url": "http://x/0", "location": "New York, NY",
                "country": "us", "source_job_id": "0",
            }

    def trip_wire(*a, **k):
        raise AssertionError("embed_jobs_batch called for a denylisted title!")

    monkeypatch.setattr(ing, "embed_jobs_batch", trip_wire)
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": lambda slugs: _DenylistAdapter()})

    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    try:
        ing._refresh_watchlist(store, rel, 10, ["nurse"])  # must not raise
        assert store.upserts == []
    finally:
        rel.close()


def test_fuzzy_dedup_does_not_collide_on_a_distinct_leveled_title(monkeypatch):
    """Round 9 review fix: 'Senior Data Engineer' vs 'Senior Data Engineer II'
    are DIFFERENT postings (ratio 0.93) — must not collide at the suppression
    threshold (0.97), even though they'd group together in the display-only
    dedup (whose looser 0.90 threshold is fine for a cosmetic UI merge)."""
    from jobscout.models import Job

    existing = Job(job_id="existing", source="lever", title="Senior Data Engineer",
                    url="http://other-source/0", company="Acme", is_active=True)

    class _SimilarButDistinctStore:
        def find_by_company(self, _company, limit=50):
            return [existing]

    new_job = Job(job_id="new", source="greenhouse", title="Senior Data Engineer II",
                  url="http://x/0", company="Acme")
    assert ing._is_fuzzy_duplicate(new_job, _SimilarButDistinctStore()) is False


def test_fuzzy_dedup_ignores_a_closed_existing_job(monkeypatch):
    """Round 9 review fix: WeaviateStore.find_by_company only returns ACTIVE
    jobs, so a company reopening a role it closed months ago is treated as a
    new listing, not suppressed as a 'repost' of the stale closed one. This
    test exercises WeaviateStore.find_by_company directly against a fake
    Weaviate client (not through _is_fuzzy_duplicate, which only ever sees
    what find_by_company returns)."""
    from types import SimpleNamespace

    import jobscout.store as store_mod

    captured_filters = {}

    class _FakeQuery:
        def fetch_objects(self, filters, limit):
            captured_filters["filters"] = filters
            return SimpleNamespace(objects=[])

    class _FakeCollectionObj:
        query = _FakeQuery()

    class _FakeCollections:
        def get(self, _name):
            return _FakeCollectionObj()

    store = store_mod.WeaviateStore.__new__(store_mod.WeaviateStore)
    store._client = SimpleNamespace(collections=_FakeCollections())
    store._mirror = None

    store.find_by_company("Acme")
    # The filter must combine company AND is_active — not company alone —
    # so a closed job for this company is never returned.
    targets = {sub.target for sub in captured_filters["filters"].filters}
    assert targets == {"company", "is_active"}


def test_no_source_left_stuck_running_when_budget_stops_a_later_adapter(monkeypatch):
    """Round 9 S3-review fix: every adapter's run row is pre-created 'running'
    BEFORE its fetch dispatches (so the live progress list shows it
    immediately, not a stale previous-run status) — but a run that never gets
    to PROCESS an adapter (budget hit on an earlier one) must still close out
    that adapter's row, or /api/sources/status shows it 'running' forever."""

    class _NamedAdapter:
        def __init__(self, name: str, n: int) -> None:
            self.name = name
            self._n = n

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            for i in range(self._n):
                yield {
                    "title": f"Data Engineer {i}", "company": "Acme",
                    "url": f"http://x/{self.name}/{i}", "location": "New York, NY",
                    "country": "us", "source_job_id": f"{self.name}-{i}",
                }

    adapters = [_NamedAdapter("greenhouse", 3), _NamedAdapter("lever", 3)]
    monkeypatch.setattr(ing, "_load_sources_cfg", lambda: {"sources": {}})
    monkeypatch.setattr(ing, "_build_adapters", lambda _cfg: adapters)
    monkeypatch.setattr(ing, "_company_size_map", lambda _cfg: {})
    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])
    monkeypatch.setattr(ing.settings, "embed_daily_budget", 2)  # exhausted by ONE adapter's 3 jobs

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)
        statuses = {s["source"]: s["last_run_status"] for s in rel.get_sources_status()}
        assert set(statuses) == {"greenhouse", "lever"}
        assert "running" not in statuses.values(), \
            f"a source is stuck 'running' after the run ended: {statuses}"
    finally:
        rel.close()


def test_run_stops_at_embed_budget(monkeypatch):
    calls = {"n": 0}

    def fake_embed_batch(jobs):
        calls["n"] += len(jobs)
        return [[0.0] * 8 for _ in jobs]

    monkeypatch.setattr(ing, "embed_jobs_batch", fake_embed_batch)
    monkeypatch.setattr(ing.settings, "embed_daily_budget", 2)
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    _setup(monkeypatch, _FakeAdapter(5))
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)
        assert len(store.upserts) == 2          # stopped at the budget
        assert calls["n"] == 2                  # only 2 embeds spent
        errs = [s["last_error"] for s in rel.get_sources_status() if s["last_error"]]
        assert any("budget" in (e or "").lower() for e in errs)
    finally:
        rel.close()


# --- Round 6 Sprint A: batch-embed blast radius + lifecycle-vs-budget split ---

class _NewJobStore:
    """Weaviate stand-in where every job is new; records upserts + field updates."""

    def __init__(self) -> None:
        self.upserts: list[str] = []
        self.updates: list[tuple[str, dict]] = []

    def get_by_id(self, _jid):  # noqa: ANN001
        return None

    def find_by_company(self, _company, limit=50):  # noqa: ANN001
        return []

    def upsert(self, job, vector=None) -> None:  # noqa: ANN001
        self.upserts.append(job.job_id)

    def update_fields(self, job_id, fields) -> None:  # noqa: ANN001
        self.updates.append((job_id, fields))


def test_batch_embed_failure_falls_back_to_per_job(monkeypatch, caplog):
    """A2: one malformed job must not sink the ~19 good ones batched with it —
    a non-quota batch failure retries the batch one job at a time and drops
    only the actual failer, logging its id."""
    bad_title = "Data Engineer 2"

    def batch_boom(_jobs):
        raise RuntimeError("malformed text somewhere in the batch")

    def per_job(title, company, skills, description):  # noqa: ANN001
        if title == bad_title:
            raise RuntimeError("this one job's text is bad")
        return [0.0] * 8

    monkeypatch.setattr(ing, "embed_jobs_batch", batch_boom)
    monkeypatch.setattr(ing, "embed_job", per_job)
    monkeypatch.setattr(ing.settings, "embed_daily_budget", 500)
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    _setup(monkeypatch, _FakeAdapter(5))
    try:
        with caplog.at_level("WARNING"):
            ing._run_ingestion(["data"], None, 10, store, rel)
        assert len(store.upserts) == 4, "only the 1 bad job should drop, not the batch"
        assert any("ingest_job_embed_failed" in r.getMessage() for r in caplog.records)
        assert any("Data Engineer 2" in r.getMessage() for r in caplog.records)
    finally:
        rel.close()


def test_quota_error_still_aborts_no_per_job_fallback(monkeypatch):
    """A2: a quota error must stop the whole run — never fall through to the
    per-job fallback loop (that would burn the recovered-quota headroom)."""
    per_job_calls = {"n": 0}

    def batch_quota(_jobs):
        raise EmbeddingQuotaError("quota exhausted")

    def per_job(*a, **k):  # noqa: ANN002, ANN003
        per_job_calls["n"] += 1
        return [0.0] * 8

    monkeypatch.setattr(ing, "embed_jobs_batch", batch_quota)
    monkeypatch.setattr(ing, "embed_job", per_job)
    store = _RecordingStore()
    rel = DuckDBRelationalStore(":memory:")
    _setup(monkeypatch, _FakeAdapter(5))
    try:
        ing._run_ingestion(["data"], None, 10, store, rel)
        assert store.upserts == []
        assert per_job_calls["n"] == 0, "quota stop must not enter per-job fallback"
    finally:
        rel.close()


def test_refresh_lifecycle_bookkeeping_runs_past_budget(monkeypatch):
    """A1: a budget-limited refresh must still mark every fetched board job as
    seen — the old hard `break` on budget skipped that, making closure
    detection later flag still-open roles as closed."""


    class _BoardAdapter:
        name = "greenhouse"
        completed_boards: set = set()  # never "complete" → no closure sweep

        def __init__(self, _slugs) -> None:
            pass

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            for i in range(6):
                yield {
                    "title": f"Data Engineer {i}", "company": "acme",
                    "url": f"http://x/{i}", "location": "New York, NY",
                    "country": "us", "source_job_id": str(i),
                    "_board_slug": "acme",
                }

    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])
    monkeypatch.setattr(ing, "embed_job", lambda *a, **k: [0.0] * 8)
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _BoardAdapter})

    seen: list[str] = []
    rel = DuckDBRelationalStore(":memory:")
    orig_mark = rel.mark_board_job_seen
    monkeypatch.setattr(
        rel, "mark_board_job_seen",
        lambda ats, board, jid: (seen.append(jid), orig_mark(ats, board, jid))[1],
    )
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    store = _NewJobStore()
    try:
        result = ing._refresh_watchlist(store, rel, 2, ["data"])  # budget=2, 6 jobs
        assert result["stopped_early"] is True
        assert len(seen) == 6, "every fetched board job must be marked seen, even past budget"
        assert len(store.upserts) == 2, "exactly the budget's worth embedded — not 0 (regression), not all 6"
    finally:
        rel.close()


def test_refresh_revives_relisted_job_past_budget(monkeypatch):
    """A1: the past-budget path must still flip a re-listed (previously
    is_active=False) job back to active — that's the correctness half of the
    lifecycle-vs-budget split."""
    from types import SimpleNamespace



    class _OneJobAdapter:
        name = "greenhouse"
        completed_boards: set = set()

        def __init__(self, _slugs) -> None:
            pass

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            # Two jobs: #0 uses the whole budget=1, #1 is past budget and is a
            # re-listed (currently-closed) job that must be revived.
            for i in range(2):
                yield {
                    "title": f"Data Engineer {i}", "company": "acme",
                    "url": f"http://x/{i}", "location": "New York, NY",
                    "country": "us", "source_job_id": str(i), "_board_slug": "acme",
                }

    class _ReviveStore(_NewJobStore):
        """Job #0 is new (None); job #1 — fetched past budget — is a re-listed
        closed job that must be revived."""

        def __init__(self) -> None:
            super().__init__()
            self._n = 0

        def get_by_id(self, jid):  # noqa: ANN001
            self._n += 1
            if self._n == 2:
                self.relisted_id = jid
                return SimpleNamespace(is_active=False, enrichment_status="done",
                                       source="greenhouse", url="http://x/1")
            return None

    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])
    monkeypatch.setattr(ing, "embed_job", lambda *a, **k: [0.0] * 8)
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})
    monkeypatch.setattr(ing, "llm_is_configured", lambda: False)  # skip the _client-needing sweep

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _OneJobAdapter})
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    store = _ReviveStore()
    try:
        ing._refresh_watchlist(store, rel, 1, ["data"])  # budget=1
        revived = [u[0] for u in store.updates if u[1].get("is_active") is True]
        assert revived == [store.relisted_id], "exactly the past-budget re-listed job must be revived"
    finally:
        rel.close()


def test_refresh_stalest_first_ordering(monkeypatch):
    """A1: a budget-limited refresh must fetch never-checked / oldest-checked
    companies first, so coverage rotates instead of the same companies always
    winning."""
    from datetime import UTC, datetime



    fetched_order: list[str] = []

    class _RecordingAdapter:
        name = "greenhouse"
        completed_boards: set = set()

        def __init__(self, slugs) -> None:
            self._slugs = slugs

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            for s in self._slugs:
                fetched_order.append(s["token"])
            return iter(())  # no jobs — we only care about fetch order

    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _RecordingAdapter})
    rel = DuckDBRelationalStore(":memory:")
    # 'old' checked long ago, 'new' checked recently, 'never' not at all.
    rel.upsert_company(Company(ats="greenhouse", slug="new", name="New", enabled=True))
    rel.touch_company("greenhouse", "new", 1)  # sets last_checked ~ now
    rel.upsert_company(Company(ats="greenhouse", slug="old", name="Old", enabled=True,
                               last_checked=datetime(2020, 1, 1, tzinfo=UTC)))
    rel.upsert_company(Company(ats="greenhouse", slug="never", name="Never", enabled=True))
    try:
        ing._refresh_watchlist(_NewJobStore(), rel,
                               500, ["data"])
        # never-checked first, then oldest, then newest.
        assert fetched_order[0] == "never"
        assert fetched_order.index("old") < fetched_order.index("new")
    finally:
        rel.close()


def test_refresh_completion_log_always_emitted(monkeypatch, caplog):
    """SRE: the watchlist_refresh_complete line + scoring_cache.clear must run
    even if a fetch future raises — the silent-failure class this project hit
    once already."""
    class _BoomAdapter:
        name = "greenhouse"

        def __init__(self, _slugs) -> None:
            pass

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            raise RuntimeError("adapter blew up mid-fetch")
            yield  # pragma: no cover

    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _BoomAdapter})
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    try:
        with caplog.at_level("INFO"), pytest.raises(RuntimeError):
            ing._refresh_watchlist(_NewJobStore(), rel, 500, ["data"])
        assert any("watchlist_refresh_complete" in r.getMessage() for r in caplog.records), \
            "completion line must be emitted from the finally even on a crashed refresh"
    finally:
        rel.close()


def test_refresh_flags_deadline_hit_while_budget_unspent(monkeypatch, caplog):
    """Round 9 S2-T1 council instrument: if the per-ATS wall-clock deadline
    cuts a fetch short WHILE embed budget is still unspent, the completion
    log must say so — this is the evidence Sprint 2 (overlapping enrich+embed
    across sources) would need before it's worth building at all."""
    monkeypatch.setattr(ing, "_FETCH_ATS_DEADLINE_S", 0)  # deadline elapsed instantly

    class _SlowAdapter:
        name = "greenhouse"

        def __init__(self, _slugs) -> None:
            pass

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            # First raw is returned before the deadline check fires on the
            # SECOND iteration (the loop always yields at least once before
            # checking monotonic() > deadline).
            yield {
                "title": "Data Engineer", "company": "Acme", "url": "http://x/0",
                "location": "New York, NY", "country": "us", "source_job_id": "0",
            }
            yield {
                "title": "Data Engineer 2", "company": "Acme", "url": "http://x/1",
                "location": "New York, NY", "country": "us", "source_job_id": "1",
            }

    monkeypatch.setattr(ing, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})
    monkeypatch.setattr(ing, "llm_is_configured", lambda: False)

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _SlowAdapter})
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    try:
        with caplog.at_level("INFO"):
            ing._refresh_watchlist(_NewJobStore(), rel, 900, ["data"])  # budget far from spent
        complete_lines = [r.getMessage() for r in caplog.records if "watchlist_refresh_complete" in r.getMessage()]
        assert complete_lines, "completion line must be emitted"
        assert "deadline_while_budget_left=True" in complete_lines[-1]
    finally:
        rel.close()


def test_refresh_per_job_fallback_aborts_when_endpoint_down(monkeypatch):
    """SRE: if embed_job keeps failing (endpoint down, not one bad job), the
    per-job fallback aborts after _PER_JOB_FALLBACK_ABORT instead of hammering
    the endpoint once per remaining job."""


    per_job_calls = {"n": 0}

    def batch_boom(_jobs):
        raise RuntimeError("gemini 503")

    def per_job_always_fails(*a, **k):  # noqa: ANN002, ANN003
        per_job_calls["n"] += 1
        raise RuntimeError("gemini still 503")

    monkeypatch.setattr(ing, "embed_jobs_batch", batch_boom)
    monkeypatch.setattr(ing, "embed_job", per_job_always_fails)
    monkeypatch.setattr(ing, "extract_enrichment", lambda *a, **k: {})

    class _NoopHttp:
        def close(self) -> None:
            pass

    class _ManyJobsAdapter:
        name = "greenhouse"
        completed_boards: set = set()

        def __init__(self, _slugs) -> None:
            pass

        def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
            for i in range(30):
                yield {
                    "title": f"Data Engineer {i}", "company": "acme",
                    "url": f"http://x/{i}", "location": "New York, NY",
                    "country": "us", "source_job_id": str(i), "_board_slug": "acme",
                }

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _ManyJobsAdapter})
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    try:
        ing._refresh_watchlist(_NewJobStore(), rel, 500, ["data"])
        assert per_job_calls["n"] <= ing._PER_JOB_FALLBACK_ABORT + 1, \
            "must abort the per-job loop, not call embed_job for all 30 jobs"
    finally:
        rel.close()


def test_refresh_skips_path_breaking_slug_for_any_ats(monkeypatch, caplog):
    """Defence in depth: a non-workday company whose slug contains a URL-path
    metacharacter (legacy row / manual DB write / bad seed) must be skipped
    before it reaches an adapter, same as the workday host-safety check."""
    built_with: list[list[dict]] = []

    class _SpyAdapter:
        name = "greenhouse"
        completed_boards: set = set()

        def __init__(self, slugs) -> None:  # noqa: ANN001
            built_with.append(slugs)

        def search(self, *a, **k):  # noqa: ANN002, ANN003
            return iter(())

    class _NoopHttp:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "CompliantHttpClient", lambda *a, **k: _NoopHttp())
    monkeypatch.setattr(ing, "_REFRESH_ADAPTER", {"greenhouse": _SpyAdapter})
    rel = DuckDBRelationalStore(":memory:")
    rel.upsert_company(Company(ats="greenhouse", slug="acme", name="Acme", enabled=True))
    rel.upsert_company(Company(ats="greenhouse", slug="acme/../evil", name="Bad", enabled=True))
    try:
        with caplog.at_level("WARNING"):
            ing._refresh_watchlist(_NewJobStore(), rel, 500, ["data"])
        passed_slugs = {s["token"] for group in built_with for s in group}
        assert passed_slugs == {"acme"}, "the path-breaking slug must not reach the adapter"
        assert any("refresh_skip_unsafe_company" in r.getMessage() for r in caplog.records)
    finally:
        rel.close()
