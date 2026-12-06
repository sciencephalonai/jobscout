"""Stages for importing ATS slugs from a spreadsheet CSV."""

from __future__ import annotations

import csv
import json
import random
import re
import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from jobscout.services.source_probe import (
    PrescreenRow,
    classify_probe,
    prescreen_lookup_key,
    probe_ats_board,
)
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

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParsedCandidate:
        """Rebuild from JSONL stage cache."""
        return cls(
            ats=str(data["ats"]),
            slug=str(data["slug"]),
            company_name=str(data.get("company_name") or ""),
            source_url=str(data.get("source_url") or ""),
            stage=str(data.get("stage") or "parsed_from_url"),
            region=str(data.get("region") or "wd1"),
            site=str(data.get("site") or "External"),
            employer_type=str(data.get("employer_type") or "for_profit"),
        )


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


def candidate_cache_key(c: ParsedCandidate) -> str:
    """Stable validate-stage cache key."""
    if c.ats == "workday":
        return f"{c.ats}|{c.slug}|{c.region}|{c.site}".lower()
    if c.ats == "smartrecruiters":
        return f"{c.ats}|{c.slug}"
    return f"{c.ats}|{c.slug}".lower()


def _validate_one_candidate(
    c: ParsedCandidate,
    http: CompliantHttpClient,
    staffing_blocklist: set[str],
    prescreen: dict[tuple[str, str], PrescreenRow] | None,
) -> tuple[ParsedCandidate | None, dict[str, Any], list[tuple[str, str]]]:
    """Return (live_candidate or None, report_row, counter_bumps)."""
    bumps: list[tuple[str, str]] = []
    ps_key = prescreen_lookup_key(c.ats, c.slug)
    ps = (prescreen or {}).get(ps_key)
    extra_titles = list(ps.titles or []) if ps and ps.titles else []

    if ps is not None and ps.is_known_dead:
        bumps.append((c.ats, "dead"))
        return None, {**c.as_dict(), "class": "dead", "note": "prescreen cache"}, bumps

    probe = probe_ats_board(c.ats, c.slug, http, region=c.region, site=c.site)
    klass = classify_probe(probe.valid, probe.job_count)
    if klass == "dead":
        bumps.append((c.ats, "dead"))
        return None, {**c.as_dict(), "class": klass}, bumps
    if klass == "live_zero":
        bumps.append((c.ats, "live_zero"))
        return None, {**c.as_dict(), "class": klass, "jobs": 0}, bumps

    titles = [probe.sample_title] if probe.sample_title else []
    titles.extend(extra_titles)
    drop, reason = is_staffing_board(c.company_name, c.slug, staffing_blocklist, titles)
    if drop:
        bumps.append((c.ats, "staffing_dropped"))
        return None, {**c.as_dict(), "class": "staffing_dropped", "note": reason}, bumps

    bumps.append((c.ats, "validated_live_jobs"))
    return c, {**c.as_dict(), "class": "live_jobs", "jobs": probe.job_count}, bumps


def validate_candidates(
    candidates: list[ParsedCandidate],
    http: CompliantHttpClient,
    staffing_blocklist: set[str],
    counters: ImportCounters,
    *,
    prescreen: dict[tuple[str, str], PrescreenRow] | None = None,
    workers: int = 1,
    validate_cache: dict[str, Any] | None = None,
    validate_cache_path: Path | None = None,
) -> tuple[list[ParsedCandidate], list[dict[str, Any]]]:
    """VALIDATE + FILTER STAFFING; keep live_jobs only for writes."""
    live: list[ParsedCandidate] = []
    report_rows: list[dict[str, Any]] = []
    cache = validate_cache if validate_cache is not None else {}
    lock = threading.Lock()
    pool_workers = max(1, min(int(workers), 8))

    def apply_cached(entry: dict[str, Any]) -> None:
        row = entry.get("report_row") or {}
        report_rows.append(row)
        for b in entry.get("bumps") or []:
            if isinstance(b, dict):
                counters.bump(str(b["ats"]), str(b["metric"]), int(b.get("n") or 1))
            else:
                ats, metric = b
                counters.bump(str(ats), str(metric))
        if entry.get("live"):
            live.append(ParsedCandidate.from_dict(entry["live"]))

    pending: list[ParsedCandidate] = []
    for c in candidates:
        key = candidate_cache_key(c)
        if key in cache:
            apply_cached(cache[key])
        else:
            pending.append(c)

    if not pending:
        return live, report_rows

    def work(c: ParsedCandidate) -> tuple[str, ParsedCandidate | None, dict[str, Any], list[tuple[str, str]]]:
        key = candidate_cache_key(c)
        live_c, row, bumps = _validate_one_candidate(c, http, staffing_blocklist, prescreen)
        return key, live_c, row, bumps

    if pool_workers == 1:
        results = [work(c) for c in pending]
    else:
        results = []
        with ThreadPoolExecutor(max_workers=pool_workers) as pool:
            futs = {pool.submit(work, c): c for c in pending}
            for fut in as_completed(futs):
                results.append(fut.result())

    for key, live_c, row, bumps in results:
        with lock:
            for ats, metric in bumps:
                counters.bump(ats, metric)
            report_rows.append(row)
            if live_c is not None:
                live.append(live_c)
        if validate_cache_path is not None:
            payload = {
                "key": key,
                "report_row": row,
                "bumps": [{"ats": a, "metric": m} for a, m in bumps],
                "live": live_c.as_dict() if live_c else None,
            }
            save_stage_cache_row(validate_cache_path, key, payload)

    return live, report_rows


def reverify_prescreen_sample(
    prescreen: dict[tuple[str, str], PrescreenRow],
    http: CompliantHttpClient,
    *,
    per_ats: int,
) -> dict[str, Any]:
    """Re-probe random prescreen-live slugs per ATS and report agreement."""
    if per_ats <= 0 or not prescreen:
        return {"checked": 0, "agree": 0, "mismatch": []}
    by_ats: dict[str, list[PrescreenRow]] = {}
    for row in prescreen.values():
        if row.is_known_dead:
            continue
        by_ats.setdefault(row.ats, []).append(row)
    checked = 0
    agree = 0
    mismatch: list[dict[str, str]] = []
    for ats, rows in by_ats.items():
        sample = rows if len(rows) <= per_ats else random.sample(rows, per_ats)
        for ps in sample:
            probe = probe_ats_board(ats, ps.slug, http)
            live = probe.valid and probe.job_count >= 1
            ps_live = ps.jobs >= 1 or str(ps.status).startswith("2")
            checked += 1
            if live == ps_live:
                agree += 1
            else:
                mismatch.append({
                    "ats": ats,
                    "slug": ps.slug,
                    "prescreen_jobs": str(ps.jobs),
                    "probe_jobs": str(probe.job_count),
                    "probe_valid": str(probe.valid),
                })
    return {"checked": checked, "agree": agree, "mismatch": mismatch}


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


def _seed_dedupe_key(name: str) -> str:
    """Normalize company seed names for de-duplication."""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s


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
                existing.add(_seed_dedupe_key(s))
    to_add = [n for n in clean if _seed_dedupe_key(n) not in existing]
    if not to_add:
        return 0
    from datetime import date

    hdr = f"# appended by extract_ats_from_urls.py on {date.today().isoformat()}\n"
    with path.open("a") as f:
        f.write(hdr)
        for n in to_add:
            f.write(n + "\n")
        f.flush()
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
    """Append one stage cache row (crash-safe: append + flush)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"key": key, **payload}, ensure_ascii=False) + "\n")
        f.flush()


def replay_counter_bumps(counters: ImportCounters, bumps: list[dict[str, Any]]) -> None:
    """Re-apply metric bumps stored in a stage cache entry."""
    for b in bumps:
        counters.bump(str(b["ats"]), str(b["metric"]), int(b.get("n") or 1))


def collect_bumps_since(
    counters: ImportCounters,
    before_by_ats: dict[str, Counter[str]],
) -> list[dict[str, Any]]:
    """Serialize per-ATS counter deltas after a stage for JSONL resume."""
    bumps: list[dict[str, Any]] = []
    for ats, ctr in counters.by_ats.items():
        prev = before_by_ats.get(ats, Counter())
        for metric, val in ctr.items():
            delta = val - prev.get(metric, 0)
            if delta:
                bumps.append({"ats": ats, "metric": metric, "n": delta})
    return bumps


def counter_snapshot(counters: ImportCounters) -> dict[str, Counter[str]]:
    """Shallow copy of per-ATS counters for ``collect_bumps_since``."""
    return {k: Counter(v) for k, v in counters.by_ats.items()}