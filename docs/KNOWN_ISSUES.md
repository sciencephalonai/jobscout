# Known issues

Open defects that are documented but not yet fixed. Close the top item before any hosted or public
deploy. Track status in [`ROADMAP-CURRENT.md`](ROADMAP-CURRENT.md) (item M7).

## MAJOR: shared write routes have no admin check

**Status:** open. **Blocks:** hosting / public deploy (`single_user_mode=False`). **Local use:** not
affected (one local user owns everything).

`api/deps.require_admin` guards only the operator routes (`PUT /api/settings`, `POST /api/scheduler`,
`/api/maintenance/*`, `POST /api/sources/overrides`, `/api/admin/*`). The routes below change shared,
cross-user state or spend the shared API keys, and none of them call `require_admin`. Once hosted, any
signed-in user can call them.

| Method | Path | Handler (`backend/jobscout/api/main.py`) | What any signed-in user can do |
|---|---|---|---|
| POST | `/api/search/run` | `trigger_search_run` | Start an ingestion run: fetches every enabled source, spends the shared DeepSeek/NVIDIA enrichment and Gemini embedding quota |
| POST | `/api/enrich/run` | `enrich_run` | Start a bulk enrichment pass over the shared index (shared LLM quota) |
| POST | `/api/companies` | `upsert_company` | Add or edit a company in the shared registry that every user's ingestion reads |
| POST | `/api/companies/refresh` | `refresh_watchlist` | Re-fetch the whole company watchlist (ingestion + embedding quota) |
| POST | `/api/companies/discover` | `discover_companies` | Run company discovery (outbound fetches to ATS boards) |
| POST | `/api/companies/sync-from-seed` | `sync_companies_from_seed` | Overwrite the shared registry from the seed file |
| POST | `/api/companies/export-to-seed` | `export_companies_to_seed` | Write the registry to the seed file on the server's disk |
| POST | `/api/companies/validate` | `validate_company_ats` | Make outbound ATS probes (read-only, but costs rate-limit budget) |
| POST | `/api/companies/parse-url` | `parse_company_from_url` | Parse an ATS URL (light; listed for completeness) |

How this list was produced: every non-GET route in `app.openapi()` was checked for a `require_admin`
dependency or call. Profile, resume, match, tailor, job-state and saved-search writes are excluded on
purpose: they are per-user and scoped by `enforce_profile_ownership` / `current_user_id`.

**Fix direction (not done):** add `Depends(require_admin)` (or call `require_admin(request)`) to the routes
above, keep them open in `single_user_mode`, add a 403 test per route in hosted mode, and mark them
admin-gated in [`api.md`](api.md). Until then, do not set `single_user_mode=False` on a reachable host.
