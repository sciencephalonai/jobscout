"""Stages for importing ATS slugs from a spreadsheet CSV."""

from __future__ import annotations

import csv
import io
import json
import random
import re
import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jobscout.adapters.base import CompliantHttpClient
from jobscout.services.atomic_io import atomic_write_text
from jobscout.services.ats_parse import (
    SLUG_ATS_WITH_ADAPTER,
    cache_key_string,
    careers_page_fetchable,
    detect_ats_embeds_in_html,
    is_login_path_url,
    is_malformed_slug,
    is_valid_slug_chars,
    parse_ats_url,
    sheet_ats_normalize,
    source_identity_key,
)
from jobscout.services.safe_careers_fetch import fetch_careers_html
from jobscout.services.source_probe import (
    PrescreenRow,
    _jsonl_append_lock,
    classify_prescreen,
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

# Optional CSV columns used only for reporting — never for filtering.
_REPORT_ONLY_COLS = ("covered_by_jobscout", "gap")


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


def _decode_csv_bytes(raw: bytes) -> tuple[str, str]:
    """Decode CSV bytes as utf-8-sig, falling back to cp1252 (reported)."""
    try:
        return raw.decode("utf-8-sig"), "utf-8-sig"
    except UnicodeDecodeError:
        return raw.decode("cp1252"), "cp1252"


def read_sheet_csv(path: Path) -> Iterator[dict[str, str]]:
    """Yield normalized dict rows from COMBINED_SOURCES-style CSV.

    Header names and cell values are stripped. Optional
    ``covered_by_jobscout`` / ``gap`` columns are passed through for reporting
    only — never used for filtering. One bad row → counted by the caller as
    ``malformed_skipped`` via :func:`iter_sheet_rows`.
    """
    raw = path.read_bytes()
    text, _enc = _decode_csv_bytes(raw)
    reader = csv.DictReader(io.StringIO(text))
    # Strip header names.
    if reader.fieldnames:
        reader.fieldnames = [((h or "").strip()) for h in reader.fieldnames]
    for row in reader:
        if row is None:
            continue
        out: dict[str, str] = {
            "source": (row.get("source") or "").strip(),
            "type_ats": (row.get("type_ats") or "").strip(),
            "board_slug_or_url": (row.get("board_slug_or_url") or "").strip(),
            "lane_owner": (row.get("lane_owner") or "").strip(),
            "notes": (row.get("notes") or "").strip(),
        }
        for col in _REPORT_ONLY_COLS:
            if col in (row or {}):
                out[col] = (row.get(col) or "").strip()
        yield out


def iter_sheet_rows(
    path: Path,
    counters: ImportCounters,
) -> Iterator[dict[str, str]]:
    """Yield CSV rows; a single bad row bumps ``malformed_skipped`` and continues."""
    try:
        rows = list(read_sheet_csv(path))
    except Exception:  # noqa: BLE001
        counters.bump("_csv", "malformed_skipped")
        return
    for row in rows:
        try:
            # Touch required keys — KeyError → malformed.
            _ = row["type_ats"], row["board_slug_or_url"], row["source"]
            yield row
        except Exception:  # noqa: BLE001
            counters.bump("_csv", "malformed_skipped")


def stage_parse_row(row: dict[str, str], counters: ImportCounters) -> list[ParsedCandidate]:
    """PARSE: URLs → slugs; plain slugs → validated tokens."""
    ats = sheet_ats_normalize(row["type_ats"])
    url_or_slug = row["board_slug_or_url"]
    name = row["source"] or url_or_slug

    if url_or_slug.lower().startswith("http"):
        parsed = parse_ats_url(url_or_slug)
        if parsed and parsed["ats"] in _SUPPORTED:
            counters.bump(parsed["ats"], "parsed_from_url")
            return [ParsedCandidate(
                ats=parsed["ats"],
                slug=parsed["slug"],
                company_name=name,
                source_url=url_or_slug,
                stage="parsed_from_url",
                region=parsed.get("region", "wd1"),
                site=parsed.get("site", "External"),
            )]

    if not ats or ats == "careers_page":
        return []

    if ats in _NO_ADAPTER_ATS:
        counters.bump(ats, "unsupported_ats_ignored")
        return []

    if ats not in _SUPPORTED:
        counters.bump(ats, "unsupported_ats_ignored")
        return []

    if is_malformed_slug(url_or_slug) or not is_valid_slug_chars(url_or_slug):
        counters.bump(ats, "malformed_skipped")
        return []

    slug_candidate = ParsedCandidate(
        ats=ats,
        slug=url_or_slug.strip(),
        company_name=name,
        source_url="",
        stage="parsed_from_url",
    )
    counters.bump(ats, "parsed_from_url")
    return [slug_candidate]


def stage_detect_row(
    row: dict[str, str],
    http: CompliantHttpClient,
    counters: ImportCounters,
) -> tuple[list[ParsedCandidate], str | None]:
    """DETECT ATS embeds on custom careers pages. Returns (candidates, seed_name).

    Skips HTML detection when URL parsing already yielded an ATS slug (M9).
    Login pages are counted as ``login_page_skipped`` (M8), not silently lost.
    """
    ats = sheet_ats_normalize(row["type_ats"])
    url = row["board_slug_or_url"]
    name = row["source"] or ""

    # M9: URL already parses to a supported ATS. stage_parse_row emits it;
    # do not re-emit or recount here, and do not fall back to seeds.
    if url.lower().startswith("http"):
        parsed = parse_ats_url(url)
        if parsed and parsed["ats"] in _SUPPORTED:
            return [], None

    needs_detect = ats == "careers_page" or (
        url.lower().startswith("http") and parse_ats_url(url) is None
    )
    if not needs_detect:
        return [], None

    if is_login_path_url(url) or (
        url.lower().startswith("http") and not careers_page_fetchable(url)
    ):
        if url.lower().startswith("http") and is_login_path_url(url):
            counters.bump("careers_page", "login_page_skipped")
        else:
            counters.bump("careers_page", "malformed_skipped")
        return [], None

    if not careers_page_fetchable(url):
        counters.bump("careers_page", "malformed_skipped")
        return [], None

    # H2: SSRF-safe fetch (scheme/IP/redirect/byte-cap). CompliantHttpClient
    # still provides robots/rate-limit for sanctioned API probes elsewhere.
    result = fetch_careers_html(url)
    if not result.ok:
        counters.bump("careers_page", "fetch_failed")
        return [], None

    embeds = detect_ats_embeds_in_html(result.text)
    if not embeds:
        counters.bump("careers_page", "seeds_fallback")
        return [], name or urlparse(url).netloc or None

    found: list[ParsedCandidate] = []
    seen_keys: set[tuple[str, ...]] = set()
    for emb in embeds:
        key = source_identity_key(
            emb["ats"], emb["slug"],
            region=emb.get("region", "wd1"), site=emb.get("site", "External"),
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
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
    existing_keys: set[tuple[str, ...]],
    counters: ImportCounters,
) -> list[ParsedCandidate]:
    """Drop duplicates against config and within the batch (Workday = triple)."""
    seen_batch: set[tuple[str, ...]] = set()
    kept: list[ParsedCandidate] = []
    for c in candidates:
        key = source_identity_key(c.ats, c.slug, region=c.region, site=c.site)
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
    """Stable validate-stage cache key (SR slug + Workday site case preserved)."""
    return cache_key_string(c.ats, c.slug, region=c.region, site=c.site)


def _prescreen_titles_for(
    c: ParsedCandidate,
    ps: PrescreenRow | None,
) -> list[str]:
    """Use prescreen titles only when the record is for exactly this ats+slug."""
    if ps is None or not ps.titles:
        return []
    if ps.ats.lower() != c.ats.lower():
        return []
    if c.ats == "smartrecruiters":
        if ps.slug != c.slug:
            return []
    elif ps.slug.lower() != c.slug.lower():
        return []
    return list(ps.titles)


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

    # Prescreen dead (404/410 only) may short-circuit import (not --apply).
    if ps is not None and ps.is_known_dead:
        bumps.append((c.ats, "dead"))
        return None, {**c.as_dict(), "class": "dead", "note": "prescreen cache"}, bumps

    try:
        probe = probe_ats_board(c.ats, c.slug, http, region=c.region, site=c.site)
    except Exception as exc:  # noqa: BLE001 — one failing worker never aborts
        bumps.append((c.ats, "probe_unknown"))
        return None, {
            **c.as_dict(), "class": "unknown", "note": f"worker error: {exc}",
        }, bumps

    klass = classify_probe(probe)
    if klass == "unknown":
        bumps.append((c.ats, "probe_unknown"))
        return None, {
            **c.as_dict(), "class": "unknown",
            "note": probe.error or "transient",
            "http_status": str(probe.http_status or ""),
        }, bumps
    if klass == "dead":
        bumps.append((c.ats, "dead"))
        return None, {**c.as_dict(), "class": klass}, bumps
    if klass == "live_zero":
        bumps.append((c.ats, "live_zero"))
        return None, {**c.as_dict(), "class": klass, "jobs": 0}, bumps

    titles = [probe.sample_title] if probe.sample_title else []
    # Prescreen titles only when live sample unavailable AND exact ats+slug match.
    if not titles:
        titles.extend(_prescreen_titles_for(c, ps))
    drop, reason = is_staffing_board(c.company_name, c.slug, staffing_blocklist, titles)
    if drop:
        bumps.append((c.ats, "staffing_dropped"))
        return None, {**c.as_dict(), "class": "staffing_dropped", "note": reason}, bumps

    bumps.append((c.ats, "validated_live_jobs"))
    return c, {**c.as_dict(), "class": "live_jobs", "jobs": probe.job_count}, bumps


def _candidate_sort_key(c: ParsedCandidate) -> tuple[str, str, str, str]:
    """Stable order for reports/caches independent of thread completion."""
    slug = c.slug if c.ats == "smartrecruiters" else c.slug.lower()
    return (c.ats, slug, c.region or "", c.site or "")


def _report_row_sort_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    ats = str(row.get("ats") or "")
    slug_raw = str(row.get("slug") or "")
    slug = slug_raw if ats == "smartrecruiters" else slug_raw.lower()
    return (ats, slug, str(row.get("region") or ""), str(row.get("site") or ""))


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
    retry_unknown: bool = False,
) -> tuple[list[ParsedCandidate], list[dict[str, Any]]]:
    """VALIDATE + FILTER STAFFING; keep live_jobs only for writes.

    ``unknown`` rows are never cached as final: on ``--resume`` they are
    re-probed. ``retry_unknown`` forces re-probe of cached unknown entries.

    Each finished non-``unknown`` probe is appended to ``validate_cache_path``
    immediately (lock + flush) so an interrupted run still resumes. Output
    order is stable by ``(ats, slug, region, site)`` regardless of
    ``workers`` / thread completion order.
    """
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
    # Process cache hits in stable input order so report order is deterministic.
    for c in sorted(candidates, key=_candidate_sort_key):
        key = candidate_cache_key(c)
        entry = cache.get(key)
        if entry is not None:
            cached_class = str((entry.get("report_row") or {}).get("class") or "")
            # unknown is never final — always re-probe.
            if cached_class == "unknown":
                pending.append(c)
                continue
            if retry_unknown and cached_class == "unknown":
                pending.append(c)
                continue
            apply_cached(entry)
        else:
            pending.append(c)

    if not pending:
        live.sort(key=_candidate_sort_key)
        report_rows.sort(key=_report_row_sort_key)
        return live, report_rows

    pending.sort(key=_candidate_sort_key)

    def _persist_validate_row(
        key: str,
        live_c: ParsedCandidate | None,
        row: dict[str, Any],
        bumps: list[tuple[str, str]],
    ) -> None:
        """Append one non-unknown probe result immediately (crash-safe resume)."""
        # Do not cache unknown as final (C1) — skip write so --resume re-probes.
        if validate_cache_path is None or row.get("class") == "unknown":
            return
        payload = {
            "key": key,
            "report_row": row,
            "bumps": [{"ats": a, "metric": m} for a, m in bumps],
            "live": live_c.as_dict() if live_c else None,
        }
        save_stage_cache_row(validate_cache_path, key, payload)

    def work(c: ParsedCandidate) -> tuple[str, ParsedCandidate | None, dict[str, Any], list[tuple[str, str]]]:
        key = candidate_cache_key(c)
        live_c, row, bumps = _validate_one_candidate(c, http, staffing_blocklist, prescreen)
        # Persist as soon as this probe finishes — not after the whole pool drains —
        # so Ctrl-C / crash / sleep leaves a usable --resume cache.
        _persist_validate_row(key, live_c, row, bumps)
        return key, live_c, row, bumps

    results: list[tuple[str, ParsedCandidate | None, dict[str, Any], list[tuple[str, str]]]]
    if pool_workers == 1:
        results = [work(c) for c in pending]
    else:
        # Submit in sorted order. Cache writes happen inside ``work`` as each
        # probe completes (completion-order). Final live/report/counters are
        # sorted below so outputs stay worker-count-independent.
        pool = ThreadPoolExecutor(max_workers=pool_workers)
        futs = [pool.submit(work, c) for c in pending]
        results = []
        try:
            for fut, c in zip(futs, pending, strict=True):
                try:
                    results.append(fut.result())
                except Exception as exc:  # noqa: BLE001 — per-slug isolation
                    key = candidate_cache_key(c)
                    row = {**c.as_dict(), "class": "unknown", "note": str(exc)}
                    bumps = [(c.ats, "probe_unknown")]
                    # unknown is never cached as final.
                    results.append((key, None, row, bumps))
        except BaseException:
            # Cancel queued probes; wait for in-flight ones so their immediate
            # cache appends finish before the exception propagates to the caller.
            for fut in futs:
                fut.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)

    for _key, live_c, row, bumps in results:
        with lock:
            for ats, metric in bumps:
                counters.bump(ats, metric)
            report_rows.append(row)
            if live_c is not None:
                live.append(live_c)

    live.sort(key=_candidate_sort_key)
    report_rows.sort(key=_report_row_sort_key)
    return live, report_rows


DEFAULT_REVERIFY_SEED = 20261206


def reverify_prescreen_sample(
    prescreen: dict[tuple[str, str], PrescreenRow],
    http: CompliantHttpClient,
    *,
    per_ats: int,
    seed: int = DEFAULT_REVERIFY_SEED,
) -> dict[str, Any]:
    """Re-probe a seeded sample of prescreen-live slugs per ATS; report agreement.

    Uses a local ``random.Random(seed)`` over a sorted population so the sample
    is identical across runs and independent of dict/file insertion order.
    Prescreen rows whose slug is not a bare ATS token (e.g. a full Workday URL)
    are skipped and counted as ``reverify_skipped_unsupported``.

    Agreement compares :func:`classify_prescreen` vs :func:`classify_probe` on
    the same ``live_jobs`` / ``live_zero`` / ``dead`` buckets; probe
    ``unknown`` outcomes are counted in ``skipped_unknown``, not agree/mismatch.
    """
    if per_ats <= 0 or not prescreen:
        return {
            "seed": seed,
            "per_ats": per_ats,
            "sampled": [],
            "checked": 0,
            "agree": 0,
            "mismatch": [],
            "skipped_unknown": 0,
            "reverify_skipped_unsupported": 0,
        }

    by_ats: dict[str, list[PrescreenRow]] = {}
    skipped_unsupported = 0
    # Sort first so dict/file order cannot affect grouping or sampling.
    for row in sorted(
        prescreen.values(),
        key=lambda r: (r.ats, r.slug.lower(), r.region or "", r.site or ""),
    ):
        if row.is_known_dead:
            continue
        if not is_valid_slug_chars(row.slug):
            skipped_unsupported += 1
            continue
        by_ats.setdefault(row.ats, []).append(row)

    rng = random.Random(seed)
    checked = 0
    agree = 0
    skipped_unknown = 0
    mismatch: list[dict[str, str]] = []
    sampled: list[dict[str, str]] = []

    for ats in sorted(by_ats.keys()):
        rows = by_ats[ats]
        sample = rows if len(rows) <= per_ats else rng.sample(rows, per_ats)
        for ps in sample:
            sampled.append({
                "ats": ats,
                "slug": ps.slug,
                "region": ps.region or "",
                "site": ps.site or "",
            })
            # Pass Workday region/site from the prescreen row when present.
            probe = probe_ats_board(
                ats, ps.slug, http,
                region=ps.region or "wd1",
                site=ps.site or "External",
            )
            probe_class = classify_probe(probe)
            if probe_class == "unknown":
                skipped_unknown += 1
                continue
            ps_class = classify_prescreen(ps)
            checked += 1
            if ps_class == probe_class:
                agree += 1
            else:
                mismatch.append({
                    "ats": ats,
                    "slug": ps.slug,
                    "prescreen_class": ps_class,
                    "probe_class": probe_class,
                })

    mismatch.sort(key=lambda m: (m["ats"], m["slug"].lower()))
    return {
        "seed": seed,
        "per_ats": per_ats,
        "sampled": sampled,
        "checked": checked,
        "agree": agree,
        "mismatch": mismatch,
        "skipped_unknown": skipped_unknown,
        "reverify_skipped_unsupported": skipped_unsupported,
    }


def build_discovered_payload(
    live: list[ParsedCandidate],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Shape rows for append_discovered_entries (stable ats/slug/region/site order)."""
    slug_like: dict[str, list[dict[str, Any]]] = {}
    workday: list[dict[str, Any]] = []
    for c in sorted(live, key=_candidate_sort_key):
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
    # Dict insertion order follows first-seen ats after the stable candidate sort.
    return slug_like, workday


def _seed_dedupe_key(name: str) -> str:
    """Normalize company seed names for de-duplication."""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s


def append_company_seeds(path: Path, names: list[str], *, dry_run: bool) -> int:
    """Append de-duplicated company names under a dated comment header.

    New names are written in stable sorted order (by normalized dedupe key,
    then display name) so worker/completion order cannot reshuffle seeds.
    """
    clean = [n.strip() for n in names if n and n.strip()]
    if not clean or dry_run:
        return len(clean)
    existing: set[str] = set()
    prior = ""
    if path.exists():
        prior = path.read_text()
        for line in prior.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                existing.add(_seed_dedupe_key(s))
    # Preserve first display form per dedupe key, then sort for stable append.
    unique: dict[str, str] = {}
    for n in clean:
        key = _seed_dedupe_key(n)
        if key in existing or key in unique:
            continue
        unique[key] = n
    to_add = [unique[k] for k in sorted(unique.keys())]
    if not to_add:
        return 0
    from datetime import date

    hdr = f"# appended by extract_ats_from_urls.py on {date.today().isoformat()}\n"
    buf = prior
    if buf and not buf.endswith("\n"):
        buf += "\n"
    buf += hdr
    for n in to_add:
        buf += n + "\n"
    atomic_write_text(path, buf)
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
            # unknown is never a final cache hit
            if str((row.get("report_row") or {}).get("class") or "") == "unknown":
                continue
            if str(row.get("class") or "") == "unknown":
                continue
            out[key] = row
    return out


def save_stage_cache_row(path: Path, key: str, payload: dict[str, Any]) -> None:
    """Append one stage cache row (thread-safe: lock + append + flush)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _jsonl_append_lock, path.open("a") as f:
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
