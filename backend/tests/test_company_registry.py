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
