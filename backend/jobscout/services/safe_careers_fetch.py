"""SSRF-safe careers-page fetch used by sheet import HTML detection.

Validates scheme/host/IP on every redirect hop, caps response bytes by streaming,
honors robots.txt for the careers fetch user-agent, and enforces a per-host
minimum delay between requests (thread-safe).
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx
import protego

from jobscout.adapters.base import USER_AGENT

_MAX_HOPS = 5
_MAX_BYTES = 1_500_000
_DEFAULT_HOST_DELAY_S = 2.0
_LOCALHOST_NAMES = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
})
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

_host_delay_lock = threading.Lock()
_host_last_fetch: dict[str, float] = {}
_robots_cache_lock = threading.Lock()
_robots_cache: dict[str, tuple[protego.Protego | None, float]] = {}
_ROBOTS_TTL_S = 86_400.0


@dataclass
class SafeFetchResult:
    """Outcome of a guarded careers-page GET."""

    ok: bool
    final_url: str = ""
    text: str = ""
    status_code: int | None = None
    error: str | None = None


def _unwrap_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Map IPv4-mapped IPv6 (``::ffff:x.x.x.x``) to IPv4 before SSRF checks."""
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _host_is_blocked_name(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return True
    return bool(h in _LOCALHOST_NAMES or h.endswith(".localhost") or h.endswith(".local"))


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip = _unwrap_ip(ip)
    if ip.version == 4 and ip in _CGNAT_NET:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (ip.version == 4 and ip in ipaddress.ip_network("169.254.0.0/16"))
        or (ip.version == 6 and ip in ipaddress.ip_network("fc00::/7"))
    )


def assert_public_http_url(
    url: str,
    *,
    resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """Return normalized URL or raise ``ValueError`` if unsafe."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"unsupported scheme: {parsed.scheme!r}")
    host = parsed.hostname or ""
    if _host_is_blocked_name(host):
        raise ValueError(f"blocked host name: {host!r}")
    # Literal IP in the URL.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and _ip_is_blocked(literal):
        raise ValueError(f"blocked IP literal: {host}")

    resolve = resolver or _default_resolve
    try:
        addrs = resolve(host)
    except OSError as exc:
        raise ValueError(f"DNS resolution failed for {host}: {exc}") from exc
    if not addrs:
        raise ValueError(f"DNS returned no addresses for {host}")
    for addr in addrs:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise ValueError(f"invalid resolved address {addr!r}") from exc
        if _ip_is_blocked(ip):
            raise ValueError(f"blocked resolved IP {addr} for host {host}")
    # Rebuild without credentials / fragments for the request.
    netloc = host
    if parsed.port:
        netloc = f"{host}:{parsed.port}"
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{parsed.scheme}://{netloc}{path}{query}"


def _default_resolve(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None)
    out: list[str] = []
    seen: set[str] = set()
    for info in infos:
        raw = info[4][0]
        addr = raw if isinstance(raw, str) else str(raw)
        if addr not in seen:
            seen.add(addr)
            out.append(addr)
    return out


def _wait_host_delay(host: str, min_delay_s: float) -> None:
    """Sleep until at least *min_delay_s* since the last GET to *host*.

    The slot is reserved under the lock; the sleep happens outside it so
    other hosts are not blocked.
    """
    if min_delay_s <= 0:
        return
    h = (host or "").lower()
    with _host_delay_lock:
        now = time.monotonic()
        last = _host_last_fetch.get(h, 0.0)
        wait = min_delay_s - (now - last)
        # Reserve the next allowed start so concurrent callers for this host wait.
        _host_last_fetch[h] = now + wait if wait > 0 else now
    if wait > 0:
        time.sleep(wait)


def reset_careers_fetch_state() -> None:
    """Test helper — clear per-host delay and robots caches."""
    with _host_delay_lock, _robots_cache_lock:
        _host_last_fetch.clear()
        _robots_cache.clear()


def _robots_for_host(
    host: str,
    *,
    client: httpx.Client | None,
    resolver: Callable[[str], list[str]] | None,
) -> protego.Protego | None:
    """Return parsed robots for *host* (``None`` = permissive when unavailable)."""
    h = (host or "").lower()
    now = time.monotonic()
    with _robots_cache_lock:
        cached = _robots_cache.get(h)
        if cached and now - cached[1] < _ROBOTS_TTL_S:
            return cached[0]
    text = fetch_robots_txt_safe(h, client=client, resolver=resolver)
    robot = protego.Protego.parse(text) if text else None
    with _robots_cache_lock:
        _robots_cache[h] = (robot, now)
    return robot


def _path_disallowed_by_robots(
    url: str,
    *,
    client: httpx.Client | None,
    resolver: Callable[[str], list[str]] | None,
) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return True
    robot = _robots_for_host(host, client=client, resolver=resolver)
    if robot is None:
        return False
    # Protego signature is can_fetch(url, user_agent) — not (user_agent, path).
    fetch_url = url if url.startswith(("http://", "https://")) else f"https://{host}{parsed.path or '/'}"
    if parsed.query and "?" not in fetch_url:
        fetch_url = f"{fetch_url}?{parsed.query}"
    return not robot.can_fetch(fetch_url, USER_AGENT)


def fetch_careers_html(
    url: str,
    *,
    client: httpx.Client | None = None,
    resolver: Callable[[str], list[str]] | None = None,
    max_bytes: int = _MAX_BYTES,
    max_hops: int = _MAX_HOPS,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
    min_host_delay_s: float = _DEFAULT_HOST_DELAY_S,
    honor_robots: bool = True,
) -> SafeFetchResult:
    """GET a careers page with per-hop SSRF checks and a streamed byte cap."""
    owns_client = client is None
    req_headers = headers or {"User-Agent": USER_AGENT}
    http = client or httpx.Client(
        follow_redirects=False,
        timeout=timeout,
        headers=req_headers,
    )
    try:
        current = url
        for _hop in range(max_hops + 1):
            try:
                current = assert_public_http_url(current, resolver=resolver)
            except ValueError as exc:
                return SafeFetchResult(ok=False, error=str(exc))
            parsed = urlparse(current)
            host = (parsed.hostname or "").lower()
            is_robots = (parsed.path or "").rstrip("/") == "/robots.txt"
            if honor_robots and not is_robots and _path_disallowed_by_robots(
                current, client=http, resolver=resolver,
            ):
                return SafeFetchResult(
                    ok=False,
                    error=f"robots.txt disallows {USER_AGENT} for {parsed.path or '/'}",
                    final_url=current,
                )
            _wait_host_delay(host, min_host_delay_s)
            try:
                with http.stream("GET", current) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location")
                        if not loc:
                            return SafeFetchResult(
                                ok=False,
                                status_code=resp.status_code,
                                error="redirect without Location",
                                final_url=current,
                            )
                        current = urljoin(current, loc)
                        continue
                    if resp.status_code != 200:
                        return SafeFetchResult(
                            ok=False,
                            status_code=resp.status_code,
                            error=f"HTTP {resp.status_code}",
                            final_url=str(resp.url),
                        )
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            return SafeFetchResult(
                                ok=False,
                                status_code=resp.status_code,
                                error=f"response exceeds {max_bytes} bytes",
                                final_url=str(resp.url),
                            )
                        chunks.append(chunk)
                    text = b"".join(chunks).decode(
                        resp.charset_encoding or "utf-8", errors="replace",
                    )
                    return SafeFetchResult(
                        ok=True,
                        status_code=resp.status_code,
                        text=text,
                        final_url=str(resp.url),
                    )
            except httpx.HTTPError as exc:
                return SafeFetchResult(ok=False, error=str(exc), final_url=current)
        return SafeFetchResult(ok=False, error=f"exceeded {max_hops} redirects")
    finally:
        if owns_client:
            http.close()


def fetch_robots_txt_safe(
    domain: str,
    *,
    client: httpx.Client | None = None,
    resolver: Callable[[str], list[str]] | None = None,
) -> str | None:
    """Fetch ``https://{domain}/robots.txt`` under the same SSRF rules."""
    url = f"https://{domain}/robots.txt"
    result = fetch_careers_html(
        url,
        client=client,
        resolver=resolver,
        max_bytes=100_000,
        max_hops=2,
        min_host_delay_s=0.0,
        honor_robots=False,
    )
    return result.text if result.ok else None


# Re-export for tests that monkeypatch DNS.
__all__ = [
    "SafeFetchResult",
    "assert_public_http_url",
    "fetch_careers_html",
    "fetch_robots_txt_safe",
    "reset_careers_fetch_state",
]
