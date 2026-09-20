"""
Breezy HR public job-board API adapter.

Breezy HR exposes a public, unauthenticated JSON feed per company, keyed by
the company's Breezy subdomain slug (e.g. ``sandbox`` for
``sandbox.breezy.hr``)::

    GET https://{slug}.breezy.hr/json?verbose=true

Confirmed live (2026-09): the response is a top-level JSON *list* (not
wrapped in a key), same shape family as Lever. ``verbose=true`` is required
— without it, ``description`` is omitted/minimal. Each posting carries
``id``, ``name`` (title), ``url``, ``published_date`` (ISO-8601 with a ``Z``
suffix), ``location`` (with a real ``is_remote`` boolean), ``description``
(HTML) and ``company``. There is no server-side keyword search, so keyword
filtering is performed client-side against the posting title, matching every
other simple per-company ATS adapter in this file's family (Lever, Rippling,
Recruitee).

Docs: https://developer.breezy.hr/reference (the public job-board feed
itself is undocumented there but is Breezy's own long-standing embed feed,
used by their official "widget"/API integrations).
"""

from __future__ import annotations

import html
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from jobscout.adapters.base import CompliantHttpClient, DomainBlockedError, keyword_title_match
from jobscout.adapters.greenhouse import normalize_company_entries
from jobscout.normalize import normalize_remote

log = logging.getLogger(__name__)

_BASE_URL = "https://{slug}.breezy.hr/json?verbose=true"


def _parse_published_date(value: str | None) -> datetime | None:
    """Parse Breezy's ``published_date`` (ISO-8601, ``Z``-suffixed) into an
    aware UTC datetime, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class BreezyAdapter:
    """Wraps the public Breezy HR job-board JSON feed across curated company slugs."""

    name = "breezy"
    method = "api"
    risk = "low"
    store_full_description = True

    def __init__(self, companies: list[Any] | None = None) -> None:
        self.companies: list[tuple[str, str]] = normalize_company_entries(companies)

    def search(
        self,
        keywords: list[str],
        location: str | None,
        results_wanted: int,
        since: datetime | None,
        http: CompliantHttpClient,
    ) -> Iterator[dict]:
        """Yield raw job dicts from each configured Breezy company board (client-side filtered)."""
        if not self.companies:
            log.warning("BreezyAdapter has no companies configured — skipping")
            return
        if results_wanted <= 0:
            return

        since_aware: datetime | None = None
        if since is not None:
            since_aware = since if since.tzinfo is not None else since.replace(tzinfo=UTC)

        total_yielded = 0

        for slug, employer_type in self.companies:
            if total_yielded >= results_wanted:
                break

            url = _BASE_URL.format(slug=slug)
            try:
                resp = http.get(url, api_source=True)
            except DomainBlockedError as exc:
                log.warning("Breezy domain blocked (%s) — skipping company %s", exc, slug)
                continue
            except Exception as exc:  # noqa: BLE001
                log.error("HTTP error fetching Breezy board for company %s: %s", slug, exc)
                continue

            if resp.status_code != 200:
                log.error(
                    "Breezy returned HTTP %s for company=%s — skipping", resp.status_code, slug
                )
                continue

            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001
                log.error("Failed to decode Breezy JSON for company=%s: %s", slug, exc)
                continue

            if not isinstance(data, list):
                log.warning(
                    "Breezy response for company=%s was not a list (got %s) — skipping",
                    slug, type(data).__name__,
                )
                continue

            for posting in data:
                if total_yielded >= results_wanted:
                    break
                job = self._normalise(posting, slug, keywords, since_aware, employer_type)
                if job is not None:
                    yield job
                    total_yielded += 1

    @staticmethod
    def _normalise(
        posting: dict,
        company: str,
        keywords: list[str],
        since: datetime | None,
        employer_type: str = "unclear",
    ) -> dict | None:
        """Convert a raw Breezy posting to the JobScout canonical shape.

        Returns ``None`` (and logs at debug) if the posting is filtered out by
        keyword/date, lacks mandatory fields, or fails to parse.
        """
        try:
            title = str(posting.get("name") or "").strip() or None
            url = str(posting.get("url") or "").strip() or None
            if not title or not url:
                log.debug("Breezy posting missing title/url, skipping: %s", posting.get("id"))
                return None

            if not keyword_title_match(title, keywords):
                return None

            posted_date = _parse_published_date(posting.get("published_date"))
            if since is not None and posted_date is not None and posted_date < since:
                return None

            loc_obj = posting.get("location") or {}
            location_name = str(loc_obj.get("name") or "").strip() or None
            is_remote = bool(loc_obj.get("is_remote"))

            description_html = posting.get("description")
            description = html.unescape(str(description_html)) if description_html else None

            job: dict = {
                "title": title,
                "company": company,
                "url": url,
                "description": description,
                "location": location_name,
                "posted_date": posted_date,
                "source_job_id": str(posting["id"]) if posting.get("id") is not None else None,
                "employer_type": employer_type,
            }

            # is_remote is an explicit boolean from Breezy — trust it directly
            # over guessing from the location string (unlike Lever, which has
            # no such flag and must infer via normalize_remote on the text).
            if is_remote or (location_name and normalize_remote(location_name) == "remote"):
                job["remote"] = "remote"

            return job

        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Failed to normalise Breezy posting (company=%s id=%s): %s",
                company, posting.get("id") if isinstance(posting, dict) else "?", exc,
            )
            return None
