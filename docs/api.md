# API reference

The endpoint reference — every path, its query/body params, and the
request/response schemas — is the **live Swagger UI**, generated from the
FastAPI routes themselves so it can never drift:

> **http://localhost:8001/docs** (or `/redoc`)

Each route's docstring (shown in Swagger) carries its own "why" where it isn't
obvious from the signature.

Cross-cutting rationale that a single route can't express — the auth model,
which calls cost LLM/embedding quota, route-ordering quirks, job-index and
account-data lifecycle — is in **[`api-notes.md`](api-notes.md)**.

*(This file used to hand-maintain a table of all ~60 endpoints. It drifted — it
was missing 7 real routes — because it duplicated what FastAPI already tracks.
`scripts/check_api_docs.py` now guards `api-notes.md` against the same rot.)*
