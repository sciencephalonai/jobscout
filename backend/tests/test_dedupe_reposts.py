"""Unit test for near-duplicate repost collapse (api.main._dedupe_jobs)."""

from __future__ import annotations

from jobscout.api.main import _dedupe_jobs
from jobscout.models import Job


def _job(jid, source, title, company):  # noqa: ANN001, ANN202
    return Job(job_id=jid, source=source, title=title, url=f"http://x/{jid}", company=company)


def test_collapses_same_role_keeps_authoritative_source():
    jobs = [
        _job("a", "jobspy", "Data Engineer (Remote)", "Acme Inc"),
        _job("b", "greenhouse", "Data Engineer", "Acme"),
        _job("c", "lever", "ML Engineer", "Beta"),
    ]
    out = _dedupe_jobs(jobs)
    assert len(out) == 2
    de = next(j for j in out if "Data Engineer" in j.title)
    assert de.source == "greenhouse"          # most authoritative wins over jobspy
    assert de.duplicate_count == 1
    assert de.also_on == ["jobspy"]


def test_distinct_roles_untouched():
    jobs = [
        _job("a", "greenhouse", "Backend Engineer", "Acme"),
        _job("b", "greenhouse", "Frontend Engineer", "Acme"),
    ]
    out = _dedupe_jobs(jobs)
    assert len(out) == 2
    assert all(j.duplicate_count == 0 for j in out)


def test_collapses_fuzzy_title_variant_same_company():
    """Cosmetic phrasing differences beyond normalize_title's own pass
    (whitespace/casing/punctuation) — e.g. "Sr." vs "Senior" — still collapse
    within the same company."""
    jobs = [
        _job("a", "jobspy", "Sr. Software Engineer", "Acme"),
        _job("b", "greenhouse", "Senior Software Engineer", "Acme"),
    ]
    out = _dedupe_jobs(jobs)
    assert len(out) == 1
    assert out[0].source == "greenhouse"
    assert out[0].duplicate_count == 1


def test_fuzzy_title_never_merges_across_different_companies():
    """Company match stays exact even when titles are near-identical — two
    real companies with similar postings must never collapse into one."""
    jobs = [
        _job("a", "greenhouse", "Software Engineer", "Acme Inc"),
        _job("b", "greenhouse", "Software Engineer", "Acme Robotics"),
    ]
    out = _dedupe_jobs(jobs)
    assert len(out) == 2
    assert all(j.duplicate_count == 0 for j in out)


def test_pathologically_long_identical_titles_still_collapse():
    """Regression: the exact-equality fast path must be length-capped the
    same as the fuzzy-ratio fallback. Titles this long never occur in real
    data — the cap exists to bound cost against a malformed/adversarial
    source sending many huge identical titles for one company; this proves
    that path still collapses correctly instead of silently skipping the cap."""
    long_title = "Senior Software Engineer " * 50  # far past the 200-char cap
    jobs = [
        _job("a", "jobspy", long_title, "Acme"),
        _job("b", "greenhouse", long_title, "Acme"),
    ]
    out = _dedupe_jobs(jobs)
    assert len(out) == 1
    assert out[0].duplicate_count == 1
