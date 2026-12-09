# Known advisories

Build/test warnings that are **triaged and accepted**, not ignored. Each has a
decision and a trip-wire (a test) that fails when the upstream cause goes away.
`scripts/check.sh` stays green; these are advisory only.

---

## `google-genai`: `_UnionGenericAlias` DeprecationWarning

```
DeprecationWarning: '_UnionGenericAlias' is deprecated and slated for removal in Python 3.17
  google/genai/types.py  from typing import ... _UnionGenericAlias
```

- **Decision:** suppressed via a scoped `filterwarnings` entry in
  `pyproject.toml` `[tool.pytest.ini_options]` (matches only this message; the
  leading `"default"` keeps every other warning visible).
- **Why not fix at source:** the private-name import is in the `google-genai`
  SDK, not our code. Upgraded to `google-genai==2.22.0` (latest as of
  2026-09-10) — the line is still there. Nothing to fix on our side.
- **Why safe to accept:** the name is only *removed* in Python 3.17. We run on
  3.14. Zero runtime effect today.
- **Trip-wire:** `backend/tests/test_known_advisories.py::test_google_genai_still_imports_private_union_alias`
  reloads `google.genai.types` and asserts the warning still fires. When a
  `google-genai` release stops importing the private name, that test fails —
  delete the `filterwarnings` entry and this section.
- **Hard deadline:** if it is still unfixed upstream when Python 3.16 ships
  (one release before the 3.17 removal — a deliberate early-warning margin),
  either pin Python < 3.17 or replace `google-genai`.

---

## Starlette `TestClient`: `httpx` → `httpx2` deprecation

```
StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
  starlette/testclient.py
```

- **Decision:** suppressed via a scoped `filterwarnings` entry in
  `pyproject.toml`. **Not** adopting `httpx2`.
- **Source:** Starlette's test client only. The app's own HTTP layer
  (`backend/jobscout/adapters/base.py` `CompliantHttpClient`, which carries the
  compliance rules for all outbound scraping) uses `httpx` directly and is
  untouched by this — `httpx2` would never enter that path.
- **Why reject (Round 7 Sprint 3 `/llm-council`, unanimous):** `httpx2` is a
  pre-1.0 rename of `httpx` by the same authors; adopting it adds a second
  HTTP + TLS stack to the dependency tree (`httpx2`, `httpcore2`, `truststore`
  — the last reaches into the OS trust store) to silence a string that only
  prints during `pytest`. No functional gain, no user-facing effect, more
  supply-chain surface on a security-relevant project. Upgrading Starlette
  (1.3.1 → 1.6.0) does not help — newer Starlette pushes `httpx2` harder.
- **Trip-wire:** `backend/tests/test_known_advisories.py::test_starlette_testclient_still_falls_back_to_httpx`
  asserts the warning still fires. It stops firing when Starlette either drops
  the `httpx` fallback branch (→ `httpx2` becomes mandatory, revisit) or removes
  the deprecation. Either way: delete the `filterwarnings` entry and this
  section, and adopt `httpx2` then.
- **Hard deadline:** none. Unlike the google-genai advisory there is no external
  removal date — the trip-wire is the only reopener.
