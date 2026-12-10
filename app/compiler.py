"""Turns the desk's spoken English rules into compiled rules (Rule Language §1).

The condition is translated by an LLM (Gemini when GEMINI_API_KEY is set, else Claude)
with the full keyword table in its prompt.
The outcome (decision / reason / freeze / stop) uses fixed words (§1.7), so it is read
deterministically and overrides the LLM. The LLM output is validated; one retry on failure.
Compiled texts are cached. Test fixtures can pre-seed the cache (NW_RULE_FIXTURES).
"""
import asyncio
import json
import os
import re

from .keywords import KNOWN_FACTS
from .rules import cond_facts


def _load_dotenv():
    """Load KEY=VALUE lines from a local .env (gitignored) without overriding real env vars."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

GEMINI_KEY = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
GEMINI_MODEL = os.environ.get("NW_GEMINI_MODEL", "gemini-2.5-flash")
PROVIDER = os.environ.get("NW_PROVIDER") or ("gemini" if GEMINI_KEY else "claude")
MODEL = os.environ.get("NW_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
COMPILE_BUDGET_S = float(os.environ.get("NW_COMPILE_BUDGET_S", "6.5"))

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
REASONS = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
    "no fraud reason": "NONE",
}


class CompileError(Exception):
    pass


_cache = {}


def _load_fixtures():
    path = os.environ.get("NW_RULE_FIXTURES")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for text, compiled in json.load(f).items():
                _cache[text] = compiled


_load_fixtures()


SYSTEM_PROMPT = r"""You translate one spoken bank fraud rule into an exact JSON rule. Output ONLY a JSON object, no prose:
{"when": <condition>, "then": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}, "stop": true|false}
condition = {"fact": <keyword>, "op": <op>, "value": <value>} | {"all": [condition,...]} | {"any": [condition,...]} | {"not": condition}
reason = ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE

OPERATORS: eq, neq (value same JSON type), gt, gte, lt, lte (integer), in, not_in (array), contains_any (array of strings, case-insensitive substring), is_missing (value null).
Wording: "X or more"/"at least X" = gte; "X or less"/"no more than X" = lte; "more than X" = gt; "less than X" = lt; "is not equal to"/"is something other than" = neq; "it is not the case that ..." = not over that whole group; "is missing or null" = is_missing; "is one of" = in; "is none of" = not_in; "contains any of these, ignoring case" = contains_any.
Values: numbers exactly as said (integers). Quoted text exactly as quoted (keep case/spaces/Bangla). Booleans true/false. If the rule names the type ("the number 1", "the string \"7000\""), use exactly that JSON type even if it differs from the fact's type. Plain-word enum values map to the exact code: rails NPSB, BEFTN, RTGS, INTERNAL; segments STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL; age bands "18-25","26-35","36-45","46-59","60+"; entry modes ONLINE, POS; verdicts FRAUD, LEGIT; event types LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.
An empty list/group is said explicitly ("one of an empty list of values" -> "in": []; "all of an empty list of conditions" -> {"all": []}; "any one of an empty list" -> {"any": []}).
"it's a transfer ..." means event.type eq "TRANSFER" ONLY IF the rule states the type as a separate condition; "a transfer to a payee they have never paid before" is just counterparty.is_new eq true.
Translate every part said, add nothing. Grouping words ("both...and", "either...or", "all of these", "any one of these", "three things") define all/any nesting exactly.
If the rule mentions something not defined below (e.g. a risk score, or a count over a window not listed), use the fact "UNKNOWN:<short description>" (it reads as missing). Never substitute a nearby keyword.

KEYWORDS (use these exact names):
Event fields (current event): event.type, event.amount, event.account_id, event.customer.id, event.customer.segment, event.customer.age_band, event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo (where this event was made), event.device_id, event.rail, event.memo (free text on transfer/cash-out), event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode, event.biller_category, event.source (who paid the salary), event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict.
Built-in facts:
 account.balance = what the customer could still spend from the account just before this event.
 txn.hour = hour on a Dhaka clock when the event happened, 0-23.
 txn.geo_is_home = whether the event's place is exactly the customer's usual city/district.
 txn.amount_pct_of_monthly_avg = floor(amount*100/max(1, average monthly outgoing)).
 counterparty.is_new = transfer to a payee this customer has never paid before.
 counterparty.first_seen_days = how many days ago (Dhaka calendar) the customer first paid this payee.
 counterparty.confirmed_fraud = analysts have confirmed this payee as a fraudster.
 counterparty.mins_since_beneficiary_add = full minutes since this customer last added this payee as a beneficiary.
Features ("earlier" = earlier events tonight; window "in the N minutes before this event", both ends included; "outgoing payments" = transfers, MFS cash-outs, card payments or bill payments; "current event does not count" unless stated):
 f.agents_90m = number of different MFS agents among MFS cash-outs of the same account in 90 min, current event ALSO counts.
 f.bills_20m = number of earlier bill payments of the same account in 20 min.
 f.card_30m = number of earlier card payments of the same card in 30 min.
 f.card_cnt_5m = ... same card in 5 min.  f.card_count_10m = ... same card in 10 min.  f.card_txn_15m = ... same card in 15 min.
 f.card_max_120m = largest amount among card payments of the same card in 120 min, current event ALSO counts.
 f.card_max_30m = largest amount among earlier card payments of the same card in 30 min (current not counted).
 f.cash_count_60m = number of earlier MFS cash-outs of the same CUSTOMER in 60 min.
 f.cash_max_45m = largest amount among earlier MFS cash-outs of the same account in 45 min.
 f.cashouts_10m = number of earlier MFS cash-outs of the same ACCOUNT in 10 min.
 f.cp_senders_30m = number of different sending accounts among transfers to the same payee account in 30 min, current event ALSO counts.
 f.cust_amt_60m = sum of amounts over earlier transfers or logins of the same customer in 60 min.
 f.dev_big_60m = number of earlier transfers or MFS cash-outs from the same device with amount at least 10000 in 60 min.
 f.dev_fail_30m = number of earlier failed logins on the same device in 30 min.
 f.dev_people_60m = number of different customers among earlier logins or transfers on the same device in 60 min.
 f.devices_60m = number of different devices among earlier logins of the same customer in 60 min.
 f.failed_25m = number of earlier failed logins of the same customer in 25 min.
 f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m = number of earlier failed logins of the same customer in N min (only N = 20, 30, 45, 60).
 f.last_memo = memo of the latest earlier transfer of the same account.
 f.last_out_memo = memo of the latest earlier transfer or MFS cash-out of the same account.
 f.last_reset_method = method of the latest earlier password reset of the same customer.
 f.mins_since_device_change = whole minutes since the customer's latest earlier device change.
 f.mins_since_fail = whole minutes since the customer's latest earlier failed login.
 f.mins_since_login = whole minutes since the customer's latest earlier successful login.
 f.mins_since_out = whole minutes since the latest earlier outgoing payment of the same account.
 f.mins_since_reset = whole minutes since the customer's latest earlier password reset.
 f.mins_since_sim_swap = whole minutes since the customer's latest earlier SIM swap.
 f.new_device = the new device of the customer's latest earlier device change.
 f.out_cnt_60m = number of earlier outgoing payments of the same account in 60 min.
 f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m = number of earlier outgoing payments of the same account in N min (only these N).
 f.out_new_sum_90m = sum of amounts over earlier transfers of the same account to payees never paid before (first-seen missing/null) in 90 min.
 f.out_sum_30m_inc = sum of amounts over outgoing payments of the same account in 30 min, current event ALSO counts.
 f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m = sum of amounts over earlier outgoing payments of the same account in N min (only these N).
 f.payers_60m = number of different sending accounts among earlier transfers to the same payee account in 60 min (current NOT counted).
 f.senders_15m = number of different sending accounts among transfers to the same payee account in 15 min, current event ALSO counts.
 f.senders_to_cp_60m = number of different sending accounts among transfers to the same payee account in 60 min, current event ALSO counts.
 f.small_card_10m = number of earlier card payments of the same card with amount at most 100 in 10 min.
 f.tr_max_60m = largest amount among earlier transfers of the same account in 60 min.

OUTCOME words: "approve it" / "hold it (for the analysts)" / "decline it"; reason "as an account takeover" / "as mule activity" / "as a social engineering scam" / "as card testing" / "as a dormant reactivation" / "with no fraud reason" (NONE); "freeze the account" -> freeze true (else false); "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.

Example. Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}
Example. Text: "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."
Output: {"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true}
"""

QUOTED = re.compile(r'"[^"]*"|“[^”]*”')


def parse_outcome(text):
    """Read decision/reason/freeze/stop from the fixed outcome words. None where ambiguous."""
    t = QUOTED.sub(" ", text).lower().replace("’", "'")
    found = set()
    if re.search(r"\bdeclin", t):
        found.add("DECLINE")
    if re.search(r"\bhold\b|\bheld\b|\bholding\b", t):
        found.add("HOLD")
    if re.search(r"\bapprov", t):
        found.add("APPROVE")
    decision = found.pop() if len(found) == 1 else None
    reasons = {code for phrase, code in REASONS.items() if phrase in t}
    reason = reasons.pop() if len(reasons) == 1 else None
    freeze = bool(re.search(r"\bfreez", t))
    stop_true = "further rules" in t
    stop_false = bool(re.search(r"keep checking|checking the rest", t))
    stop = True if (stop_true and not stop_false) else False if (stop_false and not stop_true) else None
    return decision, reason, freeze, stop


def _numbers_in_text(text):
    return {int(n) for n in re.findall(r"-?\d+", text)}


def validate_cond(c, text_numbers, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise CompileError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise CompileError("bad group")
        for x in c[k]:
            validate_cond(x, text_numbers, depth + 1)
        return
    if "not" in c:
        validate_cond(c["not"], text_numbers, depth + 1)
        return
    fact, op, value = c.get("fact"), c.get("op"), c.get("value")
    if not isinstance(fact, str) or op not in OPS:
        raise CompileError(f"bad leaf {c}")
    if fact not in KNOWN_FACTS and not fact.startswith("UNKNOWN"):
        raise CompileError(f"unknown keyword {fact}")
    vals = value if isinstance(value, list) else [value]
    for v in vals:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if int(v) != v or int(v) not in text_numbers:
                raise CompileError(f"number {v} not in text")


def finalize(raw, text):
    if not isinstance(raw, dict) or "when" not in raw or "then" not in raw:
        raise CompileError("missing when/then")
    validate_cond(raw["when"], _numbers_in_text(text))
    then = raw["then"] or {}
    decision, reason, freeze, stop = parse_outcome(text)
    decision = decision or then.get("decision")
    reason = reason or then.get("reason")
    if stop is None:
        stop = bool(raw.get("stop"))
    if decision not in ("APPROVE", "HOLD", "DECLINE") or reason not in REASONS.values():
        raise CompileError("bad outcome")
    return {"when": raw["when"],
            "then": {"decision": decision, "reason": reason, "freeze": bool(freeze and decision == "DECLINE")},
            "stop": stop}


def _extract_json(s):
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end < 0:
        raise CompileError("no json")
    return json.loads(s[start:end + 1])


_client = None
_fallbacks_ok = True


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(max_retries=0, timeout=COMPILE_BUDGET_S)
    return _client


async def _ask_llm(text, feedback=None):
    global _fallbacks_ok
    import anthropic
    client = _get_client()
    content = f"Rule text:\n{text}"
    if feedback:
        content += f"\n\nYour previous answer was rejected: {feedback}. Fix it and output only the JSON."
    kwargs = dict(model=MODEL, max_tokens=4000, system=SYSTEM_PROMPT,
                  messages=[{"role": "user", "content": content}],
                  output_config={"effort": EFFORT})
    resp = None
    if _fallbacks_ok:
        try:
            resp = await client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except anthropic.BadRequestError:
            _fallbacks_ok = False
    if resp is None:
        resp = await client.messages.create(**kwargs)
    if resp.stop_reason == "refusal":
        raise CompileError("refusal")
    out = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    return _extract_json(out)


GEMINI_MODELS = [m.strip() for m in os.environ.get(
    "NW_GEMINI_MODELS", f"{GEMINI_MODEL},gemini-2.5-flash-lite,gemini-2.0-flash").split(",") if m.strip()]
_http = None


async def _ask_gemini(text, feedback=None):
    """Gemini REST generateContent. On 429/5xx moves to the next model in GEMINI_MODELS
    (free-tier limits are counted per model)."""
    global _http
    import httpx
    if _http is None:
        _http = httpx.AsyncClient(timeout=COMPILE_BUDGET_S)
    content = f"Rule text:\n{text}"
    if feedback:
        content += f"\n\nYour previous answer was rejected: {feedback}. Fix it and output only the JSON."
    last = None
    for model in GEMINI_MODELS:
        body = {"systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": content}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                     "maxOutputTokens": 2048}}
        if model.startswith("gemini-2.5"):
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        try:
            r = await _http.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": GEMINI_KEY}, json=body)
        except httpx.HTTPError as e:
            last = f"{model}: {e!r}"
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = f"{model}: HTTP {r.status_code}"
            continue
        if r.status_code != 200:
            raise CompileError(f"{model}: HTTP {r.status_code} {r.text[:200]}")
        data = r.json()
        try:
            out = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError):
            raise CompileError(f"{model}: empty response")
        return _extract_json(out)
    raise CompileError(last or "gemini unavailable")


async def _compile_llm(text):
    if PROVIDER == "gemini":
        if not GEMINI_KEY:
            raise CompileError("no GEMINI_API_KEY and no cached translation")
        ask = _ask_gemini
    else:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                or os.environ.get("NW_LLM_FORCE")):
            raise CompileError("no LLM credentials and no cached translation")
        ask = _ask_llm
    feedback = None
    for _ in range(2):
        try:
            raw = await ask(text, feedback)
            return finalize(raw, text)
        except CompileError as e:
            feedback = str(e)
            if re.search(r"HTTP (?:401|403)", feedback):
                global _llm_dead
                _llm_dead = True  # bad key / no access: stop paying the round trip
                break
        except (ValueError, KeyError) as e:
            feedback = f"invalid JSON ({e})"
    raise CompileError(feedback or "failed")


_llm_dead = os.environ.get("NW_NO_LLM") == "1"
LLM_BUDGET_S = float(os.environ.get("NW_LLM_BUDGET_S", "5.0"))


def compile_offline(text):
    """No-LLM translation (app.parser). Unlinkable parts read as missing facts."""
    from .parser import parse_condition
    when, _problems = parse_condition(text)
    return finalize({"when": when, "then": {}, "stop": None}, text)


async def compile_text(text):
    """Cache -> LLM (within LLM_BUDGET_S) -> deterministic parser."""
    if text in _cache:
        return _cache[text]
    compiled = None
    if not _llm_dead:
        try:
            compiled = await asyncio.wait_for(_compile_llm(text), LLM_BUDGET_S)
        except (CompileError, asyncio.TimeoutError, Exception):  # any LLM trouble -> parser
            compiled = None
    if compiled is None:
        compiled = compile_offline(text)
    _cache[text] = compiled
    return compiled


async def compile_ruleset(rs):
    """Returns {'default', 'rules' (enabled, sorted, compiled), 'reads' (facts to report)}."""
    enabled = [r for r in rs["rules"] if r["enabled"]]
    enabled.sort(key=lambda r: (r["priority"], r["id"]))
    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(compile_text(r["text"]) for r in enabled)), COMPILE_BUDGET_S)
    except asyncio.TimeoutError:
        raise CompileError("timeout")
    rules = []
    reads = []
    for r, c in zip(enabled, results):
        rules.append({"id": r["id"], **c})
        for f in cond_facts(c["when"], []):
            if f in KNOWN_FACTS and not f.startswith("event.") and f not in reads:
                reads.append(f)
    return {"default": rs["default"], "rules": rules, "reads": reads}
