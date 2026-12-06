"""Live ATS board probes through CompliantHttpClient.

Scripts (``validate_sources.py``, ``extract_ats_from_urls.py``) and tests use
this module. The FastAPI ``_probe_ats_slug`` in ``api/main.py`` mirrors the same
endpoints but uses ``requests`` for the hot API path; keep behavior aligned.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from jobscout.adapters.base import CompliantHttpClient
from jobscout.services.ats_parse import preserve_probe_slug

WORKDAY_EXTRA_TIMEOUT = 4.0
WORKDAY_MAX_CONSECUTIVE_FAILURES = 5
_workday_fail_streak: dict[str, int] = {}


def make_validation_http_client() -> CompliantHttpClient:
    """Polite client for bulk validate/extract probes (API 0.25s, careers ≥1s, Workday ≥2s)."""
    return CompliantHttpClient(api_delay=0.25, min_crawl_delay=1.0, workday_delay=2.0)


@dataclass
class ProbeResult:
    """Outcome of one polite ATS probe."""

    valid: bool
    job_count: int = 0
    sample_title: str | None = None
    http_status: int | None = None
    error: str | None = None
    final_url: str | None = None


def probe_ats_board(
    ats: str,
    slug: str,
    http: CompliantHttpClient,
    *,
    region: str = "wd1",
    site: str = "External",
    timeout: float | None = None,
) -> ProbeResult:
    """Probe one board slug via CompliantHttpClient (robots + rate limit)."""
    slug = preserve_probe_slug(ats, slug)
    try:
        if ats == "greenhouse":
            return _probe_greenhouse(slug, http)
        if ats == "lever":
            return _probe_lever(slug, http)
        if ats == "ashby":
            return _probe_ashby(slug, http)
        if ats == "workable":
            return _probe_workable(slug, http)
        if ats == "rippling":
            return _probe_rippling(slug, http)
        if ats == "recruitee":
            return _probe_recruitee(slug, http)
        if ats == "smartrecruiters":
            return _probe_smartrecruiters(slug, http)
        if ats == "breezy":
            return _probe_breezy(slug, http)
        if ats == "teamtailor":
            return _probe_teamtailor(slug, http)
        if ats == "personio":
            return _probe_personio(slug, http)
        if ats == "trakstar_hire":
            return _probe_trakstar(slug, http)
        if ats == "polymer":
            return _probe_polymer(slug, http)
        if ats == "workday":
            return _probe_workday(slug, region, site, http, timeout)
        return ProbeResult(valid=False, error=f"probe not supported for {ats}")
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(valid=False, error=str(exc))


def _status_result(r: Any, *, valid: bool, job_count: int = 0,
                    sample_title: str | None = None,
                    error: str | None = None) -> ProbeResult:
    return ProbeResult(
        valid=valid,
        job_count=job_count,
        sample_title=sample_title,
        http_status=getattr(r, "status_code", None),
        error=error,
        final_url=str(r.url) if getattr(r, "url", None) else None,
    )


def _probe_greenhouse(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        jobs = (r.json() or {}).get("jobs") or []
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_lever(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data = r.json()
        if not isinstance(data, list):
            return _status_result(r, valid=False, error="unexpected response shape")
        titles = [str(j.get("text") or "") for j in data]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_ashby(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = (
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
        "?includeCompensation=true"
    )
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        jobs = [
            j for j in (r.json() or {}).get("jobs") or []
            if j.get("isListed") is not False
        ]
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_workable(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        jobs = (r.json() or {}).get("jobs") or []
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_rippling(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data = r.json()
        jobs = data if isinstance(data, list) else (data.get("items") or [])
        titles = [str(j.get("name") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_recruitee(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://{slug}.recruitee.com/api/offers/"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        offers = (r.json() or {}).get("offers") or []
        titles = [str(o.get("title") or "") for o in offers]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_smartrecruiters(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=5"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data = r.json() or {}
        jobs = data.get("content") or []
        total = int(data.get("totalFound", len(jobs)))
        titles = [str(p.get("name") or "") for p in jobs]
        return _status_result(r, valid=True, job_count=total,
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_breezy(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://{slug}.breezy.hr/json?verbose=true"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        jobs = r.json()
        if not isinstance(jobs, list):
            return _status_result(r, valid=False, error="unexpected response shape")
        titles = [str(j.get("name") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_teamtailor(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://{slug}.teamtailor.com/jobs.json"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        items = (r.json() or {}).get("items") or []
        titles = [str(i.get("title") or "") for i in items]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_personio(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://{slug}.jobs.personio.de/xml?language=en"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        try:
            positions = ET.fromstring(r.text).findall("position")
        except ET.ParseError:
            return _status_result(r, valid=False, error="unexpected response shape")
        sample = None
        if positions:
            name_el = positions[0].find("name")
            sample = name_el.text if name_el is not None else None
        return _status_result(r, valid=True, job_count=len(positions), sample_title=sample)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_trakstar(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://jsapi.recruiterbox.com/v1/openings?client_name={slug}&limit=5"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data = r.json() or {}
        objects = data.get("objects") or []
        total = int((data.get("meta") or {}).get("total", len(objects)))
        titles = [str(o.get("title") or "") for o in objects]
        return _status_result(r, valid=True, job_count=total,
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_polymer(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.polymer.co/v1/hire/organizations/{slug}/jobs"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data = r.json() or {}
        items = data.get("items") or []
        total = int((data.get("meta") or {}).get("total", len(items)))
        titles = [str(i.get("title") or "") for i in items]
        return _status_result(r, valid=True, job_count=total,
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_workday(
    slug: str,
    region: str,
    site: str,
    http: CompliantHttpClient,
    timeout: float | None,
) -> ProbeResult:
    host = f"{slug}.{region}.myworkdayjobs.com"
    streak = _workday_fail_streak.get(host, 0)
    if streak >= WORKDAY_MAX_CONSECUTIVE_FAILURES:
        return ProbeResult(
            valid=False,
            error=f"workday host paused after {streak} consecutive failures",
        )
    url = f"https://{host}/wday/cxs/{slug}/{site}/jobs"
    r = http.post(
        url,
        json={"limit": 5, "offset": 0, "searchText": "", "appliedFacets": {}},
        api_source=True,
    )
    if r.status_code == 200:
        _workday_fail_streak[host] = 0
        data = r.json() or {}
        jobs = data.get("jobPostings") or []
        total = int(data.get("total", len(jobs)))
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=total,
                              sample_title=titles[0] if titles else None)
    if r.status_code in (429, 503) or r.status_code >= 400:
        _workday_fail_streak[host] = streak + 1
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def slug_probe_variants(slug: str) -> list[str]:
    """Generate case/hyphen variants to test for wrong_slug recovery."""
    base = slug.strip()
    variants: list[str] = []
    seen: set[str] = {base}

    def add(v: str) -> None:
        if v and v not in seen:
            seen.add(v)
            variants.append(v)

    add(base.lower())
    add(base.upper())
    if "-" in base:
        add(base.lower().replace("-", ""))
        add(base.replace("-", "_"))
    if "_" in base:
        add(base.replace("_", "-"))
    return variants


@dataclass
class PrescreenRow:
    """Optional cache row from probe_prescreen.jsonl."""

    ats: str
    slug: str
    status: str
    jobs: int = 0
    err: str = ""
    titles: list[str] | None = None

    @property
    def is_known_dead(self) -> bool:
        st = str(self.status).strip().lower()
        if st in ("404", "err", "dead", "error", "not found", "not_found"):
            return True
        err_l = (self.err or "").strip().lower()
        if "not found" in err_l or err_l == "404":
            return True
        return st.isdigit() and st.startswith("4")


def prescreen_lookup_key(ats: str, slug: str) -> tuple[str, str]:
    """Key for prescreen maps (SmartRecruiters preserves case)."""
    ats_l = ats.lower()
    if ats_l == "smartrecruiters":
        return (ats_l, slug.strip())
    return (ats_l, slug.lower())


def load_prescreen_cache(path: str | None) -> dict[tuple[str, str], PrescreenRow]:
    """Load optional JSONL prescreen cache keyed by (ats, slug lower)."""
    if not path:
        return {}
    import json
    from pathlib import Path

    out: dict[tuple[str, str], PrescreenRow] = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        ats = str(row.get("ats", "")).lower()
        slug_raw = str(row.get("slug", "")).strip()
        if not ats or not slug_raw:
            continue
        key = prescreen_lookup_key(ats, slug_raw)
        raw_titles = row.get("titles")
        titles: list[str] | None = None
        if isinstance(raw_titles, list):
            titles = [str(t) for t in raw_titles if t]
        out[key] = PrescreenRow(
            ats=ats,
            slug=slug_raw,
            status=str(row.get("status", "")),
            jobs=int(row.get("jobs") or 0),
            err=str(row.get("err") or ""),
            titles=titles,
        )
    return out


def classify_probe(valid: bool, job_count: int) -> str:
    """Map probe outcome to validation class (without wrong_slug)."""
    if not valid:
        return "dead"
    if job_count >= 1:
        return "live_jobs"
    return "live_zero"