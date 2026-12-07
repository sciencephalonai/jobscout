"""Append-only writer for sources.discovered.yaml (shared format with registry export)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from jobscout.services.atomic_io import atomic_write_text, single_writer_lock
from jobscout.services.ats_parse import source_identity_key
from jobscout.services.registry import _ALL_SLUG_ATS

DEFAULT_HEADER = (
    "# AUTO-GENERATED (workday tenants by scripts/probe_workday.py; other ATS by\n"
    "# discover_companies.py, the Companies tab's \"Save to seed\" button,\n"
    "# scripts/export_registry_to_discovered.py, and scripts/extract_ats_from_urls.py).\n"
    "# Merged into sources.yaml at load.\n"
    "# Safe to regenerate.\n"
)

_FIELD_BY_ATS = {"workable": "accounts"}

# Extra tokens SafeDumper would leave unquoted but that round-trip poorly when
# used as board tokens. PyYAML's own scalar analysis still decides y/n/01/1e2/…
_EXTRA_QUOTE_RE = re.compile(
    r"^(0x[0-9a-fA-F]+|\d+x)$",
    re.IGNORECASE,
)

_LOCKFILE_NAME = ".sources-write.lock"


class _SafeDumper(yaml.SafeDumper):
    """Private dumper subclass — never mutates the global SafeDumper."""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> Any:
    # Keep PyYAML's scalar analysis: if implicit resolve would not yield a
    # plain str (y/n/yes/no/null/01/1e2/2020-01-01/…), force quotes so the
    # token round-trips. Also force-quote the extra 0x../100x forms.
    style = None
    if _EXTRA_QUOTE_RE.match(value):
        style = '"'
    else:
        tag = dumper.resolve(yaml.ScalarNode, value, (True, False))
        if tag != "tag:yaml.org,2002:str":
            style = '"'
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_SafeDumper.add_representer(str, _represent_str)


def safe_yaml_dump(data: dict[str, Any]) -> str:
    """Dump YAML with token strings that round-trip through safe_load.

    Uses a private :class:`_SafeDumper` subclass so repeated calls do not pile
    representers onto the global ``yaml.SafeDumper``.
    """
    return yaml.dump(data, Dumper=_SafeDumper, sort_keys=False, allow_unicode=True)


def append_discovered_entries(
    discovered_path: str | Path,
    slug_like: dict[str, list[dict[str, Any]]],
    workday_tenants: list[dict[str, Any]],
    *,
    header: str | None = None,
    dedupe_keys: set[tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    """Append new slug/workday entries; never overwrite existing tokens.

    Workday identity is ``(tenant, region, site)`` — adding one site must not
    collide with another site of the same tenant.

    Returns ``{"count": N, "added": [ats/slug, ...]}``.
    """
    path = Path(discovered_path)
    pending_slug: dict[str, list[dict]] = {}
    pending_wd: list[dict] = []
    for ats, entries in slug_like.items():
        if ats not in _ALL_SLUG_ATS:
            continue
        for entry in entries:
            token = str(entry.get("token") or "")
            if token:
                pending_slug.setdefault(ats, []).append(entry)
    for tenant in workday_tenants:
        if str(tenant.get("tenant") or ""):
            pending_wd.append(tenant)

    if not pending_slug and not pending_wd:
        return {"count": 0, "added": []}

    lock = path.parent / _LOCKFILE_NAME
    with single_writer_lock(lock):
        known: set[tuple[str, ...]] = set(dedupe_keys or set())
        added: list[str] = []
        to_write_slug: dict[str, list[dict]] = {}
        to_write_wd: list[dict] = []

        discovered: dict[str, Any] = {}
        hdr = header if header is not None else DEFAULT_HEADER
        if path.exists():
            raw = path.read_text()
            first = raw.split("sources:", 1)[0]
            if first.strip().startswith("#"):
                hdr = first if first.endswith("\n") else first + "\n"
            discovered = yaml.safe_load(raw) or {}
            sources_existing = discovered.get("sources") or {}
            for ats_name, block in sources_existing.items():
                if not isinstance(block, dict):
                    continue
                if ats_name == "workday":
                    for t in block.get("tenants") or []:
                        if isinstance(t, dict) and t.get("tenant"):
                            known.add(source_identity_key(
                                "workday",
                                str(t.get("tenant") or ""),
                                region=str(t.get("region") or "wd1"),
                                site=str(t.get("site") or "External"),
                            ))
                    continue
                field = _FIELD_BY_ATS.get(ats_name, "companies")
                for entry in block.get(field) or []:
                    if isinstance(entry, dict):
                        tok = entry.get("token")
                        if tok:
                            known.add(source_identity_key(ats_name, str(tok)))
                    elif entry:
                        known.add(source_identity_key(ats_name, str(entry)))

        for ats, entries in pending_slug.items():
            for entry in entries:
                token = str(entry.get("token") or "")
                if not token:
                    continue
                key = source_identity_key(ats, token)
                if key in known:
                    continue
                known.add(key)
                to_write_slug.setdefault(ats, []).append(entry)
                added.append(f"{ats}/{token}")

        for tenant in pending_wd:
            t = str(tenant.get("tenant") or "")
            region = str(tenant.get("region") or "wd1")
            site = str(tenant.get("site") or "External")
            key = source_identity_key("workday", t, region=region, site=site)
            if key in known:
                continue
            known.add(key)
            to_write_wd.append(tenant)
            added.append(f"workday/{t}/{region}/{site}")

        total = sum(len(v) for v in to_write_slug.values()) + len(to_write_wd)
        if total == 0:
            return {"count": 0, "added": []}

        sources = discovered.setdefault("sources", {})
        for ats, entries in to_write_slug.items():
            field = _FIELD_BY_ATS.get(ats, "companies")
            block = sources.setdefault(ats, {})
            block.setdefault(field, []).extend(entries)

        if to_write_wd:
            sources.setdefault("workday", {}).setdefault("tenants", []).extend(to_write_wd)

        atomic_write_text(path, hdr + safe_yaml_dump(discovered))
    return {"count": total, "added": added}
