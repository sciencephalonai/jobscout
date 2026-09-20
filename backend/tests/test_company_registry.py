"""Tests for the company registry (DuckDB companies table + CRUD)."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from jobscout.models import Company
from jobscout.relational import DuckDBRelationalStore


@pytest.fixture()
def store():
    path = Path(tempfile.mktemp(suffix=".duckdb"))
    s = DuckDBRelationalStore(db_path=str(path))
    yield s
    s.close()
    path.unlink(missing_ok=True)


def test_upsert_and_get(store):
    store.upsert_company(Company(slug="stripe", ats="greenhouse", name="Stripe",
                                 tier="Mid-Size Tech", open_roles=483, known_h1b_sponsor=True))
    c = store.get_company("greenhouse", "stripe")
    assert c is not None
    assert c.name == "Stripe" and c.open_roles == 483 and c.known_h1b_sponsor is True


def test_upsert_is_idempotent_update(store):
    store.upsert_company(Company(slug="ramp", ats="ashby", name="Ramp", open_roles=100))
    store.upsert_company(Company(slug="ramp", ats="ashby", name="Ramp", open_roles=111))
    assert store.get_company("ashby", "ramp").open_roles == 111
    assert len(store.list_companies()) == 1  # not duplicated


def test_filters(store):
    store.upsert_company(Company(slug="stripe", ats="greenhouse", name="Stripe",
                                 tier="Mid-Size Tech", known_h1b_sponsor=True, enabled=True))
    store.upsert_company(Company(slug="amazon", ats="none", name="Amazon",
                                 tier="FAANG + Top Tech", direct_apply_only=True, enabled=False))
    assert [c.name for c in store.list_companies(tier="FAANG + Top Tech")] == ["Amazon"]
    assert [c.name for c in store.list_companies(h1b_sponsor=True)] == ["Stripe"]
    assert [c.name for c in store.list_companies(direct_apply_only=True)] == ["Amazon"]
    # enabled_companies = reachable watchlist only
    assert [c.name for c in store.enabled_companies()] == ["Stripe"]


def test_touch_updates_open_roles_and_last_checked(store):
    store.upsert_company(Company(slug="x", ats="lever", name="X", open_roles=0))
    assert store.get_company("lever", "x").last_checked is None
    store.touch_company("lever", "x", 42)
    c = store.get_company("lever", "x")
    assert c.open_roles == 42 and c.last_checked is not None


def test_smartrecruiters_company_roundtrip(store):
    store.upsert_company(Company(
        slug="NBCUniversal3", ats="smartrecruiters", name="NBCUniversal",
    ))
    company = store.get_company("smartrecruiters", "NBCUniversal3")
    assert company is not None and company.name == "NBCUniversal"


# --- Round 6: network-safety validation lives at the POST boundary, not the model ---

def test_validate_company_network_safety_cases():
    from jobscout.models import validate_company_network_safety as v

    # A real registered Greenhouse slug has a dot — must still pass (slug is a
    # URL path segment for non-Workday, never a host).
    assert v(Company(slug="super.com", ats="greenhouse", name="Super.com")) is None
    assert v(Company(slug="citi", ats="workday", name="Citi",
                     region="wd1", site="CitiCareers")) is None

    # Workday slug/region build an outbound HOST — a dot escapes it.
    assert v(Company(slug="e.vil", ats="workday", name="E", region="wd1")) is not None
    assert v(Company(slug="citi", ats="workday", name="C", region="wd1.evil")) is not None
    # site + any slug feed a request PATH — no /?#.
    assert v(Company(slug="citi", ats="workday", name="C", region="wd1", site="a/../b")) is not None
    assert v(Company(slug="a/b", ats="greenhouse", name="X")) is not None


def test_company_model_hydration_never_raises_on_odd_values():
    """The validators must NOT be on the model — every DuckDB row is rebuilt
    through Company(...), and a legacy row with an unexpected char would then
    crash list_companies() / the whole refresh on read."""
    c = Company(slug="weird/slug", ats="greenhouse", name="X", region="odd.value", site="a/b?c")
    assert c.slug == "weird/slug" and c.region == "odd.value"  # constructed fine


def test_post_companies_rejects_host_breaking_workday_region(store):
    from fastapi.testclient import TestClient

    import jobscout.api.main as main
    main.app.state.relational_store = store
    client = TestClient(main.app)
    r = client.post("/api/companies", json={
        "slug": "citi", "ats": "workday", "name": "Citi", "region": "wd1.attacker",
    })
    assert r.status_code == 422
    assert "host" in r.json()["detail"].lower()


# --- Round 10 S1: the add-a-company trust boundary now live-probes before accepting ---

def _client(store):
    from fastapi.testclient import TestClient

    import jobscout.api.main as main
    main.app.state.relational_store = store
    return TestClient(main.app)


def test_post_companies_rejects_a_slug_with_no_live_jobs(store, monkeypatch):
    """Round 8's finding, fixed properly: a syntactically-valid but made-up
    slug/region/site must be rejected, not silently accepted with a 404
    board nobody will ever notice."""
    import jobscout.api.main as main
    monkeypatch.setattr(main, "_probe_ats_slug",
                         lambda **kw: {"valid": False, "error": "HTTP 404"})
    r = _client(store).post("/api/companies", json={
        "slug": "not-a-real-company", "ats": "greenhouse", "name": "Fake Co",
    })
    assert r.status_code == 422
    assert "verify" in r.json()["detail"].lower()
    assert store.get_company("greenhouse", "not-a-real-company") is None


def test_post_companies_accepts_a_verified_slug(store, monkeypatch):
    """Behavior-preservation: a real, live slug is still accepted normally."""
    import jobscout.api.main as main
    monkeypatch.setattr(main, "_probe_ats_slug",
                         lambda **kw: {"valid": True, "job_count": 5, "sample_title": "x"})
    r = _client(store).post("/api/companies", json={
        "slug": "realco", "ats": "greenhouse", "name": "Real Co",
    })
    assert r.status_code == 200
    assert store.get_company("greenhouse", "realco") is not None


def test_post_companies_probe_runs_off_the_event_loop(store, monkeypatch):
    """S1-review fix: a blocking `requests` call inside an `async def`
    handler freezes the whole event loop for its duration unless routed
    through `run_in_threadpool`. Prove it's actually offloaded — patch
    `run_in_threadpool` itself and assert `_probe_ats_slug` is what gets
    handed to it, not called directly on the loop."""
    import jobscout.api.main as main

    calls: list[tuple] = []

    async def fake_run_in_threadpool(fn, *a, **kw):
        calls.append((fn, kw))
        return {"valid": True, "job_count": 1, "sample_title": "x"}

    monkeypatch.setattr(main, "run_in_threadpool", fake_run_in_threadpool)
    r = _client(store).post("/api/companies", json={
        "slug": "realco2", "ats": "greenhouse", "name": "Real Co 2",
    })
    assert r.status_code == 200
    assert len(calls) == 1
    assert calls[0][0] is main._probe_ats_slug


def test_post_companies_skips_probe_for_direct_apply_only(store, monkeypatch):
    """A direct_apply_only company (FAANG/Oracle/etc.) is deliberately
    unreachable by design — probing it would always fail, so it must not be
    blocked on one."""
    import jobscout.api.main as main

    def trip_wire(**kw):
        raise AssertionError("_probe_ats_slug called for a direct_apply_only company")

    monkeypatch.setattr(main, "_probe_ats_slug", trip_wire)
    r = _client(store).post("/api/companies", json={
        "slug": "amazon", "ats": "none", "name": "Amazon", "direct_apply_only": True,
    })
    assert r.status_code == 200
    assert store.get_company("none", "amazon") is not None


def test_post_companies_skips_probe_for_unsupported_ats(store, monkeypatch):
    """workable/recruitee have no live-probe support (same limitation
    /api/companies/validate already documents) — must not block a
    legitimate add for a gap in probe coverage."""
    import jobscout.api.main as main

    def trip_wire(**kw):
        raise AssertionError("_probe_ats_slug called for an unsupported ATS")

    monkeypatch.setattr(main, "_probe_ats_slug", trip_wire)
    r = _client(store).post("/api/companies", json={
        "slug": "someco", "ats": "workable", "name": "Some Co",
    })
    assert r.status_code == 200
    assert store.get_company("workable", "someco") is not None


def test_post_companies_skips_reprobe_on_metadata_only_update(store, monkeypatch):
    """S1-review fix: updating an already-registered company (e.g. flipping
    `enabled`) must NOT re-probe when slug/region/site are unchanged — a
    harmless edit shouldn't cost a network round-trip or newly fail on a
    transient vendor outage that has nothing to do with the edit."""
    import jobscout.api.main as main
    store.upsert_company(Company(slug="realco", ats="greenhouse", name="Real Co", enabled=True))

    def trip_wire(**kw):
        raise AssertionError("_probe_ats_slug called for a metadata-only update")

    monkeypatch.setattr(main, "_probe_ats_slug", trip_wire)
    r = _client(store).post("/api/companies", json={
        "slug": "realco", "ats": "greenhouse", "name": "Real Co", "enabled": False,
    })
    assert r.status_code == 200
    assert r.json()["already_existed"] is True
    assert store.get_company("greenhouse", "realco").enabled is False


def test_post_companies_reprobes_when_region_or_site_actually_changes(store, monkeypatch):
    """A real correction to region/site on an existing Workday company must
    still be verified — this is exactly the case the original Round 8
    finding was about."""
    import jobscout.api.main as main
    store.upsert_company(Company(slug="citi", ats="workday", name="Citi",
                                 region="wd1", site="External"))
    calls = {"n": 0}

    def counting_probe(**kw):
        calls["n"] += 1
        return {"valid": False, "error": "HTTP 404"}

    monkeypatch.setattr(main, "_probe_ats_slug", counting_probe)
    r = _client(store).post("/api/companies", json={
        "slug": "citi", "ats": "workday", "name": "Citi",
        "region": "wd5", "site": "CitiCareers",
    })
    assert r.status_code == 422
    assert calls["n"] == 1


# --- Breezy HR: added following the same live-verification + URL-parsing
# pattern as every other simple public-API ATS (Lever/Rippling/SmartRecruiters) ---

class _FakeBreezyResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def test_probe_ats_slug_breezy_valid(monkeypatch):
    import jobscout.api.main as main

    def fake_get(url, timeout=8, headers=None):
        assert "acme.breezy.hr/json" in url
        return _FakeBreezyResponse([{"id": "1", "name": "Director of Finance"}])

    monkeypatch.setattr("requests.get", fake_get)
    result = main._probe_ats_slug(ats="breezy", slug="acme")
    assert result["valid"] is True
    assert result["job_count"] == 1
    assert result["sample_title"] == "Director of Finance"


def test_probe_ats_slug_breezy_no_jobs(monkeypatch):
    import jobscout.api.main as main

    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeBreezyResponse([]))
    result = main._probe_ats_slug(ats="breezy", slug="acme")
    assert result["valid"] is True
    assert result["job_count"] == 0
    assert result["sample_title"] is None


def test_probe_ats_slug_breezy_404(monkeypatch):
    import jobscout.api.main as main

    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeBreezyResponse(None, status_code=404))
    result = main._probe_ats_slug(ats="breezy", slug="not-a-real-company")
    assert result["valid"] is False


def test_parse_company_url_breezy_posting_and_root():
    import jobscout.api.main as main

    parsed = main.parse_company_url("https://sandbox.breezy.hr/p/fe21a80b0ca2-director-of-finance")
    assert parsed == {"ats": "breezy", "slug": "sandbox"}

    parsed_root = main.parse_company_url("https://sandbox.breezy.hr")
    assert parsed_root == {"ats": "breezy", "slug": "sandbox"}


def test_parse_company_url_non_breezy_unaffected():
    import jobscout.api.main as main

    # A domain that merely CONTAINS "breezy" must not false-positive-match.
    assert main.parse_company_url("https://notbreezy.hr/careers") is None
    assert main.parse_company_url("https://jobs.lever.co/acme") == {"ats": "lever", "slug": "acme"}


def test_post_companies_breezy_end_to_end(store, monkeypatch):
    """A Breezy company add is live-verified the same as every other
    supported ATS (Round 10 S1's gate) — full round trip through the real
    endpoint, not just the probe function in isolation."""
    import jobscout.api.main as main

    monkeypatch.setattr(main, "_probe_ats_slug",
                         lambda **kw: {"valid": True, "job_count": 3, "sample_title": "x"})
    r = _client(store).post("/api/companies", json={
        "slug": "sandbox", "ats": "breezy", "name": "Sandbox",
    })
    assert r.status_code == 200
    saved = store.get_company("breezy", "sandbox")
    assert saved is not None
    assert saved.careers_url == "https://sandbox.breezy.hr"


# --- Teamtailor / Personio / Trakstar Hire / Polymer: added following the
# same live-verification + URL-parsing pattern as Breezy above ---

class _FakeXmlResponse:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


def test_probe_ats_slug_teamtailor_valid(monkeypatch):
    import jobscout.api.main as main

    def fake_get(url, timeout=8, headers=None):
        assert "acme.teamtailor.com/jobs.json" in url
        return _FakeBreezyResponse({"items": [{"id": "1", "title": "Engineer"}]})

    monkeypatch.setattr("requests.get", fake_get)
    result = main._probe_ats_slug(ats="teamtailor", slug="acme")
    assert result["valid"] is True
    assert result["job_count"] == 1
    assert result["sample_title"] == "Engineer"


def test_probe_ats_slug_teamtailor_404(monkeypatch):
    import jobscout.api.main as main

    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeBreezyResponse(None, status_code=404))
    assert main._probe_ats_slug(ats="teamtailor", slug="not-a-real-company")["valid"] is False


def test_probe_ats_slug_personio_valid(monkeypatch):
    import jobscout.api.main as main

    xml = "<workzag-jobs><position><id>1</id><name>Engineer</name></position></workzag-jobs>"

    def fake_get(url, timeout=8, headers=None):
        assert "acme.jobs.personio.de/xml" in url
        return _FakeXmlResponse(xml)

    monkeypatch.setattr("requests.get", fake_get)
    result = main._probe_ats_slug(ats="personio", slug="acme")
    assert result["valid"] is True
    assert result["job_count"] == 1
    assert result["sample_title"] == "Engineer"


def test_probe_ats_slug_personio_404(monkeypatch):
    import jobscout.api.main as main

    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeXmlResponse("", status_code=404))
    assert main._probe_ats_slug(ats="personio", slug="not-a-real-company")["valid"] is False


def test_probe_ats_slug_trakstar_hire_valid(monkeypatch):
    import jobscout.api.main as main

    def fake_get(url, timeout=8, headers=None):
        assert "client_name=acme" in url
        return _FakeBreezyResponse({"meta": {"total": 1}, "objects": [{"id": "1", "title": "Engineer"}]})

    monkeypatch.setattr("requests.get", fake_get)
    result = main._probe_ats_slug(ats="trakstar_hire", slug="acme")
    assert result["valid"] is True
    assert result["job_count"] == 1
    assert result["sample_title"] == "Engineer"


def test_probe_ats_slug_trakstar_hire_404(monkeypatch):
    import jobscout.api.main as main

    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeBreezyResponse(None, status_code=404))
    assert main._probe_ats_slug(ats="trakstar_hire", slug="not-a-real-company")["valid"] is False


def test_probe_ats_slug_polymer_valid(monkeypatch):
    import jobscout.api.main as main

    def fake_get(url, timeout=8, headers=None):
        assert "organizations/acme/jobs" in url
        return _FakeBreezyResponse({"meta": {"total": 1}, "items": [{"id": 1, "title": "Engineer"}]})

    monkeypatch.setattr("requests.get", fake_get)
    result = main._probe_ats_slug(ats="polymer", slug="acme")
    assert result["valid"] is True
    assert result["job_count"] == 1
    assert result["sample_title"] == "Engineer"


def test_probe_ats_slug_polymer_404(monkeypatch):
    import jobscout.api.main as main

    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeBreezyResponse(None, status_code=404))
    assert main._probe_ats_slug(ats="polymer", slug="not-a-real-company")["valid"] is False


def test_parse_company_url_teamtailor_posting_and_root():
    import jobscout.api.main as main

    parsed = main.parse_company_url("https://acme.teamtailor.com/jobs/1-engineer")
    assert parsed == {"ats": "teamtailor", "slug": "acme"}
    assert main.parse_company_url("https://acme.teamtailor.com") == {"ats": "teamtailor", "slug": "acme"}


def test_parse_company_url_personio_posting_and_root():
    import jobscout.api.main as main

    parsed = main.parse_company_url("https://acme.jobs.personio.de/job/1834171")
    assert parsed == {"ats": "personio", "slug": "acme"}
    assert main.parse_company_url("https://acme.jobs.personio.de") == {"ats": "personio", "slug": "acme"}


def test_parse_company_url_trakstar_hire_posting_and_root():
    import jobscout.api.main as main

    parsed = main.parse_company_url("https://acme.hire.trakstar.com/jobs/fk0xza5/")
    assert parsed == {"ats": "trakstar_hire", "slug": "acme"}
    assert main.parse_company_url("https://acme.hire.trakstar.com") == {"ats": "trakstar_hire", "slug": "acme"}


def test_parse_company_url_polymer_posting_and_root():
    import jobscout.api.main as main

    parsed = main.parse_company_url("https://jobs.polymer.co/acme/30084")
    assert parsed == {"ats": "polymer", "slug": "acme"}
    assert main.parse_company_url("https://jobs.polymer.co/acme") == {"ats": "polymer", "slug": "acme"}


def test_parse_company_url_new_ats_domains_dont_cross_match():
    import jobscout.api.main as main

    # Each new pattern must not accidentally swallow a DIFFERENT ATS's URL,
    # and a lookalike-but-wrong domain must not false-positive.
    assert main.parse_company_url("https://acme.personio.de/careers") is None  # missing ".jobs."
    assert main.parse_company_url("https://not-trakstar.com/jobs") is None
    assert main.parse_company_url("https://jobs.lever.co/acme") == {"ats": "lever", "slug": "acme"}


def test_post_companies_teamtailor_personio_trakstar_polymer_end_to_end(store, monkeypatch):
    """Same live-verification round trip as Breezy's own end-to-end test,
    for all 4 new ATS types."""
    import jobscout.api.main as main

    monkeypatch.setattr(main, "_probe_ats_slug",
                         lambda **kw: {"valid": True, "job_count": 3, "sample_title": "x"})
    cases = [
        ("teamtailor", "acme", "https://acme.teamtailor.com"),
        ("personio", "acme", "https://acme.jobs.personio.de"),
        ("trakstar_hire", "acme", "https://acme.hire.trakstar.com"),
        ("polymer", "acme", "https://jobs.polymer.co/acme"),
    ]
    for ats, slug, expected_url in cases:
        r = _client(store).post("/api/companies", json={
            "slug": slug, "ats": ats, "name": ats.title(),
        })
        assert r.status_code == 200, (ats, r.text)
        saved = store.get_company(ats, slug)
        assert saved is not None
        assert saved.careers_url == expected_url
