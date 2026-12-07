"""Live ATS board probes through CompliantHttpClient.

Scripts (``validate_sources.py``, ``extract_ats_from_urls.py``) and tests use
this module. The FastAPI ``_probe_ats_slug`` in ``api/main.py`` delegates to
:func:`probe_ats_board_dict` so Greenhouse (and every other ATS) shares one
probe implementation — both use ``boards-api.greenhouse.io``.
"""

from __future__ import annotations

import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

import httpx

from jobscout.adapters.base import CompliantHttpClient
from jobscout.services.ats_parse import preserve_probe_slug

# Transient / non-definitive HTTP statuses → class ``unknown``, never ``dead``.
_TRANSIENT_HTTP = frozenset({408, 425, 429, 500, 502, 503, 504})
_AUTH_HTTP = frozenset({401, 403})
_DEAD_HTTP = frozenset({404, 410})

WORKDAY_MAX_CONSECUTIVE_FAILURES = 5
_workday_fail_streak: dict[str, int] = {}
_workday_fail_lock = threading.Lock()
_jsonl_append_lock = threading.Lock()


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
            return _probe_workday(slug, region, site, http)
        return ProbeResult(valid=False, error=f"probe not supported for {ats}")
    except httpx.TimeoutException as exc:
        return ProbeResult(valid=False, error=f"timeout: {exc}")
    except httpx.RequestError as exc:
        return ProbeResult(valid=False, error=f"transport: {exc}")
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(valid=False, error=str(exc))


def probe_ats_board_dict(
    ats: str,
    slug: str,
    *,
    region: str = "wd1",
    site: str = "External",
    timeout: float = 8.0,
) -> dict[str, Any]:
    """API-facing wrapper around :func:`probe_ats_board` (shared Greenhouse host).

    Uses a short-lived CompliantHttpClient so ``/api/companies/validate`` and
    scripts cannot drift on endpoint URLs. ``timeout`` is accepted for API
    compatibility; the client session default (30s) bounds the request.
    """
    _ = timeout  # session-level bound; kept so callers need not change
    http = make_validation_http_client()
    try:
        result = probe_ats_board(ats, slug, http, region=region, site=site)
    finally:
        http.close()
    out: dict[str, Any] = {
        "valid": result.valid,
        "job_count": result.job_count,
        "sample_title": result.sample_title,
    }
    if result.error:
        out["error"] = result.error
    return out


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


def _json_or_unknown(r: Any) -> tuple[Any | None, ProbeResult | None]:
    """Parse JSON from a 200 response; JSON errors become unknown ProbeResult."""
    try:
        return r.json(), None
    except Exception as exc:  # noqa: BLE001 — includes json.JSONDecodeError
        return None, _status_result(
            r, valid=False, error=f"json decode error: {exc}",
        )


# Keep in sync with ``api.main.GREENHOUSE_JOBS_API`` (council M6).
GREENHOUSE_JOBS_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"


def _probe_greenhouse(slug: str, http: CompliantHttpClient) -> ProbeResult:
    # Shared host with api/main._probe_ats_slug (GREENHOUSE_JOBS_API).
    url = GREENHOUSE_JOBS_API.format(slug=slug)
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        jobs = (data or {}).get("jobs") or []
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_lever(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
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
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        jobs = [
            j for j in (data or {}).get("jobs") or []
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
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        jobs = (data or {}).get("jobs") or []
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_rippling(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        jobs = data if isinstance(data, list) else ((data or {}).get("items") or [])
        titles = [str(j.get("name") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_recruitee(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://{slug}.recruitee.com/api/offers/"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        offers = (data or {}).get("offers") or []
        titles = [str(o.get("title") or "") for o in offers]
        return _status_result(r, valid=True, job_count=len(titles),
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _probe_smartrecruiters(slug: str, http: CompliantHttpClient) -> ProbeResult:
    url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=5"
    r = http.get(url, api_source=True)
    if r.status_code == 200:
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        data = data or {}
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
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        jobs = data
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
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        items = (data or {}).get("items") or []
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
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        data = data or {}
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
        data, err = _json_or_unknown(r)
        if err is not None:
            return err
        data = data or {}
        items = data.get("items") or []
        total = int((data.get("meta") or {}).get("total", len(items)))
        titles = [str(i.get("title") or "") for i in items]
        return _status_result(r, valid=True, job_count=total,
                              sample_title=titles[0] if titles else None)
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def _workday_streak_key(tenant: str, region: str, site: str) -> str:
    """Fail-streak key per Workday (tenant, region, site) — not host alone."""
    return f"{tenant.lower()}|{region.lower()}|{site}"


def _probe_workday(
    slug: str,
    region: str,
    site: str,
    http: CompliantHttpClient,
) -> ProbeResult:
    host = f"{slug}.{region}.myworkdayjobs.com"
    key = _workday_streak_key(slug, region, site)
    with _workday_fail_lock:
        streak = _workday_fail_streak.get(key, 0)
        if streak >= WORKDAY_MAX_CONSECUTIVE_FAILURES:
            return ProbeResult(
                valid=False,
                error=f"workday host paused after {streak} consecutive failures",
            )
    url = f"https://{host}/wday/cxs/{slug}/{site}/jobs"
    try:
        r = http.post(
            url,
            json={"limit": 5, "offset": 0, "searchText": "", "appliedFacets": {}},
            api_source=True,
        )
    except Exception as exc:  # noqa: BLE001
        with _workday_fail_lock:
            _workday_fail_streak[key] = streak + 1
        return ProbeResult(valid=False, error=str(exc))

    if r.status_code == 200:
        data, err = _json_or_unknown(r)
        if err is not None:
            with _workday_fail_lock:
                _workday_fail_streak[key] = streak + 1
            return err
        with _workday_fail_lock:
            _workday_fail_streak[key] = 0
        data = data or {}
        jobs = data.get("jobPostings") or []
        total = int(data.get("total", len(jobs)))
        titles = [str(j.get("title") or "") for j in jobs]
        return _status_result(r, valid=True, job_count=total,
                              sample_title=titles[0] if titles else None)
    if r.status_code in (429, 503) or r.status_code >= 400:
        with _workday_fail_lock:
            _workday_fail_streak[key] = streak + 1
    return _status_result(r, valid=False, error=f"HTTP {r.status_code}")


def slug_probe_variants(slug: str, *, ats: str = "") -> list[str]:
    """Generate hyphen/underscore variants for wrong_slug recovery.

    Policy: variants are mechanical transforms of the *same* token (case fold,
    hyphen↔underscore, hyphen strip). They are never a different company name.
    SmartRecruiters tokens are case-sensitive — case is never changed for that
    ATS. Callers must only invoke this after a confirmed HTTP 404/410, and must
    require the variant to be live with ``job_count >= 1``.
    """
    base = slug.strip()
    variants: list[str] = []
    seen: set[str] = {base}
    ats_l = (ats or "").lower()

    def add(v: str) -> None:
        if v and v not in seen:
            seen.add(v)
            variants.append(v)

    if ats_l != "smartrecruiters":
        add(base.lower())
        add(base.upper())
    if "-" in base:
        if ats_l == "smartrecruiters":
            add(base.replace("-", ""))
            add(base.replace("-", "_"))
        else:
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
    region: str = ""
    site: str = ""

    @property
    def is_known_dead(self) -> bool:
        """True only for definitive gone boards (HTTP 404/410).

        408/429/403/401/5xx/err/transport → not dead; caller must re-probe live.
        """
        st = str(self.status).strip().lower()
        if st in ("404", "410"):
            return True
        if st.isdigit() and int(st) in _DEAD_HTTP:
            return True
        err_l = (self.err or "").strip().lower()
        return err_l in ("404", "410", "http 404", "http 410")


def classify_prescreen(ps: PrescreenRow) -> str:
    """Map prescreen cache row to the same buckets as :func:`classify_probe`."""
    if ps.is_known_dead:
        return "dead"
    st = str(ps.status).strip()
    if st.isdigit():
        code = int(st)
        if 200 <= code < 300:
            return "live_jobs" if ps.jobs >= 1 else "live_zero"
    return "unknown"


def prescreen_lookup_key(ats: str, slug: str) -> tuple[str, str]:
    """Key for prescreen maps (SmartRecruiters preserves case)."""
    ats_l = ats.lower()
    if ats_l == "smartrecruiters":
        return (ats_l, slug.strip())
    return (ats_l, slug.lower())


def load_prescreen_cache(path: str | None) -> dict[tuple[str, str], PrescreenRow]:
    """Load optional JSONL prescreen cache keyed by (ats, slug)."""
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
            region=str(row.get("region") or ""),
            site=str(row.get("site") or ""),
        )
    return out


def classify_probe(
    valid: bool | ProbeResult,
    job_count: int = 0,
    *,
    http_status: int | None = None,
    error: str | None = None,
) -> str:
    """Map probe outcome to ``live_jobs`` / ``live_zero`` / ``dead`` / ``unknown``.

    ``dead`` is ONLY HTTP 404/410 (or an explicit board-not-found). Transient
    failures (408/425/429/5xx, 401/403, timeouts, transport, JSON decode on 200,
    Workday host-paused / fail-streak, any exception) are ``unknown``.
    """
    if isinstance(valid, ProbeResult):
        probe = valid
        valid_b = probe.valid
        job_count = probe.job_count
        http_status = probe.http_status
        error = probe.error
    else:
        valid_b = bool(valid)

    if valid_b:
        return "live_jobs" if job_count >= 1 else "live_zero"

    err_l = (error or "").strip().lower()
    status = http_status

    if status in _DEAD_HTTP:
        return "dead"
    if status in _TRANSIENT_HTTP or status in _AUTH_HTTP:
        return "unknown"
    if status is not None and status >= 500:
        return "unknown"

    if any(tok in err_l for tok in (
        "timeout", "timed out", "transport", "connection",
        "json decode", "host paused", "consecutive failures",
        "requesterror", "remoteprotocol",
    )):
        return "unknown"
    if err_l.startswith("http 408") or err_l.startswith("http 425"):
        return "unknown"
    if err_l.startswith("http 429") or err_l.startswith("http 503"):
        return "unknown"
    if err_l.startswith("http 401") or err_l.startswith("http 403"):
        return "unknown"
    if err_l.startswith("http 5"):
        return "unknown"
    if err_l in ("404", "410") or err_l.startswith("http 404") or err_l.startswith("http 410"):
        return "dead"
    if (
        "not found" in err_l
        and status is None
        and ("http 404" in err_l or err_l.strip() in ("not found", "not_found"))
    ):
        return "dead"
    # Exhausted retries / generic exceptions / missing status → unknown.
    return "unknown"


def reset_workday_fail_streaks() -> None:
    """Test helper — clear Workday fail-streak state."""
    with _workday_fail_lock:
        _workday_fail_streak.clear()
