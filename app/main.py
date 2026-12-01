import uuid
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, engine, Base
from app.models import Event, Order
from app.schemas import EventCreate, EventOut, PurchaseRequest, PurchaseResponse
from app.strategies.pooled import PooledInventoryStrategy

app = FastAPI(title="Flash Sale Ticketing Engine")
pooled_strategy = PooledInventoryStrategy()


@app.on_event("startup")
async def on_startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@app.get("/tester", response_class=HTMLResponse, include_in_schema=False)
async def tester_page():
    """Browser-based concurrency test. Served from the same origin as the API,
    so it needs no CORS setup and no terminal."""
    return (Path(__file__).parent / "static" / "tester.html").read_text(encoding="utf-8")


@app.post("/events", response_model=EventOut)
async def create_event(payload: EventCreate, db: AsyncSession = Depends(get_db)):
    event = Event(
        name=payload.name,
        total_tickets=payload.total_tickets,
        available_tickets=payload.total_tickets,
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    return event


@app.get("/events/{event_id}", response_model=EventOut)
async def get_event(event_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Event not found")
    return event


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
# WEEK 2: purchase-safe now delegates to PooledInventoryStrategy, which holds
# the optimistic-concurrency-control logic (see app/strategies/pooled.py).
# ---------------------------------------------------------------------------
@app.post("/events/{event_id}/purchase-safe", response_model=PurchaseResponse)
async def purchase_safe(event_id: uuid.UUID, payload: PurchaseRequest, db: AsyncSession = Depends(get_db)):
    return await pooled_strategy.reserve(event_id, payload, db)
