"""Append-only writer for sources.discovered.yaml (shared format with registry export)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from jobscout.services.registry import _ALL_SLUG_ATS

DEFAULT_HEADER = (
    "# AUTO-GENERATED (workday tenants by scripts/probe_workday.py; other ATS by\n"
    "# discover_companies.py, the Companies tab's \"Save to seed\" button,\n"
    "# scripts/export_registry_to_discovered.py, and scripts/extract_ats_from_urls.py).\n"
    "# Merged into sources.yaml at load.\n"
    "# Safe to regenerate.\n"
)

_FIELD_BY_ATS = {"workable": "accounts"}


def append_discovered_entries(
    discovered_path: str | Path,
    slug_like: dict[str, list[dict[str, Any]]],
    workday_tenants: list[dict[str, Any]],
    *,
    header: str | None = None,
    dedupe_keys: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Append new slug/workday entries; never overwrite existing tokens.

    Returns ``{"count": N, "added": [ats/slug, ...]}``.
    """
    path = Path(discovered_path)
    known = dedupe_keys or set()
    added: list[str] = []
    to_write_slug: dict[str, list[dict]] = {}
    to_write_wd: list[dict] = []

    for ats, entries in slug_like.items():
        if ats not in _ALL_SLUG_ATS:
            continue
        for entry in entries:
            token = str(entry.get("token") or "")
            if not token:
                continue
            key = (ats, token.lower())
            if key in known:
                continue
            known.add(key)
            to_write_slug.setdefault(ats, []).append(entry)
            added.append(f"{ats}/{token}")

    for tenant in workday_tenants:
        t = str(tenant.get("tenant") or "")
        if not t:
            continue
        key = ("workday", t.lower())
        if key in known:
            continue
        known.add(key)
        to_write_wd.append(tenant)
        added.append(f"workday/{t}")

    total = sum(len(v) for v in to_write_slug.values()) + len(to_write_wd)
    if total == 0:
        return {"count": 0, "added": []}

    discovered: dict[str, Any] = {}
    if path.exists():
        discovered = yaml.safe_load(path.read_text()) or {}
    sources = discovered.setdefault("sources", {})

    for ats, entries in to_write_slug.items():
        field = _FIELD_BY_ATS.get(ats, "companies")
        block = sources.setdefault(ats, {})
        block.setdefault(field, []).extend(entries)

    if to_write_wd:
        sources.setdefault("workday", {}).setdefault("tenants", []).extend(to_write_wd)

    hdr = header if header is not None else DEFAULT_HEADER
    path.write_text(hdr + yaml.dump(discovered, sort_keys=False, allow_unicode=True))
    return {"count": total, "added": added}