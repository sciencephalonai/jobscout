"""Classify and optionally repair configured ATS slugs."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jobscout.adapters.base import CompliantHttpClient
from jobscout.services.source_probe import (
    ProbeResult,
    classify_probe,
    prescreen_lookup_key,
    probe_ats_board,
    slug_probe_variants,
)
from jobscout.services.sources_inventory import SourceSlugRow

VALIDATION_CLASSES = ("live_jobs", "live_zero", "wrong_slug", "dead")


@dataclass
class ValidationRow:
    """One row in the validation CSV report."""

    ats: str
    slug: str
    source_file: str
    class_: str
    jobs: int
    suggested_slug: str
    http_status: str
    note: str
    region: str = ""
    site: str = ""

    def to_csv_dict(self) -> dict[str, str]:
        return {
            "ats": self.ats,
            "slug": self.slug,
            "source_file": self.source_file,
            "class": self.class_,
            "jobs": str(self.jobs),
            "suggested_slug": self.suggested_slug,
            "http_status": self.http_status,
            "note": self.note,
        }


ProbeFn = Callable[[SourceSlugRow], ProbeResult]


def load_jsonl_cache(path: Path) -> dict[str, dict[str, Any]]:
    """Resume cache keyed by ``ats|slug|region|site``."""
    if not path.exists():
        return {}
    cache: dict[str, dict[str, Any]] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = str(row.get("key", ""))
        if key:
            cache[key] = row
    return cache


def append_jsonl_cache(path: Path, row: dict[str, Any]) -> None:
    """Append one cache record (crash-safe)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()


def cache_key_for_row(row: SourceSlugRow) -> str:
    """Stable resume key."""
    if row.ats == "workday":
        return f"{row.ats}|{row.slug}|{row.region}|{row.site}".lower()
    return f"{row.ats}|{row.slug}".lower()


def validate_one_slug(
    row: SourceSlugRow,
    http: CompliantHttpClient,
    prescreen: dict[tuple[str, str], Any] | None,
    *,
    try_wrong_slug: bool = True,
) -> ValidationRow:
    """Probe and classify one configured slug."""
    ps = (prescreen or {}).get(prescreen_lookup_key(row.ats, row.slug))
    if ps is not None and getattr(ps, "is_known_dead", False):
        return ValidationRow(
            ats=row.ats,
            slug=row.slug,
            source_file=row.source_file,
            class_="dead",
            jobs=0,
            suggested_slug="",
            http_status=str(getattr(ps, "status", "")),
            note="prescreen cache",
            region=row.region,
            site=row.site,
        )

    probe = probe_ats_board(
        row.ats, row.slug, http, region=row.region, site=row.site,
    )
    klass = classify_probe(probe.valid, probe.job_count)
    suggested = ""
    note = probe.error or ""

    if klass == "dead" and try_wrong_slug and row.ats != "workday":
        for variant in slug_probe_variants(row.slug):
            if variant == row.slug:
                continue
            alt = probe_ats_board(row.ats, variant, http)
            if alt.valid and alt.job_count >= 0:
                suggested = variant
                klass = "wrong_slug"
                probe = alt
                note = "variant resolves live"
                break

    if klass == "live_jobs":
        jobs = probe.job_count
    elif klass == "live_zero":
        jobs = 0
    else:
        jobs = probe.job_count if probe.valid else 0

    return ValidationRow(
        ats=row.ats,
        slug=row.slug,
        source_file=row.source_file,
        class_=klass,
        jobs=jobs,
        suggested_slug=suggested,
        http_status=str(probe.http_status or ""),
        note=note,
        region=row.region,
        site=row.site,
    )


def summarize_rows(rows: list[ValidationRow]) -> dict[str, Any]:
    """Aggregate counts per class and ATS."""
    by_class = Counter(r.class_ for r in rows)
    by_ats: dict[str, Counter[str]] = {}
    for r in rows:
        by_ats.setdefault(r.ats, Counter())[r.class_] += 1
    return {"by_class": dict(by_class), "by_ats": {k: dict(v) for k, v in by_ats.items()}}


def write_validation_csv(path: Path, rows: list[ValidationRow]) -> None:
    """Write the standard validation report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "ats", "slug", "source_file", "class", "jobs",
        "suggested_slug", "http_status", "note",
    ]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r.to_csv_dict())


def apply_discovered_repairs(
    discovered_path: Path,
    rows: list[ValidationRow],
    *,
    dry_run: bool,
) -> dict[str, int]:
    """Remove dead slugs and fix wrong_slug tokens in sources.discovered.yaml."""
    import yaml

    counts = {"removed_dead": 0, "fixed_wrong_slug": 0}
    targets = [
        r for r in rows
        if r.source_file.endswith("sources.discovered.yaml")
        and r.class_ in ("dead", "wrong_slug")
    ]
    if not targets or dry_run:
        return counts

    cfg = yaml.safe_load(discovered_path.read_text()) or {}
    sources = cfg.get("sources") or {}

    dead_keys = {(r.ats, r.slug.lower()) for r in targets if r.class_ == "dead"}
    wrong = {
        (r.ats, r.slug.lower()): r.suggested_slug
        for r in targets if r.class_ == "wrong_slug" and r.suggested_slug
    }

    for ats, block in list(sources.items()):
        if not isinstance(block, dict):
            continue
        if ats == "workday":
            tenants = block.get("tenants") or []
            kept = []
            for t in tenants:
                if not isinstance(t, dict):
                    continue
                key = ("workday", str(t.get("tenant", "")).lower())
                if key in dead_keys:
                    counts["removed_dead"] += 1
                    continue
                kept.append(t)
            block["tenants"] = kept
            continue
        field = "accounts" if ats == "workable" else "companies"
        entries = block.get(field) or []
        new_entries = []
        for entry in entries:
            token = (
                str(entry.get("token") or "")
                if isinstance(entry, dict)
                else str(entry or "")
            )
            if not token:
                continue
            key = (ats, token.lower())
            if key in dead_keys:
                counts["removed_dead"] += 1
                continue
            if key in wrong:
                if isinstance(entry, dict):
                    entry = dict(entry)
                    entry["token"] = wrong[key]
                counts["fixed_wrong_slug"] += 1
            new_entries.append(entry)
        block[field] = new_entries

    from jobscout.services.discovered_yaml import DEFAULT_HEADER, safe_yaml_dump

    discovered_path.write_text(DEFAULT_HEADER + safe_yaml_dump({"sources": sources}))
    return counts


_TOKEN_INLINE_RE = re.compile(r"\btoken:\s*([A-Za-z0-9._-]+)")


def apply_sources_yaml_text_edits(
    sources_path: Path,
    rows: list[ValidationRow],
    *,
    dry_run: bool,
) -> dict[str, int]:
    """Remove dead / replace wrong slugs in sources.yaml via line-preserving edits."""
    counts = {"removed_dead": 0, "fixed_wrong_slug": 0}
    targets = [
        r for r in rows
        if sources_path.name in r.source_file
        and r.class_ in ("dead", "wrong_slug")
    ]
    if not targets or dry_run:
        return counts

    dead = {(r.ats, r.slug) for r in targets if r.class_ == "dead"}
    wrong = {
        (r.ats, r.slug): r.suggested_slug
        for r in targets if r.class_ == "wrong_slug" and r.suggested_slug
    }

    out_lines: list[str] = []
    current_ats: str | None = None
    in_sources = False

    for line in sources_path.read_text().splitlines(keepends=True):
        content = line.rstrip("\n\r")
        stripped = content.lstrip()
        indent = len(content) - len(stripped)

        if stripped.startswith("sources:") and indent == 0:
            in_sources = True
            current_ats = None
            out_lines.append(line)
            continue

        if in_sources and indent == 2 and stripped.endswith(":") and not stripped.startswith("-"):
            current_ats = stripped[:-1].strip()
            out_lines.append(line)
            continue

        drop = False
        if in_sources and current_ats and indent >= 4:
            if "- {" in line and "token:" in line:
                m = _TOKEN_INLINE_RE.search(line)
                if m:
                    tok = m.group(1)
                    if (current_ats, tok) in dead:
                        drop = True
                        counts["removed_dead"] += 1
                    elif (current_ats, tok) in wrong:
                        fixed = wrong[(current_ats, tok)]
                        line = line.replace(f"token: {tok}", f"token: {fixed}")
                        counts["fixed_wrong_slug"] += 1
            elif "- {" in line and "tenant:" in line and current_ats == "workday":
                tm = re.search(r"\btenant:\s*([A-Za-z0-9._-]+)", line)
                if tm and ("workday", tm.group(1)) in dead:
                    drop = True
                    counts["removed_dead"] += 1
            elif stripped.startswith("- token:") or stripped.startswith("- token :"):
                tm = re.search(r"token:\s*(.+?)\s*$", stripped)
                if tm:
                    tok = tm.group(1).strip()
                    if (current_ats, tok) in dead:
                        drop = True
                        counts["removed_dead"] += 1
                    elif (current_ats, tok) in wrong:
                        fixed = wrong[(current_ats, tok)]
                        line = line.replace(f"token: {tok}", f"token: {fixed}", 1)
                        counts["fixed_wrong_slug"] += 1

        if not drop:
            out_lines.append(line)

    sources_path.write_text("".join(out_lines))
    return counts