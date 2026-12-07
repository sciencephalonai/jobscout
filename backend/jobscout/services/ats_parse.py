"""Parse ATS URLs and detect embedded boards in careers-page HTML.

Single source for URL patterns used by ``extract_ats_from_urls.py`` and the API
``parse_company_url`` helper (imported from here to avoid drift).

Identity keys (inventory / cache / dedupe / append / apply / registry projection):
use :func:`source_identity_key` / :func:`cache_key_string` everywhere — do not
hand-roll lowercasing. SmartRecruiters tokens are case-sensitive; other slug ATS
fold case; Workday identity is ``(tenant, region, site)`` (see
:func:`source_identity_key` docstring).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

_LOCALE_RE = re.compile(r"^[a-z]{2}[-_][A-Za-z]{2}$")  # en-US / en_us — match workday.py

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

# Path-segment login markers (do NOT match /authors, /authentic-jobs, …).
_LOGIN_PATH_RE = re.compile(
    r"(?:^|/)"
    r"(?:login|sign-?in|auth|sso|oauth|password|register|account/create)"
    r"(?:/|$|\?|#)",
    re.IGNORECASE,
)

# Path tokens that must never be treated as board slugs.
_RESERVED_SLUGS = frozenset({
    "embed", "job_board", "v1", "jobs", "api", "www", "app", "cdn",
    "status", "support", "blog", "help",
})

_SUBDOMAIN_ATS = frozenset({"recruitee", "breezy", "teamtailor", "personio"})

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

# Unanchored Workday URLs in HTML — locale segment resolved via :func:`_workday_board_from_url`.
_WORKDAY_HTML_RE = re.compile(
    r"https?://[A-Za-z0-9-]+\.wd\d+\.myworkdayjobs\.com/[^\s\"'<>#]+",
    re.IGNORECASE,
)


def _workday_board_from_url(url: str) -> dict[str, str] | None:
    """Parse tenant/region/site from a Workday careers URL (locale-aware)."""
    try:
        parsed = urlparse(url.strip())
    except Exception:  # noqa: BLE001
        return None
    host = (parsed.hostname or "").lower()
    if not host.endswith("myworkdayjobs.com"):
        return None
    parts = host.split(".")
    if len(parts) < 4:
        return None
    tenant, region = parts[0], parts[1]
    segments = [s for s in parsed.path.split("/") if s]
    if segments and _LOCALE_RE.match(segments[0]):
        segments = segments[1:]
    if not tenant or not region or not segments:
        return None
    site = segments[0].split("?")[0].split("#")[0]
    if not site:
        return None
    return {"tenant": tenant, "region": region, "site": site}

# Greenhouse embed: read for=/board= BEFORE any path-token capture.
_GH_EMBED_FOR_RE = re.compile(
    r"(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/"
    r"embed/job_board\?(?:[^\"'\s<>]*?)/(?:for|board)=([A-Za-z0-9._-]+)"
    r"|"
    r"(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/"
    r"embed/job_board\?(?:[^\"'\s<>]*?)(?:^|[?&])(?:for|board)=([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_GH_EMBED_FOR_SIMPLE = re.compile(
    r"(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/"
    r"embed/job_board\?[^\"'\s<>]*?(?:for|board)=([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_GH_BOARDS_PATH_RE = re.compile(
    r"(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/"
    r"(?:v1/boards/)?([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)

# Subdomain ATS: require a URL boundary so emails / www.cdn.status hosts fail.
_SUBDOMAIN_EMBED: list[tuple[str, re.Pattern[str]]] = [
    ("recruitee", re.compile(
        r"(?<![A-Za-z0-9@._-])https?://([A-Za-z0-9-]+)\.recruitee\.com(?:[/\"'\s>]|$)",
        re.IGNORECASE,
    )),
    ("breezy", re.compile(
        r"(?<![A-Za-z0-9@._-])https?://([A-Za-z0-9-]+)\.breezy\.hr(?:[/\"'\s>]|$)",
        re.IGNORECASE,
    )),
    ("teamtailor", re.compile(
        r"(?<![A-Za-z0-9@._-])https?://([A-Za-z0-9-]+)\.teamtailor\.com(?:[/\"'\s>]|$)",
        re.IGNORECASE,
    )),
    ("personio", re.compile(
        r"(?<![A-Za-z0-9@._-])https?://([A-Za-z0-9-]+)\.jobs\.personio\.(?:de|com)"
        r"(?:[/\"'\s>]|$)",
        re.IGNORECASE,
    )),
]

_EMBED_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("smartrecruiters", re.compile(
        r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9._-]+)", re.IGNORECASE
    )),
    ("rippling", re.compile(r"ats\.rippling\.com/([A-Za-z0-9._-]+)", re.IGNORECASE)),
    ("trakstar_hire", re.compile(
        r"([A-Za-z0-9-]+)\.(?:hire\.trakstar\.com|recruiterbox\.com)", re.IGNORECASE
    )),
    ("polymer", re.compile(r"jobs\.polymer\.co/([A-Za-z0-9._-]+)", re.IGNORECASE)),
]

_NON_BOARD_HOST_MARKERS = (
    "support.greenhouse.io",
    "developers.greenhouse.io",
    "learn.greenhouse.io",
    "www.greenhouse.io/",
    "greenhouse.io/blog",
    "greenhouse.io/resources",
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
    if s.lower() in _RESERVED_SLUGS:
        return False
    return bool(_SLUG_CHAR_RE.match(s))


def parse_ats_url(url: str) -> dict[str, str] | None:
    """Extract ``{ats, slug[, region, site]}`` from a job or careers URL."""
    # Preserve query for Greenhouse embed ?for= before normalize strips it.
    raw = url.strip()
    raw_lower = raw.lower()
    if "greenhouse.io/embed/job_board" in raw_lower and ("for=" in raw_lower or "board=" in raw_lower):
        m = _GH_EMBED_FOR_SIMPLE.search(raw)
        if m and is_valid_slug_chars(m.group(1)):
            return {"ats": "greenhouse", "slug": m.group(1)}

    url_n = normalize_url(raw)
    if not url_n.lower().startswith(("http://", "https://")):
        return None
    wd = _workday_board_from_url(url_n)
    if wd:
        return {
            "ats": "workday",
            "slug": wd["tenant"],
            "region": wd["region"],
            "site": wd["site"],
        }
    for ats, pattern in _URL_PATTERNS:
        match = pattern.match(url_n)
        if match:
            slug = match.group(1)
            if ats in _SUBDOMAIN_ATS and slug.lower() in _RESERVED_SLUGS:
                return None
            if (
                not is_valid_slug_chars(slug)
                and ats != "smartrecruiters"
                and not _SLUG_CHAR_RE.match(slug)
            ):
                return None
            return {"ats": ats, "slug": slug}
    return None


def _greenhouse_context_ok(match: re.Match[str], html: str) -> bool:
    """Accept Greenhouse only with a real boards host or embed for= nearby."""
    span = match.span()
    start = max(0, span[0] - 96)
    end = min(len(html), span[1] + 96)
    ctx = html[start:end].lower()
    for bad in _NON_BOARD_HOST_MARKERS:
        if bad in ctx:
            return False
    if "embed/job_board" in ctx and ("for=" in ctx or "board=" in ctx):
        return True
    # Reject bare "boards" word coincidences without a greenhouse boards host.
    return bool(re.search(
        r"(?:boards(?:\.eu)?|job-boards(?:\.eu)?)\.greenhouse\.io/", ctx,
    ))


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
        return _greenhouse_context_ok(match, html)
    return not (ats == "smartrecruiters" and "smartrecruiters.com/" not in ctx)


def _slug_ok_for_ats(ats: str, slug: str) -> bool:
    if not slug or slug.lower() in _RESERVED_SLUGS:
        return False
    if ats in _SUBDOMAIN_ATS and slug.lower() in {"www", "status", "cdn", "app", "api"}:
        return False
    return is_valid_slug_chars(slug)


def detect_ats_embeds_in_html(html: str) -> list[dict[str, str]]:
    """Find ATS board slugs embedded in iframes, scripts, links, or inline JSON."""
    found: list[dict[str, str]] = []
    # Workday seen key includes region+site so two sites of one tenant both keep.
    seen: set[tuple[str, ...]] = set()

    for m in _WORKDAY_HTML_RE.finditer(html):
        wd = _workday_board_from_url(m.group(0))
        if not wd:
            continue
        tenant, region, site = wd["tenant"], wd["region"], wd["site"]
        key = source_identity_key("workday", tenant, region=region, site=site)
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "ats": "workday", "slug": tenant, "region": region, "site": site,
        })

    # Greenhouse embed ?for= first so path token "embed" is never captured.
    for m in _GH_EMBED_FOR_SIMPLE.finditer(html):
        slug = m.group(1)
        if not _slug_ok_for_ats("greenhouse", slug):
            continue
        if not _greenhouse_context_ok(m, html):
            continue
        key = source_identity_key("greenhouse", slug)
        if key in seen:
            continue
        seen.add(key)
        found.append({"ats": "greenhouse", "slug": slug})

    for m in _GH_BOARDS_PATH_RE.finditer(html):
        slug = m.group(1)
        if slug.lower() == "embed":
            continue
        if not _slug_ok_for_ats("greenhouse", slug):
            continue
        if not _greenhouse_context_ok(m, html):
            continue
        key = source_identity_key("greenhouse", slug)
        if key in seen:
            continue
        seen.add(key)
        found.append({"ats": "greenhouse", "slug": slug})

    for ats, pattern in _SUBDOMAIN_EMBED:
        for m in pattern.finditer(html):
            slug = m.group(1)
            if not _slug_ok_for_ats(ats, slug):
                continue
            key = source_identity_key(ats, slug)
            if key in seen:
                continue
            seen.add(key)
            found.append({"ats": ats, "slug": slug})

    for ats, pattern in _EMBED_PATTERNS:
        for m in pattern.finditer(html):
            if not (m.lastindex and m.group(1)):
                continue
            if not _embed_match_allowed(ats, m, html):
                continue
            slug = m.group(1)
            if not _slug_ok_for_ats(ats, slug):
                continue
            key = source_identity_key(ats, slug)
            if key in seen:
                continue
            seen.add(key)
            found.append({"ats": ats, "slug": slug})
    return found


def careers_page_fetchable(url: str) -> bool:
    """Skip URLs that are not plain http(s) careers pages (login paths excluded)."""
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return False
    # Check login on path segments of the normalized URL (query kept for markers).
    try:
        from urllib.parse import urlparse
        path_q = (urlparse(u).path or "") + ("?" + urlparse(u).query if urlparse(u).query else "")
    except Exception:  # noqa: BLE001
        path_q = u
    return _LOGIN_PATH_RE.search(path_q) is None


def is_login_path_url(url: str) -> bool:
    """True when *url* looks like an auth/login page (path-segment anchored)."""
    return not careers_page_fetchable(url) and (url or "").lower().startswith(("http://", "https://"))


def sheet_ats_normalize(type_ats: str) -> str:
    """Map spreadsheet type_ats to internal adapter name."""
    t = (type_ats or "").strip().lower().replace("-", "_")
    aliases = {
        "trakstar": "trakstar_hire",
        "recruiterbox": "trakstar_hire",
        "greenhouse_io": "greenhouse",
    }
    return aliases.get(t, t)


def source_identity_key(
    ats: str,
    slug: str,
    *,
    region: str = "wd1",
    site: str = "External",
) -> tuple[str, ...]:
    """Canonical identity for inventory, cache, dedupe, append, apply.

    - SmartRecruiters: ``(ats, slug)`` with slug case preserved (API is
      case-sensitive).
    - Other slug ATS: ``(ats, slug.lower())``.
    - Workday: ``(ats, tenant.lower(), region.lower(), site.lower())``.
      Tenant and region are case-insensitive. Site is stored as given in YAML
      but compared case-insensitively here because Workday CXS resolves the
      same board under case variants of the site path; two sites that differ
      only by case are treated as one board for dedupe/remove.
    """
    ats_l = (ats or "").strip().lower()
    slug_s = (slug or "").strip()
    if ats_l == "workday":
        return (
            ats_l,
            slug_s.lower(),
            (region or "wd1").strip().lower(),
            (site or "External").strip().lower(),
        )
    if ats_l == "smartrecruiters":
        return (ats_l, slug_s)
    return (ats_l, slug_s.lower())


def cache_key_string(
    ats: str,
    slug: str,
    *,
    region: str = "",
    site: str = "",
) -> str:
    """Stable resume/cache key string — never lowercases SR slug or Workday site."""
    ats_l = (ats or "").strip().lower()
    slug_s = (slug or "").strip()
    if ats_l == "workday":
        return (
            f"workday|{slug_s.lower()}|"
            f"{(region or 'wd1').strip().lower()}|{(site or 'External').strip()}"
        )
    if ats_l == "smartrecruiters":
        return f"smartrecruiters|{slug_s}"
    return f"{ats_l}|{slug_s.lower()}"


def source_entry_key(parsed: dict[str, Any]) -> tuple[str, ...]:
    """Dedup key from a parsed dict (``ats``/``slug`` + optional Workday fields)."""
    return source_identity_key(
        str(parsed["ats"]),
        str(parsed["slug"]),
        region=str(parsed.get("region") or "wd1"),
        site=str(parsed.get("site") or "External"),
    )


def preserve_probe_slug(ats: str, slug: str) -> str:
    """Return slug token as required by the remote board API."""
    return slug.strip()
