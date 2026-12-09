#!/usr/bin/env python3
"""Guard the API docs against endpoint drift.

The endpoint reference is the live Swagger UI (generated from the FastAPI
routes), so it can't go stale. `docs/api.md` (a pointer stub) and
`docs/api-notes.md` (cross-cutting rationale) still *name* specific `/api/…`
paths in prose. If a route is renamed or deleted and the note isn't updated,
that reference rots silently.

This script fails (exit 1) when either doc mentions an `/api/…` path the app no
longer serves. Path params are normalised (`{anything}` -> `{}`). Whitespace is
collapsed first so a hard-wrapped path still matches. Per the spec this only
needs to catch structural rot (delete/rename) on prefixed paths — a bare
suffix like `backfill-lever-descriptions` written without its `/api/` prefix is
deliberately out of scope.

Run standalone or via scripts/check.sh.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "docs" / "api.md", ROOT / "docs" / "api-notes.md"]


def _normalise(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path.rstrip("/")) or "/"


def _live_paths() -> set[str]:
    # Importing the app must stay SIDE-EFFECT-FREE (no network, no DB open):
    # store/Weaviate wiring lives in `lifespan()`, not module scope. If that
    # ever changes, this lint gate (and pytest collection) will hang on connect
    # with no output — keep app construction lazy.
    sys.path.insert(0, str(ROOT / "backend"))
    try:
        from jobscout.api.main import app
    finally:
        sys.path.pop(0)
    # The OpenAPI schema, not app.routes: newer FastAPI keeps an included
    # router (e.g. /api/admin) as one path-less entry in app.routes.
    return {_normalise(p) for p in app.openapi()["paths"] if p.startswith("/api/")}


def _referenced_paths(text: str) -> set[str]:
    flat = re.sub(r"\s+", " ", text)  # so a line-wrapped `/api/foo/bar` still matches
    raw = re.findall(r"(/api/[A-Za-z0-9_./{}-]+)", flat)
    return {_normalise(p.rstrip(".,);:`")) for p in raw if p != "/api/"}


def main() -> int:
    live = _live_paths()
    stale: dict[str, list[str]] = {}
    for doc in DOCS:
        if not doc.exists():
            continue
        missing = sorted(p for p in _referenced_paths(doc.read_text()) if p not in live)
        if missing:
            stale[doc.name] = missing

    if stale:
        print("check_api_docs: docs reference /api paths the app no longer serves:", file=sys.stderr)
        for name, paths in stale.items():
            for p in paths:
                print(f"  {name}: {p}", file=sys.stderr)
        print("Update or remove the reference (the endpoint list is Swagger's job).", file=sys.stderr)
        return 1

    total = sum(len(_referenced_paths(d.read_text())) for d in DOCS if d.exists())
    print(f"check_api_docs: OK ({total} path references across {len(DOCS)} docs, all live)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
