# Flash Sale Ticketing Engine

A ticket-booking backend built to demonstrate correct handling of concurrent,
inventory-limited purchases — the core problem behind flash sales.

## Week 1 status (this scaffold)
- Postgres schema: `events`, `orders`
- Two purchase endpoints on the same data model:
  - `POST /events/{id}/purchase-naive` — read-then-write, **has a race
    condition on purpose**, so you can prove overselling happens.
  - `POST /events/{id}/purchase-safe` — optimistic concurrency control
    (version-column compare-and-swap) + idempotency keys, no overselling.
- `tests/test_concurrency.py` — fires concurrent requests at both endpoints
  and reports whether either oversold.

## Setup

```bash
# 1. Start Postgres + Redis
docker compose up -d

# 2. Create a virtualenv and install deps
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. Copy env vars
cp .env.example .env

# 4. Run the API
uvicorn app.main:app --reload
```

API docs available at `http://localhost:8000/docs` once running.

## Prove the concurrency bug (and the fix)

With the API running:

```bash
python tests/test_concurrency.py
```

Expected output: `purchase-naive` oversells (successful purchases >
available tickets), `purchase-safe` does not. This is your "before/after"
story for interviews.

## Roadmap

- **Week 2**: Move the hot-path inventory decrement to Redis (atomic
  `DECR`/Lua script) for higher throughput than Postgres row updates alone;
  add a Redis-backed virtual waiting-room queue for burst traffic.
- **Week 3**: Load test with k6, simulating a real flash-sale spike;
  capture p95 latency and throughput numbers.
- **Week 4**: Deploy (Render/Railway), write the resume bullet from the
  load-test numbers.

## Why optimistic concurrency (not a DB lock) for `purchase-safe`

`SELECT ... FOR UPDATE` would also prevent overselling, but it holds a row
lock for the duration of the transaction — under high concurrency, requests
queue up waiting on the lock. The version-column approach lets every
request read and compute optimistically, and only fails (then retries) if
it actually collided with another writer. Under low-to-moderate contention
this is significantly higher throughput. Worth explaining this trade-off
explicitly in an interview.
