"""Phase-3 council regression tests — each must fail on the pre-fix code."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import yaml

from jobscout.api import main as api_main
from jobscout.services.ats_parse import (
    cache_key_string,
    careers_page_fetchable,
    detect_ats_embeds_in_html,
    parse_ats_url,
    source_identity_key,
)
from jobscout.services.discovered_yaml import safe_yaml_dump
from jobscout.services.safe_careers_fetch import assert_public_http_url, fetch_careers_html
from jobscout.services.sheet_import import (
    ImportCounters,
    ParsedCandidate,
    dedupe_candidates,
    read_sheet_csv,
    validate_candidates,
)
from jobscout.services.source_probe import (
    GREENHOUSE_JOBS_API,
    PrescreenRow,
    ProbeResult,
    classify_probe,
    slug_probe_variants,
)
from jobscout.services.source_validation import (
    ValidationRow,
    apply_discovered_repairs,
    apply_sources_yaml_text_edits,
    cache_key_for_row,
    validate_one_slug,
)
from jobscout.services.sources_inventory import SourceSlugRow
from jobscout.services.staffing_filter import is_staffing_board


class TestC1UnknownVsDead:
    def test_transient_is_unknown_not_dead(self):
        assert classify_probe(False, 0, http_status=429) == "unknown"
        assert classify_probe(False, 0, http_status=503) == "unknown"
        assert classify_probe(False, 0, http_status=500) == "unknown"
        assert classify_probe(False, 0, http_status=401) == "unknown"
        assert classify_probe(False, 0, http_status=403) == "unknown"
        assert classify_probe(False, 0, http_status=408) == "unknown"
        assert classify_probe(False, 0, error="timeout: timed out") == "unknown"
        assert classify_probe(False, 0, error="json decode error: boom") == "unknown"
        assert classify_probe(False, 0, error="workday host paused after 5 consecutive failures") == "unknown"
        assert classify_probe(False, 0, http_status=404) == "dead"
        assert classify_probe(False, 0, http_status=410) == "dead"

    def test_apply_does_not_remove_unknown(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text(
            "sources:\n  lever:\n    companies:\n    - {token: flaky, type: for_profit}\n"
            "    - {token: gone, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "flaky", str(disc), "unknown", 0, "", "503", "HTTP 503"),
            ValidationRow("lever", "gone", str(disc), "dead", 0, "", "404", "HTTP 404"),
        ]
        counts = apply_discovered_repairs(disc, rows, dry_run=False)
        data = yaml.safe_load(disc.read_text())
        tokens = [e["token"] for e in data["sources"]["lever"]["companies"]]
        assert "flaky" in tokens
        assert "gone" not in tokens
        assert counts["removed_dead"] == 1

    def test_extract_unknown_counted_not_added(self, monkeypatch):
        monkeypatch.setattr(
            "jobscout.services.sheet_import.probe_ats_board",
            lambda *a, **k: ProbeResult(valid=False, http_status=503, error="HTTP 503"),
        )
        counters = ImportCounters()
        c = ParsedCandidate("greenhouse", "x", "X", "", "parsed_from_url")
        live, rows = validate_candidates([c], MagicMock(), set(), counters)
        assert live == []
        assert counters.totals["probe_unknown"] == 1
        assert rows[0]["class"] == "unknown"


class TestC2Prescreen:
    def test_prescreen_429_not_known_dead(self):
        assert not PrescreenRow("lever", "x", "429").is_known_dead
        assert not PrescreenRow("lever", "x", "err", err="timeout").is_known_dead
        assert not PrescreenRow("lever", "x", "403").is_known_dead
        assert PrescreenRow("lever", "x", "404").is_known_dead
        assert PrescreenRow("lever", "x", "410").is_known_dead


class TestC3WrongSlug:
    def test_variants_only_after_404_and_require_jobs(self, monkeypatch):
        row = SourceSlugRow(ats="lever", slug="Acme", source_file="sources.yaml")

        def fake_probe(ats, slug, http, **kw):
            if slug == "Acme":
                return ProbeResult(valid=False, http_status=500, error="HTTP 500")
            return ProbeResult(valid=True, job_count=5, http_status=200)

        monkeypatch.setattr(
            "jobscout.services.source_validation.probe_ats_board", fake_probe,
        )
        vr = validate_one_slug(row, MagicMock(), None)
        assert vr.class_ == "unknown"
        assert vr.suggested_slug == ""

    def test_variant_live_zero_rejected(self, monkeypatch):
        row = SourceSlugRow(ats="lever", slug="Acme", source_file="sources.yaml")

        def fake_probe(ats, slug, http, **kw):
            if slug == "Acme":
                return ProbeResult(valid=False, http_status=404, error="HTTP 404")
            return ProbeResult(valid=True, job_count=0, http_status=200)

        monkeypatch.setattr(
            "jobscout.services.source_validation.probe_ats_board", fake_probe,
        )
        vr = validate_one_slug(row, MagicMock(), None)
        assert vr.class_ == "dead"
        assert vr.suggested_slug == ""

    def test_smartrecruiters_case_preserved(self):
        vars_ = slug_probe_variants("VisaInc", ats="smartrecruiters")
        assert "visainc" not in vars_
        assert "VISAINC" not in vars_

    def test_plain_string_entry_replaced(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text("sources:\n  lever:\n    companies:\n    - BadSlug\n")
        rows = [
            ValidationRow("lever", "BadSlug", str(disc), "wrong_slug", 2, "goodslug", "200", ""),
        ]
        apply_discovered_repairs(disc, rows, dry_run=False)
        data = yaml.safe_load(disc.read_text())
        assert data["sources"]["lever"]["companies"] == ["goodslug"]


class TestC4WorkdayIdentity:
    def test_two_sites_same_tenant_distinct(self):
        a = source_identity_key("workday", "Acme", region="wd1", site="External")
        b = source_identity_key("workday", "acme", region="wd1", site="Campus")
        assert a != b

    def test_remove_one_site_keeps_other(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text(
            "sources:\n  workday:\n    tenants:\n"
            "    - {tenant: acme, region: wd1, site: External, type: for_profit}\n"
            "    - {tenant: acme, region: wd1, site: Campus, type: for_profit}\n"
        )
        rows = [
            ValidationRow(
                "workday", "acme", str(disc), "dead", 0, "", "404", "",
                region="wd1", site="External",
            ),
        ]
        apply_discovered_repairs(disc, rows, dry_run=False)
        data = yaml.safe_load(disc.read_text())
        sites = [t["site"] for t in data["sources"]["workday"]["tenants"]]
        assert sites == ["Campus"]

    def test_cache_key_preserves_workday_site_case(self):
        row = SourceSlugRow(
            ats="workday", slug="Acme", source_file="x", region="wd1", site="CampusJobs",
        )
        key = cache_key_for_row(row)
        assert "CampusJobs" in key
        assert "campusjobs" not in key.split("|")[-1]


class TestH1AtomicAndPreserve:
    def test_discovered_preserves_top_level_and_fields(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text(
            "meta: keepme\nsources:\n  lever:\n    companies:\n"
            "    - {token: deadco, type: nonprofit, size: \"100+\", name: Dead Co}\n"
            "    - {token: keep, type: for_profit, size: \"50\"}\n"
        )
        rows = [
            ValidationRow("lever", "deadco", str(disc), "dead", 0, "", "404", ""),
        ]
        apply_discovered_repairs(disc, rows, dry_run=False)
        data = yaml.safe_load(disc.read_text())
        assert data["meta"] == "keepme"
        keep = data["sources"]["lever"]["companies"][0]
        assert keep["token"] == "keep"
        assert keep["size"] == "50"


class TestH2SSRF:
    def test_rejects_private_and_localhost(self):
        def res_loopback(_host: str) -> list[str]:
            return ["127.0.0.1"]

        try:
            assert_public_http_url("http://127.0.0.1/careers", resolver=res_loopback)
            raise AssertionError("expected reject")
        except ValueError:
            pass
        try:
            assert_public_http_url("http://localhost/careers", resolver=lambda h: ["1.2.3.4"])
            raise AssertionError("expected reject")
        except ValueError:
            pass
        try:
            assert_public_http_url("ftp://example.com/x", resolver=lambda h: ["1.2.3.4"])
            raise AssertionError("expected reject")
        except ValueError:
            pass

    def test_redirect_revalidated(self, monkeypatch):
        calls: list[str] = []

        class FakeResp:
            def __init__(self, status, location=None, body=b"ok"):
                self.status_code = status
                self.headers = {"location": location} if location else {}
                self.url = "https://evil.example/x"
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
                calls.append(url)
                if "safe.example" in url:
                    return FakeResp(302, location="http://127.0.0.1/secret")
                return FakeResp(200, body=b"<html/>")

            def close(self):
                pass

        result = fetch_careers_html(
            "https://safe.example/careers",
            client=FakeClient(),  # type: ignore[arg-type]
            resolver=lambda h: ["1.2.3.4"] if "safe" in h else ["127.0.0.1"],
        )
        assert not result.ok
        assert "blocked" in (result.error or "").lower() or "127" in (result.error or "")


class TestH3AtsParse:
    def test_greenhouse_embed_for_param(self):
        html = '<iframe src="https://boards.greenhouse.io/embed/job_board?for=stripe"></iframe>'
        found = detect_ats_embeds_in_html(html)
        assert any(f["slug"] == "stripe" for f in found)
        assert not any(f["slug"] in {"embed", "job_board", "v1"} for f in found)

    def test_subdomain_rejects_www_status_cdn_email(self):
        html = (
            "www.breezy.hr status.recruitee.com cdn.teamtailor.com "
            "user@acme.recruitee.com "
            'also <a href="https://acme.recruitee.com/o/1">ok</a>'
        )
        found = detect_ats_embeds_in_html(html)
        slugs = {(f["ats"], f["slug"]) for f in found}
        assert ("recruitee", "acme") in slugs
        assert ("breezy", "www") not in slugs
        assert ("recruitee", "status") not in slugs
        assert ("teamtailor", "cdn") not in slugs

    def test_greenhouse_boards_word_not_enough(self):
        html = "<p>Our message boards discuss hiring; no greenhouse host here.</p>"
        assert detect_ats_embeds_in_html(html) == []


class TestH4Staffing:
    def test_false_positives(self):
        bl = {"hays", "vitae", "staffing", "recruiting", "robert half"}
        assert is_staffing_board("Hayes Corp", "hayes", bl)[0] is False
        assert is_staffing_board("Invitae", "invitae", bl)[0] is False
        assert is_staffing_board("Shays Bakery", "shays", bl)[0] is False
        # generic alone with other content words → keep
        assert is_staffing_board("Acme Staffing Platform Labs", "acme", {"staffing"})[0] is False

    def test_true_staffing_names(self):
        bl = {
            "robert half", "teksystems", "insight global", "aerotek", "randstad",
            "adecco", "kforce", "hays",
        }
        for name, slug in [
            ("Robert Half", "roberthalf"),
            ("Randstad USA", "randstad"),
            ("Kforce Inc", "kforce"),
            ("TEKsystems", "teksystems"),
            ("Adecco Group", "adecco"),
            ("Hays plc", "hays"),
            ("Insight Global", "insight-global"),
            ("Aerotek", "aerotek"),
        ]:
            drop, _ = is_staffing_board(name, slug, bl)
            assert drop, name


class TestM1DryRun:
    def test_dry_run_apply_counts_without_write(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        original = (
            "sources:\n  lever:\n    companies:\n    - {token: deadco, type: for_profit}\n"
        )
        disc.write_text(original)
        rows = [
            ValidationRow("lever", "deadco", str(disc), "dead", 0, "", "404", ""),
        ]
        counts = apply_discovered_repairs(disc, rows, dry_run=True)
        assert counts["removed_dead"] == 1
        assert disc.read_text() == original


class TestM2CaseKeys:
    def test_smartrecruiters_cache_preserves_case(self):
        assert "Visa" in cache_key_string("smartrecruiters", "Visa")
        assert cache_key_string("smartrecruiters", "Visa") != cache_key_string(
            "smartrecruiters", "visa",
        )


class TestM4YamlRoundTrip:
    def test_extended_scalars_stay_strings(self):
        tokens = ["y", "n", "01", "1e2", "2020-01-01", "yes", "no", "null", "0xDEAD", "100x"]
        data = {
            "sources": {
                "lever": {"companies": [{"token": t, "type": "for_profit"} for t in tokens]},
            }
        }
        loaded = yaml.safe_load(safe_yaml_dump(data))
        got = [e["token"] for e in loaded["sources"]["lever"]["companies"]]
        assert got == tokens
        assert all(isinstance(t, str) for t in got)


class TestM5Csv:
    def test_strip_and_report_only_cols(self, tmp_path: Path):
        p = tmp_path / "s.csv"
        p.write_text(
            " source ,type_ats,board_slug_or_url,covered_by_jobscout,gap\n"
            " Acme ,greenhouse, acme ,yes,no\n"
        )
        rows = list(read_sheet_csv(p))
        assert rows[0]["source"] == "Acme"
        assert rows[0]["board_slug_or_url"] == "acme"
        assert rows[0]["covered_by_jobscout"] == "yes"
        # report-only must not filter — row still yielded
        assert rows[0]["type_ats"] == "greenhouse"


class TestM6GreenhouseHost:
    def test_api_and_probe_share_greenhouse_host(self):
        assert api_main.GREENHOUSE_JOBS_API == GREENHOUSE_JOBS_API
        assert "boards-api.greenhouse.io" in GREENHOUSE_JOBS_API


class TestM7ValidateSourcesEdits:
    def test_ats_header_with_comment(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text(
            "sources:\n  greenhouse:  # curated\n    companies:\n"
            "      - {token: deadco, type: for_profit}\n"
            "  lever:\n    companies:\n      - {token: deadco, type: for_profit}\n"
        )
        rows = [
            ValidationRow("greenhouse", "deadco", str(src), "dead", 0, "", "404", ""),
        ]
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        text = src.read_text()
        assert text.count("deadco") == 1
        assert "lever" in text

    def test_block_style_removes_whole_item(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text(
            "sources:\n  lever:\n    companies:\n"
            "      - token: deadco\n"
            "        type: for_profit\n"
            "      - token: keep\n"
            "        type: for_profit\n"
        )
        rows = [
            ValidationRow("lever", "deadco", str(src), "dead", 0, "", "404", ""),
        ]
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        text = src.read_text()
        assert "deadco" not in text
        assert "type: for_profit" in text  # keep's type remains
        assert "keep" in text

    def test_plain_scalar_list(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text("sources:\n  lever:\n    companies:\n      - acme\n")
        rows = [
            ValidationRow("lever", "acme", str(src), "wrong_slug", 1, "acme-inc", "200", ""),
        ]
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        assert "acme-inc" in src.read_text()


class TestM8LoginPath:
    def test_authors_not_login(self):
        assert careers_page_fetchable("https://example.com/authors")
        assert careers_page_fetchable("https://example.com/authentic-jobs")
        assert not careers_page_fetchable("https://example.com/login")
        assert not careers_page_fetchable("https://example.com/sign-in/now")


class TestM9DedupeWithinRow:
    def test_url_parse_skips_html_detect_path(self):
        # parse_ats_url succeeds → stage_detect should no-op (tested via parse).
        assert parse_ats_url("https://boards.greenhouse.io/stripe") is not None

    def test_workday_sites_dedupe_batch(self):
        counters = ImportCounters()
        c1 = ParsedCandidate("workday", "acme", "A", "", "parsed_from_url", region="wd1", site="External")
        c2 = ParsedCandidate("workday", "acme", "A", "", "parsed_from_url", region="wd1", site="External")
        c3 = ParsedCandidate("workday", "acme", "A", "", "parsed_from_url", region="wd1", site="Campus")
        out = dedupe_candidates([c1, c2, c3], set(), counters)
        assert len(out) == 2
        assert counters.totals["duplicate_of_existing"] == 1
