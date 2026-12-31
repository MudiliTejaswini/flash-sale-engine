import uuid
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, engine, Base
from app.holds import router as holds_router
from app.models import Event, Order, Seat
from app.schemas import EventCreate, EventOut, PurchaseRequest, PurchaseResponse
from app.strategies.registry import get_strategy

app = FastAPI(title="Flash Sale Ticketing Engine")
app.include_router(holds_router)

MAX_SEATS_PER_EVENT = 2000


@app.on_event("startup")
async def on_startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all only creates missing tables; it does not add columns to a
        # table that already exists. This keeps older databases working.
        await conn.execute(
            text(
                "ALTER TABLE events ADD COLUMN IF NOT EXISTS "
                "inventory_mode VARCHAR(10) NOT NULL DEFAULT 'pooled'"
            )
        )

@app.get("/", include_in_schema=False)
async def home():
    return RedirectResponse("/tester")
@app.get("/tester", response_class=HTMLResponse, include_in_schema=False)
async def tester_page():
    """Browser-based concurrency test. Served from the same origin as the API,
    so it needs no CORS setup and no terminal."""
    return (Path(__file__).parent / "static" / "tester.html").read_text(encoding="utf-8")


@app.post("/events", response_model=EventOut)
async def create_event(payload: EventCreate, db: AsyncSession = Depends(get_db)):
    total = payload.total_tickets
    seat_labels = None

    if payload.inventory_mode == "seated":
        if payload.seat_labels:
            seat_labels = [s.strip() for s in payload.seat_labels if s and s.strip()]
            if len(set(seat_labels)) != len(seat_labels):
                raise HTTPException(422, "Seat labels must be unique")
            total = len(seat_labels)
        else:
            seat_labels = [f"S{i}" for i in range(1, total + 1)]
        if not seat_labels:
            raise HTTPException(422, "A seated event needs at least one seat")
        if len(seat_labels) > MAX_SEATS_PER_EVENT:
            raise HTTPException(422, f"At most {MAX_SEATS_PER_EVENT} seats per event")

    event = Event(
        name=payload.name,
        total_tickets=total,
        available_tickets=total,
        inventory_mode=payload.inventory_mode,
    )
    db.add(event)
    await db.flush()  # assigns event.id

    if seat_labels:
        db.add_all([Seat(event_id=event.id, label=label) for label in seat_labels])

    await db.commit()
    await db.refresh(event)
    return event


@app.get("/events/{event_id}", response_model=EventOut)
async def get_event(event_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Event not found")
    return event


@app.get("/events/{event_id}/seats")
async def list_seats(event_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    rows = (
        await db.execute(select(Seat.label, Seat.status).where(Seat.event_id == event_id))
    ).all()
    rows = sorted(rows, key=lambda r: (len(r[0]), r[0]))
    return [{"label": label, "status": status} for label, status in rows]


# ---------------------------------------------------------------------------
# One purchase endpoint for every kind of event. It looks at the event's
# inventory_mode and hands the request to the matching strategy
# (see app/strategies/registry.py).
#   pooled: {"buyer_id": "...", "quantity": 2, "idempotency_key": "..."}
#   seated: {"buyer_id": "...", "seat_labels": ["S1", "S2"], "idempotency_key": "..."}
# ---------------------------------------------------------------------------
@app.post("/events/{event_id}/purchase", response_model=PurchaseResponse)
async def purchase(event_id: uuid.UUID, payload: PurchaseRequest, db: AsyncSession = Depends(get_db)):
    mode = (
        await db.execute(select(Event.inventory_mode).where(Event.id == event_id))
    ).scalar_one_or_none()
    if mode is None:
        raise HTTPException(404, "Event not found")
    return await get_strategy(mode).reserve(event_id, payload, db)


# ---------------------------------------------------------------------------
# WEEK 1, STEP A: the naive purchase path.
# Read-then-write with no locking. Under concurrent load this WILL oversell —
# keep this endpoint around specifically to prove that with your load test,
# then compare it against /purchase-safe below.
# ---------------------------------------------------------------------------
@app.post("/events/{event_id}/purchase-naive", response_model=PurchaseResponse)
async def purchase_naive(event_id: uuid.UUID, payload: PurchaseRequest, db: AsyncSession = Depends(get_db)):
    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Event not found")
    if event.inventory_mode != "pooled":
        raise HTTPException(400, "This event uses seat booking. Use /purchase with seat_labels.")

    if event.available_tickets < payload.quantity:
        raise HTTPException(409, "Sold out")

    event.available_tickets -= payload.quantity

    order = Order(
        event_id=event.id,
        buyer_id=payload.buyer_id,
        quantity=payload.quantity,
        idempotency_key=payload.idempotency_key,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)

    return PurchaseResponse(
        order_id=order.id, event_id=event.id, quantity=order.quantity, status=order.status
    )


# ---------------------------------------------------------------------------
# WEEK 2: purchase-safe delegates to PooledInventoryStrategy, which holds
# the optimistic-concurrency-control logic (see app/strategies/pooled.py).
# ---------------------------------------------------------------------------
@app.post("/events/{event_id}/purchase-safe", response_model=PurchaseResponse)
async def purchase_safe(event_id: uuid.UUID, payload: PurchaseRequest, db: AsyncSession = Depends(get_db)):
    mode = (
        await db.execute(select(Event.inventory_mode).where(Event.id == event_id))
    ).scalar_one_or_none()
    if mode is None:
        raise HTTPException(404, "Event not found")
    if mode != "pooled":
        raise HTTPException(400, "This event uses seat booking. Use /purchase with seat_labels.")
    return await get_strategy("pooled").reserve(event_id, payload, db)
