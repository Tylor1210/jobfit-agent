"""Recovery and read-only preview using fake sources and optional test Postgres."""

import json
import os
from typing import Any

import httpx
import pytest

from jobfit import cli
from jobfit.graphs.common import Deps
from jobfit.ingest import daily, pipeline
from jobfit.ingest.config import SourceKeys, Watchlist, load_ingest_config
from jobfit.ingest.prefilter import ProfileMatcher, title_ok
from jobfit.ingest.recheck import preview
from jobfit.ingest.sources.base import Batch
from jobfit.rag.embedder import HashEmbedder
from jobfit.schemas import JobPosting
from jobfit.store.db import connect
from jobfit.store.ingest_store import InMemoryIngestStore
from jobfit.store.repo import InMemoryRepo


class Feed:
    def __init__(self, name: str, jobs: list[JobPosting], error: str | None = None):
        self.name, self.jobs, self.error = name, jobs, error
        self.calls = 0

    def fetch(self, client: httpx.Client) -> list[Batch]:
        self.calls += 1
        return [Batch(self.name, "test", self.jobs, error=self.error)]


def test_combined_titles_and_preview(job: JobPosting, deps: Deps) -> None:
    cfg = load_ingest_config().prefilter.model_copy(update={"min_similarity": -1})
    for title in [
        "Forward Deployed Engineer",
        "Solutions Architect",
        "Implementation Specialist",
        "Configuration Specialist",
        "Integration Engineer",
        "AI Engineer",
        "Backend Engineer",
        "Software Engineer",
        "Python Developer",
        "Solutions Engineer",
    ]:
        assert title_ok(title, cfg)
    for title in [
        "Software Engineer, International",
        "Software Engineer - Database Engine Internals",
        "Integration Engineer, Active Directory",
        "Software Engineer Intern",
        "Software Engineering Internship",
        "Software Intern (Summer 2027)",
    ]:
        assert title_ok(title, cfg)
    for title in [
        "Staff Software Engineer",
        "Product Management Intern",
        "Vice-President, Integration",
        "Head-of-Implementation",
        "VP Integration",
    ]:
        assert not title_ok(title, cfg)
    job.remote = True
    job.location = "Remote USA"
    variant = job.model_copy(update={"id": "variant", "title": job.title + " (Miami)"})
    other = job.model_copy(update={"id": "other", "company": "Another"})
    report = preview(
        [(job, "pass"), (variant, "title"), (other, "location")],
        cfg,
        ProfileMatcher(deps.profile, HashEmbedder()),
    )
    assert report["transitions"] == {"title -> duplicate": 1, "location -> pass": 1}
    assert [row["id"] for row in report["candidates"]] == ["other"]


def test_scoring_crash_keeps_collection(
    job: JobPosting, deps: Deps, monkeypatch: pytest.MonkeyPatch
) -> None:
    job.remote, job.location = True, "Remote USA"
    cfg = load_ingest_config().model_copy(deep=True)
    cfg.prefilter.min_similarity = -1
    assert isinstance(deps.repo, InMemoryRepo)
    store = InMemoryIngestStore(deps.repo)
    feed = Feed("greenhouse", [job])
    rep = pipeline.collect_only(store, cfg, [feed], [])
    assert store.unprefiltered() == [deps.repo.jobs[job.id]]

    def fail(*args: Any) -> None:
        raise RuntimeError("offline")

    monkeypatch.setattr(pipeline, "run_fit", fail)
    with pytest.raises(RuntimeError, match="offline"):
        pipeline.run_ingest(deps, store, cfg, Watchlist(), SourceKeys(), HashEmbedder(), sources=[])
    assert store.runs[rep.run_id]["status"] == "ok"
    assert store.candidates(1)[0].id == job.id
    assert feed.calls == 1


def test_recovery_skips_completed_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = Feed("greenhouse", []), Feed("lever", [], "unavailable")
    store = InMemoryIngestStore(InMemoryRepo())
    done: set[str] = set()
    monkeypatch.setattr(daily, "daily_history", lambda _: (done, bool(done)))
    monkeypatch.setattr(daily, "PgIngestStore", lambda _: store)
    monkeypatch.setattr(daily, "build_sources", lambda *args: ([first, second], []))
    result = daily.collect("fake", daily=True, only=None)
    assert result["status"] == "partial" and result["process"]
    done.add(first.name)
    second.error = None
    assert not daily.collect("fake", daily=True, only=None)["process"]
    done.add(second.name)
    assert daily.collect("fake", daily=True, only=None)["status"] == "already_collected"
    assert (first.calls, second.calls) == (1, 2)


@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs test Postgres")
def test_postgres_preview_and_daily_history(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dsn = os.environ["DATABASE_URL"]
    monkeypatch.setattr(cli, "_dsn", lambda: dsn)
    monkeypatch.setattr("jobfit.rag.embedder.get_embedder", HashEmbedder)
    monkeypatch.setattr("jobfit.app.build_deps", lambda **kw: pytest.fail("initialized AI"))
    with connect(dsn) as c:
        try:
            c.execute("""insert into jobs
                (id,external_id,source,company,title,description,prefilter)
                values ('preview:test','test','preview','Test','Accountant','test','title')""")
            c.execute("""insert into ingest_runs(status,notes,stats,finished_at)
                values ('partial','["daily collection","preview:test"]',
                '{"test_ok":{"errors":[]},"test_bad":{"errors":["failed"]}}',now())""")
            assert "test_ok" in daily.daily_history(dsn)[0]
            assert "test_bad" not in daily.daily_history(dsn)[0]

            def snapshot() -> Any:
                return c.execute("select * from jobs order by id").fetchall(), c.execute(
                    "select * from ingest_runs order by id"
                ).fetchall()

            before = snapshot()
            cli.main(["ingest", "--dry-run"])
            output = json.loads(capsys.readouterr().out)
            assert output["dry_run"] and output["transitions"]["title -> title"] >= 1
            assert snapshot() == before
        finally:
            c.execute("delete from jobs where id='preview:test'")
            c.execute("""delete from ingest_runs where notes @> '["preview:test"]'::jsonb""")


def test_total_outage_is_a_failure() -> None:
    store = InMemoryIngestStore(InMemoryRepo())
    result = pipeline.collect_only(
        store,
        load_ingest_config(),
        [Feed("lever", [], "unavailable")],
        [],
        request_processing=True,
    )
    assert result.status == "failed"
    assert "process requested" not in result.notes


def test_collect_exit_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_dsn", lambda: "fake")
    monkeypatch.setattr(daily, "collect", lambda *a, **kw: {"status": "partial"})
    cli.main(["ingest", "--collect-only"])
    monkeypatch.setattr(daily, "collect", lambda *a, **kw: {"status": "failed"})
    with pytest.raises(SystemExit) as error:
        cli.main(["ingest", "--collect-only"])
    assert error.value.code == 2
