"""SSRF guard for user-supplied job URLs (`from_url` / Add job).

CONSTRAINT: only http(s) URLs whose host resolves entirely to public unicast
addresses are fetched. The same check runs on every redirect hop, because
`make_client()` follows redirects and a public page can bounce to loopback,
link-local metadata, or a private network.

The host is encoded with the same rules httpx uses, then the TCP connection is
pinned to a checked address. The request URL stays on the logical hostname so
cookies, TLS SNI, and connection pooling still key off that name.

The careers browser (`sources/browser.py`) uses a different policy: stay on the
start site plus known ATS hosts, obey robots.txt, and allow loopback fixtures.
That allowlist is not reused here; pasted posting URLs are meant to be any
public page.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpcore
import httpx
import idna
from httpcore import ConnectError, ConnectTimeout
from httpcore._backends.base import SOCKET_OPTION
from httpcore._backends.sync import SyncBackend

MAX_REDIRECTS = 5

# Names that must never be fetched, even before DNS. `.localhost` is reserved
# (RFC 6761) and commonly maps to loopback.
BLOCKED_HOST_NAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "metadata.google.com",
    }
)

# Deprecated 6to4 relay anycast; ipaddress still reports it as global.
_EXTRA_BLOCKED_NETWORKS = (ipaddress.ip_network("192.88.99.0/24"),)

_NAT64 = ipaddress.ip_network("64:ff9b::/96")

Resolver = Callable[[str], list[str]]
UrlCheck = Callable[[str], None]


class UnsafeURL(ValueError):
    """The URL is not a public http(s) destination."""


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True unless every form of this address is public unicast."""
    for candidate in _forms(ip):
        if (
            candidate.is_multicast
            or candidate.is_unspecified
            or candidate.is_loopback
            or candidate.is_link_local
            or candidate.is_private
            or not candidate.is_global
        ):
            return True
        if any(candidate in net for net in _EXTRA_BLOCKED_NETWORKS):
            return True
    return False


def _forms(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """The address itself plus any IPv4 embedded in mapped, 6to4, Teredo, or NAT64 form."""
    forms: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            forms.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            forms.append(ip.sixtofour)
        if ip.teredo is not None:
            forms.extend(ip.teredo)
        if ip in _NAT64:
            forms.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return forms


def canonical_host(host: str) -> str:
    """Encode a hostname the same way httpx does before it connects.

    GOTCHA: `socket.getaddrinfo` applies IDNA 2003 (`faß.de` -> `fass.de`). httpx
    uses the `idna` package for non-ASCII names (`faß.de` -> `xn--fa-hia.de`) and
    leaves ASCII names unchanged, including underscores.
    """
    host = host.strip("[]").lower().rstrip(".")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if host.isascii():
        return host
    try:
        return idna.encode(host).decode("ascii")
    except idna.IDNAError as e:
        raise UnsafeURL(
            "that URL does not point at a public internet address. Paste the posting text instead"
        ) from e


def resolve_host(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise UnsafeURL("could not resolve that host") from e
    seen: set[str] = set()
    addrs: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in seen:
            seen.add(addr)
            addrs.append(addr)
    if not addrs:
        raise UnsafeURL("could not resolve that host")
    return addrs


def resolve_safe_url(url: str, *, resolver: Resolver | None = None) -> tuple[str, list[str]]:
    """Return the canonical host and every public address the URL may use."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise UnsafeURL(
            "only http or https job URLs can be fetched. Paste the posting text instead"
        )
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURL("URLs with credentials cannot be fetched. Paste the posting text instead")
    raw_host = parsed.hostname
    if not raw_host:
        raise UnsafeURL("URL is missing a host. Paste the posting text instead")
    host = canonical_host(raw_host)
    if not host or host in BLOCKED_HOST_NAMES or host.endswith(".localhost"):
        raise UnsafeURL(
            "that URL does not point at a public internet address. Paste the posting text instead"
        )

    resolve = resolver or resolve_host
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        # Fail closed: every A and AAAA record must be public (dual-stack).
        try:
            addrs = resolve(host)
        except UnsafeURL:
            raise
        except OSError as e:
            raise UnsafeURL("could not resolve that host") from e
        if not addrs:
            raise UnsafeURL("could not resolve that host") from None
        checked = [_checked_ip(addr) for addr in addrs]
    else:
        checked = [_checked_ip(str(literal))]
    return host, checked


def assert_safe_url(url: str, *, resolver: Resolver | None = None) -> None:
    resolve_safe_url(url, resolver=resolver)


def _checked_ip(addr: str) -> str:
    # getaddrinfo can return a zone id (fe80::1%eth0); strip it before parsing.
    bare = addr.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError as e:
        raise UnsafeURL(
            "that URL does not point at a public internet address. Paste the posting text instead"
        ) from e
    if is_blocked_ip(ip):
        raise UnsafeURL(
            "that URL does not point at a public internet address. Paste the posting text instead"
        )
    return str(ip)


def _with_host(url: str, host: str) -> str:
    parsed = urlparse(url)
    display = f"[{host}]" if ":" in host else host
    netloc = display if parsed.port is None else f"{display}:{parsed.port}"
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, ""))


class PinnedBackend(SyncBackend):
    """Connect to a previously checked address for each hostname.

    The pool still keys connections by the logical host, so TLS SNI and cookies
    stay bound to that name. An unpinned host is refused.
    """

    def __init__(self, pins: dict[str, list[str]]) -> None:
        super().__init__()
        self.pins = pins

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> Any:
        addrs = self.pins.get(host.lower().rstrip("."))
        if not addrs:
            raise ConnectError(f"refusing unpinned host {host}")
        last: Exception | None = None
        for ip in addrs:
            try:
                return super().connect_tcp(
                    ip,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (ConnectError, ConnectTimeout) as e:
                last = e
        assert last is not None
        raise last


class PinnedTransport(httpx.HTTPTransport):
    """HTTPTransport whose connections go through `PinnedBackend`."""

    def __init__(self, pins: dict[str, list[str]]) -> None:
        super().__init__(retries=2)
        old = self._pool
        self._pool = httpcore.ConnectionPool(
            ssl_context=old._ssl_context,
            max_connections=old._max_connections,
            max_keepalive_connections=old._max_keepalive_connections,
            keepalive_expiry=old._keepalive_expiry,
            http1=True,
            retries=2,
            network_backend=PinnedBackend(pins),
        )
        old.close()


def _mock_transport(client: httpx.Client) -> bool:
    return isinstance(client._transport, httpx.MockTransport)


def safe_get(
    client: httpx.Client,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
    resolver: Resolver | None = None,
    check: UrlCheck | None = None,
) -> httpx.Response:
    """GET a URL, re-validating the destination on each redirect hop.

    Per-request follow_redirects=False overrides a client that follows redirects
    by default (`make_client()`), so scheduled ingest is unchanged.

    Live fetches use a short-lived client whose sockets connect only to checked
    addresses. Mock transports keep the caller's client so tests stay offline.
    """
    current = url
    pins: dict[str, list[str]] = {}
    own_pinned = not _mock_transport(client)
    pinned: httpx.Client | None = None
    if own_pinned:
        pinned = httpx.Client(
            timeout=client.timeout,
            headers=client.headers,
            transport=PinnedTransport(pins),
            follow_redirects=False,
        )
    fetcher = pinned or client
    try:
        for _ in range(max_redirects + 1):
            if check is not None:
                check(current)
            host, addrs = resolve_safe_url(current, resolver=resolver)
            pins[host] = addrs
            response = fetcher.get(
                _with_host(current, host),
                headers=headers,
                follow_redirects=False,
            )
            if response.is_redirect:
                location = response.headers.get("Location")
                if not location:
                    raise UnsafeURL("redirect was missing a Location header")
                current = urljoin(current, location)
                continue
            return response
        raise UnsafeURL("too many redirects")
    finally:
        if pinned is not None:
            pinned.close()
