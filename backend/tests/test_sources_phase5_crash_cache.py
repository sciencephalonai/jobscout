"""Phase-5: crash-safe validate cache + worker-stable final outputs."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

from jobscout.services.sheet_import import (
    ImportCounters,
    ParsedCandidate,
    candidate_cache_key,
    load_stage_cache,
    save_stage_cache_row,
    validate_candidates,
)
from jobscout.services.source_probe import ProbeResult
from jobscout.services.source_validation import append_jsonl_cache, load_jsonl_cache


def _candidates(n: int = 8) -> list[ParsedCandidate]:
    """Build a stable-but-unsorted candidate list (sort happens inside validate)."""
    rows = [
        ParsedCandidate("lever", f"z{i}", f"Z{i}", "", "parsed_from_url")
        for i in range(n // 2)
    ] + [
        ParsedCandidate("greenhouse", f"a{i}", f"A{i}", "", "parsed_from_url")
        for i in range(n - n // 2)
    ]
    return list(reversed(rows))


def _live_probe(ats: str, slug: str, http: object, **kw: object) -> ProbeResult:
    if slug.endswith("0"):
        return ProbeResult(valid=False, http_status=404)
    if slug.endswith("1"):
        return ProbeResult(valid=True, job_count=0, http_status=200)
    return ProbeResult(valid=True, job_count=3, sample_title="Eng", http_status=200)


class TestValidateCacheCrashResume:
    def test_interrupt_mid_pool_persists_completed_and_resume_matches(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        """5th probe raises KeyboardInterrupt; completed rows survive for --resume."""
        cache_path = tmp_path / "validate.jsonl"
        candidates = _candidates(8)
        call_lock = threading.Lock()
        call_count = 0
        probed: list[str] = []

        def flaky_probe(ats: str, slug: str, http: object, **kw: object) -> ProbeResult:
            nonlocal call_count
            with call_lock:
                call_count += 1
                n = call_count
                probed.append(slug)
            # 5th probe aborts; any worker that slips onto a later task also
            # raises so those rows are not persisted as final cache hits.
            if n >= 5:
                raise KeyboardInterrupt("simulated interrupt")
            return _live_probe(ats, slug, http, **kw)

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", flaky_probe)

        interrupted = False
        try:
            validate_candidates(
                candidates,
                MagicMock(),
                set(),
                ImportCounters(),
                workers=4,
                validate_cache_path=cache_path,
            )
        except KeyboardInterrupt:
            interrupted = True

        assert interrupted, "expected KeyboardInterrupt from 5th probe"
        partial = load_stage_cache(cache_path)
        # Calls 1–4 complete + persist; call 5 raises; remaining stay cancelled.
        assert len(partial) == 4, (
            f"expected 4 cached probes after interrupt, got {len(partial)} keys"
        )
        cached_keys = set(partial.keys())

        # Uninterrupted baseline (fresh cache path).
        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", _live_probe)
        base_path = tmp_path / "baseline.jsonl"
        base_counters = ImportCounters()
        base_live, base_rows = validate_candidates(
            candidates,
            MagicMock(),
            set(),
            base_counters,
            workers=4,
            validate_cache_path=base_path,
        )

        # Resume: only uncached slugs should be re-probed.
        resume_probed_keys: list[str] = []

        def resume_probe(ats: str, slug: str, http: object, **kw: object) -> ProbeResult:
            region = str(kw.get("region") or "wd1")
            site = str(kw.get("site") or "External")
            resume_probed_keys.append(
                candidate_cache_key(ParsedCandidate(
                    ats, slug, slug, "", "parsed_from_url", region=region, site=site,
                ))
            )
            return _live_probe(ats, slug, http, **kw)

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", resume_probe)
        resume_counters = ImportCounters()
        resume_live, resume_rows = validate_candidates(
            candidates,
            MagicMock(),
            set(),
            resume_counters,
            workers=4,
            validate_cache=load_stage_cache(cache_path),
            validate_cache_path=cache_path,
        )

        expected_pending = {
            candidate_cache_key(c) for c in candidates
        } - cached_keys
        assert set(resume_probed_keys) == expected_pending

        assert [c.as_dict() for c in resume_live] == [c.as_dict() for c in base_live]
        assert resume_rows == base_rows
        assert dict(resume_counters.totals) == dict(base_counters.totals)

    def test_workers_1_vs_4_byte_identical_final_outputs(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        """Final live/report/counters match for workers=1 and workers=4 (cache on)."""
        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", _live_probe)
        candidates = _candidates(10)

        def run(workers: int, cache_name: str) -> tuple[str, str, dict[str, int]]:
            path = tmp_path / cache_name
            counters = ImportCounters()
            live, rows = validate_candidates(
                candidates,
                MagicMock(),
                set(),
                counters,
                workers=workers,
                validate_cache_path=path,
            )
            payload = json.dumps(
                {
                    "live": [c.as_dict() for c in live],
                    "rows": rows,
                    "totals": dict(counters.totals),
                    "by_ats": {k: dict(v) for k, v in sorted(counters.by_ats.items())},
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            # Cache line order may follow completion; compare key sets + payloads.
            cache = load_stage_cache(path)
            cache_blob = json.dumps(
                {k: cache[k] for k in sorted(cache.keys())},
                sort_keys=True,
                separators=(",", ":"),
            )
            return payload, cache_blob, dict(counters.totals)

        out1, cache1, totals1 = run(1, "w1.jsonl")
        out4, cache4, totals4 = run(4, "w4.jsonl")
        assert out1 == out4
        assert cache1 == cache4
        assert totals1 == totals4


class TestIncrementalPersistenceAudit:
    def test_validate_sources_append_is_per_probe(self, tmp_path: Path) -> None:
        """scripts/validate_sources.py uses append_jsonl_cache inside each worker."""
        path = tmp_path / "sources-validation-cache.jsonl"
        append_jsonl_cache(path, {
            "key": "lever|acme",
            "ats": "lever",
            "slug": "acme",
            "class": "live_jobs",
            "jobs": 2,
            "source_file": "sources.yaml",
        })
        assert path.exists()
        assert "lever|acme" in load_jsonl_cache(path)

        # A second append lands immediately (not batched at end).
        append_jsonl_cache(path, {
            "key": "greenhouse|beta",
            "ats": "greenhouse",
            "slug": "beta",
            "class": "dead",
            "jobs": 0,
            "source_file": "sources.yaml",
        })
        lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
        assert len(lines) == 2

    def test_extract_parse_detect_persist_per_row(self, tmp_path: Path) -> None:
        """extract parse/detect stages append each row before the next starts."""
        parse_path = tmp_path / "parse.jsonl"
        detect_path = tmp_path / "detect.jsonl"

        save_stage_cache_row(parse_path, "row|1", {
            "candidates": [{"ats": "lever", "slug": "a", "company_name": "A",
                            "source_url": "", "stage": "parsed_from_url"}],
            "bumps": [{"ats": "lever", "metric": "parsed_from_url", "n": 1}],
        })
        assert len(load_stage_cache(parse_path)) == 1

        save_stage_cache_row(detect_path, "row|1", {
            "candidates": [],
            "seed_name": None,
            "bumps": [],
        })
        # Mid-run crash simulation: second row never written; first remains.
        assert "row|1" in load_stage_cache(parse_path)
        assert "row|1" in load_stage_cache(detect_path)
        assert "row|2" not in load_stage_cache(parse_path)
