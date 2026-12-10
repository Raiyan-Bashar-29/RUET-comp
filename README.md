# Night Watch — Byte City AI Hackathon, Mission 01

Real-time fraud rule engine for the fictional Byte City Bank (RUET CSE Fest 2K27, online
preliminary, 10 December 2026). One HTTP service.

**Live service:** https://ruet-comp-production.up.railway.app (health check:
[`/health`](https://ruet-comp-production.up.railway.app/health)). It is an API only: the base URL
itself answers `404 {"detail":"Not Found"}`, which is expected.

| Method | Path      | What it does |
|--------|-----------|--------------|
| GET    | `/health` | `{"status":"ok"}` with HTTP 200 |
| POST   | `/decide` | one event in, the one exact JSON response out (within 8 s) |

Every `session_id` is one isolated simulated night. For each event the service puts it back in
seq order, keeps the night's bank state (balances, holds, freezes, hourly hold capacity,
confirmed-fraud payees, full history), turns the risk desk's English rules into exact conditions,
evaluates them and answers synchronously.

## Setup and run

Requires Python 3.11+.

macOS / Linux:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.serve                 # listens on $PORT (default 8000)
```

Windows:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m app.serve             # listens on $PORT (default 8000)
```

Check it: `curl http://localhost:8000/health` returns `{"status":"ok"}`.

`python -m app.serve` starts **one** Uvicorn worker. Never run more than one worker or replica:
all night state lives in memory in that one process.

Configuration (environment variables; a local `.env` file is also read and is gitignored):

| Variable | Default | Meaning |
|----------|---------|---------|
| `PORT` | `8000` | Port to listen on (set by the host). |
| `GEMINI_API_KEY` | – | Optional. Translate rule texts with Google Gemini first. |
| `NW_GEMINI_MODELS` | `gemini-2.5-flash,gemini-2.5-flash-lite,gemini-2.0-flash` | Gemini models tried in order when one is rate-limited. |
| `ANTHROPIC_API_KEY` | – | Optional. Use Claude instead (`NW_PROVIDER=claude` forces it; `NW_MODEL`, default `claude-opus-5-5`). |
| `NW_LLM_BUDGET_S` | `5.0` | Time the LLM gets per rule before the built-in parser takes over. |
| `NW_COMPILE_BUDGET_S` | `6.5` | Hard limit for compiling a whole ruleset (the request limit is 8 s). |
| `NW_NO_LLM` | – | `1` = never call an LLM; use only the built-in parser. |
| `NW_RULE_FIXTURES` | – | Tests only: pre-compiled rule texts. |

No key is required. Without one (or if the key is rejected) every rule is translated by the
built-in parser (`app/parser.py`).

## Deployment

The service runs on Railway at https://ruet-comp-production.up.railway.app, configured by
`railway.json`: start command `python -m app.serve`, one replica, health check on `/health`,
automatic restart. Railway builds from this repository (Python version from `.python-version`)
and provides the public HTTPS URL. To deploy: New Project → Deploy from GitHub repo → this
repository, then Settings → Networking → Generate Domain (target port `8080`, the `$PORT`
Railway sets). Keep replicas at 1.

Contest constraints that apply to the deployment:

- Before 10 Dec 2026, 10:00 PM BST, submit through the submission form: the public HTTPS base
  URL (no localhost or expiring tunnels; `GET /health` must return 200), this repository's link,
  the commit hash of the deployed version (Rulebook §3.1), and the explanation video (Problem
  Statement §13). No redeploys or commits after that: turn off Railway's automatic deploys from
  GitHub once submitted.
- Keep the service online **and unchanged until 14 Dec 2026, 10:00 PM BST**, when finalists are
  announced (Rulebook §3.1; the Problem Statement's 48-hour evaluation window ends earlier, on
  12 Dec). A service that is down during evaluation scores zero on the remaining tests; changing
  the deployment after the deadline sets the score to zero.
- The solution is not shared with other teams during the live round (Rulebook §6.2). After the
  deadline the repository is made public, or shared with the organisers, for evaluation
  (Rulebook §4.1, Problem Statement §13).
- The organisers may review the code for originality and call the team for a short online
  walkthrough; every member must be able to explain it (Rulebook §3.1, §4.1).

## Originality

This repository was created after the problem was released at 6:00 PM BST on 10 December 2026.
All code was written during the build window (first commit 6:46 PM BST). No code was written
before the event (Rulebook §4.1).

## How it works

| File | Role |
|------|------|
| `app/main.py` | FastAPI routes; JSON parsing (`MALFORMED_JSON`); one `Night` per `session_id`. |
| `app/validate.py` | Request validation and the exact 400 codes (`MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`). Invalid events change nothing and do not take their seq's turn. |
| `app/night.py` | One night. **Sequencer:** processes events strictly in seq order; early arrivals wait; a missing seq is given up after `gap_timeout_ms` (a late copy then gets `409 STALE_SEQ`); a duplicate gets its stored first response, even after a rules change; the same seq with a different payload gets `409 PAYLOAD_MISMATCH`. **Bank pipeline** (Problem Statement §10.2): money in → frozen → funds → rules → hold capacity → freeze → apply and store. **Analyst verdicts** release or capture open holds and mark payees of FRAUD transfers as confirmed fraudsters. |
| `app/rules.py` | Built-in facts and features computed from the night's history (windows `[t−W, t]`, keys, filters, "current event counts" flags, 0-or-missing when empty); strict condition evaluation (missing/null/wrong type is false for every operator except `is_missing`). |
| `app/keywords.py` | The Rule Language keyword table as data. |
| `app/compiler.py` | Turns a ruleset's English into compiled rules. Each rule text: cache → LLM (if a key is set and it answers within `NW_LLM_BUDGET_S`) → built-in parser. The LLM's output is checked (known keywords, every number present in the text), and the outcome (decision, reason, freeze, stop) is always read from the desk's fixed outcome words, not from the model. A rejected key (401/403) switches the LLM off for the rest of the process. |
| `app/parser.py` | Deterministic translator built on the desk's conventions (Rule Language §1.7): numbers in digits, open values in double quotes, fixed comparator words, explicit grouping words ("both … and", "either … or", "all of these", "N things", "it is not the case that"), features named by their meaning. A part it cannot link to a keyword becomes an unknown fact, which reads as missing (Rule Language §1.6, item 5). |
| `app/serve.py` | Production entry point (one worker on `$PORT`). |

Decisions where the problem documents are silent (assumptions):

- **Several matching rules:** the most severe decision wins (DECLINE > HOLD > APPROVE);
  `reason_codes` lists the matched rules' reasons in evaluation order without duplicates (`NONE`
  is dropped when a real reason is present). This is one function (`rules.combine`).
- **Duplicate detection** compares only the fields the Problem Statement lists for the event's
  type. `received_at` (stamped per delivery, used by no step) and unlisted fields (§7.2: "ignore
  them") are left out; an absent `memo` equals a `null` one.
- **Gap timer** starts when an event arrives while an earlier seq is missing.
- **A rule that cannot be fully linked** is still accepted: the unlinked part reads as a missing
  fact, instead of failing the whole ruleset with 422.

## Tests

`replay_night0.py`, `api_cases.py` and `live_compile.py` start a real server process and talk to
it over HTTP; `race_unit.py` and `parser_cases.py` test the sequencer and the parser directly.

Commands for macOS / Linux (on Windows use `.venv\Scripts\python tests\<name>.py`):

```
.venv/bin/python tests/make_fixtures.py   # hand-compiled rule texts used by the HTTP tests
.venv/bin/python tests/replay_night0.py   # Night 0 (P-03), out-of-order wave: seq 4 sent before 3
.venv/bin/python tests/api_cases.py       # duplicates, pending duplicates, invalid-then-corrected seq,
                                          # gap timeout + STALE_SEQ, holds + LEGIT twice, hold quota,
                                          # mid-night rules update, window boundary, two nights at once,
                                          # payee fraud flag, unlisted fields on re-delivery, bad JSON
.venv/bin/python tests/race_unit.py       # gap timer firing during a slow ruleset compile
.venv/bin/python tests/parser_cases.py    # built-in parser against expected condition trees
.venv/bin/python tests/live_compile.py    # real translation path (LLM if a key works, else parser),
                                          # then Night 0 with no fixtures
```

Set `NW_BASE_URL` (for example `https://ruet-comp-production.up.railway.app`) to run the HTTP
tests against a deployed service instead of a local process. The deployed service was tested this
way on 10 Dec 2026: Night 0 8/8, API cases 51/51, plus a spec-driven run of about 800 requests
(rush of 30 concurrent events on one account, 8 nights at once, duplicate storms, reversed
out-of-order waves, the full validation-code matrix, freeze / hold capacity / verdicts, and a
20-rule night over the keyword table). All checks passed; median response 0.06 s.

## Repository layout

```
app/        the service
tests/      tests and fixtures
context/    the organisers' Mission 01 materials, for reference:
  problem_set/  Night_Watch_Problem_Statement.pdf, Night_Watch_Rule_Language.pdf,
                Night_Watch_Night_0.json (the practice night the tests replay)
  screenshots/  page screenshots of both PDFs (used to cross-check the PDF text)
  Byte-City-Rulebook.pdf
  notes/gpt-team-brief.txt   team brief written with ChatGPT during analysis
```

## Tech stack

Python 3.11, FastAPI on Uvicorn (single process, asyncio), in-memory state, httpx for the
Gemini REST API, the Anthropic Python SDK for the optional Claude path. Hosted on Railway.

## AI tools used

- **Claude Code** (Anthropic, model Claude Opus 5.5): problem analysis, architecture, all code,
  tests and this README, under the team's direction and review; also deployment guidance and
  testing of the deployed service.
- **ChatGPT** (OpenAI): problem analysis (the team brief in `context/notes/`) and a review of the
  architecture diagrams, whose corrections were adopted.
- **Runtime models (optional):** Google Gemini API (`gemini-2.5-flash` and fallbacks) or the Claude
  API (`claude-opus-5-5`) translate rule texts when a key is configured; otherwise the built-in
  parser does.

## Credits

All open-source software and services used are credited here (Rulebook §4.1).

- [Python](https://www.python.org/) 3.11 – language and runtime.
- [FastAPI](https://fastapi.tiangolo.com/), with [Starlette](https://www.starlette.io/) and
  [Pydantic](https://docs.pydantic.dev/) – web framework.
- [Uvicorn](https://www.uvicorn.org/) (`standard` extras: uvloop, httptools, websockets,
  watchfiles, python-dotenv) – ASGI server.
- [AnyIO](https://anyio.readthedocs.io/) – async runtime used by Starlette and httpx.
- [httpx](https://www.python-httpx.org/) – HTTP client (Gemini API, tests).
- [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) – optional Claude API client.
- [Google Gemini API](https://ai.google.dev/) – optional rule translation model.
- [pypdf](https://pypdf.readthedocs.io/) – used only to read the problem PDFs during analysis (not a runtime dependency).
- [Railway](https://railway.com/) – hosting.
- Problem, rule language, keyword table and Night 0 data: Byte City AI Hackathon organisers,
  Department of CSE, RUET.
