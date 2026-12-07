"""Classify and optionally repair configured ATS slugs.

wrong_slug recovery policy
--------------------------
Variants run ONLY after a confirmed HTTP 404/410 on the configured token.
A suggested variant must itself probe live with ``job_count >= 1``.
Variants are mechanical transforms of the same token (case / underscore
↔ hyphen) — never hyphen-stripping to a different slug.
SmartRecruiters tokens are case-sensitive: case is never altered.
"""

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
from jobscout.services.atomic_io import atomic_write_text, single_writer_lock
from jobscout.services.ats_parse import cache_key_string, source_identity_key
from jobscout.services.source_probe import (
    ProbeResult,
    _jsonl_append_lock,
    classify_probe,
    prescreen_lookup_key,
    probe_ats_board,
    slug_probe_variants,
)
from jobscout.services.sources_inventory import SourceSlugRow

VALIDATION_CLASSES = ("live_jobs", "live_zero", "wrong_slug", "dead", "unknown")

_LOCKFILE_NAME = ".sources-write.lock"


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

    def identity_key(self) -> tuple[str, ...]:
        return source_identity_key(
            self.ats, self.slug, region=self.region or "wd1", site=self.site or "External",
        )


ProbeFn = Callable[[SourceSlugRow], ProbeResult]


def load_jsonl_cache(path: Path) -> dict[str, dict[str, Any]]:
    """Resume cache keyed by ``ats|slug|region|site`` (see cache_key_string)."""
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
        # Never treat unknown as a final cached result — re-probe on resume.
        if key and str(row.get("class") or "") != "unknown":
            cache[key] = row
    return cache


def append_jsonl_cache(path: Path, row: dict[str, Any]) -> None:
    """Append one cache record (thread-safe, crash-safe)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _jsonl_append_lock, path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()


def cache_key_for_row(row: SourceSlugRow) -> str:
    """Stable resume key (SR slug + Workday site case preserved)."""
    return cache_key_string(
        row.ats, row.slug, region=row.region, site=row.site,
    )


def _row_matches_sources_path(row: ValidationRow, sources_path: Path) -> bool:
    """Compare paths properly (not ``name in source_file`` substring).

    Accepts repo-relative labels (``sources.yaml``) as well as absolute paths.
    """
    row_path = Path(row.source_file)
    if row_path.name != sources_path.name:
        return False
    # Short repo-relative form written into CSV/cache reports.
    if len(row_path.parts) == 1:
        return True
    try:
        if row_path.exists() and sources_path.exists():
            return row_path.resolve() == sources_path.resolve()
    except OSError:
        pass
    return (
        str(sources_path) == row.source_file
        or row.source_file.endswith(str(sources_path))
        or str(sources_path.resolve()) == row.source_file
        or row_path.as_posix().endswith(sources_path.as_posix())
    )


def validate_one_slug(
    row: SourceSlugRow,
    http: CompliantHttpClient,
    prescreen: dict[tuple[str, str], Any] | None,
    *,
    try_wrong_slug: bool = True,
) -> ValidationRow:
    """Probe and classify one configured slug.

    Prescreen never sole-evidences removal: configured sources are always
    live-probed. Prescreen ``is_known_dead`` (404/410 only) is a hint only.
    """
    _ = (prescreen or {}).get(prescreen_lookup_key(row.ats, row.slug))
    # Always live-probe configured slugs (C2): prescreen is not sole evidence.

    probe = probe_ats_board(
        row.ats, row.slug, http, region=row.region, site=row.site,
    )
    klass = classify_probe(probe)
    suggested = ""
    note = probe.error or ""

    # wrong_slug only after confirmed 404/410, variant must be live with jobs>=1.
    if klass == "dead" and try_wrong_slug and row.ats != "workday":
        for variant in slug_probe_variants(row.slug, ats=row.ats):
            if variant == row.slug:
                continue
            alt = probe_ats_board(row.ats, variant, http)
            if alt.valid and alt.job_count >= 1:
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
    """Write the standard validation report (atomic)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "ats", "slug", "source_file", "class", "jobs",
        "suggested_slug", "http_status", "note",
    ]
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for r in rows:
        w.writerow(r.to_csv_dict())
    atomic_write_text(path, buf.getvalue())


def plan_repairs(rows: list[ValidationRow]) -> dict[str, list[ValidationRow]]:
    """Split rows into planned dead-removals and wrong_slug fixes (no I/O)."""
    return {
        "remove_dead": [r for r in rows if r.class_ == "dead"],
        "fix_wrong_slug": [
            r for r in rows if r.class_ == "wrong_slug" and r.suggested_slug
        ],
        "report_unknown": [r for r in rows if r.class_ == "unknown"],
    }


def merge_apply_counts(*count_dicts: dict[str, int]) -> dict[str, int]:
    """Sum apply counters across files (``removed_dead`` must include both)."""
    merged: dict[str, int] = {}
    for d in count_dicts:
        for key, val in d.items():
            merged[key] = merged.get(key, 0) + int(val)
    return merged


def validation_row_sort_key(row: ValidationRow) -> tuple[str, str, str, str]:
    """Stable CSV/report order: ``(ats, slug, region, site)``."""
    slug = row.slug if row.ats == "smartrecruiters" else row.slug.lower()
    return (row.ats, slug, row.region or "", row.site or "")


def apply_discovered_repairs(
    discovered_path: Path,
    rows: list[ValidationRow],
    *,
    dry_run: bool,
) -> dict[str, int]:
    """Remove dead slugs and fix wrong_slug tokens in sources.discovered.yaml.

    Preserves other top-level keys and entry fields (type, size, name, region,
    site) that are not being changed. Only ``dead`` is removed — never
    ``unknown``.
    """
    import yaml

    from jobscout.services.discovered_yaml import DEFAULT_HEADER, safe_yaml_dump

    counts = {"removed_dead": 0, "fixed_wrong_slug": 0, "unknown_skipped": 0}
    targets = [
        r for r in rows
        if r.source_file.endswith("sources.discovered.yaml")
        and r.class_ in ("dead", "wrong_slug")
    ]
    unknowns = [
        r for r in rows
        if r.source_file.endswith("sources.discovered.yaml") and r.class_ == "unknown"
    ]
    counts["unknown_skipped"] = len(unknowns)

    if not targets:
        return counts

    # Compute planned counts even on dry-run (M1).
    dead_keys = {
        r.identity_key() for r in targets if r.class_ == "dead"
    }
    wrong = {
        r.identity_key(): r.suggested_slug
        for r in targets if r.class_ == "wrong_slug" and r.suggested_slug
    }

    cfg = yaml.safe_load(discovered_path.read_text()) or {}
    sources = cfg.get("sources") or {}
    existing_identity: set[tuple[str, ...]] = set()
    for ats_name, block in sources.items():
        if not isinstance(block, dict):
            continue
        if ats_name == "workday":
            for t in block.get("tenants") or []:
                if isinstance(t, dict) and t.get("tenant"):
                    existing_identity.add(source_identity_key(
                        "workday",
                        str(t.get("tenant") or ""),
                        region=str(t.get("region") or "wd1"),
                        site=str(t.get("site") or "External"),
                    ))
            continue
        field = "accounts" if ats_name == "workable" else "companies"
        for entry in block.get(field) or []:
            if isinstance(entry, dict):
                tok = entry.get("token")
                if tok:
                    existing_identity.add(source_identity_key(ats_name, str(tok)))
            elif entry:
                existing_identity.add(source_identity_key(ats_name, str(entry)))

    for ats, block in list(sources.items()):
        if not isinstance(block, dict):
            continue
        if ats == "workday":
            tenants = block.get("tenants") or []
            kept = []
            for t in tenants:
                if not isinstance(t, dict):
                    kept.append(t)
                    continue
                key = source_identity_key(
                    "workday",
                    str(t.get("tenant", "")),
                    region=str(t.get("region") or "wd1"),
                    site=str(t.get("site") or "External"),
                )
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
            if not isinstance(entry, dict):
                token = str(entry or "")
                if not token:
                    new_entries.append(entry)
                    continue
            else:
                token = str(entry.get("token") or "")
                if not token:
                    new_entries.append(entry)
                    continue
            key = source_identity_key(ats, token)
            if key in dead_keys:
                counts["removed_dead"] += 1
                continue
            if key in wrong:
                suggested = wrong[key]
                sugg_key = source_identity_key(ats, suggested)
                if sugg_key in existing_identity and sugg_key != key:
                    counts["fixed_wrong_slug"] += 1
                    continue
                if isinstance(entry, dict):
                    entry = dict(entry)
                    entry["token"] = suggested
                else:
                    entry = suggested
                existing_identity.discard(key)
                existing_identity.add(sugg_key)
                counts["fixed_wrong_slug"] += 1
            new_entries.append(entry)
        block[field] = new_entries

    if dry_run:
        return counts

    cfg["sources"] = sources
    lock = discovered_path.parent / _LOCKFILE_NAME
    with single_writer_lock(lock):
        header = DEFAULT_HEADER
        if discovered_path.exists():
            first = discovered_path.read_text().split("sources:", 1)[0]
            if first.strip().startswith("#"):
                header = first if first.endswith("\n") else first + "\n"
        atomic_write_text(discovered_path, header + safe_yaml_dump(cfg))
    return counts


_TOKEN_INLINE_RE = re.compile(
    r"""\btoken:\s*['\"]?([A-Za-z0-9._-]+)['\"]?"""
)
_ATS_HEADER_RE = re.compile(r"^([A-Za-z0-9_]+)\s*:\s*(?:#.*)?$")
_PLAIN_SCALAR_RE = re.compile(r"^-\s+['\"]?([A-Za-z0-9._-]+)['\"]?\s*(?:#.*)?$")
_BLOCK_TOKEN_RE = re.compile(
    r"""^-\s+token:\s*['\"]?([A-Za-z0-9._-]+)['\"]?\s*(?:#.*)?$"""
)
_YAML_RESERVED_SCALAR = frozenset({
    "no", "yes", "on", "off", "n", "null", "true", "false",
})


def _quote_yaml_token(tok: str) -> str:
    """Quote tokens YAML 1.1 would coerce to bool/null."""
    return f'"{tok}"' if tok.lower() in _YAML_RESERVED_SCALAR else tok


def _identity_keys_in_sources_text(
    lines: list[str],
) -> set[tuple[str, ...]]:
    """Collect ATS identity keys using the same matchers as line edits."""
    keys: set[tuple[str, ...]] = set()
    current_ats: str | None = None
    in_sources = False
    for line in lines:
        content = line.rstrip("\n\r")
        stripped = content.lstrip()
        indent = len(content) - len(stripped)
        if stripped.startswith("sources:") and indent == 0:
            in_sources = True
            current_ats = None
            continue
        if in_sources and indent == 2 and not stripped.startswith("-"):
            m = _ATS_HEADER_RE.match(stripped)
            if m:
                current_ats = m.group(1)
                continue
        if not (in_sources and current_ats and indent >= 4):
            continue
        if "- {" in line and "token:" in line:
            m = _TOKEN_INLINE_RE.search(line)
            if m:
                keys.add(source_identity_key(current_ats, m.group(1)))
        elif bm := _BLOCK_TOKEN_RE.match(stripped):
            if current_ats != "workday":
                keys.add(source_identity_key(current_ats, bm.group(1)))
        elif pm := _PLAIN_SCALAR_RE.match(stripped):
            if current_ats != "workday":
                keys.add(source_identity_key(current_ats, pm.group(1)))
    return keys


def apply_sources_yaml_text_edits(
    sources_path: Path,
    rows: list[ValidationRow],
    *,
    dry_run: bool,
) -> dict[str, int]:
    """Remove dead / replace wrong slugs in sources.yaml via line-preserving edits."""
    counts = {"removed_dead": 0, "fixed_wrong_slug": 0, "unknown_skipped": 0}
    targets = [
        r for r in rows
        if _row_matches_sources_path(r, sources_path)
        and r.class_ in ("dead", "wrong_slug")
    ]
    counts["unknown_skipped"] = sum(
        1 for r in rows
        if _row_matches_sources_path(r, sources_path) and r.class_ == "unknown"
    )
    if not targets:
        return counts

    dead = {r.identity_key(): r for r in targets if r.class_ == "dead"}
    wrong = {
        r.identity_key(): r.suggested_slug
        for r in targets if r.class_ == "wrong_slug" and r.suggested_slug
    }

    lines = sources_path.read_text().splitlines(keepends=True)
    existing_keys = _identity_keys_in_sources_text(lines)
    out_lines: list[str] = []
    current_ats: str | None = None
    in_sources = False
    skip_block_indent: int | None = None

    i = 0
    while i < len(lines):
        line = lines[i]
        content = line.rstrip("\n\r")
        stripped = content.lstrip()
        indent = len(content) - len(stripped)

        if skip_block_indent is not None:
            if stripped and indent > skip_block_indent:
                i += 1
                continue
            skip_block_indent = None

        if stripped.startswith("sources:") and indent == 0:
            in_sources = True
            current_ats = None
            out_lines.append(line)
            i += 1
            continue

        if in_sources and indent == 2 and not stripped.startswith("-"):
            m = _ATS_HEADER_RE.match(stripped)
            if m:
                current_ats = m.group(1)
                out_lines.append(line)
                i += 1
                continue

        drop = False
        if in_sources and current_ats and indent >= 4:
            if "- {" in line and "token:" in line:
                m = _TOKEN_INLINE_RE.search(line)
                if m:
                    tok = m.group(1)
                    key = source_identity_key(current_ats, tok)
                    if key in dead:
                        drop = True
                        counts["removed_dead"] += 1
                    elif key in wrong:
                        fixed = wrong[key]
                        sugg_key = source_identity_key(current_ats, fixed)
                        if sugg_key in existing_keys and sugg_key != key:
                            drop = True
                            counts["fixed_wrong_slug"] += 1
                        else:
                            disp = _quote_yaml_token(fixed)
                            line = re.sub(
                                rf"(token:\s*)['\"]?{re.escape(tok)}['\"]?",
                                rf"\g<1>{disp}",
                                line,
                                count=1,
                            )
                            existing_keys.discard(key)
                            existing_keys.add(sugg_key)
                            counts["fixed_wrong_slug"] += 1
            elif "- {" in line and "tenant:" in line and current_ats == "workday":
                tm = re.search(r"\btenant:\s*['\"]?([A-Za-z0-9._-]+)['\"]?", line)
                rm = re.search(r"\bregion:\s*['\"]?([A-Za-z0-9._-]+)['\"]?", line)
                sm = re.search(r"\bsite:\s*['\"]?([A-Za-z0-9._-]+)['\"]?", line)
                if tm:
                    key = source_identity_key(
                        "workday",
                        tm.group(1),
                        region=rm.group(1) if rm else "wd1",
                        site=sm.group(1) if sm else "External",
                    )
                    if key in dead:
                        drop = True
                        counts["removed_dead"] += 1
            else:
                bm = _BLOCK_TOKEN_RE.match(stripped)
                if bm and current_ats != "workday":
                    tok = bm.group(1)
                    key = source_identity_key(current_ats, tok)
                    if key in dead:
                        drop = True
                        skip_block_indent = indent
                        counts["removed_dead"] += 1
                    elif key in wrong:
                        fixed = wrong[key]
                        sugg_key = source_identity_key(current_ats, fixed)
                        if sugg_key in existing_keys and sugg_key != key:
                            drop = True
                            counts["fixed_wrong_slug"] += 1
                        else:
                            disp = _quote_yaml_token(fixed)
                            line = re.sub(
                                rf"(token:\s*)['\"]?{re.escape(tok)}['\"]?",
                                rf"\g<1>{disp}",
                                line,
                                count=1,
                            )
                            existing_keys.discard(key)
                            existing_keys.add(sugg_key)
                            counts["fixed_wrong_slug"] += 1
                else:
                    pm = _PLAIN_SCALAR_RE.match(stripped)
                    if pm and current_ats and current_ats != "workday":
                        tok = pm.group(1)
                        key = source_identity_key(current_ats, tok)
                        if key in dead:
                            drop = True
                            counts["removed_dead"] += 1
                        elif key in wrong:
                            fixed = wrong[key]
                            sugg_key = source_identity_key(current_ats, fixed)
                            if sugg_key in existing_keys and sugg_key != key:
                                drop = True
                                counts["fixed_wrong_slug"] += 1
                            else:
                                disp = _quote_yaml_token(fixed)
                                line = content[: indent] + f"- {disp}\n"
                                if content.endswith("\r"):
                                    line = line.rstrip("\n") + "\r\n"
                                existing_keys.discard(key)
                                existing_keys.add(sugg_key)
                                counts["fixed_wrong_slug"] += 1

        if not drop:
            out_lines.append(line)
        i += 1

    if dry_run:
        return counts

    lock = sources_path.parent / _LOCKFILE_NAME
    with single_writer_lock(lock):
        atomic_write_text(sources_path, "".join(out_lines))
    return counts
