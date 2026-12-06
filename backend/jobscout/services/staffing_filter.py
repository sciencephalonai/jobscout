"""Heuristic filter for staffing agencies and contract job-shops."""

from __future__ import annotations

import re
from pathlib import Path

_STAFFING_TITLE_RE = re.compile(
    r"\b(staffing|recruiting|recruitment|talent solutions|workforce solutions|"
    r"contractor|contract-to-hire|corp-to-corp|c2c|temp agency|placement agency|"
    r"employment agency|headhunter)\b",
    re.IGNORECASE,
)


def load_staffing_blocklist(path: Path) -> set[str]:
    """Load lowercase name/slug tokens from an editable blocklist file."""
    if not path.exists():
        return set()
    tokens: set[str] = set()
    for line in path.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        tokens.add(s.lower())
    return tokens


def is_staffing_board(
    company_name: str,
    slug: str,
    blocklist: set[str],
    sample_titles: list[str] | None = None,
) -> tuple[bool, str]:
    """Return (drop, reason). Conservative — prefer false negatives."""
    name_l = (company_name or "").strip().lower()
    slug_l = (slug or "").strip().lower()
    hay = f"{name_l} {slug_l}"
    for token in blocklist:
        if token in hay or token in (slug_l, name_l):
            return True, f"blocklist:{token}"
    if _STAFFING_TITLE_RE.search(name_l):
        return True, "name_staffing_marker"
    if sample_titles:
        hits = sum(1 for t in sample_titles[:8] if _STAFFING_TITLE_RE.search(t))
        if hits >= 3:
            return True, "title_staffing_majority"
    return False, ""