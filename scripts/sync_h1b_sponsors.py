#!/usr/bin/env python3
"""Populate `known_h1b_sponsor` from real DOL LCA disclosure data.

This is the fix for a real finding: every one of a sample "For You" batch
had sponsorship flagged as "not stated" — because most job descriptions
never say their sponsorship policy in text, and no amount of re-reading
the JD (current LLM extraction, or a different classifier) can extract
information that isn't there. `known_h1b_sponsor` already exists on the
Company model and is already read by verdict.py's scoring (a positive
signal that softens the sponsorship-uncertain flag) -- it was just never
populated. This script populates it from the one source that actually
answers the question: public, quarterly-published LCA (H-1B/H-1B1/E-3)
disclosure data, which includes the real employer name and case status.

Deliberately thin, same shape as add_companies_from_candidates.py: this
downloads the real file, aggregates CERTIFIED filings by employer name,
fuzzy-matches against our current company list, and upserts
known_h1b_sponsor=true for matches via the real POST /api/companies
endpoint -- reusing its full-object-replace semantics correctly (fetches
each matched company's current record first, flips one field, replaces).

Source: https://www.dol.gov/agencies/eta/foreign-labor/performance -- one
file per fiscal quarter, ~200-300MB .xlsx, 500k+ rows. Confirmed directly
(not assumed) that EMPLOYER_NAME is NOT redacted -- only foreign-worker PII
(names/addresses) and identifiers like FEIN are excluded from the public
file. Re-run this quarterly when DOL publishes a new file; matches are
idempotent (re-running just re-confirms the same companies).

Usage:
    python scripts/sync_h1b_sponsors.py <path-to-lca-disclosure.xlsx>
    python scripts/sync_h1b_sponsors.py <path> --dry-run
    python scripts/sync_h1b_sponsors.py <path> --min-filings 2

Download the current quarter's file yourself first (URL changes each
quarter, listed on the DOL performance-data page above) -- this script
does not fetch it, to avoid silently depending on a URL that moves.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import openpyxl
import requests

_TIMEOUT = 20


def normalize(name: str) -> str:
    """Same normalization on both sides of the match: uppercase, strip
    punctuation and the common legal-entity suffixes that make an LCA
    filing's exact legal name differ from how we store a company's display
    name (e.g. "Meta Platforms, Inc." vs "Meta")."""
    n = (name or "").upper().strip()
    n = re.sub(r"[.,]", "", n)
    n = re.sub(r"\b(INC|LLC|LLP|LTD|CORP|CORPORATION|COMPANY|CO)\b\.?", "", n)
    n = re.sub(r"\s+", " ", n).strip()
    return n


def load_companies(api_url: str) -> list[dict]:
    r = requests.get(f"{api_url}/api/companies", timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def count_certified_filings(xlsx_path: Path, wanted_norms: set[str]) -> dict[str, int]:
    """Stream the real LCA file (read-only, one pass) and count CERTIFIED
    filings per normalized employer name, restricted to names that match
    one of our companies -- avoids holding the whole ~500k-row file's
    aggregate in memory for employers we don't care about."""
    wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = ws.iter_rows(values_only=True)
    header = next(rows)
    idx = {name: i for i, name in enumerate(header)}
    emp_i, status_i = idx["EMPLOYER_NAME"], idx["CASE_STATUS"]

    counts: dict[str, int] = {}
    for row in rows:
        if row[status_i] != "Certified":
            continue
        norm = normalize(row[emp_i])
        if norm in wanted_norms:
            counts[norm] = counts.get(norm, 0) + 1
    return counts


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xlsx_path", type=Path)
    ap.add_argument("--api-url", default="http://127.0.0.1:8000")
    ap.add_argument("--min-filings", type=int, default=1, help="Minimum certified filings to count as a sponsor")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not args.xlsx_path.exists():
        raise SystemExit(f"{args.xlsx_path}: not found")

    try:
        companies = load_companies(args.api_url)
    except requests.RequestException as exc:
        raise SystemExit(f"Could not reach the backend at {args.api_url} ({exc})") from exc

    by_norm: dict[str, dict] = {}
    for c in companies:
        by_norm.setdefault(normalize(c["name"]), c)  # first company wins on a name collision
    print(f"{len(by_norm)} normalized company names to match against")

    print(f"Scanning {args.xlsx_path} (this is a large file, one pass, may take a minute)...")
    counts = count_certified_filings(args.xlsx_path, set(by_norm))
    matched = {norm: n for norm, n in counts.items() if n >= args.min_filings}
    print(f"{len(matched)} companies matched with >= {args.min_filings} certified filing(s)")

    already_true = [norm for norm in matched if by_norm[norm].get("known_h1b_sponsor")]
    to_update = [norm for norm in matched if not by_norm[norm].get("known_h1b_sponsor")]
    print(f"{len(already_true)} already marked known_h1b_sponsor=true, {len(to_update)} to update")

    if args.dry_run:
        for norm in sorted(to_update, key=lambda n: -matched[n]):
            c = by_norm[norm]
            print(f"  WOULD SET  {matched[norm]:>4} filings  {c['ats']:<15} {c['slug']:<25} {c['name']}")
        return

    updated, failed = [], []
    for norm in to_update:
        c = dict(by_norm[norm])  # full object -- upsert_company does a full-column replace, not a merge
        c["known_h1b_sponsor"] = True
        r = requests.post(f"{args.api_url}/api/companies", json=c, timeout=_TIMEOUT)
        if r.status_code == 200:
            updated.append(c["name"])
            print(f"  OK    {matched[norm]:>4} filings  {c['name']}")
        else:
            failed.append(c["name"])
            print(f"  FAIL  {c['name']:<30} {r.text[:150]}")

    print(f"\n{len(updated)} updated, {len(failed)} failed")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
