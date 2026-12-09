"""Tests for projecting cap-exempt employers into the company registry, so
"Get companies" (the watchlist refresh) covers them — including Workday."""

from __future__ import annotations

from jobscout.models import Company
from jobscout.relational import DuckDBRelationalStore
from jobscout.services.ingestion_service import _REFRESH_ADAPTER
from jobscout.services.registry import (
    register_cap_exempt_companies,
    register_configured_companies,
)

_CFG = {
    "sources": {
        "greenhouse": {"companies": [
            {"token": "mozilla", "type": "nonprofit"},
            {"token": "stripe"},  # for-profit → excluded
        ]},
        "workable": {"accounts": [{"token": "braven", "type": "nonprofit"}]},
        "workday": {"tenants": [
            {"tenant": "umd", "region": "wd1", "site": "UMCP",
             "type": "university", "name": "University of Maryland"},
        ]},
    }
}


def test_sync_creates_capexempt_rows_only():
    r = DuckDBRelationalStore(":memory:")
    try:
        n = register_cap_exempt_companies(r, _CFG)
        assert n == 3  # mozilla, braven, umd (NOT stripe)
        rows = {(c.ats, c.slug): c for c in r.list_companies()}
        assert ("greenhouse", "mozilla") in rows
        assert ("workable", "braven") in rows
        assert ("workday", "umd") in rows
        assert ("greenhouse", "stripe") not in rows  # for-profit not synced
        assert rows[("greenhouse", "mozilla")].employer_type == "nonprofit"
        assert rows[("greenhouse", "mozilla")].cap_exempt_hint == "likely"
    finally:
        r.close()


def test_workday_row_keeps_region_site_name():
    r = DuckDBRelationalStore(":memory:")
    try:
        register_cap_exempt_companies(r, _CFG)
        umd = r.get_company("workday", "umd")
        assert umd is not None
        assert umd.region == "wd1" and umd.site == "UMCP"
        assert umd.name == "University of Maryland"
        assert umd.employer_type == "university"
    finally:
        r.close()


def test_idempotent():
    r = DuckDBRelationalStore(":memory:")
    try:
        register_cap_exempt_companies(r, _CFG)
        register_cap_exempt_companies(r, _CFG)  # again
        umd = [c for c in r.list_companies() if c.slug == "umd"]
        assert len(umd) == 1  # keyed by (ats, slug) — no duplicate
    finally:
        r.close()


def test_refresh_adapter_covers_workday_and_workable():
    # "Get companies" can now build these adapters for cap-exempt refresh.
    for ats in (
        "greenhouse", "lever", "ashby", "workable", "workday", "recruitee",
        "smartrecruiters", "breezy", "teamtailor", "personio", "trakstar_hire",
        "polymer",
    ):
        assert ats in _REFRESH_ADAPTER


def test_region_site_roundtrip_upsert():
    r = DuckDBRelationalStore(":memory:")
    try:
        r.upsert_company(Company(ats="workday", slug="cornell", name="Cornell University",
                                 employer_type="university", region="wd1", site="cornellCareerPage"))
        c = r.get_company("workday", "cornell")
        assert c is not None and c.region == "wd1" and c.site == "cornellCareerPage"
    finally:
        r.close()


def test_configured_registry_includes_for_profit_sources_and_direct_targets():
    cfg = {
        "sources": {
            "greenhouse": {"companies": [
                {"token": "stripe", "display_name": "Stripe"},
            ]},
            "smartrecruiters": {"companies": [
                {"token": "NBCUniversal3", "type": "for_profit"},
            ]},
            "workday": {"tenants": [
                {"tenant": "abbott", "region": "wd5", "site": "abbottcareers",
                 "type": "for_profit", "name": "Abbott"},
            ]},
        },
        "company_targets": [
            {
                "ats": "none", "slug": "marquette-university",
                "name": "Marquette University", "employer_type": "university",
                "careers_url": "https://employment.marquette.edu/",
                "enabled": False, "direct_apply_only": True,
            },
            {
                "ats": "greenhouse", "slug": "stripe", "name": "Stripe, Inc.",
                "careers_url": "https://job-boards.greenhouse.io/stripe",
                "tier": "Mid-Size Tech",
            },
        ],
    }
    r = DuckDBRelationalStore(":memory:")
    try:
        count = register_configured_companies(r, cfg)
        assert count == 4
        assert r.get_company("greenhouse", "stripe").name == "Stripe, Inc."
        assert r.get_company("smartrecruiters", "NBCUniversal3") is not None
        abbott = r.get_company("workday", "abbott")
        assert abbott is not None and abbott.region == "wd5"
        marquette = r.get_company("none", "marquette-university")
        assert marquette is not None and marquette.direct_apply_only is True
        assert marquette.enabled is False
    finally:
        r.close()


def test_bulk_upsert_spans_chunks_and_last_write_wins():
    """upsert_companies writes >1 chunk and keeps the LAST entry for a repeated key,
    matching what sequential per-row upserts would have produced."""
    r = DuckDBRelationalStore(":memory:")
    try:
        rows = [Company(ats="greenhouse", slug=f"co{i}", name=f"Co {i}") for i in range(2500)]
        rows.append(Company(ats="greenhouse", slug="co7", name="Renamed Seven"))
        assert r.upsert_companies(rows) == 2500
        assert len(r.list_companies(ats="greenhouse")) == 2500
        seven = r.get_company("greenhouse", "co7")
        assert seven is not None and seven.name == "Renamed Seven"
        # A second pass updates in place rather than duplicating.
        r.upsert_companies([Company(ats="greenhouse", slug="co0", name="Zero v2")])
        zero = r.get_company("greenhouse", "co0")
        assert zero is not None and zero.name == "Zero v2"
        assert len(r.list_companies(ats="greenhouse")) == 2500
    finally:
        r.close()
