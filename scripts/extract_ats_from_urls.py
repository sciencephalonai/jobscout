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

from jobscout.adapters.base import CompliantHttpClient  # noqa: E402
from jobscout.services.discovered_yaml import append_discovered_entries  # noqa: E402
from jobscout.services.registry import _existing_source_keys  # noqa: E402
from jobscout.services.sheet_import import (  # noqa: E402
    ImportCounters,
    append_company_seeds,
    build_discovered_payload,
    dedupe_candidates,
    read_sheet_csv,
    stage_detect_row,
    stage_parse_row,
    validate_candidates,
)
from jobscout.services.source_config import _load_sources_cfg  # noqa: E402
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
    ap.add_argument("--delay", type=float, default=None)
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
    http = CompliantHttpClient()
    if args.delay is not None:
        from jobscout.adapters import base as adapter_base

        adapter_base.DEFAULT_DELAY = float(args.delay)

    candidates = []
    seed_names: list[str] = []
    cache_dir = args.cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    parse_cache_path = cache_dir / "parse.jsonl"
    detect_cache_path = cache_dir / "detect.jsonl"
    parsed_keys: set[str] = set()
    detect_keys: set[str] = set()
    if args.resume:
        parsed_keys = _load_keys(parse_cache_path)
        detect_keys = _load_keys(detect_cache_path)

    try:
        for _i, row in enumerate(read_sheet_csv(args.csv)):
            row_key = f"{row['type_ats']}|{row['board_slug_or_url']}|{row['source']}"
            if row_key not in parsed_keys:
                candidates.extend(stage_parse_row(row, counters))
                _append_key(parse_cache_path, row_key)
                parsed_keys.add(row_key)

            if row_key not in detect_keys:
                detected, seed = stage_detect_row(row, http, counters)
                candidates.extend(detected)
                if seed:
                    seed_names.append(seed)
                _append_key(detect_cache_path, row_key)
                detect_keys.add(row_key)

        candidates = dedupe_candidates(candidates, existing_keys, counters)
        blocklist = load_staffing_blocklist(args.staffing_blocklist)
        live, detail_rows = validate_candidates(candidates, http, blocklist, counters)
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
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"Report -> {args.report}")
    return 0


def _preview_added(slug_like, workday) -> list[str]:
    added = []
    for ats, entries in slug_like.items():
        for e in entries:
            added.append(f"{ats}/{e['token']}")
    for t in workday:
        added.append(f"workday/{t['tenant']}")
    return added


def _load_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    if not path.exists():
        return keys
    import json

    for line in path.read_text().splitlines():
        if line.strip():
            try:
                keys.add(json.loads(line)["key"])
            except (json.JSONDecodeError, KeyError):
                continue
    return keys


def _append_key(path: Path, key: str) -> None:
    import json

    with path.open("a") as f:
        f.write(json.dumps({"key": key}) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())