"""Parallel fetch phase of _run_ingestion: all sources land, errors isolate,
each worker gets its own http client, workers=1 stays sequential."""

from __future__ import annotations

import time

import pytest

from jobscout.config import settings
from jobscout.services import ingestion_service


class _FakeStore:
    """Weaviate stand-in: remembers upserts, everything is new."""

    def __init__(self):
        self.saved = []

    def get_by_id(self, job_id):
        return None

    def find_by_company(self, company, limit=50):
        return []

    def upsert(self, job, vector):
        self.saved.append(job)


class _FakeRelational:
    def __init__(self):
        self.runs = []
        self.finished = []

    def start_run(self, source):
        self.runs.append(source)

        class _R:
            id = f"run-{source}"

        return _R()

    def finish_run(self, run_id, **kw):
        self.finished.append((run_id, kw))

    def upsert_job_source(self, js):
        pass


class _Adapter:
    def __init__(self, name, titles, delay=0.0, explode=False):
        self.name = name
        self._titles = titles
        self._delay = delay
        self._explode = explode
        self.seen_http_ids = []

    def search(self, keywords, location, results_wanted, since, http):
        self.seen_http_ids.append(id(http))
        time.sleep(self._delay)
        if self._explode:
            raise RuntimeError("boom")
        for i, t in enumerate(self._titles):
            yield {
                "title": t,
                "company": f"{self.name}-co",
                "url": f"https://example.com/{self.name}/{i}",
                "location": "New York, NY",
                "description": None,
            }


@pytest.fixture
def _no_embed(monkeypatch):
    monkeypatch.setattr(ingestion_service, "embed_jobs_batch", lambda jobs: [[0.0] * 4 for _ in jobs])
    monkeypatch.setattr(ingestion_service, "llm_is_configured", lambda: False)
    monkeypatch.setattr(ingestion_service, "is_known_h1b_sponsor", lambda c: False)
    monkeypatch.setattr(ingestion_service, "is_everify_employer", lambda c: False)


def _run(adapters, monkeypatch, workers=4):
    monkeypatch.setattr(settings, "ingest_fetch_workers", workers)
    monkeypatch.setattr(settings, "export_after_ingest", False)
    monkeypatch.setattr(ingestion_service, "_load_sources_cfg", lambda: {"sources": {}})
    monkeypatch.setattr(ingestion_service, "_build_adapters", lambda cfg: adapters)
    store, rel = _FakeStore(), _FakeRelational()
    ingestion_service._run_ingestion(
        ["engineer"], None, 50, store, rel  # type: ignore[arg-type]
    )
    return store, rel


def test_all_sources_land_in_parallel(monkeypatch, _no_embed):
    adapters = [
        _Adapter("a", ["Engineer A1", "Engineer A2"], delay=0.05),
        _Adapter("b", ["Engineer B1"], delay=0.01),
        _Adapter("c", ["Engineer C1", "Engineer C2", "Engineer C3"]),
    ]
    store, rel = _run(adapters, monkeypatch, workers=4)
    assert len(store.saved) == 6
    assert sorted(rel.runs) == ["a", "b", "c"]
    # each adapter got its own client instance (no shared-session races)
    ids = [a.seen_http_ids[0] for a in adapters]
    assert len(set(ids)) == 3


def test_one_exploding_adapter_does_not_sink_the_rest(monkeypatch, _no_embed):
    adapters = [
        _Adapter("ok", ["Engineer OK"]),
        _Adapter("bad", ["never"], explode=True),
    ]
    store, rel = _run(adapters, monkeypatch, workers=4)
    assert [j.company for j in store.saved] == ["ok-co"]
    bad_finish = next(kw for rid, kw in rel.finished if rid == "run-bad")
    assert bad_finish["error"] and "boom" in bad_finish["error"]
    ok_finish = next(kw for rid, kw in rel.finished if rid == "run-ok")
    assert ok_finish["count_ingested"] == 1 and not ok_finish["error"]


def test_workers_one_processes_in_submission_order(monkeypatch, _no_embed):
    adapters = [_Adapter(n, [f"Engineer {n}"]) for n in ("first", "second", "third")]
    _, rel = _run(adapters, monkeypatch, workers=1)
    assert rel.runs == ["first", "second", "third"]


def test_profile_refill_source_set_includes_curated_feeds():
    """The For You refill must fetch curated new-grad feeds, not just ATS boards."""
    import inspect

    from jobscout.source_intelligence import CURATED_SOURCES, PRIMARY_SOURCES

    src = inspect.getsource(ingestion_service._profile_autofetch_and_clear)
    assert "CURATED_SOURCES" in src
    assert "simplify" in (PRIMARY_SOURCES | CURATED_SOURCES)


def test_prefilter_uses_verdict_role_families_not_categories():
    """BI Analyst must survive the ingest pre-filter for an analyst profile
    (the old derive_category gate dropped it; the verdict would recommend it)."""
    from jobscout.models import Job, UserProfile
    from jobscout.services.ingestion_service import _is_profile_candidate

    profile = UserProfile(label="t", target_titles=["data analyst"], seniority_max="junior")
    bi = Job(job_id="x1", source="greenhouse", title="Business Intelligence Analyst",
             url="https://e.com/1")
    assert _is_profile_candidate(bi, profile) is True
    nurse = Job(job_id="x2", source="workday", title="Registered Nurse",
                url="https://e.com/2")
    swe_profile = UserProfile(label="t2", target_titles=["software engineer"],
                              seniority_max="junior")
    pm = Job(job_id="x3", source="greenhouse", title="Product Manager", url="https://e.com/3")
    assert _is_profile_candidate(pm, swe_profile) is False  # both map, no overlap
    # Licensed/direct-care titles sit outside the family taxonomy but must NOT
    # ride fail-open into paid enrichment for a technical profile.
    assert _is_profile_candidate(nurse, profile) is False
    # ...unless the profile explicitly targets that occupation.
    nurse_profile = UserProfile(label="t3", target_titles=["registered nurse"])
    assert _is_profile_candidate(nurse, nurse_profile) is True


# ── Round 6 Sprint B: parallel LLM-enrichment path (enrich_workers) ───────────
# The enrich_workers ThreadPoolExecutor in _run_ingestion had no test routing
# >1 job through it (the _no_embed fixture forces llm_is_configured=False).

class _DescAdapter:
    """Adapter whose jobs carry a description so enrichment actually runs."""

    def __init__(self, name, titles):
        self.name = name
        self._titles = titles

    def search(self, keywords, location, results_wanted, since, http):
        for i, t in enumerate(self._titles):
            yield {
                "title": t, "company": f"{self.name}-co",
                "url": f"https://example.com/{self.name}/{i}",
                "location": "New York, NY", "country": "us",
                "description": f"JD for {t}",
            }


def _run_with_llm(adapters, monkeypatch, extract, enrich_workers=4, batch_calls=None):
    monkeypatch.setattr(settings, "ingest_fetch_workers", 4)
    monkeypatch.setattr(settings, "enrich_workers", enrich_workers)
    monkeypatch.setattr(settings, "export_after_ingest", False)
    monkeypatch.setattr(ingestion_service, "_load_sources_cfg", lambda: {"sources": {}})
    monkeypatch.setattr(ingestion_service, "_build_adapters", lambda cfg: adapters)
    monkeypatch.setattr(ingestion_service, "llm_is_configured", lambda: True)
    monkeypatch.setattr(ingestion_service, "extract_enrichment", extract)
    monkeypatch.setattr(ingestion_service, "is_known_h1b_sponsor", lambda c: False)
    monkeypatch.setattr(ingestion_service, "is_everify_employer", lambda c: False)

    def _embed(jobs):
        if batch_calls is not None:
            batch_calls.append(len(jobs))
        return [[0.0] * 4 for _ in jobs]

    monkeypatch.setattr(ingestion_service, "embed_jobs_batch", _embed)
    store, rel = _FakeStore(), _FakeRelational()
    ingestion_service._run_ingestion(["engineer"], None, 500, store, rel)  # type: ignore[arg-type]
    return store, rel


def test_parallel_enrichment_no_cross_apply_out_of_order(monkeypatch):
    """enrich_workers>=2, results returning out of submission order — each job
    must get ITS OWN enrichment result, never another job's."""
    import time

    titles = [f"Engineer {n}" for n in range(6)]

    def extract(title, company, description):
        # Invert completion order: "Engineer 0" finishes last.
        idx = int(title.split()[-1])
        time.sleep((6 - idx) * 0.01)
        return {"skills": [f"skill-for-{title}"], "seniority": "mid"}

    store, _ = _run_with_llm([_DescAdapter("a", titles)], monkeypatch, extract, enrich_workers=4)
    assert len(store.saved) == 6
    for job in store.saved:
        assert job.skills == [f"skill-for-{job.title}"], \
            f"{job.title} got the wrong job's enrichment result: {job.skills}"


def test_parallel_enrichment_keyed_by_identity_not_job_id_hash(monkeypatch):
    """The reason enrichment results are keyed on id(job) and NOT job.job_id:
    job_id = hash(company, title, city) is a DEDUP hash — two genuinely
    distinct postings (same title/company/city, different descriptions) collide
    to the same job_id. Keying on job_id would cross-apply one's result to the
    other. This gives two such jobs distinct enrichment results and asserts
    each keeps its own."""
    class _CollidingAdapter:
        name = "a"

        def search(self, keywords, location, results_wanted, since, http):
            for i in (0, 1):
                yield {
                    "title": "Data Engineer", "company": "acme-co",
                    "url": f"https://example.com/a/{i}",   # different URL → distinct posting
                    "location": "New York, NY", "country": "us",
                    "description": f"DISTINCT-JD-{i}",
                }

    def extract(title, company, description):
        # Result content is derived from the description, which differs per posting.
        return {"skills": [description.strip()], "seniority": "mid"}

    store, _ = _run_with_llm([_CollidingAdapter()], monkeypatch, extract, enrich_workers=2)
    # Both postings hash to the same job_id (same company/title/city) — prove it,
    # then prove each still got its OWN description-derived enrichment.
    assert len({j.job_id for j in store.saved}) == 1, "precondition: the two postings collide on job_id"
    got = sorted(j.skills[0] for j in store.saved)
    assert got == ["DISTINCT-JD-0", "DISTINCT-JD-1"], \
        f"job_id-keyed dict would cross-apply; got {got}"


def test_parallel_enrichment_mixed_success_and_failure(monkeypatch):
    """Some jobs' extract_enrichment raises EnrichmentError, others succeed —
    each outcome must land on the right job."""
    from jobscout.enrich import EnrichmentError

    titles = [f"Engineer {n}" for n in range(5)]

    def extract(title, company, description):
        if title in ("Engineer 1", "Engineer 3"):
            raise EnrichmentError("llm said no")
        return {"skills": [f"ok-{title}"], "seniority": "senior"}

    store, _ = _run_with_llm([_DescAdapter("a", titles)], monkeypatch, extract, enrich_workers=3)
    by_title = {j.title: j for j in store.saved}
    assert by_title["Engineer 1"].enrichment_status == "failed"
    assert by_title["Engineer 3"].enrichment_status == "failed"
    assert by_title["Engineer 2"].enrichment_status == "done"
    assert by_title["Engineer 2"].skills == ["ok-Engineer 2"]
    assert by_title["Engineer 0"].skills == ["ok-Engineer 0"]


def _embed_batch_counts(monkeypatch, delta):
    """Run _run_ingestion with (_EMBED_BATCH_SIZE + delta) jobs; return
    (batch_size, [non-zero embed batch sizes in call order])."""
    from jobscout.services.ingestion_service import _EMBED_BATCH_SIZE

    titles = [f"Engineer {i}" for i in range(_EMBED_BATCH_SIZE + delta)]
    batch_calls: list[int] = []
    _run_with_llm([_DescAdapter("a", titles)], monkeypatch,
                  lambda t, c, d: {"skills": [t], "seniority": "mid"},
                  enrich_workers=2, batch_calls=batch_calls)
    return _EMBED_BATCH_SIZE, [c for c in batch_calls if c]


def test_embed_batch_flush_below_boundary(monkeypatch):
    """N-1 jobs: no mid-loop flush — a single final flush of N-1."""
    size, calls = _embed_batch_counts(monkeypatch, -1)
    assert calls == [size - 1], f"expected one {size - 1} flush, got {calls}"


def test_embed_batch_flush_at_boundary(monkeypatch):
    """Exactly N jobs: one mid-loop flush of N, then the trailing _flush_pending
    no-ops on the now-empty buffer (no spurious 2nd batch call)."""
    size, calls = _embed_batch_counts(monkeypatch, 0)
    assert calls == [size], f"expected exactly one flush of {size}, got {calls}"


def test_embed_batch_flush_above_boundary(monkeypatch):
    """N+5 jobs: one full mid-loop flush of N, then a tail flush of 5."""
    size, calls = _embed_batch_counts(monkeypatch, 5)
    assert calls[0] == size, f"first flush should be exactly {size}, got {calls}"
    assert sum(calls) == size + 5
