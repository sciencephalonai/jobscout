# Sources & adapters

JobScout pulls jobs from 26 adapters. They split into a few kinds, which matters both for how you
add coverage and for how each job is labeled/ranked (see the classification below).

```mermaid
flowchart TD
    Q["Your search / watchlist"] --> AGG
    Q --> ATS
    subgraph AGG["Aggregators (global keyword search)"]
      A1["Adzuna, Remotive, RemoteOK, Arbeitnow,<br/>Jobicy, WorkingNomads, TheMuse, Himalayas,<br/>RSS, JobRightAI"]
    end
    subgraph ATS["Per-company ATS boards (you curate slugs)"]
      A2["Greenhouse, Lever, Ashby, Workable,<br/>Workday, Rippling, Recruitee, SmartRecruiters,<br/>BreezyHR, Teamtailor, Personio, Trakstar Hire, Polymer"]
    end
    Q --> CUR
    subgraph CUR["Curated feeds & government"]
      A3["SimplifyJobs new-grad list (GitHub)<br/>USAJobs (opt-in, needs free key)"]
    end
```

**Fallback (textual):**
- **Aggregators** index many companies; you search by keyword and they return matches. Zero curation.
- **Per-company ATS boards** each serve *one* employer, fetched by a **slug** you provide. You curate
  the list — this is how you target specific employers (e.g. cap-exempt universities/nonprofits).

---

## The adapters

| Adapter | Type | Notes |
|---|---|---|
| Greenhouse | ATS | `boards-api.greenhouse.io/v1/boards/{slug}/jobs`. Startup-dense. |
| Lever | ATS | `api.lever.co/v0/postings/{slug}`. |
| Ashby | ATS | `api.ashbyhq.com/posting-api/job-board/{slug}`. |
| Workable | ATS | `apply.workable.com/api/v1/widget/accounts/{slug}`. |
| Workday | ATS (POST) | `{tenant}.{region}.myworkdayjobs.com/wday/cxs/...`; per-job detail fetch. |
| Rippling | ATS | `api.rippling.com/.../board/{slug}/jobs` + detail. |
| Recruitee | ATS | `{slug}.recruitee.com/api/offers/`. |
| SmartRecruiters | ATS | `api.smartrecruiters.com/v1/companies/{slug}/postings` + detail. Reaches **bigger firms** (Visa, ServiceNow). |
| BreezyHR | ATS | `{slug}.breezy.hr/json?verbose=true`. |
| Teamtailor | ATS | `{subdomain}.teamtailor.com/jobs.json` (JSON Feed with schema.org `JobPosting`). |
| Personio | ATS (XML) | `{company}.jobs.personio.de/xml?language=en`. |
| Trakstar Hire | ATS | `jsapi.recruiterbox.com/v1/openings?client_name={slug}` (formerly Recruiterbox), paginated. |
| Polymer | ATS | `api.polymer.co/v1/hire/organizations/{org}/jobs` + detail. |
| Adzuna | Aggregator | Needs `ADZUNA_APP_ID/KEY`. |
| Remotive / RemoteOK / WorkingNomads / Jobicy | Aggregator | Remote-focused public APIs. |
| Arbeitnow | Aggregator | EU-leaning (few US roles). |
| TheMuse | Aggregator | Public API. |
| Himalayas | Aggregator | `himalayas.app/jobs/api`, no key; full descriptions + salary inline. Ships `enabled: false` (third-party aggregators are off by default). |
| RSS | Aggregator | Generic feed reader (e.g. HigherEdJobs). |
| JobRightAI | Aggregator | Parses SSR JSON; **fragile**, ships `enabled: false`. |
| Simplify | Curated feed | SimplifyJobs New-Grad-Positions `listings.json` (GitHub, no key). Explicit new-grad US roles with a sponsorship label; citizenship-required / no-sponsorship rows dropped in-adapter. Stamps `new_grad_program`. |
| USAJobs | Government | `data.usajobs.gov/api/search`; opt-in (`USAJOBS_API_KEY` + `USAJOBS_EMAIL`). Per-keyword queries; citizenship-only postings dropped pre-enrichment. |
| JobSpy | Scraper | High-risk (LinkedIn/Indeed); `enabled: false`. |

**Default on/off (`sources.yaml`):** every per-company ATS board and the Simplify feed ship enabled.
All third-party aggregators (Adzuna, Remotive, RemoteOK, Arbeitnow, Jobicy, WorkingNomads, TheMuse,
Himalayas, RSS, JobRightAI), USAJobs, and JobSpy ship `enabled: false`; turn one on in `sources.yaml`
(JobSpy also at runtime via `POST /api/sources/overrides`).

All HTTP goes through `CompliantHttpClient` (robots.txt, per-domain rate limit, 429/503 backoff). Adding
an adapter inherits compliance automatically.

Careers-page HTML detection (`extract_ats_from_urls.py` DETECT stage) uses `safe_careers_fetch.py`
instead: SSRF checks on every redirect hop, robots.txt for the JobScout user-agent, a thread-safe
2s minimum delay per host, and byte/size caps. **Residual risk:** DNS answers are validated at
request time but not pinned for the life of the connection (classic DNS-rebinding window); mitigated
by redirect re-validation and private/CGNAT (`100.64.0.0/10`) blocking.


---

## Source classification (`source_intelligence.py`)

Every job carries a provenance kind that drives the UI badge, the `direct_sources_only` filter, the
For You refill's source set, and dedup tiebreaks (lower authority wins the canonical apply URL):

```mermaid
flowchart LR
    S[job.source] --> K{kind}
    K -- greenhouse, lever, ashby, workable,\nworkday, rippling, recruitee, smartrecruiters --> P["primary (authority 0) — Direct badge"]
    K -- usajobs --> G["government (authority 0) — Direct badge"]
    K -- simplify --> C["curated (authority 1) — Direct badge,\nloses dedup ties to a true ATS copy"]
    K -- jobspy --> X["scraper (authority 3)"]
    K -- everything else --> A["aggregator (authority 2) — Discovery badge"]
```

The **For You refill** fetches from `primary | government | curated` only (aggregators are for broad
Discover searches, not the recommendation feed).

---

## Enabling & curating sources

Edit `sources.yaml` (per-source `enabled` + company/account/tenant lists). Per-company entries take a
`{token, type}` shape, where `type` stamps the cap-exempt **employer_type** (e.g. `nonprofit`,
`university`). Example:

```yaml
greenhouse:
  enabled: true
  companies:
    - {token: stripe, size: "5000+"}
    - {token: givewell, type: nonprofit}    # cap-exempt → sponsorship "likely"
```

Auto-discovered companies go in `sources.discovered.yaml` (generated; merged at load).

**AUTO-GENERATED file rule:** `sources.discovered.yaml` and append-only rows in `data/company_seeds.txt`
(from `extract_ats_from_urls.py`) are machine-written. Do not hand-edit discovered entries — fix the
upstream CSV/registry or re-run the writer scripts. `sources.yaml` stays hand-curated (comments and
layout preserved); `validate_sources.py --apply` only performs minimal token-level line edits there.
Staffing-agency drops use `data/staffing_blocklist.txt` (editable heuristic list).

## Discovery & registry scripts (`scripts/`)

| Script | What it does |
|---|---|
| `discover_companies.py` | Probe slug-based ATS (Greenhouse/Lever/Ashby/Workable/Rippling) from `data/company_seeds.txt`, rank by junior-relevant open roles, write `data/discovered_companies.csv` (+ `--write-sources`). |
| `validate_sources.py` | Probe **every** slug already in `sources.yaml` + `sources.discovered.yaml` (optional candidate YAML) via `CompliantHttpClient`, classify `live_jobs` / `live_zero` / `wrong_slug` / `dead` / `unknown`, CSV report + JSONL resume cache (each non-`unknown` probe is appended under the cache lock as soon as it finishes). **`dead` = HTTP 404/410 only**; transient failures (429/5xx/timeouts/JSON errors/Workday pause) are `unknown` and are **never** removed. `--apply` **always live-reprobes** (cache is for report/`--resume` check-only, not apply). Removes only `dead` and fixes verified `wrong_slug` (case/`_`↔`-` variants only — no hyphen-stripping; if the suggested slug already exists, the bad row is dropped). `--apply --dry-run` runs the same YAML line matcher without writing. `--retry-unknown` / `--resume` re-probes `unknown` (never cached as final). Prescreen `is_known_dead` requires HTTP 404/410 on `status`, not `err` alone. Workday identity is `(tenant, region, site)`. CSV `source_file` is **repo-relative**; Apply summary `removed_dead` **sums both YAML files**. |
| `extract_ats_from_urls.py` | Import a COMBINED_SOURCES-style CSV: PARSE ATS URLs (including `careers_page` / mislabeled rows whose URL is a supported ATS) → DETECT embeds on careers pages (`safe_careers_fetch`: robots + per-host delay) → VALIDATE probes → staffing filter → `--write` appends to `sources.discovered.yaml` and **successful** empty-page detects only to `data/company_seeds.txt`. Failed careers fetches count `fetch_failed` (no seed write; re-tried via `--retry-unknown`). DETECT cache rows store `outcome` (`detected_from_page` / `seeds_fallback` / `fetch_failed`); `--refetch-legacy-seeds` re-runs rows that only produced seeds (legacy rows with `seed_name` but no `outcome`). One malformed CSV row → `malformed_skipped`, run continues. Default dry-run; JSONL caches under `reports/extract-ats-cache/`. `--reverify-sample N` + `--seed` as before. |
| `probe_workday.py` | **Cap-exempt Workday tenant prober.** Reads career-site URLs from `data/workday_cap_exempt_seeds.txt` (`<url> \| <type> \| <Display Name>`), verifies which are live + have keyword-relevant roles, and (`--write-sources`) merges verified tenants into `sources.discovered.yaml`. Universities/AMCs/nonprofit-research are the H-1B cap-exempt classes; `type` stamps cap-exempt and `name` stamps the employer (Workday listings omit it). Add a tenant by Googling "&lt;org&gt; careers workday" → copy the `myworkdayjobs.com` URL into the seed file → re-run. |
| `build_company_registry.py` | Seed the DuckDB `companies` table from the CSV + `data/company_tiers.csv`. |
| `export_weaviate.py` | **Back up the Weaviate index** (jobs **+ vectors** via `include_vector=True`) to `data/weaviate_export.jsonl.gz`. Pure download — **no embedding calls, $0**. Header records the embed model + dim. |
| `import_weaviate.py` | **Restore** from that file, writing vectors back as-is (no re-embed, $0). Refuses if the target index holds a different vector dimension (different embedding model — can't mix). |
| `ingest_discovered.py` | Bounded, budget-capped enriched ingest of discovered boards. |
| `smoke_adapters.py` | Live-test every pure-HTTP adapter (no DB/keys needed). |
| `restamp_sponsors.py` | Backfill `known_h1b_sponsor` on existing jobs (no re-embed). |

## High-risk scraper toggle (JobSpy)

JobSpy (Indeed/Glassdoor scraping) ships **`enabled: false`** and is also gated behind a **runtime
toggle**: Settings → *High-risk scraper (JobSpy)*. OFF by default, resets off on backend restart, and
only then included when you click **Get latest jobs**. Endpoints: `GET/POST /api/sources/overrides`
(`{"jobspy": true}`). Use sparingly — scraping these sites is compliance-sensitive.

## Index cleanup (purge)

`POST /api/maintenance/purge {"days": 60}` deletes jobs older than N days (by `posted_date`, or
`ingested_at` when unknown). Explicit action only — never automatic. Backed by
`WeaviateStore.purge_older_than`.

## Text cleanup

Job titles/companies/descriptions are repaired for mojibake (mis-decoded UTF-8) at ingest via
`normalize.fix_mojibake` (`ftfy`). Dedup also collapses cosmetic repost variations ("(Remote)", bracketed
qualifiers) via `normalize_title`.

## Compliance (non-negotiable)
- robots.txt respected before every crawl; disallowed paths skipped + logged.
- Only unauthenticated public data; no cookies/auth bypass; no PII collection.
- `blocklist.yaml` honored. High-risk sources (JobSpy) are off by default.
