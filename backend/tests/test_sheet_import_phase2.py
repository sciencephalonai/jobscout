"""Phase-2 regression tests: resume caches, counters, prescreen, YAML apply."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import yaml

from jobscout.services.discovered_yaml import safe_yaml_dump
from jobscout.services.sheet_import import (
    ImportCounters,
    ParsedCandidate,
    append_company_seeds,
    collect_bumps_since,
    counter_snapshot,
    load_stage_cache,
    replay_counter_bumps,
    save_stage_cache_row,
    stage_parse_row,
    validate_candidates,
)
from jobscout.services.source_probe import PrescreenRow, ProbeResult
from jobscout.services.source_validation import ValidationRow, apply_sources_yaml_text_edits


class TestStageCacheResume:
    def test_parse_detect_validate_round_trip(self, tmp_path: Path, monkeypatch):
        parse_path = tmp_path / "parse.jsonl"
        validate_path = tmp_path / "validate.jsonl"

        counters1 = ImportCounters()
        row = {
            "source": "Co",
            "type_ats": "greenhouse",
            "board_slug_or_url": "acme",
            "lane_owner": "",
            "notes": "",
        }
        snap = counter_snapshot(counters1)
        parsed = stage_parse_row(row, counters1)
        save_stage_cache_row(parse_path, "k1", {
            "candidates": [p.as_dict() for p in parsed],
            "bumps": collect_bumps_since(counters1, snap),
        })

        monkeypatch.setattr(
            "jobscout.services.sheet_import.probe_ats_board",
            lambda *a, **k: ProbeResult(valid=True, job_count=2, sample_title="Eng"),
        )

        counters2 = ImportCounters()
        cache = load_stage_cache(parse_path)
        candidates: list[ParsedCandidate] = []
        for entry in cache.values():
            for raw in entry["candidates"]:
                candidates.append(ParsedCandidate.from_dict(raw))
            replay_counter_bumps(counters2, entry["bumps"])
        assert len(candidates) == 1
        assert counters2.totals["parsed_from_url"] == 1

        live, _rows = validate_candidates(
            candidates,
            MagicMock(),
            set(),
            counters2,
            validate_cache_path=validate_path,
        )
        assert len(live) == 1
        assert load_stage_cache(validate_path)

        counters3 = ImportCounters()
        vcache = load_stage_cache(validate_path)
        candidates2: list[ParsedCandidate] = []
        for entry in load_stage_cache(parse_path).values():
            for raw in entry["candidates"]:
                candidates2.append(ParsedCandidate.from_dict(raw))
            replay_counter_bumps(counters3, entry["bumps"])
        live2, _ = validate_candidates(
            candidates2,
            MagicMock(),
            set(),
            counters3,
            validate_cache=vcache,
        )
        assert counters3.totals == counters2.totals
        assert len(live2) == 1


class TestImportCounterBuckets:
    def test_fixture_csv_exercises_buckets(self, tmp_path: Path, monkeypatch):
        csv_path = tmp_path / "mini.csv"
        csv_path.write_text(
            "source,type_ats,board_slug_or_url,lane_owner,notes\n"
            "U1,bamboohr,foo,,unsupported\n"
            "U2,greenhouse,..,,malformed\n"
            "U3,greenhouse,https://boards.greenhouse.io/liveco,,url-parse\n"
            "U4,greenhouse,liveco,,plain-slug\n"
            "U5,greenhouse,liveco,,dup-batch\n"
        )
        counters = ImportCounters()
        candidates: list[ParsedCandidate] = []
        from jobscout.services.sheet_import import read_sheet_csv

        for row in read_sheet_csv(csv_path):
            candidates.extend(stage_parse_row(row, counters))
        from jobscout.services.sheet_import import dedupe_candidates

        candidates = dedupe_candidates(candidates, {("greenhouse", "already")}, counters)

        calls = {"n": 0}

        def fake_probe(ats, slug, http, **kw):
            calls["n"] += 1
            if slug == "deadco":
                return ProbeResult(valid=False, http_status=404)
            if slug == "zeroco":
                return ProbeResult(valid=True, job_count=0)
            if slug == "staffco":
                return ProbeResult(valid=True, job_count=3, sample_title="Staffing recruiter lead")
            return ProbeResult(valid=True, job_count=2, sample_title="Engineer")

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", fake_probe)
        extra = [
            ParsedCandidate("greenhouse", "deadco", "D", "", "parsed_from_url"),
            ParsedCandidate("greenhouse", "zeroco", "Z", "", "parsed_from_url"),
            ParsedCandidate("greenhouse", "staffco", "Staffing recruiting agency", "", "parsed_from_url"),
        ]
        candidates.extend(extra)
        counters.bump("greenhouse", "parsed_from_url", n=len(extra))

        prescreen = {
            ("greenhouse", "deadco"): PrescreenRow("greenhouse", "deadco", "404"),
        }
        bl = {"teksystems"}
        live, _ = validate_candidates(
            candidates, MagicMock(), bl, counters, prescreen=prescreen,
        )
        assert live
        t = counters.totals
        assert t["unsupported_ats_ignored"] >= 1
        assert t["malformed_skipped"] >= 1
        assert t["parsed_from_url"] >= 2
        assert t["duplicate_of_existing"] >= 1
        assert t["dead"] >= 1
        assert t["live_zero"] >= 1
        assert t["staffing_dropped"] >= 1
        assert t["validated_live_jobs"] >= 1


class TestApplySourcesAtsSection:
    def test_same_token_only_drops_in_matching_section(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text(
            "# keep me\n"
            "sources:\n"
            "  lever:\n"
            "    companies:\n"
            "      - {token: sharedtok, type: for_profit}\n"
            "  greenhouse:\n"
            "    companies:\n"
            "      - {token: sharedtok, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "sharedtok", str(src), "dead", 0, "", "404", ""),
        ]
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        text = src.read_text()
        assert "# keep me" in text
        assert text.count("sharedtok") == 1
        assert "greenhouse" in text

    def test_live_zero_not_removed(self, tmp_path: Path):
        src = tmp_path / "sources.yaml"
        src.write_text(
            "sources:\n  lever:\n    companies:\n      - {token: emptyco, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "emptyco", str(src), "live_zero", 0, "", "200", ""),
        ]
        apply_sources_yaml_text_edits(src, rows, dry_run=False)
        assert "emptyco" in src.read_text()


class TestYamlTokenRoundTrip:
    def test_special_tokens_stay_strings(self):
        data = {
            "sources": {
                "lever": {
                    "companies": [
                        {"token": "yes", "type": "for_profit"},
                        {"token": "0xDEAD", "type": "for_profit"},
                        {"token": "100x", "type": "for_profit"},
                    ]
                }
            }
        }
        loaded = yaml.safe_load(safe_yaml_dump(data))
        tokens = [e["token"] for e in loaded["sources"]["lever"]["companies"]]
        assert tokens == ["yes", "0xDEAD", "100x"]
        assert all(isinstance(t, str) for t in tokens)


class TestCompanySeedsAppend:
    def test_slugify_dedup_and_header(self, tmp_path: Path):
        seeds = tmp_path / "company_seeds.txt"
        seeds.write_text("Acme Corp\n")
        n = append_company_seeds(seeds, ["Acme  Corp!!!", "Beta LLC"], dry_run=False)
        assert n == 1
        text = seeds.read_text()
        assert text.endswith("\n")
        assert "Beta LLC" in text
        assert "extract_ats_from_urls.py" in text


class TestPrescreenStaffingTitles:
    def test_prescreen_titles_feed_staffing_when_live_sample_missing(self, monkeypatch):
        # H4: prescreen titles only when live sample unavailable + exact ats+slug.
        monkeypatch.setattr(
            "jobscout.services.sheet_import.probe_ats_board",
            lambda *a, **k: ProbeResult(valid=True, job_count=1, sample_title=None),
        )
        counters = ImportCounters()
        c = ParsedCandidate("greenhouse", "acme", "Acme", "", "parsed_from_url")
        prescreen = {
            ("greenhouse", "acme"): PrescreenRow(
                "greenhouse", "acme", "200", 1,
                titles=["Staffing agency", "Recruitment firm", "Talent solutions"],
            ),
        }
        live, rows = validate_candidates(
            [c], MagicMock(), set(), counters, prescreen=prescreen,
        )
        assert not live
        assert counters.totals["staffing_dropped"] == 1
        assert rows[0]["class"] == "staffing_dropped"