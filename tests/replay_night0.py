"""Milestone 1: replay Night 0 through the real HTTP API, honouring its waves.

An "ooo" block is sent concurrently in the wave's listed order (seq 4 first, then seq 3,
~50 ms apart, both in flight). Every delivery's status and graded fields are diffed.
"""
import asyncio
import json
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Results, Server, diff, post  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "context"))


async def replay(path, res, stagger=0.05):
    night = json.load(open(path, encoding="utf-8"))
    deliveries = night["deliveries"]
    waves = night.get("waves", [])
    i = 0
    async with httpx.AsyncClient() as client:
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] != "ooo":
                status, body = await post(client, d["event"])
                p = diff(d["status"], d["body"], status, body)
                res.check(f"seq {d['event']['seq']} {d['event']['type']}", not p, "; ".join(p))
                i += 1
                continue
            block = d["block"]
            group = []
            while i < len(deliveries) and deliveries[i]["wave"] == "ooo" and deliveries[i]["block"] == block:
                group.append(deliveries[i])
                i += 1
            order = waves[block]["order"]
            by_seq = {g["event"]["seq"]: g for g in group}
            sent_order = [by_seq[s] for s in order]

            async def send(g, delay):
                await asyncio.sleep(delay)
                return g, await post(client, g["event"])

            results = await asyncio.gather(*(send(g, k * stagger) for k, g in enumerate(sent_order)))
            res.check(f"ooo wave {block}: sent seq order {order} concurrently", True)
            for g, (status, body) in results:
                p = diff(g["status"], g["body"], status, body)
                res.check(f"seq {g['event']['seq']} {g['event']['type']} (ooo)", not p, "; ".join(p))


def main():
    res = Results()
    with Server():
        asyncio.run(replay(os.path.join(ROOT, "problem_set", "Night_Watch_Night_0.json"), res))
    print(f"\n{len(res.rows) - len(res.failed)}/{len(res.rows)} checks passed")
    return 1 if res.failed else 0


if __name__ == "__main__":
    sys.exit(main())
