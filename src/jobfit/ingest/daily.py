"""Daily recovery for the serialized GitHub workflow, using existing run history."""

from typing import Any

from jobfit.ingest.config import SourceKeys, load_ingest_config, load_watchlist
from jobfit.ingest.pipeline import collect_only, summary
from jobfit.ingest.sources import build_sources
from jobfit.store.db import connect
from jobfit.store.ingest_store import PgIngestStore


def daily_history(dsn: str) -> tuple[set[str], bool]:
    with connect(dsn) as conn:
        rows = conn.execute(
            """select stats, notes from ingest_runs where kind = 'jobs'
               and status in ('ok', 'partial', 'failed') and finished_at is not null
               and notes @> '["daily collection"]'::jsonb
               and started_at >= (date_trunc('day', now() at time zone 'America/New_York')
                                  at time zone 'America/New_York')"""
        ).fetchall()
    done = {name for stats, _ in rows for name, data in stats.items() if not data["errors"]}
    # These feeds permit one fetch per day. Do not repeat successful categories
    # after another category fails. Other providers can retry partial fetches.
    attempted = {name for stats, _ in rows for name in stats}
    skip = done | (attempted & {"remotive", "remoteok"})
    return skip, any("process requested" in notes for _, notes in rows)


def collect(dsn: str, *, daily: bool, only: set[str] | None) -> dict[str, Any]:
    cfg = load_ingest_config()
    sources, notes = build_sources(cfg, load_watchlist(), SourceKeys(), only)
    if not sources:
        raise SystemExit("No configured sources to collect")
    done, requested = daily_history(dsn) if daily else (set(), False)
    pending = [src for src in sources if src.name not in done]
    if not pending:
        return {"status": "already_collected", "process": False, "notes": notes}
    notes.append("daily collection" if daily else "collection only")
    rep = collect_only(PgIngestStore(dsn), cfg, pending, notes, request_processing=not requested)
    # Only one automatic scoring/mail pass. Late recoveries queue new jobs for the next pass.
    return {**summary(rep), "process": "process requested" in rep.notes, "notes": rep.notes}
