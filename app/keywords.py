"""Keyword table from Night Watch Rule Language §2: event fields, built-in facts, features."""

OUT4 = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")

EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out", "event.customer.home_geo",
    "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method",
    "event.beneficiary.account_id", "event.beneficiary.bank", "event.beneficiary.name",
    "event.ref_seq", "event.verdict",
}

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

# key name -> how to read it from an event
KEYS = {
    "account": ("account_id",),
    "customer": ("customer", "id"),
    "card": ("card_id",),
    "device": ("device_id",),
    "payee": ("counterparty", "account_id"),
}


def _f(types, key, agg, window=None, include_current=False, field=None, filt=None, empty=0):
    return {"types": tuple(types), "key": key, "agg": agg, "window": window,
            "include_current": include_current, "field": field, "filter": filt, "empty": empty}


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


def _big(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a >= 10000


def _small(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a <= 100


def _new_payee(e):
    cp = e.get("counterparty")
    return not isinstance(cp, dict) or cp.get("first_seen") is None


FEATURES = {
    "f.agents_90m": _f(["MFS_CASHOUT"], "account", "distinct", 90, True, field=("agent_id",)),
    "f.bills_20m": _f(["BILL_PAY"], "account", "count", 20),
    "f.card_30m": _f(["CARD_TXN"], "card", "count", 30),
    "f.card_cnt_5m": _f(["CARD_TXN"], "card", "count", 5),
    "f.card_count_10m": _f(["CARD_TXN"], "card", "count", 10),
    "f.card_max_120m": _f(["CARD_TXN"], "card", "max", 120, True, field=("amount",), empty=None),
    "f.card_max_30m": _f(["CARD_TXN"], "card", "max", 30, field=("amount",), empty=None),
    "f.card_txn_15m": _f(["CARD_TXN"], "card", "count", 15),
    "f.cash_count_60m": _f(["MFS_CASHOUT"], "customer", "count", 60),
    "f.cash_max_45m": _f(["MFS_CASHOUT"], "account", "max", 45, field=("amount",), empty=None),
    "f.cashouts_10m": _f(["MFS_CASHOUT"], "account", "count", 10),
    "f.cp_senders_30m": _f(["TRANSFER"], "payee", "distinct", 30, True, field=("account_id",)),
    "f.cust_amt_60m": _f(["TRANSFER", "LOGIN"], "customer", "sum", 60, field=("amount",)),
    "f.dev_big_60m": _f(["TRANSFER", "MFS_CASHOUT"], "device", "count", 60, filt=_big),
    "f.dev_fail_30m": _f(["LOGIN"], "device", "count", 30, filt=_failed),
    "f.dev_people_60m": _f(["LOGIN", "TRANSFER"], "device", "distinct", 60, field=("customer", "id")),
    "f.devices_60m": _f(["LOGIN"], "customer", "distinct", 60, field=("device_id",)),
    "f.failed_25m": _f(["LOGIN"], "customer", "count", 25, filt=_failed),
    "f.last_memo": _f(["TRANSFER"], "account", "latest", field=("memo",), empty=None),
    "f.last_out_memo": _f(["TRANSFER", "MFS_CASHOUT"], "account", "latest", field=("memo",), empty=None),
    "f.last_reset_method": _f(["PASSWORD_RESET"], "customer", "latest", field=("method",), empty=None),
    "f.mins_since_device_change": _f(["DEVICE_CHANGE"], "customer", "mins_since", empty=None),
    "f.mins_since_fail": _f(["LOGIN"], "customer", "mins_since", filt=_failed, empty=None),
    "f.mins_since_login": _f(["LOGIN"], "customer", "mins_since", filt=_succeeded, empty=None),
    "f.mins_since_out": _f(OUT4, "account", "mins_since", empty=None),
    "f.mins_since_reset": _f(["PASSWORD_RESET"], "customer", "mins_since", empty=None),
    "f.mins_since_sim_swap": _f(["SIM_SWAP"], "customer", "mins_since", empty=None),
    "f.new_device": _f(["DEVICE_CHANGE"], "customer", "latest", field=("new_device_id",), empty=None),
    "f.out_cnt_60m": _f(OUT4, "account", "count", 60),
    "f.out_new_sum_90m": _f(["TRANSFER"], "account", "sum", 90, field=("amount",), filt=_new_payee),
    "f.out_sum_30m_inc": _f(OUT4, "account", "sum", 30, True, field=("amount",)),
    "f.payers_60m": _f(["TRANSFER"], "payee", "distinct", 60, field=("account_id",)),
    "f.senders_15m": _f(["TRANSFER"], "payee", "distinct", 15, True, field=("account_id",)),
    "f.senders_to_cp_60m": _f(["TRANSFER"], "payee", "distinct", 60, True, field=("account_id",)),
    "f.small_card_10m": _f(["CARD_TXN"], "card", "count", 10, filt=_small),
    "f.tr_max_60m": _f(["TRANSFER"], "account", "max", 60, field=("amount",), empty=None),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = _f(["LOGIN"], "customer", "count", _n, filt=_failed)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = _f(OUT4, "account", "count", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = _f(OUT4, "account", "sum", _n, field=("amount",))

KNOWN_FACTS = EVENT_FIELDS | BUILTINS | set(FEATURES)
