"""
Teamtailor public JSON Feed job-board adapter.

Teamtailor exposes a public, unauthenticated JSON Feed (v1.1, jsonfeed.org)
per company, keyed by the company's Teamtailor subdomain::

    GET https://{subdomain}.teamtailor.com/jobs.json

Confirmed live (2026-09): a top-level ``items`` list, each entry carrying
``id``, ``title``, ``url``, ``date_published`` (ISO-8601 with an offset),
``content_html`` (description), and a ``_jobposting`` sub-object — a full
schema.org ``JobPosting`` (``jobLocation``, ``hiringOrganization``,
``datePosted``) Teamtailor adds on top of the plain JSON Feed spec. This is
DIFFERENT from Teamtailor's separate authenticated REST API
(``api.teamtailor.com/v1/jobs``, needs an ``X-Api-Key``) — this adapter only
ever talks to the public feed. There is no server-side keyword search, so
keyword filtering is performed client-side against the posting title,
matching every other simple per-company ATS adapter in this file's family.

Docs: https://developer.teamtailor.com — the public ``jobs.json`` feed itself
is undocumented there but is Teamtailor's long-standing career-site JSON Feed
export, distinct from the documented paid API.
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

_BASE_URL = "https://{subdomain}.teamtailor.com/jobs.json"


def _parse_date_published(value: str | None) -> datetime | None:
    """Parse Teamtailor's ``date_published`` (ISO-8601 with a numeric UTC
    offset, e.g. ``2026-09-14T09:15:47+02:00``) into an aware UTC datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _location_from_jobposting(jobposting: dict) -> str | None:
    """Build a human-readable location string from the embedded schema.org
    ``jobLocation`` array (each a ``Place`` with a ``PostalAddress``)."""
    locations = jobposting.get("jobLocation") or []
    if not isinstance(locations, list) or not locations:
        return None
    address = (locations[0] or {}).get("address") or {}
    city = str(address.get("addressLocality") or "").strip()
    country = str(address.get("addressCountry") or "").strip()
    parts = [p for p in (city, country) if p]
    return ", ".join(parts) or None


class TeamtailorAdapter:
    """Wraps the public Teamtailor JSON Feed across curated company subdomains."""

    name = "teamtailor"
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
        """Yield raw job dicts from each configured Teamtailor company feed (client-side filtered)."""
        if not self.companies:
            log.warning("TeamtailorAdapter has no companies configured — skipping")
            return
        if results_wanted <= 0:
            return

        since_aware: datetime | None = None
        if since is not None:
            since_aware = since if since.tzinfo is not None else since.replace(tzinfo=UTC)

        total_yielded = 0

        for subdomain, employer_type in self.companies:
            if total_yielded >= results_wanted:
                break

            url = _BASE_URL.format(subdomain=subdomain)
            try:
                resp = http.get(url, api_source=True)
            except DomainBlockedError as exc:
                log.warning("Teamtailor domain blocked (%s) — skipping company %s", exc, subdomain)
                continue
            except Exception as exc:  # noqa: BLE001
                log.error("HTTP error fetching Teamtailor feed for company %s: %s", subdomain, exc)
                continue

            if resp.status_code != 200:
                log.error(
                    "Teamtailor returned HTTP %s for company=%s — skipping",
                    resp.status_code, subdomain,
                )
                continue

            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001
                log.error("Failed to decode Teamtailor JSON for company=%s: %s", subdomain, exc)
                continue

            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                log.warning(
                    "Teamtailor response for company=%s had no items list (got %s) — skipping",
                    subdomain, type(data).__name__,
                )
                continue

            for posting in items:
                if total_yielded >= results_wanted:
                    break
                job = self._normalise(posting, subdomain, keywords, since_aware, employer_type)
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
        """Convert a raw Teamtailor JSON Feed item to the JobScout canonical shape.

        Returns ``None`` (and logs at debug) if the posting is filtered out by
        keyword/date, lacks mandatory fields, or fails to parse.
        """
        try:
            title = str(posting.get("title") or "").strip() or None
            url = str(posting.get("url") or "").strip() or None
            if not title or not url:
                log.debug("Teamtailor posting missing title/url, skipping: %s", posting.get("id"))
                return None

            if not keyword_title_match(title, keywords):
                return None

            posted_date = _parse_date_published(posting.get("date_published"))
            if since is not None and posted_date is not None and posted_date < since:
                return None

            jobposting = posting.get("_jobposting") or {}
            location_name = _location_from_jobposting(jobposting)

            description_html = posting.get("content_html")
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

            # No explicit remote flag in the feed (unlike Breezy) — infer from
            # the location string, same as Lever/Greenhouse-family adapters.
            if location_name and normalize_remote(location_name) == "remote":
                job["remote"] = "remote"

            return job

        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Failed to normalise Teamtailor posting (company=%s id=%s): %s",
                company, posting.get("id") if isinstance(posting, dict) else "?", exc,
            )
            return None
