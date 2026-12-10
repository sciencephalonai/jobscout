"""Weaviate hybrid query builder and search executor.

This module is the single place where filter parameters (date range, YoE,
visa, remote mode, source) are translated into Weaviate ``Filter`` objects
and a hybrid (BM25 + vector) query is assembled and executed.
"""

from __future__ import annotations

import datetime as dt
import enum
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from weaviate.classes.query import Filter, MetadataQuery

from jobscout.embed import embed_query
from jobscout.models import GHOST_STALE_DAYS, Job, JobsResponse
from jobscout.source_intelligence import CURATED_SOURCES, GOVERNMENT_SOURCES, PRIMARY_SOURCES
from jobscout.store import COLLECTION_NAME, WeaviateStore, _props_to_job

log = logging.getLogger(__name__)

# Must match `QUERY_MAXIMUM_RESULTS` in docker-compose.yml — Weaviate's hard
# server-side cap on any single query's result count. A single
# fetch_objects()/hybrid() call above this raises a hard `WeaviateQueryError`
# (confirmed by reproducing it directly), not a soft/tunable limit. Cursor-
# based pagination (collection.iterator()/`after`) has no such cap but
# Weaviate's own API forbids combining `after` with `filters` ("where cannot
# be set with after and limit parameters", confirmed directly) — so it can't
# replace this for a filtered query, only for an unfiltered full scan. See
# its use in execute_search's no-query branch.
_WEAVIATE_MAX_RESULTS = 100_000

# ---------------------------------------------------------------------------
# Date preset → timedelta mapping
# ---------------------------------------------------------------------------

DATE_PRESETS: dict[str, dt.timedelta] = {
    "6h": dt.timedelta(hours=6),
    "12h": dt.timedelta(hours=12),
    "18h": dt.timedelta(hours=18),
    "24h": dt.timedelta(hours=24),
    "7d": dt.timedelta(days=7),
    "14d": dt.timedelta(days=14),
    "21d": dt.timedelta(days=21),
    "1m": dt.timedelta(days=30),
}

# Default freshness ladder for generic browsing: keep the feed tightly focused
# on newly posted roles.
PROGRESSIVE_LADDER: list[str] = ["6h", "12h", "18h", "24h"]

# Personalized recommendations optimize for qualified matches before recency.
# A sparse day must not produce an empty feed when a still-active, profile-fit
# role exists in the index. The API stops as soon as it has enough qualified
# matches, so fresh roles still win without allowing unrelated filler.
# Three rungs, not five: entry-level supply is scarce, so the 6h/14d rungs
# almost never fill the target and each rung re-scores a full candidate window
# (~20s apiece against the live profile).
RECOMMENDATION_LADDER: list[str] = ["24h", "7d", "1m"]


# ---------------------------------------------------------------------------
# Filter builder
# ---------------------------------------------------------------------------

def build_filters(
    remote: list[str] | None = None,
    visa: list[str] | None = None,
    source: list[str] | None = None,
    company: list[str] | None = None,
    company_size: list[str] | None = None,
    exp: list[str] | None = None,
    employer_type: list[str] | None = None,
    cap_exempt: list[str] | None = None,
    security_clearance: list[str] | None = None,
    category: list[str] | None = None,
    employment_type: list[str] | None = None,
    exclude_citizenship_required: bool = False,
    exclude_recruiter: bool = False,
    exclude_no_sponsorship: bool = False,
    exclude_ghost: bool = False,
    true_entry_only: bool = False,
    new_grad_only: bool = False,
    h1b_sponsor: bool = False,
    everify: bool = False,
    direct_sources_only: bool = False,
    date_range: str | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    ingested_after: dt.datetime | None = None,
    include_active: bool = False,
) -> Any | None:
    """Compose Weaviate ``Filter`` objects from search parameters.

    Each parameter is optional.  When multiple filters are provided they are
    combined with logical AND.  Returns ``None`` if no filters are specified
    (Weaviate treats ``None`` as "no filter").

    Args:
        remote:     One of ``remote|onsite|hybrid|unknown`` or ``None``.
        yoe_max:    Upper bound on ``yoe_min`` stored in the job
                    (show jobs that require *at most* this many years).
        yoe_min:    Lower bound on ``yoe_max`` stored in the job
                    (show jobs that are relevant for candidates with at least
                    this many years).
        visa:       One of ``yes|no|unclear|not_mentioned``.
        date_range: Preset key from ``DATE_PRESETS`` (e.g. ``"7d"``).
        date_from:  Start of a custom date range (inclusive).
        date_to:    End of a custom date range (inclusive).
        source:     Adapter name (e.g. ``"adzuna"``).
        company:    Employer display name, exact per job.company (e.g. ``"Citi"``) —
                    the same values the ``company`` facet/dropdown surfaces. Powers
                    "view only this company's jobs" from the Companies tab, but is a
                    plain job filter so it composes with every other filter and is
                    just as usable from For You / Discover / any other view that
                    hits this same search path.

    Returns:
        A Weaviate ``Filter`` (possibly a compound AND) or ``None``.
    """
    clauses: list[Any] = []

    def _or(parts: list[Any]) -> Any | None:
        """OR a list of Filter clauses (None if empty)."""
        parts = [p for p in parts if p is not None]
        if not parts:
            return None
        combined = parts[0]
        for p in parts[1:]:
            combined = combined | p
        return combined

    def _any_equal(prop: str, values: list[str] | None) -> Any | None:
        """Match a property against ANY of the given values (multi-select OR)."""
        return _or([Filter.by_property(prop).equal(v) for v in (values or []) if v])

    if include_active:
        # Only a completed direct-ATS snapshot explicitly writes ``False``. The
        # existing collection contains legacy NULLs, but Weaviate's ``is_none``
        # filter does not reliably include them when combined with an OR. A
        # negative check is both simpler and preserves every record except one
        # proven closed by lifecycle tracking.
        clauses.append(Filter.by_property("is_active").not_equal(False))

    # Categorical multi-select filters: OR within each, AND across them.
    for prop, vals in (
        ("remote_mode", remote),
        ("visa_sponsorship", visa),
        ("source", source),
        ("company", company),
        ("company_size_bucket", company_size),
        ("employer_type", employer_type),
        ("security_clearance", security_clearance),
        ("category", category),
        ("employment_type", employment_type),
    ):
        f = _any_equal(prop, vals)
        if f is not None:
            clauses.append(f)

    # Boolean exclusion filters (hard cuts).
    if exclude_citizenship_required:
        clauses.append(Filter.by_property("citizenship_required").equal(False))
    if exclude_recruiter:
        clauses.append(Filter.by_property("is_recruiter_post").equal(False))
    # Use the same source classification that deduplication and the API expose.
    # This is more dependable than a recruiter heuristic when the candidate only
    # wants a primary application URL.
    if direct_sources_only:
        direct = _any_equal(
            "source", sorted(PRIMARY_SOURCES | GOVERNMENT_SOURCES | CURATED_SOURCES)
        )
        if direct is not None:
            clauses.append(direct)
    # "Hide no-sponsorship": drop explicit refusals AND citizenship-required roles,
    # but KEEP the ~96% that say nothing (visa_sponsorship == "not_mentioned").
    if exclude_no_sponsorship:
        # "no" is a Weaviate stopword, so .not_equal("no") errors with
        # "only stopwords provided". Express the same intent positively over the
        # non-refusal enum values (keep yes/unclear/not_mentioned, drop "no").
        keep_visa = _or([
            Filter.by_property("visa_sponsorship").equal(v)
            for v in ("yes", "unclear", "not_mentioned")
        ])
        if keep_visa is not None:
            clauses.append(keep_visa)
        clauses.append(Filter.by_property("citizenship_required").equal(False))
    # "Hide likely-stale" (ghost jobs): drop postings older than GHOST_STALE_DAYS that
    # are still listed. Uses the stored posted_date so it paginates correctly. The
    # nuanced per-job badge (ghost_risk) additionally folds in recruiter/estimated-date.
    if exclude_ghost:
        cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=GHOST_STALE_DAYS)
        clauses.append(Filter.by_property("posted_date").greater_or_equal(cutoff))
    # "True entry-level": restrict to high-confidence entry roles. yoe_max is almost
    # always unenriched, so key off yoe_min (≤2 = entry), plus junior/intern when YoE is
    # unknown, plus explicit new-grad programs. Excludes senior roles and the loose
    # "unclear"-seniority bucket that the Experience→Entry band lets through.
    if true_entry_only:
        yoe = Filter.by_property("yoe_min")
        sen = Filter.by_property("seniority")
        # Exclude explicitly senior-and-up roles even when they list a low yoe_min
        # (e.g. a "Staff ML Engineer" asking for "2+ years" is not entry-level).
        not_senior = (
            sen.not_equal("senior") & sen.not_equal("staff") & sen.not_equal("principal")
            & sen.not_equal("lead") & sen.not_equal("manager") & sen.not_equal("director")
            & sen.not_equal("vp") & sen.not_equal("c_level")
        )
        entry_yoe = _or([
            yoe.less_or_equal(2),
            yoe.is_none(True) & (sen.equal("intern") | sen.equal("junior")),
        ])
        # New-grad programs are entry-level by definition → always kept; otherwise an
        # entry YoE signal AND not a senior-leveled title.
        keep = _or([
            Filter.by_property("new_grad_program").equal(True),
            (entry_yoe & not_senior) if entry_yoe is not None else None,
        ])
        if keep is not None:
            clauses.append(keep)
    # "New-grad programs only": explicit new-grad/university/early-career/rotational roles.
    if new_grad_only:
        clauses.append(Filter.by_property("new_grad_program").equal(True))
    # Positive sponsorship signals are OR'd together (additive), then AND'd with the
    # rest. cap-exempt (university/nonprofit), proven H-1B filer, and E-Verify
    # employer rarely overlap, so AND-ing them would empty the list — a user enabling
    # several wants the UNION of "any positive work-authorization signal".
    positive = _or([
        _any_equal("cap_exempt", cap_exempt),
        Filter.by_property("known_h1b_sponsor").equal(True) if h1b_sponsor else None,
        Filter.by_property("known_everify").equal(True) if everify else None,
    ])
    if positive is not None:
        clauses.append(positive)

    # "New since last visit" — only jobs ingested after a cutoff (saved-search alerts).
    if ingested_after is not None:
        clauses.append(Filter.by_property("ingested_at").greater_than(ingested_after))

    # Experience bands (multi-select), matched against the role's required
    # years (yoe_min). Selected bands are OR'd together.
    # When yoe_min is null (unenriched job), fall back to the seniority field
    # so that Senior/Lead/Manager titles don't bleed into entry-level results.
    if exp:
        yoe = Filter.by_property("yoe_min")

        def _seniority_in(*vals: str) -> Any:
            f = Filter.by_property("seniority").equal(vals[0])
            for v in vals[1:]:
                f = f | Filter.by_property("seniority").equal(v)
            return f

        band_filters = {
            "entry": yoe.less_or_equal(2) | (
                yoe.is_none(True) & _seniority_in("intern", "junior", "unclear")
            ),
            "mid": (yoe.greater_or_equal(3) & yoe.less_or_equal(5)) | (
                yoe.is_none(True) & _seniority_in("mid")
            ),
            "senior": (yoe.greater_or_equal(6) & yoe.less_or_equal(10)) | (
                yoe.is_none(True) & _seniority_in("senior", "staff")
            ),
            "lead": yoe.greater_or_equal(11) | (
                yoe.is_none(True) & _seniority_in("lead", "principal", "manager", "director", "vp", "c_level")
            ),
        }
        bands = _or([band_filters[b] for b in exp if b in band_filters])
        if bands is not None:
            clauses.append(bands)

    # Date filters — preset takes priority over explicit from/to
    if date_range and date_range in DATE_PRESETS:
        cutoff = dt.datetime.now(dt.UTC) - DATE_PRESETS[date_range]
        clauses.append(Filter.by_property("posted_date").greater_than(cutoff))
    else:
        if date_from is not None:
            from_dt = dt.datetime(
                date_from.year, date_from.month, date_from.day, tzinfo=dt.UTC
            )
            clauses.append(
                Filter.by_property("posted_date").greater_or_equal(from_dt)
            )
        if date_to is not None:
            # Include the full day: advance to start of the *next* day
            to_dt = dt.datetime(
                date_to.year, date_to.month, date_to.day, tzinfo=dt.UTC
            ) + dt.timedelta(days=1)
            clauses.append(Filter.by_property("posted_date").less_than(to_dt))

    if not clauses:
        return None

    combined: Any = clauses[0]
    for clause in clauses[1:]:
        combined = combined & clause
    return combined


# ---------------------------------------------------------------------------
# Facet aggregation
# ---------------------------------------------------------------------------

_FACET_PROPS = (
    "visa_sponsorship", "remote_mode", "source", "company_size_bucket",
    "employer_type", "cap_exempt", "security_clearance", "category",
)


def _fetch_one_facet(
    collection: Any, prop: str, filters: Any | None,
) -> tuple[str, dict[str, int]]:
    """One aggregate round-trip for a single facet property. Split out so
    `_fetch_facets` can run all 8 concurrently (each is I/O-bound network
    time, not CPU) instead of paying 8 sequential round-trips."""
    try:
        result = collection.aggregate.over_all(
            filters=filters, group_by=prop, total_count=True,
        )
        return prop, {
            str(group.grouped_by.value): group.total_count or 0
            for group in (result.groups or [])
            if group.grouped_by is not None
        }
    except Exception:
        # Aggregation is best-effort; do not fail the whole request
        return prop, {}


def _fetch_facets(
    store: WeaviateStore,
    filters: Any | None,
) -> dict[str, dict[str, int]]:
    """Run aggregate queries to produce facet counts for the UI.

    Returns a dict with keys ``visa_sponsorship``, ``remote_mode``, ``source``,
    each mapping to ``{value: count}``.

    Weaviate's ``aggregate.over_all`` with ``group_by`` returns one bucket per
    distinct property value within the current filter set.

    Round 10 UX-latency fix: this used to run its 8 aggregate calls
    sequentially — one Weaviate round-trip per facet property, one after
    another. That was the single dominant cost on every `/api/jobs`
    request regardless of corpus size (confirmed via a codebase latency
    audit): 8 network round-trips, paid on every filter click. Threaded
    (I/O-bound, not CPU-bound — the GIL isn't the bottleneck here, network
    latency is) so all 8 fire concurrently; wall-clock cost is now ~1 round
    trip's worth instead of ~8.
    """
    collection = store._client.collections.get(COLLECTION_NAME)
    with ThreadPoolExecutor(max_workers=len(_FACET_PROPS)) as pool:
        results = pool.map(
            lambda prop: _fetch_one_facet(collection, prop, filters), _FACET_PROPS,
        )
        return dict(results)


# ---------------------------------------------------------------------------
# Chunked no-query light-fetch (Option C — built, NOT yet wired into
# execute_search; see the docstring below and _WEAVIATE_MAX_RESULTS above)
# ---------------------------------------------------------------------------
#
# Not called from anywhere in this module yet. execute_search's no-query
# branch still does the single fetch_objects(limit=_WEAVIATE_MAX_RESULTS)
# call, unchanged, live, tested. This function is the long-term replacement
# for that call once validated. Wiring it in is NOT the one-line swap an
# earlier version of this comment claimed (caught in multi-lens review):
# execute_search's no-query branch reads `light.objects` off a single
# fetch_objects response (this returns a plain merged list instead),
# doesn't have `retention_days` in scope (settings isn't imported in this
# module at all yet), and drops the `total`-based limit sizing that branch
# currently does. Real wiring is a small diff, not a one-liner — until then
# both code paths exist; only the old one runs.
#
# Retention purges postings older than settings.retention_days (60), so the
# WHOLE corpus always lives inside a fixed window — chunking by day keeps
# each chunk's row count at roughly corpus_size / 60 regardless of how big
# the corpus grows, so no single chunk approaches _WEAVIATE_MAX_RESULTS even
# as the corpus scales past what a single fetch_objects call could ever
# return. That's the property Option A (a bigger hardcoded cap) doesn't
# have: A needs raising again at some future corpus size; this doesn't.
#
# Cost, MEASURED directly against the live corpus (~2,400 jobs), not just
# reasoned about: a single fetch_objects(limit=100_000) took 0.715s; three
# back-to-back _light_fetch_chunked runs took 0.356s/0.448s/0.335s — this
# function was FASTER, not slower, contradicting an earlier (theoretical,
# never-measured) claim here that more round-trips must mean added latency.
# Weaviate runs on localhost via docker-compose, so per-round-trip network
# cost is near-zero, and many small concurrent queries apparently beat one
# large-limit scan in Weaviate's own query planner. This may not hold on a
# remote/higher-latency Weaviate deployment — remeasure in that case rather
# than trusting either number blindly.

_CHUNK_FETCH_WORKERS = 16  # bounded so a huge date span can't open too many threads at once

# Per-window `limit` — deliberately its OWN small constant, NOT
# _WEAVIATE_MAX_RESULTS. Confirmed directly: Weaviate validates the
# REQUESTED limit value against its server cap regardless of how many rows
# would actually match — a one-day window that would only ever return ~a
# few hundred rows still gets rejected if it *asks* for 100_000. Tying this
# to the whole-corpus ceiling would silently reintroduce the exact bug this
# function exists to avoid the moment that ceiling needs raising again.
# 5_000/day is generous headroom over any realistic volume for a curated,
# few-hundred-company personal job board — raise only if a single day's
# postings genuinely approach it (unlikely at any scale this tool targets).
_CHUNK_WINDOW_LIMIT = 5_000


def _light_fetch_chunked(
    collection: Any,
    filters: Any | None,
    retention_days: int,
) -> list[Any]:
    """Fetch every object matching *filters* across day-bounded windows,
    run concurrently, merged into one list — the no-cap replacement for a
    single ``fetch_objects(limit=_WEAVIATE_MAX_RESULTS)`` call.

    Returns raw Weaviate objects (job_id/posted_date/salary_max properties
    only — same light shape the caller already hydrates from), NOT yet
    deduplicated across chunk boundaries (day windows are exclusive on one
    side so a real object can only ever land in one window) and NOT sorted
    (the caller already sorts the combined list, same as today).

    A job with a null/missing ``posted_date`` can't be placed in any day
    window — it gets its own separate no-date bucket query so it isn't
    silently dropped.

    Retention purging happens at ingest-end, not continuously (see
    ``retention_days``'s own docstring in config.py), so a job whose
    ``posted_date`` predates the retention window can genuinely still be
    sitting in the index between ingest runs — confirmed directly against
    the real corpus (326 such stragglers found in one check, not a rare
    edge case). Those get their own catch-all "older than the oldest
    window" bucket for the same reason the no-date bucket exists: silently
    dropping real jobs is worse than one extra query.
    """
    now = dt.datetime.now(dt.UTC)
    oldest = now - dt.timedelta(days=retention_days)
    # Day boundaries as [start, end) pairs covering the retention window,
    # oldest first. Flooring `oldest` down to midnight always adds one
    # boundary day (verified directly, not time-of-day dependent), so
    # retention_days=60 -> 61 windows; each currently averages
    # corpus_size/61 rows, far under the cap even at 10x today's corpus.
    windows: list[tuple[dt.datetime, dt.datetime]] = []
    day_start = dt.datetime(oldest.year, oldest.month, oldest.day, tzinfo=dt.UTC)
    end_of_today = dt.datetime(now.year, now.month, now.day, tzinfo=dt.UTC) + dt.timedelta(days=1)
    while day_start < end_of_today:
        windows.append((day_start, day_start + dt.timedelta(days=1)))
        day_start += dt.timedelta(days=1)

    class _Bucket(enum.Enum):
        """Real sentinels instead of bare strings (multi-lens review,
        updates/upgrades lens): a plain `str` union with a date-tuple lets
        any typo'd string fall through to the `else` branch below and get
        `window[0]`/`window[1]`-indexed as if it were a tuple — wrong,
        non-crashing filter, silently wrong data. An enum member can never
        satisfy the `isinstance(window, tuple)` check by accident, so a
        mismatched case is a bug caught at the `else` branch's own indexing
        error, not a silent wrong filter."""

        NO_DATE = enum.auto()
        STALE = enum.auto()

    Window = tuple[dt.datetime, dt.datetime] | _Bucket

    def _fetch_window(window: Window) -> list[Any]:
        if window is _Bucket.NO_DATE:
            date_clause = Filter.by_property("posted_date").is_none(True)
        elif window is _Bucket.STALE:
            date_clause = Filter.by_property("posted_date").less_than(day_start_for_windows)
        else:
            date_clause = (
                Filter.by_property("posted_date").greater_or_equal(window[0])
                & Filter.by_property("posted_date").less_than(window[1])
            )
        combined_filter = date_clause if filters is None else (filters & date_clause)
        try:
            result = collection.query.fetch_objects(
                filters=combined_filter,
                limit=_CHUNK_WINDOW_LIMIT,
                return_properties=["job_id", "posted_date", "salary_max"],
            )
        except Exception:
            # Multi-lens review (bug-hunt + fixes-needed + QA lenses, all
            # independently): matches _fetch_one_facet's best-effort
            # pattern just above in this file — one window's transient
            # failure (network blip, Weaviate timeout) must not crash all
            # ~retention_days+3 concurrent calls and lose every OTHER
            # window's real results. Logged loud (not silent) so a repeated
            # failure is visible in practice, not just theoretically safe.
            log.warning("chunked_fetch_window_failed window=%r", window, exc_info=True)
            return []
        return list(result.objects)

    day_start_for_windows = windows[0][0]  # the oldest window's start, for the stale-bucket cutoff
    tasks: list[Window] = [*windows, _Bucket.NO_DATE, _Bucket.STALE]
    with ThreadPoolExecutor(max_workers=min(_CHUNK_FETCH_WORKERS, len(tasks))) as pool:
        results = list(pool.map(_fetch_window, tasks))
    return [obj for chunk in results for obj in chunk]


# ---------------------------------------------------------------------------
# Main search executor
# ---------------------------------------------------------------------------

def execute_search(
    store: WeaviateStore,
    q: str | None,
    alpha: float,
    filters: Any | None,
    sort: str,
    page: int,
    page_size: int,
    include_facets: bool = True,
    count_only: bool = False,
) -> JobsResponse:
    """Execute a Weaviate query and return a paginated :class:`~jobscout.models.JobsResponse`.

    Strategy:
    - If ``q`` is a non-empty string → hybrid query (BM25 + vector via
      ``embed_query``).
    - If ``q`` is empty/None → ``fetch_objects`` with filters and sort only.

    Facet counts for ``visa_sponsorship``, ``remote_mode``, and ``source`` are
    computed via separate aggregate calls scoped to the same filter.

    Args:
        store:      Open :class:`~jobscout.store.WeaviateStore` instance.
        q:          Keyword/semantic query string.
        alpha:      Hybrid blend (0 = pure BM25, 1 = pure vector).
        filters:    Weaviate Filter object (from :func:`build_filters`) or None.
        sort:       ``posted_desc | relevance | salary_desc``.
        page:       1-based page number.
        page_size:  Number of results per page.
        count_only: Skip the hybrid/vector search and facets entirely — just
            the ``total`` aggregate (filter-based, doesn't need ``q`` at all).
            For a caller (``_count_matches``, "new since X" badges) that only
            ever reads ``res.total``: without this, a non-empty ``q`` still
            paid a real ``embed_query`` call every poll for a page of jobs
            nothing used — a real, recurring embed-quota cost for a plain
            count. ``jobs``/``facets`` come back empty regardless of ``q``.

    Returns:
        :class:`~jobscout.models.JobsResponse` with jobs, total, and facets.
    """
    collection = store._client.collections.get(COLLECTION_NAME)
    offset = (page - 1) * page_size

    # `total` computed once up front (was computed a second time, redundantly,
    # further down in the old code) and reused below to size the no-query
    # light-fetch — see `_WEAVIATE_MAX_RESULTS`'s comment at that call site
    # for the real cap this bumps into once the corpus passes 10k.
    try:
        count_result = collection.aggregate.over_all(filters=filters, total_count=True)
        total = count_result.total_count or 0
    except Exception:
        total = 0

    if count_only:
        return JobsResponse(total=total, page=page, page_size=page_size, jobs=[], facets={})

    if q and q.strip():
        # Hybrid: BM25 + pre-computed vector. Weaviate hybrid paging is
        # score-ranked; fetch offset+page_size and slice (native offset= is
        # unreliable under range filters — see the no-q branch).
        vector = embed_query(q.strip())

        response = collection.query.hybrid(
            query=q.strip(),
            alpha=alpha,
            vector=vector,
            filters=filters,
            limit=min(offset + page_size, 10_000),
            return_metadata=MetadataQuery(score=True, distance=True),
        )
        page_objects = list(response.objects)[offset:]
    else:
        # ponytail: Weaviate sort/offset is BROKEN under a range filter (e.g.
        # posted_date): pages overlap ~95% and results aren't even prefix-stable
        # across limits (verified on 1.27.0 and 1.27.27). So for keyword-free
        # browsing we fetch ALL matching rows as light (job_id + sort-key)
        # records, sort + paginate in Python, then hydrate just the page.
        #
        # _WEAVIATE_MAX_RESULTS is a HARD SERVER-SIDE CAP (Weaviate's default
        # `QUERY_MAXIMUM_RESULTS`, not configured in docker-compose.yml so it's
        # the 10_000 default) — confirmed by reproducing directly: requesting
        # above it raises `WeaviateQueryError: ... query maximum results
        # exceeded`, a hard 500, not a soft/tunable limit. So the correctness
        # bug this comment used to describe (jobs past 10_000, when unfiltered,
        # silently unreachable by pagination even though `total` reports the
        # real count) is real and confirmed — corpus is 24k+ as of Round 10 —
        # but fixing it needs either raising Weaviate's own
        # QUERY_MAXIMUM_RESULTS env var (docker-compose.yml) + a container
        # restart, or switching this fetch to Weaviate's cursor-based
        # `collection.iterator()` (which has no such cap but doesn't accept
        # `filters`, so it would need client-side filtering — a bigger
        # change). Neither is safe to do silently from here; clamp to the
        # confirmed-working cap for now rather than 500 on every unfiltered
        # request past it.
        light = collection.query.fetch_objects(
            filters=filters,
            limit=min(total, _WEAVIATE_MAX_RESULTS) if total else _WEAVIATE_MAX_RESULTS,
            return_properties=["job_id", "posted_date", "salary_max"],
        )
        _far_past = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)

        def _key(o: Any) -> Any:
            p = o.properties
            if sort == "salary_desc":
                return (-(p.get("salary_max") or 0), p.get("job_id") or "")
            # posted_desc (and the no-query "relevance" fallback): newest first,
            # job_id tiebreak so pagination is deterministic.
            posted = p.get("posted_date") or _far_past
            return (-posted.timestamp(), p.get("job_id") or "")

        ordered = sorted(light.objects, key=_key)
        page_ids = [
            o.properties["job_id"] for o in ordered[offset : offset + page_size]
        ]
        by_id: dict[str, Any] = {}
        if page_ids:
            hydrated = collection.query.fetch_objects(
                filters=Filter.by_property("job_id").contains_any(page_ids),
                limit=len(page_ids),
            )
            by_id = {o.properties.get("job_id"): o for o in hydrated.objects}
        page_objects = [by_id[jid] for jid in page_ids if jid in by_id]

    jobs: list[Job] = []
    for obj in page_objects:
        props = dict(obj.properties)
        job_id = props.get("job_id", "")
        jobs.append(_props_to_job(props, job_id=job_id))

    # `total` already computed up front (reused to size the no-query
    # light-fetch above) — no second aggregate call needed here. If that
    # earlier aggregate itself failed (total left at 0), fall back to at
    # least the current page's count rather than reporting a false zero.
    if total == 0 and jobs:
        total = len(jobs)

    # 8 aggregate round-trips — skip for intermediate/candidate fetches (the
    # recommendation pipeline pulls candidate windows where facets are unused).
    facets = _fetch_facets(store, filters) if include_facets else {}

    return JobsResponse(
        total=total,
        page=page,
        page_size=page_size,
        jobs=jobs,
        facets=facets,
    )
