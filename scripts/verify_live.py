#!/usr/bin/env python3
"""Re-verify that indexed jobs are STILL open, against the employer's own ATS.

JobScout stamps ``is_active`` at ingest and never re-checks it. A posting that
closed the day after ingest still reads as active, so a shortlist built from the
index alone can be entirely dead roles. This script asks each ATS directly.

    python scripts/verify_live.py --profile <id> --limit 40 [--filters 'exp=entry&date_range=30d']
    python scripts/verify_live.py --url <single job url>

Verdicts:
  LIVE        the ATS returned this exact requisition
  DEAD        the ATS answered, and this requisition is not in it
  UNVERIFIED  no supported ATS check for this host - a human must look

UNVERIFIED is never reported as LIVE. Aggregator links (Adzuna, Himalayas,
Simplify) resolve to a redirect, not an employer requisition, so they cannot be
verified here by design - chase the direct posting instead.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
TIMEOUT = 25


# _fetch's None return conflated two different things: "the ATS answered 404 —
# this posting is confirmedly gone" and "couldn't reach the ATS at all" (DNS,
# timeout, 5xx). check_greenhouse/check_lever treated every None as the former
# and reported DEAD — so a transient network blip during a scan misreported a
# still-open job as closed. HttpNotFound distinguishes the one case that's
# actually a real signal from every other failure, which stays UNVERIFIED.
class HttpNotFound(Exception):
    """Raised by _fetch when the ATS answered with a real HTTP 404."""


def _fetch(url: str, payload: dict | None = None, *, raise_on_404: bool = False) -> dict | None:
    """GET, or POST when *payload* is given.

    Returns None on any transport/parse failure (timeout, DNS, 5xx, malformed
    body) — a failure to reach the ATS, not a signal about the job itself.

    ``raise_on_404`` opts a caller into distinguishing a real HTTP 404 (raises
    HttpNotFound) from every other failure (still returns None) — set it only
    where a 404 on THIS exact URL is itself the definitive "gone" signal
    (Greenhouse/Lever's single-job endpoints). Workday/Ashby's endpoints are a
    board/tenant SEARCH, not a single-job lookup — a 404 there means "board
    doesn't exist," not "this job is gone," so they leave it False and keep
    treating it as an ordinary unreachable-ATS case (UNVERIFIED).
    """
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if raise_on_404 and exc.code == 404:
            raise HttpNotFound(url) from None
        return None
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
        return None


def check_workday(url: str) -> tuple[str, str]:
    """Workday CXS. The human page is a SPA that returns 200 even for a dead req,
    so match the requisition id inside the tenant's own job search instead."""
    m = re.match(r"https://([^.]+)\.(wd\d+)\.myworkdayjobs\.com/(?:en-US/)?([^/]+)/job/(.+)", url)
    if not m:
        return "UNVERIFIED", "workday url shape not recognised"
    tenant, region, site, path = m.groups()
    req_id = path.rstrip("/").split("_")[-1].split("-")[0]
    host = f"{tenant}.{region}.myworkdayjobs.com"
    body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": req_id}
    d = _fetch(f"https://{host}/wday/cxs/{tenant}/{site}/jobs", body)
    if d is None:
        return "UNVERIFIED", "workday cxs unreachable"
    for p in d.get("jobPostings") or []:
        if req_id in (p.get("externalPath") or ""):
            return "LIVE", f"{p.get('title')} | {p.get('postedOn')}"
    return "DEAD", f"req {req_id} absent from tenant search"


def check_greenhouse(url: str) -> tuple[str, str]:
    """Greenhouse board API. Handles both boards.greenhouse.io and gh_jid embeds."""
    jid = None
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    if "gh_jid" in q:
        jid = q["gh_jid"][0]
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([^/?]+)/jobs/(\d+)", url)
    board = m.group(1) if m else None
    if m and not jid:
        jid = m.group(2)
    if not board:
        host = urllib.parse.urlparse(url).netloc
        board = host.split(".")[0] if host else None
    if not (board and jid):
        return "UNVERIFIED", "greenhouse board/job id not derivable"
    try:
        d = _fetch(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}", raise_on_404=True)
    except HttpNotFound:
        return "DEAD", f"job {jid} not on board {board}"
    if d is None:
        return "UNVERIFIED", "greenhouse api unreachable"
    return "LIVE", f"{d.get('title')} | updated {d.get('updated_at')}"


def check_lever(url: str) -> tuple[str, str]:
    m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
    if not m:
        return "UNVERIFIED", "lever url shape not recognised"
    company, jid = m.groups()
    try:
        d = _fetch(f"https://api.lever.co/v0/postings/{company}/{jid}", raise_on_404=True)
    except HttpNotFound:
        return "DEAD", "posting not returned by lever api"
    if d is None:
        return "UNVERIFIED", "lever api unreachable"
    return "LIVE", str(d.get("text"))


def check_ashby(url: str) -> tuple[str, str]:
    m = re.search(r"jobs\.ashbyhq\.com/([^/?]+)/([0-9a-f-]{36})", url)
    if not m:
        return "UNVERIFIED", "ashby url shape not recognised"
    board, jid = m.groups()
    d = _fetch(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=false")
    if d is None:
        return "UNVERIFIED", "ashby board unreachable"
    for p in d.get("jobs") or []:
        if p.get("id") == jid:
            return "LIVE", f"{p.get('title')} | {p.get('publishedAt')}"
    return "DEAD", f"posting {jid} absent from ashby board"


# Aggregators resolve to a redirect, never to an employer requisition. Naming them
# explicitly keeps them out of LIVE rather than letting a 200 imply an open role.
AGGREGATORS = ("adzuna.com", "himalayas.app", "simplify.jobs", "remoteok.com", "jobicy.com")

CHECKERS = (
    ("myworkdayjobs.com", check_workday),
    ("greenhouse.io", check_greenhouse),
    ("gh_jid=", check_greenhouse),
    ("jobs.lever.co", check_lever),
    ("jobs.ashbyhq.com", check_ashby),
)


def verify(url: str) -> tuple[str, str]:
    if not url:
        return "UNVERIFIED", "no url"
    for host in AGGREGATORS:
        if host in url:
            return "UNVERIFIED", "aggregator redirect - find the direct employer posting"
    for marker, fn in CHECKERS:
        if marker in url:
            return fn(url)
    return "UNVERIFIED", "no ATS checker for this host"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="verify a single job url")
    ap.add_argument("--profile", help="profile id, to pull candidates from the local API")
    ap.add_argument("--filters", default="exp=entry&date_range=30d", help="extra query string")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--api", default="http://localhost:8001")
    a = ap.parse_args()

    if a.url:
        v, why = verify(a.url)
        print(f"{v:<11} {why}")
        return 0 if v == "LIVE" else 1

    if not a.profile:
        ap.error("pass --url or --profile")

    q = f"profile_id={a.profile}&page_size={a.limit}&{a.filters}"
    d = _fetch(f"{a.api}/api/jobs?{q}")
    if d is None:
        print("could not reach the local API - is ./scripts/run.sh up?", file=sys.stderr)
        return 2

    counts: dict[str, int] = {}
    for j in d.get("jobs") or []:
        v, why = verify(j.get("url") or "")
        counts[v] = counts.get(v, 0) + 1
        if v != "DEAD":
            print(f"{v:<11} {(j.get('company') or '')[:26]:<26} {(j.get('title') or '')[:46]:<46} {why[:60]}")
    print("\n" + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
