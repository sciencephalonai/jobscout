"""Reverse canaries for the advisories we suppress in pyproject `filterwarnings`.

Each accepted advisory in `docs/KNOWN_ADVISORIES.md` gets a test here that FAILS
when the upstream cause goes away — so the stale `ignore` filter gets noticed and
removed instead of silently matching nothing forever.

Each canary runs in a fresh subprocess (`-W always`) rather than
`importlib.reload`: reloading `starlette.testclient` / `google.genai.types`
in-process rebinds their classes for the rest of the session, which could bite a
later test that captured the pre-reload class. A subprocess is both safer and a
truer "does this still warn on a clean import" check.

Round 7 Sprint 2–3.
"""

from __future__ import annotations

import subprocess
import sys


def _import_stderr(module: str) -> str:
    """Import *module* in a fresh `-W always` interpreter; return its stderr."""
    proc = subprocess.run(
        [sys.executable, "-W", "always", "-c", f"import {module}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"importing {module} failed:\n{proc.stderr}"
    return proc.stderr


def test_google_genai_still_imports_private_union_alias():
    """`google-genai`'s types.py does `from typing import _UnionGenericAlias`
    (Python 3.17 removes it). We `ignore` that DeprecationWarning in
    pyproject.toml. When a google-genai release stops importing the private
    name this canary stops seeing the warning and fails — delete the filter
    entry and the google-genai section of docs/KNOWN_ADVISORIES.md.
    """
    stderr = _import_stderr("google.genai.types")
    assert "_UnionGenericAlias" in stderr, (
        "google-genai no longer triggers the _UnionGenericAlias DeprecationWarning "
        "— remove the matching `ignore` from [tool.pytest.ini_options] "
        "filterwarnings and the google-genai section of docs/KNOWN_ADVISORIES.md."
    )


def test_starlette_testclient_still_falls_back_to_httpx():
    """Starlette's TestClient warns "install httpx2" because `httpx2` is not
    installed and it falls back to `httpx`. We `ignore` that warning rather than
    add a 2nd HTTP stack (Round 7 Sprint 3). This fails when the warning stops
    firing — Starlette dropped the fallback (httpx2 now mandatory → adopt it) or
    removed the deprecation. Either way: drop the filter + the KNOWN_ADVISORIES
    section, install httpx2 if now required.
    """
    stderr = _import_stderr("starlette.testclient")
    assert "starlette.testclient" in stderr and "httpx2" in stderr, (
        "Starlette's TestClient no longer warns about httpx/httpx2 — remove the "
        "matching `ignore` from filterwarnings and the Starlette section of "
        "docs/KNOWN_ADVISORIES.md (and `pip install httpx2` if it's now required)."
    )
