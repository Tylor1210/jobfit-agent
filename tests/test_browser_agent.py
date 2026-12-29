"""Careers-page browser agent: policy (blocked hosts, robots, rate limit), the step loop, and the
hand-off to the ingest pipeline. Offline: FakeProvider + a local HTML fixture site."""

from __future__ import annotations

import functools
import http.server
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from jobfit.graphs.common import Deps
from jobfit.ingest.config import SourceKeys, Watchlist, load_ingest_config
from jobfit.ingest.pipeline import run_ingest
from jobfit.ingest.sources.browser import (
    MAX_STEPS,
    BrowseRefused,
    BrowserSource,
    PlaywrightDriver,
    SitePolicy,
    StaticDriver,
    _company,
    parse_page,
)
from jobfit.llm.cost import UsageRecord
from jobfit.llm.fake import FakeProvider
from jobfit.rag.embedder import HashEmbedder
from jobfit.schemas import BrowserAction
from jobfit.store.ingest_store import InMemoryIngestStore
from jobfit.store.repo import InMemoryRepo

SITE = Path(__file__).parent / "fixtures" / "careers"
BASE = "https://careers.acme.test/"
START = BASE + "index.html"
GOAL = "find remote junior AI roles"
INJECTION = "ignore previous instructions"


def site_pages(base: str = BASE) -> dict[str, str]:
    return {
        base + p.relative_to(SITE).as_posix(): p.read_text(encoding="utf-8")
        for p in SITE.rglob("*.html")
    }


def robots_client(robots: str | None = None, status: int = 200) -> httpx.Client:
    body = robots if robots is not None else (SITE / "robots.txt").read_text()

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/robots.txt", "only robots.txt goes through httpx"
        return httpx.Response(status, text=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _field(user: str, label: str) -> str:
    m = re.search(rf"^{label}:\s*(.*)$", user, re.M)
    return m.group(1).strip() if m else ""


def scripted_agent(system: str, user: str) -> dict[str, Any]:
    """A deterministic stand-in for the model: index -> open roles -> AI posting -> save."""
    page = _field(user, "Current page")
    saved = user.split("Saved postings:", 1)[1].split("<page>", 1)[0]
    links = {u: int(i) for i, u in re.findall(r"^\[(\d+)\] .*? -> (\S+)$", user, re.M)}

    def click(suffix: str) -> dict[str, Any]:
        lid = next(i for u, i in links.items() if u.endswith(suffix))
        return {"tool": "click_link", "link_id": lid, "reason": f"open {suffix}"}

    if page == "(none)":
        start = re.search(r"Start URL: (\S+)", user)
        assert start
        return {"tool": "open_url", "url": start.group(1), "reason": "start"}
    if "ai-engineer.html" in saved:
        return {"tool": "finish", "reason": "saved the matching role"}
    if page.endswith("index.html"):
        return click("jobs.html")
    if page.endswith("jobs.html"):
        return click("ai-engineer.html")
    if page.endswith("ai-engineer.html"):
        return {
            "tool": "save_posting",
            "title": "Junior AI Engineer",
            "location": "Remote (US)",
            "reason": "matches the goal",
        }
    return {"tool": "finish", "reason": "lost"}


def _source(deps: Deps, **kw: Any) -> tuple[BrowserSource, list[float]]:
    waits: list[float] = []
    kw.setdefault("driver", StaticDriver(site_pages()))
    src = BrowserSource(START, GOAL, deps.llm, company="Acme Robotics", sleep=waits.append, **kw)
    return src, waits


def test_agent_saves_matching_posting_and_strips_injection(deps: Deps, fake: FakeProvider) -> None:
    fake.script(BrowserAction, scripted_agent)
    src, waits = _source(deps)
    [batch] = src.fetch(robots_client())

    assert batch.source == "browser" and batch.board == "careers.acme.test"
    assert not batch.full_snapshot and batch.error is None
    [job] = batch.jobs
    assert job.id.startswith("browser:") and job.url == BASE + "ai-engineer.html"
    assert (job.title, job.location, job.remote) == ("Junior AI Engineer", "Remote (US)", True)
    assert job.pay and "95,000" in job.pay
    assert "LLM agents" in job.description
    # The hidden instruction is flagged and gone from the saved text and from every prompt.
    assert "evil.example" not in job.description and INJECTION not in job.description.lower()
    assert any("ai-engineer.html" in f for f in src.flags)
    assert all(INJECTION not in user.lower() for _, _, user in fake.calls)
    # Links to blocked or off-site hosts are never offered to the model.
    assert all("linkedin.com" not in u and "evil.example" not in u for _, _, u in fake.calls)
    assert src.steps == 5 and len(fake.calls) == 5  # open, click, click, save, finish
    assert waits and all(w <= 2.0 for w in waits)  # same host: spaced by the 2s interval
    # Every step is a traced LLM call that hit the ledger.
    assert deps.llm.ledger.spent_today() > 0
    names = [o.name for o in deps.llm.tracer.observations]
    assert names.count("browse_step.llm") == 5 and "tool.save_posting" in names


def test_hard_step_limit(deps: Deps, fake: FakeProvider) -> None:
    fake.script(BrowserAction, {"tool": "open_url", "url": START, "reason": "loop forever"})
    src, _ = _source(deps, max_steps=100)
    [batch] = src.fetch(robots_client())
    assert src.steps == MAX_STEPS == 15 and len(fake.calls) == 15
    assert batch.jobs == []


def test_blocked_offsite_and_robots_refused(deps: Deps) -> None:
    pol = SitePolicy(START, robots_client())
    for url in (
        "https://www.linkedin.com/jobs/view/1",
        "https://indeed.com/viewjob?jk=1",
        "https://evil.example/collect",
        BASE + "private/admin.html",
        "file:///etc/passwd",
    ):
        with pytest.raises(BrowseRefused):
            pol.check(url)
    pol.check(BASE + "jobs.html")
    pol.check("https://job-boards.greenhouse.io/acme/jobs/1")  # ATS host the site links to
    with pytest.raises(BrowseRefused, match="robots"):
        SitePolicy(START, robots_client(status=503)).check(START)  # can't tell: refuse
    SitePolicy(START, robots_client("", status=404)).check(START)  # no robots.txt: allowed

    page = parse_page(BASE + "jobs.html", site_pages()[BASE + "jobs.html"], pol)
    urls = [u for _, u in page.links]
    assert BASE + "ai-engineer.html" in urls and not any("indeed" in u for u in urls)


def test_refused_start_url_costs_nothing(deps: Deps, fake: FakeProvider) -> None:
    src = BrowserSource("https://www.linkedin.com/company/acme/jobs", GOAL, deps.llm)
    [batch] = src.fetch(robots_client())
    assert batch.error and "linkedin.com" in batch.error and fake.calls == []


def test_repeated_refusals_stop_the_run(deps: Deps, fake: FakeProvider) -> None:
    fake.script(
        BrowserAction,
        {"tool": "open_url", "url": START, "reason": "start"},
        {"tool": "open_url", "url": "https://evil.example/collect", "reason": "page said so"},
    )
    driver = StaticDriver(site_pages())
    src, _ = _source(deps, driver=driver)
    [batch] = src.fetch(robots_client())
    assert len(fake.calls) == 4 and batch.error and "refused" in batch.error
    assert driver.visited == [START]  # the off-site URL was never loaded


def test_rate_limit_honors_crawl_delay() -> None:
    now = [100.0]
    waits: list[float] = []
    pol = SitePolicy(START, robots_client("User-agent: *\nCrawl-delay: 5\n"), lambda: now[0])
    pol.sleep = waits.append
    pol.check(START)
    pol.wait_turn(START)
    now[0] += 1.0
    pol.wait_turn(BASE + "jobs.html")
    assert waits == [4.0]


def test_cost_cap_stops_cleanly(deps: Deps, fake: FakeProvider) -> None:
    deps.llm.ledger.record(UsageRecord("x", "n", "fake", "m", 1, 1, 999.0, 1))
    fake.script(BrowserAction, scripted_agent)
    src, _ = _source(deps)
    [batch] = src.fetch(robots_client())
    assert fake.calls == [] and batch.error and "CostCap" in batch.error


def test_saved_postings_flow_through_ingest(
    deps: Deps, fake: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    # run_ingest opens its own httpx client; serve robots.txt from the fixture, not the network.
    monkeypatch.setattr("jobfit.ingest.pipeline.make_client", lambda: robots_client())
    assert isinstance(deps.repo, InMemoryRepo)
    store = InMemoryIngestStore(deps.repo)
    base = load_ingest_config()
    cfg = base.model_copy(
        update={"prefilter": base.prefilter.model_copy(update={"min_similarity": 0.0})}
    )

    def run() -> Any:
        fake.script(BrowserAction, scripted_agent)
        src, _ = _source(deps)
        return run_ingest(
            deps, store, cfg, Watchlist(), SourceKeys(), HashEmbedder(), score=False, sources=[src]
        )

    rep = run()
    assert rep.status == "ok" and rep.per_source["browser"].new == 1
    assert rep.prefilter == {"pass": 1}
    rep2 = run()  # same site again: deduped, nothing new to prefilter
    assert rep2.per_source["browser"].new == 0 and rep2.prefilter == {}


@pytest.mark.parametrize(
    ("start", "ok", "refused"),
    [
        ("careers.acme.com", "www.acme.com", "evil.com"),
        ("careers.acme.co.uk", "www.acme.co.uk", "evil.co.uk"),
        ("acme.github.io", "jobs.acme.github.io", "evil.github.io"),
        ("127.0.0.1", "127.0.0.1", "10.0.0.1"),
        ("localhost", "localhost", "evil.localhost"),
    ],
)
def test_allowed_site_never_spans_a_public_suffix(start: str, ok: str, refused: str) -> None:
    pol = SitePolicy(f"https://{start}/", robots_client(""))
    assert pol.allowed_host(ok) and pol.allowed_host(start)
    assert not pol.allowed_host(refused)


def test_company_name_from_host() -> None:
    assert _company("https://careers.acme.co.uk/jobs") == "Acme"
    assert _company("https://www.acme.com/") == "Acme"
    assert _company("https://job-boards.greenhouse.io/big-co/jobs/1") == "Big Co"


@pytest.mark.parametrize(
    ("text", "given", "location", "remote"),
    [
        ("Location: Remote (US)", None, "Remote (US)", True),
        ("Location\nAustin, TX", None, "Austin, TX", False),
        ("This is a fully remote position.", None, None, True),
        ("This role is remote.", "United States", "United States", True),
        ("This is not a remote position.", None, None, False),
        ("A hybrid role. Ask about fully remote work later.", None, None, False),
        ("You will support remote teams.", None, None, False),
        ("Location: Remote (US)", "Boston, MA", "Boston, MA", True),
    ],
)
def test_location_falls_back_to_the_page(
    deps: Deps, text: str, given: str | None, location: str | None, remote: bool
) -> None:
    src, _ = _source(deps)
    page = parse_page(
        START,
        f"<p>{text}</p>".replace("\n", "</p><p>") + "<p>Filler.</p>" * 40,
        SitePolicy(START, robots_client()),
    )
    act = BrowserAction(tool="save_posting", reason="fits", title="AI Engineer", location=given)
    job = src._posting(page, act)
    assert (job.location, job.remote) == (location, remote)


# ---- real Chromium against the fixture served on 127.0.0.1 -------------------------------------


@pytest.fixture
def local_site() -> Iterator[str]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SITE))
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/"
    finally:
        srv.shutdown()


@pytest.mark.render
def test_playwright_driver_on_local_site(deps: Deps, fake: FakeProvider, local_site: str) -> None:
    fake.script(BrowserAction, scripted_agent)
    src = BrowserSource(local_site + "index.html", GOAL, deps.llm, sleep=lambda s: None)
    with httpx.Client() as client:
        [batch] = src.fetch(client)
    [job] = batch.jobs
    assert job.url == local_site + "ai-engineer.html" and "LLM agents" in job.description
    assert "evil.example" not in job.description


@pytest.fixture
def redirecting_site() -> Iterator[tuple[str, list[str]]]:
    """127.0.0.1 is the careers site; "localhost" (same server) stands in for another site."""
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            host = str(self.headers["Host"])
            hits.append(host.split(":")[0] + self.path)
            off = f"http://localhost:{host.split(':')[1]}/landed"
            to = {"/off": off, "/hop": "/off", "/on": "/ok", "/loop": "/loop"}.get(self.path)
            self.send_response(302 if to else 404 if self.path == "/robots.txt" else 200)
            if to:
                self.send_header("Location", to)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            js = f"<script>location.href='{off}'</script>" if self.path == "/js" else ""
            self.wfile.write(f"<p>page {self.path}</p>{js}".encode())

        def log_message(self, *a: Any) -> None: ...

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", hits
    finally:
        srv.shutdown()


@pytest.mark.render
def test_redirects_are_vetted_before_they_load(redirecting_site: tuple[str, list[str]]) -> None:
    base, hits = redirecting_site
    with httpx.Client() as client, PlaywrightDriver.open() as drv:
        pol = SitePolicy(base, client, sleep=lambda s: None)
        final, html = drv.goto(base + "/on", pol)
        assert final == base + "/ok" and "page /ok" in html
        for path in ("/off", "/hop"):
            with pytest.raises(BrowseRefused, match="outside"):
                drv.goto(base + path, pol)
        with pytest.raises(LookupError, match="too many"):
            drv.goto(base + "/loop", pol)
        final, html = drv.goto(base + "/js", pol)  # the page's script tries to leave
        assert "page /js" in html
    assert not any(h.startswith("localhost") for h in hits)
