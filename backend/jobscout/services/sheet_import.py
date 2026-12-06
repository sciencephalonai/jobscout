"""Stages for importing ATS slugs from a spreadsheet CSV."""

from __future__ import annotations

import csv
import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jobscout.adapters.base import CompliantHttpClient
from jobscout.services.ats_parse import (
    SLUG_ATS_WITH_ADAPTER,
    careers_page_fetchable,
    detect_ats_embeds_in_html,
    is_malformed_slug,
    is_valid_slug_chars,
    parse_ats_url,
    sheet_ats_normalize,
    source_entry_key,
)
from jobscout.services.source_probe import classify_probe, probe_ats_board
from jobscout.services.staffing_filter import is_staffing_board

# ATS types named in the sheet that JobScout has no adapter for (ignored).
_NO_ADAPTER_ATS = frozenset({
    "bamboohr", "jazzhr", "peopleadmin", "oracle_hcm", "pageup", "phenom",
    "taleo", "icims", "rss",
})

_SUPPORTED = SLUG_ATS_WITH_ADAPTER | frozenset({"workday"})

_HTML_SIZE_CAP = 1_500_000


@dataclass
class ParsedCandidate:
    """One ATS slug extracted from the sheet (pre-validation)."""

    ats: str
    slug: str
    company_name: str
    source_url: str
    stage: str  # parsed_from_url | detected_from_page
    region: str = "wd1"
    site: str = "External"
    employer_type: str = "for_profit"

    def as_dict(self) -> dict[str, str]:
        return {
            "ats": self.ats,
            "slug": self.slug,
            "company_name": self.company_name,
            "source_url": self.source_url,
            "stage": self.stage,
            "region": self.region,
            "site": self.site,
            "employer_type": self.employer_type,
        }


@dataclass
class ImportCounters:
    """Per-ATS and total counts for the import report."""

    totals: Counter[str] = field(default_factory=Counter)
    by_ats: dict[str, Counter[str]] = field(default_factory=dict)

    def bump(self, ats: str, metric: str, n: int = 1) -> None:
        self.totals[metric] += n
        self.by_ats.setdefault(ats, Counter())[metric] += n


def read_sheet_csv(path: Path) -> Iterator[dict[str, str]]:
    """Yield normalized dict rows from COMBINED_SOURCES-style CSV."""
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            yield {
                "source": (row.get("source") or "").strip(),
                "type_ats": (row.get("type_ats") or "").strip(),
                "board_slug_or_url": (row.get("board_slug_or_url") or "").strip(),
                "lane_owner": (row.get("lane_owner") or "").strip(),
                "notes": (row.get("notes") or "").strip(),
            }


def stage_parse_row(row: dict[str, str], counters: ImportCounters) -> list[ParsedCandidate]:
    """PARSE: URLs → slugs; plain slugs → validated tokens."""
    ats = sheet_ats_normalize(row["type_ats"])
    url_or_slug = row["board_slug_or_url"]
    name = row["source"] or url_or_slug

    if not ats or ats == "careers_page":
        return []

    if ats in _NO_ADAPTER_ATS:
        counters.bump(ats, "unsupported_ats_ignored")
        return []

    if ats not in _SUPPORTED:
        counters.bump(ats, "unsupported_ats_ignored")
        return []

    out: list[ParsedCandidate] = []
    if url_or_slug.lower().startswith("http"):
        parsed = parse_ats_url(url_or_slug)
        if parsed:
            out.append(ParsedCandidate(
                ats=parsed["ats"],
                slug=parsed["slug"],
                company_name=name,
                source_url=url_or_slug,
                stage="parsed_from_url",
                region=parsed.get("region", "wd1"),
                site=parsed.get("site", "External"),
            ))
            counters.bump(parsed["ats"], "parsed_from_url")
        return out

    if is_malformed_slug(url_or_slug) or not is_valid_slug_chars(url_or_slug):
        counters.bump(ats, "malformed_skipped")
        return []

    out.append(ParsedCandidate(
        ats=ats,
        slug=url_or_slug.strip(),
        company_name=name,
        source_url="",
        stage="parsed_from_url",
    ))
    counters.bump(ats, "parsed_from_url")
    return out


def stage_detect_row(
    row: dict[str, str],
    http: CompliantHttpClient,
    counters: ImportCounters,
) -> tuple[list[ParsedCandidate], str | None]:
    """DETECT ATS embeds on custom careers pages. Returns (candidates, seed_name)."""
    ats = sheet_ats_normalize(row["type_ats"])
    url = row["board_slug_or_url"]
    name = row["source"] or ""

    needs_detect = ats == "careers_page" or (
        url.lower().startswith("http") and parse_ats_url(url) is None
    )
    if not needs_detect:
        return [], None

    if not careers_page_fetchable(url):
        counters.bump("careers_page", "malformed_skipped")
        return [], None

    try:
        resp = http.get(url)
    except Exception:  # noqa: BLE001
        counters.bump("careers_page", "malformed_skipped")
        return [], name or None

    if resp.status_code != 200:
        counters.bump("careers_page", "malformed_skipped")
        return [], name or None

    body = (resp.text or "")[:_HTML_SIZE_CAP]
    embeds = detect_ats_embeds_in_html(body)
    if not embeds:
        counters.bump("careers_page", "seeds_fallback")
        return [], name or urlparse(url).netloc or None

    found: list[ParsedCandidate] = []
    for emb in embeds:
        counters.bump(emb["ats"], "detected_from_page")
        found.append(ParsedCandidate(
            ats=emb["ats"],
            slug=emb["slug"],
            company_name=name,
            source_url=url,
            stage="detected_from_page",
            region=emb.get("region", "wd1"),
            site=emb.get("site", "External"),
        ))
    return found, None


def dedupe_candidates(
    candidates: list[ParsedCandidate],
    existing_keys: set[tuple[str, str]],
    counters: ImportCounters,
) -> list[ParsedCandidate]:
    """Drop duplicates against config and within the batch."""
    seen_batch: set[tuple[str, str]] = set()
    kept: list[ParsedCandidate] = []
    for c in candidates:
        key = source_entry_key({"ats": c.ats, "slug": c.slug})
        if key in existing_keys:
            counters.bump(c.ats, "duplicate_of_existing")
            continue
        if key in seen_batch:
            counters.bump(c.ats, "duplicate_of_existing")
            continue
        seen_batch.add(key)
        kept.append(c)
    return kept


def validate_candidates(
    candidates: list[ParsedCandidate],
    http: CompliantHttpClient,
    staffing_blocklist: set[str],
    counters: ImportCounters,
) -> tuple[list[ParsedCandidate], list[dict[str, Any]]]:
    """VALIDATE + FILTER STAFFING; keep live_jobs only for writes."""
    live: list[ParsedCandidate] = []
    report_rows: list[dict[str, Any]] = []

    for c in candidates:
        probe = probe_ats_board(c.ats, c.slug, http, region=c.region, site=c.site)
        klass = classify_probe(probe.valid, probe.job_count)
        if klass == "dead":
            counters.bump(c.ats, "dead")
            report_rows.append({**c.as_dict(), "class": klass})
            continue
        if klass == "live_zero":
            counters.bump(c.ats, "live_zero")
            report_rows.append({**c.as_dict(), "class": klass, "jobs": 0})
            continue

        titles = [probe.sample_title] if probe.sample_title else []
        drop, reason = is_staffing_board(c.company_name, c.slug, staffing_blocklist, titles)
        if drop:
            counters.bump(c.ats, "staffing_dropped")
            report_rows.append({**c.as_dict(), "class": "staffing_dropped", "note": reason})
            continue

        counters.bump(c.ats, "validated_live_jobs")
        live.append(c)
        report_rows.append({**c.as_dict(), "class": "live_jobs", "jobs": probe.job_count})
    return live, report_rows


def build_discovered_payload(
    live: list[ParsedCandidate],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Shape rows for append_discovered_entries."""
    slug_like: dict[str, list[dict[str, Any]]] = {}
    workday: list[dict[str, Any]] = []
    for c in live:
        if c.ats == "workday":
            workday.append({
                "tenant": c.slug,
                "region": c.region,
                "site": c.site,
                "type": c.employer_type,
                "name": c.company_name or c.slug,
            })
        else:
            slug_like.setdefault(c.ats, []).append({
                "token": c.slug,
                "type": c.employer_type,
            })
    return slug_like, workday


def append_company_seeds(path: Path, names: list[str], *, dry_run: bool) -> int:
    """Append de-duplicated company names under a dated comment header."""
    clean = [n.strip() for n in names if n and n.strip()]
    if not clean or dry_run:
        return len(clean)
    existing: set[str] = set()
    if path.exists():
        for line in path.read_text().splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                existing.add(s.lower())
    to_add = [n for n in clean if n.lower() not in existing]
    if not to_add:
        return 0
    from datetime import date

    hdr = f"# appended by extract_ats_from_urls.py on {date.today().isoformat()}\n"
    with path.open("a") as f:
        f.write(hdr)
        for n in to_add:
            f.write(n + "\n")
    return len(to_add)


def load_stage_cache(path: Path) -> dict[str, Any]:
    """JSONL stage cache (key → payload)."""
    out: dict[str, Any] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = str(row.get("key", ""))
        if key:
            out[key] = row
    return out


def save_stage_cache_row(path: Path, key: str, payload: dict[str, Any]) -> None:
    """Append one stage cache row."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"key": key, **payload}, ensure_ascii=False) + "\n")