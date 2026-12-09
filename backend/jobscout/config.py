"""Application settings, loaded from the environment / `.env`.

Every knob is documented in `env.example`. Settings are read once at import
time into the module-level ``settings`` singleton; tests monkeypatch fields
on that object directly.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    # USAJobs (data.usajobs.gov) — free API key from developer.usajobs.gov. The
    # email is sent as the required User-Agent header. Both must be set for the
    # opt-in USAJobs adapter to run.
    usajobs_api_key: str = ""
    usajobs_email: str = ""
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    # Structured enrichment, resume parsing, and on-demand deep matching use an
    # OpenAI-compatible chat endpoint. NVIDIA is an alternate provider, not a
    # second mandatory dependency, so only one provider is active at a time.
    llm_provider: str = "deepseek"
    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = "z-ai/glm-5.2"
    google_api_key: str = ""
    # gemini-embedding-001 → 3072-dim output. The width is pinned separately as
    # embed.EMBED_DIM and enforced on every write (the Weaviate index is
    # dimension-locked); changing this model to one of a different width means a
    # deliberate reindex, not just an env override.
    embed_model: str = "gemini-embedding-001"
    weaviate_url: str = "http://localhost:8080"
    # Vector-store write target: "both" (local always + cloud best-effort mirror),
    # "cloud" (cloud primary, auto-degrades to local if unreachable), or "local".
    # Effective mode also depends on whether cloud creds are present + reachable.
    storage_mode: str = "both"
    # Weaviate Cloud (WCD). When both are set, the store connects to the cloud
    # cluster instead of a local instance. cluster_url is the REST endpoint
    # (with or without an https:// scheme).
    weaviate_cluster_url: str = ""
    weaviate_api_key: str = ""
    enrich_batch_size: int = 20
    ingest_interval_hours: int = 6
    # Daily auto-refresh scheduler. OFF by default — a daily crawl can exhaust the
    # Gemini free embedding tier (1,000/day). Enable via /api/scheduler or env once a
    # paid tier / local embeddings remove the ceiling.
    scheduler_enabled: bool = False
    scheduler_hour: int = 6   # local hour to run the daily refresh when enabled
    # Max embeddings spent per watchlist-refresh run. Round 9: was 500 — HALF
    # the real Gemini free-tier ceiling (1,000/day) — chosen as a round number,
    # not derived from anything that actually needed that much headroom.
    # Raised to 900: still leaves a 10% buffer under the hard external limit
    # (protects the LAST batch of a run from an off-by-a-few 429 if usage
    # estimates ever drift) without leaving free quota unused. The per-adapter
    # protections that scale off this value (e.g. `raw_cap = max(budget*4, 200)`
    # in ingestion_service.py) scale proportionally — nothing else to adjust.
    # If two manual "Get latest jobs" runs land in the same day, the SECOND can
    # still hit the real API's 429 — already handled cleanly (EmbeddingQuotaError
    # stops that run, doesn't crash).
    embed_daily_budget: int = 900
    # Parallel source-fetch workers for ingestion (1 = sequential legacy behavior).
    ingest_fetch_workers: int = 6
    # Parallel LLM enrichment workers per ingestion run. Enrichment (one
    # chat-completion call per new job) was the dominant per-job latency in the
    # ingest pipeline — sequential enrichment of e.g. 200 new jobs at ~1s/call
    # is 200s+ before any of them are visible, dwarfing the (already
    # parallelized) fetch phase and the (already batched) embed phase.
    enrich_workers: int = 8
    # Round 10: confirmed directly that concurrent user-facing reads queue up
    # behind ingestion's Weaviate write traffic during an active refresh (5
    # concurrent /api/jobs calls all finished in lockstep at ~6.8s during a
    # refresh, vs instant for a Weaviate-free endpoint at the same time) —
    # the single shared Weaviate instance gets saturated by back-to-back
    # writes with no gaps. Writes are already sequential (no thread pool to
    # throttle there), so the lever is pacing: a small sleep between each
    # upsert leaves Weaviate room to interleave a concurrent read instead of
    # processing the whole write burst uninterrupted. 0 disables (legacy,
    # fastest-possible ingestion, worst read responsiveness during a run).
    ingest_write_pace_seconds: float = 0.05
    # First-run seed: when the index is empty and an embedding key is present, run
    # ONE bounded background ingest over the fastest keyless sources so a fresh
    # deployment isn't empty. Runs once (a persisted marker prevents repeats).
    # Bounded well under embed_daily_budget so it can't eat the day's quota.
    seed_on_first_run: bool = True
    seed_job_count: int = 150
    # Freshness is kept live, not frozen: at the end of each ingest, jobs whose
    # posting is older than this are purged (reusing WeaviateStore.purge_older_than),
    # so the index is a rolling recent window instead of accumulating stale postings.
    # Deliberately > GHOST_STALE_DAYS (45): a job first gets a visible "ghost risk"
    # badge, then a grace period, and is only removed once it is well past useful —
    # this respects the "flag it, let the user decide" design instead of pre-empting it.
    # 0 disables retention entirely.
    retention_days: int = 60
    relational_db_path: str = "./jobscout.duckdb"
    # DB seam: which RelationalStore backend make_relational_store builds. Only
    # "duckdb" exists today; a "postgres" backend is a future drop-in (the store
    # SQL is already portable). See docs/multi-tenancy.md.
    relational_backend: str = "duckdb"
    # Blob seam: which BlobStore backend stores original resume/tailored files.
    # "local" = local disk (today); "s3"/"gcs" are future drop-ins for multi-instance.
    blob_backend: str = "local"
    # Original resume files stay on this local machine. Parsed, editable text
    # remains in the DuckDB profile JSON so matching never depends on a PDF.
    resume_storage_dir: str = "./data/resumes"
    # Path to the user's private resume-writing toolkit (canonical facts,
    # presets, DOCX builder, audit gate). Per-user — set RESUME_WRITER_DIR in
    # .env; blank disables resume tailoring.
    resume_writer_dir: str = ""
    # Optional earlier toolkit whose truthfulness/keyword-gap rules feed the
    # planner prompt. Blank = skipped.
    resume_writer_legacy_dir: str = ""
    tailored_resume_storage_dir: str = "./data/tailored-resumes"
    # Which resume generator to use: "latex" (default) builds a PDF + DOCX from the
    # profile's own content via xelatex/pandoc and computes AI-reduction metrics;
    # "node" keeps the legacy private DOCX toolkit (needs RESUME_WRITER_DIR).
    tailor_engine: str = "latex"
    # Directory holding resume_template.tex for the LaTeX engine. Blank → the
    # bundled backend/jobscout/resume_templates/.
    resume_template_dir: str = ""
    # Optional path that exposes the toolkit's `docx` Node dependency. If blank,
    # the service also checks the toolkit and the local user's node_modules.
    resume_writer_node_path: str = ""
    agent_max_attempts: int = 3
    # When true, an on-demand Weaviate backup (jobscout.backup.export_index) runs
    # at the end of each ingest so the local export file stays fresh. Off by
    # default — opt-in; the export is a pure $0 download (no embedding), and data
    # only changes on ingest.
    export_after_ingest: bool = False

    # Multi-tenancy seam. Today JobScout is a single local user who owns everything;
    # every profile/saved-search is stamped with `local_user_id`, and the ONE place
    # that decides "who is calling" is api/deps.current_user_id (returns this).
    # When `single_user_mode` is True the dangerous global routes (settings, maintenance,
    # scheduler, source overrides) stay open (local admin). Flip it False + replace
    # current_user_id's body with a real session/JWT lookup to host multiple users
    # without any private-data leakage. See docs/multi-tenancy.md.
    local_user_id: str = "local"
    single_user_mode: bool = True
    # CORS: allowed browser origins. Default "*" is fine for local/trusted-group use;
    # lock to an explicit list before deployment (see docs/pre-deployment-checklist.md).
    # Wildcard + credentials is invalid per the CORS spec, so credentials are only
    # enabled when a concrete allowlist is set (handled in api/main.py).
    cors_allow_origins: list[str] = ["*"]
    # ── Dormant guard rails (Tier 2) ─────────────────────────────────────────────
    # All OFF by default so single/small-group behavior is byte-identical to today.
    # Flip these before exposing the app to untrusted users — see
    # docs/pre-deployment-checklist.md. Per-account overrides ride on top via
    # entitlements.resolve_limits (users.plan/limits_json).
    rate_limit_enabled: bool = False          # per-IP request throttling
    security_headers_enabled: bool = False    # X-Frame-Options/CSP/etc.
    hsts_enabled: bool = False                 # HSTS header (only meaningful over HTTPS)
    upload_limits_enabled: bool = False       # enforce max_upload_mb + type allowlist
    max_request_mb: float | None = None       # global request-body cap (None = off)
    usage_metering_enabled: bool = False      # RECORD per-account usage (for monitoring) without capping
    quota_enforced: bool = False              # ENFORCE per-account usage caps (implies recording)
    require_auth: bool = False                # 401 without a valid session (gate only)
    # ── Identity (Auth0) + hosting (Supabase) ────────────────────────────────────
    # All blank = today's single local user, zero external services. Mirrors the
    # Leelaa setup (Auth0 for identity, Supabase for Postgres + Storage). See
    # docs/auth-and-hosting.md. Setting AUTH0_DOMAIN wires real login at the
    # api/deps.current_user_id seam; verify tokens against this tenant's JWKS.
    auth0_domain: str = ""                     # e.g. dev-xyz.us.auth0.com
    auth0_audience: str = ""                   # the Auth0 API identifier, e.g. https://api.jobscout.app
    # Supabase Postgres — direct SQL connection string. When set, make_relational_store
    # uses PostgresRelationalStore instead of DuckDB (which stays the local/test fallback).
    database_url: str = ""                     # postgresql://…  (alias: SUPABASE_DB_URL)
    supabase_db_url: str = ""                  # convenience: copied into database_url if that's blank
    # Supabase Storage — when url+key+bucket are set, files go to Supabase instead of local disk.
    supabase_url: str = ""                     # e.g. https://<ref>.supabase.co
    supabase_service_key: str = ""             # service-role key (server-side only; never exposed)
    supabase_storage_bucket: str = "jobscout-files"
    storage_backend: str = "auto"             # auto | local | supabase
    # Default limit VALUES (used by entitlements.resolve_limits; None = unlimited).
    # These are the GLOBAL defaults; a user's plan/limits_json can override per account.
    rate_limit_per_min: int | None = 120
    max_upload_mb: float | None = 10.0
    upload_allowed_types: list[str] = [
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/msword", "text/plain", "application/json", "text/markdown",
    ]
    tailor_per_day: int | None = None
    deep_match_per_day: int | None = None
    llm_spend_per_day: int | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def effective_database_url(self) -> str:
        """Postgres DSN, accepting either DATABASE_URL or SUPABASE_DB_URL."""
        return self.database_url or self.supabase_db_url

    @property
    def auth0_configured(self) -> bool:
        """True once an Auth0 tenant is set — flips on real JWT verification."""
        return bool(self.auth0_domain)

    @property
    def supabase_storage_configured(self) -> bool:
        """True when Supabase Storage is fully configured."""
        return bool(self.supabase_url and self.supabase_service_key and self.supabase_storage_bucket)


settings = Settings()
