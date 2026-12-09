"""Direct tests for the shared `_embed_and_upsert` ladder.

`_flush_pending` (ingestion) and `_flush_pending_embeds` (refresh) are now thin
wrappers over this one function — testing it directly is what stops the two
paths drifting again (Round 8 Sprint 1; the Round 7 MEDIUM bug was exactly such
a drift).
"""

from __future__ import annotations

import jobscout.services.ingestion_service as ing
from jobscout.embed import EmbeddingDimensionError, EmbeddingQuotaError
from jobscout.models import Job


class _Weav:
    def __init__(self) -> None:
        self.upserts: list[str] = []

    def upsert(self, job, vec) -> None:  # noqa: ANN001
        self.upserts.append(job.job_id)


class _Rel:
    def __init__(self) -> None:
        self.sources: list[tuple[str, str, str]] = []

    def upsert_job_source(self, js) -> None:  # noqa: ANN001
        self.sources.append((js.job_id, js.source, js.url))


def _job(i: int) -> Job:
    return Job(job_id=f"j{i}", source="greenhouse", title=f"Data Engineer {i}",
              url=f"http://x/{i}", company="Acme")


def _call(monkeypatch, jobs, *, batch=None, per_job=None, src_url=None):
    if batch is not None:
        monkeypatch.setattr(ing, "embed_jobs_batch", batch)
    if per_job is not None:
        monkeypatch.setattr(ing, "embed_job", per_job)
    w, r = _Weav(), _Rel()
    n_ing, n_fail, reason = ing._embed_and_upsert(
        jobs,
        source_url_of=src_url or (lambda j: (j.source, j.url)),
        log_prefix="test",
        weaviate_store=w,
        relational_store=r,
    )
    return n_ing, n_fail, reason, w, r


def test_batch_success(monkeypatch):
    jobs = [_job(0), _job(1), _job(2)]
    n_ing, n_fail, reason, w, r = _call(
        monkeypatch, jobs, batch=lambda specs: [[0.0] * 4 for _ in specs])
    assert (n_ing, n_fail, reason) == (3, 0, None)
    assert w.upserts == ["j0", "j1", "j2"] and len(r.sources) == 3


def test_quota_on_batch_stops_with_reason_nothing_upserted(monkeypatch):
    def boom(_specs):
        raise EmbeddingQuotaError("quota exhausted")
    n_ing, n_fail, reason, w, _ = _call(monkeypatch, [_job(0)], batch=boom)
    assert (n_ing, n_fail) == (0, 0) and reason == "quota exhausted"
    assert w.upserts == []


def test_dimension_error_on_batch_stops_not_per_job(monkeypatch):
    def boom(_specs):
        raise EmbeddingDimensionError("Gemini returned a 768-dim vector, expected 3072")
    hit = {"per_job": 0}

    def per_job(*a, **k):  # noqa: ANN002, ANN003
        hit["per_job"] += 1
        return [0.0] * 4
    n_ing, n_fail, reason, w, _ = _call(monkeypatch, [_job(0), _job(1)], batch=boom, per_job=per_job)
    assert (n_ing, n_fail) == (0, 0)
    assert reason and "768-dim" in reason
    assert hit["per_job"] == 0, "a dimension break must NOT trigger per-job fallback"
    assert w.upserts == []


def test_one_bad_description_falls_back_per_job_and_keeps_the_rest(monkeypatch):
    def batch_boom(_specs):
        raise RuntimeError("one bad description sank the batch")

    def per_job(title, *a, **k):  # noqa: ANN001, ANN002, ANN003
        if title == "Data Engineer 1":
            raise RuntimeError("bad description")
        return [0.0] * 4
    jobs = [_job(0), _job(1), _job(2)]
    n_ing, n_fail, reason, w, _ = _call(monkeypatch, jobs, batch=batch_boom, per_job=per_job)
    assert (n_ing, n_fail, reason) == (2, 1, None)   # not a stop
    assert w.upserts == ["j0", "j2"]


def test_per_job_fallback_aborts_on_a_failing_endpoint(monkeypatch):
    def batch_boom(_specs):
        raise RuntimeError("batch failed")

    def per_job_always_fails(*a, **k):  # noqa: ANN002, ANN003
        raise RuntimeError("endpoint down")
    jobs = [_job(i) for i in range(20)]
    n_ing, n_fail, reason, w, _ = _call(monkeypatch, jobs, batch=batch_boom, per_job=per_job_always_fails)
    assert n_ing == 0
    assert reason == "per-job embed fallback aborted (endpoint failing)"
    assert n_fail <= ing._PER_JOB_FALLBACK_ABORT, "must abort at the consecutive-failure threshold"


def test_source_url_of_overrides_job_fields(monkeypatch):
    # The ingestion wrapper passes the PRE-tiebreak (source, url); prove the
    # ladder records THAT, not job.source / job.url.
    jobs = [_job(0)]
    _, _, _, _, r = _call(
        monkeypatch, jobs,
        batch=lambda specs: [[0.0] * 4 for _ in specs],
        src_url=lambda j: ("linkedin", "http://origin/0"),
    )
    assert r.sources == [("j0", "linkedin", "http://origin/0")]


def test_empty_jobs_is_a_noop(monkeypatch):
    n_ing, n_fail, reason, w, r = _call(monkeypatch, [], batch=lambda s: [])
    assert (n_ing, n_fail, reason) == (0, 0, None) and w.upserts == [] and r.sources == []


def test_write_failure_on_batch_success_path_is_isolated_not_a_stop(monkeypatch):
    """Round 8 F-review: a Weaviate/DuckDB write failure inside the
    batch-success upsert loop used to be unguarded — it propagated past the
    wrapper's `pending.clear()`, so already-upserted jobs got silently
    re-embedded on the next flush. Must now: count as a failure, keep going,
    NOT treat it as a stop-the-run condition."""
    class _FlakyWeav(_Weav):
        def upsert(self, job, vec) -> None:  # noqa: ANN001
            if job.job_id == "j1":
                raise RuntimeError("weaviate write blew up")
            super().upsert(job, vec)

    jobs = [_job(0), _job(1), _job(2)]
    monkeypatch.setattr(ing, "embed_jobs_batch", lambda specs: [[0.0] * 4 for _ in specs])
    w, r = _FlakyWeav(), _Rel()
    n_ing, n_fail, reason = ing._embed_and_upsert(
        jobs, source_url_of=lambda j: (j.source, j.url), log_prefix="test",
        weaviate_store=w, relational_store=r,
    )
    assert (n_ing, n_fail, reason) == (2, 1, None)
    assert w.upserts == ["j0", "j2"]


def test_write_failure_in_per_job_fallback_is_isolated(monkeypatch):
    """Same isolation, but through the per-job fallback path (embed succeeds,
    the WRITE fails) — must not be confused with an embed-provider failure and
    must not trip the embed-outage abort counters."""
    class _FlakyWeav(_Weav):
        def upsert(self, job, vec) -> None:  # noqa: ANN001
            if job.job_id == "j1":
                raise RuntimeError("weaviate write blew up")
            super().upsert(job, vec)

    jobs = [_job(0), _job(1), _job(2)]
    monkeypatch.setattr(ing, "embed_jobs_batch", lambda _specs: (_ for _ in ()).throw(RuntimeError("bad batch")))
    monkeypatch.setattr(ing, "embed_job", lambda *a, **k: [0.0] * 4)
    w, r = _FlakyWeav(), _Rel()
    n_ing, n_fail, reason = ing._embed_and_upsert(
        jobs, source_url_of=lambda j: (j.source, j.url), log_prefix="test",
        weaviate_store=w, relational_store=r,
    )
    assert (n_ing, n_fail, reason) == (2, 1, None)
    assert w.upserts == ["j0", "j2"]
