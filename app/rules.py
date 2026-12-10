"""Fact computation (Rule Language §1.5-1.6) and condition evaluation (§1.3-1.4)."""
import unicodedata
from datetime import datetime

from .keywords import BUILTINS, EVENT_FIELDS, FEATURES, KEYS

MISSING = None


def get_path(obj, path):
    cur = obj
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def parse_ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")


def mins_between(earlier, later):
    return int((later - earlier).total_seconds() // 60)


def _typed(v):
    """Value tagged with its JSON type, so distinct counts treat 1 and "1" as different."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    return ("o", repr(v))


def compute_feature(name, event, ts, history):
    """history: list of (event, ts) already processed, in seq order."""
    spec = FEATURES[name]
    keypath = KEYS[spec["key"]]
    key = get_path(event, keypath)
    if key is None:
        return MISSING
    types = spec["types"]
    filt = spec["filter"]
    window = spec["window"]

    def qualifies(e):
        if e.get("type") not in types:
            return False
        k = get_path(e, keypath)
        if k is None or _typed(k) != _typed(key):
            return False
        return filt is None or filt(e)

    pool = []
    for e, ets in history:
        if not qualifies(e):
            continue
        if window is not None:
            delta = (ts - ets).total_seconds()
            if delta < 0 or delta > window * 60:
                continue
        pool.append((e, ets))
    if spec["include_current"] and qualifies(event):
        pool.append((event, ts))

    agg = spec["agg"]
    field = spec["field"]
    if agg == "count":
        return len(pool)
    if agg == "distinct":
        vals = {_typed(get_path(e, field)) for e, _ in pool if get_path(e, field) is not None}
        return len(vals)
    if agg == "sum":
        total, found = 0, False
        for e, _ in pool:
            a = get_path(e, field)
            if isinstance(a, (int, float)) and not isinstance(a, bool):
                total += a
                found = True
        return total if found or spec["empty"] == 0 else spec["empty"]
    if agg == "max":
        vals = [get_path(e, field) for e, _ in pool]
        vals = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
        return max(vals) if vals else spec["empty"]
    if agg == "latest":
        if not pool:
            return MISSING
        return get_path(pool[-1][0], field)
    if agg == "mins_since":
        if not pool:
            return MISSING
        return mins_between(pool[-1][1], ts)
    raise ValueError(agg)


MONEY_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def compute_builtin(name, event, ts, history, night):
    etype = event.get("type")
    if etype not in MONEY_OUT:
        return MISSING
    if name == "account.balance":
        return night.available(event["account_id"])
    if name == "txn.hour":
        return ts.hour
    if name == "txn.geo_is_home":
        geo = event.get("geo")
        if geo is None:
            return MISSING
        return geo == get_path(event, ("customer", "home_geo"))
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get_path(event, ("customer", "avg_monthly_out")) or 0
        return (event["amount"] * 100) // max(1, avg)
    if etype != "TRANSFER":
        return MISSING
    cp = event.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        return (ts.date() - datetime.strptime(fs, "%Y-%m-%d").date()).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in night.confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        payee = cp.get("account_id")
        cust = get_path(event, ("customer", "id"))
        last = None
        for e, ets in history:
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, ("customer", "id")) == cust
                    and get_path(e, ("beneficiary", "account_id")) == payee):
                last = ets
        return MISSING if last is None else mins_between(last, ts)
    return MISSING


def fact_value(name, event, ts, history, night, cache):
    if name in cache:
        return cache[name]
    if name in EVENT_FIELDS:
        v = get_path(event, tuple(name.split(".")[1:]))
    elif name in BUILTINS:
        v = compute_builtin(name, event, ts, history, night)
    elif name in FEATURES:
        v = compute_feature(name, event, ts, history)
    else:
        v = MISSING  # not in the keyword table: always missing
    cache[name] = v
    return v


# ---------------- condition evaluation ----------------

def _jtype(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    if v is None:
        return "null"
    return "other"


def _same(a, b):
    return _jtype(a) == _jtype(b) and a == b


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(v, op, value):
    if op == "is_missing":
        return v is None
    if v is None:
        return False
    if op in ("eq", "neq"):
        if _jtype(v) != _jtype(value):
            return False
        return (v == value) if op == "eq" else (v != value)
    if op in ("gt", "gte", "lt", "lte"):
        if _jtype(v) != "num" or _jtype(value) != "num":
            return False
        return {"gt": v > value, "gte": v >= value, "lt": v < value, "lte": v <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_same(v, e) for e in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(v, str) or not isinstance(value, list):
            return False
        nv = _norm(v)
        return any(isinstance(e, str) and _norm(e) in nv for e in value)
    return False


def eval_cond(cond, getfact):
    if "all" in cond:
        return all(eval_cond(c, getfact) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, getfact) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], getfact)
    return eval_leaf(getfact(cond.get("fact")), cond.get("op"), cond.get("value"))


def cond_facts(cond, out):
    if "all" in cond:
        for c in cond["all"]:
            cond_facts(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            cond_facts(c, out)
    elif "not" in cond:
        cond_facts(cond["not"], out)
    elif isinstance(cond.get("fact"), str):
        out.append(cond["fact"])
    return out


SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def combine(matched, default):
    """Combine matched rules. The PDFs don't specify this; assumption: most severe decision wins,
    reason_codes are the matched rules' reasons in evaluation order, de-duplicated (NONE dropped
    when any real reason is present)."""
    if not matched:
        return default["decision"], [default.get("reason") or "NONE"]
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        rc = r["then"].get("reason") or "NONE"
        if rc not in reasons:
            reasons.append(rc)
    if len(reasons) > 1:
        reasons = [r for r in reasons if r != "NONE"]
    return decision, reasons


def run_rules(ruleset, getfact):
    """ruleset: {'default':..., 'rules':[compiled...]} with rules already sorted and enabled-only."""
    matched = []
    for rule in ruleset["rules"]:
        if eval_cond(rule["when"], getfact):
            matched.append(rule)
            if rule.get("stop"):
                break
    decision, reasons = combine(matched, ruleset["default"])
    return decision, reasons, matched
