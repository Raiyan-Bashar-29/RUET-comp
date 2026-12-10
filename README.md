# Night Watch — Byte City AI Hackathon, Mission 01

Real-time fraud rule engine for the fictional Byte City Bank.
`GET /health` and `POST /decide` (one event in, one exact decision out).

## Run

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt        # Windows (use .venv/bin/pip elsewhere)
set ANTHROPIC_API_KEY=...                            # needed to translate rule texts
.venv\Scripts\uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Run exactly **one** worker process: all night state lives in memory.
Production (Railway): `python -m app.serve` (reads `$PORT`), configured in `railway.json`
with one replica and `/health` as the health check.

Environment (a local `.env` file is also read; it is gitignored):
- `GEMINI_API_KEY` – rule translation with Gemini (used when set). `NW_GEMINI_MODELS` lists the
  models tried in order when one is rate-limited (default `gemini-2.5-flash,gemini-2.5-flash-lite,gemini-2.0-flash`).
- `ANTHROPIC_API_KEY` – alternative provider (Claude, `NW_MODEL`, default `claude-opus-5-5`); `NW_PROVIDER=claude` forces it.
- `NW_COMPILE_BUDGET_S` (default `6.5`), `NW_RULE_FIXTURES` (tests only).

Without any key every ruleset answers 422 and only the default decision applies.

## Tests (through the real HTTP API)

```
.venv\Scripts\python tests\make_fixtures.py     # hand-compiled rule texts for offline tests
.venv\Scripts\python tests\replay_night0.py     # Night 0, out-of-order wave sent 4 before 3
.venv\Scripts\python tests\api_cases.py         # duplicates, gaps, holds, quota, rule changes, isolation
.venv\Scripts\python tests\parser_cases.py      # no-LLM parser against expected trees
.venv\Scripts\python tests\live_compile.py      # real compiler path (LLM, else parser) + Night 0 without fixtures
```

## Design

- `app/validate.py` – request validation and the exact 400 error codes.
- `app/night.py` – one night: sequencer (seq ordering, duplicate replay, 1.5 s gap timeout,
  409 STALE_SEQ / PAYLOAD_MISMATCH), bank state (available balance, holds, freezes, hourly hold
  capacity, confirmed-fraud payees) and the §10.2 decision pipeline.
- `app/rules.py` – features and built-in facts computed from the night's history; strict
  condition evaluation (§1.4 missing/type rules).
- `app/compiler.py` – turns each English rule into a condition tree with an LLM (Claude),
  validates the output (known keywords, numbers present in the text), reads the outcome words
  deterministically, caches by text, and answers 422 if translation fails within the budget.
- `app/parser.py` – no-LLM fallback translator built on the desk's fixed conventions (digits,
  quoted text, fixed comparator and grouping words, features named by their meaning). Used when
  the LLM is missing, rejected (401/403, then skipped for the night) or slower than
  `NW_LLM_BUDGET_S` (default 5 s). Parts it cannot link read as missing facts.
- `app/keywords.py` – the keyword table as data.

Assumption (not stated in the problem documents): when several rules match, the most severe
decision wins (DECLINE > HOLD > APPROVE) and `reason_codes` lists the matched rules' reasons in
evaluation order without duplicates. Duplicate detection ignores `received_at`.

## AI tools used

- Claude Code (Anthropic, Claude Opus 5.5): code generation, test writing, analysis.
- Google Gemini API (`gemini-2.5-flash`, free tier): runtime translation of the English rule texts.
- Claude API (`claude-opus-5-5`): optional alternative translation provider.

## Credits

FastAPI, Uvicorn, httpx, Anthropic Python SDK, Google Gemini API.
