"""Append-only writer for sources.discovered.yaml (shared format with registry export)."""

from __future__ import annotations

import re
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

_YAML_QUOTE_TOKEN_RE = re.compile(
    r"^(yes|no|null|true|false|on|off|\d+x|0x[0-9a-fA-F]+)$",
    re.IGNORECASE,
)


def safe_yaml_dump(data: dict[str, Any]) -> str:
    """Dump YAML with token strings that round-trip through safe_load."""

    def _represent_str(dumper: yaml.SafeDumper, value: str) -> Any:
        if _YAML_QUOTE_TOKEN_RE.match(value) or value.startswith("0x"):
            return dumper.represent_scalar("tag:yaml.org,2002:str", value, style='"')
        return dumper.represent_scalar("tag:yaml.org,2002:str", value)

    SafeDumper = yaml.SafeDumper
    SafeDumper.add_representer(str, _represent_str)
    return yaml.dump(data, Dumper=SafeDumper, sort_keys=False, allow_unicode=True)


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
    path.write_text(hdr + safe_yaml_dump(discovered))
    return {"count": total, "added": added}