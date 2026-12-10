"""Project curated cap-exempt employers from sources config into the company
registry, so the Companies tab shows them and "Get companies" refreshes them.

`sources.yaml` (+ `sources.discovered.yaml`) stays the single source of truth;
the DuckDB `companies` table is a projection synced at startup. Adding a Workday
tenant via `scripts/probe_workday.py` therefore flows into "Get companies"
automatically on the next boot.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from jobscout.models import Company
from jobscout.relational import RelationalStore
from jobscout.sponsors import is_known_h1b_sponsor

CAP_EXEMPT_TYPES = {"university", "hospital", "nonprofit", "government"}

# Slug-based ATS that are (a) refreshable by "Get companies" (_REFRESH_ADAPTER)
# and (b) valid Company.ats values. Workable uses ``accounts``; others ``companies``.
_SLUG_ATS = ("greenhouse", "lever", "ashby", "workable")
# Every slug/token ATS the registry can round-trip back into a source-config
# entry (superset of _SLUG_ATS — Workday is excluded, it needs {tenant,region,site}).
_ALL_SLUG_ATS = (
    "greenhouse", "lever", "ashby", "workable", "rippling", "recruitee",
    "smartrecruiters", "breezy", "teamtailor", "personio", "trakstar_hire",
    "polymer",
)
# _SLUG_ATS is meant to be a strict subset of _ALL_SLUG_ATS. These two used to
# be one name that a merge duplicated with different values; keep them honest.
assert set(_SLUG_ATS) <= set(_ALL_SLUG_ATS)


def careers_url_for(
    ats: str, slug: str, region: str | None = None, site: str | None = None,
) -> str | None:
    """Human-facing careers-page URL for an ATS/slug — the single source for
    both the registry projection and the ``POST /api/companies`` Action column
    (`api/main.py` imports this; do not re-implement it there).

    Round 8 S2: this used to be two independently-hand-maintained functions
    (here, 2-arg, dict-lookup; and one in `api/main.py`, 4-arg, if-chain) that
    had DRIFTED — the other copy's smartrecruiters URL used a subdomain
    (``careers.``) that isn't the adapter's real public URL (adapters/
    smartrecruiters.py's ``_PUBLIC_URL`` uses ``jobs.``), and it was missing
    ``workable`` entirely. This version is the union, verified against each
    adapter's own base URL. ``region``/``site`` only matter for Workday (every
    other ATS ignores them); returns ``None`` for an ATS with no public-board
    URL pattern (bespoke / Oracle / direct-apply-only).
    """
    if ats == "greenhouse":
        return f"https://job-boards.greenhouse.io/{slug}"
    if ats == "lever":
        return f"https://jobs.lever.co/{slug}"
    if ats == "ashby":
        return f"https://jobs.ashbyhq.com/{slug}"
    if ats == "workable":
        return f"https://apply.workable.com/{slug}"
    if ats == "rippling":
        return f"https://ats.rippling.com/{slug}/jobs"
    if ats == "recruitee":
        return f"https://{slug}.recruitee.com"
    if ats == "smartrecruiters":
        return f"https://jobs.smartrecruiters.com/{slug}"
    if ats == "breezy":
        return f"https://{slug}.breezy.hr"
    if ats == "teamtailor":
        return f"https://{slug}.teamtailor.com"
    if ats == "personio":
        return f"https://{slug}.jobs.personio.de"
    if ats == "trakstar_hire":
        return f"https://{slug}.hire.trakstar.com"
    if ats == "polymer":
        return f"https://jobs.polymer.co/{slug}"
    if ats == "workday":
        return f"https://{slug}.{region or 'wd1'}.myworkdayjobs.com/{site or 'External'}"
    return None


def _cap_exempt_hint(employer_type: str) -> str:
    if employer_type in CAP_EXEMPT_TYPES:
        return "likely"
    if employer_type == "for_profit":
        return "no"
    return "unknown"


def register_cap_exempt_companies(relational: RelationalStore, cfg: dict[str, Any]) -> int:
    """Upsert every curated cap-exempt employer from *cfg* into the registry.

    Idempotent (keyed ``ats+slug``). Returns the number of employers upserted.
    """
    sources = cfg.get("sources", {})
    count = 0

    for ats in _SLUG_ATS:
        block = sources.get(ats, {}) or {}
        field = "accounts" if ats == "workable" else "companies"
        for entry in block.get(field, []) or []:
            if not isinstance(entry, dict):
                continue
            etype = entry.get("type")
            token = entry.get("token")
            if etype not in CAP_EXEMPT_TYPES or not token:
                continue
            relational.upsert_company(Company(
                ats=cast(Any, ats), slug=str(token), name=str(entry.get("name") or token),
                employer_type=str(etype), cap_exempt_hint="likely", enabled=True,
            ))
            count += 1

    for t in (sources.get("workday", {}) or {}).get("tenants", []) or []:
        if not isinstance(t, dict):
            continue
        etype = t.get("type") or "for_profit"
        tenant = t.get("tenant")
        site = t.get("site")
        if not tenant or not site:
            continue
        # Register all verified Workday tenants (probe_workday.py confirmed they return
        # jobs). Cap-exempt ones get "likely"; for_profit ones get "unknown" — they can
        # still sponsor H-1B, just not off-lottery.
        cap_hint = "likely" if etype in CAP_EXEMPT_TYPES else "unknown"
        relational.upsert_company(Company(
            ats="workday", slug=str(tenant), name=str(t.get("name") or tenant),
            employer_type=str(etype), region=str(t.get("region") or "wd1"),
            site=str(site), cap_exempt_hint=cap_hint, enabled=True,
        ))
        count += 1

    return count


def register_configured_companies(
    relational: RelationalStore, cfg: dict[str, Any],
) -> int:
    """Project every configured source and curated target into the registry.

    Source entries become refreshable watchlist rows. ``company_targets`` also
    carries employers whose public board is bespoke, Oracle, or known only from
    a direct careers page; those are stored as ``ats=none`` / direct-apply-only
    and therefore never handed to a scraper. Upserts remain idempotent by
    ``(ats, slug)`` and target metadata intentionally overrides generic source
    defaults for the same key.
    """
    from jobscout.services.ats_parse import source_identity_key

    sources = cfg.get("sources", {})
    # Identity keys (Workday = tenant+region+site). DB PK remains (ats, slug);
    # multi-site same tenant last-write-wins on region/site columns.
    seen: set[tuple[str, ...]] = set()
    # Written in one bulk call at the end: ~10k per-row upserts made every app
    # startup take ~45 s. Order is preserved, so later entries still win.
    batch: list[Company] = []

    for ats in _ALL_SLUG_ATS:
        block = sources.get(ats, {}) or {}
        field = "accounts" if ats == "workable" else "companies"
        for entry in block.get(field, []) or []:
            if isinstance(entry, dict):
                token = entry.get("token")
                employer_type = str(entry.get("type") or "for_profit")
                name = str(
                    entry.get("display_name") or entry.get("name") or token or ""
                )
                careers_url = entry.get("careers_url")
                size_bucket = entry.get("size")
            else:
                token = entry
                employer_type = "for_profit"
                name = str(token or "")
                careers_url = None
                size_bucket = None
            if not token:
                continue
            token = str(token)
            batch.append(Company(
                ats=cast(Any, ats),
                slug=token,
                name=name or token,
                # str(...) only when set — careers_url_for() can genuinely
                # return None for a future ATS outside _ALL_SLUG_ATS, and
                # Company.careers_url accepts that; str(None) would wrongly
                # store the literal text "None".
                careers_url=str(careers_url) if careers_url else careers_url_for(ats, token),
                employer_type=employer_type,
                size_bucket=str(size_bucket) if size_bucket else None,
                known_h1b_sponsor=is_known_h1b_sponsor(name or token),
                cap_exempt_hint=_cap_exempt_hint(employer_type),
                enabled=True,
                direct_apply_only=False,
            ))
            seen.add(source_identity_key(ats, token))

    for tenant in (sources.get("workday", {}) or {}).get("tenants", []) or []:
        if not isinstance(tenant, dict):
            continue
        token = tenant.get("tenant")
        site = tenant.get("site")
        if not token or not site:
            continue
        token = str(token)
        region = str(tenant.get("region") or "wd1")
        employer_type = str(tenant.get("type") or "for_profit")
        name = str(tenant.get("name") or token)
        wd_key = source_identity_key("workday", token, region=region, site=str(site))
        if wd_key in seen:
            continue
        batch.append(Company(
            ats="workday",
            slug=token,
            name=name,
            careers_url=careers_url_for("workday", token, region, site),
            employer_type=employer_type,
            known_h1b_sponsor=is_known_h1b_sponsor(name),
            cap_exempt_hint=_cap_exempt_hint(employer_type),
            enabled=True,
            direct_apply_only=False,
            region=region,
            site=str(site),
        ))
        seen.add(wd_key)

    for raw_target in cfg.get("company_targets", []) or []:
        if not isinstance(raw_target, dict):
            continue
        target = dict(raw_target)
        name = str(target.get("name") or target.get("slug") or "")
        if not name or not target.get("slug"):
            continue
        employer_type = str(target.get("employer_type") or "for_profit")
        target["employer_type"] = employer_type
        target.setdefault("known_h1b_sponsor", is_known_h1b_sponsor(name))
        target.setdefault(
            "cap_exempt_hint",
            _cap_exempt_hint(employer_type),
        )
        company = Company.model_validate(target)
        batch.append(company)
        seen.add((company.ats, company.slug))

    relational.upsert_companies(batch)
    return len(seen)


def _existing_source_keys(cfg: dict[str, Any]) -> set[tuple[str, ...]]:
    """Every identity key already known to sources.yaml + sources.discovered.yaml.

    Slug ATS use :func:`source_identity_key` (SmartRecruiters case-sensitive;
    others lowercased). Workday uses ``(tenant, region, site)`` so two sites of
    the same tenant are distinct. Registry DB remains keyed by ``(ats, slug)``
    with region/site columns (last-write-wins for multi-site same tenant) —
    sources-YAML identity is the triple.
    """
    from jobscout.services.ats_parse import source_identity_key

    keys: set[tuple[str, ...]] = set()
    for ats, block in (cfg.get("sources") or {}).items():
        if not isinstance(block, dict):
            continue
        for field in ("companies", "accounts"):
            for entry in block.get(field) or []:
                token = entry.get("token") if isinstance(entry, dict) else entry
                if token:
                    keys.add(source_identity_key(ats, str(token)))
        for tenant in block.get("tenants") or []:
            if not isinstance(tenant, dict):
                continue
            t = tenant.get("tenant")
            if t:
                keys.add(source_identity_key(
                    "workday",
                    str(t),
                    region=str(tenant.get("region") or "wd1"),
                    site=str(tenant.get("site") or "External"),
                ))
    return keys


def export_registry_to_discovered(
    relational: RelationalStore, cfg: dict[str, Any], discovered_path: str | Path = "sources.discovered.yaml",
) -> dict[str, Any]:
    """Write every company in the DuckDB registry that isn't yet in source
    control (sources.yaml or sources.discovered.yaml) into
    sources.discovered.yaml. The reverse direction of
    register_configured_companies — captures whatever discover_companies /
    manual-add / paste-a-link has grown since the last export, so a
    Weaviate/DuckDB wipe or a fresh clone never silently drops them.

    Idempotent: dedups against BOTH files, so re-running only ever appends
    what's genuinely missing. Returns {"count": N, "added": [...]} for the
    caller to report.
    """
    known = _existing_source_keys(cfg)
    path = Path(discovered_path)

    new_slug_like: dict[str, list[dict]] = {}
    new_workday: list[dict] = []
    added: list[str] = []
    from jobscout.services.ats_parse import source_identity_key

    for c in relational.list_companies():
        if c.ats == "workday":
            key = source_identity_key(
                "workday", c.slug,
                region=c.region or "wd1", site=c.site or "External",
            )
            if key in known:
                continue
            known.add(key)
            new_workday.append({
                "tenant": c.slug, "region": c.region or "wd1",
                "site": c.site or "External", "type": c.employer_type,
                "name": c.name,
            })
            added.append(f"{c.ats}/{c.slug}")
        elif c.ats in _ALL_SLUG_ATS:
            key = source_identity_key(c.ats, c.slug)
            if key in known:
                continue
            known.add(key)
            new_slug_like.setdefault(c.ats, []).append({
                "token": c.slug, "type": c.employer_type,
            })
            added.append(f"{c.ats}/{c.slug}")

    total = len(new_workday) + sum(len(v) for v in new_slug_like.values())
    if total == 0:
        return {"count": 0, "added": []}

    from jobscout.services.discovered_yaml import append_discovered_entries

    return append_discovered_entries(
        path,
        new_slug_like,
        new_workday,
        dedupe_keys=known,
    )
