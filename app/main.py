import uuid

from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.database import get_db, engine, Base
from app.models import Event, Order
from app.schemas import EventCreate, EventOut, PurchaseRequest, PurchaseResponse

app = FastAPI(title="Flash Sale Ticketing Engine")


@app.on_event("startup")
async def on_startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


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

    # <-- race window lives here: two requests can both pass the check above
    # before either one writes back the decremented count.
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
# WEEK 1, STEP B: safe purchase path using optimistic concurrency control.
# We read the event's current version, then update WHERE version matches.
# If another request beat us to it, rowcount == 0 and we retry.
# This is the version to explain in interviews: "compare-and-swap" on the
# version column instead of holding a DB lock for the whole request.
# ---------------------------------------------------------------------------
@app.post("/events/{event_id}/purchase-safe", response_model=PurchaseResponse)
async def purchase_safe(event_id: uuid.UUID, payload: PurchaseRequest, db: AsyncSession = Depends(get_db)):
    # Idempotency check first: if this key was already used, return the
    # existing order instead of double-booking on a client retry.
    existing = await db.execute(select(Order).where(Order.idempotency_key == payload.idempotency_key))
    existing_order = existing.scalar_one_or_none()
    if existing_order:
        return PurchaseResponse(
            order_id=existing_order.id,
            event_id=existing_order.event_id,
            quantity=existing_order.quantity,
            status=existing_order.status,
        )

    max_retries = 5
    for attempt in range(max_retries):
        event = await db.get(Event, event_id)
        if not event:
            raise HTTPException(404, "Event not found")

        if event.available_tickets < payload.quantity:
            raise HTTPException(409, "Sold out")

        current_version = event.version
        result = await db.execute(
            update(Event)
            .where(Event.id == event_id, Event.version == current_version)
            .values(
                available_tickets=Event.available_tickets - payload.quantity,
                version=Event.version + 1,
            )
        )

        if result.rowcount == 0:
            # Someone else updated the row first — refresh and retry.
            await db.rollback()
            continue

        try:
            order = Order(
                event_id=event_id,
                buyer_id=payload.buyer_id,
                quantity=payload.quantity,
                idempotency_key=payload.idempotency_key,
            )
            db.add(order)
            await db.commit()
            await db.refresh(order)
        except IntegrityError:
            # Duplicate idempotency_key raced in between our check and insert.
            await db.rollback()
            existing = await db.execute(
                select(Order).where(Order.idempotency_key == payload.idempotency_key)
            )
            order = existing.scalar_one()

        return PurchaseResponse(
            order_id=order.id, event_id=event_id, quantity=order.quantity, status=order.status
        )

    raise HTTPException(409, "Too much contention, please retry")
