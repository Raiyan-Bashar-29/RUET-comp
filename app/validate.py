"""Request validation (Problem Statement §7, §8.4). Returns an error code or None."""
import re
from datetime import datetime

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}

MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _ts_ok(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%dT%H:%M:%S%z")
        return True
    except ValueError:
        return False


def _date_ok(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


# field kinds: str, int, posint, nonnegint, bool, ts, enum(set), obj(schema), any_obj, array
def S(): return ("str",)
def I(): return ("int",)
def P(): return ("posint",)
def B(): return ("bool",)
def T(): return ("ts",)
def E(vals): return ("enum", vals)
def O(schema): return ("obj", schema)


CUSTOMER = {
    "id": S(), "segment": E(SEGMENTS), "age_band": E(AGE_BANDS),
    "account_age_days": I(), "last_active_days": I(), "avg_monthly_out": I(), "home_geo": S(),
}
COUNTERPARTY = {"account_id": S(), "bank": S(), "name": S(), "first_seen": ("date_or_null",)}
BENEFICIARY = {"account_id": S(), "bank": S(), "name": S()}
MERCHANT = {"id": S(), "category": S(), "country": S()}

TYPES = {
    "ANALYST_VERDICT": {"ref_seq": I(), "verdict": E(VERDICTS)},
    "BENEFICIARY_ADD": {"customer": O(CUSTOMER), "beneficiary": O(BENEFICIARY)},
    "BILL_PAY": {"customer": O(CUSTOMER), "account_id": S(), "amount": P(), "biller_category": S()},
    "CARD_TXN": {"customer": O(CUSTOMER), "account_id": S(), "amount": P(), "card_id": S(),
                 "merchant": O(MERCHANT), "entry_mode": E(ENTRY_MODES)},
    "DEVICE_CHANGE": {"customer": O(CUSTOMER), "old_device_id": S(), "new_device_id": S()},
    "LOGIN": {"customer": O(CUSTOMER), "device_id": S(), "geo": S(), "success": B()},
    "MFS_CASHOUT": {"customer": O(CUSTOMER), "account_id": S(), "amount": P(), "agent_id": S(),
                    "geo": S(), "memo": ("opt_str",)},
    "PASSWORD_RESET": {"customer": O(CUSTOMER), "device_id": S(), "method": S()},
    "REMITTANCE_IN": {"customer": O(CUSTOMER), "account_id": S(), "amount": P(), "source_country": S()},
    "RULES_UPDATE": {"rules": ("ruleset",)},
    "SALARY_CREDIT": {"customer": O(CUSTOMER), "account_id": S(), "amount": P(), "source": S()},
    "SESSION_END": {},
    "SESSION_START": {"config": ("config",)},
    "SIM_SWAP": {"customer": O(CUSTOMER)},
    "TRANSFER": {"customer": O(CUSTOMER), "account_id": S(), "amount": P(), "rail": E(RAILS),
                 "device_id": S(), "geo": S(), "counterparty": O(COUNTERPARTY), "memo": ("opt_str",)},
}


def _check_fields(obj, schema):
    # presence first (MISSING_FIELD), then types (INVALID_FIELD)
    for name, kind in schema.items():
        if kind[0] in ("opt_str",):
            continue
        if kind[0] == "date_or_null":
            if name not in obj:
                raise Invalid("MISSING_FIELD")
            continue
        if name not in obj or obj[name] is None:
            raise Invalid("MISSING_FIELD")
    for name, kind in schema.items():
        _check_value(obj.get(name), kind, name in obj)


def _check_value(v, kind, present):
    k = kind[0]
    if k == "str":
        ok = isinstance(v, str)
    elif k == "int":
        ok = is_int(v)
    elif k == "posint":
        ok = is_int(v) and v > 0
    elif k == "bool":
        ok = isinstance(v, bool)
    elif k == "ts":
        ok = _ts_ok(v)
    elif k == "enum":
        ok = isinstance(v, str) and v in kind[1]
    elif k == "opt_str":
        ok = (not present) or v is None or isinstance(v, str)
    elif k == "date_or_null":
        ok = v is None or _date_ok(v)
    elif k == "obj":
        if not isinstance(v, dict):
            raise Invalid("INVALID_FIELD")
        _check_fields(v, kind[1])
        ok = True
    elif k == "ruleset":
        ok = _ruleset_ok(v)
    elif k == "config":
        _check_config(v)
        ok = True
    else:
        ok = True
    if not ok:
        raise Invalid("INVALID_FIELD")


def _ruleset_ok(rs):
    if not isinstance(rs, dict):
        return False
    for f in ("default", "rules"):
        if f not in rs or rs[f] is None:
            raise Invalid("MISSING_FIELD")
    d = rs["default"]
    if not isinstance(d, dict) or not isinstance(rs["rules"], list):
        return False
    for r in rs["rules"]:
        if not isinstance(r, dict):
            return False
        for f in ("id", "priority", "enabled", "text"):
            if f not in r or r[f] is None:
                raise Invalid("MISSING_FIELD")
        if not (isinstance(r["id"], str) and is_int(r["priority"])
                and isinstance(r["enabled"], bool) and isinstance(r["text"], str)):
            return False
    return True


def _check_config(c):
    if not isinstance(c, dict):
        raise Invalid("INVALID_FIELD")
    req = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")
    for f in req:
        if f not in c or c[f] is None:
            raise Invalid("MISSING_FIELD")
    if not (_ts_ok(c["night_start"]) and _ts_ok(c["night_end"])):
        raise Invalid("INVALID_FIELD")
    if not (is_int(c["hold_capacity_per_hour"]) and c["hold_capacity_per_hour"] >= 0):
        raise Invalid("INVALID_FIELD")
    if not (is_int(c["gap_timeout_ms"]) and c["gap_timeout_ms"] >= 0):
        raise Invalid("INVALID_FIELD")
    if not isinstance(c["accounts"], list):
        raise Invalid("INVALID_FIELD")
    for a in c["accounts"]:
        if not isinstance(a, dict):
            raise Invalid("INVALID_FIELD")
        for f in ("account_id", "customer_id", "balance"):
            if f not in a or a[f] is None:
                raise Invalid("MISSING_FIELD")
        if not (isinstance(a["account_id"], str) and isinstance(a["customer_id"], str) and is_int(a["balance"])):
            raise Invalid("INVALID_FIELD")
    if not _ruleset_ok(c["rules"]):
        raise Invalid("INVALID_FIELD")


def validate_shape(ev):
    """Structural checks that need no session state."""
    if not isinstance(ev, dict):
        raise Invalid("MALFORMED_JSON")
    for f in ("session_id", "seq", "type", "ts", "received_at"):
        if f not in ev or ev[f] is None:
            raise Invalid("MISSING_FIELD")
    if not isinstance(ev["type"], str) or ev["type"] not in TYPES:
        raise Invalid("UNKNOWN_TYPE")
    if not isinstance(ev["session_id"], str):
        raise Invalid("INVALID_FIELD")
    if not is_int(ev["seq"]) or ev["seq"] < 1:
        raise Invalid("INVALID_FIELD")
    if not _ts_ok(ev["ts"]) or not _ts_ok(ev["received_at"]):
        raise Invalid("INVALID_FIELD")
    _check_fields(ev, TYPES[ev["type"]])


def validate_accounts(ev, accounts):
    t = ev["type"]
    if t in MONEY_IN or t in MONEY_OUT:
        if ev["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
        if t == "TRANSFER" and ev["rail"] == "INTERNAL":
            if ev["counterparty"]["account_id"] not in accounts:
                raise Invalid("UNKNOWN_ACCOUNT")
