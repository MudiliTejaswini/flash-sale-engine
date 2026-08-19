"""
Fires N concurrent purchase requests at an event with fewer tickets than
requesters, against both /purchase-naive and /purchase-safe, and reports
how many tickets were actually sold.

Run the API first (uvicorn app.main:app --reload), then:
    python tests/test_concurrency.py
"""

import asyncio
import uuid
import httpx

BASE_URL = "http://localhost:8000"
CONCURRENT_BUYERS = 50
TICKETS_AVAILABLE = 10


async def create_event(client: httpx.AsyncClient, name: str) -> str:
    resp = await client.post(f"{BASE_URL}/events", json={"name": name, "total_tickets": TICKETS_AVAILABLE})
    resp.raise_for_status()
    return resp.json()["id"]


async def attempt_purchase(client: httpx.AsyncClient, event_id: str, endpoint: str, buyer_num: int):
    try:
        resp = await client.post(
            f"{BASE_URL}/events/{event_id}/{endpoint}",
            json={
                "buyer_id": f"buyer-{buyer_num}",
                "quantity": 1,
                "idempotency_key": str(uuid.uuid4()),
            },
            timeout=30.0,
        )
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


async def run_scenario(endpoint: str):
    async with httpx.AsyncClient() as client:
        event_id = await create_event(client, f"Test Event ({endpoint})")

        results = await asyncio.gather(
            *[attempt_purchase(client, event_id, endpoint, i) for i in range(CONCURRENT_BUYERS)]
        )

        successful = sum(results)
        event_resp = await client.get(f"{BASE_URL}/events/{event_id}")
        remaining = event_resp.json()["available_tickets"]

        print(f"\n--- {endpoint} ---")
        print(f"Tickets available at start: {TICKETS_AVAILABLE}")
        print(f"Concurrent buyers:          {CONCURRENT_BUYERS}")
        print(f"Successful purchases:       {successful}")
        print(f"Tickets remaining:          {remaining}")
        oversold = successful > TICKETS_AVAILABLE
        print(f"OVERSOLD:                   {oversold}")
        return oversold


async def main():
    naive_oversold = await run_scenario("purchase-naive")
    safe_oversold = await run_scenario("purchase-safe")

    print("\n=== Summary ===")
    print(f"Naive endpoint oversold:  {naive_oversold}")
    print(f"Safe endpoint oversold:   {safe_oversold}")


if __name__ == "__main__":
    asyncio.run(main())
