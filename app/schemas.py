import uuid
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class EventCreate(BaseModel):
    name: str
    total_tickets: int = Field(gt=0)
    # "pooled" = shared counter, "seated" = one row per seat.
    inventory_mode: Literal["pooled", "seated"] = "pooled"
    # Seated events only. If omitted, seats are named S1..S<total_tickets>.
    seat_labels: Optional[List[str]] = None


class EventOut(BaseModel):
    id: uuid.UUID
    name: str
    total_tickets: int
    available_tickets: int
    inventory_mode: str = "pooled"

    class Config:
        from_attributes = True


class PurchaseRequest(BaseModel):
    buyer_id: str
    quantity: int = Field(default=1, gt=0)
    idempotency_key: str
    # Required for seated events; ignored for pooled ones.
    seat_labels: Optional[List[str]] = None


class PurchaseResponse(BaseModel):
    order_id: uuid.UUID
    event_id: uuid.UUID
    quantity: int
    status: str
    seat_labels: Optional[List[str]] = None
