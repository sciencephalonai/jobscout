<!-- wayfinder:map — local-markdown tracker (no issue tracker configured).
     Child "tickets" are the ### blocks below; each carries a wayfinder:<type>
     label + status. "Decisions so far" is the index; detail lives in its ticket. -->

# Round 9 — Wayfinder Map

## Destination

Two tranches, in explicit order, per the user's own sequencing call (2026-09-12):
**Tranche A (this round, build now)** — the recommendations the Round-8-era
council converged on: stop wasting the embedding budget, stop serializing
work that doesn't need to be serial, surface progress the backend already has.
**Tranche B (next round, after A ships and produces real usage data)** — the
user's original suggestions that were deliberately deferred, not rejected:
more sources, a paid embedding tier (if actually needed), a personalized
re-ranker, real push notifications (if actually needed).

"Done" for THIS round = Tranche A shipped, reviewed, green, and Tranche B
is a concretely-scoped backlog (not vague) ready to become Round 10.

## Notes

- **Domain:** Python 3.14 FastAPI backend (`backend/jobscout`), React/Vite
  frontend, DuckDB + Weaviate. Single-user local tool. Quality gate:
  `scripts/check.sh`.
- **Process note:** `/agent-os` was invoked for this effort. This repo already
  has an established wayfinder-Round convention (ROUND6/7/8-PLAN.md) — per
  agent-os's own hard rule ("overlay wins for project specifics"), that
  existing convention is followed rather than agent-os's separate
  DECISIONS.md/map.md intake flow, which is for greenfield/foggy projects.
  This repo is neither.
- **Council in moderation** (agent-os hard rule + this session's own repeated
  finding): council only for genuine unresolved HOW/WHETHER forks, not for
  WHAT to build — that's already decided (see Decisions so far). Sprint 2's
  architecture question is the one real fork in this round.
- Standing repo rule: contributors don't auto-commit without being asked;
  this round's commits follow whatever the user directs, same as Round 8.

## Decisions so far

- **Order:** Tranche A before Tranche B, in full, per explicit user instruction —
  not interleaved, not reordered by convenience.
- **[Concurrency vs. quota council, Round 8-era]:** no case for blanket
  multi-threading (quota-bound, not throughput-bound past the ceiling).
  Real levers: (1) stop wasting the fixed budget on junk/duplicates, (2) stop
  serializing the one pipeline stage that doesn't need to be.
- **[Paid-tier council]:** don't pay yet. Raise the free $0 cap, ship the
  pre-filter, revisit paid tier only against real post-fix usage data (or as
  a deliberate portfolio-investment call, which is the user's own to make).
- **[S1-T1, done]:** `embed_daily_budget` 500 → **900**, not 1000 — a
  deliberate 10% buffer under the real Gemini free-tier ceiling (protects the
  last batch of a run from an off-by-a-few 429), not the full ceiling as this
  ticket originally sketched. Tripwire test added
  (`test_embed_daily_budget_stays_under_the_real_gemini_ceiling`).
- **[S1-T2, done]:** confirmed the leak was real — `compute_job_id` only
  catches an EXACT normalized company+title+city match; a cross-source
  repost phrased differently sails past it and would re-embed. The existing
  fuzzy-match code (`query_service._dedupe_jobs`) ran AFTER embedding
  (display-only dedup), so it never prevented the spend.
- **[S1-T3, done]:** `WeaviateStore.find_by_company` (new) + `_is_fuzzy_duplicate`
  (new) wired into both `_run_ingestion` and `_refresh_watchlist`, pre-embed.
  Reuses `query_service`'s normalization/compare-cap machinery but NOT its
  0.90 display threshold — review caught that threshold as unsafe for a
  destructive check (see S1-review), so suppression uses a separate, stricter
  `_FUZZY_DEDUP_SUPPRESS_THRESHOLD = 0.97`. `find_by_company` only returns
  `is_active` jobs, so a reopened-after-closure posting is never suppressed.
  Also added: an unconditional `_OBVIOUS_UNRELATED_TITLES` denylist check on
  both entry points for the no-profile path (profile-driven refreshes keep
  using `_is_profile_candidate`'s own carve-out, which fuzzy check must not
  short-circuit). Confirmed `is_us_job` already ran pre-embed on both
  entry points before this round — not rebuilt.
- **[S1-T4, done]:** cross-source-repost, denylisted-title, and
  distinct-but-similar-title (non-collision) tests added for both ingestion
  entry points; full suite green (648 passed).
- **[S1-review, done]:** `/multi-lens-review` (bug-hunt, fixes-needed) on the
  Sprint 1 diff surfaced 6 real findings, all fixed and re-verified:
  (1) fuzzy threshold too loose for a destructive check → separate 0.97
  threshold; (2) `find_by_company` matched closed jobs → added `is_active`
  filter; (3) silent exception swallowing → added `log.warning`; (4) the
  unconditional denylist check made `_is_profile_candidate`'s carve-out
  unreachable → gated to the no-profile path; (5) `_refresh_watchlist` ran
  the expensive fuzzy check before the cheap filters (inconsistent with
  `_run_ingestion`) → reordered; (6) no test coverage for the
  `_refresh_watchlist` path → 4 tests added. `/code-review` (standards/spec
  axes) not run separately — no formal spec doc for this round beyond this
  wayfinder map, and standards conformance was covered by ruff/mypy plus the
  fixes-needed lens.

## Not yet specified

- Tranche B's exact scope (more sources: which ones; re-ranker: what feature
  set; paid tier: which provider/tier) — graduates into Round 10's tickets
  once Tranche A's usage data exists to inform them.

## Out of scope

- Full jobs-table + embed-backlog-queue redesign (already filed in
  `docs/ROADMAP-CURRENT.md` as its own future effort, predates this round).
- Real OS-level push notifications — explicitly deferred pending evidence,
  not part of Tranche B's near-term scope either.

---

## Tickets

Status: 🔲 todo · 🔄 in progress · ✅ done · ⏭️ deferred/out-of-scope

### Sprint 1 — Embed-Budget-And-Pre-Filter-Waste-Reduction

Goal: the fixed daily embedding quota is being spent on some fraction of
junk/duplicate/already-seen postings. Fix that leak and raise the safe
ceiling — the highest-leverage, lowest-risk move available, per unanimous
council output.

#### Ticket S1-T1 — Raise the safe daily budget
`wayfinder:task` · ✅ done — see Decisions so far
- S1-T1.1 ✅, S1-T1.2 ✅ (→900, not 1000), S1-T1.3 ✅, S1-T1.4 ✅

#### Ticket S1-T2 — Audit current pre-filtering (what exists today)
`wayfinder:task` · ✅ done — see Decisions so far
- S1-T2.1 ✅, S1-T2.2 ✅ (leak confirmed real), S1-T2.3 ✅ (ran after embed)

#### Ticket S1-T3 — Pre-filter before the embed call
`wayfinder:task` · ✅ done · blocked-by: S1-T2
- S1-T3.1 ✅ `_is_fuzzy_duplicate` + `find_by_company`, both entry points.
- S1-T3.2 ✅ Unconditional `_OBVIOUS_UNRELATED_TITLES` denylist, both entry
  points (no-profile path only); `is_us_job` confirmed already pre-embed.
- S1-T3.3 ✅ `count_skipped_fuzzy`/`skipped_fuzzy`,
  `count_skipped_denylist`/`skipped_denylist` — both entry points' completion
  logs now break out fuzzy-dup and denylist skips separately.

#### Ticket S1-T4 — Tests
`wayfinder:task` · ✅ done · blocked-by: S1-T3
- S1-T4.1 ✅, S1-T4.2 ✅ — both entry points. Plus (from S1-review): a
  distinct-but-similar-title non-collision test and a closed-job-ignored
  `find_by_company` filter-shape test.
- S1-T4.3 ✅ 648 passed.

#### Ticket S1-review — Sprint 1 review
`wayfinder:task` · ✅ done · blocked-by: S1-T1..T4
- `/multi-lens-review` (bug-hunt, fixes-needed) run; 6 findings, all fixed —
  see Decisions so far. `ruff`/`mypy`/full pytest re-verified green after fixes.

### Sprint 2 — Ingestion-Pipeline-Cross-Source-Overlap

Goal: fetch is already parallel across sources; enrichment+embedding+writing
is not — one source's full pipeline finishes before the next starts, even
though its raws have been ready the whole time. Fix the one stage that's
needlessly serial, without violating the write-serialization constraint
(DuckDB single-writer, Weaviate client not thread-safe) that Round 8 just
finished hardening.

#### Ticket S2-T1 — Design the overlap architecture (genuine fork)
`wayfinder:grilling` (resolved via `/llm-council`) · ✅ done · blocked-by: S1-review

**Council verdict (5/5 unanimous on the actual decision):** don't build any
of (a)/(b)/(c) yet — there is no telemetry proving the wall-clock deadline
ever actually cuts a fetch short while embed budget sits unspent. Every
advisor independently flagged the same thing: this is the riskiest,
most-hardened file in the repo (3 prior rounds), and (a)/(b)/(c) all add
real concurrency-correctness surface (thread-safe counter aggregation,
budget-check races, priority-inversion risk on stalest-first ordering) to
fix a problem inferred from reading the code, not from measurement.
Contrarian and First Principles: ship one log line, run it for real usage,
decide from data. Expansionist: floated a bigger persisted-queue redesign
(decouple embed-draining from fetch/enrich entirely) as a fourth option, but
converged on the same "measure first" gate. Outsider and Executor: IF the
data ever justifies building something, (c) — main-thread-only writes, no
lock needed, the two hardest constraints (budget-race, counter-aggregation)
become non-issues by construction — is the safer pick over (a)/(b); Executor
alone would reach for (b) if forced to ship today, but agreed today isn't
the day.

**Resolution:** implemented the instrument, not the fix. `_refresh_watchlist`
now tracks which ATS types hit the per-fetch wall-clock deadline
(`deadline_hit_ats`) and logs `deadline_while_budget_left=%s` on its
existing `watchlist_refresh_complete` line — True only when a deadline
truncation happened AND `embeds_used < budget` at run end. (`_run_ingestion`
has no equivalent per-adapter deadline today, so nothing to instrument
there — its existing `if stop_reason: continue` already makes clear
whether BUDGET, not time, ended a run.) Test added
(`test_refresh_flags_deadline_hit_while_budget_unspent`). Sprint 2's actual
implementation (S2-T2, S2-T3) is now **blocked on real usage data**, not on
more design — see Sprint 2 status below.
- Frame to council: how should "process multiple sources' enrich+embed
  concurrently, serialize only the DB/Weaviate write" actually be built?
  Options to put to it: (a) a single dedicated writer thread draining a
  queue that every source's enrich+embed worker pushes completed batches
  into; (b) a lock around just the write call, enrich+embed run in the
  existing outer `ThreadPoolExecutor` instead of the main thread; (c) leave
  fetch+enrich+embed all in the outer pool per-adapter, collect ALL adapters'
  ready-to-write batches, then do one final serial write pass.
  Constraints the design must respect: `_embed_and_upsert`'s per-adapter
  counters (`count_ingested` etc.) are currently `nonlocal` closures — a
  concurrent design needs thread-safe aggregation; the stalest-first ordering
  and budget/deadline checks (`_FETCH_ATS_DEADLINE_S`, `embeds_used >= budget`)
  must still work when multiple adapters are progressing at once, not just
  the one finishing.
- Record the verdict in "Decisions so far".

#### Ticket S2-T2 — Implement
`wayfinder:task` · ⏭️ deferred · blocked-by: S2-T1 (council: measure first — see
S2-T1's resolution). Not out-of-scope, not cancelled — genuinely blocked on
real `deadline_while_budget_left` data from actual usage, which doesn't
exist yet inside one work session. Revisit once a week or more of real
"Get latest jobs" runs shows the signal, or drop it if it never fires.
- S2-T2.1 🔲 Per the S2-T1 decision: move enrich+embed off the main thread's
  per-adapter serial loop into the (already-existing) worker pool, with
  writes funneled through whatever single-writer mechanism was chosen.
- S2-T2.2 🔲 Preserve: budget stop-the-run semantics, stalest-first company
  ordering, the per-source deadline cap, `EmbeddingDimensionError`/
  `EmbeddingQuotaError` stop-the-run behavior from Rounds 7-8 — these must
  still work correctly when sources are no longer strictly sequential.
- S2-T2.3 🔲 `ruff` + `mypy` clean.

#### Ticket S2-T3 — Tests
`wayfinder:task` · ⏭️ deferred · blocked-by: S2-T2 (deferred with it)
- S2-T3.1 🔲 Two adapters' enrich+embed genuinely overlap (a
  `threading.Barrier`-style proof, same pattern as the Round-6 Workday
  concurrency test).
- S2-T3.2 🔲 Writes are never interleaved/corrupted under concurrency (no
  double-write, no lost update) — a stress test with many small batches.
- S2-T3.3 🔲 Budget/deadline/quota/dimension-error stop behavior all still
  correct with concurrent sources in flight.
- S2-T3.4 🔲 Existing `test_embed_and_upsert.py`, `test_ingest_quota.py`,
  `test_parallel_ingest.py` suites still green (behaviour preservation).

#### Ticket S2-review — Sprint 2 review
`wayfinder:task` · ⏭️ deferred · blocked-by: S2-T1..T3 (deferred with them —
nothing to review until S2-T2 actually builds something)

### Sprint 3 — Live-Ingestion-Progress-And-New-Jobs-Banner

Goal: surface progress data the backend already produces. No new backend
infrastructure — `/api/sources/status` and `RunLog` per-source counts already
exist and are already polled; this is a frontend presentation + one small
count endpoint.

#### Ticket S3-T1 — Live per-source progress during "Get latest jobs"
`wayfinder:task` · ✅ done · blocked-by: Sprint 1
- S3-T1.1 ✅ `IngestProgressList` (TopNav.tsx Sidebar) renders `/api/sources/status`
  (already polled, now at 2s while `ingest.isPending`) as a live per-source
  list — dot color for running/done/failed, count. Replaces the bare
  "Searching sources…" text in the desktop sidebar. **Skipped: MobileDrawer**
  keeps the bare spinner text — same data is one prop away if wanted later.
- S3-T1.2 ✅ New `runs.count_skipped_fuzzy`/`count_skipped_denylist` columns
  (DuckDB migration, same `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`-via-
  `contextlib.suppress` pattern as the existing `count_seen`/`count_filtered`
  backfill), threaded through `RunLog`, `finish_run`, `get_sources_status` →
  `SourceStatus.last_skipped_fuzzy`/`last_skipped_denylist` → the live list
  shows "`N new, M filtered`" per source, not just a bare count.

#### Ticket S3-T2 — "N new jobs" banner on the browse view
`wayfinder:task` · ✅ done
- S3-T2.1 ✅ `GET /api/jobs/count-since` — reuses the EXISTING
  `_count_matches`/`build_filters` machinery the saved-search "new for me"
  badge already relies on (no new counting logic), against a client-given
  `since` timestamp instead of a saved search's `last_checked_at`. Registered
  before `/api/jobs/{job_id}` (route-order note in the endpoint's own
  docstring — a literal segment after a path-param route would otherwise be
  swallowed as a job id).
- S3-T2.2 ✅ `useNewJobsCount` polls it every 45s; a "N new jobs — Show" pill
  appears next to FilterBar for Discover (For You keeps its own existing,
  narrower "new since last visit" pill — computed client-side over the
  loaded page only, a different, pre-existing mechanism, not replaced).
  Click invalidates the jobs query and resets the cutoff — never auto-swaps
  the list. **Skipped:** resetting the cutoff on every filter change (kept
  simple — "since this view loaded" — rather than tracking a
  filters-minus-pagination signature); revisit if a stale cutoff after a
  filter change turns out to read as wrong in practice.

#### Ticket S3-T3 — Tests
`wayfinder:task` · ✅ done · blocked-by: S3-T1, S3-T2
- Backend: `test_jobs_count_since`, `test_jobs_count_since_rejects_bad_timestamp`
  (route-order + validation). Frontend: none added — no existing frontend
  test harness in this repo to extend (verified via `tsc --noEmit` + a real
  `vite build` instead, both clean).

#### Ticket S3-review — Sprint 3 review
`wayfinder:task` · ✅ done · blocked-by: S3-T1..T3
- `/multi-lens-review` (bug-hunt, fixes-needed, accessibility) run against
  the Sprint 2+3 diff (Sprint 1 already separately reviewed). 4 real findings,
  all fixed:
  1. **Real bug (bug-hunt):** `IngestProgressList` showed a source's STALE
     previous-run status during the current run, because `start_run` was
     only called once an adapter's fetch finished, not when the run began —
     `get_sources_status` has no "queued for this run" concept. Fixed: every
     adapter's `RunLog` row is now pre-created 'running' before its fetch is
     dispatched; a source skipped because an earlier adapter exhausted the
     budget gets its row explicitly closed (`error="skipped: <reason>"`)
     rather than left stuck 'running'. Regression test added
     (`test_no_source_left_stuck_running_when_budget_stops_a_later_adapter`).
  2. **Comment/code mismatch (fixes-needed):** `App.tsx`'s `bannerSince`
     comment claimed a filter-change reset that doesn't exist (the
     S3-T2.2 simplification was real and correct; only the comment was
     wrong). Fixed: comment now states the actual behavior.
  3-4. **Accessibility (WCAG 4.1.3, 2.4.3):** neither `IngestProgressList`
     nor the two "new jobs" banners announced their async appearance/changes
     to a screen reader (no live region); clicking the Discover "N new jobs"
     banner unmounted the very button focus was on, dropping focus to
     `<body>` with no landing point. Fixed: `aria-live="polite"` on both;
     `showNewBanner` now moves focus to the job list's results heading
     (`JobList`'s new `headingRef` prop, `tabIndex={-1}`).
  `ruff`/`mypy`/full pytest (652 passed) + `tsc --noEmit` + `vite build`
  re-verified green after fixes. `/code-review` (standards/spec axes) not
  run separately — same rationale as S1-review (no formal spec doc beyond
  this wayfinder map).

### Final round

#### Ticket F — Whole-effort review + Tranche B scoping
`wayfinder:task` · ✅ done · blocked-by: S1-review, S3-review (S2-review is
deferred WITH S2-T2/T3, not blocking — Sprint 2 resolved this round as
"instrument, don't build," a real decision, not a stall)
- F1 ✅ Full `scripts/check.sh` green (654 passed).
- F2 ✅ `/multi-lens-review` (updates/upgrades, optimization — the two core
  lenses NOT yet run this round; bug-hunt/fixes-needed/accessibility already
  covered the same code in the two sprint-scoped reviews) + a standards pass
  against `CONTRIBUTING.md` (no separate spec doc to check against, same as
  S1/S3-review), all against the FULL Round 9 diff as one final consolidated
  checkpoint. See F4 for what was found and fixed.
- F3 — no council needed: Sprint 2's "measure, don't build" call already
  stands on its own council from this round (see S2-T1); nothing else
  surfaced a genuine judgment fork requiring one. Re-chart: **nothing
  half-done** — S1/S2/S3 all closed, this Final round is the only open work.
  `deadline_while_budget_left` needs real usage over days/weeks to say
  anything — one work session can't manufacture that signal, so Sprint 2's
  S2-T2/T3/review stay deferred into future rounds' backlog per S2-T1's
  resolution, not resolved here.
- F4 ✅ Fixed everything F2 surfaced:
  - **Real, serious bug (optimization lens):** `/api/jobs/count-since` (and
    the PRE-EXISTING saved-search "new for me" badge, `_count_matches`) ran
    a full hybrid search — including a real `embed_query` Gemini call
    whenever `q` was set — to answer a question that only ever reads
    `.total`. A 45s poll with an active search term could cost ~1,900
    embeds/day on its own, nearly the entire `embed_daily_budget` Sprint 1
    just spent this round protecting. Fixed: `execute_search` gained a
    `count_only` fast path (skip embed/hybrid/facets, aggregate-only);
    `_count_matches` now passes it — fixing the new endpoint AND the
    pre-existing saved-search badge's cost in one change. Tests added
    (`test_search_count_only.py`).
  - **Duplicated logic, wrong dependency direction (updates/upgrades):**
    `_is_fuzzy_duplicate` (ingestion) had reimplemented
    `query_service._dedupe_jobs`'s capped-title-compare logic verbatim
    while importing a private constant from the query layer — ingestion
    depending on query, backwards. Extracted the shared comparison into
    `normalize.titles_fuzzy_match` (each caller keeps its own threshold —
    display dedup stays cosmetic/loose, ingestion dedup stays
    strict/destructive); both call sites now share one implementation.
  - **Hand-rolled query-string concatenation (updates/upgrades):**
    `useNewJobsCount` built its URL via manual `?`/`&` string-gluing instead
    of the existing `URLSearchParams`-backed `buildQueryString`. Fixed to
    layer `since` onto `buildQueryString`'s output via `URLSearchParams`.
  - **Truncate-without-reveal (standards):** `IngestProgressList`'s
    truncated source name had no `title=` fallback (CONTRIBUTING.md's
    "truncate only with a reveal" rule). Fixed.
  - **Not fixed, tracked instead (updates/upgrades — genuine design work,
    not a bug):** `/api/jobs` and `/api/jobs/count-since` each hand-declare
    their own overlapping subset of filter query params with no shared
    type — a typo'd/renamed filter can silently stop reaching one endpoint
    with no error. Real, but spans `/api/jobs`'s ~25 params and is a
    pre-existing pattern this diff only extended, not introduced — too big
    for this round. **Round 10 candidate:** a shared typed filter-params
    object both endpoints build from.
  `ruff`/`mypy`/`scripts/check.sh` (654 passed) all re-verified green.
- F5 ✅ `docs/ROADMAP-CURRENT.md` Round 9 section added (table + notes +
  Round 10 scope). Tranche B scoped into concrete, non-vague items: more
  sources (gated on Sprint 1's counters having a real week of data first),
  paid-tier evaluation (gated on the raised 900/day budget's real exhaustion
  pattern), the re-ranker (scope note: sits on top of Sprint 1's cleaner
  funnel), real push notifications (still no case), plus the shared
  typed-filter-params cleanup and Sprint 2's un-deferral condition carried
  over from this round's own F4/S2-T1 findings.
