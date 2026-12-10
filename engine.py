import asyncio
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from compiler import collect_referenced_facts, compile_ruleset, eval_condition
from features import compute_fact, get_event_field
from validation import MONEY_IN_TYPES, MONEY_OUT_TYPES, MONEY_TYPES, ValidationError

DHAKA_TZ = timezone(timedelta(hours=6))

DECISION_RANK = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}

ACK_BODY = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


class SessionState:
    def __init__(self, session_id: str, config: Dict[str, Any]):
        self.session_id = session_id
        self.cond = asyncio.Condition()
        self.next_seq = 1
        self.processed: Dict[int, Tuple[Dict[str, Any], int, Dict[str, Any]]] = {}
        self.history: List[Dict[str, Any]] = []
        self.hold_capacity_per_hour: int = config["hold_capacity_per_hour"]
        self.gap_timeout_ms: int = config["gap_timeout_ms"]
        self.balances: Dict[str, int] = {
            acc["account_id"]: acc["balance"] for acc in config["accounts"]
        }
        self.frozen_accounts: Set[str] = set()
        # seq -> {account_id, amount, rail, counterparty_account_id, open: bool}
        self.holds: Dict[int, Dict[str, Any]] = {}
        # (date_str, hour_int) -> count
        self.hourly_hold_counts: Dict[Tuple[str, int], int] = {}
        self.confirmed_fraud_payees: Set[str] = set()
        self.default_outcome: Dict[str, str] = config["rules"].get(
            "default", {"decision": "APPROVE", "reason": "NONE"}
        )
        self.compiled_rules: List[Dict[str, Any]] = []


SESSIONS: Dict[str, SessionState] = {}
_COMPLETED_SESSIONS: List[str] = []
_SESSIONS_LOCK = asyncio.Lock()


def _dhaka_hour_key(ts_str: str) -> Tuple[str, int]:
    dt = datetime.fromisoformat(ts_str).astimezone(DHAKA_TZ)
    return (dt.strftime("%Y-%m-%d"), dt.hour)


async def process_event(event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    session_id = event["session_id"]
    seq = event["seq"]
    etype = event["type"]

    if etype == "SESSION_START":
        async with _SESSIONS_LOCK:
            if session_id in SESSIONS:
                session = SESSIONS[session_id]
            else:
                session = SessionState(session_id, event["config"])
                SESSIONS[session_id] = session
    else:
        session = SESSIONS.get(session_id)
        if session is None:
            raise ValidationError(400, "UNKNOWN_SESSION")

    # Validate account_id for money events before taking seq turn
    if etype in MONEY_TYPES:
        acc_id = event["account_id"]
        if acc_id not in session.balances:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
        if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp_acc = event["counterparty"]["account_id"]
            if cp_acc not in session.balances:
                raise ValidationError(400, "UNKNOWN_ACCOUNT")

    async with session.cond:
        # 1. Idempotency check
        if seq in session.processed:
            orig_payload, orig_status, orig_body = session.processed[seq]
            if orig_payload == event:
                return orig_status, orig_body
            return 409, {"error": "PAYLOAD_MISMATCH"}

        # 2. Stale seq check
        if seq < session.next_seq:
            return 409, {"error": "STALE_SEQ"}

        # 3. Out-of-order wait (reset deadline whenever next_seq advances)
        if seq > session.next_seq:
            timeout_sec = session.gap_timeout_ms / 1000.0
            last_seen_seq = session.next_seq
            deadline = asyncio.get_event_loop().time() + timeout_sec
            while seq > session.next_seq:
                if session.next_seq != last_seen_seq:
                    last_seen_seq = session.next_seq
                    deadline = asyncio.get_event_loop().time() + timeout_sec
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    session.next_seq = seq
                    break
                try:
                    await asyncio.wait_for(session.cond.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    if session.next_seq != last_seen_seq:
                        last_seen_seq = session.next_seq
                        deadline = asyncio.get_event_loop().time() + timeout_sec
                        continue
                    if seq > session.next_seq:
                        session.next_seq = seq
                    break

            # Re-check after wakeup
            if seq in session.processed:
                orig_payload, orig_status, orig_body = session.processed[seq]
                if orig_payload == event:
                    return orig_status, orig_body
                return 409, {"error": "PAYLOAD_MISMATCH"}
            if seq < session.next_seq:
                return 409, {"error": "STALE_SEQ"}

        # 4. Process event at its turn
        status, body = await _execute_event(session, event)
        session.processed[seq] = (event, status, body)
        session.next_seq = seq + 1
        session.cond.notify_all()
        return status, body


async def _execute_event(session: SessionState, event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    etype = event["type"]

    if etype == "SESSION_START":
        rules_obj = event["config"]["rules"]
        session.default_outcome = rules_obj.get("default", {"decision": "APPROVE", "reason": "NONE"})
        try:
            session.compiled_rules = await compile_ruleset(rules_obj)
        except Exception:
            session.compiled_rules = []
            session.history.append(event)
            return 422, {"error": "COMPILATION_FAILED"}
        session.history.append(event)
        return 200, ACK_BODY

    if etype == "RULES_UPDATE":
        rules_obj = event["rules"]
        try:
            compiled = await compile_ruleset(rules_obj)
            session.compiled_rules = compiled
            session.default_outcome = rules_obj.get("default", {"decision": "APPROVE", "reason": "NONE"})
        except Exception:
            session.history.append(event)
            return 422, {"error": "COMPILATION_FAILED"}
        session.history.append(event)
        return 200, ACK_BODY

    if etype == "ANALYST_VERDICT":
        ref_seq = event["ref_seq"]
        verdict = event["verdict"]
        if ref_seq in session.holds and session.holds[ref_seq]["open"]:
            hold_info = session.holds[ref_seq]
            hold_info["open"] = False
            if verdict == "FRAUD":
                session.balances[hold_info["account_id"]] += hold_info["amount"]
            elif verdict == "LEGIT":
                if hold_info["rail"] == "INTERNAL" and hold_info["cp_acc"]:
                    session.balances[hold_info["cp_acc"]] += hold_info["amount"]
        if verdict == "FRAUD":
            for h in session.history:
                if h.get("seq") == ref_seq and h.get("type") == "TRANSFER":
                    cp_acc = h["counterparty"]["account_id"]
                    session.confirmed_fraud_payees.add(cp_acc)
                    break
        session.history.append(event)
        return 200, ACK_BODY

    if etype == "SESSION_END":
        session.history.append(event)
        async with _SESSIONS_LOCK:
            if session.session_id not in _COMPLETED_SESSIONS:
                _COMPLETED_SESSIONS.append(session.session_id)
            while len(_COMPLETED_SESSIONS) > 300:
                old_sid = _COMPLETED_SESSIONS.pop(0)
                SESSIONS.pop(old_sid, None)
        return 200, ACK_BODY

    if etype not in MONEY_TYPES:
        session.history.append(event)
        return 200, ACK_BODY

    # --- Money Events Pipeline ---
    acc_id = event["account_id"]
    amount = event["amount"]

    # Step 1: Money coming in
    if etype in MONEY_IN_TYPES:
        session.balances[acc_id] += amount
        bal_after = session.balances[acc_id]
        session.history.append(event)
        return 200, {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": f"APPROVE {etype} of {amount} to {acc_id}.",
        }

    # Step 2: Frozen account
    if acc_id in session.frozen_accounts:
        bal_after = session.balances[acc_id]
        session.history.append(event)
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": f"DECLINE: account {acc_id} is frozen.",
        }

    # Step 3: Insufficient funds
    avail_bal = session.balances[acc_id]
    if avail_bal < amount:
        session.history.append(event)
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": avail_bal,
            "explanation": f"DECLINE: insufficient funds ({avail_bal} < {amount}).",
        }

    # Step 4: Rule engine
    referenced_facts = collect_referenced_facts(session.compiled_rules)
    computed_facts: Dict[str, Any] = {}
    for f_name in referenced_facts:
        computed_facts[f_name] = compute_fact(
            f_name, event, session.history, avail_bal, session.confirmed_fraud_payees
        )

    def resolve_fact(name: str) -> Any:
        if name.startswith("event."):
            return get_event_field(event, name)
        return computed_facts.get(name)

    matched_rules: List[str] = []
    reason_codes: List[str] = []
    best_decision = "APPROVE"
    any_matched = False
    should_freeze = False

    for rule in session.compiled_rules:
        if eval_condition(rule["when"], resolve_fact):
            any_matched = True
            matched_rules.append(rule["id"])
            then = rule["then"]
            r_dec = then["decision"]
            r_reason = then["reason"]
            if r_reason not in reason_codes:
                reason_codes.append(r_reason)
            if DECISION_RANK[r_dec] > DECISION_RANK[best_decision]:
                best_decision = r_dec
            if r_dec == "DECLINE" and then.get("freeze"):
                should_freeze = True
            if rule.get("stop"):
                break

    if not any_matched:
        best_decision = session.default_outcome.get("decision", "APPROVE")
        reason_codes = [session.default_outcome.get("reason", "NONE")]

    # Step 5: Hold capacity
    hour_key = _dhaka_hour_key(event["ts"])
    if best_decision == "HOLD":
        cur_holds = session.hourly_hold_counts.get(hour_key, 0)
        if cur_holds >= session.hold_capacity_per_hour:
            best_decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

    # Step 6: Freeze
    actions: List[Dict[str, str]] = []
    if best_decision == "DECLINE" and should_freeze:
        actions = [{"type": "FREEZE", "account_id": acc_id}]
        session.frozen_accounts.add(acc_id)

    # Step 7: Apply & store
    if best_decision == "APPROVE":
        session.balances[acc_id] -= amount
        if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp_acc = event["counterparty"]["account_id"]
            session.balances[cp_acc] += amount
    elif best_decision == "HOLD":
        session.balances[acc_id] -= amount
        session.hourly_hold_counts[hour_key] = session.hourly_hold_counts.get(hour_key, 0) + 1
        session.holds[event["seq"]] = {
            "account_id": acc_id,
            "amount": amount,
            "rail": event.get("rail"),
            "cp_acc": event["counterparty"]["account_id"] if etype == "TRANSFER" else None,
            "open": True,
        }

    bal_after = session.balances[acc_id]
    session.history.append(event)

    facts_str = ", ".join(f"{k}={computed_facts[k]}" for k in computed_facts)
    explanation = f"{best_decision} by {matched_rules or 'default'} ({', '.join(reason_codes)}); facts: {facts_str}."

    return 200, {
        "decision": best_decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": bal_after,
        "facts": computed_facts,
        "explanation": explanation,
    }
