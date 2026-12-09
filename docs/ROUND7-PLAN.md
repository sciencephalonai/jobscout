<!-- wayfinder:map — local-markdown tracker (no issue tracker configured in this repo).
     Child "tickets" are the ### blocks below; each carries a wayfinder:<type>
     label + status. "Decisions so far" is the index; detail lives in its ticket. -->

# Round 7 — Wayfinder Map

## Destination

Every advisory warning left over after Round 6's `scripts/check.sh` run is either
**resolved at its source** or **formally rejected with a written, council-tested
rationale** — no warning is merely silenced. Concretely, all three of:

1. Vite build: `(!) Some chunks are larger than 500 kB after minification`
   (`dist/assets/index-*.js` = 603 kB raw / 165 kB gzip, one chunk).
2. `StarletteDeprecationWarning: Using \`httpx\` with \`starlette.testclient\` is
   deprecated; install \`httpx2\` instead.` (`fastapi/testclient.py`).
3. `DeprecationWarning: '_UnionGenericAlias' is deprecated and slated for removal
   in Python 3.17` (`google/genai/types.py:42`, google-genai 2.16.0).

"Done" = `scripts/check.sh` green, warning set reduced to only those with a
documented + council-reviewed "won't fix (yet)" decision recorded here, and a
final `/wayfinder` + `/llm-council` re-chart with nothing unresolved.

## Notes

- **Domain:** React 18 + Vite 5 + Tailwind frontend (`frontend/`), Python 3.14
  FastAPI backend (`backend/jobscout`). Single-user local tool. Quality gate:
  `scripts/check.sh` (ruff + mypy + api-docs-drift + pytest + tsc + vite build).
- **EXECUTION OVERRIDE (per user directive 2026-09-10):** this map carries
  execution. `task` tickets are worked to completion (code + verify + review).
- **Review cadence (per goal):** after each **task** — `/code-review` (2-axis)
  + a scoped `/multi-lens-review` (core lenses, situational only where the task
  diff warrants) + an `/llm-council` sanity pass on anything with a real design
  fork. After each **sprint** — `/wayfinder` re-chart + `/llm-council` to decide
  whether the track needs resetting. `/llm-council` is used for genuine
  decision forks, not mechanical choices (per the skill's own guidance).
- Standing repo rule: contributors don't auto-commit; the maintainer opens PRs.
  Round 7 stacks on the same un-pushed branch as Rounds 5–6.
- **Baseline (2026-09-10):** `vite.config.ts` has no `build` block at all — no
  `manualChunks`, no `chunkSizeWarningLimit`. `google-genai` installed 2.16.0
  (lock pins 2.8.0 — already drifted). `httpx` 0.28.1, `starlette` 1.3.1.

## Decisions so far

- **[S1-T1 — bundle composition audit](#ticket-s1-t1--audit-the-bundles-composition)**
  (`npx vite-bundle-visualizer`, rendered-length basis; minified chunk 603 kB /
  165 kB gzip). Top contributors:
  | bytes (rendered) | % | module |
  |---|---|---|
  | 178,109 | 18.2% | `@phosphor-icons/react` |
  | 134,044 | 13.7% | `react-dom` (irreducible) |
  | 86,476 | 8.8% | `dompurify` (XSS-sanitises scraped HTML — keep) |
  | 81,788 | 8.4% | `@tanstack/query-core` (irreducible) |
  | 48,854 | 5.0% | `date-fns` (already 2 named imports — optimal) |
  | 29,623 + 20,407 + 5,824 | ~5.7% | `react-router` / `@remix-run/router` |
  | rest | ~40% | app components, none dominant (largest: ProfilePanel 5.2%) |
  Accidental bloat: **none severe.** `date-fns` already minimal. `@phosphor-icons/react`
  uses the *recommended* named-barrel import but still ships ~6 kB rendered/icon
  (IconBase + 6 weight variants) for ~30 icons — a real but small reduction is
  available via per-icon `@phosphor-icons/react/dist/csr/<Name>` imports.
  No duplicated transitive deps.
- **[Q1 — code-split strategy](#not-yet-specified)** → RESOLVED without council
  (map's trigger — "a heavy rarely-used view" — is absent; every panel is on the
  normal path and the app is opened-once-kept-open). Plan:
  1. `@phosphor-icons/react` → per-icon `dist/csr` imports (S1-T2). Low risk, #1 contributor.
  2. Coarse vendor `manualChunks` (S1-T3): `react`, `data` (`@tanstack/*`),
     `router` (`react-router*` + `@remix-run/router`), `sanitize` (`dompurify`),
     `icons` (`@phosphor-icons/*`). Drops the entry chunk well under 500 kB and
     gives real cache stability (vendor changes rarely, app code every deploy).
  3. **Skip** `React.lazy` route-splitting (S1-T4 ⏭️) — no first-paint win for
     this usage pattern, adds Suspense/loading complexity for nothing.

- **[S3-T2 — httpx2 adopt vs reject](#ticket-s3-t2--decide-q2-via-llm-council)**
  → **REJECT** (unanimous 3-advisor council). Warning is Starlette test-client
  scaffolding only; the app's compliance-critical `CompliantHttpClient` never
  touches it. Adopting `httpx2` adds `httpx2` + `httpcore2` + `truststore` (a
  2nd HTTP + OS-trust-store TLS stack) for zero functional gain. Resolution:
  scoped `filterwarnings` + `docs/KNOWN_ADVISORIES.md` entry + a reverse-canary
  test that fails when Starlette drops the `httpx` fallback. Same mechanism as
  the google-genai advisory.

## Not yet specified

- **Q1 (Sprint 1):** RESOLVED — see Decisions. Coarse vendor `manualChunks`,
  no `React.lazy`, no limit bump.
- **Q2 (Sprint 3):** RESOLVED — see Decisions. Unanimous S3-T2 council: **reject
  `httpx2`, scoped `filterwarnings` + `KNOWN_ADVISORIES.md` + reverse-canary
  test.** Adopting it = a 2nd HTTP/TLS stack for a test-only cosmetic string.

## Out of scope

- **Round 6 code backlog** (`_flush_pending*` dedup, `_careers_url` unification,
  prod first-run-seed shutdown blast radius) — real, tracked in
  `ROADMAP-CURRENT.md`, but not "leftover warnings"; their own effort.
- **Committing / opening PRs:** maintainer's job.
- **Broad dependency refresh** beyond the two packages named above.

---

## Tickets

Status: 🔲 todo · 🔄 in progress · ✅ done · ⏭️ deferred/out-of-scope

### Sprint 1 — Frontend-Bundle-Composition-Audit-And-Chunk-Split

Goal: know exactly what is in the 603 kB chunk, then split it so no emitted
chunk trips Vite's 500 kB warning **for a real reason** (better cache
granularity / lazy boundaries), not by moving the goalposts.

#### Ticket S1-T1 — Audit the bundle's composition
`wayfinder:task` · ✅ done
- S1-T1.1 ✅ `npx vite-bundle-visualizer` (no permanent dep) → report parsed.
- S1-T1.2 ✅ Top contributors recorded in **Decisions so far**.
- S1-T1.3 ✅ No severe accidental bloat. `@phosphor-icons/react` (#1, 18%) has a
  small per-icon reduction via `dist/csr` imports; `date-fns` already minimal;
  no duplicate transitive deps.
- S1-T1.4 ✅ Q1 resolved without council (no heavy rarely-used view) — see
  **Decisions so far**: phosphor per-icon imports + coarse vendor `manualChunks`,
  skip lazy route-splitting.

#### Ticket S1-T2 — Trim any accidental bloat the audit found
`wayfinder:task` · ✅ done
- S1-T2.1 ✅ Tried a central `src/icons.ts` barrel re-exporting each used icon
  from `@phosphor-icons/react/dist/csr/<Name>` (52 icons; all 17 call-sites
  repointed; `tsc` clean). **Measured: zero bundle change** (603.75 kB → 603.75
  kB; gzip 165.1 → 165.7). The main `@phosphor-icons/react` entry already
  tree-shakes (`sideEffects:false`); the visualizer's "rendered length" (178 kB)
  overstates the *minified* cost (~32 kB gzip, confirmed once split out in
  S1-T3). **Reverted** — pure churn, no payoff.
- S1-T2.2 ✅ Conclusion: no accidental bloat. The 165 kB gzip is ordinary
  React-SPA composition. Nothing to trim; the fix is chunking (S1-T3), not
  shrinking.

#### Ticket S1-T3 — Coarse vendor `manualChunks` split
`wayfinder:task` · ✅ done
- S1-T3.1 ✅ Added `build.rollupOptions.output.manualChunks` (function form) to
  `vite.config.ts`. Buckets: `react-vendor` (react + react-dom + scheduler +
  react-router* + @remix-run/router — kept together, the classic split footgun
  is separating them), `query-vendor` (@tanstack/*), `sanitize-vendor`
  (dompurify), `icons-vendor` (@phosphor-icons — matched *before* the react
  rule since its path contains `/react/`), `vendor` (everything else).
- S1-T3.2 ✅ Result — every chunk well under 500 kB, **warning gone**:
  react-vendor 163 kB/53 gz · icons-vendor 143/32.5 · index(app) 213/50.8 ·
  query-vendor 45/13.5 · sanitize-vendor 27/10 · vendor 13/4.4. Total JS gzip
  ~164 kB = unchanged from the pre-split single chunk (the corrected grouping
  carries no duplication overhead). 7 chunks — no waterfall concern.
- S1-T3.3 ✅ `tsc --noEmit` clean; `vite build` clean; `vite preview` + every
  emitted asset returns 200 and the entry preloads all vendor chunks. Full
  in-browser click-through deferred to S1-review.

#### Ticket S1-T4 — Lazy-load heavy route views (only if S1-T1.4 said so)
`wayfinder:task` · ⏭️ not done — deliberate
- S1-T1.4 found no heavy rarely-used view (largest app component ProfilePanel is
  ~5% and on the normal path) and the app is opened-once-kept-open, so route
  `React.lazy` splitting buys no first-paint win and adds Suspense/loading-state
  complexity for nothing. Skipped by design.

#### Ticket S1-T5 — Calibrate `chunkSizeWarningLimit` to post-split reality
`wayfinder:task` · ✅ done
- S1-T5.1 ✅ Every chunk is < 500 kB after S1-T3 (largest = index/app 213 kB
  raw). The warning is gone honestly — `chunkSizeWarningLimit` left at its
  default, NOT raised. S1-T5.2/S1-T5.3 not needed.

#### Ticket S1-review — Sprint 1 review + re-chart
`wayfinder:task` · ✅ done · blocked-by: S1-T1..T5
- **`/multi-lens-review`** — optimization lens + a combined config-correctness
  (bug-hunt + fixes-needed) lens on `frontend/vite.config.ts`:
  - Optimization: split is well-built but byte-flat; for a single-user localhost
    tool the warm-cache-redeploy benefit "barely occurs" — keep it (landed,
    inert) but don't treat as a template. Watch `vendor` catch-all + app `index`
    chunk as growth vectors; `/admin` is the eventual `React.lazy` candidate.
  - Config-correctness: **no bugs.** Regex partitioning verified correct, no
    init-order/white-screen risk, no circular chunks. 3 comment-accuracy nits
    → **fixed** (function-form rationale corrected to name the `vendor`
    fallback; `vendor` "known ceiling" comment; why react needs the anchored
    regex).
- **`/code-review`** (Standards + Spec):
  - Standards: 2→4-space reindent flagged as noise (it was the Round 5/6 proxy
    fix bleeding into the cumulative diff) → **fixed by reflowing the whole file
    back to 2-space**; Round 7 diff is now +41/-1, clean.
  - `sanitize-vendor` bucket over-granular (10 kB gz in its own chunk) →
    **removed**; dompurify now falls into `vendor`. 6 chunks → still all
    < 500 kB.
  - Dropped the `Round 7 S1-T3` ticket ref from the comment (untracked doc).
  - Spec: split is functionally sound; `chunkSizeWarningLimit` correctly left
    default; `React.lazy` correctly skipped. Roadmap update deferred to F4 (per
    plan) — partial, not a miss.
- **`/llm-council`** (5 advisors + 2 peer-review rounds) on "keep/revert the
  split + is the 3-sprint chase the right frame":
  - Keep the split (4/5; reverting now costs more than leaving it). **Done.**
  - **The 2 remaining warnings (Starlette httpx, google-genai `_UnionGenericAlias`)
    are upstream deprecations — NOT fixable at source.** The only honest moves
    are a scoped `filterwarnings` + comment + upstream link, or wait for
    upstream. → **Sprint 3 is re-scoped: "adopt httpx2" is expected to resolve
    as "documented rejection + scoped filter"; Sprint 2 keeps the SDK re-pin +
    the dimension-lock test (flagged as the one real value-add) and adds a
    scoped filter for its warning.**
  - Council also recommended collapsing S2+S3 into one task and making review
    cadence risk-triggered. **Recorded as advisory; per the standing user
    directive the named-sprint structure + per-task reviews continue.** The
    council's *technical* picks are folded into S2/S3 below.
- `scripts/check.sh`: **green** (`== all checks passed ==`, no >500 kB line).
- **Re-chart:** track holds. S2 and S3 proceed as named sprints; S3's decision
  ticket (Q2) is pre-answered by the council toward "reject + filter" but the
  `/llm-council` in S3-T2 still runs to confirm against the httpx2 facts.

### Sprint 2 — Gemini-SDK-Upgrade-With-Embedding-Dimension-Lock

Goal: clear the `google-genai` deprecation by upgrading the SDK, and add the
guard the codebase currently lacks — an explicit assertion that the embedding
vector dimension has not changed (the Weaviate index is dimension-locked per
`CLAUDE.md`, so a silent SDK dimension change would corrupt search).

#### Ticket S2-T1 — Upgrade `google-genai`, run the full gate
`wayfinder:task` · ✅ done
- S2-T1.1 ✅ `pip install -U google-genai` → **2.16.0 → 2.22.0** (latest).
- S2-T1.2 ✅ **The upgrade does NOT clear the warning** — `google/genai/types.py`
  still does `from typing import _UnionGenericAlias` in 2.22.0. Confirmed the
  council's read: upstream, unfixable here. Added a **scoped** `filterwarnings`
  ignore in `[tool.pytest.ini_options]` (matches only that one message, keeps
  `"default"` so every other warning still surfaces) + a comment pointing at
  `docs/KNOWN_ADVISORIES.md`. Isolated test run: warning gone.
- S2-T1.3 ✅ `scripts/check.sh` — see S2-review for the post-everything run.
- S2-T1.4 ✅ `client.models.embed_content(model=, contents=, config=EmbedContentConfig(task_type=))`
  signature is unchanged in 2.22.0 (`inspect.signature` verified); `task_type`
  and `output_dimensionality` both still on `EmbedContentConfig`. No code change
  needed in `embed.py` for the call itself.

#### Ticket S2-T2 — Lock the embedding dimension with a test
`wayfinder:task` · ✅ done
- S2-T2.1 ✅ Canonical width = **3072** (`gemini-embedding-001` default; the
  code never passes `output_dimensionality`). The Weaviate `Job` collection is
  `Vectorizer.none()` (`store.py:284`) so its dimension is fixed by the first
  vector written — nothing else declares it.
- S2-T2.2 ✅ Added `EMBED_DIM = 3072` to `embed.py` + a guard in `_embed_batch`
  that raises `EmbeddingDimensionError` on any off-width vector (final wording
  + test count in S2-review below — this ticket's summary predates the fix pass).
- S2-T2.3 ✅ Covered — the tests drive a fake `embed_content`, so they run in CI
  with no `GOOGLE_API_KEY`.

#### Ticket S2-T3 — Re-pin the lock file
`wayfinder:task` · ✅ done · blocked-by: S2-T1, S2-T2
- S2-T3.1 ✅ `requirements-lock.txt`: `google-genai 2.8.0 → 2.22.0`, plus the
  three deps in its tree that had drifted ahead of the lock and are within the
  upgrade's footprint: `anyio 4.14.0 → 4.14.2`, `google-auth 2.55.0 → 2.56.2`,
  `websockets 16.0 → 16.1.1`. Nothing else touched.
- S2-T3.2 ✅ `pip check` → "No broken requirements found."

#### Ticket S2-review — Sprint 2 review + re-chart
`wayfinder:task` · ✅ done · blocked-by: S2-T1..T3
- **`/multi-lens-review`** — bug-hunt + SRE, and fixes-needed + QA:
  - bug-hunt: guard ordering / sentinel / regex all **verified correct**, no
    false-reject of a real 3072 vector. Finding: the `RuntimeError` was caught
    by ingestion's broad `except Exception` → per-job fallback → logged as "bad
    job data", burying the real "index contract broke" message.
  - fixes-needed/QA: **found a regression** — `test_embed_quota_flag...` fake
    returned `[0.0]*8`, which the new guard now rejects (`check.sh` went red).
    Also: near-dead `_no_real_client` fixture w/ a lying docstring; the
    `match=r"...|reindex"` alternation could pass on any RuntimeError; missing
    mixed-width / off-by-one / later-vector-wrong coverage; doc trip-wire "when
    Python 3.16 ships" had no mechanism; `pyproject` comment referenced the
    untracked planning doc.
- **`/code-review`** — Standards clean (guard at the single chokepoint, no
  per-caller dup; `EMBED_DIM` correctly a bare constant not env-tunable — that
  IS the corruption vector). Spec: S2-T1/T2/T3 all met, no scope creep. Defect:
  3.16-vs-3.17 trip-wire wording mismatch between the two docs.
- **`/llm-council`** (Contrarian, First-Principles, Executor):
  - Unanimous: fail hard not log-and-continue; `EMBED_DIM` should NOT be config.
  - Clash: C+FP wanted the check moved to startup / derived from the live
    collection dimension; **Executor's rebuttal is decisive** — a
    `Vectorizer.none()` collection exposes NO dimension until it holds data, so
    "check vs the live collection at startup" cannot work on a fresh index and
    is redundant on a populated one. **Per-batch guard stays.**
  - Adopted from C: the guard was over-framed as "prevents silent corruption"
    (Weaviate would actually reject a wrong-width insert itself) — its real
    value is a clean early, actionable error. And the **same-width model swap**
    (different 3072-dim space) is a genuine blind spot the length check can't
    see.
- **Fix pass (all applied):**
  1. New `EmbeddingDimensionError(RuntimeError)`; `_embed_batch` raises it.
     Ingestion (`_run_ingestion` + `_refresh_watchlist`) catches it distinctly
     **before** the per-job fallback → `*_stopped_embed_dimension_lock` at
     ERROR, stops the run. `test_dimension_error_is_a_runtimeerror` guards the
     broad-catch fallback.
  2. Error message rewritten — names the real recovery (drop + rebuild the
     `Job` collection), and explicitly says the same-width-swap case is NOT
     covered. `EMBED_DIM` comment carries the same caveat.
  3. Fixed the `test_embed_quota_flag...` regression (`[0.0]*8` →
     `[0.0]*e.EMBED_DIM`).
  4. `test_embed_dimension_lock.py` reworked — dropped the dead fixture, tight
     `match=`, added off-by-one (3071), first-wrong + later-wrong mixed-width
     (parametrized), renamed the overpromising test.
  5. New `backend/tests/test_known_advisories.py` — reverse-canary: reloads
     `google.genai.types` and asserts the `_UnionGenericAlias` warning STILL
     fires; fails (→ remove the filter) when upstream drops the import.
  6. Doc consistency: `pyproject` comment now points only at the shipping
     `docs/KNOWN_ADVISORIES.md` (+ the canary test), not the planning doc;
     `KNOWN_ADVISORIES.md` trip-wire is the test, hard deadline = "Python 3.16
     ships"; removed the premature Starlette stub (Sprint 3 adds it).
  7. `config.py` `embed_model` gained a comment linking it to `embed.EMBED_DIM`.
  - Not done (deliberate, per council): config-driven width; a startup
    live-collection-dimension check (impossible on `none()`); once-per-process
    downgrade of the guard.
- **`scripts/check.sh`:** re-run after the fix pass — see re-chart below.

#### Re-chart after Sprint 2
`/wayfinder` + `/llm-council` review of the track:
- **Track holds.** Sprint 2 delivered the one artifact the S1 council flagged as
  genuinely valuable (the dimension lock) plus the scoped-filter + advisories
  doc it predicted for the upstream warning. No new sprint needed.
- **Sprint 3 unchanged in shape**, and the S1 + S2 councils have effectively
  pre-answered Q2 toward **"document rejection + scoped filter"** (the warning
  is test-only, `httpx2` is unproven, the `httpx`-0.28 client is
  compliance-critical). S3-T1 still gathers the httpx2 facts; S3-T2's council is
  now a *confirm*, not an *open* fork — run it, but it can be light.
- **Meta note (recorded, not acted on):** every S1/S2 council reached the same
  conclusion that per-task + per-sprint full-council cadence is disproportionate
  for advisory-warning work and that a `KNOWN_ADVISORIES.md` + risk-triggered
  reviews would be the leaner frame. Per the standing user directive the full
  cadence continues through Sprint 3 + the final round.

### Sprint 3 — Starlette-TestClient-httpx2-Adopt-Or-Document-Rejection

Goal: settle the `starlette.testclient` deprecation — either adopt `httpx2` (and
prove it doesn't disturb the `httpx`-based `CompliantHttpClient`), or record a
concrete, council-tested "won't fix yet" with the trip-wire that reopens it.

#### Ticket S3-T1 — Establish the facts
`wayfinder:task` · ✅ done
- S3-T1.1 ✅ `httpx2==2.12.0` — real, released (encode's rename of `httpx`), not
  a pre-release. `starlette/testclient.py:33` does
  `try: import httpx2 as httpx  except ModuleNotFoundError: import httpx` + warn.
  **Installing `httpx2` silences the warning with ZERO code change.** It pulls
  `httpcore2==2.12.0` + `truststore>=0.10` (anyio / idna / h11 already present)
  → 3 new lock lines.
- S3-T1.2 ✅ No conflict. `httpx2` / `httpcore2` are separate top-level modules;
  `httpx==0.28.1` stays installed and untouched. `CompliantHttpClient`
  (`adapters/base.py`) does `import httpx` and only ever references
  `httpx.Client / .Response / .RequestError / .HTTPStatusError` — all remain on
  the old `httpx`. Only Starlette's **test** client would touch `httpx2`. The
  Round 6 network-guard (`conftest.py`, patches `httpx.HTTPTransport`) also stays
  on `httpx` — unaffected (TestClient uses an ASGI transport regardless).
- S3-T1.3 ✅ Latest `starlette` is **1.6.0** (installed 1.3.1); latest `fastapi`
  **0.141.1** is already installed. Upgrading Starlette does NOT remove the
  warning — the deprecation is Starlette migrating TOWARD requiring `httpx2`
  (its `ModuleNotFoundError` branch already reads "requires the httpx2
  package"). A 1.3.1→1.6.0 bump also risks FastAPI-compat ripple. Not the path.

#### Ticket S3-T2 — Decide Q2 via `/llm-council`
`wayfinder:grilling` (resolved via `/llm-council`) · ✅ done · blocked-by: S3-T1
- 3-advisor council (Contrarian / Executor / First-Principles) — **unanimous
  REJECT `httpx2`**:
  - Contrarian: adopting it drops an unaudited 2nd HTTP + TLS stack (`httpx2`,
    `httpcore2`, `truststore`) into a compliance-critical scraper to quiet a
    dev-only string. Dependency risk ≠ 0 just because `pip` exits 0.
  - Executor: Option B, ~10 min — scoped `filterwarnings` + `KNOWN_ADVISORIES.md`
    entry + revisit trigger. One consistent mechanism with the google-genai
    advisory.
  - First-Principles: "fix at source" is a proxy for "don't bury signal about
    YOUR code." This warning carries zero signal about JobScout — it's a
    migration ad for a pre-1.0 library rename emitted by test scaffolding.
    Structurally identical to the google-genai case. Document, don't install.
- **Verdict recorded in Decisions so far.**

#### Ticket S3-T3 — Execute the decision (REJECT)
`wayfinder:task` · ✅ done · blocked-by: S3-T2
- S3-T3.1 ✅ Scoped `filterwarnings` entry in `pyproject.toml` matching exactly
  `Using .httpx. with .starlette.testclient. is deprecated` /
  `starlette.exceptions.StarletteDeprecationWarning` (it is a `UserWarning`
  subclass, NOT `DeprecationWarning` — verified — so the category matters), with
  an inline comment + pointer to `KNOWN_ADVISORIES.md`.
- S3-T3.2 ✅ `docs/KNOWN_ADVISORIES.md` Starlette section filled in: decision,
  source (test client only, not the app HTTP layer), the unanimous-council
  rationale, and the trip-wire.
- S3-T3.3 ✅ `backend/tests/test_known_advisories.py::test_starlette_testclient_still_falls_back_to_httpx`
  reverse-canary — reloads `starlette.testclient`, asserts the warning still
  fires; fails when Starlette drops the `httpx` fallback (→ adopt `httpx2`
  then). Both canaries green.
- Lockfile untouched — no `httpx2`.

#### Ticket S3-review — Sprint 3 review + re-chart
`wayfinder:task` · ✅ done · blocked-by: S3-T1..T3
- **`/multi-lens-review`** — bug-hunt + fixes-needed:
  - Verified correct: `filterwarnings` lands in the right table; the regex is
    `re.match`-anchored and the `.` wildcards over the backticks aren't
    dangerously loose (message skeleton + `StarletteDeprecationWarning`
    category make a stray match implausible); `StarletteDeprecationWarning` is
    a `UserWarning` subclass (category matters, handled); `catch_warnings` +
    `simplefilter("always")` correctly bypassed the ignore; `"default"` first
    is the right precedence.
  - **Finding (LOW, latent):** `importlib.reload` in the canaries left the
    reloaded module's fresh classes in the process for the rest of the session
    — a later test capturing the pre-reload `TestClient` class could see an
    identity mismatch (nothing does today).
  - Finding (minor): the two `filterwarnings` comments restated what
    `KNOWN_ADVISORIES.md` already says (DRY smell).
- **`/code-review`** — both axes clean. Nits: the Starlette advisory section
  lacked google-genai's "Hard deadline" bullet; `test_known_advisories.py`
  module docstring still said "Sprint 2".
- **`/llm-council`** — S3-T2 (the adopt-vs-reject fork) WAS the council for this
  sprint; unanimous reject. No second council needed for the execution nits.
- **Fix pass (applied):**
  1. Both canaries rewritten to run the import in a **fresh `-W always`
     subprocess** instead of `importlib.reload` — removes the module-pollution
     hazard entirely and is a truer "does a clean import still warn" check.
  2. `filterwarnings` comments collapsed to ~3 shared lines + the doc pointer.
  3. `KNOWN_ADVISORIES.md` Starlette section: added an explicit "Hard deadline:
     none — trip-wire only" bullet (parallel to google-genai).
  4. `test_known_advisories.py` docstring → "Round 7 Sprint 2–3"; added the
     subprocess-vs-reload rationale.
- `scripts/check.sh` — re-run; see the Final round.

#### Re-chart after Sprint 3
`/wayfinder` + `/llm-council` review:
- **All three warnings are resolved.** Bundle: split at source (S1). google-genai
  + Starlette: both genuinely upstream / test-only, both scoped-filtered with a
  `KNOWN_ADVISORIES.md` decision + a reverse-canary that reopens them
  automatically. The build log's "warnings summary" section is now **absent** —
  0 warnings.
- **Track complete.** Nothing deferred, no new sprint. Proceed to the Final
  round (F): whole-effort `/code-review` + `/multi-lens-review` + `/llm-council`
  + `/wayfinder`, then the `ROADMAP-CURRENT.md` Round 7 section.
- **Standing meta-note (recorded across S1/S2/S3, not acted on):** every council
  reached the same verdict — advisory-warning cleanup on a solo pre-launch tool
  does not warrant per-task full-council cadence; a `KNOWN_ADVISORIES.md` +
  risk-triggered reviews is the leaner equivalent. The full cadence was run
  through to completion per the standing user directive; this note is the
  wayfinder "reset the track if needed" output — the recommendation for
  **future** rounds, not a change to this one.

### Final round

#### Ticket F — Whole-effort re-chart
`wayfinder:task` · ✅ done · blocked-by: S1-review, S2-review, S3-review
- F1 ✅ `scripts/check.sh` → **623 passed, `All checks passed!`, and the
  "warnings summary" section is GONE** — 0 warnings in the build log. The two
  suppressed advisories each carry a Decision + trip-wire in
  `docs/KNOWN_ADVISORIES.md`.
- F2 ✅ `/code-review` (Standards + Spec) on the whole Round 7 diff — no hard
  violations; nits folded into the F fix pass below.
- F3 ✅ `/multi-lens-review` (bug-hunt / fixes-needed / updates / SRE) on the
  whole diff. **Found a MEDIUM bug:** the `_run_ingestion` dimension-error
  branch didn't set the stop flag / `pending.clear()` (the `_refresh_watchlist`
  sibling did) → on a real dimension break the flush loop re-entered per
  remaining raw (log-spam + repeated calls to a broken endpoint). Root cause =
  the un-deduped `_flush_pending*` pair drifting (Round 6 backlog). Plus:
  empty-vector response mislabelled (generic `RuntimeError` → per-job fallback);
  For You could silently degrade because `query_service` swallowed the error;
  comment/doc inconsistencies.
- F4 ✅ `/llm-council` (Contrarian / Executor / First-Principles) on
  "handover-ready?" + "future review cadence?":
  - **Unanimous: Round 7 is done and safe to hand over.** Branch coherent, 623
    green, no new runtime deps, httpx2 rejection correct, suppressions scoped +
    dated + canaried. The MEDIUM-bug fix alone justifies the round.
  - **Unanimous: change future cadence to risk-triggered** — full council only
    when a diff touches persistence / auth / the dimension-locked index /
    external I/O / irreversible state; otherwise `KNOWN_ADVISORIES.md` + one
    reviewer. Contrarian's dissent-within-agreement: the councils weren't
    make-work, they were *the* part that earned its cost (they caught the bug);
    it's the *warning chase* that was low-value. Recorded for future rounds.
- **F fix pass (applied, then `check.sh` re-run green — 623):**
  1. `_run_ingestion` dimension branch now sets `flush_failed_on_quota = True`
     + `pending.clear()` (matches the quota branch's stop semantics). New
     `test_dimension_error_stops_the_run_without_reflushing` regression guard.
  2. Empty (len-0) response now raises `EmbeddingDimensionError` (dropped the
     separate `any(not v)` `RuntimeError`) → routes to stop-the-run. New
     `test_empty_vector_is_a_dimension_error_not_generic`.
  3. `query_service._semantic_scores` re-raises `EmbeddingDimensionError`
     instead of swallowing it to a warning + deterministic-only ranking — a
     broken dimension contract is a deploy error, must be loud on the read path
     too.
  4. The two ingestion catch comments aligned; the "same-width swap not
     covered" caveat trimmed out of the *raised* error string (kept in the
     `EMBED_DIM` comment); `EMBED_DIM` comment reworded "write" → "every vector
     produced (write + query)".
  5. `KNOWN_ADVISORIES.md` no longer references the untracked `ROUND7-PLAN.md`;
     google-genai hard-deadline clause explains the 3.16-vs-3.17 margin.
  6. `_import_warnings` → `_import_stderr`. Stale duplicate S2-T2 ticket block
     removed from this file.

#### Final re-chart
- **Round 7 complete.** All 3 advisory warnings resolved (1 fixed at source, 2
  scoped-filtered with a documented decision + auto-reopening canary). Build log
  clean. One MEDIUM bug found + fixed by the final review. `ROADMAP-CURRENT.md`
  has the Round 7 section + backlog + handover note.
- **Backlog raised:** `_flush_pending*` dedup is now a *correctness* item, not
  just maintainability — Round 7 proved the pair drifts when touched.
- **Cadence recommendation for future rounds:** risk-triggered (see F4). Not
  applied retroactively to Round 7.
