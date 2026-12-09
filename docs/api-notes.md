# API — design notes

The **endpoint reference** — every path, its params, request/response schemas —
is the live **Swagger UI at `/docs`**, generated from the FastAPI routes, so it
can't drift. Endpoint-specific "why" lives in that route's docstring (shown in
Swagger). This file holds only the rationale that spans several routes.

`scripts/check_api_docs.py` (part of `scripts/check.sh`) fails the build if this
file or `api.md` names an `/api/…` path the app no longer serves.

---

## Auth model (today: single-user local)

Unauthenticated on localhost, built with a multi-tenancy seam so real login
drops in without a data-leak risk: every profile-scoped route is
ownership-guarded and returns **404 (not 403)** to a non-owner, so the whole
IDOR class is structurally impossible ([`multi-tenancy.md`](multi-tenancy.md)).
Global-write routes (`PUT /api/settings`, `POST /api/scheduler`,
`POST /api/sources/overrides`, `POST /api/maintenance/purge`) write the server
`.env` / toggle shared scrapers / mutate the global index — open while
`single_user_mode`, **403 once hosting**. The operator-monitoring router
(`api/admin.py`) is always mounted; every route in it runs
`require_admin` (open while `single_user_mode`, then `users.is_admin` only).

**Optional Auth0 login.** Setting `AUTH0_DOMAIN` turns on real login:
`api/deps.current_user_id` verifies the Bearer JWT (RS256 via JWKS, iss/aud
checked) and resolves/auto-provisions the `users` row from the token `sub`.
`REQUIRE_AUTH=true` makes a missing/invalid token a **401**; unset, the local
single-user fallback is unchanged. See [`auth-and-hosting.md`](auth-and-hosting.md).

## Cost — which calls spend LLM / embedding quota

`POST /api/search/run`, a recommendation refill from
`GET /api/jobs?recommendation_only=true`, `POST /api/companies/refresh`, and
`POST /api/match/upload` each spend DeepSeek (enrichment) + Gemini (embedding)
— ~one of each per new job. Gemini free tier is ~1,000 embeds/day; a run is
capped (`settings.embed_daily_budget`, default 500) and stops with a recorded
reason rather than silently dropping the rest. `POST /api/match` (resume text)
and `GET /api/jobs/{id}/profile-fits` (deterministic) spend nothing.
`POST /api/match/deep/{job_id}` bills ~$0.001–0.003 DeepSeek, on-demand only,
and is persisted by `(job, profile, fingerprint)` — never re-billed, invalidated
when the resume/profile changes.
`POST /api/profiles/{id}/tailor/{job_id}` spends one LLM call for the content
plan (default LaTeX engine → PDF + DOCX + before/after AI-reduction metrics),
skipped when an up-to-date build for the same fingerprint already exists; the
`…/tailored/{job_id}/pdf`, `…/tailored/{job_id}/metrics` and
`/api/profiles/{id}/dashboard` reads spend nothing.

## Route ordering

`/api/jobs/by-state` is declared **before** `/api/jobs/{job_id}` so the literal
path wins over the path param — any new literal sub-path under `/api/jobs/`
must go above the `{job_id}` route.

## Lifecycle

Ingest stamps `is_active`; it's re-checked only by a full-board Greenhouse
snapshot during `POST /api/companies/refresh` (a re-listed job is revived
without re-embedding). Retention prunes jobs older than `RETENTION_DAYS` after
each ingest, plus explicit `POST /api/maintenance/purge`. Account data:
`GET /api/users/me/export` and `DELETE /api/users/me/data` are `current_user_id`
-scoped (profiles + their resumes/tailored/pipeline + saved searches).
