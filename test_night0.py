import asyncio
import json
import sys
import httpx


async def run_night0(base_url: str, night_file: str = "Night_Watch_Night_0.json"):
    with open(night_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    deliveries = data["deliveries"]
    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
        r = await client.get("/health")
        assert r.status_code == 200 and r.json() == {"status": "ok"}, f"Health failed: {r.text}"

        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d.get("wave") == "ooo":
                block_id = d.get("block")
                ooo_group = []
                while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block_id:
                    ooo_group.append(deliveries[i])
                    i += 1
                # Fire OOO wave concurrently with slight stagger
                async def send_one(item):
                    resp = await client.post("/decide", json=item["event"])
                    return item, resp

                results = await asyncio.gather(*(send_one(item) for item in ooo_group))
                for item, resp in results:
                    _assert_match(item, resp)
            else:
                resp = await client.post("/decide", json=d["event"])
                _assert_match(d, resp)
                i += 1

    print("ALL NIGHT 0 CHECKS PASSED 100%!")


def _assert_match(delivery: dict, resp: httpx.Response):
    seq = delivery["event"]["seq"]
    expected_status = delivery["status"]
    expected_body = delivery["body"]
    assert resp.status_code == expected_status, f"seq={seq} status {resp.status_code} != {expected_status}: {resp.text}"
    got = resp.json()
    for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
        if key in expected_body:
            assert got.get(key) == expected_body[key], f"seq={seq} field '{key}' mismatch:\n  got: {got.get(key)}\n  exp: {expected_body[key]}"
    print(f"seq={seq} ({delivery['event']['type']}) -> OK")


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    asyncio.run(run_night0(url))
