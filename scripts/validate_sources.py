#!/usr/bin/env python3
"""Validate every ATS slug in sources.yaml and sources.discovered.yaml.

Uses CompliantHttpClient-backed probes (``jobscout.services.source_probe``),
optional prescreen cache, JSONL resume cache, and CSV report output.

    python scripts/validate_sources.py --check
    python scripts/validate_sources.py --apply --dry-run
    python scripts/validate_sources.py --prescreen path/to/probe_prescreen.jsonl
    python scripts/validate_sources.py --retry-unknown

Run from the repo root. Network required for live --check (tests mock HTTP).

``dead`` = HTTP 404/410 only. Transient failures are ``unknown`` and are never
removed by ``--apply``. ``--retry-unknown`` (and ``--resume``) re-probes
unknown rows; they are never cached as final. CSV ``source_file`` values are
repo-relative. Apply summary counters sum removals/fixes across both YAML files.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from jobscout.services.source_probe import (  # noqa: E402
    load_prescreen_cache,
    make_validation_http_client,
)
from jobscout.services.source_validation import (  # noqa: E402
    ValidationRow,
    append_jsonl_cache,
    apply_discovered_repairs,
    apply_sources_yaml_text_edits,
    cache_key_for_row,
    load_jsonl_cache,
    merge_apply_counts,
    plan_repairs,
    summarize_rows,
    validate_one_slug,
    validation_row_sort_key,
    write_validation_csv,
)
from jobscout.services.sources_inventory import (  # noqa: E402
    iter_source_slugs,
    load_yaml_sources,
    repo_relative_path,
)


def _collect_rows(
    sources_path: Path,
    discovered_path: Path,
    candidate_path: Path | None,
) -> list:
    """Collect slugs with repo-relative ``source_file`` labels (never abs paths)."""
    rows = list(
        iter_source_slugs(
            load_yaml_sources(sources_path),
            repo_relative_path(sources_path, repo_root=REPO_ROOT),
        )
    )
    rows.extend(
        iter_source_slugs(
            load_yaml_sources(discovered_path),
            repo_relative_path(discovered_path, repo_root=REPO_ROOT),
        )
    )
    if candidate_path and candidate_path.exists():
        import yaml

        data = yaml.safe_load(candidate_path.read_text()) or {}
        cand_cfg = data if "sources" in data else {"sources": data}
        rows.extend(
            iter_source_slugs(
                cand_cfg,
                repo_relative_path(candidate_path, repo_root=REPO_ROOT),
            )
        )
    rows.sort(key=lambda r: (r.ats, r.slug.lower(), r.region or "", r.site or ""))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="remove dead / fix wrong_slug entries (default: check only)")
    ap.add_argument("--dry-run", action="store_true", help="with --apply, print actions without writing")
    ap.add_argument("--retry-unknown", action="store_true", help="re-probe rows previously classed unknown")
    ap.add_argument("--sources", type=Path, default=REPO_ROOT / "sources.yaml")
    ap.add_argument("--discovered", type=Path, default=REPO_ROOT / "sources.discovered.yaml")
    ap.add_argument("--candidate", type=Path, default=None, help="optional candidate YAML/CSV companion")
    ap.add_argument("--prescreen", type=Path, default=None, help="probe_prescreen.jsonl cache")
    ap.add_argument("--cache", type=Path, default=REPO_ROOT / "reports" / "sources-validation-cache.jsonl")
    ap.add_argument("--resume", action="store_true", help="reuse --cache JSONL hits (unknown always re-probed)")
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--workers", type=int, default=4, help="parallel probes (max 8; per-domain serial)")
    args = ap.parse_args()

    if args.report is None:
        args.report = REPO_ROOT / "reports" / f"sources-validation-{date.today().isoformat()}.csv"

    rows = _collect_rows(args.sources, args.discovered, args.candidate)
    prescreen = load_prescreen_cache(str(args.prescreen) if args.prescreen else None)
    cache = load_jsonl_cache(args.cache) if args.resume else {}
    # --retry-unknown: drop any lingering unknown entries from an old cache file.
    if args.retry_unknown:
        cache = {k: v for k, v in cache.items() if str(v.get("class") or "") != "unknown"}

    http = make_validation_http_client()

    validated: list[ValidationRow] = []

    def work(row) -> ValidationRow:
        key = cache_key_for_row(row)
        use_cache = (
            args.resume
            and not args.apply
            and key in cache
            and str(cache[key].get("class") or "") != "unknown"
        )
        if use_cache:
            c = cache[key]
            return ValidationRow(
                ats=c["ats"],
                slug=c["slug"],
                source_file=c["source_file"],
                class_=c["class"],
                jobs=int(c.get("jobs") or 0),
                suggested_slug=str(c.get("suggested_slug") or ""),
                http_status=str(c.get("http_status") or ""),
                note=str(c.get("note") or "cache"),
                region=str(c.get("region") or ""),
                site=str(c.get("site") or ""),
            )
        vr = validate_one_slug(row, http, prescreen)
        if vr.class_ != "unknown":
            append_jsonl_cache(args.cache, {
                "key": key,
                **vr.to_csv_dict(),
                "region": vr.region,
                "site": vr.site,
            })
        return vr

    try:
        workers = max(1, min(args.workers, 8))
        # Collect in submission order (rows already sorted) so CSV/cache order
        # does not depend on thread completion order or --workers.
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(work, r) for r in rows]
            for fut in futures:
                validated.append(fut.result())
    finally:
        http.close()

    validated.sort(key=validation_row_sort_key)
    write_validation_csv(args.report, validated)

    summary = summarize_rows(validated)
    print("Validation summary (by class):", summary["by_class"])
    print("Validation summary (by ATS):", json.dumps(summary["by_ats"], indent=2))
    print(f"Report -> {args.report}")

    unknowns = [r for r in validated if r.class_ == "unknown"]
    if unknowns:
        print(f"Unknown (not removed; retry with --retry-unknown): {len(unknowns)}")
        for r in unknowns[:20]:
            print(f"  unknown {r.ats}/{r.slug}: {r.note}")

    existing_rows = [
        r for r in validated
        if "sources.discovered" not in r.source_file
        and not r.source_file.endswith("candidate")
        and not r.source_file.endswith("sources.discovered.yaml")
    ]
    new_rows = [
        r for r in validated
        if r.source_file.endswith("sources.discovered.yaml")
        or "sources.discovered" in r.source_file
        or r.source_file.endswith("candidate")
    ]
    if new_rows:
        print("Candidate/new entries:", summarize_rows(new_rows)["by_class"])
    else:
        print("Existing entries:", summarize_rows(existing_rows)["by_class"])

    if args.apply:
        planned = plan_repairs(validated)
        print(
            f"Planned removals (dead only): {len(planned['remove_dead'])}; "
            f"fixes: {len(planned['fix_wrong_slug'])}; "
            f"unknown left alone: {len(planned['report_unknown'])}"
        )
        for r in planned["remove_dead"][:50]:
            print(f"  remove dead {r.ats}/{r.slug} ({r.source_file})")
        for r in planned["fix_wrong_slug"][:50]:
            print(f"  fix {r.ats}/{r.slug} -> {r.suggested_slug}")
        d_counts = apply_discovered_repairs(args.discovered, validated, dry_run=args.dry_run)
        s_counts = apply_sources_yaml_text_edits(args.sources, validated, dry_run=args.dry_run)
        print(
            "Apply:",
            merge_apply_counts(d_counts, s_counts),
            "(dry-run)" if args.dry_run else "",
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
