"""Regression test for the sequencer: the gap timer fires while the missing event is being
processed (a slow ruleset compile). The response must be stored under its own seq, and the
event waiting behind it must still be answered."""
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

from app import compiler  # noqa: E402
from app.night import ACK, Night  # noqa: E402
from api_cases import T_SMALL, end, rules_update, start  # noqa: E402


async def slow_compile(rs):
    await asyncio.sleep(1.0)  # longer than the 0.5 s gap timeout below
    return {"default": rs["default"], "rules": [], "reads": []}


async def main_async():
    compiler.compile_ruleset = slow_compile
    s = start("RACE", [("A-1", 1000)], [("R-SMALL", 5, T_SMALL)], gap=500)
    n = Night(s)
    first = await n.submit(s)
    t3 = asyncio.create_task(n.submit(end("RACE", 3, 10)))       # seq 2 missing -> timer armed
    await asyncio.sleep(0.45)                                     # timer fires at 0.5 s ...
    t2 = asyncio.create_task(n.submit(rules_update("RACE", 2, 5, [("R-SMALL", 5, T_SMALL)])))  # ... mid-compile
    r2, r3 = await asyncio.wait_for(asyncio.gather(t2, t3), 5)
    ok = (first == (200, ACK) and r2 == (200, ACK) and r3 == (200, ACK)
          and sorted(n.stored) == [1, 2, 3] and n.next_seq == 4)
    print("PASS" if ok else "FAIL", "gap timer during slow compile:", r2, r3, sorted(n.stored), n.next_seq)
    return ok


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main_async()) else 1)
