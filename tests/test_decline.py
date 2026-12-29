"""Declined roles: off the board, never scored, stay gone when reposted, and restorable. The same
scenario runs on both stores because the rules exist twice (Python and SQL)."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from jobfit.applications.store import stage_after
from jobfit.ingest.sources.base import Batch
from jobfit.schemas import FitResult, JobPosting
from jobfit.store.ingest_store import InMemoryIngestStore, PgIngestStore
from jobfit.store.repo import InMemoryRepo, PgRepo

DSN = os.getenv("DATABASE_URL")
pg = pytest.param(
    "pg",
    marks=[pytest.mark.db, pytest.mark.skipif(not DSN, reason="needs DATABASE_URL")],
)


@pytest.fixture(params=["memory", pg])
def stores(request: pytest.FixtureRequest) -> Iterator[tuple[Any, Any]]:
    if request.param == "memory":
        repo = InMemoryRepo()
        yield InMemoryIngestStore(repo), repo
        return
    from jobfit.store.db import connect

    assert DSN
    yield PgIngestStore(DSN), PgRepo(DSN)
    with connect(DSN) as c:
        c.execute("delete from jobs where source = 'pytest-decline'")


@pytest.fixture
def company() -> str:
    return f"Acme {uuid.uuid4().hex[:8]}"


def posting(company: str, n: int, title: str = "Software Engineer III") -> JobPosting:
    return JobPosting(
        id=f"pytest-decline:{company}:{n}",
        source="pytest-decline",
        external_id=str(n),
        board=company,
        company=company,
        title=title,
        description="Build things.",
    )


def test_reposts_stay_declined_until_restored(stores: tuple[Any, Any], company: str) -> None:
    store, repo = stores
    first, copy = posting(company, 1), posting(company, 2)
    repost = posting(company.upper(), 3, " software engineer iii ").model_copy(
        update={"board": company}
    )
    other = posting(company, 4, "Software Engineer")

    def stage(j: JobPosting) -> str:
        return str(repo.get_job(j.id).stage)

    store.sync_batch(Batch("pytest-decline", company, [first, copy], True))
    repo.set_stage(first.id, "declined", "too_senior")
    repo.set_stage(first.id, "declined", None)  # changing the reason keeps the decline date
    store.sync_batch(Batch("pytest-decline", company, [first, copy, repost, other], True))

    assert store.decline_reposts() == 1
    assert store.decline_reposts() == 0
    assert stage(repost) == "declined"
    assert stage(copy) == "new"  # was already on the board when the first was declined
    assert stage(other) == "new"

    repo.set_stage(first.id, "new")
    assert (stage(first), stage(repost)) == ("new", "new")
    assert store.decline_reposts() == 0  # restoring sticks


def test_restored_repost_stays_restored(stores: tuple[Any, Any], company: str) -> None:
    store, repo = stores
    first, second, third = (posting(company, n) for n in (1, 2, 3))

    def sync(*jobs: JobPosting) -> int:
        store.sync_batch(Batch("pytest-decline", company, list(jobs), True))
        return int(store.decline_reposts())

    def stages() -> list[str]:
        return [repo.get_job(j.id).stage for j in (first, second, third)]

    sync(first)
    repo.set_stage(first.id, "declined", "too_senior")
    assert sync(first, second, third) == 2
    repo.set_stage(second.id, "new")  # restore one repost only
    assert sync(first, second, third) == 0
    assert stages() == ["declined", "new", "declined"]

    repo.set_stage(third.id, "declined", "location")  # a reason doesn't turn it into an original
    repo.set_stage(first.id, "new")
    assert stages() == ["new", "new", "new"]


def test_declined_jobs_are_never_scored_or_reopened(stores: tuple[Any, Any], company: str) -> None:
    store, repo = stores
    unscored, scored = posting(company, 1), posting(company, 2, "Data Engineer")
    board = [unscored, scored]
    ours = {j.id for j in board}
    store.sync_batch(Batch("pytest-decline", company, board, True))
    store.save_prefilter(unscored.id, "pass", 0.9, 99.0)
    repo.save_fit(
        scored.id,
        FitResult(fit_score=100, verdict="strong", verdict_line="", assessments=[], top_gaps=[]),
    )

    def queues() -> set[str]:
        jobs = store.candidates(1000) + store.stale_scored("other-version", 1000)
        return {j.id for j in [*jobs, *store.unprefiltered()]} & ours

    assert queues() == ours
    for j in board:
        repo.set_stage(j.id, "declined")
    assert queues() == set()

    store.sync_batch(Batch("pytest-decline", company, [scored], True))  # one closes
    store.sync_batch(Batch("pytest-decline", company, board, True))  # and reopens
    assert {repo.get_job(j.id).stage for j in board} == {"declined"}
    assert queues() == set()


def test_mail_never_moves_a_declined_card() -> None:
    assert all(stage_after("declined", t) is None for t in ("applied", "offer", "rejected"))
