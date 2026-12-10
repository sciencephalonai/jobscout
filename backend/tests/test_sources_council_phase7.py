"""Council phase-7 regression tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import yaml

from jobscout.services.ats_parse import parse_ats_url
from jobscout.services.discovered_yaml import append_discovered_entries
from jobscout.services.safe_careers_fetch import (
    assert_public_http_url,
    fetch_careers_html,
    reset_careers_fetch_state,
)
from jobscout.services.sheet_import import ImportCounters, stage_detect_row, stage_parse_row
from jobscout.services.source_config import _merge_discovered
from jobscout.services.source_probe import (
    _probe_workday,
    reset_workday_fail_streaks,
)
from jobscout.services.source_validation import (
    ValidationRow,
    apply_discovered_repairs,
    apply_sources_yaml_text_edits,
)
from jobscout.services.staffing_filter import is_staffing_board, load_staffing_blocklist


class TestWorkdayLocaleParse:
    def test_en_us_lowercase_locale_site_not_region(self):
        parsed = parse_ats_url("https://acme.wd5.myworkdayjobs.com/en-us/ACME_Careers")
        assert parsed == {
            "ats": "workday",
            "slug": "acme",
            "region": "wd5",
            "site": "ACME_Careers",
        }


class TestExtractRowResilience:
    def test_malformed_row_skipped_not_fatal(self):
        """One bad row must not abort the run (extract_ats_from_urls main loop)."""
        counters = ImportCounters()
        good = {
            "source": "Co",
            "type_ats": "greenhouse",
            "board_slug_or_url": "acme",
            "lane_owner": "",
            "notes": "",
        }
        bad: dict[str, str] = {"source": "broken"}  # missing board_slug_or_url
        parsed_total = 0
        for row in (good, bad, good):
            try:
                parsed_total += len(stage_parse_row(row, counters))
            except Exception:  # noqa: BLE001
                counters.bump("_csv", "malformed_skipped")
        assert parsed_total >= 2
        assert counters.totals["malformed_skipped"] == 1


class TestCareersPageUrlParse:
    def test_careers_page_greenhouse_url_emits_parse(self):
        counters = ImportCounters()
        row = {
            "source": "Stripe",
            "type_ats": "careers_page",
            "board_slug_or_url": "https://boards.greenhouse.io/stripe",
            "lane_owner": "",
            "notes": "",
        }
        got = stage_parse_row(row, counters)
        assert len(got) == 1
        assert got[0].ats == "greenhouse" and got[0].slug == "stripe"

    def test_mislabeled_url_parsed_once_not_in_detect(self):
        counters = ImportCounters()
        row = {
            "source": "Stripe",
            "type_ats": "bamboohr",
            "board_slug_or_url": "https://boards.greenhouse.io/stripe",
            "lane_owner": "",
            "notes": "",
        }
        parsed = stage_parse_row(row, counters)
        detected, seed = stage_detect_row(row, MagicMock(), counters)
        assert len(parsed) == 1
        assert parsed[0].ats == "greenhouse" and parsed[0].slug == "stripe"
        assert detected == [] and seed is None
        assert counters.totals["parsed_from_url"] == 1
        assert counters.totals.get("unsupported_ats_ignored", 0) == 0


class TestFetchFailedNoSeed:
    def test_failed_fetch_does_not_seed(self, monkeypatch):
        monkeypatch.setattr(
            "jobscout.services.sheet_import.fetch_careers_html",
            lambda *a, **k: type("R", (), {"ok": False, "error": "timeout"})(),
        )
        counters = ImportCounters()
        row = {
            "source": "Co",
            "type_ats": "careers_page",
            "board_slug_or_url": "https://example.com/careers",
            "lane_owner": "",
            "notes": "",
        }
        detected, seed = stage_detect_row(row, MagicMock(), counters)
        assert detected == [] and seed is None
        assert counters.totals["fetch_failed"] == 1


class TestMergeDiscoveredWorkdayRegions:
    def test_two_regions_same_tenant(self, tmp_path: Path, monkeypatch):
        discovered = tmp_path / "sources.discovered.yaml"
        discovered.write_text(
            "sources:\n  workday:\n    tenants:\n"
            "      - {tenant: acme, region: wd1, site: External, type: for_profit}\n"
            "      - {tenant: acme, region: wd5, site: External, type: for_profit}\n"
        )
        monkeypatch.chdir(tmp_path)
        cfg = {"sources": {"workday": {"tenants": []}}}
        merged = _merge_discovered(cfg)
        regions = sorted(t["region"] for t in merged["sources"]["workday"]["tenants"])
        assert regions == ["wd1", "wd5"]


class TestWorkdayFailStreak:
    def test_404_does_not_increment_pause_streak(self, monkeypatch):
        reset_workday_fail_streaks()

        class Resp:
            status_code = 404

        http = MagicMock()
        http.post.return_value = Resp()
        for _ in range(6):
            out = _probe_workday("acme", "wd1", "External", http)
        assert "paused" not in (out.error or "").lower()
        assert "HTTP 404" in (out.error or "")


class TestSafeCareersPoliteness:
    def test_cgnat_blocked(self):
        try:
            assert_public_http_url(
                "http://100.64.0.1/x",
                resolver=lambda h: ["100.64.0.1"],
            )
            raise AssertionError("expected CGNAT block")
        except ValueError as exc:
            assert "blocked" in str(exc).lower()

    def test_robots_disallow(self, monkeypatch):
        reset_careers_fetch_state()

        class FakeResp:
            def __init__(self, status, body=b"ok"):
                self.status_code = status
                self.headers = {}
                self.url = "https://careers.example/jobs"
                self.charset_encoding = "utf-8"
                self._body = body

            def iter_bytes(self):
                yield self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class FakeClient:
            def stream(self, method, url):
                if url.endswith("robots.txt"):
                    body = b"User-agent: *\nDisallow: /\n"
                    return FakeResp(200, body)
                return FakeResp(200, b"<html/>")

            def close(self):
                pass

        result = fetch_careers_html(
            "https://careers.example/jobs",
            client=FakeClient(),  # type: ignore[arg-type]
            resolver=lambda h: ["93.184.216.34"],
            min_host_delay_s=0.0,
        )
        assert not result.ok
        assert "robots" in (result.error or "").lower()


class TestSourcesYamlDryRunMatcher:
    def test_dry_run_counts_match_real_edits(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text(
            "sources:\n  lever:\n    companies:\n"
            "      - {token: deadco, type: for_profit}\n"
            "      - {token: keep, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "deadco", str(src), "dead", 0, "", "404", ""),
        ]
        dry = apply_sources_yaml_text_edits(src, rows, dry_run=True)
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        assert dry["removed_dead"] == 1
        assert "deadco" not in src.read_text()


class TestAppendDedupeInsideLock:
    def test_sequential_appends_no_dup(self, tmp_path: Path):
        path = tmp_path / "sources.discovered.yaml"
        path.write_text("# AUTO\nsources:\n  lever:\n    companies: []\n")
        keys = set()
        r1 = append_discovered_entries(
            path,
            {"lever": [{"token": "acme", "type": "for_profit"}]},
            [],
            dedupe_keys=keys,
        )
        keys.add(("lever", "acme"))
        r2 = append_discovered_entries(
            path,
            {"lever": [{"token": "acme", "type": "for_profit"}, {"token": "beta", "type": "for_profit"}]},
            [],
            dedupe_keys=keys,
        )
        assert r1["count"] == 1
        assert r2["count"] == 1
        data = yaml.safe_load(path.read_text())
        tokens = [e["token"] for e in data["sources"]["lever"]["companies"]]
        assert tokens.count("acme") == 1
        assert "beta" in tokens


class TestStaffingConservative:
    def test_unspaced_agency_slug(self):
        bl_path = Path(__file__).resolve().parents[2] / "data" / "staffing_blocklist.txt"
        bl = load_staffing_blocklist(bl_path)
        drop, _ = is_staffing_board("Acme Corp", "manpowergroup", bl)
        assert drop

    def test_lone_contractor_title_not_enough(self):
        drop, _ = is_staffing_board("Acme Corp", "acme", set(), ["Software contractor role"])
        assert not drop


class TestWrongSlugDuplicateRemoval:
    def test_suggested_slug_already_present_drops_wrong_row(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text(
            "sources:\n  lever:\n    companies:\n"
            "    - {token: goodslug, type: for_profit}\n"
            "    - {token: BadSlug, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "BadSlug", str(disc), "wrong_slug", 1, "goodslug", "200", ""),
        ]
        counts = apply_discovered_repairs(disc, rows, dry_run=False)
        data = yaml.safe_load(disc.read_text())
        tokens = [e["token"] for e in data["sources"]["lever"]["companies"]]
        assert tokens.count("goodslug") == 1
        assert "BadSlug" not in tokens
        assert counts["fixed_wrong_slug"] == 1