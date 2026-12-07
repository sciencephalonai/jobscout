"""Heuristic filter for staffing agencies and contract job-shops.

Matching is token/word-boundary based on name and slug separately — never raw
substring — so ``hays`` does not match Hayes/Shays and ``vitae`` does not match
Invitae. Generic markers like ``staffing`` / ``recruiting`` drop only as whole
words when combined with another signal, or when they are the only content words
in the name.
"""

from __future__ import annotations

import re
from pathlib import Path

_STAFFING_TITLE_RE = re.compile(
    r"\b(staffing|recruiting|recruitment|talent solutions|workforce solutions|"
    r"contractor|contract-to-hire|corp-to-corp|c2c|temp agency|placement agency|"
    r"employment agency|headhunter)\b",
    re.IGNORECASE,
)
_WEAK_LONE_TITLE_RE = re.compile(r"\bcontractor\b", re.IGNORECASE)

_GENERIC_MARKERS = frozenset({
    "staffing", "recruiting", "recruitment", "agency",
})

_CONTENT_WORD_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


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


def _normalize_spaced(s: str) -> str:
    """Lowercase and collapse non-alnum so ``robert half`` ≡ ``roberthalf``."""
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _word_boundary_match(haystack: str, token: str) -> bool:
    """True when *token* appears as a whole word (or spaced multi-word phrase)."""
    if not token or not haystack:
        return False
    # Multi-word tokens: require contiguous word sequence.
    parts = token.split()
    if len(parts) > 1:
        pat = r"\b" + r"\s+".join(re.escape(p) for p in parts) + r"\b"
        if re.search(pat, haystack, re.IGNORECASE):
            return True
        # Unspaced form (robert half → roberthalf) against collapsed haystack.
        return _normalize_spaced(token) in {_normalize_spaced(haystack)}
    pat = r"\b" + re.escape(token) + r"\b"
    return re.search(pat, haystack, re.IGNORECASE) is not None


def _slug_token_match(slug: str, token: str) -> bool:
    """Match blocklist token against slug with word/token boundaries.

    Slugs are often unspaced (``roberthalf``); exact slug equality and
    hyphen/underscore-bounded segments both count. A bare substring inside a
    longer alphanumeric run (``hays`` in ``hayes``) does NOT match.
    """
    slug_l = (slug or "").strip().lower()
    tok = token.lower().strip()
    if not slug_l or not tok:
        return False
    if slug_l == tok or slug_l == tok.replace(" ", ""):
        return True
    if " " in tok:
        return slug_l == tok.replace(" ", "") or _word_boundary_match(
            slug_l.replace("-", " ").replace("_", " "), tok,
        )
    # Hyphen/underscore bounded segment.
    pat = r"(?:^|[-_])" + re.escape(tok) + r"(?:$|[-_])"
    return bool(re.search(pat, slug_l))


def _name_only_generic(name_l: str, token: str) -> bool:
    """Generic marker is the only content word(s) in the company name."""
    words = _CONTENT_WORD_RE.findall(name_l)
    if not words:
        return False
    tok_parts = token.split()
    return words == tok_parts


def is_staffing_board(
    company_name: str,
    slug: str,
    blocklist: set[str],
    sample_titles: list[str] | None = None,
) -> tuple[bool, str]:
    """Return (drop, reason). Conservative — prefer false negatives."""
    name_l = (company_name or "").strip().lower()
    slug_l = (slug or "").strip().lower()

    for token in blocklist:
        is_generic = token in _GENERIC_MARKERS or token in {
            "talent acquisition partners",
        }
        name_hit = _word_boundary_match(name_l, token)
        slug_hit = _slug_token_match(slug_l, token)

        if is_generic:
            # Whole-word only; drop when combined with another signal OR when
            # the generic token is the only content in the name.
            other_signal = False
            for other in blocklist:
                if other == token:
                    continue
                if _word_boundary_match(name_l, other) or _slug_token_match(slug_l, other):
                    other_signal = True
                    break
            if name_hit and (other_signal or _name_only_generic(name_l, token)):
                return True, f"blocklist:{token}"
            if slug_hit and slug_l in {token, token.replace(" ", "")}:
                return True, f"blocklist:{token}"
            continue

        if name_hit or slug_hit:
            return True, f"blocklist:{token}"

    # Phrase markers (talent solutions, workforce solutions, …). Lone generic
    # words (staffing/recruiting) drop only when they are the only content or
    # when two+ distinct generic markers appear together (combined signal).
    generic_hits = [
        m.group(0).lower()
        for m in re.finditer(
            r"\b(staffing|recruiting|recruitment|agency)\b", name_l, re.IGNORECASE,
        )
    ]
    phrase_hit = re.search(
        r"\b(talent solutions|workforce solutions|contractor|contract-to-hire|"
        r"corp-to-corp|c2c|temp agency|placement agency|employment agency|"
        r"headhunter)\b",
        name_l,
        re.IGNORECASE,
    )
    if phrase_hit:
        return True, "name_staffing_marker"
    if len(set(generic_hits)) >= 2:
        return True, "name_staffing_marker"
    if len(generic_hits) == 1 and _CONTENT_WORD_RE.findall(name_l) == [generic_hits[0]]:
        return True, "name_staffing_marker"

    if sample_titles:
        subset = sample_titles[:8]
        n = len(subset)
        hits = sum(1 for t in subset if _STAFFING_TITLE_RE.search(t))
        if n and hits * 2 > n:
            if n == 1 and _WEAK_LONE_TITLE_RE.search(subset[0]):
                return False, ""
            return True, "title_staffing_majority"
    return False, ""
