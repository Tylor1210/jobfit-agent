"""SSRF guard for manual URL fetches. Offline: the resolver is injected, no real DNS."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable

import httpx
import pytest

from jobfit.ingest.manual import ManualAddError, from_url
from jobfit.ingest.url_safety import (
    PinnedBackend,
    UnsafeURL,
    assert_safe_url,
    canonical_host,
    is_blocked_ip,
    safe_get,
)

POSTING_HTML = (
    "<html><title>AI Engineer</title><body>"
    + ("Build AI agents with Python. " * 12)
    + "</body></html>"
)


def public(_host: str) -> list[str]:
    return ["8.8.8.8"]


def resolve_to(*addrs: str) -> Callable[[str], list[str]]:
    def _resolve(_host: str) -> list[str]:
        return list(addrs)

    return _resolve


def mock_html(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_http_and_https_public_hostname_allowed() -> None:
    assert_safe_url("https://example.com/jobs/1", resolver=public)
    assert_safe_url("http://example.com/jobs/1", resolver=public)
    assert_safe_url("https://example.com./jobs/1", resolver=public)  # trailing dot


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/job",
        "file:///etc/passwd",
        "https:///nohost",
        "https://user:pass@example.com/job",
        "https://localhost/job",
        "https://app.localhost/job",
        "https://metadata.google.internal/latest",
        "https://127.0.0.1/job",
        "http://127.0.0.1/job",
        "https://10.0.0.1/job",
        "https://192.168.1.1/job",
        "https://172.16.0.1/job",
        "https://169.254.169.254/latest/meta-data/",
        "https://0.0.0.0/job",
        "https://224.0.0.1/job",
        "https://255.255.255.255/job",
        "https://100.64.0.1/job",
        "https://192.0.2.1/job",
        "https://198.51.100.1/job",
        "https://203.0.113.1/job",
        "https://192.88.99.1/job",
        "https://[::1]/job",
        "https://[fd00::1]/job",
        "https://[fe80::1]/job",
        "https://[::ffff:127.0.0.1]/job",
        "https://[2001:db8::1]/job",
        "https://[64:ff9b::7f00:1]/job",
    ],
)
def test_blocked_urls(url: str) -> None:
    with pytest.raises(UnsafeURL):
        assert_safe_url(url, resolver=public)


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.1.2.3",
        "192.168.0.9",
        "172.16.5.5",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:10.0.0.1",
        "192.0.2.1",
        "192.88.99.1",
        "2001:db8::1",
        "64:ff9b::a00:1",
    ],
)
def test_blocked_ips(addr: str) -> None:
    assert is_blocked_ip(ipaddress.ip_address(addr)) is True


def test_public_unicast_not_blocked() -> None:
    assert is_blocked_ip(ipaddress.ip_address("8.8.8.8")) is False
    assert is_blocked_ip(ipaddress.ip_address("1.1.1.1")) is False
    assert is_blocked_ip(ipaddress.ip_address("2606:4700:4700::1111")) is False
    assert is_blocked_ip(ipaddress.ip_address("::ffff:8.8.8.8")) is False


def test_hostname_resolving_to_loopback_is_rejected() -> None:
    with pytest.raises(UnsafeURL, match="public internet"):
        assert_safe_url("https://evil.example/job", resolver=resolve_to("127.0.0.1"))


def test_dual_stack_is_rejected_if_any_address_is_private() -> None:
    with pytest.raises(UnsafeURL, match="public internet"):
        assert_safe_url("https://evil.example/job", resolver=resolve_to("8.8.8.8", "10.0.0.1"))


def test_canonical_host_matches_httpx_idna() -> None:
    assert canonical_host("faß.de") == "xn--fa-hia.de"
    assert canonical_host("faß.de") != "fass.de"
    assert canonical_host("jobs_cdn.example") == "jobs_cdn.example"


def test_idna_resolver_sees_the_httpx_hostname() -> None:
    seen: list[str] = []

    def resolve(host: str) -> list[str]:
        seen.append(host)
        return ["8.8.8.8"]

    assert_safe_url("https://faß.de/job", resolver=resolve)
    assert seen == ["xn--fa-hia.de"]


def test_safe_get_keeps_the_logical_hostname() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(200, text=POSTING_HTML)

    client = mock_html(handler)
    r = safe_get(client, "https://jobs.example/roles/1", resolver=public)
    assert r.status_code == 200
    assert seen == ["https://jobs.example/roles/1"]


def test_pinned_backend_connects_to_checked_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_connect(
        self: object,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> object:
        seen.append(host)
        if host == "8.8.8.8":
            from httpcore import ConnectError

            raise ConnectError("first address down")
        return object()

    monkeypatch.setattr("httpcore._backends.sync.SyncBackend.connect_tcp", fake_connect)
    backend = PinnedBackend({"jobs.example": ["8.8.8.8", "1.1.1.1"]})
    backend.connect_tcp("jobs.example", 443)
    assert seen == ["8.8.8.8", "1.1.1.1"]


def test_safe_get_follows_relative_redirect_on_a_public_host() -> None:
    hops: list[tuple[str, str | None]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        hops.append((str(req.url), req.headers.get("host")))
        if req.url.path == "/old":
            return httpx.Response(302, headers={"Location": "/new"})
        return httpx.Response(200, text=POSTING_HTML)

    client = mock_html(handler)
    r = safe_get(client, "https://jobs.example/old", resolver=public)
    assert r.status_code == 200
    assert hops == [
        ("https://jobs.example/old", "jobs.example"),
        ("https://jobs.example/new", "jobs.example"),
    ]


def test_safe_get_rejects_redirect_to_metadata() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://169.254.169.254/"})

    client = mock_html(handler)
    with pytest.raises(UnsafeURL, match="public internet"):
        safe_get(client, "https://jobs.example/job", resolver=public)


def test_safe_get_rejects_redirect_to_loopback() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/"})

    client = mock_html(handler)
    with pytest.raises(UnsafeURL, match="public internet"):
        safe_get(client, "https://jobs.example/job", resolver=public)


def test_safe_get_rejects_too_many_redirects() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/next"})

    client = mock_html(handler)
    with pytest.raises(UnsafeURL, match="too many redirects"):
        safe_get(client, "https://jobs.example/start", resolver=public, max_redirects=2)


def test_from_url_maps_unsafe_url_to_manual_add_error() -> None:
    with pytest.raises(ManualAddError, match="http or https"):
        from_url("file:///etc/passwd", resolver=public)
    with pytest.raises(ManualAddError, match="public internet"):
        from_url("https://169.254.169.254/latest", resolver=public)
    with pytest.raises(ManualAddError, match="public internet"):
        from_url("https://intranet.example/job", resolver=resolve_to("10.0.0.8"))
    with pytest.raises(ManualAddError, match="Paste the posting text"):
        from_url("https://www.linkedin.com/jobs/view/123")


def test_from_url_fetches_public_html() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "jobs.example"
        return httpx.Response(200, text=POSTING_HTML)

    job = from_url("https://jobs.example/roles/1", client=mock_html(handler), resolver=public)
    assert job.board == "manual-url" and job.title == "AI Engineer"
    assert "Build AI agents with Python." in job.description


def test_from_url_rejects_redirect_to_private_address() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://192.168.0.10/secret"})

    with pytest.raises(ManualAddError, match="public internet"):
        from_url("https://jobs.example/roles/1", client=mock_html(handler), resolver=public)


def test_from_url_rejects_redirect_to_linkedin() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://www.linkedin.com/jobs/view/1"})

    with pytest.raises(ManualAddError, match="Paste the posting text"):
        from_url("https://jobs.example/roles/1", client=mock_html(handler), resolver=public)


def test_from_url_greenhouse_still_uses_board_api() -> None:
    payload = {
        "id": 101,
        "title": "AI Engineer",
        "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101",
        "content": "<p>" + ("Build AI agents with Python. " * 12) + "</p>",
        "location": {"name": "Remote"},
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert "boards-api.greenhouse.io/v1/boards/acme/jobs/101" in str(req.url)
        return httpx.Response(200, json=payload)

    job = from_url(
        "https://job-boards.greenhouse.io/acme/jobs/101",
        client=mock_html(handler),
        resolver=public,
    )
    assert job.id == "greenhouse:101"
