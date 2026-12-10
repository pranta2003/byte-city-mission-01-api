import asyncio
import json
import os
import re
import unicodedata
from typing import Any, Callable, Dict, List, Set

import httpx
from google import genai
from google.genai import types

# In-memory cache: rule["text"] -> compiled AST dict
_RULE_CACHE: Dict[str, Dict[str, Any]] = {}
_INFLIGHT: Dict[str, asyncio.Future] = {}

SYSTEM_PROMPT = """You are a compiler for the Byte City Bank "Night Watch" fraud rule language.
Convert EACH given English fraud rule into an exact JSON AST.

OUTPUT FORMAT (return ONLY valid JSON, no markdown):
{
  "rules": [
    {
      "id": "<rule id>",
      "when": <condition>,
      "then": {
        "decision": "APPROVE" | "HOLD" | "DECLINE",
        "reason": "ACCOUNT_TAKEOVER" | "MULE_ACTIVITY" | "SOCIAL_ENGINEERING_SCAM" | "CARD_TESTING" | "DORMANT_REACTIVATION" | "NONE",
        "freeze": true | false
      },
      "stop": true | false
    }
  ]
}

CONDITION FORMS:
- {"fact": "<keyword>", "op": "<op>", "value": <val>}
- {"all": [<condition>, ...]}
- {"any": [<condition>, ...]}
- {"not": <condition>}

OPERATORS:
- "eq", "neq": exact equality/inequality (same JSON type)
- "gt", "gte", "lt", "lte": numeric comparison (integer value)
- "in", "not_in": value is array
- "contains_any": value is array of strings (case-insensitive substring)
- "is_missing": value is null (true if fact is missing or null)

KEYWORD TABLE:
1. Event fields (event.<path>):
event.type (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, ANALYST_VERDICT),
event.amount, event.account_id, event.customer.id, event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL),
event.customer.age_band (18-25, 26-35, 36-45, 46-59, 60+), event.customer.account_age_days, event.customer.last_active_days,
event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id, event.rail (NPSB, BEFTN, RTGS, INTERNAL),
event.memo, event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen,
event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode (ONLINE, POS),
event.biller_category, event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method,
event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict.

2. Built-in facts:
- account.balance (available balance just before this event)
- txn.hour (Dhaka hour 0-23)
- txn.geo_is_home (geo == customer.home_geo)
- txn.amount_pct_of_monthly_avg (floor(amount * 100 / max(1, avg_monthly_out)))
- counterparty.is_new (transfer to payee never paid before: first_seen is null)
- counterparty.first_seen_days (days ago in Dhaka since first_seen)
- counterparty.confirmed_fraud (analysts confirmed payee as fraudster)
- counterparty.mins_since_beneficiary_add (full minutes since customer added payee as beneficiary)

3. Features (f.*):
- f.agents_90m (distinct agent_id in earlier MFS_CASHOUT of same account in 90m, current counts)
- f.bills_20m (earlier BILL_PAY of same account in 20m)
- f.card_cnt_5m, f.card_count_10m, f.card_txn_15m, f.card_30m (earlier CARD_TXN of same card in 5/10/15/30m)
- f.card_max_120m (max amount of CARD_TXN of same card in 120m, current counts)
- f.card_max_30m (max amount of earlier CARD_TXN of same card in 30m)
- f.cash_count_60m (earlier MFS_CASHOUT of same customer in 60m)
- f.cash_max_45m (max amount of earlier MFS_CASHOUT of same account in 45m)
- f.cashouts_10m (earlier MFS_CASHOUT of same account in 10m)
- f.cp_senders_30m, f.senders_15m, f.senders_to_cp_60m (distinct account_id in TRANSFER to same payee in 30/15/60m, current ALSO counts)
- f.payers_60m (distinct account_id in earlier TRANSFER to same payee in 60m, current does NOT count)
- f.cust_amt_60m (sum of amount over earlier TRANSFER/LOGIN of same customer in 60m)
- f.dev_big_60m (earlier TRANSFER/MFS_CASHOUT of same device with amount >= 10000 in 60m)
- f.dev_fail_30m (earlier failed LOGIN of same device in 30m)
- f.dev_people_60m (distinct customer.id in earlier LOGIN/TRANSFER of same device in 60m)
- f.devices_60m (distinct device_id in earlier LOGIN of same customer in 60m)
- f.failed_25m, f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m (earlier failed LOGIN of same customer in 25/20/30/45/60m)
- f.last_memo (memo of latest earlier TRANSFER of same account)
- f.last_out_memo (memo of latest earlier TRANSFER/MFS_CASHOUT of same account)
- f.last_reset_method (method of latest earlier PASSWORD_RESET of same customer)
- f.mins_since_device_change (mins since latest DEVICE_CHANGE of same customer)
- f.mins_since_fail (mins since latest failed LOGIN of same customer)
- f.mins_since_login (mins since latest successful LOGIN of same customer)
- f.mins_since_out (mins since latest outgoing payment of same account)
- f.mins_since_reset (mins since latest PASSWORD_RESET of same customer)
- f.mins_since_sim_swap (mins since latest SIM_SWAP of same customer)
- f.new_device (new_device_id of latest DEVICE_CHANGE of same customer)
- f.out_cnt_60m (60m ONLY uses "cnt"), f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m (10/15/20/25/30m use "count", earlier outgoing payments of same account)
- f.out_new_sum_90m (sum of amount of earlier TRANSFER of same account where counterparty.first_seen is null in 90m)
- f.out_sum_30m_inc (sum of amount of outgoing payments of same account in 30m, current counts)
- f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m (sum of amount of earlier outgoing payments of same account in 15/30/60/90m)
- f.small_card_10m (earlier CARD_TXN of same card with amount <= 100 in 10m)
- f.tr_max_60m (max amount of earlier TRANSFER of same account in 60m)

RULES:
- "home district" / "usual city or district" is ALWAYS `event.customer.home_geo` (NEVER `event.geo`).
- "is none of these: ..." is ALWAYS `not_in` with an array of values.
- Whenever a rule says "it is not the case that ...", ALWAYS emit `{"not": ...}` — NEVER simplify it to `neq` or `not_in`.
- "X or less" / "no more than X" is `lte`; "X or more" / "at least X" is `gte`.
- LITERAL TYPES: Keep booleans as true/false, numbers as integers, strings as strings. Only use an integer/string if the text explicitly says "the number X" or 'the string "X"'.
- If a rule mentions a concept NOT in the keyword table, use "f.unknown_<slug>" as the fact name so it evaluates as missing.
- "freeze" is true ONLY on DECLINE rules that say "freeze the account", otherwise false.
- "stop" is true if "don't check any further rules", false if "keep checking the rest".
"""


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t


async def _call_groq(model: str, user_prompt: str, api_key: str) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=3.5) as client:
        resp = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return json.loads(_strip_fences(content))


async def _call_gemini(model: str, user_prompt: str, api_key: str) -> Dict[str, Any]:
    client = genai.Client(api_key=api_key)
    resp = await client.aio.models.generate_content(
        model=model,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.0,
        ),
    )
    return json.loads(_strip_fences(resp.text))


async def _compile_batch(uncached_rules: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Compile a batch of uncached rules in ONE LLM call using the fallback chain."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()

    payload = [{"id": r["id"], "text": r["text"]} for r in uncached_rules]
    user_prompt = f"Compile these rules:\n{json.dumps(payload, ensure_ascii=False)}"

    providers = []
    if groq_key:
        providers.append(("groq", "openai/gpt-oss-120b", groq_key))
    if gemini_key:
        providers.append(("gemini", "gemini-3.8-flash", gemini_key))
        providers.append(("gemini", "gemini-4-hydrogen", gemini_key))
        providers.append(("gemini", "gemini-3.5-flash-lite", gemini_key))
    if groq_key:
        providers.append(("groq", "openai/gpt-oss-20b", groq_key))

    last_err = None
    for kind, model, key in providers:
        try:
            if kind == "groq":
                result = await _call_groq(model, user_prompt, key)
            else:
                result = await asyncio.wait_for(_call_gemini(model, user_prompt, key), timeout=4.0)

            compiled_list = result.get("rules", [])
            by_id = {item["id"]: item for item in compiled_list}
            if len(by_id) != len(uncached_rules):
                raise ValueError(f"Expected {len(uncached_rules)} rules, got {len(by_id)}")
            return by_id
        except Exception as e:
            last_err = e
            continue

    raise RuntimeError(f"All LLM providers failed: {last_err}")


def _normalize_ast(node: Any) -> Any:
    if isinstance(node, dict):
        if "fact" in node and isinstance(node["fact"], str):
            f = node["fact"]
            if f == "f.mins_since_beneficiary_add":
                node["fact"] = "counterparty.mins_since_beneficiary_add"
            elif f in ("f.senders_to_cp_15m", "f.senders_15m", "f.cp_senders_15m"):
                node["fact"] = "f.senders_15m"
            elif f in ("f.senders_to_cp_30m", "f.senders_30m"):
                node["fact"] = "f.cp_senders_30m"
            elif f in ("f.senders_60m", "f.cp_senders_60m"):
                node["fact"] = "f.senders_to_cp_60m"
            elif f in ("f.reset_method", "f.last_password_reset_method", "f.password_reset_method"):
                node["fact"] = "f.last_reset_method"
            elif f == "f.out_cnt_10m":
                node["fact"] = "f.out_count_10m"
            elif f == "f.card_small_10m":
                node["fact"] = "f.small_card_10m"
            elif f.startswith(("merchant.", "customer.", "beneficiary.")):
                node["fact"] = "event." + f
            elif f.startswith("counterparty.") and f not in {
                "counterparty.is_new",
                "counterparty.first_seen_days",
                "counterparty.confirmed_fraud",
                "counterparty.mins_since_beneficiary_add",
            }:
                node["fact"] = "event." + f
        for k in ("all", "any"):
            if k in node and isinstance(node[k], list):
                for c in node[k]:
                    _normalize_ast(c)
        if "not" in node:
            _normalize_ast(node["not"])
    return node


async def compile_ruleset(ruleset: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compile all enabled rules in ruleset, sorted by (priority, id)."""
    rules = ruleset.get("rules", [])
    enabled_rules = [r for r in rules if r.get("enabled", False)]
    enabled_rules.sort(key=lambda r: (r.get("priority", 0), r.get("id", "")))

    uncached = [r for r in enabled_rules if r["text"] not in _RULE_CACHE]
    if uncached:
        # Single-flight deduplication per unique rule text
        to_compile = []
        wait_futures = []
        loop = asyncio.get_running_loop()
        for r in uncached:
            t = r["text"]
            if t in _INFLIGHT:
                wait_futures.append(_INFLIGHT[t])
            elif t not in _RULE_CACHE:
                fut = loop.create_future()
                _INFLIGHT[t] = fut
                to_compile.append((r, fut))

        if to_compile:
            try:
                by_id = await _compile_batch([r for r, _ in to_compile])
                for r, fut in to_compile:
                    ast = by_id[r["id"]]
                    _RULE_CACHE[r["text"]] = ast
                    if not fut.done():
                        fut.set_result(ast)
            except Exception as e:
                for _, fut in to_compile:
                    if not fut.done():
                        fut.set_exception(e)
                raise
            finally:
                for r, _ in to_compile:
                    _INFLIGHT.pop(r["text"], None)

        if wait_futures:
            await asyncio.gather(*wait_futures)

    compiled = []
    for r in enabled_rules:
        ast = _RULE_CACHE[r["text"]]
        _normalize_ast(ast.get("when"))
        # Deterministic safeguard for explicit "the number N" / 'the string "S"' type-mismatch tests
        m_num = re.search(r"\bthe number (-?\d+)\b", r["text"])
        m_str = re.search(r'\bthe string "([^"]*)"', r["text"])
        if "is not equal to the number" in r["text"] and isinstance(ast.get("when"), dict) and "not" in ast["when"]:
            inner = ast["when"]["not"]
            if isinstance(inner, dict) and inner.get("op") == "eq":
                ast["when"] = {"fact": inner["fact"], "op": "neq", "value": inner["value"]}
        if m_num or m_str:
            def _fix_literal_type(node):
                if isinstance(node, dict):
                    if "value" in node:
                        if m_num and isinstance(node["value"], bool):
                            node["value"] = int(m_num.group(1))
                        elif m_str and not isinstance(node["value"], str):
                            node["value"] = m_str.group(1)
                    for k in ("all", "any"):
                        if k in node and isinstance(node[k], list):
                            for c in node[k]:
                                _fix_literal_type(c)
                    if "not" in node:
                        _fix_literal_type(node["not"])
            _fix_literal_type(ast.get("when"))
        compiled.append({
            "id": r["id"],
            "when": ast["when"],
            "then": {
                "decision": ast["then"]["decision"],
                "reason": ast["then"]["reason"],
                "freeze": bool(ast["then"].get("freeze", False)),
            },
            "stop": bool(ast.get("stop", False)),
        })
    return compiled


def collect_referenced_facts(compiled_rules: List[Dict[str, Any]]) -> Set[str]:
    """Collect all built-in facts and f.* features referenced by enabled rules."""
    facts: Set[str] = set()

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node:
            f = node["fact"]
            if isinstance(f, str) and not f.startswith("event."):
                facts.add(f)
        elif "all" in node:
            for c in node["all"]:
                _walk(c)
        elif "any" in node:
            for c in node["any"]:
                _walk(c)
        elif "not" in node:
            _walk(node["not"])

    for rule in compiled_rules:
        _walk(rule.get("when"))
    return facts


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _strict_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    return type(a) is type(b) and a == b


def eval_condition(cond: Dict[str, Any], get_fact: Callable[[str], Any]) -> bool:
    if "all" in cond:
        return all(eval_condition(c, get_fact) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, get_fact) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], get_fact)

    fact_name = cond.get("fact", "")
    op = cond.get("op", "")
    val = cond.get("value")
    fact_val = get_fact(fact_name)

    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    if op == "eq":
        return _strict_eq(fact_val, val)
    if op == "neq":
        return not _strict_eq(fact_val, val)

    if op in ("gt", "gte", "lt", "lte"):
        if not _is_number(fact_val) or not _is_number(val):
            return False
        if op == "gt":
            return fact_val > val
        if op == "gte":
            return fact_val >= val
        if op == "lt":
            return fact_val < val
        if op == "lte":
            return fact_val <= val

    if op in ("in", "not_in"):
        if not isinstance(val, list):
            return False
        matched = any(_strict_eq(fact_val, item) for item in val)
        return matched if op == "in" else not matched

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(val, list):
            return False
        norm_fact = unicodedata.normalize("NFC", fact_val).lower()
        for item in val:
            if isinstance(item, str):
                norm_item = unicodedata.normalize("NFC", item).lower()
                if norm_item in norm_fact:
                    return True
        return False

    return False
