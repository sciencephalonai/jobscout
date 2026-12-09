<!-- wayfinder:map — local-markdown tracker (no issue tracker configured in this repo).
     Child "tickets" are the ### Ticket blocks below; each carries a wayfinder:<type>
     label and a status. "Decisions so far" is the index; detail lives in its ticket. -->

# Round 6 — Wayfinder Map

## Destination

Every open finding from Round 5's multi-lens review, plus the Round 5 API-docs
council verdict, is **implemented, reviewed, and green** on the working branch —
leaving JobScout with: no known reliability regression in the refresh pipeline,
test coverage for the concurrency the session shipped, WCAG-2.2-AA-clean new UI,
and an API-docs setup that cannot silently drift. "Done" = `scripts/check.sh`
green + a final `/code-review` + `/multi-lens-review` + `/llm-council` pass with
nothing left unresolved.

## Notes

- **Domain:** Python 3.11 FastAPI backend (`backend/jobscout`), React/Vite/Tailwind
  frontend (`frontend/src`), Weaviate (vectors) + DuckDB (relational). Single-user
  local tool with a multi-tenancy seam. Compliance rule: all outbound HTTP via
  `CompliantHttpClient`. Quality gate: `scripts/check.sh` (ruff + mypy + pytest + tsc + vite).
- **EXECUTION OVERRIDE (per user directive 2026-09-10):** this map carries
  execution, not just decisions. Tickets of type `task` are worked to completion
  (code + tests + review), not just resolved to a decision. Wayfinder's default
  "plan, don't do" and "one ticket per session" are overridden for this effort.
- **Skills every session consults:** `/llm-council` for genuine design forks
  (not for mechanical work); `/multi-lens-review` + `/code-review` after each
  sprint and once more at the end.
- `/wayfinder`'s own charting flow (HITL grilling/domain-modeling) is skipped:
  no present human to grill this session, and the goal hook forbids pausing to
  ask. The map is charted from the already-completed Round 5 review findings.
- Standing repo rule: contributors don't auto-commit; the maintainer opens PRs.
  Do not `git commit` unless the user explicitly says so.

## Decisions so far

- [Modal timed auto-close (Sprint C / C2.4)](#ticket-c2--focus-management-for-appearingdisappearing-regions):
  **removed** the `setTimeout(onClose, 1400)` entirely (WCAG 2.2.1 — a timed
  dismiss can vanish before a screen-reader user perceives the result). On
  success the modal stays open, the banner is a `role="status"`, and the
  Cancel button relabels to "Close" and takes focus. Plus focus is captured
  on mount and restored to the opener on unmount.

- [Budget early-stop under parallel fetch](#ticket-a1-decision--budget-early-stop-strategy):
  focused fix, not the big rebuild. (1) Split embed-free lifecycle bookkeeping
  from the budget `break` — real correctness bug, stopped-early refreshes
  currently under-report live jobs. (2) Trimmed option-(b): a `should_stop`
  closure inside `_fetch_ats`'s generator drain (no adapter signature change).
  (3) Process stalest-first (`last_checked` asc) to stop the starvation a bound
  would introduce. (4) End-of-refresh telemetry so "how often does budget bind"
  becomes answerable from logs. Rejected: option (a) (all ATS tasks submit
  before budget moves), option (c) (magic `avg_jobs_per_company`), and the
  Expansionist's full jobs-table/backlog-queue rebuild (out of scope — see below).

## Not yet specified


## Out of scope

- **Full jobs-table + embed-backlog-queue + longitudinal market corpus**
  (Expansionist's Round 6 council pitch): a genuine feature, not a fix. The
  destination is "resolve Round 5's findings," not "redesign the ingestion
  data model." Filed here; returns only as its own effort.
- **Committing / opening a PR:** maintainer's job per CONTRIBUTING.md.
- **Re-reviewing `base.py` / `query_service.py`:** already covered by two prior
  review passes this session; excluded from Round 6's review scope.

---

## Tickets

Status: 🔲 todo · 🔄 in progress · ✅ done · ⏭️ deferred/out-of-scope

### Sprint A — Reliability regressions (backend)

#### Ticket A1-decision — Budget early-stop strategy
`wayfinder:grilling` (resolved via `/llm-council`) · ✅ done
Resolution recorded in **Decisions so far** above. Unblocks A1-impl, A2.

#### Ticket A1-impl — Restore budget early-stop + fix lifecycle-vs-budget split
`wayfinder:task` · ✅ done · blocked-by: A1-decision
- A1.1 ✅ (decision) — see A1-decision.
- A1.2 ✅ Split lifecycle bookkeeping (`mark_board_job_seen`, re-list revival,
  already-indexed skip) out from the budget `break` in Phase 1 of BOTH
  `_run_ingestion` and `_refresh_watchlist` — cheap embed-free work runs for
  all raws; the `break`/`stopped_early` only gates `prepped.append` + the embed path.
- A1.3 ✅ Add `should_stop = lambda: embeds_used >= budget` closure; pass into
  `_fetch_ats` / `_fetch`; replace `list(adapter.search(...))` with a drain loop
  that breaks when `should_stop()` — bounded overshoot of one ATS's companies.
- A1.4 ✅ Sort `by_ats` items and companies-within by `last_checked` ascending
  (stalest first) so a budget-limited refresh rotates coverage.
- A1.5 ✅ End-of-refresh log line: `refresh_complete stopped_early=%s embeds_used=%s budget=%s companies_fetched=%s/%s`.
- A1.6 ✅ Update the stale "accepted trade-off" comment to describe the new behavior.
- A1.7 ✅ Test: budget=2, ≥5 companies across ≥2 ATS → not every endpoint hit.
- A1.8 ✅ Test: budget=0 → zero fetch calls (or ≤1 per ATS as the bound allows).
- A1.9 ✅ Test: stopped-early refresh still calls `mark_board_job_seen` for raws past the cutoff.

#### Ticket A2 — Contain batch-embed failure blast radius
`wayfinder:task` · ✅ done · blocked-by: A1-decision
- A2.1 ✅ In `_flush_pending` / `_flush_pending_embeds`, on a non-quota
  `embed_jobs_batch` exception, fall back to embedding that batch one job at a
  time; drop only the job(s) that actually raise.
- A2.2 ✅ Log dropped `job_id` + title at WARNING (not just `batch_size=N`).
- A2.3 ✅ Quota-stop path unchanged — still aborts the whole run, no per-job loop.
- A2.4 ✅ Test: batch where exactly 1 job's embed raises → N-1 upserted, 1 failed, id logged.
- A2.5 ✅ Test: `EmbeddingQuotaError` still aborts, no per-job fallback.

#### Ticket A-review — Sprint A review
`wayfinder:task` · ✅ done · blocked-by: A1-impl, A2
- `/multi-lens-review` ran 4 lenses (bug-hunt, fixes-needed, SRE, QA) on the
  Sprint A diff. Findings + resolution:
  - **[bug-hunt, CRITICAL] Company validators fired on every DB-row hydration**
    → moved validation off the model into `validate_company_network_safety()`
    called from `POST /api/companies` only. Hydration can no longer raise.
  - **[SRE] telemetry + scoring_cache.clear skipped on a fetch-loop exception**
    → wrapped the pool block in try/finally; completion line always emitted.
  - **[SRE] past-budget lifecycle walk was unbounded** → `_fetch_ats` now also
    caps at `raw_cap = max(budget*4, 200)` raws, so the Phase-1 walk is bounded.
  - **[SRE] per-job embed fallback = thundering herd on a provider outage** →
    `_PER_JOB_FALLBACK_ABORT = 5`: abort the per-job loop after 5 consecutive
    failures, treat as a stop.
  - **[bug-hunt/fixes-needed] `_flush_pending_embeds` per-job quota branch
    didn't clear `pending`** → now clears, matching the `_run_ingestion` sibling.
  - **[fixes-needed] `_SLUG_ATS ⊄ _ALL_SLUG_ATS` unenforced** → module-level assert.
  - **[fixes-needed] `_flush_pending` / `_flush_pending_embeds` docstrings stale**
    → rewritten to match the actual per-job-fallback + tri-state behavior.
  - **[QA] 8 coverage gaps** → added tests: validator cases + `super.com` still
    valid + hydration-never-raises + POST-boundary 422; stalest-first ordering;
    re-list revival past budget; completion-log-always-emitted; per-job-fallback
    abort; tightened the lifecycle assertion (`== 2`, not `<= 2`).
  - Deferred (noted, not fixed): `_flush_pending`/`_flush_pending_embeds` are
    ~40-line near-duplicates — a shared helper is worth it but the contracts
    differ enough that it's its own task, tracked for Sprint E / final round.
- Full `pytest -q`: green.

### Sprint B — Concurrency test coverage

#### Ticket B1 — Workday multi-tenant parallel path tests
`wayfinder:task` · ✅ done · blocked-by: A-review
- B1.1 ✅ 2+ tenants → parallel branch entered (currently no test reaches it).
- B1.2 ✅ One tenant raising → behavior asserted (isolate-vs-all-or-nothing, whichever the code does).
- B1.3 ✅ `results_wanted` cap respected across interleaved tenant futures.
- B1.4 ✅ Leak regression: per-tenant `CompliantHttpClient.close()` called once per tenant (spy/mock).

#### Ticket B2 — Parallel enrichment (`enrich_workers`) tests
`wayfinder:task` · ✅ done · blocked-by: A-review
- B2.1 ✅ `enrich_workers>=2`, ≥3 jobs, out-of-order completion → no cross-apply.
- B2.2 ✅ Mixed success / `EnrichmentError` → attributed to the right job via `id(job)`.
- B2.3 ✅ `_EMBED_BATCH_SIZE` boundary → mid-loop flush exercised.

#### Ticket B-review — Sprint B review
`wayfinder:task` · ✅ done · blocked-by: B1, B2
- `/multi-lens-review` QA lens on the Sprint B (test-only) diff. Findings + fixes:
  - **No test proved the tenants ran CONCURRENTLY** (a sequential loop would
    pass all 4) → added `test_workday_multi_tenant_actually_runs_concurrently`
    using a `threading.Barrier(2)` both workers must reach.
  - **Leak regression only covered the happy path** → the failing-tenant
    isolation test now also asserts `_closed == 2` (the `finally: close()`
    exists for exactly that path).
  - **`_closed` class-tally was reset by per-test discipline** → autouse
    `_reset_tenant_client_tally` fixture; `close()` writes the parent counter
    so a subclass fake still counts.
  - **`no_cross_apply` didn't actually cover the id(job) rationale** (distinct
    titles → distinct job_id; a job_id-keyed dict would pass it) → added
    `test_parallel_enrichment_keyed_by_identity_not_job_id_hash`: two postings
    that genuinely collide on `job_id` but have different descriptions, each
    must keep its own enrichment result.
  - **`_EMBED_BATCH_SIZE` was a duplicated local const, test hardcoded `20`** →
    hoisted to module level (one definition, both functions use it), tests
    import it; added N-1 / exactly-N / N+5 boundary partition.
- Full `pytest -q`: green.

### Sprint C — Accessibility (frontend, WCAG 2.2 AA)

#### Ticket C1 — `aria-live` for every async status surface
`wayfinder:task` · ✅ done · blocked-by: B-review
- C1.1 ✅ `CompaniesPanel` bulk-action bar → `role="status"` / `aria-live="polite"`.
- C1.2 ✅ sync-from-seed / save-to-seed banners → `role="status"`.
- C1.3 ✅ `addAllSummary` + per-row Add status → `aria-live` region.
- C1.4 ✅ `AddToWatchlistModal` detect error → `role="alert"`; success/already → `role="status"`.

#### Ticket C2 — Focus management for appearing/disappearing regions
`wayfinder:task` · ✅ done · blocked-by: B-review
- C2.1 ✅ `Discover boards` button → `aria-expanded` + `aria-controls`.
- C2.2 ✅ Panel open → move focus to panel heading / first control.
- C2.3 ✅ Panel close (X) → return focus to the `Discover boards` trigger.
- C2.4 ✅ Modal timed auto-close — see **Not yet specified**; decide then.

#### Ticket C3 — Indeterminate select-all checkbox
`wayfinder:task` · ✅ done · blocked-by: B-review
- C3.1 ✅ Header checkbox: DOM `indeterminate` (via ref) + `aria-checked="mixed"` on partial selection.

#### Ticket C-review — Sprint C review
`wayfinder:task` · ✅ done · blocked-by: C1, C2, C3
- `/multi-lens-review` Accessibility (WCAG 2.2 AA) lens on the Sprint C diff.
  6 findings, several in my own Sprint C additions — all fixed:
  - **Discovery focus-on-open landed on a swapping `<p>` that unmounts when
    results arrive** → moved `tabIndex={-1}` + ref to the PERSISTENT
    `role="status"` wrapper; effect re-focuses on `discover.status` change.
  - **`role="status"` regions that mount together with their text don't
    reliably announce** (Safari/VoiceOver, older JAWS) → seed-sync/save,
    refresh banner, and the bulk-action bar are now persistent containers
    with only the inner content toggling.
  - **`aria-live` on a `<td>` is an unreliable live container** → replaced
    with one persistent visually-hidden `role="status"` region driven by a
    `rowAnnouncement` state for per-row add outcomes.
  - **`aria-checked="mixed"` on a native `<input type=checkbox>` is
    disallowed** → removed; the DOM `.indeterminate` prop (set in a
    `useEffect`) is the correct and sufficient mechanism.
  - **Modal had `role="dialog"` but nothing moved focus INTO it on mount and
    no Escape handler** → focus the dialog container on mount (`tabIndex={-1}`
    + ref), `onKeyDown` Escape → `onClose`. (Full focus-trap noted as
    APG-nice-to-have, not an AA requirement — X + Cancel + Escape satisfy 2.1.1.)
  - Removing the 1400ms auto-close: confirmed no keyboard-user regression
    (focus moves to the relabeled "Close" button).
- `tsc --noEmit` + `vite build`: clean. Backend suite still 608 (frontend-only sprint).

### Sprint D — API documentation restructure (Round 5 council verdict)

#### Ticket D1 — Backfill missing/thin route docstrings
`wayfinder:task` · ✅ done · blocked-by: C-review
- D1.1 ✅ Real docstrings on the 7 undocumented endpoints (`parse-url`,
  `sync-from-seed`, `export-to-seed`, `GET /api/settings`, `PUT /api/settings`,
  `GET /api/users/me`, `POST /api/profiles/{id}/import-applied`).
- D1.2 ✅ Sweep every route: each has a WHY-where-non-obvious docstring.

#### Ticket D2 — Gut `docs/api.md` → `docs/api-notes.md`
`wayfinder:task` · ✅ done · blocked-by: C-review
- D2.1 ✅ Cross-cutting prose (cost model, admin-gating, route-ordering,
  retention interaction) → new `docs/api-notes.md`, ≤ ~60 lines, no endpoint table.
- D2.2 ✅ `docs/api.md` → short pointer to Swagger `/docs` + `api-notes.md`.
- D2.3 ✅ Fix inbound links (`CONTRIBUTING.md`, `architecture.md`, `HANDOFF-PLAN.md`).

#### Ticket D3 — CI route-diff check
`wayfinder:task` · ✅ done · blocked-by: C-review
- D3.1 ✅ `scripts/check_api_docs.py`: walk `app.routes`, fail if `api-notes.md`
  names an `/api/...` path that no longer exists.
- D3.2 ✅ Wire into `scripts/check.sh`.
- D3.3 ✅ Test: non-zero exit on a broken-fixture path.

#### Ticket D-review — Sprint D review
`wayfinder:task` · ✅ done · blocked-by: D1, D2, D3
- `/code-review` Standards + Spec axes on the Sprint D diff (Spec = Round 5
  council verdict). Findings + fixes:
  - **[Standards] Speculative Generality** — dead wildcard branch + `live_prefixes`
    in `check_api_docs.py` (no `*`-path exists) → removed.
  - **[Standards] Brittle regex** — a line-wrapped `/api/…` path was a false
    negative → collapse whitespace before extraction; also dropped `*` from the
    char class.
  - **[Standards] `sys.path.insert` leaked into the pytest process** → wrapped
    in try/finally that pops it.
  - **[Standards] README still said port `:8000`** (restructure touched it,
    left it stale) → fixed to `:8001` + "Swagger at /docs".
  - **[Spec pt3] `api-notes.md` was 77 lines vs the ~40-60 ceiling** → cut the
    "Company add — network-safety" section (already in the `POST /api/companies`
    docstring) and tightened the auth block. Now 51 lines.
  - **[Spec pt4] check now also scans `api.md`** (the pointer stub), not just
    `api-notes.md`.
  - **[Standards] test loader boilerplate duplicated** → `_load_check_api_docs()` helper.
  - Not fixed (deliberate): `ROADMAP-CURRENT.md`/`PR_DESCRIPTION.md` mentions of
    "api.md" are historical log entries describing a past round, not live
    pointers — rewriting them would falsify the log.
- Gates run individually all green: ruff ✓, mypy ✓, **api-docs drift ✓** (the
  new gate, ~0.1s), pytest 610 ✓, `tsc --noEmit` ✓, `vite build` ✓. NOTE:
  `scripts/check.sh` appeared to hang after the pytest step — at the time
  attributed (wrongly) to an `npx`/subshell quirk. Final round F1 found the
  real cause: a test-fixture bug spawning a real-ingestion seed thread whose
  non-daemon worker pool blocked interpreter exit. Fixed in F1.

### Sprint E — Architecture nits (deferrable)

#### Ticket E1 — Shared per-keyword pagination helper
`wayfinder:task` · ✅ done · blocked-by: D-review
- E1.1 ✅ Extract the identical per-keyword drain loop from `adzuna.py`,
  `jobicy.py`, `remotive.py` into `base.py` `paginate_by_keyword(...)`.
- E1.2 ✅ Migrate the three; keep their tests green unchanged.

#### Ticket E2 — Single source for `ACADEMIC_TIER1_TITLES`
`wayfinder:task` · ✅ done · Decided: neither a new endpoint nor codegen — a cross-check TEST (`test_academic_titles_frontend_backend_lists_agree`) that parses both literals and fails on drift. Cheapest, keeps both readable, catches the only real failure mode.

#### Ticket E3 — `DomainPacer` extraction
`wayfinder:grilling` · ⏭️ Out of scope — Round 5 council already ruled the current class-level shared-state design correct for single-process. Pure churn; no bug, no new capability. Not done, deliberately.

#### Ticket E-review — Sprint E review
`wayfinder:task` · ✅ done · blocked-by: E1, E2, E3
- `/multi-lens-review` (bug-hunt + fixes-needed) on the Sprint E diff.
  - Confirmed E1 is behavior-preserving: dedup truthiness, generator laziness,
    `remaining`/early-stop, `str(kw)` narrowing — all equivalent to the 3
    originals.
  - **Found a pre-existing (NOT E1-introduced) under-delivery quirk**: the
    inner `_search_one_*` capped raw yields at `results_wanted`, so on
    overlapping terms uniques deeper in an already-fetched response never
    surfaced. Fixed for jobicy + remotive (single-request adapters): the inner
    loop now yields the whole response, `paginate_by_query` owns the
    post-dedup stop. Adzuna left as-is — its `results_wanted` bounds real API
    pagination, and cross-country dedup-awareness is out of scope for a DRY
    refactor.
- Full `pytest -q`: 611 green. ruff + mypy clean.

### Final round

#### Ticket F — Whole-effort review
`wayfinder:task` · ✅ done · blocked-by: E-review
- F1 ✅ `scripts/check.sh` runs clean end to end. The earlier "hangs after
  pytest" symptom was a REAL bug, not a shell/`eval` quirk (that earlier
  diagnosis was wrong): the `client` test fixture's empty in-memory DB +
  `FakeWeaviateStore` always looked "first-run", so with a `GOOGLE_API_KEY` in
  the env (as when V runs `check.sh` with `.env` loaded)
  `_should_seed_first_run()` returned True and every such test spawned
  `api/main._seed_worker` → real `_run_ingestion` → a `ThreadPoolExecutor` of
  live ATS adapters parked in `CompliantHttpClient._rate_limit`'s `time.sleep`.
  Those pool workers are non-daemon, so `Py_Finalize` blocked joining them —
  the process stayed alive (and on V's machine issued a real Workday request
  that timed out + entered backoff) minutes after pytest printed "612 passed".
  Fixes in `backend/tests/conftest.py`: (1) autouse `_no_first_run_seed` forces
  `settings.seed_on_first_run = False` for all tests; (2) autouse
  `_block_real_network` patches `httpx.HTTPTransport.handle_request` to raise —
  any future test that reaches the real network now fails loudly by name
  instead of hanging. `test_seed_retention.py` re-enables the flag locally for
  its gate-logic unit tests. Verified: full suite exits ~1s after "612 passed"
  (was: never), and `./scripts/check.sh` completes with `.env` loaded.
- F2 ✅ `/code-review` (Standards + Spec) on the whole Round 6 diff — findings
  folded into F5.
- F3 ✅ `/multi-lens-review` (bug-hunt, fixes-needed, updates, optimization, SRE)
  on the whole Round 6 diff — 4 cross-sprint bugs found (see F5).
- F4 ✅ `/llm-council` (5 advisors) on PR-readiness. Verdict: code is ready,
  mergeability is the risk. Hand over A/B/C/E as-is; split D out (judgment call,
  gate must ship with its doc change); split A into 3 (reliability / validator
  move / lint debt); E before B in dependency order; map the 4 F5 fixes to their
  PRs; resolve or loudly WONTFIX the `check.sh` hang. Recorded in
  `docs/ROADMAP-CURRENT.md` → "Handover / PR-split recommendation (Round 6)".
- F5 ✅ Fixed: (1) partial-fetch starvation inversion — `touch_company` was still
  called on a truncated board, inverting stalest-first; now gated on
  `full_fetch = not partial_fetch and not stopped_early`. (2) unbounded Phase-2
  enrichment room — `_enrich_room = max(0, budget - embeds_used - len(pending))`.
  (3) false-green completion log — `run_status` tracked through try/except/finally.
  (4) flapping-provider per-job-fallback gap — total-failure ceiling
  (`2 * _PER_JOB_FALLBACK_ABORT`) on top of the consecutive one. (5) `_refresh_watchlist`
  defence-in-depth check extended from workday-only to all ATS (+ test
  `test_refresh_skips_path_breaking_slug_for_any_ats`). `pytest`: 612 green.
- F6 ✅ `docs/ROADMAP-CURRENT.md` Round 6 section written (one row per sprint +
  backlog + handover/PR-split recommendation). D1 marker flipped above.
