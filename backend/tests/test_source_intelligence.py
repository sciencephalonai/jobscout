"""Source provenance must agree across deduplication and UI responses."""

from jobscout.models import Job
from jobscout.source_intelligence import source_authority, source_kind, source_label


def test_primary_ats_is_classified_as_direct() -> None:
    assert source_kind("greenhouse") == "primary"
    assert source_authority("greenhouse") < source_authority("adzuna")
    assert source_label("greenhouse") == "Direct employer ATS"


def test_job_exposes_provenance_and_greenhouse_date_semantics() -> None:
    job = Job(
        job_id="source-test",
        source="greenhouse",
        title="Data Engineer",
        company="Example University",
        url="https://boards.greenhouse.io/example/jobs/1",
    )
    assert job.source_kind == "primary"
    assert job.freshness_kind == "updated"


def test_estimated_date_is_never_presented_as_posted() -> None:
    job = Job(
        job_id="estimated-test",
        source="lever",
        title="Data Engineer",
        url="https://jobs.lever.co/example/1",
        posted_date_est=True,
    )
    assert job.freshness_kind == "estimated"


def test_academic_titles_frontend_backend_lists_agree() -> None:
    """ACADEMIC_TIER1_TITLES is hand-mirrored in TopNav.tsx (the frontend sends
    it as extra search terms for cap-exempt profiles). The two literals must
    stay identical — a silent drift changes what the two search paths cover."""
    import re
    from pathlib import Path

    from jobscout.source_intelligence import ACADEMIC_TIER1_TITLES

    tsx = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "TopNav.tsx").read_text()
    m = re.search(r"const ACADEMIC_TIER1_TITLES = \[(.*?)\]", tsx, re.DOTALL)
    assert m, "could not find ACADEMIC_TIER1_TITLES in TopNav.tsx"
    frontend_titles = tuple(re.findall(r"'([^']+)'", m.group(1)))
    assert frontend_titles == tuple(ACADEMIC_TIER1_TITLES), (
        "TopNav.tsx ACADEMIC_TIER1_TITLES has drifted from source_intelligence.py:\n"
        f"  backend : {list(ACADEMIC_TIER1_TITLES)}\n"
        f"  frontend: {list(frontend_titles)}"
    )
