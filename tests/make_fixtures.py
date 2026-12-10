"""Builds tests/fixtures.json: rule text -> compiled rule, used when no LLM key is available.

Night 0 texts get the compiled form published in Rule Language §1.7 (passed through the real
finalize() check, so the deterministic outcome parser is exercised). The extra test texts
below are written for our own API tests and compiled by hand the same way.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "context"))
sys.path.insert(0, os.path.join(HERE, ".."))
from app.compiler import finalize  # noqa: E402

ATO02 = {"all": [
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
    {"fact": "counterparty.is_new", "op": "eq", "value": True},
    {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
             {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}
ATO03 = {"all": [
    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}

EXTRA = {
    # hold every transfer of 1000 Taka or more
    "If the amount is 1000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.":
        {"fact": "event.amount", "op": "gte", "value": 1000},
    # decline + freeze big MFS cash-outs, stop
    "If the amount is 40000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules.":
        {"fact": "event.amount", "op": "gte", "value": 40000},
    # reads declined history: outgoing payments in last 10 minutes
    "If the account already made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, decline it as mule activity, and keep checking the rest.":
        {"fact": "f.out_count_10m", "op": "gte", "value": 2},
    # a rule that reads a different feature, evaluated after a stop rule
    "If the sum of the amounts of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is 1 or more, hold it for the analysts with no fraud reason, and keep checking the rest.":
        {"fact": "f.out_sum_30m", "op": "gte", "value": 1},
    # reads the payee fraud flag
    "If the bank's analysts have confirmed this payee as a fraudster, decline it as mule activity, and don't check any further rules.":
        {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
    # approve rule that always matches small amounts (stop)
    "If the amount is 500 Taka or less, approve it with no fraud reason, and don't check any further rules.":
        {"fact": "event.amount", "op": "lte", "value": 500},
}


def main():
    night = json.load(open(os.path.join(ROOT, "problem_set", "Night_Watch_Night_0.json"), encoding="utf-8"))
    out = {}
    for d in night["deliveries"]:
        e = d["event"]
        rs = e["config"]["rules"] if e["type"] == "SESSION_START" else e.get("rules")
        if not rs:
            continue
        for r in rs["rules"]:
            when = ATO02 if r["id"] == "R-ATO-02" else ATO03
            out[r["text"]] = finalize({"when": when, "then": {}, "stop": None}, r["text"])
    for text, when in EXTRA.items():
        out[text] = finalize({"when": when, "then": {}, "stop": None}, text)
    with open(os.path.join(HERE, "fixtures.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    for t, c in out.items():
        print(c["then"], c["stop"], "|", t[:50])


if __name__ == "__main__":
    main()
