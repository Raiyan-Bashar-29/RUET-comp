"""Starts the real server in a subprocess and talks to it over HTTP."""
import asyncio
import os
import subprocess
import sys
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.abspath(os.path.join(HERE, ".."))
PORT = int(os.environ.get("NW_TEST_PORT", "8765"))
BASE = os.environ.get("NW_BASE_URL", f"http://127.0.0.1:{PORT}")


class Server:
    def __enter__(self):
        if os.environ.get("NW_BASE_URL"):
            self.proc = None
            return self
        env = dict(os.environ)
        env.setdefault("NW_RULE_FIXTURES", os.path.join(HERE, "fixtures.json"))
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
            cwd=APP_DIR, env=env)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if httpx.get(f"{BASE}/health", timeout=1).status_code == 200:
                    return self
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError("server did not start")

    def __exit__(self, *a):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)


async def post(client, event):
    r = await client.post(f"{BASE}/decide", json=event, timeout=10)
    try:
        body = r.json()
    except ValueError:
        body = {"_raw": r.text}
    return r.status_code, body


async def post_raw(client, data):
    r = await client.post(f"{BASE}/decide", content=data, headers={"content-type": "application/json"}, timeout=10)
    return r.status_code, r.json()


GRADED = ("decision", "reason_codes", "matched_rules", "actions")


def diff(expected_status, expected_body, status, body):
    """Field-by-field comparison of graded fields. Returns list of problems."""
    probs = []
    if status != expected_status:
        probs.append(f"status {status} != {expected_status}")
    if "error" in expected_body:
        if body.get("error") != expected_body["error"]:
            probs.append(f"error {body.get('error')} != {expected_body['error']}")
        return probs
    for k in GRADED:
        if body.get(k) != expected_body.get(k):
            probs.append(f"{k} {body.get(k)} != {expected_body.get(k)}")
    if expected_body.get("balance_after") is not None and body.get("balance_after") != expected_body["balance_after"]:
        probs.append(f"balance_after {body.get('balance_after')} != {expected_body['balance_after']}")
    for k, v in (expected_body.get("facts") or {}).items():
        got = (body.get("facts") or {}).get(k, "<absent>")
        if got != v or type(got) is not type(v):
            probs.append(f"facts[{k}] {got!r} != {v!r}")
    return probs


class Results:
    def __init__(self):
        self.rows = []

    def check(self, name, ok, detail=""):
        self.rows.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))

    @property
    def failed(self):
        return [r for r in self.rows if not r[1]]
