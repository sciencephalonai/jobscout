"""SSRF-safe careers-page fetch used by sheet import HTML detection.

Validates scheme/host/IP on every redirect hop, caps response bytes by streaming,
and never follows redirects blindly. Robots.txt fetches for the same host reuse
these checks.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

_MAX_HOPS = 5
_MAX_BYTES = 1_500_000
_LOCALHOST_NAMES = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
})


@dataclass
class SafeFetchResult:
    """Outcome of a guarded careers-page GET."""

    ok: bool
    final_url: str = ""
    text: str = ""
    status_code: int | None = None
    error: str | None = None


def _host_is_blocked_name(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return True
    return bool(h in _LOCALHOST_NAMES or h.endswith(".localhost") or h.endswith(".local"))


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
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


def fetch_careers_html(
    url: str,
    *,
    client: httpx.Client | None = None,
    resolver: Callable[[str], list[str]] | None = None,
    max_bytes: int = _MAX_BYTES,
    max_hops: int = _MAX_HOPS,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
) -> SafeFetchResult:
    """GET a careers page with per-hop SSRF checks and a streamed byte cap."""
    owns_client = client is None
    http = client or httpx.Client(
        follow_redirects=False,
        timeout=timeout,
        headers=headers or {"User-Agent": "JobScout/1.0"},
    )
    try:
        current = url
        for _hop in range(max_hops + 1):
            try:
                current = assert_public_http_url(current, resolver=resolver)
            except ValueError as exc:
                return SafeFetchResult(ok=False, error=str(exc))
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
        url, client=client, resolver=resolver, max_bytes=100_000, max_hops=2,
    )
    return result.text if result.ok else None


# Re-export for tests that monkeypatch DNS.
__all__ = [
    "SafeFetchResult",
    "assert_public_http_url",
    "fetch_careers_html",
    "fetch_robots_txt_safe",
]
