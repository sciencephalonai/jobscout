"""`careers_url_for` — the single careers-page-URL builder shared by
`services/registry.py` and `api/main.py` (Round 8 S2; previously two
hand-maintained copies that had drifted: the api/main.py one used a wrong
subdomain for smartrecruiters and never had a workable case at all)."""

from __future__ import annotations

from jobscout.services.registry import careers_url_for


def test_every_slug_ats_matches_its_own_adapters_base_url():
    # Cross-checked against each adapter module's own base/public URL.
    assert careers_url_for("greenhouse", "acme") == "https://job-boards.greenhouse.io/acme"
    assert careers_url_for("lever", "acme") == "https://jobs.lever.co/acme"
    assert careers_url_for("ashby", "acme") == "https://jobs.ashbyhq.com/acme"
    assert careers_url_for("workable", "acme") == "https://apply.workable.com/acme"
    assert careers_url_for("rippling", "acme") == "https://ats.rippling.com/acme/jobs"
    assert careers_url_for("recruitee", "acme") == "https://acme.recruitee.com"
    # adapters/smartrecruiters.py's _PUBLIC_URL is jobs.smartrecruiters.com, NOT
    # careers.smartrecruiters.com — the api/main.py copy had this wrong.
    assert careers_url_for("smartrecruiters", "acme") == "https://jobs.smartrecruiters.com/acme"


def test_workday_uses_region_and_site_with_defaults():
    assert (careers_url_for("workday", "acme", "wd5", "AcmeCareers")
            == "https://acme.wd5.myworkdayjobs.com/AcmeCareers")
    assert (careers_url_for("workday", "acme", None, None)
            == "https://acme.wd1.myworkdayjobs.com/External")


def test_unknown_ats_returns_none_not_a_crash():
    assert careers_url_for("none", "acme") is None
    assert careers_url_for("oracle", "acme") is None
