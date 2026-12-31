# Job Fit Agent

Daily job ingestion, RAG fit scoring against Tylor's real experience, and verified resume/cover
letter tailoring behind a human approval step. Portfolio project and real job-search tool.

## Stack
Python 3.12 (uv), FastAPI, LangGraph, Pydantic v2, Postgres + pgvector (Supabase free tier in
prod, `docker compose` locally), fastembed (bge-small, 384-dim), Langfuse, Playwright PDFs,
Vite + React + TS frontend. Everything must stay on free tiers.

## Commands
- `make install` / `make check` (ruff, ruff format --check, mypy strict, pytest)
- `make db-up && make migrate && make index` local pgvector at localhost:54329
  (`DATABASE_URL=postgresql://localhost:54329/jobfit?user=postgres&password=jobfit`)
- `uv run jobfit profile validate|index|search "query"`
- `uv run jobfit ingest [--source greenhouse] [--no-score] [--top N]` daily pipeline
- `uv run jobfit add URL` or `add --text FILE --company X --title Y` manual posting + score
- `uv run jobfit rescore [--limit N]` rescore jobs scored against an older profile (fits carry a
  `profile_version` hash of master_profile.yaml). The daily run also catches up `rescore_per_run`.
- `uv run jobfit browse URL --goal "..." [--company X] [--max-steps N<=15] [--no-score]` careers-page
  browser agent (`ingest/sources/browser.py`), source `browser`, then the normal pipeline.
- `make eval` (replay recorded LLM calls, call the API only on a miss) / `make eval-record` (re-record
  after prompt or model changes, needs a key) / `make eval-replay` (CI, no key). Gate: exit 1 on
  any hallucinated claim in final drafts, failed injection case, or errored case.
- `uv run jobfit fit posting.txt --company X --title Y [--tailor]` live run (uses .env keys)
- Docker: `make up` / `make down` (app + local pgvector, http://localhost:8000; .env keys, but the
  app uses the compose db unless COMPOSE_DATABASE_URL is set). `docker compose run --rm app ingest`.
- Deploy (jobcheck.tycodes.app): `make deploy-secrets`, `make deploy` (Cloud Run), `make deploy-worker`
  (Cloudflare Worker). Runbook: DEPLOY.md.
- Dashboard: `make web`, then `uv run jobfit serve` (http://127.0.0.1:8000).
  UI dev with hot reload: `jobfit serve` + `cd web && npm run dev` (Vite on :5173 proxies /api).
- Mail: `uv run jobfit mail auth LABEL` (Gmail OAuth, writes token to .env), `mail backfill
  [--days 90]`, `mail sync` (daily workflow step), `mail summary`. Setup: MAIL_SETUP.md.
- `uv run jobfit eval --suite fit|mail|browser|all` (default all). Browser cases:
  `evals/browser/cases.yaml` + fictional sites in `evals/browser/sites/`. Mail cases: `evals/mail/cases.yaml`.
- `uv run playwright install chromium` once, for PDF rendering and `-m render` tests
- On this Mac use `/opt/homebrew/bin/uv` (the one in ~/.local/bin is x86_64 and won't run).

## Layout
- `profile/master_profile.yaml` evidence base, every fact has an ID. Source: `reference/Tylor-C-Resume1110.pdf`.
- `profile/constraints.yaml` hard rules, enforced by `jobfit.profile.constraints.check_text`.
- `reference/layout/` PDF layout references only. `reference/voice/` tone examples only. Neither is evidence.
- `src/jobfit/rag/` embedder + vector store (pgvector and in-memory, same interface).
- `db/migrations/` idempotent SQL, applied in filename order by `jobfit db migrate`.
- `src/jobfit/llm/` provider socket (anthropic, groq, fake) + cost ledger. Tiers per node in `config/models.yaml`.
- `src/jobfit/graphs/` fit + tailor LangGraph graphs, `sanitize.py` (injection guard), `verify.py` (claim checks).
- `src/jobfit/render/` Jinja HTML/CSS + Playwright PDFs. Layout measured from `reference/layout/`.
- `config/tech_lexicon.yaml` tech names the verifier rejects unless they appear in the profile.
- `config/watchlist.yaml` company boards; `config/ingest.yaml` sources, prefilter, top N.
- `src/jobfit/ingest/` source adapters, prefilter, pipeline, manual add, public-URL fetch guard. `store/ingest_store.py` closing rules.
- `.github/workflows/daily-ingest.yml` 11:00 UTC cron; secrets listed in its header.
- `.github/workflows/ci.yml` lint, mypy, pytest (pgvector service + Chromium), eval gate (replay only,
  no API calls), web build,
  Docker build. `Dockerfile` + `docker/entrypoint.sh` (serve | ingest | eval | any jobfit command).
- `src/jobfit/api/` FastAPI (`app.py` routes, `queries.py` read SQL, `tasks.py` background
  scoring/tailoring, `gaps.py`). `web/` Vite + React + TS dashboard; FastAPI serves `web/dist`.
- `evals/cases/cases.yaml` + `<id>.txt` postings; `evals/cache/` recorded LLM calls (commit it);
  `evals/report.md` + `history.jsonl` committed, `report.json` gitignored. Code in `src/jobfit/evals/`.

- `src/jobfit/applications/` application models, status machine, matching, quick-add, store;
  `src/jobfit/mail/` connectors + sync; `graphs/mail.py` classify -> match -> apply.
  `config/mail.yaml` account labels + env var names; `api/applications.py` routes.

## Hard rules
- Never add a fact to the profile that isn't true. Generated text cites evidence IDs or it's rejected.
- No Terraform/Ansible/Puppet/Kubernetes/Jenkins/Chef. A tool goes in the profile only once Tylor
  has really used it (`pending_tools` in constraints.yaml holds ones waiting on that).
- BAS in IT is "In progress". No bachelor's degree claims.
- No em dashes in generated text. No banned phrases (constraints.yaml).
- No LinkedIn/Indeed scraping. Only public job-board APIs. `ingest/manual.py` refuses those hosts.
- Manual URL add (`from_url`) only fetches public http(s) destinations, including on every redirect hop.
- Remotive / Remote OK terms: keep their job URL as the link and credit them as the source.
- A failed fetch never closes jobs. Auto-close only moves New/Shortlisted cards to Closed.
- `declined` stage = Tylor turned it down (`rejected` = the company did). Declined jobs are never scored
  or reopened, and later reposts (same company + title) are declined too. Restoring undoes both.
  "Too senior" (`ingest/ranking.py:too_senior`) is a title label and sort order, not a score change.
- Model names and secrets come from `jobfit.config.Settings`, never hardcoded.
- Unit tests and CI run offline: use `HashEmbedder` / `InMemoryStore` / `FakeProvider`, mark DB tests
  `@pytest.mark.db` and Chromium tests `@pytest.mark.render`.
- Fit score is computed in code (`graphs/fit.py:compute_score`), never taken from the model.
- Titles, companies, dates, education, skill names on the PDF come from the profile, not the LLM.
- LLM chain: Groq free tier first, then Claude (Haiku 5.5; Sonnet 5.5 for `verify_claims`, tier
  `check`) when Groq's daily quota runs out (Groq benched 1h) or a call fails. `LLM_PROVIDER` pins
  one provider. Evals always use `eval_provider` (anthropic) so recordings stay valid.
- Any prompt, profile, model or retrieval change invalidates the eval cache: `rm -rf evals/cache &&
  make eval-record` (~$0.05 on Haiku), then commit `evals/cache/`. CI only replays.
- UI: dark default + light toggle, teal is the only accent, no gradients/pills/emoji, lucide icons,
  fonts bundled via @fontsource (no CDN). Keep `web/src/types.ts` in sync with schemas.py by hand.
- Playwright sync API is per-thread: use `render.pdf.default_renderer()` (thread-local), never share one.
- Production auth = Cloudflare Access; the app verifies the Access JWT (`api/access.py`) because the
  raw *.run.app URL bypasses Cloudflare. REQUIRE_ACCESS=1 on Cloud Run fails closed. PDFs live in
  Postgres (`tailor_pdfs`), never only on disk (Cloud Run's disk is wiped on restart).
- Mail is read-only (gmail.readonly; IMAP EXAMINE + BODY.PEEK). Never store email bodies: events
  keep extracted fields + a <=200 char snippet; LLM/span inputs for mail use `private=True`.
- Public repo: no addresses/tokens in config, no real emails in evals (`evals/mail/private/` is
  gitignored with its own cache), mail sync logs counts per account label only.
- Never guess a role: ambiguous company-only emails go to the review queue.
