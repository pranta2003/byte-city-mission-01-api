import re
from datetime import datetime
from typing import Any, Dict, Optional

TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

VALID_EVENT_TYPES = {
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
}

MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

VALID_RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
VALID_ENTRY_MODES = {"ONLINE", "POS"}
VALID_VERDICTS = {"FRAUD", "LEGIT"}
VALID_SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
VALID_AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}

REQUIRED_FIELDS_BY_TYPE = {
    "ANALYST_VERDICT": ["ref_seq", "verdict"],
    "BENEFICIARY_ADD": ["customer", "beneficiary"],
    "BILL_PAY": ["customer", "account_id", "amount", "biller_category"],
    "CARD_TXN": ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"],
    "DEVICE_CHANGE": ["customer", "old_device_id", "new_device_id"],
    "LOGIN": ["customer", "device_id", "geo", "success"],
    "MFS_CASHOUT": ["customer", "account_id", "amount", "agent_id", "geo"],
    "PASSWORD_RESET": ["customer", "device_id", "method"],
    "REMITTANCE_IN": ["customer", "account_id", "amount", "source_country"],
    "RULES_UPDATE": ["rules"],
    "SALARY_CREDIT": ["customer", "account_id", "amount", "source"],
    "SESSION_END": [],
    "SESSION_START": ["config"],
    "SIM_SWAP": ["customer"],
    "TRANSFER": ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"],
}


class ValidationError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(code)


def is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_str(val: Any) -> bool:
    return isinstance(val, str)


def validate_ts(val: Any) -> None:
    if not is_str(val) or not TS_PATTERN.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        datetime.fromisoformat(val)
    except ValueError:
        raise ValidationError(400, "INVALID_FIELD")


def validate_date(val: Any) -> None:
    if not is_str(val) or not DATE_PATTERN.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        datetime.strptime(val, "%Y-%m-%d")
    except ValueError:
        raise ValidationError(400, "INVALID_FIELD")


def _require_present(obj: Dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD")
    return obj[key]


def _validate_customer(cust: Any) -> None:
    if not isinstance(cust, dict):
        raise ValidationError(400, "INVALID_FIELD")
    cid = _require_present(cust, "id")
    seg = _require_present(cust, "segment")
    age = _require_present(cust, "age_band")
    acc_age = _require_present(cust, "account_age_days")
    last_act = _require_present(cust, "last_active_days")
    avg_out = _require_present(cust, "avg_monthly_out")
    home_geo = _require_present(cust, "home_geo")

    if not is_str(cid) or not cid:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_str(seg) or seg not in VALID_SEGMENTS:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_str(age) or age not in VALID_AGE_BANDS:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_int(acc_age) or acc_age < 0:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_int(last_act) or last_act < 0:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_int(avg_out) or avg_out < 0:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_str(home_geo):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_counterparty(cp: Any) -> None:
    if not isinstance(cp, dict):
        raise ValidationError(400, "INVALID_FIELD")
    acc_id = _require_present(cp, "account_id")
    bank = _require_present(cp, "bank")
    name = _require_present(cp, "name")
    if "first_seen" not in cp:
        raise ValidationError(400, "MISSING_FIELD")
    first_seen = cp["first_seen"]

    if not is_str(acc_id) or not acc_id:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_str(bank) or not is_str(name):
        raise ValidationError(400, "INVALID_FIELD")
    if first_seen is not None:
        validate_date(first_seen)


def _validate_beneficiary(ben: Any) -> None:
    if not isinstance(ben, dict):
        raise ValidationError(400, "INVALID_FIELD")
    acc_id = _require_present(ben, "account_id")
    bank = _require_present(ben, "bank")
    name = _require_present(ben, "name")
    if not is_str(acc_id) or not acc_id or not is_str(bank) or not is_str(name):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_merchant(merch: Any) -> None:
    if not isinstance(merch, dict):
        raise ValidationError(400, "INVALID_FIELD")
    mid = _require_present(merch, "id")
    cat = _require_present(merch, "category")
    country = _require_present(merch, "country")
    if not is_str(mid) or not mid or not is_str(cat) or not is_str(country):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_config(cfg: Any) -> None:
    if not isinstance(cfg, dict):
        raise ValidationError(400, "INVALID_FIELD")
    ns = _require_present(cfg, "night_start")
    ne = _require_present(cfg, "night_end")
    cap = _require_present(cfg, "hold_capacity_per_hour")
    gap = _require_present(cfg, "gap_timeout_ms")
    accs = _require_present(cfg, "accounts")
    rules = _require_present(cfg, "rules")

    validate_ts(ns)
    validate_ts(ne)
    if not is_int(cap) or cap < 0:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_int(gap) or gap < 0:
        raise ValidationError(400, "INVALID_FIELD")
    if not isinstance(accs, list) or not isinstance(rules, dict):
        raise ValidationError(400, "INVALID_FIELD")
    for acc in accs:
        if not isinstance(acc, dict):
            raise ValidationError(400, "INVALID_FIELD")
        aid = _require_present(acc, "account_id")
        cid = _require_present(acc, "customer_id")
        bal = _require_present(acc, "balance")
        if not is_str(aid) or not is_str(cid) or not is_int(bal) or bal < 0:
            raise ValidationError(400, "INVALID_FIELD")


def validate_event(event: Any) -> None:
    if not isinstance(event, dict):
        raise ValidationError(400, "MALFORMED_JSON")

    # Envelope
    session_id = _require_present(event, "session_id")
    seq = _require_present(event, "seq")
    etype = _require_present(event, "type")
    ts = _require_present(event, "ts")
    received_at = _require_present(event, "received_at")

    if not is_str(session_id) or not session_id:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_int(seq) or seq < 1:
        raise ValidationError(400, "INVALID_FIELD")
    if not is_str(etype):
        raise ValidationError(400, "INVALID_FIELD")
    if etype not in VALID_EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")
    validate_ts(ts)
    validate_ts(received_at)

    # Required fields for type
    for req_field in REQUIRED_FIELDS_BY_TYPE[etype]:
        _require_present(event, req_field)

    # Type-specific field validation
    if "customer" in REQUIRED_FIELDS_BY_TYPE[etype]:
        _validate_customer(event["customer"])

    if etype in MONEY_TYPES:
        if not is_str(event["account_id"]) or not event["account_id"]:
            raise ValidationError(400, "INVALID_FIELD")
        if not is_int(event["amount"]) or event["amount"] <= 0:
            raise ValidationError(400, "INVALID_FIELD")

    if etype in ("TRANSFER", "MFS_CASHOUT"):
        if "memo" in event and event["memo"] is not None and not is_str(event["memo"]):
            raise ValidationError(400, "INVALID_FIELD")

    if etype == "TRANSFER":
        if not is_str(event["rail"]) or event["rail"] not in VALID_RAILS:
            raise ValidationError(400, "INVALID_FIELD")
        if not is_str(event["device_id"]) or not is_str(event["geo"]):
            raise ValidationError(400, "INVALID_FIELD")
        _validate_counterparty(event["counterparty"])

    elif etype == "MFS_CASHOUT":
        if not is_str(event["agent_id"]) or not is_str(event["geo"]):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "CARD_TXN":
        if not is_str(event["card_id"]):
            raise ValidationError(400, "INVALID_FIELD")
        if not is_str(event["entry_mode"]) or event["entry_mode"] not in VALID_ENTRY_MODES:
            raise ValidationError(400, "INVALID_FIELD")
        _validate_merchant(event["merchant"])

    elif etype == "BILL_PAY":
        if not is_str(event["biller_category"]):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "SALARY_CREDIT":
        if not is_str(event["source"]):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "REMITTANCE_IN":
        if not is_str(event["source_country"]):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "LOGIN":
        if not is_str(event["device_id"]) or not is_str(event["geo"]):
            raise ValidationError(400, "INVALID_FIELD")
        if not isinstance(event["success"], bool):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "DEVICE_CHANGE":
        if not is_str(event["old_device_id"]) or not is_str(event["new_device_id"]):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "PASSWORD_RESET":
        if not is_str(event["device_id"]) or not is_str(event["method"]):
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "BENEFICIARY_ADD":
        _validate_beneficiary(event["beneficiary"])

    elif etype == "ANALYST_VERDICT":
        if not is_int(event["ref_seq"]) or event["ref_seq"] < 1:
            raise ValidationError(400, "INVALID_FIELD")
        if not is_str(event["verdict"]) or event["verdict"] not in VALID_VERDICTS:
            raise ValidationError(400, "INVALID_FIELD")

    elif etype == "SESSION_START":
        _validate_config(event["config"])

    elif etype == "RULES_UPDATE":
        if not isinstance(event["rules"], dict):
            raise ValidationError(400, "INVALID_FIELD")
