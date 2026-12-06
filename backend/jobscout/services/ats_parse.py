"""Parse ATS URLs and detect embedded boards in careers-page HTML.

Single source for URL patterns used by ``extract_ats_from_urls.py`` and the API
``parse_company_url`` helper (imported from here to avoid drift).
"""

from __future__ import annotations

import re
from typing import Any

# Supported JobScout slug ATS (excludes workday tuple keys for plain slug validation).
SLUG_ATS_WITH_ADAPTER = frozenset({
    "greenhouse", "lever", "ashby", "workable", "rippling", "recruitee",
    "smartrecruiters", "breezy", "teamtailor", "personio", "trakstar_hire",
    "polymer",
})

_SLUG_CHAR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_JUNK_SLUG_RE = re.compile(
    r"^(\.+|%20|adapter:|zuvaAS|\.\.\.)$|^\s*$",
    re.IGNORECASE,
)

_URL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(
        r"^https?://(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/"
        r"([A-Za-z0-9._-]+)(?:/|$)"
    )),
    ("lever", re.compile(
        r"^https?://jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9._-]+)(?:/|$)"
    )),
    ("ashby", re.compile(
        r"^https?://jobs\.ashbyhq\.com/([A-Za-z0-9._-]+)(?:/|$)"
    )),
    ("smartrecruiters", re.compile(
        r"^https?://(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9._-]+)(?:/|$)"
    )),
    ("workable", re.compile(
        r"^https?://apply\.workable\.com/([A-Za-z0-9._-]+)(?:/|$)"
    )),
    ("rippling", re.compile(
        r"^https?://ats\.rippling\.com/([A-Za-z0-9._-]+)(?:/|$)"
    )),
    ("recruitee", re.compile(
        r"^https?://([A-Za-z0-9-]+)\.recruitee\.com(?:/|$)"
    )),
    ("breezy", re.compile(r"^https?://([A-Za-z0-9-]+)\.breezy\.hr(?:/|$)")),
    ("teamtailor", re.compile(r"^https?://([A-Za-z0-9-]+)\.teamtailor\.com(?:/|$)")),
    ("personio", re.compile(
        r"^https?://([A-Za-z0-9-]+)\.jobs\.personio\.(?:de|com)(?:/|$)"
    )),
    ("trakstar_hire", re.compile(
        r"^https?://([A-Za-z0-9-]+)\.(?:hire\.trakstar\.com|recruiterbox\.com)(?:/|$)"
    )),
    ("polymer", re.compile(r"^https?://jobs\.polymer\.co/([A-Za-z0-9._-]+)(?:/|$)")),
]

_WORKDAY_URL_RE = re.compile(
    r"^https?://([A-Za-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/"
    r"(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)"
)

# Embedded-board detection (careers pages) — order matters for greedy alternation.
_EMBED_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(
        r"(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/"
        r"(?:embed/job_board\?for=|v1/boards/)?([A-Za-z0-9._-]+)",
        re.IGNORECASE,
    )),
    ("greenhouse", re.compile(r"gh_jid[=:]?\s*['\"]?\d+", re.IGNORECASE)),  # marker only
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("smartrecruiters", re.compile(
        r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9._-]+)", re.IGNORECASE
    )),
    ("recruitee", re.compile(r"([A-Za-z0-9-]+)\.recruitee\.com", re.IGNORECASE)),
    ("rippling", re.compile(r"ats\.rippling\.com/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("breezy", re.compile(r"([A-Za-z0-9-]+)\.breezy\.hr", re.IGNORECASE)),
    ("teamtailor", re.compile(r"([A-Za-z0-9-]+)\.teamtailor\.com", re.IGNORECASE)),
    ("personio", re.compile(
        r"([A-Za-z0-9-]+)\.jobs\.personio\.(?:de|com)", re.IGNORECASE
    )),
    ("trakstar_hire", re.compile(
        r"([A-Za-z0-9-]+)\.(?:hire\.trakstar\.com|recruiterbox\.com)", re.IGNORECASE
    )),
    ("polymer", re.compile(r"jobs\.polymer\.co/([A-Za-z0-9._-]+)", re.IGNORECASE)),
]

_LOGIN_PATH_RE = re.compile(
    r"(login|sign-?in|auth|sso|oauth|password|register|account/create)",
    re.IGNORECASE,
)


def normalize_url(url: str) -> str:
    """Strip query/fragment for matching; lowercase scheme/host only."""
    u = url.strip()
    u = u.split("?", 1)[0].split("#", 1)[0]
    if "://" in u:
        scheme, rest = u.split("://", 1)
        if "/" in rest:
            host, path = rest.split("/", 1)
            path = "/" + path
        else:
            host, path = rest, ""
        return f"{scheme.lower()}://{host.lower()}{path}"
    return u


_NON_BOARD_HOST_MARKERS = (
    "support.greenhouse.io",
    "developers.greenhouse.io",
    "learn.greenhouse.io",
    "www.greenhouse.io/",
    "greenhouse.io/blog",
    "greenhouse.io/resources",
)


def is_malformed_slug(slug: str) -> bool:
    """Reject junk sheet values before probing."""
    s = (slug or "").strip()
    if not s or len(s) > 120:
        return True
    if _JUNK_SLUG_RE.search(s):
        return True
    if "%" in s and re.search(r"%[0-9a-f]{2}", s, re.IGNORECASE):
        return True
    return bool(s.endswith("...") or " ..." in s)


def is_valid_slug_chars(slug: str) -> bool:
    """True when *slug* looks like a real ATS board token."""
    s = (slug or "").strip()
    if is_malformed_slug(s):
        return False
    return bool(_SLUG_CHAR_RE.match(s))


def parse_ats_url(url: str) -> dict[str, str] | None:
    """Extract ``{ats, slug[, region, site]}`` from a job or careers URL."""
    url = normalize_url(url)
    if not url.lower().startswith(("http://", "https://")):
        return None
    workday_match = _WORKDAY_URL_RE.match(url)
    if workday_match:
        tenant, region, site = workday_match.groups()
        return {"ats": "workday", "slug": tenant, "region": region, "site": site}
    for ats, pattern in _URL_PATTERNS:
        match = pattern.match(url)
        if match:
            return {"ats": ats, "slug": match.group(1)}
    return None


def _embed_match_allowed(ats: str, match: re.Match[str], html: str) -> bool:
    """Reject marketing/docs links and substring false positives."""
    span = match.span()
    start = max(0, span[0] - 96)
    end = min(len(html), span[1] + 96)
    ctx = html[start:end].lower()
    for bad in _NON_BOARD_HOST_MARKERS:
        if bad in ctx:
            return False
    if ats == "lever" and "jobs.lever.co/" not in ctx and "jobs.eu.lever.co/" not in ctx:
        return False
    if ats == "greenhouse":
        if "embed/job_board?for=" in ctx or "boards" in ctx or "job-boards" in ctx:
            return True
        if "for=" in ctx and "embed/job_board" not in ctx:
            return False
    return not (ats == "smartrecruiters" and "smartrecruiters.com/" not in ctx)


def detect_ats_embeds_in_html(html: str) -> list[dict[str, str]]:
    """Find ATS board slugs embedded in iframes, scripts, links, or inline JSON."""
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    workday_matches = _WORKDAY_URL_RE.finditer(html)
    for m in workday_matches:
        if not _embed_match_allowed("workday", m, html):
            continue
        tenant, region, site = m.groups()
        key = ("workday", tenant.lower())
        if key not in seen:
            seen.add(key)
            found.append({
                "ats": "workday", "slug": tenant, "region": region, "site": site,
            })

    for ats, pattern in _EMBED_PATTERNS:
        if ats == "greenhouse" and "gh_jid" in pattern.pattern:
            continue
        for m in pattern.finditer(html):
            if not (m.lastindex and m.group(1)):
                continue
            if not _embed_match_allowed(ats, m, html):
                continue
            slug = m.group(1)
            if not is_valid_slug_chars(slug):
                continue
            key = (ats, slug.lower())
            if key in seen:
                continue
            seen.add(key)
            entry: dict[str, str] = {"ats": ats, "slug": slug}
            found.append(entry)
    return found


def careers_page_fetchable(url: str) -> bool:
    """Skip URLs that are not plain http(s) careers pages."""
    u = normalize_url(url)
    if not u.lower().startswith(("http://", "https://")):
        return False
    return _LOGIN_PATH_RE.search(u) is None


def sheet_ats_normalize(type_ats: str) -> str:
    """Map spreadsheet type_ats to internal adapter name."""
    t = (type_ats or "").strip().lower().replace("-", "_")
    aliases = {
        "trakstar": "trakstar_hire",
        "recruiterbox": "trakstar_hire",
        "greenhouse_io": "greenhouse",
    }
    return aliases.get(t, t)


def source_entry_key(parsed: dict[str, Any]) -> tuple[str, str]:
    """Dedup key (ats, slug) — SmartRecruiters keeps case-sensitive slug."""
    ats = str(parsed["ats"]).lower()
    slug = str(parsed["slug"])
    if ats == "smartrecruiters":
        return (ats, slug)
    return (ats, slug.lower())


def preserve_probe_slug(ats: str, slug: str) -> str:
    """Return slug token as required by the remote board API."""
    if ats == "smartrecruiters":
        return slug.strip()
    return slug.strip()