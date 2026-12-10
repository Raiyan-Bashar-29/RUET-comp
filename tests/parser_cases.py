"""Checks the no-LLM parser against expected trees (Night 0 + hand-written rewordings)."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

from app.parser import parse_condition  # noqa: E402
from live_compile import PARAPHRASES, canon_tree  # noqa: E402
from make_fixtures import ATO02, ATO03, EXTRA  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

L = lambda f, o, v: {"fact": f, "op": o, "value": v}  # noqa: E731

MORE = [
    ("If the customer's age band is 60 or older and the transfer is sent by RTGS, hold it for the analysts as a "
     "social engineering scam, and keep checking the rest.",
     {"all": [L("event.customer.age_band", "eq", "60+"), L("event.rail", "eq", "RTGS")]}),
    ("If the merchant's country is none of these: \"BD\", and the card was used online, decline it as card testing, "
     "and don't check any further rules.",
     {"all": [L("event.merchant.country", "not_in", ["BD"]), L("event.entry_mode", "eq", "ONLINE")]}),
    ("Approve it with no fraud reason and don't check any further rules if the amount is less than 500 Taka.",
     L("event.amount", "lt", 500)),
    ("If either the memo is missing or null or the memo contains any of these, ignoring case: \"urgent\", \"প্রতারণা\", "
     "then hold it for the analysts as a social engineering scam, and keep checking the rest.",
     {"any": [L("event.memo", "is_missing", None), L("event.memo", "contains_any", ["urgent", "প্রতারণা"])]}),
    ("If it is not the case that both the customer was last active 30 days ago or less and the account was opened "
     "365 days ago or more, decline it as a dormant reactivation, and keep checking the rest.",
     {"not": {"all": [L("event.customer.last_active_days", "lte", 30),
                      L("event.customer.account_age_days", "gte", 365)]}}),
    ("Hold it for the analysts as mule activity when the number of different MFS agents that paid out MFS cash-outs "
     "from the same account in the 90 minutes before this event, counting this one too, is 3 or more; keep checking the rest.",
     L("f.agents_90m", "gte", 3)),
    ("If the number of earlier transfers or MFS cash-outs of 10000 Taka or more from the same device in the 60 "
     "minutes before this one is 2 or more, decline it as mule activity, and keep checking the rest.",
     L("f.dev_big_60m", "gte", 2)),
    ("If the sum of the amounts of earlier transfers from the same account to payees it had never paid before in the "
     "90 minutes before this one is more than 100000, hold it for the analysts as mule activity, and keep checking the rest.",
     L("f.out_new_sum_90m", "gt", 100000)),
    ("If the customer's password was reset 30 minutes ago or less and the method of their latest password reset is "
     "\"CALL_CENTER\", decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"all": [L("f.mins_since_reset", "lte", 30), L("f.last_reset_method", "eq", "CALL_CENTER")]}),
    ("If whether the payee is new equals the number 1, decline it as mule activity, and keep checking the rest.",
     L("counterparty.is_new", "eq", 1)),
    ("If the customer's risk score is 80 or more, decline it as an account takeover, and keep checking the rest.",
     "UNKNOWN"),
    ("If the largest amount among the earlier transfers of the same account in the 60 minutes before this one is "
     "at least 20000, and the amount is 300 percent or more of the customer's average monthly outgoing amount, "
     "hold it for the analysts as an account takeover, and keep checking the rest.",
     {"all": [L("f.tr_max_60m", "gte", 20000), L("txn.amount_pct_of_monthly_avg", "gte", 300)]}),
    ("Decline it as mule activity and keep checking the rest when the rail is one of NPSB, BEFTN or RTGS and all of "
     "an empty list of conditions are met, which is always true.",
     {"all": [L("event.rail", "in", ["NPSB", "BEFTN", "RTGS"]), {"all": []}]}),
]


def main():
    night = json.load(open(os.path.join(ROOT, "problem_set", "Night_Watch_Night_0.json"), encoding="utf-8"))
    cases = []
    for d in night["deliveries"]:
        e = d["event"]
        rs = e["config"]["rules"] if e["type"] == "SESSION_START" else e.get("rules")
        for r in (rs or {}).get("rules", []):
            cases.append((r["text"], ATO02 if r["id"] == "R-ATO-02" else ATO03))
    cases += list(EXTRA.items()) + PARAPHRASES + MORE
    ok = 0
    for text, want in cases:
        got, errs = parse_condition(text)
        if want == "UNKNOWN":
            same = json.dumps(got).count("UNKNOWN") > 0
        else:
            same = canon_tree(got) == canon_tree(want)
        ok += same
        print("PASS" if same else "FAIL", "|", text[:70])
        if not same:
            print("   got :", json.dumps(got, ensure_ascii=False))
            print("   want:", json.dumps(want, ensure_ascii=False))
            if errs:
                print("   errs:", errs)
    print(f"\nparser: {ok}/{len(cases)}")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
