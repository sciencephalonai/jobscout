"""Query-side helpers: repost dedup, date-range parsing, resume matching, and
saved-search counting. Stateless functions that take the open stores as params.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any

from jobscout.embed import EmbeddingDimensionError, embed_query
from jobscout.models import Job, JobsResponse, UserProfile
from jobscout.normalize import normalize_text, normalize_title
from jobscout.relational import RelationalStore
from jobscout.search import build_filters, execute_search
from jobscout.services.source_config import _DEFAULT_AUTHORITY, _SOURCE_AUTHORITY
from jobscout.store import WeaviateStore
from jobscout.verdict import priority_key
from jobscout.verdict import score as score_verdict

log = logging.getLogger(__name__)

# "Best Match" sort scores this many candidates then paginates in-memory.
MATCH_WINDOW = 500

# Cache of resume embeddings keyed by (profile_id, resume hash) — bounded, best-effort.
_resume_vec_cache: dict[str, list[float]] = {}
# Resume↔job cosine scores: a Weaviate near_vector query per request otherwise.
# Keyed by the same (profile, resume) identity as the vector; short TTL so newly
# ingested jobs pick up a semantic score within minutes (missing → None, which
# the verdict engine already handles by redistributing that weight).
_sem_scores_cache: dict[str, tuple[float, dict[str, float]]] = {}
_SEM_SCORES_TTL_S = 300.0


def _profile_search_query(profile: UserProfile) -> str | None:
    """Build a bounded, evidence-backed retrieval query for recommendation feeds.

    The old For You path pulled the newest 500 records and only ranked that
    arbitrary slice.  Target roles first, followed by verified resume skills,
    gives Weaviate's hybrid retrieval a chance to fetch the relevant candidate
    pool before the deterministic verdict gates run.  No inferred or unsupported
    keywords are added.
    """
    terms: list[str] = []
    seen: set[str] = set()
    for raw in [
        *(profile.target_titles or []),
        *(profile.interests or []),
        *(profile.skills or [])[:20],
    ]:
        term = " ".join((raw or "").split()).strip()
        key = term.casefold()
        if not term or key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return " ".join(terms)[:1_500] or None


# Same-company titles at/above this ratio are treated as the same posting —
# e.g. "Sr. Software Engineer" vs "Senior Software Engineer" (0.90 differ by
# more than normalize_title's whitespace/punctuation/casing pass alone
# collapses). Matches the threshold skills.py already uses for fuzzy skill
# matching; conservative on purpose — a missed merge just shows one extra
# card, a wrongful merge hides a real distinct opening.
_TITLE_FUZZY_THRESHOLD = 0.90
# SequenceMatcher.ratio() is worst-case O(n*m) in string length; job titles are
# unbounded (no max_length on Job.title) and come from scraped sources this
# process doesn't control, so an adversarial or malformed source posting a
# pathologically long title could make one dedupe pass expensive. Capping the
# comparison length bounds the cost regardless of what a source sends, without
# affecting any real title (job titles are never remotely this long).
_TITLE_FUZZY_COMPARE_CAP = 200


def _dedupe_jobs(jobs: list[Job]) -> list[Job]:
    """Collapse near-duplicate reposts within a page, keeping the most
    authoritative source. Company must match exactly after normalization
    (never fuzzy-matched — two real companies with similar names must stay
    distinct); titles are clustered by fuzzy ratio within each company so
    cosmetic phrasing differences across sources (not just whitespace/casing)
    still collapse. The kept job carries ``duplicate_count`` + ``also_on``
    (the other sources). Page-scoped (MVP)."""
    by_company: dict[str, list[tuple[str, Job]]] = {}
    order: list[str] = []
    for j in jobs:
        company_key = normalize_text(j.company or "")
        title_key = normalize_title(j.title or "")
        if company_key not in by_company:
            by_company[company_key] = []
            order.append(company_key)
        by_company[company_key].append((title_key, j))

    out: list[Job] = []
    for company_key in order:
        entries = by_company[company_key]
        # Greedy clustering: each entry joins the first existing cluster whose
        # representative (first member's) title is fuzzy-similar enough,
        # else starts a new cluster. O(n^2) in cluster count per company,
        # fine at page scale (<= ~50 jobs/company/page).
        # Order-dependent by design: a title only ever compares against each
        # cluster's ORIGINAL first member, never the newest. So A~B and B~C
        # (both >= threshold) but A~C < threshold: if A creates the cluster,
        # C compares only to A, fails, and starts its own cluster — the real
        # A-B-C chain never fully merges. Accepted: a same-company chain with
        # that much drift (each hop within threshold, but not the endpoints)
        # is rare for real job titles, and single-link (vs. transitive)
        # clustering is the conservative failure direction — a missed merge
        # shows one extra card, never a wrongful one.
        clusters: list[list[Job]] = []
        reps: list[str] = []
        for title_key, j in entries:
            placed = False
            title_capped = title_key[:_TITLE_FUZZY_COMPARE_CAP]
            for idx, rep in enumerate(reps):
                # Cap BOTH the equality fast-path and the ratio() fallback —
                # `==` on two full-length strings is still O(len), so a source
                # sending many same-company jobs with pathologically long,
                # identical titles would pay the exact uncapped cost the cap
                # exists to bound, just via this branch instead of ratio().
                rep_capped = rep[:_TITLE_FUZZY_COMPARE_CAP]
                if title_capped == rep_capped or SequenceMatcher(
                    None, title_capped, rep_capped
                ).ratio() >= _TITLE_FUZZY_THRESHOLD:
                    clusters[idx].append(j)
                    placed = True
                    break
            if not placed:
                clusters.append([j])
                reps.append(title_key)

        for members in clusters:
            if len(members) == 1:
                out.append(members[0])
                continue
            members.sort(key=lambda j: _SOURCE_AUTHORITY.get(j.source, _DEFAULT_AUTHORITY))
            kept = members[0]
            kept.duplicate_count = len(members) - 1
            kept.also_on = sorted({m.source for m in members[1:]})
            out.append(kept)
    return out


def _date_range_to_dates(
    date_range: str | None,
    date_from: str | None,
    date_to: str | None,
) -> tuple[date | None, date | None, str | None]:
    """Return (from_date, to_date, preset_key) to pass to build_filters."""
    _PRESETS = {"6h", "12h", "18h", "24h", "7d", "14d", "21d", "1m"}
    if date_range in _PRESETS:
        return None, None, date_range
    if date_range == "custom":
        from_d = date.fromisoformat(date_from) if date_from else None
        to_d = date.fromisoformat(date_to) if date_to else None
        return from_d, to_d, None
    return None, None, None


def _semantic_scores(profile: UserProfile, store: WeaviateStore) -> dict[str, float]:
    """Return {job_id: similarity} of jobs to the profile's resume, or {} if the
    profile has no resume text or embedding fails (→ deterministic-only scoring)."""
    text = (getattr(profile, "resume_text", None) or "").strip()
    if not text:
        return {}
    key = f"{profile.id}:{hash(text)}"
    cached = _sem_scores_cache.get(key)
    if cached is not None and (time.monotonic() - cached[0]) < _SEM_SCORES_TTL_S:
        return cached[1]
    try:
        vec = _resume_vec_cache.get(key)
        if vec is None:
            vec = embed_query(text)
            if len(_resume_vec_cache) > 64:
                _resume_vec_cache.clear()
            _resume_vec_cache[key] = vec
        scores = store.near_vector_scores(vec, limit=MATCH_WINDOW)
        if len(_sem_scores_cache) > 32:
            _sem_scores_cache.clear()
        _sem_scores_cache[key] = (time.monotonic(), scores)
        return scores
    except EmbeddingDimensionError:
        # A broken model/index dimension contract is a deploy-time config error,
        # not a transient outage — don't let For You quietly degrade to
        # deterministic ranking with only a warning. Surface it.
        raise
    except Exception as exc:  # noqa: BLE001 — semantic is optional, never fatal
        log.warning("semantic scoring unavailable (%s) — deterministic only", exc)
        return {}


def _match_resume_to_jobs(
    resume_text: str,
    profile: UserProfile | None,
    limit: int,
    store: WeaviateStore,
    relational: RelationalStore,
) -> JobsResponse:
    """Embed the resume, find nearest jobs, and (if a profile is given) verdict-score
    them with matched/gap keywords. Shared by /api/match and /api/match/upload."""
    filters = None
    if profile is not None:
        filters = build_filters(
            exclude_citizenship_required=profile.reject_citizenship_only,
            include_active=True,
        )

    vector = embed_query(resume_text)
    jobs = store.search_near_vector(vector, filters=filters, limit=limit)

    verdicts: dict[str, Any] = {}
    if profile is not None:
        excluded = relational.get_excluded_job_ids(profile.id)
        jobs = [j for j in jobs if j.job_id not in excluded]
        scored = [(j, score_verdict(j, profile)) for j in jobs]
        scored.sort(
            key=lambda pair: priority_key(pair[1], profile.prefer_cap_exempt)
        )
        jobs = [j for j, _ in scored]
        verdicts = {v.job_id: v for _, v in scored}

    return JobsResponse(
        jobs=jobs, total=len(jobs), page=1, page_size=limit, verdicts=verdicts,
    )


def _count_matches(
    store: WeaviateStore, filters: dict[str, Any], ingested_after: datetime | None
) -> int:
    """Count jobs matching a saved search's filters (optionally only those ingested
    after a cutoff). Reuses build_filters + execute_search; page_size=1 for the total."""
    f = build_filters(
        remote=filters.get("remote"),
        visa=filters.get("visa"),
        source=filters.get("source"),
        company_size=filters.get("company_size"),
        exp=filters.get("exp"),
        employer_type=filters.get("employer_type"),
        cap_exempt=filters.get("cap_exempt"),
        security_clearance=filters.get("security_clearance"),
        exclude_no_sponsorship=bool(filters.get("exclude_no_sponsorship")),
        h1b_sponsor=bool(filters.get("h1b_sponsor")),
        everify=bool(filters.get("everify")),
        date_range=filters.get("date_range"),
        ingested_after=ingested_after,
        include_active=True,
    )
    res = execute_search(
        store=store, q=filters.get("q"), alpha=float(filters.get("alpha", 0.5)),
        filters=f, sort="relevance", page=1, page_size=1,
    )
    return res.total
