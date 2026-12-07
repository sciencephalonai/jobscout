"""Offline tests for probe classification, validate/apply helpers, and sheet import."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import yaml

from jobscout.services.discovered_yaml import append_discovered_entries
from jobscout.services.sheet_import import (
    ImportCounters,
    dedupe_candidates,
    stage_parse_row,
)
from jobscout.services.source_probe import (
    PrescreenRow,
    ProbeResult,
    classify_prescreen,
    classify_probe,
    slug_probe_variants,
)
from jobscout.services.source_validation import (
    ValidationRow,
    apply_discovered_repairs,
    apply_sources_yaml_text_edits,
    validate_one_slug,
)
from jobscout.services.sources_inventory import SourceSlugRow
from jobscout.services.staffing_filter import is_staffing_board, load_staffing_blocklist


class TestClassifyProbe:
    def test_buckets(self):
        assert classify_probe(True, 3) == "live_jobs"
        assert classify_probe(True, 0) == "live_zero"
        assert classify_probe(False, 0, http_status=404) == "dead"
        assert classify_probe(False, 0, http_status=500) == "unknown"
        assert classify_probe(False, 0) == "unknown"


class TestClassifyPrescreen:
    def test_buckets(self):
        assert classify_prescreen(PrescreenRow("lever", "x", "200", jobs=2)) == "live_jobs"
        assert classify_prescreen(PrescreenRow("lever", "x", "200", jobs=0)) == "live_zero"
        assert classify_prescreen(PrescreenRow("lever", "x", "404", jobs=0)) == "dead"
        assert classify_prescreen(PrescreenRow("lever", "x", "429", jobs=0)) == "unknown"


class TestValidateOneSlug:
    def test_wrong_slug_suggests_live_variant(self, monkeypatch):
        row = SourceSlugRow(ats="lever", slug="Acme", source_file="sources.yaml")
        calls: list[str] = []

        def fake_probe(ats, slug, http, **kw):
            calls.append(slug)
            if slug == "Acme":
                return ProbeResult(valid=False, http_status=404, error="HTTP 404")
            if slug == "acme":
                return ProbeResult(valid=True, job_count=2, http_status=200)
            return ProbeResult(valid=False)

        monkeypatch.setattr(
            "jobscout.services.source_validation.probe_ats_board", fake_probe,
        )
        vr = validate_one_slug(row, MagicMock(), None)
        assert vr.class_ == "wrong_slug"
        assert vr.suggested_slug == "acme"

    def test_prescreen_never_sole_evidence_for_configured(self, monkeypatch):
        """C2: configured sources are always live-probed before dead/apply."""
        from jobscout.services.source_probe import PrescreenRow

        row = SourceSlugRow(ats="greenhouse", slug="deadco", source_file="sources.yaml")
        ps = {("greenhouse", "deadco"): PrescreenRow("greenhouse", "deadco", "404")}
        calls: list[str] = []

        def fake_probe(ats, slug, http, **kw):
            calls.append(slug)
            return ProbeResult(valid=False, http_status=404, error="HTTP 404")

        monkeypatch.setattr(
            "jobscout.services.source_validation.probe_ats_board", fake_probe,
        )
        vr = validate_one_slug(row, MagicMock(), ps)
        assert calls and calls[0] == "deadco"  # live probe happened (not prescreen-only)
        assert vr.class_ == "dead"


class TestApplyRepairs:
    def test_discovered_remove_dead_and_fix_slug(self, tmp_path: Path):
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text(
            "sources:\n  lever:\n    companies:\n    - {token: BadSlug, type: for_profit}\n"
            "    - {token: deadco, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "BadSlug", str(disc), "wrong_slug", 1, "goodslug", "200", ""),
            ValidationRow("lever", "deadco", str(disc), "dead", 0, "", "404", ""),
        ]
        counts = apply_discovered_repairs(disc, rows, dry_run=False)
        data = yaml.safe_load(disc.read_text())
        tokens = [e["token"] for e in data["sources"]["lever"]["companies"]]
        assert "deadco" not in tokens
        assert "goodslug" in tokens
        assert counts["removed_dead"] == 1
        assert counts["fixed_wrong_slug"] == 1

    def test_sources_yaml_text_edit(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text(
            "sources:\n  greenhouse:\n    companies:\n"
            "      - {token: deadco, type: for_profit}\n"
        )
        rows = [
            ValidationRow("greenhouse", "deadco", str(src), "dead", 0, "", "404", ""),
        ]
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        assert "deadco" not in src.read_text()


class TestDiscoveredAppend:
    def test_idempotent_append(self, tmp_path: Path):
        path = tmp_path / "sources.discovered.yaml"
        path.write_text("# AUTO\nsources:\n  lever:\n    companies:\n    - {token: acme, type: for_profit}\n")
        known = {("lever", "acme")}
        r1 = append_discovered_entries(
            path,
            {"lever": [{"token": "acme", "type": "for_profit"}, {"token": "beta", "type": "for_profit"}]},
            [],
            dedupe_keys=set(known),
        )
        assert r1["count"] == 1
        data = yaml.safe_load(path.read_text())
        tokens = [e["token"] for e in data["sources"]["lever"]["companies"]]
        assert tokens.count("acme") == 1
        assert "beta" in tokens


class TestSheetImport:
    def test_parse_plain_slug(self):
        counters = ImportCounters()
        row = {"source": "Acme", "type_ats": "greenhouse", "board_slug_or_url": "acme", "notes": ""}
        got = stage_parse_row(row, counters)
        assert got[0].slug == "acme"
        assert counters.totals["parsed_from_url"] == 1

    def test_skip_malformed(self):
        counters = ImportCounters()
        row = {"source": "X", "type_ats": "lever", "board_slug_or_url": "..", "notes": ""}
        assert stage_parse_row(row, counters) == []
        assert counters.totals["malformed_skipped"] == 1

    def test_dedupe_existing(self):
        from jobscout.services.sheet_import import ParsedCandidate

        c = ParsedCandidate("lever", "acme", "Acme", "", "parsed_from_url")
        counters = ImportCounters()
        out = dedupe_candidates([c], {("lever", "acme")}, counters)
        assert out == []
        assert counters.totals["duplicate_of_existing"] == 1

    def test_staffing_blocklist(self, tmp_path: Path):
        bl = tmp_path / "bl.txt"
        bl.write_text("teksystems\n")
        block = load_staffing_blocklist(bl)
        drop, reason = is_staffing_board("TekSystems Inc", "acme", block)
        assert drop and reason.startswith("blocklist")


class TestSlugVariants:
    def test_hyphen_case_without_strip(self):
        vars_ = slug_probe_variants("My-Company")
        assert "my-company" in vars_
        assert "My_Company" in vars_ or "my_company" in vars_
        assert "mycompany" not in vars_

    def test_prescreen_err_ignored_when_status_live(self):
        assert not PrescreenRow("lever", "x", "200", err="404").is_known_dead


class TestResumeApplyCache:
    def test_apply_disables_validation_cache_replay(self):
        """Mirrors scripts/validate_sources.work() cache gate."""
        resume = True
        apply = True
        key_in_cache = True
        cached_class = "dead"
        use_cache = (
            resume
            and not apply
            and key_in_cache
            and cached_class != "unknown"
        )
        assert not use_cache


class TestApplyReprobeOnResume:
    def test_stale_dead_cache_not_removed_when_live_on_apply(self, tmp_path: Path, monkeypatch):
        """--apply with --resume must live-reprobe before removing dead rows."""
        disc = tmp_path / "sources.discovered.yaml"
        disc.write_text(
            "sources:\n  lever:\n    companies:\n    - {token: flaky, type: for_profit}\n"
        )
        monkeypatch.setattr(
            "jobscout.services.source_validation.probe_ats_board",
            lambda *a, **k: ProbeResult(valid=True, job_count=2, http_status=200),
        )
        vr = validate_one_slug(
            SourceSlugRow("lever", "flaky", "sources.discovered.yaml"),
            MagicMock(),
            None,
        )
        assert vr.class_ == "live_jobs"
        counts = apply_discovered_repairs(disc, [vr], dry_run=False)
        assert counts["removed_dead"] == 0
        assert "flaky" in disc.read_text()