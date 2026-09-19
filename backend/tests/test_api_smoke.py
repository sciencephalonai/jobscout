"""API smoke tests — the behavior safety net for the api/main.py refactor.

Hits real route → handler paths with a fake vector store + in-memory DuckDB
(see conftest). Asserts status + response shape, so a refactor that moves code
between modules can't silently break an endpoint's contract.
"""

from __future__ import annotations

import jobscout.api.main as main
import jobscout.resume as resume
import jobscout.services.ingestion_service as ingestion_service
from jobscout.config import settings


class _FakeAdapter:
    """Minimal JobSourceAdapter that yields canned US raw dicts (no network)."""

    name = "greenhouse"  # a real source name so authority/registry logic is happy

    def search(self, keywords, location, results_wanted, since, http):  # noqa: ANN001
        yield {
            "title": "Data Engineer", "company": "Acme", "url": "http://x/de1",
            "location": "New York, NY", "description": "Build pipelines.",
            "source_job_id": "de1",
        }


def _patch_ingestion(monkeypatch):  # noqa: ANN001
    """Make _run_ingestion run fully offline: fake adapters + enrich + embed.
    _run_ingestion now lives in ingestion_service, so patch its namespace."""
    monkeypatch.setattr(ingestion_service, "_build_adapters", lambda _cfg: [_FakeAdapter()])
    monkeypatch.setattr(ingestion_service, "extract_enrichment", lambda *a, **k: {
        "yoe_min": 1, "yoe_max": 3, "visa_sponsorship": "not_mentioned",
        "skills": ["python", "sql"], "seniority": "mid",
        "security_clearance": "none", "citizenship_required": False,
        "employer_type": "for_profit", "company_size_bucket": "51-200",
    })
    monkeypatch.setattr(ingestion_service, "embed_jobs_batch", lambda jobs: [[0.0] * 8 for _ in jobs])


def test_search_run_ingestion_offline(client, monkeypatch):
    """POST /api/search/run runs the ingestion orchestration end-to-end against the
    fake store (background task executes under TestClient) without network/LLM."""
    _patch_ingestion(monkeypatch)
    r = client.post("/api/search/run", json={"keywords": ["data engineer"], "results_wanted": 2})
    assert r.status_code == 200
    assert isinstance(r.json(), list)  # RunLog stubs returned immediately


def test_jobs_list(client):
    r = client.get("/api/jobs?page_size=5")
    assert r.status_code == 200
    body = r.json()
    assert "jobs" in body and "total" in body and isinstance(body["jobs"], list)


def test_jobs_filters_and_match_sort_with_profile(client):
    pid = client.post("/api/profiles", json={"label": "t", "skills": ["python"]}).json()["id"]
    r = client.get(f"/api/jobs?profile_id={pid}&sort=match&exp=entry&everify=true")
    assert r.status_code == 200
    assert "jobs" in r.json()


def test_shared_job_filters_reach_both_jobs_and_count_since(client):
    """Round 10 S2: /api/jobs and /api/jobs/count-since both build their
    filters from ONE shared dependency (_countable_job_filters) instead of
    two independently hand-declared param lists that could silently drift.
    Verified via the actual OpenAPI schema (not a hand-picked few fields) —
    every field CountableJobFilters declares must be a recognized query
    param on BOTH endpoints."""
    schema = main.app.openapi()
    jobs_params = {p["name"] for p in schema["paths"]["/api/jobs"]["get"]["parameters"]}
    count_params = {
        p["name"] for p in schema["paths"]["/api/jobs/count-since"]["get"]["parameters"]
    }
    shared_fields = set(main.CountableJobFilters.model_fields.keys())
    assert shared_fields, "the shared model must not be empty"
    assert shared_fields <= jobs_params
    assert shared_fields <= count_params


def test_shared_job_filters_values_actually_flow_through(client, monkeypatch):
    """Round 10 S2-review: the OpenAPI-schema test above only proves the
    param NAMES are declared on both endpoints — it would still pass if a
    value were silently dropped somewhere in the dependency chain (e.g.
    `list_jobs`'s unpack-from-`shared` block forgets one). Prove the
    VALUES reach each endpoint's real filter-building call, for every
    shared field, not a hand-picked few."""
    import jobscout.api.main as main

    captured_jobs: dict = {}
    monkeypatch.setattr(main, "build_filters", lambda **kw: captured_jobs.update(kw) or None)
    captured_count: dict = {}
    monkeypatch.setattr(
        main, "_count_matches",
        lambda store, filters, since: captured_count.update(filters) or 0,
    )
    # A truthy `q` with few results trips list_jobs's real, unrelated
    # sparse-results auto-fetch (`if q and ... and result.total <
    # AUTOFETCH_MIN_RESULTS`) — a genuine background ingestion task that
    # hits real adapters; `_block_real_network` (conftest, autouse) makes
    # each request fail, but the retry/backoff still burns real wall-clock
    # time across every registered company. The conftest `client` fixture's
    # `execute_search` stub only returns 2 fake jobs (below the threshold)
    # — override it here to return enough that the guard's `total <
    # AUTOFETCH_MIN_RESULTS` is false, so autofetch never fires. Simpler and
    # safer than monkeypatching the autofetch functions themselves, which
    # would skip their own `_autofetch_inflight` cleanup and leak dedup
    # state into later tests.
    from jobscout.models import JobsResponse

    def fake_execute_search(**kw):
        # q/alpha go straight to execute_search, never through build_filters —
        # capture them here so the loop below can check every shared field
        # via whichever call site actually receives it.
        captured_jobs["q"] = kw.get("q")
        captured_jobs["alpha"] = kw.get("alpha")
        return JobsResponse(jobs=[], total=10, page=1, page_size=20, facets={})

    monkeypatch.setattr(main, "execute_search", fake_execute_search)

    probe = {
        "q": "zzz-probe-zzz", "remote": ["remote"], "visa": ["yes"], "exp": ["entry"],
        "source": ["greenhouse"], "company_size": ["1-50"], "employer_type": ["for_profit"],
        "cap_exempt": ["yes"], "security_clearance": ["none"],
        "exclude_no_sponsorship": True, "h1b_sponsor": True, "everify": True,
        "date_range": "7d", "alpha": 0.9,
    }
    qs = "&".join(
        f"{k}={v}" for k, values in probe.items()
        for v in (values if isinstance(values, list) else [values])
    )
    client.get(f"/api/jobs?{qs}")
    client.get(f"/api/jobs/count-since?since=2020-01-01T00:00:00Z&{qs}")

    for field in main.CountableJobFilters.model_fields:
        # q/alpha are captured via the execute_search mock above (they go
        # straight there, never through build_filters); every other field
        # is captured via the build_filters mock. Either way, captured_jobs
        # ends up with all 14 by the time we check.
        assert captured_jobs.get(field) == probe[field], f"{field} did not reach /api/jobs's filter-building"
        assert captured_count.get(field) == probe[field], f"{field} did not reach /api/jobs/count-since's _count_matches"


def test_sync_frontend_api_port_defaults_to_8000_bare(monkeypatch, tmp_path):
    """A bare `uvicorn ...:app --reload` (no --port) must write 8000 —
    uvicorn's own real default — not silently leave a stale value from an
    earlier `scripts/run.sh` run (which prefers 8001) in place."""
    (tmp_path / "frontend").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.sys, "argv", ["uvicorn", "backend.jobscout.api.main:app", "--reload"])
    main._sync_frontend_api_port()
    assert (tmp_path / "frontend" / ".env.local").read_text() == "VITE_API_PORT=8000\n"


def test_sync_frontend_api_port_honors_explicit_port(monkeypatch, tmp_path):
    (tmp_path / "frontend").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.sys, "argv", ["uvicorn", "backend.jobscout.api.main:app", "--port", "8001"])
    main._sync_frontend_api_port()
    assert (tmp_path / "frontend" / ".env.local").read_text() == "VITE_API_PORT=8001\n"


def test_sync_frontend_api_port_never_raises_with_no_frontend_dir(monkeypatch, tmp_path):
    """Best-effort: a repo checked out without a frontend/ dir must not crash startup."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.sys, "argv", ["uvicorn", "backend.jobscout.api.main:app"])
    main._sync_frontend_api_port()  # must not raise
    assert not (tmp_path / "frontend").exists()


def test_jobs_count_since(client):
    """Round 9 S3-T2: the browse-view 'N new jobs' banner endpoint."""
    r = client.get("/api/jobs/count-since?since=2020-01-01T00:00:00Z")
    assert r.status_code == 200
    assert isinstance(r.json()["count"], int)


def test_jobs_count_since_rejects_bad_timestamp(client):
    r = client.get("/api/jobs/count-since?since=not-a-date")
    assert r.status_code == 422


def test_profiles_crud(client):
    created = client.post("/api/profiles", json={"label": "p1", "skills": ["sql"]})
    assert created.status_code == 200
    pid = created.json()["id"]
    assert any(p["id"] == pid for p in client.get("/api/profiles").json())
    assert client.get(f"/api/profiles/{pid}").status_code == 200
    assert client.delete(f"/api/profiles/{pid}").status_code == 200


def test_profile_edit_persists_the_full_canonical_resume_text(client):
    original = "Alex Example\nExperience: Python and SQL\n" + ("evidence " * 4_000)
    created = client.post("/api/profiles", json={"label": "p1", "resume_text": original})
    assert created.status_code == 200
    profile = created.json()
    profile["skills"] = ["python", "sql"]
    profile["target_titles"] = ["data engineer"]
    profile["resume_text"] = original + "\nNew project: FastAPI."

    updated = client.put(f"/api/profiles/{profile['id']}", json=profile)
    assert updated.status_code == 200
    saved = client.get(f"/api/profiles/{profile['id']}").json()
    assert saved["resume_text"] == profile["resume_text"]
    assert saved["skills"] == ["python", "sql"]


def test_structured_stale_flips_on_raw_text_edit_and_clears_on_structured_edit(client):
    # A profile that has both raw text and a typed structured view.
    created = client.post("/api/profiles", json={
        "label": "p", "resume_text": "Original text.", "structured_resume": {"summary": "orig"},
    }).json()
    assert created["structured_stale"] is False

    # Raw-text edit (structured unchanged) → typed cards now lag → flag True.
    created["resume_text"] = "Edited text with new content."
    client.put(f"/api/profiles/{created['id']}", json=created).raise_for_status()
    assert client.get(f"/api/profiles/{created['id']}").json()["structured_stale"] is True

    # A structured edit makes structured the source again → flag clears.
    p = client.get(f"/api/profiles/{created['id']}").json()
    p["structured_resume"]["summary"] = "revised"
    client.put(f"/api/profiles/{created['id']}", json=p).raise_for_status()
    assert client.get(f"/api/profiles/{created['id']}").json()["structured_stale"] is False


def test_profile_can_attach_a_saved_resume_without_losing_preferences(client):
    source = client.post(
        "/api/profiles",
        json={
            "label": "complete resume",
            "skills": ["python", "sql", "pytorch"],
            "target_titles": ["machine learning engineer"],
            "resume_text": "EDUCATION\nExample University\n\nPROJECTS\nBuilt a model.",
        },
    ).json()
    target = client.post(
        "/api/profiles",
        json={
            "label": "matcher preferences",
            "skills": ["docker"],
            "target_titles": ["data engineer"],
            "needs_sponsorship": True,
        },
    ).json()

    attached = client.post(
        f"/api/profiles/{target['id']}/attach-resume/{source['id']}"
    )
    assert attached.status_code == 200
    saved = attached.json()
    assert saved["resume_text"] == source["resume_text"]
    assert [section["heading"] for section in saved["resume_sections"]] == ["Education", "Projects"]
    assert saved["skills"] == ["python", "sql", "pytorch", "docker"]
    assert saved["target_titles"] == ["data engineer", "machine learning engineer"]
    assert saved["needs_sponsorship"] is True


def test_original_resume_can_be_downloaded_locally(client, monkeypatch, tmp_path):
    monkeypatch.setattr(resume.settings, "resume_storage_dir", str(tmp_path))
    created = client.post(
        "/api/profiles",
        json={"label": "p1", "resume_filename": "resume.txt", "resume_content_type": "text/plain"},
    ).json()
    resume.store_original_resume(created["id"], "resume.txt", b"original resume")
    downloaded = client.get(f"/api/profiles/{created['id']}/resume")
    assert downloaded.status_code == 200
    assert downloaded.content == b"original resume"
    assert downloaded.headers["content-type"].startswith("text/plain")


def test_job_state_and_by_state(client):
    pid = client.post("/api/profiles", json={"label": "p"}).json()["id"]
    r = client.post(f"/api/profiles/{pid}/job-state", json={"job_id": "j1", "status": "saved"})
    assert r.status_code == 200
    listed = client.get(f"/api/jobs/by-state?profile_id={pid}&status=saved")
    assert listed.status_code == 200
    assert any(j["job_id"] == "j1" for j in listed.json()["jobs"])


def test_saved_searches_crud(client):
    created = client.post("/api/saved-searches", json={"label": "DE", "filters": {"q": "data engineer"}})
    assert created.status_code == 200
    sid = created.json()["id"]
    rows = client.get("/api/saved-searches").json()
    assert any(s["id"] == sid and "new_count" in s for s in rows)
    assert client.post(f"/api/saved-searches/{sid}/seen").status_code == 200
    assert client.delete(f"/api/saved-searches/{sid}").status_code == 200


def test_pipeline_stages_and_note(client):
    pid = client.post("/api/profiles", json={"label": "p"}).json()["id"]
    # Apply, add a note, then advance to interview.
    client.post(f"/api/profiles/{pid}/job-state", json={"job_id": "j1", "status": "applied", "note": "referred by X"})
    client.post(f"/api/profiles/{pid}/job-state", json={"job_id": "j1", "status": "interview"})
    pipe = client.get(f"/api/profiles/{pid}/pipeline").json()
    assert any(j["job_id"] == "j1" for j in pipe["jobs"])
    assert pipe["stages"]["j1"]["stage"] == "interview"
    assert pipe["stages"]["j1"]["note"] == "referred by X"   # note preserved across stage change


def test_operations_endpoints(client):
    # /api/scheduler reflects settings.scheduler_enabled (SCHEDULER_ENABLED in
    # .env) — a runtime-configurable value, not a fixed default. Asserting a
    # literal here breaks the moment a user legitimately toggles it.
    assert client.get("/api/scheduler").json()["enabled"] is settings.scheduler_enabled
    assert client.get("/api/sources/overrides").status_code == 200
    assert client.post("/api/sources/overrides", json={"jobspy": True}).json().get("jobspy") is True
    client.post("/api/sources/overrides", json={"jobspy": False})  # reset
    assert client.get("/api/stats").status_code == 200
    purged = client.post("/api/maintenance/purge", json={"days": 99999})
    assert purged.status_code == 200 and purged.json()["deleted"] == 0
