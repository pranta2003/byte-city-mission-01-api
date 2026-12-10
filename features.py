from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

DHAKA_TZ = timezone(timedelta(hours=6))

MONEY_OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def parse_ts(ts_str: str) -> datetime:
    return datetime.fromisoformat(ts_str)


def get_path(obj: Any, dotted_path: str) -> Any:
    """Resolve dotted path on a dict. Returns None if absent or null."""
    cur = obj
    for part in dotted_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    return cur


def get_event_field(event: Dict[str, Any], fact_name: str) -> Any:
    """Resolve event.<path>."""
    if not fact_name.startswith("event."):
        return None
    return get_path(event, fact_name[6:])


def _in_window(past_ts: datetime, cur_ts: datetime, minutes: int) -> bool:
    diff_sec = (cur_ts - past_ts).total_seconds()
    return 0 <= diff_sec <= minutes * 60


def _mins_since(past_ts: datetime, cur_ts: datetime) -> int:
    return int((cur_ts - past_ts).total_seconds() // 60)


def _distinct_count(values: List[Any]) -> int:
    # "(values of different types differ)" -> (type(v), v)
    return len({(type(v), v) for v in values if v is not None})


def compute_fact(
    fact_name: str,
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
    available_balance: int,
    confirmed_fraud_payees: Set[str],
) -> Any:
    etype = event.get("type")
    cur_ts = parse_ts(event["ts"])

    # --- Built-in facts ---
    if fact_name == "account.balance":
        return available_balance if etype in MONEY_OUT_TYPES else None

    if fact_name == "txn.hour":
        return cur_ts.astimezone(DHAKA_TZ).hour if etype in MONEY_OUT_TYPES else None

    if fact_name == "txn.geo_is_home":
        if etype not in MONEY_OUT_TYPES:
            return None
        geo = event.get("geo")
        home_geo = get_path(event, "customer.home_geo")
        if geo is None or home_geo is None:
            return None
        return geo == home_geo

    if fact_name == "txn.amount_pct_of_monthly_avg":
        if etype not in MONEY_OUT_TYPES:
            return None
        amount = event.get("amount")
        avg_out = get_path(event, "customer.avg_monthly_out")
        if amount is None or avg_out is None:
            return None
        return (amount * 100) // max(1, avg_out)

    if fact_name == "counterparty.is_new":
        if etype != "TRANSFER":
            return None
        return get_path(event, "counterparty.first_seen") is None

    if fact_name == "counterparty.first_seen_days":
        if etype != "TRANSFER":
            return None
        fs = get_path(event, "counterparty.first_seen")
        if fs is None:
            return None
        fs_date = datetime.strptime(fs, "%Y-%m-%d").date()
        cur_date = cur_ts.astimezone(DHAKA_TZ).date()
        return (cur_date - fs_date).days

    if fact_name == "counterparty.confirmed_fraud":
        if etype != "TRANSFER":
            return None
        cp_acc = get_path(event, "counterparty.account_id")
        return cp_acc in confirmed_fraud_payees

    if fact_name == "counterparty.mins_since_beneficiary_add":
        if etype != "TRANSFER":
            return None
        cust_id = get_path(event, "customer.id")
        cp_acc = get_path(event, "counterparty.account_id")
        if cust_id is None or cp_acc is None:
            return None
        latest_ts = None
        for h in history:
            if h.get("type") == "BENEFICIARY_ADD":
                if get_path(h, "customer.id") == cust_id and get_path(h, "beneficiary.account_id") == cp_acc:
                    latest_ts = parse_ts(h["ts"])
        return _mins_since(latest_ts, cur_ts) if latest_ts is not None else None

    # --- Features f.* ---
    if not fact_name.startswith("f."):
        return None

    acc_id = event.get("account_id")
    cust_id = get_path(event, "customer.id")
    card_id = event.get("card_id")
    dev_id = event.get("device_id")
    cp_acc = get_path(event, "counterparty.account_id")

    # 1. f.agents_90m (MFS_CASHOUT, same account_id, 90m, current counts, 0 if none)
    if fact_name == "f.agents_90m":
        if acc_id is None:
            return None
        vals = []
        for h in history:
            if h.get("type") == "MFS_CASHOUT" and h.get("account_id") == acc_id:
                if _in_window(parse_ts(h["ts"]), cur_ts, 90):
                    vals.append(h.get("agent_id"))
        if etype == "MFS_CASHOUT":
            vals.append(event.get("agent_id"))
        return _distinct_count(vals)

    # 2. f.bills_20m (BILL_PAY, same account_id, 20m, current does not count, 0 if none)
    if fact_name == "f.bills_20m":
        if acc_id is None:
            return None
        return sum(
            1 for h in history
            if h.get("type") == "BILL_PAY" and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 20)
        )

    # 3. Card counts: f.card_cnt_5m, f.card_count_10m, f.card_txn_15m, f.card_30m
    card_count_windows = {
        "f.card_cnt_5m": 5,
        "f.card_count_10m": 10,
        "f.card_txn_15m": 15,
        "f.card_30m": 30,
    }
    if fact_name in card_count_windows:
        if card_id is None:
            return None
        w = card_count_windows[fact_name]
        return sum(
            1 for h in history
            if h.get("type") == "CARD_TXN" and h.get("card_id") == card_id
            and _in_window(parse_ts(h["ts"]), cur_ts, w)
        )

    # 4. f.card_max_120m (current counts), f.card_max_30m (current does not count)
    if fact_name == "f.card_max_120m":
        if card_id is None:
            return None
        vals = [
            h.get("amount") for h in history
            if h.get("type") == "CARD_TXN" and h.get("card_id") == card_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 120)
            and h.get("amount") is not None
        ]
        if etype == "CARD_TXN" and event.get("amount") is not None:
            vals.append(event.get("amount"))
        return max(vals) if vals else None

    if fact_name == "f.card_max_30m":
        if card_id is None:
            return None
        vals = [
            h.get("amount") for h in history
            if h.get("type") == "CARD_TXN" and h.get("card_id") == card_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 30)
            and h.get("amount") is not None
        ]
        return max(vals) if vals else None

    # 5. f.cash_count_60m (MFS_CASHOUT, same customer.id, 60m, current does not count, 0 if none)
    if fact_name == "f.cash_count_60m":
        if cust_id is None:
            return None
        return sum(
            1 for h in history
            if h.get("type") == "MFS_CASHOUT" and get_path(h, "customer.id") == cust_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 60)
        )

    # 6. f.cash_max_45m (MFS_CASHOUT, same account_id, 45m, current does not count, Missing if none)
    if fact_name == "f.cash_max_45m":
        if acc_id is None:
            return None
        vals = [
            h.get("amount") for h in history
            if h.get("type") == "MFS_CASHOUT" and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 45)
            and h.get("amount") is not None
        ]
        return max(vals) if vals else None

    # 7. f.cashouts_10m (MFS_CASHOUT, same account_id, 10m, current does not count, 0 if none)
    if fact_name == "f.cashouts_10m":
        if acc_id is None:
            return None
        return sum(
            1 for h in history
            if h.get("type") == "MFS_CASHOUT" and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 10)
        )

    # 8. Payee distinct senders
    # f.cp_senders_30m (current counts), f.senders_15m (current counts), f.senders_to_cp_60m (current counts), f.payers_60m (current does NOT count)
    if fact_name in ("f.cp_senders_30m", "f.senders_15m", "f.senders_to_cp_60m", "f.payers_60m"):
        if cp_acc is None:
            return None
        w = {"f.cp_senders_30m": 30, "f.senders_15m": 15, "f.senders_to_cp_60m": 60, "f.payers_60m": 60}[fact_name]
        inc_cur = fact_name != "f.payers_60m"
        vals = [
            h.get("account_id") for h in history
            if h.get("type") == "TRANSFER" and get_path(h, "counterparty.account_id") == cp_acc
            and _in_window(parse_ts(h["ts"]), cur_ts, w)
        ]
        if inc_cur and etype == "TRANSFER":
            vals.append(acc_id)
        return _distinct_count(vals)

    # 9. f.cust_amt_60m (TRANSFER, LOGIN, same customer.id, 60m, current does not count, 0 if none)
    if fact_name == "f.cust_amt_60m":
        if cust_id is None:
            return None
        return sum(
            h.get("amount") for h in history
            if h.get("type") in ("TRANSFER", "LOGIN") and get_path(h, "customer.id") == cust_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 60)
            and h.get("amount") is not None
        )

    # 10. f.dev_big_60m (TRANSFER, MFS_CASHOUT, same device_id, amount >= 10000, 60m, current does not count, 0 if none)
    if fact_name == "f.dev_big_60m":
        if dev_id is None:
            return None
        return sum(
            1 for h in history
            if h.get("type") in ("TRANSFER", "MFS_CASHOUT") and h.get("device_id") == dev_id
            and isinstance(h.get("amount"), int) and h.get("amount") >= 10000
            and _in_window(parse_ts(h["ts"]), cur_ts, 60)
        )

    # 11. f.dev_fail_30m (LOGIN, same device_id, success == false, 30m, current does not count, 0 if none)
    if fact_name == "f.dev_fail_30m":
        if dev_id is None:
            return None
        return sum(
            1 for h in history
            if h.get("type") == "LOGIN" and h.get("device_id") == dev_id
            and h.get("success") is False
            and _in_window(parse_ts(h["ts"]), cur_ts, 30)
        )

    # 12. f.dev_people_60m (LOGIN, TRANSFER, same device_id, distinct customer.id, 60m, current does not count, 0 if none)
    if fact_name == "f.dev_people_60m":
        if dev_id is None:
            return None
        vals = [
            get_path(h, "customer.id") for h in history
            if h.get("type") in ("LOGIN", "TRANSFER") and h.get("device_id") == dev_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 60)
        ]
        return _distinct_count(vals)

    # 13. f.devices_60m (LOGIN, same customer.id, distinct device_id, 60m, current does not count, 0 if none)
    if fact_name == "f.devices_60m":
        if cust_id is None:
            return None
        vals = [
            h.get("device_id") for h in history
            if h.get("type") == "LOGIN" and get_path(h, "customer.id") == cust_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 60)
        ]
        return _distinct_count(vals)

    # 14. Failed logins: f.failed_25m, f.failed_logins_{20,30,45,60}m
    failed_login_windows = {
        "f.failed_25m": 25,
        "f.failed_logins_20m": 20,
        "f.failed_logins_30m": 30,
        "f.failed_logins_45m": 45,
        "f.failed_logins_60m": 60,
    }
    if fact_name in failed_login_windows:
        if cust_id is None:
            return None
        w = failed_login_windows[fact_name]
        return sum(
            1 for h in history
            if h.get("type") == "LOGIN" and get_path(h, "customer.id") == cust_id
            and h.get("success") is False
            and _in_window(parse_ts(h["ts"]), cur_ts, w)
        )

    # 15. Latest values: f.last_memo, f.last_out_memo, f.last_reset_method, f.new_device
    if fact_name == "f.last_memo":
        if acc_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "TRANSFER" and h.get("account_id") == acc_id:
                return h.get("memo")
        return None

    if fact_name == "f.last_out_memo":
        if acc_id is None:
            return None
        for h in reversed(history):
            if h.get("type") in ("TRANSFER", "MFS_CASHOUT") and h.get("account_id") == acc_id:
                return h.get("memo")
        return None

    if fact_name == "f.last_reset_method":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "PASSWORD_RESET" and get_path(h, "customer.id") == cust_id:
                return h.get("method")
        return None

    if fact_name == "f.new_device":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "DEVICE_CHANGE" and get_path(h, "customer.id") == cust_id:
                return h.get("new_device_id")
        return None

    # 16. Mins since: device_change, fail, login, out, reset, sim_swap
    if fact_name == "f.mins_since_device_change":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "DEVICE_CHANGE" and get_path(h, "customer.id") == cust_id:
                return _mins_since(parse_ts(h["ts"]), cur_ts)
        return None

    if fact_name == "f.mins_since_fail":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "LOGIN" and get_path(h, "customer.id") == cust_id and h.get("success") is False:
                return _mins_since(parse_ts(h["ts"]), cur_ts)
        return None

    if fact_name == "f.mins_since_login":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "LOGIN" and get_path(h, "customer.id") == cust_id and h.get("success") is True:
                return _mins_since(parse_ts(h["ts"]), cur_ts)
        return None

    if fact_name == "f.mins_since_out":
        if acc_id is None:
            return None
        for h in reversed(history):
            if h.get("type") in MONEY_OUT_TYPES and h.get("account_id") == acc_id:
                return _mins_since(parse_ts(h["ts"]), cur_ts)
        return None

    if fact_name == "f.mins_since_reset":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "PASSWORD_RESET" and get_path(h, "customer.id") == cust_id:
                return _mins_since(parse_ts(h["ts"]), cur_ts)
        return None

    if fact_name == "f.mins_since_sim_swap":
        if cust_id is None:
            return None
        for h in reversed(history):
            if h.get("type") == "SIM_SWAP" and get_path(h, "customer.id") == cust_id:
                return _mins_since(parse_ts(h["ts"]), cur_ts)
        return None

    # 17. Outgoing counts: f.out_cnt_60m, f.out_count_{10,15,20,25,30}m
    out_count_windows = {
        "f.out_count_10m": 10,
        "f.out_count_15m": 15,
        "f.out_count_20m": 20,
        "f.out_count_25m": 25,
        "f.out_count_30m": 30,
        "f.out_cnt_60m": 60,
    }
    if fact_name in out_count_windows:
        if acc_id is None:
            return None
        w = out_count_windows[fact_name]
        return sum(
            1 for h in history
            if h.get("type") in MONEY_OUT_TYPES and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, w)
        )

    # 18. f.out_new_sum_90m (TRANSFER, same account_id, counterparty.first_seen is None, 90m, current does not count, 0 if none)
    if fact_name == "f.out_new_sum_90m":
        if acc_id is None:
            return None
        return sum(
            h.get("amount") for h in history
            if h.get("type") == "TRANSFER" and h.get("account_id") == acc_id
            and get_path(h, "counterparty.first_seen") is None
            and _in_window(parse_ts(h["ts"]), cur_ts, 90)
            and h.get("amount") is not None
        )

    # 19. f.out_sum_30m_inc (current counts) & f.out_sum_{15,30,60,90}m (current does not count)
    if fact_name == "f.out_sum_30m_inc":
        if acc_id is None:
            return None
        total = sum(
            h.get("amount") for h in history
            if h.get("type") in MONEY_OUT_TYPES and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 30)
            and h.get("amount") is not None
        )
        if etype in MONEY_OUT_TYPES and event.get("amount") is not None:
            total += event.get("amount")
        return total

    out_sum_windows = {
        "f.out_sum_15m": 15,
        "f.out_sum_30m": 30,
        "f.out_sum_60m": 60,
        "f.out_sum_90m": 90,
    }
    if fact_name in out_sum_windows:
        if acc_id is None:
            return None
        w = out_sum_windows[fact_name]
        return sum(
            h.get("amount") for h in history
            if h.get("type") in MONEY_OUT_TYPES and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, w)
            and h.get("amount") is not None
        )

    # 20. f.small_card_10m (CARD_TXN, same card_id, amount <= 100, 10m, current does not count, 0 if none)
    if fact_name == "f.small_card_10m":
        if card_id is None:
            return None
        return sum(
            1 for h in history
            if h.get("type") == "CARD_TXN" and h.get("card_id") == card_id
            and isinstance(h.get("amount"), int) and h.get("amount") <= 100
            and _in_window(parse_ts(h["ts"]), cur_ts, 10)
        )

    # 21. f.tr_max_60m (TRANSFER, same account_id, 60m, current does not count, Missing if none)
    if fact_name == "f.tr_max_60m":
        if acc_id is None:
            return None
        vals = [
            h.get("amount") for h in history
            if h.get("type") == "TRANSFER" and h.get("account_id") == acc_id
            and _in_window(parse_ts(h["ts"]), cur_ts, 60)
            and h.get("amount") is not None
        ]
        return max(vals) if vals else None

    return None
