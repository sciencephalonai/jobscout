#!/usr/bin/env python3
"""Export the live DuckDB company registry into sources.discovered.yaml.

The opposite direction of sync_cap_exempt_registry.py: that one projects
sources.yaml -> DuckDB at startup; this one captures whatever the registry has
picked up since (from discover_companies, the "Add company to watchlist"
modal, or the paste-a-link parser) and writes it back into source control, so
a Weaviate/DuckDB wipe or a fresh clone never silently drops them. Safe to
re-run any time — dedups by token/tenant against BOTH sources.yaml and the
existing sources.discovered.yaml, so it only ever appends what's missing.

Same logic backs the Companies tab's "Save to seed" button
(jobscout.services.registry.export_registry_to_discovered) — this script is
the CLI/no-restart entry point into it.

Requires the backend to NOT hold the DuckDB lock (same constraint as
sync_cap_exempt_registry.py) — stop it first. --dry-run still needs to read
the registry (opens the DB the same way), it only skips the final write.

    python scripts/export_registry_to_discovered.py           # write
    python scripts/export_registry_to_discovered.py --dry-run # preview only
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from jobscout.relational import DuckDBRelationalStore  # noqa: E402
from jobscout.services.registry import export_registry_to_discovered  # noqa: E402
from jobscout.services.source_config import _load_sources_cfg  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="print what would be added, write nothing")
    args = ap.parse_args()

    store = DuckDBRelationalStore()
    try:
        if args.dry_run:
            # Reuse the exact same dedup logic, just point the write at a
            # throwaway path so the real file is never touched.
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                result = export_registry_to_discovered(
                    store, _load_sources_cfg(), discovered_path=Path(tmp) / "preview.yaml"
                )
        else:
            result = export_registry_to_discovered(store, _load_sources_cfg())
    finally:
        store.close()

    if result["count"] == 0:
        print("Nothing new — sources.discovered.yaml already covers the full registry.")
        return 0

    print(f"{result['count']} company/ies not yet in source control:")
    for key in result["added"]:
        print(f"  {key}")

    if args.dry_run:
        print("\n--dry-run: nothing written.")
    else:
        print(f"\nWrote {result['count']} new entries to sources.discovered.yaml.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
