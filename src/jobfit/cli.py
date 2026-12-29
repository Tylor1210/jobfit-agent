"""Command line entry point (`jobfit ...`, installed via pyproject [project.scripts]).

jobfit profile validate      integrity-check profile + constraints (no network)
jobfit db migrate            apply db/migrations/*.sql to DATABASE_URL in order
jobfit profile index         embed profile chunks into pgvector (skips unchanged chunks)
jobfit profile search "q"    query the evidence store, for sanity checks
jobfit mail auth LABEL       one-time Google OAuth for a Gmail account (writes the token to .env)
jobfit mail sync             incremental mail sync + ghosting (daily workflow)
jobfit mail backfill         re-scan the last 90 days (--days N) and print the summary
jobfit mail summary          application counts
"""

from __future__ import annotations

import argparse
import sys

from jobfit.config import ROOT, get_settings
from jobfit.profile.chunks import build_chunks
from jobfit.profile.loader import load_profile
from jobfit.rag.embedder import get_embedder
from jobfit.rag.store import PgVectorStore


def _dsn() -> str:
    dsn = get_settings().database_url
    if not dsn:
        sys.exit("DATABASE_URL is not set. Add it to .env (see the README setup section).")
    return dsn


def _migrate() -> None:
    import psycopg

    files = sorted((ROOT / "db" / "migrations").glob("*.sql"))
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        for f in files:
            # WHY: every migration is idempotent (if not exists), so re-running is safe and we
            # avoid a migrations table until there is a migration that needs ordering guarantees.
            conn.execute(f.read_text(encoding="utf-8"))
            print(f"applied {f.name}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="jobfit")
    sub = ap.add_subparsers(dest="group", required=True)
    prof = sub.add_parser("profile").add_subparsers(dest="cmd", required=True)
    prof.add_parser("validate")
    prof.add_parser("index")
    search = prof.add_parser("search")
    search.add_argument("query")
    search.add_argument("-k", type=int, default=5)
    db = sub.add_parser("db").add_subparsers(dest="cmd", required=True)
    db.add_parser("migrate")
    ing = sub.add_parser("ingest")
    modes = ing.add_mutually_exclusive_group()
    modes.add_argument(
        "--collect-only", action="store_true", help="save postings without AI dependencies"
    )
    modes.add_argument(
        "--process-only", action="store_true", help="filter and score stored jobs without fetching"
    )
    modes.add_argument(
        "--dry-run", action="store_true", help="read-only recheck of open rejected jobs"
    )
    ing.add_argument(
        "--daily",
        action="store_true",
        help="with --collect-only, skip sources collected today (Eastern)",
    )
    ing.add_argument("--source", action="append", help="limit to these sources (repeatable)")
    ing.add_argument("--no-score", action="store_true", help="skip the LLM fit step")
    ing.add_argument("--top", type=int, help="override score_top_n")
    rs = sub.add_parser("rescore")
    rs.add_argument("--limit", type=int, default=100)
    rs.add_argument("--include-closed", action="store_true")
    add = sub.add_parser("add")
    add.add_argument("url", nargs="?")
    add.add_argument("--text", help="file with pasted posting text")
    add.add_argument("--company")
    add.add_argument("--title")
    add.add_argument("--location")
    br = sub.add_parser("browse")
    br.add_argument("url", help="company careers page")
    br.add_argument("--goal", required=True, help='e.g. "find remote junior AI roles"')
    br.add_argument("--company", help="default: taken from the URL")
    br.add_argument("--max-steps", type=int, default=15, help="at most 15")
    br.add_argument("--no-score", action="store_true", help="skip the LLM fit step")
    ev = sub.add_parser("eval")
    ev.add_argument("--mode", choices=["auto", "replay", "record"], default="auto")
    ev.add_argument("--only", action="append", help="run only these case ids (repeatable)")
    ev.add_argument("--no-tailor", action="store_true", help="skip tailor/hallucination checks")
    ev.add_argument("--save", action="store_true", help="also store the run in eval_runs")
    ev.add_argument(
        "--suite",
        choices=["all", "fit", "mail", "browser"],
        default="all",
        help="default: every suite",
    )
    mail = sub.add_parser("mail").add_subparsers(dest="cmd", required=True)
    mauth = mail.add_parser("auth")
    mauth.add_argument("label", help="account label from config/mail.yaml")
    mail.add_parser("sync")
    mb = mail.add_parser("backfill")
    mb.add_argument("--days", type=int, default=None, help="default: lookback_days (90)")
    mail.add_parser("summary")
    srv = sub.add_parser("serve")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)
    srv.add_argument("--reload", action="store_true")
    fit = sub.add_parser("fit")
    fit.add_argument("posting", help="path to a text file with the posting")
    fit.add_argument("--company", required=True)
    fit.add_argument("--title", required=True)
    fit.add_argument("--location")
    fit.add_argument("--tailor", action="store_true")
    args = ap.parse_args(argv)

    if args.group == "db":
        _migrate()
        return
    if args.group == "fit":
        _fit(args)
        return
    if args.group == "ingest":
        if args.daily and (not args.collect_only or args.source):
            ap.error("--daily requires --collect-only without --source")
        if args.source and (args.dry_run or args.process_only):
            ap.error("--source requires collection")
        if (args.dry_run or args.collect_only) and (args.top is not None or args.no_score):
            ap.error("--top and --no-score require processing")
        _ingest(args)
        return
    if args.group == "add":
        _add(args)
        return
    if args.group == "browse":
        _browse(args)
        return
    if args.group == "rescore":
        _rescore(args)
        return
    if args.group == "eval":
        _eval(args)
        return
    if args.group == "mail":
        _mail(args)
        return
    if args.group == "serve":
        import uvicorn

        uvicorn.run(
            "jobfit.api.app:create_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=args.reload,
        )
        return

    profile = load_profile()
    if args.cmd == "validate":
        chunks = build_chunks(profile)
        print(f"ok: {len(profile.evidence_index())} evidence ids, {len(chunks)} chunks")
    elif args.cmd == "index":
        n = PgVectorStore(_dsn(), get_embedder()).upsert(build_chunks(profile))
        print(f"embedded {n} new/changed chunks")
    elif args.cmd == "search":
        for h in PgVectorStore(_dsn(), get_embedder()).search(args.query, k=args.k):
            print(f"{h.score:.3f}  {h.id:<28} {h.text[:90]}")


def _eval(args: argparse.Namespace) -> None:
    import logging

    from jobfit.evals.cases import load_cases
    from jobfit.evals.report import save_to_db, write_reports
    from jobfit.evals.runner import run_eval
    from jobfit.rag.embedder import get_embedder

    logging.basicConfig(level=logging.WARNING)
    passed = True
    if args.suite in ("all", "fit"):
        cases = load_cases(only=set(args.only) if args.only else None)
        results, summary = run_eval(
            cases, get_embedder(), mode=args.mode, tailor=not args.no_tailor
        )
        write_reports(results, summary)
        if args.save and get_settings().database_url:
            save_to_db(get_settings().database_url or "", results, summary)
        print((ROOT / "evals" / "report.md").read_text())
        passed = summary.gate_passed
    if args.suite in ("all", "mail") and not args.only:
        from jobfit.evals.mail import MAIL_EVALS, PRIVATE, run_mail_eval, write_report

        emails, quick, ms = run_mail_eval(args.mode)
        write_report(emails, quick, ms, MAIL_EVALS)
        print((MAIL_EVALS / "report.md").read_text())
        passed = passed and ms.gate_passed
        # Real labeled emails, local only: gitignored folder with its own recording cache.
        if (PRIVATE / "cases.yaml").exists():
            pe, pq, ps = run_mail_eval(args.mode, PRIVATE / "cases.yaml", PRIVATE / "cache")
            write_report(pe, pq, ps, PRIVATE)
            print("private set:", "PASS" if ps.gate_passed else f"FAIL {ps.gate_failures}")
    if args.suite in ("all", "browser") and not args.only:
        from jobfit.evals.browser import run_browser_eval
        from jobfit.evals.browser import write_report as write_browser

        browser_results, ok = run_browser_eval(args.mode)
        print(write_browser(browser_results, ok))
        passed = passed and ok
    if not passed:
        sys.exit(1)


def _rescore(args: argparse.Namespace) -> None:
    import logging

    from jobfit.app import build_deps, build_ingest_store
    from jobfit.ingest.pipeline import run_rescore

    logging.basicConfig(level=logging.WARNING)
    deps = build_deps(render=False)
    rep = run_rescore(deps, build_ingest_store(deps), args.limit, args.include_closed)
    for n in rep.notes:
        print("note:", n)
    for jid, sc, verdict in rep.rescored:
        job = deps.repo.get_job(jid)
        print(f"  {sc:>3} {verdict:<9} {job.company if job else ''} | {job.title if job else jid}")
    print(f"rescored {len(rep.rescored)} · status {rep.status} · spend ${rep.spend_usd:.4f}")
    if rep.status == "capped":
        print("Run `jobfit rescore` again after the quota resets; it picks up where it stopped.")


def _add(args: argparse.Namespace) -> None:
    from pathlib import Path

    from jobfit.app import build_deps
    from jobfit.graphs.fit import run_fit
    from jobfit.ingest.manual import ManualAddError, from_text, from_url

    try:
        if args.text:
            if not (args.company and args.title):
                sys.exit("--text needs --company and --title")
            job = from_text(
                Path(args.text).read_text(encoding="utf-8"),
                args.company,
                args.title,
                url=args.url,
                location=args.location,
            )
        elif args.url:
            job = from_url(args.url)
        else:
            sys.exit("give a URL or --text FILE")
    except ManualAddError as e:
        sys.exit(str(e))
    deps = build_deps(render=False)
    out = run_fit(job, deps)
    if out.get("error"):
        sys.exit(f"saved nothing: {out['error']}")
    f = out["fit"]
    print(
        f"added {job.id}: {job.company} | {job.title}\n{f.fit_score}/100 {f.verdict}: "
        f"{f.verdict_line}\ngaps: {'; '.join(f.top_gaps)}"
    )


def _browse(args: argparse.Namespace) -> None:
    import json
    import logging

    from jobfit.app import build_deps, build_ingest_store
    from jobfit.ingest.config import SourceKeys, load_ingest_config, load_watchlist
    from jobfit.ingest.pipeline import run_ingest, summary
    from jobfit.ingest.sources.browser import BrowserSource
    from jobfit.rag.embedder import get_embedder

    logging.basicConfig(level=logging.WARNING)
    deps = build_deps(render=False)
    src = BrowserSource(
        args.url, args.goal, deps.llm, company=args.company, max_steps=args.max_steps
    )
    # Same pipeline as the daily run: dedupe, prefilter, then score the top candidates.
    rep = run_ingest(
        deps,
        build_ingest_store(deps),
        load_ingest_config(),
        load_watchlist(),
        SourceKeys(),
        get_embedder(),
        score=not args.no_score,
        sources=[src],
    )
    for line in src.log:
        print(line)
    for f in src.flags:
        print("injection flag:", f)
    if src.stop_reason:
        print("stopped:", src.stop_reason)
    print(json.dumps(summary(rep), indent=2))
    for jid, sc, verdict in rep.scored:
        job = deps.repo.get_job(jid)
        print(f"  {sc:>3} {verdict:<9} {job.company if job else ''} | {job.title if job else jid}")
    for n in rep.notes:
        print("note:", n)
    for st in rep.per_source.values():
        for e in st.errors:
            print("error:", e)
    if rep.status == "failed":
        sys.exit(1)


def _ingest(args: argparse.Namespace) -> None:
    import json
    import logging

    from jobfit.app import build_deps, build_ingest_store
    from jobfit.ingest.config import SourceKeys, load_ingest_config, load_watchlist
    from jobfit.ingest.pipeline import run_ingest, summary
    from jobfit.rag.embedder import get_embedder

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.dry_run:
        from jobfit.ingest.prefilter import ProfileMatcher
        from jobfit.ingest.recheck import preview, read_inventory

        inventory = read_inventory(_dsn())
        report = preview(
            inventory,
            load_ingest_config().prefilter,
            ProfileMatcher(load_profile(), get_embedder()),
        )
        print(json.dumps(report, indent=2))
        return
    if args.collect_only:
        from jobfit.ingest.daily import collect

        result = collect(_dsn(), daily=args.daily, only=set(args.source) if args.source else None)
        print(json.dumps(result, indent=2))
        if result["status"] == "partial":
            sys.exit(2)
        return
    if args.process_only:
        _dsn()
    deps = build_deps(render=False)
    rep = run_ingest(
        deps,
        build_ingest_store(deps),
        load_ingest_config(),
        load_watchlist(),
        SourceKeys(),
        get_embedder(),
        only=set(args.source) if args.source else None,
        sources=[] if args.process_only else None,
        score=not args.no_score,
        top_n=args.top,
    )
    print(json.dumps(summary(rep), indent=2))
    for jid, sc, verdict in rep.scored:
        job = deps.repo.get_job(jid)
        print(f"  {sc:>3} {verdict:<9} {job.company if job else ''} | {job.title if job else jid}")
    for n in rep.notes:
        print("note:", n)
    for name, st in rep.per_source.items():
        for e in st.errors:
            print(f"error [{name}] {e}")
    if rep.status == "failed" or (args.process_only and rep.status == "partial"):
        sys.exit(1)


def _fit(args: argparse.Namespace) -> None:
    import hashlib
    import json
    from pathlib import Path

    from jobfit.app import build_checkpointer, build_deps
    from jobfit.graphs.fit import run_fit
    from jobfit.graphs.tailor import resume_tailor, start_tailor
    from jobfit.schemas import JobPosting

    text = Path(args.posting).read_text(encoding="utf-8")
    ext = hashlib.sha256(f"{args.company}|{args.title}".encode()).hexdigest()[:12]
    job = JobPosting(
        id=f"manual:{ext}",
        source="manual",
        external_id=ext,
        company=args.company,
        title=args.title,
        location=args.location,
        description=text,
    )
    deps = build_deps(render=args.tailor)
    out = run_fit(job, deps)
    if out.get("error"):
        sys.exit(f"stopped: {out['error']}")
    f = out["fit"]
    print(f"\n{f.fit_score}/100  {f.verdict}  {f.verdict_line}")
    for a in f.assessments:
        ids = ",".join(e.id for e in a.evidence)
        print(f"  {a.status:<8} ({a.requirement.kind[:3]}) {a.requirement.text[:70]:<70} {ids}")
    print("gaps:", "; ".join(f.top_gaps))
    if f.injection_flags:
        print("INJECTION FLAGS:", *f.injection_flags, sep="\n  ")
    print(f"spend today: ${deps.llm.ledger.spent_today():.4f}")
    if not args.tailor:
        return

    saver, closer = build_checkpointer()
    try:
        res = start_tailor(job.id, deps, saver)
        while res["status"] == "awaiting_review":
            payload = res["__interrupt__"][0].value
            print(json.dumps({k: payload[k] for k in ("resume", "cover_letter")}, indent=2))
            for i in payload["issues"]:
                print(f"ISSUE [{i['doc']}] {i['rule']}: {i['detail']}")
            choice = input("\n[a]pprove, [r]evise with a note, [q]uit: ").strip().lower()
            if choice.startswith("q"):
                print(f"paused. thread: {res['thread_id']}")
                return
            decision = (
                {"action": "approve"}
                if choice.startswith("a")
                else {"action": "revise", "note": input("note: ")}
            )
            res = resume_tailor(job.id, res["thread_id"], decision, deps, saver)
        if res.get("error"):
            sys.exit(f"stopped: {res['error']}")
        print("rendered:", *res.get("pdfs", []), sep="\n  ")
    finally:
        if closer:
            closer.__exit__(None, None, None)


if __name__ == "__main__":
    main()


def _mail(args: argparse.Namespace) -> None:
    import json
    import logging

    if args.cmd == "auth":
        from jobfit.mail.auth import authorize

        name = authorize(args.label)
        print(f"Saved the refresh token to .env as {name}. For the daily run, also run:")
        print(f"  gh secret set {name} --body \"$(grep '^{name}=' .env | cut -d= -f2-)\"")
        return

    from jobfit.app import build_app_store, build_deps

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # GOTCHA: the HTTP client logs every request URL at INFO; Gmail URLs carry message ids.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    deps = build_deps(render=False)
    store = build_app_store(deps)
    if args.cmd == "summary":
        print(json.dumps(store.summary(), indent=2))
        return
    from jobfit.mail.config import MailConfig
    from jobfit.mail.sync import run_mail_sync, summary

    cfg = MailConfig.load()
    days = (args.days or cfg.lookback_days) if args.cmd == "backfill" else None
    rep = run_mail_sync(deps, store, cfg, days=days)
    print(json.dumps(summary(rep), indent=2))
    for label, a in rep.accounts.items():
        if a.error:
            print(f"error [{label}] {a.error}")
    if rep.stopped:
        print(f"Stopped early ({rep.stopped}). Run it again later; it resumes where it stopped.")
    if args.cmd == "backfill":
        s = store.summary()
        print("\nBackfill summary")
        print(f"  applications found: {s['total']}")
        print(f"  matched to postings: {s['matched_postings']}")
        print(f"  new (no posting):    {s['new']}")
        print(f"  flagged for review:  {s['needs_review']}")
        print("  by status: " + ", ".join(f"{k} {v}" for k, v in sorted(s["by_status"].items())))
    if rep.status == "failed":
        sys.exit(1)
