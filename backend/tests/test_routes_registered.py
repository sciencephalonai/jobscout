"""Regression safety net: every API route must stay mounted across refactors.

This captures the exact (method, path) set the app exposed before the
service-layer / router-split refactor. If a route disappears or changes path,
this fails — so the refactor can't silently break an endpoint. Dependency-free
(no Weaviate/DuckDB needed; only imports the app object).
"""

from __future__ import annotations

from jobscout.api.main import app

# Baseline captured pre-refactor. Do NOT trim — only ADD when a new endpoint ships.
EXPECTED_ROUTES: set[tuple[str, str]] = {
    ("DELETE", "/api/profiles/{profile_id}"),
    ("GET", "/api/companies"),
    ("GET", "/api/jobs"),
    ("GET", "/api/jobs/by-state"),
    ("GET", "/api/jobs/{job_id}"),
    ("GET", "/api/profiles"),
    ("GET", "/api/profiles/{profile_id}"),
    ("GET", "/api/scheduler"),
    ("GET", "/api/sources/overrides"),
    ("GET", "/api/sources/status"),
    ("GET", "/api/stats"),
    ("POST", "/api/companies"),
    ("POST", "/api/companies/refresh"),
    ("POST", "/api/enrich/run"),
    ("POST", "/api/maintenance/purge"),
    ("POST", "/api/match"),
    ("POST", "/api/match/upload"),
    ("POST", "/api/profiles"),
    ("POST", "/api/profiles/{profile_id}/job-state"),
    ("POST", "/api/scheduler"),
    ("POST", "/api/search/run"),
    ("POST", "/api/sources/overrides"),
    ("GET", "/api/profiles/{profile_id}/pipeline"),
    ("GET", "/api/saved-searches"),
    ("POST", "/api/saved-searches"),
    ("POST", "/api/saved-searches/{search_id}/seen"),
    ("DELETE", "/api/saved-searches/{search_id}"),
    # Operator console, mounted via include_router (api/admin.py).
    ("GET", "/api/admin/users"),
    ("PATCH", "/api/admin/users/{user_id}"),
    ("GET", "/api/admin/users/{user_id}/usage"),
    ("GET", "/api/admin/metrics"),
}


def _actual_routes() -> set[tuple[str, str]]:
    # The OpenAPI schema, not app.routes: newer FastAPI keeps an included router
    # (e.g. /api/admin) as one path-less entry in app.routes.
    return {
        (method.upper(), path)
        for path, ops in app.openapi()["paths"].items()
        if path.startswith("/api")
        for method in ops
    }


def test_all_baseline_routes_still_mounted():
    actual = _actual_routes()
    missing = EXPECTED_ROUTES - actual
    assert not missing, f"Routes lost in refactor: {sorted(missing)}"


def test_route_ordering_by_state_before_path_param():
    # /api/jobs/by-state must be declared BEFORE /api/jobs/{job_id} or the literal
    # path is shadowed by the path param. Assert relative declaration order.
    paths = [getattr(r, "path", "") for r in app.routes]
    assert "/api/jobs/by-state" in paths and "/api/jobs/{job_id}" in paths
    assert paths.index("/api/jobs/by-state") < paths.index("/api/jobs/{job_id}")

# --- Round 6 Sprint D: API-docs drift guard (scripts/check_api_docs.py) ---

def _load_check_api_docs():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "check_api_docs.py"
    spec = importlib.util.spec_from_file_location("check_api_docs", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_check_api_docs_passes_on_shipped_docs():
    """docs/api.md + docs/api-notes.md only reference live /api paths."""
    assert _load_check_api_docs().main() == 0


def test_check_api_docs_flags_a_stale_path(tmp_path, monkeypatch):
    """A reference to a non-existent /api path must fail the check."""
    mod = _load_check_api_docs()
    fake = tmp_path / "notes.md"
    fake.write_text("See `/api/jobs` and `/api/totally/made/up` for details.\n")
    monkeypatch.setattr(mod, "DOCS", [fake])
    assert mod.main() == 1


def test_check_api_docs_accepts_included_router_paths(tmp_path, monkeypatch):
    """Newer FastAPI wraps include_router() routers as one path-less entry in
    app.routes; a doc naming a router-mounted route (/api/admin/*) must pass."""
    mod = _load_check_api_docs()
    fake = tmp_path / "notes.md"
    fake.write_text("See `/api/admin/users` and `/api/admin/users/{user_id}/usage`.\n")
    monkeypatch.setattr(mod, "DOCS", [fake])
    assert mod.main() == 0
