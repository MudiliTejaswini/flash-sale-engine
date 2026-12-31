import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import DateTime, ForeignKey, func, select, update
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.database import AsyncSessionLocal, Base, get_db
from app.models import Event, Order, Seat
from app.schemas import PurchaseRequest

router = APIRouter()
_timers: set = set()


class Hold(Base):
    __tablename__ = "holds"

    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id"), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class HoldResponse(BaseModel):
    order_id: uuid.UUID
    event_id: uuid.UUID
    quantity: int
    status: str  # held, confirmed or expired
    expires_at: datetime | None = None


class PayRequest(BaseModel):
    buyer_id: str


async def release_expired(db: AsyncSession) -> None:
    """Give back the tickets and seats of holds that ran out of time."""
    rows = (
        await db.execute(
            update(Order)
            .where(
                Order.status == "held",
                Order.id.in_(select(Hold.order_id).where(Hold.expires_at <= func.now())),
            )
            .values(status="expired")
            .returning(Order.id, Order.event_id, Order.quantity)
            .execution_options(synchronize_session=False)
        )
    ).all()
    # Sorted so two cleanups always lock events in the same order.
    for order_id, event_id, quantity in sorted(rows, key=lambda r: str(r[1])):
        await db.execute(
            update(Seat).where(Seat.order_id == order_id).values(status="available", order_id=None)
        )
        await db.execute(
            update(Event)
            .where(Event.id == event_id)
            .values(available_tickets=Event.available_tickets + quantity, version=Event.version + 1)
        )
    await db.commit()


async def _release_later(seconds: int) -> None:
    await asyncio.sleep(seconds + 1)
    async with AsyncSessionLocal() as db:
        await release_expired(db)


@router.on_event("startup")
async def release_after_restart():
    # Timers are lost on restart, so clean up and set them again.
    async def run():
        await asyncio.sleep(5)  # let the tables be created first
        async with AsyncSessionLocal() as db:
            await release_expired(db)
            pending = (
                await db.execute(
                    select(Hold.expires_at).join(Order, Order.id == Hold.order_id).where(Order.status == "held")
                )
            ).scalars().all()
        for expires_at in pending:
            _start_timer(int((expires_at - datetime.now(timezone.utc)).total_seconds()))

    _keep(asyncio.create_task(run()))


def _keep(task) -> None:
    _timers.add(task)
    task.add_done_callback(_timers.discard)


def _start_timer(seconds: int) -> None:
    _keep(asyncio.create_task(_release_later(max(seconds, 0))))


async def _replay(key: str, db: AsyncSession) -> HoldResponse | None:
    order = (await db.execute(select(Order).where(Order.idempotency_key == key))).scalar_one_or_none()
    if not order:
        return None
    hold = await db.get(Hold, order.id)
    return HoldResponse(
        order_id=order.id,
        event_id=order.event_id,
        quantity=order.quantity,
        status=order.status,
        expires_at=hold.expires_at if hold else None,
    )


@router.post("/events/{event_id}/hold", response_model=HoldResponse)
async def hold_tickets(
    event_id: uuid.UUID,
    payload: PurchaseRequest,
    hold_seconds: int = Query(120, ge=5, le=600),
    db: AsyncSession = Depends(get_db),
):
    await release_expired(db)
    replay = await _replay(payload.idempotency_key, db)
    if replay:
        return replay

    mode = (await db.execute(select(Event.inventory_mode).where(Event.id == event_id))).scalar_one_or_none()
    if mode is None:
        raise HTTPException(404, "Event not found")

    labels = []
    quantity = payload.quantity
    if mode == "seated":
        labels = sorted({s.strip() for s in payload.seat_labels or [] if s.strip()})
        if not 1 <= len(labels) <= 10:
            raise HTTPException(422, "Send 1 to 10 seat_labels")
        quantity = len(labels)

    order = Order(
        event_id=event_id,
        buyer_id=payload.buyer_id,
        quantity=quantity,
        idempotency_key=payload.idempotency_key,
        status="held",
    )
    db.add(order)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        replay = await _replay(payload.idempotency_key, db)
        if replay:
            return replay
        raise HTTPException(409, "Duplicate request, please retry")

    if labels:
        claimed = await db.execute(
            update(Seat)
            .where(Seat.event_id == event_id, Seat.label.in_(labels), Seat.status == "available")
            .values(status="held", order_id=order.id)
        )
        if claimed.rowcount != len(labels):
            await db.rollback()
            raise HTTPException(409, "Seat not available")

    # One conditional update: it cannot take the counter below zero.
    taken = await db.execute(
        update(Event)
        .where(Event.id == event_id, Event.available_tickets >= quantity)
        .values(available_tickets=Event.available_tickets - quantity, version=Event.version + 1)
    )
    if taken.rowcount == 0:
        await db.rollback()
        raise HTTPException(409, "Sold out")

    expires_at = datetime.now(timezone.utc) + timedelta(seconds=hold_seconds)
    db.add(Hold(order_id=order.id, expires_at=expires_at))
    await db.commit()
    _start_timer(hold_seconds)

    return HoldResponse(
        order_id=order.id, event_id=event_id, quantity=quantity, status="held", expires_at=expires_at
    )


@router.post("/orders/{order_id}/pay", response_model=HoldResponse)
async def pay(order_id: uuid.UUID, payload: PayRequest, db: AsyncSession = Depends(get_db)):
    """Simulated payment: confirms a hold that has not expired."""
    await release_expired(db)
    order = await db.get(Order, order_id)
    if not order or order.buyer_id != payload.buyer_id:
        raise HTTPException(404, "Order not found")

    paid = await db.execute(
        update(Order)
        .where(Order.id == order_id, Order.status == "held")
        .values(status="confirmed")
        .execution_options(synchronize_session=False)
    )
    if paid.rowcount:
        await db.execute(update(Seat).where(Seat.order_id == order_id).values(status="booked"))
    await db.commit()
    await db.refresh(order)

    if order.status == "expired":
        raise HTTPException(410, "Hold expired, please book again")
    hold = await db.get(Hold, order_id)
    return HoldResponse(
        order_id=order.id,
        event_id=order.event_id,
        quantity=order.quantity,
        status=order.status,
        expires_at=hold.expires_at if hold else None,
    )
