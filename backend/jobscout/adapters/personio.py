"""
Personio public XML job-board adapter.

Personio exposes a public, unauthenticated XML feed per company, keyed by
the company's Personio subdomain::

    GET https://{company}.jobs.personio.de/xml?language=en

Confirmed live (2026-09) — this is XML, not JSON, structurally different
from every other adapter in this file's family. Root element
``<workzag-jobs>`` contains one ``<position>`` per opening:
``id``, ``name`` (title), ``office`` (primary location; ``additionalOffices``
may list more), ``department``, ``createdAt`` (ISO-8601 with an offset), and
``jobDescriptions`` — a LIST of named sections (e.g. "The Role", "What
you'll do", "Requirements"), each a CDATA-wrapped HTML fragment, assembled
here the same way the Lever adapter concatenates Lever's own multi-section
``lists`` field. The feed carries NO apply/posting URL — the real, resolvable
public job-detail URL is constructed as
``https://{company}.jobs.personio.de/job/{id}`` (verified live: a plain GET
against that path 307-redirects to the canonical slugged URL). There is no
server-side keyword search, so keyword filtering is performed client-side
against the posting title.

Uses stdlib ``xml.etree.ElementTree`` — this repo's existing RSS adapter uses
``feedparser``, but that's built for the RSS/Atom feed FORMAT specifically;
Personio's ``workzag-jobs``/``position`` schema is a bespoke XML shape
feedparser has no model for, so plain ElementTree is the right tool here.

Docs: https://developer.personio.de/docs/retrieving-open-positions-via-xml-api
(the public feed is documented; no API key is required for it).
"""

from __future__ import annotations

import html
import logging
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from jobscout.adapters.base import CompliantHttpClient, DomainBlockedError, keyword_title_match
from jobscout.adapters.greenhouse import normalize_company_entries
from jobscout.normalize import normalize_remote

log = logging.getLogger(__name__)

_BASE_URL = "https://{company}.jobs.personio.de/xml?language=en"
_JOB_URL = "https://{company}.jobs.personio.de/job/{id}"


def _parse_created_at(value: str | None) -> datetime | None:
    """Parse Personio's ``createdAt`` (ISO-8601 with a numeric UTC offset)
    into an aware UTC datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _full_description(position: ET.Element) -> str | None:
    """Assemble the complete job description from Personio's multi-section
    ``jobDescriptions`` list — same shape/reasoning as Lever's ``lists``
    (a single ``value`` field alone gives only one section of the JD)."""
    parts: list[str] = []
    descs = position.find("jobDescriptions")
    if descs is None:
        return None
    for section in descs.findall("jobDescription"):
        name_el = section.find("name")
        value_el = section.find("value")
        header = (name_el.text or "").strip() if name_el is not None else ""
        body = (value_el.text or "").strip() if value_el is not None else ""
        if header:
            parts.append(f"\n{header}")
        if body:
            parts.append(html.unescape(body))
    return "\n".join(parts) or None


def _location_from_position(position: ET.Element) -> str | None:
    office_el = position.find("office")
    office = (office_el.text or "").strip() if office_el is not None else ""
    return office or None


class PersonioAdapter:
    """Wraps the public Personio XML job-board feed across curated company subdomains."""

    name = "personio"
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
        """Yield raw job dicts from each configured Personio company feed (client-side filtered)."""
        if not self.companies:
            log.warning("PersonioAdapter has no companies configured — skipping")
            return
        if results_wanted <= 0:
            return

        since_aware: datetime | None = None
        if since is not None:
            since_aware = since if since.tzinfo is not None else since.replace(tzinfo=UTC)

        total_yielded = 0

        for company, employer_type in self.companies:
            if total_yielded >= results_wanted:
                break

            url = _BASE_URL.format(company=company)
            try:
                resp = http.get(url, api_source=True)
            except DomainBlockedError as exc:
                log.warning("Personio domain blocked (%s) — skipping company %s", exc, company)
                continue
            except Exception as exc:  # noqa: BLE001
                log.error("HTTP error fetching Personio feed for company %s: %s", company, exc)
                continue

            if resp.status_code != 200:
                log.error(
                    "Personio returned HTTP %s for company=%s — skipping",
                    resp.status_code, company,
                )
                continue

            try:
                root = ET.fromstring(resp.text)
            except ET.ParseError as exc:
                log.error("Failed to parse Personio XML for company=%s: %s", company, exc)
                continue

            for position in root.findall("position"):
                if total_yielded >= results_wanted:
                    break
                job = self._normalise(position, company, keywords, since_aware, employer_type)
                if job is not None:
                    yield job
                    total_yielded += 1

    @staticmethod
    def _normalise(
        position: ET.Element,
        company: str,
        keywords: list[str],
        since: datetime | None,
        employer_type: str = "unclear",
    ) -> dict | None:
        """Convert a raw Personio ``<position>`` element to the JobScout canonical shape.

        Returns ``None`` (and logs at debug) if the posting is filtered out by
        keyword/date, lacks mandatory fields, or fails to parse.
        """
        try:
            id_el = position.find("id")
            job_id = (id_el.text or "").strip() if id_el is not None else ""
            name_el = position.find("name")
            title = (name_el.text or "").strip() if name_el is not None else ""
            if not title or not job_id:
                log.debug("Personio position missing name/id, skipping")
                return None

            if not keyword_title_match(title, keywords):
                return None

            created_el = position.find("createdAt")
            posted_date = _parse_created_at(created_el.text if created_el is not None else None)
            if since is not None and posted_date is not None and posted_date < since:
                return None

            location_name = _location_from_position(position)
            url = _JOB_URL.format(company=company, id=job_id)

            job: dict = {
                "title": title,
                "company": company,
                "url": url,
                "description": _full_description(position),
                "location": location_name,
                "posted_date": posted_date,
                "source_job_id": job_id,
                "employer_type": employer_type,
            }

            # No explicit remote flag in the feed — infer from the location
            # string, same as Lever/Greenhouse-family adapters.
            if location_name and normalize_remote(location_name) == "remote":
                job["remote"] = "remote"

            return job

        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Failed to normalise Personio position (company=%s): %s", company, exc,
            )
            return None
