"""
Night Watch adversarial harness - 25 tests.
Run:  BASE_URL=http://localhost:8000 python test_adversarial.py
  or: BASE_URL=https://your-app.example.com pytest -q test_adversarial.py
Optional: NIGHT0=path/to/Night_Watch_Night_0.json (test 02 replays it).
Every test uses a fresh random session_id, so reruns never collide.
"""
import json, os, random, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

BASE = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
NIGHT0 = os.environ.get("NIGHT0", "Night_Watch_Night_0.json")
TZ = timezone(timedelta(hours=6))
T0 = datetime(2026, 12, 10, 22, 30, tzinfo=TZ)
S = requests.Session()

# ---------------------------------------------------------------- helpers
def ts(m=0, s=0):
    return (T0 + timedelta(minutes=m, seconds=s)).isoformat()

def sid():
    return "T-" + uuid.uuid4().hex[:10]

def post_raw(data, headers=None):
    r = S.post(f"{BASE}/decide", data=data, timeout=10,
               headers=headers or {"Content-Type": "application/json"})
    try:
        body = r.json()
    except Exception:
        body = r.text
    return r.status_code, body

def post(ev):
    return post_raw(json.dumps(ev))

def cust(cid, home="Rajshahi", avg=30000, seg="SALARIED"):
    return {"id": cid, "segment": seg, "age_band": "26-35", "avg_monthly_out": avg,
            "home_geo": home, "account_age_days": 1460, "last_active_days": 1}

RULE_ATO02 = ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
              "they have never paid before, and on top of both of those either the amount is 50000 Taka "
              "or more or the account has already sent 1 or more outgoing payments (transfers, MFS "
              "cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline "
              "it as an account takeover, freeze the account, and don't check any further rules.")
RULE_HOLD_ALL = ("If the amount is 1 Taka or more, hold it for the analysts as mule activity, "
                 "and keep checking the rest.")

def ruleset(rid="R-ATO-02", text=RULE_ATO02, ver="R-1"):
    return {"version": ver, "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": rid, "priority": 10, "enabled": True, "text": text}]}

def start(s, accounts, rules=None, cap=5):
    """accounts: list of (account_id, customer_id, balance)"""
    ev = {"session_id": s, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
          "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                     "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                     "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in accounts],
                     "rules": rules or ruleset()}}
    st, body = post(ev)
    assert st == 200 and body.get("decision") == "ACK", (st, body)
    return ev

def transfer(s, seq, m, acct="A-1", cid="C-1", amount=100, cp="X-9", first_seen="2025-01-01",
             rail="NPSB", sec=0, **extra):
    ev = {"session_id": s, "seq": seq, "type": "TRANSFER", "ts": ts(m, sec), "received_at": ts(m, sec + 2),
          "customer": cust(cid), "account_id": acct, "amount": amount, "rail": rail,
          "device_id": "D-1", "geo": "Dhaka",
          "counterparty": {"account_id": cp, "bank": "Eastern Bank", "name": "Payee", "first_seen": first_seen},
          "memo": "test"}
    ev.update(extra)
    return ev

def simple(s, seq, m, typ, cid="C-1", **fields):
    ev = {"session_id": s, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m)}
    if typ not in ("SESSION_END", "RULES_UPDATE", "ANALYST_VERDICT"):
        ev["customer"] = cust(cid)
    ev.update(fields)
    return ev

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

def check(body, decision=None, reasons=None, rules=None, actions=None, bal="skip", facts=None):
    assert isinstance(body, dict), body
    if decision is not None: assert body.get("decision") == decision, body
    if reasons is not None: assert body.get("reason_codes") == reasons, body
    if rules is not None: assert body.get("matched_rules") == rules, body
    if actions is not None: assert body.get("actions") == actions, body
    if bal != "skip": assert body.get("balance_after") == bal, body
    for k, v in (facts or {}).items():
        got = body.get("facts", {}).get(k)
        assert got == v and type(got) is type(v), f"fact {k}: want {v!r} got {got!r} :: {body}"

def err(st, body, status, code):
    assert st == status and isinstance(body, dict) and body.get("error") == code, (st, body)

def fired(s, seq_events, stagger=0.05):
    """send events concurrently, staggered, in the given order; return {seq: (status, body)}"""
    out = {}
    def go(ev):
        out[ev["seq"]] = post(ev)
    threads = []
    for ev in seq_events:
        t = threading.Thread(target=go, args=(ev,)); t.start(); threads.append(t)
        time.sleep(stagger)
    for t in threads: t.join()
    return out

# ---------------------------------------------------------------- tests
def test_01_health():
    r = S.get(f"{BASE}/health", timeout=10)
    assert r.status_code == 200 and r.json() == {"status": "ok"}, r.text

def test_02_night0_replay():
    if not os.path.exists(NIGHT0):
        print("   (skipped: Night 0 file not found)"); return
    night = json.load(open(NIGHT0))
    new = sid()
    dels = night["deliveries"]
    for d in dels: d["event"]["session_id"] = new
    i = 0
    while i < len(dels):
        d = dels[i]
        if d["wave"] == "ooo":
            blk = [x for x in dels if x["wave"] == "ooo" and x.get("block") == d.get("block")]
            order = night["waves"][d["block"]]["order"]
            by_seq = {x["event"]["seq"]: x for x in blk}
            res = fired(new, [by_seq[q]["event"] for q in order])
            todo = [(by_seq[q], res[q]) for q in order]
            i += len(blk)
        else:
            todo = [(d, post(d["event"]))]; i += 1
        for exp, (st, body) in todo:
            seq = exp["event"]["seq"]
            assert st == exp["status"], (seq, st, body)
            for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after"):
                if k in exp["body"]:
                    assert body.get(k) == exp["body"][k], (seq, k, body)
            for k, v in exp["body"].get("facts", {}).items():
                assert body.get("facts", {}).get(k) == v, (seq, "fact", k, body)

def test_03_malformed_json_and_non_object():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    err(*post_raw('{"session_id": "' + s + '", "seq": 2, '), 400, "MALFORMED_JSON")
    err(*post_raw(json.dumps([transfer(s, 2, 1)])), 400, "MALFORMED_JSON")
    err(*post_raw('"just a string"'), 400, "MALFORMED_JSON")

def test_04_unknown_type():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    ev = simple(s, 2, 1, "SIM_SWAP"); ev["type"] = "sim_swap"   # case matters
    err(*post(ev), 400, "UNKNOWN_TYPE")

def test_05_unknown_session():
    err(*post(simple(sid(), 2, 1, "SIM_SWAP")), 400, "UNKNOWN_SESSION")

def test_06_missing_field():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    ev = transfer(s, 2, 1); del ev["amount"]
    err(*post(ev), 400, "MISSING_FIELD")

def test_07_null_required_field_is_missing():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    ev = transfer(s, 2, 1); ev["device_id"] = None
    err(*post(ev), 400, "MISSING_FIELD")

def test_08_first_seen_key_absent_vs_null():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    ev = transfer(s, 2, 1); del ev["counterparty"]["first_seen"]
    err(*post(ev), 400, "MISSING_FIELD")
    ok = transfer(s, 2, 1, first_seen=None)       # null is LEGAL here
    st, body = post(ok); assert st == 200, body
    check(body, "APPROVE", ["NONE"], [], [], 900)

def test_09_invalid_amounts():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    for bad in (0, -5, 10.5, "500", True, 100.0):
        st, body = post(transfer(s, 2, 1, amount=bad))
        err(st, body, 400, "INVALID_FIELD")

def test_10_invalid_event_does_not_consume_seq():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    err(*post(transfer(s, 2, 1, amount=-1)), 400, "INVALID_FIELD")
    st, body = post(transfer(s, 2, 1, amount=300))
    assert st == 200, body
    check(body, "APPROVE", ["NONE"], [], [], 700)

def test_11_bad_rail_and_bad_timestamp():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    err(*post(transfer(s, 2, 1, rail="UPI")), 400, "INVALID_FIELD")
    err(*post(transfer(s, 2, 1, rail="npsb")), 400, "INVALID_FIELD")
    ev = transfer(s, 2, 1); ev["ts"] = "2026-12-10 22:31:00"
    err(*post(ev), 400, "INVALID_FIELD")
    ev = transfer(s, 2, 1); ev["ts"] = "2026-12-10T22:31:00.500+06:00"
    err(*post(ev), 400, "INVALID_FIELD")

def test_12_unknown_account_and_internal_payee():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    err(*post(transfer(s, 2, 1, acct="A-404")), 400, "UNKNOWN_ACCOUNT")
    err(*post(transfer(s, 2, 1, rail="INTERNAL", cp="A-404")), 400, "UNKNOWN_ACCOUNT")

def test_13_memo_absent_null_and_extra_fields():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    ev = transfer(s, 2, 1); del ev["memo"]; ev["weird_extra"] = {"x": 1}
    st, b = post(ev); assert st == 200, b; check(b, "APPROVE", bal=900)
    ev = transfer(s, 3, 2); ev["memo"] = None
    st, b = post(ev); assert st == 200, b; check(b, "APPROVE", bal=800)

def test_14_non_money_exact_ack():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    for seq, ev in enumerate([
        simple(s, 0, 1, "LOGIN", device_id="D-1", geo="Dhaka", success=False),
        simple(s, 0, 2, "DEVICE_CHANGE", old_device_id="D-1", new_device_id="D-2"),
        simple(s, 0, 3, "PASSWORD_RESET", device_id="D-2", method="CALL_CENTER"),
        simple(s, 0, 4, "BENEFICIARY_ADD", beneficiary={"account_id": "X-1", "bank": "B", "name": "N"}),
    ], start=2):
        ev["seq"] = seq
        st, b = post(ev); assert st == 200, b
        check(b, **{"decision": "ACK", "reasons": ["NONE"], "rules": [], "actions": []})
        assert b.get("balance_after") is None, b

def test_15_duplicate_returns_first_answer_even_after_rules_update():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    ev = transfer(s, 2, 1, amount=100)
    st, first = post(ev); assert st == 200; check(first, "APPROVE", bal=900)
    st, b = post({"session_id": s, "seq": 3, "type": "RULES_UPDATE", "ts": ts(2), "received_at": ts(2),
                  "rules": ruleset("R-H", RULE_HOLD_ALL, "R-2")})
    assert st == 200 and b == {**ACK, **{k: b[k] for k in b if k not in ACK}}, b
    st, again = post(ev); assert st == 200
    for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after"):
        assert again.get(k) == first.get(k), (k, first, again)
    st, b = post(transfer(s, 4, 3, amount=100)); check(b, "HOLD", ["MULE_ACTIVITY"], ["R-H"], [], 800)

def test_16_duplicate_session_start_acks():
    s = sid(); ev = start(s, [("A-1", "C-1", 1000)])
    st, b = post(ev); assert st == 200, b; check(b, "ACK")

def test_17_payload_mismatch():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    assert post(transfer(s, 2, 1, amount=100))[0] == 200
    err(*post(transfer(s, 2, 1, amount=101)), 409, "PAYLOAD_MISMATCH")

def test_18_out_of_order_sim_swap_arrives_after_transfer():
    s = sid(); start(s, [("A-1", "C-1", 80000)])
    swap = simple(s, 2, 5, "SIM_SWAP")
    tx = transfer(s, 3, 10, amount=50000, first_seen=None)
    res = fired(s, [tx, swap], stagger=0.08)       # seq 3 lands first
    assert res[2][0] == 200 and res[3][0] == 200, res
    check(res[3][1], "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-ATO-02"],
          [{"type": "FREEZE", "account_id": "A-1"}], 80000,
          facts={"f.mins_since_sim_swap": 5, "counterparty.is_new": True, "f.out_count_10m": 0})

def test_19_gap_timeout_then_stale_seq():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    t = time.time()
    st, b = post(simple(s, 3, 2, "LOGIN", device_id="D-1", geo="Dhaka", success=True))
    el = time.time() - t
    assert st == 200 and el < 8, (st, b, el)
    assert el >= 1.0, f"answered in {el:.2f}s - did you wait for the gap timeout?"
    err(*post(simple(s, 2, 1, "SIM_SWAP")), 409, "STALE_SEQ")

def test_20_insufficient_funds_and_exact_balance():
    s = sid(); start(s, [("A-1", "C-1", 1000)])
    st, b = post(transfer(s, 2, 1, amount=1001))
    check(b, "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], 1000)
    st, b = post(transfer(s, 3, 2, amount=1000))
    check(b, "APPROVE", ["NONE"], [], [], 0)

def test_21_rush_30_concurrent_same_account():
    s = sid(); start(s, [("A-1", "C-1", 10000)])
    evs = [transfer(s, q, 1, amount=1000, sec=q) for q in range(2, 32)]
    random.shuffle(evs)
    with ThreadPoolExecutor(30) as ex:
        res = dict(zip([e["seq"] for e in evs], ex.map(post, evs)))
    for q in range(2, 32):
        st, b = res[q]; assert st == 200, (q, b)
        if q <= 11: check(b, "APPROVE", ["NONE"], bal=10000 - 1000 * (q - 1))
        else:       check(b, "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], 0)

def test_22_freeze_blocks_out_but_not_in():
    s = sid(); start(s, [("A-1", "C-1", 80000)])
    post(simple(s, 2, 5, "SIM_SWAP"))
    st, b = post(transfer(s, 3, 10, amount=50000, first_seen=None))
    check(b, "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-ATO-02"], [{"type": "FREEZE", "account_id": "A-1"}], 80000)
    st, b = post(transfer(s, 4, 11, amount=10))
    check(b, "DECLINE", ["ACCOUNT_FROZEN"], [], [], 80000)
    st, b = post(simple(s, 5, 12, "SALARY_CREDIT", account_id="A-1", amount=5000, source="ACME"))
    check(b, "APPROVE", ["NONE"], [], [], 85000)

def test_23_hold_capacity_per_dhaka_clock_hour():
    s = sid(); start(s, [("A-1", "C-1", 1000)], rules=ruleset("R-H", RULE_HOLD_ALL), cap=1)
    st, b = post(transfer(s, 2, 10, amount=100))   # 22:40
    check(b, "HOLD", ["MULE_ACTIVITY"], ["R-H"], [], 900)
    st, b = post(transfer(s, 3, 29, amount=100))   # 22:59 same hour
    check(b, "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], [], 800)
    st, b = post(transfer(s, 4, 30, amount=100))   # 23:00 new hour
    check(b, "HOLD", ["MULE_ACTIVITY"], ["R-H"], [], 700)

def test_24_fraud_verdict_releases_once():
    s = sid(); start(s, [("A-1", "C-1", 1000)], rules=ruleset("R-H", RULE_HOLD_ALL))
    check(post(transfer(s, 2, 1, amount=300))[1], "HOLD", bal=700)
    for q in (3, 4):   # second verdict must be a no-op
        st, b = post(simple(s, q, 1 + q, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        assert st == 200, b; check(b, "ACK", ["NONE"], [], [])
    check(post(transfer(s, 5, 10, amount=100))[1], "HOLD", bal=900)

def test_25_legit_verdict_on_internal_credits_receiver():
    s = sid(); start(s, [("A-1", "C-1", 1000), ("A-2", "C-2", 0)], rules=ruleset("R-H", RULE_HOLD_ALL))
    check(post(transfer(s, 2, 1, amount=500, rail="INTERNAL", cp="A-2"))[1], "HOLD", bal=500)
    post(simple(s, 3, 2, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
    st, b = post(transfer(s, 4, 3, acct="A-2", cid="C-2", amount=500))
    check(b, "HOLD", ["MULE_ACTIVITY"], ["R-H"], [], 0)   # INSUFFICIENT_FUNDS means no credit
    st, b = post(transfer(s, 5, 4, amount=1))
    check(b, "HOLD", bal=499)                            # LEGIT captured, not released

# ---------------------------------------------------------------- runner
if __name__ == "__main__":
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_"))
    passed = 0
    for n, f in tests:
        try:
            f(); passed += 1; print(f"PASS {n}")
        except Exception as e:
            print(f"FAIL {n}: {str(e)[:400]}")
    print(f"\n{passed}/{len(tests)} passed against {BASE}")
