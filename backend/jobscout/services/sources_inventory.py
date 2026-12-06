"""Enumerate ATS slugs stored in sources YAML files."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from jobscout.services.registry import _ALL_SLUG_ATS
from jobscout.services.source_config import _load_sources_cfg

PROBE_ATS = frozenset({
    *(_ALL_SLUG_ATS),
    "workday",
})

# Repo root = parents[3] of this file: services → jobscout → backend → repo.
_REPO_ROOT = Path(__file__).resolve().parents[3]


def repo_relative_path(path: Path | str, *, repo_root: Path | None = None) -> str:
    """Return a repo-relative POSIX path (never an absolute home path).

    Falls back to the basename when *path* is outside the repo.
    """
    root = (repo_root or _REPO_ROOT).resolve()
    p = Path(path)
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return p.name


@dataclass(frozen=True)
class SourceSlugRow:
    """One configured board slug before live validation."""

    ats: str
    slug: str
    source_file: str
    region: str = "wd1"
    site: str = "External"
    employer_type: str = "for_profit"
    raw_entry: dict[str, Any] | None = None

    @property
    def cache_key(self) -> tuple[str, ...]:
        from jobscout.services.ats_parse import source_identity_key

        return source_identity_key(
            self.ats, self.slug, region=self.region, site=self.site,
        )


def load_yaml_sources(path: Path) -> dict[str, Any]:
    """Load a sources YAML file (no merge)."""
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def iter_source_slugs(
    cfg: dict[str, Any],
    source_file: str,
    *,
    ats_filter: frozenset[str] | None = None,
) -> Iterator[SourceSlugRow]:
    """Yield every probeable slug from one sources config dict."""
    allowed = ats_filter or PROBE_ATS
    sources = cfg.get("sources") or {}
    for ats in allowed:
        block = sources.get(ats) or {}
        if not isinstance(block, dict):
            continue
        if ats == "workday":
            for tenant in block.get("tenants") or []:
                if not isinstance(tenant, dict):
                    continue
                t = tenant.get("tenant")
                site = tenant.get("site")
                if not t or not site:
                    continue
                yield SourceSlugRow(
                    ats="workday",
                    slug=str(t),
                    source_file=source_file,
                    region=str(tenant.get("region") or "wd1"),
                    site=str(site),
                    employer_type=str(tenant.get("type") or "for_profit"),
                    raw_entry=tenant,
                )
            continue
        field = "accounts" if ats == "workable" else "companies"
        for entry in block.get(field) or []:
            if isinstance(entry, dict):
                token = entry.get("token")
                etype = str(entry.get("type") or "for_profit")
                raw = entry
            else:
                token = entry
                etype = "for_profit"
                raw = None
            if not token:
                continue
            yield SourceSlugRow(
                ats=ats,
                slug=str(token),
                source_file=source_file,
                employer_type=etype,
                raw_entry=raw if isinstance(raw, dict) else None,
            )


def load_merged_cfg_from_paths(
    sources_yaml: Path,
    discovered_yaml: Path,
) -> tuple[list[SourceSlugRow], dict[str, Any], dict[str, Any]]:
    """Load hand-curated + discovered files separately for reporting."""
    hand = load_yaml_sources(sources_yaml)
    disc = load_yaml_sources(discovered_yaml)
    rows = list(iter_source_slugs(hand, repo_relative_path(sources_yaml)))
    rows.extend(iter_source_slugs(disc, repo_relative_path(discovered_yaml)))
    return rows, hand, disc


def load_full_merged_cfg(repo_root: Path | None = None) -> dict[str, Any]:
    """Merged config as ingestion uses (CWD-relative by default)."""
    _ = repo_root
    return _load_sources_cfg()