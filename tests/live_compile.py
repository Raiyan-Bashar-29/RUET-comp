"""Live LLM translation check (needs GEMINI_API_KEY in env or claude/.env). No fixtures used.

1. Compiles every Night 0 rule text and a few rewordings; compares to the expected trees.
2. Replays Night 0 over HTTP with the real compiler and times the rules events (< 8 s).
"""
import asyncio
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
os.environ.pop("NW_RULE_FIXTURES", None)

from app import compiler  # noqa: E402
from make_fixtures import ATO02, ATO03  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, "..", "context"))

PARAPHRASES = [
    ("Decline it as mule activity if 3 or more different accounts have sent transfers to this payee in the "
     "15 minutes before this one, counting this transfer too, and keep checking the rest.",
     {"fact": "f.senders_15m", "op": "gte", "value": 3}),
    ("If the memo contains any of these, ignoring case: \"gift card\", \"lottery\", hold it for the analysts "
     "as a social engineering scam, and keep checking the rest.",
     {"fact": "event.memo", "op": "contains_any", "value": ["gift card", "lottery"]}),
    ("If it is not the case that the payment was made in the customer's home area, and the amount is more "
     "than 20000 Taka, decline it as an account takeover, and don't check any further rules.",
     {"all": [{"not": {"fact": "txn.geo_is_home", "op": "eq", "value": True}},
              {"fact": "event.amount", "op": "gt", "value": 20000}]}),
    ("Hold it for the analysts as card testing when the same card already made 4 or more card payments of "
     "100 Taka or less in the 10 minutes before this one; keep checking the rest.",
     {"fact": "f.small_card_10m", "op": "gte", "value": 4}),
]


def canon_tree(c):
    """Order-insensitive form of a condition tree for comparison."""
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return {k: sorted((canon_tree(x) for x in c[k]), key=lambda x: json.dumps(x, sort_keys=True))}
    if "not" in c:
        return {"not": canon_tree(c["not"])}
    return c


async def translate_checks():
    night = json.load(open(os.path.join(ROOT, "problem_set", "Night_Watch_Night_0.json"), encoding="utf-8"))
    cases = []
    for d in night["deliveries"]:
        e = d["event"]
        rs = e["config"]["rules"] if e["type"] == "SESSION_START" else e.get("rules")
        for r in (rs or {}).get("rules", []):
            cases.append((r["text"], ATO02 if r["id"] == "R-ATO-02" else ATO03))
    cases += PARAPHRASES
    ok = 0
    for text, want in cases:
        t0 = time.time()
        try:
            got = await compiler.compile_text(text)
            same = canon_tree(got["when"]) == canon_tree(want)
            print(("PASS" if same else "DIFF"), f"{time.time() - t0:.1f}s", got["then"], got["stop"], "|", text[:60])
            if not same:
                print("   got :", json.dumps(got["when"]))
                print("   want:", json.dumps(want))
            ok += same
        except compiler.CompileError as e:
            print("ERR ", f"{time.time() - t0:.1f}s", e, "|", text[:60])
    print(f"translation: {ok}/{len(cases)} trees match")
    return ok == len(cases)


def main():
    if not (compiler.GEMINI_KEY or os.environ.get("ANTHROPIC_API_KEY")):
        print("SKIP: no GEMINI_API_KEY (or ANTHROPIC_API_KEY) in env or claude/.env")
        return 2
    print("provider:", compiler.PROVIDER, compiler.GEMINI_MODELS if compiler.PROVIDER == "gemini" else compiler.MODEL)
    good = asyncio.run(translate_checks())

    # full HTTP replay with live compiler (fresh server process, empty cache)
    import replay_night0
    from harness import Results, Server
    os.environ["NW_RULE_FIXTURES"] = os.path.join(HERE, "no_fixtures.json")
    res = Results()
    t0 = time.time()
    with Server():
        asyncio.run(replay_night0.replay(os.path.join(ROOT, "problem_set", "Night_Watch_Night_0.json"), res))
    print(f"live Night 0 replay: {len(res.rows) - len(res.failed)}/{len(res.rows)} in {time.time() - t0:.1f}s")
    return 0 if good and not res.failed else 1


if __name__ == "__main__":
    sys.exit(main())
