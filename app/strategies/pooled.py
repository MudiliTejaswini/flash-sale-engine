import uuid
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.models import Event, Order
from app.schemas import PurchaseRequest, PurchaseResponse
from app.strategies.base import InventoryStrategy


class PooledInventoryStrategy(InventoryStrategy):
    """Shared-counter inventory (darshan slots, GA events, flight seat classes).
    Uses optimistic concurrency control on Event.version — the exact logic
    from Week 1's purchase-safe endpoint, unchanged."""

    async def check_availability(self, event_id: uuid.UUID, quantity: int, db) -> bool:
        event = await db.get(Event, event_id)
        return bool(event) and event.available_tickets >= quantity

    async def reserve(self, event_id: uuid.UUID, payload: PurchaseRequest, db) -> PurchaseResponse:
        existing = await db.execute(
            select(Order).where(Order.idempotency_key == payload.idempotency_key)
        )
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
                await db.rollback()
                existing = await db.execute(
                    select(Order).where(Order.idempotency_key == payload.idempotency_key)
                )
                order = existing.scalar_one()

            return PurchaseResponse(
                order_id=order.id, event_id=event_id, quantity=order.quantity, status=order.status
            )

        raise HTTPException(409, "Too much contention, please retry")
