"""Job tracker persistence. Graph `save` and `load_job` nodes, ingestion (Phase 3) and the API
(Phase 5) all go through this interface.

TODO (Phase 7): wrap behind a TrackerSink interface with SupabaseSink default + SmartsheetSink stub.
"""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from jobfit.schemas import REPOST, Drafts, FitResult, JobPosting, Stage

if TYPE_CHECKING:
    import psycopg


class Repo(Protocol):
    def upsert_job(self, job: JobPosting) -> None: ...
    def get_job(self, job_id: str) -> JobPosting | None: ...
    def save_fit(self, job_id: str, fit: FitResult) -> None: ...
    def get_fit(self, job_id: str) -> FitResult | None: ...
    def set_reviewed(self, job_id: str, reviewed: bool) -> bool: ...
    def set_stage(self, job_id: str, stage: Stage, reason: str | None = None) -> None: ...
    def save_tailor(self, job_id: str, thread_id: str, status: str, **fields: Any) -> None: ...
    def save_pdf(self, job_id: str, kind: str, filename: str, data: bytes) -> None: ...
    def get_pdf(self, job_id: str, kind: str) -> tuple[str, bytes] | None: ...


def role_key(job: JobPosting) -> tuple[str, str]:
    """Same company and title = the same role. Mirrored in SQL by the declined-role queries."""
    return job.company.strip().lower(), job.title.strip().lower()


class InMemoryRepo:
    def __init__(self) -> None:
        self.jobs: dict[str, JobPosting] = {}
        self.fits: dict[str, FitResult] = {}
        self.tailor: dict[str, dict[str, Any]] = {}
        self.pdfs: dict[tuple[str, str], tuple[str, bytes]] = {}
        self.declines: dict[str, tuple[str | None, datetime]] = {}  # job id -> reason, when
        self.reviewed: set[str] = set()
        self.restored: set[str] = set()  # once restored, never auto-declined as a repost

    def upsert_job(self, job: JobPosting) -> None:
        self.jobs[job.id] = job

    def get_job(self, job_id: str) -> JobPosting | None:
        return self.jobs.get(job_id)

    def save_fit(self, job_id: str, fit: FitResult) -> None:
        self.fits[job_id] = fit

    def get_fit(self, job_id: str) -> FitResult | None:
        return self.fits.get(job_id)

    def set_reviewed(self, job_id: str, reviewed: bool) -> bool:
        if job_id not in self.jobs or self.jobs[job_id].stage != "new":
            return False
        (self.reviewed.add if reviewed else self.reviewed.discard)(job_id)
        return True

    def set_stage(self, job_id: str, stage: Stage, reason: str | None = None) -> None:
        self.reviewed.discard(job_id)
        old = self.jobs[job_id]
        self.jobs[job_id] = old.model_copy(update={"stage": stage})
        if stage == "declined":
            was, at = self.declines.get(job_id, (None, datetime.now(UTC)))
            self.declines[job_id] = (REPOST if was == REPOST else reason, at)
        elif old.stage == "declined":
            was, _ = self.declines.pop(job_id, (None, None))
            self.restored.add(job_id)
            if was == REPOST:
                return
            for jid, (why, _) in list(self.declines.items()):
                if why == REPOST and role_key(self.jobs[jid]) == role_key(old):
                    del self.declines[jid]
                    self.restored.add(jid)
                    self.jobs[jid] = self.jobs[jid].model_copy(update={"stage": "new"})

    def save_tailor(self, job_id: str, thread_id: str, status: str, **fields: Any) -> None:
        self.tailor.setdefault(job_id, {}).update(thread_id=thread_id, status=status, **fields)

    def save_pdf(self, job_id: str, kind: str, filename: str, data: bytes) -> None:
        self.pdfs[(job_id, kind)] = (filename, data)

    def get_pdf(self, job_id: str, kind: str) -> tuple[str, bytes] | None:
        return self.pdfs.get((job_id, kind))


_TAILOR_COLS = {"drafts", "issues", "resume_pdf", "cover_pdf", "trace_url"}


class PgRepo:
    def __init__(self, dsn: str) -> None:
        from jobfit.store.db import SharedConnection

        self._db = SharedConnection(dsn, dict_rows=True)

    def _conn(self) -> AbstractContextManager[psycopg.Connection[Any]]:
        # Shared, timeout-bounded connection; `with` does not close it (see store/db.py).
        return self._db.use()

    def upsert_job(self, job: JobPosting) -> None:
        with self._conn() as c:
            c.execute(
                """insert into jobs (id, source, external_id, board, company, title, location,
                     url, description, pay, posted_at, remote, closes_at, status, stage)
                   values (%(id)s, %(source)s, %(external_id)s, %(board)s, %(company)s,
                     %(title)s, %(location)s, %(url)s, %(description)s, %(pay)s, %(posted_at)s,
                     %(remote)s, %(closes_at)s, %(status)s, %(stage)s)
                   on conflict (id) do update set title = excluded.title,
                     location = excluded.location, url = excluded.url,
                     description = excluded.description, pay = excluded.pay,
                     remote = excluded.remote, closes_at = excluded.closes_at,
                     status = excluded.status, last_seen = now()""",
                job.model_dump(),
            )

    def get_job(self, job_id: str) -> JobPosting | None:
        with self._conn() as c:
            row = c.execute("select * from jobs where id = %s", (job_id,)).fetchone()
        return JobPosting.model_validate(row) if row else None

    def save_fit(self, job_id: str, fit: FitResult) -> None:
        with self._conn() as c:
            c.execute(
                """update jobs set fit = %s, fit_score = %s, injection_flags = %s,
                   scored_at = now() where id = %s""",
                (fit.model_dump_json(), fit.fit_score, json.dumps(fit.injection_flags), job_id),
            )

    def get_fit(self, job_id: str) -> FitResult | None:
        with self._conn() as c:
            row = c.execute("select fit from jobs where id = %s", (job_id,)).fetchone()
        return FitResult.model_validate(row["fit"]) if row and row["fit"] else None

    def set_reviewed(self, job_id: str, reviewed: bool) -> bool:
        with self._conn() as c:
            return (
                c.execute(
                    """update jobs set reviewed_at = case when %s then coalesce(reviewed_at, now())
                   else null end where id = %s and stage = 'new'""",
                    (reviewed, job_id),
                ).rowcount
                == 1
            )

    def set_stage(self, job_id: str, stage: Stage, reason: str | None = None) -> None:
        with self._conn() as c, c.transaction():
            if stage == "declined":
                c.execute(
                    # A repost stays marked as one, or restoring the original would miss it.
                    """update jobs set stage = 'declined',
                         decline_reason = case when stage = 'declined' and decline_reason = %s
                           then decline_reason else %s end,
                         declined_at = case when stage = 'declined'
                           then declined_at else now() end
                       where id = %s""",
                    (REPOST, reason, job_id),
                )
                return
            # WHY: restoring a role also frees the reposts that were declined on its behalf.
            # declined_at is kept: it marks a restored job, which decline_reposts then skips.
            c.execute(
                """update jobs r set stage = 'new', reviewed_at = null, decline_reason = null
                   from jobs j where j.id = %s and j.stage = 'declined' and r.id <> j.id
                     and j.decline_reason is distinct from r.decline_reason
                     and r.stage = 'declined' and r.decline_reason = %s
                     and lower(trim(r.company)) = lower(trim(j.company))
                     and lower(trim(r.title)) = lower(trim(j.title))""",
                (job_id, REPOST),
            )
            c.execute(
                "update jobs set stage = %s, reviewed_at = null, decline_reason = null "
                "where id = %s",
                (stage, job_id),
            )

    def save_tailor(self, job_id: str, thread_id: str, status: str, **fields: Any) -> None:
        # CONSTRAINT: column names are interpolated into SQL, so only known columns pass.
        unknown = set(fields) - _TAILOR_COLS
        if unknown:
            raise ValueError(f"unknown tailor_runs columns: {unknown}")
        drafts = fields.get("drafts")
        if isinstance(drafts, Drafts):
            fields["drafts"] = drafts.model_dump_json()
        if "issues" in fields:
            fields["issues"] = json.dumps(fields["issues"])
        cols = ["job_id", "thread_id", "status", *fields]
        vals = [job_id, thread_id, status, *fields.values()]
        sets = ", ".join(f"{k} = excluded.{k}" for k in cols[1:])
        with self._conn() as c:
            c.execute(
                f"insert into tailor_runs ({', '.join(cols)}) values "
                f"({', '.join(['%s'] * len(cols))}) on conflict (job_id) do update set {sets}, "
                "updated_at = now()",
                vals,
            )

    def save_pdf(self, job_id: str, kind: str, filename: str, data: bytes) -> None:
        with self._conn() as c:
            c.execute(
                """insert into tailor_pdfs (job_id, kind, filename, pdf) values (%s, %s, %s, %s)
                   on conflict (job_id, kind) do update set filename = excluded.filename,
                     pdf = excluded.pdf, created_at = now()""",
                (job_id, kind, filename, data),
            )

    def get_pdf(self, job_id: str, kind: str) -> tuple[str, bytes] | None:
        with self._conn() as c:
            row = c.execute(
                "select filename, pdf from tailor_pdfs where job_id = %s and kind = %s",
                (job_id, kind),
            ).fetchone()
        return (row["filename"], bytes(row["pdf"])) if row else None
