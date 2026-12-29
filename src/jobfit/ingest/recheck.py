"""Read-only replay against the open inventory. Never invoke ingest or fit."""

from collections import Counter
from dataclasses import asdict
from typing import Any

from jobfit.ingest.config import Prefilter
from jobfit.ingest.prefilter import ProfileMatcher, base_title, evaluate
from jobfit.schemas import JobPosting
from jobfit.store.db import connect


def read_inventory(dsn: str) -> list[tuple[JobPosting, str]]:
    with connect(dsn, dict_rows=True) as conn, conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """select * from jobs where status = 'open' and source <> 'manual'
               and (prefilter = 'pass' or (fit is null and
                    prefilter in ('title','location','duplicate','similarity')))
               order by id"""
        ).fetchall()
    return [(JobPosting.model_validate(row), row["prefilter"]) for row in rows]


def preview(
    inventory: list[tuple[JobPosting, str]], cfg: Prefilter, matcher: ProfileMatcher
) -> dict[str, Any]:
    # Existing passes keep their slot, even if a rechecked variant ranks higher.
    accepted = {(j.company.lower(), base_title(j.title)) for j, old in inventory if old == "pass"}
    rejected = [(j, old) for j, old in inventory if old != "pass"]
    results = evaluate([j for j, _ in rejected], cfg, matcher)
    transitions: Counter[str] = Counter()
    recovered: list[dict[str, Any]] = []
    for job, old in rejected:
        v = results[job.id]
        new = v.verdict
        if new == "pass" and (job.company.lower(), base_title(job.title)) in accepted:
            new = "duplicate"
        transitions[f"{old} -> {new}"] += 1
        if new == "pass":
            recovered.append(
                dict(
                    id=job.id,
                    company=job.company,
                    title=job.title,
                    location=job.location,
                    previous=old,
                    rank=v.rank,
                    similarity=v.similarity,
                    details=asdict(v.details) if v.details else None,
                    career=asdict(v.career) if v.career else None,
                    url=job.url,
                )
            )
    recovered.sort(key=lambda row: row["rank"], reverse=True)
    return {
        "dry_run": True,
        "ranking_version": "v4",
        "checked": len(rejected),
        "transitions": dict(transitions),
        "would_pass": len(recovered),
        "candidates": recovered,
    }
