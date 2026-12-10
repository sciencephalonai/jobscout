"""
Polymer public job-board API adapter.

Polymer (an Ashby-style newer ATS) exposes a public, unauthenticated JSON
API per organization, keyed by the org's Polymer slug::

    GET https://api.polymer.co/v1/hire/organizations/{org_slug}/jobs
    GET https://api.polymer.co/v1/hire/organizations/{org_slug}/jobs/{job_id}

Confirmed live (2026-09): the LIST endpoint's ``items`` carry ``id``,
``title``, ``city``/``state_region``/``country``/``display_location``,
``job_post_url`` (the real public apply-page URL, e.g.
``jobs.polymer.co/{org_slug}/{id}``), ``published_at`` (ISO-8601 UTC), and
``remoteness_pretty`` (a free-text remote hint, e.g. "Remote friendly") —
but NO description. The DETAIL endpoint (one extra call per job, keyed by
``job_id``) adds ``description`` (HTML). This two-phase list-then-detail
shape mirrors ``WorkdayAdapter``'s own ``fetch_descriptions``-gated detail
fetch in this same package — see that adapter for the identical rationale
(a thin list call is cheap and always done; the description-bearing detail
call is one extra request per job actually kept after keyword/date
filtering, not paid for every job the list happens to return). There is no
server-side keyword search, so keyword filtering is performed client-side
against the posting title, using only the (free) list-call title — the
detail call only fires for postings that already passed that filter.

Docs: https://developer.polymer.co — Polymer's own docs separate this
"Public API" (unauthenticated, rate-limited) from a "Customer API" (Bearer
token); this adapter only ever talks to the public one.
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

_LIST_URL = "https://api.polymer.co/v1/hire/organizations/{org_slug}/jobs"
_DETAIL_URL = "https://api.polymer.co/v1/hire/organizations/{org_slug}/jobs/{job_id}"


def _parse_published_at(value: str | None) -> datetime | None:
    """Parse Polymer's ``published_at`` (ISO-8601, ``Z``-suffixed) into an
    aware UTC datetime, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class PolymerAdapter:
    """Wraps the public Polymer job-board API across curated organization slugs."""

    name = "polymer"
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
        """Yield raw job dicts from each configured Polymer organization (client-side filtered)."""
        if not self.companies:
            log.warning("PolymerAdapter has no companies configured — skipping")
            return
        if results_wanted <= 0:
            return

        since_aware: datetime | None = None
        if since is not None:
            since_aware = since if since.tzinfo is not None else since.replace(tzinfo=UTC)

        total_yielded = 0

        for org_slug, employer_type in self.companies:
            if total_yielded >= results_wanted:
                break

            url = _LIST_URL.format(org_slug=org_slug)
            try:
                resp = http.get(url, api_source=True)
            except DomainBlockedError as exc:
                log.warning("Polymer domain blocked (%s) — skipping org %s", exc, org_slug)
                continue
            except Exception as exc:  # noqa: BLE001
                log.error("HTTP error fetching Polymer jobs for org %s: %s", org_slug, exc)
                continue

            if resp.status_code != 200:
                log.error(
                    "Polymer returned HTTP %s for org=%s — skipping", resp.status_code, org_slug
                )
                continue

            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001
                log.error("Failed to decode Polymer JSON for org=%s: %s", org_slug, exc)
                continue

            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                log.warning(
                    "Polymer response for org=%s had no items list (got %s) — skipping",
                    org_slug, type(data).__name__,
                )
                continue

            for posting in items:
                if total_yielded >= results_wanted:
                    break
                job = self._normalise(posting, org_slug, keywords, since_aware, employer_type, http)
                if job is not None:
                    yield job
                    total_yielded += 1

    @classmethod
    def _normalise(
        cls,
        posting: dict,
        org_slug: str,
        keywords: list[str],
        since: datetime | None,
        employer_type: str,
        http: CompliantHttpClient,
    ) -> dict | None:
        """Convert a raw Polymer list-item to the JobScout canonical shape,
        fetching the description via the detail endpoint only for postings
        that already pass the cheap title/date filters.

        Returns ``None`` (and logs at debug) if the posting is filtered out by
        keyword/date, lacks mandatory fields, or fails to parse.
        """
        try:
            title = str(posting.get("title") or "").strip() or None
            url = str(posting.get("job_post_url") or "").strip() or None
            job_id = posting.get("id")
            if not title or not url or job_id is None:
                log.debug("Polymer posting missing title/url/id, skipping: %s", job_id)
                return None

            if not keyword_title_match(title, keywords):
                return None

            posted_date = _parse_published_at(posting.get("published_at"))
            if since is not None and posted_date is not None and posted_date < since:
                return None

            location_name = str(posting.get("display_location") or "").strip() or None
            remoteness = str(posting.get("remoteness_pretty") or "")

            job: dict = {
                "title": title,
                "company": org_slug,
                "url": url,
                "description": cls._fetch_description(org_slug, job_id, http),
                "location": location_name,
                "posted_date": posted_date,
                "source_job_id": str(job_id),
                "employer_type": employer_type,
            }

            if "remote" in remoteness.lower() or (
                location_name and normalize_remote(location_name) == "remote"
            ):
                job["remote"] = "remote"

            return job

        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Failed to normalise Polymer posting (org=%s id=%s): %s",
                org_slug, posting.get("id") if isinstance(posting, dict) else "?", exc,
            )
            return None

    @staticmethod
    def _fetch_description(org_slug: str, job_id: Any, http: CompliantHttpClient) -> str | None:
        """One extra request for the full HTML description — see module
        docstring for why this is a second call instead of always-fetched."""
        url = _DETAIL_URL.format(org_slug=org_slug, job_id=job_id)
        try:
            resp = http.get(url, api_source=True)
        except Exception as exc:  # noqa: BLE001
            log.debug("Polymer detail fetch failed for org=%s id=%s: %s", org_slug, job_id, exc)
            return None
        if resp.status_code != 200:
            return None
        try:
            detail = resp.json()
        except Exception:  # noqa: BLE001
            return None
        description_html = detail.get("description") if isinstance(detail, dict) else None
        return html.unescape(str(description_html)) if description_html else None
