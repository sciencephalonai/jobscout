#!/usr/bin/env python3
"""Import ATS slugs from a COMBINED_SOURCES-style CSV into sources.discovered.yaml.

Stages: PARSE → DETECT (careers pages) → VALIDATE → staffing filter → WRITE.

    python scripts/extract_ats_from_urls.py --csv path/to/COMBINED_SOURCES.csv
    python scripts/extract_ats_from_urls.py --write   # append to sources.discovered.yaml + seeds

Default is --dry-run. JSONL stage caches under reports/ are resumable with --resume.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from jobscout.services.ats_parse import parse_ats_url  # noqa: E402
from jobscout.services.discovered_yaml import append_discovered_entries  # noqa: E402
from jobscout.services.registry import _existing_source_keys  # noqa: E402
from jobscout.services.sheet_import import (  # noqa: E402
    DEFAULT_REVERIFY_SEED,
    ImportCounters,
    ParsedCandidate,
    append_company_seeds,
    build_discovered_payload,
    collect_bumps_since,
    counter_snapshot,
    dedupe_candidates,
    load_stage_cache,
    read_sheet_csv,
    replay_counter_bumps,
    reverify_prescreen_sample,
    save_stage_cache_row,
    stage_detect_row,
    stage_parse_row,
    validate_candidates,
)
from jobscout.services.source_config import _load_sources_cfg  # noqa: E402
from jobscout.services.source_probe import (  # noqa: E402
    load_prescreen_cache,
    make_validation_http_client,
)
from jobscout.services.sources_inventory import repo_relative_path  # noqa: E402
from jobscout.services.staffing_filter import load_staffing_blocklist  # noqa: E402

DEFAULT_CSV = Path("COMBINED_SOURCES.csv")
STAFFING_LIST = REPO_ROOT / "data" / "staffing_blocklist.txt"
SEEDS_FILE = REPO_ROOT / "data" / "company_seeds.txt"
DISCOVERED = REPO_ROOT / "sources.discovered.yaml"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    ap.add_argument("--write", action="store_true", help="append discovered + seeds (default: dry-run)")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--cache-dir", type=Path, default=REPO_ROOT / "reports" / "extract-ats-cache")
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--staffing-blocklist", type=Path, default=STAFFING_LIST)
    ap.add_argument("--discovered", type=Path, default=DISCOVERED)
    ap.add_argument("--seeds", type=Path, default=SEEDS_FILE)
    ap.add_argument("--prescreen", type=Path, default=None, help="probe_prescreen.jsonl — skip dead slugs")
    ap.add_argument(
        "--reverify-sample",
        type=int,
        default=0,
        help="re-probe N seeded live-prescreen slugs per ATS (deterministic)",
    )
    ap.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_REVERIFY_SEED,
        help=f"RNG seed for --reverify-sample (default {DEFAULT_REVERIFY_SEED})",
    )
    ap.add_argument("--workers", type=int, default=4, help="parallel validation probes (1–8)")
    ap.add_argument(
        "--retry-unknown",
        action="store_true",
        help="re-probe candidates previously classed unknown (never cached as final)",
    )
    ap.add_argument(
        "--refetch-legacy-seeds",
        action="store_true",
        help="re-run detect for cached rows that only fell back to seeds (legacy/no-outcome)",
    )
    args = ap.parse_args()

    dry_run = not args.write
    if args.report is None:
        args.report = REPO_ROOT / "reports" / f"extract-ats-{date.today().isoformat()}.json"

    if not args.csv.exists():
        print(f"CSV not found: {args.csv}", file=sys.stderr)
        return 2

    cfg = _load_sources_cfg()
    existing_keys = _existing_source_keys(cfg)
    counters = ImportCounters()
    http = make_validation_http_client()
    prescreen = load_prescreen_cache(str(args.prescreen) if args.prescreen else None)

    candidates: list[ParsedCandidate] = []
    seed_names: list[str] = []
    cache_dir = args.cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    parse_cache_path = cache_dir / "parse.jsonl"
    detect_cache_path = cache_dir / "detect.jsonl"
    validate_cache_path = cache_dir / "validate.jsonl"

    parse_cache = load_stage_cache(parse_cache_path) if args.resume else {}
    detect_cache = load_stage_cache(detect_cache_path) if args.resume else {}
    validate_cache = load_stage_cache(validate_cache_path) if args.resume else {}

    reverify_report: dict[str, object] = {}
    try:
        if args.reverify_sample > 0 and prescreen:
            reverify_report = reverify_prescreen_sample(
                prescreen, http, per_ats=args.reverify_sample, seed=args.seed,
            )

        def _should_replay_detect(entry: dict) -> bool:
            """Return True when a cached detect row may be replayed (skip live detect)."""
            outcome = entry.get("outcome")
            if args.retry_unknown and outcome == "fetch_failed":
                return False
            if not args.refetch_legacy_seeds:
                return True
            # Legacy cache rows have no outcome but a seed_name.
            return not (outcome == "seeds_fallback" or (outcome is None and entry.get("seed_name")))

        for _i, row in enumerate(read_sheet_csv(args.csv)):
            row_key = f"{row['type_ats']}|{row['board_slug_or_url']}|{row['source']}"
            try:
                if row_key in parse_cache:
                    entry = parse_cache[row_key]
                    for raw in entry.get("candidates") or []:
                        candidates.append(ParsedCandidate.from_dict(raw))
                    replay_counter_bumps(counters, entry.get("bumps") or [])
                else:
                    snap = counter_snapshot(counters)
                    parsed = stage_parse_row(row, counters)
                    candidates.extend(parsed)
                    save_stage_cache_row(parse_cache_path, row_key, {
                        "candidates": [p.as_dict() for p in parsed],
                        "bumps": collect_bumps_since(counters, snap),
                    })
                    parse_cache[row_key] = {"candidates": [p.as_dict() for p in parsed]}

                if row_key in detect_cache and _should_replay_detect(detect_cache[row_key]):
                    entry = detect_cache[row_key]
                    for raw in entry.get("candidates") or []:
                        candidates.append(ParsedCandidate.from_dict(raw))
                    replay_counter_bumps(counters, entry.get("bumps") or [])
                    if entry.get("outcome") == "seeds_fallback" or (
                        entry.get("outcome") is None and entry.get("seed_name")
                    ):
                        sn = entry.get("seed_name")
                        if sn:
                            seed_names.append(str(sn))
                else:
                    snap = counter_snapshot(counters)
                    detected, seed = stage_detect_row(row, http, counters)
                    candidates.extend(detected)
                    if seed:
                        seed_names.append(seed)
                    url_val = row["board_slug_or_url"]
                    already_parsed = (
                        url_val.lower().startswith("http")
                        and parse_ats_url(url_val) is not None
                    )
                    if detected:
                        outcome = "detected_from_page"
                    elif seed:
                        outcome = "seeds_fallback"
                    elif already_parsed:
                        outcome = "skipped_parsed_url"
                    else:
                        outcome = "fetch_failed"
                    save_stage_cache_row(detect_cache_path, row_key, {
                        "candidates": [p.as_dict() for p in detected],
                        "seed_name": seed,
                        "outcome": outcome,
                        "bumps": collect_bumps_since(counters, snap),
                    })
                    detect_cache[row_key] = {
                        "candidates": [p.as_dict() for p in detected],
                        "seed_name": seed,
                        "outcome": outcome,
                    }
            except Exception as exc:  # noqa: BLE001 — one bad CSV row must not abort the run
                counters.bump("_csv", "malformed_skipped")
                print(f"malformed row skipped ({row_key}): {exc}", file=sys.stderr)

        candidates = dedupe_candidates(candidates, existing_keys, counters)
        blocklist = load_staffing_blocklist(args.staffing_blocklist)
        live, detail_rows = validate_candidates(
            candidates,
            http,
            blocklist,
            counters,
            prescreen=prescreen,
            workers=args.workers,
            validate_cache=validate_cache,
            validate_cache_path=validate_cache_path,
            retry_unknown=args.retry_unknown,
        )
    finally:
        http.close()

    slug_like, workday = build_discovered_payload(live)
    result = {"count": 0, "added": []}
    if not dry_run:
        result = append_discovered_entries(
            args.discovered, slug_like, workday, dedupe_keys=set(existing_keys),
        )
        append_company_seeds(args.seeds, seed_names, dry_run=False)
    else:
        print("--dry-run: no writes to sources.discovered.yaml or company_seeds.txt")

    report = {
        "totals": dict(counters.totals),
        "by_ats": {k: dict(v) for k, v in counters.by_ats.items()},
        "would_add_discovered": result.get("added") if not dry_run else _preview_added(slug_like, workday),
        "detail_rows": len(detail_rows),
        "prescreen_reverify": reverify_report,
        "csv": repo_relative_path(args.csv, repo_root=REPO_ROOT),
        "report": repo_relative_path(args.report, repo_root=REPO_ROOT),
        "cache_dir": repo_relative_path(cache_dir, repo_root=REPO_ROOT),
        "seed": args.seed,
        "workers": args.workers,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True))
    print(json.dumps(report, indent=2, sort_keys=True))
    print(f"Report -> {repo_relative_path(args.report, repo_root=REPO_ROOT)}")
    return 0


def _preview_added(slug_like, workday) -> list[str]:
    added = []
    for ats in sorted(slug_like.keys()):
        for e in slug_like[ats]:
            added.append(f"{ats}/{e['token']}")
    for t in sorted(
        workday,
        key=lambda x: (str(x.get("tenant") or ""), str(x.get("region") or ""), str(x.get("site") or "")),
    ):
        added.append(
            f"workday/{t['tenant']}/{t.get('region') or 'wd1'}/{t.get('site') or 'External'}"
        )
    return added


if __name__ == "__main__":
    raise SystemExit(main())