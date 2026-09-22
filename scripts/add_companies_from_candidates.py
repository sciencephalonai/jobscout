#!/usr/bin/env python3
"""Add a batch of candidate companies to the registry, via the real backend API.

Deliberately thin: it does NOT reimplement per-ATS probing. `POST /api/companies`
already live-verifies a board exists before accepting it (Round 10 S1) — this
script just calls that real endpoint, so there is exactly one place that knows
how to probe each ATS type, not two copies that can drift apart.

Meant to be re-run every time a new batch of candidate companies is found (via
targeted web search, a scraped list, whatever) — the actual DISCOVERY of new
candidate companies is not automated here: that half genuinely needs either a
human doing targeted searches, or Claude/an agent with real web-search access,
because a Google Custom Search / Bing Search API key costs money this project
has no reason to take on for something done a few times. This script is the
mechanical, reusable, no-API-key-needed other half: given a list of candidates,
verify + add + persist to the seed file, every time, without re-writing this
logic.

Candidates are verified CONCURRENTLY (--workers, default 6) — safe because the
backend's own per-domain rate limiter (adapters/base.py, shared across the
whole process) still serializes any two candidates that land on the same ATS
domain; this only removes the pointless queuing between candidates on
DIFFERENT domains (a Lever candidate and an Ashby candidate have zero reason
to wait on each other). Same trick as ingestion_service.py's fetch pool.

DISCOVERY PLAYBOOK — repeatable Google queries per ATS, so each round is a
recipe, not a random search. `-site:` excludes boards already in sources.yaml
to avoid re-finding the same companies; swap in a fresh set of already-seen
slugs each round.
    greenhouse:       site:job-boards.greenhouse.io OR site:boards.greenhouse.io "United States"
    lever:             site:jobs.lever.co "United States" -site:jobs.lever.co/<known-slug>
    ashby:             site:jobs.ashbyhq.com "United States"
    workable:          site:apply.workable.com "United States"
    recruitee:         site:recruitee.com careers "United States"
    smartrecruiters:   site:jobs.smartrecruiters.com "United States"
    rippling:          site:ats.rippling.com jobs
    trakstar_hire:     site:hire.trakstar.com "United States"
    breezy:            site:breezy.hr careers
    teamtailor:        site:teamtailor.com "United States" -"na.teamtailor" (also try the .na
                        region-prefixed subdomain variant directly — many US orgs use it)
    personio:          low yield — DACH-region product, confirmed near-zero real US customers
                        across two research rounds. Deprioritize; don't keep re-searching it.
    polymer:           low yield — thin US footprint (3-8 real companies total observed).
                        Treat any find here as a bonus, not an expected quota.
    workday:            different shape entirely — search "<company> careers site:myworkdayjobs.com"
                        per target company, not a generic query (no single Workday domain).

After a batch of URLs comes back from any of these, feed them through
`Claude in Chrome` or Playwright's browser_network_requests on the real page
if `curl` returns something suspicious (a cached/stale page, a 403, a client
identity that doesn't match) — this session's Round 10 correction pass found
several companies whose Google-cached URL 404'd for real (moved ATS) while a
DIFFERENT slug on a different ATS was their live board. `add_one` below only
catches "board doesn't resolve at all" (422) — it can't catch "board resolves
but is a different, stale copy of a company that migrated elsewhere". That
needs the same live-network-trace check used this round, not a bigger script.

Usage:
    python scripts/add_companies_from_candidates.py candidates.json
    python scripts/add_companies_from_candidates.py candidates.json --dry-run
    python scripts/add_companies_from_candidates.py candidates.json --api-url http://127.0.0.1:8001

candidates.json shape — a JSON list of objects:
    [
      {"name": "Hugging Face", "ats": "workable", "slug": "huggingface"},
      {"name": "DuckDuckGo",   "ats": "recruitee", "slug": "duckduckgo"},
      {"name": "Citi",         "ats": "workday",   "slug": "citi", "region": "wd1", "site": "CitiCareers"},
      ...
    ]
`region`/`site` only matter for Workday; omit for every other ATS.

Requires the backend running and reachable at --api-url (default localhost:8000).
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

_TIMEOUT = 20


def load_candidates(path: Path) -> list[dict]:
    data = json.loads(path.read_text())
    if not isinstance(data, list):
        raise SystemExit(f"{path}: expected a JSON list, got {type(data).__name__}")
    return data


def already_registered(api_url: str) -> set[tuple[str, str]]:
    """(ats, slug) pairs already in the registry — never re-probe/re-add these."""
    r = requests.get(f"{api_url}/api/companies", timeout=_TIMEOUT)
    r.raise_for_status()
    return {(c["ats"], c["slug"]) for c in r.json()}


def add_one(api_url: str, c: dict) -> dict:
    """POST one candidate. The backend does the actual live-verification —
    this call either succeeds (board confirmed live) or 422s (couldn't verify)."""
    body = {
        "slug": c["slug"],
        "name": c["name"],
        "ats": c["ats"],
        "employer_type": c.get("employer_type", "for_profit"),
        "enabled": True,
    }
    if c["ats"] == "workday":
        body["region"] = c.get("region", "wd1")
        body["site"] = c.get("site", "External")
    r = requests.post(f"{api_url}/api/companies", json=body, timeout=_TIMEOUT)
    if r.status_code == 200:
        data = r.json()
        return {"name": c["name"], "ats": c["ats"], "slug": c["slug"],
                "ok": True, "already_existed": data.get("already_existed", False)}
    return {"name": c["name"], "ats": c["ats"], "slug": c["slug"],
            "ok": False, "error": r.text[:200]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("candidates_file", type=Path)
    ap.add_argument("--api-url", default="http://127.0.0.1:8000")
    ap.add_argument("--dry-run", action="store_true", help="Print what would happen, add nothing")
    ap.add_argument("--no-export", action="store_true", help="Skip the export-to-seed step at the end")
    ap.add_argument("--workers", type=int, default=6, help="Concurrent verify+add calls (default 6)")
    args = ap.parse_args()

    candidates = load_candidates(args.candidates_file)
    print(f"Loaded {len(candidates)} candidates from {args.candidates_file}")

    try:
        existing = already_registered(args.api_url)
    except requests.RequestException as exc:
        raise SystemExit(
            f"Could not reach the backend at {args.api_url} ({exc}). "
            f"Is it running? (uvicorn / scripts/run.sh)"
        ) from exc

    new = [c for c in candidates if (c["ats"], c["slug"]) not in existing]
    skipped = len(candidates) - len(new)
    print(f"{skipped} already registered, {len(new)} to try" + (" (dry run)" if args.dry_run else ""))

    if args.dry_run:
        for c in new:
            print(f"  WOULD ADD  {c['ats']:<15} {c['slug']:<25} {c['name']}")
        return

    added, already, failed = [], [], []
    # Concurrent across candidates — safe because the backend's own per-domain
    # rate limiter (shared process-wide) still serializes any two candidates
    # on the same ATS domain. This only removes queuing between UNRELATED
    # domains (a Lever candidate has no reason to wait on an Ashby one).
    workers = max(1, args.workers)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(add_one, args.api_url, c): c for c in new}
        for future in as_completed(futures):
            result = future.result()
            c = futures[future]
            if not result["ok"]:
                failed.append(result)
                print(f"  FAIL  {c['ats']:<15} {c['slug']:<25} {c['name']:<30} {result['error']}")
            elif result["already_existed"]:
                already.append(result)
                print(f"  DUP   {c['ats']:<15} {c['slug']:<25} {c['name']}")
            else:
                added.append(result)
                print(f"  OK    {c['ats']:<15} {c['slug']:<25} {c['name']}")

    print(f"\n{len(added)} added, {len(already)} already existed, {len(failed)} failed to verify")

    if added and not args.no_export:
        r = requests.post(f"{args.api_url}/api/companies/export-to-seed", timeout=_TIMEOUT * 2)
        r.raise_for_status()
        result = r.json()
        print(f"Exported {result.get('count', 0)} companies to sources.discovered.yaml")

    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
