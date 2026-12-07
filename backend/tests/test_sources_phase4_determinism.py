"""Phase-4 regressions: seeded reverify, worker-stable output, path hygiene."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import yaml

from jobscout.services.discovered_yaml import append_discovered_entries
from jobscout.services.sheet_import import (
    ImportCounters,
    ParsedCandidate,
    append_company_seeds,
    build_discovered_payload,
    reverify_prescreen_sample,
    validate_candidates,
)
from jobscout.services.source_probe import PrescreenRow, ProbeResult
from jobscout.services.source_validation import (
    ValidationRow,
    apply_discovered_repairs,
    apply_sources_yaml_text_edits,
    merge_apply_counts,
    write_validation_csv,
)
from jobscout.services.sources_inventory import (
    iter_source_slugs,
    repo_relative_path,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

# Assemble at runtime so this test file itself never contains the banned literals.
_FORBIDDEN_PATTERNS = (
    re.compile(re.escape("G" + "B" + "-")),
    re.compile(re.escape("G" + "B" + "_")),
    re.compile(re.escape("g" + "b" + "/")),
    re.compile(re.escape("G" + "B" + "-jobsearch")),
    re.compile(re.escape("/" + "Users" + "/")),
)


def _prescreen_pool() -> dict[tuple[str, str], PrescreenRow]:
    """Build a live-prescreen map with enough slugs to sample + one URL junk row."""
    rows: dict[tuple[str, str], PrescreenRow] = {}
    for i in range(12):
        slug = f"co{i:02d}"
        rows[("greenhouse", slug)] = PrescreenRow("greenhouse", slug, "200", jobs=3)
    for i in range(8):
        slug = f"lv{i:02d}"
        rows[("lever", slug)] = PrescreenRow("lever", slug, "200", jobs=2)
    # Unsupported: full Workday URL stored as slug (must be skipped, not sampled).
    rows[("workday", "https://acme.wd1.myworkdayjobs.com/External")] = PrescreenRow(
        "workday",
        "https://acme.wd1.myworkdayjobs.com/External",
        "200",
        jobs=5,
        region="wd1",
        site="External",
    )
    rows[("greenhouse", "deadco")] = PrescreenRow("greenhouse", "deadco", "404", jobs=0)
    return rows


class TestReverifySampleSeeded:
    def test_same_seed_identical_different_seed_differs_order_independent(self, monkeypatch):
        calls: list[tuple[str, str]] = []

        def fake_probe(ats, slug, http, **kw):
            calls.append((ats, slug))
            return ProbeResult(valid=True, job_count=2, http_status=200)

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", fake_probe)
        base = _prescreen_pool()
        # Reverse insertion order copy — sample must ignore dict order.
        reversed_ps = dict(reversed(list(base.items())))

        a = reverify_prescreen_sample(base, MagicMock(), per_ats=3, seed=20261206)
        b = reverify_prescreen_sample(base, MagicMock(), per_ats=3, seed=20261206)
        c = reverify_prescreen_sample(reversed_ps, MagicMock(), per_ats=3, seed=20261206)
        d = reverify_prescreen_sample(base, MagicMock(), per_ats=3, seed=99)

        assert a["seed"] == 20261206
        assert a["per_ats"] == 3
        assert a["sampled"] == b["sampled"] == c["sampled"]
        assert a["checked"] == b["checked"] == c["checked"]
        assert a["agree"] == b["agree"] == c["agree"]
        assert a["mismatch"] == b["mismatch"] == c["mismatch"]
        assert a["skipped_unknown"] == b["skipped_unknown"] == c["skipped_unknown"]
        assert a["sampled"] != d["sampled"]
        assert a["reverify_skipped_unsupported"] >= 1
        assert all(
            not s["slug"].startswith("http") for s in a["sampled"]
        ), "URL slugs must be skipped"


class TestReverifyClassification:
    def test_zero_job_board_agrees_live_zero(self, monkeypatch):
        def fake_probe(ats, slug, http, **kw):
            return ProbeResult(valid=True, job_count=0, http_status=200)

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", fake_probe)
        ps = {
            ("greenhouse", "empty"): PrescreenRow("greenhouse", "empty", "200", jobs=0),
        }
        out = reverify_prescreen_sample(ps, MagicMock(), per_ats=1, seed=1)
        assert out["checked"] == 1
        assert out["agree"] == 1
        assert out["mismatch"] == []
        assert out["skipped_unknown"] == 0

    def test_live_vs_dead_is_mismatch(self, monkeypatch):
        def fake_probe(ats, slug, http, **kw):
            return ProbeResult(valid=False, job_count=0, http_status=404, error="HTTP 404")

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", fake_probe)
        ps = {
            ("lever", "waslive"): PrescreenRow("lever", "waslive", "200", jobs=3),
        }
        out = reverify_prescreen_sample(ps, MagicMock(), per_ats=1, seed=1)
        assert out["checked"] == 1
        assert out["agree"] == 0
        assert len(out["mismatch"]) == 1
        assert out["mismatch"][0]["prescreen_class"] == "live_jobs"
        assert out["mismatch"][0]["probe_class"] == "dead"

    def test_unknown_probe_skipped_not_mismatch(self, monkeypatch):
        def fake_probe(ats, slug, http, **kw):
            return ProbeResult(valid=False, job_count=0, http_status=429, error="HTTP 429")

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", fake_probe)
        ps = {
            ("greenhouse", "co"): PrescreenRow("greenhouse", "co", "200", jobs=2),
        }
        out = reverify_prescreen_sample(ps, MagicMock(), per_ats=1, seed=1)
        assert out["checked"] == 0
        assert out["agree"] == 0
        assert out["mismatch"] == []
        assert out["skipped_unknown"] == 1


class TestWorkerDeterminism:
    def test_validate_and_write_byte_identical_workers_1_vs_4(self, tmp_path: Path, monkeypatch):
        """workers=1 and workers=4 must produce identical report + written files."""

        def fake_probe(ats, slug, http, **kw):
            # Vary outcomes so live/dead/zero all appear; delay-free.
            if slug.endswith("0"):
                return ProbeResult(valid=False, http_status=404)
            if slug.endswith("1"):
                return ProbeResult(valid=True, job_count=0, http_status=200)
            return ProbeResult(valid=True, job_count=4, sample_title="Eng", http_status=200)

        monkeypatch.setattr("jobscout.services.sheet_import.probe_ats_board", fake_probe)

        candidates = [
            ParsedCandidate("lever", f"z{i}", f"Z{i}", "", "parsed_from_url")
            for i in range(6)
        ] + [
            ParsedCandidate("greenhouse", f"a{i}", f"A{i}", "", "parsed_from_url")
            for i in range(6)
        ] + [
            ParsedCandidate(
                "workday", "acme", "Acme", "", "parsed_from_url",
                region="wd1", site="External",
            ),
            ParsedCandidate(
                "workday", "acme", "Acme", "", "parsed_from_url",
                region="wd1", site="Campus",
            ),
        ]
        # Shuffle-ish input order (not sorted) to prove sorting stabilizes output.
        candidates = list(reversed(candidates))

        def run(workers: int, out: Path) -> tuple[bytes, bytes, bytes]:
            counters = ImportCounters()
            live, report_rows = validate_candidates(
                candidates, MagicMock(), set(), counters, workers=workers,
            )
            slug_like, workday = build_discovered_payload(live)
            disc = out / "sources.discovered.yaml"
            seeds = out / "company_seeds.txt"
            seeds.write_text("# base\n")
            append_discovered_entries(disc, slug_like, workday, dedupe_keys=set())
            # Seed names in scrambled order — append must sort.
            append_company_seeds(
                seeds,
                ["Zebra Corp", "Alpha Inc", "Middle LLC"],
                dry_run=False,
            )
            report = out / "report.json"
            report.write_text(json.dumps(
                {"rows": report_rows, "slug_like": slug_like, "workday": workday},
                sort_keys=True,
                indent=2,
            ))
            return report.read_bytes(), disc.read_bytes(), seeds.read_bytes()

        out1 = tmp_path / "w1"
        out4 = tmp_path / "w4"
        out1.mkdir()
        out4.mkdir()
        r1, d1, s1 = run(1, out1)
        r4, d4, s4 = run(4, out4)
        assert r1 == r4
        assert d1 == d4
        assert s1 == s4


class TestValidateSourcesPathsAndCounts:
    def test_source_file_repo_relative_never_absolute(self, tmp_path: Path):
        sources = tmp_path / "sources.yaml"
        sources.write_text(
            "sources:\n  lever:\n    companies:\n      - {token: acme, type: for_profit}\n"
        )
        rel = repo_relative_path(sources, repo_root=tmp_path)
        assert rel == "sources.yaml"
        assert not rel.startswith("/")
        rows = list(iter_source_slugs(
            yaml.safe_load(sources.read_text()),
            repo_relative_path(sources, repo_root=tmp_path),
        ))
        assert rows[0].source_file == "sources.yaml"
        vr = ValidationRow(
            "lever", "acme", rows[0].source_file, "live_jobs", 1, "", "200", "",
        )
        csv_path = tmp_path / "out.csv"
        write_validation_csv(csv_path, [vr])
        text = csv_path.read_text()
        assert ("/" + "Users" + "/") not in text
        assert "sources.yaml" in text

    def test_removed_dead_sums_both_files(self, tmp_path: Path):
        sources = tmp_path / "sources.yaml"
        disc = tmp_path / "sources.discovered.yaml"
        sources.write_text(
            "sources:\n  lever:\n    companies:\n"
            "      - {token: dead1, type: for_profit}\n"
            "      - {token: keep, type: for_profit}\n"
        )
        disc.write_text(
            "sources:\n  greenhouse:\n    companies:\n"
            "    - {token: deadA, type: for_profit}\n"
            "    - {token: deadB, type: for_profit}\n"
            "    - {token: keepG, type: for_profit}\n"
        )
        rows = [
            ValidationRow("lever", "dead1", "sources.yaml", "dead", 0, "", "404", ""),
            ValidationRow("greenhouse", "deadA", "sources.discovered.yaml", "dead", 0, "", "404", ""),
            ValidationRow("greenhouse", "deadB", "sources.discovered.yaml", "dead", 0, "", "404", ""),
        ]
        d_counts = apply_discovered_repairs(disc, rows, dry_run=False)
        s_counts = apply_sources_yaml_text_edits(sources, rows, dry_run=False)
        # Old bug: {**d_counts, **s_counts} kept only sources.yaml's removed_dead.
        naive = {**d_counts, **s_counts}
        merged = merge_apply_counts(d_counts, s_counts)
        assert d_counts["removed_dead"] == 2
        assert s_counts["removed_dead"] == 1
        assert naive["removed_dead"] == 1  # documents the overwrite bug
        assert merged["removed_dead"] == 3


class TestNoForbiddenMarkersInTrackedFiles:
    def test_tracked_files_have_no_session_or_home_markers(self):
        """Fail if any tracked file (excl. reports/) contains banned markers."""
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        paths = [p for p in result.stdout.decode().split("\0") if p]
        offenders: list[str] = []
        for rel in paths:
            if rel.startswith("reports/"):
                continue
            path = REPO_ROOT / rel
            if not path.is_file():
                continue
            # Skip binary-ish extensions.
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".gz", ".woff", ".woff2"}:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for pat in _FORBIDDEN_PATTERNS:
                if pat.search(text):
                    offenders.append(f"{rel}: matched {pat.pattern}")
                    break
        assert offenders == [], "forbidden markers in tracked files:\n" + "\n".join(offenders)
