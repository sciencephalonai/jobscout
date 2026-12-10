"""Reverse canaries for the advisories we suppress in pyproject `filterwarnings`.

Each accepted advisory in `docs/KNOWN_ADVISORIES.md` gets a test here that FAILS
when the upstream cause goes away — so the stale `ignore` filter gets noticed and
removed instead of silently matching nothing forever.

Each canary runs in a fresh subprocess (`-W always`) rather than
`importlib.reload`: reloading `starlette.testclient` / `google.genai.types`
in-process rebinds their classes for the rest of the session, which could bite a
later test that captured the pre-reload class. A subprocess is both safer and a
truer "does this still warn on a clean import" check.

Round 7 Sprint 2–3. No advisory is open right now: the google-genai
`_UnionGenericAlias` and Starlette `httpx2` canaries tripped (google-genai
stopped importing the private name; google-genai and openai now require
`httpx2`), so their filters, sections and tests were removed. Add a new canary
here next to any new `ignore` filter.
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
