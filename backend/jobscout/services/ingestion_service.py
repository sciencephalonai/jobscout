"""Ingestion + enrichment + watchlist-refresh background jobs.

Extracted from api/main.py. Stateless functions taking the open stores as
parameters; the API schedules them via BackgroundTasks / the scheduler.
"""
from __future__ import annotations

import logging
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from typing import Any

from jobscout.adapters import (
    AshbyAdapter,
    BreezyAdapter,
    GreenhouseAdapter,
    LeverAdapter,
    PersonioAdapter,
    PolymerAdapter,
    RecruiteeAdapter,
    RipplingAdapter,
    SmartRecruitersAdapter,
    TeamtailorAdapter,
    TrakstarHireAdapter,
    WorkableAdapter,
    WorkdayAdapter,
)
from jobscout.adapters.base import CompliantHttpClient
from jobscout.config import settings
from jobscout.eligibility import extract_work_authorization_evidence
from jobscout.embed import (
    EmbeddingDimensionError,
    EmbeddingQuotaError,
    embed_job,
    embed_jobs_batch,
)
from jobscout.enrich import (
    EnrichmentError,
    derive_cap_exempt,
    detect_recruiter_post,
    extract_enrichment,
    llm_is_configured,
)
from jobscout.models import Job, RunLog, UserProfile, validate_company_network_safety
from jobscout.normalize import is_us_job, normalize_title, raw_to_job, titles_fuzzy_match
from jobscout.relational import RelationalStore
from jobscout.services import scoring_cache
from jobscout.services.source_config import (
    _DEFAULT_AUTHORITY,
    _SOURCE_AUTHORITY,
    _build_adapters,
    _company_size_map,
    _load_sources_cfg,
)
from jobscout.source_intelligence import (
    AGGREGATOR_SOURCES,
    CURATED_SOURCES,
    GOVERNMENT_SOURCES,
    PRIMARY_SOURCES,
)
from jobscout.sponsors import is_everify_employer, is_known_h1b_sponsor
from jobscout.store import COLLECTION_NAME, WeaviateStore
from jobscout.verdict import (
    _OBVIOUS_UNRELATED_TITLES,
    _SENIORITY_RANK,
    _role_families,
    _title_seniority,
)

log = logging.getLogger(__name__)


# Keywords currently being auto-fetched, to avoid duplicate background runs.
_autofetch_inflight: set[str] = set()
AUTOFETCH_MIN_RESULTS = 3
# Cap on concurrent in-flight auto-fetches: each spawns a heavy multi-source
# ingest, so a burst of sparse searches must not be able to fan out unbounded.
AUTOFETCH_MAX_INFLIGHT = 2

# When a batched embed call fails with a non-quota error, the flush loops retry
# the batch one job at a time. If this many jobs fail in a row, the endpoint is
# down (not one bad description) — stop the one-call-at-a-time hammering and end
# the run cleanly, like a quota stop.
_PER_JOB_FALLBACK_ABORT = 5

# Jobs are embedded in batches of this size (one Gemini round-trip per batch —
# the per-call latency dominates, so 1 vs 20 costs about the same). Used by both
# _run_ingestion and _refresh_watchlist; module-level so tests can import it.
_EMBED_BATCH_SIZE = 20

# Hard wall-clock cap on one ATS-type's fetch inside a watchlist refresh. The
# raw-count cap (raw_cap) bounds memory but not time: a board that's large in
# COUNT and slow per request (per-domain pacing) could otherwise fetch silently
# for many minutes inside one pool worker. 8 min is generous for a real board.
_FETCH_ATS_DEADLINE_S = 480

# Cross-source repost dedup (_is_fuzzy_duplicate) is destructive — a false
# positive means a genuinely new job is never embedded at all — unlike
# query_service's display-only dedup threshold (_TITLE_FUZZY_THRESHOLD,
# 0.90), where a false positive only merges a UI grouping. Deliberately
# stricter and NOT shared with that constant. Found via review: 0.90 let
# "Senior Data Engineer" collide with "Senior Data Engineer II" (ratio
# 0.93) — two distinct postings.
_FUZZY_DEDUP_SUPPRESS_THRESHOLD = 0.97


def _apply_deterministic_eligibility(job: Job) -> None:
    """Apply explicit work-authorization wording before any LLM can infer it."""
    signals = extract_work_authorization_evidence(job.description)
    job.eligibility_evidence = signals["evidence"]
    if signals["visa_sponsorship"] == "no":
        job.visa_sponsorship = "no"
    if signals["citizenship_required"]:
        job.citizenship_required = True
    if signals["security_clearance"] == "required":
        job.security_clearance = "required"


def _is_fuzzy_duplicate(job: Job, weaviate_store: WeaviateStore) -> bool:
    """True if an already-indexed job for the same company has a
    fuzzy-similar title — a likely cross-source repost that would otherwise
    spend a fresh embed on a posting already in the index under a different
    ``job_id`` (``compute_job_id`` only catches an EXACT normalized
    company+title+city match; a source that phrases either differently gets a
    different hash and sails past that check).

    Cheap: one company-scoped Weaviate fetch (no vector search, no embed
    spent), then the same shared ``titles_fuzzy_match`` helper
    ``query_service._dedupe_jobs`` uses for the display "+N also on" badge —
    reused here, not reimplemented. The THRESHOLD is deliberately NOT
    shared, though (see ``_FUZZY_DEDUP_SUPPRESS_THRESHOLD``): that display
    check is cosmetic (a false positive just merges a UI grouping, the job
    stays indexed and searchable); this check is destructive (a false
    positive means the job is never embedded at all) and needs a much
    tighter bar.

    Round 9 S1-T3. Known gaps:
    - `WeaviateStore.find_by_company` matches the company string exactly, so
      a company name formatted differently across sources isn't caught —
      see that method's docstring.
    - Two genuinely different postings at the same company with very
      similar titles ("Senior Data Engineer" vs "Senior Data Engineer II")
      could still collide at a high threshold; `_FUZZY_DEDUP_SUPPRESS_THRESHOLD`
      trades a little recall for not silently dropping real, distinct jobs.
    """
    if not job.company:
        return False
    title_norm = normalize_title(job.title or "")
    if not title_norm:
        return False
    for existing in weaviate_store.find_by_company(job.company):
        existing_norm = normalize_title(existing.title or "")
        if titles_fuzzy_match(title_norm, existing_norm, threshold=_FUZZY_DEDUP_SUPPRESS_THRESHOLD):
            return True
    return False


def _is_profile_candidate(job: Job, profile: UserProfile) -> bool:
    """Cheap, conservative pre-LLM gate for a manual profile refresh.

    It drops only clear impossibilities. Semantic and skill judgment is deferred
    to query-time verdict/ranking so unfamiliar but plausible roles are retained.
    """
    if profile.needs_sponsorship and job.visa_sponsorship == "no":
        return False
    if profile.reject_citizenship_only and job.citizenship_required:
        return False
    if profile.reject_clearance and job.security_clearance == "required":
        return False
    # Role-type gate uses the SAME taxonomy as the query-time verdict
    # (_role_families), fail-open on both sides: a drop requires the profile
    # AND the job title to each map to known families with zero overlap.
    # (The old derive_category gate silently dropped titles the verdict would
    # recommend — e.g. "Business Intelligence Analyst" for a data-analyst
    # profile — before they were ever stored.)
    profile_families = set()
    for title in profile.target_titles:
        if title.strip():
            profile_families |= _role_families(title)
    job_families = _role_families(job.title)
    if profile_families and job_families and not (profile_families & job_families):
        return False
    # Licensed/direct-care occupations sit outside the family taxonomy on
    # purpose; don't let fail-open spend enrichment budget on them unless the
    # profile explicitly targets one.
    if (
        profile_families
        and not job_families
        and _OBVIOUS_UNRELATED_TITLES.search(job.title or "")
        and not any(
            _OBVIOUS_UNRELATED_TITLES.search(t or "") for t in profile.target_titles
        )
    ):
        return False
    # A title can advertise a level before the LLM finds a precise YoE value.
    # Fail-open on an unknown profile ceiling, matching the verdict's behavior.
    title_level = _title_seniority(job.title)
    title_rank = _SENIORITY_RANK.get(title_level) if title_level else None
    max_rank = _SENIORITY_RANK.get(profile.seniority_max)
    if title_rank is None or max_rank is None:
        return True
    return title_rank <= max_rank + 1


# ---------------------------------------------------------------------------
# Retention + first-run seed
# ---------------------------------------------------------------------------

# Keyless, fast sources used to make a fresh deployment non-empty. Simplify's
# curated new-grad feed leads (one cheap GET, highest entry-level density), then
# a few no-key aggregators / boards. No API keys required beyond Gemini embeddings.
SEED_SOURCES: frozenset[str] = frozenset(
    {"simplify", "remotive", "remoteok", "greenhouse"}
)
SEED_KEYWORDS = ["software engineer", "data engineer", "data scientist", "machine learning"]
_SEEDED_MARKER = "seeded_at"


def prune_stale_jobs(weaviate_store: WeaviateStore) -> int:
    """Drop jobs older than ``settings.retention_days`` (0 disables). Returns count.

    Reuses :meth:`WeaviateStore.purge_older_than` (posting age, falling back to
    ingest time). Kept deliberately past the ghost-risk window so a job is flagged
    before it is ever removed.
    """
    days = settings.retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=days)
    try:
        removed = weaviate_store.purge_older_than(cutoff)
        if removed:
            log.info("retention_pruned count=%s older_than_days=%s", removed, days)
        return removed
    except Exception:  # noqa: BLE001 — retention must never break an ingest
        log.warning("retention_prune_failed", exc_info=True)
        return 0


def seed_first_run(
    weaviate_store: WeaviateStore, relational_store: RelationalStore
) -> None:
    """One bounded ingest so a fresh deployment isn't empty, then stamp it done.

    Caller guarantees the preconditions (empty index, embedding key present, not
    already seeded). Stamps the marker only on success so a crash mid-seed retries
    on the next boot instead of leaving the index permanently empty.
    """
    log.info("first_run_seed_start count=%s sources=%s", settings.seed_job_count, sorted(SEED_SOURCES))
    try:
        _run_ingestion(
            keywords=SEED_KEYWORDS,
            location=None,
            results_wanted=settings.seed_job_count,
            weaviate_store=weaviate_store,
            relational_store=relational_store,
            source_names=SEED_SOURCES,
        )
    except Exception:  # noqa: BLE001
        log.warning("first_run_seed_failed", exc_info=True)
        return
    relational_store.set_meta(_SEEDED_MARKER, datetime.now(UTC).isoformat())
    log.info("first_run_seed_done")


# ---------------------------------------------------------------------------
# Shared embed + upsert ladder
# ---------------------------------------------------------------------------

def _per_job_fallback_embed(
    jobs: list[Job],
    upsert: Callable[[Job, list[float]], None],
    log_prefix: str,
) -> tuple[int, int, str | None]:
    """Embed *jobs* one at a time after a batch call failed for a non-quota,
    non-dimension reason (one bad description sinks the whole batched call).

    Aborts (returns a stop reason) after ``_PER_JOB_FALLBACK_ABORT`` CONSECUTIVE
    failures (a hard outage) OR ``2×`` that many TOTAL failures (a flapping
    provider that alternates pass/fail never trips the consecutive check but
    still grinds every batch). Returns ``(n_ingested, n_failed, stop_reason)``.
    """
    n_ok = n_fail = 0
    consecutive = total = 0
    for job in jobs:
        try:
            vec = embed_job(job.title, job.company, job.skills, job.description)
        except EmbeddingQuotaError as exc:
            log.warning("%s_stopped_embed_quota (per-job fallback)", log_prefix)
            return n_ok, n_fail, str(exc)
        except Exception:
            log.warning(
                "%s_job_embed_failed job_id=%s title=%r company=%r",
                log_prefix, job.job_id, job.title, job.company, exc_info=True,
            )
            n_fail += 1
            consecutive += 1
            total += 1
            if (consecutive >= _PER_JOB_FALLBACK_ABORT
                    or total >= 2 * _PER_JOB_FALLBACK_ABORT):
                log.warning(
                    "%s_per_job_fallback_aborted consecutive=%s total=%s",
                    log_prefix, consecutive, total,
                )
                return n_ok, n_fail, "per-job embed fallback aborted (endpoint failing)"
            continue
        consecutive = 0
        try:
            upsert(job, vec)
        except Exception:
            # A write failure (Weaviate/DuckDB), not an embed failure — don't
            # feed the embed-outage abort counters, just drop this one job and
            # keep going. Round 8 F-review: this call used to be unguarded, so
            # a single bad write aborted the whole per-job fallback loop.
            log.warning(
                "%s_upsert_failed job_id=%s title=%r company=%r",
                log_prefix, job.job_id, job.title, job.company, exc_info=True,
            )
            n_fail += 1
            continue
        n_ok += 1
    return n_ok, n_fail, None


def _embed_and_upsert(
    jobs: list[Job],
    *,
    source_url_of: Callable[[Job], tuple[str, str]],
    log_prefix: str,
    weaviate_store: WeaviateStore,
    relational_store: RelationalStore,
) -> tuple[int, int, str | None]:
    """Batch-embed *jobs*, upsert each to Weaviate + the ``job_sources`` side
    table; fall back to :func:`_per_job_fallback_embed` on a non-quota /
    non-dimension batch error.

    Returns ``(n_ingested, n_failed, stop_reason)``. ``stop_reason`` is ``None``
    when the caller may keep going; a string when the whole run must stop.
    Callers own their own counters + result channel; THIS owns the embed→upsert
    ladder (the part that drifted between ``_run_ingestion`` and
    ``_refresh_watchlist`` and caused the Round 7 bug — one place now).

    ``source_url_of(job)`` gives the (source, url) to record in ``job_sources``:
    for ``_run_ingestion`` the PRE source-authority-tiebreak origin, for
    ``_refresh_watchlist`` just ``(job.source, job.url)``.
    """
    from jobscout.models import JobSource

    if not jobs:
        return 0, 0, None

    def _upsert(job: Job, vec: list[float]) -> None:
        src, url = source_url_of(job)
        weaviate_store.upsert(job, vec)
        relational_store.upsert_job_source(JobSource(
            job_id=job.job_id, source=src, url=url, posted_date=job.posted_date,
        ))

    try:
        vectors = embed_jobs_batch([
            (j.title, j.company, j.skills, j.description) for j in jobs
        ])
    except EmbeddingQuotaError as exc:
        log.warning("%s_stopped_embed_quota", log_prefix)
        return 0, 0, str(exc)
    except EmbeddingDimensionError as exc:
        # Not per-job data — the model/index dimension contract broke. Per-job
        # fallback would just fail N times and mislabel it as bad job data.
        log.error("%s_stopped_embed_dimension_lock: %s", log_prefix, exc)
        return 0, 0, str(exc)
    except Exception:
        # One malformed/oversized description fails the whole batched call.
        log.warning(
            "%s_batch_embed_failed batch_size=%s — falling back to per-job",
            log_prefix, len(jobs), exc_info=True,
        )
        return _per_job_fallback_embed(jobs, _upsert, log_prefix)

    n_ok = n_fail = 0
    pace = settings.ingest_write_pace_seconds
    for job, vector in zip(jobs, vectors, strict=True):
        if pace and n_ok:  # no sleep before the first write in a batch
            time.sleep(pace)
        try:
            _upsert(job, vector)
        except Exception:
            # A write failure (Weaviate/DuckDB) on an otherwise-successful
            # embed. Round 8 F-review: this used to be unguarded, so one bad
            # write mid-batch propagated past `pending.clear()` in the
            # wrapper — the already-upserted jobs ahead of it stayed in
            # `pending` and got silently re-embedded on the next flush.
            log.warning(
                "%s_upsert_failed job_id=%s title=%r company=%r",
                log_prefix, job.job_id, job.title, job.company, exc_info=True,
            )
            n_fail += 1
            continue
        n_ok += 1
    return n_ok, n_fail, None


# ---------------------------------------------------------------------------
# Background ingestion task (runs in a thread pool via BackgroundTasks)
# ---------------------------------------------------------------------------

def _run_ingestion(
    keywords: list[str],
    location: str | None,
    results_wanted: int,
    weaviate_store: WeaviateStore,
    relational_store: RelationalStore,
    profile: UserProfile | None = None,
    source_names: set[str] | frozenset[str] | None = None,
) -> None:
    """Iterate enabled adapters and ingest jobs into Weaviate + DuckDB.

    With a selected profile, an explicit eligibility/title-category precheck
    runs before LLM enrichment. Every candidate that passes that conservative
    gate is stored in the shared index; profile verdicts are query-time concerns.
    This preserves plausible jobs when enrichment is incomplete and lets future
    profile/ranking improvements reconsider the same canonical record.
    """
    cfg = _load_sources_cfg()
    sources_cfg: dict[str, Any] = cfg.get("sources", {})

    adapters = _build_adapters(sources_cfg)
    if source_names is not None:
        adapters = [adapter for adapter in adapters if adapter.name in source_names]
        # Profile refills should surface likely tech matches quickly. Workday is
        # valuable for cap-exempt roles but its multi-tenant/detail crawl is much
        # slower, so run the focused tech ATS sources first and Workday last.
        refill_order = {
            name: index for index, name in enumerate((
                # simplify first: one cheap GET, highest entry-level density.
                "simplify", "greenhouse", "lever", "ashby", "workable",
                "rippling", "recruitee", "smartrecruiters", "workday",
            ))
        }
        adapters.sort(key=lambda adapter: refill_order.get(adapter.name, 99))
        for adapter in adapters:
            if isinstance(adapter, WorkdayAdapter) and profile is not None:
                def _tenant_rank(tenant: dict[str, Any]) -> int:
                    employer_type = tenant.get("type", "unclear")
                    if employer_type == "hospital":
                        return 3
                    if profile.prefer_cap_exempt:
                        return 0 if employer_type in {
                            "university", "nonprofit", "government",
                        } else 1
                    return 0 if employer_type == "for_profit" else 1

                # Avoid spending the first minutes of a technical profile refill
                # on hospital clinical boards. Relevant tech employers lead,
                # cap-exempt universities/nonprofits follow, hospitals remain a
                # last-resort source for explicitly matching technical titles.
                adapter.tenants.sort(key=_tenant_rank)
    size_map = _company_size_map(sources_cfg)

    # Per-run cache: normalized company name -> size bucket, populated as jobs
    # are enriched so repeated companies in the same run reuse an estimate
    # rather than each triggering a fresh LLM guess. Config (size_map) still
    # takes precedence over anything cached here.
    run_size_cache: dict[str, str] = {}

    # Per-RUN embedding budget so a single "Get latest jobs" can't exhaust the
    # day's Gemini free-tier quota (1,000/day). Shared across adapters; when it's
    # reached, or the provider 429s, we stop cleanly and record why.
    budget = settings.embed_daily_budget
    embeds_used = 0
    stop_reason: str | None = None

    def _fetch(adapter: Any) -> tuple[Any, list[dict], str | None]:
        """Network phase only — one CompliantHttpClient per worker thread.

        Adapters own disjoint domains, so per-domain rate limiting/robots stay
        intact with a client per worker. Everything stateful (enrichment, embed
        budget, DuckDB/Weaviate writes, run logs) remains on the main thread.
        """
        client = CompliantHttpClient()
        try:
            raws = list(adapter.search(
                keywords=keywords,
                location=location,
                results_wanted=results_wanted,
                since=None,
                http=client,
            ))
            return adapter, raws, None
        except Exception:
            log.error("adapter_fetch_failed adapter=%s", adapter.name, exc_info=True)
            return adapter, [], traceback.format_exc()
        finally:
            client.close()

    fetch_workers = max(1, int(settings.ingest_fetch_workers))
    # Round 9 S3-review fix: write each adapter's 'running' row BEFORE
    # dispatching its fetch, not after. `get_sources_status` (the live
    # progress list's data source) returns the latest run PER SOURCE
    # globally — with no row for this run yet, a source not yet started
    # showed its previous run's stale done/failed status as if it were
    # this run's progress. Pre-creating the row makes every adapter show
    # "running" the instant this run starts, not just once its fetch ends.
    run_logs: dict[str, RunLog] = {
        adapter.name: relational_store.start_run(adapter.name) for adapter in adapters
    }
    with ThreadPoolExecutor(max_workers=fetch_workers) as pool:
        futures = [pool.submit(_fetch, adapter) for adapter in adapters]
        for future in as_completed(futures):
            adapter, raws, fetch_error = future.result()
            if stop_reason:
                # Budget/quota hit on an earlier adapter — this one's raws are
                # never processed. Its 'running' row (pre-created above) must
                # still be closed out, or it's stuck 'running' forever in
                # `get_sources_status` until some LATER run overwrites it.
                relational_store.finish_run(
                    run_id=run_logs[adapter.name].id,
                    count_ingested=0, count_failed=0,
                    error=f"skipped: {stop_reason}",
                )
                continue
            run_log: RunLog = run_logs[adapter.name]
            count_ingested = 0
            count_failed = 0
            count_seen = 0
            count_filtered = 0
            count_skipped = 0  # already-indexed jobs skipped (no embed spent)
            count_skipped_fuzzy = 0  # cross-source repost, different job_id (Round 9)
            count_skipped_denylist = 0  # obviously-unrelated occupation (Round 9)
            error_msg: str | None = fetch_error
            pending: list[tuple[Job, str, str]] = []
            flush_failed_on_quota = False

            def _flush_pending(pending: list[tuple[Job, str, str]]) -> None:
                """Batch-embed + upsert buffered (job, source, url) triples for
                THIS adapter, via the shared :func:`_embed_and_upsert` ladder.

                A fresh closure per adapter (counts never leak across adapters).
                Mutates via ``nonlocal``: ``embeds_used``, ``count_ingested``,
                ``count_failed``, and — on any stop — ``stop_reason`` +
                ``flush_failed_on_quota``. ``pending`` is a parameter (not a
                loop-variable closure) and is always emptied here.

                The buffered (source, url) is the PRE source-authority-tiebreak
                origin — ``job.source`` / ``job.url`` may since have been
                overwritten — so it's threaded to the shared ladder by object
                identity.
                """
                nonlocal embeds_used, count_ingested, count_failed, stop_reason, flush_failed_on_quota
                if not pending:
                    return
                src_url = {id(job): (s, u) for job, s, u in pending}
                try:
                    n_ing, n_fail, reason = _embed_and_upsert(
                        [job for job, _, _ in pending],
                        source_url_of=lambda job: src_url[id(job)],
                        log_prefix="ingest",
                        weaviate_store=weaviate_store,
                        relational_store=relational_store,
                    )
                    embeds_used += n_ing
                    count_ingested += n_ing
                    count_failed += n_fail
                    if reason is not None:
                        stop_reason = reason
                        flush_failed_on_quota = True
                finally:
                    # ALWAYS clear, even if _embed_and_upsert raises something
                    # it doesn't internally catch (latent trap flagged by
                    # Round 8's per-sprint re-review — today every internal
                    # path is caught, so this is defense-in-depth): otherwise
                    # the outer per-item catch swallows the exception and this
                    # same stuck batch gets re-attempted on every later item.
                    pending.clear()

            try:
                # Phase 1 (fast, sequential): build Job objects and apply every
                # cheap pre-filter (US-only, profile candidacy, company-size
                # lookup, already-indexed check) BEFORE the expensive step. No
                # network I/O except the local Weaviate existence check.
                prepped: list[tuple[Job, Any | None, str | None]] = []  # (job, existing, company_key)
                for raw in raws:
                    try:
                        job: Job = raw_to_job(raw, source=adapter.name)
                        count_seen += 1

                        if not is_us_job(
                            job.country, job.location_raw, job.remote_mode,
                            title=job.title,
                        ):
                            continue
                        if profile is None and _OBVIOUS_UNRELATED_TITLES.search(job.title or ""):
                            # Nursing/clinical/etc titles a data/tech job board
                            # has no business embedding when there's no profile
                            # to judge against. When a profile IS given,
                            # _is_profile_candidate below applies this same
                            # regex WITH its carve-out (a profile that
                            # explicitly targets one of these titles keeps it) —
                            # checking here unconditionally would make that
                            # carve-out unreachable.
                            count_skipped_denylist += 1
                            continue

                        _apply_deterministic_eligibility(job)
                        if profile is not None and not _is_profile_candidate(job, profile):
                            count_filtered += 1
                            continue

                        company_key = job.company.lower() if job.company else None
                        if company_key:
                            cfg_size = size_map.get(company_key)
                            if cfg_size:
                                job.company_size_bucket = cfg_size

                        existing = weaviate_store.get_by_id(job.job_id)
                        if existing is not None and existing.enrichment_status == "done":
                            count_skipped += 1
                            continue
                        if existing is None and _is_fuzzy_duplicate(job, weaviate_store):
                            # Same posting, different job_id hash (title/company
                            # phrased differently by this source) — don't spend
                            # an embed re-indexing what's already searchable.
                            count_skipped_fuzzy += 1
                            continue

                        prepped.append((job, existing, company_key))
                    except Exception:
                        log.warning("ingest_item_prep_failed", exc_info=True)
                        count_failed += 1

                # Phase 2 (slow, PARALLEL): the LLM enrichment calls. This was
                # previously one synchronous chat-completion per job, fully
                # sequential — the dominant latency cost of an ingest run (an
                # LLM call takes ~1-2s; embedding was already batched, fetch
                # was already parallelized, leaving enrichment as the one
                # remaining serial bottleneck between "new job found" and
                # "user sees it"). chat_json's OpenAI client is safe for
                # concurrent calls (httpx.Client dispatches concurrently); the
                # one shared mutable state it touches (_primary_rate_limited_until)
                # is a soft circuit-breaker hint, not correctness-critical — a
                # race there just costs an extra 429 retry in the same window,
                # never corrupts data.
                # Only enrich as many as the run could still embed — Phase 3
                # stops buffering at `embeds_used + len(pending) >= budget`, so
                # enriching every prepped job burned DeepSeek calls on jobs
                # about to be discarded (a profile refill fans out to hundreds
                # of aggregator raws; the shared embed budget is often already
                # low by the time this adapter is processed).
                _enrich_room = max(0, budget - embeds_used - len(pending))
                needs_enrichment = [
                    (job, existing, company_key) for job, existing, company_key in prepped
                    if llm_is_configured() and job.description
                ][:_enrich_room]
                # Keyed by id(job) (Python object identity), NOT job.job_id —
                # job_id is a dedup hash of (company, title, city), deliberately
                # designed so reposts/near-duplicates COLLIDE to the same value.
                # Two distinct postings in the same batch can share a job_id;
                # keying by that would silently cross-apply one job's enrichment
                # result to a different job. id() is unique for the lifetime of
                # these objects (all kept alive by `prepped` in this scope).
                enrichment_results: dict[int, dict | EnrichmentError] = {}
                if needs_enrichment:
                    enrich_workers = max(1, int(settings.enrich_workers))
                    with ThreadPoolExecutor(max_workers=enrich_workers) as pool:
                        future_to_job = {
                            pool.submit(
                                extract_enrichment, job.title, job.company, job.description
                            ): job
                            for job, _, _ in needs_enrichment
                        }
                        for enr_future in as_completed(future_to_job):
                            job = future_to_job[enr_future]
                            try:
                                enrichment_results[id(job)] = enr_future.result()
                            except EnrichmentError as exc:
                                enrichment_results[id(job)] = exc

                # Phase 3 (fast, sequential): apply enrichment results (or the
                # no-enrichment path), then everything that must stay ordered
                # (source-authority tiebreak, embed budget, batch-embed flush).
                for job, existing, company_key in prepped:
                    try:
                        result = enrichment_results.get(id(job))
                        if isinstance(result, EnrichmentError):
                            log.warning(
                                "enrichment_failed job_id=%s company=%s",
                                job.job_id, job.company,
                            )
                            job.enrichment_status = "failed"
                        elif result is not None:
                            enr = result
                            job.yoe_min = enr.get("yoe_min")
                            job.yoe_max = enr.get("yoe_max")
                            if job.visa_sponsorship != "no":
                                job.visa_sponsorship = enr.get(
                                    "visa_sponsorship", "not_mentioned"
                                )
                            job.skills = enr.get("skills", [])
                            job.seniority = enr.get("seniority", "unclear")
                            if job.security_clearance != "required":
                                job.security_clearance = enr.get(
                                    "security_clearance", "unclear"
                                )
                            job.citizenship_required = (
                                job.citizenship_required
                                or enr.get("citizenship_required", False)
                            )
                            # A curated adapter may have already stamped
                            # employer_type from config — that wins over the
                            # LLM's guess. Only fall back to the LLM when the
                            # adapter left it "unclear".
                            if job.employer_type == "unclear":
                                job.employer_type = enr.get(
                                    "employer_type", "unclear"
                                )
                            if not job.company_size_bucket:
                                # Prefer a size already estimated for this
                                # company earlier in the run; else the LLM's.
                                cached = (
                                    run_size_cache.get(company_key)
                                    if company_key else None
                                )
                                job.company_size_bucket = (
                                    cached or enr.get("company_size_bucket")
                                )
                            if company_key and job.company_size_bucket:
                                run_size_cache.setdefault(
                                    company_key, job.company_size_bucket
                                )
                            job.enrichment_status = "done"

                        # cap_exempt is always derived from the final
                        # employer_type (whether stamped by the adapter, reused,
                        # or inferred by the LLM) — single source of truth.
                        job.cap_exempt = derive_cap_exempt(job.employer_type)

                        # Known H-1B sponsor — public DoL filer-list lookup (free).
                        job.known_h1b_sponsor = is_known_h1b_sponsor(job.company)
                        job.known_everify = is_everify_employer(job.company)

                        # Recruiter/aggregator flag — cheap heuristic, set on
                        # every job regardless of LLM enrichment status.
                        job.is_recruiter_post = detect_recruiter_post(
                            job.company, job.source, job.description
                        )

                        # Record the upstream source/url for the dedup side table
                        # BEFORE the authority override below, so job_sources keeps
                        # every portal that listed this job.
                        ingest_source = job.source
                        ingest_url = job.url

                        # Source-authority tiebreak: if this job already exists from
                        # a more authoritative source (direct ATS/employer), keep
                        # that canonical apply link rather than overwriting it with a
                        # lower-authority aggregator URL.
                        if existing is not None and existing.url and (
                            _SOURCE_AUTHORITY.get(existing.source, _DEFAULT_AUTHORITY)
                            < _SOURCE_AUTHORITY.get(job.source, _DEFAULT_AUTHORITY)
                        ):
                            job.url = existing.url
                            job.source = existing.source

                        # Stop before buffering if this run already spent its
                        # embed budget — preserves the rest of the daily quota.
                        if embeds_used + len(pending) >= budget:
                            stop_reason = (
                                f"Embed budget ({budget}) reached — stopped to preserve "
                                f"the daily Gemini quota. Re-run later to continue."
                            )
                            break
                        pending.append((job, ingest_source, ingest_url))
                        if len(pending) >= _EMBED_BATCH_SIZE:
                            _flush_pending(pending)
                            if flush_failed_on_quota:
                                break
                    except Exception:
                        log.warning("ingest_item_failed", exc_info=True)
                        count_failed += 1
                if not flush_failed_on_quota:
                    _flush_pending(pending)
            except Exception:
                error_msg = traceback.format_exc()
                log.error(
                    "adapter_run_failed adapter=%s", adapter.name, exc_info=True
                )

            log.info(
                "adapter_done adapter=%s new=%s skipped(existing)=%s skipped(fuzzy_dup)=%s "
                "skipped(denylist)=%s failed=%s",
                adapter.name, count_ingested, count_skipped, count_skipped_fuzzy,
                count_skipped_denylist, count_failed,
            )
            relational_store.finish_run(
                run_id=run_log.id,
                count_ingested=count_ingested,
                count_failed=count_failed,
                count_seen=count_seen,
                count_filtered=count_filtered,
                count_skipped_fuzzy=count_skipped_fuzzy,
                count_skipped_denylist=count_skipped_denylist,
                error=error_msg or stop_reason,
            )
    # Job records changed → memoized verdicts are stale.
    scoring_cache.clear()

    # Keep the index a rolling recent window (freshness stays live, not frozen).
    prune_stale_jobs(weaviate_store)

    # Opt-in: refresh the local Weaviate backup after ingest (off by default).
    # The export is a pure $0 download (no embedding); data only changes on ingest.
    if settings.export_after_ingest:
        try:
            from jobscout.backup import export_index
            header = export_index(weaviate_store)
            log.info("post_ingest_backup_exported count=%s", header.get("count"))
        except Exception:
            log.warning("post_ingest_backup_failed", exc_info=True)


def _autofetch_and_clear(
    keywords: list[str],
    location: str | None,
    weaviate_store: WeaviateStore,
    relational_store: RelationalStore,
    key: str,
) -> None:
    """Background ingestion triggered by a sparse search; clears the in-flight flag."""
    try:
        _run_ingestion(keywords, location, 20, weaviate_store, relational_store)
    finally:
        _autofetch_inflight.discard(key)


def _profile_autofetch_and_clear(
    keywords: list[str],
    weaviate_store: WeaviateStore,
    relational_store: RelationalStore,
    profile: UserProfile,
    key: str,
    results_wanted: int = 50,
) -> None:
    """Run a profile-targeted refill and release its de-duplication key.

    This powers the For You self-refill path. It checks direct employer ATS
    sources, government boards, curated feeds, AND the keyword-search
    aggregators, and the conservative pre-enrichment profile gate limits
    wasted work. Every plausible candidate is retained for query-time scoring
    instead of requiring a perfect enrichment result.

    Aggregators were excluded here for a long time (direct-only), which also
    starved /api/companies/discover — it mines new Greenhouse/Lever/Ashby
    companies out of jobs already in the index, so a refill that never
    touches the high-volume aggregators never grows the curated company
    list either. Now that each aggregator issues one real per-keyword query
    instead of a joined AND-phrase (see adzuna.py), including them here is
    worth the extra run time.
    """
    try:
        _run_ingestion(
            keywords,
            None,
            results_wanted,
            weaviate_store,
            relational_store,
            profile,
            # Direct ATS + government boards + curated feeds (SimplifyJobs)
            # + keyword-search aggregators (Adzuna, Arbeitnow, Jobicy,
            # RemoteOK, Remotive, WorkingNomads, The Muse).
            PRIMARY_SOURCES | GOVERNMENT_SOURCES | CURATED_SOURCES | AGGREGATOR_SOURCES,
        )
        # Self-heal: retry rows stuck in pending/failed (e.g. a DeepSeek outage
        # during an earlier ingest) — bounded, and a no-op without an LLM key.
        # Unenriched rows are blocked from recommendations, so leaving them
        # broken starves the For You feed permanently.
        if llm_is_configured():
            try:
                _run_enrichment(weaviate_store, limit=50)
            except Exception:
                log.warning("refill_enrichment_sweep_failed", exc_info=True)
    finally:
        _autofetch_inflight.discard(key)


def _run_enrichment(weaviate_store: WeaviateStore, limit: int) -> None:
    """Enrich jobs whose status is ``pending`` or ``failed`` (bounded by *limit*).

    Lets enrichment be retried/decoupled from ingestion — e.g. to recover jobs
    that failed during a DeepSeek outage. Preserves a company-size value that was
    already set (e.g. from config) and only fills it from the LLM when empty.
    """
    if not llm_is_configured():
        log.warning("enrich_run skipped: selected LLM provider is not configured")
        return

    collection = weaviate_store._client.collections.get(COLLECTION_NAME)
    targets: list[Any] = []
    for obj in collection.iterator():
        p = dict(obj.properties)
        if p.get("enrichment_status") in ("pending", "failed"):
            targets.append(p)
            if len(targets) >= limit:
                break

    enriched = failed = 0
    for p in targets:
        job_id = p.get("job_id")
        description = p.get("description") or None
        if not job_id or not description:
            continue
        try:
            enr = extract_enrichment(p.get("title", ""), p.get("company") or None, description)
        except EnrichmentError:
            weaviate_store.update_fields(job_id, {"enrichment_status": "failed"})
            failed += 1
            continue

        # A curated adapter may have stamped employer_type at ingest; keep it
        # rather than overwriting with the LLM guess. cap_exempt is derived from
        # whichever employer_type wins.
        stored_employer_type = p.get("employer_type") or "unclear"
        eligibility = extract_work_authorization_evidence(description)
        deterministic_visa = eligibility["visa_sponsorship"] == "no"
        deterministic_clearance = eligibility["security_clearance"] == "required"
        employer_type = (
            stored_employer_type
            if stored_employer_type != "unclear"
            else enr.get("employer_type", "unclear")
        )
        fields: dict[str, Any] = {
            "yoe_min": enr.get("yoe_min"),
            "yoe_max": enr.get("yoe_max"),
            "visa_sponsorship": "no" if deterministic_visa else enr.get("visa_sponsorship", "not_mentioned"),
            "skills": enr.get("skills", []),
            "seniority": enr.get("seniority", "unclear"),
            "security_clearance": "required" if deterministic_clearance else enr.get("security_clearance", "unclear"),
            "citizenship_required": bool(eligibility["citizenship_required"] or enr.get("citizenship_required", False)),
            "eligibility_evidence": eligibility["evidence"],
            "employer_type": employer_type,
            "cap_exempt": derive_cap_exempt(employer_type),
            "is_recruiter_post": detect_recruiter_post(
                p.get("company") or None, p.get("source", ""), description
            ),
            "enrichment_status": "done",
        }
        # Only set company size from the LLM if not already known (config wins).
        if not (p.get("company_size_bucket") or "") and enr.get("company_size_bucket"):
            fields["company_size_bucket"] = enr["company_size_bucket"]
        weaviate_store.update_fields(job_id, fields)
        enriched += 1

    if enriched:
        scoring_cache.clear()  # enrichment changed job fields → verdicts are stale
    log.info("enrich_run complete enriched=%d failed=%d scanned=%d", enriched, failed, len(targets))


_REFRESH_ADAPTER: dict[str, Any] = {
    "greenhouse": lambda slugs: GreenhouseAdapter(companies=slugs),
    "lever": lambda slugs: LeverAdapter(companies=slugs),
    "ashby": lambda slugs: AshbyAdapter(companies=slugs),
    "workable": lambda accounts: WorkableAdapter(accounts=accounts),
    "rippling": lambda slugs: RipplingAdapter(companies=slugs, fetch_descriptions=True),
    "recruitee": lambda slugs: RecruiteeAdapter(companies=slugs),
    "smartrecruiters": lambda slugs: SmartRecruitersAdapter(
        companies=slugs, fetch_descriptions=True
    ),
    "breezy": lambda slugs: BreezyAdapter(companies=slugs),
    "teamtailor": lambda slugs: TeamtailorAdapter(companies=slugs),
    "personio": lambda slugs: PersonioAdapter(companies=slugs),
    "trakstar_hire": lambda slugs: TrakstarHireAdapter(companies=slugs),
    "polymer": lambda slugs: PolymerAdapter(companies=slugs),
    # Workday items are {tenant, region, site, name, type} dicts (cap-exempt
    # universities/AMCs); the others are {token, type}.
    "workday": lambda tenants: WorkdayAdapter(tenants=tenants, fetch_descriptions=True),
}


def _refresh_watchlist(
    weaviate_store: WeaviateStore,
    relational_store: RelationalStore,
    budget: int,
    keywords: list[str],
    companies_filter: list[str] | None = None,
) -> dict[str, Any]:
    """Re-check enabled companies and ingest only NEW jobs, capped by *budget* embeds.

    Skips any job already in Weaviate (dedup by job_id) so a refresh after the
    first pull is cheap; only previously-unseen jobs are enriched + embedded,
    each counting against the embedding budget (Gemini free tier = 1,000/day).

    *companies_filter*, when given, restricts the refresh to those companies
    only (matched case-insensitively against slug or display name) instead of
    every enabled company — a focused re-check of one or a few employers.
    """
    companies = [c for c in relational_store.enabled_companies() if c.ats in _REFRESH_ADAPTER]
    if companies_filter:
        wanted = {s.lower() for s in companies_filter}
        companies = [c for c in companies if c.slug.lower() in wanted or c.name.lower() in wanted]
    # Stalest-first: a budget-limited refresh (see the bounded drain in
    # _fetch_ats) can't reach every company, so order by how overdue each one
    # is — never-checked (last_checked=None) first, then oldest last_checked —
    # so coverage rotates across refreshes instead of the dict-order-first
    # companies always winning and the tail always starving.
    companies.sort(key=lambda c: (c.last_checked is not None, c.last_checked or datetime.min.replace(tzinfo=UTC)))
    # Group entries by ATS so each adapter is built once. Workday needs the full
    # tenant connection ({tenant, region, site, name, type}); slug ATS use {token, type}.
    by_ats: dict[str, list[dict]] = {}
    for c in companies:
        # Defence in depth: slug/region/site build an outbound host + path.
        # POST /api/companies validates them, but a value that reached the
        # registry another way (legacy row, a future endpoint, a manual DB
        # write, a bad sources.yaml entry) must not silently drive a request to
        # an attacker-influenced host/path. Guards BOTH branches: a non-workday
        # slug still becomes a URL path segment in its adapter.
        err = validate_company_network_safety(c)
        if err:
            log.warning("refresh_skip_unsafe_company ats=%s slug=%s: %s", c.ats, c.slug, err)
            continue
        if c.ats == "workday":
            by_ats.setdefault("workday", []).append({
                "tenant": c.slug, "region": c.region or "wd1", "site": c.site or "",
                "name": c.name, "type": c.employer_type,
            })
        else:
            by_ats.setdefault(c.ats, []).append({"token": c.slug, "type": c.employer_type})

    def _fetch_ats(ats: str, slugs: list[dict]) -> tuple[str, Any, list[dict], bool]:
        """Network phase only — each ATS type is its own set of domains, so
        fetching them concurrently costs nothing on the compliance side (same
        reasoning as WorkdayAdapter.search parallelizing across tenants). One
        CompliantHttpClient per worker thread; everything stateful
        (enrichment, embed budget, DB/Weaviate writes) stays on the main
        thread in the loop below, unchanged.

        Returns ``(ats, adapter, raws, partial)`` — ``partial`` is True when
        the drain stopped on a cap (budget / raw_cap / deadline) rather than
        the adapter running out, i.e. ``raws`` is NOT a complete board snapshot.
        """
        adapter = _REFRESH_ADAPTER[ats](slugs)
        client = CompliantHttpClient()
        # Never buffer more than this many raws from one ATS: the main-thread
        # Phase-1 loop walks every raw returned (get_by_id + bookkeeping per
        # raw), so an unbounded fetch here becomes an unbounded main-thread
        # pass. 4x budget is generous headroom for the dedup/skip/US-filter
        # attrition between "raw fetched" and "embed spent"; the 200 floor
        # keeps a tiny budget from starving a normal-size board.
        raw_cap = max(budget * 4, 200)
        deadline = time.monotonic() + _FETCH_ATS_DEADLINE_S
        partial = False
        try:
            raws: list[dict] = []
            for raw in adapter.search(
                keywords=keywords, location=None, results_wanted=10_000,
                since=None, http=client,
            ):
                raws.append(raw)
                # Bounded drain, three independent caps — any hit means `raws`
                # is a PARTIAL board view (partial=True):
                # 1. `embeds_used >= budget` — the run spent its embed budget;
                #    further pulls produce nothing embeddable. `embeds_used`
                #    climbs on the main thread as OTHER ATS futures finish and
                #    get processed, so a worker that started while budget was
                #    available still observes the exhaustion here. Reading the
                #    int is a plain LOAD_DEREF (atomic in CPython) — a stop-hint,
                #    no lock. Doesn't fire when this is the only/first ATS
                #    (embeds_used stays 0 during its fetch), which is what (2) is for.
                # 2. `len(raws) >= raw_cap` — a hard count bound so a huge board
                #    plus a tiny budget can't make the Phase-1 walk run for
                #    minutes on data that won't be embedded this run.
                # 3. a wall-clock deadline — (1) and (2) both fail to bound a
                #    board that's large in COUNT and slow per request (per-domain
                #    pacing), which could otherwise fetch silently for many
                #    minutes inside one pool worker.
                if embeds_used >= budget or len(raws) >= raw_cap or time.monotonic() > deadline:
                    partial = True
                    if time.monotonic() > deadline:
                        deadline_hit_ats.add(ats)
                        log.warning(
                            "refresh_fetch_deadline ats=%s raws=%s after=%ss",
                            ats, len(raws), _FETCH_ATS_DEADLINE_S,
                        )
                    break
            return ats, adapter, raws, partial
        finally:
            client.close()

    embeds_used = new_jobs = 0
    closed_jobs = 0
    skipped_fuzzy = 0  # cross-source repost, different job_id (Round 9)
    skipped_denylist = 0  # obviously-unrelated occupation (Round 9)
    refreshed: set[str] = set()
    stopped_early = False
    # Round 9 S2-T1 council instrument: does the wall-clock deadline ever cut a
    # fetch short WHILE embed budget is still unspent? That's the specific
    # pattern that would justify overlapping enrich+embed across sources
    # (Sprint 2's proposed fix) — without it, this fixed-daily-quota, single-
    # user tool has no evidence the serialized pipeline actually costs
    # anything. Council verdict: measure before touching the riskiest file a
    # 4th time. See `watchlist_refresh_complete`'s `deadline_while_budget_left`.
    deadline_hit_ats: set[str] = set()

    def _flush_pending_embeds(pending: list[Job]) -> bool:
        """Batch-embed + upsert buffered jobs via the shared
        :func:`_embed_and_upsert` ladder.

        Returns True on success (batch or per-job fallback) — ``pending`` is
        emptied. Returns False only when the run should stop (quota / dimension
        contract / per-job fallback aborted). The caller sets ``stopped_early``
        on False and does not re-flush. A single dropped job is NOT a stop.
        """
        nonlocal embeds_used, new_jobs
        if not pending:
            return True
        try:
            n_ing, _n_fail, reason = _embed_and_upsert(
                list(pending),
                source_url_of=lambda job: (job.source, job.url),
                log_prefix="refresh",
                weaviate_store=weaviate_store,
                relational_store=relational_store,
            )
            embeds_used += n_ing
            new_jobs += n_ing
        finally:
            # ALWAYS clear — see the _flush_pending sibling's comment.
            pending.clear()
        return reason is None

    # ATS types fetch in parallel (each is unrelated domains — no compliance
    # reason to serialize them). Within a type, `_fetch_ats` drains its lazy
    # generator but stops the instant `embeds_used >= budget` (bounded
    # overshoot: one company's page), so a budget-limited refresh no longer
    # pays a full multi-minute fetch pass it can't use. Companies were sorted
    # stalest-first above, so whichever ATS type's companies are the most
    # overdue gets fetched before the budget runs out — coverage rotates
    # across refreshes instead of always serving the same companies.
    fetch_workers = max(1, min(len(by_ats), settings.ingest_fetch_workers))
    run_status = "ok"
    try:
        with ThreadPoolExecutor(max_workers=fetch_workers) as pool:
            futures = [pool.submit(_fetch_ats, ats, slugs) for ats, slugs in by_ats.items()]
            for future in as_completed(futures):
                ats, adapter, raws, partial_fetch = future.result()
                if stopped_early:
                    continue
                per_company: dict[str, int] = {}
                seen_by_board: dict[str, set[str]] = {}
                pending: list[Job] = []
                quota_hit = False

                # Phase 1 (fast, sequential): build jobs, apply cheap pre-filters
                # (board tracking, re-listed-job revival, already-indexed skip,
                # US-only). No LLM calls yet.
                prepped: list[Job] = []
                for raw in raws:
                    slug = str(raw.get("company") or "")
                    per_company[slug] = per_company.get(slug, 0) + 1

                    # Budget only gates the EXPENSIVE path (enrichment + embed of
                    # a NEW job). The cheap embed-free lifecycle bookkeeping
                    # below — marking a board job still seen, reviving a
                    # re-listed job — keeps running past budget (bounded by the
                    # `raw_cap` fetch limit in `_fetch_ats`): the old hard
                    # `break` here skipped it, which made a budget-limited
                    # refresh under-report still-open jobs. Closure detection
                    # for THIS run is skipped anyway once `stopped_early` is set,
                    # so the immediate value past-budget is the re-list revival;
                    # the mark-seen writes matter for a later unbudgeted run.
                    over_budget = embeds_used + len(pending) + len(prepped) >= budget
                    if over_budget:
                        stopped_early = True

                    job = raw_to_job(raw, source=ats)
                    board_slug = str(raw.get("_board_slug") or "")
                    if ats == "greenhouse" and board_slug:
                        seen_by_board.setdefault(board_slug, set()).add(job.job_id)
                        relational_store.mark_board_job_seen(ats, board_slug, job.job_id)
                        job.last_seen_at = datetime.now(UTC)

                    existing = weaviate_store.get_by_id(job.job_id)
                    if existing is not None:
                        # A re-listed job is immediately visible again. This keeps
                        # lifecycle state honest without re-embedding its vector.
                        if existing.is_active is False:
                            weaviate_store.update_fields(job.job_id, {
                                "is_active": True,
                                "closed_at": None,
                                "last_seen_at": datetime.now(UTC).isoformat(),
                            })
                        continue  # already have it — no embed spent
                    if over_budget:
                        continue  # new job, but no budget to enrich/embed it — skip only the expensive path
                    # Cheap, in-memory checks first; the fuzzy-dup check below
                    # hits Weaviate, so it runs last (matches _run_ingestion's
                    # ordering — a non-US or denylisted job shouldn't pay that
                    # round trip).
                    if not is_us_job(job.country, job.location_raw, job.remote_mode, title=job.title):
                        continue
                    if _OBVIOUS_UNRELATED_TITLES.search(job.title or ""):
                        skipped_denylist += 1
                        continue
                    if _is_fuzzy_duplicate(job, weaviate_store):
                        # Same posting, different job_id hash (title/company
                        # phrased differently by this source) — don't spend
                        # an embed re-indexing what's already searchable.
                        skipped_fuzzy += 1
                        continue
                    _apply_deterministic_eligibility(job)
                    prepped.append(job)

                # Phase 2 (slow, PARALLEL): LLM enrichment — see the identical
                # rationale in _run_ingestion above. Keyed by id(job), not
                # job.job_id, for the same dedup-hash-collision reason.
                enrichment_results: dict[int, dict | EnrichmentError] = {}
                if llm_is_configured() and prepped:
                    enrich_workers = max(1, int(settings.enrich_workers))
                    with ThreadPoolExecutor(max_workers=enrich_workers) as pool:
                        future_to_job = {
                            pool.submit(
                                extract_enrichment, job.title, job.company, job.description
                            ): job
                            for job in prepped
                        }
                        for enr_future in as_completed(future_to_job):
                            job = future_to_job[enr_future]
                            try:
                                enrichment_results[id(job)] = enr_future.result()
                            except EnrichmentError as exc:
                                enrichment_results[id(job)] = exc

                # Phase 3 (fast, sequential): apply results, buffer, flush.
                for job in prepped:
                    result = enrichment_results.get(id(job))
                    if isinstance(result, EnrichmentError):
                        job.enrichment_status = "failed"
                    elif result is not None:
                        enr = result
                        job.yoe_min = enr.get("yoe_min")
                        job.yoe_max = enr.get("yoe_max")
                        if job.visa_sponsorship != "no":
                            job.visa_sponsorship = enr.get("visa_sponsorship", "not_mentioned")
                        job.skills = enr.get("skills", [])
                        job.seniority = enr.get("seniority", "unclear")
                        if job.security_clearance != "required":
                            job.security_clearance = enr.get("security_clearance", "unclear")
                        job.citizenship_required = job.citizenship_required or enr.get("citizenship_required", False)
                        if job.employer_type == "unclear":
                            job.employer_type = enr.get("employer_type", "unclear")
                        job.enrichment_status = "done"
                    job.cap_exempt = derive_cap_exempt(job.employer_type)
                    job.known_h1b_sponsor = is_known_h1b_sponsor(job.company)
                    job.known_everify = is_everify_employer(job.company)
                    job.is_recruiter_post = detect_recruiter_post(
                        job.company, job.source, job.description
                    )
                    pending.append(job)
                    if len(pending) >= _EMBED_BATCH_SIZE and not _flush_pending_embeds(pending):
                        stopped_early = True
                        quota_hit = True
                        break
                if not quota_hit and not _flush_pending_embeds(pending):
                    stopped_early = True
                full_fetch = not partial_fetch and not stopped_early
                for slug, n in per_company.items():
                    norm = slug.lower()
                    refreshed.add(norm)  # observability: companies we pulled from
                    # Only bump open_roles + last_checked when this ATS's fetch
                    # was COMPLETE. On a partial fetch (budget / raw_cap /
                    # deadline cap hit) `raws` covers just the front of the
                    # board, so `per_company` counts are undercounts and
                    # marking the tail companies "checked now" would make
                    # stalest-first DEPRIORITISE them next run — the exact
                    # starvation the ordering exists to prevent.
                    if full_fetch:
                        relational_store.touch_company(ats, norm, n)
                # Closure detection is intentionally limited to a full Greenhouse
                # board snapshot. Other adapters paginate differently and will be
                # added only after they expose the same completion guarantee.
                if ats == "greenhouse" and not keywords and not stopped_early:
                    for board_slug in getattr(adapter, "completed_boards", set()):
                        missing = relational_store.close_missing_board_jobs(
                            ats, board_slug, seen_by_board.get(board_slug, set())
                        )
                        for job_id in missing:
                            if not relational_store.job_has_active_board_presence(job_id):
                                try:
                                    weaviate_store.update_fields(job_id, {
                                        "is_active": False,
                                        "closed_at": datetime.now(UTC).isoformat(),
                                    })
                                except Exception:
                                    # The vector object might have been explicitly
                                    # purged since its checkpoint; DuckDB still has
                                    # the correct closure state, so do not fail a
                                    # whole board refresh over that stale object.
                                    log.warning("watchlist_close_update_failed job_id=%s", job_id, exc_info=True)
                                else:
                                    closed_jobs += 1
    except Exception:
        # Record that the run crashed BEFORE the finally emits the completion
        # line — otherwise `watchlist_refresh_complete` prints status-quo
        # counts and looks like a small successful refresh, and only an
        # out-of-band traceback (which has no RunLog for the refresh path)
        # tells the real story. The exception still propagates.
        run_status = "failed"
        raise
    finally:
        # ALWAYS emit the completion signal + clear the stale-verdict cache,
        # even if a fetch future raised — a refresh that dies mid-loop with no
        # log line and no cache clear is the exact silent-failure class this
        # project already hit once.
        scoring_cache.clear()
        # Round 9 S2-T1 council instrument: this is the one number that decides
        # whether Sprint 2 (overlapping enrich+embed across sources) is worth
        # building at all. If `deadline_while_budget_left` is ever True, the
        # wall-clock deadline cut a fetch short while embed quota sat unspent —
        # real evidence for Sprint 2. If it's never True across real usage,
        # this fixed-budget single-user pipeline has no overlap problem to fix.
        deadline_while_budget_left = bool(deadline_hit_ats) and embeds_used < budget
        log.info(
            "watchlist_refresh_complete status=%s companies_refreshed=%s/%s new_jobs=%s "
            "embeds_used=%s budget=%s stopped_early=%s closed_jobs=%s skipped_fuzzy_dup=%s "
            "skipped_denylist=%s deadline_while_budget_left=%s deadline_hit_ats=%s",
            run_status, len(refreshed), len(companies), new_jobs, embeds_used, budget,
            stopped_early, closed_jobs, skipped_fuzzy, skipped_denylist,
            deadline_while_budget_left, sorted(deadline_hit_ats),
        )

    # Best-effort self-heal of stuck enrichment — not in the finally above:
    # it's a nice-to-have, and skipping it on a crashed refresh is fine.
    if llm_is_configured():
        try:
            _run_enrichment(weaviate_store, limit=50)
        except Exception:
            log.warning("watchlist_enrichment_sweep_failed", exc_info=True)

    return {
        "companies_refreshed": len(refreshed),
        "companies_total": len(companies),
        "new_jobs": new_jobs,
        "embeds_used": embeds_used,
        "budget": budget,
        "stopped_early": stopped_early,
        "closed_jobs": closed_jobs,
    }
