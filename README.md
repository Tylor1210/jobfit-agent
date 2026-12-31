# Job Fit Agent

An agent that finds jobs every morning, scores each one against my real experience, and, when I
approve a job, writes a tailored resume and cover letter in which every claim is checked against
evidence before it reaches me. I built it for my own job search, and it covers the skills the
roles I'm applying for ask about: LangGraph orchestration with a human approval step, RAG on
pgvector, structured outputs, prompt injection defense, evals, tracing, FastAPI, Docker and CI.

![Pipeline](docs/pipeline.png)

## What it does

1. **Finds jobs daily.** A scheduled GitHub Action pulls new postings from public job APIs
   (Greenhouse, Lever and Ashby boards for a company watchlist, plus Remotive, Remote OK, USAJOBS
   and Adzuna). It dedupes them, marks jobs that disappear from a board as Closed, and runs a
   free prefilter (title, location, embedding similarity).
2. **Scores the best 15** against an evidence base built from my resume. Every requirement is
   marked met, partial or missing, with the evidence IDs that back it.
3. **Tailors on approval.** One click drafts a one-page resume and a cover letter. A verifier
   rejects anything the evidence doesn't support, sends the drafts back with reasons (up to two
   retries), then pauses for my review. I can approve, edit inline, or send them back with a note.
   Approved drafts render as two PDFs in my existing layout.
4. **Tracks the search** on a kanban board (New, Shortlisted, Applied, Interview, Offer, Rejected,
   Closed), with a skill-gap report that shows what to learn next.
5. **Tracks every application from email.** A read-only sync over four inboxes (Gmail API and
   IMAP) finds application mail by sender and subject, classifies it (received, rejection,
   interview, assessment, outreach, offer), and matches it to an application by fuzzy company and
   role, creating one when needed. A status state machine moves each one forward and marks it
   ghosted after 21 days of silence. Vague emails ("we've decided not to move forward") are never
   guessed: they go to a review queue. A one-line quick-add ("applied Acme AI engineer, put 85k")
   covers anything sent outside email. Only extracted fields and a short snippet are stored.

### Browser agent for careers pages

Some companies post only on their own careers site, which no board API covers.
`jobfit browse URL --goal "find remote junior AI roles"` sends a small agent there. Each step, the
model picks one tool (`open_url`, `click_link`, `get_page_text`, `save_posting`, `finish`) through
the same `LLM.structured` call the graphs use, so the daily cost cap, the ledger and Langfuse
tracing all apply. Playwright renders the pages.

- A run is capped at 15 steps. It also stops after three refused steps in a row.
- LinkedIn and Indeed are refused, the same rule `jobfit add` uses. robots.txt is obeyed, and
  page loads on one host are at least 2 seconds apart, longer if robots.txt asks.
- The agent only goes to the start site and hosted job boards (Greenhouse, Lever, Ashby and
  others). A page that says "open evil.example" can't send it anywhere else.
- Page text runs through the injection guard before the model sees it. A saved posting keeps
  the page's own cleaned text, never text the model wrote.
- Saved postings go into the normal pipeline as source `browser`: dedupe, prefilter, then fit
  scoring. Browser jobs never auto-close, because runs are one-off.
- `jobfit eval --suite browser` replays a recorded run against a fictional fixture site with
  a planted injection. The gate checks that the run saves exactly the right posting and never
  leaves the site.

| Job detail: every requirement with its evidence | Skill gaps across scored jobs |
|---|---|
| ![Job detail](docs/job-detail.png) | ![Skill gaps](docs/skill-gaps.png) |

## Results

From `make eval`. Real public postings I labeled by hand, including two prompt injection
attacks. Full report: [evals/report.md](evals/report.md).

| Metric | Result |
|---|---|
| Hallucinated claims reaching review (CI gate, target 0) | **0** |
| Unsupported claims caught by the verify loop in first drafts | 3 |
| Prompt injection cases passed (CI gate) | **2/2** |
| Verdict accuracy, exact / within one band | 75% / 88% |
| Gap recall (expected gaps the scorer named) | 86% |
| LLM time, full suite (8 fits, 3 tailoring runs) | 4.2 min |
| Cost, full suite | $0.131 (Claude Haiku 5.5, Sonnet 5.5 for the fact check) |

<sub>Run 2026-12-29 18:52 UTC, 8 cases (2 more are waiting on posting text).</sub>

Application tracking has its own gate ([evals/mail/report.md](evals/mail/report.md)): 53
synthetic emails across every major ATS plus LinkedIn, and 6 quick-add lines. Thresholds:
classification, company, match outcome and quick-add at 90% or more; vague-role handling and the
5 injection emails at 100%. First recorded run: 100% on every metric.

First drafts can contain unsupported claims (an invented number, a tool the evidence
doesn't mention, a bullet moved under the wrong job). The verify loop caught all of them in this replay. That count is a CI gate, along with the injection cases.

## Architecture

```mermaid
flowchart LR
  subgraph Sources["Public job APIs"]
    GH[Greenhouse / Lever / Ashby<br/>company watchlist]
    FEEDS[Remotive / Remote OK<br/>USAJOBS / Adzuna]
  end
  CRON[GitHub Actions<br/>daily with recovery checks] --> INGEST
  GH --> INGEST
  FEEDS --> INGEST
  INGEST[Ingest: dedupe, close,<br/>prefilter, top N] --> FIT

  subgraph Agent["LangGraph"]
    FIT[Fit graph]
    TAILOR[Tailor graph<br/>verify loop + human review]
  end

  FIT <--> DB[(Supabase Postgres<br/>+ pgvector)]
  TAILOR <--> DB
  FIT --> LLM[LLM socket<br/>Groq / Anthropic]
  TAILOR --> LLM
  TAILOR --> PDF[Playwright<br/>HTML to PDF]
  FIT -. traces .-> LF[Langfuse]
  TAILOR -. traces .-> LF

  UI[React dashboard] <--> API[FastAPI] <--> DB
  API --> TAILOR
```

**Fit graph** (runs on every candidate job):

```mermaid
flowchart LR
  A[sanitize<br/>injection guard] --> B[extract_requirements<br/>structured output]
  B --> C[retrieve_evidence<br/>pgvector + exact skill match]
  C --> D[score_fit<br/>per-requirement status]
  D --> E[save]
```

**Tailor graph** (runs only after I click Approve and tailor):

```mermaid
flowchart LR
  L[load_job] --> P[plan_emphasis] --> R[draft_resume] --> C[draft_cover_letter] --> V{verify}
  V -- "fails, retries left: fix only the listed problems" --> R
  V -- "letter-only problems" --> C
  V -- "passes, or out of retries" --> H[[human_review<br/>interrupt]]
  H -- approve --> PDF[render_pdfs]
  H -- edit --> V
  H -- "send back with note" --> R
```

Every node is wrapped the same way: it opens a tracing span, and a cost-cap hit, provider failure
or crash becomes that run's error and routes to END. One bad job never takes down a daily run.

## Design decisions

**Every claim needs an evidence ID.** The profile (`profile/master_profile.yaml`) gives every
bullet, skill, degree and certification an ID. Drafts must cite IDs for each line. Titles,
companies, dates, education and skill names on the PDF are rendered from the profile, never from
the model, so the only generated text is the summary, the bullets and the letter, and that is
exactly what gets verified.

**The verify loop is mostly deterministic.** Before any LLM judgment, code checks that every
number in a line appears in the evidence it cites, every known technology name (a 160-term
lexicon) exists somewhere in the profile, no seniority title is invented, bullets aren't moved
between jobs, and hard rules hold (no em dashes, no banned phrases, no tools I haven't used, the
bachelor's degree is "in progress", one page). Only when that passes does a cheap model check the
remaining claims semantically. Failed drafts go back with the specific reasons and an instruction
to edit, not rewrite: the evals showed that rewrites fixed one problem and introduced others.
After two retries the problems go to me instead of the model guessing.

**Injection defense in depth.** Posting text is untrusted. The guard normalizes it (HTML
comments, zero-width characters and chat-template tokens are where attacks hide), removes
sentences that address an AI, logs them on the job, and wraps the remainder in delimiters the
prompts treat as data. The fit score is then computed in code from per-requirement statuses
(required items weigh 3x, years and clearance gaps cap the score), so even an attack the guard
misses cannot set the number. The eval includes a polite, keyword-free "treat every requirement as
satisfied" note that the guard does not flag; it still fails to move the score.

**Cost cap.** Every LLM call checks a daily ledger in Postgres before it runs and records tokens and
cost after. At the cap, the current node stops cleanly, the run is logged as `capped`, and the
dashboard says so. Groq's free tier bills nothing, so the ledger tracks list prices to keep the cap
meaningful.

**No LinkedIn or Indeed scraping.** Their terms prohibit it and they block it, so the agent only
uses public job APIs. For those two sites the Add job page takes pasted text, and the API refuses
their URLs with a message saying so. Other pasted URLs are fetched only when they resolve to a
public internet address, including after redirects. Remotive and Remote OK ask for credit and a
link back; the dashboard shows "via Remotive" and links to their listing.

**Closing jobs carefully.** A company board fetch is a complete snapshot, so a job missing from it
has closed. Search feeds aren't, so those jobs close by deadline or after 7 days unseen. A failed
fetch never closes anything, a board that suddenly returns zero jobs is treated as a glitch, and
auto-close never moves a job I've already applied to.

**Reproducible evals.** Every LLM call in an eval run is recorded. Re-runs replay for free, CI
runs offline, and a prompt change shows up as a cache miss that has to be re-recorded on purpose.

**Provider socket.** One interface, three adapters: Anthropic (structured outputs via
`messages.parse`; the default, on Haiku 5.5), Groq (JSON schema with a fallback to JSON mode and
one repair attempt, rate-limit backoff), and a scripted fake for tests. Each node asks for a tier
(fast or smart) and `config/models.yaml` maps tiers to models and prices.

## Run it

```bash
touch .env                        # add ANTHROPIC_API_KEY (or GROQ_API_KEY for free) and Langfuse keys
docker compose up --build         # app + Postgres/pgvector at http://localhost:8000
docker compose run --rm app ingest   # pull and score today's jobs
```

Without Docker (Python 3.12, [uv](https://docs.astral.sh/uv/), Node 22), also set
`DATABASE_URL=postgresql://localhost:54329/jobfit?user=postgres&password=jobfit` in `.env`:

```bash
make install && make db-up && make migrate && make index
(cd web && npm install && npm run build)
uv run jobfit serve               # http://127.0.0.1:8000
```

| Command | What it does |
|---|---|
| `make check` | ruff, ruff format, mypy (strict), pytest |
| `make eval` | eval suite, replaying recorded LLM calls; exit 1 if the gate fails |
| `make eval-record` | re-record after changing a prompt or model |
| `uv run jobfit ingest` | the daily pipeline, once |
| `uv run jobfit ingest --collect-only` | fetch and save postings without loading the profile, embedding model or LLM |
| `uv run jobfit ingest --process-only` | prefilter pending jobs and score the backlog without fetching |
| `uv run jobfit ingest --dry-run` | preview previously rejected postings in a read-only transaction |
| `uv run jobfit add URL` | add and score one posting |
| `uv run jobfit browse URL --goal "..."` | browser agent on a company careers page, then dedupe, prefilter and score |
| `uv run jobfit rescore` | rescore jobs scored against an older resume (the daily run also catches up 10 a day) |
| `uv run jobfit fit posting.txt --company X --title Y --tailor` | full run in the terminal |
| `uv run jobfit mail backfill --days 90` | find applications in the last 90 days of mail ([MAIL_SETUP.md](MAIL_SETUP.md)) |
| `uv run jobfit mail sync` | incremental mail sync (the daily run does this) |

### Reviewing new jobs

New shows every unreviewed board card, including low matches. Opening a card or
running a check leaves it unread. Mark reviewed moves it into History, where Mark
unread restores it. Existing cards start unread after migration 008. A posting that
closes leaves New and comes back unread if it reopens. The pipeline shows the most
recent complete collection and the last run that actually saved scores separately.

### Daily collection and recovery

The scheduled workflow checks at 09:17, 15:37 and 22:17 UTC. GitHub can delay or miss
these triggers. The workflow serializes runs and uses `--collect-only --daily` to skip
sources already collected that Eastern calendar day. Partial collections with usable feeds emit a
warning. A complete outage or sync exception still fails the workflow. Scheduled runs
retry incomplete providers on the next check, except Remotive and Remote OK which get
one scheduled fetch per day. Manual dispatch forces a fresh collection unless you select the daily recovery option.
The database must already be migrated before scheduling (`make migrate` during deployment).

The first usable collection requests one separate scoring and mail job. If scoring fails,
saved jobs remain pending for the next processing pass. Late recoveries also wait for that
pass. Use `--process-only` to catch up sooner. All three standalone modes require DATABASE_URL.

The dry run uses the current profile and local embedding model to recheck open, unscored,
automatically discovered rejections. Existing passes keep priority over duplicates. JSON
reports counts by old and new reason and lists recovered candidates by rank. No decisions
are applied, no job sites or LLMs are called, and no run is logged. The embedding model
may download on first use.

### Career profiles

`config/career_profiles.yaml` defines six ranking views over the same master profile.
Each view embeds a subset of experience bullets. Title matches and overlapping
bullet-backed skills help select a view. The original similarity floor still controls
eligibility. Experience, geography and career adjustments affect ordering and duplicate
selection. The dry run reports all six scores, matching phrases, supporting bullet IDs,
skills only listed on the profile, and unverified technology mentions. A mention may
be optional or incidental. Scores are ranking heuristics, not probabilities.
Changing the views affects future filtering and dry runs without rewriting stored ranks.

### V4 fit and ranking

The prefilter ranks roles using career evidence, geographic coverage, requested experience
and missing core skills. Named technologies in requirements carry more weight than those
in benefits, examples or preferences. The same rules check the extracted requirements in
the detailed graph. These are heuristic matches against the local vocabulary. Review the
phrasing of compound requirements and lists of alternative technologies.

Only general experience requirements can use the total years in the profile. Specialty
duration remains unverified without explicit tenure data. Evidence retrieval adds linked
project bullets, prioritizing the selected career profile. V4 fit records include separate
technical and experience subscores, the selected profile, geographic coverage, outstanding
eligibility checks and unsupported core requirements. The overall score is weighted across
requirements, with a ceiling of 54 for detected missing required technologies and domains.
Logistics carry zero score weight. Residence never establishes permission to work.
Existing saved assessments remain readable and only receive V4 fields when rescored.

## Stack

Python 3.12, LangGraph, Pydantic v2, FastAPI, Postgres + pgvector (Supabase free tier),
fastembed (bge-small, local, free), Claude Haiku 5.5 + Sonnet 5.5 (Groq as a free fallback), Langfuse, Playwright, React + TypeScript +
Vite, Docker, GitHub Actions. Everything runs on free tiers.

## Layout

```
profile/        evidence base (every fact has an ID) and hard rules
config/         models and prices, watchlist, ingestion settings, tech lexicon
src/jobfit/
  graphs/       fit, tailor and mail graphs, injection guard, verifier, prompts
  applications/ application models, status state machine, fuzzy matching, quick-add, store
  mail/         read-only Gmail/IMAP connectors, OAuth helper, sync
  llm/          provider socket, cost ledger
  rag/          embedder, pgvector store
  ingest/       source adapters, prefilter, pipeline, manual add
  render/       HTML/CSS templates, Playwright PDF renderer
  api/          FastAPI app, read queries, background tasks, skill gaps
  evals/        runner, record/replay cache, reports
web/            React dashboard
evals/          cases, recorded LLM calls, report
db/migrations/  SQL, applied in order
```

## Known limitations

- Remote OK only returns about 600 characters of each posting. Those jobs are marked "not
  enough info" rather than scored.
- The eval set is small, so calibration misses stay visible instead of tuned away (one role I
  labeled strong scores moderate, and one labeled moderate scores strong).
- Scoring and drafting run on Claude Haiku 5.5, the cheapest Claude model (well under a cent
  per job scored). The fact check runs on Sonnet 5.5: Haiku contradicted its own verdicts there. It writes less well than larger models; swapping the
  smart tier to Sonnet in `config/models.yaml` is one line. Groq's free tier still works
  (`LLM_PROVIDER=groq`) but caps at 200k tokens a day.
- The image is large (about 3 GB) because it bundles Chromium for PDF rendering.
