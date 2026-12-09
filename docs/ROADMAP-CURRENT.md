# Current roadmap (living checklist — update status as work lands)

> Purpose: survives any assistant-session loss. Historical plans: `../IMPROVEMENT_PLAN.md`,
> `../PARALLEL_INGEST_PLAN.md`. Update the Status column in the same change that lands the work.

## Upstream PR #2 merge + docs refresh — 2026-12-09

| ID | Finding | Status |
|----|---------|--------|
| M1 | Merge upstream `main` (PR #2, auth0-supabase-hosting) with `--no-ff`; every upstream commit is an ancestor of `main`; no file deleted on either side. Two spec-doc conflicts kept the fork's wording (no personal paths) | ✅ done |
| M2 | `check_api_docs.py` read `app.routes`, which on current FastAPI holds an included router as one path-less entry, so `/api/admin/*` was invisible to the gate. Now reads `app.openapi()["paths"]`; regression test in `test_routes_registered.py` | ✅ done |
| M3 | `docs/api.md` is a hand-written endpoint table again (upstream's, updated to every live route), with the Swagger pointer kept and the drift gate passing | ✅ done |
| M5 | Fresh install with latest deps could not start: `weaviate-client` 4.25 refuses Weaviate < 1.32 and docker-compose runs 1.27.27. Pinned `weaviate-client<4.25`; trip-wire `test_weaviate_compat.py`; see `KNOWN_ADVISORIES.md` | ✅ done |
| M6 | Review follow-ups: route-baseline test reads OpenAPI and now covers `/api/admin/*`; doc drift fixed in CLAUDE.md/AGENTS.md, README, architecture diagram, api-notes, check_api_docs text; api.md rows corrected (which routes are admin-gated, `target_min`, refresh body) | ✅ done |
| M7 | **MAJOR KNOWN ISSUE** — `/api/search/run`, `/api/enrich/run` and `/api/companies*` writes are not admin-gated (any hosted user can spend shared quota); see [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) | ⏳ open — blocks hosting |
| M8 | `check_api_docs` checks paths, not HTTP methods; lift the `weaviate-client<4.25` pin via export → compose 1.32+ → import | ⏳ open |
| M4 | Docs refreshed against code: configuration (hosting env table, `INGEST_FETCH_WORKERS`/`ENRICH_WORKERS`/`INGEST_WRITE_PACE_SECONDS`, `EMBED_DAILY_BUDGET` code default 900), data-and-storage (Postgres + Supabase Storage), sources (26 adapters, default on/off), user guide (verdict/score, H-1B), README, pre-deployment checklist (Auth0/Postgres/Storage built), api-notes (admin router is always mounted) | ✅ done |

## Sources tooling crash-safe validate cache (phase 5) — 2026-12-06

| ID | Finding | Status |
|----|---------|--------|
| P5a | `validate_candidates` appends each non-`unknown` probe to the validate JSONL as soon as it finishes (not after the whole pool drains) so Ctrl-C / crash / sleep leave a usable `--resume` cache | ✅ done |
| P5b | Final `live` / report rows / counters stay sorted by `(ats, slug, region, site)` — byte-identical for `workers=1` vs `workers=4` | ✅ done |
| P5c | Audit: `validate_sources.py` already appends per probe under the JSONL lock; extract parse/detect already persist per CSV row immediately | ✅ done |

Regression suite: `backend/tests/test_sources_phase5_crash_cache.py`.

## Sources tooling council round-2 (phase 7) — 2026-12-06

| ID | Finding | Status |
|----|---------|--------|
| P7-1..13 | Workday locale parse; careers-page URL parse/detect; `fetch_failed` + detect cache `outcome`; polite careers fetch; `--apply` live re-probe; Workday transient-only fail streak; merge/dedupe identity; wrong_slug variant policy; per-row CSV resilience; append lock re-read; staffing/title + blocklist; validate dry-run matcher + prescreen status; labels/check.sh path-segment marker anchor | ✅ done |

Regression suite: `backend/tests/test_sources_council_phase7.py` (+ updates to probe/ats_parse tests).

## Sources tooling determinism + path hygiene (phase 4) — 2026-12-06

| ID | Finding | Status |
|----|---------|--------|
| D1 | `--reverify-sample` seeded (`--seed` default 20261206); sorted population; record seed/N/sampled/agreement; skip non-bare slugs as `reverify_skipped_unsupported` | ✅ done |
| D2 | Validation/import output stable by `(ats, slug, region, site)` regardless of `--workers` / thread completion | ✅ done |
| D3 | CSV `source_file` repo-relative; Apply `removed_dead` sums both YAML files | ✅ done |
| D4 | Reports/caches store repo-relative paths (no absolute home paths) | ✅ done |
| D5 | Tracked-file ban on session-tag prefixes + absolute home paths (`scripts/check.sh` + pytest; patterns assembled at runtime so the literals never sit in-repo) | ✅ done |

Regression suite: `backend/tests/test_sources_phase4_determinism.py`.

## Sources tooling council fix-up (phase 3) — 2026-12-06

Three-reviewer council (Grok 4.7 / 4.5 / Composer 2.5) on phase-1/2 validate+extract code.
Regression suite: `backend/tests/test_sources_council_phase3.py` (30 tests).

| ID | Finding | Status |
|----|---------|--------|
| C1 | `unknown` vs `dead`; `--apply` removes only `dead`; `--retry-unknown`; never cache unknown as final | ✅ done |
| C2 | Prescreen `is_known_dead` = 404/410 only; configured sources always live-reprobed before apply | ✅ done |
| C3 | wrong_slug only after 404; variant needs ≥1 job; SR case preserved; plain-string fixes | ✅ done |
| C4 | Workday identity `(tenant, region, site)` across apply/dedupe/cache/append/export | ✅ done |
| H1 | Atomic writes + lockfile; preserve top-level keys + entry fields | ✅ done |
| H2 | SSRF-safe careers fetch (scheme/IP/redirects/byte cap) | ✅ done |
| H3 | Greenhouse embed `for=`; Workday unanchored HTML; subdomain URL boundaries | ✅ done |
| H4 | Staffing word-boundary / token matching (no Hayes/Invitae FPs) | ✅ done |
| M1–M9 | dry-run plan, shared case keys, JSONL/Workday locks + domain pacing, safe_yaml private dumper, CSV robustness, Greenhouse host unify, validate_sources path/block edits, login path segments, within-row dedupe | ✅ done |

## In-flight round (structured profile + UX + health) — 2026-07-13

| # | Item | Status |
|---|------|--------|
| 1 | Backend structured resume: typed models (JSON-Resume-aligned), `parse_structured_resume`, `compose_resume_text_from_structured`, PUT sync, `POST /profiles/{id}/structure`, `POST /profiles/{id}/polish`, tests | ✅ done |
| 2 | Frontend structured section cards: Education grouped per school, Experience per role (dates+duration+bullets), Projects (tech pills + links), Certifications, Skills as per-category pills, custom sections; master-detail edit modals | ✅ done |
| 3 | AI bullet polish with per-bullet diff + accept/reject in Experience/Projects editors (1 LLM call per use) | ✅ done |
| 4 | First-run UX: For You onboarding hero (3 steps + upload CTA), Discover empty-DB guidance | ✅ done |
| 5 | LLM key auto-fallback (`LLM_PROVIDER=nvidia` with no NVIDIA key → DeepSeek) + `GET /api/health` + AppShell banner with exact fix instructions + run.sh preflight wording | ✅ done |
| 6 | Docs pass: user-guide (structured editing, polish, onboarding, tailor gate), architecture (structured data flow), configuration/README key matrix, api.md new endpoints | ✅ done |
| 7 | CONTRIBUTING.md: enforced documentation & code-style rules | ✅ done |

## Round 2 (taxonomy, performance, intuitiveness, backlog) — 2026-07-13

| # | Item | Status |
|---|------|--------|
| 1 | Resume taxonomy: first-class **Publications** + **Achievements** entries (papers/DOI vs awards vs licenses vs custom), routing rules in the parse prompt, new cards + editors | ✅ done |
| 2 | **Latency**: verdict memo cache (+ invalidation on ingest), semantic-score TTL cache, `_same_skill`/`canonicalize`/`_plain_text` memoization, eligibility whole-text fast path, facet skip on candidate window → **cold 22.8s → 3.0s, warm 6.3s → 0.5-1.1s** | ✅ done |
| 3 | Matching accuracy: umbrella-skill implications (computer vision/RL/transfer learning/ETL/MLOps…), 18 new aliases | ✅ done |
| 4 | Intuitiveness: "How JobScout works" help modal (loop, tabs, badges, buttons, privacy), Discover-without-profile guidance strip | ✅ done |
| 5 | Backlog: applied-jobs importer (markdown table → mark applied), recommendation ceiling 200 → 500, +10 live-probed sponsor-heavy boards | ✅ done |
| 6 | **LLM failover for ALL tasks** (was enrichment-only): shared `chat_json` — deep match, resume parse/structure, polish, tailoring now fall back NVIDIA→DeepSeek on 429/missing key | ✅ done |
| 7 | Deferred: "new since last visit" pill, auto deep-match top-N (opt-in), precomputed feeds | → resolved in Round 3 (pill ✅ shipped; auto deep-match + precomputed feeds ❌ deliberate won't-do) |

## Round 3 (resume library, seed, UX polish, backlog) — 2026-07-13

| # | Item | Status |
|---|------|--------|
| 1 | **Action clarity**: sidebar primary button explains itself — "Get latest jobs" (no profile, generic keywords) vs "Find profile matches" (targeted + gated; fixed label so a long profile name never overflows the sidebar), with helper copy in sidebar, mobile drawer, and Help modal | ✅ done |
| 2 | **Text-overflow policy**: 3-way rule (wrap & grow / truncate-with-reveal / nowrap) in `CONTRIBUTING.md`; section headers wrap instead of clipping; `Bullets` no longer caps the user's own resume; `title=` reveals added to legitimate chrome truncations | ✅ done |
| 3 | **Resume library**: many resumes per profile, one Active drives matching. `resumes` table + `ResumeRecord`; upload/list/activate/rename/download/delete endpoints; lazy adoption of pre-library uploads; Profile "Resumes" card; 6 tests | ✅ done |
| 4 | **Tailored-resume library**: `tailored_resumes` catalog upserted on each build; `GET …/tailored` list; dated download filename (no ~/Downloads collisions); Profile "Tailored resumes" card | ✅ done |
| 5 | **First-run seed (live, not committed)**: bounded one-time background ingest over keyless sources when the index is empty + embedding key present + unseeded; `seeded_at` marker; `health.seeding` + AppShell banner; 8 tests | ✅ done |
| 6 | **Retention**: `prune_stale_jobs` at end of each ingest (reuses `purge_older_than`), `retention_days=60` (> `GHOST_STALE_DAYS=45`, so a job is ghost-flagged before removal) — freshness stays a live window | ✅ done |
| 7 | **New since last visit**: For You pill counting jobs ingested after the last visit (localStorage — local single-user tool, no backend write per view); toggles a "new only" view | ✅ done |
| 8 | Docs + diagrams (this round): resume-library lifecycle, tailoring gate, first-run seed; api/data-and-storage/user-guide/architecture updates | ✅ done |
| 9 | **Deep-match top N button** (For You): one click batches the existing single deep-match over the top 10 with a 3-wide client pool; results cached by `['deep', job, profile]` and shown as AI-verdict badges on cards + in the detail pane. Reuses server-side deep cache (re-runs free). No new backend route | ✅ done |
| 10 | **Progressive batches + AI re-rank** (For You): each click analyzes the next 10 un-analyzed matches (button shows how many are left) and **tiered-re-ranks** the whole analyzed set (apply → borderline → un-analyzed → skip, AI score within tiers) on completion; "Ranked by AI ✕" chip reverts to server order. `useDeepResults` (`useQueries`) is the reactive single source of truth. Badges cross into Discover; trigger stays For-You-only. Client-only | ✅ done |
| 11 | **Rename reliability + name sync + audit fixes**: profile rename pins the viewed profile (label re-sort could flip the panel to a duplicate-label look-alike → "rename didn't work"); Enter+blur double-commit guarded; rename errors surfaced inline; default-ON "Also rename active resume" checkbox syncs names (extension preserved); resume download restores the real suffix after a display rename; profile delete removes its `data/resumes/{id}/` dir; GET→PUT round trips can no longer recompose (corrupt) the lossless `resume_text` | ✅ done |
| 12 | **Toggle fix + auto-dedupe + AI suggest**: toggle knobs anchored (`left-0` missing in ToggleRow + FilterBar → knob rendered past the track); every name-creation/rename point auto-suffixes collisions ("name (2)") with an inline "saved as" note; `POST /profiles/{id}/suggest` — add-only AI suggestions for interests / avoid role types / avoid domains / target roles / skills, surfaced as accept-chips in the tag editors. Bullet polish stays whole-entry with per-bullet accept (per-bullet buttons = N AI calls + clutter — considered, rejected) | ✅ done |
| 13 | **Tailoring 429 → shared failover**: the resume planner (`tailor.py`) was the ONE LLM call still hitting the provider directly (no 429 failover/circuit breaker); routed through `enrich.chat_json` so it inherits NVIDIA→DeepSeek fallback like every other task. Also: profile-switcher redesigned as a proper anchored dropdown control (Build 11 regression). Requires a second provider key for the fallback to engage | ✅ done |
| 14 | **Per-job deep/tailor correctness + persistence**: fixed detail-pane cross-job state leak (`key={jobId}` — was showing the last job's deep/tailor result for EVERY job); deep-match now **persisted** to DuckDB (`deep_match_cache`, fingerprint-keyed) so a score survives restart, is never re-billed, and auto-clears when the resume/profile changes; `POST /deep-results` rehydrates badges on load with no spend; profile mutations drop the `['deep']` cache; detail pane surfaces an already-built tailored DOCX ("Download · built {date}"). One profile ↔ multiple resumes confirmed as the model (public signup would add a user-account layer — future) | ✅ done |
| 15 | **Deep/tailor detail-pane polish**: Deep-match & Tailor buttons **disable when a current result exists** ("Deep-matched ✓" / "Tailored ✓") and auto-re-enable ("Re-tailor") when the resume/profile changes (`TailoredResumeRecord` gains `filename` + `fingerprint`; `/tailored` returns `up_to_date`); tailored download line shows the filename; deep result shows a "re-run only if your resume changes" hint; resume uploads/deletes now `setQueryData` for **instant** UI (no reload — the upload's LLM parse made invalidate-only feel stale); HelpModal explains profile vs resume vs tailored | ✅ done |

## Round 4 (tailored-filename, which-profile-to-tailor, multi-tenancy seam) — 2026-07-14

| # | Item | Status |
|---|------|--------|
| 1 | **Tailored filename = single source of truth + editable** (Build 19): download now reads the STORED `record.filename` (was recomputing + ignoring renames); new `PATCH /profiles/{id}/tailored/{job_id}` (auto-`.docx`, sibling-dedup); inline rename in the Tailored resumes card (pencil → input → one-commit guard + "saved as" note). Architecture kept: profiles → resumes (one active) → tailored per (profile, job) | ✅ done |
| 2 | **"Which profile do I tailor with?"** (Build 20): new `GET /jobs/{job_id}/profile-fits` (deterministic `score_verdict`, **no LLM**) → each profile's fit %; detail pane gains a **"Tailor as [Profile ▾]"** selector defaulting to the **best-fit** profile for THIS job (hidden with <2 profiles), routing both the tailor action and the already-tailored lookup through the choice; a subtle **better-fit nudge** ("X fits this job better · Set active") when another profile beats the active one by ≥10 pts. HelpModal answers it | ✅ done |
| 3 | **Multi-tenancy seam — leak-proof by construction, no auth yet** (Build 21): `user_id` on `UserProfile`/`SavedSearch` (legacy empty → local user, stamped on upsert); `api/deps.py` (`current_user_id` = the ONE auth drop-in, `effective_owner`, `require_admin`); a single `enforce_profile_ownership` HTTP middleware guards all 24 profile-scoped routes with **404 (not 403)** so the whole IDOR class is impossible; list endpoints + saved-search seen/delete scoped to the caller; global-write routes (`PUT /settings`, `/maintenance/*`, `/scheduler`, `/sources/overrides`) admin-gated (open locally, 403 when hosting). New `docs/multi-tenancy.md` (data split diagram, leak table, Postgres/quota notes). 14 tenancy tests | ✅ done |

## Round 5 (pipeline analytics) — 2026-07-16

| # | Item | Status |
|---|------|--------|
| 1 | **Application funnel analytics** (ApplyRyt-inspired): `PipelineAnalytics.from_entries` (pure, testable) rolls the pipeline into total applications, response/screening/interview/offer rates, and a per-source (Direct vs Discovery) conversion table. Embedded in `GET /api/profiles/{id}/pipeline` (`analytics` key), computed over ALL rows incl. jobs aged out of the index. Frontend: `PipelineStats` KPI tiles + per-source table above the tracker (stat tiles, no chart). 7 tests; api/user-guide docs. Single-status store → "reached" rates are a documented conservative floor; response rate is exact | ✅ done |

> Reviewed applyryt.com for feature ideas. Its other pillars already existed: per-role resume tailoring
> (`tailor.py` + tailored library), career-pages-only sourcing + **Direct sources** filter
> (`build_filters(direct_sources_only=)`, JobCard badge), daily qualified shortlist (`routine_shortlist`),
> qualification matching (`verdict`/`deep_match`/`eligibility`). "Apply on your behalf" is out of scope —
> auto-submitting to career pages conflicts with the compliance stance. Only the funnel analytics was a
> genuine gap.

## Round 6 (LaTeX resume engine + AI-reduction metrics + dashboards) — 2026-07-16

Design spec: `superpowers/specs/2026-07-16-resume-generation-metrics-dashboards-design.md`.

| # | Item | Status |
|---|------|--------|
| 1 | **AI-reduction metric suite** (`resume_metrics.py`): lightweight pure-Python port of the research `metrics_advanced.py` — readability/lexical/character/structure/function-word/repetition/buzzword families + composite AI-risk (`compute_metrics`/`ai_risk`/`delta`). No torch/spaCy/sentence-transformers; `textstat`/`nltk` optional & graceful. 10 tests | ✅ done |
| 2 | **LaTeX generation engine** (`latex_tailor.py`, default `settings.tailor_engine="latex"`): multi-candidate — LLM writes a canonical-constrained content plan from the profile's OWN resume; deterministic escaped injection into a bundled template (never model-authored LaTeX); xelatex **PDF** + pandoc **DOCX**; warn-only fabrication audit; before/after metrics. `tailor.py` dispatches; `node` engine kept as opt-in. 20 tests incl. a real xelatex+pandoc build (gated on toolchain) | ✅ done |
| 3 | **Model/DB/API**: `TailoredResumeRecord` gains engine/pdf_filename/metrics_json/ai_risk_after (JSON-blob table → no migration); `get_tailored`; routes `POST /tailor` returns metrics+pdf_url, `GET …/tailored/{job}/pdf`, `…/metrics`, `GET …/dashboard` (candidate roll-up). All under the ownership middleware | ✅ done |
| 4 | **Native React dashboards**: `AiRing` (status-band donut), `JobDashboard` (per-job: before→after humanization rings + top metric deltas + audit warnings, in the detail pane), `CandidateDashboard` (Profile tab: tailored resumes w/ humanization score + PDF/DOCX + pipeline funnel via exported `PipelineStats`). dataviz-styled | ✅ done |
| 5 | Docs: api/architecture(mermaid)/configuration/user-guide + `metrics` optional extra in pyproject | ✅ done |

> Ideas ported from the personal `Resume - Data/` toolkit. Realization choices vs the raw toolkit:
> (a) LLM emits structured JSON, not raw LaTeX — deterministic render removes compile/injection fragility
> and makes the audit tractable (the strongest form of the spec's "constrain the template surface");
> (b) dashboards are native React fed by metrics JSON, not the raw `report_helpers.py` HTML;
> (c) personas dropped (multi-candidate: each profile is the candidate); (d) audit is warn-only.
> "Apply on your behalf" remains out of scope (compliance).

## Round 7 (Auth0 + Supabase hosting) — 2026-07-16

Design spec: `superpowers/specs/2026-07-16-auth0-supabase-hosting-design.md`. Mirrors a prior
Auth0 + Supabase setup (Auth0 = identity, Supabase = data). All env-gated → local behavior unchanged when unset.

| # | Item | Status |
|---|------|--------|
| 1 | **Auth0 identity** (Phase 1): `auth/auth0.py` (PyJWT + JWKS, RS256, iss/aud); `api/deps.current_user_id` verifies the Bearer token + resolves/auto-provisions the `users` row (`sub`→`email`), `require_auth`→401, local fallback when unconfigured. Frontend `@auth0/auth0-react` provider + login gate + `apiFetch` bearer + `UserMenu`. 12 tests | ✅ done |
| 2 | **Supabase Postgres** (Phase 2): `PostgresRelationalStore` subclasses `DuckDBRelationalStore` and swaps only the connection for a psycopg-pool adapter that mimics DuckDB's `execute().fetchall()` + translates `?`→`%s` — reuses all ~50 method bodies verbatim (zero risk to the DuckDB suite). Null lock (pool is thread-safe) → real concurrency. `make_relational_store` picks Postgres on `DATABASE_URL`/`SUPABASE_DB_URL`, DuckDB otherwise. `migrate_duckdb_to_postgres.py`. **6 integration tests against real Postgres 16 in Docker** | ✅ done |
| 3 | **Supabase Storage** (Phase 3): `SupabaseBlobStore` (Storage REST via httpx, service key); `make_blob_store` picks it when configured. Tailor writes + all 4 download routes route through the `BlobStore` seam (`_serve_file`: FileResponse local / streamed bytes remote). 7 tests (httpx mocked) | ✅ done |
| 4 | Docs: new `docs/auth-and-hosting.md` (setup walkthrough + config matrix + mermaid); configuration/architecture/multi-tenancy updates; `env.example` + `frontend/.env.example` | ✅ done |

> Realization notes vs the reference code: (a) Postgres via **direct psycopg SQL**, not
> supabase-py/PostgREST — JobScout's SQL is already Postgres-portable and its joins/aggregations
> don't fit PostgREST; (b) the store swaps the *connection*, not the method bodies, so one copy of the
> SQL stays guarded by the existing tests; (c) **no RLS** — app-level tenancy (`owned_profile`) is
> already leak-proof; (d) DuckDB kept as the local/test fallback (not deleted).
## Round 5 (reliability: shared rate limiter, cross-source fuzzy dedup) — 2026-09-08

| # | Item | Status |
|---|------|--------|
| 1 | **Per-company refresh (UI + API)**: `POST /api/companies/refresh` takes an optional `companies` list (slug or name, case-insensitive) to refresh one/a-few employers instead of the whole watchlist; Companies tab gained a checkbox per row + "select all" + a bulk "Refresh selected (N)" bar + a per-row "Refresh" button | ✅ done |
| 2 | **Workday 429 storm — root cause fixed**: `CompliantHttpClient`'s per-domain pacing was instance-scoped, so parallel Workday-tenant workers and parallel LLM-enrichment workers (`ENRICH_WORKERS`) each paced themselves to the limit independently against the same domain, letting N workers land N requests in one window. Pacing state (+ a new streak-based cooldown: 2 consecutive 429/503s on a domain → 60 s cooldown for every caller) is now class-level/shared, lock-protected. Code-review (Standards+Spec axes) caught a second half of the same bug: the retry loop's own per-attempt backoff (2s→8s→32s) never re-checked the shared cooldown mid-retry, so a thread already backing off from its own 429 could still land one more request during the exact burst the cooldown exists to suppress — fixed (`_cooldown_remaining`, backoff now `max(jitter, cooldown_remaining)`). Web research (industry practice for thread-safe per-domain limiters) confirmed the design and surfaced one more real gap: no jitter on the fixed backoff schedule meant several threads that 429'd in the same instant would all retry in the same instant again — added full jitter (`random.uniform(0, backoff_secs)`) on top of the cooldown floor. 6 new tests (`test_http_rate_limit.py`) | ✅ done |
| 3 | **Cross-source fuzzy job dedup**: `query_service._dedupe_jobs` already grouped exact normalized company+title (`also_on`/`duplicate_count`, wired into `JobCard`'s "+N" badge) — upgraded title matching to a fuzzy ratio (`difflib`, 0.90 threshold, matching `skills.py`'s existing convention) within an exact-matched company, so phrasing variants across sources ("Sr." vs "Senior") collapse too. Company match stays exact (never fuzzy) so two real companies never merge. 2 new tests | ✅ done |
| 5 | **Dedup DoS-hardening**: `SequenceMatcher.ratio()` is worst-case O(n·m) in string length; `Job.title` has no `max_length` and comes from scraped sources this process doesn't control, so a pathological title could make one dedupe pass expensive. Capped the fuzzy-compare length (`_TITLE_FUZZY_COMPARE_CAP = 200`) — no real job title is remotely this long, so no behavior change for real data | ✅ done |
| 4 | **Audited apply-tracking / resume match-scoring / in-app new-match notifications** — all three were already fully built end-to-end (`user_job_state` + `/api/profiles/{id}/job-state`, `deep_match.py` + `/api/deep-match`, `SavedSearch.new_count` + `TopNav`'s aggregate badge). No rebuild needed; corrected an earlier session recommendation that suggested building these from scratch | ✅ done |
| 6 | **Multi-lens review of Round 5 (6 parallel lenses: bug hunt, fixes-needed, updates/upgrades, optimization, SRE, QA) — found and fixed 2 real bugs the earlier code-review + council pass missed**: (a) the cooldown-remaining formula wrongly re-subtracted `elapsed` from a value already relative to `now` (`cooldown_until - now + delay - elapsed` instead of two independent floors `max(delay - elapsed, cooldown_until - now)`) — could compute `sleep_for=0` despite tens of seconds of active cooldown, once `elapsed` grew past `delay` (e.g. a worker asleep through its own multi-second backoff); (b) `httpx.RequestError` (timeouts/connection errors) never fed the shared streak/cooldown — only actual 429/503 *responses* did, so a domain failing by timeout instead of by 429 never triggered the cooldown that exists for exactly that overload scenario. Also closed a length-cap bypass (the `==` fast-path in title clustering ran on uncapped strings) and added a real multi-threaded race test (`threading.Barrier`) — the existing tests only proved sequential correctness, not the actual concurrent race the slot-reservation logic exists to close. 5 new tests | ✅ done |

### Deliberate won't-do (with reasons)
- **User-level "For You" (union across all profiles)** — ❌ dropped. The recommended model is **one
  profile + many resumes**, so a cross-profile union feed is unnecessary. Multi-profile capability stays
  in the code; For You remains scoped to the active profile, Discover shows all roles.
- **Unify tailoring → the editable profile sections** — ⏸ deferred (not won't-do). Today matching/
  deep-match read the editable profile; tailoring builds from the toolkit's verified `canonical.json` with
  a no-fabrication audit. Making tailoring read the editable (AI-polishable) profile would trade away that
  audit, so it's a future decision, not a current change.
- **Committed job seed ("ship the past 7 days")** — ❌. Jobs are the most perishable data in the app; a
  committed snapshot is stale on the next clone (the exact "ghost risk" the product warns about) and
  saves no setup cost (every job still needs a Gemini embedding). The live first-run seed + retention
  keep the window fresh instead. Zero-quota local dev/demo is served by the existing
  `jobscout.backup` export/import (a real index with vectors), so no separate dev-seed fixture was added.
- **Auto deep-match of For You top N** — shipped as a **manual button** instead (Round 3 #9). Auto-on-
  every-load silently bills LLM quota per page view; a button gives the same "analyze my top matches in
  one click" value while leaving the *when* to the user. Not built as an always-on toggle.
- **Precomputed feeds / raising the ceiling** — ❌ unnecessary. For You is 0.5–3s with a 500 ceiling; a
  precompute layer would add cache-invalidation complexity for no user-visible gain.
- **Handshake / Wellfound / BuiltIn sources** — ❌ not viable (school SSO / anti-bot / no public API).
  The compliant lever is more curated ATS boards (10 added last round).
- **`users` table + OAuth now** — ❌ deferred (YAGNI). Without an identity provider nothing reads a users
  table, so it's speculative. The tenancy *seam* (Round 4 #3) makes leakage impossible today; the users
  table + provider get built together when login is wired — `docs/multi-tenancy.md` marks the exact spot.
- **Postgres migration** — ❌ not now. DuckDB (embedded, single-writer) is right for the single local
  user; a real multi-user deployment moves the relational store to Postgres. Documented, not built.

## Round 6 (resolve every open Round 5 multi-lens finding + the API-docs council verdict) — 2026-09-10

Planned with `/wayfinder` (map: `docs/ROUND6-PLAN.md`); design forks decided by `/llm-council`;
`/multi-lens-review` + `/code-review` after each sprint and once more on the whole diff.

| Sprint | Item | Status |
|--------|------|--------|
| A | **Refresh-pipeline reliability**: budget early-stop restored under parallel fetch (embed-free lifecycle bookkeeping split out of the budget `break`; bounded generator drain in `_fetch_ats` via `raw_cap = max(budget*4, 200)` + `_FETCH_ATS_DEADLINE_S` wall-clock cap; stalest-first watchlist ordering so a budget-limited refresh rotates coverage; `partial`-fetch flag gates `touch_company` so a truncated board can't starve the tail). Batch-embed blast radius contained: non-quota `embed_jobs_batch` failure now falls back to per-job embed, dropping only the job(s) that raise, with `job_id`+title logged; per-job loop aborts after `_PER_JOB_FALLBACK_ABORT = 5` consecutive failures (provider outage ≠ one bad job); quota path still aborts the whole run. Company network-safety validation moved off the Pydantic model (it fired on every DuckDB-row hydration and could crash `list_companies()`/refresh on a legacy row) into `validate_company_network_safety()`, called at the `POST /api/companies` boundary **and** as defence-in-depth in `_refresh_watchlist` before any slug/region/site drives an outbound host/path (both ATS branches). ~10 accumulated ruff/mypy fixes cleared. | ✅ done |
| B | **Concurrency test coverage** for the parallelism shipped in Round 5: Workday multi-tenant path (`threading.Barrier` proves real concurrency, per-tenant `CompliantHttpClient.close()` once each, one failing tenant isolated not fatal, `results_wanted` cap across interleaved futures); parallel enrichment (out-of-order completion never cross-applies, results attributed by `id(job)` not the collision-prone `job_id` hash, `_EMBED_BATCH_SIZE` boundary N-1/N/N+5). `_EMBED_BATCH_SIZE` hoisted to one module constant. | ✅ done |
| C | **Accessibility (WCAG 2.2 AA)** on `CompaniesPanel` + `AddToWatchlistModal`: every async status surface is a persistent `role="status"`/`aria-live` container (mounting text into a fresh live region doesn't reliably announce); focus captured on modal mount + restored to opener on unmount + Escape handler; Discover panel `aria-expanded`/`aria-controls` + focus moves in on open and back to trigger on close; select-all uses the DOM `.indeterminate` prop (not the disallowed `aria-checked="mixed"` on a native checkbox); the WCAG-2.2.1-violating `setTimeout(onClose, 1400)` modal auto-close removed (banner stays, Cancel relabels to "Close" and takes focus). | ✅ done |
| D | **API-docs restructure** (Round 5 council verdict — the hand-maintained 125-line `docs/api.md` endpoint table drifted): `api.md` → 18-line pointer to Swagger `/docs`; cross-cutting rationale only (auth model, cost/quota, route ordering, lifecycle) → new `docs/api-notes.md` (51 lines, no endpoint table); every route given a WHY-where-non-obvious docstring; new `scripts/check_api_docs.py` fails the build if either doc names an `/api/...` path the app no longer serves (side-effect-free app import, path-param normalised, whitespace collapsed), wired into `scripts/check.sh`. | ✅ done |
| E | **Adapter de-duplication**: the identical per-keyword fetch-dedup-stop loop in `adzuna.py` / `jobicy.py` / `remotive.py` extracted to `adapters/base.py::paginate_by_query`. Fixed a pre-existing under-delivery bug surfaced by the extraction — the inner `_search_one_*` capped raw yields at `results_wanted`, so uniques deeper in an already-fetched single-request response never surfaced on overlapping terms (fixed for jobicy + remotive; adzuna's `results_wanted` bounds real API pagination so left as-is). `ACADEMIC_TIER1_TITLES` FE/BE drift now caught by a cross-check test rather than a new endpoint. | ✅ done |
| F | **Whole-effort final round**: `/code-review` (Standards + Spec) + `/multi-lens-review` (bug-hunt, fixes-needed, updates, optimization, SRE) + `/llm-council` on the entire ~48-file diff. Found + fixed 4 cross-sprint bugs — partial-fetch starvation inversion (`touch_company` was still called on a truncated board), unbounded Phase-2 enrichment room, false-green completion log, flapping-provider per-job-fallback gap — plus the `_refresh_watchlist` defence-in-depth check extended from the workday-only branch to all ATS. **Also root-caused the `scripts/check.sh` "hang after pytest"** (earlier hand-waved as a shell quirk — that was wrong): the `client` test fixture's empty in-memory DB always looked "first-run", so with a `GOOGLE_API_KEY` in the env every such test spawned `api/main._seed_worker` → real `_run_ingestion` → a non-daemon `ThreadPoolExecutor` of live ATS adapters parked in the rate-limiter's `time.sleep`, blocking interpreter exit. Fixed in `backend/tests/conftest.py`: autouse `_no_first_run_seed` (forces `seed_on_first_run=False`) + autouse `_block_real_network` (any test hitting the real network now fails loudly by name). `scripts/check.sh` now completes clean end to end (~1s exit after "612 passed", was: never); 612 backend tests green; ruff / mypy / `tsc --noEmit` / `vite build` / api-docs-drift green. | ✅ done |

### Round 6 backlog (found, deliberately not fixed)
- ~~`_flush_pending` / `_flush_pending_embeds` are ~60-line near-duplicates~~ — **RESOLVED, Round 8
  Sprint 1.**
- ~~`_careers_url` is duplicated~~ — **RESOLVED, Round 8 Sprint 2.**
- **Prod: first-run seed shutdown blast radius** — **partially addressed, Round 8 Sprint 3**: shutdown
  mid-seed now logs a warning instead of silently delaying; the underlying non-daemon
  `ThreadPoolExecutor`-inside-a-daemon-thread structure is unchanged (real cancellation plumbing was
  judged disproportionate for a bounded, rare delay — see Round 8 notes). Still open if it ever becomes
  a real (not theoretical) pain.

### Handover / PR-split recommendation (Round 6)
Round 6 sits on an **un-pushed local branch** — the maintainer opens PRs (`CONTRIBUTING.md`), the
assistant does not. `/llm-council` (5 advisors) on PR-readiness converged:
- **The code is ready; mergeability is the risk.** A/B/C/E are low-controversy (bug fixes, tests,
  a11y, DRY). Hand them over.
- **Split D out as its own PR** — it's a judgment call (delete the hand-written endpoint table + add
  a build-breaking gate), not a fix; it deserves its own yes/no and its gate must land in the *same*
  PR as the doc change it guards.
- **Split A into three**: (1) ingestion reliability fixes, (2) the Company-validator move (carry the
  legacy-row-hydration rationale), (3) the ~10 scattered ruff/mypy fixes.
- **Dependency order**: E's `paginate_by_query` in `adapters/base.py` lands before B's adapter tests
  that may lean on it.
- **Map each of the 4 final-round cross-sprint fixes to the PR it belongs in** — a naive per-sprint
  split orphans them.
- **`scripts/check.sh` combined hang** — RESOLVED in the final round. It was a real test-fixture bug
  (first-run seed thread spawning a non-daemon adapter pool that blocked interpreter exit), not the
  shell/`eval` quirk it was first attributed to. Fixed in `backend/tests/conftest.py`; the script now
  runs clean end to end. The PR carrying the `conftest.py` change should land before or with any PR
  whose CI runs the full `check.sh`.

## Round 7 (clear every advisory warning left in the `check.sh` build log) — 2026-09-10

Planned with `/wayfinder` (`docs/ROUND7-PLAN.md`); each sprint reviewed with
`/multi-lens-review` + `/code-review` + `/llm-council`, plus a whole-effort final
round. Goal: every warning either fixed at source or formally rejected with a
written decision + an auto-reopening trip-wire — no warning merely silenced.

| Sprint | Item | Status |
|--------|------|--------|
| 1 · Frontend-Bundle-Composition-Audit-And-Chunk-Split | Bundle audit (`vite-bundle-visualizer`) → no accidental bloat, 165 kB gzip is ordinary. Added `build.rollupOptions.output.manualChunks` (function form; `react-vendor` / `query-vendor` / `sanitize`→`vendor` / `icons-vendor` / `vendor` fallback) → 6 chunks, largest 213 kB raw, total gzip unchanged, Vite's 500 kB advisory gone at source (limit NOT raised). Tried a per-icon `@phosphor-icons` barrel — measured zero effect, reverted. `React.lazy` route-splitting deliberately skipped (no heavy rarely-used view; opened-once app). | ✅ done |
| 2 · Gemini-SDK-Upgrade-With-Embedding-Dimension-Lock | `google-genai` 2.16.0 → 2.22.0 (latest) + lock re-pin (`anyio`/`google-auth`/`websockets` transitive). The `_UnionGenericAlias` deprecation is still in 2.22.0 — genuinely upstream — so: scoped `filterwarnings` ignore + `docs/KNOWN_ADVISORIES.md` entry (hard deadline: Python 3.16) + a reverse-canary test that fails when upstream drops the import. **New embedding-dimension lock:** `embed.EMBED_DIM = 3072` + `EmbeddingDimensionError`; `_embed_batch` raises it on any off-width (incl. empty) vector — the Weaviate `Job` collection is `Vectorizer.none()` and dimension-pinned by its first write. Ingestion catches it to **stop the run** (before the per-job "bad description" fallback); the search path lets it propagate so For You can't silently degrade to deterministic ranking. | ✅ done |
| 3 · Starlette-TestClient-httpx2-Adopt-Or-Document-Rejection | Facts: `httpx2` is real/released, silences the warning by mere presence (Starlette tries it first), pulls `httpx2` + `httpcore2` + `truststore`. Unanimous `/llm-council` verdict: **reject** — a 2nd HTTP + OS-trust-store TLS stack for a test-scaffolding-only string on a security-relevant project, zero functional gain; the app's own `CompliantHttpClient` never touches it. Scoped `filterwarnings` (category is `StarletteDeprecationWarning`, a `UserWarning` — not `DeprecationWarning`) + `KNOWN_ADVISORIES.md` section + a reverse-canary (subprocess `-W always` import) that fails when Starlette drops the `httpx` fallback. | ✅ done |
| F · Whole-effort final round | `/code-review` + `/multi-lens-review` (bug-hunt / fixes-needed / updates / SRE) + `/llm-council` + `/wayfinder` on the full diff. Found + fixed: a **MEDIUM** bug — the `_run_ingestion` dimension-error branch didn't set the stop flag / clear `pending`, so on a real dimension break the flush loop re-entered per remaining raw (log-spam + repeated calls to a broken endpoint); the `_refresh_watchlist` sibling already handled it right (the un-deduped `_flush_pending*` pair — a Round 6 backlog item — is where they drifted). Also: empty-vector response now raises `EmbeddingDimensionError` not a bare `RuntimeError`; two ingestion catch comments aligned; the "same-width model swap not covered" caveat trimmed out of the raised error string (kept in the code comment); `KNOWN_ADVISORIES.md` no longer references the untracked planning doc; `_import_warnings` → `_import_stderr`; a stale duplicate S2-T2 ticket block removed from the plan. 622 tests green; **build log now has zero warnings** (no `warnings summary` section at all). | ✅ done |

### Round 7 backlog / notes
- **`_flush_pending` / `_flush_pending_embeds` dedup is now higher priority.** Round 7's F3 review found
  a concrete drift bug (above) caused by hand-adding the same `except` branch to both copies. Still
  deferred (risky refactor), but it's actively costing correctness now, not just maintainability.
- **Same-width embedding-model swap is an accepted blind spot** — a different 3072-dim vector space
  passes the length guard and degrades similarity silently. Documented in the `EMBED_DIM` comment;
  catching it would need a stored model/space fingerprint. Out of scope.
- **Review-cadence meta-finding (all ~4 Round 7 councils, independently):** per-task + per-sprint full
  multi-agent review for advisory-warning cleanup on a solo pre-launch tool is disproportionate; a
  `KNOWN_ADVISORIES.md` + reviews triggered by *risk* (diff size, blast radius, touching the
  compliance-HTTP path or the vector index) would be the leaner equivalent. Recorded for **future**
  rounds; Round 7 itself ran the full cadence per the standing directive.
- **Handover:** Round 7 stacks on the same un-pushed branch as Rounds 5–6. Cleanly splittable as its
  own PR (~10 files, +~250 lines); nothing in it depends on the Round 6 split ordering. The
  `conftest.py` from Round 6 must still land first (it's what makes `check.sh` finish).

## Round 8 (clear the debt/correctness backlog Rounds 6–7 deferred) — 2026-09-12

Planned with `/wayfinder` (`docs/ROUND8-PLAN.md`); triggered by a stale-DuckDB-lock
dev-server failure that also exposed an unrelated store-leak bug. Reviewed with
`/multi-lens-review` + `/code-review` + `/llm-council` per sprint, plus an
independent whole-round final pass once the platform's spend limit (which forced
Sprint 1's review to be self-performed) cleared mid-round.

| Sprint | Item | Status |
|--------|------|--------|
| 1 · Ingestion-Flush-Path-Deduplication | `_flush_pending` / `_flush_pending_embeds` (~60-line near-duplicates that caused Round 7's MEDIUM bug) merged into shared `_embed_and_upsert` + `_per_job_fallback_embed` in `ingestion_service.py`; both original functions are now ~12-line wrappers. `/llm-council` (3 advisors, unanimous) picked a bare-tuple return over a dataclass/enum ("nobody branches on *which* stop reason — don't build the enum"). Net ≈ −100 lines. 16 new/direct tests. | ✅ done |
| 2 · Careers-URL-Builder-Unification | `services/registry.py` gains `careers_url_for(ats, slug, region=None, site=None)`, the union of two independently-hand-maintained copies that had drifted — **found a real bug in the process**: `api/main.py`'s copy used `careers.smartrecruiters.com`, not the adapter's actual `jobs.smartrecruiters.com`, and was missing `workable` entirely. `api/main.py` now imports the one implementation. 3 new tests, one per ATS cross-checked against each adapter's own base URL. | ✅ done |
| 3 · App-Startup-Teardown-And-Dev-Lock-Robustness | `api/main.py`'s `lifespan()` rewritten: a failure opening the 2nd store now closes the 1st before re-raising (fixes the observed Weaviate `Con004` leak); a `duckdb.IOException` mentioning "lock" becomes an actionable `RuntimeError` naming the fix; shutdown mid-first-run-seed now logs instead of delaying silently. Seed-pool cancellation plumbing scoped down as disproportionate for a bounded, rare delay (see backlog). | ✅ done |
| F · Whole-effort final round | Independent 2-agent review (bug-hunt+SRE, fixes-needed+code-review) across all 3 sprints together — genuine, not self-performed (the spend limit cleared mid-round). **Found + fixed 2 real MEDIUM bugs, both pre-existing and only now visible because Sprint 1/3 centralized the code they lived in**: (1) the batch-success and per-job upsert calls in the new shared embed/upsert path were unguarded — a single Weaviate/DuckDB write failure mid-batch left already-processed jobs stuck in `pending` to be silently re-embedded next flush, and in `_refresh_watchlist` could abort an entire multi-ATS refresh; now isolated (counted as a failure, never a stop). (2) the lifespan's `.close()` calls were bare — a close failure could mask the real startup error and skip closing the second store; new `_safe_close()` helper fixes both. 5 more tests. 640 tests green, all gates green. | ✅ done |

### Round 8 notes
- **The real lesson of this round**: de-duplication isn't just anti-drift insurance — putting two
  copies of unguarded, unreviewed code in one place is what made the F-review able to find (and fix,
  once) two bugs that had been sitting in both copies the whole time. Neither would have been worth a
  standalone audit; centralizing made them visible for free.
- **Scoped down, not skipped**: full process-level SIGTERM testing for the seed-shutdown case, and a
  short run-note doc — both real tickets, both judged disproportionate to their (bounded, rare) risk
  given the spend-limit constraint mid-round. Revisit if the seed-shutdown delay is ever reported as an
  actual production pain, not just a theoretical one.
- **Handover**: stacks on the same un-pushed branch as Rounds 5–7. `ingestion_service.py` is the
  riskiest file touched (embed/upsert core) — recommend its own focused PR/review pass separate from
  Sprints 2–3 (URL builder + lifespan), which are lower-risk and easily reviewed together.
- **RESOLVED (post-round, 2026-09-12): the `:8000`/`:8001` hand-sync is gone.** `scripts/run.sh`
  dynamically picks the backend port (prefers 8001, falls back to any free OS-assigned port if that's
  taken; `JOBSCOUT_API_PORT` still overrides outright) and writes it to `frontend/.env.local` as
  `VITE_API_PORT` (gitignored, dev-machine-local). `vite.config.ts` reads that for its proxy target
  instead of a hardcoded number — one source of truth instead of two files each hand-typing the same
  port and drifting apart, which is exactly what caused the recurring "UI loads with nothing working
  behind it" failures. Verified end to end: happy path (8001 free) and the busy-port fallback both
  exercised live, plus a `curl` through the Vite proxy to a real backend response. Weaviate's port
  (`:8080`, a long-running Docker container, `docker ps` confirms `jobscout-weaviate-1`) is deliberately
  left static — it's a stable background dependency the app connects OUT to, not the recurring
  dev-server conflict, and there's no compose file in this repo to parametrize it through.
- **New from per-sprint re-review**: `POST /api/companies` lets a Workday company be added with
  `region`/`site` omitted; `careers_url_for` then silently guesses `wd1`/`External` with no signal it's
  a guess, and `validate_company_network_safety` doesn't require them either. A real tenant on a
  different datacenter/site gets a wrong (possibly 404) careers link with no error anywhere. Pre-existing
  (Sprint 2 carried the same defaults forward, didn't introduce them); not fixed this round — flag it as
  a required field in that endpoint's validation, or surface "guessed URL" in the response.

## Round 9 (embed-budget waste reduction, ingestion instrumentation, live progress UI) — 2026-09-12

Planned with `/wayfinder` (`docs/ROUND9-PLAN.md`), per the user's own explicit sequencing call:
ship the assistant's own recommendations from a Round-8-era `/llm-council` first (Tranche A),
defer the user's originally-suggested items (more sources, a paid embedding tier, a personalized
re-ranker, real push notifications) to Round 10 once Tranche A produces real usage data (Tranche B).
Reviewed with `/multi-lens-review` per sprint (Sprint 2's design question went to `/llm-council`
instead, since it was a genuine judgment fork, not mechanical execution) plus a final whole-diff
`/multi-lens-review` pass (the two core lenses not yet run this round, plus a standards check).

| Sprint | Item | Status |
|--------|------|--------|
| 1 · Embed-Budget-And-Pre-Filter-Waste-Reduction | `embed_daily_budget` 500 → 900 (a deliberate 10% buffer under the real 1,000/day Gemini free-tier ceiling, not the full ceiling). New `WeaviateStore.find_by_company` + `_is_fuzzy_duplicate` catch cross-source reposts phrased differently (`compute_job_id` only catches an exact normalized match) BEFORE the embed call, in both `_run_ingestion` and `_refresh_watchlist`. New unconditional `_OBVIOUS_UNRELATED_TITLES` denylist (nursing/clinical/etc titles) for the no-profile ingestion path. Review (bug-hunt, fixes-needed) found and fixed 6 real issues: a fuzzy threshold safe for display-dedup (false positive = cosmetic) but unsafe for suppression (false positive = data loss) — "Senior Data Engineer" was colliding with "Senior Data Engineer II" — fixed with a separate, stricter suppression threshold; `find_by_company` matching CLOSED jobs, so a reopened role could be permanently suppressed — fixed with an `is_active` filter; a silently-swallowed exception; an unreachable profile carve-out; an ordering inconsistency between the two entry points; missing test coverage on the watchlist-refresh path. | ✅ done |
| 2 · Ingestion-Pipeline-Cross-Source-Overlap | `/llm-council` (5 advisors) on whether/how to overlap enrich+embed across sources (currently serialized on the main thread despite fetch being parallel) — unanimous: **don't build it yet**. No telemetry proves the wall-clock deadline ever actually cuts a fetch short while embed budget sits unspent; all three sketched designs add real concurrency-correctness surface (thread-safe counters, budget-check races, priority-inversion risk) to the riskiest, most-hardened file in the repo, to fix a problem inferred from reading code, not measurement. Built the instrument instead of the fix: `_refresh_watchlist` now logs `deadline_while_budget_left` — True only when a per-ATS wall-clock deadline truncation happened AND embed budget was still unspent at run end. Implementation (S2-T2/T3/review) deferred, not cancelled — revisit once real usage shows the signal, or drop it if it never fires. | ⏭️ instrumented, not built |
| 3 · Live-Ingestion-Progress-And-New-Jobs-Banner | Desktop sidebar's "Searching sources…" spinner replaced by `IngestProgressList`: a live per-source list (`/api/sources/status`, polled at 2s during a run) with new `count_skipped_fuzzy`/`count_skipped_denylist` columns threaded through `RunLog`/DuckDB so it shows "N new, M filtered" per source, not just a bare count. New `GET /api/jobs/count-since` (reusing the existing `_count_matches` the saved-search "new for me" badge already used) powers a "N new jobs — Show" banner on the Discover view, polled every 45s, never auto-swapping the list. Review found and fixed a real bug: `IngestProgressList` showed a source's STALE previous-run status during the current run, because the DB row was only written once an adapter's fetch finished, not when the run began — fixed by pre-creating every adapter's 'running' row before dispatch. Also fixed: 2 missing `aria-live` regions, a focus-loss bug when the banner's own click unmounts it, and a stale code comment. | ✅ done |
| F · Whole-effort final round | `scripts/check.sh` green (654 tests). Final `/multi-lens-review` (updates/upgrades, optimization — not yet run this round) + a `CONTRIBUTING.md` standards pass, against the full diff. **Found and fixed a real, serious pre-existing bug this round's own polling made much worse**: `_count_matches` — used by BOTH the new count-since banner (45s poll) and the pre-existing saved-search "new for me" badge — ran a full hybrid search including a real Gemini `embed_query` call whenever a keyword filter was active, just to read `.total`. Left open with an active search term, that's ~1,900 embeds/day on its own — nearly this round's entire protected budget. Fixed with a new `execute_search(count_only=True)` fast path (aggregate-only, no embed/hybrid/facets) that both callers now use. Also fixed: `_is_fuzzy_duplicate` had reimplemented `query_service`'s capped-title-compare logic verbatim while importing a private constant from the query layer (backwards dependency direction) — extracted to `normalize.titles_fuzzy_match`, shared by both, each keeping its own threshold. A hand-rolled query-string concatenation in the new `useNewJobsCount` hook, and a truncate-without-a-reveal a11y/standards issue, both fixed. One real finding tracked rather than fixed inline (too large for this round): `/api/jobs` and `/api/jobs/count-since` each hand-declare an overlapping, independently-maintained subset of filter query params with no shared type. | ✅ done |

### Round 9 notes
- **The real lesson of this round**: the most expensive bug found wasn't in the new code's own logic
  — it was a pre-existing cost (`_count_matches` always embedding) that a NEW caller (a 45s poll)
  turned from "occasional, saved-search-count-scoped" into "continuous, tab-stays-open-scoped." A
  final whole-diff optimization pass caught it; neither sprint-scoped review would have, since the
  pre-existing half of the bug wasn't in either sprint's own diff.
- **Genuinely deferred, not abandoned**: Sprint 2's overlap fix needs real multi-day usage data
  (`deadline_while_budget_left` in the logs) that one work session cannot manufacture. Round 10
  should check that signal FIRST, before touching `ingestion_service.py` a fifth time this project.
- **Tracked for Round 10, not fixed this round**: a shared typed filter-params object for
  `/api/jobs`/`/api/jobs/count-since` (currently two independently hand-maintained, overlapping
  query-param lists with no shared type — a renamed/typo'd filter fails silently on one endpoint).

### Round 10 scope (Tranche B — deferred from Round 9 by explicit user sequencing)
- **More job sources** — not yet scoped to specific names/order; do this only after Sprint 1's
  fuzzy-dedup + denylist counters (`count_skipped_fuzzy`/`count_skipped_denylist`, now visible in
  `/api/sources/status` and the live ingest list) have a real week of data showing how much of the
  budget per-source waste actually was, so adding sources doesn't just dilute the same fixed budget
  further with no baseline to compare against.
- **Paid Gemini tier evaluation** — explicitly NOT decidable without real post-Sprint-1 usage data
  (or as the user's own deliberate portfolio-investment call, independent of usage data). Check
  whether the raised 900/day budget is now consistently exhausted before deciding.
- **Personalized re-ranker** (the Expansionist council advisor's proposed bigger differentiator) —
  score jobs against the user's own résumé/skills vector, not just query similarity. Real, weeks-not-
  days scope; sits on top of a funnel Sprint 1 already stopped wasting embeds on junk in.
- **Real push notifications** — still no case; the in-app badge + Sprint 3's banner cover this until
  there's actual evidence a closed tab costs a job.
- **Carried over from Round 9's own final review**: the shared typed filter-params object (see notes
  above), and Sprint 2's un-deferral if `deadline_while_budget_left` shows real signal by then.

## Merge: upstream (Auth0/Postgres/LaTeX/metrics) + fork rounds + sources update — 2026-12-09

> Round numbers above come from two parallel tracks: the 2026-07-16 "Round 5–7" entries landed on
> upstream, the 2026-09 "Round 5–10" entries on the fork. Both are kept verbatim; dates disambiguate.

| # | Item | Status |
|---|------|--------|
| 1 | Merged upstream's Auth0/Postgres/LaTeX-tailoring/resume-metrics work with the fork's Rounds 6–10 and the validated-sources import. Conflicts resolved keep-both (deps, env, imports, `sources.discovered.yaml`: upstream + fork boards unioned; then the sources-update merge kept its validated set and added only upstream-new boards, so slugs its validator removed stay removed. 18 cap-exempt Workday tenants that upstream's hardware-seed regeneration dropped are kept — the validator re-confirmed them) | ✅ done |
| 2 | Tailor cache hit (fork) now also returns the LaTeX engine's `engine`, `metrics` and `pdf_download_url` (upstream) from the stored record. `metrics` is `null` (never `{}`) when a build has none — `{}` made the job pane render the dashboard and crash on `metrics.delta`. 1 regression test | ✅ done |
| 3 | **Startup registry sync batched**: ~10k configured boards were upserted one autocommitted row at a time (~45 s per app start; made the test suite effectively hang). New `upsert_companies` writes multi-row chunks of 1,000 (last write wins, under Postgres' param cap) — ~1.7 s. 1 new test | ✅ done |

## Key requirements (confirmed 2026-07-13)
- **REQUIRED**: `DEEPSEEK_API_KEY` (all LLM tasks) + `GOOGLE_API_KEY` (embeddings — no DeepSeek
  fallback exists; the vector index is dimension-locked to Gemini).
- **OPTIONAL**: `NVIDIA_API_KEY` (free-tier LLM primary; auto-falls back to DeepSeek on 429 or
  missing key), Adzuna, USAJobs, Weaviate Cloud.

## Backlog (agreed, not scheduled)
- Applied-jobs importer / auto-hide; daily new-matches digest; auto deep-match of For You top N;
  more sources (Handshake/BuiltIn/Wellfound); semantic-score caching if For You latency regresses;
  raise the 200-recommendation ceiling via precomputed feeds; entry drag-reorder in structured
  editors; PR to github.com/sciencephalonai/jobscout when owner says go (never via assistant).
- ~~Multi-lens review (Round 5) found 2 real issues~~ — **both resolved by later rounds, confirmed
  2026-09-18**: (1) budget early-stop during parallel fetch — `_fetch_ats`'s drain loop now breaks
  mid-iteration on `embeds_used >= budget or len(raws) >= raw_cap or time.monotonic() > deadline`
  (`ingestion_service.py`), not after fully materializing a list; (2) batch-embed blast radius —
  Round 6/8's `_embed_and_upsert` + per-job fallback isolates one bad job to itself
  (`test_batch_embed_failure_falls_back_to_per_job`). Removed from backlog.
