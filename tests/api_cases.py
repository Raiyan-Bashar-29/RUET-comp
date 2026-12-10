"""API tests for cases Night 0 does not cover. Everything goes through real HTTP."""
import asyncio
import os
import sys
import time
from datetime import datetime, timedelta

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Results, Server, post, post_raw  # noqa: E402

BASE_T = datetime.fromisoformat("2026-12-10T22:00:00+06:00")

T_HOLD1000 = "If the amount is 1000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
T_DECL40K = "If the amount is 40000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."
T_OUT10 = "If the account already made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, decline it as mule activity, and keep checking the rest."
T_SUM30 = "If the sum of the amounts of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is 1 or more, hold it for the analysts with no fraud reason, and keep checking the rest."
T_SMALL = "If the amount is 500 Taka or less, approve it with no fraud reason, and don't check any further rules."


def ts(minutes, seconds=0):
    return (BASE_T + timedelta(minutes=minutes, seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S+06:00")


def cust(cid):
    return {"id": cid, "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
            "home_geo": "Rajshahi", "account_age_days": 1000, "last_active_days": 1}


def ruleset(version, rules):
    return {"version": version, "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": i, "priority": p, "enabled": True, "text": t} for i, p, t in rules]}


def start(sid, accounts, rules, cap=5, gap=1500):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": cap,
                       "gap_timeout_ms": gap,
                       "accounts": [{"account_id": a, "customer_id": "C" + a[1:], "balance": b} for a, b in accounts],
                       "rules": ruleset("R-1", rules)}}


def transfer(sid, seq, m, acct, amount, payee="X-900", rail="NPSB", s=0):
    return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(m, s), "received_at": ts(m, s + 2),
            "customer": cust("C" + acct[1:]), "account_id": acct, "amount": amount, "rail": rail,
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": payee, "bank": "Byte City Bank" if rail == "INTERNAL" else "Other",
                             "name": "Payee", "first_seen": None}, "memo": "test"}


def salary(sid, seq, m, acct, amount):
    return {"session_id": sid, "seq": seq, "type": "SALARY_CREDIT", "ts": ts(m), "received_at": ts(m),
            "customer": cust("C" + acct[1:]), "account_id": acct, "amount": amount, "source": "ACME"}


def rules_update(sid, seq, m, rules):
    return {"session_id": sid, "seq": seq, "type": "RULES_UPDATE", "ts": ts(m), "received_at": ts(m),
            "rules": ruleset("R-2", rules)}


def verdict(sid, seq, m, ref, v):
    return {"session_id": sid, "seq": seq, "type": "ANALYST_VERDICT", "ts": ts(m), "received_at": ts(m),
            "ref_seq": ref, "verdict": v}


def end(sid, seq, m):
    return {"session_id": sid, "seq": seq, "type": "SESSION_END", "ts": ts(m), "received_at": ts(m)}


ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


async def case1(c, R):
    sid = "T1"
    s, b = await post(c, start(sid, [("A-1", 10000)], [("R-HOLD", 10, T_HOLD1000)]))
    R.check("1 start ACK", s == 200 and b == ACK, b)
    first = transfer(sid, 2, 5, "A-1", 3000)
    s, orig = await post(c, first)
    R.check("1 transfer held", s == 200 and orig["decision"] == "HOLD" and orig["balance_after"] == 7000, orig)
    s, b = await post(c, rules_update(sid, 3, 6, [("R-SMALL", 5, T_SMALL)]))
    R.check("1 rules replaced", s == 200 and b == ACK, b)
    s, b = await post(c, salary(sid, 4, 7, "A-1", 5000))
    R.check("1 salary credited", b.get("balance_after") == 12000, b)
    retry = dict(first, received_at=ts(9))  # re-delivery, later arrival stamp
    s, again = await post(c, retry)
    R.check("1 retry after balance+rules change replays original", s == 200 and again == orig, again)
    s, b = await post(c, transfer(sid, 5, 10, "A-1", 100))
    R.check("1 money moved once (12000-100)", b.get("balance_after") == 11900, b)

    # identical requests while the first is still pending (seq 6 missing for now)
    dup = transfer(sid, 7, 12, "A-1", 200)
    tasks = [asyncio.create_task(post(c, dup)) for _ in range(3)]
    await asyncio.sleep(0.3)
    R.check("1 seq7 copies still pending while seq6 missing", not any(t.done() for t in tasks))
    s, b6 = await post(c, transfer(sid, 6, 11, "A-1", 300))
    outs = await asyncio.gather(*tasks)
    R.check("1 three pending copies get one identical answer",
            all(o == outs[0] for o in outs) and outs[0][0] == 200, outs)
    R.check("1 pending duplicates moved money once", outs[0][1].get("balance_after") == 11900 - 300 - 200, outs[0])
    s, b = await post(c, salary(sid, 8, 13, "A-1", 1))
    R.check("1 later balance confirms single debit", b.get("balance_after") == 11401, b)


async def case2(c, R):
    sid = "T2"
    await post(c, start(sid, [("A-1", 10000)], [("R-SMALL", 5, T_SMALL)]))
    bad = transfer(sid, 2, 1, "A-1", -5)
    s, b = await post(c, bad)
    R.check("2 invalid amount -> 400 INVALID_FIELD", s == 400 and b == {"error": "INVALID_FIELD"}, (s, b))
    missing = transfer(sid, 2, 1, "A-1", 100)
    del missing["rail"]
    s, b = await post(c, missing)
    R.check("2 missing rail -> 400 MISSING_FIELD", s == 400 and b == {"error": "MISSING_FIELD"}, (s, b))
    s, b = await post_raw(c, b"{not json")
    R.check("2 bad JSON -> 400 MALFORMED_JSON", s == 400 and b == {"error": "MALFORMED_JSON"}, (s, b))
    t0 = time.time()
    s, b = await post(c, transfer(sid, 2, 1, "A-1", 100))
    R.check("2 corrected seq2 processes normally, no gap wait",
            s == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 9900 and time.time() - t0 < 1,
            (s, b, round(time.time() - t0, 2)))
    # seq 3 lost: send seq 4, it must be answered after the 1.5 s gap timeout
    t0 = time.time()
    s, b = await post(c, transfer(sid, 4, 3, "A-1", 200))
    waited = time.time() - t0
    R.check("2 seq4 answered after gap timeout (seq3 given up)",
            s == 200 and b["balance_after"] == 9700 and 1.3 <= waited <= 3.5, (s, b, round(waited, 2)))
    s, b = await post(c, transfer(sid, 3, 2, "A-1", 50))
    R.check("2 late seq3 -> 409 STALE_SEQ", s == 409 and b == {"error": "STALE_SEQ"}, (s, b))
    changed = transfer(sid, 4, 3, "A-1", 999)
    s, b = await post(c, changed)
    R.check("2 same seq, different payload -> 409 PAYLOAD_MISMATCH", s == 409 and b == {"error": "PAYLOAD_MISMATCH"}, (s, b))
    s, b = await post(c, transfer("NOPE", 2, 1, "A-1", 100))
    R.check("2 unknown session -> 400 UNKNOWN_SESSION", s == 400 and b == {"error": "UNKNOWN_SESSION"}, (s, b))
    s, b = await post(c, transfer(sid, 5, 4, "A-404", 100))
    R.check("2 unknown account -> 400 UNKNOWN_ACCOUNT", s == 400 and b == {"error": "UNKNOWN_ACCOUNT"}, (s, b))
    # re-delivery with a new received_at and unlisted fields (top level and nested) is the same event
    first = transfer(sid, 5, 4, "A-1", 100)
    s, b1 = await post(c, first)
    again = dict(first, received_at=ts(9), trace_id="retry-2")
    again["customer"] = dict(first["customer"], loyalty_tier="GOLD")
    s2, b2 = await post(c, again)
    R.check("2 duplicate with unlisted extra fields replays, no 409", s2 == 200 and b2 == b1, (s2, b2))
    s, b = await post_raw(c, b'{"session_id": "T2", "seq": NaN}')
    R.check("2 NaN in body -> 400 MALFORMED_JSON", s == 400 and b == {"error": "MALFORMED_JSON"}, (s, b))
    s, b = await post_raw(c, b'[1, 2]')
    R.check("2 JSON array body -> 400 MALFORMED_JSON", s == 400 and b == {"error": "MALFORMED_JSON"}, (s, b))


async def case3(c, R):
    sid = "T3"
    await post(c, start(sid, [("A-1", 10000), ("A-2", 5000)], [("R-SMALL", 5, T_SMALL), ("R-HOLD", 10, T_HOLD1000)]))
    s, b = await post(c, transfer(sid, 2, 1, "A-1", 3000, payee="A-2", rail="INTERNAL"))
    R.check("3 internal transfer held", b["decision"] == "HOLD" and b["balance_after"] == 7000, b)
    s, b = await post(c, salary(sid, 3, 2, "A-2", 1))
    R.check("3 recipient not credited while held", b["balance_after"] == 5001, b)
    s, v1 = await post(c, verdict(sid, 4, 3, 2, "LEGIT"))
    s2, v2 = await post(c, verdict(sid, 5, 4, 2, "LEGIT"))
    R.check("3 both LEGIT verdicts ACK", v1 == ACK and v2 == ACK, (v1, v2))
    s, b = await post(c, salary(sid, 6, 5, "A-2", 1))
    R.check("3 recipient credited exactly once (5001+3000+1)", b["balance_after"] == 8002, b)
    s, b = await post(c, transfer(sid, 7, 6, "A-1", 100))
    R.check("3 sender charged exactly once (7000-100)", b["balance_after"] == 6900, b)

    sid = "T3b"  # hold quota of 1 per hour
    await post(c, start(sid, [("A-1", 10000), ("A-2", 0)], [("R-HOLD", 10, T_HOLD1000)], cap=1))
    s, b = await post(c, transfer(sid, 2, 1, "A-1", 2000))
    R.check("3 first hold uses the quota", b["decision"] == "HOLD" and b["balance_after"] == 8000, b)
    s, b = await post(c, transfer(sid, 3, 2, "A-1", 1500, payee="A-2", rail="INTERNAL"))
    R.check("3 quota full -> APPROVE + HOLD_CAPACITY_EXCEEDED, matched_rules kept",
            b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            and b["matched_rules"] == ["R-HOLD"] and b["actions"] == [] and b["balance_after"] == 6500, b)
    s, b = await post(c, salary(sid, 4, 3, "A-2", 1))
    R.check("3 approved-over-quota internal transfer credited recipient", b["balance_after"] == 1501, b)
    s, b = await post(c, transfer(sid, 5, 61, "A-1", 1000))
    R.check("3 new Dhaka hour -> quota available again", b["decision"] == "HOLD", b)


async def case4(c, R):
    sid = "T4"
    await post(c, start(sid, [("A-1", 1000)], [("R-SMALL", 5, T_SMALL)]))
    s, b = await post(c, transfer(sid, 2, 0, "A-1", 5000))
    R.check("4 attempt 1 declined (funds)", b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["matched_rules"] == [], b)
    s, b = await post(c, transfer(sid, 3, 2, "A-1", 3000))
    R.check("4 attempt 2 declined (funds)", b["reason_codes"] == ["INSUFFICIENT_FUNDS"], b)
    s, b = await post(c, rules_update(sid, 4, 5, [("R-SMALL", 5, T_SMALL), ("R-OUT10", 10, T_OUT10), ("R-SUM30", 20, T_SUM30)]))
    R.check("4 mid-night rules update ACK", b == ACK, b)
    # exactly 10 minutes after attempt 1 -> window [t-10, t] includes it (both ends)
    s, b = await post(c, transfer(sid, 5, 10, "A-1", 200))
    R.check("4 stop rule matched first, later rules not evaluated",
            b["decision"] == "APPROVE" and b["matched_rules"] == ["R-SMALL"], b)
    R.check("4 new rule sees declined history incl. boundary (f.out_count_10m=2)",
            b["facts"].get("f.out_count_10m") == 2, b["facts"])
    R.check("4 facts include rules not evaluated after early stop (f.out_sum_30m=8000)",
            b["facts"].get("f.out_sum_30m") == 8000, b["facts"])
    R.check("4 event.* fields not echoed in facts", not any(k.startswith("event.") for k in b["facts"]), b["facts"])
    # one second past the boundary: attempt 1 (t=0) falls out, attempt 2 (t=2) and seq5 (t=10) remain
    s, b = await post(c, transfer(sid, 6, 10, "A-1", 100, s=1))
    R.check("4 boundary +1s excludes the t=0 attempt (f.out_count_10m=2: t2,t10)",
            b["facts"].get("f.out_count_10m") == 2 and b["facts"].get("f.out_sum_30m") == 8200, b["facts"])


async def case5(c, R):
    a, b_ = "T5-A", "T5-B"
    await asyncio.gather(
        post(c, start(a, [("A-1", 100000)], [("R-DECL", 10, T_DECL40K)])),
        post(c, start(b_, [("A-1", 20000)], [("R-DECL", 10, T_DECL40K)])))
    # night A: seq 2 missing -> seq 3 waits for the gap timeout; night B must not wait
    t0 = time.time()
    task_a = asyncio.create_task(post(c, transfer(a, 3, 3, "A-1", 1000)))
    await asyncio.sleep(0.1)
    sb2 = await post(c, transfer(b_, 2, 1, "A-1", 1000))
    sb3 = await post(c, transfer(b_, 3, 2, "A-1", 2000))
    b_time = time.time() - t0
    R.check("5 night B progresses while night A has a gap", b_time < 1.0 and not task_a.done(), round(b_time, 2))
    R.check("5 night B balances (20000-1000-2000)", sb3[1]["balance_after"] == 17000, sb3)
    sa3 = await task_a
    R.check("5 night A answered after its own gap timeout", time.time() - t0 >= 1.3 and sa3[1]["balance_after"] == 99000, sa3)
    R.check("5 same seq numbers in both nights don't collide", sb2[0] == 200 and sa3[0] == 200)
    s, fa = await post(c, transfer(a, 4, 4, "A-1", 50000))
    R.check("5 night A declined + froze A-1",
            fa["decision"] == "DECLINE" and fa["actions"] == [{"type": "FREEZE", "account_id": "A-1"}], fa)
    s, fb = await post(c, transfer(b_, 4, 4, "A-1", 500))
    R.check("5 night B's A-1 is not frozen", fb["decision"] == "APPROVE" and fb["balance_after"] == 16500, fb)
    s, fa5 = await post(c, transfer(a, 5, 5, "A-1", 10))
    R.check("5 night A's A-1 stays frozen", fa5["reason_codes"] == ["ACCOUNT_FROZEN"], fa5)
    # cached responses isolated: B's seq 4 replay returns B's answer
    s, rb = await post(c, transfer(b_, 4, 4, "A-1", 500))
    R.check("5 replay in night B returns B's own cached answer", rb == fb, rb)


T_FRAUD = "If the bank's analysts have confirmed this payee as a fraudster, decline it as mule activity, and don't check any further rules."


async def case6(c, R):
    """FRAUD verdict on an APPROVED transfer: no money effect, but payee flagged; no freeze."""
    sid = "T6"
    await post(c, start(sid, [("A-1", 10000), ("A-2", 10000)], [("R-FRAUD", 1, T_FRAUD)]))
    s, b = await post(c, transfer(sid, 2, 1, "A-1", 1000, payee="X-666"))
    R.check("6 first transfer approved, flag false", b["decision"] == "APPROVE"
            and b["facts"] == {"counterparty.confirmed_fraud": False} and b["balance_after"] == 9000, b)
    s, v = await post(c, verdict(sid, 3, 2, 2, "FRAUD"))
    R.check("6 FRAUD verdict ACK", v == ACK, v)
    s, b = await post(c, transfer(sid, 4, 3, "A-2", 500, payee="X-666"))
    R.check("6 later transfer to flagged payee (other sender) declined, no freeze",
            b["decision"] == "DECLINE" and b["facts"] == {"counterparty.confirmed_fraud": True}
            and b["actions"] == [] and b["balance_after"] == 10000, b)
    s, b = await post(c, transfer(sid, 5, 4, "A-1", 100, payee="X-777"))
    R.check("6 approved transfer not refunded by FRAUD verdict; other payee unaffected",
            b["decision"] == "APPROVE" and b["balance_after"] == 8900, b)


async def main_async(R):
    async with httpx.AsyncClient() as c:
        for name, fn in (("case1", case1), ("case2", case2), ("case3", case3), ("case4", case4), ("case5", case5),
                         ("case6", case6)):
            print(f"--- {name}")
            try:
                await fn(c, R)
            except Exception as e:  # report and continue
                R.check(f"{name} crashed", False, repr(e))


def main():
    R = Results()
    with Server():
        asyncio.run(main_async(R))
    print(f"\n{len(R.rows) - len(R.failed)}/{len(R.rows)} checks passed")
    for name, _, detail in R.failed:
        print("FAILED:", name, detail)
    return 1 if R.failed else 0


if __name__ == "__main__":
    sys.exit(main())
