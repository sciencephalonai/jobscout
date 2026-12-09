"""
Trakstar Hire (formerly Recruiterbox) public JSON job-board adapter.

Trakstar Hire exposes a public, unauthenticated, paginated JSON feed per
company, keyed by the company's ``client_name``::

    GET https://jsapi.recruiterbox.com/v1/openings?client_name={slug}

Confirmed live (2026-09) against a real account: ``meta: {offset, limit,
total}`` plus ``objects: [{id, title, client_name, description, location:
{city, state, country, zipcode}, tags, hosted_url, allows_remote,
position_type, team, close_date}]``. ``hosted_url`` is the real, public
apply-page URL (``https://{client_name}.hire.trakstar.com/jobs/{id}/`` —
that public-facing domain, not the ``jsapi.recruiterbox.com`` API host, is
what a pasted job/careers link looks like). ``allows_remote`` is an explicit
boolean. There is NO date-posted field anywhere in the response, so
``since`` filtering is a no-op here (every posting is always kept — logged
once at debug per adapter run, not per posting, to avoid log spam). There is
no server-side keyword search, so keyword filtering is performed
client-side against the posting title.

Pagination: the default page size observed live was 20 (``meta.limit``);
this adapter pages through ``offset``/``limit`` until either
``results_wanted`` is hit or the API reports no more results
(``len(objects) < limit`` or ``offset >= meta.total``), matching the same
bounded-drain shape ``ingestion_service`` already expects from every adapter.

Docs: https://developer.trakstar.com/reference/frontend-api-jobs-openings —
the "Frontend API" is explicitly documented as needing no authentication,
distinct from Trakstar's separate authenticated "Backend API".
"""

from __future__ import annotations

import html
import logging
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from jobscout.adapters.base import CompliantHttpClient, DomainBlockedError, keyword_title_match
from jobscout.adapters.greenhouse import normalize_company_entries

log = logging.getLogger(__name__)

_BASE_URL = "https://jsapi.recruiterbox.com/v1/openings"
_PAGE_LIMIT = 20


def _location_string(loc: dict | None) -> str | None:
    if not loc:
        return None
    parts = [str(loc.get(k) or "").strip() for k in ("city", "state", "country")]
    parts = [p for p in parts if p]
    return ", ".join(parts) or None


class TrakstarHireAdapter:
    """Wraps the public Trakstar Hire (Recruiterbox) job-board JSON feed across
    curated company ``client_name`` slugs."""

    name = "trakstar_hire"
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
        """Yield raw job dicts from each configured Trakstar Hire company feed
        (client-side keyword filtered; ``since`` is a no-op — see module docstring)."""
        if not self.companies:
            log.warning("TrakstarHireAdapter has no companies configured — skipping")
            return
        if results_wanted <= 0:
            return
        if since is not None:
            log.debug("TrakstarHireAdapter ignores `since` — feed has no posted-date field")

        total_yielded = 0

        for slug, employer_type in self.companies:
            if total_yielded >= results_wanted:
                break

            offset = 0
            total_available: int | None = None
            while total_yielded < results_wanted:
                if total_available is not None and offset >= total_available:
                    break
                params = f"client_name={slug}&offset={offset}&limit={_PAGE_LIMIT}"
                url = f"{_BASE_URL}?{params}"
                try:
                    resp = http.get(url, api_source=True)
                except DomainBlockedError as exc:
                    log.warning("Trakstar Hire domain blocked (%s) — skipping company %s", exc, slug)
                    break
                except Exception as exc:  # noqa: BLE001
                    log.error("HTTP error fetching Trakstar Hire openings for company %s: %s", slug, exc)
                    break

                if resp.status_code != 200:
                    log.error(
                        "Trakstar Hire returned HTTP %s for company=%s — skipping",
                        resp.status_code, slug,
                    )
                    break

                try:
                    data = resp.json()
                except Exception as exc:  # noqa: BLE001
                    log.error("Failed to decode Trakstar Hire JSON for company=%s: %s", slug, exc)
                    break

                objects = data.get("objects") if isinstance(data, dict) else None
                if not isinstance(objects, list):
                    log.warning(
                        "Trakstar Hire response for company=%s had no objects list (got %s) — skipping",
                        slug, type(data).__name__,
                    )
                    break

                meta = data.get("meta") or {}
                total_available = meta.get("total")

                for posting in objects:
                    if total_yielded >= results_wanted:
                        break
                    job = self._normalise(posting, slug, keywords, employer_type)
                    if job is not None:
                        yield job
                        total_yielded += 1

                if len(objects) < _PAGE_LIMIT:
                    break  # last page
                offset += _PAGE_LIMIT

    @staticmethod
    def _normalise(
        posting: dict,
        company: str,
        keywords: list[str],
        employer_type: str = "unclear",
    ) -> dict | None:
        """Convert a raw Trakstar Hire opening to the JobScout canonical shape.

        Returns ``None`` (and logs at debug) if the posting is filtered out by
        keyword, lacks mandatory fields, or fails to parse.
        """
        try:
            title = str(posting.get("title") or "").strip() or None
            url = str(posting.get("hosted_url") or "").strip() or None
            if not title or not url:
                log.debug("Trakstar Hire opening missing title/url, skipping: %s", posting.get("id"))
                return None

            if not keyword_title_match(title, keywords):
                return None

            description_html = posting.get("description")
            description = html.unescape(str(description_html)) if description_html else None

            job: dict = {
                "title": title,
                "company": company,
                "url": url,
                "description": description,
                "location": _location_string(posting.get("location")),
                "posted_date": None,  # feed has no date field — see module docstring
                "source_job_id": str(posting["id"]) if posting.get("id") is not None else None,
                "employer_type": employer_type,
            }

            if bool(posting.get("allows_remote")):
                job["remote"] = "remote"

            return job

        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Failed to normalise Trakstar Hire opening (company=%s id=%s): %s",
                company, posting.get("id") if isinstance(posting, dict) else "?", exc,
            )
            return None
