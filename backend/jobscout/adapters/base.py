"""
Compliant HTTP client and JobSourceAdapter protocol for JobScout adapters.

All network requests made by adapters MUST go through CompliantHttpClient,
which enforces robots.txt compliance, per-domain rate limiting, exponential
backoff on 429/503, and domain blocklist checking.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import httpx
import protego
import yaml

log = logging.getLogger(__name__)


def keyword_title_match(title: str, keywords: list[str]) -> bool:
    """True if *title* matches the keyword filter for client-side ATS adapters.

    Empty keywords → keep everything. Otherwise match if **any** keyword appears
    in the title (case-insensitive). Replaces the old ``" ".join(keywords)`` single
    needle, which made multi-keyword searches match nothing (e.g. the joined string
    "data engineer software engineer" is never a substring of a real title).
    """
    kws = [k.strip().lower() for k in keywords if k and k.strip()]
    if not kws:
        return True
    t = (title or "").lower()
    return any(k in t for k in kws)


def paginate_by_query(
    queries: Iterable[str | None],
    fetch_one: Callable[[str | None, int], Iterator[tuple[dict[str, Any], object]]],
    results_wanted: int,
) -> Iterator[dict[str, Any]]:
    """Run ``fetch_one`` once per query term, dedup the yielded items, and stop
    at ``results_wanted`` total across all terms.

    The keyword-search aggregators (Adzuna, Jobicy, Remotive) all query one
    term at a time server-side — a joined multi-term phrase returns almost
    nothing — then merge + dedup the per-term results client-side. That outer
    loop was copy-pasted three times (down to variable names). This is it,
    once.

    ``fetch_one(term, remaining)`` yields ``(item, dedup_key)`` pairs; a
    ``None`` / falsy key is never deduped (kept as-is). ``item`` is what gets
    yielded onward.
    """
    seen: set[str] = set()
    yielded = 0
    for term in queries:
        if yielded >= results_wanted:
            break
        for item, dedup_key in fetch_one(term, results_wanted - yielded):
            key = str(dedup_key) if dedup_key else ""
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            yield item
            yielded += 1
            if yielded >= results_wanted:
                break


USER_AGENT = "JobScoutBot/1.0 (+https://example.com/about-jobscout)"
DEFAULT_DELAY = 3.0          # seconds between requests to the same domain
ROBOTS_TTL = 86_400.0        # re-fetch robots.txt after 24 hours
BACKOFF = [2, 8, 32]         # seconds to sleep before each retry attempt
# Full jitter (0..backoff_secs) added on top of the fixed schedule above — the
# standard fix for a "retry storm": several threads that all 429'd on the same
# domain in the same instant would otherwise all sleep the exact same 2s/8s/32s
# and all retry in the same instant again. Randomizing within the window
# spreads them out instead.
BACKOFF_JITTER = True


def _workday_pacing_domain(domain: str) -> str:
    """Collapse ``*.myworkdayjobs.com`` hosts onto one shared rate-limit key."""
    d = (domain or "").lower()
    if d == "myworkdayjobs.com" or d.endswith(".myworkdayjobs.com"):
        return "myworkdayjobs.com"
    return domain


class DomainBlockedError(Exception):
    """Raised when a domain is in the blocklist or disallowed by robots.txt."""


class CompliantHttpClient:
    """
    A thin httpx wrapper that enforces:
    - Domain blocklist (blocklist.yaml)
    - robots.txt compliance (fetched once per domain per 24 h, cached in memory)
    - Per-domain rate limiting (default 3 s, or robots Crawl-delay if present)
    - Exponential backoff on 429 / 503 (2 s → 8 s → 32 s, then raise)
    - Fixed User-Agent, no cookies, no auth headers
    """

    # Per-domain pacing is process-wide (class-level), not per-instance. Several
    # ingestion paths create many CompliantHttpClient instances concurrently —
    # one per parallel Workday tenant worker, one per parallel LLM-enrichment
    # worker (settings.enrich_workers) — all of which may target the SAME
    # domain (a single tenant's job-detail endpoint). An instance-scoped
    # "_last_request" dict left each of those 8 threads independently pacing
    # itself to 3 s, unaware of the other 7, so up to 8 requests could land in
    # any 3 s window → the real cause of the Workday 429 storms this session
    # kept seeing. Sharing this state across every instance in the process is
    # what actually enforces "N seconds between requests to this domain."
    _shared_lock = threading.Lock()
    _shared_last_request: dict[str, float] = {}
    # domain → consecutive 429/503 count since the last success. Two in a row
    # means the per-request exponential backoff already wasn't enough — the
    # server is telling every caller to slow down, not just this one request —
    # so a cooldown extends *all* callers' pacing for that domain, not just
    # this retry loop's.
    _shared_429_streak: dict[str, int] = {}
    _shared_cooldown_until: dict[str, float] = {}
    _COOLDOWN_AFTER_STREAK = 2
    _COOLDOWN_SECONDS = 60.0

    def __init__(
        self,
        blocklist_path: str | Path = "blocklist.yaml",
        *,
        api_delay: float | None = None,
        min_crawl_delay: float = 0.0,
        workday_delay: float | None = None,
    ) -> None:
        """Optional per-instance pacing overrides for scripts (adapters use defaults)."""
        self._api_delay = float(api_delay) if api_delay is not None else DEFAULT_DELAY
        self._min_crawl_delay = max(0.0, float(min_crawl_delay))
        self._workday_delay = float(workday_delay) if workday_delay is not None else None
        self._session = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=30.0,
        )
        # domain → (Protego instance, fetch_timestamp)
        self._robots_cache: dict[str, tuple[protego.Protego, float]] = {}
        self._blocked_domains: set[str] = set()
        self._load_blocklist(blocklist_path)

    # ------------------------------------------------------------------
    # Initialisation helpers
    # ------------------------------------------------------------------

    def _load_blocklist(self, path: str | Path) -> None:
        """Load blocked_domains list from a YAML file.

        If the file is missing or malformed we log a warning and continue with
        an empty blocklist — the client is still usable.
        """
        p = Path(path)
        if not p.is_absolute():
            # Try relative to the project root (parent of backend/)
            candidates = [
                Path(__file__).resolve().parents[4] / path,  # repo root
                Path(__file__).resolve().parents[3] / path,  # backend/
                Path.cwd() / path,
            ]
            for c in candidates:
                if c.exists():
                    p = c
                    break

        if not p.exists():
            log.warning("blocklist.yaml not found at %s — proceeding with empty blocklist", path)
            return

        try:
            data = yaml.safe_load(p.read_text()) or {}
            domains = data.get("blocked_domains") or []
            self._blocked_domains = {d.lower().strip() for d in domains if d}
            log.debug("Loaded %d blocked domains from %s", len(self._blocked_domains), p)
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to parse blocklist.yaml (%s) — proceeding with empty blocklist", exc)

    # ------------------------------------------------------------------
    # robots.txt
    # ------------------------------------------------------------------

    def _get_robots(self, domain: str) -> protego.Protego:
        """Return a cached (or freshly fetched) Protego instance for *domain*.

        If robots.txt cannot be fetched (network error, non-200 status) we
        return a permissive Protego instance so as not to block all access.
        The cache entry is still written so we do not hammer the server on
        every request.
        """
        now = time.monotonic()
        cached = self._robots_cache.get(domain)
        if cached is not None:
            robot, fetched_at = cached
            if (now - fetched_at) < ROBOTS_TTL:
                return robot

        robots_url = f"https://{domain}/robots.txt"
        try:
            resp = self._session.get(robots_url)
            if resp.status_code == 200:
                robot = protego.Protego.parse(resp.text)
            else:
                # Non-200 (e.g. 404) → treat as no restrictions
                log.debug("robots.txt for %s returned %s — treating as permissive", domain, resp.status_code)
                robot = protego.Protego.parse("")
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not fetch robots.txt for %s (%s) — treating as permissive", domain, exc)
            robot = protego.Protego.parse("")

        self._robots_cache[domain] = (robot, now)
        return robot

    # ------------------------------------------------------------------
    # Guard helpers
    # ------------------------------------------------------------------

    def _check_allowed(self, url: str, api_source: bool = False) -> None:
        """Raise DomainBlockedError if the URL is blocked or disallowed by robots.txt.

        The blocklist is *always* enforced. The robots.txt check is skipped for
        ``api_source=True`` requests: robots.txt governs crawlers, whereas an
        official key-authenticated REST API (e.g. Adzuna) is sanctioned access
        the publisher issued credentials for. Many such APIs publish a blanket
        ``Disallow: /`` aimed at scrapers, which must not block their own API.
        """
        parsed = urlparse(url)
        domain = (parsed.netloc or "").lower().removeprefix("www.")

        # 1. Explicit blocklist — always enforced, even for API sources.
        if domain in self._blocked_domains:
            raise DomainBlockedError(f"Domain '{domain}' is in the blocklist")

        # 2. robots.txt — skipped for sanctioned API sources.
        if api_source:
            return
        robot = self._get_robots(parsed.netloc or domain)
        if not robot.can_fetch(url, USER_AGENT):
            raise DomainBlockedError(
                f"robots.txt for '{domain}' disallows '{parsed.path}' for {USER_AGENT}"
            )

    def _rate_limit(self, domain: str, delay: float) -> None:
        """Sleep if needed so that at least *delay* seconds have elapsed since
        the last request to *domain* — across every CompliantHttpClient
        instance in the process, plus any active cooldown for that domain."""
        with self._shared_lock:
            cooldown_until = self._shared_cooldown_until.get(domain, 0.0)
            last = self._shared_last_request.get(domain, 0.0)
            now = time.monotonic()
            elapsed = now - last
            # Two independent floors: normal per-domain pacing (delay since the
            # last request) and, separately, the absolute cooldown deadline —
            # NOT `cooldown_until - now + delay`, which wrongly re-subtracts
            # `elapsed` from a value already expressed relative to `now`. That
            # bug shortened the wait by (elapsed - delay) once elapsed grew past
            # delay (e.g. a worker asleep through its own backoff for longer
            # than `delay`) — precisely the case a cooldown exists to cover,
            # since it could compute a negative/zero remaining wait despite a
            # cooldown still active for tens of seconds.
            sleep_for = max(0.0, delay - elapsed, cooldown_until - now)
            # Reserve the slot now (not after sleeping) so a second thread that
            # checks while this one sleeps still sees the correct next-allowed time.
            self._shared_last_request[domain] = now + sleep_for
        if sleep_for:
            log.debug("Rate-limiting %s: sleeping %.2f s", domain, sleep_for)
            time.sleep(sleep_for)

    def _cooldown_remaining(self, domain: str) -> float:
        """Seconds left on *domain*'s shared cooldown, or 0.0 if none is active.

        Used by the retry loop in ``_send`` — that loop's own backoff sleep
        (2 s -> 8 s -> 32 s) runs per-attempt and, without this check, ignores
        a cooldown a DIFFERENT thread's failure just triggered mid-retry: a
        thread already backing off from its own 429 would otherwise retry on
        schedule regardless, one more request landing during the exact burst
        the cooldown exists to suppress.
        """
        with self._shared_lock:
            return max(0.0, self._shared_cooldown_until.get(domain, 0.0) - time.monotonic())

    def _note_response(self, domain: str, status_code: int) -> None:
        """Track consecutive 429/503s per domain; escalate to a shared cooldown
        after ``_COOLDOWN_AFTER_STREAK`` in a row so every caller — not just
        this retry loop — paces down. A non-429/503 response resets the streak."""
        with self._shared_lock:
            if status_code in (429, 503):
                streak = self._shared_429_streak.get(domain, 0) + 1
                self._shared_429_streak[domain] = streak
                if streak >= self._COOLDOWN_AFTER_STREAK:
                    until = time.monotonic() + self._COOLDOWN_SECONDS
                    self._shared_cooldown_until[domain] = until
                    log.warning(
                        "Domain %s hit %d consecutive 429/503s — cooling down all "
                        "callers for %.0f s", domain, streak, self._COOLDOWN_SECONDS,
                    )
            else:
                self._shared_429_streak[domain] = 0

    def _crawl_delay(self, domain: str) -> float:
        """Return the Crawl-delay for our user-agent, falling back to DEFAULT_DELAY."""
        robot = self._get_robots(domain)
        try:
            cd = robot.crawl_delay(USER_AGENT)
            if cd is not None:
                return float(cd)
        except Exception:  # noqa: BLE001
            pass
        return DEFAULT_DELAY

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def get(
        self,
        url: str,
        params: dict | None = None,
        *,
        api_source: bool = False,
        headers: dict | None = None,
    ) -> httpx.Response:
        """Perform a GET request, enforcing all compliance rules.

        Steps:
        1. Parse domain.
        2. Check blocklist → raise DomainBlockedError if blocked.
        3. Check robots.txt → raise DomainBlockedError if disallowed.
        4. Rate-limit (sleep until domain delay elapsed).
        5. Issue request; on 429/503 apply exponential backoff up to 3 retries.
        6. Return the response (caller is responsible for checking status_code).

        ``api_source=True`` marks the request as a sanctioned, key-authenticated
        API call: the robots.txt check (step 3) and crawl-delay lookup are
        skipped, but the blocklist and a default rate limit still apply. Pass it
        from adapters whose ``method == "api"``.

        ``headers`` supplies per-request headers (merged over the session's fixed
        User-Agent) — needed by key-authenticated APIs such as USAJobs that require
        an ``Authorization-Key`` header.
        """
        return self._send(
            "GET", url, api_source=api_source, params=params, headers=headers
        )

    def post(
        self,
        url: str,
        json: dict | None = None,
        *,
        api_source: bool = False,
        headers: dict | None = None,
    ) -> httpx.Response:
        """Perform a POST request, enforcing the same compliance rules as ``get``.

        Used by JSON-API adapters such as Workday whose job-search endpoint is a
        POST. The request body is sent as JSON (httpx sets ``Content-Type:
        application/json``). All blocklist / robots.txt / rate-limit / backoff
        behaviour is identical to ``get`` — adapters still cannot make raw
        requests.
        """
        return self._send(
            "POST", url, api_source=api_source, json=json, headers=headers
        )

    def _send(
        self,
        method: str,
        url: str,
        *,
        api_source: bool = False,
        params: dict | None = None,
        json: dict | None = None,
        headers: dict | None = None,
    ) -> httpx.Response:
        """Shared compliance + backoff path for ``get`` and ``post``.

        Runs the blocklist/robots checks, the per-domain rate limit, and the
        429/503 exponential-backoff retry loop, then issues ``method`` via the
        underlying httpx session (``params`` for GET, ``json``/``headers`` for POST).
        """
        parsed = urlparse(url)
        domain = parsed.netloc or parsed.path  # fallback for unusual URLs
        # Workday tenants share one pacing bucket so wdN hosts cannot stampede.
        pacing_domain = _workday_pacing_domain(domain)

        # Steps 2 & 3: compliance checks
        self._check_allowed(url, api_source=api_source)

        # Step 4: rate limit — use crawl-delay from robots.txt for crawled
        # sources; API sources use the default delay (no robots.txt fetch).
        if api_source:
            delay = self._api_delay
            if self._workday_delay is not None and pacing_domain == "myworkdayjobs.com":
                delay = max(delay, self._workday_delay)
        else:
            delay = self._crawl_delay(domain)
            if self._min_crawl_delay:
                delay = max(delay, self._min_crawl_delay)
        self._rate_limit(pacing_domain, delay)

        # Step 5: request with backoff
        last_exc: Exception | None = None
        for attempt, backoff_secs in enumerate([0, *BACKOFF]):
            if backoff_secs:
                # Full jitter (random point in [0, backoff_secs]) so several
                # threads that 429'd on the same domain in the same instant
                # don't all retry in the same instant again. A cooldown
                # another thread just triggered for this domain (see
                # _cooldown_remaining's docstring) always wins over both —
                # jitter narrows the wait, cooldown never does.
                jittered = random.uniform(0, backoff_secs) if BACKOFF_JITTER else backoff_secs
                sleep_secs = max(jittered, self._cooldown_remaining(pacing_domain))
                log.warning(
                    "Backing off %.2f s before retry %d/%d for %s",
                    sleep_secs,
                    attempt,
                    len(BACKOFF),
                    url,
                )
                time.sleep(sleep_secs)

            try:
                resp = self._session.request(
                    method, url, params=params, json=json, headers=headers
                )
            except httpx.RequestError as exc:
                last_exc = exc
                log.warning("Request error for %s: %s", url, exc)
                # A domain failing via timeouts/connection errors (overloaded
                # enough to not even respond) is the same "back everyone off"
                # signal as a 429/503 — without this, only actual 429/503
                # responses fed the shared streak/cooldown, so a domain dying
                # by timeout instead of by 429 never triggered a cooldown and
                # every thread kept hammering it on the normal per-attempt
                # schedule. 503 is the closest existing streak/cooldown code.
                self._note_response(pacing_domain, 503)
                if attempt < len(BACKOFF):
                    continue
                raise

            self._note_response(pacing_domain, resp.status_code)

            if resp.status_code in (429, 503):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp
                )
                log.warning("Received %s for %s (attempt %d/%d)", resp.status_code, url, attempt + 1, len(BACKOFF) + 1)
                if attempt < len(BACKOFF):
                    continue
                # Exhausted all retries
                raise last_exc

            # Success (any non-429/503 status)
            return resp

        # Should be unreachable, but satisfy type checker
        if last_exc:
            raise last_exc
        raise RuntimeError(f"Failed to {method} {url} after {len(BACKOFF) + 1} attempts")

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> CompliantHttpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Protocol — all adapters must satisfy this structural type
# ---------------------------------------------------------------------------


class JobSourceAdapter(Protocol):
    """Structural type (Protocol) that all job-source adapters must implement."""

    name: str
    method: Literal["api", "scrape", "rss", "manual"]
    risk: Literal["none", "low", "high"]
    store_full_description: bool

    def search(
        self,
        keywords: list[str],
        location: str | None,
        results_wanted: int,
        since: datetime | None,
        http: CompliantHttpClient,
    ) -> Iterator[dict]:
        """Yield raw job dicts.  Never raises — log errors internally."""
        ...
