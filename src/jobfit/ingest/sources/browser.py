"""Browser agent for company careers pages that no board API covers. Used by `jobfit browse`
and the browser eval suite; returns one search-style Batch that run_ingest dedupes/prefilters.

An LLM picks one tool per step (open_url, get_page_text, click_link, save_posting, finish)
through LLM.structured, so the cost cap, ledger, fallback chain and Langfuse spans all apply.
Depends on: Playwright (PlaywrightDriver only), graphs/sanitize.py, ingest/manual.BLOCKED_HOSTS.

CONSTRAINT: LinkedIn/Indeed are refused, robots.txt is obeyed, every top-level page load waits
out a per-host interval, and the agent never leaves the start site plus known ATS hosts.
"""

from __future__ import annotations

import hashlib
import ipaddress
import time
import urllib.robotparser
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import urldefrag, urljoin, urlparse

import httpx

from jobfit.graphs.prompts import BROWSE_STEP
from jobfit.graphs.sanitize import sanitize, wrap
from jobfit.ingest.manual import BLOCKED_HOSTS
from jobfit.ingest.sources.base import USER_AGENT, Batch
from jobfit.ingest.text import extract_pay, html_to_text
from jobfit.llm.base import LLMError
from jobfit.llm.client import LLM
from jobfit.llm.cost import CostCapExceeded
from jobfit.schemas import BrowserAction, JobPosting

MAX_STEPS = 15  # hard ceiling: a caller can lower it, never raise it
MIN_INTERVAL_S = 2.0  # between page loads on one host, unless robots.txt asks for more
MAX_REFUSALS = 3  # consecutive refused/failed tool calls before the run stops
PREVIEW_CHARS = 800
PAGE_CHARS = 6000
MAX_LINKS = 60
ROBOTS_AGENT = "jobfit-agent"
# Hosted job boards a careers page commonly links out to.
ATS_HOSTS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "workable.com",
    "smartrecruiters.com",
    "myworkdayjobs.com",
)


class BrowseRefused(ValueError):
    """A policy refusal; shown to the model as the tool result, never fetched."""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def _site(host: str) -> str:
    """Registrable-ish domain: last two labels (careers.acme.com -> acme.com); IPs stay whole."""
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        return ".".join(host.split(".")[-2:])


# ---- policy: blocked hosts, allowed sites, robots.txt, rate limit ------------------------------


@dataclass
class SitePolicy:
    start_url: str
    client: httpx.Client
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _robots: dict[str, urllib.robotparser.RobotFileParser | None] = field(default_factory=dict)
    _last: dict[str, float] = field(default_factory=dict)

    def allowed_host(self, host: str) -> bool:
        if any(_matches(host, b) for b in BLOCKED_HOSTS):
            return False
        return _matches(host, _site(_host(self.start_url))) or any(
            _matches(host, a) for a in ATS_HOSTS
        )

    def check(self, url: str) -> None:
        """Raise BrowseRefused unless the agent may load this URL."""
        if urlparse(url).scheme not in ("http", "https"):
            raise BrowseRefused("only http(s) URLs")
        host = _host(url)
        if any(_matches(host, b) for b in BLOCKED_HOSTS):
            raise BrowseRefused(f"{host} is never fetched (its terms forbid automated access)")
        if not self.allowed_host(host):
            raise BrowseRefused(f"{host} is outside this careers site")
        rp = self._robots_for(url)
        if rp is None or not rp.can_fetch(ROBOTS_AGENT, url):
            raise BrowseRefused(f"robots.txt disallows {urlparse(url).path or '/'}")

    def _robots_for(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.client.get(f"{origin}/robots.txt", headers={"User-Agent": USER_AGENT})
            except httpx.HTTPError:
                self._robots[origin] = None  # can't tell: refuse, don't guess
                return None
            if r.status_code in (401, 403) or r.status_code >= 500:
                self._robots[origin] = None
                return None
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            self._robots[origin] = rp
        return self._robots[origin]

    def wait_turn(self, url: str) -> None:
        host = _host(url)
        rp = self._robots.get(f"{urlparse(url).scheme}://{urlparse(url).netloc}")
        delay = float((rp.crawl_delay(ROBOTS_AGENT) if rp else None) or 0)
        gap = max(MIN_INTERVAL_S, delay)
        if host in self._last:
            left = self._last[host] + gap - self.clock()
            if left > 0:
                self.sleep(left)
        self._last[host] = self.clock()


# ---- page loading -----------------------------------------------------------------------------


class PageDriver(Protocol):
    def goto(self, url: str) -> tuple[str, str]:
        """Load a page; return (final URL after redirects, rendered HTML)."""
        ...


@dataclass
class StaticDriver:
    """In-memory site (URL -> HTML) for tests and the offline eval. No network."""

    pages: dict[str, str]
    visited: list[str] = field(default_factory=list)

    def goto(self, url: str) -> tuple[str, str]:
        self.visited.append(url)
        if url not in self.pages:
            raise LookupError(f"404 {url}")
        return url, self.pages[url]


class PlaywrightDriver:
    """Headless Chromium for JS-rendered careers pages. GOTCHA: Playwright's sync API is bound to
    the thread that started it, so each run opens and closes its own instance (see open())."""

    def __init__(self, page: Any) -> None:
        self._page = page

    @classmethod
    @contextmanager
    def open(cls) -> Iterator[PlaywrightDriver]:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                ctx = browser.new_context(user_agent=USER_AGENT)
                # Skip heavy assets, and never let a page pull from a blocked host.
                ctx.route("**/*", _route)
                yield cls(ctx.new_page())
            finally:
                browser.close()

    def goto(self, url: str) -> tuple[str, str]:
        self._page.goto(url, wait_until="domcontentloaded", timeout=20_000)
        with suppress(Exception):  # WHY: busy pages never go idle; the DOM so far is enough
            self._page.wait_for_load_state("networkidle", timeout=5_000)
        return str(self._page.url), str(self._page.content())


def _route(route: Any) -> None:
    req = route.request
    host = _host(req.url)
    if req.resource_type in ("image", "media", "font") or any(
        _matches(host, b) for b in BLOCKED_HOSTS
    ):
        route.abort()
    else:
        route.continue_()


class _Links(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.title = ""
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            url = urldefrag(urljoin(self.base, self._href)).url
            text = " ".join("".join(self._text).split())[:100]
            if urlparse(url).scheme in ("http", "https"):
                self.links.append((text or url, url))
            self._href = None
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)
        if self._in_title:
            self.title += data


@dataclass
class Page:
    url: str
    title: str
    text: str  # sanitized
    links: list[tuple[str, str]]  # (text, url), allowed hosts only, deduped
    flags: list[str]


def parse_page(url: str, raw_html: str, policy: SitePolicy) -> Page:
    lp = _Links(url)
    lp.feed(raw_html)
    seen: set[str] = set()
    links = []
    for text, href in lp.links:
        if href not in seen and href != url and policy.allowed_host(_host(href)):
            seen.add(href)
            links.append((text, href))
    clean = sanitize(html_to_text(raw_html))
    title = sanitize(lp.title).text.strip()[:120]
    return Page(url, title, clean.text, links[:MAX_LINKS], clean.flags)


# ---- the agent ---------------------------------------------------------------------------------


@dataclass
class BrowserSource:
    """A one-off ingest Source: browse `url` toward `goal`, return the saved postings."""

    url: str
    goal: str
    llm: LLM
    driver: PageDriver | None = None  # None: open headless Chromium for this run
    company: str | None = None
    max_steps: int = MAX_STEPS
    sleep: Callable[[float], None] = time.sleep
    name: str = "browser"
    log: list[str] = field(default_factory=list)  # one line per step, for the CLI and evals
    flags: list[str] = field(default_factory=list)  # injection flags seen on pages
    steps: int = 0
    stop_reason: str | None = None

    def fetch(self, client: httpx.Client) -> list[Batch]:
        board = _host(self.url)
        if self.driver is not None:
            jobs, err = self._run(self.driver, client)
        else:
            with PlaywrightDriver.open() as drv:
                jobs, err = self._run(drv, client)
        self.stop_reason = err
        # GOTCHA: sync_batch drops a batch that carries an error, so a run stopped by the cost
        # cap after saving postings reports the reason in stop_reason and keeps its jobs.
        return [Batch(self.name, board, jobs, full_snapshot=False, error=None if jobs else err)]

    def _run(self, driver: PageDriver, client: httpx.Client) -> tuple[list[JobPosting], str | None]:
        policy = SitePolicy(self.url, client, sleep=self.sleep)
        try:
            policy.check(self.url)  # refuse up front, before any model call is paid for
        except BrowseRefused as e:
            return [], str(e)
        tracer = self.llm.tracer
        saved: dict[str, JobPosting] = {}
        page: Page | None = None
        history: list[str] = []
        observation = f"No page loaded yet. Start URL: {self.url}"
        refusals = 0
        err: str | None = None
        with tracer.run("browser_agent", input={"url": self.url, "goal": self.goal}) as trace:
            for step in range(1, min(self.max_steps, MAX_STEPS) + 1):
                self.steps = step
                user = self._prompt(step, page, observation, history, saved)
                try:
                    act = self.llm.structured("browse_step", BROWSE_STEP, user, BrowserAction)
                except (CostCapExceeded, LLMError) as e:  # stop cleanly, keep what was saved
                    err = f"{type(e).__name__}: {str(e)[:200]}"
                    break
                a = act.output
                if a.tool == "finish":
                    history.append(f"{step}. finish: {a.reason[:120]}")
                    break
                with tracer.observe(f"tool.{a.tool}", input=a.model_dump(exclude_none=True)) as ob:
                    try:
                        page, observation = self._tool(a, page, driver, policy, saved)
                        refusals = 0
                    except (BrowseRefused, LookupError) as e:
                        observation, refusals = f"Refused: {e}", refusals + 1
                    except Exception as e:  # page load errors are tool results
                        observation, refusals = f"Failed: {type(e).__name__}", refusals + 1
                    ob.update(output=observation[:300])
                line = f"{step}. {a.tool}({a.url or a.link_id or a.title or ''}) -> "
                history.append(line + observation.split("\n", 1)[0][:120])
                if refusals >= MAX_REFUSALS:
                    err = f"stopped after {MAX_REFUSALS} refused steps in a row"
                    break
            trace.update(output={"saved": list(saved), "steps": self.steps, "error": err})
        tracer.flush()
        self.log = history
        return list(saved.values()), err

    def _load(self, url: str, driver: PageDriver, policy: SitePolicy) -> Page:
        policy.check(url)
        policy.wait_turn(url)
        final, raw = driver.goto(url)
        if final != url:
            policy.check(final)  # a redirect must pass the same rules
        p = parse_page(final, raw, policy)
        self.flags += [f"{final}: {f}" for f in p.flags]
        return p

    def _tool(
        self,
        a: BrowserAction,
        page: Page | None,
        driver: PageDriver,
        policy: SitePolicy,
        saved: dict[str, JobPosting],
    ) -> tuple[Page | None, str]:
        if a.tool == "open_url":
            if not a.url:
                raise BrowseRefused("open_url needs a url")
            p = self._load(a.url, driver, policy)
            return p, f"Loaded {p.url} ({p.title}). Preview:\n{p.text[:PREVIEW_CHARS]}"
        if a.tool == "click_link":
            if page is None or a.link_id is None or not 1 <= a.link_id <= len(page.links):
                raise BrowseRefused("no such link number on the current page")
            p = self._load(page.links[a.link_id - 1][1], driver, policy)
            return p, f"Loaded {p.url} ({p.title}). Preview:\n{p.text[:PREVIEW_CHARS]}"
        if page is None:
            raise BrowseRefused("no page loaded yet")
        if a.tool == "get_page_text":
            return page, f"Full text of {page.url}:\n{page.text[:PAGE_CHARS]}"
        # save_posting
        job = self._posting(page, a)
        if job.id in saved:
            return page, f"Already saved {page.url}"
        saved[job.id] = job
        return page, f"Saved {job.title} ({page.url})"

    def _posting(self, page: Page, a: BrowserAction) -> JobPosting:
        if len(page.text) < 200:
            raise BrowseRefused("this page is too short to be a full job description")
        title = sanitize(a.title or "").text.strip() or page.title or "Untitled role"
        loc = sanitize(a.location or "").text.strip() or None
        ext = hashlib.sha256(page.url.encode()).hexdigest()[:12]
        return JobPosting(
            id=f"browser:{ext}",
            source=self.name,
            external_id=ext,
            board=_host(self.url),
            company=self.company or _company(self.url),
            title=title[:120],
            location=loc,
            url=page.url,
            description=page.text,  # the page's own sanitized text, never model-written
            pay=extract_pay(page.text),
            remote="remote" in f"{loc or ''} {title}".lower(),
        )

    def _prompt(
        self,
        step: int,
        page: Page | None,
        observation: str,
        history: list[str],
        saved: dict[str, JobPosting],
    ) -> str:
        links = (
            "\n".join(f"[{i}] {t} -> {u}" for i, (t, u) in enumerate(page.links, 1))
            if page
            else "(none)"
        )
        block = wrap(sanitize(f"{observation}\n\nLinks:\n{links}").text, tag="page")
        done = "\n".join(f"- {j.title} ({j.url})" for j in saved.values()) or "(none)"
        return (
            f"Goal: {self.goal}\nStep {step} of {min(self.max_steps, MAX_STEPS)}.\n"
            f"Current page: {page.url if page else '(none)'}\n"
            f"Steps so far:\n{chr(10).join(history) or '(none)'}\n"
            f"Saved postings:\n{done}\n\n{block}"
        )


def _company(url: str) -> str:
    host = _host(url).removeprefix("www.")
    if _site(host) == host and host.replace(".", "").isdigit():  # bare IP (local test server)
        return host
    if any(_matches(host, a) for a in ATS_HOSTS):  # job-boards.greenhouse.io/acme -> Acme
        first = urlparse(url).path.strip("/").split("/")[0]
        if first:
            return first.replace("-", " ").title()
    labels = host.split(".")
    return (labels[-2] if len(labels) >= 2 else labels[0]).title()
