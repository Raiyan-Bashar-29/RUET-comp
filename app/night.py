"""One simulated night: sequencer (ordering, duplicates, gaps) + bank state + decision pipeline."""
import asyncio
import copy
import json

from . import compiler
from .rules import fact_value, parse_ts, run_rules
from .validate import BENEFICIARY, COUNTERPARTY, CUSTOMER, MERCHANT, MONEY_IN, MONEY_OUT, TYPES

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

NESTED = {"customer": CUSTOMER, "counterparty": COUNTERPARTY, "beneficiary": BENEFICIARY, "merchant": MERCHANT}
CONFIG_KEYS = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")
ACCOUNT_KEYS = ("account_id", "customer_id", "balance")


def canon(ev):
    """Payload identity for duplicate detection, built only from the fields the Problem Statement
    lists for this type (§7). received_at is left out (no step uses it, and each delivery is
    stamped on arrival), and so are unlisted fields, which §7.2 says to ignore."""
    keep = {k: ev.get(k) for k in ("session_id", "seq", "type", "ts")}
    for k in TYPES.get(ev.get("type"), {}):
        if k not in ev or (k == "memo" and ev[k] is None):  # memo: absent and null are the same
            continue
        v = ev[k]
        if k in NESTED and isinstance(v, dict):
            v = {sk: v[sk] for sk in NESTED[k] if sk in v}
        elif k == "config" and isinstance(v, dict):
            v = {ck: v.get(ck) for ck in CONFIG_KEYS}
            if isinstance(v["accounts"], list):
                v["accounts"] = [{ak: a.get(ak) for ak in ACCOUNT_KEYS} if isinstance(a, dict) else a
                                 for a in v["accounts"]]
        keep[k] = v
    return json.dumps(keep, sort_keys=True, ensure_ascii=False)


class Night:
    def __init__(self, start_event):
        cfg = start_event["config"]
        self.session_id = start_event["session_id"]
        self.config = cfg
        self.gap_s = cfg["gap_timeout_ms"] / 1000.0
        self.capacity = cfg["hold_capacity_per_hour"]
        self.accounts = {a["account_id"]: a for a in cfg["accounts"]}
        self.avail = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen = set()
        self.holds = {}            # seq -> {account_id, amount, to, open}
        self.hold_used = {}        # "YYYY-MM-DDTHH" -> count
        self.confirmed_fraud = set()
        self.history = []          # (event, ts) in seq order
        self.ruleset = {"default": cfg["rules"]["default"], "rules": [], "reads": []}
        # sequencer
        self.next_seq = start_event["seq"]
        self.stored = {}           # seq -> (canon, status, body)
        self.pending = {}          # seq -> (canon, event, future)
        self.lock = asyncio.Lock()
        self.timer = None

    # ------------- bank helpers -------------
    def available(self, acct):
        return self.avail[acct]

    # ------------- sequencer -------------
    async def submit(self, ev):
        seq = ev["seq"]
        c = canon(ev)
        if seq in self.stored:
            sc, status, body = self.stored[seq]
            if sc != c:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return status, copy.deepcopy(body)
        if seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}
        if seq in self.pending:
            pc, _, fut = self.pending[seq]
            if pc != c:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            status, body = await asyncio.shield(fut)
            return status, copy.deepcopy(body)
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = (c, ev, fut)
        await self._drain()
        status, body = await asyncio.shield(fut)
        return status, copy.deepcopy(body)

    async def _drain(self):
        async with self.lock:
            progressed = False
            while self.next_seq in self.pending:
                seq = self.next_seq
                c, ev, fut = self.pending.pop(seq)
                try:
                    status, body = await self._process(ev)
                except Exception as e:  # never leave a request hanging
                    status, body = 500, {"error": f"INTERNAL: {e}"}
                self.stored[seq] = (c, status, body)
                if not fut.done():
                    fut.set_result((status, body))
                self.next_seq = seq + 1
                progressed = True
            self._arm_timer(progressed)

    def _arm_timer(self, progressed):
        if not self.pending:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            return
        if self.timer is None or progressed or self.timer.done():
            if self.timer:
                self.timer.cancel()
            self.timer = asyncio.get_running_loop().create_task(self._gap_wait(self.next_seq))

    async def _gap_wait(self, waiting_for):
        try:
            await asyncio.sleep(self.gap_s)
        except asyncio.CancelledError:
            return
        # Change the sequencer only under the lock: a drain may be mid-way through a slow
        # ruleset compile, and next_seq must not move under it.
        async with self.lock:
            if not (self.next_seq == waiting_for and self.pending and waiting_for not in self.pending):
                return  # the missing event arrived (or a drain re-armed the timer) meanwhile
            # give up every missing slot before the lowest pending seq
            self.next_seq = min(self.pending)
            self.timer = None
        await self._drain()

    # ------------- processing -------------
    async def _process(self, ev):
        t = ev["type"]
        ts = parse_ts(ev["ts"])
        if t == "SESSION_START":
            status, body = await self._install(ev["config"]["rules"])
        elif t == "RULES_UPDATE":
            status, body = await self._install(ev["rules"])
        elif t in MONEY_IN:
            body = self._money_in(ev)
            status = 200
        elif t in MONEY_OUT:
            body = self._money_out(ev, ts)
            status = 200
        elif t == "ANALYST_VERDICT":
            self._verdict(ev)
            status, body = 200, dict(ACK)
        else:
            status, body = 200, dict(ACK)
        self.history.append((ev, ts))
        return status, body

    async def _install(self, rs):
        try:
            self.ruleset = await compiler.compile_ruleset(rs)
            return 200, dict(ACK)
        except compiler.CompileError:
            return 422, {"error": "COMPILATION_FAILED"}

    def _money_in(self, ev):
        acct = ev["account_id"]
        self.avail[acct] += ev["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": self.avail[acct], "facts": {},
                "explanation": f"Incoming {ev['type']} of {ev['amount']} credited to {acct}."}

    def _money_out(self, ev, ts):
        acct = ev["account_id"]
        amt = ev["amount"]
        if acct in self.frozen:
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": self.avail[acct], "facts": {},
                    "explanation": f"DECLINE: account {acct} is frozen."}
        if self.avail[acct] < amt:
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                    "actions": [], "balance_after": self.avail[acct], "facts": {},
                    "explanation": f"DECLINE: available {self.avail[acct]} is lower than {amt}."}
        cache = {}

        def getfact(name):
            return fact_value(name, ev, ts, self.history, self, cache)

        rs = self.ruleset
        decision, reasons, matched = run_rules(rs, getfact)
        facts = {name: getfact(name) for name in rs["reads"]}
        matched_ids = [r["id"] for r in matched]

        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hold_used.get(hour, 0) >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_used[hour] = self.hold_used.get(hour, 0) + 1
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze")
                                         for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        to = None
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
            to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            self.avail[acct] -= amt
            if to is not None:
                self.avail[to] += amt
        elif decision == "HOLD":
            self.avail[acct] -= amt
            self.holds[ev["seq"]] = {"account_id": acct, "amount": amt, "to": to, "open": True}

        fact_txt = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        if matched_ids:
            why = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})"
        else:
            why = f"{decision} by default ruleset outcome ({', '.join(reasons)})"
        explanation = why + (f"; facts: {fact_txt}." if fact_txt else ".")
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": self.avail[acct], "facts": facts,
                "explanation": explanation}

    def _verdict(self, ev):
        ref = ev["ref_seq"]
        hold = self.holds.get(ref)
        if hold and hold["open"]:
            hold["open"] = False
            if ev["verdict"] == "FRAUD":
                self.avail[hold["account_id"]] += hold["amount"]      # released
            elif hold["to"] is not None:
                self.avail[hold["to"]] += hold["amount"]              # captured + internal credit
        if ev["verdict"] == "FRAUD":
            for e, _ in self.history:
                if e.get("seq") == ref and e.get("type") == "TRANSFER":
                    self.confirmed_fraud.add(e["counterparty"]["account_id"])
                    break
