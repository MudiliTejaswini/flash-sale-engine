import uuid
from typing import List

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.models import Event, Order, Seat
from app.schemas import PurchaseRequest, PurchaseResponse
from app.strategies.base import InventoryStrategy

MAX_SEATS_PER_ORDER = 10


def _clean_labels(raw) -> List[str]:
    labels = [s.strip() for s in (raw or []) if s and s.strip()]
    if not labels:
        raise HTTPException(422, "seat_labels is required for seated events")
    if len(set(labels)) != len(labels):
        raise HTTPException(422, "The same seat appears more than once")
    if len(labels) > MAX_SEATS_PER_ORDER:
        raise HTTPException(422, f"At most {MAX_SEATS_PER_ORDER} seats per order")
    return labels


class SeatedInventoryStrategy(InventoryStrategy):
    """One row per seat (movies, buses). Booking is all-or-nothing:

    a single conditional UPDATE flips every requested seat from 'available' to
    'booked'. Postgres locks each row as it updates it, so if two buyers go for
    the same seat, the second one waits, then re-checks `status = 'available'`
    after the first commits, finds it booked, and updates nothing. If fewer
    rows changed than seats requested, the whole transaction is rolled back.
    """

    async def check_availability(self, event_id: uuid.UUID, quantity: int, db) -> bool:
        result = await db.execute(
            select(func.count()).select_from(Seat).where(
                Seat.event_id == event_id, Seat.status == "available"
            )
        )
        return result.scalar_one() >= quantity

    async def _existing_response(self, payload: PurchaseRequest, db):
        existing = await db.execute(
            select(Order).where(Order.idempotency_key == payload.idempotency_key)
        )
        order = existing.scalar_one_or_none()
        if not order:
            return None
        seats = await db.execute(select(Seat.label).where(Seat.order_id == order.id))
        return PurchaseResponse(
            order_id=order.id,
            event_id=order.event_id,
            quantity=order.quantity,
            status=order.status,
            seat_labels=sorted(row[0] for row in seats.all()),
        )

    async def reserve(self, event_id: uuid.UUID, payload: PurchaseRequest, db) -> PurchaseResponse:
        labels = _clean_labels(payload.seat_labels)

        replay = await self._existing_response(payload, db)
        if replay:
            return replay

        mode = (
            await db.execute(select(Event.inventory_mode).where(Event.id == event_id))
        ).scalar_one_or_none()
        if mode is None:
            raise HTTPException(404, "Event not found")
        if mode != "seated":
            raise HTTPException(400, "This event is not a seated event")

        order = Order(
            event_id=event_id,
            buyer_id=payload.buyer_id,
            quantity=len(labels),
            idempotency_key=payload.idempotency_key,
        )
        db.add(order)
        try:
            await db.flush()
        except IntegrityError:
            # Same idempotency key arrived twice at the same moment.
            await db.rollback()
            replay = await self._existing_response(payload, db)
            if replay:
                return replay
            raise HTTPException(409, "Duplicate request, please retry")

        try:
            claimed = await db.execute(
                update(Seat)
                .where(
                    Seat.event_id == event_id,
                    Seat.label.in_(labels),
                    Seat.status == "available",
                )
                .values(status="booked", order_id=order.id)
            )
            if claimed.rowcount != len(labels):
                await db.rollback()
                known = await db.execute(
                    select(Seat.label).where(Seat.event_id == event_id, Seat.label.in_(labels))
                )
                missing = set(labels) - {row[0] for row in known.all()}
                if missing:
                    raise HTTPException(404, "Unknown seat: " + ", ".join(sorted(missing)))
                raise HTTPException(409, "Seat already taken")

            await db.execute(
                update(Event)
                .where(Event.id == event_id)
                .values(
                    available_tickets=Event.available_tickets - len(labels),
                    version=Event.version + 1,
                )
            )
            await db.commit()
        except DBAPIError:
            # e.g. a deadlock between two buyers wanting overlapping seats.
            await db.rollback()
            raise HTTPException(409, "Too much contention, please retry")

        return PurchaseResponse(
            order_id=order.id,
            event_id=event_id,
            quantity=len(labels),
            status=order.status,
            seat_labels=sorted(labels),
        )
