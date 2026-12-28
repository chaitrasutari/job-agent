# Job agent (proof of concept)

Finds jobs on company career pages, scores them against your resume, writes a custom resume and cover letter for each one, checks every line against your confirmed facts, fills in the application form, and sends it once you allow it. The dashboard shows every application, its cost, and anything that needs you.

It searches Jobright, foorilla and about 1,800 company job boards, and keeps only jobs with a sign of visa sponsorship. It fills in Greenhouse, Lever and Ashby forms; other jobs are listed for you to apply to yourself. LinkedIn and Indeed are left out because their terms forbid automated applications.

## Start

You need [Docker](https://docs.docker.com/get-docker/) and access to the [Claude API](https://platform.claude.com).

1. Copy the settings file and put your API key in `.env` as `ANTHROPIC_API_KEY`:
   ```bash
   cp .env.example .env
   ```
2. Start everything:
   ```bash
   docker compose up --build
   ```
3. Open http://localhost:8000 and go to **Settings**. Upload your master resume, add your GitHub and LinkedIn, confirm the facts, save the visa answers, and add your target roles.
4. Press **Start**. The agent begins in dry run: it fills forms but never sends them.

When you are happy with the results in **Queue**, turn on live mode in Settings. Each application still waits for your approval unless you switch that off.

### Where jobs come from

| Source | How it is read |
|---|---|
| Jobright | The job lists it publishes at github.com/jobright-ai. The daily ones cover new graduate and intern roles. Its H1B list was last updated in May 2026, so it is used only to tell which companies have sponsored before |
| foorilla | Its API, with `FOORILLA_API_KEY` in `.env`. Full access needs its PRO+ plan ($96 a month in December 2026). Its terms forbid bots on the website itself. Its data is licensed CC BY-SA 4.0 |
| Company boards | About 1,800 companies on Greenhouse, Lever and Ashby (`agent/boards.txt`), plus any you add |

For each job found, the agent looks for the same job on the company's own Greenhouse, Lever or Ashby board.

Once a week the agent also looks for companies missing from that list. It reads public job lists on GitHub, which is free, then makes up to 5 web searches with the cheapest Claude model. A company is added only if its own board answers and has open jobs.

### Related job titles

Before a job is dropped for its title, the cheapest Claude model checks whether it is the same kind of work as your target roles, so "data engineer" also finds "analytics engineer". Only titles that pass your other filters are read, and each is read once until you change your roles. Of all related titles, only the 10 to 20 that best fit your confirmed facts are kept; Settings lists them. This and the web searches share a daily limit, $0.25 unless you change it, under **Settings, Job filters**.

### Visa sponsorship filter

A job is kept if its post offers sponsorship, or if the company has sponsored before in that country. Posts that say they do not sponsor are dropped before any AI is paid for. Past sponsorship is a good sign, not a promise. You can change this under **Settings, Job filters**.

### Master resume

Everything the agent writes comes from facts you confirm. They come from your resume file, your public GitHub projects, and your LinkedIn profile saved as a PDF (More, then Save to PDF). LinkedIn forbids programs from reading its pages, so the link alone is only added to your resumes and forms.

### Try it free first

This uses built-in practice employers and a simple stand-in for the AI. Nothing leaves your computer. Put these lines in `.env`:

```
LLM_PROVIDER=demo
ALLOW_DEMO_SITE=1
```

```bash
docker compose --profile practice up --build
```

Upload `demo_site/sample_resume.txt`, set the target role to `engineer`, turn off **All companies** and Jobright, and add `demo:practice` as the job board. Links to practice pages only open inside Docker. Use a separate copy of the project for this, so practice records do not mix with real ones.

### Without Docker

Needs Python 3.12 or newer and PostgreSQL with the database from `.env.example`. For Claude, sign in with:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && playwright install chromium && python manage.py migrate
```

Then run these in two terminals:

```bash
python manage.py runserver
```
```bash
python manage.py worker
```

## Put it online

`render.yaml` puts the dashboard on [Render](https://render.com) with HTTPS and a password. It starts with the agent off, on free plans:

1. Put this project in a GitHub repository. The code holds no personal data or keys: those stay in Render and the database, never in the repository.
2. In Render, choose **New, Blueprint**, and pick the repository.
3. Enter a `DASHBOARD_PASSWORD` of at least 12 characters. `ANTHROPIC_API_KEY` can wait, but resumes cannot be read without it.
4. Open the address Render shows and sign in.

A free service sleeps when unused, and a free database is deleted after 30 days unless you upgrade it. The agent needs paid plans; the steps are at the top of `render.yaml`.

On your own server, set `PUBLIC=1`, `ALLOWED_HOSTS` and `DASHBOARD_PASSWORD`, and put it behind a proxy that adds HTTPS and always sets `X-Forwarded-Proto` itself.

## See what it is doing

The **log** page shows every stage from search to submit, marks the one running now and names the job. Beside it, a chat block shows Claude's reasoning summary and answer while they are being written. Below is a log of every step. Open an AI line to see what was sent, what came back, and a short summary of the AI's reasoning. Lines are deleted after 30 days.

**Find jobs now** on the log page runs every step under Find jobs: new companies (once a week), search, read titles, filter, score and queue. It works with the agent off. Preparing and sending applications needs the agent. The jobs it kept are on the funnel page under **kept**.

## Rules built into the code

| Rule | Where |
|---|---|
| Nothing is sent in dry run, and dry run is the default | `pipeline.why_not_send` |
| Submit is recorded before the click and can happen once per job. If the result is unclear, it is never sent again | `pipeline._claim_submit` |
| At most 10 applications a day, 15 days between applications to one company | `pipeline.why_not_send` |
| Visa answers come only from your saved answers for that country. Unclear country or wording goes to Needs you | `answers.resolve` |
| Jobs with no sign of visa sponsorship are skipped, and checked again before sending | `sponsorship.block` |
| Salary, legal, AI policy and demographic questions use a saved answer or go to Needs you | `answers.resolve` |
| Employers, titles, dates and degrees are copied from your facts, not written by AI | `writing.assemble` |
| Every generated line passes a fact check in plain code, with one rewrite | `factcheck.py` |
| CAPTCHAs, logins and "prove you are human" questions go to you | `browser.py`, `answers.py` |
| A job system is stopped after three failures in a row | `pipeline.stopped_sources` |
| AI work stops at your spending limit (default $25 in total) | `llm.ask` |

## Know before you use it

- **The fact check is not perfect.** It catches wrong numbers, skills, names, titles, degrees and claims such as "led". It can miss a true fact used in a misleading way, or a false claim in ordinary words. Read applications before approving them.
- **Your data.** Your resume and job posts are sent to the Claude API. Claude Opus 5.6 requires 30-day data retention there. Everything else stays in your database and `data` folder. If Claude declines a request, it is retried on another Claude model.
- **The dashboard has no login by default** and only opens on your own computer. See **Put it online** before opening it to anyone else.
- **The spending limit is checked before each call**, so the last call can go slightly over.
- **It runs only while the computer is on.** For 24/7 use, run the same Docker setup on a server.
- Some employers forbid AI-written applications. Their AI policy question goes to you unless you save an answer.

## Tests

```bash
pip install -r requirements-dev.txt && python manage.py test --parallel 4
```

The browser tests use the practice employers in `demo_site`, never real ones. The database user needs permission to create databases.
