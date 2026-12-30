"""SSRF guard for user-supplied job URLs (`from_url` / Add job).

CONSTRAINT: only http(s) URLs whose host resolves entirely to public unicast
addresses are fetched. The same check runs on every redirect hop, because
`make_client()` follows redirects and a public page can bounce to loopback,
link-local metadata, or a private network.

The host is encoded with the same IDNA rules httpx uses, then the request is
pinned to a checked address so a second DNS lookup cannot swap in a private IP.
Host and TLS SNI stay on the original name so certificate checks still work.

The careers browser (`sources/browser.py`) uses a different policy: stay on the
start site plus known ATS hosts, obey robots.txt, and allow loopback fixtures.
That allowlist is not reused here; pasted posting URLs are meant to be any
public page.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Mapping
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
import idna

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
_DEFAULT_PORTS = {"http": 80, "https": 443}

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
    uses the `idna` package (`faß.de` -> `xn--fa-hia.de`). Checking one name and
    fetching the other would skip the address guard.
    """
    host = host.strip("[]").lower().rstrip(".")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        # Match httpx._urlparse: idna.encode(host.lower()) with package defaults.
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


def _host_header(host: str, scheme: str, port: int | None) -> str:
    display = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        return f"{display}:{port}"
    return display


def _pin_url(url: str, ip: str) -> str:
    parsed = urlparse(url)
    pinned_host = f"[{ip}]" if ":" in ip else ip
    netloc = pinned_host if parsed.port is None else f"{pinned_host}:{parsed.port}"
    path = parsed.path or "/"
    return urlunparse((parsed.scheme, netloc, path, parsed.params, parsed.query, ""))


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

    The request is sent to a checked IP. Host and TLS SNI stay on the canonical
    hostname so a later DNS answer cannot redirect the connection.
    """
    current = url
    for _ in range(max_redirects + 1):
        if check is not None:
            check(current)
        host, addrs = resolve_safe_url(current, resolver=resolver)
        parsed = urlparse(current)
        scheme = parsed.scheme.lower()
        req_headers = dict(headers or {})
        req_headers["Host"] = _host_header(host, scheme, parsed.port)
        extensions: dict[str, str] = {}
        if scheme == "https":
            extensions["sni_hostname"] = host
        response = client.get(
            _pin_url(current, addrs[0]),
            headers=req_headers,
            extensions=extensions or None,
            follow_redirects=False,
        )
        if response.is_redirect:
            location = response.headers.get("Location")
            if not location:
                raise UnsafeURL("redirect was missing a Location header")
            # Join against the logical URL. The response URL is the pinned IP.
            current = urljoin(current, location)
            continue
        return response
    raise UnsafeURL("too many redirects")
